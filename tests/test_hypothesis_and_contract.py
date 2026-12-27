"""Property-based tests (Hypothesis) and OpenAPI contract checks (Schemathesis)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import httpx
import pytest
import schemathesis
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.orm import Session, sessionmaker

import app.config as app_config
import app.main as main_module
from app.allergens import (
    ALLERGEN_ORDER,
    EU_14_ALLERGENS,
    compute_recipe_allergens_and_substitutions,
)
from app.costing import build_recipe_cost_summary, compute_recipe_food_cost
from app.database import Base, create_db_engine
from app.db_models import CellarItemRecord, DishRecord, WineRecord
from app.metrics import metrics_registry
from app.models import (
    AllergenCode,
    AllergenOverrides,
    Ingredient,
    Recipe,
    RecipeStep,
    SubRecipeLink,
    Timings,
    UtensilCatalogItem,
)
from app.repo.dag import find_cycle_from_node
from app.repository import RecipeRepository
from app.shopping import format_display_qty, normalize_qty_and_unit
from app.storage import parse_recipe_markdown_text, render_recipe_markdown

_TRIGGER_BY_CODE: dict[AllergenCode, str] = {
    "gluten": "Harina panadera",
    "crustaceans": "Gamba roja",
    "eggs": "Huevo campero",
    "fish": "Lomo de lubina",
    "peanuts": "Cacahuete tostado",
    "soybeans": "Salsa de soja",
    "milk": "Mantequilla",
    "nuts": "Almendra marcona",
    "celery": "Rama de apio",
    "mustard": "Mostaza de Dijon",
    "sesame": "Sésamo tostado",
    "sulphites": "Vino Oloroso",
    "lupin": "Harina de altramuz",
    "molluscs": "Almeja fina",
}
_ALL_CODES: list[AllergenCode] = [defn.code for defn in EU_14_ALLERGENS]


@contextmanager
def _isolated_db_session() -> Generator[tuple[RecipeRepository, Any], None, None]:
    """Create a disposable in-memory SQLite engine + repository."""
    test_engine = create_db_engine("sqlite:///:memory:")
    session_local = sessionmaker(
        bind=test_engine,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )
    repo = RecipeRepository(session_factory=session_local)
    repo.init_and_seed(test_engine, import_markdown_files=False)
    try:
        yield repo, test_engine
    finally:
        test_engine.dispose()


@settings(max_examples=25, deadline=None)
@given(
    flour_g=st.floats(min_value=100.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
    hydration_pct=st.floats(min_value=50.0, max_value=90.0, allow_nan=False, allow_infinity=False),
    unit_cost=st.floats(min_value=1.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    scale=st.floats(min_value=0.25, max_value=4.0, allow_nan=False, allow_infinity=False),
    servings=st.integers(min_value=1, max_value=16),
    wine_price=st.floats(min_value=5.0, max_value=120.0, allow_nan=False, allow_infinity=False),
)
def test_hypothesis_bakers_pct_scaling_and_cost_proportionality(
    flour_g: float,
    hydration_pct: float,
    unit_cost: float,
    scale: float,
    servings: int,
    wine_price: float,
) -> None:
    """Scaling and baker's hydration ratios preserve proportionality and food+wine math."""
    water_g = flour_g * (hydration_pct / 100.0)
    scaled_flour = flour_g * scale
    scaled_water = water_g * scale
    assert abs((scaled_water / scaled_flour) * 100.0 - hydration_pct) < 1e-6

    recipe = Recipe(
        id="hogaza-test",
        title="Hogaza Propiedad",
        category="Masas y Panes",
        servings=float(servings),
        scaling_mode="bakers_pct",
        ingredients=[
            Ingredient(
                name="Harina de fuerza",
                amount=flour_g,
                unit="g",
                is_base_weight=True,
                unit_cost_eur=unit_cost,
            ),
            Ingredient(name="Agua mineral", amount=water_g, unit="ml", unit_cost_eur=0.5),
        ],
        steps=[RecipeStep(order=1, instruction="Amasar y fermentar.")],
    )
    base_cost, priced_base = compute_recipe_food_cost(recipe, scale_factor=1.0)
    scaled_cost, priced_scaled = compute_recipe_food_cost(recipe, scale_factor=scale)
    assert priced_base == 2 and priced_scaled == 2
    assert base_cost is not None and scaled_cost is not None
    assert abs(scaled_cost - (base_cost * scale)) <= 0.03

    summary = build_recipe_cost_summary(recipe, paired_wine_price_eur=wine_price)
    assert summary.food_cost_per_serving_eur is not None
    assert summary.paired_wine_per_serving_eur is not None
    assert summary.total_cost_per_guest_eur is not None
    expected_total = summary.food_cost_per_serving_eur + summary.paired_wine_per_serving_eur
    assert abs(summary.total_cost_per_guest_eur - expected_total) <= 0.02


@settings(max_examples=30, deadline=None)
@given(
    n_nodes=st.integers(min_value=2, max_value=9),
    forward_edges=st.lists(
        st.tuples(st.integers(min_value=0, max_value=8), st.integers(min_value=0, max_value=8)),
        max_size=24,
    ),
    back_from=st.integers(min_value=0, max_value=8),
    back_to=st.integers(min_value=0, max_value=8),
)
def test_hypothesis_subrecipe_dag_acyclicity_and_cycle_detection(
    n_nodes: int,
    forward_edges: list[tuple[int, int]],
    back_from: int,
    back_to: int,
) -> None:
    """Topological forward-only graphs never fail DFS cycle check; adding a back-edge detects cycles."""
    adj: dict[int, list[int]] = {i: [] for i in range(n_nodes)}
    for u_raw, v_raw in forward_edges:
        u = u_raw % n_nodes
        v = v_raw % n_nodes
        if u < v and v not in adj[u]:
            adj[u].append(v)

    for start in range(n_nodes):
        assert find_cycle_from_node(start, adj) is None

    # Build a guaranteed cycle along a chain 0 -> 1 -> ... -> k -> 0
    k = max(0, max(back_from, back_to) % n_nodes)
    chain_adj: dict[int, list[int]] = {i: ([i + 1] if i < k else [0]) for i in range(k + 1)}
    cycle = find_cycle_from_node(0, chain_adj)
    assert cycle is not None
    assert len(cycle) >= 2
    assert cycle[0] == cycle[-1]


@settings(max_examples=25, deadline=None)
@given(
    leaf_codes=st.sets(st.sampled_from(_ALL_CODES), max_size=4),
    mid_codes=st.sets(st.sampled_from(_ALL_CODES), max_size=4),
    root_codes=st.sets(st.sampled_from(_ALL_CODES), max_size=4),
    include_codes=st.sets(st.sampled_from(_ALL_CODES), max_size=3),
    exclude_codes=st.sets(st.sampled_from(_ALL_CODES), max_size=3),
)
def test_hypothesis_eu14_dag_allergen_propagation_and_overrides(
    leaf_codes: set[AllergenCode],
    mid_codes: set[AllergenCode],
    root_codes: set[AllergenCode],
    include_codes: set[AllergenCode],
    exclude_codes: set[AllergenCode],
) -> None:
    """Multi-level DAG allergen inheritance obeys set algebra ((DAG - exclude) | include) and Annex II order."""
    leaf = Recipe(
        id="leaf",
        title="Leaf Base",
        is_subrecipe=True,
        ingredients=[Ingredient(name=_TRIGGER_BY_CODE[c], amount=10, unit="g") for c in leaf_codes],
        steps=[RecipeStep(order=1, instruction="Paso base.")],
    )
    mid = Recipe(
        id="mid",
        title="Mid Sauce",
        is_subrecipe=True,
        ingredients=[Ingredient(name=_TRIGGER_BY_CODE[c], amount=10, unit="g") for c in mid_codes],
        subrecipes=[SubRecipeLink(recipe_id="leaf", name="Leaf Base", amount=100, unit="g")],
        steps=[RecipeStep(order=1, instruction="Paso intermedio.")],
    )
    root = Recipe(
        id="root",
        title="Root Dish",
        ingredients=[Ingredient(name=_TRIGGER_BY_CODE[c], amount=10, unit="g") for c in root_codes],
        subrecipes=[SubRecipeLink(recipe_id="mid", name="Mid Sauce", amount=100, unit="g")],
        allergen_overrides=AllergenOverrides(
            include=sorted(include_codes),
            exclude=sorted(exclude_codes),
        ),
        steps=[RecipeStep(order=1, instruction="Paso final.")],
    )
    resolved, _subs = compute_recipe_allergens_and_substitutions(
        root,
        recipes_by_slug={"leaf": leaf, "mid": mid, "root": root},
    )
    expected = ((leaf_codes | mid_codes | root_codes) - exclude_codes) | include_codes
    assert {item.code for item in resolved} == expected

    ranks = [ALLERGEN_ORDER[item.code] for item in resolved]
    assert ranks == sorted(ranks)


@settings(max_examples=25, deadline=None)
@given(
    grams=st.floats(min_value=1.0, max_value=20_000.0, allow_nan=False, allow_infinity=False),
    milliliters=st.floats(min_value=1.0, max_value=20_000.0, allow_nan=False, allow_infinity=False),
)
def test_hypothesis_shopping_unit_normalization_conservation(
    grams: float,
    milliliters: float,
) -> None:
    """Mass and volume conversions conserve canonical g/ml and round cleanly to kg/l >= 1000."""
    g_val, g_unit = normalize_qty_and_unit(grams, "g")
    kg_val, kg_unit = normalize_qty_and_unit(grams / 1000.0, "kg")
    assert g_unit == "g" and kg_unit == "g"
    assert g_val is not None and kg_val is not None
    assert abs(g_val - kg_val) < 1e-5

    ml_val, ml_unit = normalize_qty_and_unit(milliliters, "ml")
    cl_val, cl_unit = normalize_qty_and_unit(milliliters / 10.0, "cl")
    l_val, l_unit = normalize_qty_and_unit(milliliters / 1000.0, "l")
    assert ml_unit == cl_unit == l_unit == "ml"
    assert ml_val is not None and cl_val is not None and l_val is not None
    assert abs(ml_val - cl_val) < 1e-5 and abs(ml_val - l_val) < 1e-5

    disp_val, disp_unit = format_display_qty(g_val, "g")
    assert disp_val is not None
    assert disp_unit == ("kg" if grams >= 1000.0 else "g")


@settings(max_examples=12, deadline=None)
@given(
    suffix=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=4, max_size=12),
    servings=st.integers(min_value=1, max_value=12),
    amount=st.integers(min_value=5, max_value=500),
    allergen_inc=st.lists(st.sampled_from(_ALL_CODES), max_size=2, unique=True),
)
def test_hypothesis_markdown_db_markdown_roundtrip_integrity(
    suffix: str,
    servings: int,
    amount: int,
    allergen_inc: list[AllergenCode],
) -> None:
    """Verify full Markdown -> Parser -> DB -> Markdown -> Parser round-trip preservation."""
    slug = f"receta-{suffix}"
    original = Recipe(
        id=slug,
        title=f"Plato Técnico {suffix}",
        subtitle="Elaboración verificada por Hypothesis",
        category="Arroces y Pastas",
        servings=float(servings),
        timings=Timings(prep_minutes=15, cook_minutes=25),
        ingredients=[
            Ingredient(name="Arroz bomba", amount=float(amount), unit="g"),
            Ingredient(name="Mantequilla", amount=20.0, unit="g"),
        ],
        steps=[RecipeStep(order=1, title="Sellado", instruction="Sofreír suavemente.")],
        allergen_overrides=AllergenOverrides(include=allergen_inc),
    )

    md_one = render_recipe_markdown(original)
    parsed_one = parse_recipe_markdown_text(md_one, fallback_slug=slug, strict_yaml=True)
    assert parsed_one is not None

    with _isolated_db_session() as (repo, _engine):
        saved = repo.save_recipe(parsed_one)
        loaded = repo.get_recipe(saved.id)
        assert loaded is not None
        md_two = render_recipe_markdown(loaded)
        parsed_two = parse_recipe_markdown_text(md_two, fallback_slug=saved.id, strict_yaml=True)
        assert parsed_two is not None
        assert parsed_two.title == original.title
        assert parsed_two.servings == original.servings
        assert len(parsed_two.ingredients) == 2
        assert len(parsed_two.steps) == 1
        assert sorted(parsed_two.allergen_overrides.include) == sorted(allergen_inc)
        assert {a.code for a in loaded.allergens} == ({"milk"} | set(allergen_inc))


def test_openapi_schemathesis_contract_and_schema_conformance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run Schemathesis OpenAPI contract fuzzing across endpoints with zero 5xx or schema drift."""
    test_engine = create_db_engine("sqlite:///:memory:")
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
    monkeypatch.setattr(app_config.settings, "ai_api_key", "")
    prev_larder_transport = getattr(main_module.app.state, "larder_transport", None)
    main_module.app.state.larder_transport = httpx.MockTransport(
        lambda _req: httpx.Response(503, json={"detail": "offline"})
    )
    monkeypatch.setattr(main_module.ai_rate_limiter, "capacity", 10_000)
    monkeypatch.setattr(main_module.upload_rate_limiter, "capacity", 10_000)

    metrics_registry.reset()
    main_module.ai_rate_limiter.reset()
    main_module.upload_rate_limiter.reset()

    strict_schema_ops = {
        ("GET", "/healthz"),
        ("GET", "/metrics"),
        ("GET", "/api/info"),
        ("GET", "/api/techniques"),
        ("GET", "/api/recipes"),
        ("GET", "/api/utensils"),
        ("GET", "/api/pairing/links"),
        ("GET", "/api/cellar/bottles"),
        ("GET", "/api/export/bundle"),
        ("GET", "/api/larder/fefo-suggestions"),
        ("POST", "/api/pairing/sync"),
        ("POST", "/api/wine-suggestion/preview"),
    }

    with TestClient(main_module.app) as client:
        with test_session_local() as session:
            session.add(
                WineRecord(
                    slug="albarino-contract",
                    name="Albariño Contract",
                    winery="Bodega Rías",
                    appellation="D.O. Rías Baixas",
                    wine_type="White",
                    vintage=2023,
                    price_eur=Decimal("18.50"),
                    serving_temp_c=Decimal("10.0"),
                    decant_minutes=0,
                    glass_type="Blanco",
                    body=Decimal("2.50"),
                    acidity=Decimal("4.20"),
                    tannins=Decimal("1.00"),
                    fruit=Decimal("4.10"),
                    oak=Decimal("1.20"),
                    tasting_notes="Cítricos y salinidad atlántica.",
                )
            )
            session.flush()
            session.add(
                CellarItemRecord(
                    id="cellar-1",
                    wine_slug="albarino-contract",
                    quantity=2,
                    purchase_price_eur=Decimal("16.00"),
                )
            )
            session.add(
                DishRecord(
                    slug="lubina-contract",
                    name="Lubina Contract",
                    category="Pescados y Mariscos",
                    description="Lubina al horno",
                    body=Decimal("2.60"),
                    acidity=Decimal("3.20"),
                    tannins=Decimal("1.00"),
                    fruit=Decimal("2.00"),
                    oak=Decimal("1.50"),
                    suggested_wine_type="White",
                )
            )
            session.commit()

        test_repo.upsert_utensil(
            UtensilCatalogItem(id="horno-vapor", name="Horno Mixto", owned=True)
        )
        test_repo.save_recipe(
            Recipe(
                id="lubina-contract",
                title="Lubina Contract",
                category="Pescados y Mariscos",
                servings=4,
                ingredients=[Ingredient(name="Lomo de lubina", amount=600, unit="g")],
                steps=[RecipeStep(order=1, instruction="Asar 12 minutos.")],
            )
        )

        def _sample_cases(operation: Any) -> list[Any]:
            cases: list[Any] = []

            @settings(max_examples=2, deadline=None)
            @given(case=operation.as_strategy())
            def _collect(case: Any) -> None:
                cases.append(case)

            _collect()
            return cases

        schema = schemathesis.openapi.from_asgi("/openapi.json", main_module.app)
        checked_ops = 0
        for result in schema.get_all_operations():
            result_any: Any = result
            if not hasattr(result_any, "ok"):
                continue
            op = result_any.ok()
            op_key = (op.method.upper(), op.path)
            if op.path in {"/", "/recipes/{recipe_id}", "/api/upload", "/api/import/bundle"}:
                continue

            for case in _sample_cases(op):
                kwargs = dict(case.as_transport_kwargs())
                kwargs.pop("cookies", None)
                resp = client.request(**kwargs)
                if op.path == "/api/ai/improve-text":
                    assert resp.status_code in {400, 422, 503}
                else:
                    assert resp.status_code < 500, f"Unexpected 5xx on {op_key}: {resp.text}"
                if op_key in strict_schema_ops and 200 <= resp.status_code < 300:
                    op.validate_response(resp, case=case)
            checked_ops += 1

        assert checked_ops >= 15

    main_module.app.state.larder_transport = prev_larder_transport
    metrics_registry.reset()
    test_engine.dispose()
