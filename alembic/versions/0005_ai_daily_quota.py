"""Add culinary.ai_daily_quota table for multi-worker FinOps MISE_AI_DAILY_LIMIT persistence.

Revision ID: 0005_ai_daily_quota
Revises: 0004_recipe_allergen_overrides
Create Date: 2026-12-13 22:10:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_ai_daily_quota"
down_revision: str | Sequence[str] | None = "0004_recipe_allergen_overrides"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create culinary.ai_daily_quota idempotently across PostgreSQL and SQLite."""
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                """
                CREATE TABLE IF NOT EXISTS culinary.ai_daily_quota (
                    usage_date    date PRIMARY KEY,
                    request_count integer NOT NULL DEFAULT 0 CHECK (request_count >= 0),
                    updated_at    timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )
        return

    insp = inspect(bind)
    if not insp.has_table("ai_daily_quota"):
        op.create_table(
            "ai_daily_quota",
            sa.Column("usage_date", sa.Date(), primary_key=True),
            sa.Column(
                "request_count",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )


def downgrade() -> None:
    """Drop culinary.ai_daily_quota table."""
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("DROP TABLE IF EXISTS culinary.ai_daily_quota"))
        return

    insp = inspect(bind)
    if insp.has_table("ai_daily_quota"):
        op.drop_table("ai_daily_quota")
