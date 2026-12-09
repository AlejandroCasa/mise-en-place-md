"""Deterministic shopping unit normalization and market aisle classification."""

from __future__ import annotations

import unicodedata

_MASS_TO_GRAMS: dict[str, float] = {
    "kg": 1000.0,
    "g": 1.0,
    "gr": 1.0,
    "gramo": 1.0,
    "gramos": 1.0,
    "mg": 0.001,
}

_VOLUME_TO_ML: dict[str, float] = {
    "l": 1000.0,
    "lt": 1000.0,
    "litro": 1000.0,
    "litros": 1000.0,
    "dl": 100.0,
    "cl": 10.0,
    "ml": 1.0,
}

_COUNT_ALIASES: frozenset[str] = frozenset({"ud", "uds", "unidad", "unidades", "pieza", "piezas"})

MARKET_AISLE_ORDER: tuple[str, ...] = (
    "Carnicería y Charcutería",
    "Pescadería y Marisco",
    "Frutería, Verduras y Setas",
    "Lácteos y Huevos",
    "Panadería y Masas",
    "Bodega, Aceites y Vinagres",
    "Despensa, Especias y Secos",
    "Otros",
)

_AISLE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Carnicería y Charcutería",
        (
            "carrillera",
            "ternera",
            "cerdo",
            "vaca",
            "buey",
            "solomillo",
            "chuleton",
            "t-bone",
            "rabo",
            "cochinillo",
            "cordero",
            "pollo",
            "conejo",
            "pato",
            "magret",
            "perdiz",
            "jamon",
            "morcillo",
            "jarrete",
            "manita",
            "hueso",
            "panceta",
            "tocino",
            "guanciale",
            "chorizo",
            "morcilla",
            "lacon",
            "tuetano",
            "carne",
        ),
    ),
    (
        "Pescadería y Marisco",
        (
            "lubina",
            "rodaballo",
            "bacalao",
            "merluza",
            "salmon",
            "atun",
            "bonito",
            "ventresca",
            "anchoa",
            "antxoa",
            "pulpo",
            "chipiron",
            "calamar",
            "sepia",
            "tinta",
            "bogavante",
            "ostra",
            "almeja",
            "vongole",
            "gamba",
            "langostino",
            "necora",
            "cangrejo",
            "rape",
            "lenguado",
            "dover sole",
            "cabracho",
            "fumet",
            "pescado",
        ),
    ),
    (
        "Lácteos y Huevos",
        (
            "mantequilla",
            "leche",
            "nata",
            "queso",
            "mascarpone",
            "parmigiano",
            "parmesano",
            "pecorino",
            "gruyere",
            "idiazabal",
            "burrata",
            "mozzarella",
            "scamorza",
            "huevo",
            "yema",
            "clara",
            "ghee",
        ),
    ),
    (
        "Panadería y Masas",
        (
            "harina",
            "semola",
            "semolina",
            "pan",
            "brioche",
            "hojaldre",
            "masa madre",
            "savoiardi",
            "bizcocho",
            "panko",
            "crepe",
        ),
    ),
    (
        "Frutería, Verduras y Setas",
        (
            "cebolla",
            "cebolleta",
            "chalota",
            "ajo",
            "tomate",
            "zanahoria",
            "apio",
            "puerro",
            "pimiento",
            "piparra",
            "berenjena",
            "calabacin",
            "alcachofa",
            "esparrago",
            "guisante",
            "haba",
            "patata",
            "judia",
            "garrofo",
            "boletus",
            "porcini",
            "trompeta",
            "champinon",
            "portobello",
            "seta",
            "trufa",
            "limon",
            "lima",
            "naranja",
            "frambuesa",
            "mora",
            "perejil",
            "albahaca",
            "tomillo",
            "romero",
            "cebollino",
            "hinojo",
            "acelga",
            "rabanito",
        ),
    ),
    (
        "Bodega, Aceites y Vinagres",
        (
            "vino",
            "oloroso",
            "pedro ximenez",
            "madeira",
            "marsala",
            "oporto",
            "amontillado",
            "brandy",
            "cognac",
            "conac",
            "pastis",
            "vinagre",
            "aceto",
            "aove",
            "aceite",
            "agua",
        ),
    ),
    (
        "Despensa, Especias y Secos",
        (
            "arroz",
            "pasta",
            "tagliatelle",
            "spaghetti",
            "faba",
            "azucar",
            "melaza",
            "cacao",
            "chocolate",
            "cafe",
            "te negro",
            "sal",
            "pimienta",
            "pimenton",
            "azafran",
            "canela",
            "vainilla",
            "laurel",
            "clavo",
            "nuez moscada",
            "guindilla",
            "mostaza",
            "alcaparra",
            "pepinillo",
            "aceituna",
            "soja",
            "worcestershire",
            "concentrado",
            "passata",
            "datil",
            "pinon",
            "caldo",
            "impulsor",
            "bicarbonato",
        ),
    ),
)


_UNIT_SCALE: dict[str, tuple[str, float]] = {
    **{alias: ("ud", 1.0) for alias in _COUNT_ALIASES},
    **{unit: ("g", factor) for unit, factor in _MASS_TO_GRAMS.items()},
    **{unit: ("ml", factor) for unit, factor in _VOLUME_TO_ML.items()},
}
_LARGE_UNIT_TARGETS: dict[str, str] = {"g": "kg", "ml": "l"}


def _fold(value: str) -> str:
    """Fold accents and lowercase text for deterministic classification."""
    normalized = unicodedata.normalize("NFKD", value or "")
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()


def normalize_qty_and_unit(amount: float | None, unit: str) -> tuple[float | None, str]:
    """Normalize mass (g/kg/mg -> g), volume (ml/cl/dl/l -> ml), and count units."""
    clean_unit = (unit or "").strip().lower() or "ud"
    canonical, factor = _UNIT_SCALE.get(clean_unit, (clean_unit, 1.0))
    scaled = None if amount is None else float(amount) * factor
    return scaled, canonical


def format_display_qty(amount: float | None, unit: str) -> tuple[float | None, str]:
    """Convert large gram/ml totals cleanly to kg/l when >= 1000."""
    if amount is None:
        return None, unit
    target = _LARGE_UNIT_TARGETS.get(unit)
    if target and amount >= 1000.0:
        return round(amount / 1000.0, 2), target
    return round(amount, 2), unit


def classify_market_aisle(ingredient_name: str) -> str:
    """Assign an ingredient deterministically to its canonical Spanish market aisle."""
    folded = _fold(ingredient_name)
    for aisle, keywords in _AISLE_KEYWORDS:
        if any(kw in folded for kw in keywords):
            return aisle
    return "Otros"
