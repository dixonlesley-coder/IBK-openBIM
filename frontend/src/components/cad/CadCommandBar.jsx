import { useEffect, useMemo, useRef, useState } from "react";
import { Icon } from "../../brand/icons.jsx";
import { tx } from "../../i18n/index.js";
import { OSNAP_MODES, suggestCommands } from "../../lib/cad/index.js";

const UNIT_LIST = ["mm", "cm", "m", "in", "ft"];

const OSNAP_LABELS = {
  endpoint: "Endpoint",
  midpoint: "Midpoint",
  center: "Center",
  quadrant: "Quadrant",
  intersection: "Intersection",
  perpendicular: "Perpendicular",
  extension: "Extension",
  nearest: "Nearest",
};

function fmtCoord(v, code) {
  if (!Number.isFinite(v)) return "0.0";
  const dec = code === "m" ? 3 : code === "ft" || code === "in" ? 2 : 1;
  return v.toFixed(dec);
}

/**
 * Collapsible AutoCAD-style Command Bar + integrated CAD Status Bar.
 * @param {object} props
 * @param {object} props.commandState
 * @param {(rawText: string) => void} props.onSubmitText
 * @param {(cmdName: string) => void} [props.onRunCommand]
 * @param {[number, number]|null} [props.cursorWorld]
 * @param {object} [props.units]
 * @param {boolean} [props.gridOn]
 * @param {boolean} [props.snapOn]
 * @param {boolean} [props.orthoOn]
 * @param {boolean} [props.polarOn]
 * @param {boolean} [props.osnapOn]
 * @param {string[]} [props.osnapModes]
 * @param {boolean} [props.darkMode]
 * @param {boolean} [props.commandBarOpen]
 * @param {"takeoff"|"cad"} [props.mode]
 * @param {boolean} [props.readOnly]
 * @param {() => void} [props.onToggleGrid]
 * @param {() => void} [props.onToggleSnap]
 * @param {() => void} [props.onToggleOrtho]
 * @param {() => void} [props.onTogglePolar]
 * @param {() => void} [props.onToggleOsnap]
 * @param {(mode: string) => void} [props.onToggleOsnapMode]
 * @param {(code: string) => void} [props.onChangeUnits]
 * @param {() => void} [props.onVerifyScale2Pt]
 * @param {() => void} [props.onAddDetailRegion]
 * @param {(regionId: string) => void} [props.onRemoveDetailRegion]
 * @param {() => void} [props.onToggleDarkMode]
 * @param {() => void} [props.onToggleCommandBar]
 * @param {React.RefObject<HTMLInputElement>} [props.inputRef]
 */
export default function CadCommandBar({
  commandState = { activeCommand: "SELECT", step: "idle", prompt: "Command:", options: [], log: [] },
  onSubmitText,
  onRunCommand,
  cursorWorld = null,
  units = { code: "mm", verified: true, needs_verification: false, detail_regions: [] },
  gridOn = true,
  snapOn = false,
  orthoOn = false,
  polarOn = true,
  osnapOn = true,
  osnapModes = ["endpoint", "midpoint", "center", "intersection", "perpendicular"],
  darkMode = true,
  commandBarOpen = true,
  mode = "cad",
  readOnly = false,
  onToggleGrid,
  onToggleSnap,
  onToggleOrtho,
  onTogglePolar,
  onToggleOsnap,
  onToggleOsnapMode,
  onChangeUnits,
  onVerifyScale2Pt,
  onAddDetailRegion,
  onRemoveDetailRegion,
  onToggleDarkMode,
  onToggleCommandBar,
  inputRef: externalInputRef,
  commandApiRef = null,
  onConsumePendingText = null,
}) {
  const [text, setText] = useState("");
  const textRef = useRef("");
  const updateText = (val) => {
    const next = typeof val === "function" ? val(textRef.current) : val;
    textRef.current = next;
    setText(next);
  };
  const [suggestIdx, setSuggestIdx] = useState(0);
  const [popover, setPopover] = useState(null); // "osnap" | "units" | null
  const [popoverLeft, setPopoverLeft] = useState(12);
  const localInputRef = useRef(null);
  const cmdInputRef = externalInputRef || localInputRef;
  const historyRef = useRef(null);
  const dockRef = useRef(null);
  const osnapBtnRef = useRef(null);
  const unitBtnRef = useRef(null);

  const unitsCode = units?.code || "mm";
  const showCmdPanel = commandBarOpen && mode !== "takeoff";
  const isTextStep = commandState?.step === "enter_text";
  const isIdle = !commandState?.activeCommand || commandState.activeCommand === "SELECT";

  useEffect(() => {
    if (!commandApiRef) return undefined;
    commandApiRef.current = {
      appendText: (chunk) => {
        if (!chunk) return;
        updateText((prev) => `${prev || ""}${chunk}`);
      },
      getText: () => textRef.current,
      clearText: () => updateText(""),
    };
    return () => {
      if (commandApiRef.current) commandApiRef.current = null;
    };
  }, [commandApiRef]);

  const consumePendingRef = useRef(onConsumePendingText);
  consumePendingRef.current = onConsumePendingText;

  useEffect(() => {
    if (!showCmdPanel || !consumePendingRef.current) return;
    const pending = consumePendingRef.current();
    if (pending) {
      updateText((prev) => `${prev || ""}${pending}`);
      cmdInputRef.current?.focus();
    }
  }, [showCmdPanel, cmdInputRef]);

  const suggestions = useMemo(() => {
    const q = text.trim();
    if (!q || !isIdle || q.includes(",") || q.includes("<") || /^[\d@.-]/.test(q)) return [];
    return suggestCommands(q).slice(0, 8);
  }, [text, isIdle]);

  useEffect(() => {
    setSuggestIdx(0);
  }, [text]);

  useEffect(() => {
    if (historyRef.current) {
      historyRef.current.scrollTop = historyRef.current.scrollHeight;
    }
  }, [commandState?.log?.length, showCmdPanel]);

  useEffect(() => {
    if (!popover) return undefined;
    const onDown = (e) => {
      if (dockRef.current && !dockRef.current.contains(e.target)) setPopover(null);
    };
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setPopover(null);
      }
    };
    window.addEventListener("pointerdown", onDown);
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("pointerdown", onDown);
      window.removeEventListener("keydown", onKey, true);
    };
  }, [popover]);

  const togglePopover = (kind, btnEl) => {
    setPopover((prev) => {
      if (prev === kind) return null;
      if (dockRef.current && btnEl) {
        const dr = dockRef.current.getBoundingClientRect();
        const br = btnEl.getBoundingClientRect();
        const rawLeft = br.left - dr.left;
        const maxLeft = Math.max(8, dr.width - 332);
        setPopoverLeft(Math.max(8, Math.min(maxLeft, rawLeft)));
      }
      return kind;
    });
  };

  const submitValue = (val) => {
    const raw = val ?? textRef.current;
    onSubmitText?.(raw);
    updateText("");
  };

  const handleKeyDown = (e) => {
    const liveVal = typeof e.currentTarget?.value === "string" ? e.currentTarget.value : textRef.current;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      if (liveVal) {
        updateText("");
      } else {
        onSubmitText?.("ESC");
      }
      return;
    }
    const q = liveVal.trim();
    const liveSugs = q && isIdle && !q.includes(",") && !q.includes("<") && !/^[\d@.-]/.test(q)
      ? suggestCommands(q).slice(0, 8)
      : suggestions;
    if (e.key === "ArrowDown" && liveSugs.length) {
      e.preventDefault();
      setSuggestIdx((i) => (i + 1) % liveSugs.length);
      return;
    }
    if (e.key === "ArrowUp" && liveSugs.length) {
      e.preventDefault();
      setSuggestIdx((i) => (i - 1 + liveSugs.length) % liveSugs.length);
      return;
    }
    if (e.key === "Tab" && liveSugs.length) {
      e.preventDefault();
      const picked = liveSugs[suggestIdx] || liveSugs[0];
      if (picked) updateText(picked.name);
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault();
      e.stopPropagation();
      submitValue(liveVal);
      return;
    }
    if (e.key === " " && !isTextStep) {
      e.preventDefault();
      e.stopPropagation();
      submitValue(liveVal);
    }
  };

  const logEntries = (commandState?.log || []).slice(-30);
  const activeOsnapSet = new Set(osnapModes || []);
  const verified = Boolean(units?.verified && !units?.needs_verification);
  const detailRegions = Array.isArray(units?.detail_regions) ? units.detail_regions : [];

  return (
    <div
      ref={dockRef}
      className="cad-command-dock"
      data-cad-theme={darkMode ? "dark" : "light"}
      data-bottom-bar="cad"
      role="region"
      aria-label={tx("CAD Command and Status Bar")}
    >
      {showCmdPanel && (
        <div className="cad-cmd-panel">
          {logEntries.length > 0 && (
            <div ref={historyRef} className="cad-cmd-history" aria-live="polite">
              {logEntries.map((entry, idx) => (
                <div key={`${entry.ts || idx}-${idx}`} className="cad-cmd-line" data-kind={entry.kind || "info"}>
                  <span>{entry.text}</span>
                </div>
              ))}
            </div>
          )}

          <div className="cad-cmd-prompt-row">
            <span className="cad-cmd-badge">{commandState?.activeCommand || "SELECT"}</span>
            <span className="cad-cmd-prompt-text">{commandState?.prompt || tx("Command:")}</span>

            {Array.isArray(commandState?.options) && commandState.options.length > 0 && (
              <div className="cad-cmd-options" role="group" aria-label={tx("Command options")}>
                {commandState.options.map((opt) => (
                  <button
                    key={opt.key}
                    type="button"
                    className="cad-cmd-opt-chip"
                    onClick={() => {
                      onSubmitText?.(opt.key);
                      cmdInputRef.current?.focus();
                    }}
                  >
                    [{opt.label}]
                  </button>
                ))}
              </div>
            )}

            <div className="cad-cmd-input-wrap">
              <input
                ref={cmdInputRef}
                type="text"
                className="cad-cmd-input"
                value={text}
                disabled={readOnly && isIdle}
                onChange={(e) => updateText(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder={isIdle ? tx("Type command (L, PL, M, CO, DIST…) or Space to repeat") : tx("Enter point (@dx,dy / @dist<ang), distance, or option…")}
                aria-label={tx("CAD command line")}
                spellCheck={false}
                autoComplete="off"
              />

              {suggestions.length > 0 && (
                <div className="cad-cmd-suggest" role="listbox" aria-label={tx("Command suggestions")}>
                  {suggestions.map((cmd, idx) => (
                    <button
                      key={cmd.name}
                      type="button"
                      role="option"
                      aria-selected={idx === suggestIdx}
                      data-active={idx === suggestIdx || undefined}
                      className="cad-cmd-suggest-item"
                      onMouseDown={(e) => {
                        e.preventDefault();
                        updateText("");
                        if (onRunCommand) onRunCommand(cmd.name);
                        else onSubmitText?.(cmd.name);
                        cmdInputRef.current?.focus();
                      }}
                    >
                      <span>{cmd.name}</span>
                      <span className="cad-cmd-suggest-alias">
                        {cmd.aliases?.length ? cmd.aliases.join(", ") : cmd.label}
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {popover === "osnap" && (
        <div className="cad-popover" data-cad-theme={darkMode ? "dark" : "light"} style={{ left: popoverLeft }} role="dialog" aria-label={tx("OSNAP modes")}>
          <div className="cad-popover-title">{tx("Object Snap Modes")}</div>
          <div className="cad-popover-grid">
            {OSNAP_MODES.map((m) => (
              <label key={m} className="cad-popover-check">
                <input
                  type="checkbox"
                  checked={activeOsnapSet.has(m)}
                  onChange={() => onToggleOsnapMode?.(m)}
                />
                <span>{tx(OSNAP_LABELS[m] || m)}</span>
              </label>
            ))}
          </div>
        </div>
      )}

      {popover === "units" && (
        <div className="cad-popover" data-cad-theme={darkMode ? "dark" : "light"} style={{ left: popoverLeft }} role="dialog" aria-label={tx("Units and Scale")}>
          <div className="cad-popover-title">
            {tx("Drawing Units")} · {verified ? tx("Verified") : tx("Needs Verify")}
          </div>
          <div className="cad-dialog-seg" role="radiogroup" aria-label={tx("Select unit code")}>
            {UNIT_LIST.map((code) => (
              <button
                key={code}
                type="button"
                role="radio"
                disabled={readOnly}
                aria-checked={unitsCode === code}
                aria-pressed={unitsCode === code}
                onClick={() => { onChangeUnits?.(code); }}
              >
                {code}
              </button>
            ))}
          </div>

          {detailRegions.length > 0 && (
            <div className="cad-popover-actions">
              <div className="cad-popover-title" style={{ margin: 0 }}>{tx("Detail Regions")}</div>
              {detailRegions.map((reg) => (
                <div key={reg.id} style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11.5 }}>
                  <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis" }}>
                    {reg.label || reg.id} (×{reg.scale_multiplier})
                  </span>
                  {onRemoveDetailRegion && !readOnly && (
                    <button type="button" className="cad-icon-btn" onClick={() => onRemoveDetailRegion(reg.id)} title={tx("Remove detail region")}>
                      <Icon name="close" size={12} />
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}

          <div className="cad-popover-actions">
            {onVerifyScale2Pt && (
              <button
                type="button"
                className="cad-btn"
                disabled={readOnly}
                onClick={() => { setPopover(null); onVerifyScale2Pt(); }}
              >
                <Icon name="calibrate" size={13} />
                <span>{tx("2-Point Verify Scale")}</span>
              </button>
            )}
            {onAddDetailRegion && (
              <button
                type="button"
                className="cad-btn"
                disabled={readOnly}
                onClick={() => { setPopover(null); onAddDetailRegion(); }}
              >
                <Icon name="regionScale" size={13} />
                <span>{tx("Define Detail Region Scale")}</span>
              </button>
            )}
          </div>
        </div>
      )}

      <div className="cad-status-bar">
        <div className="cad-coord-readout" title={tx("World coordinates ({{code}})", { code: unitsCode })}>
          {tx("X: {{x}}  Y: {{y}} {{unit}}", {
            x: fmtCoord(cursorWorld?.[0] ?? 0, unitsCode),
            y: fmtCoord(cursorWorld?.[1] ?? 0, unitsCode),
            unit: unitsCode,
          })}
        </div>

        <div className="cad-status-pills" role="group" aria-label={tx("Drafting aids")}>
          <button type="button" className="cad-status-pill" aria-pressed={gridOn} onClick={onToggleGrid} title={tx("Toggle Grid (F7)")}>
            {tx("GRID (F7)")}
          </button>
          <button type="button" className="cad-status-pill" aria-pressed={snapOn} onClick={onToggleSnap} title={tx("Toggle Grid Snap (F9)")}>
            {tx("SNAP (F9)")}
          </button>
          <button type="button" className="cad-status-pill" aria-pressed={orthoOn} onClick={onToggleOrtho} title={tx("Toggle Ortho 90° (F8)")}>
            {tx("ORTHO (F8)")}
          </button>
          <button type="button" className="cad-status-pill" aria-pressed={polarOn} onClick={onTogglePolar} title={tx("Toggle Polar Tracking 45° (F10)")}>
            {tx("POLAR (F10)")}
          </button>

          <button type="button" className="cad-status-pill" aria-pressed={osnapOn} onClick={onToggleOsnap} title={tx("Toggle Object Snap (F3)")}>
            {tx("OSNAP (F3)")}
          </button>
          <button
            ref={osnapBtnRef}
            type="button"
            className="cad-icon-btn"
            aria-expanded={popover === "osnap"}
            aria-label={tx("Configure OSNAP modes")}
            title={tx("Configure OSNAP modes")}
            onClick={(e) => togglePopover("osnap", e.currentTarget)}
          >
            <Icon name="settings" size={13} />
          </button>
        </div>

        <div className="cad-status-right">
          <button
            ref={unitBtnRef}
            type="button"
            className="cad-status-pill"
            data-tone={verified ? "ok" : "warn"}
            aria-expanded={popover === "units"}
            onClick={(e) => togglePopover("units", e.currentTarget)}
            title={verified ? tx("Drawing units verified ({{code}}) — click to switch units or calibrate", { code: unitsCode }) : tx("Verify drawing units and scale")}
          >
            <Icon name={verified ? "check" : "warning"} size={12} />
            <span>{unitsCode} ▾</span>
          </button>

          <div className="cad-theme-seg" role="group" aria-label={tx("Drawing style")}>
            <button
              type="button"
              className="cad-theme-btn"
              aria-pressed={darkMode}
              onClick={() => { if (!darkMode) onToggleDarkMode?.(); }}
              title={tx("Switch to Dark CAD canvas")}
            >
              <Icon name="moon" size={11} />
              <span>{tx("Dark")}</span>
            </button>
            <button
              type="button"
              className="cad-theme-btn"
              aria-pressed={!darkMode}
              onClick={() => { if (darkMode) onToggleDarkMode?.(); }}
              title={tx("Switch to Light CAD canvas")}
            >
              <Icon name="sun" size={11} />
              <span>{tx("Light")}</span>
            </button>
          </div>

          {mode !== "takeoff" && (
            <button
              type="button"
              className="cad-status-pill"
              aria-pressed={commandBarOpen}
              onClick={onToggleCommandBar}
              title={commandBarOpen ? tx("Hide Command Bar") : tx("Show Command Bar")}
            >
              <Icon name="keyboard" size={12} />
              <span>{commandBarOpen ? tx("Hide Cmd") : tx("Show Cmd")}</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
