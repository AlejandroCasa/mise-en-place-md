"""Vinum Pulse wine-pairing resolution and dish-link helpers."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db_models import (
    DishRecipeLinkRecord,
    DishRecord,
    RecipeRecord,
    RecipeSensoryProfileRecord,
    TagWineAffinityRecord,
    WineRecord,
)
from app.models import (
    DishRecipeLinkRequest,
    DishRecipeLinkResponse,
    PairingLinkListItem,
    RecipeWineSuggestion,
)
from app.pairing_cellar import (
    find_compatible_cellar_wines,
    load_cellar_stock_map,
    wine_record_to_suggestion,
)

ResolutionSource = Literal["linked_dish", "sensory_profile", "tag_affinity", "fallback"]
SensoryVector = tuple[float, float, float, float, float]

DEFAULT_AFFINITY_RULES: tuple[tuple[str, str, str], ...] = (
    ("carrillera", "Red", "3.00"),
    ("ibérico", "Red", "2.50"),
    ("iberico", "Red", "2.50"),
    ("ternera", "Red", "2.50"),
    ("cordero", "Red", "3.00"),
    ("caza", "Red", "3.00"),
    ("setas", "Red", "2.00"),
    ("boletus", "Red", "2.00"),
    ("trufa", "Red", "2.00"),
    ("estofado", "Red", "2.50"),
    ("guiso", "Red", "2.00"),
    ("brasa", "Red", "2.00"),
    ("fondo-oscuro", "Red", "2.00"),
    ("vino-rancio", "Fortified", "2.50"),
    ("jamón", "Fortified", "2.50"),
    ("jamon", "Fortified", "2.50"),
    ("queso-curado", "Fortified", "2.00"),
    ("chocolate", "Fortified", "2.00"),
    ("marisco", "White", "3.00"),
    ("pescado", "White", "2.50"),
    ("lubina", "White", "3.00"),
    ("rodaballo", "White", "3.00"),
    ("pulpo", "White", "2.50"),
    ("ceviche", "White", "3.00"),
    ("arroz-marinero", "White", "2.50"),
    ("ostras", "Sparkling", "3.00"),
    ("aperitivo", "Sparkling", "2.50"),
    ("fritura", "Sparkling", "2.00"),
    ("tartar", "Sparkling", "2.00"),
    ("ensalada", "Rose", "2.00"),
    ("verduras", "Rose", "1.80"),
    ("paella", "Rose", "2.00"),
    ("arroz", "Red", "1.20"),
    ("pan", "Sparkling", "1.20"),
    ("masa-madre", "Sparkling", "1.20"),
    ("postre", "Fortified", "2.50"),
)

WINE_TYPE_LABELS_ES: dict[str, str] = {
    "Red": "Tinto",
    "White": "Blanco",
    "Sparkling": "Espumoso",
    "Fortified": "Generoso / Fortificado",
    "Rose": "Rosado",
}

# Explicit cross-slug curated dish-to-recipe bindings supplementing exact slug matches.
# Format: (dish_slug, recipe_slug, is_primary, confidence)
CURATED_DISH_RECIPE_BINDINGS: tuple[tuple[str, str, bool, str], ...] = (
    ("carrilleras-ibericas", "arroz-meloso-carrillera-setas", False, "0.880"),
    ("risotto-funghi-porcini", "hongos-boletus-yema", False, "0.820"),
    ("burrata-pugliese", "escalivada-catalana", False, "0.750"),
)


def percentile(sorted_values: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile on a non-empty sorted list."""
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = (len(sorted_values) - 1) * pct
    low = math.floor(pos)
    high = math.ceil(pos)
    if low == high:
        return sorted_values[low]
    weight = pos - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


def sensory_distance(target: SensoryVector, wine: WineRecord) -> float:
    """Compute 5D Euclidean sensory distance between target profile and wine."""
    return math.sqrt(
        (target[0] - float(wine.body)) ** 2
        + (target[1] - float(wine.acidity)) ** 2
        + (target[2] - float(wine.tannins)) ** 2
        + (target[3] - float(wine.fruit)) ** 2
        + (target[4] - float(wine.oak)) ** 2
    )


def resolve_tag_affinity(
    session: Session,
    *,
    title: str,
    subtitle: str,
    category: str,
    tags: list[str],
    ingredients: list[str],
) -> tuple[str, list[str]] | None:
    """Resolve dominant wine type via weighted majority vote across pairing.tag_wine_affinity."""
    searchable_blob = " ".join([title, subtitle, category, *tags, *ingredients]).lower()
    affinity_rows = session.scalars(select(TagWineAffinityRecord)).all()
    scores: dict[str, float] = {}
    matched_by_type: dict[str, list[str]] = {}
    for rule in affinity_rows:
        if rule.keyword.lower() in searchable_blob:
            scores[rule.wine_type] = scores.get(rule.wine_type, 0.0) + float(rule.weight)
            matched_by_type.setdefault(rule.wine_type, []).append(rule.keyword)

    if not scores:
        return None
    dominant = max(scores.items(), key=lambda item: item[1])[0]
    return dominant, sorted(set(matched_by_type.get(dominant, [])))


def _resolve_linked_dish(
    session: Session,
    recipe_id: int,
) -> tuple[str, ResolutionSource, SensoryVector, list[str]] | None:
    """Resolve wine signal from authoritative manual/curated linked Vinum Pulse dish."""
    link_stmt = (
        select(DishRecord)
        .join(DishRecipeLinkRecord, DishRecipeLinkRecord.dish_id == DishRecord.id)
        .where(
            DishRecipeLinkRecord.recipe_id == recipe_id,
            DishRecipeLinkRecord.match_source.in_(("manual", "curated")),
        )
        .order_by(
            DishRecipeLinkRecord.is_primary.desc(),
            DishRecipeLinkRecord.confidence.desc(),
        )
    )
    linked_dish = session.scalars(link_stmt).first()
    if linked_dish is None or not linked_dish.suggested_wine_type:
        return None
    target: SensoryVector = (
        float(linked_dish.body),
        float(linked_dish.acidity),
        float(linked_dish.tannins),
        float(linked_dish.fruit),
        float(linked_dish.oak),
    )
    return linked_dish.suggested_wine_type, "linked_dish", target, [linked_dish.name]


def _resolve_sensory_profile(
    session: Session,
    recipe_id: int,
) -> tuple[str, ResolutionSource, SensoryVector | None, list[str]] | None:
    """Resolve wine signal from explicit pairing.recipe_sensory_profiles."""
    profile = session.get(RecipeSensoryProfileRecord, recipe_id)
    if profile is None:
        return None
    target: SensoryVector | None = None
    if (
        profile.body is not None
        and profile.acidity is not None
        and profile.tannins is not None
        and profile.fruit is not None
        and profile.oak is not None
    ):
        target = (
            float(profile.body),
            float(profile.acidity),
            float(profile.tannins),
            float(profile.fruit),
            float(profile.oak),
        )
    return profile.dominant_wine_type, "sensory_profile", target, []


def _resolve_recipe_tag_hit(
    session: Session,
    recipe: RecipeRecord,
) -> tuple[str, ResolutionSource, SensoryVector | None, list[str]] | None:
    """Resolve tag affinity for a persisted RecipeRecord."""
    tag_hit = resolve_tag_affinity(
        session,
        title=recipe.title,
        subtitle=recipe.subtitle,
        category=recipe.category,
        tags=list(recipe.tags or []),
        ingredients=[ing.name for ing in recipe.ingredients],
    )
    if tag_hit is None:
        return None
    return tag_hit[0], "tag_affinity", None, tag_hit[1]


def resolve_dominant_wine_type(
    session: Session,
    recipe: RecipeRecord,
    *,
    prefer_tags: bool = False,
) -> tuple[str, ResolutionSource, SensoryVector | None, list[str]]:
    """Resolve dominant wine typology using the 3-level ADR-0030 fallback chain."""
    if prefer_tags:
        tag_result = _resolve_recipe_tag_hit(session, recipe)
        if tag_result is not None:
            return tag_result

    linked = _resolve_linked_dish(session, recipe.id)
    if linked is not None:
        return linked

    profile = _resolve_sensory_profile(session, recipe.id)
    if profile is not None:
        return profile

    if not prefer_tags:
        tag_result = _resolve_recipe_tag_hit(session, recipe)
        if tag_result is not None:
            return tag_result

    return "Red", "fallback", None, []


def _load_wines_for_type(session: Session, dominant_type: str) -> list[WineRecord]:
    """Fetch candidate wines of dominant_type, falling back to full catalog."""
    wines = list(
        session.scalars(
            select(WineRecord)
            .where(WineRecord.wine_type == dominant_type)
            .order_by(WineRecord.price_eur.asc())
        ).all()
    )
    if wines:
        return wines
    all_wines = list(session.scalars(select(WineRecord).order_by(WineRecord.price_eur.asc())).all())
    if not all_wines:
        raise ValueError("No wines available in enology.wines. Seed Vinum Pulse catalog first.")
    return all_wines


def build_wine_suggestion(
    session: Session,
    *,
    recipe_slug: str,
    recipe_title: str,
    dominant_type: str,
    source: ResolutionSource,
    target_sensory: SensoryVector | None,
    matched_keywords: list[str],
    vinum_base_url: str,
) -> RecipeWineSuggestion:
    """Select a mid-price wine and cellar matches for a resolved dominant wine typology."""
    wines = _load_wines_for_type(session, dominant_type)
    prices = [float(w.price_eur) for w in wines]
    median_price = round(percentile(prices, 0.50), 2)
    p35 = round(percentile(prices, 0.35), 2)
    p65 = round(percentile(prices, 0.65), 2)
    mid_band = [w for w in wines if p35 <= float(w.price_eur) <= p65] or wines

    if target_sensory is not None:
        ranked = sorted(
            mid_band,
            key=lambda w: (
                sensory_distance(target_sensory, w),
                abs(float(w.price_eur) - median_price),
            ),
        )
    else:
        ranked = sorted(mid_band, key=lambda w: abs(float(w.price_eur) - median_price))

    primary = ranked[0]
    alternatives = ranked[1:3]
    stock_map = load_cellar_stock_map(session)
    cellar_count, cellar_matches = find_compatible_cellar_wines(
        session=session,
        dominant_type=dominant_type,
        target_sensory=target_sensory,
        vinum_base_url=vinum_base_url,
    )
    label_es = WINE_TYPE_LABELS_ES.get(dominant_type, dominant_type)
    kw_note = (
        f" a partir de coincidencias culinarias ({', '.join(matched_keywords[:5])})"
        if matched_keywords
        else ""
    )
    rationale = (
        f"Tipología dominante: {label_es}{kw_note}. "
        f"Seleccionado en la banda de precio medio ({p35:.2f} € – {p65:.2f} €, "
        f"mediana {median_price:.2f} €): {primary.name} ({primary.appellation}, "
        f"{float(primary.price_eur):.2f} €)."
    )

    return RecipeWineSuggestion(
        recipe_slug=recipe_slug,
        recipe_title=recipe_title,
        dominant_wine_type=dominant_type,
        resolution_source=source,
        median_price_eur=median_price,
        mid_price_band_eur=(p35, p65),
        recommended_wine=wine_record_to_suggestion(
            primary, vinum_base_url, cellar_entry=stock_map.get(primary.slug)
        ),
        alternatives=[
            wine_record_to_suggestion(alt, vinum_base_url, cellar_entry=stock_map.get(alt.slug))
            for alt in alternatives
        ],
        matched_keywords=matched_keywords,
        rationale=rationale,
        cellar_available_count=cellar_count,
        cellar_matches=cellar_matches,
    )


def link_dish_to_recipe_in_session(
    session: Session,
    payload: DishRecipeLinkRequest,
) -> DishRecipeLinkResponse:
    """Bind a Vinum Pulse dish slug to a Mise en Place recipe slug."""
    dish = session.scalars(select(DishRecord).where(DishRecord.slug == payload.dish_slug)).first()
    if dish is None:
        raise ValueError(f"Dish '{payload.dish_slug}' not found in enology.dishes.")

    recipe = session.scalars(
        select(RecipeRecord).where(RecipeRecord.slug == payload.recipe_slug)
    ).first()
    if recipe is None:
        raise ValueError(f"Recipe '{payload.recipe_slug}' not found in culinary.recipes.")

    if payload.is_primary:
        existing_primaries = session.scalars(
            select(DishRecipeLinkRecord).where(
                DishRecipeLinkRecord.dish_id == dish.id,
                DishRecipeLinkRecord.is_primary.is_(True),
                DishRecipeLinkRecord.recipe_id != recipe.id,
            )
        ).all()
        for prev in existing_primaries:
            prev.is_primary = False
        session.flush()

    link = session.scalars(
        select(DishRecipeLinkRecord).where(
            DishRecipeLinkRecord.dish_id == dish.id,
            DishRecipeLinkRecord.recipe_id == recipe.id,
        )
    ).first()
    if link is None:
        link = DishRecipeLinkRecord(dish_id=dish.id, recipe_id=recipe.id)
        session.add(link)

    link.is_primary = payload.is_primary
    link.match_source = payload.match_source
    link.confidence = Decimal(str(payload.confidence))
    session.commit()
    return DishRecipeLinkResponse(
        dish_slug=dish.slug,
        recipe_slug=recipe.slug,
        is_primary=link.is_primary,
        match_source=link.match_source,
        confidence=float(link.confidence),
    )


def list_dish_recipe_links_in_session(session: Session) -> list[PairingLinkListItem]:
    """List persisted pairing.dish_recipe_links joined with Vinum Pulse dishes and recipes."""
    stmt = (
        select(DishRecipeLinkRecord, DishRecord, RecipeRecord)
        .join(DishRecord, DishRecord.id == DishRecipeLinkRecord.dish_id)
        .join(RecipeRecord, RecipeRecord.id == DishRecipeLinkRecord.recipe_id)
        .order_by(
            DishRecipeLinkRecord.is_primary.desc(),
            DishRecord.category.asc(),
            DishRecord.name.asc(),
        )
    )
    rows = session.execute(stmt).all()
    return [
        PairingLinkListItem(
            dish_slug=dish.slug,
            dish_name=dish.name,
            dish_category=dish.category,
            recipe_slug=recipe.slug,
            recipe_title=recipe.title,
            is_primary=bool(link.is_primary),
            match_source=link.match_source,
            confidence=float(link.confidence),
        )
        for link, dish, recipe in rows
    ]
