/**
 * Pure helpers for formatting takeoff condition finish names and normalizing
 * shape measure_role values before persistence.
 */

const GENERIC_LABOR_RE = /^(?:(?:install(?:ation)?|tile|tiling|paint(?:ing)?|plaster(?:ing)?|floor(?:ing)?|wall|ceiling|finish(?:ing)?|general|misc)\s+)?labor(?:\s+only)?$/i;

function cleanCandidate(raw, tagLower) {
  if (raw == null || typeof raw !== "string") return "";
  const cleaned = raw
    .replace(/\s+/g, " ")
    .trim()
    .replace(/\s*[-—–]+$/, "")
    .trim();
  if (!cleaned) return "";
  if (tagLower && cleaned.toLowerCase() === tagLower) return "";
  if (GENERIC_LABOR_RE.test(cleaned)) return "";
  return cleaned;
}

/**
 * Extracts the human-readable finish/material name from a condition object.
 * Priority:
 *  1. cond.name
 *  2. cond.description
 *  3. cond.product
 *  4. First buildup row with role === "finish" (item || spec)
 *  5. First non-labor buildup row (item || spec)
 */
export function conditionFinishName(cond) {
  if (!cond || typeof cond !== "object") return "";
  const tagLower = String(cond.finish_tag || "").trim().toLowerCase();

  for (const field of [cond.name, cond.description, cond.product]) {
    const val = cleanCandidate(field, tagLower);
    if (val) return val;
  }

  const buildup = Array.isArray(cond.buildup) ? cond.buildup : [];
  if (buildup.length > 0) {
    // 4. First row with role === "finish"
    for (const row of buildup) {
      if (String(row?.role || "").trim().toLowerCase() === "finish") {
        const val = cleanCandidate(row?.item, tagLower) || cleanCandidate(row?.spec, tagLower);
        if (val) return val;
      }
    }
    // 5. Fallback first non-labor row
    for (const row of buildup) {
      if (String(row?.role || "").trim().toLowerCase() !== "labor") {
        const val = cleanCandidate(row?.item, tagLower) || cleanCandidate(row?.spec, tagLower);
        if (val) return val;
      }
    }
  }

  return "";
}

/**
 * Combines finish_tag and finish name into a single display label,
 * e.g. "F.08 · Parket Kayu Jati + Plywood + Rubber".
 */
export function conditionDisplayLabel(cond) {
  if (!cond || typeof cond !== "object") return "";
  const tag = String(cond.finish_tag || "").trim();
  const fin = conditionFinishName(cond);
  return fin ? (tag ? `${tag} · ${fin}` : fin) : tag;
}

const MEASURE_ROLE_ALIASES = Object.freeze({
  area: "floor_area",
  areas: "floor_area",
  floor: "floor_area",
  room: "floor_area",
  polygon: "floor_area",
  length: "linear",
  line: "linear",
  run: "linear",
  wall: "surface_area",
  wall_area: "surface_area",
  vertical: "surface_area",
  ea: "count",
  each: "count",
  point: "count",
  deduction: "deduct",
  opening: "deduct",
  hole: "deduct",
});

/**
 * Normalizes legacy or aliased measure_role strings to canonical backend values.
 * Returns the original value if not a string or not in the alias map.
 */
export function normalizeShapeMeasureRole(role) {
  if (typeof role !== "string") return role;
  const key = role.trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(MEASURE_ROLE_ALIASES, key)
    ? MEASURE_ROLE_ALIASES[key]
    : role;
}
