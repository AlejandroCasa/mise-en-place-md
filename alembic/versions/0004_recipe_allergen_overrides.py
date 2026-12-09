"""Add allergen_overrides JSONB/JSON column to culinary.recipes for EU-14 chef overrides.

Revision ID: 0004_recipe_allergen_overrides
Revises: 0003_recipe_tested
Create Date: 2026-12-09 22:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_recipe_allergen_overrides"
down_revision: str | Sequence[str] | None = "0003_recipe_tested"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add allergen_overrides column to recipes idempotently."""
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                "ALTER TABLE culinary.recipes "
                "ADD COLUMN IF NOT EXISTS allergen_overrides jsonb NOT NULL DEFAULT '{}'::jsonb"
            )
        )
        return

    insp = inspect(bind)
    if insp.has_table("recipes"):
        cols = {col["name"] for col in insp.get_columns("recipes")}
        if "allergen_overrides" not in cols:
            op.add_column(
                "recipes",
                sa.Column(
                    "allergen_overrides",
                    sa.JSON(),
                    nullable=False,
                    server_default=sa.text("'{}'"),
                ),
            )


def downgrade() -> None:
    """Remove allergen_overrides column from recipes."""
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("ALTER TABLE culinary.recipes DROP COLUMN IF EXISTS allergen_overrides"))
        return

    insp = inspect(bind)
    if insp.has_table("recipes"):
        cols = {col["name"] for col in insp.get_columns("recipes")}
        if "allergen_overrides" in cols:
            with op.batch_alter_table("recipes") as batch_op:
                batch_op.drop_column("allergen_overrides")
