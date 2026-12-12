// Layer-Scoped Collapsible MEP Inspector + Promoted ResultCards + Push BOM to Estimate Modal.
import { useMemo, useState } from "react";
import { api } from "../../api.js";
import { tx } from "../../i18n/index.js";
import {
  DISCIPLINES,
  DUCT_PRODUCTS,
  MEP_SERVICES,
  NODE_COMPONENTS,
  PIPE_PRODUCTS,
  PLUMBING_FIXTURES,
  ROOM_TYPES,
  formatMepMoney,
  mepApi,
} from "./mepApi.js";

function ResultCard({ headline, label, verdict, tone = "neutral" }) {
  const badgeCls =
    tone === "ok"
      ? "mep-badge mep-badge-ok"
      : tone === "warn"
      ? "mep-badge mep-badge-warn"
      : tone === "danger"
      ? "mep-badge mep-badge-danger"
      : "mep-badge";
  return (
    <div className="mep-result-card">
      <div className="mep-result-main">
        <span className="mep-result-headline">{headline}</span>
        <span className="mep-result-label">{label}</span>
      </div>
      {verdict ? <span className={badgeCls}>{verdict}</span> : null}
    </div>
  );
}

function DisclosureSection({ title, defaultOpen = false, badge = null, children }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="mep-disclosure">
      <button type="button" className="mep-disclosure-btn" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <span>{title}</span>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          {badge}
          <span aria-hidden="true">{open ? "▾" : "▸"}</span>
        </span>
      </button>
      {open && <div className="mep-disclosure-body">{children}</div>}
    </div>
  );
}

function worstDeliveredKpa(water) {
  const deliv = water?.delivered_kpa;
  if (typeof deliv === "number") return deliv;
  if (!deliv || typeof deliv !== "object") return null;
  const vals = Object.values(deliv).filter((v) => typeof v === "number" && Number.isFinite(v) && v > 0);
  return vals.length ? Math.min(...vals) : null;
}

export default function MepInspector({
  projectId,
  mechx,
  solve,
  selection,
  onClearSelection,
  onMutateMechx,
  onDeleteSelection,
  onSolve,
  onSeedFromTakeoff,
  hiddenServices,
  onToggleService,
  heatmapOn,
  onToggleHeatmap,
  onOpenWorkspaceStage,
  currency = "IDR",
  busy = false,
}) {
  const [collapsed, setCollapsed] = useState(false);
  const [discipline, setDiscipline] = useState("plumbing");
  const [pushModal, setPushModal] = useState(null);
  const [pushBusy, setPushBusy] = useState(false);
  const [pushErr, setPushErr] = useState("");
  const [pushCurrency, setPushCurrency] = useState(currency === "USD" ? "USD" : "IDR");
  const [autoPlaceBusyId, setAutoPlaceBusyId] = useState("");
  const [autoPlaceErr, setAutoPlaceErr] = useState("");
  const [bimBusy, setBimBusy] = useState(false);
  const [bimMsg, setBimMsg] = useState("");
  const [bimErr, setBimErr] = useState("");

  const water = solve?.water || solve?.result?.water_solve || {};
  const tanksRes = solve?.result?.tanks_and_reserve || {};
  const fire = solve?.fire || solve?.result?.fire || {};
  const hvac = solve?.hvac || solve?.result?.hvac_and_hw || {};
  const elec = solve?.electrical || solve?.result?.electrical || {};
  const summary = useMemo(() => {
    const targetKpa = Number(water?.target_residual_kpa ?? 100);
    const minKpa = worstDeliveredKpa(water);
    const pump = water?.pump_duty;
    const reserve = tanksRes?.water_reserve;

    // Fire metrics
    const fireHazard = fire?.hazard || mechx?.settings?.fireHazard || "ordinaryHazard1";
    const fireBases = fire?.standpipe?.system_bases || [];
    const firePump = fireBases[0]?.rating || fire?.fire_pump_rating;
    const fireReserveOk = !(fire?.fire_tank_reserves || []).some((r) => r.verdict && r.verdict !== "ok");

    // HVAC metrics
    const fanDuty = hvac?.fan_duty || {};
    const supplyFans = Object.values(fanDuty?.supply_by_root || {});
    const maxStaticPa = supplyFans.length ? Math.max(...supplyFans.map((f) => Number(f.total_static_pa || 0))) : null;
    const totalFanKw = supplyFans.reduce((s, f) => s + Number(f.motor_kw || 0), 0);
    const cool = hvac?.cooling_load || {};
    const airBal = hvac?.duct_static?.air_balance || {};

    // Electrical metrics
    const sysSup = elec?.supply_study?.system_supply || {};
    const demandKva = Number(sysSup.demand_va || 0) / 1000;
    const panels = Object.values(elec?.panels || {});
    const maxIncomer = panels.length ? Math.max(...panels.map((p) => Number(p.incomer?.rating_a || 0))) : 0;
    const circuits = Object.values(elec?.circuits || {});
    const maxVd = circuits.length
      ? Math.max(...circuits.map((c) => Number(c.voltage_drop?.cumulative_drop_percent ?? c.voltage_drop?.drop_percent ?? 0)))
      : null;
    const faultKa = elec?.supply_study?.origin_fault_ka;
    const elecWarns = (elec?.warnings || []).length;

    return {
      targetKpa,
      minKpa,
      pump,
      reserve,
      fireHazard,
      firePump,
      fireReserveOk,
      maxStaticPa,
      totalFanKw,
      cool,
      airBal,
      demandKva,
      maxIncomer,
      maxVd,
      faultKa,
      elecWarns,
    };
  }, [water, tanksRes, fire, hvac, elec, mechx]);

  const nodes = mechx?.network?.nodes || [];
  const edges = mechx?.network?.edges || [];
  const rooms = mechx?.rooms || [];
  const grids = mechx?.gridLines || mechx?.grid_lines || [];
  const hvacRoomResults = hvac?.room_air?.rooms || {};

  const selectedNode = selection?.type === "node" ? nodes.find((n) => n.id === selection.id) : null;
  const selectedEdge = selection?.type === "edge" ? edges.find((e) => e.id === selection.id) : null;
  const selectedRoom = selection?.type === "room" ? rooms.find((r) => r.id === selection.id) : null;
  const selectedGrid = selection?.type === "grid" ? grids.find((g) => g.id === selection.id) : null;

  const updateNode = (patch) => {
    if (!selectedNode) return;
    onMutateMechx?.({
      ...mechx,
      network: {
        ...(mechx.network || {}),
        nodes: nodes.map((n) => (n.id === selectedNode.id ? { ...n, ...patch } : n)),
      },
    });
  };

  const updateEdge = (patch) => {
    if (!selectedEdge) return;
    onMutateMechx?.({
      ...mechx,
      network: {
        ...(mechx.network || {}),
        edges: edges.map((e) => (e.id === selectedEdge.id ? { ...e, ...patch } : e)),
      },
    });
  };

  const updateRoom = (patch) => {
    if (!selectedRoom) return;
    onMutateMechx?.({
      ...mechx,
      rooms: rooms.map((r) => (r.id === selectedRoom.id ? { ...r, ...patch } : r)),
    });
  };

  async function handleAutoPlace(roomId) {
    if (!projectId || !roomId) return;
    setAutoPlaceBusyId(roomId);
    setAutoPlaceErr("");
    try {
      const res = await mepApi.autoPlaceTerminals(projectId, roomId);
      if (res.model) {
        onMutateMechx?.(res.model, { pushUndo: true, persist: false, rev: res.rev });
      }
      await onSolve?.();
    } catch (e) {
      setAutoPlaceErr(e.message);
    } finally {
      setAutoPlaceBusyId("");
    }
  }

  async function openPushPreview() {
    setPushBusy(true);
    setPushErr("");
    try {
      const preview = await mepApi.pushEstimate(projectId, false);
      setPushModal(preview);
    } catch (e) {
      setPushErr(e.message);
    } finally {
      setPushBusy(false);
    }
  }

  async function commitPush() {
    setPushBusy(true);
    setPushErr("");
    try {
      const res = await mepApi.pushEstimate(projectId, true);
      setPushModal(res);
    } catch (e) {
      setPushErr(e.message);
    } finally {
      setPushBusy(false);
    }
  }

  async function handleBuildBim() {
    if (!projectId) return;
    setBimBusy(true);
    setBimErr("");
    setBimMsg("");
    try {
      const res = await api.bimBuild3d(projectId, {
        disciplines: ["architectural", "structural", "mep"],
      });
      const fresh = await mepApi.getModel(projectId).catch(() => null);
      if (fresh?.model) {
        onMutateMechx?.(fresh.model, { pushUndo: false, persist: false, rev: fresh.rev });
      }
      await onSolve?.();
      const s = res?.summary || {};
      const countOf = (v) => {
        if (typeof v === "number" && Number.isFinite(v)) return v;
        if (v && typeof v === "object") {
          if (typeof v.total === "number" && Number.isFinite(v.total)) return v.total;
          if (typeof v.count === "number" && Number.isFinite(v.count)) return v.count;
          if (typeof v.elements === "number" && Number.isFinite(v.elements)) return v.elements;
          if (typeof v.edges === "number" && Number.isFinite(v.edges)) {
            return v.edges || (typeof v.nodes === "number" && Number.isFinite(v.nodes) ? v.nodes : 0);
          }
          if (typeof v.nodes === "number" && Number.isFinite(v.nodes)) return v.nodes;
        }
        return 0;
      };
      setBimMsg(
        tx("3D BIM built ({{arch}} arch, {{struct}} struct, {{mep}} MEP).", {
          arch: countOf(s.architectural),
          struct: countOf(s.structural),
          mep: countOf(s.mep),
        }),
      );
    } catch (e) {
      setBimErr(e.message);
    } finally {
      setBimBusy(false);
    }
  }

  const floors = mechx?.project?.floors || [];

  return (
    <aside className="mep-dock" aria-label={tx("MEP Inspector")}>
      <div
        className="mep-dock-strip"
        role="button"
        tabIndex={0}
        aria-label={collapsed ? tx("Expand MEP inspector") : tx("Collapse MEP inspector")}
        title={collapsed ? tx("Expand MEP inspector") : tx("Collapse MEP inspector")}
        onClick={() => setCollapsed((v) => !v)}
        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") setCollapsed((v) => !v); }}
      >
        <span style={{ fontWeight: 700, fontSize: 13 }}>{collapsed ? "◂" : "▸"}</span>
        <span style={{ writingMode: "vertical-rl", marginTop: 12, fontSize: 10, fontWeight: 700, letterSpacing: "0.08em" }}>
          {tx("MEP")}
        </span>
      </div>

      {!collapsed && (
        <div className="mep-dock-body">
          {/* Header & Primary Actions */}
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
            <strong style={{ fontSize: "var(--fs-m)" }}>{tx("MEP Inspector")}</strong>
            <div style={{ display: "flex", gap: 4 }}>
              {onOpenWorkspaceStage && (
                <button type="button" className="ot-btn ot-btn-sm" onClick={onOpenWorkspaceStage} title={tx("Open full MEP Engineering views (Riser, SLD, Issues)")}>
                  {tx("Views")}
                </button>
              )}
              <button type="button" className="ot-btn ot-btn-primary ot-btn-sm" disabled={busy} onClick={onSolve}>
                {busy ? "…" : tx("Solve")}
              </button>
            </div>
          </div>

          {/* Layer-Scoped Discipline Switcher */}
          <div className="mep-disc-tabs" role="tablist" aria-label={tx("MEP Discipline")}>
            {DISCIPLINES.map((d) => (
              <button
                key={d.id}
                type="button"
                role="tab"
                aria-selected={discipline === d.id}
                className="mep-disc-tab"
                data-active={discipline === d.id}
                onClick={() => setDiscipline(d.id)}
              >
                {tx(d.label)}
              </button>
            ))}
          </div>

          {/* Promoted ResultCards (scoped to active discipline) */}
          <div className="mep-result-grid">
            {discipline === "plumbing" && (
              <>
                <ResultCard
                  headline={summary.pump ? `${Number(summary.pump.motor_kw || 0).toFixed(2)} kW` : "—"}
                  label={
                    summary.pump
                      ? tx("Pump motor · {{q}} L/s @ {{h}} m", {
                          q: Number(summary.pump.flow_lps || 0).toFixed(1),
                          h: Number(summary.pump.head_m || 0).toFixed(1),
                        })
                      : tx("Supply pump duty")
                  }
                  verdict={summary.pump ? tx("SIZED") : water?.feed_strategy === "downfeed" ? tx("GRAVITY") : undefined}
                  tone="ok"
                />
                <ResultCard
                  headline={summary.minKpa != null ? `${summary.minKpa.toFixed(1)} kPa` : "—"}
                  label={tx("Worst residual (target {{t}} kPa)", { t: Math.round(summary.targetKpa) })}
                  verdict={summary.minKpa == null ? undefined : summary.minKpa >= summary.targetKpa ? tx("OK") : tx("LOW")}
                  tone={summary.minKpa == null ? "neutral" : summary.minKpa >= summary.targetKpa ? "ok" : "danger"}
                />
                <ResultCard
                  headline={summary.reserve ? `${Number(summary.reserve.days || 0).toFixed(2)} d` : "—"}
                  label={
                    summary.reserve
                      ? tx("Water reserve · {{l}} L", { l: Math.round(summary.reserve.stored_litres || 0).toLocaleString() })
                      : tx("Water reserve days")
                  }
                  verdict={
                    summary.reserve
                      ? Number(summary.reserve.days || 0) >= 1
                        ? tx("OK")
                        : tx("LOW")
                      : undefined
                  }
                  tone={!summary.reserve ? "neutral" : Number(summary.reserve.days || 0) >= 1 ? "ok" : "warn"}
                />
              </>
            )}

            {discipline === "fire" && (
              <>
                <ResultCard
                  headline={String(summary.fireHazard)}
                  label={tx("Fire hazard class (SNI)")}
                  verdict={fire?.sprinkler_head_drawn ? tx("ACTIVE") : tx("NONE")}
                  tone={fire?.sprinkler_head_drawn ? "ok" : "neutral"}
                />
                <ResultCard
                  headline={summary.firePump ? `${Number(summary.firePump.selected_motor_kw || 0).toFixed(1)} kW` : "—"}
                  label={
                    summary.firePump
                      ? tx("Fire pump · {{q}} L/s @ {{h}} m", {
                          q: Number(summary.firePump.rated_flow_lps || 0).toFixed(1),
                          h: Number(summary.firePump.rated_head_m || 0).toFixed(1),
                        })
                      : tx("Fire pump rating")
                  }
                  verdict={summary.firePump ? tx("RATED") : undefined}
                  tone="ok"
                />
                <ResultCard
                  headline={summary.fireReserveOk ? tx("Compliant") : tx("Check tank")}
                  label={tx("Fire tank reserve & standpipe")}
                  verdict={summary.fireReserveOk ? tx("OK") : tx("WARN")}
                  tone={summary.fireReserveOk ? "ok" : "warn"}
                />
              </>
            )}

            {discipline === "hvac" && (
              <>
                <ResultCard
                  headline={summary.maxStaticPa != null ? `${Math.round(summary.maxStaticPa)} Pa` : "—"}
                  label={tx("Fan static · {{kw}} kW motor", { kw: summary.totalFanKw.toFixed(2) })}
                  verdict={summary.maxStaticPa != null ? tx("SIZED") : undefined}
                  tone="ok"
                />
                <ResultCard
                  headline={`${Math.round(summary.airBal.supply_lps || 0)} / ${Math.round(summary.airBal.return_lps || 0)} L/s`}
                  label={tx("Supply / Return air balance")}
                  verdict={
                    (summary.airBal.supply_lps || 0) > 0
                      ? Math.abs((summary.airBal.supply_lps || 0) - (summary.airBal.return_lps || 0)) < 50
                        ? tx("BALANCED")
                        : tx("OFFSET")
                      : undefined
                  }
                  tone="ok"
                />
                <ResultCard
                  headline={summary.cool.total_kw ? `${Number(summary.cool.total_kw).toFixed(1)} kW` : "—"}
                  label={
                    summary.cool.total_pk
                      ? tx("Cooling load · {{pk}} PK", { pk: Number(summary.cool.total_pk).toFixed(1) })
                      : tx("Total cooling load")
                  }
                  verdict={summary.cool.total_kw ? tx("OK") : undefined}
                  tone="ok"
                />
              </>
            )}

            {discipline === "electrical" && (
              <>
                <ResultCard
                  headline={summary.demandKva > 0 ? `${summary.demandKva.toFixed(1)} kVA` : "—"}
                  label={tx("Main incomer {{a}} A", { a: Math.round(summary.maxIncomer) })}
                  verdict={summary.elecWarns === 0 ? tx("OK") : tx("{{n}} warn", { n: summary.elecWarns })}
                  tone={summary.elecWarns === 0 ? "ok" : "warn"}
                />
                <ResultCard
                  headline={summary.maxVd != null ? `${summary.maxVd.toFixed(2)}%` : "—"}
                  label={tx("Worst cumulative VD% (limit 5%)")}
                  verdict={summary.maxVd == null ? undefined : summary.maxVd <= 5 ? tx("OK") : tx("OVER")}
                  tone={summary.maxVd == null ? "neutral" : summary.maxVd <= 5 ? "ok" : "danger"}
                />
                <ResultCard
                  headline={summary.faultKa != null ? `${Number(summary.faultKa).toFixed(1)} kA` : "—"}
                  label={tx("Origin prospective fault level")}
                  verdict={summary.faultKa != null ? tx("PUIL") : undefined}
                  tone="accent"
                />
              </>
            )}
          </div>

          {/* HVAC Room Cards (1-click Auto-place diffusers) */}
          {discipline === "hvac" && rooms.length > 0 && (
            <DisclosureSection title={tx("HVAC Rooms ({{n}})", { n: rooms.length })} defaultOpen>
              {autoPlaceErr && <div className="mep-badge mep-badge-danger">{autoPlaceErr}</div>}
              {rooms.map((rm) => {
                const rSolve = hvacRoomResults[rm.id];
                const placing = autoPlaceBusyId === rm.id;
                return (
                  <div
                    key={rm.id}
                    className="mep-result-card"
                    style={{ flexDirection: "column", alignItems: "stretch", gap: 6 }}
                  >
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                      <span style={{ fontWeight: 700, fontSize: "var(--fs-s)" }}>{rm.name || rm.id}</span>
                      <span className="mep-badge">
                        {rSolve?.airflow_lps ? `${Math.round(rSolve.airflow_lps)} L/s` : tx(rm.roomType || "office")}
                      </span>
                    </div>
                    <button
                      type="button"
                      className="ot-btn ot-btn-sm"
                      disabled={busy || !!autoPlaceBusyId}
                      onClick={() => handleAutoPlace(rm.id)}
                    >
                      {placing ? tx("Placing…") : tx("Auto-place diffusers")}
                    </button>
                  </div>
                );
              })}
            </DisclosureSection>
          )}

          {/* Selected Element Inspector */}
          {(selectedNode || selectedEdge || selectedRoom || selectedGrid) && (
            <DisclosureSection
              title={
                selectedNode
                  ? tx("Node {{id}}", { id: selectedNode.id })
                  : selectedEdge
                  ? tx("Segment {{id}}", { id: selectedEdge.id })
                  : selectedRoom
                  ? tx("Room {{id}}", { id: selectedRoom.id })
                  : tx("Grid {{label}}", { label: selectedGrid.label })
              }
              defaultOpen
              badge={
                <button type="button" className="ot-btn ot-btn-sm ot-btn-ghost" onClick={onClearSelection} aria-label={tx("Clear selection")}>
                  ×
                </button>
              }
            >
              {selectedNode && (
                <>
                  <div className="mep-field-row">
                    <div className="mep-field">
                      <label>{tx("Floor")}</label>
                      <select
                        className="mep-select mep-select-sm"
                        value={selectedNode.floor ?? 0}
                        onChange={(e) => updateNode({ floor: Number(e.target.value) })}
                      >
                        {(floors.length ? floors : [{ name: "L1" }]).map((f, idx) => (
                          <option key={idx} value={idx}>{f.name || `L${idx + 1}`}</option>
                        ))}
                      </select>
                    </div>
                    <div className="mep-field">
                      <label>{tx("Z offset (m)")}</label>
                      <input
                        type="number"
                        step="0.05"
                        className="mep-input mep-input-sm mep-mono"
                        value={selectedNode.z_offset_m ?? 0}
                        onChange={(e) => updateNode({ z_offset_m: Number(e.target.value) || 0 })}
                      />
                    </div>
                  </div>
                  <div className="mep-field-row">
                    <div className="mep-field">
                      <label>{tx("Component")}</label>
                      <select
                        className="mep-select mep-select-sm"
                        value={selectedNode.component || ""}
                        onChange={(e) => {
                          const v = e.target.value || undefined;
                          updateNode({ component: v, fixture: v ? undefined : selectedNode.fixture });
                        }}
                      >
                        <option value="">{tx("— none —")}</option>
                        {NODE_COMPONENTS.map((c) => (
                          <option key={c.id} value={c.id}>{tx(c.label)}</option>
                        ))}
                      </select>
                    </div>
                    <div className="mep-field">
                      <label>{tx("Fixture")}</label>
                      <select
                        className="mep-select mep-select-sm"
                        value={selectedNode.fixture || ""}
                        onChange={(e) => {
                          const v = e.target.value || undefined;
                          updateNode({ fixture: v, component: v ? undefined : selectedNode.component });
                        }}
                      >
                        <option value="">{tx("— none —")}</option>
                        {PLUMBING_FIXTURES.map((f) => (
                          <option key={f.id} value={f.id}>{tx(f.label)}</option>
                        ))}
                      </select>
                    </div>
                  </div>
                  <div className="mep-field-row">
                    <div className="mep-field">
                      <label>{tx("Tank (L)")}</label>
                      <input
                        type="number"
                        step="100"
                        className="mep-input mep-input-sm mep-mono"
                        value={selectedNode.tank_l ?? ""}
                        onChange={(e) => updateNode({ tank_l: e.target.value === "" ? undefined : Number(e.target.value) })}
                      />
                    </div>
                    <div className="mep-field">
                      <label>{tx("Elec (W)")}</label>
                      <input
                        type="number"
                        step="50"
                        className="mep-input mep-input-sm mep-mono"
                        value={selectedNode.elec_w ?? ""}
                        onChange={(e) => updateNode({ elec_w: e.target.value === "" ? undefined : Number(e.target.value) })}
                      />
                    </div>
                  </div>
                  {water?.delivered_kpa?.[selectedNode.id] != null && (
                    <div className="mep-kv">
                      <span className="mep-kv-label">{tx("Solved residual")}</span>
                      <span className="mep-kv-val">{`${Number(water.delivered_kpa[selectedNode.id]).toFixed(1)} kPa`}</span>
                    </div>
                  )}
                </>
              )}

              {selectedEdge && (
                <>
                  <div className="mep-field-row">
                    <div className="mep-field">
                      <label>{tx("Service")}</label>
                      <select
                        className="mep-select mep-select-sm"
                        value={selectedEdge.service}
                        onChange={(e) => updateEdge({ service: e.target.value })}
                      >
                        {MEP_SERVICES.map((s) => (
                          <option key={s.id} value={s.id}>{tx(s.label)}</option>
                        ))}
                      </select>
                    </div>
                    <div className="mep-field">
                      <label>{tx("Size override (mm)")}</label>
                      <input
                        type="number"
                        step="1"
                        className="mep-input mep-input-sm mep-mono"
                        value={selectedEdge.size_override_mm ?? ""}
                        onChange={(e) =>
                          updateEdge({ size_override_mm: e.target.value === "" ? undefined : Number(e.target.value) })
                        }
                      />
                    </div>
                  </div>
                  <div className="mep-field">
                    <label>{tx("Product / material")}</label>
                    <select
                      className="mep-select mep-select-sm"
                      value={selectedEdge.pipe_product || selectedEdge.duct_product || ""}
                      onChange={(e) => {
                        const isAir = ["duct", "returnAir", "exhaust"].includes(selectedEdge.service);
                        const v = e.target.value || undefined;
                        updateEdge(isAir ? { duct_product: v, pipe_product: undefined } : { pipe_product: v, duct_product: undefined });
                      }}
                    >
                      {(["duct", "returnAir", "exhaust"].includes(selectedEdge.service) ? DUCT_PRODUCTS : PIPE_PRODUCTS).map((p) => (
                        <option key={p.id} value={p.id}>{tx(p.label)}</option>
                      ))}
                    </select>
                  </div>
                  {solve?.sizing?.[selectedEdge.id] && (
                    <>
                      <div className="mep-kv">
                        <span className="mep-kv-label">{tx("Solved size")}</span>
                        <span className="mep-kv-val">
                          {solve.sizing[selectedEdge.id].width_mm
                            ? `${Math.round(solve.sizing[selectedEdge.id].width_mm)}×${Math.round(solve.sizing[selectedEdge.id].height_mm)} mm`
                            : `DN${Math.round(solve.sizing[selectedEdge.id].diameter_mm || 0)}`}
                        </span>
                      </div>
                      <div className="mep-kv">
                        <span className="mep-kv-label">{tx("Flow / Velocity")}</span>
                        <span className="mep-kv-val">
                          {`${Number(solve.sizing[selectedEdge.id].flow_lps || 0).toFixed(2)} L/s · ${Number(solve.sizing[selectedEdge.id].velocity_mps || 0).toFixed(2)} m/s`}
                        </span>
                      </div>
                    </>
                  )}
                </>
              )}

              {selectedRoom && (
                <>
                  <div className="mep-field">
                    <label>{tx("Room name")}</label>
                    <input
                      type="text"
                      className="mep-input mep-input-sm"
                      value={selectedRoom.name || ""}
                      onChange={(e) => updateRoom({ name: e.target.value })}
                    />
                  </div>
                  <div className="mep-field-row">
                    <div className="mep-field">
                      <label>{tx("Room type")}</label>
                      <select
                        className="mep-select mep-select-sm"
                        value={selectedRoom.roomType || "office"}
                        onChange={(e) => updateRoom({ roomType: e.target.value })}
                      >
                        {ROOM_TYPES.map((rt) => (
                          <option key={rt.id} value={rt.id}>{tx(rt.label)}</option>
                        ))}
                      </select>
                    </div>
                    <div className="mep-field">
                      <label>{tx("Ceiling (m)")}</label>
                      <input
                        type="number"
                        step="0.1"
                        className="mep-input mep-input-sm mep-mono"
                        value={selectedRoom.ceiling_m ?? 3.0}
                        onChange={(e) => updateRoom({ ceiling_m: Number(e.target.value) || 3.0 })}
                      />
                    </div>
                  </div>
                  {autoPlaceErr && <div className="mep-badge mep-badge-danger">{autoPlaceErr}</div>}
                  <button
                    type="button"
                    className="ot-btn ot-btn-primary ot-btn-sm"
                    disabled={busy || !!autoPlaceBusyId}
                    onClick={() => handleAutoPlace(selectedRoom.id)}
                  >
                    {autoPlaceBusyId === selectedRoom.id ? tx("Placing…") : tx("Auto-place diffusers")}
                  </button>
                </>
              )}

              {selectedGrid && (
                <>
                  <div className="mep-kv">
                    <span className="mep-kv-label">{tx("Axis")}</span>
                    <span className="mep-kv-val">{selectedGrid.axis === "col" ? tx("Column") : tx("Row")}</span>
                  </div>
                  <div className="mep-kv">
                    <span className="mep-kv-label">{tx("Position (px)")}</span>
                    <span className="mep-kv-val">{Math.round(selectedGrid.pos || 0)}</span>
                  </div>
                </>
              )}

              <button type="button" className="ot-btn ot-btn-sm ot-btn-danger" onClick={onDeleteSelection}>
                {tx("Delete selected")}
              </button>
            </DisclosureSection>
          )}

          {/* Layer-Scoped Service Visibility & Heatmap */}
          <DisclosureSection title={tx("Services & overlays")} defaultOpen>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
              {MEP_SERVICES.filter((s) => discipline === "electrical" || s.discipline === discipline).map((s) => {
                const off = hiddenServices?.has(s.id);
                return (
                  <button
                    key={s.id}
                    type="button"
                    className="mep-canvas-tool"
                    style={{ opacity: off ? 0.45 : 1 }}
                    onClick={() => onToggleService?.(s.id)}
                  >
                    <span
                      style={{
                        width: 8,
                        height: 8,
                        borderRadius: "50%",
                        display: "inline-block",
                        border: `2px solid ${s.color}`,
                      }}
                    />
                    {s.code}
                  </button>
                );
              })}
            </div>
            <label style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 4, cursor: "pointer" }}>
              <input type="checkbox" checked={!!heatmapOn} onChange={() => onToggleHeatmap?.()} />
              <span>{tx("Live pressure heatmap overlay")}</span>
            </label>
          </DisclosureSection>

          {/* Discipline Detail Section */}
          <DisclosureSection title={tx("Solved engineering details")}>
            <div className="mep-kv">
              <span className="mep-kv-label">{tx("Nodes / Edges / Rooms")}</span>
              <span className="mep-kv-val">{`${nodes.length} / ${edges.length} / ${rooms.length}`}</span>
            </div>
            <div className="mep-kv">
              <span className="mep-kv-label">{tx("Feed strategy")}</span>
              <span className="mep-kv-val">{mechx?.settings?.upfeed ? tx("Upfeed") : tx("Downfeed")}</span>
            </div>
            <div className="mep-kv">
              <span className="mep-kv-label">{tx("BOM line items")}</span>
              <span className="mep-kv-val">{(solve?.bom_rows || []).length}</span>
            </div>
          </DisclosureSection>

          {/* Actions: Seed, Build 3D BIM & Push BOM */}
          <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: "auto", paddingTop: 8 }}>
            {(pushErr || bimErr) && <div className="mep-badge mep-badge-danger">{pushErr || bimErr}</div>}
            {bimMsg && !bimErr && <div className="mep-badge mep-badge-ok">{bimMsg}</div>}
            <div style={{ display: "flex", gap: 6 }}>
              <button type="button" className="ot-btn ot-btn-sm" style={{ flex: 1 }} disabled={busy || bimBusy} onClick={onSeedFromTakeoff}>
                {tx("Seed from Takeoff")}
              </button>
              <button
                type="button"
                className="ot-btn ot-btn-sm"
                style={{ flex: 1 }}
                disabled={busy || bimBusy}
                onClick={handleBuildBim}
                title={tx("Build 3D BIM model (Architectural, Structural & MEP)")}
              >
                {bimBusy ? tx("Building…") : tx("Build 3D BIM")}
              </button>
            </div>
            <button type="button" className="ot-btn ot-btn-primary ot-btn-sm" disabled={pushBusy || bimBusy} onClick={openPushPreview}>
              {pushBusy ? tx("Preparing BOM…") : tx("Push BOM to Estimate")}
            </button>
          </div>
        </div>
      )}

      {/* Push BOM to Estimate Preview + Commit Modal */}
      {pushModal && (
        <div className="mep-modal-backdrop" role="dialog" aria-modal="true" aria-label={tx("Push MEP BOM to Estimate")}>
          <div className="mep-modal">
            <div className="mep-card-title">
              <span>{pushModal.propose ? tx("BOM pushed to Estimate") : tx("Preview: Push BOM to Estimate")}</span>
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <select
                  className="mep-select mep-select-sm"
                  style={{ width: 84 }}
                  value={pushCurrency}
                  onChange={(e) => setPushCurrency(e.target.value)}
                  aria-label={tx("Display currency")}
                >
                  <option value="IDR">{tx("IDR")}</option>
                  <option value="USD">USD</option>
                </select>
                <button type="button" className="ot-btn ot-btn-sm" onClick={() => setPushModal(null)}>
                  {tx("Close")}
                </button>
              </div>
            </div>

            <div className="mep-grid-3">
              <ResultCard headline={String((pushModal.added || []).length)} label={tx("New lines")} tone="ok" />
              <ResultCard headline={String((pushModal.updated || []).length + (pushModal.patched || []).length)} label={tx("Updated / patched")} tone="warn" />
              <ResultCard headline={String((pushModal.unchanged || []).length)} label={tx("Unchanged")} tone="neutral" />
            </div>

            <div style={{ maxHeight: 300, overflowY: "auto", border: "1px solid var(--ink-faint)", borderRadius: "var(--r-1)" }}>
              <table className="mep-table">
                <thead>
                  <tr>
                    <th>{tx("CSI")}</th>
                    <th>{tx("Item")}</th>
                    <th>{tx("Qty")}</th>
                    <th>{tx("Unit")}</th>
                    <th>{tx("Est. Rate ({{curr}})", { curr: pushCurrency })}</th>
                  </tr>
                </thead>
                <tbody>
                  {(pushModal.rows || []).slice(0, 80).map((r, idx) => {
                    const priceKey = r.price_key;
                    const rawPrice = mechx?.settings?.priceList?.[priceKey];
                    return (
                      <tr key={`${priceKey}-${idx}`}>
                        <td className="mep-mono">{r.csi_code}</td>
                        <td>{r.item}</td>
                        <td className="mep-mono">{Number(r.qty || 0).toFixed(2)}</td>
                        <td>{r.unit}</td>
                        <td className="mep-mono">{rawPrice != null ? formatMepMoney(rawPrice, pushCurrency) : "—"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {pushErr && <div className="mep-badge mep-badge-danger">{pushErr}</div>}

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="ot-btn ot-btn-sm" onClick={() => setPushModal(null)}>
                {pushModal.propose ? tx("Done") : tx("Cancel")}
              </button>
              {!pushModal.propose && (
                <button type="button" className="ot-btn ot-btn-primary ot-btn-sm" disabled={pushBusy} onClick={commitPush}>
                  {pushBusy ? tx("Pushing…") : tx("Confirm & Push {{n}} rows", { n: pushModal.proposed_count ?? (pushModal.rows || []).length })}
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </aside>
  );
}
