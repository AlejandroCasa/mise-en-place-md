// ============================================================================
// Mise en Place MD — REST API Client
// ============================================================================

import { buildRecipeQueryParams } from "./state.js";

export async function fetchRecipes(filters = {}, { signal } = {}) {
  const qs = buildRecipeQueryParams(filters).toString();
  const url = qs ? `/api/recipes?${qs}` : "/api/recipes";
  return fetch(url, { signal });
}

export async function fetchBootstrapData() {
  const [recipesRes, utensilsRes] = await Promise.all([
    fetch("/api/recipes"),
    fetch("/api/utensils"),
  ]);
  if (!recipesRes.ok || !utensilsRes.ok) {
    throw new Error("API bootstrap failed");
  }
  return {
    recipes: await recipesRes.json(),
    utensils: await utensilsRes.json(),
  };
}

export async function fetchWineSuggestion(recipeId, { preferTags = false } = {}) {
  const qs = preferTags ? "?prefer_tags=true" : "";
  return fetch(`/api/recipes/${encodeURIComponent(recipeId)}/wine-suggestion${qs}`);
}

export async function previewWineSuggestion(payload) {
  return fetch("/api/wine-suggestion/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function saveRecipePayload(recipe, originalId = null) {
  const url = originalId
    ? `/api/recipes/${encodeURIComponent(originalId)}`
    : "/api/recipes";
  const method = originalId ? "PUT" : "POST";
  return fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(recipe),
  });
}

export async function deleteRecipeById(recipeId) {
  return fetch(`/api/recipes/${encodeURIComponent(recipeId)}`, {
    method: "DELETE",
  });
}

export async function setRecipeTested(recipeId, tested) {
  return fetch(`/api/recipes/${encodeURIComponent(recipeId)}/tested`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tested: Boolean(tested) }),
  });
}

export async function fetchAIQuotaStatus() {
  return fetch("/api/ai/quota");
}

export async function improveTextWithAI(payload) {
  return fetch("/api/ai/improve-text", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function fetchRecipeMarkdown(recipeId) {
  return fetch(`/api/recipes/${encodeURIComponent(recipeId)}/markdown`);
}

export async function fetchRecipeJsonLd(recipeId, { download = true } = {}) {
  const qs = download ? "?download=true" : "";
  return fetch(`/api/recipes/${encodeURIComponent(recipeId)}/jsonld${qs}`);
}

export async function saveRecipeMarkdown(recipeId, content) {
  return fetch(`/api/recipes/${encodeURIComponent(recipeId)}/markdown`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  });
}

export async function fetchUtensils() {
  return fetch("/api/utensils");
}

export async function saveUtensilsCatalog(utensils) {
  return fetch("/api/utensils", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(utensils),
  });
}

export async function createCatalogUtensil(utensil) {
  return fetch("/api/utensils", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(utensil),
  });
}

export async function uploadMediaFile(file) {
  const formData = new FormData();
  formData.append("file", file);
  return fetch("/api/upload", { method: "POST", body: formData });
}

export async function fetchCellarBottles() {
  return fetch("/api/cellar/bottles");
}

export async function fetchRecipesForCellarBottle(wineSlug) {
  return fetch(`/api/cellar/bottles/${encodeURIComponent(wineSlug)}/recipes`);
}

export async function buildMenuPlan(courses, serviceTime) {
  return fetch("/api/menu-plan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ courses, service_time: serviceTime }),
  });
}

export async function quickCaptureRecipe(rawText, category = "Principal", save = false) {
  return fetch("/api/recipes/quick-capture", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ raw_text: rawText, category, save }),
  });
}

export async function exportBundleZip() {
  return fetch("/api/export/bundle");
}

export async function importBundleZip(file) {
  const formData = new FormData();
  formData.append("file", file);
  return fetch("/api/import/bundle", { method: "POST", body: formData });
}

export async function fetchPairingLinks() {
  return fetch("/api/pairing/links");
}

export async function syncPairingLinks() {
  return fetch("/api/pairing/sync", { method: "POST" });
}

export async function fetchLarderFefoSuggestions({
  minCoveragePct = 80,
  expiryHours = 48,
  requireExpiring = true,
  limit = 20,
} = {}) {
  const params = new URLSearchParams({
    min_coverage_pct: String(minCoveragePct),
    expiry_hours: String(expiryHours),
    require_expiring: requireExpiring ? "true" : "false",
    limit: String(limit),
  });
  return fetch(`/api/larder/fefo-suggestions?${params.toString()}`);
}

export async function markRecipeCooked(
  recipeId,
  { servings = null, deductLarder = true, idempotencyKey = null, notes = "" } = {}
) {
  const payload = {
    deduct_larder: Boolean(deductLarder),
    notes: String(notes || ""),
  };
  if (servings !== null && servings !== undefined && Number(servings) > 0) {
    payload.servings = Number(servings);
  }
  if (idempotencyKey) {
    payload.idempotency_key = String(idempotencyKey);
  }
  return fetch(`/api/recipes/${encodeURIComponent(recipeId)}/cook`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function fetchImportTemplate({ format = "markdown", download = false } = {}) {
  const params = new URLSearchParams({
    format: String(format || "markdown"),
    download: download ? "true" : "false",
  });
  return fetch(`/api/recipes/import/template?${params.toString()}`);
}

export async function importRecipes({ items, dryRun = true, onConflict = "rename" }) {
  return fetch("/api/recipes/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      items: Array.isArray(items) ? items : [],
      dry_run: Boolean(dryRun),
      on_conflict: String(onConflict || "rename"),
    }),
  });
}
