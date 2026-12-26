// Dedicated Structural Discipline Workspace Stage — per-sheet structural & rebar BOQ summary,
// schedule overview, direct scan/re-measure triggers, and 1-click Push to Estimate & Sync Takeoff.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { api } from "../../api.js";
import { Icon } from "../../brand/icons.jsx";
import { toast } from "../../lib/toast.js";
import { tx } from "../../i18n/index.js";

const SUBTABS = [
  { id: "by_sheet", label: "By Sheet" },
  { id: "by_member", label: "By Member / Schedule" },
];

const MEMBER_FILTERS = [
  { id: "all", label: "All" },
  { id: "column", label: "Columns" },
  { id: "beam", label: "Beams" },
  { id: "tie_beam", label: "Tie Beams" },
  { id: "footing", label: "Footings" },
  { id: "slab", label: "Slabs" },
];

const TYPE_LABEL = {
  column: "Column",
  beam: "Beam",
  tie_beam: "Tie Beam",
  footing: "Footing",
  slab: "Slab",
};

const fmt = (n, digits = 2) => {
  const v = Number(n || 0);
  if (!Number.isFinite(v)) return "0";
  return v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
};

export default function StructuralStage({ id, canEdit = true, onGo, onEstimateUpdated }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [subtab, setSubtab] = useState("by_sheet");
  const [memberFilter, setMemberFilter] = useState("all");
  const [showZero, setShowZero] = useState(false);
  const [expanded, setExpanded] = useState({});

  const load = useCallback(async () => {
    setErr("");
    try {
      const res = await api.rebarDetails(id);
      setData(res);
      const sheets = res?.sheets_summary || [];
      setExpanded((prev) => {
        if (Object.keys(prev).length > 0) return prev;
        const next = {};
        sheets.slice(0, 3).forEach((s) => {
          next[s.sheet_id] = true;
        });
        return next;
      });
    } catch (e) {
      setErr(e?.message || tx("Could not load structural summary."));
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => {
    setLoading(true);
    setExpanded({});
    load();
  }, [load]);

  async function runScanSet() {
    setBusy("scan");
    setErr("");
    try {
      const res = await api.extractRebarDetails(id);
      setData(res);
      const added = res?.extracted?.added ?? res?.members?.length ?? 0;
      const measured = res?.auto_count?.measured_members ?? res?.totals?.sheet_count ?? 0;
      toast(tx("Scanned structural set ({{members}} members, {{sheets}} sheets).", { members: added, sheets: measured }), { tone: "positive" });
      await load();
    } catch (e) {
      setErr(e?.message || tx("Structural set scan failed."));
    } finally {
      setBusy("");
    }
  }

  async function runRemeasure() {
    setBusy("remeasure");
    setErr("");
    try {
      const res = await api.autoCountRebarTags(id);
      setData(res);
      toast(tx("Re-measured structural plans across {{sheets}} sheets.", { sheets: res?.totals?.sheet_count ?? 0 }), { tone: "positive" });
      await load();
    } catch (e) {
      setErr(e?.message || tx("Could not re-measure plans."));
    } finally {
      setBusy("");
    }
  }

  async function runPushEstimate() {
    setBusy("push");
    setErr("");
    try {
      const res = await api.pushRebarToEstimate(id);
      setData(res);
      const lines = res?.estimate_push?.lines_written ?? 0;
      toast(tx("Pushed {{lines}} structural lines to Estimate & synced Takeoff.", { lines }), { tone: "positive" });
      await onEstimateUpdated?.();
    } catch (e) {
      setErr(e?.message || tx("Could not push structural quantities to Estimate."));
    } finally {
      setBusy("");
    }
  }

  async function runExportBoq() {
    setBusy("export");
    setErr("");
    try {
      await api.exportBoq(id);
      toast(tx("Exported BOQ workbook."), { tone: "positive" });
    } catch (e) {
      setErr(e?.message || tx("BOQ export failed."));
    } finally {
      setBusy("");
    }
  }

  const totals = data?.totals || {};
  const sheets = data?.sheets_summary || [];
  const members = data?.members || [];
  const barSummary = data?.totals?.by_diameter || data?.diameter_summary || [];

  const unmeasuredMembers = useMemo(
    () => members.filter((m) => Number(m.measured_qty || 0) <= 0),
    [members],
  );

  const filteredMembers = useMemo(() => {
    const base = showZero ? members : members.filter((m) => Number(m.measured_qty || 0) > 0);
    if (memberFilter === "all") return base;
    return base.filter((m) => m.type === memberFilter);
  }, [members, memberFilter, showZero]);

  const allExpanded = sheets.length > 0 && sheets.every((s) => expanded[s.sheet_id]);
  function toggleAllSheets() {
    if (allExpanded) {
      setExpanded({});
    } else {
      const next = {};
      sheets.forEach((s) => { next[s.sheet_id] = true; });
      setExpanded(next);
    }
  }

  return (
    <div className="disc-stage" data-testid="structural-stage">
      <div className="disc-head">
        <div>
          <h2 className="disc-title">{tx("Structural Summary")}</h2>
          <p className="disc-sub">
            {tx("Per-sheet concrete, formwork, and reinforcement quantities with story-level overlaps, hooks, and waste.")}
          </p>
        </div>
        <div className="disc-actions">
          <button
            type="button"
            className="ot-btn"
            disabled={!canEdit || !!busy}
            onClick={runScanSet}
            title={tx("Scan structural detail/schedule sheets and auto-measure plans")}
          >
            <Icon name="search" size={14} />
            {busy === "scan" ? tx("Scanning…") : tx("Scan Structural Set")}
          </button>
          <button
            type="button"
            className="ot-btn"
            disabled={!canEdit || !!busy || members.length === 0}
            onClick={runRemeasure}
            title={tx("Re-count and re-measure plan sheets using current schedule members")}
          >
            <Icon name="refresh" size={14} />
            {busy === "remeasure" ? tx("Re-measuring…") : tx("Re-measure Plans")}
          </button>
          <button
            type="button"
            className="ot-btn ot-btn-primary"
            disabled={!canEdit || !!busy || members.length === 0}
            onClick={runPushEstimate}
            title={tx("Sync Takeoff Canvas conditions and write Concrete, Formwork & Rebar lines to Estimate")}
          >
            <Icon name="check" size={14} />
            {busy === "push" ? tx("Pushing…") : tx("Push to Estimate & Sync Takeoff")}
          </button>
          <button
            type="button"
            className="ot-btn"
            disabled={!!busy}
            onClick={runExportBoq}
            title={tx("Download Excel Bill of Quantities")}
          >
            <Icon name="download" size={14} />
            {busy === "export" ? tx("Exporting…") : tx("Export BOQ (Excel)")}
          </button>
        </div>
      </div>

      {err && (
        <div className="disc-error" role="alert">
          <span>{err}</span>
        </div>
      )}

      <div className="disc-kpi-grid">
        <div className="disc-kpi">
          <span className="disc-kpi-label">{tx("Sheets Measured")}</span>
          <span className="disc-kpi-val">{totals.sheet_count ?? sheets.length}</span>
        </div>
        <div className="disc-kpi">
          <span className="disc-kpi-label">{tx("Members")}</span>
          <span className="disc-kpi-val">{totals.member_count ?? members.length}</span>
        </div>
        <div className="disc-kpi">
          <span className="disc-kpi-label">{tx("Concrete")}</span>
          <span className="disc-kpi-val">{fmt(totals.concrete_m3, 2)} m³</span>
        </div>
        <div className="disc-kpi">
          <span className="disc-kpi-label">{tx("Formwork")}</span>
          <span className="disc-kpi-val">{fmt(totals.formwork_m2, 2)} m²</span>
        </div>
        <div className="disc-kpi">
          <span className="disc-kpi-label">{tx("Overlaps & Hooks")}</span>
          <span className="disc-kpi-val">{fmt(totals.overlap_kg, 1)} kg</span>
        </div>
        <div className="disc-kpi disc-kpi-accent">
          <span className="disc-kpi-label">{tx("Total Rebar")}</span>
          <span className="disc-kpi-val">
            {fmt(totals.rebar_kg, 1)} kg <small>{`(${fmt(totals.rebar_ton, 2)} t)`}</small>
          </span>
        </div>
      </div>

      {barSummary.length > 0 && (
        <div className="disc-bar-strip" aria-label={tx("Bar diameter summary")}>
          <span className="disc-bar-title">{tx("By Bar Diameter")}:</span>
          {barSummary.map((b) => (
            <span key={b.label || b.dia_mm} className="disc-bar-pill">
              <strong>{b.label || `D${b.dia_mm}`}</strong>
              <span>{fmt(b.total_kg, 1)} kg</span>
              {b.estimated_stock_bars > 0 && (
                <small>{tx("{{bars}} bars", { bars: fmt(b.estimated_stock_bars, 1) })}</small>
              )}
            </span>
          ))}
        </div>
      )}

      <div className="disc-toolbar">
        <div className="disc-subtabs" role="tablist" aria-label={tx("Structural views")}>
          {SUBTABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={subtab === t.id}
              className="disc-subtab"
              data-active={subtab === t.id}
              onClick={() => setSubtab(t.id)}
            >
              {tx(t.label)}
              {t.id === "by_sheet" && <span className="disc-count">{sheets.length}</span>}
              {t.id === "by_member" && <span className="disc-count">{members.length}</span>}
            </button>
          ))}
        </div>
        <div className="disc-toolbar-right">
          <label className="disc-toggle">
            <input
              type="checkbox"
              checked={showZero}
              onChange={(e) => setShowZero(e.target.checked)}
            />
            <span>{tx("Show schedule & 0-item sheets")}</span>
          </label>
          {subtab === "by_sheet" && sheets.length > 0 && (
            <button type="button" className="ot-btn ot-btn-sm ot-btn-ghost" onClick={toggleAllSheets}>
              {allExpanded ? tx("Collapse all") : tx("Expand all")}
            </button>
          )}
          {onGo && (
            <button type="button" className="ot-btn ot-btn-sm ot-btn-ghost" onClick={() => onGo("estimate")}>
              {tx("Open Estimate")}
              <Icon name="arrowRight" size={13} />
            </button>
          )}
        </div>
      </div>

      {loading ? (
        <div className="disc-empty">
          <div className="skeleton" style={{ height: 64, width: "100%" }} />
          <div className="skeleton" style={{ height: 64, width: "100%", marginTop: 10 }} />
        </div>
      ) : subtab === "by_sheet" ? (
        <div className="disc-sheet-list">
          {sheets.length === 0 ? (
            <div className="disc-empty-card">
              <p className="disc-empty-title">{tx("No structural quantities measured per sheet yet.")}</p>
              <p className="disc-empty-desc">
                {tx("Run Scan Structural Set to extract column, beam, tie beam, footing, and slab schedules and measure each plan sheet automatically.")}
              </p>
              {canEdit && (
                <button type="button" className="ot-btn ot-btn-primary" disabled={!!busy} onClick={runScanSet}>
                  <Icon name="search" size={14} />
                  {busy === "scan" ? tx("Scanning…") : tx("Scan Structural Set")}
                </button>
              )}
            </div>
          ) : (
            sheets.map((sh) => {
              const isOpen = !!expanded[sh.sheet_id];
              return (
                <section key={sh.sheet_id} className="disc-card">
                  <div className="disc-card-head">
                    <button
                      type="button"
                      className="disc-card-toggle"
                      aria-expanded={isOpen}
                      onClick={() => setExpanded((prev) => ({ ...prev, [sh.sheet_id]: !prev[sh.sheet_id] }))}
                    >
                      <span className="disc-chevron" aria-hidden="true">{isOpen ? "▾" : "▸"}</span>
                      <span className="disc-sheet-code">{sh.sheet_no || sh.sheet_id}</span>
                      {sh.sheet_title && <span className="disc-sheet-title">{sh.sheet_title}</span>}
                      {sh.floor_name && <span className="disc-pill">{sh.floor_name}</span>}
                    </button>
                    <div className="disc-card-meta">
                      <span>{tx("{{n}} members", { n: sh.member_count })}</span>
                      <span>{fmt(sh.concrete_m3, 2)} m³</span>
                      <span>{fmt(sh.formwork_m2, 1)} m²</span>
                      <strong>{fmt(sh.rebar_kg, 1)} kg</strong>
                      <Link
                        className="ot-btn ot-btn-sm"
                        to={`/projects/${encodeURIComponent(id)}/canvas?sheet=${encodeURIComponent(sh.sheet_id)}`}
                      >
                        {tx("Open on canvas")}
                      </Link>
                    </div>
                  </div>
                  {isOpen && (
                    <div className="disc-table-wrap">
                      <table className="disc-table">
                        <thead>
                          <tr>
                            <th>{tx("Code")}</th>
                            <th>{tx("Category")}</th>
                            <th>{tx("Name / Spec")}</th>
                            <th className="num">{tx("Measured")}</th>
                            <th className="num">{tx("Concrete (m³)")}</th>
                            <th className="num">{tx("Formwork (m²)")}</th>
                            <th className="num">{tx("Overlaps (kg)")}</th>
                            <th className="num">{tx("Total Rebar (kg)")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(sh.items || []).map((it, idx) => (
                            <tr key={`${sh.sheet_id}-${it.code}-${idx}`}>
                              <td className="mono">{it.code}</td>
                              <td><span className="disc-type-tag">{tx(TYPE_LABEL[it.type] || it.type)}</span></td>
                              <td>
                                <div className="disc-cell-main">{it.name}</div>
                                {it.spec_summary && <div className="disc-cell-sub">{it.spec_summary}</div>}
                              </td>
                              <td className="num mono">
                                {fmt(it.qty, 2)} {it.basis_unit}
                                {it.count > 0 && it.basis_unit !== "ea" && (
                                  <span className="disc-cell-sub"> ({it.count} {tx("pcs")})</span>
                                )}
                              </td>
                              <td className="num mono">{fmt(it.concrete_m3, 2)}</td>
                              <td className="num mono">{fmt(it.formwork_m2, 2)}</td>
                              <td className="num mono">{fmt(it.overlap_kg, 1)}</td>
                              <td className="num mono strong">{fmt(it.rebar_kg, 1)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </section>
              );
            })
          )}

          {showZero && unmeasuredMembers.length > 0 && (
            <section className="disc-card disc-card-muted">
              <div className="disc-card-head">
                <div className="disc-card-toggle" style={{ cursor: "default" }}>
                  <span className="disc-sheet-code">{tx("Schedule-only / 0 measured")}</span>
                  <span className="disc-sheet-title">
                    {tx("{{n}} schedule members not yet matched on plan sheets", { n: unmeasuredMembers.length })}
                  </span>
                </div>
              </div>
              <div className="disc-table-wrap">
                <table className="disc-table">
                  <thead>
                    <tr>
                      <th>{tx("Code")}</th>
                      <th>{tx("Category")}</th>
                      <th>{tx("Name / Spec")}</th>
                      <th className="num">{tx("Unit Rebar")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {unmeasuredMembers.map((m) => (
                      <tr key={m.id || m.code}>
                        <td className="mono">{m.code}</td>
                        <td><span className="disc-type-tag">{tx(TYPE_LABEL[m.type] || m.type)}</span></td>
                        <td>
                          <div className="disc-cell-main">{m.name}</div>
                          {m.spec_summary && <div className="disc-cell-sub">{m.spec_summary}</div>}
                        </td>
                        <td className="num mono">
                          {fmt(m.metrics?.rebar_unit_kg, 2)} kg/{m.metrics?.basis_unit || "m"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </div>
      ) : (
        <div className="disc-member-view">
          <div className="disc-filter-pills">
            {MEMBER_FILTERS.map((f) => (
              <button
                key={f.id}
                type="button"
                className={`disc-filter-pill${memberFilter === f.id ? " is-active" : ""}`}
                onClick={() => setMemberFilter(f.id)}
              >
                {tx(f.label)}
              </button>
            ))}
          </div>
          {filteredMembers.length === 0 ? (
            <div className="disc-empty-card">
              <p className="disc-empty-title">{tx("No matching structural members.")}</p>
            </div>
          ) : (
            <div className="disc-card">
              <div className="disc-table-wrap">
                <table className="disc-table">
                  <thead>
                    <tr>
                      <th>{tx("Code")}</th>
                      <th>{tx("Category")}</th>
                      <th>{tx("Name / Reinforcement")}</th>
                      <th className="num">{tx("Measured")}</th>
                      <th className="num">{tx("Concrete (m³)")}</th>
                      <th className="num">{tx("Formwork (m²)")}</th>
                      <th className="num">{tx("Overlaps (kg)")}</th>
                      <th className="num">{tx("Total Rebar (kg)")}</th>
                      <th>{tx("Sheets")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredMembers.map((m) => {
                      const sbList = Object.values(m.sheet_breakdown || {});
                      return (
                        <tr key={m.id || m.code}>
                          <td className="mono">{m.code}</td>
                          <td><span className="disc-type-tag">{tx(TYPE_LABEL[m.type] || m.type)}</span></td>
                          <td>
                            <div className="disc-cell-main">{m.name}</div>
                            {m.spec_summary && <div className="disc-cell-sub">{m.spec_summary}</div>}
                          </td>
                          <td className="num mono">
                            {fmt(m.measured_qty, 2)} {m.metrics?.basis_unit || "m"}
                          </td>
                          <td className="num mono">{fmt(m.total_concrete_m3, 2)}</td>
                          <td className="num mono">{fmt(m.total_formwork_m2, 2)}</td>
                          <td className="num mono">{fmt(m.total_overlap_kg, 1)}</td>
                          <td className="num mono strong">{fmt(m.total_rebar_kg, 1)}</td>
                          <td>
                            <div className="disc-sheet-chips">
                              {sbList.length === 0 ? (
                                <span className="disc-cell-sub">—</span>
                              ) : (
                                sbList.map((sb) => (
                                  <Link
                                    key={sb.sheet_id}
                                    className="disc-sheet-chip"
                                    to={`/projects/${encodeURIComponent(id)}/canvas?sheet=${encodeURIComponent(sb.sheet_id)}`}
                                  >
                                    {sb.sheet_no || sb.sheet_id}
                                  </Link>
                                ))
                              )}
                            </div>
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
      )}
    </div>
  );
}
