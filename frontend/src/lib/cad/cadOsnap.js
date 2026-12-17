// Pure CAD Object Snap (OSNAP), Ortho/Polar tracking, Grid Snap, and AutoCAD coordinate parser.

import { buildLayerMap, convertUnits, isEntityVisible, UNIT_METERS } from "./coords.js";
import {
  angleInArcSweep,
  arcSweep,
  bulgeToArc,
  closestPointOnArc,
  closestPointOnSegment,
  ellipseParamSpan,
  ellipsePointAt,
  entityIntersections,
  expandInsert,
  intersectLineCircleParam,
  sampleEllipse,
  sampleSpline,
  wallToPolygons,
} from "./cadMath.js";

export const OSNAP_MODES = Object.freeze([
  "endpoint",
  "midpoint",
  "center",
  "quadrant",
  "intersection",
  "perpendicular",
  "extension",
  "nearest",
]);

export const DEFAULT_OSNAP_MODES = Object.freeze([
  "endpoint",
  "midpoint",
  "center",
  "intersection",
  "perpendicular",
]);

const MODE_LABELS = Object.freeze({
  endpoint: "Endpoint",
  intersection: "Intersection",
  midpoint: "Midpoint",
  center: "Center",
  quadrant: "Quadrant",
  perpendicular: "Perpendicular",
  extension: "Extension",
  nearest: "Nearest",
});

const PRIORITY = [
  "endpoint",
  "intersection",
  "midpoint",
  "center",
  "quadrant",
  "perpendicular",
  "extension",
  "nearest",
];

const CARDINALS = [0, Math.PI * 0.5, Math.PI, Math.PI * 1.5];

function normalizeModes(modes) {
  if (!modes) return new Set(DEFAULT_OSNAP_MODES);
  if (modes instanceof Set) return modes;
  if (Array.isArray(modes)) return new Set(modes);
  if (typeof modes === "object") {
    return new Set(Object.entries(modes).filter(([, v]) => Boolean(v)).map(([k]) => k));
  }
  return new Set(DEFAULT_OSNAP_MODES);
}

function collectEntityParts(entity, blocks) {
  if (!entity) return [];
  if (entity.type === "INSERT" && blocks) {
    return expandInsert(entity, blocks).map((ch) => ({ ent: ch, ownerId: entity.id }));
  }
  return [{ ent: entity, ownerId: entity.id }];
}

function polylineSegments(pts, closed) {
  const segs = [];
  if (!Array.isArray(pts) || pts.length < 2) return segs;
  const count = closed ? pts.length : pts.length - 1;
  for (let i = 0; i < count; i++) {
    const p1 = pts[i], p2 = pts[(i + 1) % pts.length];
    segs.push([p1, p2, p1[2]]);
  }
  return segs;
}

/**
 * Find the highest-priority OSNAP candidate within `tolWorld` of `worldPt`.
 * Returns `{ pt: [wx, wy], mode, label, entityId }` or `null`.
 */
export function findOsnap(
  spatialIndex,
  entities,
  blocks,
  layerMap,
  worldPt,
  tolWorld,
  modes = DEFAULT_OSNAP_MODES,
  prevPt = null,
  opts = {}
) {
  if (!worldPt || !(tolWorld > 0)) return null;
  const active = normalizeModes(modes);
  if (!active.size) return null;

  const lm = layerMap ? buildLayerMap(layerMap) : null;
  const wx = worldPt[0], wy = worldPt[1];
  const extRange = active.has("extension") ? tolWorld * (opts.extensionSearchMult ?? 8) : tolWorld;

  let rawCands;
  if (spatialIndex && typeof spatialIndex.queryBBox === "function") {
    rawCands = spatialIndex.queryBBox(wx - extRange, wy - extRange, wx + extRange, wy + extRange);
  } else {
    rawCands = Array.isArray(entities) ? entities : [];
  }

  const visibleCands = rawCands.filter((e) => e && (!lm || isEntityVisible(e, lm)));
  if (!visibleCands.length) return null;

  const parts = [];
  for (const e of visibleCands) {
    for (const p of collectEntityParts(e, blocks)) parts.push(p);
  }

  const byMode = Object.fromEntries(PRIORITY.map((m) => [m, []]));
  const push = (mode, pt, ownerId) => {
    const d = Math.hypot(pt[0] - wx, pt[1] - wy);
    if (d <= tolWorld) byMode[mode].push({ pt: [pt[0], pt[1]], dist: d, entityId: ownerId });
  };

  for (const { ent, ownerId } of parts) {
    switch (ent.type) {
      case "LINE": {
        const a = [ent.x1, ent.y1], b = [ent.x2, ent.y2];
        if (active.has("endpoint")) {
          push("endpoint", a, ownerId);
          push("endpoint", b, ownerId);
        }
        if (active.has("midpoint")) {
          push("midpoint", [(a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5], ownerId);
        }
        if (active.has("perpendicular") && prevPt) {
          const dx = b[0] - a[0], dy = b[1] - a[1], l2 = dx * dx + dy * dy;
          if (l2 > 1e-18) {
            const t = ((prevPt[0] - a[0]) * dx + (prevPt[1] - a[1]) * dy) / l2;
            if (t >= -1e-6 && t <= 1 + 1e-6) {
              push("perpendicular", [a[0] + t * dx, a[1] + t * dy], ownerId);
            }
          }
        }
        if (active.has("extension")) {
          const dx = b[0] - a[0], dy = b[1] - a[1], l2 = dx * dx + dy * dy;
          if (l2 > 1e-18) {
            const t = ((wx - a[0]) * dx + (wy - a[1]) * dy) / l2;
            if (t < -1e-6 || t > 1 + 1e-6) {
              const proj = [a[0] + t * dx, a[1] + t * dy];
              const maxExt = opts.extensionMaxDist ?? tolWorld * 12;
              const endDist = t < 0 ? Math.hypot(proj[0] - a[0], proj[1] - a[1]) : Math.hypot(proj[0] - b[0], proj[1] - b[1]);
              if (endDist <= maxExt) push("extension", proj, ownerId);
            }
          }
        }
        if (active.has("nearest")) {
          push("nearest", closestPointOnSegment(worldPt, a, b).pt, ownerId);
        }
        break;
      }

      case "LWPOLYLINE": {
        const pts = ent.pts || [];
        if (active.has("endpoint")) {
          for (const p of pts) push("endpoint", p, ownerId);
        }
        const segs = polylineSegments(pts, Boolean(ent.closed));
        for (let si = 0; si < segs.length; si++) {
          const [p1, p2, bulge] = segs[si];
          const arc = bulgeToArc(p1, p2, bulge);
          if (arc) {
            if (active.has("midpoint")) {
              const midA = arc.startAngle + arc.theta * 0.5;
              push("midpoint", [arc.cx + arc.r * Math.cos(midA), arc.cy + arc.r * Math.sin(midA)], ownerId);
            }
            if (active.has("center")) {
              push("center", [arc.cx, arc.cy], ownerId);
            }
            const s = arc.ccw ? arc.startAngle : arc.endAngle;
            const e = arc.ccw ? arc.endAngle : arc.startAngle;
            if (active.has("perpendicular") && prevPt) {
              for (const h of intersectLineCircleParam(prevPt, [arc.cx, arc.cy], arc, arc.r, { infinite: true })) {
                if (angleInArcSweep(h.angle, s, e, 1e-8)) push("perpendicular", h.pt, ownerId);
              }
            }
            if (active.has("nearest")) {
              push("nearest", closestPointOnArc(worldPt, { cx: arc.cx, cy: arc.cy, r: arc.r, startAngle: s, endAngle: e, full: false }).pt, ownerId);
            }
          } else {
            if (active.has("midpoint")) {
              push("midpoint", [(p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5], ownerId);
            }
            if (active.has("perpendicular") && prevPt) {
              const dx = p2[0] - p1[0], dy = p2[1] - p1[1], l2 = dx * dx + dy * dy;
              if (l2 > 1e-18) {
                const t = ((prevPt[0] - p1[0]) * dx + (prevPt[1] - p1[1]) * dy) / l2;
                if (t >= -1e-6 && t <= 1 + 1e-6) {
                  push("perpendicular", [p1[0] + t * dx, p1[1] + t * dy], ownerId);
                }
              }
            }
            if (active.has("extension") && !ent.closed && (si === 0 || si === segs.length - 1)) {
              const dx = p2[0] - p1[0], dy = p2[1] - p1[1], l2 = dx * dx + dy * dy;
              if (l2 > 1e-18) {
                const t = ((wx - p1[0]) * dx + (wy - p1[1]) * dy) / l2;
                if ((si === 0 && t < -1e-6) || (si === segs.length - 1 && t > 1 + 1e-6)) {
                  const proj = [p1[0] + t * dx, p1[1] + t * dy];
                  push("extension", proj, ownerId);
                }
              }
            }
            if (active.has("nearest")) {
              push("nearest", closestPointOnSegment(worldPt, p1, p2).pt, ownerId);
            }
          }
        }
        break;
      }

      case "CIRCLE": {
        if (active.has("center")) push("center", [ent.cx, ent.cy], ownerId);
        if (active.has("quadrant")) {
          for (const a of CARDINALS) {
            push("quadrant", [ent.cx + ent.r * Math.cos(a), ent.cy + ent.r * Math.sin(a)], ownerId);
          }
        }
        if (active.has("perpendicular") && prevPt) {
          for (const h of intersectLineCircleParam(prevPt, [ent.cx, ent.cy], ent, ent.r, { infinite: true })) {
            push("perpendicular", h.pt, ownerId);
          }
        }
        if (active.has("nearest")) {
          push("nearest", closestPointOnArc(worldPt, { cx: ent.cx, cy: ent.cy, r: ent.r, startAngle: 0, endAngle: Math.PI * 2, full: true }).pt, ownerId);
        }
        break;
      }

      case "ARC": {
        const s = ent.startAngle ?? 0, e = ent.endAngle ?? 0;
        const sweep = arcSweep(s, e);
        if (active.has("endpoint")) {
          push("endpoint", [ent.cx + ent.r * Math.cos(s), ent.cy + ent.r * Math.sin(s)], ownerId);
          push("endpoint", [ent.cx + ent.r * Math.cos(e), ent.cy + ent.r * Math.sin(e)], ownerId);
        }
        if (active.has("midpoint")) {
          const m = s + sweep * 0.5;
          push("midpoint", [ent.cx + ent.r * Math.cos(m), ent.cy + ent.r * Math.sin(m)], ownerId);
        }
        if (active.has("center")) push("center", [ent.cx, ent.cy], ownerId);
        if (active.has("quadrant")) {
          for (const a of CARDINALS) {
            if (angleInArcSweep(a, s, e, 1e-8)) {
              push("quadrant", [ent.cx + ent.r * Math.cos(a), ent.cy + ent.r * Math.sin(a)], ownerId);
            }
          }
        }
        if (active.has("perpendicular") && prevPt) {
          for (const h of intersectLineCircleParam(prevPt, [ent.cx, ent.cy], ent, ent.r, { infinite: true })) {
            if (angleInArcSweep(h.angle, s, e, 1e-8)) push("perpendicular", h.pt, ownerId);
          }
        }
        if (active.has("nearest")) {
          push("nearest", closestPointOnArc(worldPt, { cx: ent.cx, cy: ent.cy, r: ent.r, startAngle: s, endAngle: e, full: false }).pt, ownerId);
        }
        break;
      }

      case "ELLIPSE": {
        const { start, span, full } = ellipseParamSpan(ent);
        if (active.has("center")) push("center", [ent.cx, ent.cy], ownerId);
        if (active.has("endpoint") && !full) {
          push("endpoint", ellipsePointAt(ent, start), ownerId);
          push("endpoint", ellipsePointAt(ent, start + span), ownerId);
        }
        if (active.has("quadrant")) {
          for (const t of CARDINALS) {
            if (full) push("quadrant", ellipsePointAt(ent, t), ownerId);
          }
        }
        if (active.has("nearest")) {
          const pts = sampleEllipse(ent);
          for (let i = 0; i < pts.length - 1; i++) {
            push("nearest", closestPointOnSegment(worldPt, pts[i], pts[i + 1]).pt, ownerId);
          }
        }
        break;
      }

      case "SPLINE": {
        const pts = sampleSpline(ent);
        if (active.has("endpoint") && pts.length >= 2 && !ent.closed) {
          push("endpoint", pts[0], ownerId);
          push("endpoint", pts[pts.length - 1], ownerId);
        }
        if (active.has("nearest")) {
          for (let i = 0; i < pts.length - 1; i++) {
            push("nearest", closestPointOnSegment(worldPt, pts[i], pts[i + 1]).pt, ownerId);
          }
        }
        break;
      }

      case "WALL": {
        const cPts = ent.pts || [];
        if (active.has("endpoint")) {
          for (const p of cPts) push("endpoint", p, ownerId);
          for (const poly of wallToPolygons(ent)) {
            for (const p of poly) push("endpoint", p, ownerId);
          }
        }
        if (active.has("midpoint")) {
          for (let i = 0; i < cPts.length - 1; i++) {
            push("midpoint", [(cPts[i][0] + cPts[i + 1][0]) * 0.5, (cPts[i][1] + cPts[i + 1][1]) * 0.5], ownerId);
          }
        }
        if (active.has("perpendicular") && prevPt) {
          for (let i = 0; i < cPts.length - 1; i++) {
            const a = cPts[i], b = cPts[i + 1];
            const dx = b[0] - a[0], dy = b[1] - a[1], l2 = dx * dx + dy * dy;
            if (l2 > 1e-18) {
              const t = ((prevPt[0] - a[0]) * dx + (prevPt[1] - a[1]) * dy) / l2;
              if (t >= -1e-6 && t <= 1 + 1e-6) push("perpendicular", [a[0] + t * dx, a[1] + t * dy], ownerId);
            }
          }
        }
        if (active.has("nearest")) {
          for (const poly of wallToPolygons(ent)) {
            for (let i = 0; i < poly.length; i++) {
              push("nearest", closestPointOnSegment(worldPt, poly[i], poly[(i + 1) % poly.length]).pt, ownerId);
            }
          }
        }
        break;
      }

      case "DIMENSION": {
        if (active.has("endpoint")) {
          if (ent.p1) push("endpoint", ent.p1, ownerId);
          if (ent.p2) push("endpoint", ent.p2, ownerId);
        }
        break;
      }

      case "TEXT":
      case "MTEXT": {
        if (active.has("endpoint") || active.has("center")) {
          push(active.has("center") ? "center" : "endpoint", [ent.x, ent.y], ownerId);
        }
        break;
      }

      case "INSERT": {
        if (active.has("center")) push("center", [ent.x, ent.y], ownerId);
        break;
      }

      default:
        break;
    }
  }

  // Pairwise intersections within tolWorld
  if (active.has("intersection") && visibleCands.length >= 2) {
    const cap = Math.min(visibleCands.length, 48);
    for (let i = 0; i < cap; i++) {
      for (let j = i + 1; j < cap; j++) {
        for (const pt of entityIntersections(visibleCands[i], visibleCands[j], { blocks })) {
          push("intersection", pt, visibleCands[i].id);
        }
      }
    }
  }

  for (const mode of PRIORITY) {
    if (!active.has(mode)) continue;
    const list = byMode[mode];
    if (!list.length) continue;
    list.sort((a, b) => a.dist - b.dist);
    const best = list[0];
    return {
      pt: best.pt,
      mode,
      label: MODE_LABELS[mode] || mode,
      entityId: best.entityId,
    };
  }
  return null;
}

/**
 * Constrain `curPt` from `prevPt` using Ortho (90° axes) or Polar tracking (multiples of `polarStepDeg`).
 */
export function applyOrthoPolar(
  prevPt,
  curPt,
  { ortho = false, polar = false, polarStepDeg = 45, angleTolDeg = 6 } = {}
) {
  if (!prevPt || !curPt) {
    return { pt: curPt ? [curPt[0], curPt[1]] : [0, 0], locked: false, mode: null, angleDeg: null, guideRay: null };
  }
  const dx = curPt[0] - prevPt[0], dy = curPt[1] - prevPt[1];
  const len = Math.hypot(dx, dy);
  if (len < 1e-12) {
    return { pt: [curPt[0], curPt[1]], locked: false, mode: null, angleDeg: 0, guideRay: null };
  }
  const rawDeg = ((Math.atan2(dy, dx) * 180) / Math.PI + 360) % 360;

  if (ortho) {
    if (Math.abs(dx) >= Math.abs(dy)) {
      const ang = dx >= 0 ? 0 : 180;
      const ux = dx >= 0 ? 1 : -1;
      return {
        pt: [curPt[0], prevPt[1]],
        locked: true,
        mode: "ortho",
        angleDeg: ang,
        guideRay: { origin: [prevPt[0], prevPt[1]], dir: [ux, 0] },
      };
    }
    const ang = dy >= 0 ? 90 : 270;
    const uy = dy >= 0 ? 1 : -1;
    return {
      pt: [prevPt[0], curPt[1]],
      locked: true,
      mode: "ortho",
      angleDeg: ang,
      guideRay: { origin: [prevPt[0], prevPt[1]], dir: [0, uy] },
    };
  }

  if (polar && polarStepDeg > 0) {
    const k = Math.round(rawDeg / polarStepDeg);
    const snappedDeg = ((k * polarStepDeg) % 360 + 360) % 360;
    const diff = Math.abs(rawDeg - k * polarStepDeg);
    if (diff <= angleTolDeg || 360 - diff <= angleTolDeg) {
      const rad = (snappedDeg * Math.PI) / 180;
      const ux = Math.cos(rad), uy = Math.sin(rad);
      const proj = dx * ux + dy * uy;
      return {
        pt: [prevPt[0] + proj * ux, prevPt[1] + proj * uy],
        locked: true,
        mode: "polar",
        angleDeg: snappedDeg,
        guideRay: { origin: [prevPt[0], prevPt[1]], dir: [ux, uy] },
      };
    }
  }

  return {
    pt: [curPt[0], curPt[1]],
    locked: false,
    mode: null,
    angleDeg: rawDeg,
    guideRay: null,
  };
}

export function applyGridSnap(pt, spacing) {
  if (!pt) return [0, 0];
  const sp = Number(spacing);
  if (!Number.isFinite(sp) || sp <= 0) return [pt[0], pt[1]];
  return [Math.round(pt[0] / sp) * sp, Math.round(pt[1] / sp) * sp];
}

function parseLengthToken(token, unitsCode = "mm") {
  const s = String(token ?? "").trim();
  if (!s) return NaN;

  // Feet-and-inches like 12'6", 12'-6", 12'
  const fi = s.match(/^([+-]?\d+(?:\.\d+)?)\s*(?:'|′|ft)\s*-?\s*(\d+(?:\.\d+)?)?\s*(?:"|″|in)?$/i);
  if (fi) {
    const sign = fi[1].startsWith("-") ? -1 : 1;
    const ftAbs = Math.abs(Number(fi[1]));
    const inch = fi[2] != null ? Number(fi[2]) : 0;
    if (!Number.isFinite(ftAbs) || !Number.isFinite(inch)) return NaN;
    const totalFt = sign * (ftAbs + inch / 12);
    return convertUnits(totalFt, "ft", unitsCode);
  }

  // Explicit unit suffix (mm, cm, m, in, ", ft, ')
  const um = s.match(/^([+-]?\d+(?:\.\d+)?)\s*(mm|cm|m|in|ft|"|'|″|′)$/i);
  if (um) {
    const val = Number(um[1]);
    if (!Number.isFinite(val)) return NaN;
    const rawUnit = um[2].toLowerCase();
    const fromCode = rawUnit === '"' || rawUnit === "″" ? "in" : rawUnit === "'" || rawUnit === "′" ? "ft" : rawUnit;
    if (UNIT_METERS[fromCode]) return convertUnits(val, fromCode, unitsCode);
  }

  const num = Number(s);
  return Number.isFinite(num) ? num : NaN;
}

/**
 * Parse AutoCAD coordinate/distance text input:
 *   - "x,y" (absolute cartesian)
 *   - "@dx,dy" (relative cartesian)
 *   - "@dist<angleDeg" (relative polar)
 *   - "dist<angleDeg" (absolute polar)
 *   - "dist" (direct scalar distance along `activeRay` from `prevPt`)
 */
export function parseCoordinateInput(raw, prevPt = null, unitsCode = "mm", activeRay = null) {
  const s = String(raw ?? "").trim();
  if (!s) return null;
  const code = UNIT_METERS[unitsCode] ? unitsCode : "mm";

  // Polar: [@]dist<angle
  const polarMatch = s.match(/^(@?)\s*([^<]+)<\s*([+-]?\d+(?:\.\d+)?)\s*$/);
  if (polarMatch) {
    const relative = polarMatch[1] === "@";
    const dist = parseLengthToken(polarMatch[2], code);
    const angleDeg = Number(polarMatch[3]);
    if (!Number.isFinite(dist) || !Number.isFinite(angleDeg)) return null;
    const origin = relative ? (prevPt || [0, 0]) : [0, 0];
    const rad = (angleDeg * Math.PI) / 180;
    return {
      pt: [origin[0] + dist * Math.cos(rad), origin[1] + dist * Math.sin(rad)],
      relative,
      polar: true,
      dist,
      angleDeg,
    };
  }

  // Cartesian: [@]x,y
  if (s.includes(",")) {
    const relative = s.startsWith("@");
    const body = relative ? s.slice(1) : s;
    const parts = body.split(",");
    if (parts.length !== 2) return null;
    const x = parseLengthToken(parts[0], code);
    const y = parseLengthToken(parts[1], code);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    const origin = relative ? (prevPt || [0, 0]) : [0, 0];
    return {
      pt: [origin[0] + x, origin[1] + y],
      relative,
      cartesian: true,
    };
  }

  // Direct scalar distance along active ray
  const scalar = parseLengthToken(s, code);
  if (Number.isFinite(scalar)) {
    let pt = null;
    if (prevPt && Array.isArray(activeRay) && activeRay.length === 2) {
      const L = Math.hypot(activeRay[0], activeRay[1]);
      if (L > 1e-12) {
        pt = [prevPt[0] + (scalar * activeRay[0]) / L, prevPt[1] + (scalar * activeRay[1]) / L];
      }
    }
    return {
      scalar,
      pt,
      isScalar: true,
    };
  }

  return null;
}
