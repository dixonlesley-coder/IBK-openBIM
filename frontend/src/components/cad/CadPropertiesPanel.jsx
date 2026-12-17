import { useEffect, useMemo, useState } from "react";
import { Icon } from "../../brand/icons.jsx";
import { tx } from "../../i18n/index.js";
import { aciToHex, formatCadArea, formatCadLength, SQFT_PER_M2 } from "../../lib/cad/coords.js";
import { measureCadEntity } from "../../lib/cad/cadMetrics.js";

const LINETYPES = ["BYLAYER", "CONTINUOUS", "DASHED", "CENTER", "HIDDEN", "PHANTOM", "DOT"];
const COLOR_MODES = [
  { label: "ByLayer", value: "BYLAYER" },
  { label: "ByBlock", value: "BYBLOCK" },
  { label: "ACI 1 (Red)", value: "1" },
  { label: "ACI 2 (Yellow)", value: "2" },
  { label: "ACI 3 (Green)", value: "3" },
  { label: "ACI 4 (Cyan)", value: "4" },
  { label: "ACI 5 (Blue)", value: "5" },
  { label: "ACI 6 (Magenta)", value: "6" },
  { label: "ACI 7 (White/Ink)", value: "7" },
];

const numFmt = (v, dec = 3) => {
  const n = Number(v);
  if (!Number.isFinite(n)) return "";
  const r = Number(n.toFixed(dec));
  return String(Object.is(r, -0) ? 0 : r);
};

const degFromRad = (r) => (Number(r) * 180) / Math.PI;
const radFromDeg = (d) => (Number(d) * Math.PI) / 180;

function NumField({ label, value, onCommit, disabled = false, step = "any" }) {
  const [draft, setDraft] = useState(() => numFmt(value));
  const [focused, setFocused] = useState(false);

  useEffect(() => {
    if (!focused) setDraft(numFmt(value));
  }, [value, focused]);

  const commit = () => {
    const next = Number(draft);
    const cur = Number(value);
    if (draft.trim() !== "" && Number.isFinite(next) && (!Number.isFinite(cur) || Math.abs(next - cur) > 1e-9)) {
      onCommit?.(next);
    } else {
      setDraft(numFmt(value));
    }
  };

  return (
    <label className="cad-prop-row">
      <span className="cad-prop-label" title={label}>{label}</span>
      <input
        type="number"
        step={step}
        className="cad-input is-mono"
        disabled={disabled}
        value={draft}
        onFocus={() => setFocused(true)}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => {
          setFocused(false);
          commit();
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            e.currentTarget.blur();
          } else if (e.key === "Escape") {
            e.preventDefault();
            setDraft(numFmt(value));
            setFocused(false);
            e.currentTarget.blur();
          }
        }}
      />
    </label>
  );
}

function TextField({ label, value, onCommit, disabled = false, placeholder = "", mono = false }) {
  const [draft, setDraft] = useState(() => String(value ?? ""));
  const [focused, setFocused] = useState(false);

  useEffect(() => {
    if (!focused) setDraft(String(value ?? ""));
  }, [value, focused]);

  const commit = () => {
    const cur = String(value ?? "");
    if (draft !== cur) onCommit?.(draft);
  };

  return (
    <label className="cad-prop-row">
      <span className="cad-prop-label" title={label}>{label}</span>
      <input
        type="text"
        className={`cad-input${mono ? " is-mono" : ""}`}
        disabled={disabled}
        value={draft}
        placeholder={placeholder}
        onFocus={() => setFocused(true)}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => {
          setFocused(false);
          commit();
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            e.currentTarget.blur();
          } else if (e.key === "Escape") {
            e.preventDefault();
            setDraft(String(value ?? ""));
            setFocused(false);
            e.currentTarget.blur();
          }
        }}
      />
    </label>
  );
}

function TextAreaField({ label, value, onCommit, disabled = false, rows = 3 }) {
  const [draft, setDraft] = useState(() => String(value ?? ""));
  const [focused, setFocused] = useState(false);

  useEffect(() => {
    if (!focused) setDraft(String(value ?? ""));
  }, [value, focused]);

  const commit = () => {
    const cur = String(value ?? "");
    if (draft !== cur) onCommit?.(draft);
  };

  return (
    <label className="cad-prop-row" style={{ alignItems: "start" }}>
      <span className="cad-prop-label">{label}</span>
      <textarea
        className="cad-input"
        rows={rows}
        disabled={disabled}
        value={draft}
        onFocus={() => setFocused(true)}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => {
          setFocused(false);
          commit();
        }}
        style={{ height: "auto", padding: "5px 8px" }}
      />
    </label>
  );
}

/**
 * Contextual CAD Entity Properties & Takeoff Binding inspector panel.
 * @param {object} props
 * @param {Array<object>} props.selectedEntities
 * @param {object} [props.scene]
 * @param {Array<object>} [props.layers]
 * @param {Array<object>} [props.conditions]
 * @param {string} [props.activeCondId]
 * @param {boolean} [props.darkMode]
 * @param {boolean} [props.docked]
 * @param {boolean} [props.readOnly]
 * @param {(entityIds: string[], patch: object) => void} [props.onUpdateEntities]
 * @param {(entities: object[], conditionId: string) => void} [props.onBindToCondition]
 * @param {(entities: object[]) => void} [props.onUnbindTakeoff]
 * @param {() => void} [props.onClose]
 */
export default function CadPropertiesPanel({
  selectedEntities = [],
  scene = null,
  layers = [],
  conditions = [],
  activeCondId = "",
  darkMode = true,
  docked = false,
  readOnly = false,
  onUpdateEntities,
  onBindToCondition,
  onUnbindTakeoff,
  onClose,
}) {
  const units = scene?.units || { code: "mm", meters_per_unit: 0.001, detail_regions: [] };
  const unitsCode = units.code || "mm";
  const allLayers = layers.length ? layers : scene?.layers || [];
  const layerNames = useMemo(() => {
    const set = new Set(["0"]);
    for (const l of allLayers) if (l?.name) set.add(l.name);
    for (const e of selectedEntities) if (e?.layer) set.add(e.layer);
    return [...set];
  }, [allLayers, selectedEntities]);

  const condById = useMemo(() => {
    const m = new Map();
    for (const c of conditions) if (c?.id) m.set(c.id, c);
    return m;
  }, [conditions]);

  const metricsSummary = useMemo(() => {
    let areaM2 = 0, areaSf = 0, lenM = 0, lenLf = 0, wallGrossSf = 0, wallNetSf = 0, openSf = 0, count = 0;
    let regionId = null;
    let scaleMult = 1;
    for (const ent of selectedEntities) {
      const m = measureCadEntity(ent, units, units.detail_regions);
      areaM2 += m.area_m2 || 0;
      areaSf += m.area_sf || 0;
      lenM += m.length_m || 0;
      lenLf += m.length_lf || 0;
      wallGrossSf += m.wall_sf || 0;
      wallNetSf += m.wall_sf_net || 0;
      openSf += m.openings_sf || 0;
      count += m.count || 0;
      if (m.detail_region_id) {
        regionId = m.detail_region_id;
        scaleMult = m.scale_multiplier || 1;
      }
    }
    return { areaM2, areaSf, lenM, lenLf, wallGrossSf, wallNetSf, openSf, count, regionId, scaleMult };
  }, [selectedEntities, units]);

  const ids = useMemo(() => selectedEntities.map((e) => e.id).filter(Boolean), [selectedEntities]);
  const single = selectedEntities.length === 1 ? selectedEntities[0] : null;
  const isLockedLayer = useMemo(() => {
    if (!selectedEntities.length) return false;
    const lmap = new Map(allLayers.map((l) => [l.name, l]));
    return selectedEntities.some((e) => lmap.get(e.layer)?.locked);
  }, [selectedEntities, allLayers]);

  const locked = readOnly || isLockedLayer;

  const patchSelected = (patch) => {
    if (!ids.length || locked) return;
    onUpdateEntities?.(ids, patch);
  };

  const commonLayer = useMemo(() => {
    if (!selectedEntities.length) return "";
    const first = selectedEntities[0]?.layer || "0";
    return selectedEntities.every((e) => (e?.layer || "0") === first) ? first : "";
  }, [selectedEntities]);

  const commonLinetype = useMemo(() => {
    if (!selectedEntities.length) return "BYLAYER";
    const first = String(selectedEntities[0]?.linetype || "BYLAYER").toUpperCase();
    return selectedEntities.every((e) => String(e?.linetype || "BYLAYER").toUpperCase() === first) ? first : "";
  }, [selectedEntities]);

  const currentColorValue = useMemo(() => {
    const tokenOf = (ent) => {
      if (!ent) return "";
      if (ent.color && /^#[0-9a-f]{3,6}$/i.test(ent.color)) return ent.color.toUpperCase();
      if (ent.aci === 0) return "BYBLOCK";
      if (ent.aci == null || ent.aci === 256) return "BYLAYER";
      return String(ent.aci);
    };
    if (!selectedEntities.length) return "";
    const first = tokenOf(selectedEntities[0]);
    return selectedEntities.every((e) => tokenOf(e) === first) ? first : "";
  }, [selectedEntities]);

  const boundCondId = useMemo(() => {
    if (!selectedEntities.length) return "";
    const first = selectedEntities[0]?.takeoff_binding?.condition_id || "";
    return selectedEntities.every((e) => (e?.takeoff_binding?.condition_id || "") === first) ? first : "";
  }, [selectedEntities]);

  const [pickCondId, setPickCondId] = useState("");
  const boundCond = boundCondId ? condById.get(boundCondId) : null;
  const targetCondId = boundCondId || (pickCondId && condById.has(pickCondId) ? pickCondId : "") || activeCondId || conditions[0]?.id || "";
  const isImperial = unitsCode === "ft" || unitsCode === "in";

  return (
    <aside
      className={`cad-panel${docked ? " is-docked" : ""}`}
      data-cad-theme={darkMode ? "dark" : "light"}
      aria-label={tx("CAD Properties")}
    >
      <div className="cad-panel-head">
        <Icon name="sliders" size={15} />
        <strong>
          {single ? `${single.type}` : selectedEntities.length > 1 ? tx("Properties ({{n}})", { n: selectedEntities.length }) : tx("Properties")}
        </strong>
        {onClose && (
          <button type="button" className="cad-icon-btn" title={tx("Close properties")} aria-label={tx("Close properties")} onClick={onClose}>
            <Icon name="close" size={14} />
          </button>
        )}
      </div>

      <div className="cad-panel-body">
        {selectedEntities.length === 0 ? (
          <div style={{ padding: "14px 12px", fontSize: 12, color: "var(--cad-ink-muted)", lineHeight: 1.5 }}>
            {tx("Select an entity on the drawing to inspect geometry, edit properties, or bind it to an estimating condition.")}
          </div>
        ) : (
          <>
            {isLockedLayer && (
              <div style={{ padding: "6px 12px", fontSize: 11, color: "var(--cad-warning)", borderBottom: "1px solid var(--cad-border)" }}>
                {tx("Selected entity is on a locked layer. Unlock layer to edit geometry.")}
              </div>
            )}

            <div className="cad-prop-section">
              <div className="cad-prop-section-title">{tx("General")}</div>
              <label className="cad-prop-row">
                <span className="cad-prop-label">{tx("Layer")}</span>
                <select className="cad-input is-mono" disabled={locked} value={commonLayer} onChange={(e) => patchSelected({ layer: e.target.value })}>
                  {!commonLayer && <option value="">{tx("(varies)")}</option>}
                  {layerNames.map((n) => <option key={n} value={n}>{n}</option>)}
                </select>
              </label>

              <label className="cad-prop-row">
                <span className="cad-prop-label">{tx("Color")}</span>
                <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <select
                    className="cad-input"
                    disabled={locked}
                    value={currentColorValue === "" ? "" : COLOR_MODES.some((m) => m.value === currentColorValue) ? currentColorValue : "HEX"}
                    onChange={(e) => {
                      const v = e.target.value;
                      if (v === "BYLAYER") patchSelected({ aci: 256, color: null });
                      else if (v === "BYBLOCK") patchSelected({ aci: 0, color: null });
                      else if (/^\d+$/.test(v)) patchSelected({ aci: Number(v), color: null });
                    }}
                  >
                    {currentColorValue === "" && <option value="">{tx("(varies)")}</option>}
                    {COLOR_MODES.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
                    {currentColorValue !== "" && !COLOR_MODES.some((m) => m.value === currentColorValue) && <option value="HEX">{currentColorValue || tx("Custom")}</option>}
                  </select>
                  <input
                    type="color"
                    disabled={locked}
                    aria-label={tx("Custom entity color")}
                    title={tx("Custom entity color")}
                    value={/^#[0-9a-f]{6}$/i.test(currentColorValue) ? currentColorValue : aciToHex(single?.aci ?? selectedEntities[0]?.aci ?? 7, darkMode)}
                    onChange={(e) => patchSelected({ color: e.target.value.toUpperCase(), aci: null })}
                    style={{ width: 26, height: 26, padding: 0, border: 0, cursor: "pointer", flexShrink: 0 }}
                  />
                </div>
              </label>

              <label className="cad-prop-row">
                <span className="cad-prop-label">{tx("Linetype")}</span>
                <select className="cad-input is-mono" disabled={locked} value={commonLinetype} onChange={(e) => patchSelected({ linetype: e.target.value })}>
                  {!commonLinetype && <option value="">{tx("(varies)")}</option>}
                  {LINETYPES.map((lt) => <option key={lt} value={lt}>{lt}</option>)}
                </select>
              </label>
            </div>

            {single && (
              <div className="cad-prop-section">
                <div className="cad-prop-section-title">{tx("Geometry")} ({unitsCode})</div>
                {single.type === "LINE" && (
                  <>
                    <NumField label={tx("Start X")} value={single.x1} disabled={locked} onCommit={(v) => patchSelected({ x1: v })} />
                    <NumField label={tx("Start Y")} value={single.y1} disabled={locked} onCommit={(v) => patchSelected({ y1: v })} />
                    <NumField label={tx("End X")} value={single.x2} disabled={locked} onCommit={(v) => patchSelected({ x2: v })} />
                    <NumField label={tx("End Y")} value={single.y2} disabled={locked} onCommit={(v) => patchSelected({ y2: v })} />
                    <div className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Length")}</span>
                      <span className="is-mono" style={{ fontSize: 11.5 }}>{formatCadLength(Math.hypot(single.x2 - single.x1, single.y2 - single.y1), unitsCode)}</span>
                    </div>
                    <div className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Angle")}</span>
                      <span className="is-mono" style={{ fontSize: 11.5 }}>{numFmt(((Math.atan2(single.y2 - single.y1, single.x2 - single.x1) * 180) / Math.PI + 360) % 360, 2)}°</span>
                    </div>
                  </>
                )}

                {single.type === "LWPOLYLINE" && (
                  <>
                    <label className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Closed")}</span>
                      <input type="checkbox" disabled={locked} checked={!!single.closed} onChange={(e) => patchSelected({ closed: e.target.checked })} />
                    </label>
                    <div className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Vertices")}</span>
                      <span className="is-mono" style={{ fontSize: 11.5 }}>{single.pts?.length || 0}</span>
                    </div>
                  </>
                )}

                {single.type === "CIRCLE" && (
                  <>
                    <NumField label={tx("Center X")} value={single.cx} disabled={locked} onCommit={(v) => patchSelected({ cx: v })} />
                    <NumField label={tx("Center Y")} value={single.cy} disabled={locked} onCommit={(v) => patchSelected({ cy: v })} />
                    <NumField label={tx("Radius")} value={single.r} disabled={locked} onCommit={(v) => v > 0 && patchSelected({ r: v })} />
                    <div className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Diameter")}</span>
                      <span className="is-mono" style={{ fontSize: 11.5 }}>{formatCadLength((single.r || 0) * 2, unitsCode)}</span>
                    </div>
                  </>
                )}

                {single.type === "ARC" && (
                  <>
                    <NumField label={tx("Center X")} value={single.cx} disabled={locked} onCommit={(v) => patchSelected({ cx: v })} />
                    <NumField label={tx("Center Y")} value={single.cy} disabled={locked} onCommit={(v) => patchSelected({ cy: v })} />
                    <NumField label={tx("Radius")} value={single.r} disabled={locked} onCommit={(v) => v > 0 && patchSelected({ r: v })} />
                    <NumField label={tx("Start (°)")} value={degFromRad(single.startAngle ?? 0)} disabled={locked} onCommit={(v) => patchSelected({ startAngle: radFromDeg(v) })} />
                    <NumField label={tx("End (°)")} value={degFromRad(single.endAngle ?? 0)} disabled={locked} onCommit={(v) => patchSelected({ endAngle: radFromDeg(v) })} />
                  </>
                )}

                {single.type === "ELLIPSE" && (
                  <>
                    <NumField label={tx("Center X")} value={single.cx} disabled={locked} onCommit={(v) => patchSelected({ cx: v })} />
                    <NumField label={tx("Center Y")} value={single.cy} disabled={locked} onCommit={(v) => patchSelected({ cy: v })} />
                    <NumField label={tx("Major dX")} value={single.mx} disabled={locked} onCommit={(v) => patchSelected({ mx: v })} />
                    <NumField label={tx("Major dY")} value={single.my} disabled={locked} onCommit={(v) => patchSelected({ my: v })} />
                    <NumField label={tx("Ratio")} value={single.ratio ?? 1} disabled={locked} onCommit={(v) => v > 0 && v <= 1 && patchSelected({ ratio: v })} />
                  </>
                )}

                {single.type === "SPLINE" && (
                  <>
                    <label className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Closed")}</span>
                      <input type="checkbox" disabled={locked} checked={!!single.closed} onChange={(e) => patchSelected({ closed: e.target.checked })} />
                    </label>
                    <div className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Control Pts")}</span>
                      <span className="is-mono" style={{ fontSize: 11.5 }}>{single.controlPts?.length || 0} (deg {single.degree ?? 3})</span>
                    </div>
                  </>
                )}

                {single.type === "HATCH" && (
                  <>
                    <label className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Solid Fill")}</span>
                      <input type="checkbox" disabled={locked} checked={!!single.solid} onChange={(e) => patchSelected({ solid: e.target.checked })} />
                    </label>
                    <TextField label={tx("Pattern")} value={single.pattern || "ANSI31"} disabled={locked || !!single.solid} mono onCommit={(v) => patchSelected({ pattern: v || "ANSI31" })} />
                    <NumField label={tx("Scale")} value={single.scale ?? 1} disabled={locked || !!single.solid} onCommit={(v) => v > 0 && patchSelected({ scale: v })} />
                    <NumField label={tx("Angle (°)")} value={single.angle ?? 0} disabled={locked || !!single.solid} onCommit={(v) => patchSelected({ angle: v })} />
                  </>
                )}

                {(single.type === "TEXT" || single.type === "MTEXT") && (
                  <>
                    <TextAreaField label={tx("Contents")} value={single.text || ""} disabled={locked} onCommit={(v) => patchSelected({ text: v })} />
                    <NumField label="X" value={single.x} disabled={locked} onCommit={(v) => patchSelected({ x: v })} />
                    <NumField label="Y" value={single.y} disabled={locked} onCommit={(v) => patchSelected({ y: v })} />
                    <NumField label={tx("Height")} value={single.height ?? 2.5} disabled={locked} onCommit={(v) => v > 0 && patchSelected({ height: v })} />
                    <NumField label={tx("Rotation (°)")} value={single.rotation ?? 0} disabled={locked} onCommit={(v) => patchSelected({ rotation: v })} />
                  </>
                )}

                {single.type === "DIMENSION" && (
                  <>
                    <TextField label={tx("Text Override")} value={single.textOverride || ""} placeholder="<>" disabled={locked} mono onCommit={(v) => patchSelected({ textOverride: v || null })} />
                    <div className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Measured")}</span>
                      <span className="is-mono" style={{ fontSize: 11.5 }}>{formatCadLength(single.measured ?? 0, unitsCode)}</span>
                    </div>
                  </>
                )}

                {single.type === "WALL" && (
                  <>
                    <NumField label={tx("Thickness")} value={single.thickness ?? 150} disabled={locked} onCommit={(v) => v > 0 && patchSelected({ thickness: v })} />
                    <NumField label={tx("Height")} value={single.height ?? 3000} disabled={locked} onCommit={(v) => v >= 0 && patchSelected({ height: v })} />
                    <label className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Justify")}</span>
                      <select className="cad-input" disabled={locked} value={single.justification || "center"} onChange={(e) => patchSelected({ justification: e.target.value })}>
                        <option value="center">{tx("Center")}</option>
                        <option value="left">{tx("Left")}</option>
                        <option value="right">{tx("Right")}</option>
                      </select>
                    </label>
                    <TextField label={tx("Wall Type")} value={single.wall_type || ""} disabled={locked} onCommit={(v) => patchSelected({ wall_type: v })} />
                    <div className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Openings")}</span>
                      <span className="is-mono" style={{ fontSize: 11.5 }}>{single.openings?.length || 0}</span>
                    </div>
                  </>
                )}

                {single.type === "INSERT" && (
                  <>
                    <div className="cad-prop-row">
                      <span className="cad-prop-label">{tx("Block")}</span>
                      <span className="is-mono" style={{ fontSize: 11.5, overflow: "hidden", textOverflow: "ellipsis" }}>{single.block}</span>
                    </div>
                    <NumField label="X" value={single.x} disabled={locked} onCommit={(v) => patchSelected({ x: v })} />
                    <NumField label="Y" value={single.y} disabled={locked} onCommit={(v) => patchSelected({ y: v })} />
                    <NumField label={tx("Scale X")} value={single.sx ?? 1} disabled={locked} onCommit={(v) => v !== 0 && patchSelected({ sx: v })} />
                    <NumField label={tx("Scale Y")} value={single.sy ?? 1} disabled={locked} onCommit={(v) => v !== 0 && patchSelected({ sy: v })} />
                    <NumField label={tx("Rotation (°)")} value={single.rotation ?? 0} disabled={locked} onCommit={(v) => patchSelected({ rotation: v })} />
                    {single.attribs && Object.keys(single.attribs).length > 0 && (
                      <div style={{ marginTop: 4, display: "flex", flexDirection: "column", gap: 3 }}>
                        <span className="cad-prop-label">{tx("Attributes")}</span>
                        {Object.entries(single.attribs).map(([k, v]) => (
                          <div key={k} className="cad-prop-row">
                            <span className="cad-prop-label" style={{ fontSize: 10.5 }}>{k}</span>
                            <span className="is-mono" style={{ fontSize: 11 }}>{String(v)}</span>
                          </div>
                        ))}
                      </div>
                    )}
                  </>
                )}
              </div>
            )}

            <div className="cad-takeoff-card">
              <div className="cad-prop-section-title">{tx("Takeoff Binding & Analytical Qty")}</div>

              <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                {metricsSummary.areaSf > 0 && (
                  <div className="cad-takeoff-qty">
                    {isImperial ? `${numFmt(metricsSummary.areaSf, 2)} SF` : `${numFmt(metricsSummary.areaM2, 2)} m²`}
                    <span style={{ fontSize: 11, fontWeight: 500, color: "var(--cad-ink-muted)", marginLeft: 6 }}>
                      ({isImperial ? `${numFmt(metricsSummary.areaM2, 2)} m²` : `${numFmt(metricsSummary.areaSf, 2)} SF`})
                    </span>
                  </div>
                )}
                {metricsSummary.lenLf > 0 && (
                  <div style={{ fontFamily: "var(--f-mono)", fontSize: 12.5, fontWeight: 600 }}>
                    {tx("Length")}: {isImperial ? `${numFmt(metricsSummary.lenLf, 2)} LF` : `${numFmt(metricsSummary.lenM, 3)} m`}
                  </div>
                )}
                {metricsSummary.wallGrossSf > 0 && (() => {
                  const wallNetM2 = metricsSummary.wallNetSf / SQFT_PER_M2;
                  const openM2 = metricsSummary.openSf / SQFT_PER_M2;
                  return (
                    <div style={{ fontFamily: "var(--f-mono)", fontSize: 11.5, color: "var(--cad-ink-soft)" }}>
                      {tx("Wall Net")}:{" "}
                      {isImperial
                        ? `${formatCadArea(metricsSummary.wallNetSf, "ft")} (${numFmt(wallNetM2, 2)} m²)`
                        : `${numFmt(wallNetM2, 2)} m² (${formatCadArea(metricsSummary.wallNetSf, "ft")})`}
                      {metricsSummary.openSf > 0
                        ? (isImperial ? ` (-${numFmt(metricsSummary.openSf, 1)} SF open)` : ` (-${numFmt(openM2, 2)} m² open)`)
                        : ""}
                    </div>
                  );
                })()}
                {metricsSummary.count > 0 && (
                  <div style={{ fontFamily: "var(--f-mono)", fontSize: 12.5, fontWeight: 600 }}>
                    {tx("Count")}: {metricsSummary.count} EA
                  </div>
                )}
                {metricsSummary.regionId && (
                  <div style={{ fontSize: 11, color: "var(--cad-warning)" }}>
                    {tx("Detail region scale")} ×{metricsSummary.scaleMult}
                  </div>
                )}
              </div>

              {boundCond ? (
                <div style={{ display: "flex", alignItems: "center", gap: 8, paddingTop: 4, borderTop: "1px solid var(--cad-border)" }}>
                  <span className="cad-swatch" aria-hidden="true" style={{ "--swatch": boundCond.color || "#38bdf8" }} />
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: 12, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {boundCond.finish_tag || boundCond.name}
                    </div>
                    <div style={{ fontSize: 10.5, color: "var(--cad-ink-muted)" }}>
                      {tx("Linked to estimate condition")}
                    </div>
                  </div>
                  {!readOnly && (
                    <button type="button" className="cad-btn is-danger" onClick={() => onUnbindTakeoff?.(selectedEntities)}>
                      {tx("Unlink")}
                    </button>
                  )}
                </div>
              ) : conditions.length > 0 && !readOnly ? (
                <div style={{ display: "flex", gap: 6, paddingTop: 4, borderTop: "1px solid var(--cad-border)" }}>
                  <select
                    className="cad-input"
                    aria-label={tx("Target estimating condition")}
                    value={targetCondId}
                    onChange={(e) => setPickCondId(e.target.value)}
                    style={{ flex: 1 }}
                  >
                    {conditions.map((c) => (
                      <option key={c.id} value={c.id}>{c.finish_tag || c.name}</option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="cad-btn is-primary"
                    onClick={() => {
                      if (targetCondId) onBindToCondition?.(selectedEntities, targetCondId);
                    }}
                  >
                    {tx("Bind →")}
                  </button>
                </div>
              ) : (
                <div style={{ fontSize: 11, color: "var(--cad-ink-muted)" }}>
                  {tx("Create an estimating condition to bind CAD geometry directly to takeoff quantities.")}
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </aside>
  );
}
