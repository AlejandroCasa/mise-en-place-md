"""Tests for W51 P0: Schema.org JSON-LD exporter and DB-persisted multi-worker AI daily quota."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

import app.config as app_config
import app.main as main_module
from app.ai_text import AIQuotaExceededError, DailyAIQuotaTracker, ai_quota_tracker
from app.database import Base, create_db_engine
from app.jsonld import build_recipe_jsonld, format_iso8601_duration, render_recipe_jsonld
from app.metrics import metrics_registry
from app.models import (
    GalleryPhoto,
    Ingredient,
    Recipe,
    RecipeStep,
    RecipeUtensil,
    SubRecipeLink,
    Timings,
)
from app.repository import RecipeRepository


@contextmanager
def _isolated_sqlite_client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Generator[tuple[TestClient, sessionmaker[Session], Path], None, None]:
    """Create a FastAPI TestClient backed by an isolated file SQLite WAL database."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "w51_p0.db"
    test_engine = create_db_engine(f"sqlite:///{db_file}")
    test_session_local = sessionmaker(
        bind=test_engine,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )
    test_repo = RecipeRepository(session_factory=test_session_local)
    Base.metadata.create_all(bind=test_engine)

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

    metrics_registry.reset()
    ai_quota_tracker.reset()
    main_module.ai_rate_limiter.reset()
    main_module.upload_rate_limiter.reset()

    with TestClient(main_module.app) as client:
        yield client, test_session_local, db_file

    metrics_registry.reset()
    ai_quota_tracker.reset()
    test_engine.dispose()


def test_iso8601_duration_and_jsonld_deterministic_xss_safe() -> None:
    """Verify Schema.org JSON-LD fields, ISO-8601 durations, and XSS breakout escaping."""
    assert format_iso8601_duration(0) == "PT0M"
    assert format_iso8601_duration(45) == "PT45M"
    assert format_iso8601_duration(60) == "PT1H"
    assert format_iso8601_duration(95) == "PT1H35M"

    recipe = Recipe(
        id="arroz-jsonld",
        title="Arroz <script>alert(1)</script> & Boletus",
        subtitle="Grano nacarado con fondo tostado",
        category="Arroces",
        rating=4.9,
        servings=4,
        yield_unit="raciones",
        techniques=["Nacrado / Sofrito", "Desglasado"],
        tags=["arroz", "boletus"],
        timings=Timings(prep_minutes=30, cook_minutes=25, rest_minutes=5),
        utensils=[
            RecipeUtensil(utensil_id="cocotte-26", name="Cocotte 26cm", mandatory=True),
        ],
        subrecipes=[
            SubRecipeLink(
                recipe_id="fondo-oscuro",
                name="Fondo Oscuro",
                amount=1200,
                unit="ml",
                notes="Hirviendo",
            )
        ],
        ingredients=[
            Ingredient(name="Arroz Albufera", amount=320, unit="g", notes="D.O. Valencia"),
            Ingredient(name="Mantequilla noisette", amount=25, unit="g"),
        ],
        steps=[
            RecipeStep(order=2, title="Cocción", instruction="Verter caldo y cocer."),
            RecipeStep(
                order=1, title="Nacrado", instruction="Nacarar 2 min.", photo="/media/s1.webp"
            ),
        ],
        cover_photo="/media/cover.webp",
        gallery=[
            GalleryPhoto(url="/media/cover.webp", caption="Duplicate cover"),
            GalleryPhoto(url="/media/plating.webp", caption="Plating"),
        ],
        created_at="2026-12-13 21:00",
        updated_at="2026-12-13 22:00",
    )

    doc = build_recipe_jsonld(recipe)
    assert doc["@context"] == "https://schema.org"
    assert doc["@type"] == "Recipe"
    assert doc["identifier"] == "arroz-jsonld"
    assert doc["url"] == "/recipes/arroz-jsonld"
    assert doc["prepTime"] == "PT30M"
    assert doc["cookTime"] == "PT25M"
    assert doc["totalTime"] == "PT1H"
    assert doc["recipeYield"] == "4 raciones"
    assert doc["image"] == ["/media/cover.webp", "/media/plating.webp"]
    assert doc["recipeIngredient"] == [
        "1200 ml Fondo Oscuro (Hirviendo)",
        "320 g Arroz Albufera (D.O. Valencia)",
        "25 g Mantequilla noisette",
    ]
    assert [s["position"] for s in doc["recipeInstructions"]] == [1, 2]
    assert doc["recipeInstructions"][0]["image"] == "/media/s1.webp"
    assert doc["tool"] == [{"@type": "HowToTool", "name": "Cocotte 26cm"}]
    assert doc["aggregateRating"]["ratingValue"] == 4.9
    assert doc["datePublished"] == "2026-12-13T21:00:00+00:00"
    assert doc["dateModified"] == "2026-12-13T22:00:00+00:00"

    serialized = render_recipe_jsonld(recipe)
    assert serialized == render_recipe_jsonld(recipe)
    assert "<script>" not in serialized
    assert "\\u003cscript\\u003e" in serialized
    assert json.loads(serialized)["name"] == recipe.title


def test_jsonld_endpoint_serves_application_ld_json_and_404(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify GET /api/recipes/{id}/jsonld contract, download header, and 404 handling."""
    with _isolated_sqlite_client(monkeypatch, tmp_path) as (client, _session_local, _db_file):
        assert client.get("/api/recipes/inexistente/jsonld").status_code == 404

        payload = {
            "id": "lubina-al-horno",
            "title": "Lubina Salvaje al Horno",
            "subtitle": "Piel crujiente y aceite de ajos",
            "category": "Pescados y Mariscos",
            "servings": 2,
            "yield_unit": "raciones",
            "timings": {"prep_minutes": 15, "cook_minutes": 18, "rest_minutes": 2},
            "ingredients": [{"name": "Lomo de lubina", "amount": 450, "unit": "g"}],
            "steps": [{"order": 1, "title": "Asado", "instruction": "Hornear a 200 °C."}],
        }
        assert client.post("/api/recipes", json=payload).status_code == 200

        resp = client.get("/api/recipes/lubina-al-horno/jsonld")
        assert resp.status_code == 200
        assert "application/ld+json" in resp.headers["content-type"]
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        body = resp.json()
        assert body["@type"] == "Recipe"
        assert body["name"] == "Lubina Salvaje al Horno"
        assert body["totalTime"] == "PT35M"
        assert any(prop["propertyID"] == "eu14:fish" for prop in body["additionalProperty"])

        dl_resp = client.get("/api/recipes/lubina-al-horno/jsonld?download=true")
        assert dl_resp.status_code == 200
        assert (
            dl_resp.headers["content-disposition"]
            == 'attachment; filename="lubina-al-horno.jsonld"'
        )


def test_db_persisted_ai_quota_enforces_cap_across_simulated_workers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Two independent trackers backed by the same DB file enforce MISE_AI_DAILY_LIMIT atomically."""
    db_file = tmp_path / "shared_quota.db"
    eng_worker_1 = create_db_engine(f"sqlite:///{db_file}")
    eng_worker_2 = create_db_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=eng_worker_1)

    sf_1 = sessionmaker(bind=eng_worker_1, autoflush=False, expire_on_commit=False, class_=Session)
    sf_2 = sessionmaker(bind=eng_worker_2, autoflush=False, expire_on_commit=False, class_=Session)

    active_day = date(2026, 12, 13)
    worker_1 = DailyAIQuotaTracker(date_provider=lambda: active_day, session_factory=sf_1)
    worker_2 = DailyAIQuotaTracker(date_provider=lambda: active_day, session_factory=sf_2)

    assert worker_1.snapshot() == 0
    assert worker_2.snapshot() == 0

    assert worker_1.consume(2) == 1
    assert worker_2.snapshot() == 1
    assert worker_2.consume(2) == 2
    assert worker_1.snapshot() == 2

    with pytest.raises(AIQuotaExceededError, match="2/2"):
        worker_1.consume(2)

    with pytest.raises(AIQuotaExceededError):
        worker_2.consume(0)

    # New UTC day starts with fresh quota
    active_day = date(2026, 12, 14)
    assert worker_1.snapshot() == 0
    assert worker_2.consume(2) == 1

    worker_1.reset()
    assert worker_2.snapshot() == 0

    eng_worker_1.dispose()
    eng_worker_2.dispose()

    # End-to-end API + Prometheus /metrics quota persistence check
    class _SuccessClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> _SuccessClient:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def post(self, url: str, **_kwargs: Any) -> httpx.Response:
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "Texto refinado."}]}}]},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr("app.ai_text.httpx.Client", _SuccessClient)
    with _isolated_sqlite_client(monkeypatch, tmp_path / "api_quota") as (client, sf_api, _file):
        monkeypatch.setattr(app_config.settings, "ai_api_key", "test-key")
        monkeypatch.setattr(app_config.settings, "ai_daily_limit", 2)

        assert (
            client.post(
                "/api/ai/improve-text", json={"field": "subtitle", "text": "Uno"}
            ).status_code
            == 200
        )

        # Simulate a second worker reading the same database via snapshot()
        second_worker = DailyAIQuotaTracker(session_factory=sf_api)
        assert second_worker.snapshot() == 1

        metrics_body = client.get("/metrics").text
        assert "mise_ai_daily_quota_used 1" in metrics_body
        assert "mise_ai_daily_quota_limit 2" in metrics_body

        assert (
            client.post(
                "/api/ai/improve-text", json={"field": "subtitle", "text": "Dos"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/ai/improve-text", json={"field": "subtitle", "text": "Tres"}
            ).status_code
            == 429
        )
