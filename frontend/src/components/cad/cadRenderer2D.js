// Canvas2D CAD world renderer (fallback when WebGL2 is unavailable) and Hi-DPI HUD overlay renderer.
// Renders adaptive CAD grid, UCS origin triad, TEXT/MTEXT, DIMENSION ticks/labels, WALL openings,
// linetypes, Window/Crossing selection marquees, grip handles, Polar/Ortho tracking rays,
// rubber-band command previews with dynamic input readouts, OSNAP markers, and takeoff binding badges.

import { aciToRgb, ensureLightContrastRgb, generateHatchPatternLines, parseHexRgba } from "./cadRendererWebGL.js";

function rgbCss([r, g, b], a = 1) {
  const R = Math.round(r * 255);
  const G = Math.round(g * 255);
  const B = Math.round(b * 255);
  return a >= 0.999 ? `rgb(${R},${G},${B})` : `rgba(${R},${G},${B},${a.toFixed(3)})`;
}

export function resolveCadColorCss(ent, layerMap, darkMode = true, inheritedCss = null) {
  const layer = layerMap?.get?.(ent?.layer || "0") || layerMap?.get?.("0");
  if (ent?.color && typeof ent.color === "string") {
    const u = ent.color.trim().toUpperCase();
    if (u === "BYBLOCK" && inheritedCss) return inheritedCss;
    if (u !== "BYLAYER" && u !== "BYBLOCK") {
      const p = parseHexRgba(ent.color, 1);
      if (p) {
        return rgbCss(ensureLightContrastRgb(p, darkMode), p[3]);
      }
      return ent.color;
    }
  }
  const aci = ent?.aci;
  if (aci === 0 && inheritedCss) return inheritedCss;
  if (aci != null && aci !== 256 && aci !== 0) {
    return rgbCss(aciToRgb(aci, darkMode), 1);
  }
  if (layer?.color && typeof layer.color === "string") {
    const p = parseHexRgba(layer.color, 1);
    if (p) return rgbCss(ensureLightContrastRgb(p, darkMode), p[3]);
  }
  return rgbCss(aciToRgb(layer?.aci ?? 7, darkMode), 1);
}

function resolveDashArray(lt, layerLt) {
  const raw = (!lt || String(lt).toUpperCase() === "BYLAYER" ? layerLt : lt) || "CONTINUOUS";
  const u = String(raw).toUpperCase();
  if (u.includes("CENTER")) return [14, 3, 4, 3];
  if (u.includes("PHANTOM")) return [14, 3, 2.5, 3, 2.5, 3];
  if (u.includes("HIDDEN")) return [5, 3.5];
  if (u.includes("DOT") && !u.includes("DASH")) return [2, 4];
  if (u.includes("DASH")) return [9, 5];
  return [];
}

export function cleanCadText(raw) {
  if (raw == null) return "";
  let s = String(raw);
  s = s.replace(/\\P/g, "\n").replace(/\\~/g, " ").replace(/\\N/g, "\n");
  s = s.replace(/%%[Cc]/g, "Ø").replace(/%%[Dd]/g, "°").replace(/%%[Pp]/g, "±").replace(/%%[UuOo]/g, "");
  // Strip simple MTEXT inline formatting blocks like {\fArial|b0|i0;text} or \A1; \H...; \W...; \Q...; \T...; \C...;
  s = s.replace(/\\[ACFHQSTWacfhqstw][^;]*;/g, "");
  s = s.replace(/\\[LlOoKk]/g, "");
  s = s.replace(/[{}]/g, "");
  return s.trim();
}

export function makeTransformHelpers(scene, viewTransform = {}) {
  const rawFrame = scene?.frame || scene?.extents || { minX: 0, minY: 0, maxX: 1000, maxY: 1000 };
  const minX = Number.isFinite(rawFrame.minX) ? rawFrame.minX : 0;
  const minY = Number.isFinite(rawFrame.minY) ? rawFrame.minY : 0;
  const maxX = Number.isFinite(rawFrame.maxX) && rawFrame.maxX > minX ? rawFrame.maxX : minX + 1000;
  const maxY = Number.isFinite(rawFrame.maxY) && rawFrame.maxY > minY ? rawFrame.maxY : minY + 1000;
  const fw = maxX - minX;
  const fh = maxY - minY;
  const logicalW = Math.max(1, Number(scene?.viewport?.logical_w) || 1600);
  const logicalH = Math.max(1, Number(scene?.viewport?.logical_h) || logicalW * (fh / fw));

  const tfScale = Number(viewTransform.scale ?? viewTransform.s ?? 1) || 1;
  const tfX = Number(viewTransform.x ?? 0) || 0;
  const tfY = Number(viewTransform.y ?? 0) || 0;
  const offX = Number(viewTransform.panelOffsetX ?? 0) || 0;
  const offY = Number(viewTransform.panelOffsetY ?? 0) || 0;

  const pxPerWorldX = (logicalW / fw) * tfScale;
  const pxPerWorldY = (logicalH / fh) * tfScale;

  const worldToScreen = (wx, wy) => [
    tfX + (offX + ((wx - minX) / fw) * logicalW) * tfScale,
    tfY + (offY + (1.0 - (wy - minY) / fh) * logicalH) * tfScale,
  ];

  const screenToWorld = (sx, sy) => {
    const lx = (sx - tfX) / tfScale - offX;
    const ly = (sy - tfY) / tfScale - offY;
    return [
      minX + (lx / logicalW) * fw,
      minY + (1.0 - ly / logicalH) * fh,
    ];
  };

  return {
    frame: { minX, minY, maxX, maxY, fw, fh },
    logicalW,
    logicalH,
    tfScale,
    pxPerWorldX,
    pxPerWorldY,
    worldToScreen,
    screenToWorld,
  };
}

function sampleBulgeArc(p1, p2, bulge) {
  const x1 = p1[0], y1 = p1[1], x2 = p2[0], y2 = p2[1];
  const dx = x2 - x1, dy = y2 - y1;
  const chord = Math.hypot(dx, dy);
  if (chord < 1e-10 || Math.abs(bulge) < 1e-6) return [[x1, y1], [x2, y2]];
  const theta = 4 * Math.atan(Math.abs(bulge));
  const r = (chord * 0.5) / Math.sin(theta * 0.5);
  const s = ((1 - bulge * bulge) / (2 * bulge)) * 0.5;
  const cx = (x1 + x2) * 0.5 - dy * s;
  const cy = (y1 + y2) * 0.5 + dx * s;
  const start = Math.atan2(y1 - cy, x1 - cx);
  const signedSweep = bulge > 0 ? theta : -theta;
  const steps = Math.max(4, Math.min(48, Math.ceil(theta / (Math.PI / 20))));
  const out = [];
  for (let i = 0; i <= steps; i++) {
    const a = start + (signedSweep * i) / steps;
    out.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]);
  }
  return out;
}

function samplePolylinePts(pts, closed) {
  if (!Array.isArray(pts) || pts.length < 2) return [];
  const out = [];
  const count = closed ? pts.length : pts.length - 1;
  for (let i = 0; i < count; i++) {
    const a = pts[i], b = pts[(i + 1) % pts.length];
    if (!a || !b) continue;
    const bulge = Number(a[2]) || 0;
    if (Math.abs(bulge) > 1e-6) {
      const arc = sampleBulgeArc(a, b, bulge);
      for (let k = 0; k < arc.length - 1; k++) out.push(arc[k]);
    } else {
      out.push([a[0], a[1]]);
    }
  }
  if (!closed) {
    const last = pts[pts.length - 1];
    out.push([last[0], last[1]]);
  } else if (out.length) {
    out.push([out[0][0], out[0][1]]);
  }
  return out;
}

function sampleCatmullSpline(controlPts, closed) {
  if (!Array.isArray(controlPts) || controlPts.length < 2) return [];
  if (controlPts.length === 2) return controlPts.map((p) => [p[0], p[1]]);
  const pts = closed ? [...controlPts, controlPts[0], controlPts[1], controlPts[2 % controlPts.length]] : [controlPts[0], ...controlPts, controlPts[controlPts.length - 1]];
  const startIdx = 1;
  const endIdx = closed ? controlPts.length + 1 : pts.length - 2;
  const out = [];
  const segs = 12;
  for (let i = startIdx; i < endIdx; i++) {
    const p0 = pts[i - 1], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2];
    for (let j = 0; j < segs; j++) {
      const t = j / segs;
      const t2 = t * t, t3 = t2 * t;
      out.push([
        0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * t + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2 + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3),
        0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * t + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2 + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3),
      ]);
    }
  }
  if (closed && out.length) out.push([out[0][0], out[0][1]]);
  else out.push([controlPts[controlPts.length - 1][0], controlPts[controlPts.length - 1][1]]);
  return out;
}

function applyMat(m, x, y) {
  return [m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]];
}

function mulMat(a, b) {
  return [
    a[0] * b[0] + a[2] * b[1],
    a[1] * b[0] + a[3] * b[1],
    a[0] * b[2] + a[2] * b[3],
    a[1] * b[2] + a[3] * b[3],
    a[0] * b[4] + a[2] * b[5] + a[4],
    a[1] * b[4] + a[3] * b[5] + a[5],
  ];
}

function buildLayerMap(scene) {
  const map = new Map();
  for (const l of scene?.layers || []) {
    if (l?.name) map.set(l.name, l);
  }
  if (!map.has("0")) {
    map.set("0", { name: "0", aci: 7, color: null, linetype: "CONTINUOUS", lineweight_mm: 0.25, on: true, frozen: false });
  }
  return map;
}

function drawTextEntity2D(ctx, ent, mat, xf, colorCss, darkMode) {
  const cleaned = cleanCadText(ent.text);
  if (!cleaned) return;
  const hWorld = Math.max(1e-6, Number(ent.height) || 2.5);
  const scaleMat = Math.hypot(mat[0], mat[1]);
  const fontPx = hWorld * scaleMat * xf.pxPerWorldY;
  if (fontPx < 2.2) return; // Cull unreadable sub-2px text for 60fps speed

  const [wx, wy] = applyMat(mat, Number(ent.x) || 0, Number(ent.y) || 0);
  const [sx, sy] = xf.worldToScreen(wx, wy);
  const rotDeg = Number(ent.rotation) || 0;
  const matAngle = Math.atan2(mat[1], mat[0]);
  const totalRad = (rotDeg * Math.PI) / 180 + matAngle;

  const lines = cleaned.split("\n");
  ctx.save();
  ctx.translate(sx, sy);
  ctx.rotate(-totalRad); // negative because screen Y points downward
  ctx.font = `500 ${fontPx.toFixed(2)}px "Space Mono", ui-monospace, monospace`;
  ctx.fillStyle = colorCss;
  const align = String(ent.align || "left").toLowerCase();
  ctx.textAlign = align.includes("center") ? "center" : align.includes("right") ? "right" : "left";
  ctx.textBaseline = align.includes("top") ? "top" : align.includes("middle") ? "middle" : "alphabetic";

  const lineStep = fontPx * 1.25;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line) continue;
    if (fontPx > 7) {
      ctx.lineWidth = Math.max(1.5, fontPx * 0.12);
      ctx.strokeStyle = darkMode ? "rgba(20,24,31,0.75)" : "rgba(255,255,255,0.85)";
      ctx.strokeText(line, 0, i * lineStep);
    }
    ctx.fillText(line, 0, i * lineStep);
  }
  ctx.restore();
}

function drawDimensionEntity2D(ctx, ent, mat, xf, colorCss, darkMode, drawLines = true, unitsCode = "") {
  const p1 = ent.p1, p2 = ent.p2, defPt = ent.defPt;
  if (!p1 || !p2 || !defPt) return;
  const dx = p2[0] - p1[0], dy = p2[1] - p1[1];
  const len = Math.hypot(dx, dy);
  if (len < 1e-9) return;
  let ux = dx / len, uy = dy / len;
  if (ent.dimType === "linear") {
    if (Math.abs(defPt[1] - p1[1]) >= Math.abs(defPt[0] - p1[0])) { ux = 1; uy = 0; }
    else { ux = 0; uy = 1; }
  }
  const nx = -uy, ny = ux;
  const proj = (defPt[0] - p1[0]) * nx + (defPt[1] - p1[1]) * ny;
  const d1w = applyMat(mat, p1[0] + nx * proj, p1[1] + ny * proj);
  const d2w = applyMat(mat, p2[0] + nx * proj, p2[1] + ny * proj);
  const m1w = applyMat(mat, p1[0], p1[1]);
  const m2w = applyMat(mat, p2[0], p2[1]);

  const s1 = xf.worldToScreen(m1w[0], m1w[1]);
  const s2 = xf.worldToScreen(m2w[0], m2w[1]);
  const sd1 = xf.worldToScreen(d1w[0], d1w[1]);
  const sd2 = xf.worldToScreen(d2w[0], d2w[1]);

  const dimScreenLen = Math.hypot(sd2[0] - sd1[0], sd2[1] - sd1[1]);
  if (dimScreenLen < 6) return;

  ctx.save();
  ctx.strokeStyle = colorCss;
  ctx.fillStyle = colorCss;
  ctx.lineWidth = 1;

  if (drawLines) {
    ctx.beginPath();
    ctx.moveTo(s1[0], s1[1]);
    ctx.lineTo(sd1[0], sd1[1]);
    ctx.moveTo(s2[0], s2[1]);
    ctx.lineTo(sd2[0], sd2[1]);
    ctx.moveTo(sd1[0], sd1[1]);
    ctx.lineTo(sd2[0], sd2[1]);
    ctx.stroke();
  }

  // Architectural tick marks / arrowheads at sd1 and sd2
  const vx = (sd2[0] - sd1[0]) / (dimScreenLen || 1);
  const vy = (sd2[1] - sd1[1]) / (dimScreenLen || 1);
  const px = -vy, py = vx;
  const tickR = Math.min(5, dimScreenLen * 0.16);
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.moveTo(sd1[0] - (vx + px) * tickR * 0.7, sd1[1] - (vy + py) * tickR * 0.7);
  ctx.lineTo(sd1[0] + (vx + px) * tickR * 0.7, sd1[1] + (vy + py) * tickR * 0.7);
  ctx.moveTo(sd2[0] - (vx + px) * tickR * 0.7, sd2[1] - (vy + py) * tickR * 0.7);
  ctx.lineTo(sd2[0] + (vx + px) * tickR * 0.7, sd2[1] + (vy + py) * tickR * 0.7);
  ctx.stroke();

  if (dimScreenLen > 22) {
    const label = ent.textOverride && String(ent.textOverride).trim() && String(ent.textOverride).trim() !== "<>"
      ? cleanCadText(ent.textOverride)
      : (() => {
          const val = Number(ent.measured ?? Math.hypot(d2w[0] - d1w[0], d2w[1] - d1w[1]));
          if (!Number.isFinite(val)) return "";
          const rounded = Math.abs(val) >= 100 ? Math.round(val) : Math.round(val * 100) / 100;
          return unitsCode ? `${rounded} ${unitsCode}` : String(rounded);
        })();
    if (label) {
      const txPt = ent.textPos
        ? xf.worldToScreen(...applyMat(mat, ent.textPos[0], ent.textPos[1]))
        : [(sd1[0] + sd2[0]) * 0.5 + px * 9, (sd1[1] + sd2[1]) * 0.5 + py * 9];
      let angle = Math.atan2(sd2[1] - sd1[1], sd2[0] - sd1[0]);
      if (angle > Math.PI * 0.5 || angle < -Math.PI * 0.5) angle += Math.PI;
      ctx.translate(txPt[0], txPt[1]);
      ctx.rotate(angle);
      ctx.font = '600 11px "Space Mono", ui-monospace, monospace';
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      const textW = ctx.measureText(label).width;
      const boxW = textW + 8;
      const boxH = 14;
      ctx.fillStyle = darkMode ? "#14181F" : "#FFFFFF";
      ctx.fillRect(-boxW * 0.5, -boxH * 0.5, boxW, boxH);
      ctx.fillStyle = colorCss;
      ctx.fillText(label, 0, 0);
    }
  }
  ctx.restore();
}

function drawWallEntity2D(ctx, ent, mat, xf, colorCss, strokeWorld) {
  const pts = ent.pts;
  if (!Array.isArray(pts) || pts.length < 2) return;
  const t = Math.max(1e-6, Number(ent.thickness) || 1);
  const just = ent.justification || "center";
  const offLeft = just === "left" ? t : just === "right" ? 0 : t * 0.5;
  const offRight = just === "left" ? 0 : just === "right" ? -t : -t * 0.5;
  const openings = Array.isArray(ent.openings) ? ent.openings : [];
  let cumDist = 0;

  for (let i = 0; i < pts.length - 1; i++) {
    const [x1, y1] = pts[i], [x2, y2] = pts[i + 1];
    const len = Math.hypot(x2 - x1, y2 - y1);
    if (len < 1e-9) continue;
    const ux = (x2 - x1) / len, uy = (y2 - y1) / len;
    const nx = -uy, ny = ux;
    const segStart = cumDist;
    cumDist += len;

    const cuts = [];
    for (const op of openings) {
      const oStart = Math.max(0, (Number(op.offset) || 0) - segStart);
      const oEnd = Math.min(len, oStart + (Number(op.width) || 0));
      if (oEnd > oStart + 1e-6) cuts.push([oStart, oEnd, op]);
    }
    cuts.sort((a, b) => a[0] - b[0]);

    const solids = [];
    let cur = 0;
    for (const [cs, ce] of cuts) {
      if (cs > cur + 1e-6) solids.push([cur, cs]);
      cur = Math.max(cur, ce);
    }
    if (cur < len - 1e-6) solids.push([cur, len]);

    for (const [s0, s1] of solids) {
      const ax = x1 + ux * s0, ay = y1 + uy * s0;
      const bx = x1 + ux * s1, by = y1 + uy * s1;
      const quad = [
        applyMat(mat, ax + nx * offLeft, ay + ny * offLeft),
        applyMat(mat, bx + nx * offLeft, by + ny * offLeft),
        applyMat(mat, bx + nx * offRight, by + ny * offRight),
        applyMat(mat, ax + nx * offRight, ay + ny * offRight),
      ].map(([wx, wy]) => xf.worldToScreen(wx, wy));

      ctx.save();
      ctx.beginPath();
      ctx.moveTo(quad[0][0], quad[0][1]);
      ctx.lineTo(quad[1][0], quad[1][1]);
      ctx.lineTo(quad[2][0], quad[2][1]);
      ctx.lineTo(quad[3][0], quad[3][1]);
      ctx.closePath();
      ctx.fillStyle = colorCss;
      ctx.globalAlpha = 0.16;
      ctx.fill();
      ctx.globalAlpha = 1;
      if (strokeWorld) {
        ctx.strokeStyle = colorCss;
        ctx.stroke();
      }
      ctx.restore();
    }

    for (const [cs, ce, op] of cuts) {
      const ax = x1 + ux * cs, ay = y1 + uy * cs;
      const bx = x1 + ux * ce, by = y1 + uy * ce;
      const sa = xf.worldToScreen(...applyMat(mat, ax, ay));
      const sb = xf.worldToScreen(...applyMat(mat, bx, by));
      ctx.save();
      ctx.strokeStyle = colorCss;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(sa[0], sa[1]);
      ctx.lineTo(sb[0], sb[1]);
      ctx.stroke();
      // Door leaf swing arc for door openings
      if (op?.kind === "door") {
        const jamb = xf.worldToScreen(...applyMat(mat, ax + ux * (ce - cs), ay + uy * (ce - cs)));
        const swingTip = xf.worldToScreen(...applyMat(mat, ax + nx * (ce - cs), ay + ny * (ce - cs)));
        const rPx = Math.hypot(jamb[0] - sa[0], jamb[1] - sa[1]);
        if (rPx > 4) {
          ctx.setLineDash([]);
          ctx.beginPath();
          ctx.moveTo(sa[0], sa[1]);
          ctx.lineTo(swingTip[0], swingTip[1]);
          ctx.stroke();
          const a0 = Math.atan2(jamb[1] - sa[1], jamb[0] - sa[0]);
          const a1 = Math.atan2(swingTip[1] - sa[1], swingTip[0] - sa[0]);
          ctx.setLineDash([3, 3]);
          ctx.beginPath();
          ctx.arc(sa[0], sa[1], rPx, a0, a1, ((a1 - a0 + 3 * Math.PI) % (2 * Math.PI)) - Math.PI < 0);
          ctx.stroke();
        }
      }
      ctx.restore();
    }
  }
}

function tracePolyPath(ctx, pts, closed, mat, xf) {
  const sampled = samplePolylinePts(pts, closed);
  if (sampled.length < 2) return false;
  const p0 = xf.worldToScreen(...applyMat(mat, sampled[0][0], sampled[0][1]));
  ctx.moveTo(p0[0], p0[1]);
  for (let i = 1; i < sampled.length; i++) {
    const p = xf.worldToScreen(...applyMat(mat, sampled[i][0], sampled[i][1]));
    ctx.lineTo(p[0], p[1]);
  }
  return true;
}

/**
 * Full Canvas2D world renderer (used when WebGL2 is unavailable or disabled).
 * @param {CanvasRenderingContext2D} ctx
 * @param {object} scene
 * @param {object} viewTransform
 * @param {object} [opts]
 */
export function renderCadWorld2D(ctx, scene, viewTransform = {}, opts = {}) {
  if (!ctx) return;
  const darkMode = opts.darkMode !== false;
  const w = Math.max(1, Number(viewTransform.viewW ?? opts.viewW ?? ctx.canvas.clientWidth) || 1);
  const h = Math.max(1, Number(viewTransform.viewH ?? opts.viewH ?? ctx.canvas.clientHeight) || 1);
  const dpr = Math.max(1, Number(opts.dpr ?? window.devicePixelRatio) || 1);

  ctx.save();
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  if (opts.transparent) {
    ctx.clearRect(0, 0, w, h);
  } else {
    ctx.fillStyle = darkMode ? "#14181F" : "#FFFFFF";
    ctx.fillRect(0, 0, w, h);
  }
  if (!scene) {
    ctx.restore();
    return;
  }

  const xf = makeTransformHelpers(scene, viewTransform);
  const layerMap = buildLayerMap(scene);
  const blocks = scene.blocks || {};
  const unitsCode = scene.units?.code || "";

  let candidates = scene.entities || [];
  if (opts.spatialIndex?.queryBBox) {
    const [wx0, wy1] = xf.screenToWorld(0, 0);
    const [wx1, wy0] = xf.screenToWorld(w, h);
    const hits = opts.spatialIndex.queryBBox(Math.min(wx0, wx1), Math.min(wy0, wy1), Math.max(wx0, wx1), Math.max(wy0, wy1));
    if (Array.isArray(hits)) candidates = hits;
  }

  const identity = [1, 0, 0, 1, 0, 0];
  let budget = 0;
  const MAX_ENT = 200000;

  function drawEnt(ent, parentLayer, mat, inhColor, inhLt, depth) {
    if (!ent || budget++ > MAX_ENT) return;
    const entLayer = !ent.layer || (depth > 0 && ent.layer === "0") ? parentLayer : ent.layer;
    const layerObj = layerMap.get(entLayer) || layerMap.get("0");
    if (layerObj?.on === false || layerObj?.frozen) return;

    const colorCss = resolveCadColorCss(ent, layerMap, darkMode, inhColor);
    const dash = resolveDashArray(ent.linetype === "BYBLOCK" ? inhLt : ent.linetype, layerObj?.linetype);
    const lw = Math.max(1, Math.min(4, (Number(ent.lineweight_mm ?? layerObj?.lineweight_mm) || 0.25) * 3));
    const type = ent.type;

    if (type === "TEXT" || type === "MTEXT") {
      drawTextEntity2D(ctx, ent, mat, xf, colorCss, darkMode);
      return;
    }
    if (type === "DIMENSION") {
      drawDimensionEntity2D(ctx, ent, mat, xf, colorCss, darkMode, true, unitsCode);
      return;
    }
    if (type === "WALL") {
      drawWallEntity2D(ctx, ent, mat, xf, colorCss, true);
      return;
    }
    if (type === "INSERT" && depth < 8) {
      const blk = blocks[ent.block];
      if (!blk || !Array.isArray(blk.entities)) return;
      const rad = ((Number(ent.rotation) || 0) * Math.PI) / 180;
      const c = Math.cos(rad), s = Math.sin(rad);
      const sx = Number(ent.sx ?? 1) || 1;
      const sy = Number(ent.sy ?? 1) || 1;
      const bx = Number(blk.base?.[0]) || 0;
      const by = Number(blk.base?.[1]) || 0;
      const a = c * sx, b = s * sx, cc = -s * sy, d = c * sy;
      const tx = (Number(ent.x) || 0) - (a * bx + cc * by);
      const ty = (Number(ent.y) || 0) - (b * bx + d * by);
      const childMat = mulMat(mat, [a, b, cc, d, tx, ty]);
      const nextLt = ent.linetype || layerObj?.linetype || "CONTINUOUS";
      for (const sub of blk.entities) {
        drawEnt(sub, entLayer, childMat, colorCss, nextLt, depth + 1);
      }
      return;
    }

    ctx.save();
    ctx.strokeStyle = colorCss;
    ctx.fillStyle = colorCss;
    ctx.lineWidth = lw;
    ctx.setLineDash(dash);
    ctx.beginPath();

    if (type === "LINE") {
      const p1 = xf.worldToScreen(...applyMat(mat, ent.x1, ent.y1));
      const p2 = xf.worldToScreen(...applyMat(mat, ent.x2, ent.y2));
      ctx.moveTo(p1[0], p1[1]);
      ctx.lineTo(p2[0], p2[1]);
      ctx.stroke();
    } else if (type === "LWPOLYLINE") {
      if (tracePolyPath(ctx, ent.pts, !!ent.closed, mat, xf)) ctx.stroke();
    } else if (type === "CIRCLE") {
      const segs = 48;
      const pts = [];
      for (let i = 0; i < segs; i++) {
        const a = (i * 2 * Math.PI) / segs;
        pts.push([ent.cx + ent.r * Math.cos(a), ent.cy + ent.r * Math.sin(a)]);
      }
      if (tracePolyPath(ctx, pts, true, mat, xf)) ctx.stroke();
    } else if (type === "ARC") {
      const s = Number(ent.startAngle) || 0;
      let sweep = (Number(ent.endAngle) || 0) - s;
      while (sweep <= 0) sweep += 2 * Math.PI;
      if (sweep > 2 * Math.PI) sweep = 2 * Math.PI;
      const steps = Math.max(6, Math.min(48, Math.ceil(sweep / (Math.PI / 20))));
      const pts = [];
      for (let i = 0; i <= steps; i++) {
        const a = s + (sweep * i) / steps;
        pts.push([ent.cx + ent.r * Math.cos(a), ent.cy + ent.r * Math.sin(a)]);
      }
      if (tracePolyPath(ctx, pts, false, mat, xf)) ctx.stroke();
    } else if (type === "ELLIPSE") {
      const mx = Number(ent.mx) || 0, my = Number(ent.my) || 0;
      const ratio = Number(ent.ratio) || 1;
      const s = Number(ent.startParam) || 0;
      const e = ent.endParam != null ? Number(ent.endParam) : 2 * Math.PI;
      let sweep = e - s;
      while (sweep <= 0) sweep += 2 * Math.PI;
      if (sweep > 2 * Math.PI + 1e-6) sweep = 2 * Math.PI;
      const steps = Math.max(12, Math.min(64, Math.ceil(sweep / (Math.PI / 24))));
      const pts = [];
      for (let i = 0; i <= steps; i++) {
        const t = s + (sweep * i) / steps;
        pts.push([
          ent.cx + mx * Math.cos(t) - my * ratio * Math.sin(t),
          ent.cy + my * Math.cos(t) + mx * ratio * Math.sin(t),
        ]);
      }
      if (tracePolyPath(ctx, pts, Math.abs(sweep - 2 * Math.PI) < 1e-3, mat, xf)) ctx.stroke();
    } else if (type === "SPLINE") {
      const pts = Array.isArray(ent.sampled) && ent.sampled.length >= 2
        ? ent.sampled
        : sampleCatmullSpline(ent.controlPts || [], !!ent.closed);
      if (tracePolyPath(ctx, pts, !!ent.closed && !(Array.isArray(ent.sampled) && ent.sampled.length >= 2), mat, xf)) ctx.stroke();
    } else if (type === "HATCH") {
      for (const lp of ent.loops || []) {
        tracePolyPath(ctx, lp, true, mat, xf);
      }
      if (ent.solid) {
        ctx.globalAlpha = 0.35;
        ctx.fill("evenodd");
      } else {
        ctx.stroke();
        const transformedLoops = (ent.loops || []).map((lp) =>
          lp.map((p) => {
            const tp = applyMat(mat, p[0], p[1]);
            return p.length > 2 ? [tp[0], tp[1], p[2]] : tp;
          })
        );
        const rotOffset = (Number(ent.angle) || 0) + (Math.atan2(mat[1], mat[0]) * 180) / Math.PI;
        const patSegs = generateHatchPatternLines(transformedLoops, {
          pattern: ent.pattern,
          scale: ent.scale,
          angle: rotOffset,
        });
        if (patSegs.length) {
          ctx.beginPath();
          ctx.setLineDash([]);
          ctx.globalAlpha = 0.65;
          for (const [hx1, hy1, hx2, hy2] of patSegs) {
            const s1 = xf.worldToScreen(hx1, hy1);
            const s2 = xf.worldToScreen(hx2, hy2);
            ctx.moveTo(s1[0], s1[1]);
            ctx.lineTo(s2[0], s2[1]);
          }
          ctx.stroke();
        }
      }
    }
    ctx.restore();
  }

  for (const ent of candidates) {
    drawEnt(ent, ent?.layer || "0", identity, null, "CONTINUOUS", 0);
  }
  ctx.restore();
}

function niceGridStep(baseSpacing, pxPerWorld) {
  const safeBase = Number(baseSpacing) > 0 ? Number(baseSpacing) : 100;
  let step = safeBase;
  const minPx = 18;
  const maxPx = 68;
  if (!(pxPerWorld > 0)) return step;
  let guard = 24;
  while (step * pxPerWorld < minPx && guard-- > 0) {
    step *= 2;
    if (step * pxPerWorld < minPx) step *= 2.5;
    if (step * pxPerWorld < minPx) step *= 2;
  }
  guard = 24;
  while (step * pxPerWorld > maxPx && guard-- > 0) {
    step /= 2;
    if (step * pxPerWorld > maxPx) step /= 2.5;
    if (step * pxPerWorld > maxPx) step /= 2;
  }
  return step;
}

function drawOsnapMarker(ctx, osnap, xf, darkMode) {
  if (!osnap?.pt) return;
  const [sx, sy] = xf.worldToScreen(osnap.pt[0], osnap.pt[1]);
  const mode = String(osnap.mode || "endpoint").toLowerCase();
  const col = mode === "extension" ? "#38bdf8" : "#f59e0b";
  const r = 6.5;

  ctx.save();
  ctx.strokeStyle = col;
  ctx.fillStyle = darkMode ? "rgba(20,24,31,0.85)" : "rgba(255,255,255,0.9)";
  ctx.lineWidth = 2;

  if (mode === "endpoint") {
    ctx.fillRect(sx - r, sy - r, r * 2, r * 2);
    ctx.strokeRect(sx - r, sy - r, r * 2, r * 2);
  } else if (mode === "midpoint") {
    ctx.beginPath();
    ctx.moveTo(sx, sy - r * 1.15);
    ctx.lineTo(sx + r * 1.05, sy + r * 0.9);
    ctx.lineTo(sx - r * 1.05, sy + r * 0.9);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
  } else if (mode === "center") {
    ctx.beginPath();
    ctx.arc(sx, sy, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
  } else if (mode === "quadrant") {
    ctx.beginPath();
    ctx.moveTo(sx, sy - r * 1.15);
    ctx.lineTo(sx + r * 1.15, sy);
    ctx.lineTo(sx, sy + r * 1.15);
    ctx.lineTo(sx - r * 1.15, sy);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
  } else if (mode === "intersection") {
    ctx.beginPath();
    ctx.moveTo(sx - r, sy - r);
    ctx.lineTo(sx + r, sy + r);
    ctx.moveTo(sx + r, sy - r);
    ctx.lineTo(sx - r, sy + r);
    ctx.stroke();
  } else if (mode === "perpendicular") {
    ctx.beginPath();
    ctx.moveTo(sx - r, sy - r);
    ctx.lineTo(sx - r, sy + r);
    ctx.lineTo(sx + r, sy + r);
    ctx.moveTo(sx - r, sy);
    ctx.lineTo(sx, sy);
    ctx.lineTo(sx, sy + r);
    ctx.stroke();
  } else if (mode === "nearest") {
    ctx.beginPath();
    ctx.moveTo(sx - r, sy - r);
    ctx.lineTo(sx + r, sy - r);
    ctx.lineTo(sx - r, sy + r);
    ctx.lineTo(sx + r, sy + r);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
  } else {
    ctx.beginPath();
    ctx.moveTo(sx - r, sy);
    ctx.lineTo(sx + r, sy);
    ctx.moveTo(sx, sy - r);
    ctx.lineTo(sx, sy + r);
    ctx.stroke();
  }

  const label = osnap.label || mode.charAt(0).toUpperCase() + mode.slice(1);
  ctx.font = '600 11px "Inter Tight", system-ui, sans-serif';
  const tw = ctx.measureText(label).width;
  const bx = sx + 11, by = sy - 20;
  ctx.fillStyle = darkMode ? "rgba(20, 24, 31, 0.94)" : "rgba(255, 255, 255, 0.95)";
  ctx.strokeStyle = col;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.roundRect ? ctx.roundRect(bx, by, tw + 10, 18, 3) : ctx.rect(bx, by, tw + 10, 18);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = darkMode ? "#f3f4f6" : "#111827";
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  ctx.fillText(label, bx + 5, by + 9);
  ctx.restore();
}

function drawGripHandle(ctx, grip, xf, isHot, darkMode) {
  const gx = grip.pt ? grip.pt[0] : grip.x;
  const gy = grip.pt ? grip.pt[1] : grip.y;
  if (!Number.isFinite(gx) || !Number.isFinite(gy)) return;
  const [sx, sy] = xf.worldToScreen(gx, gy);
  const kind = grip.kind || "endpoint";
  const fill = isHot ? "#ef4444" : "#38bdf8";
  const stroke = darkMode ? "#0f172a" : "#ffffff";
  const r = isHot ? 5.5 : 4.5;

  ctx.save();
  ctx.fillStyle = fill;
  ctx.strokeStyle = stroke;
  ctx.lineWidth = 1.5;

  if (kind === "midpoint") {
    ctx.beginPath();
    ctx.moveTo(sx, sy - r * 1.15);
    ctx.lineTo(sx + r * 1.1, sy + r * 0.9);
    ctx.lineTo(sx - r * 1.1, sy + r * 0.9);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
  } else if (kind === "center") {
    ctx.beginPath();
    ctx.arc(sx, sy, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
  } else if (kind === "quadrant" || kind === "control") {
    ctx.beginPath();
    ctx.moveTo(sx, sy - r * 1.1);
    ctx.lineTo(sx + r * 1.1, sy);
    ctx.lineTo(sx, sy + r * 1.1);
    ctx.lineTo(sx - r * 1.1, sy);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
  } else {
    ctx.fillRect(sx - r, sy - r, r * 2, r * 2);
    ctx.strokeRect(sx - r, sy - r, r * 2, r * 2);
  }
  ctx.restore();
}

function highlightEntityScreen(ctx, ent, mat, xf, colorCss, lineWidth = 2.5, dash = []) {
  const type = ent?.type;
  if (!type) return;
  ctx.save();
  ctx.strokeStyle = colorCss;
  ctx.lineWidth = lineWidth;
  ctx.setLineDash(dash);
  ctx.beginPath();
  if (type === "LINE") {
    const a = xf.worldToScreen(...applyMat(mat, ent.x1, ent.y1));
    const b = xf.worldToScreen(...applyMat(mat, ent.x2, ent.y2));
    ctx.moveTo(a[0], a[1]);
    ctx.lineTo(b[0], b[1]);
    ctx.stroke();
  } else if (type === "LWPOLYLINE") {
    if (tracePolyPath(ctx, ent.pts, !!ent.closed, mat, xf)) ctx.stroke();
  } else if (type === "CIRCLE") {
    const segs = 48, pts = [];
    for (let i = 0; i < segs; i++) {
      const a = (i * 2 * Math.PI) / segs;
      pts.push([ent.cx + ent.r * Math.cos(a), ent.cy + ent.r * Math.sin(a)]);
    }
    if (tracePolyPath(ctx, pts, true, mat, xf)) ctx.stroke();
  } else if (type === "ARC") {
    const s = Number(ent.startAngle) || 0;
    let sweep = (Number(ent.endAngle) || 0) - s;
    while (sweep <= 0) sweep += 2 * Math.PI;
    const steps = Math.max(6, Math.min(48, Math.ceil(sweep / (Math.PI / 20))));
    const pts = [];
    for (let i = 0; i <= steps; i++) {
      const a = s + (sweep * i) / steps;
      pts.push([ent.cx + ent.r * Math.cos(a), ent.cy + ent.r * Math.sin(a)]);
    }
    if (tracePolyPath(ctx, pts, false, mat, xf)) ctx.stroke();
  } else if (type === "ELLIPSE") {
    const mx = Number(ent.mx) || 0, my = Number(ent.my) || 0;
    const ratio = Number(ent.ratio) || 1;
    const s = Number(ent.startParam) || 0;
    const e = ent.endParam != null ? Number(ent.endParam) : 2 * Math.PI;
    let sweep = e - s;
    while (sweep <= 0) sweep += 2 * Math.PI;
    const steps = Math.max(12, Math.min(64, Math.ceil(sweep / (Math.PI / 24))));
    const pts = [];
    for (let i = 0; i <= steps; i++) {
      const t = s + (sweep * i) / steps;
      pts.push([ent.cx + mx * Math.cos(t) - my * ratio * Math.sin(t), ent.cy + my * Math.cos(t) + mx * ratio * Math.sin(t)]);
    }
    if (tracePolyPath(ctx, pts, Math.abs(sweep - 2 * Math.PI) < 1e-3, mat, xf)) ctx.stroke();
  } else if (type === "SPLINE") {
    const pts = Array.isArray(ent.sampled) && ent.sampled.length >= 2 ? ent.sampled : sampleCatmullSpline(ent.controlPts || [], !!ent.closed);
    if (tracePolyPath(ctx, pts, !!ent.closed, mat, xf)) ctx.stroke();
  } else if (type === "HATCH") {
    for (const lp of ent.loops || []) tracePolyPath(ctx, lp, true, mat, xf);
    ctx.stroke();
  } else if (type === "WALL") {
    if (Array.isArray(ent.pts) && ent.pts.length >= 2) {
      tracePolyPath(ctx, ent.pts, false, mat, xf);
      ctx.stroke();
    }
  } else if (type === "TEXT" || type === "MTEXT" || type === "INSERT") {
    const p = xf.worldToScreen(...applyMat(mat, Number(ent.x) || 0, Number(ent.y) || 0));
    ctx.strokeRect(p[0] - 8, p[1] - 8, 16, 16);
  } else if (type === "DIMENSION") {
    if (ent.p1 && ent.p2) {
      const a = xf.worldToScreen(...applyMat(mat, ent.p1[0], ent.p1[1]));
      const b = xf.worldToScreen(...applyMat(mat, ent.p2[0], ent.p2[1]));
      ctx.moveTo(a[0], a[1]);
      ctx.lineTo(b[0], b[1]);
      ctx.stroke();
    }
  }
  ctx.restore();
}

function entityAnchorWorld(ent) {
  if (!ent) return null;
  if (ent.type === "LINE") return [(ent.x1 + ent.x2) * 0.5, (ent.y1 + ent.y2) * 0.5];
  if (ent.type === "CIRCLE" || ent.type === "ARC" || ent.type === "ELLIPSE") return [ent.cx, ent.cy];
  if (ent.type === "LWPOLYLINE" || ent.type === "WALL") {
    const pts = ent.pts || [];
    if (!pts.length) return null;
    let sx = 0, sy = 0;
    for (const p of pts) { sx += p[0]; sy += p[1]; }
    return [sx / pts.length, sy / pts.length];
  }
  if (ent.type === "HATCH") {
    const lp = ent.loops?.[0] || [];
    if (!lp.length) return null;
    let sx = 0, sy = 0;
    for (const p of lp) { sx += p[0]; sy += p[1]; }
    return [sx / lp.length, sy / lp.length];
  }
  if (ent.x != null && ent.y != null) return [ent.x, ent.y];
  return null;
}

/**
 * Hi-DPI 2D HUD overlay renderer drawn over the WebGL2 (or Canvas2D fallback) drawing canvas.
 * @param {CanvasRenderingContext2D} ctx
 * @param {object} scene
 * @param {object} viewTransform
 * @param {object} hudState
 */
export function renderCadHud2D(ctx, scene, viewTransform = {}, hudState = {}) {
  if (!ctx) return;
  const darkMode = hudState.darkMode !== false;
  const w = Math.max(1, Number(viewTransform.viewW ?? hudState.viewW ?? ctx.canvas.clientWidth) || 1);
  const h = Math.max(1, Number(viewTransform.viewH ?? hudState.viewH ?? ctx.canvas.clientHeight) || 1);
  const dpr = Math.max(1, Number(hudState.dpr ?? window.devicePixelRatio) || 1);

  ctx.save();
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  if (!scene) {
    ctx.restore();
    return;
  }

  const xf = makeTransformHelpers(scene, viewTransform);
  const layerMap = buildLayerMap(scene);
  const blocks = scene.blocks || {};
  const unitsCode = scene.units?.code || "";

  // 1. Adaptive Grid + Origin UCS Triad
  const gridVisible = hudState.gridVisible ?? scene.grid?.visible ?? true;
  const [wx0, wy1] = xf.screenToWorld(0, 0);
  const [wx1, wy0] = xf.screenToWorld(w, h);
  const visMinX = Math.min(wx0, wx1);
  const visMaxX = Math.max(wx0, wx1);
  const visMinY = Math.min(wy0, wy1);
  const visMaxY = Math.max(wy0, wy1);

  if (gridVisible) {
    const minor = niceGridStep(scene.grid?.spacing || 100, xf.pxPerWorldX);
    const majorEvery = Math.max(2, Number(scene.grid?.major_every) || 5);
    const major = minor * majorEvery;

    const startX = Math.floor(visMinX / minor) * minor;
    const startY = Math.floor(visMinY / minor) * minor;
    const minorColor = darkMode ? "rgba(255,255,255,0.045)" : "rgba(15,23,42,0.055)";
    const majorColor = darkMode ? "rgba(255,255,255,0.10)" : "rgba(15,23,42,0.12)";

    ctx.save();
    ctx.lineWidth = 1;
    // Minor lines
    ctx.strokeStyle = minorColor;
    ctx.beginPath();
    let count = 0;
    for (let x = startX; x <= visMaxX && count < 400; x += minor, count++) {
      if (Math.abs(Math.round(x / major) * major - x) < minor * 1e-3) continue;
      const [sx] = xf.worldToScreen(x, 0);
      const px = Math.round(sx) + 0.5;
      ctx.moveTo(px, 0);
      ctx.lineTo(px, h);
    }
    count = 0;
    for (let y = startY; y <= visMaxY && count < 400; y += minor, count++) {
      if (Math.abs(Math.round(y / major) * major - y) < minor * 1e-3) continue;
      const [, sy] = xf.worldToScreen(0, y);
      const py = Math.round(sy) + 0.5;
      ctx.moveTo(0, py);
      ctx.lineTo(w, py);
    }
    ctx.stroke();

    // Major lines
    ctx.strokeStyle = majorColor;
    ctx.beginPath();
    count = 0;
    for (let x = Math.floor(visMinX / major) * major; x <= visMaxX && count < 200; x += major, count++) {
      const [sx] = xf.worldToScreen(x, 0);
      const px = Math.round(sx) + 0.5;
      ctx.moveTo(px, 0);
      ctx.lineTo(px, h);
    }
    count = 0;
    for (let y = Math.floor(visMinY / major) * major; y <= visMaxY && count < 200; y += major, count++) {
      const [, sy] = xf.worldToScreen(0, y);
      const py = Math.round(sy) + 0.5;
      ctx.moveTo(0, py);
      ctx.lineTo(w, py);
    }
    ctx.stroke();

    // Sheet frame boundary subtle dashed outline
    if (scene.frame) {
      const [f0x, f0y] = xf.worldToScreen(scene.frame.minX, scene.frame.maxY);
      const [f1x, f1y] = xf.worldToScreen(scene.frame.maxX, scene.frame.minY);
      ctx.strokeStyle = darkMode ? "rgba(56,189,248,0.22)" : "rgba(14,99,107,0.22)";
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(f0x, f0y, f1x - f0x, f1y - f0y);
      ctx.setLineDash([]);
    }

    // Origin UCS axis indicator at world (0,0)
    const [ox, oy] = xf.worldToScreen(0, 0);
    if (ox > -60 && ox < w + 60 && oy > -60 && oy < h + 60) {
      const arm = 26;
      ctx.lineWidth = 1.8;
      ctx.strokeStyle = "#ef4444";
      ctx.beginPath();
      ctx.moveTo(ox, oy);
      ctx.lineTo(ox + arm, oy);
      ctx.stroke();
      ctx.strokeStyle = "#22c55e";
      ctx.beginPath();
      ctx.moveTo(ox, oy);
      ctx.lineTo(ox, oy - arm);
      ctx.stroke();
      ctx.fillStyle = darkMode ? "#e5e7eb" : "#111827";
      ctx.fillRect(ox - 2.5, oy - 2.5, 5, 5);
      ctx.font = '700 9.5px "Space Mono", monospace';
      ctx.fillStyle = "#ef4444";
      ctx.fillText("X", ox + arm + 3, oy + 3);
      ctx.fillStyle = "#22c55e";
      ctx.fillText("Y", ox - 3, oy - arm - 4);
    }
    ctx.restore();
  }

  // 2. Detail Regions (calibrated inset viewports)
  for (const reg of scene.units?.detail_regions || []) {
    if (!reg) continue;
    const [r0x, r0y] = xf.worldToScreen(reg.minX, reg.maxY);
    const [r1x, r1y] = xf.worldToScreen(reg.maxX, reg.minY);
    if (r1x < 0 || r0x > w || r1y < 0 || r0y > h) continue;
    ctx.save();
    ctx.strokeStyle = "#f59e0b";
    ctx.lineWidth = 1.25;
    ctx.setLineDash([5, 4]);
    ctx.strokeRect(r0x, r0y, r1x - r0x, r1y - r0y);
    ctx.setLineDash([]);
    if (reg.label) {
      ctx.font = '600 10px "Space Mono", monospace';
      ctx.fillStyle = "#f59e0b";
      ctx.fillText(`${reg.label} (×${reg.scale_multiplier ?? 1})`, r0x + 4, r0y - 4);
    }
    ctx.restore();
  }

  // 3. Text, MText & Dimension Labels/Ticks over WebGL2
  if (hudState.drawTextAndDims !== false) {
    let candidates = null;
    if (hudState.hudSpatialIndex?.queryBBox) {
      candidates = hudState.hudSpatialIndex.queryBBox(visMinX, visMinY, visMaxX, visMaxY);
    } else if (Array.isArray(hudState.hudEntities)) {
      candidates = hudState.hudEntities;
    } else if (hudState.spatialIndex?.queryBBox) {
      candidates = hudState.spatialIndex.queryBBox(visMinX, visMinY, visMaxX, visMaxY);
    }
    if (!Array.isArray(candidates)) candidates = scene.entities || [];

    const blockOverlayCache = new Map();
    const blockHasOverlay = (blkName, depth = 0) => {
      if (!blkName || depth > 6) return false;
      if (blockOverlayCache.has(blkName)) return blockOverlayCache.get(blkName);
      blockOverlayCache.set(blkName, false); // cycle guard
      const blk = blocks[blkName];
      let has = false;
      if (blk && Array.isArray(blk.entities)) {
        for (const sub of blk.entities) {
          if (!sub) continue;
          const t = sub.type;
          if (
            t === "TEXT" ||
            t === "MTEXT" ||
            t === "DIMENSION" ||
            (t === "WALL" && Array.isArray(sub.openings) && sub.openings.length > 0) ||
            (t === "INSERT" && blockHasOverlay(sub.block, depth + 1))
          ) {
            has = true;
            break;
          }
        }
      }
      blockOverlayCache.set(blkName, has);
      return has;
    };

    const identity = [1, 0, 0, 1, 0, 0];
    let textBudget = 0;
    const drawOverlayEnt = (ent, parentLayer, mat, inhColor, depth) => {
      if (!ent || textBudget > 25000) return;
      const t = ent.type;
      if (
        t !== "TEXT" &&
        t !== "MTEXT" &&
        t !== "DIMENSION" &&
        t !== "INSERT" &&
        !(t === "WALL" && Array.isArray(ent.openings) && ent.openings.length > 0)
      ) {
        return;
      }
      if (t === "INSERT" && (depth >= 6 || !blockHasOverlay(ent.block, depth))) return;
      const entLayer = !ent.layer || (depth > 0 && ent.layer === "0") ? parentLayer : ent.layer;
      const layerObj = layerMap.get(entLayer) || layerMap.get("0");
      if (layerObj?.on === false || layerObj?.frozen) return;
      const colorCss = resolveCadColorCss(ent, layerMap, darkMode, inhColor);
      if (t === "TEXT" || t === "MTEXT") {
        textBudget++;
        drawTextEntity2D(ctx, ent, mat, xf, colorCss, darkMode);
      } else if (t === "DIMENSION") {
        textBudget++;
        drawDimensionEntity2D(ctx, ent, mat, xf, colorCss, darkMode, false, unitsCode);
      } else if (t === "WALL") {
        textBudget++;
        drawWallEntity2D(ctx, ent, mat, xf, colorCss, false);
      } else if (t === "INSERT") {
        const blk = blocks[ent.block];
        if (!blk || !Array.isArray(blk.entities)) return;
        const rad = ((Number(ent.rotation) || 0) * Math.PI) / 180;
        const c = Math.cos(rad), s = Math.sin(rad);
        const sx = Number(ent.sx ?? 1) || 1, sy = Number(ent.sy ?? 1) || 1;
        const bx = Number(blk.base?.[0]) || 0, by = Number(blk.base?.[1]) || 0;
        const a = c * sx, b = s * sx, cc = -s * sy, d = c * sy;
        const tx = (Number(ent.x) || 0) - (a * bx + cc * by);
        const ty = (Number(ent.y) || 0) - (b * bx + d * by);
        const childMat = mulMat(mat, [a, b, cc, d, tx, ty]);
        for (const sub of blk.entities) drawOverlayEnt(sub, entLayer, childMat, colorCss, depth + 1);
      }
    };
    for (let i = 0; i < candidates.length; i++) {
      const ent = candidates[i];
      drawOverlayEnt(ent, ent?.layer || "0", identity, null, 0);
    }
  }

  // 4. Takeoff-binding highlights & subtle pills (O(1) via entityById + boundEntities)
  const selectedIds = hudState.selectedIds instanceof Set ? hudState.selectedIds : new Set(hudState.selectedIds || []);
  const hoveredId = hudState.hoveredId || null;
  const conditionsById = hudState.conditionsById || {};
  const showBindings = !!hudState.showBindings;
  const identity = [1, 0, 0, 1, 0, 0];

  if (showBindings || hoveredId || selectedIds.size) {
    let activeEnts;
    if (hudState.entityById instanceof Map) {
      const seen = new Set();
      activeEnts = [];
      if (showBindings) {
        const bound = Array.isArray(hudState.boundEntities) ? hudState.boundEntities : (scene.entities || []);
        for (let i = 0; i < bound.length; i++) {
          const ent = bound[i];
          if (ent?.takeoff_binding && !seen.has(ent)) {
            seen.add(ent);
            activeEnts.push(ent);
          }
        }
      }
      if (hoveredId) {
        const hEnt = hudState.entityById.get(hoveredId);
        if (hEnt && !seen.has(hEnt)) {
          seen.add(hEnt);
          activeEnts.push(hEnt);
        }
      }
      if (selectedIds.size) {
        for (const sid of selectedIds) {
          const sEnt = hudState.entityById.get(sid);
          if (sEnt && !seen.has(sEnt)) {
            seen.add(sEnt);
            activeEnts.push(sEnt);
          }
        }
      }
    } else {
      activeEnts = scene.entities || [];
    }

    for (let i = 0; i < activeEnts.length; i++) {
      const ent = activeEnts[i];
      if (!ent) continue;
      const isSel = selectedIds.has(ent.id);
      const isHov = hoveredId && ent.id === hoveredId;
      const binding = ent.takeoff_binding;
      if (binding && (showBindings || isSel || isHov)) {
        const cond = conditionsById[binding.condition_id];
        const bCol = cond?.color || "#10b981";
        highlightEntityScreen(ctx, ent, identity, xf, bCol, isHov || isSel ? 4.5 : 2.5, []);
        const anchor = entityAnchorWorld(ent);
        if (anchor && (showBindings || isHov)) {
          const [bx, by] = xf.worldToScreen(anchor[0], anchor[1]);
          if (bx >= -40 && bx <= w + 40 && by >= -20 && by <= h + 20) {
            const tag = cond?.finish_tag || "LINKED";
            ctx.save();
            ctx.font = '700 9.5px "Space Mono", monospace';
            const tw = ctx.measureText(tag).width;
            ctx.fillStyle = darkMode ? "rgba(15,23,42,0.9)" : "rgba(255,255,255,0.92)";
            ctx.strokeStyle = bCol;
            ctx.lineWidth = 1;
            ctx.fillRect(bx - tw * 0.5 - 4, by - 9, tw + 8, 16);
            ctx.strokeRect(bx - tw * 0.5 - 4, by - 9, tw + 8, 16);
            ctx.fillStyle = bCol;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText(tag, bx, by - 1);
            ctx.restore();
          }
        }
      }
      if (isHov && !isSel) {
        highlightEntityScreen(ctx, ent, identity, xf, darkMode ? "rgba(56,189,248,0.65)" : "rgba(14,99,107,0.65)", 3, []);
      }
      if (isSel) {
        highlightEntityScreen(ctx, ent, identity, xf, darkMode ? "#38bdf8" : "#0284c7", 2.5, []);
      }
    }
  }

  // 5. Interactive Grip Handles on selected entities
  if (Array.isArray(hudState.grips) && hudState.grips.length > 0) {
    for (let i = 0; i < hudState.grips.length; i++) {
      const g = hudState.grips[i];
      if (!g || (!g.pt && !Number.isFinite(g.x))) continue;
      drawGripHandle(ctx, g, xf, hudState.hotGripIndex === i, darkMode);
    }
  }

  // 6. Polar / Ortho Tracking Rays
  if (hudState.trackingRay?.origin && hudState.trackingRay?.dir) {
    const [ox, oy] = xf.worldToScreen(hudState.trackingRay.origin[0], hudState.trackingRay.origin[1]);
    const dx = hudState.trackingRay.dir[0];
    const dy = -hudState.trackingRay.dir[1]; // screen Y flipped
    const len = Math.hypot(dx, dy) || 1;
    const span = Math.max(w, h) * 1.5;
    ctx.save();
    ctx.strokeStyle = hudState.trackingRay.ortho ? "#22c55e" : "#38bdf8";
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(ox - (dx / len) * span, oy - (dy / len) * span);
    ctx.lineTo(ox + (dx / len) * span, oy + (dy / len) * span);
    ctx.stroke();
    ctx.restore();
  }

  // 7. Enclosed Room Preview (from Pick Room)
  if (hudState.previewRoom?.outer?.length >= 3) {
    ctx.save();
    ctx.beginPath();
    const outer = hudState.previewRoom.outer;
    const o0 = xf.worldToScreen(outer[0][0], outer[0][1]);
    ctx.moveTo(o0[0], o0[1]);
    for (let i = 1; i < outer.length; i++) {
      const op = xf.worldToScreen(outer[i][0], outer[i][1]);
      ctx.lineTo(op[0], op[1]);
    }
    ctx.closePath();
    for (const hole of hudState.previewRoom.holes || []) {
      if (hole.length < 3) continue;
      const h0 = xf.worldToScreen(hole[0][0], hole[0][1]);
      ctx.moveTo(h0[0], h0[1]);
      for (let i = 1; i < hole.length; i++) {
        const hp = xf.worldToScreen(hole[i][0], hole[i][1]);
        ctx.lineTo(hp[0], hp[1]);
      }
      ctx.closePath();
    }
    ctx.fillStyle = "rgba(56, 189, 248, 0.22)";
    ctx.fill("evenodd");
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.restore();
  }

  // 8. Active Command Rubber-Band & Preview Entities
  const preview = hudState.commandPreview;
  if (preview) {
    const drawGuide = (seg) => {
      if (!seg || seg.length < 2) return;
      const [p1, p2] = seg;
      const s1 = xf.worldToScreen(p1[0], p1[1]);
      const s2 = xf.worldToScreen(p2[0], p2[1]);
      ctx.save();
      ctx.strokeStyle = darkMode ? "#38bdf8" : "#0284c7";
      ctx.lineWidth = 1.5;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(s1[0], s1[1]);
      ctx.lineTo(s2[0], s2[1]);
      ctx.stroke();
      ctx.restore();
    };
    if (preview.rubberBand) drawGuide(preview.rubberBand);
    for (const g of preview.guides || []) drawGuide(g);
    for (const pe of preview.entities || []) {
      if (pe?.type === "DIMENSION") {
        drawDimensionEntity2D(ctx, pe, identity, xf, darkMode ? "#38bdf8" : "#0284c7", darkMode, true, unitsCode);
      } else {
        highlightEntityScreen(ctx, pe, identity, xf, darkMode ? "#38bdf8" : "#0284c7", 1.75, [6, 4]);
      }
    }
    for (const pt of preview.points || []) {
      const [sx, sy] = xf.worldToScreen(pt[0], pt[1]);
      ctx.save();
      ctx.fillStyle = "#38bdf8";
      ctx.beginPath();
      ctx.arc(sx, sy, 3.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
  }

  // 9. Window (L->R blue solid) vs Crossing (R->L green dashed) Selection Marquee
  if (hudState.marquee) {
    const { x1, y1, x2, y2, mode } = hudState.marquee;
    const isCrossing = mode === "crossing";
    const rx = Math.min(x1, x2), ry = Math.min(y1, y2);
    const rw = Math.abs(x2 - x1), rh = Math.abs(y2 - y1);
    ctx.save();
    ctx.fillStyle = isCrossing ? "rgba(34, 197, 94, 0.12)" : "rgba(56, 189, 248, 0.12)";
    ctx.strokeStyle = isCrossing ? "#22c55e" : "#38bdf8";
    ctx.lineWidth = 1.5;
    if (isCrossing) ctx.setLineDash([6, 4]);
    ctx.fillRect(rx, ry, rw, rh);
    ctx.strokeRect(rx, ry, rw, rh);
    ctx.restore();
  }

  // 10. OSNAP Marker & Tooltip
  if (hudState.osnap) {
    drawOsnapMarker(ctx, hudState.osnap, xf, darkMode);
  }

  // 11. Precision CAD Crosshair + Dynamic Input Cursor Readout
  if (hudState.cursorScreen && hudState.showCrosshair) {
    const [cx, cy] = hudState.cursorScreen;
    ctx.save();
    ctx.strokeStyle = darkMode ? "rgba(229,231,235,0.35)" : "rgba(17,24,39,0.28)";
    ctx.lineWidth = 1;
    const px = Math.round(cx) + 0.5;
    const py = Math.round(cy) + 0.5;
    ctx.beginPath();
    ctx.moveTo(0, py);
    ctx.lineTo(w, py);
    ctx.moveTo(px, 0);
    ctx.lineTo(px, h);
    ctx.stroke();
    if (hudState.showPickbox !== false) {
      ctx.strokeStyle = darkMode ? "rgba(229,231,235,0.75)" : "rgba(17,24,39,0.75)";
      ctx.strokeRect(px - 4.5, py - 4.5, 9, 9);
    }
    ctx.restore();
  }

  if (hudState.dynamicInput && hudState.cursorScreen) {
    const [cx, cy] = hudState.cursorScreen;
    const text = String(hudState.dynamicInput);
    ctx.save();
    ctx.font = '600 11px "Space Mono", monospace';
    const tw = ctx.measureText(text).width;
    const bx = Math.min(w - tw - 18, Math.max(8, cx + 16));
    const by = Math.min(h - 28, Math.max(8, cy + 16));
    ctx.fillStyle = darkMode ? "rgba(30, 36, 48, 0.94)" : "rgba(255, 255, 255, 0.95)";
    ctx.strokeStyle = darkMode ? "#38bdf8" : "#0e636b";
    ctx.lineWidth = 1;
    ctx.fillRect(bx, by, tw + 12, 20);
    ctx.strokeRect(bx, by, tw + 12, 20);
    ctx.fillStyle = darkMode ? "#e5e7eb" : "#111827";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(text, bx + 6, by + 10);
    ctx.restore();
  }

  ctx.restore();
}
