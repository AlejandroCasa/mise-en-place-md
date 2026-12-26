// ============================================================================
// Mise en Place MD — Bootstrap, Routing & Centralized Event Delegation
// ============================================================================

import * as api from "./api.js";
import * as editor from "./editor.js";
import * as filters from "./filters.js";
import * as importer from "./importer.js";
import * as modals from "./modals.js";
import * as planner from "./planner.js";
import * as recipeDetail from "./recipe-detail.js";
import * as recipeList from "./recipe-list.js";
import {
  computeScaleFactorFromBaseWeight,
  computeScaleFactorFromServings,
  extractSlugFromPath,
  formatCookResultSummary,
  state,
} from "./state.js";
import * as timers from "./timers.js";

export async function loadInitialData(selectId = null) {
  try {
    const data = await api.fetchBootstrapData();
    state.allRecipes = data.recipes;
    state.utensilsCatalog = data.utensils;
  } catch {
    recipeDetail.renderErrorState("No se pudo conectar con la API de Atelier Culinario.");
    return;
  }

  modals.updateUtensilHeaderCounter();
  filters.populateFilterDropdowns();
  filters.renderPantryQuickBar();
  await filters.applyFilters();

  if (selectId && state.allRecipes.some((r) => r.id === selectId)) {
    selectRecipe(selectId, { pushHistory: false });
  } else if (
    state.activeRecipeId &&
    state.allRecipes.some((r) => r.id === state.activeRecipeId)
  ) {
    selectRecipe(state.activeRecipeId, { pushHistory: false });
  } else if (state.filteredRecipes.length > 0) {
    selectRecipe(state.filteredRecipes[0].id, { pushHistory: false });
  } else {
    recipeDetail.renderEmptyState();
  }
}

export function selectRecipe(recipeId, { pushHistory = true } = {}) {
  const recipe = state.allRecipes.find((r) => r.id === recipeId);
  if (!recipe) return;

  state.activeRecipeId = recipeId;
  if (recipe.category) {
    state.openCategories.add(recipe.category);
  }
  state.currentScaleFactor = 1.0;
  state.currentViewScalingMode = recipe.scaling_mode || "servings";
  state.checkedIngredients.clear();
  state.checkedSteps.clear();

  if (pushHistory) {
    const targetPath = `/recipes/${encodeURIComponent(recipeId)}`;
    if (window.location.pathname !== targetPath) {
      window.history.replaceState(null, "", targetPath);
    }
  }

  recipeList.renderRecipeList();
  recipeDetail.renderRecipeDetail(recipe);
  loadWineSuggestion(recipeId);
}

export async function loadWineSuggestion(
  recipeId,
  { force = false, preferTags = false } = {}
) {
  const slot = document.getElementById("vinum-pairing-slot");
  if (!slot) return;

  if (!force && state.wineSuggestionCache.has(recipeId)) {
    recipeDetail.renderWineSuggestionSlot(slot, state.wineSuggestionCache.get(recipeId));
    return;
  }

  slot.innerHTML = `
    <div class="vinum-strip">
      <div class="vinum-strip-header">
        <span class="vinum-heading"><span>Maridaje Vinum Pulse</span></span>
        <span class="vinum-source-badge">${force ? "Recalculando maridaje..." : "Consultando bodega..."}</span>
      </div>
    </div>
  `;

  try {
    const res = await api.fetchWineSuggestion(recipeId, { preferTags });
    if (!res.ok) {
      state.wineSuggestionCache.set(recipeId, null);
      if (state.activeRecipeId === recipeId) recipeDetail.renderWineSuggestionSlot(slot, null);
      return;
    }
    const data = await res.json();
    state.wineSuggestionCache.set(recipeId, data);
    if (state.activeRecipeId === recipeId) {
      recipeDetail.renderWineSuggestionSlot(slot, data);
      const activeRecipe = state.allRecipes.find((r) => r.id === recipeId);
      if (activeRecipe) {
        recipeDetail.renderRecipeDetail(activeRecipe);
        recipeDetail.renderWineSuggestionSlot(
          document.getElementById("vinum-pairing-slot"),
          data
        );
      }
    }
  } catch {
    if (state.activeRecipeId === recipeId) recipeDetail.renderWineSuggestionSlot(slot, null);
  }
}

function rerenderActiveRecipe() {
  const recipe = state.allRecipes.find((r) => r.id === state.activeRecipeId);
  if (recipe) recipeDetail.renderRecipeDetail(recipe);
}

async function saveQuickIteration(recipeId) {
  const recipe = state.allRecipes.find((r) => r.id === recipeId);
  if (!recipe) return;

  const version =
    document.getElementById("quick-it-version")?.value.trim() || "v1.1";
  const date =
    document.getElementById("quick-it-date")?.value ||
    new Date().toISOString().slice(0, 10);
  const changes = document.getElementById("quick-it-changes")?.value.trim() || "";
  const next_steps = document.getElementById("quick-it-next")?.value.trim() || "";
  const photo = document.getElementById("quick-it-photo")?.value.trim() || "";

  if (!changes) {
    alert("Escribe los cambios o resultados de la prueba.");
    return;
  }

  const updated = structuredClone(recipe);
  updated.iterations = updated.iterations || [];
  updated.iterations.push({ version, date, changes, next_steps, photo, metrics: {} });

  const res = await api.saveRecipePayload(updated, recipeId);
  if (res.ok) {
    await loadInitialData(recipeId);
  }
}

async function toggleRecipeTested(recipeId, nextTested) {
  if (!recipeId) return;
  const res = await api.setRecipeTested(recipeId, nextTested);
  if (!res.ok) {
    alert("No se pudo actualizar el estado de receta probada.");
    return;
  }
  const updated = await res.json();
  const idx = state.allRecipes.findIndex((r) => r.id === updated.id);
  if (idx >= 0) {
    state.allRecipes[idx] = updated;
  }
  await filters.applyFilters();
  if (state.activeRecipeId === updated.id) {
    recipeDetail.renderRecipeDetail(updated);
    loadWineSuggestion(updated.id);
  }
}

async function markActiveRecipeCooked(recipeId) {
  const recipe = state.allRecipes.find((r) => r.id === recipeId);
  if (!recipe) return;
  const scaledServings = Math.max(0.1, Number(recipe.servings || 1) * Number(state.currentScaleFactor || 1));
  const idempotencyKey = `ui-cook-${recipeId}-${Date.now()}`;
  const res = await api.markRecipeCooked(recipeId, {
    servings: Math.round(scaledServings * 100) / 100,
    deductLarder: true,
    idempotencyKey,
  });
  if (!res.ok) {
    state.cookStatusBanner = {
      recipeId,
      tone: "warn",
      message: "No se pudo registrar la cocción de la receta.",
    };
    rerenderActiveRecipe();
    return;
  }
  const data = await res.json();
  const summary = formatCookResultSummary(data);
  state.cookStatusBanner = {
    recipeId,
    tone: summary.tone,
    message: summary.message,
  };
  if (state.larderFefoActive) {
    await filters.refreshLarderFefoSuggestions();
    await filters.applyFilters();
  }
  rerenderActiveRecipe();
}

async function toggleLarderFefoFilter() {
  state.larderFefoActive = !state.larderFefoActive;
  if (state.larderFefoActive) {
    await filters.refreshLarderFefoSuggestions();
  } else {
    state.larderFefoLoading = false;
    state.larderFefoData = null;
    filters.renderPantryQuickBar();
  }
  await filters.applyFilters();
}

async function quickToggleUtensilOwned(utensilId) {
  const item = state.utensilsCatalog.find((u) => u.id === utensilId);
  if (!item) return;
  item.owned = !item.owned;
  await api.saveUtensilsCatalog(state.utensilsCatalog);
  modals.updateUtensilHeaderCounter();
  filters.populateFilterDropdowns();
  await filters.applyFilters();
  rerenderActiveRecipe();
}

async function toggleCatalogUtensilOwned(utensilId, isOwned) {
  const item = state.utensilsCatalog.find((u) => u.id === utensilId);
  if (!item) return;
  item.owned = isOwned;
  await api.saveUtensilsCatalog(state.utensilsCatalog);
  modals.updateUtensilHeaderCounter();
  filters.populateFilterDropdowns();
  await filters.applyFilters();
  modals.renderUtensilsCatalogModal();
  rerenderActiveRecipe();
}

async function addNewCatalogUtensil() {
  const nameEl = document.getElementById("new-utensil-name");
  const catEl = document.getElementById("new-utensil-category");
  const specsEl = document.getElementById("new-utensil-specs");
  const name = (nameEl?.value || "").trim();
  if (!name) return;

  const res = await api.createCatalogUtensil({
    id: "",
    name,
    category: catEl?.value || "Cocción",
    owned: true,
    specs: (specsEl?.value || "").trim(),
  });
  if (res.ok) {
    nameEl.value = "";
    specsEl.value = "";
    const utRes = await api.fetchUtensils();
    state.utensilsCatalog = await utRes.json();
    modals.updateUtensilHeaderCounter();
    filters.populateFilterDropdowns();
    modals.renderUtensilsCatalogModal();
  }
}

async function deleteCatalogUtensil(utensilId) {
  state.utensilsCatalog = state.utensilsCatalog.filter((u) => u.id !== utensilId);
  await api.saveUtensilsCatalog(state.utensilsCatalog);
  modals.updateUtensilHeaderCounter();
  filters.populateFilterDropdowns();
  modals.renderUtensilsCatalogModal();
}

async function saveRawMarkdownChanges() {
  if (!state.currentMdRecipeId) return;
  const content = document.getElementById("raw-markdown-textarea")?.value || "";
  const res = await api.saveRecipeMarkdown(state.currentMdRecipeId, content);
  if (res.ok) {
    const updated = await res.json();
    state.wineSuggestionCache.delete(updated.id);
    modals.closeMarkdownModal();
    await loadInitialData(updated.id);
  } else {
    alert("Error al parsear el YAML Frontmatter del archivo Markdown.");
  }
}

async function submitQuickCapture(saveDirectly) {
  const textEl = document.getElementById("quick-capture-text");
  const catEl = document.getElementById("quick-capture-category");
  const rawText = (textEl?.value || "").trim();
  if (!rawText) {
    alert("Pega el texto o notas de la receta para capturar.");
    return;
  }
  const category = (catEl?.value || "Principal").trim() || "Principal";
  const res = await api.quickCaptureRecipe(rawText, category, saveDirectly);
  if (!res.ok) {
    alert("No se pudo interpretar el texto rápido.");
    return;
  }
  const recipe = await res.json();
  planner.closeQuickCaptureModal();
  if (textEl) textEl.value = "";
  if (saveDirectly) {
    await loadInitialData(recipe.id);
  } else {
    editor.openDraftInEditor(recipe);
  }
}

async function togglePantryTerm(term) {
  if (!term) return;
  if (state.pantrySelection.has(term)) state.pantrySelection.delete(term);
  else state.pantrySelection.add(term);

  const includeEl = document.getElementById("filter-ing-include");
  if (includeEl) {
    includeEl.value = Array.from(state.pantrySelection).join(", ");
  }
  filters.renderPantryQuickBar();
  await filters.applyFilters();
}

async function clearPantrySelection() {
  state.pantrySelection.clear();
  const includeEl = document.getElementById("filter-ing-include");
  if (includeEl) includeEl.value = "";
  filters.renderPantryQuickBar();
  await filters.applyFilters();
}

async function uploadQuickIterationPhoto(inputEl) {
  if (!inputEl.files || !inputEl.files[0]) return;
  const res = await api.uploadMediaFile(inputEl.files[0]);
  if (res.ok) {
    const data = await res.json();
    const photoInput = document.getElementById("quick-it-photo");
    if (photoInput) photoInput.value = data.url;
  } else {
    alert("La imagen no pudo procesarse (formato o tamaño no válido).");
  }
}

async function handleClickAction(el) {
  const action = el.dataset.action;
  switch (action) {
    case "toggle-kitchen-mode":
      await timers.toggleKitchenMode(() => rerenderActiveRecipe());
      break;
    case "kitchen-prev-step":
      state.kitchenStepIndex = Math.max(0, state.kitchenStepIndex - 1);
      rerenderActiveRecipe();
      break;
    case "kitchen-next-step":
      state.kitchenStepIndex += 1;
      rerenderActiveRecipe();
      break;
    case "kitchen-complete-step": {
      const idx = parseInt(el.dataset.index || "0", 10);
      state.checkedSteps.add(idx);
      state.kitchenStepIndex = idx + 1;
      rerenderActiveRecipe();
      break;
    }
    case "open-menu-planner":
      planner.openMenuPlannerModal();
      break;
    case "close-menu-planner":
      planner.closeMenuPlannerModal();
      break;
    case "add-menu-course":
      planner.addMenuCourse();
      break;
    case "remove-menu-course":
      planner.removeMenuCourse(parseInt(el.dataset.index || "-1", 10));
      break;
    case "run-menu-plan":
      await planner.runMenuPlan();
      break;
    case "copy-shopping-list":
    case "copy-shopping-markdown":
      await planner.copyMenuShoppingList("markdown");
      break;
    case "copy-shopping-whatsapp":
      await planner.copyMenuShoppingList("whatsapp");
      break;
    case "toggle-pantry-item":
      planner.toggleShoppingPantryItem(el.dataset.itemKey || "");
      break;
    case "clear-pantry-checked":
      planner.clearShoppingPantryItems();
      break;
    case "open-bundle-modal":
      await modals.openBundleModal();
      break;
    case "close-bundle-modal":
      modals.closeBundleModal();
      break;
    case "download-bundle-zip":
      await modals.downloadBundleZip();
      break;
    case "sync-pairing-links":
      await modals.handleSyncPairingLinks();
      break;
    case "print-menu-card":
      planner.printMenuServiceCard();
      break;
    case "open-cellar-modal":
      await planner.openCellarModal();
      break;
    case "close-cellar-modal":
      planner.closeCellarModal();
      break;
    case "select-cellar-bottle":
      await planner.selectCellarBottle(el.dataset.wineSlug || "");
      break;
    case "open-recipe-from-modal":
      planner.closeCellarModal();
      planner.closeMenuPlannerModal();
      selectRecipe(el.dataset.recipeId || "");
      break;
    case "open-quick-capture":
      planner.openQuickCaptureModal();
      break;
    case "close-quick-capture":
      planner.closeQuickCaptureModal();
      break;
    case "open-import-modal":
      importer.openImportModal();
      break;
    case "close-import-modal":
      importer.closeImportModal();
      break;
    case "import-load-demo":
      await importer.loadDemoImportCard();
      break;
    case "import-download-demo":
      await importer.downloadDemoImportCard();
      break;
    case "import-clear-files":
      importer.clearImportFiles();
      break;
    case "import-validate":
      await importer.runImportValidation();
      break;
    case "import-open-editor":
      importer.openImportedDraftInEditor((draft) => editor.openDraftInEditor(draft));
      break;
    case "import-commit":
      await importer.commitRecipeImport((id) => loadInitialData(id));
      break;
    case "quick-capture-preview":
      await submitQuickCapture(false);
      break;
    case "quick-capture-save":
      await submitQuickCapture(true);
      break;
    case "toggle-pantry-chip":
      await togglePantryTerm(el.dataset.term || "");
      break;
    case "toggle-larder-fefo":
      await toggleLarderFefoFilter();
      break;
    case "clear-pantry-chips":
      await clearPantrySelection();
      break;
    case "open-utensils-modal":
      modals.openUtensilsModal();
      break;
    case "close-utensils-modal":
      modals.closeUtensilsModal();
      break;
    case "add-catalog-utensil":
      await addNewCatalogUtensil();
      break;
    case "delete-catalog-utensil":
      await deleteCatalogUtensil(el.dataset.utensilId || "");
      break;
    case "open-editor":
      editor.openRecipeEditor(el.dataset.recipeId || null);
      break;
    case "cancel-editor":
      editor.cancelRecipeEditor((id) => selectRecipe(id));
      break;
    case "save-editor":
      await editor.saveRecipeFromEditor((id) => loadInitialData(id));
      break;
    case "editor-add-utensil-catalog":
      editor.editorAddUtensilFromCatalog();
      break;
    case "editor-add-utensil-custom":
      editor.editorAddCustomUtensil();
      break;
    case "editor-add-subrecipe":
      editor.editorAddSubrecipe();
      break;
    case "editor-add-temperature":
      editor.editorAddRow("temperatures");
      break;
    case "editor-add-ingredient":
      editor.editorAddRow("ingredients");
      break;
    case "editor-add-step":
      editor.editorAddRow("steps");
      break;
    case "editor-remove-row":
      editor.editorRemoveRow(
        el.dataset.editorCollection || "",
        parseInt(el.dataset.index || "-1", 10)
      );
      break;
    case "editor-toggle-technique":
      editor.editorToggleTechnique(el.dataset.technique || "");
      break;
    case "editor-add-custom-technique":
      editor.editorAddCustomTechnique();
      break;
    case "editor-set-allergen":
      editor.editorSetAllergenOverride(
        el.dataset.allergenCode || "",
        el.dataset.allergenMode || "auto"
      );
      break;
    case "improve-text-ai":
      await editor.improveEditorFieldWithAI(el.dataset.aiField || "subtitle", el);
      break;
    case "editor-recalculate-wine":
      await editor.recalculateEditorWinePreview(el);
      break;
    case "recalculate-wine-suggestion": {
      const targetId = el.dataset.recipeId || state.activeRecipeId || "";
      if (targetId) {
        state.wineSuggestionCache.delete(targetId);
        await loadWineSuggestion(targetId, { force: true, preferTags: true });
      }
      break;
    }
    case "toggle-tested":
      await toggleRecipeTested(
        el.dataset.recipeId || "",
        el.dataset.tested === "true"
      );
      break;
    case "cook-recipe":
      await markActiveRecipeCooked(el.dataset.recipeId || "");
      break;
    case "reset-filters":
      await filters.resetAllFilters();
      break;
    case "select-recipe":
      selectRecipe(el.dataset.recipeId || "");
      break;
    case "open-markdown":
      await modals.openMarkdownModal(el.dataset.recipeId || "");
      break;
    case "export-jsonld":
      await modals.downloadRecipeJsonLd(el.dataset.recipeId || "");
      break;
    case "close-markdown-modal":
      modals.closeMarkdownModal();
      break;
    case "download-markdown":
      modals.downloadRawMarkdown();
      break;
    case "copy-markdown":
      await modals.copyRawMarkdown();
      break;
    case "save-markdown":
      await saveRawMarkdownChanges();
      break;
    case "print-sheet":
      document.body.dataset.printTarget = "recipe";
      window.print();
      break;
    case "duplicate-recipe":
      await editor.duplicateRecipe(el.dataset.recipeId || "", (id) =>
        loadInitialData(id)
      );
      break;
    case "delete-recipe":
      await editor.confirmDeleteRecipe(el.dataset.recipeId || "", (id) =>
        loadInitialData(id)
      );
      break;
    case "switch-scaling-mode":
      state.currentViewScalingMode = el.dataset.mode || "servings";
      rerenderActiveRecipe();
      break;
    case "set-scale-factor":
      state.currentScaleFactor = Number(el.dataset.factor) || 1.0;
      rerenderActiveRecipe();
      break;
    case "toggle-ingredient": {
      const idx = parseInt(el.dataset.index || "-1", 10);
      if (idx >= 0) {
        if (state.checkedIngredients.has(idx)) state.checkedIngredients.delete(idx);
        else state.checkedIngredients.add(idx);
        rerenderActiveRecipe();
      }
      break;
    }
    case "toggle-step": {
      const idx = parseInt(el.dataset.index || "-1", 10);
      if (idx >= 0) {
        if (state.checkedSteps.has(idx)) state.checkedSteps.delete(idx);
        else state.checkedSteps.add(idx);
        rerenderActiveRecipe();
      }
      break;
    }
    case "start-timer":
      timers.startKitchenTimer(
        el.dataset.timerLabel || "Temporizador",
        parseFloat(el.dataset.timerMinutes || "1")
      );
      break;
    case "toggle-pause-timer":
      timers.togglePauseTimer(el.dataset.timerId || "");
      break;
    case "remove-timer":
      timers.removeTimer(el.dataset.timerId || "");
      break;
    case "toggle-quick-iteration":
      document.getElementById("quick-iteration-form")?.classList.toggle("is-hidden");
      break;
    case "save-quick-iteration":
      await saveQuickIteration(el.dataset.recipeId || "");
      break;
    case "quick-toggle-utensil":
      await quickToggleUtensilOwned(el.dataset.utensilId || "");
      break;
    case "reload-initial":
      await loadInitialData();
      break;
    default:
      break;
  }
}

async function handleChangeAction(el) {
  const action = el.dataset.changeAction;
  switch (action) {
    case "apply-filters":
      await filters.applyFilters();
      break;
    case "scale-servings": {
      const factor = computeScaleFactorFromServings(
        el.value,
        parseFloat(el.dataset.baseServings || "0")
      );
      if (factor !== null) {
        state.currentScaleFactor = factor;
        rerenderActiveRecipe();
      }
      break;
    }
    case "scale-base-weight": {
      const factor = computeScaleFactorFromBaseWeight(
        el.value,
        parseFloat(el.dataset.baseWeight || "0")
      );
      if (factor !== null) {
        state.currentScaleFactor = factor;
        rerenderActiveRecipe();
      }
      break;
    }
    case "toggle-catalog-utensil":
      await toggleCatalogUtensilOwned(
        el.dataset.utensilId || "",
        Boolean(el.checked)
      );
      break;
    case "upload-cover-photo":
      await editor.uploadCoverPhoto(el);
      break;
    case "upload-step-photo":
      await editor.uploadStepPhoto(el, parseInt(el.dataset.index || "0", 10));
      break;
    case "upload-quick-it-photo":
      await uploadQuickIterationPhoto(el);
      break;
    case "import-bundle-zip":
      await modals.handleBundleZipImport(el, () => loadInitialData());
      break;
    case "import-select-files":
      await importer.handleImportFilesSelected(el);
      break;
    case "import-format-change":
      state.importFormat = el.value || "auto";
      break;
    case "import-conflict-change":
      state.importConflictPolicy = el.value || "rename";
      break;
    case "menu-course-recipe":
      planner.updateMenuCourseField(
        parseInt(el.dataset.index || "-1", 10),
        "recipe_slug",
        el.value
      );
      break;
    case "menu-course-servings":
      planner.updateMenuCourseField(
        parseInt(el.dataset.index || "-1", 10),
        "servings",
        el.value
      );
      break;
    case "compare-iter-a":
      state.iterationCompareA = parseInt(el.value || "0", 10);
      rerenderActiveRecipe();
      break;
    case "compare-iter-b":
      state.iterationCompareB = parseInt(el.value || "0", 10);
      rerenderActiveRecipe();
      break;
    default:
      break;
  }
}

function setupEventDelegation() {
  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;

    if (target.matches("[data-backdrop-close]")) {
      const modalId = target.dataset.backdropClose;
      if (modalId === "utensils-modal") modals.closeUtensilsModal();
      if (modalId === "markdown-modal") modals.closeMarkdownModal();
      if (modalId === "cellar-modal") planner.closeCellarModal();
      if (modalId === "menu-planner-modal") planner.closeMenuPlannerModal();
      if (modalId === "quick-capture-modal") planner.closeQuickCaptureModal();
      if (modalId === "bundle-modal") modals.closeBundleModal();
      if (modalId === "import-recipe-modal") importer.closeImportModal();
      return;
    }

    const actionEl = target.closest("[data-action]");
    if (actionEl instanceof HTMLElement) {
      void handleClickAction(actionEl);
    }
  });

  document.addEventListener("input", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (target.dataset.inputAction === "apply-filters") {
      filters.scheduleApplyFilters();
      return;
    }
    if (target.dataset.editorCollection) {
      editor.handleEditorFieldUpdate(target);
    }
  });

  document.addEventListener("change", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (target.dataset.changeAction) {
      void handleChangeAction(target);
      return;
    }
    if (target.dataset.editorCollection) {
      editor.handleEditorFieldUpdate(target);
    }
  });

  const railList = document.getElementById("recipe-list-container");
  if (railList) {
    railList.addEventListener(
      "toggle",
      (event) => {
        const target = event.target;
        if (target instanceof HTMLDetailsElement && target.dataset.category) {
          recipeList.handleCategoryToggle(target, target.dataset.category);
        }
      },
      true
    );
  }
}

function setupKeyboardShortcuts() {
  document.addEventListener("keydown", (event) => {
    const tag = (event.target?.tagName || "").toLowerCase();
    const isTyping = tag === "input" || tag === "textarea" || tag === "select";

    if (event.key === "/" && !isTyping) {
      event.preventDefault();
      document.getElementById("filter-search")?.focus();
      return;
    }

    if (event.key === "Escape") {
      modals.closeUtensilsModal();
      modals.closeMarkdownModal();
      planner.closeCellarModal();
      planner.closeMenuPlannerModal();
      planner.closeQuickCaptureModal();
      modals.closeBundleModal();
      importer.closeImportModal();
      return;
    }

    if (state.kitchenModeActive && !isTyping) {
      if (event.key === "ArrowLeft") {
        state.kitchenStepIndex = Math.max(0, state.kitchenStepIndex - 1);
        rerenderActiveRecipe();
      } else if (event.key === "ArrowRight") {
        state.kitchenStepIndex += 1;
        rerenderActiveRecipe();
      }
    }
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  setupEventDelegation();
  setupKeyboardShortcuts();
  importer.setupImportDropzone();
  const deepLinkSlug = extractSlugFromPath(window.location.pathname);
  await loadInitialData(deepLinkSlug);
});

window.addEventListener("popstate", () => {
  const slug = extractSlugFromPath(window.location.pathname);
  if (slug && state.allRecipes.some((r) => r.id === slug)) {
    selectRecipe(slug, { pushHistory: false });
  }
});

window.addEventListener("afterprint", () => {
  delete document.body.dataset.printTarget;
});
