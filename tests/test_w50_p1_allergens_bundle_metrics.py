"""Tests for W50 P1: EU-14 allergens DAG, shopping aisles, hardened .zip bundles, pairing sync, Prometheus metrics, and AI resilience."""

from __future__ import annotations

import io
import stat
import zipfile
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

import app.config as app_config
import app.main as main_module
from app.ai_text import (
    AIConfigurationError,
    AIProviderError,
    AIQuotaExceededError,
    DailyAIQuotaTracker,
    ai_quota_tracker,
    improve_culinary_text,
    validate_ai_base_url,
)
from app.allergens import (
    EU_14_ALLERGENS,
    compute_recipe_allergens_and_substitutions,
    enrich_recipe_allergens,
    infer_ingredient_allergens,
    parse_exclude_allergens,
)
from app.bundle import BundleTooLargeError, import_recipes_bundle
from app.database import Base, create_db_engine
from app.db_models import DishRecord, WineRecord
from app.metrics import metrics_registry
from app.models import (
    AllergenOverrides,
    Ingredient,
    IterationEntry,
    Recipe,
    RecipeStep,
    SubRecipeLink,
    Timings,
    UtensilCatalogItem,
)
from app.repository import RecipeRepository
from app.shopping import classify_market_aisle, format_display_qty, normalize_qty_and_unit


@contextmanager
def isolated_w50_env(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
    """Spin up an isolated in-memory SQLite FastAPI client without filesystem mutations."""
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

    metrics_registry.reset()
    ai_quota_tracker.reset()
    main_module.ai_rate_limiter.reset()
    main_module.upload_rate_limiter.reset()

    with TestClient(main_module.app) as client:
        yield client, test_session_local

    metrics_registry.reset()
    ai_quota_tracker.reset()
    test_engine.dispose()


def _make_sample_recipe(
    *,
    slug: str,
    title: str,
    category: str = "Pescados y Mariscos",
    is_subrecipe: bool = False,
    ingredients: list[Ingredient] | None = None,
    subrecipes: list[SubRecipeLink] | None = None,
    overrides: AllergenOverrides | None = None,
    iterations: list[IterationEntry] | None = None,
) -> Recipe:
    """Build a minimal valid Recipe model for W50 P1 tests."""
    return Recipe(
        id=slug,
        title=title,
        subtitle=f"Subtítulo técnico de {title}",
        category=category,
        is_subrecipe=is_subrecipe,
        servings=4,
        yield_unit="platos" if not is_subrecipe else "ml",
        timings=Timings(prep_minutes=20, cook_minutes=30),
        ingredients=ingredients
        or [Ingredient(name="Aceite de oliva virgen extra", amount=30, unit="ml")],
        subrecipes=subrecipes or [],
        allergen_overrides=overrides or AllergenOverrides(),
        steps=[
            RecipeStep(order=1, instruction="Preparar y emplatar al momento.", duration_minutes=10)
        ],
        iterations=iterations or [],
    )


def test_eu14_allergen_catalog_negations_and_aliases() -> None:
    """Verify all 14 EU allergens, Spanish aliases, and false-positive negation rules."""
    assert len(EU_14_ALLERGENS) == 14
    assert infer_ingredient_allergens("Nuez moscada recién rallada") == []
    assert infer_ingredient_allergens("Leche de coco ecológica") == []
    assert infer_ingredient_allergens("Manteca de cacao") == []
    assert infer_ingredient_allergens("Pan rallado sin gluten") == []
    assert infer_ingredient_allergens("Condimento base", "contiene trazas de apio") == ["celery"]

    assert "gluten" in infer_ingredient_allergens("Harina de fuerza W300")
    assert "eggs" in infer_ingredient_allergens("Bizcochos Savoiardi")
    assert "gluten" in infer_ingredient_allergens("Bizcochos Savoiardi")
    assert "crustaceans" in infer_ingredient_allergens("Gamba roja de Palamós")
    assert "fish" in infer_ingredient_allergens("Fumet concentrado de rape")
    assert "milk" in infer_ingredient_allergens("Queso Idiazábal ahumado")
    assert "sulphites" in infer_ingredient_allergens("Vino Oloroso de Jerez")
    assert "molluscs" in infer_ingredient_allergens("Almeja fina gallega")
    assert "celery" in infer_ingredient_allergens("Rama de apio verde")
    assert "mustard" in infer_ingredient_allergens("Mostaza antigua de Dijon")
    assert "sesame" in infer_ingredient_allergens("Aceite de sésamo tostado")

    parsed = parse_exclude_allergens("lácteos, Frutos de cáscara, glu, desconocido, ")
    assert parsed == {"milk", "nuts", "gluten"}


def test_allergens_dag_overrides_exclude_filter_and_markdown_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify recursive sub-recipe DAG propagation, overrides, API exclude_allergen filter, and MD round-trip."""
    with isolated_w50_env(monkeypatch) as (client, _session_local):
        fumet = _make_sample_recipe(
            slug="fumet-base-p1",
            title="Fumet Base P1",
            category="Salsas y Fondos",
            is_subrecipe=True,
            ingredients=[
                Ingredient(name="Espinas de rape fresco", amount=500, unit="g"),
                Ingredient(name="Mantequilla francesa", amount=40, unit="g"),
                Ingredient(name="Vino blanco seco", amount=150, unit="ml"),
            ],
        )
        arroz = _make_sample_recipe(
            slug="arroz-marinero-p1",
            title="Arroz Marinero P1",
            category="Arroces y Pastas",
            ingredients=[
                Ingredient(name="Arroz bomba", amount=320, unit="g"),
                Ingredient(name="Gamba roja", amount=8, unit="ud"),
            ],
            subrecipes=[
                SubRecipeLink(
                    recipe_id="fumet-base-p1", name="Fumet Base P1", amount=1000, unit="ml"
                )
            ],
            overrides=AllergenOverrides(include=["celery"], exclude=["sulphites"]),
        )
        safe_salad = _make_sample_recipe(
            slug="escalivada-pura-p1",
            title="Escalivada Pura P1",
            category="Verduras y Guarniciones",
            ingredients=[
                Ingredient(name="Berenjena asada", amount=2, unit="ud"),
                Ingredient(name="Pimiento rojo", amount=2, unit="ud"),
            ],
        )

        for rec in (fumet, arroz, safe_salad):
            resp = client.post("/api/recipes", json=rec.model_dump())
            assert resp.status_code == 200

        detail = client.get("/api/recipes/arroz-marinero-p1")
        assert detail.status_code == 200
        body = detail.json()
        codes = {item["code"]: item for item in body["allergens"]}
        assert set(codes) == {"crustaceans", "fish", "milk", "celery"}
        assert "sulphites" not in codes
        assert codes["crustaceans"]["source"] == "direct"
        assert codes["fish"]["source"] == "subrecipe"
        assert "Fumet Base P1" in codes["fish"]["subrecipes"]
        assert codes["celery"]["source"] == "manual"
        assert len(body["substitutions"]) >= 2

        no_crust = client.get("/api/recipes", params={"exclude_allergen": "crustaceans"})
        assert no_crust.status_code == 200
        slugs_no_crust = {r["id"] for r in no_crust.json()}
        assert "arroz-marinero-p1" not in slugs_no_crust
        assert {"fumet-base-p1", "escalivada-pura-p1"} <= slugs_no_crust

        no_fish = client.get("/api/recipes", params={"exclude_allergen": "pescado"})
        assert no_fish.status_code == 200
        assert [r["id"] for r in no_fish.json()] == ["escalivada-pura-p1"]

        paginated = client.get(
            "/api/recipes", params={"exclude_allergen": "lácteos", "limit": 1, "offset": 0}
        )
        assert paginated.status_code == 200
        assert [r["id"] for r in paginated.json()] == ["escalivada-pura-p1"]

        md_resp = client.get("/api/recipes/arroz-marinero-p1/markdown")
        assert md_resp.status_code == 200
        md_text = md_resp.text
        assert "## Alérgenos (EU-14) y Sustituciones" in md_text

        put_md = client.put("/api/recipes/arroz-marinero-p1/markdown", json={"content": md_text})
        assert put_md.status_code == 200
        put_codes = {item["code"] for item in put_md.json()["allergens"]}
        assert put_codes == {"crustaceans", "fish", "milk", "celery"}

    # Direct enrichment fallback when subrecipes exist without DAG map loaded
    sub_only, _ = compute_recipe_allergens_and_substitutions(
        enrich_recipe_allergens(arroz, {"fumet-base-p1": fumet, "arroz-marinero-p1": arroz}),
        recipes_by_slug=None,
    )
    assert any(a.code == "fish" and a.source == "subrecipe" for a in sub_only)


def test_menu_plan_shopping_normalization_aisles_and_menu_allergens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify kg/g & l/cl/ml normalization, market aisle grouping, and menu allergen aggregation."""
    norm_amt, norm_unit = normalize_qty_and_unit(0.75, "kg")
    assert (norm_amt, norm_unit) == (750.0, "g")
    disp_amt, disp_unit = format_display_qty(1500.0, "g")
    assert (disp_amt, disp_unit) == (1.5, "kg")
    assert classify_market_aisle("Carrillera de cerdo ibérico") == "Carnicería y Charcutería"
    assert classify_market_aisle("Ingredient Desconocido ZZZ") == "Otros"

    with isolated_w50_env(monkeypatch) as (client, session_local):
        with session_local() as session:
            session.add(
                WineRecord(
                    slug="rioja-reserva-test",
                    name="Rioja Reserva Test",
                    winery="Bodegas Test",
                    appellation="D.O.Ca. Rioja",
                    wine_type="Red",
                    vintage=2019,
                    price_eur=Decimal("28.00"),
                    serving_temp_c=Decimal("16.0"),
                    decant_minutes=30,
                    glass_type="Borgoña",
                    body=Decimal("4.00"),
                    acidity=Decimal("3.50"),
                    tannins=Decimal("3.80"),
                    fruit=Decimal("3.60"),
                    oak=Decimal("3.70"),
                    tasting_notes="Fruta negra y especias.",
                )
            )
            session.commit()

        course_one = _make_sample_recipe(
            slug="lubina-pase-1",
            title="Lubina Pase 1",
            category="Pescados y Mariscos",
            ingredients=[
                Ingredient(name="Lomo de lubina salvaje", amount=0.6, unit="kg"),
                Ingredient(name="AOVE", amount=25, unit="cl"),
                Ingredient(name="Mantequilla", amount=50, unit="g"),
            ],
        )
        course_two = _make_sample_recipe(
            slug="carrillera-pase-2",
            title="Carrillera Pase 2",
            category="Carnes y Caza",
            ingredients=[
                Ingredient(name="Carrillera ibérica", amount=800, unit="g"),
                Ingredient(name="AOVE", amount=800, unit="ml"),
                Ingredient(name="Lomo de lubina salvaje", amount=500, unit="g"),
            ],
        )
        assert client.post("/api/recipes", json=course_one.model_dump()).status_code == 200
        assert client.post("/api/recipes", json=course_two.model_dump()).status_code == 200

        plan_resp = client.post(
            "/api/menu-plan",
            json={
                "courses": [
                    {"recipe_slug": "lubina-pase-1", "servings": 4},
                    {"recipe_slug": "carrillera-pase-2", "servings": 4},
                ],
                "service_time": "21:30",
            },
        )
        assert plan_resp.status_code == 200
        plan = plan_resp.json()

        menu_allergens = {a["code"] for a in plan["allergens"]}
        assert {"fish", "milk"} <= menu_allergens
        assert all("allergens" in course for course in plan["courses"])

        shopping_by_name = {item["name"]: item for item in plan["shopping_list"]}
        assert shopping_by_name["Lomo de lubina salvaje"]["unit"] == "kg"
        assert shopping_by_name["Lomo de lubina salvaje"]["total_amount"] == 1.1
        assert shopping_by_name["Lomo de lubina salvaje"]["aisle"] == "Pescadería y Marisco"
        assert shopping_by_name["AOVE"]["unit"] == "l"
        assert shopping_by_name["AOVE"]["total_amount"] == 1.05
        assert shopping_by_name["AOVE"]["aisle"] == "Bodega, Aceites y Vinagres"
        assert shopping_by_name["Carrillera ibérica"]["aisle"] == "Carnicería y Charcutería"


def test_bundle_export_and_import_roundtrip_topological_dag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify GET /api/export/bundle and POST /api/import/bundle preserve utensils, DAGs, overrides, and iterations."""
    with isolated_w50_env(monkeypatch) as (client, _session_local):
        utensil = UtensilCatalogItem(
            id="roner-pro",
            name="Roner Pro",
            category="Cocción",
            owned=True,
            specs="Inmersión 0.1C",
        )
        assert client.post("/api/utensils", json=utensil.model_dump()).status_code == 200

        child = _make_sample_recipe(
            slug="zzz-caldo-corto",
            title="Caldo Corto ZZZ",
            category="Salsas y Fondos",
            is_subrecipe=True,
            ingredients=[Ingredient(name="Rama de apio", amount=60, unit="g")],
        )
        parent = _make_sample_recipe(
            slug="aaa-merluza-confitada",
            title="Merluza Confitada AAA",
            category="Pescados y Mariscos",
            ingredients=[Ingredient(name="Lomo de merluza", amount=600, unit="g")],
            subrecipes=[
                SubRecipeLink(
                    recipe_id="zzz-caldo-corto", name="Caldo Corto ZZZ", amount=250, unit="ml"
                )
            ],
            overrides=AllergenOverrides(include=["sulphites"]),
            iterations=[
                IterationEntry(
                    version="v1.1",
                    date="2026-12-09",
                    changes="Punto nacarado a 52C",
                    next_steps="Probar con salicornia",
                )
            ],
        )
        assert client.post("/api/recipes", json=child.model_dump()).status_code == 200
        assert client.post("/api/recipes", json=parent.model_dump()).status_code == 200

        export_resp = client.get("/api/export/bundle")
        assert export_resp.status_code == 200
        assert "application/zip" in export_resp.headers["content-type"]
        bundle_bytes = export_resp.content

        with zipfile.ZipFile(io.BytesIO(bundle_bytes), "r") as zf:
            names = set(zf.namelist())
            assert {"manifest.json", "utensils.yaml", "iterations.json"} <= names
            assert "recipes/aaa-merluza-confitada.md" in names
            assert "recipes/zzz-caldo-corto.md" in names

    # Restore exported zip into a brand new empty isolated database
    with isolated_w50_env(monkeypatch) as (fresh_client, _fresh_session):
        import_resp = fresh_client.post(
            "/api/import/bundle",
            files={"file": ("backup.zip", bundle_bytes, "application/zip")},
        )
        assert import_resp.status_code == 200
        imported = import_resp.json()
        assert imported["recipes_imported"] == 2
        assert imported["utensils_imported"] == 1
        assert imported["iterations_imported"] == 1

        restored_parent = fresh_client.get("/api/recipes/aaa-merluza-confitada")
        assert restored_parent.status_code == 200
        pdata = restored_parent.json()
        pcodes = {a["code"] for a in pdata["allergens"]}
        assert {"fish", "celery", "sulphites"} <= pcodes
        assert len(pdata["iterations"]) == 1

        # Empty archive returns warning cleanly without failing
        empty_buf = io.BytesIO()
        with zipfile.ZipFile(empty_buf, "w") as empty_zf:
            empty_zf.writestr("manifest.json", '{"format_version": "1.0"}')
        empty_import = fresh_client.post(
            "/api/import/bundle",
            files={"file": ("empty.zip", empty_buf.getvalue(), "application/zip")},
        )
        assert empty_import.status_code == 200
        assert empty_import.json()["warnings"]


def _make_zip_bytes(entries: list[tuple[str, bytes, int | None]]) -> bytes:
    """Create a synthetic zip archive with optional POSIX external_attr mode bits."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if mode is not None:
                info.external_attr = (mode & 0xFFFF) << 16
            zf.writestr(info, data)
    return buf.getvalue()


def test_bundle_import_security_hardening_zip_slip_symlink_and_zip_bomb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject zip-slip traversal, symlinks, invalid YAML, oversized payloads, and zip bombs."""
    with isolated_w50_env(monkeypatch) as (client, _session_local):
        # Empty upload and corrupt zip
        assert (
            client.post(
                "/api/import/bundle", files={"file": ("bad.zip", b"", "application/zip")}
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/import/bundle", files={"file": ("bad.zip", b"not-a-zip", "application/zip")}
            ).status_code
            == 400
        )

        malicious_paths = [
            "../evil.md",
            "recipes/../../etc/passwd.md",
            "recipes\\win.md",
            "/etc/passwd",
            "C:/temp/bad.md",
            "recipes/.hidden.md",
            "arbitrary/script.sh",
        ]
        for bad_path in malicious_paths:
            zbytes = _make_zip_bytes([(bad_path, b"payload", None)])
            resp = client.post(
                "/api/import/bundle", files={"file": ("bad.zip", zbytes, "application/zip")}
            )
            assert resp.status_code == 400, f"Expected 400 for {bad_path}"

        # POSIX symlink rejection
        symlink_zip = _make_zip_bytes([("recipes/link.md", b"/etc/shadow", stat.S_IFLNK | 0o777)])
        assert (
            client.post(
                "/api/import/bundle", files={"file": ("sym.zip", symlink_zip, "application/zip")}
            ).status_code
            == 400
        )

        # Non-UTF8 & malformed utensils/markdown rejection
        non_utf8_zip = _make_zip_bytes([("recipes/bad.md", b"\xff\xfe\x00\x01", None)])
        assert (
            client.post(
                "/api/import/bundle", files={"file": ("utf8.zip", non_utf8_zip, "application/zip")}
            ).status_code
            == 400
        )
        bad_utensils_zip = _make_zip_bytes([("utensils.yaml", b"utensils: [not-valid", None)])
        assert (
            client.post(
                "/api/import/bundle",
                files={"file": ("ut.zip", bad_utensils_zip, "application/zip")},
            ).status_code
            == 400
        )
        bad_md_zip = _make_zip_bytes(
            [("recipes/bad.md", b"---\n[broken: yaml\n---\n# Sin titulo valido\n", None)]
        )
        assert (
            client.post(
                "/api/import/bundle", files={"file": ("md.zip", bad_md_zip, "application/zip")}
            ).status_code
            == 400
        )

        # Compressed upload cap (413)
        monkeypatch.setattr(app_config.settings, "max_bundle_upload_bytes", 128)
        big_zip = _make_zip_bytes([("recipes/ok.md", b"x" * 600, None)])
        assert (
            client.post(
                "/api/import/bundle", files={"file": ("big.zip", big_zip, "application/zip")}
            ).status_code
            == 413
        )

        # Zip bomb (high compression ratio on repetitive >1 MiB entry) -> 400
        monkeypatch.setattr(app_config.settings, "max_bundle_upload_bytes", 10 * 1024 * 1024)
        bomb_zip = _make_zip_bytes([("recipes/bomb.md", b"A" * (1_500_000), None)])
        bomb_resp = client.post(
            "/api/import/bundle", files={"file": ("bomb.zip", bomb_zip, "application/zip")}
        )
        assert bomb_resp.status_code == 400
        assert "zip bomb" in bomb_resp.json()["detail"].lower()

    # Direct helper bounds checks (max_entries & per-entry/total byte caps)
    dummy_repo = RecipeRepository(session_factory=sessionmaker())
    many_entries = _make_zip_bytes([(f"recipes/r{i}.md", b"hi", None) for i in range(4)])
    with pytest.raises(BundleTooLargeError):
        import_recipes_bundle(many_entries, dummy_repo, max_entries=2)

    over_entry = _make_zip_bytes([("recipes/big.md", b"0123456789abcdef", None)])
    with pytest.raises(BundleTooLargeError):
        import_recipes_bundle(over_entry, dummy_repo, max_entry_bytes=8, max_total_bytes=100)

    over_total = _make_zip_bytes(
        [("recipes/a.md", b"0123456789", None), ("recipes/b.md", b"0123456789", None)]
    )
    with pytest.raises(BundleTooLargeError):
        import_recipes_bundle(over_total, dummy_repo, max_entry_bytes=20, max_total_bytes=15)


def test_curated_pairing_links_and_sync_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify exact + curated alias dish_recipe_links generation and idempotent POST /api/pairing/sync."""
    with isolated_w50_env(monkeypatch) as (client, session_local):
        for r_slug, r_title in (
            ("lubina-salvaje-pil-pil", "Lubina Salvaje al Pil-Pil"),
            ("arroz-meloso-carrillera-setas", "Arroz Meloso de Carrillera y Setas"),
            ("hongos-boletus-yema", "Hongos Boletus y Yema"),
            ("escalivada-catalana", "Escalivada Catalana"),
        ):
            assert (
                client.post(
                    "/api/recipes",
                    json=_make_sample_recipe(slug=r_slug, title=r_title).model_dump(),
                ).status_code
                == 200
            )

        with session_local() as session:
            for d_slug, d_name in (
                ("lubina-salvaje-pil-pil", "Lubina Salvaje al Pil-Pil"),
                ("carrilleras-ibericas", "Carrilleras Ibéricas"),
                ("risotto-funghi-porcini", "Risotto Funghi Porcini"),
                ("burrata-pugliese", "Burrata Pugliese"),
            ):
                session.add(
                    DishRecord(
                        slug=d_slug,
                        name=d_name,
                        category="Principales",
                        description="Plato Vinum Pulse",
                        body=Decimal("3.00"),
                        acidity=Decimal("3.00"),
                        tannins=Decimal("2.50"),
                        fruit=Decimal("3.00"),
                        oak=Decimal("2.00"),
                        suggested_wine_type="Red",
                    )
                )
            session.commit()

        sync1 = client.post("/api/pairing/sync")
        assert sync1.status_code == 200
        assert sync1.json()["created"] == 4
        assert sync1.json()["total_links"] == 4

        sync2 = client.post("/api/pairing/sync")
        assert sync2.status_code == 200
        assert sync2.json()["created"] == 0
        assert sync2.json()["total_links"] == 4

        links_resp = client.get("/api/pairing/links")
        assert links_resp.status_code == 200
        pairs = {
            (row["dish_slug"], row["recipe_slug"], row["match_source"]) for row in links_resp.json()
        }
        assert ("lubina-salvaje-pil-pil", "lubina-salvaje-pil-pil", "curated") in pairs
        assert ("carrilleras-ibericas", "arroz-meloso-carrillera-setas", "curated") in pairs
        assert ("risotto-funghi-porcini", "hongos-boletus-yema", "curated") in pairs
        assert ("burrata-pugliese", "escalivada-catalana", "curated") in pairs


def test_prometheus_metrics_and_zero_cardinality_explosion(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify deterministic Prometheus 0.0.4 output and bounded route template labels on 404s."""
    with isolated_w50_env(monkeypatch) as (client, _session_local):
        assert client.get("/healthz").status_code == 200
        assert client.get("/api/recipes", params={"exclude_allergen": "gluten"}).status_code == 200
        assert client.get("/api/recipes/slug-aleatorio-uno-999").status_code == 404
        assert client.get("/api/recipes/slug-aleatorio-dos-888").status_code == 404
        assert client.get("/ruta-inexistente-zzz-123").status_code == 404
        assert client.get("/api/export/bundle").status_code == 200

        metrics_resp = client.get("/metrics")
        assert metrics_resp.status_code == 200
        assert "text/plain; version=0.0.4" in metrics_resp.headers["content-type"]
        body = metrics_resp.text

        assert "# TYPE mise_http_requests_total counter" in body
        assert "# TYPE mise_http_request_duration_seconds histogram" in body
        assert "# TYPE mise_recipes_total gauge" in body
        assert "# TYPE mise_bundle_operations_total counter" in body
        assert "# TYPE mise_ai_daily_quota_limit gauge" in body
        assert 'route="/api/recipes/{recipe_id}"' in body
        assert 'route="__unmatched__"' in body
        assert "slug-aleatorio-uno-999" not in body
        assert "ruta-inexistente-zzz-123" not in body


def test_ai_text_ssrf_allowlist_httpx_retries_and_daily_quota(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify HTTPS + host allowlist anti-SSRF, redirect blocking, 429/5xx retries, and FinOps quota."""
    # SSRF and scheme/host rejections
    for bad_url in (
        "http://generativelanguage.googleapis.com/v1beta",
        "https://user:pass@generativelanguage.googleapis.com/v1beta",
        "https://127.0.0.1/v1beta",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/v1beta",
        "https://localhost/v1beta",
        "https://evil.attacker.example/v1beta",
    ):
        with pytest.raises(AIConfigurationError):
            validate_ai_base_url(bad_url)

    assert (
        validate_ai_base_url("https://generativelanguage.googleapis.com/v1beta/")
        == "https://generativelanguage.googleapis.com/v1beta"
    )

    # Redirect must fail closed without following
    class _RedirectClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> _RedirectClient:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def post(self, _url: str, **_kwargs: Any) -> httpx.Response:
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/steal"})

    monkeypatch.setattr("app.ai_text.httpx.Client", _RedirectClient)
    with pytest.raises(AIProviderError, match=r"(?i)redirección"):
        improve_culinary_text(
            field="chef_notes",
            text="Texto base para mejorar.",
            api_key="test-key",
            quota_tracker=DailyAIQuotaTracker(),
        )

    # Bounded retries on 429 & 503 followed by 200
    call_count = 0

    class _RetryClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> _RetryClient:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def post(self, url: str, **_kwargs: Any) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return httpx.Response(
                    429, headers={"Retry-After": "0"}, request=httpx.Request("POST", url)
                )
            if call_count == 2:
                return httpx.Response(503, text="Upstream busy", request=httpx.Request("POST", url))
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": "Texto gastronómico refinado."}]}}
                    ]
                },
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr("app.ai_text.httpx.Client", _RetryClient)
    monkeypatch.setattr("app.ai_text.time.sleep", lambda _s: None)
    tracker = DailyAIQuotaTracker()
    improved, model = improve_culinary_text(
        field="plating_notes",
        text="Emplatado sencillo.",
        api_key="test-key",
        daily_limit=2,
        max_retries=2,
        retry_backoff_seconds=0.0,
        quota_tracker=tracker,
    )
    assert improved == "Texto gastronómico refinado."
    assert model == "gemini-2.5-flash"
    assert call_count == 3

    # Quota limit enforcement & UTC date rollover reset
    day_ref = date(2026, 12, 9)
    dated_tracker = DailyAIQuotaTracker(date_provider=lambda: day_ref)
    assert dated_tracker.consume(1) == 1
    with pytest.raises(AIQuotaExceededError):
        dated_tracker.consume(1)
    day_ref = date(2026, 12, 10)
    assert dated_tracker.consume(1) == 1

    # End-to-end API 429 quota response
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
                json={"candidates": [{"content": {"parts": [{"text": "Texto permitido."}]}}]},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr("app.ai_text.httpx.Client", _SuccessClient)
    with isolated_w50_env(monkeypatch) as (client, _session_local):
        monkeypatch.setattr(app_config.settings, "ai_api_key", "test-key")
        monkeypatch.setattr(app_config.settings, "ai_daily_limit", 1)
        ok_resp = client.post(
            "/api/ai/improve-text", json={"field": "subtitle", "text": "Primer uso permitido"}
        )
        assert ok_resp.status_code == 200
        blocked_resp = client.post(
            "/api/ai/improve-text", json={"field": "subtitle", "text": "Segundo uso"}
        )
        assert blocked_resp.status_code == 429
