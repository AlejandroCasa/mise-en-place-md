"""Tests for W52 P1: Larder-Ledger HTTP Anti-Corruption Bridge, FEFO filter, and recipe_cooked outbox."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

import app.config as app_config
import app.main as main_module
from app.database import Base, create_db_engine
from app.db_models import OutboxEventRecord
from app.larder_bridge import (
    compute_fefo_suggestions,
    normalize_text,
    tokenize_ingredient,
)
from app.larder_client import (
    LarderExpiringLot,
    LarderItemSnapshot,
    LarderStockSnapshot,
    consume_larder_item,
    fetch_larder_expiring_lots,
    fetch_larder_items,
    fetch_larder_stock_snapshot,
)
from app.metrics import metrics_registry
from app.models import Ingredient, Recipe, RecipeStep, SubRecipeLink
from app.repository import RecipeRepository, _ensure_schema_columns


@contextmanager
def _isolated_client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    transport: httpx.BaseTransport | None = None,
) -> Generator[tuple[TestClient, sessionmaker[Session], RecipeRepository], None, None]:
    """Create an isolated SQLite TestClient with optional injected Larder transport."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "w52_p1_larder.db"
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
    monkeypatch.setattr(app_config.settings, "larder_ledger_base_url", "http://larder.test:8002")
    prev_transport = getattr(main_module.app.state, "larder_transport", None)
    main_module.app.state.larder_transport = transport
    metrics_registry.reset()

    try:
        with TestClient(main_module.app) as client:
            yield client, test_session_local, test_repo
    finally:
        main_module.app.state.larder_transport = prev_transport
        metrics_registry.reset()
        test_engine.dispose()


def _seed_sample_recipes(repo: RecipeRepository) -> None:
    """Seed one sub-recipe and two main dishes for FEFO matching and DAG explosion tests."""
    repo.save_recipe(
        Recipe(
            id="fondo-pollo",
            title="Fondo de Pollo",
            category="Fondo / Base",
            is_subrecipe=True,
            servings=1000,
            yield_unit="ml",
            ingredients=[
                Ingredient(name="Agua mineral", amount=1000, unit="ml"),
                Ingredient(name="Zanahorias frescas", amount=200, unit="g"),
            ],
            steps=[RecipeStep(order=1, instruction="Hervir suavemente 2h.")],
        )
    )
    repo.save_recipe(
        Recipe(
            id="arroz-setas",
            title="Arroz Meloso de Setas",
            category="Arroces",
            servings=4,
            yield_unit="raciones",
            subrecipes=[
                SubRecipeLink(recipe_id="fondo-pollo", name="Fondo de Pollo", amount=500, unit="ml")
            ],
            ingredients=[
                Ingredient(name="Arroz bomba", amount=320, unit="g"),
                Ingredient(name="Setas shiitake frescas", amount=250, unit="g"),
                Ingredient(name="Caldo de ave", amount=0.8, unit="l"),
                Ingredient(name="Zanahoria picada", amount=100, unit="g"),
                Ingredient(name="Azafrán en hebra", amount=1, unit="pizca"),
            ],
            steps=[RecipeStep(order=1, instruction="Nacarar arroz y añadir caldo.")],
        )
    )
    repo.save_recipe(
        Recipe(
            id="pasta-albahaca",
            title="Pasta con Albahaca",
            category="Arroces",
            servings=2,
            ingredients=[
                Ingredient(name="Pasta fresca", amount=200, unit="g"),
                Ingredient(name="Albahaca", amount=20, unit="g"),
                Ingredient(name="Piñones tostados", amount=40, unit="g"),
            ],
            steps=[RecipeStep(order=1, instruction="Cocer pasta y mezclar.")],
        )
    )


def _sample_larder_items_json() -> list[dict[str, Any]]:
    return [
        {
            "slug": "arroz-bomba",
            "name": "Arroz Bomba",
            "base_unit": "g",
            "total_quantity": "1000.00",
            "active_lot_count": 1,
            "earliest_expiry": "2027-06-01",
        },
        {
            "slug": "setas-shiitake",
            "name": "Setas Shiitake",
            "base_unit": "g",
            "total_quantity": "300.00",
            "active_lot_count": 1,
            "earliest_expiry": "2026-12-24",
        },
        {
            "slug": "caldo-de-ave",
            "name": "Caldo de Ave",
            "base_unit": "ml",
            "total_quantity": "1500.00",
            "active_lot_count": 1,
            "earliest_expiry": "2027-01-10",
        },
        {
            "slug": "zanahoria",
            "name": "Zanahoria",
            "base_unit": "g",
            "total_quantity": "500.00",
            "active_lot_count": 1,
            "earliest_expiry": "2026-12-25",
        },
        {
            "slug": "huevo-campero",
            "name": "Huevo Campero",
            "base_unit": "u",
            "total_quantity": "6.00",
            "active_lot_count": 1,
            "earliest_expiry": "2027-01-05",
        },
        {
            "slug": "pasta-fresca",
            "name": "Pasta Fresca",
            "base_unit": "g",
            "total_quantity": "400.00",
            "active_lot_count": 1,
            "earliest_expiry": "2026-12-30",
        },
        {
            "slug": "albahaca",
            "name": "Albahaca",
            "base_unit": "g",
            "total_quantity": "50.00",
            "active_lot_count": 1,
            "earliest_expiry": "2026-12-29",
        },
        {
            "slug": "pinones-tostados",
            "name": "Piñones Tostados",
            "base_unit": "g",
            "total_quantity": "100.00",
            "active_lot_count": 1,
            "earliest_expiry": "2027-05-01",
        },
    ]


def _sample_radar_json() -> dict[str, Any]:
    return {
        "as_of": "2026-12-23",
        "critical_count": 1,
        "warning_count": 0,
        "healthy_count": 5,
        "total_active_lots": 6,
        "lots": [
            {
                "id": 11,
                "item_slug": "setas-shiitake",
                "item_name": "Setas Shiitake",
                "base_unit": "g",
                "quantity": "300.00",
                "expires_on": "2026-12-24",
                "days_remaining": 1,
                "urgency": "critical",
            },
            {
                "id": 12,
                "item_slug": "old-lot",
                "item_name": "Old Lot",
                "base_unit": "g",
                "quantity": "50.00",
                "expires_on": "2026-12-20",
                "days_remaining": -3,
                "urgency": "critical",
            },
            {
                "id": 13,
                "item_slug": "empty-lot",
                "item_name": "Empty Lot",
                "base_unit": "g",
                "quantity": "0.00",
                "expires_on": "2026-12-24",
                "days_remaining": 1,
                "urgency": "critical",
            },
        ],
    }


def test_larder_client_validation_parsing_and_error_fallbacks() -> None:
    """Verify URL validation, JSON shape guards, filtering, and consume outcome mapping."""
    assert normalize_text("Azafrán, Picado!") == "azafran picado"
    assert tokenize_ingredient("Zanahorias frescas de huerta") == frozenset({"zanahoria", "huerta"})

    ok, items, err = fetch_larder_items("ftp://bad-scheme.example")
    assert not ok and items == [] and err is not None

    bad_list_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"not": "list"}))
    ok, items, err = fetch_larder_items("http://larder.test:8002", transport=bad_list_transport)
    assert not ok and items == [] and "JSON list" in (err or "")

    bad_radar_transport = httpx.MockTransport(lambda req: httpx.Response(200, json=[]))
    ok, lots, err = fetch_larder_expiring_lots(
        "http://larder.test:8002", transport=bad_radar_transport
    )
    assert not ok and lots == [] and "JSON object" in (err or "")

    missing_lots_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={}))
    ok, lots, err = fetch_larder_expiring_lots(
        "http://larder.test:8002", transport=missing_lots_transport
    )
    assert not ok and lots == [] and "Missing lots" in (err or "")

    def _radar_fail_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/items":
            return httpx.Response(200, json=_sample_larder_items_json())
        return httpx.Response(503, json={"detail": "db down"})

    snap = fetch_larder_stock_snapshot(
        "http://larder.test:8002",
        transport=httpx.MockTransport(_radar_fail_handler),
    )
    assert not snap.larder_online and len(snap.items) == 8 and snap.expiring_lots == []

    # Consume mapping: 409, 500, ConnectError, invalid URL
    def _consume_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body["item_slug"] == "low-stock":
            return httpx.Response(409, json={"detail": "Insufficient stock"})
        if body["item_slug"] == "boom":
            return httpx.Response(500, text="server error")
        if body["item_slug"] == "offline":
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"replayed": True, "remaining_stock": "10.00"})

    ct = httpx.MockTransport(_consume_handler)
    assert (
        consume_larder_item(
            "http://larder.test:8002",
            item_slug="low-stock",
            ingredient_name="Low",
            quantity=Decimal("5.00"),
            base_unit="g",
            event_id="evt-1",
            idempotency_key="k1",
            transport=ct,
        ).status
        == "skipped_insufficient_stock"
    )
    assert (
        consume_larder_item(
            "http://larder.test:8002",
            item_slug="boom",
            ingredient_name="Boom",
            quantity=Decimal("5.00"),
            base_unit="g",
            event_id="evt-1",
            idempotency_key="k2",
            transport=ct,
        ).status
        == "error"
    )
    assert (
        consume_larder_item(
            "http://larder.test:8002",
            item_slug="offline",
            ingredient_name="Offline",
            quantity=Decimal("5.00"),
            base_unit="g",
            event_id="evt-1",
            idempotency_key="k3",
            transport=ct,
        ).status
        == "skipped_offline"
    )
    assert (
        consume_larder_item(
            "ftp://invalid",
            item_slug="x",
            ingredient_name="X",
            quantity=Decimal("1.00"),
            base_unit="g",
            event_id="evt-1",
            idempotency_key="k4",
            transport=ct,
        ).status
        == "error"
    )
    assert (
        consume_larder_item(
            "http://larder.test:8002",
            item_slug="ok-item",
            ingredient_name="Ok",
            quantity=Decimal("1.00"),
            base_unit="g",
            event_id="evt-1",
            idempotency_key="k5",
            transport=ct,
        ).status
        == "replayed"
    )


def test_fefo_suggestions_matching_offline_and_require_expiring(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify GET /api/larder/fefo-suggestions filters >=80% coverage + <48h critical lots and degrades cleanly."""
    seen_radar_params: list[str] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/items":
            return httpx.Response(200, json=_sample_larder_items_json())
        if request.url.path == "/api/v1/lots/radar":
            seen_radar_params.append(str(request.url.query))
            return httpx.Response(200, json=_sample_radar_json())
        return httpx.Response(404)

    with _isolated_client(monkeypatch, tmp_path, httpx.MockTransport(_mock_handler)) as (
        client,
        _sf,
        repo,
    ):
        _seed_sample_recipes(repo)

        # Default require_expiring=true returns ONLY arroz-setas (4/5 = 80% + expiring shiitake), excludes pasta-albahaca (100% but no <48h lot) and sub-recipe
        resp = client.get("/api/larder/fefo-suggestions")
        assert resp.status_code == 200
        body = resp.json()
        assert body["larder_online"] is True
        assert body["degraded"] is False
        assert seen_radar_params and "urgency=critical" in seen_radar_params[0]
        assert body["expiring_item_slugs"] == ["setas-shiitake"]
        assert body["total_recipes_evaluated"] == 2
        assert [row["recipe_id"] for row in body["suggestions"]] == ["arroz-setas"]
        assert body["suggestions"][0]["coverage_pct"] == 80.0
        assert body["suggestions"][0]["expiring_items_used"] == ["Setas Shiitake"]
        assert body["suggestions"][0]["missing_ingredients"] == ["Azafrán en hebra"]

        # require_expiring=false returns both main dishes
        all_resp = client.get("/api/larder/fefo-suggestions?require_expiring=false")
        assert all_resp.status_code == 200
        assert {row["recipe_id"] for row in all_resp.json()["suggestions"]} == {
            "arroz-setas",
            "pasta-albahaca",
        }

        # GET /api/info exposes larder_ledger_base_url
        info_resp = client.get("/api/info")
        assert info_resp.status_code == 200
        assert info_resp.json()["larder_ledger_base_url"] == "http://larder.test:8002"

        # Offline degradation returns 200 with degraded=True and empty suggestions
        main_module.app.state.larder_transport = httpx.MockTransport(
            lambda _req: (_ for _ in ()).throw(httpx.ConnectError("down"))
        )
        degraded = client.get("/api/larder/fefo-suggestions")
        assert degraded.status_code == 200
        deg_body = degraded.json()
        assert deg_body["larder_online"] is False
        assert deg_body["degraded"] is True
        assert deg_body["suggestions"] == []

    # Pure helper check with zero-stock item ignored and malformed lot skipped
    offline_snap = LarderStockSnapshot(
        larder_online=True,
        items=[LarderItemSnapshot("zero-item", "Zero", "g", Decimal("0.00"), 0, None)],
        expiring_lots=[
            LarderExpiringLot(1, "zero-item", "Zero", "g", Decimal("0.00"), None, 1, "critical")
        ],
    )
    res = compute_fefo_suggestions([], offline_snap)
    assert res.available_item_slugs == []


def test_cook_recipe_outbox_idempotency_and_larder_deduction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify POST /api/recipes/{id}/cook explodes DAG, persists outbox event, deduplicates keys, and handles stock errors."""
    consume_calls: list[dict[str, Any]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/items" and request.method == "GET":
            return httpx.Response(200, json=_sample_larder_items_json())
        if request.url.path == "/api/v1/movements/consume" and request.method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            consume_calls.append(payload)
            if payload["item_slug"] == "caldo-de-ave":
                return httpx.Response(409, json={"detail": "Insufficient stock for caldo-de-ave"})
            return httpx.Response(
                201,
                json={"replayed": False, "remaining_stock": "200.00"},
            )
        return httpx.Response(404)

    with _isolated_client(monkeypatch, tmp_path, httpx.MockTransport(_mock_handler)) as (
        client,
        session_local,
        repo,
    ):
        _seed_sample_recipes(repo)

        # 404 missing recipe
        assert client.post("/api/recipes/does-not-exist/cook", json={}).status_code == 404

        # Cook arroz-setas at 2x servings (8 vs base 4): DAG explodes fondo-pollo (500*2/1000 = 1.0x -> 200g zanahoria) + arroz-setas zanahoria (100*2 = 200g) -> 400g total zanahoria!
        cook_resp = client.post(
            "/api/recipes/arroz-setas/cook",
            json={"servings": 8, "deduct_larder": True, "idempotency_key": "cook-key-1"},
        )
        assert cook_resp.status_code == 201
        body = cook_resp.json()
        assert body["replayed"] is False
        assert body["event_type"] == "culinary.recipe_cooked"
        assert body["scale_factor"] == 2.0
        assert body["larder_online"] is True
        assert body["published"] is True

        event_id = body["event_id"]
        by_slug = {row["item_slug"]: row for row in consume_calls}
        assert set(by_slug) == {"arroz-bomba", "setas-shiitake", "caldo-de-ave", "zanahoria"}
        assert by_slug["arroz-bomba"]["quantity"] == "640.00"
        assert by_slug["setas-shiitake"]["quantity"] == "500.00"
        assert by_slug["caldo-de-ave"]["quantity"] == "1600.00"
        assert by_slug["zanahoria"]["quantity"] == "400.00"
        assert by_slug["arroz-bomba"]["idempotency_key"] == f"mise-cook-{event_id}-arroz-bomba"
        assert by_slug["arroz-bomba"]["correlation_id"] == event_id

        deduction_statuses = {row["item_slug"]: row["status"] for row in body["deductions"]}
        assert deduction_statuses["arroz-bomba"] == "consumed"
        assert deduction_statuses["caldo-de-ave"] == "skipped_insufficient_stock"
        assert any(row["status"] == "skipped_unmatched" for row in body["deductions"])

        # Replaying with same idempotency_key returns 200 with zero extra HTTP calls
        calls_before_replay = len(consume_calls)
        replay = client.post(
            "/api/recipes/arroz-setas/cook",
            json={"servings": 8, "deduct_larder": True, "idempotency_key": "cook-key-1"},
        )
        assert replay.status_code == 200
        assert replay.json()["replayed"] is True
        assert replay.json()["event_id"] == event_id
        assert len(consume_calls) == calls_before_replay

        # Reusing same idempotency_key for another recipe returns 409
        conflict = client.post(
            "/api/recipes/pasta-albahaca/cook",
            json={"servings": 2, "idempotency_key": "cook-key-1"},
        )
        assert conflict.status_code == 409

        # deduct_larder=False skips HTTP entirely
        no_deduct = client.post(
            "/api/recipes/pasta-albahaca/cook",
            json={"servings": 2, "deduct_larder": False},
        )
        assert no_deduct.status_code == 201
        assert no_deduct.json()["published"] is False
        assert len(consume_calls) == calls_before_replay

        # Larder offline still persists culinary.recipe_cooked cleanly
        main_module.app.state.larder_transport = httpx.MockTransport(
            lambda _req: (_ for _ in ()).throw(httpx.ConnectError("offline"))
        )
        offline_cook = client.post(
            "/api/recipes/pasta-albahaca/cook",
            json={"servings": 2, "deduct_larder": True},
        )
        assert offline_cook.status_code == 201
        off_body = offline_cook.json()
        assert off_body["larder_online"] is False
        assert off_body["published"] is False
        assert off_body["deductions"][0]["status"] == "skipped_offline"

        # Verify outbox rows persisted in DB
        with session_local() as session:
            events = list(session.scalars(select(OutboxEventRecord)).all())
            assert len(events) == 3
            assert all(ev.event_type == "culinary.recipe_cooked" for ev in events)


def test_legacy_sqlite_upgrade_creates_outbox_events(tmp_path: Path) -> None:
    """Verify _ensure_schema_columns creates outbox_events on pre-0006 SQLite databases."""
    legacy_db = tmp_path / "legacy_pre_0006.db"
    eng = create_db_engine(f"sqlite:///{legacy_db}")
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE recipes (id INTEGER PRIMARY KEY, slug TEXT, title TEXT)"))
    _ensure_schema_columns(eng)
    assert inspect(eng).has_table("outbox_events")
    eng.dispose()
