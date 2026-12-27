// ============================================================================
// Mise en Place MD — Editorial A4 Printable Kitchen Sheet & Service Card
// ============================================================================

import { aggregateMenuAllergens, getRecipeAllergens } from "./allergens.js";
import {
  escapeHtml,
  formatDuration,
  formatNumber,
  getBaseWeightTotal,
} from "./state.js";

function computeSubrecipeChildScale(child, linkAmount, parentScale) {
  if (linkAmount === null || linkAmount === undefined || !child?.servings) {
    return parentScale;
  }
  const unit = String(child.yield_unit || "").trim().toLowerCase();
  if ((unit === "g" || unit === "ml") && Number(child.servings) >= 100) {
    return (Number(linkAmount) * parentScale) / Number(child.servings);
  }
  return parentScale;
}

export function explodeSubrecipesTree(
  recipe,
  allRecipes = [],
  scaleFactor = 1.0,
  visited = new Set()
) {
  if (!recipe || !Array.isArray(recipe.subrecipes) || recipe.subrecipes.length === 0) {
    return [];
  }
  const nextVisited = new Set(visited);
  if (recipe.id) nextVisited.add(recipe.id);

  const byId = new Map(allRecipes.map((r) => [r.id, r]));
  const result = [];

  for (const sr of recipe.subrecipes) {
    if (!sr.recipe_id || nextVisited.has(sr.recipe_id)) continue;
    const child = byId.get(sr.recipe_id);
    const scaledLinkAmount =
      sr.amount !== null && sr.amount !== undefined
        ? Number(sr.amount) * scaleFactor
        : null;

    if (!child) {
      result.push({
        id: sr.recipe_id,
        title: sr.name || sr.recipe_id,
        category: "Sub-receta",
        requestedAmount: scaledLinkAmount,
        requestedUnit: sr.unit || "",
        notes: sr.notes || "",
        scaleFactor,
        timings: { prep_minutes: 0, cook_minutes: 0, rest_minutes: 0 },
        temperatures: [],
        ingredients: [],
        steps: [],
      });
      continue;
    }

    const childScale = computeSubrecipeChildScale(child, sr.amount, scaleFactor);
    const baseWeight = getBaseWeightTotal(child);
    result.push({
      id: child.id,
      title: child.title || sr.name || sr.recipe_id,
      category: child.category || "Fondo / Base",
      requestedAmount: scaledLinkAmount,
      requestedUnit: sr.unit || child.yield_unit || "",
      notes: sr.notes || "",
      scaleFactor: childScale,
      timings: child.timings || { prep_minutes: 0, cook_minutes: 0, rest_minutes: 0 },
      temperatures: child.temperatures || [],
      ingredients: (child.ingredients || []).map((ing) => ({
        ...ing,
        scaledAmount:
          ing.amount !== null && ing.amount !== undefined
            ? formatNumber(ing.amount * childScale)
            : "",
        bakersPct:
          baseWeight > 0 && ing.amount ? ((ing.amount / baseWeight) * 100).toFixed(1) : null,
      })),
      steps: child.steps || [],
    });

    const nested = explodeSubrecipesTree(child, allRecipes, childScale, nextVisited);
    result.push(...nested);
  }

  return result;
}

export function collectThermalCCPs(recipe, explodedSubrecipes = []) {
  const entries = [];
  const seen = new Set();

  const pushEntry = (source, stage, tempC, notes, kind) => {
    const key = `${source}|${stage}|${tempC ?? ""}|${notes}`;
    if (seen.has(key)) return;
    seen.add(key);
    entries.push({ source, stage, tempC, notes, kind });
  };

  const inspectRecipe = (rec, sourceLabel) => {
    for (const tp of rec.temperatures || []) {
      pushEntry(sourceLabel, tp.stage, tp.temp_c, tp.notes || "", "temp");
    }
    for (let idx = 0; idx < (rec.steps || []).length; idx++) {
      const step = rec.steps[idx];
      const hasTemp =
        step.temp_c !== null && step.temp_c !== undefined && step.temp_c !== "";
      const hasPcc = Boolean(step.critical_point && step.critical_point.trim());
      if (hasTemp || hasPcc) {
        pushEntry(
          sourceLabel,
          step.title || `Paso ${step.order || idx + 1}`,
          hasTemp ? step.temp_c : null,
          step.critical_point || "",
          hasPcc ? "pcc" : "temp"
        );
      }
    }
  };

  if (recipe) {
    inspectRecipe(recipe, recipe.title || "Principal");
  }
  for (const sub of explodedSubrecipes) {
    inspectRecipe(sub, `Base · ${sub.title}`);
  }
  return entries;
}

export function buildRecipeReverseTimeline(recipe, explodedSubrecipes = []) {
  const steps = [];
  const prep = Number(recipe?.timings?.prep_minutes || 0);
  const cook = Number(recipe?.timings?.cook_minutes || 0);
  const rest = Number(recipe?.timings?.rest_minutes || 0);

  for (const sub of explodedSubrecipes) {
    const sPrep = Number(sub.timings?.prep_minutes || 0);
    const sCook = Number(sub.timings?.cook_minutes || 0);
    const sRest = Number(sub.timings?.rest_minutes || 0);
    const subOffset = Math.max(30, prep + cook + rest + sPrep + sCook + sRest);
    steps.push({
      offsetMinutes: subOffset,
      kind: "subrecipe",
      title: `Elaboración base: ${sub.title}`,
      detail: `${formatDuration(sPrep + sCook)} activo` + (sRest > 0 ? ` + ${formatDuration(sRest)} reposo` : ""),
    });
  }

  if (rest > 0) {
    steps.push({
      offsetMinutes: rest + cook + prep,
      kind: "rest",
      title: "Reposo / fermentación / marinado",
      detail: recipe.timings?.rest_notes || formatDuration(rest),
    });
  }
  if (prep > 0) {
    steps.push({
      offsetMinutes: prep + cook,
      kind: "prep",
      title: "Mise en place y pesaje",
      detail: `Preparación previa (${formatDuration(prep)})`,
    });
  }
  if (cook > 0) {
    steps.push({
      offsetMinutes: cook,
      kind: "cook",
      title: "Cocción activa al pase",
      detail: `Cocción (${formatDuration(cook)})`,
    });
  }
  steps.push({
    offsetMinutes: 0,
    kind: "service",
    title: "Emplatado y pase final",
    detail: recipe?.plating_notes ? recipe.plating_notes.slice(0, 120) : "Servicio en mesa",
  });

  steps.sort((a, b) => b.offsetMinutes - a.offsetMinutes);
  return steps;
}

export function buildPrintableRecipeModel(
  recipe,
  { allRecipes = [], scaleFactor = 1.0, scalingMode = null } = {}
) {
  const effectiveMode = scalingMode || recipe.scaling_mode || "servings";
  const baseWeight100 = getBaseWeightTotal(recipe);
  const scaledServings = Math.round((recipe.servings || 1) * scaleFactor * 100) / 100;
  const scaledBaseWeight = Math.round(baseWeight100 * scaleFactor * 10) / 10;

  const explodedSubrecipes = explodeSubrecipesTree(recipe, allRecipes, scaleFactor);
  const thermalCCPs = collectThermalCCPs(recipe, explodedSubrecipes);
  const reverseTimeline = buildRecipeReverseTimeline(recipe, explodedSubrecipes);

  const scaledIngredients = (recipe.ingredients || []).map((ing) => ({
    ...ing,
    scaledAmount:
      ing.amount !== null && ing.amount !== undefined
        ? formatNumber(ing.amount * scaleFactor)
        : "",
    bakersPct:
      baseWeight100 > 0 && ing.amount
        ? ((ing.amount / baseWeight100) * 100).toFixed(1)
        : null,
  }));

  const mandatoryUtensils = (recipe.utensils || []).filter((u) => u.mandatory);

  return {
    effectiveMode,
    scaleFactor,
    scaledServings,
    scaledBaseWeight,
    baseWeight100,
    explodedSubrecipes,
    thermalCCPs,
    reverseTimeline,
    scaledIngredients,
    mandatoryUtensils,
  };
}

function renderChecklistItemsHtml(items, showBakersPct) {
  return `
    <ul class="print-checklist">
      ${items
        .map(
          (ing) => `
        <li class="print-check-row">
          <span class="print-checkbox" aria-hidden="true"></span>
          <span class="print-check-name">
            <strong>${escapeHtml(ing.name)}</strong>
            ${ing.notes ? `<span class="print-check-note"> — ${escapeHtml(ing.notes)}</span>` : ""}
          </span>
          <span class="print-check-qty font-mono">
            ${escapeHtml(ing.scaledAmount)} ${escapeHtml(ing.unit || "")}
            ${showBakersPct && ing.bakersPct !== null ? `<span class="print-pct">(${ing.bakersPct}%)</span>` : ""}
          </span>
        </li>
      `
        )
        .join("")}
    </ul>
  `;
}

export function renderPrintableRecipeSheetHtml(
  recipe,
  { allRecipes = [], scaleFactor = 1.0, scalingMode = null, wineSuggestion = null } = {}
) {
  const model = buildPrintableRecipeModel(recipe, {
    allRecipes,
    scaleFactor,
    scalingMode,
  });
  const showPct = model.effectiveMode === "bakers_pct";
  const scaleBadge = showPct
    ? `% Panadero · Base ${model.scaledBaseWeight} g (${(model.scaleFactor * 100).toFixed(0)}%)`
    : `${model.scaledServings} ${escapeHtml(recipe.yield_unit || "raciones")} (${formatNumber(model.scaleFactor)}x)`;

  const activeMin =
    (recipe.timings?.prep_minutes || 0) + (recipe.timings?.cook_minutes || 0);
  const totalMin = activeMin + (recipe.timings?.rest_minutes || 0);

  const groupedIngredients = {};
  for (const ing of model.scaledIngredients) {
    const grp = ing.group || "Principal";
    if (!groupedIngredients[grp]) groupedIngredients[grp] = [];
    groupedIngredients[grp].push(ing);
  }

  const ccpHtml =
    model.thermalCCPs.length > 0
      ? `
    <section class="print-ccp-box print-block">
      <h2 class="print-section-title print-ccp-title">Puntos Críticos de Control Térmico (CCP)</h2>
      <div class="print-ccp-grid">
        ${model.thermalCCPs
          .map(
            (ccp) => `
          <div class="print-ccp-item">
            <div class="print-ccp-head">
              <strong>${escapeHtml(ccp.stage)}</strong>
              ${ccp.tempC !== null && ccp.tempC !== undefined ? `<span class="print-temp-pill font-mono">${ccp.tempC} °C</span>` : ""}
            </div>
            <div class="print-ccp-meta">${escapeHtml(ccp.source)}${ccp.notes ? ` · ${escapeHtml(ccp.notes)}` : ""}</div>
          </div>
        `
          )
          .join("")}
      </div>
    </section>
  `
      : "";

  const subrecipesHtml =
    model.explodedSubrecipes.length > 0
      ? `
    <section class="print-block">
      <h2 class="print-section-title">Sub-recetas Explotadas (${model.explodedSubrecipes.length})</h2>
      <div class="print-subrecipes-grid">
        ${model.explodedSubrecipes
          .map(
            (sub) => `
          <div class="print-subrecipe-card print-block">
            <div class="print-subrecipe-head">
              <strong>${escapeHtml(sub.title)}</strong>
              <span class="font-mono">${sub.requestedAmount !== null ? formatNumber(sub.requestedAmount) : ""} ${escapeHtml(sub.requestedUnit)} (${formatNumber(sub.scaleFactor)}x)</span>
            </div>
            ${sub.notes ? `<div class="print-check-note" style="margin-bottom:4px;">${escapeHtml(sub.notes)}</div>` : ""}
            ${sub.ingredients.length > 0 ? renderChecklistItemsHtml(sub.ingredients, false) : ""}
          </div>
        `
          )
          .join("")}
      </div>
    </section>
  `
      : "";

  const timelineHtml = `
    <section class="print-block print-timeline-box">
      <h2 class="print-section-title">Cronograma Inverso de Servicio</h2>
      <div class="print-timeline-list">
        ${model.reverseTimeline
          .map(
            (step) => `
          <div class="print-timeline-row">
            <span class="print-timeline-offset font-mono">T-${step.offsetMinutes}m</span>
            <div>
              <strong>${escapeHtml(step.title)}</strong>
              <span class="print-check-note"> — ${escapeHtml(step.detail)}</span>
            </div>
          </div>
        `
          )
          .join("")}
      </div>
    </section>
  `;

  const wineLine = wineSuggestion?.recommended_wine
    ? `<div class="print-wine-line"><strong>Maridaje Vinum Pulse:</strong> ${escapeHtml(wineSuggestion.recommended_wine.name)} (${escapeHtml(String(wineSuggestion.recommended_wine.vintage))}) · ${formatNumber(wineSuggestion.recommended_wine.serving_temp_c)} °C · Copa ${escapeHtml(wineSuggestion.recommended_wine.glass_type)}</div>`
    : "";
  const allergens = getRecipeAllergens(recipe, allRecipes);
  const allergensLine = `<div class="print-allergen-line font-mono"><strong>Alérgenos EU-14:</strong> ${
    allergens.length > 0
      ? escapeHtml(allergens.map((a) => `${a.short_code} (${a.label})`).join(" · "))
      : "Sin alérgenos EU-14 declarados"
  }</div>`;

  return `
    <section class="a4-print-sheet print-only-recipe" aria-label="Ficha técnica imprimible A4">
      <header class="print-header">
        <div class="print-kicker-row">
          <span class="font-mono">ATELIER CULINARIO · FICHA TÉCNICA A4</span>
          <span class="font-mono">${escapeHtml(recipe.is_subrecipe ? "ELABORACIÓN BASE" : recipe.category)} · ESCALA ${scaleBadge}</span>
        </div>
        <h1 class="print-title">${escapeHtml(recipe.title)}</h1>
        ${recipe.subtitle ? `<p class="print-subtitle">${escapeHtml(recipe.subtitle)}</p>` : ""}
        <div class="print-telemetry-bar font-mono">
          <span>Mise en place: ${formatDuration(recipe.timings?.prep_minutes || 0)}</span>
          <span>Cocción: ${formatDuration(recipe.timings?.cook_minutes || 0)}</span>
          <span>Reposo: ${formatDuration(recipe.timings?.rest_minutes || 0)}</span>
          <span>Total: ${formatDuration(totalMin)}</span>
          <span>Dif: ${recipe.difficulty}/5</span>
        </div>
        ${wineLine}
        ${allergensLine}
      </header>

      ${ccpHtml}

      <div class="print-columns">
        <div class="print-col-left">
          <section class="print-block">
            <h2 class="print-section-title">Checklist Mise en Place & Escandallo</h2>
            ${Object.entries(groupedIngredients)
              .map(
                ([grp, items]) => `
              <div class="print-checklist-group print-block">
                ${Object.keys(groupedIngredients).length > 1 || grp !== "Principal" ? `<h3 class="print-group-title">${escapeHtml(grp)}</h3>` : ""}
                ${renderChecklistItemsHtml(items, showPct)}
              </div>
            `
              )
              .join("")}
          </section>

          ${
            model.mandatoryUtensils.length > 0
              ? `
            <section class="print-block">
              <h2 class="print-section-title">Equipo Obligatorio</h2>
              <ul class="print-checklist">
                ${model.mandatoryUtensils
                  .map(
                    (u) => `
                  <li class="print-check-row">
                    <span class="print-checkbox" aria-hidden="true"></span>
                    <span class="print-check-name">${escapeHtml(u.name)}</span>
                  </li>
                `
                  )
                  .join("")}
              </ul>
            </section>
          `
              : ""
          }
        </div>

        <div class="print-col-right">
          <section>
            <h2 class="print-section-title">Procedimiento</h2>
            <div class="print-steps-list">
              ${(recipe.steps || [])
                .map(
                  (step, idx) => `
                <div class="print-step-card print-block">
                  <div class="print-step-head">
                    <span class="print-step-num font-mono">${step.order || idx + 1}</span>
                    <strong>${escapeHtml(step.title || `Paso ${idx + 1}`)}</strong>
                    <span class="print-step-badges font-mono">
                      ${step.temp_c !== null && step.temp_c !== undefined && step.temp_c !== "" ? `${step.temp_c} °C` : ""}
                      ${step.duration_minutes ? ` · ${step.duration_minutes} min` : ""}
                    </span>
                  </div>
                  <p class="print-step-body">${escapeHtml(step.instruction)}</p>
                  ${step.critical_point ? `<div class="print-step-pcc"><strong>PCC:</strong> ${escapeHtml(step.critical_point)}</div>` : ""}
                </div>
              `
                )
                .join("")}
            </div>
          </section>
        </div>
      </div>

      ${subrecipesHtml}
      ${timelineHtml}

      ${
        recipe.plating_notes || recipe.chef_notes
          ? `
        <section class="print-notes-row print-block">
          ${recipe.plating_notes ? `<div><h2 class="print-section-title">Emplatado y Pase</h2><p class="print-step-body">${escapeHtml(recipe.plating_notes)}</p></div>` : ""}
          ${recipe.chef_notes ? `<div><h2 class="print-section-title">Notas Técnicas</h2><p class="print-step-body">${escapeHtml(recipe.chef_notes)}</p></div>` : ""}
        </section>
      `
          : ""
      }
    </section>
  `;
}

export function renderPrintableMenuCardHtml(plan, allRecipes = []) {
  if (!plan || !Array.isArray(plan.courses)) return "";
  const byId = new Map(allRecipes.map((r) => [r.id, r]));
  const ccpEntries = [];
  for (const course of plan.courses) {
    const rec = byId.get(course.recipe_slug);
    if (!rec) continue;
    const exploded = explodeSubrecipesTree(rec, allRecipes, 1.0);
    ccpEntries.push(...collectThermalCCPs(rec, exploded));
  }

  const menuAllergens =
    Array.isArray(plan.allergens) && plan.allergens.length > 0
      ? plan.allergens
      : aggregateMenuAllergens(plan.courses, allRecipes);
  const menuAllergensLine = `<div class="print-allergen-line font-mono"><strong>Alérgenos EU-14 Menú:</strong> ${
    menuAllergens.length > 0
      ? escapeHtml(menuAllergens.map((a) => `${a.short_code} (${a.label})`).join(" · "))
      : "Sin alérgenos EU-14 declarados"
  }</div>`;

  return `
    <section class="a4-print-sheet print-only-menu" aria-label="Tarjeta de servicio Mise en Place A4">
      <header class="print-header">
        <div class="print-kicker-row">
          <span class="font-mono">ATELIER CULINARIO · TARJETA DE SERVICIO MISE EN PLACE</span>
          <span class="font-mono">PASE ${escapeHtml(plan.service_time)} · ${formatNumber(plan.guest_count)} COMENSALES</span>
        </div>
        <h1 class="print-title">Orden de Servicio & Mise en Place Multi-Plato</h1>
        <div class="print-telemetry-bar font-mono">
          <span>Pases: ${plan.courses.length}</span>
          <span>Ingredientes consolidados: ${(plan.shopping_list || []).length}</span>
          <span>Hitos cronograma: ${(plan.timeline || []).length}</span>
          ${plan.cost_per_guest_eur !== null ? `<span>Coste / com.: ${formatNumber(plan.cost_per_guest_eur)} €</span>` : ""}
        </div>
        ${menuAllergensLine}
      </header>

      <section class="print-block">
        <h2 class="print-section-title">Secuencia de Pases y Maridaje</h2>
        <div class="print-courses-list">
          ${plan.courses
            .map(
              (c) => `
            <div class="print-course-row print-block">
              <div>
                <strong>P${c.course_number}. ${escapeHtml(c.recipe_title)}</strong>
                <span class="print-check-note"> (${escapeHtml(c.category)} · ${formatNumber(c.servings)} com.)</span>
                ${c.subrecipes_used && c.subrecipes_used.length > 0 ? `<div class="print-check-note">Sub-recetas: ${escapeHtml(c.subrecipes_used.join(", "))}</div>` : ""}
              </div>
              <div class="font-mono" style="font-size:10.5px;text-align:right;">
                ${c.wine ? `${escapeHtml(c.wine.name)} · ${formatNumber(c.wine.serving_temp_c)} °C${c.wine.decant_minutes > 0 ? ` · Decantar ${c.wine.decant_minutes}m` : ""}` : "Sin vino"}
              </div>
            </div>
          `
            )
            .join("")}
        </div>
      </section>

      ${
        ccpEntries.length > 0
          ? `
        <section class="print-ccp-box print-block">
          <h2 class="print-section-title print-ccp-title">Puntos Críticos Térmicos del Menú</h2>
          <div class="print-ccp-grid">
            ${ccpEntries
              .map(
                (ccp) => `
              <div class="print-ccp-item">
                <div class="print-ccp-head">
                  <strong>${escapeHtml(ccp.stage)}</strong>
                  ${ccp.tempC !== null && ccp.tempC !== undefined ? `<span class="print-temp-pill font-mono">${ccp.tempC} °C</span>` : ""}
                </div>
                <div class="print-ccp-meta">${escapeHtml(ccp.source)}${ccp.notes ? ` · ${escapeHtml(ccp.notes)}` : ""}</div>
              </div>
            `
              )
              .join("")}
          </div>
        </section>
      `
          : ""
      }

      <div class="print-columns">
        <section class="print-block">
          <h2 class="print-section-title">Checklist Mise en Place Consolidada (${(plan.shopping_list || []).length})</h2>
          <ul class="print-checklist">
            ${(plan.shopping_list || [])
              .map(
                (item) => `
              <li class="print-check-row">
                <span class="print-checkbox" aria-hidden="true"></span>
                <span class="print-check-name">
                  <strong>${escapeHtml(item.name)}</strong>
                  <span class="print-check-note"> (${escapeHtml((item.sources || []).join(", "))})</span>
                </span>
                <span class="print-check-qty font-mono">${item.total_amount !== null ? formatNumber(item.total_amount) : ""} ${escapeHtml(item.unit)}</span>
              </li>
            `
              )
              .join("")}
          </ul>
        </section>

        <section class="print-block">
          <h2 class="print-section-title">Cuenta Atrás al Pase (${escapeHtml(plan.service_time)})</h2>
          <div class="print-timeline-list">
            ${(plan.timeline || [])
              .map(
                (step) => `
              <div class="print-timeline-row">
                <span class="print-timeline-offset font-mono">${escapeHtml(step.clock_time)} · T-${step.offset_minutes}m</span>
                <div>
                  <strong>${escapeHtml(step.title)}</strong>
                  <span class="print-check-note"> — ${escapeHtml(step.detail)}</span>
                </div>
              </div>
            `
              )
              .join("")}
          </div>
        </section>
      </div>
    </section>
  `;
}
