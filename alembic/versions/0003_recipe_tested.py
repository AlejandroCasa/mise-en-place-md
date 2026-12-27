"""Add tested boolean flag to culinary.recipes to mark recipes cooked/verified by the chef.

Revision ID: 0003_recipe_tested
Revises: 0002_ingredient_unit_cost
Create Date: 2026-12-02 16:05:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_recipe_tested"
down_revision: str | Sequence[str] | None = "0002_ingredient_unit_cost"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add tested column to recipes idempotently."""
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                "ALTER TABLE culinary.recipes "
                "ADD COLUMN IF NOT EXISTS tested boolean NOT NULL DEFAULT false"
            )
        )
        return

    insp = inspect(bind)
    if insp.has_table("recipes"):
        cols = {col["name"] for col in insp.get_columns("recipes")}
        if "tested" not in cols:
            op.add_column(
                "recipes",
                sa.Column(
                    "tested",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                ),
            )


def downgrade() -> None:
    """Remove tested column from recipes."""
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("ALTER TABLE culinary.recipes DROP COLUMN IF EXISTS tested"))
        return

    insp = inspect(bind)
    if insp.has_table("recipes"):
        cols = {col["name"] for col in insp.get_columns("recipes")}
        if "tested" in cols:
            with op.batch_alter_table("recipes") as batch_op:
                batch_op.drop_column("tested")
