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

export async function downloadRecipeJsonLd(recipeId) {
  if (!recipeId) return;
  const res = await api.fetchRecipeJsonLd(recipeId, { download: true });
  if (!res.ok) return;
  const payload = await res.text();
  const blob = new Blob([payload], { type: "application/ld+json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${recipeId}.jsonld`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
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

export async function openBundleModal() {
  const modal = document.getElementById("bundle-modal");
  if (!modal) return;
  modal.classList.remove("is-hidden");
  renderBundleModal();
  try {
    const res = await api.fetchPairingLinks();
    if (res.ok) {
      state.pairingLinks = await res.json();
      renderBundleModal();
    }
  } catch {
    state.pairingLinks = [];
  }
}

export function closeBundleModal() {
  document.getElementById("bundle-modal")?.classList.add("is-hidden");
}

export function renderBundleModal() {
  const body = document.getElementById("bundle-modal-body");
  if (!body) return;
  const links = state.pairingLinks || [];
  const statusBanner = state.bundleStatusMessage
    ? `<div class="bundle-status-banner">${escapeHtml(state.bundleStatusMessage)}</div>`
    : "";

  const linksRows =
    links.length === 0
      ? `<p style="font-size:12.5px;color:var(--ink-tertiary);">Sin enlaces registrados aún en <code class="font-mono">pairing.dish_recipe_links</code> (requiere tablas de Vinum Pulse activas).</p>`
      : `
        <div class="bundle-links-list">
          ${links
            .slice(0, 25)
            .map(
              (lk) => `
            <div class="bundle-link-row">
              <div>
                <strong style="font-size:12.5px;">${escapeHtml(lk.dish_name)}</strong>
                <span class="font-mono" style="font-size:11px;color:var(--ink-tertiary);"> → ${escapeHtml(lk.recipe_title)}</span>
              </div>
              <span class="meta-pill ${lk.is_primary ? "meta-pill-ok" : ""}">${escapeHtml(lk.match_source)}</span>
            </div>
          `
            )
            .join("")}
        </div>
      `;

  body.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:20px;">
      ${statusBanner}
      <div class="bundle-grid-2">
        <section class="bundle-card">
          <h3 class="section-heading" style="font-size:17px;">Exportar Respaldo (.zip)</h3>
          <p style="font-size:12.5px;color:var(--ink-secondary);">
            Descarga un paquete portátil con todas las fichas Markdown + YAML, <code class="font-mono">utensils.yaml</code> e historial de iteraciones I+D.
          </p>
          <button type="button" data-action="download-bundle-zip" class="btn btn-accent btn-sm">
            <span>Descargar .zip completo</span>
          </button>
        </section>

        <section class="bundle-card">
          <h3 class="section-heading" style="font-size:17px;">Restaurar desde .zip</h3>
          <p style="font-size:12.5px;color:var(--ink-secondary);">
            Importación segura anti zip-slip y zip-bomb: restaura recetas, utensilios e iteraciones preservando integridad DAG.
          </p>
          <label class="btn btn-secondary btn-sm" style="cursor:pointer;width:fit-content;">
            ${ICONS.upload} <span>Seleccionar archivo .zip</span>
            <input type="file" accept=".zip,application/zip" class="is-hidden" data-change-action="import-bundle-zip" />
          </label>
        </section>
      </div>

      <section class="bundle-card">
        <div class="sheet-toolbar" style="margin-bottom:8px;">
          <div>
            <h3 class="section-heading" style="font-size:17px;">Enlaces Curados Vinum Pulse (${links.length})</h3>
            <p style="font-size:12px;color:var(--ink-tertiary);">Sincroniza <code class="font-mono">pairing.dish_recipe_links</code> con el catálogo de platos de Vinum Pulse.</p>
          </div>
          <button type="button" data-action="sync-pairing-links" class="btn btn-secondary btn-sm">
            ${ICONS.refresh} <span>Sincronizar enlaces</span>
          </button>
        </div>
        ${linksRows}
      </section>
    </div>
  `;
}

export async function downloadBundleZip() {
  const res = await api.exportBundleZip();
  if (!res.ok) {
    state.bundleStatusMessage = "No se pudo generar el archivo .zip.";
    renderBundleModal();
    return;
  }
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `mise-en-place-bundle-${new Date().toISOString().slice(0, 10)}.zip`;
  a.click();
  state.bundleStatusMessage = "Respaldo .zip exportado correctamente.";
  renderBundleModal();
}

export async function handleBundleZipImport(inputEl, onReload) {
  if (!inputEl.files || !inputEl.files[0]) return;
  const res = await api.importBundleZip(inputEl.files[0]);
  inputEl.value = "";
  if (!res.ok) {
    let detail = "El archivo .zip fue rechazado por validación.";
    try {
      const err = await res.json();
      if (err && err.detail) detail = err.detail;
    } catch {
      // ignore parse failure
    }
    state.bundleStatusMessage = `Error: ${detail}`;
    renderBundleModal();
    return;
  }
  const summary = await res.json();
  state.bundleStatusMessage = `Restauración completada: ${summary.recipes_imported} recetas, ${summary.utensils_imported} utensilios, ${summary.iterations_imported} iteraciones.`;
  renderBundleModal();
  if (typeof onReload === "function") {
    await onReload();
  }
}

export async function handleSyncPairingLinks() {
  const res = await api.syncPairingLinks();
  if (res.ok) {
    const data = await res.json();
    const linksRes = await api.fetchPairingLinks();
    if (linksRes.ok) state.pairingLinks = await linksRes.json();
    state.bundleStatusMessage = `Enlaces Vinum Pulse sincronizados: ${data.created} nuevos (${data.total_links} totales).`;
  } else {
    state.bundleStatusMessage = "No se pudieron sincronizar los enlaces con Vinum Pulse.";
  }
  renderBundleModal();
}
