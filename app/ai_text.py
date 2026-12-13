"""Hardened Google Gemini text-improvement helper with httpx, anti-SSRF, retries, and FinOps quota."""

from __future__ import annotations

import ipaddress
import json
import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db_models import AIDailyQuotaRecord

ImproveField = Literal["subtitle", "plating_notes", "chef_notes"]

DEFAULT_AI_ALLOWED_HOSTS: frozenset[str] = frozenset({"generativelanguage.googleapis.com"})
_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_BLOCKED_HOSTNAMES: frozenset[str] = frozenset({"localhost", "localhost.localdomain"})


class AIConfigurationError(RuntimeError):
    """Raised when the Gemini API key or base URL fails security configuration checks."""


class AIProviderError(RuntimeError):
    """Raised when the upstream Gemini API returns an error, redirect, or invalid payload."""


class AIQuotaExceededError(RuntimeError):
    """Raised when the configured MISE_AI_DAILY_LIMIT FinOps daily cap is exhausted."""


def _ensure_sqlite_quota_table(session: Session) -> None:
    """Create ai_daily_quota lazily on SQLite engines when called outside lifespan init."""
    bind = session.get_bind()
    if bind.dialect.name == "sqlite":
        table: Any = AIDailyQuotaRecord.__table__
        table.create(bind=bind, checkfirst=True)


def _read_db_quota_count(session: Session, usage_date: date) -> int:
    """Read persisted UTC daily request count from culinary.ai_daily_quota."""
    count = session.scalar(
        select(AIDailyQuotaRecord.request_count).where(AIDailyQuotaRecord.usage_date == usage_date)
    )
    return int(count) if count is not None else 0


def _execute_atomic_quota_upsert(session: Session, usage_date: date, cap: int) -> int | None:
    """Atomically insert or increment today's quota row while request_count < cap."""
    dialect = session.get_bind().dialect.name
    now_ts = datetime.now(UTC)
    insert_fn: Any = pg_insert if dialect == "postgresql" else sqlite_insert
    stmt = (
        insert_fn(AIDailyQuotaRecord)
        .values(usage_date=usage_date, request_count=1, updated_at=now_ts)
        .on_conflict_do_update(
            index_elements=[AIDailyQuotaRecord.usage_date],
            set_={
                "request_count": AIDailyQuotaRecord.request_count + 1,
                "updated_at": now_ts,
            },
            where=AIDailyQuotaRecord.request_count < cap,
        )
        .returning(AIDailyQuotaRecord.request_count)
    )
    updated: Any = session.execute(stmt).scalar_one_or_none()
    return int(updated) if updated is not None else None


class DailyAIQuotaTracker:
    """UTC daily call counter enforcing FinOps MISE_AI_DAILY_LIMIT (DB-backed when bound)."""

    def __init__(
        self,
        date_provider: Callable[[], date] | None = None,
        session_factory: Callable[[], Session] | None = None,
    ) -> None:
        self._date_provider = date_provider or (lambda: datetime.now(UTC).date())
        self._session_factory = session_factory
        self._lock = threading.Lock()
        self._day: date = self._date_provider()
        self._used: int = 0

    def bind_session_factory(self, session_factory: Callable[[], Session] | None) -> None:
        """Bind or clear a SQLAlchemy session factory for durable multi-worker quota storage."""
        with self._lock:
            self._session_factory = session_factory

    def _roll_day_locked(self) -> None:
        today = self._date_provider()
        if today != self._day:
            self._day = today
            self._used = 0

    def reset(self) -> None:
        """Clear accumulated daily usage in memory and bound DB storage (for test isolation)."""
        with self._lock:
            self._day = self._date_provider()
            self._used = 0
            factory = self._session_factory
            if factory is None:
                return
            try:
                with factory() as session:
                    session.execute(delete(AIDailyQuotaRecord))
                    session.commit()
            except SQLAlchemyError:
                return

    def snapshot(self) -> int:
        """Return count of AI requests consumed in the active UTC day."""
        with self._lock:
            factory = self._session_factory
            if factory is None:
                self._roll_day_locked()
                return self._used
            today = self._date_provider()
            try:
                with factory() as session:
                    return _read_db_quota_count(session, today)
            except SQLAlchemyError:
                return 0

    def _consume_db_locked(self, factory: Callable[[], Session], cap: int) -> int:
        """Reserve one slot atomically inside the database."""
        today = self._date_provider()
        with factory() as session:
            _ensure_sqlite_quota_table(session)
            if cap <= 0:
                used = _read_db_quota_count(session, today)
                raise AIQuotaExceededError(
                    f"Cuota diaria de IA FinOps alcanzada ({used}/{cap} peticiones hoy UTC). "
                    "Ajusta MISE_AI_DAILY_LIMIT si necesitas ampliar el límite."
                )
            new_count = _execute_atomic_quota_upsert(session, today, cap)
            if new_count is None:
                session.rollback()
                used = _read_db_quota_count(session, today)
                raise AIQuotaExceededError(
                    f"Cuota diaria de IA FinOps alcanzada ({used}/{cap} peticiones hoy UTC). "
                    "Ajusta MISE_AI_DAILY_LIMIT si necesitas ampliar el límite."
                )
            session.commit()
            return new_count

    def consume(self, daily_limit: int) -> int:
        """Atomically reserve one daily slot or raise AIQuotaExceededError."""
        cap = max(0, int(daily_limit))
        with self._lock:
            if self._session_factory is not None:
                return self._consume_db_locked(self._session_factory, cap)
            self._roll_day_locked()
            if self._used >= cap:
                raise AIQuotaExceededError(
                    f"Cuota diaria de IA FinOps alcanzada ({self._used}/{cap} peticiones hoy UTC). "
                    "Ajusta MISE_AI_DAILY_LIMIT si necesitas ampliar el límite."
                )
            self._used += 1
            return self._used


ai_quota_tracker = DailyAIQuotaTracker()

_FIELD_INSTRUCTIONS: dict[ImproveField, str] = {
    "subtitle": (
        "Reescribe y mejora este subtítulo gastronómico de una ficha técnica culinaria. "
        "Debe ser UNA sola frase concisa (12 a 24 palabras), precisa, evocadora y técnica "
        "(mencionando texturas, cocciones o contrastes clave), sin comillas ni Markdown."
    ),
    "plating_notes": (
        "Reescribe y mejora estas notas de emplatado, acabado y pase para una ficha técnica. "
        "Devuelve 2 a 4 frases claras y accionables en español (temperatura de vajilla, disposición, "
        "acabado final y servicio), sin viñetas ni Markdown."
    ),
    "chef_notes": (
        "Reescribe y mejora estas notas técnicas del chef para una ficha técnica culinaria. "
        "Devuelve 2 a 4 frases precisas en español sobre puntos críticos, variantes, conservación "
        "o regeneración, sin viñetas ni Markdown."
    ),
}


def resolve_ai_api_key(configured_key: str) -> str:
    """Resolve Gemini API key from MISE_AI_API_KEY or fallback GEMINI_API_KEY."""
    if configured_key and configured_key.strip():
        return configured_key.strip()
    return os.getenv("GEMINI_API_KEY", "").strip()


def _is_forbidden_ip_or_host(hostname: str) -> bool:
    """Reject loopback, link-local, private IP literals, and internal hostnames."""
    clean = hostname.strip().lower().rstrip(".")
    if not clean or clean in _BLOCKED_HOSTNAMES or clean.endswith((".local", ".internal")):
        return True
    try:
        ip_obj = ipaddress.ip_address(clean)
    except ValueError:
        return False
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    )


def _extract_validated_hostname(api_base_url: str) -> tuple[str, str]:
    """Verify HTTPS scheme and absence of URL credentials, queries, or fragments."""
    raw = (api_base_url or "").strip().rstrip("/")
    parsed = urlsplit(raw)
    if parsed.scheme.lower() != "https":
        raise AIConfigurationError("MISE_AI_API_BASE_URL debe usar HTTPS.")
    disallowed_parts = (parsed.username, parsed.password, parsed.query, parsed.fragment)
    if not parsed.netloc or any(disallowed_parts):
        raise AIConfigurationError("MISE_AI_API_BASE_URL contiene componentes no permitidos.")
    return raw, (parsed.hostname or "").strip().lower()


def _resolve_allowed_hosts(allowed_hosts: frozenset[str] | None) -> frozenset[str]:
    """Return normalized host allowlist or module default."""
    if allowed_hosts is None:
        return DEFAULT_AI_ALLOWED_HOSTS
    return frozenset(h.strip().lower() for h in allowed_hosts if h.strip())


def validate_ai_base_url(
    api_base_url: str,
    allowed_hosts: frozenset[str] | None = None,
) -> str:
    """Enforce HTTPS, no credentials/query/fragment, no private IPs, and strict host allowlist."""
    raw, hostname = _extract_validated_hostname(api_base_url)
    if _is_forbidden_ip_or_host(hostname):
        raise AIConfigurationError(
            "MISE_AI_API_BASE_URL bloqueada por política anti-SSRF (host o IP privada no permitida)."
        )
    if hostname not in _resolve_allowed_hosts(allowed_hosts):
        raise AIConfigurationError(
            f"Host '{hostname}' no está en la allowlist permitida de MISE_AI_ALLOWED_HOSTS."
        )
    return raw


def _clean_items(values: list[str] | None, limit: int) -> str:
    """Join non-empty stripped values up to limit as comma-separated prose."""
    if not values:
        return ""
    cleaned = [item.strip() for item in values if item.strip()]
    return ", ".join(cleaned[:limit])


def _format_context_block(
    *,
    title: str,
    category: str,
    techniques: list[str] | None,
    ingredients: list[str] | None,
) -> str:
    """Format recipe metadata lines for the culinary prompt context."""
    entries = (
        ("Plato", title.strip()),
        ("Categoría", category.strip()),
        ("Técnicas", _clean_items(techniques, 8)),
        ("Ingredientes principales", _clean_items(ingredients, 12)),
    )
    lines = [f"- {label}: {val}" for label, val in entries if val]
    return "\n".join(lines) if lines else "- Sin contexto adicional"


def build_improvement_prompt(
    *,
    field: ImproveField,
    text: str,
    title: str = "",
    category: str = "",
    techniques: list[str] | None = None,
    ingredients: list[str] | None = None,
) -> str:
    """Build a concise, context-aware Spanish culinary editing prompt."""
    context_block = _format_context_block(
        title=title,
        category=category,
        techniques=techniques,
        ingredients=ingredients,
    )
    instruction = _FIELD_INSTRUCTIONS[field]
    source_text = (
        text.strip()
        or "(Texto vacío: redacta una propuesta inicial basada en el contexto del plato)"
    )

    return (
        "Eres un jefe de cocina y editor técnico gastronómico en español (es-ES).\n"
        f"{instruction}\n"
        "Devuelve ÚNICAMENTE el texto mejorado, sin introducciones, sin explicaciones y sin comillas envolventes.\n\n"
        f"Contexto de la receta:\n{context_block}\n\n"
        f"Texto original del usuario:\n{source_text}"
    )


def _extract_gemini_text(raw: str) -> str:
    """Parse and validate Gemini generateContent JSON payload."""
    try:
        data = json.loads(raw)
        candidates = data.get("candidates") or []
        parts = candidates[0]["content"]["parts"]
        improved = "".join(str(p.get("text", "")) for p in parts).strip()
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AIProviderError("Respuesta inesperada de Gemini API.") from exc

    if not improved:
        raise AIProviderError("Gemini API devolvió una respuesta vacía.")
    return improved


def _compute_retry_delay(
    response: httpx.Response | None,
    attempt: int,
    base_backoff: float,
) -> float:
    """Compute bounded backoff delay respecting small numeric Retry-After headers."""
    if response is not None:
        raw_after = str(response.headers.get("Retry-After", "")).strip()
        if raw_after.isdigit():
            return float(min(2.0, float(raw_after)))
    return float(min(2.0, max(0.0, float(base_backoff)) * (2**attempt)))


def _post_with_retries(
    *,
    url: str,
    payload: dict[str, object],
    headers: dict[str, str],
    timeout_seconds: float,
    max_retries: int,
    retry_backoff_seconds: float,
) -> str:
    """Execute POST via httpx without redirects, retrying boundedly on 429/5xx."""
    attempts = max(1, int(max_retries) + 1)
    with httpx.Client(timeout=timeout_seconds, follow_redirects=False) as client:
        for attempt in range(attempts):
            try:
                resp = client.post(url, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                if attempt + 1 >= attempts:
                    raise AIProviderError("No se pudo conectar con Gemini API.") from exc
                delay = _compute_retry_delay(None, attempt, retry_backoff_seconds)
                if delay > 0:
                    time.sleep(delay)
                continue

            if 300 <= resp.status_code < 400:
                raise AIProviderError("Redirección HTTP bloqueada por política anti-SSRF.")
            if resp.status_code in _RETRYABLE_STATUS_CODES and attempt + 1 < attempts:
                delay = _compute_retry_delay(resp, attempt, retry_backoff_seconds)
                if delay > 0:
                    time.sleep(delay)
                continue
            if resp.status_code >= 400:
                raise AIProviderError(
                    f"Error de Gemini API (HTTP {resp.status_code}). Revisa tu clave o cuota."
                )
            return resp.text

    raise AIProviderError("No se pudo obtener respuesta válida de Gemini API.")


def improve_culinary_text(
    *,
    field: ImproveField,
    text: str,
    api_key: str,
    model: str = "gemini-2.5-flash",
    api_base_url: str = "https://generativelanguage.googleapis.com/v1beta",
    allowed_hosts: frozenset[str] | None = None,
    daily_limit: int = 50,
    quota_tracker: DailyAIQuotaTracker | None = None,
    title: str = "",
    category: str = "",
    techniques: list[str] | None = None,
    ingredients: list[str] | None = None,
    timeout_seconds: float = 20.0,
    max_retries: int = 2,
    retry_backoff_seconds: float = 0.25,
) -> tuple[str, str]:
    """Call Google Gemini generateContent API safely via httpx and return (improved_text, model_used)."""
    resolved_key = resolve_ai_api_key(api_key)
    if not resolved_key:
        raise AIConfigurationError(
            "Falta configurar MISE_AI_API_KEY (o GEMINI_API_KEY) en el archivo .env para usar 'Mejora mi texto'."
        )

    base = validate_ai_base_url(api_base_url, allowed_hosts=allowed_hosts)
    tracker = quota_tracker or ai_quota_tracker
    tracker.consume(daily_limit)

    prompt = build_improvement_prompt(
        field=field,
        text=text,
        title=title,
        category=category,
        techniques=techniques,
        ingredients=ingredients,
    )
    payload: dict[str, object] = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.5, "maxOutputTokens": 320},
    }
    raw = _post_with_retries(
        url=f"{base}/models/{model}:generateContent",
        payload=payload,
        headers={"Content-Type": "application/json", "x-goog-api-key": resolved_key},
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        retry_backoff_seconds=retry_backoff_seconds,
    )
    return _extract_gemini_text(raw), model
