"""Deterministic EU-14 allergen inference across sub-recipe DAGs and substitution guide."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.models import (
    AllergenCode,
    AllergenOverrides,
    IngredientSubstitution,
    Recipe,
    RecipeAllergen,
)


@dataclass(frozen=True)
class AllergenDefinition:
    """Canonical EU Regulation 1169/2011 Annex II allergen metadata."""

    code: AllergenCode
    label: str
    short_code: str
    aliases: tuple[str, ...]
    patterns: tuple[re.Pattern[str], ...]
    negations: tuple[re.Pattern[str], ...] = ()


def _fold(text: str) -> str:
    """Normalize text to lowercase ASCII without diacritics for deterministic matching."""
    normalized = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()


def _wb(*terms: str) -> tuple[re.Pattern[str], ...]:
    """Compile word-bounded case-insensitive regexes for folded terms."""
    return tuple(re.compile(rf"\b{term}\b") for term in terms)


EU_14_ALLERGENS: tuple[AllergenDefinition, ...] = (
    AllergenDefinition(
        code="gluten",
        label="Cereales con gluten",
        short_code="GLU",
        aliases=("gluten", "trigo", "cereales", "wheat"),
        patterns=_wb(
            r"trigo",
            r"harina panadera",
            r"harina floja",
            r"harina de fuerza",
            r"harina italiana",
            r"harina tipo 00",
            r"centeno",
            r"cebada",
            r"avena",
            r"espelta",
            r"kamut",
            r"semola",
            r"semolina",
            r"pan",
            r"pan rallado",
            r"panko",
            r"brioche",
            r"baguette",
            r"telera",
            r"candeal",
            r"hojaldre",
            r"masa madre",
            r"pasta fresca",
            r"tagliatelle",
            r"spaghetti",
            r"pappardelle",
            r"lasagna",
            r"macarron(?:es)?",
            r"savoiardi",
            r"bizcocho(?:s)?",
            r"crepes?",
            r"cuscus",
            r"bulgur",
            r"seitan",
            r"cerveza",
            r"malta",
        ),
        negations=_wb(
            r"sin gluten",
            r"gluten free",
            r"harina de arroz",
            r"harina de maiz",
            r"harina de garbanzo",
            r"harina de almendra",
        ),
    ),
    AllergenDefinition(
        code="crustaceans",
        label="Crustáceos",
        short_code="CRU",
        aliases=("crustaceans", "crustaceos", "crustaceo", "marisco"),
        patterns=_wb(
            r"bogavante",
            r"langosta",
            r"gamba(?:s)?",
            r"langostino(?:s)?",
            r"cigala(?:s)?",
            r"necora(?:s)?",
            r"cangrejo(?:s)?",
            r"carabinero(?:s)?",
            r"camaron(?:es)?",
            r"galera(?:s)?",
            r"centollo",
            r"buey de mar",
            r"percebe(?:s)?",
            r"crustaceo(?:s)?",
        ),
    ),
    AllergenDefinition(
        code="eggs",
        label="Huevos",
        short_code="HUE",
        aliases=("eggs", "huevo", "huevos", "yema"),
        patterns=_wb(
            r"huevo(?:s)?",
            r"yema(?:s)?",
            r"clara(?:s)?",
            r"mayonesa",
            r"alioli tradicional",
            r"sabayon",
            r"merengue",
            r"savoiardi",
            r"brioche",
            r"crepes?",
            r"pasta al huevo",
        ),
        negations=_wb(r"sin huevo", r"egg free"),
    ),
    AllergenDefinition(
        code="fish",
        label="Pescado",
        short_code="PES",
        aliases=("fish", "pescado", "pescados"),
        patterns=_wb(
            r"pescado(?:s)?",
            r"lubina",
            r"rodaballo",
            r"merluza",
            r"bacalao",
            r"salmon",
            r"atun",
            r"bonito",
            r"ventresca",
            r"anchoa(?:s)?",
            r"antxoa(?:s)?",
            r"boqueron(?:es)?",
            r"rape",
            r"lenguado",
            r"dover sole",
            r"cabracho",
            r"rascasse",
            r"salmonete(?:s)?",
            r"sardina(?:s)?",
            r"trucha",
            r"dorada",
            r"corvina",
            r"morralla",
            r"fumet",
            r"dashi",
            r"espinas",
            r"worcestershire",
            r"perrins",
        ),
    ),
    AllergenDefinition(
        code="peanuts",
        label="Cacahuetes",
        short_code="CAC",
        aliases=("peanuts", "cacahuete", "cacahuetes", "mani"),
        patterns=_wb(r"cacahuete(?:s)?", r"mani", r"peanut(?:s)?"),
    ),
    AllergenDefinition(
        code="soybeans",
        label="Soja",
        short_code="SOJ",
        aliases=("soybeans", "soja", "soy"),
        patterns=_wb(
            r"soja",
            r"salsa de soja",
            r"tamari",
            r"tofu",
            r"miso",
            r"tempeh",
            r"edamame",
            r"lecitina de soja",
        ),
        negations=_wb(r"sin soja", r"soy free"),
    ),
    AllergenDefinition(
        code="milk",
        label="Lácteos",
        short_code="LAC",
        aliases=("milk", "lacteos", "lacteo", "lactosa", "leche", "dairy"),
        patterns=_wb(
            r"leche",
            r"mantequilla",
            r"nata",
            r"crema de leche",
            r"queso(?:s)?",
            r"mascarpone",
            r"parmigiano",
            r"parmesano",
            r"pecorino",
            r"gruyere",
            r"idiazabal",
            r"burrata",
            r"mozzarella",
            r"scamorza",
            r"stracciatella",
            r"ricotta",
            r"brie",
            r"comte",
            r"stilton",
            r"cheddar",
            r"beurre",
            r"ghee",
            r"yogur(?:t)?",
            r"kefir",
            r"suero lacteo",
            r"lacteo(?:s)?",
            r"lactosa",
            r"bechamel",
            r"brioche",
            r"hojaldre",
            r"crepes?",
        ),
        negations=_wb(
            r"sin lactosa",
            r"leche de coco",
            r"leche de almendra(?:s)?",
            r"leche de avena",
            r"leche de arroz",
            r"mantequilla vegana",
            r"margarina vegetal",
        ),
    ),
    AllergenDefinition(
        code="nuts",
        label="Frutos de cáscara",
        short_code="FRU",
        aliases=("nuts", "frutos de cascara", "frutos secos", "tree_nuts"),
        patterns=_wb(
            r"almendra(?:s)?",
            r"avellana(?:s)?",
            r"nueces",
            r"nuez(?!\s+moscada)",
            r"anacardo(?:s)?",
            r"pistacho(?:s)?",
            r"pacana(?:s)?",
            r"macadamia",
            r"nuez de brasil",
            r"praline",
            r"mazapan",
            r"amaretto",
        ),
    ),
    AllergenDefinition(
        code="celery",
        label="Apio",
        short_code="API",
        aliases=("celery", "apio"),
        patterns=_wb(r"apio", r"apionabo", r"sal de apio"),
    ),
    AllergenDefinition(
        code="mustard",
        label="Mostaza",
        short_code="MOS",
        aliases=("mustard", "mostaza"),
        patterns=_wb(r"mostaza", r"dijon"),
    ),
    AllergenDefinition(
        code="sesame",
        label="Sésamo",
        short_code="SES",
        aliases=("sesame", "sesamo", "ajonjoli", "tahini"),
        patterns=_wb(r"sesamo", r"ajonjoli", r"tahini", r"tahina"),
    ),
    AllergenDefinition(
        code="sulphites",
        label="Sulfitos",
        short_code="SUL",
        aliases=("sulphites", "sulfites", "sulfitos", "sulfito"),
        patterns=_wb(
            r"vino(?:s)?",
            r"oloroso",
            r"vino rancio",
            r"pedro ximenez",
            r"amontillado",
            r"madeira",
            r"marsala",
            r"oporto",
            r"txakoli",
            r"pinot noir",
            r"chardonnay",
            r"ribera del duero",
            r"cava",
            r"champan",
            r"vinagre",
            r"aceto balsamico",
            r"piparra(?:s)?",
            r"brandy",
            r"conac",
            r"cognac",
            r"sulfito(?:s)?",
            r"worcestershire",
        ),
        negations=_wb(r"sin sulfitos"),
    ),
    AllergenDefinition(
        code="lupin",
        label="Altramuces",
        short_code="ALT",
        aliases=("lupin", "altramuces", "altramuz", "lupino"),
        patterns=_wb(r"altramuz", r"altramuces", r"lupino"),
    ),
    AllergenDefinition(
        code="molluscs",
        label="Moluscos",
        short_code="MOL",
        aliases=("molluscs", "mollusks", "moluscos", "molusco"),
        patterns=_wb(
            r"ostra(?:s)?",
            r"ostrea",
            r"mejillon(?:es)?",
            r"almeja(?:s)?",
            r"vongole",
            r"pulpo",
            r"octopus",
            r"chipiron(?:es)?",
            r"calamar(?:es)?",
            r"sepia",
            r"tinta natural de calamar",
            r"vieira(?:s)?",
            r"zamburina(?:s)?",
            r"navaja(?:s)?",
            r"berberecho(?:s)?",
            r"caracol(?:es)?",
            r"molusco(?:s)?",
        ),
    ),
)

ALLERGEN_BY_CODE: dict[AllergenCode, AllergenDefinition] = {
    item.code: item for item in EU_14_ALLERGENS
}
ALLERGEN_ORDER: dict[AllergenCode, int] = {
    item.code: idx for idx, item in enumerate(EU_14_ALLERGENS)
}
_ALIAS_MAP: dict[str, AllergenCode] = {
    _fold(alias): item.code
    for item in EU_14_ALLERGENS
    for alias in (item.code, item.short_code, *item.aliases)
}


def normalize_allergen_code(raw: str) -> AllergenCode | None:
    """Resolve a raw EU-14 allergen code or Spanish alias into a canonical AllergenCode."""
    cleaned = _fold(raw).strip().replace("-", " ").replace("_", " ")
    return _ALIAS_MAP.get(cleaned)


def parse_exclude_allergens(raw: str | None) -> set[AllergenCode]:
    """Parse comma-separated exclude_allergen query string into canonical AllergenCodes."""
    if not raw:
        return set()
    codes: set[AllergenCode] = set()
    for part in raw.split(","):
        code = normalize_allergen_code(part)
        if code is not None:
            codes.add(code)
    return codes


def _strip_optional_clause(notes: str) -> str:
    """Trim substitution/optional parenthetical clauses from ingredient notes."""
    folded = _fold(notes)
    for marker in ("sustituible", "opcional", "alternativa"):
        idx = folded.find(marker)
        if idx >= 0:
            folded = folded[:idx]
    return folded.strip()


def _matches_allergen_def(defn: AllergenDefinition, text: str) -> bool:
    """Check whether folded ingredient text matches allergen patterns without negation."""
    if not text:
        return False
    if any(neg.search(text) for neg in defn.negations):
        return False
    return any(pat.search(text) for pat in defn.patterns)


def infer_ingredient_allergens(name: str, notes: str = "") -> list[AllergenCode]:
    """Infer EU-14 allergen codes triggered by a single ingredient name and culinary notes."""
    folded_name = _fold(name)
    folded_notes = _strip_optional_clause(notes)
    hits: list[AllergenCode] = []
    for defn in EU_14_ALLERGENS:
        if _matches_allergen_def(defn, folded_name) or _matches_allergen_def(defn, folded_notes):
            hits.append(defn.code)
    return hits


@dataclass(frozen=True)
class _SubstitutionRule:
    allergen: AllergenCode
    keywords: tuple[str, ...]
    substitute: str
    ratio: str
    notes: str


_SUBSTITUTION_RULES: tuple[_SubstitutionRule, ...] = (
    _SubstitutionRule(
        "milk",
        ("mantequilla", "beurre", "ghee"),
        "AOVE suave o margarina técnica vegetal sin lácteos",
        "80% en peso (AOVE) o 1:1 (bloque vegetal)",
        "En emulsiones o hojaldres usar bloque graso anhidro frío a 4 °C.",
    ),
    _SubstitutionRule(
        "milk",
        ("nata", "crema"),
        "Crema culinaria de avena sin gluten o leche de coco densa",
        "1:1 en volumen",
        "Mantiene textura nappante en reducciones sin aportar acidez láctica.",
    ),
    _SubstitutionRule(
        "milk",
        ("mascarpone", "queso crema"),
        "Queso crema vegetal fermentado de anacardo/almendra o tofu sedoso batido",
        "1:1 en peso (escurrido)",
        "Verificar ausencia de frutos secos si hay alergia cruzada.",
    ),
    _SubstitutionRule(
        "milk",
        (
            "parmigiano",
            "parmesano",
            "pecorino",
            "queso",
            "gruyere",
            "idiazabal",
            "burrata",
            "mozzarella",
        ),
        "Levadura nutricional + pasta de almendra curada o queso vegetal madurado",
        "70% sustituto + 5% miso blanco (umami)",
        "Reproduce profundidad umami y salinidad sin caseína ni lactosa.",
    ),
    _SubstitutionRule(
        "milk",
        ("leche",),
        "Bebida vegetal sin azúcares añadidos (arroz o avena certificada sin gluten)",
        "1:1 en volumen",
        "Evita quemado de lactosa en reducciones o caramelizaciones.",
    ),
    _SubstitutionRule(
        "gluten",
        ("harina", "semola", "semolina"),
        "Mix de harina de arroz (70%) + almidón de patata/maíz (30%) + 0.3% goma xantana",
        "1:1 en peso (100% en fórmula panadera)",
        "Aumentar hidratación un 5-8% para compensar ausencia de red de gluten.",
    ),
    _SubstitutionRule(
        "gluten",
        ("panko", "pan rallado", "pan"),
        "Pan rallado sin gluten de maíz/arroz o copos de patata deshidratados",
        "1:1 en peso",
        "Mantiene crujiente dorado en fritura a 175-180 °C.",
    ),
    _SubstitutionRule(
        "gluten",
        ("tagliatelle", "spaghetti", "pappardelle", "pasta", "lasagna"),
        "Pasta fresca o seca 100% sémola de maíz/arroz integral",
        "1:1 en peso seco",
        "Reducir cocción 1-2 min y usar agua de cocción con almidón de arroz para mantecar.",
    ),
    _SubstitutionRule(
        "gluten",
        ("hojaldre", "savoiardi", "bizcocho", "crepe"),
        "Masa sin gluten de trigo sarraceno / almidón de tapioca y mantequilla o grasa vegetal",
        "1:1 en peso",
        "Manipular fría (4 °C) para preservar laminado sin elasticidad de gluten.",
    ),
    _SubstitutionRule(
        "eggs",
        ("yema", "huevo", "clara"),
        "Aquafaba reducida (emulsiones/merengue) o lecitina de girasol + almidón de maíz",
        "45 ml aquafaba = 1 huevo (30 ml por clara)",
        "Para ligados térmicos no superar 82 °C y emulsionar en túrmix.",
    ),
    _SubstitutionRule(
        "fish",
        ("fumet", "dashi", "pescado", "anchoa", "antxoa", "worcestershire"),
        "Dashi vegetal de alga kombu + shiitake deshidratado + salsa tamari sin anchoa",
        "1:1 en volumen (infusión a 65 °C)",
        "Aporta glutamato marino y profundidad umami sin proteína piscícola.",
    ),
    _SubstitutionRule(
        "crustaceans",
        ("bogavante", "gamba", "langostino", "necora", "cangrejo"),
        "Setas maitake/portobello selladas + caldo tostado de alga nori y tomate concentrado",
        "1:1 en guarnición o caldo concentrado",
        "Caramelizar a fuego alto para replicar notas dulces de crustáceo.",
    ),
    _SubstitutionRule(
        "molluscs",
        ("pulpo", "calamar", "chipiron", "sepia", "almeja", "ostra"),
        "Pleurotus eryngii (seta de cardo) marcada en sartén o algas codium/lechuga de mar",
        "1:1 en peso limpio",
        "Textura firme y salinidad marina sin moluscos.",
    ),
    _SubstitutionRule(
        "sulphites",
        (
            "vino",
            "oloroso",
            "madeira",
            "marsala",
            "pedro ximenez",
            "brandy",
            "vinagre",
            "aceto",
            "piparra",
        ),
        "Verjus sin sulfitos, reducción de zumo de uva + vinagre de manzana ecológico sin sulfitos",
        "1:1 en desglasado (reducir 50%)",
        "Conserva acidez tartárica y aroma afrutado con 0 ppm de sulfitos añadidos.",
    ),
    _SubstitutionRule(
        "soybeans",
        ("soja", "tamari", "miso"),
        "Coconut aminos fermentados o caldo concentrado de garbanzo/setas salado",
        "1:1 en volumen",
        "Mantiene perfil salino y oscuro sin proteína de soja.",
    ),
    _SubstitutionRule(
        "celery",
        ("apio", "apionabo"),
        "Bulbo de hinojo fresco + tallo de acelga o perejil",
        "1:1 en peso para mirepoix",
        "Aporta frescor aromático y dulzor vegetal equivalente en fondos.",
    ),
    _SubstitutionRule(
        "mustard",
        ("mostaza", "dijon"),
        "Rábano picante rallado + vinagre de manzana + pizca de cúrcuma",
        "1:1 en peso",
        "Emulsiona vinagretas y aporta pungencia sin semilla de mostaza.",
    ),
    _SubstitutionRule(
        "nuts",
        ("almendra", "avellana", "nuez", "nueces", "pistacho", "amaretto"),
        "Pipas de girasol o calabaza tostadas (o esencia natural sin fruto seco)",
        "1:1 en peso tostado",
        "Aporta crocancia y aceite graso tostado sin frutos de cáscara.",
    ),
    _SubstitutionRule(
        "sesame",
        ("sesamo", "ajonjoli", "tahini"),
        "Crema de semillas de girasol tostadas (sunbutter) + aceite de oliva suave",
        "1:1 en peso",
        "Textura cremosa equivalente para emulsiones y acabados.",
    ),
    _SubstitutionRule(
        "peanuts",
        ("cacahuete", "mani"),
        "Mantequilla de semillas de girasol tostadas o chufa molida",
        "1:1 en peso",
        "Perfil graso tostado seguro sin leguminosa de cacahuete.",
    ),
    _SubstitutionRule(
        "lupin",
        ("altramuz", "lupino"),
        "Harina de garbanzo tostada o harina de arroz",
        "1:1 en peso",
        "Ligante proteico alternativo sin altramuces.",
    ),
)

_FALLBACK_SUB_BY_ALLERGEN: dict[AllergenCode, tuple[str, str, str]] = {
    "gluten": (
        "Almidón de maíz o arroz certificado sin gluten",
        "1:1 en peso",
        "Ajustar hidratación o tiempo de ligado térmico.",
    ),
    "crustaceans": (
        "Seta de cardo sellada + caldo de alga nori",
        "1:1 en peso",
        "Aporta textura elástica y notas yodadas marinas.",
    ),
    "eggs": (
        "Aquafaba reducida o fécula de patata",
        "45 ml aquafaba / ud",
        "Montar o emulsionar en frío antes de templar.",
    ),
    "fish": (
        "Caldo dashi de kombu + shiitake",
        "1:1 en volumen",
        "Infusionar sin hervir para evitar amargor.",
    ),
    "peanuts": (
        "Semillas de girasol tostadas",
        "1:1 en peso",
        "Tostar en seco a 160 °C para intensificar aroma.",
    ),
    "soybeans": (
        "Coconut aminos o reducción de caldo de setas",
        "1:1 en volumen",
        "Ajustar punto final de sal.",
    ),
    "milk": (
        "Aceite de oliva virgen extra o emulsión vegetal neutra",
        "80% grasa o 1:1",
        "Emulsionar fuera del fuego a 60 °C.",
    ),
    "nuts": (
        "Semillas de calabaza o girasol tostadas",
        "1:1 en peso",
        "Mantiene textura crujiente y aporte lipídico.",
    ),
    "celery": (
        "Hinojo fresco y tallo de perejil en brunoise",
        "1:1 en peso",
        "Pochar suavemente en mirepoix.",
    ),
    "mustard": (
        "Rábano picante suave o cúrcuma + vinagre",
        "1:1 en peso",
        "Emulsionar en frío.",
    ),
    "sesame": (
        "Semillas de amapola o girasol tostadas",
        "1:1 en peso",
        "Aporta aroma tostado y acabado crujiente.",
    ),
    "sulphites": (
        "Verjus sin sulfitos o caldo reducido con cítrico",
        "1:1 en volumen",
        "Desglasar a fuego medio conservando acidez.",
    ),
    "lupin": (
        "Harina de garbanzo o guisante",
        "1:1 en peso",
        "Tamizar antes de hidratar.",
    ),
    "molluscs": (
        "Pleurotus laminado + agua de mar o salicornia",
        "1:1 en peso",
        "Saltear a fuego vivo para caramelizar bordes.",
    ),
}


def find_substitution_for_ingredient(
    ingredient_name: str,
    allergen_code: AllergenCode,
    *,
    source_recipe: str = "",
) -> IngredientSubstitution:
    """Return a validated culinary substitution for a single allergenic ingredient."""
    folded = _fold(ingredient_name)
    defn = ALLERGEN_BY_CODE[allergen_code]
    for rule in _SUBSTITUTION_RULES:
        if rule.allergen == allergen_code and any(kw in folded for kw in rule.keywords):
            return IngredientSubstitution(
                ingredient_name=ingredient_name,
                allergen_code=allergen_code,
                allergen_label=defn.label,
                substitute=rule.substitute,
                ratio=rule.ratio,
                notes=rule.notes,
                source_recipe=source_recipe,
            )
    fb_sub, fb_ratio, fb_notes = _FALLBACK_SUB_BY_ALLERGEN[allergen_code]
    return IngredientSubstitution(
        ingredient_name=ingredient_name,
        allergen_code=allergen_code,
        allergen_label=defn.label,
        substitute=fb_sub,
        ratio=fb_ratio,
        notes=fb_notes,
        source_recipe=source_recipe,
    )


def _record_ingredient_evidence(
    recipe: Recipe,
    *,
    is_root: bool,
    direct_ings: dict[AllergenCode, list[str]],
    sub_sources: dict[AllergenCode, list[str]],
    sub_ings: dict[AllergenCode, list[str]],
    substitutions_out: list[IngredientSubstitution],
    seen_subs: set[tuple[str, AllergenCode]],
) -> None:
    """Collect allergen matches and validated substitutions for one recipe's ingredients."""
    recipe_label = recipe.title or recipe.id
    for ing in recipe.ingredients:
        for code in infer_ingredient_allergens(ing.name, ing.notes):
            if is_root:
                direct_ings.setdefault(code, []).append(ing.name)
            else:
                sub_sources.setdefault(code, []).append(recipe_label)
                sub_ings.setdefault(code, []).append(ing.name)
            sub_key = (ing.name.strip().lower(), code)
            if sub_key not in seen_subs:
                seen_subs.add(sub_key)
                substitutions_out.append(
                    find_substitution_for_ingredient(ing.name, code, source_recipe=recipe_label)
                )


def _collect_dag_allergen_evidence(
    recipe: Recipe,
    recipes_by_slug: dict[str, Recipe],
    *,
    is_root: bool,
    visited: set[str],
    direct_ings: dict[AllergenCode, list[str]],
    sub_sources: dict[AllergenCode, list[str]],
    sub_ings: dict[AllergenCode, list[str]],
    substitutions_out: list[IngredientSubstitution],
    seen_subs: set[tuple[str, AllergenCode]],
) -> None:
    """Traverse recipe and sub-recipe DAG collecting allergen evidence without cycles."""
    node_key = recipe.id or f"__anon_{id(recipe)}"
    if node_key in visited:
        return
    visited.add(node_key)

    _record_ingredient_evidence(
        recipe,
        is_root=is_root,
        direct_ings=direct_ings,
        sub_sources=sub_sources,
        sub_ings=sub_ings,
        substitutions_out=substitutions_out,
        seen_subs=seen_subs,
    )

    for sr in recipe.subrecipes:
        child = recipes_by_slug.get(sr.recipe_id)
        if child is not None:
            _collect_dag_allergen_evidence(
                child,
                recipes_by_slug,
                is_root=False,
                visited=visited,
                direct_ings=direct_ings,
                sub_sources=sub_sources,
                sub_ings=sub_ings,
                substitutions_out=substitutions_out,
                seen_subs=seen_subs,
            )


def _merge_yaml_subrecipe_hints(
    recipe: Recipe,
    excluded: set[AllergenCode],
    sub_sources: dict[AllergenCode, list[str]],
    sub_ings: dict[AllergenCode, list[str]],
) -> None:
    """Preserve serialized sub-recipe allergen evidence when no DAG map is available."""
    if not recipe.subrecipes:
        return
    for existing in recipe.allergens:
        if existing.source != "subrecipe" or existing.code in excluded:
            continue
        sub_sources.setdefault(existing.code, []).extend(existing.subrecipes)
        sub_ings.setdefault(existing.code, []).extend(existing.ingredients)


def _build_allergen_entry(
    code: AllergenCode,
    direct_names: list[str],
    sub_names: list[str],
    sub_ing_names: list[str],
    is_manual_include: bool,
) -> RecipeAllergen:
    """Construct a sorted, deduplicated RecipeAllergen entry."""
    defn = ALLERGEN_BY_CODE[code]
    has_direct = bool(direct_names)
    has_sub = bool(sub_names)
    source: str
    if has_direct:
        source = "direct"
    elif has_sub:
        source = "subrecipe"
    else:
        source = "manual"
    if is_manual_include and not has_direct and not has_sub:
        source = "manual"

    combined_ings = list(dict.fromkeys([*direct_names, *sub_ing_names]))
    combined_subs = list(dict.fromkeys(sub_names))
    return RecipeAllergen(
        code=code,
        label=defn.label,
        short_code=defn.short_code,
        source=source,  # type: ignore[arg-type]
        ingredients=combined_ings,
        subrecipes=combined_subs,
    )


def compute_recipe_allergens_and_substitutions(
    recipe: Recipe,
    recipes_by_slug: dict[str, Recipe] | None = None,
) -> tuple[list[RecipeAllergen], list[IngredientSubstitution]]:
    """Compute recursive DAG EU-14 allergens (respecting overrides) and substitution guide."""
    overrides: AllergenOverrides = recipe.allergen_overrides or AllergenOverrides()
    excluded = set(overrides.exclude)
    included = set(overrides.include)

    direct_ings: dict[AllergenCode, list[str]] = {}
    sub_sources: dict[AllergenCode, list[str]] = {}
    sub_ings: dict[AllergenCode, list[str]] = {}
    raw_substitutions: list[IngredientSubstitution] = []
    seen_subs: set[tuple[str, AllergenCode]] = set()

    lookup = recipes_by_slug if recipes_by_slug is not None else {}
    _collect_dag_allergen_evidence(
        recipe,
        lookup,
        is_root=True,
        visited=set(),
        direct_ings=direct_ings,
        sub_sources=sub_sources,
        sub_ings=sub_ings,
        substitutions_out=raw_substitutions,
        seen_subs=seen_subs,
    )
    if recipes_by_slug is None:
        _merge_yaml_subrecipe_hints(recipe, excluded, sub_sources, sub_ings)

    inferred_codes = set(direct_ings.keys()) | set(sub_sources.keys())
    effective_codes = (inferred_codes - excluded) | included
    ordered_codes = sorted(effective_codes, key=lambda c: ALLERGEN_ORDER[c])

    allergens = [
        _build_allergen_entry(
            code,
            direct_ings.get(code, []),
            sub_sources.get(code, []),
            sub_ings.get(code, []),
            code in included,
        )
        for code in ordered_codes
    ]
    substitutions = [sub for sub in raw_substitutions if sub.allergen_code in effective_codes]
    return allergens, substitutions


def enrich_recipe_allergens(
    recipe: Recipe,
    recipes_by_slug: dict[str, Recipe] | None = None,
) -> Recipe:
    """Return recipe populated with deterministic EU-14 allergens and substitution guide."""
    allergens, substitutions = compute_recipe_allergens_and_substitutions(
        recipe,
        recipes_by_slug=recipes_by_slug,
    )
    return recipe.model_copy(
        update={
            "allergens": allergens,
            "substitutions": substitutions,
        }
    )


def aggregate_menu_allergens(
    recipes: list[Recipe],
    recipes_by_slug: dict[str, Recipe] | None = None,
) -> list[RecipeAllergen]:
    """Aggregate unique EU-14 allergens across multiple menu courses."""
    by_code: dict[AllergenCode, RecipeAllergen] = {}
    for recipe in recipes:
        resolved = enrich_recipe_allergens(recipe, recipes_by_slug=recipes_by_slug)
        for item in resolved.allergens:
            prev = by_code.get(item.code)
            if prev is None:
                by_code[item.code] = item.model_copy(deep=True)
                continue
            merged_ings = list(dict.fromkeys([*prev.ingredients, *item.ingredients]))
            merged_subs = list(dict.fromkeys([*prev.subrecipes, *item.subrecipes]))
            source = "direct" if "direct" in (prev.source, item.source) else prev.source
            by_code[item.code] = prev.model_copy(
                update={
                    "source": source,
                    "ingredients": merged_ings,
                    "subrecipes": merged_subs,
                }
            )
    return [by_code[c] for c in sorted(by_code.keys(), key=lambda c: ALLERGEN_ORDER[c])]
