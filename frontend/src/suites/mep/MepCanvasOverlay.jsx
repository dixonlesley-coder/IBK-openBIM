// 2D MEP Canvas Overlay, Interactive Drawing Tools, Symbols & Floating Toolbar.
import { useState, useSyncExternalStore } from "react";
import { tx } from "../../i18n/index.js";
import {
  MEP_SERVICES,
  NODE_COMPONENTS,
  PLUMBING_FIXTURES,
  ROOM_TYPES,
  SERVICE_BY_ID,
  mepActionBridge,
} from "./mepApi.js";
import {
  addMepGridLine,
  addMepRiser,
  addMepRoom,
  addMepRunSegment,
  deleteMepSelection,
  duplicateFloorToTarget,
  nearestEdgePointOnSheet,
  nearestNodeOnSheet,
  nextMepGridLabel,
  nextMepId,
  placeMepElement,
  projectPointToSegment,
  resolveOrCreateNodeOnSheet,
  snapOrthoPoint,
} from "./mepGeometry.js";

export {
  addMepGridLine,
  addMepRiser,
  addMepRoom,
  addMepRunSegment,
  deleteMepSelection,
  duplicateFloorToTarget,
  nearestEdgePointOnSheet,
  nearestNodeOnSheet,
  nextMepGridLabel,
  nextMepId,
  placeMepElement,
  projectPointToSegment,
  resolveOrCreateNodeOnSheet,
  snapOrthoPoint,
};

// ── SVG Symbols & Formatting ────────────────────────────────────────────────

function edgeSizeLabel(edge, sizingRow) {
  if (sizingRow) {
    if (sizingRow.width_mm && sizingRow.height_mm) {
      return `${Math.round(sizingRow.width_mm)}×${Math.round(sizingRow.height_mm)}`;
    }
    if (sizingRow.diameter_mm > 0) {
      const isAir = SERVICE_BY_ID[edge.service]?.isAir;
      return `${isAir ? "Ø" : "DN"}${Math.round(sizingRow.diameter_mm)}`;
    }
  }
  if (edge.size_override_mm > 0) {
    const isAir = SERVICE_BY_ID[edge.service]?.isAir;
    return `${isAir ? "Ø" : "DN"}${Math.round(edge.size_override_mm)}`;
  }
  return "";
}

function nodeBadgeText(n) {
  if (n.component) {
    const c = NODE_COMPONENTS.find((x) => x.id === n.component);
    return c?.short || n.component.slice(0, 3).toUpperCase();
  }
  if (n.fixture) {
    const f = PLUMBING_FIXTURES.find((x) => x.id === n.fixture);
    return f?.short || "FX";
  }
  return "";
}

function renderNodeSymbol(n, z, selected, darkMode) {
  const r = 7 / z;
  const stroke = selected ? "#0ea5e9" : darkMode ? "#f8fafc" : "#0f172a";
  const bg = darkMode ? "#111827" : "#ffffff";
  const comp = n.component;
  const fix = n.fixture;

  if (comp === "roofTank" || comp === "groundTank" || comp === "expansionTank") {
    return (
      <g>
        <rect x={n.x - r * 1.4} y={n.y - r * 1.0} width={r * 2.8} height={r * 2.0} rx={2 / z} fill={bg} stroke="#1E4FC4" strokeWidth={1.8 / z} />
        <path d={`M${n.x - r * 1.1},${n.y + r * 0.2} Q${n.x},${n.y - r * 0.3} ${n.x + r * 1.1},${n.y + r * 0.2}`} fill="none" stroke="#3AA0E5" strokeWidth={1.3 / z} />
      </g>
    );
  }
  if (comp === "pump" || comp === "boosterSet") {
    return (
      <g>
        <circle cx={n.x} cy={n.y} r={r * 1.15} fill={bg} stroke="#1E4FC4" strokeWidth={1.8 / z} />
        <polygon points={`${n.x - r * 0.55},${n.y - r * 0.65} ${n.x + r * 0.85},${n.y} ${n.x - r * 0.55},${n.y + r * 0.65}`} fill="#1E4FC4" />
      </g>
    );
  }
  if (comp === "sprinklerHead") {
    return (
      <g>
        <circle cx={n.x} cy={n.y} r={r * 0.85} fill={bg} stroke="#D93838" strokeWidth={1.6 / z} />
        <path d={`M${n.x - r * 0.6},${n.y - r * 0.6} L${n.x + r * 0.6},${n.y + r * 0.6} M${n.x + r * 0.6},${n.y - r * 0.6} L${n.x - r * 0.6},${n.y + r * 0.6}`} stroke="#D93838" strokeWidth={1.4 / z} />
      </g>
    );
  }
  if (comp === "hydrantBox" || comp === "hoseReel" || comp === "fireExtinguisher" || comp === "fireDeptConnection" || comp === "pillarHydrant") {
    return (
      <g>
        <rect x={n.x - r} y={n.y - r} width={r * 2} height={r * 2} rx={1.5 / z} fill="#D93838" stroke={bg} strokeWidth={1.2 / z} />
        <text x={n.x} y={n.y + 3 / z} textAnchor="middle" fontSize={7.5 / z} fontWeight={700} fill="#ffffff">
          {nodeBadgeText(n)}
        </text>
      </g>
    );
  }
  if (comp === "ahu" || comp === "fcu" || comp === "supplyFan" || comp === "exhaustFan" || comp === "acCassette" || comp === "acSplitWall" || comp === "acDucted") {
    return (
      <g>
        <rect x={n.x - r * 1.3} y={n.y - r * 0.9} width={r * 2.6} height={r * 1.8} rx={2 / z} fill={bg} stroke="#8A7BD8" strokeWidth={1.8 / z} />
        <text x={n.x} y={n.y + 3 / z} textAnchor="middle" fontSize={7.5 / z} fontWeight={700} fill="#5b21b6">
          {nodeBadgeText(n)}
        </text>
      </g>
    );
  }
  if (comp === "supplyDiffuser" || comp === "returnGrille" || comp === "exhaustGrille" || comp === "linearDiffuser") {
    return (
      <g>
        <rect x={n.x - r} y={n.y - r} width={r * 2} height={r * 2} fill={bg} stroke="#8A7BD8" strokeWidth={1.5 / z} />
        <line x1={n.x - r} y1={n.y - r} x2={n.x + r} y2={n.y + r} stroke="#8A7BD8" strokeWidth={1.2 / z} />
        {comp === "supplyDiffuser" && <line x1={n.x + r} y1={n.y - r} x2={n.x - r} y2={n.y + r} stroke="#8A7BD8" strokeWidth={1.2 / z} />}
      </g>
    );
  }
  if (fix) {
    return (
      <g>
        <circle cx={n.x} cy={n.y} r={r * 0.95} fill={bg} stroke="#0e7490" strokeWidth={1.6 / z} />
        <text x={n.x} y={n.y + 3 / z} textAnchor="middle" fontSize={7 / z} fontWeight={700} fill="#0e7490">
          {nodeBadgeText(n)}
        </text>
      </g>
    );
  }
  if (comp) {
    return (
      <g>
        <polygon points={`${n.x},${n.y - r} ${n.x + r},${n.y} ${n.x},${n.y + r} ${n.x - r},${n.y}`} fill={bg} stroke={stroke} strokeWidth={1.5 / z} />
        <text x={n.x} y={n.y + 2.5 / z} textAnchor="middle" fontSize={6.5 / z} fontWeight={700} fill={stroke}>
          {nodeBadgeText(n)}
        </text>
      </g>
    );
  }
  return (
    <circle
      cx={n.x}
      cy={n.y}
      r={(selected ? 5.5 : 3.8) / z}
      fill={selected ? "#0ea5e9" : bg}
      stroke={stroke}
      strokeWidth={1.6 / z}
    />
  );
}

// ── 2D Sheet SVG Overlay ────────────────────────────────────────────────────

export function MepCanvasSvg({
  panelKey,
  scale = 1,
  darkMode = false,
  mechx,
  solve,
  selection,
  hiddenServices,
  draft,
  straightenPreview: straightenPreviewProp,
  interactive = false,
  onSelect,
  onStartDragNode,
}) {
  const bridge = useSyncExternalStore(
    mepActionBridge.subscribe,
    mepActionBridge.getSnapshot,
    mepActionBridge.getSnapshot,
  );
  if (!mechx) return null;
  const z = Math.max(0.1, scale || 1);
  const nodes = mechx.network?.nodes || [];
  const edges = mechx.network?.edges || [];
  const rooms = (mechx.rooms || []).filter((r) => r.sheetId === panelKey);
  const allGrids = mechx.gridLines || mechx.grid_lines || [];
  const sheetGrids = allGrids.filter((g) => g.sheetId === panelKey);
  const sheetMeta = (mechx.sheets || []).find((s) => s.id === panelKey);
  const sheetW = Number(sheetMeta?.w) || 2384;
  const sheetH = Number(sheetMeta?.h) || 1684;
  const nodesById = new Map(nodes.map((n) => [n.id, n]));
  const sheetNodes = nodes.filter((n) => n.sheetId === panelKey);
  const sheetNodeIds = new Set(sheetNodes.map((n) => n.id));
  const sizingMap = solve?.sizing || {};
  const hvacRooms = solve?.hvac?.room_air?.rooms || solve?.result?.hvac_and_hw?.room_air?.rooms || {};
  const activeStraighten = straightenPreviewProp ?? bridge.straightenPreview;

  // Riser endpoints on this sheet
  const riserNodeIds = new Set();
  for (const e of edges) {
    if (e.kind === "riser") {
      if (sheetNodeIds.has(e.from)) riserNodeIds.add(e.from);
      if (sheetNodeIds.has(e.to)) riserNodeIds.add(e.to);
    }
  }

  return (
    <g data-mep-overlay={panelKey} style={{ pointerEvents: interactive ? "auto" : "none" }}>
      {/* Structural Grid Axes & Bubbles */}
      {sheetGrids.map((g) => {
        const isCol = g.axis === "col";
        const sel = selection?.type === "grid" && selection.id === g.id;
        const stroke = sel ? "#0ea5e9" : darkMode ? "#f59e0b" : "#b45309";
        const bubbleFill = sel ? "#0ea5e9" : darkMode ? "#111827" : "#fffbeb";
        const bubbleText = sel ? "#ffffff" : stroke;
        const r = 12 / z;
        const ext = 24 / z;
        const x1 = isCol ? g.pos : -ext;
        const y1 = isCol ? -ext : g.pos;
        const x2 = isCol ? g.pos : sheetW + ext;
        const y2 = isCol ? sheetH + ext : g.pos;
        const bx = isCol ? g.pos : -ext - r;
        const by = isCol ? -ext - r : g.pos;
        return (
          <g key={g.id} data-mep-grid={g.id}>
            <line
              x1={x1}
              y1={y1}
              x2={x2}
              y2={y2}
              stroke={stroke}
              strokeOpacity={sel ? 0.95 : 0.65}
              strokeWidth={(sel ? 2.2 : 1.2) / z}
              strokeDasharray={`${10 / z} ${5 / z} ${2 / z} ${5 / z}`}
              style={{ cursor: interactive ? "pointer" : "default" }}
              onPointerDown={interactive ? (e) => e.stopPropagation() : undefined}
              onClick={interactive ? (e) => { e.stopPropagation(); onSelect?.({ type: "grid", id: g.id }); } : undefined}
            />
            <circle
              cx={bx}
              cy={by}
              r={r}
              fill={bubbleFill}
              stroke={stroke}
              strokeWidth={(sel ? 2.4 : 1.5) / z}
              style={{ cursor: interactive ? "pointer" : "default" }}
              onPointerDown={interactive ? (e) => e.stopPropagation() : undefined}
              onClick={interactive ? (e) => { e.stopPropagation(); onSelect?.({ type: "grid", id: g.id }); } : undefined}
            />
            <text
              x={bx}
              y={by + 3.5 / z}
              textAnchor="middle"
              fontSize={10 / z}
              fontWeight={700}
              fontFamily="Space Mono, monospace"
              fill={bubbleText}
              style={{ pointerEvents: "none" }}
            >
              {g.label}
            </text>
          </g>
        );
      })}

      {/* HVAC Room Areas */}
      {rooms.map((rm) => {
        const x = Math.min(rm.ax, rm.bx);
        const y = Math.min(rm.ay, rm.by);
        const rw = Math.abs(rm.bx - rm.ax);
        const rh = Math.abs(rm.by - rm.ay);
        const sel = selection?.type === "room" && selection.id === rm.id;
        const rSolve = hvacRooms?.[rm.id];
        return (
          <g key={rm.id}>
            <rect
              x={x}
              y={y}
              width={rw}
              height={rh}
              fill="#8A7BD8"
              fillOpacity={sel ? 0.22 : 0.1}
              stroke={sel ? "#0ea5e9" : "#8A7BD8"}
              strokeWidth={(sel ? 3 : 1.6) / z}
              strokeDasharray={`${6 / z} ${4 / z}`}
              style={{ cursor: interactive ? "pointer" : "default" }}
              onPointerDown={interactive ? (e) => e.stopPropagation() : undefined}
              onClick={interactive ? (e) => { e.stopPropagation(); onSelect?.({ type: "room", id: rm.id }); } : undefined}
            />
            {z >= 0.25 && (
              <text
                x={x + 6 / z}
                y={y + 14 / z}
                fontSize={10.5 / z}
                fontWeight={700}
                fill={darkMode ? "#e9d5ff" : "#4c1d95"}
                stroke={darkMode ? "#0b0e14" : "#ffffff"}
                strokeWidth={2.5 / z}
                paintOrder="stroke"
                style={{ pointerEvents: "none" }}
              >
                {rm.name || rm.roomType}
                {rSolve?.airflow_lps ? ` · ${Math.round(rSolve.airflow_lps)} L/s` : ""}
              </text>
            )}
          </g>
        );
      })}

      {/* 10-Service Pipes & Ducts */}
      {edges.map((e) => {
        if (hiddenServices?.has(e.service)) return null;
        if (e.kind === "riser") return null;
        const a = nodesById.get(e.from);
        const b = nodesById.get(e.to);
        if (!a || !b || a.sheetId !== panelKey || b.sheetId !== panelKey) return null;
        const svc = SERVICE_BY_ID[e.service] || MEP_SERVICES[0];
        const sel = selection?.type === "edge" && selection.id === e.id;
        const szRow = sizingMap[e.id];
        const sizeTxt = edgeSizeLabel(e, szRow);
        const mx = (a.x + b.x) / 2;
        const my = (a.y + b.y) / 2;
        const flowFrom = szRow?.flow_from_id === e.to ? b : a;
        const flowTo = flowFrom === a ? b : a;
        const ang = Math.atan2(flowTo.y - flowFrom.y, flowTo.x - flowFrom.x);
        const deg = (ang * 180) / Math.PI;
        const dash = svc.dash ? svc.dash.map((d) => d / z).join(" ") : undefined;
        const strokeW = (sel ? 5 : svc.isAir ? 3.5 : 2.6) / z;

        return (
          <g key={e.id}>
            {sel && (
              <line
                x1={a.x}
                y1={a.y}
                x2={b.x}
                y2={b.y}
                stroke="#0ea5e9"
                strokeOpacity={0.45}
                strokeWidth={9 / z}
                strokeLinecap="round"
                style={{ pointerEvents: "none" }}
              />
            )}
            <line
              x1={a.x}
              y1={a.y}
              x2={b.x}
              y2={b.y}
              stroke={svc.color}
              strokeWidth={strokeW}
              strokeDasharray={dash}
              strokeLinecap="round"
              style={{ pointerEvents: "none" }}
            />
            {interactive && (
              <line
                x1={a.x}
                y1={a.y}
                x2={b.x}
                y2={b.y}
                stroke="transparent"
                strokeWidth={14 / z}
                style={{ cursor: "pointer", pointerEvents: "stroke" }}
                onPointerDown={(ev) => ev.stopPropagation()}
                onClick={(ev) => { ev.stopPropagation(); onSelect?.({ type: "edge", id: e.id }); }}
              />
            )}
            {/* Flow chevron at midpoint */}
            {Math.hypot(b.x - a.x, b.y - a.y) * z > 28 && (
              <g transform={`translate(${mx},${my}) rotate(${deg})`} style={{ pointerEvents: "none" }}>
                <polygon
                  points={`${4 / z},0 ${-3 / z},${-3 / z} ${-3 / z},${3 / z}`}
                  fill={svc.color}
                />
              </g>
            )}
            {/* Sized DN / WxH label */}
            {sizeTxt && z >= 0.35 && Math.hypot(b.x - a.x, b.y - a.y) * z > 36 && (
              <text
                x={mx}
                y={my - 6 / z}
                textAnchor="middle"
                fontSize={9.5 / z}
                fontWeight={700}
                fontFamily="Space Mono, monospace"
                fill={svc.color}
                stroke={darkMode ? "#0b0e14" : "#ffffff"}
                strokeWidth={3 / z}
                paintOrder="stroke"
                style={{ pointerEvents: "none" }}
              >
                {sizeTxt}
              </text>
            )}
          </g>
        );
      })}

      {/* Straighten Runs Dashed Preview */}
      {activeStraighten?.runs?.length > 0 && (
        <g data-mep-straighten-preview={panelKey} style={{ pointerEvents: "none" }}>
          {activeStraighten.runs.map((r) => {
            const edge = edges.find((e) => e.id === r.edge_id);
            const fromN = edge ? nodesById.get(edge.from) : null;
            const toN = edge ? nodesById.get(edge.to) : null;
            const sid = r.sheet_id || fromN?.sheetId;
            if (sid !== panelKey) return null;
            const p0 = r.from_pt || (fromN ? [fromN.x, fromN.y] : null);
            const p1 = r.to_pt || (toN ? [toN.x, toN.y] : null);
            if (!p0 || !p1) return null;
            const color = SERVICE_BY_ID[r.service || edge?.service]?.color || "#0ea5e9";
            return (
              <g key={r.edge_id}>
                <polyline
                  points={`${p0[0]},${p0[1]} ${r.bend_x},${r.bend_y} ${p1[0]},${p1[1]}`}
                  fill="none"
                  stroke="#0ea5e9"
                  strokeWidth={5 / z}
                  strokeOpacity={0.32}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <polyline
                  points={`${p0[0]},${p0[1]} ${r.bend_x},${r.bend_y} ${p1[0]},${p1[1]}`}
                  fill="none"
                  stroke={color}
                  strokeWidth={2.6 / z}
                  strokeDasharray={`${7 / z} ${4 / z}`}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <circle
                  cx={r.bend_x}
                  cy={r.bend_y}
                  r={4.5 / z}
                  fill={darkMode ? "#111827" : "#ffffff"}
                  stroke="#0ea5e9"
                  strokeWidth={2 / z}
                />
              </g>
            );
          })}
        </g>
      )}

      {/* Nodes, Risers, Components, Fixtures */}
      {sheetNodes.map((n) => {
        const sel = selection?.type === "node" && selection.id === n.id;
        const isRiser = riserNodeIds.has(n.id);
        const zOff = Number(n.z_offset_m || 0);
        return (
          <g
            key={n.id}
            style={{ cursor: interactive ? "pointer" : "default" }}
            onPointerDown={
              interactive
                ? (ev) => {
                    ev.stopPropagation();
                    onSelect?.({ type: "node", id: n.id });
                    onStartDragNode?.(n, ev);
                  }
                : undefined
            }
          >
            {isRiser && (
              <circle
                cx={n.x}
                cy={n.y}
                r={10.5 / z}
                fill="none"
                stroke="#0f766e"
                strokeWidth={1.6 / z}
                strokeDasharray={`${3 / z} ${2 / z}`}
              />
            )}
            {sel && (
              <circle
                cx={n.x}
                cy={n.y}
                r={12 / z}
                fill="none"
                stroke="#0ea5e9"
                strokeWidth={2 / z}
              />
            )}
            {renderNodeSymbol(n, z, sel, darkMode)}
            {isRiser && z >= 0.3 && (
              <text
                x={n.x + 11 / z}
                y={n.y - 8 / z}
                fontSize={8.5 / z}
                fontWeight={700}
                fill="#0f766e"
                stroke={darkMode ? "#0b0e14" : "#ffffff"}
                strokeWidth={2.5 / z}
                paintOrder="stroke"
                style={{ pointerEvents: "none" }}
              >
                {`R·L${n.floor + 1}`}
              </text>
            )}
            {Math.abs(zOff) > 1e-3 && z >= 0.35 && (
              <text
                x={n.x}
                y={n.y + 16 / z}
                textAnchor="middle"
                fontSize={8.5 / z}
                fontWeight={700}
                fontFamily="Space Mono, monospace"
                fill="#b45309"
                stroke={darkMode ? "#0b0e14" : "#ffffff"}
                strokeWidth={2.5 / z}
                paintOrder="stroke"
                style={{ pointerEvents: "none" }}
              >
                {`${zOff > 0 ? "+" : ""}${zOff.toFixed(2)}m`}
              </text>
            )}
          </g>
        );
      })}

      {/* Active Drawing Preview */}
      {draft?.sheetId === panelKey && draft.kind === "run" && draft.fromPt && draft.cursorPt && (
        <g style={{ pointerEvents: "none" }}>
          <line
            x1={draft.fromPt.x}
            y1={draft.fromPt.y}
            x2={draft.cursorPt.x}
            y2={draft.cursorPt.y}
            stroke={SERVICE_BY_ID[draft.service]?.color || "#1E4FC4"}
            strokeWidth={2.5 / z}
            strokeDasharray={`${5 / z} ${4 / z}`}
          />
          <circle cx={draft.cursorPt.x} cy={draft.cursorPt.y} r={4 / z} fill="#0ea5e9" />
        </g>
      )}
      {draft?.sheetId === panelKey && draft.kind === "room" && draft.fromPt && draft.cursorPt && (
        <rect
          x={Math.min(draft.fromPt.x, draft.cursorPt.x)}
          y={Math.min(draft.fromPt.y, draft.cursorPt.y)}
          width={Math.abs(draft.cursorPt.x - draft.fromPt.x)}
          height={Math.abs(draft.cursorPt.y - draft.fromPt.y)}
          fill="#8A7BD8"
          fillOpacity={0.18}
          stroke="#8A7BD8"
          strokeWidth={2 / z}
          strokeDasharray={`${5 / z} ${3 / z}`}
          style={{ pointerEvents: "none" }}
        />
      )}
      {draft?.sheetId === panelKey && draft.kind === "grid" && draft.fromPt && draft.cursorPt && (() => {
        const dx = Math.abs(draft.cursorPt.x - draft.fromPt.x);
        const dy = Math.abs(draft.cursorPt.y - draft.fromPt.y);
        const isCol = dy >= dx;
        const lbl = nextMepGridLabel(allGrids, panelKey, isCol ? "col" : "row");
        const ext = 24 / z;
        const r = 12 / z;
        const bx = isCol ? draft.fromPt.x : -ext - r;
        const by = isCol ? -ext - r : draft.fromPt.y;
        return (
          <g style={{ pointerEvents: "none" }}>
            <line
              x1={isCol ? draft.fromPt.x : -ext}
              y1={isCol ? -ext : draft.fromPt.y}
              x2={isCol ? draft.fromPt.x : sheetW + ext}
              y2={isCol ? sheetH + ext : draft.fromPt.y}
              stroke="#0ea5e9"
              strokeWidth={1.8 / z}
              strokeDasharray={`${8 / z} ${4 / z}`}
            />
            <circle cx={bx} cy={by} r={r} fill="#0ea5e9" fillOpacity={0.2} stroke="#0ea5e9" strokeWidth={1.6 / z} />
            <text
              x={bx}
              y={by + 3.5 / z}
              textAnchor="middle"
              fontSize={10 / z}
              fontWeight={700}
              fontFamily="Space Mono, monospace"
              fill="#0ea5e9"
            >
              {lbl}
            </text>
          </g>
        );
      })()}
    </g>
  );
}

// ── Floating MEP Canvas Toolbar ─────────────────────────────────────────────

export function MepCanvasToolbar({
  tool,
  setTool,
  service,
  setService,
  component,
  setComponent,
  fixture,
  setFixture,
  ortho,
  setOrtho,
  heatmapOn,
  setHeatmapOn,
  riserTargetFloor,
  setRiserTargetFloor,
  floors = [],
  canUndo,
  canRedo,
  onUndo,
  onRedo,
  onSeedFromTakeoff,
  onDuplicateFloor,
  onSolve,
  straightenPreview: straightenPreviewProp,
  onPreviewStraighten,
  onApplyStraighten,
  onCancelStraighten,
  busy,
}) {
  const [dupOpen, setDupOpen] = useState(false);
  const [dupFrom, setDupFrom] = useState(0);
  const [dupTo, setDupTo] = useState(Math.min(1, Math.max(0, floors.length - 1)));
  const [roomType, setRoomType] = useState("office");
  void roomType;

  const bridge = useSyncExternalStore(
    mepActionBridge.subscribe,
    mepActionBridge.getSnapshot,
    mepActionBridge.getSnapshot,
  );
  const activeStraighten = straightenPreviewProp ?? bridge.straightenPreview;
  const handlePreviewStraighten = onPreviewStraighten ?? bridge.previewStraighten;
  const handleApplyStraighten = onApplyStraighten ?? bridge.applyStraighten;
  const handleCancelStraighten = onCancelStraighten ?? bridge.cancelStraighten;

  const metersText =
    activeStraighten && activeStraighten.added_elbows > 0
      ? activeStraighten.added_meters != null
        ? `+${Number(activeStraighten.added_meters).toFixed(1)} m`
        : tx("uncalibrated")
      : "";

  return (
    <div
      className="mep-canvas-bar"
      role="toolbar"
      aria-label={tx("MEP engineering tools")}
      onPointerDown={(e) => e.stopPropagation()}
      onMouseDown={(e) => e.stopPropagation()}
    >
      <button type="button" className="mep-canvas-tool" data-active={tool === "select"} onClick={() => setTool("select")}>
        {tx("Select")}
      </button>
      <button type="button" className="mep-canvas-tool" data-active={tool === "run"} onClick={() => setTool("run")}>
        {tx("Run")}
      </button>
      <button type="button" className="mep-canvas-tool" data-active={tool === "riser"} onClick={() => setTool("riser")} title={tx("Place vertical riser (R)")}>
        {tx("Riser (R)")}
      </button>
      <button type="button" className="mep-canvas-tool" data-active={tool === "component"} onClick={() => setTool("component")}>
        {tx("Component")}
      </button>
      <button type="button" className="mep-canvas-tool" data-active={tool === "room"} onClick={() => setTool("room")}>
        {tx("Room")}
      </button>
      <button
        type="button"
        className="mep-canvas-tool"
        data-active={tool === "grid"}
        onClick={() => setTool("grid")}
        title={tx("Place structural gridline (A)")}
      >
        {tx("Grid (A)")}
      </button>

      <select
        className="mep-select mep-select-sm"
        style={{ width: 132 }}
        aria-label={tx("MEP service")}
        value={service}
        onChange={(e) => setService(e.target.value)}
      >
        {MEP_SERVICES.map((s) => (
          <option key={s.id} value={s.id}>
            {`${s.code} · ${tx(s.label)}`}
          </option>
        ))}
      </select>

      {tool === "riser" && floors.length > 1 && (
        <select
          className="mep-select mep-select-sm"
          style={{ width: 110 }}
          aria-label={tx("Riser target floor")}
          value={riserTargetFloor}
          onChange={(e) => setRiserTargetFloor(Number(e.target.value))}
        >
          {floors.map((f, idx) => (
            <option key={idx} value={idx}>
              {`→ ${f.name || `L${idx + 1}`}`}
            </option>
          ))}
        </select>
      )}

      {tool === "component" && (
        <select
          className="mep-select mep-select-sm"
          style={{ width: 148 }}
          aria-label={tx("Component or fixture")}
          value={fixture ? `fix:${fixture}` : `comp:${component}`}
          onChange={(e) => {
            const v = e.target.value;
            if (v.startsWith("fix:")) {
              setFixture(v.slice(4));
              setComponent("");
            } else {
              setComponent(v.slice(5));
              setFixture("");
            }
          }}
        >
          <optgroup label={tx("Equipment & Components")}>
            {NODE_COMPONENTS.map((c) => (
              <option key={c.id} value={`comp:${c.id}`}>
                {tx(c.label)}
              </option>
            ))}
          </optgroup>
          <optgroup label={tx("Plumbing Fixtures")}>
            {PLUMBING_FIXTURES.map((f) => (
              <option key={f.id} value={`fix:${f.id}`}>
                {tx(f.label)}
              </option>
            ))}
          </optgroup>
        </select>
      )}

      <button type="button" className="mep-canvas-tool" data-active={ortho} onClick={() => setOrtho((v) => !v)} title={tx("Orthogonal snap (O)")}>
        {tx("Ortho (O)")}
      </button>
      <button type="button" className="mep-canvas-tool" data-active={heatmapOn} onClick={() => setHeatmapOn((v) => !v)}>
        {tx("Heatmap")}
      </button>
      <button
        type="button"
        className="mep-canvas-tool"
        data-active={!!activeStraighten}
        disabled={busy || !handlePreviewStraighten}
        onClick={() => handlePreviewStraighten?.()}
        title={tx("Preview straightening off-square runs")}
      >
        {tx("Straighten Runs")}
      </button>

      <button type="button" className="mep-canvas-tool" disabled={!canUndo} onClick={onUndo} title={tx("Undo MEP edit")}>
        {tx("Undo")}
      </button>
      <button type="button" className="mep-canvas-tool" disabled={!canRedo} onClick={onRedo} title={tx("Redo MEP edit")}>
        {tx("Redo")}
      </button>

      {floors.length > 1 && (
        <div style={{ position: "relative" }}>
          <button type="button" className="mep-canvas-tool" onClick={() => setDupOpen((v) => !v)}>
            {tx("Copy floor")}
          </button>
          {dupOpen && (
            <div
              className="mep-card"
              style={{ position: "absolute", top: 32, right: 0, width: 220, zIndex: 30 }}
            >
              <div className="mep-field">
                <label>{tx("From floor")}</label>
                <select className="mep-select mep-select-sm" value={dupFrom} onChange={(e) => setDupFrom(Number(e.target.value))}>
                  {floors.map((f, i) => (
                    <option key={i} value={i}>{f.name || `L${i + 1}`}</option>
                  ))}
                </select>
              </div>
              <div className="mep-field" style={{ marginTop: 6 }}>
                <label>{tx("To floor")}</label>
                <select className="mep-select mep-select-sm" value={dupTo} onChange={(e) => setDupTo(Number(e.target.value))}>
                  {floors.map((f, i) => (
                    <option key={i} value={i}>{f.name || `L${i + 1}`}</option>
                  ))}
                </select>
              </div>
              <div style={{ display: "flex", gap: 6, marginTop: 8 }}>
                <button
                  type="button"
                  className="ot-btn ot-btn-primary ot-btn-sm"
                  onClick={() => {
                    onDuplicateFloor?.(dupFrom, dupTo);
                    setDupOpen(false);
                  }}
                >
                  {tx("Duplicate")}
                </button>
                <button type="button" className="ot-btn ot-btn-sm" onClick={() => setDupOpen(false)}>
                  {tx("Cancel")}
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      <button type="button" className="mep-canvas-tool" disabled={busy} onClick={onSeedFromTakeoff}>
        {tx("Seed from Takeoff")}
      </button>
      <button type="button" className="ot-btn ot-btn-primary ot-btn-sm" disabled={busy} onClick={onSolve}>
        {busy ? tx("Solving…") : tx("Solve MEP")}
      </button>

      {activeStraighten && (
        <div
          className="mep-straighten-bar"
          role="region"
          aria-label={tx("Straighten runs preview")}
          style={{
            flexBasis: "100%",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            paddingTop: 5,
            marginTop: 2,
            borderTop: "1px solid var(--ink-faint)",
            fontSize: "var(--fs-xs)",
          }}
        >
          <span className="mep-mono" style={{ fontWeight: 600 }}>
            {activeStraighten.added_elbows > 0
              ? tx("{{meters}} · +{{n}} elbows · Enter=Apply · Esc=Cancel", {
                  meters: metersText,
                  n: activeStraighten.added_elbows,
                })
              : tx("All runs are already square (nothing to straighten).")}
          </span>
          <div style={{ display: "flex", gap: 6 }}>
            {activeStraighten.added_elbows > 0 && (
              <button
                type="button"
                className="ot-btn ot-btn-primary ot-btn-sm"
                disabled={busy}
                onClick={() => handleApplyStraighten?.()}
              >
                {tx("Apply")}
              </button>
            )}
            <button
              type="button"
              className="ot-btn ot-btn-sm"
              onClick={() => handleCancelStraighten?.()}
            >
              {activeStraighten.added_elbows > 0 ? tx("Cancel") : tx("Close")}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

export { ROOM_TYPES };
