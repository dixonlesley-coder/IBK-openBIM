import { useEffect, useState } from "react";
import { Icon } from "../../brand/icons.jsx";
import { tx } from "../../i18n/index.js";

const FORMAT_OPTIONS = [
  { id: "dwg", label: ".dwg", desc: "AutoCAD binary drawing" },
  { id: "dxf", label: ".dxf", desc: "Universal ASCII CAD exchange" },
  { id: "pdf", label: "Plot .pdf", desc: "Vector scale plot PDF" },
];

const SCOPE_OPTIONS = [
  { id: "sheet", label: "Active sheet" },
  { id: "all_combined", label: "All CAD sheets combined" },
  { id: "all_zip", label: "All CAD sheets ZIP" },
];

const VERSION_OPTIONS = [
  { id: "ACAD2018", label: "ACAD2018" },
  { id: "R2010", label: "R2010" },
];

const UNIT_OPTIONS = [
  { id: "native", label: "Native" },
  { id: "mm", label: "mm" },
  { id: "m", label: "m" },
  { id: "ft", label: "ft" },
];

/**
 * Dialog for exporting native CAD drawings and Takeoff OT-* layers to DWG, DXF, or Plot PDF.
 * @param {object} props
 * @param {boolean} [props.open]
 * @param {boolean} [props.busy]
 * @param {string} [props.progress]
 * @param {string} [props.error]
 * @param {string} [props.activeSheetId]
 * @param {string} [props.activeSheetLabel]
 * @param {number} [props.cadSheetCount]
 * @param {boolean} [props.hasTakeoffShapes]
 * @param {(opts: { format: "dwg"|"dxf"|"pdf", scope: "sheet"|"all_combined"|"all_zip", include_cad: boolean, include_takeoff: boolean, version: string, units: string }) => (void|Promise<void>)} props.onExport
 * @param {() => void} props.onCancel
 */
export default function CadExportDialog({
  open = true,
  busy = false,
  progress = "",
  error = "",
  activeSheetId = "",
  activeSheetLabel = "",
  cadSheetCount = 1,
  hasTakeoffShapes = true,
  onExport,
  onCancel,
}) {
  const [format, setFormat] = useState("dwg");
  const [scope, setScope] = useState("sheet");
  const [includeCad, setIncludeCad] = useState(true);
  const [includeTakeoff, setIncludeTakeoff] = useState(true);
  const [version, setVersion] = useState("ACAD2018");
  const [units, setUnits] = useState("native");
  const [localBusy, setLocalBusy] = useState(false);
  const [localError, setLocalError] = useState("");
  const [statusMsg, setStatusMsg] = useState("");

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape" && !busy && !localBusy) {
        e.stopPropagation();
        onCancel?.();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, busy, localBusy, onCancel]);

  if (!open) return null;

  const isBusy = busy || localBusy;
  const nothingSelected = !includeCad && !includeTakeoff;
  const shownError = localError || error;
  const shownProgress = progress || statusMsg;
  const cleanSheetLabel = String(activeSheetLabel || "")
    .trim()
    .replace(/^(\S+)(?:\s*[·—-]\s*|\s+)\1(?=\s*$)/i, "$1")
    .replace(/^(\S+)(?:\s*[·—-]\s*|\s+)\1\s+/i, "$1 · ");
  const effectiveScope = cadSheetCount <= 1 ? "sheet" : scope;

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (isBusy || nothingSelected) return;
    setLocalError("");
    setStatusMsg(tx("Preparing {{fmt}} export…", { fmt: format.toUpperCase() }));
    setLocalBusy(true);
    try {
      await onExport?.({
        format,
        scope: effectiveScope,
        include_cad: includeCad,
        include_takeoff: includeTakeoff,
        version,
        units,
      });
      setStatusMsg(tx("Export ready."));
    } catch (err) {
      setStatusMsg("");
      setLocalError(err?.message || String(err) || tx("Export failed."));
    } finally {
      setLocalBusy(false);
    }
  };

  return (
    <div className="ot-overlay" style={{ zIndex: 1100 }} onMouseDown={(e) => { if (e.target === e.currentTarget && !isBusy) onCancel?.(); }}>
      <form role="dialog" aria-modal="true" aria-label={tx("Export CAD")} className="ot-dialog cad-dialog" onSubmit={handleSubmit}>
        <div className="ot-dialog-head">
          <div className="ot-card-ico" aria-hidden="true"><Icon name="download" size={18} /></div>
          <div style={{ flex: 1 }}>
            <h2>{tx("Export CAD")}</h2>
            <p>{cleanSheetLabel ? tx("Export {{sheet}} with editable CAD geometry and Takeoff OT-* layers.", { sheet: cleanSheetLabel }) : tx("Export editable CAD geometry and Takeoff OT-* layers.")}</p>
          </div>
          <button type="button" className="ot-icon-btn" onClick={onCancel} disabled={isBusy} aria-label={tx("Close")}>
            <Icon name="close" size={16} />
          </button>
        </div>

        <div className="ot-dialog-body">
          <div className="ot-field">
            <span className="ot-label">{tx("Format")}</span>
            <div className="cad-dialog-seg" role="radiogroup" aria-label={tx("Format")}>
              {FORMAT_OPTIONS.map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  role="radio"
                  aria-checked={format === opt.id}
                  aria-pressed={format === opt.id}
                  title={tx(opt.desc)}
                  onClick={() => setFormat(opt.id)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          <div className="ot-field">
            <span className="ot-label">{tx("Scope")}</span>
            <div className="cad-dialog-seg" role="radiogroup" aria-label={tx("Scope")}>
              {SCOPE_OPTIONS.map((opt) => {
                const disabled = opt.id !== "sheet" && cadSheetCount <= 1;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    role="radio"
                    disabled={disabled}
                    aria-checked={effectiveScope === opt.id}
                    aria-pressed={effectiveScope === opt.id}
                    onClick={() => setScope(opt.id)}
                  >
                    {tx(opt.label)}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="ot-field">
            <span className="ot-label">{tx("Layers & Content")}</span>
            <label className="ot-check">
              <input type="checkbox" checked={includeCad} onChange={(e) => setIncludeCad(e.target.checked)} />
              <span>{tx("Include base & edited CAD geometry")}</span>
            </label>
            <label className="ot-check">
              <input type="checkbox" checked={includeTakeoff} onChange={(e) => setIncludeTakeoff(e.target.checked)} />
              <span>
                {tx("Include Takeoff OT-* layers")}
                {!hasTakeoffShapes ? ` (${tx("none drawn yet")})` : ""}
              </span>
            </label>
          </div>

          <div className="ot-grid-2">
            <label className="ot-field">
              <span className="ot-label">{tx("DWG / DXF Version")}</span>
              <select
                className="ot-input"
                value={format === "pdf" ? "PDF" : version}
                disabled={format === "pdf"}
                aria-disabled={format === "pdf"}
                onChange={(e) => setVersion(e.target.value)}
              >
                {format === "pdf" ? (
                  <option value="PDF">PDF</option>
                ) : (
                  VERSION_OPTIONS.map((v) => (
                    <option key={v.id} value={v.id}>{v.label}</option>
                  ))
                )}
              </select>
            </label>

            <label className="ot-field">
              <span className="ot-label">{tx("Export Units")}</span>
              <select className="ot-input" value={units} onChange={(e) => setUnits(e.target.value)}>
                {UNIT_OPTIONS.map((u) => (
                  <option key={u.id} value={u.id}>{u.id === "native" ? tx(u.label) : u.label}</option>
                ))}
              </select>
            </label>
          </div>

          {nothingSelected && (
            <div className="ot-notice is-warn" role="status">
              <span className="ot-notice-ico"><Icon name="warning" size={16} /></span>
              <div className="ot-notice-body">{tx("Select at least one content layer group to export.")}</div>
            </div>
          )}

          {shownProgress && !shownError && (
            <div className="ot-notice is-positive" role="status">
              <span className="ot-notice-ico"><Icon name={isBusy ? "refresh" : "check"} size={16} /></span>
              <div className="ot-notice-body">{shownProgress}</div>
            </div>
          )}

          {shownError && (
            <div className="ot-notice is-danger" role="alert">
              <span className="ot-notice-ico"><Icon name="warning" size={16} /></span>
              <div className="ot-notice-body">{shownError}</div>
            </div>
          )}
        </div>

        <div className="ot-dialog-foot">
          <button type="button" className="ot-btn" onClick={onCancel} disabled={isBusy}>{tx("Cancel")}</button>
          <button type="submit" className="ot-btn ot-btn-primary" disabled={isBusy || nothingSelected}>
            {isBusy ? tx("Exporting…") : tx("Export {{fmt}}", { fmt: format.toUpperCase() })}
          </button>
        </div>
      </form>
    </div>
  );
}
