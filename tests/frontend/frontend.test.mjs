import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  buildRecipeQueryParams,
  checkRecipeEquipmentStatus,
  computeRecipeCostMetrics,
  computeScaleFactorFromBaseWeight,
  computeScaleFactorFromServings,
  escapeHtml,
  extractSlugFromPath,
  extractTopPantryTerms,
  filterAndSortRecipes,
  formatDuration,
  formatNumber,
  getBaseWeightTotal,
  matchIngredientsForStep,
  sortCategoriesCanonical,
} from "../../app/static/js/state.js";
import { createTimerEntry, tickTimers } from "../../app/static/js/timers.js";
import { renderRecipeListRowHtml } from "../../app/static/js/recipe-list.js";
import {
  buildPrintableRecipeModel,
  buildRecipeReverseTimeline,
  collectThermalCCPs,
  explodeSubrecipesTree,
  renderPrintableMenuCardHtml,
  renderPrintableRecipeSheetHtml,
} from "../../app/static/js/print-sheet.js";
import * as viewsBarrel from "../../app/static/js/views.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STATIC_DIR = path.resolve(__dirname, "../../app/static");

test("extractSlugFromPath decodes /recipes/{slug} deep links", () => {
  assert.equal(extractSlugFromPath("/recipes/arroz-meloso-pato"), "arroz-meloso-pato");
  assert.equal(extractSlugFromPath("/recipes/pan%20masa%20madre"), "pan masa madre");
  assert.equal(extractSlugFromPath("/"), null);
  assert.equal(extractSlugFromPath("/api/recipes"), null);
});

test("scaling helpers compute accurate factors and reject invalid values", () => {
  assert.equal(computeScaleFactorFromServings("8", 4), 2);
  assert.equal(computeScaleFactorFromServings("0", 4), null);
  assert.equal(computeScaleFactorFromServings("-2", 4), null);

  assert.equal(computeScaleFactorFromBaseWeight("1500", 1000), 1.5);
  assert.equal(computeScaleFactorFromBaseWeight("", 1000), null);

  assert.equal(
    getBaseWeightTotal({
      ingredients: [
        { name: "Harina fuerza", amount: 500, is_base_weight: true },
        { name: "Harina centeno", amount: 100, is_base_weight: true },
        { name: "Agua", amount: 420, is_base_weight: false },
      ],
    }),
    600
  );
  assert.equal(getBaseWeightTotal({ ingredients: [] }), 1000);
});

test("formatting and XSS escaping utilities handle edge cases safely", () => {
  assert.equal(formatDuration(0), "0 min");
  assert.equal(formatDuration(45), "45 min");
  assert.equal(formatDuration(60), "1h");
  assert.equal(formatDuration(95), "1h 35m");

  assert.equal(formatNumber(2.3456), "2.35");
  assert.equal(formatNumber(null), "");
  assert.equal(escapeHtml(`<script>alert("x'y")</script>`), "&lt;script&gt;alert(&quot;x&#039;y&quot;)&lt;/script&gt;");
});

test("canonical category sorting respects Vinum Pulse culinary section order", () => {
  const sorted = sortCategoriesCanonical(["Postres y Dulces", "Zeta Custom", "Entrantes y Cuchara", "Arroces"]);
  assert.deepEqual(sorted, ["Entrantes y Cuchara", "Arroces", "Postres y Dulces", "Zeta Custom"]);
});

test("filterAndSortRecipes filters by equipment, ingredients, and sorts properly", () => {
  const utensils = [
    { id: "roner", name: "Roner", owned: false },
    { id: "cazo", name: "Cazo", owned: true },
  ];
  const recipes = [
    {
      id: "carrillera",
      title: "Carrillera al vino tinto",
      subtitle: "Cocción lenta",
      category: "Carnes y Caza",
      is_subrecipe: false,
      difficulty: 4,
      rating: 4.9,
      updated_at: "2026-11-18T10:00:00Z",
      timings: { prep_minutes: 20, cook_minutes: 120, rest_minutes: 0 },
      techniques: ["Sous-vide"],
      tags: ["vino tinto"],
      ingredients: [{ name: "Carrillera ibérica", notes: "" }],
      utensils: [{ utensil_id: "roner", name: "Roner", mandatory: true }],
    },
    {
      id: "fondo-oscuro",
      title: "Fondo Oscuro",
      subtitle: "Base técnica",
      category: "Fondo / Base",
      is_subrecipe: true,
      difficulty: 2,
      rating: 4.5,
      updated_at: "2026-11-19T10:00:00Z",
      timings: { prep_minutes: 15, cook_minutes: 180, rest_minutes: 0 },
      techniques: ["Reducción"],
      tags: ["base"],
      ingredients: [{ name: "Huesos de ternera", notes: "" }],
      utensils: [{ utensil_id: "cazo", name: "Cazo", mandatory: true }],
    },
  ];

  assert.equal(checkRecipeEquipmentStatus(recipes[0], utensils).canCookMandatory, false);
  assert.equal(checkRecipeEquipmentStatus(recipes[1], utensils).canCookMandatory, true);

  const cookable = filterAndSortRecipes(recipes, { cookableToday: true }, utensils);
  assert.deepEqual(cookable.map((r) => r.id), ["fondo-oscuro"]);

  const byTitle = filterAndSortRecipes(recipes, { sortBy: "title_asc" }, utensils);
  assert.deepEqual(byTitle.map((r) => r.id), ["carrillera", "fondo-oscuro"]);

  const excluded = filterAndSortRecipes(recipes, { ingExclude: "ternera" }, utensils);
  assert.deepEqual(excluded.map((r) => r.id), ["carrillera"]);

  const qs = buildRecipeQueryParams({
    q: "carrillera -marisco",
    cookableToday: true,
    ingInclude: "boletus",
    ingExclude: "lactosa",
    category: "Carnes y Caza",
    subType: "main",
    utensilId: "roner",
    technique: "Sous-vide",
    sortBy: "relevance",
  });
  assert.equal(qs.get("q"), "carrillera -marisco");
  assert.equal(qs.get("cookable"), "true");
  assert.equal(qs.get("ing_include"), "boletus");
  assert.equal(qs.get("ing_exclude"), "lactosa");
  assert.equal(qs.get("category"), "Carnes y Caza");
  assert.equal(qs.get("is_subrecipe"), "false");
  assert.equal(qs.get("utensil_id"), "roner");
  assert.equal(qs.get("technique"), "Sous-vide");
  assert.equal(qs.get("sort_by"), "relevance");
});

test("timers tick down deterministically and signal completion", () => {
  const t1 = createTimerEntry("Reducción", 0.05); // 3 seconds
  assert.equal(t1.remainingSeconds, 3);
  assert.equal(tickTimers([t1]), false);
  assert.equal(tickTimers([t1]), false);
  assert.equal(tickTimers([t1]), true);
  assert.equal(t1.remainingSeconds, 0);

  const paused = createTimerEntry("Reposo", 1);
  paused.paused = true;
  assert.equal(tickTimers([paused]), false);
  assert.equal(paused.remainingSeconds, 60);
});

test("static HTML and ES modules contain zero inline event handler attributes", () => {
  const filesToScan = [
    path.join(STATIC_DIR, "index.html"),
    ...fs
      .readdirSync(path.join(STATIC_DIR, "js"))
      .filter((f) => f.endsWith(".js"))
      .map((f) => path.join(STATIC_DIR, "js", f)),
  ];

  const inlineHandlerRegex = /\bon(click|input|change|toggle|submit|keyup|keydown)\s*=/i;
  for (const filePath of filesToScan) {
    const content = fs.readFileSync(filePath, "utf8");
    assert.equal(
      inlineHandlerRegex.test(content),
      false,
      `Inline event handler found in ${path.basename(filePath)}`
    );
  }
  assert.equal(fs.existsSync(path.join(STATIC_DIR, "app.js")), false, "Legacy monolithic app.js should be removed");
});

test("kitchen step ingredient matcher, food costing, and pantry term extractor work accurately", () => {
  const recipe = {
    servings: 4,
    ingredients: [
      { name: "Carrillera de cerdo", amount: 800, unit: "g", unit_cost_eur: 14.0 },
      { name: "Vino tinto crianza", amount: 500, unit: "ml", unit_cost_eur: 8.0 },
      { name: "Mantequilla", amount: 50, unit: "g", unit_cost_eur: null },
    ],
    steps: [
      { order: 1, title: "Sellado", instruction: "Dorar la carrillera en cocotte." },
    ],
  };

  const stepMatch = matchIngredientsForStep(recipe.steps[0], recipe.ingredients, 1.5);
  assert.equal(stepMatch.isContextual, true);
  assert.equal(stepMatch.matched.length, 1);
  assert.equal(stepMatch.matched[0].name, "Carrillera de cerdo");
  assert.equal(stepMatch.matched[0].scaledAmount, "1200");

  const cost = computeRecipeCostMetrics(
    recipe,
    { recommended_wine: { price_eur: 24.0 } },
    1.0
  );
  // 0.8 * 14 + 0.5 * 8 = 11.2 + 4.0 = 15.2 EUR food; /4 = 3.8 EUR; wine /4 = 6.0 EUR -> 9.8 EUR
  assert.equal(cost.foodTotal, 15.2);
  assert.equal(cost.foodPerServing, 3.8);
  assert.equal(cost.winePerServing, 6);
  assert.equal(cost.totalPerGuest, 9.8);

  const terms = extractTopPantryTerms([
    { is_subrecipe: false, ingredients: [{ name: "Carrillera ibérica" }, { name: "Boletus edulis" }] },
    { is_subrecipe: false, ingredients: [{ name: "Carrillera de ternera" }] },
    { is_subrecipe: true, ingredients: [{ name: "Huesos" }] },
  ]);
  assert.equal(terms[0], "carrillera");
  assert.equal(terms.includes("huesos"), false);
});

test("split ES modules export expected domain functions and styles include A4 print media rules", () => {
  const expectedModules = [
    "filters.js",
    "recipe-list.js",
    "recipe-detail.js",
    "modals.js",
    "print-sheet.js",
    "planner.js",
    "views.js",
    "editor.js",
    "main.js",
  ];
  for (const modName of expectedModules) {
    assert.equal(
      fs.existsSync(path.join(STATIC_DIR, "js", modName)),
      true,
      `Missing expected module ${modName}`
    );
  }

  for (const fnName of [
    "applyFilters",
    "resetAllFilters",
    "renderRecipeList",
    "renderRecipeDetail",
    "renderPrintableRecipeSheetHtml",
    "openUtensilsModal",
    "openMarkdownModal",
  ]) {
    assert.equal(typeof viewsBarrel[fnName], "function", `Missing barrel export ${fnName}`);
  }

  const css = fs.readFileSync(path.join(STATIC_DIR, "styles.css"), "utf8");
  assert.match(css, /@media\s+print/);
  assert.match(css, /@page\s*\{/);
  assert.match(css, /break-inside:\s*avoid/);
  assert.match(css, /break-after:\s*avoid/);
  assert.match(css, /header\.atelier-header/);

  const rowHtml = renderRecipeListRowHtml(
    {
      id: "arroz-test",
      title: "Arroz <script>alert(1)</script>",
      subtitle: "Meloso",
      tested: true,
      is_subrecipe: false,
      scaling_mode: "bakers_pct",
      difficulty: 4,
      rating: 4.9,
      timings: { prep_minutes: 20, cook_minutes: 25 },
      utensils: [{ utensil_id: "roner", name: "Roner", mandatory: true }],
    },
    "arroz-test",
    [{ id: "roner", name: "Roner", owned: false }]
  );
  assert.equal(rowHtml.includes("<script>"), false);
  assert.ok(rowHtml.includes("✓ Probada"));
  assert.ok(rowHtml.includes("% Pan"));
  assert.ok(rowHtml.includes("Falta equipo"));
});

test("printable A4 kitchen sheet explodes sub-recipes, preserves scaling, highlights CCPs and timeline", () => {
  const subFondo = {
    id: "fondo-oscuro",
    title: "Fondo Oscuro",
    category: "Fondo / Base",
    is_subrecipe: true,
    servings: 1000,
    yield_unit: "ml",
    timings: { prep_minutes: 20, cook_minutes: 180, rest_minutes: 60 },
    temperatures: [{ stage: "Simmer fondo", temp_c: 92, notes: "Sin hervir" }],
    ingredients: [{ name: "Huesos de ternera", amount: 1000, unit: "g" }],
    steps: [{ order: 1, title: "Extracción", instruction: "Espumar.", critical_point: "No remover huesos." }],
  };
  const mainDish = {
    id: "arroz-carrillera",
    title: "Arroz de Carrillera",
    subtitle: "Con trompetas",
    category: "Arroces",
    difficulty: 4,
    servings: 4,
    yield_unit: "raciones",
    scaling_mode: "bakers_pct",
    timings: { prep_minutes: 30, cook_minutes: 20, rest_minutes: 5, rest_notes: "Reposo tapado" },
    temperatures: [{ stage: "Emulsión final", temp_c: 65, notes: "Fuera del fuego" }],
    utensils: [{ utensil_id: "cocotte", name: "Cocotte", mandatory: true }],
    subrecipes: [{ recipe_id: "fondo-oscuro", name: "Fondo Oscuro", amount: 500, unit: "ml", notes: "Base" }],
    ingredients: [
      { name: "Arroz Albufera", amount: 320, unit: "g", is_base_weight: true },
      { name: "Sal", amount: 8, unit: "g", is_base_weight: false },
    ],
    steps: [
      { order: 1, title: "Nacrado", instruction: "Nacarar grano.", temp_c: 140, duration_minutes: 2, critical_point: "No quemar ajo." },
    ],
    plating_notes: "Servir en plato hondo caliente.",
    chef_notes: "Usar caldo hirviendo.",
  };

  // Cycle protection: subFondo pointing back to mainDish must terminate cleanly
  const cyclicSub = { ...subFondo, subrecipes: [{ recipe_id: "arroz-carrillera", name: "Ciclo", amount: 10, unit: "g" }] };
  const exploded = explodeSubrecipesTree(mainDish, [mainDish, cyclicSub], 2.0);
  assert.equal(exploded.length, 1);
  assert.equal(exploded[0].id, "fondo-oscuro");
  assert.equal(exploded[0].requestedAmount, 1000);
  // childScale = (500 * 2.0) / 1000 = 1.0 -> 1000g huesos
  assert.equal(exploded[0].ingredients[0].scaledAmount, "1000");

  const ccps = collectThermalCCPs(mainDish, exploded);
  assert.ok(ccps.some((c) => c.stage === "Emulsión final" && c.tempC === 65));
  assert.ok(ccps.some((c) => c.stage === "Nacrado" && c.notes === "No quemar ajo."));
  assert.ok(ccps.some((c) => c.stage === "Simmer fondo" && c.tempC === 92));

  const timeline = buildRecipeReverseTimeline(mainDish, exploded);
  assert.equal(timeline[timeline.length - 1].offsetMinutes, 0);
  assert.ok(timeline[0].offsetMinutes > timeline[timeline.length - 1].offsetMinutes);

  const model = buildPrintableRecipeModel(mainDish, {
    allRecipes: [mainDish, subFondo],
    scaleFactor: 2.0,
    scalingMode: "bakers_pct",
  });
  assert.equal(model.scaledServings, 8);
  assert.equal(model.scaledBaseWeight, 640);
  assert.equal(model.scaledIngredients[0].scaledAmount, "640");
  assert.equal(model.scaledIngredients[0].bakersPct, "100.0");

  const html = renderPrintableRecipeSheetHtml(mainDish, {
    allRecipes: [mainDish, subFondo],
    scaleFactor: 2.0,
    scalingMode: "bakers_pct",
    wineSuggestion: { recommended_wine: { name: "Ribera Crianza", vintage: 2021, serving_temp_c: 16, glass_type: "Burdeos" } },
  });
  assert.ok(html.includes("print-only-recipe"));
  assert.ok(html.includes("Puntos Críticos de Control Térmico (CCP)"));
  assert.ok(html.includes("Sub-recetas Explotadas (1)"));
  assert.ok(html.includes("Cronograma Inverso de Servicio"));
  assert.ok(html.includes("Ribera Crianza"));

  const menuHtml = renderPrintableMenuCardHtml(
    {
      service_time: "21:30",
      guest_count: 6,
      cost_per_guest_eur: 14.5,
      courses: [
        {
          course_number: 1,
          recipe_slug: "arroz-carrillera",
          recipe_title: "Arroz de Carrillera",
          category: "Arroces",
          servings: 6,
          subrecipes_used: ["Fondo Oscuro"],
          wine: { name: "Ribera Crianza", serving_temp_c: 16, decant_minutes: 20 },
        },
      ],
      shopping_list: [{ name: "Arroz Albufera", total_amount: 480, unit: "g", sources: ["Arroz de Carrillera"] }],
      timeline: [{ clock_time: "21:10", offset_minutes: 20, title: "Decantar Ribera Crianza", detail: "16 °C" }],
    },
    [mainDish, subFondo]
  );
  assert.ok(menuHtml.includes("print-only-menu"));
  assert.ok(menuHtml.includes("PASE 21:30"));
  assert.ok(menuHtml.includes("Arroz Albufera"));
  assert.ok(menuHtml.includes("Puntos Críticos Térmicos del Menú"));
});
