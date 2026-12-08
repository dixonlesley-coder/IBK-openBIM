// Direct 3D pipe/duct routing state machine, axis locks (X/Y/Z), magnetic snapping,
// edge auto-tee splitting, and node/edge 3D edit helpers.
// Pure JS (no DOM/React imports, testable in Node).
import {
  buildBuildingLevels,
  mepNodeBaseElevationM,
  nodeFloorIndex,
  nodeSheetId,
  resolveCalibrations,
  worldPosToSheetPx,
} from "../../../lib/scene3dMep.js";
import { snapPointToGrid } from "./workPlane3d.js";

function cloneMechx(mechx) {
  return JSON.parse(JSON.stringify(mechx || {}));
}

function makeUid(prefix) {
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
}

export function closestPointOnSegment3D(p, a, b) {
  const abx = b[0] - a[0];
  const aby = b[1] - a[1];
  const abz = b[2] - a[2];
  const lenSq = abx * abx + aby * aby + abz * abz;
  if (lenSq < 1e-9) {
    return {
      point: [...a],
      t: 0,
      dist: Math.hypot(p[0] - a[0], p[1] - a[1], p[2] - a[2]),
    };
  }
  const apx = p[0] - a[0];
  const apy = p[1] - a[1];
  const apz = p[2] - a[2];
  const t = Math.max(0, Math.min(1, (apx * abx + apy * aby + apz * abz) / lenSq));
  const cx = a[0] + abx * t;
  const cy = a[1] + aby * t;
  const cz = a[2] + abz * t;
  return {
    point: [cx, cy, cz],
    t,
    dist: Math.hypot(p[0] - cx, p[1] - cy, p[2] - cz),
  };
}

/**
 * Closest Y on vertical line (x = lineX, z = lineZ) to a 3D ray (origin, dir).
 * Used when Z-axis lock is active while routing risers/drops in 3D perspective.
 */
export function closestYOnVerticalLineToRay(lineX, lineZ, rayOrigin, rayDir) {
  // Line P(s) = (lineX, s, lineZ), dir u = (0, 1, 0)
  // Ray Q(t) = O + t * d
  // Minimize |P(s) - Q(t)|^2
  const w0x = lineX - rayOrigin[0];
  const w0y = -rayOrigin[1];
  const w0z = lineZ - rayOrigin[2];
  const a = 1.0; // u·u
  const b = rayDir[1]; // u·d
  const c = rayDir[0] * rayDir[0] + rayDir[1] * rayDir[1] + rayDir[2] * rayDir[2]; // d·d
  const d = w0y; // u·w0
  const e = rayDir[0] * w0x + rayDir[1] * w0y + rayDir[2] * w0z; // d·w0
  const denom = a * c - b * b;
  if (Math.abs(denom) < 1e-8) return null;
  const s = (b * e - c * d) / denom;
  return Number.isFinite(s) ? s : null;
}

/**
 * Apply AEC orthogonal axis lock relative to anchorPoint:
 * - "X": Plan East-West (Three.js world X)
 * - "Y": Plan North-South (Three.js world Z)
 * - "Z": Vertical Riser/Drop (Three.js world Y)
 */
export function applyAxisLock3D(anchorPoint, candidatePoint, axisLock, ray = null) {
  if (!anchorPoint || !candidatePoint || !axisLock) return candidatePoint;
  if (axisLock === "X") {
    return [candidatePoint[0], anchorPoint[1], anchorPoint[2]];
  }
  if (axisLock === "Y") {
    return [anchorPoint[0], anchorPoint[1], candidatePoint[2]];
  }
  if (axisLock === "Z") {
    let targetY = candidatePoint[1];
    if (ray?.origin && ray?.direction) {
      const rayY = closestYOnVerticalLineToRay(anchorPoint[0], anchorPoint[2], ray.origin, ray.direction);
      if (rayY !== null) targetY = rayY;
    }
    return [anchorPoint[0], targetY, anchorPoint[2]];
  }
  return candidatePoint;
}

/**
 * Magnetic 3D snapping to:
 *  1) Existing node centers & equipment ports
 *  2) Existing pipe/duct edge centerlines (for auto-tee split insertion)
 */
export function findMagneticSnap3D(
  point,
  {
    nodes = [],
    edges = [],
    equipmentPorts = [],
    nodeSnapRadiusM = 0.35,
    edgeSnapRadiusM = 0.30,
    excludeNodeIds = null,
    preferService = null,
  } = {}
) {
  if (!point) return null;

  let bestNode = null;
  let bestNodeScore = Infinity;

  for (const n of nodes) {
    if (excludeNodeIds && excludeNodeIds.has(n.id)) continue;
    const dist = Math.hypot(point[0] - n.pos[0], point[1] - n.pos[1], point[2] - n.pos[2]);
    if (dist <= nodeSnapRadiusM) {
      const penalty = preferService && n.service && n.service !== preferService ? 0.05 : 0;
      if (dist + penalty < bestNodeScore) {
        bestNodeScore = dist + penalty;
        bestNode = {
          type: "node",
          nodeId: n.id,
          point: [...n.pos],
          dist,
          floorIndex: n.floorIndex,
          service: n.service,
          label: n.component || n.fixture || n.id,
        };
      }
    }
  }

  for (const port of equipmentPorts) {
    const dist = Math.hypot(point[0] - port.pos[0], point[1] - port.pos[1], point[2] - port.pos[2]);
    if (dist <= nodeSnapRadiusM && dist < bestNodeScore) {
      bestNodeScore = dist;
      bestNode = {
        type: "port",
        nodeId: port.nodeId || null,
        portId: port.id,
        point: [...port.pos],
        dist,
        floorIndex: port.floorIndex ?? 0,
        service: port.service || null,
        label: port.label || port.id,
      };
    }
  }

  if (bestNode) return bestNode;

  let bestEdge = null;
  let bestEdgeScore = Infinity;
  for (const e of edges) {
    if (!e.fromPos || !e.toPos) continue;
    const hit = closestPointOnSegment3D(point, e.fromPos, e.toPos);
    if (hit.t > 0.03 && hit.t < 0.97 && hit.dist <= edgeSnapRadiusM) {
      const penalty = preferService && e.service !== preferService ? 0.05 : 0;
      if (hit.dist + penalty < bestEdgeScore) {
        bestEdgeScore = hit.dist + penalty;
        bestEdge = {
          type: "edge",
          edgeId: e.id,
          t: hit.t,
          point: hit.point,
          dist: hit.dist,
          floorIndex: e.floorIndex ?? 0,
          service: e.service,
          label: `Tee on ${e.id}`,
        };
      }
    }
  }
  return bestEdge;
}

export function createRoutingSession(service = "coldWater") {
  return {
    active: true,
    service,
    axisLock: null, // null | "X" | "Y" | "Z"
    chain: [], // [{ nodeId, pos: [x,y,z], floorIndex }]
    previewPoint: null,
    snapTarget: null,
  };
}

export function setRoutingService(session, service) {
  return { ...session, service };
}

export function setRoutingAxisLock(session, axisLock) {
  const next = session.axisLock === axisLock ? null : axisLock;
  return { ...session, axisLock: next };
}

export function updateRoutingHover(
  session,
  rawCandidatePoint,
  {
    nodes = [],
    edges = [],
    equipmentPorts = [],
    gridStepM = 0.25,
    gridSnapEnabled = true,
    ray = null,
  } = {}
) {
  if (!rawCandidatePoint) return { ...session, previewPoint: null, snapTarget: null };
  const anchor = session.chain.length ? session.chain[session.chain.length - 1].pos : null;
  const locked = anchor && session.axisLock
    ? applyAxisLock3D(anchor, rawCandidatePoint, session.axisLock, ray)
    : rawCandidatePoint;

  const exclude = anchor ? new Set([session.chain[session.chain.length - 1].nodeId]) : null;
  const snap = findMagneticSnap3D(locked, {
    nodes,
    edges,
    equipmentPorts,
    excludeNodeIds: exclude,
    preferService: session.service,
  });

  if (snap) {
    return {
      ...session,
      previewPoint: snap.point,
      snapTarget: snap,
    };
  }

  const snapped = session.axisLock === "Z" ? locked : snapPointToGrid(locked, gridStepM, gridSnapEnabled);
  return {
    ...session,
    previewPoint: snapped,
    snapTarget: null,
  };
}

function defaultSheetForFloor(mechx, floorIndex, fallbackSheetId = null) {
  const sheetFloors = mechx.sheetFloors || {};
  for (const [sid, fi] of Object.entries(sheetFloors)) {
    if (Number(fi) === floorIndex) return sid;
  }
  return fallbackSheetId || mechx.sheets?.[0]?.id || "s_L1";
}

function createNodeAtWorldPos(mechx, worldPosM, floorIndex, sheetId, building, calibrations, extra = {}) {
  const { x, y } = worldPosToSheetPx(worldPosM, sheetId, calibrations);
  const draftNode = {
    id: extra.id || makeUid("n3d"),
    sheetId,
    x,
    y,
    floor: floorIndex,
    role: extra.role || "main",
    ...(extra.component ? { component: extra.component } : {}),
    ...(extra.fittingType ? { fittingType: extra.fittingType } : {}),
  };
  const baseElev = mepNodeBaseElevationM(draftNode, building);
  const zOffset = Number((worldPosM[1] - baseElev).toFixed(4));
  if (Math.abs(zOffset) > 1e-4) {
    draftNode.z_offset_m = zOffset;
  }
  return draftNode;
}

/**
 * Split an existing edge in `mechx` by inserting a tee node at `worldPosM`.
 */
export function splitEdgeInMechx(mechx, edgeId, worldPosM, building = null, calibrations = null) {
  const next = cloneMechx(mechx);
  const b = building || buildBuildingLevels(next.project || {});
  const cals = calibrations || resolveCalibrations(next);
  next.network = next.network || { nodes: [], edges: [] };
  const edges = next.network.edges || [];
  const nodes = next.network.nodes || [];

  const idx = edges.findIndex((e) => e.id === edgeId);
  if (idx < 0) return { mechx, teeNodeId: null, edgeIds: [] };
  const orig = edges[idx];
  const fromId = orig.from ?? orig.from_id ?? orig.fromId;
  const toId = orig.to ?? orig.to_id ?? orig.toId;
  const fromNode = nodes.find((n) => n.id === fromId);
  const fi = fromNode ? nodeFloorIndex(fromNode) : 0;
  const sid = fromNode ? nodeSheetId(fromNode) : defaultSheetForFloor(next, fi);

  const teeNode = createNodeAtWorldPos(next, worldPosM, fi, sid, b, cals, {
    id: makeUid("tee"),
    role: "main",
    fittingType: "tee",
  });
  nodes.push(teeNode);

  const e1 = { ...orig, id: makeUid(`${orig.id}_a`), from: fromId, to: teeNode.id };
  const e2 = { ...orig, id: makeUid(`${orig.id}_b`), from: teeNode.id, to: toId };
  edges.splice(idx, 1, e1, e2);

  return { mechx: next, teeNodeId: teeNode.id, edgeIds: [e1.id, e2.id] };
}

/**
 * Commit a 3D routing click (either starting a run or adding the next segment).
 */
export function commitRoutingPoint(
  session,
  mechx,
  {
    worldPosM = null,
    snapTarget = undefined,
    floorIndex = 0,
    sheetId = null,
    building = null,
    calibrations = null,
  } = {}
) {
  const pt = snapTarget?.point || worldPosM || session.previewPoint;
  if (!pt) return { session, mechx, createdNodeId: null, createdEdgeId: null };

  let next = cloneMechx(mechx);
  next.network = next.network || { nodes: [], edges: [] };
  next.network.nodes = next.network.nodes || [];
  next.network.edges = next.network.edges || [];

  const b = building || buildBuildingLevels(next.project || {});
  const cals = calibrations || resolveCalibrations(next);
  const activeSnap = snapTarget !== undefined ? snapTarget : session.snapTarget;

  let targetNodeId = null;
  let targetFloor = activeSnap?.floorIndex ?? floorIndex;
  let splitEdgeId = null;

  if (activeSnap?.type === "node" && activeSnap.nodeId) {
    targetNodeId = activeSnap.nodeId;
  } else if (activeSnap?.type === "edge" && activeSnap.edgeId) {
    const splitRes = splitEdgeInMechx(next, activeSnap.edgeId, pt, b, cals);
    next = splitRes.mechx;
    targetNodeId = splitRes.teeNodeId;
    splitEdgeId = activeSnap.edgeId;
  } else {
    const sid = sheetId || defaultSheetForFloor(next, targetFloor);
    const created = createNodeAtWorldPos(next, pt, targetFloor, sid, b, cals);
    next.network.nodes.push(created);
    targetNodeId = created.id;
  }

  let createdEdgeId = null;
  const prev = session.chain.length ? session.chain[session.chain.length - 1] : null;
  if (prev && prev.nodeId !== targetNodeId) {
    const horiz = Math.hypot(pt[0] - prev.pos[0], pt[2] - prev.pos[2]);
    const vert = Math.abs(pt[1] - prev.pos[1]);
    const isRiser = prev.floorIndex !== targetFloor || (horiz < 0.08 && vert > 0.08);
    createdEdgeId = makeUid("e3d");
    next.network.edges.push({
      id: createdEdgeId,
      from: prev.nodeId,
      to: targetNodeId,
      service: session.service,
      kind: isRiser ? "riser" : "run",
    });
  }

  const nextChain = [...session.chain, { nodeId: targetNodeId, pos: [...pt], floorIndex: targetFloor }];
  return {
    session: {
      ...session,
      chain: nextChain,
      previewPoint: null,
      snapTarget: null,
    },
    mechx: next,
    createdNodeId: targetNodeId,
    createdEdgeId,
    splitEdgeId,
  };
}

/**
 * Instant vertical riser/drop transition from the active chain end to another floor or elevation.
 */
export function insertVerticalRiserStep(
  session,
  mechx,
  {
    targetFloorIndex,
    targetElevationM = null,
    building = null,
    calibrations = null,
  }
) {
  if (!session.chain.length) return { session, mechx, createdNodeId: null, createdEdgeId: null };
  const last = session.chain[session.chain.length - 1];
  const b = building || buildBuildingLevels(mechx.project || {});
  const fi = targetFloorIndex ?? last.floorIndex;
  const yM = targetElevationM !== null && Number.isFinite(Number(targetElevationM))
    ? Number(targetElevationM)
    : b.ceilingElevationM(fi);
  const nextPos = [last.pos[0], yM, last.pos[2]];
  const sid = defaultSheetForFloor(mechx, fi);
  return commitRoutingPoint(session, mechx, {
    worldPosM: nextPos,
    snapTarget: null,
    floorIndex: fi,
    sheetId: sid,
    building: b,
    calibrations,
  });
}

/**
 * Move an existing node in 3D: updates calibrated sheet (x, y) AND node.z_offset_m.
 */
export function moveNodeInMechx(mechx, nodeId, newWorldPosM, building = null, calibrations = null) {
  const next = cloneMechx(mechx);
  const b = building || buildBuildingLevels(next.project || {});
  const cals = calibrations || resolveCalibrations(next);
  const nodes = next.network?.nodes || [];
  const idx = nodes.findIndex((n) => n.id === nodeId);
  if (idx < 0) return next;
  const node = { ...nodes[idx] };
  const sid = nodeSheetId(node);
  const { x, y } = worldPosToSheetPx(newWorldPosM, sid, cals);
  node.x = Number(x.toFixed(3));
  node.y = Number(y.toFixed(3));

  const baseElev = mepNodeBaseElevationM(node, b);
  const zOffset = Number((newWorldPosM[1] - baseElev).toFixed(4));
  if (Math.abs(zOffset) > 1e-4) {
    node.z_offset_m = zOffset;
    delete node.zOffsetM;
  } else {
    delete node.z_offset_m;
    delete node.zOffsetM;
  }
  nodes[idx] = node;
  return next;
}

/**
 * Delete selected nodes (and their incident edges) or edges from mechx.
 */
export function deleteElementsInMechx(mechx, { nodeIds = [], edgeIds = [] } = {}) {
  const next = cloneMechx(mechx);
  const delNodes = new Set(nodeIds);
  const delEdges = new Set(edgeIds);
  next.network = next.network || { nodes: [], edges: [] };
  next.network.nodes = (next.network.nodes || []).filter((n) => !delNodes.has(n.id));
  next.network.edges = (next.network.edges || []).filter((e) => {
    if (delEdges.has(e.id)) return false;
    const fromId = e.from ?? e.from_id ?? e.fromId;
    const toId = e.to ?? e.to_id ?? e.toId;
    return !delNodes.has(fromId) && !delNodes.has(toId);
  });
  return next;
}
