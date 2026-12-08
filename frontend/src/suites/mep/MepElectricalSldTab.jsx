// Interactive View #3 — Electrical Panel Tree & One-Line SLD + Inline Panel/Circuit Schedule Editor.
import { useEffect, useMemo, useRef, useState } from "react";
import { tx } from "../../i18n/index.js";
import { mepApi } from "./mepApi.js";

const VIEW_W = 1120;
const VIEW_H = 560;
const LOAD_KINDS = ["general", "lighting", "socket", "hvac", "motor", "heater", "feeder", "firePump"];
const CABLE_TYPES = ["NYM", "NYY", "NYFGbY", "N2XSY", "FRC"];

export default function MepElectricalSldTab({
  projectId,
  rev,
  mechx,
  sldLayout,
  highlightPanelId = null,
  onModelUpdated,
  onSolveUpdated,
}) {
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [selectedPanelId, setSelectedPanelId] = useState(highlightPanelId);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const dragRef = useRef(null);

  useEffect(() => {
    if (highlightPanelId) setSelectedPanelId(highlightPanelId);
  }, [highlightPanelId]);

  const sources = sldLayout?.sources || {};
  const layoutPanels = sldLayout?.panels || [];
  const edges = sldLayout?.edges || [];
  const summary = sldLayout?.summary || {};
  const rawElec = mechx?.electrical || { panels: [], supplyKind: "pln", earthingSystem: "tnCs" };
  const rawPanels = rawElec.panels || [];
  const floors = mechx?.project?.floors || [];

  const activePanelId = selectedPanelId && rawPanels.some((p) => p.id === selectedPanelId)
    ? selectedPanelId
    : rawPanels[0]?.id || layoutPanels[0]?.id || null;

  const activeLayoutPanel = useMemo(
    () => layoutPanels.find((p) => p.id === activePanelId) || null,
    [layoutPanels, activePanelId],
  );
  const activeRawPanel = useMemo(
    () => rawPanels.find((p) => p.id === activePanelId) || null,
    [rawPanels, activePanelId],
  );

  const posById = useMemo(() => {
    const m = new Map();
    for (const key of ["utility", "transformer", "genset", "transfer_switch"]) {
      const s = sources[key];
      if (s) m.set(s.id, { x: s.x_norm * VIEW_W, y: s.y_norm * VIEW_H });
    }
    for (const p of layoutPanels) {
      m.set(p.id, { x: p.x_norm * VIEW_W, y: p.y_norm * VIEW_H });
    }
    return m;
  }, [sources, layoutPanels]);

  async function saveElectrical(nextElec) {
    setBusy(true);
    setErr("");
    setMsg("");
    try {
      const updated = await mepApi.putModel(projectId, {
        expected_rev: rev,
        electrical: nextElec,
      });
      onModelUpdated?.(updated);
      const solved = await mepApi.solve(projectId);
      onSolveUpdated?.(solved);
      setMsg(tx("Electrical schedule saved & solved."));
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function syncDuties() {
    setBusy(true);
    setErr("");
    setMsg("");
    try {
      const res = await mepApi.syncDuties(projectId, rev);
      const fresh = await mepApi.getModel(projectId);
      onModelUpdated?.(fresh);
      const solved = await mepApi.solve(projectId);
      onSolveUpdated?.(solved);
      setMsg(
        res.changed
          ? tx("Synced MEP equipment duties ({{n}} panels).", { n: res.panels ?? 0 })
          : tx("MEP duties already up to date ({{n}} panels).", { n: res.panels ?? 0 }),
      );
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  }

  function addPanel() {
    const idx = rawPanels.length + 1;
    const pid = `P${idx}`;
    const nextPanels = [
      ...rawPanels,
      {
        id: pid,
        name: rawPanels.length === 0 ? "MDP" : `Sub-Panel ${idx}`,
        tag: rawPanels.length === 0 ? "MDP" : `LP-${idx}`,
        system: "threePhase",
        voltage: 400,
        floorIndex: 0,
        essential: false,
        upsBacked: false,
        circuits: [],
      },
    ];
    setSelectedPanelId(pid);
    saveElectrical({ ...rawElec, panels: nextPanels });
  }

  function updateRawPanel(patch) {
    if (!activeRawPanel) return;
    const nextPanels = rawPanels.map((p) => (p.id === activeRawPanel.id ? { ...p, ...patch } : p));
    saveElectrical({ ...rawElec, panels: nextPanels });
  }

  function addCircuit() {
    if (!activeRawPanel) return;
    const cur = activeRawPanel.circuits || [];
    const cid = `${activeRawPanel.id}_C${cur.length + 1}`;
    const nextCircuits = [
      ...cur,
      {
        id: cid,
        name: `Circuit ${cur.length + 1}`,
        loadKind: "general",
        phases: 1,
        loadW: 1500,
        cableType: "NYM",
        lengthM: 20,
      },
    ];
    updateRawPanel({ circuits: nextCircuits });
  }

  function updateCircuit(cid, patch) {
    if (!activeRawPanel) return;
    const nextCircuits = (activeRawPanel.circuits || []).map((c) => (c.id === cid ? { ...c, ...patch } : c));
    updateRawPanel({ circuits: nextCircuits });
  }

  function removeCircuit(cid) {
    if (!activeRawPanel) return;
    updateRawPanel({ circuits: (activeRawPanel.circuits || []).filter((c) => c.id !== cid) });
  }

  const solvedCircuitById = useMemo(
    () => new Map((activeLayoutPanel?.circuits || []).map((c) => [c.id, c])),
    [activeLayoutPanel],
  );

  return (
    <div className="mep-stage">
      {/* Top Summary + Sync Duties */}
      <div className="mep-card" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
          <span className="mep-badge mep-badge-accent">{`${summary.panel_count ?? rawPanels.length} ${tx("Panels")}`}</span>
          <span className="mep-badge">{`${summary.circuit_count ?? 0} ${tx("Circuits")}`}</span>
          <span className="mep-badge mep-mono">{tx("Connected {{kw}} kW", { kw: summary.connected_kw ?? 0 })}</span>
          <span className="mep-badge mep-mono">{tx("Demand {{kva}} kVA", { kva: summary.demand_kva ?? 0 })}</span>
          {summary.origin_fault_ka != null && (
            <span className="mep-badge mep-mono">{tx("Fault {{ka}} kA", { ka: summary.origin_fault_ka })}</span>
          )}
          <span className={`mep-badge ${(summary.error_count || 0) > 0 ? "mep-badge-danger" : (summary.warning_count || 0) > 0 ? "mep-badge-warn" : "mep-badge-ok"}`}>
            {tx("{{e}} err · {{w}} warn", { e: summary.error_count ?? 0, w: summary.warning_count ?? 0 })}
          </span>
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          <button type="button" className="ot-btn ot-btn-sm" disabled={busy} onClick={addPanel}>
            {tx("+ Add Panel")}
          </button>
          <button type="button" className="ot-btn ot-btn-primary ot-btn-sm" disabled={busy} onClick={syncDuties}>
            {busy ? tx("Syncing…") : tx("Sync MEP Equipment Duties")}
          </button>
        </div>
      </div>

      {(err || msg) && (
        <div className={`mep-badge ${err ? "mep-badge-danger" : "mep-badge-ok"}`} style={{ padding: "6px 10px" }}>
          {err || msg}
        </div>
      )}

      {/* Interactive Zoom/Pan SVG SLD */}
      <div
        className="mep-svg-viewport"
        style={{ height: 420 }}
        onWheel={(e) => {
          e.preventDefault();
          setZoom((z) => Math.max(0.5, Math.min(4, z * (e.deltaY < 0 ? 1.12 : 0.89))));
        }}
        onPointerDown={(e) => {
          if (e.button === 0 || e.button === 1) {
            dragRef.current = { x: e.clientX, y: e.clientY, ox: pan.x, oy: pan.y };
          }
        }}
        onPointerMove={(e) => {
          if (!dragRef.current) return;
          setPan({ x: dragRef.current.ox + (e.clientX - dragRef.current.x), y: dragRef.current.oy + (e.clientY - dragRef.current.y) });
        }}
        onPointerUp={() => { dragRef.current = null; }}
        onPointerLeave={() => { dragRef.current = null; }}
      >
        <div className="mep-svg-toolbar" onPointerDown={(e) => e.stopPropagation()}>
          <button type="button" className="mep-canvas-tool" onClick={() => setZoom((z) => Math.min(4, z * 1.2))}>+</button>
          <button type="button" className="mep-canvas-tool" onClick={() => setZoom((z) => Math.max(0.5, z / 1.2))}>−</button>
          <button type="button" className="mep-canvas-tool" onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }); }}>{tx("Fit")}</button>
        </div>

        {layoutPanels.length === 0 && rawPanels.length === 0 ? (
          <div style={{ padding: 32, textAlign: "center", color: "var(--ink-muted)" }}>
            {tx("No electrical panels yet. Click '+ Add Panel' or 'Sync MEP Equipment Duties' to create one.")}
          </div>
        ) : (
          <svg width="100%" height="100%" viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}>
            <g transform={`translate(${pan.x},${pan.y}) scale(${zoom})`}>
              {/* Feeder & Source Edges */}
              {edges.map((e) => {
                const a = posById.get(e.from_id);
                const b = posById.get(e.to_id);
                if (!a || !b) return null;
                const midY = (a.y + b.y) / 2;
                const isStandby = e.kind === "standby_source";
                const stroke = e.life_safety ? "#dc2626" : isStandby ? "#d97706" : "#0e636b";
                return (
                  <g key={e.id}>
                    <path
                      d={`M${a.x},${a.y + 22} L${a.x},${midY} L${b.x},${midY} L${b.x},${b.y - 22}`}
                      fill="none"
                      stroke={stroke}
                      strokeWidth={2.2}
                      strokeDasharray={isStandby ? "6 4" : undefined}
                    />
                    {e.label && (
                      <text x={(a.x + b.x) / 2} y={midY - 5} textAnchor="middle" fontSize={9} fontFamily="Space Mono, monospace" fill="#334155">
                        {e.label}
                      </text>
                    )}
                  </g>
                );
              })}

              {/* Sources (Utility, TX, Genset, ATS) */}
              {["utility", "transformer", "genset", "transfer_switch"].map((key) => {
                const src = sources[key];
                if (!src) return null;
                const pos = posById.get(src.id);
                if (!pos) return null;
                const title =
                  key === "utility"
                    ? src.label
                    : key === "transformer"
                    ? `TX ${src.kva || "?"} kVA`
                    : key === "genset"
                    ? `Genset ${src.rating_kva || "?"} kVA`
                    : src.label || "ATS";
                return (
                  <g key={src.id} transform={`translate(${pos.x},${pos.y})`}>
                    <rect x={-72} y={-20} width={144} height={40} rx={4} fill="#f1f5f9" stroke="#334155" strokeWidth={1.6} />
                    <text x={0} y={-2} textAnchor="middle" fontSize={10.5} fontWeight={700} fill="#0f172a">
                      {title}
                    </text>
                    <text x={0} y={12} textAnchor="middle" fontSize={8.5} fontFamily="Space Mono, monospace" fill="#475569">
                      {key === "utility" && src.origin_fault_ka ? `Isc ${src.origin_fault_ka} kA` : key.toUpperCase()}
                    </text>
                  </g>
                );
              })}

              {/* Panel Nodes */}
              {layoutPanels.map((p) => {
                const pos = posById.get(p.id);
                if (!pos) return null;
                const sel = p.id === activePanelId;
                const hasWarn = (p.warnings || []).length > 0;
                return (
                  <g
                    key={p.id}
                    transform={`translate(${pos.x},${pos.y})`}
                    style={{ cursor: "pointer" }}
                    onClick={(ev) => {
                      ev.stopPropagation();
                      setSelectedPanelId(p.id);
                    }}
                  >
                    <rect
                      x={-84}
                      y={-28}
                      width={168}
                      height={56}
                      rx={4}
                      fill={sel ? "#ecfeff" : "#ffffff"}
                      stroke={sel ? "#0e636b" : hasWarn ? "#d97706" : "#1e293b"}
                      strokeWidth={sel ? 2.6 : 1.5}
                    />
                    <text x={0} y={-10} textAnchor="middle" fontSize={11} fontWeight={700} fill="#0f172a">
                      {`${p.tag || p.name} (${p.incomer_class || "MCCB"} ${Math.round(p.incomer_a || 0)}A)`}
                    </text>
                    <text x={0} y={5} textAnchor="middle" fontSize={9.5} fontFamily="Space Mono, monospace" fill="#334155">
                      {`${p.demand_kva ?? 0} kVA · VD ${p.vd_pct ?? 0}%`}
                    </text>
                    <text x={0} y={19} textAnchor="middle" fontSize={8.5} fontFamily="Space Mono, monospace" fill={hasWarn ? "#b45309" : "#0f766e"}>
                      {`${p.fault_ka != null ? `${p.fault_ka} kA · ` : ""}${p.circuits?.length || 0} ckt${p.essential ? " · ESS" : ""}`}
                    </text>
                  </g>
                );
              })}
            </g>
          </svg>
        )}
      </div>

      {/* Panel & Circuit Schedule Editor */}
      {activeRawPanel && (
        <div className="mep-card">
          <div className="mep-card-title">
            <span>{tx("Panel Schedule: {{name}}", { name: activeRawPanel.name || activeRawPanel.id })}</span>
            <div style={{ display: "flex", gap: 6 }}>
              <select
                className="mep-select mep-select-sm"
                style={{ width: 170 }}
                aria-label={tx("Select panel")}
                value={activeRawPanel.id}
                onChange={(e) => setSelectedPanelId(e.target.value)}
              >
                {rawPanels.map((p) => (
                  <option key={p.id} value={p.id}>{`${p.tag || p.name} (${p.id})`}</option>
                ))}
              </select>
              <button type="button" className="ot-btn ot-btn-primary ot-btn-sm" disabled={busy} onClick={addCircuit}>
                {tx("+ Add Circuit")}
              </button>
            </div>
          </div>

          {/* Inline Panel Properties */}
          <div className="mep-field-row" style={{ marginBottom: 12 }}>
            <div className="mep-field">
              <label>{tx("Panel name")}</label>
              <input
                className="mep-input mep-input-sm"
                defaultValue={activeRawPanel.name || ""}
                onBlur={(e) => e.target.value !== activeRawPanel.name && updateRawPanel({ name: e.target.value })}
              />
            </div>
            <div className="mep-field">
              <label>{tx("System")}</label>
              <select
                className="mep-select mep-select-sm"
                value={activeRawPanel.system || "threePhase"}
                onChange={(e) => updateRawPanel({ system: e.target.value, voltage: e.target.value === "singlePhase" ? 230 : 400 })}
              >
                <option value="threePhase">{tx("3-Phase 400V")}</option>
                <option value="singlePhase">{tx("1-Phase 230V")}</option>
              </select>
            </div>
            <div className="mep-field">
              <label>{tx("Floor")}</label>
              <select
                className="mep-select mep-select-sm"
                value={activeRawPanel.floorIndex ?? 0}
                onChange={(e) => updateRawPanel({ floorIndex: Number(e.target.value) })}
              >
                {(floors.length ? floors : [{ name: "L1" }]).map((f, i) => (
                  <option key={i} value={i}>{f.name || `L${i + 1}`}</option>
                ))}
              </select>
            </div>
            <div className="mep-field" style={{ justifyContent: "flex-end" }}>
              <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={!!activeRawPanel.essential}
                  onChange={(e) => updateRawPanel({ essential: e.target.checked })}
                />
                <span>{tx("Essential / Genset backed")}</span>
              </label>
            </div>
          </div>

          {/* Circuits Table */}
          <div style={{ overflowX: "auto" }}>
            <table className="mep-table">
              <thead>
                <tr>
                  <th>{tx("Circuit")}</th>
                  <th>{tx("Kind")}</th>
                  <th>{tx("Ph")}</th>
                  <th>{tx("Load (W)")}</th>
                  <th>{tx("Len (m)")}</th>
                  <th>{tx("Breaker")}</th>
                  <th>{tx("Cable")}</th>
                  <th>{tx("VD% (Cum)")}</th>
                  <th>{tx("Fault / ADS")}</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {(activeRawPanel.circuits || []).map((rc) => {
                  const sc = solvedCircuitById.get(rc.id);
                  return (
                    <tr key={rc.id}>
                      <td>
                        <input
                          className="mep-input mep-input-sm"
                          style={{ minWidth: 120 }}
                          defaultValue={rc.name || rc.id}
                          onBlur={(e) => e.target.value !== rc.name && updateCircuit(rc.id, { name: e.target.value })}
                        />
                      </td>
                      <td>
                        <select
                          className="mep-select mep-select-sm"
                          value={rc.loadKind || "general"}
                          onChange={(e) => updateCircuit(rc.id, { loadKind: e.target.value })}
                        >
                          {LOAD_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
                        </select>
                      </td>
                      <td>
                        <select
                          className="mep-select mep-select-sm"
                          style={{ width: 58 }}
                          value={rc.phases || (rc.threePhase ? 3 : 1)}
                          onChange={(e) => updateCircuit(rc.id, { phases: Number(e.target.value), threePhase: Number(e.target.value) === 3 })}
                        >
                          <option value={1}>1P</option>
                          <option value={3}>3P</option>
                        </select>
                      </td>
                      <td>
                        <input
                          type="number"
                          step="100"
                          className="mep-input mep-input-sm mep-mono"
                          style={{ width: 80 }}
                          defaultValue={rc.loadW ?? rc.powerW ?? 0}
                          onBlur={(e) => updateCircuit(rc.id, { loadW: Number(e.target.value) || 0 })}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          step="1"
                          className="mep-input mep-input-sm mep-mono"
                          style={{ width: 64 }}
                          defaultValue={rc.lengthM ?? rc.length ?? 20}
                          onBlur={(e) => updateCircuit(rc.id, { lengthM: Number(e.target.value) || 1 })}
                        />
                      </td>
                      <td className="mep-mono">
                        {sc ? `${sc.breaker_class} ${Math.round(sc.breaker_a)}A ${sc.breaker_curve}` : "—"}
                      </td>
                      <td>
                        <div style={{ display: "flex", gap: 4, alignItems: "center" }}>
                          <select
                            className="mep-select mep-select-sm"
                            style={{ width: 78 }}
                            value={rc.cableType || "NYM"}
                            onChange={(e) => updateCircuit(rc.id, { cableType: e.target.value })}
                          >
                            {CABLE_TYPES.map((ct) => <option key={ct} value={ct}>{ct}</option>)}
                          </select>
                          <span className="mep-mono">{sc?.cable_mm2 ? `${sc.cable_mm2}mm²` : ""}</span>
                        </div>
                      </td>
                      <td className="mep-mono">
                        {sc ? (
                          <span className={`mep-badge ${sc.vd_within_limit === false ? "mep-badge-danger" : "mep-badge-ok"}`}>
                            {`${sc.vd_pct}% (${sc.cumulative_vd_pct}%)`}
                          </span>
                        ) : "—"}
                      </td>
                      <td className="mep-mono">
                        {sc ? (
                          <span className={`mep-badge ${sc.ads_ok === false ? "mep-badge-danger" : "mep-badge-ok"}`}>
                            {`${sc.fault_ka != null ? `${sc.fault_ka}kA ` : ""}${sc.ads_ok === false ? tx("FAIL") : tx("ADS OK")}`}
                          </span>
                        ) : "—"}
                      </td>
                      <td>
                        <button
                          type="button"
                          className="ot-btn ot-btn-sm ot-btn-danger"
                          aria-label={tx("Remove circuit")}
                          onClick={() => removeCircuit(rc.id)}
                        >
                          ×
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
