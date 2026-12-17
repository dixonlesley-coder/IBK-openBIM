// Dedicated MEP Engineering Project Workspace Stage (Building & Standards, Riser Schematic, Electrical SLD, Design Issues).
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { tx } from "../../i18n/index.js";
import { mepApi } from "./mepApi.js";
import MepBuildingTab from "./MepBuildingTab.jsx";
import MepRiserTab from "./MepRiserTab.jsx";
import MepElectricalSldTab from "./MepElectricalSldTab.jsx";
import MepIssuesTab from "./MepIssuesTab.jsx";
import "./mepStyles.css";

const SUBTABS = [
  { id: "building", label: "Building & Standards" },
  { id: "riser", label: "Riser Schematic" },
  { id: "sld", label: "Electrical SLD" },
  { id: "issues", label: "Design Issues & // VERIFY" },
];

export default function MepWorkspaceStage({ id, section = "", onGo }) {
  const nav = useNavigate();
  const [subtab, setSubtab] = useState(() =>
    SUBTABS.some((t) => t.id === section) ? section : "building",
  );
  const [modelPayload, setModelPayload] = useState(null);
  const [solvePayload, setSolvePayload] = useState(null);
  const [riserSystem, setRiserSystem] = useState("all");
  const [highlightPanelId, setHighlightPanelId] = useState(null);
  const [loading, setLoading] = useState(true);
  const [solving, setSolving] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    if (section && SUBTABS.some((t) => t.id === section)) {
      setSubtab(section);
    }
  }, [section]);

  const loadAll = useCallback(
    async (sys = riserSystem) => {
      setErr("");
      try {
        const m = await mepApi.getModel(id);
        setModelPayload(m);
        const s = await mepApi.solve(id, { riser_system: sys });
        setSolvePayload(s);
      } catch (e) {
        setErr(e.message);
      } finally {
        setLoading(false);
      }
    },
    [id, riserSystem],
  );

  useEffect(() => {
    setLoading(true);
    loadAll("all");
  }, [id]); // eslint-disable-line react-hooks/exhaustive-deps

  async function runSolve(sys = riserSystem) {
    setSolving(true);
    setErr("");
    try {
      const s = await mepApi.solve(id, { riser_system: sys });
      setSolvePayload(s);
    } catch (e) {
      setErr(e.message);
    } finally {
      setSolving(false);
    }
  }

  function switchSubtab(nextId) {
    setSubtab(nextId);
    onGo?.("mep", nextId);
  }

  function locateInCanvas({ sheet_id, node_id, edge_id }) {
    const params = new URLSearchParams({ mep: "1" });
    if (sheet_id) params.set("sheet", sheet_id);
    if (node_id) params.set("node", node_id);
    if (edge_id) params.set("edge", edge_id);
    nav(`/projects/${encodeURIComponent(id)}/canvas?${params.toString()}`);
  }

  function locatePanel(panelId) {
    setHighlightPanelId(panelId);
    switchSubtab("sld");
  }

  const issueCount = (solvePayload?.design_issues || []).length;
  const verifyCount = (solvePayload?.design_issues || []).filter((x) => x.is_verify).length;

  return (
    <div className="mep-stage">
      <div className="mep-subtabs">
        <div className="mep-subtab-list" role="tablist" aria-label={tx("MEP Engineering views")}>
          {SUBTABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={subtab === t.id}
              className="mep-subtab"
              data-active={subtab === t.id}
              onClick={() => switchSubtab(t.id)}
            >
              <span>{tx(t.label)}</span>
              {t.id === "issues" && issueCount > 0 && (
                <span className={`mep-badge ${verifyCount > 0 ? "mep-badge-warn" : "mep-badge-accent"}`}>
                  {issueCount}
                </span>
              )}
            </button>
          ))}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <button
            type="button"
            className="ot-btn ot-btn-sm"
            onClick={() => nav(`/projects/${encodeURIComponent(id)}/canvas?mep=1`)}
          >
            {tx("Open 2D MEP Canvas")}
          </button>
          <button
            type="button"
            className="ot-btn ot-btn-sm"
            onClick={() => nav(`/projects/${encodeURIComponent(id)}/canvas?bim=1`)}
          >
            {tx("Open 3D BIM")}
          </button>
          <button
            type="button"
            className="ot-btn ot-btn-primary ot-btn-sm"
            disabled={solving || loading}
            onClick={() => runSolve(riserSystem)}
          >
            {solving ? tx("Solving…") : tx("Re-solve MEP")}
          </button>
        </div>
      </div>

      {err && <div className="mep-badge mep-badge-danger" style={{ padding: "8px 10px" }}>{err}</div>}

      {loading ? (
        <div className="mep-card">{tx("Loading MEP model…")}</div>
      ) : (
        <>
          {subtab === "building" && (
            <MepBuildingTab
              projectId={id}
              rev={modelPayload?.rev}
              mechx={modelPayload?.model}
              calibrations={modelPayload?.calibrations || []}
              onModelUpdated={(m) => {
                setModelPayload(m);
                runSolve(riserSystem);
              }}
              onSolveUpdated={setSolvePayload}
            />
          )}

          {subtab === "riser" && (
            <MepRiserTab
              riserLayout={solvePayload?.riser_layout}
              activeSystem={riserSystem}
              busy={solving}
              onChangeSystem={(sys) => {
                setRiserSystem(sys);
                runSolve(sys);
              }}
              onLocateNode={locateInCanvas}
            />
          )}

          {subtab === "sld" && (
            <MepElectricalSldTab
              projectId={id}
              rev={modelPayload?.rev}
              mechx={modelPayload?.model}
              sldLayout={solvePayload?.electrical_sld_layout}
              highlightPanelId={highlightPanelId}
              onModelUpdated={setModelPayload}
              onSolveUpdated={setSolvePayload}
            />
          )}

          {subtab === "issues" && (
            <MepIssuesTab
              projectId={id}
              rev={modelPayload?.rev}
              mechx={modelPayload?.model}
              solve={solvePayload}
              onModelUpdated={setModelPayload}
              onLocateCanvas={locateInCanvas}
              onLocatePanel={locatePanel}
            />
          )}
        </>
      )}
    </div>
  );
}
