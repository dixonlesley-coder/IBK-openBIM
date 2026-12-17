import { useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "../../brand/icons.jsx";
import { tx } from "../../i18n/index.js";

function CadGlyph({ kind, size = 15 }) {
  const common = {
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.65,
    strokeLinecap: "square",
    strokeLinejoin: "miter",
    "aria-hidden": "true",
    focusable: "false",
  };

  switch (kind) {
    case "LINE":
      return (
        <svg {...common}>
          <line x1="4" y1="19" x2="20" y2="5" />
          <rect x="2.5" y="17.5" width="3" height="3" fill="currentColor" stroke="none" />
          <rect x="18.5" y="3.5" width="3" height="3" fill="currentColor" stroke="none" />
        </svg>
      );
    case "PLINE":
      return (
        <svg {...common}>
          <polyline points="4,18 9,7 16,14 20,5" />
          <circle cx="4" cy="18" r="1.4" fill="currentColor" stroke="none" />
          <circle cx="9" cy="7" r="1.4" fill="currentColor" stroke="none" />
          <circle cx="16" cy="14" r="1.4" fill="currentColor" stroke="none" />
          <circle cx="20" cy="5" r="1.4" fill="currentColor" stroke="none" />
        </svg>
      );
    case "CIRCLE":
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="7.5" />
          <circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none" />
        </svg>
      );
    case "ARC":
      return (
        <svg {...common}>
          <path d="M5 18 A 12 12 0 0 1 19 6" />
          <circle cx="5" cy="18" r="1.4" fill="currentColor" stroke="none" />
          <circle cx="19" cy="6" r="1.4" fill="currentColor" stroke="none" />
        </svg>
      );
    case "ELLIPSE":
      return (
        <svg {...common}>
          <ellipse cx="12" cy="12" rx="9" ry="5.2" transform="rotate(-20 12 12)" />
        </svg>
      );
    case "SPLINE":
      return (
        <svg {...common}>
          <path d="M4 18 C 7 5, 16 19, 20 6" />
          <circle cx="4" cy="18" r="1.3" fill="currentColor" stroke="none" />
          <circle cx="20" cy="6" r="1.3" fill="currentColor" stroke="none" />
        </svg>
      );
    case "POLYGON":
      return (
        <svg {...common}>
          <polygon points="12,3.5 20,9.5 17,19 7,19 4,9.5" />
        </svg>
      );
    case "HATCH":
      return (
        <svg {...common}>
          <rect x="4" y="4" width="16" height="16" />
          <line x1="4" y1="12" x2="12" y2="4" />
          <line x1="4" y1="20" x2="20" y2="4" />
          <line x1="12" y1="20" x2="20" y2="12" />
        </svg>
      );
    case "BLOCK":
      return (
        <svg {...common}>
          <rect x="4" y="4" width="16" height="16" strokeDasharray="3 2" />
          <rect x="8.5" y="8.5" width="7" height="7" />
          <circle cx="12" cy="12" r="1.2" fill="currentColor" stroke="none" />
        </svg>
      );
    case "WALL":
      return (
        <svg {...common}>
          <path d="M4 8 H 20 M4 16 H 20 M4 8 V 16 M20 8 V 16" />
          <line x1="8" y1="16" x2="12" y2="8" strokeWidth="1.1" />
          <line x1="13" y1="16" x2="17" y2="8" strokeWidth="1.1" />
        </svg>
      );
    case "MOVE":
      return (
        <svg {...common}>
          <path d="M12 3 V 21 M3 12 H 21" />
          <path d="M9.5 5.5 L 12 3 L 14.5 5.5 M9.5 18.5 L 12 21 L 14.5 18.5 M5.5 9.5 L 3 12 L 5.5 14.5 M18.5 9.5 L 21 12 L 18.5 14.5" />
        </svg>
      );
    case "ROTATE":
      return (
        <svg {...common}>
          <path d="M19 12 A 7 7 0 1 1 16.5 6.6" />
          <polyline points="17,3.5 17,7 13.5,7" />
        </svg>
      );
    case "MIRROR":
      return (
        <svg {...common}>
          <polygon points="9,6 3.5,18 9,18" />
          <polygon points="15,6 20.5,18 15,18" fill="currentColor" stroke="none" />
          <line x1="12" y1="3" x2="12" y2="21" strokeDasharray="3 2.5" />
        </svg>
      );
    case "SCALE":
      return (
        <svg {...common}>
          <rect x="4" y="12" width="8" height="8" />
          <rect x="4" y="4" width="16" height="16" strokeDasharray="3 2" />
          <path d="M13 11 L 18 6 M14 6 H 18 V 10" />
        </svg>
      );
    case "OFFSET":
      return (
        <svg {...common}>
          <path d="M4 16 A 12 12 0 0 1 16 4" />
          <path d="M8.5 20 A 11.5 11.5 0 0 1 20 8.5" strokeDasharray="3 2" />
        </svg>
      );
    case "TRIM":
      return (
        <svg {...common}>
          <line x1="12" y1="3" x2="12" y2="21" />
          <line x1="4" y1="12" x2="12" y2="12" />
          <line x1="14" y1="12" x2="20" y2="12" strokeDasharray="2.5 2.5" />
        </svg>
      );
    case "EXTEND":
      return (
        <svg {...common}>
          <line x1="18" y1="4" x2="18" y2="20" />
          <line x1="4" y1="12" x2="12" y2="12" />
          <path d="M12 12 H 17 M14.5 9.5 L 17 12 L 14.5 14.5" />
        </svg>
      );
    case "FILLET":
      return (
        <svg {...common}>
          <path d="M4 19 V 11 A 7 7 0 0 1 11 4 H 19" />
        </svg>
      );
    case "CHAMFER":
      return (
        <svg {...common}>
          <path d="M4 19 V 10 L 10 4 H 19" />
        </svg>
      );
    case "STRETCH":
      return (
        <svg {...common}>
          <rect x="4" y="7" width="9" height="10" />
          <line x1="13" y1="7" x2="19" y2="7" strokeDasharray="2 2" />
          <line x1="13" y1="17" x2="19" y2="17" strokeDasharray="2 2" />
          <path d="M15 12 H 21 M18.5 9.5 L 21 12 L 18.5 14.5" />
        </svg>
      );
    case "EXPLODE":
      return (
        <svg {...common}>
          <rect x="7" y="7" width="10" height="10" strokeDasharray="3 2" />
          <path d="M7 7 L 3.5 3.5 M17 7 L 20.5 3.5 M7 17 L 3.5 20.5 M17 17 L 20.5 20.5" />
        </svg>
      );
    case "JOIN":
      return (
        <svg {...common}>
          <line x1="3" y1="12" x2="9" y2="12" />
          <line x1="15" y1="12" x2="21" y2="12" />
          <path d="M10 9 L 12 12 L 10 15 M14 9 L 12 12 L 14 15" />
        </svg>
      );
    case "DIST":
      return (
        <svg {...common}>
          <line x1="4" y1="16" x2="20" y2="8" />
          <line x1="4" y1="12" x2="4" y2="20" />
          <line x1="20" y1="4" x2="20" y2="12" />
        </svg>
      );
    case "ROOM":
      return (
        <svg {...common}>
          <path d="M4 5 H 20 V 19 H 4 Z" />
          <path d="M12 8.5 L 13.5 11.5 L 16.5 12 L 13.5 13 L 12 16 L 10.5 13 L 7.5 12 L 10.5 11.5 Z" fill="currentColor" stroke="none" />
        </svg>
      );
    case "BIND":
      return (
        <svg {...common}>
          <path d="M10 14 L 14 10" />
          <path d="M8.5 10.5 L 6 13 a 3.5 3.5 0 0 0 5 5 l 2.5 -2.5" />
          <path d="M15.5 13.5 L 18 11 a 3.5 3.5 0 0 0 -5 -5 l -2.5 2.5" />
        </svg>
      );
    case "FINISHES":
      return (
        <svg {...common}>
          <rect x="4" y="4" width="16" height="16" />
          <line x1="4" y1="12" x2="20" y2="12" />
          <line x1="12" y1="4" x2="12" y2="12" />
          <line x1="9" y1="12" x2="9" y2="20" />
          <line x1="15" y1="12" x2="15" y2="20" />
        </svg>
      );
    default:
      return <Icon name="spec" size={size} />;
  }
}

const DRAW_TOOLS = [
  { id: "SELECT", label: "Select", alias: "ESC", icon: "select" },
  { id: "LINE", label: "Line", alias: "L", glyph: "LINE" },
  { id: "PLINE", label: "Polyline", alias: "PL", glyph: "PLINE" },
  { id: "RECTANG", label: "Rect", alias: "REC", icon: "rectTool" },
  { id: "CIRCLE", label: "Circle", alias: "C", glyph: "CIRCLE" },
  { id: "ARC", label: "Arc", alias: "A", glyph: "ARC", compactHide: true },
  { id: "ELLIPSE", label: "Ellipse", alias: "EL", glyph: "ELLIPSE", compactHide: true },
  { id: "SPLINE", label: "Spline", alias: "SPL", glyph: "SPLINE", compactHide: true },
  { id: "POLYGON", label: "Polygon", alias: "POL", glyph: "POLYGON", compactHide: true },
  { id: "HATCH", label: "Hatch", alias: "H", glyph: "HATCH", compactHide: true },
  { id: "TEXT", label: "Text", alias: "T", icon: "textNote", compactHide: true },
  { id: "DIM", label: "Dimension", alias: "DIM", icon: "dimension", compactHide: true },
  { id: "INSERT", label: "Block", alias: "I", glyph: "BLOCK", compactHide: true },
  { id: "WALL", label: "Wall", alias: "WALL", glyph: "WALL" },
];

const MODIFY_TOOLS = [
  { id: "MOVE", label: "Move", alias: "M", glyph: "MOVE" },
  { id: "COPY", label: "Copy", alias: "CO", icon: "copy" },
  { id: "ROTATE", label: "Rotate", alias: "RO", glyph: "ROTATE", compactHide: true },
  { id: "MIRROR", label: "Mirror", alias: "MI", glyph: "MIRROR", compactHide: true },
  { id: "SCALE", label: "Scale", alias: "SC", glyph: "SCALE", compactHide: true },
  { id: "OFFSET", label: "Offset", alias: "O", glyph: "OFFSET" },
  { id: "TRIM", label: "Trim", alias: "TR", glyph: "TRIM" },
  { id: "EXTEND", label: "Extend", alias: "EX", glyph: "EXTEND", compactHide: true },
  { id: "FILLET", label: "Fillet", alias: "F", glyph: "FILLET", compactHide: true },
  { id: "CHAMFER", label: "Chamfer", alias: "CHA", glyph: "CHAMFER", compactHide: true },
  { id: "STRETCH", label: "Stretch", alias: "S", glyph: "STRETCH", compactHide: true },
  { id: "EXPLODE", label: "Explode", alias: "X", glyph: "EXPLODE", compactHide: true },
  { id: "JOIN", label: "Join", alias: "J", glyph: "JOIN", compactHide: true },
  { id: "ERASE", label: "Erase", alias: "E", icon: "trash" },
];

const INQUIRY_TOOLS = [
  { id: "DIST", label: "Distance", alias: "DI", glyph: "DIST", compactHide: true },
  { id: "AREA", label: "Area", alias: "AA", icon: "area", compactHide: true },
];

/**
 * Mode-aware CAD Ribbon & Takeoff/CAD Draft mode toggle.
 * @param {object} props
 * @param {boolean} [props.isCadSheet]
 * @param {"takeoff"|"cad"} [props.mode]
 * @param {(nextMode: "takeoff"|"cad") => void} [props.onModeChange]
 * @param {string} [props.activeCommand]
 * @param {(cmdId: string) => void} [props.onCommand]
 * @param {number} [props.selectedCount]
 * @param {boolean} [props.layersOpen]
 * @param {boolean} [props.propertiesOpen]
 * @param {boolean} [props.finishesOpen]
 * @param {boolean} [props.canUndo]
 * @param {boolean} [props.canRedo]
 * @param {boolean} [props.darkMode]
 * @param {boolean} [props.readOnly]
 * @param {() => void} [props.onUndo]
 * @param {() => void} [props.onRedo]
 * @param {() => void} [props.onBindSelected]
 * @param {() => void} [props.onPickRoom]
 * @param {() => void} [props.onCountSimilarBlocks]
 * @param {() => void} [props.onToggleLayers]
 * @param {() => void} [props.onToggleProperties]
 * @param {() => void} [props.onToggleFinishes]
 * @param {() => void} [props.onOpenExport]
 * @param {() => void} [props.onNewCadSheet]
 */
export default function CadRibbon({
  isCadSheet = false,
  mode = "takeoff",
  onModeChange,
  activeCommand = "SELECT",
  onCommand,
  selectedCount = 0,
  layersOpen = false,
  propertiesOpen = false,
  finishesOpen = false,
  canUndo = false,
  canRedo = false,
  darkMode = true,
  readOnly = false,
  onUndo,
  onRedo,
  onBindSelected,
  onPickRoom,
  onCountSimilarBlocks,
  onToggleLayers,
  onToggleProperties,
  onToggleFinishes,
  onOpenExport,
  onNewCadSheet,
}) {
  const scrollRef = useRef(null);
  const [scrollEdge, setScrollEdge] = useState({ left: false, right: false });

  const syncScrollEdges = useCallback(() => {
    const el = scrollRef.current;
    if (!el) {
      setScrollEdge((prev) => (prev.left || prev.right ? { left: false, right: false } : prev));
      return;
    }
    const left = el.scrollLeft > 2;
    const right = el.scrollLeft + el.clientWidth < el.scrollWidth - 2;
    setScrollEdge((prev) => (prev.left === left && prev.right === right ? prev : { left, right }));
  }, []);

  useEffect(() => {
    syncScrollEdges();
    const el = scrollRef.current;
    if (!el || typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", syncScrollEdges);
      return () => window.removeEventListener("resize", syncScrollEdges);
    }
    const ro = new ResizeObserver(syncScrollEdges);
    ro.observe(el);
    return () => ro.disconnect();
  }, [syncScrollEdges, mode, isCadSheet]);

  if (!isCadSheet && !onNewCadSheet) return null;

  const normalizedCmd = String(activeCommand || "SELECT").toUpperCase();

  const renderToolBtn = (t) => {
    const active = normalizedCmd === t.id;
    const ico = t.glyph ? <CadGlyph kind={t.glyph} size={14} /> : <Icon name={t.icon} size={14} />;
    const fullTitle = `${tx(t.label)} (${t.alias})`;
    return (
      <button
        key={t.id}
        type="button"
        className="cad-tool-btn"
        data-cad-cmd={t.id}
        data-cad-tool={t.id}
        data-compact-hide={t.compactHide ? "true" : undefined}
        data-compact-md-hide={!t.compactHide ? "true" : undefined}
        aria-pressed={active}
        aria-label={fullTitle}
        data-active={active || undefined}
        disabled={readOnly && t.id !== "SELECT" && t.id !== "DIST" && t.id !== "AREA"}
        title={fullTitle}
        onClick={() => onCommand?.(t.id)}
      >
        {ico}
        <span className="cad-tool-lbl">{tx(t.label)}</span>
      </button>
    );
  };

  const scrollByDelta = (dx) => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollBy({ left: dx, behavior: "smooth" });
  };

  return (
    <div
      className="cad-ribbon"
      data-cad-theme={darkMode ? "dark" : "light"}
      role="toolbar"
      aria-label={tx("CAD Tools")}
    >
      <div className="cad-ribbon-pin-left">
        {isCadSheet && (
          <div className="cad-mode-seg" role="group" aria-label={tx("Workspace mode")}>
            <button
              type="button"
              className="cad-mode-btn"
              aria-pressed={mode === "takeoff"}
              onClick={() => onModeChange?.("takeoff")}
              title={tx("Measure floors, walls, runs, and counts over the CAD drawing")}
            >
              <Icon name="takeoff" size={13} />
              <span>{tx("Takeoff")}</span>
            </button>
            <button
              type="button"
              className="cad-mode-btn"
              aria-pressed={mode === "cad"}
              onClick={() => onModeChange?.("cad")}
              title={tx("Draft, edit, snap, and manage layers in native CAD coordinates")}
            >
              <CadGlyph kind="LINE" size={13} />
              <span>{tx("CAD Draft")}</span>
            </button>
          </div>
        )}

        {isCadSheet && mode === "cad" && (onUndo || onRedo) && (
          <div className="cad-ribbon-tools" aria-label={tx("History")}>
            <button type="button" className="cad-tool-btn" data-cad-cmd="UNDO" disabled={!canUndo || readOnly} onClick={onUndo} title={tx("Undo (Ctrl+Z)")} aria-label={tx("Undo")}>
              <Icon name="undo" size={14} />
            </button>
            <button type="button" className="cad-tool-btn" data-cad-cmd="REDO" disabled={!canRedo || readOnly} onClick={onRedo} title={tx("Redo (Ctrl+Y)")} aria-label={tx("Redo")}>
              <Icon name="redo" size={14} />
            </button>
          </div>
        )}
      </div>

      {isCadSheet && mode === "takeoff" && (
        <>
          <div className="cad-ribbon-sep" aria-hidden="true" />
          <div className="cad-ribbon-tools">
            {onPickRoom && (
              <button
                type="button"
                className="cad-tool-btn is-accent"
                data-cad-cmd="ROOM"
                data-cad-tool="ROOM"
                disabled={readOnly}
                onClick={onPickRoom}
                title={tx("Detect enclosed CAD room boundary and create a Takeoff area under the active condition")}
              >
                <CadGlyph kind="ROOM" size={14} />
                <span>{tx("Pick Room → Condition")}</span>
              </button>
            )}
            {onToggleLayers && (
              <button
                type="button"
                className="cad-tool-btn"
                aria-pressed={layersOpen}
                onClick={onToggleLayers}
                title={tx("Toggle CAD Layer Manager")}
              >
                <Icon name="layers" size={14} />
                <span>{tx("Layers")}</span>
              </button>
            )}
          </div>
        </>
      )}

      {isCadSheet && mode === "cad" && (
        <div className="cad-ribbon-center">
          {scrollEdge.left && (
            <button
              type="button"
              className="cad-ribbon-scroll-btn"
              onClick={() => scrollByDelta(-180)}
              aria-label={tx("Left")}
              title={tx("Left")}
            >
              ‹
            </button>
          )}
          <div ref={scrollRef} className="cad-ribbon-scroll" onScroll={syncScrollEdges}>
            <div className="cad-ribbon-row">
              <div className="cad-ribbon-group">
                <span className="cad-ribbon-group-title">{tx("Draw")}</span>
                <div className="cad-ribbon-tools">{DRAW_TOOLS.map(renderToolBtn)}</div>
              </div>
              <div className="cad-ribbon-sep" aria-hidden="true" />
              <div className="cad-ribbon-group">
                <span className="cad-ribbon-group-title">{tx("Inquiry")}</span>
                <div className="cad-ribbon-tools">{INQUIRY_TOOLS.map(renderToolBtn)}</div>
              </div>
            </div>

            <div className="cad-ribbon-row">
              <div className="cad-ribbon-group">
                <span className="cad-ribbon-group-title">{tx("Modify")}</span>
                <div className="cad-ribbon-tools">{MODIFY_TOOLS.map(renderToolBtn)}</div>
              </div>
              <div className="cad-ribbon-sep" aria-hidden="true" />
              <div className="cad-ribbon-group">
                <span className="cad-ribbon-group-title">{tx("Takeoff")}</span>
                <div className="cad-ribbon-tools">
                  <button
                    type="button"
                    className="cad-tool-btn is-accent"
                    data-cad-cmd="BIND"
                    data-cad-tool="BIND"
                    disabled={readOnly}
                    title={tx("Bind selected CAD entity(s) to an estimating condition (BIND)")}
                    onClick={() => (onBindSelected ? onBindSelected() : onCommand?.("BIND"))}
                  >
                    <CadGlyph kind="BIND" size={14} />
                    <span>{tx("Bind Selected")}{selectedCount > 0 ? ` (${selectedCount})` : ""}</span>
                  </button>
                  <button
                    type="button"
                    className="cad-tool-btn is-accent"
                    data-cad-cmd="ROOM"
                    data-cad-tool="ROOM"
                    disabled={readOnly}
                    aria-pressed={normalizedCmd === "ROOM"}
                    title={tx("Click inside an enclosed CAD room boundary to create a Takeoff area (ROOM)")}
                    onClick={() => (onPickRoom ? onPickRoom() : onCommand?.("ROOM"))}
                  >
                    <CadGlyph kind="ROOM" size={14} />
                    <span>{tx("Pick Room")}</span>
                  </button>
                  <button
                    type="button"
                    className="cad-tool-btn"
                    data-cad-cmd="SIMILAR"
                    data-cad-tool="SIMILAR"
                    disabled={readOnly}
                    aria-pressed={normalizedCmd === "SIMILAR"}
                    title={tx("Count similar block inserts on this sheet and bind to a count condition (SIMILAR)")}
                    onClick={() => (onCountSimilarBlocks ? onCountSimilarBlocks() : onCommand?.("SIMILAR"))}
                  >
                    <Icon name="count" size={14} />
                    <span>{tx("Count Similar")}</span>
                  </button>
                </div>
              </div>
            </div>
          </div>
          {scrollEdge.right && (
            <button
              type="button"
              className="cad-ribbon-scroll-btn"
              onClick={() => scrollByDelta(180)}
              aria-label={tx("Right")}
              title={tx("Right")}
            >
              ›
            </button>
          )}
        </div>
      )}

      <div className={`cad-ribbon-end${isCadSheet && mode === "cad" ? " is-two-row" : ""}`}>
        {isCadSheet && mode === "cad" ? (
          <>
            <div className="cad-ribbon-end-row">
              <button type="button" className="cad-tool-btn" aria-pressed={layersOpen} onClick={onToggleLayers} title={tx("CAD Layer Manager")}>
                <Icon name="layers" size={14} />
                <span>{tx("Layers")}</span>
              </button>
              <button type="button" className="cad-tool-btn" aria-pressed={propertiesOpen} onClick={onToggleProperties} title={tx("CAD Properties & Takeoff Binding")}>
                <Icon name="sliders" size={14} />
                <span>{tx("Properties")}</span>
              </button>
              {onToggleFinishes && (
                <button
                  type="button"
                  className="cad-tool-btn"
                  data-cad-finishes-toggle="1"
                  aria-pressed={finishesOpen}
                  onClick={onToggleFinishes}
                  title={tx("Detail Finishes — AI Vision material schedule, height bands, 3D BIM & Takeoff")}
                >
                  <CadGlyph kind="FINISHES" size={14} />
                  <span>{tx("Finishes")}</span>
                </button>
              )}
            </div>
            <div className="cad-ribbon-end-row">
              {onNewCadSheet && (
                <button type="button" className="cad-tool-btn" disabled={readOnly} onClick={onNewCadSheet} title={tx("Create a new blank CAD sheet")}>
                  <Icon name="plus" size={14} />
                  <span>{tx("New CAD Sheet")}</span>
                </button>
              )}
              {onOpenExport && (
                <button type="button" className="cad-tool-btn" onClick={onOpenExport} title={tx("Export DWG / DXF / Plot PDF")}>
                  <Icon name="download" size={14} />
                  <span>{tx("Export CAD")}</span>
                </button>
              )}
            </div>
          </>
        ) : (
          <>
            {onToggleFinishes && (
              <button
                type="button"
                className="cad-tool-btn"
                data-cad-finishes-toggle="1"
                aria-pressed={finishesOpen}
                onClick={onToggleFinishes}
                title={tx("Detail Finishes — AI Vision material schedule, height bands, 3D BIM & Takeoff")}
              >
                <CadGlyph kind="FINISHES" size={14} />
                <span>{tx("Finishes")}</span>
              </button>
            )}
            {onNewCadSheet && (
              <button type="button" className="cad-tool-btn" disabled={readOnly} onClick={onNewCadSheet} title={tx("Create a new blank CAD sheet")}>
                <Icon name="plus" size={14} />
                <span>{tx("New CAD Sheet")}</span>
              </button>
            )}
            {isCadSheet && onOpenExport && (
              <button type="button" className="cad-tool-btn" onClick={onOpenExport} title={tx("Export DWG / DXF / Plot PDF")}>
                <Icon name="download" size={14} />
                <span>{tx("Export CAD")}</span>
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}
