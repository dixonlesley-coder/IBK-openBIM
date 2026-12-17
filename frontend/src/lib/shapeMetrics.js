// The ONE role-aware shape-quantity computer — extracted verbatim from
// TakeoffCanvas.recomputeShape so callers that have no mounted panel can
// price a shape too: the load-time quantity heal (a shape that ARRIVES
// without `computed` — the R2 archive recovery restored Mayflower's takeoffs
// as geometry-only — draws fine but reads as 0 SF in every summer and
// silently zeroes its condition's materials), and node tests.
// recomputeShape stays the canvas-side wrapper (panel dims + scale + cond
// lookup); the math lives here, once.
//
// `dims` is the sheet's logical image size — pdf.js viewport at
// RENDER_SCALE, the same frame verts_norm normalizes against. `upp` is that
// sheet's units-per-px at the SAME baseline. `cond` is the shape's condition
// record (surface height / linear thickness defaults).
import { conditionSurfaceHeight } from "./genericConditions.js";
import { requireCalibration } from "./calibration.js";
import { closedMetrics, openLen, polyWithHolesMetrics } from "./geometry.js";
import { minAreaRect } from "./geometry.js";
import { flattenCurve } from "./curve.js";
import { stairMetrics, flightRect } from "./stairs.js";
import { drywallMetrics } from "../suites/drywall/measurement.js";
import { flooringSurfaceMetrics, hasFlooringSurface } from './flooringSurfaceMetrics.js';
import { pitchFactor } from './conditionDefaults.js';
import { computeCadWorldShapeMetrics } from './cad/cadMetrics.js';

// A pitched condition (roofing, a ramp — audit #80) is drawn in plan; its sloped quantity is the plan quantity × the
// slope factor √(1 + (rise/12)²). The rise rides the condition (pitch_rise, inches per 12) or a generic condition's
// params. Areas and linear runs (rakes, rafters drawn along the fall) take it; walls and counts never do. The plan
// figure stays on the record so the estimate can show both.
const conditionPitch = (cond) => pitchFactor(cond?.pitch_rise ?? cond?.params?.pitch_rise);

// SPDX-License-Identifier: AGPL-3.0-only (linearVerticalFt, ported from upstream OpenTakeoff 7e3986b; Copyright 2026
// OpenTakeoff contributors; see THIRD-PARTY-NOTICES.md)
/** The vertical legs a linear run carries (open-source #441, ported 2026-11-20): rise and drop in feet. The condition's
 *  rise_ft / drop_ft are the DEFAULTS for its runs and re-flow them live (as thickness does); a run that carries its own
 *  rise_ft or drop_ft overrides that field outright, even to 0 (a run with no drop is a stated fact). Each field resolves
 *  on its own. Negative or non-numeric values read as 0. A DERIVED run (base from a room's perimeter, a transition) is a
 *  floor-level line by construction and never takes a leg. */
export function linearVerticalFt(s, cond) {
  if (s?.origin?.derived) return { rise: 0, drop: 0 };
  const pick = (own, dflt) => {
    const v = own != null && own !== "" ? Number(own) : Number(dflt);
    return Number.isFinite(v) && v > 0 ? v : 0;
  };
  return { rise: pick(s?.rise_ft, cond?.rise_ft), drop: pick(s?.drop_ft, cond?.drop_ft) };
}

/** A run's own legs in words, for its hover card on the canvas (owner decision 2026-11-21, electrical trade check:
 *  a home run's rise / drop was only visible under View › Readout). "" when the run has none. */
export function runLegsText(s, cond, fmt = (ft) => `${Math.round(ft * 100) / 100}′`) {
  if (s?.measure_role !== "linear") return "";
  const { rise, drop } = linearVerticalFt(s, cond);
  return [rise > 0 && `rise ${fmt(rise)}`, drop > 0 && `drop ${fmt(drop)}`].filter(Boolean).join(" · ");
}

const M_PER_FT = 0.3048;
const M2_PER_SF = 0.09290304;
const SF_PER_M2 = 1 / M2_PER_SF;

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

function applyFinishMetrics(out, s, cond) {
  if (!out || typeof out !== "object") return out;
  const role = s?.measure_role || "floor_area";
  const isFinish = s?.origin?.source === "detail_finishes" || Boolean(cond?.detail_finish || cond?.finish_category);
  const thicknessMm = firstFiniteNum(
    s?.thickness_mm,
    s?.computed?.thickness_mm,
    s?.origin?.thickness_mm,
    cond?.thickness_mm,
    cond?.params?.thickness_mm
  );
  const riserM =
    role === "floor_area"
      ? firstPositiveNum(
          s?.drop_ceiling_riser_m,
          s?.computed?.drop_ceiling_riser_m,
          s?.origin?.drop_ceiling_riser_m,
          s?.origin?.derived?.drop_ceiling_riser_m,
          cond?.drop_ceiling_riser_m,
          cond?.params?.drop_ceiling_riser_m
        )
      : null;
  const upturnM =
    role === "floor_area"
      ? firstPositiveNum(
          s?.upturn_m,
          s?.waterproofing_upturn_m,
          s?.computed?.upturn_m,
          s?.origin?.upturn_m,
          s?.origin?.derived?.upturn_m,
          cond?.waterproofing_upturn_m,
          cond?.upturn_m,
          cond?.params?.waterproofing_upturn_m
        )
      : null;
  const hasAreaM2 =
    isFinish ||
    s?.area_m2 != null ||
    s?.computed?.area_m2 != null ||
    thicknessMm != null ||
    riserM != null ||
    upturnM != null;
  const hasLengthM =
    isFinish ||
    s?.length_m != null ||
    s?.computed?.length_m != null ||
    thicknessMm != null ||
    riserM != null ||
    upturnM != null;
  const hasOpeningsM2 =
    s?.openings_m2 != null ||
    s?.computed?.openings_m2 != null ||
    s?.origin?.derived?.openings_m2 != null ||
    (isFinish && role === "surface_area");
  const hasWallSfNet =
    s?.wall_sf_net != null ||
    s?.computed?.wall_sf_net != null ||
    (isFinish && role === "surface_area");
  const hasVolumeM3 =
    s?.volume_m3 != null ||
    s?.computed?.volume_m3 != null ||
    (thicknessMm != null && thicknessMm > 0);

  if (hasLengthM && out.perimeter_lf != null) {
    out.length_m = +(out.perimeter_lf * M_PER_FT).toFixed(6);
  }

  if (role === "floor_area" && out.area_sf != null) {
    if (riserM != null) {
      const riserPerimM =
        firstPositiveNum(s?.riser_perimeter_m, s?.computed?.riser_perimeter_m) ??
        (out.perimeter_lf || 0) * M_PER_FT;
      out.area_sf = +(out.area_sf + riserPerimM * riserM * SF_PER_M2).toFixed(6);
      out.drop_ceiling_riser_m = +riserM.toFixed(4);
    }
    if (upturnM != null) {
      const explicitNetPerimM = firstFiniteNum(
        s?.net_perimeter_m,
        s?.computed?.net_perimeter_m,
        s?.origin?.net_perimeter_m,
        s?.origin?.derived?.net_perimeter_m
      );
      const derivedOpenM =
        firstPositiveNum(s?.origin?.derived?.openings_m) ??
        (firstPositiveNum(s?.origin?.derived?.openings_lf) != null
          ? firstPositiveNum(s?.origin?.derived?.openings_lf) * M_PER_FT
          : null);
      const basePerimM = (out.perimeter_lf || 0) * M_PER_FT;
      const netPerimM =
        explicitNetPerimM != null && explicitNetPerimM >= 0
          ? explicitNetPerimM
          : derivedOpenM != null
            ? Math.max(0, basePerimM - derivedOpenM)
            : basePerimM;
      out.area_sf = +(out.area_sf + netPerimM * upturnM * SF_PER_M2).toFixed(6);
      out.upturn_m = +upturnM.toFixed(4);
      if (explicitNetPerimM != null || derivedOpenM != null) {
        out.net_perimeter_m = +netPerimM.toFixed(4);
      }
    }
  }

  if (hasAreaM2) {
    if (role === "linear") {
      const skirtH = firstPositiveNum(
        s?.skirting_height_m,
        s?.origin?.skirting_height_m,
        cond?.skirting_height_m,
        cond?.params?.skirting_height_m
      );
      const lenM = out.length_m ?? (out.perimeter_lf != null ? out.perimeter_lf * M_PER_FT : 0);
      if (skirtH != null) {
        out.area_m2 = +(lenM * skirtH).toFixed(6);
      } else if (out.area_sf > 0) {
        out.area_m2 = +(out.area_sf * M2_PER_SF).toFixed(6);
      } else {
        const prevAreaM2 = firstFiniteNum(s?.area_m2, s?.computed?.area_m2);
        const prevLenM = firstPositiveNum(s?.length_m, s?.computed?.length_m);
        if (prevAreaM2 != null && prevLenM != null) {
          out.area_m2 = +(prevAreaM2 * (lenM / prevLenM)).toFixed(6);
        } else if (prevAreaM2 != null) {
          out.area_m2 = +prevAreaM2.toFixed(6);
        }
      }
    } else if (out.area_sf != null) {
      out.area_m2 = +(out.area_sf * M2_PER_SF).toFixed(6);
    }
  }

  if (hasWallSfNet && role === "surface_area" && out.wall_sf_net == null && out.area_sf != null) {
    out.wall_sf_net = out.area_sf;
  }

  if (hasOpeningsM2 && role === "surface_area") {
    if (out.openings_sf != null) {
      out.openings_m2 = +(out.openings_sf * M2_PER_SF).toFixed(6);
    } else {
      const prevOpenM2 = firstFiniteNum(s?.origin?.derived?.openings_m2, s?.openings_m2, s?.computed?.openings_m2);
      out.openings_m2 = +(prevOpenM2 ?? 0).toFixed(6);
    }
  }

  if (thicknessMm != null && thicknessMm >= 0) {
    out.thickness_mm = +thicknessMm.toFixed(4);
  }

  if (hasVolumeM3) {
    if (thicknessMm != null && thicknessMm > 0) {
      const areaForVolM2 =
        out.area_m2 ??
        (out.area_sf != null
          ? out.area_sf * M2_PER_SF
          : firstFiniteNum(s?.area_m2, s?.computed?.area_m2) ?? 0);
      out.volume_m3 = +(areaForVolM2 * (thicknessMm / 1000)).toFixed(6);
    } else {
      const prevVol = firstFiniteNum(s?.volume_m3, s?.computed?.volume_m3);
      out.volume_m3 = +(prevVol ?? 0).toFixed(6);
    }
  }

  return out;
}

export function computeShapeMetrics(s, dims, upp, cond, calibration = null) {
  if (s?.cad_world) return computeCadWorldShapeMetrics(s, cond);
  if (calibration) {
    const resolved = requireCalibration({ ...calibration, upp }, s.measure_role || "floor_area", s);
    if (resolved.status === "resolved") {
      upp = resolved.upp;
      if (resolved.axis_upp) {
        if (!dims || ![dims.w, dims.h].every(v => Number.isFinite(v) && v > 0)) throw Error("Axis measurement requires the exact source dimensions.");
        if (cond?.drywall) throw Error("Assisted Drywall needs separate acceptance for axis-calibrated walls.");
        // Transform the measurement frame, never the source geometry. Existing
        // formulas then measure lengths/areas with both physical axis scales.
        dims = { w: dims.w, h: dims.h * (resolved.axis_upp.y / resolved.axis_upp.x) };
        if (!Number.isFinite(dims.h) || dims.h <= 0) throw Error("Axis references cannot produce a finite physical frame.");
      }
    }
  }
  if (s.measure_role === "count") return applyFinishMetrics({ count: 1 }, s, cond);
  const pts = (s.verts_norm || []).map(([nx, ny]) => [nx * dims.w, ny * dims.h]);
  const u = upp || 0;
  if (s.measure_role === "surface_area") {
    // the wall keeps the height it was DRAWN at; the condition H is only the
    // default for new traces (and the fallback for legacy shapes without one).
    // An explicit override wins outright — even 0 — so a zeroed wall can't
    // silently recompute at the condition height.
    const fallback = conditionSurfaceHeight(cond);
    if (s.height_override !== true && !Number(s.height_ft) && fallback === null && cond?.parameter_metadata?.height_ft) {
      throw new Error("Wall height needs a resolved parameter in feet.");
    }
    const h = s.height_override === true ? Number(s.height_ft) || 0 : Number(s.height_ft) || fallback || 0;
    if (cond?.drywall) {
      if (cond.trade !== "drywall") throw new Error("Assisted wall inputs belong to a Drywall condition.");
      return applyFinishMetrics(drywallMetrics(s, dims, u, h, cond.drywall), s, cond);
    }
    const LF = openLen(pts) * u;
    if (hasFlooringSurface(s, cond)) return applyFinishMetrics({ ...flooringSurfaceMetrics({ ...s, height_ft: h }, dims, u, cond), perimeter_lf: +LF.toFixed(6) }, s, cond);
    // wall_finish_takeoff's door/window openings ride on origin.derived like derive_base's openings_lf — re-subtracted
    // on every recompute so a dragged or rescaled run never reverts to gross
    const openSf = Number(s.origin?.derived?.openings_sf)
      || (Number(s.origin?.derived?.openings_m2) > 0 ? Number(s.origin.derived.openings_m2) * SF_PER_M2 : 0);
    if (openSf > 0) {
      const gross = LF * h;
      return applyFinishMetrics({ area_sf: +Math.max(0, gross - openSf).toFixed(6), perimeter_lf: +LF.toFixed(6), wall_sf: +gross.toFixed(6),
               openings_sf: +Math.min(openSf, gross).toFixed(6), wall_sf_net: +Math.max(0, gross - openSf).toFixed(6),
               ...(Array.isArray(s.computed?.openings) ? { openings: s.computed.openings } : {}) }, s, cond);
    }
    return applyFinishMetrics({ area_sf: +(LF * h).toFixed(6), perimeter_lf: +LF.toFixed(6) }, s, cond);
  }
  if (s.measure_role === "linear") {
    // derive_base (#184): a run derived from a room's perimeter carries the
    // stated door openings on origin.derived — a durable claim, re-subtracted
    // on EVERY recompute (load heal, drag, rescale), so the net can never
    // silently revert to the gross boundary the ring itself measures.
    const open = Number(s.origin?.derived?.openings_lf)
      || (Number(s.origin?.derived?.openings_m) > 0 ? Number(s.origin.derived.openings_m) / M_PER_FT : 0);
    const LF = Math.max(0, openLen(s.curved ? flattenCurve(pts) : pts) * u - open);
    const tIn = Number(cond?.thickness_in) || 0;
    const pf = conditionPitch(cond);
    // a run's length is what the material travels: the plan trace (sloped on a pitched condition) PLUS its vertical
    // legs (a home run drops 8 ft to the panel). perimeter_lf stays the TOTAL every summer reads; plan_lf and
    // vertical_lf ride beside it only when a leg exists, so a flat run's record is byte-for-byte what it was.
    const { rise, drop } = linearVerticalFt(s, cond);
    const vert = rise + drop;
    const legs = vert > 0 ? { vertical_lf: +vert.toFixed(6) } : {};
    if (pf !== 1) {
      const total = LF * pf + vert;
      return applyFinishMetrics({ perimeter_lf: +total.toFixed(6), area_sf: tIn > 0 ? +((total * tIn) / 12).toFixed(6) : 0, plan_lf: +LF.toFixed(6), pitch_factor: +pf.toFixed(4), ...legs }, s, cond);
    }
    const total = LF + vert;
    return applyFinishMetrics({ perimeter_lf: +total.toFixed(6), area_sf: tIn > 0 ? +((total * tIn) / 12).toFixed(6) : 0, ...(vert > 0 ? { plan_lf: +LF.toFixed(6) } : {}), ...legs }, s, cond);
  }
  // #140 — a shape carrying verts_norm_holes (a reconciled cutout) nets its
  // hole(s) out of area and adds their boundary into perimeter, so a later
  // rescale/flip/drag still prices the ACTUAL clipped geometry rather than
  // silently reverting to the un-holed outer ring. No-op for every shape
  // that has never had a cutout reconciled into it.
  const holesPx = (s.verts_norm_holes || []).map((ring) => ring.map(([nx, ny]) => [nx * dims.w, ny * dims.h]));
  const met = holesPx.length ? polyWithHolesMetrics(pts, holesPx) : closedMetrics(pts);
  const out = { area_sf: +(met.area * u * u).toFixed(6), perimeter_lf: +(met.perim * u).toFixed(6) };
  const pf = s.stair ? 1 : conditionPitch(cond);
  if (pf !== 1) { out.plan_sf = out.area_sf; out.area_sf = +(met.area * u * u * pf).toFixed(6); out.pitch_factor = +pf.toFixed(4); }
  // a STAIR flight / landing drawn as a region (lib/stairs.js): its treads, risers, nosing LF,
  // runner SF… ride on computed.stair, re-figured on every drag / rescale like the area
  if (s.stair && typeof s.stair === "object" && s.measure_role !== "deduct" && u > 0) {
    const { warnings, ...m } = stairMetrics(s.stair, flightRect(pts.map(([x, y]) => ({ x: x * u, y: y * u }))));
    out.stair = { ...m, ...(warnings.length ? { warnings: warnings.map((w) => w.code) } : {}) };
  }
  return applyFinishMetrics(out, s, cond);
}

// True when the shape is missing the number its role feeds the summers —
// null/absent ONLY, never 0 (an explicit 0 is a value someone computed, not
// a gap), and only when it carries enough vertices to price honestly (a
// malformed ring stays unpriced rather than guessed).
export function needsMetrics(s) {
  const c = s.computed || {};
  const n = s.verts_norm?.length || 0;
  const hasCad = Boolean(s?.cad_world);
  switch (s.measure_role) {
    case "count": return c.count == null;
    case "floor_area":
    case "deduct": return c.area_sf == null && (hasCad || n >= 3);
    case "surface_area": return c.area_sf == null && (hasCad || n >= 2);
    case "linear": return c.perimeter_lf == null && (hasCad || n >= 2);
    default: return false;
  }
}

/** L × W of a footprint (open-source shapeMetrics/readout, ported 2026-11-20): the smallest rectangle around the ring in
 *  feet, long side first. Exact for a rectangular room; the enclosing box for an L-shape. null without a scale. */
export function shapeLxW(s, dims, upp) {
  if (!upp || !s || !["floor_area", "deduct", "surface_area"].includes(s.measure_role || "floor_area")) return null;
  const pts = (s.verts_norm || []).map(([nx, ny]) => [nx * dims.w * upp, ny * dims.h * upp]);
  return minAreaRect(pts);
}

/** Openings typed on a wall run, in the words an estimator uses: "3x7" (one 3'×7' door), "2@3x7" or "3x7x2" (two of
 *  them), "4x5 + 2@3x7", or a plain square-foot number ("42"). Feet; "×" and "*" read as "x". Returns
 *  { sf, parts: [{ w, h, n, sf }] }, or null when the text is not one of those (the field then keeps what was there). */
export function parseOpenings(text, { linear = false } = {}) {
  // One model for walls and runs (coordination 2026-11-21: "base minus doors" reuses it). On a wall each term is SF:
  // W×H, N@W×H, W×H×N, or plain SF. On a linear run each term is a WIDTH in LF: W, N@W, or W×H / N@W×H (the width
  // counts, the height is ignored), so "2@3" or "2@3x7" takes 6 LF off a base run. lf is always the widths' total.
  const raw = String(text ?? "").trim().toLowerCase().replace(/[×*]/g, "x").replace(/\s+/g, "");
  if (!raw) return { sf: 0, lf: 0, parts: [] };
  const parts = [];
  for (const term of raw.split("+")) {
    let m;
    if ((m = term.match(/^(\d+(?:\.\d+)?)@(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)$/))) parts.push({ w: +m[2], h: +m[3], n: +m[1] });
    else if ((m = term.match(/^(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)(?:x(\d+(?:\.\d+)?))?$/))) parts.push({ w: +m[1], h: +m[2], n: m[3] ? +m[3] : 1 });
    else if (linear && (m = term.match(/^(\d+(?:\.\d+)?)@(\d+(?:\.\d+)?)(?:lf)?$/))) parts.push({ w: +m[2], h: null, n: +m[1] });
    else if (linear && (m = term.match(/^(\d+(?:\.\d+)?)(?:lf)?$/))) parts.push({ w: +m[1], h: null, n: 1 });
    else if (!linear && (m = term.match(/^(\d+(?:\.\d+)?)(?:sf)?$/))) parts.push({ w: null, h: null, n: 1, sf: +m[1] });
    else return null;
  }
  for (const p of parts) if (p.sf == null) p.sf = p.h == null ? 0 : Math.round(p.w * p.h * p.n * 100) / 100;
  const r2 = (v) => Math.round(v * 100) / 100;
  return { sf: r2(parts.reduce((t, p) => t + p.sf, 0)), lf: r2(parts.reduce((t, p) => t + (p.w == null ? 0 : p.w * p.n), 0)), parts };
}
