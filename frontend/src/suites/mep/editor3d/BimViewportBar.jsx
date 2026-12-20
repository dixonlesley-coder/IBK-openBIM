import { tx } from "../../../i18n/index.js";
import { Z } from "../../../lib/ui.js";

const RENDER_MODES = [
  { id: "shaded", label: "Solid" },
  { id: "xray", label: "X-Ray" },
  { id: "wireframe", label: "Wire" },
];

const CAMERA_PRESETS = [
  { id: "iso", label: "Iso" },
  { id: "plan", label: "Top" },
  { id: "front", label: "Front" },
  { id: "side", label: "Side" },
];

export default function BimViewportBar({
  renderMode = "shaded",
  onRenderModeChange,
  onCameraPreset,
  sectionBoxEnabled = false,
  onToggleSectionBox,
  hasBimSelection = false,
  selectedBimId = null,
  isolateBimId = null,
  ghostOthersId = null,
  onIsolateSelected,
  onGhostOthersSelected,
  onClearVisibilityFilter,
}) {
  const isIsolated = Boolean(isolateBimId && selectedBimId && isolateBimId === selectedBimId);
  const isGhosted = Boolean(ghostOthersId && selectedBimId && ghostOthersId === selectedBimId);
  const hasActiveFilter = Boolean(isolateBimId || ghostOthersId);

  const pillBtn = (active = false, tone = "default") => ({
    padding: "4px 9px",
    fontSize: 11,
    fontFamily: "var(--f-mono)",
    fontWeight: active ? 600 : 500,
    cursor: "pointer",
    border: `1px solid ${
      active
        ? tone === "warn"
          ? "var(--c-warning)"
          : "var(--cobalt)"
        : "transparent"
    }`,
    background: active
      ? tone === "warn"
        ? "var(--paper-shadow)"
        : "var(--cobalt)"
      : "transparent",
    color: active
      ? tone === "warn"
        ? "var(--c-warning)"
        : "var(--accent-contrast)"
      : "var(--ink)",
    borderRadius: "var(--r-1)",
    whiteSpace: "nowrap",
    lineHeight: 1.2,
    transition: "background var(--t-fast) var(--ease), color var(--t-fast) var(--ease)",
  });

  const divider = {
    width: 1,
    height: 18,
    background: "var(--ink-faint)",
    margin: "0 2px",
    flexShrink: 0,
  };

  return (
    <div
      data-bim-viewport-bar="1"
      style={{
        position: "absolute",
        bottom: 14,
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: Z.canvasUi,
        display: "flex",
        alignItems: "center",
        gap: 3,
        padding: "4px 6px",
        background: "color-mix(in srgb, var(--paper-cream) 88%, transparent)",
        backdropFilter: "blur(10px)",
        WebkitBackdropFilter: "blur(10px)",
        border: "1px solid var(--ink-faint)",
        borderRadius: "var(--r-1)",
        boxShadow: "var(--shadow-pop)",
        maxWidth: "calc(100% - 24px)",
        overflowX: "auto",
      }}
    >
      {/* Render mode group */}
      <div
        role="group"
        aria-label={tx("Render mode")}
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 2,
          padding: 2,
          background: "var(--paper-bright)",
          borderRadius: "var(--r-1)",
          border: "1px solid var(--ink-faint)",
        }}
      >
        {RENDER_MODES.map((m) => (
          <button
            key={m.id}
            type="button"
            data-render-mode={m.id}
            style={pillBtn(renderMode === m.id)}
            onClick={() => onRenderModeChange?.(m.id)}
          >
            {tx(m.label)}
          </button>
        ))}
      </div>

      <div style={divider} />

      {/* Camera presets */}
      <div role="group" aria-label={tx("Camera view")} style={{ display: "inline-flex", alignItems: "center", gap: 2 }}>
        {CAMERA_PRESETS.map((c) => (
          <button
            key={c.id}
            type="button"
            data-camera-preset={c.id}
            style={pillBtn(false)}
            onClick={() => onCameraPreset?.(c.id)}
            title={tx("Camera: {{view}}", { view: tx(c.label) })}
          >
            {tx(c.label)}
          </button>
        ))}
      </div>

      <div style={divider} />

      {/* Section Box toggle */}
      <button
        type="button"
        data-viewport-section-box="1"
        style={pillBtn(sectionBoxEnabled)}
        onClick={() => onToggleSectionBox?.()}
        title={tx("Toggle 3D Section Box clipping planes")}
      >
        {tx("Section Box")}
      </button>

      {/* Selection isolation / ghost controls */}
      {(hasBimSelection || hasActiveFilter) && (
        <>
          <div style={divider} />
          <div style={{ display: "inline-flex", alignItems: "center", gap: 2 }}>
            {hasBimSelection && (
              <>
                <button
                  type="button"
                  data-viewport-isolate="1"
                  style={pillBtn(isIsolated)}
                  onClick={() => onIsolateSelected?.()}
                  title={tx("Show only the selected BIM element")}
                >
                  {tx("Isolate")}
                </button>
                <button
                  type="button"
                  data-viewport-ghost="1"
                  style={pillBtn(isGhosted)}
                  onClick={() => onGhostOthersSelected?.()}
                  title={tx("Keep selected element solid and ghost all others")}
                >
                  {tx("Ghost Others")}
                </button>
              </>
            )}
            {(hasActiveFilter || hasBimSelection) && (
              <button
                type="button"
                data-viewport-clear="1"
                style={pillBtn(hasActiveFilter, "warn")}
                onClick={() => onClearVisibilityFilter?.()}
                title={tx("Clear isolate / ghost filter (Esc)")}
              >
                {tx("Clear")}
              </button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
