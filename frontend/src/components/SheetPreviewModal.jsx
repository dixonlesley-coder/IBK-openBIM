import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { authedFetch } from "../authToken.js";
import { Icon } from "../brand/icons.jsx";
import { tx } from "../i18n/index.js";
import { scaleWords } from "../lib/scaleWords.js";
import { sheetScaleLabel } from "../lib/projectWorkspace.js";
import { buildSheetPreviewUrl, previewRequestWidth } from "../lib/sheetPreviewModel.js";

const canvasHref = (projectId, sheetId) =>
  `/projects/${encodeURIComponent(projectId)}/canvas${sheetId ? `?sheet=${encodeURIComponent(sheetId)}` : ""}`;

const MIN_ZOOM = 0.5;
const MAX_ZOOM = 4;

export default function SheetPreviewModal({ open, projectId, sheets = [], currentIndex = 0, onIndexChange, onDelete = null, onClose }) {
  const total = sheets.length;
  const idx = total ? Math.max(0, Math.min(total - 1, currentIndex)) : 0;
  const sheet = total ? sheets[idx] : null;
  const [zoom, setZoom] = useState(1);
  const [imgState, setImgState] = useState({ src: null, loading: false, error: false, width: 0 });
  const [natSize, setNatSize] = useState(null);
  const [bodySize, setBodySize] = useState({ w: 0, h: 0 });
  const [panning, setPanning] = useState(false);
  const stripRef = useRef(null);
  const bodyRef = useRef(null);
  const objUrlRef = useRef(null);
  const loadedKeyRef = useRef("");
  const loadedWidthRef = useRef(0);
  const panRef = useRef(null);
  const draggedRef = useRef(false);

  const sheetKey = sheet ? `${projectId}:${sheet.preview_url || ""}:${sheet.file || ""}:${sheet.page || 1}` : "";
  const dpr = typeof window !== "undefined" ? (window.devicePixelRatio || 1) : 1;
  const wantedWidth = previewRequestWidth(zoom, dpr);

  useEffect(() => {
    setZoom(1);
    setNatSize(null);
    if (bodyRef.current) {
      bodyRef.current.scrollLeft = 0;
      bodyRef.current.scrollTop = 0;
    }
  }, [idx, open]);

  useEffect(() => {
    if (!open || !bodyRef.current) return undefined;
    const el = bodyRef.current;
    const measure = () => {
      const w = Math.max(0, el.clientWidth - 32);
      const h = Math.max(0, el.clientHeight - 32);
      setBodySize((prev) => (prev.w === w && prev.h === h ? prev : { w, h }));
    };
    measure();
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(measure);
      ro.observe(el);
      return () => ro.disconnect();
    }
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [open]);

  useEffect(() => {
    return () => {
      if (objUrlRef.current) {
        URL.revokeObjectURL(objUrlRef.current);
        objUrlRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!open || !sheet) return undefined;
    const isSameSheet = loadedKeyRef.current === sheetKey;
    if (isSameSheet && loadedWidthRef.current >= wantedWidth && objUrlRef.current) {
      return undefined;
    }
    const path = buildSheetPreviewUrl(projectId, sheet, zoom, dpr);
    if (!path) {
      if (objUrlRef.current) {
        URL.revokeObjectURL(objUrlRef.current);
        objUrlRef.current = null;
      }
      loadedKeyRef.current = "";
      loadedWidthRef.current = 0;
      setImgState({ src: null, loading: false, error: true, width: 0 });
      return undefined;
    }
    let live = true;
    const ctrl = new AbortController();
    if (!isSameSheet) {
      if (objUrlRef.current) {
        URL.revokeObjectURL(objUrlRef.current);
        objUrlRef.current = null;
      }
      loadedKeyRef.current = "";
      loadedWidthRef.current = 0;
      setImgState({ src: null, loading: true, error: false, width: 0 });
    }
    authedFetch(path, { signal: ctrl.signal })
      .then(async (r) => (r.ok && (r.headers.get("content-type") || "").startsWith("image/") ? r.blob() : null))
      .then((blob) => {
        if (!live) return;
        if (!blob) {
          if (!isSameSheet) setImgState({ src: null, loading: false, error: true, width: 0 });
          return;
        }
        const nextUrl = URL.createObjectURL(blob);
        const prevUrl = objUrlRef.current;
        objUrlRef.current = nextUrl;
        loadedKeyRef.current = sheetKey;
        loadedWidthRef.current = wantedWidth;
        setImgState({ src: nextUrl, loading: false, error: false, width: wantedWidth });
        if (prevUrl) URL.revokeObjectURL(prevUrl);
      })
      .catch(() => {
        if (live && !isSameSheet) setImgState({ src: null, loading: false, error: true, width: 0 });
      });
    return () => {
      live = false;
      ctrl.abort();
    };
  }, [open, projectId, sheet, sheetKey, wantedWidth, zoom, dpr]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") { e.preventDefault(); onClose?.(); }
      else if (e.key === "ArrowLeft" && idx > 0) { e.preventDefault(); onIndexChange?.(idx - 1); }
      else if (e.key === "ArrowRight" && idx + 1 < total) { e.preventDefault(); onIndexChange?.(idx + 1); }
      else if (e.key === "+" || e.key === "=") { e.preventDefault(); setZoom((z) => Math.min(MAX_ZOOM, +(z + 0.25).toFixed(2))); }
      else if (e.key === "-") { e.preventDefault(); setZoom((z) => Math.max(MIN_ZOOM, +(z - 0.25).toFixed(2))); }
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

  const imgStyle = useMemo(() => {
    if (!natSize || !natSize.w || !natSize.h || !bodySize.w || !bodySize.h) {
      return undefined;
    }
    const fitScale = Math.min(bodySize.w / natSize.w, bodySize.h / natSize.h);
    const w = Math.max(64, Math.round(natSize.w * fitScale * zoom));
    const h = Math.max(64, Math.round(natSize.h * fitScale * zoom));
    return { width: `${w}px`, height: `${h}px`, maxWidth: "none", maxHeight: "none" };
  }, [natSize, bodySize, zoom]);

  const onStageMouseDown = (e) => {
    if (e.button !== 0 || zoom <= 1.05 || !bodyRef.current) return;
    e.preventDefault();
    draggedRef.current = false;
    panRef.current = {
      x: e.clientX,
      y: e.clientY,
      left: bodyRef.current.scrollLeft,
      top: bodyRef.current.scrollTop,
    };
    setPanning(true);
    const onMove = (ev) => {
      if (!panRef.current || !bodyRef.current) return;
      const dx = ev.clientX - panRef.current.x;
      const dy = ev.clientY - panRef.current.y;
      if (Math.abs(dx) > 4 || Math.abs(dy) > 4) draggedRef.current = true;
      bodyRef.current.scrollLeft = panRef.current.left - dx;
      bodyRef.current.scrollTop = panRef.current.top - dy;
    };
    const onUp = () => {
      panRef.current = null;
      setPanning(false);
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  if (!open || !sheet) return null;

  const sheetCode = sheet.sheet_no || tx("p.{{page}}", { page: sheet.page || idx + 1 });
  const sheetTitle = sheet.title || sheet.sheet_title || sheet.layout || tx("Untitled");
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
                disabled={zoom <= MIN_ZOOM}
                onClick={() => setZoom((z) => Math.max(MIN_ZOOM, +(z - 0.25).toFixed(2)))}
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
                disabled={zoom >= MAX_ZOOM}
                onClick={() => setZoom((z) => Math.min(MAX_ZOOM, +(z + 0.25).toFixed(2)))}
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
            {onDelete && sheet && (
              <button
                type="button"
                className="ot-btn ot-btn-sm ot-btn-ghost ds-delete"
                data-testid="sheet-preview-delete-btn"
                title={tx("Delete this sheet")}
                aria-label={tx("Delete {{code}}", { code: sheetCode })}
                onClick={() => onDelete(sheet)}
              >
                <Icon name="trash" size={14} />
                {tx("Delete")}
              </button>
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

        <div className={`ds-lightbox-body${zoom > 1.05 ? " is-zoomed" : ""}${panning ? " is-panning" : ""}`} ref={bodyRef}>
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
            <div className="ds-lightbox-stage" onMouseDown={onStageMouseDown}>
              <img
                src={imgState.src}
                alt={tx("Preview of {{code}}", { code: sheetCode })}
                style={imgStyle}
                draggable={false}
                onLoad={(e) => {
                  const nw = e.currentTarget.naturalWidth;
                  const nh = e.currentTarget.naturalHeight;
                  if (nw && nh) setNatSize((prev) => (prev && prev.w === nw && prev.h === nh ? prev : { w: nw, h: nh }));
                }}
                onClick={() => {
                  if (draggedRef.current) {
                    draggedRef.current = false;
                    return;
                  }
                  setZoom((z) => (z > 1.05 ? 1 : 2));
                }}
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
                  title={s.title || s.sheet_title || s.layout || chipCode}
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
