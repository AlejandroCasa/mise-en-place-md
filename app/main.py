"""FastAPI application for Mise en Place MD backed by PostgreSQL + Vinum Pulse bridge."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

import httpx
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import text

from app import __version__
from app.ai_text import (
    AIConfigurationError,
    AIProviderError,
    AIQuotaExceededError,
    ai_quota_tracker,
    improve_culinary_text,
    resolve_ai_api_key,
)
from app.allergens import enrich_recipe_allergens
from app.bundle import (
    BundleSecurityError,
    BundleTooLargeError,
    export_recipes_bundle,
    import_recipes_bundle,
)
from app.capture import parse_quick_capture_text
from app.costing import build_recipe_cost_summary
from app.database import SessionLocal, engine, settings
from app.db_models import OutboxEventRecord
from app.importer import build_demo_import_template, import_recipes_payload
from app.jsonld import render_recipe_jsonld
from app.larder_bridge import deduct_cooked_ingredients_from_larder, get_live_fefo_suggestions
from app.metrics import metrics_registry
from app.models import (
    AIQuotaStatusResponse,
    BundleImportResponse,
    CellarBottleRecipesResponse,
    CellarBottleSummary,
    CookedIngredientItem,
    DishRecipeLinkRequest,
    DishRecipeLinkResponse,
    ImproveTextRequest,
    ImproveTextResponse,
    LarderDeductionResult,
    LarderFefoSuggestionsResponse,
    MenuPlanRequest,
    MenuPlanResponse,
    PairingLinkListItem,
    PairingSyncResponse,
    QuickCaptureRequest,
    Recipe,
    RecipeCookRequest,
    RecipeCookResponse,
    RecipeCostSummary,
    RecipeImportRequest,
    RecipeImportResponse,
    RecipeTestedUpdate,
    RecipeWineSuggestion,
    UtensilCatalogItem,
    WineSuggestionPreviewRequest,
)
from app.observability import RequestContextMiddleware
from app.planner import explode_recipe_scaled_ingredients
from app.repository import RecipeRepository, RecipeSortBy, SubrecipeCycleError, safe_media_filename
from app.security import SecurityPerimeterMiddleware, TokenBucketRateLimiter
from app.seed import seed_initial_data
from app.storage import (
    BASE_DIR,
    MEDIA_DIR,
    RECIPES_DIR,
    ensure_directories,
    parse_recipe_markdown_text,
    render_recipe_markdown,
)
from app.techniques import CANONICAL_TECHNIQUES
from app.upload_security import process_image_upload, read_bounded_upload

STATIC_DIR = Path(__file__).resolve().parent / "static"
repository = RecipeRepository(session_factory=SessionLocal)
ai_quota_tracker.bind_session_factory(lambda: SessionLocal())


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize directories, seed legacy markdown files if absent, and hydrate DB."""
    ensure_directories()
    seed_initial_data()
    repository.init_and_seed(db_engine=engine, import_markdown_files=True)
    yield


app = FastAPI(
    title="Atelier Culinario — Mise en Place MD",
    description=(
        "Technical Recipe & Culinary R&D Platform backed by PostgreSQL "
        "with bidirectional Vinum Pulse wine pairing."
    ),
    version=__version__,
    lifespan=lifespan,
)
app.state.larder_transport = None

ai_rate_limiter = TokenBucketRateLimiter(
    capacity=settings.ai_rate_limit_capacity,
    refill_per_sec=settings.ai_rate_limit_refill_per_sec,
)
upload_rate_limiter = TokenBucketRateLimiter(
    capacity=settings.upload_rate_limit_capacity,
    refill_per_sec=settings.upload_rate_limit_refill_per_sec,
)

# Middleware execution order (last added = outermost):
# RequestContextMiddleware -> SecurityPerimeterMiddleware -> CORSMiddleware -> Routes
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Request-ID"],
    expose_headers=["X-Request-ID"],
)
app.add_middleware(
    SecurityPerimeterMiddleware,
    max_body_bytes=lambda: settings.max_request_body_bytes,
    ai_limiter=ai_rate_limiter,
    upload_limiter=upload_rate_limiter,
)
app.add_middleware(RequestContextMiddleware)


@app.exception_handler(SubrecipeCycleError)
async def subrecipe_cycle_exception_handler(
    _request: Request,
    exc: SubrecipeCycleError,
) -> JSONResponse:
    """Return HTTP 422 when saving recipe_subrecipes would introduce a DAG cycle."""
    return JSONResponse(
        status_code=422,
        content={"detail": str(exc), "cycle": exc.cycle_path},
    )


class RawMarkdownPayload(BaseModel):
    """Raw Markdown + YAML frontmatter payload for import/edit."""

    content: str


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness and database connectivity health check."""
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok", "database_backend": engine.dialect.name}


@app.get("/metrics")
def prometheus_metrics() -> PlainTextResponse:
    """Expose deterministic Prometheus 0.0.4 metrics with bounded route cardinality."""
    payload = metrics_registry.render_prometheus(
        provider=repository,
        ai_quota_used=ai_quota_tracker.snapshot(),
        ai_quota_limit=settings.ai_daily_limit,
    )
    return PlainTextResponse(
        content=payload,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@app.get("/api/recipes", response_model=list[Recipe])
def api_list_recipes(
    q: str | None = Query(
        default=None,
        description="Full-text search query (websearch_to_tsquery in Spanish on PostgreSQL)",
    ),
    category: str | None = Query(default=None, description="Optional category filter"),
    tag: str | None = Query(default=None, description="Optional tag filter (GIN indexed)"),
    technique: str | None = Query(default=None, description="Optional technique filter"),
    utensil: str | None = Query(default=None, description="Optional utensil slug filter"),
    utensil_id: str | None = Query(default=None, description="Alias for utensil slug filter"),
    cookable: bool = Query(
        default=False,
        description="Filter to recipes whose mandatory utensils are all owned",
    ),
    is_subrecipe: bool | None = Query(
        default=None, description="Filter by sub-recipe flag (true/false)"
    ),
    tested: bool | None = Query(
        default=None, description="Filter by chef-tested flag (true/false)"
    ),
    ing_include: str | None = Query(
        default=None, description="Comma-separated required ingredient terms"
    ),
    ing_exclude: str | None = Query(
        default=None, description="Comma-separated excluded ingredient terms"
    ),
    exclude_allergen: str | None = Query(
        default=None,
        description="Comma-separated EU-14 allergen codes or Spanish names to exclude recursively across sub-recipe DAGs",
    ),
    sort_by: Annotated[
        RecipeSortBy | None,
        Query(
            description="Sort order: relevance, title_asc, title_desc, updated_desc, rating_desc, difficulty_asc, difficulty_desc, active_time_asc, total_time_asc",
        ),
    ] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[Recipe]:
    """Return paginated recipes with server-side FTS search, allergen DAG exclusion, filters, and sorting."""
    if exclude_allergen and exclude_allergen.strip():
        metrics_registry.record_allergen_filter_query()
    return repository.list_recipes(
        q=q,
        category=category,
        tag=tag,
        technique=technique,
        utensil_id=utensil_id or utensil,
        cookable=cookable,
        is_subrecipe=is_subrecipe,
        tested=tested,
        ing_include=ing_include,
        ing_exclude=ing_exclude,
        exclude_allergen=exclude_allergen,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/recipes/import/template",
    responses={
        200: {
            "description": "Annotated demo recipe card template in Markdown+YAML or JSON",
        }
    },
)
def api_get_recipe_import_template(
    format: Literal["markdown", "json"] = Query(default="markdown"),
    download: bool = Query(default=False, description="Force attachment download"),
) -> Response:
    """Return an annotated, schema-valid demo recipe card for the unified importer."""
    payload = build_demo_import_template(fmt=format)
    media_type = (
        "text/markdown; charset=utf-8"
        if format == "markdown"
        else "application/json; charset=utf-8"
    )
    headers: dict[str, str] = {}
    if download:
        ext = "md" if format == "markdown" else "json"
        headers["Content-Disposition"] = f'attachment; filename="tarjeta-demo-receta.{ext}"'
    return Response(content=payload, media_type=media_type, headers=headers)


@app.post("/api/recipes/import", response_model=RecipeImportResponse)
def api_import_recipes(payload: RecipeImportRequest) -> RecipeImportResponse:
    """Validate, preview (dry-run), or persist recipes from Markdown, YAML, JSON, or JSON-LD."""
    result = import_recipes_payload(payload, repository)
    if not payload.dry_run and result.imported_count > 0:
        metrics_registry.record_recipe_mutation("import")
    return result


@app.get("/api/recipes/{recipe_id}", response_model=Recipe)
def api_get_recipe(recipe_id: str) -> Recipe:
    """Return a single recipe by slug."""
    recipe = repository.get_recipe(recipe_id)
    if recipe is None:
        raise HTTPException(status_code=404, detail="Receta no encontrada")
    return recipe


@app.get("/api/recipes/{recipe_id}/markdown", response_class=PlainTextResponse)
def api_get_recipe_markdown(recipe_id: str) -> str:
    """Export a persisted recipe dynamically as Obsidian-compatible Markdown + YAML."""
    recipe = repository.get_recipe(recipe_id)
    if recipe is None:
        raise HTTPException(status_code=404, detail="Receta no encontrada")
    return render_recipe_markdown(recipe)


@app.get(
    "/api/recipes/{recipe_id}/jsonld",
    responses={
        200: {
            "description": "Schema.org Recipe JSON-LD export",
            "content": {"application/ld+json": {"schema": {"type": "object"}}},
        },
        404: {"description": "Receta no encontrada"},
    },
)
def api_get_recipe_jsonld(
    recipe_id: str,
    download: bool = Query(default=False, description="Force attachment download as .jsonld"),
) -> Response:
    """Export a persisted recipe deterministically as Schema.org Recipe JSON-LD."""
    recipe = repository.get_recipe(recipe_id)
    if recipe is None:
        raise HTTPException(status_code=404, detail="Receta no encontrada")
    payload = render_recipe_jsonld(recipe)
    headers: dict[str, str] = {}
    if download:
        safe_stem, _ = safe_media_filename(f"{recipe.id or recipe_id}.jsonld")
        headers["Content-Disposition"] = f'attachment; filename="{safe_stem}.jsonld"'
    return Response(
        content=payload,
        media_type="application/ld+json; charset=utf-8",
        headers=headers,
    )


@app.put("/api/recipes/{recipe_id}/markdown", response_model=Recipe)
def api_put_recipe_markdown(recipe_id: str, payload: RawMarkdownPayload) -> Recipe:
    """Import/update a recipe from raw Markdown + YAML frontmatter in memory into PostgreSQL."""
    parsed = parse_recipe_markdown_text(
        payload.content,
        fallback_slug=recipe_id,
        strict_yaml=True,
    )
    if parsed is None:
        raise HTTPException(status_code=400, detail="No se pudo parsear el archivo Markdown")
    if not parsed.id:
        parsed.id = recipe_id
    saved = repository.save_recipe(parsed, previous_slug=recipe_id)
    metrics_registry.record_recipe_mutation("import_md")
    return saved


@app.post("/api/recipes", response_model=Recipe)
def api_create_recipe(recipe: Recipe) -> Recipe:
    """Create a new technical recipe in PostgreSQL."""
    saved = repository.save_recipe(recipe)
    metrics_registry.record_recipe_mutation("create")
    return saved


@app.put("/api/recipes/{recipe_id}", response_model=Recipe)
def api_update_recipe(recipe_id: str, recipe: Recipe) -> Recipe:
    """Update an existing recipe by slug."""
    if not recipe.id:
        recipe.id = recipe_id
    saved = repository.save_recipe(recipe, previous_slug=recipe_id)
    metrics_registry.record_recipe_mutation("update")
    return saved


@app.patch("/api/recipes/{recipe_id}/tested", response_model=Recipe)
def api_set_recipe_tested(recipe_id: str, payload: RecipeTestedUpdate) -> Recipe:
    """Toggle whether a recipe has been cooked and verified by the chef."""
    updated = repository.set_recipe_tested(recipe_id, payload.tested)
    if updated is None:
        raise HTTPException(status_code=404, detail="Receta no encontrada")
    metrics_registry.record_recipe_mutation("tested")
    return updated


@app.get("/api/techniques", response_model=list[str])
def api_list_techniques() -> list[str]:
    """Return canonical culinary techniques catalog."""
    return list(CANONICAL_TECHNIQUES)


def _build_ai_quota_status() -> AIQuotaStatusResponse:
    """Return current UTC daily FinOps AI quota consumption without side effects."""
    limit = max(0, int(settings.ai_daily_limit))
    used = max(0, int(ai_quota_tracker.snapshot()))
    remaining = max(0, limit - used)
    configured = bool(resolve_ai_api_key(settings.ai_api_key))
    return AIQuotaStatusResponse(
        used=used,
        limit=limit,
        remaining=remaining,
        configured=configured,
    )


@app.get("/api/ai/quota", response_model=AIQuotaStatusResponse)
def api_get_ai_quota() -> AIQuotaStatusResponse:
    """Return remaining daily UTC FinOps quota for AI culinary text assistance."""
    return _build_ai_quota_status()


@app.post("/api/ai/improve-text", response_model=ImproveTextResponse)
def api_improve_text(payload: ImproveTextRequest) -> ImproveTextResponse:
    """Improve a culinary subtitle, plating note, or chef note using Google Gemini."""
    try:
        improved, model_used = improve_culinary_text(
            field=payload.field,
            text=payload.text,
            api_key=settings.ai_api_key,
            model=settings.ai_model,
            api_base_url=settings.ai_api_base_url,
            allowed_hosts=settings.ai_allowed_hosts_set,
            daily_limit=settings.ai_daily_limit,
            timeout_seconds=settings.ai_timeout_seconds,
            max_retries=settings.ai_max_retries,
            title=payload.title,
            category=payload.category,
            techniques=payload.techniques,
            ingredients=payload.ingredients,
        )
    except AIQuotaExceededError as exc:
        metrics_registry.record_ai_request("quota_exceeded")
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except AIConfigurationError as exc:
        metrics_registry.record_ai_request("config_error")
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AIProviderError as exc:
        metrics_registry.record_ai_request("provider_error")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    metrics_registry.record_ai_request("success")
    quota = _build_ai_quota_status()
    return ImproveTextResponse(
        improved_text=improved,
        model=model_used,
        quota_used=quota.used,
        quota_limit=quota.limit,
        quota_remaining=quota.remaining,
    )


@app.delete("/api/recipes/{recipe_id}")
def api_delete_recipe(recipe_id: str) -> dict[str, Any]:
    """Delete a recipe by slug."""
    deleted = repository.delete_recipe(recipe_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Receta no encontrada")
    metrics_registry.record_recipe_mutation("delete")
    return {"ok": True, "deleted_id": recipe_id}


@app.get("/api/recipes/{recipe_id}/wine-suggestion", response_model=RecipeWineSuggestion)
def api_get_recipe_wine_suggestion(
    recipe_id: str,
    prefer_tags: bool = Query(
        default=False,
        description="If true, prioritize tag/ingredient affinity over linked dish when recalculating",
    ),
) -> RecipeWineSuggestion:
    """Suggest a mid-price wine of the dominant/most matching type from Vinum Pulse."""
    try:
        suggestion = repository.suggest_wine_for_recipe(
            slug=recipe_id,
            vinum_base_url=settings.vinum_pulse_base_url,
            prefer_tags=prefer_tags,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if suggestion is None:
        raise HTTPException(status_code=404, detail="Receta no encontrada")
    return suggestion


@app.post("/api/wine-suggestion/preview", response_model=RecipeWineSuggestion)
def api_preview_wine_suggestion(payload: WineSuggestionPreviewRequest) -> RecipeWineSuggestion:
    """Recalculate wine pairing live from an unsaved editor draft's tags and ingredients."""
    try:
        return repository.suggest_wine_for_draft(
            recipe_slug=payload.recipe_slug,
            title=payload.title,
            subtitle=payload.subtitle,
            category=payload.category,
            tags=payload.tags,
            ingredients=payload.ingredients,
            vinum_base_url=settings.vinum_pulse_base_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/pairing/links", response_model=list[PairingLinkListItem])
def api_list_pairing_links() -> list[PairingLinkListItem]:
    """List curated and manual bindings between Vinum Pulse dishes and Mise en Place recipes."""
    return repository.list_dish_recipe_links()


@app.post("/api/pairing/links", response_model=DishRecipeLinkResponse)
def api_link_dish_to_recipe(payload: DishRecipeLinkRequest) -> DishRecipeLinkResponse:
    """Link a Vinum Pulse dish slug with a Mise en Place recipe slug."""
    try:
        return repository.link_dish_to_recipe(payload)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/pairing/sync", response_model=PairingSyncResponse)
def api_sync_curated_pairing_links() -> PairingSyncResponse:
    """Idempotently create missing curated dish_recipe_links bindings with Vinum Pulse."""
    return repository.sync_curated_dish_links()


@app.get("/api/cellar/bottles", response_model=list[CellarBottleSummary])
def api_list_cellar_bottles() -> list[CellarBottleSummary]:
    """List bottles currently available in enology.cellar_items."""
    return repository.list_cellar_bottles(settings.vinum_pulse_base_url)


@app.get("/api/cellar/bottles/{wine_slug}/recipes", response_model=CellarBottleRecipesResponse)
def api_match_recipes_for_cellar_bottle(wine_slug: str) -> CellarBottleRecipesResponse:
    """Suggest recipes compatible with a bottle chosen from the user's cellar."""
    result = repository.match_recipes_for_cellar_bottle(
        wine_slug=wine_slug,
        vinum_base_url=settings.vinum_pulse_base_url,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Vino o botella no encontrada en bodega")
    return result


@app.post("/api/menu-plan", response_model=MenuPlanResponse)
def api_build_menu_plan(payload: MenuPlanRequest) -> MenuPlanResponse:
    """Generate a multi-course dinner service plan with DAG shopping list & decant timeline."""
    try:
        return repository.build_menu_plan(payload, settings.vinum_pulse_base_url)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/recipes/{recipe_id}/cost", response_model=RecipeCostSummary)
def api_get_recipe_cost(recipe_id: str) -> RecipeCostSummary:
    """Compute food costing and combined dish+wine cost per serving."""
    recipe = repository.get_recipe(recipe_id)
    if recipe is None:
        raise HTTPException(status_code=404, detail="Receta no encontrada")
    paired_price: float | None = None
    try:
        suggestion = repository.suggest_wine_for_recipe(recipe_id, settings.vinum_pulse_base_url)
        if suggestion is not None:
            paired_price = suggestion.recommended_wine.price_eur
    except ValueError:
        paired_price = None
    return build_recipe_cost_summary(recipe, paired_wine_price_eur=paired_price)


@app.post("/api/recipes/quick-capture", response_model=Recipe)
def api_quick_capture_recipe(payload: QuickCaptureRequest) -> Recipe:
    """Parse freeform text or minimal Markdown into a draft Recipe (and optionally save)."""
    draft = enrich_recipe_allergens(
        parse_quick_capture_text(payload.raw_text, default_category=payload.category)
    )
    if payload.save:
        saved = repository.save_recipe(draft)
        metrics_registry.record_recipe_mutation("create")
        return saved
    return draft


@app.get("/api/export/bundle")
def api_export_bundle() -> Response:
    """Export all recipes (.md), utensils.yaml, and iteration logs as a portable .zip bundle."""
    recipes = repository.list_recipes(limit=500)
    utensils = repository.list_utensils()
    payload = export_recipes_bundle(recipes, utensils)
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    metrics_registry.record_bundle_operation("export", "success")
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="mise-en-place-bundle-{stamp}.zip"'},
    )


@app.post("/api/import/bundle", response_model=BundleImportResponse)
async def api_import_bundle(file: UploadFile = File(...)) -> BundleImportResponse:  # noqa: B008
    """Restore recipes, utensils, and iterations from a zip-slip/zip-bomb hardened .zip bundle."""
    raw_bytes = await read_bounded_upload(file, max_bytes=settings.max_bundle_upload_bytes)
    try:
        result = import_recipes_bundle(
            raw_bytes,
            repository,
            max_compressed_bytes=settings.max_bundle_upload_bytes,
        )
    except BundleTooLargeError as exc:
        metrics_registry.record_bundle_operation("import", "rejected")
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except BundleSecurityError as exc:
        metrics_registry.record_bundle_operation("import", "rejected")
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    metrics_registry.record_bundle_operation("import", "success")
    metrics_registry.record_recipe_mutation("bundle_import")
    return result


@app.get("/api/utensils", response_model=list[UtensilCatalogItem])
def api_list_utensils() -> list[UtensilCatalogItem]:
    """List kitchen utensils catalog."""
    return repository.list_utensils()


@app.put("/api/utensils", response_model=list[UtensilCatalogItem])
def api_save_utensils(items: list[UtensilCatalogItem]) -> list[UtensilCatalogItem]:
    """Batch upsert kitchen utensils."""
    return repository.save_utensils(items)


@app.post("/api/utensils", response_model=UtensilCatalogItem)
def api_upsert_utensil(item: UtensilCatalogItem) -> UtensilCatalogItem:
    """Upsert a single utensil."""
    return repository.upsert_utensil(item)


@app.post("/api/upload")
async def api_upload_image(file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008
    """Validate magic bytes & size, strip EXIF, convert to WebP, and store in media directory."""
    ensure_directories()
    safe_stem, _ = safe_media_filename(file.filename or "foto.jpg")
    stored = await process_image_upload(
        file=file,
        media_dir=MEDIA_DIR,
        safe_stem=safe_stem,
        max_bytes=settings.max_upload_bytes,
    )
    return {
        "url": stored.url,
        "filename": stored.filename,
        "mime_type": stored.mime_type,
        "size_bytes": stored.size_bytes,
    }


def _get_larder_transport(request: Request) -> httpx.BaseTransport | None:
    """Resolve optional injected httpx transport for offline Larder-Ledger tests."""
    transport: httpx.BaseTransport | None = getattr(request.app.state, "larder_transport", None)
    return transport


def _build_replay_cook_response(record: OutboxEventRecord) -> RecipeCookResponse:
    """Reconstruct an idempotent RecipeCookResponse from a stored outbox event."""
    payload = record.payload or {}
    raw_items = payload.get("ingredients_consumed")
    raw_deductions = payload.get("deductions")
    items = (
        [CookedIngredientItem.model_validate(item) for item in raw_items]
        if isinstance(raw_items, list)
        else []
    )
    deductions = (
        [LarderDeductionResult.model_validate(row) for row in raw_deductions]
        if isinstance(raw_deductions, list)
        else []
    )
    return RecipeCookResponse(
        replayed=True,
        event_id=record.event_id,
        event_type=record.event_type,
        recipe_id=record.aggregate_id,
        recipe_title=str(payload.get("recipe_title") or record.aggregate_id),
        servings=float(payload.get("servings") or 1.0),
        scale_factor=float(payload.get("scale_factor") or 1.0),
        deduct_larder=bool(payload.get("deduct_larder", True)),
        larder_online=bool(payload.get("larder_online", False)),
        published=record.published_at is not None,
        ingredients_consumed=items,
        deductions=deductions,
        created_at=record.created_at.isoformat(),
    )


@app.get("/api/larder/fefo-suggestions", response_model=LarderFefoSuggestionsResponse)
def api_larder_fefo_suggestions(
    request: Request,
    min_coverage_pct: float = Query(
        default=80.0,
        ge=1.0,
        le=100.0,
        description="Minimum ingredient coverage percentage required from Larder-Ledger stock",
    ),
    expiry_hours: int = Query(
        default=48,
        ge=1,
        le=720,
        description="FEFO expiry horizon in hours for critical lots",
    ),
    require_expiring: bool = Query(
        default=True,
        description="Require at least one expiring FEFO lot inside expiry_hours",
    ),
    limit: int = Query(default=20, ge=1, le=100),
) -> LarderFefoSuggestionsResponse:
    """Rank recipes matching active Larder-Ledger stock and expiring FEFO lots."""
    recipes = repository.list_recipes(is_subrecipe=False, limit=500)
    return get_live_fefo_suggestions(
        recipes,
        larder_base_url=settings.larder_ledger_base_url,
        min_coverage_pct=min_coverage_pct,
        expiry_hours=expiry_hours,
        require_expiring=require_expiring,
        limit=limit,
        timeout_seconds=settings.larder_timeout_seconds,
        transport=_get_larder_transport(request),
    )


def _resolve_cook_idempotency(
    recipe_id: str,
    raw_key: str | None,
) -> tuple[str | None, RecipeCookResponse | None]:
    """Normalize idempotency key and return an existing replay response when found."""
    idem_key = raw_key.strip() if raw_key else ""
    if not idem_key:
        return None, None
    existing = repository.get_outbox_event_by_key(idem_key)
    if existing is None:
        return idem_key, None
    if existing.aggregate_id != recipe_id:
        raise HTTPException(
            status_code=409,
            detail="idempotency_key already bound to a different recipe",
        )
    return idem_key, _build_replay_cook_response(existing)


def _apply_cook_deductions(
    *,
    event_id: str,
    recipe: Recipe,
    effective_servings: float,
    exploded: list[CookedIngredientItem],
    deduct_larder: bool,
    transport: httpx.BaseTransport | None,
) -> tuple[bool, list[LarderDeductionResult], bool]:
    """Optionally deduct cooked ingredients from Larder-Ledger and update outbox event."""
    if not deduct_larder:
        return False, [], False
    larder_online, deductions, all_clean = deduct_cooked_ingredients_from_larder(
        event_id=event_id,
        recipe_title=recipe.title,
        servings=effective_servings,
        yield_unit=recipe.yield_unit,
        ingredients=exploded,
        larder_base_url=settings.larder_ledger_base_url,
        timeout_seconds=settings.larder_timeout_seconds,
        transport=transport,
    )
    repository.update_outbox_event_result(
        event_id,
        payload_updates={
            "larder_online": larder_online,
            "deductions": [row.model_dump() for row in deductions],
        },
        mark_published=all_clean,
    )
    return larder_online, deductions, all_clean


@app.post(
    "/api/recipes/{recipe_id}/cook",
    response_model=RecipeCookResponse,
    status_code=status.HTTP_201_CREATED,
)
def api_cook_recipe(
    recipe_id: str,
    payload: RecipeCookRequest,
    request: Request,
    response: Response,
) -> RecipeCookResponse:
    """Persist an idempotent culinary.recipe_cooked outbox event and deduct Larder stock."""
    recipe = repository.get_recipe(recipe_id)
    if recipe is None:
        raise HTTPException(status_code=404, detail="Receta no encontrada")

    idem_key, replay = _resolve_cook_idempotency(recipe.id, payload.idempotency_key)
    if replay is not None:
        response.status_code = status.HTTP_200_OK
        return replay

    base_servings = float(recipe.servings) if recipe.servings > 0 else 1.0
    effective_servings = float(payload.servings or base_servings)
    scale_factor = round(effective_servings / base_servings, 4)
    exploded = explode_recipe_scaled_ingredients(repository, recipe, scale_factor)
    event_id = f"cook-{uuid4().hex}"
    record = repository.create_outbox_event(
        event_id=event_id,
        event_type="culinary.recipe_cooked",
        aggregate_id=recipe.id,
        idempotency_key=idem_key,
        payload={
            "recipe_id": recipe.id,
            "recipe_title": recipe.title,
            "servings": effective_servings,
            "yield_unit": recipe.yield_unit,
            "scale_factor": scale_factor,
            "deduct_larder": payload.deduct_larder,
            "notes": payload.notes,
            "ingredients_consumed": [item.model_dump() for item in exploded],
            "larder_online": False,
            "deductions": [],
        },
    )
    larder_online, deductions, mark_published = _apply_cook_deductions(
        event_id=event_id,
        recipe=recipe,
        effective_servings=effective_servings,
        exploded=exploded,
        deduct_larder=payload.deduct_larder,
        transport=_get_larder_transport(request),
    )
    metrics_registry.record_recipe_mutation("cook")
    return RecipeCookResponse(
        replayed=False,
        event_id=event_id,
        event_type="culinary.recipe_cooked",
        recipe_id=recipe.id,
        recipe_title=recipe.title,
        servings=effective_servings,
        scale_factor=scale_factor,
        deduct_larder=payload.deduct_larder,
        larder_online=larder_online,
        published=mark_published,
        ingredients_consumed=exploded,
        deductions=deductions,
        created_at=record.created_at.isoformat(),
    )


@app.get("/api/info")
def api_info() -> dict[str, str]:
    """Return runtime storage and cross-app integration diagnostics."""
    return {
        "database_backend": engine.dialect.name,
        "vinum_pulse_base_url": settings.vinum_pulse_base_url,
        "larder_ledger_base_url": settings.larder_ledger_base_url,
        "recipes_dir": str(RECIPES_DIR),
        "utensils_file": str(BASE_DIR / "data" / "utensils.yaml"),
        "media_dir": str(MEDIA_DIR),
    }


ensure_directories()
app.mount("/media", StaticFiles(directory=str(MEDIA_DIR)), name="media")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    """Serve the SPA entry point."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/recipes/{recipe_id}")
def serve_recipe_deep_link(recipe_id: str) -> FileResponse:
    """Serve SPA entry point for direct deep links coming from Vinum Pulse dishes."""
    if repository.get_recipe(recipe_id) is None:
        raise HTTPException(status_code=404, detail="Receta no encontrada")
    return FileResponse(STATIC_DIR / "index.html")
