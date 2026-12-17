// High-performance WebGL2 batched 2D CAD geometry renderer.
// Compiles per-layer GPU vertex buffers (lines + triangles) in re-centered Float32 coordinates
// relative to the sheet frame center so pan/zoom runs at 60fps on 100k+ entities via a single
// mat3 uniform update, with zero buffer rebuilds on pan/zoom/theme/layer visibility/color edits.

const VERT_SRC = `#version 300 es
precision highp float;

in vec2 a_pos;
in vec4 a_color;
in float a_color_mode; // 0 = explicit RGB, 1 = BYLAYER (u_layer_color), 2 = ACI 7 swap (u_aci7_color)
in float a_dist;
in float a_ltype;      // 0=cont, 1=dashed, 2=center, 3=hidden, 4=phantom, 5=dot

uniform mat3 u_matrix;
uniform vec4 u_layer_color;
uniform vec4 u_aci7_color;
uniform float u_light_mode;

out vec4 v_color;
out float v_dist;
out float v_ltype;

void main() {
  vec3 clip = u_matrix * vec3(a_pos, 1.0);
  gl_Position = vec4(clip.xy, 0.0, 1.0);
  if (a_color_mode > 1.5) {
    v_color = vec4(u_aci7_color.rgb, u_aci7_color.a * a_color.a);
  } else if (a_color_mode > 0.5) {
    v_color = vec4(u_layer_color.rgb, u_layer_color.a * a_color.a);
  } else {
    v_color = a_color;
  }
  if (u_light_mode > 0.5 && a_color_mode < 1.5) {
    float lum = dot(v_color.rgb, vec3(0.2126, 0.7152, 0.0722));
    if (lum > 0.52) {
      if (v_color.r > 0.8 && v_color.g > 0.75 && v_color.b < 0.35) {
        v_color.rgb = vec3(0.706, 0.325, 0.035);
      } else if (v_color.g > 0.75 && v_color.r < 0.35 && v_color.b > 0.75) {
        v_color.rgb = vec3(0.012, 0.412, 0.631);
      } else if (v_color.g > 0.75 && v_color.r < 0.35 && v_color.b < 0.35) {
        v_color.rgb = vec3(0.082, 0.502, 0.239);
      } else {
        float k = 0.42 / max(lum, 0.001);
        v_color.rgb *= clamp(k, 0.35, 0.75);
      }
    }
  } else if (u_light_mode < 0.5 && a_color_mode < 1.5) {
    if (v_color.b > 0.55 && v_color.r < 0.30 && v_color.g < 0.45) {
      v_color.rgb = vec3(max(v_color.r, 0.302 * v_color.b), max(v_color.g, 0.580 * v_color.b), max(v_color.b, 0.96));
    }
  }
  v_dist = a_dist;
  v_ltype = a_ltype;
}
`;

const FRAG_SRC = `#version 300 es
precision highp float;

in vec4 v_color;
in float v_dist;
in float v_ltype;

uniform float u_px_per_world;

out vec4 outColor;

void main() {
  int lt = int(v_ltype + 0.5);
  if (lt > 0) {
    float px = v_dist * u_px_per_world;
    if (lt == 1) {
      if (mod(px, 14.0) > 9.0) discard;
    } else if (lt == 2) {
      float m = mod(px, 24.0);
      if ((m > 14.0 && m < 17.0) || m > 21.0) discard;
    } else if (lt == 3) {
      if (mod(px, 8.0) > 4.5) discard;
    } else if (lt == 4) {
      float m = mod(px, 28.0);
      if ((m > 14.0 && m < 17.0) || (m > 19.5 && m < 22.5) || m > 25.5) discard;
    } else if (lt == 5) {
      if (mod(px, 6.0) > 2.0) discard;
    }
  }
  outColor = v_color;
}
`;

const VERT_QUAD_SRC = `#version 300 es
precision highp float;

in vec2 a_quad; // x in [0,1] along segment, y in [-0.5, 0.5] across line width
in vec2 a_pos0;
in vec2 a_pos1;
in vec4 a_color0;
in float a_mode0;
in float a_dist0;
in float a_dist1;
in float a_ltype0;

uniform mat3 u_matrix;
uniform vec4 u_layer_color;
uniform vec4 u_aci7_color;
uniform float u_light_mode;
uniform vec2 u_viewport;
uniform float u_line_width_px;

out vec4 v_color;
out float v_dist;
out float v_ltype;
out float v_edge;
out float v_half_w;

void main() {
  vec2 c0 = (u_matrix * vec3(a_pos0, 1.0)).xy;
  vec2 c1 = (u_matrix * vec3(a_pos1, 1.0)).xy;
  vec2 halfVp = max(u_viewport * 0.5, vec2(1.0));
  vec2 dpx = (c1 - c0) * halfVp;
  float segPx = length(dpx);
  vec2 dirPx = segPx > 1e-4 ? dpx / segPx : vec2(1.0, 0.0);
  vec2 perpPx = vec2(-dirPx.y, dirPx.x);
  float renderW = u_line_width_px + 0.8;
  vec2 centerClip = mix(c0, c1, a_quad.x);
  vec2 offsetPx = perpPx * (a_quad.y * renderW) + dirPx * ((a_quad.x - 0.5) * min(u_line_width_px * 0.5, 1.5));
  gl_Position = vec4(centerClip + offsetPx / halfVp, 0.0, 1.0);

  if (a_mode0 > 1.5) {
    v_color = vec4(u_aci7_color.rgb, u_aci7_color.a * a_color0.a);
  } else if (a_mode0 > 0.5) {
    v_color = vec4(u_layer_color.rgb, u_layer_color.a * a_color0.a);
  } else {
    v_color = a_color0;
  }
  if (u_light_mode > 0.5 && a_mode0 < 1.5) {
    float lum = dot(v_color.rgb, vec3(0.2126, 0.7152, 0.0722));
    if (lum > 0.52) {
      if (v_color.r > 0.8 && v_color.g > 0.75 && v_color.b < 0.35) {
        v_color.rgb = vec3(0.706, 0.325, 0.035);
      } else if (v_color.g > 0.75 && v_color.r < 0.35 && v_color.b > 0.75) {
        v_color.rgb = vec3(0.012, 0.412, 0.631);
      } else if (v_color.g > 0.75 && v_color.r < 0.35 && v_color.b < 0.35) {
        v_color.rgb = vec3(0.082, 0.502, 0.239);
      } else {
        float k = 0.42 / max(lum, 0.001);
        v_color.rgb *= clamp(k, 0.35, 0.75);
      }
    }
  } else if (u_light_mode < 0.5 && a_mode0 < 1.5) {
    if (v_color.b > 0.55 && v_color.r < 0.30 && v_color.g < 0.45) {
      v_color.rgb = vec3(max(v_color.r, 0.302 * v_color.b), max(v_color.g, 0.580 * v_color.b), max(v_color.b, 0.96));
    }
  }
  v_dist = mix(a_dist0, a_dist1, a_quad.x);
  v_ltype = a_ltype0;
  v_edge = a_quad.y * renderW;
  v_half_w = u_line_width_px * 0.5;
}
`;

const FRAG_QUAD_SRC = `#version 300 es
precision highp float;

in vec4 v_color;
in float v_dist;
in float v_ltype;
in float v_edge;
in float v_half_w;

uniform float u_px_per_world;

out vec4 outColor;

void main() {
  int lt = int(v_ltype + 0.5);
  if (lt > 0) {
    float px = v_dist * u_px_per_world;
    if (lt == 1) {
      if (mod(px, 14.0) > 9.0) discard;
    } else if (lt == 2) {
      float m = mod(px, 24.0);
      if ((m > 14.0 && m < 17.0) || m > 21.0) discard;
    } else if (lt == 3) {
      if (mod(px, 8.0) > 4.5) discard;
    } else if (lt == 4) {
      float m = mod(px, 28.0);
      if ((m > 14.0 && m < 17.0) || (m > 19.5 && m < 22.5) || m > 25.5) discard;
    } else if (lt == 5) {
      if (mod(px, 6.0) > 2.0) discard;
    }
  }
  float aa = clamp(v_half_w - abs(v_edge) + 0.55, 0.0, 1.0);
  if (aa <= 0.01) discard;
  outColor = vec4(v_color.rgb, v_color.a * aa);
}
`;

// Floats per vertex: pos(2) + color(4) + colorMode(1) + dist(1) + ltype(1)
const STRIDE_FLOATS = 9;
const STRIDE_BYTES = STRIDE_FLOATS * 4;

// Standard AutoCAD Color Index 1..9 + 250..255 + HSV 10..249
const ACI_BASE = {
  1: [1.0, 0.0, 0.0],
  2: [1.0, 1.0, 0.0],
  3: [0.0, 1.0, 0.0],
  4: [0.0, 1.0, 1.0],
  5: [0.0, 0.0, 1.0],
  6: [1.0, 0.0, 1.0],
  7: [1.0, 1.0, 1.0],
  8: [0.502, 0.502, 0.502],
  9: [0.753, 0.753, 0.753],
  250: [0.2, 0.2, 0.2],
  251: [0.314, 0.314, 0.314],
  252: [0.412, 0.412, 0.412],
  253: [0.51, 0.51, 0.51],
  254: [0.745, 0.745, 0.745],
  255: [1.0, 1.0, 1.0],
};

function hsvToRgb(hDeg, s, v) {
  const h = ((hDeg % 360) + 360) % 360;
  const c = v * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = v - c;
  let r = 0, g = 0, b = 0;
  if (h < 60) { r = c; g = x; }
  else if (h < 120) { r = x; g = c; }
  else if (h < 180) { g = c; b = x; }
  else if (h < 240) { g = x; b = c; }
  else if (h < 300) { r = x; b = c; }
  else { r = c; b = x; }
  return [r + m, g + m, b + m];
}

function rawAciRgb(aci) {
  const idx = Math.round(Number(aci));
  if (ACI_BASE[idx]) return ACI_BASE[idx];
  if (idx >= 10 && idx <= 249) {
    const hueIdx = Math.floor((idx - 10) / 10);
    const shade = (idx - 10) % 10;
    const hue = hueIdx * 15;
    const sat = shade % 2 === 0 ? 1.0 : 0.5;
    const valTable = [1.0, 0.8, 0.6, 0.5, 0.3];
    const val = valTable[Math.floor(shade / 2)] ?? 1.0;
    return hsvToRgb(hue, sat, val);
  }
  return null;
}

export function ensureLightContrastRgb([r, g, b], darkMode = true) {
  if (darkMode) {
    // Lift saturated dark blues (e.g. ACI 5 #0000FF) for >= 4.5:1 contrast against #14181F
    if (b > 0.55 && r < 0.30 && g < 0.45) {
      return [Math.max(r, 0.302 * b), Math.max(g, 0.580 * b), Math.max(b, 0.96)];
    }
    return [r, g, b];
  }
  const lum = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  if (lum <= 0.52) return [r, g, b];
  if (r > 0.8 && g > 0.75 && b < 0.35) return [0.706, 0.325, 0.035]; // #B45309 amber
  if (g > 0.75 && r < 0.35 && b > 0.75) return [0.012, 0.412, 0.631]; // #0369A1 deep cyan-blue
  if (g > 0.75 && r < 0.35 && b < 0.35) return [0.082, 0.502, 0.239]; // #15803D deep green
  const k = Math.max(0.35, Math.min(0.75, 0.42 / Math.max(lum, 0.001)));
  return [r * k, g * k, b * k];
}

export function aciToRgb(aci, darkMode = true) {
  const idx = Math.round(Number(aci));
  if (idx === 7) return darkMode ? [1.0, 1.0, 1.0] : [0.067, 0.094, 0.153];
  const rgb = rawAciRgb(idx);
  if (!rgb) return darkMode ? [1.0, 1.0, 1.0] : [0.067, 0.094, 0.153];
  return ensureLightContrastRgb(rgb, darkMode);
}

export function parseHexRgba(hex, alpha = 1) {
  if (typeof hex !== "string") return null;
  const clean = hex.trim().replace(/^#/, "");
  if (clean.length === 3) {
    const r = parseInt(clean[0] + clean[0], 16) / 255;
    const g = parseInt(clean[1] + clean[1], 16) / 255;
    const b = parseInt(clean[2] + clean[2], 16) / 255;
    if (Number.isFinite(r + g + b)) return [r, g, b, alpha];
  } else if (clean.length === 6 || clean.length === 8) {
    const r = parseInt(clean.slice(0, 2), 16) / 255;
    const g = parseInt(clean.slice(2, 4), 16) / 255;
    const b = parseInt(clean.slice(4, 6), 16) / 255;
    const a = clean.length === 8 ? parseInt(clean.slice(6, 8), 16) / 255 : alpha;
    if (Number.isFinite(r + g + b + a)) return [r, g, b, a];
  }
  return null;
}

function resolveLayerRgba(layer, darkMode) {
  if (!layer) return aciToRgb(7, darkMode).concat(1);
  if (layer.color && typeof layer.color === "string") {
    const parsed = parseHexRgba(layer.color, 1);
    if (parsed) {
      const [r, g, b] = ensureLightContrastRgb(parsed, darkMode);
      return [r, g, b, parsed[3]];
    }
  }
  const aci = layer.aci ?? 7;
  const [r, g, b] = aciToRgb(aci, darkMode);
  return [r, g, b, 1];
}

function classifyEntityColor(ent, inheritedColor, inheritedMode) {
  if (ent.color && typeof ent.color === "string") {
    const upper = ent.color.trim().toUpperCase();
    if (upper === "BYLAYER") return { rgba: [1, 1, 1, 1], mode: 1.0 };
    if (upper === "BYBLOCK") return { rgba: inheritedColor, mode: inheritedMode };
    const parsed = parseHexRgba(ent.color, 1);
    if (parsed) return { rgba: parsed, mode: 0.0 };
  }
  const aci = ent.aci;
  if (aci == null || aci === 256) return { rgba: [1, 1, 1, 1], mode: 1.0 };
  if (aci === 0) return { rgba: inheritedColor, mode: inheritedMode };
  if (aci === 7) return { rgba: [1, 1, 1, 1], mode: 2.0 };
  const rgb = rawAciRgb(aci) || [1.0, 1.0, 1.0];
  return { rgba: [rgb[0], rgb[1], rgb[2], 1], mode: 0.0 };
}

function resolveLinetypeCode(lt, layerLt) {
  const raw = (!lt || String(lt).toUpperCase() === "BYLAYER" ? layerLt : lt) || "CONTINUOUS";
  const u = String(raw).toUpperCase();
  if (u.includes("CENTER")) return 2.0;
  if (u.includes("PHANTOM")) return 4.0;
  if (u.includes("HIDDEN")) return 3.0;
  if (u.includes("DOT") && !u.includes("DASH")) return 5.0;
  if (u.includes("DASH")) return 1.0;
  return 0.0;
}

class FloatBuilder {
  constructor(initialFloats = 1024) {
    this.data = new Float32Array(initialFloats);
    this.length = 0;
  }
  ensure(extra) {
    const need = this.length + extra;
    if (need <= this.data.length) return;
    let nextCap = this.data.length * 2;
    while (nextCap < need) nextCap *= 2;
    const next = new Float32Array(nextCap);
    next.set(this.data.subarray(0, this.length));
    this.data = next;
  }
  pushVertex(x, y, r, g, b, a, mode, dist, ltype) {
    this.ensure(STRIDE_FLOATS);
    const d = this.data;
    let i = this.length;
    d[i++] = x;
    d[i++] = y;
    d[i++] = r;
    d[i++] = g;
    d[i++] = b;
    d[i++] = a;
    d[i++] = mode;
    d[i++] = dist;
    d[i++] = ltype;
    this.length = i;
  }
  pushSegment(x1, y1, x2, y2, rgba, mode, ltype, distOffset = 0) {
    const segLen = Math.hypot(x2 - x1, y2 - y1);
    if (!(segLen > 1e-12)) return distOffset;
    this.pushVertex(x1, y1, rgba[0], rgba[1], rgba[2], rgba[3], mode, distOffset, ltype);
    this.pushVertex(x2, y2, rgba[0], rgba[1], rgba[2], rgba[3], mode, distOffset + segLen, ltype);
    return distOffset + segLen;
  }
  pushTriangle(x1, y1, x2, y2, x3, y3, rgba, mode) {
    this.pushVertex(x1, y1, rgba[0], rgba[1], rgba[2], rgba[3], mode, 0, 0);
    this.pushVertex(x2, y2, rgba[0], rgba[1], rgba[2], rgba[3], mode, 0, 0);
    this.pushVertex(x3, y3, rgba[0], rgba[1], rgba[2], rgba[3], mode, 0, 0);
  }
  trim() {
    return this.data.subarray(0, this.length);
  }
}

function sampleBulgeArc(p1, p2, bulge) {
  const x1 = p1[0], y1 = p1[1];
  const x2 = p2[0], y2 = p2[1];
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
    const a = pts[i];
    const b = pts[(i + 1) % pts.length];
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
  } else if (out.length > 0) {
    out.push([out[0][0], out[0][1]]);
  }
  return out;
}

function sampleCatmullSpline(controlPts, closed) {
  if (!Array.isArray(controlPts) || controlPts.length < 2) return [];
  if (controlPts.length === 2) return controlPts.map((p) => [p[0], p[1]]);
  const pts = closed ? [...controlPts, controlPts[0], controlPts[1], controlPts[2 % controlPts.length]] : [controlPts[0], ...controlPts, controlPts[controlPts.length - 1]];
  const startIdx = closed ? 1 : 1;
  const endIdx = closed ? controlPts.length + 1 : pts.length - 2;
  const out = [];
  const segs = 12;
  for (let i = startIdx; i < endIdx; i++) {
    const p0 = pts[i - 1], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2];
    for (let j = 0; j < segs; j++) {
      const t = j / segs;
      const t2 = t * t, t3 = t2 * t;
      const x = 0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * t + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2 + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3);
      const y = 0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * t + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2 + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3);
      out.push([x, y]);
    }
  }
  if (closed && out.length) out.push([out[0][0], out[0][1]]);
  else out.push([controlPts[controlPts.length - 1][0], controlPts[controlPts.length - 1][1]]);
  return out;
}

function signedArea2(ring) {
  let a = 0;
  for (let i = 0; i < ring.length; i++) {
    const [x1, y1] = ring[i];
    const [x2, y2] = ring[(i + 1) % ring.length];
    a += x1 * y2 - x2 * y1;
  }
  return a;
}

function pointInTri(px, py, ax, ay, bx, by, cx, cy) {
  const c1 = (bx - ax) * (py - ay) - (by - ay) * (px - ax);
  const c2 = (cx - bx) * (py - by) - (cy - by) * (px - bx);
  const c3 = (ax - cx) * (py - cy) - (ay - cy) * (px - cx);
  return c1 >= -1e-9 && c2 >= -1e-9 && c3 >= -1e-9;
}

function bridgeHoleIntoOuter(outer, hole) {
  if (hole.length < 3 || outer.length < 3) return outer;
  let hi = 0;
  for (let i = 1; i < hole.length; i++) {
    if (hole[i][0] > hole[hi][0]) hi = i;
  }
  const hx = hole[hi][0], hy = hole[hi][1];
  let bestIdx = 0;
  let bestScore = Infinity;
  for (let i = 0; i < outer.length; i++) {
    const ox = outer[i][0], oy = outer[i][1];
    if (ox >= hx - 1e-9) {
      const dist = Math.hypot(ox - hx, oy - hy);
      if (dist < bestScore) {
        bestScore = dist;
        bestIdx = i;
      }
    }
  }
  if (!Number.isFinite(bestScore)) {
    for (let i = 0; i < outer.length; i++) {
      const dist = Math.hypot(outer[i][0] - hx, outer[i][1] - hy);
      if (dist < bestScore) { bestScore = dist; bestIdx = i; }
    }
  }
  const rotatedHole = [];
  for (let k = 0; k <= hole.length; k++) rotatedHole.push(hole[(hi + k) % hole.length]);
  return [
    ...outer.slice(0, bestIdx + 1),
    ...rotatedHole,
    outer[bestIdx],
    ...outer.slice(bestIdx + 1),
  ];
}

function triangulateLoopSet(rawLoops) {
  if (!Array.isArray(rawLoops) || rawLoops.length === 0) return [];
  const rings = rawLoops
    .map((lp) => {
      const sampled = samplePolylinePts(lp, true);
      if (sampled.length > 1) sampled.pop();
      const dedup = [];
      for (const pt of sampled) {
        const prev = dedup[dedup.length - 1];
        if (!prev || Math.hypot(pt[0] - prev[0], pt[1] - prev[1]) > 1e-9) dedup.push(pt);
      }
      if (dedup.length > 2 && Math.hypot(dedup[0][0] - dedup[dedup.length - 1][0], dedup[0][1] - dedup[dedup.length - 1][1]) < 1e-9) {
        dedup.pop();
      }
      return dedup;
    })
    .filter((r) => r.length >= 3);
  if (!rings.length) return [];

  let outerIdx = 0;
  let maxAbsArea = -1;
  for (let i = 0; i < rings.length; i++) {
    const aa = Math.abs(signedArea2(rings[i]));
    if (aa > maxAbsArea) { maxAbsArea = aa; outerIdx = i; }
  }
  let poly = rings[outerIdx].slice();
  if (signedArea2(poly) < 0) poly.reverse();

  const holes = [];
  for (let i = 0; i < rings.length; i++) {
    if (i === outerIdx) continue;
    const h = rings[i].slice();
    if (signedArea2(h) > 0) h.reverse();
    holes.push(h);
  }
  holes.sort((a, b) => {
    const ax = Math.max(...a.map((p) => p[0]));
    const bx = Math.max(...b.map((p) => p[0]));
    return bx - ax;
  });
  for (const h of holes) poly = bridgeHoleIntoOuter(poly, h);

  if (poly.length > 1200) {
    // Fast triangle fan fallback for giant boundary loops
    const tris = [];
    const p0 = poly[0];
    for (let i = 1; i < poly.length - 1; i++) {
      tris.push(p0[0], p0[1], poly[i][0], poly[i][1], poly[i + 1][0], poly[i + 1][1]);
    }
    return tris;
  }

  const idx = poly.map((_, i) => i);
  const tris = [];
  let guard = poly.length * poly.length + 16;
  let i = 0;
  while (idx.length >= 3 && guard-- > 0) {
    const n = idx.length;
    const prev = idx[(i + n - 1) % n];
    const curr = idx[i % n];
    const next = idx[(i + 1) % n];
    const [ax, ay] = poly[prev];
    const [bx, by] = poly[curr];
    const [cx, cy] = poly[next];
    const cross = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
    if (cross > 1e-10) {
      let contains = false;
      for (let k = 0; k < n; k++) {
        const vi = idx[k];
        if (vi === prev || vi === curr || vi === next) continue;
        if (pointInTri(poly[vi][0], poly[vi][1], ax, ay, bx, by, cx, cy)) {
          contains = true;
          break;
        }
      }
      if (!contains) {
        tris.push(ax, ay, bx, by, cx, cy);
        idx.splice(i % n, 1);
        i = i % Math.max(1, idx.length);
        continue;
      }
    }
    i = (i + 1) % n;
  }
  return tris;
}

/**
 * Generate even-odd clipped pattern hatch segments for non-solid HATCH entities.
 * @param {Array<Array<[number, number, number?]>>} rawLoops
 * @param {{ pattern?: string, scale?: number, angle?: number }} [opts]
 * @returns {Array<[number, number, number, number]>}
 */
export function generateHatchPatternLines(rawLoops, opts = {}) {
  if (!Array.isArray(rawLoops) || rawLoops.length === 0) return [];
  const rings = [];
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const lp of rawLoops) {
    const sampled = samplePolylinePts(lp, true);
    if (sampled.length < 3) continue;
    rings.push(sampled);
    for (const [x, y] of sampled) {
      if (x < minX) minX = x;
      if (x > maxX) maxX = x;
      if (y < minY) minY = y;
      if (y > maxY) maxY = y;
    }
  }
  const span = Math.max(maxX - minX, maxY - minY);
  if (!rings.length || !(span > 1e-9)) return [];

  const pat = String(opts.pattern || "ANSI31").toUpperCase();
  const baseDeg = Number(opts.angle) || 0;
  let anglesDeg;
  if (pat.includes("NET") || pat.includes("GRID") || pat.includes("SQUARE")) {
    anglesDeg = [baseDeg, baseDeg + 90];
  } else if (pat.includes("37") || pat.includes("CROSS") || pat.includes("MESH")) {
    anglesDeg = [baseDeg + 45, baseDeg + 135];
  } else if (pat.includes("HORIZ")) {
    anglesDeg = [baseDeg];
  } else {
    anglesDeg = [baseDeg + 45];
  }

  const rawScale = Number(opts.scale) > 0 ? Number(opts.scale) : 1;
  const approxBase = span > 500 ? rawScale * 120 : rawScale * 0.25;
  const step = Math.max(span / 42, Math.min(span / 5, approxBase || span / 16));
  const out = [];

  for (const deg of anglesDeg) {
    const rad = (deg * Math.PI) / 180;
    const ux = Math.cos(rad), uy = Math.sin(rad);
    const nx = -uy, ny = ux;
    let vMin = Infinity, vMax = -Infinity;
    for (const ring of rings) {
      for (const [x, y] of ring) {
        const v = x * nx + y * ny;
        if (v < vMin) vMin = v;
        if (v > vMax) vMax = v;
      }
    }
    let lineCount = 0;
    for (let v = vMin + step * 0.5; v < vMax && lineCount < 64; v += step, lineCount++) {
      const hits = [];
      for (const ring of rings) {
        for (let i = 0; i < ring.length - 1; i++) {
          const [ax, ay] = ring[i];
          const [bx, by] = ring[i + 1];
          const va = ax * nx + ay * ny;
          const vb = bx * nx + by * ny;
          if ((va <= v && vb > v) || (vb <= v && va > v)) {
            const t = (v - va) / (vb - va);
            const x = ax + t * (bx - ax);
            const y = ay + t * (by - ay);
            hits.push(x * ux + y * uy);
          }
        }
      }
      if (hits.length < 2) continue;
      hits.sort((a, b) => a - b);
      for (let i = 0; i + 1 < hits.length; i += 2) {
        const u0 = hits[i], u1 = hits[i + 1];
        if (u1 - u0 < 1e-6) continue;
        out.push([
          u0 * ux + v * nx,
          u0 * uy + v * ny,
          u1 * ux + v * nx,
          u1 * uy + v * ny,
        ]);
      }
    }
  }
  return out;
}

function applyMatPoint(m, x, y) {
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

function wallSegmentsWithOpenings(ent) {
  const pts = ent.pts;
  if (!Array.isArray(pts) || pts.length < 2) return [];
  const t = Math.max(1e-6, Number(ent.thickness) || 1);
  const just = ent.justification || "center";
  const offLeft = just === "left" ? t : just === "right" ? 0 : t * 0.5;
  const offRight = just === "left" ? 0 : just === "right" ? -t : -t * 0.5;
  const openings = Array.isArray(ent.openings) ? ent.openings : [];
  const out = [];
  let cumDist = 0;
  for (let i = 0; i < pts.length - 1; i++) {
    const [x1, y1] = pts[i];
    const [x2, y2] = pts[i + 1];
    const len = Math.hypot(x2 - x1, y2 - y1);
    if (len < 1e-9) continue;
    const ux = (x2 - x1) / len, uy = (y2 - y1) / len;
    const nx = -uy, ny = ux;
    const segStart = cumDist;
    const segEnd = cumDist + len;
    cumDist = segEnd;

    // Collect solid intervals along [0, len]
    const cuts = [];
    for (const op of openings) {
      const oStart = Math.max(0, (Number(op.offset) || 0) - segStart);
      const oEnd = Math.min(len, oStart + (Number(op.width) || 0));
      if (oEnd > oStart + 1e-6) cuts.push([oStart, oEnd, op]);
    }
    cuts.sort((a, b) => a[0] - b[0]);

    const solids = [];
    let cursor = 0;
    for (const [cs, ce] of cuts) {
      if (cs > cursor + 1e-6) solids.push([cursor, cs]);
      cursor = Math.max(cursor, ce);
    }
    if (cursor < len - 1e-6) solids.push([cursor, len]);

    for (const [s0, s1] of solids) {
      const ax = x1 + ux * s0, ay = y1 + uy * s0;
      const bx = x1 + ux * s1, by = y1 + uy * s1;
      const l1 = [ax + nx * offLeft, ay + ny * offLeft];
      const l2 = [bx + nx * offLeft, by + ny * offLeft];
      const r1 = [ax + nx * offRight, ay + ny * offRight];
      const r2 = [bx + nx * offRight, by + ny * offRight];
      out.push({ kind: "wall_solid", l1, l2, r1, r2 });
    }
    for (const [cs, ce, op] of cuts) {
      const ax = x1 + ux * cs, ay = y1 + uy * cs;
      const bx = x1 + ux * ce, by = y1 + uy * ce;
      out.push({
        kind: "opening",
        opKind: op?.kind || "door",
        ax, ay, bx, by,
        nx, ny, offLeft, offRight,
        width: ce - cs,
      });
    }
  }
  return out;
}

function compileShader(gl, type, src) {
  const sh = gl.createShader(type);
  if (!sh) return null;
  gl.shaderSource(sh, src);
  gl.compileShader(sh);
  if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
    gl.deleteShader(sh);
    return null;
  }
  return sh;
}

function createProgram(gl, vertSrc = VERT_SRC, fragSrc = FRAG_SRC) {
  const vs = compileShader(gl, gl.VERTEX_SHADER, vertSrc);
  const fs = compileShader(gl, gl.FRAGMENT_SHADER, fragSrc);
  if (!vs || !fs) {
    if (vs) gl.deleteShader(vs);
    if (fs) gl.deleteShader(fs);
    return null;
  }
  const prog = gl.createProgram();
  gl.attachShader(prog, vs);
  gl.attachShader(prog, fs);
  gl.linkProgram(prog);
  gl.deleteShader(vs);
  gl.deleteShader(fs);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    gl.deleteProgram(prog);
    return null;
  }
  return prog;
}

/**
 * Create a WebGL2 batched 2D CAD renderer.
 * @param {HTMLCanvasElement} canvas
 */
export function createCadWebGLRenderer(canvas) {
  let gl = null;
  let program = null;
  let locs = null;
  let quadProg = null;
  let quadLocs = null;
  let quadUnitVbo = null;
  let contextLost = false;
  let disposed = false;
  let cachedScene = null;
  let cachedDark = true;
  let viewW = 1;
  let viewH = 1;
  let dpr = 1;

  // Map<layerName, { layerMeta, lineVao, lineVbo, lineCount, quadVao, triVao, triVbo, triCount }>
  const layerBatches = new Map();
  let originX = 0;
  let originY = 0;
  let frame = { minX: 0, minY: 0, maxX: 1000, maxY: 1000 };
  let logicalW = 1600;
  let logicalH = 1200;
  const listeners = new Set();

  function initGL() {
    if (!canvas || disposed) return false;
    try {
      gl = canvas.getContext("webgl2", {
        alpha: true,
        antialias: true,
        preserveDrawingBuffer: false,
        powerPreference: "high-performance",
      });
    } catch {
      gl = null;
    }
    if (!gl) return false;
    program = createProgram(gl, VERT_SRC, FRAG_SRC);
    if (!program) {
      gl = null;
      return false;
    }
    locs = {
      a_pos: gl.getAttribLocation(program, "a_pos"),
      a_color: gl.getAttribLocation(program, "a_color"),
      a_color_mode: gl.getAttribLocation(program, "a_color_mode"),
      a_dist: gl.getAttribLocation(program, "a_dist"),
      a_ltype: gl.getAttribLocation(program, "a_ltype"),
      u_matrix: gl.getUniformLocation(program, "u_matrix"),
      u_layer_color: gl.getUniformLocation(program, "u_layer_color"),
      u_aci7_color: gl.getUniformLocation(program, "u_aci7_color"),
      u_px_per_world: gl.getUniformLocation(program, "u_px_per_world"),
      u_light_mode: gl.getUniformLocation(program, "u_light_mode"),
    };
    quadProg = createProgram(gl, VERT_QUAD_SRC, FRAG_QUAD_SRC);
    if (quadProg) {
      quadLocs = {
        a_quad: gl.getAttribLocation(quadProg, "a_quad"),
        a_pos0: gl.getAttribLocation(quadProg, "a_pos0"),
        a_pos1: gl.getAttribLocation(quadProg, "a_pos1"),
        a_color0: gl.getAttribLocation(quadProg, "a_color0"),
        a_mode0: gl.getAttribLocation(quadProg, "a_mode0"),
        a_dist0: gl.getAttribLocation(quadProg, "a_dist0"),
        a_dist1: gl.getAttribLocation(quadProg, "a_dist1"),
        a_ltype0: gl.getAttribLocation(quadProg, "a_ltype0"),
        u_matrix: gl.getUniformLocation(quadProg, "u_matrix"),
        u_layer_color: gl.getUniformLocation(quadProg, "u_layer_color"),
        u_aci7_color: gl.getUniformLocation(quadProg, "u_aci7_color"),
        u_px_per_world: gl.getUniformLocation(quadProg, "u_px_per_world"),
        u_light_mode: gl.getUniformLocation(quadProg, "u_light_mode"),
        u_viewport: gl.getUniformLocation(quadProg, "u_viewport"),
        u_line_width_px: gl.getUniformLocation(quadProg, "u_line_width_px"),
      };
      quadUnitVbo = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, quadUnitVbo);
      gl.bufferData(
        gl.ARRAY_BUFFER,
        new Float32Array([
          0, -0.5, 1, -0.5, 1, 0.5,
          0, -0.5, 1, 0.5, 0, 0.5,
        ]),
        gl.STATIC_DRAW
      );
      gl.bindBuffer(gl.ARRAY_BUFFER, null);
    }
    return true;
  }

  initGL();

  const onLost = (e) => {
    e.preventDefault();
    contextLost = true;
    clearBatches();
    for (const cb of listeners) {
      try { cb({ lost: true }); } catch { /* ignore */ }
    }
  };

  const onRestored = () => {
    contextLost = false;
    if (initGL() && cachedScene) {
      uploadScene(cachedScene, cachedDark);
    }
    for (const cb of listeners) {
      try { cb({ lost: false }); } catch { /* ignore */ }
    }
  };

  if (canvas?.addEventListener) {
    canvas.addEventListener("webglcontextlost", onLost);
    canvas.addEventListener("webglcontextrestored", onRestored);
  }

  function clearBatches() {
    if (gl && !gl.isContextLost()) {
      for (const b of layerBatches.values()) {
        if (b.lineVbo) gl.deleteBuffer(b.lineVbo);
        if (b.lineVao) gl.deleteVertexArray(b.lineVao);
        if (b.quadVao) gl.deleteVertexArray(b.quadVao);
        if (b.triVbo) gl.deleteBuffer(b.triVbo);
        if (b.triVao) gl.deleteVertexArray(b.triVao);
      }
    }
    layerBatches.clear();
  }

  function makeQuadVao(lineVbo, lineCount) {
    if (!gl || !quadProg || !quadLocs || !quadUnitVbo || !lineVbo || lineCount < 2) return null;
    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);

    if (quadLocs.a_quad >= 0) {
      gl.bindBuffer(gl.ARRAY_BUFFER, quadUnitVbo);
      gl.enableVertexAttribArray(quadLocs.a_quad);
      gl.vertexAttribPointer(quadLocs.a_quad, 2, gl.FLOAT, false, 8, 0);
    }

    const instStride = STRIDE_BYTES * 2;
    gl.bindBuffer(gl.ARRAY_BUFFER, lineVbo);
    const bindInst = (loc, size, offset) => {
      if (loc < 0) return;
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, size, gl.FLOAT, false, instStride, offset);
      gl.vertexAttribDivisor(loc, 1);
    };
    bindInst(quadLocs.a_pos0, 2, 0);
    bindInst(quadLocs.a_color0, 4, 8);
    bindInst(quadLocs.a_mode0, 1, 24);
    bindInst(quadLocs.a_dist0, 1, 28);
    bindInst(quadLocs.a_ltype0, 1, 32);
    bindInst(quadLocs.a_pos1, 2, STRIDE_BYTES);
    bindInst(quadLocs.a_dist1, 1, STRIDE_BYTES + 28);

    gl.bindVertexArray(null);
    return vao;
  }

  function makeVao(floats, withQuad = false) {
    if (!gl || !floats.length) return { vao: null, vbo: null, quadVao: null, count: 0 };
    const vao = gl.createVertexArray();
    const vbo = gl.createBuffer();
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
    gl.bufferData(gl.ARRAY_BUFFER, floats, gl.STATIC_DRAW);

    gl.enableVertexAttribArray(locs.a_pos);
    gl.vertexAttribPointer(locs.a_pos, 2, gl.FLOAT, false, STRIDE_BYTES, 0);

    gl.enableVertexAttribArray(locs.a_color);
    gl.vertexAttribPointer(locs.a_color, 4, gl.FLOAT, false, STRIDE_BYTES, 8);

    gl.enableVertexAttribArray(locs.a_color_mode);
    gl.vertexAttribPointer(locs.a_color_mode, 1, gl.FLOAT, false, STRIDE_BYTES, 24);

    gl.enableVertexAttribArray(locs.a_dist);
    gl.vertexAttribPointer(locs.a_dist, 1, gl.FLOAT, false, STRIDE_BYTES, 28);

    gl.enableVertexAttribArray(locs.a_ltype);
    gl.vertexAttribPointer(locs.a_ltype, 1, gl.FLOAT, false, STRIDE_BYTES, 32);

    gl.bindVertexArray(null);
    const count = floats.length / STRIDE_FLOATS;
    const quadVao = withQuad ? makeQuadVao(vbo, count) : null;
    return { vao, vbo, quadVao, count };
  }

  function uploadScene(scene, darkMode = true) {
    cachedScene = scene || null;
    cachedDark = !!darkMode;
    if (!gl || contextLost || gl.isContextLost()) return;
    clearBatches();
    if (!scene) return;

    const rawFrame = scene.frame || scene.extents || { minX: 0, minY: 0, maxX: 1000, maxY: 1000 };
    const fMinX = Number.isFinite(rawFrame.minX) ? rawFrame.minX : 0;
    const fMinY = Number.isFinite(rawFrame.minY) ? rawFrame.minY : 0;
    const fMaxX = Number.isFinite(rawFrame.maxX) && rawFrame.maxX > fMinX ? rawFrame.maxX : fMinX + 1000;
    const fMaxY = Number.isFinite(rawFrame.maxY) && rawFrame.maxY > fMinY ? rawFrame.maxY : fMinY + 1000;
    frame = { minX: fMinX, minY: fMinY, maxX: fMaxX, maxY: fMaxY };
    originX = (fMinX + fMaxX) * 0.5;
    originY = (fMinY + fMaxY) * 0.5;

    logicalW = Math.max(1, Number(scene.viewport?.logical_w) || 1600);
    logicalH = Math.max(1, Number(scene.viewport?.logical_h) || logicalW * ((fMaxY - fMinY) / (fMaxX - fMinX)));

    const layerMap = new Map();
    for (const l of scene.layers || []) {
      if (l?.name) layerMap.set(l.name, l);
    }
    if (!layerMap.has("0")) {
      layerMap.set("0", { name: "0", aci: 7, color: null, linetype: "CONTINUOUS", on: true, frozen: false });
    }

    const builders = new Map();
    const getBuilders = (layerName) => {
      const name = layerName || "0";
      let entry = builders.get(name);
      if (!entry) {
        entry = { lines: new FloatBuilder(1024), tris: new FloatBuilder(256) };
        builders.set(name, entry);
      }
      return entry;
    };

    const blocks = scene.blocks || {};
    let expandedBudget = 0;
    const MAX_EXPANDED = 350000;

    function pushPolylineTransformed(lineB, pts, closed, mat, rgba, mode, ltype) {
      const sampled = samplePolylinePts(pts, closed);
      if (sampled.length < 2) return;
      let dist = 0;
      let prev = applyMatPoint(mat, sampled[0][0], sampled[0][1]);
      for (let i = 1; i < sampled.length; i++) {
        const cur = applyMatPoint(mat, sampled[i][0], sampled[i][1]);
        dist = lineB.pushSegment(prev[0] - originX, prev[1] - originY, cur[0] - originX, cur[1] - originY, rgba, mode, ltype, dist);
        prev = cur;
      }
    }

    function emitEntity(ent, parentLayer, mat, inhColor, inhMode, inhLtype, depth) {
      if (!ent || expandedBudget > MAX_EXPANDED) return;
      expandedBudget++;
      const entLayer = !ent.layer || (depth > 0 && ent.layer === "0") ? parentLayer : ent.layer;
      const layerObj = layerMap.get(entLayer) || layerMap.get("0");
      const { lines, tris } = getBuilders(entLayer);
      const { rgba, mode } = classifyEntityColor(ent, inhColor, inhMode);
      const ltype = resolveLinetypeCode(ent.linetype === "BYBLOCK" ? inhLtype : ent.linetype, layerObj?.linetype);
      const type = ent.type;

      if (type === "LINE") {
        const p1 = applyMatPoint(mat, ent.x1, ent.y1);
        const p2 = applyMatPoint(mat, ent.x2, ent.y2);
        lines.pushSegment(p1[0] - originX, p1[1] - originY, p2[0] - originX, p2[1] - originY, rgba, mode, ltype, 0);
      } else if (type === "LWPOLYLINE") {
        pushPolylineTransformed(lines, ent.pts, !!ent.closed, mat, rgba, mode, ltype);
      } else if (type === "CIRCLE") {
        const segs = 48;
        const pts = [];
        for (let i = 0; i < segs; i++) {
          const a = (i * 2 * Math.PI) / segs;
          pts.push([ent.cx + ent.r * Math.cos(a), ent.cy + ent.r * Math.sin(a)]);
        }
        pushPolylineTransformed(lines, pts, true, mat, rgba, mode, ltype);
      } else if (type === "ARC") {
        const s = Number(ent.startAngle) || 0;
        let e = Number(ent.endAngle) || 0;
        let sweep = e - s;
        while (sweep <= 0) sweep += 2 * Math.PI;
        if (sweep > 2 * Math.PI) sweep = 2 * Math.PI;
        const steps = Math.max(6, Math.min(48, Math.ceil(sweep / (Math.PI / 20))));
        const pts = [];
        for (let i = 0; i <= steps; i++) {
          const a = s + (sweep * i) / steps;
          pts.push([ent.cx + ent.r * Math.cos(a), ent.cy + ent.r * Math.sin(a)]);
        }
        pushPolylineTransformed(lines, pts, false, mat, rgba, mode, ltype);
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
          const ct = Math.cos(t), st = Math.sin(t);
          pts.push([
            ent.cx + mx * ct - my * ratio * st,
            ent.cy + my * ct + mx * ratio * st,
          ]);
        }
        pushPolylineTransformed(lines, pts, Math.abs(sweep - 2 * Math.PI) < 1e-3, mat, rgba, mode, ltype);
      } else if (type === "SPLINE") {
        const pts = Array.isArray(ent.sampled) && ent.sampled.length >= 2
          ? ent.sampled
          : sampleCatmullSpline(ent.controlPts || [], !!ent.closed);
        pushPolylineTransformed(lines, pts, !!ent.closed && !(Array.isArray(ent.sampled) && ent.sampled.length >= 2), mat, rgba, mode, ltype);
      } else if (type === "HATCH") {
        const loops = ent.loops || [];
        if (ent.solid) {
          const transformedLoops = loops.map((lp) =>
            lp.map((p) => {
              const tp = applyMatPoint(mat, p[0], p[1]);
              return p.length > 2 ? [tp[0], tp[1], p[2]] : tp;
            })
          );
          const triCoords = triangulateLoopSet(transformedLoops);
          const fillRgba = [rgba[0], rgba[1], rgba[2], rgba[3] * 0.45];
          for (let i = 0; i + 5 < triCoords.length; i += 6) {
            tris.pushTriangle(
              triCoords[i] - originX, triCoords[i + 1] - originY,
              triCoords[i + 2] - originX, triCoords[i + 3] - originY,
              triCoords[i + 4] - originX, triCoords[i + 5] - originY,
              fillRgba,
              mode
            );
          }
        } else {
          for (const lp of loops) {
            pushPolylineTransformed(lines, lp, true, mat, rgba, mode, ltype);
          }
          const transformedLoops = loops.map((lp) =>
            lp.map((p) => {
              const tp = applyMatPoint(mat, p[0], p[1]);
              return p.length > 2 ? [tp[0], tp[1], p[2]] : tp;
            })
          );
          const patColor = [rgba[0], rgba[1], rgba[2], rgba[3] * 0.65];
          const rotOffset = ((Number(ent.angle) || 0) + (Math.atan2(mat[1], mat[0]) * 180) / Math.PI);
          const patSegs = generateHatchPatternLines(transformedLoops, {
            pattern: ent.pattern,
            scale: ent.scale,
            angle: rotOffset,
          });
          for (const [hx1, hy1, hx2, hy2] of patSegs) {
            lines.pushSegment(hx1 - originX, hy1 - originY, hx2 - originX, hy2 - originY, patColor, mode, 0);
          }
        }
      } else if (type === "WALL") {
        const segs = wallSegmentsWithOpenings(ent);
        const wallFill = [rgba[0], rgba[1], rgba[2], rgba[3] * 0.18];
        for (const s of segs) {
          if (s.kind === "wall_solid") {
            const l1 = applyMatPoint(mat, s.l1[0], s.l1[1]);
            const l2 = applyMatPoint(mat, s.l2[0], s.l2[1]);
            const r1 = applyMatPoint(mat, s.r1[0], s.r1[1]);
            const r2 = applyMatPoint(mat, s.r2[0], s.r2[1]);
            lines.pushSegment(l1[0] - originX, l1[1] - originY, l2[0] - originX, l2[1] - originY, rgba, mode, ltype);
            lines.pushSegment(r1[0] - originX, r1[1] - originY, r2[0] - originX, r2[1] - originY, rgba, mode, ltype);
            lines.pushSegment(l1[0] - originX, l1[1] - originY, r1[0] - originX, r1[1] - originY, rgba, mode, ltype);
            lines.pushSegment(l2[0] - originX, l2[1] - originY, r2[0] - originX, r2[1] - originY, rgba, mode, ltype);
            tris.pushTriangle(
              l1[0] - originX, l1[1] - originY,
              l2[0] - originX, l2[1] - originY,
              r2[0] - originX, r2[1] - originY,
              wallFill, mode
            );
            tris.pushTriangle(
              l1[0] - originX, l1[1] - originY,
              r2[0] - originX, r2[1] - originY,
              r1[0] - originX, r1[1] - originY,
              wallFill, mode
            );
          } else if (s.kind === "opening") {
            const a = applyMatPoint(mat, s.ax, s.ay);
            const b = applyMatPoint(mat, s.bx, s.by);
            lines.pushSegment(a[0] - originX, a[1] - originY, b[0] - originX, b[1] - originY, rgba, mode, 1.0);
          }
        }
      } else if (type === "DIMENSION") {
        const p1 = ent.p1, p2 = ent.p2, defPt = ent.defPt;
        if (p1 && p2 && defPt) {
          const dx = p2[0] - p1[0], dy = p2[1] - p1[1];
          const len = Math.hypot(dx, dy);
          if (len > 1e-9) {
            let ux = dx / len, uy = dy / len;
            if (ent.dimType === "linear") {
              if (Math.abs(defPt[1] - p1[1]) >= Math.abs(defPt[0] - p1[0])) { ux = 1; uy = 0; }
              else { ux = 0; uy = 1; }
            }
            const nx = -uy, ny = ux;
            const proj = (defPt[0] - p1[0]) * nx + (defPt[1] - p1[1]) * ny;
            const d1 = [p1[0] + nx * proj, p1[1] + ny * proj];
            const d2 = [p2[0] + nx * proj, p2[1] + ny * proj];
            const m1 = applyMatPoint(mat, p1[0], p1[1]);
            const m2 = applyMatPoint(mat, p2[0], p2[1]);
            const md1 = applyMatPoint(mat, d1[0], d1[1]);
            const md2 = applyMatPoint(mat, d2[0], d2[1]);
            lines.pushSegment(m1[0] - originX, m1[1] - originY, md1[0] - originX, md1[1] - originY, rgba, mode, 0);
            lines.pushSegment(m2[0] - originX, m2[1] - originY, md2[0] - originX, md2[1] - originY, rgba, mode, 0);
            lines.pushSegment(md1[0] - originX, md1[1] - originY, md2[0] - originX, md2[1] - originY, rgba, mode, 0);
          }
        }
      } else if (type === "INSERT" && depth < 8) {
        const blk = blocks[ent.block];
        if (!blk || !Array.isArray(blk.entities)) return;
        const rad = ((Number(ent.rotation) || 0) * Math.PI) / 180;
        const c = Math.cos(rad), s = Math.sin(rad);
        const sx = Number(ent.sx ?? 1) || 1;
        const sy = Number(ent.sy ?? 1) || 1;
        const bx = Number(blk.base?.[0]) || 0;
        const by = Number(blk.base?.[1]) || 0;
        const x = Number(ent.x) || 0;
        const y = Number(ent.y) || 0;
        // T(x,y) * R(rad) * S(sx, sy) * T(-bx, -by)
        const a = c * sx, b = s * sx, cc = -s * sy, d = c * sy;
        const tx = x - (a * bx + cc * by);
        const ty = y - (b * bx + d * by);
        const childMat = mulMat(mat, [a, b, cc, d, tx, ty]);
        const childInhColor = mode === 1.0 ? resolveLayerRgba(layerObj, true) : rgba;
        const childInhMode = mode === 1.0 ? (layerObj?.aci === 7 && !layerObj?.color ? 2.0 : 0.0) : mode;
        const childInhLt = ent.linetype || layerObj?.linetype || "CONTINUOUS";
        for (const sub of blk.entities) {
          emitEntity(sub, entLayer, childMat, childInhColor, childInhMode, childInhLt, depth + 1);
        }
      }
    }

    const identity = [1, 0, 0, 1, 0, 0];
    for (const ent of scene.entities || []) {
      emitEntity(ent, ent?.layer || "0", identity, [1, 1, 1, 1], 1.0, "CONTINUOUS", 0);
    }

    for (const [layerName, { lines, tris }] of builders.entries()) {
      const layerMeta = layerMap.get(layerName) || { name: layerName, aci: 7, color: null, on: true, frozen: false };
      const lBuf = makeVao(lines.trim(), true);
      const tBuf = makeVao(tris.trim(), false);
      if (lBuf.count === 0 && tBuf.count === 0) continue;
      layerBatches.set(layerName, {
        layerMeta,
        lineVao: lBuf.vao,
        lineVbo: lBuf.vbo,
        quadVao: lBuf.quadVao,
        lineCount: lBuf.count,
        triVao: tBuf.vao,
        triVbo: tBuf.vbo,
        triCount: tBuf.count,
      });
    }
  }

  function updateLayers(layers) {
    if (!Array.isArray(layers)) return;
    const map = new Map();
    for (const l of layers) if (l?.name) map.set(l.name, l);
    for (const [name, batch] of layerBatches.entries()) {
      if (map.has(name)) batch.layerMeta = map.get(name);
    }
  }

  function resize(w, h, nextDpr = window.devicePixelRatio || 1) {
    viewW = Math.max(1, Number(w) || 1);
    viewH = Math.max(1, Number(h) || 1);
    dpr = Math.max(1, Number(nextDpr) || 1);
    if (!canvas) return;
    const pw = Math.max(1, Math.round(viewW * dpr));
    const ph = Math.max(1, Math.round(viewH * dpr));
    if (canvas.width !== pw) canvas.width = pw;
    if (canvas.height !== ph) canvas.height = ph;
    if (gl && !contextLost && !gl.isContextLost()) {
      gl.viewport(0, 0, pw, ph);
    }
  }

  function render(viewTransform = {}, darkMode = true, opts = {}) {
    cachedDark = !!darkMode;
    if (!gl || contextLost || gl.isContextLost()) return false;

    const wCss = Math.max(1, Number(viewTransform.viewW ?? viewW) || 1);
    const hCss = Math.max(1, Number(viewTransform.viewH ?? viewH) || 1);
    if (opts.transparent) {
      gl.clearColor(0, 0, 0, 0);
    } else if (darkMode) {
      gl.clearColor(0.07843, 0.09412, 0.12157, 1.0); // #14181F
    } else {
      gl.clearColor(1.0, 1.0, 1.0, 1.0);
    }
    gl.clear(gl.COLOR_BUFFER_BIT);
    if (!cachedScene || layerBatches.size === 0) return true;

    const tfScale = Number(viewTransform.scale ?? viewTransform.s ?? 1) || 1;
    const tfX = Number(viewTransform.x ?? 0) || 0;
    const tfY = Number(viewTransform.y ?? 0) || 0;
    const offX = Number(viewTransform.panelOffsetX ?? 0) || 0;
    const offY = Number(viewTransform.panelOffsetY ?? 0) || 0;

    const fw = Math.max(1e-9, frame.maxX - frame.minX);
    const fh = Math.max(1e-9, frame.maxY - frame.minY);
    const sx = (logicalW / fw) * tfScale;
    const sy = (logicalH / fh) * tfScale;

    const originScreenX = tfX + (offX + ((originX - frame.minX) / fw) * logicalW) * tfScale;
    const originScreenY = tfY + (offY + (1.0 - (originY - frame.minY) / fh) * logicalH) * tfScale;

    const m00 = (2.0 * sx) / wCss;
    const m11 = (2.0 * sy) / hCss;
    const tx = (originScreenX / wCss) * 2.0 - 1.0;
    const ty = 1.0 - (originScreenY / hCss) * 2.0;

    // Column-major mat3
    const mat = new Float32Array([
      m00, 0, 0,
      0, m11, 0,
      tx, ty, 1,
    ]);

    const pxPerWorld = Math.max(1e-9, (Math.abs(sx) + Math.abs(sy)) * 0.5);
    const lightFlag = darkMode ? 0.0 : 1.0;
    const aci7 = aciToRgb(7, darkMode);

    gl.useProgram(program);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    gl.uniformMatrix3fv(locs.u_matrix, false, mat);
    gl.uniform1f(locs.u_px_per_world, pxPerWorld);
    gl.uniform1f(locs.u_light_mode, lightFlag);
    gl.uniform4f(locs.u_aci7_color, aci7[0], aci7[1], aci7[2], 1.0);

    // Pass 1: filled triangles (hatches & wall poché)
    for (const b of layerBatches.values()) {
      const m = b.layerMeta;
      if (m?.on === false || m?.frozen) continue;
      if (!b.triVao || !b.triCount) continue;
      const lc = resolveLayerRgba(m, darkMode);
      gl.uniform4f(locs.u_layer_color, lc[0], lc[1], lc[2], lc[3]);
      gl.bindVertexArray(b.triVao);
      gl.drawArrays(gl.TRIANGLES, 0, b.triCount);
    }

    // Pass 2a: crisp 1px lines (layers <= 0.35mm)
    const thickBatches = [];
    for (const b of layerBatches.values()) {
      const m = b.layerMeta;
      if (m?.on === false || m?.frozen) continue;
      if (!b.lineVao || !b.lineCount) continue;
      const lwPx = Math.max(1.0, Math.min(4.0, (Number(m?.lineweight_mm) || 0.25) * 3.0));
      if (lwPx > 1.05 && quadProg && quadLocs && b.quadVao) {
        thickBatches.push({ b, lwPx });
        continue;
      }
      const lc = resolveLayerRgba(m, darkMode);
      gl.uniform4f(locs.u_layer_color, lc[0], lc[1], lc[2], lc[3]);
      gl.bindVertexArray(b.lineVao);
      gl.drawArrays(gl.LINES, 0, b.lineCount);
    }

    // Pass 2b: instanced screen-space quads for heavy lineweight_mm layers (e.g. A-WALL 0.50mm+)
    if (thickBatches.length > 0 && quadProg && quadLocs) {
      gl.useProgram(quadProg);
      gl.uniformMatrix3fv(quadLocs.u_matrix, false, mat);
      gl.uniform1f(quadLocs.u_px_per_world, pxPerWorld);
      gl.uniform1f(quadLocs.u_light_mode, lightFlag);
      gl.uniform4f(quadLocs.u_aci7_color, aci7[0], aci7[1], aci7[2], 1.0);
      gl.uniform2f(quadLocs.u_viewport, Math.max(1, wCss * dpr), Math.max(1, hCss * dpr));
      for (const { b, lwPx } of thickBatches) {
        const lc = resolveLayerRgba(b.layerMeta, darkMode);
        gl.uniform4f(quadLocs.u_layer_color, lc[0], lc[1], lc[2], lc[3]);
        gl.uniform1f(quadLocs.u_line_width_px, lwPx * dpr);
        gl.bindVertexArray(b.quadVao);
        gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, Math.floor(b.lineCount / 2));
      }
    }

    gl.bindVertexArray(null);
    return true;
  }

  function dispose() {
    disposed = true;
    clearBatches();
    if (canvas?.removeEventListener) {
      canvas.removeEventListener("webglcontextlost", onLost);
      canvas.removeEventListener("webglcontextrestored", onRestored);
    }
    if (gl && !gl.isContextLost()) {
      if (program) gl.deleteProgram(program);
      if (quadProg) gl.deleteProgram(quadProg);
      if (quadUnitVbo) gl.deleteBuffer(quadUnitVbo);
    }
    gl = null;
    program = null;
    quadProg = null;
    quadUnitVbo = null;
    cachedScene = null;
    listeners.clear();
  }

  return {
    isSupported: () => Boolean(gl && program && !contextLost && !gl.isContextLost() && !disposed),
    isContextLost: () => contextLost || Boolean(gl && gl.isContextLost()),
    onContextEvent: (cb) => {
      if (typeof cb === "function") listeners.add(cb);
      return () => listeners.delete(cb);
    },
    setScene: uploadScene,
    updateLayers,
    render,
    resize,
    dispose,
  };
}
