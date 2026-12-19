// Pure 3D BIM scene data & Three.js geometry builder — testable in Node (no DOM/React imports).
//
// Axis contract (matches frontend/src/lib/scene3dMep.js & backend/mep_ifc/mesh_cache.py):
//   World +X = east / plan x_m
//   World +Y = vertical UP (meters = level.elevation_m + z_offset_m)
//   World +Z = south / plan y_m
import * as THREE from "three";

export const BIM_DISCIPLINES = ["architectural", "structural", "mep"];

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
  ...COVERING_CATEGORY_COLORS,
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
  const baseElev = levelsInfo.floorElevationM(floorIndex);
  const floorH = levelsInfo.floorHeightM(floorIndex);
  const rawZOff = explicitFiniteNum(el.z_offset_m);
  const reviewed = el.reviewed !== false;
  const manualEdit = Boolean(el.manual_edit);
  const code = String(el.code || el.material_code || el.tag || "");
  const name = String(el.name || el.material_name || code || id);

  const common = {
    id,
    kind,
    isCovering,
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

function makeBimMat(color, { opacity = 1, wireframe = false, doubleSide = false, selected = false, roughness = 0.6, metalness = 0.08 } = {}, cache = null) {
  const clamped = Math.max(0.05, Math.min(1, opacity));
  const transparent = clamped < 0.995;
  const key = cache
    ? `${color}|${clamped.toFixed(3)}|${wireframe ? 1 : 0}|${doubleSide ? 1 : 0}|${selected ? 1 : 0}|${roughness}|${metalness}`
    : null;
  if (cache && cache.has(key)) return cache.get(key);
  const mat = new THREE.MeshStandardMaterial({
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
    reviewed: el.reviewed,
  };
}

function addOutline(mesh, geo, color, opacity = 0.65, matCache = null) {
  const edges = new THREE.LineSegments(
    new THREE.EdgesGeometry(geo, 28),
    makeLineMat(color, opacity, matCache)
  );
  edges.userData.excludeFromPick = true;
  mesh.add(edges);
}

function computeInstancedBoxTransform(el) {
  const pos = new THREE.Vector3();
  const quat = new THREE.Quaternion();
  const scale = new THREE.Vector3(1, 1, 1);
  const yAxis = new THREE.Vector3(0, 1, 0);

  if (el.kind === "wall") {
    pos.set((el.x1 + el.x2) / 2, el.y0 + el.heightM / 2, (el.y1 + el.y2) / 2);
    quat.setFromAxisAngle(yAxis, el.yawRad || 0);
    scale.set(el.lengthM, el.heightM, el.thicknessM);
  } else if (el.kind === "column") {
    pos.set(el.center[0], el.center[1], el.center[2]);
    if (el.rotationDeg) quat.setFromAxisAngle(yAxis, (-el.rotationDeg * Math.PI) / 180);
    scale.set(el.widthM, el.heightM, el.depthM);
  } else if (el.kind === "beam" || el.kind === "tie_beam") {
    pos.set(el.center[0], el.center[1], el.center[2]);
    quat.setFromAxisAngle(yAxis, el.yawRad || 0);
    scale.set(el.lengthM, el.depthM, el.widthM);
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
  const lines = new THREE.LineSegments(geo, makeLineMat(color, opacity, matCache));
  lines.userData.excludeFromPick = true;
  lines.frustumCulled = false;
  return lines;
}

function boxMaterialSpec(bucketKind) {
  if (bucketKind === "wall") return { color: BIM_COLORS.wall, roughness: 0.72, metalness: 0.05 };
  if (bucketKind === "column") return { color: BIM_COLORS.column, roughness: 0.65, metalness: 0.1 };
  if (bucketKind === "tie_beam") return { color: BIM_COLORS.tie_beam, roughness: 0.62, metalness: 0.12 };
  if (bucketKind === "beam") return { color: BIM_COLORS.beam, roughness: 0.62, metalness: 0.12 };
  return { color: BIM_COLORS.footing, roughness: 0.78, metalness: 0.05 };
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

function buildCoveringPolygonMesh(el, { baseOpacity, wireframe, selected }) {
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

  const { roughness, metalness } = coveringMaterialProps(el.category, el.subtype);
  const mat = makeBimMat(el.colorHex, {
    opacity: baseOpacity,
    wireframe,
    doubleSide: true,
    selected,
    roughness,
    metalness,
  });
  const ud = makeCoveringUserData(el);
  const mesh = new THREE.Mesh(geo, mat);
  mesh.position.set(cx, el.y0, cz);
  mesh.userData = ud;
  addOutline(mesh, geo, BIM_COLORS.wallEdge, 0.35);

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
    const lipMat = makeBimMat(el.colorHex, {
      opacity: baseOpacity,
      wireframe,
      doubleSide: baseOpacity < 0.995,
      selected,
      roughness,
      metalness,
    });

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
      addOutline(lipMesh, lipGeo, BIM_COLORS.wallEdge, selected ? 0.8 : 0.3);
      grp.add(lipMesh);
    }
    return grp;
  }

  mesh.name = `bimCovering_${el.id}`;
  return mesh;
}

function buildCoveringWallBandGroup(el, { baseOpacity, wireframe, selected }) {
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
  const mat = makeBimMat(el.colorHex, {
    opacity: baseOpacity,
    wireframe,
    doubleSide: baseOpacity < 0.995,
    selected,
    roughness,
    metalness,
  });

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
      addOutline(mesh, geo, BIM_COLORS.wallEdge, selected ? 0.8 : 0.3);
    }
    grp.add(mesh);
  }
  return grp;
}

function buildCoveringSkirtingPolyGroup(el, { baseOpacity, wireframe, selected }) {
  const grp = new THREE.Group();
  grp.name = `bimCovering_${el.id}`;
  const ud = makeCoveringUserData(el);
  grp.userData = ud;
  const { roughness, metalness } = coveringMaterialProps(el.category, el.subtype);
  const mat = makeBimMat(el.colorHex, {
    opacity: baseOpacity,
    wireframe,
    selected,
    roughness,
    metalness,
  });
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
    archOpacity = 0.72,
    structOpacity = 0.92,
    finishOpacity = 1.0,
    wireframe = false,
    selectedBimId = null,
    instanced = false,
  } = opts || {};

  const sceneData = bimModelOrData?.__isBimSceneData
    ? bimModelOrData
    : buildBimSceneData(bimModelOrData, { visibleFloors, visibleDisciplines, showGrids, showFinishes });

  const root = new THREE.Group();
  root.name = "bimRoot";
  root.userData = { bimRoot: true, sceneData };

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

  const matCache = new Map();
  const unitBoxGeo = new THREE.BoxGeometry(1, 1, 1);
  // key: `${discipline}|${bucketKind}|${reviewed ? 1 : 0}`
  const instBuckets = new Map();
  // key: `${discipline}|${reviewed ? 1 : 0}`
  const edgeBuckets = new Map();

  for (const el of sceneData.elements) {
    if (!el.visible) continue;
    if (el.isCovering && !showFinishes) continue;
    const isStruct = el.discipline === "structural";
    const baseOpacity = el.isCovering ? finishOpacity : isStruct ? structOpacity : archOpacity;
    const selected = Boolean(selectedBimId && el.id === selectedBimId);
    const buildOpts = { baseOpacity, wireframe, selected, matCache };

    // Batch non-selected box-shaped elements into InstancedMesh + merged LineSegments when enabled
    const isBatchableBox =
      Boolean(instanced) &&
      !selected &&
      !el.isCovering &&
      (el.kind === "column" ||
        el.kind === "beam" ||
        el.kind === "tie_beam" ||
        el.kind === "footing" ||
        (el.kind === "wall" && (!el.openings || el.openings.length === 0)));

    if (isBatchableBox) {
      const disc = isStruct ? "structural" : "architectural";
      const revFlag = el.reviewed ? 1 : 0;
      const bKey = `${disc}|${el.kind}|${revFlag}`;
      let bucket = instBuckets.get(bKey);
      if (!bucket) {
        bucket = { discipline: disc, kind: el.kind, reviewed: Boolean(el.reviewed), baseOpacity, items: [], matrices: [] };
        instBuckets.set(bKey, bucket);
      }
      const m4 = computeInstancedBoxTransform(el);
      bucket.items.push(el);
      bucket.matrices.push(m4);

      const eKey = `${disc}|${revFlag}`;
      let eBucket = edgeBuckets.get(eKey);
      if (!eBucket) {
        eBucket = { discipline: disc, reviewed: Boolean(el.reviewed), matrices: [] };
        edgeBuckets.set(eKey, eBucket);
      }
      eBucket.matrices.push(m4);
      continue;
    }

    let obj = null;
    if (el.isCovering) obj = buildCoveringObject(el, buildOpts);
    else if (el.kind === "wall") obj = buildWallGroup(el, buildOpts);
    else if (el.kind === "column") obj = buildColumnMesh(el, buildOpts);
    else if (el.kind === "beam" || el.kind === "tie_beam") obj = buildBeamMesh(el, buildOpts);
    else if (el.kind === "footing") obj = buildFootingMesh(el, buildOpts);
    else if (el.kind === "slab") obj = buildSlabMesh(el, buildOpts);

    if (obj) {
      if (el.isCovering) finishesGroup.add(obj);
      else if (isStruct) structGroup.add(obj);
      else archGroup.add(obj);
    }
  }

  for (const bucket of instBuckets.values()) {
    const spec = boxMaterialSpec(bucket.kind);
    const effOpacity = bucket.reviewed ? bucket.baseOpacity : Math.min(bucket.baseOpacity, 0.55) * 0.85;
    const mat = makeBimMat(
      spec.color,
      { opacity: effOpacity, wireframe, roughness: spec.roughness, metalness: spec.metalness },
      matCache
    );
    const count = bucket.items.length;
    const inst = new THREE.InstancedMesh(unitBoxGeo, mat, count);
    inst.name = `bimInst_${bucket.discipline}_${bucket.kind}_${bucket.reviewed ? "rev" : "prop"}`;
    for (let i = 0; i < count; i++) {
      inst.setMatrixAt(i, bucket.matrices[i]);
    }
    inst.instanceMatrix.needsUpdate = true;
    inst.frustumCulled = false;
    if (typeof inst.computeBoundingBox === "function") inst.computeBoundingBox();
    if (typeof inst.computeBoundingSphere === "function") inst.computeBoundingSphere();
    inst.userData = {
      bimPick: true,
      isInstancedBim: true,
      discipline: bucket.discipline,
      kind: bucket.kind,
      pickMeta: bucket.items.map((el) => makePickUserData(el)),
    };
    if (bucket.discipline === "structural") structGroup.add(inst);
    else archGroup.add(inst);
  }

  for (const eBucket of edgeBuckets.values()) {
    if (!eBucket.matrices.length) continue;
    const isStruct = eBucket.discipline === "structural";
    const edgeColor = eBucket.reviewed
      ? (isStruct ? BIM_COLORS.structEdge : BIM_COLORS.wallEdge)
      : BIM_COLORS.proposalEdge;
    const edgeOpacity = eBucket.reviewed ? (isStruct ? 0.7 : 0.5) : (isStruct ? 0.95 : 0.9);
    const mergedEdges = buildMergedBoxEdges(eBucket.matrices, edgeColor, edgeOpacity, matCache);
    mergedEdges.name = `bimEdges_${eBucket.discipline}_${eBucket.reviewed ? "rev" : "prop"}`;
    if (isStruct) structGroup.add(mergedEdges);
    else archGroup.add(mergedEdges);
  }

  // Only keep unitBoxGeo if at least one InstancedMesh used it
  if (instBuckets.size === 0) unitBoxGeo.dispose();

  const gridsGroup = buildGridsGroup(showGrids ? sceneData.grids : []);
  root.add(archGroup, finishesGroup, structGroup, gridsGroup);
  return root;
}
