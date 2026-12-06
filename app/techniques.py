"""Canonical culinary techniques catalog and deterministic normalizer."""

from __future__ import annotations

import unicodedata

CANONICAL_TECHNIQUES: tuple[str, ...] = (
    "Sous-vide / Baja temperatura",
    "Cocción lenta (Slow Cooker)",
    "Braseado / Estofado",
    "Confitado",
    "Sellado / Maillard",
    "Asado / Horno",
    "Brasa / Parrilla",
    "Salteado / Wok",
    "Fritura",
    "Escalfado / Baño María",
    "Vapor / Blanqueado",
    "Hervor suave / Extracción",
    "Reducción / Glaseado",
    "Desglasado",
    "Emulsión",
    "Clarificado / Decantación",
    "Infusión / Maceración",
    "Marinado / Curado",
    "Fermentación / Masa madre",
    "Autólisis / Amasado",
    "Ahumado",
    "Caramelizado / Soplete",
    "Mantecado / Ligado",
    "Nacrado / Sofrito",
    "Corte de precisión",
    "Choque térmico / Reposo",
)

_CANONICAL_INDEX: dict[str, str] = {t.lower(): t for t in CANONICAL_TECHNIQUES}

# Ordered keyword rules to map legacy free-text technique sentences to canonical labels.
_NORMALIZATION_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Sous-vide / Baja temperatura",
        ("sous-vide", "sous vide", "baja temperatura", "roner", "63°c", "63 °c"),
    ),
    ("Cocción lenta (Slow Cooker)", ("slow cooker", "slowcooker", "coccion lenta", "olla lenta")),
    ("Braseado / Estofado", ("braseado", "estofado", "ragu", "guiso", "cocotte")),
    ("Confitado", ("confitado", "confitar")),
    (
        "Sellado / Maillard",
        (
            "maillard",
            "sellado",
            "marcado",
            "tostado",
            "plancha",
            "acero mineral",
            "tataki",
            "volteo",
            "punto rosado",
            "sarten fria",
        ),
    ),
    (
        "Asado / Horno",
        ("asado", "horneado", "horno", "conveccion", "gratinado", "salamandra", "sonda"),
    ),
    (
        "Brasa / Parrilla",
        ("brasa", "parrilla", "besuguera", "llama directa", "doble zona", "hueso en t"),
    ),
    ("Salteado / Wok", ("salteado", "wok", "refrito", "guarnicion")),
    ("Fritura", ("fritura", "rebozado", "empanado", "pastella", "freir")),
    (
        "Escalfado / Baño María",
        ("bano maria", "escalfado", "mollet", "coagulacion", "sabayon", "pate a bombe"),
    ),
    ("Vapor / Blanqueado", ("blanqueado", "vapor", "escaldado")),
    (
        "Hervor suave / Extracción",
        (
            "hervor",
            "extraccion",
            "asustado",
            "caldo",
            "fondo",
            "veloute",
            "remojo",
            "coccion escalonada",
        ),
    ),
    (
        "Reducción / Glaseado",
        ("reduccion", "reducida", "glaseado", "deshidratacion", "toffee", "gastrique"),
    ),
    ("Desglasado", ("desglasado", "sfumatura", "flambear")),
    (
        "Emulsión",
        (
            "emulsion",
            "pil-pil",
            "pil pil",
            "creaming",
            "aliño",
            "alino",
            "beurre noisette",
            "roux",
            "equilibrio organoleptico",
        ),
    ),
    (
        "Clarificado / Decantación",
        ("clarificado", "decantacion", "desgrasado", "desespumado", "tamizado", "chino"),
    ),
    ("Infusión / Maceración", ("infusion", "maceracion", "imbibicion", "empapado")),
    (
        "Marinado / Curado",
        ("marinado", "curado", "desalado", "osmotico", "purgado", "salmuera", "maduracion"),
    ),
    ("Fermentación / Masa madre", ("fermentacion", "masa madre", "prefermento", "levadura")),
    (
        "Autólisis / Amasado",
        (
            "autolisis",
            "amasado",
            "pliegues",
            "coil",
            "sfoglia",
            "pasta fresca",
            "cilindrado",
            "formado",
        ),
    ),
    ("Ahumado", ("ahumado", "humo")),
    ("Caramelizado / Soplete", ("caramelizado", "caramelizacion", "soplete", "vitrificado")),
    (
        "Mantecado / Ligado",
        ("mantecado", "mantecatura", "ligado", "colageno", "risotto", "all'onda"),
    ),
    ("Nacrado / Sofrito", ("nacrado", "sofrito", "tostatura", "piperade", "duxelles")),
    (
        "Corte de precisión",
        (
            "brunoise",
            "corte",
            "torneado",
            "desespinado",
            "cuadrillado",
            "apertura",
            "bridado",
            "tagliatelle",
            "gremolata",
        ),
    ),
    (
        "Choque térmico / Reposo",
        (
            "choque termico",
            "reposo",
            "atemperado",
            "oreado",
            "congelacion",
            "cadena de frio",
            "hielo",
            "isotermico",
            "en camara",
            "enfriado",
        ),
    ),
)


def _strip_accents(value: str) -> str:
    """Return lowercase ASCII-folded text for accent-insensitive keyword matching."""
    normalized = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()


def normalize_technique_list(raw_techniques: list[str]) -> list[str]:
    """Map free-text technique labels to canonical taxonomy entries (preserving order, deduped)."""
    matched: list[str] = []
    seen: set[str] = set()

    for raw in raw_techniques:
        text = raw.strip()
        if not text:
            continue

        exact = _CANONICAL_INDEX.get(text.lower())
        if exact is not None:
            if exact not in seen:
                seen.add(exact)
                matched.append(exact)
            continue

        folded = _strip_accents(text)
        hit_any = False
        for canonical, keywords in _NORMALIZATION_RULES:
            if any(kw in folded for kw in keywords):
                if canonical not in seen:
                    seen.add(canonical)
                    matched.append(canonical)
                hit_any = True

        if not hit_any and text not in seen:
            seen.add(text)
            matched.append(text)

    # Sort canonical entries in catalog order first, then any remaining custom entries
    order_map = {name: idx for idx, name in enumerate(CANONICAL_TECHNIQUES)}
    return sorted(matched, key=lambda item: (order_map.get(item, 999), item.lower()))
