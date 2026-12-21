// Pure 3D BIM scene data & Three.js geometry builder — testable in Node (no DOM/React imports).
//
// Axis contract (matches frontend/src/lib/scene3dMep.js & backend/mep_ifc/mesh_cache.py):
//   World +X = east / plan x_m
//   World +Y = vertical UP (meters = level.elevation_m + z_offset_m)
//   World +Z = south / plan y_m
import * as THREE from "three";

export const BIM_DISCIPLINES = ["architectural", "structural", "mep"];

export const BIM_COLOR_MODES = [
  { id: "discipline", label: "Discipline" },
  { id: "storey", label: "Storey" },
  { id: "finish", label: "Finish / Material" },
  { id: "status", label: "Review Status" },
];

export const BIM_STATUS_COLORS = {
  reviewed: "#10b981",
  manual: "#3b82f6",
  proposal: "#f59e0b",
};

const STOREY_PALETTE = [
  "#3b82f6", // Blue
  "#10b981", // Emerald
  "#f59e0b", // Amber
  "#8b5cf6", // Violet
  "#ef4444", // Coral Red
  "#06b6d4", // Cyan
  "#ec4899", // Rose
  "#84cc16", // Lime
  "#f97316", // Orange
  "#6366f1", // Indigo
  "#14b8a6", // Teal
  "#a855f7", // Purple
];

export function storeyColorForIndex(floorIndex) {
  const n = Number.isFinite(Number(floorIndex)) ? Math.trunc(Number(floorIndex)) : 0;
  const len = STOREY_PALETTE.length;
  const idx = ((n % len) + len) % len;
  return STOREY_PALETTE[idx];
}

export const COVERING_CATEGORY_COLORS = {
  floor_ceramic: "#e2d6c3",
  floor_stone: "#d6d3d1",
  floor_wood_vinyl: "#c69c6d",
  floor_epoxy: "#94a3b8",
  wall_ceramic: "#e2d6c3",
  wall_paint: "#dbeafe",
  wall_panel: "#b07d4f",
  ceiling: "#f8fafc",
  skirting: "#8b5e3c",
  waterproofing: "#0ea5e9",
};

export const BIM_COLORS = {
  wall: "#ebe7df",
  wallEdge: "#64748b",
  doorLeaf: "#8f6239",
  doorFrame: "#5c3d22",
  windowGlass: "#7dd3fc",
  windowFrame: "#475569",
  slabArch: "#d8dce2",
  slabStruct: "#b6c0cc",
  stair: "#cbd5e1",
  stairEdge: "#475569",
  roof: "#5b6b7c",
  roofEdge: "#334155",
  steelColumn: "#3b4c5e",
  ground: "#e1e6df",
  groundGrid: "#c5cec2",
  lawn: "#89ab78",
  garden: "#6c9a5e",
  paving: "#cbd3dc",
  sidewalk: "#cbd5e1",
  road: "#4b5563",
  driveway: "#64748b",
  parking: "#788596",
  road_marking: "#f8fafc",
  curb: "#9ca3af",
  drainage: "#374151",
  drainageGrate: "#94a3b8",
  terrace: "#b8b2a6",
  retaining_wall: "#8c7a6b",
  hoop: "#334155",
  court: "#b96a52",
  treeCanopy: "#5f8c56",
  treeTrunk: "#7a583b",
  column: "#5b7083",
  beam: "#475569",
  tie_beam: "#64748b",
  footing: "#78716c",
  structEdge: "#334155",
  shadedEdge: "#334155",
  proposalEdge: "#f59e0b",
  selectedEmissive: "#0ea5e9",
  gridLine: "#0e636b",
  gridBubble: "#38bdf8",
  ...COVERING_CATEGORY_COLORS,
};

const FINISH_UNASSIGNED_COLOR = "#d4d4d8";

const MATERIAL_KEYWORD_COLORS = [
  { re: /brick|masonry|bata|terracotta/i, color: "#c26d53" },
  { re: /concrete|beton|precast|\brc\b/i, color: "#94a3b8" },
  { re: /gypsum|drywall|sheetrock/i, color: "#e2e8f0" },
  { re: /plaster|stucco|render|mortar/i, color: "#e7e0d4" },
  { re: /wood|timber|oak|teak|wpc|laminate|vinyl/i, color: "#b5835a" },
  { re: /steel|metal|alumin|iron/i, color: "#64748b" },
  { re: /glass|glaz/i, color: "#7dd3fc" },
  { re: /stone|marble|granite|slate/i, color: "#a8a29e" },
  { re: /ceramic|tile|porcelain/i, color: "#d6c7b2" },
  { re: /aac|hebel|block|cmu/i, color: "#cbd5e1" },
  { re: /paint|emulsion|acrylic|coat/i, color: "#93c5fd" },
  { re: /waterproof|membrane/i, color: "#0ea5e9" },
  { re: /spandek|zincalume|roof|atap|shingle/i, color: "#5b6b7c" },
  { re: /epoxy/i, color: "#94a3b8" },
];

const MATERIAL_HASH_PALETTE = [
  "#60a5fa",
  "#34d399",
  "#fbbf24",
  "#a78bfa",
  "#f87171",
  "#22d3ee",
  "#f472b6",
  "#a3e635",
  "#fb923c",
  "#818cf8",
];

function hashColorForLabel(text) {
  let h = 2166136261;
  const s = String(text || "").toLowerCase();
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return MATERIAL_HASH_PALETTE[Math.abs(h) % MATERIAL_HASH_PALETTE.length];
}

function titleCaseMaterial(str) {
  const s = String(str || "").trim();
  if (!s) return "";
  return s.replace(/\b[a-z]/g, (ch) => ch.toUpperCase());
}

function colorForMaterialText(text) {
  const clean = String(text || "").trim();
  if (!clean) return FINISH_UNASSIGNED_COLOR;
  const lower = clean.toLowerCase();
  if (COVERING_CATEGORY_COLORS[lower]) return COVERING_CATEGORY_COLORS[lower];
  for (const entry of MATERIAL_KEYWORD_COLORS) {
    if (entry.re.test(clean)) return entry.color;
  }
  return hashColorForLabel(clean);
}

function classifyElementFinish(el) {
  if (el.isCovering) {
    const label = String(el.materialName || el.category || el.subtype || "Covering").trim();
    return { label, color: el.colorHex || COVERING_CATEGORY_COLORS.floor_ceramic };
  }
  if (Array.isArray(el.finishes) && el.finishes.length > 0) {
    const first = el.finishes[0];
    if (first && typeof first === "object") {
      const hex = String(first.color_hex || first.colorHex || "").trim();
      const label = String(
        first.material_name || first.materialName || first.name || first.category || first.material_code || "Finish"
      ).trim();
      const validHex = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(hex) ? hex : null;
      return {
        label,
        color: validHex || colorForMaterialText(first.category || label),
      };
    }
    const str = String(first || "").trim();
    if (str) return { label: titleCaseMaterial(str), color: colorForMaterialText(str) };
  }
  if (el.material) {
    return { label: titleCaseMaterial(el.material), color: colorForMaterialText(el.material) };
  }
  if (el.concreteGrade) {
    return { label: `Concrete (${el.concreteGrade})`, color: "#94a3b8" };
  }
  return { label: "Unassigned", color: FINISH_UNASSIGNED_COLOR };
}

function resolveDisciplineColor(el) {
  if (el.isCovering) return el.colorHex;
  if (el.kind === "wall") return BIM_COLORS.wall;
  if (el.kind === "column") {
    const cg = String(el.code || el.raw?.concrete_grade || el.raw?.rebar_code || "");
    if (/\bWF\b|steel|baja/i.test(cg)) return BIM_COLORS.steelColumn;
    return BIM_COLORS.column;
  }
  if (el.kind === "beam") return BIM_COLORS.beam;
  if (el.kind === "tie_beam") return BIM_COLORS.tie_beam;
  if (el.kind === "footing") return BIM_COLORS.footing;
  if (el.kind === "slab") return el.discipline === "structural" ? BIM_COLORS.slabStruct : BIM_COLORS.slabArch;
  if (el.kind === "stair") return BIM_COLORS.stair;
  if (el.kind === "roof") return BIM_COLORS.roof;
  if (el.kind === "landscape") return el.colorHex || BIM_COLORS[el.subtype] || BIM_COLORS.lawn;
  return BIM_COLORS.wall;
}

function resolveStatusEntry(el) {
  if (!el.reviewed) return { key: "proposal", label: "Unreviewed Proposal", color: BIM_STATUS_COLORS.proposal };
  if (el.manualEdit) return { key: "manual", label: "Manual Edit", color: BIM_STATUS_COLORS.manual };
  return { key: "reviewed", label: "Reviewed", color: BIM_STATUS_COLORS.reviewed };
}

function resolveElementColorHex(el, colorMode = "discipline") {
  if (colorMode === "storey") return storeyColorForIndex(el.floorIndex);
  if (colorMode === "finish") return classifyElementFinish(el).color;
  if (colorMode === "status") return resolveStatusEntry(el).color;
  return resolveDisciplineColor(el);
}

function desaturateHex(hex, amount = 0.65, lighten = 0.14) {
  const c = new THREE.Color(hex);
  const hsl = { h: 0, s: 0, l: 0 };
  c.getHSL(hsl);
  hsl.s *= Math.max(0, 1 - amount);
  hsl.l = Math.min(1, hsl.l + (1 - hsl.l) * lighten);
  c.setHSL(hsl.h, hsl.s, hsl.l);
  return "#" + c.getHexString();
}

function finiteNum(val, fallback) {
  const n = Number(val);
  return Number.isFinite(n) ? n : fallback;
}

function positiveNum(val, fallback) {
  const n = Number(val);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

function explicitFiniteNum(val) {
  if (val === null || val === undefined || val === "") return null;
  const n = Number(val);
  return Number.isFinite(n) ? n : null;
}

function round4(val) {
  return Math.round(Number(val) * 10000) / 10000;
}

function round6(val) {
  return Math.round(Number(val) * 1000000) / 1000000;
}

/**
 * Resolve floor levels & elevations from a bim_model.json payload.
 */
export function resolveBimLevels(bimModel = null) {
  const rawLevels = Array.isArray(bimModel?.levels) && bimModel.levels.length
    ? bimModel.levels
    : [{ index: 0, name: "Level 1", elevation_m: 0, height_m: 3.5 }];

  const rawGround = explicitFiniteNum(bimModel?.ground_index ?? bimModel?.groundIndex) ?? 0;
  const sorted = rawLevels
    .map((lvl, idx) => {
      const rawIdx = explicitFiniteNum(lvl?.index);
      return {
        index: rawIdx !== null && Number.isInteger(rawIdx) ? rawIdx : idx,
        name: String(lvl?.name || `Level ${idx + 1}`),
        rawElevationM: explicitFiniteNum(lvl?.elevation_m),
        heightM: positiveNum(lvl?.height_m ?? lvl?.heightM, 3.5),
        ceilingHeightM: explicitFiniteNum(lvl?.ceiling_height_m),
        source: String(lvl?.source || "default"),
        manualEdit: Boolean(lvl?.manual_edit),
      };
    })
    .sort((a, b) => a.index - b.index);

  const groundPos = Math.max(
    0,
    Math.min(
      sorted.findIndex((l) => l.index === rawGround) >= 0
        ? sorted.findIndex((l) => l.index === rawGround)
        : 0,
      sorted.length - 1
    )
  );
  const groundIndex = sorted[groundPos]?.index ?? 0;

  // Fill in missing elevations relative to groundPos
  const levels = sorted.map((l) => ({ ...l, elevationM: l.rawElevationM }));
  if (levels[groundPos] && levels[groundPos].elevationM === null) {
    levels[groundPos].elevationM = 0;
  }
  for (let i = groundPos + 1; i < levels.length; i++) {
    if (levels[i].elevationM === null) {
      levels[i].elevationM = levels[i - 1].elevationM + levels[i - 1].heightM;
    }
  }
  for (let i = groundPos - 1; i >= 0; i--) {
    if (levels[i].elevationM === null) {
      levels[i].elevationM = levels[i + 1].elevationM - levels[i].heightM;
    }
  }

  const byIndex = new Map();
  for (const l of levels) byIndex.set(l.index, l);

  const getLevel = (fi) => {
    const idx = Number.isFinite(Number(fi)) ? Math.trunc(Number(fi)) : groundIndex;
    if (byIndex.has(idx)) return byIndex.get(idx);
    if (!levels.length) return { index: 0, name: "Level 1", elevationM: 0, heightM: 3.5 };
    if (idx < levels[0].index) return levels[0];
    if (idx > levels[levels.length - 1].index) return levels[levels.length - 1];
    return levels[0];
  };

  const floorElevationM = (fi) => getLevel(fi).elevationM;
  const floorHeightM = (fi) => getLevel(fi).heightM;
  const roofElevationM = () => {
    const top = levels[levels.length - 1];
    return top ? top.elevationM + top.heightM : 3.5;
  };

  return {
    levels,
    groundIndex,
    byIndex,
    getLevel,
    floorElevationM,
    floorHeightM,
    roofElevationM,
  };
}

function normalizeDiscipline(el) {
  const d = String(el?.discipline || "").toLowerCase();
  if (d === "architectural" || d === "structural" || d === "mep") return d;
  const kind = String(el?.kind || "").toLowerCase();
  if (kind === "column" || kind === "beam" || kind === "tie_beam" || kind === "footing") {
    return "structural";
  }
  return "architectural";
}

const SITE_INFRA_SUBTYPES = new Set([
  "road",
  "driveway",
  "parking",
  "sidewalk",
  "road_marking",
  "curb",
  "drainage",
  "terrace",
  "retaining_wall",
  "hoop",
]);

function normalizePolygon3d(poly) {
  if (!Array.isArray(poly)) return [];
  const pts = [];
  for (const p of poly) {
    if (Array.isArray(p) && p.length >= 3) {
      const x = Number(p[0]);
      const y = Number(p[1]);
      const z = Number(p[2]);
      if (Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z)) pts.push([x, y, z]);
    } else if (p && typeof p === "object") {
      const x = Number(p.x ?? p.x_m);
      const y = Number(p.y ?? p.y_m);
      const z = Number(p.z ?? p.z_m ?? p.z_offset_m ?? 0);
      if (Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z)) pts.push([x, y, z]);
    }
  }
  return pts;
}

function normalizePolyline(line, defaultZ = 0) {
  if (!Array.isArray(line)) return [];
  const pts = [];
  for (const p of line) {
    if (Array.isArray(p) && p.length >= 2) {
      const x = Number(p[0]);
      const y = Number(p[1]);
      const z = p.length >= 3 && Number.isFinite(Number(p[2])) ? Number(p[2]) : defaultZ;
      if (Number.isFinite(x) && Number.isFinite(y)) pts.push([x, y, z]);
    } else if (p && typeof p === "object") {
      const x = Number(p.x ?? p.x_m);
      const y = Number(p.y ?? p.y_m);
      const rawZ = p.z ?? p.z_m ?? p.z_offset_m;
      const z = Number.isFinite(Number(rawZ)) ? Number(rawZ) : defaultZ;
      if (Number.isFinite(x) && Number.isFinite(y)) pts.push([x, y, z]);
    }
  }
  return pts;
}

function normalizePolygon(poly) {
  if (!Array.isArray(poly)) return [];
  const pts = [];
  for (const p of poly) {
    if (Array.isArray(p) && p.length >= 2) {
      const x = Number(p[0]);
      const y = Number(p[1]);
      if (Number.isFinite(x) && Number.isFinite(y)) pts.push([x, y]);
    } else if (p && typeof p === "object") {
      const x = Number(p.x ?? p.x_m);
      const y = Number(p.y ?? p.y_m);
      if (Number.isFinite(x) && Number.isFinite(y)) pts.push([x, y]);
    }
  }
  // Remove consecutive duplicate points
  const cleaned = [];
  for (const pt of pts) {
    const prev = cleaned[cleaned.length - 1];
    if (!prev || Math.hypot(pt[0] - prev[0], pt[1] - prev[1]) > 1e-5) {
      cleaned.push(pt);
    }
  }
  // Remove closing duplicate if it matches first point
  if (cleaned.length > 2) {
    const first = cleaned[0];
    const last = cleaned[cleaned.length - 1];
    if (Math.hypot(first[0] - last[0], first[1] - last[1]) <= 1e-5) {
      cleaned.pop();
    }
  }
  return cleaned;
}

function normalizeWallOpenings(rawOpenings, wallLenM, wallHeightM) {
  if (!Array.isArray(rawOpenings) || !rawOpenings.length) return [];
  const margin = 0.02;
  const items = [];
  for (let i = 0; i < rawOpenings.length; i++) {
    const op = rawOpenings[i];
    if (!op || typeof op !== "object") continue;
    const kind = String(op.kind || "door").toLowerCase() === "window" ? "window" : "door";
    const widthM = positiveNum(op.width_m, kind === "door" ? 0.9 : 1.2);
    const heightM = positiveNum(op.height_m, kind === "door" ? 2.1 : 1.2);
    const sillM = Math.max(0, finiteNum(op.sill_m, kind === "window" ? 0.9 : 0.0));
    const offsetM = finiteNum(op.offset_m, 0);
    const u0 = Math.max(margin, offsetM);
    const u1 = Math.min(wallLenM - margin, offsetM + widthM);
    const v0 = Math.max(0, Math.min(sillM, wallHeightM - 0.1));
    const v1 = Math.min(wallHeightM - 0.02, v0 + heightM);
    if (u1 - u0 < 0.08 || v1 - v0 < 0.08) continue;
    items.push({
      id: String(op.id || `op_${i}`),
      kind,
      tag: String(op.tag || ""),
      u0,
      u1,
      v0,
      v1,
      widthM: u1 - u0,
      heightM: v1 - v0,
      sillM: v0,
    });
  }
  items.sort((a, b) => a.u0 - b.u0);

  // Prevent overlapping cutouts along the wall span
  const nonOverlapping = [];
  for (const op of items) {
    const prev = nonOverlapping[nonOverlapping.length - 1];
    if (prev && op.u0 < prev.u1 + 0.02) {
      const shiftedU0 = prev.u1 + 0.02;
      if (op.u1 - shiftedU0 < 0.08) continue;
      nonOverlapping.push({ ...op, u0: shiftedU0, widthM: op.u1 - shiftedU0 });
    } else {
      nonOverlapping.push(op);
    }
  }
  return nonOverlapping;
}

function defaultZOffsetM(kind, { floorH = 3.5, depthM = 0.5, thicknessM = 0.15 } = {}) {
  if (kind === "beam") return floorH - depthM;
  if (kind === "tie_beam" || kind === "footing") return -depthM;
  if (kind === "slab") return -thicknessM;
  return 0;
}

function parsePlanPoint2d(pt) {
  if (Array.isArray(pt) && pt.length >= 2) {
    const x = Number(pt[0]);
    const y = Number(pt[1]);
    return Number.isFinite(x) && Number.isFinite(y) ? [x, y] : null;
  }
  if (pt && typeof pt === "object") {
    const x = Number(pt.x_m ?? pt.x);
    const y = Number(pt.y_m ?? pt.y);
    return Number.isFinite(x) && Number.isFinite(y) ? [x, y] : null;
  }
  return null;
}

function polygonArea2d(poly) {
  if (!Array.isArray(poly) || poly.length < 3) return 0;
  let sum = 0;
  for (let i = 0; i < poly.length; i++) {
    const [x1, y1] = poly[i];
    const [x2, y2] = poly[(i + 1) % poly.length];
    sum += x1 * y2 - x2 * y1;
  }
  return Math.abs(sum) / 2;
}

function inferCoveringSubtype(el, category) {
  const s = String(el?.subtype || el?.surface || "").trim().toLowerCase();
  if (s) return s;
  if (category === "ceiling") return "ceiling";
  if (category === "waterproofing") return "waterproofing";
  if (category === "skirting") return "skirting";
  if (category.startsWith("wall_")) return "wall_band";
  if (category.startsWith("floor_")) return "floor";
  if (el?.start_m && el?.end_m) return "wall_band";
  return "floor";
}

function resolveCoveringColor(category, subtype, rawHex) {
  const hex = String(rawHex || "").trim();
  if (/^#(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(hex)) return hex;
  if (COVERING_CATEGORY_COLORS[category]) return COVERING_CATEGORY_COLORS[category];
  if (COVERING_CATEGORY_COLORS[subtype]) return COVERING_CATEGORY_COLORS[subtype];
  if (subtype.includes("panel") || category.includes("panel")) return COVERING_CATEGORY_COLORS.wall_panel;
  if (subtype.includes("paint") || category.includes("paint")) return COVERING_CATEGORY_COLORS.wall_paint;
  if (subtype.includes("ceiling")) return COVERING_CATEGORY_COLORS.ceiling;
  if (subtype.includes("waterproof")) return COVERING_CATEGORY_COLORS.waterproofing;
  if (subtype.includes("skirting")) return COVERING_CATEGORY_COLORS.skirting;
  return COVERING_CATEGORY_COLORS.floor_ceramic;
}

function resolveCoveringThicknessMm(el, category, subtype) {
  const explicitMm = explicitFiniteNum(el?.thickness_mm);
  if (explicitMm !== null && explicitMm > 0) return explicitMm;
  const explicitM = explicitFiniteNum(el?.thickness_m);
  if (explicitM !== null && explicitM > 0) return explicitM * 1000;
  if (category === "wall_paint" || subtype === "wall_paint") return 1;
  if (category === "waterproofing" || subtype === "waterproofing") return 3;
  if (category === "wall_panel" || subtype === "wall_panel") return 18;
  if (category === "ceiling" || subtype === "ceiling") return 12;
  if (category === "skirting" || subtype === "skirting") return 12;
  if (category.startsWith("floor_")) return 25;
  return 15;
}

function normalizeCoveringOpenings(rawOpenings, wallLenM, zFromM, zToM) {
  if (!Array.isArray(rawOpenings) || !rawOpenings.length) return [];
  const bandH = zToM - zFromM;
  if (bandH <= 0.01) return [];
  const items = [];
  for (let i = 0; i < rawOpenings.length; i++) {
    const op = rawOpenings[i];
    if (!op || typeof op !== "object") continue;
    const kind = String(op.kind || "door").toLowerCase() === "window" ? "window" : "door";
    const widthM = positiveNum(op.width_m, kind === "door" ? 0.9 : 1.2);
    const heightM = positiveNum(op.height_m, kind === "door" ? 2.1 : 1.2);
    const sillM = Math.max(0, finiteNum(op.sill_m, kind === "window" ? 0.9 : 0.0));
    const offsetM = finiteNum(op.offset_m, 0);
    const u0 = Math.max(0, offsetM);
    const u1 = Math.min(wallLenM, offsetM + widthM);
    const oz0 = Math.max(zFromM, sillM);
    const oz1 = Math.min(zToM, sillM + heightM);
    const v0 = oz0 - zFromM;
    const v1 = oz1 - zFromM;
    if (u1 - u0 < 0.02 || v1 - v0 < 0.02) continue;
    items.push({
      id: String(op.id || `cov_op_${i}`),
      kind,
      tag: String(op.tag || ""),
      u0,
      u1,
      v0,
      v1,
      widthM: u1 - u0,
      heightM: v1 - v0,
      sillM,
    });
  }
  return items;
}

function subtractOpeningRects(wallLenM, bandH, openings) {
  if (!openings.length) return [[0, wallLenM, 0, bandH]];
  const us = [0, wallLenM];
  for (const op of openings) {
    if (op.u0 > 1e-4 && op.u0 < wallLenM - 1e-4) us.push(op.u0);
    if (op.u1 > 1e-4 && op.u1 < wallLenM - 1e-4) us.push(op.u1);
  }
  us.sort((a, b) => a - b);
  const uniqU = [];
  for (const u of us) {
    if (!uniqU.length || u - uniqU[uniqU.length - 1] > 1e-4) uniqU.push(u);
  }

  const strips = [];
  for (let i = 0; i < uniqU.length - 1; i++) {
    const ua = uniqU[i];
    const ub = uniqU[i + 1];
    if (ub - ua < 0.01) continue;
    const midU = (ua + ub) / 2;
    const vCuts = openings
      .filter((op) => op.u0 <= midU && op.u1 >= midU)
      .map((op) => [op.v0, op.v1])
      .sort((a, b) => a[0] - b[0]);

    // Merge vertical cut intervals
    const mergedV = [];
    for (const [va, vb] of vCuts) {
      const prev = mergedV[mergedV.length - 1];
      if (prev && va <= prev[1] + 1e-4) prev[1] = Math.max(prev[1], vb);
      else mergedV.push([va, vb]);
    }

    let cursor = 0;
    const colRects = [];
    for (const [va, vb] of mergedV) {
      if (va - cursor > 0.01) colRects.push([ua, ub, cursor, Math.min(bandH, va)]);
      cursor = Math.max(cursor, vb);
    }
    if (bandH - cursor > 0.01) colRects.push([ua, ub, cursor, bandH]);
    strips.push(colRects);
  }

  // Merge horizontally adjacent rectangles sharing identical [v0, v1]
  const out = [];
  for (const colRects of strips) {
    for (const r of colRects) {
      const match = out.find(
        (prev) =>
          Math.abs(prev[1] - r[0]) <= 1e-4 &&
          Math.abs(prev[2] - r[2]) <= 1e-4 &&
          Math.abs(prev[3] - r[3]) <= 1e-4
      );
      if (match) match[1] = r[1];
      else out.push([...r]);
    }
  }
  return out;
}

function signedPolygonArea2d(poly) {
  if (!Array.isArray(poly) || poly.length < 3) return 0;
  let sum = 0;
  for (let i = 0; i < poly.length; i++) {
    const [x1, y1] = poly[i];
    const [x2, y2] = poly[(i + 1) % poly.length];
    sum += x1 * y2 - x2 * y1;
  }
  return sum / 2;
}

function normalizeElement(el, levelsInfo, roomFinishContext = null) {
  if (!el || typeof el !== "object") return null;
  const rawType = String(el.type || "").trim().toLowerCase();
  const rawKind = String(el.kind || "").trim().toLowerCase();
  const isCovering = rawType === "covering" || rawKind === "covering";
  const kind = isCovering ? "covering" : rawKind;
  const id = String(el.id || "");
  if (!id || !kind) return null;

  const discipline = isCovering ? "architectural" : normalizeDiscipline(el);
  const rawFi = explicitFiniteNum(el.floor_index);
  const floorIndex = rawFi !== null ? Math.trunc(rawFi) : levelsInfo.groundIndex;
  const levelObj = levelsInfo.getLevel(floorIndex);
  const floorName = String(levelObj?.name || `Level ${floorIndex}`);
  const baseElev = levelsInfo.floorElevationM(floorIndex);
  const floorH = levelsInfo.floorHeightM(floorIndex);
  const rawZOff = explicitFiniteNum(el.z_offset_m);
  const reviewed = el.reviewed !== false;
  const manualEdit = Boolean(el.manual_edit);
  const code = String(el.code || el.material_code || el.tag || "");
  const name = String(el.name || el.material_name || code || id);
  const room = String(el.room || el.room_name || "").trim();
  const adjacentRooms = Array.isArray(el.adjacent_rooms)
    ? el.adjacent_rooms.map((r) => String(r || "").trim()).filter(Boolean)
    : room
      ? [room]
      : [];
  const finishes = Array.isArray(el.room_finishes)
    ? el.room_finishes
    : Array.isArray(el.finishes)
      ? el.finishes
      : [];

  const common = {
    id,
    kind,
    isCovering,
    discipline,
    name,
    code,
    tag: String(el.tag || ""),
    floorIndex,
    floorName,
    baseElevM: baseElev,
    zOffsetM: rawZOff ?? 0,
    reviewed,
    manualEdit,
    concreteGrade: el.concrete_grade ? String(el.concrete_grade) : "",
    rebarCode: el.rebar_code ? String(el.rebar_code) : "",
    material: el.material ? String(el.material) : "",
    room,
    adjacentRooms,
    finishes,
    grossAreaM2: 0,
    openingsAreaM2: 0,
    netAreaM2: 0,
    volumeM3: 0,
    source: String(el.source || ""),
    sourceSheet: String(el.source_sheet || ""),
    siteStructure: Boolean(el.site_structure),
    building: String(el.building || "main").trim() || "main",
    excludeFromFit: Boolean(el.site_structure),
    raw: el,
  };

  if (isCovering) {
    const category = String(el.category || "").trim().toLowerCase();
    const subtype = inferCoveringSubtype(el, category);
    const materialCode = String(el.material_code || el.code || el.tag || "").trim();
    const materialName = String(el.material_name || el.name || materialCode || id).trim();
    const colorHex = resolveCoveringColor(category, subtype, el.color_hex);
    const room = String(el.room || el.room_name || "").trim();
    const roomId = String(el.room_id || "").trim();
    const face = String(el.face || "").trim();
    const thicknessMm = resolveCoveringThicknessMm(el, category, subtype);
    const thicknessM = Math.max(
      0.008,
      thicknessMm > 0 ? thicknessMm / 1000 : positiveNum(el.thickness_m, 0.008)
    );
    const roomCtx = roomFinishContext?.get(`${floorIndex}::${room.toLowerCase()}`) || null;

    const covBase = {
      ...common,
      code: materialCode || common.code,
      name: materialName || common.name,
      subtype,
      category: category || subtype,
      materialCode,
      materialName,
      colorHex,
      room,
      roomId,
      face,
      thicknessMm,
      thicknessM,
    };

    const p1 =
      parsePlanPoint2d(el.start_m) ||
      (explicitFiniteNum(el.x1_m) !== null ? [finiteNum(el.x1_m, 0), finiteNum(el.y1_m, 0)] : null);
    const p2 =
      parsePlanPoint2d(el.end_m) ||
      (explicitFiniteNum(el.x2_m) !== null ? [finiteNum(el.x2_m, 0), finiteNum(el.y2_m, 0)] : null);

    // Wall-face covering (wall_ceramic, wall_paint, wall_panel, skirting, wall_band)
    if (p1 && p2) {
      const [x1, y1] = p1;
      const [x2, y2] = p2;
      const dx = x2 - x1;
      const dz = y2 - y1;
      const spanLenM = Math.hypot(dx, dz);
      if (spanLenM < 1e-4) return null;
      const isSkirting = subtype === "skirting" || category === "skirting";
      const zFromM = explicitFiniteNum(el.z_from_m) ?? rawZOff ?? 0;
      const rawZTo = explicitFiniteNum(el.z_to_m);
      const zToM =
        rawZTo !== null && rawZTo > zFromM
          ? rawZTo
          : isSkirting
            ? zFromM + positiveNum(el.height_m, 0.12)
            : zFromM + positiveNum(el.height_m, floorH);
      const bandHeightM = Math.max(0.02, zToM - zFromM);
      const floorLift = isSkirting && roomCtx?.maxFloorTopM > 0 ? roomCtx.maxFloorTopM : 0;
      const renderZFrom = isSkirting ? Math.max(zFromM, floorLift) : zFromM;
      const y0 = baseElev + renderZFrom;
      const yTop = y0 + bandHeightM;
      const yawRad = Math.atan2(-dz, dx);

      const rawNorm = parsePlanPoint2d(el.normal_m);
      let unx = -dz / spanLenM;
      let unz = dx / spanLenM;
      if (rawNorm) {
        const nl = Math.hypot(rawNorm[0], rawNorm[1]);
        if (nl > 1e-5) {
          unx = rawNorm[0] / nl;
          unz = rawNorm[1] / nl;
        }
      }
      const explicitFaceOff = explicitFiniteNum(el.face_offset_m ?? el.normal_offset_m);
      const wallFront = roomCtx?.maxWallFrontM ?? 0;
      const backGap =
        explicitFaceOff !== null
          ? explicitFaceOff
          : isSkirting
            ? Math.max(0.012, wallFront + 0.006 - thicknessM)
            : 0.008;
      const centerOffsetM = backGap + thicknessM / 2;

      const openings = normalizeCoveringOpenings(el.openings, spanLenM, zFromM, zToM);
      const solidRects = subtractOpeningRects(spanLenM, bandHeightM, openings);
      const geomNetArea = solidRects.reduce((acc, [u0, u1, v0, v1]) => acc + (u1 - u0) * (v1 - v0), 0);

      const expArea = explicitFiniteNum(el.area_m2);
      const areaM2 = expArea !== null && expArea >= 0 ? expArea : round4(geomNetArea);
      const expLen = explicitFiniteNum(el.length_m);
      const netSkirtLen = solidRects.reduce((acc, [u0, u1]) => acc + (u1 - u0), 0);
      const lengthM =
        expLen !== null && expLen >= 0
          ? expLen
          : isSkirting
            ? round4(netSkirtLen)
            : round4(spanLenM);
      const expVol = explicitFiniteNum(el.volume_m3);
      const volumeM3 =
        expVol !== null && expVol > 0 ? expVol : round6(areaM2 * (thicknessMm / 1000));

      const ox1 = x1 + unx * centerOffsetM;
      const oz1 = y1 + unz * centerOffsetM;
      const ox2 = x2 + unx * centerOffsetM;
      const oz2 = y2 + unz * centerOffsetM;
      const halfT = thicknessM / 2;

      return {
        ...covBase,
        coveringShape: "wall_band",
        zOffsetM: zFromM,
        zFromM,
        zToM,
        x1,
        y1,
        x2,
        y2,
        spanLenM,
        bandHeightM,
        yawRad,
        normalM: [unx, unz],
        centerOffsetM,
        openings,
        solidRects,
        areaM2,
        grossAreaM2: areaM2,
        openingsAreaM2: 0,
        netAreaM2: areaM2,
        lengthM,
        volumeM3,
        y0,
        yTop,
        center: [(ox1 + ox2) / 2, (y0 + yTop) / 2, (oz1 + oz2) / 2],
        min: [Math.min(ox1, ox2) - halfT, y0, Math.min(oz1, oz2) - halfT],
        max: [Math.max(ox1, ox2) + halfT, yTop, Math.max(oz1, oz2) + halfT],
      };
    }

    // Horizontal polygon covering (floor, ceiling, waterproofing, or polygon skirting fallback)
    const polygonM = normalizePolygon(el.polygon_m);
    if (polygonM.length < 3) return null;
    const rawHoles = el.holes_m || el.holes;
    const holesM = Array.isArray(rawHoles)
      ? rawHoles.map(normalizePolygon).filter((h) => h.length >= 3)
      : [];

    const isCeiling = subtype === "ceiling" || category === "ceiling";
    const isWaterproofing = subtype === "waterproofing" || category === "waterproofing";
    const isSkirtingPoly = subtype === "skirting" || category === "skirting";
    const upturnM = isWaterproofing
      ? Math.max(0, finiteNum(el.upturn_m ?? el.waterproofing_upturn_m, 0))
      : 0;
    const wallFront = roomCtx?.maxWallFrontM ?? 0;
    const upturnInsetM = isWaterproofing && upturnM > 0 ? Math.max(0.016, wallFront + 0.005) : 0;

    let zFromM;
    let zToM;
    let y0;
    let yTop;
    if (isCeiling) {
      const lvlCeil = levelsInfo.getLevel(floorIndex).ceilingHeightM;
      zFromM = explicitFiniteNum(el.z_from_m) ?? rawZOff ?? (lvlCeil !== null ? lvlCeil : Math.max(2.2, floorH - 0.6));
      zToM = explicitFiniteNum(el.z_to_m) ?? round4(zFromM + thicknessM);
      yTop = baseElev + zFromM - 0.002;
      y0 = yTop - thicknessM;
    } else if (isSkirtingPoly) {
      zFromM = explicitFiniteNum(el.z_from_m) ?? rawZOff ?? 0;
      const rawZTo = explicitFiniteNum(el.z_to_m);
      zToM = rawZTo !== null && rawZTo > zFromM ? rawZTo : zFromM + positiveNum(el.height_m, 0.12);
      const floorLift = roomCtx?.maxFloorTopM > 0 ? roomCtx.maxFloorTopM : 0;
      y0 = baseElev + Math.max(zFromM, floorLift);
      yTop = y0 + Math.max(0.02, zToM - zFromM);
    } else {
      zFromM = explicitFiniteNum(el.z_from_m) ?? rawZOff ?? 0;
      zToM = explicitFiniteNum(el.z_to_m) ?? round4(zFromM + thicknessM);
      y0 = baseElev + zFromM + (isWaterproofing ? 0.001 : 0.003);
      yTop = isWaterproofing && upturnM > 0
        ? Math.max(y0 + thicknessM, baseElev + zFromM + upturnM)
        : y0 + thicknessM;
    }

    let minX = Infinity;
    let maxX = -Infinity;
    let minZ = Infinity;
    let maxZ = -Infinity;
    let sumX = 0;
    let sumZ = 0;
    for (const [px, py] of polygonM) {
      if (px < minX) minX = px;
      if (px > maxX) maxX = px;
      if (py < minZ) minZ = py;
      if (py > maxZ) maxZ = py;
      sumX += px;
      sumZ += py;
    }
    const cx = sumX / polygonM.length;
    const cz = sumZ / polygonM.length;
    const geomArea = Math.max(
      0,
      polygonArea2d(polygonM) - holesM.reduce((acc, h) => acc + polygonArea2d(h), 0)
    );
    const expArea = explicitFiniteNum(el.area_m2);
    const areaM2 = expArea !== null && expArea >= 0 ? expArea : round4(geomArea);
    const expLen = explicitFiniteNum(el.length_m);
    const lengthM = expLen !== null && expLen >= 0 ? expLen : 0;
    const expVol = explicitFiniteNum(el.volume_m3);
    const volumeM3 =
      expVol !== null && expVol > 0 ? expVol : round6(areaM2 * (thicknessMm / 1000));

    return {
      ...covBase,
      coveringShape: isSkirtingPoly ? "skirting_poly" : "polygon",
      zOffsetM: zFromM,
      zFromM,
      zToM,
      upturnM,
      upturnInsetM,
      polygonM,
      holesM,
      areaM2,
      grossAreaM2: areaM2,
      openingsAreaM2: 0,
      netAreaM2: areaM2,
      lengthM,
      volumeM3,
      y0,
      yTop,
      center: [cx, (y0 + yTop) / 2, cz],
      min: [minX, y0, minZ],
      max: [maxX, yTop, maxZ],
    };
  }

  // Vertical Z contract (ibk.bim_model.v1):
  //   y0 (bottom) = baseElev + z_offset_m, extruding UP by dz
  //   (height_m for wall/column, depth_m for beam/tie_beam/footing, thickness_m for slab).
  if (kind === "wall") {
    const x1 = finiteNum(el.x1_m, 0);
    const y1 = finiteNum(el.y1_m, 0);
    const x2 = finiteNum(el.x2_m, 0);
    const y2 = finiteNum(el.y2_m, 0);
    const dx = x2 - x1;
    const dz = y2 - y1;
    const lengthM = Math.hypot(dx, dz);
    if (lengthM < 1e-4) return null;
    const thicknessM = positiveNum(el.thickness_m, 0.15);
    const heightM = positiveNum(el.height_m, floorH);
    const zOffsetM = rawZOff ?? defaultZOffsetM("wall", { floorH });
    const y0 = baseElev + zOffsetM;
    const yTop = y0 + heightM;
    const yawRad = Math.atan2(-dz, dx);
    const openings = normalizeWallOpenings(el.openings, lengthM, heightM);
    const grossRaw = lengthM * heightM;
    const openingsRaw = openings.reduce((acc, op) => acc + op.widthM * op.heightM, 0);
    const netRaw = Math.max(0, grossRaw - openingsRaw);
    const grossAreaM2 = round4(grossRaw);
    const openingsAreaM2 = round4(openingsRaw);
    const netAreaM2 = round4(netRaw);
    const volumeM3 = round6(netRaw * thicknessM);
    const halfT = thicknessM / 2;
    return {
      ...common,
      zOffsetM,
      x1,
      y1,
      x2,
      y2,
      lengthM,
      thicknessM,
      heightM,
      grossAreaM2,
      openingsAreaM2,
      netAreaM2,
      volumeM3,
      y0,
      yTop,
      yawRad,
      openings,
      center: [(x1 + x2) / 2, (y0 + yTop) / 2, (y1 + y2) / 2],
      min: [Math.min(x1, x2) - halfT, y0, Math.min(y1, y2) - halfT],
      max: [Math.max(x1, x2) + halfT, yTop, Math.max(y1, y2) + halfT],
    };
  }

  if (kind === "column") {
    const x = finiteNum(el.x_m, 0);
    const y = finiteNum(el.y_m, 0);
    const widthM = positiveNum(el.width_m, 0.4);
    const depthM = positiveNum(el.depth_m, widthM);
    const heightM = positiveNum(el.height_m, floorH);
    const rotDeg = finiteNum(el.rotation_deg, 0);
    const zOffsetM = rawZOff ?? defaultZOffsetM("column", { floorH });
    const y0 = baseElev + zOffsetM;
    const yTop = y0 + heightM;
    const r = Math.hypot(widthM / 2, depthM / 2);
    return {
      ...common,
      zOffsetM,
      x,
      y,
      widthM,
      depthM,
      heightM,
      rotationDeg: rotDeg,
      volumeM3: round6(widthM * depthM * heightM),
      y0,
      yTop,
      center: [x, y0 + heightM / 2, y],
      min: [x - r, y0, y - r],
      max: [x + r, yTop, y + r],
    };
  }

  if (kind === "beam" || kind === "tie_beam") {
    const x1 = finiteNum(el.x1_m, 0);
    const y1 = finiteNum(el.y1_m, 0);
    const x2 = finiteNum(el.x2_m, 0);
    const y2 = finiteNum(el.y2_m, 0);
    const dx = x2 - x1;
    const dz = y2 - y1;
    const lengthM = Math.hypot(dx, dz);
    if (lengthM < 1e-4) return null;
    const widthM = positiveNum(el.width_m, kind === "tie_beam" ? 0.25 : 0.3);
    const depthM = positiveNum(el.depth_m, kind === "tie_beam" ? 0.4 : 0.5);
    const yawRad = Math.atan2(-dz, dx);
    const zOffsetM = rawZOff ?? defaultZOffsetM(kind, { floorH, depthM });
    const y0 = baseElev + zOffsetM;
    const yTop = y0 + depthM;
    const halfW = widthM / 2;
    return {
      ...common,
      zOffsetM,
      x1,
      y1,
      x2,
      y2,
      lengthM,
      widthM,
      depthM,
      volumeM3: round6(widthM * depthM * lengthM),
      y0,
      yTop,
      yawRad,
      center: [(x1 + x2) / 2, (y0 + yTop) / 2, (y1 + y2) / 2],
      min: [Math.min(x1, x2) - halfW, y0, Math.min(y1, y2) - halfW],
      max: [Math.max(x1, x2) + halfW, yTop, Math.max(y1, y2) + halfW],
    };
  }

  if (kind === "footing") {
    const x = finiteNum(el.x_m, 0);
    const y = finiteNum(el.y_m, 0);
    const widthM = positiveNum(el.width_m, 1.2);
    const lengthM = positiveNum(el.length_m, widthM);
    const depthM = positiveNum(el.depth_m, 0.45);
    const rotDeg = finiteNum(el.rotation_deg, 0);
    const zOffsetM = rawZOff ?? defaultZOffsetM("footing", { floorH, depthM });
    const y0 = baseElev + zOffsetM;
    const yTop = y0 + depthM;
    const r = Math.hypot(widthM / 2, lengthM / 2);
    return {
      ...common,
      zOffsetM,
      x,
      y,
      widthM,
      lengthM,
      depthM,
      rotationDeg: rotDeg,
      volumeM3: round6(widthM * lengthM * depthM),
      y0,
      yTop,
      center: [x, y0 + depthM / 2, y],
      min: [x - r, y0, y - r],
      max: [x + r, yTop, y + r],
    };
  }

  if (kind === "landscape") {
    const subtype = String(el.subtype || "lawn").trim().toLowerCase();
    const excludeFromFit = subtype !== "garden";
    const isSiteInfra = SITE_INFRA_SUBTYPES.has(subtype);
    const colorHex = String(el.color_hex || BIM_COLORS[subtype] || BIM_COLORS.lawn);
    if (subtype === "tree") {
      const x = finiteNum(el.x_m, 0);
      const y = finiteNum(el.y_m, 0);
      const radiusM = positiveNum(el.radius_m, 1.8);
      const heightM = positiveNum(el.height_m, 5.0);
      const zOffsetM = rawZOff ?? 0;
      const y0 = baseElev + zOffsetM;
      const yTop = y0 + heightM;
      return {
        ...common,
        subtype,
        isSiteInfra: false,
        colorHex,
        material: String(el.material || "Tree"),
        excludeFromFit,
        x,
        y,
        radiusM,
        heightM,
        zOffsetM,
        y0,
        yTop,
        center: [x, y0 + heightM / 2, y],
        min: [x - radiusM, y0, y - radiusM],
        max: [x + radiusM, yTop, y + radiusM],
      };
    }
    if (subtype === "hoop") {
      const x = finiteNum(el.x_m, 0);
      const y = finiteNum(el.y_m, 0);
      const heightM = positiveNum(el.height_m, 3.05);
      const rotationDeg = finiteNum(el.rotation_deg, 0);
      const zOffsetM = rawZOff ?? 0;
      const y0 = baseElev + zOffsetM;
      const yTop = y0 + heightM + 0.9;
      return {
        ...common,
        subtype,
        isSiteInfra: true,
        colorHex,
        material: String(el.material || "Basketball Hoop"),
        excludeFromFit: true,
        x,
        y,
        heightM,
        rotationDeg,
        zOffsetM,
        y0,
        yTop,
        center: [x, y0 + heightM / 2, y],
        min: [x - 1.2, y0, y - 1.2],
        max: [x + 1.2, yTop, y + 1.2],
      };
    }
    const zOffsetMDefault = rawZOff ?? 0;
    const polylineM = normalizePolyline(el.polyline_m, zOffsetMDefault);
    if (polylineM.length >= 2) {
      const widthM = positiveNum(el.width_m, subtype === "road_marking" ? 0.12 : subtype === "drainage" ? 0.35 : 0.18);
      const heightM = positiveNum(el.height_m ?? el.thickness_m, subtype === "road_marking" ? 0.015 : subtype === "drainage" ? 0.26 : 0.16);
      const grated = Boolean(el.grated);
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
      let totalLen = 0;
      let sumX = 0, sumZ = 0;
      for (let i = 0; i < polylineM.length; i++) {
        const [px, py, pz] = polylineM[i];
        const wy = baseElev + pz;
        if (px < minX) minX = px;
        if (px > maxX) maxX = px;
        if (wy < minY) minY = wy;
        if (wy + heightM > maxY) maxY = wy + heightM;
        if (py < minZ) minZ = py;
        if (py > maxZ) maxZ = py;
        sumX += px;
        sumZ += py;
        if (i > 0) {
          const [qx, qy, qz] = polylineM[i - 1];
          totalLen += Math.hypot(px - qx, py - qy, pz - qz);
        }
      }
      const areaRaw = totalLen * widthM;
      return {
        ...common,
        subtype,
        isSiteInfra,
        colorHex,
        material: String(el.material || subtype),
        excludeFromFit,
        polylineM,
        widthM,
        heightM,
        thicknessM: heightM,
        grated,
        lengthM: round4(totalLen),
        zOffsetM: zOffsetMDefault,
        grossAreaM2: round4(areaRaw),
        netAreaM2: round4(areaRaw),
        volumeM3: round6(areaRaw * heightM),
        y0: minY,
        yTop: maxY,
        center: [sumX / polylineM.length, (minY + maxY) / 2, sumZ / polylineM.length],
        min: [minX - widthM / 2, minY, minZ - widthM / 2],
        max: [maxX + widthM / 2, maxY, maxZ + widthM / 2],
      };
    }

    const polygon3dM = normalizePolygon3d(el.polygon_3d_m);
    const polygonM = polygon3dM.length >= 3
      ? polygon3dM.map(([x, y]) => [x, y])
      : normalizePolygon(el.polygon_m);
    if (polygonM.length < 3) return null;
    const thicknessM = positiveNum(el.thickness_m, 0.12);
    const zOffsetM = rawZOff ?? -thicknessM;
    let minX = Infinity, maxX = -Infinity, minZ = Infinity, maxZ = -Infinity, sumX = 0, sumZ = 0;
    let y0 = baseElev + zOffsetM;
    let yTop = y0 + thicknessM;
    if (polygon3dM.length >= 3) {
      let minTop = Infinity, maxTop = -Infinity;
      for (const [px, py, pz] of polygon3dM) {
        if (px < minX) minX = px;
        if (px > maxX) maxX = px;
        if (py < minZ) minZ = py;
        if (py > maxZ) maxZ = py;
        sumX += px;
        sumZ += py;
        const wy = baseElev + pz;
        if (wy < minTop) minTop = wy;
        if (wy > maxTop) maxTop = wy;
      }
      y0 = minTop - thicknessM;
      yTop = maxTop;
    } else {
      for (const [px, py] of polygonM) {
        if (px < minX) minX = px;
        if (px > maxX) maxX = px;
        if (py < minZ) minZ = py;
        if (py > maxZ) maxZ = py;
        sumX += px;
        sumZ += py;
      }
    }
    const areaRaw = polygonArea2d(polygonM);
    return {
      ...common,
      subtype,
      isSiteInfra,
      colorHex,
      material: String(el.material || subtype),
      excludeFromFit,
      polygonM,
      polygon3dM: polygon3dM.length >= 3 ? polygon3dM : null,
      thicknessM,
      zOffsetM,
      grossAreaM2: round4(areaRaw),
      netAreaM2: round4(areaRaw),
      volumeM3: round6(areaRaw * thicknessM),
      y0,
      yTop,
      center: [sumX / polygonM.length, (y0 + yTop) / 2, sumZ / polygonM.length],
      min: [minX, y0, minZ],
      max: [maxX, yTop, maxZ],
    };
  }

  if (kind === "roof") {
    const polygon3dM = normalizePolygon3d(el.polygon_3d_m);
    const polygonM = polygon3dM.length >= 3
      ? polygon3dM.map(([x, y]) => [x, y])
      : normalizePolygon(el.polygon_m);
    if (polygonM.length < 3) return null;
    const thicknessM = positiveNum(el.thickness_m, 0.15);
    const zOffsetM = rawZOff ?? floorH;
    const slopeDeg = Math.max(0, Math.min(60, finiteNum(el.slope_deg, 0)));
    const rawStyle = String(el.roof_style || (slopeDeg <= 0.5 ? "flat" : "hip")).trim().toLowerCase();
    const roofStyle = ["flat", "gable", "hip", "shed"].includes(rawStyle)
      ? rawStyle
      : slopeDeg <= 0.5
        ? "flat"
        : "hip";
    const rawAxis = String(el.ridge_axis || "auto").trim().toLowerCase();
    const ridgeAxis = ["auto", "x", "y"].includes(rawAxis) ? rawAxis : "auto";
    let minX = Infinity;
    let maxX = -Infinity;
    let minZ = Infinity;
    let maxZ = -Infinity;
    let sumX = 0;
    let sumZ = 0;
    for (const [px, py] of polygonM) {
      if (px < minX) minX = px;
      if (px > maxX) maxX = px;
      if (py < minZ) minZ = py;
      if (py > maxZ) maxZ = py;
      sumX += px;
      sumZ += py;
    }
    const cx = sumX / polygonM.length;
    const cz = sumZ / polygonM.length;
    const spanX = Math.max(0.1, maxX - minX);
    const spanZ = Math.max(0.1, maxZ - minZ);
    const shortSpan = Math.min(spanX, spanZ);
    const ridgeRiseM =
      slopeDeg > 0.5 && roofStyle !== "flat"
        ? (roofStyle === "shed" ? shortSpan : shortSpan * 0.5) * Math.tan((slopeDeg * Math.PI) / 180)
        : 0;
    let y0 = baseElev + zOffsetM;
    let yTop = y0 + thicknessM + ridgeRiseM;
    if (polygon3dM.length >= 3) {
      let minTop = Infinity;
      let maxTop = -Infinity;
      for (const [, , pz] of polygon3dM) {
        const wy = baseElev + pz;
        if (wy < minTop) minTop = wy;
        if (wy > maxTop) maxTop = wy;
      }
      y0 = minTop - thicknessM;
      yTop = maxTop;
    }
    const planArea = polygonArea2d(polygonM);
    const cosSlope = Math.max(0.5, Math.cos((slopeDeg * Math.PI) / 180));
    const grossAreaM2 = round4(planArea / cosSlope);
    const netAreaM2 = grossAreaM2;
    const volumeM3 = round6(grossAreaM2 * thicknessM);
    return {
      ...common,
      zOffsetM,
      polygonM,
      polygon3dM: polygon3dM.length >= 3 ? polygon3dM : null,
      thicknessM,
      slopeDeg,
      roofStyle,
      ridgeAxis,
      ridgeRiseM,
      material: String(el.material || "Metal Roof"),
      grossAreaM2,
      openingsAreaM2: 0,
      netAreaM2,
      volumeM3,
      y0,
      yTop,
      center: [cx, (y0 + yTop) / 2, cz],
      min: [minX, y0, minZ],
      max: [maxX, yTop, maxZ],
    };
  }

  if (kind === "slab") {
    const polygonM = normalizePolygon(el.polygon_m);
    if (polygonM.length < 3) return null;
    const rawHoles = el.holes_m || el.holes;
    const holesM = Array.isArray(rawHoles)
      ? rawHoles.map(normalizePolygon).filter((h) => h.length >= 3)
      : [];
    const thicknessM = positiveNum(el.thickness_m, 0.15);
    const zOffsetM = rawZOff ?? defaultZOffsetM("slab", { floorH, thicknessM });
    const y0 = baseElev + zOffsetM;
    const yTop = y0 + thicknessM;
    let minX = Infinity;
    let maxX = -Infinity;
    let minZ = Infinity;
    let maxZ = -Infinity;
    let sumX = 0;
    let sumZ = 0;
    for (const [px, py] of polygonM) {
      if (px < minX) minX = px;
      if (px > maxX) maxX = px;
      if (py < minZ) minZ = py;
      if (py > maxZ) maxZ = py;
      sumX += px;
      sumZ += py;
    }
    const cx = sumX / polygonM.length;
    const cz = sumZ / polygonM.length;
    const slabAreaRaw = polygonArea2d(polygonM);
    const holesAreaRaw = holesM.reduce((acc, h) => acc + polygonArea2d(h), 0);
    const netAreaRaw = Math.max(0, slabAreaRaw - holesAreaRaw);
    const grossAreaM2 = round4(slabAreaRaw);
    const openingsAreaM2 = round4(holesAreaRaw);
    const netAreaM2 = round4(netAreaRaw);
    const volumeM3 = round6(netAreaRaw * thicknessM);
    return {
      ...common,
      zOffsetM,
      polygonM,
      holesM,
      thicknessM,
      grossAreaM2,
      openingsAreaM2,
      netAreaM2,
      volumeM3,
      y0,
      yTop,
      center: [cx, (y0 + yTop) / 2, cz],
      min: [minX, y0, minZ],
      max: [maxX, yTop, maxZ],
    };
  }

  if (kind === "stair") {
    const x = finiteNum(el.x_m, 0);
    const y = finiteNum(el.y_m, 0);
    const widthM = positiveNum(el.width_m, 1.2);
    const runM = positiveNum(el.run_m, 3.0);
    const riseM = positiveNum(el.rise_m, floorH);
    const risersDefault = Math.max(2, Math.round(riseM / 0.175));
    const risers = Math.max(2, Math.round(positiveNum(el.risers, risersDefault)));
    const treadM = positiveNum(el.tread_m, 0.28);
    const riserM = positiveNum(el.riser_m, riseM / risers);
    const waistThicknessM = positiveNum(el.waist_thickness_m, 0.15);
    const landingDepthM = positiveNum(el.landing_depth_m, widthM);
    const rotationDeg = finiteNum(el.rotation_deg, 0);
    const zOffsetM = rawZOff ?? 0;

    let flights = [];
    if (Array.isArray(el.flights) && el.flights.length > 0) {
      flights = el.flights
        .filter((f) => f && typeof f === "object")
        .map((f) => {
          const x1 = finiteNum(f.x1_m, x);
          const y1 = finiteNum(f.y1_m, y);
          const z1 = finiteNum(f.z1_m, zOffsetM);
          const x2 = finiteNum(f.x2_m, x1 + runM);
          const y2 = finiteNum(f.y2_m, y1);
          const z2 = finiteNum(f.z2_m, z1 + riseM);
          const fw = positiveNum(f.width_m, widthM);
          const fRise = Math.abs(z2 - z1);
          const fRisers = Math.max(1, Math.round(positiveNum(f.risers, Math.max(2, Math.round((fRise || riseM) / 0.175)))));
          const fRun = Math.hypot(x2 - x1, y2 - y1);
          return {
            x1_m: x1,
            y1_m: y1,
            z1_m: z1,
            x2_m: x2,
            y2_m: y2,
            z2_m: z2,
            width_m: fw,
            risers: fRisers,
            tread_m: positiveNum(f.tread_m, fRun > 0.05 ? fRun / fRisers : treadM),
            riser_m: positiveNum(f.riser_m, fRise > 0.01 ? fRise / fRisers : riserM),
          };
        })
        .filter((f) => Math.hypot(f.x2_m - f.x1_m, f.y2_m - f.y1_m) > 0.05 || Math.abs(f.z2_m - f.z1_m) > 0.05);
    }
    if (!flights.length) {
      const rad = (rotationDeg * Math.PI) / 180;
      flights = [
        {
          x1_m: x,
          y1_m: y,
          z1_m: zOffsetM,
          x2_m: x + Math.cos(rad) * runM,
          y2_m: y + Math.sin(rad) * runM,
          z2_m: zOffsetM + riseM,
          width_m: widthM,
          risers,
          tread_m: treadM,
          riser_m: riserM,
        },
      ];
    }

    const landings = [];
    if (Array.isArray(el.landings)) {
      for (const lnd of el.landings) {
        if (!lnd || typeof lnd !== "object") continue;
        const poly = normalizePolygon(lnd.polygon_m);
        if (poly.length < 3) continue;
        landings.push({
          polygon_m: poly,
          z_m: finiteNum(lnd.z_m, zOffsetM),
          thickness_m: positiveNum(lnd.thickness_m, waistThicknessM),
        });
      }
    }

    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
    let totalFlightArea = 0;
    let totalFlightVol = 0;
    let totalRisers = 0;
    for (const f of flights) {
      const dx = f.x2_m - f.x1_m;
      const dy = f.y2_m - f.y1_m;
      const fRun = Math.hypot(dx, dy);
      const fRise = Math.abs(f.z2_m - f.z1_m);
      const hw = f.width_m / 2;
      const nx = fRun > 1e-4 ? (-dy / fRun) * hw : 0;
      const ny = fRun > 1e-4 ? (dx / fRun) * hw : hw;
      const corners = [
        [f.x1_m + nx, f.y1_m + ny],
        [f.x1_m - nx, f.y1_m - ny],
        [f.x2_m + nx, f.y2_m + ny],
        [f.x2_m - nx, f.y2_m - ny],
      ];
      for (const [cxp, cyp] of corners) {
        if (cxp < minX) minX = cxp;
        if (cxp > maxX) maxX = cxp;
        if (cyp < minZ) minZ = cyp;
        if (cyp > maxZ) maxZ = cyp;
      }
      const fy0 = baseElev + Math.min(f.z1_m, f.z2_m);
      const fy1 = baseElev + Math.max(f.z1_m, f.z2_m);
      if (fy0 < minY) minY = fy0;
      if (fy1 > maxY) maxY = fy1;
      const slopeLen = Math.hypot(fRun, fRise);
      totalFlightArea += fRun * f.width_m;
      totalFlightVol += slopeLen * f.width_m * waistThicknessM + (f.risers * (f.tread_m * f.riser_m * 0.5) * f.width_m);
      totalRisers += f.risers;
    }

    let totalLandingArea = 0;
    let totalLandingVol = 0;
    for (const lnd of landings) {
      for (const [px, py] of lnd.polygon_m) {
        if (px < minX) minX = px;
        if (px > maxX) maxX = px;
        if (py < minZ) minZ = py;
        if (py > maxZ) maxZ = py;
      }
      const lyTop = baseElev + lnd.z_m;
      const lyBot = lyTop - lnd.thickness_m;
      if (lyBot < minY) minY = lyBot;
      if (lyTop > maxY) maxY = lyTop;
      const lArea = polygonArea2d(lnd.polygon_m);
      totalLandingArea += lArea;
      totalLandingVol += lArea * lnd.thickness_m;
    }

    if (!Number.isFinite(minX)) {
      minX = x - widthM / 2; maxX = x + widthM / 2;
      minY = baseElev + zOffsetM; maxY = minY + riseM;
      minZ = y - runM / 2; maxZ = y + runM / 2;
    }

    const grossAreaM2 = round4(totalFlightArea + totalLandingArea);
    const volumeM3 = round6(totalFlightVol + totalLandingVol);

    return {
      ...common,
      zOffsetM,
      x,
      y,
      widthM,
      runM,
      riseM,
      risers: totalRisers || risers,
      treadM,
      riserM,
      waistThicknessM,
      landingDepthM,
      rotationDeg,
      flights,
      landings,
      grossAreaM2,
      openingsAreaM2: 0,
      netAreaM2: grossAreaM2,
      volumeM3,
      y0: minY,
      yTop: maxY,
      center: [(minX + maxX) / 2, (minY + maxY) / 2, (minZ + maxZ) / 2],
      min: [minX, minY, minZ],
      max: [maxX, maxY, maxZ],
    };
  }

  return null;
}

function toSetOrNull(val) {
  if (!val) return null;
  if (val instanceof Set) return val;
  if (Array.isArray(val)) return new Set(val);
  return null;
}

/**
 * Build pure 3D BIM scene descriptor from bim_model.json.
 */
export function buildBimSceneData(
  bimModel = null,
  { visibleFloors = null, visibleDisciplines = null, showGrids = true, showFinishes = undefined } = {}
) {
  const levelsInfo = resolveBimLevels(bimModel);
  const floorSet = toSetOrNull(visibleFloors);
  const discSet = toSetOrNull(visibleDisciplines);

  const rawElements = Array.isArray(bimModel?.elements) ? bimModel.elements : [];
  const allElements = [];
  const elements = [];
  const byId = new Map();

  const counts = {
    total: 0,
    architectural: 0,
    structural: 0,
    coverings: 0,
    unreviewed: 0,
    walls: 0,
    openings: 0,
    columns: 0,
    beams: 0,
    tieBeams: 0,
    footings: 0,
    slabs: 0,
    stairs: 0,
    siteStructures: 0,
    grids: 0,
  };

  const roomFinishContext = new Map();
  for (const raw of rawElements) {
    if (!raw || typeof raw !== "object") continue;
    const rt = String(raw.type || "").toLowerCase();
    const rk = String(raw.kind || "").toLowerCase();
    if (rt !== "covering" && rk !== "covering") continue;
    const roomKey = String(raw.room || raw.room_name || "").trim().toLowerCase();
    if (!roomKey) continue;
    const rawFi = explicitFiniteNum(raw.floor_index);
    const fi = rawFi !== null ? Math.trunc(rawFi) : levelsInfo.groundIndex;
    const key = `${fi}::${roomKey}`;
    let ctx = roomFinishContext.get(key);
    if (!ctx) {
      ctx = { maxFloorTopM: 0, maxWallFrontM: 0 };
      roomFinishContext.set(key, ctx);
    }
    const cat = String(raw.category || "").trim().toLowerCase();
    const sub = inferCoveringSubtype(raw, cat);
    const thickMm = resolveCoveringThicknessMm(raw, cat, sub);
    const thickM = Math.max(0.008, thickMm > 0 ? thickMm / 1000 : positiveNum(raw.thickness_m, 0.008));
    if (sub === "floor" || cat.startsWith("floor_")) {
      const zFrom = explicitFiniteNum(raw.z_from_m) ?? explicitFiniteNum(raw.z_offset_m) ?? 0;
      ctx.maxFloorTopM = Math.max(ctx.maxFloorTopM, zFrom + 0.003 + thickM);
    } else if (
      sub === "wall_band" ||
      (cat.startsWith("wall_") && sub !== "skirting" && cat !== "skirting")
    ) {
      const backGap = explicitFiniteNum(raw.face_offset_m ?? raw.normal_offset_m) ?? 0.008;
      ctx.maxWallFrontM = Math.max(ctx.maxWallFrontM, backGap + thickM);
    }
  }

  for (const raw of rawElements) {
    const desc = normalizeElement(raw, levelsInfo, roomFinishContext);
    if (!desc) continue;
    allElements.push(desc);
    byId.set(desc.id, desc);

    counts.total++;
    if (desc.isCovering) {
      counts.coverings++;
    } else if (desc.discipline === "structural") {
      counts.structural++;
    } else {
      counts.architectural++;
    }
    if (!desc.reviewed && !desc.isCovering) counts.unreviewed++;
    if (desc.kind === "wall") {
      counts.walls++;
      counts.openings += desc.openings.length;
    } else if (desc.kind === "column") counts.columns++;
    else if (desc.kind === "beam") counts.beams++;
    else if (desc.kind === "tie_beam") counts.tieBeams++;
    else if (desc.kind === "footing") counts.footings++;
    else if (desc.kind === "slab") counts.slabs++;
    else if (desc.kind === "stair") counts.stairs++;
    if (desc.siteStructure) counts.siteStructures++;

    const floorOk = !floorSet || floorSet.has(desc.floorIndex);
    let discOk;
    if (desc.isCovering) {
      if (showFinishes !== undefined) {
        discOk = Boolean(showFinishes);
      } else if (discSet) {
        discOk = discSet.has("finishes") || discSet.has("architectural");
      } else {
        discOk = true;
      }
    } else {
      discOk = !discSet || discSet.has(desc.discipline);
    }
    desc.visible = floorOk && discOk;
    if (desc.visible) elements.push(desc);
  }

  // Compute geometry bounds before normalizing grids (used as fallback grid extents)
  let minX = Infinity;
  let minY = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let maxZ = -Infinity;
  let hasGeometry = false;
  const expand = (pt) => {
    hasGeometry = true;
    if (pt[0] < minX) minX = pt[0];
    if (pt[1] < minY) minY = pt[1];
    if (pt[2] < minZ) minZ = pt[2];
    if (pt[0] > maxX) maxX = pt[0];
    if (pt[1] > maxY) maxY = pt[1];
    if (pt[2] > maxZ) maxZ = pt[2];
  };
  for (const el of allElements) {
    if (el.siteStructure) continue;
    if (el.kind === "landscape" && el.excludeFromFit) continue;
    expand(el.min);
    expand(el.max);
  }

  const rawGrids = Array.isArray(bimModel?.grids) ? bimModel.grids : [];
  const groundY = levelsInfo.floorElevationM(levelsInfo.groundIndex) - 0.015;
  const grids = [];
  for (let i = 0; i < rawGrids.length; i++) {
    const g = rawGrids[i];
    if (!g || typeof g !== "object") continue;
    const rawAxis = String(g.axis || "x").toLowerCase();
    const axis = rawAxis === "y" || rawAxis === "h" ? "y" : "x";
    const coordM = finiteNum(g.coord_m, 0);
    const defaultMin = axis === "x" ? (hasGeometry ? minZ - 2 : -2) : (hasGeometry ? minX - 2 : -2);
    const defaultMax = axis === "x" ? (hasGeometry ? maxZ + 2 : 16) : (hasGeometry ? maxX + 2 : 16);
    let minM = finiteNum(g.min_m, defaultMin);
    let maxM = finiteNum(g.max_m, defaultMax);
    if (maxM <= minM) {
      minM = Math.min(minM, maxM) - 1;
      maxM = Math.max(minM, maxM) + 1;
    }
    const start = axis === "x" ? [coordM, groundY, minM] : [minM, groundY, coordM];
    const end = axis === "x" ? [coordM, groundY, maxM] : [maxM, groundY, coordM];
    grids.push({
      id: String(g.id || `grid_${i}`),
      label: String(g.label || ""),
      axis,
      coordM,
      minM,
      maxM,
      start,
      end,
      visible: Boolean(showGrids),
    });
    if (!hasGeometry) {
      expand(start);
      expand(end);
    }
  }
  counts.grids = grids.length;

  if (!hasGeometry) {
    minX = 0;
    minY = 0;
    minZ = 0;
    maxX = 20;
    maxY = Math.max(4, levelsInfo.roofElevationM());
    maxZ = 14;
  } else {
    minX -= 1.5;
    minY = Math.min(minY - 0.5, levelsInfo.floorElevationM(levelsInfo.groundIndex) - 0.5);
    minZ -= 1.5;
    maxX += 1.5;
    maxY = Math.max(maxY + 1.0, levelsInfo.roofElevationM() + 1.0);
    maxZ += 1.5;
  }

  const center = [(minX + maxX) / 2, (minY + maxY) / 2, (minZ + maxZ) / 2];
  const radius = Math.hypot(maxX - minX, maxY - minY, maxZ - minZ) / 2;

  return {
    __isBimSceneData: true,
    levels: levelsInfo,
    elements,
    allElements,
    byId,
    grids,
    counts,
    bounds: {
      min: [minX, minY, minZ],
      max: [maxX, maxY, maxZ],
      center,
      radius,
      hasGeometry,
    },
  };
}

/**
 * Returns legend items for the active BIM color mode ("discipline" | "storey" | "finish" | "status").
 */
export function getBimColorLegend(colorMode = "discipline", bimSceneData = null) {
  const mode = String(colorMode || "discipline").toLowerCase();
  const sceneData = bimSceneData
    ? (bimSceneData.__isBimSceneData ? bimSceneData : buildBimSceneData(bimSceneData))
    : null;
  const els = Array.isArray(sceneData?.elements) ? sceneData.elements : [];

  if (mode === "storey") {
    const countsByFloor = new Map();
    for (const el of els) {
      countsByFloor.set(el.floorIndex, (countsByFloor.get(el.floorIndex) || 0) + 1);
    }
    const levels = sceneData?.levels?.levels || [];
    const seen = new Set();
    const out = [];
    for (const lvl of levels) {
      seen.add(lvl.index);
      out.push({
        label: lvl.name,
        color: storeyColorForIndex(lvl.index),
        count: countsByFloor.get(lvl.index) || 0,
      });
    }
    for (const [fi, count] of countsByFloor.entries()) {
      if (seen.has(fi)) continue;
      out.push({
        label: `Level ${fi}`,
        color: storeyColorForIndex(fi),
        count,
      });
    }
    if (!out.length) {
      out.push({ label: "Level 1", color: storeyColorForIndex(0), count: 0 });
    }
    return out;
  }

  if (mode === "finish") {
    if (!els.length) {
      return [
        { label: "Plaster / Masonry", color: "#e7e0d4" },
        { label: "Concrete", color: "#94a3b8" },
        { label: "Ceramic / Tile", color: "#d6c7b2" },
        { label: "Unassigned", color: FINISH_UNASSIGNED_COLOR },
      ];
    }
    const grouped = new Map();
    for (const el of els) {
      const { label, color } = classifyElementFinish(el);
      const key = label.toLowerCase();
      let entry = grouped.get(key);
      if (!entry) {
        entry = { label, color, count: 0 };
        grouped.set(key, entry);
      }
      entry.count++;
    }
    return Array.from(grouped.values()).sort((a, b) => {
      if (a.label === "Unassigned" && b.label !== "Unassigned") return 1;
      if (b.label === "Unassigned" && a.label !== "Unassigned") return -1;
      return b.count - a.count || a.label.localeCompare(b.label);
    });
  }

  if (mode === "status") {
    if (!els.length) {
      return [
        { label: "Reviewed", color: BIM_STATUS_COLORS.reviewed, count: 0 },
        { label: "Manual Edit", color: BIM_STATUS_COLORS.manual, count: 0 },
        { label: "Unreviewed Proposal", color: BIM_STATUS_COLORS.proposal, count: 0 },
      ];
    }
    let reviewed = 0;
    let manual = 0;
    let proposal = 0;
    for (const el of els) {
      const st = resolveStatusEntry(el);
      if (st.key === "proposal") proposal++;
      else if (st.key === "manual") manual++;
      else reviewed++;
    }
    const out = [
      { label: "Reviewed", color: BIM_STATUS_COLORS.reviewed, count: reviewed },
      { label: "Manual Edit", color: BIM_STATUS_COLORS.manual, count: manual },
      { label: "Unreviewed Proposal", color: BIM_STATUS_COLORS.proposal, count: proposal },
    ];
    return out.filter((item) => item.count > 0 || item.label === "Reviewed" || item.label === "Unreviewed Proposal");
  }

  // Default: "discipline"
  if (!els.length) {
    return [
      { label: "Arch Walls", color: BIM_COLORS.wall },
      { label: "Arch Slabs", color: BIM_COLORS.slabArch },
      { label: "Roofs", color: BIM_COLORS.roof },
      { label: "Columns", color: BIM_COLORS.column },
      { label: "Beams", color: BIM_COLORS.beam },
      { label: "Struct Slabs", color: BIM_COLORS.slabStruct },
      { label: "Footings", color: BIM_COLORS.footing },
    ];
  }
  const buckets = [
    { key: "wall", label: "Arch Walls", color: BIM_COLORS.wall, count: 0 },
    { key: "slabArch", label: "Arch Slabs", color: BIM_COLORS.slabArch, count: 0 },
    { key: "stair", label: "Stairs", color: BIM_COLORS.stair, count: 0 },
    { key: "roof", label: "Roofs", color: BIM_COLORS.roof, count: 0 },
    { key: "landscape", label: "Landscape", color: BIM_COLORS.lawn, count: 0 },
    { key: "covering", label: "Finishes / Coverings", color: COVERING_CATEGORY_COLORS.floor_wood_vinyl, count: 0 },
    { key: "column", label: "Columns", color: BIM_COLORS.column, count: 0 },
    { key: "beam", label: "Beams", color: BIM_COLORS.beam, count: 0 },
    { key: "tie_beam", label: "Tie Beams", color: BIM_COLORS.tie_beam, count: 0 },
    { key: "slabStruct", label: "Struct Slabs", color: BIM_COLORS.slabStruct, count: 0 },
    { key: "footing", label: "Footings", color: BIM_COLORS.footing, count: 0 },
  ];
  const byKey = new Map(buckets.map((b) => [b.key, b]));
  for (const el of els) {
    if (el.isCovering) byKey.get("covering").count++;
    else if (el.kind === "wall") byKey.get("wall").count++;
    else if (el.kind === "slab") byKey.get(el.discipline === "structural" ? "slabStruct" : "slabArch").count++;
    else if (el.kind === "stair") byKey.get("stair").count++;
    else if (el.kind === "roof") byKey.get("roof").count++;
    else if (el.kind === "landscape") byKey.get("landscape").count++;
    else if (byKey.has(el.kind)) byKey.get(el.kind).count++;
  }
  return buckets
    .filter((b) => b.count > 0)
    .map(({ label, color, count }) => ({ label, color, count }));
}

/**
 * Compute PATCH payload for dragging a BIM element by a world-space Three.js delta
 * [dxM, dyM, dzM] where +X = plan x_m, +Y = z_offset_m (up), +Z = plan y_m.
 */
export function computeBimElementDragPatch(elOrDesc, deltaWorld, { floorHeightM = 3.5 } = {}) {
  if (!elOrDesc || !Array.isArray(deltaWorld) || deltaWorld.length < 3) return null;
  const el = elOrDesc.raw ? elOrDesc.raw : elOrDesc;
  const dx = finiteNum(deltaWorld[0], 0);
  const dyUp = finiteNum(deltaWorld[1], 0);
  const dzPlanY = finiteNum(deltaWorld[2], 0);
  const kind = String(el.kind || elOrDesc.kind || "").toLowerCase();
  const baseZOff =
    explicitFiniteNum(elOrDesc.zOffsetM) ??
    explicitFiniteNum(el.z_offset_m) ??
    defaultZOffsetM(kind, {
      floorH: floorHeightM,
      depthM: positiveNum(el.depth_m, kind === "tie_beam" ? 0.4 : kind === "footing" ? 0.45 : 0.5),
      thicknessM: positiveNum(el.thickness_m, 0.15),
    });
  const nextZOff = round4(baseZOff + dyUp);

  if (kind === "column" || kind === "footing" || kind === "stair") {
    return {
      x_m: round4(finiteNum(el.x_m, 0) + dx),
      y_m: round4(finiteNum(el.y_m, 0) + dzPlanY),
      z_offset_m: nextZOff,
      manual_edit: true,
    };
  }
  if (kind === "wall" || kind === "beam" || kind === "tie_beam") {
    return {
      x1_m: round4(finiteNum(el.x1_m, 0) + dx),
      y1_m: round4(finiteNum(el.y1_m, 0) + dzPlanY),
      x2_m: round4(finiteNum(el.x2_m, 0) + dx),
      y2_m: round4(finiteNum(el.y2_m, 0) + dzPlanY),
      z_offset_m: nextZOff,
      manual_edit: true,
    };
  }
  if ((kind === "slab" || kind === "roof") && Array.isArray(el.polygon_m)) {
    return {
      polygon_m: el.polygon_m.map((pt) => {
        const px = Array.isArray(pt) ? finiteNum(pt[0], 0) : finiteNum(pt?.x, 0);
        const py = Array.isArray(pt) ? finiteNum(pt[1], 0) : finiteNum(pt?.y, 0);
        return [round4(px + dx), round4(py + dzPlanY)];
      }),
      z_offset_m: nextZOff,
      manual_edit: true,
    };
  }
  return { z_offset_m: nextZOff, manual_edit: true };
}

// ── Three.js Geometry Builders ───────────────────────────────────────────────

const _UNIT_BOX_CORNERS = [
  [-0.5, -0.5, -0.5],
  [0.5, -0.5, -0.5],
  [0.5, 0.5, -0.5],
  [-0.5, 0.5, -0.5],
  [-0.5, -0.5, 0.5],
  [0.5, -0.5, 0.5],
  [0.5, 0.5, 0.5],
  [-0.5, 0.5, 0.5],
];
const _UNIT_BOX_EDGE_PAIRS = [
  [0, 1], [1, 2], [2, 3], [3, 0],
  [4, 5], [5, 6], [6, 7], [7, 4],
  [0, 4], [1, 5], [2, 6], [3, 7],
];

// Render-only coplanar clearances (meters) preventing WebGL Z-fighting between
// overlapping architectural/structural BIM solids without altering takeoff quantities.
export const BIM_ZFIGHT_CLEARANCE = {
  structSlabDropY: 0.014,
  beamTopInset: 0.018,
  beamSideInset: 0.008,
  colProudPad: 0.006,
  colTopInset: 0.004,
  wallBaseLift: 0.003,
  wallTopInset: 0.005,
  wallThickInset: 0.002,
  siteRampLift: 0.004,
};

function makeBimMat(
  color,
  {
    opacity = 1,
    wireframe = false,
    doubleSide = false,
    selected = false,
    vertexColors = false,
    polygonOffsetFactor = 0,
    polygonOffsetUnits = 0,
  } = {},
  cache = null
) {
  const clamped = Math.max(0.05, Math.min(1, opacity));
  const transparent = clamped < 0.995;
  const pof = Number(polygonOffsetFactor) || 0;
  const pou = Number(polygonOffsetUnits) || 0;
  const usePolyOffset = pof !== 0 || pou !== 0;
  const key = cache
    ? `${color}|${clamped.toFixed(3)}|${wireframe ? 1 : 0}|${doubleSide ? 1 : 0}|${selected ? 1 : 0}|${vertexColors ? 1 : 0}|${pof}|${pou}`
    : null;
  if (cache && cache.has(key)) return cache.get(key);
  const mat = new THREE.MeshLambertMaterial({
    color: new THREE.Color(color),
    vertexColors: Boolean(vertexColors),
    transparent,
    opacity: clamped,
    depthWrite: !transparent,
    wireframe: Boolean(wireframe),
    side: doubleSide || transparent ? THREE.DoubleSide : THREE.FrontSide,
    emissive: selected ? new THREE.Color(BIM_COLORS.selectedEmissive) : new THREE.Color(0x000000),
    emissiveIntensity: selected ? 0.35 : 0,
    polygonOffset: usePolyOffset,
    polygonOffsetFactor: pof,
    polygonOffsetUnits: pou,
  });
  if (cache) cache.set(key, mat);
  return mat;
}

function makeLineMat(color, opacity = 0.65, cache = null) {
  const key = cache ? `line|${color}|${opacity.toFixed(3)}` : null;
  if (cache && cache.has(key)) return cache.get(key);
  const mat = new THREE.LineBasicMaterial({
    color: new THREE.Color(color),
    transparent: opacity < 1,
    opacity,
  });
  if (cache) cache.set(key, mat);
  return mat;
}

function makePickUserData(el) {
  return {
    bimPick: true,
    bimId: el.id,
    kind: el.kind,
    discipline: el.discipline,
    code: el.code || el.tag || "",
    floorIndex: el.floorIndex,
    floorName: el.floorName,
    reviewed: el.reviewed,
    ...(el.siteStructure ? { siteStructure: true, building: el.building, excludeFromFit: true } : {}),
  };
}

function resolveEdgeStyle(el, { colorMode, isXrayMode, isGhosted, ghostOthersId, isHighlighted }) {
  if (isHighlighted) {
    return { edgeColor: BIM_COLORS.selectedEmissive, edgeOpacity: 0.85 };
  }
  if (isGhosted) {
    if (ghostOthersId && !isXrayMode) {
      return { edgeColor: "#64748b", edgeOpacity: 0.22 };
    }
    return { edgeColor: BIM_COLORS.shadedEdge, edgeOpacity: 0.38 };
  }
  if (colorMode === "status" && !el.reviewed) {
    return { edgeColor: BIM_COLORS.proposalEdge, edgeOpacity: 0.65 };
  }
  return { edgeColor: BIM_COLORS.shadedEdge, edgeOpacity: 0.35 };
}

function addOutline(mesh, geo, color, opacity = 0.65, matCache = null) {
  const edgeGeo = new THREE.EdgesGeometry(geo, 28);
  edgeGeo.computeBoundingBox();
  edgeGeo.computeBoundingSphere();
  const edges = new THREE.LineSegments(edgeGeo, makeLineMat(color, opacity, matCache));
  edges.userData.excludeFromPick = true;
  edges.userData.isBimEdge = true;
  edges.frustumCulled = true;
  mesh.add(edges);
}

function computeInstancedBoxTransform(el) {
  const pos = new THREE.Vector3();
  const quat = new THREE.Quaternion();
  const scale = new THREE.Vector3(1, 1, 1);
  const yAxis = new THREE.Vector3(0, 1, 0);

  if (el.kind === "wall") {
    const h = Math.max(0.05, el.heightM - BIM_ZFIGHT_CLEARANCE.wallBaseLift - BIM_ZFIGHT_CLEARANCE.wallTopInset);
    const t = Math.max(0.03, el.thicknessM - BIM_ZFIGHT_CLEARANCE.wallThickInset);
    pos.set((el.x1 + el.x2) / 2, el.y0 + BIM_ZFIGHT_CLEARANCE.wallBaseLift + h / 2, (el.y1 + el.y2) / 2);
    quat.setFromAxisAngle(yAxis, el.yawRad || 0);
    scale.set(el.lengthM, h, t);
  } else if (el.kind === "column") {
    const h = Math.max(0.05, el.heightM - BIM_ZFIGHT_CLEARANCE.colTopInset);
    const w = el.widthM + BIM_ZFIGHT_CLEARANCE.colProudPad;
    const d = el.depthM + BIM_ZFIGHT_CLEARANCE.colProudPad;
    pos.set(el.center[0], el.y0 + h / 2, el.center[2]);
    if (el.rotationDeg) quat.setFromAxisAngle(yAxis, (-el.rotationDeg * Math.PI) / 180);
    scale.set(w, h, d);
  } else if (el.kind === "beam" || el.kind === "tie_beam") {
    const d = Math.max(0.04, el.depthM - BIM_ZFIGHT_CLEARANCE.beamTopInset);
    const w = Math.max(0.04, el.widthM - BIM_ZFIGHT_CLEARANCE.beamSideInset);
    const len = Math.max(0.05, el.lengthM - BIM_ZFIGHT_CLEARANCE.beamSideInset);
    pos.set(el.center[0], el.y0 + d / 2, el.center[2]);
    quat.setFromAxisAngle(yAxis, el.yawRad || 0);
    scale.set(len, d, w);
  } else if (el.kind === "footing") {
    pos.set(el.center[0], el.center[1], el.center[2]);
    if (el.rotationDeg) quat.setFromAxisAngle(yAxis, (-el.rotationDeg * Math.PI) / 180);
    scale.set(el.widthM, el.depthM, el.lengthM);
  }
  const mat4 = new THREE.Matrix4();
  mat4.compose(pos, quat, scale);
  return mat4;
}

function buildMergedBoxEdges(matrices, color, opacity, matCache) {
  const count = matrices.length;
  const positions = new Float32Array(count * 12 * 2 * 3);
  const corner = new THREE.Vector3();
  const worldCorners = Array.from({ length: 8 }, () => new THREE.Vector3());
  let ptr = 0;

  for (let i = 0; i < count; i++) {
    const m = matrices[i];
    for (let c = 0; c < 8; c++) {
      const [cx, cy, cz] = _UNIT_BOX_CORNERS[c];
      corner.set(cx, cy, cz).applyMatrix4(m);
      worldCorners[c].copy(corner);
    }
    for (let e = 0; e < 12; e++) {
      const [a, b] = _UNIT_BOX_EDGE_PAIRS[e];
      const pa = worldCorners[a];
      const pb = worldCorners[b];
      positions[ptr++] = pa.x;
      positions[ptr++] = pa.y;
      positions[ptr++] = pa.z;
      positions[ptr++] = pb.x;
      positions[ptr++] = pb.y;
      positions[ptr++] = pb.z;
    }
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geo.computeBoundingBox();
  geo.computeBoundingSphere();
  const lines = new THREE.LineSegments(geo, makeLineMat(color, opacity, matCache));
  lines.userData.excludeFromPick = true;
  lines.userData.isBimEdge = true;
  lines.frustumCulled = true;
  return lines;
}

function extractEdgePositions(worldGeo) {
  const edgeGeo = new THREE.EdgesGeometry(worldGeo, 28);
  const arr = edgeGeo.attributes.position ? new Float32Array(edgeGeo.attributes.position.array) : null;
  edgeGeo.dispose();
  return arr;
}

function buildMergedEdgeSegmentsFromArrays(arrays, color, opacity, matCache) {
  let totalLen = 0;
  for (const a of arrays) totalLen += a.length;
  const positions = new Float32Array(totalLen);
  let offset = 0;
  for (const a of arrays) {
    positions.set(a, offset);
    offset += a.length;
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geo.computeBoundingBox();
  geo.computeBoundingSphere();
  const lines = new THREE.LineSegments(geo, makeLineMat(color, opacity, matCache));
  lines.userData.excludeFromPick = true;
  lines.userData.isBimEdge = true;
  lines.frustumCulled = true;
  return lines;
}

function mergeColoredGeometries(entries) {
  const prepared = [];
  const pickRanges = [];
  let totalVerts = 0;
  let triCursor = 0;

  for (const entry of entries) {
    const rawGeo = entry.geo;
    if (!rawGeo || !rawGeo.attributes?.position) continue;
    const g = rawGeo.index ? rawGeo.toNonIndexed() : rawGeo;
    if (g !== rawGeo) rawGeo.dispose();
    if (!g.attributes.normal) g.computeVertexNormals();
    const vCount = g.attributes.position.count;
    if (vCount < 3) {
      g.dispose();
      continue;
    }
    const triCount = Math.floor(vCount / 3);
    pickRanges.push({
      startTri: triCursor,
      endTri: triCursor + triCount - 1,
      meta: entry.meta,
    });
    triCursor += triCount;
    totalVerts += vCount;
    prepared.push({ geo: g, colorHex: entry.colorHex, vCount });
  }

  if (totalVerts === 0) return null;

  const positions = new Float32Array(totalVerts * 3);
  const normals = new Float32Array(totalVerts * 3);
  const colors = new Float32Array(totalVerts * 3);
  const tmpColor = new THREE.Color();
  let vOffset = 0;

  for (const item of prepared) {
    const posArr = item.geo.attributes.position.array;
    const normArr = item.geo.attributes.normal.array;
    const floatOffset = vOffset * 3;
    positions.set(posArr, floatOffset);
    normals.set(normArr, floatOffset);
    tmpColor.set(item.colorHex);
    for (let i = 0; i < item.vCount; i++) {
      const idx = floatOffset + i * 3;
      colors[idx] = tmpColor.r;
      colors[idx + 1] = tmpColor.g;
      colors[idx + 2] = tmpColor.b;
    }
    vOffset += item.vCount;
    item.geo.dispose();
  }

  const mergedGeo = new THREE.BufferGeometry();
  mergedGeo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  mergedGeo.setAttribute("normal", new THREE.BufferAttribute(normals, 3));
  mergedGeo.setAttribute("color", new THREE.BufferAttribute(colors, 3));
  mergedGeo.computeBoundingBox();
  mergedGeo.computeBoundingSphere();
  return { geometry: mergedGeo, pickRanges };
}

function buildWallExtrudeGeometry(el) {
  const floorNotches = [];
  const interiorHoles = [];
  for (const op of el.openings) {
    if (op.v0 <= 0.015 && op.v1 < el.heightM - 0.01) {
      floorNotches.push(op);
    } else {
      interiorHoles.push(op);
    }
  }

  const shape = new THREE.Shape();
  shape.moveTo(0, 0);
  for (const notch of floorNotches) {
    shape.lineTo(notch.u0, 0);
    shape.lineTo(notch.u0, notch.v1);
    shape.lineTo(notch.u1, notch.v1);
    shape.lineTo(notch.u1, 0);
  }
  shape.lineTo(el.lengthM, 0);
  shape.lineTo(el.lengthM, el.heightM);
  shape.lineTo(0, el.heightM);
  shape.closePath();

  for (const op of interiorHoles) {
    const v0 = Math.max(0.015, op.v0);
    const v1 = Math.min(el.heightM - 0.015, op.v1);
    if (v1 - v0 < 0.05) continue;
    const hole = new THREE.Path();
    hole.moveTo(op.u0, v0);
    hole.lineTo(op.u1, v0);
    hole.lineTo(op.u1, v1);
    hole.lineTo(op.u0, v1);
    hole.closePath();
    shape.holes.push(hole);
  }

  const wallGeo = new THREE.ExtrudeGeometry(shape, {
    depth: el.thicknessM,
    bevelEnabled: false,
    curveSegments: 1,
  });
  wallGeo.translate(0, 0, -el.thicknessM / 2);
  return wallGeo;
}

function buildSlabExtrudeGeometry(el) {
  const cx = el.center[0];
  const cz = el.center[2];
  const shape = new THREE.Shape();
  el.polygonM.forEach(([px, py], i) => {
    // rotateX(-PI/2) maps local (sx, sy, sz) -> world (sx, +sz, -sy),
    // so setting sy = -(py - cz) maps world Z accurately to +py.
    const lx = px - cx;
    const ly = -(py - cz);
    if (i === 0) shape.moveTo(lx, ly);
    else shape.lineTo(lx, ly);
  });
  shape.closePath();

  if (Array.isArray(el.holesM)) {
    for (const holeRing of el.holesM) {
      if (!Array.isArray(holeRing) || holeRing.length < 3) continue;
      const hole = new THREE.Path();
      holeRing.forEach(([px, py], i) => {
        const lx = px - cx;
        const ly = -(py - cz);
        if (i === 0) hole.moveTo(lx, ly);
        else hole.lineTo(lx, ly);
      });
      hole.closePath();
      shape.holes.push(hole);
    }
  }

  const geo = new THREE.ExtrudeGeometry(shape, {
    depth: el.thicknessM,
    bevelEnabled: false,
    curveSegments: 1,
  });
  geo.rotateX(-Math.PI / 2);
  return geo;
}

/**
 * Builds stepped concrete/steel geometry for a `stair` element in local space
 * centered at `(el.center[0], el.y0, el.center[2])` (so placing mesh at that
 * position aligns it in world coordinates).
 *
 * Includes stepped treads/risers + sloped waist soffit for each flight, plus
 * flat landing slabs extruded from `[z_m - thickness_m, z_m]`.
 */
export function buildStairGeometry(el) {
  const cx = el.center[0];
  const cy = el.y0;
  const cz = el.center[2];
  const baseElev = Number.isFinite(el.baseElevM) ? el.baseElevM : 0;
  const waistT = Math.max(0.08, el.waistThicknessM || 0.15);

  const pos = [];
  const norm = [];
  const pushGeo = (rawGeo) => {
    const g = rawGeo.index ? rawGeo.toNonIndexed() : rawGeo;
    if (g !== rawGeo) rawGeo.dispose();
    if (!g.attributes.normal) g.computeVertexNormals();
    const pa = g.attributes.position.array;
    const na = g.attributes.normal.array;
    for (let i = 0; i < pa.length; i++) {
      pos.push(pa[i]);
      norm.push(na[i]);
    }
    g.dispose();
  };

  // Stepped flights (profile extruded along flight width)
  for (const f of el.flights || []) {
    const dx = f.x2_m - f.x1_m;
    const dz = f.y2_m - f.y1_m;
    const run = Math.hypot(dx, dz);
    const zBot = Math.min(f.z1_m, f.z2_m);
    const zTop = Math.max(f.z1_m, f.z2_m);
    const rise = zTop - zBot;
    if (run < 0.05 && rise < 0.05) continue;

    const steps = Math.max(1, Math.min(60, Math.round(f.risers || 12)));
    const tread = run / steps;
    const riser = rise / steps;
    const fw = Math.max(0.3, f.width_m || el.widthM || 1.2);
    const ascending = f.z2_m >= f.z1_m;

    // 2D side profile in (u along flight, v vertical from flight bottom)
    const shape = new THREE.Shape();
    shape.moveTo(0, 0);
    for (let s = 0; s < steps; s++) {
      const u0 = s * tread;
      const u1 = (s + 1) * tread;
      const v1 = (s + 1) * riser;
      shape.lineTo(u0, v1);
      shape.lineTo(u1, v1);
    }
    // Close underside with waist thickness sloped back to start
    const dropV = Math.min(rise, Math.max(waistT, waistT * Math.hypot(run, rise) / Math.max(0.1, run)));
    shape.lineTo(run, Math.max(0, rise - dropV));
    shape.lineTo(0, -waistT * 0.6);
    shape.closePath();

    const fGeo = new THREE.ExtrudeGeometry(shape, {
      depth: fw,
      bevelEnabled: false,
      curveSegments: 1,
    });
    fGeo.translate(0, 0, -fw / 2);

    const startX = ascending ? f.x1_m : f.x2_m;
    const startZ = ascending ? f.y1_m : f.y2_m;
    const startY = baseElev + zBot;
    const dirX = ascending ? dx : -dx;
    const dirZ = ascending ? dz : -dz;
    const yaw = Math.atan2(-dirZ, dirX);

    const m4 = new THREE.Matrix4().compose(
      new THREE.Vector3(startX - cx, startY - cy, startZ - cz),
      new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), yaw),
      new THREE.Vector3(1, 1, 1)
    );
    fGeo.applyMatrix4(m4);
    pushGeo(fGeo);
  }

  // Landings (polygon extruded downward from top z_m by thickness_m)
  for (const lnd of el.landings || []) {
    const poly = lnd.polygon_m;
    if (!Array.isArray(poly) || poly.length < 3) continue;
    const lt = Math.max(0.06, lnd.thickness_m || waistT);
    const lShape = new THREE.Shape();
    poly.forEach(([px, py], i) => {
      const lx = px - cx;
      const ly = -(py - cz);
      if (i === 0) lShape.moveTo(lx, ly);
      else lShape.lineTo(lx, ly);
    });
    lShape.closePath();
    const lGeo = new THREE.ExtrudeGeometry(lShape, {
      depth: lt,
      bevelEnabled: false,
      curveSegments: 1,
    });
    lGeo.rotateX(-Math.PI / 2);
    const lY0 = baseElev + lnd.z_m - lt;
    lGeo.translate(0, lY0 - cy, 0);
    pushGeo(lGeo);
  }

  const merged = new THREE.BufferGeometry();
  merged.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  merged.setAttribute("normal", new THREE.Float32BufferAttribute(norm, 3));
  merged.computeBoundingBox();
  merged.computeBoundingSphere();
  return merged;
}

function buildSlopedPolygonGeometry(el) {
  const pts3 = el.polygon3dM;
  if (!Array.isArray(pts3) || pts3.length < 3) {
    return buildSlabExtrudeGeometry(el);
  }
  const cx = el.center[0];
  const cz = el.center[2];
  const baseY = el.baseElevM || 0;
  const yRef = el.y0 || 0;
  const t = Math.max(0.02, el.thicknessM || 0.12);

  // Local 3D top and bottom vertices (origin at [cx, yRef, cz])
  const topVerts = pts3.map(([px, py, pzOff]) => [px - cx, (baseY + pzOff) - yRef, py - cz]);
  const botVerts = topVerts.map(([vx, vy, vz]) => [vx, vy - t, vz]);

  // Triangulate top face in 2D XZ projection
  const contour2d = topVerts.map(([vx, , vz]) => new THREE.Vector2(vx, vz));
  const faces = THREE.ShapeUtils.triangulateShape(contour2d, []);

  const pos = [];
  const pushTri = (a, b, c) => {
    pos.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]);
  };

  for (const [i0, i1, i2] of faces) {
    // Top face (+Y normal)
    pushTri(topVerts[i0], topVerts[i2], topVerts[i1]);
    // Bottom face (-Y normal)
    pushTri(botVerts[i0], botVerts[i1], botVerts[i2]);
  }
  // Vertical side skirts
  const n = topVerts.length;
  for (let i = 0; i < n; i++) {
    const j = (i + 1) % n;
    pushTri(botVerts[i], botVerts[j], topVerts[j]);
    pushTri(botVerts[i], topVerts[j], topVerts[i]);
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  geo.computeVertexNormals();
  geo.computeBoundingBox();
  geo.computeBoundingSphere();
  return geo;
}

function appendBoxStripSegment(pos, p0, p1, halfW, h) {
  const dx = p1[0] - p0[0];
  const dz = p1[2] - p0[2];
  const len = Math.hypot(dx, dz);
  if (len < 1e-4) return;
  const nx = (-dz / len) * halfW;
  const nz = (dx / len) * halfW;

  const b0L = [p0[0] + nx, p0[1], p0[2] + nz];
  const b0R = [p0[0] - nx, p0[1], p0[2] - nz];
  const b1L = [p1[0] + nx, p1[1], p1[2] + nz];
  const b1R = [p1[0] - nx, p1[1], p1[2] - nz];

  const t0L = [b0L[0], b0L[1] + h, b0L[2]];
  const t0R = [b0R[0], b0R[1] + h, b0R[2]];
  const t1L = [b1L[0], b1L[1] + h, b1L[2]];
  const t1R = [b1R[0], b1R[1] + h, b1R[2]];

  const quad = (a, b, c, d) => {
    pos.push(
      a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2],
      a[0], a[1], a[2], c[0], c[1], c[2], d[0], d[1], d[2]
    );
  };
  // Top, bottom, left, right, start cap, end cap
  quad(t0L, t1L, t1R, t0R);
  quad(b0R, b1R, b1L, b0L);
  quad(b0L, b1L, t1L, t0L);
  quad(b1R, b0R, t0R, t1R);
  quad(b0R, b0L, t0L, t0R);
  quad(b1L, b1R, t1R, t1L);
}

function buildPolylineStripGeometry(el) {
  const pts = el.polylineM;
  const pos = [];
  if (Array.isArray(pts) && pts.length >= 2) {
    const baseY = el.baseElevM || 0;
    const halfW = Math.max(0.02, (el.widthM || 0.16) * 0.5);
    const h = Math.max(0.01, el.heightM || el.thicknessM || 0.15);
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = [pts[i][0], baseY + pts[i][2], pts[i][1]];
      const p1 = [pts[i + 1][0], baseY + pts[i + 1][2], pts[i + 1][1]];
      appendBoxStripSegment(pos, p0, p1, halfW, h);
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  geo.computeVertexNormals();
  geo.computeBoundingBox();
  geo.computeBoundingSphere();
  return geo;
}

function buildDrainageChannelGeometries(el) {
  // Returns { channelPos: number[], gratePos: number[] } in world coordinates
  const pts = el.polylineM;
  const channelPos = [];
  const gratePos = [];
  if (!Array.isArray(pts) || pts.length < 2) return { channelPos, gratePos };
  const baseY = el.baseElevM || 0;
  const totalW = Math.max(0.24, el.widthM || 0.36);
  const wallT = Math.min(0.08, totalW * 0.22);
  const h = Math.max(0.14, el.heightM || 0.26);
  const wallOff = totalW * 0.5 - wallT * 0.5;

  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = [pts[i][0], baseY + pts[i][2], pts[i][1]];
    const p1 = [pts[i + 1][0], baseY + pts[i + 1][2], pts[i + 1][1]];
    const dx = p1[0] - p0[0];
    const dz = p1[2] - p0[2];
    const len = Math.hypot(dx, dz);
    if (len < 1e-4) continue;
    const nx = -dz / len;
    const nz = dx / len;
    // Trench bottom slab
    appendBoxStripSegment(channelPos, p0, p1, totalW * 0.5, 0.05);
    // Left & right precast U-ditch sidewalls
    appendBoxStripSegment(
      channelPos,
      [p0[0] + nx * wallOff, p0[1], p0[2] + nz * wallOff],
      [p1[0] + nx * wallOff, p1[1], p1[2] + nz * wallOff],
      wallT * 0.5,
      h
    );
    appendBoxStripSegment(
      channelPos,
      [p0[0] - nx * wallOff, p0[1], p0[2] - nz * wallOff],
      [p1[0] - nx * wallOff, p1[1], p1[2] - nz * wallOff],
      wallT * 0.5,
      h
    );
    // Metallic grate bars (+ GRILL BESI) when grated
    if (el.grated) {
      const nBars = Math.max(2, Math.floor(len / 0.28));
      const innerHalf = totalW * 0.5 - wallT * 0.4;
      for (let bi = 0; bi <= nBars; bi++) {
        const t = bi / nBars;
        const bx = p0[0] + dx * t;
        const by = p0[1] + (p1[1] - p0[1]) * t + h - 0.025;
        const bz = p0[2] + dz * t;
        appendBoxStripSegment(
          gratePos,
          [bx - nx * innerHalf, by, bz - nz * innerHalf],
          [bx + nx * innerHalf, by, bz + nz * innerHalf],
          0.025,
          0.03
        );
      }
    }
  }
  return { channelPos, gratePos };
}

function buildBasketballHoopGroup(el, matCache) {
  const grp = new THREE.Group();
  grp.name = `bimLandscape_${el.id}`;
  const h = Math.max(2.4, el.heightM || 3.05);
  const poleMat = makeBimMat(BIM_COLORS.hoop, { opacity: 1.0 }, matCache);
  const boardMat = makeBimMat("#f8fafc", { opacity: 1.0 }, matCache);
  const rimMat = makeBimMat("#ea580c", { opacity: 1.0 }, matCache);

  const pole = new THREE.Mesh(new THREE.BoxGeometry(0.14, h + 0.45, 0.14), poleMat);
  pole.position.set(0, (h + 0.45) * 0.5, 0);
  const arm = new THREE.Mesh(new THREE.BoxGeometry(0.85, 0.12, 0.12), poleMat);
  arm.position.set(0.42, h + 0.25, 0);
  const board = new THREE.Mesh(new THREE.BoxGeometry(0.06, 1.05, 1.8), boardMat);
  board.position.set(0.86, h + 0.35, 0);
  const rim = new THREE.Mesh(new THREE.BoxGeometry(0.48, 0.05, 0.48), rimMat);
  rim.position.set(1.12, h, 0);

  const ud = { ...makePickUserData(el), excludeFromFit: true, bimLandscape: true, bimSiteInfra: true };
  for (const m of [pole, arm, board, rim]) {
    m.userData = ud;
    grp.add(m);
  }
  grp.position.set(el.x, el.y0, el.y);
  grp.rotation.y = ((el.rotationDeg || 0) * Math.PI) / 180;
  grp.userData = ud;
  return grp;
}

function buildRoofGeometry(el) {
  if (Array.isArray(el.polygon3dM) && el.polygon3dM.length >= 3) {
    return buildSlopedPolygonGeometry(el);
  }
  if (!(el.slopeDeg > 0.5) || el.roofStyle === "flat") {
    return buildSlabExtrudeGeometry(el);
  }
  const cx = el.center[0];
  const cz = el.center[2];
  const x0 = el.min[0] - cx;
  const x1 = el.max[0] - cx;
  const z0 = el.min[2] - cz;
  const z1 = el.max[2] - cz;
  const spanX = x1 - x0;
  const spanZ = z1 - z0;
  const t = Math.max(0.06, el.thicknessM || 0.12);
  const rise = Math.max(0.05, el.ridgeRiseM || 0.5);
  const yBot = 0;
  const yEave = t;
  const yPeak = t + rise;

  const pos = [];
  const tri = (a, b, c) => {
    pos.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]);
  };
  const quad = (a, b, c, d) => {
    tri(a, b, c);
    tri(a, c, d);
  };

  // Bottom soffit face (normal -Y)
  quad([x0, yBot, z0], [x1, yBot, z0], [x1, yBot, z1], [x0, yBot, z1]);
  // Perimeter fascia walls (0 -> t)
  quad([x0, yBot, z0], [x0, yEave, z0], [x1, yEave, z0], [x1, yBot, z0]);
  quad([x1, yBot, z0], [x1, yEave, z0], [x1, yEave, z1], [x1, yBot, z1]);
  quad([x1, yBot, z1], [x1, yEave, z1], [x0, yEave, z1], [x0, yBot, z1]);
  quad([x0, yBot, z1], [x0, yEave, z1], [x0, yEave, z0], [x0, yBot, z0]);

  const alongX = el.ridgeAxis === "y" ? false : el.ridgeAxis === "x" ? true : spanX >= spanZ;
  if (el.roofStyle === "shed") {
    if (alongX) {
      // High along z0, low along z1
      const nw = [x0, yPeak, z0], ne = [x1, yPeak, z0], se = [x1, yEave, z1], sw = [x0, yEave, z1];
      quad(nw, sw, se, ne);
      quad([x0, yEave, z0], nw, ne, [x1, yEave, z0]);
      tri([x0, yEave, z0], [x0, yEave, z1], nw);
      tri([x1, yEave, z0], ne, [x1, yEave, z1]);
    } else {
      // High along x1 (meeting main roof), low along x0 (outer edge)
      const nw = [x0, yEave, z0], ne = [x1, yPeak, z0], se = [x1, yPeak, z1], sw = [x0, yEave, z1];
      quad(nw, sw, se, ne);
      quad([x1, yEave, z0], ne, se, [x1, yEave, z1]);
      tri([x0, yEave, z0], ne, [x1, yEave, z0]);
      tri([x0, yEave, z1], [x1, yEave, z1], se);
    }
  } else {
    const shortSpan = Math.min(spanX, spanZ);
    const longSpan = Math.max(spanX, spanZ);
    const hip = el.roofStyle === "hip" ? Math.min(shortSpan * 0.45, longSpan * 0.25) : 0;
    if (alongX) {
      const zMid = (z0 + z1) / 2;
      const r0 = [x0 + hip, yPeak, zMid];
      const r1 = [x1 - hip, yPeak, zMid];
      const nw = [x0, yEave, z0], ne = [x1, yEave, z0], se = [x1, yEave, z1], sw = [x0, yEave, z1];
      quad(nw, r0, r1, ne);
      quad(se, r1, r0, sw);
      tri(nw, sw, r0);
      tri(se, ne, r1);
    } else {
      const xMid = (x0 + x1) / 2;
      const r0 = [xMid, yPeak, z0 + hip];
      const r1 = [xMid, yPeak, z1 - hip];
      const nw = [x0, yEave, z0], ne = [x1, yEave, z0], se = [x1, yEave, z1], sw = [x0, yEave, z1];
      quad(nw, sw, r1, r0);
      quad(se, ne, r0, r1);
      tri(nw, r0, ne);
      tri(se, r1, sw);
    }
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  geo.computeVertexNormals();
  return geo;
}

function buildCoveringPolygonGeometry(el) {
  const cx = el.center[0];
  const cz = el.center[2];
  const shape = new THREE.Shape();
  el.polygonM.forEach(([px, py], i) => {
    const lx = px - cx;
    const ly = -(py - cz);
    if (i === 0) shape.moveTo(lx, ly);
    else shape.lineTo(lx, ly);
  });
  shape.closePath();

  for (const holeRing of el.holesM || []) {
    if (holeRing.length < 3) continue;
    const hole = new THREE.Path();
    holeRing.forEach(([px, py], i) => {
      const lx = px - cx;
      const ly = -(py - cz);
      if (i === 0) hole.moveTo(lx, ly);
      else hole.lineTo(lx, ly);
    });
    hole.closePath();
    shape.holes.push(hole);
  }

  const geo = new THREE.ExtrudeGeometry(shape, {
    depth: el.thicknessM,
    bevelEnabled: false,
    curveSegments: 1,
  });
  geo.rotateX(-Math.PI / 2);
  return geo;
}

/**
 * Builds a wall Group at (x1, y0, y1) rotated along (x1,y1)->(x2,y2),
 * with genuine rectangular cutouts (notched bottom for floor-level doors,
 * THREE.Shape holes for windows/elevated openings), door frames/leaves,
 * and semi-transparent window glazing.
 */
function buildWallGroup(el, { effOpacity, surfaceColor, edgeColor, edgeOpacity, wireframe, selected, isGhosted, matCache }) {
  const grp = new THREE.Group();
  grp.name = `bimWall_${el.id}`;
  grp.position.set(el.x1, el.y0, el.y1);
  grp.rotation.y = el.yawRad;
  grp.userData = makePickUserData(el);

  const pickUD = makePickUserData(el);
  const wallGeo = buildWallExtrudeGeometry(el);

  const wallMat = makeBimMat(
    surfaceColor || BIM_COLORS.wall,
    {
      opacity: effOpacity,
      wireframe,
      selected,
    },
    matCache
  );
  const wallMesh = new THREE.Mesh(wallGeo, wallMat);
  wallMesh.userData = { ...pickUD, subPart: "wallBody" };
  addOutline(wallMesh, wallGeo, edgeColor, edgeOpacity, matCache);
  grp.add(wallMesh);

  // Build door leaves/frames and window frames/glazing inside each opening
  const frameDepth = el.thicknessM + 0.02;
  const frameThick = 0.045;
  const doorFrameColor = isGhosted ? desaturateHex(BIM_COLORS.doorFrame) : BIM_COLORS.doorFrame;
  const doorLeafColor = isGhosted ? desaturateHex(BIM_COLORS.doorLeaf) : BIM_COLORS.doorLeaf;
  const winFrameColor = isGhosted ? desaturateHex(BIM_COLORS.windowFrame) : BIM_COLORS.windowFrame;

  for (const op of el.openings) {
    const opMidU = (op.u0 + op.u1) / 2;
    const opMidV = (op.v0 + op.v1) / 2;
    const opW = op.widthM;
    const opH = op.heightM;

    if (op.kind === "door") {
      const frameMat = makeBimMat(
        doorFrameColor,
        {
          opacity: effOpacity,
          wireframe,
          selected,
          roughness: 0.65,
        },
        matCache
      );
      // Left & right jambs + top header
      const leftJamb = new THREE.Mesh(new THREE.BoxGeometry(frameThick, opH, frameDepth), frameMat);
      leftJamb.position.set(op.u0 + frameThick / 2, opMidV, 0);
      leftJamb.userData = { ...pickUD, subPart: "doorFrame", openingId: op.id };

      const rightJamb = new THREE.Mesh(new THREE.BoxGeometry(frameThick, opH, frameDepth), frameMat);
      rightJamb.position.set(op.u1 - frameThick / 2, opMidV, 0);
      rightJamb.userData = { ...pickUD, subPart: "doorFrame", openingId: op.id };

      const header = new THREE.Mesh(new THREE.BoxGeometry(opW, frameThick, frameDepth), frameMat);
      header.position.set(opMidU, op.v1 - frameThick / 2, 0);
      header.userData = { ...pickUD, subPart: "doorFrame", openingId: op.id };

      // Door leaf (recessed panel inside frame)
      const leafW = Math.max(0.05, opW - frameThick * 2);
      const leafH = Math.max(0.05, opH - frameThick);
      const leafMat = makeBimMat(
        doorLeafColor,
        {
          opacity: effOpacity,
          wireframe,
          selected,
          roughness: 0.55,
        },
        matCache
      );
      const leafGeo = new THREE.BoxGeometry(leafW, leafH, 0.045);
      const leaf = new THREE.Mesh(leafGeo, leafMat);
      leaf.position.set(opMidU, op.v0 + leafH / 2, 0);
      leaf.userData = { ...pickUD, subPart: "doorLeaf", openingId: op.id };
      addOutline(leaf, leafGeo, doorFrameColor, isGhosted ? 0.25 : 0.4, matCache);

      grp.add(leftJamb, rightJamb, header, leaf);
    } else {
      // Window frame (sill, head, left/right mullions)
      const frameMat = makeBimMat(
        winFrameColor,
        {
          opacity: effOpacity,
          wireframe,
          selected,
          roughness: 0.4,
          metalness: 0.35,
        },
        matCache
      );
      const sill = new THREE.Mesh(new THREE.BoxGeometry(opW, frameThick, frameDepth), frameMat);
      sill.position.set(opMidU, op.v0 + frameThick / 2, 0);
      sill.userData = { ...pickUD, subPart: "windowFrame", openingId: op.id };

      const head = new THREE.Mesh(new THREE.BoxGeometry(opW, frameThick, frameDepth), frameMat);
      head.position.set(opMidU, op.v1 - frameThick / 2, 0);
      head.userData = { ...pickUD, subPart: "windowFrame", openingId: op.id };

      const leftM = new THREE.Mesh(new THREE.BoxGeometry(frameThick, opH, frameDepth), frameMat);
      leftM.position.set(op.u0 + frameThick / 2, opMidV, 0);
      leftM.userData = { ...pickUD, subPart: "windowFrame", openingId: op.id };

      const rightM = new THREE.Mesh(new THREE.BoxGeometry(frameThick, opH, frameDepth), frameMat);
      rightM.position.set(op.u1 - frameThick / 2, opMidV, 0);
      rightM.userData = { ...pickUD, subPart: "windowFrame", openingId: op.id };

      // Semi-transparent window glazing pane
      const glassW = Math.max(0.05, opW - frameThick * 2);
      const glassH = Math.max(0.05, opH - frameThick * 2);
      const glassMat = makeBimMat(
        BIM_COLORS.windowGlass,
        {
          opacity: Math.min(0.38, effOpacity * 0.55),
          wireframe,
          doubleSide: true,
          selected,
          roughness: 0.12,
          metalness: 0.2,
        },
        matCache
      );
      const glass = new THREE.Mesh(new THREE.BoxGeometry(glassW, glassH, 0.02), glassMat);
      glass.position.set(opMidU, opMidV, 0);
      glass.userData = { ...pickUD, subPart: "windowGlass", openingId: op.id };

      grp.add(sill, head, leftM, rightM, glass);
    }
  }

  return grp;
}

function buildColumnMesh(el, { effOpacity, surfaceColor, edgeColor, edgeOpacity, wireframe, selected, matCache }) {
  const w = el.widthM + BIM_ZFIGHT_CLEARANCE.colProudPad;
  const d = el.depthM + BIM_ZFIGHT_CLEARANCE.colProudPad;
  const h = Math.max(0.05, el.heightM - BIM_ZFIGHT_CLEARANCE.colTopInset);
  const geo = new THREE.BoxGeometry(w, h, d);
  const mat = makeBimMat(
    surfaceColor || BIM_COLORS.column,
    {
      opacity: effOpacity,
      wireframe,
      selected,
      roughness: 0.65,
      metalness: 0.1,
      polygonOffsetFactor: 0.5,
      polygonOffsetUnits: 1,
    },
    matCache
  );
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = `bimColumn_${el.id}`;
  mesh.position.set(el.center[0], el.y0 + h / 2, el.center[2]);
  if (el.rotationDeg) mesh.rotation.y = (-el.rotationDeg * Math.PI) / 180;
  mesh.userData = makePickUserData(el);
  addOutline(mesh, geo, edgeColor, edgeOpacity, matCache);
  return mesh;
}

function buildBeamMesh(el, { effOpacity, surfaceColor, edgeColor, edgeOpacity, wireframe, selected, matCache }) {
  const len = Math.max(0.05, el.lengthM - BIM_ZFIGHT_CLEARANCE.beamSideInset);
  const d = Math.max(0.04, el.depthM - BIM_ZFIGHT_CLEARANCE.beamTopInset);
  const w = Math.max(0.04, el.widthM - BIM_ZFIGHT_CLEARANCE.beamSideInset);
  const geo = new THREE.BoxGeometry(len, d, w);
  const fallbackColor = el.kind === "tie_beam" ? BIM_COLORS.tie_beam : BIM_COLORS.beam;
  const mat = makeBimMat(
    surfaceColor || fallbackColor,
    {
      opacity: effOpacity,
      wireframe,
      selected,
      roughness: 0.62,
      metalness: 0.12,
      polygonOffsetFactor: 1.5,
      polygonOffsetUnits: 2,
    },
    matCache
  );
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = `bimBeam_${el.id}`;
  mesh.position.set(el.center[0], el.y0 + d / 2, el.center[2]);
  mesh.rotation.y = el.yawRad;
  mesh.userData = makePickUserData(el);
  addOutline(mesh, geo, edgeColor, edgeOpacity, matCache);
  return mesh;
}

function buildFootingMesh(el, { effOpacity, surfaceColor, edgeColor, edgeOpacity, wireframe, selected, matCache }) {
  const geo = new THREE.BoxGeometry(el.widthM, el.depthM, el.lengthM);
  const mat = makeBimMat(
    surfaceColor || BIM_COLORS.footing,
    {
      opacity: effOpacity,
      wireframe,
      selected,
      roughness: 0.78,
      metalness: 0.05,
    },
    matCache
  );
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = `bimFooting_${el.id}`;
  mesh.position.set(el.center[0], el.center[1], el.center[2]);
  if (el.rotationDeg) mesh.rotation.y = (-el.rotationDeg * Math.PI) / 180;
  mesh.userData = makePickUserData(el);
  addOutline(mesh, geo, edgeColor, edgeOpacity, matCache);
  return mesh;
}

function buildRoofMesh(el, { effOpacity, surfaceColor, edgeColor, edgeOpacity, wireframe, selected, matCache }) {
  const cx = el.center[0];
  const cz = el.center[2];
  const geo = buildRoofGeometry(el);
  const mat = makeBimMat(
    surfaceColor || BIM_COLORS.roof,
    { opacity: effOpacity, wireframe, doubleSide: true, selected },
    matCache
  );
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = `bimRoof_${el.id}`;
  mesh.position.set(cx, el.y0, cz);
  mesh.userData = makePickUserData(el);
  addOutline(mesh, geo, edgeColor || BIM_COLORS.roofEdge, edgeOpacity, matCache);
  return mesh;
}

function buildSlabMesh(el, { effOpacity, surfaceColor, edgeColor, edgeOpacity, wireframe, selected, matCache, slabRenderYOffset = 0 }) {
  const cx = el.center[0];
  const cz = el.center[2];
  const geo = buildSlabExtrudeGeometry(el);

  const fallbackColor = el.discipline === "structural" ? BIM_COLORS.slabStruct : BIM_COLORS.slabArch;
  const mat = makeBimMat(
    surfaceColor || fallbackColor,
    {
      opacity: effOpacity,
      wireframe,
      doubleSide: true,
      selected,
      polygonOffsetFactor: el.discipline === "structural" ? 1.5 : 1,
      polygonOffsetUnits: el.discipline === "structural" ? 2 : 1,
    },
    matCache
  );
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = `bimSlab_${el.id}`;
  mesh.position.set(cx, el.y0 + slabRenderYOffset, cz);
  mesh.userData = makePickUserData(el);
  addOutline(mesh, geo, edgeColor, edgeOpacity, matCache);
  return mesh;
}

function buildStairMesh(el, { effOpacity, surfaceColor, edgeColor, edgeOpacity, wireframe, selected, matCache }) {
  const geo = buildStairGeometry(el);
  const mat = makeBimMat(
    surfaceColor || BIM_COLORS.stair,
    {
      opacity: effOpacity,
      wireframe,
      doubleSide: true,
      selected,
    },
    matCache
  );
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = `bimStair_${el.id}`;
  mesh.position.set(el.center[0], el.y0, el.center[2]);
  mesh.userData = makePickUserData(el);
  addOutline(mesh, geo, edgeColor || BIM_COLORS.stairEdge, edgeOpacity, matCache);
  return mesh;
}

function buildGridsGroup(grids, { instanced = false } = {}) {
  const grp = new THREE.Group();
  grp.name = "bimGrids";
  grp.userData = { excludeFromFit: true, discipline: "grids" };
  const visibleGrids = grids.filter((g) => g.visible);
  if (!visibleGrids.length) return grp;

  const lineMat = new THREE.LineBasicMaterial({
    color: new THREE.Color(BIM_COLORS.gridLine),
    transparent: true,
    opacity: 0.7,
  });
  const bubbleGeo = new THREE.RingGeometry(0.18, 0.28, 20);
  bubbleGeo.rotateX(-Math.PI / 2);
  const bubbleMat = new THREE.MeshBasicMaterial({
    color: new THREE.Color(BIM_COLORS.gridBubble),
    side: THREE.DoubleSide,
    transparent: true,
    opacity: 0.8,
  });

  if (instanced) {
    // Batch all grid lines into 1 LineSegments + all 2N axis bubble rings into 1 InstancedMesh (2 draw calls total)
    const linePositions = new Float32Array(visibleGrids.length * 6);
    const bubbles = new THREE.InstancedMesh(bubbleGeo, bubbleMat, visibleGrids.length * 2);
    bubbles.name = "bimGridBubbles_inst";
    const m4 = new THREE.Matrix4();
    let ptr = 0;
    let bIdx = 0;
    for (const g of visibleGrids) {
      linePositions[ptr++] = g.start[0];
      linePositions[ptr++] = g.start[1];
      linePositions[ptr++] = g.start[2];
      linePositions[ptr++] = g.end[0];
      linePositions[ptr++] = g.end[1];
      linePositions[ptr++] = g.end[2];

      m4.makeTranslation(g.start[0], g.start[1] + 0.004, g.start[2]);
      bubbles.setMatrixAt(bIdx++, m4);
      m4.makeTranslation(g.end[0], g.end[1] + 0.004, g.end[2]);
      bubbles.setMatrixAt(bIdx++, m4);
    }
    const lineGeo = new THREE.BufferGeometry();
    lineGeo.setAttribute("position", new THREE.BufferAttribute(linePositions, 3));
    lineGeo.computeBoundingBox();
    lineGeo.computeBoundingSphere();
    const mergedLines = new THREE.LineSegments(lineGeo, lineMat);
    mergedLines.name = "bimGridLines_merged";
    mergedLines.userData = { excludeFromFit: true, bimGrid: true };
    mergedLines.frustumCulled = true;

    bubbles.instanceMatrix.needsUpdate = true;
    if (typeof bubbles.computeBoundingBox === "function") bubbles.computeBoundingBox();
    if (typeof bubbles.computeBoundingSphere === "function") bubbles.computeBoundingSphere();
    bubbles.userData = { excludeFromFit: true, bimGrid: true };
    bubbles.frustumCulled = true;

    grp.add(mergedLines, bubbles);
    return grp;
  }

  for (const g of visibleGrids) {
    const pts = [new THREE.Vector3(...g.start), new THREE.Vector3(...g.end)];
    const lineGeo = new THREE.BufferGeometry().setFromPoints(pts);
    const line = new THREE.Line(lineGeo, lineMat);
    line.name = `bimGrid_${g.id}`;
    line.userData = {
      excludeFromFit: true,
      bimGrid: true,
      gridId: g.id,
      gridLabel: g.label,
      axis: g.axis,
      coordM: g.coordM,
    };
    grp.add(line);

    // Subtle start & end axis bubble rings on ground plane
    const bStart = new THREE.Mesh(bubbleGeo, bubbleMat);
    bStart.position.set(g.start[0], g.start[1] + 0.004, g.start[2]);
    bStart.userData = { excludeFromFit: true, bimGrid: true, gridId: g.id };
    const bEnd = new THREE.Mesh(bubbleGeo, bubbleMat);
    bEnd.position.set(g.end[0], g.end[1] + 0.004, g.end[2]);
    bEnd.userData = { excludeFromFit: true, bimGrid: true, gridId: g.id };
    grp.add(bStart, bEnd);
  }
  return grp;
}

function makeCoveringUserData(el) {
  return {
    ...makePickUserData(el),
    type: "bim",
    id: el.id,
    isCovering: true,
    subtype: el.subtype,
    category: el.category,
    material_code: el.materialCode,
    material_name: el.materialName,
    color_hex: el.colorHex,
    room: el.room,
    z_from_m: el.zFromM,
    z_to_m: el.zToM,
    area_m2: el.areaM2,
    length_m: el.lengthM,
    thickness_mm: el.thicknessMm,
    volume_m3: el.volumeM3,
    source_sheet: el.sourceSheet,
  };
}

function coveringMaterialProps(category, subtype) {
  if (category.includes("ceramic") || category.includes("stone")) return { roughness: 0.35, metalness: 0.08 };
  if (category === "floor_epoxy") return { roughness: 0.25, metalness: 0.12 };
  if (category === "wall_panel" || category === "floor_wood_vinyl" || category === "skirting" || subtype === "skirting") {
    return { roughness: 0.58, metalness: 0.04 };
  }
  if (category === "waterproofing" || subtype === "waterproofing") return { roughness: 0.45, metalness: 0.05 };
  return { roughness: 0.85, metalness: 0.02 };
}

function buildCoveringPolygonMesh(el, { effOpacity, surfaceColor, edgeColor, edgeOpacity, wireframe, selected, matCache }) {
  const cx = el.center[0];
  const cz = el.center[2];
  const geo = buildCoveringPolygonGeometry(el);

  const { roughness, metalness } = coveringMaterialProps(el.category, el.subtype);
  const covColor = surfaceColor || el.colorHex;
  const mat = makeBimMat(
    covColor,
    {
      opacity: effOpacity,
      wireframe,
      doubleSide: true,
      selected,
      roughness,
      metalness,
    },
    matCache
  );
  const ud = makeCoveringUserData(el);
  const mesh = new THREE.Mesh(geo, mat);
  mesh.position.set(cx, el.y0, cz);
  mesh.userData = ud;
  addOutline(mesh, geo, edgeColor || BIM_COLORS.shadedEdge, edgeOpacity ?? 0.35, matCache);

  const isWaterproofing = el.subtype === "waterproofing" || el.category === "waterproofing";
  const upturnH = isWaterproofing ? Number(el.upturnM || 0) : 0;
  if (upturnH > 0.01 && el.polygonM.length >= 3) {
    const grp = new THREE.Group();
    grp.name = `bimCovering_${el.id}`;
    grp.userData = ud;
    mesh.name = `bimCoveringFloor_${el.id}`;
    grp.add(mesh);

    const lipH = Math.max(el.thicknessM, el.yTop - el.y0);
    const lipThick = 0.006;
    const inset = Number(el.upturnInsetM) > 0 ? Number(el.upturnInsetM) : 0.016;
    const ccwSign = signedPolygonArea2d(el.polygonM) >= 0 ? 1 : -1;
    const lipMat = makeBimMat(
      covColor,
      {
        opacity: effOpacity,
        wireframe,
        doubleSide: effOpacity < 0.995,
        selected,
        roughness,
        metalness,
      },
      matCache
    );

    for (let i = 0; i < el.polygonM.length; i++) {
      const [x1, y1] = el.polygonM[i];
      const [x2, y2] = el.polygonM[(i + 1) % el.polygonM.length];
      const dx = x2 - x1;
      const dy = y2 - y1;
      const len = Math.hypot(dx, dy);
      if (len < 1e-4) continue;
      // Inward normal pointing into the room polygon
      const inx = ((-dy / len) * ccwSign) * inset;
      const iny = ((dx / len) * ccwSign) * inset;
      const lipLen = Math.max(0.01, len - inset * 0.5);
      const lipGeo = new THREE.BoxGeometry(lipLen, lipH, lipThick);
      const lipMesh = new THREE.Mesh(lipGeo, lipMat);
      lipMesh.name = `bimCoveringUpturn_${el.id}_${i}`;
      lipMesh.position.set((x1 + x2) / 2 + inx, el.y0 + lipH / 2, (y1 + y2) / 2 + iny);
      lipMesh.rotation.y = Math.atan2(-dy, dx);
      lipMesh.userData = { ...ud, subPart: "waterproofingUpturn", upturn_m: upturnH };
      addOutline(lipMesh, lipGeo, edgeColor || BIM_COLORS.shadedEdge, selected ? 0.8 : 0.3, matCache);
      grp.add(lipMesh);
    }
    return grp;
  }

  mesh.name = `bimCovering_${el.id}`;
  return mesh;
}

function buildCoveringWallBandGroup(el, { effOpacity, surfaceColor, edgeColor, edgeOpacity, wireframe, selected, matCache }) {
  const grp = new THREE.Group();
  grp.name = `bimCovering_${el.id}`;
  grp.position.set(
    el.x1 + el.normalM[0] * el.centerOffsetM,
    el.y0,
    el.y1 + el.normalM[1] * el.centerOffsetM
  );
  grp.rotation.y = el.yawRad;
  const ud = makeCoveringUserData(el);
  grp.userData = ud;

  const { roughness, metalness } = coveringMaterialProps(el.category, el.subtype);
  const mat = makeBimMat(
    surfaceColor || el.colorHex,
    {
      opacity: effOpacity,
      wireframe,
      doubleSide: effOpacity < 0.995,
      selected,
      roughness,
      metalness,
    },
    matCache
  );

  const rects = el.solidRects?.length ? el.solidRects : [[0, el.spanLenM, 0, el.bandHeightM]];
  for (let i = 0; i < rects.length; i++) {
    const [u0, u1, v0, v1] = rects[i];
    const w = u1 - u0;
    const h = v1 - v0;
    if (w < 0.005 || h < 0.005) continue;
    const geo = new THREE.BoxGeometry(w, h, el.thicknessM);
    const mesh = new THREE.Mesh(geo, mat);
    mesh.name = rects.length === 1 ? `bimCoveringMesh_${el.id}` : `bimCoveringMesh_${el.id}_${i}`;
    mesh.position.set((u0 + u1) / 2, (v0 + v1) / 2, 0);
    mesh.userData = { ...ud, subPart: "coveringBand" };
    if (rects.length === 1 || selected) {
      addOutline(mesh, geo, edgeColor || BIM_COLORS.shadedEdge, selected ? 0.8 : (edgeOpacity ?? 0.3), matCache);
    }
    grp.add(mesh);
  }
  return grp;
}

function buildCoveringSkirtingPolyGroup(el, { effOpacity, surfaceColor, wireframe, selected, matCache }) {
  const grp = new THREE.Group();
  grp.name = `bimCovering_${el.id}`;
  const ud = makeCoveringUserData(el);
  grp.userData = ud;
  const { roughness, metalness } = coveringMaterialProps(el.category, el.subtype);
  const mat = makeBimMat(
    surfaceColor || el.colorHex,
    {
      opacity: effOpacity,
      wireframe,
      selected,
      roughness,
      metalness,
    },
    matCache
  );
  const h = Math.max(0.02, el.yTop - el.y0);
  const pts = el.polygonM;
  for (let i = 0; i < pts.length; i++) {
    const [x1, y1] = pts[i];
    const [x2, y2] = pts[(i + 1) % pts.length];
    const len = Math.hypot(x2 - x1, y2 - y1);
    if (len < 1e-4) continue;
    const geo = new THREE.BoxGeometry(len, h, el.thicknessM);
    const mesh = new THREE.Mesh(geo, mat);
    mesh.position.set((x1 + x2) / 2, (el.y0 + el.yTop) / 2, (y1 + y2) / 2);
    mesh.rotation.y = Math.atan2(-(y2 - y1), x2 - x1);
    mesh.userData = { ...ud, subPart: "coveringSkirting" };
    grp.add(mesh);
  }
  return grp;
}

function buildCoveringObject(el, buildOpts) {
  if (el.coveringShape === "wall_band") return buildCoveringWallBandGroup(el, buildOpts);
  if (el.coveringShape === "skirting_poly") return buildCoveringSkirtingPolyGroup(el, buildOpts);
  return buildCoveringPolygonMesh(el, buildOpts);
}

/**
 * Builds a complete Three.js Group containing Architectural elements (walls with
 * door/window cutouts, slabs), Architectural Finishes coverings (floors, wall bands,
 * panels, ceilings, skirting, waterproofing), Structural elements (columns, beams,
 * tie beams, footings, slabs), and Structural Grids (IfcGrid lines on the ground plane).
 *
 * Accepts either a raw `bimModel` object or pre-computed `buildBimSceneData(...)` output.
 */
export function buildBimThreeGroup(bimModelOrData, opts = {}) {
  const {
    visibleFloors = null,
    visibleDisciplines = null,
    showGrids = true,
    showFinishes = true,
    showLandscape = true,
    showSiteInfra = true,
    archOpacity = 1.0,
    structOpacity = 1.0,
    finishOpacity = 1.0,
    colorMode = "discipline",
    renderMode = "shaded",
    wireframe = false,
    selectedBimId = null,
    isolateBimId = null,
    ghostOthersId = null,
    instanced = false,
  } = opts || {};

  const normRenderMode =
    renderMode === "xray" || renderMode === "wireframe" || renderMode === "shaded"
      ? renderMode
      : "shaded";
  const isWireframe = Boolean(wireframe) || normRenderMode === "wireframe";
  const isXrayMode = normRenderMode === "xray";
  const normColorMode =
    colorMode === "storey" || colorMode === "finish" || colorMode === "status"
      ? colorMode
      : "discipline";

  const sceneData = bimModelOrData?.__isBimSceneData
    ? bimModelOrData
    : buildBimSceneData(bimModelOrData, { visibleFloors, visibleDisciplines, showGrids, showFinishes });

  const root = new THREE.Group();
  root.name = "bimRoot";
  root.userData = { bimRoot: true, sceneData, colorMode: normColorMode, renderMode: normRenderMode };

  const archGroup = new THREE.Group();
  archGroup.name = "bimArchitectural";
  archGroup.userData = { discipline: "architectural" };

  const finishesGroup = new THREE.Group();
  finishesGroup.name = "bimFinishes";
  finishesGroup.userData = { discipline: "finishes", isFinishesLayer: true };
  finishesGroup.visible = Boolean(showFinishes);

  const structGroup = new THREE.Group();
  structGroup.name = "bimStructural";
  structGroup.userData = { discipline: "structural" };

  const siteStructuresGroup = new THREE.Group();
  siteStructuresGroup.name = "bimSiteStructures";
  siteStructuresGroup.visible = Boolean(showSiteInfra);
  siteStructuresGroup.userData = { discipline: "site", siteStructure: true, excludeFromFit: true, bimSiteInfra: true };

  const matCache = new Map();
  const unitBoxGeo = new THREE.BoxGeometry(1, 1, 1);
  // key: `${discipline}|${bucketKind}|${effOpacity}` -> oriented unit-box InstancedMesh
  const instBuckets = new Map();
  // key: `${partKey}|${effOpacity}|${doubleSide}` -> door/window opening boxes InstancedMesh
  const openingInstBuckets = new Map();
  // key: `${effOpacity}|${doubleSide}` -> wall_band / skirting / waterproofing-upturn boxes InstancedMesh
  const finishBoxBuckets = new Map();
  // key: `${groupKey}|${effOpacity}|${doubleSide}` -> merged non-indexed BufferGeometry (cutout walls, slabs, poly coverings)
  const mergedMeshBuckets = new Map();
  // key: `${groupKey}|${edgeColor}|${edgeOpacity}` -> unit-box edge matrices
  const edgeBuckets = new Map();
  // key: `${groupKey}|${edgeColor}|${edgeOpacity}` -> arbitrary edge Float32Array segments
  const mergedEdgePosBuckets = new Map();

  const _yAxis = new THREE.Vector3(0, 1, 0);
  const _idQuat = new THREE.Quaternion();
  const _tmpPos = new THREE.Vector3();
  const _tmpQuat = new THREE.Quaternion();
  const _tmpScale = new THREE.Vector3();
  const _tmpLocalM4 = new THREE.Matrix4();

  const pushBoxEdge = (groupKey, edgeColor, edgeOpacity, m4) => {
    const eKey = `${groupKey}|${edgeColor}|${edgeOpacity.toFixed(3)}`;
    let eBucket = edgeBuckets.get(eKey);
    if (!eBucket) {
      eBucket = { groupKey, edgeColor, edgeOpacity, matrices: [] };
      edgeBuckets.set(eKey, eBucket);
    }
    eBucket.matrices.push(m4);
  };

  const pushGeoEdge = (groupKey, edgeColor, edgeOpacity, worldGeo) => {
    const arr = extractEdgePositions(worldGeo);
    if (!arr || !arr.length) return;
    const eKey = `${groupKey}|${edgeColor}|${edgeOpacity.toFixed(3)}`;
    let eBucket = mergedEdgePosBuckets.get(eKey);
    if (!eBucket) {
      eBucket = { groupKey, edgeColor, edgeOpacity, arrays: [] };
      mergedEdgePosBuckets.set(eKey, eBucket);
    }
    eBucket.arrays.push(arr);
  };

  const pushMergedGeo = (groupKey, effOpacity, doubleSide, geo, colorHex, meta) => {
    const mKey = `${groupKey}|${effOpacity.toFixed(3)}|${doubleSide ? 1 : 0}`;
    let mBucket = mergedMeshBuckets.get(mKey);
    if (!mBucket) {
      mBucket = { groupKey, effOpacity, doubleSide, entries: [] };
      mergedMeshBuckets.set(mKey, mBucket);
    }
    mBucket.entries.push({ geo, colorHex, meta });
  };

  const pushOpeningBox = (partKey, effOpacity, doubleSide, matrix, colorHex, meta) => {
    const oKey = `${partKey}|${effOpacity.toFixed(3)}|${doubleSide ? 1 : 0}`;
    let oBucket = openingInstBuckets.get(oKey);
    if (!oBucket) {
      oBucket = { partKey, effOpacity, doubleSide, matrices: [], colors: [], pickMeta: [] };
      openingInstBuckets.set(oKey, oBucket);
    }
    oBucket.matrices.push(matrix);
    oBucket.colors.push(colorHex);
    oBucket.pickMeta.push(meta);
  };

  const pushFinishBox = (effOpacity, doubleSide, matrix, colorHex, meta) => {
    const fKey = `${effOpacity.toFixed(3)}|${doubleSide ? 1 : 0}`;
    let fBucket = finishBoxBuckets.get(fKey);
    if (!fBucket) {
      fBucket = { effOpacity, doubleSide, matrices: [], colors: [], pickMeta: [] };
      finishBoxBuckets.set(fKey, fBucket);
    }
    fBucket.matrices.push(matrix);
    fBucket.colors.push(colorHex);
    fBucket.pickMeta.push(meta);
  };

  // Detect floors that have BOTH architectural and structural slabs so structural slabs
  // drop by 14mm in 3D rendering only (preventing coplanar floor Z-fighting without mutating quantities).
  const archSlabFloors = new Set();
  for (const el of sceneData.elements) {
    if (el.visible && !el.isCovering && el.kind === "slab" && !el.siteStructure && el.discipline !== "structural") {
      archSlabFloors.add(el.floorIndex);
    }
  }
  const slabRenderYOffsetFor = (el) =>
    el.kind === "slab" && !el.siteStructure && el.discipline === "structural" && archSlabFloors.has(el.floorIndex)
      ? -BIM_ZFIGHT_CLEARANCE.structSlabDropY
      : 0;

  for (const el of sceneData.elements) {
    if (!el.visible) continue;
    if (el.isCovering && !showFinishes) continue;
    if (isolateBimId && el.id !== isolateBimId) continue;

    const isStruct = el.discipline === "structural";
    const baseOpacity = el.isCovering ? finishOpacity : isStruct ? structOpacity : archOpacity;
    const isSelected = Boolean(selectedBimId && el.id === selectedBimId);
    const isGhostTarget = Boolean(ghostOthersId && el.id === ghostOthersId);
    const isHighlighted = isSelected || isGhostTarget;
    const isFocusInGhost = isGhostTarget || (isXrayMode && isSelected);
    const isGhosted = !isFocusInGhost && (Boolean(ghostOthersId) || isXrayMode);

    let effOpacity;
    if (isFocusInGhost) {
      effOpacity = 1.0;
    } else if (isGhosted) {
      effOpacity = ghostOthersId && !isXrayMode ? 0.14 : 0.16;
    } else {
      effOpacity = baseOpacity;
    }

    const rawColor = resolveElementColorHex(el, normColorMode);
    const surfaceColor = isGhosted ? desaturateHex(rawColor, 0.65, 0.14) : rawColor;
    const { edgeColor, edgeOpacity } = resolveEdgeStyle(el, {
      colorMode: normColorMode,
      isXrayMode,
      isGhosted,
      ghostOthersId,
      isHighlighted,
    });

    const buildOpts = {
      effOpacity,
      surfaceColor,
      edgeColor,
      edgeOpacity,
      wireframe: isWireframe,
      selected: isHighlighted,
      isGhosted,
      matCache,
    };

    const canBatch = Boolean(instanced) && !isHighlighted && !isFocusInGhost;

    if (canBatch) {
      const disc = el.siteStructure ? "siteStructures" : isStruct ? "structural" : "architectural";

      // 1) Box-shaped walls (no openings), columns, beams, tie_beams, footings -> InstancedMesh
      const isSimpleBox =
        !el.isCovering &&
        (el.kind === "column" ||
          el.kind === "beam" ||
          el.kind === "tie_beam" ||
          el.kind === "footing" ||
          (el.kind === "wall" && (!el.openings || el.openings.length === 0)));

      if (isSimpleBox) {
        const bKey = `${disc}|${el.kind}|${effOpacity.toFixed(3)}`;
        let bucket = instBuckets.get(bKey);
        if (!bucket) {
          bucket = {
            discipline: disc,
            kind: el.kind,
            effOpacity,
            items: [],
            matrices: [],
            colors: [],
          };
          instBuckets.set(bKey, bucket);
        }
        const m4 = computeInstancedBoxTransform(el);
        bucket.items.push(el);
        bucket.matrices.push(m4);
        bucket.colors.push(surfaceColor);
        pushBoxEdge(disc, edgeColor, edgeOpacity, m4);
        continue;
      }

      // 2) Cutout wall (with door/window openings) -> merged BufferGeometry body + InstancedMesh opening parts
      if (!el.isCovering && el.kind === "wall") {
        const pickUD = makePickUserData(el);
        const wallMat4 = new THREE.Matrix4().compose(
          _tmpPos.set(el.x1, el.y0, el.y1),
          _tmpQuat.setFromAxisAngle(_yAxis, el.yawRad || 0),
          _tmpScale.set(1, 1, 1)
        );
        const wallGeo = buildWallExtrudeGeometry(el);
        wallGeo.applyMatrix4(wallMat4);
        pushGeoEdge(disc, edgeColor, edgeOpacity, wallGeo);
        pushMergedGeo(disc, effOpacity, false, wallGeo, surfaceColor, { ...pickUD, subPart: "wallBody" });

        const frameDepth = el.thicknessM + 0.02;
        const frameThick = 0.045;
        const doorFrameColor = isGhosted ? desaturateHex(BIM_COLORS.doorFrame) : BIM_COLORS.doorFrame;
        const doorLeafColor = isGhosted ? desaturateHex(BIM_COLORS.doorLeaf) : BIM_COLORS.doorLeaf;
        const winFrameColor = isGhosted ? desaturateHex(BIM_COLORS.windowFrame) : BIM_COLORS.windowFrame;

        const addLocalOpeningBox = (partKey, opacity, doubleSide, colorHex, lx, ly, sx, sy, sz, meta, withEdge = false) => {
          _tmpLocalM4.compose(_tmpPos.set(lx, ly, 0), _idQuat, _tmpScale.set(sx, sy, sz));
          const worldM4 = new THREE.Matrix4().multiplyMatrices(wallMat4, _tmpLocalM4);
          pushOpeningBox(partKey, opacity, doubleSide, worldM4, colorHex, meta);
          if (withEdge) pushBoxEdge(disc, doorFrameColor, isGhosted ? 0.25 : 0.4, worldM4);
        };

        for (const op of el.openings) {
          const opMidU = (op.u0 + op.u1) / 2;
          const opMidV = (op.v0 + op.v1) / 2;
          const opW = op.widthM;
          const opH = op.heightM;
          if (op.kind === "door") {
            const fMeta = { ...pickUD, subPart: "doorFrame", openingId: op.id };
            addLocalOpeningBox("doorFrame", effOpacity, false, doorFrameColor, op.u0 + frameThick / 2, opMidV, frameThick, opH, frameDepth, fMeta);
            addLocalOpeningBox("doorFrame", effOpacity, false, doorFrameColor, op.u1 - frameThick / 2, opMidV, frameThick, opH, frameDepth, fMeta);
            addLocalOpeningBox("doorFrame", effOpacity, false, doorFrameColor, opMidU, op.v1 - frameThick / 2, opW, frameThick, frameDepth, fMeta);
            const leafW = Math.max(0.05, opW - frameThick * 2);
            const leafH = Math.max(0.05, opH - frameThick);
            addLocalOpeningBox(
              "doorLeaf",
              effOpacity,
              false,
              doorLeafColor,
              opMidU,
              op.v0 + leafH / 2,
              leafW,
              leafH,
              0.045,
              { ...pickUD, subPart: "doorLeaf", openingId: op.id },
              true
            );
          } else {
            const fMeta = { ...pickUD, subPart: "windowFrame", openingId: op.id };
            addLocalOpeningBox("windowFrame", effOpacity, false, winFrameColor, opMidU, op.v0 + frameThick / 2, opW, frameThick, frameDepth, fMeta);
            addLocalOpeningBox("windowFrame", effOpacity, false, winFrameColor, opMidU, op.v1 - frameThick / 2, opW, frameThick, frameDepth, fMeta);
            addLocalOpeningBox("windowFrame", effOpacity, false, winFrameColor, op.u0 + frameThick / 2, opMidV, frameThick, opH, frameDepth, fMeta);
            addLocalOpeningBox("windowFrame", effOpacity, false, winFrameColor, op.u1 - frameThick / 2, opMidV, frameThick, opH, frameDepth, fMeta);
            const glassW = Math.max(0.05, opW - frameThick * 2);
            const glassH = Math.max(0.05, opH - frameThick * 2);
            addLocalOpeningBox(
              "windowGlass",
              Math.min(0.38, effOpacity * 0.55),
              true,
              BIM_COLORS.windowGlass,
              opMidU,
              opMidV,
              glassW,
              glassH,
              0.02,
              { ...pickUD, subPart: "windowGlass", openingId: op.id }
            );
          }
        }
        continue;
      }

      // 3) Slabs & Roofs -> world-space merged BufferGeometry + merged edges
      if (!el.isCovering && el.kind === "slab") {
        const slabGeo = buildSlabExtrudeGeometry(el);
        slabGeo.translate(el.center[0], el.y0 + slabRenderYOffsetFor(el), el.center[2]);
        pushGeoEdge(disc, edgeColor, edgeOpacity, slabGeo);
        pushMergedGeo(disc, effOpacity, true, slabGeo, surfaceColor, makePickUserData(el));
        continue;
      }
      if (!el.isCovering && el.kind === "roof") {
        const roofGeo = buildRoofGeometry(el);
        roofGeo.translate(el.center[0], el.y0, el.center[2]);
        pushGeoEdge(disc, edgeColor || BIM_COLORS.roofEdge, edgeOpacity, roofGeo);
        pushMergedGeo(disc, effOpacity, true, roofGeo, surfaceColor || BIM_COLORS.roof, makePickUserData(el));
        continue;
      }
      if (!el.isCovering && el.kind === "stair") {
        const stairGeo = buildStairGeometry(el);
        stairGeo.translate(el.center[0], el.y0, el.center[2]);
        pushGeoEdge(disc, edgeColor || BIM_COLORS.stairEdge, edgeOpacity, stairGeo);
        pushMergedGeo(disc, effOpacity, true, stairGeo, surfaceColor || BIM_COLORS.stair, makePickUserData(el));
        continue;
      }

      // 4) Coverings (Finishes) -> merged BufferGeometry for polygons + InstancedMesh for wall_band/skirting/upturns
      if (el.isCovering) {
        const ud = makeCoveringUserData(el);
        const covDoubleSide = effOpacity < 0.995;
        if (el.coveringShape === "wall_band") {
          const bandMat4 = new THREE.Matrix4().compose(
            _tmpPos.set(
              el.x1 + el.normalM[0] * el.centerOffsetM,
              el.y0,
              el.y1 + el.normalM[1] * el.centerOffsetM
            ),
            _tmpQuat.setFromAxisAngle(_yAxis, el.yawRad || 0),
            _tmpScale.set(1, 1, 1)
          );
          const rects = el.solidRects?.length ? el.solidRects : [[0, el.spanLenM, 0, el.bandHeightM]];
          for (let i = 0; i < rects.length; i++) {
            const [u0, u1, v0, v1] = rects[i];
            const w = u1 - u0;
            const h = v1 - v0;
            if (w < 0.005 || h < 0.005) continue;
            _tmpLocalM4.compose(_tmpPos.set((u0 + u1) / 2, (v0 + v1) / 2, 0), _idQuat, _tmpScale.set(w, h, el.thicknessM));
            const worldM4 = new THREE.Matrix4().multiplyMatrices(bandMat4, _tmpLocalM4);
            pushFinishBox(effOpacity, covDoubleSide, worldM4, surfaceColor, { ...ud, subPart: "coveringBand" });
            if (rects.length === 1) pushBoxEdge("finishes", edgeColor, edgeOpacity, worldM4);
          }
          continue;
        }
        if (el.coveringShape === "skirting_poly") {
          const h = Math.max(0.02, el.yTop - el.y0);
          const pts = el.polygonM;
          for (let i = 0; i < pts.length; i++) {
            const [x1, y1] = pts[i];
            const [x2, y2] = pts[(i + 1) % pts.length];
            const len = Math.hypot(x2 - x1, y2 - y1);
            if (len < 1e-4) continue;
            const m4 = new THREE.Matrix4().compose(
              _tmpPos.set((x1 + x2) / 2, (el.y0 + el.yTop) / 2, (y1 + y2) / 2),
              _tmpQuat.setFromAxisAngle(_yAxis, Math.atan2(-(y2 - y1), x2 - x1)),
              _tmpScale.set(len, h, el.thicknessM)
            );
            pushFinishBox(effOpacity, covDoubleSide, m4, surfaceColor, { ...ud, subPart: "coveringSkirting" });
          }
          continue;
        }
        // Horizontal polygon covering (+ optional waterproofing upturn boxes)
        const covGeo = buildCoveringPolygonGeometry(el);
        covGeo.translate(el.center[0], el.y0, el.center[2]);
        pushGeoEdge("finishes", edgeColor, edgeOpacity, covGeo);
        pushMergedGeo("finishes", effOpacity, true, covGeo, surfaceColor, ud);

        const isWaterproofing = el.subtype === "waterproofing" || el.category === "waterproofing";
        const upturnH = isWaterproofing ? Number(el.upturnM || 0) : 0;
        if (upturnH > 0.01 && el.polygonM.length >= 3) {
          const lipH = Math.max(el.thicknessM, el.yTop - el.y0);
          const lipThick = 0.006;
          const inset = Number(el.upturnInsetM) > 0 ? Number(el.upturnInsetM) : 0.016;
          const ccwSign = signedPolygonArea2d(el.polygonM) >= 0 ? 1 : -1;
          for (let i = 0; i < el.polygonM.length; i++) {
            const [x1, y1] = el.polygonM[i];
            const [x2, y2] = el.polygonM[(i + 1) % el.polygonM.length];
            const dx = x2 - x1;
            const dy = y2 - y1;
            const len = Math.hypot(dx, dy);
            if (len < 1e-4) continue;
            const inx = (-dy / len) * ccwSign * inset;
            const iny = (dx / len) * ccwSign * inset;
            const lipLen = Math.max(0.01, len - inset * 0.5);
            const m4 = new THREE.Matrix4().compose(
              _tmpPos.set((x1 + x2) / 2 + inx, el.y0 + lipH / 2, (y1 + y2) / 2 + iny),
              _tmpQuat.setFromAxisAngle(_yAxis, Math.atan2(-dy, dx)),
              _tmpScale.set(lipLen, lipH, lipThick)
            );
            pushFinishBox(effOpacity, covDoubleSide, m4, surfaceColor, {
              ...ud,
              subPart: "waterproofingUpturn",
              upturn_m: upturnH,
            });
            pushBoxEdge("finishes", edgeColor, edgeOpacity, m4);
          }
        }
        continue;
      }
    }

    let obj = null;
    if (el.isCovering) obj = buildCoveringObject(el, buildOpts);
    else if (el.kind === "wall") obj = buildWallGroup(el, buildOpts);
    else if (el.kind === "column") obj = buildColumnMesh(el, buildOpts);
    else if (el.kind === "beam" || el.kind === "tie_beam") obj = buildBeamMesh(el, buildOpts);
    else if (el.kind === "footing") obj = buildFootingMesh(el, buildOpts);
    else if (el.kind === "slab") obj = buildSlabMesh(el, { ...buildOpts, slabRenderYOffset: slabRenderYOffsetFor(el) });
    else if (el.kind === "stair") obj = buildStairMesh(el, buildOpts);
    else if (el.kind === "roof") obj = buildRoofMesh(el, buildOpts);

    if (obj) {
      if (el.siteStructure) siteStructuresGroup.add(obj);
      else if (el.isCovering) finishesGroup.add(obj);
      else if (isStruct) structGroup.add(obj);
      else archGroup.add(obj);
    }
  }

  const groupForKey = (groupKey) => {
    if (groupKey === "siteStructures") return siteStructuresGroup;
    if (groupKey === "structural") return structGroup;
    if (groupKey === "finishes") return finishesGroup;
    return archGroup;
  };

  const tmpColor = new THREE.Color();
  // Emit box InstancedMeshes (walls without openings, columns, beams, tie_beams, footings)
  for (const bucket of instBuckets.values()) {
    // material.color MUST be white (#ffffff) when using instanceColor so Three.js does not double-multiply colors
    const isColBucket = bucket.kind === "column";
    const mat = makeBimMat(
      "#ffffff",
      {
        opacity: bucket.effOpacity,
        wireframe: isWireframe,
        polygonOffsetFactor: isColBucket ? 0.5 : 1,
        polygonOffsetUnits: 1,
      },
      matCache
    );
    const count = bucket.items.length;
    const inst = new THREE.InstancedMesh(unitBoxGeo, mat, count);
    inst.name = `bimInst_${bucket.discipline}_${bucket.kind}`;
    for (let i = 0; i < count; i++) {
      inst.setMatrixAt(i, bucket.matrices[i]);
      tmpColor.set(bucket.colors[i]);
      inst.setColorAt(i, tmpColor);
    }
    inst.instanceMatrix.needsUpdate = true;
    if (inst.instanceColor) inst.instanceColor.needsUpdate = true;
    if (typeof inst.computeBoundingBox === "function") inst.computeBoundingBox();
    if (typeof inst.computeBoundingSphere === "function") inst.computeBoundingSphere();
    inst.frustumCulled = true;
    inst.userData = {
      bimPick: true,
      isInstancedBim: true,
      discipline: bucket.discipline,
      kind: bucket.kind,
      colorMode: normColorMode,
      renderMode: normRenderMode,
      pickMeta: bucket.items.map((el) => makePickUserData(el)),
    };
    groupForKey(bucket.discipline).add(inst);
  }

  // Emit opening InstancedMeshes (doorFrame, doorLeaf, windowFrame, windowGlass)
  for (const oBucket of openingInstBuckets.values()) {
    const mat = makeBimMat(
      "#ffffff",
      { opacity: oBucket.effOpacity, wireframe: isWireframe, doubleSide: oBucket.doubleSide },
      matCache
    );
    const count = oBucket.matrices.length;
    const inst = new THREE.InstancedMesh(unitBoxGeo, mat, count);
    inst.name = `bimInst_opening_${oBucket.partKey}`;
    for (let i = 0; i < count; i++) {
      inst.setMatrixAt(i, oBucket.matrices[i]);
      tmpColor.set(oBucket.colors[i]);
      inst.setColorAt(i, tmpColor);
    }
    inst.instanceMatrix.needsUpdate = true;
    if (inst.instanceColor) inst.instanceColor.needsUpdate = true;
    if (typeof inst.computeBoundingBox === "function") inst.computeBoundingBox();
    if (typeof inst.computeBoundingSphere === "function") inst.computeBoundingSphere();
    inst.frustumCulled = true;
    inst.userData = {
      bimPick: true,
      isInstancedBim: true,
      discipline: "architectural",
      kind: "wall",
      subPart: oBucket.partKey,
      colorMode: normColorMode,
      renderMode: normRenderMode,
      pickMeta: oBucket.pickMeta,
    };
    archGroup.add(inst);
  }

  // Emit finish box InstancedMeshes (wall_band, skirting, waterproofing upturns)
  let finishInstIdx = 0;
  for (const fBucket of finishBoxBuckets.values()) {
    const mat = makeBimMat(
      "#ffffff",
      { opacity: fBucket.effOpacity, wireframe: isWireframe, doubleSide: fBucket.doubleSide },
      matCache
    );
    const count = fBucket.matrices.length;
    const inst = new THREE.InstancedMesh(unitBoxGeo, mat, count);
    inst.name = `bimInst_finishes_${finishInstIdx++}`;
    for (let i = 0; i < count; i++) {
      inst.setMatrixAt(i, fBucket.matrices[i]);
      tmpColor.set(fBucket.colors[i]);
      inst.setColorAt(i, tmpColor);
    }
    inst.instanceMatrix.needsUpdate = true;
    if (inst.instanceColor) inst.instanceColor.needsUpdate = true;
    if (typeof inst.computeBoundingBox === "function") inst.computeBoundingBox();
    if (typeof inst.computeBoundingSphere === "function") inst.computeBoundingSphere();
    inst.frustumCulled = true;
    inst.userData = {
      bimPick: true,
      isInstancedBim: true,
      isCovering: true,
      discipline: "finishes",
      kind: "covering",
      colorMode: normColorMode,
      renderMode: normRenderMode,
      pickMeta: fBucket.pickMeta,
    };
    finishesGroup.add(inst);
  }

  // Emit merged non-indexed BufferGeometry Meshes (cutout walls, slabs, polygon coverings)
  let mergedIdx = 0;
  for (const mBucket of mergedMeshBuckets.values()) {
    const merged = mergeColoredGeometries(mBucket.entries);
    if (!merged) continue;
    const isStructMerged = mBucket.groupKey === "structural";
    const mat = makeBimMat(
      "#ffffff",
      {
        opacity: mBucket.effOpacity,
        wireframe: isWireframe,
        doubleSide: mBucket.doubleSide,
        vertexColors: true,
        polygonOffsetFactor: isStructMerged ? 1.5 : 1,
        polygonOffsetUnits: isStructMerged ? 2 : 1,
      },
      matCache
    );
    const mesh = new THREE.Mesh(merged.geometry, mat);
    mesh.name = `bimMerged_${mBucket.groupKey}_${mergedIdx++}`;
    mesh.frustumCulled = true;
    mesh.userData = {
      bimPick: true,
      isMergedBim: true,
      discipline: mBucket.groupKey,
      colorMode: normColorMode,
      renderMode: normRenderMode,
      pickRanges: merged.pickRanges,
    };
    groupForKey(mBucket.groupKey).add(mesh);
  }

  // Emit merged box-edge LineSegments
  let edgeIdx = 0;
  for (const eBucket of edgeBuckets.values()) {
    if (!eBucket.matrices.length) continue;
    const mergedEdges = buildMergedBoxEdges(eBucket.matrices, eBucket.edgeColor, eBucket.edgeOpacity, matCache);
    mergedEdges.name = `bimEdges_${eBucket.groupKey}_${edgeIdx++}`;
    groupForKey(eBucket.groupKey).add(mergedEdges);
  }

  // Emit merged geometry-edge LineSegments (cutout walls, slabs, polygon coverings)
  for (const eBucket of mergedEdgePosBuckets.values()) {
    if (!eBucket.arrays.length) continue;
    const mergedEdges = buildMergedEdgeSegmentsFromArrays(
      eBucket.arrays,
      eBucket.edgeColor,
      eBucket.edgeOpacity,
      matCache
    );
    mergedEdges.name = `bimGeoEdges_${eBucket.groupKey}_${edgeIdx++}`;
    groupForKey(eBucket.groupKey).add(mergedEdges);
  }

  // Only keep unitBoxGeo if at least one InstancedMesh used it
  if (instBuckets.size === 0 && openingInstBuckets.size === 0 && finishBoxBuckets.size === 0) {
    unitBoxGeo.dispose();
  }

  const gridsGroup = buildGridsGroup(showGrids ? sceneData.grids : [], { instanced: Boolean(instanced) });

  // Architectural ground plane + site landscape pads + batched site infrastructure + instanced trees
  const landscapeGroup = new THREE.Group();
  landscapeGroup.name = "bimLandscapeGroup";
  landscapeGroup.visible = Boolean(showLandscape);

  const siteInfraGroup = new THREE.Group();
  siteInfraGroup.name = "bimSiteInfra";
  siteInfraGroup.visible = Boolean(showSiteInfra);
  siteInfraGroup.userData = { discipline: "site", excludeFromFit: true, bimLandscape: true, bimSiteInfra: true };

  if (siteStructuresGroup.children.length > 0) {
    landscapeGroup.add(siteStructuresGroup);
  }
  const lsElements = (sceneData.elements || []).filter((el) => el.kind === "landscape");
  if (lsElements.length > 0 || sceneData.bounds?.hasGeometry) {
    const b = sceneData.bounds || {};
    const gx0 = Number.isFinite(b.min?.[0]) ? b.min[0] : 0;
    const gx1 = Number.isFinite(b.max?.[0]) ? b.max[0] : 44;
    const gz0 = Number.isFinite(b.min?.[2]) ? b.min[2] : -15;
    const gz1 = Number.isFinite(b.max?.[2]) ? b.max[2] : 0;
    const padEls = lsElements.filter(
      (e) => e.subtype !== "tree" && e.subtype !== "hoop" && !e.polylineM && Array.isArray(e.polygonM) && e.polygonM.length >= 3
    );
    const polyLineEls = lsElements.filter((e) => Array.isArray(e.polylineM) && e.polylineM.length >= 2);
    const hoopEls = lsElements.filter((e) => e.subtype === "hoop");
    const treeEls = lsElements.filter((e) => e.subtype === "tree");

    // Outer architectural ground plane seated below lowest site pad so it never clips lower yard or roads
    let lowestPadY = Infinity;
    for (const pel of padEls) {
      if (pel.subtype !== "garden" && Number.isFinite(pel.y0) && pel.y0 < lowestPadY) {
        lowestPadY = pel.y0;
      }
    }
    const gradeY = Number.isFinite(lowestPadY)
      ? lowestPadY - 0.08
      : (Number.isFinite(b.min?.[1]) ? b.min[1] + 0.8 : -3.15);
    const margin = 65;
    const outerShape = new THREE.Shape([
      new THREE.Vector2(gx0 - margin, -(gz0 - margin)),
      new THREE.Vector2(gx1 + margin, -(gz0 - margin)),
      new THREE.Vector2(gx1 + margin, -(gz1 + margin)),
      new THREE.Vector2(gx0 - margin, -(gz1 + margin)),
    ]);
    const hole = new THREE.Path([
      new THREE.Vector2(gx0 - 0.2, -(gz0 - 0.2)),
      new THREE.Vector2(gx0 - 0.2, -(gz1 + 0.2)),
      new THREE.Vector2(gx1 + 0.2, -(gz1 + 0.2)),
      new THREE.Vector2(gx1 + 0.2, -(gz0 - 0.2)),
    ]);
    outerShape.holes.push(hole);
    const groundGeo = new THREE.ShapeGeometry(outerShape);
    groundGeo.rotateX(-Math.PI / 2);
    const groundMat = makeBimMat(
      BIM_COLORS.ground,
      { opacity: 1.0, doubleSide: true, polygonOffsetFactor: 3, polygonOffsetUnits: 4 },
      matCache
    );
    const groundMesh = new THREE.Mesh(groundGeo, groundMat);
    groundMesh.name = "bimSiteGround";
    groundMesh.position.y = gradeY;
    groundMesh.userData = { excludeFromFit: true, bimLandscape: true };
    landscapeGroup.add(groundMesh);

    // Subtle 10m site reference grid on ground plane
    const gPos = [];
    const gMinX = Math.floor((gx0 - margin) / 10) * 10;
    const gMaxX = Math.ceil((gx1 + margin) / 10) * 10;
    const gMinZ = Math.floor((gz0 - margin) / 10) * 10;
    const gMaxZ = Math.ceil((gz1 + margin) / 10) * 10;
    const gyLine = gradeY + 0.015;
    for (let x = gMinX; x <= gMaxX; x += 10) gPos.push(x, gyLine, gMinZ, x, gyLine, gMaxZ);
    for (let z = gMinZ; z <= gMaxZ; z += 10) gPos.push(gMinX, gyLine, z, gMaxX, gyLine, z);
    const sGridGeo = new THREE.BufferGeometry();
    sGridGeo.setAttribute("position", new THREE.Float32BufferAttribute(gPos, 3));
    const sGrid = new THREE.LineSegments(sGridGeo, new THREE.LineBasicMaterial({ color: BIM_COLORS.groundGrid, transparent: true, opacity: 0.45 }));
    sGrid.userData = { excludeFromFit: true, bimLandscape: true };
    landscapeGroup.add(sGrid);

    // Surface pads (roads, sloped ramps, driveway, parking, amphitheater terraces, court, paving, lawns, gardens)
    for (const pel of padEls) {
      const isSloped = Array.isArray(pel.polygon3dM) && pel.polygon3dM.length >= 3;
      const pGeo = isSloped
        ? buildSlopedPolygonGeometry(pel)
        : buildSlabExtrudeGeometry(pel);
      const pColor = pel.colorHex || BIM_COLORS[pel.subtype] || BIM_COLORS.lawn;
      const isBasePaving = pel.subtype === "paving" || pel.subtype === "lawn";
      const pMat = makeBimMat(
        pColor,
        {
          opacity: 1.0,
          doubleSide: true,
          polygonOffsetFactor: isBasePaving ? 2 : 1,
          polygonOffsetUnits: isBasePaving ? 2 : 1,
        },
        matCache
      );
      const pMesh = new THREE.Mesh(pGeo, pMat);
      pMesh.name = `bimLandscape_${pel.id}`;
      const yLift = isSloped ? BIM_ZFIGHT_CLEARANCE.siteRampLift : 0;
      pMesh.position.set(pel.center[0], pel.y0 + yLift, pel.center[2]);
      pMesh.userData = {
        ...makePickUserData(pel),
        excludeFromFit: pel.excludeFromFit,
        bimLandscape: true,
        bimSiteInfra: Boolean(pel.isSiteInfra),
      };
      if (pel.isSiteInfra) {
        siteInfraGroup.add(pMesh);
      } else {
        landscapeGroup.add(pMesh);
      }
    }

    // Batched linear site infrastructure: road/court markings (by color), curbs, retaining walls, and U-ditch drainage
    const markingBuckets = new Map();
    const curbPositions = [];
    const retainingPositions = [];
    const drainChannelPos = [];
    const drainGratePos = [];

    for (const lel of polyLineEls) {
      if (lel.subtype === "drainage") {
        const { channelPos, gratePos } = buildDrainageChannelGeometries(lel);
        for (let i = 0; i < channelPos.length; i++) drainChannelPos.push(channelPos[i]);
        for (let i = 0; i < gratePos.length; i++) drainGratePos.push(gratePos[i]);
      } else if (lel.subtype === "road_marking") {
        const mGeo = buildPolylineStripGeometry(lel);
        const arr = mGeo.getAttribute("position")?.array;
        if (arr && arr.length) {
          const mCol = lel.colorHex || BIM_COLORS.road_marking;
          let bucket = markingBuckets.get(mCol);
          if (!bucket) {
            bucket = [];
            markingBuckets.set(mCol, bucket);
          }
          for (let i = 0; i < arr.length; i++) bucket.push(arr[i]);
        }
        mGeo.dispose();
      } else if (lel.subtype === "curb") {
        const cGeo = buildPolylineStripGeometry(lel);
        const arr = cGeo.getAttribute("position")?.array;
        if (arr && arr.length) {
          for (let i = 0; i < arr.length; i++) curbPositions.push(arr[i]);
        }
        cGeo.dispose();
      } else if (lel.subtype === "retaining_wall") {
        const rGeo = buildPolylineStripGeometry(lel);
        const arr = rGeo.getAttribute("position")?.array;
        if (arr && arr.length) {
          for (let i = 0; i < arr.length; i++) retainingPositions.push(arr[i]);
        }
        rGeo.dispose();
      } else {
        const sGeo = buildPolylineStripGeometry(lel);
        const sMat = makeBimMat(lel.colorHex || BIM_COLORS[lel.subtype] || BIM_COLORS.curb, { opacity: 1.0, doubleSide: true }, matCache);
        const sMesh = new THREE.Mesh(sGeo, sMat);
        sMesh.name = `bimLandscape_${lel.id}`;
        sMesh.userData = { ...makePickUserData(lel), excludeFromFit: true, bimLandscape: true, bimSiteInfra: true };
        siteInfraGroup.add(sMesh);
      }
    }

    const addMergedInfraMesh = (name, positions, colorHex, sampleEl, pof = 0, pou = 0) => {
      if (!positions.length) return;
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
      geo.computeVertexNormals();
      geo.computeBoundingBox();
      geo.computeBoundingSphere();
      const mat = makeBimMat(
        colorHex,
        { opacity: 1.0, doubleSide: true, polygonOffsetFactor: pof, polygonOffsetUnits: pou },
        matCache
      );
      const mesh = new THREE.Mesh(geo, mat);
      mesh.name = name;
      mesh.userData = {
        ...(sampleEl ? makePickUserData(sampleEl) : {}),
        excludeFromFit: true,
        bimLandscape: true,
        bimSiteInfra: true,
      };
      siteInfraGroup.add(mesh);
    };

    let markIdx = 0;
    for (const [mCol, posArr] of markingBuckets.entries()) {
      const sample = polyLineEls.find((e) => e.subtype === "road_marking" && (e.colorHex || BIM_COLORS.road_marking) === mCol);
      addMergedInfraMesh(`bimSiteRoadMarkings_${markIdx++}`, posArr, mCol, sample, -1, -1);
    }
    addMergedInfraMesh(
      "bimSiteCurbs",
      curbPositions,
      BIM_COLORS.curb,
      polyLineEls.find((e) => e.subtype === "curb")
    );
    addMergedInfraMesh(
      "bimSiteRetainingWalls",
      retainingPositions,
      BIM_COLORS.retaining_wall,
      polyLineEls.find((e) => e.subtype === "retaining_wall")
    );
    addMergedInfraMesh(
      "bimSiteDrainageChannels",
      drainChannelPos,
      BIM_COLORS.drainage,
      polyLineEls.find((e) => e.subtype === "drainage")
    );
    addMergedInfraMesh(
      "bimSiteDrainageGrates",
      drainGratePos,
      BIM_COLORS.drainageGrate,
      polyLineEls.find((e) => e.subtype === "drainage" && e.grated)
    );

    // Basketball hoops / sports equipment
    for (const hel of hoopEls) {
      siteInfraGroup.add(buildBasketballHoopGroup(hel, matCache));
    }

    if (siteInfraGroup.children.length > 0) {
      landscapeGroup.add(siteInfraGroup);
    }

    // Instanced trees (1 draw call trunks + 1 draw call canopies)
    if (treeEls.length > 0) {
      const trunkGeo = new THREE.CylinderGeometry(0.14, 0.22, 1, 7);
      trunkGeo.translate(0, 0.5, 0);
      const trunkMat = new THREE.MeshLambertMaterial({ color: BIM_COLORS.treeTrunk });
      const trunkInst = new THREE.InstancedMesh(trunkGeo, trunkMat, treeEls.length);
      trunkInst.name = "bimLandscapeTreeTrunks";

      const canopyGeo = new THREE.IcosahedronGeometry(1, 1);
      const canopyMat = new THREE.MeshLambertMaterial({ color: 0xffffff });
      const canopyInst = new THREE.InstancedMesh(canopyGeo, canopyMat, treeEls.length);
      canopyInst.name = "bimLandscapeTreeCanopies";

      const m4 = new THREE.Matrix4();
      const qId = new THREE.Quaternion();
      const vPos = new THREE.Vector3();
      const vScale = new THREE.Vector3();
      const canopyPalette = ["#5a8652", "#67945c", "#507848", "#729c64"];
      const tCol = new THREE.Color();

      treeEls.forEach((tr, i) => {
        const th = Math.max(1.2, tr.heightM * 0.48);
        const rad = Math.max(0.5, tr.radiusM);
        vPos.set(tr.x, tr.y0, tr.y);
        vScale.set(Math.min(1.4, Math.max(0.6, rad * 0.6)), th, Math.min(1.4, Math.max(0.6, rad * 0.6)));
        m4.compose(vPos, qId, vScale);
        trunkInst.setMatrixAt(i, m4);

        vPos.set(tr.x, tr.y0 + th + rad * 0.58, tr.y);
        vScale.set(rad, rad * 0.92, rad);
        m4.compose(vPos, qId, vScale);
        canopyInst.setMatrixAt(i, m4);
        tCol.set(canopyPalette[i % canopyPalette.length]);
        canopyInst.setColorAt(i, tCol);
      });
      trunkInst.instanceMatrix.needsUpdate = true;
      canopyInst.instanceMatrix.needsUpdate = true;
      if (canopyInst.instanceColor) canopyInst.instanceColor.needsUpdate = true;
      if (typeof trunkInst.computeBoundingSphere === "function") trunkInst.computeBoundingSphere();
      if (typeof canopyInst.computeBoundingSphere === "function") canopyInst.computeBoundingSphere();
      trunkInst.userData = { excludeFromFit: true, bimLandscape: true };
      canopyInst.userData = { excludeFromFit: true, bimLandscape: true };
      landscapeGroup.add(trunkInst, canopyInst);
    }
  }
  root.add(archGroup, finishesGroup, structGroup, gridsGroup, landscapeGroup);

  // Freeze static scene graph transforms to eliminate per-frame CPU matrixWorld traversal
  root.updateMatrixWorld(true);
  const mutableIds = new Set();
  if (selectedBimId) mutableIds.add(selectedBimId);
  if (ghostOthersId) mutableIds.add(ghostOthersId);
  root.traverse((obj) => {
    if (obj === root) return;
    const bid = obj.userData?.bimId;
    if (bid && mutableIds.has(bid)) return;
    obj.matrixAutoUpdate = false;
  });

  return root;
}

/**
 * Builds an exact-geometry Three.js selection highlight overlay (`THREE.Group`,
 * name `"bimSelectionHighlight"`) for any normalized `bimSceneData` element `el`.
 * Uses negative `polygonOffset` and `renderOrder` so the selected element is
 * vividly recolored and outlined over instanced/merged meshes with zero Z-fighting
 * and zero scene rebuild.
 */
export function buildBimSelectionHighlight(el, opts = {}) {
  if (!el || typeof el !== "object") return null;

  const fillColor = opts.fillColor || "#0ea5e9";
  const emissiveColor = opts.emissiveColor || "#0284c7";
  const edgeColor = opts.edgeColor || "#38bdf8";

  const grp = new THREE.Group();
  grp.name = "bimSelectionHighlight";

  const hlUserData = {
    excludeFromFit: true,
    excludeFromPick: true,
    isSelectionHighlight: true,
  };
  grp.userData = { ...hlUserData };

  const solidMat = new THREE.MeshLambertMaterial({
    color: new THREE.Color(fillColor),
    emissive: new THREE.Color(emissiveColor),
    emissiveIntensity: 0.42,
    transparent: true,
    opacity: 0.92,
    depthTest: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    polygonOffset: true,
    polygonOffsetFactor: -3,
    polygonOffsetUnits: -6,
  });

  const edgeMat = new THREE.LineBasicMaterial({
    color: new THREE.Color(edgeColor),
    transparent: true,
    opacity: 0.98,
    depthTest: true,
  });

  const addGeoPart = (target, geo, pos = null, rotY = 0) => {
    if (!geo || !geo.attributes?.position || geo.attributes.position.count === 0) {
      if (geo && typeof geo.dispose === "function") geo.dispose();
      return;
    }
    const mesh = new THREE.Mesh(geo, solidMat);
    mesh.renderOrder = 5;
    if (pos) mesh.position.set(pos[0], pos[1], pos[2]);
    if (rotY) mesh.rotation.y = rotY;
    mesh.userData = { ...hlUserData };
    target.add(mesh);

    const edgeGeo = new THREE.EdgesGeometry(geo, 24);
    const edges = new THREE.LineSegments(edgeGeo, edgeMat);
    edges.renderOrder = 6;
    if (pos) edges.position.set(pos[0], pos[1], pos[2]);
    if (rotY) edges.rotation.y = rotY;
    edges.userData = { ...hlUserData };
    target.add(edges);
  };

  const addFallbackBox = () => {
    if (!Array.isArray(el.min) || !Array.isArray(el.max)) return;
    const sx = Math.max(el.max[0] - el.min[0] + 0.04, 0.2);
    const sy = Math.max(el.max[1] - el.min[1] + 0.04, 0.2);
    const sz = Math.max(el.max[2] - el.min[2] + 0.04, 0.2);
    const geo = new THREE.BoxGeometry(sx, sy, sz);
    addGeoPart(grp, geo, [
      (el.min[0] + el.max[0]) / 2,
      (el.min[1] + el.max[1]) / 2,
      (el.min[2] + el.max[2]) / 2,
    ]);
  };

  const kind = el.isCovering ? "covering" : el.kind;

  if (kind === "wall") {
    if (Array.isArray(el.openings) && el.openings.length > 0) {
      const geo = buildWallExtrudeGeometry(el);
      addGeoPart(grp, geo, [el.x1, el.y0, el.y1], el.yawRad || 0);
    } else {
      const h = Math.max(
        0.05,
        el.heightM - BIM_ZFIGHT_CLEARANCE.wallBaseLift - BIM_ZFIGHT_CLEARANCE.wallTopInset
      );
      const t = Math.max(0.03, el.thicknessM - BIM_ZFIGHT_CLEARANCE.wallThickInset);
      const geo = new THREE.BoxGeometry(el.lengthM + 0.008, h + 0.008, t + 0.008);
      addGeoPart(
        grp,
        geo,
        [(el.x1 + el.x2) / 2, el.y0 + BIM_ZFIGHT_CLEARANCE.wallBaseLift + h / 2, (el.y1 + el.y2) / 2],
        el.yawRad || 0
      );
    }
  } else if (kind === "column") {
    const h = Math.max(0.05, el.heightM - BIM_ZFIGHT_CLEARANCE.colTopInset);
    const geo = new THREE.BoxGeometry(
      el.widthM + BIM_ZFIGHT_CLEARANCE.colProudPad + 0.008,
      h + 0.008,
      el.depthM + BIM_ZFIGHT_CLEARANCE.colProudPad + 0.008
    );
    const rotY = el.rotationDeg ? (-el.rotationDeg * Math.PI) / 180 : 0;
    addGeoPart(grp, geo, [el.center[0], el.y0 + h / 2, el.center[2]], rotY);
  } else if (kind === "beam" || kind === "tie_beam") {
    const len = Math.max(0.05, el.lengthM - BIM_ZFIGHT_CLEARANCE.beamSideInset);
    const d = Math.max(0.04, el.depthM - BIM_ZFIGHT_CLEARANCE.beamTopInset);
    const w = Math.max(0.04, el.widthM - BIM_ZFIGHT_CLEARANCE.beamSideInset);
    const geo = new THREE.BoxGeometry(len + 0.008, d + 0.008, w + 0.008);
    addGeoPart(grp, geo, [el.center[0], el.y0 + d / 2, el.center[2]], el.yawRad || 0);
  } else if (kind === "footing") {
    const geo = new THREE.BoxGeometry(el.widthM + 0.008, el.depthM + 0.008, el.lengthM + 0.008);
    const rotY = el.rotationDeg ? (-el.rotationDeg * Math.PI) / 180 : 0;
    addGeoPart(grp, geo, [el.center[0], el.center[1], el.center[2]], rotY);
  } else if (kind === "slab") {
    let slabYOffset = 0;
    if (opts.slabRenderYOffset !== undefined && Number.isFinite(Number(opts.slabRenderYOffset))) {
      slabYOffset = Number(opts.slabRenderYOffset);
    } else if (el.discipline === "structural" && !el.siteStructure && opts.bimSceneData) {
      const els = Array.isArray(opts.bimSceneData.elements) ? opts.bimSceneData.elements : [];
      const hasArchSlabOnFloor = els.some(
        (other) =>
          other.visible !== false &&
          !other.isCovering &&
          other.kind === "slab" &&
          !other.siteStructure &&
          other.discipline !== "structural" &&
          other.floorIndex === el.floorIndex
      );
      if (hasArchSlabOnFloor) slabYOffset = -BIM_ZFIGHT_CLEARANCE.structSlabDropY;
    }
    const geo = buildSlabExtrudeGeometry(el);
    addGeoPart(grp, geo, [el.center[0], el.y0 + slabYOffset, el.center[2]]);
  } else if (kind === "roof") {
    const geo = buildRoofGeometry(el);
    addGeoPart(grp, geo, [el.center[0], el.y0, el.center[2]]);
  } else if (kind === "stair") {
    const geo = buildStairGeometry(el);
    addGeoPart(grp, geo, [el.center[0], el.y0, el.center[2]]);
  } else if (kind === "covering") {
    if (el.coveringShape === "wall_band") {
      const sub = new THREE.Group();
      sub.position.set(
        el.x1 + el.normalM[0] * el.centerOffsetM,
        el.y0,
        el.y1 + el.normalM[1] * el.centerOffsetM
      );
      sub.rotation.y = el.yawRad || 0;
      sub.userData = { ...hlUserData };
      const rects = el.solidRects?.length ? el.solidRects : [[0, el.spanLenM, 0, el.bandHeightM]];
      for (const [u0, u1, v0, v1] of rects) {
        const w = u1 - u0;
        const h = v1 - v0;
        if (w < 0.005 || h < 0.005) continue;
        const geo = new THREE.BoxGeometry(w + 0.004, h + 0.004, el.thicknessM + 0.006);
        addGeoPart(sub, geo, [(u0 + u1) / 2, (v0 + v1) / 2, 0]);
      }
      if (sub.children.length > 0) grp.add(sub);
    } else if (el.coveringShape === "skirting_poly" && Array.isArray(el.polygonM) && el.polygonM.length >= 2) {
      const h = Math.max(0.02, el.yTop - el.y0);
      const pts = el.polygonM;
      for (let i = 0; i < pts.length; i++) {
        const [x1, y1] = pts[i];
        const [x2, y2] = pts[(i + 1) % pts.length];
        const len = Math.hypot(x2 - x1, y2 - y1);
        if (len < 1e-4) continue;
        const geo = new THREE.BoxGeometry(len + 0.004, h + 0.004, el.thicknessM + 0.006);
        addGeoPart(
          grp,
          geo,
          [(x1 + x2) / 2, (el.y0 + el.yTop) / 2, (y1 + y2) / 2],
          Math.atan2(-(y2 - y1), x2 - x1)
        );
      }
    } else if (Array.isArray(el.polygonM) && el.polygonM.length >= 3) {
      const geo = buildCoveringPolygonGeometry(el);
      addGeoPart(grp, geo, [el.center[0], el.y0, el.center[2]]);
    }
  } else if (kind === "landscape") {
    if (Array.isArray(el.polylineM) && el.polylineM.length >= 2) {
      const geo = buildPolylineStripGeometry(el);
      addGeoPart(grp, geo);
    } else if (Array.isArray(el.polygon3dM) && el.polygon3dM.length >= 3) {
      const geo = buildSlopedPolygonGeometry(el);
      addGeoPart(grp, geo, [el.center[0], el.y0 + BIM_ZFIGHT_CLEARANCE.siteRampLift, el.center[2]]);
    } else if (Array.isArray(el.polygonM) && el.polygonM.length >= 3) {
      const geo = buildSlabExtrudeGeometry(el);
      addGeoPart(grp, geo, [el.center[0], el.y0, el.center[2]]);
    } else {
      addFallbackBox();
    }
  }

  if (grp.children.length === 0) {
    addFallbackBox();
  }

  grp.traverse((child) => {
    child.userData = { ...child.userData, ...hlUserData };
  });

  return grp;
}
