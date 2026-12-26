// ============================================================================
// Mise en Place MD — Unified Recipe Importer (Markdown/YAML/JSON/JSON-LD)
// ============================================================================

import * as api from "./api.js";
import { renderAllergenBadgesHtml } from "./allergens.js";
import { ICONS } from "./constants.js";
import { escapeHtml, formatDuration, state } from "./state.js";

const VALID_IMPORT_FORMATS = new Set(["auto", "markdown", "yaml", "json", "jsonld"]);

function inferDefaultFilename(format) {
  switch (format) {
    case "json":
      return "receta.json";
    case "jsonld":
      return "receta.jsonld";
    case "yaml":
      return "receta.yaml";
    default:
      return "receta.md";
  }
}

/**
 * Build the `items` payload for POST /api/recipes/import from either queued
 * dropped/selected files or raw textarea content.
 */
export function buildImportItemsPayload(rawText, queuedFiles = [], format = "auto") {
  const normalizedFormat = VALID_IMPORT_FORMATS.has(String(format || "").trim())
    ? String(format).trim()
    : "auto";

  const files = Array.isArray(queuedFiles)
    ? queuedFiles.filter((f) => f && String(f.content || "").trim().length > 0)
    : [];

  if (files.length > 0) {
    return files.map((file, index) => ({
      content: String(file.content),
      filename: String(file.filename || `receta-${index + 1}.md`),
      format: normalizedFormat,
    }));
  }

  const text = String(rawText || "");
  if (!text.trim()) {
    return [];
  }

  return [
    {
      content: text,
      filename: inferDefaultFilename(normalizedFormat),
      format: normalizedFormat,
    },
  ];
}

const PERSISTED_IMPORT_STATUSES = new Set(["imported", "overwritten", "renamed"]);

/**
 * Return the Recipe object when the preview contains exactly one valid/imported recipe.
 */
export function getSingleValidImportedRecipe(previewResponse) {
  if (!previewResponse || !Array.isArray(previewResponse.items)) {
    return null;
  }
  const validItems = previewResponse.items.filter(
    (item) =>
      item &&
      (item.status === "valid" || PERSISTED_IMPORT_STATUSES.has(item.status)) &&
      item.recipe &&
      typeof item.recipe === "object"
  );
  return validItems.length === 1 ? validItems[0].recipe : null;
}

function getStatusPillMeta(status) {
  switch (status) {
    case "valid":
      return { label: "Válida", cls: "meta-pill-ok" };
    case "imported":
      return { label: "Importada", cls: "meta-pill-ok" };
    case "overwritten":
      return { label: "Sobrescrita", cls: "meta-pill-ok" };
    case "renamed":
      return { label: "Renombrada", cls: "meta-pill-ok" };
    case "skipped":
      return { label: "Omitida", cls: "" };
    default:
      return { label: "Error", cls: "meta-pill-alert" };
  }
}

function renderDiagnosticRowHtml(diag, kind) {
  const rowCls = kind === "error" ? "import-error-row" : "import-warn-row";
  const fieldText = escapeHtml(diag?.field || (kind === "error" ? "general" : "aviso"));
  const lineText =
    diag?.line !== null && diag?.line !== undefined && !Number.isNaN(Number(diag.line))
      ? `<span class="import-diag-line">Línea ${Number(diag.line)}</span>`
      : "";
  const msgText = escapeHtml(diag?.message || "");
  return `
    <div class="${rowCls}">
      <div class="import-diag-head">
        <span class="font-mono import-diag-field">${fieldText}</span>
        ${lineText}
      </div>
      <div class="import-diag-msg">${msgText}</div>
    </div>
  `;
}

function renderValidRecipePreviewCardHtml(recipe) {
  if (!recipe || typeof recipe !== "object") return "";
  const timings = recipe.timings || {};
  const totalMinutes =
    (Number(timings.prep_minutes) || 0) +
    (Number(timings.cook_minutes) || 0) +
    (Number(timings.rest_minutes) || 0);
  const ingCount = Array.isArray(recipe.ingredients) ? recipe.ingredients.length : 0;
  const stepCount = Array.isArray(recipe.steps) ? recipe.steps.length : 0;
  const servingsLabel = `${escapeHtml(String(recipe.servings ?? ""))} ${escapeHtml(
    recipe.yield_unit || "raciones"
  )}`.trim();
  const allergenBadges = renderAllergenBadgesHtml(recipe.allergens || [], {
    compact: true,
    showEmpty: true,
  });

  return `
    <div class="import-recipe-summary">
      <div class="import-recipe-title-row">
        <strong class="import-recipe-title">${escapeHtml(recipe.title || "Sin título")}</strong>
        ${recipe.category ? `<span class="meta-pill">${escapeHtml(recipe.category)}</span>` : ""}
      </div>
      <div class="import-recipe-metrics">
        ${servingsLabel ? `<span class="meta-pill">${servingsLabel}</span>` : ""}
        <span class="meta-pill">${ICONS.clock} <span>${escapeHtml(formatDuration(totalMinutes))}</span></span>
        <span class="meta-pill">${ingCount} ing.</span>
        <span class="meta-pill">${stepCount} pasos</span>
      </div>
      ${allergenBadges ? `<div class="import-recipe-allergens">${allergenBadges}</div>` : ""}
    </div>
  `;
}

/**
 * Pure, XSS-safe, emoji-free HTML builder for the import dry-run / commit preview panel.
 */
export function renderImportPreviewHtml(
  previewResponse,
  { loading = false, statusMessage = "" } = {}
) {
  const statusBannerHtml = statusMessage
    ? `<div class="import-status-banner">${escapeHtml(statusMessage)}</div>`
    : "";

  if (loading) {
    return `
      <div class="import-preview-stack">
        ${statusBannerHtml}
        <div class="import-preview-empty">Validando fichas técnicas...</div>
      </div>
    `;
  }

  if (!previewResponse) {
    if (statusBannerHtml) {
      return `<div class="import-preview-stack">${statusBannerHtml}</div>`;
    }
    return `
      <div class="import-preview-empty">
        Sin vista previa aún. Pega una ficha técnica, arrastra archivos o pulsa <strong>Cargar Tarjeta Demo</strong>.
      </div>
    `;
  }

  const total = Number(previewResponse.total) || 0;
  const validCount = Number(previewResponse.valid_count) || 0;
  const importedCount = Number(previewResponse.imported_count) || 0;
  const skippedCount = Number(previewResponse.skipped_count) || 0;
  const errorCount = Number(previewResponse.error_count) || 0;
  const items = Array.isArray(previewResponse.items) ? previewResponse.items : [];

  const summaryHtml = `
    <div class="import-summary-bar">
      <div class="import-summary-pills">
        <span class="meta-pill meta-pill-dark">${
          previewResponse.dry_run ? "Dry-Run (sin guardar)" : "Importación ejecutada"
        }</span>
        <span class="meta-pill">Total: ${total}</span>
        <span class="meta-pill ${validCount > 0 ? "meta-pill-ok" : ""}">Válidas: ${validCount}</span>
        ${importedCount > 0 ? `<span class="meta-pill meta-pill-ok">Importadas: ${importedCount}</span>` : ""}
        ${skippedCount > 0 ? `<span class="meta-pill">Omitidas: ${skippedCount}</span>` : ""}
        ${errorCount > 0 ? `<span class="meta-pill meta-pill-alert">Errores: ${errorCount}</span>` : ""}
      </div>
    </div>
  `;

  const itemsHtml = items
    .map((item) => {
      const pill = getStatusPillMeta(item?.status);
      const filename = escapeHtml(item?.filename || `receta-${(item?.index ?? 0) + 1}`);
      const formatBadge = item?.detected_format
        ? `<span class="meta-pill">${escapeHtml(item.detected_format)}</span>`
        : "";
      const slugVal = item?.resolved_slug || item?.slug || "";
      const slugBadge = slugVal
        ? `<span class="font-mono import-slug-label">${escapeHtml(slugVal)}</span>`
        : "";
      const conflictBadge = item?.conflict
        ? `<span class="meta-pill meta-pill-alert">Conflicto slug</span>`
        : "";

      const errors = Array.isArray(item?.errors) ? item.errors : [];
      const warnings = Array.isArray(item?.warnings) ? item.warnings : [];

      const errorsHtml =
        errors.length > 0
          ? `<div class="import-diagnostic-list">${errors
              .map((err) => renderDiagnosticRowHtml(err, "error"))
              .join("")}</div>`
          : "";

      const warningsHtml =
        warnings.length > 0
          ? `<div class="import-diagnostic-list">${warnings
              .map((warn) => renderDiagnosticRowHtml(warn, "warn"))
              .join("")}</div>`
          : "";

      const recipeHtml = renderValidRecipePreviewCardHtml(item?.recipe);

      return `
        <article class="import-item-card">
          <header class="import-item-head">
            <div class="import-item-ident">
              ${ICONS.fileText}
              <span class="font-mono import-item-filename">${filename}</span>
              ${formatBadge}
              ${slugBadge}
            </div>
            <div class="import-item-badges">
              ${conflictBadge}
              <span class="meta-pill ${pill.cls}">${escapeHtml(pill.label)}</span>
            </div>
          </header>
          ${errorsHtml}
          ${warningsHtml}
          ${recipeHtml}
        </article>
      `;
    })
    .join("");

  return `
    <div class="import-preview-stack">
      ${statusBannerHtml}
      ${summaryHtml}
      <div class="import-items-list">
        ${itemsHtml || '<div class="import-preview-empty">No se recibieron elementos para previsualizar.</div>'}
      </div>
    </div>
  `;
}

function getRawTextarea() {
  return document.getElementById("import-raw-textarea");
}

export function renderImportFilesStrip() {
  const strip = document.getElementById("import-files-strip");
  if (!strip) return;
  const queued = Array.isArray(state.importItems) ? state.importItems : [];
  if (queued.length === 0) {
    strip.innerHTML = `
      <span class="import-drop-hint">
        Arrastra aquí archivos <code class="font-mono">.md</code>, <code class="font-mono">.yaml</code>, <code class="font-mono">.json</code> o <code class="font-mono">.jsonld</code>, o pega el texto abajo.
      </span>
    `;
    return;
  }

  const chips = queued
    .map(
      (item) => `
        <span class="import-file-chip">
          ${ICONS.fileText}
          <span class="font-mono">${escapeHtml(item.filename)}</span>
        </span>
      `
    )
    .join("");

  strip.innerHTML = `
    <div class="import-files-chips">${chips}</div>
    <button type="button" data-action="import-clear-files" class="btn btn-ghost btn-sm">
      ${ICONS.close}
      <span>Limpiar cola (${queued.length})</span>
    </button>
  `;
}

export function renderImportModalState() {
  renderImportFilesStrip();

  const panel = document.getElementById("import-preview-panel");
  if (panel) {
    panel.innerHTML = renderImportPreviewHtml(state.importPreview, {
      loading: state.importLoading,
      statusMessage: state.importStatusMessage,
    });
  }

  const footerStatus = document.getElementById("import-footer-status");
  if (footerStatus) {
    if (state.importLoading) {
      footerStatus.textContent = state.importStatusMessage || "Procesando...";
    } else if (state.importPreview) {
      footerStatus.textContent = `${state.importPreview.valid_count}/${state.importPreview.total} recetas válidas · política: ${state.importConflictPolicy}`;
    } else {
      footerStatus.textContent =
        state.importStatusMessage || "Pega una ficha técnica o carga la tarjeta demo para validar.";
    }
  }

  const openEditorBtn = document.getElementById("btn-import-open-editor");
  if (openEditorBtn) {
    openEditorBtn.disabled =
      state.importLoading || !getSingleValidImportedRecipe(state.importPreview);
  }

  const commitBtn = document.getElementById("btn-import-commit");
  if (commitBtn) {
    commitBtn.disabled = Boolean(state.importLoading);
  }
}

export function openImportModal() {
  const modal = document.getElementById("import-recipe-modal");
  if (!modal) return;

  const formatSelect = document.getElementById("import-format-select");
  if (formatSelect) formatSelect.value = state.importFormat || "auto";

  const conflictSelect = document.getElementById("import-conflict-select");
  if (conflictSelect) conflictSelect.value = state.importConflictPolicy || "rename";

  modal.classList.remove("is-hidden");
  renderImportModalState();
}

export function closeImportModal() {
  document.getElementById("import-recipe-modal")?.classList.add("is-hidden");
}

async function readFilesIntoQueue(fileList) {
  const files = Array.from(fileList || []);
  if (files.length === 0) return;

  const loaded = [];
  for (const file of files) {
    const content = await file.text();
    loaded.push({
      filename: file.name || "receta.md",
      content,
    });
  }

  state.importItems = loaded;
  state.importPreview = null;
  state.importStatusMessage = `${loaded.length} archivo(s) listos para validar.`;
  renderImportModalState();
  await runImportValidation();
}

export async function handleImportFilesSelected(inputEl) {
  if (!inputEl?.files || inputEl.files.length === 0) return;
  const files = Array.from(inputEl.files);
  inputEl.value = "";
  await readFilesIntoQueue(files);
}

export async function handleImportFilesDropped(fileList) {
  await readFilesIntoQueue(fileList);
}

export function clearImportFiles() {
  state.importItems = [];
  state.importPreview = null;
  state.importStatusMessage = "";
  renderImportModalState();
}

export async function loadDemoImportCard() {
  const templateFormat = state.importFormat === "json" ? "json" : "markdown";
  state.importItems = [];
  state.importLoading = true;
  state.importPreview = null;
  state.importStatusMessage = "Cargando tarjeta demo...";
  renderImportModalState();

  try {
    const res = await api.fetchImportTemplate({ format: templateFormat, download: false });
    if (!res.ok) {
      state.importLoading = false;
      state.importStatusMessage = "No se pudo cargar la tarjeta demo desde el servidor.";
      renderImportModalState();
      return;
    }
    const content = await res.text();
    const textarea = getRawTextarea();
    if (textarea) {
      textarea.value = content;
    }
    state.importLoading = false;
    state.importStatusMessage = "Tarjeta demo cargada. Ejecutando validación...";
    renderImportModalState();
    await runImportValidation();
  } catch {
    state.importLoading = false;
    state.importStatusMessage = "Error de conexión al obtener la tarjeta demo.";
    renderImportModalState();
  }
}

export async function downloadDemoImportCard() {
  try {
    const res = await api.fetchImportTemplate({ format: "markdown", download: true });
    if (!res.ok) {
      state.importStatusMessage = "No se pudo descargar la tarjeta demo (.md).";
      renderImportModalState();
      return;
    }
    const content = await res.text();
    const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "tarjeta-demo-receta.md";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    state.importStatusMessage = "Tarjeta demo descargada (tarjeta-demo-receta.md).";
    renderImportModalState();
  } catch {
    state.importStatusMessage = "Error de conexión al descargar la tarjeta demo.";
    renderImportModalState();
  }
}

export async function runImportValidation() {
  const rawText = getRawTextarea()?.value || "";
  const items = buildImportItemsPayload(rawText, state.importItems, state.importFormat);

  if (items.length === 0) {
    state.importPreview = null;
    state.importStatusMessage =
      "Pega una ficha técnica o selecciona al menos un archivo para validar.";
    renderImportModalState();
    return null;
  }

  state.importLoading = true;
  state.importStatusMessage = "Validando recetas (Dry-Run)...";
  renderImportModalState();

  try {
    const res = await api.importRecipes({
      items,
      dryRun: true,
      onConflict: state.importConflictPolicy || "rename",
    });
    if (!res.ok) {
      let detail = "No se pudo validar el contenido enviado.";
      try {
        const err = await res.json();
        if (err?.detail) detail = String(err.detail);
      } catch {
        // ignore JSON parse failure
      }
      state.importLoading = false;
      state.importPreview = null;
      state.importStatusMessage = detail;
      renderImportModalState();
      return null;
    }

    const data = await res.json();
    state.importPreview = data;
    state.importLoading = false;
    state.importStatusMessage =
      data.error_count > 0
        ? `Validación con errores: ${data.valid_count}/${data.total} válidas.`
        : `Validación correcta: ${data.valid_count}/${data.total} listas para importar.`;
    renderImportModalState();
    return data;
  } catch {
    state.importLoading = false;
    state.importStatusMessage = "Error de red al validar la importación.";
    renderImportModalState();
    return null;
  }
}

export async function commitRecipeImport(onReload) {
  const rawText = getRawTextarea()?.value || "";
  const items = buildImportItemsPayload(rawText, state.importItems, state.importFormat);

  if (items.length === 0) {
    state.importStatusMessage =
      "Pega una ficha técnica o selecciona al menos un archivo para importar.";
    renderImportModalState();
    return null;
  }

  state.importLoading = true;
  state.importStatusMessage = "Importando recetas...";
  renderImportModalState();

  try {
    const res = await api.importRecipes({
      items,
      dryRun: false,
      onConflict: state.importConflictPolicy || "rename",
    });
    if (!res.ok) {
      let detail = "No se pudo completar la importación.";
      try {
        const err = await res.json();
        if (err?.detail) detail = String(err.detail);
      } catch {
        // ignore JSON parse failure
      }
      state.importLoading = false;
      state.importStatusMessage = detail;
      renderImportModalState();
      return null;
    }

    const data = await res.json();
    state.importPreview = data;
    state.importLoading = false;

    const importedItem = (data.items || []).find(
      (item) =>
        item &&
        PERSISTED_IMPORT_STATUSES.has(item.status) &&
        (item.resolved_slug || item.slug)
    );
    const targetSlug = importedItem ? importedItem.resolved_slug || importedItem.slug : null;

    if (data.imported_count > 0) {
      if (data.error_count === 0) {
        state.importItems = [];
        const textarea = getRawTextarea();
        if (textarea) textarea.value = "";
        state.importStatusMessage = `Importadas ${data.imported_count} receta(s).`;
        closeImportModal();
      } else {
        state.importStatusMessage = `Importadas ${data.imported_count} receta(s) con ${data.error_count} error(es).`;
        renderImportModalState();
      }
      if (typeof onReload === "function") {
        await onReload(targetSlug);
      }
    } else {
      state.importStatusMessage =
        data.skipped_count > 0 && data.error_count === 0
          ? `Se omitieron ${data.skipped_count} receta(s) por conflicto de slug.`
          : "Ninguna receta fue importada. Revisa los errores.";
      renderImportModalState();
    }

    return data;
  } catch {
    state.importLoading = false;
    state.importStatusMessage = "Error de red al importar las recetas.";
    renderImportModalState();
    return null;
  }
}

export function openImportedDraftInEditor(openDraftFn) {
  const recipe = getSingleValidImportedRecipe(state.importPreview);
  if (!recipe || typeof openDraftFn !== "function") return;
  closeImportModal();
  openDraftFn(recipe);
}

export function setupImportDropzone() {
  const dropzone = document.getElementById("import-dropzone");
  if (!dropzone) return;

  dropzone.addEventListener("dragover", (event) => {
    event.preventDefault();
    dropzone.classList.add("is-dragover");
  });

  dropzone.addEventListener("dragleave", (event) => {
    if (!dropzone.contains(event.relatedTarget)) {
      dropzone.classList.remove("is-dragover");
    }
  });

  dropzone.addEventListener("drop", (event) => {
    event.preventDefault();
    dropzone.classList.remove("is-dragover");
    const files = event.dataTransfer?.files;
    if (files && files.length > 0) {
      void handleImportFilesDropped(files);
    }
  });
}
