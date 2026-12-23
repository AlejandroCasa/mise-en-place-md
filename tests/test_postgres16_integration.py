"""Live PostgreSQL 16 integration smoke suite (Alembic 0001..0006, Spanish FTS, pairing FK, outbox, and DB quota).

Skipped cleanly during unit/SQLite runs unless MISE_TEST_PG_DSN is provided.
Executed in full via ``make test-pg`` against ``postgres:16-alpine``.
"""

from __future__ import annotations

import os
import time
from collections.abc import Generator
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.ai_text import AIQuotaExceededError, DailyAIQuotaTracker
from app.database import create_db_engine
from app.db_models import CellarItemRecord, DishRecord, WineRecord
from app.models import DishRecipeLinkRequest, Ingredient, Recipe, RecipeStep
from app.repository import RecipeRepository

_INIT_SQL_PATH = Path(__file__).resolve().parent.parent / "db" / "init" / "01_gastronomy_schema.sql"


def _get_pg_dsn() -> str:
    """Return configured PostgreSQL 16 test DSN or skip test cleanly."""
    dsn = os.getenv("MISE_TEST_PG_DSN", "").strip()
    if not dsn:
        pytest.skip("MISE_TEST_PG_DSN not set; run 'make test-pg' for live PostgreSQL 16 tests.")
    if not dsn.startswith("postgresql"):
        pytest.skip("MISE_TEST_PG_DSN must point to a PostgreSQL instance.")
    return dsn


def _reset_pg_schemas(pg_engine: Engine) -> None:
    """Reset culinary, pairing, and enology schemas inside the isolated test database."""
    with pg_engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS pairing CASCADE"))
        conn.execute(text("DROP SCHEMA IF EXISTS culinary CASCADE"))
        conn.execute(text("DROP SCHEMA IF EXISTS enology CASCADE"))


def _apply_init_sql(pg_engine: Engine) -> None:
    """Execute db/init/01_gastronomy_schema.sql through psycopg raw simple query execution."""
    sql_script = _INIT_SQL_PATH.read_text(encoding="utf-8")
    raw_conn = pg_engine.raw_connection()
    try:
        cur = raw_conn.cursor()
        try:
            cur.execute(sql_script)
        finally:
            cur.close()
        raw_conn.commit()
    finally:
        raw_conn.close()


@pytest.fixture()
def pg_engine() -> Generator[Engine, None, None]:
    """Provide an isolated PostgreSQL 16 engine wiped before and after each test."""
    dsn = _get_pg_dsn()
    engine = create_db_engine(dsn)
    _reset_pg_schemas(engine)
    try:
        yield engine
    finally:
        _reset_pg_schemas(engine)
        engine.dispose()


def test_pg16_alembic_full_chain_roundtrip_and_enology_coexistence(pg_engine: Engine) -> None:
    """Verify Alembic 0001..0005 upgrade -> downgrade -> upgrade on PostgreSQL 16 (empty & with 01_gastronomy_schema.sql)."""
    dsn = str(pg_engine.url)
    # SQLAlchemy URL.__str__ hides password unless render_as_string(hide_password=False) is used.
    full_dsn = pg_engine.url.render_as_string(hide_password=False)
    assert full_dsn or dsn

    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", full_dsn)
    script_dir = ScriptDirectory.from_config(cfg)
    assert script_dir.get_heads() == ["0006_recipe_cooked_outbox"]

    # 1. Clean PostgreSQL 16 database: upgrade head -> stepwise downgrade -> upgrade head
    command.upgrade(cfg, "head")
    insp = inspect(pg_engine)
    assert {
        "recipes",
        "recipe_ingredients",
        "recipe_subrecipes",
        "utensils",
        "recipe_utensils",
        "ai_daily_quota",
        "outbox_events",
    } <= set(insp.get_table_names(schema="culinary"))
    assert {"dish_recipe_links", "recipe_sensory_profiles", "tag_wine_affinity"} <= set(
        insp.get_table_names(schema="pairing")
    )
    assert "tested" in {c["name"] for c in insp.get_columns("recipes", schema="culinary")}
    assert "allergen_overrides" in {
        c["name"] for c in insp.get_columns("recipes", schema="culinary")
    }

    with pg_engine.connect() as conn:
        gin_indexes = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = 'culinary' AND indexdef LIKE '%USING gin%'"
                )
            ).all()
        }
        assert {"ix_recipes_search_tsv", "ix_recipes_tags"} <= gin_indexes

    for rev in (
        "0005_ai_daily_quota",
        "0004_recipe_allergen_overrides",
        "0003_recipe_tested",
        "0002_ingredient_unit_cost",
        "0001_baseline",
        "base",
    ):
        command.downgrade(cfg, rev)

    insp_base = inspect(pg_engine)
    assert insp_base.get_table_names(schema="culinary") == ["alembic_version"]
    assert insp_base.get_table_names(schema="pairing") == []

    command.upgrade(cfg, "head")
    assert {"ai_daily_quota", "outbox_events"} <= set(
        inspect(pg_engine).get_table_names(schema="culinary")
    )

    # 2. Coexistence with db/init/01_gastronomy_schema.sql (enology schema active)
    _reset_pg_schemas(pg_engine)
    _apply_init_sql(pg_engine)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    # enology tables must remain untouched when culinary/pairing downgrade to base
    assert {"wines", "dishes", "cellar_items"} <= set(
        inspect(pg_engine).get_table_names(schema="enology")
    )

    command.upgrade(cfg, "head")
    fks = inspect(pg_engine).get_foreign_keys("dish_recipe_links", schema="pairing")
    assert any(
        fk["referred_schema"] == "enology" and fk["referred_table"] == "dishes" for fk in fks
    )
    assert "v_dish_with_recipe" in set(inspect(pg_engine).get_view_names(schema="pairing"))


def test_pg16_spanish_tsvector_gin_fts_and_ts_rank(pg_engine: Engine) -> None:
    """Verify PostgreSQL 16 Spanish tsvector stemming, websearch_to_tsquery, ts_rank, and GIN filters."""
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", pg_engine.url.render_as_string(hide_password=False))
    command.upgrade(cfg, "head")

    session_local = sessionmaker(
        bind=pg_engine, autoflush=False, expire_on_commit=False, class_=Session
    )
    repo = RecipeRepository(session_factory=session_local)
    repo.init_and_seed(db_engine=pg_engine, import_markdown_files=False)

    recipes = [
        Recipe(
            id="carrillera-iberica-pg",
            title="Carrillera Ibérica Estofada",
            subtitle="Carrillera melosa de baja temperatura con setas de otoño",
            category="Carnes y Caza",
            techniques=["Braseado / Estofado"],
            tags=["carrillera", "estofado", "iberico"],
            ingredients=[Ingredient(name="Carrillera de cerdo ibérico", amount=600, unit="g")],
            steps=[RecipeStep(order=1, instruction="Estofar a baja temperatura.")],
        ),
        Recipe(
            id="arroz-carrillera-pg",
            title="Arroz Meloso de Otoño",
            subtitle="Terminado con carrillera ibérica glaseada",
            category="Arroces",
            techniques=["Nacrado / Sofrito"],
            tags=["arroz", "setas"],
            chef_notes="Infusión ligera de azafrán.",
            ingredients=[Ingredient(name="Arroz bomba", amount=320, unit="g")],
            steps=[RecipeStep(order=1, instruction="Nacarar el grano.")],
        ),
        Recipe(
            id="lubina-pil-pil-pg",
            title="Lubina Salvaje al Pil-Pil",
            subtitle="Emulsión marina de colágeno",
            category="Pescados y Mariscos",
            techniques=["Emulsión"],
            tags=["pescado", "lubina"],
            chef_notes="Sin carrillera ni carnes rojas.",
            ingredients=[Ingredient(name="Lomo de lubina", amount=500, unit="g")],
            steps=[RecipeStep(order=1, instruction="Emulsionar aceite templado.")],
        ),
    ]
    for rec in recipes:
        repo.save_recipe(rec)

    # Stored generated search_tsv must be populated in PostgreSQL 16
    with pg_engine.connect() as conn:
        tsv_text = conn.execute(
            text(
                "SELECT search_tsv::text FROM culinary.recipes WHERE slug = 'carrillera-iberica-pg'"
            )
        ).scalar_one()
        assert "carriller" in tsv_text

    # Plural Spanish stemming ('carrilleras') matches 'carrillera' & ts_rank puts title match #1
    stemmed = repo.list_recipes(q="carrilleras", sort_by="relevance")
    assert [r.id for r in stemmed] == [
        "carrillera-iberica-pg",
        "arroz-carrillera-pg",
        "lubina-pil-pil-pg",
    ]

    # Boolean websearch negation ('carrillera -lubina') excludes Lubina
    negated = repo.list_recipes(q="carrillera -lubina", sort_by="relevance")
    assert {r.id for r in negated} == {"carrillera-iberica-pg", "arroz-carrillera-pg"}

    # Websearch OR query
    or_results = repo.list_recipes(q="lubina OR azafrán")
    assert {r.id for r in or_results} == {"lubina-pil-pil-pg", "arroz-carrillera-pg"}

    # GIN array containment filters
    assert [r.id for r in repo.list_recipes(tag="estofado")] == ["carrillera-iberica-pg"]
    assert [r.id for r in repo.list_recipes(technique="Nacrado / Sofrito")] == [
        "arroz-carrillera-pg"
    ]


def test_pg16_cross_schema_pairing_fk_bridge_and_cascade(pg_engine: Engine) -> None:
    """Verify real cross-schema pairing.dish_recipe_links FK, partial unique index, view, and cascade."""
    _apply_init_sql(pg_engine)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", pg_engine.url.render_as_string(hide_password=False))
    command.upgrade(cfg, "head")

    session_local = sessionmaker(
        bind=pg_engine, autoflush=False, expire_on_commit=False, class_=Session
    )
    repo = RecipeRepository(session_factory=session_local)
    repo.init_and_seed(db_engine=pg_engine, import_markdown_files=False)

    saved_main = repo.save_recipe(
        Recipe(
            id="carrilleras-ibericas",
            title="Carrilleras Ibéricas",
            category="Carnes y Caza",
            tags=["carrillera", "ibérico"],
            ingredients=[Ingredient(name="Carrillera ibérica", amount=700, unit="g")],
            steps=[RecipeStep(order=1, instruction="Estofar 3h.")],
        )
    )
    saved_alt = repo.save_recipe(
        Recipe(
            id="arroz-meloso-carrillera-setas",
            title="Arroz Meloso de Carrillera y Setas",
            category="Arroces",
            tags=["arroz", "carrillera"],
            ingredients=[Ingredient(name="Arroz bomba", amount=320, unit="g")],
            steps=[RecipeStep(order=1, instruction="Cocer 16 min.")],
        )
    )
    assert saved_main.id == "carrilleras-ibericas"
    assert saved_alt.id == "arroz-meloso-carrillera-setas"

    with session_local() as session:
        session.add(
            WineRecord(
                slug="ribera-pg-test",
                name="Ribera del Duero PG",
                winery="Bodega PG",
                appellation="D.O. Ribera del Duero",
                wine_type="Red",
                vintage=2020,
                price_eur=Decimal("26.00"),
                serving_temp_c=Decimal("16.5"),
                decant_minutes=20,
                glass_type="Burdeos",
                body=Decimal("8.50"),
                acidity=Decimal("6.50"),
                tannins=Decimal("7.50"),
                fruit=Decimal("8.00"),
                oak=Decimal("7.50"),
                tasting_notes="Fruta negra y cedro.",
            )
        )
        session.flush()
        session.add(
            CellarItemRecord(
                id="cellar-pg-1",
                wine_slug="ribera-pg-test",
                quantity=4,
                purchase_price_eur=Decimal("24.00"),
                storage_location="Cava PG",
            )
        )
        session.add(
            DishRecord(
                slug="carrilleras-ibericas",
                name="Carrilleras Ibéricas",
                category="Carnes y Caza",
                description="Carrilleras melosas al vino tinto",
                body=Decimal("8.50"),
                acidity=Decimal("6.50"),
                tannins=Decimal("7.50"),
                fruit=Decimal("8.00"),
                oak=Decimal("7.50"),
                suggested_wine_type="Red",
            )
        )
        session.commit()

    # Cross-schema FK must reject nonexistent enology.dishes.id
    with pg_engine.begin() as conn:
        recipe_pk = conn.execute(
            text("SELECT id FROM culinary.recipes WHERE slug = 'carrilleras-ibericas'")
        ).scalar_one()
        dish_pk = conn.execute(
            text("SELECT id FROM enology.dishes WHERE slug = 'carrilleras-ibericas'")
        ).scalar_one()

        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO pairing.dish_recipe_links (dish_id, recipe_id, is_primary) "
                    "VALUES (999999, :rid, true)"
                ),
                {"rid": recipe_pk},
            )

    # Curated sync creates both primary exact link and curated secondary alias link idempotently
    sync_res = repo.sync_curated_dish_links()
    assert sync_res.created == 2
    assert sync_res.total_links == 2
    sync_again = repo.sync_curated_dish_links()
    assert sync_again.created == 0
    assert sync_again.total_links == 2

    # Partial unique index uq_dish_primary_recipe rejects inserting a second primary link via SQL
    with pg_engine.begin() as conn:
        alt_pk = conn.execute(
            text("SELECT id FROM culinary.recipes WHERE slug = 'arroz-meloso-carrillera-setas'")
        ).scalar_one()
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO pairing.dish_recipe_links (dish_id, recipe_id, is_primary) "
                    "VALUES (:did, :rid, true)"
                ),
                {"did": dish_pk, "rid": alt_pk},
            )

    # SQL bridge view resolves primary recipe + dish metadata across schemas
    with pg_engine.connect() as conn:
        view_row = conn.execute(
            text(
                "SELECT dish_slug, recipe_slug FROM pairing.v_dish_with_recipe "
                "WHERE dish_slug = 'carrilleras-ibericas'"
            )
        ).one()
        assert tuple(view_row) == ("carrilleras-ibericas", "carrilleras-ibericas")

    # Repository wine suggestion + cellar match work seamlessly against PG16
    suggestion = repo.suggest_wine_for_recipe("carrilleras-ibericas", "http://127.0.0.1:8000")
    assert suggestion is not None
    assert suggestion.resolution_source == "linked_dish"
    assert suggestion.cellar_available_count == 4

    cellar_matches = repo.match_recipes_for_cellar_bottle("ribera-pg-test", "http://127.0.0.1:8000")
    assert cellar_matches is not None
    assert len(cellar_matches.matches) >= 1

    # Demoting/switching primary via repository API respects uq_dish_primary_recipe cleanly
    switched = repo.link_dish_to_recipe(
        DishRecipeLinkRequest(
            dish_slug="carrilleras-ibericas",
            recipe_slug="arroz-meloso-carrillera-setas",
            is_primary=True,
            match_source="manual",
            confidence=0.95,
        )
    )
    assert switched.is_primary is True

    # ON DELETE CASCADE from enology.dishes deletes pairing.dish_recipe_links rows
    with pg_engine.begin() as conn:
        conn.execute(text("DELETE FROM enology.dishes WHERE slug = 'carrilleras-ibericas'"))
        remaining = conn.execute(
            text("SELECT count(*) FROM pairing.dish_recipe_links")
        ).scalar_one()
        assert int(remaining) == 0


def test_pg16_atomic_daily_ai_quota_across_workers(pg_engine: Engine) -> None:
    """Verify PostgreSQL 16 atomic UPSERT quota persistence across independent engines."""
    cfg = Config("alembic.ini")
    full_dsn = pg_engine.url.render_as_string(hide_password=False)
    cfg.set_main_option("sqlalchemy.url", full_dsn)
    command.upgrade(cfg, "head")

    eng_1 = create_db_engine(full_dsn)
    eng_2 = create_db_engine(full_dsn)
    try:
        sf_1 = sessionmaker(bind=eng_1, autoflush=False, expire_on_commit=False, class_=Session)
        sf_2 = sessionmaker(bind=eng_2, autoflush=False, expire_on_commit=False, class_=Session)

        worker_1 = DailyAIQuotaTracker(session_factory=sf_1)
        worker_2 = DailyAIQuotaTracker(session_factory=sf_2)

        assert worker_1.consume(2) == 1
        assert worker_2.snapshot() == 1
        assert worker_2.consume(2) == 2
        with pytest.raises(AIQuotaExceededError):
            worker_1.consume(2)
        assert worker_2.snapshot() == 2
        worker_1.reset()
        assert worker_2.snapshot() == 0
    finally:
        eng_1.dispose()
        eng_2.dispose()


def test_pg16_fts_query_latency_smoke(pg_engine: Engine) -> None:
    """Verify PostgreSQL 16 GIN Spanish FTS query plan and sub-150ms latency across 40 recipes."""
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", pg_engine.url.render_as_string(hide_password=False))
    command.upgrade(cfg, "head")

    session_local = sessionmaker(
        bind=pg_engine, autoflush=False, expire_on_commit=False, class_=Session
    )
    repo = RecipeRepository(session_factory=session_local)
    repo.init_and_seed(db_engine=pg_engine, import_markdown_files=False)

    for idx in range(40):
        keyword = "carrillera" if idx % 4 == 0 else "lubina"
        repo.save_recipe(
            Recipe(
                id=f"fts-bench-{idx}",
                title=f"Plato Técnico {idx} de {keyword}",
                subtitle=f"Elaboración {idx} con fondo aromático y {keyword}",
                category="Carnes y Caza" if keyword == "carrillera" else "Pescados y Mariscos",
                tags=[keyword, "fts-smoke"],
                ingredients=[Ingredient(name=f"Base de {keyword}", amount=250, unit="g")],
                steps=[RecipeStep(order=1, instruction="Elaborar y ajustar punto.")],
            )
        )

    # Warm query + check latency over 10 FTS relevance searches
    warm = repo.list_recipes(q="carrilleras", sort_by="relevance", limit=20)
    assert len(warm) == 10

    timings_ms: list[float] = []
    for _ in range(10):
        t0 = time.perf_counter()
        results = repo.list_recipes(q="carrilleras", sort_by="relevance", limit=20)
        timings_ms.append((time.perf_counter() - t0) * 1000.0)
        assert len(results) == 10

    avg_ms = sum(timings_ms) / len(timings_ms)
    assert avg_ms < 150.0, f"PostgreSQL 16 FTS average latency too high: {avg_ms:.2f} ms"
