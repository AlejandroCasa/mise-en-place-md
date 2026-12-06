// ============================================================================
// Mise en Place MD — Utensils Catalog & Raw Markdown Modals
// ============================================================================

import * as api from "./api.js";
import { ICONS } from "./constants.js";
import { escapeHtml, state } from "./state.js";

export function updateUtensilHeaderCounter() {
  const ownedCount = state.utensilsCatalog.filter((u) => u.owned).length;
  const el = document.getElementById("header-utensil-count");
  if (el) {
    el.textContent = `${ownedCount}/${state.utensilsCatalog.length}`;
  }
}

export function openUtensilsModal() {
  const modal = document.getElementById("utensils-modal");
  if (!modal) return;
  modal.classList.remove("is-hidden");
  renderUtensilsCatalogModal();
}

export function closeUtensilsModal() {
  document.getElementById("utensils-modal")?.classList.add("is-hidden");
}

export function renderUtensilsCatalogModal() {
  const container = document.getElementById("utensils-catalog-list");
  if (!container) return;

  const byCat = {};
  for (const u of state.utensilsCatalog) {
    const cat = u.category || "General";
    byCat[cat] = byCat[cat] || [];
    byCat[cat].push(u);
  }

  container.innerHTML = Object.entries(byCat)
    .map(
      ([cat, items]) => `
      <div>
        <h3 class="ingredient-group-title">${escapeHtml(cat)} (${items.length})</h3>
        <div class="equipment-grid" style="gap: 8px 20px;">
          ${items
            .map(
              (u) => `
            <div class="equipment-row" style="opacity: ${u.owned ? "1" : "0.58"};">
              <label style="display: flex; align-items: flex-start; gap: 9px; cursor: pointer; flex: 1;">
                <input
                  type="checkbox"
                  ${u.owned ? "checked" : ""}
                  data-change-action="toggle-catalog-utensil"
                  data-utensil-id="${escapeHtml(u.id)}"
                  style="margin-top: 3px; width: 15px; height: 15px; accent-color: var(--flame-blue);"
                />
                <div>
                  <div style="font-size: 13px; font-weight: 600;">${escapeHtml(u.name)}</div>
                  ${u.specs ? `<div style="font-size: 11.5px; color: var(--ink-tertiary);">${escapeHtml(u.specs)}</div>` : ""}
                </div>
              </label>
              <button
                type="button"
                data-action="delete-catalog-utensil"
                data-utensil-id="${escapeHtml(u.id)}"
                class="btn btn-danger-ghost btn-sm"
                aria-label="Eliminar utensilio"
              >${ICONS.trash}</button>
            </div>
          `
            )
            .join("")}
        </div>
      </div>
    `
    )
    .join("");
}

export async function openMarkdownModal(recipeId) {
  state.currentMdRecipeId = recipeId;
  const res = await api.fetchRecipeMarkdown(recipeId);
  if (!res.ok) return;
  const text = await res.text();
  document.getElementById("md-modal-filename").textContent = `${recipeId}.md`;
  document.getElementById("raw-markdown-textarea").value = text;
  document.getElementById("markdown-modal").classList.remove("is-hidden");
}

export function closeMarkdownModal() {
  document.getElementById("markdown-modal")?.classList.add("is-hidden");
}

export function downloadRawMarkdown() {
  if (!state.currentMdRecipeId) return;
  const content = document.getElementById("raw-markdown-textarea").value;
  const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${state.currentMdRecipeId}.md`;
  a.click();
}

export async function copyRawMarkdown() {
  const content = document.getElementById("raw-markdown-textarea").value;
  await navigator.clipboard.writeText(content);
  const btn = document.getElementById("btn-copy-md");
  if (btn) {
    const prev = btn.textContent;
    btn.textContent = "Copiado";
    setTimeout(() => {
      btn.textContent = prev;
    }, 1400);
  }
}
