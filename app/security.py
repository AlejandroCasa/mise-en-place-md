"""Pure-ASGI HTTP security perimeter: strict headers, body cap (413), and rate limiting."""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

STRICT_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "object-src 'none'"
)

SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Content-Security-Policy", STRICT_CSP_HEADER),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"),
)


class _PayloadTooLargeError(Exception):
    """Internal control-flow signal raised when streamed request bytes exceed the cap."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        super().__init__(f"Request body exceeds {max_bytes} bytes")


@dataclass
class _BucketState:
    """Mutable token-bucket state for a single client/route key."""

    tokens: float
    last_refill: float


class TokenBucketRateLimiter:
    """Thread-safe in-memory token-bucket rate limiter."""

    def __init__(
        self,
        capacity: int = 20,
        refill_per_sec: float = 0.5,
        *,
        clock: Callable[[], float] | None = None,
        max_keys: int = 4096,
    ) -> None:
        self.capacity = max(1, int(capacity))
        self.refill_per_sec = max(0.001, float(refill_per_sec))
        self._clock = clock or time.monotonic
        self._max_keys = max(64, int(max_keys))
        self._lock = threading.Lock()
        self._buckets: dict[str, _BucketState] = {}

    def reset(self) -> None:
        """Clear all active token buckets (useful in isolated tests)."""
        with self._lock:
            self._buckets.clear()

    def _evict_if_full(self, now: float) -> None:
        """Evict oldest idle buckets when dictionary reaches capacity."""
        if len(self._buckets) < self._max_keys:
            return
        stale_cutoff = now - max(60.0, self.capacity / self.refill_per_sec)
        stale_keys = [k for k, v in self._buckets.items() if v.last_refill < stale_cutoff]
        for key in stale_keys:
            self._buckets.pop(key, None)
        if len(self._buckets) >= self._max_keys:
            oldest_key = min(self._buckets, key=lambda k: self._buckets[k].last_refill)
            self._buckets.pop(oldest_key, None)

    def consume(self, key: str) -> tuple[bool, int, int]:
        """Attempt to consume 1 token; return (allowed, retry_after_sec, remaining_int)."""
        now = self._clock()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                self._evict_if_full(now)
                bucket = _BucketState(tokens=float(self.capacity), last_refill=now)
                self._buckets[key] = bucket
            else:
                elapsed = max(0.0, now - bucket.last_refill)
                bucket.tokens = min(
                    float(self.capacity),
                    bucket.tokens + elapsed * self.refill_per_sec,
                )
                bucket.last_refill = now

            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return True, 0, int(bucket.tokens)

            deficit = 1.0 - bucket.tokens
            retry_after = max(1, math.ceil(deficit / self.refill_per_sec))
            return False, retry_after, 0


def _apply_security_headers(headers: MutableHeaders) -> None:
    """Apply baseline zero-trust security headers onto response headers."""
    for name, value in SECURITY_HEADERS:
        headers[name] = value


async def _send_json_error(
    send: Send,
    status_code: int,
    detail: str,
    *,
    extra_headers: list[tuple[str, str]] | None = None,
) -> None:
    """Send a standalone JSON error response carrying full security headers."""
    body = json.dumps({"detail": detail}, ensure_ascii=False).encode("utf-8")
    raw_headers = MutableHeaders()
    raw_headers["content-type"] = "application/json; charset=utf-8"
    raw_headers["content-length"] = str(len(body))
    _apply_security_headers(raw_headers)
    if extra_headers:
        for name, value in extra_headers:
            raw_headers[name] = value
    await send({"type": "http.response.start", "status": status_code, "headers": raw_headers.raw})
    await send({"type": "http.response.body", "body": body, "more_body": False})


def _extract_client_ip(scope: Scope) -> str:
    """Return peer IP from ASGI client metadata."""
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client:
        return str(client[0])
    return "unknown"


def _parse_content_length(headers: Headers) -> int | None:
    """Parse Content-Length header if present; raise ValueError on malformed values."""
    raw = headers.get("content-length")
    if raw is None:
        return None
    parsed = int(raw.strip())
    if parsed < 0:
        raise ValueError("Negative Content-Length")
    return parsed


class SecurityPerimeterMiddleware:
    """Pure-ASGI middleware enforcing CSP/security headers, body cap (413), and rate limits."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int | Callable[[], int] = 8 * 1024 * 1024,
        ai_limiter: TokenBucketRateLimiter | None = None,
        upload_limiter: TokenBucketRateLimiter | None = None,
    ) -> None:
        self.app = app
        self._max_body_bytes = max_body_bytes
        self.ai_limiter = ai_limiter or TokenBucketRateLimiter(capacity=20, refill_per_sec=0.5)
        self.upload_limiter = upload_limiter or TokenBucketRateLimiter(
            capacity=20, refill_per_sec=0.5
        )

    def _resolve_max_body_bytes(self) -> int:
        """Resolve dynamic or static request body cap in bytes."""
        limit = self._max_body_bytes() if callable(self._max_body_bytes) else self._max_body_bytes
        return max(1, int(limit))

    def _select_limiter(
        self, path: str, method: str = "POST"
    ) -> tuple[str, TokenBucketRateLimiter] | None:
        """Select the route-specific token-bucket limiter for sensitive endpoints."""
        if path == "/api/ai/quota" and method.upper() == "GET":
            return None
        if path.startswith("/api/ai/") or path == "/api/ai":
            return "ai", self.ai_limiter
        if path == "/api/upload":
            return "upload", self.upload_limiter
        return None

    async def _check_rate_limit(self, scope: Scope, send: Send, path: str) -> bool:
        """Enforce route rate limit; return True when request is permitted."""
        method = str(scope.get("method", "GET"))
        selected = self._select_limiter(path, method)
        if selected is None:
            return True
        bucket_name, limiter = selected
        client_ip = _extract_client_ip(scope)
        allowed, retry_after, _remaining = limiter.consume(f"{bucket_name}:{client_ip}")
        if allowed:
            return True
        await _send_json_error(
            send,
            429,
            "Demasiadas solicitudes. Inténtalo de nuevo en unos segundos.",
            extra_headers=[
                ("Retry-After", str(retry_after)),
                ("X-RateLimit-Limit", str(limiter.capacity)),
                ("X-RateLimit-Remaining", "0"),
            ],
        )
        return False

    async def _forward_with_guards(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        max_bytes: int,
    ) -> None:
        """Stream request through app while bounding received bytes and injecting headers."""
        received_bytes = 0
        response_started = False

        async def bounded_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                received_bytes += len(chunk)
                if received_bytes > max_bytes:
                    raise _PayloadTooLargeError(max_bytes)
            return message

        async def send_with_headers(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                headers = MutableHeaders(scope=message)
                _apply_security_headers(headers)
            await send(message)

        try:
            await self.app(scope, bounded_receive, send_with_headers)
        except _PayloadTooLargeError:
            if not response_started:
                await _send_json_error(
                    send,
                    413,
                    f"El cuerpo de la petición supera el máximo permitido ({max_bytes} bytes).",
                )
                return
            raise

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Process HTTP scopes through rate limiting, body cap, and response hardening."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        if not await self._check_rate_limit(scope, send, path):
            return

        max_bytes = self._resolve_max_body_bytes()
        try:
            content_length = _parse_content_length(Headers(scope=scope))
        except ValueError:
            await _send_json_error(send, 400, "Cabecera Content-Length inválida.")
            return

        if content_length is not None and content_length > max_bytes:
            await _send_json_error(
                send,
                413,
                f"El cuerpo de la petición supera el máximo permitido ({max_bytes} bytes).",
            )
            return

        await self._forward_with_guards(scope, receive, send, max_bytes)
