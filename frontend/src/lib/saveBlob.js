import { safeFilename } from "./downloadFilename.js";

const PICKER_TYPES = {
  ".xlsx": { description: "Excel Workbook", accept: { "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": [".xlsx"] } },
  ".csv": { description: "CSV Spreadsheet", accept: { "text/csv": [".csv"] } },
  ".pdf": { description: "PDF Document", accept: { "application/pdf": [".pdf"] } },
  ".docx": { description: "Word Document", accept: { "application/vnd.openxmlformats-officedocument.wordprocessingml.document": [".docx"] } },
  ".html": { description: "HTML Document", accept: { "text/html": [".html"] } },
  ".dxf": { description: "AutoCAD DXF", accept: { "application/dxf": [".dxf"] } },
  ".dwg": { description: "AutoCAD DWG", accept: { "application/acad": [".dwg"] } },
  ".ifc": { description: "IFC Building Model", accept: { "application/x-step": [".ifc"] } },
  ".zip": { description: "ZIP Archive", accept: { "application/zip": [".zip"] } },
  ".json": { description: "JSON File", accept: { "application/json": [".json"] } },
  ".png": { description: "PNG Image", accept: { "image/png": [".png"] } },
};

export function pickerTypesFor(filename) {
  const m = /(\.[A-Za-z0-9]{1,8})$/.exec(String(filename || ""));
  const entry = m ? PICKER_TYPES[m[1].toLowerCase()] : null;
  return entry ? [entry] : [];
}

function triggerAnchorDownload(blob, cleanName, win) {
  const doc = win?.document || globalThis.document;
  const urlApi = win?.URL || globalThis.URL;
  const url = urlApi.createObjectURL(blob);
  const a = doc.createElement("a");
  a.href = url;
  a.download = cleanName;
  doc.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => urlApi.revokeObjectURL(url), 60_000);
}

/**
 * Open the native Save As file picker immediately (while transient user activation is still
 * active — BEFORE any slow network fetch/export). Returns `{ handle, name, cancelled }`.
 */
export async function pickSaveHandle(filename, { win = globalThis.window } = {}) {
  const clean = safeFilename(filename);
  if (typeof win?.showSaveFilePicker !== "function") {
    return { handle: null, name: clean, cancelled: false };
  }
  const types = pickerTypesFor(clean);
  try {
    const handle = await win.showSaveFilePicker({
      id: "ibk-openbim-export",
      suggestedName: clean,
      ...(types.length ? { types } : {}),
    });
    return { handle, name: handle.name || clean, cancelled: false };
  } catch (err) {
    if (err?.name === "AbortError") {
      return { handle: null, name: "", cancelled: true };
    }
    return { handle: null, name: clean, cancelled: false };
  }
}

export async function writeBlobToHandle(handle, blob) {
  const writable = await handle.createWritable();
  try {
    await writable.write(blob);
  } finally {
    await writable.close();
  }
}

/**
 * Ask where to save BEFORE fetching the export from the backend so slow builds (e.g.
 * BOQ + Audit XLSX or Marked Set PDF) never lose user activation and fail with NotAllowedError.
 *
 * `fetchBlobFn` returns `{ blob, name?, meta? }`.
 * Returns `{ name, saved, cancelled, meta }`.
 */
export async function saveFromFetch(suggestedName, fetchBlobFn, { win = globalThis.window } = {}) {
  const picked = await pickSaveHandle(suggestedName, { win });
  if (picked.cancelled) {
    return { name: "", saved: false, cancelled: true, meta: null };
  }
  const fetched = await fetchBlobFn();
  const { blob, name: serverName, meta = null } = fetched || {};
  if (picked.handle) {
    await writeBlobToHandle(picked.handle, blob);
    return { name: picked.name || serverName || safeFilename(suggestedName), saved: true, cancelled: false, meta };
  }
  const clean = safeFilename(serverName || suggestedName);
  triggerAnchorDownload(blob, clean, win);
  return { name: clean, saved: true, cancelled: false, meta };
}

/**
 * Save an already-available Blob with a native Save As picker when supported, falling back
 * to `<a download>` (which the Tauri desktop shell also intercepts with a native Save As dialog).
 *
 * Returns `{ name, saved, cancelled }`.
 */
export async function saveBlob(blob, filename, { win = globalThis.window } = {}) {
  const picked = await pickSaveHandle(filename, { win });
  if (picked.cancelled) {
    return { name: "", saved: false, cancelled: true };
  }
  if (picked.handle) {
    await writeBlobToHandle(picked.handle, blob);
    return { name: picked.name, saved: true, cancelled: false };
  }
  triggerAnchorDownload(blob, picked.name, win);
  return { name: picked.name, saved: true, cancelled: false };
}
