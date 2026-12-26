"""Unit and API tests for the unified recipe importer and demo card template."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

import app.main as main_module
from app.database import Base, create_db_engine
from app.importer import (
    _extract_jsonld_rating,
    _first_image_url,
    _parse_iso8601_duration,
    _parse_jsonld_yield,
    build_demo_import_template,
    import_recipes_payload,
    parse_import_document,
)
from app.jsonld import render_recipe_jsonld
from app.metrics import metrics_registry
from app.models import (
    Ingredient,
    Recipe,
    RecipeImportItemRequest,
    RecipeImportRequest,
    SubRecipeLink,
    UtensilCatalogItem,
)
from app.repository import RecipeRepository, SubrecipeCycleError
from app.storage import parse_recipe_markdown_text

_UTENSILS_FILE = Path(__file__).resolve().parent.parent / "data" / "utensils.yaml"


def _seed_real_utensils(repo: RecipeRepository) -> None:
    """Seed utensils from data/utensils.yaml into an isolated test repository."""
    raw = yaml.safe_load(_UTENSILS_FILE.read_text(encoding="utf-8")) or []
    repo.save_utensils([UtensilCatalogItem.model_validate(item) for item in raw])


@pytest.fixture()
def isolated_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[tuple[TestClient, RecipeRepository]]:
    """Provide a TestClient and RecipeRepository backed by an isolated SQLite database."""
    db_file = tmp_path / "recipe_import.db"
    test_engine = create_db_engine(f"sqlite:///{db_file}")
    test_session_local = sessionmaker(
        bind=test_engine,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )
    test_repo = RecipeRepository(session_factory=test_session_local)
    Base.metadata.create_all(bind=test_engine)
    _seed_real_utensils(test_repo)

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
    with TestClient(main_module.app) as client:
        yield client, test_repo
    metrics_registry.reset()
    test_engine.dispose()


def _minimal_md(body: str) -> str:
    """Wrap YAML lines in standard Markdown frontmatter delimiters."""
    return f"---\n{body.strip()}\n---\n\n# Receta\n"


def test_demo_template_endpoints_and_round_trip(
    isolated_env: tuple[TestClient, RecipeRepository],
) -> None:
    """Template endpoint serves valid annotated Markdown/JSON with optional download headers."""
    client, repo = isolated_env

    md_resp = client.get("/api/recipes/import/template")
    assert md_resp.status_code == 200
    assert md_resp.headers["content-type"].startswith("text/markdown")
    assert "content-disposition" not in md_resp.headers
    md_text = md_resp.text
    assert "Merluza de Pincho en Salsa Verde con Almejas" in md_text
    assert "[OBLIGATORIO]" in md_text
    assert "[OPCIONAL]" in md_text
    assert "cocotte-hierro-26" in md_text

    # Both strict markdown parser and unified importer accept the template cleanly.
    strict_parsed = parse_recipe_markdown_text(md_text, strict_yaml=True)
    assert strict_parsed is not None
    assert strict_parsed.id == "merluza-salsa-verde-almejas"
    assert strict_parsed.category == "Pescados y Mariscos"

    detected, parsed_recipe, errors, warnings = parse_import_document(md_text)
    assert detected == "markdown"
    assert parsed_recipe is not None
    assert errors == []
    assert warnings == []

    md_dl = client.get("/api/recipes/import/template?format=markdown&download=true")
    assert md_dl.status_code == 200
    assert md_dl.headers["content-disposition"] == 'attachment; filename="tarjeta-demo-receta.md"'

    json_dl = client.get("/api/recipes/import/template?format=json&download=true")
    assert json_dl.status_code == 200
    assert json_dl.headers["content-type"].startswith("application/json")
    assert (
        json_dl.headers["content-disposition"] == 'attachment; filename="tarjeta-demo-receta.json"'
    )
    json_payload = json.loads(json_dl.text)
    assert json_payload["id"] == "merluza-salsa-verde-almejas"
    assert "allergens" not in json_payload
    assert "substitutions" not in json_payload

    # Dry-run import on demo markdown returns valid preview with EU-14 allergens and zero warnings.
    dry_md = client.post(
        "/api/recipes/import",
        json={
            "dry_run": True,
            "items": [{"filename": "demo.md", "content": md_text}],
        },
    )
    assert dry_md.status_code == 200
    dry_data = dry_md.json()
    assert dry_data["total"] == 1
    assert dry_data["valid_count"] == 1
    assert dry_data["imported_count"] == 0
    assert dry_data["error_count"] == 0
    item = dry_data["items"][0]
    assert item["status"] == "valid"
    assert item["warnings"] == []
    allergen_codes = {a["code"] for a in item["recipe"]["allergens"]}
    assert {"fish", "molluscs", "gluten", "sulphites"}.issubset(allergen_codes)
    assert repo.get_recipe("merluza-salsa-verde-almejas") is None

    # Apply import persists demo markdown and records import metric.
    apply_md = client.post(
        "/api/recipes/import",
        json={
            "dry_run": False,
            "items": [{"filename": "demo.md", "content": md_text}],
        },
    )
    assert apply_md.status_code == 200
    assert apply_md.json()["imported_count"] == 1
    assert apply_md.json()["items"][0]["status"] == "imported"
    assert repo.get_recipe("merluza-salsa-verde-almejas") is not None

    metrics_text = client.get("/metrics").text
    assert 'mise_recipe_mutations_total{operation="import"} 1' in metrics_text

    # Demo JSON also imports cleanly via rename policy without errors.
    apply_json = client.post(
        "/api/recipes/import",
        json={
            "dry_run": False,
            "on_conflict": "rename",
            "items": [{"filename": "demo.json", "content": json_dl.text}],
        },
    )
    assert apply_json.status_code == 200
    res = apply_json.json()["items"][0]
    assert res["detected_format"] == "json"
    assert res["status"] == "renamed"
    assert res["conflict"] is True
    assert res["resolved_slug"] == "merluza-salsa-verde-almejas-2"
    assert res["errors"] == []


def test_pure_yaml_and_json_formats_and_bom_handling() -> None:
    """Importer auto-detects pure YAML (with comments), BOM-prefixed Markdown, and JSON."""
    yaml_doc = """
# Receta de prueba en YAML puro
title: Gazpacho Técnico
category: Entrantes y Cuchara
servings: 4
ingredients:
  - name: Tomate pera maduro
    amount: 1000
    unit: g
"""
    detected_y, rec_y, err_y, warn_y = parse_import_document(yaml_doc, filename="gazpacho.yml")
    assert detected_y == "yaml"
    assert err_y == []
    assert warn_y == []
    assert rec_y is not None
    assert rec_y.id == "gazpacho-tecnico"

    # Auto-detect pure YAML without filename extension too.
    detected_y2, rec_y2, err_y2, _ = parse_import_document(yaml_doc)
    assert detected_y2 == "yaml"
    assert err_y2 == []
    assert rec_y2 is not None

    # UTF-8 BOM + CRLF frontmatter Markdown.
    bom_md = "\ufeff---\r\ntitle: Caldo Corto\r\ncategory: Fondo / Base\r\n---\r\n\r\n# Caldo\r\n"
    detected_m, rec_m, err_m, _ = parse_import_document(bom_md)
    assert detected_m == "markdown"
    assert err_m == []
    assert rec_m is not None
    assert rec_m.id == "caldo-corto"

    # JSON template object.
    json_str = build_demo_import_template("json")
    detected_j, rec_j, err_j, _ = parse_import_document(json_str, filename="receta.txt")
    assert detected_j == "json"
    assert err_j == []
    assert rec_j is not None
    assert rec_j.title == "Merluza de Pincho en Salsa Verde con Almejas"


def test_jsonld_single_graph_sections_and_round_trip(
    isolated_env: tuple[TestClient, RecipeRepository],
) -> None:
    """Schema.org JSON-LD importer handles single Recipe, @graph, lists, HowToSection, and durations."""
    client, repo = isolated_env

    single_ld = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "name": "Pisto Manchego Confitado",
        "description": "Verduras asadas lentamente",
        "recipeCategory": ["Platos Vegetarianos y Setas", "Entrantes y Cuchara"],
        "recipeYield": "6 raciones",
        "prepTime": "PT25M",
        "cookTime": "PT1H15M",
        "totalTime": "PT2H",
        "keywords": "pisto, huerta, confitado",
        "image": [
            "https://example.com/pisto-cover.webp",
            {"@type": "ImageObject", "url": "https://example.com/pisto-step.webp"},
        ],
        "tool": [{"@type": "HowToTool", "name": "Sartén de acero"}, "Cuchillo cebollero"],
        "aggregateRating": {"@type": "AggregateRating", "ratingValue": "4.8"},
        "recipeIngredient": ["500 g tomate maduro", "2 ud calabacines", "Sal al gusto"],
        "recipeInstructions": [
            {
                "@type": "HowToSection",
                "name": "Preparación",
                "itemListElement": [
                    {
                        "@type": "HowToStep",
                        "name": "Corte",
                        "text": "Cortar en brunoise regular.",
                        "image": "https://example.com/corte.webp",
                    }
                ],
            },
            "Confitar a fuego lento hasta concentrar.",
        ],
    }

    resp = client.post(
        "/api/recipes/import",
        json={
            "dry_run": False,
            "items": [{"filename": "pisto.jsonld", "content": json.dumps(single_ld)}],
        },
    )
    assert resp.status_code == 200
    body = resp.json()["items"][0]
    assert body["detected_format"] == "jsonld"
    assert body["status"] == "imported"
    rec = body["recipe"]
    assert rec["servings"] == 6.0
    assert rec["yield_unit"] == "raciones"
    assert rec["category"] == "Platos Vegetarianos y Setas"
    assert rec["timings"] == {
        "prep_minutes": 25,
        "cook_minutes": 75,
        "rest_minutes": 20,
        "rest_notes": "",
    }
    assert rec["rating"] == 4.8
    assert rec["cover_photo"] == "https://example.com/pisto-cover.webp"
    assert len(rec["gallery"]) == 1
    assert rec["steps"][0]["title"] == "Preparación · Corte"
    assert rec["steps"][0]["photo"] == "https://example.com/corte.webp"
    assert rec["steps"][1]["instruction"] == "Confitar a fuego lento hasta concentrar."
    assert len(rec["ingredients"]) == 3
    assert rec["ingredients"][0]["amount"] == 500.0
    assert rec["ingredients"][2]["amount"] is None

    # @graph wrapper containing Recipe node.
    graph_ld = {
        "@context": "https://schema.org",
        "@graph": [
            {"@type": "WebPage", "name": "Blog"},
            {
                "@type": "https://schema.org/Recipe",
                "identifier": "salsa-romesco-ld",
                "name": "Salsa Romesco",
                "recipeCategory": "Fondo / Base",
                "recipeYield": 8,
                "prepTime": "P1DT1H",
                "recipeIngredient": ["100 g almendras tostadas"],
                "recipeInstructions": "Triturar todo hasta emulsionar.",
            },
        ],
    }
    det_g, rec_g, err_g, _ = parse_import_document(json.dumps(graph_ld))
    assert det_g == "jsonld"
    assert err_g == []
    assert rec_g is not None
    assert rec_g.id == "salsa-romesco-ld"
    assert rec_g.timings.prep_minutes == 1500
    assert rec_g.servings == 8.0

    # List wrapper JSON-LD.
    list_ld = [{"@type": "Recipe", "name": "Alioli Clásico", "recipeInstructions": []}]
    det_l, rec_l, err_l, _ = parse_import_document(json.dumps(list_ld))
    assert det_l == "jsonld"
    assert err_l == []
    assert rec_l is not None

    # Round-trip from existing exporter app.jsonld.render_recipe_jsonld.
    stored_pisto = repo.get_recipe("pisto-manchego-confitado")
    assert stored_pisto is not None
    exported_jsonld = render_recipe_jsonld(stored_pisto)
    det_rt, rec_rt, err_rt, _ = parse_import_document(exported_jsonld)
    assert det_rt == "jsonld"
    assert err_rt == []
    assert rec_rt is not None
    assert rec_rt.id == "pisto-manchego-confitado"

    # Missing @type: Recipe in JSON-LD reports clean error.
    bad_ld = {"@context": "https://schema.org", "@type": "Article", "name": "No soy receta"}
    det_b, rec_b, err_b, _ = parse_import_document(json.dumps(bad_ld))
    assert det_b == "jsonld"
    assert rec_b is None
    assert err_b[0].field == "jsonld"


def test_jsonld_helper_edge_cases() -> None:
    """Direct edge-case checks for JSON-LD duration, yield, rating, and image parsers."""
    assert _parse_iso8601_duration("PT") is None
    assert _parse_iso8601_duration("invalid") is None
    assert _parse_iso8601_duration(123) is None
    assert _parse_iso8601_duration("PT1M40S") == 2
    assert _parse_jsonld_yield(True) == (4.0, "raciones")
    assert _parse_jsonld_yield("sin numeros") == (4.0, "raciones")
    assert _parse_jsonld_yield("") == (4.0, "raciones")
    assert _extract_jsonld_rating({"ratingValue": "bad"}) == 0.0
    assert _extract_jsonld_rating({"ratingValue": True}) == 0.0
    assert _extract_jsonld_rating({"ratingValue": 9.0}) == 5.0
    assert (
        _first_image_url(["", {"contentUrl": "https://example.com/a.jpg"}])
        == "https://example.com/a.jpg"
    )
    assert _first_image_url(42) == ""


def test_anti_error_coercions_dates_and_techniques() -> None:
    """Unquoted YAML dates/datetimes coerce to ISO strings and techniques normalize with warnings."""
    raw = _minimal_md(
        """
title: Solomillo Sellado
category: Carnes y Caza
created_at: 2026-12-26 10:30:00
techniques:
  - marcado a la plancha
  - reduccion ligera
iterations:
  - version: v1.0
    date: 2026-12-26
    changes: Primera prueba de cocción
"""
    )
    detected, recipe, errors, warnings = parse_import_document(raw)
    assert detected == "markdown"
    assert errors == []
    assert recipe is not None
    assert recipe.created_at == "2026-12-26 10:30"
    assert recipe.iterations[0].date == "2026-12-26"
    assert "Sellado / Maillard" in recipe.techniques
    assert "Reducción / Glaseado" in recipe.techniques

    warning_fields = {w.field for w in warnings}
    assert "created_at" in warning_fields
    assert "iterations[0].date" in warning_fields
    assert "techniques" in warning_fields


def test_syntax_and_pydantic_validation_diagnostics(
    isolated_env: tuple[TestClient, RecipeRepository],
) -> None:
    """Syntax and schema errors produce clear Spanish diagnostics with line/field metadata."""
    client, _ = isolated_env

    bad_yaml = "title: Mal YAML\ningredients:\n  - name: [sin cerrar\n"
    bad_json = '{\n  "title": "Falta coma"\n  "servings": 4\n}'
    bad_schema = json.dumps(
        {
            "difficulty": 9,
            "servings": -2,
            "scaling_mode": "invalid_mode",
            "allergen_overrides": {"include": ["invalid_allergen"]},
            "ingredients": [{"name": "Agua", "amount": "mucho"}],
        }
    )
    blank_title = json.dumps({"title": "   "})
    missing_fm = "# Solo texto sin frontmatter ni bloques"
    bad_md_yaml = "---\ntitle: Rota\ningredients: [1, 2\n---\n"
    unknown_doc = "Esta línea es prosa libre sin estructura YAML ni JSON"
    non_dict_yaml = "- elemento-1\n- elemento-2\n"
    empty_yaml = "   # solo comentario\n"
    non_dict_json = '["no", "es", "objeto"]'

    resp = client.post(
        "/api/recipes/import",
        json={
            "dry_run": True,
            "items": [
                {"filename": "bad.yaml", "content": bad_yaml},
                {"filename": "bad.json", "content": bad_json},
                {"filename": "schema.json", "content": bad_schema},
                {"filename": "blank.json", "content": blank_title},
                {"filename": "nofm.md", "content": missing_fm},
                {"filename": "badfm.md", "content": bad_md_yaml},
                {"filename": "raw.txt", "content": unknown_doc},
                {"filename": "list.yaml", "content": non_dict_yaml},
                {"filename": "empty.yaml", "content": empty_yaml},
                {"filename": "list.json", "content": non_dict_json},
            ],
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["error_count"] == 10
    assert data["valid_count"] == 0
    items = data["items"]

    assert items[0]["errors"][0]["field"] == "yaml"
    assert items[0]["errors"][0]["line"] is not None

    assert items[1]["errors"][0]["field"] == "json"
    assert items[1]["errors"][0]["line"] == 3

    schema_fields = {e["field"] for e in items[2]["errors"]}
    assert "title" in schema_fields
    assert "difficulty" in schema_fields
    assert "servings" in schema_fields
    assert "scaling_mode" in schema_fields
    assert "allergen_overrides.include[0]" in schema_fields
    assert "ingredients[0].amount" in schema_fields

    assert items[3]["errors"][0]["field"] == "title"
    assert items[4]["errors"][0]["field"] == "markdown"
    assert items[5]["errors"][0]["field"] == "yaml"
    assert items[5]["errors"][0]["line"] is not None and items[5]["errors"][0]["line"] >= 2
    assert items[6]["detected_format"] == "unknown"
    assert items[6]["errors"][0]["field"] == "format"
    assert items[7]["errors"][0]["field"] == "yaml"
    assert items[8]["errors"][0]["field"] == "yaml"
    assert items[9]["errors"][0]["field"] == "json"


def test_conflict_policies_dry_run_and_apply(
    isolated_env: tuple[TestClient, RecipeRepository],
) -> None:
    """Policies rename, overwrite, and skip behave deterministically in dry-run and apply modes."""
    client, repo = isolated_env
    original = Recipe(
        id="tortilla-patata",
        title="Tortilla de Patata",
        subtitle="Original",
        category="Entrantes y Cuchara",
    )
    repo.save_recipe(original)

    updated_json = json.dumps(
        {
            "id": "tortilla-patata",
            "title": "Tortilla de Patata",
            "subtitle": "Nueva versión",
            "category": "Entrantes y Cuchara",
        }
    )

    # Dry-run checks (DB must remain unchanged).
    for policy, expected_status, expected_slug in (
        ("rename", "valid", "tortilla-patata-2"),
        ("overwrite", "valid", "tortilla-patata"),
        ("skip", "skipped", "tortilla-patata"),
    ):
        resp = client.post(
            "/api/recipes/import",
            json={
                "dry_run": True,
                "on_conflict": policy,
                "items": [{"filename": "t.json", "content": updated_json}],
            },
        )
        assert resp.status_code == 200
        item = resp.json()["items"][0]
        assert item["conflict"] is True
        assert item["status"] == expected_status
        assert item["resolved_slug"] == expected_slug

    assert repo.get_recipe("tortilla-patata-2") is None
    loaded = repo.get_recipe("tortilla-patata")
    assert loaded is not None and loaded.subtitle == "Original"

    # Apply skip.
    skip_resp = client.post(
        "/api/recipes/import",
        json={
            "dry_run": False,
            "on_conflict": "skip",
            "items": [{"filename": "t.json", "content": updated_json}],
        },
    )
    assert skip_resp.json()["skipped_count"] == 1
    assert skip_resp.json()["imported_count"] == 0
    assert skip_resp.json()["items"][0]["status"] == "skipped"

    # Apply rename (also test duplicate slug within the same batch).
    rename_resp = client.post(
        "/api/recipes/import",
        json={
            "dry_run": False,
            "on_conflict": "rename",
            "items": [
                {"filename": "t1.json", "content": updated_json},
                {"filename": "t2.json", "content": updated_json},
            ],
        },
    )
    assert rename_resp.json()["imported_count"] == 2
    assert rename_resp.json()["items"][0]["status"] == "renamed"
    assert rename_resp.json()["items"][0]["resolved_slug"] == "tortilla-patata-2"
    assert rename_resp.json()["items"][1]["status"] == "renamed"
    assert rename_resp.json()["items"][1]["resolved_slug"] == "tortilla-patata-3"
    assert repo.get_recipe("tortilla-patata-2") is not None
    assert repo.get_recipe("tortilla-patata-3") is not None

    # Apply overwrite.
    overwrite_resp = client.post(
        "/api/recipes/import",
        json={
            "dry_run": False,
            "on_conflict": "overwrite",
            "items": [{"filename": "t.json", "content": updated_json}],
        },
    )
    assert overwrite_resp.json()["items"][0]["status"] == "overwritten"
    overwritten = repo.get_recipe("tortilla-patata")
    assert overwritten is not None and overwritten.subtitle == "Nueva versión"


def test_topological_batch_import_parent_before_child(
    isolated_env: tuple[TestClient, RecipeRepository],
) -> None:
    """Parent listed before child sub-recipe imports cleanly with linked DAG allergens."""
    client, repo = isolated_env
    parent_doc = json.dumps(
        {
            "id": "arroz-pescado-dag",
            "title": "Arroz de Pescado DAG",
            "category": "Arroces",
            "subrecipes": [
                {
                    "recipe_id": "fumet-dag-test",
                    "name": "Fumet DAG",
                    "amount": 500,
                    "unit": "ml",
                }
            ],
            "ingredients": [{"name": "Arroz bomba", "amount": 200, "unit": "g"}],
        }
    )
    child_doc = json.dumps(
        {
            "id": "fumet-dag-test",
            "title": "Fumet DAG",
            "category": "Fondo / Base",
            "is_subrecipe": True,
            "ingredients": [{"name": "Espinas de merluza", "amount": 500, "unit": "g"}],
        }
    )

    # Preview propagates fish allergen from batch child to batch parent without missing-subrecipe warning.
    dry_resp = client.post(
        "/api/recipes/import",
        json={
            "dry_run": True,
            "items": [
                {"filename": "parent.json", "content": parent_doc},
                {"filename": "child.json", "content": child_doc},
            ],
        },
    )
    assert dry_resp.status_code == 200
    dry_parent = dry_resp.json()["items"][0]
    assert dry_parent["index"] == 0
    assert dry_parent["warnings"] == []
    assert "fish" in {a["code"] for a in dry_parent["recipe"]["allergens"]}

    # Apply persists child first so parent sub-recipe link is saved cleanly, keeping index order.
    apply_resp = client.post(
        "/api/recipes/import",
        json={
            "dry_run": False,
            "items": [
                {"filename": "parent.json", "content": parent_doc},
                {"filename": "child.json", "content": child_doc},
            ],
        },
    )
    assert apply_resp.status_code == 200
    items = apply_resp.json()["items"]
    assert [it["index"] for it in items] == [0, 1]
    assert apply_resp.json()["imported_count"] == 2

    saved_parent = repo.get_recipe("arroz-pescado-dag")
    assert saved_parent is not None
    assert [sr.recipe_id for sr in saved_parent.subrecipes] == ["fumet-dag-test"]
    assert "fish" in {a.code for a in saved_parent.allergens}


def test_contextual_warnings_self_reference_and_cycles(
    isolated_env: tuple[TestClient, RecipeRepository],
) -> None:
    """Contextual warnings fire cleanly while self-references, batch cycles, and DB cycles error."""
    client, repo = isolated_env

    warn_doc = json.dumps(
        {
            "id": "receta-con-avisos",
            "title": "Receta con Avisos",
            "category": "Categoría Inventada",
            "utensils": [
                {
                    "utensil_id": "utensilio-inexistente",
                    "name": "Utensilio Nuevo",
                    "mandatory": True,
                }
            ],
            "subrecipes": [
                {"recipe_id": "no-existe-subreceta", "name": "Fantasma", "amount": 100, "unit": "g"}
            ],
        }
    )
    self_ref_doc = json.dumps(
        {
            "id": "ciclo-propio",
            "title": "Ciclo Propio",
            "subrecipes": [{"recipe_id": "ciclo-propio", "name": "Sí misma"}],
        }
    )
    cyc_a = json.dumps(
        {
            "id": "ciclo-a",
            "title": "Ciclo A",
            "subrecipes": [{"recipe_id": "ciclo-b", "name": "B"}],
        }
    )
    cyc_b = json.dumps(
        {
            "id": "ciclo-b",
            "title": "Ciclo B",
            "subrecipes": [{"recipe_id": "ciclo-a", "name": "A"}],
        }
    )

    resp = client.post(
        "/api/recipes/import",
        json={
            "dry_run": True,
            "items": [
                {"filename": "warn.json", "content": warn_doc},
                {"filename": "self.json", "content": self_ref_doc},
                {"filename": "a.json", "content": cyc_a},
                {"filename": "b.json", "content": cyc_b},
            ],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["valid_count"] == 1
    assert body["error_count"] == 3

    warn_fields = {w["field"] for w in body["items"][0]["warnings"]}
    assert warn_fields == {"category", "utensils", "subrecipes"}
    assert body["items"][1]["errors"][0]["field"] == "subrecipes"
    assert body["items"][2]["status"] == "error"
    assert body["items"][3]["status"] == "error"

    # Simulate DB-level SubrecipeCycleError during persistence and verify it becomes an item error.
    child = Recipe(
        id="db-child",
        title="DB Child",
        category="Fondo / Base",
        is_subrecipe=True,
        ingredients=[Ingredient(name="Agua", amount=100, unit="ml")],
    )
    parent = Recipe(
        id="db-parent",
        title="DB Parent",
        category="Principal",
        subrecipes=[SubRecipeLink(recipe_id="db-child", name="DB Child")],
    )
    repo.save_recipe(child)
    repo.save_recipe(parent)

    class _CycleRaisingRepo:
        def list_recipes(self, *, limit: int = 100, offset: int = 0) -> list[Recipe]:
            return repo.list_recipes(limit=limit, offset=offset)

        def list_utensils(self) -> list[Any]:
            return repo.list_utensils()

        def save_recipe(self, recipe: Recipe, previous_slug: str | None = None) -> Recipe:
            raise SubrecipeCycleError(["db-child", "db-parent", "db-child"])

    direct_resp = import_recipes_payload(
        RecipeImportRequest(
            dry_run=False,
            on_conflict="overwrite",
            items=[
                RecipeImportItemRequest(
                    filename="db-child.json",
                    content=json.dumps(
                        {
                            "id": "db-child",
                            "title": "DB Child",
                            "category": "Fondo / Base",
                            "subrecipes": [{"recipe_id": "db-parent", "name": "DB Parent"}],
                        }
                    ),
                )
            ],
        ),
        _CycleRaisingRepo(),
    )
    assert direct_resp.error_count == 1
    assert direct_resp.imported_count == 0
    assert direct_resp.items[0].status == "error"
    assert direct_resp.items[0].errors[0].field == "subrecipes"
