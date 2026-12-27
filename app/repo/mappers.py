"""ORM-to-Pydantic mappers and filename sanitization helpers."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.db_models import (
    RecipeIngredientRecord,
    RecipeRecord,
    RecipeSubrecipeRecord,
    RecipeUtensilRecord,
    UtensilRecord,
)
from app.models import (
    AllergenOverrides,
    GalleryPhoto,
    Ingredient,
    IterationEntry,
    Recipe,
    RecipeStep,
    RecipeUtensil,
    SubRecipeLink,
    TemperaturePoint,
    Timings,
    UtensilCatalogItem,
)
from app.storage import slugify


def _validate_models[TModel: BaseModel](
    raw_items: list[dict[str, Any]] | None, model_cls: type[TModel]
) -> list[TModel]:
    """Validate a JSON list of dicts into Pydantic models safely."""
    if not raw_items:
        return []
    return [model_cls.model_validate(item) for item in raw_items]


def to_decimal(value: float | None) -> Decimal | None:
    """Convert optional float to Decimal safely."""
    if value is None:
        return None
    return Decimal(str(value))


def _map_utensil_links(links: list[RecipeUtensilRecord]) -> list[RecipeUtensil]:
    """Convert ORM utensil links into RecipeUtensil schemas."""
    return [
        RecipeUtensil(
            utensil_id=link.utensil.slug,
            name=link.name or link.utensil.name,
            mandatory=link.mandatory,
            notes=link.notes,
        )
        for link in links
    ]


def _map_subrecipe_links(links: list[RecipeSubrecipeRecord]) -> list[SubRecipeLink]:
    """Convert ORM sub-recipe links into SubRecipeLink schemas."""
    return [
        SubRecipeLink(
            recipe_id=link.child_recipe.slug,
            name=link.name or link.child_recipe.title,
            amount=float(link.amount) if link.amount is not None else None,
            unit=link.unit,
            notes=link.notes,
        )
        for link in links
    ]


def _map_ingredients(rows: list[RecipeIngredientRecord]) -> list[Ingredient]:
    """Convert ORM ingredient rows into Ingredient schemas."""
    return [
        Ingredient(
            name=ing.name,
            amount=float(ing.amount) if ing.amount is not None else None,
            unit=ing.unit,
            group=ing.ingredient_group,
            is_base_weight=ing.is_base_weight,
            unit_cost_eur=float(ing.unit_cost_eur) if ing.unit_cost_eur is not None else None,
            notes=ing.notes,
        )
        for ing in rows
    ]


def _validate_allergen_overrides(raw: dict[str, Any] | None) -> AllergenOverrides:
    """Validate stored JSON allergen_overrides safely."""
    if not raw or not isinstance(raw, dict):
        return AllergenOverrides()
    return AllergenOverrides.model_validate(raw)


def record_to_recipe(record: RecipeRecord) -> Recipe:
    """Map a SQLAlchemy RecipeRecord with loaded relations into a Pydantic Recipe."""
    return Recipe(
        id=record.slug,
        title=record.title,
        subtitle=record.subtitle,
        category=record.category,
        is_subrecipe=record.is_subrecipe,
        tested=record.tested,
        difficulty=record.difficulty,
        rating=float(record.rating),
        servings=float(record.servings),
        yield_unit=record.yield_unit,
        scaling_mode=("bakers_pct" if record.scaling_mode == "bakers_pct" else "servings"),
        techniques=list(record.techniques or ()),
        tags=list(record.tags or ()),
        timings=Timings(
            prep_minutes=record.prep_minutes,
            cook_minutes=record.cook_minutes,
            rest_minutes=record.rest_minutes,
            rest_notes=record.rest_notes,
        ),
        temperatures=_validate_models(record.temperatures, TemperaturePoint),
        utensils=_map_utensil_links(record.utensil_links),
        subrecipes=_map_subrecipe_links(record.subrecipe_links),
        ingredients=_map_ingredients(record.ingredients),
        steps=_validate_models(record.steps, RecipeStep),
        plating_notes=record.plating_notes,
        chef_notes=record.chef_notes,
        iterations=_validate_models(record.iterations, IterationEntry),
        cover_photo=record.cover_photo_url,
        gallery=_validate_models(record.gallery, GalleryPhoto),
        allergen_overrides=_validate_allergen_overrides(record.allergen_overrides),
        created_at=record.created_at.strftime("%Y-%m-%d %H:%M"),
        updated_at=record.updated_at.strftime("%Y-%m-%d %H:%M"),
    )


def record_to_utensil(record: UtensilRecord) -> UtensilCatalogItem:
    """Map a SQLAlchemy UtensilRecord into a Pydantic UtensilCatalogItem."""
    return UtensilCatalogItem(
        id=record.slug,
        name=record.name,
        category=record.category,
        owned=record.owned,
        specs=record.specs,
    )


def safe_media_filename(raw_filename: str) -> tuple[str, str]:
    """Validate and sanitize an uploaded image filename against path traversal."""
    path = Path(raw_filename or "image.jpg")
    ext = path.suffix.lower()
    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}:
        ext = ".jpg"
    return slugify(path.stem)[:40], ext
