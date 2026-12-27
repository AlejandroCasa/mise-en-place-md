"""Hardened portable .zip backup/restore bundle engine (anti zip-slip & zip-bomb)."""

from __future__ import annotations

import io
import json
import stat
import zipfile
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Protocol

import yaml

from app.models import BundleImportResponse, Recipe, UtensilCatalogItem
from app.storage import parse_recipe_markdown_text, render_recipe_markdown, slugify

MAX_BUNDLE_ENTRIES = 1000
MAX_ENTRY_UNCOMPRESSED_BYTES = 2 * 1024 * 1024  # 2 MiB per file
MAX_TOTAL_UNCOMPRESSED_BYTES = 25 * 1024 * 1024  # 25 MiB total
MAX_COMPRESSION_RATIO = 100.0
_READ_CHUNK_SIZE = 64 * 1024


class BundleRepository(Protocol):
    """Repository interface consumed by bundle import/export helpers."""

    def list_recipes(self, *, limit: int = 500) -> list[Recipe]: ...

    def list_utensils(self) -> list[UtensilCatalogItem]: ...

    def save_utensils(self, items: list[UtensilCatalogItem]) -> list[UtensilCatalogItem]: ...

    def save_recipe(self, recipe: Recipe, previous_slug: str | None = None) -> Recipe: ...


class BundleSecurityError(ValueError):
    """Raised when a .zip bundle violates path-traversal, zip-bomb, or format rules."""


class BundleTooLargeError(ValueError):
    """Raised when a .zip bundle exceeds size limits (HTTP 413)."""


def export_recipes_bundle(recipes: list[Recipe], utensils: list[UtensilCatalogItem]) -> bytes:
    """Serialize recipes (.md + YAML), utensils.yaml, iterations.json, and manifest.json into a .zip."""
    buf = io.BytesIO()
    total_iterations = sum(len(r.iterations) for r in recipes)
    iterations_index = [
        {"recipe_slug": r.id, "iterations": [it.model_dump() for it in r.iterations]}
        for r in sorted(recipes, key=lambda item: item.id)
        if r.iterations
    ]
    manifest = {
        "format_version": "1.0",
        "exported_at": datetime.now(UTC).isoformat(),
        "recipe_count": len(recipes),
        "utensil_count": len(utensils),
        "iteration_count": total_iterations,
    }
    utensils_yaml = yaml.safe_dump(
        [u.model_dump() for u in utensils],
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )

    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("utensils.yaml", utensils_yaml)
        zf.writestr("iterations.json", json.dumps(iterations_index, ensure_ascii=False, indent=2))
        for recipe in sorted(recipes, key=lambda item: item.id):
            safe_slug = slugify(recipe.id or recipe.title)
            zf.writestr(f"recipes/{safe_slug}.md", render_recipe_markdown(recipe))
    return buf.getvalue()


def _is_symlink_entry(info: zipfile.ZipInfo) -> bool:
    """Detect POSIX symlink mode bits stored in zip external_attr."""
    mode = (info.external_attr >> 16) & 0o170000
    return stat.S_ISLNK(mode)


_ROOT_MANIFEST_FILES = frozenset({"manifest.json", "utensils.yaml", "iterations.json"})


def _is_valid_recipe_member(posix_path: PurePosixPath) -> bool:
    """Return True when posix_path matches recipes/<slug>.md without hidden/empty segments."""
    if len(posix_path.parts) != 2 or posix_path.parts[0] != "recipes":
        return False
    return (
        posix_path.suffix.lower() == ".md"
        and posix_path.stem not in {"", ".", ".."}
        and not posix_path.name.startswith(".")
    )


def _validate_archive_entry_path(raw_name: str) -> str:
    """Validate zip member path strictly against zip-slip, traversal, and disallowed files."""
    if not raw_name or "\x00" in raw_name or "\\" in raw_name:
        raise BundleSecurityError(f"Ruta inválida en el archivo ZIP: '{raw_name}'.")
    if raw_name.startswith("/") or ":" in raw_name:
        raise BundleSecurityError(f"Ruta absoluta no permitida en el ZIP: '{raw_name}'.")

    posix_path = PurePosixPath(raw_name)
    if any(part in ("..", "") for part in posix_path.parts):
        raise BundleSecurityError(f"Intento de path traversal detectado en ZIP: '{raw_name}'.")
    if raw_name in _ROOT_MANIFEST_FILES or _is_valid_recipe_member(posix_path):
        return raw_name
    raise BundleSecurityError(f"Entrada no permitida en el paquete de respaldo: '{raw_name}'.")


def _enforce_entry_budget(
    filename: str,
    byte_count: int,
    remaining_budget: int,
    max_entry_bytes: int,
    compress_size: int,
) -> None:
    """Reject oversized archive entries and extreme compression ratios (zip bombs)."""
    if byte_count > max_entry_bytes:
        raise BundleTooLargeError(
            f"La entrada '{filename}' supera el límite por archivo ({max_entry_bytes} bytes)."
        )
    if byte_count > remaining_budget:
        raise BundleTooLargeError("El paquete ZIP descomprimido supera el límite máximo permitido.")
    if (
        compress_size > 0
        and byte_count > 1024 * 1024
        and (byte_count / compress_size) > MAX_COMPRESSION_RATIO
    ):
        raise BundleSecurityError("Posible zip bomb detectado por ratio de compresión anómalo.")


def _read_bounded_zip_entry(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    remaining_budget: int,
    max_entry_bytes: int,
) -> bytes:
    """Stream-decompress one zip entry while strictly enforcing per-file and total byte caps."""
    _enforce_entry_budget(
        info.filename,
        info.file_size,
        remaining_budget,
        max_entry_bytes,
        info.compress_size,
    )

    chunks: list[bytes] = []
    read_total = 0
    with zf.open(info, "r") as stream:
        while chunk := stream.read(_READ_CHUNK_SIZE):
            read_total += len(chunk)
            _enforce_entry_budget(
                info.filename,
                read_total,
                remaining_budget,
                max_entry_bytes,
                info.compress_size,
            )
            chunks.append(chunk)
    return b"".join(chunks)


def _extract_bundle_texts(
    raw_bytes: bytes,
    *,
    max_entries: int,
    max_entry_bytes: int,
    max_total_bytes: int,
) -> tuple[str | None, list[tuple[str, str]]]:
    """Validate zip archive and extract utensils YAML + (slug, markdown) pairs safely."""
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r")
    except zipfile.BadZipFile as exc:
        raise BundleSecurityError("El archivo subido no es un paquete ZIP válido.") from exc

    utensils_text: str | None = None
    recipe_docs: list[tuple[str, str]] = []
    remaining_budget = max_total_bytes

    with zf_ctx as zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if len(infos) > max_entries:
            raise BundleTooLargeError(
                f"El paquete contiene demasiados archivos (máximo {max_entries})."
            )
        for info in infos:
            if _is_symlink_entry(info):
                raise BundleSecurityError(
                    f"Enlace simbólico rechazado por seguridad en ZIP: '{info.filename}'."
                )
            clean_name = _validate_archive_entry_path(info.filename)
            entry_bytes = _read_bounded_zip_entry(zf, info, remaining_budget, max_entry_bytes)
            remaining_budget -= len(entry_bytes)
            text = entry_bytes.decode("utf-8", errors="strict")

            if clean_name == "utensils.yaml":
                utensils_text = text
            elif clean_name.startswith("recipes/"):
                stem = PurePosixPath(clean_name).stem
                recipe_docs.append((stem, text))

    return utensils_text, recipe_docs


def _parse_utensils_yaml(utensils_text: str | None) -> list[UtensilCatalogItem]:
    """Parse and validate utensils.yaml content safely."""
    if utensils_text is None or not utensils_text.strip():
        return []
    try:
        loaded = yaml.safe_load(utensils_text)
    except yaml.YAMLError as exc:
        raise BundleSecurityError("utensils.yaml contiene YAML inválido.") from exc
    if loaded is None:
        return []
    if not isinstance(loaded, list):
        raise BundleSecurityError("utensils.yaml debe contener una lista YAML válida.")
    try:
        return [UtensilCatalogItem.model_validate(item) for item in loaded]
    except Exception as exc:
        raise BundleSecurityError(
            "utensils.yaml contiene utensilios con esquema inválido."
        ) from exc


def _order_recipes_topologically(recipes: list[Recipe]) -> list[Recipe]:
    """Order sub-recipes and dependency leaves before parent recipes for clean DAG links."""
    by_id = {r.id: r for r in recipes}
    ordered: list[Recipe] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(rec: Recipe) -> None:
        if rec.id in visited or rec.id in visiting:
            return
        visiting.add(rec.id)
        for sr in rec.subrecipes:
            child = by_id.get(sr.recipe_id)
            if child is not None:
                visit(child)
        visiting.remove(rec.id)
        visited.add(rec.id)
        ordered.append(rec)

    for rec in sorted(recipes, key=lambda item: (not item.is_subrecipe, item.id)):
        visit(rec)
    return ordered


def _parse_bundle_recipes(recipe_docs: list[tuple[str, str]]) -> list[Recipe]:
    """Parse and validate all recipe Markdown documents from a bundle."""
    parsed_recipes: list[Recipe] = []
    for fallback_slug, md_text in recipe_docs:
        recipe = parse_recipe_markdown_text(md_text, fallback_slug=fallback_slug, strict_yaml=True)
        if recipe is None:
            raise BundleSecurityError(
                f"No se pudo validar el Markdown/YAML de 'recipes/{fallback_slug}.md'."
            )
        parsed_recipes.append(recipe.model_copy(update={"id": slugify(recipe.id or fallback_slug)}))
    return parsed_recipes


def _persist_bundle_contents(
    repository: BundleRepository,
    utensils: list[UtensilCatalogItem],
    parsed_recipes: list[Recipe],
) -> tuple[list[str], int]:
    """Persist restored utensils first and recipes in topological DAG order."""
    if utensils:
        repository.save_utensils(utensils)

    imported_slugs: list[str] = []
    iterations_count = 0
    for recipe in _order_recipes_topologically(parsed_recipes):
        saved = repository.save_recipe(recipe, previous_slug=recipe.id)
        imported_slugs.append(saved.id)
        iterations_count += len(saved.iterations)
    return imported_slugs, iterations_count


def import_recipes_bundle(
    raw_bytes: bytes,
    repository: BundleRepository,
    *,
    max_compressed_bytes: int = 10 * 1024 * 1024,
    max_entries: int = MAX_BUNDLE_ENTRIES,
    max_entry_bytes: int = MAX_ENTRY_UNCOMPRESSED_BYTES,
    max_total_bytes: int = MAX_TOTAL_UNCOMPRESSED_BYTES,
) -> BundleImportResponse:
    """Validate and restore recipes, utensils, and iterations from a hardened .zip bundle."""
    if not raw_bytes:
        raise BundleSecurityError("El archivo ZIP subido está vacío.")
    if len(raw_bytes) > max_compressed_bytes:
        raise BundleTooLargeError(
            f"El paquete ZIP supera el límite permitido ({max_compressed_bytes} bytes)."
        )

    try:
        utensils_text, recipe_docs = _extract_bundle_texts(
            raw_bytes,
            max_entries=max_entries,
            max_entry_bytes=max_entry_bytes,
            max_total_bytes=max_total_bytes,
        )
    except UnicodeDecodeError as exc:
        raise BundleSecurityError("Los ficheros del ZIP deben estar codificados en UTF-8.") from exc

    utensils = _parse_utensils_yaml(utensils_text)
    parsed_recipes = _parse_bundle_recipes(recipe_docs)
    imported_slugs, iterations_count = _persist_bundle_contents(
        repository,
        utensils,
        parsed_recipes,
    )
    warnings = (
        ["El paquete ZIP no contenía recetas ni utensilios para restaurar."]
        if not utensils and not parsed_recipes
        else []
    )

    return BundleImportResponse(
        recipes_imported=len(imported_slugs),
        utensils_imported=len(utensils),
        iterations_imported=iterations_count,
        imported_recipe_slugs=imported_slugs,
        warnings=warnings,
    )
