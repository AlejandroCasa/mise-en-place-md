"""Automated Alembic migration chain integrity and SQLite WAL pragma tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.database import create_db_engine


def test_alembic_linear_revision_chain_and_full_roundtrip(tmp_path: Path) -> None:
    """Verify single-head linear Alembic graph and full upgrade -> downgrade -> upgrade cycle."""
    cfg = Config("alembic.ini")
    script_dir = ScriptDirectory.from_config(cfg)
    heads = script_dir.get_heads()
    assert len(heads) == 1
    assert heads[0] == "0006_recipe_cooked_outbox"

    revisions = [rev.revision for rev in script_dir.walk_revisions()]
    assert revisions == [
        "0006_recipe_cooked_outbox",
        "0005_ai_daily_quota",
        "0004_recipe_allergen_overrides",
        "0003_recipe_tested",
        "0002_ingredient_unit_cost",
        "0001_baseline",
    ]

    db_file = tmp_path / "migrations_chain.db"
    db_url = f"sqlite:///{db_file}"
    cfg.set_main_option("sqlalchemy.url", db_url)

    # 1. Upgrade to head (0006)
    command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    insp = inspect(eng)
    assert "outbox_events" in set(insp.get_table_names())
    assert "ai_daily_quota" in set(insp.get_table_names())
    assert "allergen_overrides" in {c["name"] for c in insp.get_columns("recipes")}
    assert "tested" in {c["name"] for c in insp.get_columns("recipes")}
    assert "unit_cost_eur" in {c["name"] for c in insp.get_columns("recipe_ingredients")}

    # 2. Stepwise downgrade 0006 -> 0005 -> 0004 -> 0003 -> 0002 -> 0001 -> base
    command.downgrade(cfg, "0005_ai_daily_quota")
    assert "outbox_events" not in set(inspect(eng).get_table_names())
    assert "ai_daily_quota" in set(inspect(eng).get_table_names())

    command.downgrade(cfg, "0004_recipe_allergen_overrides")
    assert "ai_daily_quota" not in set(inspect(eng).get_table_names())
    assert "allergen_overrides" in {c["name"] for c in inspect(eng).get_columns("recipes")}

    command.downgrade(cfg, "0003_recipe_tested")
    assert "allergen_overrides" not in {c["name"] for c in inspect(eng).get_columns("recipes")}
    assert "tested" in {c["name"] for c in inspect(eng).get_columns("recipes")}

    command.downgrade(cfg, "0002_ingredient_unit_cost")
    assert "tested" not in {c["name"] for c in inspect(eng).get_columns("recipes")}
    assert "unit_cost_eur" in {c["name"] for c in inspect(eng).get_columns("recipe_ingredients")}

    command.downgrade(cfg, "0001_baseline")
    assert "unit_cost_eur" not in {
        c["name"] for c in inspect(eng).get_columns("recipe_ingredients")
    }

    command.downgrade(cfg, "base")
    assert "recipes" not in set(inspect(eng).get_table_names())
    assert "ai_daily_quota" not in set(inspect(eng).get_table_names())

    # 3. Re-upgrade from empty DB back to head
    command.upgrade(cfg, "head")
    assert "outbox_events" in set(inspect(eng).get_table_names())
    assert "ai_daily_quota" in set(inspect(eng).get_table_names())
    assert "allergen_overrides" in {c["name"] for c in inspect(eng).get_columns("recipes")}
    assert "tested" in {c["name"] for c in inspect(eng).get_columns("recipes")}
    assert "unit_cost_eur" in {c["name"] for c in inspect(eng).get_columns("recipe_ingredients")}
    eng.dispose()


def test_sqlite_engine_enforces_wal_foreign_keys_and_busy_timeout(tmp_path: Path) -> None:
    """File-backed SQLite engine enables WAL journal mode, foreign_keys=ON, and busy_timeout."""
    db_file = tmp_path / "wal_check.db"
    eng = create_db_engine(f"sqlite:///{db_file}")

    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file}")
    command.upgrade(cfg, "head")

    with eng.connect() as conn:
        journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar_one()
        foreign_keys = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
        busy_timeout = conn.execute(text("PRAGMA busy_timeout")).scalar_one()
        assert str(journal_mode).lower() == "wal"
        assert int(foreign_keys) == 1
        assert int(busy_timeout) == 5000

        # Foreign keys ON must reject orphaned recipe_ingredients insert
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO recipe_ingredients (recipe_id, position, name, unit, ingredient_group, is_base_weight, notes) "
                    "VALUES (999999, 0, 'Orphan', 'g', 'Principal', 0, '')"
                )
            )
            conn.commit()
    eng.dispose()
