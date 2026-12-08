// Interactive View #2 — Mechanical Riser Schematic (zoom/pan SVG viewer from riser_layout).
import { useMemo, useRef, useState } from "react";
import { tx } from "../../i18n/index.js";
import { SERVICE_BY_ID } from "./mepApi.js";

const RISER_FILTERS = [
  { id: "all", label: "All Systems" },
  { id: "cleanWater", label: "Clean Water" },
  { id: "wasteVent", label: "Waste & Vent" },
  { id: "rainwater", label: "Rainwater" },
  { id: "fire", label: "Fire" },
  { id: "hvac", label: "HVAC" },
];

const VIEW_W = 1120;
const VIEW_H = 680;
const MARGIN_L = 130;
const MARGIN_R = 130;
const MARGIN_T = 44;
const MARGIN_B = 40;
const PLOT_W = VIEW_W - MARGIN_L - MARGIN_R;
const PLOT_H = VIEW_H - MARGIN_T - MARGIN_B;

export default function MepRiserTab({
  riserLayout,
  activeSystem = "all",
  onChangeSystem,
  onLocateNode,
  busy = false,
}) {
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [selected, setSelected] = useState(null);
  const dragRef = useRef(null);

  const floors = riserLayout?.floors || [];
  const columns = riserLayout?.columns || [];
  const branches = riserLayout?.branches || [];
  const nodes = riserLayout?.nodes || [];
  const legend = riserLayout?.legend || [];

  const toX = (xn) => MARGIN_L + (Number(xn) || 0.5) * PLOT_W;
  const toY = (yn) => MARGIN_T + (Number(yn) || 0.5) * PLOT_H;

  const nodesById = useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes]);

  function onWheel(e) {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.12 : 0.89;
    setZoom((z) => Math.max(0.5, Math.min(4.5, z * factor)));
  }

  function onPointerDown(e) {
    if (e.button !== 0 && e.button !== 1) return;
    dragRef.current = { x: e.clientX, y: e.clientY, ox: pan.x, oy: pan.y };
  }

  function onPointerMove(e) {
    if (!dragRef.current) return;
    setPan({
      x: dragRef.current.ox + (e.clientX - dragRef.current.x),
      y: dragRef.current.oy + (e.clientY - dragRef.current.y),
    });
  }

  function onPointerUp() {
    dragRef.current = null;
  }

  function resetView() {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  }

  return (
    <div className="mep-stage">
      {/* Filter & Legend Strip */}
      <div className="mep-card" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {RISER_FILTERS.map((f) => (
            <button
              key={f.id}
              type="button"
              className="mep-canvas-tool"
              data-active={activeSystem === f.id}
              disabled={busy}
              onClick={() => onChangeSystem?.(f.id)}
            >
              {tx(f.label)}
            </button>
          ))}
        </div>
        {riserLayout?.feed_note && (
          <span className="mep-badge mep-badge-accent">{riserLayout.feed_note}</span>
        )}
      </div>

      <div style={{ display: "grid", gridTemplateColumns: selected ? "1fr 290px" : "1fr", gap: 12 }}>
        <div
          className="mep-svg-viewport"
          onWheel={onWheel}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerLeave={onPointerUp}
        >
          <div className="mep-svg-toolbar" onPointerDown={(e) => e.stopPropagation()}>
            <button type="button" className="mep-canvas-tool" onClick={() => setZoom((z) => Math.min(4.5, z * 1.2))}>+</button>
            <button type="button" className="mep-canvas-tool" onClick={() => setZoom((z) => Math.max(0.5, z / 1.2))}>−</button>
            <button type="button" className="mep-canvas-tool" onClick={resetView}>{tx("Fit")}</button>
          </div>

          {!riserLayout || (nodes.length === 0 && columns.length === 0 && branches.length === 0) ? (
            <div style={{ padding: 32, textAlign: "center", color: "var(--ink-muted)" }}>
              {tx("No riser network elements for this system yet. Draw runs/risers on the 2D Canvas or import a .mechx.")}
            </div>
          ) : (
            <svg width="100%" height="100%" viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}>
              <g transform={`translate(${pan.x},${pan.y}) scale(${zoom})`}>
                {/* Floor level bands & FFL labels */}
                {floors.map((fl) => {
                  const yTop = toY(fl.band_top_norm);
                  const yBot = toY(fl.band_bottom_norm);
                  const yMid = toY(fl.y_norm);
                  const fanText = (fl.fan_out?.groups || []).slice(0, 4).map((g) => `${g.label}×${g.count}`).join(" · ");
                  return (
                    <g key={fl.index}>
                      <rect
                        x={MARGIN_L}
                        y={yTop}
                        width={PLOT_W}
                        height={Math.max(10, yBot - yTop)}
                        fill={fl.index % 2 === 0 ? "#f8fafc" : "#ffffff"}
                        stroke="#e2e8f0"
                        strokeWidth={0.8}
                      />
                      <line x1={MARGIN_L - 8} y1={yMid} x2={VIEW_W - MARGIN_R + 8} y2={yMid} stroke="#cbd5e1" strokeDasharray="4 4" strokeWidth={1} />
                      <text x={14} y={yMid - 4} fontSize={11} fontWeight={700} fill="#0f172a">
                        {`${fl.level_code || `L${fl.index + 1}`} · ${fl.name}`}
                      </text>
                      <text x={14} y={yMid + 11} fontSize={9.5} fontFamily="Space Mono, monospace" fill="#475569">
                        {fl.ffl_label || `${Number(fl.elevation_m || 0).toFixed(2)} m`}
                      </text>
                      {fanText && (
                        <text x={VIEW_W - MARGIN_R + 12} y={yMid + 3} fontSize={9.5} fill="#475569">
                          {fanText}
                        </text>
                      )}
                    </g>
                  );
                })}

                {/* Horizontal Floor Branches */}
                {branches.map((b) => {
                  const svc = SERVICE_BY_ID[b.service] || {};
                  const color = svc.color || "#1E4FC4";
                  const x1 = toX(b.x1_norm);
                  const x2 = toX(b.x2_norm);
                  const y = toY(b.lane_y_norm ?? b.y1_norm);
                  const isSel = selected?.kind === "edge" && selected.data.id === b.id;
                  return (
                    <g
                      key={b.id}
                      style={{ cursor: "pointer" }}
                      onClick={(e) => {
                        e.stopPropagation();
                        setSelected({ kind: "edge", data: b });
                      }}
                    >
                      <line
                        x1={x1}
                        y1={y}
                        x2={x2}
                        y2={y}
                        stroke={isSel ? "#0ea5e9" : color}
                        strokeWidth={isSel ? 4.5 : 2.5}
                        strokeDasharray={svc.dash ? svc.dash.join(" ") : undefined}
                      />
                      {b.size_label && Math.abs(x2 - x1) > 30 && (
                        <text x={(x1 + x2) / 2} y={y - 5} textAnchor="middle" fontSize={8.5} fontFamily="Space Mono, monospace" fontWeight={700} fill={color}>
                          {b.size_label}
                        </text>
                      )}
                    </g>
                  );
                })}

                {/* Vertical Riser Columns */}
                {columns.map((col) => {
                  const svc = SERVICE_BY_ID[col.service] || {};
                  const color = svc.color || "#1E4FC4";
                  const cx = toX(col.x_norm);
                  const ys = (col.edges || []).flatMap((e) => [toY(e.y1_norm), toY(e.y2_norm)]);
                  const topY = ys.length ? Math.min(...ys) : MARGIN_T;
                  return (
                    <g key={col.riser_id}>
                      <text x={cx} y={Math.max(16, topY - 12)} textAnchor="middle" fontSize={10} fontWeight={700} fontFamily="Space Mono, monospace" fill={color}>
                        {col.riser_id}
                      </text>
                      {(col.edges || []).map((e) => {
                        const y1 = toY(e.y1_norm);
                        const y2 = toY(e.y2_norm);
                        const isSel = selected?.kind === "edge" && selected.data.id === e.id;
                        return (
                          <g
                            key={e.id}
                            style={{ cursor: "pointer" }}
                            onClick={(ev) => {
                              ev.stopPropagation();
                              setSelected({ kind: "edge", data: e });
                            }}
                          >
                            <line
                              x1={cx}
                              y1={y1}
                              x2={cx}
                              y2={y2}
                              stroke={isSel ? "#0ea5e9" : color}
                              strokeWidth={isSel ? 5.5 : 3.4}
                              strokeDasharray={svc.dash ? svc.dash.join(" ") : undefined}
                            />
                            {e.pipe_tag && (
                              <text x={cx + 6} y={(y1 + y2) / 2} fontSize={8.5} fontFamily="Space Mono, monospace" fill="#334155">
                                {e.size_label || e.pipe_tag}
                              </text>
                            )}
                          </g>
                        );
                      })}
                    </g>
                  );
                })}

                {/* Equipment & Terminal Nodes */}
                {nodes.map((n) => {
                  const cx = toX(n.x_norm);
                  const cy = toY(n.y_norm);
                  const isSel = selected?.kind === "node" && selected.data.id === n.id;
                  const isEquip = !!n.component;
                  return (
                    <g
                      key={n.id}
                      style={{ cursor: "pointer" }}
                      onClick={(e) => {
                        e.stopPropagation();
                        setSelected({ kind: "node", data: n });
                      }}
                    >
                      <circle
                        cx={cx}
                        cy={cy}
                        r={isEquip ? 6.5 : 4.2}
                        fill={n.lacks_cleanout ? "#ef4444" : isSel ? "#0ea5e9" : isEquip ? "#0f172a" : "#ffffff"}
                        stroke={isSel ? "#0ea5e9" : "#0f172a"}
                        strokeWidth={1.6}
                      />
                      {(n.tag || isEquip) && (
                        <text x={cx} y={cy - 9} textAnchor="middle" fontSize={8.5} fontWeight={700} fill="#0f172a">
                          {n.tag || n.label}
                        </text>
                      )}
                    </g>
                  );
                })}
              </g>
            </svg>
          )}
        </div>

        {/* Click-to-Inspect Side Card */}
        {selected && (
          <div className="mep-card">
            <div className="mep-card-title">
              <span>{selected.kind === "node" ? selected.data.label : selected.data.pipe_tag || selected.data.id}</span>
              <button type="button" className="ot-btn ot-btn-sm" onClick={() => setSelected(null)}>×</button>
            </div>
            {selected.kind === "node" ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <div className="mep-kv"><span className="mep-kv-label">{tx("Node ID")}</span><span className="mep-kv-val">{selected.data.id}</span></div>
                <div className="mep-kv"><span className="mep-kv-label">{tx("Floor")}</span><span className="mep-kv-val">{`L${(selected.data.floor_index ?? 0) + 1}`}</span></div>
                <div className="mep-kv"><span className="mep-kv-label">{tx("Elevation")}</span><span className="mep-kv-val">{`${selected.data.elevation_m ?? 0} m`}</span></div>
                {selected.data.delivered_kpa != null && (
                  <div className="mep-kv"><span className="mep-kv-label">{tx("Residual pressure")}</span><span className="mep-kv-val">{`${selected.data.delivered_kpa} kPa`}</span></div>
                )}
                {selected.data.detail && <div className="mep-badge mep-badge-accent">{selected.data.detail}</div>}
                {selected.data.lacks_cleanout && <div className="mep-badge mep-badge-danger">{tx("Missing stack-base cleanout")}</div>}
                {selected.data.sheet_id && onLocateNode && (
                  <button
                    type="button"
                    className="ot-btn ot-btn-primary ot-btn-sm"
                    onClick={() => onLocateNode({ sheet_id: selected.data.sheet_id, node_id: selected.data.id })}
                  >
                    {tx("Locate on 2D Plan")}
                  </button>
                )}
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <div className="mep-kv"><span className="mep-kv-label">{tx("Pipe tag")}</span><span className="mep-kv-val">{selected.data.pipe_tag || selected.data.tag || "—"}</span></div>
                <div className="mep-kv"><span className="mep-kv-label">{tx("Size")}</span><span className="mep-kv-val">{selected.data.size_label || "—"}</span></div>
                <div className="mep-kv"><span className="mep-kv-label">{tx("Flow")}</span><span className="mep-kv-val">{`${selected.data.flow_lps ?? 0} L/s`}</span></div>
                <div className="mep-kv"><span className="mep-kv-label">{tx("Velocity")}</span><span className="mep-kv-val">{`${selected.data.velocity_mps ?? 0} m/s`}</span></div>
                <div className="mep-kv"><span className="mep-kv-label">{tx("Length")}</span><span className="mep-kv-val">{`${selected.data.length_m ?? 0} m`}</span></div>
                {selected.data.function && <div className="mep-badge mep-badge-accent">{selected.data.function}</div>}
                {onLocateNode && nodesById.get(selected.data.from_id)?.sheet_id && (
                  <button
                    type="button"
                    className="ot-btn ot-btn-primary ot-btn-sm"
                    onClick={() =>
                      onLocateNode({
                        sheet_id: nodesById.get(selected.data.from_id).sheet_id,
                        edge_id: selected.data.id,
                      })
                    }
                  >
                    {tx("Locate on 2D Plan")}
                  </button>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Legend */}
      {legend.length > 0 && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
          {legend.map((item, idx) => (
            <span key={idx} className="mep-badge" style={{ borderColor: item.color }}>
              <span style={{ width: 8, height: 8, borderRadius: "50%", backgroundColor: item.color }} />
              {`${item.code} · ${item.label_en}`}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
