"""Domain matching and stock-deduction orchestration for the Larder-Ledger HTTP bridge."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import httpx

from app.larder_client import (
    LarderItemSnapshot,
    LarderStockSnapshot,
    consume_larder_item,
    fetch_larder_items,
    fetch_larder_stock_snapshot,
)
from app.models import (
    CookedIngredientItem,
    LarderDeductionResult,
    LarderFefoRecipeSuggestion,
    LarderFefoSuggestionsResponse,
    LarderIngredientMatch,
    Recipe,
)
from app.shopping import normalize_qty_and_unit

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_TWO_DP = Decimal("0.01")
_ZERO = Decimal("0.00")

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "al",
        "ambiente",
        "an",
        "and",
        "con",
        "de",
        "del",
        "diente",
        "dientes",
        "el",
        "en",
        "entero",
        "entera",
        "enteros",
        "enteras",
        "extra",
        "fino",
        "fina",
        "fresco",
        "fresca",
        "frescos",
        "frescas",
        "fresh",
        "grueso",
        "gruesa",
        "in",
        "la",
        "las",
        "ligero",
        "ligera",
        "limpio",
        "limpia",
        "limpios",
        "limpias",
        "los",
        "o",
        "of",
        "or",
        "para",
        "pelado",
        "pelada",
        "picado",
        "picada",
        "sin",
        "the",
        "tipo",
        "trozo",
        "trozos",
        "un",
        "una",
        "virgen",
        "y",
    }
)


@dataclass(frozen=True)
class PantryStockEntry:
    """Normalized Larder-Ledger active stock entry ready for token matching."""

    slug: str
    name: str
    base_unit: str
    normalized_name: str
    name_tokens: frozenset[str]
    slug_tokens: frozenset[str]
    total_quantity: Decimal
    expiring_soon: bool


def normalize_text(raw: str) -> str:
    """Lowercase, strip accents, and collapse punctuation into single spaces."""
    decomposed = unicodedata.normalize("NFKD", raw)
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _NON_ALNUM_RE.sub(" ", ascii_folded.lower()).strip()


def _stem_token(token: str) -> str:
    """Apply conservative Spanish/English plural folding for ingredient matching."""
    if len(token) >= 5 and token.endswith("es"):
        return token[:-2]
    if len(token) >= 4 and token.endswith("s"):
        return token[:-1]
    return token


def tokenize_ingredient(raw: str) -> frozenset[str]:
    """Convert an ingredient phrase into meaningful stemmed matching tokens."""
    normalized = normalize_text(raw)
    if not normalized:
        return frozenset()
    return frozenset(
        _stem_token(part)
        for part in normalized.split()
        if part not in _STOPWORDS and len(part) >= 2
    )


def _to_larder_unit(unit: str) -> str:
    """Map normalized shopping units onto Larder-Ledger base units (g, ml, u)."""
    return "u" if unit == "ud" else unit


def build_stock_entries(
    items: list[LarderItemSnapshot],
    expiring_slugs: set[str],
    *,
    require_positive_stock: bool = True,
) -> list[PantryStockEntry]:
    """Convert Larder item snapshots into token-indexed stock entries."""
    entries: list[PantryStockEntry] = []
    for item in items:
        if require_positive_stock and item.total_quantity <= _ZERO:
            continue
        entries.append(
            PantryStockEntry(
                slug=item.slug,
                name=item.name,
                base_unit=item.base_unit,
                normalized_name=normalize_text(item.name),
                name_tokens=tokenize_ingredient(item.name),
                slug_tokens=tokenize_ingredient(item.slug.replace("-", " ")),
                total_quantity=item.total_quantity,
                expiring_soon=item.slug in expiring_slugs,
            )
        )
    return entries


def _match_rank(
    entry: PantryStockEntry,
    ingredient_norm: str,
    ingredient_tokens: frozenset[str],
) -> tuple[int, int, int] | None:
    """Compute match specificity tuple when a Larder entry matches an ingredient name."""
    matched_tokens = 0
    if entry.name_tokens and entry.name_tokens.issubset(ingredient_tokens):
        matched_tokens = len(entry.name_tokens)
    elif entry.slug_tokens and entry.slug_tokens.issubset(ingredient_tokens):
        matched_tokens = len(entry.slug_tokens)
    elif entry.normalized_name and entry.normalized_name in ingredient_norm:
        matched_tokens = max(1, len(entry.name_tokens))
    if matched_tokens == 0:
        return None
    return (matched_tokens, int(entry.expiring_soon), len(entry.normalized_name))


def find_best_stock_match(
    ingredient_name: str,
    stock_entries: list[PantryStockEntry],
) -> PantryStockEntry | None:
    """Return the highest-specificity Larder stock entry matching an ingredient name."""
    ingredient_norm = normalize_text(ingredient_name)
    ingredient_tokens = tokenize_ingredient(ingredient_name)
    best_entry: PantryStockEntry | None = None
    best_rank: tuple[int, int, int] = (0, 0, 0)
    for entry in stock_entries:
        rank = _match_rank(entry, ingredient_norm, ingredient_tokens)
        if rank is not None and rank > best_rank:
            best_rank = rank
            best_entry = entry
    return best_entry


def _match_recipe_ingredient(
    ingredient_name: str,
    stock_entries: list[PantryStockEntry],
) -> LarderIngredientMatch:
    """Build ingredient-level coverage result against active Larder stock."""
    match = find_best_stock_match(ingredient_name, stock_entries)
    if match is None:
        return LarderIngredientMatch(recipe_ingredient=ingredient_name, status="missing")
    return LarderIngredientMatch(
        recipe_ingredient=ingredient_name,
        matched_item_slug=match.slug,
        matched_item_name=match.name,
        expiring_soon=match.expiring_soon,
        status="covered_expiring" if match.expiring_soon else "covered",
    )


def _collect_expiring_items(
    covered: list[LarderIngredientMatch],
) -> tuple[list[str], list[str]]:
    """Return sorted expiring item slugs and display names from covered ingredients."""
    expiring_map = {
        entry.matched_item_slug: entry.matched_item_name or entry.matched_item_slug
        for entry in covered
        if entry.expiring_soon and entry.matched_item_slug
    }
    slugs = sorted(expiring_map)
    return slugs, [expiring_map[slug] for slug in slugs]


def _partition_matches(
    matches: list[LarderIngredientMatch],
) -> tuple[list[LarderIngredientMatch], list[str]]:
    """Split ingredient matches into covered entries and missing ingredient names."""
    covered: list[LarderIngredientMatch] = []
    missing: list[str] = []
    for entry in matches:
        if entry.status == "missing":
            missing.append(entry.recipe_ingredient)
        else:
            covered.append(entry)
    return covered, missing


def _meets_fefo_thresholds(
    coverage_pct: float,
    expiring_slugs: list[str],
    min_coverage_pct: float,
    require_expiring: bool,
) -> bool:
    """Check whether a recipe satisfies coverage and expiring-lot requirements."""
    if coverage_pct < min_coverage_pct:
        return False
    return not (require_expiring and not expiring_slugs)


def _evaluate_recipe_fefo(
    recipe: Recipe,
    stock_entries: list[PantryStockEntry],
    *,
    min_coverage_pct: float,
    require_expiring: bool,
) -> LarderFefoRecipeSuggestion | None:
    """Evaluate a single non-subrecipe dish for FEFO stock coverage."""
    if recipe.is_subrecipe or not recipe.ingredients:
        return None
    matches = [_match_recipe_ingredient(ing.name, stock_entries) for ing in recipe.ingredients]
    covered, missing = _partition_matches(matches)
    coverage_pct = round((len(covered) / len(matches)) * 100.0, 2)
    expiring_slugs, expiring_names = _collect_expiring_items(covered)
    if not _meets_fefo_thresholds(coverage_pct, expiring_slugs, min_coverage_pct, require_expiring):
        return None

    return LarderFefoRecipeSuggestion(
        recipe_id=recipe.id,
        recipe_title=recipe.title,
        category=recipe.category,
        total_minutes=recipe.timings.total_minutes,
        coverage_pct=coverage_pct,
        matched_count=len(covered),
        total_ingredients=len(matches),
        expiring_matched_count=len(expiring_slugs),
        expiring_item_slugs=expiring_slugs,
        expiring_items_used=expiring_names,
        missing_ingredients=missing,
        matched_ingredients=matches,
        score=round(coverage_pct + len(expiring_slugs) * 15.0, 2),
    )


def _offline_fefo_response(
    *,
    error: str | None,
    min_coverage_pct: float,
    expiry_hours: int,
    require_expiring: bool,
    total_eligible: int,
) -> LarderFefoSuggestionsResponse:
    """Build degraded empty response when Larder-Ledger cannot be reached."""
    return LarderFefoSuggestionsResponse(
        larder_online=False,
        degraded=True,
        error=error,
        min_coverage_pct=min_coverage_pct,
        expiry_hours=expiry_hours,
        require_expiring=require_expiring,
        total_recipes_evaluated=total_eligible,
        suggestions=[],
    )


def _suggestion_sort_key(cand: LarderFefoRecipeSuggestion) -> tuple[float, int, float, str]:
    """Return deterministic descending FEFO score sort key."""
    return (
        -cand.score,
        -cand.expiring_matched_count,
        -cand.coverage_pct,
        cand.recipe_title.lower(),
    )


def _eligible_recipes(recipes: list[Recipe]) -> list[Recipe]:
    """Return non-subrecipe recipes containing at least one ingredient."""
    result: list[Recipe] = []
    for rec in recipes:
        if not rec.is_subrecipe and rec.ingredients:
            result.append(rec)
    return result


def _rank_fefo_candidates(
    eligible: list[Recipe],
    stock_entries: list[PantryStockEntry],
    min_coverage_pct: float,
    require_expiring: bool,
) -> list[LarderFefoRecipeSuggestion]:
    """Evaluate and sort matching FEFO recipe suggestions deterministically."""
    candidates: list[LarderFefoRecipeSuggestion] = []
    for recipe in eligible:
        ev = _evaluate_recipe_fefo(
            recipe,
            stock_entries,
            min_coverage_pct=min_coverage_pct,
            require_expiring=require_expiring,
        )
        if ev is not None:
            candidates.append(ev)
    candidates.sort(key=_suggestion_sort_key)
    return candidates


def compute_fefo_suggestions(
    recipes: list[Recipe],
    snapshot: LarderStockSnapshot,
    *,
    min_coverage_pct: float = 80.0,
    expiry_hours: int = 48,
    require_expiring: bool = True,
    limit: int = 20,
) -> LarderFefoSuggestionsResponse:
    """Rank recipes matching Larder-Ledger active stock and critical expiring FEFO lots."""
    eligible = _eligible_recipes(recipes)
    if not snapshot.larder_online:
        return _offline_fefo_response(
            error=snapshot.error,
            min_coverage_pct=min_coverage_pct,
            expiry_hours=expiry_hours,
            require_expiring=require_expiring,
            total_eligible=len(eligible),
        )

    expiring_slugs = {lot.item_slug for lot in snapshot.expiring_lots if lot.quantity > _ZERO}
    stock_entries = build_stock_entries(snapshot.items, expiring_slugs, require_positive_stock=True)
    candidates = _rank_fefo_candidates(eligible, stock_entries, min_coverage_pct, require_expiring)
    return LarderFefoSuggestionsResponse(
        larder_online=True,
        degraded=False,
        min_coverage_pct=min_coverage_pct,
        expiry_hours=expiry_hours,
        require_expiring=require_expiring,
        expiring_item_slugs=sorted(entry.slug for entry in stock_entries if entry.expiring_soon),
        available_item_slugs=sorted(entry.slug for entry in stock_entries),
        total_recipes_evaluated=len(eligible),
        suggestions=candidates[:limit],
    )


def get_live_fefo_suggestions(
    recipes: list[Recipe],
    *,
    larder_base_url: str,
    min_coverage_pct: float = 80.0,
    expiry_hours: int = 48,
    require_expiring: bool = True,
    limit: int = 20,
    timeout_seconds: float = 3.0,
    transport: httpx.BaseTransport | None = None,
) -> LarderFefoSuggestionsResponse:
    """Fetch live stock from Larder-Ledger and rank FEFO recipe suggestions."""
    snapshot = fetch_larder_stock_snapshot(
        larder_base_url,
        expiry_hours=expiry_hours,
        timeout_seconds=timeout_seconds,
        transport=transport,
    )
    return compute_fefo_suggestions(
        recipes,
        snapshot,
        min_coverage_pct=min_coverage_pct,
        expiry_hours=expiry_hours,
        require_expiring=require_expiring,
        limit=limit,
    )


def _aggregate_deduction_targets(
    ingredients: list[CookedIngredientItem],
    stock_entries: list[PantryStockEntry],
) -> tuple[dict[str, tuple[PantryStockEntry, str, Decimal]], list[LarderDeductionResult]]:
    """Match exploded ingredients to Larder items and aggregate compatible quantities."""
    targets: dict[str, tuple[PantryStockEntry, str, Decimal]] = {}
    skipped: list[LarderDeductionResult] = []
    for ing in ingredients:
        match = find_best_stock_match(ing.name, stock_entries)
        if match is None:
            skipped.append(
                LarderDeductionResult(
                    ingredient_name=ing.name,
                    status="skipped_unmatched",
                    detail="No matching catalog item in Larder-Ledger",
                )
            )
            continue

        norm_amt, norm_unit = normalize_qty_and_unit(ing.normalized_amount, ing.normalized_unit)
        larder_unit = _to_larder_unit(norm_unit)
        if larder_unit != match.base_unit or norm_amt is None or norm_amt <= 0:
            skipped.append(
                LarderDeductionResult(
                    ingredient_name=ing.name,
                    item_slug=match.slug,
                    base_unit=match.base_unit,
                    status="skipped_unit_mismatch",
                    detail=f"Recipe unit '{larder_unit}' incompatible with Larder '{match.base_unit}'",
                )
            )
            continue

        qty_dec = Decimal(str(norm_amt)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        if qty_dec <= _ZERO:
            continue
        existing = targets.get(match.slug)
        if existing is None:
            targets[match.slug] = (match, ing.name, qty_dec)
        else:
            targets[match.slug] = (match, existing[1], existing[2] + qty_dec)
    return targets, skipped


def deduct_cooked_ingredients_from_larder(
    *,
    event_id: str,
    recipe_title: str,
    servings: float,
    yield_unit: str,
    ingredients: list[CookedIngredientItem],
    larder_base_url: str,
    timeout_seconds: float = 3.0,
    transport: httpx.BaseTransport | None = None,
) -> tuple[bool, list[LarderDeductionResult], bool]:
    """Send idempotent consume commands to Larder-Ledger; return (online, outcomes, all_clean)."""
    online, items, err = fetch_larder_items(
        larder_base_url,
        timeout_seconds=timeout_seconds,
        transport=transport,
    )
    if not online:
        return (
            False,
            [
                LarderDeductionResult(
                    ingredient_name="*",
                    status="skipped_offline",
                    detail=err or "Larder-Ledger unreachable",
                )
            ],
            False,
        )

    stock_entries = build_stock_entries(items, set(), require_positive_stock=False)
    targets, outcomes = _aggregate_deduction_targets(ingredients, stock_entries)
    notes = f"Cooked {recipe_title} ({servings:g} {yield_unit})"
    had_transport_failure = False

    for slug in sorted(targets):
        entry, label_name, total_qty = targets[slug]
        idem_key = f"mise-cook-{event_id}-{slug}"[:120]
        outcome = consume_larder_item(
            larder_base_url,
            item_slug=slug,
            ingredient_name=label_name,
            quantity=total_qty,
            base_unit=entry.base_unit,
            event_id=event_id,
            idempotency_key=idem_key,
            notes=notes,
            timeout_seconds=timeout_seconds,
            transport=transport,
        )
        if outcome.status in {"skipped_offline", "error"}:
            had_transport_failure = True
        outcomes.append(outcome)

    return True, outcomes, not had_transport_failure
