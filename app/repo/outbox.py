"""Persistence helpers for culinary.outbox_events (zero cross-schema FKs)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db_models import OutboxEventRecord


def find_outbox_event_by_key(session: Session, idempotency_key: str) -> OutboxEventRecord | None:
    """Look up an existing culinary outbox event by idempotency key."""
    stmt = select(OutboxEventRecord).where(OutboxEventRecord.idempotency_key == idempotency_key)
    return session.scalars(stmt).first()


def insert_outbox_event(
    session: Session,
    *,
    event_id: str,
    event_type: str,
    aggregate_id: str,
    idempotency_key: str | None,
    payload: dict[str, Any],
) -> OutboxEventRecord:
    """Insert and return a newly persisted outbox event row."""
    record = OutboxEventRecord(
        event_id=event_id,
        event_type=event_type,
        aggregate_id=aggregate_id,
        idempotency_key=idempotency_key,
        payload=payload,
    )
    session.add(record)
    session.flush()
    return record


def mark_outbox_event_result(
    session: Session,
    event_id: str,
    *,
    payload_updates: dict[str, Any],
    mark_published: bool,
) -> OutboxEventRecord | None:
    """Persist deduction outcomes into outbox payload and optionally mark published_at."""
    record = session.scalars(
        select(OutboxEventRecord).where(OutboxEventRecord.event_id == event_id)
    ).first()
    if record is None:
        return None
    merged = dict(record.payload or {})
    merged.update(payload_updates)
    record.payload = merged
    if mark_published and record.published_at is None:
        record.published_at = datetime.now(UTC)
    session.flush()
    return record
