// Node unit test suite for 3D BIM scene geometry & coordinate parity:
//   - frontend/src/lib/scene3dBim.js
//   - Y-up SI meter coordinate parity with frontend/src/lib/scene3dMep.js
import assert from "node:assert/strict";
import * as THREE from "../frontend/node_modules/three/build/three.module.js";
import {
  BIM_COLORS,
  BIM_COLOR_MODES,
  BIM_DISCIPLINES,
  BIM_STATUS_COLORS,
  buildBimSceneData,
  buildBimThreeGroup,
  computeBimElementDragPatch,
  getBimColorLegend,
  resolveBimLevels,
  storeyColorForIndex,
} from "../frontend/src/lib/scene3dBim.js";
import {
  buildBuildingLevels,
  disposeThreeObject,
  mepNodeWorldPosM,
} from "../frontend/src/lib/scene3dMep.js";

let passed = 0;
const ok = (cond, msg) => {
  assert.ok(cond, msg);
  passed++;
};
const near = (a, b, msg, tol = 1e-3) => {
  assert.ok(Math.abs(a - b) <= tol, `${msg}: expected ${a} ≈ ${b} (tol ${tol})`);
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

function worldBoxOf(obj) {
  obj.updateMatrixWorld(true);
  return new THREE.Box3().setFromObject(obj);
}

const sampleBimModel = {
  schema: "ibk.bim_model.v1",
  project_id: "proj_test_bim",
  rev: 3,
  ground_index: 1,
  manual_locked: false,
  levels: [
    { index: 0, name: "Basement", elevation_m: -3.0, height_m: 3.0, ceiling_height_m: 2.6, source: "section", manual_edit: false },
    { index: 1, name: "Ground Floor", elevation_m: 0.0, height_m: 4.0, ceiling_height_m: 3.2, source: "section", manual_edit: false },
    { index: 2, name: "Level 2", elevation_m: 4.0, height_m: 3.5, ceiling_height_m: 2.9, source: "section", manual_edit: false },
  ],
  grids: [
    { id: "g_A", label: "A", axis: "x", coord_m: 0.0, min_m: -1.0, max_m: 12.0 },
    { id: "g_B", label: "B", axis: "x", coord_m: 6.0, min_m: -1.0, max_m: 12.0 },
    { id: "g_1", label: "1", axis: "y", coord_m: 0.0, min_m: -1.0, max_m: 10.0 },
    { id: "g_2", label: "2", axis: "y", coord_m: 8.0, min_m: -1.0, max_m: 10.0 },
  ],
  sheet_alignments: {
    s_gf: { sheet_id: "s_gf", floor_index: 1, floor_name: "Ground Floor", method: "grid_vector", matched_grids: ["A", "B", "1", "2"] },
  },
  elements: [
    {
      id: "wall_south",
      kind: "wall",
      discipline: "architectural",
      name: "South Exterior Wall",
      tag: "W1",
      floor_index: 1,
      x1_m: 0.0,
      y1_m: 2.0,
      x2_m: 8.0,
      y2_m: 2.0,
      thickness_m: 0.2,
      height_m: 3.6,
      z_offset_m: 0.0,
      material: "brick",
      room: "Lobby",
      adjacent_rooms: ["Lobby", "Corridor"],
      room_finishes: [{ material_name: "Plaster White", color_hex: "#ebe7df" }],
      openings: [
        { id: "d1", kind: "door", offset_m: 1.0, width_m: 0.9, height_m: 2.1, sill_m: 0.0, tag: "D1" },
        { id: "w1", kind: "window", offset_m: 4.0, width_m: 1.6, height_m: 1.2, sill_m: 1.0, tag: "WIN1" },
      ],
      source: "takeoff",
      source_sheet: "s_gf",
      manual_edit: false,
      reviewed: true,
    },
    {
      id: "wall_diag_proposal",
      kind: "wall",
      discipline: "architectural",
      name: "Diagonal Partition",
      tag: "W2",
      floor_index: 2,
      x1_m: 1.0,
      y1_m: 1.0,
      x2_m: 4.0,
      y2_m: 5.0,
      thickness_m: 0.15,
      height_m: 3.0,
      z_offset_m: 0.0,
      openings: [],
      source: "plan_model",
      source_sheet: "s_l2",
      manual_edit: false,
      reviewed: false,
    },
    {
      id: "col_K1",
      kind: "column",
      discipline: "structural",
      name: "Column K1",
      code: "K1",
      floor_index: 1,
      x_m: 6.0,
      y_m: 8.0,
      width_m: 0.4,
      depth_m: 0.5,
      height_m: 4.0,
      z_offset_m: 0.0,
      rotation_deg: 0,
      concrete_grade: "K-300",
      rebar_code: "K1",
      source: "rebar_grid",
      reviewed: true,
    },
    {
      id: "beam_B1",
      kind: "beam",
      discipline: "structural",
      name: "Main Beam B1",
      code: "B1",
      floor_index: 1,
      x1_m: 0.0,
      y1_m: 8.0,
      x2_m: 6.0,
      y2_m: 8.0,
      width_m: 0.3,
      depth_m: 0.6,
      z_offset_m: 3.4, // floor_height(4.0) - depth(0.6) -> spans Y [3.4, 4.0]
      concrete_grade: "K-300",
      rebar_code: "B1",
      source: "rebar_grid",
      reviewed: true,
    },
    {
      id: "beam_diag_default_z",
      kind: "beam",
      discipline: "structural",
      name: "Diagonal Beam B2",
      code: "B2",
      floor_index: 2,
      x1_m: 0.0,
      y1_m: 0.0,
      x2_m: 3.0,
      y2_m: 4.0,
      width_m: 0.25,
      depth_m: 0.5,
      // omit z_offset_m to verify default floor_height_m - depth_m = 3.5 - 0.5 = 3.0 -> Y [7.0, 7.5]
      concrete_grade: "K-300",
      rebar_code: "B2",
      reviewed: false,
    },
    {
      id: "tie_TB1",
      kind: "tie_beam",
      discipline: "structural",
      name: "Tie Beam TB1",
      code: "TB1",
      floor_index: 1,
      x1_m: 0.0,
      y1_m: 0.0,
      x2_m: 0.0,
      y2_m: 8.0,
      width_m: 0.25,
      depth_m: 0.4,
      z_offset_m: -0.4, // sits below ground 0.0 -> Y [-0.4, 0.0]
      concrete_grade: "K-250",
      rebar_code: "TB1",
      reviewed: true,
    },
    {
      id: "foot_PC1",
      kind: "footing",
      discipline: "structural",
      name: "Pile Cap PC1",
      code: "PC1",
      floor_index: 0,
      x_m: 6.0,
      y_m: 8.0,
      width_m: 1.6,
      length_m: 2.0,
      depth_m: 0.6,
      z_offset_m: -0.6, // basement elev -3.0 + (-0.6) -> Y [-3.6, -3.0]
      concrete_grade: "K-350",
      rebar_code: "PC1",
      reviewed: true,
    },
    {
      id: "slab_PL1",
      kind: "slab",
      discipline: "structural",
      name: "L2 Structural Slab",
      code: "PL1",
      floor_index: 2,
      polygon_m: [
        [0.0, 0.0],
        [6.0, 0.0],
        [6.0, 8.0],
        [2.0, 8.0],
        [2.0, 3.0],
        [0.0, 3.0],
      ],
      thickness_m: 0.15,
      z_offset_m: -0.15, // level 2 elev 4.0 + (-0.15) -> Y [3.85, 4.0]
      concrete_grade: "K-300",
      rebar_code: "PL1",
      reviewed: true,
    },
  ],
};

test("1. Levels resolution & exact Y-up SI meter coordinate parity with scene3dMep.js", () => {
  ok(BIM_DISCIPLINES.includes("architectural") && BIM_DISCIPLINES.includes("structural") && BIM_DISCIPLINES.includes("mep"), "3 BIM disciplines declared");

  const bimLevels = resolveBimLevels(sampleBimModel);
  const mepBuilding = buildBuildingLevels({
    floors: [
      { name: "Basement", height_m: 3.0 },
      { name: "Ground Floor", height_m: 4.0 },
      { name: "Level 2", height_m: 3.5 },
    ],
    ground_index: 1,
  });

  for (const fi of [0, 1, 2]) {
    near(bimLevels.floorElevationM(fi), mepBuilding.floorElevationM(fi), `floor ${fi} elevation parity with scene3dMep`);
    near(bimLevels.floorHeightM(fi), mepBuilding.floorHeightM(fi), `floor ${fi} height parity with scene3dMep`);
  }
  near(bimLevels.roofElevationM(), mepBuilding.roofElevationM(), "roof elevation parity with scene3dMep");

  // Also test inferred elevations when elevation_m is omitted/null
  const inferred = resolveBimLevels({
    ground_index: 1,
    levels: [
      { index: 0, name: "B1", elevation_m: null, height_m: 3.2 },
      { index: 1, name: "GF", elevation_m: null, height_m: 4.0 },
      { index: 2, name: "L2", elevation_m: null, height_m: 3.5 },
    ],
  });
  near(inferred.floorElevationM(0), -3.2, "inferred basement elevation");
  near(inferred.floorElevationM(1), 0.0, "inferred ground elevation");
  near(inferred.floorElevationM(2), 4.0, "inferred level 2 elevation");

  // Coordinate parity: column at (x_m=6, y_m=8) on floor 1 vs MEP node at x=300px, y=400px with mpp=0.02 -> (6m, y, 8m)
  const mepPos = mepNodeWorldPosM(
    { id: "N1", x: 300, y: 400, floor: 1, sheetId: "s_gf", role: "fixture", mountHeight_m: 0 },
    { project: { floors: sampleBimModel.levels, ground_index: 1, calibrations: { s_gf: 0.02 } } },
    null,
    mepBuilding,
    []
  );
  const sceneData = buildBimSceneData(sampleBimModel);
  const col = sceneData.byId.get("col_K1");
  near(col.center[0], mepPos.x, "BIM column X matches MEP world +X");
  near(col.y0, mepPos.y, "BIM column base Y matches MEP world +Y");
  near(col.center[2], mepPos.z, "BIM column Z matches MEP world +Z");
});

test("2. Wall cutouts (real door notch & window hole), door frames/leaves, and semi-transparent window glazing", () => {
  const root = buildBimThreeGroup(sampleBimModel);
  root.updateMatrixWorld(true);

  const archGrp = root.getObjectByName("bimArchitectural");
  ok(Boolean(archGrp), "bimArchitectural group exists");

  const wallGrp = root.getObjectByName("bimWall_wall_south");
  ok(Boolean(wallGrp), "wall_south group exists");

  const wallBox = worldBoxOf(wallGrp);
  near(wallBox.min.x, 0.0, "wall_south min X");
  near(wallBox.max.x, 8.0, "wall_south max X");
  near(wallBox.min.y, 0.0, "wall_south min Y");
  near(wallBox.max.y, 3.6, "wall_south max Y");
  near(wallBox.min.z, 2.0 - 0.11, "wall_south min Z (with frame depth)", 0.02);
  near(wallBox.max.z, 2.0 + 0.11, "wall_south max Z (with frame depth)", 0.02);

  let wallBody = null;
  let doorLeaves = 0;
  let doorFrames = 0;
  let windowFrames = 0;
  let windowGlass = null;
  wallGrp.traverse((o) => {
    if (!o.isMesh) return;
    ok(o.geometry.attributes.position.count > 0, `wall submesh ${o.userData.subPart} has non-empty geometry`);
    if (o.userData.subPart === "wallBody") wallBody = o;
    if (o.userData.subPart === "doorLeaf") doorLeaves++;
    if (o.userData.subPart === "doorFrame") doorFrames++;
    if (o.userData.subPart === "windowFrame") windowFrames++;
    if (o.userData.subPart === "windowGlass") windowGlass = o;
  });

  ok(Boolean(wallBody), "wallBody mesh created");
  ok(doorLeaves === 1, "door leaf created");
  ok(doorFrames === 3, "door frame jambs + header created");
  ok(windowFrames === 4, "window sill + head + mullions created");
  ok(Boolean(windowGlass), "window glazing pane created");
  ok(windowGlass.material.transparent === true && windowGlass.material.opacity > 0 && windowGlass.material.opacity <= 0.45, "window glazing is semi-transparent");

  // Raycast directly against wallBody (ignoring door leaf & glass) to PROVE genuine cutout holes!
  const rc = new THREE.Raycaster();
  // Door center is at u = 1.45, v = 1.0 -> world (1.45, 1.0, 2.0)
  rc.set(new THREE.Vector3(1.45, 1.0, 0.0), new THREE.Vector3(0, 0, 1));
  ok(rc.intersectObject(wallBody, false).length === 0, "ray passes cleanly through door cutout in wallBody");

  // Window center is at u = 4.8, v = 1.6 -> world (4.8, 1.6, 2.0)
  rc.set(new THREE.Vector3(4.8, 1.6, 0.0), new THREE.Vector3(0, 0, 1));
  ok(rc.intersectObject(wallBody, false).length === 0, "ray passes cleanly through window hole in wallBody");

  // Solid wall below window sill (u = 4.8, v = 0.5) & above door header (u = 1.45, v = 2.8) MUST hit wallBody
  rc.set(new THREE.Vector3(4.8, 0.5, 0.0), new THREE.Vector3(0, 0, 1));
  ok(rc.intersectObject(wallBody, false).length > 0, "ray hits solid wall below window sill");
  rc.set(new THREE.Vector3(1.45, 2.8, 0.0), new THREE.Vector3(0, 0, 1));
  ok(rc.intersectObject(wallBody, false).length > 0, "ray hits solid wall above door lintel");

  // Diagonal wall on Level 2 (elev 4.0) from (1,1) to (4,5)
  const diagWall = root.getObjectByName("bimWall_wall_diag_proposal");
  ok(Boolean(diagWall), "diagonal wall created");
  const diagBox = worldBoxOf(diagWall);
  near(diagBox.min.y, 4.0, "diagonal wall min Y = Level 2 elev");
  near(diagBox.max.y, 7.0, "diagonal wall max Y = 4.0 + 3.0");
  ok(diagBox.min.x <= 1.0 && diagBox.max.x >= 4.0, "diagonal wall X covers [1..4]");
  ok(diagBox.min.z <= 1.0 && diagBox.max.z >= 5.0, "diagonal wall Z covers [1..5]");

  disposeThreeObject(root);
});

test("3. Structural column, beam, tie_beam, footing, and non-mirrored polygon slab world geometry", () => {
  const root = buildBimThreeGroup(sampleBimModel);
  root.updateMatrixWorld(true);

  const structGrp = root.getObjectByName("bimStructural");
  ok(Boolean(structGrp), "bimStructural group exists");

  // Column K1: center (6, 2, 8), size (0.4, 4.0, 0.5)
  const col = root.getObjectByName("bimColumn_col_K1");
  ok(Boolean(col) && col.geometry.attributes.position.count > 0, "column mesh non-empty");
  const colBox = worldBoxOf(col);
  near(colBox.min.x, 5.8, "col min X");
  near(colBox.max.x, 6.2, "col max X");
  near(colBox.min.y, 0.0, "col min Y");
  near(colBox.max.y, 4.0, "col max Y");
  near(colBox.min.z, 7.75, "col min Z");
  near(colBox.max.z, 8.25, "col max Z");

  // Beam B1: (0,8)->(6,8), width 0.3, depth 0.6, Y [3.4, 4.0]
  const b1 = root.getObjectByName("bimBeam_beam_B1");
  ok(Boolean(b1) && b1.geometry.attributes.position.count > 0, "beam B1 non-empty");
  const b1Box = worldBoxOf(b1);
  near(b1Box.min.x, 0.0, "beam B1 min X");
  near(b1Box.max.x, 6.0, "beam B1 max X");
  near(b1Box.min.y, 3.4, "beam B1 min Y");
  near(b1Box.max.y, 4.0, "beam B1 max Y");
  near(b1Box.min.z, 7.85, "beam B1 min Z");
  near(b1Box.max.z, 8.15, "beam B1 max Z");

  // Diagonal Beam B2 on Level 2 (elev 4.0, floorH 3.5, depth 0.5 -> default z_offset 3.0 -> Y [7.0, 7.5])
  const b2 = root.getObjectByName("bimBeam_beam_diag_default_z");
  ok(Boolean(b2), "diagonal beam B2 created");
  const b2Box = worldBoxOf(b2);
  near(b2Box.min.y, 7.0, "beam B2 default z_offset bottom Y");
  near(b2Box.max.y, 7.5, "beam B2 default z_offset top Y");
  ok(b2Box.min.x < 0.0 && b2Box.max.x > 3.0, "diagonal beam B2 spans X [0..3]");
  ok(b2Box.min.z < 0.0 && b2Box.max.z > 4.0, "diagonal beam B2 spans Z [0..4]");

  // Tie Beam TB1: (0,0)->(0,8), width 0.25, depth 0.4, Y [-0.4, 0.0]
  const tb1 = root.getObjectByName("bimBeam_tie_TB1");
  ok(Boolean(tb1), "tie_beam TB1 created");
  const tb1Box = worldBoxOf(tb1);
  near(tb1Box.min.x, -0.125, "tie_beam TB1 min X");
  near(tb1Box.max.x, 0.125, "tie_beam TB1 max X");
  near(tb1Box.min.y, -0.4, "tie_beam TB1 min Y");
  near(tb1Box.max.y, 0.0, "tie_beam TB1 max Y");
  near(tb1Box.min.z, 0.0, "tie_beam TB1 min Z");
  near(tb1Box.max.z, 8.0, "tie_beam TB1 max Z");

  // Footing PC1 on Basement (elev -3.0, z_offset -0.6, depth 0.6 -> Y [-3.6, -3.0])
  const foot = root.getObjectByName("bimFooting_foot_PC1");
  ok(Boolean(foot) && foot.geometry.attributes.position.count > 0, "footing PC1 non-empty");
  const footBox = worldBoxOf(foot);
  near(footBox.min.x, 6.0 - 0.8, "footing min X");
  near(footBox.max.x, 6.0 + 0.8, "footing max X");
  near(footBox.min.y, -3.6, "footing min Y");
  near(footBox.max.y, -3.0, "footing max Y");
  near(footBox.min.z, 8.0 - 1.0, "footing min Z");
  near(footBox.max.z, 8.0 + 1.0, "footing max Z");

  // L-shaped Slab PL1 on Level 2 (elev 4.0, z_offset -0.15, thickness 0.15 -> Y [3.85, 4.0])
  // Verify exact non-mirrored Z: (1.0, 5.0) is in the cutout notch, while (4.0, 5.0) is solid slab!
  const slab = root.getObjectByName("bimSlab_slab_PL1");
  ok(Boolean(slab) && slab.geometry.attributes.position.count > 0, "slab PL1 non-empty");
  const slabBox = worldBoxOf(slab);
  near(slabBox.min.x, 0.0, "slab min X");
  near(slabBox.max.x, 6.0, "slab max X");
  near(slabBox.min.y, 3.85, "slab min Y");
  near(slabBox.max.y, 4.0, "slab max Y");
  near(slabBox.min.z, 0.0, "slab min Z");
  near(slabBox.max.z, 8.0, "slab max Z");

  const rc = new THREE.Raycaster();
  rc.set(new THREE.Vector3(4.0, 6.0, 5.0), new THREE.Vector3(0, -1, 0));
  ok(rc.intersectObject(slab, false).length > 0, "ray hits solid L-slab at (4, y, 5)");
  rc.set(new THREE.Vector3(1.0, 6.0, 5.0), new THREE.Vector3(0, -1, 0));
  ok(rc.intersectObject(slab, false).length === 0, "ray misses L-slab notch at (1, y, 5) — Z is NOT mirrored!");

  disposeThreeObject(root);
});

test("4. Structural grids, unreviewed translucent proposals, userData picking tags & filters", () => {
  const root = buildBimThreeGroup(sampleBimModel);
  root.updateMatrixWorld(true);

  const gridsGrp = root.getObjectByName("bimGrids");
  ok(Boolean(gridsGrp), "bimGrids group exists");
  const gridLines = gridsGrp.children.filter((c) => c.isLine);
  assert.equal(gridLines.length, 4, "4 grid lines rendered");
  passed++;
  const gridB = gridsGrp.getObjectByName("bimGrid_g_B");
  ok(Boolean(gridB), "grid B line exists");
  const gBPos = gridB.geometry.attributes.position;
  near(gBPos.getX(0), 6.0, "grid B x=6.0");
  near(gBPos.getZ(0), -1.0, "grid B start z=-1.0");
  near(gBPos.getZ(1), 12.0, "grid B end z=12.0");

  // Solid Shaded default: reviewed walls, slabs, AND unreviewed proposals are 100% solid opaque (depthWrite === true)
  const reviewedBeam = root.getObjectByName("bimBeam_beam_B1");
  const proposalBeam = root.getObjectByName("bimBeam_beam_diag_default_z");
  const southWallBody = root.getObjectByName("bimWall_wall_south").children.find((c) => c.userData?.subPart === "wallBody");
  const proposalWallBody = root.getObjectByName("bimWall_wall_diag_proposal").children.find((c) => c.userData?.subPart === "wallBody");
  const structSlab = root.getObjectByName("bimSlab_slab_PL1");
  for (const [label, mesh] of [
    ["reviewedBeam", reviewedBeam],
    ["proposalBeam", proposalBeam],
    ["southWallBody", southWallBody],
    ["proposalWallBody", proposalWallBody],
    ["structSlab", structSlab],
  ]) {
    ok(mesh.material.transparent === false, `${label} is opaque (transparent=false) in default shaded mode`);
    ok(mesh.material.depthWrite === true, `${label} has depthWrite=true in default shaded mode`);
    near(mesh.material.opacity, 1.0, `${label} has opacity=1.0 in default shaded mode`);
  }

  // Every pickable mesh has required userData contract
  let pickCount = 0;
  root.traverse((o) => {
    if (!o.isMesh || o.userData?.bimGrid) return;
    pickCount++;
    ok(o.userData.bimPick === true, `mesh ${o.name || o.userData.subPart} has bimPick=true`);
    ok(typeof o.userData.bimId === "string" && o.userData.bimId.length > 0, "has bimId");
    ok(typeof o.userData.kind === "string" && o.userData.kind.length > 0, "has kind");
    ok(o.userData.discipline === "architectural" || o.userData.discipline === "structural", "has discipline");
    ok(typeof o.userData.code === "string", "has code string");
    ok(Number.isInteger(o.userData.floorIndex), "has integer floorIndex");
  });
  ok(pickCount >= 12, `expected >= 12 pickable BIM meshes (including door/window parts), got ${pickCount}`);

  // Discipline + floor filter test
  const filtered = buildBimThreeGroup(sampleBimModel, {
    visibleFloors: new Set([1]),
    visibleDisciplines: new Set(["structural"]),
    showGrids: false,
  });
  const fArch = filtered.getObjectByName("bimArchitectural");
  const fStruct = filtered.getObjectByName("bimStructural");
  const fGrids = filtered.getObjectByName("bimGrids");
  assert.equal(fArch.children.length, 0, "architectural hidden when filtered out");
  assert.equal(fStruct.children.length, 3, "floor 1 structural has K1, B1, TB1");
  assert.equal(fGrids.children.length, 0, "grids hidden when showGrids=false");
  passed += 3;

  disposeThreeObject(root);
  disposeThreeObject(filtered);
});

test("5. TransformControls drag patch calculation for all 6 BIM element kinds", () => {
  const sceneData = buildBimSceneData(sampleBimModel);
  const delta = [1.25, -0.35, 0.5];

  const colPatch = computeBimElementDragPatch(sceneData.byId.get("col_K1"), delta);
  near(colPatch.x_m, 7.25, "dragged column x_m");
  near(colPatch.y_m, 8.5, "dragged column y_m");
  near(colPatch.z_offset_m, -0.35, "dragged column z_offset_m");
  ok(colPatch.manual_edit === true, "drag marks manual_edit");

  const beamPatch = computeBimElementDragPatch(sceneData.byId.get("beam_diag_default_z"), delta);
  near(beamPatch.x1_m, 1.25, "dragged beam x1_m");
  near(beamPatch.y1_m, 0.5, "dragged beam y1_m");
  near(beamPatch.x2_m, 4.25, "dragged beam x2_m");
  near(beamPatch.y2_m, 4.5, "dragged beam y2_m");
  near(beamPatch.z_offset_m, 3.0 - 0.35, "dragged beam preserves default z_offset_m + dy");

  const slabPatch = computeBimElementDragPatch(sceneData.byId.get("slab_PL1"), delta);
  near(slabPatch.polygon_m[0][0], 1.25, "dragged slab vertex 0 X");
  near(slabPatch.polygon_m[0][1], 0.5, "dragged slab vertex 0 Y");
  near(slabPatch.z_offset_m, -0.5, "dragged slab z_offset_m");

  const footPatch = computeBimElementDragPatch(sceneData.byId.get("foot_PC1"), delta);
  near(footPatch.x_m, 7.25, "dragged footing x_m");
  near(footPatch.y_m, 8.5, "dragged footing y_m");
  near(footPatch.z_offset_m, -0.95, "dragged footing z_offset_m");
});

test("6. Estimator metrics & metadata descriptors on sceneData.elements and sceneData.byId", () => {
  const sceneData = buildBimSceneData(sampleBimModel);
  for (const el of sceneData.elements) {
    ok(sceneData.byId.get(el.id) === el, `${el.id} matches byId entry`);
    ok(typeof el.floorName === "string" && el.floorName.length > 0, `${el.id} has floorName`);
    ok(typeof el.sourceSheet === "string", `${el.id} has sourceSheet string`);
    ok(typeof el.material === "string", `${el.id} has material string`);
    ok(typeof el.room === "string", `${el.id} has room string`);
    ok(Array.isArray(el.adjacentRooms), `${el.id} has adjacentRooms array`);
    ok(Array.isArray(el.finishes), `${el.id} has finishes array`);
    ok(typeof el.grossAreaM2 === "number" && el.grossAreaM2 >= 0, `${el.id} has numeric grossAreaM2`);
    ok(typeof el.openingsAreaM2 === "number" && el.openingsAreaM2 >= 0, `${el.id} has numeric openingsAreaM2`);
    ok(typeof el.netAreaM2 === "number" && el.netAreaM2 >= 0, `${el.id} has numeric netAreaM2`);
    ok(typeof el.volumeM3 === "number" && el.volumeM3 >= 0, `${el.id} has numeric volumeM3`);
  }

  // Wall with openings: 8.0 * 3.6 = 28.8 gross; openings = 0.9*2.1 (1.89) + 1.6*1.2 (1.92) = 3.81; net = 24.99; vol = 24.99*0.2 = 4.998
  const wSouth = sceneData.byId.get("wall_south");
  assert.equal(wSouth.floorName, "Ground Floor");
  assert.equal(wSouth.sourceSheet, "s_gf");
  assert.equal(wSouth.material, "brick");
  assert.equal(wSouth.room, "Lobby");
  assert.deepEqual(wSouth.adjacentRooms, ["Lobby", "Corridor"]);
  assert.equal(wSouth.finishes.length, 1);
  passed += 6;
  near(wSouth.grossAreaM2, 28.8, "wall_south grossAreaM2");
  near(wSouth.openingsAreaM2, 3.81, "wall_south openingsAreaM2");
  near(wSouth.netAreaM2, 24.99, "wall_south netAreaM2");
  near(wSouth.volumeM3, 4.998, "wall_south volumeM3");

  // Column K1: 0.4 * 0.5 * 4.0 = 0.8 m3
  const col = sceneData.byId.get("col_K1");
  near(col.grossAreaM2, 0, "column grossAreaM2 = 0");
  near(col.netAreaM2, 0, "column netAreaM2 = 0");
  near(col.volumeM3, 0.8, "column volumeM3");

  // Beam B1: 0.3 * 0.6 * 6.0 = 1.08 m3
  const beam = sceneData.byId.get("beam_B1");
  near(beam.volumeM3, 1.08, "beam volumeM3");

  // Tie Beam TB1: 0.25 * 0.4 * 8.0 = 0.8 m3
  const tb = sceneData.byId.get("tie_TB1");
  near(tb.volumeM3, 0.8, "tie_beam volumeM3");

  // Footing PC1: 1.6 * 2.0 * 0.6 = 1.92 m3
  const foot = sceneData.byId.get("foot_PC1");
  assert.equal(foot.floorName, "Basement");
  passed++;
  near(foot.volumeM3, 1.92, "footing volumeM3");

  // L-shaped Slab PL1: 6x8 (48) minus 2x5 (10) = 38 m2; thickness 0.15 -> vol 5.7 m3
  const slab = sceneData.byId.get("slab_PL1");
  assert.equal(slab.floorName, "Level 2");
  passed++;
  near(slab.grossAreaM2, 38.0, "slab grossAreaM2");
  near(slab.netAreaM2, 38.0, "slab netAreaM2");
  near(slab.volumeM3, 5.7, "slab volumeM3");
});

test("7. All 4 colorModes with instanced=true (white base material + exact instanceColor per item)", () => {
  const sceneData = buildBimSceneData(sampleBimModel);
  const tmpColor = new THREE.Color();

  for (const mode of ["discipline", "storey", "finish", "status"]) {
    const root = buildBimThreeGroup(sceneData, { instanced: true, colorMode: mode });
    let instCount = 0;
    const seenInstIds = new Map();

    root.traverse((o) => {
      if (!o.isInstancedMesh || o.userData?.bimGrid) return;
      instCount++;
      // CRITICAL: material.color MUST be #ffffff so Three.js doesn't double-multiply with instanceColor
      assert.equal(
        o.material.color.getHex(),
        0xffffff,
        `instanced mesh ${o.name} in mode=${mode} has white base material.color`
      );
      ok(o.material.isMeshLambertMaterial === true, `${o.name} uses fast MeshLambertMaterial`);
      if (o.userData?.subPart !== "windowGlass") {
        ok(o.material.transparent === false && o.material.depthWrite === true, `${o.name} solid opaque in mode=${mode}`);
      }
      ok(Boolean(o.instanceColor), `${o.name} has instanceColor attribute in mode=${mode}`);
      ok(o.frustumCulled === true, `${o.name} has frustumCulled=true`);
      ok(Boolean(o.boundingBox) && Boolean(o.boundingSphere), `${o.name} has tight boundingBox & boundingSphere`);
      const meta = o.userData.pickMeta || [];
      assert.equal(meta.length, o.count, `${o.name} pickMeta matches instance count`);
      for (let i = 0; i < o.count; i++) {
        o.getColorAt(i, tmpColor);
        if (!o.userData?.subPart) {
          seenInstIds.set(meta[i].bimId, "#" + tmpColor.getHexString());
        }
      }
      passed += 2;
    });

    ok(instCount >= 5 && instCount <= 12, `mode=${mode}: batched into ${instCount} InstancedMesh draw calls`);
    // wall_diag_proposal (no openings), col_K1, beam_B1, beam_diag_default_z, tie_TB1, foot_PC1 are instanced
    ok(seenInstIds.has("wall_diag_proposal"), `mode=${mode}: wall_diag_proposal batched`);
    ok(seenInstIds.has("col_K1"), `mode=${mode}: col_K1 batched`);
    ok(seenInstIds.has("beam_B1"), `mode=${mode}: beam_B1 batched`);
    ok(seenInstIds.has("beam_diag_default_z"), `mode=${mode}: beam_diag_default_z batched`);

    if (mode === "discipline") {
      assert.equal(seenInstIds.get("wall_diag_proposal"), BIM_COLORS.wall.toLowerCase());
      assert.equal(seenInstIds.get("col_K1"), BIM_COLORS.column.toLowerCase());
      assert.equal(seenInstIds.get("beam_B1"), BIM_COLORS.beam.toLowerCase());
      passed += 3;
    } else if (mode === "storey") {
      assert.equal(seenInstIds.get("col_K1"), storeyColorForIndex(1).toLowerCase());
      assert.equal(seenInstIds.get("wall_diag_proposal"), storeyColorForIndex(2).toLowerCase());
      assert.equal(seenInstIds.get("foot_PC1"), storeyColorForIndex(0).toLowerCase());
      passed += 3;
    } else if (mode === "status") {
      assert.equal(seenInstIds.get("beam_B1"), BIM_STATUS_COLORS.reviewed.toLowerCase());
      assert.equal(seenInstIds.get("beam_diag_default_z"), BIM_STATUS_COLORS.proposal.toLowerCase());
      assert.equal(seenInstIds.get("wall_diag_proposal"), BIM_STATUS_COLORS.proposal.toLowerCase());
      passed += 3;
    } else if (mode === "finish") {
      // col_K1 has concreteGrade K-300 -> concrete color, wall_diag_proposal has no material -> unassigned
      ok(seenInstIds.get("col_K1") !== seenInstIds.get("wall_diag_proposal"), "finish mode distinguishes concrete vs unassigned");
    }

    disposeThreeObject(root);
  }
});

test("8. renderMode (xray & wireframe), isolateBimId, and ghostOthersId", () => {
  const sceneData = buildBimSceneData(sampleBimModel);

  // X-Ray mode with selectedBimId: selected stays 100% solid opaque, others are ~0.16 translucent with depthWrite=false
  const xrayRoot = buildBimThreeGroup(sceneData, {
    renderMode: "xray",
    selectedBimId: "col_K1",
  });
  const xrayCol = xrayRoot.getObjectByName("bimColumn_col_K1");
  const xrayBeam = xrayRoot.getObjectByName("bimBeam_beam_B1");
  const xraySlab = xrayRoot.getObjectByName("bimSlab_slab_PL1");
  ok(xrayCol.material.transparent === false && xrayCol.material.depthWrite === true, "xray selected element stays solid opaque");
  near(xrayCol.material.opacity, 1.0, "xray selected element opacity=1.0");
  ok(xrayBeam.material.transparent === true && xrayBeam.material.depthWrite === false, "xray unselected beam is ghosted");
  near(xrayBeam.material.opacity, 0.16, "xray unselected beam opacity≈0.16", 0.02);
  ok(xraySlab.material.transparent === true && xraySlab.material.depthWrite === false, "xray unselected slab is ghosted");
  near(xraySlab.material.opacity, 0.16, "xray unselected slab opacity≈0.16", 0.02);
  disposeThreeObject(xrayRoot);

  // Wireframe mode
  const wireRoot = buildBimThreeGroup(sceneData, { renderMode: "wireframe" });
  const wireCol = wireRoot.getObjectByName("bimColumn_col_K1");
  ok(wireCol.material.wireframe === true, "wireframe renderMode sets material.wireframe=true");
  disposeThreeObject(wireRoot);

  // Isolate mode (both non-instanced and instanced)
  for (const useInst of [false, true]) {
    const isoRoot = buildBimThreeGroup(sceneData, {
      isolateBimId: "beam_B1",
      instanced: useInst,
    });
    const pickIds = new Set();
    isoRoot.traverse((o) => {
      if (!o.isMesh || o.userData?.bimGrid) return;
      if (o.isInstancedMesh && Array.isArray(o.userData?.pickMeta)) {
        for (const m of o.userData.pickMeta) pickIds.add(m.bimId);
      } else if (o.userData?.bimId) {
        pickIds.add(o.userData.bimId);
      }
    });
    assert.deepEqual(Array.from(pickIds), ["beam_B1"], `isolateBimId renders ONLY beam_B1 (instanced=${useInst})`);
    passed++;
    disposeThreeObject(isoRoot);
  }

  // Ghost Others mode (with instanced=true)
  const ghostRoot = buildBimThreeGroup(sceneData, {
    ghostOthersId: "beam_B1",
    instanced: true,
  });
  const focusBeam = ghostRoot.getObjectByName("bimBeam_beam_B1");
  ok(Boolean(focusBeam), "ghostOthers target beam_B1 rendered as dedicated solid mesh");
  ok(focusBeam.material.transparent === false && focusBeam.material.depthWrite === true, "ghostOthers target is 100% solid opaque");
  near(focusBeam.material.opacity, 1.0, "ghostOthers target opacity=1.0");
  ok(focusBeam.material.emissiveIntensity > 0, "ghostOthers target is highlighted");
  let ghostInstChecked = 0;
  ghostRoot.traverse((o) => {
    if (!o.isInstancedMesh || o.userData?.bimGrid) return;
    ghostInstChecked++;
    ok(o.material.transparent === true && o.material.depthWrite === false, `ghosted instanced ${o.name} has depthWrite=false`);
    if (o.userData?.subPart !== "windowGlass") {
      near(o.material.opacity, 0.14, `ghosted instanced ${o.name} opacity≈0.14`, 0.02);
    }
  });
  ok(ghostInstChecked >= 3, "other elements batched as ghosted InstancedMesh");
  disposeThreeObject(ghostRoot);
});

test("9. Exported BIM_COLOR_MODES, storeyColorForIndex & getBimColorLegend", () => {
  assert.deepEqual(
    BIM_COLOR_MODES.map((m) => m.id),
    ["discipline", "storey", "finish", "status"],
    "BIM_COLOR_MODES exposes exact 4 mode IDs"
  );
  passed++;

  // storeyColorForIndex handles negative, zero, positive indices
  for (const idx of [-2, -1, 0, 1, 2, 15]) {
    const hex = storeyColorForIndex(idx);
    ok(/^#[0-9a-f]{6}$/i.test(hex), `storeyColorForIndex(${idx}) returns valid hex (${hex})`);
  }
  ok(storeyColorForIndex(0) !== storeyColorForIndex(1), "adjacent storeys have distinct colors");

  const sceneData = buildBimSceneData(sampleBimModel);
  for (const mode of ["discipline", "storey", "finish", "status"]) {
    const legend = getBimColorLegend(mode, sceneData);
    ok(Array.isArray(legend) && legend.length >= 2, `legend for mode=${mode} has >= 2 items`);
    let totalCount = 0;
    for (const item of legend) {
      ok(typeof item.label === "string" && item.label.length > 0, `legend item has label (${mode})`);
      ok(/^#[0-9a-f]{6}$/i.test(item.color), `legend item has valid hex color (${mode}: ${item.color})`);
      ok(typeof item.count === "number" && item.count >= 0, `legend item has numeric count (${mode})`);
      totalCount += item.count;
    }
    assert.equal(totalCount, sceneData.elements.length, `legend total count matches elements.length for mode=${mode}`);
    passed++;

    // Also works gracefully when bimSceneData is null
    const emptyLegend = getBimColorLegend(mode, null);
    ok(Array.isArray(emptyLegend) && emptyLegend.length >= 1, `empty legend for mode=${mode} returns fallback items`);
  }
});

test("10. WebGL performance batching: MeshLambertMaterial, merged cutout walls/slabs/coverings w/ pickRanges, batched grids, matrixAutoUpdate=false & isBimEdge", () => {
  const perfModel = {
    ...sampleBimModel,
    elements: [
      ...sampleBimModel.elements,
      {
        id: "cov_fl_perf",
        type: "covering",
        subtype: "floor",
        category: "floor_ceramic",
        material_code: "HT-1",
        room: "Lobby",
        floor_index: 1,
        polygon_m: [[0, 0], [5, 0], [5, 4], [0, 4]],
        thickness_mm: 20,
      },
      {
        id: "cov_band_perf",
        type: "covering",
        subtype: "wall_band",
        category: "wall_paint",
        material_code: "PT-1",
        room: "Lobby",
        floor_index: 1,
        start_m: [0, 0],
        end_m: [5, 0],
        normal_m: [0, 1],
        z_from_m: 0,
        z_to_m: 3.0,
        thickness_mm: 1,
      },
    ],
  };

  const root = buildBimThreeGroup(perfModel, { instanced: true, colorMode: "storey" });
  let drawCalls = 0;
  let mergedCount = 0;
  let edgeCount = 0;
  const pickTargets = [];

  root.traverse((o) => {
    if (o !== root) {
      ok(o.matrixAutoUpdate === false, `static node ${o.name || o.type} has matrixAutoUpdate=false`);
    }
    if (o.isMesh || o.isLine || o.isLineSegments) {
      drawCalls++;
      ok(o.frustumCulled === true, `drawable ${o.name || o.type} has frustumCulled=true`);
    }
    if (o.userData?.isMergedBim) {
      mergedCount++;
      ok(o.material.isMeshLambertMaterial === true, `merged ${o.name} uses MeshLambertMaterial`);
      ok(o.material.vertexColors === true && o.material.color.getHex() === 0xffffff, `merged ${o.name} uses white base + vertexColors`);
      ok(Array.isArray(o.userData.pickRanges) && o.userData.pickRanges.length >= 1, `merged ${o.name} exposes pickRanges`);
    }
    if (o.userData?.isBimEdge) {
      edgeCount++;
      ok(o.isLineSegments === true, `edge object ${o.name} is LineSegments`);
    }
    if (o.isMesh && o.userData?.bimPick) pickTargets.push(o);
  });

  ok(mergedCount >= 3, `cutout wall + slab + polygon covering merged into ${mergedCount} Meshes`);
  ok(edgeCount >= 2, `decorative edges tagged with userData.isBimEdge=true (count=${edgeCount})`);
  ok(drawCalls <= 22, `entire multi-discipline scene + coverings + openings + grids fits in ${drawCalls} draw calls (<= 22)`);

  // Batched structural grids = 1 LineSegments + 1 InstancedMesh
  const gridsGrp = root.getObjectByName("bimGrids");
  assert.equal(gridsGrp.children.length, 2, "instanced grids batched into exactly 2 draw calls (lines + bubbles)");
  ok(Boolean(gridsGrp.getObjectByName("bimGridLines_merged")), "merged grid LineSegments exists");
  ok(Boolean(gridsGrp.getObjectByName("bimGridBubbles_inst")), "instanced grid bubbles InstancedMesh exists");
  passed++;

  // Verify raycast picking via pickRanges on merged cutout wall (wall_south) and merged slab (slab_PL1)
  const resolvePick = (hit) => {
    const ud = hit.object.userData;
    if (ud?.isInstancedBim && Number.isInteger(hit.instanceId)) return ud.pickMeta?.[hit.instanceId] || null;
    if (ud?.isMergedBim && Number.isInteger(hit.faceIndex)) {
      return ud.pickRanges.find((r) => hit.faceIndex >= r.startTri && hit.faceIndex <= r.endTri)?.meta || null;
    }
    return ud || null;
  };

  const rc = new THREE.Raycaster();
  // Ray from z=-0.5 -> hits batched finish wall_band cov_band_perf at z≈0.012 via InstancedMesh
  rc.set(new THREE.Vector3(2.5, 1.0, -0.5), new THREE.Vector3(0, 0, 1));
  const covHits = rc.intersectObjects(pickTargets, false);
  ok(covHits.length > 0, "ray hits instanced finish wall_band cov_band_perf");
  assert.equal(resolvePick(covHits[0])?.bimId, "cov_band_perf", "instanced finish pickMeta resolves cov_band_perf");

  // Solid wall below window sill (u=4.8, v=0.5, z=2.0) -> hits merged wall_south via pickRanges
  rc.set(new THREE.Vector3(4.8, 0.5, 1.0), new THREE.Vector3(0, 0, 1));
  const wallHits = rc.intersectObjects(pickTargets, false);
  ok(wallHits.length > 0, "ray hits merged wall_south");
  assert.equal(resolvePick(wallHits[0])?.bimId, "wall_south", "merged wall pickRanges resolves wall_south");

  // Window glazing center (u=4.8, v=1.6, z=2.0) -> hits instanced windowGlass -> resolves wall_south
  rc.set(new THREE.Vector3(4.8, 1.6, 1.0), new THREE.Vector3(0, 0, 1));
  const glassHits = rc.intersectObjects(pickTargets, false);
  ok(glassHits.length > 0, "ray hits instanced windowGlass");
  assert.equal(resolvePick(glassHits[0])?.bimId, "wall_south", "instanced windowGlass pickMeta resolves wall_south");
  assert.equal(resolvePick(glassHits[0])?.subPart, "windowGlass", "instanced opening preserves subPart=windowGlass");

  // L-slab solid region (4, y, 5) -> hits merged slab_PL1 via pickRanges
  rc.set(new THREE.Vector3(4.0, 6.0, 5.0), new THREE.Vector3(0, -1, 0));
  const slabHits = rc.intersectObjects(pickTargets, false);
  ok(slabHits.length > 0, "ray hits merged slab_PL1");
  assert.equal(resolvePick(slabHits[0])?.bimId, "slab_PL1", "merged slab pickRanges resolves slab_PL1");
  passed += 5;

  // Verify selectedBimId keeps matrixAutoUpdate=true for TransformControls dragging while others stay frozen
  const selRoot = buildBimThreeGroup(perfModel, { instanced: true, selectedBimId: "col_K1" });
  const selCol = selRoot.getObjectByName("bimColumn_col_K1");
  ok(Boolean(selCol) && selCol.matrixAutoUpdate === true, "selected element keeps matrixAutoUpdate=true for TransformControls");
  disposeThreeObject(root);
  disposeThreeObject(selRoot);
});

console.log(`test_scene3d_bim: ${passed} assertions passed`);
