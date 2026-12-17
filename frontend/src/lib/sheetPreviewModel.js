// Pure presentation helpers for upload / CAD conversion progress and live per-sheet previews (zero React imports).

export const CAD_STAGE_ORDER = ["upload", "converting_dwg", "detecting_sheets", "rendering_sheets", "saving"];

export const CAD_STAGE_LABELS = {
  upload: "Upload",
  converting_dwg: "Convert DWG",
  detecting_sheets: "Detect sheets",
  rendering_sheets: "Render sheets",
  saving: "Save PDF",
};

export function formatElapsed(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "";
  const total = Math.round(seconds);
  if (total < 60) return `${total}s`;
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}m ${secs}s`;
}

function stageIndexFor(stage) {
  switch (stage) {
    case "queued":
    case "converting_dwg":
      return 1;
    case "reading_cad":
    case "detecting_sheets":
      return 2;
    case "rendering_sheets":
      return 3;
    case "saving":
    case "done":
      return 4;
    default:
      return 1;
  }
}

export function buildUploadProgressView({ uploading = false, uploadProg = null, cadJobs = [], nowSec = null } = {}) {
  let upload = null;
  if (uploading) {
    const pct = Math.max(0, Math.min(100, Math.round(Number(uploadProg?.pct ?? 0))));
    const total = Number(uploadProg?.total ?? 0);
    const loaded = Number(uploadProg?.loaded ?? 0);
    upload = {
      file: String(uploadProg?.file || ""),
      fileIndex: Number(uploadProg?.fileIndex ?? 0),
      fileCount: Math.max(1, Number(uploadProg?.fileCount ?? 1)),
      chunk: Number(uploadProg?.chunk ?? 1),
      chunks: Math.max(1, Number(uploadProg?.chunks ?? 1)),
      loaded,
      total,
      loadedMb: (loaded / 1048576).toFixed(1),
      totalMb: (total / 1048576).toFixed(1),
      pct,
      indeterminate: pct >= 100 || !uploadProg,
    };
  }

  const activeJobs = [];
  const failedJobs = [];
  const completedJobs = [];

  for (const job of cadJobs || []) {
    if (!job || !job.job_id) continue;
    if (job.state === "queued" || job.state === "running") {
      const activeIdx = stageIndexFor(job.stage);
      const isDxf = /\.dxf$/i.test(job.filename || "");
      const stages = CAD_STAGE_ORDER
        .filter((id) => !(isDxf && id === "converting_dwg"))
        .map((id) => {
          const idx = CAD_STAGE_ORDER.indexOf(id);
          const state = job.stage === "done" || idx < activeIdx ? "done" : idx === activeIdx ? "now" : "todo";
          return { id, label: CAD_STAGE_LABELS[id], state };
        });
      const startedAt = Number(job.started_at || 0);
      const liveElapsed =
        nowSec != null && startedAt > 0
          ? Math.max(Number(job.elapsed_s || 0), nowSec - startedAt)
          : Number(job.elapsed_s || 0);
      const rawSheets = Array.isArray(job.sheets) ? job.sheets : [];
      activeJobs.push({
        job_id: job.job_id,
        filename: String(job.filename || ""),
        state: job.state,
        stage: String(job.stage || "queued"),
        stageLabel: String(job.stage_label || CAD_STAGE_LABELS[job.stage] || "Preparing CAD conversion…"),
        pct: Math.max(0, Math.min(100, Math.round(Number(job.pct ?? 0)))),
        sheetsDone: Number(job.sheets_done || 0),
        sheetsTotal: Number(job.sheets_total || 0),
        currentSheet: String(job.current_sheet || ""),
        elapsedSec: liveElapsed,
        elapsedLabel: formatElapsed(liveElapsed),
        stages,
        liveSheets: rawSheets.map((s, idx) => ({
          ...s,
          file: String(job.filename || ""),
          previewIndex: idx,
          indexing_pending: true,
        })),
      });
    } else if (job.state === "failed" || job.state === "cancelled") {
      failedJobs.push(job);
    } else if (job.state === "completed") {
      completedJobs.push(job);
    }
  }

  return {
    upload,
    activeJobs,
    failedJobs,
    completedJobs,
    hasActivity: Boolean(upload || activeJobs.length || failedJobs.length),
  };
}

export function mergeLiveSheets(indexedSheets, docs = [], planIndex = null) {
  const base = (Array.isArray(indexedSheets) ? indexedSheets : []).filter((s) => s && !s.superseded_by);
  const seenFiles = new Set(base.map((s) => s.file));
  const indexByFile = new Map((planIndex?.files || []).map((f) => [f.name, f]));
  const extra = [];

  for (const d of docs || []) {
    if (!d || d.superseded_by || d.kind === "attachment" || d.document_role === "specification" || d.kind === "spec") {
      continue;
    }
    if (seenFiles.has(d.name) || !/\.pdf$/i.test(d.name || "")) continue;
    const idxFile = indexByFile.get(d.name);
    const pageCount = Number(d.pages) || Number(idxFile?.pages) || 0;
    if (pageCount <= 0) continue;
    const stem = String(d.name || "").replace(/\.[^.]+$/, "");
    const layouts = Array.isArray(d.cad?.layouts) ? d.cad.layouts : [];
    const sheetNos = Array.isArray(d.cad?.sheet_nos) ? d.cad.sheet_nos : [];
    const sheetTitles = Array.isArray(d.cad?.sheet_titles) ? d.cad.sheet_titles : [];
    const isGenericLayout = (h) =>
      !h || /^(?:model|layout\s*\d+|sheet[-\s]*\d+)$/i.test(h) || /^p\.?\d+$/.test(h);
    for (let p = 1; p <= pageCount; p++) {
      const cadNo = String(sheetNos[p - 1] || "").trim();
      const cadTitle = String(sheetTitles[p - 1] || "").trim();
      const hint = String(layouts[p - 1] || "").trim();
      const useHint = Boolean(hint && !isGenericLayout(hint) && hint !== d.name);
      const sheetNo = cadNo || (useHint ? hint : "");
      const title = cadTitle || (useHint ? hint : `${stem} p.${p}`);
      extra.push({
        sheet_id: `${d.name}#${p}`,
        file: d.name,
        page: p,
        sheet_no: sheetNo,
        title,
        named_from_file: !(cadNo || cadTitle || useHint),
        indexing_pending: true,
        has_text: true,
        scale: null,
      });
    }
  }

  if (indexedSheets == null && extra.length === 0) return null;
  return [...base, ...extra];
}

export const PREVIEW_BASE_WIDTH = 2400;
export const PREVIEW_ZOOM_WIDTH = 4096;

export function previewRequestWidth(zoom = 1, dpr = 1) {
  const z = Number.isFinite(zoom) && zoom > 0 ? zoom : 1;
  const r = Number.isFinite(dpr) && dpr > 0 ? Math.min(2, dpr) : 1;
  return z > 1.1 || z * r > 2.2 ? PREVIEW_ZOOM_WIDTH : PREVIEW_BASE_WIDTH;
}

export function buildSheetPreviewUrl(projectId, sheet, zoom = 1, dpr = 1) {
  if (!sheet) return "";
  const w = previewRequestWidth(zoom, dpr);
  if (sheet.preview_url) {
    if (w <= PREVIEW_BASE_WIDTH) return sheet.preview_url;
    const sep = sheet.preview_url.includes("?") ? "&" : "?";
    return `${sheet.preview_url}${sep}w=${w}`;
  }
  if (/\.pdf$/i.test(sheet.file || "") && projectId) {
    return `/api/projects/${encodeURIComponent(projectId)}/canvas/thumb/${encodeURIComponent(sheet.file)}?page=${sheet.page || 1}&w=${w}`;
  }
  return "";
}

