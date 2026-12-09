// ============================================================================
// Mise en Place MD — Pantry Quick Bar, Dropdowns & Server-Side Filters
// ============================================================================

import * as api from "./api.js";
import { EU_14_ALLERGENS } from "./allergens.js";
import { CANONICAL_TECHNIQUES } from "./constants.js";
import { renderRecipeList } from "./recipe-list.js";
import {
  escapeHtml,
  extractTopPantryTerms,
  filterAndSortRecipes,
  sortCategoriesCanonical,
  state,
} from "./state.js";

let activeFilterController = null;
let filterDebounceTimer = null;

export function renderPantryQuickBar() {
  const bar = document.getElementById("pantry-quick-bar");
  if (!bar) return;
  const terms = extractTopPantryTerms(state.allRecipes, 8);
  if (terms.length === 0) {
    bar.innerHTML = "";
    return;
  }
  bar.innerHTML = `
    <div class="pantry-bar-head">
      <span>¿Qué cocino hoy?</span>
      ${
        state.pantrySelection.size > 0
          ? `<button type="button" data-action="clear-pantry-chips" class="pantry-clear-btn">Limpiar (${state.pantrySelection.size})</button>`
          : `<span style="color:var(--ink-muted);">Pulsa ingredientes</span>`
      }
    </div>
    <div class="pantry-chips">
      ${terms
        .map((term) => {
          const active = state.pantrySelection.has(term);
          return `<button type="button" data-action="toggle-pantry-chip" data-term="${escapeHtml(term)}" class="pantry-chip ${active ? "is-active" : ""}">${escapeHtml(term)}</button>`;
        })
        .join("")}
    </div>
  `;
}

export function populateFilterDropdowns() {
  const catSelect = document.getElementById("filter-category");
  const utSelect = document.getElementById("filter-utensil");
  const techSelect = document.getElementById("filter-technique");
  if (!catSelect || !utSelect || !techSelect) return;

  const currentCat = catSelect.value;
  const currentUt = utSelect.value;
  const currentTech = techSelect.value;

  const categories = sortCategoriesCanonical(
    Array.from(new Set(state.allRecipes.map((r) => r.category).filter(Boolean)))
  );
  catSelect.innerHTML =
    `<option value="">Todas</option>` +
    categories
      .map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`)
      .join("");
  catSelect.value = currentCat;

  const sortedUtensils = [...state.utensilsCatalog].sort((a, b) =>
    a.name.localeCompare(b.name)
  );
  utSelect.innerHTML =
    `<option value="">Cualquiera</option>` +
    sortedUtensils
      .map(
        (u) =>
          `<option value="${escapeHtml(u.id)}">${escapeHtml(u.name)}${
            u.owned ? "" : " (sin disp.)"
          }</option>`
      )
      .join("");
  utSelect.value = currentUt;

  const recipeTechniques = new Set(
    state.allRecipes.flatMap((r) => r.techniques || []).filter(Boolean)
  );
  const techniques = [
    ...CANONICAL_TECHNIQUES.filter((t) => recipeTechniques.has(t)),
    ...Array.from(recipeTechniques)
      .filter((t) => !CANONICAL_TECHNIQUES.includes(t))
      .sort(),
  ];
  techSelect.innerHTML =
    `<option value="">Todas</option>` +
    techniques
      .map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(t)}</option>`)
      .join("");
  techSelect.value = currentTech;

  const allergenSelect = document.getElementById("filter-exclude-allergen");
  if (allergenSelect) {
    const currentAllergen = allergenSelect.value;
    allergenSelect.innerHTML =
      `<option value="">Ninguno</option>` +
      EU_14_ALLERGENS.map(
        (a) =>
          `<option value="${escapeHtml(a.code)}">Sin ${escapeHtml(a.label)} (${escapeHtml(a.short_code)})</option>`
      ).join("");
    allergenSelect.value = currentAllergen;
  }
}

export function readFiltersFromDOM() {
  return {
    q: (document.getElementById("filter-search")?.value || "").trim(),
    cookableToday:
      document.getElementById("filter-cookable-today")?.checked || false,
    testedOnly:
      document.getElementById("filter-tested-only")?.checked || false,
    ingInclude: document.getElementById("filter-ing-include")?.value || "",
    ingExclude: document.getElementById("filter-ing-exclude")?.value || "",
    excludeAllergen: document.getElementById("filter-exclude-allergen")?.value || "",
    category: document.getElementById("filter-category")?.value || "",
    subType: document.getElementById("filter-subrecipe")?.value || "all",
    utensilId: document.getElementById("filter-utensil")?.value || "",
    technique: document.getElementById("filter-technique")?.value || "",
    sortBy: document.getElementById("sort-by")?.value || "updated_desc",
  };
}

export function updateRecipeCountLabel() {
  const countLabel = document.getElementById("recipe-count-label");
  if (countLabel) {
    countLabel.textContent =
      state.filteredRecipes.length === state.allRecipes.length
        ? `${state.allRecipes.length} recetas`
        : `${state.filteredRecipes.length} de ${state.allRecipes.length}`;
  }
}

export async function applyFilters() {
  if (filterDebounceTimer) {
    clearTimeout(filterDebounceTimer);
    filterDebounceTimer = null;
  }

  const filters = readFiltersFromDOM();
  state.hasActiveFilters = Boolean(
    filters.q ||
      filters.cookableToday ||
      filters.testedOnly ||
      filters.ingInclude ||
      filters.ingExclude ||
      filters.excludeAllergen ||
      filters.category ||
      filters.subType !== "all" ||
      filters.utensilId ||
      filters.technique
  );

  const clearBtn = document.getElementById("search-clear-btn");
  const kbdHint = document.getElementById("search-kbd-hint");
  if (clearBtn && kbdHint) {
    clearBtn.classList.toggle("is-hidden", !state.hasActiveFilters);
    kbdHint.classList.toggle("is-hidden", state.hasActiveFilters);
  }

  if (activeFilterController) {
    activeFilterController.abort();
  }
  const controller = new AbortController();
  activeFilterController = controller;

  try {
    const res = await api.fetchRecipes(filters, { signal: controller.signal });
    if (controller.signal.aborted) return;
    if (res.ok) {
      state.filteredRecipes = await res.json();
    } else {
      state.filteredRecipes = filterAndSortRecipes(
        state.allRecipes,
        filters,
        state.utensilsCatalog
      );
    }
  } catch (err) {
    if (err && err.name === "AbortError") return;
    state.filteredRecipes = filterAndSortRecipes(
      state.allRecipes,
      filters,
      state.utensilsCatalog
    );
  } finally {
    if (activeFilterController === controller) {
      activeFilterController = null;
    }
  }

  updateRecipeCountLabel();
  renderRecipeList();
}

export function scheduleApplyFilters(delayMs = 180) {
  if (filterDebounceTimer) {
    clearTimeout(filterDebounceTimer);
  }
  filterDebounceTimer = setTimeout(() => {
    filterDebounceTimer = null;
    void applyFilters();
  }, delayMs);
}

export async function resetAllFilters() {
  const ids = [
    ["filter-search", ""],
    ["filter-ing-include", ""],
    ["filter-ing-exclude", ""],
    ["filter-exclude-allergen", ""],
    ["filter-category", ""],
    ["filter-subrecipe", "all"],
    ["filter-utensil", ""],
    ["filter-technique", ""],
    ["sort-by", "updated_desc"],
  ];
  for (const [id, value] of ids) {
    const el = document.getElementById(id);
    if (el) el.value = value;
  }
  const cookableEl = document.getElementById("filter-cookable-today");
  if (cookableEl) cookableEl.checked = false;
  const testedEl = document.getElementById("filter-tested-only");
  if (testedEl) testedEl.checked = false;
  await applyFilters();
}
