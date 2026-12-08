// Interactive View #4 — Design Issues, // VERIFY Standards Compliance & 3D Clashes + IssueAck Audit Trail.
import { useMemo, useState } from "react";
import { tx } from "../../i18n/index.js";
import { mepApi } from "./mepApi.js";

export default function MepIssuesTab({
  projectId,
  rev,
  mechx,
  solve,
  onModelUpdated,
  onLocateCanvas,
  onLocatePanel,
}) {
  const [filter, setFilter] = useState("all"); // all | warnings | advisories | verify | clashes
  const [onlyUnacked, setOnlyUnacked] = useState(false);
  const [query, setQuery] = useState("");
  const [ackTarget, setAckTarget] = useState(null);
  const [ackAuthor, setAckAuthor] = useState("");
  const [ackNote, setAckNote] = useState("");
  const [clashes, setClashes] = useState([]);
  const [clashBusy, setClashBusy] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const rawIssues = solve?.design_issues || solve?.result?.design_issues || [];
  const compliance = solve?.result?.compliance || [];
  const ackList = mechx?.settings?.acknowledgedIssues || [];
  const ackByKey = useMemo(() => new Map(ackList.map((a) => [a.key, a])), [ackList]);

  const combined = useMemo(() => {
    const clashIssues = clashes.map((c, idx) => ({
      key: c.id || `clash_${idx}`,
      kind: c.kind || c.type || "clash-3d",
      severity: c.severity || "warning",
      is_verify: false,
      is_clash: true,
      sheet_id: c.sheet_id || "",
      node_id: c.node_ids?.[0] || c.node_id || null,
      edge_id: c.edge_ids?.[0] || c.edge_id || null,
      panel_id: null,
      message: c.message || `${c.kind || "Clash"} (${c.overlap_mm ? `${c.overlap_mm} mm` : ""})`,
    }));
    return [...rawIssues, ...clashIssues];
  }, [rawIssues, clashes]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return combined.filter((it) => {
      if (filter === "warnings" && it.severity !== "warning" && it.severity !== "error") return false;
      if (filter === "advisories" && it.severity !== "info") return false;
      if (filter === "verify" && !it.is_verify) return false;
      if (filter === "clashes" && !it.is_clash && !String(it.kind || "").includes("clash")) return false;
      if (onlyUnacked && ackByKey.has(it.key)) return false;
      if (q) {
        const hay = `${it.kind || ""} ${it.key || ""} ${it.message || ""} ${it.sheet_id || ""} ${it.node_id || ""} ${it.edge_id || ""} ${it.panel_id || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [combined, filter, onlyUnacked, query, ackByKey]);

  const warningsGroup = filtered.filter((it) => it.severity === "warning" || it.severity === "error");
  const advisoriesGroup = filtered.filter((it) => it.severity !== "warning" && it.severity !== "error");

  async function runClashCheck() {
    setClashBusy(true);
    setErr("");
    try {
      const res = await mepApi.runClashes(projectId);
      setClashes(res.clashes || res.items || []);
      setFilter("clashes");
    } catch (e) {
      setErr(e.message);
    } finally {
      setClashBusy(false);
    }
  }

  async function saveAcks(nextAcks) {
    setBusy(true);
    setErr("");
    try {
      const updated = await mepApi.putModel(projectId, {
        expected_rev: rev,
        acknowledged_issues: nextAcks,
      });
      onModelUpdated?.(updated);
      setAckTarget(null);
      setAckNote("");
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  }

  function submitAck(key) {
    const today = new Date().toISOString().slice(0, 10);
    const next = [
      ...ackList.filter((a) => a.key !== key),
      { key, author: ackAuthor.trim() || "Engineer", note: ackNote.trim(), date: today },
    ];
    saveAcks(next);
  }

  function revokeAck(key) {
    saveAcks(ackList.filter((a) => a.key !== key));
  }

  function renderIssueRow(it) {
    const ack = ackByKey.get(it.key);
    const sevCls =
      it.severity === "error" || it.severity === "warning"
        ? "mep-badge-warn"
        : "mep-badge-accent";
    const canLocateCanvas = Boolean(it.sheet_id || it.node_id || it.edge_id);
    const canLocatePanel = Boolean(it.panel_id);

    return (
      <div
        key={it.key}
        className="mep-card"
        style={{ padding: "10px 12px", display: "flex", flexDirection: "column", gap: 6 }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <span className={`mep-badge ${sevCls}`}>{it.severity || "info"}</span>
            {it.is_verify && <span className="mep-badge mep-badge-danger">{tx("// VERIFY")}</span>}
            {it.is_clash && <span className="mep-badge mep-badge-danger">{tx("3D Clash")}</span>}
            <strong className="mep-mono" style={{ fontSize: "var(--fs-s)" }}>{it.kind || it.key}</strong>
            {ack && (
              <span className="mep-badge mep-badge-ok">
                {tx("Acked · {{author}} ({{date}})", { author: ack.author || tx("Engineer"), date: ack.date || "" })}
              </span>
            )}
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            {canLocateCanvas && onLocateCanvas && (
              <button
                type="button"
                className="ot-btn ot-btn-sm"
                onClick={() => onLocateCanvas({ sheet_id: it.sheet_id, node_id: it.node_id, edge_id: it.edge_id })}
              >
                {tx("Locate in 2D")}
              </button>
            )}
            {canLocatePanel && onLocatePanel && (
              <button
                type="button"
                className="ot-btn ot-btn-sm"
                onClick={() => onLocatePanel(it.panel_id)}
              >
                {tx("Open Panel")}
              </button>
            )}
            {ack ? (
              <button type="button" className="ot-btn ot-btn-sm" disabled={busy} onClick={() => revokeAck(it.key)}>
                {tx("Revoke Ack")}
              </button>
            ) : (
              <button type="button" className="ot-btn ot-btn-primary ot-btn-sm" onClick={() => setAckTarget(it.key)}>
                {tx("Acknowledge")}
              </button>
            )}
          </div>
        </div>

        {(it.message || it.title || it.detail) && (
          <div style={{ fontSize: "var(--fs-s)", color: "var(--ink-soft)" }}>
            {it.message || it.title || it.detail}
          </div>
        )}

        <div style={{ display: "flex", gap: 10, fontSize: "var(--fs-xs)", color: "var(--ink-muted)" }} className="mep-mono">
          {it.sheet_id && <span>{`sheet:${it.sheet_id}`}</span>}
          {it.node_id && <span>{`node:${it.node_id}`}</span>}
          {it.edge_id && <span>{`edge:${it.edge_id}`}</span>}
          {it.panel_id && <span>{`panel:${it.panel_id}`}</span>}
          {ack?.note && <span style={{ color: "var(--c-positive)" }}>{`note: ${ack.note}`}</span>}
        </div>

        {ackTarget === it.key && (
          <div
            style={{
              display: "flex",
              gap: 6,
              alignItems: "center",
              flexWrap: "wrap",
              paddingTop: 6,
              borderTop: "1px solid var(--ink-faint)",
            }}
          >
            <input
              className="mep-input mep-input-sm"
              style={{ width: 140 }}
              placeholder={tx("Reviewer name")}
              value={ackAuthor}
              onChange={(e) => setAckAuthor(e.target.value)}
            />
            <input
              className="mep-input mep-input-sm"
              style={{ flex: 1, minWidth: 180 }}
              placeholder={tx("Audit note / engineering justification")}
              value={ackNote}
              onChange={(e) => setAckNote(e.target.value)}
            />
            <button type="button" className="ot-btn ot-btn-primary ot-btn-sm" disabled={busy} onClick={() => submitAck(it.key)}>
              {tx("Save Ack")}
            </button>
            <button type="button" className="ot-btn ot-btn-sm" onClick={() => setAckTarget(null)}>
              {tx("Cancel")}
            </button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="mep-stage">
      {/* Compliance Scorecard */}
      {compliance.length > 0 && (
        <div className="mep-grid-3">
          {compliance.map((c, idx) => (
            <div key={idx} className="mep-result-card">
              <div className="mep-result-main">
                <span className="mep-result-headline" style={{ fontSize: "var(--fs-s)" }}>{c.category}</span>
                <span className="mep-result-label">{c.detail}</span>
              </div>
              <span className={`mep-badge ${c.pass ? "mep-badge-ok" : "mep-badge-warn"}`}>
                {c.pass ? tx("PASS") : tx("CHECK")}
              </span>
            </div>
          ))}
        </div>
      )}

      {/* Filter Bar */}
      <div className="mep-card" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {[
            ["all", tx("All ({{n}})", { n: combined.length })],
            ["warnings", tx("Warnings ({{n}})", { n: combined.filter((x) => x.severity === "warning" || x.severity === "error").length })],
            ["advisories", tx("Advisories ({{n}})", { n: combined.filter((x) => x.severity === "info").length })],
            ["verify", tx("// VERIFY ({{n}})", { n: combined.filter((x) => x.is_verify).length })],
            ["clashes", tx("3D Clashes ({{n}})", { n: clashes.length })],
          ].map(([id, lbl]) => (
            <button
              key={id}
              type="button"
              className="mep-canvas-tool"
              data-active={filter === id}
              onClick={() => setFilter(id)}
            >
              {lbl}
            </button>
          ))}
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <label style={{ display: "flex", alignItems: "center", gap: 4, fontSize: "var(--fs-xs)", cursor: "pointer" }}>
            <input type="checkbox" checked={onlyUnacked} onChange={(e) => setOnlyUnacked(e.target.checked)} />
            <span>{tx("Unacknowledged only")}</span>
          </label>
          <input
            className="mep-input mep-input-sm"
            style={{ width: 170 }}
            placeholder={tx("Filter issues…")}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <button type="button" className="ot-btn ot-btn-sm" disabled={clashBusy} onClick={runClashCheck}>
            {clashBusy ? tx("Checking…") : tx("Run 3D Clash Check")}
          </button>
        </div>
      </div>

      {err && <div className="mep-badge mep-badge-danger">{err}</div>}

      {/* Grouped Warnings & Advisories */}
      {warningsGroup.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <strong style={{ fontSize: "var(--fs-s)" }}>{tx("Warnings ({{n}})", { n: warningsGroup.length })}</strong>
          {warningsGroup.map(renderIssueRow)}
        </div>
      )}

      {advisoriesGroup.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <strong style={{ fontSize: "var(--fs-s)" }}>{tx("Advisories & // VERIFY ({{n}})", { n: advisoriesGroup.length })}</strong>
          {advisoriesGroup.map(renderIssueRow)}
        </div>
      )}

      {filtered.length === 0 && (
        <div className="mep-card" style={{ textAlign: "center", color: "var(--ink-muted)" }}>
          {tx("No matching design issues.")}
        </div>
      )}
    </div>
  );
}
