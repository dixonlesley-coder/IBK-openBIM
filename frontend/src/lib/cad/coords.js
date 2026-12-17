// Pure CAD coordinate projections, unit conversions, formatting, and ACI color resolution.
// Zero DOM, React, or Vite-only dependencies (works in Node and browser).

export const UNIT_METERS = Object.freeze({
  mm: 0.001,
  cm: 0.01,
  m: 1,
  in: 0.0254,
  ft: 0.3048,
});

export const METERS_PER_FOOT = 0.3048;
export const FEET_PER_METER = 1 / 0.3048;
export const SQFT_PER_M2 = FEET_PER_METER * FEET_PER_METER;

export const INSUNITS_TO_CODE = Object.freeze({
  1: "in",
  2: "ft",
  4: "mm",
  5: "cm",
  6: "m",
});

export const CODE_TO_INSUNITS = Object.freeze({
  in: 1,
  ft: 2,
  mm: 4,
  cm: 5,
  m: 6,
});

export const ACI_BYBLOCK = 0;
export const ACI_BYLAYER = 256;

// Canonical 256-color AutoCAD Color Index (ACI) palette (#RRGGBB, indices 0..255).
export const ACI_PALETTE = Object.freeze([
  "#000000", "#FF0000", "#FFFF00", "#00FF00", "#00FFFF", "#0000FF", "#FF00FF", "#FFFFFF",
  "#808080", "#C0C0C0", "#FF0000", "#FF7F7F", "#A50000", "#A55252", "#7F0000", "#7F3F3F",
  "#4C0000", "#4C2626", "#260000", "#261313", "#FF3F00", "#FF9F7F", "#A52900", "#A56752",
  "#7F1F00", "#7F4F3F", "#4C1300", "#4C2F26", "#260900", "#261713", "#FF7F00", "#FFBF7F",
  "#A55200", "#A57C52", "#7F3F00", "#7F5F3F", "#4C2600", "#4C3926", "#261300", "#261C13",
  "#FFBF00", "#FFDF7F", "#A57C00", "#A59152", "#7F5F00", "#7F6F3F", "#4C3900", "#4C4226",
  "#261C00", "#262113", "#FFFF00", "#FFFF7F", "#A5A500", "#A5A552", "#7F7F00", "#7F7F3F",
  "#4C4C00", "#4C4C26", "#262600", "#262613", "#BFFF00", "#DFFF7F", "#7CA500", "#91A552",
  "#5F7F00", "#6F7F3F", "#394C00", "#424C26", "#1C2600", "#212613", "#7FFF00", "#BFFF7F",
  "#52A500", "#7CA552", "#3F7F00", "#5F7F3F", "#264C00", "#394C26", "#132600", "#1C2613",
  "#3FFF00", "#9FFF7F", "#29A500", "#67A552", "#1F7F00", "#4F7F3F", "#134C00", "#2F4C26",
  "#092600", "#172613", "#00FF00", "#7FFF7F", "#00A500", "#52A552", "#007F00", "#3F7F3F",
  "#004C00", "#264C26", "#002600", "#132613", "#00FF3F", "#7FFF9F", "#00A529", "#52A567",
  "#007F1F", "#3F7F4F", "#004C13", "#264C2F", "#002609", "#135817", "#00FF7F", "#7FFFBF",
  "#00A552", "#52A57C", "#007F3F", "#3F7F5F", "#004C26", "#264C39", "#002613", "#13581C",
  "#00FFBF", "#7FFFDF", "#00A57C", "#52A591", "#007F5F", "#3F7F6F", "#004C39", "#264C42",
  "#00261C", "#135858", "#00FFFF", "#7FFFFF", "#00A5A5", "#52A5A5", "#007F7F", "#3F7F7F",
  "#004C4C", "#264C4C", "#002626", "#135858", "#00BFFF", "#7FDFFF", "#007CA5", "#5291A5",
  "#005F7F", "#3F6F7F", "#00394C", "#26427E", "#001C26", "#135858", "#007FFF", "#7FBFFF",
  "#0052A5", "#527CA5", "#003F7F", "#3F5F7F", "#00264C", "#26397E", "#001326", "#131C58",
  "#003FFF", "#7F9FFF", "#0029A5", "#5267A5", "#001F7F", "#3F4F7F", "#00134C", "#262F7E",
  "#000926", "#131758", "#0000FF", "#7F7FFF", "#0000A5", "#5252A5", "#00007F", "#3F3F7F",
  "#00004C", "#26267E", "#000026", "#131358", "#3F00FF", "#9F7FFF", "#2900A5", "#6752A5",
  "#1F007F", "#4F3F7F", "#13004C", "#2F267E", "#090026", "#171358", "#7F00FF", "#BF7FFF",
  "#5200A5", "#7C52A5", "#3F007F", "#5F3F7F", "#26004C", "#39267E", "#130026", "#1C1358",
  "#BF00FF", "#DF7FFF", "#7C00A5", "#9152A5", "#5F007F", "#6F3F7F", "#39004C", "#42264C",
  "#1C0026", "#581358", "#FF00FF", "#FF7FFF", "#A500A5", "#A552A5", "#7F007F", "#7F3F7F",
  "#4C004C", "#4C264C", "#260026", "#581358", "#FF00BF", "#FF7FDF", "#A5007C", "#A55291",
  "#7F005F", "#7F3F6F", "#4C0039", "#4C2642", "#26001C", "#581358", "#FF007F", "#FF7FBF",
  "#A50052", "#A5527C", "#7F003F", "#7F3F5F", "#4C0026", "#4C2639", "#260013", "#58131C",
  "#FF003F", "#FF7F9F", "#A50029", "#A55267", "#7F001F", "#7F3F4F", "#4C0013", "#4C262F",
  "#260009", "#581317", "#000000", "#656565", "#666666", "#999999", "#CCCCCC", "#FFFFFF",
]);

function frameSpan(frame) {
  const minX = Number(frame?.minX) || 0;
  const minY = Number(frame?.minY) || 0;
  const maxX = Number(frame?.maxX);
  const maxY = Number(frame?.maxY);
  const w = Number.isFinite(maxX) && maxX !== minX ? maxX - minX : 1;
  const h = Number.isFinite(maxY) && maxY !== minY ? maxY - minY : 1;
  return { minX, minY, w, h };
}

/**
 * Resolve meters-per-unit from a unit code string or scene `units` record.
 */
export function metersPerUnit(units) {
  if (typeof units === "number" && Number.isFinite(units) && units > 0) return units;
  if (typeof units === "string") return UNIT_METERS[units] ?? UNIT_METERS.mm;
  const explicit = Number(units?.meters_per_unit);
  if (Number.isFinite(explicit) && explicit > 0) return explicit;
  return UNIT_METERS[units?.code] ?? UNIT_METERS.mm;
}

/**
 * CAD world (Y-up) -> normalized [0..1] sheet space (Y-down, matching TakeoffCanvas verts_norm).
 * Supports both worldToNorm(wx, wy, frame) and worldToNorm([wx, wy], frame).
 */
export function worldToNorm(wx, wy, frame) {
  if (Array.isArray(wx)) {
    frame = wy;
    wy = wx[1];
    wx = wx[0];
  }
  const { minX, minY, w, h } = frameSpan(frame);
  return [(wx - minX) / w, 1.0 - (wy - minY) / h];
}

/**
 * Normalized [0..1] sheet space (Y-down) -> CAD world (Y-up).
 * Supports both normToWorld(nx, ny, frame) and normToWorld([nx, ny], frame).
 */
export function normToWorld(nx, ny, frame) {
  if (Array.isArray(nx)) {
    frame = ny;
    ny = nx[1];
    nx = nx[0];
  }
  const { minX, minY, w, h } = frameSpan(frame);
  return [minX + nx * w, minY + (1.0 - ny) * h];
}

/**
 * CAD world (Y-up) -> logical sheet pixel coordinates (Y-down).
 * Supports both worldToLogical(wx, wy, frame, viewport) and worldToLogical([wx, wy], frame, viewport).
 */
export function worldToLogical(wx, wy, frame, viewport) {
  if (Array.isArray(wx)) {
    viewport = frame;
    frame = wy;
    wy = wx[1];
    wx = wx[0];
  }
  const [nx, ny] = worldToNorm(wx, wy, frame);
  const lw = Number(viewport?.logical_w) || 1;
  const lh = Number(viewport?.logical_h) || 1;
  return [nx * lw, ny * lh];
}

/**
 * Logical sheet pixel coordinates (Y-down) -> CAD world (Y-up).
 * Supports both logicalToWorld(lx, ly, frame, viewport) and logicalToWorld([lx, ly], frame, viewport).
 */
export function logicalToWorld(lx, ly, frame, viewport) {
  if (Array.isArray(lx)) {
    viewport = frame;
    frame = ly;
    ly = lx[1];
    lx = lx[0];
  }
  const lw = Number(viewport?.logical_w) || 1;
  const lh = Number(viewport?.logical_h) || 1;
  return normToWorld(lx / lw, ly / lh, frame);
}

/**
 * CAD world (Y-up) -> screen/stage CSS pixel coordinates given TakeoffCanvas transform `tf` ({ x, y, scale|s, xOffset? }).
 * Supports both worldToScreen(wx, wy, frame, viewport, tf) and worldToScreen([wx, wy], frame, viewport, tf).
 */
export function worldToScreen(wx, wy, frame, viewport, tf) {
  if (Array.isArray(wx)) {
    tf = viewport;
    viewport = frame;
    frame = wy;
    wy = wx[1];
    wx = wx[0];
  }
  const [lx, ly] = worldToLogical(wx, wy, frame, viewport);
  const s = Number(tf?.scale ?? tf?.s ?? 1) || 1;
  const tx = Number(tf?.x) || 0;
  const ty = Number(tf?.y) || 0;
  const xOff = Number(tf?.xOffset) || 0;
  return [(lx + xOff) * s + tx, ly * s + ty];
}

/**
 * Screen/stage CSS pixel coordinates -> CAD world (Y-up) given `tf` ({ x, y, scale|s, xOffset? }).
 * Supports both screenToWorld(sx, sy, frame, viewport, tf) and screenToWorld([sx, sy], frame, viewport, tf).
 */
export function screenToWorld(sx, sy, frame, viewport, tf) {
  if (Array.isArray(sx)) {
    tf = viewport;
    viewport = frame;
    frame = sy;
    sy = sx[1];
    sx = sx[0];
  }
  const s = Number(tf?.scale ?? tf?.s ?? 1) || 1;
  const tx = Number(tf?.x) || 0;
  const ty = Number(tf?.y) || 0;
  const xOff = Number(tf?.xOffset) || 0;
  const lx = (sx - tx) / s - xOff;
  const ly = (sy - ty) / s;
  return logicalToWorld(lx, ly, frame, viewport);
}

/**
 * Exact physical feet per logical pixel for the CAD frame/viewport/units contract:
 *   units_per_px = (frame.maxX - frame.minX) * units.meters_per_unit * (1 / 0.3048) / viewport.logical_w
 */
export function computeUnitsPerPx(frame, viewport, units) {
  const spanX = Math.max(0, (Number(frame?.maxX) || 0) - (Number(frame?.minX) || 0));
  const mPerUnit = metersPerUnit(units);
  const lw = Number(viewport?.logical_w) || 1;
  return (spanX * mPerUnit * FEET_PER_METER) / lw;
}

/**
 * Convert scalar length between supported CAD unit codes (`mm`, `cm`, `m`, `in`, `ft`).
 */
export function convertUnits(val, fromCode, toCode) {
  if (!Number.isFinite(val)) return NaN;
  if (fromCode === toCode) return val;
  const fromM = UNIT_METERS[fromCode];
  const toM = UNIT_METERS[toCode];
  if (!fromM) throw new Error(`Unsupported source unit code: ${fromCode}`);
  if (!toM) throw new Error(`Unsupported target unit code: ${toCode}`);
  return (val * fromM) / toM;
}

function trimFixed(val, decimals) {
  const n = Number(val);
  if (!Number.isFinite(n)) return "";
  const r = Number(n.toFixed(decimals));
  return String(Object.is(r, -0) ? 0 : r);
}

/**
 * Format a CAD world-space length in human-readable CAD notation.
 */
export function formatCadLength(worldLen, unitsCode = "mm", opts = {}) {
  if (!Number.isFinite(worldLen)) return "";
  const code = UNIT_METERS[unitsCode] ? unitsCode : "mm";
  if (code === "ft" && !opts.decimal) {
    const sign = worldLen < 0 ? "-" : "";
    const abs = Math.abs(worldLen);
    let ft = Math.floor(abs + 1e-9);
    const totalIn = (abs - ft) * 12;
    let wholeIn = Math.floor(totalIn + 1e-9);
    const frac = totalIn - wholeIn;
    if (frac >= 0.96875) { wholeIn += 1; }
    if (wholeIn >= 12) { ft += 1; wholeIn = 0; }
    if (opts.precision != null && opts.precision > 0) {
      const decIn = Number(((abs - Math.floor(abs + 1e-9)) * 12).toFixed(opts.precision));
      return decIn >= 12 ? `${sign}${ft + 1}'-0"` : `${sign}${Math.floor(abs + 1e-9)}'-${decIn}"`;
    }
    return `${sign}${ft}'-${wholeIn}"`;
  }
  const decimals = opts.precision ?? (code === "mm" ? 1 : code === "cm" ? 2 : code === "m" ? 3 : 2);
  if (code === "in" && !opts.explicitSuffix) return `${trimFixed(worldLen, decimals)}"`;
  return `${trimFixed(worldLen, decimals)} ${code}`;
}

/**
 * Format a CAD world-space area (converts mm²/cm² -> m², in² -> SF unless opts.rawUnit is true).
 */
export function formatCadArea(worldArea, unitsCode = "mm", opts = {}) {
  if (!Number.isFinite(worldArea)) return "";
  const code = UNIT_METERS[unitsCode] ? unitsCode : "mm";
  if (opts.rawUnit) {
    const dec = opts.precision ?? 2;
    return `${trimFixed(worldArea, dec)} ${code}²`;
  }
  if (code === "mm" || code === "cm" || code === "m") {
    const mPerU = UNIT_METERS[code];
    const m2 = worldArea * mPerU * mPerU;
    const dec = opts.precision ?? 2;
    return `${trimFixed(m2, dec)} m²`;
  }
  // in or ft -> SF
  const sf = code === "in" ? worldArea / 144 : worldArea;
  const dec = opts.precision ?? 2;
  return `${trimFixed(sf, dec)} ${opts.unitLabel || "SF"}`;
}

function normHex(color) {
  if (typeof color !== "string") return null;
  const s = color.trim();
  if (/^#[0-9a-fA-F]{6}$/.test(s)) return s.toUpperCase();
  if (/^#[0-9a-fA-F]{3}$/.test(s)) {
    return `#${s[1]}${s[1]}${s[2]}${s[2]}${s[3]}${s[3]}`.toUpperCase();
  }
  if (/^[0-9a-fA-F]{6}$/.test(s)) return `#${s}`.toUpperCase();
  return null;
}

/**
 * Lookup an ACI index (1..255) in the palette with ACI 7 contrast swap.
 */
export function aciToHex(aci, darkMode = true) {
  const idx = Math.abs(Math.trunc(Number(aci)));
  if (!Number.isFinite(idx) || idx === 7 || idx === 0 || idx === 256) {
    return darkMode ? "#FFFFFF" : "#111827";
  }
  if (idx >= 1 && idx <= 255) return ACI_PALETTE[idx];
  return darkMode ? "#FFFFFF" : "#111827";
}

/**
 * Normalize a scene's layers array/object/Map into a Map<name, layer>.
 */
export function buildLayerMap(layers) {
  if (layers instanceof Map) return layers;
  const map = new Map();
  if (Array.isArray(layers)) {
    for (const l of layers) if (l && l.name != null) map.set(l.name, l);
  } else if (layers && typeof layers === "object") {
    for (const [k, v] of Object.entries(layers)) {
      if (v && typeof v === "object") map.set(v.name ?? k, v);
    }
  }
  return map;
}

export function getLayerRecord(layerMap, layerName) {
  if (!layerMap || layerName == null) return null;
  if (layerMap instanceof Map) return layerMap.get(layerName) ?? null;
  return layerMap[layerName] ?? null;
}

export function isLayerVisible(layer) {
  if (!layer) return true;
  if (layer.on === false || layer.frozen === true) return false;
  if (typeof layer.aci === "number" && layer.aci < 0) return false;
  return true;
}

export function isLayerLocked(layer) {
  return Boolean(layer?.locked);
}

export function isEntityVisible(entity, layerMap) {
  if (!entity || entity.visible === false) return false;
  if (!layerMap) return true;
  const layer = getLayerRecord(layerMap, entity.layer);
  return isLayerVisible(layer);
}

export function isEntityLocked(entity, layerMap) {
  if (!entity || !layerMap) return false;
  return isLayerLocked(getLayerRecord(layerMap, entity.layer));
}

/**
 * Resolve final display hex color for a CAD entity:
 *   - Explicit hex override on entity wins
 *   - BYLAYER (aci === 256 or null) inherits layer hex or layer aci
 *   - BYBLOCK (aci === 0) inherits blockParent color/aci, falling back to layer / ACI 7
 *   - ACI 7 swaps contrast: #FFFFFF on dark, #111827 on light
 */
export function resolveEntityColor(entity, layerMap = null, darkMode = true, blockParent = null) {
  const entHex = normHex(entity?.color);
  if (entHex) return entHex;

  let aci = entity?.aci;
  if (aci === ACI_BYBLOCK) {
    if (blockParent) {
      const parentHex = normHex(blockParent.color);
      if (parentHex) return parentHex;
      if (blockParent.aci != null && blockParent.aci !== ACI_BYBLOCK && blockParent.aci !== ACI_BYLAYER) {
        return aciToHex(blockParent.aci, darkMode);
      }
      const pLayer = getLayerRecord(layerMap, blockParent.layer ?? entity?.layer);
      const pLayerHex = normHex(pLayer?.color);
      if (pLayerHex) return pLayerHex;
      if (pLayer?.aci != null) return aciToHex(pLayer.aci, darkMode);
    }
    aci = ACI_BYLAYER;
  }

  if (aci == null || aci === ACI_BYLAYER) {
    const layer = getLayerRecord(layerMap, entity?.layer);
    const layerHex = normHex(layer?.color);
    if (layerHex) return layerHex;
    aci = layer?.aci ?? 7;
  }

  return aciToHex(aci, darkMode);
}
