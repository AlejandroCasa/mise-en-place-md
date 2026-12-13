"""Deterministic Schema.org Recipe JSON-LD exporter with XSS-safe serialization."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from app.models import Ingredient, Recipe, RecipeAllergen, RecipeStep, RecipeUtensil, SubRecipeLink


def format_iso8601_duration(minutes: int) -> str:
    """Convert non-negative integer minutes into an ISO 8601 duration string (e.g. PT1H30M)."""
    total = max(0, int(minutes))
    if total == 0:
        return "PT0M"
    hours, mins = divmod(total, 60)
    if hours and mins:
        return f"PT{hours}H{mins}M"
    if hours:
        return f"PT{hours}H"
    return f"PT{mins}M"


def _format_part_text(amount: float | None, unit: str, name: str, notes: str) -> str:
    """Format an ingredient or sub-recipe entry into a clean Schema.org ingredient line."""
    parts = [
        f"{amount:g}" if amount is not None else "",
        unit.strip(),
        name.strip(),
    ]
    text = " ".join(part for part in parts if part)
    cleaned_notes = notes.strip()
    return f"{text} ({cleaned_notes})" if cleaned_notes else text


def _format_ingredient_text(ing: Ingredient) -> str:
    """Format an ingredient row into a clean Schema.org recipeIngredient string."""
    return _format_part_text(ing.amount, ing.unit, ing.name, ing.notes)


def _format_subrecipe_text(sr: SubRecipeLink) -> str:
    """Format a linked sub-recipe into a clean Schema.org recipeIngredient string."""
    return _format_part_text(sr.amount, sr.unit, sr.name or sr.recipe_id, sr.notes)


def _collect_images(recipe: Recipe) -> list[str]:
    """Collect deduplicated non-empty image URLs from cover_photo and gallery."""
    candidates = [recipe.cover_photo, *(photo.url for photo in recipe.gallery)]
    cleaned = [url.strip() for url in candidates if url and url.strip()]
    return list(dict.fromkeys(cleaned))


def _format_iso_timestamp(raw: str) -> str | None:
    """Normalize persisted timestamp strings into ISO 8601 UTC representation."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=UTC).isoformat()
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(cleaned)
        return (parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed).isoformat()
    except ValueError:
        return None


def _build_instruction_steps(steps: list[RecipeStep]) -> list[dict[str, Any]]:
    """Convert ordered recipe steps into Schema.org HowToStep objects."""
    result: list[dict[str, Any]] = []
    for idx, step in enumerate(sorted(steps, key=lambda s: s.order), start=1):
        position = step.order or idx
        step_obj: dict[str, Any] = {
            "@type": "HowToStep",
            "position": position,
            "name": step.title.strip() or f"Paso {position}",
            "text": step.instruction.strip(),
        }
        photo = (step.photo or "").strip()
        if photo:
            step_obj["image"] = photo
        result.append(step_obj)
    return result


def _build_keywords(recipe: Recipe) -> str | None:
    """Join unique non-empty culinary techniques and tags for Schema.org keywords."""
    items = [k.strip() for k in (*recipe.techniques, *recipe.tags) if k and k.strip()]
    return ", ".join(dict.fromkeys(items)) if items else None


def _build_tools(utensils: list[RecipeUtensil]) -> list[dict[str, str]]:
    """Convert utensils into Schema.org HowToTool objects."""
    return [{"@type": "HowToTool", "name": u.name.strip()} for u in utensils if u.name.strip()]


def _build_rating(rating: float) -> dict[str, Any] | None:
    """Build Schema.org AggregateRating when recipe has a positive score."""
    if rating <= 0:
        return None
    return {
        "@type": "AggregateRating",
        "ratingValue": round(float(rating), 2),
        "bestRating": 5,
        "worstRating": 0,
        "ratingCount": 1,
    }


def _build_allergen_properties(allergens: list[RecipeAllergen]) -> list[dict[str, str]]:
    """Represent resolved EU-14 allergens as Schema.org PropertyValue entries."""
    return [
        {
            "@type": "PropertyValue",
            "propertyID": f"eu14:{alg.code}",
            "name": "Alérgeno EU-14",
            "value": alg.label,
        }
        for alg in allergens
    ]


def build_recipe_jsonld(recipe: Recipe) -> dict[str, Any]:
    """Build a deterministic Schema.org Recipe JSON-LD representation."""
    slug = recipe.id or "receta"
    ingredient_lines = [
        *(_format_subrecipe_text(sr) for sr in recipe.subrecipes),
        *(_format_ingredient_text(ing) for ing in recipe.ingredients),
    ]
    doc: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "identifier": slug,
        "url": f"/recipes/{quote(slug, safe='')}",
        "name": recipe.title,
        "description": recipe.subtitle.strip() or recipe.chef_notes.strip() or recipe.title,
        "recipeCategory": recipe.category,
        "recipeYield": f"{recipe.servings:g} {recipe.yield_unit}".strip(),
        "prepTime": format_iso8601_duration(recipe.timings.prep_minutes),
        "cookTime": format_iso8601_duration(recipe.timings.cook_minutes),
        "totalTime": format_iso8601_duration(recipe.timings.total_minutes),
        "recipeIngredient": [line for line in ingredient_lines if line],
        "recipeInstructions": _build_instruction_steps(recipe.steps),
    }

    optional_entries: tuple[tuple[str, Any], ...] = (
        ("keywords", _build_keywords(recipe)),
        ("image", _collect_images(recipe)),
        ("tool", _build_tools(recipe.utensils)),
        ("aggregateRating", _build_rating(recipe.rating)),
        ("datePublished", _format_iso_timestamp(recipe.created_at)),
        ("dateModified", _format_iso_timestamp(recipe.updated_at)),
        ("additionalProperty", _build_allergen_properties(recipe.allergens)),
    )
    for key, value in optional_entries:
        if value:
            doc[key] = value
    return doc


def render_recipe_jsonld(recipe: Recipe) -> str:
    """Serialize Recipe JSON-LD deterministically while escaping HTML-sensitive characters."""
    raw = json.dumps(build_recipe_jsonld(recipe), ensure_ascii=False, indent=2)
    safe = raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return safe + "\n"
