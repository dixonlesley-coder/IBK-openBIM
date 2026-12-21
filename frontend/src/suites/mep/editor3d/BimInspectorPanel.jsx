import { useEffect, useState } from "react";
import { tx } from "../../../i18n/index.js";
import { S } from "../../../lib/ui.js";
import { SERVICE_LABELS } from "../../../lib/scene3dMep.js";

export function bimKindLabel(kind, subtype = "") {
  if (kind === "landscape" && subtype) {
    switch (String(subtype).toLowerCase()) {
      case "road": return tx("Road");
      case "driveway": return tx("Driveway / Ramp");
      case "parking": return tx("Parking Area");
      case "sidewalk": return tx("Sidewalk");
      case "curb": return tx("Curb (Kanstin)");
      case "drainage": return tx("Drainage (U-Ditch)");
      case "terrace": return tx("Amphitheater / Terrace");
      case "retaining_wall": return tx("Retaining Wall");
      case "road_marking": return tx("Road / Court Marking");
      case "court": return tx("Sports Court");
      case "hoop": return tx("Sports Equipment");
      case "garden": return tx("Garden / Planter");
      case "paving": return tx("Paving");
      case "lawn": return tx("Lawn");
      case "tree": return tx("Tree");
      default: break;
    }
  }
  switch (kind) {
    case "wall": return tx("Wall");
    case "column": return tx("Column");
    case "beam": return tx("Beam");
    case "tie_beam": return tx("Tie Beam");
    case "footing": return tx("Footing");
    case "slab": return tx("Slab");
    case "stair": return tx("Stair");
    case "roof": return tx("Roof");
    case "landscape": return tx("Landscape");
    case "covering": return tx("Finish Covering");
    default: return tx("BIM Element");
  }
}

export function siteBuildingLabel(building) {
  switch (String(building || "").toLowerCase()) {
    case "canteen": return tx("Kantin / Canteen");
    case "canopy": return tx("Kanopi & Pergola / Canopy");
    case "guardhouse": return tx("Pos Jaga / Guardhouse");
    case "utility": return tx("Ruang Utilitas / Utility Building");
    case "fence": return tx("Pagar & Portal / Fence & Portal");
    case "road": return tx("Roads & Circulation");
    case "drainage": return tx("Drainage (U-Ditch)");
    case "site_infra": return tx("Site Infrastructure");
    case "main": return tx("Main Building");
    default: return String(building || "");
  }
}

export function finishCategoryLabel(category) {
  switch (String(category || "").toLowerCase()) {
    case "floor_ceramic": return tx("Floor Ceramic");
    case "floor_stone": return tx("Floor Stone");
    case "floor_wood_vinyl": return tx("Wood / Vinyl Floor");
    case "floor_epoxy": return tx("Epoxy Floor");
    case "wall_ceramic": return tx("Wall Ceramic");
    case "wall_paint": return tx("Paint");
    case "wall_panel": return tx("Wall Panel");
    case "ceiling": return tx("Ceiling");
    case "skirting": return tx("Skirting");
    case "waterproofing": return tx("Waterproofing");
    default: return tx("Finish Covering");
  }
}

export function bimDisciplineLabel(discipline) {
  switch (discipline) {
    case "structural": return tx("Structural");
    case "mep": return tx("MEP");
    default: return tx("Architectural");
  }
}

export function formatSourceSheetLabel(rawSheet, bimModel) {
  const s = String(rawSheet || "").trim();
  if (!s) return "";
  const aligns = bimModel?.sheet_alignments;
  if (aligns && typeof aligns === "object") {
    const entry = aligns[s] || aligns[s.replace(/#1$/, "")];
    const sno = String(entry?.sheet_no || "").trim();
    const stitle = String(entry?.sheet_title || "").trim();
    if (sno && stitle) return `${sno} · ${stitle}`;
    if (sno) return sno;
  }
  const pageMatch = s.match(/#(\d+)$/);
  const pageTag = pageMatch && Number(pageMatch[1]) > 1 ? ` · p.${pageMatch[1]}` : "";
  const cleaned = s
    .replace(/#\d+$/, "")
    .replace(/\.(?:cad|pdf|dxf|dwg)$/i, "")
    .replace(/_/g, " ")
    .trim();
  return `${cleaned || s}${pageTag}`;
}

function formatElev(elevM) {
  const n = Number(elevM);
  if (!Number.isFinite(n)) return "";
  const sign = n >= 0 ? "+" : "";
  return `${sign}${n.toFixed(2)}m`;
}

function resolveFloorDisplay(el, displayFloors) {
  const fl = displayFloors.find((f) => f.index === el.floorIndex);
  const name = el.floorName || fl?.name || `Level ${(el.floorIndex ?? 0) + 1}`;
  const elev = fl ? formatElev(fl.elevationM) : "";
  return elev ? `${name} (${elev})` : name;
}

function resolveWallMetrics(el) {
  const lengthM = Number(el.lengthM || 0);
  const heightM = Number(el.heightM || 0);
  const thicknessM = Number(el.thicknessM || 0);
  const grossAreaM2 =
    Number.isFinite(Number(el.grossAreaM2))
      ? Number(el.grossAreaM2)
      : lengthM * heightM;
  const openingsAreaM2 =
    Number.isFinite(Number(el.openingsAreaM2))
      ? Number(el.openingsAreaM2)
      : (Array.isArray(el.openings)
          ? el.openings.reduce((acc, op) => acc + Number(op.widthM || 0) * Number(op.heightM || 0), 0)
          : 0);
  const netAreaM2 =
    Number.isFinite(Number(el.netAreaM2))
      ? Number(el.netAreaM2)
      : Math.max(0, grossAreaM2 - openingsAreaM2);
  const volumeM3 =
    Number.isFinite(Number(el.volumeM3))
      ? Number(el.volumeM3)
      : netAreaM2 * thicknessM;
  return { lengthM, heightM, thicknessM, grossAreaM2, openingsAreaM2, netAreaM2, volumeM3 };
}

function resolveStructMetrics(el) {
  const wM = Number(el.widthM || 0);
  const dM = Number(el.depthM || 0);
  const lenM = Number(el.lengthM || 0);
  const hM = Number(el.heightM || 0);
  const tM = Number(el.thicknessM || 0);
  const rawArea = Number(el.netAreaM2 ?? el.grossAreaM2 ?? el.areaM2);
  let areaM2 = Number.isFinite(rawArea) && rawArea > 0 ? rawArea : 0;
  let volumeM3 = Number(el.volumeM3);
  if (!Number.isFinite(volumeM3) || volumeM3 <= 0) {
    if (el.kind === "column") volumeM3 = wM * dM * hM;
    else if (el.kind === "beam" || el.kind === "tie_beam") volumeM3 = wM * dM * lenM;
    else if (el.kind === "footing") volumeM3 = wM * lenM * dM;
    else if (el.kind === "slab" || el.kind === "roof" || el.kind === "landscape") volumeM3 = areaM2 * tM;
    else volumeM3 = 0;
  }
  if (!areaM2) {
    if (el.kind === "column") areaM2 = wM * dM;
    else if (el.kind === "beam" || el.kind === "tie_beam") areaM2 = wM * lenM;
    else if (el.kind === "footing") areaM2 = wM * lenM;
  }
  return { wM, dM, lenM, hM, tM, areaM2, volumeM3 };
}

function resolveRoomText(el) {
  const raw = el.raw || {};
  const adj = Array.isArray(el.adjacentRooms) && el.adjacentRooms.length
    ? el.adjacentRooms
    : Array.isArray(raw.adjacent_rooms) && raw.adjacent_rooms.length
      ? raw.adjacent_rooms
      : [];
  const cleanedAdj = adj.map((r) => String(r || "").trim()).filter(Boolean);
  if (cleanedAdj.length > 0) return cleanedAdj.join(" / ");
  const single = String(el.room || raw.room || "").trim();
  return single || "";
}

function resolveMaterialText(el) {
  const raw = el.raw || {};
  return String(el.material || raw.material || raw.finish || "").trim();
}

function KpiCard({ label, value, unit }) {
  return (
    <div
      style={{
        padding: "7px 8px",
        background: "var(--surface-pop)",
        border: "1px solid var(--ink-faint)",
        borderRadius: "var(--r-1)",
        display: "flex",
        flexDirection: "column",
        gap: 2,
        minWidth: 0,
      }}
    >
      <span
        style={{
          fontSize: 9.5,
          fontFamily: "var(--f-mono)",
          letterSpacing: "0.06em",
          textTransform: "uppercase",
          color: "var(--ink-muted)",
          whiteSpace: "nowrap",
          overflow: "hidden",
          textOverflow: "ellipsis",
        }}
      >
        {label}
      </span>
      <div
        style={{
          fontFamily: "var(--f-mono)",
          fontVariantNumeric: "tabular-nums",
          fontSize: 13.5,
          fontWeight: 700,
          color: "var(--ink)",
          whiteSpace: "nowrap",
          overflow: "hidden",
          textOverflow: "ellipsis",
        }}
      >
        {value}
        {unit && (
          <span style={{ fontSize: 10.5, fontWeight: 500, color: "var(--ink-muted)", marginLeft: 3 }}>
            {unit}
          </span>
        )}
      </div>
    </div>
  );
}

function MetaRow({ label, children, title }) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "92px minmax(0, 1fr)",
        gap: 8,
        alignItems: "start",
        padding: "5px 0",
        borderBottom: "1px solid var(--divider-soft)",
        fontSize: 11.5,
      }}
    >
      <span style={{ color: "var(--ink-muted)", fontSize: 11, lineHeight: 1.35 }}>{label}</span>
      <div
        title={title}
        style={{
          color: "var(--ink)",
          textAlign: "right",
          wordBreak: "break-word",
          lineHeight: 1.35,
          fontFamily: "var(--f-mono)",
          fontSize: 11,
        }}
      >
        {children}
      </div>
    </div>
  );
}

export default function BimInspectorPanel({
  bimModel,
  bimSceneData,
  displayFloors,
  finishesRollup,
  selectedBimEl,
  selectedRoom,
  selectedNode,
  selectedEdge,
  selectedClash,
  attachedFinishes,
  bimDraft,
  setBimDraft,
  busy,
  projectId,
  isolateBimId,
  ghostOthersId,
  moveGizmoEnabled,
  onToggleIsolate,
  onToggleGhostOthers,
  onToggleMoveGizmo,
  onFocusPoint,
  onSaveBimDraft,
  onDeleteBimElement,
  onSelectElement,
  onApplyNodeZOffset,
  onDeleteNode,
  onSplitEdge,
  onDeleteEdge,
  btnStyle,
  inputStyle,
}) {
  const [editOpen, setEditOpen] = useState(false);

  // Collapse Edit Properties accordion whenever selection changes
  useEffect(() => {
    setEditOpen(false);
  }, [selectedBimEl?.id]);

  // Empty-state summary metrics
  const allBimEls = bimSceneData?.allElements || [];
  const wallEls = allBimEls.filter((e) => e.kind === "wall" && !e.isCovering);
  const totalWallAreaM2 = wallEls.reduce((acc, w) => acc + resolveWallMetrics(w).netAreaM2, 0);
  const structCount = bimSceneData?.counts?.structural ?? 0;

  const isSelectedIsolated = Boolean(selectedBimEl && isolateBimId === selectedBimEl.id);
  const isSelectedGhosted = Boolean(selectedBimEl && ghostOthersId === selectedBimEl.id);

  // ── 1. Finish Covering Inspector ────────────────────────────────────────────
  if (selectedBimEl && selectedBimEl.isCovering) {
    return (
      <div data-finish-inspector="1" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
          <span
            style={{
              width: 14,
              height: 14,
              borderRadius: 3,
              backgroundColor: selectedBimEl.colorHex,
              border: "1px solid var(--ink-faint)",
              flexShrink: 0,
            }}
          />
          <div style={{ minWidth: 0, flex: 1 }}>
            <div style={{ fontWeight: 700, fontFamily: "var(--f-mono)", fontSize: 12, overflow: "hidden", textOverflow: "ellipsis" }}>
              {selectedBimEl.materialCode || selectedBimEl.code || selectedBimEl.id}
            </div>
            {selectedBimEl.materialName && selectedBimEl.materialName !== selectedBimEl.materialCode && (
              <div style={{ fontSize: 11, color: "var(--ink-muted)", overflow: "hidden", textOverflow: "ellipsis" }}>
                {selectedBimEl.materialName}
              </div>
            )}
          </div>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
          <span style={{ ...S.chip, fontSize: 10, padding: "1px 6px" }}>
            {finishCategoryLabel(selectedBimEl.category)}
          </span>
          {selectedBimEl.room && (
            <span
              style={{
                ...S.chip,
                fontSize: 10,
                padding: "1px 6px",
                background: "var(--tint-select)",
                borderColor: "var(--cobalt)",
                color: "var(--cobalt)",
              }}
            >
              {selectedBimEl.room}
            </span>
          )}
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
          <KpiCard label={tx("Net Area")} value={Number(selectedBimEl.areaM2 || 0).toFixed(2)} unit="m²" />
          <KpiCard label={tx("Thickness")} value={Number(selectedBimEl.thicknessMm || 0).toFixed(1)} unit="mm" />
          <KpiCard label={tx("Volume")} value={Number(selectedBimEl.volumeM3 || 0).toFixed(3)} unit="m³" />
          <KpiCard
            label={selectedBimEl.subtype === "skirting" || selectedBimEl.category === "skirting" ? tx("Linear") : tx("Height Band")}
            value={
              selectedBimEl.subtype === "skirting" || selectedBimEl.category === "skirting"
                ? Number(selectedBimEl.lengthM || 0).toFixed(2)
                : selectedBimEl.coveringShape === "wall_band" || selectedBimEl.coveringShape === "skirting_poly"
                  ? `${Number(selectedBimEl.zFromM ?? 0).toFixed(2)}–${Number(selectedBimEl.zToM ?? 0).toFixed(2)}`
                  : Number(selectedBimEl.zFromM ?? 0).toFixed(2)
            }
            unit="m"
          />
        </div>

        <div>
          <MetaRow label={tx("Floor")}>{resolveFloorDisplay(selectedBimEl, displayFloors)}</MetaRow>
          <MetaRow label={tx("Room / Zone")}>{selectedBimEl.room || tx("Unassigned")}</MetaRow>
          {Number(selectedBimEl.raw?.drop_ceiling_riser_m) > 0 && (
            <MetaRow label={tx("Drop Riser")}>{`${Number(selectedBimEl.raw.drop_ceiling_riser_m).toFixed(2)} m`}</MetaRow>
          )}
          {Number(selectedBimEl.raw?.upturn_m) > 0 && (
            <MetaRow label={tx("Upturn")}>{`${Number(selectedBimEl.raw.upturn_m).toFixed(2)} m`}</MetaRow>
          )}
          {selectedBimEl.sourceSheet && (
            <MetaRow label={tx("Source Sheet")} title={selectedBimEl.sourceSheet}>
              {formatSourceSheetLabel(selectedBimEl.sourceSheet, bimModel)}
            </MetaRow>
          )}
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
          <button type="button" style={{ ...btnStyle(false), flex: 1 }} onClick={() => onFocusPoint?.(selectedBimEl.center, 4.0)}>
            {tx("Focus")}
          </button>
          <button type="button" style={btnStyle(isSelectedIsolated)} onClick={() => onToggleIsolate?.(selectedBimEl.id)}>
            {tx("Isolate")}
          </button>
          <button type="button" style={btnStyle(isSelectedGhosted)} onClick={() => onToggleGhostOthers?.(selectedBimEl.id)}>
            {tx("Ghost Others")}
          </button>
          {projectId && (
            <button
              type="button"
              style={{ ...btnStyle(false), borderColor: "var(--c-danger)", color: "var(--c-danger)" }}
              disabled={busy}
              onClick={() => onDeleteBimElement?.(selectedBimEl.id)}
            >
              {tx("Delete")}
            </button>
          )}
        </div>
      </div>
    );
  }

  // ── 2. Wall / Structural BIM Element Inspector ──────────────────────────────
  if (selectedBimEl && !selectedBimEl.isCovering && bimDraft) {
    const isWall = selectedBimEl.kind === "wall";
    const isSlab = selectedBimEl.kind === "slab" || selectedBimEl.kind === "roof";
    const isStair = selectedBimEl.kind === "stair";
    const isRoof = selectedBimEl.kind === "roof";
    const isSiteStruct = Boolean(selectedBimEl.siteStructure);
    const slabHoles = selectedBimEl.kind === "slab" && Array.isArray(selectedBimEl.holesM) ? selectedBimEl.holesM : [];
    const slabGrossArea = Number(selectedBimEl.grossAreaM2 ?? 0);
    const slabVoidsArea = Number(selectedBimEl.openingsAreaM2 ?? 0);
    const slabNetArea = Number(selectedBimEl.netAreaM2 ?? slabGrossArea);
    const wallM = isWall ? resolveWallMetrics(selectedBimEl) : null;
    const structM = !isWall ? resolveStructMetrics(selectedBimEl) : null;
    const roomText = resolveRoomText(selectedBimEl);
    const materialText = resolveMaterialText(selectedBimEl);
    const sourceSheetRaw = selectedBimEl.sourceSheet || selectedBimEl.raw?.source_sheet || "";
    const sourceSheetClean = formatSourceSheetLabel(sourceSheetRaw, bimModel);
    const descriptorFinishes = Array.isArray(selectedBimEl.finishes) ? selectedBimEl.finishes : [];
    const inlineFinishes = attachedFinishes?.inline?.length ? attachedFinishes.inline : descriptorFinishes;
    const coveringFinishes = attachedFinishes?.coverings || [];
    const hasFinishes = Boolean(materialText || coveringFinishes.length > 0 || inlineFinishes.length > 0);
    const headerCode = selectedBimEl.code || (isWall ? "W" : selectedBimEl.id);

    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 9 }}>
        {/* Element Header */}
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
            <span style={{ fontWeight: 700, fontFamily: "var(--f-mono)", fontSize: 12, color: "var(--ink)" }}>
              {bimKindLabel(selectedBimEl.kind)} · {headerCode}
            </span>
            <span
              style={{
                fontSize: 10,
                fontFamily: "var(--f-mono)",
                padding: "1px 6px",
                borderRadius: "var(--r-1)",
                background: selectedBimEl.reviewed ? "var(--tint-active)" : "var(--paper-shadow)",
                color: selectedBimEl.reviewed ? "var(--c-positive)" : "var(--c-warning)",
                border: `1px solid ${selectedBimEl.reviewed ? "var(--c-positive)" : "var(--c-warning)"}`,
                flexShrink: 0,
              }}
            >
              {selectedBimEl.reviewed ? tx("Reviewed") : tx("Proposal")}
            </span>
          </div>

          {selectedBimEl.name && (
            <div style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink)", lineHeight: 1.25 }}>
              {selectedBimEl.name}
            </div>
          )}

          <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
            <span style={{ ...S.chip, fontSize: 10, padding: "1px 6px" }}>
              {bimDisciplineLabel(selectedBimEl.discipline)}
            </span>
            {isSiteStruct && (
              <span
                data-site-structure-badge="1"
                style={{
                  ...S.chip,
                  fontSize: 10,
                  padding: "1px 6px",
                  background: "var(--paper-cream)",
                  borderColor: "var(--ink-faint)",
                  color: "var(--ink-soft)",
                }}
              >
                {siteBuildingLabel(selectedBimEl.building) || tx("Site Structure")}
              </span>
            )}
            {(selectedBimEl.rebarCode || selectedBimEl.concreteGrade) && (
              <span
                data-rebar-badge="1"
                style={{
                  ...S.chip,
                  fontSize: 10,
                  padding: "1px 6px",
                  background: "var(--tint-select)",
                  borderColor: "var(--cobalt)",
                  color: "var(--cobalt)",
                }}
              >
                {selectedBimEl.rebarCode
                  ? tx("Rebar: {{code}}", { code: selectedBimEl.rebarCode })
                  : tx("Concrete")}
                {selectedBimEl.concreteGrade ? ` · ${selectedBimEl.concreteGrade}` : ""}
              </span>
            )}
          </div>
        </div>

        {/* 4-Card KPI Grid */}
        {isWall && wallM && (
          <div data-wall-kpi-grid="1" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
            <KpiCard label={tx("Net Area")} value={wallM.netAreaM2.toFixed(2)} unit="m²" />
            <KpiCard label={tx("Height")} value={wallM.heightM.toFixed(2)} unit="m" />
            <KpiCard label={tx("Length")} value={wallM.lengthM.toFixed(2)} unit="m" />
            <KpiCard label={tx("Thickness")} value={Math.round(wallM.thicknessM * 1000)} unit="mm" />
          </div>
        )}

        {!isWall && !isStair && structM && (
          <div data-struct-kpi-grid="1" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
            <KpiCard label={tx("Volume")} value={structM.volumeM3.toFixed(3)} unit="m³" />
            {isSlab ? (
              <KpiCard label={tx("Thickness")} value={Math.round(structM.tM * 1000)} unit="mm" />
            ) : (
              <KpiCard
                label={tx("Section W×D")}
                value={`${Math.round(structM.wM * 1000)}×${Math.round(structM.dM * 1000)}`}
                unit="mm"
              />
            )}
            {selectedBimEl.kind === "column" ? (
              <KpiCard label={tx("Height")} value={structM.hM.toFixed(2)} unit="m" />
            ) : selectedBimEl.kind === "beam" || selectedBimEl.kind === "tie_beam" ? (
              <KpiCard label={tx("Span")} value={structM.lenM.toFixed(2)} unit="m" />
            ) : selectedBimEl.kind === "footing" ? (
              <KpiCard label={tx("Length")} value={structM.lenM.toFixed(2)} unit="m" />
            ) : (
              <KpiCard label={tx("Elevation")} value={Number(selectedBimEl.yTop ?? selectedBimEl.y0 ?? 0).toFixed(2)} unit="m" />
            )}
            <KpiCard label={slabHoles.length > 0 ? tx("Net Area") : tx("Area")} value={structM.areaM2.toFixed(2)} unit="m²" />
          </div>
        )}

        {isStair && (
          <div data-stair-kpi-grid="1" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
            <KpiCard label={tx("Volume")} value={Number(selectedBimEl.volumeM3 || 0).toFixed(3)} unit="m³" />
            <KpiCard label={tx("Rise")} value={Number(selectedBimEl.riseM || 0).toFixed(2)} unit="m" />
            <KpiCard label={tx("Width")} value={Number(selectedBimEl.widthM || 0).toFixed(2)} unit="m" />
            <KpiCard label={tx("Risers")} value={Math.round(Number(selectedBimEl.risers || 0))} />
          </div>
        )}

        {/* Metadata Table */}
        <div style={{ borderTop: "1px solid var(--divider-soft)" }}>
          <MetaRow label={tx("Floor")}>{resolveFloorDisplay(selectedBimEl, displayFloors)}</MetaRow>

          {isWall && (
            <MetaRow label={tx("Room")}>
              {roomText || <span style={{ color: "var(--ink-muted)" }}>{tx("Unassigned")}</span>}
            </MetaRow>
          )}

          {isRoof && (
            <>
              <MetaRow label={tx("Roof Style")}>
                {String(selectedBimEl.roofStyle || "flat").replace(/^\w/, (c) => c.toUpperCase())}
              </MetaRow>
              <MetaRow label={tx("Slope")}>
                {`${Number(selectedBimEl.slopeDeg || 0).toFixed(1)}°`}
              </MetaRow>
            </>
          )}

          {slabHoles.length > 0 && (
            <MetaRow label={tx("Slab Voids")}>
              <span>
                {tx("{{n}} void(s) · Gross {{g}} − Voids {{v}} = Net {{net}} m²", {
                  n: slabHoles.length,
                  g: slabGrossArea.toFixed(2),
                  v: slabVoidsArea.toFixed(2),
                  net: slabNetArea.toFixed(2),
                })}
              </span>
            </MetaRow>
          )}

          {isStair && (
            <>
              <MetaRow label={tx("Flights / Land.")}>
                {`${Array.isArray(selectedBimEl.flights) ? selectedBimEl.flights.length : 1} / ${Array.isArray(selectedBimEl.landings) ? selectedBimEl.landings.length : 0}`}
              </MetaRow>
              <MetaRow label={tx("Tread / Riser")}>
                {`${Math.round(Number(selectedBimEl.treadM || 0) * 1000)} / ${Math.round(Number(selectedBimEl.riserM || 0) * 1000)} mm`}
              </MetaRow>
              <MetaRow label={tx("Run")}>
                {`${Number(selectedBimEl.runM || 0).toFixed(2)} m`}
              </MetaRow>
            </>
          )}

          {isSiteStruct && (
            <MetaRow label={tx("Building")}>
              {siteBuildingLabel(selectedBimEl.building)}
            </MetaRow>
          )}

          <MetaRow label={tx("Source Sheet")} title={sourceSheetRaw || undefined}>
            {sourceSheetClean || <span style={{ color: "var(--ink-muted)" }}>—</span>}
          </MetaRow>

          {isWall && (
            <MetaRow label={tx("Finish / Mat.")}>
              {hasFinishes ? (
                <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 4 }}>
                  {materialText && <span>{materialText}</span>}
                  {(coveringFinishes.length > 0 || inlineFinishes.length > 0) && (
                    <div
                      data-attached-finishes="1"
                      style={{ display: "flex", flexWrap: "wrap", justifyContent: "flex-end", gap: 3 }}
                    >
                      {coveringFinishes.map((cov) => (
                        <button
                          key={cov.id}
                          type="button"
                          onClick={() => {
                            onSelectElement?.({
                              type: "bim",
                              id: cov.id,
                              bimId: cov.id,
                              kind: "covering",
                              discipline: "architectural",
                            });
                            onFocusPoint?.(cov.center, 3.8);
                          }}
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 4,
                            padding: "1px 5px",
                            background: "var(--surface-pop)",
                            border: "1px solid var(--ink-faint)",
                            borderRadius: "var(--r-1)",
                            color: "var(--ink)",
                            cursor: "pointer",
                            fontSize: 10,
                            fontFamily: "var(--f-mono)",
                          }}
                          title={`${finishCategoryLabel(cov.category)} · ${Number(cov.areaM2 || 0).toFixed(2)} m²`}
                        >
                          <span style={{ width: 7, height: 7, borderRadius: 2, backgroundColor: cov.colorHex, flexShrink: 0 }} />
                          <span>{cov.materialCode || cov.code || finishCategoryLabel(cov.category)}</span>
                        </button>
                      ))}
                      {inlineFinishes.map((fin, fidx) => {
                        const label =
                          typeof fin === "string"
                            ? fin
                            : fin.material_code || fin.code || fin.name || finishCategoryLabel(fin.category);
                        return (
                          <span
                            key={label + fidx}
                            style={{
                              padding: "1px 5px",
                              background: "var(--surface-pop)",
                              border: "1px solid var(--ink-faint)",
                              borderRadius: "var(--r-1)",
                              fontSize: 10,
                              fontFamily: "var(--f-mono)",
                            }}
                          >
                            {label}
                            {fin && typeof fin === "object" && fin.area_m2 != null
                              ? ` · ${Number(fin.area_m2).toFixed(1)}m²`
                              : ""}
                          </span>
                        );
                      })}
                    </div>
                  )}
                </div>
              ) : (
                <span style={{ color: "var(--ink-muted)" }}>{tx("Unassigned")}</span>
              )}
            </MetaRow>
          )}

          {isWall && wallM && (
            <MetaRow label={tx("Area Breakdown")}>
              <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 3 }}>
                <span>
                  {tx("Gross {{g}} − Open {{o}} = Net {{n}} m²", {
                    g: wallM.grossAreaM2.toFixed(2),
                    o: wallM.openingsAreaM2.toFixed(2),
                    n: wallM.netAreaM2.toFixed(2),
                  })}
                </span>
                {Array.isArray(selectedBimEl.openings) && selectedBimEl.openings.length > 0 && (
                  <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "flex-end", gap: 3 }}>
                    {selectedBimEl.openings.map((op, oi) => (
                      <span
                        key={op.id || oi}
                        style={{
                          padding: "1px 5px",
                          background: "var(--paper-bright)",
                          border: "1px solid var(--ink-faint)",
                          borderRadius: "var(--r-1)",
                          fontSize: 10,
                          color: "var(--ink-soft)",
                        }}
                      >
                        {op.tag || (op.kind === "window" ? "W" : "D")}{" "}
                        {`${Number(op.widthM || 0).toFixed(2)}×${Number(op.heightM || 0).toFixed(2)}m`}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </MetaRow>
          )}

          {!isWall && (
            <>
              <MetaRow label={tx("Rebar Code")}>
                {selectedBimEl.rebarCode || <span style={{ color: "var(--ink-muted)" }}>—</span>}
              </MetaRow>
              <MetaRow label={tx("Concrete Grade")}>
                {selectedBimEl.concreteGrade || <span style={{ color: "var(--ink-muted)" }}>—</span>}
              </MetaRow>
            </>
          )}
        </div>

        {/* Quick Actions */}
        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
          <button
            type="button"
            style={btnStyle(false)}
            onClick={() => onFocusPoint?.(selectedBimEl.center, 4.5)}
          >
            {tx("Focus")}
          </button>
          <button
            type="button"
            style={btnStyle(isSelectedIsolated)}
            onClick={() => onToggleIsolate?.(selectedBimEl.id)}
          >
            {tx("Isolate")}
          </button>
          <button
            type="button"
            style={btnStyle(isSelectedGhosted)}
            onClick={() => onToggleGhostOthers?.(selectedBimEl.id)}
          >
            {tx("Ghost Others")}
          </button>
          <button
            type="button"
            data-toggle-move-gizmo="1"
            style={btnStyle(moveGizmoEnabled)}
            onClick={() => onToggleMoveGizmo?.()}
            title={tx("Toggle 3D Move Gizmo (G)")}
          >
            {tx("Move (G)")}
          </button>
          <button
            type="button"
            style={{ ...btnStyle(false), borderColor: "var(--c-danger)", color: "var(--c-danger)", marginLeft: "auto" }}
            disabled={busy || !projectId}
            onClick={() => onDeleteBimElement?.(selectedBimEl.id)}
          >
            {tx("Delete")}
          </button>
        </div>

        {/* Collapsible Edit Properties Accordion (collapsed by default) */}
        <div
          data-edit-properties-accordion="1"
          style={{
            border: "1px solid var(--ink-faint)",
            borderRadius: "var(--r-1)",
            background: "var(--paper-cream)",
            overflow: "hidden",
          }}
        >
          <button
            type="button"
            aria-expanded={editOpen}
            onClick={() => setEditOpen((v) => !v)}
            style={{
              width: "100%",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              padding: "6px 9px",
              background: "var(--paper-bright)",
              border: "none",
              borderBottom: editOpen ? "1px solid var(--ink-faint)" : "none",
              color: "var(--ink)",
              fontFamily: "var(--f-mono)",
              fontSize: 10.5,
              letterSpacing: "0.06em",
              textTransform: "uppercase",
              cursor: "pointer",
            }}
          >
            <span>{tx("Edit Properties")}</span>
            <span>{editOpen ? "▾" : "▸"}</span>
          </button>

          {editOpen && (
            <div style={{ padding: "8px 9px", display: "flex", flexDirection: "column", gap: 5 }}>
              <label style={S.kvRow}>
                <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Name")}</span>
                <input
                  type="text"
                  value={bimDraft.name}
                  onChange={(e) => setBimDraft((d) => ({ ...d, name: e.target.value }))}
                  style={{ ...inputStyle, width: 140 }}
                />
              </label>

              <label style={S.kvRow}>
                <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Code")}</span>
                <input
                  type="text"
                  value={bimDraft.code}
                  onChange={(e) => setBimDraft((d) => ({ ...d, code: e.target.value }))}
                  style={{ ...inputStyle, width: 100 }}
                />
              </label>

              <label style={S.kvRow}>
                <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Floor")}</span>
                <select
                  value={bimDraft.floor_index}
                  onChange={(e) => setBimDraft((d) => ({ ...d, floor_index: Number(e.target.value) }))}
                  style={{ ...inputStyle, width: 140 }}
                >
                  {displayFloors.map((f) => (
                    <option key={f.index} value={f.index}>{f.name}</option>
                  ))}
                </select>
              </label>

              <label style={S.kvRow}>
                <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Z Offset (m)")}</span>
                <input
                  type="number"
                  step="0.05"
                  value={bimDraft.z_offset_m}
                  onChange={(e) => setBimDraft((d) => ({ ...d, z_offset_m: e.target.value }))}
                  style={inputStyle}
                />
              </label>

              {(selectedBimEl.kind === "column" || selectedBimEl.kind === "beam" || selectedBimEl.kind === "tie_beam" || selectedBimEl.kind === "footing") && (
                <label style={S.kvRow}>
                  <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Width (m)")}</span>
                  <input
                    type="number"
                    step="0.05"
                    min="0.05"
                    value={bimDraft.width_m}
                    onChange={(e) => setBimDraft((d) => ({ ...d, width_m: e.target.value }))}
                    style={inputStyle}
                  />
                </label>
              )}

              {(selectedBimEl.kind === "column" || selectedBimEl.kind === "beam" || selectedBimEl.kind === "tie_beam" || selectedBimEl.kind === "footing") && (
                <label style={S.kvRow}>
                  <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Depth (m)")}</span>
                  <input
                    type="number"
                    step="0.05"
                    min="0.05"
                    value={bimDraft.depth_m}
                    onChange={(e) => setBimDraft((d) => ({ ...d, depth_m: e.target.value }))}
                    style={inputStyle}
                  />
                </label>
              )}

              {selectedBimEl.kind === "footing" && (
                <label style={S.kvRow}>
                  <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Length (m)")}</span>
                  <input
                    type="number"
                    step="0.05"
                    min="0.1"
                    value={bimDraft.length_m}
                    onChange={(e) => setBimDraft((d) => ({ ...d, length_m: e.target.value }))}
                    style={inputStyle}
                  />
                </label>
              )}

              {(selectedBimEl.kind === "wall" || selectedBimEl.kind === "slab" || selectedBimEl.kind === "roof") && (
                <label style={S.kvRow}>
                  <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Thickness (m)")}</span>
                  <input
                    type="number"
                    step="0.01"
                    min="0.05"
                    value={bimDraft.thickness_m}
                    onChange={(e) => setBimDraft((d) => ({ ...d, thickness_m: e.target.value }))}
                    style={inputStyle}
                  />
                </label>
              )}

              {(selectedBimEl.kind === "wall" || selectedBimEl.kind === "column") && (
                <label style={S.kvRow}>
                  <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Height (m)")}</span>
                  <input
                    type="number"
                    step="0.1"
                    min="0.2"
                    value={bimDraft.height_m}
                    onChange={(e) => setBimDraft((d) => ({ ...d, height_m: e.target.value }))}
                    style={inputStyle}
                  />
                </label>
              )}

              {(selectedBimEl.discipline === "structural" || selectedBimEl.kind === "slab") && (
                <label style={S.kvRow}>
                  <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Concrete Grade")}</span>
                  <input
                    type="text"
                    placeholder={tx("e.g. K-300")}
                    value={bimDraft.concrete_grade}
                    onChange={(e) => setBimDraft((d) => ({ ...d, concrete_grade: e.target.value }))}
                    style={{ ...inputStyle, width: 100 }}
                  />
                </label>
              )}

              <button
                type="button"
                style={{ ...btnStyle(true), width: "100%", marginTop: 4, padding: "5px 8px" }}
                disabled={busy || !projectId}
                onClick={onSaveBimDraft}
              >
                {busy ? tx("Saving…") : tx("Save")}
              </button>
            </div>
          )}
        </div>
      </div>
    );
  }

  // ── 3. Room Inspector ───────────────────────────────────────────────────────
  if (selectedRoom) {
    return (
      <div data-room-inspector="1" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <div style={{ fontWeight: 700, fontFamily: "var(--f-mono)", fontSize: 12.5 }}>
          {selectedRoom.name || selectedRoom.label || selectedRoom.id}
        </div>
        <div style={{ borderTop: "1px solid var(--divider-soft)" }}>
          <MetaRow label={tx("Floor")}>{`F${selectedRoom.floorIndex ?? 0}`}</MetaRow>
          {selectedRoom.area_m2 != null && (
            <MetaRow label={tx("Area")}>{`${Number(selectedRoom.area_m2).toFixed(2)} m²`}</MetaRow>
          )}
        </div>
        {(attachedFinishes.coverings.length > 0 || attachedFinishes.inline.length > 0) && (
          <div style={{ marginTop: 4, display: "flex", flexDirection: "column", gap: 4 }}>
            <div style={S.monoLabel}>{tx("Room Finishes")}</div>
            {attachedFinishes.coverings.map((cov) => (
              <button
                key={cov.id}
                type="button"
                onClick={() => {
                  onSelectElement?.({ type: "bim", id: cov.id, bimId: cov.id, kind: "covering", discipline: "architectural" });
                  onFocusPoint?.(cov.center, 3.8);
                }}
                style={{
                  textAlign: "left",
                  padding: "4px 6px",
                  background: "var(--surface-pop)",
                  border: "1px solid var(--ink-faint)",
                  borderRadius: "var(--r-1)",
                  color: "var(--ink)",
                  cursor: "pointer",
                  fontSize: 11,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 6,
                }}
              >
                <span style={{ display: "flex", alignItems: "center", gap: 5, minWidth: 0 }}>
                  <span style={{ width: 9, height: 9, borderRadius: 2, backgroundColor: cov.colorHex, flexShrink: 0 }} />
                  <span style={{ fontFamily: "var(--f-mono)", fontWeight: 600 }}>{cov.materialCode || cov.code}</span>
                  <span style={{ color: "var(--ink-muted)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {finishCategoryLabel(cov.category)}
                  </span>
                </span>
                <span style={{ fontFamily: "var(--f-mono)", whiteSpace: "nowrap" }}>
                  {`${Number(cov.areaM2 || 0).toFixed(2)} m²`}
                </span>
              </button>
            ))}
            {attachedFinishes.inline.map((fin, fidx) => (
              <div
                key={fin.code || fin.material_code || fidx}
                style={{
                  padding: "4px 6px",
                  background: "var(--surface-pop)",
                  border: "1px solid var(--ink-faint)",
                  borderRadius: "var(--r-1)",
                  fontSize: 11,
                  display: "flex",
                  justifyContent: "space-between",
                }}
              >
                <span style={{ fontFamily: "var(--f-mono)", fontWeight: 600 }}>
                  {fin.material_code || fin.code || finishCategoryLabel(fin.category)}
                </span>
                <span style={{ fontFamily: "var(--f-mono)", color: "var(--ink-muted)" }}>
                  {fin.area_m2 != null ? `${Number(fin.area_m2).toFixed(2)} m²` : finishCategoryLabel(fin.category)}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    );
  }

  // ── 4. MEP Node Inspector ───────────────────────────────────────────────────
  if (selectedNode) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <div style={{ fontWeight: 700, fontFamily: "var(--f-mono)", fontSize: 12.5 }}>{selectedNode.id}</div>
        <div style={{ borderTop: "1px solid var(--divider-soft)" }}>
          <MetaRow label={tx("Floor / Role")}>{`F${selectedNode.floorIndex} · ${selectedNode.role}`}</MetaRow>
          {(selectedNode.component || selectedNode.fixture) && (
            <MetaRow label={tx("Type")}>{selectedNode.component || selectedNode.fixture}</MetaRow>
          )}
          <MetaRow label={tx("Plan (X, Y)")}>
            {`${selectedNode.pos[0].toFixed(2)}, ${selectedNode.pos[2].toFixed(2)} m`}
          </MetaRow>
          <MetaRow label={tx("Base Datum")}>{`${selectedNode.baseElevationM.toFixed(2)} m`}</MetaRow>
          <MetaRow label={tx("Total Z")}>{`${selectedNode.elevationM.toFixed(2)} m`}</MetaRow>
          {selectedNode.pressureKpa !== null && (
            <MetaRow label={tx("Residual P")}>{`${selectedNode.pressureKpa.toFixed(1)} kPa`}</MetaRow>
          )}
        </div>
        <label style={S.kvRow}>
          <span style={{ color: "var(--ink-muted)", fontSize: 11 }}>{tx("Z Offset (m)")}</span>
          <input
            type="number"
            step="0.05"
            value={selectedNode.zOffsetM}
            onChange={(e) => onApplyNodeZOffset?.(selectedNode.id, e.target.value)}
            style={{ ...inputStyle, width: 84 }}
          />
        </label>
        <div style={{ display: "flex", gap: 6, marginTop: 2 }}>
          <button
            type="button"
            style={{ ...btnStyle(false), flex: 1 }}
            onClick={() => onApplyNodeZOffset?.(selectedNode.id, selectedNode.zOffsetM - 0.45)}
            title={tx("Lower node by 0.45 m to duck under structural beam")}
          >
            {tx("Duck -0.45m")}
          </button>
          <button
            type="button"
            style={{ ...btnStyle(false), borderColor: "var(--c-danger)", color: "var(--c-danger)" }}
            onClick={() => onDeleteNode?.(selectedNode.id)}
          >
            {tx("Delete")}
          </button>
        </div>
      </div>
    );
  }

  // ── 5. MEP Edge Inspector ───────────────────────────────────────────────────
  if (selectedEdge) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <div style={{ fontWeight: 700, fontFamily: "var(--f-mono)", fontSize: 12.5 }}>{selectedEdge.id}</div>
        <div style={{ borderTop: "1px solid var(--divider-soft)" }}>
          <MetaRow label={tx("Service")}>
            {`${SERVICE_LABELS[selectedEdge.service]?.name || selectedEdge.service} (${selectedEdge.kind})`}
          </MetaRow>
          <MetaRow label={tx("Length")}>{`${selectedEdge.lengthM.toFixed(2)} m`}</MetaRow>
          <MetaRow label={tx("Size")}>
            {selectedEdge.shape === "rectangular"
              ? `${Math.round(selectedEdge.widthM * 1000)}×${Math.round(selectedEdge.heightM * 1000)} mm`
              : `DN ${Math.round(selectedEdge.diameterMm || selectedEdge.outerDiameterM * 1000)} mm`}
          </MetaRow>
          {selectedEdge.flowLps !== null && (
            <MetaRow label={tx("Flow / Vel")}>
              {`${Number(selectedEdge.flowLps).toFixed(2)} L/s · ${Number(selectedEdge.velocityMps || 0).toFixed(2)} m/s`}
            </MetaRow>
          )}
        </div>
        <div style={{ display: "flex", gap: 6, marginTop: 2 }}>
          <button type="button" style={{ ...btnStyle(false), flex: 1 }} onClick={() => onSplitEdge?.(selectedEdge)}>
            {tx("Split / Tee")}
          </button>
          <button
            type="button"
            style={{ ...btnStyle(false), borderColor: "var(--c-danger)", color: "var(--c-danger)" }}
            onClick={() => onDeleteEdge?.(selectedEdge.id)}
          >
            {tx("Delete")}
          </button>
        </div>
      </div>
    );
  }

  // ── 6. Clash Inspector ──────────────────────────────────────────────────────
  if (selectedClash) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <div style={{ fontWeight: 700, color: "var(--c-danger)", fontSize: 12.5 }}>{selectedClash.title}</div>
        <div style={{ fontSize: 11.5, color: "var(--ink-soft)" }}>{selectedClash.message}</div>
        <div style={{ borderTop: "1px solid var(--divider-soft)" }}>
          <MetaRow label={tx("Overlap")}>{`${Math.round(selectedClash.overlapMm)} mm`}</MetaRow>
        </div>
        <button type="button" style={btnStyle(false)} onClick={() => onFocusPoint?.(selectedClash.pos, 3.0)}>
          {tx("Focus Camera")}
        </button>
      </div>
    );
  }

  // ── 7. Empty State: Model Summary Card + Finishes Rollup ───────────────────
  return (
    <div data-bim-empty-inspector="1" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
        <KpiCard label={tx("Storeys")} value={displayFloors.length} />
        <KpiCard label={tx("Arch Walls")} value={wallEls.length} />
        <KpiCard label={tx("Structural")} value={structCount} />
        <KpiCard label={tx("Total Wall Area")} value={totalWallAreaM2.toFixed(1)} unit="m²" />
      </div>

      <div
        style={{
          padding: "9px 10px",
          background: "var(--paper-cream)",
          border: "1px dashed var(--ink-faint)",
          borderRadius: "var(--r-1)",
          fontSize: 11.5,
          color: "var(--ink-muted)",
          lineHeight: 1.45,
        }}
      >
        {tx("Click any wall, column, beam, or slab to inspect")}
      </div>

      {finishesRollup?.count > 0 && (
        <div
          data-bim-finishes-rollup="1"
          style={{
            padding: "8px 9px",
            background: "var(--surface-pop)",
            border: "1px solid var(--ink-faint)",
            borderRadius: "var(--r-1)",
            display: "flex",
            flexDirection: "column",
            gap: 4,
          }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span style={S.monoLabel}>{tx("Finishes Rollup ({{n}})", { n: finishesRollup.count })}</span>
            <span style={{ ...S.monoReadout, fontSize: 11 }}>{`${finishesRollup.totalVolumeM3.toFixed(3)} m³`}</span>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 2, marginTop: 2, fontSize: 11 }}>
            <div style={S.kvRow}>
              <span style={{ color: "var(--ink-muted)" }}>{tx("Ceramic")}</span>
              <span style={S.monoReadout}>{`${finishesRollup.ceramicM2.toFixed(2)} m²`}</span>
            </div>
            <div style={S.kvRow}>
              <span style={{ color: "var(--ink-muted)" }}>{tx("Paint")}</span>
              <span style={S.monoReadout}>{`${finishesRollup.paintM2.toFixed(2)} m²`}</span>
            </div>
            <div style={S.kvRow}>
              <span style={{ color: "var(--ink-muted)" }}>{tx("Wall Panel")}</span>
              <span style={S.monoReadout}>{`${finishesRollup.panelM2.toFixed(2)} m²`}</span>
            </div>
            <div style={S.kvRow}>
              <span style={{ color: "var(--ink-muted)" }}>{tx("Ceiling")}</span>
              <span style={S.monoReadout}>{`${finishesRollup.ceilingM2.toFixed(2)} m²`}</span>
            </div>
            {finishesRollup.floorOtherM2 > 0 && (
              <div style={S.kvRow}>
                <span style={{ color: "var(--ink-muted)" }}>{tx("Other Floor")}</span>
                <span style={S.monoReadout}>{`${finishesRollup.floorOtherM2.toFixed(2)} m²`}</span>
              </div>
            )}
            {finishesRollup.waterproofingM2 > 0 && (
              <div style={S.kvRow}>
                <span style={{ color: "var(--ink-muted)" }}>{tx("Waterproofing")}</span>
                <span style={S.monoReadout}>{`${finishesRollup.waterproofingM2.toFixed(2)} m²`}</span>
              </div>
            )}
            {finishesRollup.skirtingM > 0 && (
              <div style={S.kvRow}>
                <span style={{ color: "var(--ink-muted)" }}>{tx("Skirting")}</span>
                <span style={S.monoReadout}>{`${finishesRollup.skirtingM.toFixed(2)} m`}</span>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
