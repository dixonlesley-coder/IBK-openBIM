// Node unit test suite for Milestone 4 Frontend 3D MEP Authoring & BIM math:
//   - frontend/src/lib/scene3dMep.js
//   - frontend/src/suites/mep/editor3d/workPlane3d.js
//   - frontend/src/suites/mep/editor3d/routing3d.js
//   - frontend/src/suites/mep/editor3d/sectionBox3d.js
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import * as THREE from "../frontend/node_modules/three/build/three.module.js";
import {
  ALL_SERVICES,
  SERVICE_COLORS,
  buildBuildingLevels,
  buildMepSceneData,
  buildMepThreeGroup,
  displayedNodeElevationM,
  disposeThreeObject,
  ductDimensionsM,
  mepNodeElevationM,
  mepNodeWorldPosM,
  pipeOuterDiameterM,
  pressureHeatmapColor,
  velocityVerdictColor,
} from "../frontend/src/lib/scene3dMep.js";
import {
  intersectHorizontalPlane,
  resolveWorkPlaneY,
  snapPointToGrid,
} from "../frontend/src/suites/mep/editor3d/workPlane3d.js";
import {
  applyAxisLock3D,
  commitRoutingPoint,
  createRoutingSession,
  deleteElementsInMechx,
  findMagneticSnap3D,
  insertVerticalRiserStep,
  moveNodeInMechx,
  setRoutingAxisLock,
  updateRoutingHover,
} from "../frontend/src/suites/mep/editor3d/routing3d.js";
import {
  createSectionBox,
  filterStoreyVisibility,
  isPointInsideSectionBox,
  sectionBoxToThreePlanes,
  updateSectionBoxFace,
} from "../frontend/src/suites/mep/editor3d/sectionBox3d.js";

let passed = 0;
const ok = (cond, msg) => {
  assert.ok(cond, msg);
  passed++;
};
const near = (a, b, msg, tol = 1e-4) => {
  assert.ok(Math.abs(a - b) <= tol, `${msg}: expected ${a} ≈ ${b}`);
  passed++;
};
const test = (name, fn) => {
  try {
    fn();
  } catch (err) {
    console.error(`✗ ${name}`);
    throw err;
  }
};

const houseMechx = JSON.parse(
  readFileSync(new URL("../backend/tests/fixtures/isystem_oracles/house.mechx.json", import.meta.url), "utf8")
);
const houseOracle = JSON.parse(
  readFileSync(new URL("../backend/tests/fixtures/isystem_oracles/house.oracle.json", import.meta.url), "utf8")
);
const officeMechx = JSON.parse(
  readFileSync(new URL("../backend/tests/fixtures/isystem_oracles/office.mechx.json", import.meta.url), "utf8")
);
const officeOracle = JSON.parse(
  readFileSync(new URL("../backend/tests/fixtures/isystem_oracles/office.oracle.json", import.meta.url), "utf8")
);

test("1. BuildingLevels (including basement ground_index) & house.oracle node elevation parity", () => {
  const bBasement = buildBuildingLevels({
    floors: [
      { name: "Basement", height_m: 3.0 },
      { name: "Ground", height_m: 4.0 },
      { name: "Level 2", height_m: 3.5 },
    ],
    ground_index: 1,
  });
  near(bBasement.floorElevationM(0), -3.0, "basement floor at -3.0 m");
  near(bBasement.floorElevationM(1), 0.0, "ground floor at 0.0 m");
  near(bBasement.floorElevationM(2), 4.0, "level 2 at 4.0 m");
  near(bBasement.ceilingElevationM(1), 3.7, "ground ceiling datum at 3.7 m");
  near(bBasement.roofElevationM(), 7.5, "roof elevation at 7.5 m");

  const bHouse = buildBuildingLevels(houseMechx.project);
  const edges = houseMechx.network.edges;
  for (const node of houseMechx.network.nodes) {
    const expected = houseOracle.node_elevations_m[node.id]?.displayed_m;
    if (expected !== undefined) {
      const actual = displayedNodeElevationM(node, bHouse, bHouse.mounting, edges);
      near(actual, expected, `house node ${node.id} displayed elevation`);
    }
  }
});

test("2. z_offset_m vertical shift & calibrated world position", () => {
  const bHouse = buildBuildingLevels(houseMechx.project);
  const a0 = houseMechx.network.nodes.find((n) => n.id === "A0");
  const posBase = mepNodeWorldPosM(a0, houseMechx, null, bHouse, houseMechx.network.edges);
  near(posBase.x, 650 * 0.02, "A0 x_m");
  near(posBase.y, 3.2, "A0 y_up_m");
  near(posBase.z, 350 * 0.02, "A0 z_m");

  const ducked = { ...a0, z_offset_m: -0.45 };
  near(mepNodeElevationM(ducked, bHouse), 3.2 - 0.45, "z_offset_m -0.45 lowers elevation");

  const movedMechx = moveNodeInMechx(houseMechx, "A0", [14.0, 2.75, 8.0], bHouse);
  const movedNode = movedMechx.network.nodes.find((n) => n.id === "A0");
  near(movedNode.x, 700, "moved X sheet px (14.0m / 0.02)");
  near(movedNode.y, 400, "moved Y sheet px (8.0m / 0.02)");
  near(movedNode.z_offset_m, -0.45, "moved z_offset_m saved accurately");
});

test("3. Pipe OD, rectangular & round duct dimensions, and Three.js mesh generation", () => {
  ok(pipeOuterDiameterM(50) > 0.05 && pipeOuterDiameterM(50) < 0.07, "DN50 OD in realistic meter band");
  const rect = ductDimensionsM({ width_mm: 500, height_mm: 300 }, {});
  ok(rect.shape === "rectangular" && Math.abs(rect.widthM - 0.5) < 1e-6 && Math.abs(rect.heightM - 0.3) < 1e-6, "rect duct dims");
  const rnd = ductDimensionsM({ diameter_mm: 450 }, {});
  ok(rnd.shape === "round" && Math.abs(rnd.diameterM - 0.45) < 1e-6, "round duct dims");

  // Add a rectangular duct edge and a clash to office scene to test all geometry types
  const customOffice = JSON.parse(JSON.stringify(officeMechx));
  customOffice.network.edges.push({
    id: "e_rect_test",
    from: "FCU1",
    to: "SD1",
    service: "duct",
    kind: "run",
  });
  const customSolve = {
    ...officeOracle,
    edge_sizing: {
      ...officeOracle.edge_sizing,
      e_rect_test: { service: "duct", kind: "run", width_mm: 600, height_mm: 350, velocity_mps: 8.2, flow_lps: 1200 },
    },
  };
  const clashes = [
    {
      id: "c1",
      kind: "clash-mep-structure",
      severity: "critical",
      x_m: 10.0,
      y_m: 6.0,
      z_m: 3.7,
      overlap_mm: 45,
      element_ids: ["e_cw_P1_R0"],
      node_ids: ["P1"],
      edge_ids: ["e_cw_P1_R0"],
      floor_index: 0,
      message: "Pipe hits beam",
    },
  ];

  const sceneData = buildMepSceneData({
    mechx: customOffice,
    solveResult: customSolve,
    clashes,
    colorMode: "service",
  });
  ok(sceneData.nodes.length === customOffice.network.nodes.length, "all office nodes built");
  ok(sceneData.edges.length === customOffice.network.edges.length, "all office edges built");
  ok(sceneData.rooms.length >= 1, "HVAC RoomArea built");
  ok(sceneData.equipment.some((e) => e.category === "panel"), "electrical panels built");
  ok(sceneData.clashes.length === 1 && sceneData.clashes[0].pos[1] === 3.7, "clash mapped to Three.js Y-up (x, z_m, y)");

  const threeGroup = buildMepThreeGroup(sceneData);
  const pipesGrp = threeGroup.getObjectByName("mepPipes");
  const eqGrp = threeGroup.getObjectByName("mepEquipment");
  const clashesGrp = threeGroup.getObjectByName("mepClashes");
  const roomsGrp = threeGroup.getObjectByName("mepRooms");
  ok(pipesGrp.children.length === sceneData.edges.length, "Three.js pipe/duct meshes match edge count");
  ok(eqGrp.children.length === sceneData.equipment.length, "Three.js equipment meshes match equipment count");
  ok(clashesGrp.children.length === 1, "Three.js clash sphere added");
  ok(roomsGrp.children.length >= 1, "Three.js HVAC room volume added");

  disposeThreeObject(threeGroup);
});

test("4. 4 Visualization Color Modes (service, pressure, velocity, issues)", () => {
  ok(ALL_SERVICES.length === 10, "10 standard MEP services");
  for (const s of ALL_SERVICES) ok(typeof SERVICE_COLORS[s] === "string" && SERVICE_COLORS[s].startsWith("#"), `color for ${s}`);

  const lowP = pressureHeatmapColor(80, 200);
  const highP = pressureHeatmapColor(320, 200);
  ok(lowP !== highP, "pressure heatmap differentiates below-target vs compliant");
  const rLow = parseInt(lowP.slice(1, 3), 16);
  const bLow = parseInt(lowP.slice(5, 7), 16);
  ok(rLow > bLow, "below-target residual pressure is warm/red");

  ok(velocityVerdictColor(8.5, "duct") === "#dc2626", "high duct velocity is red");
  ok(velocityVerdictColor(1.5, "duct") === "#2563eb", "low duct velocity is blue");
  ok(velocityVerdictColor(4.5, "duct") === "#16a34a", "ok duct velocity is green");

  const issueScene = buildMepSceneData({
    mechx: houseMechx,
    solveResult: houseOracle,
    clashes: [{ id: "cl1", kind: "clash-mep-mep", three_point_m: [9, 3.2, 7], edge_ids: ["e_cw_A0_B0"], node_ids: ["A0"] }],
    colorMode: "issues",
  });
  const clashEdge = issueScene.edges.find((e) => e.id === "e_cw_A0_B0");
  const okEdge = issueScene.edges.find((e) => e.id === "e_rw_RW0_RWOUT");
  ok(clashEdge.hasClash && !clashEdge.dimmed && clashEdge.color === "#ef4444", "clash edge highlighted");
  ok(okEdge.dimmed, "compliant edge dimmed in issues mode");
});

test("5. Work Plane datum resolution, ray-plane intersection & grid snapping", () => {
  const b = buildBuildingLevels(houseMechx.project);
  near(resolveWorkPlaneY({ mode: "ffl", floorIndex: 1, building: b }), 3.5, "L2 FFL = 3.5 m");
  near(resolveWorkPlaneY({ mode: "ceiling", floorIndex: 1, building: b }), 6.7, "L2 ceiling = 6.7 m");
  near(resolveWorkPlaneY({ mode: "fixture", floorIndex: 0, building: b }), 1.1, "L1 fixture = 1.1 m");
  near(resolveWorkPlaneY({ mode: "custom", customElevationM: 4.25, building: b }), 4.25, "custom Z = 4.25 m");

  const hit = intersectHorizontalPlane([0, 10, 0], [0.5, -1, 0.25], 3.2);
  ok(hit !== null, "downward ray hits plane");
  near(hit[0], 3.4, "ray hit X");
  near(hit[1], 3.2, "ray hit Y = planeY");
  near(hit[2], 1.7, "ray hit Z");

  ok(intersectHorizontalPlane([0, 1, 0], [1, 0, 0], 3.2) === null, "parallel ray returns null");
  ok(intersectHorizontalPlane([0, 1, 0], [0, -1, 0], 3.2) === null, "ray pointing away returns null");

  const snapped = snapPointToGrid([3.42, 3.2, 1.63], 0.25, true);
  near(snapped[0], 3.5, "grid snap X");
  near(snapped[1], 3.2, "grid snap preserves Y");
  near(snapped[2], 1.75, "grid snap Z");
});

test("6. 3D Axis-locked routing, magnetic snapping, auto-tee split & vertical riser", () => {
  const sceneData = buildMepSceneData({ mechx: houseMechx, solveResult: houseOracle });
  const a0 = sceneData.nodes.find((n) => n.id === "A0");
  const b0 = sceneData.nodes.find((n) => n.id === "B0");

  // Axis locks
  const lockX = applyAxisLock3D([5, 3.2, 7], [9.4, 4.1, 11.2], "X");
  assert.deepEqual(lockX, [9.4, 3.2, 7]);
  passed++;
  const lockY = applyAxisLock3D([5, 3.2, 7], [9.4, 4.1, 11.2], "Y");
  assert.deepEqual(lockY, [5, 3.2, 11.2]);
  passed++;
  const lockZ = applyAxisLock3D([5, 3.2, 7], [9.4, 6.7, 11.2], "Z");
  assert.deepEqual(lockZ, [5, 6.7, 7]);
  passed++;

  // Magnetic snap to node center
  const snapNode = findMagneticSnap3D([a0.pos[0] + 0.12, a0.pos[1], a0.pos[2] - 0.1], {
    nodes: sceneData.nodes,
    edges: sceneData.edges,
  });
  ok(snapNode?.type === "node" && snapNode.nodeId === "A0", "snaps magnetically to A0 center");

  // Magnetic snap to pipe centerline (midpoint of e_cw_A0_B0)
  const midAB = [
    (a0.pos[0] + b0.pos[0]) / 2,
    (a0.pos[1] + b0.pos[1]) / 2 + 0.08,
    (a0.pos[2] + b0.pos[2]) / 2,
  ];
  const snapEdge = findMagneticSnap3D(midAB, {
    nodes: sceneData.nodes,
    edges: sceneData.edges,
  });
  ok(snapEdge?.type === "edge" && snapEdge.edgeId === "e_cw_A0_B0", "snaps magnetically to pipe centerline");

  // Routing session: start on pipe centerline (auto-tee split!), draw X-locked segment, then vertical riser to floor 1
  let session = createRoutingSession("coldWater");
  session = setRoutingAxisLock(session, "X");
  session = updateRoutingHover(session, midAB, { nodes: sceneData.nodes, edges: sceneData.edges });
  ok(session.snapTarget?.type === "edge", "hover detects auto-tee target");

  const c1 = commitRoutingPoint(session, houseMechx, { floorIndex: 0, sheetId: "s_L1" });
  ok(c1.splitEdgeId === "e_cw_A0_B0", "first click auto-split e_cw_A0_B0");
  ok(c1.mechx.network.edges.length === houseMechx.network.edges.length + 1, "edge count +1 from split");
  const teeNode = c1.mechx.network.nodes.find((n) => n.id === c1.createdNodeId);
  ok(teeNode?.fittingType === "tee", "inserted node is tagged as tee");

  const c2 = commitRoutingPoint(c1.session, c1.mechx, {
    worldPosM: [midAB[0] + 2.0, midAB[1], midAB[2]],
    snapTarget: null,
    floorIndex: 0,
    sheetId: "s_L1",
  });
  ok(Boolean(c2.createdEdgeId), "second click created horizontal run edge");
  const runEdge = c2.mechx.network.edges.find((e) => e.id === c2.createdEdgeId);
  ok(runEdge.kind === "run", "horizontal segment classified as run");

  const c3 = insertVerticalRiserStep(c2.session, c2.mechx, { targetFloorIndex: 1 });
  const riserEdge = c3.mechx.network.edges.find((e) => e.id === c3.createdEdgeId);
  ok(riserEdge?.kind === "riser", "floor transition automatically classified as riser");

  const cleaned = deleteElementsInMechx(c3.mechx, { nodeIds: [c3.createdNodeId] });
  ok(!cleaned.network.edges.some((e) => e.id === c3.createdEdgeId), "deleting node removes incident edges");
});

test("7. Section Box 6-plane THREE.Plane clipping & storey visibility filtering", () => {
  let box = createSectionBox({ min: [0, 0, 0], max: [10, 8, 10] });
  box = { ...box, enabled: true };
  box = updateSectionBoxFace(box, 0, "min", 2.0);
  box = updateSectionBoxFace(box, 1, "max", 5.0);
  const planes = sectionBoxToThreePlanes(box);
  assert.equal(planes.length, 6);
  passed++;

  const inside = new THREE.Vector3(4, 3, 5);
  const outsideX = new THREE.Vector3(1.5, 3, 5);
  const outsideY = new THREE.Vector3(4, 6.2, 5);
  ok(planes.every((p) => p.distanceToPoint(inside) >= 0), "inside point passes all 6 THREE.Plane checks");
  ok(!planes.every((p) => p.distanceToPoint(outsideX) >= 0), "point outside Xmin clipped");
  ok(!planes.every((p) => p.distanceToPoint(outsideY) >= 0), "point outside Ymax clipped");
  ok(isPointInsideSectionBox(box, [4, 3, 5]) && !isPointInsideSectionBox(box, [1.5, 3, 5]), "box bounds helper agrees");

  const grp = new THREE.Group();
  const m0 = new THREE.Mesh();
  m0.userData.floorIndex = 0;
  const m1 = new THREE.Mesh();
  m1.userData.floorIndex = 1;
  grp.add(m0, m1);
  filterStoreyVisibility(grp, new Set([1]));
  ok(!m0.visible && m1.visible, "storey visibility filter hides floor 0 and keeps floor 1");
});

console.log(`test_scene3d_mep: ${passed} assertions passed`);
