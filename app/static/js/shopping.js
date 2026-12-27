// ============================================================================
// Mise en Place MD — Smart Shopping Normalization, Aisles, Pantry & Exports
// ============================================================================

import { formatNumber } from "./state.js";

export const PANTRY_STORAGE_KEY = "mise_pantry_checked_v1";

export const MARKET_AISLE_ORDER = [
  "Carnicería y Charcutería",
  "Pescadería y Marisco",
  "Frutería, Verduras y Setas",
  "Lácteos y Huevos",
  "Panadería y Masas",
  "Bodega, Aceites y Vinagres",
  "Despensa, Especias y Secos",
  "Otros",
];

const AISLE_RANK = new Map(MARKET_AISLE_ORDER.map((a, idx) => [a, idx]));

const MASS_FACTORS = { kg: 1000, g: 1, gr: 1, gramo: 1, gramos: 1, mg: 0.001 };
const VOLUME_FACTORS = { l: 1000, lt: 1000, litro: 1000, litros: 1000, dl: 100, cl: 10, ml: 1 };
const COUNT_UNITS = new Set(["ud", "uds", "unidad", "unidades", "pieza", "piezas"]);

const CLIENT_AISLE_KEYWORDS = [
  ["Carnicería y Charcutería", /(carrillera|ternera|cerdo|vaca|buey|solomillo|chuleton|rabo|cochinillo|cordero|pollo|conejo|pato|magret|perdiz|jamon|morcillo|jarrete|manita|hueso|panceta|tocino|guanciale|chorizo|morcilla|lacon|carne)/i],
  ["Pescadería y Marisco", /(lubina|rodaballo|bacalao|merluza|salmon|atun|bonito|ventresca|anchoa|antxoa|pulpo|chipiron|calamar|sepia|tinta|bogavante|ostra|almeja|vongole|gamba|langostino|necora|cangrejo|rape|lenguado|fumet|pescado)/i],
  ["Lácteos y Huevos", /(mantequilla|leche|nata|queso|mascarpone|parmigiano|parmesano|pecorino|gruyere|idiazabal|burrata|mozzarella|scamorza|huevo|yema|clara|ghee)/i],
  ["Panadería y Masas", /(harina|semola|semolina|pan|brioche|hojaldre|masa madre|savoiardi|bizcocho|panko|crepe)/i],
  ["Frutería, Verduras y Setas", /(cebolla|cebolleta|chalota|ajo|tomate|zanahoria|apio|puerro|pimiento|piparra|berenjena|calabacin|alcachofa|esparrago|guisante|haba|patata|judia|garrofo|boletus|porcini|trompeta|champinon|portobello|seta|trufa|limon|lima|naranja|frambuesa|mora|perejil|albahaca|tomillo|romero|cebollino|hinojo|acelga)/i],
  ["Bodega, Aceites y Vinagres", /(vino|oloroso|pedro ximenez|madeira|marsala|oporto|amontillado|brandy|cognac|conac|pastis|vinagre|aceto|aove|aceite|agua)/i],
  ["Despensa, Especias y Secos", /(arroz|pasta|tagliatelle|spaghetti|faba|azucar|melaza|cacao|chocolate|cafe|sal|pimienta|pimenton|azafran|canela|vainilla|laurel|clavo|guindilla|mostaza|alcaparra|pepinillo|aceituna|soja|worcestershire|concentrado|passata|datil|pinon|caldo|impulsor|bicarbonato)/i],
];

function fold(str) {
  return String(str || "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

export function normalizeShoppingUnit(amount, unit) {
  const clean = String(unit || "").trim().toLowerCase() || "ud";
  if (amount === null || amount === undefined || Number.isNaN(Number(amount))) {
    if (COUNT_UNITS.has(clean)) return { amount: null, unit: "ud" };
    if (clean in MASS_FACTORS) return { amount: null, unit: "g" };
    if (clean in VOLUME_FACTORS) return { amount: null, unit: "ml" };
    return { amount: null, unit: clean };
  }

  const num = Number(amount);
  if (clean in MASS_FACTORS) {
    const grams = num * MASS_FACTORS[clean];
    if (grams >= 1000) return { amount: Math.round((grams / 1000) * 100) / 100, unit: "kg" };
    return { amount: Math.round(grams * 100) / 100, unit: "g" };
  }
  if (clean in VOLUME_FACTORS) {
    const ml = num * VOLUME_FACTORS[clean];
    if (ml >= 1000) return { amount: Math.round((ml / 1000) * 100) / 100, unit: "l" };
    return { amount: Math.round(ml * 100) / 100, unit: "ml" };
  }
  if (COUNT_UNITS.has(clean)) {
    return { amount: Math.round(num * 100) / 100, unit: "ud" };
  }
  return { amount: Math.round(num * 100) / 100, unit: clean };
}

export function classifyMarketAisle(name) {
  const folded = fold(name);
  for (const [aisle, regex] of CLIENT_AISLE_KEYWORDS) {
    if (regex.test(folded)) return aisle;
  }
  return "Otros";
}

export function makeShoppingItemKey(item) {
  const norm = normalizeShoppingUnit(item?.total_amount ?? null, item?.unit || "ud");
  return `${fold(item?.name || "").trim()}|${norm.unit}`;
}

export function groupShoppingListByAisle(items = []) {
  const groups = new Map();
  for (const item of items || []) {
    const aisle = item.aisle || classifyMarketAisle(item.name);
    if (!groups.has(aisle)) groups.set(aisle, []);
    groups.get(aisle).push({ ...item, aisle });
  }
  return Array.from(groups.entries())
    .sort((a, b) => (AISLE_RANK.get(a[0]) ?? 99) - (AISLE_RANK.get(b[0]) ?? 99))
    .map(([aisle, list]) => ({
      aisle,
      items: list.sort((x, y) => x.name.localeCompare(y.name, "es")),
    }));
}

function resolveStorage(explicitStorage) {
  if (explicitStorage) return explicitStorage;
  if (typeof globalThis !== "undefined" && globalThis.localStorage) {
    return globalThis.localStorage;
  }
  return null;
}

export function loadPantryCheckedSet(storage = null) {
  const store = resolveStorage(storage);
  if (!store) return new Set();
  try {
    const raw = store.getItem(PANTRY_STORAGE_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? new Set(parsed.map((x) => String(x))) : new Set();
  } catch {
    return new Set();
  }
}

export function savePantryCheckedSet(checkedSet, storage = null) {
  const store = resolveStorage(storage);
  if (!store) return;
  try {
    store.setItem(PANTRY_STORAGE_KEY, JSON.stringify(Array.from(checkedSet).sort()));
  } catch {
    // Ignore storage quota / sandbox restrictions
  }
}

export function togglePantryCheckedKey(checkedSet, key, storage = null) {
  const next = new Set(checkedSet);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  savePantryCheckedSet(next, storage);
  return next;
}

export function formatShoppingListMarkdown(
  items = [],
  checkedSet = new Set(),
  { serviceTime = "", guestCount = null } = {}
) {
  const groups = groupShoppingListByAisle(items);
  const headerBits = ["Lista de Compra · Atelier Culinario"];
  if (serviceTime) headerBits.push(`Pase ${serviceTime}`);
  if (guestCount) headerBits.push(`${formatNumber(guestCount)} com.`);
  const lines = [`## ${headerBits.join(" · ")}`, ""];

  for (const group of groups) {
    lines.push(`### ${group.aisle}`);
    for (const item of group.items) {
      const key = makeShoppingItemKey(item);
      const mark = checkedSet.has(key) ? "x" : " ";
      const qty =
        item.total_amount !== null && item.total_amount !== undefined
          ? `**${formatNumber(item.total_amount)} ${item.unit}** `
          : "";
      lines.push(`- [${mark}] ${qty}${item.name}`.trim());
    }
    lines.push("");
  }
  return lines.join("\n").trim();
}

export function formatShoppingListWhatsApp(
  items = [],
  checkedSet = new Set(),
  { serviceTime = "", guestCount = null } = {}
) {
  const groups = groupShoppingListByAisle(items);
  const titleParts = ["*Lista de Compra — Mise en Place*"];
  if (serviceTime || guestCount) {
    const meta = [
      serviceTime ? `Pase ${serviceTime}` : "",
      guestCount ? `${formatNumber(guestCount)} comensales` : "",
    ]
      .filter(Boolean)
      .join(" · ");
    titleParts.push(`_${meta}_`);
  }

  const lines = [...titleParts, ""];
  let skippedPantry = 0;

  for (const group of groups) {
    const pendingItems = group.items.filter((item) => {
      const isCovered = checkedSet.has(makeShoppingItemKey(item));
      if (isCovered) skippedPantry += 1;
      return !isCovered;
    });
    if (pendingItems.length === 0) continue;
    lines.push(`*${group.aisle}*`);
    for (const item of pendingItems) {
      const qty =
        item.total_amount !== null && item.total_amount !== undefined
          ? `${formatNumber(item.total_amount)} ${item.unit} `
          : "";
      lines.push(`• ${qty}${item.name}`);
    }
    lines.push("");
  }

  if (skippedPantry > 0) {
    lines.push(`_Omitidos ${skippedPantry} ingredientes ya disponibles en despensa._`);
  }
  return lines.join("\n").trim();
}
