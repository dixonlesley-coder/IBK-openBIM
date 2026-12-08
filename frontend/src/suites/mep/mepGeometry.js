// Pure 2D MEP geometry, ortho snap, click-to-branch, riser, room, duplicate, and heatmap probe helpers (Node + Browser safe).
import { MEP_SERVICES, SERVICE_BY_ID } from "./mepApi.js";

export function nextMepId(prefix, existingList = []) {
  const used = new Set(existingList.map((x) => x.id));
  let n = existingList.length + 1;
  while (used.has(`${prefix}${n}`)) n += 1;
  return `${prefix}${n}`;
}

export function snapOrthoPoint(origin, target, enabled) {
  if (!enabled || !origin || !target) return target;
  const dx = target.x - origin.x;
  const dy = target.y - origin.y;
  if (Math.abs(dx) >= Math.abs(dy)) return { x: target.x, y: origin.y };
  return { x: origin.x, y: target.y };
}

export function nearestNodeOnSheet(nodes, sheetId, floorIndex, x, y, maxDistPx) {
  let best = null;
  let bestD = maxDistPx;
  for (const n of nodes || []) {
    if (n.sheetId !== sheetId || n.floor !== floorIndex) continue;
    const d = Math.hypot(n.x - x, n.y - y);
    if (d <= bestD) {
      bestD = d;
      best = n;
    }
  }
  return best;
}

export function projectPointToSegment(px, py, ax, ay, bx, by) {
  const dx = bx - ax;
  const dy = by - ay;
  const len2 = dx * dx + dy * dy;
  if (len2 <= 1e-6) return { x: ax, y: ay, t: 0, dist: Math.hypot(px - ax, py - ay) };
  const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / len2));
  const x = ax + t * dx;
  const y = ay + t * dy;
  return { x, y, t, dist: Math.hypot(px - x, py - y) };
}

export function nearestEdgePointOnSheet(nodesById, edges, sheetId, floorIndex, x, y, maxDistPx) {
  let best = null;
  let bestD = maxDistPx;
  for (const e of edges || []) {
    if (e.kind === "riser") continue;
    const a = nodesById.get(e.from);
    const b = nodesById.get(e.to);
    if (!a || !b || a.sheetId !== sheetId || b.sheetId !== sheetId) continue;
    if (a.floor !== floorIndex || b.floor !== floorIndex) continue;
    const proj = projectPointToSegment(x, y, a.x, a.y, b.x, b.y);
    if (proj.t > 0.04 && proj.t < 0.96 && proj.dist <= bestD) {
      bestD = proj.dist;
      best = { edge: e, x: proj.x, y: proj.y };
    }
  }
  return best;
}

export function resolveOrCreateNodeOnSheet(mechx, { sheetId, floor, x, y, snapPx = 14, service = "coldWater", extra = {} }) {
  const nodes = [...(mechx.network?.nodes || [])];
  let edges = [...(mechx.network?.edges || [])];
  const byId = new Map(nodes.map((n) => [n.id, n]));

  const hitNode = nearestNodeOnSheet(nodes, sheetId, floor, x, y, snapPx);
  if (hitNode) {
    return { nodeId: hitNode.id, point: { x: hitNode.x, y: hitNode.y }, mechx };
  }

  const hitEdge = nearestEdgePointOnSheet(byId, edges, sheetId, floor, x, y, snapPx * 0.85);
  const newId = nextMepId("n_", nodes);
  const newNode = {
    id: newId,
    sheetId,
    x: hitEdge ? hitEdge.x : x,
    y: hitEdge ? hitEdge.y : y,
    floor,
    role: extra.component || extra.fixture ? "fixture" : "main",
    ...extra,
  };
  nodes.push(newNode);

  if (hitEdge) {
    const old = hitEdge.edge;
    edges = edges.filter((e) => e.id !== old.id);
    edges.push({ ...old, id: nextMepId("e_", edges), to: newId });
    edges.push({ ...old, id: nextMepId("e_", edges), from: newId });
    void service;
  }

  return {
    nodeId: newId,
    point: { x: newNode.x, y: newNode.y },
    mechx: { ...mechx, network: { ...(mechx.network || {}), nodes, edges } },
  };
}

export function addMepRunSegment(mechx, { sheetId, floor, fromNodeId, x, y, service, snapPx = 14 }) {
  const res = resolveOrCreateNodeOnSheet(mechx, { sheetId, floor, x, y, snapPx, service });
  if (!fromNodeId || fromNodeId === res.nodeId) {
    return { nodeId: res.nodeId, point: res.point, mechx: res.mechx };
  }
  const edges = [...(res.mechx.network?.edges || [])];
  const dup = edges.some(
    (e) =>
      e.service === service &&
      ((e.from === fromNodeId && e.to === res.nodeId) || (e.from === res.nodeId && e.to === fromNodeId)),
  );
  if (!dup) {
    edges.push({
      id: nextMepId("e_", edges),
      from: fromNodeId,
      to: res.nodeId,
      service,
      kind: "run",
    });
  }
  return {
    nodeId: res.nodeId,
    point: res.point,
    mechx: { ...res.mechx, network: { ...(res.mechx.network || {}), edges } },
  };
}

export function addMepRiser(mechx, { sheetId, fromFloor, toFloor, x, y, service, snapPx = 14 }) {
  const floorSheets = mechx.sheetFloors || {};
  const sheets = mechx.sheets || [];
  const sheetForFloor = (fl) => {
    const match = sheets.find((s) => Number(floorSheets[s.id] ?? 0) === fl);
    return match ? match.id : sheetId;
  };
  const step1 = resolveOrCreateNodeOnSheet(mechx, { sheetId, floor: fromFloor, x, y, snapPx, service });
  const targetFloor = toFloor !== fromFloor ? toFloor : fromFloor + 1;
  const targetSheet = sheetForFloor(targetFloor);
  const step2 = resolveOrCreateNodeOnSheet(step1.mechx, {
    sheetId: targetSheet,
    floor: targetFloor,
    x: step1.point.x,
    y: step1.point.y,
    snapPx,
    service,
  });
  const edges = [...(step2.mechx.network?.edges || [])];
  if (step1.nodeId !== step2.nodeId) {
    edges.push({
      id: nextMepId("e_", edges),
      from: step1.nodeId,
      to: step2.nodeId,
      service,
      kind: "riser",
    });
  }
  return {
    mechx: { ...step2.mechx, network: { ...(step2.mechx.network || {}), edges } },
    nodeIds: [step1.nodeId, step2.nodeId],
  };
}

export function placeMepElement(mechx, { sheetId, floor, x, y, component, fixture, snapPx = 14 }) {
  const nodes = [...(mechx.network?.nodes || [])];
  const hit = nearestNodeOnSheet(nodes, sheetId, floor, x, y, snapPx);
  if (hit) {
    const updated = nodes.map((n) => {
      if (n.id !== hit.id) return n;
      const next = { ...n, role: "fixture" };
      if (component) {
        next.component = component;
        delete next.fixture;
      } else if (fixture) {
        next.fixture = fixture;
        delete next.component;
      }
      return next;
    });
    return {
      nodeId: hit.id,
      mechx: { ...mechx, network: { ...(mechx.network || {}), nodes: updated } },
    };
  }
  const extra = { role: "fixture" };
  if (component) extra.component = component;
  else if (fixture) extra.fixture = fixture;
  return resolveOrCreateNodeOnSheet(mechx, { sheetId, floor, x, y, snapPx: 0, extra });
}

export function addMepRoom(mechx, { sheetId, floor, ax, ay, bx, by, roomType = "office", name = "Room" }) {
  const rooms = [...(mechx.rooms || [])];
  const id = nextMepId("r_", rooms);
  rooms.push({
    id,
    sheetId,
    floor,
    ax: Math.min(ax, bx),
    ay: Math.min(ay, by),
    bx: Math.max(ax, bx),
    by: Math.max(ay, by),
    roomType,
    ceiling_m: 3.0,
    equipment: "fcu",
    name,
  });
  return { roomId: id, mechx: { ...mechx, rooms } };
}

export function deleteMepSelection(mechx, sel) {
  if (!sel || !sel.id) return mechx;
  if (sel.type === "node") {
    return {
      ...mechx,
      network: {
        ...(mechx.network || {}),
        nodes: (mechx.network?.nodes || []).filter((n) => n.id !== sel.id),
        edges: (mechx.network?.edges || []).filter((e) => e.from !== sel.id && e.to !== sel.id),
      },
    };
  }
  if (sel.type === "edge") {
    return {
      ...mechx,
      network: {
        ...(mechx.network || {}),
        edges: (mechx.network?.edges || []).filter((e) => e.id !== sel.id),
      },
    };
  }
  if (sel.type === "room") {
    return {
      ...mechx,
      rooms: (mechx.rooms || []).filter((r) => r.id !== sel.id),
    };
  }
  if (sel.type === "grid") {
    const grids = mechx.gridLines || mechx.grid_lines || [];
    return {
      ...mechx,
      gridLines: grids.filter((g) => g.id !== sel.id),
    };
  }
  return mechx;
}

function nextColLabel(cur) {
  if (!cur) return "A";
  const chars = cur.toUpperCase().split("");
  let i = chars.length - 1;
  while (i >= 0 && chars[i] === "Z") {
    chars[i] = "A";
    i -= 1;
  }
  if (i >= 0) {
    chars[i] = String.fromCharCode(chars[i].charCodeAt(0) + 1);
    return chars.join("");
  }
  return "A" + chars.join("");
}

export function nextMepGridLabel(gridLines = [], sheetId, axis) {
  const used = new Set(
    (gridLines || [])
      .filter((g) => g.sheetId === sheetId && g.axis === axis)
      .map((g) => String(g.label || "").trim().toUpperCase())
      .filter(Boolean),
  );
  if (axis === "row") {
    let n = 1;
    while (used.has(String(n))) n += 1;
    return String(n);
  }
  let lbl = "A";
  while (used.has(lbl)) lbl = nextColLabel(lbl);
  return lbl;
}

export function addMepGridLine(mechx, { sheetId, x1, y1, x2, y2 }) {
  const existing = [...(mechx.gridLines || mechx.grid_lines || [])];
  const dx = Math.abs(x2 - x1);
  const dy = Math.abs(y2 - y1);
  const axis = dy >= dx ? "col" : "row";
  const pos = axis === "col" ? x1 : y1;
  const label = nextMepGridLabel(existing, sheetId, axis);
  const id = nextMepId("g_", existing);
  existing.push({ id, sheetId, axis, pos, label });
  return {
    gridId: id,
    axis,
    pos,
    label,
    mechx: { ...mechx, gridLines: existing },
  };
}

export function duplicateFloorToTarget(mechx, sourceFloor, targetFloor, targetSheetId) {
  const nodes = [...(mechx.network?.nodes || [])];
  const edges = [...(mechx.network?.edges || [])];
  const rooms = [...(mechx.rooms || [])];
  const srcNodes = nodes.filter((n) => Number(n.floor) === Number(sourceFloor));
  const idMap = new Map();
  for (const n of srcNodes) {
    const nid = nextMepId("n_", nodes);
    idMap.set(n.id, nid);
    nodes.push({
      ...n,
      id: nid,
      floor: Number(targetFloor),
      sheetId: targetSheetId || n.sheetId,
    });
  }
  for (const e of edges.slice()) {
    if (e.kind === "riser") continue;
    const nf = idMap.get(e.from);
    const nt = idMap.get(e.to);
    if (nf && nt) {
      edges.push({ ...e, id: nextMepId("e_", edges), from: nf, to: nt });
    }
  }
  for (const r of rooms.filter((rm) => Number(rm.floor) === Number(sourceFloor))) {
    rooms.push({
      ...r,
      id: nextMepId("r_", rooms),
      floor: Number(targetFloor),
      sheetId: targetSheetId || r.sheetId,
    });
  }
  return { ...mechx, network: { ...(mechx.network || {}), nodes, edges }, rooms };
}

export function probeHeatmapAt(grid, xPx, yPx) {
  if (!grid || !grid.cols || !grid.rows || !Array.isArray(grid.values)) return null;
  const [ox, oy] = grid.origin_px || [0, 0];
  const cell = Number(grid.cell_px) || 1;
  const gx = (xPx - ox) / cell;
  const gy = (yPx - oy) / cell;
  if (gx < 0 || gy < 0 || gx >= grid.cols || gy >= grid.rows) return null;
  const c0 = Math.max(0, Math.min(grid.cols - 1, Math.floor(gx)));
  const r0 = Math.max(0, Math.min(grid.rows - 1, Math.floor(gy)));
  const c1 = Math.min(grid.cols - 1, c0 + 1);
  const r1 = Math.min(grid.rows - 1, r0 + 1);
  const fx = gx - c0;
  const fy = gy - r0;
  const at = (r, c) => Number(grid.values[r * grid.cols + c]);
  const v00 = at(r0, c0);
  const v10 = at(r0, c1);
  const v01 = at(r1, c0);
  const v11 = at(r1, c1);
  if (![v00, v10, v01, v11].every(Number.isFinite)) return null;
  const kpa = (v00 * (1 - fx) + v10 * fx) * (1 - fy) + (v01 * (1 - fx) + v11 * fx) * fy;
  let nearest = null;
  let bestD = Infinity;
  for (const s of grid.samples || []) {
    const d = Math.hypot(s.x - xPx, s.y - yPx);
    if (d < bestD) {
      bestD = d;
      nearest = s;
    }
  }
  return { kpa, nearest, distancePx: bestD };
}

export { MEP_SERVICES, SERVICE_BY_ID };
