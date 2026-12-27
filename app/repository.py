"""PostgreSQL/SQLAlchemy repository facade and Vinum Pulse pairing bridge."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Engine, TextClause, func, inspect, select, text
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.allergens import enrich_recipe_allergens, parse_exclude_allergens
from app.database import Base
from app.db_models import (
    OutboxEventRecord,
    RecipeRecord,
    RecipeSubrecipeRecord,
    RecipeUtensilRecord,
    UtensilRecord,
)
from app.models import (
    CellarBottleRecipesResponse,
    CellarBottleSummary,
    DishRecipeLinkRequest,
    DishRecipeLinkResponse,
    MenuPlanRequest,
    MenuPlanResponse,
    PairingLinkListItem,
    PairingSyncResponse,
    Recipe,
    RecipeWineSuggestion,
    UtensilCatalogItem,
)
from app.pairing_cellar import list_cellar_bottles as fetch_cellar_bottles
from app.pairing_cellar import match_recipes_for_bottle as compute_bottle_recipe_matches
from app.planner import build_multi_course_plan
from app.repo.dag import SubrecipeCycleError, find_cycle_from_node
from app.repo.mappers import record_to_recipe, record_to_utensil, safe_media_filename
from app.repo.mutations import (
    auto_link_matching_dishes_in_session,
    save_recipe_in_session,
    seed_default_affinities,
    seed_utensils_and_recipes,
    upsert_utensil_in_session,
)
from app.repo.outbox import (
    find_outbox_event_by_key,
    insert_outbox_event,
    mark_outbox_event_result,
)
from app.repo.pairing import (
    DEFAULT_AFFINITY_RULES,
    WINE_TYPE_LABELS_ES,
    ResolutionSource,
    build_wine_suggestion,
    link_dish_to_recipe_in_session,
    list_dish_recipe_links_in_session,
    resolve_dominant_wine_type,
    resolve_tag_affinity,
)
from app.repo.search import (
    RecipeSortBy,
    apply_common_recipe_filters,
    query_recipes_postgres,
    query_recipes_sqlite,
)
from app.repo.vinum_sync import (
    backfill_unlinked_recipes_to_vinum_in_session,
    cleanup_projected_dish_on_delete_in_session,
    sync_recipe_to_vinum_dish_in_session,
)

__all__ = [
    "DEFAULT_AFFINITY_RULES",
    "WINE_TYPE_LABELS_ES",
    "RecipeRepository",
    "RecipeSortBy",
    "SubrecipeCycleError",
    "find_cycle_from_node",
    "safe_media_filename",
]


def _clean_opt(value: str | None) -> str | None:
    """Strip whitespace and normalize blank strings to None."""
    if not value:
        return None
    stripped = value.strip()
    return stripped or None


def _ensure_postgres_schema_columns(db_engine: Engine) -> None:
    """Apply idempotent PostgreSQL column/table upgrades for pre-0005 databases."""
    insp = inspect(db_engine)
    with db_engine.begin() as conn:
        if insp.has_table("recipes", schema="culinary"):
            conn.execute(
                text(
                    "ALTER TABLE culinary.recipes "
                    "ADD COLUMN IF NOT EXISTS tested boolean NOT NULL DEFAULT false"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE culinary.recipes "
                    "ADD COLUMN IF NOT EXISTS allergen_overrides jsonb NOT NULL DEFAULT '{}'::jsonb"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS culinary.ai_daily_quota ("
                    "usage_date date PRIMARY KEY, "
                    "request_count integer NOT NULL DEFAULT 0 CHECK (request_count >= 0), "
                    "updated_at timestamptz NOT NULL DEFAULT now())"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS culinary.outbox_events ("
                    "id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, "
                    "event_id text NOT NULL UNIQUE, "
                    "event_type text NOT NULL, "
                    "aggregate_id text NOT NULL, "
                    "idempotency_key text UNIQUE, "
                    "payload jsonb NOT NULL DEFAULT '{}'::jsonb, "
                    "created_at timestamptz NOT NULL DEFAULT now(), "
                    "published_at timestamptz)"
                )
            )
        if insp.has_table("recipe_ingredients", schema="culinary"):
            conn.execute(
                text(
                    "ALTER TABLE culinary.recipe_ingredients "
                    "ADD COLUMN IF NOT EXISTS unit_cost_eur numeric(10, 4)"
                )
            )


_SQLITE_COLUMN_UPGRADES: dict[tuple[str, str], TextClause] = {
    ("recipes", "tested"): text("ALTER TABLE recipes ADD COLUMN tested BOOLEAN NOT NULL DEFAULT 0"),
    ("recipes", "allergen_overrides"): text(
        "ALTER TABLE recipes ADD COLUMN allergen_overrides JSON NOT NULL DEFAULT '{}'"
    ),
    ("recipe_ingredients", "unit_cost_eur"): text(
        "ALTER TABLE recipe_ingredients ADD COLUMN unit_cost_eur NUMERIC(10, 4)"
    ),
}


def _ensure_sqlite_column(
    db_engine: Engine,
    table_name: str,
    column_name: str,
) -> None:
    """Add a missing column to a SQLite table if absent using static DDL."""
    stmt = _SQLITE_COLUMN_UPGRADES[(table_name, column_name)]
    insp = inspect(db_engine)
    if not insp.has_table(table_name):
        return
    cols = {col["name"] for col in insp.get_columns(table_name)}
    if column_name not in cols:
        with db_engine.begin() as conn:
            conn.execute(stmt)


def _ensure_schema_columns(db_engine: Engine) -> None:
    """Apply idempotent schema updates when upgrading pre-0005 databases."""
    if db_engine.dialect.name == "postgresql":
        _ensure_postgres_schema_columns(db_engine)
        return

    _ensure_sqlite_column(db_engine, "recipes", "tested")
    _ensure_sqlite_column(db_engine, "recipes", "allergen_overrides")
    _ensure_sqlite_column(db_engine, "recipe_ingredients", "unit_cost_eur")
    if not inspect(db_engine).has_table("ai_daily_quota"):
        with db_engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS ai_daily_quota ("
                    "usage_date DATE PRIMARY KEY, "
                    "request_count INTEGER NOT NULL DEFAULT 0, "
                    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)"
                )
            )
    if not inspect(db_engine).has_table("outbox_events"):
        with db_engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS outbox_events ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "event_id TEXT NOT NULL UNIQUE, "
                    "event_type TEXT NOT NULL, "
                    "aggregate_id TEXT NOT NULL, "
                    "idempotency_key TEXT UNIQUE, "
                    "payload JSON NOT NULL DEFAULT '{}', "
                    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                    "published_at DATETIME)"
                )
            )


class RecipeRepository:
    """Relational persistence and Vinum Pulse pairing service for Mise en Place MD."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def init_and_seed(
        self,
        db_engine: Engine,
        import_markdown_files: bool = True,
    ) -> None:
        """Create schema tables if absent (SQLite/fresh DB) and seed initial data."""
        if db_engine.dialect.name == "sqlite":
            Base.metadata.create_all(bind=db_engine)
        _ensure_schema_columns(db_engine)

        with self._session_factory() as session:
            seed_default_affinities(session, DEFAULT_AFFINITY_RULES)
            if not import_markdown_files:
                return
            seed_utensils_and_recipes(session, self._recipe_query)
            auto_link_matching_dishes_in_session(session)
            session.flush()
            backfill_unlinked_recipes_to_vinum_in_session(session)
            session.commit()

    def _recipe_query(self) -> Any:
        """Build eager-loaded recipe SELECT statement (avoids N+1 queries)."""
        return select(RecipeRecord).options(
            selectinload(RecipeRecord.ingredients),
            selectinload(RecipeRecord.utensil_links).selectinload(RecipeUtensilRecord.utensil),
            selectinload(RecipeRecord.subrecipe_links).selectinload(
                RecipeSubrecipeRecord.child_recipe
            ),
        )

    def _load_dag_lookup(self, session: Session, recipes: list[Recipe]) -> dict[str, Recipe]:
        """Load full recipe graph only when any recipe references sub-recipes."""
        if not any(r.subrecipes for r in recipes):
            return {r.id: r for r in recipes if r.id}
        all_rows = session.scalars(self._recipe_query()).all()
        return {row.slug: record_to_recipe(row) for row in all_rows}

    def _enrich_recipes(self, session: Session, recipes: list[Recipe]) -> list[Recipe]:
        """Populate recursive EU-14 allergens and substitution guide on recipes."""
        if not recipes:
            return []
        dag_map = self._load_dag_lookup(session, recipes)
        return [enrich_recipe_allergens(recipe, recipes_by_slug=dag_map) for recipe in recipes]

    def list_recipes(
        self,
        q: str | None = None,
        category: str | None = None,
        tag: str | None = None,
        technique: str | None = None,
        utensil_id: str | None = None,
        cookable: bool = False,
        is_subrecipe: bool | None = None,
        tested: bool | None = None,
        ing_include: str | None = None,
        ing_exclude: str | None = None,
        exclude_allergen: str | None = None,
        sort_by: RecipeSortBy | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Recipe]:
        """List recipes with server-side FTS/GIN search, allergen DAG filters, and sorting."""
        q_clean = _clean_opt(q)
        tag_clean = _clean_opt(tag)
        tech_clean = _clean_opt(technique)
        excluded_codes = parse_exclude_allergens(exclude_allergen)
        effective_sort: str = sort_by or ("relevance" if q_clean else "title_asc")

        with self._session_factory() as session:
            stmt = apply_common_recipe_filters(
                self._recipe_query(),
                category=category,
                utensil_id=utensil_id,
                cookable=cookable,
                is_subrecipe=is_subrecipe,
                tested=tested,
                ing_include=ing_include,
                ing_exclude=ing_exclude,
            )
            dialect_name = session.bind.dialect.name if session.bind is not None else "sqlite"
            runner = (
                query_recipes_postgres if dialect_name == "postgresql" else query_recipes_sqlite
            )
            raw_recipes = runner(
                session,
                stmt,
                q_clean=q_clean,
                tag_clean=tag_clean,
                tech_clean=tech_clean,
                sort_by=effective_sort,
                limit=limit,
                offset=offset,
                apply_pagination=not bool(excluded_codes),
            )
            enriched = self._enrich_recipes(session, raw_recipes)
            if not excluded_codes:
                return enriched
            filtered = [
                rec for rec in enriched if not ({a.code for a in rec.allergens} & excluded_codes)
            ]
            return filtered[offset : offset + limit]

    def get_recipe(self, slug: str) -> Recipe | None:
        """Fetch a single recipe by its URL-safe slug."""
        with self._session_factory() as session:
            stmt = self._recipe_query().where(RecipeRecord.slug == slug)
            row = session.scalars(stmt).first()
            if row is None:
                return None
            return self._enrich_recipes(session, [record_to_recipe(row)])[0]

    def save_recipe(
        self,
        recipe: Recipe,
        previous_slug: str | None = None,
    ) -> Recipe:
        """Create or update a recipe and all normalized child rows atomically."""
        with self._session_factory() as session:
            try:
                saved = save_recipe_in_session(
                    session,
                    recipe,
                    self._recipe_query,
                    previous_slug=previous_slug,
                )
                auto_link_matching_dishes_in_session(session)
                session.flush()
                sync_recipe_to_vinum_dish_in_session(
                    session,
                    saved,
                    previous_slug=previous_slug,
                )
                session.commit()
            except Exception:
                session.rollback()
                raise
            reloaded = session.scalars(
                self._recipe_query().where(RecipeRecord.id == saved.id)
            ).one()
            return self._enrich_recipes(session, [record_to_recipe(reloaded)])[0]

    def delete_recipe(self, slug: str) -> bool:
        """Delete a recipe by slug."""
        with self._session_factory() as session:
            record = session.scalars(select(RecipeRecord).where(RecipeRecord.slug == slug)).first()
            if record is None:
                return False
            cleanup_projected_dish_on_delete_in_session(session, record.id, record.slug)
            session.delete(record)
            session.commit()
            return True

    def set_recipe_tested(self, slug: str, tested: bool) -> Recipe | None:
        """Toggle whether a recipe has been cooked and verified by the chef."""
        with self._session_factory() as session:
            record = session.scalars(self._recipe_query().where(RecipeRecord.slug == slug)).first()
            if record is None:
                return None
            record.tested = tested
            session.commit()
            refreshed = session.scalars(
                self._recipe_query().where(RecipeRecord.id == record.id)
            ).one()
            return self._enrich_recipes(session, [record_to_recipe(refreshed)])[0]

    def list_utensils(self) -> list[UtensilCatalogItem]:
        """List all utensils ordered by category and name."""
        with self._session_factory() as session:
            rows = session.scalars(
                select(UtensilRecord).order_by(
                    UtensilRecord.category.asc(),
                    UtensilRecord.name.asc(),
                )
            ).all()
            return [record_to_utensil(row) for row in rows]

    def save_utensils(self, items: list[UtensilCatalogItem]) -> list[UtensilCatalogItem]:
        """Upsert a batch of utensils into culinary.utensils."""
        with self._session_factory() as session:
            for item in items:
                upsert_utensil_in_session(session, item)
            session.commit()
        return self.list_utensils()

    def upsert_utensil(self, item: UtensilCatalogItem) -> UtensilCatalogItem:
        """Upsert a single utensil and return its persisted contract."""
        with self._session_factory() as session:
            record = upsert_utensil_in_session(session, item)
            session.commit()
            return record_to_utensil(record)

    def link_dish_to_recipe(self, payload: DishRecipeLinkRequest) -> DishRecipeLinkResponse:
        """Bind a Vinum Pulse dish slug to a Mise en Place recipe slug."""
        with self._session_factory() as session:
            return link_dish_to_recipe_in_session(session, payload)

    def list_dish_recipe_links(self) -> list[PairingLinkListItem]:
        """List all persisted dish-to-recipe bridge links."""
        with self._session_factory() as session:
            return list_dish_recipe_links_in_session(session)

    def sync_curated_dish_links(self) -> PairingSyncResponse:
        """Idempotently sync curated dish links and auto-project unlinked recipes to Vinum Pulse."""
        with self._session_factory() as session:
            created = auto_link_matching_dishes_in_session(session)
            session.flush()
            created += backfill_unlinked_recipes_to_vinum_in_session(session)
            session.commit()
            total = len(list_dish_recipe_links_in_session(session))
            return PairingSyncResponse(created=created, total_links=total)

    def get_metrics_counts(self) -> tuple[int, int, int]:
        """Return (main_recipes_count, subrecipes_count, tested_recipes_count)."""
        with self._session_factory() as session:
            main_count = int(
                session.scalar(
                    select(func.count(RecipeRecord.id)).where(RecipeRecord.is_subrecipe.is_(False))
                )
                or 0
            )
            sub_count = int(
                session.scalar(
                    select(func.count(RecipeRecord.id)).where(RecipeRecord.is_subrecipe.is_(True))
                )
                or 0
            )
            tested_count = int(
                session.scalar(
                    select(func.count(RecipeRecord.id)).where(RecipeRecord.tested.is_(True))
                )
                or 0
            )
            return main_count, sub_count, tested_count

    def suggest_wine_for_recipe(
        self,
        slug: str,
        vinum_base_url: str,
        *,
        prefer_tags: bool = False,
    ) -> RecipeWineSuggestion | None:
        """Suggest a mid-price wine of the dominant/most habitual type for a recipe."""
        with self._session_factory() as session:
            recipe = session.scalars(self._recipe_query().where(RecipeRecord.slug == slug)).first()
            if recipe is None:
                return None

            dominant_type, source, target_sensory, matched_keywords = resolve_dominant_wine_type(
                session, recipe, prefer_tags=prefer_tags
            )
            return build_wine_suggestion(
                session,
                recipe_slug=recipe.slug,
                recipe_title=recipe.title,
                dominant_type=dominant_type,
                source=source,
                target_sensory=target_sensory,
                matched_keywords=matched_keywords,
                vinum_base_url=vinum_base_url,
            )

    def suggest_wine_for_draft(
        self,
        *,
        recipe_slug: str,
        title: str,
        subtitle: str,
        category: str,
        tags: list[str],
        ingredients: list[str],
        vinum_base_url: str,
    ) -> RecipeWineSuggestion:
        """Preview wine pairing live for an unsaved recipe draft based on its tags and ingredients."""
        with self._session_factory() as session:
            tag_hit = resolve_tag_affinity(
                session,
                title=title,
                subtitle=subtitle,
                category=category,
                tags=tags,
                ingredients=ingredients,
            )
            dominant_type = tag_hit[0] if tag_hit is not None else "Red"
            matched_keywords = tag_hit[1] if tag_hit is not None else []
            source: ResolutionSource = "tag_affinity" if tag_hit is not None else "fallback"

            return build_wine_suggestion(
                session,
                recipe_slug=recipe_slug or "borrador",
                recipe_title=title or "Borrador",
                dominant_type=dominant_type,
                source=source,
                target_sensory=None,
                matched_keywords=matched_keywords,
                vinum_base_url=vinum_base_url,
            )

    def list_cellar_bottles(self, vinum_base_url: str) -> list[CellarBottleSummary]:
        """List available cellar bottles from enology.cellar_items."""
        with self._session_factory() as session:
            return fetch_cellar_bottles(session, vinum_base_url)

    def match_recipes_for_cellar_bottle(
        self,
        wine_slug: str,
        vinum_base_url: str,
    ) -> CellarBottleRecipesResponse | None:
        """Rank compatible recipes for a bottle stored in enology.cellar_items."""
        with self._session_factory() as session:
            return compute_bottle_recipe_matches(session, wine_slug, vinum_base_url)

    def build_menu_plan(
        self,
        payload: MenuPlanRequest,
        vinum_base_url: str,
    ) -> MenuPlanResponse:
        """Build a multi-course dinner service plan with DAG explosion & decanting timeline."""
        with self._session_factory() as session:
            return build_multi_course_plan(session, self, payload, vinum_base_url)

    def get_outbox_event_by_key(self, idempotency_key: str) -> OutboxEventRecord | None:
        """Fetch an outbox event row by idempotency key."""
        with self._session_factory() as session:
            return find_outbox_event_by_key(session, idempotency_key)

    def create_outbox_event(
        self,
        *,
        event_id: str,
        event_type: str,
        aggregate_id: str,
        idempotency_key: str | None,
        payload: dict[str, Any],
    ) -> OutboxEventRecord:
        """Persist a new culinary outbox event atomically."""
        with self._session_factory() as session:
            record = insert_outbox_event(
                session,
                event_id=event_id,
                event_type=event_type,
                aggregate_id=aggregate_id,
                idempotency_key=idempotency_key,
                payload=payload,
            )
            session.commit()
            return record

    def update_outbox_event_result(
        self,
        event_id: str,
        *,
        payload_updates: dict[str, Any],
        mark_published: bool,
    ) -> OutboxEventRecord | None:
        """Update outbox event payload with downstream delivery outcomes."""
        with self._session_factory() as session:
            record = mark_outbox_event_result(
                session,
                event_id,
                payload_updates=payload_updates,
                mark_published=mark_published,
            )
            session.commit()
            return record
