// Pure CAD spatial index (Flatbush R-tree), exact tight AABBs for all 12 entity types,
// hit testing, and AutoCAD Window (L->R) vs Crossing (R->L) marquee selection.

import Flatbush from "flatbush";
import { buildLayerMap, isEntityVisible } from "./coords.js";
import {
  angleInArcSweep,
  arcSweep,
  bulgeToArc,
  closestPointOnArc,
  closestPointOnSegment,
  ellipseParamSpan,
  ellipsePointAt,
  expandInsert,
  intersectLineCircleParam,
  intersectSegmentsParam,
  normAngle,
  pointInBulgeLoop,
  pointInPolygon,
  sampleEllipse,
  sampleSpline,
  wallToPolygons,
} from "./cadMath.js";

const TAU = Math.PI * 2;
const CARDINALS = [0, Math.PI * 0.5, Math.PI, Math.PI * 1.5];

function emptyBox() {
  return { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity };
}

function growPt(b, x, y) {
  if (!Number.isFinite(x) || !Number.isFinite(y)) return;
  if (x < b.minX) b.minX = x;
  if (x > b.maxX) b.maxX = x;
  if (y < b.minY) b.minY = y;
  if (y > b.maxY) b.maxY = y;
}

function growBox(b, other) {
  if (!other) return;
  growPt(b, other.minX, other.minY);
  growPt(b, other.maxX, other.maxY);
}

function finalizeBox(b) {
  return Number.isFinite(b.minX) ? b : null;
}

function growArc(b, cx, cy, r, startAngle, endAngle, full = false) {
  if (!(r >= 0) || !Number.isFinite(cx) || !Number.isFinite(cy)) return;
  if (full) {
    growPt(b, cx - r, cy - r);
    growPt(b, cx + r, cy + r);
    return;
  }
  growPt(b, cx + r * Math.cos(startAngle), cy + r * Math.sin(startAngle));
  growPt(b, cx + r * Math.cos(endAngle), cy + r * Math.sin(endAngle));
  for (const card of CARDINALS) {
    if (angleInArcSweep(card, startAngle, endAngle, 1e-9)) {
      growPt(b, cx + r * Math.cos(card), cy + r * Math.sin(card));
    }
  }
}

function growPolyline(b, pts, closed = false) {
  if (!Array.isArray(pts) || !pts.length) return;
  for (const p of pts) growPt(b, p[0], p[1]);
  const count = closed ? pts.length : Math.max(0, pts.length - 1);
  for (let i = 0; i < count; i++) {
    const p1 = pts[i], p2 = pts[(i + 1) % pts.length];
    const arc = bulgeToArc(p1, p2, p1[2]);
    if (arc) {
      const s = arc.ccw ? arc.startAngle : arc.endAngle;
      const e = arc.ccw ? arc.endAngle : arc.startAngle;
      growArc(b, arc.cx, arc.cy, arc.r, s, e, false);
    }
  }
}

/**
 * Exact tight axis-aligned bounding box { minX, minY, maxX, maxY } for any of the 12 CAD entity types.
 */
export function entityBBox(entity, blocks = null) {
  if (!entity) return null;
  const b = emptyBox();
  switch (entity.type) {
    case "LINE":
      growPt(b, entity.x1, entity.y1);
      growPt(b, entity.x2, entity.y2);
      return finalizeBox(b);

    case "LWPOLYLINE":
      growPolyline(b, entity.pts, Boolean(entity.closed));
      for (const h of entity.holes || []) growPolyline(b, h, true);
      return finalizeBox(b);

    case "CIRCLE":
      growArc(b, entity.cx, entity.cy, entity.r, 0, TAU, true);
      return finalizeBox(b);

    case "ARC":
      growArc(b, entity.cx, entity.cy, entity.r, entity.startAngle ?? 0, entity.endAngle ?? 0, false);
      return finalizeBox(b);

    case "ELLIPSE": {
      const { start, span, full } = ellipseParamSpan(entity);
      const mx = entity.mx || 0, my = entity.my || 0;
      const ratio = Number.isFinite(entity.ratio) ? entity.ratio : 1;
      const vx = -my * ratio, vy = mx * ratio;
      const candidates = [start, start + span];
      // dx/dt = -mx sin(t) + vx cos(t) = 0 => tan(t) = vx / mx
      const tx0 = Math.atan2(vx, mx);
      // dy/dt = -my sin(t) + vy cos(t) = 0 => tan(t) = vy / my
      const ty0 = Math.atan2(vy, my);
      for (const base of [tx0, tx0 + Math.PI, ty0, ty0 + Math.PI]) {
        if (full) {
          candidates.push(base);
        } else {
          const rel = normAngle(base - start);
          if (rel <= span + 1e-9 || rel >= TAU - 1e-9) candidates.push(start + rel);
        }
      }
      for (const t of candidates) {
        const [x, y] = ellipsePointAt(entity, t);
        growPt(b, x, y);
      }
      return finalizeBox(b);
    }

    case "SPLINE": {
      const pts = Array.isArray(entity.sampled) && entity.sampled.length >= 2
        ? entity.sampled
        : sampleSpline(entity);
      for (const p of pts) growPt(b, p[0], p[1]);
      return finalizeBox(b);
    }

    case "HATCH":
      for (const loop of entity.loops || []) growPolyline(b, loop, true);
      return finalizeBox(b);

    case "TEXT":
    case "MTEXT": {
      const h = Math.max(1e-3, Math.abs(Number(entity.height) || 1));
      const textStr = String(entity.text || "");
      const lines = textStr.split(/\r?\n/);
      const maxChars = Math.max(1, ...lines.map((l) => l.length));
      const w = Math.max(h * 0.6, Number(entity.width) || maxChars * h * 0.65);
      const totalH = h * Math.max(1, lines.length * 1.35);
      const rad = ((entity.rotation || 0) * Math.PI) / 180;
      const cos = Math.cos(rad), sin = Math.sin(rad);
      const x0 = entity.x || 0, y0 = entity.y || 0;
      const corners = entity.type === "MTEXT"
        ? [[0, 0], [w, 0], [w, -totalH], [0, -totalH]]
        : [[0, 0], [w, 0], [w, totalH], [0, totalH]];
      for (const [lx, ly] of corners) {
        growPt(b, x0 + lx * cos - ly * sin, y0 + lx * sin + ly * cos);
      }
      return finalizeBox(b);
    }

    case "DIMENSION":
      if (entity.p1) growPt(b, entity.p1[0], entity.p1[1]);
      if (entity.p2) growPt(b, entity.p2[0], entity.p2[1]);
      if (entity.defPt) growPt(b, entity.defPt[0], entity.defPt[1]);
      if (entity.textPos) growPt(b, entity.textPos[0], entity.textPos[1]);
      return finalizeBox(b);

    case "WALL": {
      const polys = wallToPolygons(entity);
      if (polys.length) {
        for (const poly of polys) for (const p of poly) growPt(b, p[0], p[1]);
      } else {
        for (const p of entity.pts || []) growPt(b, p[0], p[1]);
      }
      return finalizeBox(b);
    }

    case "INSERT": {
      if (blocks) {
        for (const ch of expandInsert(entity, blocks)) growBox(b, entityBBox(ch, blocks));
      }
      if (!Number.isFinite(b.minX) && Number.isFinite(entity.x) && Number.isFinite(entity.y)) {
        growPt(b, entity.x, entity.y);
      }
      return finalizeBox(b);
    }

    default:
      return null;
  }
}

function normalizeBox(box) {
  if (Array.isArray(box)) {
    return {
      minX: Math.min(box[0], box[2]),
      minY: Math.min(box[1], box[3]),
      maxX: Math.max(box[0], box[2]),
      maxY: Math.max(box[1], box[3]),
    };
  }
  return {
    minX: Math.min(box.minX, box.maxX),
    minY: Math.min(box.minY, box.maxY),
    maxX: Math.max(box.minX, box.maxX),
    maxY: Math.max(box.minY, box.maxY),
  };
}

function pointInBox(x, y, box, eps = 1e-9) {
  return x >= box.minX - eps && x <= box.maxX + eps && y >= box.minY - eps && y <= box.maxY + eps;
}

function segmentIntersectsBox(a, b, box) {
  if (pointInBox(a[0], a[1], box) || pointInBox(b[0], b[1], box)) return true;
  if (Math.max(a[0], b[0]) < box.minX || Math.min(a[0], b[0]) > box.maxX ||
      Math.max(a[1], b[1]) < box.minY || Math.min(a[1], b[1]) > box.maxY) {
    return false;
  }
  const c00 = [box.minX, box.minY], c10 = [box.maxX, box.minY];
  const c11 = [box.maxX, box.maxY], c01 = [box.minX, box.maxY];
  return Boolean(
    intersectSegmentsParam(a, b, c00, c10) ||
    intersectSegmentsParam(a, b, c10, c11) ||
    intersectSegmentsParam(a, b, c11, c01) ||
    intersectSegmentsParam(a, b, c01, c00)
  );
}

function arcIntersectsBox(cx, cy, r, startAngle, endAngle, full, box) {
  if (!full) {
    const p1 = [cx + r * Math.cos(startAngle), cy + r * Math.sin(startAngle)];
    const p2 = [cx + r * Math.cos(endAngle), cy + r * Math.sin(endAngle)];
    if (pointInBox(p1[0], p1[1], box) || pointInBox(p2[0], p2[1], box)) return true;
    for (const card of CARDINALS) {
      if (angleInArcSweep(card, startAngle, endAngle, 1e-9)) {
        if (pointInBox(cx + r * Math.cos(card), cy + r * Math.sin(card), box)) return true;
      }
    }
  } else {
    // Circle center inside box or box inside circle -> if circle crosses any box edge or box inside circle
    if (pointInBox(cx, cy, box)) {
      const farX = Math.max(Math.abs(box.minX - cx), Math.abs(box.maxX - cx));
      const farY = Math.max(Math.abs(box.minY - cy), Math.abs(box.maxY - cy));
      if (Math.hypot(farX, farY) >= r - 1e-9) return true;
    }
  }
  const edges = [
    [[box.minX, box.minY], [box.maxX, box.minY]],
    [[box.maxX, box.minY], [box.maxX, box.maxY]],
    [[box.maxX, box.maxY], [box.minX, box.maxY]],
    [[box.minX, box.maxY], [box.minX, box.minY]],
  ];
  for (const [e1, e2] of edges) {
    for (const h of intersectLineCircleParam(e1, e2, [cx, cy], r)) {
      if (full || angleInArcSweep(h.angle, startAngle, endAngle, 1e-8)) return true;
    }
  }
  return false;
}

function polylineIntersectsBox(pts, closed, box) {
  if (!Array.isArray(pts) || !pts.length) return false;
  const count = closed ? pts.length : Math.max(0, pts.length - 1);
  for (let i = 0; i < count; i++) {
    const p1 = pts[i], p2 = pts[(i + 1) % pts.length];
    const arc = bulgeToArc(p1, p2, p1[2]);
    if (arc) {
      const s = arc.ccw ? arc.startAngle : arc.endAngle;
      const e = arc.ccw ? arc.endAngle : arc.startAngle;
      if (arcIntersectsBox(arc.cx, arc.cy, arc.r, s, e, false, box)) return true;
    } else if (segmentIntersectsBox(p1, p2, box)) {
      return true;
    }
  }
  return false;
}

export function entityIntersectsBox(entity, rawBox, blocks = null) {
  const box = normalizeBox(rawBox);
  const bb = entityBBox(entity, blocks);
  if (!bb) return false;
  if (bb.maxX < box.minX || bb.minX > box.maxX || bb.maxY < box.minY || bb.minY > box.maxY) return false;
  // Strictly inside => definitely intersects
  if (bb.minX >= box.minX && bb.maxX <= box.maxX && bb.minY >= box.minY && bb.maxY <= box.maxY) return true;

  switch (entity.type) {
    case "LINE":
      return segmentIntersectsBox([entity.x1, entity.y1], [entity.x2, entity.y2], box);
    case "LWPOLYLINE":
      return polylineIntersectsBox(entity.pts, Boolean(entity.closed), box);
    case "CIRCLE":
      return arcIntersectsBox(entity.cx, entity.cy, entity.r, 0, TAU, true, box);
    case "ARC":
      return arcIntersectsBox(entity.cx, entity.cy, entity.r, entity.startAngle ?? 0, entity.endAngle ?? 0, false, box);
    case "ELLIPSE": {
      const pts = sampleEllipse(entity);
      for (let i = 0; i < pts.length - 1; i++) {
        if (segmentIntersectsBox(pts[i], pts[i + 1], box)) return true;
      }
      return false;
    }
    case "SPLINE": {
      const pts = sampleSpline(entity);
      for (let i = 0; i < pts.length - 1; i++) {
        if (segmentIntersectsBox(pts[i], pts[i + 1], box)) return true;
      }
      return false;
    }
    case "HATCH": {
      for (const lp of entity.loops || []) {
        if (polylineIntersectsBox(lp, true, box)) return true;
      }
      const cx = (box.minX + box.maxX) * 0.5, cy = (box.minY + box.maxY) * 0.5;
      let insideCount = 0;
      for (const lp of entity.loops || []) {
        if (pointInBulgeLoop([cx, cy], lp)) insideCount++;
      }
      return insideCount % 2 === 1;
    }
    case "WALL": {
      for (const poly of wallToPolygons(entity)) {
        if (polylineIntersectsBox(poly, true, box)) return true;
        if (pointInPolygon((box.minX + box.maxX) * 0.5, (box.minY + box.maxY) * 0.5, poly)) return true;
      }
      return false;
    }
    case "INSERT":
      if (!blocks) return true;
      return expandInsert(entity, blocks).some((ch) => entityIntersectsBox(ch, box, blocks));
    case "TEXT":
    case "MTEXT":
    case "DIMENSION":
      return true;
    default:
      return true;
  }
}

function distToPolyline(pt, pts, closed) {
  if (!Array.isArray(pts) || !pts.length) return Infinity;
  if (pts.length === 1) return Math.hypot(pt[0] - pts[0][0], pt[1] - pts[0][1]);
  let best = Infinity;
  const count = closed ? pts.length : pts.length - 1;
  for (let i = 0; i < count; i++) {
    const p1 = pts[i], p2 = pts[(i + 1) % pts.length];
    const arc = bulgeToArc(p1, p2, p1[2]);
    let d;
    if (arc) {
      d = closestPointOnArc(pt, {
        cx: arc.cx,
        cy: arc.cy,
        r: arc.r,
        startAngle: arc.ccw ? arc.startAngle : arc.endAngle,
        endAngle: arc.ccw ? arc.endAngle : arc.startAngle,
        full: false,
      }).dist;
    } else {
      d = closestPointOnSegment(pt, p1, p2).dist;
    }
    if (d < best) best = d;
  }
  return best;
}

export function entityDistance(entity, worldPt, blocks = null) {
  if (!entity || !worldPt) return Infinity;
  const [wx, wy] = worldPt;
  switch (entity.type) {
    case "LINE":
      return closestPointOnSegment(worldPt, [entity.x1, entity.y1], [entity.x2, entity.y2]).dist;
    case "LWPOLYLINE":
      return distToPolyline(worldPt, entity.pts, Boolean(entity.closed));
    case "CIRCLE":
      return Math.abs(Math.hypot(wx - entity.cx, wy - entity.cy) - entity.r);
    case "ARC":
      return closestPointOnArc(worldPt, {
        cx: entity.cx,
        cy: entity.cy,
        r: entity.r,
        startAngle: entity.startAngle ?? 0,
        endAngle: entity.endAngle ?? 0,
        full: false,
      }).dist;
    case "ELLIPSE": {
      const pts = sampleEllipse(entity);
      return distToPolyline(worldPt, pts, false);
    }
    case "SPLINE": {
      const pts = sampleSpline(entity);
      return distToPolyline(worldPt, pts, Boolean(entity.closed));
    }
    case "HATCH": {
      let minD = Infinity;
      let depth = 0;
      for (const lp of entity.loops || []) {
        const d = distToPolyline(worldPt, lp, true);
        if (d < minD) minD = d;
        if (pointInBulgeLoop(worldPt, lp)) depth++;
      }
      return depth % 2 === 1 ? 0 : minD;
    }
    case "WALL": {
      let minD = Infinity;
      for (const poly of wallToPolygons(entity)) {
        if (pointInPolygon(wx, wy, poly)) return 0;
        const d = distToPolyline(worldPt, poly, true);
        if (d < minD) minD = d;
      }
      return minD;
    }
    case "TEXT":
    case "MTEXT": {
      const bb = entityBBox(entity, blocks);
      if (!bb) return Infinity;
      const dx = wx < bb.minX ? bb.minX - wx : wx > bb.maxX ? wx - bb.maxX : 0;
      const dy = wy < bb.minY ? bb.minY - wy : wy > bb.maxY ? wy - bb.maxY : 0;
      return Math.hypot(dx, dy);
    }
    case "DIMENSION": {
      let best = Infinity;
      if (entity.p1 && entity.p2) {
        const defPt = entity.defPt || entity.p2;
        const dx = entity.p2[0] - entity.p1[0], dy = entity.p2[1] - entity.p1[1];
        const len = Math.hypot(dx, dy) || 1;
        const nx = -dy / len, ny = dx / len;
        const off = (defPt[0] - entity.p1[0]) * nx + (defPt[1] - entity.p1[1]) * ny;
        const d1 = [entity.p1[0] + nx * off, entity.p1[1] + ny * off];
        const d2 = [entity.p2[0] + nx * off, entity.p2[1] + ny * off];
        for (const [sa, sb] of [[entity.p1, d1], [entity.p2, d2], [d1, d2]]) {
          const d = closestPointOnSegment(worldPt, sa, sb).dist;
          if (d < best) best = d;
        }
      }
      if (entity.textPos) {
        const d = Math.hypot(wx - entity.textPos[0], wy - entity.textPos[1]);
        if (d < best) best = d;
      }
      return best;
    }
    case "INSERT": {
      if (blocks) {
        let minD = Infinity;
        for (const ch of expandInsert(entity, blocks)) {
          const d = entityDistance(ch, worldPt, blocks);
          if (d < minD) minD = d;
        }
        if (Number.isFinite(minD)) return minD;
      }
      return Math.hypot(wx - (entity.x ?? 0), wy - (entity.y ?? 0));
    }
    default:
      return Infinity;
  }
}

export class CadSpatialIndex {
  constructor() {
    this.entities = [];
    this.blocks = {};
    this._items = [];
    this._bush = null;
  }

  rebuild(entities = [], blocks = {}) {
    this.entities = Array.isArray(entities) ? entities : [];
    this.blocks = blocks || {};
    this._items = [];
    for (let i = 0; i < this.entities.length; i++) {
      const entity = this.entities[i];
      const bbox = entityBBox(entity, this.blocks);
      if (!bbox) continue;
      this._items.push({ entity, idx: i, bbox });
    }
    if (!this._items.length) {
      this._bush = null;
      return this;
    }
    const bush = new Flatbush(this._items.length);
    for (const item of this._items) {
      bush.add(item.bbox.minX, item.bbox.minY, item.bbox.maxX, item.bbox.maxY);
    }
    bush.finish();
    this._bush = bush;
    return this;
  }

  queryBBox(minX, minY, maxX, maxY) {
    if (!this._bush) return [];
    const x0 = Math.min(minX, maxX), y0 = Math.min(minY, maxY);
    const x1 = Math.max(minX, maxX), y1 = Math.max(minY, maxY);
    const hits = this._bush.search(x0, y0, x1, y1);
    return hits.map((i) => this._items[i].entity);
  }

  hitTestAll(wx, wy, tolWorld, layerMap = null, blocks = this.blocks) {
    if (!this._bush || !(tolWorld >= 0)) return [];
    const lm = layerMap ? buildLayerMap(layerMap) : null;
    const cands = this.queryBBox(wx - tolWorld, wy - tolWorld, wx + tolWorld, wy + tolWorld);
    const matches = [];
    for (const ent of cands) {
      if (lm && !isEntityVisible(ent, lm)) continue;
      const dist = entityDistance(ent, [wx, wy], blocks);
      if (dist <= tolWorld) matches.push({ entity: ent, dist });
    }
    matches.sort((a, b) => a.dist - b.dist);
    return matches;
  }

  hitTest(wx, wy, tolWorld, layerMap = null, blocks = this.blocks) {
    const matches = this.hitTestAll(wx, wy, tolWorld, layerMap, blocks);
    return matches.length ? matches[0].entity : null;
  }

  selectMarquee(box, mode = "window", layerMap = null, blocks = this.blocks) {
    if (!this._bush || !box) return [];
    const b = normalizeBox(box);
    const lm = layerMap ? buildLayerMap(layerMap) : null;
    const hits = this._bush.search(b.minX, b.minY, b.maxX, b.maxY);
    const out = [];
    for (const itemIdx of hits) {
      const { entity, bbox } = this._items[itemIdx];
      if (lm && !isEntityVisible(entity, lm)) continue;
      if (mode === "window") {
        if (bbox.minX >= b.minX - 1e-9 && bbox.maxX <= b.maxX + 1e-9 &&
            bbox.minY >= b.minY - 1e-9 && bbox.maxY <= b.maxY + 1e-9) {
          out.push(entity);
        }
      } else {
        if (entityIntersectsBox(entity, b, blocks)) out.push(entity);
      }
    }
    return out;
  }
}
