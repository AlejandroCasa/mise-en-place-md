"""Add culinary.outbox_events table for culinary.recipe_cooked domain events.

Revision ID: 0006_recipe_cooked_outbox
Revises: 0005_ai_daily_quota
Create Date: 2026-12-23 22:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006_recipe_cooked_outbox"
down_revision: str | Sequence[str] | None = "0005_ai_daily_quota"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create culinary.outbox_events idempotently across PostgreSQL and SQLite (zero cross-schema FKs)."""
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                """
                CREATE TABLE IF NOT EXISTS culinary.outbox_events (
                    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    event_id        text NOT NULL UNIQUE,
                    event_type      text NOT NULL,
                    aggregate_id    text NOT NULL,
                    idempotency_key text UNIQUE,
                    payload         jsonb NOT NULL DEFAULT '{}'::jsonb,
                    created_at      timestamptz NOT NULL DEFAULT now(),
                    published_at    timestamptz
                )
                """
            )
        )
        op.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_outbox_events_event_type "
                "ON culinary.outbox_events (event_type)"
            )
        )
        op.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_outbox_events_aggregate_id "
                "ON culinary.outbox_events (aggregate_id)"
            )
        )
        op.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_outbox_events_pending "
                "ON culinary.outbox_events (created_at) WHERE published_at IS NULL"
            )
        )
        return

    insp = inspect(bind)
    if not insp.has_table("outbox_events"):
        json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
        op.create_table(
            "outbox_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("event_id", sa.Text(), nullable=False, unique=True),
            sa.Column("event_type", sa.Text(), nullable=False),
            sa.Column("aggregate_id", sa.Text(), nullable=False),
            sa.Column("idempotency_key", sa.Text(), nullable=True, unique=True),
            sa.Column(
                "payload",
                json_type,
                nullable=False,
                server_default=sa.text("'{}'"),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_outbox_events_event_type", "outbox_events", ["event_type"])
        op.create_index("ix_outbox_events_aggregate_id", "outbox_events", ["aggregate_id"])


def downgrade() -> None:
    """Drop culinary.outbox_events table."""
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("DROP TABLE IF EXISTS culinary.outbox_events"))
        return

    insp = inspect(bind)
    if insp.has_table("outbox_events"):
        op.drop_table("outbox_events")
