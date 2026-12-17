// Comprehensive unit tests for the pure-ES CAD engine (frontend/src/lib/cad/* & shapeMetrics cad_world).
// Run: node scripts/test_cad_engine.mjs
import assert from "node:assert/strict";
import {
  ACI_PALETTE,
  CadCommandEngine,
  CadHistory,
  CadSpatialIndex,
  CAD_COMMANDS,
  DEFAULT_OSNAP_MODES,
  FEET_PER_METER,
  OSNAP_MODES,
  SQFT_PER_M2,
  UNIT_METERS,
  applyCadPatch,
  applyGripDrag,
  applyGridSnap,
  applyOrthoPolar,
  arcToBulge,
  buildLayerMap,
  buildTakeoffShapeFromCadEntities,
  bulgeToArc,
  chamferEntities,
  computeUnitsPerPx,
  convertUnits,
  copyEntity,
  entityBBox,
  entityIntersections,
  explodeEntity,
  extendEntity,
  filletEntities,
  findEnclosedRoom,
  findOsnap,
  formatCadArea,
  formatCadLength,
  getCommandPreview,
  getEntityGrips,
  intersectCircleCircle,
  intersectLineCircle,
  intersectSegments,
  joinEntities,
  logicalToWorld,
  measureCadEntity,
  mergeCadPatches,
  mirrorEntity,
  moveEntity,
  normToWorld,
  offsetEntity,
  parseCoordinateInput,
  resolveCommandAlias,
  resolveEntityColor,
  rotateEntity,
  sampleArc,
  sampleEllipse,
  samplePolyline,
  sampleSpline,
  scaleEntity,
  screenToWorld,
  stretchEntities,
  suggestCommands,
  syncTakeoffShapeWithCadEntity,
  trimEntity,
  wallToPolygons,
  worldToLogical,
  worldToNorm,
  worldToScreen,
} from "../frontend/src/lib/cad/index.js";
import { computeShapeMetrics, needsMetrics } from "../frontend/src/lib/shapeMetrics.js";

const near = (a, b, tol = 1e-6, msg = "") => {
  assert.ok(Math.abs(a - b) <= tol, `${msg}: expected ${a} ~= ${b} (diff ${Math.abs(a - b)} > ${tol})`);
};

// ── 1. coords.js ──────────────────────────────────────────────────────────────
{
  assert.equal(UNIT_METERS.mm, 0.001);
  assert.equal(UNIT_METERS.ft, 0.3048);
  near(FEET_PER_METER * 0.3048, 1, 1e-12);
  assert.equal(ACI_PALETTE.length, 256);

  const frame = { minX: 1000, minY: 2000, maxX: 11000, maxY: 7000 };
  const viewport = { logical_w: 2000, logical_h: 1000 };
  const units = { insunits: 4, code: "mm", meters_per_unit: 0.001, verified: true, detail_regions: [] };

  // Corners: bottom-left world -> (0, 1) norm; top-right world -> (1, 0) norm
  const [nx0, ny0] = worldToNorm(1000, 2000, frame);
  near(nx0, 0, 1e-12);
  near(ny0, 1, 1e-12);
  const [nx1, ny1] = worldToNorm(11000, 7000, frame);
  near(nx1, 1, 1e-12);
  near(ny1, 0, 1e-12);

  const [wx, wy] = normToWorld(0.25, 0.4, frame);
  near(wx, 3500, 1e-9);
  near(wy, 5000, 1e-9);

  const [lx, ly] = worldToLogical(3500, 5000, frame, viewport);
  near(lx, 500, 1e-9);
  near(ly, 400, 1e-9);
  const [rwx, rwy] = logicalToWorld(lx, ly, frame, viewport);
  near(rwx, 3500, 1e-9);
  near(rwy, 5000, 1e-9);

  const tf = { x: 120, y: -40, scale: 2.5 };
  const [sx, sy] = worldToScreen(3500, 5000, frame, viewport, tf);
  near(sx, 500 * 2.5 + 120, 1e-9);
  near(sy, 400 * 2.5 - 40, 1e-9);
  const [swx, swy] = screenToWorld(sx, sy, frame, viewport, tf);
  near(swx, 3500, 1e-9);
  near(swy, 5000, 1e-9);

  const upp = computeUnitsPerPx(frame, viewport, units);
  near(upp, (10000 * 0.001 * FEET_PER_METER) / 2000, 1e-12);

  near(convertUnits(1000, "mm", "m"), 1, 1e-12);
  near(convertUnits(1, "ft", "in"), 12, 1e-12);
  near(convertUnits(304.8, "mm", "ft"), 1, 1e-12);
  assert.equal(formatCadLength(2500, "mm"), "2500 mm");
  assert.equal(formatCadLength(12.5, "ft"), "12'-6\"");
  assert.equal(formatCadArea(10_000_000, "mm"), "10 m²");
  assert.equal(formatCadArea(250, "ft"), "250 SF");

  // ACI / BYLAYER / BYBLOCK / hex override / ACI 7 dark-vs-light contrast swap
  const layerMap = buildLayerMap([
    { name: "A-WALL", aci: 1, color: null, on: true, frozen: false, locked: false },
    { name: "A-DIM", aci: 7, color: null, on: true, frozen: false, locked: false },
    { name: "A-HEX", aci: 7, color: "#38bdf8", on: true, frozen: false, locked: false },
  ]);
  assert.equal(resolveEntityColor({ layer: "A-WALL", aci: 256 }, layerMap, true), "#FF0000");
  assert.equal(resolveEntityColor({ layer: "A-DIM", aci: 256 }, layerMap, true), "#FFFFFF");
  assert.equal(resolveEntityColor({ layer: "A-DIM", aci: 256 }, layerMap, false), "#111827");
  assert.equal(resolveEntityColor({ layer: "A-HEX", aci: 256 }, layerMap, false), "#38BDF8");
  assert.equal(resolveEntityColor({ layer: "A-WALL", aci: 256, color: "#00aa88" }, layerMap, true), "#00AA88");
  assert.equal(resolveEntityColor({ layer: "0", aci: 0 }, layerMap, true, { aci: 3 }), "#00FF00");
}
console.log("1. coords.js ok");

// ── 2. cadMath.js (bulge, curves, intersections, modify, grips, room finder) ─
{
  // Bulge <-> Arc exact round-trip (CCW, CW, and reflex >180 deg)
  for (const b of [1, -0.41421356237309503, 2.414213562373095]) {
    const arc = bulgeToArc([0, 0], [100, 0], b);
    assert.ok(arc, `bulgeToArc failed for ${b}`);
    const bBack = arcToBulge([arc.cx, arc.cy], [0, 0], [100, 0], b > 0);
    near(bBack, b, 1e-9, "arcToBulge round-trip");
  }

  // Semicircle from (0,0) to (100,0) with bulge=1 bows DOWN to (50,-50)
  const semiPts = samplePolyline([[0, 0, 1], [100, 0]], false, { maxSegAngle: Math.PI / 36 });
  assert.ok(semiPts.some((p) => Math.abs(p[0] - 50) < 0.2 && Math.abs(p[1] + 50) < 0.2));
  const minY = Math.min(...semiPts.map((p) => p[1]));
  near(minY, -50, 1e-6);

  // Arc & Ellipse & Spline & Wall sampling
  const arcPts = sampleArc({ cx: 0, cy: 0, r: 10, startAngle: 0, endAngle: Math.PI / 2 });
  near(arcPts[0][0], 10, 1e-9);
  near(arcPts.at(-1)[1], 10, 1e-9);

  const elPts = sampleEllipse({ cx: 5, cy: 5, mx: 10, my: 0, ratio: 0.5, startParam: 0, endParam: Math.PI });
  near(elPts[0][0], 15, 1e-9);
  near(elPts.at(-1)[0], -5, 1e-9);
  assert.ok(Math.max(...elPts.map((p) => p[1])) <= 10.0001);

  const splPts = sampleSpline({ controlPts: [[0, 0], [10, 20], [20, 20], [30, 0]], degree: 3, closed: false });
  assert.ok(splPts.length > 10);
  near(splPts[0][0], 0, 1e-9);
  near(splPts.at(-1)[0], 30, 1e-9);

  const wallPolys = wallToPolygons({
    pts: [[0, 0], [100, 0], [100, 100]],
    thickness: 10,
    justification: "center",
  });
  assert.equal(wallPolys.length, 1);
  assert.ok(wallPolys[0].length >= 6);

  // Exact intersections
  const sHit = intersectSegments([0, 0], [10, 10], [0, 10], [10, 0]);
  near(sHit[0], 5, 1e-9);
  near(sHit[1], 5, 1e-9);

  const lcHits = intersectLineCircle([-20, 0], [20, 0], [0, 0], 10);
  assert.equal(lcHits.length, 2);
  near(lcHits[0][0], -10, 1e-9);
  near(lcHits[1][0], 10, 1e-9);

  const ccHits = intersectCircleCircle([0, 0], 10, [10, 0], 10);
  assert.equal(ccHits.length, 2);
  near(ccHits[0][0], 5, 1e-9);
  near(Math.abs(ccHits[0][1]), Math.sqrt(75), 1e-9);

  const eHits = entityIntersections(
    { type: "LINE", x1: -15, y1: 0, x2: 15, y2: 0 },
    { type: "ARC", cx: 0, cy: 0, r: 10, startAngle: -Math.PI / 4, endAngle: Math.PI / 4 }
  );
  assert.equal(eHits.length, 1);
  near(eHits[0][0], 10, 1e-9);

  // Move, Copy, Rotate, Mirror, Scale
  const poly = { id: "p1", type: "LWPOLYLINE", layer: "0", pts: [[0, 0, 1], [10, 0], [10, 5], [0, 5]], closed: true };
  const moved = moveEntity(poly, 100, 200);
  near(moved.pts[0][0], 100, 1e-9);
  near(moved.pts[0][2], 1, 1e-9);
  const copied = copyEntity(poly, 5, 5);
  assert.notEqual(copied.id, poly.id);
  const rotated = rotateEntity({ type: "ARC", cx: 10, cy: 0, r: 5, startAngle: 0, endAngle: Math.PI / 2 }, [0, 0], Math.PI / 2);
  near(rotated.cx, 0, 1e-9);
  near(rotated.cy, 10, 1e-9);
  near(rotated.startAngle, Math.PI / 2, 1e-9);
  const mirrored = mirrorEntity(poly, [0, 0], [1, 0]);
  near(mirrored.pts[2][1], -5, 1e-9);
  near(mirrored.pts[0][2], -1, 1e-9, "mirror negates bulge");
  const scaled = scaleEntity({ type: "CIRCLE", cx: 10, cy: 10, r: 5 }, [0, 0], 3);
  near(scaled.cx, 30, 1e-9);
  near(scaled.r, 15, 1e-9);

  // Offset (Line, Circle, Closed LWPOLYLINE, Bulged LWPOLYLINE)
  const offRectIn = offsetEntity(
    { id: "r", type: "LWPOLYLINE", pts: [[0, 0], [100, 0], [100, 50], [0, 50]], closed: true },
    10,
    [50, 25]
  );
  assert.ok(offRectIn);
  near(Math.min(...offRectIn.pts.map((p) => p[0])), 10, 1e-9);
  near(Math.max(...offRectIn.pts.map((p) => p[0])), 90, 1e-9);
  near(Math.max(...offRectIn.pts.map((p) => p[1])), 40, 1e-9);

  const offBulge = offsetEntity(
    { id: "rb", type: "LWPOLYLINE", pts: [[0, 0, 1], [100, 0], [100, 100], [0, 100]], closed: true },
    10,
    [50, -60] // outside
  );
  assert.ok(offBulge);
  const arcSeg = bulgeToArc(offBulge.pts[0], offBulge.pts[1], offBulge.pts[0][2]);
  near(arcSeg.r, 60, 1e-6);

  // Trim & Extend
  const lineToTrim = { id: "lt", type: "LINE", x1: 0, y1: 0, x2: 100, y2: 0 };
  const cutters = [
    { id: "c1", type: "LINE", x1: 30, y1: -10, x2: 30, y2: 10 },
    { id: "c2", type: "LINE", x1: 70, y1: -10, x2: 70, y2: 10 },
  ];
  const trimmedMiddle = trimEntity(lineToTrim, [50, 0], cutters);
  assert.equal(trimmedMiddle.length, 2);
  near(trimmedMiddle[0].x2, 30, 1e-9);
  near(trimmedMiddle[1].x1, 70, 1e-9);

  const circleTrim = trimEntity({ id: "ct", type: "CIRCLE", cx: 0, cy: 0, r: 10 }, [0, 10], [
    { id: "lx", type: "LINE", x1: -20, y1: 0, x2: 20, y2: 0 },
  ]);
  assert.equal(circleTrim.length, 1);
  assert.equal(circleTrim[0].type, "ARC");
  near(circleTrim[0].startAngle, Math.PI, 1e-9);
  near(circleTrim[0].endAngle, 0, 1e-9);

  const extended = extendEntity(
    { id: "ex", type: "LINE", x1: 0, y1: 0, x2: 40, y2: 0 },
    [39, 0],
    [{ id: "bd", type: "LINE", x1: 100, y1: -20, x2: 100, y2: 20 }]
  );
  assert.ok(extended);
  near(extended.x2, 100, 1e-9);

  // Fillet (R=0 and R=10) & Chamfer
  const f1 = { id: "f1", type: "LINE", x1: 0, y1: 0, x2: 120, y2: 0 };
  const f2 = { id: "f2", type: "LINE", x1: 100, y1: -20, x2: 100, y2: 100 };
  const fillet0 = filletEntities(f1, f2, 0, { pick1: [10, 0], pick2: [100, 80] });
  near(fillet0.entities[0].x2, 100, 1e-9);
  near(fillet0.entities[1].y1, 0, 1e-9);

  const fillet10 = filletEntities(f1, f2, 10, { pick1: [10, 0], pick2: [100, 80] });
  assert.ok(fillet10.arc);
  near(fillet10.arc.cx, 90, 1e-9);
  near(fillet10.arc.cy, 10, 1e-9);
  near(fillet10.arc.r, 10, 1e-9);
  near(fillet10.entities[0].x2, 90, 1e-9);
  near(fillet10.entities[2].y1, 10, 1e-9);

  const chf = chamferEntities(
    { id: "c1", type: "LINE", x1: 0, y1: 0, x2: 100, y2: 0 },
    { id: "c2", type: "LINE", x1: 100, y1: 0, x2: 100, y2: 100 },
    10,
    20,
    { pick1: [20, 0], pick2: [100, 80] }
  );
  assert.ok(chf.chamferLine);
  near(chf.chamferLine.x1, 90, 1e-9);
  near(chf.chamferLine.y1, 0, 1e-9);
  near(chf.chamferLine.x2, 100, 1e-9);
  near(chf.chamferLine.y2, 20, 1e-9);

  // Stretch, Explode, Join
  const stretched = stretchEntities(
    [{ id: "s1", type: "LWPOLYLINE", pts: [[0, 0], [100, 0], [100, 50], [0, 50]], closed: true }],
    { minX: 80, minY: -10, maxX: 120, maxY: 60 },
    [25, 0]
  );
  near(stretched[0].pts[1][0], 125, 1e-9);
  near(stretched[0].pts[0][0], 0, 1e-9);

  const explodedPoly = explodeEntity({ id: "ep", type: "LWPOLYLINE", pts: [[0, 0], [10, 0, 1], [10, 10]], closed: false });
  assert.equal(explodedPoly.length, 2);
  assert.equal(explodedPoly[0].type, "LINE");
  assert.equal(explodedPoly[1].type, "ARC");
  const rejoined = joinEntities(explodedPoly, 1e-4);
  assert.equal(rejoined.length, 1);
  assert.equal(rejoined[0].type, "LWPOLYLINE");
  near(rejoined[0].pts[1][2], 1, 1e-9);

  // Grips
  const circleGrips = getEntityGrips({ type: "CIRCLE", cx: 0, cy: 0, r: 10 });
  assert.equal(circleGrips.length, 5);
  const resizedCircle = applyGripDrag({ type: "CIRCLE", cx: 0, cy: 0, r: 10 }, 1, [25, 0]);
  near(resizedCircle.r, 25, 1e-9);

  // Topological Enclosed Room Finder (2 rooms + island column + stub + micro-gap)
  const planEntities = [
    // Outer rectangle 0..20 x 0..10
    { id: "w1", type: "LINE", layer: "A-WALL", x1: 0, y1: 0, x2: 20, y2: 0 },
    { id: "w2", type: "LINE", layer: "A-WALL", x1: 20, y1: 0, x2: 20, y2: 10 },
    { id: "w3", type: "LINE", layer: "A-WALL", x1: 20, y1: 10, x2: 0, y2: 10 },
    { id: "w4", type: "LINE", layer: "A-WALL", x1: 0, y1: 10, x2: 0, y2: 0.02 }, // 0.02 gap!
    // Partition at x=12
    { id: "w5", type: "LINE", layer: "A-WALL", x1: 12, y1: 0, x2: 12, y2: 10 },
    // Dangling stub inside room 1
    { id: "stub", type: "LINE", layer: "A-WALL", x1: 0, y1: 5, x2: 3, y2: 5 },
    // Interior column island inside room 1: 4..6 x 3..5 (area = 4)
    { id: "col", type: "LWPOLYLINE", layer: "A-WALL", pts: [[4, 3], [6, 3], [6, 5], [4, 5]], closed: true },
    // Hidden layer divider that MUST be ignored
    { id: "hid", type: "LINE", layer: "HIDDEN", x1: 16, y1: 0, x2: 16, y2: 10 },
  ];
  const lmRoom = buildLayerMap([
    { name: "A-WALL", on: true, frozen: false },
    { name: "HIDDEN", on: false, frozen: false },
  ]);
  const room1 = findEnclosedRoom(planEntities, [2, 2], { layerMap: lmRoom, gapTol: 0.05 });
  assert.ok(room1, "should find Room 1 across tiny 0.02 gap");
  assert.equal(room1.holes.length, 1, "should detect interior column hole");
  near(room1.area, 12 * 10 - 4, 0.2, "Room 1 net area = 120 - 4 = 116");

  const room2 = findEnclosedRoom(planEntities, [15, 5], { layerMap: lmRoom, gapTol: 0.05 });
  assert.ok(room2);
  near(room2.area, 8 * 10, 0.2, "Room 2 area = 80 (hidden layer ignored)");

  const outside = findEnclosedRoom(planEntities, [50, 50], { layerMap: lmRoom, gapTol: 0.05 });
  assert.equal(outside, null);
}
console.log("2. cadMath.js ok");

// ── 3. cadSpatial.js ──────────────────────────────────────────────────────────
{
  // Arc extrema bbox check (45°..135° on r=10 reaches y=+10 at 90°)
  const arcBb = entityBBox({ type: "ARC", cx: 0, cy: 0, r: 10, startAngle: Math.PI / 4, endAngle: (3 * Math.PI) / 4 });
  near(arcBb.maxY, 10, 1e-9);
  near(arcBb.minY, 10 * Math.SQRT1_2, 1e-9);

  // Bulge extrema bbox check
  const bulgeBb = entityBBox({ type: "LWPOLYLINE", pts: [[0, 0, 1], [100, 0]], closed: false });
  near(bulgeBb.minY, -50, 1e-9);

  // Rotated ellipse analytical bbox check
  const elBb = entityBBox({ type: "ELLIPSE", cx: 0, cy: 0, mx: 10, my: 0, ratio: 0.5, startParam: 0, endParam: Math.PI * 2 });
  near(elBb.minX, -10, 1e-9);
  near(elBb.maxY, 5, 1e-9);

  const idx = new CadSpatialIndex();
  idx.rebuild([]); // empty safety
  assert.deepEqual(idx.queryBBox(0, 0, 10, 10), []);

  const ents = [
    { id: "e1", type: "LINE", layer: "0", x1: 0, y1: 100, x2: 100, y2: 0 }, // diagonal whose bbox overlaps [0,0,20,20] without crossing it!
    { id: "e2", type: "LWPOLYLINE", layer: "0", pts: [[10, 10], [30, 10], [30, 30], [10, 30]], closed: true },
    { id: "e3", type: "CIRCLE", layer: "OFF", cx: 20, cy: 20, r: 5 },
  ];
  const lm = buildLayerMap([{ name: "0", on: true }, { name: "OFF", on: false }]);
  idx.rebuild(ents);

  // Window vs Crossing on [5, 5, 35, 35]
  const winSel = idx.selectMarquee({ minX: 5, minY: 5, maxX: 35, maxY: 35 }, "window", lm);
  assert.deepEqual(winSel.map((e) => e.id), ["e2"]);

  // Crossing on [0, 0, 20, 20]: must NOT include diagonal e1! Must include e2, skip OFF e3
  const crossSel = idx.selectMarquee({ minX: 0, minY: 0, maxX: 20, maxY: 20 }, "crossing", lm);
  assert.deepEqual(crossSel.map((e) => e.id), ["e2"]);

  const hit = idx.hitTest(10, 20, 1, lm);
  assert.equal(hit?.id, "e2");
  assert.equal(idx.hitTest(25, 20, 1, lm), null);
}
console.log("3. cadSpatial.js ok");

// ── 4. cadOsnap.js ────────────────────────────────────────────────────────────
{
  const ents = [
    { id: "l1", type: "LINE", layer: "0", x1: 0, y1: 0, x2: 100, y2: 0 },
    { id: "l2", type: "LINE", layer: "0", x1: 50, y1: -50, x2: 50, y2: 50 },
    { id: "c1", type: "CIRCLE", layer: "0", cx: 200, cy: 0, r: 20 },
  ];
  const idx = new CadSpatialIndex().rebuild(ents);
  const lm = buildLayerMap([{ name: "0", on: true }]);

  assert.equal(OSNAP_MODES.length, 8);
  assert.ok(DEFAULT_OSNAP_MODES.includes("endpoint"));

  // Endpoint beats midpoint/nearest
  const ep = findOsnap(idx, ents, {}, lm, [1, 1], 5, OSNAP_MODES);
  assert.equal(ep.mode, "endpoint");
  near(ep.pt[0], 0, 1e-9);
  near(ep.pt[1], 0, 1e-9);

  // Intersection at (50, 0) beats midpoint (50, 0) or both coincide — check intersection priority
  const inter = findOsnap(idx, ents, {}, lm, [51, 1], 5, ["intersection", "midpoint"]);
  assert.equal(inter.mode, "intersection");
  near(inter.pt[0], 50, 1e-9);

  // Center & Quadrant on circle
  const cen = findOsnap(idx, ents, {}, lm, [201, -1], 5, ["center"]);
  assert.equal(cen.mode, "center");
  near(cen.pt[0], 200, 1e-9);

  const quad = findOsnap(idx, ents, {}, lm, [200, 21], 5, ["quadrant"]);
  assert.equal(quad.mode, "quadrant");
  near(quad.pt[1], 20, 1e-9);

  // Perpendicular from prevPt (25, 40) onto l1 (y=0)
  const perp = findOsnap(idx, ents, {}, lm, [26, 1], 5, ["perpendicular"], [25, 40]);
  assert.equal(perp.mode, "perpendicular");
  near(perp.pt[0], 25, 1e-9);
  near(perp.pt[1], 0, 1e-9);

  // Extension past (100, 0) along l1
  const ext = findOsnap(idx, ents, {}, lm, [110, 1], 5, ["extension"]);
  assert.equal(ext.mode, "extension");
  near(ext.pt[0], 110, 1e-9);
  near(ext.pt[1], 0, 1e-9);

  // Nearest fallback
  const nr = findOsnap(idx, ents, {}, lm, [17, 1], 5, ["nearest"]);
  assert.equal(nr.mode, "nearest");
  near(nr.pt[0], 17, 1e-9);
  near(nr.pt[1], 0, 1e-9);

  // Ortho & Polar & Grid & Coord parsing
  const ortho = applyOrthoPolar([0, 0], [100, 12], { ortho: true });
  assert.equal(ortho.locked, true);
  near(ortho.pt[1], 0, 1e-9);

  const polar = applyOrthoPolar([0, 0], [100, 99], { polar: true, polarStepDeg: 45, angleTolDeg: 5 });
  assert.equal(polar.locked, true);
  assert.equal(polar.angleDeg, 45);
  near(polar.pt[0], polar.pt[1], 1e-9);

  assert.deepEqual(applyGridSnap([14.2, 26.8], 5), [15, 25]);

  const absPt = parseCoordinateInput("100,250", [0, 0], "mm");
  assert.deepEqual(absPt.pt, [100, 250]);
  const relPt = parseCoordinateInput("@500,-200", [100, 250], "mm");
  assert.deepEqual(relPt.pt, [600, 50]);
  const polPt = parseCoordinateInput("@1000<90", [100, 250], "mm");
  near(polPt.pt[0], 100, 1e-9);
  near(polPt.pt[1], 1250, 1e-9);
  const scalarPt = parseCoordinateInput("2m", [100, 250], "mm", [1, 0]);
  near(scalarPt.pt[0], 2100, 1e-9);
  near(scalarPt.pt[1], 250, 1e-9);
}
console.log("4. cadOsnap.js ok");

// ── 5. cadMetrics.js & shapeMetrics.js cad_world ──────────────────────────────
{
  const unitsM = {
    code: "m",
    meters_per_unit: 1,
    detail_regions: [{ id: "det1", label: "1:50 Detail", minX: 100, minY: 0, maxX: 150, maxY: 50, scale_multiplier: 0.5 }],
  };

  // Circle exact pi*r^2 & 2*pi*r
  const mCir = measureCadEntity({ type: "CIRCLE", cx: 10, cy: 10, r: 5 }, unitsM);
  near(mCir.area_m2, Math.PI * 25, 1e-8);
  near(mCir.length_m, 2 * Math.PI * 5, 1e-8);
  near(mCir.area_sf, Math.PI * 25 * SQFT_PER_M2, 1e-6);

  // Arc exact r*theta
  const mArc = measureCadEntity({ type: "ARC", cx: 0, cy: 0, r: 4, startAngle: 0, endAngle: Math.PI / 2 }, unitsM);
  near(mArc.length_m, 2 * Math.PI, 1e-9);

  // Ellipse exact pi*a*b and circumference (check circle case a=b=5 and eccentric 6x3 via Ramanujan)
  const mEll = measureCadEntity({ type: "ELLIPSE", cx: 0, cy: 0, mx: 6, my: 0, ratio: 0.5, startParam: 0, endParam: Math.PI * 2 }, unitsM);
  near(mEll.area_m2, Math.PI * 6 * 3, 1e-8);
  const a = 6, b = 3, h = ((a - b) / (a + b)) ** 2;
  const ram = Math.PI * (a + b) * (1 + (3 * h) / (10 + Math.sqrt(4 - 3 * h)));
  near(mEll.length_m, ram, 1e-6);

  // Exact Bulge-Arc Area: 10x4 rectangle + outward semicircle (r=5, bulge=+1) - inward semicircle (r=2, bulge=-1 on top)
  // Bottom edge (0,0)->(10,0) bulge=+1 adds 0.5*pi*25. Top edge (10,4)->(0,4) bulge=+1? Wait: CCW ring top edge goes (10,4)->(0,4);
  // inward bulge is bulge=-1 (CW). Wait: 0.5 * 2^2 * (-pi - 0) = -2*pi! Let's use r=5 on bottom (0..10), and test!
  const mBulge = measureCadEntity({
    type: "LWPOLYLINE",
    pts: [[0, 0, 1], [10, 0], [10, 4], [0, 4]],
    closed: true,
  }, unitsM);
  near(mBulge.area_m2, 40 + 0.5 * Math.PI * 25, 1e-8);
  near(mBulge.length_m, 4 + 10 + 4 + Math.PI * 5, 1e-8);

  // HATCH with interior island hole
  const mHatch = measureCadEntity({
    type: "HATCH",
    loops: [
      [[0, 0], [10, 0], [10, 10], [0, 10]],
      [[3, 3], [5, 3], [5, 5], [3, 5]],
    ],
  }, unitsM);
  near(mHatch.area_m2, 96, 1e-8);
  near(mHatch.length_m, 40 + 8, 1e-8);

  // WALL gross vs net minus openings
  const mWall = measureCadEntity({
    type: "WALL",
    pts: [[0, 0], [10, 0]],
    thickness: 0.2,
    height: 3,
    openings: [{ offset: 2, width: 1, height: 2, sill: 0, kind: "door" }],
  }, unitsM);
  near(mWall.length_m, 10, 1e-9);
  near(mWall.wall_sf, 30 * SQFT_PER_M2, 1e-6);
  near(mWall.openings_sf, 2 * SQFT_PER_M2, 1e-6);
  near(mWall.wall_sf_net, 28 * SQFT_PER_M2, 1e-6);

  // Detail region scale multiplier (0.5 => length * 0.5, area * 0.25)
  const mDet = measureCadEntity({
    type: "LWPOLYLINE",
    pts: [[110, 10], [120, 10], [120, 20], [110, 20]],
    closed: true,
  }, unitsM);
  assert.equal(mDet.detail_region_id, "det1");
  near(mDet.scale_multiplier, 0.5, 1e-9);
  near(mDet.length_m, 40 * 0.5, 1e-9);
  near(mDet.area_m2, 100 * 0.25, 1e-9);

  // buildTakeoffShapeFromCadEntities + shapeMetrics.computeShapeMetrics(shape) + syncTakeoffShapeWithCadEntity
  const scene = {
    sheet_id: "plan.cad",
    frame: { minX: 0, minY: 0, maxX: 100, maxY: 100 },
    viewport: { logical_w: 1000, logical_h: 1000 },
    units: { code: "ft", meters_per_unit: 0.3048, detail_regions: [] },
  };
  const cirEnt = { id: "cir-1", type: "CIRCLE", cx: 50, cy: 50, r: 10 };
  const shape = buildTakeoffShapeFromCadEntities(cirEnt, scene, { id: "cond-1", measure_kind: "area" });
  assert.ok(shape.cad_world);
  near(shape.computed.area_sf, Math.PI * 100, 1e-6);
  // Passing dummy/zero raster dims proves shapeMetrics delegates strictly to cad_world!
  const recomputed = computeShapeMetrics(shape, { w: 1, h: 1 }, 0, { id: "cond-1", pitch_rise: 5 });
  near(recomputed.plan_sf, Math.PI * 100, 1e-6);
  near(recomputed.area_sf, Math.PI * 100 * Math.sqrt(1 + (5 / 12) ** 2), 1e-5);

  const synced = syncTakeoffShapeWithCadEntity(shape, { ...cirEnt, r: 20 }, scene, { id: "cond-1", measure_kind: "area" });
  near(synced.computed.area_sf, Math.PI * 400, 1e-6);
  assert.equal(needsMetrics({ measure_role: "floor_area", cad_world: shape.cad_world }), true);
  assert.equal(needsMetrics({ measure_role: "floor_area", cad_world: shape.cad_world, computed: { area_sf: 0 } }), false);
}
console.log("5. cadMetrics.js & shapeMetrics cad_world ok");

// ── 6. cadCommands.js & cadHistory.js ─────────────────────────────────────────
{
  assert.equal(resolveCommandAlias("L"), "LINE");
  assert.equal(resolveCommandAlias("pl"), "PLINE");
  assert.equal(resolveCommandAlias("rec"), "RECTANG");
  assert.equal(resolveCommandAlias("CHA"), "CHAMFER");
  assert.ok(suggestCommands("D").some((c) => c.name === "DIM"));
  assert.ok(Object.keys(CAD_COMMANDS).length >= 30);

  let scene = {
    schema: "ibk-cad-scene/1",
    sheet_id: "s1.cad",
    rev: 1,
    units: { code: "mm", meters_per_unit: 0.001, detail_regions: [] },
    grid: { spacing: 100, major_every: 5, visible: true },
    layers: [{ name: "0", aci: 7, color: null, on: true, frozen: false, locked: false, is_base: true }],
    blocks: {},
    entities: [],
  };
  const hist = new CadHistory();
  const cmd = new CadCommandEngine();

  // Draw PLINE with Arc toggle + Close
  cmd.start("PL", { activeLayer: "0" });
  cmd.point([0, 0]);
  cmd.point([100, 0]);
  cmd.text("A"); // Arc mode
  cmd.point([100, 100]);
  const prev = cmd.preview([50, 100]);
  assert.equal(prev.entities.length, 1);
  const donePl = cmd.text("C");
  assert.ok(donePl.commit?.add?.length === 1);
  assert.equal(donePl.commit.add[0].type, "LWPOLYLINE");
  assert.equal(donePl.commit.add[0].closed, true);
  near(donePl.commit.add[0].pts[1][2], 1, 1e-9);

  // Record in history -> undo -> redo
  ({ scene } = hist.record(scene, donePl.commit, donePl.commit.label));
  assert.equal(scene.entities.length, 1);

  // Spacebar repeat repeats PLINE
  const rep = cmd.text("");
  assert.equal(rep.state.activeCommand, "PLINE");
  cmd.cancel();
  assert.equal(cmd.state.activeCommand, "SELECT");

  // Draw LINE with U vertex undo + @1000<0 coordinate input
  cmd.start("L");
  cmd.point([0, 0]);
  cmd.point([500, 500]);
  cmd.text("U"); // remove (500, 500)
  assert.equal(cmd.state.points.length, 1);
  cmd.text("@1000<0");
  const doneLine = cmd.text("");
  assert.equal(doneLine.commit.add.length, 1);
  near(doneLine.commit.add[0].x2, 1000, 1e-9);
  ({ scene } = hist.record(scene, doneLine.commit, doneLine.commit.label));
  assert.equal(scene.entities.length, 2);

  // DIST & AREA inquiry
  cmd.start("DI");
  cmd.point([0, 0]);
  const distRes = cmd.point([3000, 4000]);
  assert.equal(distRes.action.type, "inquiry:dist");
  near(distRes.action.distance, 5000, 1e-9);

  // Noun-verb MOVE then History Undo/Redo + Layer Op Undo/Redo + mergeCadPatches
  const entId = scene.entities[1].id;
  cmd.start("M", { selectedIds: [entId] });
  cmd.point([0, 0]);
  const mvRes = cmd.point([200, 300], { entities: scene.entities, layerMap: scene.layers });
  ({ scene } = hist.record(scene, mvRes.commit, mvRes.commit.label));
  near(scene.entities[1].x1, 200, 1e-9);

  const layerRes = hist.record(scene, { layer_ops: [{ op: "upsert", name: "A-WALL", layer: { name: "A-WALL", aci: 1, on: true, frozen: false, locked: false } }] }, "Add layer");
  scene = layerRes.scene;
  assert.equal(scene.layers.length, 2);

  // Undo layer + undo move
  const u1 = hist.undo(scene);
  scene = u1.scene;
  assert.equal(scene.layers.length, 1);

  const u2 = hist.undo(scene);
  scene = u2.scene;
  near(scene.entities[1].x1, 0, 1e-9);

  // Redo move
  const r2 = hist.redo(scene);
  scene = r2.scene;
  near(scene.entities[1].x1, 200, 1e-9);

  // Merge patches check
  const merged = mergeCadPatches([
    { add: [{ id: "x1", type: "LINE", x1: 0, y1: 0, x2: 1, y2: 1 }] },
    { update: [{ id: "x1", x2: 10 }] },
    { delete: ["old1"] },
  ]);
  assert.equal(merged.add.length, 1);
  assert.equal(merged.add[0].x2, 10);
  assert.deepEqual(merged.delete, ["old1"]);
  const patched = applyCadPatch(scene, merged);
  assert.ok(patched.entities.some((e) => e.id === "x1" && e.x2 === 10));
}
console.log("6. cadCommands.js & cadHistory.js ok");

// ── 7. Extended edge cases: reflex bulges, blocks, all Draw/Modify/Takeoff cmds, & totals.js ──
{
  // Reflex bulge (> 180° CCW arc, bulge = tan(270°/4) = tan(67.5°))
  const reflexB = Math.tan((3 * Math.PI) / 8);
  const unitsM = { code: "m", meters_per_unit: 1, detail_regions: [] };
  // Chord (0,0)->(2,0) with center at (0,0)? No, chord length=2: r = 2*(1+b^2)/(4*b)
  const arcR = bulgeToArc([0, 0], [2, 0], reflexB);
  const mRef = measureCadEntity({ type: "LWPOLYLINE", pts: [[0, 0, reflexB], [2, 0]], closed: true }, unitsM);
  const expectedArea = 0.5 * arcR.r * arcR.r * (arcR.theta - Math.sin(arcR.theta));
  near(mRef.area_m2, expectedArea, 1e-8, "reflex bulge >180 deg exact area");
  near(mRef.length_m, arcR.r * arcR.theta + 2, 1e-8, "reflex bulge perimeter");

  // BLOCK + INSERT expand + tight bbox + explode + layer 0 / BYBLOCK
  const blocks = {
    DOOR_1: {
      base: [0, 0],
      entities: [
        { type: "LINE", layer: "0", aci: 0, x1: 0, y1: 0, x2: 0, y2: 10 },
        { type: "ARC", layer: "0", aci: 0, cx: 0, cy: 0, r: 10, startAngle: 0, endAngle: Math.PI / 2 },
      ],
    },
  };
  const ins = { id: "ins-1", type: "INSERT", layer: "A-DOOR", aci: 3, block: "DOOR_1", x: 100, y: 200, sx: 2, sy: 2, rotation: 90 };
  const insBb = entityBBox(ins, blocks);
  // Rotated 90° CCW & scaled 2x: (0..20, 0..20) becomes (-20..0, 0..20) around (100,200) -> [80..100, 200..220]
  near(insBb.minX, 80, 1e-8);
  near(insBb.maxX, 100, 1e-8);
  near(insBb.minY, 200, 1e-8);
  near(insBb.maxY, 220, 1e-8);
  const exIns = explodeEntity(ins, blocks);
  assert.equal(exIns.length, 2);
  assert.equal(exIns[0].layer, "A-DOOR");
  assert.equal(resolveEntityColor(exIns[0], null, true, ins), "#00FF00");

  // Wall room detection: 4 thick WALL entities enclosing a 10x10 centerline with thickness 1 -> clear interior 9x9 = 81
  const wallRoomEnts = [
    { id: "wa1", type: "WALL", layer: "0", pts: [[0, 0], [10, 0]], thickness: 1, justification: "center" },
    { id: "wa2", type: "WALL", layer: "0", pts: [[10, 0], [10, 10]], thickness: 1, justification: "center" },
    { id: "wa3", type: "WALL", layer: "0", pts: [[10, 10], [0, 10]], thickness: 1, justification: "center" },
    { id: "wa4", type: "WALL", layer: "0", pts: [[0, 10], [0, 0]], thickness: 1, justification: "center" },
  ];
  const interiorRoom = findEnclosedRoom(wallRoomEnts, [5, 5]);
  assert.ok(interiorRoom);
  near(interiorRoom.area, 81, 1e-6, "WALL double-line clear interior area = 81");

  // Command suite coverage: REC, C, A, EL, POL, H, T, MT, DIM, W, CO, RO, MI, SC, O, TR, EX, F, CHA, S, J, E, AA, BIND, ROOM, SIMILAR
  const eng = new CadCommandEngine();
  let sc = {
    schema: "ibk-cad-scene/1",
    sheet_id: "s2.cad",
    rev: 1,
    frame: { minX: 0, minY: 0, maxX: 100, maxY: 100 },
    viewport: { logical_w: 1000, logical_h: 1000 },
    units: { code: "ft", meters_per_unit: 0.3048, detail_regions: [] },
    layers: [{ name: "0", aci: 7, on: true, frozen: false, locked: false }],
    blocks,
    entities: [],
  };
  const runCmd = (fn) => {
    const r = fn();
    if (r?.commit) sc = applyCadPatch(sc, r.commit);
    return r;
  };
  eng.start("REC"); eng.point([0, 0]); runCmd(() => eng.point([20, 10]));
  eng.start("C"); eng.point([50, 50]); runCmd(() => eng.text("5"));
  eng.start("A"); eng.point([0, 50]); eng.point([5, 55]); runCmd(() => eng.point([10, 50]));
  eng.start("EL"); eng.point([30, 30]); eng.point([40, 30]); runCmd(() => eng.point([35, 33]));
  eng.start("POL"); eng.text("6"); eng.point([70, 70]); runCmd(() => eng.text("5"));
  eng.start("T"); eng.point([10, 10]); runCmd(() => eng.text("ROOM 101"));
  eng.start("MT"); eng.point([10, 20]); eng.point([30, 25]); runCmd(() => eng.text("NOTE A"));
  eng.start("DIM"); eng.point([0, 0]); eng.point([20, 0]); runCmd(() => eng.point([10, -5]));
  eng.start("W"); eng.text("T"); eng.text("0.5"); eng.point([0, 20]); eng.point([20, 20]); runCmd(() => eng.text(""));
  assert.equal(sc.entities.length, 9);

  // OFFSET command through CadCommandEngine
  eng.start("O");
  eng.text("1");
  eng.point([10, 0], { entities: sc.entities, layerMap: sc.layers, tolWorld: 0.5 });
  const offCmdRes = runCmd(() => eng.point([10, 5], { entities: sc.entities, layerMap: sc.layers }));
  assert.equal(offCmdRes.commit.add.length, 1);

  // HATCH inside the RECTANG [0,0]..[20,10] (using clean sub-scene without overlapping offset)
  const rectOnly = [sc.entities[0]];
  eng.start("H");
  const hatchRes = runCmd(() => eng.point([10, 5], { entities: rectOnly, layerMap: sc.layers, blocks: sc.blocks }));
  assert.equal(hatchRes.commit.add[0].type, "HATCH");

  // ROOM takeoff action
  eng.start("ROOM");
  const roomRes = eng.point([10, 5], { entities: rectOnly, layerMap: sc.layers, blocks: sc.blocks });
  assert.equal(roomRes.action.type, "takeoff:room");
  near(roomRes.action.room.area, 200, 1e-6);

  // AREA inquiry
  eng.start("AA");
  eng.point([0, 0]); eng.point([10, 0]); eng.point([10, 5]); eng.point([0, 5]);
  const areaRes = eng.text("", { units: sc.units });
  assert.equal(areaRes.action.type, "inquiry:area");
  near(areaRes.action.area, 50, 1e-9);

  // BIND & SIMILAR actions
  const rectId = sc.entities[0].id;
  const bindRes = eng.start("BIND", { selectedIds: [rectId] });
  assert.equal(bindRes.action.type, "takeoff:bind");
  const simRes = eng.start("SIMILAR", { selectedIds: [rectId] });
  assert.equal(simRes.action.type, "takeoff:similar");

  // FILLET via command engine
  const lA = { id: "fa", type: "LINE", layer: "0", x1: 200, y1: 0, x2: 210, y2: 0 };
  const lB = { id: "fb", type: "LINE", layer: "0", x1: 210, y1: 0, x2: 210, y2: 10 };
  sc = applyCadPatch(sc, { add: [lA, lB] });
  eng.start("F");
  eng.text("R");
  eng.text("2");
  eng.point([202, 0], { entities: sc.entities, layerMap: sc.layers, tolWorld: 0.5 });
  const filCmd = eng.point([210, 8], { entities: sc.entities, layerMap: sc.layers, tolWorld: 0.5 });
  assert.ok(filCmd.commit?.add?.length === 1 && filCmd.commit.add[0].type === "ARC");

  // shapeMetrics cad_world for linear (with rise/drop + openings_lf + thickness_in) & surface_area (WALL with openings)
  const linShape = buildTakeoffShapeFromCadEntities(
    { id: "ln1", type: "LINE", x1: 0, y1: 0, x2: 20, y2: 0 },
    sc,
    { id: "c-lin", measure_kind: "linear", thickness_in: 6, rise_ft: 3, drop_ft: 2 },
    { measure_role: "linear" }
  );
  linShape.origin = { derived: { openings_lf: 4 } };
  const linMet = computeShapeMetrics(linShape, { w: 1, h: 1 }, 0, { id: "c-lin", thickness_in: 6, rise_ft: 3, drop_ft: 2 });
  // (20 - 4) + 0 (derived suppresses vertical legs!) = 16 LF, border SF = 16 * 6/12 = 8
  near(linMet.perimeter_lf, 16, 1e-6);
  near(linMet.area_sf, 8, 1e-6);

  const wallShape = buildTakeoffShapeFromCadEntities(
    { id: "wl1", type: "WALL", pts: [[0, 0], [10, 0]], thickness: 0.5, height: 9, openings: [{ offset: 2, width: 3, height: 7, sill: 0, kind: "door" }] },
    sc,
    { id: "c-wall", trade: "drywall", measure_kind: "area" },
    { measure_role: "surface_area" }
  );
  near(wallShape.computed.wall_sf, 90, 1e-6);
  near(wallShape.computed.openings_sf, 21, 1e-6);
  near(wallShape.computed.area_sf, 69, 1e-6);
  const zeroWall = computeShapeMetrics({ ...wallShape, height_override: true, height_ft: 0 }, { w: 1, h: 1 }, 0, { height_ft: 10 });
  near(zeroWall.area_sf, 0, 1e-9);

  // Verify totals.js conditionTotals integrates seamlessly with cad_world shapes
  const { conditionTotals } = await import("../frontend/src/lib/totals.js");
  const roomShape = buildTakeoffShapeFromCadEntities(roomRes.action.room, sc, { id: "c-flr", measure_kind: "area" });
  const tot = conditionTotals([{ id: "c-flr", finish_tag: "LVT-1", multiplier: 1 }], [roomShape]);
  near(tot[0].floor_sf, 200, 1e-4);

  // History cap & blocks_upsert / units / grid undo-redo
  const hCap = new CadHistory({ cap: 2 });
  let hs = { entities: [], layers: [{ name: "0", aci: 7 }], blocks: {}, units: { code: "mm", meters_per_unit: 0.001 }, grid: { spacing: 100 } };
  ({ scene: hs } = hCap.record(hs, { blocks_upsert: { B1: { base: [0, 0], entities: [] } }, units: { code: "m", meters_per_unit: 1 }, grid: { spacing: 1 } }, "Cfg1"));
  ({ scene: hs } = hCap.record(hs, { add: [{ id: "e1", type: "LINE", x1: 0, y1: 0, x2: 1, y2: 0 }] }, "Add1"));
  ({ scene: hs } = hCap.record(hs, { add: [{ id: "e2", type: "LINE", x1: 0, y1: 0, x2: 2, y2: 0 }] }, "Add2"));
  assert.equal(hCap.undoStack.length, 2, "history cap enforced at 2");
  ({ scene: hs } = hCap.undo(hs));
  ({ scene: hs } = hCap.undo(hs));
  assert.equal(hs.entities.length, 0);
  // Cfg1 fell off the cap, so canUndo is false
  assert.equal(hCap.canUndo(), false);
}
console.log("7. extended edge cases & totals integration ok");

// ── 8. QA fixes (#38): Z/ZOOM, non-drywall WALL inferMeasureRole, & nextSelectedIds (X->J, TR, SC, E) ──
{
  const scene8 = {
    sheet_id: "qa38.cad",
    frame: { minX: 0, minY: 0, maxX: 100, maxY: 100 },
    viewport: { logical_w: 1000, logical_h: 1000 },
    units: { code: "ft", meters_per_unit: 0.3048, detail_regions: [] },
    layers: [{ name: "0", aci: 7, on: true, frozen: false, locked: false }],
    blocks: {},
  };
  const wallEnt = { id: "wl-p1", type: "WALL", pts: [[0, 0], [10, 0]], thickness: 0.5, height: 9, openings: [{ offset: 2, width: 2, height: 7, sill: 0, kind: "door" }] };

  // Non-drywall WALL bindings (paint, general wall_area, explicit surface_area, linear, volume footprint)
  const paintWall = buildTakeoffShapeFromCadEntities(wallEnt, scene8, { id: "c-pnt", trade: "paint", measure_kind: "area" });
  assert.equal(paintWall.measure_role, "surface_area", "paint trade WALL must infer surface_area");
  near(paintWall.computed.wall_sf, 90, 1e-6);
  near(paintWall.computed.wall_sf_net, 76, 1e-6);

  const genWall = buildTakeoffShapeFromCadEntities(wallEnt, scene8, { id: "c-gen", trade: "general", measure_kind: "area", type: "wall" });
  assert.equal(genWall.measure_role, "surface_area", "general wall condition must infer surface_area");

  const linWall = buildTakeoffShapeFromCadEntities(wallEnt, scene8, { id: "c-lnw", trade: "general", measure_kind: "linear" });
  assert.equal(linWall.measure_role, "linear", "linear WALL condition must infer linear");
  near(linWall.computed.perimeter_lf, 10, 1e-6);

  const volWall = buildTakeoffShapeFromCadEntities(wallEnt, scene8, { id: "c-vol", trade: "concrete", measure_kind: "volume" });
  assert.equal(volWall.measure_role, "floor_area", "volume WALL condition uses horizontal footprint");
  near(volWall.computed.area_sf, 5, 1e-6, "10 x 0.5 horizontal footprint = 5 SF");

  // Z / ZOOM preserves selectedIds & lastCommand and returns action: "zoom_extents"
  assert.equal(resolveCommandAlias("Z"), "ZOOM");
  assert.equal(resolveCommandAlias("zoom extents"), "ZOOM");
  const cmd8 = new CadCommandEngine();
  cmd8.start("L");
  cmd8.cancel();
  const zRes = cmd8.text("Z", { selectedIds: ["keep-1"] });
  assert.equal(zRes.action, "zoom_extents");
  assert.equal(zRes.nextSelectedIds, undefined, "Z/ZOOM leaves cadSelectedIds unchanged");
  assert.equal(cmd8.state.lastCommand, "LINE", "Z/ZOOM keeps previous draw lastCommand");
  assert.deepEqual(cmd8.state.selectedIds, ["keep-1"]);

  // X -> J immediate chain & SC -> TR clean selection via nextSelectedIds
  let ents8 = [
    { id: "rect8", type: "LWPOLYLINE", layer: "0", pts: [[0, 0], [10, 0], [10, 5], [0, 5]], closed: true },
    { id: "cut8", type: "LINE", layer: "0", x1: 5, y1: -5, x2: 5, y2: 10 },
  ];
  const exRes = cmd8.start("X", { entities: ents8, layerMap: scene8.layers, selectedIds: ["rect8"] });
  assert.equal(exRes.commit.add.length, 4);
  assert.deepEqual(exRes.nextSelectedIds, exRes.commit.add.map((e) => e.id));
  ents8 = applyCadPatch({ entities: ents8 }, exRes.commit).entities;

  // Immediate JOIN using nextSelectedIds from EXPLODE
  const jRes = cmd8.start("J", { entities: ents8, layerMap: scene8.layers, selectedIds: exRes.nextSelectedIds });
  assert.equal(jRes.commit.add.length, 1);
  assert.equal(jRes.commit.add[0].type, "LWPOLYLINE");
  assert.equal(jRes.commit.add[0].closed, true);
  assert.deepEqual(jRes.nextSelectedIds, [jRes.commit.add[0].id]);
  ents8 = applyCadPatch({ entities: ents8 }, jRes.commit).entities;

  // SCALE clears nextSelectedIds so immediate TRIM doesn't reuse scaled entity as sole cutter
  cmd8.start("SC", { entities: ents8, layerMap: scene8.layers, selectedIds: ["cut8"] });
  cmd8.point([5, 0], { entities: ents8, layerMap: scene8.layers });
  const scRes = cmd8.text("2", { entities: ents8, layerMap: scene8.layers });
  assert.deepEqual(scRes.nextSelectedIds, []);
  ents8 = applyCadPatch({ entities: ents8 }, scRes.commit).entities;

  const trStart = cmd8.start("TR", { entities: ents8, layerMap: scene8.layers, selectedIds: scRes.nextSelectedIds });
  assert.equal(trStart.state.step, "select_cutters");
  const trReady = cmd8.text("", { entities: ents8, layerMap: scene8.layers });
  assert.equal(trReady.state.step, "pick_target");
  const trExec = cmd8.point([5, 9], { entities: ents8, layerMap: scene8.layers, tolWorld: 0.5 });
  assert.ok(trExec.commit);
  assert.deepEqual(trExec.nextSelectedIds, []);

  // ERASE clears nextSelectedIds
  const eRes = cmd8.start("E", { entities: ents8, layerMap: scene8.layers, selectedIds: ["cut8"] });
  assert.deepEqual(eRes.nextSelectedIds, []);
}
console.log("8. QA fixes (#38: Z/ZOOM, non-drywall WALL, nextSelectedIds) ok");

console.log("\nall cad engine tests passed!");
