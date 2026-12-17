// Pure CAD double-precision analytical takeoff metrics and Takeoff shape synchronization.
// Zero DOM, React, or Vite-only dependencies.

import { conditionSurfaceHeight } from "../genericConditions.js";
import { pitchFactor } from "../conditionDefaults.js";
import {
  FEET_PER_METER,
  metersPerUnit,
  SQFT_PER_M2,
  UNIT_METERS,
  worldToNorm,
} from "./coords.js";
import {
  arcSweep,
  bulgeLoopSignedArea,
  bulgeToArc,
  cloneEntity,
  ellipseParamSpan,
  makeCadId,
  pointInBulgeLoop,
  polygonSignedArea,
  sampleArc,
  sampleCircle,
  sampleEllipse,
  samplePolyline,
  sampleSpline,
  wallToPolygons,
} from "./cadMath.js";

const clean = (v) => {
  if (!Number.isFinite(v)) return 0;
  const r = Number(v.toFixed(10));
  return Object.is(r, -0) ? 0 : r;
};

// 16-point Gauss-Legendre nodes & weights on [-1, 1] for exact elliptic arc length (< 1e-13 error)
const GL_NODES = [
  -0.9894009349916499, -0.9445750230732326, -0.8656312023878318, -0.7554044083550030,
  -0.6178762444026438, -0.4580167776572274, -0.2816035507792589, -0.0950125098376374,
   0.0950125098376374,  0.2816035507792589,  0.4580167776572274,  0.6178762444026438,
   0.7554044083550030,  0.8656312023878318,  0.9445750230732326,  0.9894009349916499,
];
const GL_WEIGHTS = [
  0.0271524594117541, 0.0622535239386479, 0.0951585116824928, 0.1246289712555339,
  0.1495959888165767, 0.1691565193950025, 0.1826034150449236, 0.1894506104550685,
  0.1894506104550685, 0.1826034150449236, 0.1691565193950025, 0.1495959888165767,
  0.1246289712555339, 0.0951585116824928, 0.0622535239386479, 0.0271524594117541,
];

function ellipseArcLength(a, b, t0, t1) {
  const segs = Math.max(4, Math.ceil(Math.abs(t1 - t0) / (Math.PI / 4)));
  let total = 0;
  for (let s = 0; s < segs; s++) {
    const s0 = t0 + ((t1 - t0) * s) / segs;
    const s1 = t0 + ((t1 - t0) * (s + 1)) / segs;
    const half = (s1 - s0) * 0.5;
    const mid = (s0 + s1) * 0.5;
    let sum = 0;
    for (let i = 0; i < GL_NODES.length; i++) {
      const t = mid + half * GL_NODES[i];
      const st = Math.sin(t), ct = Math.cos(t);
      sum += GL_WEIGHTS[i] * Math.hypot(a * st, b * ct);
    }
    total += Math.abs(half) * sum;
  }
  return total;
}

export function bulgeLoopLength(pts, closed = true) {
  if (!Array.isArray(pts) || pts.length < 2) return 0;
  let len = 0;
  const count = closed ? pts.length : pts.length - 1;
  for (let i = 0; i < count; i++) {
    const p1 = pts[i], p2 = pts[(i + 1) % pts.length];
    const arc = bulgeToArc(p1, p2, p1[2]);
    if (arc) len += arc.r * Math.abs(arc.theta);
    else len += Math.hypot(p2[0] - p1[0], p2[1] - p1[1]);
  }
  return len;
}

function entityCentroid(entity) {
  if (!entity) return null;
  switch (entity.type) {
    case "LINE":
      return [(entity.x1 + entity.x2) * 0.5, (entity.y1 + entity.y2) * 0.5];
    case "CIRCLE":
    case "ARC":
    case "ELLIPSE":
      return [entity.cx, entity.cy];
    case "LWPOLYLINE": {
      const pts = entity.pts || [];
      if (!pts.length) return null;
      return [pts.reduce((s, p) => s + p[0], 0) / pts.length, pts.reduce((s, p) => s + p[1], 0) / pts.length];
    }
    case "SPLINE": {
      const pts = entity.sampled?.length ? entity.sampled : entity.controlPts || [];
      if (!pts.length) return null;
      return [pts.reduce((s, p) => s + p[0], 0) / pts.length, pts.reduce((s, p) => s + p[1], 0) / pts.length];
    }
    case "HATCH": {
      const pts = entity.loops?.[0] || [];
      if (!pts.length) return null;
      return [pts.reduce((s, p) => s + p[0], 0) / pts.length, pts.reduce((s, p) => s + p[1], 0) / pts.length];
    }
    case "WALL": {
      const pts = entity.pts || [];
      if (!pts.length) return null;
      return [pts.reduce((s, p) => s + p[0], 0) / pts.length, pts.reduce((s, p) => s + p[1], 0) / pts.length];
    }
    case "DIMENSION":
      if (entity.p1 && entity.p2) return [(entity.p1[0] + entity.p2[0]) * 0.5, (entity.p1[1] + entity.p2[1]) * 0.5];
      return entity.defPt || null;
    case "TEXT":
    case "MTEXT":
    case "INSERT":
      return [entity.x, entity.y];
    default:
      return null;
  }
}

export function resolveDetailRegion(centroid, detailRegions = []) {
  if (!centroid || !Array.isArray(detailRegions) || !detailRegions.length) return null;
  const [cx, cy] = centroid;
  let best = null, bestArea = Infinity;
  for (const r of detailRegions) {
    if (!r) continue;
    const minX = Math.min(r.minX, r.maxX), maxX = Math.max(r.minX, r.maxX);
    const minY = Math.min(r.minY, r.maxY), maxY = Math.max(r.minY, r.maxY);
    if (cx >= minX && cx <= maxX && cy >= minY && cy <= maxY) {
      const a = (maxX - minX) * (maxY - minY);
      if (a < bestArea) { bestArea = a; best = r; }
    }
  }
  return best;
}

/**
 * Exact double-precision CAD entity measurement in meters/feet, including detail-region scale multipliers.
 */
export function measureCadEntity(entity, units = { code: "mm", meters_per_unit: 0.001 }, detailRegions = null) {
  const regions = detailRegions ?? units?.detail_regions ?? [];
  const baseMPerU = metersPerUnit(units);
  const region = resolveDetailRegion(entityCentroid(entity), regions);
  const scaleMult = Number(region?.scale_multiplier) > 0 ? Number(region.scale_multiplier) : 1;
  const mPerU = baseMPerU * scaleMult;
  const m2PerU2 = mPerU * mPerU;

  let areaWorld = 0;
  let lenWorld = 0;
  let wallGrossWorld = 0;
  let wallOpeningsWorld = 0;
  let wallNetWorld = 0;
  let count = 0;

  if (entity) {
    switch (entity.type) {
      case "LINE":
        lenWorld = Math.hypot(entity.x2 - entity.x1, entity.y2 - entity.y1);
        break;

      case "LWPOLYLINE": {
        const closed = Boolean(entity.closed);
        lenWorld = bulgeLoopLength(entity.pts, closed);
        if (closed) {
          areaWorld = Math.abs(bulgeLoopSignedArea(entity.pts));
          for (const h of entity.holes || []) {
            areaWorld -= Math.abs(bulgeLoopSignedArea(h));
            lenWorld += bulgeLoopLength(h, true);
          }
          areaWorld = Math.max(0, areaWorld);
        }
        break;
      }

      case "CIRCLE":
        areaWorld = Math.PI * entity.r * entity.r;
        lenWorld = 2 * Math.PI * entity.r;
        break;

      case "ARC":
        lenWorld = entity.r * arcSweep(entity.startAngle ?? 0, entity.endAngle ?? 0);
        break;

      case "ELLIPSE": {
        const a = Math.hypot(entity.mx || 0, entity.my || 0);
        const b = a * (Number.isFinite(entity.ratio) ? entity.ratio : 1);
        const { start, span, full } = ellipseParamSpan(entity);
        lenWorld = ellipseArcLength(a, b, start, start + span);
        if (full) areaWorld = Math.PI * a * b;
        break;
      }

      case "SPLINE": {
        const pts = sampleSpline(entity, { repeatStart: false });
        lenWorld = bulgeLoopLength(pts, Boolean(entity.closed));
        if (entity.closed) areaWorld = Math.abs(polygonSignedArea(pts));
        break;
      }

      case "HATCH": {
        const loops = entity.loops || [];
        let netArea = 0;
        for (let i = 0; i < loops.length; i++) {
          const lp = loops[i];
          lenWorld += bulgeLoopLength(lp, true);
          const loopArea = Math.abs(bulgeLoopSignedArea(lp));
          // Determine nesting depth for even-odd island deduction
          let depth = 0;
          const testPt = lp[0];
          if (testPt) {
            for (let j = 0; j < loops.length; j++) {
              if (i !== j && pointInBulgeLoop(testPt, loops[j])) depth++;
            }
          }
          netArea += depth % 2 === 0 ? loopArea : -loopArea;
        }
        areaWorld = Math.max(0, netArea);
        break;
      }

      case "WALL": {
        lenWorld = bulgeLoopLength(entity.pts, false);
        const h = Number(entity.height) || 0;
        wallGrossWorld = lenWorld * h;
        for (const op of entity.openings || []) {
          wallOpeningsWorld += Math.max(0, (Number(op?.width) || 0) * (Number(op?.height) || 0));
        }
        wallNetWorld = Math.max(0, wallGrossWorld - wallOpeningsWorld);
        areaWorld = wallNetWorld;
        break;
      }

      case "DIMENSION": {
        lenWorld = Number.isFinite(entity.measured)
          ? entity.measured
          : (entity.p1 && entity.p2 ? Math.hypot(entity.p2[0] - entity.p1[0], entity.p2[1] - entity.p1[1]) : 0);
        count = 1;
        break;
      }

      case "TEXT":
      case "MTEXT":
      case "INSERT":
        count = 1;
        break;

      default:
        break;
    }
  }

  const area_m2 = clean(areaWorld * m2PerU2);
  const area_sf = clean(area_m2 * SQFT_PER_M2);
  const length_m = clean(lenWorld * mPerU);
  const length_lf = clean(length_m * FEET_PER_METER);
  const wall_sf = clean(wallGrossWorld * m2PerU2 * SQFT_PER_M2);
  const wall_sf_net = clean(wallNetWorld * m2PerU2 * SQFT_PER_M2);
  const openings_sf = clean(wallOpeningsWorld * m2PerU2 * SQFT_PER_M2);

  return {
    area_m2,
    area_sf,
    length_m,
    length_lf,
    wall_sf,
    wall_sf_net,
    openings_sf,
    count,
    detail_region_id: region?.id ?? null,
    scale_multiplier: scaleMult,
  };
}

function linearVertFt(s, cond) {
  if (s?.origin?.derived) return { rise: 0, drop: 0 };
  const pick = (own, dflt) => {
    const v = own != null && own !== "" ? Number(own) : Number(dflt);
    return Number.isFinite(v) && v > 0 ? v : 0;
  };
  return { rise: pick(s?.rise_ft, cond?.rise_ft), drop: pick(s?.drop_ft, cond?.drop_ft) };
}

function firstFiniteNum(...vals) {
  for (const v of vals) {
    if (v === null || v === undefined || v === "") continue;
    const n = Number(v);
    if (Number.isFinite(n)) return n;
  }
  return null;
}

function firstPositiveNum(...vals) {
  for (const v of vals) {
    if (v === null || v === undefined || v === "") continue;
    const n = Number(v);
    if (Number.isFinite(n) && n > 0) return n;
  }
  return null;
}

function applyCadFinishMetrics(out, shape, cond, { cw, role, openSf = 0, grossSf = 0 } = {}) {
  const isFinish = shape?.origin?.source === "detail_finishes" || Boolean(cond?.detail_finish || cond?.finish_category);
  const thicknessMm = firstFiniteNum(
    shape?.thickness_mm,
    cw?.thickness_mm,
    shape?.computed?.thickness_mm,
    shape?.origin?.thickness_mm,
    cond?.thickness_mm,
    cond?.params?.thickness_mm
  );

  if (role === "linear") {
    const skirtH = firstPositiveNum(
      shape?.skirting_height_m,
      cw?.skirting_height_m,
      shape?.origin?.skirting_height_m,
      cond?.skirting_height_m,
      cond?.params?.skirting_height_m
    );
    const hasAreaM2 = shape?.area_m2 != null || cw?.area_m2 != null || shape?.computed?.area_m2 != null;
    if (skirtH != null) {
      out.area_m2 = clean((out.length_m || 0) * skirtH);
    } else if (out.area_sf > 0 && (hasAreaM2 || thicknessMm != null || isFinish)) {
      out.area_m2 = clean(out.area_sf / SQFT_PER_M2);
    } else if (hasAreaM2) {
      const prevAreaM2 = firstFiniteNum(shape?.area_m2, cw?.area_m2, shape?.computed?.area_m2);
      const prevLenM = firstPositiveNum(shape?.length_m, cw?.length_m, shape?.computed?.length_m);
      if (prevAreaM2 != null && prevLenM != null && out.length_m != null) {
        out.area_m2 = clean(prevAreaM2 * (out.length_m / prevLenM));
      } else if (prevAreaM2 != null) {
        out.area_m2 = clean(prevAreaM2);
      }
    }
  } else if (role === "surface_area") {
    const hasWallSfNet =
      shape?.wall_sf_net != null ||
      cw?.wall_sf_net != null ||
      shape?.computed?.wall_sf_net != null ||
      isFinish;
    if (hasWallSfNet && out.wall_sf_net == null && out.area_sf != null) {
      out.wall_sf_net = clean(out.area_sf);
    }
    const hasOpeningsM2 =
      openSf > 0 ||
      shape?.openings_m2 != null ||
      cw?.openings_m2 != null ||
      shape?.computed?.openings_m2 != null ||
      shape?.origin?.derived?.openings_m2 != null ||
      isFinish;
    if (hasOpeningsM2) {
      if (openSf > 0) {
        out.openings_m2 = clean(Math.min(openSf, grossSf) / SQFT_PER_M2);
      } else {
        const prevOpenM2 = firstFiniteNum(
          shape?.origin?.derived?.openings_m2,
          shape?.openings_m2,
          cw?.openings_m2,
          shape?.computed?.openings_m2
        );
        out.openings_m2 = clean(prevOpenM2 ?? 0);
      }
    }
    if (
      out.area_m2 == null &&
      (shape?.area_m2 != null ||
        cw?.area_m2 != null ||
        shape?.computed?.area_m2 != null ||
        thicknessMm != null ||
        openSf > 0 ||
        isFinish)
    ) {
      out.area_m2 = clean((out.area_sf || 0) / SQFT_PER_M2);
    }
  }

  if (role === "floor_area" && out.area_sf != null) {
    const riserM = firstPositiveNum(
      shape?.drop_ceiling_riser_m,
      cw?.drop_ceiling_riser_m,
      shape?.computed?.drop_ceiling_riser_m,
      shape?.origin?.drop_ceiling_riser_m,
      shape?.origin?.derived?.drop_ceiling_riser_m,
      cond?.drop_ceiling_riser_m,
      cond?.params?.drop_ceiling_riser_m
    );
    const upturnM = firstPositiveNum(
      shape?.upturn_m,
      shape?.waterproofing_upturn_m,
      cw?.upturn_m,
      shape?.computed?.upturn_m,
      shape?.origin?.upturn_m,
      shape?.origin?.derived?.upturn_m,
      cond?.waterproofing_upturn_m,
      cond?.upturn_m,
      cond?.params?.waterproofing_upturn_m
    );
    if (riserM != null) {
      const riserPerimM =
        firstPositiveNum(shape?.riser_perimeter_m, cw?.riser_perimeter_m, shape?.computed?.riser_perimeter_m) ??
        (out.length_m ?? (out.perimeter_lf || 0) / FEET_PER_METER);
      const extraM2 = riserPerimM * riserM;
      out.area_m2 = clean((out.area_m2 ?? out.area_sf / SQFT_PER_M2) + extraM2);
      out.area_sf = clean(out.area_sf + extraM2 * SQFT_PER_M2);
      out.drop_ceiling_riser_m = clean(riserM);
    }
    if (upturnM != null) {
      const explicitNetPerimM = firstFiniteNum(
        shape?.net_perimeter_m,
        cw?.net_perimeter_m,
        shape?.computed?.net_perimeter_m,
        shape?.origin?.net_perimeter_m,
        shape?.origin?.derived?.net_perimeter_m
      );
      const derivedOpenM =
        firstPositiveNum(shape?.origin?.derived?.openings_m) ??
        (firstPositiveNum(shape?.origin?.derived?.openings_lf) != null
          ? firstPositiveNum(shape?.origin?.derived?.openings_lf) / FEET_PER_METER
          : null);
      const basePerimM = out.length_m ?? (out.perimeter_lf || 0) / FEET_PER_METER;
      const netPerimM =
        explicitNetPerimM != null && explicitNetPerimM >= 0
          ? explicitNetPerimM
          : derivedOpenM != null
            ? Math.max(0, basePerimM - derivedOpenM)
            : basePerimM;
      const extraM2 = netPerimM * upturnM;
      out.area_m2 = clean((out.area_m2 ?? out.area_sf / SQFT_PER_M2) + extraM2);
      out.area_sf = clean(out.area_sf + extraM2 * SQFT_PER_M2);
      out.upturn_m = clean(upturnM);
      if (explicitNetPerimM != null || derivedOpenM != null) {
        out.net_perimeter_m = clean(netPerimM);
      }
    }
  }

  if (thicknessMm != null && thicknessMm >= 0) {
    out.thickness_mm = clean(thicknessMm);
  }
  if (thicknessMm != null && thicknessMm > 0) {
    const areaForVolM2 =
      out.area_m2 != null
        ? out.area_m2
        : out.area_sf != null
          ? out.area_sf / SQFT_PER_M2
          : firstFiniteNum(shape?.area_m2, cw?.area_m2, shape?.computed?.area_m2) ?? 0;
    out.volume_m3 = clean(areaForVolM2 * (thicknessMm / 1000));
  } else {
    const explicitVol = firstFiniteNum(shape?.volume_m3, cw?.volume_m3, shape?.computed?.volume_m3);
    if (explicitVol != null) {
      out.volume_m3 = clean(explicitVol);
    }
  }

  return out;
}

/**
 * Exact double-precision computation for a Takeoff shape carrying `shape.cad_world`.
 * Keeps full parity with shapeMetrics.js roles (floor_area, deduct, linear, surface_area, count).
 */
export function computeCadWorldShapeMetrics(shape, cond = null) {
  const cw = shape?.cad_world;
  if (!cw) return {};
  const role = shape.measure_role || "floor_area";
  if (role === "count") {
    const count = Number.isFinite(cw.count) ? cw.count : 1;
    return applyCadFinishMetrics({ count }, shape, cond, { cw, role });
  }

  const units = cw.units || {
    code: cw.units_code || "mm",
    meters_per_unit: cw.meters_per_unit || UNIT_METERS[cw.units_code] || UNIT_METERS.mm,
    detail_regions: cw.detail_regions || [],
  };
  const detailRegions = cw.detail_regions ?? units.detail_regions ?? [];

  // Normalize entities list (either explicit entities, single entity, or outer/holes polygon from room finder)
  let cadEntities = [];
  if (Array.isArray(cw.entities) && cw.entities.length) {
    cadEntities = cw.entities;
  } else if (cw.entity) {
    cadEntities = [cw.entity];
  } else if (Array.isArray(cw.outer) && cw.outer.length >= 2) {
    cadEntities = [{
      type: "LWPOLYLINE",
      pts: cw.outer,
      holes: Array.isArray(cw.holes) ? cw.holes : [],
      closed: role === "floor_area" || role === "deduct" || cw.closed === true,
    }];
  }

  let totalAreaM2 = 0;
  let totalAreaSf = 0;
  let totalLenM = 0;
  let totalLenLf = 0;
  let totalWallOpeningsSf = 0;
  let wallHeightFtFromEntity = 0;

  for (const ent of cadEntities) {
    if (ent.type === "WALL" && (role === "floor_area" || role === "deduct")) {
      const mPerU = metersPerUnit(units);
      const region = resolveDetailRegion(entityCentroid(ent), detailRegions);
      const scaleMult = Number(region?.scale_multiplier) > 0 ? Number(region.scale_multiplier) : 1;
      const effM = mPerU * scaleMult;
      const polys = wallToPolygons(ent);
      let fpAreaWorld = 0;
      let fpPerimWorld = 0;
      for (const poly of polys) {
        fpAreaWorld += Math.abs(polygonSignedArea(poly));
        fpPerimWorld += bulgeLoopLength(poly, true);
      }
      const fpM2 = fpAreaWorld * effM * effM;
      const fpM = fpPerimWorld * effM;
      totalAreaM2 += fpM2;
      totalAreaSf += fpM2 * SQFT_PER_M2;
      totalLenM += fpM;
      totalLenLf += fpM * FEET_PER_METER;
      continue;
    }
    const m = measureCadEntity(ent, units, detailRegions);
    totalAreaM2 += m.area_m2;
    totalAreaSf += m.area_sf;
    totalLenM += m.length_m;
    totalLenLf += m.length_lf;
    totalWallOpeningsSf += m.openings_sf;
    if (ent.type === "WALL" && Number(ent.height) > 0 && !wallHeightFtFromEntity) {
      const mPerU = metersPerUnit(units) * (m.scale_multiplier || 1);
      wallHeightFtFromEntity = Number(ent.height) * mPerU * FEET_PER_METER;
    }
  }

  const pf = shape.stair ? 1 : pitchFactor(cond?.pitch_rise ?? cond?.params?.pitch_rise);

  if (role === "surface_area") {
    const fallbackH = conditionSurfaceHeight(cond);
    if (
      shape.height_override !== true &&
      !Number(shape.height_ft) &&
      fallbackH === null &&
      cond?.parameter_metadata?.height_ft &&
      !(wallHeightFtFromEntity > 0)
    ) {
      throw new Error("Wall height needs a resolved parameter in feet.");
    }
    const h = shape.height_override === true
      ? Number(shape.height_ft) || 0
      : Number(shape.height_ft) || fallbackH || wallHeightFtFromEntity || 0;
    const gross = totalLenLf * h;
    const derivedOpenSf = Number(shape.origin?.derived?.openings_sf)
      || (Number(shape.origin?.derived?.openings_m2) > 0 ? Number(shape.origin.derived.openings_m2) * SQFT_PER_M2 : 0)
      || (Number(cw.openings_m2) > 0 ? Number(cw.openings_m2) * SQFT_PER_M2 : 0);
    const openSf = totalWallOpeningsSf + derivedOpenSf;
    if (openSf > 0) {
      const net = Math.max(0, gross - openSf);
      return applyCadFinishMetrics({
        area_sf: clean(net),
        perimeter_lf: clean(totalLenLf),
        length_m: clean(totalLenM),
        wall_sf: clean(gross),
        openings_sf: clean(Math.min(openSf, gross)),
        wall_sf_net: clean(net),
        ...(Array.isArray(shape.computed?.openings) ? { openings: shape.computed.openings } : {}),
      }, shape, cond, { cw, role, openSf, grossSf: gross });
    }
    return applyCadFinishMetrics({
      area_sf: clean(gross),
      perimeter_lf: clean(totalLenLf),
      length_m: clean(totalLenM),
    }, shape, cond, { cw, role, openSf: 0, grossSf: gross });
  }

  if (role === "linear") {
    const open = Number(shape.origin?.derived?.openings_lf)
      || (Number(shape.origin?.derived?.openings_m) > 0 ? Number(shape.origin.derived.openings_m) * FEET_PER_METER : 0);
    const LF = Math.max(0, totalLenLf - open);
    const netLenM = Math.max(0, totalLenM - open / FEET_PER_METER);
    const tIn = Number(cond?.thickness_in) || 0;
    const { rise, drop } = linearVertFt(shape, cond);
    const vert = rise + drop;
    const legs = vert > 0 ? { vertical_lf: clean(vert) } : {};
    if (pf !== 1) {
      const total = LF * pf + vert;
      return applyCadFinishMetrics({
        perimeter_lf: clean(total),
        area_sf: tIn > 0 ? clean((total * tIn) / 12) : 0,
        length_m: clean(netLenM * pf),
        plan_lf: clean(LF),
        pitch_factor: +pf.toFixed(4),
        ...legs,
      }, shape, cond, { cw, role });
    }
    const total = LF + vert;
    return applyCadFinishMetrics({
      perimeter_lf: clean(total),
      area_sf: tIn > 0 ? clean((total * tIn) / 12) : 0,
      length_m: clean(netLenM),
      ...(vert > 0 ? { plan_lf: clean(LF) } : {}),
      ...legs,
    }, shape, cond, { cw, role });
  }

  // floor_area | deduct
  const out = {
    area_sf: clean(totalAreaSf),
    perimeter_lf: clean(totalLenLf),
    area_m2: clean(totalAreaM2),
    length_m: clean(totalLenM),
  };
  if (pf !== 1) {
    out.plan_sf = out.area_sf;
    out.area_sf = clean(totalAreaSf * pf);
    out.area_m2 = clean(totalAreaM2 * pf);
    out.pitch_factor = +pf.toFixed(4);
  }
  return applyCadFinishMetrics(out, shape, cond, { cw, role });
}

function entityToWorldRings(entity) {
  if (!entity) return { outer: [], holes: [] };
  switch (entity.type) {
    case "LINE":
      return { outer: [[entity.x1, entity.y1], [entity.x2, entity.y2]], holes: [] };
    case "LWPOLYLINE":
      return {
        outer: samplePolyline(entity.pts, Boolean(entity.closed), { repeatStart: false }),
        holes: (entity.holes || []).map((h) => samplePolyline(h, true, { repeatStart: false })),
      };
    case "CIRCLE":
      return { outer: sampleCircle(entity, 64).slice(0, -1), holes: [] };
    case "ARC":
      return { outer: sampleArc(entity), holes: [] };
    case "ELLIPSE": {
      const { full } = ellipseParamSpan(entity);
      const pts = sampleEllipse(entity);
      if (full && pts.length > 1) pts.pop();
      return { outer: pts, holes: [] };
    }
    case "SPLINE":
      return { outer: sampleSpline(entity, { repeatStart: false }), holes: [] };
    case "HATCH": {
      const loops = entity.loops || [];
      if (!loops.length) return { outer: [], holes: [] };
      const outer = samplePolyline(loops[0], true, { repeatStart: false });
      const holes = loops.slice(1).map((lp) => samplePolyline(lp, true, { repeatStart: false }));
      return { outer, holes };
    }
    case "WALL": {
      const polys = wallToPolygons(entity);
      if (entity.pts?.length >= 2) {
        return { outer: entity.pts.map((p) => [p[0], p[1]]), holes: [], wallPolys: polys };
      }
      return { outer: polys[0] || [], holes: [] };
    }
    case "TEXT":
    case "MTEXT":
    case "INSERT":
      return { outer: [[entity.x, entity.y]], holes: [] };
    case "DIMENSION":
      return { outer: entity.p1 && entity.p2 ? [entity.p1, entity.p2] : [], holes: [] };
    default:
      return { outer: [], holes: [] };
  }
}

export function inferMeasureRole(condition, entities = []) {
  if (condition?.measure_role && ["floor_area", "deduct", "linear", "surface_area", "count"].includes(condition.measure_role)) {
    return condition.measure_role;
  }
  const kind = condition?.measure_kind;
  if (kind === "linear") return "linear";
  if (kind === "count" || kind === "each") return "count";

  const hasWallEnt = entities.some((e) => e?.type === "WALL");
  const allWallEnts = entities.length > 0 && entities.every((e) => e?.type === "WALL");
  const isWallCond = Boolean(
    kind === "surface_area" ||
    condition?.type === "wall" ||
    condition?.wall_area ||
    condition?.drywall ||
    condition?.trade === "drywall" ||
    Number(condition?.height_ft ?? condition?.params?.height_ft) > 0 ||
    (Array.isArray(condition?.buildup) && condition.buildup.some((r) => r?.basis === "wall_sf"))
  );

  if (kind === "surface_area" || (isWallCond && kind !== "volume")) return "surface_area";
  if (allWallEnts && kind !== "volume") return "surface_area";
  if (hasWallEnt && isWallCond) return "surface_area";
  if (kind === "area" || kind === "volume") return "floor_area";

  if (entities.length === 1) {
    const t = entities[0]?.type;
    if (t === "INSERT" || t === "TEXT" || t === "MTEXT") return "count";
    if (t === "LINE" || t === "ARC") return "linear";
    if (t === "WALL") return "surface_area";
  }
  return "floor_area";
}

/**
 * Build a Takeoff shape record synchronized with one or more CAD entities (or a `findEnclosedRoom` result).
 */
export function buildTakeoffShapeFromCadEntities(input, scene = {}, condition = null, opts = {}) {
  const frame = scene?.frame || { minX: 0, minY: 0, maxX: 1, maxY: 1 };
  const units = scene?.units || { code: "mm", meters_per_unit: UNIT_METERS.mm, detail_regions: [] };
  const detailRegions = units.detail_regions || [];

  let entities = [];
  let roomGeom = null;
  if (input && !Array.isArray(input) && Array.isArray(input.outer)) {
    roomGeom = input;
    entities = [{
      id: opts.entity_id || makeCadId("room"),
      type: "LWPOLYLINE",
      pts: input.outer,
      holes: input.holes || [],
      closed: true,
    }];
  } else {
    entities = (Array.isArray(input) ? input : [input]).filter(Boolean).map(cloneEntity);
  }

  const measureRole = opts.measure_role || inferMeasureRole(condition, entities);
  const firstEnt = entities[0];
  let outerWorld = [];
  let holesWorld = [];

  if (roomGeom) {
    outerWorld = roomGeom.outer;
    holesWorld = roomGeom.holes || [];
  } else if (firstEnt) {
    if (measureRole === "floor_area" && firstEnt.type === "WALL") {
      const polys = wallToPolygons(firstEnt);
      outerWorld = polys[0] || [];
    } else if (measureRole === "count") {
      const c = entityCentroid(firstEnt) || [0, 0];
      outerWorld = [c];
    } else {
      const rings = entityToWorldRings(firstEnt);
      outerWorld = rings.outer;
      holesWorld = rings.holes;
    }
  }

  const toNormRing = (ring) => ring.map((p) => worldToNorm(p[0], p[1], frame));
  const verts_norm = toNormRing(outerWorld);
  const verts_norm_holes = holesWorld.filter((h) => h.length >= 3).map(toNormRing);

  const firstMet = firstEnt ? measureCadEntity(firstEnt, units, detailRegions) : null;
  const wallHeightFt = firstEnt?.type === "WALL" && Number(firstEnt.height) > 0
    ? clean(Number(firstEnt.height) * metersPerUnit(units) * (firstMet?.scale_multiplier || 1) * FEET_PER_METER)
    : undefined;

  const cad_world = {
    schema: "cad_world_v1",
    units_code: units.code || "mm",
    meters_per_unit: metersPerUnit(units),
    detail_regions: detailRegions,
    detail_region_id: firstMet?.detail_region_id ?? null,
    scale_multiplier: firstMet?.scale_multiplier ?? 1,
    entity_ids: entities.map((e) => e.id).filter(Boolean),
    entities,
    ...(roomGeom ? { outer: roomGeom.outer, holes: roomGeom.holes || [] } : {}),
    ...(opts.thickness_mm != null ? { thickness_mm: opts.thickness_mm } : {}),
    ...(opts.skirting_height_m != null ? { skirting_height_m: opts.skirting_height_m } : {}),
    ...(opts.drop_ceiling_riser_m != null ? { drop_ceiling_riser_m: opts.drop_ceiling_riser_m } : {}),
    ...(opts.upturn_m != null ? { upturn_m: opts.upturn_m } : {}),
    ...(opts.net_perimeter_m != null ? { net_perimeter_m: opts.net_perimeter_m } : {}),
  };

  const shape = {
    id: opts.id || makeCadId("shp"),
    sheet_id: opts.sheet_id ?? scene?.sheet_id ?? null,
    condition_id: opts.condition_id ?? condition?.id ?? null,
    measure_role: measureRole,
    verts_norm,
    ...(verts_norm_holes.length ? { verts_norm_holes } : {}),
    ...(opts.label ? { label: opts.label } : {}),
    ...(wallHeightFt ? { height_ft: wallHeightFt } : {}),
    ...(opts.height_ft != null ? { height_ft: opts.height_ft } : {}),
    ...(opts.thickness_mm != null ? { thickness_mm: opts.thickness_mm } : {}),
    ...(opts.drop_ceiling_riser_m != null ? { drop_ceiling_riser_m: opts.drop_ceiling_riser_m } : {}),
    ...(opts.upturn_m != null ? { upturn_m: opts.upturn_m } : {}),
    ...(opts.net_perimeter_m != null ? { net_perimeter_m: opts.net_perimeter_m } : {}),
    cad_entity_ids: cad_world.entity_ids,
    cad_world,
  };

  shape.computed = computeCadWorldShapeMetrics(shape, condition);
  return shape;
}

/**
 * Re-sync an existing Takeoff shape when its bound CAD entity is edited, preserving shape metadata & overrides.
 */
export function syncTakeoffShapeWithCadEntity(shape, entityOrEntities, scene = {}, condition = null) {
  if (!shape) return buildTakeoffShapeFromCadEntities(entityOrEntities, scene, condition);
  const rebuilt = buildTakeoffShapeFromCadEntities(entityOrEntities, scene, condition, {
    id: shape.id,
    sheet_id: shape.sheet_id ?? scene?.sheet_id,
    condition_id: shape.condition_id ?? condition?.id,
    measure_role: shape.measure_role,
    label: shape.label,
    ...(shape.height_override ? { height_ft: shape.height_ft } : {}),
    ...(shape.cad_world?.thickness_mm != null ? { thickness_mm: shape.cad_world.thickness_mm } : {}),
    ...(shape.cad_world?.skirting_height_m != null ? { skirting_height_m: shape.cad_world.skirting_height_m } : {}),
    ...(shape.cad_world?.drop_ceiling_riser_m != null ? { drop_ceiling_riser_m: shape.cad_world.drop_ceiling_riser_m } : {}),
    ...(shape.cad_world?.upturn_m != null ? { upturn_m: shape.cad_world.upturn_m } : {}),
    ...(shape.cad_world?.net_perimeter_m != null ? { net_perimeter_m: shape.cad_world.net_perimeter_m } : {}),
  });

  const merged = {
    ...shape,
    verts_norm: rebuilt.verts_norm,
    cad_entity_ids: rebuilt.cad_entity_ids,
    cad_world: rebuilt.cad_world,
  };
  if (rebuilt.verts_norm_holes?.length) merged.verts_norm_holes = rebuilt.verts_norm_holes;
  else delete merged.verts_norm_holes;
  if (!shape.height_override && rebuilt.height_ft != null) merged.height_ft = rebuilt.height_ft;

  merged.computed = computeCadWorldShapeMetrics(merged, condition);
  return merged;
}
