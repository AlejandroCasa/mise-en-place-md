import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  buildFefoSuggestionMap,
  buildRecipeQueryParams,
  checkRecipeEquipmentStatus,
  computeRecipeCostMetrics,
  computeScaleFactorFromBaseWeight,
  computeScaleFactorFromServings,
  escapeHtml,
  extractSlugFromPath,
  extractTopPantryTerms,
  filterAndSortRecipes,
  formatAIQuotaSummary,
  formatCookResultSummary,
  formatDuration,
  formatLarderFefoStatus,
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

test("split ES modules export expected domain functions and styles include A4 print media rules", async () => {
  const expectedModules = [
    "allergens.js",
    "shopping.js",
    "filters.js",
    "importer.js",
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

  const apiMod = await import("../../app/static/js/api.js");
  const modalsMod = await import("../../app/static/js/modals.js");
  assert.equal(typeof apiMod.fetchRecipeJsonLd, "function");
  assert.equal(typeof modalsMod.downloadRecipeJsonLd, "function");
  const detailSrc = fs.readFileSync(path.join(STATIC_DIR, "js", "recipe-detail.js"), "utf8");
  assert.ok(detailSrc.includes('data-action="export-jsonld"'));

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

test("EU-14 allergen inference, overrides, DAG aggregation, and substitution rendering work in JS", async () => {
  const allergensMod = await import("../../app/static/js/allergens.js");
  assert.equal(allergensMod.EU_14_ALLERGENS.length, 14);

  const subRecipe = {
    id: "fumet-test",
    title: "Fumet de Rape",
    ingredients: [
      { name: "Espinas de rape", amount: 500, unit: "g" },
      { name: "Mantequilla", amount: 30, unit: "g" },
    ],
    subrecipes: [],
  };
  const mainRecipe = {
    id: "arroz-test",
    title: "Arroz Marinero",
    ingredients: [
      { name: "Arroz bomba", amount: 300, unit: "g" },
      { name: "Gamba roja", amount: 8, unit: "ud" },
      { name: "Nuez moscada", amount: 1, unit: "pizca" },
    ],
    subrecipes: [{ recipe_id: "fumet-test", name: "Fumet de Rape", amount: 800, unit: "ml" }],
    allergen_overrides: { include: ["celery"], exclude: ["milk"] },
  };

  const resolved = allergensMod.inferClientAllergensForRecipe(mainRecipe, [subRecipe, mainRecipe]);
  const codes = resolved.map((a) => a.code);
  assert.deepEqual(codes, ["crustaceans", "fish", "celery"]);
  assert.ok(!codes.includes("nuts"));
  assert.ok(!codes.includes("milk"));

  const badgesHtml = allergensMod.renderAllergenBadgesHtml(resolved, { compact: false });
  assert.ok(badgesHtml.includes("CRU · Crustáceos"));
  assert.ok(badgesHtml.includes("Base DAG: Fumet de Rape"));
  assert.ok(badgesHtml.includes("Override manual del chef"));

  const emptyBadges = allergensMod.renderAllergenBadgesHtml([], { showEmpty: true });
  assert.ok(emptyBadges.includes("Sin alérgenos EU-14"));

  const menuAllergens = allergensMod.aggregateMenuAllergens(
    [{ recipe_slug: "arroz-test", allergens: resolved }],
    [subRecipe, mainRecipe]
  );
  assert.equal(menuAllergens.length, 3);

  const subsHtml = allergensMod.renderSubstitutionGuideHtml([
    {
      ingredient_name: "Mantequilla",
      allergen_code: "milk",
      allergen_label: "Lácteos",
      substitute: "AOVE suave",
      ratio: "80% del peso",
      notes: "Emulsionar en frío",
      source_recipe: "Fumet de Rape",
    },
  ]);
  assert.ok(subsHtml.includes("Guía de Sustituciones Validadas (1)"));
  assert.ok(subsHtml.includes("AOVE suave"));

  const params = buildRecipeQueryParams({ excludeAllergen: "gluten", cookableToday: true });
  assert.equal(params.get("exclude_allergen"), "gluten");
  assert.equal(params.get("cookable"), "true");
});

test("shopping unit normalization, aisle grouping, localStorage pantry, and Markdown/WhatsApp exports work", async () => {
  const shoppingMod = await import("../../app/static/js/shopping.js");
  assert.deepEqual(shoppingMod.normalizeShoppingUnit(1.5, "kg"), { amount: 1.5, unit: "kg" });
  assert.deepEqual(shoppingMod.normalizeShoppingUnit(1500, "g"), { amount: 1.5, unit: "kg" });
  assert.deepEqual(shoppingMod.normalizeShoppingUnit(25, "cl"), { amount: 250, unit: "ml" });
  assert.deepEqual(shoppingMod.normalizeShoppingUnit(2500, "ml"), { amount: 2.5, unit: "l" });
  assert.equal(shoppingMod.classifyMarketAisle("Solomillo de ternera"), "Carnicería y Charcutería");
  assert.equal(shoppingMod.classifyMarketAisle("Ingrediente Raro"), "Otros");

  const items = [
    { name: "Arroz bomba", total_amount: 400, unit: "g" },
    { name: "Carrillera ibérica", total_amount: 1.2, unit: "kg", aisle: "Carnicería y Charcutería" },
  ];
  const groups = shoppingMod.groupShoppingListByAisle(items);
  assert.equal(groups[0].aisle, "Carnicería y Charcutería");
  assert.equal(groups[1].aisle, "Despensa, Especias y Secos");

  const storeMap = new Map();
  const mockStorage = {
    getItem: (k) => (storeMap.has(k) ? storeMap.get(k) : null),
    setItem: (k, v) => storeMap.set(k, v),
  };

  const riceKey = shoppingMod.makeShoppingItemKey(items[0]);
  let checked = shoppingMod.loadPantryCheckedSet(mockStorage);
  assert.equal(checked.size, 0);
  checked = shoppingMod.togglePantryCheckedKey(checked, riceKey, mockStorage);
  assert.ok(checked.has(riceKey));
  const reloaded = shoppingMod.loadPantryCheckedSet(mockStorage);
  assert.ok(reloaded.has(riceKey));

  const md = shoppingMod.formatShoppingListMarkdown(items, reloaded, {
    serviceTime: "21:30",
    guestCount: 4,
  });
  assert.ok(md.includes("## Lista de Compra · Atelier Culinario · Pase 21:30 · 4 com."));
  assert.ok(md.includes("- [x] **400 g** Arroz bomba"));
  assert.ok(md.includes("- [ ] **1.2 kg** Carrillera ibérica"));

  const wa = shoppingMod.formatShoppingListWhatsApp(items, reloaded, {
    serviceTime: "21:30",
    guestCount: 4,
  });
  assert.ok(wa.includes("*Carnicería y Charcutería*"));
  assert.ok(!wa.includes("Arroz bomba"));
  assert.ok(wa.includes("Omitidos 1 ingredientes ya disponibles en despensa"));
});

test("AI FinOps daily quota helper and editor indicator are XSS-safe and emoji-free", async () => {
  const apiMod = await import("../../app/static/js/api.js");
  const editorMod = await import("../../app/static/js/editor.js");
  assert.equal(typeof apiMod.fetchAIQuotaStatus, "function");
  assert.equal(typeof editorMod.renderAIQuotaIndicatorHtml, "function");

  const healthy = formatAIQuotaSummary({ used: 5, limit: 50, remaining: 45, configured: true });
  assert.equal(healthy.badgeText, "IA FinOps: 45/50 hoy");
  assert.equal(healthy.statusClass, "is-ok");
  assert.ok(healthy.tooltipText.includes("45/50 restantes hoy UTC"));

  const low = formatAIQuotaSummary({ used: 45, limit: 50, remaining: 5, configured: true });
  assert.equal(low.statusClass, "is-low");

  const exhausted = formatAIQuotaSummary({ used: 50, limit: 50, remaining: 0, configured: true });
  assert.equal(exhausted.statusClass, "is-exhausted");

  const unconfigured = formatAIQuotaSummary({ used: 0, limit: 50, remaining: 50, configured: false });
  assert.equal(unconfigured.statusClass, "is-unconfigured");
  assert.ok(unconfigured.badgeText.includes("sin clave"));

  const pillHtml = editorMod.renderAIQuotaIndicatorHtml({
    used: 2,
    limit: 20,
    remaining: 18,
    configured: true,
  });
  assert.ok(pillHtml.includes('id="editor-ai-quota-pill"'));
  assert.ok(pillHtml.includes("IA FinOps: 18/20 hoy"));
  assert.ok(!pillHtml.includes("<script>"));
  assert.equal(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(pillHtml), false);

  const editorSrc = fs.readFileSync(path.join(STATIC_DIR, "js", "editor.js"), "utf8");
  assert.ok(editorSrc.includes("refreshEditorAIQuota"));
  assert.ok(editorSrc.includes("renderAIQuotaIndicatorHtml"));
  assert.equal(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(editorSrc), false);
});

test("Larder-Ledger FEFO filter, badges, and cook-recipe UI helpers are XSS-safe and emoji-free", async () => {
  const apiMod = await import("../../app/static/js/api.js");
  const filtersMod = await import("../../app/static/js/filters.js");
  assert.equal(typeof apiMod.fetchLarderFefoSuggestions, "function");
  assert.equal(typeof apiMod.markRecipeCooked, "function");
  assert.equal(typeof filtersMod.renderPantryFefoControlHtml, "function");

  const fefoData = {
    larder_online: true,
    degraded: false,
    min_coverage_pct: 80,
    expiry_hours: 48,
    expiring_item_slugs: ["setas-shiitake", "<script>bad</script>"],
    suggestions: [
      {
        recipe_id: "arroz-setas",
        coverage_pct: 85.7,
        expiring_matched_count: 1,
        expiring_items_used: ["Setas Shiitake"],
        score: 100.7,
      },
    ],
  };

  const fefoMap = buildFefoSuggestionMap(fefoData);
  assert.equal(fefoMap.get("arroz-setas").coverage_pct, 85.7);

  assert.equal(formatLarderFefoStatus(null, { loading: true }).tone, "loading");
  assert.equal(formatLarderFefoStatus({ larder_online: false, degraded: true }).tone, "degraded");
  assert.equal(formatLarderFefoStatus({ larder_online: true, degraded: false, suggestions: [] }).tone, "empty");
  const onlineStatus = formatLarderFefoStatus(fefoData);
  assert.equal(onlineStatus.tone, "online");
  assert.ok(onlineStatus.text.includes("1 recetas >= 80% con lote <48h"));

  const fefoHtml = filtersMod.renderPantryFefoControlHtml({ active: true, fefoData });
  assert.ok(fefoHtml.includes('data-action="toggle-larder-fefo"'));
  assert.ok(fefoHtml.includes("Despensa FEFO (&lt;48h)"));
  assert.equal(fefoHtml.includes("<script>"), false);
  assert.equal(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(fefoHtml), false);

  const rowHtml = renderRecipeListRowHtml(
    {
      id: "arroz-setas",
      title: "Arroz de Setas",
      difficulty: 3,
      rating: 4.8,
      timings: { prep_minutes: 15, cook_minutes: 20 },
      utensils: [],
    },
    "arroz-setas",
    [],
    fefoMap.get("arroz-setas")
  );
  assert.ok(rowHtml.includes("FEFO 86%"));
  assert.ok(rowHtml.includes("&lt;48h: 1"));
  assert.equal(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(rowHtml), false);

  const okCook = formatCookResultSummary({
    event_id: "cook-abcdef123456789",
    replayed: false,
    deduct_larder: true,
    larder_online: true,
    deductions: [{ status: "consumed" }, { status: "replayed" }],
  });
  assert.equal(okCook.tone, "ok");
  assert.ok(okCook.message.includes("2 descontados"));

  const warnCook = formatCookResultSummary({
    event_id: "cook-abcdef123456789",
    replayed: true,
    deduct_larder: true,
    larder_online: true,
    deductions: [{ status: "skipped_insufficient_stock" }],
  });
  assert.equal(warnCook.tone, "warn");
  assert.ok(warnCook.message.includes("idempotente"));
  assert.ok(warnCook.message.includes("1 sin stock suficiente"));

  const offlineCook = formatCookResultSummary({
    event_id: "cook-offline001",
    deduct_larder: true,
    larder_online: false,
    deductions: [],
  });
  assert.equal(offlineCook.tone, "warn");
  assert.ok(offlineCook.message.includes("offline"));

  const noDeductCook = formatCookResultSummary({
    event_id: "cook-local001",
    deduct_larder: false,
    larder_online: false,
    deductions: [],
  });
  assert.equal(noDeductCook.tone, "ok");

  const detailSrc = fs.readFileSync(path.join(STATIC_DIR, "js", "recipe-detail.js"), "utf8");
  assert.ok(detailSrc.includes('data-action="cook-recipe"'));
  assert.ok(detailSrc.includes("Marcar Cocinada"));
});

test("unified recipe importer helpers, API exports, modal markup, XSS safety, and emoji-free constraints", async () => {
  const apiMod = await import("../../app/static/js/api.js");
  const importerMod = await import("../../app/static/js/importer.js");

  assert.equal(typeof apiMod.fetchImportTemplate, "function");
  assert.equal(typeof apiMod.importRecipes, "function");
  assert.equal(typeof importerMod.buildImportItemsPayload, "function");
  assert.equal(typeof importerMod.renderImportPreviewHtml, "function");
  assert.equal(typeof importerMod.getSingleValidImportedRecipe, "function");
  assert.equal(typeof viewsBarrel.buildImportItemsPayload, "function");
  assert.equal(typeof viewsBarrel.renderImportPreviewHtml, "function");

  assert.deepEqual(importerMod.buildImportItemsPayload("   ", [], "auto"), []);

  const rawPayload = importerMod.buildImportItemsPayload('{"title":"Arroz"}', [], "json");
  assert.deepEqual(rawPayload, [
    { content: '{"title":"Arroz"}', filename: "receta.json", format: "json" },
  ]);

  const queuePayload = importerMod.buildImportItemsPayload(
    "ignored raw text",
    [
      { filename: "a.md", content: "---\ntitle: A\n---" },
      { filename: "empty.md", content: "   " },
      { filename: "b.jsonld", content: '{"@type":"Recipe"}' },
    ],
    "auto"
  );
  assert.deepEqual(queuePayload, [
    { content: "---\ntitle: A\n---", filename: "a.md", format: "auto" },
    { content: '{"@type":"Recipe"}', filename: "b.jsonld", format: "auto" },
  ]);

  const previewResponse = {
    dry_run: true,
    on_conflict: "rename",
    total: 2,
    valid_count: 1,
    imported_count: 0,
    skipped_count: 0,
    error_count: 1,
    items: [
      {
        index: 0,
        filename: "merluza<script>alert(1)</script>.md",
        detected_format: "markdown",
        status: "valid",
        slug: "merluza-salsa-verde",
        resolved_slug: "merluza-salsa-verde-2",
        conflict: true,
        errors: [],
        warnings: [
          {
            field: "iterations[0].date",
            message: "Fecha normalizada <script>bad</script>",
            line: 12,
          },
        ],
        recipe: {
          title: "Merluza en Salsa Verde <script>xss</script>",
          category: "Pescados y Mariscos",
          servings: 4,
          yield_unit: "raciones",
          timings: { prep_minutes: 15, cook_minutes: 20, rest_minutes: 0 },
          ingredients: [{ name: "Merluza", amount: 800, unit: "g" }],
          steps: [{ order: 1, title: "Confitar", instruction: "Cocinar suave" }],
          allergens: [
            {
              code: "fish",
              label: "Pescado",
              short_code: "PES",
              source: "direct",
              ingredients: ["Merluza"],
              subrecipes: [],
            },
            {
              code: "molluscs",
              label: "Moluscos",
              short_code: "MOL",
              source: "direct",
              ingredients: ["Almejas"],
              subrecipes: [],
            },
          ],
        },
      },
      {
        index: 1,
        filename: "rota.yaml",
        detected_format: "yaml",
        status: "error",
        slug: "",
        resolved_slug: "",
        conflict: false,
        errors: [
          {
            field: "title",
            message: "Campo obligatorio <img src=x onerror=alert(1)>",
            line: 4,
          },
        ],
        warnings: [],
        recipe: null,
      },
    ],
  };

  assert.equal(
    importerMod.getSingleValidImportedRecipe(previewResponse)?.title,
    "Merluza en Salsa Verde <script>xss</script>"
  );

  const previewHtml = importerMod.renderImportPreviewHtml(previewResponse, {
    statusMessage: "Validación completa <script>bad</script>",
  });
  assert.ok(previewHtml.includes("Dry-Run (sin guardar)"));
  assert.ok(previewHtml.includes("Total: 2"));
  assert.ok(previewHtml.includes("Válidas: 1"));
  assert.ok(previewHtml.includes("Errores: 1"));
  assert.ok(previewHtml.includes("Conflicto slug"));
  assert.ok(previewHtml.includes("import-error-row"));
  assert.ok(previewHtml.includes("import-warn-row"));
  assert.ok(previewHtml.includes("Línea 4"));
  assert.ok(previewHtml.includes("Línea 12"));
  assert.ok(previewHtml.includes("PES"));
  assert.ok(previewHtml.includes("MOL"));
  assert.ok(previewHtml.includes("35 min"));
  assert.equal(previewHtml.includes("<script>"), false);
  assert.equal(previewHtml.includes("<img"), false);
  assert.equal(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(previewHtml), false);

  const renamedResponse = {
    dry_run: false,
    on_conflict: "rename",
    total: 2,
    valid_count: 2,
    imported_count: 2,
    skipped_count: 0,
    error_count: 0,
    items: [
      { index: 0, filename: "a.md", detected_format: "markdown", status: "renamed", slug: "a", resolved_slug: "a-2", conflict: true, errors: [], warnings: [], recipe: { title: "A" } },
      { index: 1, filename: "b.md", detected_format: "markdown", status: "overwritten", slug: "b", resolved_slug: "b", conflict: true, errors: [], warnings: [], recipe: { title: "B" } },
    ],
  };
  const persistedHtml = importerMod.renderImportPreviewHtml(renamedResponse);
  assert.ok(persistedHtml.includes("Renombrada"));
  assert.ok(persistedHtml.includes("Sobrescrita"));
  assert.equal(persistedHtml.includes(">Error<"), false);

  const indexHtml = fs.readFileSync(path.join(STATIC_DIR, "index.html"), "utf8");
  assert.ok(indexHtml.includes('data-action="open-import-modal"'));
  assert.ok(indexHtml.includes('data-action="import-load-demo"'));
  assert.ok(indexHtml.includes('data-action="import-download-demo"'));
  assert.ok(indexHtml.includes('id="import-recipe-modal"'));
  assert.equal(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(indexHtml), false);

  const importerSrc = fs.readFileSync(path.join(STATIC_DIR, "js", "importer.js"), "utf8");
  assert.equal(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(importerSrc), false);
});
