// Pure AutoCAD-style CAD Command Registry & State Machine.
// Covers Draw, Modify, Inquiry, and Takeoff commands with aliases, dynamic prompts,
// clickable options, rubber-band preview generation, Spacebar repeat, Esc cancel, and U vertex undo.
// Zero DOM, React, or Vite-only dependencies.

import { buildLayerMap, formatCadArea, formatCadLength, isEntityLocked, isEntityVisible } from "./coords.js";
import {
  arcToBulge,
  bulgeLoopSignedArea,
  cloneEntity,
  copyEntity,
  explodeEntity,
  extendEntity,
  filletEntities,
  chamferEntities,
  findEnclosedRoom,
  joinEntities,
  makeCadId,
  mirrorEntity,
  moveEntity,
  normAngle,
  offsetEntity,
  polygonSignedArea,
  rotateEntity,
  scaleEntity,
  stretchEntities,
  trimEntity,
} from "./cadMath.js";
import { bulgeLoopLength } from "./cadMetrics.js";
import { entityDistance } from "./cadSpatial.js";
import { parseCoordinateInput } from "./cadOsnap.js";

const TAU = Math.PI * 2;

export const CAD_COMMANDS = Object.freeze({
  SELECT:      { name: "SELECT",      aliases: ["SEL"],                category: "select",  label: "Select",     description: "Select and grip-edit entities" },
  LINE:        { name: "LINE",        aliases: ["L"],                  category: "draw",    label: "Line",       description: "Draw straight line segments" },
  PLINE:       { name: "PLINE",       aliases: ["PL", "LWPOLYLINE"],   category: "draw",    label: "Polyline",   description: "Draw 2D polyline with straight/arc segments" },
  RECTANG:     { name: "RECTANG",     aliases: ["REC", "RECT"],        category: "draw",    label: "Rectangle",  description: "Draw closed rectangular polyline" },
  CIRCLE:      { name: "CIRCLE",      aliases: ["C"],                  category: "draw",    label: "Circle",     description: "Draw circle by center and radius/diameter" },
  ARC:         { name: "ARC",         aliases: ["A"],                  category: "draw",    label: "Arc",        description: "Draw 3-point circular arc" },
  ELLIPSE:     { name: "ELLIPSE",     aliases: ["EL"],                 category: "draw",    label: "Ellipse",    description: "Draw ellipse by axis endpoints and half-axis" },
  SPLINE:      { name: "SPLINE",      aliases: ["SPL"],                category: "draw",    label: "Spline",     description: "Draw smooth cubic B-spline" },
  POLYGON:     { name: "POLYGON",     aliases: ["POL"],                category: "draw",    label: "Polygon",    description: "Draw regular closed polygon" },
  HATCH:       { name: "HATCH",       aliases: ["H"],                  category: "draw",    label: "Hatch",      description: "Hatch an enclosed boundary or selected loop" },
  TEXT:        { name: "TEXT",        aliases: ["T", "DT"],            category: "draw",    label: "Text",       description: "Place single-line annotation text" },
  MTEXT:       { name: "MTEXT",       aliases: ["MT"],                 category: "draw",    label: "MText",      description: "Place multi-line annotation text" },
  DIM:         { name: "DIM",         aliases: ["DIMLINEAR", "DLI", "DIMALIGNED", "DAL"], category: "draw", label: "Dimension", description: "Create linear or aligned dimension" },
  BLOCK:       { name: "BLOCK",       aliases: ["B"],                  category: "draw",    label: "Block",      description: "Define reusable block from selected objects" },
  INSERT:      { name: "INSERT",      aliases: ["I"],                  category: "draw",    label: "Insert",     description: "Insert block reference" },
  WALL:        { name: "WALL",        aliases: ["W", "WA"],            category: "draw",    label: "Wall",       description: "Draw parametric architectural wall" },
  MOVE:        { name: "MOVE",        aliases: ["M"],                  category: "modify",  label: "Move",       description: "Move selected objects" },
  COPY:        { name: "COPY",        aliases: ["CO", "CP"],           category: "modify",  label: "Copy",       description: "Copy selected objects" },
  ROTATE:      { name: "ROTATE",      aliases: ["RO"],                 category: "modify",  label: "Rotate",     description: "Rotate selected objects around base point" },
  MIRROR:      { name: "MIRROR",      aliases: ["MI"],                 category: "modify",  label: "Mirror",     description: "Mirror selected objects across axis" },
  SCALE:       { name: "SCALE",       aliases: ["SC"],                 category: "modify",  label: "Scale",      description: "Scale selected objects" },
  OFFSET:      { name: "OFFSET",      aliases: ["O"],                  category: "modify",  label: "Offset",     description: "Create parallel offset copy" },
  TRIM:        { name: "TRIM",        aliases: ["TR"],                 category: "modify",  label: "Trim",       description: "Trim objects at cutting edges" },
  EXTEND:      { name: "EXTEND",      aliases: ["EX"],                 category: "modify",  label: "Extend",     description: "Extend objects to boundary edges" },
  FILLET:      { name: "FILLET",      aliases: ["F"],                  category: "modify",  label: "Fillet",     description: "Round or corner two lines with radius" },
  CHAMFER:     { name: "CHAMFER",     aliases: ["CHA"],                category: "modify",  label: "Chamfer",    description: "Bevel corner of two lines" },
  STRETCH:     { name: "STRETCH",     aliases: ["S"],                  category: "modify",  label: "Stretch",    description: "Stretch vertices inside crossing window" },
  EXPLODE:     { name: "EXPLODE",     aliases: ["X"],                  category: "modify",  label: "Explode",    description: "Explode compound objects into primitives" },
  JOIN:        { name: "JOIN",        aliases: ["J"],                  category: "modify",  label: "Join",       description: "Join contiguous lines/arcs into polyline" },
  ERASE:       { name: "ERASE",       aliases: ["E", "DEL", "DELETE"], category: "modify",  label: "Erase",      description: "Delete selected objects" },
  DIST:        { name: "DIST",        aliases: ["DI"],                 category: "inquiry", label: "Distance",   description: "Measure distance and angle between two points" },
  AREA:        { name: "AREA",        aliases: ["AA"],                 category: "inquiry", label: "Area",       description: "Measure polygon area and perimeter" },
  ZOOM:        { name: "ZOOM",        aliases: ["Z", "ZE", "ZA"],      category: "view",    label: "Zoom Extents", description: "Zoom to fit all drawing extents" },
  BIND:        { name: "BIND",        aliases: [],                     category: "takeoff", label: "Bind Takeoff", description: "Bind selected CAD objects to estimating condition" },
  ROOM:        { name: "ROOM",        aliases: [],                     category: "takeoff", label: "Pick Room",  description: "Detect enclosed CAD room boundary for takeoff" },
  SIMILAR:     { name: "SIMILAR",     aliases: [],                     category: "takeoff", label: "Count Similar", description: "Select & count similar blocks/entities" },
});

export const COMMAND_ALIASES = (() => {
  const map = new Map();
  for (const [name, spec] of Object.entries(CAD_COMMANDS)) {
    map.set(name, name);
    for (const al of spec.aliases) map.set(al.toUpperCase(), name);
  }
  return map;
})();

export function resolveCommandAlias(input) {
  const key = String(input ?? "").trim().replace(/\s+/g, " ").toUpperCase();
  if (!key) return null;
  if (key === "Z E" || key === "Z A" || key === "ZOOM E" || key === "ZOOM EXTENTS" || key === "ZOOM ALL") return "ZOOM";
  return COMMAND_ALIASES.get(key) || null;
}

export function suggestCommands(prefix = "") {
  const q = String(prefix ?? "").trim().toUpperCase();
  const list = Object.values(CAD_COMMANDS);
  if (!q) return list;
  const starts = [];
  const contains = [];
  for (const spec of list) {
    const tokens = [spec.name, ...spec.aliases];
    if (tokens.some((t) => t.startsWith(q))) starts.push(spec);
    else if (tokens.some((t) => t.includes(q)) || spec.label.toUpperCase().includes(q)) contains.push(spec);
  }
  return [...starts, ...contains];
}

const DEFAULT_PARAMS = {
  radius: 0,
  chamferD1: 0,
  chamferD2: 0,
  offsetDist: 100,
  polygonSides: 4,
  polygonMode: "inscribed",
  wallThickness: 150,
  wallHeight: 3000,
  wallJustification: "center",
  textHeight: 250,
  arcMode: false,
  circleDiameter: false,
  eraseSource: false,
  blockName: "BLOCK1",
  insertScale: 1,
  insertRotation: 0,
  hatchSolid: true,
  hatchPattern: "ANSI31",
  dimType: "aligned",
};

export function createCommandState(overrides = {}) {
  return {
    activeCommand: "SELECT",
    lastCommand: null,
    step: "idle",
    prompt: "Command:",
    options: [],
    points: [],
    segments: [], // [{ kind: "line"|"arc", bulge? }]
    selectedIds: [],
    subIds: [],
    pickPts: [],
    params: { ...DEFAULT_PARAMS, ...(overrides.params || {}) },
    log: [],
    ...overrides,
  };
}

function appendLog(state, text, kind = "info") {
  const entry = { ts: Date.now(), text, kind };
  const log = [...(state.log || []).slice(-49), entry];
  return log;
}

function baseProps(context = {}) {
  return {
    layer: context.activeLayer || "0",
    aci: context.activeAci ?? 256,
    color: context.activeColor ?? null,
    linetype: context.activeLinetype ?? "CONTINUOUS",
    lineweight_mm: context.activeLineweight ?? 0.25,
  };
}

function tangentBulge(prevPt, p1, p2) {
  if (!prevPt) return 0;
  const ux0 = p1[0] - prevPt[0], uy0 = p1[1] - prevPt[1];
  const l0 = Math.hypot(ux0, uy0);
  if (l0 < 1e-12) return 0;
  const ux = ux0 / l0, uy = uy0 / l0;
  const dx = p2[0] - p1[0], dy = p2[1] - p1[1];
  if (Math.hypot(dx, dy) < 1e-12) return 0;
  const cross = ux * dy - uy * dx;
  const dot = ux * dx + uy * dy;
  const alpha = Math.atan2(cross, dot);
  const b = Math.tan(alpha * 0.5);
  return Math.abs(b) > 1e-6 ? b : 0;
}

function buildPolygonPts(center, radiusPt, sides, mode = "inscribed") {
  const n = Math.max(3, Math.min(128, Math.round(sides)));
  const dx = radiusPt[0] - center[0], dy = radiusPt[1] - center[1];
  const d = Math.hypot(dx, dy);
  if (d < 1e-12) return [];
  const baseAng = Math.atan2(dy, dx);
  const r = mode === "circumscribed" ? d / Math.cos(Math.PI / n) : d;
  const startAng = mode === "circumscribed" ? baseAng - Math.PI / n : baseAng;
  const pts = [];
  for (let i = 0; i < n; i++) {
    const a = startAng + (TAU * i) / n;
    pts.push([center[0] + r * Math.cos(a), center[1] + r * Math.sin(a)]);
  }
  return pts;
}

function circle3Pt(a, m, b) {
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
  const ccw = normAngle(am - a0) <= normAngle(a1 - a0);
  return { cx, cy, r, startAngle: normAngle(ccw ? a0 : a1), endAngle: normAngle(ccw ? a1 : a0) };
}

function resolveHitEntity(worldPt, context = {}) {
  if (context.hitEntity) return context.hitEntity;
  const entities = context.entities || [];
  const lm = buildLayerMap(context.layerMap);
  const tol = context.tolWorld ?? 1e-2;
  if (context.spatialIndex && typeof context.spatialIndex.hitTest === "function") {
    return context.spatialIndex.hitTest(worldPt[0], worldPt[1], tol, lm, context.blocks);
  }
  let best = null, bestD = tol;
  for (const e of entities) {
    if (!isEntityVisible(e, lm)) continue;
    const d = entityDistance(e, worldPt, context.blocks);
    if (d < bestD || (!best && d <= bestD)) { bestD = d; best = e; }
  }
  return best;
}

function unlockedSelected(state, context) {
  const entities = context.entities || [];
  const lm = buildLayerMap(context.layerMap);
  const selSet = new Set(state.selectedIds || []);
  const all = entities.filter((e) => selSet.has(e.id));
  const editable = all.filter((e) => !isEntityLocked(e, lm));
  return { all, editable, lockedSkipped: all.length - editable.length };
}

function resetToSelect(state, msg = null, kind = "info") {
  return {
    ...state,
    activeCommand: "SELECT",
    step: "idle",
    prompt: "Command:",
    options: [],
    points: [],
    segments: [],
    subIds: [],
    pickPts: [],
    log: msg ? appendLog(state, msg, kind) : state.log,
  };
}

function plinePointsWithBulges(points, segments) {
  return points.map((p, i) => {
    const seg = segments[i];
    if (seg && seg.bulge && Math.abs(seg.bulge) > 1e-9) return [p[0], p[1], seg.bulge];
    return [p[0], p[1]];
  });
}

function finishImmediateSelectedModify(state, cmdName, context) {
  if (cmdName === "BIND") {
    const ids = Array.isArray(context?.entities)
      ? (state.selectedIds || []).filter((id) => context.entities.some((e) => e.id === id))
      : [...(state.selectedIds || [])];
    if (!ids.length) {
      return { state: resetToSelect(state, "No objects selected.", "error"), commit: null, action: null };
    }
    return {
      state: resetToSelect(state, `Binding ${ids.length} object(s) to condition.`, "result"),
      commit: null,
      action: { type: "takeoff:bind", entityIds: ids },
    };
  }
  const { editable, lockedSkipped } = unlockedSelected(state, context);
  if (!editable.length) {
    const err = lockedSkipped ? "Selected objects are on a locked layer." : "No objects selected.";
    return { state: resetToSelect(state, err, "error"), commit: null, action: null };
  }
  if (cmdName === "ERASE") {
    const ids = editable.map((e) => e.id);
    const nextSel = state.selectedIds.filter((id) => !ids.includes(id));
    const nextState = {
      ...resetToSelect(state, `Erased ${ids.length} object(s).`, "result"),
      selectedIds: nextSel,
    };
    return { state: nextState, commit: { delete: ids, label: `Erase ${ids.length} object(s)` }, action: null, nextSelectedIds: nextSel };
  }
  if (cmdName === "EXPLODE") {
    const delIds = [];
    const adds = [];
    for (const e of editable) {
      const ex = explodeEntity(e, context.blocks);
      delIds.push(e.id);
      adds.push(...ex);
    }
    const nextSel = adds.map((a) => a.id);
    return {
      state: { ...resetToSelect(state, `Exploded ${delIds.length} -> ${adds.length} object(s).`, "result"), selectedIds: nextSel },
      commit: { delete: delIds, add: adds, label: `Explode ${delIds.length} object(s)` },
      action: null,
      nextSelectedIds: nextSel,
    };
  }
  if (cmdName === "JOIN") {
    const joined = joinEntities(editable, context.joinTol ?? 1e-4);
    const delIds = editable.map((e) => e.id);
    const fresh = joined.map((j) => ({ ...j, id: makeCadId("poly") }));
    const nextSel = fresh.map((f) => f.id);
    return {
      state: { ...resetToSelect(state, `Joined ${delIds.length} -> ${fresh.length} object(s).`, "result"), selectedIds: nextSel },
      commit: { delete: delIds, add: fresh, label: `Join ${delIds.length} object(s)` },
      action: null,
      nextSelectedIds: nextSel,
    };
  }
  return null;
}

/**
 * Start a CAD command cleanly.
 */
export function startCommand(state, rawCmd, context = {}) {
  const cmd = resolveCommandAlias(rawCmd);
  if (!cmd) {
    return {
      state: { ...state, log: appendLog(state, `Unknown command: ${rawCmd}`, "error") },
      commit: null,
      action: null,
    };
  }

  const nextBase = {
    ...state,
    activeCommand: cmd,
    lastCommand: cmd === "SELECT" || cmd === "ZOOM" ? state.lastCommand : cmd,
    points: [],
    segments: [],
    subIds: [],
    pickPts: [],
    selectedIds: context.selectedIds ?? state.selectedIds ?? [],
    params: { ...state.params, ...(context.params || {}) },
    log: appendLog(state, `Command: ${cmd}`, "cmd"),
  };

  if (cmd === "SELECT") {
    return { state: resetToSelect(nextBase), commit: null, action: null };
  }

  if (cmd === "ZOOM") {
    return {
      state: resetToSelect(nextBase, "Zoom Extents.", "info"),
      commit: null,
      action: "zoom_extents",
    };
  }

  // Noun-verb immediate commands when selection already exists
  if (["ERASE", "EXPLODE", "JOIN", "BIND"].includes(cmd) && nextBase.selectedIds.length) {
    const imm = finishImmediateSelectedModify(nextBase, cmd, context);
    if (imm) return imm;
  }

  if (cmd === "SIMILAR") {
    if (nextBase.selectedIds.length) {
      return {
        state: resetToSelect(nextBase, "Selecting similar objects.", "result"),
        commit: null,
        action: { type: "takeoff:similar", seedEntityIds: [...nextBase.selectedIds] },
      };
    }
    return {
      state: { ...nextBase, step: "pick_seed", prompt: "SIMILAR Select template block/object:", options: [] },
      commit: null,
      action: null,
    };
  }

  const hasSel = nextBase.selectedIds.length > 0;

  switch (cmd) {
    case "LINE":
      return { state: { ...nextBase, step: "first_pt", prompt: "LINE Specify first point:", options: [] }, commit: null, action: null };
    case "PLINE":
      return {
        state: { ...nextBase, step: "first_pt", params: { ...nextBase.params, arcMode: false }, prompt: "PLINE Specify start point:", options: [] },
        commit: null,
        action: null,
      };
    case "RECTANG":
      return { state: { ...nextBase, step: "first_pt", prompt: "RECTANG Specify first corner point:", options: [] }, commit: null, action: null };
    case "CIRCLE":
      return {
        state: {
          ...nextBase,
          step: "center",
          params: { ...nextBase.params, circleDiameter: false },
          prompt: "CIRCLE Specify center point or [3P/2P]:",
          options: [{ key: "3P", label: "3P" }],
        },
        commit: null,
        action: null,
      };
    case "ARC":
      return { state: { ...nextBase, step: "p1", prompt: "ARC Specify start point of arc:", options: [] }, commit: null, action: null };
    case "ELLIPSE":
      return { state: { ...nextBase, step: "a1", prompt: "ELLIPSE Specify axis endpoint:", options: [] }, commit: null, action: null };
    case "SPLINE":
      return { state: { ...nextBase, step: "first_pt", prompt: "SPLINE Specify first point:", options: [] }, commit: null, action: null };
    case "POLYGON":
      return {
        state: {
          ...nextBase,
          step: "enter_sides",
          prompt: `POLYGON Enter number of sides <${nextBase.params.polygonSides}>:`,
          options: [{ key: "4", label: "4" }, { key: "6", label: "6" }, { key: "8", label: "8" }],
        },
        commit: null,
        action: null,
      };
    case "HATCH":
      return {
        state: {
          ...nextBase,
          step: "pick_internal",
          prompt: "HATCH Pick internal point:",
          options: [{ key: "S", label: "Solid" }],
        },
        commit: null,
        action: null,
      };
    case "TEXT":
      return { state: { ...nextBase, step: "insert_pt", prompt: "TEXT Specify start point:", options: [] }, commit: null, action: null };
    case "MTEXT":
      return { state: { ...nextBase, step: "c1", prompt: "MTEXT Specify first corner:", options: [] }, commit: null, action: null };
    case "DIM":
      return {
        state: {
          ...nextBase,
          step: "p1",
          prompt: "DIM Specify first extension line origin:",
          options: [{ key: "L", label: "Linear" }, { key: "A", label: "Aligned" }],
        },
        commit: null,
        action: null,
      };
    case "BLOCK":
      return {
        state: {
          ...nextBase,
          step: hasSel ? "base_pt" : "select_objects",
          prompt: hasSel ? "BLOCK Specify insertion base point:" : "BLOCK Select objects then press Enter:",
          options: [],
        },
        commit: null,
        action: null,
      };
    case "INSERT":
      return {
        state: {
          ...nextBase,
          step: "insert_pt",
          prompt: `INSERT Specify insertion point for '${nextBase.params.blockName}' or [Block]:`,
          options: [{ key: "B", label: "Block" }],
        },
        commit: null,
        action: null,
      };
    case "WALL":
      return {
        state: {
          ...nextBase,
          step: "first_pt",
          prompt: `WALL Specify start point (T=${nextBase.params.wallThickness}, H=${nextBase.params.wallHeight}):`,
          options: [{ key: "T", label: "Thickness" }, { key: "H", label: "Height" }, { key: "J", label: "Justify" }],
        },
        commit: null,
        action: null,
      };
    case "MOVE":
    case "COPY":
    case "ROTATE":
    case "SCALE":
      return {
        state: {
          ...nextBase,
          step: hasSel ? "base_pt" : "select_objects",
          prompt: hasSel ? `${cmd} Specify base point:` : `${cmd} Select objects:`,
          options: [],
        },
        commit: null,
        action: null,
      };
    case "MIRROR":
      return {
        state: {
          ...nextBase,
          step: hasSel ? "m1" : "select_objects",
          prompt: hasSel ? "MIRROR Specify first point of mirror line:" : "MIRROR Select objects:",
          options: [],
        },
        commit: null,
        action: null,
      };
    case "OFFSET":
      return {
        state: {
          ...nextBase,
          step: "enter_dist",
          prompt: `OFFSET Specify offset distance <${nextBase.params.offsetDist}>:`,
          options: [],
        },
        commit: null,
        action: null,
      };
    case "TRIM":
    case "EXTEND":
      return {
        state: {
          ...nextBase,
          subIds: hasSel ? [...nextBase.selectedIds] : [],
          step: hasSel ? "pick_target" : "select_cutters",
          prompt: hasSel
            ? `${cmd} Select object to ${cmd.toLowerCase()}:`
            : `${cmd} Select ${cmd === "TRIM" ? "cutting edges" : "boundary edges"} or press Enter for all:`,
          options: hasSel ? [] : [{ key: "ALL", label: "Select All" }],
        },
        commit: null,
        action: null,
      };
    case "FILLET":
      return {
        state: {
          ...nextBase,
          step: "pick_first",
          prompt: `FILLET Select first line or [Radius=${nextBase.params.radius}]:`,
          options: [{ key: "R", label: "Radius" }],
        },
        commit: null,
        action: null,
      };
    case "CHAMFER":
      return {
        state: {
          ...nextBase,
          step: "pick_first",
          prompt: `CHAMFER Select first line or [Distance=${nextBase.params.chamferD1}x${nextBase.params.chamferD2}]:`,
          options: [{ key: "D", label: "Distance" }],
        },
        commit: null,
        action: null,
      };
    case "STRETCH":
      return { state: { ...nextBase, step: "box1", prompt: "STRETCH Specify first corner of crossing window:", options: [] }, commit: null, action: null };
    case "ERASE":
    case "EXPLODE":
    case "JOIN":
    case "BIND":
      return {
        state: { ...nextBase, step: "select_objects", prompt: `${cmd} Select objects:`, options: [] },
        commit: null,
        action: null,
      };
    case "DIST":
      return { state: { ...nextBase, step: "p1", prompt: "DIST Specify first point:", options: [] }, commit: null, action: null };
    case "AREA":
      return { state: { ...nextBase, step: "next_pt", prompt: "AREA Specify first corner point:", options: [] }, commit: null, action: null };
    case "ROOM":
      return { state: { ...nextBase, step: "pick_internal", prompt: "ROOM Click inside an enclosed CAD room:", options: [] }, commit: null, action: null };
    default:
      return { state: resetToSelect(nextBase), commit: null, action: null };
  }
}

function finishDrawMultiPoint(state, context, closed = false) {
  const cmd = state.activeCommand;
  const bp = baseProps(context);
  const pts = state.points;

  if (cmd === "LINE") {
    if (pts.length < 2) return { state: resetToSelect(state), commit: null, action: null };
    const adds = [];
    for (let i = 0; i < pts.length - 1; i++) {
      adds.push({ ...bp, id: makeCadId("line"), type: "LINE", x1: pts[i][0], y1: pts[i][1], x2: pts[i + 1][0], y2: pts[i + 1][1] });
    }
    if (closed && pts.length >= 3) {
      adds.push({ ...bp, id: makeCadId("line"), type: "LINE", x1: pts[pts.length - 1][0], y1: pts[pts.length - 1][1], x2: pts[0][0], y2: pts[0][1] });
    }
    return {
      state: resetToSelect(state, `Created ${adds.length} LINE(s).`, "result"),
      commit: { add: adds, label: `Draw ${adds.length} LINE(s)` },
      action: null,
    };
  }

  if (cmd === "PLINE") {
    if (pts.length < 2) return { state: resetToSelect(state), commit: null, action: null };
    const ent = {
      ...bp,
      id: makeCadId("poly"),
      type: "LWPOLYLINE",
      pts: plinePointsWithBulges(pts, state.segments),
      closed: Boolean(closed),
    };
    return {
      state: resetToSelect(state, `Created LWPOLYLINE (${pts.length} vertices).`, "result"),
      commit: { add: [ent], label: "Draw LWPOLYLINE" },
      action: null,
    };
  }

  if (cmd === "SPLINE") {
    if (pts.length < 2) return { state: resetToSelect(state), commit: null, action: null };
    const ent = {
      ...bp,
      id: makeCadId("spl"),
      type: "SPLINE",
      controlPts: pts.map((p) => [p[0], p[1]]),
      degree: Math.min(3, pts.length - 1),
      closed: Boolean(closed),
      sampled: [],
    };
    return {
      state: resetToSelect(state, `Created SPLINE (${pts.length} control pts).`, "result"),
      commit: { add: [ent], label: "Draw SPLINE" },
      action: null,
    };
  }

  if (cmd === "WALL") {
    if (pts.length < 2) return { state: resetToSelect(state), commit: null, action: null };
    const finalPts = closed && pts.length >= 3 ? [...pts, [pts[0][0], pts[0][1]]] : pts;
    const ent = {
      ...bp,
      id: makeCadId("wall"),
      type: "WALL",
      pts: finalPts.map((p) => [p[0], p[1]]),
      thickness: state.params.wallThickness,
      height: state.params.wallHeight,
      justification: state.params.wallJustification,
      wall_type: "GENERIC",
      openings: [],
    };
    return {
      state: resetToSelect(state, `Created WALL (${pts.length} pts).`, "result"),
      commit: { add: [ent], label: "Draw WALL" },
      action: null,
    };
  }

  if (cmd === "AREA") {
    if (pts.length < 3) return { state: resetToSelect(state, "Need >= 3 points for AREA.", "error"), commit: null, action: null };
    const area = Math.abs(polygonSignedArea(pts));
    const perim = bulgeLoopLength(pts, true);
    const uCode = context.units?.code || context.unitsCode || "mm";
    const summary = `Area = ${formatCadArea(area, uCode)}, Perimeter = ${formatCadLength(perim, uCode)}`;
    return {
      state: resetToSelect(state, summary, "result"),
      commit: null,
      action: { type: "inquiry:area", area, perimeter: perim, summary },
    };
  }

  return { state: resetToSelect(state), commit: null, action: null };
}

/**
 * Process a canvas world click in the active command state machine.
 */
export function handleCommandPoint(state, worldPt, context = {}) {
  if (!worldPt) return { state, commit: null, action: null };
  const pt = [worldPt[0], worldPt[1]];
  const cmd = state.activeCommand;
  const bp = baseProps(context);
  const uCode = context.units?.code || context.unitsCode || "mm";

  if (cmd === "SELECT") {
    const hit = resolveHitEntity(pt, context);
    const nextSel = hit
      ? (context.additive ? [...new Set([...state.selectedIds, hit.id])] : [hit.id])
      : (context.additive ? state.selectedIds : []);
    return { state: { ...state, selectedIds: nextSel }, commit: null, action: null };
  }

  // Generic object selection step
  if (state.step === "select_objects") {
    const hit = resolveHitEntity(pt, context);
    if (!hit) return { state, commit: null, action: null };
    const nextSel = state.selectedIds.includes(hit.id)
      ? state.selectedIds.filter((id) => id !== hit.id)
      : [...state.selectedIds, hit.id];
    return {
      state: { ...state, selectedIds: nextSel, prompt: `${cmd} Select objects (${nextSel.length} selected), Enter to continue:` },
      commit: null,
      action: null,
    };
  }

  switch (cmd) {
    case "LINE": {
      const pts = [...state.points, pt];
      const opts = pts.length >= 3 ? [{ key: "C", label: "Close" }, { key: "U", label: "Undo" }] : [{ key: "U", label: "Undo" }];
      return {
        state: { ...state, step: "next_pt", points: pts, prompt: "LINE Specify next point or [Close/Undo]:", options: opts },
        commit: null,
        action: null,
      };
    }

    case "PLINE": {
      const pts = [...state.points, pt];
      const segs = [...state.segments];
      if (pts.length >= 2) {
        const idx = pts.length - 2;
        const bulge = state.params.arcMode ? tangentBulge(pts[idx - 1], pts[idx], pt) : 0;
        segs[idx] = { kind: bulge ? "arc" : "line", bulge };
      }
      const opts = [
        { key: state.params.arcMode ? "L" : "A", label: state.params.arcMode ? "Line" : "Arc" },
        ...(pts.length >= 3 ? [{ key: "C", label: "Close" }] : []),
        { key: "U", label: "Undo" },
      ];
      return {
        state: {
          ...state,
          step: "next_pt",
          points: pts,
          segments: segs,
          prompt: `PLINE Specify next point or [${opts.map((o) => o.label).join("/")}]:`,
          options: opts,
        },
        commit: null,
        action: null,
      };
    }

    case "SPLINE": {
      const pts = [...state.points, pt];
      const opts = pts.length >= 3 ? [{ key: "C", label: "Close" }, { key: "U", label: "Undo" }] : [{ key: "U", label: "Undo" }];
      return {
        state: { ...state, step: "next_pt", points: pts, prompt: "SPLINE Specify next point or [Close/Undo]:", options: opts },
        commit: null,
        action: null,
      };
    }

    case "WALL": {
      const pts = [...state.points, pt];
      const opts = pts.length >= 3 ? [{ key: "C", label: "Close" }, { key: "U", label: "Undo" }] : [{ key: "U", label: "Undo" }];
      return {
        state: { ...state, step: "next_pt", points: pts, prompt: "WALL Specify next point or [Close/Undo]:", options: opts },
        commit: null,
        action: null,
      };
    }

    case "RECTANG": {
      if (state.step === "first_pt") {
        return {
          state: { ...state, step: "second_pt", points: [pt], prompt: "RECTANG Specify other corner point:" },
          commit: null,
          action: null,
        };
      }
      const p1 = state.points[0];
      const ent = {
        ...bp,
        id: makeCadId("rect"),
        type: "LWPOLYLINE",
        pts: [[p1[0], p1[1]], [pt[0], p1[1]], [pt[0], pt[1]], [p1[0], pt[1]]],
        closed: true,
      };
      return {
        state: resetToSelect(state, "Created RECTANG.", "result"),
        commit: { add: [ent], label: "Draw RECTANG" },
        action: null,
      };
    }

    case "CIRCLE": {
      if (state.step === "center") {
        return {
          state: {
            ...state,
            step: "radius",
            points: [pt],
            prompt: "CIRCLE Specify radius of circle or [Diameter]:",
            options: [{ key: "D", label: "Diameter" }],
          },
          commit: null,
          action: null,
        };
      }
      if (state.step === "radius") {
        const c = state.points[0];
        const dist = Math.hypot(pt[0] - c[0], pt[1] - c[1]);
        const r = state.params.circleDiameter ? dist * 0.5 : dist;
        if (!(r > 1e-9)) return { state, commit: null, action: null };
        const ent = { ...bp, id: makeCadId("cir"), type: "CIRCLE", cx: c[0], cy: c[1], r };
        return {
          state: resetToSelect(state, `Created CIRCLE (R=${formatCadLength(r, uCode)}).`, "result"),
          commit: { add: [ent], label: "Draw CIRCLE" },
          action: null,
        };
      }
      if (state.step === "3p1" || state.step === "3p2" || state.step === "3p3") {
        const pts = [...state.points, pt];
        if (pts.length < 3) {
          return {
            state: { ...state, step: pts.length === 1 ? "3p2" : "3p3", points: pts, prompt: `CIRCLE Specify point ${pts.length + 1} on circle:` },
            commit: null,
            action: null,
          };
        }
        const c = circle3Pt(pts[0], pts[1], pts[2]);
        if (!c) return { state: resetToSelect(state, "Collinear points cannot define a circle.", "error"), commit: null, action: null };
        const ent = { ...bp, id: makeCadId("cir"), type: "CIRCLE", cx: c.cx, cy: c.cy, r: c.r };
        return {
          state: resetToSelect(state, "Created 3P CIRCLE.", "result"),
          commit: { add: [ent], label: "Draw CIRCLE" },
          action: null,
        };
      }
      return { state, commit: null, action: null };
    }

    case "ARC": {
      const pts = [...state.points, pt];
      if (pts.length === 1) {
        return { state: { ...state, step: "p2", points: pts, prompt: "ARC Specify second point of arc:" }, commit: null, action: null };
      }
      if (pts.length === 2) {
        return { state: { ...state, step: "p3", points: pts, prompt: "ARC Specify end point of arc:" }, commit: null, action: null };
      }
      const c = circle3Pt(pts[0], pts[1], pts[2]);
      if (!c) return { state: resetToSelect(state, "Collinear points cannot define an arc.", "error"), commit: null, action: null };
      const ent = { ...bp, id: makeCadId("arc"), type: "ARC", cx: c.cx, cy: c.cy, r: c.r, startAngle: c.startAngle, endAngle: c.endAngle };
      return {
        state: resetToSelect(state, "Created ARC.", "result"),
        commit: { add: [ent], label: "Draw ARC" },
        action: null,
      };
    }

    case "ELLIPSE": {
      const pts = [...state.points, pt];
      if (pts.length === 1) {
        return { state: { ...state, step: "a2", points: pts, prompt: "ELLIPSE Specify other endpoint of axis:" }, commit: null, action: null };
      }
      if (pts.length === 2) {
        return { state: { ...state, step: "b", points: pts, prompt: "ELLIPSE Specify distance to other axis:" }, commit: null, action: null };
      }
      const [a1, a2, bPt] = pts;
      const cx = (a1[0] + a2[0]) * 0.5, cy = (a1[1] + a2[1]) * 0.5;
      const mx = a2[0] - cx, my = a2[1] - cy;
      const maj = Math.hypot(mx, my);
      if (maj < 1e-9) return { state: resetToSelect(state, "Zero-length ellipse axis.", "error"), commit: null, action: null };
      const bLen = Math.max(1e-6, Math.hypot(bPt[0] - cx, bPt[1] - cy));
      const ratio = Math.min(1, bLen / maj);
      const ent = { ...bp, id: makeCadId("el"), type: "ELLIPSE", cx, cy, mx, my, ratio, startParam: 0, endParam: TAU };
      return {
        state: resetToSelect(state, "Created ELLIPSE.", "result"),
        commit: { add: [ent], label: "Draw ELLIPSE" },
        action: null,
      };
    }

    case "POLYGON": {
      if (state.step === "center") {
        return {
          state: {
            ...state,
            step: "radius",
            points: [pt],
            prompt: `POLYGON Specify radius (${state.params.polygonMode}):`,
            options: [{ key: "I", label: "Inscribed" }, { key: "C", label: "Circumscribed" }],
          },
          commit: null,
          action: null,
        };
      }
      if (state.step === "radius") {
        const polyPts = buildPolygonPts(state.points[0], pt, state.params.polygonSides, state.params.polygonMode);
        if (polyPts.length < 3) return { state, commit: null, action: null };
        const ent = { ...bp, id: makeCadId("pol"), type: "LWPOLYLINE", pts: polyPts, closed: true };
        return {
          state: resetToSelect(state, `Created ${state.params.polygonSides}-sided POLYGON.`, "result"),
          commit: { add: [ent], label: "Draw POLYGON" },
          action: null,
        };
      }
      return { state, commit: null, action: null };
    }

    case "HATCH": {
      const room = (context.findEnclosedRoom || findEnclosedRoom)(context.entities || [], pt, {
        layerMap: context.layerMap,
        blocks: context.blocks,
        gapTol: context.gapTol ?? 0,
      });
      if (!room) {
        return { state: { ...state, log: appendLog(state, "No closed boundary found at picked point.", "error") }, commit: null, action: null };
      }
      const loops = [room.outer, ...(room.holes || [])];
      const ent = {
        ...bp,
        id: makeCadId("hatch"),
        type: "HATCH",
        loops,
        solid: state.params.hatchSolid,
        pattern: state.params.hatchPattern,
        scale: 1,
        angle: 0,
      };
      return {
        state: resetToSelect(state, `Created HATCH (${formatCadArea(room.area, uCode)}).`, "result"),
        commit: { add: [ent], label: "Draw HATCH" },
        action: null,
      };
    }

    case "TEXT": {
      return {
        state: { ...state, step: "enter_text", points: [pt], prompt: "TEXT Enter text string:" },
        commit: null,
        action: null,
      };
    }

    case "MTEXT": {
      if (state.step === "c1") {
        return { state: { ...state, step: "c2", points: [pt], prompt: "MTEXT Specify opposite corner:" }, commit: null, action: null };
      }
      return {
        state: { ...state, step: "enter_text", points: [...state.points, pt], prompt: "MTEXT Enter text string:" },
        commit: null,
        action: null,
      };
    }

    case "DIM": {
      const pts = [...state.points, pt];
      if (pts.length === 1) {
        return { state: { ...state, step: "p2", points: pts, prompt: "DIM Specify second extension line origin:" }, commit: null, action: null };
      }
      if (pts.length === 2) {
        return { state: { ...state, step: "defPt", points: pts, prompt: "DIM Specify dimension line location:" }, commit: null, action: null };
      }
      const [p1, p2, defPt] = pts;
      const measured = state.params.dimType === "linear"
        ? (Math.abs(defPt[1] - p1[1]) >= Math.abs(defPt[0] - p1[0]) ? Math.abs(p2[0] - p1[0]) : Math.abs(p2[1] - p1[1]))
        : Math.hypot(p2[0] - p1[0], p2[1] - p1[1]);
      const ent = {
        ...bp,
        id: makeCadId("dim"),
        type: "DIMENSION",
        dimType: state.params.dimType,
        p1,
        p2,
        defPt,
        textPos: [(p1[0] + p2[0]) * 0.5, defPt[1]],
        textOverride: null,
        measured,
      };
      return {
        state: resetToSelect(state, `Created DIMENSION (${formatCadLength(measured, uCode)}).`, "result"),
        commit: { add: [ent], label: "Draw DIMENSION" },
        action: null,
      };
    }

    case "BLOCK": {
      const { all } = unlockedSelected(state, context);
      const bName = state.params.blockName || "BLOCK1";
      const localEnts = all.map((e) => moveEntity(e, -pt[0], -pt[1]));
      const blockDef = { base: [0, 0], entities: localEnts };
      const ins = {
        ...bp,
        id: makeCadId("ins"),
        type: "INSERT",
        block: bName,
        x: pt[0],
        y: pt[1],
        sx: 1,
        sy: 1,
        rotation: 0,
        attribs: {},
      };
      return {
        state: { ...resetToSelect(state, `Defined block '${bName}' (${localEnts.length} entities).`, "result"), selectedIds: [] },
        commit: {
          blocks_upsert: { [bName]: blockDef },
          delete: all.map((e) => e.id),
          add: [ins],
          label: `Create BLOCK '${bName}'`,
        },
        action: null,
        nextSelectedIds: [],
      };
    }

    case "INSERT": {
      const ent = {
        ...bp,
        id: makeCadId("ins"),
        type: "INSERT",
        block: state.params.blockName,
        x: pt[0],
        y: pt[1],
        sx: state.params.insertScale,
        sy: state.params.insertScale,
        rotation: state.params.insertRotation,
        attribs: {},
      };
      return {
        state: resetToSelect(state, `Inserted block '${ent.block}'.`, "result"),
        commit: { add: [ent], label: `Insert '${ent.block}'` },
        action: null,
      };
    }

    case "MOVE": {
      if (state.step === "base_pt") {
        return { state: { ...state, step: "dest_pt", points: [pt], prompt: "MOVE Specify second point of displacement:" }, commit: null, action: null };
      }
      const base = state.points[0];
      const dx = pt[0] - base[0], dy = pt[1] - base[1];
      const { editable } = unlockedSelected(state, context);
      const updated = editable.map((e) => moveEntity(e, dx, dy));
      return {
        state: { ...resetToSelect(state, `Moved ${updated.length} object(s).`, "result"), selectedIds: [] },
        commit: { update: updated, label: `Move ${updated.length} object(s)` },
        action: null,
        nextSelectedIds: [],
      };
    }

    case "COPY": {
      if (state.step === "base_pt") {
        return { state: { ...state, step: "dest_pt", points: [pt], prompt: "COPY Specify second point (Enter to finish):" }, commit: null, action: null };
      }
      const base = state.points[0];
      const dx = pt[0] - base[0], dy = pt[1] - base[1];
      const { all } = unlockedSelected(state, context);
      const copied = all.map((e) => copyEntity(e, dx, dy));
      return {
        state: { ...state, log: appendLog(state, `Copied ${copied.length} object(s).`, "result") },
        commit: { add: copied, label: `Copy ${copied.length} object(s)` },
        action: null,
      };
    }

    case "ROTATE": {
      if (state.step === "base_pt") {
        return { state: { ...state, step: "angle_pt", points: [pt], prompt: "ROTATE Specify rotation angle or second point:" }, commit: null, action: null };
      }
      const base = state.points[0];
      const angleRad = Math.atan2(pt[1] - base[1], pt[0] - base[0]);
      const { editable } = unlockedSelected(state, context);
      const updated = editable.map((e) => rotateEntity(e, base, angleRad));
      return {
        state: { ...resetToSelect(state, `Rotated ${updated.length} object(s).`, "result"), selectedIds: [] },
        commit: { update: updated, label: `Rotate ${updated.length} object(s)` },
        action: null,
        nextSelectedIds: [],
      };
    }

    case "MIRROR": {
      if (state.step === "m1") {
        return { state: { ...state, step: "m2", points: [pt], prompt: "MIRROR Specify second point of mirror line:" }, commit: null, action: null };
      }
      if (state.step === "m2") {
        return {
          state: {
            ...state,
            step: "confirm_erase",
            points: [...state.points, pt],
            prompt: "MIRROR Erase source objects? [Yes/No] <N>:",
            options: [{ key: "N", label: "No" }, { key: "Y", label: "Yes" }],
          },
          commit: null,
          action: null,
        };
      }
      return { state, commit: null, action: null };
    }

    case "SCALE": {
      if (state.step === "base_pt") {
        return { state: { ...state, step: "scale_pt", points: [pt], prompt: "SCALE Specify scale factor or second point:" }, commit: null, action: null };
      }
      const base = state.points[0];
      const factor = Math.max(1e-6, Math.hypot(pt[0] - base[0], pt[1] - base[1]));
      const { editable } = unlockedSelected(state, context);
      const updated = editable.map((e) => scaleEntity(e, base, factor));
      return {
        state: { ...resetToSelect(state, `Scaled ${updated.length} object(s) by ${factor.toFixed(4)}.`, "result"), selectedIds: [] },
        commit: { update: updated, label: `Scale ${updated.length} object(s)` },
        action: null,
        nextSelectedIds: [],
      };
    }

    case "OFFSET": {
      if (state.step === "pick_obj") {
        const hit = resolveHitEntity(pt, context);
        if (!hit) return { state, commit: null, action: null };
        return {
          state: { ...state, step: "pick_side", subIds: [hit.id], prompt: "OFFSET Specify point on side to offset:" },
          commit: null,
          action: null,
        };
      }
      if (state.step === "pick_side") {
        const target = (context.entities || []).find((e) => e.id === state.subIds[0]);
        if (!target) return { state: { ...resetToSelect(state), selectedIds: [] }, commit: null, action: null, nextSelectedIds: [] };
        const off = offsetEntity(target, state.params.offsetDist, pt);
        if (!off) return { state: { ...state, log: appendLog(state, "Cannot offset object by that distance.", "error") }, commit: null, action: null };
        return {
          state: { ...state, step: "pick_obj", subIds: [], selectedIds: [], prompt: "OFFSET Select next object to offset (Esc to finish):" },
          commit: { add: [off], label: `Offset ${target.type}` },
          action: null,
          nextSelectedIds: [],
        };
      }
      return { state, commit: null, action: null };
    }

    case "TRIM": {
      if (state.step === "select_cutters") {
        const hit = resolveHitEntity(pt, context);
        if (!hit) return { state, commit: null, action: null };
        const subIds = state.subIds.includes(hit.id) ? state.subIds : [...state.subIds, hit.id];
        return { state: { ...state, subIds, prompt: `TRIM Select cutting edges (${subIds.length}) or Enter:` }, commit: null, action: null };
      }
      if (state.step === "pick_target") {
        const hit = resolveHitEntity(pt, context);
        if (!hit) return { state, commit: null, action: null };
        const lm = buildLayerMap(context.layerMap);
        if (isEntityLocked(hit, lm)) return { state: { ...state, log: appendLog(state, "Entity is on a locked layer.", "error") }, commit: null, action: null };
        const cutters = (context.entities || []).filter((e) => state.subIds.includes(e.id));
        const res = trimEntity(hit, pt, cutters, { blocks: context.blocks });
        if (!res) return { state: { ...state, log: appendLog(state, "Does not intersect cutting edge.", "error") }, commit: null, action: null };
        const commit = res.length === 0
          ? { delete: [hit.id], label: "Trim entity" }
          : res.length === 1 && res[0].id === hit.id
            ? { update: [res[0]], label: "Trim entity" }
            : { delete: [hit.id], add: res, label: "Trim entity" };
        return { state: { ...state, selectedIds: [] }, commit, action: null, nextSelectedIds: [] };
      }
      return { state, commit: null, action: null };
    }

    case "EXTEND": {
      if (state.step === "select_cutters") {
        const hit = resolveHitEntity(pt, context);
        if (!hit) return { state, commit: null, action: null };
        const subIds = state.subIds.includes(hit.id) ? state.subIds : [...state.subIds, hit.id];
        return { state: { ...state, subIds, prompt: `EXTEND Select boundary edges (${subIds.length}) or Enter:` }, commit: null, action: null };
      }
      if (state.step === "pick_target") {
        const hit = resolveHitEntity(pt, context);
        if (!hit) return { state, commit: null, action: null };
        const lm = buildLayerMap(context.layerMap);
        if (isEntityLocked(hit, lm)) return { state: { ...state, log: appendLog(state, "Entity is on a locked layer.", "error") }, commit: null, action: null };
        const boundaries = (context.entities || []).filter((e) => state.subIds.includes(e.id));
        const res = extendEntity(hit, pt, boundaries, { blocks: context.blocks });
        if (!res) return { state: { ...state, log: appendLog(state, "Path does not meet any boundary edge.", "error") }, commit: null, action: null };
        return { state: { ...state, selectedIds: [] }, commit: { update: [res], label: "Extend entity" }, action: null, nextSelectedIds: [] };
      }
      return { state, commit: null, action: null };
    }

    case "FILLET": {
      const hit = resolveHitEntity(pt, context);
      if (!hit || hit.type !== "LINE") return { state, commit: null, action: null };
      if (state.step === "pick_first") {
        return {
          state: { ...state, step: "pick_second", subIds: [hit.id], pickPts: [pt], prompt: "FILLET Select second line:" },
          commit: null,
          action: null,
        };
      }
      const first = (context.entities || []).find((e) => e.id === state.subIds[0]);
      if (!first || first.id === hit.id) return { state, commit: null, action: null };
      const res = filletEntities(first, hit, state.params.radius, { pick1: state.pickPts[0], pick2: pt });
      if (!res) return { state: { ...resetToSelect(state, "Cannot fillet parallel or invalid lines.", "error"), selectedIds: [] }, commit: null, action: null, nextSelectedIds: [] };
      const updates = res.entities.filter((e) => e.id === first.id || e.id === hit.id);
      const adds = res.entities.filter((e) => e.id !== first.id && e.id !== hit.id);
      return {
        state: { ...resetToSelect(state, `Filleted (R=${state.params.radius}).`, "result"), selectedIds: [] },
        commit: { update: updates, ...(adds.length ? { add: adds } : {}), label: "Fillet" },
        action: null,
        nextSelectedIds: [],
      };
    }

    case "CHAMFER": {
      const hit = resolveHitEntity(pt, context);
      if (!hit || hit.type !== "LINE") return { state, commit: null, action: null };
      if (state.step === "pick_first") {
        return {
          state: { ...state, step: "pick_second", subIds: [hit.id], pickPts: [pt], prompt: "CHAMFER Select second line:" },
          commit: null,
          action: null,
        };
      }
      const first = (context.entities || []).find((e) => e.id === state.subIds[0]);
      if (!first || first.id === hit.id) return { state, commit: null, action: null };
      const res = chamferEntities(first, hit, state.params.chamferD1, state.params.chamferD2, { pick1: state.pickPts[0], pick2: pt });
      if (!res) return { state: { ...resetToSelect(state, "Cannot chamfer parallel or invalid lines.", "error"), selectedIds: [] }, commit: null, action: null, nextSelectedIds: [] };
      const updates = res.entities.filter((e) => e.id === first.id || e.id === hit.id);
      const adds = res.entities.filter((e) => e.id !== first.id && e.id !== hit.id);
      return {
        state: { ...resetToSelect(state, `Chamfered (${state.params.chamferD1} x ${state.params.chamferD2}).`, "result"), selectedIds: [] },
        commit: { update: updates, ...(adds.length ? { add: adds } : {}), label: "Chamfer" },
        action: null,
        nextSelectedIds: [],
      };
    }

    case "STRETCH": {
      if (state.step === "box1") {
        return { state: { ...state, step: "box2", points: [pt], prompt: "STRETCH Specify opposite corner:" }, commit: null, action: null };
      }
      if (state.step === "box2") {
        return { state: { ...state, step: "base_pt", points: [...state.points, pt], prompt: "STRETCH Specify base point:" }, commit: null, action: null };
      }
      if (state.step === "base_pt") {
        return { state: { ...state, step: "dest_pt", points: [...state.points, pt], prompt: "STRETCH Specify second point of displacement:" }, commit: null, action: null };
      }
      if (state.step === "dest_pt") {
        const [b1, b2, base] = state.points;
        const box = { minX: Math.min(b1[0], b2[0]), minY: Math.min(b1[1], b2[1]), maxX: Math.max(b1[0], b2[0]), maxY: Math.max(b1[1], b2[1]) };
        const dx = pt[0] - base[0], dy = pt[1] - base[1];
        const lm = buildLayerMap(context.layerMap);
        const candidates = (context.spatialIndex
          ? context.spatialIndex.selectMarquee(box, "crossing", lm, context.blocks)
          : (context.entities || [])
        ).filter((e) => !isEntityLocked(e, lm));
        const stretched = stretchEntities(candidates, box, [dx, dy]);
        return {
          state: { ...resetToSelect(state, `Stretched ${stretched.length} object(s).`, "result"), selectedIds: [] },
          commit: { update: stretched, label: `Stretch ${stretched.length} object(s)` },
          action: null,
          nextSelectedIds: [],
        };
      }
      return { state, commit: null, action: null };
    }

    case "DIST": {
      if (state.step === "p1") {
        return { state: { ...state, step: "p2", points: [pt], prompt: "DIST Specify second point:" }, commit: null, action: null };
      }
      const p1 = state.points[0];
      const dx = pt[0] - p1[0], dy = pt[1] - p1[1];
      const distance = Math.hypot(dx, dy);
      const angleDeg = ((Math.atan2(dy, dx) * 180) / Math.PI + 360) % 360;
      const summary = `Distance = ${formatCadLength(distance, uCode)}, Angle = ${angleDeg.toFixed(2)}°, dX = ${formatCadLength(dx, uCode)}, dY = ${formatCadLength(dy, uCode)}`;
      return {
        state: resetToSelect(state, summary, "result"),
        commit: null,
        action: { type: "inquiry:dist", distance, dx, dy, angleDeg, summary },
      };
    }

    case "AREA": {
      const pts = [...state.points, pt];
      return {
        state: { ...state, points: pts, prompt: "AREA Specify next point (Enter to compute):", options: [{ key: "U", label: "Undo" }] },
        commit: null,
        action: null,
      };
    }

    case "ROOM": {
      const room = (context.findEnclosedRoom || findEnclosedRoom)(context.entities || [], pt, {
        layerMap: context.layerMap,
        blocks: context.blocks,
        gapTol: context.gapTol ?? 0,
      });
      if (!room) {
        return { state: { ...state, log: appendLog(state, "No closed room boundary found.", "error") }, commit: null, action: null };
      }
      return {
        state: resetToSelect(state, `Room found: ${formatCadArea(room.area, uCode)}`, "result"),
        commit: null,
        action: { type: "takeoff:room", room, point: pt },
      };
    }

    case "SIMILAR": {
      const hit = resolveHitEntity(pt, context);
      if (!hit) return { state, commit: null, action: null };
      return {
        state: resetToSelect(state, `Counting similar to ${hit.block || hit.type}.`, "result"),
        commit: null,
        action: { type: "takeoff:similar", seedEntityIds: [hit.id] },
      };
    }

    default:
      return { state, commit: null, action: null };
  }
}

/**
 * Process keyboard / command-line text input (`Enter`, `Spacebar`, `Esc`, aliases, sub-options, coordinates, scalars).
 */
export function handleCommandText(state, rawInput, context = {}) {
  const raw = String(rawInput ?? "");
  const trimmed = raw.trim();
  const upper = trimmed.toUpperCase();
  const uCode = context.units?.code || context.unitsCode || "mm";

  // Esc / Cancel
  if (trimmed === "\x1b" || upper === "ESC" || upper === "CANCEL") {
    return {
      state: { ...resetToSelect(state, "*Cancel*", "info"), selectedIds: [] },
      commit: null,
      action: null,
      nextSelectedIds: [],
    };
  }

  // Idle mode: empty repeats lastCommand; otherwise parse command/alias
  if (state.activeCommand === "SELECT") {
    if (!trimmed) {
      if (state.lastCommand) return startCommand(state, state.lastCommand, context);
      return { state, commit: null, action: null };
    }
    return startCommand(state, trimmed, context);
  }

  // Empty Enter/Spacebar inside active command
  if (!trimmed) {
    if (["LINE", "PLINE", "SPLINE", "WALL", "AREA"].includes(state.activeCommand)) {
      return finishDrawMultiPoint(state, context, false);
    }
    if (state.activeCommand === "COPY" && state.step === "dest_pt") {
      return {
        state: { ...resetToSelect(state, "COPY finished.", "info"), selectedIds: [] },
        commit: null,
        action: null,
        nextSelectedIds: [],
      };
    }
    if ((state.activeCommand === "TRIM" || state.activeCommand === "EXTEND") && state.step === "select_cutters") {
      const allIds = (context.entities || []).map((e) => e.id).filter(Boolean);
      return {
        state: {
          ...state,
          subIds: allIds,
          selectedIds: [],
          step: "pick_target",
          prompt: `${state.activeCommand} Select object to ${state.activeCommand.toLowerCase()}:`,
          options: [],
        },
        commit: null,
        action: null,
        nextSelectedIds: [],
      };
    }
    if (state.step === "select_objects") {
      if (["ERASE", "EXPLODE", "JOIN", "BIND"].includes(state.activeCommand)) {
        return finishImmediateSelectedModify(state, state.activeCommand, context);
      }
      const nextStep = state.activeCommand === "MIRROR" ? "m1" : "base_pt";
      return {
        state: {
          ...state,
          step: nextStep,
          prompt: nextStep === "m1" ? "MIRROR Specify first point of mirror line:" : `${state.activeCommand} Specify base point:`,
        },
        commit: null,
        action: null,
      };
    }
    if (state.activeCommand === "POLYGON" && state.step === "enter_sides") {
      return {
        state: { ...state, step: "center", prompt: "POLYGON Specify center of polygon:", options: [] },
        commit: null,
        action: null,
      };
    }
    if (state.activeCommand === "OFFSET" && state.step === "enter_dist") {
      return {
        state: { ...state, step: "pick_obj", prompt: "OFFSET Select object to offset:" },
        commit: null,
        action: null,
      };
    }
    if (state.activeCommand === "MIRROR" && state.step === "confirm_erase") {
      const { all } = unlockedSelected(state, context);
      const [m1, m2] = state.points;
      const mirrored = all.map((e) => ({ ...mirrorEntity(e, m1, m2), id: makeCadId("ent"), handle: null }));
      return {
        state: { ...resetToSelect(state, `Mirrored ${mirrored.length} object(s).`, "result"), selectedIds: [] },
        commit: { add: mirrored, label: `Mirror ${mirrored.length} object(s)` },
        action: null,
        nextSelectedIds: [],
      };
    }
    return { state: resetToSelect(state), commit: null, action: null };
  }

  // Raw text steps (must precede sub-option keywords!)
  if (state.step === "enter_text") {
    const bp = baseProps(context);
    if (state.activeCommand === "TEXT") {
      const p = state.points[0];
      const ent = {
        ...bp,
        id: makeCadId("txt"),
        type: "TEXT",
        x: p[0],
        y: p[1],
        text: raw,
        height: state.params.textHeight,
        rotation: 0,
        align: "left",
        width: 0,
        style: "Standard",
      };
      return { state: resetToSelect(state, "Created TEXT.", "result"), commit: { add: [ent], label: "Draw TEXT" }, action: null };
    }
    if (state.activeCommand === "MTEXT") {
      const [c1, c2] = state.points;
      const ent = {
        ...bp,
        id: makeCadId("mtxt"),
        type: "MTEXT",
        x: Math.min(c1[0], c2[0]),
        y: Math.max(c1[1], c2[1]),
        text: raw,
        height: state.params.textHeight,
        rotation: 0,
        align: "top_left",
        width: Math.max(10, Math.abs(c2[0] - c1[0])),
        style: "Standard",
      };
      return { state: resetToSelect(state, "Created MTEXT.", "result"), commit: { add: [ent], label: "Draw MTEXT" }, action: null };
    }
  }

  if (state.activeCommand === "INSERT" && state.step === "enter_block") {
    return {
      state: { ...state, step: "insert_pt", params: { ...state.params, blockName: trimmed }, prompt: `INSERT Specify insertion point for '${trimmed}':` },
      commit: null,
      action: null,
    };
  }

  // Sub-option handling
  if ((upper === "U" || upper === "UNDO") && ["LINE", "PLINE", "SPLINE", "WALL", "AREA"].includes(state.activeCommand)) {
    if (state.points.length <= 1) {
      return {
        state: { ...state, step: "first_pt", points: [], segments: [], prompt: `${state.activeCommand} Specify first point:` },
        commit: null,
        action: null,
      };
    }
    const pts = state.points.slice(0, -1);
    const segs = state.segments.slice(0, Math.max(0, pts.length - 1));
    return {
      state: { ...state, points: pts, segments: segs, log: appendLog(state, "Removed last point.", "info") },
      commit: null,
      action: null,
    };
  }

  if ((upper === "C" || upper === "CLOSE") && ["LINE", "PLINE", "SPLINE", "WALL"].includes(state.activeCommand) && state.points.length >= 3) {
    return finishDrawMultiPoint(state, context, true);
  }

  if (state.activeCommand === "PLINE") {
    if (upper === "A" || upper === "ARC") {
      return { state: { ...state, params: { ...state.params, arcMode: true }, prompt: "PLINE (Arc mode) Specify endpoint of arc:" }, commit: null, action: null };
    }
    if (upper === "L" || upper === "LINE") {
      return { state: { ...state, params: { ...state.params, arcMode: false }, prompt: "PLINE (Line mode) Specify next point:" }, commit: null, action: null };
    }
  }

  if (state.activeCommand === "CIRCLE") {
    if (upper === "3P") return { state: { ...state, step: "3p1", points: [], prompt: "CIRCLE Specify first point on circle:" }, commit: null, action: null };
    if (upper === "D" || upper === "DIAMETER") {
      return { state: { ...state, params: { ...state.params, circleDiameter: true }, prompt: "CIRCLE Specify diameter of circle:" }, commit: null, action: null };
    }
  }

  if (state.activeCommand === "POLYGON" && state.step === "radius") {
    if (upper === "I" || upper === "INSCRIBED") {
      return { state: { ...state, params: { ...state.params, polygonMode: "inscribed" } }, commit: null, action: null };
    }
    if (upper === "C" || upper === "CIRCUMSCRIBED") {
      return { state: { ...state, params: { ...state.params, polygonMode: "circumscribed" } }, commit: null, action: null };
    }
  }

  if (state.activeCommand === "DIM") {
    if (upper === "L" || upper === "LINEAR") return { state: { ...state, params: { ...state.params, dimType: "linear" } }, commit: null, action: null };
    if (upper === "A" || upper === "ALIGNED") return { state: { ...state, params: { ...state.params, dimType: "aligned" } }, commit: null, action: null };
  }

  if (state.activeCommand === "INSERT" && (upper === "B" || upper === "BLOCK")) {
    return { state: { ...state, step: "enter_block", prompt: "INSERT Enter block name:" }, commit: null, action: null };
  }

  if (state.activeCommand === "WALL") {
    if (upper === "T" || upper === "THICKNESS") return { state: { ...state, step: "enter_thickness", prompt: "WALL Enter wall thickness:" }, commit: null, action: null };
    if (upper === "H" || upper === "HEIGHT") return { state: { ...state, step: "enter_height", prompt: "WALL Enter wall height:" }, commit: null, action: null };
    if (upper === "J" || upper === "JUSTIFY") return { state: { ...state, step: "enter_just", prompt: "WALL Justification [Center/Left/Right]:" }, commit: null, action: null };
    if (state.step === "enter_just" && ["CENTER", "LEFT", "RIGHT"].includes(upper)) {
      return { state: { ...state, step: "first_pt", params: { ...state.params, wallJustification: upper.toLowerCase() }, prompt: "WALL Specify start point:" }, commit: null, action: null };
    }
  }

  if ((state.activeCommand === "TRIM" || state.activeCommand === "EXTEND") && state.step === "select_cutters" && upper === "ALL") {
    const allIds = (context.entities || []).map((e) => e.id).filter(Boolean);
    return {
      state: { ...state, subIds: allIds, selectedIds: [], step: "pick_target", prompt: `${state.activeCommand} Select object to ${state.activeCommand.toLowerCase()}:`, options: [] },
      commit: null,
      action: null,
      nextSelectedIds: [],
    };
  }

  if (state.activeCommand === "FILLET" && (upper === "R" || upper === "RADIUS")) {
    return { state: { ...state, step: "enter_radius", prompt: `FILLET Specify fillet radius <${state.params.radius}>:` }, commit: null, action: null };
  }
  if (state.activeCommand === "CHAMFER" && (upper === "D" || upper === "DISTANCE")) {
    return { state: { ...state, step: "enter_d1", prompt: `CHAMFER Specify first chamfer distance <${state.params.chamferD1}>:` }, commit: null, action: null };
  }

  if (state.activeCommand === "MIRROR" && state.step === "confirm_erase") {
    const erase = upper === "Y" || upper === "YES";
    const { editable, all } = unlockedSelected(state, context);
    const [m1, m2] = state.points;
    if (erase) {
      const updated = editable.map((e) => mirrorEntity(e, m1, m2));
      return {
        state: { ...resetToSelect(state, `Mirrored ${updated.length} object(s) (source erased).`, "result"), selectedIds: [] },
        commit: { update: updated, label: `Mirror ${updated.length} object(s)` },
        action: null,
        nextSelectedIds: [],
      };
    }
    const mirrored = all.map((e) => ({ ...mirrorEntity(e, m1, m2), id: makeCadId("ent"), handle: null }));
    return {
      state: { ...resetToSelect(state, `Mirrored ${mirrored.length} object(s).`, "result"), selectedIds: [] },
      commit: { add: mirrored, label: `Mirror ${mirrored.length} object(s)` },
      action: null,
      nextSelectedIds: [],
    };
  }

  // Parse numeric / coordinate input
  const prevPt = state.points.length ? state.points[state.points.length - 1] : null;
  const parsed = parseCoordinateInput(trimmed, prevPt, uCode, context.cursorRay);
  if (!parsed) {
    return { state: { ...state, log: appendLog(state, `Invalid input: ${trimmed}`, "error") }, commit: null, action: null };
  }

  if (parsed.isScalar) {
    const val = parsed.scalar;
    if (state.activeCommand === "POLYGON" && state.step === "enter_sides") {
      const sides = Math.max(3, Math.min(128, Math.round(val)));
      return {
        state: { ...state, step: "center", params: { ...state.params, polygonSides: sides }, prompt: "POLYGON Specify center of polygon:", options: [] },
        commit: null,
        action: null,
      };
    }
    if (state.activeCommand === "OFFSET" && state.step === "enter_dist") {
      if (!(val > 0)) return { state, commit: null, action: null };
      return {
        state: { ...state, step: "pick_obj", params: { ...state.params, offsetDist: val }, prompt: "OFFSET Select object to offset:" },
        commit: null,
        action: null,
      };
    }
    if (state.activeCommand === "FILLET" && state.step === "enter_radius") {
      return {
        state: { ...state, step: "pick_first", params: { ...state.params, radius: Math.max(0, val) }, prompt: `FILLET Select first line (R=${Math.max(0, val)}):` },
        commit: null,
        action: null,
      };
    }
    if (state.activeCommand === "CHAMFER" && state.step === "enter_d1") {
      return {
        state: { ...state, step: "enter_d2", params: { ...state.params, chamferD1: Math.max(0, val) }, prompt: "CHAMFER Specify second chamfer distance:" },
        commit: null,
        action: null,
      };
    }
    if (state.activeCommand === "CHAMFER" && state.step === "enter_d2") {
      return {
        state: { ...state, step: "pick_first", params: { ...state.params, chamferD2: Math.max(0, val) }, prompt: "CHAMFER Select first line:" },
        commit: null,
        action: null,
      };
    }
    if (state.activeCommand === "WALL" && state.step === "enter_thickness") {
      return {
        state: { ...state, step: "first_pt", params: { ...state.params, wallThickness: Math.max(1, val) }, prompt: "WALL Specify start point:" },
        commit: null,
        action: null,
      };
    }
    if (state.activeCommand === "WALL" && state.step === "enter_height") {
      return {
        state: { ...state, step: "first_pt", params: { ...state.params, wallHeight: Math.max(1, val) }, prompt: "WALL Specify start point:" },
        commit: null,
        action: null,
      };
    }
    if (state.activeCommand === "CIRCLE" && state.step === "radius") {
      const c = state.points[0];
      const r = state.params.circleDiameter ? val * 0.5 : val;
      if (!(r > 1e-9)) return { state, commit: null, action: null };
      const ent = { ...baseProps(context), id: makeCadId("cir"), type: "CIRCLE", cx: c[0], cy: c[1], r };
      return {
        state: resetToSelect(state, `Created CIRCLE (R=${formatCadLength(r, uCode)}).`, "result"),
        commit: { add: [ent], label: "Draw CIRCLE" },
        action: null,
      };
    }
    if (state.activeCommand === "ROTATE" && state.step === "angle_pt") {
      const base = state.points[0];
      const angleRad = (val * Math.PI) / 180;
      const { editable } = unlockedSelected(state, context);
      const updated = editable.map((e) => rotateEntity(e, base, angleRad));
      return {
        state: { ...resetToSelect(state, `Rotated ${updated.length} object(s) by ${val}°.`, "result"), selectedIds: [] },
        commit: { update: updated, label: `Rotate ${updated.length} object(s)` },
        action: null,
        nextSelectedIds: [],
      };
    }
    if (state.activeCommand === "SCALE" && state.step === "scale_pt") {
      if (!(Math.abs(val) > 1e-9)) return { state, commit: null, action: null };
      const base = state.points[0];
      const { editable } = unlockedSelected(state, context);
      const updated = editable.map((e) => scaleEntity(e, base, val));
      return {
        state: { ...resetToSelect(state, `Scaled ${updated.length} object(s) by ${val}.`, "result"), selectedIds: [] },
        commit: { update: updated, label: `Scale ${updated.length} object(s)` },
        action: null,
        nextSelectedIds: [],
      };
    }
    if (state.activeCommand === "POLYGON" && state.step === "radius") {
      const c = state.points[0];
      return handleCommandPoint(state, [c[0] + val, c[1]], context);
    }
  }

  if (parsed.pt) {
    return handleCommandPoint(state, parsed.pt, context);
  }

  return { state: { ...state, log: appendLog(state, "Specify cursor direction for scalar distance.", "info") }, commit: null, action: null };
}

/**
 * Generate live rubber-band preview entities, guide rays, and dynamic cursor readout.
 */
export function getCommandPreview(state, cursorWorldPt, context = {}) {
  if (!state || !cursorWorldPt || state.activeCommand === "SELECT") {
    return { entities: [], guides: [], crossingBox: null, readout: null };
  }
  const cmd = state.activeCommand;
  const pts = state.points || [];
  const p = [cursorWorldPt[0], cursorWorldPt[1]];
  const bp = baseProps(context);
  const entities = [];
  const guides = [];
  let crossingBox = null;
  let readout = null;

  if (pts.length) {
    const last = pts[pts.length - 1];
    const dist = Math.hypot(p[0] - last[0], p[1] - last[1]);
    const angleDeg = ((Math.atan2(p[1] - last[1], p[0] - last[0]) * 180) / Math.PI + 360) % 360;
    readout = { dist, angleDeg, pt: p };
  }

  if (cmd === "LINE" && pts.length >= 1) {
    for (let i = 0; i < pts.length - 1; i++) {
      entities.push({ ...bp, type: "LINE", x1: pts[i][0], y1: pts[i][1], x2: pts[i + 1][0], y2: pts[i + 1][1] });
    }
    const last = pts[pts.length - 1];
    entities.push({ ...bp, type: "LINE", x1: last[0], y1: last[1], x2: p[0], y2: p[1] });
  } else if (cmd === "PLINE" && pts.length >= 1) {
    const prevPts = plinePointsWithBulges(pts, state.segments);
    const last = pts[pts.length - 1];
    const lastBulge = state.params.arcMode ? tangentBulge(pts[pts.length - 2], last, p) : 0;
    prevPts[prevPts.length - 1] = lastBulge ? [last[0], last[1], lastBulge] : [last[0], last[1]];
    prevPts.push([p[0], p[1]]);
    entities.push({ ...bp, type: "LWPOLYLINE", pts: prevPts, closed: false });
  } else if (cmd === "SPLINE" && pts.length >= 1) {
    entities.push({ ...bp, type: "SPLINE", controlPts: [...pts, p], degree: Math.min(3, pts.length), closed: false, sampled: [] });
  } else if (cmd === "WALL" && pts.length >= 1) {
    entities.push({
      ...bp,
      type: "WALL",
      pts: [...pts, p],
      thickness: state.params.wallThickness,
      height: state.params.wallHeight,
      justification: state.params.wallJustification,
      openings: [],
    });
  } else if (cmd === "RECTANG" && pts.length === 1) {
    const a = pts[0];
    entities.push({ ...bp, type: "LWPOLYLINE", pts: [[a[0], a[1]], [p[0], a[1]], [p[0], p[1]], [a[0], p[1]]], closed: true });
  } else if (cmd === "CIRCLE" && state.step === "radius" && pts.length === 1) {
    const d = Math.hypot(p[0] - pts[0][0], p[1] - pts[0][1]);
    const r = state.params.circleDiameter ? d * 0.5 : d;
    if (r > 0) entities.push({ ...bp, type: "CIRCLE", cx: pts[0][0], cy: pts[0][1], r });
    guides.push([pts[0], p]);
  } else if (cmd === "ARC" && pts.length >= 1) {
    if (pts.length === 1) guides.push([pts[0], p]);
    else {
      const c = circle3Pt(pts[0], pts[1], p);
      if (c) entities.push({ ...bp, type: "ARC", cx: c.cx, cy: c.cy, r: c.r, startAngle: c.startAngle, endAngle: c.endAngle });
    }
  } else if (cmd === "ELLIPSE" && pts.length >= 1) {
    if (pts.length === 1) guides.push([pts[0], p]);
    else {
      const [a1, a2] = pts;
      const cx = (a1[0] + a2[0]) * 0.5, cy = (a1[1] + a2[1]) * 0.5;
      const mx = a2[0] - cx, my = a2[1] - cy;
      const maj = Math.hypot(mx, my);
      if (maj > 1e-9) {
        const ratio = Math.min(1, Math.max(1e-3, Math.hypot(p[0] - cx, p[1] - cy) / maj));
        entities.push({ ...bp, type: "ELLIPSE", cx, cy, mx, my, ratio, startParam: 0, endParam: TAU });
      }
    }
  } else if (cmd === "POLYGON" && state.step === "radius" && pts.length === 1) {
    const polyPts = buildPolygonPts(pts[0], p, state.params.polygonSides, state.params.polygonMode);
    if (polyPts.length >= 3) entities.push({ ...bp, type: "LWPOLYLINE", pts: polyPts, closed: true });
    guides.push([pts[0], p]);
  } else if (cmd === "DIM" && pts.length >= 1) {
    if (pts.length === 1) guides.push([pts[0], p]);
    else {
      const [p1, p2] = pts;
      entities.push({ ...bp, type: "DIMENSION", dimType: state.params.dimType, p1, p2, defPt: p, textPos: [(p1[0] + p2[0]) * 0.5, p[1]], measured: Math.hypot(p2[0] - p1[0], p2[1] - p1[1]) });
    }
  } else if ((cmd === "MOVE" || cmd === "COPY") && state.step === "dest_pt" && pts.length === 1) {
    const dx = p[0] - pts[0][0], dy = p[1] - pts[0][1];
    const selSet = new Set(state.selectedIds || []);
    for (const e of context.entities || []) {
      if (selSet.has(e.id)) entities.push(moveEntity(e, dx, dy));
    }
    guides.push([pts[0], p]);
  } else if (cmd === "ROTATE" && state.step === "angle_pt" && pts.length === 1) {
    const ang = Math.atan2(p[1] - pts[0][1], p[0] - pts[0][0]);
    const selSet = new Set(state.selectedIds || []);
    for (const e of context.entities || []) {
      if (selSet.has(e.id)) entities.push(rotateEntity(e, pts[0], ang));
    }
    guides.push([pts[0], p]);
  } else if (cmd === "MIRROR" && state.step === "m2" && pts.length === 1) {
    const selSet = new Set(state.selectedIds || []);
    for (const e of context.entities || []) {
      if (selSet.has(e.id)) entities.push(mirrorEntity(e, pts[0], p));
    }
    guides.push([pts[0], p]);
  } else if (cmd === "SCALE" && state.step === "scale_pt" && pts.length === 1) {
    const f = Math.max(1e-6, Math.hypot(p[0] - pts[0][0], p[1] - pts[0][1]));
    const selSet = new Set(state.selectedIds || []);
    for (const e of context.entities || []) {
      if (selSet.has(e.id)) entities.push(scaleEntity(e, pts[0], f));
    }
    guides.push([pts[0], p]);
  } else if (cmd === "STRETCH") {
    if (state.step === "box2" && pts.length === 1) {
      crossingBox = { minX: Math.min(pts[0][0], p[0]), minY: Math.min(pts[0][1], p[1]), maxX: Math.max(pts[0][0], p[0]), maxY: Math.max(pts[0][1], p[1]) };
    } else if (state.step === "dest_pt" && pts.length === 3) {
      const [b1, b2, base] = pts;
      const box = { minX: Math.min(b1[0], b2[0]), minY: Math.min(b1[1], b2[1]), maxX: Math.max(b1[0], b2[0]), maxY: Math.max(b1[1], b2[1]) };
      const lm = buildLayerMap(context.layerMap);
      const cands = (context.spatialIndex
        ? context.spatialIndex.selectMarquee(box, "crossing", lm, context.blocks)
        : (context.entities || [])).filter((e) => !isEntityLocked(e, lm));
      entities.push(...stretchEntities(cands, box, [p[0] - base[0], p[1] - base[1]]));
      guides.push([base, p]);
    }
  } else if (cmd === "DIST" && state.step === "p2" && pts.length === 1) {
    guides.push([pts[0], p]);
  } else if (cmd === "AREA" && pts.length >= 1) {
    entities.push({ ...bp, type: "LWPOLYLINE", pts: [...pts, p], closed: pts.length >= 2 });
  }

  return { entities, guides, crossingBox, readout };
}

/**
 * Stateful convenience wrapper around the pure CAD command state machine.
 */
export class CadCommandEngine {
  constructor(initialState = {}) {
    this.state = createCommandState(initialState);
  }
  start(cmdName, context = {}) {
    const res = startCommand(this.state, cmdName, context);
    this.state = res.state;
    return res;
  }
  point(worldPt, context = {}) {
    const res = handleCommandPoint(this.state, worldPt, context);
    this.state = res.state;
    return res;
  }
  text(rawText, context = {}) {
    const res = handleCommandText(this.state, rawText, context);
    this.state = res.state;
    return res;
  }
  preview(cursorWorldPt, context = {}) {
    return getCommandPreview(this.state, cursorWorldPt, context);
  }
  cancel() {
    return this.text("ESC");
  }
}
