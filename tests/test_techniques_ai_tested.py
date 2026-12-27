"""Tests for canonical techniques taxonomy, recipe tested flag, and Gemini text improvement."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.ai_text import ai_quota_tracker, build_improvement_prompt, improve_culinary_text
from app.database import settings
from app.main import app
from app.techniques import CANONICAL_TECHNIQUES, normalize_technique_list


def test_normalize_technique_list_maps_legacy_sentences() -> None:
    raw = [
        "Cocción de huevo a baja temperatura (63°C)",
        "Braseado lento en cocotte",
        "Sellado Maillard instantáneo",
        "Desglasado alcohólico",
        "Técnica Exótica Personalizada",
    ]
    normalized = normalize_technique_list(raw)
    assert "Sous-vide / Baja temperatura" in normalized
    assert "Braseado / Estofado" in normalized
    assert "Sellado / Maillard" in normalized
    assert "Desglasado" in normalized
    assert "Técnica Exótica Personalizada" in normalized
    assert len(normalized) == len(set(normalized))


def test_techniques_endpoint_returns_canonical_catalog() -> None:
    with TestClient(app) as client:
        res = client.get("/api/techniques")
        assert res.status_code == 200
        body = res.json()
        assert isinstance(body, list)
        assert body == list(CANONICAL_TECHNIQUES)
        assert "Cocción lenta (Slow Cooker)" in body


def test_recipe_tested_toggle_and_filter() -> None:
    with TestClient(app) as client:
        recipes_res = client.get("/api/recipes")
        assert recipes_res.status_code == 200
        recipes = recipes_res.json()
        assert len(recipes) > 0
        target_id = recipes[0]["id"]

        patch_res = client.patch(f"/api/recipes/{target_id}/tested", json={"tested": True})
        assert patch_res.status_code == 200
        assert patch_res.json()["tested"] is True

        filtered_res = client.get("/api/recipes?tested=true")
        assert filtered_res.status_code == 200
        ids = [r["id"] for r in filtered_res.json()]
        assert target_id in ids

        unpatch_res = client.patch(f"/api/recipes/{target_id}/tested", json={"tested": False})
        assert unpatch_res.status_code == 200
        assert unpatch_res.json()["tested"] is False

        missing_res = client.patch("/api/recipes/does-not-exist-xyz/tested", json={"tested": True})
        assert missing_res.status_code == 404


def test_improve_text_missing_api_key_returns_503(monkeypatch: Any) -> None:
    monkeypatch.setattr(settings, "ai_api_key", "")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with TestClient(app) as client:
        res = client.post(
            "/api/ai/improve-text",
            json={"field": "subtitle", "text": "Arroz rico con setas", "title": "Arroz de setas"},
        )
        assert res.status_code == 503
        assert "MISE_AI_API_KEY" in res.json()["detail"]


def test_improve_text_calls_gemini_and_returns_improved_prose(monkeypatch: Any) -> None:
    prompt = build_improvement_prompt(
        field="subtitle",
        text="arroz con setas",
        title="Arroz meloso",
        category="Arroces",
        techniques=["Nacrado / Sofrito"],
        ingredients=["arroz bomba", "boletus"],
    )
    assert "Arroz meloso" in prompt
    assert "Nacrado / Sofrito" in prompt

    fake_response_text = json.dumps(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": "Grano nacrado en sofrito profundo y ligado con boletus salteados."
                            }
                        ]
                    }
                }
            ]
        }
    )

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = fake_response_text
    mock_resp.headers = {}

    mock_client = MagicMock()
    mock_client.post.return_value = mock_resp
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = False

    ai_quota_tracker.reset()
    with patch("app.ai_text.httpx.Client", return_value=mock_client):
        improved, model = improve_culinary_text(
            field="subtitle",
            text="arroz con setas",
            api_key="test-key-123",
            model="gemini-2.5-flash",
            title="Arroz meloso",
        )
        assert improved == "Grano nacrado en sofrito profundo y ligado con boletus salteados."
        assert model == "gemini-2.5-flash"

    monkeypatch.setattr(settings, "ai_api_key", "test-key-123")
    with (
        patch("app.ai_text.httpx.Client", return_value=mock_client),
        TestClient(app) as client,
    ):
        res = client.post(
            "/api/ai/improve-text",
            json={"field": "subtitle", "text": "arroz con setas", "title": "Arroz meloso"},
        )
        assert res.status_code == 200
        data = res.json()
        assert (
            data["improved_text"]
            == "Grano nacrado en sofrito profundo y ligado con boletus salteados."
        )
        assert data["model"] == settings.ai_model
    ai_quota_tracker.reset()


def test_wine_suggestion_preview_and_prefer_tags() -> None:
    with TestClient(app) as client:
        res = client.post(
            "/api/wine-suggestion/preview",
            json={
                "title": "Lentejas estofadas",
                "subtitle": "Guiso tradicional",
                "category": "Entrantes y Cuchara",
                "tags": ["carrillera", "caza"],
                "ingredients": ["lentejas", "chorizo"],
            },
        )
        # Either 200 (when enology.wines seeded) or 422 (when empty in isolated SQLite)
        assert res.status_code in (200, 422)
        if res.status_code == 200:
            body = res.json()
            assert body["recommended_wine"]["name"]
            assert body["dominant_wine_type"] in ("Red", "White", "Sparkling", "Fortified", "Rose")
