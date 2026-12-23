// ============================================================================
// Mise en Place MD — Left Index Rail & Category Group Rendering
// ============================================================================

import { ICONS } from "./constants.js";
import {
  buildFefoSuggestionMap,
  checkRecipeEquipmentStatus,
  escapeHtml,
  formatDuration,
  sortCategoriesCanonical,
  state,
} from "./state.js";

export function handleCategoryToggle(detailsEl, categoryName) {
  if (state.hasActiveFilters) return;
  if (detailsEl.open) state.openCategories.add(categoryName);
  else state.openCategories.delete(categoryName);
}

export function renderRecipeListRowHtml(
  recipe,
  activeRecipeId,
  utensils = state.utensilsCatalog,
  fefoMatch = null
) {
  const isSelected = recipe.id === activeRecipeId;
  const eq = checkRecipeEquipmentStatus(recipe, utensils);
  const activeTime =
    (recipe.timings?.prep_minutes || 0) + (recipe.timings?.cook_minutes || 0);
  const fefoCoverageHtml = fefoMatch
    ? `<span class="meta-pill meta-pill-fefo" title="Cobertura en Larder-Ledger">FEFO ${Math.round(Number(fefoMatch.coverage_pct) || 0)}%</span>`
    : "";
  const fefoExpiringHtml =
    fefoMatch && Number(fefoMatch.expiring_matched_count) > 0
      ? `<span class="meta-pill meta-pill-alert" title="Caduca &lt;48h: ${escapeHtml((fefoMatch.expiring_items_used || []).join(", "))}">&lt;48h: ${Number(fefoMatch.expiring_matched_count)}</span>`
      : "";

  return `
    <button
      type="button"
      data-action="select-recipe"
      data-recipe-id="${escapeHtml(recipe.id)}"
      class="recipe-list-item ${isSelected ? "is-selected" : ""}"
      aria-current="${isSelected ? "true" : "false"}"
    >
      <div class="recipe-item-top">
        <div class="recipe-item-title-wrap">
          ${isSelected ? `<span class="active-dot" aria-hidden="true"></span>` : ""}
          <span class="recipe-item-title">${escapeHtml(recipe.title)}</span>
        </div>
        <span class="recipe-item-rating">${(recipe.rating || 0).toFixed(1)}</span>
      </div>

      ${recipe.subtitle ? `<span class="recipe-item-sub">${escapeHtml(recipe.subtitle)}</span>` : ""}

      <div class="recipe-item-meta">
        <div class="recipe-item-tags">
          ${recipe.tested ? `<span class="meta-pill meta-pill-tested" title="Receta probada por mí">✓ Probada</span>` : ""}
          ${fefoCoverageHtml}
          ${fefoExpiringHtml}
          ${recipe.is_subrecipe ? `<span class="meta-pill meta-pill-dark">Base</span>` : ""}
          ${recipe.scaling_mode === "bakers_pct" ? `<span class="meta-pill">% Pan</span>` : ""}
          <span>${formatDuration(activeTime)}</span>
        </div>
        ${
          !eq.canCookMandatory
            ? `<span class="meta-pill meta-pill-alert">Falta equipo</span>`
            : `<span>Dif ${recipe.difficulty || 1}/5</span>`
        }
      </div>
    </button>
  `;
}

export function renderRecipeList() {
  const container = document.getElementById("recipe-list-container");
  if (!container) return;

  if (state.filteredRecipes.length === 0) {
    container.innerHTML = `
      <div class="empty-state" style="padding: 40px 16px;">
        <p style="font-size: 13px; color: var(--ink-secondary);">Ninguna receta coincide con los filtros.</p>
        <button type="button" data-action="reset-filters" class="btn btn-secondary btn-sm">
          Restablecer filtros
        </button>
      </div>
    `;
    return;
  }

  const grouped = new Map();
  for (const r of state.filteredRecipes) {
    const cat = r.category || "Sin categoría";
    if (!grouped.has(cat)) grouped.set(cat, []);
    grouped.get(cat).push(r);
  }

  const orderedCategories = sortCategoriesCanonical(Array.from(grouped.keys()));
  const fefoMap =
    state.larderFefoActive && state.larderFefoData?.larder_online
      ? buildFefoSuggestionMap(state.larderFefoData)
      : new Map();

  if (state.openCategories.size === 0 && orderedCategories.length > 0) {
    const activeRec = state.filteredRecipes.find((r) => r.id === state.activeRecipeId);
    state.openCategories.add(activeRec?.category || orderedCategories[0]);
  }

  container.innerHTML = orderedCategories
    .map((category) => {
      const items = grouped.get(category) || [];
      const isOpen = state.hasActiveFilters || state.openCategories.has(category);
      const rowsHtml = items
        .map((r) =>
          renderRecipeListRowHtml(
            r,
            state.activeRecipeId,
            state.utensilsCatalog,
            fefoMap.get(r.id) || null
          )
        )
        .join("");

      return `
        <details class="category-group" data-category="${escapeHtml(category)}" ${isOpen ? "open" : ""}>
          <summary class="category-group-summary">
            <span class="category-group-title">
              ${ICONS.chevronRight}
              <span>${escapeHtml(category)}</span>
            </span>
            <span class="category-group-count">${items.length}</span>
          </summary>
          <div class="category-group-items">
            ${rowsHtml}
          </div>
        </details>
      `;
    })
    .join("");
}
