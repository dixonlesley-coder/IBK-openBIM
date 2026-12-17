// Interactive 2-Point Visual Sheet Alignment Picker modal.
// Lets estimators click Point 1 (world origin / grid intersection) and optional Point 2
// (X-axis direction or second known world coordinate) directly on the rendered plan sheet,
// shows live crosshair pins + rotation angle, and persists via PUT /api/projects/{id}/bim/align-sheets/{sheet_id}.
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api.js";
import { authedFetch } from "../../authToken.js";
import { tx } from "../../i18n/index.js";
import { SVG } from "../../lib/ui.js";
import {
  buildSheetAlignmentPayload,
  clickToCanvasPx,
  computeTwoPointAlignmentPreview,
  parsePagePtHeader,
  sheetImageUrl,
  sheetThumbUrl,
} from "./sheetAlignmentMath.js";

const ZOOM_STEPS = [1, 1.5, 2, 3];

export {
  buildSheetAlignmentPayload,
  clickToCanvasPx,
  computeTwoPointAlignmentPreview,
  parsePagePtHeader,
  sheetImageUrl,
  sheetThumbUrl,
};

export default function SheetAlignmentPickerModal({
  open = false,
  projectId,
  sheetId,
  sheetName = "",
  alignment = null,
  onClose,
  onSaved,
}) {
  const [imgSrc, setImgSrc] = useState("");
  const [imgLoading, setImgLoading] = useState(false);
  const [imgErr, setImgErr] = useState("");
  const [canvasDims, setCanvasDims] = useState({ w: 0, h: 0 });
  const [zoom, setZoom] = useState(1);

  // Picked points stored as { norm: [u, v], px: [x_px, y_px] }
  const [p1, setP1] = useState(null);
  const [p2, setP2] = useState(null);
  const [activeStep, setActiveStep] = useState(1); // 1 or 2
  const [hoverPx, setHoverPx] = useState(null);

  // Target world coordinates & 2nd-point mode ("x_axis" | "two_point_coords")
  const [t1x, setT1x] = useState("0.00");
  const [t1y, setT1y] = useState("0.00");
  const [p2Mode, setP2Mode] = useState("x_axis");
  const [t2x, setT2x] = useState("10.00");
  const [t2y, setT2y] = useState("0.00");

  const [saving, setSaving] = useState(false);
  const [saveErr, setSaveErr] = useState("");
  const imgRef = useRef(null);

  // Reset picker state whenever modal opens for a sheet
  useEffect(() => {
    if (!open || !sheetId) return;
    setP1(null);
    setP2(null);
    setActiveStep(1);
    setHoverPx(null);
    setZoom(1);
    setT1x("0.00");
    setT1y("0.00");
    setP2Mode("x_axis");
    setT2x("10.00");
    setT2y("0.00");
    setSaveErr("");
  }, [open, sheetId]);

  // Fetch rendered sheet PNG (2.0 px/pt page metadata in X-Sheet-Page-Pt header, fallback to thumb)
  useEffect(() => {
    if (!open || !projectId || !sheetId) return undefined;
    let alive = true;
    let objectUrl = "";
    setImgLoading(true);
    setImgErr("");
    setImgSrc("");
    setCanvasDims({ w: 0, h: 0 });

    (async () => {
      try {
        let res = await authedFetch(sheetImageUrl(projectId, sheetId, 1400));
        let dims = res.ok ? parsePagePtHeader(res.headers?.get?.("x-sheet-page-pt")) : null;
        if (!res.ok) {
          res = await authedFetch(sheetThumbUrl(projectId, sheetId, 1400));
          dims = null;
        }
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        const blob = await res.blob();
        if (!alive) return;
        objectUrl = URL.createObjectURL(blob);
        setImgSrc(objectUrl);
        if (dims) {
          setCanvasDims({ w: dims.canvasW, h: dims.canvasH });
        }
      } catch (err) {
        if (alive) {
          setImgErr(String(err?.message || err));
        }
      } finally {
        if (alive) setImgLoading(false);
      }
    })();

    return () => {
      alive = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [open, projectId, sheetId]);

  // Close on Escape
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose?.();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, onClose]);

  const effectiveMode = p2 ? p2Mode : "one_point";
  const preview = useMemo(
    () =>
      computeTwoPointAlignmentPreview({
        p1Px: p1?.px || null,
        p2Px: p2?.px || null,
        target1M: [Number(t1x), Number(t1y)],
        target2M: p2Mode === "two_point_coords" ? [Number(t2x), Number(t2y)] : null,
        mode: effectiveMode,
        currentMpp: Number(alignment?.meters_per_px || 0),
        currentRotDeg: Number(alignment?.rotation_deg || 0),
      }),
    [p1, p2, t1x, t1y, t2x, t2y, p2Mode, effectiveMode, alignment?.meters_per_px, alignment?.rotation_deg]
  );

  if (!open) return null;

  function resolveImageCoords(e) {
    const imgEl = imgRef.current;
    if (!imgEl) return null;
    const rect = imgEl.getBoundingClientRect();
    if (!(rect.width > 0 && rect.height > 0)) return null;
    const u = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const v = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
    const cw = canvasDims.w > 0 ? canvasDims.w : imgEl.naturalWidth || rect.width;
    const ch = canvasDims.h > 0 ? canvasDims.h : imgEl.naturalHeight || rect.height;
    return { norm: [u, v], px: clickToCanvasPx(u, v, cw, ch) };
  }

  function handleImageClick(e) {
    const hit = resolveImageCoords(e);
    if (!hit) return;
    setSaveErr("");
    if (activeStep === 1) {
      setP1(hit);
      setActiveStep(2);
    } else {
      setP2(hit);
    }
  }

  function handleImageMove(e) {
    const hit = resolveImageCoords(e);
    setHoverPx(hit ? hit.px : null);
  }

  async function handleSave() {
    if (!p1 || !preview.valid || saving) return;
    setSaving(true);
    setSaveErr("");
    try {
      const payload = buildSheetAlignmentPayload({
        p1Px: p1.px,
        p2Px: p2?.px || null,
        target1M: [Number(t1x), Number(t1y)],
        target2M: p2 && p2Mode === "two_point_coords" ? [Number(t2x), Number(t2y)] : null,
        mode: effectiveMode,
      });
      const res = await api.bimSetSheetAlignment(projectId, sheetId, payload);
      await onSaved?.(res);
      onClose?.();
    } catch (err) {
      setSaveErr(String(err?.message || err));
    } finally {
      setSaving(false);
    }
  }

  const label = sheetName || sheetId;

  return (
    <div
      className="mep-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={tx("2-Point Sheet Alignment Picker")}
      data-testid="sheet-align-picker-modal"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <div
        className="mep-modal"
        style={{ width: "min(980px, 96vw)", maxHeight: "92vh" }}
      >
        {/* Header */}
        <div className="mep-card-title" style={{ marginBottom: 0 }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 0 }}>
            <span>{tx("2-Point Visual Sheet Alignment")}</span>
            <span className="mep-mono" style={{ fontSize: "var(--fs-xs)", color: "var(--ink-muted)", fontWeight: 400 }}>
              {label}
            </span>
          </div>
          <button type="button" className="ot-btn ot-btn-sm" onClick={onClose}>
            {tx("Close")}
          </button>
        </div>

        {/* Step Bar & Zoom Controls */}
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            padding: "8px 10px",
            background: "var(--surface-sunk)",
            border: "1px solid var(--ink-faint)",
            borderRadius: "var(--r-1)",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <button
              type="button"
              className={`ot-btn ot-btn-sm ${activeStep === 1 ? "ot-btn-primary" : ""}`}
              onClick={() => setActiveStep(1)}
            >
              {p1 ? tx("1. Origin Point ✓") : tx("1. Click Origin Point")}
            </button>
            <button
              type="button"
              className={`ot-btn ot-btn-sm ${activeStep === 2 ? "ot-btn-primary" : ""}`}
              disabled={!p1}
              onClick={() => setActiveStep(2)}
            >
              {p2 ? tx("2. Second Point ✓") : tx("2. Click Second Point (optional)")}
            </button>
            {(p1 || p2) && (
              <button
                type="button"
                className="ot-btn ot-btn-sm"
                onClick={() => {
                  setP1(null);
                  setP2(null);
                  setActiveStep(1);
                }}
              >
                {tx("Clear Points")}
              </button>
            )}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
            <span style={{ fontSize: "var(--fs-xs)", color: "var(--ink-muted)" }}>{tx("Zoom")}</span>
            {ZOOM_STEPS.map((z) => (
              <button
                key={z}
                type="button"
                className={`ot-btn ot-btn-sm ${zoom === z ? "ot-btn-primary" : ""}`}
                onClick={() => setZoom(z)}
              >
                {`${z}×`}
              </button>
            ))}
          </div>
        </div>

        {/* Interactive Hint */}
        <div style={{ fontSize: "var(--fs-xs)", color: "var(--ink-soft)" }}>
          {activeStep === 1
            ? tx("Step 1: Click a known reference point on the sheet (e.g. Grid A-1 or building corner) to pin Point 1.")
            : tx("Step 2: Click a second point along the +X axis or a second grid intersection (or save now for a 1-point origin pin).")}
        </div>

        {/* Interactive Sheet Viewport */}
        <div
          style={{
            position: "relative",
            width: "100%",
            height: "min(52vh, 480px)",
            overflow: "auto",
            background: "var(--well)",
            border: "1px solid var(--ink-faint)",
            borderRadius: "var(--r-1)",
          }}
        >
          {imgLoading && (
            <div style={{ padding: 24, display: "flex", flexDirection: "column", gap: 10, alignItems: "center", justifyContent: "center", height: "100%" }}>
              <div className="skeleton" style={{ width: "60%", height: 14 }} />
              <span style={{ fontSize: "var(--fs-xs)", color: "var(--ink-muted)" }}>{tx("Rendering plan sheet…")}</span>
            </div>
          )}
          {!imgLoading && imgErr && (
            <div style={{ padding: 24, textAlign: "center", color: "var(--c-danger)", fontSize: "var(--fs-s)" }}>
              {tx("Could not render sheet image ({{err}}).", { err: imgErr })}
            </div>
          )}
          {!imgLoading && !imgErr && imgSrc && (
            <div
              style={{
                position: "relative",
                display: "inline-block",
                width: `${zoom * 100}%`,
                minWidth: "100%",
                cursor: "crosshair",
                userSelect: "none",
              }}
              onClick={handleImageClick}
              onMouseMove={handleImageMove}
              onMouseLeave={() => setHoverPx(null)}
            >
              <img
                ref={imgRef}
                src={imgSrc}
                alt={tx("Plan sheet {{name}} for visual alignment", { name: label })}
                draggable={false}
                onLoad={(e) => {
                  if (!(canvasDims.w > 0 && canvasDims.h > 0)) {
                    setCanvasDims({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight });
                  }
                }}
                style={{ display: "block", width: "100%", height: "auto" }}
              />
              {/* Live SVG Crosshair Overlay */}
              <svg
                viewBox="0 0 1000 1000"
                preserveAspectRatio="none"
                style={{
                  position: "absolute",
                  inset: 0,
                  width: "100%",
                  height: "100%",
                  pointerEvents: "none",
                }}
              >
                {p1 && p2 && (
                  <line
                    x1={p1.norm[0] * 1000}
                    y1={p1.norm[1] * 1000}
                    x2={p2.norm[0] * 1000}
                    y2={p2.norm[1] * 1000}
                    stroke={SVG.cobalt}
                    strokeWidth={2}
                    strokeDasharray="6 4"
                    vectorEffect="non-scaling-stroke"
                  />
                )}
              </svg>
              {p1 && (
                <div
                  style={{
                    position: "absolute",
                    left: `${p1.norm[0] * 100}%`,
                    top: `${p1.norm[1] * 100}%`,
                    transform: "translate(-50%, -50%)",
                    pointerEvents: "none",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                  }}
                >
                  <svg width="28" height="28" viewBox="0 0 28 28" aria-hidden="true">
                    <circle cx="14" cy="14" r="9" fill="none" stroke={SVG.cobalt} strokeWidth="2.2" />
                    <line x1="14" y1="1" x2="14" y2="27" stroke={SVG.cobalt} strokeWidth="1.6" />
                    <line x1="1" y1="14" x2="27" y2="14" stroke={SVG.cobalt} strokeWidth="1.6" />
                    <circle cx="14" cy="14" r="2.2" fill={SVG.cobalt} />
                  </svg>
                  <span
                    className="mep-badge mep-badge-accent"
                    style={{ position: "absolute", left: 18, top: -16, whiteSpace: "nowrap" }}
                  >
                    P1
                  </span>
                </div>
              )}
              {p2 && (
                <div
                  style={{
                    position: "absolute",
                    left: `${p2.norm[0] * 100}%`,
                    top: `${p2.norm[1] * 100}%`,
                    transform: "translate(-50%, -50%)",
                    pointerEvents: "none",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                  }}
                >
                  <svg width="28" height="28" viewBox="0 0 28 28" aria-hidden="true">
                    <circle cx="14" cy="14" r="9" fill="none" stroke={SVG.positive} strokeWidth="2.2" />
                    <line x1="14" y1="1" x2="14" y2="27" stroke={SVG.positive} strokeWidth="1.6" />
                    <line x1="1" y1="14" x2="27" y2="14" stroke={SVG.positive} strokeWidth="1.6" />
                    <circle cx="14" cy="14" r="2.2" fill={SVG.positive} />
                  </svg>
                  <span
                    className="mep-badge mep-badge-ok"
                    style={{ position: "absolute", left: 18, top: -16, whiteSpace: "nowrap" }}
                  >
                    P2
                  </span>
                </div>
              )}
            </div>
          )}
        </div>

        {/* World Target Inputs */}
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 12 }}>
          <div
            style={{
              padding: "8px 10px",
              background: "var(--surface-pop)",
              border: "1px solid var(--ink-faint)",
              borderRadius: "var(--r-1)",
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
              <span style={{ fontSize: "var(--fs-xs)", fontWeight: 700 }}>{tx("Point 1 World Target (m)")}</span>
              <span className="mep-mono" style={{ fontSize: "var(--fs-xs)", color: "var(--ink-muted)" }}>
                {p1 ? `(${p1.px[0].toFixed(1)}, ${p1.px[1].toFixed(1)}) px` : tx("Not picked")}
              </span>
            </div>
            <div className="mep-field-row" style={{ marginBottom: 0 }}>
              <div className="mep-field">
                <label>{tx("X1 (m)")}</label>
                <input
                  type="number"
                  step="0.1"
                  className="mep-input mep-input-sm mep-mono"
                  value={t1x}
                  onChange={(e) => setT1x(e.target.value)}
                />
              </div>
              <div className="mep-field">
                <label>{tx("Y1 (m)")}</label>
                <input
                  type="number"
                  step="0.1"
                  className="mep-input mep-input-sm mep-mono"
                  value={t1y}
                  onChange={(e) => setT1y(e.target.value)}
                />
              </div>
            </div>
          </div>

          <div
            style={{
              padding: "8px 10px",
              background: "var(--surface-pop)",
              border: "1px solid var(--ink-faint)",
              borderRadius: "var(--r-1)",
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
              <span style={{ fontSize: "var(--fs-xs)", fontWeight: 700 }}>{tx("Point 2 Mode (Optional)")}</span>
              <span className="mep-mono" style={{ fontSize: "var(--fs-xs)", color: "var(--ink-muted)" }}>
                {p2 ? `(${p2.px[0].toFixed(1)}, ${p2.px[1].toFixed(1)}) px` : tx("1-point origin pin")}
              </span>
            </div>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: "var(--fs-xs)", cursor: "pointer" }}>
                <input
                  type="radio"
                  name="p2Mode"
                  checked={p2Mode === "x_axis"}
                  onChange={() => setP2Mode("x_axis")}
                />
                <span>{tx("Align to +X axis")}</span>
              </label>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: "var(--fs-xs)", cursor: "pointer" }}>
                <input
                  type="radio"
                  name="p2Mode"
                  checked={p2Mode === "two_point_coords"}
                  onChange={() => setP2Mode("two_point_coords")}
                />
                <span>{tx("World (X2, Y2) m")}</span>
              </label>
            </div>
            {p2Mode === "two_point_coords" && (
              <div className="mep-field-row" style={{ marginBottom: 0 }}>
                <div className="mep-field">
                  <label>{tx("X2 (m)")}</label>
                  <input
                    type="number"
                    step="0.1"
                    className="mep-input mep-input-sm mep-mono"
                    value={t2x}
                    onChange={(e) => setT2x(e.target.value)}
                  />
                </div>
                <div className="mep-field">
                  <label>{tx("Y2 (m)")}</label>
                  <input
                    type="number"
                    step="0.1"
                    className="mep-input mep-input-sm mep-mono"
                    value={t2y}
                    onChange={(e) => setT2y(e.target.value)}
                  />
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Computed Alignment Preview Bar */}
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 10,
            padding: "8px 10px",
            background: "var(--surface-sunk)",
            border: "1px solid var(--ink-faint)",
            borderRadius: "var(--r-1)",
            fontSize: "var(--fs-xs)",
          }}
        >
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 10 }}>
            <span className="mep-badge mep-badge-accent">
              {tx("Rotation: {{deg}}°", { deg: preview.rotationDeg.toFixed(2) })}
            </span>
            {p2 && preview.pixelDistance > 0 && (
              <span className="mep-mono" style={{ color: "var(--ink-soft)" }}>
                {tx("Span: {{px}} px", { px: preview.pixelDistance.toFixed(1) })}
              </span>
            )}
            {preview.metersPerPx > 0 && (
              <span className="mep-mono" style={{ color: "var(--ink-soft)" }}>
                {tx("Scale: {{mpp}} m/px", { mpp: preview.metersPerPx.toFixed(6) })}
              </span>
            )}
            {hoverPx && (
              <span className="mep-mono" style={{ color: "var(--ink-muted)" }}>
                {tx("Cursor: ({{x}}, {{y}}) px", { x: hoverPx[0].toFixed(0), y: hoverPx[1].toFixed(0) })}
              </span>
            )}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button type="button" className="ot-btn ot-btn-sm" onClick={onClose}>
              {tx("Cancel")}
            </button>
            <button
              type="button"
              className="ot-btn ot-btn-primary ot-btn-sm"
              data-testid="sheet-align-picker-save"
              disabled={!p1 || !preview.valid || saving}
              onClick={handleSave}
            >
              {saving ? tx("Saving alignment…") : tx("Apply Sheet Alignment")}
            </button>
          </div>
        </div>

        {(saveErr || (!preview.valid && p1)) && (
          <div className="mep-badge mep-badge-danger" style={{ padding: "6px 10px" }}>
            {saveErr || preview.error}
          </div>
        )}
      </div>
    </div>
  );
}
