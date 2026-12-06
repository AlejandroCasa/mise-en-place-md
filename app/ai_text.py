"""Google Gemini text-improvement helper for technical culinary descriptions."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Literal

ImproveField = Literal["subtitle", "plating_notes", "chef_notes"]


class AIConfigurationError(RuntimeError):
    """Raised when the Gemini API key or configuration is missing."""


class AIProviderError(RuntimeError):
    """Raised when the upstream Gemini API returns an error or invalid payload."""


_FIELD_INSTRUCTIONS: dict[ImproveField, str] = {
    "subtitle": (
        "Reescribe y mejora este subtítulo gastronómico de una ficha técnica culinaria. "
        "Debe ser UNA sola frase concisa (12 a 24 palabras), precisa, evocadora y técnica "
        "(mencionando texturas, cocciones o contrastes clave), sin comillas ni Markdown."
    ),
    "plating_notes": (
        "Reescribe y mejora estas notas de emplatado, acabado y pase para una ficha técnica. "
        "Devuelve 2 a 4 frases claras y accionables en español (temperatura de vajilla, disposición, "
        "acabado final y servicio), sin viñetas ni Markdown."
    ),
    "chef_notes": (
        "Reescribe y mejora estas notas técnicas del chef para una ficha técnica culinaria. "
        "Devuelve 2 a 4 frases precisas en español sobre puntos críticos, variantes, conservación "
        "o regeneración, sin viñetas ni Markdown."
    ),
}


def resolve_ai_api_key(configured_key: str) -> str:
    """Resolve Gemini API key from MISE_AI_API_KEY or fallback GEMINI_API_KEY."""
    if configured_key and configured_key.strip():
        return configured_key.strip()
    return os.getenv("GEMINI_API_KEY", "").strip()


def _clean_items(values: list[str] | None, limit: int) -> str:
    """Join non-empty stripped values up to limit as comma-separated prose."""
    if not values:
        return ""
    cleaned = [item.strip() for item in values if item.strip()]
    return ", ".join(cleaned[:limit])


def _format_context_block(
    *,
    title: str,
    category: str,
    techniques: list[str] | None,
    ingredients: list[str] | None,
) -> str:
    """Format recipe metadata lines for the culinary prompt context."""
    entries = (
        ("Plato", title.strip()),
        ("Categoría", category.strip()),
        ("Técnicas", _clean_items(techniques, 8)),
        ("Ingredientes principales", _clean_items(ingredients, 12)),
    )
    lines = [f"- {label}: {val}" for label, val in entries if val]
    return "\n".join(lines) if lines else "- Sin contexto adicional"


def build_improvement_prompt(
    *,
    field: ImproveField,
    text: str,
    title: str = "",
    category: str = "",
    techniques: list[str] | None = None,
    ingredients: list[str] | None = None,
) -> str:
    """Build a concise, context-aware Spanish culinary editing prompt."""
    context_block = _format_context_block(
        title=title,
        category=category,
        techniques=techniques,
        ingredients=ingredients,
    )
    instruction = _FIELD_INSTRUCTIONS[field]
    source_text = (
        text.strip()
        or "(Texto vacío: redacta una propuesta inicial basada en el contexto del plato)"
    )

    return (
        "Eres un jefe de cocina y editor técnico gastronómico en español (es-ES).\n"
        f"{instruction}\n"
        "Devuelve ÚNICAMENTE el texto mejorado, sin introducciones, sin explicaciones y sin comillas envolventes.\n\n"
        f"Contexto de la receta:\n{context_block}\n\n"
        f"Texto original del usuario:\n{source_text}"
    )


def _extract_gemini_text(raw: str) -> str:
    """Parse and validate Gemini generateContent JSON payload."""
    try:
        data = json.loads(raw)
        candidates = data.get("candidates") or []
        parts = candidates[0]["content"]["parts"]
        improved = "".join(str(p.get("text", "")) for p in parts).strip()
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AIProviderError("Respuesta inesperada de Gemini API.") from exc

    if not improved:
        raise AIProviderError("Gemini API devolvió una respuesta vacía.")
    return improved


def improve_culinary_text(
    *,
    field: ImproveField,
    text: str,
    api_key: str,
    model: str = "gemini-2.5-flash",
    api_base_url: str = "https://generativelanguage.googleapis.com/v1beta",
    title: str = "",
    category: str = "",
    techniques: list[str] | None = None,
    ingredients: list[str] | None = None,
    timeout_seconds: float = 20.0,
) -> tuple[str, str]:
    """Call Google Gemini generateContent API and return (improved_text, model_used)."""
    resolved_key = resolve_ai_api_key(api_key)
    if not resolved_key:
        raise AIConfigurationError(
            "Falta configurar MISE_AI_API_KEY (o GEMINI_API_KEY) en el archivo .env para usar 'Mejora mi texto'."
        )

    base = api_base_url.rstrip("/")
    if not base.startswith("https://"):
        raise AIConfigurationError("MISE_AI_API_BASE_URL debe usar HTTPS.")

    prompt = build_improvement_prompt(
        field=field,
        text=text,
        title=title,
        category=category,
        techniques=techniques,
        ingredients=ingredients,
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.5, "maxOutputTokens": 320},
    }
    req = urllib.request.Request(
        url=f"{base}/models/{model}:generateContent",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": resolved_key},
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:  # nosec B310
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise AIProviderError(
            f"Error de Gemini API (HTTP {exc.code}). Revisa tu clave o cuota."
        ) from exc
    except urllib.error.URLError as exc:
        raise AIProviderError("No se pudo conectar con Gemini API.") from exc

    return _extract_gemini_text(raw), model
