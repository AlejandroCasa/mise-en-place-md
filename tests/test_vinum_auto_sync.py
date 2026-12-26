"""Tests for automatic Mise en Place -> Vinum Pulse dish projection and cleanup."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import app.main as main_module
from app.database import create_db_engine
from app.db_models import (
    DishRecipeLinkRecord,
    DishRecord,
    RecipeRecord,
    RecipeSensoryProfileRecord,
    WineRecord,
)
from app.models import Ingredient, Recipe, RecipeStep
from app.repo.vinum_sync import is_excluded_subrecipe, translate_recipe_category
from app.repository import RecipeRepository


@contextmanager
def _isolated_vinum_env(
    monkeypatch: pytest.MonkeyPatch,
    *,
    seed_curated_dish: bool = True,
) -> Iterator[tuple[TestClient, sessionmaker[Session], RecipeRepository]]:
    """Create isolated SQLite DB optionally seeded with Vinum Pulse enology catalog."""
    test_engine = create_db_engine("sqlite:///:memory:")
    test_session_local = sessionmaker(
        bind=test_engine,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )
    test_repo = RecipeRepository(session_factory=test_session_local)
    test_repo.init_and_seed(db_engine=test_engine, import_markdown_files=False)

    if seed_curated_dish:
        with test_session_local() as session:
            session.add(
                WineRecord(
                    slug="manzanilla-pasada",
                    name="Manzanilla Pasada",
                    winery="Bodegas Sanlúcar",
                    appellation="D.O. Manzanilla-Sanlúcar de Barrameda",
                    country="España",
                    classification="D.O.",
                    wine_type="Fortified",
                    vintage=2022,
                    price_eur=Decimal("16.50"),
                    serving_temp_c=Decimal("9.0"),
                    decant_minutes=0,
                    glass_type="Catavinos",
                    body=Decimal("5.50"),
                    acidity=Decimal("8.50"),
                    tannins=Decimal("1.50"),
                    fruit=Decimal("6.50"),
                    oak=Decimal("4.50"),
                    tasting_notes="Salino, almendra y flor",
                    tagline="Aperitivo gaditano",
                )
            )
            session.add(
                DishRecord(
                    slug="gilda-antxoa-piparra",
                    name="Gilda donostiarra de anchoa del Cantábrico y piparra",
                    category="Tapas y Pintxos",
                    description="Clásico pintxo vasco curado por Vinum Pulse",
                    body=Decimal("5.00"),
                    acidity=Decimal("8.80"),
                    tannins=Decimal("1.50"),
                    fruit=Decimal("6.00"),
                    oak=Decimal("2.00"),
                    suggested_wine_type="Fortified",
                )
            )
            session.commit()

    real_init = test_repo.init_and_seed
    monkeypatch.setattr(main_module, "engine", test_engine)
    monkeypatch.setattr(main_module, "SessionLocal", test_session_local)
    monkeypatch.setattr(main_module, "repository", test_repo)
    monkeypatch.setattr(main_module, "ensure_directories", lambda: None)
    monkeypatch.setattr(main_module, "seed_initial_data", lambda: None)
    monkeypatch.setattr(
        test_repo,
        "init_and_seed",
        lambda db_engine, import_markdown_files=True: real_init(
            db_engine,
            import_markdown_files=False,
        ),
    )

    with TestClient(main_module.app) as client:
        yield client, test_session_local, test_repo


def _gilda_payload(
    *,
    slug: str = "gilda-gel-vermut-kikos",
    title: str = "Gilda en Cuchara con Gel Fluido de Vermut y Polvo de Kikos",
    is_subrecipe: bool = False,
) -> dict[str, Any]:
    return {
        "id": slug,
        "title": title,
        "subtitle": "Interpretación en cuchara con anchoa, piparra y gel fluido de vermut",
        "category": "Tapas y Pintxos",
        "is_subrecipe": is_subrecipe,
        "difficulty": 3,
        "rating": 4.8,
        "servings": 4,
        "yield_unit": "raciones",
        "tags": ["gilda", "aperitivo", "vermut"],
        "ingredients": [
            {"name": "Anchoas del Cantábrico", "amount": 8, "unit": "ud"},
            {"name": "Piparras de Ibarra", "amount": 8, "unit": "ud"},
            {"name": "Vermut rojo reserva", "amount": 150, "unit": "ml"},
        ],
        "steps": [
            {"order": 1, "title": "Montaje", "instruction": "Emplatar en cuchara fría."},
        ],
    }


def test_new_recipe_auto_projects_to_vinum_dish_and_updates_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Creating, updating, and deleting a recipe mirrors cleanly into enology.dishes."""
    with _isolated_vinum_env(monkeypatch) as (client, session_local, _repo):
        resp = client.post("/api/recipes", json=_gilda_payload())
        assert resp.status_code == 200
        slug = resp.json()["id"]
        assert slug == "gilda-gel-vermut-kikos"

        with session_local() as session:
            dish = session.scalars(select(DishRecord).where(DishRecord.slug == slug)).first()
            assert dish is not None
            assert dish.name == "Gilda en Cuchara con Gel Fluido de Vermut y Polvo de Kikos"
            assert dish.category == "Tapas y Pintxos"
            assert dish.suggested_wine_type in {"Sparkling", "Fortified"}
            assert Decimal("1.00") <= dish.body <= Decimal("10.00")
            assert Decimal("1.00") <= dish.acidity <= Decimal("10.00")

            link = session.scalars(
                select(DishRecipeLinkRecord).where(DishRecipeLinkRecord.dish_id == dish.id)
            ).first()
            assert link is not None
            assert link.is_primary is True
            assert link.match_source == "tag_inferred"

        # Updating recipe metadata updates the auto-projected Vinum Pulse dish
        updated = _gilda_payload(title="Gilda en Cuchara de Vermut (v2)")
        updated["subtitle"] = "Versión revisada con aceite de piparra"
        upd_resp = client.put(f"/api/recipes/{slug}", json=updated)
        assert upd_resp.status_code == 200

        with session_local() as session:
            dish = session.scalars(select(DishRecord).where(DishRecord.slug == slug)).one()
            assert dish.name == "Gilda en Cuchara de Vermut (v2)"
            assert dish.description == "Versión revisada con aceite de piparra"

        # Flipping is_subrecipe=True removes the auto-projected dish from La Carte
        sub_payload = _gilda_payload(title="Gilda Base", is_subrecipe=True)
        assert client.put(f"/api/recipes/{slug}", json=sub_payload).status_code == 200
        with session_local() as session:
            assert (
                session.scalars(select(DishRecord).where(DishRecord.slug == slug)).first() is None
            )

        # Flipping back to main dish re-creates it, then deleting the recipe removes it cleanly
        assert client.put(f"/api/recipes/{slug}", json=_gilda_payload()).status_code == 200
        with session_local() as session:
            assert (
                session.scalars(select(DishRecord).where(DishRecord.slug == slug)).first()
                is not None
            )

        assert client.delete(f"/api/recipes/{slug}").status_code == 200
        with session_local() as session:
            assert (
                session.scalars(select(DishRecord).where(DishRecord.slug == slug)).first() is None
            )
            # Curated Vinum Pulse dish remains untouched
            assert (
                session.scalars(
                    select(DishRecord).where(DishRecord.slug == "gilda-antxoa-piparra")
                ).first()
                is not None
            )


def test_import_endpoint_auto_registers_demo_recipe_in_vinum_pulse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Importing a recipe via POST /api/recipes/import automatically registers it in enology.dishes."""
    with _isolated_vinum_env(monkeypatch) as (client, session_local, _repo):
        demo_md = client.get("/api/recipes/import/template").text
        imp_resp = client.post(
            "/api/recipes/import",
            json={
                "items": [{"content": demo_md, "filename": "merluza.md", "format": "markdown"}],
                "dry_run": False,
                "on_conflict": "rename",
            },
        )
        assert imp_resp.status_code == 200
        assert imp_resp.json()["imported_count"] == 1
        slug = imp_resp.json()["items"][0]["resolved_slug"]

        with session_local() as session:
            dish = session.scalars(select(DishRecord).where(DishRecord.slug == slug)).first()
            assert dish is not None
            assert dish.category == "Pescados y Mariscos"
            assert dish.suggested_wine_type == "White"

        links = client.get("/api/pairing/links").json()
        assert any(
            row["dish_slug"] == slug
            and row["recipe_slug"] == slug
            and row["match_source"] == "tag_inferred"
            for row in links
        )


def test_subrecipes_excluded_and_curated_dishes_never_overwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sub-recipes stay out of Vinum Pulse and curated dish profiles are strictly preserved."""
    with _isolated_vinum_env(monkeypatch) as (client, session_local, _repo):
        sub_resp = client.post(
            "/api/recipes",
            json={
                "id": "fondo-oscuro-base",
                "title": "Fondo Oscuro de Ternera",
                "category": "Fondo / Base",
                "is_subrecipe": True,
                "servings": 1000,
                "yield_unit": "ml",
                "ingredients": [{"name": "Huesos de ternera", "amount": 1000, "unit": "g"}],
                "steps": [{"order": 1, "instruction": "Cocer 6 horas."}],
            },
        )
        assert sub_resp.status_code == 200

        # Create a recipe matching an already curated Vinum Pulse dish slug
        curated_resp = client.post(
            "/api/recipes",
            json=_gilda_payload(
                slug="gilda-antxoa-piparra",
                title="Mi Gilda Casera",
            ),
        )
        assert curated_resp.status_code == 200

        with session_local() as session:
            assert (
                session.scalars(
                    select(DishRecord).where(DishRecord.slug == "fondo-oscuro-base")
                ).first()
                is None
            )
            curated_dish = session.scalars(
                select(DishRecord).where(DishRecord.slug == "gilda-antxoa-piparra")
            ).one()
            # Curated name, description, and sensory profile must remain untouched
            assert curated_dish.name == "Gilda donostiarra de anchoa del Cantábrico y piparra"
            assert curated_dish.description == "Clásico pintxo vasco curado por Vinum Pulse"
            assert curated_dish.body == Decimal("5.00")

        # Deleting the recipe linked to a curated dish must NOT delete the curated dish
        assert client.delete("/api/recipes/gilda-antxoa-piparra").status_code == 200
        with session_local() as session:
            assert (
                session.scalars(
                    select(DishRecord).where(DishRecord.slug == "gilda-antxoa-piparra")
                ).first()
                is not None
            )


def test_pairing_sync_backfills_preexisting_unlinked_recipes_and_respects_sensory_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/pairing/sync backfills unlinked recipes once enology.dishes is seeded."""
    with _isolated_vinum_env(monkeypatch, seed_curated_dish=False) as (
        client,
        session_local,
        repo,
    ):
        # Save recipe BEFORE Vinum Pulse seeds enology.dishes -> no dish yet
        created = repo.save_recipe(
            Recipe(
                id="gilda-gel-vermut-kikos",
                title="Gilda en Cuchara con Gel Fluido de Vermut y Polvo de Kikos",
                subtitle="",
                chef_notes="Servir recién montada en cuchara fría.",
                category="Principal",
                tags=["gilda", "vermut"],
                ingredients=[Ingredient(name="Anchoa del Cantábrico", amount=8, unit="ud")],
                steps=[RecipeStep(order=1, instruction="Montar en cuchara.")],
            )
        )
        assert created.id == "gilda-gel-vermut-kikos"

        with session_local() as session:
            assert session.scalars(select(DishRecord)).all() == []
            rec = session.scalars(
                select(RecipeRecord).where(RecipeRecord.slug == "gilda-gel-vermut-kikos")
            ).one()
            session.add(
                RecipeSensoryProfileRecord(
                    recipe_id=rec.id,
                    dominant_wine_type="Fortified",
                    body=Decimal("5.20"),
                    acidity=Decimal("8.90"),
                    tannins=Decimal("1.50"),
                    fruit=Decimal("6.40"),
                    oak=Decimal("3.80"),
                    source="manual",
                )
            )
            # Now simulate Vinum Pulse seeding at least one curated dish
            session.add(
                DishRecord(
                    slug="gilda-antxoa-piparra",
                    name="Gilda clásica",
                    category="Tapas y Pintxos",
                    description="Plato curado",
                    body=Decimal("5.00"),
                    acidity=Decimal("8.50"),
                    tannins=Decimal("1.50"),
                    fruit=Decimal("6.00"),
                    oak=Decimal("2.00"),
                    suggested_wine_type="Fortified",
                )
            )
            session.commit()

        sync1 = client.post("/api/pairing/sync")
        assert sync1.status_code == 200
        assert sync1.json()["created"] == 1
        assert sync1.json()["total_links"] == 1

        # Idempotent second run
        sync2 = client.post("/api/pairing/sync")
        assert sync2.status_code == 200
        assert sync2.json()["created"] == 0
        assert sync2.json()["total_links"] == 1

        with session_local() as session:
            dish = session.scalars(
                select(DishRecord).where(DishRecord.slug == "gilda-gel-vermut-kikos")
            ).one()
            assert dish.category == "Tapas y Pintxos"
            assert dish.suggested_wine_type == "Fortified"
            assert dish.body == Decimal("5.20")
            assert dish.acidity == Decimal("8.90")
            assert dish.description == "Servir recién montada en cuchara fría."


def test_category_translation_and_subrecipe_exclusion_helpers() -> None:
    """Verify deterministic category translation and base-category exclusion edge cases."""
    assert translate_recipe_category("Tapas y Pintxos", "Gilda", [], []) == "Tapas y Pintxos"
    assert translate_recipe_category("Custom", "Tagliatelle al Tartufo", [], []) == "Pasta"
    assert (
        translate_recipe_category("Especial", "Plato del día", [], ["Solomillo de ternera"])
        == "Carnes y Caza"
    )
    assert translate_recipe_category("Principal", "Creación libre", [], []) == "Carnes y Caza"
    assert translate_recipe_category("Otro", "Creación libre", [], []) == "Entrantes y Cuchara"

    rec_base = RecipeRecord(slug="salsa-madre", title="Salsa Madre", category="Salsas")
    assert is_excluded_subrecipe(rec_base) is True
    rec_tag = RecipeRecord(
        slug="caldo-x", title="Caldo X", category="Principal", tags=["fondo-base"]
    )
    assert is_excluded_subrecipe(rec_tag) is True
