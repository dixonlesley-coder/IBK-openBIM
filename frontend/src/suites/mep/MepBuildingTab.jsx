// Building & Standards Setup Tab: ground-relative BuildingLevels stack, sheet-to-floor mapping,
// SNI/PUIL design parameters, .mechx & .ifc import/export, pricelist import (IDR/USD), calc report export.
import { useRef, useState } from "react";
import { tx } from "../../i18n/index.js";
import { computeFloorElevations, mepApi } from "./mepApi.js";

const DEMAND_USES = [
  { id: "", label: "Auto (by occupancy)" },
  { id: "residential", label: "Residential (120 L/person/day)" },
  { id: "office", label: "Office (50 L/person/day)" },
  { id: "hotel", label: "Hotel (250 L/bed/day)" },
  { id: "hospital", label: "Hospital (500 L/bed/day)" },
  { id: "school", label: "School (50 L/student/day)" },
  { id: "retail", label: "Retail (30 L/m²/day)" },
];

export default function MepBuildingTab({
  projectId,
  rev,
  mechx,
  calibrations = [],
  onModelUpdated,
  onSolveUpdated,
}) {
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [reportLang, setReportLang] = useState("bilingual");
  const [priceModal, setPriceModal] = useState(false);
  const [priceCurrency, setPriceCurrency] = useState("IDR");
  const [priceRate, setPriceRate] = useState("16000");
  const [priceVendor, setPriceVendor] = useState("");
  const [priceText, setPriceText] = useState('{\n  "mech:pipe:coldWater:run:ppr:25": 45000\n}');

  const mechxInputRef = useRef(null);
  const archIfcInputRef = useRef(null);
  const mepIfcInputRef = useRef(null);

  const project = mechx?.project || {};
  const floors = project.floors || [{ name: "Lantai 1", height_m: 3.5 }];
  const groundIndex = Number(project.ground_index ?? 0);
  const elevs = computeFloorElevations(floors, groundIndex);
  const settings = mechx?.settings || {};
  const sheets = mechx?.sheets || [];
  const sheetFloors = mechx?.sheetFloors || {};

  async function saveBuilding(patch, extra = {}) {
    setBusy("save");
    setErr("");
    try {
      const updated = await mepApi.putModel(projectId, {
        expected_rev: rev,
        building: patch,
        ...extra,
      });
      onModelUpdated?.(updated);
      setMsg(tx("Building settings saved."));
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy("");
    }
  }

  async function saveSettings(patch) {
    setBusy("save");
    setErr("");
    try {
      const updated = await mepApi.putModel(projectId, {
        expected_rev: rev,
        settings: patch,
      });
      onModelUpdated?.(updated);
      setMsg(tx("Design standards saved."));
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy("");
    }
  }

  function addFloorTop() {
    const above = floors.length - groundIndex;
    const next = [...floors, { name: `Lantai ${above + 1}`, height_m: 3.5 }];
    saveBuilding({ floors: next, ground_index: groundIndex });
  }

  function addBasementBelow() {
    const bNum = groundIndex + 1;
    const next = [{ name: `Basement ${bNum}`, height_m: 3.5 }, ...floors];
    const nextSf = {};
    for (const [sid, fl] of Object.entries(sheetFloors)) {
      nextSf[sid] = Number(fl) + 1;
    }
    saveBuilding({ floors: next, ground_index: groundIndex + 1, sheetFloors: nextSf });
  }

  function updateFloor(idx, patch) {
    const next = floors.map((f, i) => (i === idx ? { ...f, ...patch } : f));
    saveBuilding({ floors: next, ground_index: groundIndex });
  }

  function removeFloor(idx) {
    if (floors.length <= 1) return;
    const next = floors.filter((_, i) => i !== idx);
    const nextGi = idx < groundIndex ? groundIndex - 1 : Math.min(groundIndex, next.length - 1);
    const nextSf = {};
    for (const [sid, fl] of Object.entries(sheetFloors)) {
      const nfl = Number(fl);
      nextSf[sid] = nfl > idx ? nfl - 1 : Math.min(nfl, next.length - 1);
    }
    saveBuilding({ floors: next, ground_index: nextGi, sheetFloors: nextSf });
  }

  async function handleMechxUpload(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setBusy("mechx");
    setErr("");
    setMsg("");
    try {
      const res = await mepApi.importMechx(projectId, file, { expected_rev: rev, solve: true });
      const fresh = await mepApi.getModel(projectId);
      onModelUpdated?.(fresh);
      if (res.solve) onSolveUpdated?.(res.solve);
      setMsg(tx("Imported .mechx ({{nodes}} nodes, {{edges}} edges).", {
        nodes: res.decoded?.nodes ?? 0,
        edges: res.decoded?.edges ?? 0,
      }));
    } catch (error) {
      setErr(error.message);
    } finally {
      setBusy("");
    }
  }

  async function handleIfcUpload(kind, e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setBusy(kind);
    setErr("");
    setMsg("");
    try {
      const res =
        kind === "arch"
          ? await mepApi.importArchIfc(projectId, file)
          : await mepApi.importMepIfc(projectId, file);
      const fresh = await mepApi.getModel(projectId);
      onModelUpdated?.(fresh);
      setMsg(
        kind === "arch"
          ? tx("Architectural IFC imported ({{n}} storeys).", { n: res.storeys?.length ?? fresh.summary?.floors ?? 0 })
          : tx("MEP IFC imported as reviewable pencil topology."),
      );
    } catch (error) {
      setErr(error.message);
    } finally {
      setBusy("");
    }
  }

  async function handleCalcReport(format) {
    setBusy(`rpt-${format}`);
    setErr("");
    try {
      await mepApi.downloadCalcReport(projectId, format, reportLang);
      setMsg(tx("Calculation report downloaded ({{fmt}}).", { fmt: format.toUpperCase() }));
    } catch (error) {
      setErr(error.message);
    } finally {
      setBusy("");
    }
  }

  async function submitPricelist() {
    setBusy("pricelist");
    setErr("");
    try {
      const parsed = JSON.parse(priceText);
      const res = await mepApi.importPricelist(projectId, {
        prices: parsed,
        currency: priceCurrency,
        exchange_rate_to_usd: priceCurrency === "IDR" && Number(priceRate) > 0 ? Number(priceRate) : null,
        vendor: priceVendor,
      });
      setPriceModal(false);
      setMsg(tx("Imported {{total}} pricelist items ({{curr}}).", { total: res.total ?? 0, curr: res.currency || priceCurrency }));
    } catch (error) {
      setErr(error.message);
    } finally {
      setBusy("");
    }
  }

  return (
    <div className="mep-stage">
      {(err || msg) && (
        <div className={`mep-badge ${err ? "mep-badge-danger" : "mep-badge-ok"}`} style={{ padding: "6px 10px" }}>
          {err || msg}
        </div>
      )}

      {/* Import / Export / BIM / Report Toolbar */}
      <div className="mep-card">
        <div className="mep-card-title">
          <span>{tx("Project I/O, BIM (IFC4) & Calculation Reports")}</span>
          <span className="mep-badge">{`rev ${rev ?? 1}`}</span>
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
          <input ref={mechxInputRef} type="file" accept=".mechx,.json" hidden onChange={handleMechxUpload} />
          <input ref={archIfcInputRef} type="file" accept=".ifc" hidden onChange={(e) => handleIfcUpload("arch", e)} />
          <input ref={mepIfcInputRef} type="file" accept=".ifc" hidden onChange={(e) => handleIfcUpload("mep", e)} />

          <button type="button" className="ot-btn ot-btn-sm" disabled={!!busy} onClick={() => mechxInputRef.current?.click()}>
            {tx("Import .mechx")}
          </button>
          <button type="button" className="ot-btn ot-btn-sm" disabled={!!busy} onClick={() => mepApi.downloadMechx(projectId)}>
            {tx("Export .mechx")}
          </button>

          <button type="button" className="ot-btn ot-btn-sm" disabled={!!busy} onClick={() => archIfcInputRef.current?.click()}>
            {tx("Import Arch .ifc")}
          </button>
          <button type="button" className="ot-btn ot-btn-sm" disabled={!!busy} onClick={() => mepIfcInputRef.current?.click()}>
            {tx("Import MEP .ifc")}
          </button>
          <button type="button" className="ot-btn ot-btn-sm" disabled={!!busy} onClick={() => mepApi.downloadExportIfc(projectId).catch((e) => setErr(e.message))}>
            {tx("Export MEP IFC4")}
          </button>

          <button type="button" className="ot-btn ot-btn-sm" onClick={() => setPriceModal(true)}>
            {tx("Import Pricelist (IDR/USD)")}
          </button>

          <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 6 }}>
            <select
              className="mep-select mep-select-sm"
              style={{ width: 145 }}
              aria-label={tx("Report language")}
              value={reportLang}
              onChange={(e) => setReportLang(e.target.value)}
            >
              <option value="bilingual">{tx("Bilingual (ID / EN)")}</option>
              <option value="id">{tx("Bahasa Indonesia (id)")}</option>
              <option value="en">{tx("English (en)")}</option>
            </select>
            <button type="button" className="ot-btn ot-btn-sm" disabled={!!busy} onClick={() => handleCalcReport("md")}>
              {tx("Calc Report MD")}
            </button>
            <button type="button" className="ot-btn ot-btn-primary ot-btn-sm" disabled={!!busy} onClick={() => handleCalcReport("pdf")}>
              {tx("Calc Report PDF")}
            </button>
          </div>
        </div>
      </div>

      <div className="mep-grid-2">
        {/* Ground-Relative BuildingLevels Stack */}
        <div className="mep-card">
          <div className="mep-card-title">
            <span>{tx("Building Levels (Ground-Relative Datum)")}</span>
            <div style={{ display: "flex", gap: 6 }}>
              <button type="button" className="ot-btn ot-btn-sm" disabled={!!busy} onClick={addFloorTop}>
                {tx("+ Floor")}
              </button>
              <button type="button" className="ot-btn ot-btn-sm" disabled={!!busy} onClick={addBasementBelow}>
                {tx("+ Basement")}
              </button>
            </div>
          </div>
          <div className="mep-floor-stack">
            {[...floors]
              .map((f, idx) => ({ f, idx }))
              .reverse()
              .map(({ f, idx }) => {
                const isGround = idx === groundIndex;
                const code = idx < groundIndex ? `B${groundIndex - idx}` : `L${idx - groundIndex + 1}`;
                const el = elevs[idx] ?? 0;
                return (
                  <div key={idx} className="mep-floor-row" data-ground={isGround}>
                    <span className={`mep-badge ${isGround ? "mep-badge-accent" : ""}`}>{code}</span>
                    <input
                      type="text"
                      className="mep-input mep-input-sm"
                      aria-label={tx("Floor name")}
                      defaultValue={f.name}
                      onBlur={(e) => {
                        if (e.target.value !== f.name) updateFloor(idx, { name: e.target.value });
                      }}
                    />
                    <input
                      type="number"
                      step="0.1"
                      min="1"
                      max="20"
                      className="mep-input mep-input-sm mep-mono"
                      aria-label={tx("Floor height (m)")}
                      defaultValue={f.height_m ?? 3.5}
                      onBlur={(e) => {
                        const v = Number(e.target.value);
                        if (v > 0 && v !== f.height_m) updateFloor(idx, { height_m: v });
                      }}
                    />
                    <span className="mep-mono" style={{ fontSize: "var(--fs-xs)", color: "var(--ink-muted)" }}>
                      {`FFL ${el >= 0 ? "+" : ""}${el.toFixed(2)} m`}
                    </span>
                    <div style={{ display: "flex", gap: 4 }}>
                      {!isGround && (
                        <button
                          type="button"
                          className="ot-btn ot-btn-sm"
                          title={tx("Set as ±0.00 m ground datum")}
                          onClick={() => saveBuilding({ ground_index: idx })}
                        >
                          {tx("Datum")}
                        </button>
                      )}
                      {floors.length > 1 && (
                        <button
                          type="button"
                          className="ot-btn ot-btn-sm ot-btn-danger"
                          aria-label={tx("Remove floor")}
                          onClick={() => removeFloor(idx)}
                        >
                          ×
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
          </div>
        </div>

        {/* Design Parameters (SNI / PUIL) */}
        <div className="mep-card">
          <div className="mep-card-title">
            <span>{tx("SNI / PUIL Design Parameters")}</span>
          </div>
          <div className="mep-field-row">
            <div className="mep-field">
              <label>{tx("Occupancy")}</label>
              <select
                className="mep-select mep-select-sm"
                value={settings.occupancy || "private"}
                onChange={(e) => saveSettings({ occupancy: e.target.value })}
              >
                <option value="private">{tx("Private (residential)")}</option>
                <option value="public">{tx("Public (office / commercial)")}</option>
                <option value="assembly">{tx("Assembly (high peak)")}</option>
              </select>
            </div>
            <div className="mep-field">
              <label>{tx("Water feed strategy")}</label>
              <select
                className="mep-select mep-select-sm"
                value={settings.upfeed ? "upfeed" : "downfeed"}
                onChange={(e) => saveSettings({ upfeed: e.target.value === "upfeed" })}
              >
                <option value="downfeed">{tx("Roof-tank gravity downfeed")}</option>
                <option value="upfeed">{tx("Booster pump upfeed")}</option>
              </select>
            </div>
          </div>

          <div className="mep-field-row">
            <div className="mep-field">
              <label>{tx("Rainfall intensity (mm/hr)")}</label>
              <input
                type="number"
                className="mep-input mep-input-sm mep-mono"
                defaultValue={settings.rainfall_mmhr ?? 200}
                onBlur={(e) => saveSettings({ rainfall_mmhr: Number(e.target.value) || 200 })}
              />
            </div>
            <div className="mep-field">
              <label>{tx("Mains pressure head (m)")}</label>
              <input
                type="number"
                step="0.5"
                className="mep-input mep-input-sm mep-mono"
                defaultValue={settings.mainsHead_m ?? 10}
                onBlur={(e) => saveSettings({ mainsHead_m: Number(e.target.value) || 10 })}
              />
            </div>
          </div>

          <div className="mep-field-row">
            <div className="mep-field">
              <label>{tx("Population")}</label>
              <input
                type="number"
                className="mep-input mep-input-sm mep-mono"
                defaultValue={settings.population ?? ""}
                placeholder={tx("Auto")}
                onBlur={(e) => saveSettings({ population: e.target.value === "" ? null : Number(e.target.value) })}
              />
            </div>
            <div className="mep-field">
              <label>{tx("Daily demand basis")}</label>
              <select
                className="mep-select mep-select-sm"
                value={settings.demand_use || ""}
                onChange={(e) => saveSettings({ demand_use: e.target.value || null })}
              >
                {DEMAND_USES.map((du) => (
                  <option key={du.id} value={du.id}>{tx(du.label)}</option>
                ))}
              </select>
            </div>
          </div>

          <div className="mep-field-row">
            <div className="mep-field">
              <label>{tx("Fire hazard class")}</label>
              <select
                className="mep-select mep-select-sm"
                value={settings.fireHazard || "ordinaryHazard1"}
                onChange={(e) => saveSettings({ fireHazard: e.target.value })}
              >
                <option value="lightHazard">{tx("Light Hazard (SNI 03-3989)")}</option>
                <option value="ordinaryHazard1">{tx("Ordinary Hazard Group 1")}</option>
                <option value="ordinaryHazard2">{tx("Ordinary Hazard Group 2")}</option>
                <option value="extraHazard1">{tx("Extra Hazard Group 1")}</option>
              </select>
            </div>
            <div className="mep-field">
              <label>{tx("Ground storage (days)")}</label>
              <input
                type="number"
                step="0.5"
                className="mep-input mep-input-sm mep-mono"
                defaultValue={settings.ground_storage_days ?? 1.0}
                onBlur={(e) => saveSettings({ ground_storage_days: Number(e.target.value) || 1.0 })}
              />
            </div>
          </div>
        </div>
      </div>

      {/* Sheet-to-Floor Assignment & Calibrations */}
      <div className="mep-card">
        <div className="mep-card-title">
          <span>{tx("Sheet-to-Floor Mapping & SI Scale Calibrations")}</span>
        </div>
        {sheets.length === 0 ? (
          <p style={{ margin: 0, fontSize: "var(--fs-s)", color: "var(--ink-muted)" }}>
            {tx("No sheets yet. Upload plans in Documents or import an Architectural IFC.")}
          </p>
        ) : (
          <table className="mep-table">
            <thead>
              <tr>
                <th>{tx("Sheet")}</th>
                <th>{tx("Assigned Floor")}</th>
                <th>{tx("Scale (m/px)")}</th>
                <th>{tx("Scale Source")}</th>
              </tr>
            </thead>
            <tbody>
              {sheets.map((s) => {
                const cal = calibrations.find((c) => c.sheet_id === s.id);
                return (
                  <tr key={s.id}>
                    <td>{s.name || s.id}</td>
                    <td>
                      <select
                        className="mep-select mep-select-sm"
                        style={{ maxWidth: 200 }}
                        value={Number(sheetFloors[s.id] ?? 0)}
                        onChange={(e) =>
                          saveBuilding({ sheet_floors: { ...sheetFloors, [s.id]: Number(e.target.value) } })
                        }
                      >
                        {floors.map((f, idx) => (
                          <option key={idx} value={idx}>{f.name || `L${idx + 1}`}</option>
                        ))}
                      </select>
                    </td>
                    <td className="mep-mono">{cal ? Number(cal.meters_per_pixel).toFixed(6) : tx("Uncalibrated")}</td>
                    <td>
                      <span className={`mep-badge ${cal ? "mep-badge-ok" : "mep-badge-warn"}`}>
                        {cal?.source || tx("missing")}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      {priceModal && (
        <div className="mep-modal-backdrop" role="dialog" aria-modal="true" aria-label={tx("Import Pricelist")}>
          <div className="mep-modal">
            <div className="mep-card-title">
              <span>{tx("Import iSystem Pricelist to Costbook")}</span>
              <button type="button" className="ot-btn ot-btn-sm" onClick={() => setPriceModal(false)}>
                {tx("Close")}
              </button>
            </div>
            <div className="mep-field-row">
              <div className="mep-field">
                <label>{tx("Currency")}</label>
                <select className="mep-select mep-select-sm" value={priceCurrency} onChange={(e) => setPriceCurrency(e.target.value)}>
                  <option value="IDR">{tx("IDR (Rp)")}</option>
                  <option value="USD">{tx("USD ($)")}</option>
                </select>
              </div>
              <div className="mep-field">
                <label>{tx("IDR per USD (optional)")}</label>
                <input className="mep-input mep-input-sm mep-mono" value={priceRate} onChange={(e) => setPriceRate(e.target.value)} />
              </div>
              <div className="mep-field">
                <label>{tx("Vendor")}</label>
                <input className="mep-input mep-input-sm" value={priceVendor} onChange={(e) => setPriceVendor(e.target.value)} />
              </div>
            </div>
            <div className="mep-field">
              <label>{tx("Price JSON (price_key -> unit_price)")}</label>
              <textarea
                rows={8}
                className="mep-input mep-mono"
                style={{ height: "auto", padding: 8 }}
                value={priceText}
                onChange={(e) => setPriceText(e.target.value)}
              />
            </div>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="ot-btn ot-btn-sm" onClick={() => setPriceModal(false)}>{tx("Cancel")}</button>
              <button type="button" className="ot-btn ot-btn-primary ot-btn-sm" onClick={submitPricelist}>{tx("Import Prices")}</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
