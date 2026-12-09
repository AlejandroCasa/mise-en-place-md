"""Server-side PostgreSQL FTS search, SQLite unit-test fallback, filtering, and sorting."""

from __future__ import annotations

import shlex
from collections.abc import Callable
from typing import Any, Literal

from sqlalchemy import Text, func, select, type_coerce
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR
from sqlalchemy.orm import Session

from app.db_models import (
    RecipeIngredientRecord,
    RecipeRecord,
    RecipeUtensilRecord,
    UtensilRecord,
)
from app.models import Recipe
from app.repo.mappers import record_to_recipe

RecipeSortBy = Literal[
    "relevance",
    "title_asc",
    "title_desc",
    "updated_desc",
    "rating_desc",
    "difficulty_asc",
    "difficulty_desc",
    "active_time_asc",
    "total_time_asc",
]


def parse_csv_terms(raw: str | None) -> list[str]:
    """Split a comma-separated filter string into lowercase non-empty terms."""
    if not raw:
        return []
    return [part.strip().lower() for part in raw.split(",") if part.strip()]


def has_websearch_operators(query: str) -> bool:
    """Detect whether a search string uses PostgreSQL websearch boolean operators."""
    padded = f" {query.lower()} "
    return '"' in query or query.startswith("-") or " -" in query or " or " in padded


def tokenize_search_query(query: str) -> tuple[list[str], list[str]]:
    """Split a search query into positive and excluded lowercase terms."""
    try:
        tokens = shlex.split(query)
    except ValueError:
        tokens = query.split()

    positive: list[str] = []
    excluded: list[str] = []
    for token in tokens:
        cleaned = token.strip()
        if not cleaned or cleaned.lower() == "or":
            continue
        if cleaned.startswith("-") and len(cleaned) > 1:
            excluded.append(cleaned[1:].lower())
        else:
            positive.append(cleaned.lower())
    return positive, excluded


def _score_term_against_record(
    term: str,
    record: RecipeRecord,
    tags_l: list[str],
    allow_tags: bool,
) -> float:
    """Return weighted term match score against title, subtitle, chef_notes, and tags."""
    score = 0.0
    if term in record.title.lower():
        score += 3.0
    if term in record.subtitle.lower():
        score += 2.0
    if term in record.chef_notes.lower():
        score += 1.0
    if allow_tags and any(term in tag for tag in tags_l):
        score += 0.5
    return score


def _aggregate_positive_scores(
    positive: list[str],
    record: RecipeRecord,
    query: str,
    excluded: list[str],
) -> float | None:
    """Aggregate positive query term scores under AND or OR boolean rules."""
    tags_l = [t.lower() for t in (record.tags or ())]
    allow_tags = not has_websearch_operators(query)
    scores = [_score_term_against_record(t, record, tags_l, allow_tags) for t in positive]
    matched_count = sum(1 for s in scores if s > 0.0)
    use_or = " or " in f" {query.lower()} " and not excluded and '"' not in query
    required = 1 if use_or else len(positive)
    return sum(scores) if matched_count >= required else None


def sqlite_fts_score(record: RecipeRecord, query: str) -> float | None:
    """Compute a PostgreSQL-compatible relevance score fallback for SQLite unit tests."""
    positive, excluded = tokenize_search_query(query)
    fts_blob = f"{record.title} {record.subtitle} {record.chef_notes}".lower()
    if any(term in fts_blob for term in excluded):
        return None
    if not positive:
        return 0.0
    return _aggregate_positive_scores(positive, record, query, excluded)


def sort_sqlite_rows(
    scored_rows: list[tuple[RecipeRecord, float]],
    sort_by: str,
) -> list[RecipeRecord]:
    """Sort eager-loaded recipe rows deterministically in SQLite fallback mode."""
    ordered = sorted(scored_rows, key=lambda item: item[0].title.lower())
    if sort_by == "title_asc":
        return [row for row, _ in ordered]
    if sort_by == "title_desc":
        ordered.sort(key=lambda item: item[0].title.lower(), reverse=True)
        return [row for row, _ in ordered]

    key_map: dict[str, tuple[Callable[[tuple[RecipeRecord, float]], Any], bool]] = {
        "relevance": (lambda item: item[1], True),
        "updated_desc": (lambda item: item[0].updated_at, True),
        "rating_desc": (lambda item: float(item[0].rating), True),
        "difficulty_asc": (lambda item: item[0].difficulty, False),
        "difficulty_desc": (lambda item: item[0].difficulty, True),
        "active_time_asc": (lambda item: item[0].prep_minutes + item[0].cook_minutes, False),
        "total_time_asc": (
            lambda item: item[0].prep_minutes + item[0].cook_minutes + item[0].rest_minutes,
            False,
        ),
    }
    key_fn, reverse = key_map.get(sort_by, (lambda item: item[0].title.lower(), False))
    ordered.sort(key=key_fn, reverse=reverse)
    return [row for row, _ in ordered]


def postgres_order_by(sort_by: str, rank_expr: Any) -> tuple[Any, ...]:
    """Map sort_by selector to PostgreSQL ORDER BY SQLAlchemy expressions."""
    if sort_by == "relevance" and rank_expr is not None:
        return (rank_expr.desc(), RecipeRecord.title.asc())

    order_map: dict[str, tuple[Any, ...]] = {
        "relevance": (RecipeRecord.updated_at.desc(), RecipeRecord.title.asc()),
        "title_asc": (RecipeRecord.title.asc(),),
        "title_desc": (RecipeRecord.title.desc(),),
        "updated_desc": (RecipeRecord.updated_at.desc(), RecipeRecord.title.asc()),
        "rating_desc": (RecipeRecord.rating.desc(), RecipeRecord.title.asc()),
        "difficulty_asc": (RecipeRecord.difficulty.asc(), RecipeRecord.title.asc()),
        "difficulty_desc": (RecipeRecord.difficulty.desc(), RecipeRecord.title.asc()),
        "active_time_asc": (
            (RecipeRecord.prep_minutes + RecipeRecord.cook_minutes).asc(),
            RecipeRecord.title.asc(),
        ),
        "total_time_asc": (
            (
                RecipeRecord.prep_minutes + RecipeRecord.cook_minutes + RecipeRecord.rest_minutes
            ).asc(),
            RecipeRecord.title.asc(),
        ),
    }
    return order_map.get(sort_by, (RecipeRecord.title.asc(),))


def _apply_utensil_filters(stmt: Any, utensil_id: str | None, cookable: bool) -> Any:
    """Apply utensil ownership and specific utensil filters to a recipe SELECT statement."""
    u_slug = (utensil_id or "").strip()
    if u_slug:
        stmt = stmt.where(
            RecipeRecord.utensil_links.any(
                RecipeUtensilRecord.utensil.has(UtensilRecord.slug == u_slug)
            )
        )
    if cookable:
        missing_mandatory = (
            select(RecipeUtensilRecord.recipe_id)
            .join(UtensilRecord, UtensilRecord.id == RecipeUtensilRecord.utensil_id)
            .where(
                RecipeUtensilRecord.recipe_id == RecipeRecord.id,
                RecipeUtensilRecord.mandatory.is_(True),
                UtensilRecord.owned.is_(False),
            )
            .exists()
        )
        stmt = stmt.where(~missing_mandatory)
    return stmt


def _apply_ingredient_filters(
    stmt: Any,
    ing_include: str | None,
    ing_exclude: str | None,
) -> Any:
    """Apply positive and negative ingredient substring filters."""
    for term in parse_csv_terms(ing_include):
        stmt = stmt.where(
            RecipeRecord.ingredients.any(
                RecipeIngredientRecord.name.ilike(f"%{term}%")
                | RecipeIngredientRecord.notes.ilike(f"%{term}%")
            )
        )
    for term in parse_csv_terms(ing_exclude):
        stmt = stmt.where(
            ~RecipeRecord.ingredients.any(
                RecipeIngredientRecord.name.ilike(f"%{term}%")
                | RecipeIngredientRecord.notes.ilike(f"%{term}%")
            )
        )
    return stmt


def apply_common_recipe_filters(
    stmt: Any,
    *,
    category: str | None = None,
    utensil_id: str | None = None,
    cookable: bool = False,
    is_subrecipe: bool | None = None,
    tested: bool | None = None,
    ing_include: str | None = None,
    ing_exclude: str | None = None,
) -> Any:
    """Apply SQL-portable filters shared by PostgreSQL and SQLite."""
    cat_clean = (category or "").strip()
    if cat_clean:
        stmt = stmt.where(RecipeRecord.category.ilike(f"%{cat_clean}%"))
    if is_subrecipe is not None:
        stmt = stmt.where(RecipeRecord.is_subrecipe.is_(is_subrecipe))
    if tested is not None:
        stmt = stmt.where(RecipeRecord.tested.is_(tested))
    stmt = _apply_utensil_filters(stmt, utensil_id=utensil_id, cookable=cookable)
    return _apply_ingredient_filters(stmt, ing_include=ing_include, ing_exclude=ing_exclude)


def _apply_postgres_fts_clause(stmt: Any, q_clean: str) -> tuple[Any, Any]:
    """Attach PostgreSQL websearch_to_tsquery and GIN tag overlap predicates."""
    ts_vec = type_coerce(RecipeRecord.search_tsv, TSVECTOR)
    ts_query = func.websearch_to_tsquery("spanish", q_clean)
    fts_match = ts_vec.bool_op("@@")(ts_query)
    rank_expr = func.ts_rank(ts_vec, ts_query)
    if has_websearch_operators(q_clean):
        return stmt.where(fts_match), rank_expr

    q_tokens = list(dict.fromkeys(tok.lower() for tok in q_clean.split() if tok.strip()))
    predicate = (
        fts_match | type_coerce(RecipeRecord.tags, ARRAY(Text)).overlap(q_tokens)
        if q_tokens
        else fts_match
    )
    return stmt.where(predicate), rank_expr


def query_recipes_postgres(
    session: Session,
    stmt: Any,
    *,
    q_clean: str | None,
    tag_clean: str | None,
    tech_clean: str | None,
    sort_by: str,
    limit: int,
    offset: int,
    apply_pagination: bool = True,
) -> list[Recipe]:
    """Execute PostgreSQL FTS + GIN array filtering and sorting."""
    if tag_clean:
        stmt = stmt.where(type_coerce(RecipeRecord.tags, ARRAY(Text)).contains([tag_clean]))
    if tech_clean:
        stmt = stmt.where(type_coerce(RecipeRecord.techniques, ARRAY(Text)).contains([tech_clean]))

    rank_expr: Any = None
    if q_clean:
        stmt, rank_expr = _apply_postgres_fts_clause(stmt, q_clean)

    stmt = stmt.order_by(*postgres_order_by(sort_by, rank_expr))
    if apply_pagination:
        stmt = stmt.offset(offset).limit(limit)
    return [record_to_recipe(row) for row in session.scalars(stmt).all()]


def _row_matches_array_filters(
    row: RecipeRecord,
    tag_clean: str | None,
    tech_clean: str | None,
) -> bool:
    """Check case-insensitive tag and technique membership for SQLite fallback."""
    if tag_clean and not _contains_ci(row.tags, tag_clean):
        return False
    return not (tech_clean and not _contains_ci(row.techniques, tech_clean))


def _contains_ci(values: list[str] | None, target: str) -> bool:
    """Case-insensitive membership test for optional JSON string arrays."""
    needle = target.lower()
    return any(item.lower() == needle for item in (values or ()))


def _score_sqlite_candidate(row: RecipeRecord, q_clean: str | None) -> float | None:
    """Return relevance score for one SQLite candidate row, or None if filtered out."""
    if not q_clean:
        return 0.0
    return sqlite_fts_score(row, q_clean)


def query_recipes_sqlite(
    session: Session,
    stmt: Any,
    *,
    q_clean: str | None,
    tag_clean: str | None,
    tech_clean: str | None,
    sort_by: str,
    limit: int,
    offset: int,
    apply_pagination: bool = True,
) -> list[Recipe]:
    """Execute SQLite in-memory fallback filtering, scoring, and sorting."""
    scored: list[tuple[RecipeRecord, float]] = []
    for row in session.scalars(stmt).all():
        if not _row_matches_array_filters(row, tag_clean, tech_clean):
            continue
        score = _score_sqlite_candidate(row, q_clean)
        if score is not None:
            scored.append((row, score))

    ordered_rows = sort_sqlite_rows(scored, sort_by)
    sliced = ordered_rows[offset : offset + limit] if apply_pagination else ordered_rows
    return [record_to_recipe(row) for row in sliced]
