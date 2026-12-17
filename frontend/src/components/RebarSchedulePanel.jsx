import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api.js";
import { Icon } from "../brand/icons.jsx";
import { tx } from "../i18n/index.js";

const TYPE_OPTIONS = [
  { id: "column", labelKey: "Column", shortKey: "Columns" },
  { id: "beam", labelKey: "Beam", shortKey: "Beams" },
  { id: "tie_beam", labelKey: "Tie Beam / Sloof", shortKey: "Tie Beams" },
  { id: "footing", labelKey: "Footing / Pile Cap", shortKey: "Footings" },
  { id: "slab", labelKey: "Slab", shortKey: "Slabs" },
];

const DEFAULT_TEMPLATES = {
  column: {
    prefix: "K",
    width_mm: 400,
    depth_mm: 400,
    height_m: 3.5,
    legs_x: 3,
    legs_y: 3,
    main_bars: "12D16",
    stirrups_end: "Ø10-100",
    stirrups_mid: "Ø10-150",
    concrete_grade: "K-300 / fc' 25 MPa",
  },
  beam: {
    prefix: "B",
    width_mm: 300,
    depth_mm: 600,
    legs_x: 2,
    top_support: "6D19",
    top_mid: "3D19",
    bot_support: "3D19",
    bot_mid: "5D19",
    side_bars: "",
    stirrups_end: "Ø10-100",
    stirrups_mid: "Ø10-150",
    concrete_grade: "K-300 / fc' 25 MPa",
  },
  tie_beam: {
    prefix: "TB",
    width_mm: 250,
    depth_mm: 500,
    legs_x: 2,
    top_support: "4D16",
    top_mid: "4D16",
    bot_support: "4D16",
    bot_mid: "4D16",
    stirrups_end: "Ø10-150",
    stirrups_mid: "Ø10-200",
    formwork_sides_only: true,
    concrete_grade: "K-250 / fc' 21 MPa",
  },
  footing: {
    prefix: "PC",
    width_mm: 1500,
    length_mm: 1500,
    depth_mm: 500,
    bot_x: "D16-150",
    bot_y: "D16-150",
    top_x: "",
    top_y: "",
    stirrups_end: "",
    concrete_grade: "K-300 / fc' 25 MPa",
  },
  slab: {
    prefix: "PL",
    thickness_mm: 120,
    bot_x: "M8-150",
    bot_y: "",
    top_x: "",
    top_y: "",
    concrete_grade: "K-250 / fc' 21 MPa",
  },
};

function typeLabel(typeId) {
  switch (typeId) {
    case "column": return tx("Column");
    case "beam": return tx("Beam");
    case "tie_beam": return tx("Tie Beam / Sloof");
    case "footing": return tx("Footing / Pile Cap");
    case "slab": return tx("Slab");
    default: return tx("Member");
  }
}

function typeShortLabel(typeId) {
  switch (typeId) {
    case "column": return tx("Columns");
    case "beam": return tx("Beams");
    case "tie_beam": return tx("Tie Beams");
    case "footing": return tx("Footings");
    case "slab": return tx("Slabs");
    default: return tx("Members");
  }
}

function basisFactorText(mem) {
  const m = mem.metrics || {};
  const unit = m.basis_unit || "m";
  const rUnit = Number(m.rebar_unit_kg || 0).toFixed(2);
  if (mem.type === "footing" && m.rebar_kg_per_m2 != null) {
    return tx("{{kgM2}} kg/m² ({{kgEa}} kg/ea)", {
      kgM2: Number(m.rebar_kg_per_m2).toFixed(2),
      kgEa: rUnit,
    });
  }
  return `${rUnit} kg/${unit}`;
}

function normSheetKey(sid) {
  const s = String(sid || "").trim();
  return s.endsWith("#1") ? s.slice(0, -2) : s;
}

export default function RebarSchedulePanel({
  projectId,
  activeSheetId = "",
  labelOf,
  onConditionsSynced,
}) {
  const [data, setData] = useState(null);
  const [settings, setSettings] = useState(null);
  const [members, setMembers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [filterType, setFilterType] = useState("all");
  const [scopeMode, setScopeMode] = useState(activeSheetId ? "sheet" : "all");
  const [hideZero, setHideZero] = useState(false);
  const [addType, setAddType] = useState("column");
  const [showAssumptions, setShowAssumptions] = useState(false);
  const [expandedId, setExpandedId] = useState(null);

  const applyPayload = useCallback((res) => {
    setData(res);
    setSettings(res?.settings || {});
    setMembers(Array.isArray(res?.members) ? res.members : []);
    setDirty(false);
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await api.rebarDetails(projectId);
      applyPayload(res);
    } catch (e) {
      setError(e?.message || tx("Could not load structural rebar details."));
    } finally {
      setLoading(false);
    }
  }, [projectId, applyPayload]);

  useEffect(() => {
    load();
  }, [load]);

  const handleSave = async () => {
    setBusy("save");
    setError("");
    setNotice("");
    try {
      const res = await api.saveRebarDetails(projectId, { settings, members });
      applyPayload(res);
      setNotice(tx("Saved rebar schedule & recalculated engineering factors."));
    } catch (e) {
      setError(e?.message || tx("Could not save structural rebar schedule."));
    } finally {
      setBusy("");
    }
  };

  const handleExtract = async (scopeSheets) => {
    setBusy(scopeSheets ? "extract-sheet" : "extract-all");
    setError("");
    setNotice("");
    try {
      const res = await api.extractRebarDetails(projectId, scopeSheets);
      applyPayload(res);
      const scan = res?.scan || {};
      const sheetCount = Array.isArray(scan.sheets_scanned) ? scan.sheets_scanned.length : 0;
      const meas = scan.measurement || {};
      if (scan.auto_measured) {
        setNotice(
          tx(
            "Scanned {{sheets}} schedule/detail sheet(s): {{added}} added, {{updated}} updated; auto-measured {{measured}} member(s) across {{plans}} plan(s) incl. overlaps.",
            {
              sheets: sheetCount,
              added: scan.added || 0,
              updated: scan.updated || 0,
              measured: meas.measured_members || 0,
              plans: meas.plan_sheets_measured || 0,
            }
          )
        );
      } else {
        setNotice(
          tx("Scanned {{sheets}} sheet(s): {{added}} added, {{updated}} updated.", {
            sheets: sheetCount,
            added: scan.added || 0,
            updated: scan.updated || 0,
          })
        );
      }
    } catch (e) {
      setError(e?.message || tx("AI Vision rebar extraction failed."));
    } finally {
      setBusy("");
    }
  };

  const handleAutoCount = async () => {
    setBusy("autocount");
    setError("");
    setNotice("");
    try {
      const res = await api.autoCountRebarTags(projectId, null);
      applyPayload(res);
      setNotice(tx("Updated plan tag counts across framing/foundation drawings."));
    } catch (e) {
      setError(e?.message || tx("Tag auto-count failed."));
    } finally {
      setBusy("");
    }
  };

  const handleSyncCanvas = async () => {
    setBusy("sync");
    setError("");
    setNotice("");
    try {
      let current = data;
      if (dirty) {
        current = await api.saveRebarDetails(projectId, { settings, members });
        applyPayload(current);
      }
      const res = await api.syncRebarToCanvas(projectId);
      applyPayload(res);
      await onConditionsSynced?.();
      const s = res?.sync || {};
      setNotice(
        tx("Synced to Takeoff conditions: {{created}} created, {{updated}} updated.", {
          created: s.created || 0,
          updated: s.updated || 0,
        })
      );
    } catch (e) {
      setError(e?.message || tx("Could not sync rebar members to Takeoff Canvas."));
    } finally {
      setBusy("");
    }
  };

  const addMember = () => {
    const tmpl = DEFAULT_TEMPLATES[addType] || DEFAULT_TEMPLATES.column;
    const existingCodes = new Set(members.map((m) => String(m.code || "").toUpperCase()));
    let n = 1;
    while (existingCodes.has(`${tmpl.prefix}${n}`)) n += 1;
    const code = `${tmpl.prefix}${n}`;
    const newId = `rb_${code.toLowerCase()}_${Date.now().toString(36)}`;
    const nextMem = {
      id: newId,
      code,
      type: addType,
      name: "",
      manual_edit: true,
      ...tmpl,
    };
    delete nextMem.prefix;
    setMembers((prev) => [...prev, nextMem]);
    setExpandedId(newId);
    setFilterType("all");
    setDirty(true);
  };

  const updateMember = (idx, patch) => {
    setMembers((prev) =>
      prev.map((m, i) => (i === idx ? { ...m, ...patch, manual_edit: true } : m))
    );
    setDirty(true);
  };

  const removeMember = (idx) => {
    setMembers((prev) => prev.filter((_, i) => i !== idx));
    setDirty(true);
  };

  const updateSetting = (key, rawVal) => {
    const val = rawVal === "" ? "" : Number(rawVal);
    setSettings((prev) => ({ ...(prev || {}), [key]: Number.isFinite(val) ? val : 0 }));
    setDirty(true);
  };

  const updateBoolSetting = (key, checked) => {
    setSettings((prev) => ({ ...(prev || {}), [key]: Boolean(checked) }));
    setDirty(true);
  };

  const activeSheetKey = useMemo(() => normSheetKey(activeSheetId), [activeSheetId]);
  const isSheetScope = Boolean(activeSheetKey) && scopeMode === "sheet";

  // When switching between sheets, keep filterType clean so a sheet with only columns doesn't look empty under "Beams"
  useEffect(() => {
    setFilterType("all");
  }, [activeSheetKey, scopeMode]);

  const scopedEntries = useMemo(() => {
    const withIdx = members.map((m, idx) => ({ m, idx }));
    if (isSheetScope) {
      const hasAnyMeasuredOnSheet = withIdx.some(
        ({ m }) => Number(m?.sheet_breakdown?.[activeSheetKey]?.qty || 0) > 0
      );
      if (hasAnyMeasuredOnSheet) {
        return withIdx
          .map(({ m, idx }) => {
            const sb = m?.sheet_breakdown?.[activeSheetKey];
            if (!sb || !(Number(sb.qty) > 0)) return null;
            return {
              m,
              idx,
              view: {
                measured_qty: Number(sb.qty || 0),
                measured_count: Number(sb.count || 0),
                measured_span_count: Number(sb.span_count || 0),
                height_m: Number(sb.height_m || m.height_m || 3.5),
                concrete_m3: Number(sb.concrete_m3 || 0),
                formwork_m2: Number(sb.formwork_m2 || 0),
                net_rebar_kg: Number(sb.net_rebar_kg || 0),
                lap_splice_kg: Number(sb.lap_splice_kg || 0),
                hook_anchorage_kg: Number(sb.hook_anchorage_kg || 0),
                overlap_kg: Number(sb.overlap_kg || 0),
                waste_kg: Number(sb.waste_kg || 0),
                rebar_kg: Number(sb.rebar_kg || 0),
              },
            };
          })
          .filter(Boolean);
      }
      // On a detail/schedule sheet (e.g. STR-01-35) with no plan measurements, show members defined on this sheet
      return withIdx
        .filter(({ m }) => normSheetKey(m?.source_sheet) === activeSheetKey)
        .map(({ m, idx }) => ({
          m,
          idx,
          view: {
            measured_qty: Number(m.measured_qty || 0),
            measured_count: Number(m.measured_count || 0),
            measured_span_count: Number(m.measured_span_count || 0),
            height_m: Number(m.height_m || 3.5),
            concrete_m3: Number(m.total_concrete_m3 || 0),
            formwork_m2: Number(m.total_formwork_m2 || 0),
            net_rebar_kg: Number(m.total_net_rebar_kg || 0),
            lap_splice_kg: Number(m.total_lap_splice_kg || 0),
            hook_anchorage_kg: Number(m.total_hook_anchorage_kg || 0),
            overlap_kg: Number(m.total_overlap_kg || 0),
            waste_kg: Number(m.total_waste_kg || 0),
            rebar_kg: Number(m.total_rebar_kg || 0),
          },
        }));
    }

    return withIdx
      .filter(({ m }) => !hideZero || Number(m.measured_qty || 0) > 0)
      .map(({ m, idx }) => ({
        m,
        idx,
        view: {
          measured_qty: Number(m.measured_qty || 0),
          measured_count: Number(m.measured_count || 0),
          measured_span_count: Number(m.measured_span_count || 0),
          height_m: Number(m.height_m || 3.5),
          concrete_m3: Number(m.total_concrete_m3 || 0),
          formwork_m2: Number(m.total_formwork_m2 || 0),
          net_rebar_kg: Number(m.total_net_rebar_kg || 0),
          lap_splice_kg: Number(m.total_lap_splice_kg || 0),
          hook_anchorage_kg: Number(m.total_hook_anchorage_kg || 0),
          overlap_kg: Number(m.total_overlap_kg || 0),
          waste_kg: Number(m.total_waste_kg || 0),
          rebar_kg: Number(m.total_rebar_kg || 0),
        },
      }));
  }, [members, isSheetScope, activeSheetKey, hideZero]);

  const filtered = useMemo(() => {
    return scopedEntries.filter(({ m }) => filterType === "all" || m.type === filterType);
  }, [scopedEntries, filterType]);

  const { totals, byDia } = useMemo(() => {
    if (!isSheetScope && !hideZero && data?.totals) {
      return {
        totals: data.totals,
        byDia: Array.isArray(data.totals.by_diameter)
          ? data.totals.by_diameter.filter((d) => Number(d.total_kg || 0) > 0)
          : [],
      };
    }
    let concrete_m3 = 0;
    let formwork_m2 = 0;
    let net_rebar_kg = 0;
    let lap_splice_kg = 0;
    let hook_anchorage_kg = 0;
    let overlap_kg = 0;
    let waste_kg = 0;
    let rebar_kg = 0;
    const diaMap = new Map();
    const stockLen = Number(settings?.stock_length_m || 12) || 12;

    for (const { m, view } of scopedEntries) {
      concrete_m3 += view.concrete_m3;
      formwork_m2 += view.formwork_m2;
      net_rebar_kg += view.net_rebar_kg;
      lap_splice_kg += view.lap_splice_kg;
      hook_anchorage_kg += view.hook_anchorage_kg;
      overlap_kg += view.overlap_kg;
      waste_kg += view.waste_kg;
      rebar_kg += view.rebar_kg;
      const qty = view.measured_qty;
      if (qty > 0 && Array.isArray(m?.metrics?.bars_by_diameter)) {
        for (const bd of m.metrics.bars_by_diameter) {
          const addKg = qty * Number(bd.total_kg_per_unit || 0);
          if (!(addKg > 0)) continue;
          const prev = diaMap.get(bd.label) || {
            label: bd.label,
            dia_mm: Number(bd.dia_mm || 0),
            unit_weight_kg_per_m: Number(bd.unit_weight_kg_per_m || 0),
            total_kg: 0,
          };
          prev.total_kg += addKg;
          diaMap.set(bd.label, prev);
        }
      }
    }
    const diaList = Array.from(diaMap.values())
      .sort((a, b) => a.dia_mm - b.dia_mm || a.label.localeCompare(b.label))
      .map((d) => {
        const lenM = d.unit_weight_kg_per_m > 0 ? d.total_kg / d.unit_weight_kg_per_m : 0;
        return {
          ...d,
          total_kg: Math.round(d.total_kg * 100) / 100,
          estimated_stock_bars: Math.round((lenM / stockLen) * 10) / 10,
        };
      });
    return {
      totals: {
        member_count: scopedEntries.length,
        concrete_m3,
        formwork_m2,
        net_rebar_kg,
        lap_splice_kg,
        hook_anchorage_kg,
        overlap_kg,
        waste_kg,
        rebar_kg,
        rebar_ton: rebar_kg / 1000,
      },
      byDia: diaList,
    };
  }, [isSheetScope, hideZero, data, scopedEntries, settings]);

  const activeSheetShort = activeSheetId && labelOf ? labelOf(activeSheetId) : activeSheetId;

  return (
    <div className="rb-wrap">
      <div className="rb-toolbar">
        <div className="rb-toolbar-actions">
          {activeSheetId && (
            <button
              type="button"
              className="ot-btn ot-btn-sm ot-btn-primary"
              disabled={!!busy}
              onClick={() => handleExtract([activeSheetId])}
              title={tx("Read structural rebar schedules & drawn sections on the open sheet with AI Vision + CAD data")}
            >
              <Icon name="search" size={14} />
              <span>
                {busy === "extract-sheet"
                  ? tx("Extracting sheet…")
                  : tx("Extract Sheet ({{sheet}})", { sheet: activeSheetShort || tx("Open") })}
              </span>
            </button>
          )}
          <button
            type="button"
            className="ot-btn ot-btn-sm"
            disabled={!!busy}
            onClick={() => handleExtract(null)}
            title={tx("Scan all structural drawing sheets in the project with AI Vision")}
          >
            <Icon name="refresh" size={14} />
            <span>{busy === "extract-all" ? tx("Scanning sheets…") : tx("Scan Structural Set")}</span>
          </button>
          <button
            type="button"
            className="ot-btn ot-btn-sm"
            disabled={!!busy || !members.length}
            onClick={handleAutoCount}
            title={tx("Count member tags (K1, B1, PC1…) across plan drawings by floor area")}
          >
            <span>{busy === "autocount" ? tx("Counting tags…") : tx("Auto-Count Plan Tags")}</span>
          </button>
          <button
            type="button"
            className="ot-btn ot-btn-sm"
            disabled={!!busy || !members.length}
            onClick={handleSyncCanvas}
            title={tx("Create/update Takeoff Canvas conditions for every member so traced shapes measure quantities live")}
          >
            <Icon name="check" size={14} />
            <span>{busy === "sync" ? tx("Syncing…") : tx("Sync to Takeoff")}</span>
          </button>
          {dirty && (
            <button
              type="button"
              className="ot-btn ot-btn-sm ot-btn-primary"
              disabled={!!busy}
              onClick={handleSave}
            >
              <span>{busy === "save" ? tx("Saving…") : tx("Save Changes")}</span>
            </button>
          )}
        </div>

        <div className="rb-add-bar">
          <select
            aria-label={tx("Member type to add")}
            value={addType}
            onChange={(e) => setAddType(e.target.value)}
          >
            {TYPE_OPTIONS.map((t) => (
              <option key={t.id} value={t.id}>
                {typeLabel(t.id)}
              </option>
            ))}
          </select>
          <button type="button" className="ot-btn ot-btn-sm" onClick={addMember}>
            <Icon name="plus" size={13} />
            <span>{tx("Add Member")}</span>
          </button>
          <button
            type="button"
            className="ps-text-action"
            aria-expanded={showAssumptions}
            onClick={() => setShowAssumptions((v) => !v)}
          >
            {showAssumptions ? tx("Hide engineering defaults") : tx("Engineering defaults (40d / 5%)")}
          </button>
        </div>
      </div>

      {showAssumptions && settings && (
        <div className="rb-assumptions">
          <label>
            <span>{tx("Lap Splice (×d)")}</span>
            <input
              type="number"
              step="1"
              value={settings.lap_d ?? 40}
              onChange={(e) => updateSetting("lap_d", e.target.value)}
            />
          </label>
          <label>
            <span>{tx("Stock Bar (m)")}</span>
            <input
              type="number"
              step="0.5"
              value={settings.stock_length_m ?? 12}
              onChange={(e) => updateSetting("stock_length_m", e.target.value)}
            />
          </label>
          <label>
            <span>{tx("Cutting Waste (%)")}</span>
            <input
              type="number"
              step="0.5"
              value={settings.waste_pct ?? 5}
              onChange={(e) => updateSetting("waste_pct", e.target.value)}
            />
          </label>
          <label>
            <span>{tx("135° Hook (×d)")}</span>
            <input
              type="number"
              step="1"
              value={settings.hook_d ?? 10}
              onChange={(e) => updateSetting("hook_d", e.target.value)}
            />
          </label>
          <label>
            <span>{tx("Col/Beam Cover (mm)")}</span>
            <input
              type="number"
              step="5"
              value={settings.cover_column_mm ?? 40}
              onChange={(e) => updateSetting("cover_column_mm", e.target.value)}
            />
          </label>
          <label>
            <span>{tx("Footing Cover (mm)")}</span>
            <input
              type="number"
              step="5"
              value={settings.cover_footing_mm ?? 50}
              onChange={(e) => updateSetting("cover_footing_mm", e.target.value)}
            />
          </label>
          <label>
            <span>{tx("Beam Anchorage (×d)")}</span>
            <input
              type="number"
              step="1"
              value={settings.beam_anchorage_d ?? 40}
              onChange={(e) => updateSetting("beam_anchorage_d", e.target.value)}
            />
          </label>
          <label className="rb-check-label">
            <input
              type="checkbox"
              checked={settings.column_splice_per_story !== false}
              onChange={(e) => updateBoolSetting("column_splice_per_story", e.target.checked)}
            />
            <span>{tx("Column splice every floor")}</span>
          </label>
        </div>
      )}

      {notice && (
        <div className="rb-notice" role="status">
          <span>{notice}</span>
          <button type="button" className="ps-text-action" onClick={() => setNotice("")}>
            {tx("Dismiss")}
          </button>
        </div>
      )}
      {error && (
        <div className="ps-notice" role="alert">
          <span>{error}</span>
          <button type="button" className="ps-text-action" onClick={() => setError("")}>
            {tx("Dismiss")}
          </button>
        </div>
      )}

      {activeSheetKey && (
        <div className="rb-type-filters" role="group" aria-label={tx("Quantity scope")}>
          <button
            type="button"
            className="rb-filter-chip"
            aria-pressed={scopeMode === "sheet"}
            onClick={() => setScopeMode("sheet")}
          >
            {tx("This sheet ({{sheet}})", { sheet: activeSheetShort || tx("Open") })}
          </button>
          <button
            type="button"
            className="rb-filter-chip"
            aria-pressed={scopeMode === "all"}
            onClick={() => setScopeMode("all")}
          >
            {tx("All sheets ({{count}})", { count: members.length })}
          </button>
          {scopeMode === "all" && (
            <button
              type="button"
              className="rb-filter-chip"
              aria-pressed={hideZero}
              onClick={() => setHideZero((v) => !v)}
            >
              {tx("Hide 0 qty")}
            </button>
          )}
        </div>
      )}

      <div className="rb-kpis">
        <div className="rb-kpi">
          <small>{tx("Members")}</small>
          <strong>{scopedEntries.length}</strong>
        </div>
        <div className="rb-kpi">
          <small>{tx("Concrete")}</small>
          <strong>{Number(totals.concrete_m3 || 0).toFixed(2)} m³</strong>
        </div>
        <div className="rb-kpi">
          <small>{tx("Formwork")}</small>
          <strong>{Number(totals.formwork_m2 || 0).toFixed(2)} m²</strong>
        </div>
        <div className="rb-kpi" title={tx("Lap splices ({{lap}} kg) + Hooks & anchorage ({{hook}} kg)", { lap: Number(totals.lap_splice_kg || 0).toFixed(1), hook: Number(totals.hook_anchorage_kg || 0).toFixed(1) })}>
          <small>{tx("Overlaps & Hooks")}</small>
          <strong>{Number(totals.overlap_kg || 0).toFixed(1)} kg</strong>
        </div>
        <div
          className="rb-kpi"
          title={tx("Net {{net}} kg + Overlaps/Hooks {{ov}} kg + Waste {{w}} kg", {
            net: Number(totals.net_rebar_kg || 0).toFixed(1),
            ov: Number(totals.overlap_kg || 0).toFixed(1),
            w: Number(totals.waste_kg || 0).toFixed(1),
          })}
        >
          <small>{tx("Total Rebar")}</small>
          <strong>
            {tx("{{kg}} kg ({{ton}} t)", {
              kg: Number(totals.rebar_kg || 0).toFixed(1),
              ton: Number(totals.rebar_ton || 0).toFixed(2),
            })}
          </strong>
        </div>
      </div>

      {byDia.length > 0 && (
        <div className="rb-dia-pills" aria-label={tx("Rebar summary by diameter")}>
          {byDia.map((d) => (
            <span key={d.label} className="rb-dia-pill">
              <strong>{d.label}</strong>
              <span>{Number(d.total_kg || 0).toFixed(1)} kg</span>
              <small>({Number(d.estimated_stock_bars || 0).toFixed(0)} × {settings?.stock_length_m || 12}m)</small>
            </span>
          ))}
        </div>
      )}

      <div className="rb-type-filters" role="tablist" aria-label={tx("Filter structural member type")}>
        <button
          type="button"
          role="tab"
          aria-selected={filterType === "all"}
          className="rb-filter-chip"
          onClick={() => setFilterType("all")}
        >
          {tx("All")} ({scopedEntries.length})
        </button>
        {TYPE_OPTIONS.map((t) => {
          const count = scopedEntries.filter(({ m }) => m.type === t.id).length;
          return (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={filterType === t.id}
              className="rb-filter-chip"
              onClick={() => setFilterType(t.id)}
            >
              {typeShortLabel(t.id)} ({count})
            </button>
          );
        })}
      </div>

      <div className="rb-list">
        {loading ? (
          <p className="ps-muted">{tx("Loading structural rebar details…")}</p>
        ) : !filtered.length ? (
          <div className="ps-empty">
            {isSheetScope && members.length > 0 ? (
              <>
                <h3>{tx("No structural members on {{sheet}}", { sheet: activeSheetShort || tx("this sheet") })}</h3>
                <p>
                  {tx(
                    "Only members measured on or defined on this sheet are shown here. Switch to All sheets to view the full project schedule."
                  )}
                </p>
                <button type="button" className="ot-btn ot-btn-sm" onClick={() => setScopeMode("all")}>
                  {tx("Show all sheets ({{count}})", { count: members.length })}
                </button>
              </>
            ) : (
              <>
                <h3>{tx("No structural rebar members yet")}</h3>
                <p>
                  {tx(
                    "Click Scan Structural Set to read column, beam, sloof, pile cap, and slab rebar details and auto-measure plans, or add a coded member manually above."
                  )}
                </p>
              </>
            )}
          </div>
        ) : (
          filtered.map(({ m, idx, view }) => {
            const key = m.id || `${m.code}:${idx}`;
            const isOpen = expandedId === key;
            const metrics = m.metrics || {};
            const hasSavedFactor = !dirty && m.metrics;
            return (
              <article key={key} className="rb-card" data-open={isOpen || undefined}>
                <div className="rb-card-head">
                  <button
                    type="button"
                    className="rb-card-toggle"
                    aria-expanded={isOpen}
                    onClick={() => setExpandedId(isOpen ? null : key)}
                  >
                    <Icon name={isOpen ? "chevronDown" : "chevronRight"} size={14} />
                    <span className="rb-code-badge">{m.code}</span>
                    {m.floor_tag && <span className="rb-type-pill">{m.floor_tag}</span>}
                    <span className="rb-type-pill">{typeLabel(m.type)}</span>
                    <span className="rb-card-name">{m.name || m.spec_summary || m.code}</span>
                  </button>
                  <div className="rb-card-metrics">
                    {hasSavedFactor ? (
                      <>
                        <span className="rb-factor-badge" title={tx("Unit steel factor incl. laps, hooks, anchorage & cutting waste")}>
                          {basisFactorText(m)}
                        </span>
                        <span className="rb-submetric">{Number(metrics.rebar_ratio_kg_per_m3 || 0).toFixed(0)} kg/m³</span>
                        <span
                          className="rb-qty-badge"
                          title={tx("Overlaps & hooks: {{ov}} kg", { ov: Number(view.overlap_kg || 0).toFixed(1) })}
                        >
                          {m.type === "column" && view.measured_count > 0
                            ? `${view.measured_count} × ${Number(view.height_m || 3.5).toFixed(2)}m = ${Number(view.measured_qty || 0).toFixed(1)} m`
                            : (m.type === "beam" || m.type === "tie_beam") && view.measured_span_count > 0
                              ? `${view.measured_span_count} ${tx("spans")} = ${Number(view.measured_qty || 0).toFixed(1)} m`
                              : m.type === "slab" && view.measured_count > 0
                                ? `${view.measured_count} ${tx("bays")} = ${Number(view.measured_qty || 0).toFixed(1)} m²`
                                : `${Number(view.measured_qty || 0).toFixed(2)} ${metrics.basis_unit || "m"}`}{" "}
                          → <strong>{Number(view.rebar_kg || 0).toFixed(1)} kg</strong>
                        </span>
                      </>
                    ) : (
                      <span className="rb-submetric">{tx("Save to recalculate factors")}</span>
                    )}
                    {m.linked_condition_id && (
                      <span className="rb-linked-badge" title={tx("Linked to Takeoff Canvas condition")}>
                        {tx("Canvas")}
                      </span>
                    )}
                  </div>
                </div>

                {!isOpen && m.spec_summary && (
                  <div className="rb-card-sub">{m.spec_summary}</div>
                )}

                {isOpen && (
                  <div className="rb-card-body">
                    <div className="rb-grid">
                      <label>
                        <span>{tx("Code")}</span>
                        <input
                          value={m.code || ""}
                          onChange={(e) => updateMember(idx, { code: e.target.value.toUpperCase() })}
                        />
                      </label>
                      <label>
                        <span>{tx("Type")}</span>
                        <select
                          value={m.type || "column"}
                          onChange={(e) => updateMember(idx, { type: e.target.value })}
                        >
                          {TYPE_OPTIONS.map((t) => (
                            <option key={t.id} value={t.id}>
                              {typeLabel(t.id)}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="rb-span-2">
                        <span>{tx("Description")}</span>
                        <input
                          value={m.name || ""}
                          onChange={(e) => updateMember(idx, { name: e.target.value })}
                        />
                      </label>
                      <label>
                        <span>{tx("Concrete Grade")}</span>
                        <input
                          value={m.concrete_grade || ""}
                          onChange={(e) => updateMember(idx, { concrete_grade: e.target.value })}
                        />
                      </label>
                      <label>
                        <span>{tx("Qty Override")}</span>
                        <input
                          type="number"
                          step="0.01"
                          placeholder={tx("Auto from Canvas / tags")}
                          value={m.quantity_override ?? ""}
                          onChange={(e) =>
                            updateMember(idx, {
                              quantity_override: e.target.value === "" ? null : Number(e.target.value),
                            })
                          }
                        />
                      </label>

                      {m.type === "slab" ? (
                        <label>
                          <span>{tx("Thickness (mm)")}</span>
                          <input
                            type="number"
                            step="5"
                            value={m.thickness_mm ?? 120}
                            onChange={(e) => updateMember(idx, { thickness_mm: Number(e.target.value) })}
                          />
                        </label>
                      ) : (
                        <>
                          <label>
                            <span>{tx("Width b (mm)")}</span>
                            <input
                              type="number"
                              step="10"
                              value={m.width_mm ?? 400}
                              onChange={(e) => updateMember(idx, { width_mm: Number(e.target.value) })}
                            />
                          </label>
                          <label>
                            <span>{tx("Depth h (mm)")}</span>
                            <input
                              type="number"
                              step="10"
                              value={m.depth_mm ?? 400}
                              onChange={(e) => updateMember(idx, { depth_mm: Number(e.target.value) })}
                            />
                          </label>
                        </>
                      )}

                      {m.type === "footing" && (
                        <label>
                          <span>{tx("Length L (mm)")}</span>
                          <input
                            type="number"
                            step="10"
                            value={m.length_mm ?? m.width_mm ?? 1500}
                            onChange={(e) => updateMember(idx, { length_mm: Number(e.target.value) })}
                          />
                        </label>
                      )}

                      {m.type === "column" && (
                        <>
                          <label>
                            <span>{tx("Default Story Height (m)")}</span>
                            <input
                              type="number"
                              step="0.1"
                              value={m.height_m ?? 3.5}
                              onChange={(e) => updateMember(idx, { height_m: Number(e.target.value) })}
                            />
                          </label>
                          <label>
                            <span>{tx("Main Bars")}</span>
                            <input
                              // i18n-ignore
                              placeholder="12D16"
                              value={m.main_bars || ""}
                              onChange={(e) => updateMember(idx, { main_bars: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("End Stirrups")}</span>
                            <input
                              // i18n-ignore
                              placeholder="Ø10-100"
                              value={m.stirrups_end || ""}
                              onChange={(e) => updateMember(idx, { stirrups_end: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("Mid Stirrups")}</span>
                            <input
                              // i18n-ignore
                              placeholder="Ø10-150"
                              value={m.stirrups_mid || ""}
                              onChange={(e) => updateMember(idx, { stirrups_mid: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("Legs X / Y")}</span>
                            <div className="rb-pair">
                              <input
                                type="number"
                                min="2"
                                value={m.legs_x ?? 2}
                                onChange={(e) => updateMember(idx, { legs_x: Number(e.target.value) })}
                              />
                              <input
                                type="number"
                                min="2"
                                value={m.legs_y ?? 2}
                                onChange={(e) => updateMember(idx, { legs_y: Number(e.target.value) })}
                              />
                            </div>
                          </label>
                        </>
                      )}

                      {(m.type === "beam" || m.type === "tie_beam") && (
                        <>
                          <label>
                            <span>{tx("Top Support")}</span>
                            <input
                              // i18n-ignore
                              placeholder="6D19"
                              value={m.top_support || ""}
                              onChange={(e) => updateMember(idx, { top_support: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("Top Mid-Span")}</span>
                            <input
                              // i18n-ignore
                              placeholder="3D19"
                              value={m.top_mid || ""}
                              onChange={(e) => updateMember(idx, { top_mid: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("Bottom Support")}</span>
                            <input
                              // i18n-ignore
                              placeholder="3D19"
                              value={m.bot_support || ""}
                              onChange={(e) => updateMember(idx, { bot_support: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("Bottom Mid-Span")}</span>
                            <input
                              // i18n-ignore
                              placeholder="5D19"
                              value={m.bot_mid || ""}
                              onChange={(e) => updateMember(idx, { bot_mid: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("Side Web Bars")}</span>
                            <input
                              // i18n-ignore
                              placeholder="2D13"
                              value={m.side_bars || ""}
                              onChange={(e) => updateMember(idx, { side_bars: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("End Stirrups")}</span>
                            <input
                              // i18n-ignore
                              placeholder="Ø10-100"
                              value={m.stirrups_end || ""}
                              onChange={(e) => updateMember(idx, { stirrups_end: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("Mid Stirrups")}</span>
                            <input
                              // i18n-ignore
                              placeholder="Ø10-150"
                              value={m.stirrups_mid || ""}
                              onChange={(e) => updateMember(idx, { stirrups_mid: e.target.value })}
                            />
                          </label>
                        </>
                      )}

                      {(m.type === "footing" || m.type === "slab") && (
                        <>
                          <label>
                            <span>{tx("Bottom X")}</span>
                            <input
                              placeholder={m.type === "slab" ? "M8-150" : "D16-150"}
                              value={m.bot_x || ""}
                              onChange={(e) => updateMember(idx, { bot_x: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("Bottom Y")}</span>
                            <input
                              // i18n-ignore
                              placeholder="D16-150"
                              value={m.bot_y || ""}
                              onChange={(e) => updateMember(idx, { bot_y: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("Top X")}</span>
                            <input
                              // i18n-ignore
                              placeholder="D13-150"
                              value={m.top_x || ""}
                              onChange={(e) => updateMember(idx, { top_x: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>{tx("Top Y")}</span>
                            <input
                              // i18n-ignore
                              placeholder="D13-150"
                              value={m.top_y || ""}
                              onChange={(e) => updateMember(idx, { top_y: e.target.value })}
                            />
                          </label>
                          {m.type === "footing" && (
                            <label>
                              <span>{tx("Perimeter Ties")}</span>
                              <input
                                // i18n-ignore
                                placeholder="Ø10-200"
                                value={m.stirrups_end || ""}
                                onChange={(e) => updateMember(idx, { stirrups_end: e.target.value })}
                              />
                            </label>
                          )}
                        </>
                      )}
                    </div>

                    <div className="rb-card-foot">
                      <span className="rb-source-info">
                        {tx("Qty Source: {{src}} · Concrete {{c}} m³/u · Formwork {{f}} m²/u", {
                          src: m.qty_source || "manual",
                          c: Number(metrics.concrete_unit_m3 || 0).toFixed(3),
                          f: Number(metrics.formwork_unit_m2 || 0).toFixed(3),
                        })}
                      </span>
                      <button
                        type="button"
                        className="ot-btn ot-btn-sm ot-btn-danger"
                        onClick={() => removeMember(idx)}
                      >
                        <Icon name="trash" size={13} />
                        <span>{tx("Remove")}</span>
                      </button>
                    </div>
                  </div>
                )}
              </article>
            );
          })
        )}
      </div>
    </div>
  );
}
