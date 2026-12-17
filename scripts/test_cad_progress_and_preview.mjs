// Unit + static wiring tests for live upload/CAD progress panel & per-sheet preview modal (v1.7.2).
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  CAD_STAGE_ORDER,
  CAD_STAGE_LABELS,
  formatElapsed,
  buildUploadProgressView,
  mergeLiveSheets,
  PREVIEW_BASE_WIDTH,
  PREVIEW_ZOOM_WIDTH,
  previewRequestWidth,
  buildSheetPreviewUrl,
} from "../frontend/src/lib/sheetPreviewModel.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

// 1. formatElapsed
assert.equal(formatElapsed(-1), "");
assert.equal(formatElapsed(Number.NaN), "");
assert.equal(formatElapsed(0), "0s");
assert.equal(formatElapsed(42.4), "42s");
assert.equal(formatElapsed(125), "2m 5s");

// 2. buildUploadProgressView — active upload + DWG vs DXF stage pills + liveSheets
const view = buildUploadProgressView({
  uploading: true,
  uploadProg: {
    file: "260803 SEB_DED_STR_R3.dwg",
    fileIndex: 0,
    fileCount: 2,
    chunk: 2,
    chunks: 2,
    loaded: 5_242_880,
    total: 5_242_880,
    pct: 100,
  },
  cadJobs: [
    {
      job_id: "job_dwg",
      filename: "260803 SEB_DED_STR_R3.dwg",
      state: "running",
      stage: "rendering_sheets",
      stage_label: "Rendering sheet 2/4",
      pct: 68,
      sheets_done: 2,
      sheets_total: 4,
      current_sheet: "S-102",
      started_at: 1000,
      elapsed_s: 12.0,
      sheets: [
        { page: 1, layout: "S-101", sheet_no: "S-101", sheet_title: "FOUNDATION PLAN", preview_url: "/api/projects/p1/cad-jobs/job_dwg/preview/1" },
        { page: 2, layout: "S-102", sheet_no: "S-102", sheet_title: "COLUMN PLAN", preview_url: "/api/projects/p1/cad-jobs/job_dwg/preview/2" },
      ],
    },
    {
      job_id: "job_dxf",
      filename: "detail.dxf",
      state: "queued",
      stage: "queued",
      pct: 2,
      started_at: 1005,
    },
    {
      job_id: "job_err",
      filename: "bad.dwg",
      state: "failed",
      error: "Corrupt header",
    },
    {
      job_id: "job_done",
      filename: "done.dwg",
      state: "completed",
      pct: 100,
    },
  ],
  nowSec: 1020,
});

assert.equal(view.hasActivity, true);
assert.equal(view.upload.pct, 100);
assert.equal(view.upload.indeterminate, true);
assert.equal(view.upload.loadedMb, "5.0");
assert.equal(view.upload.chunks, 2);
assert.equal(view.activeJobs.length, 2);
assert.equal(view.failedJobs.length, 1);
assert.equal(view.completedJobs.length, 1);

const dwgJob = view.activeJobs[0];
assert.equal(dwgJob.elapsedSec, 20);
assert.equal(dwgJob.elapsedLabel, "20s");
assert.equal(dwgJob.stages.some((s) => s.id === "converting_dwg"), true);
assert.equal(dwgJob.stages.find((s) => s.id === "converting_dwg").state, "done");
assert.equal(dwgJob.stages.find((s) => s.id === "rendering_sheets").state, "now");
assert.equal(dwgJob.stages.find((s) => s.id === "saving").state, "todo");
assert.equal(dwgJob.liveSheets.length, 2);
assert.equal(dwgJob.liveSheets[0].indexing_pending, true);
assert.equal(dwgJob.liveSheets[1].previewIndex, 1);
assert.equal(dwgJob.liveSheets[1].indexing_pending, true);
assert.equal(dwgJob.liveSheets[1].file, "260803 SEB_DED_STR_R3.dwg");

const dxfJob = view.activeJobs[1];
assert.equal(dxfJob.stages.some((s) => s.id === "converting_dwg"), false);
assert.equal(CAD_STAGE_ORDER.every((k) => Boolean(CAD_STAGE_LABELS[k])), true);

// Completed-only jobs have hasActivity === false
const idleView = buildUploadProgressView({
  uploading: false,
  cadJobs: [{ job_id: "j1", filename: "a.dwg", state: "completed", pct: 100 }],
});
assert.equal(idleView.hasActivity, false);

// 3. mergeLiveSheets — merges pending unindexed sheets cleanly without duplicating indexed ones
assert.equal(mergeLiveSheets(null, [], null), null);

const merged = mergeLiveSheets(
  [
    { sheet_id: "done.pdf#1", file: "done.pdf", page: 1, sheet_no: "S-100", title: "GENERAL NOTES" },
  ],
  [
    { name: "done.pdf", pages: 1, kind: "plan" },
    { name: "StructSet.pdf", pages: 3, kind: "plan", cad: { layouts: ["Model", "S-101", "S-102"] } },
    { name: "spec.pdf", pages: 20, document_role: "specification" },
    { name: "old.pdf", pages: 2, superseded_by: "done.pdf" },
    { name: "notes.txt", kind: "attachment" },
  ],
  { files: [{ name: "StructSet.pdf", pages: 3, pages_read: 0, indexed: false }] }
);

assert.equal(merged.length, 4);
assert.equal(merged[0].sheet_id, "done.pdf#1");
assert.equal(merged[1].sheet_id, "StructSet.pdf#1");
assert.equal(merged[1].sheet_no, "");
assert.equal(merged[1].title, "StructSet p.1");
assert.equal(merged[1].named_from_file, true);
assert.equal(merged[1].indexing_pending, true);
assert.equal(merged[2].sheet_no, "S-101");
assert.equal(merged[2].named_from_file, false);
assert.equal(merged[3].sheet_no, "S-102");

const mergedBilingual = mergeLiveSheets(
  [],
  [
    {
      name: "Mezzanine.pdf",
      pages: 3,
      kind: "plan",
      cad: {
        layouts: ["p23", "p24", "P24"],
        sheet_nos: ["STR-01-14", "", ""],
        sheet_titles: ["DENAH BALOK LT. MEZZANINE", "", ""],
      },
    },
  ],
  { files: [{ name: "Mezzanine.pdf", pages: 3, pages_read: 0, indexed: false }] }
);
assert.equal(mergedBilingual.length, 3);
assert.equal(mergedBilingual[0].sheet_no, "STR-01-14");
assert.equal(mergedBilingual[0].title, "DENAH BALOK LT. MEZZANINE");
assert.equal(mergedBilingual[0].named_from_file, false);
assert.equal(mergedBilingual[1].sheet_no, "");
assert.equal(mergedBilingual[1].title, "Mezzanine p.2");
assert.equal(mergedBilingual[1].named_from_file, true);
assert.equal(mergedBilingual[2].sheet_no, "P24");
assert.equal(mergedBilingual[2].title, "P24");
assert.equal(mergedBilingual[2].named_from_file, false);

// 4. Static wiring verification across frontend modules
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");

const apiSrc = read("frontend/src/api.js");
assert.match(apiSrc, /asyncCad/);
assert.match(apiSrc, /"async_cad",\s*"1"/);
assert.match(apiSrc, /\/cad-jobs/);

const detailSrc = read("frontend/src/pages/ProjectDetail.jsx");
for (const sym of ["uploadProg", "cancelUpload", "cadJobs", "onCancelCadJob", "onDismissCadJob", "uploadAbortRef"]) {
  assert.ok(detailSrc.includes(sym), `ProjectDetail.jsx missing ${sym}`);
}

const newProjSrc = read("frontend/src/pages/NewProject.jsx");
assert.ok(newProjSrc.includes("asyncCad: true"), "NewProject.jsx should pass asyncCad: true");
assert.ok(newProjSrc.includes("#documents"), "NewProject.jsx should route CAD jobs to #documents");

const docsSrc = read("frontend/src/pages/project/DocsTab.jsx");
for (const sym of [
  "<UploadProgressPanel",
  "<SheetPreviewModal",
  "mergeLiveSheets",
  'data-testid="sheet-preview-btn"',
  "sheet.indexing_pending",
  "onPreview={openPreview}",
]) {
  assert.ok(docsSrc.includes(sym), `DocsTab.jsx missing ${sym}`);
}

const panelSrc = read("frontend/src/components/UploadProgressPanel.jsx");
assert.ok(panelSrc.includes('data-testid="upload-progress-panel"'));
assert.ok(panelSrc.includes("onPreviewLiveSheets"));

const modalSrc = read("frontend/src/components/SheetPreviewModal.jsx");
assert.ok(modalSrc.includes('data-testid="sheet-preview-modal"'));
assert.ok(modalSrc.includes("Open on canvas"));
assert.ok(modalSrc.includes("sheet.sheet_title"));
assert.ok(modalSrc.includes("buildSheetPreviewUrl"), "SheetPreviewModal should use buildSheetPreviewUrl");
assert.ok(!modalSrc.includes("transform: `scale("), "SheetPreviewModal should size layout width/height instead of CSS transform scale");

// 5. High-DPI & progressive zoom URLs (2400px fit -> 4096px zoomed)
assert.equal(PREVIEW_BASE_WIDTH, 2400);
assert.equal(PREVIEW_ZOOM_WIDTH, 4096);
assert.equal(previewRequestWidth(1, 1), 2400);
assert.equal(previewRequestWidth(1.75, 1), 4096);
assert.equal(previewRequestWidth(2, 1), 4096);
assert.equal(
  buildSheetPreviewUrl("p1", { preview_url: "/api/projects/p1/cad-jobs/j1/preview/3" }, 1, 1),
  "/api/projects/p1/cad-jobs/j1/preview/3"
);
assert.equal(
  buildSheetPreviewUrl("p1", { preview_url: "/api/projects/p1/cad-jobs/j1/preview/3" }, 1.75, 1),
  "/api/projects/p1/cad-jobs/j1/preview/3?w=4096"
);
assert.equal(
  buildSheetPreviewUrl("p1", { file: "plan.pdf", page: 3 }, 1, 1),
  "/api/projects/p1/canvas/thumb/plan.pdf?page=3&w=2400"
);
assert.equal(
  buildSheetPreviewUrl("p1", { file: "plan.pdf", page: 3 }, 2, 1),
  "/api/projects/p1/canvas/thumb/plan.pdf?page=3&w=4096"
);

console.log("test_cad_progress_and_preview ok");
