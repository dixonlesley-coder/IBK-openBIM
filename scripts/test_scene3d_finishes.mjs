// Node unit test suite for 3D BIM Finishes (Coverings) rendering & metric preservation:
//   - frontend/src/lib/scene3dBim.js (covering geometry, cutouts, userData, showFinishes/finishOpacity)
//   - frontend/src/lib/cad/cadMetrics.js & frontend/src/lib/shapeMetrics.js (volume_m3, thickness_mm, legacy parity)
// Run: node scripts/test_scene3d_finishes.mjs
import assert from "node:assert/strict";
import * as THREE from "../frontend/node_modules/three/build/three.module.js";
import {
  COVERING_CATEGORY_COLORS,
  buildBimSceneData,
  buildBimThreeGroup,
} from "../frontend/src/lib/scene3dBim.js";
import { disposeThreeObject } from "../frontend/src/lib/scene3dMep.js";
import {
  SQFT_PER_M2,
  buildTakeoffShapeFromCadEntities,
  stretchEntities,
  syncTakeoffShapeWithCadEntity,
} from "../frontend/src/lib/cad/index.js";
import { aciToRgb, ensureLightContrastRgb } from "../frontend/src/components/cad/cadRendererWebGL.js";
import { computeShapeMetrics } from "../frontend/src/lib/shapeMetrics.js";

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

const finishesBimModel = {
  schema: "ibk.bim_model.v1",
  project_id: "proj_finishes_test",
  rev: 1,
  ground_index: 0,
  levels: [
    { index: 0, name: "Ground Floor", elevation_m: 0.0, height_m: 3.2, ceiling_height_m: 2.8 },
    { index: 1, name: "Level 2", elevation_m: 3.2, height_m: 3.0, ceiling_height_m: 2.7 },
  ],
  elements: [
    // Structural slab & architectural host wall
    {
      id: "slab_gf",
      kind: "slab",
      discipline: "structural",
      floor_index: 0,
      polygon_m: [[0, 0], [5, 0], [5, 4], [0, 4]],
      thickness_m: 0.15,
      z_offset_m: -0.15,
      reviewed: true,
    },
    {
      id: "wall_n",
      kind: "wall",
      discipline: "architectural",
      tag: "W1",
      floor_index: 0,
      x1_m: 0,
      y1_m: 0,
      x2_m: 5,
      y2_m: 0,
      thickness_m: 0.15,
      height_m: 3.0,
      z_offset_m: 0,
      openings: [
        { id: "d1", kind: "door", offset_m: 1.0, width_m: 0.9, height_m: 2.1, sill_m: 0.0 },
        { id: "w1", kind: "window", offset_m: 2.8, width_m: 1.2, height_m: 1.2, sill_m: 0.9 },
      ],
      reviewed: true,
    },
    // 1. Floor ceramic with interior island hole
    {
      id: "cov_floor_1",
      type: "covering",
      subtype: "floor",
      category: "floor_ceramic",
      material_code: "HT-1",
      material_name: "Homogeneous Tile 60x60",
      color_hex: "#d9cfc1",
      room: "Living Room",
      floor_index: 0,
      polygon_m: [[0, 0], [5, 0], [5, 4], [0, 4]],
      holes_m: [[[2, 2], [3, 2], [3, 3], [2, 3]]],
      z_from_m: 0.0,
      thickness_mm: 25,
      area_m2: 19.0,
      volume_m3: 0.475,
      source_sheet: "A-201.cad",
    },
    // 2. Wall dado ceramic (0.0 - 1.5m) with door + window cutouts
    {
      id: "cov_dado_1",
      type: "covering",
      subtype: "wall_band",
      category: "wall_ceramic",
      material_code: "WT-3060",
      material_name: "Wall Tile 30x60 Gloss",
      color_hex: "#e2d6c3",
      room: "Bathroom",
      floor_index: 0,
      start_m: [0, 0],
      end_m: [5, 0],
      normal_m: [0, 1],
      z_from_m: 0.0,
      z_to_m: 1.5,
      thickness_mm: 15,
      area_m2: 4.53,
      volume_m3: 0.06795,
      openings: [
        { id: "d1", kind: "door", offset_m: 1.0, width_m: 0.9, height_m: 2.1, sill_m: 0.0 },
        { id: "w1", kind: "window", offset_m: 2.8, width_m: 1.2, height_m: 1.2, sill_m: 0.9 },
      ],
      source_sheet: "A-202.cad",
    },
    // 3. Upper wall paint (1.5 - 3.0m) without explicit color_hex (tests category fallback)
    {
      id: "cov_paint_1",
      type: "covering",
      subtype: "wall_band",
      category: "wall_paint",
      material_code: "PT-1",
      material_name: "Interior Acrylic Emulsion",
      room: "Bathroom",
      floor_index: 0,
      start_m: [0, 0],
      end_m: [5, 0],
      normal_m: [0, 1],
      z_from_m: 1.5,
      z_to_m: 3.0,
      thickness_mm: 1,
      area_m2: 6.24,
      volume_m3: 0.00624,
      openings: [
        { id: "d1", kind: "door", offset_m: 1.0, width_m: 0.9, height_m: 2.1, sill_m: 0.0 },
        { id: "w1", kind: "window", offset_m: 2.8, width_m: 1.2, height_m: 1.2, sill_m: 0.9 },
      ],
      source_sheet: "A-202.cad",
    },
    // 4. Feature wall panel along east wall with inward normal [-1, 0] and fallback color
    {
      id: "cov_panel_1",
      type: "covering",
      subtype: "wall_band",
      category: "wall_panel",
      material_code: "WPC-1",
      material_name: "Fluted WPC Oak Slat",
      room: "Living Room",
      floor_index: 0,
      start_m: [5, 0],
      end_m: [5, 4],
      normal_m: [-1, 0],
      z_from_m: 0.0,
      z_to_m: 2.8,
      thickness_mm: 20,
      area_m2: 11.2,
      volume_m3: 0.224,
      source_sheet: "A-203.cad",
    },
    // 5. Ceiling covering on floor 0
    {
      id: "cov_ceil_1",
      type: "covering",
      subtype: "ceiling",
      category: "ceiling",
      material_code: "CLG-1",
      material_name: "Gypsum Board 12mm",
      room: "Living Room",
      floor_index: 0,
      polygon_m: [[0, 0], [5, 0], [5, 4], [0, 4]],
      z_from_m: 2.8,
      thickness_mm: 12,
      area_m2: 20.0,
      volume_m3: 0.24,
      source_sheet: "A-204.cad",
    },
    // 6. Skirting along north wall split by door at 1.0..1.9 (window at sill=0.9 does not cut skirting)
    {
      id: "cov_skirt_1",
      type: "covering",
      subtype: "skirting",
      category: "skirting",
      material_code: "SK-1",
      material_name: "Ceramic Plint 120mm",
      room: "Living Room",
      floor_index: 0,
      start_m: [0, 0],
      end_m: [5, 0],
      normal_m: [0, 1],
      z_from_m: 0.0,
      z_to_m: 0.12,
      thickness_mm: 12,
      length_m: 4.1,
      area_m2: 0.492,
      volume_m3: 0.005904,
      openings: [
        { id: "d1", kind: "door", offset_m: 1.0, width_m: 0.9, height_m: 2.1, sill_m: 0.0 },
        { id: "w1", kind: "window", offset_m: 2.8, width_m: 1.2, height_m: 1.2, sill_m: 0.9 },
      ],
      source_sheet: "A-201.cad",
    },
    // 7. Waterproofing membrane (floor 1 to also test floor filtering)
    {
      id: "cov_wp_1",
      type: "covering",
      subtype: "waterproofing",
      category: "waterproofing",
      material_code: "WP-1",
      material_name: "Cementitious Waterproofing",
      room: "Upper Bath",
      floor_index: 1,
      polygon_m: [[0, 0], [2.5, 0], [2.5, 2.0], [0, 2.0]],
      z_from_m: 0.0,
      thickness_mm: 3,
      area_m2: 5.0,
      volume_m3: 0.015,
      source_sheet: "A-205.cad",
    },
  ],
};

test("1. All covering subtypes render valid Three.js geometry with exact userData & z-fighting offsets", () => {
  const sceneData = buildBimSceneData(finishesBimModel);
  assert.equal(sceneData.counts.coverings, 7, "all 7 covering elements counted");
  assert.equal(sceneData.counts.architectural, 1, "raw architectural count excludes coverings");
  assert.equal(sceneData.counts.structural, 1, "structural count intact");

  const root = buildBimThreeGroup(sceneData);
  root.updateMatrixWorld(true);

  const finishesGrp = root.getObjectByName("bimFinishes");
  ok(Boolean(finishesGrp), "bimFinishes group exists");
  assert.equal(finishesGrp.children.length, 7, "all 7 covering objects built");

  // 1) Floor ceramic (with hole)
  const floorMesh = finishesGrp.getObjectByName("bimCovering_cov_floor_1");
  ok(Boolean(floorMesh) && floorMesh.isMesh, "floor covering mesh exists");
  const flBox = worldBoxOf(floorMesh);
  ok(flBox.min.y > 0.0 && flBox.min.y < 0.01, `floor covering slightly above slab (${flBox.min.y})`);
  near(flBox.max.y - flBox.min.y, 0.025, "floor covering thickness 25mm");
  assert.equal(floorMesh.userData.type, "bim");
  assert.equal(floorMesh.userData.id, "cov_floor_1");
  assert.equal(floorMesh.userData.isCovering, true);
  assert.equal(floorMesh.userData.material_code, "HT-1");
  assert.equal(floorMesh.userData.area_m2, 19.0);
  assert.equal(floorMesh.userData.volume_m3, 0.475);
  assert.equal(floorMesh.userData.source_sheet, "A-201.cad");
  passed += 7;

  // Raycast proves interior hole on floor covering
  const rc = new THREE.Raycaster();
  rc.set(new THREE.Vector3(2.5, 1.0, 2.5), new THREE.Vector3(0, -1, 0));
  assert.equal(rc.intersectObject(floorMesh, false).length, 0, "ray misses floor covering island hole");
  rc.set(new THREE.Vector3(1.0, 1.0, 1.0), new THREE.Vector3(0, -1, 0));
  ok(rc.intersectObject(floorMesh, false).length > 0, "ray hits solid floor covering outside hole");

  // 2) Wall dado ceramic: cutouts at door (1.0..1.9, 0..2.1) & window (2.8..4.0, 0.9..2.1)
  const dadoGrp = finishesGrp.getObjectByName("bimCovering_cov_dado_1");
  ok(Boolean(dadoGrp), "dado covering group exists");
  const dadoBox = worldBoxOf(dadoGrp);
  ok(dadoBox.min.z >= 0.005 && dadoBox.max.z <= 0.03, `dado offset along normal_m [0,1]: [${dadoBox.min.z}, ${dadoBox.max.z}]`);
  near(dadoBox.min.y, 0.0, "dado min Y");
  near(dadoBox.max.y, 1.5, "dado max Y");
  rc.set(new THREE.Vector3(1.45, 0.75, -1.0), new THREE.Vector3(0, 0, 1));
  assert.equal(rc.intersectObject(dadoGrp, true).length, 0, "ray passes cleanly through door cutout in wall dado");
  rc.set(new THREE.Vector3(3.4, 1.2, -1.0), new THREE.Vector3(0, 0, 1));
  assert.equal(rc.intersectObject(dadoGrp, true).length, 0, "ray passes cleanly through window cutout in wall dado");
  rc.set(new THREE.Vector3(3.4, 0.4, -1.0), new THREE.Vector3(0, 0, 1));
  const dadoHits = rc.intersectObject(dadoGrp, true);
  ok(dadoHits.length > 0, "ray hits solid dado below window sill");
  assert.equal(dadoHits[0].object.userData.material_code, "WT-3060");
  assert.equal(dadoHits[0].object.userData.area_m2, 4.53);
  assert.equal(dadoHits[0].object.userData.volume_m3, 0.06795);
  passed += 5;

  // 3) Upper paint (1.5 - 3.0m) with fallback color & upper door/window cutouts
  const paintGrp = finishesGrp.getObjectByName("bimCovering_cov_paint_1");
  ok(Boolean(paintGrp), "paint covering group exists");
  const paintMesh = paintGrp.children.find((c) => c.isMesh);
  assert.equal(
    "#" + paintMesh.material.color.getHexString(),
    COVERING_CATEGORY_COLORS.wall_paint.toLowerCase(),
    "paint uses fallback color"
  );
  rc.set(new THREE.Vector3(1.45, 1.8, -1.0), new THREE.Vector3(0, 0, 1));
  assert.equal(rc.intersectObject(paintGrp, true).length, 0, "ray passes through upper door cutout in paint band");
  rc.set(new THREE.Vector3(1.45, 2.5, -1.0), new THREE.Vector3(0, 0, 1));
  ok(rc.intersectObject(paintGrp, true).length > 0, "ray hits paint band above door lintel");
  passed += 3;

  // 4) Feature wall panel along X=5 with normal [-1, 0]
  const panelGrp = finishesGrp.getObjectByName("bimCovering_cov_panel_1");
  const panelBox = worldBoxOf(panelGrp);
  ok(panelBox.max.x < 5.0 && panelBox.min.x > 4.96, `wall panel offset along [-1,0]: [${panelBox.min.x}, ${panelBox.max.x}]`);
  const panelMesh = panelGrp.children.find((c) => c.isMesh);
  assert.equal("#" + panelMesh.material.color.getHexString(), COVERING_CATEGORY_COLORS.wall_panel.toLowerCase());
  assert.equal(panelMesh.userData.volume_m3, 0.224);
  passed += 2;

  // 5) Ceiling slightly below 2.8m datum
  const ceilMesh = finishesGrp.getObjectByName("bimCovering_cov_ceil_1");
  const ceilBox = worldBoxOf(ceilMesh);
  ok(ceilBox.max.y < 2.8 && ceilBox.max.y >= 2.795, `ceiling top sits just below datum (${ceilBox.max.y})`);
  near(ceilBox.max.y - ceilBox.min.y, 0.012, "ceiling thickness 12mm");
  assert.equal(ceilMesh.userData.category, "ceiling");
  assert.equal(ceilMesh.userData.area_m2, 20.0);
  assert.equal(ceilMesh.userData.volume_m3, 0.24);
  passed += 3;

  // 6) Skirting splits around door, ignores window above sill=0.9
  const skirtGrp = finishesGrp.getObjectByName("bimCovering_cov_skirt_1");
  rc.set(new THREE.Vector3(1.45, 0.06, -1.0), new THREE.Vector3(0, 0, 1));
  assert.equal(rc.intersectObject(skirtGrp, true).length, 0, "skirting cut cleanly at door");
  rc.set(new THREE.Vector3(3.4, 0.06, -1.0), new THREE.Vector3(0, 0, 1));
  const skirtHit = rc.intersectObject(skirtGrp, true);
  ok(skirtHit.length > 0, "skirting continues beneath window sill");
  assert.equal(skirtHit[0].object.userData.length_m, 4.1);
  assert.equal(skirtHit[0].object.userData.thickness_mm, 12);
  passed += 3;

  // 7) Waterproofing on floor 1 (elev 3.2m), min mesh thickness >= 8mm, preserves 3mm volume
  const wpMesh = finishesGrp.getObjectByName("bimCovering_cov_wp_1");
  const wpBox = worldBoxOf(wpMesh);
  ok(wpBox.min.y > 3.2 && wpBox.min.y < 3.205, `waterproofing on level 1 sits slightly above datum (${wpBox.min.y})`);
  near(wpBox.max.y - wpBox.min.y, 0.008, "waterproofing visual min extrusion thickness 8mm");
  assert.equal("#" + wpMesh.material.color.getHexString(), COVERING_CATEGORY_COLORS.waterproofing.toLowerCase());
  assert.equal(wpMesh.userData.volume_m3, 0.015);
  passed += 2;

  disposeThreeObject(root);
});

test("2. Independent showFinishes, finishOpacity & floor filter controls", () => {
  // Finishes ON while raw Architectural walls OFF
  const finishesOnly = buildBimThreeGroup(finishesBimModel, {
    visibleDisciplines: new Set(["structural"]),
    showFinishes: true,
    finishOpacity: 0.45,
  });
  assert.equal(finishesOnly.getObjectByName("bimArchitectural").children.length, 0, "raw architectural walls hidden");
  assert.equal(finishesOnly.getObjectByName("bimFinishes").children.length, 7, "finishes visible independently of arch walls");
  const covMesh = finishesOnly.getObjectByName("bimCovering_cov_floor_1");
  assert.equal(covMesh.material.transparent, true);
  near(covMesh.material.opacity, 0.45, "finishOpacity applied cleanly");
  passed += 3;

  // Finishes OFF while Architectural walls ON
  const archOnly = buildBimThreeGroup(finishesBimModel, {
    visibleDisciplines: new Set(["architectural"]),
    showFinishes: false,
    archOpacity: 0.85,
  });
  assert.equal(archOnly.getObjectByName("bimArchitectural").children.length, 1, "raw architectural wall visible");
  assert.equal(archOnly.getObjectByName("bimFinishes").children.length, 0, "finishes hidden when showFinishes=false");
  assert.equal(archOnly.getObjectByName("bimFinishes").visible, false);
  passed += 3;

  // Floor filter
  const floor1Only = buildBimThreeGroup(finishesBimModel, { visibleFloors: new Set([1]) });
  assert.equal(floor1Only.getObjectByName("bimFinishes").children.length, 1, "only floor 1 waterproofing shown");
  passed += 1;

  disposeThreeObject(finishesOnly);
  disposeThreeObject(archOnly);
  disposeThreeObject(floor1Only);
});

test("3. computeShapeMetrics & computeCadWorldShapeMetrics preserve volume_m3, thickness_mm & legacy parity", () => {
  const scene = {
    sheet_id: "A-201.cad",
    frame: { minX: 0, minY: 0, maxX: 10000, maxY: 10000 },
    viewport: { logical_w: 1000, logical_h: 1000 },
    units: { code: "mm", meters_per_unit: 0.001, detail_regions: [] },
  };

  // CAD floor finish: 4000x3000 mm = 12 m2, thickness 25 mm -> volume_m3 = 0.3
  const floorPoly = { id: "fp1", type: "LWPOLYLINE", pts: [[0, 0], [4000, 0], [4000, 3000], [0, 3000]], closed: true };
  const floorCond = { id: "c-flr", measure_kind: "area", thickness_mm: 25, detail_finish: true };
  const floorShape = buildTakeoffShapeFromCadEntities(floorPoly, scene, floorCond, { thickness_mm: 25 });
  near(floorShape.computed.area_m2, 12.0, "CAD floor finish area_m2");
  near(floorShape.computed.thickness_mm, 25, "CAD floor finish thickness_mm");
  near(floorShape.computed.volume_m3, 0.3, "CAD floor finish volume_m3 = 12 * 0.025");

  // Recompute after scaling CAD poly to 6000x3000 mm (18 m2) preserves thickness_mm & updates volume_m3 -> 0.45
  const synced = syncTakeoffShapeWithCadEntity(
    floorShape,
    { ...floorPoly, pts: [[0, 0], [6000, 0], [6000, 3000], [0, 3000]] },
    scene,
    floorCond
  );
  near(synced.computed.area_m2, 18.0, "synced floor area_m2");
  near(synced.computed.thickness_mm, 25, "synced floor thickness_mm preserved");
  near(synced.computed.volume_m3, 0.45, "synced floor volume_m3 recomputed");

  // CAD surface_area finish: 5000 mm wall x 2.4 m height (12 m2 gross), 1.89 m2 opening -> 10.11 m2 net, 15 mm -> 0.15165 m3
  const wallLine = { id: "wl1", type: "LINE", x1: 0, y1: 0, x2: 5000, y2: 0 };
  const wallFinishShape = buildTakeoffShapeFromCadEntities(
    wallLine,
    scene,
    { id: "c-wall", trade: "wall covering", measure_kind: "area", thickness_mm: 15, detail_finish: true },
    { measure_role: "surface_area", height_ft: 2.4 / 0.3048 }
  );
  wallFinishShape.origin = { source: "detail_finishes", derived: { openings_m2: 1.89 } };
  const wallMet = computeShapeMetrics(wallFinishShape, { w: 1, h: 1 }, 0, { id: "c-wall", thickness_mm: 15, detail_finish: true });
  near(wallMet.area_m2, 10.11, "CAD wall finish net area_m2", 1e-4);
  near(wallMet.openings_m2, 1.89, "CAD wall finish openings_m2", 1e-4);
  near(wallMet.wall_sf_net, 10.11 * SQFT_PER_M2, "CAD wall finish wall_sf_net", 1e-3);
  near(wallMet.thickness_mm, 15, "CAD wall finish thickness_mm");
  near(wallMet.volume_m3, 10.11 * 0.015, "CAD wall finish volume_m3", 1e-5);

  // CAD linear skirting finish: 5m - 0.9m door = 4.1m, height 0.12m -> 0.492 m2, thickness 12mm -> 0.005904 m3
  const skirtShape = buildTakeoffShapeFromCadEntities(
    wallLine,
    scene,
    { id: "c-sk", measure_kind: "linear", thickness_mm: 12, skirting_height_m: 0.12, detail_finish: true },
    { measure_role: "linear", skirting_height_m: 0.12 }
  );
  skirtShape.origin = { source: "detail_finishes", derived: { openings_m: 0.9 } };
  const skirtMet = computeShapeMetrics(skirtShape, { w: 1, h: 1 }, 0, { id: "c-sk", thickness_mm: 12, skirting_height_m: 0.12 });
  near(skirtMet.length_m, 4.1, "CAD skirting net length_m", 1e-4);
  near(skirtMet.area_m2, 0.492, "CAD skirting area_m2", 1e-4);
  near(skirtMet.volume_m3, 0.005904, "CAD skirting volume_m3", 1e-6);

  // PDF finish shape (non-cad_world): 10 ft x 10 ft = 100 SF = 9.290304 m2, thickness 20mm -> 0.185806 m3
  const pdfFinish = {
    measure_role: "floor_area",
    verts_norm: [[0, 0], [0.5, 0], [0.5, 0.5], [0, 0.5]],
    thickness_mm: 20,
    origin: { source: "detail_finishes" },
  };
  const pdfFinishMet = computeShapeMetrics(pdfFinish, { w: 100, h: 100 }, 0.2, { thickness_mm: 20 });
  near(pdfFinishMet.area_sf, 100, "PDF finish area_sf");
  near(pdfFinishMet.area_m2, 9.290304, "PDF finish area_m2", 1e-5);
  near(pdfFinishMet.thickness_mm, 20, "PDF finish thickness_mm");
  near(pdfFinishMet.volume_m3, 9.290304 * 0.02, "PDF finish volume_m3", 1e-6);

  // PDF ceiling w/ top-level drop_ceiling_riser_m & stripped computed (canvas_metrics.recompute simulation)
  // 5m x 4m room (20 m2, perimeter 18m) with 0.20m riser, 9mm thickness -> 23.60 m2, 0.2124 m3
  const dims5x4 = { w: 1000, h: 1000 };
  const upp5x4 = (10 / 0.3048) / 1000; // 10m across 1000px
  const clgRoomVerts = [[0, 0], [0.5, 0], [0.5, 0.4], [0, 0.4]]; // 5m x 4m
  const pdfTopLevelRiser = {
    measure_role: "floor_area",
    verts_norm: clgRoomVerts,
    thickness_mm: 9,
    drop_ceiling_riser_m: 0.20,
    origin: { source: "detail_finishes" },
  };
  const clgTopMet = computeShapeMetrics(pdfTopLevelRiser, dims5x4, upp5x4, { thickness_mm: 9 });
  near(clgTopMet.area_m2, 20.0 + 18.0 * 0.20, "top-level drop_ceiling_riser_m preserves 23.60 m2", 1e-4);
  near(clgTopMet.drop_ceiling_riser_m, 0.20, "drop_ceiling_riser_m echoed in computed");
  near(clgTopMet.volume_m3, 23.60 * 0.009, "top-level riser volume_m3", 1e-5);

  // Waterproofing w/ top-level upturn_m, net_perimeter_m, and stripped computed (even with thickness_mm=0)
  // 2.5m x 2.0m bathroom (5.0 m2), net_perimeter_m = 8.1m (0.9m door deducted), upturn_m = 0.30 -> 7.43 m2
  const wpRoomVerts = [[0, 0], [0.25, 0], [0.25, 0.2], [0, 0.2]];
  const pdfTopLevelWp = {
    measure_role: "floor_area",
    verts_norm: wpRoomVerts,
    thickness_mm: 3,
    upturn_m: 0.30,
    net_perimeter_m: 8.1,
    origin: { source: "detail_finishes" },
  };
  const wpTopMet = computeShapeMetrics(pdfTopLevelWp, dims5x4, upp5x4, { thickness_mm: 3 });
  near(wpTopMet.area_m2, 5.0 + 8.1 * 0.30, "top-level upturn_m + net_perimeter_m preserves 7.43 m2", 1e-4);
  near(wpTopMet.upturn_m, 0.30, "upturn_m echoed in computed");
  near(wpTopMet.net_perimeter_m, 8.1, "net_perimeter_m echoed in computed");
  near(wpTopMet.volume_m3, 7.43 * 0.003, "top-level waterproofing volume_m3", 1e-5);

  // Zero thickness_mm still preserves riser/upturn area_m2
  const zeroThickRiser = computeShapeMetrics(
    { measure_role: "floor_area", verts_norm: clgRoomVerts, drop_ceiling_riser_m: 0.25 },
    dims5x4,
    upp5x4,
    {}
  );
  near(zeroThickRiser.area_m2, 20.0 + 18.0 * 0.25, "drop_ceiling_riser_m works even without thickness_mm", 1e-4);

  // CAD cad_world ceiling w/ drop_ceiling_riser_m & waterproofing w/ upturn_m + sync preservation
  const cadWpPoly = { id: "wp_cad", type: "LWPOLYLINE", pts: [[0, 0], [2500, 0], [2500, 2500], [0, 2500]], closed: true };
  const cadWpShape = buildTakeoffShapeFromCadEntities(
    cadWpPoly,
    scene,
    { id: "c-wp", measure_kind: "area", thickness_mm: 4, detail_finish: true },
    { thickness_mm: 4, upturn_m: 0.40, net_perimeter_m: 9.1 }
  );
  near(cadWpShape.computed.area_m2, 6.25 + 9.1 * 0.40, "CAD waterproofing w/ upturn_m + net_perimeter_m", 1e-4);
  near(cadWpShape.computed.volume_m3, (6.25 + 9.1 * 0.40) * 0.004, "CAD waterproofing volume_m3", 1e-6);

  // Legacy PDF shape (no finish fields) stays byte-for-byte untouched
  const legacyPdf = {
    measure_role: "floor_area",
    verts_norm: [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]],
  };
  const legacyMet = computeShapeMetrics(legacyPdf, { w: 1000, h: 800 }, 0.05, {});
  assert.deepEqual(Object.keys(legacyMet).sort(), ["area_sf", "perimeter_lf"], "legacy PDF shape emits no extra finish keys");
  passed++;
});

test("4. 3D waterproofing upturn lip & proud skirting above thick stone floor are directly raycast-clickable", () => {
  const occlusionModel = {
    schema: "ibk.bim_model.v1",
    project_id: "proj_qa18_occlusion",
    rev: 1,
    ground_index: 0,
    levels: [{ index: 0, name: "Level 1", elevation_m: 0.0, height_m: 3.2, ceiling_height_m: 2.8 }],
    elements: [
      // Bathroom: 40mm floor tile + 20mm wall ceramic + 3mm waterproofing w/ 0.30m upturn
      {
        id: "bath_fl",
        type: "covering",
        subtype: "floor",
        category: "floor_ceramic",
        material_code: "HT-60",
        room: "WET BATH L1",
        floor_index: 0,
        polygon_m: [[0, 0], [3, 0], [3, 2], [0, 2]],
        thickness_mm: 40,
      },
      {
        id: "bath_wall",
        type: "covering",
        subtype: "wall_band",
        category: "wall_ceramic",
        material_code: "WT-3060",
        room: "WET BATH L1",
        floor_index: 0,
        start_m: [0, 0],
        end_m: [3, 0],
        normal_m: [0, 1],
        z_from_m: 0.0,
        z_to_m: 2.4,
        thickness_mm: 20,
      },
      {
        id: "bath_wp",
        type: "covering",
        subtype: "waterproofing",
        category: "waterproofing",
        material_code: "WP-1",
        room: "WET BATH L1",
        floor_index: 0,
        polygon_m: [[0, 0], [3, 0], [3, 2], [0, 2]],
        upturn_m: 0.30,
        thickness_mm: 3,
        volume_m3: 0.027,
      },
      // Gallery: 50mm marble floor + 18mm WPC wall panel + 15mm skirting (0..0.10m)
      {
        id: "gal_fl",
        type: "covering",
        subtype: "floor",
        category: "floor_stone",
        material_code: "MRB-1",
        room: "GALLERY",
        floor_index: 0,
        polygon_m: [[5, 0], [10, 0], [10, 4], [5, 4]],
        thickness_mm: 50,
      },
      {
        id: "gal_panel",
        type: "covering",
        subtype: "wall_band",
        category: "wall_panel",
        material_code: "WPC-1",
        room: "GALLERY",
        floor_index: 0,
        start_m: [5, 0],
        end_m: [10, 0],
        normal_m: [0, 1],
        z_from_m: 0.0,
        z_to_m: 2.8,
        thickness_mm: 18,
      },
      {
        id: "gal_skirt",
        type: "covering",
        subtype: "skirting",
        category: "skirting",
        material_code: "SK-10",
        room: "GALLERY",
        floor_index: 0,
        start_m: [5, 0],
        end_m: [10, 0],
        normal_m: [0, 1],
        z_from_m: 0.0,
        z_to_m: 0.10,
        thickness_mm: 15,
      },
    ],
  };

  const root = buildBimThreeGroup(occlusionModel);
  root.updateMatrixWorld(true);
  const finishesGrp = root.getObjectByName("bimFinishes");
  const pickTargets = [];
  finishesGrp.traverse((o) => {
    if (o.isMesh && o.userData?.bimPick) pickTargets.push(o);
  });
  const rc = new THREE.Raycaster();

  // Waterproofing upturn lip rises to 0.30m and sits proud of WT-3060 -> direct ray from room interior hits WP-1 first!
  const wpGrp = finishesGrp.getObjectByName("bimCovering_bath_wp");
  const wpBox = worldBoxOf(wpGrp);
  near(wpBox.max.y, 0.30, "waterproofing upturn reaches 0.30m", 1e-3);
  rc.set(new THREE.Vector3(1.5, 0.18, 1.0), new THREE.Vector3(0, 0, -1));
  const wpHits = rc.intersectObjects(pickTargets, false);
  ok(wpHits.length > 0, "raycast toward wet bath wall hits waterproofing upturn");
  assert.equal(wpHits[0].object.userData.material_code, "WP-1", "WP-1 upturn is hit BEFORE WT-3060");
  assert.equal(wpHits[0].object.userData.upturn_m, 0.30, "WP-1 upturn_m preserved in userData");
  passed += 2;

  // Skirting sits atop 50mm MRB-1 (>= 0.053m) and >= 4mm proud of 18mm WPC-1 (front >= 0.030m)
  const skGrp = finishesGrp.getObjectByName("bimCovering_gal_skirt");
  const panGrp = finishesGrp.getObjectByName("bimCovering_gal_panel");
  const skBox = worldBoxOf(skGrp);
  const panBox = worldBoxOf(panGrp);
  ok(skBox.min.y >= 0.052, `skirting sits atop 50mm marble floor (minY=${skBox.min.y})`);
  ok(skBox.max.z - panBox.max.z >= 0.004, `skirting is >=4mm proud of wall panel (${skBox.max.z - panBox.max.z})`);
  rc.set(new THREE.Vector3(7.5, 0.10, 1.0), new THREE.Vector3(0, 0, -1));
  const skHits = rc.intersectObjects(pickTargets, false);
  ok(skHits.length > 0, "raycast toward gallery skirting hits finishes");
  assert.equal(skHits[0].object.userData.material_code, "SK-10", "SK-10 is hit directly BEFORE WPC-1");
  passed += 1;

  disposeThreeObject(root);
});

test("5. Dark-mode ACI 5 contrast >= 4.5:1 & DIMENSION.measured updates cleanly after STRETCH", () => {
  const srgbLin = (c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  const relLum = ([r, g, b]) => 0.2126 * srgbLin(r) + 0.7152 * srgbLin(g) + 0.0722 * srgbLin(b);
  const contrast = (fg, bg) => {
    const l1 = Math.max(relLum(fg), relLum(bg));
    const l2 = Math.min(relLum(fg), relLum(bg));
    return (l1 + 0.05) / (l2 + 0.05);
  };
  const bgDark = [20 / 255, 24 / 255, 31 / 255]; // #14181F
  const aci5Dark = aciToRgb(5, true);
  const ratioDark = contrast(aci5Dark, bgDark);
  ok(ratioDark >= 4.5, `dark-mode ACI 5 contrast on #14181F is >= 4.5:1 (got ${ratioDark.toFixed(2)}:1)`);
  const hexDark = ensureLightContrastRgb([0, 0, 1], true);
  ok(contrast(hexDark, bgDark) >= 4.5, "explicit #0000FF lifted for dark-mode contrast");
  assert.deepEqual(aciToRgb(5, false), [0, 0, 1], "light-mode ACI 5 preserves crisp blue on white paper");
  passed += 1;

  // DIMENSION.measured sync after stretchEntities
  const dims = [
    {
      id: "dim_h",
      type: "DIMENSION",
      dimType: "linear",
      p1: [0, 0],
      p2: [8000, 0],
      defPt: [4000, -600],
      textPos: [4000, -700],
      measured: 8000,
    },
    {
      id: "dim_v_untouched",
      type: "DIMENSION",
      dimType: "linear",
      p1: [-500, 0],
      p2: [-500, 4000],
      defPt: [-1000, 2000],
      measured: 4000,
    },
  ];
  const stretched = stretchEntities(dims, { minX: 7000, minY: -1000, maxX: 9000, maxY: 1000 }, [2000, 0]);
  near(stretched[0].p2[0], 10000, "stretched DIMENSION p2 X");
  near(stretched[0].measured, 10000, "stretched DIMENSION.measured updated 8000 -> 10000");
  near(stretched[1].measured, 4000, "untouched DIMENSION.measured preserved");
});

console.log(`test_scene3d_finishes: ${passed} assertions passed`);
