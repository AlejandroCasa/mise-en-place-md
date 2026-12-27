"""Automatic Anti-Corruption projection from Mise en Place recipes to Vinum Pulse dishes."""

from __future__ import annotations

import unicodedata
from decimal import Decimal

from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from app.db_models import (
    DishRecipeLinkRecord,
    DishRecord,
    RecipeRecord,
    RecipeSensoryProfileRecord,
)
from app.repo.pairing import resolve_tag_affinity

CANONICAL_VINUM_CATEGORIES: tuple[str, ...] = (
    "Entrantes y Cuchara",
    "Ensaladas y Huerta",
    "Tapas y Pintxos",
    "Embutidos y Quesos",
    "Pescados y Mariscos",
    "Arroces",
    "Pasta",
    "Carnes y Caza",
    "Postres y Dulces",
    "Platos Vegetarianos y Setas",
)

SUBRECIPE_BASE_CATEGORIES: frozenset[str] = frozenset(
    {
        "salsa",
        "salsas",
        "caldo",
        "caldos",
        "fondo",
        "fondos",
        "fondo / base",
        "masa",
        "masas",
        "base",
        "bases",
        "subreceta",
        "sub-receta",
        "guarniciones base",
    }
)

_SUBRECIPE_TAGS: frozenset[str] = frozenset({"subreceta", "sub-receta", "fondo-base", "salsa-base"})

_CATEGORY_SENSORY_DEFAULTS: dict[str, tuple[tuple[float, float, float, float, float], str]] = {
    "Entrantes y Cuchara": ((6.2, 7.6, 2.5, 7.4, 3.0), "White"),
    "Ensaladas y Huerta": ((5.0, 8.4, 1.5, 7.8, 1.8), "White"),
    "Tapas y Pintxos": ((5.5, 8.0, 2.5, 7.2, 2.5), "Sparkling"),
    "Embutidos y Quesos": ((7.2, 7.6, 4.5, 6.8, 5.5), "Fortified"),
    "Pescados y Mariscos": ((5.5, 8.6, 1.4, 7.6, 2.6), "White"),
    "Arroces": ((6.8, 7.6, 3.2, 7.8, 3.8), "Rose"),
    "Pasta": ((7.0, 8.0, 4.2, 7.8, 4.5), "Red"),
    "Carnes y Caza": ((8.4, 7.2, 7.8, 8.0, 7.4), "Red"),
    "Postres y Dulces": ((8.5, 6.2, 2.0, 8.8, 6.5), "Fortified"),
    "Platos Vegetarianos y Setas": ((6.6, 7.6, 4.2, 7.2, 4.2), "Red"),
}

_CATEGORY_KEYWORD_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Arroces", ("arroz", "paella", "risotto", "fideua", "meloso")),
    (
        "Pasta",
        (
            "pasta",
            "spaghetti",
            "espagueti",
            "tagliatelle",
            "pappardelle",
            "macarron",
            "lasana",
            "lasagna",
            "ravioli",
            "gnocchi",
            "fettuccine",
            "carbonara",
            "cacio e pepe",
            "tallarines",
        ),
    ),
    (
        "Postres y Dulces",
        (
            "postre",
            "dulce",
            "tarta",
            "tiramisu",
            "torrija",
            "flan",
            "bizcocho",
            "pudding",
            "creme brulee",
            "helado",
            "coulant",
            "brownie",
            "cheesecake",
            "reposteria",
        ),
    ),
    (
        "Embutidos y Quesos",
        ("embutido", "tabla de quesos", "queso curado", "jamon iberico", "cecina"),
    ),
    (
        "Tapas y Pintxos",
        (
            "tapa",
            "pintxo",
            "pincho",
            "croqueta",
            "gilda",
            "montadito",
            "aperitivo",
            "bravas",
            "tortilla",
            "ensaladilla",
        ),
    ),
    (
        "Pescados y Mariscos",
        (
            "pescado",
            "marisco",
            "lubina",
            "rodaballo",
            "merluza",
            "bacalao",
            "salmon",
            "atun",
            "rape",
            "dorada",
            "pulpo",
            "calamar",
            "chipiron",
            "gamba",
            "langostino",
            "bogavante",
            "ostra",
            "almeja",
            "mejillon",
            "ceviche",
        ),
    ),
    (
        "Platos Vegetarianos y Setas",
        (
            "seta",
            "boletus",
            "champinon",
            "hongos",
            "trufa",
            "vegetariano",
            "vegano",
            "ratatouille",
            "parmigiana",
            "berenjena",
            "alcachofa",
        ),
    ),
    (
        "Ensaladas y Huerta",
        ("ensalada", "huerta", "menestra", "escalivada", "salade", "burrata", "pisto"),
    ),
    (
        "Entrantes y Cuchara",
        (
            "entrante",
            "cuchara",
            "sopa",
            "crema",
            "salmorejo",
            "gazpacho",
            "fabada",
            "lentejas",
            "cocido",
            "potaje",
            "consome",
            "bouillabaisse",
        ),
    ),
    (
        "Carnes y Caza",
        (
            "carne",
            "caza",
            "ternera",
            "vaca",
            "buey",
            "solomillo",
            "chuleton",
            "entrecot",
            "carrillera",
            "cordero",
            "cochinillo",
            "cerdo",
            "iberico",
            "pato",
            "magret",
            "pollo",
            "conejo",
            "perdiz",
            "venado",
            "jabali",
            "rabo",
            "ossobuco",
            "bistecca",
            "ragu",
            "estofado",
            "asado",
            "wellington",
            "steak",
        ),
    ),
)

_SENSORY_TEXT_MODIFIERS: tuple[
    tuple[tuple[str, ...], tuple[float, float, float, float, float], str | None],
    ...,
] = (
    (("brasa", "asado", "ahumado", "guiso", "estofado"), (0.7, 0.0, 0.0, 0.0, 1.0), None),
    (
        ("citrico", "limon", "vinagre", "tomate", "ceviche", "piparra"),
        (0.0, 0.8, 0.0, 0.0, 0.0),
        None,
    ),
    (("trufa", "boletus", "carrillera", "caza", "ragu"), (0.8, 0.0, 1.4, 0.0, 0.0), "Red"),
    (("ostras", "fritura", "croqueta"), (0.0, 0.6, 0.0, 0.0, 0.0), "Sparkling"),
    (
        ("vermut", "anchoa", "encurtido", "aceituna", "gilda"),
        (0.2, 0.7, 0.0, 0.0, 0.2),
        "Fortified",
    ),
    (("chocolate", "caramelo", "pedro ximenez"), (0.0, 0.0, 0.0, 0.6, 0.8), "Fortified"),
)

_ALLOWED_WINE_TYPES: frozenset[str] = frozenset({"Red", "White", "Sparkling", "Fortified", "Rose"})


def _normalize_token(value: str) -> str:
    """Return lowercase accent-folded string for deterministic keyword matching."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _clamp_decimal(value: float) -> Decimal:
    """Clamp sensory trait into valid [1.0, 10.0] interval as Decimal."""
    clamped = round(max(1.0, min(10.0, value)), 2)
    return Decimal(f"{clamped:.2f}")


def is_excluded_subrecipe(record: RecipeRecord) -> bool:
    """Return True when a culinary recipe is a pure base/sub-recipe ineligible for La Carte."""
    if record.is_subrecipe:
        return True
    cat_key = _normalize_token(record.category or "").strip()
    if cat_key in SUBRECIPE_BASE_CATEGORIES:
        return True
    tag_keys = {_normalize_token(str(t)).strip() for t in (record.tags or [])}
    return bool(tag_keys & _SUBRECIPE_TAGS)


def _match_category_by_keywords(normalized_text: str) -> str | None:
    """Return the first canonical category matching any keyword in normalized_text."""
    for canonical, keywords in _CATEGORY_KEYWORD_RULES:
        if any(kw in normalized_text for kw in keywords):
            return canonical
    return None


def translate_recipe_category(
    raw_category: str,
    title: str,
    tags: list[str],
    ingredients: list[str],
) -> str:
    """Translate culinary category, title, tags, and ingredients into 10 La Carte sections."""
    norm_raw = _normalize_token(raw_category or "").strip()
    for canonical in CANONICAL_VINUM_CATEGORIES:
        if _normalize_token(canonical) == norm_raw:
            return canonical

    matched = _match_category_by_keywords(_normalize_token(" ".join([raw_category, title, *tags])))
    if matched is not None:
        return matched

    matched = _match_category_by_keywords(_normalize_token(" ".join(ingredients)))
    if matched is not None:
        return matched

    return "Carnes y Caza" if "principal" in norm_raw else "Entrantes y Cuchara"


def _apply_sensory_modifiers(
    text_blob: str,
    base_vec: tuple[float, float, float, float, float],
    base_type: str,
) -> tuple[list[float], str]:
    """Adjust 5D sensory vector and suggested wine type from culinary keywords."""
    vec = list(base_vec)
    inferred = base_type
    for keywords, deltas, override_type in _SENSORY_TEXT_MODIFIERS:
        if any(kw in text_blob for kw in keywords):
            for idx, delta in enumerate(deltas):
                vec[idx] += delta
            if override_type is not None:
                inferred = override_type
    return vec, inferred


def _apply_profile_overrides(
    profile: RecipeSensoryProfileRecord,
    vec: list[float],
    wine_type: str,
) -> tuple[list[float], str]:
    """Overlay explicit pairing.recipe_sensory_profiles overrides when present."""
    overrides = (profile.body, profile.acidity, profile.tannins, profile.fruit, profile.oak)
    for idx, val in enumerate(overrides):
        if val is not None:
            vec[idx] = float(val)
    if profile.dominant_wine_type in _ALLOWED_WINE_TYPES:
        wine_type = profile.dominant_wine_type
    return vec, wine_type


def infer_dish_sensory_and_wine_type(
    session: Session,
    record: RecipeRecord,
    canonical_category: str,
) -> tuple[tuple[Decimal, Decimal, Decimal, Decimal, Decimal], str]:
    """Infer 5D sensory profile and suggested_wine_type for an auto-projected dish."""
    base_vec, base_type = _CATEGORY_SENSORY_DEFAULTS[canonical_category]
    tags = [str(t) for t in (record.tags or [])]
    ingredients = [ing.name for ing in (record.ingredients or [])]
    text_blob = _normalize_token(" ".join([record.title, record.subtitle, *tags, *ingredients]))
    vec, inferred_type = _apply_sensory_modifiers(text_blob, base_vec, base_type)

    tag_hit = resolve_tag_affinity(
        session,
        title=record.title,
        subtitle=record.subtitle,
        category=record.category,
        tags=tags,
        ingredients=ingredients,
    )
    if tag_hit is not None and tag_hit[0] in _ALLOWED_WINE_TYPES:
        inferred_type = tag_hit[0]

    profile = session.get(RecipeSensoryProfileRecord, record.id)
    if profile is not None:
        vec, inferred_type = _apply_profile_overrides(profile, vec, inferred_type)

    sensory = (
        _clamp_decimal(vec[0]),
        _clamp_decimal(vec[1]),
        _clamp_decimal(vec[2]),
        _clamp_decimal(vec[3]),
        _clamp_decimal(vec[4]),
    )
    return sensory, inferred_type


def _is_vinum_catalog_active(session: Session) -> bool:
    """Return True when enology.dishes table exists and Vinum Pulse catalog is seeded."""
    conn = session.connection()
    schema = "enology" if conn.dialect.name == "postgresql" else None
    if not inspect(conn).has_table("dishes", schema=schema):
        return False
    dish_count = session.scalar(select(func.count()).select_from(DishRecord)) or 0
    return int(dish_count) > 0


def _remove_auto_projected_dish(session: Session, recipe_id: int, slug: str) -> None:
    """Delete an auto-projected tag_inferred dish if no curated/other recipe depends on it."""
    link = session.scalars(
        select(DishRecipeLinkRecord).where(
            DishRecipeLinkRecord.recipe_id == recipe_id,
            DishRecipeLinkRecord.match_source == "tag_inferred",
        )
    ).first()
    if link is None:
        return
    dish = session.get(DishRecord, link.dish_id)
    session.delete(link)
    session.flush()
    if dish is None or dish.slug != slug:
        return
    other_links = (
        session.scalar(
            select(func.count())
            .select_from(DishRecipeLinkRecord)
            .where(DishRecipeLinkRecord.dish_id == dish.id)
        )
        or 0
    )
    if int(other_links) == 0:
        session.delete(dish)
        session.flush()


def _build_dish_description(record: RecipeRecord) -> str:
    """Build concise dish description for Vinum Pulse La Carte."""
    subtitle = (record.subtitle or "").strip()
    if subtitle:
        return subtitle
    notes = (record.chef_notes or "").strip()
    if notes:
        return notes[:240]
    return f"Receta de Mise en Place MD ({record.category or 'Principal'})."


def _apply_dish_fields(
    session: Session,
    dish: DishRecord,
    record: RecipeRecord,
) -> None:
    """Populate projected DishRecord fields from a RecipeRecord."""
    tags = [str(t) for t in (record.tags or [])]
    ingredients = [ing.name for ing in (record.ingredients or [])]
    canonical_category = translate_recipe_category(
        record.category,
        record.title,
        tags,
        ingredients,
    )
    sensory, wine_type = infer_dish_sensory_and_wine_type(session, record, canonical_category)
    dish.name = record.title
    dish.category = canonical_category
    dish.description = _build_dish_description(record)
    dish.body, dish.acidity, dish.tannins, dish.fruit, dish.oak = sensory
    dish.suggested_wine_type = wine_type


def _find_auto_projected_link(
    session: Session,
    recipe_id: int,
    dish_id: int,
) -> DishRecipeLinkRecord | None:
    """Return an existing tag_inferred bridge row between dish and recipe."""
    return session.scalars(
        select(DishRecipeLinkRecord).where(
            DishRecipeLinkRecord.dish_id == dish_id,
            DishRecipeLinkRecord.recipe_id == recipe_id,
            DishRecipeLinkRecord.match_source == "tag_inferred",
        )
    ).first()


def _upsert_projected_dish_and_link(session: Session, record: RecipeRecord) -> int:
    """Insert or update an auto-projected dish for record; returns 1 if a new link was created."""
    existing_any_link = session.scalars(
        select(DishRecipeLinkRecord).where(
            DishRecipeLinkRecord.recipe_id == record.id,
            DishRecipeLinkRecord.match_source.in_(("manual", "curated")),
        )
    ).first()
    if existing_any_link is not None:
        return 0

    existing_dish = session.scalars(
        select(DishRecord).where(DishRecord.slug == record.slug)
    ).first()
    if existing_dish is not None:
        auto_link = _find_auto_projected_link(session, record.id, existing_dish.id)
        if auto_link is None:
            # Curated Vinum Pulse dish already owns this slug; preserve its sensory profile.
            return 0
        _apply_dish_fields(session, existing_dish, record)
        session.flush()
        return 0

    dish = DishRecord(
        slug=record.slug,
        name=record.title,
        category="Entrantes y Cuchara",
        description="",
        body=Decimal("5.50"),
        acidity=Decimal("7.50"),
        tannins=Decimal("2.50"),
        fruit=Decimal("7.50"),
        oak=Decimal("2.50"),
        suggested_wine_type="White",
    )
    _apply_dish_fields(session, dish, record)
    session.add(dish)
    session.flush()
    session.add(
        DishRecipeLinkRecord(
            dish_id=dish.id,
            recipe_id=record.id,
            is_primary=True,
            match_source="tag_inferred",
            confidence=Decimal("0.950"),
        )
    )
    session.flush()
    return 1


def sync_recipe_to_vinum_dish_in_session(
    session: Session,
    record: RecipeRecord,
    previous_slug: str | None = None,
) -> int:
    """Auto-project an eligible culinary recipe into enology.dishes + pairing.dish_recipe_links."""
    if not _is_vinum_catalog_active(session):
        return 0
    if is_excluded_subrecipe(record):
        _remove_auto_projected_dish(session, record.id, previous_slug or record.slug)
        return 0
    if previous_slug and previous_slug != record.slug:
        _remove_auto_projected_dish(session, record.id, previous_slug)
    return _upsert_projected_dish_and_link(session, record)


def cleanup_projected_dish_on_delete_in_session(
    session: Session,
    recipe_id: int,
    recipe_slug: str,
) -> None:
    """Remove an auto-projected tag_inferred dish when its source recipe is deleted."""
    if not _is_vinum_catalog_active(session):
        return
    _remove_auto_projected_dish(session, recipe_id, recipe_slug)


def backfill_unlinked_recipes_to_vinum_in_session(session: Session) -> int:
    """Project any unlinked non-subrecipe recipes into enology.dishes idempotently."""
    if not _is_vinum_catalog_active(session):
        return 0
    linked_recipe_ids = set(session.scalars(select(DishRecipeLinkRecord.recipe_id)).all())
    recipes = session.scalars(select(RecipeRecord)).all()
    created = 0
    for rec in recipes:
        if rec.id in linked_recipe_ids or is_excluded_subrecipe(rec):
            continue
        created += _upsert_projected_dish_and_link(session, rec)
    return created
