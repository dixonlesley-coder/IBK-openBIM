import { useEffect, useMemo, useState } from "react";
import { Icon } from "../../brand/icons.jsx";
import { tx } from "../../i18n/index.js";

const UNIT_METERS = { mm: 0.001, cm: 0.01, m: 1, in: 0.0254, ft: 0.3048 };

const UNIT_CHOICES = [
  { code: "mm", label: "mm", desc: "Millimeters" },
  { code: "cm", label: "cm", desc: "Centimeters" },
  { code: "m", label: "m", desc: "Meters" },
  { code: "in", label: "in", desc: "Inches" },
  { code: "ft", label: "ft", desc: "Feet" },
];

const DEFAULT_GRID_BY_UNIT = { mm: 1000, cm: 100, m: 1, in: 12, ft: 1 };

const SIZE_PRESETS = [
  { id: "a1_100", label: "ISO A1 1:100", sub: "84.1 × 59.4 m", widthM: 84.1, heightM: 59.4, defaultUnits: "mm" },
  { id: "a0_100", label: "ISO A0 1:100", sub: "118.9 × 84.1 m", widthM: 118.9, heightM: 84.1, defaultUnits: "mm" },
  { id: "arch_d_4", label: 'ARCH D 1/4"=1\'', sub: "144 × 96 ft", widthM: 144 * 0.3048, heightM: 96 * 0.3048, defaultUnits: "ft" },
  { id: "custom", label: "Custom", sub: "Custom world size", widthM: null, heightM: null, defaultUnits: null },
];

function metersToUnit(m, code) {
  const factor = UNIT_METERS[code] || 1;
  const raw = m / factor;
  return Math.round(raw * 1000) / 1000;
}

/**
 * Dialog for creating a blank native CAD drawing sheet.
 * @param {object} props
 * @param {boolean} [props.open]
 * @param {boolean} [props.busy]
 * @param {string} [props.error]
 * @param {"mm"|"cm"|"m"|"in"|"ft"} [props.defaultUnits]
 * @param {(payload: { sheet_title: string, sheet_no: string, units_code: string, width: number, height: number, grid_spacing: number, preset: string }) => (void|Promise<void>)} props.onSubmit
 * @param {() => void} props.onCancel
 */
export default function NewCadSheetDialog({
  open = true,
  busy = false,
  error = "",
  defaultUnits = "mm",
  onSubmit,
  onCancel,
}) {
  const initialPreset = defaultUnits === "ft" || defaultUnits === "in" ? "arch_d_4" : "a1_100";
  const initialUnits = UNIT_METERS[defaultUnits] ? defaultUnits : "mm";

  const [sheetTitle, setSheetTitle] = useState("Floor Plan");
  const [sheetNo, setSheetNo] = useState("A-101");
  const [unitsCode, setUnitsCode] = useState(initialUnits);
  const [preset, setPreset] = useState(initialPreset);
  const [customWidth, setCustomWidth] = useState(() => String(metersToUnit(84.1, initialUnits)));
  const [customHeight, setCustomHeight] = useState(() => String(metersToUnit(59.4, initialUnits)));
  const [gridSpacing, setGridSpacing] = useState(() => String(DEFAULT_GRID_BY_UNIT[initialUnits] ?? 1000));
  const [gridTouched, setGridTouched] = useState(false);
  const [localError, setLocalError] = useState("");

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onCancel?.();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, onCancel]);

  const resolvedSize = useMemo(() => {
    const found = SIZE_PRESETS.find((p) => p.id === preset);
    if (found && found.widthM != null && found.heightM != null) {
      return {
        width: metersToUnit(found.widthM, unitsCode),
        height: metersToUnit(found.heightM, unitsCode),
      };
    }
    return {
      width: Number(customWidth),
      height: Number(customHeight),
    };
  }, [preset, unitsCode, customWidth, customHeight]);

  if (!open) return null;

  const handleSelectPreset = (nextPreset) => {
    setPreset(nextPreset.id);
    setLocalError("");
    if (nextPreset.id === "custom") {
      setCustomWidth(String(Number.isFinite(resolvedSize.width) && resolvedSize.width > 0 ? resolvedSize.width : metersToUnit(84.1, unitsCode)));
      setCustomHeight(String(Number.isFinite(resolvedSize.height) && resolvedSize.height > 0 ? resolvedSize.height : metersToUnit(59.4, unitsCode)));
    } else if (nextPreset.defaultUnits && !gridTouched) {
      const nextU = nextPreset.defaultUnits;
      setUnitsCode(nextU);
      setGridSpacing(String(DEFAULT_GRID_BY_UNIT[nextU] ?? 1000));
    }
  };

  const handleChangeUnits = (nextCode) => {
    const prevFactor = UNIT_METERS[unitsCode] || 1;
    const nextFactor = UNIT_METERS[nextCode] || 1;
    if (preset === "custom") {
      const w = Number(customWidth);
      const h = Number(customHeight);
      if (Number.isFinite(w) && w > 0) setCustomWidth(String(Math.round(((w * prevFactor) / nextFactor) * 1000) / 1000));
      if (Number.isFinite(h) && h > 0) setCustomHeight(String(Math.round(((h * prevFactor) / nextFactor) * 1000) / 1000));
    }
    setUnitsCode(nextCode);
    if (!gridTouched) {
      setGridSpacing(String(DEFAULT_GRID_BY_UNIT[nextCode] ?? 1));
    }
    setLocalError("");
  };

  const handleSubmit = (e) => {
    e.preventDefault();
    if (busy) return;
    const title = sheetTitle.trim() || tx("Untitled CAD Sheet");
    const no = sheetNo.trim();
    const w = resolvedSize.width;
    const h = resolvedSize.height;
    const g = Number(gridSpacing);
    if (!Number.isFinite(w) || w <= 0 || !Number.isFinite(h) || h <= 0) {
      setLocalError(tx("Width and height must be positive numbers."));
      return;
    }
    if (!Number.isFinite(g) || g <= 0) {
      setLocalError(tx("Grid spacing must be a positive number."));
      return;
    }
    setLocalError("");
    onSubmit?.({
      name: title,
      sheet_title: title,
      sheet_no: no,
      units_code: unitsCode,
      width: w,
      height: h,
      grid_spacing: g,
      preset,
    });
  };

  const shownError = localError || error;

  return (
    <div className="ot-overlay" style={{ zIndex: 1100 }} onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onCancel?.(); }}>
      <form role="dialog" aria-modal="true" aria-label={tx("New CAD Sheet")} className="ot-dialog cad-dialog" onSubmit={handleSubmit}>
        <div className="ot-dialog-head">
          <div className="ot-card-ico" aria-hidden="true"><Icon name="sheets" size={18} /></div>
          <div style={{ flex: 1 }}>
            <h2>{tx("New CAD Sheet")}</h2>
            <p>{tx("Create a precision 2D drafting sheet with real-world CAD units and grid.")}</p>
          </div>
          <button type="button" className="ot-icon-btn" onClick={onCancel} disabled={busy} aria-label={tx("Close")}>
            <Icon name="close" size={16} />
          </button>
        </div>

        <div className="ot-dialog-body">
          <div className="ot-grid-2">
            <label className="ot-field">
              <span className="ot-label">{tx("Sheet No")}</span>
              <input type="text" className="ot-input" value={sheetNo} onChange={(e) => setSheetNo(e.target.value)} placeholder="A-101" maxLength={40} />
            </label>
            <label className="ot-field">
              <span className="ot-label">{tx("Sheet Name")}</span>
              <input type="text" className="ot-input" value={sheetTitle} onChange={(e) => setSheetTitle(e.target.value)} placeholder={tx("Floor Plan")} maxLength={120} autoFocus />
            </label>
          </div>

          <div className="ot-field">
            <span className="ot-label">{tx("Drawing Units")}</span>
            <div className="cad-dialog-seg" role="radiogroup" aria-label={tx("Drawing Units")}>
              {UNIT_CHOICES.map((u) => (
                <button
                  key={u.code}
                  type="button"
                  role="radio"
                  aria-checked={unitsCode === u.code}
                  aria-pressed={unitsCode === u.code}
                  title={tx(u.desc)}
                  onClick={() => handleChangeUnits(u.code)}
                >
                  {u.label}
                </button>
              ))}
            </div>
          </div>

          <div className="ot-field">
            <span className="ot-label">{tx("Size Preset")}</span>
            <div className="cad-dialog-presets" role="radiogroup" aria-label={tx("Size Preset")}>
              {SIZE_PRESETS.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  role="radio"
                  className="cad-preset-card"
                  aria-checked={preset === p.id}
                  aria-pressed={preset === p.id}
                  onClick={() => handleSelectPreset(p)}
                >
                  <strong>{tx(p.label)}</strong>
                  <span>{p.id === "custom" ? tx(p.sub) : p.sub}</span>
                </button>
              ))}
            </div>
          </div>

          <div className="ot-grid-3">
            <label className="ot-field">
              <span className="ot-label">{tx("Width")} ({unitsCode})</span>
              <input
                type="number"
                step="any"
                min="0.001"
                className="ot-input"
                disabled={preset !== "custom"}
                value={preset === "custom" ? customWidth : String(resolvedSize.width)}
                onChange={(e) => setCustomWidth(e.target.value)}
              />
            </label>
            <label className="ot-field">
              <span className="ot-label">{tx("Height")} ({unitsCode})</span>
              <input
                type="number"
                step="any"
                min="0.001"
                className="ot-input"
                disabled={preset !== "custom"}
                value={preset === "custom" ? customHeight : String(resolvedSize.height)}
                onChange={(e) => setCustomHeight(e.target.value)}
              />
            </label>
            <label className="ot-field">
              <span className="ot-label">{tx("Grid Spacing")} ({unitsCode})</span>
              <input
                type="number"
                step="any"
                min="0.001"
                className="ot-input"
                value={gridSpacing}
                onChange={(e) => { setGridTouched(true); setGridSpacing(e.target.value); }}
              />
            </label>
          </div>

          {shownError && (
            <div className="ot-notice is-danger" role="alert">
              <span className="ot-notice-ico"><Icon name="warning" size={16} /></span>
              <div className="ot-notice-body">{shownError}</div>
            </div>
          )}
        </div>

        <div className="ot-dialog-foot">
          <button type="button" className="ot-btn" onClick={onCancel} disabled={busy}>{tx("Cancel")}</button>
          <button type="submit" className="ot-btn ot-btn-primary" disabled={busy}>
            {busy ? tx("Creating…") : tx("Create CAD Sheet")}
          </button>
        </div>
      </form>
    </div>
  );
}
