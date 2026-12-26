"""Unified recipe importer supporting Markdown+YAML, pure YAML, JSON, and Schema.org JSON-LD."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, TypeGuard

import yaml
from pydantic import ValidationError

from app.allergens import enrich_recipe_allergens
from app.capture import _parse_ingredient_line
from app.models import (
    ImportConflictPolicy,
    ImportDiagnostic,
    ImportFormat,
    Recipe,
    RecipeImportItemRequest,
    RecipeImportItemResult,
    RecipeImportRequest,
    RecipeImportResponse,
)
from app.repo.dag import SubrecipeCycleError
from app.storage import parse_recipe_markdown_text, slugify
from app.techniques import normalize_technique_list

CANONICAL_CATEGORIES: tuple[str, ...] = (
    "Entrantes y Cuchara",
    "Ensaladas y Huerta",
    "Tapas y Pintxos",
    "Pescados y Mariscos",
    "Arroces",
    "Carnes y Caza",
    "Postres y Dulces",
    "Platos Vegetarianos y Setas",
    "Panadería / Masa",
    "Fondo / Base",
)

_CANONICAL_CATEGORIES_SET: frozenset[str] = frozenset(CANONICAL_CATEGORIES)
_FRONTMATTER_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n(.*))?$", re.DOTALL)
_YAML_KEY_RE = re.compile(r"^[A-Za-z_][\w-]*\s*:")
_ISO_DURATION_RE = re.compile(
    r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:[.,]\d+)?)S)?)?$",
    re.IGNORECASE,
)
_YIELD_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(.*)$")

_EXT_FORMAT_MAP: dict[str, str] = {
    ".jsonld": "jsonld",
    ".json": "json",
    ".md": "markdown",
    ".markdown": "markdown",
    ".yaml": "yaml",
    ".yml": "yaml",
}

_PYDANTIC_ERROR_MESSAGES: dict[str, str] = {
    "missing": "Campo obligatorio ausente.",
    "float_parsing": "Debe ser un valor numérico válido.",
    "int_parsing": "Debe ser un número entero válido.",
    "bool_parsing": "Debe ser un valor booleano (true o false).",
    "string_type": "Debe ser una cadena de texto.",
    "list_type": "Debe ser una lista.",
    "dict_type": "Debe ser un objeto clave-valor.",
}

_DEMO_MARKDOWN_TEMPLATE = """---
# ==============================================================================
# TARJETA DEMO DE RECETA — Atelier Culinario / Mise en Place MD
# ==============================================================================
# Campos marcados con [OBLIGATORIO] son requeridos (id se autogenera si falta).
# Campos marcados con [OPCIONAL] admiten valores por defecto.
#
# Categorías canónicas:
#   Entrantes y Cuchara | Ensaladas y Huerta | Tapas y Pintxos |
#   Pescados y Mariscos | Arroces | Carnes y Caza | Postres y Dulces |
#   Platos Vegetarianos y Setas | Panadería / Masa | Fondo / Base
#
# Unidades habituales:
#   g | kg | ml | cl | l | ud | dientes | hojas | ramas | cda | cdta | pizca | c/s
#
# Códigos EU-14 válidos para allergen_overrides.include / exclude:
#   gluten | crustaceans | eggs | fish | peanuts | soybeans | milk |
#   nuts | celery | mustard | sesame | sulphites | lupin | molluscs
#
# Slugs reales de utensilios en data/utensils.yaml:
#   cuchillo-cebollero-21 | bascula-precision | sonda-termometro |
#   cocotte-hierro-26 | sarten-acero-mineral | roner-sous-vide |
#   envasadora-vacio | sifon-espumas | chino-estamena |
#   banneton-fermentacion | rasqueta-panadero | soplete-cocina |
#   robot-triturador-potente | ahumador-frio | slow-cooker-5l
# ==============================================================================

# [OPCIONAL] Slug URL-safe único (si se omite se deriva de title)
id: merluza-salsa-verde-almejas

# [OBLIGATORIO] Nombre principal del plato o elaboración
title: Merluza de Pincho en Salsa Verde con Almejas

# [OPCIONAL] Subtítulo gastronómico breve
subtitle: Lomos nacarados en emulsión de ajo, perejil y fumet blanco con almejas finas abiertas al vapor

# [OPCIONAL] Categoría principal (usa una categoría canónica para evitar avisos)
category: Pescados y Mariscos

# [OPCIONAL] Indicadores de estado
is_subrecipe: false
tested: true

# [OPCIONAL] Dificultad entera (1..5) y valoración decimal (0.0..5.0)
difficulty: 3
rating: 4.7

# [OPCIONAL] Rendimiento (> 0) y modo de escalado ("servings" | "bakers_pct")
servings: 4.0
yield_unit: raciones
scaling_mode: servings

# [OPCIONAL] Técnicas canónicas (si usas texto libre se normalizarán con aviso)
techniques:
  - Hervor suave / Extracción
  - Emulsión
  - Nacrado / Sofrito
  - Corte de precisión

# [OPCIONAL] Etiquetas para búsqueda y afinidad de maridaje en Vinum Pulse
tags:
  - merluza
  - salsa-verde
  - almejas
  - cocina-vasca
  - blanco-atlantico

# [OPCIONAL] Tiempos en minutos (enteros >= 0)
timings:
  prep_minutes: 20
  cook_minutes: 15
  rest_minutes: 2
  rest_notes: Breve reposo fuera del fuego para asentar la emulsión antes de emplatar

# [OPCIONAL] Puntos de control térmico (°C)
temperatures:
  - stage: Confitado del ajo y emulsión
    temp_c: 68.0
    notes: Fuego muy bajo para extraer aroma y gelatina sin dorar el ajo
  - stage: Corazón de la merluza
    temp_c: 52.0
    notes: Punto jugoso nacarado; retirar inmediatamente si alcanza 54 °C

# [OPCIONAL] Utensilios del catálogo (si un utensil_id no existe se creará con aviso)
utensils:
  - utensil_id: cocotte-hierro-26
    name: Cocotte / Olla de Hierro Fundido Esmaltado (26cm)
    mandatory: true
    notes: Base amplia para vaivén suave y emulsión homogénea
  - utensil_id: cuchillo-cebollero-21
    name: Cuchillo de Chef / Cebollero 21cm
    mandatory: true
    notes: Brunoise fina de perejil y laminado uniforme de ajo
  - utensil_id: sonda-termometro
    name: Termómetro Sonda Digital de Lectura Instantánea
    mandatory: false
    notes: Control exacto de temperatura al corazón del lomo

# [OPCIONAL] Elaboraciones previas vinculadas (slugs de otras recetas o del mismo lote)
subrecipes: []
# Ejemplo:
# subrecipes:
#   - recipe_id: fumet-blanco-pescado
#     name: Fumet blanco de pescado
#     amount: 250
#     unit: ml
#     notes: Reducido ligeramente y sin sal

# [OPCIONAL] Ingredientes (usa amount: null para cantidades no escalables como c/s o al gusto)
ingredients:
  - name: Lomos de merluza de pincho
    amount: 720
    unit: g
    group: Pescado y Marisco
    is_base_weight: true
    unit_cost_eur: 26.5
    notes: 4 lomos de 180 g limpios y desespinados, con piel
  - name: Almejas finas purgadas
    amount: 280
    unit: g
    group: Pescado y Marisco
    is_base_weight: false
    unit_cost_eur: 28.0
    notes: Purgadas 1 h en agua con 30 g/l de sal marina
  - name: Aceite de oliva virgen extra Arbequina
    amount: 65
    unit: ml
    group: Salsa Verde
    is_base_weight: false
    unit_cost_eur: 11.5
    notes: Suave para no enmascarar el pescado
  - name: Dientes de ajo
    amount: 3
    unit: dientes
    group: Salsa Verde
    is_base_weight: false
    notes: Sin germen y picados en brunoise muy fina
  - name: Harina de trigo floja
    amount: 12
    unit: g
    group: Salsa Verde
    is_base_weight: false
    unit_cost_eur: 1.2
    notes: Tamizada para estabilizar el ligado inicial
  - name: Vino blanco seco (Txakoli o Albariño)
    amount: 80
    unit: ml
    group: Salsa Verde
    is_base_weight: false
    unit_cost_eur: 12.0
    notes: De acidez atlántica bien integrada
  - name: Fumet blanco de pescado
    amount: 250
    unit: ml
    group: Salsa Verde
    is_base_weight: false
    unit_cost_eur: 4.5
    notes: Tibio para facilitar la emulsión
  - name: Perejil fresco de hoja plana
    amount: 15
    unit: g
    group: Acabado
    is_base_weight: false
    notes: Solo hojas, picado justo antes de servir
  - name: Sal fina
    amount: null
    unit: c/s
    group: Acabado
    is_base_weight: false
    notes: Ajustar al final tras la aportación salina de las almejas

# [OPCIONAL] Pasos ordenados del procedimiento técnico
steps:
  - order: 1
    title: Mise en place y purgado
    instruction: Secar los lomos de merluza con papel absorbente y atemperar 15 minutos. Escurrir y revisar las almejas purgadas descartando cualquier pieza abierta que no cierre al tacto.
    duration_minutes: 5
    temp_c: null
    critical_point: La piel debe quedar bien seca para liberar gelatina limpia en la cocción.
  - order: 2
    title: Confitado suave del ajo
    instruction: Verter el AOVE en la cocotte amplia en frío junto con el ajo en brunoise. Calentar muy suavemente hasta que baile sin tomar color.
    duration_minutes: 3
    temp_c: 68.0
    critical_point: Nunca dorar el ajo; el amargor rompe el equilibrio de la salsa verde.
  - order: 3
    title: Base de emulsión y desglasado
    instruction: Incorporar la harina tamizada y cocinar 1 minuto. Desglasar con el vino blanco hasta evaporar el alcohol y añadir el fumet tibio poco a poco agitando en vaivén.
    duration_minutes: 3
    temp_c: 85.0
    critical_point: Mantener hervor suave; una ebullición violenta corta la salsa.
  - order: 4
    title: Cocción de los lomos con la piel arriba
    instruction: Disponer la merluza con la piel hacia arriba, salar ligeramente y cocinar en vaivén continuo. Voltear solo si los lomos superan los 3 cm de grosor.
    duration_minutes: 4
    temp_c: 52.0
    critical_point: Retirar al alcanzar 52 °C en el corazón; las lascas deben separarse nacaradas.
  - order: 5
    title: Apertura de almejas y acabado con perejil
    instruction: Añadir las almejas y la mitad del perejil picado. Tapar 2 minutos hasta que abran, retirar el exceso de fuego y terminar con el resto del perejil fresco fuera del calor.
    duration_minutes: 2
    temp_c: 68.0
    critical_point: Rectificar de sal solo tras abrir las almejas para no pasarse de punto salino.

# [OPCIONAL] Notas de emplatado y servicio
plating_notes: Servir en plato hondo precalentado a 45 °C. Colocar el lomo en el centro, rodear con 6-7 almejas y napar abundantemente con la salsa verde brillante y perejil recién picado.

# [OPCIONAL] Notas técnicas del chef y maridaje
chef_notes: Excelente con blancos atlánticos jóvenes con lías finas (Txakoli de Getaria o Albariño). No regenerar en microondas; recalentar suavemente con un hilo de fumet tibio.

# [OPCIONAL] Historial I+D — IMPORTANTE: encomillar fechas ISO ('YYYY-MM-DD') en YAML
iterations:
  - version: v1.0
    date: '2026-12-26'
    changes: Base calibrada con 720 g de merluza y 250 ml de fumet; emulsión estable y nacarado limpio.
    next_steps: Probar versión con espuma de caldo de almejas en sifón para pase de degustación.
    metrics:
      temp_corazon: 52 °C
      emulsion: Napa sedosa

# [OPCIONAL] Overrides manuales de alérgenos EU-14 (la app también los infiere automáticamente)
allergen_overrides:
  include: []
  exclude: []
  notes: Revisar contaminación cruzada si se sustituye la harina de trigo por almidón sin gluten.
---

# Merluza de Pincho en Salsa Verde con Almejas

*Lomos nacarados en emulsión de ajo, perejil y fumet blanco con almejas finas abiertas al vapor.*

> Plantilla oficial de demostración. Puedes editar cualquier campo del frontmatter YAML superior y volver a importarla en modo **Vista previa (dry-run)** antes de guardar.
"""


class ImportRepository(Protocol):
    """Repository interface consumed by the unified recipe importer."""

    def list_recipes(self, *, limit: int = 100, offset: int = 0) -> list[Recipe]: ...

    def list_utensils(self) -> list[Any]: ...

    def save_recipe(self, recipe: Recipe, previous_slug: str | None = None) -> Recipe: ...


@dataclass
class _ParsedCandidate:
    """Internal working record bridging parse/validation and batch persistence."""

    index: int
    filename: str
    detected_format: str
    slug: str = ""
    resolved_slug: str = ""
    conflict: bool = False
    planned_action: Literal["imported", "overwritten", "renamed", "skipped", "error"] = "imported"
    errors: list[ImportDiagnostic] = field(default_factory=list)
    warnings: list[ImportDiagnostic] = field(default_factory=list)
    recipe: Recipe | None = None


def build_demo_import_template(fmt: Literal["markdown", "json"] = "markdown") -> str:
    """Return an annotated, schema-valid demo recipe card in Markdown+YAML or JSON."""
    if fmt == "markdown":
        return _DEMO_MARKDOWN_TEMPLATE
    parsed = parse_recipe_markdown_text(_DEMO_MARKDOWN_TEMPLATE, strict_yaml=True)
    if parsed is None:
        raise RuntimeError("Demo markdown template failed strict YAML validation.")
    payload = parsed.model_dump(exclude={"allergens", "substitutions", "created_at", "updated_at"})
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


_PYDANTIC_CTX_TEMPLATES: dict[str, tuple[str, str]] = {
    "greater_than": ("gt", "Debe ser mayor que {val}."),
    "greater_than_equal": ("ge", "Debe ser mayor o igual que {val}."),
    "less_than_equal": ("le", "Debe ser menor o igual que {val}."),
    "literal_error": ("expected", "Valor no permitido. Opciones válidas: {val}."),
}

_ACTIVE_ACTIONS: frozenset[str] = frozenset({"imported", "overwritten", "renamed"})
_VALID_RESULT_STATUSES: frozenset[str] = frozenset({"valid", "imported", "overwritten", "renamed"})


def _as_list(raw: Any) -> list[Any]:
    """Normalize None, scalar, or list values into a Python list."""
    if raw is None:
        return []
    return raw if isinstance(raw, list) else [raw]


def _strip_bom(raw: str) -> str:
    """Strip an optional UTF-8 byte-order mark from uploaded text."""
    return raw.lstrip("\ufeff")


def _first_recipe_node(items: list[Any]) -> dict[str, Any] | None:
    """Return the first Schema.org Recipe mapping found in a list."""
    for node in items:
        if _is_schema_recipe(node):
            return dict(node)
    return None


def _is_schema_recipe(obj: Any) -> bool:
    """Return True when obj represents a Schema.org Recipe object."""
    if not isinstance(obj, dict):
        return False
    for entry in _as_list(obj.get("@type")):
        if isinstance(entry, str) and entry.rstrip("/").rsplit("/", 1)[-1].lower() == "recipe":
            return True
    return False


def _looks_like_jsonld(parsed: Any) -> bool:
    """Distinguish Schema.org JSON-LD documents from Atelier Recipe JSON objects."""
    if isinstance(parsed, list):
        return _first_recipe_node(parsed) is not None
    if not isinstance(parsed, dict):
        return False
    if "@context" in parsed or _is_schema_recipe(parsed):
        return True
    graph = parsed.get("@graph")
    return isinstance(graph, list) and _first_recipe_node(graph) is not None


def _detect_json_flavor(text: str, ext: str) -> str:
    """Classify JSON-like text as 'jsonld' or 'json' without failing on syntax errors."""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return "jsonld" if ext == ".jsonld" else "json"
    return "jsonld" if _looks_like_jsonld(parsed) else "json"


def _first_content_line(text: str) -> str:
    """Return the first non-empty, non-comment line of a document."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped
    return ""


def _infer_format_from_text(text: str, ext: str) -> str:
    """Infer format from file extension or leading content signature."""
    if ext in _EXT_FORMAT_MAP:
        return _EXT_FORMAT_MAP[ext]
    first_line = _first_content_line(text)
    if first_line and _YAML_KEY_RE.match(first_line):
        return "yaml"
    return "markdown" if text.startswith("# ") else "unknown"


def _detect_format(content: str, filename: str, requested: ImportFormat) -> str:
    """Determine input format from explicit hint, content structure, and file extension."""
    if requested != "auto":
        return requested
    text = _strip_bom(content).strip()
    ext = Path(filename).suffix.lower()
    if not text:
        return _EXT_FORMAT_MAP.get(ext, "unknown")
    if _FRONTMATTER_RE.match(text):
        return "markdown"
    if text[0] in "{[":
        return _detect_json_flavor(text, ext)
    return _infer_format_from_text(text, ext)


def _yaml_error_diagnostic(exc: yaml.YAMLError, line_offset: int) -> ImportDiagnostic:
    """Build a Spanish diagnostic with 1-based document line number from a YAML error."""
    mark = getattr(exc, "problem_mark", None)
    line = (mark.line + line_offset) if mark is not None else None
    problem = getattr(exc, "problem", None) or str(exc)
    return ImportDiagnostic(
        field="yaml",
        message=f"Error de sintaxis YAML: {problem}.",
        line=line,
    )


def _load_yaml_mapping(
    yaml_text: str,
    line_offset: int,
) -> tuple[dict[str, Any] | None, list[ImportDiagnostic]]:
    """Parse YAML safely and enforce a mapping root object."""
    try:
        loaded = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        return None, [_yaml_error_diagnostic(exc, line_offset)]
    if loaded is None:
        return None, [
            ImportDiagnostic(field="yaml", message="El bloque YAML está vacío.", line=line_offset)
        ]
    if not isinstance(loaded, dict):
        return None, [
            ImportDiagnostic(
                field="yaml",
                message="El documento YAML debe ser un objeto clave-valor (diccionario).",
                line=line_offset,
            )
        ]
    return loaded, []


def _parse_markdown_or_yaml(
    text: str,
    detected_format: str,
) -> tuple[dict[str, Any] | None, list[ImportDiagnostic]]:
    """Extract and parse YAML mapping from Markdown frontmatter or pure YAML."""
    if detected_format == "yaml":
        return _load_yaml_mapping(text, line_offset=1)
    match = _FRONTMATTER_RE.match(text.strip())
    if not match:
        return None, [
            ImportDiagnostic(
                field="markdown",
                message=(
                    "Falta el bloque frontmatter YAML delimitado por '---' al inicio del "
                    "documento Markdown."
                ),
            )
        ]
    yaml_text = match.group(1)
    return _load_yaml_mapping(yaml_text, line_offset=2)


def _parse_json_raw(text: str) -> tuple[Any | None, list[ImportDiagnostic]]:
    """Parse JSON text returning line-aware Spanish syntax diagnostics on failure."""
    try:
        return json.loads(text), []
    except json.JSONDecodeError as exc:
        return None, [
            ImportDiagnostic(
                field="json",
                message=f"Error de sintaxis JSON: {exc.msg} (columna {exc.colno}).",
                line=exc.lineno,
            )
        ]


def _extract_schema_recipe_node(data: Any) -> dict[str, Any] | None:
    """Locate the first Schema.org Recipe object at root, inside @graph, or in a JSON list."""
    if _is_schema_recipe(data):
        return dict(data)
    if isinstance(data, list):
        return _first_recipe_node(data)
    graph = data.get("@graph") if isinstance(data, dict) else None
    return _first_recipe_node(graph) if isinstance(graph, list) else None


def _duration_groups_to_minutes(groups: tuple[str | None, ...]) -> int | None:
    """Convert regex capture groups (days, hours, mins, secs) to rounded minutes."""
    if not any(groups):
        return None
    days_s, hours_s, mins_s, secs_s = groups
    total = int(days_s or 0) * 1440 + int(hours_s or 0) * 60 + int(mins_s or 0)
    secs = float((secs_s or "0").replace(",", "."))
    return total + int(secs >= 30)


def _parse_iso8601_duration(value: Any) -> int | None:
    """Convert an ISO-8601 duration string (e.g. PT1H30M) into integer minutes."""
    match = _ISO_DURATION_RE.match(value.strip()) if isinstance(value, str) else None
    return _duration_groups_to_minutes(match.groups()) if match else None


def _first_string(value: Any) -> str:
    """Extract the first non-empty stripped string from a scalar or list value."""
    for item in _as_list(value):
        if isinstance(item, str) and item.strip():
            return item.strip()
    return ""


def _parse_jsonld_yield(raw_yield: Any) -> tuple[float, str]:
    """Parse Schema.org recipeYield into (servings, yield_unit)."""
    if isinstance(raw_yield, bool):
        return 4.0, "raciones"
    if isinstance(raw_yield, (int, float)) and raw_yield > 0:
        return float(raw_yield), "raciones"
    match = _YIELD_RE.search(_first_string(raw_yield))
    if not match:
        return 4.0, "raciones"
    amount = float(match.group(1).replace(",", "."))
    return (amount if amount > 0 else 4.0), match.group(2).strip() or "raciones"


def _build_jsonld_timings(node: dict[str, Any]) -> dict[str, Any]:
    """Map Schema.org prepTime, cookTime, and totalTime into a Timings dict."""
    prep = _parse_iso8601_duration(node.get("prepTime")) or 0
    cook = _parse_iso8601_duration(node.get("cookTime")) or 0
    total = _parse_iso8601_duration(node.get("totalTime"))
    rest = max(0, total - prep - cook) if total is not None else 0
    return {"prep_minutes": prep, "cook_minutes": cook, "rest_minutes": rest}


def _collect_jsonld_ingredients(raw: Any) -> list[dict[str, Any]]:
    """Parse Schema.org recipeIngredient lines using app.capture._parse_ingredient_line."""
    return [
        _parse_ingredient_line(entry).model_dump()
        for entry in _as_list(raw)
        if isinstance(entry, str) and entry.strip()
    ]


def _is_howto_section(entry: dict[str, Any]) -> bool:
    """Return True when a Schema.org instruction object is a HowToSection."""
    return str(entry.get("@type") or "").lower() == "howtosection" or isinstance(
        entry.get("itemListElement"), list
    )


def _format_step_title(name: str, section_title: str, order: int) -> str:
    """Compose a concise step title combining optional section prefix and step name."""
    if section_title and name:
        return f"{section_title} · {name}"
    return name or section_title or f"Paso {order}"


def _build_howto_step_dict(
    entry: dict[str, Any],
    order: int,
    section_title: str,
) -> dict[str, Any] | None:
    """Convert a HowToStep dict into a RecipeStep payload dict."""
    text = str(entry.get("text") or "").strip()
    if not text:
        return None
    name = str(entry.get("name") or "").strip()
    step: dict[str, Any] = {
        "order": order,
        "title": _format_step_title(name, section_title, order),
        "instruction": text,
    }
    image = _first_image_url(entry.get("image"))
    if image:
        step["photo"] = image
    return step


def _append_howto_item(
    entry: Any,
    steps: list[dict[str, Any]],
    section_title: str = "",
) -> None:
    """Append one Schema.org instruction node (string, HowToStep, or HowToSection)."""
    if isinstance(entry, str):
        text = entry.strip()
        if text:
            order = len(steps) + 1
            steps.append(
                {
                    "order": order,
                    "title": section_title or f"Paso {order}",
                    "instruction": text,
                }
            )
        return
    if not isinstance(entry, dict):
        return
    if _is_howto_section(entry):
        nested_name = str(entry.get("name") or "").strip()
        for sub in _as_list(entry.get("itemListElement")):
            _append_howto_item(sub, steps, section_title=nested_name)
        return
    built = _build_howto_step_dict(entry, len(steps) + 1, section_title)
    if built is not None:
        steps.append(built)


def _collect_jsonld_steps(raw: Any) -> list[dict[str, Any]]:
    """Flatten Schema.org recipeInstructions into contiguous RecipeStep dicts."""
    steps: list[dict[str, Any]] = []
    for entry in _as_list(raw):
        _append_howto_item(entry, steps)
    return steps


def _extract_tool_name(entry: Any) -> str:
    """Extract a cleaned utensil name from a string or HowToTool mapping."""
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        return str(entry.get("name") or "").strip()
    return ""


def _collect_jsonld_utensils(raw: Any) -> list[dict[str, Any]]:
    """Convert Schema.org tool entries (HowToTool or strings) into RecipeUtensil dicts."""
    names = [n for entry in _as_list(raw) if (n := _extract_tool_name(entry))]
    return [{"utensil_id": slugify(name), "name": name, "mandatory": True} for name in names]


def _collect_jsonld_tags(raw: Any) -> list[str]:
    """Parse comma-separated or list-valued Schema.org keywords into deduplicated tags."""
    tags: list[str] = []
    for entry in _as_list(raw):
        if isinstance(entry, str):
            tags.extend(part.strip() for part in entry.split(",") if part.strip())
    return list(dict.fromkeys(tags))


def _first_image_url(raw: Any) -> str:
    """Extract a single image URL from a string, ImageObject dict, or list."""
    if isinstance(raw, dict):
        return str(raw.get("url") or raw.get("contentUrl") or "").strip()
    for item in _as_list(raw):
        if isinstance(item, str) and item.strip():
            return item.strip()
        if isinstance(item, dict):
            found = _first_image_url(item)
            if found:
                return found
    return ""


def _collect_jsonld_images(raw: Any) -> tuple[str, list[dict[str, str]]]:
    """Map Schema.org image field into (cover_photo, gallery)."""
    urls = [u for entry in _as_list(raw) if (u := _first_image_url(entry))]
    deduped = list(dict.fromkeys(urls))
    return (deduped[0], [{"url": u, "caption": ""} for u in deduped[1:]]) if deduped else ("", [])


def _extract_jsonld_rating(raw: Any) -> float:
    """Extract numeric aggregateRating.ratingValue bounded to [0.0, 5.0]."""
    if not isinstance(raw, dict):
        return 0.0
    val = raw.get("ratingValue")
    if isinstance(val, bool):
        return 0.0
    try:
        numeric = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(5.0, numeric))


def _map_schema_recipe_to_dict(node: dict[str, Any]) -> dict[str, Any]:
    """Transform a Schema.org Recipe JSON-LD node into an Atelier Recipe dictionary."""
    servings, yield_unit = _parse_jsonld_yield(node.get("recipeYield"))
    cover_photo, gallery = _collect_jsonld_images(node.get("image"))
    mapped: dict[str, Any] = {
        "subtitle": str(node.get("description") or "").strip(),
        "category": _first_string(node.get("recipeCategory")) or "Principal",
        "servings": servings,
        "yield_unit": yield_unit,
        "rating": _extract_jsonld_rating(node.get("aggregateRating")),
        "tags": _collect_jsonld_tags(node.get("keywords")),
        "timings": _build_jsonld_timings(node),
        "utensils": _collect_jsonld_utensils(node.get("tool")),
        "ingredients": _collect_jsonld_ingredients(node.get("recipeIngredient")),
        "steps": _collect_jsonld_steps(node.get("recipeInstructions")),
        "cover_photo": cover_photo,
        "gallery": gallery,
    }
    raw_name = node.get("name")
    if isinstance(raw_name, str):
        mapped["title"] = raw_name.strip()
    raw_identifier = node.get("identifier")
    if isinstance(raw_identifier, str) and raw_identifier.strip():
        mapped["id"] = slugify(raw_identifier)
    return mapped


def _parse_json_or_jsonld(
    text: str,
    detected_format: str,
) -> tuple[dict[str, Any] | None, list[ImportDiagnostic]]:
    """Parse Recipe JSON or Schema.org JSON-LD into a raw Recipe dictionary."""
    raw, errors = _parse_json_raw(text)
    if errors:
        return None, errors
    if detected_format == "jsonld":
        node = _extract_schema_recipe_node(raw)
        if node is None:
            return None, [
                ImportDiagnostic(
                    field="jsonld",
                    message=(
                        "No se encontró ningún objeto Schema.org de tipo '@type: Recipe' "
                        "en el documento JSON-LD."
                    ),
                )
            ]
        return _map_schema_recipe_to_dict(node), []
    if not isinstance(raw, dict):
        return None, [
            ImportDiagnostic(
                field="json",
                message="El documento JSON debe ser un objeto de receta clave-valor.",
            )
        ]
    return raw, []


def _format_child_path(path: str, key: str | int) -> str:
    """Format a dotted or bracketed diagnostic field path segment."""
    if isinstance(key, int):
        return f"{path}[{key}]"
    return f"{path}.{key}" if path else key


def _record_coerced_date(
    path: str,
    iso_str: str,
    label: str,
    warnings: list[ImportDiagnostic],
) -> str:
    """Append an unquoted YAML date coercion warning and return the ISO string."""
    warnings.append(
        ImportDiagnostic(
            field=path or "yaml",
            message=(
                f"{label} YAML sin comillas convertida automáticamente a texto ISO "
                f"('{iso_str}'). Usa comillas para evitar avisos."
            ),
        )
    )
    return iso_str


def _coerce_yaml_dates(
    value: Any,
    path: str,
    warnings: list[ImportDiagnostic],
) -> Any:
    """Recursively convert PyYAML date/datetime values to ISO strings with warning diagnostics."""
    if isinstance(value, datetime):
        return _record_coerced_date(path, value.strftime("%Y-%m-%d %H:%M"), "Fecha/hora", warnings)
    if isinstance(value, date):
        return _record_coerced_date(path, value.isoformat(), "Fecha", warnings)
    if isinstance(value, list):
        return [
            _coerce_yaml_dates(item, _format_child_path(path, idx), warnings)
            for idx, item in enumerate(value)
        ]
    if isinstance(value, dict):
        return {
            key: _coerce_yaml_dates(val, _format_child_path(path, str(key)), warnings)
            for key, val in value.items()
        }
    return value


def _is_string_list(raw: Any) -> TypeGuard[list[str]]:
    """Return True when raw is a list containing exclusively strings."""
    return isinstance(raw, list) and all(isinstance(item, str) for item in raw)


def _normalize_techniques_field(
    data: dict[str, Any],
    warnings: list[ImportDiagnostic],
) -> None:
    """Normalize string-list technique labels against CANONICAL_TECHNIQUES with an info warning."""
    raw = data.get("techniques")
    if not _is_string_list(raw):
        return
    cleaned = [item.strip() for item in raw if item.strip()]
    normalized = normalize_technique_list(cleaned)
    if normalized == cleaned:
        return
    data["techniques"] = normalized
    warnings.append(
        ImportDiagnostic(
            field="techniques",
            message=f"Técnicas normalizadas al catálogo canónico: {', '.join(normalized)}.",
        )
    )


def _format_pydantic_loc(loc: tuple[int | str, ...]) -> str:
    """Format a Pydantic error location tuple as a dotted/indexed path string."""
    path = ""
    for part in loc:
        path = _format_child_path(path, part)
    return path or "recipe"


def _translate_pydantic_error(err: dict[str, Any]) -> str:
    """Translate a Pydantic ValidationError entry into clear Spanish prose."""
    err_type = str(err.get("type") or "")
    if err_type in _PYDANTIC_ERROR_MESSAGES:
        return _PYDANTIC_ERROR_MESSAGES[err_type]
    ctx_spec = _PYDANTIC_CTX_TEMPLATES.get(err_type)
    if ctx_spec is not None:
        key, template = ctx_spec
        return template.format(val=(err.get("ctx") or {}).get(key))
    return str(err.get("msg") or "Valor inválido según el esquema de receta.")


def _ensure_default_slug(data: dict[str, Any], filename: str) -> None:
    """Derive a default slug id from title or filename stem when absent."""
    if data.get("id"):
        return
    raw_title = data.get("title")
    title_str = raw_title.strip() if isinstance(raw_title, str) else ""
    fallback = title_str or (Path(filename).stem if filename else "")
    if fallback:
        data["id"] = slugify(fallback)


def _format_validation_errors(exc: ValidationError) -> list[ImportDiagnostic]:
    """Convert Pydantic ValidationError entries into Spanish ImportDiagnostic items."""
    return [
        ImportDiagnostic(
            field=_format_pydantic_loc(err["loc"]),
            message=_translate_pydantic_error(err),  # type: ignore[arg-type]
        )
        for err in exc.errors()
    ]


def _validate_recipe_payload(
    data: dict[str, Any],
    filename: str,
) -> tuple[Recipe | None, list[ImportDiagnostic]]:
    """Validate coerced dictionary against Recipe schema and normalize slug."""
    raw_title = data.get("title")
    if isinstance(raw_title, str) and not raw_title.strip():
        return None, [
            ImportDiagnostic(
                field="title",
                message="El campo obligatorio 'title' no puede estar vacío.",
            )
        ]
    _ensure_default_slug(data, filename)
    try:
        recipe = Recipe.model_validate(data)
    except ValidationError as exc:
        return None, _format_validation_errors(exc)
    return recipe.model_copy(update={"id": slugify(recipe.id or recipe.title)}), []


def parse_import_document(
    content: str,
    filename: str = "",
    fmt: ImportFormat = "auto",
) -> tuple[str, Recipe | None, list[ImportDiagnostic], list[ImportDiagnostic]]:
    """Parse one recipe document into (detected_format, recipe, errors, warnings)."""
    cleaned = _strip_bom(content)
    detected = _detect_format(cleaned, filename, fmt)
    if detected == "unknown":
        return (
            "unknown",
            None,
            [
                ImportDiagnostic(
                    field="format",
                    message=(
                        "No se pudo detectar el formato del documento. Usa Markdown con "
                        "frontmatter YAML ('---'), YAML puro, JSON o JSON-LD Schema.org."
                    ),
                )
            ],
            [],
        )

    if detected in {"markdown", "yaml"}:
        data, parse_errors = _parse_markdown_or_yaml(cleaned, detected)
    else:
        data, parse_errors = _parse_json_or_jsonld(cleaned, detected)
    if parse_errors or data is None:
        return detected, None, parse_errors, []

    warnings: list[ImportDiagnostic] = []
    coerced = _coerce_yaml_dates(dict(data), "", warnings)
    _normalize_techniques_field(coerced, warnings)
    recipe, val_errors = _validate_recipe_payload(coerced, filename)
    if val_errors or recipe is None:
        return detected, None, val_errors, warnings
    return detected, recipe, [], warnings


def _load_existing_recipes(repository: ImportRepository) -> list[Recipe]:
    """Fetch all existing recipes using bounded pagination."""
    all_recipes: list[Recipe] = []
    offset = 0
    page_size = 500
    while True:
        page = repository.list_recipes(limit=page_size, offset=offset)
        all_recipes.extend(page)
        if len(page) < page_size:
            return all_recipes
        offset += page_size


def _next_available_slug(base_slug: str, reserved_slugs: set[str]) -> str:
    """Return the next unused numbered slug variant (e.g. slug-2, slug-3)."""
    counter = 2
    candidate = f"{base_slug}-{counter}"
    while candidate in reserved_slugs:
        counter += 1
        candidate = f"{base_slug}-{counter}"
    return candidate


def _resolve_conflict_policy(
    candidate: _ParsedCandidate,
    on_conflict: ImportConflictPolicy,
    reserved_slugs: set[str],
) -> None:
    """Assign conflict flag, resolved_slug, and planned action on a validated candidate."""
    slug = candidate.slug
    if slug not in reserved_slugs:
        reserved_slugs.add(slug)
        candidate.resolved_slug = slug
        candidate.planned_action = "imported"
        return

    candidate.conflict = True
    if on_conflict == "skip":
        candidate.resolved_slug = slug
        candidate.planned_action = "skipped"
        candidate.warnings.append(
            ImportDiagnostic(
                field="slug",
                message=f"Ya existe una receta con slug '{slug}'. Se omitirá según la política 'skip'.",
            )
        )
        return
    if on_conflict == "overwrite":
        candidate.resolved_slug = slug
        candidate.planned_action = "overwritten"
        candidate.warnings.append(
            ImportDiagnostic(
                field="slug",
                message=(
                    f"Ya existe una receta con slug '{slug}'. "
                    "Se sobrescribirá según la política 'overwrite'."
                ),
            )
        )
        return
    renamed = _next_available_slug(slug, reserved_slugs)
    reserved_slugs.add(renamed)
    candidate.resolved_slug = renamed
    candidate.planned_action = "renamed"
    candidate.warnings.append(
        ImportDiagnostic(
            field="slug",
            message=(
                f"Ya existe una receta con slug '{slug}'. Se importará renombrada como '{renamed}'."
            ),
        )
    )


def _check_self_reference(candidate: _ParsedCandidate) -> None:
    """Block recipes referencing themselves as a sub-recipe."""
    if candidate.recipe is None:
        return
    own_slugs = {candidate.slug, candidate.resolved_slug}
    for sr in candidate.recipe.subrecipes:
        if sr.recipe_id in own_slugs or slugify(sr.recipe_id) in own_slugs:
            candidate.errors.append(
                ImportDiagnostic(
                    field="subrecipes",
                    message=(
                        f"Referencia circular: la receta '{candidate.resolved_slug}' "
                        "no puede depender de sí misma."
                    ),
                )
            )
            candidate.planned_action = "error"
            candidate.recipe = None
            return


def _warn_unknown_utensils(
    candidate: _ParsedCandidate,
    recipe: Recipe,
    existing_utensils: set[str],
) -> None:
    """Warn for each recipe utensil absent from the persisted catalog."""
    for ru in recipe.utensils:
        u_slug = slugify(ru.utensil_id or ru.name)
        if u_slug not in existing_utensils:
            candidate.warnings.append(
                ImportDiagnostic(
                    field="utensils",
                    message=(
                        f"El utensilio '{u_slug}' no está en el catálogo "
                        "y se creará automáticamente."
                    ),
                )
            )


def _warn_missing_subrecipes(
    candidate: _ParsedCandidate,
    recipe: Recipe,
    known_recipe_slugs: set[str],
) -> None:
    """Warn for each referenced sub-recipe missing from both DB and current import batch."""
    for sr in recipe.subrecipes:
        if (
            sr.recipe_id not in known_recipe_slugs
            and slugify(sr.recipe_id) not in known_recipe_slugs
        ):
            candidate.warnings.append(
                ImportDiagnostic(
                    field="subrecipes",
                    message=(
                        f"La sub-receta referenciada '{sr.recipe_id}' no existe "
                        "en la base de datos ni en este lote."
                    ),
                )
            )


def _append_contextual_warnings(
    candidate: _ParsedCandidate,
    existing_utensils: set[str],
    known_recipe_slugs: set[str],
) -> None:
    """Emit non-blocking warnings for category, unknown utensils, and missing sub-recipes."""
    recipe = candidate.recipe
    if recipe is None:
        return
    if recipe.category not in _CANONICAL_CATEGORIES_SET:
        candidate.warnings.append(
            ImportDiagnostic(
                field="category",
                message=(
                    f"La categoría '{recipe.category}' no es canónica. "
                    f"Opciones recomendadas: {', '.join(CANONICAL_CATEGORIES)}."
                ),
            )
        )
    _warn_unknown_utensils(candidate, recipe, existing_utensils)
    _warn_missing_subrecipes(candidate, recipe, known_recipe_slugs)


def _resolve_batch_child_slug(recipe_id: str, by_slug: dict[str, _ParsedCandidate]) -> str | None:
    """Resolve a sub-recipe reference against active batch slugs, returning None if external."""
    if recipe_id in by_slug:
        return recipe_id
    normalized = slugify(recipe_id)
    return normalized if normalized in by_slug else None


def _find_batch_cycle(
    start_slug: str,
    by_slug: dict[str, _ParsedCandidate],
    visit_state: dict[str, int],
    path: list[str],
) -> list[str] | None:
    """Run 3-color DFS across active batch items to locate any circular sub-recipe path."""
    visit_state[start_slug] = 1
    path.append(start_slug)
    recipe = by_slug[start_slug].recipe
    subrecipes = recipe.subrecipes if recipe is not None else ()
    for sr in subrecipes:
        child_slug = _resolve_batch_child_slug(sr.recipe_id, by_slug)
        if child_slug is None:
            continue
        state = visit_state.get(child_slug, 0)
        if state == 1:
            return [*path[path.index(child_slug) :], child_slug]
        if state == 0 and (found := _find_batch_cycle(child_slug, by_slug, visit_state, path)):
            return found
    path.pop()
    visit_state[start_slug] = 2
    return None


def _fail_cycle_nodes(
    by_slug: dict[str, _ParsedCandidate],
    cycle: list[str],
    visit_state: dict[str, int],
) -> None:
    """Mark all items participating in a detected batch cycle as error and clear DFS state."""
    cycle_set = set(cycle)
    cycle_msg = f"Ciclo detectado en el grafo de sub-recetas: {' -> '.join(cycle)}."
    for cyc_slug in cycle_set:
        item = by_slug[cyc_slug]
        item.errors.append(ImportDiagnostic(field="subrecipes", message=cycle_msg))
        item.planned_action = "error"
        item.recipe = None
    for key, state in list(visit_state.items()):
        if state == 1:
            visit_state[key] = 2 if key in cycle_set else 0


def _mark_batch_cycles(by_slug: dict[str, _ParsedCandidate]) -> None:
    """Detect circular sub-recipe dependencies inside the batch and mark affected items as errors."""
    visit_state: dict[str, int] = {}
    for slug in sorted(by_slug):
        if visit_state.get(slug, 0) == 2 or by_slug[slug].planned_action == "error":
            continue
        cycle = _find_batch_cycle(slug, by_slug, visit_state, [])
        if cycle is not None:
            _fail_cycle_nodes(by_slug, cycle, visit_state)


def _topological_emit(
    item: _ParsedCandidate,
    by_slug: dict[str, _ParsedCandidate],
    emitted: set[str],
    ordered: list[_ParsedCandidate],
) -> None:
    """Recursively append child sub-recipes before their parent item."""
    if item.resolved_slug in emitted or item.recipe is None:
        return
    emitted.add(item.resolved_slug)
    for sr in item.recipe.subrecipes:
        child_slug = _resolve_batch_child_slug(sr.recipe_id, by_slug)
        child = by_slug.get(child_slug) if child_slug is not None else None
        if child is not None and child.planned_action != "error":
            _topological_emit(child, by_slug, emitted, ordered)
    ordered.append(item)


def _candidate_sort_key(candidate: _ParsedCandidate) -> tuple[bool, int]:
    """Place declared sub-recipes ahead of main dishes while preserving input order."""
    is_sub = candidate.recipe is not None and candidate.recipe.is_subrecipe
    return (not is_sub, candidate.index)


def _order_candidates_topologically(
    candidates: list[_ParsedCandidate],
) -> list[_ParsedCandidate]:
    """Order active candidates with sub-recipes before parents, marking cyclic items as errors."""
    active = [c for c in candidates if c.planned_action in _ACTIVE_ACTIONS and c.recipe is not None]
    by_slug = {c.resolved_slug: c for c in active}
    _mark_batch_cycles(by_slug)
    ordered: list[_ParsedCandidate] = []
    emitted: set[str] = set()
    for candidate in sorted(active, key=_candidate_sort_key):
        if candidate.planned_action != "error":
            _topological_emit(candidate, by_slug, emitted, ordered)
    return ordered


def _parse_single_candidate(
    index: int,
    item: RecipeImportItemRequest,
    on_conflict: ImportConflictPolicy,
    reserved_slugs: set[str],
) -> _ParsedCandidate:
    """Parse, validate, check conflicts, and reject self-references for one import item."""
    detected, recipe, errors, warnings = parse_import_document(
        item.content,
        filename=item.filename,
        fmt=item.format,
    )
    candidate = _ParsedCandidate(
        index=index,
        filename=item.filename,
        detected_format=detected,
        errors=errors,
        warnings=warnings,
    )
    if errors or recipe is None:
        candidate.planned_action = "error"
        return candidate

    candidate.slug = recipe.id
    _resolve_conflict_policy(candidate, on_conflict, reserved_slugs)
    candidate.recipe = recipe.model_copy(update={"id": candidate.resolved_slug})
    _check_self_reference(candidate)
    return candidate


def _persist_ordered_candidates(
    ordered: list[_ParsedCandidate],
    repository: ImportRepository,
) -> None:
    """Persist valid non-skipped candidates in topological order, isolating cycle errors."""
    for candidate in ordered:
        if candidate.recipe is None or candidate.planned_action in {"skipped", "error"}:
            continue
        previous_slug = candidate.slug if candidate.planned_action == "overwritten" else None
        try:
            saved = repository.save_recipe(candidate.recipe, previous_slug=previous_slug)
        except SubrecipeCycleError as exc:
            candidate.errors.append(
                ImportDiagnostic(
                    field="subrecipes",
                    message=f"Ciclo detectado en el grafo de sub-recetas: {' -> '.join(exc.cycle_path)}.",
                )
            )
            candidate.planned_action = "error"
            candidate.recipe = None
            continue
        candidate.resolved_slug = saved.id
        candidate.recipe = saved


def _to_item_result(candidate: _ParsedCandidate, dry_run: bool) -> RecipeImportItemResult:
    """Map an internal candidate record to the public RecipeImportItemResult schema."""
    if candidate.planned_action == "error":
        status: Literal["valid", "imported", "overwritten", "renamed", "skipped", "error"] = "error"
    elif candidate.planned_action == "skipped":
        status = "skipped"
    elif dry_run:
        status = "valid"
    else:
        status = candidate.planned_action

    return RecipeImportItemResult(
        index=candidate.index,
        filename=candidate.filename,
        detected_format=candidate.detected_format,
        status=status,
        slug=candidate.slug,
        resolved_slug=candidate.resolved_slug,
        conflict=candidate.conflict,
        errors=candidate.errors,
        warnings=candidate.warnings,
        recipe=candidate.recipe,
    )


def _build_preview_dag_context(
    valid: list[_ParsedCandidate],
    existing_recipes: list[Recipe],
) -> tuple[set[str], dict[str, Recipe]]:
    """Build combined slug set and recipe DAG lookup from existing DB rows and valid batch items."""
    dag_map = {r.id: r for r in existing_recipes if r.id}
    known_slugs = set(dag_map)
    for candidate in valid:
        known_slugs.add(candidate.slug)
        known_slugs.add(candidate.resolved_slug)
        if candidate.recipe is not None:
            dag_map[candidate.resolved_slug] = candidate.recipe
    return known_slugs, dag_map


def _enrich_and_warn_candidates(
    candidates: list[_ParsedCandidate],
    existing_recipes: list[Recipe],
    existing_utensils: set[str],
) -> None:
    """Attach contextual warnings and recursive EU-14 allergen previews to valid candidates."""
    valid = [c for c in candidates if c.recipe is not None]
    known_slugs, dag_map = _build_preview_dag_context(valid, existing_recipes)
    for candidate in valid:
        _append_contextual_warnings(candidate, existing_utensils, known_slugs)
        if candidate.recipe is not None:
            candidate.recipe = enrich_recipe_allergens(candidate.recipe, recipes_by_slug=dag_map)


def _count_statuses(results: list[RecipeImportItemResult], statuses: frozenset[str]) -> int:
    """Count result rows whose status belongs to the provided set."""
    return sum(1 for row in results if row.status in statuses)


def _build_import_response(
    results: list[RecipeImportItemResult],
    dry_run: bool,
    on_conflict: ImportConflictPolicy,
) -> RecipeImportResponse:
    """Aggregate per-item outcomes into the RecipeImportResponse envelope."""
    return RecipeImportResponse(
        dry_run=dry_run,
        on_conflict=on_conflict,
        total=len(results),
        valid_count=_count_statuses(results, _VALID_RESULT_STATUSES),
        imported_count=_count_statuses(results, _ACTIVE_ACTIONS),
        skipped_count=_count_statuses(results, frozenset({"skipped"})),
        error_count=_count_statuses(results, frozenset({"error"})),
        items=results,
    )


def import_recipes_payload(
    payload: RecipeImportRequest,
    repository: ImportRepository,
) -> RecipeImportResponse:
    """Validate, preview (dry-run), or persist a batch of imported recipes in DAG order."""
    existing_recipes = _load_existing_recipes(repository)
    reserved_slugs = {r.id for r in existing_recipes if r.id}
    existing_utensils = {str(getattr(u, "id", "")) for u in repository.list_utensils()}
    candidates = [
        _parse_single_candidate(idx, item, payload.on_conflict, reserved_slugs)
        for idx, item in enumerate(payload.items)
    ]
    ordered = _order_candidates_topologically(candidates)
    _enrich_and_warn_candidates(candidates, existing_recipes, existing_utensils)
    if not payload.dry_run:
        _persist_ordered_candidates(ordered, repository)
    results = [_to_item_result(c, payload.dry_run) for c in candidates]
    return _build_import_response(results, payload.dry_run, payload.on_conflict)
