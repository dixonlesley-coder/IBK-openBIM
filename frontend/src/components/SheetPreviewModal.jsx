import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { authedFetch } from "../authToken.js";
import { Icon } from "../brand/icons.jsx";
import { tx } from "../i18n/index.js";
import { scaleWords } from "../lib/scaleWords.js";
import { sheetScaleLabel } from "../lib/projectWorkspace.js";

const canvasHref = (projectId, sheetId) =>
  `/projects/${encodeURIComponent(projectId)}/canvas${sheetId ? `?sheet=${encodeURIComponent(sheetId)}` : ""}`;

export default function SheetPreviewModal({ open, projectId, sheets = [], currentIndex = 0, onIndexChange, onClose }) {
  const total = sheets.length;
  const idx = total ? Math.max(0, Math.min(total - 1, currentIndex)) : 0;
  const sheet = total ? sheets[idx] : null;
  const [zoom, setZoom] = useState(1);
  const [imgState, setImgState] = useState({ src: null, loading: false, error: false });
  const stripRef = useRef(null);

  useEffect(() => {
    setZoom(1);
  }, [idx, open]);

  useEffect(() => {
    if (!open || !sheet) return undefined;
    const path = sheet.preview_url
      ? sheet.preview_url
      : /\.pdf$/i.test(sheet.file || "")
        ? `/api/projects/${encodeURIComponent(projectId)}/canvas/thumb/${encodeURIComponent(sheet.file)}?page=${sheet.page || 1}&w=1600`
        : "";
    if (!path) {
      setImgState({ src: null, loading: false, error: true });
      return undefined;
    }
    let live = true;
    let objUrl = null;
    setImgState({ src: null, loading: true, error: false });
    authedFetch(path)
      .then(async (r) => (r.ok && (r.headers.get("content-type") || "").startsWith("image/") ? r.blob() : null))
      .then((blob) => {
        if (!live) return;
        if (!blob) {
          setImgState({ src: null, loading: false, error: true });
          return;
        }
        objUrl = URL.createObjectURL(blob);
        setImgState({ src: objUrl, loading: false, error: false });
      })
      .catch(() => {
        if (live) setImgState({ src: null, loading: false, error: true });
      });
    return () => {
      live = false;
      if (objUrl) URL.revokeObjectURL(objUrl);
    };
  }, [open, projectId, sheet?.file, sheet?.page, sheet?.preview_url]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") { e.preventDefault(); onClose?.(); }
      else if (e.key === "ArrowLeft" && idx > 0) { e.preventDefault(); onIndexChange?.(idx - 1); }
      else if (e.key === "ArrowRight" && idx + 1 < total) { e.preventDefault(); onIndexChange?.(idx + 1); }
      else if (e.key === "+" || e.key === "=") { e.preventDefault(); setZoom((z) => Math.min(3, +(z + 0.25).toFixed(2))); }
      else if (e.key === "-") { e.preventDefault(); setZoom((z) => Math.max(0.5, +(z - 0.25).toFixed(2))); }
      else if (e.key === "0") { e.preventDefault(); setZoom(1); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, idx, total, onClose, onIndexChange]);

  useEffect(() => {
    if (!open || !stripRef.current) return;
    const btn = stripRef.current.querySelector("[data-active='true']");
    btn?.scrollIntoView?.({ block: "nearest", inline: "center" });
  }, [open, idx]);

  const stripItems = useMemo(() => sheets.slice(0, 60), [sheets]);

  if (!open || !sheet) return null;

  const sheetCode = sheet.sheet_no || tx("p.{{page}}", { page: sheet.page || idx + 1 });
  const sheetTitle = sheet.title || sheet.layout || tx("Untitled");
  const scaleText = sheet.scale?.label
    ? scaleWords(sheet.scale)
    : sheet.indexing_pending
      ? tx("Indexing sheet details…")
      : sheet.file
        ? sheetScaleLabel(sheet)
        : "";

  return (
    <div
      className="ds-lightbox-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={tx("Sheet preview: {{code}}", { code: sheetCode })}
      data-testid="sheet-preview-modal"
      onClick={(e) => { if (e.target === e.currentTarget) onClose?.(); }}
    >
      <div className="ds-lightbox">
        <header className="ds-lightbox-head">
          <div className="ds-lightbox-meta">
            <span className="ds-lightbox-code">{sheetCode}</span>
            <strong className="ds-lightbox-title" title={sheetTitle}>{sheetTitle}</strong>
            <span className="ds-lightbox-sub">
              {[sheet.file, scaleText].filter(Boolean).join(" · ")}
            </span>
          </div>
          <div className="ds-lightbox-actions">
            <div className="ds-lightbox-zoom" role="group" aria-label={tx("Preview zoom")}>
              <button
                type="button"
                className="ot-icon-btn"
                title={tx("Zoom out")}
                aria-label={tx("Zoom out")}
                disabled={zoom <= 0.5}
                onClick={() => setZoom((z) => Math.max(0.5, +(z - 0.25).toFixed(2)))}
              >
                <Icon name="zoomOut" size={15} />
              </button>
              <button
                type="button"
                className="ot-btn ot-btn-sm ot-btn-ghost"
                title={tx("Reset zoom")}
                onClick={() => setZoom(1)}
              >
                {Math.round(zoom * 100)}%
              </button>
              <button
                type="button"
                className="ot-icon-btn"
                title={tx("Zoom in")}
                aria-label={tx("Zoom in")}
                disabled={zoom >= 3}
                onClick={() => setZoom((z) => Math.min(3, +(z + 0.25).toFixed(2)))}
              >
                <Icon name="zoomIn" size={15} />
              </button>
            </div>
            {total > 1 && (
              <div className="ds-lightbox-nav">
                <button
                  type="button"
                  className="ot-btn ot-btn-sm"
                  disabled={idx <= 0}
                  onClick={() => onIndexChange?.(idx - 1)}
                  aria-label={tx("Previous sheet")}
                >
                  <Icon name="chevronLeft" size={14} />
                  {tx("Prev")}
                </button>
                <span className="ds-lightbox-count">{idx + 1} / {total}</span>
                <button
                  type="button"
                  className="ot-btn ot-btn-sm"
                  disabled={idx + 1 >= total}
                  onClick={() => onIndexChange?.(idx + 1)}
                  aria-label={tx("Next sheet")}
                >
                  {tx("Next")}
                  <Icon name="chevronRight" size={14} />
                </button>
              </div>
            )}
            {sheet.sheet_id && (
              <Link
                className="ot-btn ot-btn-sm ot-btn-primary"
                to={canvasHref(projectId, sheet.sheet_id)}
                onClick={() => onClose?.()}
              >
                {tx("Open on canvas")}
                <Icon name="arrowRight" size={14} />
              </Link>
            )}
            <button
              type="button"
              className="ot-icon-btn"
              onClick={() => onClose?.()}
              title={tx("Close preview")}
              aria-label={tx("Close preview")}
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        </header>

        <div className="ds-lightbox-body">
          {imgState.loading && (
            <div className="ds-lightbox-empty">
              <span className="rd-spinner" aria-hidden="true" />
              <span>{tx("Rendering sheet preview…")}</span>
            </div>
          )}
          {!imgState.loading && imgState.error && (
            <div className="ds-lightbox-empty">
              <span>{tx("Preview is not ready yet for this sheet.")}</span>
            </div>
          )}
          {!imgState.loading && !imgState.error && imgState.src && (
            <div className="ds-lightbox-stage">
              <img
                src={imgState.src}
                alt={tx("Preview of {{code}}", { code: sheetCode })}
                style={{ transform: `scale(${zoom})`, transformOrigin: "top center" }}
                onClick={() => setZoom((z) => (z > 1.05 ? 1 : 1.75))}
                title={zoom > 1.05 ? tx("Click to fit") : tx("Click to zoom in")}
              />
            </div>
          )}
        </div>

        {stripItems.length > 1 && (
          <div className="ds-lightbox-strip" ref={stripRef} role="tablist" aria-label={tx("Sheets")}>
            {stripItems.map((s, i) => {
              const chipCode = s.sheet_no || tx("p.{{page}}", { page: s.page || i + 1 });
              return (
                <button
                  key={`${s.sheet_id || s.layout || i}-${i}`}
                  type="button"
                  role="tab"
                  aria-selected={i === idx}
                  data-active={i === idx ? "true" : "false"}
                  className={`ds-lightbox-chip${i === idx ? " is-active" : ""}`}
                  onClick={() => onIndexChange?.(i)}
                  title={s.title || s.layout || chipCode}
                >
                  {chipCode}
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
