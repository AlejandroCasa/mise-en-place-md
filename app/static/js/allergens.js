// ============================================================================
// Mise en Place MD — EU-14 Allergens, DAG Inference & Validated Substitutions
// ============================================================================

import { escapeHtml } from "./state.js";

export const EU_14_ALLERGENS = [
  { code: "gluten", label: "Cereales con gluten", short_code: "GLU" },
  { code: "crustaceans", label: "Crustáceos", short_code: "CRU" },
  { code: "eggs", label: "Huevos", short_code: "HUE" },
  { code: "fish", label: "Pescado", short_code: "PES" },
  { code: "peanuts", label: "Cacahuetes", short_code: "CAC" },
  { code: "soybeans", label: "Soja", short_code: "SOJ" },
  { code: "milk", label: "Lácteos", short_code: "LAC" },
  { code: "nuts", label: "Frutos de cáscara", short_code: "FRU" },
  { code: "celery", label: "Apio", short_code: "API" },
  { code: "mustard", label: "Mostaza", short_code: "MOS" },
  { code: "sesame", label: "Sésamo", short_code: "SES" },
  { code: "sulphites", label: "Sulfitos", short_code: "SUL" },
  { code: "lupin", label: "Altramuces", short_code: "ALT" },
  { code: "molluscs", label: "Moluscos", short_code: "MOL" },
];

const ALLERGEN_MAP = new Map(EU_14_ALLERGENS.map((a) => [a.code, a]));
const ALLERGEN_ORDER = new Map(EU_14_ALLERGENS.map((a, idx) => [a.code, idx]));

const CLIENT_PATTERNS = {
  gluten: /\b(trigo|harina panadera|harina floja|harina de fuerza|harina italiana|harina tipo 00|centeno|cebada|avena|espelta|semola|semolina|pan|panko|brioche|hojaldre|masa madre|pasta fresca|tagliatelle|spaghetti|pappardelle|lasagna|savoiardi|crepes?)\b/i,
  crustaceans: /\b(bogavante|langosta|gambas?|langostinos?|cigalas?|necoras?|cangrejos?|galeras?)\b/i,
  eggs: /\b(huevos?|yemas?|claras?|mayonesa|sabayon|merengue|savoiardi|brioche|crepes?)\b/i,
  fish: /\b(pescados?|lubina|rodaballo|merluza|bacalao|salmon|atun|bonito|ventresca|anchoas?|antxoas?|rape|lenguado|cabracho|fumet|dashi|worcestershire|perrins)\b/i,
  peanuts: /\b(cacahuetes?|mani|peanuts?)\b/i,
  soybeans: /\b(soja|tamari|tofu|miso|tempeh)\b/i,
  milk: /\b(leche|mantequilla|nata|quesos?|mascarpone|parmigiano|parmesano|pecorino|gruyere|idiazabal|burrata|mozzarella|scamorza|ghee|bechamel|brioche|hojaldre|crepes?)\b/i,
  nuts: /\b(almendras?|avellanas?|nueces|nuez(?!\s+moscada)|anacardos?|pistachos?|amaretto)\b/i,
  celery: /\b(apio|apionabo|sal de apio)\b/i,
  mustard: /\b(mostaza|dijon)\b/i,
  sesame: /\b(sesamo|ajonjoli|tahini)\b/i,
  sulphites: /\b(vinos?|oloroso|pedro ximenez|madeira|marsala|oporto|amontillado|vinagre|aceto|piparras?|brandy|cognac|conac|worcestershire)\b/i,
  lupin: /\b(altramuces|altramuz|lupino)\b/i,
  molluscs: /\b(ostras?|mejillones|almejas?|vongole|pulpo|chipirones?|calamares?|sepia|vieiras?|navajas?)\b/i,
};

function foldText(str) {
  return String(str || "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

export function inferClientAllergensForRecipe(recipe, allRecipes = [], visited = new Set()) {
  if (!recipe) return [];
  const byId = new Map(allRecipes.map((r) => [r.id, r]));
  const nodeKey = recipe.id || "__draft__";
  if (visited.has(nodeKey)) return [];
  const nextVisited = new Set(visited);
  nextVisited.add(nodeKey);

  const found = new Map();
  for (const ing of recipe.ingredients || []) {
    const folded = foldText(ing.name);
    for (const defn of EU_14_ALLERGENS) {
      if (CLIENT_PATTERNS[defn.code]?.test(folded)) {
        if (!found.has(defn.code)) {
          found.set(defn.code, {
            code: defn.code,
            label: defn.label,
            short_code: defn.short_code,
            source: "direct",
            ingredients: [],
            subrecipes: [],
          });
        }
        found.get(defn.code).ingredients.push(ing.name);
      }
    }
  }

  for (const sr of recipe.subrecipes || []) {
    const child = byId.get(sr.recipe_id);
    if (!child) continue;
    for (const childAllergen of inferClientAllergensForRecipe(child, allRecipes, nextVisited)) {
      if (!found.has(childAllergen.code)) {
        found.set(childAllergen.code, {
          code: childAllergen.code,
          label: childAllergen.label,
          short_code: childAllergen.short_code,
          source: "subrecipe",
          ingredients: [...(childAllergen.ingredients || [])],
          subrecipes: [],
        });
      }
      found.get(childAllergen.code).subrecipes.push(child.title || child.id);
    }
  }

  const excluded = new Set(recipe.allergen_overrides?.exclude || []);
  const included = new Set(recipe.allergen_overrides?.include || []);
  for (const code of excluded) {
    found.delete(code);
  }
  for (const code of included) {
    if (!found.has(code) && ALLERGEN_MAP.has(code)) {
      const defn = ALLERGEN_MAP.get(code);
      found.set(code, {
        code: defn.code,
        label: defn.label,
        short_code: defn.short_code,
        source: "manual",
        ingredients: [],
        subrecipes: [],
      });
    }
  }

  return Array.from(found.values()).sort(
    (a, b) => (ALLERGEN_ORDER.get(a.code) ?? 99) - (ALLERGEN_ORDER.get(b.code) ?? 99)
  );
}

export function getRecipeAllergens(recipe, allRecipes = []) {
  if (!recipe) return [];
  if (Array.isArray(recipe.allergens) && recipe.allergens.length > 0) {
    return recipe.allergens;
  }
  return inferClientAllergensForRecipe(recipe, allRecipes);
}

export function aggregateMenuAllergens(courses = [], allRecipes = []) {
  const byCode = new Map();
  const byId = new Map(allRecipes.map((r) => [r.id, r]));

  for (const course of courses) {
    const list =
      Array.isArray(course.allergens) && course.allergens.length > 0
        ? course.allergens
        : getRecipeAllergens(byId.get(course.recipe_slug), allRecipes);
    for (const item of list) {
      const prev = byCode.get(item.code);
      if (!prev) {
        byCode.set(item.code, {
          ...item,
          ingredients: [...(item.ingredients || [])],
          subrecipes: [...(item.subrecipes || [])],
        });
        continue;
      }
      prev.ingredients = Array.from(new Set([...prev.ingredients, ...(item.ingredients || [])]));
      prev.subrecipes = Array.from(new Set([...prev.subrecipes, ...(item.subrecipes || [])]));
      if (item.source === "direct") prev.source = "direct";
    }
  }

  return Array.from(byCode.values()).sort(
    (a, b) => (ALLERGEN_ORDER.get(a.code) ?? 99) - (ALLERGEN_ORDER.get(b.code) ?? 99)
  );
}

export function renderAllergenBadgesHtml(
  allergens = [],
  { compact = false, showEmpty = false } = {}
) {
  if (!Array.isArray(allergens) || allergens.length === 0) {
    return showEmpty
      ? `<span class="allergen-pill allergen-pill-clear">Sin alérgenos EU-14</span>`
      : "";
  }
  return allergens
    .map((item) => {
      const originBits = [];
      if (item.ingredients && item.ingredients.length > 0) {
        originBits.push(`Ing: ${item.ingredients.join(", ")}`);
      }
      if (item.subrecipes && item.subrecipes.length > 0) {
        originBits.push(`Base DAG: ${item.subrecipes.join(", ")}`);
      }
      if (item.source === "manual") {
        originBits.push("Override manual del chef");
      }
      const tooltip = originBits.length > 0 ? originBits.join(" · ") : item.label;
      const cls =
        item.source === "subrecipe"
          ? "allergen-pill allergen-pill-dag"
          : item.source === "manual"
            ? "allergen-pill allergen-pill-manual"
            : "allergen-pill";
      const text = compact ? item.short_code : `${item.short_code} · ${item.label}`;
      return `<span class="${cls}" title="${escapeHtml(tooltip)}">${escapeHtml(text)}</span>`;
    })
    .join("");
}

export function renderSubstitutionGuideHtml(substitutions = []) {
  if (!Array.isArray(substitutions) || substitutions.length === 0) {
    return "";
  }
  return `
    <details class="substitution-guide no-print">
      <summary class="substitution-summary">
        <span>Guía de Sustituciones Validadas (${substitutions.length})</span>
        <span class="font-mono" style="font-size: 11px; color: var(--ink-tertiary);">EU-14</span>
      </summary>
      <div class="substitution-list">
        ${substitutions
          .map(
            (sub) => `
          <div class="substitution-row">
            <div class="substitution-head">
              <strong>${escapeHtml(sub.ingredient_name)}</strong>
              <span class="allergen-pill">${escapeHtml(sub.allergen_label)}</span>
              ${sub.source_recipe ? `<span class="font-mono" style="font-size: 10.5px; color: var(--ink-tertiary);">${escapeHtml(sub.source_recipe)}</span>` : ""}
            </div>
            <div class="substitution-alt">
              <span>Alternativa: <strong>${escapeHtml(sub.substitute)}</strong></span>
              <span class="font-mono" style="font-size: 11px; color: var(--flame-blue);">${escapeHtml(sub.ratio)}</span>
            </div>
            ${sub.notes ? `<div class="substitution-note">${escapeHtml(sub.notes)}</div>` : ""}
          </div>
        `
          )
          .join("")}
      </div>
    </details>
  `;
}
