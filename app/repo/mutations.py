"""Write mutations, seeding, and dish-link helpers for RecipeRepository."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.db_models import (
    DishRecipeLinkRecord,
    DishRecord,
    RecipeIngredientRecord,
    RecipeRecord,
    RecipeSubrecipeRecord,
    RecipeUtensilRecord,
    TagWineAffinityRecord,
    UtensilRecord,
)
from app.models import Ingredient, Recipe, RecipeStep, RecipeUtensil, UtensilCatalogItem
from app.repo.dag import resolve_subrecipe_links, validate_subrecipe_dag
from app.repo.mappers import to_decimal
from app.repo.pairing import CURATED_DISH_RECIPE_BINDINGS
from app.storage import list_recipes as list_markdown_recipes
from app.storage import load_utensils as load_yaml_utensils
from app.storage import slugify


def resolve_unique_slug(
    session: Session,
    desired_slug: str,
    exclude_id: int | None = None,
) -> str:
    """Generate a unique slug inside culinary.recipes."""
    base_slug = slugify(desired_slug)
    candidate = base_slug
    counter = 2
    while True:
        existing = session.scalars(
            select(RecipeRecord).where(RecipeRecord.slug == candidate)
        ).first()
        if existing is None or existing.id == exclude_id:
            return candidate
        candidate = f"{base_slug}-{counter}"
        counter += 1


def _normalize_steps(steps: list[RecipeStep]) -> list[dict[str, Any]]:
    """Serialize steps with contiguous 1-based ordering."""
    ordered_steps: list[dict[str, Any]] = []
    for idx, step in enumerate(steps, start=1):
        step_data = step.model_dump()
        step_data["order"] = idx
        ordered_steps.append(step_data)
    return ordered_steps


def _assign_recipe_scalars(record: RecipeRecord, target_slug: str, recipe: Recipe) -> None:
    """Assign scalar and JSON fields onto a RecipeRecord."""
    record.slug = target_slug
    record.title = recipe.title
    record.subtitle = recipe.subtitle
    record.category = recipe.category
    record.is_subrecipe = recipe.is_subrecipe
    record.tested = recipe.tested
    record.difficulty = recipe.difficulty
    record.rating = Decimal(str(recipe.rating))
    record.servings = Decimal(str(recipe.servings))
    record.yield_unit = recipe.yield_unit
    record.scaling_mode = recipe.scaling_mode
    record.prep_minutes = recipe.timings.prep_minutes
    record.cook_minutes = recipe.timings.cook_minutes
    record.rest_minutes = recipe.timings.rest_minutes
    record.rest_notes = recipe.timings.rest_notes
    record.tags = list(recipe.tags)
    record.techniques = list(recipe.techniques)
    record.steps = _normalize_steps(recipe.steps)
    record.temperatures = [tp.model_dump() for tp in recipe.temperatures]
    record.iterations = [it.model_dump() for it in recipe.iterations]
    record.plating_notes = recipe.plating_notes
    record.chef_notes = recipe.chef_notes
    record.cover_photo_url = recipe.cover_photo
    record.gallery = [ph.model_dump() for ph in recipe.gallery]
    record.allergen_overrides = recipe.allergen_overrides.model_dump()


def _replace_recipe_ingredients(record: RecipeRecord, ingredients: list[Ingredient]) -> None:
    """Replace child ingredient rows on a flushed RecipeRecord."""
    record.ingredients.clear()
    for pos, ing in enumerate(ingredients):
        record.ingredients.append(
            RecipeIngredientRecord(
                position=pos,
                name=ing.name,
                amount=to_decimal(ing.amount),
                unit=ing.unit,
                ingredient_group=ing.group or "Principal",
                is_base_weight=ing.is_base_weight,
                unit_cost_eur=to_decimal(ing.unit_cost_eur),
                notes=ing.notes,
            )
        )


def _get_or_create_utensil(session: Session, slug: str, name: str) -> UtensilRecord:
    """Fetch an existing utensil catalog row or insert a placeholder record."""
    utensil = session.scalars(select(UtensilRecord).where(UtensilRecord.slug == slug)).first()
    if utensil is not None:
        return utensil
    utensil = UtensilRecord(slug=slug, name=name or slug)
    session.add(utensil)
    session.flush()
    return utensil


def _replace_recipe_utensils(
    session: Session,
    record: RecipeRecord,
    utensils: list[RecipeUtensil],
) -> None:
    """Replace child utensil links, creating missing catalog records on demand."""
    record.utensil_links.clear()
    seen_utensil_ids: set[int] = set()
    for ru in utensils:
        utensil_slug = slugify(ru.utensil_id or ru.name)
        utensil = _get_or_create_utensil(session, utensil_slug, ru.name)
        if utensil.id in seen_utensil_ids:
            continue
        seen_utensil_ids.add(utensil.id)
        record.utensil_links.append(
            RecipeUtensilRecord(
                utensil_id=utensil.id,
                name=ru.name or utensil.name,
                mandatory=ru.mandatory,
                notes=ru.notes,
            )
        )


def save_recipe_in_session(
    session: Session,
    recipe: Recipe,
    recipe_query_fn: Callable[[], Any],
    previous_slug: str | None = None,
) -> RecipeRecord:
    """Upsert a recipe record and all child relations inside an active transaction."""
    lookup_slug = previous_slug or recipe.id
    record: RecipeRecord | None = None
    if lookup_slug:
        record = session.scalars(recipe_query_fn().where(RecipeRecord.slug == lookup_slug)).first()

    target_slug = resolve_unique_slug(
        session,
        recipe.id or recipe.title,
        exclude_id=record.id if record is not None else None,
    )

    if record is None:
        record = RecipeRecord(slug=target_slug, title=recipe.title)
        session.add(record)

    _assign_recipe_scalars(record, target_slug, recipe)
    session.flush()

    _replace_recipe_ingredients(record, recipe.ingredients)
    _replace_recipe_utensils(session, record, recipe.utensils)

    resolved_subrecipes = resolve_subrecipe_links(
        session, target_slug, record.id, recipe.subrecipes
    )
    validate_subrecipe_dag(
        session=session,
        parent_id=record.id,
        parent_slug=target_slug,
        child_ids=[child.id for _, child in resolved_subrecipes],
    )

    record.subrecipe_links.clear()
    for sr, child in resolved_subrecipes:
        record.subrecipe_links.append(
            RecipeSubrecipeRecord(
                child_recipe_id=child.id,
                name=sr.name or child.title,
                amount=to_decimal(sr.amount),
                unit=sr.unit,
                notes=sr.notes,
            )
        )

    session.flush()
    return record


def upsert_utensil_in_session(session: Session, item: UtensilCatalogItem) -> UtensilRecord:
    """Insert or update a utensil row in the active session."""
    target_slug = slugify(item.id or item.name)
    record = session.scalars(select(UtensilRecord).where(UtensilRecord.slug == target_slug)).first()
    if record is None:
        record = UtensilRecord(slug=target_slug, name=item.name)
        session.add(record)
    record.name = item.name
    record.category = item.category
    record.owned = item.owned
    record.specs = item.specs
    session.flush()
    return record


def seed_default_affinities(
    session: Session,
    rules: tuple[tuple[str, str, str], ...],
) -> None:
    """Populate pairing.tag_wine_affinity if currently empty."""
    if session.scalars(select(TagWineAffinityRecord)).first() is not None:
        return
    session.add_all(
        [
            TagWineAffinityRecord(keyword=kw, wine_type=wtype, weight=Decimal(weight))
            for kw, wtype, weight in rules
        ]
    )
    session.commit()


def seed_utensils_and_recipes(
    session: Session,
    recipe_query_fn: Callable[[], Any],
) -> None:
    """Seed utensils from YAML and markdown recipes if missing from the database."""
    if session.scalars(select(UtensilRecord)).first() is None:
        for item in load_yaml_utensils():
            upsert_utensil_in_session(session, item)
        session.commit()

    existing_slugs = set(session.scalars(select(RecipeRecord.slug)).all())
    md_recipes = [r for r in list_markdown_recipes() if r.id and r.id not in existing_slugs]
    if md_recipes:
        ordered = sorted(md_recipes, key=lambda r: (not r.is_subrecipe, r.id))
        for recipe in ordered:
            save_recipe_in_session(session, recipe, recipe_query_fn)
        session.commit()


def _load_existing_dish_links(session: Session) -> tuple[set[int], set[tuple[int, int]]]:
    """Load already-primary dish IDs and (dish_id, recipe_id) pairs."""
    primary_dish_ids = set(
        session.scalars(
            select(DishRecipeLinkRecord.dish_id).where(DishRecipeLinkRecord.is_primary.is_(True))
        ).all()
    )
    existing_pairs: set[tuple[int, int]] = {
        (int(d_id), int(r_id))
        for d_id, r_id in session.execute(
            select(DishRecipeLinkRecord.dish_id, DishRecipeLinkRecord.recipe_id)
        ).all()
    }
    return primary_dish_ids, existing_pairs


def _add_curated_link_if_eligible(
    session: Session,
    *,
    dish_id: int,
    recipe_id: int,
    is_primary: bool,
    confidence: Decimal,
    primary_dish_ids: set[int],
    existing_pairs: set[tuple[int, int]],
) -> int:
    """Insert a curated dish_recipe_links row if pair and primary uniqueness allow."""
    if (dish_id, recipe_id) in existing_pairs:
        return 0
    if is_primary and dish_id in primary_dish_ids:
        return 0
    session.add(
        DishRecipeLinkRecord(
            dish_id=dish_id,
            recipe_id=recipe_id,
            is_primary=is_primary,
            match_source="curated",
            confidence=confidence,
        )
    )
    existing_pairs.add((dish_id, recipe_id))
    if is_primary:
        primary_dish_ids.add(dish_id)
    return 1


def _has_enology_dishes_table(session: Session) -> bool:
    """Return True when Vinum Pulse's enology.dishes table exists in the active DB."""
    conn = session.connection()
    schema = "enology" if conn.dialect.name == "postgresql" else None
    return bool(inspect(conn).has_table("dishes", schema=schema))


def auto_link_matching_dishes_in_session(session: Session) -> int:
    """Create curated dish-recipe links for exact slug matches and explicit cross-slug aliases."""
    if not _has_enology_dishes_table(session):
        return 0
    dishes_by_slug = {dish.slug: dish.id for dish in session.scalars(select(DishRecord)).all()}
    if not dishes_by_slug:
        return 0

    recipes_by_slug = {
        slug: int(recipe_id)
        for recipe_id, slug in session.execute(select(RecipeRecord.id, RecipeRecord.slug)).all()
    }
    primary_dish_ids, existing_pairs = _load_existing_dish_links(session)
    created = 0

    for dish_slug, dish_id in dishes_by_slug.items():
        recipe_id = recipes_by_slug.get(dish_slug)
        if recipe_id is not None:
            created += _add_curated_link_if_eligible(
                session,
                dish_id=dish_id,
                recipe_id=recipe_id,
                is_primary=True,
                confidence=Decimal("1.000"),
                primary_dish_ids=primary_dish_ids,
                existing_pairs=existing_pairs,
            )

    for dish_slug, recipe_slug, is_primary, conf_str in CURATED_DISH_RECIPE_BINDINGS:
        bind_dish_id = dishes_by_slug.get(dish_slug)
        bind_recipe_id = recipes_by_slug.get(recipe_slug)
        if bind_dish_id is not None and bind_recipe_id is not None:
            created += _add_curated_link_if_eligible(
                session,
                dish_id=bind_dish_id,
                recipe_id=bind_recipe_id,
                is_primary=is_primary,
                confidence=Decimal(conf_str),
                primary_dish_ids=primary_dish_ids,
                existing_pairs=existing_pairs,
            )
    return created
