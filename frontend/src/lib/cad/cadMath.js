// Pure CAD analytical math, curve sampling, exact intersections, CAD modify operations,
// grip editing, and topological enclosed-room finder. Zero DOM/React dependencies.

import { buildLayerMap, isEntityVisible } from "./coords.js";

const TAU = Math.PI * 2;
const EPS = 1e-9;

let _idSeq = 0;
export function makeCadId(prefix = "cad") {
  _idSeq += 1;
  return `${prefix}_${Date.now().toString(36)}_${_idSeq.toString(36)}`;
}

export function cloneEntity(entity) {
  if (!entity || typeof entity !== "object") return entity;
  return structuredClone(entity);
}

export function normAngle(a) {
  const r = a % TAU;
  return r < 0 ? r + TAU : r;
}

/**
 * Signed CCW sweep in (0, 2*PI] for an ARC from startAngle to endAngle.
 */
export function arcSweep(startAngle, endAngle) {
  let d = normAngle(endAngle - startAngle);
  if (d < 1e-12 && Math.abs(endAngle - startAngle) > 1e-9) d = TAU;
  return d;
}

export function angleInArcSweep(angle, startAngle, endAngle, tol = 1e-9) {
  const sweep = arcSweep(startAngle, endAngle);
  if (sweep >= TAU - tol) return true;
  const rel = normAngle(angle - startAngle);
  return rel <= sweep + tol || rel >= TAU - tol;
}

/**
 * Exact bulge -> circular arc conversion in Y-up coordinates.
 * bulge = tan(theta / 4), theta > 0 => CCW, theta < 0 => CW.
 */
export function bulgeToArc(p1, p2, bulge) {
  const b = Number(bulge);
  if (!Number.isFinite(b) || Math.abs(b) < 1e-12) return null;
  const x1 = p1[0], y1 = p1[1], x2 = p2[0], y2 = p2[1];
  const dx = x2 - x1, dy = y2 - y1;
  const chord = Math.hypot(dx, dy);
  if (chord < 1e-12) return null;

  const theta = 4 * Math.atan(b);
  const r = (chord * (1 + b * b)) / (4 * Math.abs(b));
  const cotHalf = (1 - b * b) / (2 * b);
  const mx = (x1 + x2) * 0.5;
  const my = (y1 + y2) * 0.5;
  // Left-hand unit normal of p1 -> p2 is (-dy/chord, dx/chord)
  const offset = (chord * 0.5) * cotHalf;
  const nx = -dy / chord;
  const ny = dx / chord;
  const cx = mx + offset * nx;
  const cy = my + offset * ny;

  const startAngle = Math.atan2(y1 - cy, x1 - cx);
  const endAngle = Math.atan2(y2 - cy, x2 - cx);
  return {
    cx,
    cy,
    r,
    startAngle,
    endAngle,
    theta,
    sweep: theta,
    ccw: b > 0,
    chord,
    sagitta: (chord * 0.5) * Math.abs(b),
  };
}

/**
 * Exact center + endpoints -> DXF bulge value.
 */
export function arcToBulge(center, p1, p2, ccw = true) {
  const cx = Array.isArray(center) ? center[0] : center.cx;
  const cy = Array.isArray(center) ? center[1] : center.cy;
  const a1 = Math.atan2(p1[1] - cy, p1[0] - cx);
  const a2 = Math.atan2(p2[1] - cy, p2[0] - cx);
  if (ccw) {
    let d = normAngle(a2 - a1);
    if (d < 1e-12) d = TAU;
    return Math.tan(d * 0.25);
  }
  let d = normAngle(a1 - a2);
  if (d < 1e-12) d = TAU;
  return -Math.tan(d * 0.25);
}

/**
 * Sample one segment (straight or bulged) from p1 to p2. Returns array of [x, y] including p1 and p2.
 */
export function sampleBulgeSegment(p1, p2, bulge, maxSegAngle = Math.PI / 36, minSteps = 4) {
  const arc = bulgeToArc(p1, p2, bulge);
  if (!arc) return [[p1[0], p1[1]], [p2[0], p2[1]]];
  const steps = Math.min(512, Math.max(minSteps, Math.ceil(Math.abs(arc.theta) / (maxSegAngle || Math.PI / 36))));
  const out = [[p1[0], p1[1]]];
  for (let i = 1; i < steps; i++) {
    const a = arc.startAngle + (arc.theta * i) / steps;
    out.push([arc.cx + arc.r * Math.cos(a), arc.cy + arc.r * Math.sin(a)]);
  }
  out.push([p2[0], p2[1]]);
  return out;
}

/**
 * Sample an LWPOLYLINE vertex array (with optional bulges) into a polyline [[x, y], ...].
 */
export function samplePolyline(pts, closed = false, opts = {}) {
  if (!Array.isArray(pts) || pts.length === 0) return [];
  if (pts.length === 1) return [[pts[0][0], pts[0][1]]];
  const maxSegAngle = opts.maxSegAngle ?? Math.PI / 36;
  const minSteps = opts.minSteps ?? 4;
  const repeatStart = opts.repeatStart !== false;
  const out = [];
  const count = closed ? pts.length : pts.length - 1;
  for (let i = 0; i < count; i++) {
    const p1 = pts[i];
    const p2 = pts[(i + 1) % pts.length];
    const seg = sampleBulgeSegment(p1, p2, p1[2], maxSegAngle, minSteps);
    if (i === 0) out.push(seg[0]);
    for (let k = 1; k < seg.length; k++) {
      if (closed && i === count - 1 && k === seg.length - 1 && !repeatStart) continue;
      out.push(seg[k]);
    }
  }
  return out;
}

export function sampleArc(arc, opts = {}) {
  if (!arc || !(arc.r > 0)) return [];
  const sweep = arcSweep(arc.startAngle ?? 0, arc.endAngle ?? 0);
  if (sweep < 1e-12) {
    const a = arc.startAngle ?? 0;
    return [[arc.cx + arc.r * Math.cos(a), arc.cy + arc.r * Math.sin(a)]];
  }
  const maxSegAngle = opts.maxSegAngle ?? Math.PI / 36;
  const steps = Math.min(512, Math.max(opts.minSteps ?? 8, Math.ceil(sweep / maxSegAngle)));
  const out = [];
  for (let i = 0; i <= steps; i++) {
    const a = (arc.startAngle ?? 0) + (sweep * i) / steps;
    out.push([arc.cx + arc.r * Math.cos(a), arc.cy + arc.r * Math.sin(a)]);
  }
  return out;
}

export function sampleCircle(circle, steps = 64) {
  if (!circle || !(circle.r > 0)) return [];
  const n = Math.max(12, Math.min(512, steps));
  const out = [];
  for (let i = 0; i <= n; i++) {
    const a = (TAU * i) / n;
    out.push([circle.cx + circle.r * Math.cos(a), circle.cy + circle.r * Math.sin(a)]);
  }
  return out;
}

export function ellipseParamSpan(ellipse) {
  const s = Number.isFinite(ellipse?.startParam) ? ellipse.startParam : 0;
  const eRaw = Number.isFinite(ellipse?.endParam) ? ellipse.endParam : TAU;
  let d = eRaw - s;
  if (Math.abs(d - TAU) < 1e-9 || Math.abs(d + TAU) < 1e-9) {
    d = TAU;
  } else {
    d = normAngle(d);
    if (d < 1e-12 && Math.abs(eRaw - s) > 1e-9) d = TAU;
  }
  return { start: s, span: d, full: Math.abs(d - TAU) < 1e-6 };
}

export function ellipsePointAt(ellipse, t) {
  const mx = ellipse.mx || 0;
  const my = ellipse.my || 0;
  const ratio = Number.isFinite(ellipse.ratio) ? ellipse.ratio : 1;
  // Minor vector is +90° CCW from major vector scaled by ratio
  const vx = -my * ratio;
  const vy = mx * ratio;
  const ct = Math.cos(t), st = Math.sin(t);
  return [ellipse.cx + mx * ct + vx * st, ellipse.cy + my * ct + vy * st];
}

export function sampleEllipse(ellipse, opts = {}) {
  if (!ellipse) return [];
  const { start, span } = ellipseParamSpan(ellipse);
  if (span < 1e-12) return [ellipsePointAt(ellipse, start)];
  const maxSegAngle = opts.maxSegAngle ?? Math.PI / 36;
  const steps = Math.min(512, Math.max(opts.minSteps ?? 12, Math.ceil(span / maxSegAngle)));
  const out = [];
  for (let i = 0; i <= steps; i++) {
    out.push(ellipsePointAt(ellipse, start + (span * i) / steps));
  }
  return out;
}

/**
 * Evaluate B-spline (Cox-de Boor) when `sampled` is missing or needs resampling.
 */
export function sampleSpline(spline, opts = {}) {
  if (!spline) return [];
  if (!opts.forceResample && Array.isArray(spline.sampled) && spline.sampled.length >= 2) {
    const copy = spline.sampled.map((p) => [p[0], p[1]]);
    if (spline.closed && opts.repeatStart !== false) {
      const f = copy[0], l = copy[copy.length - 1];
      if (Math.hypot(f[0] - l[0], f[1] - l[1]) > 1e-9) copy.push([f[0], f[1]]);
    }
    return copy;
  }
  const ctrl = spline.controlPts || [];
  if (ctrl.length < 2) return ctrl.map((p) => [p[0], p[1]]);
  if (ctrl.length === 2) return [[ctrl[0][0], ctrl[0][1]], [ctrl[1][0], ctrl[1][1]]];

  const closed = Boolean(spline.closed);
  const p = Math.max(1, Math.min(ctrl.length - 1, Math.trunc(spline.degree ?? 3)));
  const pts = closed ? [...ctrl, ...ctrl.slice(0, p)] : ctrl;
  const n = pts.length - 1;
  const m = n + p + 1;

  // Clamped uniform knots for open, uniform periodic knots for closed
  const knots = Array.isArray(spline.knots) && spline.knots.length === m + 1 && !closed
    ? spline.knots
    : (() => {
        const k = new Array(m + 1);
        if (closed) {
          for (let i = 0; i <= m; i++) k[i] = i;
        } else {
          for (let i = 0; i <= m; i++) {
            if (i <= p) k[i] = 0;
            else if (i >= m - p) k[i] = n - p + 1;
            else k[i] = i - p;
          }
        }
        return k;
      })();

  const uMin = knots[p];
  const uMax = knots[n + 1];
  const steps = Math.max(16, Math.min(512, opts.steps ?? pts.length * 14));
  const out = [];

  const evalDeBoor = (u) => {
    let span = p;
    if (u >= uMax - 1e-12) span = n;
    else {
      for (let i = p; i <= n; i++) {
        if (u >= knots[i] && u < knots[i + 1]) { span = i; break; }
      }
    }
    const d = [];
    for (let j = 0; j <= p; j++) {
      const pt = pts[span - p + j];
      d.push([pt[0], pt[1]]);
    }
    for (let r = 1; r <= p; r++) {
      for (let j = p; j >= r; j--) {
        const denom = knots[j + 1 + span - r] - knots[j + span - p];
        const alpha = denom > 1e-12 ? (u - knots[j + span - p]) / denom : 0;
        d[j] = [
          (1 - alpha) * d[j - 1][0] + alpha * d[j][0],
          (1 - alpha) * d[j - 1][1] + alpha * d[j][1],
        ];
      }
    }
    return d[p];
  };

  for (let i = 0; i <= steps; i++) {
    const u = uMin + ((uMax - uMin) * i) / steps;
    out.push(evalDeBoor(u));
  }
  if (closed && opts.repeatStart !== false && out.length >= 2) {
    out[out.length - 1] = [out[0][0], out[0][1]];
  }
  return out;
}

function lineIntersectionInf(a1, a2, b1, b2) {
  const dax = a2[0] - a1[0], day = a2[1] - a1[1];
  const dbx = b2[0] - b1[0], dby = b2[1] - b1[1];
  const denom = dax * dby - day * dbx;
  if (Math.abs(denom) < 1e-12) return null;
  const dx = b1[0] - a1[0], dy = b1[1] - a1[1];
  const t = (dx * dby - dy * dbx) / denom;
  return [a1[0] + t * dax, a1[1] + t * day];
}

function offsetPolylineSide(pts, offsetSigned) {
  const n = pts.length;
  if (n < 2) return [];
  const segLines = [];
  for (let i = 0; i < n - 1; i++) {
    const p1 = pts[i], p2 = pts[i + 1];
    const dx = p2[0] - p1[0], dy = p2[1] - p1[1];
    const len = Math.hypot(dx, dy);
    if (len < 1e-12) continue;
    const nx = (-dy / len) * offsetSigned;
    const ny = (dx / len) * offsetSigned;
    segLines.push([[p1[0] + nx, p1[1] + ny], [p2[0] + nx, p2[1] + ny], [dx / len, dy / len]]);
  }
  if (!segLines.length) return [];
  const out = [segLines[0][0]];
  const miterCap = Math.max(1e-6, Math.abs(offsetSigned) * 4);
  for (let i = 0; i < segLines.length - 1; i++) {
    const [a1, a2] = segLines[i];
    const [b1, b2] = segLines[i + 1];
    const inter = lineIntersectionInf(a1, a2, b1, b2);
    if (inter && Math.hypot(inter[0] - a2[0], inter[1] - a2[1]) <= miterCap) {
      out.push(inter);
    } else {
      out.push(a2, b1);
    }
  }
  out.push(segLines[segLines.length - 1][1]);
  return out;
}

/**
 * Full geometric breakdown of a CAD WALL entity (double-line faces, mitered corners, openings).
 */
export function wallGeometryDetail(wall) {
  const pts = (wall?.pts || []).map((p) => [p[0], p[1]]);
  if (pts.length < 2) return { polygons: [], leftLine: [], rightLine: [], centerLine: pts, openingQuads: [] };
  const t = Math.max(0, Number(wall?.thickness) || 0);
  const just = wall?.justification || "center";
  // Left normal is (-dy, dx). "left" aligns left face to baseline => body goes right (-t).
  let leftOff = t * 0.5;
  let rightOff = -t * 0.5;
  if (just === "left") { leftOff = 0; rightOff = -t; }
  else if (just === "right") { leftOff = t; rightOff = 0; }

  const leftLine = leftOff === 0 ? pts.map((p) => [p[0], p[1]]) : offsetPolylineSide(pts, leftOff);
  const rightLine = rightOff === 0 ? pts.map((p) => [p[0], p[1]]) : offsetPolylineSide(pts, rightOff);
  const outer = [...leftLine, ...[...rightLine].reverse()];

  // Compute opening quads in world coords along centerline cumulative distance
  const openingQuads = [];
  const openings = Array.isArray(wall?.openings) ? wall.openings : [];
  if (openings.length && pts.length >= 2) {
    const cum = [0];
    for (let i = 1; i < pts.length; i++) {
      cum.push(cum[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
    }
    const sampleAtOffset = (s) => {
      const clamped = Math.max(0, Math.min(cum[cum.length - 1], s));
      for (let i = 0; i < pts.length - 1; i++) {
        if (clamped <= cum[i + 1] + 1e-9 || i === pts.length - 2) {
          const segLen = cum[i + 1] - cum[i] || 1;
          const u = (clamped - cum[i]) / segLen;
          const dx = pts[i + 1][0] - pts[i][0], dy = pts[i + 1][1] - pts[i][1];
          const L = Math.hypot(dx, dy) || 1;
          return {
            pt: [pts[i][0] + u * dx, pts[i][1] + u * dy],
            nx: -dy / L,
            ny: dx / L,
          };
        }
      }
      return null;
    };
    for (const op of openings) {
      const off = Number(op?.offset) || 0;
      const w = Number(op?.width) || 0;
      if (w <= 0) continue;
      const a = sampleAtOffset(off);
      const b = sampleAtOffset(off + w);
      if (!a || !b) continue;
      openingQuads.push({
        opening: op,
        quad: [
          [a.pt[0] + a.nx * leftOff, a.pt[1] + a.ny * leftOff],
          [b.pt[0] + b.nx * leftOff, b.pt[1] + b.ny * leftOff],
          [b.pt[0] + b.nx * rightOff, b.pt[1] + b.ny * rightOff],
          [a.pt[0] + a.nx * rightOff, a.pt[1] + a.ny * rightOff],
        ],
      });
    }
  }

  // Optional split at openings for straight-segment wall rendering
  return {
    polygons: outer.length >= 3 ? [outer] : [],
    leftLine,
    rightLine,
    centerLine: pts,
    openingQuads,
  };
}

/**
 * Convert a CAD WALL entity into closed world-space footprint polygon(s).
 */
export function wallToPolygons(wall, opts = {}) {
  const detail = wallGeometryDetail(wall);
  if (!opts.splitOpenings || !wall?.openings?.length || (wall?.pts?.length || 0) !== 2) {
    return detail.polygons;
  }
  const [p0, p1] = wall.pts;
  const dx = p1[0] - p0[0], dy = p1[1] - p0[1];
  const L = Math.hypot(dx, dy);
  if (L < 1e-9) return detail.polygons;
  const ux = dx / L, uy = dy / L;
  const nx = -uy, ny = ux;
  const t = Math.max(0, Number(wall?.thickness) || 0);
  const just = wall?.justification || "center";
  const leftOff = just === "left" ? 0 : just === "right" ? t : t * 0.5;
  const rightOff = just === "left" ? -t : just === "right" ? 0 : -t * 0.5;

  const intervals = [];
  const ops = [...wall.openings]
    .map((o) => [Math.max(0, Number(o.offset) || 0), Math.min(L, (Number(o.offset) || 0) + Math.max(0, Number(o.width) || 0))])
    .filter(([a, b]) => b > a + 1e-6)
    .sort((a, b) => a[0] - b[0]);
  let cur = 0;
  for (const [a, b] of ops) {
    if (a > cur + 1e-6) intervals.push([cur, a]);
    cur = Math.max(cur, b);
  }
  if (L > cur + 1e-6) intervals.push([cur, L]);

  return intervals.map(([s0, s1]) => {
    const q0x = p0[0] + ux * s0, q0y = p0[1] + uy * s0;
    const q1x = p0[0] + ux * s1, q1y = p0[1] + uy * s1;
    return [
      [q0x + nx * leftOff, q0y + ny * leftOff],
      [q1x + nx * leftOff, q1y + ny * leftOff],
      [q1x + nx * rightOff, q1y + ny * rightOff],
      [q0x + nx * rightOff, q0y + ny * rightOff],
    ];
  });
}

// ---------------------------------------------------------------------------
// Analytical Transformations (Move, Copy, Rotate, Mirror, Scale)
// ---------------------------------------------------------------------------

function mapPts(pts, fn) {
  return (pts || []).map((p) => {
    const mapped = fn(p);
    return p.length > 2 && p[2] != null ? [mapped[0], mapped[1], p[2]] : mapped;
  });
}

export function moveEntity(entity, dx, dy) {
  if (!entity) return entity;
  if (Array.isArray(dx)) { dy = dx[1]; dx = dx[0]; }
  const tx = Number(dx) || 0, ty = Number(dy) || 0;
  const shift = (p) => [p[0] + tx, p[1] + ty];
  const e = cloneEntity(entity);
  switch (e.type) {
    case "LINE":
      e.x1 += tx; e.y1 += ty; e.x2 += tx; e.y2 += ty;
      return e;
    case "LWPOLYLINE":
      e.pts = mapPts(e.pts, shift);
      if (Array.isArray(e.holes)) e.holes = e.holes.map((h) => mapPts(h, shift));
      return e;
    case "CIRCLE":
    case "ARC":
    case "ELLIPSE":
      e.cx += tx; e.cy += ty;
      return e;
    case "SPLINE":
      if (Array.isArray(e.controlPts)) e.controlPts = e.controlPts.map(shift);
      if (Array.isArray(e.sampled)) e.sampled = e.sampled.map(shift);
      return e;
    case "HATCH":
      e.loops = (e.loops || []).map((loop) => mapPts(loop, shift));
      return e;
    case "TEXT":
    case "MTEXT":
    case "INSERT":
      e.x += tx; e.y += ty;
      return e;
    case "DIMENSION":
      if (e.p1) e.p1 = shift(e.p1);
      if (e.p2) e.p2 = shift(e.p2);
      if (e.defPt) e.defPt = shift(e.defPt);
      if (e.textPos) e.textPos = shift(e.textPos);
      return e;
    case "WALL":
      e.pts = (e.pts || []).map(shift);
      return e;
    default:
      return e;
  }
}

export function copyEntity(entity, dx = 0, dy = 0, newId = null) {
  if (Array.isArray(dx)) {
    newId = dy;
    dy = dx[1];
    dx = dx[0];
  }
  const c = moveEntity(entity, dx, dy);
  c.id = newId || makeCadId("ent");
  if ("handle" in c) c.handle = null;
  return c;
}

export function rotateEntity(entity, origin, angleRad) {
  if (!entity) return entity;
  const ox = origin?.[0] ?? 0, oy = origin?.[1] ?? 0;
  const cos = Math.cos(angleRad), sin = Math.sin(angleRad);
  const angleDeg = (angleRad * 180) / Math.PI;
  const rot = (p) => [
    ox + (p[0] - ox) * cos - (p[1] - oy) * sin,
    oy + (p[0] - ox) * sin + (p[1] - oy) * cos,
  ];
  const e = cloneEntity(entity);
  switch (e.type) {
    case "LINE": {
      const [x1, y1] = rot([e.x1, e.y1]);
      const [x2, y2] = rot([e.x2, e.y2]);
      e.x1 = x1; e.y1 = y1; e.x2 = x2; e.y2 = y2;
      return e;
    }
    case "LWPOLYLINE":
      e.pts = mapPts(e.pts, rot);
      if (Array.isArray(e.holes)) e.holes = e.holes.map((h) => mapPts(h, rot));
      return e;
    case "CIRCLE": {
      const [cx, cy] = rot([e.cx, e.cy]);
      e.cx = cx; e.cy = cy;
      return e;
    }
    case "ARC": {
      const [cx, cy] = rot([e.cx, e.cy]);
      e.cx = cx; e.cy = cy;
      e.startAngle = normAngle((e.startAngle ?? 0) + angleRad);
      e.endAngle = normAngle((e.endAngle ?? 0) + angleRad);
      return e;
    }
    case "ELLIPSE": {
      const [cx, cy] = rot([e.cx, e.cy]);
      e.cx = cx; e.cy = cy;
      const mx = e.mx || 0, my = e.my || 0;
      e.mx = mx * cos - my * sin;
      e.my = mx * sin + my * cos;
      return e;
    }
    case "SPLINE":
      if (Array.isArray(e.controlPts)) e.controlPts = e.controlPts.map(rot);
      if (Array.isArray(e.sampled)) e.sampled = e.sampled.map(rot);
      return e;
    case "HATCH":
      e.loops = (e.loops || []).map((loop) => mapPts(loop, rot));
      if (e.angle != null) e.angle += angleDeg;
      return e;
    case "TEXT":
    case "MTEXT":
    case "INSERT": {
      const [x, y] = rot([e.x, e.y]);
      e.x = x; e.y = y;
      e.rotation = (e.rotation || 0) + angleDeg;
      return e;
    }
    case "DIMENSION":
      if (e.p1) e.p1 = rot(e.p1);
      if (e.p2) e.p2 = rot(e.p2);
      if (e.defPt) e.defPt = rot(e.defPt);
      if (e.textPos) e.textPos = rot(e.textPos);
      return e;
    case "WALL":
      e.pts = (e.pts || []).map(rot);
      return e;
    default:
      return e;
  }
}

export function mirrorEntity(entity, lineP1, lineP2) {
  if (!entity) return entity;
  const dx = lineP2[0] - lineP1[0], dy = lineP2[1] - lineP1[1];
  const len = Math.hypot(dx, dy);
  if (len < 1e-12) return cloneEntity(entity);
  const ux = dx / len, uy = dy / len;
  const lineAngle = Math.atan2(dy, dx);
  const lineAngleDeg = (lineAngle * 180) / Math.PI;
  const mir = (p) => {
    const vx = p[0] - lineP1[0], vy = p[1] - lineP1[1];
    const proj = vx * ux + vy * uy;
    return [lineP1[0] + 2 * proj * ux - vx, lineP1[1] + 2 * proj * uy - vy];
  };
  const mirVec = (vx, vy) => {
    const proj = vx * ux + vy * uy;
    return [2 * proj * ux - vx, 2 * proj * uy - vy];
  };
  const mapPolyMir = (pts) => (pts || []).map((p) => {
    const m = mir(p);
    return p.length > 2 && p[2] != null ? [m[0], m[1], -p[2]] : m;
  });
  const e = cloneEntity(entity);
  switch (e.type) {
    case "LINE": {
      const [x1, y1] = mir([e.x1, e.y1]);
      const [x2, y2] = mir([e.x2, e.y2]);
      e.x1 = x1; e.y1 = y1; e.x2 = x2; e.y2 = y2;
      return e;
    }
    case "LWPOLYLINE":
      e.pts = mapPolyMir(e.pts);
      if (Array.isArray(e.holes)) e.holes = e.holes.map(mapPolyMir);
      return e;
    case "CIRCLE": {
      const [cx, cy] = mir([e.cx, e.cy]);
      e.cx = cx; e.cy = cy;
      return e;
    }
    case "ARC": {
      const [cx, cy] = mir([e.cx, e.cy]);
      e.cx = cx; e.cy = cy;
      const oldS = e.startAngle ?? 0, oldE = e.endAngle ?? 0;
      e.startAngle = normAngle(2 * lineAngle - oldE);
      e.endAngle = normAngle(2 * lineAngle - oldS);
      return e;
    }
    case "ELLIPSE": {
      const [cx, cy] = mir([e.cx, e.cy]);
      const [mx, my] = mirVec(e.mx || 0, e.my || 0);
      e.cx = cx; e.cy = cy;
      e.mx = mx; e.my = my;
      const s = Number.isFinite(e.startParam) ? e.startParam : 0;
      const en = Number.isFinite(e.endParam) ? e.endParam : TAU;
      if (Math.abs(en - s - TAU) > 1e-6) {
        e.startParam = normAngle(-en);
        e.endParam = normAngle(-s);
      }
      return e;
    }
    case "SPLINE":
      if (Array.isArray(e.controlPts)) e.controlPts = e.controlPts.map(mir);
      if (Array.isArray(e.sampled)) e.sampled = e.sampled.map(mir);
      return e;
    case "HATCH":
      e.loops = (e.loops || []).map(mapPolyMir);
      return e;
    case "TEXT":
    case "MTEXT": {
      const [x, y] = mir([e.x, e.y]);
      e.x = x; e.y = y;
      e.rotation = 2 * lineAngleDeg - (e.rotation || 0);
      return e;
    }
    case "INSERT": {
      const [x, y] = mir([e.x, e.y]);
      e.x = x; e.y = y;
      e.sy = -(e.sy ?? 1);
      e.rotation = 2 * lineAngleDeg - (e.rotation || 0);
      return e;
    }
    case "DIMENSION":
      if (e.p1) e.p1 = mir(e.p1);
      if (e.p2) e.p2 = mir(e.p2);
      if (e.defPt) e.defPt = mir(e.defPt);
      if (e.textPos) e.textPos = mir(e.textPos);
      return e;
    case "WALL":
      e.pts = (e.pts || []).map(mir);
      if (e.justification === "left") e.justification = "right";
      else if (e.justification === "right") e.justification = "left";
      return e;
    default:
      return e;
  }
}

export function scaleEntity(entity, basePt, factor) {
  if (!entity || !Number.isFinite(factor) || Math.abs(factor) < 1e-12) return cloneEntity(entity);
  const bx = basePt?.[0] ?? 0, by = basePt?.[1] ?? 0;
  const f = Number(factor);
  const absF = Math.abs(f);
  const sc = (p) => [bx + (p[0] - bx) * f, by + (p[1] - by) * f];
  const e = cloneEntity(entity);
  switch (e.type) {
    case "LINE": {
      const [x1, y1] = sc([e.x1, e.y1]);
      const [x2, y2] = sc([e.x2, e.y2]);
      e.x1 = x1; e.y1 = y1; e.x2 = x2; e.y2 = y2;
      return e;
    }
    case "LWPOLYLINE":
      e.pts = mapPts(e.pts, sc);
      if (Array.isArray(e.holes)) e.holes = e.holes.map((h) => mapPts(h, sc));
      return e;
    case "CIRCLE":
    case "ARC": {
      const [cx, cy] = sc([e.cx, e.cy]);
      e.cx = cx; e.cy = cy;
      e.r *= absF;
      return e;
    }
    case "ELLIPSE": {
      const [cx, cy] = sc([e.cx, e.cy]);
      e.cx = cx; e.cy = cy;
      e.mx *= f; e.my *= f;
      return e;
    }
    case "SPLINE":
      if (Array.isArray(e.controlPts)) e.controlPts = e.controlPts.map(sc);
      if (Array.isArray(e.sampled)) e.sampled = e.sampled.map(sc);
      return e;
    case "HATCH":
      e.loops = (e.loops || []).map((loop) => mapPts(loop, sc));
      if (e.scale != null) e.scale *= absF;
      return e;
    case "TEXT":
    case "MTEXT": {
      const [x, y] = sc([e.x, e.y]);
      e.x = x; e.y = y;
      if (e.height != null) e.height *= absF;
      if (e.width != null) e.width *= absF;
      return e;
    }
    case "INSERT": {
      const [x, y] = sc([e.x, e.y]);
      e.x = x; e.y = y;
      e.sx = (e.sx ?? 1) * f;
      e.sy = (e.sy ?? 1) * f;
      return e;
    }
    case "DIMENSION":
      if (e.p1) e.p1 = sc(e.p1);
      if (e.p2) e.p2 = sc(e.p2);
      if (e.defPt) e.defPt = sc(e.defPt);
      if (e.textPos) e.textPos = sc(e.textPos);
      if (e.measured != null) e.measured *= absF;
      return e;
    case "WALL":
      e.pts = (e.pts || []).map(sc);
      if (e.thickness != null) e.thickness *= absF;
      if (Array.isArray(e.openings)) {
        e.openings = e.openings.map((o) => ({
          ...o,
          offset: (o.offset || 0) * absF,
          width: (o.width || 0) * absF,
        }));
      }
      return e;
    default:
      return e;
  }
}

/**
 * Expand an INSERT block reference into world-space CAD entities.
 */
export function expandInsert(insertEntity, blocks = {}, depth = 0) {
  if (!insertEntity || insertEntity.type !== "INSERT" || depth > 16) return [];
  const def = blocks?.[insertEntity.block];
  if (!def || !Array.isArray(def.entities)) return [];

  const bx = def.base?.[0] ?? 0;
  const by = def.base?.[1] ?? 0;
  const sx = insertEntity.sx ?? 1;
  const sy = insertEntity.sy ?? 1;
  const rotRad = ((insertEntity.rotation ?? 0) * Math.PI) / 180;
  const cos = Math.cos(rotRad), sin = Math.sin(rotRad);
  const ix = insertEntity.x ?? 0, iy = insertEntity.y ?? 0;

  const xformPt = (p) => {
    const lx = (p[0] - bx) * sx;
    const ly = (p[1] - by) * sy;
    return [ix + lx * cos - ly * sin, iy + lx * sin + ly * cos];
  };

  const out = [];
  for (const child of def.entities) {
    if (!child) continue;
    let mapped;
    // Uniform scale + rigid transform path vs mirror/non-uniform
    const uniform = Math.abs(Math.abs(sx) - Math.abs(sy)) < 1e-9;
    if (uniform && Math.abs(sx) > 1e-12) {
      mapped = moveEntity(child, -bx, -by);
      if (sx * sy < 0) {
        // Mirror across X if sy < 0, or across Y if sx < 0
        if (sy < 0) mapped = mirrorEntity(mapped, [0, 0], [1, 0]);
        else mapped = mirrorEntity(mapped, [0, 0], [0, 1]);
      }
      mapped = scaleEntity(mapped, [0, 0], Math.abs(sx));
      if (Math.abs(rotRad) > 1e-12) mapped = rotateEntity(mapped, [0, 0], rotRad);
      mapped = moveEntity(mapped, ix, iy);
    } else {
      // Non-uniform block scaling: transform sampled points or linear primitives cleanly
      mapped = cloneEntity(child);
      if (mapped.type === "LINE") {
        const a = xformPt([mapped.x1, mapped.y1]);
        const b = xformPt([mapped.x2, mapped.y2]);
        mapped.x1 = a[0]; mapped.y1 = a[1]; mapped.x2 = b[0]; mapped.y2 = b[1];
      } else if (mapped.type === "LWPOLYLINE") {
        const sampled = samplePolyline(mapped.pts, mapped.closed);
        mapped.pts = sampled.map(xformPt);
        if (mapped.closed && mapped.pts.length > 1) mapped.pts.pop();
      } else if (mapped.type === "CIRCLE") {
        const pts = sampleCircle(mapped, 48).slice(0, -1).map(xformPt);
        mapped = { ...mapped, type: "LWPOLYLINE", pts, closed: true };
      } else if (mapped.type === "ARC") {
        const pts = sampleArc(mapped).map(xformPt);
        mapped = { ...mapped, type: "LWPOLYLINE", pts, closed: false };
      } else if (mapped.type === "ELLIPSE") {
        const { full } = ellipseParamSpan(mapped);
        const pts = sampleEllipse(mapped);
        if (full && pts.length > 1) pts.pop();
        mapped = { ...mapped, type: "LWPOLYLINE", pts: pts.map(xformPt), closed: full };
      } else if (mapped.type === "SPLINE") {
        if (Array.isArray(mapped.controlPts)) mapped.controlPts = mapped.controlPts.map(xformPt);
        mapped.sampled = sampleSpline(mapped).map(xformPt);
      } else if (mapped.type === "HATCH") {
        mapped.loops = (mapped.loops || []).map((lp) => {
          const s = samplePolyline(lp, true, { repeatStart: false });
          return s.map(xformPt);
        });
      } else if (mapped.type === "TEXT" || mapped.type === "MTEXT") {
        const p = xformPt([mapped.x, mapped.y]);
        mapped.x = p[0]; mapped.y = p[1];
        mapped.rotation = (mapped.rotation || 0) + (insertEntity.rotation || 0);
        if (mapped.height != null) mapped.height *= Math.abs(sy);
      } else if (mapped.type === "INSERT") {
        const p = xformPt([mapped.x, mapped.y]);
        mapped.x = p[0]; mapped.y = p[1];
        mapped.sx = (mapped.sx ?? 1) * sx;
        mapped.sy = (mapped.sy ?? 1) * sy;
        mapped.rotation = (mapped.rotation || 0) + (insertEntity.rotation || 0);
      }
    }
    // Layer "0" and BYBLOCK inheritance
    if (!mapped.layer || mapped.layer === "0") {
      mapped.layer = insertEntity.layer || "0";
    }
    if (mapped.aci === 0) {
      mapped._blockColor = insertEntity.color ?? null;
      mapped._blockAci = insertEntity.aci ?? 256;
    }
    if (mapped.type === "INSERT") {
      out.push(...expandInsert(mapped, blocks, depth + 1));
    } else {
      out.push(mapped);
    }
  }
  return out;
}

// ---------------------------------------------------------------------------
// Exact Intersections
// ---------------------------------------------------------------------------

export function intersectSegmentsParam(a1, a2, b1, b2, opts = {}) {
  const infiniteA = Boolean(opts.infiniteA);
  const infiniteB = Boolean(opts.infiniteB);
  const eps = opts.eps ?? 1e-9;

  const dax = a2[0] - a1[0], day = a2[1] - a1[1];
  const dbx = b2[0] - b1[0], dby = b2[1] - b1[1];
  const denom = dax * dby - day * dbx;
  const scale = Math.hypot(dax, day) * Math.hypot(dbx, dby);
  if (!(scale > 0) || Math.abs(denom) <= 1e-12 * scale) return null;

  const dx = b1[0] - a1[0], dy = b1[1] - a1[1];
  const t = (dx * dby - dy * dbx) / denom;
  const u = (dx * day - dy * dax) / denom;

  if (!infiniteA && (t < -eps || t > 1 + eps)) return null;
  if (!infiniteB && (u < -eps || u > 1 + eps)) return null;
  return {
    pt: [a1[0] + t * dax, a1[1] + t * day],
    t,
    u,
  };
}

export function intersectSegments(a1, a2, b1, b2, opts = {}) {
  const r = intersectSegmentsParam(a1, a2, b1, b2, opts);
  return r ? r.pt : null;
}

export function intersectLineCircleParam(p1, p2, center, r, opts = {}) {
  const infinite = Boolean(opts.infinite);
  const eps = opts.eps ?? 1e-9;
  const cx = Array.isArray(center) ? center[0] : center.cx;
  const cy = Array.isArray(center) ? center[1] : center.cy;
  if (!(r > 0)) return [];

  const dx = p2[0] - p1[0], dy = p2[1] - p1[1];
  const a = dx * dx + dy * dy;
  if (a < 1e-18) return [];
  const fx = p1[0] - cx, fy = p1[1] - cy;
  const b = 2 * (fx * dx + fy * dy);
  const c = fx * fx + fy * fy - r * r;
  let disc = b * b - 4 * a * c;
  const scaleTol = eps * a * r * r;
  if (disc < -scaleTol) return [];
  if (disc < 0) disc = 0;

  const sqrtD = Math.sqrt(disc);
  const ts = sqrtD < 1e-12 * a ? [-b / (2 * a)] : [(-b - sqrtD) / (2 * a), (-b + sqrtD) / (2 * a)];
  const hits = [];
  for (const t of ts) {
    if (!infinite && (t < -eps || t > 1 + eps)) continue;
    const x = p1[0] + t * dx, y = p1[1] + t * dy;
    hits.push({ pt: [x, y], t, angle: Math.atan2(y - cy, x - cx) });
  }
  hits.sort((u, v) => u.t - v.t);
  return hits;
}

export function intersectLineCircle(p1, p2, center, r, opts = {}) {
  return intersectLineCircleParam(p1, p2, center, r, opts).map((h) => h.pt);
}

export function intersectCircleCircleParam(c1, r1, c2, r2, opts = {}) {
  const eps = opts.eps ?? 1e-9;
  const x1 = Array.isArray(c1) ? c1[0] : c1.cx;
  const y1 = Array.isArray(c1) ? c1[1] : c1.cy;
  const x2 = Array.isArray(c2) ? c2[0] : c2.cx;
  const y2 = Array.isArray(c2) ? c2[1] : c2.cy;
  if (!(r1 > 0) || !(r2 > 0)) return [];

  const dx = x2 - x1, dy = y2 - y1;
  const d = Math.hypot(dx, dy);
  if (d < 1e-12) return []; // concentric
  if (d > r1 + r2 + eps || d < Math.abs(r1 - r2) - eps) return [];

  const a = (r1 * r1 - r2 * r2 + d * d) / (2 * d);
  let h2 = r1 * r1 - a * a;
  if (h2 < 0) h2 = 0;
  const h = Math.sqrt(h2);
  const px = x1 + (a * dx) / d;
  const py = y1 + (a * dy) / d;

  if (h <= 1e-10 * Math.max(r1, r2)) {
    return [{ pt: [px, py], angle1: Math.atan2(py - y1, px - x1), angle2: Math.atan2(py - y2, px - x2) }];
  }
  const rx = (-dy * h) / d, ry = (dx * h) / d;
  const pA = [px + rx, py + ry];
  const pB = [px - rx, py - ry];
  return [
    { pt: pA, angle1: Math.atan2(pA[1] - y1, pA[0] - x1), angle2: Math.atan2(pA[1] - y2, pA[0] - x2) },
    { pt: pB, angle1: Math.atan2(pB[1] - y1, pB[0] - x1), angle2: Math.atan2(pB[1] - y2, pB[0] - x2) },
  ];
}

export function intersectCircleCircle(c1, r1, c2, r2, opts = {}) {
  return intersectCircleCircleParam(c1, r1, c2, r2, opts).map((h) => h.pt);
}

/**
 * Decompose an entity into analytical line & circular-arc primitives.
 */
export function entityPrimitives(entity, blocks = null, opts = {}) {
  if (!entity) return [];
  const prims = [];
  const pushPolyline = (pts, closed) => {
    if (!Array.isArray(pts) || pts.length < 2) return;
    const count = closed ? pts.length : pts.length - 1;
    for (let i = 0; i < count; i++) {
      const p1 = pts[i], p2 = pts[(i + 1) % pts.length];
      const arc = bulgeToArc(p1, p2, p1[2]);
      if (arc) {
        prims.push({
          kind: "arc",
          cx: arc.cx,
          cy: arc.cy,
          r: arc.r,
          startAngle: arc.ccw ? arc.startAngle : arc.endAngle,
          endAngle: arc.ccw ? arc.endAngle : arc.startAngle,
          full: false,
        });
      } else if (Math.hypot(p2[0] - p1[0], p2[1] - p1[1]) > 1e-12) {
        prims.push({ kind: "line", a: [p1[0], p1[1]], b: [p2[0], p2[1]] });
      }
    }
  };
  const pushSampled = (pts) => {
    for (let i = 0; i < pts.length - 1; i++) {
      if (Math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) > 1e-12) {
        prims.push({ kind: "line", a: pts[i], b: pts[i + 1] });
      }
    }
  };

  switch (entity.type) {
    case "LINE":
      prims.push({ kind: "line", a: [entity.x1, entity.y1], b: [entity.x2, entity.y2] });
      break;
    case "LWPOLYLINE":
      pushPolyline(entity.pts, entity.closed);
      for (const h of entity.holes || []) pushPolyline(h, true);
      break;
    case "CIRCLE":
      prims.push({ kind: "arc", cx: entity.cx, cy: entity.cy, r: entity.r, startAngle: 0, endAngle: TAU, full: true });
      break;
    case "ARC":
      prims.push({
        kind: "arc",
        cx: entity.cx,
        cy: entity.cy,
        r: entity.r,
        startAngle: entity.startAngle ?? 0,
        endAngle: entity.endAngle ?? 0,
        full: false,
      });
      break;
    case "ELLIPSE":
      pushSampled(sampleEllipse(entity, { maxSegAngle: Math.PI / 48 }));
      break;
    case "SPLINE":
      pushSampled(sampleSpline(entity));
      break;
    case "HATCH":
      for (const loop of entity.loops || []) pushPolyline(loop, true);
      break;
    case "WALL": {
      if (opts.wallCenterline) {
        pushPolyline(entity.pts, false);
      } else {
        for (const poly of wallToPolygons(entity)) pushPolyline(poly, true);
      }
      break;
    }
    case "INSERT": {
      if (blocks) {
        for (const child of expandInsert(entity, blocks)) {
          prims.push(...entityPrimitives(child, blocks, opts));
        }
      }
      break;
    }
    default:
      break;
  }
  return prims;
}

function dedupePoints(pts, tol = 1e-7) {
  const out = [];
  for (const p of pts) {
    if (!out.some((q) => Math.hypot(p[0] - q[0], p[1] - q[1]) <= tol)) out.push(p);
  }
  return out;
}

export function entityIntersections(e1, e2, opts = {}) {
  const tol = opts.tol ?? 1e-7;
  const p1s = entityPrimitives(e1, opts.blocks, opts);
  const p2s = entityPrimitives(e2, opts.blocks, opts);
  const pts = [];

  for (const a of p1s) {
    for (const b of p2s) {
      if (a.kind === "line" && b.kind === "line") {
        const hit = intersectSegments(a.a, a.b, b.a, b.b, { eps: 1e-8 });
        if (hit) pts.push(hit);
      } else if (a.kind === "line" && b.kind === "arc") {
        for (const h of intersectLineCircleParam(a.a, a.b, b, b.r, { eps: 1e-8 })) {
          if (b.full || angleInArcSweep(h.angle, b.startAngle, b.endAngle, 1e-7)) pts.push(h.pt);
        }
      } else if (a.kind === "arc" && b.kind === "line") {
        for (const h of intersectLineCircleParam(b.a, b.b, a, a.r, { eps: 1e-8 })) {
          if (a.full || angleInArcSweep(h.angle, a.startAngle, a.endAngle, 1e-7)) pts.push(h.pt);
        }
      } else if (a.kind === "arc" && b.kind === "arc") {
        for (const h of intersectCircleCircleParam(a, a.r, b, b.r, { eps: 1e-8 })) {
          if (
            (a.full || angleInArcSweep(h.angle1, a.startAngle, a.endAngle, 1e-7)) &&
            (b.full || angleInArcSweep(h.angle2, b.startAngle, b.endAngle, 1e-7))
          ) {
            pts.push(h.pt);
          }
        }
      }
    }
  }
  return dedupePoints(pts, tol);
}

// ---------------------------------------------------------------------------
// Point-in-Polygon & Distance Helpers
// ---------------------------------------------------------------------------

export function pointInPolygon(x, y, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0], yi = poly[i][1];
    const xj = poly[j][0], yj = poly[j][1];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

export function polygonSignedArea(pts) {
  let a = 0;
  const n = pts?.length || 0;
  for (let i = 0; i < n; i++) {
    const [x1, y1] = pts[i], [x2, y2] = pts[(i + 1) % n];
    a += x1 * y2 - x2 * y1;
  }
  return a * 0.5;
}

export function bulgeLoopSignedArea(pts) {
  const n = pts?.length || 0;
  if (n < 2) return 0;
  let area = 0;
  for (let i = 0; i < n; i++) {
    const p1 = pts[i];
    const p2 = pts[(i + 1) % n];
    area += p1[0] * p2[1] - p2[0] * p1[1];
  }
  area *= 0.5;
  for (let i = 0; i < n; i++) {
    const p1 = pts[i];
    const p2 = pts[(i + 1) % n];
    const arc = bulgeToArc(p1, p2, p1[2]);
    if (arc) {
      area += 0.5 * arc.r * arc.r * (arc.theta - Math.sin(arc.theta));
    }
  }
  return area;
}

export function pointInBulgeLoop(pt, pts) {
  const sampled = samplePolyline(pts, true, { maxSegAngle: Math.PI / 36, repeatStart: false });
  return sampled.length >= 3 && pointInPolygon(pt[0], pt[1], sampled);
}

export function closestPointOnSegment(pt, a, b) {
  const dx = b[0] - a[0], dy = b[1] - a[1];
  const l2 = dx * dx + dy * dy;
  let t = l2 > 0 ? ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / l2 : 0;
  t = Math.max(0, Math.min(1, t));
  const q = [a[0] + t * dx, a[1] + t * dy];
  return { pt: q, t, dist: Math.hypot(pt[0] - q[0], pt[1] - q[1]) };
}

export function closestPointOnArc(pt, arc) {
  const ang = Math.atan2(pt[1] - arc.cy, pt[0] - arc.cx);
  if (arc.full || angleInArcSweep(ang, arc.startAngle, arc.endAngle, 1e-9)) {
    const q = [arc.cx + arc.r * Math.cos(ang), arc.cy + arc.r * Math.sin(ang)];
    return { pt: q, angle: ang, dist: Math.hypot(pt[0] - q[0], pt[1] - q[1]) };
  }
  const sPt = [arc.cx + arc.r * Math.cos(arc.startAngle), arc.cy + arc.r * Math.sin(arc.startAngle)];
  const ePt = [arc.cx + arc.r * Math.cos(arc.endAngle), arc.cy + arc.r * Math.sin(arc.endAngle)];
  const ds = Math.hypot(pt[0] - sPt[0], pt[1] - sPt[1]);
  const de = Math.hypot(pt[0] - ePt[0], pt[1] - ePt[1]);
  return ds <= de
    ? { pt: sPt, angle: arc.startAngle, dist: ds }
    : { pt: ePt, angle: arc.endAngle, dist: de };
}

// ---------------------------------------------------------------------------
// OFFSET, TRIM, EXTEND, FILLET, CHAMFER, STRETCH, EXPLODE, JOIN
// ---------------------------------------------------------------------------

export function offsetEntity(entity, dist, sidePt = null) {
  if (!entity || !Number.isFinite(dist) || Math.abs(dist) < 1e-12) return null;
  const d = Math.abs(dist);
  const e = cloneEntity(entity);

  if (e.type === "LINE") {
    const dx = e.x2 - e.x1, dy = e.y2 - e.y1;
    const len = Math.hypot(dx, dy);
    if (len < 1e-12) return null;
    const nx = -dy / len, ny = dx / len;
    let sign = dist >= 0 ? 1 : -1;
    if (sidePt) {
      const dot = (sidePt[0] - e.x1) * nx + (sidePt[1] - e.y1) * ny;
      sign = dot >= 0 ? 1 : -1;
    }
    e.id = makeCadId("ent");
    if ("handle" in e) e.handle = null;
    e.x1 += nx * d * sign; e.y1 += ny * d * sign;
    e.x2 += nx * d * sign; e.y2 += ny * d * sign;
    return e;
  }

  if (e.type === "CIRCLE") {
    let grow = dist >= 0;
    if (sidePt) {
      grow = Math.hypot(sidePt[0] - e.cx, sidePt[1] - e.cy) >= e.r;
    }
    const newR = grow ? e.r + d : e.r - d;
    if (!(newR > 1e-9)) return null;
    e.id = makeCadId("ent");
    if ("handle" in e) e.handle = null;
    e.r = newR;
    return e;
  }

  if (e.type === "ARC") {
    let grow = dist >= 0;
    if (sidePt) {
      grow = Math.hypot(sidePt[0] - e.cx, sidePt[1] - e.cy) >= e.r;
    }
    const newR = grow ? e.r + d : e.r - d;
    if (!(newR > 1e-9)) return null;
    e.id = makeCadId("ent");
    if ("handle" in e) e.handle = null;
    e.r = newR;
    return e;
  }

  if (e.type === "LWPOLYLINE") {
    const pts = e.pts || [];
    if (pts.length < 2) return null;
    const closed = Boolean(e.closed);
    let side = dist >= 0 ? 1 : -1;
    if (closed) {
      const areaS = bulgeLoopSignedArea(pts);
      const ccw = areaS >= 0;
      if (sidePt) {
        const inside = pointInBulgeLoop(sidePt, pts);
        side = inside ? (ccw ? 1 : -1) : (ccw ? -1 : 1);
      } else {
        // Positive dist without sidePt => outward
        side = dist >= 0 ? (ccw ? -1 : 1) : (ccw ? 1 : -1);
      }
    } else if (sidePt) {
      let bestDist = Infinity;
      let bestSign = 1;
      for (let i = 0; i < pts.length - 1; i++) {
        const p1 = pts[i], p2 = pts[i + 1];
        const arc = bulgeToArc(p1, p2, p1[2]);
        if (arc) {
          const cp = closestPointOnArc(sidePt, { ...arc, startAngle: arc.ccw ? arc.startAngle : arc.endAngle, endAngle: arc.ccw ? arc.endAngle : arc.startAngle, full: false });
          if (cp.dist < bestDist) {
            bestDist = cp.dist;
            const radial = Math.hypot(sidePt[0] - arc.cx, sidePt[1] - arc.cy) - arc.r;
            // For CCW arc, outward is RIGHT (-1), inward is LEFT (+1)
            bestSign = arc.ccw ? (radial <= 0 ? 1 : -1) : (radial >= 0 ? 1 : -1);
          }
        } else {
          const cp = closestPointOnSegment(sidePt, p1, p2);
          if (cp.dist < bestDist) {
            bestDist = cp.dist;
            const dx = p2[0] - p1[0], dy = p2[1] - p1[1];
            const cross = dx * (sidePt[1] - p1[1]) - dy * (sidePt[0] - p1[0]);
            bestSign = cross >= 0 ? 1 : -1;
          }
        }
      }
      side = bestSign;
    }

    const signedOff = side * d;
    const count = closed ? pts.length : pts.length - 1;
    const segs = [];
    for (let i = 0; i < count; i++) {
      const p1 = pts[i], p2 = pts[(i + 1) % pts.length];
      const arc = bulgeToArc(p1, p2, p1[2]);
      if (arc) {
        const newR = arc.r - (arc.ccw ? signedOff : -signedOff);
        if (!(newR > 1e-7)) return null;
        const a1 = arc.startAngle, a2 = arc.endAngle;
        segs.push({
          kind: "arc",
          cx: arc.cx,
          cy: arc.cy,
          r: newR,
          ccw: arc.ccw,
          start: [arc.cx + newR * Math.cos(a1), arc.cy + newR * Math.sin(a1)],
          end: [arc.cx + newR * Math.cos(a2), arc.cy + newR * Math.sin(a2)],
          origCorner: [p2[0], p2[1]],
        });
      } else {
        const dx = p2[0] - p1[0], dy = p2[1] - p1[1];
        const L = Math.hypot(dx, dy);
        if (L < 1e-12) continue;
        const nx = (-dy / L) * signedOff, ny = (dx / L) * signedOff;
        segs.push({
          kind: "line",
          start: [p1[0] + nx, p1[1] + ny],
          end: [p2[0] + nx, p2[1] + ny],
          origCorner: [p2[0], p2[1]],
        });
      }
    }
    if (!segs.length) return null;

    const miterCap = d * 4;
    const joinPair = (sA, sB) => {
      const ref = sA.origCorner;
      if (sA.kind === "line" && sB.kind === "line") {
        const inter = lineIntersectionInf(sA.start, sA.end, sB.start, sB.end);
        if (inter && Math.hypot(inter[0] - sA.end[0], inter[1] - sA.end[1]) <= miterCap) {
          return [inter];
        }
        return [sA.end, sB.start];
      }
      if (sA.kind === "line" && sB.kind === "arc") {
        const hits = intersectLineCircle(sA.start, sA.end, sB, sB.r, { infinite: true });
        if (hits.length) {
          hits.sort((u, v) => Math.hypot(u[0] - ref[0], u[1] - ref[1]) - Math.hypot(v[0] - ref[0], v[1] - ref[1]));
          return [hits[0]];
        }
        return [sA.end, sB.start];
      }
      if (sA.kind === "arc" && sB.kind === "line") {
        const hits = intersectLineCircle(sB.start, sB.end, sA, sA.r, { infinite: true });
        if (hits.length) {
          hits.sort((u, v) => Math.hypot(u[0] - ref[0], u[1] - ref[1]) - Math.hypot(v[0] - ref[0], v[1] - ref[1]));
          return [hits[0]];
        }
        return [sA.end, sB.start];
      }
      if (sA.kind === "arc" && sB.kind === "arc") {
        const hits = intersectCircleCircle(sA, sA.r, sB, sB.r);
        if (hits.length) {
          hits.sort((u, v) => Math.hypot(u[0] - ref[0], u[1] - ref[1]) - Math.hypot(v[0] - ref[0], v[1] - ref[1]));
          return [hits[0]];
        }
        return [sA.end, sB.start];
      }
      return [sA.end, sB.start];
    };

    const newStarts = segs.map((s) => s.start);
    const newEnds = segs.map((s) => s.end);
    const extraBevelAfter = new Array(segs.length).fill(null);

    const joinCount = closed ? segs.length : segs.length - 1;
    for (let i = 0; i < joinCount; i++) {
      const nextI = (i + 1) % segs.length;
      const joined = joinPair(segs[i], segs[nextI]);
      if (joined.length === 1) {
        newEnds[i] = joined[0];
        newStarts[nextI] = joined[0];
      } else {
        newEnds[i] = joined[0];
        newStarts[nextI] = joined[1];
        extraBevelAfter[i] = joined[1];
      }
    }

    const outPts = [];
    for (let i = 0; i < segs.length; i++) {
      const s = segs[i];
      const sp = newStarts[i], ep = newEnds[i];
      if (s.kind === "arc") {
        const b = arcToBulge([s.cx, s.cy], sp, ep, s.ccw);
        outPts.push([sp[0], sp[1], b]);
      } else {
        outPts.push([sp[0], sp[1]]);
      }
      if (extraBevelAfter[i]) {
        outPts.push([newEnds[i][0], newEnds[i][1]]);
      }
    }
    if (!closed) {
      outPts.push([newEnds[segs.length - 1][0], newEnds[segs.length - 1][1]]);
    }

    e.id = makeCadId("ent");
    if ("handle" in e) e.handle = null;
    e.pts = outPts;
    return e;
  }

  return null;
}

/**
 * AutoCAD TRIM: removes the segment piece clicked at `clickPt` up to nearest cutters.
 * Returns null if no cutters intersect the entity, else an array of surviving entities (0, 1, or 2+).
 */
export function trimEntity(entity, clickPt, cutters = [], opts = {}) {
  if (!entity || !clickPt) return null;
  const activeCutters = (cutters || []).filter((c) => c && c.id !== entity.id);
  if (!activeCutters.length) return null;

  if (entity.type === "LINE") {
    const a = [entity.x1, entity.y1], b = [entity.x2, entity.y2];
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const L2 = dx * dx + dy * dy;
    if (L2 < 1e-18) return null;

    const ts = [];
    for (const c of activeCutters) {
      for (const pt of entityIntersections(entity, c, opts)) {
        const t = ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / L2;
        if (t > 1e-7 && t < 1 - 1e-7) ts.push(t);
      }
    }
    if (!ts.length) return null;
    ts.sort((u, v) => u - v);
    const cuts = [0];
    for (const t of ts) {
      if (t - cuts[cuts.length - 1] > 1e-7) cuts.push(t);
    }
    if (1 - cuts[cuts.length - 1] > 1e-7) cuts.push(1);
    else cuts[cuts.length - 1] = 1;
    if (cuts.length < 3) return null;

    const tClick = Math.max(0, Math.min(1, ((clickPt[0] - a[0]) * dx + (clickPt[1] - a[1]) * dy) / L2));
    let dropIdx = 0;
    for (let i = 0; i < cuts.length - 1; i++) {
      if (tClick >= cuts[i] - 1e-9 && tClick <= cuts[i + 1] + 1e-9) {
        dropIdx = i;
        break;
      }
    }
    const surviving = [];
    if (dropIdx > 0) {
      const tEnd = cuts[dropIdx];
      const e1 = cloneEntity(entity);
      e1.x2 = a[0] + tEnd * dx;
      e1.y2 = a[1] + tEnd * dy;
      surviving.push(e1);
    }
    if (dropIdx < cuts.length - 2) {
      const tStart = cuts[dropIdx + 1];
      const e2 = cloneEntity(entity);
      e2.id = surviving.length ? makeCadId("ent") : entity.id;
      if (surviving.length && "handle" in e2) e2.handle = null;
      e2.x1 = a[0] + tStart * dx;
      e2.y1 = a[1] + tStart * dy;
      surviving.push(e2);
    }
    return surviving;
  }

  if (entity.type === "ARC") {
    const s = entity.startAngle ?? 0;
    const sweep = arcSweep(s, entity.endAngle ?? 0);
    const rels = [];
    for (const c of activeCutters) {
      for (const pt of entityIntersections(entity, c, opts)) {
        const rel = normAngle(Math.atan2(pt[1] - entity.cy, pt[0] - entity.cx) - s);
        if (rel > 1e-7 && rel < sweep - 1e-7) rels.push(rel);
      }
    }
    if (!rels.length) return null;
    rels.sort((u, v) => u - v);
    const cuts = [0];
    for (const r of rels) if (r - cuts[cuts.length - 1] > 1e-7) cuts.push(r);
    if (sweep - cuts[cuts.length - 1] > 1e-7) cuts.push(sweep);
    else cuts[cuts.length - 1] = sweep;
    if (cuts.length < 3) return null;

    const clickRel = normAngle(Math.atan2(clickPt[1] - entity.cy, clickPt[0] - entity.cx) - s);
    let dropIdx = 0;
    let bestDiff = Infinity;
    for (let i = 0; i < cuts.length - 1; i++) {
      const mid = (cuts[i] + cuts[i + 1]) * 0.5;
      const diff = Math.abs(clickRel - mid);
      if (clickRel >= cuts[i] && clickRel <= cuts[i + 1]) { dropIdx = i; break; }
      if (diff < bestDiff) { bestDiff = diff; dropIdx = i; }
    }
    const surviving = [];
    if (dropIdx > 0) {
      const a1 = cloneEntity(entity);
      a1.startAngle = s;
      a1.endAngle = normAngle(s + cuts[dropIdx]);
      surviving.push(a1);
    }
    if (dropIdx < cuts.length - 2) {
      const a2 = cloneEntity(entity);
      a2.id = surviving.length ? makeCadId("ent") : entity.id;
      if (surviving.length && "handle" in a2) a2.handle = null;
      a2.startAngle = normAngle(s + cuts[dropIdx + 1]);
      a2.endAngle = normAngle(s + sweep);
      surviving.push(a2);
    }
    return surviving;
  }

  if (entity.type === "CIRCLE") {
    const angles = [];
    for (const c of activeCutters) {
      for (const pt of entityIntersections(entity, c, opts)) {
        angles.push(normAngle(Math.atan2(pt[1] - entity.cy, pt[0] - entity.cx)));
      }
    }
    angles.sort((u, v) => u - v);
    const uniq = [];
    for (const a of angles) if (!uniq.length || a - uniq[uniq.length - 1] > 1e-7) uniq.push(a);
    if (uniq.length > 1 && TAU - uniq[uniq.length - 1] + uniq[0] < 1e-7) uniq.pop();
    if (uniq.length < 2) return null;

    const clickA = normAngle(Math.atan2(clickPt[1] - entity.cy, clickPt[0] - entity.cx));
    let dropIdx = uniq.length - 1;
    for (let i = 0; i < uniq.length - 1; i++) {
      if (clickA >= uniq[i] && clickA <= uniq[i + 1]) { dropIdx = i; break; }
    }
    const dropStart = uniq[dropIdx];
    const dropEnd = uniq[(dropIdx + 1) % uniq.length];
    return [{
      id: entity.id,
      handle: null,
      type: "ARC",
      layer: entity.layer,
      aci: entity.aci,
      color: entity.color,
      linetype: entity.linetype,
      lineweight_mm: entity.lineweight_mm,
      cx: entity.cx,
      cy: entity.cy,
      r: entity.r,
      startAngle: dropEnd,
      endAngle: dropStart,
    }];
  }

  if (entity.type === "LWPOLYLINE") {
    // Decompose into segments, trim the clicked segment, and rejoin
    const parts = explodeEntity(entity);
    let bestI = -1, bestD = Infinity;
    for (let i = 0; i < parts.length; i++) {
      const p = parts[i];
      let d = Infinity;
      if (p.type === "LINE") d = closestPointOnSegment(clickPt, [p.x1, p.y1], [p.x2, p.y2]).dist;
      else if (p.type === "ARC") d = closestPointOnArc(clickPt, { ...p, full: false }).dist;
      if (d < bestD) { bestD = d; bestI = i; }
    }
    if (bestI < 0) return null;
    const trimmed = trimEntity(parts[bestI], clickPt, activeCutters, opts);
    if (!trimmed) return null;
    const combined = [...parts.slice(0, bestI), ...trimmed, ...parts.slice(bestI + 1)];
    if (!combined.length) return [];
    const joined = joinEntities(combined, 1e-5);
    if (joined.length) {
      joined[0].id = entity.id;
      joined[0].layer = entity.layer;
    }
    return joined;
  }

  return null;
}

/**
 * AutoCAD EXTEND: extends the end of `entity` nearest `clickPt` to the closest boundary edge.
 */
export function extendEntity(entity, clickPt, boundaries = [], opts = {}) {
  if (!entity || !clickPt) return null;
  const targets = (boundaries || []).filter((b) => b && b.id !== entity.id);
  if (!targets.length) return null;

  if (entity.type === "LINE") {
    const a = [entity.x1, entity.y1], b = [entity.x2, entity.y2];
    const d1 = Math.hypot(clickPt[0] - a[0], clickPt[1] - a[1]);
    const d2 = Math.hypot(clickPt[0] - b[0], clickPt[1] - b[1]);
    const moveEnd = d2 <= d1; // extend b past b, or a past a
    const origin = moveEnd ? a : b;
    const tip = moveEnd ? b : a;
    const dx = tip[0] - origin[0], dy = tip[1] - origin[1];
    const L2 = dx * dx + dy * dy;
    if (L2 < 1e-18) return null;

    let bestT = Infinity, bestPt = null;
    for (const bd of targets) {
      for (const prim of entityPrimitives(bd, opts.blocks, opts)) {
        if (prim.kind === "line") {
          const hit = intersectSegmentsParam(origin, tip, prim.a, prim.b, { infiniteA: true, infiniteB: false, eps: 1e-8 });
          if (hit && hit.t > 1 + 1e-6 && hit.t < bestT) {
            bestT = hit.t;
            bestPt = hit.pt;
          }
        } else if (prim.kind === "arc") {
          for (const h of intersectLineCircleParam(origin, tip, prim, prim.r, { infinite: true, eps: 1e-8 })) {
            if (h.t > 1 + 1e-6 && h.t < bestT && (prim.full || angleInArcSweep(h.angle, prim.startAngle, prim.endAngle, 1e-7))) {
              bestT = h.t;
              bestPt = h.pt;
            }
          }
        }
      }
    }
    if (!bestPt) return null;
    const out = cloneEntity(entity);
    if (moveEnd) { out.x2 = bestPt[0]; out.y2 = bestPt[1]; }
    else { out.x1 = bestPt[0]; out.y1 = bestPt[1]; }
    return out;
  }

  if (entity.type === "ARC") {
    const s = entity.startAngle ?? 0, e = entity.endAngle ?? 0;
    const sPt = [entity.cx + entity.r * Math.cos(s), entity.cy + entity.r * Math.sin(s)];
    const ePt = [entity.cx + entity.r * Math.cos(e), entity.cy + entity.r * Math.sin(e)];
    const extendEnd = Math.hypot(clickPt[0] - ePt[0], clickPt[1] - ePt[1]) <= Math.hypot(clickPt[0] - sPt[0], clickPt[1] - sPt[1]);
    const circleEntity = { type: "CIRCLE", cx: entity.cx, cy: entity.cy, r: entity.r };
    const sweep = arcSweep(s, e);
    let bestDelta = Infinity, bestAngle = null;
    for (const bd of targets) {
      for (const pt of entityIntersections(circleEntity, bd, opts)) {
        const ang = Math.atan2(pt[1] - entity.cy, pt[0] - entity.cx);
        if (extendEnd) {
          const delta = normAngle(ang - e);
          if (delta > 1e-6 && delta < TAU - sweep + 1e-6 && delta < bestDelta) {
            bestDelta = delta;
            bestAngle = normAngle(ang);
          }
        } else {
          const delta = normAngle(s - ang);
          if (delta > 1e-6 && delta < TAU - sweep + 1e-6 && delta < bestDelta) {
            bestDelta = delta;
            bestAngle = normAngle(ang);
          }
        }
      }
    }
    if (bestAngle == null) return null;
    const out = cloneEntity(entity);
    if (extendEnd) out.endAngle = bestAngle;
    else out.startAngle = bestAngle;
    return out;
  }

  if (entity.type === "LWPOLYLINE" && !entity.closed && (entity.pts?.length || 0) >= 2) {
    const pts = entity.pts;
    const first = pts[0], last = pts[pts.length - 1];
    const atEnd = Math.hypot(clickPt[0] - last[0], clickPt[1] - last[1]) <= Math.hypot(clickPt[0] - first[0], clickPt[1] - first[1]);
    const segLine = atEnd
      ? { id: entity.id, type: "LINE", x1: pts[pts.length - 2][0], y1: pts[pts.length - 2][1], x2: last[0], y2: last[1] }
      : { id: entity.id, type: "LINE", x1: first[0], y1: first[1], x2: pts[1][0], y2: pts[1][1] };
    const ext = extendEntity(segLine, clickPt, targets, opts);
    if (!ext) return null;
    const out = cloneEntity(entity);
    if (atEnd) out.pts[out.pts.length - 1] = [ext.x2, ext.y2];
    else out.pts[0] = [ext.x1, ext.y1, out.pts[0][2]];
    return out;
  }

  return null;
}

function chooseKeptLeg(line, inter, pickPt = null) {
  const a = [line.x1, line.y1], b = [line.x2, line.y2];
  if (pickPt) {
    // Keep the endpoint on the same side of `inter` as `pickPt` (or closer to pickPt)
    const da = Math.hypot(pickPt[0] - a[0], pickPt[1] - a[1]);
    const db = Math.hypot(pickPt[0] - b[0], pickPt[1] - b[1]);
    const keepPt = da <= db ? a : b;
    const farEnd = Math.hypot(a[0] - inter[0], a[1] - inter[1]) >= Math.hypot(b[0] - inter[0], b[1] - inter[1]) ? a : b;
    // If intersection lies between a and b, keep the side containing pickPt
    const dotPick = (keepPt[0] - inter[0]) * (pickPt[0] - inter[0]) + (keepPt[1] - inter[1]) * (pickPt[1] - inter[1]);
    const chosen = dotPick >= 0 ? keepPt : farEnd;
    const dx = chosen[0] - inter[0], dy = chosen[1] - inter[1];
    const len = Math.hypot(dx, dy) || 1;
    return { keptEnd: chosen, isStartKept: chosen === a, dir: [dx / len, dy / len] };
  }
  const da = Math.hypot(a[0] - inter[0], a[1] - inter[1]);
  const db = Math.hypot(b[0] - inter[0], b[1] - inter[1]);
  const chosen = da >= db ? a : b;
  const dx = chosen[0] - inter[0], dy = chosen[1] - inter[1];
  const len = Math.hypot(dx, dy) || 1;
  return { keptEnd: chosen, isStartKept: chosen === a, dir: [dx / len, dy / len] };
}

function trimLineLegToPoint(line, isStartKept, trimPt) {
  const out = cloneEntity(line);
  if (isStartKept) { out.x2 = trimPt[0]; out.y2 = trimPt[1]; }
  else { out.x1 = trimPt[0]; out.y1 = trimPt[1]; }
  return out;
}

export function filletEntities(e1, e2, radius = 0, opts = {}) {
  if (!e1 || !e2 || e1.type !== "LINE" || e2.type !== "LINE") return null;
  const inter = lineIntersectionInf([e1.x1, e1.y1], [e1.x2, e1.y2], [e2.x1, e2.y1], [e2.x2, e2.y2]);
  if (!inter) return null;

  const leg1 = chooseKeptLeg(e1, inter, opts.pick1);
  const leg2 = chooseKeptLeg(e2, inter, opts.pick2);

  if (!(radius > 1e-9)) {
    const l1 = trimLineLegToPoint(e1, leg1.isStartKept, inter);
    const l2 = trimLineLegToPoint(e2, leg2.isStartKept, inter);
    return { entities: [l1, l2], arc: null, corner: inter };
  }

  const dot = Math.max(-1, Math.min(1, leg1.dir[0] * leg2.dir[0] + leg1.dir[1] * leg2.dir[1]));
  const alpha = Math.acos(dot);
  if (alpha < 1e-6 || Math.abs(alpha - Math.PI) < 1e-6) return null;

  const tanDist = radius / Math.tan(alpha * 0.5);
  const T1 = [inter[0] + leg1.dir[0] * tanDist, inter[1] + leg1.dir[1] * tanDist];
  const T2 = [inter[0] + leg2.dir[0] * tanDist, inter[1] + leg2.dir[1] * tanDist];

  const bx = leg1.dir[0] + leg2.dir[0], by = leg1.dir[1] + leg2.dir[1];
  const bLen = Math.hypot(bx, by);
  if (bLen < 1e-12) return null;
  const distC = radius / Math.sin(alpha * 0.5);
  const C = [inter[0] + (bx / bLen) * distC, inter[1] + (by / bLen) * distC];

  const a1 = Math.atan2(T1[1] - C[1], T1[0] - C[0]);
  const a2 = Math.atan2(T2[1] - C[1], T2[0] - C[0]);
  const ccwSweep = normAngle(a2 - a1);
  const startAngle = ccwSweep <= Math.PI ? a1 : a2;
  const endAngle = ccwSweep <= Math.PI ? a2 : a1;

  const l1 = trimLineLegToPoint(e1, leg1.isStartKept, T1);
  const l2 = trimLineLegToPoint(e2, leg2.isStartKept, T2);
  const arc = {
    id: makeCadId("arc"),
    type: "ARC",
    layer: e1.layer || "0",
    aci: e1.aci ?? 256,
    color: e1.color ?? null,
    linetype: e1.linetype ?? "CONTINUOUS",
    lineweight_mm: e1.lineweight_mm ?? 0.25,
    cx: C[0],
    cy: C[1],
    r: radius,
    startAngle: normAngle(startAngle),
    endAngle: normAngle(endAngle),
  };
  return { entities: [l1, arc, l2], arc, corner: inter, tangent1: T1, tangent2: T2, center: C };
}

export function chamferEntities(e1, e2, d1 = 0, d2 = d1, opts = {}) {
  if (!e1 || !e2 || e1.type !== "LINE" || e2.type !== "LINE") return null;
  const inter = lineIntersectionInf([e1.x1, e1.y1], [e1.x2, e1.y2], [e2.x1, e2.y1], [e2.x2, e2.y2]);
  if (!inter) return null;

  const leg1 = chooseKeptLeg(e1, inter, opts.pick1);
  const leg2 = chooseKeptLeg(e2, inter, opts.pick2);
  const dist1 = Math.max(0, Number(d1) || 0);
  const dist2 = Math.max(0, Number(d2) || 0);

  const T1 = [inter[0] + leg1.dir[0] * dist1, inter[1] + leg1.dir[1] * dist1];
  const T2 = [inter[0] + leg2.dir[0] * dist2, inter[1] + leg2.dir[1] * dist2];
  const l1 = trimLineLegToPoint(e1, leg1.isStartKept, T1);
  const l2 = trimLineLegToPoint(e2, leg2.isStartKept, T2);

  if (dist1 < 1e-9 && dist2 < 1e-9) {
    return { entities: [l1, l2], chamferLine: null, corner: inter };
  }
  const bevel = {
    id: makeCadId("line"),
    type: "LINE",
    layer: e1.layer || "0",
    aci: e1.aci ?? 256,
    color: e1.color ?? null,
    linetype: e1.linetype ?? "CONTINUOUS",
    lineweight_mm: e1.lineweight_mm ?? 0.25,
    x1: T1[0],
    y1: T1[1],
    x2: T2[0],
    y2: T2[1],
  };
  return { entities: [l1, bevel, l2], chamferLine: bevel, corner: inter };
}

export function stretchEntities(entities, crossingBox, delta) {
  const box = Array.isArray(crossingBox)
    ? { minX: Math.min(crossingBox[0], crossingBox[2]), minY: Math.min(crossingBox[1], crossingBox[3]), maxX: Math.max(crossingBox[0], crossingBox[2]), maxY: Math.max(crossingBox[1], crossingBox[3]) }
    : { minX: Math.min(crossingBox.minX, crossingBox.maxX), minY: Math.min(crossingBox.minY, crossingBox.maxY), maxX: Math.max(crossingBox.minX, crossingBox.maxX), maxY: Math.max(crossingBox.minY, crossingBox.maxY) };
  const dx = Array.isArray(delta) ? delta[0] : (delta?.dx ?? 0);
  const dy = Array.isArray(delta) ? delta[1] : (delta?.dy ?? 0);
  const inside = (x, y) => x >= box.minX - 1e-9 && x <= box.maxX + 1e-9 && y >= box.minY - 1e-9 && y <= box.maxY + 1e-9;

  return (entities || []).map((entity) => {
    const e = cloneEntity(entity);
    switch (e.type) {
      case "LINE":
        if (inside(e.x1, e.y1)) { e.x1 += dx; e.y1 += dy; }
        if (inside(e.x2, e.y2)) { e.x2 += dx; e.y2 += dy; }
        return e;
      case "LWPOLYLINE":
        e.pts = (e.pts || []).map((p) => (inside(p[0], p[1]) ? (p.length > 2 && p[2] != null ? [p[0] + dx, p[1] + dy, p[2]] : [p[0] + dx, p[1] + dy]) : [...p]));
        if (Array.isArray(e.holes)) {
          e.holes = e.holes.map((h) => h.map((p) => (inside(p[0], p[1]) ? (p.length > 2 && p[2] != null ? [p[0] + dx, p[1] + dy, p[2]] : [p[0] + dx, p[1] + dy]) : [...p])));
        }
        return e;
      case "SPLINE":
        if (Array.isArray(e.controlPts)) {
          e.controlPts = e.controlPts.map((p) => (inside(p[0], p[1]) ? [p[0] + dx, p[1] + dy] : [...p]));
          e.sampled = sampleSpline({ ...e, sampled: null }, { forceResample: true });
        } else if (Array.isArray(e.sampled)) {
          e.sampled = e.sampled.map((p) => (inside(p[0], p[1]) ? [p[0] + dx, p[1] + dy] : [...p]));
        }
        return e;
      case "HATCH":
        e.loops = (e.loops || []).map((lp) => lp.map((p) => (inside(p[0], p[1]) ? (p.length > 2 && p[2] != null ? [p[0] + dx, p[1] + dy, p[2]] : [p[0] + dx, p[1] + dy]) : [...p])));
        return e;
      case "WALL":
        e.pts = (e.pts || []).map((p) => (inside(p[0], p[1]) ? [p[0] + dx, p[1] + dy] : [...p]));
        return e;
      case "DIMENSION": {
        let pMoved = false;
        if (e.p1 && inside(e.p1[0], e.p1[1])) { e.p1 = [e.p1[0] + dx, e.p1[1] + dy]; pMoved = true; }
        if (e.p2 && inside(e.p2[0], e.p2[1])) { e.p2 = [e.p2[0] + dx, e.p2[1] + dy]; pMoved = true; }
        if (e.defPt && inside(e.defPt[0], e.defPt[1])) e.defPt = [e.defPt[0] + dx, e.defPt[1] + dy];
        if (e.textPos && inside(e.textPos[0], e.textPos[1])) e.textPos = [e.textPos[0] + dx, e.textPos[1] + dy];
        if (pMoved && e.p1 && e.p2 && e.dimType !== "angular") {
          e.measured = Math.hypot(e.p2[0] - e.p1[0], e.p2[1] - e.p1[1]);
        }
        return e;
      }
      case "CIRCLE":
      case "ARC":
      case "ELLIPSE":
        return inside(e.cx, e.cy) ? moveEntity(e, dx, dy) : e;
      case "TEXT":
      case "MTEXT":
      case "INSERT":
        return inside(e.x, e.y) ? moveEntity(e, dx, dy) : e;
      default:
        return e;
    }
  });
}

export function explodeEntity(entity, blocks = {}) {
  if (!entity) return [];
  const baseProps = {
    layer: entity.layer || "0",
    aci: entity.aci ?? 256,
    color: entity.color ?? null,
    linetype: entity.linetype ?? "CONTINUOUS",
    lineweight_mm: entity.lineweight_mm ?? 0.25,
  };
  if (entity.type === "INSERT") {
    return expandInsert(entity, blocks).map((c) => ({ ...c, id: makeCadId("ent"), handle: null }));
  }
  if (entity.type === "LWPOLYLINE") {
    const pts = entity.pts || [];
    const count = entity.closed ? pts.length : Math.max(0, pts.length - 1);
    const out = [];
    for (let i = 0; i < count; i++) {
      const p1 = pts[i], p2 = pts[(i + 1) % pts.length];
      const arc = bulgeToArc(p1, p2, p1[2]);
      if (arc) {
        out.push({
          ...baseProps,
          id: makeCadId("arc"),
          type: "ARC",
          cx: arc.cx,
          cy: arc.cy,
          r: arc.r,
          startAngle: normAngle(arc.ccw ? arc.startAngle : arc.endAngle),
          endAngle: normAngle(arc.ccw ? arc.endAngle : arc.startAngle),
        });
      } else {
        out.push({
          ...baseProps,
          id: makeCadId("line"),
          type: "LINE",
          x1: p1[0],
          y1: p1[1],
          x2: p2[0],
          y2: p2[1],
        });
      }
    }
    return out;
  }
  if (entity.type === "WALL") {
    const out = [];
    for (const poly of wallToPolygons(entity)) {
      for (let i = 0; i < poly.length; i++) {
        const a = poly[i], b = poly[(i + 1) % poly.length];
        out.push({ ...baseProps, id: makeCadId("line"), type: "LINE", x1: a[0], y1: a[1], x2: b[0], y2: b[1] });
      }
    }
    return out;
  }
  if (entity.type === "HATCH") {
    const out = [];
    for (const loop of entity.loops || []) {
      out.push(...explodeEntity({ ...baseProps, type: "LWPOLYLINE", pts: loop, closed: true }, blocks));
    }
    return out;
  }
  if (entity.type === "DIMENSION" && entity.p1 && entity.p2) {
    const defPt = entity.defPt || entity.p2;
    const dx = entity.p2[0] - entity.p1[0], dy = entity.p2[1] - entity.p1[1];
    const len = Math.hypot(dx, dy) || 1;
    const nx = -dy / len, ny = dx / len;
    const off = (defPt[0] - entity.p1[0]) * nx + (defPt[1] - entity.p1[1]) * ny;
    const d1 = [entity.p1[0] + nx * off, entity.p1[1] + ny * off];
    const d2 = [entity.p2[0] + nx * off, entity.p2[1] + ny * off];
    return [
      { ...baseProps, id: makeCadId("line"), type: "LINE", x1: entity.p1[0], y1: entity.p1[1], x2: d1[0], y2: d1[1] },
      { ...baseProps, id: makeCadId("line"), type: "LINE", x1: entity.p2[0], y1: entity.p2[1], x2: d2[0], y2: d2[1] },
      { ...baseProps, id: makeCadId("line"), type: "LINE", x1: d1[0], y1: d1[1], x2: d2[0], y2: d2[1] },
      {
        ...baseProps,
        id: makeCadId("text"),
        type: "TEXT",
        x: entity.textPos?.[0] ?? (d1[0] + d2[0]) * 0.5,
        y: entity.textPos?.[1] ?? (d1[1] + d2[1]) * 0.5,
        text: entity.textOverride || String(entity.measured ?? len.toFixed(2)),
        height: Math.max(len * 0.04, 1),
        rotation: 0,
      },
    ];
  }
  return [cloneEntity(entity)];
}

export function joinEntities(entities, tol = 1e-4) {
  if (!Array.isArray(entities) || !entities.length) return [];
  const passthrough = [];
  const chains = [];

  for (const ent of entities) {
    if (!ent) continue;
    if (ent.type === "LINE") {
      chains.push({ proto: ent, pts: [[ent.x1, ent.y1], [ent.x2, ent.y2]] });
    } else if (ent.type === "ARC") {
      const s = ent.startAngle ?? 0, e = ent.endAngle ?? 0;
      const p1 = [ent.cx + ent.r * Math.cos(s), ent.cy + ent.r * Math.sin(s)];
      const p2 = [ent.cx + ent.r * Math.cos(e), ent.cy + ent.r * Math.sin(e)];
      const b = arcToBulge([ent.cx, ent.cy], p1, p2, true);
      chains.push({ proto: ent, pts: [[p1[0], p1[1], b], [p2[0], p2[1]]] });
    } else if (ent.type === "LWPOLYLINE" && !ent.closed && (ent.pts?.length || 0) >= 2) {
      chains.push({ proto: ent, pts: ent.pts.map((p) => [...p]) });
    } else {
      passthrough.push(cloneEntity(ent));
    }
  }

  const reverseChain = (pts) => {
    const out = [];
    for (let i = pts.length - 1; i >= 0; i--) {
      const p = pts[i];
      const prevBulge = i > 0 ? pts[i - 1][2] : undefined;
      if (prevBulge && Math.abs(prevBulge) > 1e-12) {
        out.push([p[0], p[1], -prevBulge]);
      } else {
        out.push([p[0], p[1]]);
      }
    }
    return out;
  };

  const near = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]) <= tol;
  const used = new Array(chains.length).fill(false);
  const out = [];

  for (let i = 0; i < chains.length; i++) {
    if (used[i]) continue;
    used[i] = true;
    let pts = chains[i].pts.map((p) => [...p]);
    const proto = chains[i].proto;
    let grew = true;
    while (grew) {
      grew = false;
      const head = pts[0], tail = pts[pts.length - 1];
      for (let j = 0; j < chains.length; j++) {
        if (used[j]) continue;
        const cand = chains[j].pts;
        const cHead = cand[0], cTail = cand[cand.length - 1];
        if (near(tail, cHead)) {
          if (cand[0][2] != null) pts[pts.length - 1] = [pts[pts.length - 1][0], pts[pts.length - 1][1], cand[0][2]];
          pts = pts.concat(cand.slice(1).map((p) => [...p]));
          used[j] = true; grew = true; break;
        } else if (near(tail, cTail)) {
          const rev = reverseChain(cand);
          if (rev[0][2] != null) pts[pts.length - 1] = [pts[pts.length - 1][0], pts[pts.length - 1][1], rev[0][2]];
          pts = pts.concat(rev.slice(1));
          used[j] = true; grew = true; break;
        } else if (near(head, cTail)) {
          const pre = cand.slice(0, -1).map((p) => [...p]);
          if (cand[cand.length - 1][2] != null) pre.push([pts[0][0], pts[0][1], cand[cand.length - 1][2]]);
          pts = pre.concat(pts);
          used[j] = true; grew = true; break;
        } else if (near(head, cHead)) {
          const rev = reverseChain(cand);
          pts = rev.slice(0, -1).concat(pts);
          used[j] = true; grew = true; break;
        }
      }
    }

    let closed = false;
    if (pts.length >= 3 && near(pts[0], pts[pts.length - 1])) {
      closed = true;
      pts.pop();
    }
    out.push({
      id: proto.id || makeCadId("poly"),
      type: "LWPOLYLINE",
      layer: proto.layer || "0",
      aci: proto.aci ?? 256,
      color: proto.color ?? null,
      linetype: proto.linetype ?? "CONTINUOUS",
      lineweight_mm: proto.lineweight_mm ?? 0.25,
      pts,
      closed,
    });
  }

  return [...out, ...passthrough];
}

// ---------------------------------------------------------------------------
// Interactive Grip Editing
// ---------------------------------------------------------------------------

export function getEntityGrips(entity) {
  if (!entity) return [];
  switch (entity.type) {
    case "LINE":
      return [
        { idx: 0, x: entity.x1, y: entity.y1, kind: "endpoint" },
        { idx: 1, x: (entity.x1 + entity.x2) * 0.5, y: (entity.y1 + entity.y2) * 0.5, kind: "midpoint" },
        { idx: 2, x: entity.x2, y: entity.y2, kind: "endpoint" },
      ];
    case "LWPOLYLINE": {
      const grips = [];
      const pts = entity.pts || [];
      const n = pts.length;
      const segs = entity.closed ? n : Math.max(0, n - 1);
      for (let i = 0; i < n; i++) {
        grips.push({ idx: grips.length, x: pts[i][0], y: pts[i][1], kind: "vertex", vertIdx: i });
        if (i < segs) {
          const p1 = pts[i], p2 = pts[(i + 1) % n];
          const arc = bulgeToArc(p1, p2, p1[2]);
          let mx, my;
          if (arc) {
            const midA = arc.startAngle + arc.theta * 0.5;
            mx = arc.cx + arc.r * Math.cos(midA);
            my = arc.cy + arc.r * Math.sin(midA);
          } else {
            mx = (p1[0] + p2[0]) * 0.5;
            my = (p1[1] + p2[1]) * 0.5;
          }
          grips.push({ idx: grips.length, x: mx, y: my, kind: "midpoint", segIdx: i });
        }
      }
      return grips;
    }
    case "CIRCLE":
      return [
        { idx: 0, x: entity.cx, y: entity.cy, kind: "center" },
        { idx: 1, x: entity.cx + entity.r, y: entity.cy, kind: "quadrant" },
        { idx: 2, x: entity.cx, y: entity.cy + entity.r, kind: "quadrant" },
        { idx: 3, x: entity.cx - entity.r, y: entity.cy, kind: "quadrant" },
        { idx: 4, x: entity.cx, y: entity.cy - entity.r, kind: "quadrant" },
      ];
    case "ARC": {
      const s = entity.startAngle ?? 0, e = entity.endAngle ?? 0;
      const mid = s + arcSweep(s, e) * 0.5;
      return [
        { idx: 0, x: entity.cx, y: entity.cy, kind: "center" },
        { idx: 1, x: entity.cx + entity.r * Math.cos(s), y: entity.cy + entity.r * Math.sin(s), kind: "endpoint" },
        { idx: 2, x: entity.cx + entity.r * Math.cos(mid), y: entity.cy + entity.r * Math.sin(mid), kind: "midpoint" },
        { idx: 3, x: entity.cx + entity.r * Math.cos(e), y: entity.cy + entity.r * Math.sin(e), kind: "endpoint" },
      ];
    }
    case "ELLIPSE": {
      const [majX, majY] = [entity.cx + (entity.mx || 0), entity.cy + (entity.my || 0)];
      const [minX, minY] = ellipsePointAt(entity, Math.PI * 0.5);
      return [
        { idx: 0, x: entity.cx, y: entity.cy, kind: "center" },
        { idx: 1, x: majX, y: majY, kind: "quadrant" },
        { idx: 2, x: minX, y: minY, kind: "quadrant" },
      ];
    }
    case "SPLINE":
      return (entity.controlPts || []).map((p, idx) => ({ idx, x: p[0], y: p[1], kind: "control" }));
    case "WALL":
      return (entity.pts || []).map((p, idx) => ({ idx, x: p[0], y: p[1], kind: "vertex" }));
    case "TEXT":
    case "MTEXT":
    case "INSERT":
      return [{ idx: 0, x: entity.x, y: entity.y, kind: "center" }];
    case "DIMENSION":
      return [
        entity.p1 && { idx: 0, x: entity.p1[0], y: entity.p1[1], kind: "endpoint" },
        entity.p2 && { idx: 1, x: entity.p2[0], y: entity.p2[1], kind: "endpoint" },
        entity.defPt && { idx: 2, x: entity.defPt[0], y: entity.defPt[1], kind: "control" },
        entity.textPos && { idx: 3, x: entity.textPos[0], y: entity.textPos[1], kind: "text" },
      ].filter(Boolean);
    case "HATCH": {
      const grips = [];
      for (let li = 0; li < (entity.loops || []).length; li++) {
        for (let vi = 0; vi < entity.loops[li].length; vi++) {
          const p = entity.loops[li][vi];
          grips.push({ idx: grips.length, x: p[0], y: p[1], kind: "vertex", loopIdx: li, vertIdx: vi });
        }
      }
      return grips;
    }
    default:
      return [];
  }
}

function circleThrough3Pts(a, m, b) {
  const [ax, ay] = a, [mx, my] = m, [bx, by] = b;
  const d = 2 * (ax * (my - by) + mx * (by - ay) + bx * (ay - my));
  if (!Number.isFinite(d) || Math.abs(d) < 1e-12) return null;
  const a2 = ax * ax + ay * ay, m2 = mx * mx + my * my, b2 = bx * bx + by * by;
  const cx = (a2 * (my - by) + m2 * (by - ay) + b2 * (ay - my)) / d;
  const cy = (a2 * (bx - mx) + m2 * (ax - bx) + b2 * (mx - ax)) / d;
  const r = Math.hypot(ax - cx, ay - cy);
  if (!Number.isFinite(r) || r > 1e9) return null;
  const a0 = Math.atan2(ay - cy, ax - cx);
  const a1 = Math.atan2(by - cy, bx - cx);
  const am = Math.atan2(my - cy, mx - cx);
  const fwd = normAngle(a1 - a0);
  const fwdM = normAngle(am - a0);
  const ccw = fwdM <= fwd;
  return { cx, cy, r, startAngle: ccw ? a0 : a1, endAngle: ccw ? a1 : a0, ccw };
}

export function applyGripDrag(entity, gripIdx, newWorldPt) {
  if (!entity || !newWorldPt) return cloneEntity(entity);
  const nx = newWorldPt[0], ny = newWorldPt[1];
  const e = cloneEntity(entity);
  const grips = getEntityGrips(entity);
  const grip = grips.find((g) => g.idx === gripIdx) ?? grips[gripIdx];
  if (!grip) return e;

  switch (e.type) {
    case "LINE":
      if (gripIdx === 0) { e.x1 = nx; e.y1 = ny; }
      else if (gripIdx === 2) { e.x2 = nx; e.y2 = ny; }
      else if (gripIdx === 1) {
        const dx = nx - grip.x, dy = ny - grip.y;
        e.x1 += dx; e.y1 += dy; e.x2 += dx; e.y2 += dy;
      }
      return e;
    case "LWPOLYLINE":
      if (grip.kind === "vertex") {
        const old = e.pts[grip.vertIdx];
        e.pts[grip.vertIdx] = old.length > 2 && old[2] != null ? [nx, ny, old[2]] : [nx, ny];
      } else if (grip.kind === "midpoint") {
        const i1 = grip.segIdx;
        const i2 = (i1 + 1) % e.pts.length;
        const p1 = e.pts[i1], p2 = e.pts[i2];
        if (p1[2] && Math.abs(p1[2]) > 1e-12) {
          const c = circleThrough3Pts(p1, [nx, ny], p2);
          e.pts[i1] = c ? [p1[0], p1[1], arcToBulge([c.cx, c.cy], p1, p2, c.ccw)] : [p1[0], p1[1]];
        } else {
          const dx = nx - grip.x, dy = ny - grip.y;
          e.pts[i1] = p1.length > 2 ? [p1[0] + dx, p1[1] + dy, p1[2]] : [p1[0] + dx, p1[1] + dy];
          e.pts[i2] = p2.length > 2 ? [p2[0] + dx, p2[1] + dy, p2[2]] : [p2[0] + dx, p2[1] + dy];
        }
      }
      return e;
    case "CIRCLE":
      if (gripIdx === 0) { e.cx = nx; e.cy = ny; }
      else e.r = Math.max(1e-6, Math.hypot(nx - e.cx, ny - e.cy));
      return e;
    case "ARC":
      if (gripIdx === 0) { e.cx = nx; e.cy = ny; }
      else if (gripIdx === 1) { e.startAngle = normAngle(Math.atan2(ny - e.cy, nx - e.cx)); }
      else if (gripIdx === 3) { e.endAngle = normAngle(Math.atan2(ny - e.cy, nx - e.cx)); }
      else if (gripIdx === 2) {
        const sPt = [e.cx + e.r * Math.cos(e.startAngle), e.cy + e.r * Math.sin(e.startAngle)];
        const ePt = [e.cx + e.r * Math.cos(e.endAngle), e.cy + e.r * Math.sin(e.endAngle)];
        const c = circleThrough3Pts(sPt, [nx, ny], ePt);
        if (c) {
          e.cx = c.cx; e.cy = c.cy; e.r = c.r;
          e.startAngle = normAngle(c.startAngle);
          e.endAngle = normAngle(c.endAngle);
        }
      }
      return e;
    case "ELLIPSE":
      if (gripIdx === 0) { e.cx = nx; e.cy = ny; }
      else if (gripIdx === 1) { e.mx = nx - e.cx; e.my = ny - e.cy; }
      else if (gripIdx === 2) {
        const maj = Math.hypot(e.mx || 0, e.my || 0) || 1;
        const minLen = Math.max(1e-6, Math.hypot(nx - e.cx, ny - e.cy));
        e.ratio = Math.max(1e-4, Math.min(1, minLen / maj));
      }
      return e;
    case "SPLINE":
      if (e.controlPts?.[gripIdx]) {
        e.controlPts[gripIdx] = [nx, ny];
        e.sampled = sampleSpline({ ...e, sampled: null }, { forceResample: true });
      }
      return e;
    case "WALL":
      if (e.pts?.[gripIdx]) e.pts[gripIdx] = [nx, ny];
      return e;
    case "TEXT":
    case "MTEXT":
    case "INSERT":
      e.x = nx; e.y = ny;
      return e;
    case "DIMENSION":
      if (gripIdx === 0 && e.p1) e.p1 = [nx, ny];
      else if (gripIdx === 1 && e.p2) e.p2 = [nx, ny];
      else if (gripIdx === 2 && e.defPt) e.defPt = [nx, ny];
      else if (gripIdx === 3 && e.textPos) e.textPos = [nx, ny];
      if (e.p1 && e.p2) e.measured = Math.hypot(e.p2[0] - e.p1[0], e.p2[1] - e.p1[1]);
      return e;
    case "HATCH":
      if (grip.loopIdx != null && e.loops?.[grip.loopIdx]?.[grip.vertIdx]) {
        const old = e.loops[grip.loopIdx][grip.vertIdx];
        e.loops[grip.loopIdx][grip.vertIdx] = old.length > 2 ? [nx, ny, old[2]] : [nx, ny];
      }
      return e;
    default:
      return e;
  }
}

// ---------------------------------------------------------------------------
// Topological Enclosed Room Finder (DCEL Planar Arrangement)
// ---------------------------------------------------------------------------

function simplifyCollinearRing(ring, tol = 1e-9) {
  if (!Array.isArray(ring) || ring.length < 3) return ring || [];
  let pts = ring.slice();
  let changed = true;
  while (changed && pts.length >= 3) {
    changed = false;
    const next = [];
    for (let i = 0; i < pts.length; i++) {
      const prev = pts[(i - 1 + pts.length) % pts.length];
      const cur = pts[i];
      const nxt = pts[(i + 1) % pts.length];
      const dx1 = cur[0] - prev[0], dy1 = cur[1] - prev[1];
      const dx2 = nxt[0] - cur[0], dy2 = nxt[1] - cur[1];
      const l1 = Math.hypot(dx1, dy1), l2 = Math.hypot(dx2, dy2);
      if (l1 < tol || l2 < tol) { changed = true; continue; }
      const cross = Math.abs(dx1 * dy2 - dy1 * dx2) / (l1 * l2);
      const dot = dx1 * dx2 + dy1 * dy2;
      if (cross < 1e-7 && dot > 0) { changed = true; continue; }
      next.push(cur);
    }
    pts = next;
  }
  return pts;
}

/**
 * Find the minimal CCW topological face enclosing `worldPt` (plus any interior island holes).
 * Builds a planar arrangement from visible boundary geometry (LINE, LWPOLYLINE, ARC, CIRCLE, WALL, INSERT),
 * bridges micro-gaps up to `gapTol`, splits all crossing edges, prunes degree-1 stubs, and walks DCEL half-edges.
 */
export function findEnclosedRoom(entities, worldPt, opts = {}) {
  if (!Array.isArray(entities) || !worldPt) return null;
  const layerMap = buildLayerMap(opts.layerMap);
  const blocks = opts.blocks || null;
  const gapTol = Math.max(0, Number(opts.gapTol) || 0);
  const px = worldPt[0], py = worldPt[1];

  // 1. Collect boundary segments
  const rawSegs = [];
  const pushLine = (a, b) => {
    if (Math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-9) rawSegs.push([a[0], a[1], b[0], b[1]]);
  };
  const pushPolyPts = (pts, closed) => {
    if (!Array.isArray(pts) || pts.length < 2) return;
    for (let i = 0; i < pts.length - 1; i++) pushLine(pts[i], pts[i + 1]);
    if (closed && Math.hypot(pts[0][0] - pts[pts.length - 1][0], pts[0][1] - pts[pts.length - 1][1]) > 1e-9) {
      pushLine(pts[pts.length - 1], pts[0]);
    }
  };
  const addEnt = (ent) => {
    if (!ent || !isEntityVisible(ent, layerMap)) return;
    switch (ent.type) {
      case "LINE":
        pushLine([ent.x1, ent.y1], [ent.x2, ent.y2]);
        break;
      case "LWPOLYLINE":
        pushPolyPts(samplePolyline(ent.pts, ent.closed, { maxSegAngle: Math.PI / 24, repeatStart: false }), ent.closed);
        break;
      case "ARC":
        pushPolyPts(sampleArc(ent, { maxSegAngle: Math.PI / 24 }), false);
        break;
      case "CIRCLE":
        pushPolyPts(sampleCircle(ent, 48).slice(0, -1), true);
        break;
      case "ELLIPSE": {
        const { full } = ellipseParamSpan(ent);
        const pts = sampleEllipse(ent, { maxSegAngle: Math.PI / 24 });
        if (full && pts.length > 1) pts.pop();
        pushPolyPts(pts, full);
        break;
      }
      case "SPLINE": {
        const pts = sampleSpline(ent, { repeatStart: false });
        pushPolyPts(pts, Boolean(ent.closed));
        break;
      }
      case "WALL":
        for (const poly of wallToPolygons(ent)) pushPolyPts(poly, true);
        break;
      case "INSERT":
        if (blocks) for (const ch of expandInsert(ent, blocks)) addEnt(ch);
        break;
      default:
        break;
    }
  };

  for (const e of entities) addEnt(e);
  if (rawSegs.length < 3) return null;

  // 2. Micro-gap endpoint clustering & T-junction bridging when gapTol > 0
  let segs = rawSegs.map((s) => [[s[0], s[1]], [s[2], s[3]]]);
  if (gapTol > 0) {
    const endPts = [];
    for (let i = 0; i < segs.length; i++) {
      endPts.push({ segIdx: i, end: 0, p: segs[i][0] });
      endPts.push({ segIdx: i, end: 1, p: segs[i][1] });
    }
    const visited = new Uint8Array(endPts.length);
    for (let i = 0; i < endPts.length; i++) {
      if (visited[i]) continue;
      visited[i] = 1;
      const cluster = [endPts[i]];
      for (let j = i + 1; j < endPts.length; j++) {
        if (visited[j]) continue;
        if (Math.hypot(endPts[j].p[0] - endPts[i].p[0], endPts[j].p[1] - endPts[i].p[1]) <= gapTol) {
          visited[j] = 1;
          cluster.push(endPts[j]);
        }
      }
      if (cluster.length > 1) {
        const cx = cluster.reduce((s, c) => s + c.p[0], 0) / cluster.length;
        const cy = cluster.reduce((s, c) => s + c.p[1], 0) / cluster.length;
        for (const c of cluster) segs[c.segIdx][c.end] = [cx, cy];
      } else {
        // Check T-snap onto any other segment within gapTol
        const pt = cluster[0].p;
        let best = null, bestD = gapTol;
        for (let k = 0; k < segs.length; k++) {
          if (k === cluster[0].segIdx) continue;
          const cp = closestPointOnSegment(pt, segs[k][0], segs[k][1]);
          if (cp.dist <= bestD) { bestD = cp.dist; best = cp.pt; }
        }
        if (best) segs[cluster[0].segIdx][cluster[0].end] = best;
      }
    }
  }

  // 3. Split all crossing/touching segments via sweep-x
  const boxed = segs
    .filter(([a, b]) => Math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-8)
    .map(([a, b]) => ({
      a,
      b,
      minX: Math.min(a[0], b[0]),
      maxX: Math.max(a[0], b[0]),
      minY: Math.min(a[1], b[1]),
      maxY: Math.max(a[1], b[1]),
      ts: [0, 1],
    }))
    .sort((u, v) => u.minX - v.minX);

  const snapTol = Math.max(1e-6, gapTol * 0.05);
  for (let i = 0; i < boxed.length; i++) {
    const s1 = boxed[i];
    for (let j = i + 1; j < boxed.length; j++) {
      const s2 = boxed[j];
      if (s2.minX > s1.maxX + snapTol) break;
      if (s2.minY > s1.maxY + snapTol || s2.maxY < s1.minY - snapTol) continue;

      const hit = intersectSegmentsParam(s1.a, s1.b, s2.a, s2.b, { eps: 1e-7 });
      if (hit) {
        if (hit.t > 1e-7 && hit.t < 1 - 1e-7) s1.ts.push(hit.t);
        if (hit.u > 1e-7 && hit.u < 1 - 1e-7) s2.ts.push(hit.u);
      } else {
        // Collinear overlap endpoint splits
        const dx1 = s1.b[0] - s1.a[0], dy1 = s1.b[1] - s1.a[1];
        const l1 = Math.hypot(dx1, dy1);
        const dx2 = s2.b[0] - s2.a[0], dy2 = s2.b[1] - s2.a[1];
        const l2 = Math.hypot(dx2, dy2);
        const cross = Math.abs(dx1 * dy2 - dy1 * dx2);
        if (cross <= 1e-7 * l1 * l2) {
          const checkOn = (sA, sB, pt) => {
            const cp = closestPointOnSegment(pt, sA.a, sA.b);
            if (cp.dist <= snapTol && cp.t > 1e-6 && cp.t < 1 - 1e-6) sA.ts.push(cp.t);
          };
          checkOn(s1, s2, s2.a);
          checkOn(s1, s2, s2.b);
          checkOn(s2, s1, s1.a);
          checkOn(s2, s1, s1.b);
        }
      }
    }
  }

  // 4. Vertex welding & deduplicated undirected edge graph
  const gridCell = Math.max(1e-4, snapTol * 10);
  const buckets = new Map();
  const vertices = [];
  const getVert = (x, y) => {
    const gx = Math.round(x / gridCell), gy = Math.round(y / gridCell);
    for (let ix = gx - 1; ix <= gx + 1; ix++) {
      for (let iy = gy - 1; iy <= gy + 1; iy++) {
        const arr = buckets.get(`${ix},${iy}`);
        if (!arr) continue;
        for (const vid of arr) {
          if (Math.hypot(vertices[vid][0] - x, vertices[vid][1] - y) <= snapTol) return vid;
        }
      }
    }
    const id = vertices.length;
    vertices.push([x, y]);
    const k = `${gx},${gy}`;
    if (!buckets.has(k)) buckets.set(k, []);
    buckets.get(k).push(id);
    return id;
  };

  const edgeSet = new Set();
  const edges = [];
  for (const s of boxed) {
    s.ts.sort((u, v) => u - v);
    const dx = s.b[0] - s.a[0], dy = s.b[1] - s.a[1];
    let prevT = 0;
    for (let k = 1; k < s.ts.length; k++) {
      if (s.ts[k] - prevT < 1e-7) continue;
      const u = getVert(s.a[0] + prevT * dx, s.a[1] + prevT * dy);
      const v = getVert(s.a[0] + s.ts[k] * dx, s.a[1] + s.ts[k] * dy);
      prevT = s.ts[k];
      if (u === v) continue;
      const eKey = u < v ? `${u}:${v}` : `${v}:${u}`;
      if (!edgeSet.has(eKey)) {
        edgeSet.add(eKey);
        edges.push([u, v]);
      }
    }
  }

  // 5. Iteratively prune degree-1 dangling stubs
  const adj = Array.from({ length: vertices.length }, () => []);
  const activeEdge = new Uint8Array(edges.length).fill(1);
  const deg = new Int32Array(vertices.length);
  for (let ei = 0; ei < edges.length; ei++) {
    const [u, v] = edges[ei];
    adj[u].push({ to: v, ei });
    adj[v].push({ to: u, ei });
    deg[u]++;
    deg[v]++;
  }
  const queue = [];
  for (let v = 0; v < vertices.length; v++) if (deg[v] === 1) queue.push(v);
  while (queue.length) {
    const v = queue.pop();
    if (deg[v] !== 1) continue;
    for (const link of adj[v]) {
      if (!activeEdge[link.ei]) continue;
      activeEdge[link.ei] = 0;
      deg[v]--;
      deg[link.to]--;
      if (deg[link.to] === 1) queue.push(link.to);
    }
  }

  // 6. Build DCEL half-edges sorted CCW around each vertex
  const halfEdges = [];
  const outByVert = Array.from({ length: vertices.length }, () => []);
  for (let ei = 0; ei < edges.length; ei++) {
    if (!activeEdge[ei]) continue;
    const [u, v] = edges[ei];
    const h0 = halfEdges.length;
    const h1 = h0 + 1;
    halfEdges.push({
      u,
      v,
      twin: h1,
      angle: Math.atan2(vertices[v][1] - vertices[u][1], vertices[v][0] - vertices[u][0]),
      visited: false,
    });
    halfEdges.push({
      u: v,
      v: u,
      twin: h0,
      angle: Math.atan2(vertices[u][1] - vertices[v][1], vertices[u][0] - vertices[v][0]),
      visited: false,
    });
    outByVert[u].push(h0);
    outByVert[v].push(h1);
  }
  if (!halfEdges.length) return null;

  const nextMap = new Int32Array(halfEdges.length);
  for (let v = 0; v < vertices.length; v++) {
    const list = outByVert[v];
    if (!list.length) continue;
    list.sort((a, b) => halfEdges[a].angle - halfEdges[b].angle);
    const pos = new Map();
    list.forEach((heIdx, idx) => pos.set(heIdx, idx));
    for (const heIdx of list) {
      // Half-edge arriving at v has twin = heIdx (departing v toward incoming u).
      // Keep interior face to the LEFT -> pick outgoing half-edge immediately before twin in CCW order.
      const arrHe = halfEdges[heIdx].twin;
      const idx = pos.get(heIdx);
      const nextIdx = list[(idx - 1 + list.length) % list.length];
      nextMap[arrHe] = nextIdx;
    }
  }

  // 7. Extract all planar faces
  const faces = [];
  for (let i = 0; i < halfEdges.length; i++) {
    if (halfEdges[i].visited) continue;
    const ringV = [];
    let cur = i;
    let guard = 0;
    while (!halfEdges[cur].visited && guard < halfEdges.length + 2) {
      halfEdges[cur].visited = true;
      ringV.push(halfEdges[cur].u);
      cur = nextMap[cur];
      guard++;
    }
    if (cur !== i || ringV.length < 3) continue;
    const ringPts = ringV.map((vid) => vertices[vid]);
    const signedArea = polygonSignedArea(ringPts);
    if (Math.abs(signedArea) < 1e-8) continue;
    faces.push({ ringV: new Set(ringV), pts: ringPts, signedArea });
  }

  // 8. Pick smallest positive-area (CCW) face enclosing worldPt
  let bestOuter = null;
  for (const f of faces) {
    if (f.signedArea <= 0) continue;
    if (!pointInPolygon(px, py, f.pts)) continue;
    if (!bestOuter || f.signedArea < bestOuter.signedArea) {
      bestOuter = f;
    }
  }
  if (!bestOuter) return null;

  // 9. Detect disconnected interior island holes strictly inside bestOuter
  // Negative-area (CW) faces whose vertices lie strictly inside bestOuter and whose reversed CCW ring does NOT enclose worldPt
  const candidateHoles = [];
  for (const f of faces) {
    if (f.signedArea >= 0) continue;
    if (Math.abs(f.signedArea) >= bestOuter.signedArea - 1e-7) continue;
    // Exclude outer building boundary (which shares vertices or sits outside)
    const allInside = f.pts.every((p, idx) => {
      // Check vertex isn't on bestOuter and lies inside bestOuter
      return !bestOuter.pts.some((op) => Math.hypot(op[0] - p[0], op[1] - p[1]) <= snapTol * 2) &&
        pointInPolygon(p[0], p[1], bestOuter.pts);
    });
    if (!allInside) continue;
    const revPts = [...f.pts].reverse();
    if (pointInPolygon(px, py, revPts)) continue;
    candidateHoles.push({ pts: revPts, area: Math.abs(f.signedArea) });
  }

  // Keep only top-level holes (not nested inside a larger hole)
  candidateHoles.sort((a, b) => b.area - a.area);
  const holes = [];
  for (const h of candidateHoles) {
    const insideAnother = holes.some((parent) => pointInPolygon(h.pts[0][0], h.pts[0][1], parent));
    if (!insideAnother) {
      const cleanH = simplifyCollinearRing(h.pts);
      if (cleanH.length >= 3) holes.push(cleanH);
    }
  }

  const outer = simplifyCollinearRing(bestOuter.pts);
  if (outer.length < 3) return null;

  const ringPerim = (ring) => {
    let p = 0;
    for (let i = 0; i < ring.length; i++) {
      const a = ring[i], b = ring[(i + 1) % ring.length];
      p += Math.hypot(b[0] - a[0], b[1] - a[1]);
    }
    return p;
  };
  let area = Math.abs(polygonSignedArea(outer));
  let perimeter = ringPerim(outer);
  for (const h of holes) {
    area -= Math.abs(polygonSignedArea(h));
    perimeter += ringPerim(h);
  }
  return {
    outer,
    holes,
    area: Math.max(0, area),
    perimeter,
  };
}
