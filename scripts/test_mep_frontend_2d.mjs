// Verification of 2D MEP Frontend geometry, heatmap probing, navigation, IDR/USD formatting, and Bahasa Indonesia i18n.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { stageFromHash, tabFromHash } from "../frontend/src/lib/projectNav.js";
import i18n, { LANGUAGE_NAMES, tx } from "../frontend/src/i18n/index.js";
import { computeFloorElevations, formatMepMoney, MEP_SERVICES } from "../frontend/src/suites/mep/mepApi.js";
import {
  addMepRiser,
  addMepRoom,
  addMepRunSegment,
  deleteMepSelection,
  duplicateFloorToTarget,
  probeHeatmapAt,
  snapOrthoPoint,
} from "../frontend/src/suites/mep/mepGeometry.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

// 1. #mep hash routing preserves existing tabs and resolves #mep sub-tabs
assert.deepEqual(stageFromHash("#mep"), { stage: "mep", section: "" });
assert.deepEqual(stageFromHash("#mep/riser"), { stage: "mep", section: "riser" });
assert.deepEqual(stageFromHash("#mep/sld"), { stage: "mep", section: "sld" });
assert.deepEqual(stageFromHash("#mep/issues"), { stage: "mep", section: "issues" });
assert.equal(tabFromHash("#mep/building"), "mep");

// 2. Bahasa Indonesia locale & currency formatting
assert.equal(LANGUAGE_NAMES.id, "Bahasa Indonesia");
const idTable = JSON.parse(fs.readFileSync(path.join(root, "frontend/src/locales/id.json"), "utf8"));
i18n.addResourceBundle("id", "translation", idTable, true, true);
await i18n.changeLanguage("id");
assert.equal(tx("MEP Engineering"), "Teknik MEP");
assert.equal(tx("Riser Schematic"), "Skema Riser");
assert.equal(tx("Push BOM to Estimate"), "Kirim BOM ke Estimasi");
await i18n.changeLanguage("en");

assert.equal(formatMepMoney(1250000, "IDR"), "Rp 1.250.000");
assert.equal(formatMepMoney(-45000, "IDR"), "-Rp 45.000");
assert.equal(formatMepMoney(1234.5, "USD"), "$1,234.50");

// 3. BuildingLevels ground-relative elevation math
assert.deepEqual(
  computeFloorElevations(
    [
      { name: "B1", height_m: 3.5 },
      { name: "L1", height_m: 4.0 },
      { name: "L2", height_m: 3.5 },
    ],
    1,
  ),
  [-3.5, 0, 4.0],
);

// 4. 10 services present + ortho snap + click-to-branch + riser + room + multi-floor copy + delete
assert.equal(MEP_SERVICES.length, 10);
assert.deepEqual(snapOrthoPoint({ x: 100, y: 100 }, { x: 180, y: 112 }, true), { x: 180, y: 100 });
assert.deepEqual(snapOrthoPoint({ x: 100, y: 100 }, { x: 112, y: 180 }, true), { x: 100, y: 180 });

let doc = {
  project: { floors: [{ name: "L1", height_m: 3.5 }, { name: "L2", height_m: 3.5 }] },
  sheets: [{ id: "s1" }, { id: "s2" }],
  sheetFloors: { s1: 0, s2: 1 },
  network: { nodes: [], edges: [] },
  rooms: [],
};
const r1 = addMepRunSegment(doc, { sheetId: "s1", floor: 0, fromNodeId: null, x: 100, y: 100, service: "coldWater" });
const r2 = addMepRunSegment(r1.mechx, { sheetId: "s1", floor: 0, fromNodeId: r1.nodeId, x: 300, y: 100, service: "coldWater" });
assert.equal(r2.mechx.network.nodes.length, 2);
assert.equal(r2.mechx.network.edges.length, 1);

// Branch from midpoint (200, 102) -> splits original edge into 2 + adds tee node
const r3 = addMepRunSegment(r2.mechx, { sheetId: "s1", floor: 0, fromNodeId: null, x: 200, y: 102, service: "coldWater", snapPx: 14 });
assert.equal(r3.mechx.network.nodes.length, 3);
assert.equal(r3.mechx.network.edges.length, 2);

// Add vertical riser from floor 0 to floor 1
const ris = addMepRiser(r3.mechx, { sheetId: "s1", fromFloor: 0, toFloor: 1, x: 100, y: 100, service: "coldWater", snapPx: 14 });
assert.equal(ris.mechx.network.edges.filter((e) => e.kind === "riser").length, 1);

// Add HVAC room & duplicate floor 0 to floor 1
const rm = addMepRoom(ris.mechx, { sheetId: "s1", floor: 0, ax: 10, ay: 10, bx: 90, by: 80, roomType: "office", name: "Office 1" });
assert.equal(rm.mechx.rooms.length, 1);
const dup = duplicateFloorToTarget(rm.mechx, 0, 1, "s2");
assert.equal(dup.rooms.length, 2);
const del = deleteMepSelection(dup, { type: "room", id: rm.roomId });
assert.equal(del.rooms.length, 1);

// 5. Heatmap bilinear interpolation probe
const grid = {
  cols: 2,
  rows: 2,
  cell_px: 100,
  origin_px: [0, 0],
  values: [100, 200, 100, 200],
  samples: [{ node_id: "n1", x: 50, y: 50, kpa: 100 }],
};
const probed = probeHeatmapAt(grid, 50, 50);
assert.ok(probed && Math.abs(probed.kpa - 150) < 1e-6);

console.log("test_mep_frontend_2d: all assertions passed");
