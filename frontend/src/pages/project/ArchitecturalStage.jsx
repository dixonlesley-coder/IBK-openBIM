// Dedicated Architectural Discipline Workspace Stage — per-sheet architectural takeoff summary,
// AI Detail Finishes materials & room assignments, by-trade breakdown, and 1-click Estimate push.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { api } from "../../api.js";
import { Icon } from "../../brand/icons.jsx";
import { toast } from "../../lib/toast.js";
import { tx } from "../../i18n/index.js";

const SUBTABS = [
  { id: "by_sheet", label: "By Sheet" },
  { id: "detail_finishes", label: "Detail Finishes & Materials" },
  { id: "by_trade", label: "By Trade" },
];

const SOURCE_LABEL = {
  detail_finishes: "Detail Finishes",
  ai_takeoff: "AI Takeoff",
  canvas: "Canvas",
};

const fmt = (n, digits = 2) => {
  const v = Number(n || 0);
  if (!Number.isFinite(v)) return "0";
  return v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
};

export default function ArchitecturalStage({ id, canEdit = true, onGo, onEstimateUpdated }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [subtab, setSubtab] = useState("by_sheet");
  const [showZero, setShowZero] = useState(false);
  const [expanded, setExpanded] = useState({});

  const load = useCallback(async () => {
    setErr("");
    try {
      const res = await api.architecturalSummary(id);
      setData(res);
      const sheets = res?.sheets || [];
      setExpanded((prev) => {
        if (Object.keys(prev).length > 0) return prev;
        const next = {};
        sheets.slice(0, 3).forEach((s) => {
          next[s.sheet_id] = true;
        });
        return next;
      });
    } catch (e) {
      setErr(e?.message || tx("Could not load architectural summary."));
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => {
    setLoading(true);
    setExpanded({});
    load();
  }, [load]);

  async function runScanDetailFinishes() {
    setBusy("scan");
    setErr("");
    try {
      const res = await api.extractDetailFinishes(id, {});
      const mats = res?.materials?.length ?? res?.detail_finishes?.materials?.length ?? 0;
      toast(tx("Scanned detail finishes ({{count}} materials found).", { count: mats }), { tone: "positive" });
      await load();
    } catch (e) {
      setErr(e?.message || tx("Detail finishes scan failed."));
    } finally {
      setBusy("");
    }
  }

  async function runApplyFinishes() {
    setBusy("apply");
    setErr("");
    try {
      await api.applyDetailFinishes(id, { rebuild_bim: true, sync_takeoffs: true });
      toast(tx("Applied detail finishes to 3D BIM & Takeoff."), { tone: "positive" });
      await load();
      await onEstimateUpdated?.();
    } catch (e) {
      setErr(e?.message || tx("Could not apply detail finishes."));
    } finally {
      setBusy("");
    }
  }

  async function runPushEstimate() {
    setBusy("push");
    setErr("");
    try {
      const res = await api.pushArchitecturalToEstimate(id);
      setData(res);
      const lines = res?.estimate_push?.lines_written ?? 0;
      toast(tx("Pushed {{lines}} architectural lines to Estimate & synced Takeoff.", { lines }), { tone: "positive" });
      await onEstimateUpdated?.();
    } catch (e) {
      setErr(e?.message || tx("Could not push architectural quantities to Estimate."));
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
  const sheets = data?.sheets || [];
  const byTrade = data?.by_trade || [];
  const allArchSheets = data?.all_arch_sheets || [];
  const detailFinishes = data?.detail_finishes || {};
  const materials = detailFinishes.materials || [];
  const assignments = detailFinishes.assignments || [];

  const zeroArchSheets = useMemo(() => {
    const present = new Set(sheets.map((s) => s.sheet_id));
    return allArchSheets.filter((s) => !present.has(s.sheet_id));
  }, [sheets, allArchSheets]);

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
    <div className="disc-stage" data-testid="architectural-stage">
      <div className="disc-head">
        <div>
          <h2 className="disc-title">{tx("Architectural Summary")}</h2>
          <p className="disc-sub">
            {tx("Per-sheet architectural takeoff quantities (walls, flooring, ceilings, doors, windows, finishes) and AI detail materials.")}
          </p>
        </div>
        <div className="disc-actions">
          <button
            type="button"
            className="ot-btn"
            disabled={!canEdit || !!busy}
            onClick={runScanDetailFinishes}
            title={tx("Scan architectural detail sheets for finish materials and room assignments")}
          >
            <Icon name="search" size={14} />
            {busy === "scan" ? tx("Scanning…") : tx("Scan Detail Finishes (AI)")}
          </button>
          <button
            type="button"
            className="ot-btn"
            disabled={!canEdit || !!busy || (materials.length === 0 && assignments.length === 0)}
            onClick={runApplyFinishes}
            title={tx("Apply extracted detail finishes to 3D BIM surfaces and Takeoff conditions")}
          >
            <Icon name="layers" size={14} />
            {busy === "apply" ? tx("Applying…") : tx("Apply to 3D BIM & Takeoff")}
          </button>
          <button
            type="button"
            className="ot-btn ot-btn-primary"
            disabled={!canEdit || !!busy || (sheets.length === 0 && materials.length === 0)}
            onClick={runPushEstimate}
            title={tx("Sync architectural finishes & takeoff quantities into Estimate lines")}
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
          <span className="disc-kpi-label">{tx("Takeoff Items")}</span>
          <span className="disc-kpi-val">{totals.item_count ?? 0}</span>
        </div>
        <div className="disc-kpi disc-kpi-accent">
          <span className="disc-kpi-label">{tx("Total Area")}</span>
          <span className="disc-kpi-val">{fmt(totals.total_area_m2, 2)} m²</span>
        </div>
        <div className="disc-kpi">
          <span className="disc-kpi-label">{tx("Total Linear")}</span>
          <span className="disc-kpi-val">{fmt(totals.total_length_m, 2)} m</span>
        </div>
        <div className="disc-kpi">
          <span className="disc-kpi-label">{tx("Total Count")}</span>
          <span className="disc-kpi-val">{totals.total_count ?? 0} ea</span>
        </div>
        <div className="disc-kpi">
          <span className="disc-kpi-label">{tx("Detail Materials")}</span>
          <span className="disc-kpi-val">{totals.materials_count ?? materials.length}</span>
        </div>
      </div>

      <div className="disc-toolbar">
        <div className="disc-subtabs" role="tablist" aria-label={tx("Architectural views")}>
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
              {t.id === "detail_finishes" && <span className="disc-count">{materials.length}</span>}
              {t.id === "by_trade" && <span className="disc-count">{byTrade.length}</span>}
            </button>
          ))}
        </div>
        <div className="disc-toolbar-right">
          {subtab === "by_sheet" && (
            <label className="disc-toggle">
              <input
                type="checkbox"
                checked={showZero}
                onChange={(e) => setShowZero(e.target.checked)}
              />
              <span>{tx("Show 0-item architectural sheets")}</span>
            </label>
          )}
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
              <p className="disc-empty-title">{tx("No architectural takeoff items measured per sheet yet.")}</p>
              <p className="disc-empty-desc">
                {tx("Measure architectural items on the canvas or run Scan Detail Finishes (AI) to extract material specs and sync them to takeoff.")}
              </p>
              <div style={{ display: "flex", gap: 8, justifyContent: "center", flexWrap: "wrap" }}>
                {canEdit && (
                  <button type="button" className="ot-btn ot-btn-primary" disabled={!!busy} onClick={runScanDetailFinishes}>
                    <Icon name="search" size={14} />
                    {busy === "scan" ? tx("Scanning…") : tx("Scan Detail Finishes (AI)")}
                  </button>
                )}
                <Link className="ot-btn" to={`/projects/${encodeURIComponent(id)}/canvas`}>
                  <Icon name="takeoff" size={14} />
                  {tx("Open the canvas")}
                </Link>
              </div>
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
                    </button>
                    <div className="disc-card-meta">
                      <span>{tx("{{n}} items", { n: sh.item_count })}</span>
                      {sh.area_m2 > 0 && <strong>{fmt(sh.area_m2, 2)} m²</strong>}
                      {sh.length_m > 0 && <span>{fmt(sh.length_m, 2)} m</span>}
                      {sh.count_ea > 0 && <span>{sh.count_ea} ea</span>}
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
                            <th>{tx("Tag")}</th>
                            <th>{tx("Item / Condition")}</th>
                            <th>{tx("Trade")}</th>
                            <th>{tx("Source")}</th>
                            <th className="num">{tx("Shapes")}</th>
                            <th className="num">{tx("Quantity")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(sh.items || []).map((it, idx) => (
                            <tr key={`${sh.sheet_id}-${it.condition_id}-${idx}`}>
                              <td className="mono">{it.tag || "—"}</td>
                              <td className="disc-cell-main">{it.name}</td>
                              <td><span className="disc-type-tag">{it.trade}</span></td>
                              <td>
                                <span className={`disc-src-tag disc-src-${it.source || "canvas"}`}>
                                  {tx(SOURCE_LABEL[it.source] || it.source || "Canvas")}
                                </span>
                              </td>
                              <td className="num mono">{it.count}</td>
                              <td className="num mono strong">{fmt(it.qty, 2)} {it.unit}</td>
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

          {showZero && zeroArchSheets.length > 0 && (
            <section className="disc-card disc-card-muted">
              <div className="disc-card-head">
                <div className="disc-card-toggle" style={{ cursor: "default" }}>
                  <span className="disc-sheet-code">{tx("Architectural sheets with 0 items")}</span>
                  <span className="disc-sheet-title">{tx("{{n}} sheets", { n: zeroArchSheets.length })}</span>
                </div>
              </div>
              <div className="disc-table-wrap">
                <table className="disc-table">
                  <thead>
                    <tr>
                      <th>{tx("Sheet")}</th>
                      <th>{tx("Title")}</th>
                      <th className="num">{tx("Action")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {zeroArchSheets.map((s) => (
                      <tr key={s.sheet_id}>
                        <td className="mono">{s.sheet_no || s.sheet_id}</td>
                        <td>{s.sheet_title || "—"}</td>
                        <td className="num">
                          <Link
                            className="ot-btn ot-btn-sm"
                            to={`/projects/${encodeURIComponent(id)}/canvas?sheet=${encodeURIComponent(s.sheet_id)}`}
                          >
                            {tx("Open on canvas")}
                          </Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </div>
      ) : subtab === "detail_finishes" ? (
        <div className="disc-sheet-list">
          <section className="disc-card">
            <div className="disc-card-head">
              <div className="disc-card-toggle" style={{ cursor: "default" }}>
                <span className="disc-sheet-code">{tx("Extracted Materials")}</span>
                <span className="disc-pill">{materials.length}</span>
              </div>
            </div>
            {materials.length === 0 ? (
              <div className="disc-empty-inline">
                {tx("No detail finish materials extracted yet. Click Scan Detail Finishes (AI) above to read architectural detail sheets.")}
              </div>
            ) : (
              <div className="disc-table-wrap">
                <table className="disc-table">
                  <thead>
                    <tr>
                      <th>{tx("Code")}</th>
                      <th>{tx("Material Name")}</th>
                      <th>{tx("Category")}</th>
                      <th>{tx("Surface")}</th>
                      <th>{tx("Specs / Thickness")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {materials.map((m, idx) => (
                      <tr key={m.code || m.id || idx}>
                        <td className="mono">{m.code || "—"}</td>
                        <td className="disc-cell-main">{m.name || m.description || "—"}</td>
                        <td><span className="disc-type-tag">{m.category || m.trade || "finish"}</span></td>
                        <td>{m.surface || "—"}</td>
                        <td className="disc-cell-sub">
                          {[m.thickness_mm ? `${m.thickness_mm} mm` : "", m.manufacturer || "", m.spec || m.notes || ""].filter(Boolean).join(" · ") || "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="disc-card">
            <div className="disc-card-head">
              <div className="disc-card-toggle" style={{ cursor: "default" }}>
                <span className="disc-sheet-code">{tx("Room & Surface Assignments")}</span>
                <span className="disc-pill">{assignments.length}</span>
              </div>
            </div>
            {assignments.length === 0 ? (
              <div className="disc-empty-inline">
                {tx("No room or surface finish assignments yet.")}
              </div>
            ) : (
              <div className="disc-table-wrap">
                <table className="disc-table">
                  <thead>
                    <tr>
                      <th>{tx("Room / Element")}</th>
                      <th>{tx("Surface")}</th>
                      <th>{tx("Material Code")}</th>
                      <th>{tx("Sheet")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {assignments.map((a, idx) => (
                      <tr key={a.id || idx}>
                        <td className="disc-cell-main">{a.room || a.element || a.target || "—"}</td>
                        <td><span className="disc-type-tag">{a.surface || "—"}</span></td>
                        <td className="mono">{a.material_code || a.code || "—"}</td>
                        <td className="mono">{a.sheet_no || a.sheet_id || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      ) : (
        <div className="disc-card">
          {byTrade.length === 0 ? (
            <div className="disc-empty-inline">{tx("No architectural trade totals yet.")}</div>
          ) : (
            <div className="disc-table-wrap">
              <table className="disc-table">
                <thead>
                  <tr>
                    <th>{tx("Trade")}</th>
                    <th>{tx("Unit")}</th>
                    <th className="num">{tx("Total Quantity")}</th>
                    <th className="num">{tx("Items")}</th>
                    <th className="num">{tx("Sheets")}</th>
                  </tr>
                </thead>
                <tbody>
                  {byTrade.map((t, idx) => (
                    <tr key={`${t.trade}-${t.unit}-${idx}`}>
                      <td className="disc-cell-main" style={{ textTransform: "capitalize" }}>{t.trade}</td>
                      <td className="mono">{t.unit}</td>
                      <td className="num mono strong">{fmt(t.qty, 2)}</td>
                      <td className="num mono">{t.item_count}</td>
                      <td className="num mono">{t.sheet_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
