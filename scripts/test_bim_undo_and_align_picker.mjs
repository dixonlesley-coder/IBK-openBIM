// Node unit tests for:
//   1. Unified 3D BIM + MEP Undo/Redo history stack (frontend/src/suites/mep/editor3d/bimHistory3d.js)
//   2. 2-Point Visual Sheet Alignment math & payload builder (frontend/src/suites/mep/sheetAlignmentMath.js)
//   3. Delta-patch updater status, patch-size formatting, and action logic (frontend/src/lib/appUpdater.js)
//   4. Frontend bundle/lazy-route/WASM/UI wiring sanity assertions
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  applyBimElementRemove,
  applyBimElementRestore,
  createHistoryState,
  elementToPatchPayload,
  historyCountsOf,
  pushBimDeleteHistory,
  pushBimPatchHistory,
  pushMepHistory,
  stepRedo,
  stepUndo,
} from "../frontend/src/suites/mep/editor3d/bimHistory3d.js";

import {
  buildSheetAlignmentPayload,
  clickToCanvasPx,
  computeTwoPointAlignmentPreview,
  normalizeAngleDeg,
  parsePagePtHeader,
  parseSheetId,
  sheetImageUrl,
  sheetThumbUrl,
} from "../frontend/src/suites/mep/sheetAlignmentMath.js";

import {
  decideUpdateAction,
  formatPatchSize,
  summarizeUpdatePatch,
  TAURI_CHECK_UPDATES_PATH,
  TAURI_RESTART_PATH,
} from "../frontend/src/lib/appUpdater.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const readSrc = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");

let passed = 0;
const ok = (cond, msg) => {
  assert.ok(cond, msg);
  passed++;
};
const eq = (a, b, msg) => {
  assert.equal(a, b, msg);
  passed++;
};
const deq = (a, b, msg) => {
  assert.deepEqual(a, b, msg);
  passed++;
};
const near = (a, b, msg, tol = 1e-3) => {
  assert.ok(Math.abs(a - b) <= tol, `${msg}: got ${a}, expected ~${b}`);
  passed++;
};

// ── 1. Unified 3D BIM + MEP Undo/Redo History ────────────────────────────────
{
  const hist = createHistoryState(4);
  deq(historyCountsOf(hist), { past: 0, future: 0 }, "empty history starts at 0/0");
  eq(stepUndo(hist), null, "undo on empty returns null");
  eq(stepRedo(hist), null, "redo on empty returns null");

  const mep0 = { network: { nodes: [{ id: "n1", x: 0, y: 0 }], edges: [] } };
  const mep1 = { network: { nodes: [{ id: "n1", x: 10, y: 0 }], edges: [] } };
  pushMepHistory(hist, mep0, mep1);
  // Mutating original objects must not corrupt stored snapshots
  mep0.network.nodes[0].x = 999;

  const colBefore = {
    id: "col_K1",
    kind: "column",
    discipline: "structural",
    name: "Column K1",
    floor_index: 1,
    x_m: 6.0,
    y_m: 8.0,
    width_m: 0.4,
    depth_m: 0.4,
    height_m: 3.5,
    manual_edit: false,
  };
  const colAfter = { ...colBefore, x_m: 6.5, width_m: 0.5, manual_edit: true };
  pushBimPatchHistory(hist, { elemId: "col_K1", beforeElement: colBefore, afterElement: colAfter });

  const wallEl = {
    id: "wall_1",
    kind: "wall",
    discipline: "architectural",
    name: "North Wall",
    floor_index: 1,
    x1_m: 0,
    y1_m: 0,
    x2_m: 8,
    y2_m: 0,
    thickness_m: 0.15,
    height_m: 3.5,
  };
  pushBimDeleteHistory(hist, { elemId: "wall_1", deletedElement: wallEl, deletedIndex: 1 });
  deq(historyCountsOf(hist), { past: 3, future: 0 }, "3 interleaved MEP + BIM actions recorded");

  // Undo 1: BIM delete -> restores wall_1 at index 1
  const u1 = stepUndo(hist);
  eq(u1.entry.kind, "bim_delete", "undo 1 is bim_delete");
  const baseEls = [colAfter, { id: "beam_1", kind: "beam" }];
  const restored = applyBimElementRestore(baseEls, u1.entry.deletedElement, u1.entry.deletedIndex);
  eq(restored.length, 3, "deleted element re-inserted");
  eq(restored[1].id, "wall_1", "deleted element restored at exact original index");

  // Undo 2: BIM patch -> restores col_K1 beforeElement
  const u2 = stepUndo(hist);
  eq(u2.entry.kind, "bim_patch", "undo 2 is bim_patch");
  eq(u2.entry.beforeElement.x_m, 6.0, "beforeElement x_m restored");
  eq(u2.entry.beforeElement.manual_edit, false, "beforeElement manual_edit preserved");
  const patchBody = elementToPatchPayload(u2.entry.beforeElement);
  eq("id" in patchBody, false, "elementToPatchPayload strips immutable id");
  eq(patchBody.width_m, 0.4, "elementToPatchPayload carries geometric fields");
  const afterPatchUndo = applyBimElementRestore(restored, u2.entry.beforeElement);
  eq(afterPatchUndo[0].width_m, 0.4, "applyBimElementRestore replaces element in-place");

  // Undo 3: MEP edit -> restores cloned mep0 (x === 0, not mutated 999)
  const u3 = stepUndo(hist);
  eq(u3.entry.kind, "mep", "undo 3 is mep");
  eq(u3.entry.before.network.nodes[0].x, 0, "mep snapshot isolated from external mutation");
  deq(historyCountsOf(hist), { past: 0, future: 3 }, "all 3 actions in future after undos");

  // Redo all 3
  const r1 = stepRedo(hist);
  eq(r1.entry.kind, "mep", "redo 1 is mep");
  eq(r1.entry.after.network.nodes[0].x, 10, "redo 1 restores after mechx");
  const r2 = stepRedo(hist);
  eq(r2.entry.kind, "bim_patch", "redo 2 is bim_patch");
  eq(r2.entry.afterElement.width_m, 0.5, "redo 2 restores afterElement");
  const r3 = stepRedo(hist);
  eq(r3.entry.kind, "bim_delete", "redo 3 is bim_delete");
  const afterDelRedo = applyBimElementRemove(afterPatchUndo, r3.entry.elemId);
  eq(afterDelRedo.some((e) => e.id === "wall_1"), false, "applyBimElementRemove deletes wall_1 again");

  // Pushing new action after an undo clears future and honors maxDepth=4
  stepUndo(hist);
  eq(historyCountsOf(hist).future, 1, "1 action in future before new push");
  pushBimPatchHistory(hist, { elemId: "e1", beforeElement: { id: "e1", x_m: 1 }, afterElement: { id: "e1", x_m: 2 } });
  eq(historyCountsOf(hist).future, 0, "new edit clears redo future");
  pushBimPatchHistory(hist, { elemId: "e2", beforeElement: { id: "e2", x_m: 1 }, afterElement: { id: "e2", x_m: 2 } });
  pushBimPatchHistory(hist, { elemId: "e3", beforeElement: { id: "e3", x_m: 1 }, afterElement: { id: "e3", x_m: 2 } });
  eq(historyCountsOf(hist).past, 4, "history capped at maxDepth");
}

// ── 2. 2-Point Visual Sheet Alignment Math & Payload Builder ─────────────────
{
  deq(parseSheetId("FloorPlans.pdf#3"), { file: "FloorPlans.pdf", page: 3 }, "parseSheetId splits #page");
  deq(parseSheetId("A101.pdf"), { file: "A101.pdf", page: 1 }, "parseSheetId defaults to page 1");
  eq(
    sheetImageUrl("proj 1", "A101.pdf#2", 1400),
    "/api/projects/proj%201/canvas/sheet-image?sheet=A101.pdf%232&px=1400",
    "sheetImageUrl encodes projectId and sheetId"
  );
  eq(
    sheetThumbUrl("proj 1", "A101.pdf#2", 1400),
    "/api/projects/proj%201/canvas/thumb/A101.pdf?page=2&w=1400",
    "sheetThumbUrl builds thumb endpoint with page & width"
  );
  deq(
    parsePagePtHeader("2448,1584"),
    { wPt: 2448, hPt: 1584, canvasW: 4896, canvasH: 3168 },
    "parsePagePtHeader converts PDF points to 2.0 px/pt canvas pixels"
  );
  eq(parsePagePtHeader("bad"), null, "parsePagePtHeader rejects malformed header");

  deq(clickToCanvasPx(0.5, 0.25, 2000, 1000), [1000, 250], "clickToCanvasPx maps norm coords to canvas px");
  deq(clickToCanvasPx(-0.2, 1.5, 2000, 1000), [0, 1000], "clickToCanvasPx clamps out-of-range clicks");

  eq(normalizeAngleDeg(-180), 180, "normalizeAngleDeg maps -180 to 180");
  eq(normalizeAngleDeg(270), -90, "normalizeAngleDeg wraps 270 to -90");
  eq(normalizeAngleDeg(45.12345), 45.1235, "normalizeAngleDeg rounds to 4 decimals");

  // 1-point origin pin
  const onePt = computeTwoPointAlignmentPreview({
    p1Px: [400, 300],
    target1M: [2.0, 1.0],
    mode: "one_point",
    currentMpp: 0.01,
    currentRotDeg: 0,
  });
  eq(onePt.valid, true, "1-point preview valid");
  deq(onePt.originPx, [200, 200], "1-point origin shifts by target1_m / mpp");
  const onePtPayload = buildSheetAlignmentPayload({
    p1Px: [400, 300],
    target1M: [2.0, 1.0],
    mode: "one_point",
  });
  deq(onePtPayload, { p1_px: [400, 300], target1_m: [2, 1] }, "1-point payload omits p2_px and target2_m");

  // 2-point X-axis alignment: vector from (100, 100) to (100, 300) points +Y (90 deg),
  // so rotating by -90 deg aligns it to world +X!
  const xAxis = computeTwoPointAlignmentPreview({
    p1Px: [100, 100],
    p2Px: [100, 300],
    target1M: [0, 0],
    mode: "x_axis",
    currentMpp: 0.05,
  });
  eq(xAxis.valid, true, "2-point X-axis preview valid");
  near(xAxis.rotationDeg, -90, "2-point X-axis computes -90 deg rotation");
  near(xAxis.pixelDistance, 200, "2-point pixel span");
  near(xAxis.worldDistanceM, 10, "2-point world span using currentMpp");
  const xAxisPayload = buildSheetAlignmentPayload({
    p1Px: [100, 100],
    p2Px: [100, 300],
    target1M: [0, 0],
    mode: "x_axis",
  });
  deq(
    xAxisPayload,
    { p1_px: [100, 100], p2_px: [100, 300], target1_m: [0, 0] },
    "X-axis payload includes p2_px and omits target2_m"
  );

  // 2-point full world coordinates (matches bim_levels.py lines 2330-2349)
  const twoPt = computeTwoPointAlignmentPreview({
    p1Px: [100, 200],
    p2Px: [300, 200],
    target1M: [0, 0],
    target2M: [0, 10], // +X in pixels -> +Y in world => +90 deg rotation, scale 10m / 200px = 0.05 m/px
    mode: "two_point_coords",
  });
  eq(twoPt.valid, true, "2-point coords preview valid");
  near(twoPt.rotationDeg, 90, "2-point coords computes +90 deg rotation");
  near(twoPt.metersPerPx, 0.05, "2-point coords computes meters_per_px = 0.05");
  near(twoPt.worldDistanceM, 10, "2-point coords world distance = 10 m");
  deq(twoPt.originPx, [100, 200], "2-point coords origin at P1 when target1=(0,0)");
  const twoPtPayload = buildSheetAlignmentPayload({
    p1Px: [100, 200],
    p2Px: [300, 200],
    target1M: [0, 0],
    target2M: [0, 10],
    mode: "two_point_coords",
  });
  deq(
    twoPtPayload,
    { p1_px: [100, 200], p2_px: [300, 200], target1_m: [0, 0], target2_m: [0, 10] },
    "2-point coords payload matches backend PUT /bim/align-sheets/{sheet_id} contract"
  );

  // Degenerate points rejected cleanly
  const samePx = computeTwoPointAlignmentPreview({
    p1Px: [50, 50],
    p2Px: [50, 50],
    target1M: [0, 0],
    mode: "x_axis",
  });
  eq(samePx.valid, false, "identical pixel points rejected");
  const sameTarget = computeTwoPointAlignmentPreview({
    p1Px: [0, 0],
    p2Px: [100, 0],
    target1M: [5, 5],
    target2M: [5, 5],
    mode: "two_point_coords",
  });
  eq(sameTarget.valid, false, "identical target world coords rejected");
}

// ── 3. Delta-Patch Updater Helpers ───────────────────────────────────────────
{
  eq(TAURI_CHECK_UPDATES_PATH, "/__otp_desktop/check-updates", "check-updates desktop path matches Rust contract");
  eq(TAURI_RESTART_PATH, "/__otp_desktop/restart-to-update", "restart path preserved");

  eq(formatPatchSize(0), "", "0 bytes formats as empty string");
  eq(formatPatchSize(-10), "", "negative bytes formats as empty string");
  eq(formatPatchSize(512), "512 B", "bytes < 1KB");
  eq(formatPatchSize(5120), "5.0 KB", "small KB keeps 1 decimal");
  eq(formatPatchSize(420 * 1024), "420 KB", "large KB rounds to integer");
  eq(formatPatchSize(Math.round(3.4 * 1024 * 1024)), "3.4 MB", "3.4 MB patch formatting");
  eq(formatPatchSize(Math.round(1.5 * 1024 * 1024 * 1024)), "1.50 GB", "GB formatting");

  const deltaDownloading = {
    schema: "ibk.patch_status.v1",
    state: "downloading",
    current_version: "1.6.0",
    latest_version: "1.7.0",
    patch_mode: "delta",
    changed_layers: ["app_code", "frontend_static"],
    download_bytes: Math.round(1.2 * 1024 * 1024),
    total_bytes: Math.round(3.4 * 1024 * 1024),
    percent: 35.4,
    ready_version: null,
    notes: "Faster startup and delta updates.",
    release_url: "https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.7.0",
  };
  deq(
    decideUpdateAction({ desktopState: deltaDownloading }),
    {
      visible: true,
      mode: "downloading",
      version: "1.7.0",
      percent: 35,
      releaseUrl: deltaDownloading.release_url,
    },
    "decideUpdateAction reflects live Rust delta downloading state with exact 5-key shape"
  );
  const dlPatch = summarizeUpdatePatch({ desktopState: deltaDownloading });
  eq(dlPatch.isDelta, true, "delta patch mode detected");
  eq(dlPatch.sizeLabel, "3.4 MB", "delta patch total size formatted");
  eq(dlPatch.downloadedLabel, "1.2 MB", "delta patch downloaded bytes formatted");
  deq(dlPatch.changedLayers, ["app_code", "frontend_static"], "changed layers preserved");

  const deltaReadyStatus = {
    enabled: true,
    desktop: true,
    local: true,
    update_available: true,
    current_version: "1.6.0",
    latest_version: "1.7.0",
    ready_version: "1.7.0",
    patch_mode: "delta",
    changed_layers: ["frontend_static", "app_code"],
    release_url: deltaDownloading.release_url,
    patch_status: {
      schema: "ibk.patch_status.v1",
      state: "ready",
      patch_mode: "delta",
      changed_layers: ["frontend_static", "app_code"],
      download_bytes: Math.round(3.4 * 1024 * 1024),
      total_bytes: Math.round(3.4 * 1024 * 1024),
      percent: 100,
      ready_version: "1.7.0",
    },
  };
  deq(
    decideUpdateAction({ status: deltaReadyStatus }),
    {
      visible: true,
      mode: "tauri_ready",
      version: "1.7.0",
      percent: 100,
      releaseUrl: deltaDownloading.release_url,
    },
    "decideUpdateAction promotes staged delta patch_status=ready to tauri_ready"
  );

  const fullFallback = summarizeUpdatePatch({
    status: {
      patch_mode: "full",
      asset: { size: 95 * 1024 * 1024 },
      download: { state: "idle", total_bytes: 95 * 1024 * 1024 },
    },
  });
  eq(fullFallback.isDelta, false, "full installer mode is not delta");
  eq(fullFallback.patchMode, "full", "full installer mode identified");
  eq(fullFallback.sizeLabel, "95.0 MB", "full installer size formatted");
}

// ── 4. Source Wiring & Bundle Optimization Checks ────────────────────────────
{
  const mainJsx = readSrc("frontend/src/main.jsx");
  for (const page of [
    "TakeoffCanvas",
    "ProjectDetail",
    "Library",
    "Settings",
    "Inbox",
    "Bids",
    "SetupFlow",
    "About",
    "UserGuide",
    "OwnerDashboard",
    "ManagerDashboard",
    "NewProject",
    "AgentApproval",
    "Login",
  ]) {
    ok(new RegExp(`const\\s+${page}\\s*=\\s*React\\.lazy\\(`).test(mainJsx), `main.jsx lazy-loads ${page}`);
  }
  ok(mainJsx.includes("<React.Suspense"), "main.jsx wraps lazy routes in React.Suspense");

  const viteCfg = readSrc("frontend/vite.config.js");
  ok(viteCfg.includes("codeSplitting") && viteCfg.includes("includeDependenciesRecursively: false"), "vite.config.js isolates vendor chunks without eager dependency leakage");
  for (const chunk of ["vendor-react", "vendor-pdf", "vendor-three", "vendor-grid", "vendor-geo", "vendor-i18n"]) {
    ok(viteCfg.includes(`"${chunk}"`), `vite.config.js defines chunk ${chunk}`);
  }
  ok(viteCfg.includes("/api/os-models/ort/"), "vite.config.js rewrites onnxruntime-web WASM URLs to /api/os-models/ort/");

  const samclick = readSrc("frontend/src/lib/samclick.js");
  ok(!samclick.includes(".wasm?url"), "samclick.js has no static .wasm?url import");
  ok(samclick.includes("/api/os-models/ort/"), "samclick.js resolves ORT WASM via /api/os-models/ort/");

  const ocrWorker = readSrc("frontend/src/lib/ocr.worker.ts");
  ok(!ocrWorker.includes(".wasm?url"), "ocr.worker.ts has no static .wasm?url import");
  ok(ocrWorker.includes("/api/os-models/ort/"), "ocr.worker.ts resolves ORT WASM via /api/os-models/ort/");

  const projectDetail = readSrc("frontend/src/pages/ProjectDetail.jsx");
  ok(projectDetail.includes("/canvas?bim=1"), "ProjectDetail.jsx has direct 3D BIM shortcut (/canvas?bim=1)");

  const buildingTab = readSrc("frontend/src/suites/mep/MepBuildingTab.jsx");
  ok(buildingTab.includes("SheetAlignmentPickerModal"), "MepBuildingTab.jsx renders SheetAlignmentPickerModal");
  ok(buildingTab.includes('tx("Pick 2 Points")'), "MepBuildingTab.jsx includes Pick 2 Points button");

  const view3d = readSrc("frontend/src/suites/mep/editor3d/Mep3DAuthoringView.jsx");
  ok(view3d.includes("SheetAlignmentPickerModal"), "Mep3DAuthoringView.jsx renders SheetAlignmentPickerModal");
  ok(view3d.includes('tx("Pick 2 Points")'), "Mep3DAuthoringView.jsx includes Pick 2 Points button");
  ok(view3d.includes("pushBimPatchHistory") && view3d.includes("pushBimDeleteHistory"), "Mep3DAuthoringView.jsx records BIM undo/redo history");

  const pickerModal = readSrc("frontend/src/suites/mep/SheetAlignmentPickerModal.jsx");
  ok(pickerModal.includes("api.bimSetSheetAlignment"), "SheetAlignmentPickerModal.jsx calls api.bimSetSheetAlignment");

  const aboutJsx = readSrc("frontend/src/pages/About.jsx");
  ok(aboutJsx.includes("Applies automatically on next launch"), "About.jsx displays next-launch delta note");
}

console.log(`test_bim_undo_and_align_picker: ${passed} assertions passed`);
