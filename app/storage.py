"""Obsidian-compatible Markdown + YAML frontmatter storage and serialization helpers."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from app.allergens import enrich_recipe_allergens
from app.models import (
    Ingredient,
    IterationEntry,
    Recipe,
    RecipeStep,
    RecipeUtensil,
    SubRecipeLink,
    TemperaturePoint,
    UtensilCatalogItem,
)

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
RECIPES_DIR = DATA_DIR / "recipes"
MEDIA_DIR = DATA_DIR / "media"
UTENSILS_FILE = DATA_DIR / "utensils.yaml"


def ensure_directories() -> None:
    """Create local recipe and media directories if missing."""
    RECIPES_DIR.mkdir(parents=True, exist_ok=True)
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)


def slugify(value: str) -> str:
    """Normalize arbitrary text into a lowercase URL-safe ASCII slug."""
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^\w\s-]", "", normalized.lower())
    return re.sub(r"[-\s]+", "-", cleaned).strip("-") or "receta"


def _append_utensils_section(lines: list[str], utensils: list[RecipeUtensil]) -> None:
    """Append mandatory and optional utensil subsections to Markdown lines."""
    if not utensils:
        return
    lines.append("## Utensilios y Equipamiento")
    for heading, items, prefix, emphasis in (
        ("### Obligatorios", [u for u in utensils if u.mandatory], "**[OBLIGATORIO] ", "**"),
        (
            "### Opcionales / Sustituibles",
            [u for u in utensils if not u.mandatory],
            "[Opcional] ",
            "",
        ),
    ):
        if not items:
            continue
        lines.append(heading)
        for u in items:
            note_part = f" — *{u.notes}*" if u.notes else ""
            lines.append(f"- {prefix}{u.name}{emphasis}{note_part}")
    lines.append("")


def _append_subrecipes_section(lines: list[str], subrecipes: list[SubRecipeLink]) -> None:
    """Append linked sub-recipes section."""
    if not subrecipes:
        return
    lines.append("## Elaboraciones Previas (Sub-recetas)")
    for sr in subrecipes:
        amt = f"{sr.amount:g} {sr.unit}" if sr.amount is not None else sr.unit
        note_part = f" ({sr.notes})" if sr.notes else ""
        lines.append(f"- [[{sr.recipe_id}|{sr.name}]]: **{amt}**{note_part}")
    lines.append("")


def _format_ingredient_line(ing: Ingredient) -> str:
    """Format a single Ingredient item as a Markdown bullet line."""
    amt = f"{ing.amount:g}" if ing.amount is not None else ""
    base_badge = " *(Base 100%)*" if ing.is_base_weight else ""
    note_part = f" — {ing.notes}" if ing.notes else ""
    return f"- **{amt} {ing.unit}** {ing.name}{base_badge}{note_part}".strip()


def _append_ingredients_section(lines: list[str], ingredients: list[Ingredient]) -> None:
    """Append grouped ingredient list section."""
    if not ingredients:
        return
    lines.append("## Ingredientes")
    groups: dict[str, list[Ingredient]] = {}
    for ing in ingredients:
        groups.setdefault(ing.group or "Principal", []).append(ing)
    show_group_headings = len(groups) > 1
    for grp_name, items in groups.items():
        if show_group_headings or grp_name != "Principal":
            lines.append(f"### {grp_name}")
        lines.extend(_format_ingredient_line(ing) for ing in items)
    lines.append("")


def _append_temperatures_section(lines: list[str], temperatures: list[TemperaturePoint]) -> None:
    """Append thermal control points section."""
    if not temperatures:
        return
    lines.append("## Control de Temperaturas")
    for tp in temperatures:
        note_part = f" ({tp.notes})" if tp.notes else ""
        lines.append(f"- **{tp.stage}:** {tp.temp_c:g} °C{note_part}")
    lines.append("")


def _format_step_meta(step: RecipeStep) -> str:
    """Format duration and temperature metadata badge for a recipe step."""
    meta_bits: list[str] = []
    if step.duration_minutes:
        meta_bits.append(f"⏱ {step.duration_minutes} min")
    if step.temp_c is not None:
        meta_bits.append(f"🌡 {step.temp_c:g} °C")
    return f" `[{' | '.join(meta_bits)}]`" if meta_bits else ""


def _append_steps_section(lines: list[str], steps: list[RecipeStep]) -> None:
    """Append ordered procedure steps section."""
    if not steps:
        return
    lines.append("## Procedimiento Paso a Paso")
    for step in sorted(steps, key=lambda s: s.order):
        header_bits = [f"{step.order}."]
        if step.title:
            header_bits.append(f"**{step.title}**")
        lines.append(f"{' '.join(header_bits)}{_format_step_meta(step)}")
        lines.append(f"   {step.instruction}")
        if step.critical_point:
            lines.append(f"   > **PCC / Tip:** {step.critical_point}")
        lines.append("")


def _append_notes_section(lines: list[str], heading: str, body: str) -> None:
    """Append a plain prose section when non-empty."""
    if not body:
        return
    lines.extend([heading, body, ""])


def _append_iterations_section(lines: list[str], iterations: list[IterationEntry]) -> None:
    """Append R&D culinary iteration log entries."""
    if not iterations:
        return
    lines.append("## Historial de Iteraciones (I+D)")
    for it in iterations:
        lines.append(f"- **{it.version}** ({it.date}): {it.changes}")
        if it.next_steps:
            lines.append(f"  - *Siguiente prueba:* {it.next_steps}")
    lines.append("")


def _append_allergens_section(lines: list[str], recipe: Recipe) -> None:
    """Append EU-14 allergen summary and validated substitutions section."""
    if not recipe.allergens and not recipe.substitutions:
        return
    lines.append("## Alérgenos (EU-14) y Sustituciones")
    if recipe.allergens:
        labels = ", ".join(f"{a.label} ({a.short_code})" for a in recipe.allergens)
        lines.append(f"- **Alérgenos presentes:** {labels}")
    for sub in recipe.substitutions:
        lines.append(
            f"- **{sub.ingredient_name}** ({sub.allergen_label}): {sub.substitute} — *{sub.ratio}*"
        )
    lines.append("")


def render_recipe_markdown(recipe: Recipe) -> str:
    """Render a full Obsidian-compatible Markdown (.md) document with YAML Frontmatter."""
    enriched = (
        recipe if (recipe.allergens or not recipe.ingredients) else enrich_recipe_allergens(recipe)
    )
    frontmatter_str = yaml.safe_dump(
        enriched.model_dump(),
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=100,
    ).strip()

    lines: list[str] = ["---", frontmatter_str, "---", "", f"# {enriched.title}"]
    if enriched.subtitle:
        lines.append(f"*{enriched.subtitle}*")
    lines.append("")

    t = enriched.timings
    lines.append(
        f"**Categoría:** {enriched.category} | "
        f"**Dificultad:** {'★' * enriched.difficulty}{'☆' * (5 - enriched.difficulty)} ({enriched.difficulty}/5) | "
        f"**Rendimiento:** {enriched.servings:g} {enriched.yield_unit}"
    )
    lines.append(
        f"**Tiempos:** Prep: {t.prep_minutes} min · Cocción: {t.cook_minutes} min · "
        f"Reposo: {t.rest_minutes} min ({t.rest_notes or 'sin notas'})"
    )
    lines.append("")

    _append_utensils_section(lines, enriched.utensils)
    _append_subrecipes_section(lines, enriched.subrecipes)
    _append_ingredients_section(lines, enriched.ingredients)
    _append_allergens_section(lines, enriched)
    _append_temperatures_section(lines, enriched.temperatures)
    _append_steps_section(lines, enriched.steps)
    _append_notes_section(lines, "## Emplatado y Servicio", enriched.plating_notes)
    _append_notes_section(lines, "## Notas Técnicas del Chef", enriched.chef_notes)
    _append_iterations_section(lines, enriched.iterations)

    return "\n".join(lines).rstrip() + "\n"


def _extract_frontmatter(
    content: str, strict_yaml: bool
) -> tuple[dict[str, Any] | None, str, bool]:
    """Parse optional YAML frontmatter block and return (data_dict, body_text, has_frontmatter)."""
    match = re.match(r"^---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n(.*))?$", content, re.DOTALL)
    if not match:
        return {}, content.strip(), False

    yaml_text = match.group(1)
    body_text = (match.group(2) or "").strip()
    try:
        loaded = yaml.safe_load(yaml_text) or {}
    except Exception:
        return (None, body_text, True) if strict_yaml else ({}, body_text, True)

    if not isinstance(loaded, dict):
        return (None, body_text, True) if strict_yaml else ({}, body_text, True)
    return loaded, body_text, True


def parse_recipe_markdown_text(
    content: str,
    fallback_slug: str = "receta",
    strict_yaml: bool = False,
) -> Recipe | None:
    """Parse raw Markdown + YAML frontmatter in memory into a validated Recipe."""
    data, body_text, has_frontmatter = _extract_frontmatter(content, strict_yaml)
    if data is None:
        return None

    data.setdefault("id", fallback_slug)
    if not data.get("id"):
        data["id"] = fallback_slug
    if not data.get("title"):
        data["title"] = fallback_slug.replace("-", " ").title()
    if not data.get("chef_notes") and body_text and not has_frontmatter:
        data["chef_notes"] = body_text

    try:
        validated = Recipe.model_validate(data)
        return enrich_recipe_allergens(validated)
    except Exception:
        if strict_yaml:
            return None
        raise


def parse_recipe_markdown(filepath: Path) -> Recipe | None:
    """Read and validate a recipe Markdown file with YAML frontmatter."""
    if not filepath.exists():
        return None
    return parse_recipe_markdown_text(
        filepath.read_text(encoding="utf-8"), fallback_slug=filepath.stem
    )


def list_recipes() -> list[Recipe]:
    """List all recipe Markdown files sorted by filename."""
    ensure_directories()
    recipes: list[Recipe] = []
    for path in sorted(RECIPES_DIR.glob("*.md")):
        recipe = parse_recipe_markdown(path)
        if recipe:
            recipes.append(recipe)
    return recipes


def get_recipe(recipe_id: str) -> Recipe | None:
    """Load a single recipe Markdown file by slug."""
    ensure_directories()
    return parse_recipe_markdown(RECIPES_DIR / f"{recipe_id}.md")


def _allocate_markdown_slug(title: str, previous_id: str | None) -> str:
    """Generate a unique filename slug for a recipe Markdown file."""
    base_slug = slugify(title)
    candidate = base_slug
    counter = 2
    while (RECIPES_DIR / f"{candidate}.md").exists() and candidate != previous_id:
        candidate = f"{base_slug}-{counter}"
        counter += 1
    return candidate


def save_recipe(recipe: Recipe, previous_id: str | None = None) -> Recipe:
    """Persist a Recipe as Markdown + YAML frontmatter on disk."""
    ensure_directories()
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M")
    if not recipe.id:
        recipe.id = _allocate_markdown_slug(recipe.title, previous_id)

    if not recipe.created_at:
        recipe.created_at = now_iso
    recipe.updated_at = now_iso

    for idx, step in enumerate(recipe.steps, start=1):
        step.order = idx

    if previous_id and previous_id != recipe.id:
        old_path = RECIPES_DIR / f"{previous_id}.md"
        if old_path.exists():
            old_path.unlink()

    (RECIPES_DIR / f"{recipe.id}.md").write_text(render_recipe_markdown(recipe), encoding="utf-8")
    return recipe


def delete_recipe(recipe_id: str) -> bool:
    """Delete a recipe Markdown file by slug."""
    ensure_directories()
    target_path = RECIPES_DIR / f"{recipe_id}.md"
    if not target_path.exists():
        return False
    target_path.unlink()
    return True


def load_utensils() -> list[UtensilCatalogItem]:
    """Load utensils catalog from YAML file."""
    ensure_directories()
    if not UTENSILS_FILE.exists():
        return []
    raw = yaml.safe_load(UTENSILS_FILE.read_text(encoding="utf-8")) or []
    return [UtensilCatalogItem.model_validate(item) for item in raw]


def save_utensils(items: list[UtensilCatalogItem]) -> list[UtensilCatalogItem]:
    """Save utensils catalog to YAML file."""
    ensure_directories()
    for item in items:
        if not item.id:
            item.id = slugify(item.name)
    data = [item.model_dump() for item in items]
    UTENSILS_FILE.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )
    return items
