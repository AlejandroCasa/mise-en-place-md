"""Tests for pure-ASGI HTTP security perimeter: headers, 413 body caps, and rate limiting."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker
from starlette.types import Message, Receive, Scope, Send

import app.main as main_module
from app.database import create_db_engine, settings
from app.repository import RecipeRepository
from app.security import SecurityPerimeterMiddleware, TokenBucketRateLimiter


@pytest.fixture()
def secured_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Provide an isolated TestClient and restore rate limiter state cleanly."""
    test_engine = create_db_engine("sqlite:///:memory:")
    test_session_local = sessionmaker(
        bind=test_engine,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )
    test_repo = RecipeRepository(session_factory=test_session_local)
    test_repo.init_and_seed(db_engine=test_engine, import_markdown_files=False)

    monkeypatch.setattr(main_module, "engine", test_engine)
    monkeypatch.setattr(main_module, "SessionLocal", test_session_local)
    monkeypatch.setattr(main_module, "repository", test_repo)

    main_module.ai_rate_limiter.reset()
    main_module.upload_rate_limiter.reset()
    try:
        with TestClient(main_module.app) as client:
            yield client
    finally:
        main_module.ai_rate_limiter.reset()
        main_module.upload_rate_limiter.reset()


def test_security_headers_and_strict_csp_present(secured_client: TestClient) -> None:
    """All HTTP responses include strict CSP (no unsafe-inline scripts) and security headers."""
    resp = secured_client.get("/healthz")
    assert resp.status_code == 200
    csp = resp.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp
    script_directive = next(part for part in csp.split(";") if "script-src" in part)
    assert "unsafe-inline" not in script_directive
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in resp.headers["Permissions-Policy"]


def test_global_body_cap_returns_413_for_content_length_and_invalid_header(
    secured_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Requests exceeding MISE_MAX_REQUEST_BODY_BYTES fail closed with 413 and security headers."""
    monkeypatch.setattr(settings, "max_request_body_bytes", 64)

    too_large = secured_client.post(
        "/api/recipes",
        json={"title": "Receta muy larga " * 10, "ingredients": [], "steps": []},
    )
    assert too_large.status_code == 413
    assert too_large.headers["X-Content-Type-Options"] == "nosniff"
    assert too_large.headers["X-Frame-Options"] == "DENY"

    bad_cl = secured_client.post(
        "/api/recipes",
        content=b"{}",
        headers={"Content-Type": "application/json", "Content-Length": "not-a-number"},
    )
    assert bad_cl.status_code == 400


def test_chunked_stream_body_cap_returns_413_without_content_length() -> None:
    """Streamed/chunked bodies without Content-Length exceeding cap are aborted with 413."""

    async def _dummy_app(scope: Scope, receive: Receive, send: Send) -> None:
        while True:
            msg = await receive()
            if not msg.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok", "more_body": False})

    middleware = SecurityPerimeterMiddleware(_dummy_app, max_body_bytes=16)

    chunks = iter(
        [
            {"type": "http.request", "body": b"0123456789", "more_body": True},
            {"type": "http.request", "body": b"abcdefghij", "more_body": False},
        ]
    )
    sent_messages: list[Message] = []

    async def _receive() -> Message:
        return next(chunks)

    async def _send(message: Message) -> None:
        sent_messages.append(message)

    scope: Scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/recipes",
        "headers": [],
        "client": ("127.0.0.1", 50000),
    }
    asyncio.run(middleware(scope, _receive, _send))

    assert sent_messages[0]["status"] == 413
    headers_dict = {
        k.decode("latin1").lower(): v.decode("latin1") for k, v in sent_messages[0]["headers"]
    }
    assert headers_dict["x-frame-options"] == "DENY"
    assert headers_dict["x-content-type-options"] == "nosniff"


def test_token_bucket_thread_safety_and_refill() -> None:
    """TokenBucketRateLimiter enforces exact capacity under concurrent threads and refills."""
    now = 100.0
    limiter = TokenBucketRateLimiter(capacity=5, refill_per_sec=1.0, clock=lambda: now)

    def _hit(_i: int) -> bool:
        allowed, _retry, _rem = limiter.consume("ai:127.0.0.1")
        return allowed

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_hit, range(16)))

    assert sum(1 for r in results if r) == 5
    allowed_after, retry_after, remaining = limiter.consume("ai:127.0.0.1")
    assert allowed_after is False
    assert retry_after >= 1
    assert remaining == 0

    now += 2.2
    allowed_refilled, _, _ = limiter.consume("ai:127.0.0.1")
    assert allowed_refilled is True


def test_rate_limiter_protects_ai_and_upload_endpoints_with_429(
    secured_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exhausting /api/ai/* or /api/upload buckets returns HTTP 429 with Retry-After."""
    monkeypatch.setattr(main_module.ai_rate_limiter, "capacity", 2)
    monkeypatch.setattr(main_module.ai_rate_limiter, "refill_per_sec", 0.1)
    monkeypatch.setattr(settings, "ai_api_key", "")

    for _ in range(2):
        res = secured_client.post("/api/ai/improve-text", json={"field": "subtitle", "text": "x"})
        assert res.status_code == 503

    throttled_ai = secured_client.post(
        "/api/ai/improve-text", json={"field": "subtitle", "text": "x"}
    )
    assert throttled_ai.status_code == 429
    assert int(throttled_ai.headers["Retry-After"]) >= 1
    assert throttled_ai.headers["X-RateLimit-Remaining"] == "0"

    monkeypatch.setattr(main_module.upload_rate_limiter, "capacity", 1)
    monkeypatch.setattr(main_module.upload_rate_limiter, "refill_per_sec", 0.1)

    first_upload = secured_client.post(
        "/api/upload",
        files={"file": ("empty.png", b"", "image/png")},
    )
    assert first_upload.status_code == 400

    throttled_upload: Any = secured_client.post(
        "/api/upload",
        files={"file": ("empty.png", b"", "image/png")},
    )
    assert throttled_upload.status_code == 429
    assert int(throttled_upload.headers["Retry-After"]) >= 1
