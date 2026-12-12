// Pure 3D BIM scene data & Three.js geometry builder — testable in Node (no DOM/React imports).
//
// Axis contract (matches frontend/src/lib/scene3dMep.js & backend/mep_ifc/mesh_cache.py):
//   World +X = east / plan x_m
//   World +Y = vertical UP (meters = level.elevation_m + z_offset_m)
//   World +Z = south / plan y_m
import * as THREE from "three";

export const BIM_DISCIPLINES = ["architectural", "structural", "mep"];

export const BIM_COLORS = {
  wall: "#d8dce3",
  wallEdge: "#64748b",
  doorLeaf: "#9a6b3e",
  doorFrame: "#5c3d22",
  windowGlass: "#7dd3fc",
  windowFrame: "#475569",
  slabArch: "#cbd5e1",
  slabStruct: "#94a3b8",
  column: "#64748b",
  beam: "#475569",
  tie_beam: "#52525b",
  footing: "#57534e",
  structEdge: "#1e293b",
  proposalEdge: "#f59e0b",
  selectedEmissive: "#0ea5e9",
  gridLine: "#0e636b",
  gridBubble: "#38bdf8",
};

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

function normalizeElement(el, levelsInfo) {
  if (!el || typeof el !== "object") return null;
  const id = String(el.id || "");
  const kind = String(el.kind || "").toLowerCase();
  if (!id || !kind) return null;

  const discipline = normalizeDiscipline(el);
  const rawFi = explicitFiniteNum(el.floor_index);
  const floorIndex = rawFi !== null ? Math.trunc(rawFi) : levelsInfo.groundIndex;
  const baseElev = levelsInfo.floorElevationM(floorIndex);
  const floorH = levelsInfo.floorHeightM(floorIndex);
  const rawZOff = explicitFiniteNum(el.z_offset_m);
  const reviewed = el.reviewed !== false;
  const manualEdit = Boolean(el.manual_edit);
  const code = String(el.code || el.tag || "");
  const name = String(el.name || code || id);

  const common = {
    id,
    kind,
    discipline,
    name,
    code,
    tag: String(el.tag || ""),
    floorIndex,
    baseElevM: baseElev,
    zOffsetM: rawZOff ?? 0,
    reviewed,
    manualEdit,
    concreteGrade: el.concrete_grade ? String(el.concrete_grade) : "",
    rebarCode: el.rebar_code ? String(el.rebar_code) : "",
    material: el.material ? String(el.material) : "",
    source: String(el.source || ""),
    sourceSheet: String(el.source_sheet || ""),
    raw: el,
  };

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
      y0,
      yTop,
      center: [x, y0 + depthM / 2, y],
      min: [x - r, y0, y - r],
      max: [x + r, yTop, y + r],
    };
  }

  if (kind === "slab") {
    const polygonM = normalizePolygon(el.polygon_m);
    if (polygonM.length < 3) return null;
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
    return {
      ...common,
      zOffsetM,
      polygonM,
      thicknessM,
      y0,
      yTop,
      center: [cx, (y0 + yTop) / 2, cz],
      min: [minX, y0, minZ],
      max: [maxX, yTop, maxZ],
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
export function buildBimSceneData(bimModel = null, { visibleFloors = null, visibleDisciplines = null, showGrids = true } = {}) {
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
    unreviewed: 0,
    walls: 0,
    openings: 0,
    columns: 0,
    beams: 0,
    tieBeams: 0,
    footings: 0,
    slabs: 0,
    grids: 0,
  };

  for (const raw of rawElements) {
    const desc = normalizeElement(raw, levelsInfo);
    if (!desc) continue;
    allElements.push(desc);
    byId.set(desc.id, desc);

    counts.total++;
    if (desc.discipline === "structural") counts.structural++;
    else counts.architectural++;
    if (!desc.reviewed) counts.unreviewed++;
    if (desc.kind === "wall") {
      counts.walls++;
      counts.openings += desc.openings.length;
    } else if (desc.kind === "column") counts.columns++;
    else if (desc.kind === "beam") counts.beams++;
    else if (desc.kind === "tie_beam") counts.tieBeams++;
    else if (desc.kind === "footing") counts.footings++;
    else if (desc.kind === "slab") counts.slabs++;

    const floorOk = !floorSet || floorSet.has(desc.floorIndex);
    const discOk = !discSet || discSet.has(desc.discipline);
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

  if (kind === "column" || kind === "footing") {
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
  if (kind === "slab" && Array.isArray(el.polygon_m)) {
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

function makeBimMat(color, { opacity = 1, wireframe = false, doubleSide = false, selected = false, roughness = 0.6, metalness = 0.08 } = {}) {
  const clamped = Math.max(0.05, Math.min(1, opacity));
  const transparent = clamped < 0.995;
  return new THREE.MeshStandardMaterial({
    color: new THREE.Color(color),
    roughness,
    metalness,
    transparent,
    opacity: clamped,
    depthWrite: !transparent,
    wireframe: Boolean(wireframe),
    side: doubleSide || transparent ? THREE.DoubleSide : THREE.FrontSide,
    emissive: selected ? new THREE.Color(BIM_COLORS.selectedEmissive) : new THREE.Color(0x000000),
    emissiveIntensity: selected ? 0.35 : 0,
  });
}

function makePickUserData(el) {
  return {
    bimPick: true,
    bimId: el.id,
    kind: el.kind,
    discipline: el.discipline,
    code: el.code || el.tag || "",
    floorIndex: el.floorIndex,
    reviewed: el.reviewed,
  };
}

function addOutline(mesh, geo, color, opacity = 0.65) {
  const edges = new THREE.LineSegments(
    new THREE.EdgesGeometry(geo, 28),
    new THREE.LineBasicMaterial({
      color: new THREE.Color(color),
      transparent: opacity < 1,
      opacity,
    })
  );
  edges.userData.excludeFromPick = true;
  mesh.add(edges);
}

/**
 * Builds a wall Group at (x1, y0, y1) rotated along (x1,y1)->(x2,y2),
 * with genuine rectangular cutouts (notched bottom for floor-level doors,
 * THREE.Shape holes for windows/elevated openings), door frames/leaves,
 * and semi-transparent window glazing.
 */
function buildWallGroup(el, { baseOpacity, wireframe, selected }) {
  const grp = new THREE.Group();
  grp.name = `bimWall_${el.id}`;
  grp.position.set(el.x1, el.y0, el.y1);
  grp.rotation.y = el.yawRad;
  grp.userData = makePickUserData(el);

  const effOpacity = el.reviewed ? baseOpacity : Math.min(baseOpacity, 0.55) * 0.85;
  const pickUD = makePickUserData(el);

  // Separate floor-level door notches (sill <= 0.015) from interior rectangular holes (windows / elevated openings)
  const floorNotches = [];
  const interiorHoles = [];
  for (const op of el.openings) {
    if (op.v0 <= 0.015 && op.v1 < el.heightM - 0.01) {
      floorNotches.push(op);
    } else {
      interiorHoles.push(op);
    }
  }

  // Outer wall contour in local (u in [0..L], v in [0..H])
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

  // Rectangular holes for windows and elevated openings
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
  // Center extrusion symmetrically on local Z = 0
  wallGeo.translate(0, 0, -el.thicknessM / 2);

  const wallMat = makeBimMat(BIM_COLORS.wall, {
    opacity: effOpacity,
    wireframe,
    selected,
    roughness: 0.72,
    metalness: 0.05,
  });
  const wallMesh = new THREE.Mesh(wallGeo, wallMat);
  wallMesh.userData = { ...pickUD, subPart: "wallBody" };
  addOutline(
    wallMesh,
    wallGeo,
    el.reviewed ? BIM_COLORS.wallEdge : BIM_COLORS.proposalEdge,
    el.reviewed ? 0.5 : 0.9
  );
  grp.add(wallMesh);

  // Build door leaves/frames and window frames/glazing inside each opening
  const frameDepth = el.thicknessM + 0.02;
  const frameThick = 0.045;
  for (const op of el.openings) {
    const opMidU = (op.u0 + op.u1) / 2;
    const opMidV = (op.v0 + op.v1) / 2;
    const opW = op.widthM;
    const opH = op.heightM;

    if (op.kind === "door") {
      const frameMat = makeBimMat(BIM_COLORS.doorFrame, {
        opacity: el.reviewed ? Math.min(1, effOpacity + 0.15) : effOpacity,
        wireframe,
        selected,
        roughness: 0.65,
      });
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
      const leafMat = makeBimMat(BIM_COLORS.doorLeaf, {
        opacity: el.reviewed ? Math.min(1, effOpacity + 0.1) : effOpacity,
        wireframe,
        selected,
        roughness: 0.55,
      });
      const leafGeo = new THREE.BoxGeometry(leafW, leafH, 0.045);
      const leaf = new THREE.Mesh(leafGeo, leafMat);
      leaf.position.set(opMidU, op.v0 + leafH / 2, 0);
      leaf.userData = { ...pickUD, subPart: "doorLeaf", openingId: op.id };
      addOutline(leaf, leafGeo, BIM_COLORS.doorFrame, 0.55);

      grp.add(leftJamb, rightJamb, header, leaf);
    } else {
      // Window frame (sill, head, left/right mullions)
      const frameMat = makeBimMat(BIM_COLORS.windowFrame, {
        opacity: el.reviewed ? Math.min(1, effOpacity + 0.15) : effOpacity,
        wireframe,
        selected,
        roughness: 0.4,
        metalness: 0.35,
      });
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
      const glassMat = makeBimMat(BIM_COLORS.windowGlass, {
        opacity: Math.min(0.38, effOpacity * 0.55),
        wireframe,
        doubleSide: true,
        selected,
        roughness: 0.12,
        metalness: 0.2,
      });
      const glass = new THREE.Mesh(new THREE.BoxGeometry(glassW, glassH, 0.02), glassMat);
      glass.position.set(opMidU, opMidV, 0);
      glass.userData = { ...pickUD, subPart: "windowGlass", openingId: op.id };

      grp.add(sill, head, leftM, rightM, glass);
    }
  }

  return grp;
}

function buildColumnMesh(el, { baseOpacity, wireframe, selected }) {
  const effOpacity = el.reviewed ? baseOpacity : Math.min(baseOpacity, 0.55) * 0.85;
  const geo = new THREE.BoxGeometry(el.widthM, el.heightM, el.depthM);
  const mat = makeBimMat(BIM_COLORS.column, {
    opacity: effOpacity,
    wireframe,
    selected,
    roughness: 0.65,
    metalness: 0.1,
  });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = `bimColumn_${el.id}`;
  mesh.position.set(el.center[0], el.center[1], el.center[2]);
  if (el.rotationDeg) mesh.rotation.y = (-el.rotationDeg * Math.PI) / 180;
  mesh.userData = makePickUserData(el);
  addOutline(
    mesh,
    geo,
    el.reviewed ? BIM_COLORS.structEdge : BIM_COLORS.proposalEdge,
    el.reviewed ? 0.7 : 0.95
  );
  return mesh;
}

function buildBeamMesh(el, { baseOpacity, wireframe, selected }) {
  const effOpacity = el.reviewed ? baseOpacity : Math.min(baseOpacity, 0.55) * 0.85;
  const geo = new THREE.BoxGeometry(el.lengthM, el.depthM, el.widthM);
  const color = el.kind === "tie_beam" ? BIM_COLORS.tie_beam : BIM_COLORS.beam;
  const mat = makeBimMat(color, {
    opacity: effOpacity,
    wireframe,
    selected,
    roughness: 0.62,
    metalness: 0.12,
  });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = `bimBeam_${el.id}`;
  mesh.position.set(el.center[0], el.center[1], el.center[2]);
  mesh.rotation.y = el.yawRad;
  mesh.userData = makePickUserData(el);
  addOutline(
    mesh,
    geo,
    el.reviewed ? BIM_COLORS.structEdge : BIM_COLORS.proposalEdge,
    el.reviewed ? 0.72 : 0.95
  );
  return mesh;
}

function buildFootingMesh(el, { baseOpacity, wireframe, selected }) {
  const effOpacity = el.reviewed ? baseOpacity : Math.min(baseOpacity, 0.55) * 0.85;
  const geo = new THREE.BoxGeometry(el.widthM, el.depthM, el.lengthM);
  const mat = makeBimMat(BIM_COLORS.footing, {
    opacity: effOpacity,
    wireframe,
    selected,
    roughness: 0.78,
    metalness: 0.05,
  });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = `bimFooting_${el.id}`;
  mesh.position.set(el.center[0], el.center[1], el.center[2]);
  if (el.rotationDeg) mesh.rotation.y = (-el.rotationDeg * Math.PI) / 180;
  mesh.userData = makePickUserData(el);
  addOutline(
    mesh,
    geo,
    el.reviewed ? BIM_COLORS.structEdge : BIM_COLORS.proposalEdge,
    el.reviewed ? 0.7 : 0.95
  );
  return mesh;
}

function buildSlabMesh(el, { baseOpacity, wireframe, selected }) {
  const effOpacity = el.reviewed ? baseOpacity : Math.min(baseOpacity, 0.55) * 0.85;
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

  const geo = new THREE.ExtrudeGeometry(shape, {
    depth: el.thicknessM,
    bevelEnabled: false,
    curveSegments: 1,
  });
  geo.rotateX(-Math.PI / 2);

  const color = el.discipline === "structural" ? BIM_COLORS.slabStruct : BIM_COLORS.slabArch;
  const mat = makeBimMat(color, {
    opacity: Math.min(effOpacity, el.discipline === "structural" ? effOpacity * 0.82 : effOpacity * 0.72),
    wireframe,
    doubleSide: true,
    selected,
    roughness: 0.75,
    metalness: 0.06,
  });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = `bimSlab_${el.id}`;
  mesh.position.set(cx, el.y0, cz);
  mesh.userData = makePickUserData(el);
  addOutline(
    mesh,
    geo,
    el.reviewed ? BIM_COLORS.wallEdge : BIM_COLORS.proposalEdge,
    el.reviewed ? 0.55 : 0.9
  );
  return mesh;
}

function buildGridsGroup(grids) {
  const grp = new THREE.Group();
  grp.name = "bimGrids";
  grp.userData = { excludeFromFit: true, discipline: "grids" };
  if (!grids.length) return grp;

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

  for (const g of grids) {
    if (!g.visible) continue;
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

/**
 * Builds a complete Three.js Group containing Architectural elements (walls with
 * door/window cutouts, slabs), Structural elements (columns, beams, tie beams,
 * footings, slabs), and Structural Grids (IfcGrid lines on the ground plane).
 *
 * Accepts either a raw `bimModel` object or pre-computed `buildBimSceneData(...)` output.
 */
export function buildBimThreeGroup(bimModelOrData, opts = {}) {
  const {
    visibleFloors = null,
    visibleDisciplines = null,
    showGrids = true,
    archOpacity = 0.72,
    structOpacity = 0.92,
    wireframe = false,
    selectedBimId = null,
  } = opts || {};

  const sceneData = bimModelOrData?.__isBimSceneData
    ? bimModelOrData
    : buildBimSceneData(bimModelOrData, { visibleFloors, visibleDisciplines, showGrids });

  const root = new THREE.Group();
  root.name = "bimRoot";
  root.userData = { bimRoot: true, sceneData };

  const archGroup = new THREE.Group();
  archGroup.name = "bimArchitectural";
  archGroup.userData = { discipline: "architectural" };

  const structGroup = new THREE.Group();
  structGroup.name = "bimStructural";
  structGroup.userData = { discipline: "structural" };

  for (const el of sceneData.elements) {
    if (!el.visible) continue;
    const isStruct = el.discipline === "structural";
    const baseOpacity = isStruct ? structOpacity : archOpacity;
    const selected = Boolean(selectedBimId && el.id === selectedBimId);
    const buildOpts = { baseOpacity, wireframe, selected };

    let obj = null;
    if (el.kind === "wall") obj = buildWallGroup(el, buildOpts);
    else if (el.kind === "column") obj = buildColumnMesh(el, buildOpts);
    else if (el.kind === "beam" || el.kind === "tie_beam") obj = buildBeamMesh(el, buildOpts);
    else if (el.kind === "footing") obj = buildFootingMesh(el, buildOpts);
    else if (el.kind === "slab") obj = buildSlabMesh(el, buildOpts);

    if (obj) {
      if (isStruct) structGroup.add(obj);
      else archGroup.add(obj);
    }
  }

  const gridsGroup = buildGridsGroup(showGrids ? sceneData.grids : []);
  root.add(archGroup, structGroup, gridsGroup);
  return root;
}
