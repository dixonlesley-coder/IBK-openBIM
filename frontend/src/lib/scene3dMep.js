// Pure 3D MEP scene data & Three.js geometry builder — testable in Node (no DOM/React imports).
//
// Axis contract (matches frontend/src/lib/scene3d.js & backend/mep_ifc/mesh_cache.py):
//   World +X = east / sheet +x (meters = node.x * meters_per_px)
//   World +Y = vertical UP (meters = level_elevation + role_offset + node.z_offset_m)
//   World +Z = south / sheet +y (meters = node.y * meters_per_px)
import * as THREE from "three";

export const ALL_SERVICES = [
  "coldWater",
  "hotWater",
  "drainage",
  "vent",
  "rainwater",
  "duct",
  "returnAir",
  "exhaust",
  "fireSprinkler",
  "fireHydrant",
];

// Matches backend/mep_engine/report/riser_layout.py _SERVICE_META
export const SERVICE_COLORS = {
  coldWater: "#2563eb",
  hotWater: "#ea580c",
  drainage: "#92400e",
  vent: "#16a34a",
  rainwater: "#0891b2",
  duct: "#0d9488",
  returnAir: "#7c3aed",
  exhaust: "#64748b",
  fireSprinkler: "#dc2626",
  fireHydrant: "#991b1b",
};

export const SERVICE_LABELS = {
  coldWater: { name: "Cold Water", code: "CW" },
  hotWater: { name: "Hot Water", code: "HW" },
  drainage: { name: "Drainage", code: "DR" },
  vent: { name: "Vent", code: "VT" },
  rainwater: { name: "Rainwater", code: "RW" },
  duct: { name: "Supply Air", code: "SA" },
  returnAir: { name: "Return Air", code: "RA" },
  exhaust: { name: "Exhaust Air", code: "EA" },
  fireSprinkler: { name: "Fire Sprinkler", code: "SP" },
  fireHydrant: { name: "Fire Hydrant", code: "FH" },
};

export const DEFAULT_MOUNTING = {
  ceilingDropM: 0.3,
  fixtureHeightM: 1.1,
  airUnitConnectionM: 2.0,
  hoseOutletHeightM: 1.2,
  waterMeterHeightM: 0.5,
};

export const CLASH_COLORS = {
  "clash-mep-mep": "#f97316",
  "clash-mep-structure": "#ef4444",
};

// Nominal DN (mm) -> realistic outer diameter (mm) for 3D cylindrical pipe geometry
const DN_TO_OD_MM = {
  15: 21.3,
  20: 26.7,
  25: 33.4,
  32: 42.2,
  40: 48.3,
  50: 60.3,
  65: 73.0,
  80: 88.9,
  100: 114.3,
  125: 139.7,
  150: 168.3,
  200: 219.1,
  250: 273.0,
  300: 323.9,
  350: 355.6,
  400: 406.4,
};

export function pipeOuterDiameterM(diameterMm, service = "coldWater") {
  const dn = Number(diameterMm);
  if (Number.isFinite(dn) && dn > 0) {
    if (DN_TO_OD_MM[dn]) return DN_TO_OD_MM[dn] / 1000;
    // Nearest DN or 1.12x fallback
    let best = null;
    let bestDiff = Infinity;
    for (const [k, od] of Object.entries(DN_TO_OD_MM)) {
      const diff = Math.abs(Number(k) - dn);
      if (diff < bestDiff) {
        bestDiff = diff;
        best = od;
      }
    }
    if (best !== null && bestDiff <= 2.0) return best / 1000;
    return (dn * 1.12) / 1000;
  }
  if (service === "drainage" || service === "rainwater") return 0.089;
  if (service === "fireHydrant") return 0.073;
  if (service === "fireSprinkler") return 0.0334;
  return 0.0267;
}

export function isAirService(service) {
  return service === "duct" || service === "returnAir" || service === "exhaust";
}

export function isGravityService(service) {
  return service === "drainage" || service === "vent" || service === "rainwater";
}

export function isPressurizedService(service) {
  return (
    service === "coldWater" ||
    service === "hotWater" ||
    service === "fireSprinkler" ||
    service === "fireHydrant"
  );
}

export function ductDimensionsM(sizing, edge) {
  const w = Number(sizing?.width_mm ?? sizing?.widthMm);
  const h = Number(sizing?.height_mm ?? sizing?.heightMm);
  if (Number.isFinite(w) && w > 0 && Number.isFinite(h) && h > 0) {
    return { shape: "rectangular", widthM: w / 1000, heightM: h / 1000, diameterM: null };
  }
  const d = Number(
    sizing?.diameter_mm ?? sizing?.diameterMm ?? edge?.sizeOverride_mm ?? edge?.size_override_mm ?? edge?.sizeOverride
  );
  if (Number.isFinite(d) && d > 0) {
    return { shape: "round", diameterM: d / 1000, widthM: d / 1000, heightM: d / 1000 };
  }
  return { shape: "round", diameterM: 0.25, widthM: 0.25, heightM: 0.25 };
}

export function buildMountingHeights(project = {}) {
  const cd = Number(project.ceilingDropM ?? project.ceiling_drop_m);
  const fh = Number(project.fixtureHeightM ?? project.fixture_height_m);
  const au = Number(project.airUnitConnectionM ?? project.air_unit_connection_m);
  return {
    ceilingDropM: Number.isFinite(cd) && cd >= 0 ? cd : DEFAULT_MOUNTING.ceilingDropM,
    fixtureHeightM: Number.isFinite(fh) && fh >= 0 ? fh : DEFAULT_MOUNTING.fixtureHeightM,
    airUnitConnectionM: Number.isFinite(au) && au >= 0 ? au : DEFAULT_MOUNTING.airUnitConnectionM,
    hoseOutletHeightM: DEFAULT_MOUNTING.hoseOutletHeightM,
    waterMeterHeightM: DEFAULT_MOUNTING.waterMeterHeightM,
  };
}

export function buildBuildingLevels(project = {}) {
  const rawFloors = Array.isArray(project.floors) && project.floors.length
    ? project.floors
    : [{ name: "Lantai 1", height_m: 3.5 }];
  const floors = rawFloors.map((f, i) => {
    const h = Number(f?.height_m ?? f?.heightM ?? f?.height);
    return {
      index: i,
      name: String(f?.name || `Level ${i + 1}`),
      heightM: Number.isFinite(h) && h > 0 ? h : 3.5,
    };
  });
  const rawGround = Number(project.ground_index ?? project.groundIndex ?? 0);
  const groundIndex = Number.isInteger(rawGround)
    ? Math.max(0, Math.min(rawGround, floors.length - 1))
    : 0;
  const mounting = buildMountingHeights(project);

  const safeIndex = (idx) => {
    const n = Number.isFinite(Number(idx)) ? Math.trunc(Number(idx)) : 0;
    return Math.max(0, Math.min(n, floors.length - 1));
  };

  const floorElevationM = (index) => {
    const i = safeIndex(index);
    let total = 0;
    if (i >= groundIndex) {
      for (let k = groundIndex; k < i; k++) total += floors[k].heightM;
    } else {
      for (let k = i; k < groundIndex; k++) total -= floors[k].heightM;
    }
    return total;
  };

  const floorHeightM = (index) => floors[safeIndex(index)].heightM;

  const ceilingElevationM = (index, m = mounting) => {
    const i = safeIndex(index);
    return floorElevationM(i) + floors[i].heightM - m.ceilingDropM;
  };

  const fixtureElevationM = (index, m = mounting) => {
    return floorElevationM(safeIndex(index)) + m.fixtureHeightM;
  };

  const roofElevationM = () => {
    if (!floors.length) return 0;
    const top = floors.length - 1;
    return floorElevationM(top) + floors[top].heightM;
  };

  return {
    floors,
    groundIndex,
    mounting,
    levelCount: floors.length,
    safeIndex,
    floorElevationM,
    floorHeightM,
    ceilingElevationM,
    fixtureElevationM,
    roofElevationM,
  };
}

export function nodeFloorIndex(node) {
  const f = node?.floor ?? node?.floor_index ?? node?.floorIndex ?? 0;
  return Number.isFinite(Number(f)) ? Math.trunc(Number(f)) : 0;
}

export function nodeSheetId(node) {
  return String(node?.sheetId ?? node?.sheet_id ?? "");
}

export function nodeZOffsetM(node) {
  const z = Number(node?.z_offset_m ?? node?.zOffsetM ?? 0);
  return Number.isFinite(z) ? z : 0;
}

export function edgeEndpoints(edge) {
  return {
    fromId: String(edge?.from ?? edge?.from_id ?? edge?.fromId ?? ""),
    toId: String(edge?.to ?? edge?.to_id ?? edge?.toId ?? ""),
  };
}

export function mepNodeBaseElevationM(node, building, mounting = building.mounting) {
  const explicit = Number(node?.elevation_m ?? node?.elevation);
  if (Number.isFinite(explicit)) return explicit;
  const mount = Number(node?.mountHeight_m ?? node?.mount_height_m ?? node?.mountHeight ?? node?.mount_height);
  const fi = nodeFloorIndex(node);
  if (Number.isFinite(mount)) return building.floorElevationM(fi) + mount;

  const comp = node?.component || null;
  if (comp === "floorDrain" || comp === "cleanout") {
    return building.floorElevationM(fi);
  }
  if (comp === "roofDrain") {
    const top = building.levelCount - 1;
    if (building.levelCount > 0 && fi < top) return building.floorElevationM(fi);
    return building.roofElevationM();
  }
  if (comp === "hydrantBox" || comp === "hoseReel") {
    return building.floorElevationM(fi) + mounting.hoseOutletHeightM;
  }
  if (comp === "sprinklerHead") {
    return building.ceilingElevationM(fi, mounting);
  }
  if (comp === "waterMeter") {
    return building.floorElevationM(fi) + mounting.waterMeterHeightM;
  }

  const role = node?.role || "main";
  if (role === "main") return building.ceilingElevationM(fi, mounting);
  if (role === "fixture") return building.fixtureElevationM(fi, mounting);

  // role === "plant"
  if (
    comp === "pump" ||
    comp === "groundTank" ||
    comp === "boosterSet" ||
    comp === "ahu" ||
    comp === "supplyFan" ||
    comp === "exhaustFan"
  ) {
    return building.floorElevationM(fi);
  }
  if (
    comp === "fcu" ||
    comp === "acCassette" ||
    comp === "acSplitWall" ||
    comp === "acDucted" ||
    comp === "waterHeater"
  ) {
    return building.ceilingElevationM(fi, mounting);
  }
  if (!comp || comp === "roofTank") {
    const top = building.levelCount - 1;
    if (building.levelCount > 0 && fi < top) return building.floorElevationM(fi);
    return building.roofElevationM();
  }
  return building.roofElevationM();
}

export function mepNodeElevationM(node, building, mounting = building.mounting) {
  return mepNodeBaseElevationM(node, building, mounting) + nodeZOffsetM(node);
}

export function runConnectionElevationM(node, building, mounting = building.mounting) {
  const explicit = Number(node?.elevation_m ?? node?.elevation);
  const mount = Number(node?.mountHeight_m ?? node?.mount_height_m ?? node?.mountHeight ?? node?.mount_height);
  if (!Number.isFinite(explicit) && !Number.isFinite(mount)) {
    const comp = node?.component || null;
    const fi = nodeFloorIndex(node);
    const zOff = nodeZOffsetM(node);
    if (
      comp === "supplyDiffuser" ||
      comp === "linearDiffuser" ||
      comp === "returnGrille" ||
      comp === "exhaustGrille" ||
      comp === "sprinklerHead"
    ) {
      return building.ceilingElevationM(fi, mounting) + zOff;
    }
    if (comp === "ahu" || comp === "supplyFan" || comp === "exhaustFan") {
      const surface = mepNodeBaseElevationM(node, building, mounting);
      const ceiling = building.ceilingElevationM(fi, mounting);
      return Math.min(surface + mounting.airUnitConnectionM, ceiling) + zOff;
    }
  }
  return mepNodeElevationM(node, building, mounting);
}

export function gravityRiserEndElevationM(node, building, mounting = building.mounting, service = null, edges = []) {
  const explicit = Number(node?.elevation_m ?? node?.elevation);
  const mount = Number(node?.mountHeight_m ?? node?.mount_height_m ?? node?.mountHeight ?? node?.mount_height);
  const bareJunction =
    !Number.isFinite(explicit) &&
    !Number.isFinite(mount) &&
    !node?.component &&
    (node?.role || "main") === "main" &&
    building.levelCount > 0;
  if (!bareJunction) return mepNodeElevationM(node, building, mounting);

  const f = building.safeIndex(nodeFloorIndex(node));
  const zOff = nodeZOffsetM(node);
  const touchesDrainage = (edges || []).some((e) => {
    const { fromId, toId } = edgeEndpoints(e);
    return e.service === "drainage" && (fromId === node.id || toId === node.id);
  });
  if (service === "vent" && building.levelCount > 1 && f === building.levelCount - 1 && !touchesDrainage) {
    return building.roofElevationM() + zOff;
  }
  if (f === 0) return building.floorElevationM(0) + zOff;
  return building.ceilingElevationM(f - 1, mounting) + zOff;
}

export function displayedNodeElevationM(node, building, mounting = building.mounting, edges = []) {
  let pressurized = null;
  for (const e of edges || []) {
    if ((e.kind || "run") !== "riser") continue;
    const { fromId, toId } = edgeEndpoints(e);
    if (fromId !== node.id && toId !== node.id) continue;
    if (isGravityService(e.service)) {
      return gravityRiserEndElevationM(node, building, mounting, e.service, edges);
    }
    if (!pressurized) pressurized = e;
  }
  if (pressurized) return runConnectionElevationM(node, building, mounting);
  return mepNodeElevationM(node, building, mounting);
}

export function resolveCalibrations(mechx = {}, override = null) {
  const raw = (mechx.project && mechx.project.calibrations) || {};
  const out = {};
  for (const [k, v] of Object.entries(raw)) {
    const num = typeof v === "number" ? v : Number(v?.meters_per_pixel ?? v?.metersPerPixel ?? v);
    if (Number.isFinite(num) && num > 0) out[k] = num;
  }
  if (override) {
    for (const [k, v] of Object.entries(override)) {
      const num = Number(v);
      if (Number.isFinite(num) && num > 0 && !(k in out)) out[k] = num;
    }
  }
  return out;
}

export function mepNodeWorldPosM(node, mechx = {}, calibrations = null, building = null, edges = []) {
  const b = building || buildBuildingLevels(mechx.project || {});
  const cals = calibrations || resolveCalibrations(mechx);
  const sid = nodeSheetId(node);
  const mpp = cals[sid] || 0.02;
  const xM = (Number(node?.x) || 0) * mpp;
  const zM = (Number(node?.y) || 0) * mpp;
  const yM = displayedNodeElevationM(node, b, b.mounting, edges);
  return { x: xM, y: yM, z: zM, mpp };
}

export function worldPosToSheetPx(worldPos, sheetId, calibrations = {}, fallbackMpp = 0.02) {
  const mpp = calibrations[sheetId] || fallbackMpp;
  return {
    x: worldPos[0] / mpp,
    y: worldPos[2] / mpp,
    mpp,
  };
}

// ── Color Modes ──────────────────────────────────────────────────────────────

function lerpHex(hexA, hexB, t) {
  const clampT = Math.max(0, Math.min(1, t));
  const a = parseInt(hexA.slice(1), 16);
  const b = parseInt(hexB.slice(1), 16);
  const r1 = (a >> 16) & 255, g1 = (a >> 8) & 255, b1 = a & 255;
  const r2 = (b >> 16) & 255, g2 = (b >> 8) & 255, b2 = b & 255;
  const r = Math.round(r1 + (r2 - r1) * clampT);
  const g = Math.round(g1 + (g2 - g1) * clampT);
  const bl = Math.round(b1 + (b2 - b1) * clampT);
  return `#${((1 << 24) + (r << 16) + (g << 8) + bl).toString(16).slice(1)}`;
}

/**
 * Continuous residual pressure heatmap anchored to targetResidualKpa:
 * - below target: red (#dc2626) -> amber (#f59e0b)
 * - at/above target: green (#16a34a) -> cyan (#0891b2) -> blue (#2563eb)
 * - over-pressure (> 600 kPa): violet (#a855f7)
 */
export function pressureHeatmapColor(pressureKpa, targetResidualKpa = 150) {
  const p = Number(pressureKpa);
  const target = Number(targetResidualKpa) > 0 ? Number(targetResidualKpa) : 150;
  if (!Number.isFinite(p)) return "#64748b";
  if (p > 600) return "#a855f7";
  if (p < target) {
    const ratio = Math.max(0, p / target);
    return lerpHex("#dc2626", "#f59e0b", ratio);
  }
  const excessRatio = Math.min(1, (p - target) / Math.max(target, 150));
  if (excessRatio < 0.5) return lerpHex("#16a34a", "#0891b2", excessRatio * 2);
  return lerpHex("#0891b2", "#2563eb", (excessRatio - 0.5) * 2);
}

export function velocityVerdict(velocityMps, service, sizing = null) {
  const v = Number(velocityMps);
  if (!Number.isFinite(v) || v <= 0) return "neutral";
  if (sizing?.over_capacity) return "high";
  if (service === "duct") {
    if (v < 3.0) return "low";
    if (v > 7.0) return "high";
    return "ok";
  }
  if (service === "returnAir" || service === "exhaust") {
    if (v < 2.0) return "low";
    if (v > 6.0) return "high";
    return "ok";
  }
  if (service === "coldWater" || service === "hotWater") {
    if (v < 0.3) return "low";
    if (v > 2.5) return "high";
    return "ok";
  }
  if (service === "fireSprinkler" || service === "fireHydrant") {
    if (v > 6.0) return "high";
    return "ok";
  }
  if (service === "drainage" || service === "rainwater") {
    if (sizing && sizing.self_cleansing_ok === false) return "low";
    if (v < 0.6) return "low";
    if (v > 3.5) return "high";
    return "ok";
  }
  return "ok";
}

export function velocityVerdictColor(velocityMps, service, sizing = null) {
  const verdict = velocityVerdict(velocityMps, service, sizing);
  if (verdict === "high") return "#dc2626";
  if (verdict === "low") return "#2563eb";
  if (verdict === "ok") return "#16a34a";
  return "#64748b";
}

function extractNodePressures(solveResult) {
  const map = {};
  if (!solveResult) return map;
  const raw = solveResult.result || solveResult;
  const water = solveResult.water || raw.water_solve || raw.water || {};
  const candidates = [
    raw.node_pressures_kpa,
    raw.node_pressure_kpa,
    raw.pressures_kpa,
    water.delivered_kpa,
    water.residual_pressure_kpa,
  ];
  for (const src of candidates) {
    if (src && typeof src === "object" && !Array.isArray(src)) {
      for (const [k, v] of Object.entries(src)) {
        const num = Number(v);
        if (Number.isFinite(num) && !(k in map)) map[k] = num;
      }
    }
  }
  return map;
}

function extractEdgeSizing(solveResult) {
  if (!solveResult) return {};
  const raw = solveResult.result || solveResult;
  return solveResult.sizing || raw.edge_sizing || raw.sizing || {};
}

function extractTargetResidualKpa(solveResult) {
  const raw = solveResult?.result || solveResult || {};
  const water = solveResult?.water || raw.water_solve || raw.water || {};
  const t = Number(water.target_residual_kpa ?? water.targetResidualKpa ?? 150);
  return Number.isFinite(t) && t > 0 ? t : 150;
}

function extractDesignIssues(solveResult) {
  const raw = solveResult?.result || solveResult || {};
  const list = solveResult?.design_issues || raw.design_issues || [];
  return Array.isArray(list) ? list : [];
}

function equipmentCategoryForNode(node) {
  const comp = node?.component;
  if (comp === "roofTank" || comp === "groundTank") return "tank";
  if (comp === "pump" || comp === "boosterSet") return "pump";
  if (comp === "ahu") return "ahu";
  if (comp === "fcu" || comp === "acDucted") return "fcu";
  if (comp === "supplyFan" || comp === "exhaustFan") return "fan";
  if (comp === "acCassette" || comp === "acSplitWall") return "ac";
  if (comp === "sprinklerHead") return "sprinkler";
  if (comp === "hydrantBox" || comp === "hoseReel" || comp === "pillarHydrant" || comp === "fireExtinguisher" || comp === "fireDeptConnection") return "hydrant";
  if (comp === "waterHeater") return "waterHeater";
  if (comp === "floorDrain" || comp === "roofDrain" || comp === "cleanout") return "drain";
  if (comp === "supplyDiffuser" || comp === "returnGrille" || comp === "exhaustGrille" || comp === "linearDiffuser") return "airTerminal";
  if (
    comp === "gateValve" ||
    comp === "checkValve" ||
    comp === "prv" ||
    comp === "balancingValve" ||
    comp === "waterMeter" ||
    comp === "strainer" ||
    comp === "volumeDamper" ||
    comp === "fireDamper" ||
    comp === "motorizedDamper" ||
    comp === "vavBox"
  ) return "valve";
  if (node?.role === "fixture" || node?.fixture) return "fixture";
  return null;
}

function equipmentDimensionsForCategory(category, comp, node) {
  switch (category) {
    case "tank": return [1.4, 1.4, 1.4];
    case "pump": return [0.75, 0.55, 0.45];
    case "ahu": return [1.6, 1.1, 0.9];
    case "fcu": return [0.95, 0.35, 0.55];
    case "fan": return [0.65, 0.65, 0.55];
    case "ac": return comp === "acCassette" ? [0.84, 0.25, 0.84] : [0.9, 0.3, 0.24];
    case "waterHeater": return [0.55, 1.1, 0.55];
    case "sprinkler": return [0.16, 0.14, 0.16];
    case "hydrant": return [0.65, 0.8, 0.24];
    case "airTerminal": {
      const fw = Number(node?.faceWidthMm ?? node?.face_width_mm);
      const fh = Number(node?.faceHeightMm ?? node?.face_height_mm);
      const w = Number.isFinite(fw) && fw > 0 ? fw / 1000 : 0.45;
      const d = Number.isFinite(fh) && fh > 0 ? fh / 1000 : 0.45;
      return [w, 0.1, d];
    }
    case "valve": return [0.24, 0.24, 0.24];
    case "drain": return [0.22, 0.12, 0.22];
    case "fixture": return [0.45, 0.42, 0.55];
    case "panel": return [0.6, 0.9, 0.25];
    default: return [0.3, 0.3, 0.3];
  }
}

export function normalizeClashes(clashesRaw, building = null) {
  const list = Array.isArray(clashesRaw) ? clashesRaw : clashesRaw?.clashes || [];
  return list
    .map((c, idx) => {
      let pos = null;
      if (Array.isArray(c.three_point_m) && c.three_point_m.length === 3) {
        pos = [Number(c.three_point_m[0]), Number(c.three_point_m[1]), Number(c.three_point_m[2])];
      } else if (Number.isFinite(Number(c.x_m)) && Number.isFinite(Number(c.y_m)) && Number.isFinite(Number(c.z_m))) {
        // Backend clash.py stores plan (x_m, y_m) + elevation z_m; Three.js is (x_m, z_m, y_m)
        pos = [Number(c.x_m), Number(c.z_m), Number(c.y_m)];
      } else if (Array.isArray(c.point_m) && c.point_m.length === 3) {
        pos = [Number(c.point_m[0]), Number(c.point_m[2]), Number(c.point_m[1])];
      } else if (Array.isArray(c.pos) && c.pos.length === 3) {
        pos = [Number(c.pos[0]), Number(c.pos[1]), Number(c.pos[2])];
      }
      if (!pos || pos.some((v) => !Number.isFinite(v))) return null;
      const kind = String(c.kind || c.type || "clash-mep-mep");
      const severity = String(c.severity || "critical");
      const overlapMm = Number(c.overlap_mm ?? c.overlapMm ?? 0);
      const elementIds = Array.isArray(c.element_ids)
        ? c.element_ids.map(String)
        : [
            ...(Array.isArray(c.node_ids) ? c.node_ids.map(String) : []),
            ...(Array.isArray(c.edge_ids) ? c.edge_ids.map(String) : []),
          ];
      const floorIndex = c.floor_index ?? c.floorIndex ?? 0;
      return {
        id: String(c.id || `clash_${idx}`),
        kind,
        severity,
        pos,
        overlapMm: Number.isFinite(overlapMm) ? overlapMm : 0,
        clearanceMm: Number(c.clearance_mm ?? 0),
        radiusM: Math.max(0.16, Math.min(0.42, (overlapMm > 0 ? overlapMm / 1000 : 0.12) + 0.14)),
        elementIds,
        nodeIds: Array.isArray(c.node_ids) ? c.node_ids.map(String) : [],
        edgeIds: Array.isArray(c.edge_ids) ? c.edge_ids.map(String) : [],
        obstacleId: c.obstacle_id || null,
        obstacleType: c.obstacle_type || null,
        floorIndex,
        sheetId: c.sheet_id || null,
        title: c.title || (kind === "clash-mep-structure" ? "MEP vs Structure Clash" : "MEP vs MEP Clash"),
        message: c.message || `${kind} (${Math.round(overlapMm)} mm overlap)`,
        color: CLASH_COLORS[kind] || "#ef4444",
      };
    })
    .filter(Boolean);
}

/**
 * Build pure 3D scene descriptor from mep_model.json + /mep/solve + clashes.
 */
export function buildMepSceneData({
  mechx = {},
  solveResult = null,
  clashes = [],
  calibrationsOverride = null,
  colorMode = "service",
  visibleFloors = null,
  visibleServices = null,
} = {}) {
  const building = buildBuildingLevels(mechx.project || {});
  const calibrations = resolveCalibrations(mechx, calibrationsOverride);
  const net = mechx.network || {};
  const rawNodes = Array.isArray(net.nodes) ? net.nodes : [];
  const rawEdges = Array.isArray(net.edges) ? net.edges : [];
  const rawRooms = Array.isArray(mechx.rooms) ? mechx.rooms : [];
  const rawTanks = Array.isArray(mechx.tanks) ? mechx.tanks : [];
  const rawPanels = Array.isArray(mechx.electrical?.panels) ? mechx.electrical.panels : [];

  const nodePressures = extractNodePressures(solveResult);
  const edgeSizing = extractEdgeSizing(solveResult);
  const targetResidualKpa = extractTargetResidualKpa(solveResult);
  const issues = extractDesignIssues(solveResult);
  const normalizedClashes = normalizeClashes(clashes, building);

  const issueNodeIds = new Set();
  const issueEdgeIds = new Set();
  for (const iss of issues) {
    if (iss.is_verify) continue;
    if (iss.node_id) issueNodeIds.add(String(iss.node_id));
    if (iss.edge_id) issueEdgeIds.add(String(iss.edge_id));
  }
  const clashElementIds = new Set();
  for (const cl of normalizedClashes) {
    for (const eid of cl.elementIds) clashElementIds.add(eid);
    for (const nid of cl.nodeIds) clashElementIds.add(nid);
    for (const edId of cl.edgeIds) clashElementIds.add(edId);
  }

  // Infer dominant service per node from incident edges
  const nodeServices = new Map();
  const nodeEdgesMap = new Map();
  for (const e of rawEdges) {
    const { fromId, toId } = edgeEndpoints(e);
    if (!nodeServices.has(fromId)) nodeServices.set(fromId, e.service);
    if (!nodeServices.has(toId)) nodeServices.set(toId, e.service);
    if (!nodeEdgesMap.has(fromId)) nodeEdgesMap.set(fromId, []);
    if (!nodeEdgesMap.has(toId)) nodeEdgesMap.set(toId, []);
    nodeEdgesMap.get(fromId).push(e);
    nodeEdgesMap.get(toId).push(e);
  }

  const floorFilter = (fi) => !visibleFloors || visibleFloors.has(fi);
  const serviceFilter = (svc) => !visibleServices || !svc || visibleServices.has(svc);

  const nodesById = new Map();
  const nodes = [];
  const equipment = [];

  for (const n of rawNodes) {
    const fi = nodeFloorIndex(n);
    const sid = nodeSheetId(n);
    const world = mepNodeWorldPosM(n, mechx, calibrations, building, rawEdges);
    const baseElevM = mepNodeBaseElevationM(n, building);
    const zOffM = nodeZOffsetM(n);
    const svc = nodeServices.get(n.id) || (n.component === "sprinklerHead" ? "fireSprinkler" : n.component === "hydrantBox" ? "fireHydrant" : "coldWater");
    const pressureKpa = nodePressures[n.id] ?? null;
    const hasClash = clashElementIds.has(n.id);
    const hasIssue = issueNodeIds.has(n.id);

    let color = SERVICE_COLORS[svc] || "#64748b";
    let dimmed = false;
    if (colorMode === "pressure") {
      color = pressureKpa !== null ? pressureHeatmapColor(pressureKpa, targetResidualKpa) : "#475569";
      if (pressureKpa === null) dimmed = true;
    } else if (colorMode === "velocity") {
      const incident = nodeEdgesMap.get(n.id) || [];
      const firstSized = incident.map((e) => edgeSizing[e.id]).find(Boolean);
      color = firstSized ? velocityVerdictColor(firstSized.velocity_mps, svc, firstSized) : "#475569";
      if (!firstSized) dimmed = true;
    } else if (colorMode === "issues") {
      if (hasClash) color = "#ef4444";
      else if (hasIssue) color = "#f59e0b";
      else {
        color = "#64748b";
        dimmed = true;
      }
    }

    const visible = floorFilter(fi) && serviceFilter(svc);
    const nodeDesc = {
      id: n.id,
      pos: [world.x, world.y, world.z],
      mpp: world.mpp,
      sheetId: sid,
      floorIndex: fi,
      role: n.role || "main",
      component: n.component || null,
      fixture: n.fixture || null,
      service: svc,
      baseElevationM: baseElevM,
      elevationM: world.y,
      zOffsetM: zOffM,
      pressureKpa,
      color,
      dimmed,
      hasIssue,
      hasClash,
      visible,
      raw: n,
    };
    nodes.push(nodeDesc);
    nodesById.set(n.id, nodeDesc);

    const eqCat = equipmentCategoryForNode(n);
    if (eqCat && visible) {
      equipment.push({
        id: `eq:${n.id}`,
        nodeId: n.id,
        category: eqCat,
        component: n.component || n.fixture || eqCat,
        label: n.component || n.fixture || n.id,
        pos: [world.x, world.y, world.z],
        dims: equipmentDimensionsForCategory(eqCat, n.component, n),
        floorIndex: fi,
        service: svc,
        color,
        dimmed,
        hasIssue,
        hasClash,
      });
    }
  }

  // Build edges & fittings
  const edges = [];
  const fittings = [];
  for (const e of rawEdges) {
    const { fromId, toId } = edgeEndpoints(e);
    const a = nodesById.get(fromId);
    const b = nodesById.get(toId);
    if (!a || !b) continue;
    const svc = e.service || "coldWater";
    const kind = e.kind || "run";
    const sz = edgeSizing[e.id] || null;
    const air = isAirService(svc);
    const ductDims = air ? ductDimensionsM(sz, e) : null;
    const outerDiameterM = air ? ductDims.diameterM : pipeOuterDiameterM(sz?.diameter_mm ?? e.sizeOverride, svc);

    const dx = b.pos[0] - a.pos[0];
    const dy = b.pos[1] - a.pos[1];
    const dz = b.pos[2] - a.pos[2];
    const lengthM = Math.hypot(dx, dy, dz);

    const hasClash = clashElementIds.has(e.id);
    const hasIssue = issueEdgeIds.has(e.id);
    const velMps = sz?.velocity_mps ?? null;
    const flowLps = sz?.flow_lps ?? null;
    const diameterMm = sz?.diameter_mm ?? null;

    let color = SERVICE_COLORS[svc] || "#64748b";
    let dimmed = false;
    if (colorMode === "pressure") {
      const pA = a.pressureKpa;
      const pB = b.pressureKpa;
      const pAvg = pA !== null && pB !== null ? (pA + pB) / 2 : (pA ?? pB);
      color = pAvg !== null ? pressureHeatmapColor(pAvg, targetResidualKpa) : "#475569";
      if (pAvg === null) dimmed = true;
    } else if (colorMode === "velocity") {
      color = velMps !== null ? velocityVerdictColor(velMps, svc, sz) : "#475569";
      if (velMps === null) dimmed = true;
    } else if (colorMode === "issues") {
      if (hasClash) color = "#ef4444";
      else if (hasIssue) color = "#f59e0b";
      else {
        color = "#64748b";
        dimmed = true;
      }
    }

    const floorIndices = Array.from(new Set([a.floorIndex, b.floorIndex]));
    const visible = floorIndices.some((fi) => floorFilter(fi)) && serviceFilter(svc);

    edges.push({
      id: e.id,
      fromId,
      toId,
      fromPos: a.pos,
      toPos: b.pos,
      lengthM,
      service: svc,
      kind,
      shape: air ? ductDims.shape : "round",
      outerDiameterM,
      widthM: ductDims ? ductDims.widthM : outerDiameterM,
      heightM: ductDims ? ductDims.heightM : outerDiameterM,
      diameterMm,
      flowLps,
      velocityMps: velMps,
      overCapacity: Boolean(sz?.over_capacity),
      selfCleansingOk: sz?.self_cleansing_ok ?? true,
      color,
      dimmed,
      hasIssue,
      hasClash,
      floorIndices,
      floorIndex: a.floorIndex,
      visible,
      raw: e,
    });
  }

  // Junction fittings at nodes with >= 1 edge
  for (const n of nodes) {
    if (!n.visible) continue;
    const inc = (nodeEdgesMap.get(n.id) || []).filter((e) => {
      const ed = edges.find((x) => x.id === e.id);
      return ed && ed.visible;
    });
    if (!inc.length) continue;
    let maxRadius = 0.015;
    for (const e of inc) {
      const ed = edges.find((x) => x.id === e.id);
      if (ed) maxRadius = Math.max(maxRadius, (ed.outerDiameterM || 0.03) * 0.58);
    }
    const kind = inc.length === 1 ? "cap" : inc.length === 2 ? "elbow" : inc.length === 3 ? "tee" : "cross";
    fittings.push({
      id: `fit:${n.id}`,
      nodeId: n.id,
      pos: n.pos,
      radiusM: maxRadius,
      kind,
      service: n.service,
      floorIndex: n.floorIndex,
      color: n.color,
      dimmed: n.dimmed,
    });
  }

  // HVAC Room volumes
  const rooms = [];
  for (const r of rawRooms) {
    const fi = Number(r.floor ?? r.floorIndex ?? r.floor_index ?? 0);
    if (!floorFilter(fi)) continue;
    const sid = String(r.sheetId ?? r.sheet_id ?? "");
    const mpp = calibrations[sid] || 0.02;
    const ax = Math.min(Number(r.ax) || 0, Number(r.bx) || 0) * mpp;
    const bx = Math.max(Number(r.ax) || 0, Number(r.bx) || 0) * mpp;
    const az = Math.min(Number(r.ay) || 0, Number(r.by) || 0) * mpp;
    const bz = Math.max(Number(r.ay) || 0, Number(r.by) || 0) * mpp;
    const y0 = building.floorElevationM(fi);
    const h = Number(r.ceiling_m ?? r.ceilingHeightM ?? building.floorHeightM(fi));
    const y1 = y0 + (Number.isFinite(h) && h > 0 ? h : 3.0);
    const w = Math.max(bx - ax, 0.2);
    const d = Math.max(bz - az, 0.2);
    rooms.push({
      id: String(r.id),
      name: String(r.name || r.roomType || r.id),
      roomType: String(r.roomType ?? r.room_type ?? "office"),
      floorIndex: fi,
      min: [ax, y0, az],
      max: [bx, y1, bz],
      center: [(ax + bx) / 2, (y0 + y1) / 2, (az + bz) / 2],
      size: [w, y1 - y0, d],
      color: colorMode === "issues" ? "#475569" : "#0d9488",
    });
  }

  // Designated TankArea volumes
  const tanks = [];
  for (const t of rawTanks) {
    const fi = Number(t.floor ?? t.floorIndex ?? t.floor_index ?? 0);
    if (!floorFilter(fi)) continue;
    const sid = String(t.sheetId ?? t.sheet_id ?? "");
    const mpp = calibrations[sid] || 0.02;
    const ax = Math.min(Number(t.ax) || 0, Number(t.bx) || 0) * mpp;
    const bx = Math.max(Number(t.ax) || 0, Number(t.bx) || 0) * mpp;
    const az = Math.min(Number(t.ay) || 0, Number(t.by) || 0) * mpp;
    const bz = Math.max(Number(t.ay) || 0, Number(t.by) || 0) * mpp;
    const y0 = building.floorElevationM(fi);
    const dm = Number(t.depth_m ?? t.depthM ?? 2.0);
    tanks.push({
      id: String(t.id),
      name: String(t.name || "Tank"),
      floorIndex: fi,
      center: [(ax + bx) / 2, y0 + dm / 2, (az + bz) / 2],
      size: [Math.max(bx - ax, 0.5), dm, Math.max(bz - az, 0.5)],
      color: "#0284c7",
    });
  }

  // Electrical panels (if they carry sheetId + x + y, place directly; otherwise place along building perimeter)
  let fallbackPanelIdx = 0;
  for (const p of rawPanels) {
    const fi = Number(p.floorIndex ?? p.floor_index ?? 0);
    if (!floorFilter(fi)) continue;
    if (Number.isFinite(Number(p.x)) && Number.isFinite(Number(p.y))) {
      const sid = String(p.sheetId ?? p.sheet_id ?? (mechx.sheets?.[0]?.id || ""));
      const mpp = calibrations[sid] || 0.02;
      const y0 = building.floorElevationM(fi) + 1.4;
      equipment.push({
        id: `panel:${p.id}`,
        panelId: String(p.id),
        category: "panel",
        component: "electricalPanel",
        label: String(p.name || p.id),
        pos: [Number(p.x) * mpp, y0, Number(p.y) * mpp],
        dims: equipmentDimensionsForCategory("panel"),
        floorIndex: fi,
        service: "electrical",
        color: colorMode === "issues" ? "#64748b" : "#eab308",
        dimmed: colorMode === "issues",
        hasIssue: false,
        hasClash: false,
      });
    } else if (nodes.length) {
      // Place panel cleanly near floor nodes so electrical gear is visible in multi-discipline BIM mode
      const floorNodes = nodes.filter((n) => n.floorIndex === fi);
      const anchor = floorNodes[0] || nodes[0];
      const y0 = building.floorElevationM(fi) + 1.4;
      equipment.push({
        id: `panel:${p.id}`,
        panelId: String(p.id),
        category: "panel",
        component: "electricalPanel",
        label: String(p.name || p.id),
        pos: [anchor.pos[0] - 1.5, y0, anchor.pos[2] - 1.0 - fallbackPanelIdx * 0.9],
        dims: equipmentDimensionsForCategory("panel"),
        floorIndex: fi,
        service: "electrical",
        color: colorMode === "issues" ? "#64748b" : "#eab308",
        dimmed: colorMode === "issues",
        hasIssue: false,
        hasClash: false,
      });
      fallbackPanelIdx++;
    }
  }

  // Sheets (for stacked floor-plan grid planes when no IFC shell is present)
  const sheetFloors = mechx.sheetFloors || {};
  const sheets = (mechx.sheets || []).map((s) => {
    const sid = String(s.id);
    const fi = Number(sheetFloors[sid] ?? 0);
    const mpp = calibrations[sid] || 0.02;
    const w = (Number(s.w) || 2000) * mpp;
    const d = (Number(s.h) || 1400) * mpp;
    return {
      sheetId: sid,
      name: String(s.name || sid),
      floorIndex: fi,
      elevationM: building.floorElevationM(fi),
      widthM: w,
      depthM: d,
      mpp,
    };
  });

  // Compute scene bounding box
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  const expand = ([x, y, z]) => {
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (z < minZ) minZ = z;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
    if (z > maxZ) maxZ = z;
  };
  for (const n of nodes) expand(n.pos);
  for (const r of rooms) { expand(r.min); expand(r.max); }
  for (const c of normalizedClashes) expand(c.pos);
  if (!Number.isFinite(minX)) {
    minX = 0; minY = 0; minZ = 0;
    maxX = 20; maxY = Math.max(4, building.roofElevationM()); maxZ = 14;
  } else {
    minX -= 2; minY = Math.min(minY - 0.5, building.floorElevationM(0) - 0.5); minZ -= 2;
    maxX += 2; maxY = Math.max(maxY + 1, building.roofElevationM() + 1); maxZ += 2;
  }
  const center = [(minX + maxX) / 2, (minY + maxY) / 2, (minZ + maxZ) / 2];
  const radius = Math.hypot(maxX - minX, maxY - minY, maxZ - minZ) / 2;

  return {
    building,
    calibrations,
    targetResidualKpa,
    colorMode,
    bounds: { min: [minX, minY, minZ], max: [maxX, maxY, maxZ], center, radius },
    nodes,
    edges,
    fittings,
    equipment,
    rooms,
    tanks,
    clashes: normalizedClashes,
    issues,
    sheets,
  };
}

// ── Three.js Mesh Generation ─────────────────────────────────────────────────

const UP_VEC = new THREE.Vector3(0, 1, 0);

function makeMat(color, opts = {}) {
  const opacity = opts.opacity ?? 1;
  const transparent = opacity < 1;
  return new THREE.MeshStandardMaterial({
    color: new THREE.Color(color),
    roughness: opts.roughness ?? 0.45,
    metalness: opts.metalness ?? 0.15,
    transparent,
    opacity,
    depthWrite: !transparent,
    side: opts.doubleSide ? THREE.DoubleSide : THREE.FrontSide,
    emissive: opts.emissive ? new THREE.Color(opts.emissive) : new THREE.Color(0x000000),
    emissiveIntensity: opts.emissiveIntensity ?? 0,
  });
}

function buildEquipmentMesh(eq) {
  const [w, h, d] = eq.dims;
  const opacity = eq.dimmed ? 0.25 : 1.0;
  const mat = makeMat(eq.color, {
    opacity,
    emissive: eq.hasClash ? "#ef4444" : eq.hasIssue ? "#f59e0b" : null,
    emissiveIntensity: eq.hasClash || eq.hasIssue ? 0.35 : 0,
  });

  let geo;
  if (eq.category === "tank" || eq.category === "waterHeater" || eq.category === "fan") {
    geo = new THREE.CylinderGeometry(w / 2, w / 2, h, 20);
  } else if (eq.category === "sprinkler") {
    geo = new THREE.ConeGeometry(w / 2, h, 12);
  } else if (eq.category === "pump") {
    geo = new THREE.CylinderGeometry(h / 2, h / 2, w, 16);
    geo.rotateZ(Math.PI / 2);
  } else if (eq.category === "drain") {
    geo = new THREE.CylinderGeometry(w / 2, w * 0.35, h, 16);
  } else {
    geo = new THREE.BoxGeometry(w, h, d);
  }

  const mesh = new THREE.Mesh(geo, mat);
  mesh.position.set(eq.pos[0], eq.pos[1], eq.pos[2]);

  // Distinct edge outline for equipment clarity
  const edgeGeo = new THREE.EdgesGeometry(geo, 30);
  const edgeMat = new THREE.LineBasicMaterial({
    color: new THREE.Color(eq.color).multiplyScalar(0.45),
    transparent: opacity < 1,
    opacity: opacity * 0.75,
  });
  mesh.add(new THREE.LineSegments(edgeGeo, edgeMat));
  mesh.userData = {
    pickType: eq.category === "panel" ? "panel" : "equipment",
    pickId: eq.nodeId || eq.panelId || eq.id,
    nodeId: eq.nodeId || null,
    floorIndex: eq.floorIndex,
    service: eq.service,
    equipment: eq,
  };
  return mesh;
}

/**
 * Builds a complete Three.js Group containing pipes, ducts, fittings, nodes, equipment,
 * HVAC room volumes, tanks, and 3D clash spheres.
 */
export function buildMepThreeGroup(sceneData, { showNodes = true, showRooms = true, showClashes = true } = {}) {
  const root = new THREE.Group();
  root.name = "mepRoot";

  const pipesGroup = new THREE.Group();
  pipesGroup.name = "mepPipes";
  const fittingsGroup = new THREE.Group();
  fittingsGroup.name = "mepFittings";
  const nodesGroup = new THREE.Group();
  nodesGroup.name = "mepNodes";
  const equipmentGroup = new THREE.Group();
  equipmentGroup.name = "mepEquipment";
  const roomsGroup = new THREE.Group();
  roomsGroup.name = "mepRooms";
  const clashesGroup = new THREE.Group();
  clashesGroup.name = "mepClashes";

  // 1. Pipes & Ducts
  for (const e of sceneData.edges) {
    if (!e.visible || e.lengthM < 1e-4) continue;
    const a = new THREE.Vector3(...e.fromPos);
    const b = new THREE.Vector3(...e.toPos);
    const dir = new THREE.Vector3().subVectors(b, a);
    const len = dir.length();
    if (len < 1e-4) continue;
    dir.normalize();

    const mat = makeMat(e.color, {
      opacity: e.dimmed ? 0.22 : 1.0,
      emissive: e.hasClash ? "#ef4444" : e.hasIssue ? "#f59e0b" : null,
      emissiveIntensity: e.hasClash ? 0.45 : e.hasIssue ? 0.3 : 0,
    });

    let geo;
    if (e.shape === "rectangular") {
      geo = new THREE.BoxGeometry(e.widthM, len, e.heightM);
    } else {
      const r = Math.max(e.outerDiameterM / 2, 0.008);
      geo = new THREE.CylinderGeometry(r, r, len, 14);
    }

    const mesh = new THREE.Mesh(geo, mat);
    mesh.position.copy(a).addScaledVector(dir, len / 2);
    mesh.quaternion.setFromUnitVectors(UP_VEC, dir);
    mesh.userData = {
      pickType: "edge",
      pickId: e.id,
      floorIndex: e.floorIndex,
      floorIndices: e.floorIndices,
      service: e.service,
      edge: e,
    };
    pipesGroup.add(mesh);
  }

  // 2. Fittings (elbows / tees / caps)
  const sphereGeoUnit = new THREE.SphereGeometry(1, 12, 10);
  for (const f of sceneData.fittings) {
    const mat = makeMat(f.color, { opacity: f.dimmed ? 0.22 : 1.0 });
    const mesh = new THREE.Mesh(sphereGeoUnit, mat);
    mesh.position.set(f.pos[0], f.pos[1], f.pos[2]);
    mesh.scale.setScalar(f.radiusM);
    mesh.userData = {
      pickType: "node",
      pickId: f.nodeId,
      floorIndex: f.floorIndex,
      service: f.service,
    };
    fittingsGroup.add(mesh);
  }

  // 3. Interactive Node Handles
  if (showNodes) {
    const handleGeo = new THREE.SphereGeometry(0.075, 12, 10);
    for (const n of sceneData.nodes) {
      if (!n.visible) continue;
      const mat = makeMat(n.color, {
        opacity: n.dimmed ? 0.35 : 0.9,
        emissive: n.hasClash ? "#ef4444" : n.hasIssue ? "#f59e0b" : null,
        emissiveIntensity: n.hasClash || n.hasIssue ? 0.4 : 0,
      });
      const mesh = new THREE.Mesh(handleGeo, mat);
      mesh.position.set(n.pos[0], n.pos[1], n.pos[2]);
      mesh.userData = {
        pickType: "node",
        pickId: n.id,
        floorIndex: n.floorIndex,
        service: n.service,
        node: n,
      };
      nodesGroup.add(mesh);
    }
  }

  // 4. Equipment & Panels
  for (const eq of sceneData.equipment) {
    equipmentGroup.add(buildEquipmentMesh(eq));
  }

  // 5. HVAC Rooms & Tanks
  if (showRooms) {
    for (const r of sceneData.rooms) {
      const geo = new THREE.BoxGeometry(r.size[0], r.size[1], r.size[2]);
      const mat = makeMat(r.color, { opacity: 0.1, doubleSide: true });
      const mesh = new THREE.Mesh(geo, mat);
      mesh.position.set(r.center[0], r.center[1], r.center[2]);
      mesh.add(
        new THREE.LineSegments(
          new THREE.EdgesGeometry(geo),
          new THREE.LineBasicMaterial({ color: r.color, transparent: true, opacity: 0.45 })
        )
      );
      mesh.userData = {
        pickType: "room",
        pickId: r.id,
        floorIndex: r.floorIndex,
        room: r,
        excludeFromFit: true,
      };
      roomsGroup.add(mesh);
    }
    for (const t of sceneData.tanks) {
      const geo = new THREE.BoxGeometry(t.size[0], t.size[1], t.size[2]);
      const mat = makeMat(t.color, { opacity: 0.25, doubleSide: true });
      const mesh = new THREE.Mesh(geo, mat);
      mesh.position.set(t.center[0], t.center[1], t.center[2]);
      mesh.add(
        new THREE.LineSegments(
          new THREE.EdgesGeometry(geo),
          new THREE.LineBasicMaterial({ color: t.color, transparent: true, opacity: 0.8 })
        )
      );
      mesh.userData = {
        pickType: "tank",
        pickId: t.id,
        floorIndex: t.floorIndex,
        tank: t,
      };
      roomsGroup.add(mesh);
    }
  }

  // 6. 3D Clash Spheres
  if (showClashes) {
    const clashUnitGeo = new THREE.SphereGeometry(1, 20, 14);
    for (const c of sceneData.clashes) {
      const mat = new THREE.MeshStandardMaterial({
        color: new THREE.Color(c.color),
        emissive: new THREE.Color(c.color),
        emissiveIntensity: 0.65,
        transparent: true,
        opacity: 0.72,
        depthWrite: false,
      });
      const mesh = new THREE.Mesh(clashUnitGeo, mat);
      mesh.position.set(c.pos[0], c.pos[1], c.pos[2]);
      mesh.scale.setScalar(c.radiusM);
      mesh.renderOrder = 8;

      const haloGeo = new THREE.RingGeometry(1.15, 1.45, 24);
      haloGeo.rotateX(-Math.PI / 2);
      const haloMat = new THREE.MeshBasicMaterial({
        color: c.color,
        side: THREE.DoubleSide,
        transparent: true,
        opacity: 0.85,
      });
      mesh.add(new THREE.Mesh(haloGeo, haloMat));

      mesh.userData = {
        pickType: "clash",
        pickId: c.id,
        clashId: c.id,
        floorIndex: c.floorIndex,
        clash: c,
        excludeFromFit: true,
      };
      clashesGroup.add(mesh);
    }
  }

  root.add(pipesGroup, fittingsGroup, nodesGroup, equipmentGroup, roomsGroup, clashesGroup);
  return root;
}

export function disposeThreeObject(root) {
  if (!root) return;
  const disposedGeos = new Set();
  const disposedMats = new Set();
  root.traverse((o) => {
    if (o.geometry && !disposedGeos.has(o.geometry)) {
      o.geometry.dispose();
      disposedGeos.add(o.geometry);
    }
    const mats = Array.isArray(o.material) ? o.material : o.material ? [o.material] : [];
    for (const m of mats) {
      if (!m || disposedMats.has(m)) continue;
      m.map?.dispose();
      m.dispose();
      disposedMats.add(m);
    }
  });
}
