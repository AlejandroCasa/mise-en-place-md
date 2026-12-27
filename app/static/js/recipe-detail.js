// ============================================================================
// Mise en Place MD — Recipe Detail Sheet, Pairing Strip, Kitchen Stage & Cost
// ============================================================================

import {
  getRecipeAllergens,
  renderAllergenBadgesHtml,
  renderSubstitutionGuideHtml,
} from "./allergens.js";
import { ICONS, RESOLUTION_SOURCE_ES, WINE_TYPE_ES } from "./constants.js";
import { renderPrintableRecipeSheetHtml } from "./print-sheet.js";
import {
  checkRecipeEquipmentStatus,
  computeRecipeCostMetrics,
  escapeHtml,
  formatDuration,
  formatNumber,
  getBaseWeightTotal,
  getUtensilMap,
  matchIngredientsForStep,
  state,
} from "./state.js";

export function renderWineSuggestionSlot(slot, data) {
  if (!slot) return;
  if (!data || !data.recommended_wine) {
    slot.innerHTML = `
      <div class="vinum-strip">
        <div class="vinum-strip-header">
          <span class="vinum-heading">${ICONS.wine} <span>Maridaje Vinum Pulse</span></span>
          <span class="vinum-source-badge">Sin catálogo cargado</span>
        </div>
        <p style="font-size: 12.5px; color: var(--ink-secondary);">
          Ejecuta el seed de <code class="font-mono">enology.wines</code> en Vinum Pulse para activar la sugerencia automática de vino de gama media para esta receta.
        </p>
      </div>
    `;
    return;
  }

  const wine = data.recommended_wine;
  const wineTypeEs = WINE_TYPE_ES[data.dominant_wine_type] || data.dominant_wine_type;
  const sourceEs = RESOLUTION_SOURCE_ES[data.resolution_source] || data.resolution_source;
  const band = Array.isArray(data.mid_price_band_eur)
    ? `${formatNumber(data.mid_price_band_eur[0])}–${formatNumber(data.mid_price_band_eur[1])} €`
    : `${formatNumber(data.median_price_eur)} €`;

  const alternativesHtml =
    data.alternatives && data.alternatives.length > 0
      ? `
        <div class="vinum-alts">
          <span style="font-family: var(--font-mono); font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--ink-tertiary);">Alternativas</span>
          ${data.alternatives
            .slice(0, 3)
            .map(
              (alt) => `
                <a href="${escapeHtml(alt.vinum_url)}" target="_blank" rel="noopener noreferrer" class="vinum-alt-link">
                  <span>${escapeHtml(alt.name)}</span>
                  <span class="font-mono" style="color: var(--ink-tertiary);">${formatNumber(alt.price_eur)} €</span>
                </a>
              `
            )
            .join("")}
        </div>
      `
      : "";

  slot.innerHTML = `
    <section class="vinum-strip" aria-label="Maridaje sugerido por Vinum Pulse">
      <div class="vinum-strip-header">
        <span class="vinum-heading">
          ${ICONS.wine}
          <span>Maridaje Sugerido · ${escapeHtml(wineTypeEs)}</span>
          ${
            wine.cellar_quantity > 0
              ? `<span class="cellar-badge">Disponible en tu bodega: ${wine.cellar_quantity} uds.</span>`
              : data.cellar_available_count > 0
                ? `<span class="cellar-badge">En bodega (${escapeHtml(wineTypeEs)}): ${data.cellar_available_count} uds.</span>`
                : ""
          }
        </span>
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span class="vinum-source-badge">${escapeHtml(sourceEs)} · Banda ${escapeHtml(band)}</span>
          <button
            type="button"
            data-action="recalculate-wine-suggestion"
            data-recipe-id="${escapeHtml(data.recipe_slug)}"
            class="btn-ai-improve no-print"
            title="Recalcular maridaje sugerido usando las etiquetas e ingredientes actuales"
          >
            ${ICONS.refresh} <span>Recalcular maridaje</span>
          </button>
        </div>
      </div>

      <div class="vinum-main-grid">
        <div>
          <div class="vinum-wine-name">${escapeHtml(wine.name)} <span class="font-mono" style="font-size: 14px; font-weight: 500; color: var(--ink-tertiary);">${escapeHtml(wine.vintage)}</span></div>
          <div class="vinum-wine-origin">${escapeHtml(wine.winery)} · ${escapeHtml(wine.appellation)} (${escapeHtml(wine.country)})</div>
          ${data.rationale ? `<p class="vinum-rationale">${escapeHtml(data.rationale)}</p>` : ""}
        </div>

        <div class="vinum-specs-box">
          <div class="vinum-metrics">
            <div class="vinum-metric">
              <span class="vinum-metric-label">Ref. botella</span>
              <span class="vinum-metric-val">${formatNumber(wine.price_eur)} €</span>
            </div>
            <div class="vinum-metric">
              <span class="vinum-metric-label">Servicio</span>
              <span class="vinum-metric-val">${formatNumber(wine.serving_temp_c)} °C</span>
            </div>
            <div class="vinum-metric">
              <span class="vinum-metric-label">Copa</span>
              <span class="vinum-metric-val">${escapeHtml(wine.glass_type)}</span>
            </div>
          </div>

          <a
            href="${escapeHtml(wine.vinum_url)}"
            target="_blank"
            rel="noopener noreferrer"
            class="vinum-cta no-print"
          >
            <span>Abrir en Vinum Pulse</span>
            ${ICONS.external}
          </a>
        </div>
      </div>

      ${alternativesHtml}

      ${
        data.cellar_matches && data.cellar_matches.length > 0
          ? `
        <div class="vinum-alts">
          <span style="font-family: var(--font-mono); font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--ready-green);">En tu bodega</span>
          ${data.cellar_matches
            .slice(0, 3)
            .map(
              (cm) => `
            <button type="button" data-action="open-cellar-modal" class="vinum-alt-link" style="cursor:pointer;">
              <span>${escapeHtml(cm.name)}</span>
              <span class="font-mono" style="color: var(--ready-green);">${cm.cellar_quantity} uds.</span>
            </button>
          `
            )
            .join("")}
        </div>
      `
          : ""
      }
    </section>
  `;
}

export function renderKitchenModeStage(recipe) {
  const steps = recipe.steps || [];
  if (steps.length === 0) {
    return `
      <section class="kitchen-stage" aria-label="Modo Cocina Manos Libres">
        <div class="kitchen-stage-head">
          <span class="kitchen-stage-kicker">Modo Cocina · Sin pasos definidos</span>
          <button type="button" data-action="toggle-kitchen-mode" class="btn btn-secondary kitchen-touch-btn">Salir</button>
        </div>
      </section>
    `;
  }

  const clampedIdx = Math.max(0, Math.min(state.kitchenStepIndex, steps.length - 1));
  state.kitchenStepIndex = clampedIdx;
  const activeStep = steps[clampedIdx];
  const isDone = state.checkedSteps.has(clampedIdx);
  const stepLabel = activeStep.title || `Paso ${clampedIdx + 1}`;
  const { matched, isContextual } = matchIngredientsForStep(
    activeStep,
    recipe.ingredients || [],
    state.currentScaleFactor
  );

  return `
    <section class="kitchen-stage" aria-label="Modo Cocina Manos Libres">
      <div class="kitchen-stage-head">
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
          <span class="kitchen-stage-kicker">Paso ${clampedIdx + 1} de ${steps.length}</span>
          <span class="wake-pill ${state.wakeLockActive ? "is-locked" : ""}">
            ${ICONS.sun}
            <span>${state.wakeLockActive ? "Pantalla activa (Wake Lock)" : "Wake Lock no activo"}</span>
          </span>
        </div>
        <button type="button" data-action="toggle-kitchen-mode" class="btn btn-secondary kitchen-touch-btn">
          <span>Salir Modo Cocina</span>
        </button>
      </div>

      <div class="kitchen-progress-track" aria-hidden="true">
        <div class="kitchen-progress-fill" style="width: ${Math.round(((clampedIdx + 1) / steps.length) * 100)}%;"></div>
      </div>

      <div class="kitchen-step-grid">
        <div class="kitchen-step-main">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px;">
            <h2 class="kitchen-step-title">${escapeHtml(stepLabel)}</h2>
            ${activeStep.temp_c !== null && activeStep.temp_c !== undefined ? `<span class="step-temp-pill">${activeStep.temp_c} °C</span>` : ""}
          </div>
          <p class="kitchen-step-instruction">${escapeHtml(activeStep.instruction)}</p>
          ${
            activeStep.critical_point
              ? `<div class="step-pcc" style="margin-top:14px;"><span class="step-pcc-label">PCC</span><span>${escapeHtml(activeStep.critical_point)}</span></div>`
              : ""
          }
        </div>

        <aside class="kitchen-step-ingredients">
          <div class="equipment-col-title">${isContextual ? "Ingredientes de este paso" : "Ingredientes clave"}</div>
          <ul class="ingredient-list">
            ${matched
              .map(
                (ing) => `
              <li class="ingredient-row">
                <span class="ingredient-name">${escapeHtml(ing.name)}</span>
                <span class="ingredient-qty">${escapeHtml(ing.scaledAmount)} ${escapeHtml(ing.unit || "")}</span>
              </li>
            `
              )
              .join("")}
          </ul>
        </aside>
      </div>

      <div class="kitchen-controls-bar">
        <button
          type="button"
          data-action="kitchen-prev-step"
          class="btn btn-secondary kitchen-touch-btn"
          ${clampedIdx === 0 ? "disabled" : ""}
        >
          ${ICONS.chevronLeft} <span>Anterior</span>
        </button>

        <div style="display:flex;gap:10px;flex-wrap:wrap;">
          ${
            activeStep.duration_minutes
              ? `<button
                  type="button"
                  data-action="start-timer"
                  data-timer-label="${escapeHtml(stepLabel)}"
                  data-timer-minutes="${activeStep.duration_minutes}"
                  class="btn btn-secondary kitchen-touch-btn"
                >
                  ${ICONS.clock} <span>Timer ${activeStep.duration_minutes} min</span>
                </button>`
              : ""
          }
          <button
            type="button"
            data-action="kitchen-complete-step"
            data-index="${clampedIdx}"
            class="btn ${isDone ? "btn-secondary" : "btn-accent"} kitchen-touch-btn"
          >
            ${ICONS.check} <span>${isDone ? "Completado" : "Hecho y siguiente"}</span>
          </button>
        </div>

        <button
          type="button"
          data-action="kitchen-next-step"
          class="btn btn-primary kitchen-touch-btn"
          ${clampedIdx >= steps.length - 1 ? "disabled" : ""}
        >
          <span>Siguiente</span> ${ICONS.chevronRightLg}
        </button>
      </div>
    </section>
  `;
}

export function renderCostingStripHtml(recipe) {
  const wineSuggestion = state.wineSuggestionCache.get(recipe.id) || null;
  const cost = computeRecipeCostMetrics(recipe, wineSuggestion, state.currentScaleFactor);
  if (cost.foodTotal === null && cost.winePrice === null) {
    return "";
  }
  return `
    <div class="costing-strip" aria-label="Escandallo económico por comensal">
      <div class="costing-cell">
        <span class="telemetry-label">Escandallo ingredientes</span>
        <span class="costing-value">${cost.foodTotal !== null ? `${formatNumber(cost.foodTotal)} €` : "Sin costes"}</span>
        <span class="telemetry-note">${cost.pricedCount}/${cost.totalIngredients} con precio</span>
      </div>
      <div class="costing-cell">
        <span class="telemetry-label">Plato / ración</span>
        <span class="costing-value">${cost.foodPerServing !== null ? `${formatNumber(cost.foodPerServing)} €` : "N/D"}</span>
      </div>
      <div class="costing-cell">
        <span class="telemetry-label">Vino Vinum Pulse / rac.</span>
        <span class="costing-value">${cost.winePerServing !== null ? `${formatNumber(cost.winePerServing)} €` : "N/D"}</span>
        ${cost.winePrice !== null ? `<span class="telemetry-note">Botella ${formatNumber(cost.winePrice)} €</span>` : ""}
      </div>
      <div class="costing-cell">
        <span class="telemetry-label">Total menú + vino / com.</span>
        <span class="costing-value accent">${cost.totalPerGuest !== null ? `${formatNumber(cost.totalPerGuest)} €` : "N/D"}</span>
      </div>
    </div>
  `;
}

export function renderIterationComparisonHtml(iterations) {
  const idxA = Math.max(0, Math.min(state.iterationCompareA, iterations.length - 1));
  const idxB = Math.max(0, Math.min(state.iterationCompareB, iterations.length - 1));
  const itA = iterations[idxA];
  const itB = iterations[idxB];
  const optionsHtml = (selectedIdx) =>
    iterations
      .map(
        (it, i) =>
          `<option value="${i}" ${i === selectedIdx ? "selected" : ""}>${escapeHtml(it.version)} (${escapeHtml(it.date)})</option>`
      )
      .join("");

  return `
    <div class="rd-compare-box no-print">
      <div class="rd-compare-head">
        <span style="display:flex;align-items:center;gap:6px;font-size:12px;font-weight:600;color:var(--ink-secondary);">
          ${ICONS.compare} <span>Comparar versiones</span>
        </span>
        <div style="display:flex;gap:8px;align-items:center;">
          <select data-change-action="compare-iter-a" class="control-select font-mono" style="width:auto;" aria-label="Versión base">${optionsHtml(idxA)}</select>
          <span style="font-size:11px;color:var(--ink-tertiary);">vs</span>
          <select data-change-action="compare-iter-b" class="control-select font-mono" style="width:auto;" aria-label="Versión comparada">${optionsHtml(idxB)}</select>
        </div>
      </div>
      <div class="rd-compare-grid">
        <div class="rd-compare-col">
          <div class="iteration-head">
            <span class="meta-pill">${escapeHtml(itA.version)}</span>
            <span class="font-mono" style="font-size:11px;color:var(--ink-tertiary);">${escapeHtml(itA.date)}</span>
          </div>
          <p style="font-size:12.5px;">${escapeHtml(itA.changes)}</p>
          ${itA.next_steps ? `<p class="iteration-next">Hipótesis: ${escapeHtml(itA.next_steps)}</p>` : ""}
          ${itA.photo ? `<img src="${escapeHtml(itA.photo)}" alt="${escapeHtml(itA.version)}" class="step-photo" style="margin-top:6px;" />` : ""}
        </div>
        <div class="rd-compare-col">
          <div class="iteration-head">
            <span class="meta-pill meta-pill-dark">${escapeHtml(itB.version)}</span>
            <span class="font-mono" style="font-size:11px;color:var(--ink-tertiary);">${escapeHtml(itB.date)}</span>
          </div>
          <p style="font-size:12.5px;">${escapeHtml(itB.changes)}</p>
          ${itB.next_steps ? `<p class="iteration-next">Hipótesis: ${escapeHtml(itB.next_steps)}</p>` : ""}
          ${itB.photo ? `<img src="${escapeHtml(itB.photo)}" alt="${escapeHtml(itB.version)}" class="step-photo" style="margin-top:6px;" />` : ""}
        </div>
      </div>
    </div>
  `;
}

export function renderRecipeDetail(recipe) {
  const container = document.getElementById("recipe-detail-container");
  if (!container) return;

  const uMap = getUtensilMap();
  const eqStatus = checkRecipeEquipmentStatus(recipe);
  const mandatoryUtensils = (recipe.utensils || []).filter((u) => u.mandatory);
  const optionalUtensils = (recipe.utensils || []).filter((u) => !u.mandatory);

  const baseWeight100 = getBaseWeightTotal(recipe);
  const scaledBaseWeight =
    Math.round(baseWeight100 * state.currentScaleFactor * 10) / 10;
  const scaledServings =
    Math.round(recipe.servings * state.currentScaleFactor * 100) / 100;

  const usedInRecipes = state.allRecipes.filter((other) =>
    (other.subrecipes || []).some((sr) => sr.recipe_id === recipe.id)
  );

  const ingredientGroups = {};
  for (let idx = 0; idx < (recipe.ingredients || []).length; idx++) {
    const ing = recipe.ingredients[idx];
    const gName = ing.group || "Principal";
    if (!ingredientGroups[gName]) ingredientGroups[gName] = [];
    ingredientGroups[gName].push({ ...ing, _idx: idx });
  }

  const activeMin =
    (recipe.timings?.prep_minutes || 0) + (recipe.timings?.cook_minutes || 0);
  const totalMin = activeMin + (recipe.timings?.rest_minutes || 0);
  const wineSuggestion = state.wineSuggestionCache.get(recipe.id) || null;
  const allergens = getRecipeAllergens(recipe, state.allRecipes);
  const substitutionsHtml = renderSubstitutionGuideHtml(recipe.substitutions || []);

  const printSheetHtml = renderPrintableRecipeSheetHtml(recipe, {
    allRecipes: state.allRecipes,
    scaleFactor: state.currentScaleFactor,
    scalingMode: state.currentViewScalingMode,
    wineSuggestion,
  });

  container.innerHTML = `
    <article class="sheet-container screen-only-sheet">

      <header class="sheet-header">
        <div class="sheet-toolbar">
          <div class="sheet-meta-inline">
            <span class="meta-pill ${recipe.is_subrecipe ? "meta-pill-dark" : ""}">
              ${recipe.is_subrecipe ? "Elaboración Base" : escapeHtml(recipe.category)}
            </span>
            <span>Dificultad ${recipe.difficulty}/5</span>
            <span>·</span>
            <span>Nota ${(recipe.rating || 0).toFixed(1)}/5</span>
          </div>

          <div class="sheet-actions no-print">
            <button
              type="button"
              data-action="cook-recipe"
              data-recipe-id="${escapeHtml(recipe.id)}"
              class="btn btn-secondary btn-sm"
              title="Registrar evento culinary.recipe_cooked y descontar ingredientes en Larder-Ledger"
            >
              ${ICONS.play} <span>Marcar Cocinada</span>
            </button>
            <button
              type="button"
              data-action="toggle-tested"
              data-recipe-id="${escapeHtml(recipe.id)}"
              data-tested="${recipe.tested ? "false" : "true"}"
              class="btn ${recipe.tested ? "btn-tested-active" : "btn-ghost"} btn-sm"
              title="${recipe.tested ? "Quitar marca de receta probada" : "Marcar esta receta como ya probada por mí"}"
            >
              ${ICONS.check} <span>${recipe.tested ? "Probada" : "Marcar probada"}</span>
            </button>
            <button type="button" data-action="open-markdown" data-recipe-id="${escapeHtml(recipe.id)}" class="btn btn-ghost btn-sm" title="Ver o editar fuente Markdown + YAML">
              ${ICONS.code} <span>Markdown</span>
            </button>
            <button type="button" data-action="export-jsonld" data-recipe-id="${escapeHtml(recipe.id)}" class="btn btn-ghost btn-sm" title="Exportar ficha técnica estructurada Schema.org JSON-LD">
              ${ICONS.code} <span>JSON-LD</span>
            </button>
            <button type="button" data-action="print-sheet" class="btn btn-ghost btn-sm" title="Imprimir ficha técnica A4">
              ${ICONS.print} <span>Imprimir A4</span>
            </button>
            <button type="button" data-action="duplicate-recipe" data-recipe-id="${escapeHtml(recipe.id)}" class="btn btn-ghost btn-sm" title="Crear variante duplicada">
              ${ICONS.copy} <span>Duplicar</span>
            </button>
            <button type="button" data-action="open-editor" data-recipe-id="${escapeHtml(recipe.id)}" class="btn btn-primary btn-sm">
              ${ICONS.edit} <span>Editar</span>
            </button>
            <button type="button" data-action="delete-recipe" data-recipe-id="${escapeHtml(recipe.id)}" class="btn btn-danger-ghost btn-sm" aria-label="Eliminar receta" title="Eliminar receta">
              ${ICONS.trash}
            </button>
          </div>
        </div>

        ${
          state.cookStatusBanner && state.cookStatusBanner.recipeId === recipe.id
            ? `<div class="cook-status-banner is-${escapeHtml(state.cookStatusBanner.tone || "ok")} no-print" role="status">${escapeHtml(state.cookStatusBanner.message || "")}</div>`
            : ""
        }

        <div class="sheet-hero-grid ${recipe.cover_photo ? "has-photo" : ""}">
          <div>
            <h1 class="sheet-title">${escapeHtml(recipe.title)}</h1>
            ${recipe.subtitle ? `<p class="sheet-subtitle">${escapeHtml(recipe.subtitle)}</p>` : ""}

            ${
              (recipe.techniques && recipe.techniques.length > 0) ||
              (recipe.tags && recipe.tags.length > 0)
                ? `
              <div class="sheet-taxonomy">
                ${(recipe.techniques || []).map((t) => `<span class="tech-tag">${escapeHtml(t)}</span>`).join("")}
                ${(recipe.tags || []).map((tag) => `<span class="hash-tag">#${escapeHtml(tag)}</span>`).join("")}
              </div>
            `
                : ""
            }
            <div class="sheet-allergens" aria-label="Alérgenos obligatorios EU-14">
              <span class="allergen-kicker">Alérgenos EU-14</span>
              ${renderAllergenBadgesHtml(allergens, { showEmpty: true })}
              ${recipe.allergen_overrides?.notes ? `<span class="allergen-override-note">${escapeHtml(recipe.allergen_overrides.notes)}</span>` : ""}
            </div>
          </div>

          ${
            recipe.cover_photo
              ? `
            <div class="sheet-cover-frame">
              <img src="${escapeHtml(recipe.cover_photo)}" alt="${escapeHtml(recipe.title)}" />
            </div>
          `
              : ""
          }
        </div>

        <div class="telemetry-strip">
          <div class="telemetry-cell">
            <span class="telemetry-label">Mise en place</span>
            <span class="telemetry-value">${formatDuration(recipe.timings?.prep_minutes || 0)}</span>
          </div>
          <div class="telemetry-cell">
            <span class="telemetry-label">Cocción activa</span>
            <span class="telemetry-value">${formatDuration(recipe.timings?.cook_minutes || 0)}</span>
          </div>
          <div class="telemetry-cell">
            <span class="telemetry-label">Reposo / Ferm.</span>
            <span class="telemetry-value accent">${formatDuration(recipe.timings?.rest_minutes || 0)}</span>
            ${recipe.timings?.rest_notes ? `<span class="telemetry-note">${escapeHtml(recipe.timings.rest_notes)}</span>` : ""}
          </div>
          <div class="telemetry-cell">
            <span class="telemetry-label">Tiempo total</span>
            <span class="telemetry-value">${formatDuration(totalMin)}</span>
            <span class="telemetry-note">Activo: ${formatDuration(activeMin)}</span>
          </div>
        </div>
      </header>

      <div id="vinum-pairing-slot"></div>

      <div id="recipe-costing-slot">${renderCostingStripHtml(recipe)}</div>

      ${state.kitchenModeActive ? renderKitchenModeStage(recipe) : ""}

      <div class="sheet-body-grid">
        <div style="display: flex; flex-direction: column; gap: 28px;">
          <section class="scaler-instrument" aria-label="Escalado de escandallo">
            <div class="scaler-top">
              <span class="scaler-title">Escandallo & Escalado</span>
              <div class="segmented-toggle no-print" role="group" aria-label="Modo de escalado">
                <button
                  type="button"
                  data-action="switch-scaling-mode"
                  data-mode="servings"
                  class="segmented-btn ${state.currentViewScalingMode === "servings" ? "is-active" : ""}"
                >Raciones</button>
                <button
                  type="button"
                  data-action="switch-scaling-mode"
                  data-mode="bakers_pct"
                  class="segmented-btn ${state.currentViewScalingMode === "bakers_pct" ? "is-active" : ""}"
                >% Panadero</button>
              </div>
            </div>

            ${
              state.currentViewScalingMode === "servings"
                ? `
              <div class="scaler-controls">
                <div>
                  <span style="font-size: 11px; color: var(--ink-inverse-muted);">Rendimiento (${escapeHtml(recipe.yield_unit)})</span>
                  <div class="scaler-input-group">
                    <input
                      type="number"
                      step="any"
                      min="0.1"
                      value="${scaledServings}"
                      data-change-action="scale-servings"
                      data-base-servings="${recipe.servings}"
                      class="scaler-number-input"
                      aria-label="Rendimiento deseado"
                    />
                    <span style="font-size: 12px; color: var(--ink-inverse-muted);">${escapeHtml(recipe.yield_unit)}</span>
                  </div>
                </div>
                <div class="scaler-presets no-print">
                  ${[0.5, 1, 1.5, 2, 3]
                    .map(
                      (factor) => `
                    <button
                      type="button"
                      data-action="set-scale-factor"
                      data-factor="${factor}"
                      class="preset-btn ${Math.abs(state.currentScaleFactor - factor) < 0.01 ? "is-active" : ""}"
                    >${factor}x</button>
                  `
                    )
                    .join("")}
                </div>
              </div>
            `
                : `
              <div class="scaler-controls">
                <div>
                  <span style="font-size: 11px; color: var(--ink-inverse-muted);">Peso base (100% referencia)</span>
                  <div class="scaler-input-group">
                    <input
                      type="number"
                      step="10"
                      min="10"
                      value="${scaledBaseWeight}"
                      data-change-action="scale-base-weight"
                      data-base-weight="${baseWeight100}"
                      class="scaler-number-input"
                      aria-label="Peso base en gramos"
                    />
                    <span class="font-mono" style="font-size: 12px; color: var(--ink-inverse-muted);">g</span>
                  </div>
                </div>
                <div style="text-align: right;">
                  <span style="display: block; font-size: 11px; color: var(--ink-inverse-muted);">Factor</span>
                  <span class="font-mono" style="font-size: 14px; font-weight: 600;">${(state.currentScaleFactor * 100).toFixed(0)}% (${state.currentScaleFactor.toFixed(2)}x)</span>
                </div>
              </div>
            `
            }
          </section>

          <section class="section-block">
            <div class="section-heading-row">
              <h2 class="section-heading">Ingredientes</h2>
              <span class="section-sub-hint no-print">Pulsa para marcar</span>
            </div>

            <div style="display: flex; flex-direction: column; gap: 18px;">
              ${Object.entries(ingredientGroups)
                .map(
                  ([groupName, items]) => `
                <div>
                  ${
                    Object.keys(ingredientGroups).length > 1 || groupName !== "Principal"
                      ? `<h3 class="ingredient-group-title">${escapeHtml(groupName)}</h3>`
                      : ""
                  }
                  <ul class="ingredient-list">
                    ${items
                      .map((ing) => {
                        const isChecked = state.checkedIngredients.has(ing._idx);
                        const scaledAmt =
                          ing.amount !== null && ing.amount !== undefined
                            ? formatNumber(ing.amount * state.currentScaleFactor)
                            : "";
                        const pct =
                          baseWeight100 > 0 && ing.amount
                            ? ((ing.amount / baseWeight100) * 100).toFixed(1)
                            : null;

                        return `
                          <li data-action="toggle-ingredient" data-index="${ing._idx}" class="ingredient-row ${isChecked ? "is-checked" : ""}">
                            <div class="ingredient-left">
                              <input type="checkbox" ${isChecked ? "checked" : ""} tabindex="-1" aria-hidden="true" />
                              <div>
                                <span class="ingredient-name">${escapeHtml(ing.name)}</span>
                                ${ing.is_base_weight ? `<span class="base-weight-tag">100%</span>` : ""}
                                ${ing.notes ? `<div class="ingredient-note">${escapeHtml(ing.notes)}</div>` : ""}
                              </div>
                            </div>
                            <div class="ingredient-qty">
                              <div>${scaledAmt} ${escapeHtml(ing.unit || "")}</div>
                              ${
                                state.currentViewScalingMode === "bakers_pct" && pct !== null
                                  ? `<div class="ingredient-pct">${pct}%</div>`
                                  : ""
                              }
                            </div>
                          </li>
                        `;
                      })
                      .join("")}
                  </ul>
                </div>
              `
                )
                .join("")}
            </div>
            ${substitutionsHtml}
          </section>

          ${
            recipe.temperatures && recipe.temperatures.length > 0
              ? `
            <section class="section-block">
              <div class="section-heading-row">
                <h2 class="section-heading">Control Térmico</h2>
              </div>
              <div class="temp-list">
                ${recipe.temperatures
                  .map(
                    (tp) => `
                  <div class="temp-row">
                    <div>
                      <div style="font-size: 13px; font-weight: 600; color: var(--ink-primary);">${escapeHtml(tp.stage)}</div>
                      ${tp.notes ? `<div style="font-size: 12px; color: var(--ink-tertiary);">${escapeHtml(tp.notes)}</div>` : ""}
                    </div>
                    <span class="temp-badge">${tp.temp_c} °C</span>
                  </div>
                `
                  )
                  .join("")}
              </div>
            </section>
          `
              : ""
          }
        </div>

        <div style="display: flex; flex-direction: column; gap: 32px;">
          <section class="section-block">
            <div class="section-heading-row">
              <h2 class="section-heading">Procedimiento</h2>
              <span class="section-sub-hint">${(recipe.steps || []).length} pasos</span>
            </div>

            <div class="steps-list">
              ${(recipe.steps || [])
                .map((step, idx) => {
                  const isDone = state.checkedSteps.has(idx);
                  const stepLabel = step.title || `Paso ${idx + 1}`;
                  return `
                    <div class="step-row ${isDone ? "is-done" : ""}">
                      <div class="step-header">
                        <button type="button" class="step-trigger" data-action="toggle-step" data-index="${idx}">
                          <span class="step-index">${isDone ? ICONS.check : step.order || idx + 1}</span>
                          <span class="step-title">${escapeHtml(stepLabel)}</span>
                        </button>

                        <div class="step-badges">
                          ${
                            step.temp_c !== null &&
                            step.temp_c !== undefined &&
                            step.temp_c !== ""
                              ? `<span class="step-temp-pill">${step.temp_c} °C</span>`
                              : ""
                          }
                          ${
                            step.duration_minutes
                              ? `<button
                                  type="button"
                                  data-action="start-timer"
                                  data-timer-label="${escapeHtml(stepLabel)}"
                                  data-timer-minutes="${step.duration_minutes}"
                                  class="step-timer-btn no-print"
                                  title="Iniciar temporizador para este paso"
                                >
                                  ${ICONS.clock}
                                  <span>${step.duration_minutes} min</span>
                                </button>`
                              : ""
                          }
                        </div>
                      </div>

                      <p class="step-instruction">${escapeHtml(step.instruction)}</p>

                      ${
                        step.critical_point
                          ? `
                        <div class="step-pcc">
                          <span class="step-pcc-label">PCC</span>
                          <span>${escapeHtml(step.critical_point)}</span>
                        </div>
                      `
                          : ""
                      }

                      ${
                        step.photo
                          ? `<img src="${escapeHtml(step.photo)}" alt="Paso ${idx + 1}" class="step-photo" />`
                          : ""
                      }
                    </div>
                  `;
                })
                .join("")}
            </div>
          </section>

          ${
            recipe.plating_notes || recipe.chef_notes
              ? `
            <section class="notes-grid">
              ${
                recipe.plating_notes
                  ? `
                <div>
                  <h3 class="note-block-title">Emplatado y Pase</h3>
                  <p class="note-block-body">${escapeHtml(recipe.plating_notes)}</p>
                </div>
              `
                  : ""
              }
              ${
                recipe.chef_notes
                  ? `
                <div>
                  <h3 class="note-block-title">Notas Técnicas y Conservación</h3>
                  <p class="note-block-body">${escapeHtml(recipe.chef_notes)}</p>
                </div>
              `
                  : ""
              }
            </section>
          `
              : ""
          }

          <section class="section-block" style="padding-top: 20px; border-top: 1px solid var(--hairline);">
            <div class="section-heading-row" style="border-bottom: none; padding-bottom: 0;">
              <h2 class="section-heading">Cuaderno I+D</h2>
              <button type="button" data-action="toggle-quick-iteration" class="btn btn-secondary btn-sm no-print">
                ${ICONS.plus} <span>Anotar prueba</span>
              </button>
            </div>

            <div id="quick-iteration-form" class="quick-form-panel is-hidden">
              <div class="filters-grid-2">
                <div>
                  <label for="quick-it-version" class="field-label">Versión</label>
                  <input id="quick-it-version" type="text" value="v1.${(recipe.iterations || []).length + 1}" class="control-input font-mono" />
                </div>
                <div>
                  <label for="quick-it-date" class="field-label">Fecha</label>
                  <input id="quick-it-date" type="date" value="${new Date().toISOString().slice(0, 10)}" class="control-input font-mono" />
                </div>
              </div>
              <div>
                <label for="quick-it-changes" class="field-label">Ajustes probados y resultado sensorial</label>
                <textarea id="quick-it-changes" rows="2" placeholder="Ej. Subida de horno a 255 °C, mejor greñado..." class="control-textarea"></textarea>
              </div>
              <div>
                <label for="quick-it-next" class="field-label">Hipótesis para la siguiente prueba</label>
                <input id="quick-it-next" type="text" placeholder="Ej. Reducir sal un 0.2%..." class="control-input" />
              </div>
              <div>
                <label for="quick-it-photo" class="field-label">Foto de iteración (opcional)</label>
                <div style="display:flex;gap:8px;align-items:center;">
                  <input id="quick-it-photo" type="text" placeholder="/media/prueba.webp" class="control-input font-mono" />
                  <label class="btn btn-secondary btn-sm" style="cursor:pointer;height:33px;">
                    ${ICONS.upload} <span>Subir</span>
                    <input type="file" accept="image/*" class="is-hidden" data-change-action="upload-quick-it-photo" />
                  </label>
                </div>
              </div>
              <div style="display: flex; justify-content: flex-end; gap: 8px;">
                <button type="button" data-action="toggle-quick-iteration" class="btn btn-ghost btn-sm">Cancelar</button>
                <button type="button" data-action="save-quick-iteration" data-recipe-id="${escapeHtml(recipe.id)}" class="btn btn-accent btn-sm">Guardar nota</button>
              </div>
            </div>

            ${
              !recipe.iterations || recipe.iterations.length === 0
                ? `<p style="font-size: 13px; color: var(--ink-tertiary);">Sin iteraciones registradas todavía.</p>`
                : `
              ${
                recipe.iterations.length >= 2
                  ? renderIterationComparisonHtml(recipe.iterations)
                  : ""
              }
              <div>
                ${recipe.iterations
                  .map(
                    (it) => `
                  <div class="iteration-item">
                    <div class="iteration-head">
                      <span class="meta-pill">${escapeHtml(it.version)}</span>
                      <span class="font-mono" style="font-size: 11px; color: var(--ink-tertiary);">${escapeHtml(it.date)}</span>
                    </div>
                    <p style="font-size: 13px; color: var(--ink-primary);">${escapeHtml(it.changes)}</p>
                    ${it.next_steps ? `<p class="iteration-next">Siguiente ajuste: ${escapeHtml(it.next_steps)}</p>` : ""}
                    ${it.photo ? `<img src="${escapeHtml(it.photo)}" alt="Iteración ${escapeHtml(it.version)}" class="step-photo" style="margin-top:8px;" />` : ""}
                  </div>
                `
                  )
                  .join("")}
              </div>
            `
            }
          </section>
        </div>
      </div>

      <section class="section-block" style="padding-top: 24px; border-top: 1px solid var(--hairline);">
        <div class="section-heading-row">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
            <h2 class="section-heading">Equipamiento</h2>
            <span class="meta-pill ${eqStatus.canCookMandatory ? "meta-pill-ok" : "meta-pill-alert"}">
              ${
                eqStatus.canCookMandatory
                  ? "Equipo obligatorio disponible"
                  : `Falta ${eqStatus.missingMandatory.length} obligatorio`
              }
            </span>
          </div>
          <button type="button" data-action="open-utensils-modal" class="btn btn-ghost btn-sm no-print">
            <span>Gestionar inventario</span> ${ICONS.arrowRight}
          </button>
        </div>

        <div class="equipment-grid">
          <div>
            <div class="equipment-col-title">Obligatorios (${mandatoryUtensils.length})</div>
            ${
              mandatoryUtensils.length === 0
                ? `<p style="font-size: 12.5px; color: var(--ink-tertiary);">Ningún utensilio especial obligatorio.</p>`
                : mandatoryUtensils
                    .map((u) => {
                      const catItem = uMap[u.utensil_id];
                      const isOwned = catItem ? catItem.owned : true;
                      return `
                        <div class="equipment-row">
                          <div>
                            <div style="font-size: 13.5px; font-weight: 600; color: var(--ink-primary);">${escapeHtml(u.name)}</div>
                            ${u.notes ? `<div style="font-size: 12px; color: var(--ink-tertiary);">${escapeHtml(u.notes)}</div>` : ""}
                          </div>
                          <button
                            type="button"
                            data-action="quick-toggle-utensil"
                            data-utensil-id="${escapeHtml(u.utensil_id)}"
                            class="meta-pill no-print ${isOwned ? "meta-pill-ok" : "meta-pill-alert"}"
                            style="cursor: pointer;"
                            title="Cambiar disponibilidad en tu cocina"
                          >
                            ${isOwned ? "Disponible" : "Falta"}
                          </button>
                        </div>
                      `;
                    })
                    .join("")
            }
          </div>

          <div>
            <div class="equipment-col-title">Opcionales / Sustituibles (${optionalUtensils.length})</div>
            ${
              optionalUtensils.length === 0
                ? `<p style="font-size: 12.5px; color: var(--ink-tertiary);">Sin utensilios opcionales registrados.</p>`
                : optionalUtensils
                    .map((u) => {
                      const catItem = uMap[u.utensil_id];
                      const isOwned = catItem ? catItem.owned : true;
                      return `
                        <div class="equipment-row">
                          <div>
                            <div style="font-size: 13.5px; font-weight: 500; color: var(--ink-primary);">${escapeHtml(u.name)}</div>
                            ${u.notes ? `<div style="font-size: 12px; color: var(--ink-tertiary);">Alternativa: ${escapeHtml(u.notes)}</div>` : ""}
                          </div>
                          <button
                            type="button"
                            data-action="quick-toggle-utensil"
                            data-utensil-id="${escapeHtml(u.utensil_id)}"
                            class="meta-pill no-print"
                            style="cursor: pointer;"
                            title="Cambiar disponibilidad en tu cocina"
                          >
                            ${isOwned ? "Disponible" : "Usar alt."}
                          </button>
                        </div>
                      `;
                    })
                    .join("")
            }
          </div>
        </div>

        ${
          (recipe.subrecipes && recipe.subrecipes.length > 0) ||
          usedInRecipes.length > 0
            ? `
          <div class="subrecipes-strip">
            ${
              recipe.subrecipes && recipe.subrecipes.length > 0
                ? `
              <div style="display: flex; flex-direction: column; gap: 8px;">
                <div class="equipment-col-title">Sub-recetas requeridas</div>
                ${recipe.subrecipes
                  .map((sr) => {
                    const scaledAmt =
                      sr.amount !== null && sr.amount !== undefined
                        ? formatNumber(sr.amount * state.currentScaleFactor)
                        : "";
                    const targetExists = state.allRecipes.some(
                      (r) => r.id === sr.recipe_id
                    );
                    return `
                      <div class="subrecipe-row">
                        <div>
                          <div style="font-size: 13px; font-weight: 600;">${escapeHtml(sr.name)}</div>
                          <div class="font-mono" style="font-size: 11.5px; color: var(--ink-tertiary);">
                            ${scaledAmt} ${escapeHtml(sr.unit || "")}${sr.notes ? ` · ${escapeHtml(sr.notes)}` : ""}
                          </div>
                        </div>
                        ${
                          targetExists
                            ? `<button type="button" data-action="select-recipe" data-recipe-id="${escapeHtml(sr.recipe_id)}" class="btn btn-secondary btn-sm">
                                <span>Abrir</span> ${ICONS.arrowRight}
                              </button>`
                            : `<span class="font-mono" style="font-size: 11px; color: var(--ink-muted);">${escapeHtml(sr.recipe_id)}</span>`
                        }
                      </div>
                    `;
                  })
                  .join("")}
              </div>
            `
                : ""
            }

            ${
              usedInRecipes.length > 0
                ? `
              <div style="display: flex; flex-direction: column; gap: 8px;">
                <div class="equipment-col-title">Utilizada como base en</div>
                <div style="display: flex; flex-wrap: wrap; gap: 8px;">
                  ${usedInRecipes
                    .map(
                      (parent) => `
                    <button type="button" data-action="select-recipe" data-recipe-id="${escapeHtml(parent.id)}" class="btn btn-secondary btn-sm">
                      <span>${escapeHtml(parent.title)}</span> ${ICONS.arrowRight}
                    </button>
                  `
                    )
                    .join("")}
                </div>
              </div>
            `
                : ""
            }
          </div>
        `
            : ""
        }
      </section>
    </article>
    ${printSheetHtml}
  `;

  if (state.wineSuggestionCache.has(recipe.id)) {
    renderWineSuggestionSlot(
      document.getElementById("vinum-pairing-slot"),
      state.wineSuggestionCache.get(recipe.id)
    );
  }
}

export function renderEmptyState() {
  const container = document.getElementById("recipe-detail-container");
  if (!container) return;
  container.innerHTML = `
    <div class="empty-state">
      <div style="color: var(--ink-tertiary);">${ICONS.book}</div>
      <h2 class="section-heading">Tu recetario técnico está listo</h2>
      <p style="font-size: 13.5px; max-width: 44ch;">
        Selecciona una elaboración en el índice izquierdo o crea una nueva ficha técnica con escandallo y maridaje.
      </p>
      <button type="button" data-action="open-editor" class="btn btn-accent">
        ${ICONS.plus} <span>Crear primera receta</span>
      </button>
    </div>
  `;
}

export function renderErrorState(message) {
  const container = document.getElementById("recipe-detail-container");
  if (!container) return;
  container.innerHTML = `
    <div class="empty-state">
      <h2 class="section-heading" style="color: var(--thermal-red);">Error de conexión</h2>
      <p style="font-size: 13.5px; max-width: 46ch;">${escapeHtml(message)}</p>
      <button type="button" data-action="reload-initial" class="btn btn-secondary">Reintentar</button>
    </div>
  `;
}
