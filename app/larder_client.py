"""HTTP Anti-Corruption Client for Larder-Ledger inventory API (zero cross-schema FKs)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse

import httpx

from app.models import LarderDeductionResult

_TWO_DP = Decimal("0.01")
_ZERO = Decimal("0.00")


@dataclass(frozen=True)
class LarderItemSnapshot:
    """Read-only projection of Larder-Ledger GET /api/v1/items."""

    slug: str
    name: str
    base_unit: str
    total_quantity: Decimal
    active_lot_count: int
    earliest_expiry: date | None


@dataclass(frozen=True)
class LarderExpiringLot:
    """Read-only projection of Larder-Ledger GET /api/v1/lots/radar?urgency=critical."""

    lot_id: int
    item_slug: str
    item_name: str
    base_unit: str
    quantity: Decimal
    expires_on: date | None
    days_remaining: int | None
    urgency: str


@dataclass(frozen=True)
class LarderStockSnapshot:
    """Combined Larder-Ledger active stock and expiring FEFO lot snapshot."""

    larder_online: bool
    items: list[LarderItemSnapshot]
    expiring_lots: list[LarderExpiringLot]
    error: str | None = None


def _validate_base_url(base_url: str) -> str:
    """Ensure base URL uses HTTP or HTTPS scheme and strip trailing slashes."""
    cleaned = base_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Invalid Larder-Ledger base URL scheme or host")
    return cleaned


def _parse_decimal(raw: object) -> Decimal:
    """Coerce numeric API field into a finite Decimal quantized to two decimals."""
    if raw is None or isinstance(raw, bool):
        return _ZERO
    try:
        dec = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return _ZERO
    if not dec.is_finite():
        return _ZERO
    return dec.quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _parse_iso_date(raw: object) -> date | None:
    """Parse an optional ISO YYYY-MM-DD date string safely."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError:
        return None


def _parse_item_row(raw: object) -> LarderItemSnapshot | None:
    """Safely coerce a single item summary JSON object from Larder-Ledger."""
    if not isinstance(raw, dict):
        return None
    slug = str(raw.get("slug") or "").strip()
    name = str(raw.get("name") or "").strip()
    base_unit = str(raw.get("base_unit") or "").strip().lower()
    if not slug or not name or base_unit not in {"g", "ml", "u"}:
        return None
    return LarderItemSnapshot(
        slug=slug,
        name=name,
        base_unit=base_unit,
        total_quantity=_parse_decimal(raw.get("total_quantity")),
        active_lot_count=int(raw.get("active_lot_count") or 0),
        earliest_expiry=_parse_iso_date(raw.get("earliest_expiry")),
    )


def _parse_optional_int(raw: object) -> int | None:
    """Parse an optional non-boolean integer field safely."""
    if isinstance(raw, int) and not isinstance(raw, bool):
        return int(raw)
    return None


def _parse_lot_row(raw: object) -> LarderExpiringLot | None:
    """Safely coerce a single expiring FEFO lot JSON object from Larder-Ledger."""
    if not isinstance(raw, dict):
        return None
    item_slug = str(raw.get("item_slug") or "").strip()
    base_unit = str(raw.get("base_unit") or "").strip().lower()
    if not item_slug or base_unit not in {"g", "ml", "u"}:
        return None
    return LarderExpiringLot(
        lot_id=int(raw.get("id") or 0),
        item_slug=item_slug,
        item_name=str(raw.get("item_name") or item_slug).strip(),
        base_unit=base_unit,
        quantity=_parse_decimal(raw.get("quantity")),
        expires_on=_parse_iso_date(raw.get("expires_on")),
        days_remaining=_parse_optional_int(raw.get("days_remaining")),
        urgency=str(raw.get("urgency") or "critical").strip().lower(),
    )


def _filter_lots_by_hours(
    lots: list[LarderExpiringLot],
    expiry_hours: int,
) -> list[LarderExpiringLot]:
    """Keep active positive lots expiring within the configured hour window."""
    cutoff_days = max(1, math.ceil(expiry_hours / 24))
    selected: list[LarderExpiringLot] = []
    for lot in lots:
        if lot.quantity <= _ZERO:
            continue
        if lot.days_remaining is None or 0 <= lot.days_remaining <= cutoff_days:
            selected.append(lot)
    return selected


def fetch_larder_items(
    base_url: str,
    *,
    timeout_seconds: float = 3.0,
    transport: httpx.BaseTransport | None = None,
) -> tuple[bool, list[LarderItemSnapshot], str | None]:
    """Fetch catalog stock summaries from Larder-Ledger GET /api/v1/items."""
    try:
        clean_url = _validate_base_url(base_url)
        with httpx.Client(timeout=httpx.Timeout(timeout_seconds), transport=transport) as client:
            resp = client.get(f"{clean_url}/api/v1/items")
            resp.raise_for_status()
            payload = resp.json()
        if not isinstance(payload, list):
            raise ValueError("Expected JSON list from Larder-Ledger /api/v1/items")
    except (httpx.HTTPError, ValueError) as exc:
        return False, [], str(exc)[:240]

    items = [parsed for row in payload if (parsed := _parse_item_row(row)) is not None]
    return True, items, None


def fetch_larder_expiring_lots(
    base_url: str,
    *,
    expiry_hours: int = 48,
    timeout_seconds: float = 3.0,
    transport: httpx.BaseTransport | None = None,
) -> tuple[bool, list[LarderExpiringLot], str | None]:
    """Fetch critical expiring FEFO lots from GET /api/v1/lots/radar?urgency=critical."""
    try:
        clean_url = _validate_base_url(base_url)
        with httpx.Client(timeout=httpx.Timeout(timeout_seconds), transport=transport) as client:
            resp = client.get(
                f"{clean_url}/api/v1/lots/radar",
                params={"urgency": "critical"},
            )
            resp.raise_for_status()
            payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("Expected JSON object from Larder-Ledger /api/v1/lots/radar")
        raw_lots = payload.get("lots")
        if not isinstance(raw_lots, list):
            raise ValueError("Missing lots list in Larder-Ledger /api/v1/lots/radar")
    except (httpx.HTTPError, ValueError) as exc:
        return False, [], str(exc)[:240]

    parsed_lots = [parsed for row in raw_lots if (parsed := _parse_lot_row(row)) is not None]
    return True, _filter_lots_by_hours(parsed_lots, expiry_hours), None


def fetch_larder_stock_snapshot(
    base_url: str,
    *,
    expiry_hours: int = 48,
    timeout_seconds: float = 3.0,
    transport: httpx.BaseTransport | None = None,
) -> LarderStockSnapshot:
    """Load items and critical FEFO lots together with graceful offline fallback."""
    items_ok, items, items_err = fetch_larder_items(
        base_url,
        timeout_seconds=timeout_seconds,
        transport=transport,
    )
    if not items_ok:
        return LarderStockSnapshot(larder_online=False, items=[], expiring_lots=[], error=items_err)

    lots_ok, lots, lots_err = fetch_larder_expiring_lots(
        base_url,
        expiry_hours=expiry_hours,
        timeout_seconds=timeout_seconds,
        transport=transport,
    )
    if not lots_ok:
        return LarderStockSnapshot(
            larder_online=False, items=items, expiring_lots=[], error=lots_err
        )

    return LarderStockSnapshot(larder_online=True, items=items, expiring_lots=lots, error=None)


def _extract_error_detail(response: httpx.Response) -> str:
    """Extract concise human-readable detail string from a failed HTTP response."""
    try:
        body: Any = response.json()
        if isinstance(body, dict) and body.get("detail"):
            return str(body["detail"])[:240]
    except ValueError:
        pass
    return f"HTTP {response.status_code}"


def _build_consume_outcome(
    response: httpx.Response,
    *,
    ingredient_name: str,
    item_slug: str,
    quantity: Decimal,
    base_unit: str,
    idempotency_key: str,
) -> LarderDeductionResult:
    """Map a Larder-Ledger POST /api/v1/movements/consume response to a domain result."""
    qty_float = float(quantity)
    if response.status_code in {200, 201}:
        body: dict[str, Any] = response.json() if isinstance(response.json(), dict) else {}
        replayed = response.status_code == 200 or bool(body.get("replayed"))
        remaining = _parse_decimal(body.get("remaining_stock"))
        return LarderDeductionResult(
            ingredient_name=ingredient_name,
            item_slug=item_slug,
            requested_quantity=qty_float,
            base_unit=base_unit,
            status="replayed" if replayed else "consumed",
            idempotency_key=idempotency_key,
            remaining_stock=float(remaining),
            detail="Idempotent replay" if replayed else "FEFO stock consumed",
        )

    detail = _extract_error_detail(response)
    if response.status_code in {409, 422}:
        return LarderDeductionResult(
            ingredient_name=ingredient_name,
            item_slug=item_slug,
            requested_quantity=qty_float,
            base_unit=base_unit,
            status="skipped_insufficient_stock",
            idempotency_key=idempotency_key,
            detail=detail,
        )
    return LarderDeductionResult(
        ingredient_name=ingredient_name,
        item_slug=item_slug,
        requested_quantity=qty_float,
        base_unit=base_unit,
        status="error",
        idempotency_key=idempotency_key,
        detail=detail,
    )


def consume_larder_item(
    base_url: str,
    *,
    item_slug: str,
    ingredient_name: str,
    quantity: Decimal,
    base_unit: str,
    event_id: str,
    idempotency_key: str,
    notes: str = "",
    timeout_seconds: float = 3.0,
    transport: httpx.BaseTransport | None = None,
) -> LarderDeductionResult:
    """Post an idempotent FEFO consume command to Larder-Ledger without throwing on outage."""
    quantized = quantity.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    safe_key = idempotency_key[:120]
    payload = {
        "item_slug": item_slug,
        "quantity": f"{quantized:.2f}",
        "correlation_id": event_id[:120],
        "idempotency_key": safe_key,
        "notes": notes[:500],
    }
    try:
        clean_url = _validate_base_url(base_url)
        with httpx.Client(timeout=httpx.Timeout(timeout_seconds), transport=transport) as client:
            resp = client.post(f"{clean_url}/api/v1/movements/consume", json=payload)
        return _build_consume_outcome(
            resp,
            ingredient_name=ingredient_name,
            item_slug=item_slug,
            quantity=quantized,
            base_unit=base_unit,
            idempotency_key=safe_key,
        )
    except httpx.HTTPError as exc:
        return LarderDeductionResult(
            ingredient_name=ingredient_name,
            item_slug=item_slug,
            requested_quantity=float(quantized),
            base_unit=base_unit,
            status="skipped_offline",
            idempotency_key=safe_key,
            detail=str(exc)[:240],
        )
    except ValueError as exc:
        return LarderDeductionResult(
            ingredient_name=ingredient_name,
            item_slug=item_slug,
            requested_quantity=float(quantized),
            base_unit=base_unit,
            status="error",
            idempotency_key=safe_key,
            detail=str(exc)[:240],
        )
