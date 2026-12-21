import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { TransformControls } from "three/examples/jsm/controls/TransformControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { authedFetch } from "../../../authToken.js";
import { tx } from "../../../i18n/index.js";
import { S, Z } from "../../../lib/ui.js";
import {
  ALL_SERVICES,
  CLASH_COLORS,
  SERVICE_COLORS,
  SERVICE_LABELS,
  buildMepSceneData,
  buildMepThreeGroup,
  disposeThreeObject,
  pressureHeatmapColor,
} from "../../../lib/scene3dMep.js";
import {
  BIM_COLOR_MODES,
  buildBimSceneData,
  buildBimSelectionHighlight,
  buildBimThreeGroup,
  computeBimElementDragPatch,
  getBimColorLegend,
  storeyColorForIndex,
} from "../../../lib/scene3dBim.js";
import {
  WORK_PLANE_MODES,
  buildWorkPlaneHelper,
  intersectWorkPlaneRaycaster,
  resolveWorkPlaneY,
} from "./workPlane3d.js";
import {
  commitRoutingPoint,
  createRoutingSession,
  deleteElementsInMechx,
  insertVerticalRiserStep,
  moveNodeInMechx,
  setRoutingAxisLock,
  setRoutingService,
  splitEdgeInMechx,
  updateRoutingHover,
} from "./routing3d.js";
import {
  applySectionBoxToScene,
  buildSectionBoxHelper,
  createSectionBox,
  filterStoreyVisibility,
  resetSectionBoxBounds,
  updateSectionBoxFace,
} from "./sectionBox3d.js";
import {
  applyBimElementRemove,
  applyBimElementRestore,
  createHistoryState,
  elementToPatchPayload,
  historyCountsOf,
  pushBimDeleteHistory,
  pushBimPatchHistory,
  pushMepHistory,
  stepRedo,
  stepUndo,
} from "./bimHistory3d.js";
import SheetAlignmentPickerModal from "../SheetAlignmentPickerModal.jsx";
import BimViewportBar from "./BimViewportBar.jsx";
import BimInspectorPanel, {
  bimKindLabel,
  finishCategoryLabel,
} from "./BimInspectorPanel.jsx";

const MEP_COLOR_MODES = [
  { id: "service", label: "MEP Service" },
  { id: "pressure", label: "Pressure" },
  { id: "velocity", label: "Velocity" },
  { id: "issues", label: "Issues & Clashes" },
];

const FALLBACK_BIM_COLOR_MODES = [
  { id: "discipline", label: "Discipline" },
  { id: "storey", label: "Storey" },
  { id: "finish", label: "Finish / Material" },
  { id: "status", label: "Review Status" },
];

function normalizeBimColorModes(raw) {
  if (Array.isArray(raw) && raw.length > 0) {
    return raw.map((item) => {
      if (typeof item === "string") {
        const fb = FALLBACK_BIM_COLOR_MODES.find((m) => m.id === item);
        return fb || { id: item, label: item };
      }
      return { id: String(item.id || item.value || ""), label: String(item.label || item.name || item.id || "") };
    }).filter((m) => m.id);
  }
  return FALLBACK_BIM_COLOR_MODES;
}

function normalizeLegendItems(raw) {
  if (!raw) return [];
  const list = Array.isArray(raw) ? raw : Array.isArray(raw.items) ? raw.items : [];
  return list
    .map((item, idx) => ({
      key: String(item.id || item.key || item.label || idx),
      label: String(item.label || item.name || ""),
      color: String(item.color || item.hex || item.swatch || "#94a3b8"),
      count: typeof item.count === "number" ? item.count : null,
    }))
    .filter((i) => i.label);
}

function alignMethodLabel(method) {
  switch (method) {
    case "grid_vector": return tx("Grid Vector");
    case "grid_vision": return tx("Grid Vision");
    case "cad_wcs": return tx("CAD WCS");
    case "manual": return tx("Manual");
    default: return tx("Sheet Origin");
  }
}

function unwrapBimPayload(data) {
  if (!data || typeof data !== "object") return null;
  if (data.bim && typeof data.bim === "object") return data.bim;
  if (data.model && typeof data.model === "object") return data.model;
  if (
    Array.isArray(data.elements) ||
    Array.isArray(data.levels) ||
    data.schema === "ibk.bim_model.v1"
  ) {
    return data;
  }
  return null;
}

function summaryCount(val) {
  if (typeof val === "number" && Number.isFinite(val)) return val;
  if (val && typeof val === "object") {
    if (typeof val.total === "number") return val.total;
    if (typeof val.count === "number") return val.count;
    if (typeof val.elements === "number") return val.elements;
    if (typeof val.edges === "number") return val.edges;
    let total = 0;
    for (const v of Object.values(val)) {
      if (typeof v === "number" && Number.isFinite(v)) total += v;
    }
    return total;
  }
  return 0;
}

function makeBimDraft(desc) {
  if (!desc) return null;
  const raw = desc.raw || {};
  return {
    name: String(raw.name ?? desc.name ?? ""),
    code: String(desc.kind === "wall" ? (raw.tag ?? raw.code ?? "") : (raw.code ?? raw.tag ?? "")),
    floor_index: Number(desc.floorIndex ?? 0),
    z_offset_m: String(desc.zOffsetM ?? 0),
    width_m: raw.width_m !== undefined && raw.width_m !== null ? String(raw.width_m) : String(desc.widthM ?? ""),
    depth_m: raw.depth_m !== undefined && raw.depth_m !== null ? String(raw.depth_m) : String(desc.depthM ?? ""),
    length_m: raw.length_m !== undefined && raw.length_m !== null ? String(raw.length_m) : String(desc.lengthM ?? ""),
    thickness_m: raw.thickness_m !== undefined && raw.thickness_m !== null ? String(raw.thickness_m) : String(desc.thicknessM ?? ""),
    height_m: raw.height_m !== undefined && raw.height_m !== null ? String(raw.height_m) : String(desc.heightM ?? ""),
    concrete_grade: String(raw.concrete_grade ?? ""),
  };
}

function inferProjectId(propId) {
  if (propId) return propId;
  if (typeof window !== "undefined") {
    const m = window.location.pathname.match(/\/projects\/([^/]+)/);
    if (m) return decodeURIComponent(m[1]);
  }
  return null;
}

function defaultEmptyMechx(projectName = "MEP Project") {
  return {
    version: 2,
    project: { name: projectName, floors: [{ name: "Lantai 1", height_m: 3.5 }], calibrations: {} },
    sheets: [],
    viewports: {},
    sheetFloors: {},
    settings: {},
    measurements: [],
    tanks: [],
    rooms: [],
    referenceLines: [],
    network: { nodes: [], edges: [] },
  };
}

function visibleChain(obj) {
  for (let x = obj; x; x = x.parent) {
    if (!x.visible) return false;
  }
  return true;
}

function formatHoverLabel(desc, displayFloors) {
  if (!desc) return "";
  const fl = displayFloors.find((f) => f.index === desc.floorIndex);
  const floorLabel = desc.floorName || fl?.name || `Level ${(desc.floorIndex ?? 0) + 1}`;
  if (desc.isCovering) {
    const code = desc.materialCode || desc.code || desc.id;
    const area = Number(desc.areaM2 || 0);
    return `${finishCategoryLabel(desc.category)} · ${code} · ${area.toFixed(1)} m²`;
  }
  const kind = bimKindLabel(desc.kind);
  const title = desc.name || desc.code || desc.id;
  const siteTag = desc.siteStructure && desc.building && desc.building !== "main" ? ` [${desc.building}]` : "";
  if (desc.kind === "wall") {
    const netA = Number.isFinite(Number(desc.netAreaM2))
      ? Number(desc.netAreaM2)
      : Number(desc.lengthM || 0) * Number(desc.heightM || 0);
    return `${kind}${siteTag} · ${title} · ${floorLabel} · ${netA.toFixed(1)} m²`;
  }
  if (desc.kind === "stair") {
    return `${kind}${siteTag} · ${title} · ${floorLabel} · ${Math.round(desc.risers || 0)}R / ${Number(desc.riseM || 0).toFixed(2)}m`;
  }
  const vol = Number(desc.volumeM3);
  if (Number.isFinite(vol) && vol > 0) {
    return `${kind}${siteTag} · ${title} · ${floorLabel} · ${vol.toFixed(2)} m³`;
  }
  const area = Number(desc.netAreaM2 ?? desc.grossAreaM2 ?? desc.areaM2);
  if (Number.isFinite(area) && area > 0) {
    return `${kind}${siteTag} · ${title} · ${floorLabel} · ${area.toFixed(1)} m²`;
  }
  return `${kind}${siteTag} · ${title} · ${floorLabel}`;
}

function resolveBimHitMeta(hit) {
  if (!hit?.object?.userData) return null;
  const ud = hit.object.userData;
  if (hit.object.isInstancedMesh && Number.isInteger(hit.instanceId)) {
    return ud.pickMeta?.[hit.instanceId] || null;
  }
  if (Array.isArray(ud.pickRanges) && ud.pickRanges.length > 0 && Number.isInteger(hit.faceIndex)) {
    const fi = hit.faceIndex;
    let lo = 0;
    let hi = ud.pickRanges.length - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const r = ud.pickRanges[mid];
      if (fi < r.startTri) hi = mid - 1;
      else if (fi > r.endTri) lo = mid + 1;
      else return r.meta || r;
    }
  }
  return ud.bimId ? ud : null;
}

function downscalePlanCanvas(srcCanvas, maxEdge = 2048) {
  if (!srcCanvas) return null;
  const sw = srcCanvas.width || 0;
  const sh = srcCanvas.height || 0;
  if (sw <= 0 || sh <= 0) return srcCanvas;
  const maxDim = Math.max(sw, sh);
  if (maxDim <= maxEdge) return srcCanvas;
  const scale = maxEdge / maxDim;
  const dw = Math.max(1, Math.round(sw * scale));
  const dh = Math.max(1, Math.round(sh * scale));
  if (typeof document === "undefined") return srcCanvas;
  const out = document.createElement("canvas");
  out.width = dw;
  out.height = dh;
  const ctx = out.getContext("2d");
  if (!ctx) return srcCanvas;
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(srcCanvas, 0, 0, dw, dh);
  return out;
}

export default function Mep3DAuthoringView({
  projectId: projectIdProp = null,
  sheetId = null,
  sheet = null,
  sheetLabel = null,
  projectName = "",
  planSkin = null,
  initialModel = null,
  initialSolve = null,
  onModelSaved = null,
  onClose = null,
  viewModeToggle = null,
}) {
  const projectId = useMemo(() => inferProjectId(projectIdProp), [projectIdProp]);

  const mountRef = useRef(null);
  const engineRef = useRef(null);
  const mepGroupRef = useRef(null);
  const bimGroupRef = useRef(null);
  const archGroupRef = useRef(null);
  const archGridGroupRef = useRef(null);
  const planUnderlayGroupRef = useRef(null);
  const planUnderlayMatRef = useRef(null);
  const workPlaneHelperRef = useRef(null);
  const routingPreviewRef = useRef(null);
  const sectionBoxHelperRef = useRef(null);
  const selectionRingRef = useRef(null);
  const gizmoAnchorRef = useRef(null);
  const bimPickTargetsRef = useRef([]);
  const bimEdgeObjectsRef = useRef([]);
  const mepPickTargetsRef = useRef([]);
  const cursorReadoutRef = useRef(null);
  const hoverTooltipRef = useRef(null);
  const hoverStateRef = useRef({ id: null, label: "" });
  const fittedRef = useRef(false);
  const fittedModelRef = useRef(false);
  const fittedBimRef = useRef(false);
  const userInteractedRef = useRef(false);
  const flyAnimRef = useRef(null);

  // Model + BIM + Solve + Clashes state
  const [mechx, setMechx] = useState(() => initialModel || defaultEmptyMechx(projectName || "MEP 3D"));
  const [rev, setRev] = useState(0);
  const [bimModel, setBimModel] = useState(null);
  const [solveResult, setSolveResult] = useState(() => initialSolve || null);
  const [clashes, setClashes] = useState([]);
  const [storeysMeta, setStoreysMeta] = useState([]);
  const [statusMsg, setStatusMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [lost, setLost] = useState(false);

  // Viewer mode, render mode, color themes, drawer tabs, isolation & gizmo gating
  const [viewerMode, setViewerMode] = useState("inspect"); // "inspect" | "mep"
  const [renderMode, setRenderMode] = useState("shaded"); // "shaded" | "xray" | "wireframe"
  const [bimColorMode, setBimColorMode] = useState("discipline"); // "discipline" | "storey" | "finish" | "status"
  const [mepColorMode, setMepColorMode] = useState("service"); // "service" | "pressure" | "velocity" | "issues"
  const [activeThemeSource, setActiveThemeSource] = useState("bim"); // "bim" | "mep"
  const [leftTab, setLeftTab] = useState("model"); // "model" | "alignment"
  const [rightTab, setRightTab] = useState("inspector"); // "inspector" | "issues"
  const [isolateBimId, setIsolateBimId] = useState(null);
  const [ghostOthersId, setGhostOthersId] = useState(null);
  const [moveGizmoEnabled, setMoveGizmoEnabled] = useState(false);

  // Build 3D BIM popover state
  const [buildPopoverOpen, setBuildPopoverOpen] = useState(false);
  const [buildOpts, setBuildOpts] = useState({
    architectural: true,
    structural: true,
    mep: true,
    forceLevels: false,
    forceAlign: false,
  });
  const [buildSummary, setBuildSummary] = useState(null);

  // Sheet Alignment manual nudge & 2-point visual picker state
  const [alignSheetId, setAlignSheetId] = useState("");
  const [alignDx, setAlignDx] = useState("0");
  const [alignDy, setAlignDy] = useState("0");
  const [alignPickerOpen, setAlignPickerOpen] = useState(false);

  // BIM Element Inspector editable draft state
  const [bimDraft, setBimDraft] = useState(null);

  // Unified Undo / Redo stacks (MEP + 3D BIM element edits & deletes)
  const historyRef = useRef(createHistoryState(50));
  const [historyCounts, setHistoryCounts] = useState({ past: 0, future: 0 });
  const syncHistoryCounts = useCallback(
    () => setHistoryCounts(historyCountsOf(historyRef.current)),
    []
  );

  // Authoring tool state
  const [tool, setTool] = useState("select"); // "select" | "draw" | "split"
  const [selected, setSelected] = useState(null); // { type, id, data }
  const [routing, setRouting] = useState(() => createRoutingSession("coldWater"));
  const [riserTargetFloor, setRiserTargetFloor] = useState(1);
  const [elevationDeltaInput, setElevationDeltaInput] = useState("0");

  // Work plane state (off by default in Inspect mode)
  const [workPlaneMode, setWorkPlaneMode] = useState("ceiling");
  const [workPlaneFloor, setWorkPlaneFloor] = useState(0);
  const [workPlaneCustomZ, setWorkPlaneCustomZ] = useState(3.2);
  const [gridStepM, setGridStepM] = useState(0.25);
  const [showWorkPlane, setShowWorkPlane] = useState(false);

  // Discipline & layer visibility / opacity state (100% solid by default)
  const [showArch, setShowArch] = useState(true);
  const [showFinishes, setShowFinishes] = useState(true);
  const [showStruct, setShowStruct] = useState(true);
  const [showMep, setShowMep] = useState(true);
  const [showGrids, setShowGrids] = useState(true);
  const [showLandscape, setShowLandscape] = useState(true);
  const [showSiteInfra, setShowSiteInfra] = useState(true);
  const [archOpacity, setArchOpacity] = useState(1.0);
  const [finishOpacity, setFinishOpacity] = useState(1.0);
  const [structOpacity, setStructOpacity] = useState(1.0);
  const [mepOpacity, setMepOpacity] = useState(1.0);
  const [showFloorPlanes, setShowFloorPlanes] = useState(true);
  const [showRooms, setShowRooms] = useState(true);
  const [showClashes, setShowClashes] = useState(true);
  const [visibleFloors, setVisibleFloors] = useState(null); // null = all
  const [visibleServices, setVisibleServices] = useState(() => new Set(ALL_SERVICES));
  const [sectionBox, setSectionBox] = useState(() => createSectionBox());
  const [leftOpen, setLeftOpen] = useState(true);
  const [rightOpen, setRightOpen] = useState(true);

  const mechxRef = useRef(mechx);
  mechxRef.current = mechx;
  const bimModelRef = useRef(bimModel);
  bimModelRef.current = bimModel;
  const revRef = useRef(rev);
  revRef.current = rev;
  const toolRef = useRef(tool);
  toolRef.current = tool;
  const routingRef = useRef(routing);
  routingRef.current = routing;
  const viewerModeRef = useRef(viewerMode);
  viewerModeRef.current = viewerMode;

  const bimColorModeList = useMemo(() => normalizeBimColorModes(BIM_COLOR_MODES), []);

  // Switch viewer mode cleanly
  const handleViewerModeChange = useCallback((nextMode) => {
    setViewerMode(nextMode);
    if (nextMode === "inspect") {
      setTool("select");
      setShowWorkPlane(false);
      setActiveThemeSource("bim");
    } else {
      setShowWorkPlane(true);
    }
  }, []);

  // Calibrations override from current sheet prop if model doesn't carry one yet
  const calibrationsOverride = useMemo(() => {
    if (!sheetId || !(sheet?.upp > 0)) return null;
    return { [sheetId]: sheet.upp * 0.3048 };
  }, [sheetId, sheet?.upp]);

  const sceneData = useMemo(
    () =>
      buildMepSceneData({
        mechx,
        solveResult,
        clashes,
        calibrationsOverride,
        colorMode: mepColorMode,
        visibleFloors,
        visibleServices,
      }),
    [mechx, solveResult, clashes, calibrationsOverride, mepColorMode, visibleFloors, visibleServices]
  );
  const sceneDataRef = useRef(sceneData);
  sceneDataRef.current = sceneData;

  const hasMepElements =
    sceneData.nodes.length > 0 || sceneData.edges.length > 0 || sceneData.rooms.length > 0;

  const visibleDisciplines = useMemo(() => {
    const s = new Set();
    if (showArch) s.add("architectural");
    if (showFinishes) s.add("finishes");
    if (showStruct) s.add("structural");
    if (showMep) s.add("mep");
    return s;
  }, [showArch, showFinishes, showStruct, showMep]);

  const bimSceneData = useMemo(
    () =>
      buildBimSceneData(bimModel, {
        visibleFloors,
        visibleDisciplines,
        showGrids,
        showFinishes,
      }),
    [bimModel, visibleFloors, visibleDisciplines, showGrids, showFinishes]
  );
  const bimSceneDataRef = useRef(bimSceneData);
  bimSceneDataRef.current = bimSceneData;

  const finishesRollup = useMemo(() => {
    const coverings = (bimSceneData?.allElements || []).filter((el) => el.isCovering);
    const scoped = visibleFloors
      ? coverings.filter((el) => visibleFloors.has(el.floorIndex))
      : coverings;
    let ceramicM2 = 0;
    let paintM2 = 0;
    let panelM2 = 0;
    let ceilingM2 = 0;
    let floorOtherM2 = 0;
    let waterproofingM2 = 0;
    let skirtingM = 0;
    let totalAreaM2 = 0;
    let totalVolumeM3 = 0;
    for (const c of scoped) {
      const area = Number(c.areaM2 || 0);
      const vol = Number(c.volumeM3 || 0);
      const len = Number(c.lengthM || 0);
      const cat = String(c.category || "").toLowerCase();
      const sub = String(c.subtype || "").toLowerCase();
      totalAreaM2 += area;
      totalVolumeM3 += vol;
      if (cat === "wall_ceramic" || cat === "floor_ceramic") ceramicM2 += area;
      else if (cat === "wall_paint" || sub === "wall_paint") paintM2 += area;
      else if (cat === "wall_panel" || sub === "wall_panel") panelM2 += area;
      else if (cat === "ceiling" || sub === "ceiling") ceilingM2 += area;
      else if (cat === "skirting" || sub === "skirting") skirtingM += len;
      else if (cat === "waterproofing" || sub === "waterproofing") waterproofingM2 += area;
      else floorOtherM2 += area;
    }
    return {
      count: scoped.length,
      ceramicM2,
      paintM2,
      panelM2,
      ceilingM2,
      floorOtherM2,
      waterproofingM2,
      skirtingM,
      totalAreaM2,
      totalVolumeM3,
    };
  }, [bimSceneData, visibleFloors]);

  // Merge MEP and BIM bounds so camera fit, section box, and work plane cover both disciplines
  const combinedBounds = useMemo(() => {
    const hasMep =
      sceneData.nodes.length > 0 ||
      sceneData.rooms.length > 0 ||
      sceneData.clashes.length > 0;
    const hasBim = Boolean(bimSceneData.bounds?.hasGeometry);
    if (hasBim && !hasMep) return bimSceneData.bounds;
    if (!hasBim) return sceneData.bounds;
    const min = [
      Math.min(sceneData.bounds.min[0], bimSceneData.bounds.min[0]),
      Math.min(sceneData.bounds.min[1], bimSceneData.bounds.min[1]),
      Math.min(sceneData.bounds.min[2], bimSceneData.bounds.min[2]),
    ];
    const max = [
      Math.max(sceneData.bounds.max[0], bimSceneData.bounds.max[0]),
      Math.max(sceneData.bounds.max[1], bimSceneData.bounds.max[1]),
      Math.max(sceneData.bounds.max[2], bimSceneData.bounds.max[2]),
    ];
    const center = [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2];
    const radius = Math.hypot(max[0] - min[0], max[1] - min[1], max[2] - min[2]) / 2;
    return { min, max, center, radius };
  }, [sceneData, bimSceneData]);
  const combinedBoundsRef = useRef(combinedBounds);
  combinedBoundsRef.current = combinedBounds;

  // Unified storey list (prefer BIM detected levels when present, else MEP building floors)
  const displayFloors = useMemo(() => {
    if (Array.isArray(bimModel?.levels) && bimModel.levels.length > 0) {
      return bimSceneData.levels.levels.map((l) => ({
        index: l.index,
        name: l.name,
        elevationM: l.elevationM,
        heightM: l.heightM,
      }));
    }
    return sceneData.building.floors.map((f, idx) => ({
      index: idx,
      name: f.name,
      elevationM: sceneData.building.floorElevationM(idx),
      heightM: f.heightM,
    }));
  }, [bimModel?.levels, bimSceneData.levels, sceneData.building]);
  const displayFloorsRef = useRef(displayFloors);
  displayFloorsRef.current = displayFloors;

  const activeWorkPlaneY = useMemo(() => {
    if (workPlaneMode === "custom") {
      const z = Number(workPlaneCustomZ);
      return Number.isFinite(z) ? z : 0;
    }
    if (Array.isArray(bimModel?.levels) && bimModel.levels.length > 0) {
      const lvl = bimSceneData.levels.getLevel(workPlaneFloor);
      if (workPlaneMode === "ffl") return lvl.elevationM;
      if (workPlaneMode === "fixture") return lvl.elevationM + sceneData.building.mounting.fixtureHeightM;
      const ceilOffset =
        lvl.ceilingHeightM !== null
          ? lvl.ceilingHeightM
          : lvl.heightM - sceneData.building.mounting.ceilingDropM;
      return lvl.elevationM + ceilOffset;
    }
    return resolveWorkPlaneY({
      mode: workPlaneMode,
      floorIndex: workPlaneFloor,
      customElevationM: workPlaneCustomZ,
      building: sceneData.building,
    });
  }, [workPlaneMode, workPlaneFloor, workPlaneCustomZ, bimModel?.levels, bimSceneData.levels, sceneData.building]);
  const workPlaneYRef = useRef(activeWorkPlaneY);
  workPlaneYRef.current = activeWorkPlaneY;
  const workPlaneFloorRef = useRef(workPlaneFloor);
  workPlaneFloorRef.current = workPlaneFloor;
  const gridStepRef = useRef(gridStepM);
  gridStepRef.current = gridStepM;

  // Keep sectionBox bounds synced when building bounds expand significantly
  useEffect(() => {
    setSectionBox((prev) => {
      if (prev.enabled) return { ...prev, bounds: combinedBounds };
      return createSectionBox(combinedBounds);
    });
  }, [combinedBounds]);

  // ── Backend API load / save / solve / clashes / BIM ─────────────────────────
  const refreshClashesOnly = useCallback(async (pid) => {
    if (!pid) return [];
    try {
      const clRes = await authedFetch(`/api/projects/${encodeURIComponent(pid)}/mep/clashes`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clearance_mm: 25.0, include_structure: true }),
      });
      if (clRes.ok) {
        const clJson = await clRes.json();
        const list = Array.isArray(clJson.clashes) ? clJson.clashes : [];
        setClashes(list);
        return list;
      }
    } catch {
      /* clash endpoint optional when no IFC/BIM or not ready */
    }
    return [];
  }, []);

  const refreshSolveAndClashes = useCallback(
    async (pid) => {
      if (!pid) return;
      try {
        const solveRes = await authedFetch(`/api/projects/${encodeURIComponent(pid)}/mep/solve`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sync_duties: false }),
        });
        if (solveRes.ok) {
          const solved = await solveRes.json();
          setSolveResult(solved);
        }
      } catch {
        /* non-fatal solve refresh */
      }
      await refreshClashesOnly(pid);
    },
    [refreshClashesOnly]
  );

  const loadBimModel = useCallback(async (pid) => {
    if (!pid) return null;
    try {
      const res = await authedFetch(`/api/projects/${encodeURIComponent(pid)}/bim`);
      if (!res.ok) return null;
      const data = await res.json();
      const unwrapped = unwrapBimPayload(data);
      if (unwrapped) setBimModel(unwrapped);
      return unwrapped;
    } catch {
      return null;
    }
  }, []);

  const patchBimElement = useCallback(
    async (elemId, patch, { recordHistory = true } = {}) => {
      if (!projectId || !elemId || !patch) return null;
      const beforeElement =
        (bimModelRef.current?.elements || []).find((e) => e.id === elemId) || null;
      setBusy(true);
      setErrorMsg("");
      setStatusMsg(tx("Updating BIM element…"));
      try {
        const res = await authedFetch(
          `/api/projects/${encodeURIComponent(projectId)}/bim/elements/${encodeURIComponent(elemId)}`,
          {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(patch),
          }
        );
        if (!res.ok) {
          const d = await res.json().catch(() => ({}));
          setErrorMsg(String(d?.detail || `${res.status} ${res.statusText}`));
          setStatusMsg(tx("BIM update failed"));
          return null;
        }
        const data = await res.json();
        const updatedEl = data?.element;
        if (updatedEl && typeof updatedEl === "object") {
          setBimModel((prev) => {
            if (!prev) return prev;
            const prevEls = Array.isArray(prev.elements) ? prev.elements : [];
            const exists = prevEls.some((e) => e.id === elemId);
            const nextEls = exists
              ? prevEls.map((e) => (e.id === elemId ? updatedEl : e))
              : [...prevEls, updatedEl];
            return { ...prev, rev: data.rev ?? prev.rev, elements: nextEls };
          });
          if (recordHistory && beforeElement) {
            pushBimPatchHistory(historyRef.current, {
              elemId,
              beforeElement,
              afterElement: updatedEl,
            });
            syncHistoryCounts();
          }
        } else {
          await loadBimModel(projectId);
        }
        const nextClashes = await refreshClashesOnly(projectId);
        setStatusMsg(tx("BIM element saved ({{clashes}} clashes)", { clashes: nextClashes.length }));
        return data;
      } catch (err) {
        setErrorMsg(String(err?.message || err));
        setStatusMsg(tx("BIM update failed"));
        return null;
      } finally {
        setBusy(false);
      }
    },
    [projectId, loadBimModel, refreshClashesOnly, syncHistoryCounts]
  );
  const patchBimElementRef = useRef(patchBimElement);
  patchBimElementRef.current = patchBimElement;

  const deleteBimElement = useCallback(
    async (elemId, { recordHistory = true } = {}) => {
      if (!projectId || !elemId) return;
      const prevEls = Array.isArray(bimModelRef.current?.elements) ? bimModelRef.current.elements : [];
      const deletedIndex = prevEls.findIndex((e) => e.id === elemId);
      const deletedElement = deletedIndex >= 0 ? prevEls[deletedIndex] : null;
      setBusy(true);
      setErrorMsg("");
      setStatusMsg(tx("Deleting BIM element…"));
      try {
        const res = await authedFetch(
          `/api/projects/${encodeURIComponent(projectId)}/bim/elements/${encodeURIComponent(elemId)}`,
          { method: "DELETE" }
        );
        if (!res.ok) {
          const d = await res.json().catch(() => ({}));
          setErrorMsg(String(d?.detail || `${res.status} ${res.statusText}`));
          setStatusMsg(tx("BIM delete failed"));
          return;
        }
        const data = await res.json().catch(() => ({}));
        setBimModel((prev) => {
          if (!prev) return prev;
          return {
            ...prev,
            rev: data?.rev ?? prev.rev,
            elements: (prev.elements || []).filter((e) => e.id !== elemId),
          };
        });
        if (recordHistory && deletedElement) {
          pushBimDeleteHistory(historyRef.current, {
            elemId,
            deletedElement,
            deletedIndex,
          });
          syncHistoryCounts();
        }
        setSelected((sel) => (sel?.type === "bim" && sel?.id === elemId ? null : sel));
        setIsolateBimId((id) => (id === elemId ? null : id));
        setGhostOthersId((id) => (id === elemId ? null : id));
        const nextClashes = await refreshClashesOnly(projectId);
        setStatusMsg(tx("BIM element deleted ({{clashes}} clashes)", { clashes: nextClashes.length }));
      } catch (err) {
        setErrorMsg(String(err?.message || err));
        setStatusMsg(tx("BIM delete failed"));
      } finally {
        setBusy(false);
      }
    },
    [projectId, refreshClashesOnly, syncHistoryCounts]
  );

  const handleAcceptBimProposals = useCallback(async () => {
    if (!projectId) return;
    setBusy(true);
    setErrorMsg("");
    setStatusMsg(tx("Accepting BIM proposals…"));
    try {
      const res = await authedFetch(`/api/projects/${encodeURIComponent(projectId)}/bim/accept`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        setErrorMsg(String(d?.detail || `${res.status} ${res.statusText}`));
        setStatusMsg(tx("Accept failed"));
        return;
      }
      const data = await res.json().catch(() => ({}));
      await loadBimModel(projectId);
      setStatusMsg(tx("Accepted {{n}} BIM proposals", { n: data?.accepted_count ?? 0 }));
    } catch (err) {
      setErrorMsg(String(err?.message || err));
      setStatusMsg(tx("Accept failed"));
    } finally {
      setBusy(false);
    }
  }, [projectId, loadBimModel]);

  const handleBuild3dBim = useCallback(async () => {
    if (!projectId) return;
    const disciplines = [];
    if (buildOpts.architectural) disciplines.push("architectural");
    if (buildOpts.structural) disciplines.push("structural");
    if (buildOpts.mep) disciplines.push("mep");
    if (!disciplines.length) return;

    setBusy(true);
    setErrorMsg("");
    setStatusMsg(tx("Building 3D BIM…"));
    try {
      const res = await authedFetch(`/api/projects/${encodeURIComponent(projectId)}/bim/build`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          disciplines,
          force_levels: Boolean(buildOpts.forceLevels),
          force_align: Boolean(buildOpts.forceAlign),
        }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        setErrorMsg(String(d?.detail || `${res.status} ${res.statusText}`));
        setStatusMsg(tx("Build 3D BIM failed"));
        return;
      }
      const data = await res.json();
      const builtBim = unwrapBimPayload(data);
      if (builtBim) setBimModel(builtBim);
      else await loadBimModel(projectId);

      try {
        const mepRes = await authedFetch(`/api/projects/${encodeURIComponent(projectId)}/mep`);
        if (mepRes.ok) {
          const mepData = await mepRes.json();
          setRev(mepData.rev || 0);
          if (mepData.model) setMechx(mepData.model);
        }
      } catch {
        /* non-fatal MEP reload */
      }
      await refreshSolveAndClashes(projectId);

      const sm = data?.summary || {};
      setBuildSummary(sm);
      setStatusMsg(
        tx("BIM built: {{levels}} levels · {{arch}} arch · {{struct}} struct · {{clashes}} clashes", {
          levels: summaryCount(sm.levels),
          arch: summaryCount(sm.architectural),
          struct: summaryCount(sm.structural),
          clashes: summaryCount(sm.clashes),
        })
      );
      fittedRef.current = false;
      fittedBimRef.current = false;
    } catch (err) {
      setErrorMsg(String(err?.message || err));
      setStatusMsg(tx("Build 3D BIM failed"));
    } finally {
      setBusy(false);
    }
  }, [projectId, buildOpts, loadBimModel, refreshSolveAndClashes]);

  const handleApplySheetOffset = useCallback(
    async (targetSheetId, dxVal, dyVal) => {
      if (!projectId || !targetSheetId) return;
      const dxM = Number(dxVal);
      const dyM = Number(dyVal);
      if (!Number.isFinite(dxM) || !Number.isFinite(dyM)) return;
      setBusy(true);
      setErrorMsg("");
      setStatusMsg(tx("Applying sheet offset…"));
      try {
        const res = await authedFetch(
          `/api/projects/${encodeURIComponent(projectId)}/bim/align-sheets/${encodeURIComponent(targetSheetId)}`,
          {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ dx_m: dxM, dy_m: dyM }),
          }
        );
        if (!res.ok) {
          const d = await res.json().catch(() => ({}));
          setErrorMsg(String(d?.detail || `${res.status} ${res.statusText}`));
          setStatusMsg(tx("Offset update failed"));
          return;
        }
        const data = await res.json().catch(() => ({}));
        if (data?.sheet_alignments || data?.grids) {
          setBimModel((prev) => ({
            ...(prev || { schema: "ibk.bim_model.v1", levels: [], elements: [], grids: [], sheet_alignments: {} }),
            rev: data.rev ?? prev?.rev ?? 0,
            ...(data.sheet_alignments ? { sheet_alignments: data.sheet_alignments } : {}),
            ...(data.grids ? { grids: data.grids } : {}),
          }));
        } else {
          await loadBimModel(projectId);
        }
        setAlignDx("0");
        setAlignDy("0");
        setStatusMsg(tx("Sheet alignment updated"));
      } catch (err) {
        setErrorMsg(String(err?.message || err));
        setStatusMsg(tx("Offset update failed"));
      } finally {
        setBusy(false);
      }
    },
    [projectId, loadBimModel]
  );

  const persistAndResolve = useCallback(
    async (nextMechx) => {
      if (!projectId) return;
      setBusy(true);
      setErrorMsg("");
      setStatusMsg(tx("Saving & solving…"));
      try {
        const putBody = {
          expected_rev: revRef.current > 0 ? revRef.current : null,
          building: {
            floors: nextMechx.project?.floors,
            calibrations: nextMechx.project?.calibrations,
            ...(nextMechx.project?.ground_index !== undefined ? { ground_index: nextMechx.project.ground_index } : {}),
            ...(nextMechx.sheetFloors ? { sheet_floors: nextMechx.sheetFloors } : {}),
          },
          network: nextMechx.network,
          rooms: nextMechx.rooms || [],
        };
        const res = await authedFetch(`/api/projects/${encodeURIComponent(projectId)}/mep`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(putBody),
        });
        if (res.status === 409) {
          const d = await res.json().catch(() => ({}));
          setErrorMsg(tx("Model conflict (server rev {{r}}). Reload to sync.", { r: d?.detail?.rev ?? "?" }));
          setStatusMsg(tx("Conflict (409)"));
          return;
        }
        if (!res.ok) {
          const d = await res.json().catch(() => ({}));
          setErrorMsg(String(d?.detail || `${res.status} ${res.statusText}`));
          setStatusMsg(tx("Save error"));
          return;
        }
        const saved = await res.json();
        setRev(saved.rev ?? revRef.current + 1);
        if (saved.model) setMechx(saved.model);
        onModelSaved?.(saved);
        await refreshSolveAndClashes(projectId);
        setStatusMsg(tx("Solved (rev {{rev}})", { rev: saved.rev ?? "" }));
      } catch (err) {
        setErrorMsg(String(err?.message || err));
        setStatusMsg(tx("Save failed"));
      } finally {
        setBusy(false);
      }
    },
    [projectId, onModelSaved, refreshSolveAndClashes]
  );

  const persistBimElementsList = useCallback(
    async (elementsList) => {
      if (!projectId) return null;
      const res = await authedFetch(`/api/projects/${encodeURIComponent(projectId)}/bim`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ elements: elementsList }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(String(d?.detail || `${res.status} ${res.statusText}`));
      }
      const saved = await res.json().catch(() => null);
      const unwrapped = unwrapBimPayload(saved);
      if (unwrapped) setBimModel(unwrapped);
      return unwrapped;
    },
    [projectId]
  );

  const applyHistoryEntry = useCallback(
    async (entry, direction) => {
      if (!entry) return;
      const isUndo = direction === "undo";

      if (entry.kind === "mep") {
        const target = isUndo ? entry.before : entry.after;
        if (!target) return;
        setMechx(target);
        setSelected(null);
        persistAndResolve(target);
        return;
      }

      if (!projectId) return;
      setBusy(true);
      setErrorMsg("");
      setStatusMsg(isUndo ? tx("Undoing BIM change…") : tx("Redoing BIM change…"));

      try {
        if (entry.kind === "bim_patch") {
          const targetEl = isUndo ? entry.beforeElement : entry.afterElement;
          const nextElements = applyBimElementRestore(bimModelRef.current?.elements || [], targetEl);
          setBimModel((prev) => (prev ? { ...prev, elements: nextElements } : prev));
          const patchRes = await authedFetch(
            `/api/projects/${encodeURIComponent(projectId)}/bim/elements/${encodeURIComponent(entry.elemId)}`,
            {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(elementToPatchPayload(targetEl)),
            }
          );
          if (patchRes.ok) {
            const data = await patchRes.json().catch(() => ({}));
            const savedEl = data?.element || targetEl;
            setBimModel((prev) =>
              prev
                ? {
                    ...prev,
                    rev: data?.rev ?? prev.rev,
                    elements: applyBimElementRestore(prev.elements || [], savedEl),
                  }
                : prev
            );
          } else if (patchRes.status === 404) {
            await persistBimElementsList(nextElements);
          } else {
            const d = await patchRes.json().catch(() => ({}));
            throw new Error(String(d?.detail || `${patchRes.status} ${patchRes.statusText}`));
          }
          const nextClashes = await refreshClashesOnly(projectId);
          setStatusMsg(
            isUndo
              ? tx("Undid BIM edit ({{clashes}} clashes)", { clashes: nextClashes.length })
              : tx("Redid BIM edit ({{clashes}} clashes)", { clashes: nextClashes.length })
          );
          return;
        }

        if (entry.kind === "bim_delete") {
          if (isUndo) {
            const restoredElements = applyBimElementRestore(
              bimModelRef.current?.elements || [],
              entry.deletedElement,
              entry.deletedIndex
            );
            setBimModel((prev) => (prev ? { ...prev, elements: restoredElements } : prev));
            await persistBimElementsList(restoredElements);
            const nextClashes = await refreshClashesOnly(projectId);
            setStatusMsg(tx("Restored deleted BIM element ({{clashes}} clashes)", { clashes: nextClashes.length }));
          } else {
            const remaining = applyBimElementRemove(bimModelRef.current?.elements || [], entry.elemId);
            setBimModel((prev) => (prev ? { ...prev, elements: remaining } : prev));
            setSelected((sel) => (sel?.type === "bim" && sel?.id === entry.elemId ? null : sel));
            const delRes = await authedFetch(
              `/api/projects/${encodeURIComponent(projectId)}/bim/elements/${encodeURIComponent(entry.elemId)}`,
              { method: "DELETE" }
            );
            if (delRes.ok) {
              const data = await delRes.json().catch(() => ({}));
              setBimModel((prev) => (prev ? { ...prev, rev: data?.rev ?? prev.rev } : prev));
            } else if (delRes.status !== 404) {
              const d = await delRes.json().catch(() => ({}));
              throw new Error(String(d?.detail || `${delRes.status} ${delRes.statusText}`));
            }
            const nextClashes = await refreshClashesOnly(projectId);
            setStatusMsg(tx("Redid BIM delete ({{clashes}} clashes)", { clashes: nextClashes.length }));
          }
        }
      } catch (err) {
        setErrorMsg(String(err?.message || err));
        setStatusMsg(isUndo ? tx("BIM undo failed") : tx("BIM redo failed"));
        await loadBimModel(projectId);
      } finally {
        setBusy(false);
      }
    },
    [projectId, persistAndResolve, persistBimElementsList, refreshClashesOnly, loadBimModel]
  );

  const commitMechxEdit = useCallback(
    (nextMechx, { persist = true } = {}) => {
      pushMepHistory(historyRef.current, mechxRef.current, nextMechx);
      syncHistoryCounts();
      setMechx(nextMechx);
      if (persist) persistAndResolve(nextMechx);
    },
    [persistAndResolve, syncHistoryCounts]
  );

  const handleUndo = useCallback(() => {
    const stepped = stepUndo(historyRef.current);
    if (!stepped) return;
    syncHistoryCounts();
    applyHistoryEntry(stepped.entry, "undo");
  }, [syncHistoryCounts, applyHistoryEntry]);

  const handleRedo = useCallback(() => {
    const stepped = stepRedo(historyRef.current);
    if (!stepped) return;
    syncHistoryCounts();
    applyHistoryEntry(stepped.entry, "redo");
  }, [syncHistoryCounts, applyHistoryEntry]);

  // Initial load from backend when projectId is present
  useEffect(() => {
    if (!projectId) return;
    let cancelled = false;
    (async () => {
      setBusy(true);
      setStatusMsg(tx("Loading 3D BIM & MEP model…"));
      try {
        const [mepRes, bimLoaded] = await Promise.all([
          authedFetch(`/api/projects/${encodeURIComponent(projectId)}/mep`).catch(() => null),
          loadBimModel(projectId),
        ]);
        if (mepRes && mepRes.ok && !cancelled) {
          const data = await mepRes.json();
          setRev(data.rev || 0);
          if (data.model) setMechx(data.model);
          await refreshSolveAndClashes(projectId);
          setStatusMsg(tx("Ready (rev {{rev}})", { rev: data.rev || 0 }));
        } else if (bimLoaded && !cancelled) {
          await refreshClashesOnly(projectId);
          setStatusMsg(tx("BIM ready (rev {{rev}})", { rev: bimLoaded.rev || 0 }));
        }
      } catch (err) {
        if (!cancelled) setErrorMsg(String(err?.message || err));
      } finally {
        if (!cancelled) setBusy(false);
      }

      try {
        const stRes = await authedFetch(`/api/projects/${encodeURIComponent(projectId)}/mep/ifc/storeys`);
        if (stRes.ok && !cancelled) {
          const stJson = await stRes.json();
          setStoreysMeta(Array.isArray(stJson.storeys) ? stJson.storeys : []);
        }
      } catch {
        /* IFC storeys optional */
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [projectId, loadBimModel, refreshSolveAndClashes, refreshClashesOnly]);

  useEffect(() => {
    fittedRef.current = false;
    fittedModelRef.current = false;
    fittedBimRef.current = false;
    userInteractedRef.current = false;
  }, [projectId]);

  // ── Mount Three.js renderer, cameras, OrbitControls, TransformControls ───────
  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return undefined;

    const renderer = new THREE.WebGLRenderer({
      antialias: true,
      powerPreference: "high-performance",
      preserveDrawingBuffer: false,
      stencil: false,
      logarithmicDepthBuffer: true,
    });
    renderer.shadowMap.enabled = false;
    renderer.setClearColor(0xeef2f6, 1);
    renderer.localClippingEnabled = false;
    mount.appendChild(renderer.domElement);

    // Detect GPU renderer string (hardware vs software fallback like SwiftShader)
    let gpuRenderer = "unknown";
    try {
      const gl = renderer.getContext();
      const dbg = gl?.getExtension("WEBGL_debug_renderer_info");
      if (dbg) {
        gpuRenderer = String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || "unknown");
      } else if (gl) {
        gpuRenderer = String(gl.getParameter(gl.RENDERER) || "unknown");
      }
    } catch {
      /* ignore GL debug query error */
    }
    const isSoftwareGpu = /swiftshader|llvmpipe|microsoft basic|software/i.test(gpuRenderer);
    const getRestDpr = () => (isSoftwareGpu ? 1.0 : Math.min(window.devicePixelRatio || 1, 1.5));
    let currentDpr = getRestDpr();
    renderer.setPixelRatio(currentDpr);

    const threeScene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(45, 1, 0.15, 1200);
    camera.position.set(15, 18, 22);

    const orbit = new OrbitControls(camera, renderer.domElement);
    orbit.enableDamping = true;
    orbit.dampingFactor = 0.12;
    orbit.screenSpacePanning = true;
    let isOrbiting = false;
    let settleTimer = 0;
    let edgesHiddenForMotion = false;
    let rollingFrameMs = 4.0;
    let lastFrameTs = 0;
    let rollingFps = 60;

    const setEdgesMotionVisible = (visible) => {
      for (const obj of bimEdgeObjectsRef.current) {
        obj.visible = visible;
      }
    };

    const hideHoverTooltip = () => {
      hoverStateRef.current.id = null;
      hoverStateRef.current.label = "";
      const tip = hoverTooltipRef.current;
      if (tip) tip.style.display = "none";
      if (toolRef.current === "select") renderer.domElement.style.cursor = "default";
    };

    let raf = 0;
    let inFrame = false;
    let disposed = false;

    const scheduleRender = () => {
      if (!disposed && !raf) {
        raf = requestAnimationFrame(renderFrame);
      }
    };

    const onOrbitStart = () => {
      isOrbiting = true;
      userInteractedRef.current = true;
      hideHoverTooltip();
      if (settleTimer) {
        clearTimeout(settleTimer);
        settleTimer = 0;
      }
      // Adaptive DPR downshift ONCE on camera motion start (never toggle per-frame)
      const restDpr = getRestDpr();
      if (restDpr > 1.0 || rollingFrameMs > 12 || isSoftwareGpu) {
        const moveDpr = isSoftwareGpu || rollingFrameMs > 16 ? 0.75 : 1.0;
        if (Math.abs(currentDpr - moveDpr) > 0.01) {
          currentDpr = moveDpr;
          renderer.setPixelRatio(currentDpr);
        }
      }
      // Motion-LOD fallback: hide decorative edge overlays during motion only on software GPUs or heavy frames
      if ((isSoftwareGpu || rollingFrameMs > 20) && !edgesHiddenForMotion) {
        edgesHiddenForMotion = true;
        setEdgesMotionVisible(false);
      }
    };

    const onOrbitEnd = () => {
      isOrbiting = false;
      if (settleTimer) clearTimeout(settleTimer);
      settleTimer = window.setTimeout(() => {
        settleTimer = 0;
        if (disposed) return;
        let needRerender = false;
        const restDpr = getRestDpr();
        if (Math.abs(currentDpr - restDpr) > 0.01) {
          currentDpr = restDpr;
          renderer.setPixelRatio(currentDpr);
          needRerender = true;
        }
        if (edgesHiddenForMotion) {
          edgesHiddenForMotion = false;
          setEdgesMotionVisible(true);
          needRerender = true;
        }
        if (needRerender) scheduleRender();
      }, 150);
    };

    orbit.addEventListener("start", onOrbitStart);
    orbit.addEventListener("end", onOrbitEnd);

    const transform = new TransformControls(camera, renderer.domElement);
    transform.setMode("translate");
    transform.setSize(0.75);
    const gizmoHelper = transform.getHelper();
    gizmoHelper.userData.excludeFromFit = true;
    gizmoHelper.visible = false;
    threeScene.add(gizmoHelper);

    const gizmoAnchor = new THREE.Object3D();
    gizmoAnchor.userData.excludeFromFit = true;
    threeScene.add(gizmoAnchor);
    gizmoAnchorRef.current = gizmoAnchor;

    // Light Studio Rig: Hemisphere + Sun + Fill + Camera-Attached Headlight
    const hemiLight = new THREE.HemisphereLight(0xffffff, 0xcbd5e1, 0.95);
    threeScene.add(hemiLight);

    const sunLight = new THREE.DirectionalLight(0xffffff, 1.15);
    sunLight.position.set(22, 38, 24);
    threeScene.add(sunLight);

    const fillLight = new THREE.DirectionalLight(0xffffff, 0.45);
    fillLight.position.set(-18, 16, -20);
    threeScene.add(fillLight);

    const headLight = new THREE.DirectionalLight(0xffffff, 0.45);
    headLight.position.copy(camera.position);
    threeScene.add(headLight);
    threeScene.add(headLight.target);

    const archGroup = new THREE.Group();
    archGroup.name = "archIfcGroup";
    threeScene.add(archGroup);
    archGroupRef.current = archGroup;

    const archGridGroup = new THREE.Group();
    archGridGroup.name = "archGridGroup";
    threeScene.add(archGridGroup);
    archGridGroupRef.current = archGridGroup;

    const planUnderlayGroup = new THREE.Group();
    planUnderlayGroup.name = "planUnderlayGroup";
    threeScene.add(planUnderlayGroup);
    planUnderlayGroupRef.current = planUnderlayGroup;

    function renderFrame() {
      raf = 0;
      if (disposed) return;
      inFrame = true;
      const t0 = performance.now();
      let animating = false;
      if (flyAnimRef.current) {
        const anim = flyAnimRef.current;
        anim.alpha = Math.min(1, anim.alpha + 0.12);
        camera.position.lerp(anim.camPos, 0.2);
        orbit.target.lerp(anim.target, 0.2);
        if (anim.alpha >= 1) flyAnimRef.current = null;
        else animating = true;
      }
      const orbitMoved = orbit.update();
      // Keep camera-attached headlight synced so interior walls are evenly lit
      headLight.position.copy(camera.position);
      headLight.target.position.copy(orbit.target);
      headLight.target.updateMatrixWorld();

      renderer.render(threeScene, camera);

      const t1 = performance.now();
      const frameMs = t1 - t0;
      rollingFrameMs = rollingFrameMs * 0.8 + frameMs * 0.2;
      if (lastFrameTs > 0 && t1 - lastFrameTs < 250) {
        const instFps = 1000 / Math.max(1, t1 - lastFrameTs);
        rollingFps = rollingFps * 0.85 + instFps * 0.15;
      }
      lastFrameTs = t1;
      if (typeof window !== "undefined") {
        window.__bimPerf = {
          gpuRenderer,
          isSoftwareGpu,
          fps: Math.round(rollingFps),
          frameMs: Number(rollingFrameMs.toFixed(2)),
          calls: renderer.info.render.calls,
          triangles: renderer.info.render.triangles,
          geometries: renderer.info.memory.geometries,
          textures: renderer.info.memory.textures,
          dpr: currentDpr,
        };
      }

      inFrame = false;
      if (animating || orbitMoved) {
        scheduleRender();
      }
    }

    const requestRender = () => {
      if (!inFrame) scheduleRender();
    };

    engineRef.current = {
      renderer,
      scene: threeScene,
      camera,
      orbit,
      transform,
      requestRender,
      isSoftwareGpu,
    };

    const onOrbitChange = () => {
      if (!inFrame) scheduleRender();
    };
    const onTransformChange = () => {
      if (!inFrame) scheduleRender();
    };
    orbit.addEventListener("change", onOrbitChange);
    transform.addEventListener("change", onTransformChange);

    // Cache DOM rect on ResizeObserver + window resize/scroll (zero layout thrash on pointermove)
    let domRect = renderer.domElement.getBoundingClientRect();
    const refreshDomRect = () => {
      if (!disposed) domRect = renderer.domElement.getBoundingClientRect();
    };

    const resize = () => {
      const w = mount.clientWidth || 1;
      const h = mount.clientHeight || 1;
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
      refreshDomRect();
      scheduleRender();
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(mount);
    window.addEventListener("resize", refreshDomRect, { passive: true });
    window.addEventListener("scroll", refreshDomRect, { passive: true, capture: true });

    const onLost = (e) => {
      e.preventDefault();
      setLost(true);
    };
    renderer.domElement.addEventListener("webglcontextlost", onLost);

    // TransformControls drag handling (MEP nodes + Architectural/Structural BIM elements)
    let draggingNodeId = null;
    let draggingBim = null;
    transform.addEventListener("dragging-changed", (ev) => {
      orbit.enabled = !ev.value;
      if (ev.value) {
        hideHoverTooltip();
        draggingNodeId = gizmoAnchor.userData.nodeId || null;
        draggingBim = gizmoAnchor.userData.bimId
          ? {
              bimId: gizmoAnchor.userData.bimId,
              bimDesc: gizmoAnchor.userData.bimDesc,
              startPos: [gizmoAnchor.position.x, gizmoAnchor.position.y, gizmoAnchor.position.z],
            }
          : null;
      } else if (draggingNodeId) {
        const pos = [gizmoAnchor.position.x, gizmoAnchor.position.y, gizmoAnchor.position.z];
        const sd = sceneDataRef.current;
        const updated = moveNodeInMechx(mechxRef.current, draggingNodeId, pos, sd.building, sd.calibrations);
        draggingNodeId = null;
        commitMechxEdit(updated, { persist: true });
      } else if (draggingBim) {
        const delta = [
          gizmoAnchor.position.x - draggingBim.startPos[0],
          gizmoAnchor.position.y - draggingBim.startPos[1],
          gizmoAnchor.position.z - draggingBim.startPos[2],
        ];
        const target = draggingBim;
        draggingBim = null;
        if (Math.hypot(delta[0], delta[1], delta[2]) > 1e-4) {
          const patch = computeBimElementDragPatch(target.bimDesc, delta);
          if (patch) patchBimElementRef.current?.(target.bimId, patch);
        }
      }
    });

    // Pointer picking / routing / lightweight throttled hover tooltip
    const raycaster = new THREE.Raycaster();
    const ndc = new THREE.Vector2();
    let downInfo = null;

    const rayAt = (cx, cy) => {
      const rect = domRect;
      const rw = rect.width || 1;
      const rh = rect.height || 1;
      ndc.set(((cx - rect.left) / rw) * 2 - 1, -((cy - rect.top) / rh) * 2 + 1);
      raycaster.setFromCamera(ndc, camera);
      return { rc: raycaster, rect };
    };

    let lastHoverTs = 0;
    let lastCursorTs = 0;
    const onPointerMove = (e) => {
      // Strictly skip all raycasting while orbiting, panning, right/middle dragging, or using gizmo
      if (isOrbiting || (e.buttons !== 0 && toolRef.current !== "draw") || transform.dragging) {
        return;
      }
      const now = performance.now();

      if (toolRef.current === "draw") {
        hideHoverTooltip();
        const { rc } = rayAt(e.clientX, e.clientY);
        const sd = sceneDataRef.current;
        const hitPt = intersectWorkPlaneRaycaster(rc, workPlaneYRef.current);
        if (hitPt && cursorReadoutRef.current) {
          cursorReadoutRef.current.textContent = `X ${hitPt[0].toFixed(2)}m · Y ${hitPt[2].toFixed(2)}m · Z ${hitPt[1].toFixed(2)}m`;
        }
        const rState = routingRef.current;
        const candidate = hitPt || (rState.chain.length ? rState.chain[rState.chain.length - 1].pos : null);
        if (candidate) {
          const nextR = updateRoutingHover(rState, candidate, {
            nodes: sd.nodes.filter((n) => n.visible),
            edges: sd.edges.filter((ed) => ed.visible),
            gridStepM: gridStepRef.current,
            gridSnapEnabled: true,
            ray: {
              origin: [rc.ray.origin.x, rc.ray.origin.y, rc.ray.origin.z],
              direction: [rc.ray.direction.x, rc.ray.direction.y, rc.ray.direction.z],
            },
          });
          setRouting(nextR);
        }
        return;
      }

      // Throttled ~12 Hz (84ms) hover raycast + DOM-only cursor coordinate update (zero React re-renders)
      if (now - lastHoverTs < 84) {
        if (hoverStateRef.current.id && hoverTooltipRef.current) {
          const lx = Math.min(Math.max(8, e.clientX - domRect.left + 14), Math.max(8, domRect.width - 260));
          const ly = Math.min(Math.max(8, e.clientY - domRect.top + 14), Math.max(8, domRect.height - 40));
          hoverTooltipRef.current.style.transform = `translate3d(${lx}px, ${ly}px, 0)`;
        }
        return;
      }
      lastHoverTs = now;

      const { rc, rect } = rayAt(e.clientX, e.clientY);

      if (viewerModeRef.current === "mep" && now - lastCursorTs >= 120 && cursorReadoutRef.current) {
        lastCursorTs = now;
        const hitPt = intersectWorkPlaneRaycaster(rc, workPlaneYRef.current);
        if (hitPt) {
          cursorReadoutRef.current.textContent = `X ${hitPt[0].toFixed(2)}m · Y ${hitPt[2].toFixed(2)}m · Z ${hitPt[1].toFixed(2)}m`;
        }
      }

      const targets = bimPickTargetsRef.current;
      if (!targets.length) {
        if (hoverStateRef.current.id) hideHoverTooltip();
        return;
      }
      const visibleTargets = targets.filter((o) => visibleChain(o));
      const hits = visibleTargets.length ? rc.intersectObjects(visibleTargets, false) : [];
      if (!hits.length) {
        if (hoverStateRef.current.id) hideHoverTooltip();
        return;
      }
      const hitMeta = resolveBimHitMeta(hits[0]);
      const hitId = hitMeta?.bimId;
      if (!hitId) {
        if (hoverStateRef.current.id) hideHoverTooltip();
        return;
      }

      const tip = hoverTooltipRef.current;
      if (hoverStateRef.current.id !== hitId) {
        const desc = bimSceneDataRef.current.byId.get(hitId);
        const label = formatHoverLabel(desc, displayFloorsRef.current);
        hoverStateRef.current.id = hitId;
        hoverStateRef.current.label = label;
        if (tip) {
          tip.textContent = label;
          tip.style.display = label ? "block" : "none";
        }
        renderer.domElement.style.cursor = label ? "pointer" : "default";
      }
      if (tip && hoverStateRef.current.label) {
        const lx = Math.min(Math.max(8, e.clientX - rect.left + 14), Math.max(8, rect.width - 260));
        const ly = Math.min(Math.max(8, e.clientY - rect.top + 14), Math.max(8, rect.height - 40));
        tip.style.transform = `translate3d(${lx}px, ${ly}px, 0)`;
      }
    };

    const onPointerLeave = () => {
      hideHoverTooltip();
    };

    const onPointerDown = (e) => {
      downInfo = e.button === 0 ? { x: e.clientX, y: e.clientY, t: performance.now() } : null;
      if (e.button !== 0) hideHoverTooltip();
    };

    const onPointerUp = (e) => {
      const d = downInfo;
      downInfo = null;
      if (e.button !== 0 || !d) return;
      if (Math.hypot(e.clientX - d.x, e.clientY - d.y) > 5 || performance.now() - d.t > 450) return;
      if (transform.dragging) return;

      const { rc } = rayAt(e.clientX, e.clientY);
      const sd = sceneDataRef.current;

      if (toolRef.current === "draw") {
        const hitPt = intersectWorkPlaneRaycaster(rc, workPlaneYRef.current);
        const rState = routingRef.current;
        const nextR = hitPt
          ? updateRoutingHover(rState, hitPt, {
              nodes: sd.nodes.filter((n) => n.visible),
              edges: sd.edges.filter((ed) => ed.visible),
              gridStepM: gridStepRef.current,
              gridSnapEnabled: true,
              ray: {
                origin: [rc.ray.origin.x, rc.ray.origin.y, rc.ray.origin.z],
                direction: [rc.ray.direction.x, rc.ray.direction.y, rc.ray.direction.z],
              },
            })
          : rState;
        const res = commitRoutingPoint(nextR, mechxRef.current, {
          floorIndex: workPlaneFloorRef.current,
          sheetId,
          building: sd.building,
          calibrations: sd.calibrations,
        });
        setRouting(res.session);
        if (res.mechx !== mechxRef.current) {
          commitMechxEdit(res.mechx, { persist: Boolean(res.createdEdgeId) });
        }
        return;
      }

      // Use cached pick target lists instead of traversing scene every click
      const targets = [];
      for (const o of mepPickTargetsRef.current) {
        if (visibleChain(o)) targets.push(o);
      }
      if (toolRef.current !== "split") {
        for (const o of bimPickTargetsRef.current) {
          if (visibleChain(o)) targets.push(o);
        }
      }
      const hits = rc.intersectObjects(targets, false);
      if (!hits.length) {
        if (toolRef.current === "select") {
          setSelected(null);
          setMoveGizmoEnabled(false);
        }
        return;
      }
      const top = hits.find((h) => h.object?.userData?.pickType !== "room") || hits[0];
      const ud = top.object.userData;

      if (toolRef.current === "split" && ud.pickType === "edge" && ud.pickId) {
        const pt = [top.point.x, top.point.y, top.point.z];
        const splitRes = splitEdgeInMechx(mechxRef.current, ud.pickId, pt, sd.building, sd.calibrations);
        if (splitRes.teeNodeId) {
          commitMechxEdit(splitRes.mechx, { persist: true });
          setSelected({ type: "node", id: splitRes.teeNodeId });
        }
        return;
      }

      if (ud.bimPick) {
        const hitMeta = resolveBimHitMeta(top);
        const hitId = hitMeta?.bimId;
        if (hitId) {
          setSelected({
            type: "bim",
            id: hitId,
            bimId: hitId,
            kind: hitMeta?.kind || ud.kind,
            discipline: hitMeta?.discipline || ud.discipline,
          });
          setRightTab("inspector");
          return;
        }
      }

      setSelected({
        type: ud.pickType,
        id: ud.pickId,
        nodeId: ud.nodeId || (ud.pickType === "node" ? ud.pickId : null),
        data: ud.clash || ud.node || ud.edge || ud.equipment || ud.room || ud.tank || null,
      });
      setRightTab("inspector");
    };

    renderer.domElement.addEventListener("pointermove", onPointerMove);
    renderer.domElement.addEventListener("pointerleave", onPointerLeave);
    renderer.domElement.addEventListener("pointerdown", onPointerDown);
    renderer.domElement.addEventListener("pointerup", onPointerUp);

    scheduleRender();

    return () => {
      disposed = true;
      cancelAnimationFrame(raf);
      if (settleTimer) clearTimeout(settleTimer);
      ro.disconnect();
      window.removeEventListener("resize", refreshDomRect);
      window.removeEventListener("scroll", refreshDomRect, true);
      renderer.domElement.removeEventListener("webglcontextlost", onLost);
      renderer.domElement.removeEventListener("pointermove", onPointerMove);
      renderer.domElement.removeEventListener("pointerleave", onPointerLeave);
      renderer.domElement.removeEventListener("pointerdown", onPointerDown);
      renderer.domElement.removeEventListener("pointerup", onPointerUp);
      orbit.removeEventListener("start", onOrbitStart);
      orbit.removeEventListener("end", onOrbitEnd);
      orbit.removeEventListener("change", onOrbitChange);
      transform.removeEventListener("change", onTransformChange);
      transform.dispose();
      orbit.dispose();
      disposeThreeObject(threeScene);
      renderer.dispose();
      renderer.forceContextLoss();
      if (renderer.domElement.parentNode === mount) mount.removeChild(renderer.domElement);
      if (typeof window !== "undefined") delete window.__bimPerf;
      engineRef.current = null;
    };
  }, [commitMechxEdit, sheetId]);

  // ── Load Architectural Storey GLBs via GLTFLoader ────────────────────────────
  useEffect(() => {
    const eng = engineRef.current;
    const archGroup = archGroupRef.current;
    if (!eng || !archGroup) return undefined;
    disposeThreeObject(archGroup);
    archGroup.clear();
    if (!projectId || !storeysMeta.length) return undefined;

    let cancelled = false;
    const loader = new GLTFLoader();

    (async () => {
      for (const st of storeysMeta) {
        if (cancelled || !st.has_glb) continue;
        const url = st.glb_url || `/api/projects/${encodeURIComponent(projectId)}/mep/ifc/storeys/${st.index}.glb`;
        try {
          const res = await authedFetch(url);
          if (!res.ok || cancelled) continue;
          const buf = await res.arrayBuffer();
          if (cancelled) continue;
          loader.parse(
            buf,
            "",
            (gltf) => {
              if (cancelled || !gltf?.scene) return;
              gltf.scene.userData.floorIndex = st.index;
              const effOpacity = renderMode === "xray" ? Math.min(archOpacity, 0.25) : archOpacity;
              const isWire = renderMode === "wireframe";
              gltf.scene.traverse((o) => {
                o.userData.floorIndex = st.index;
                if (o.isMesh && o.material) {
                  const mats = Array.isArray(o.material) ? o.material : [o.material];
                  for (const m of mats) {
                    m.transparent = effOpacity < 0.995;
                    m.opacity = effOpacity;
                    m.wireframe = isWire;
                    m.depthWrite = effOpacity >= 0.99;
                    m.side = THREE.DoubleSide;
                  }
                }
              });
              archGroup.add(gltf.scene);
              applySectionBoxToScene(eng.renderer, [archGroup], sectionBox);
              eng.requestRender?.();
            },
            () => {}
          );
        } catch {
          /* skip failed storey GLB */
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [projectId, storeysMeta]); // eslint-disable-line react-hooks/exhaustive-deps

  // Update architectural GLB visibility / opacity / render mode dynamically
  useEffect(() => {
    const archGroup = archGroupRef.current;
    if (!archGroup) return;
    archGroup.visible = showArch;
    const effOpacity = renderMode === "xray" ? Math.min(archOpacity, 0.25) : archOpacity;
    const isWire = renderMode === "wireframe";
    archGroup.traverse((o) => {
      if (!o.isMesh || !o.material) return;
      const mats = Array.isArray(o.material) ? o.material : [o.material];
      for (const m of mats) {
        m.transparent = effOpacity < 0.995;
        m.opacity = effOpacity;
        m.wireframe = isWire;
        m.depthWrite = effOpacity >= 0.99;
        m.needsUpdate = true;
      }
    });
    engineRef.current?.requestRender?.();
  }, [showArch, archOpacity, renderMode]);

  // ── Batched Floor-Plan Grid Planes (2 draw calls: 1 InstancedMesh + 1 LineSegments) ─
  useEffect(() => {
    const gridGroup = archGridGroupRef.current;
    if (!gridGroup) return;
    disposeThreeObject(gridGroup);
    gridGroup.clear();
    if (!showFloorPlanes) {
      engineRef.current?.requestRender?.();
      return;
    }

    const activeFloors = displayFloors.filter((fl) => !visibleFloors || visibleFloors.has(fl.index));
    if (!activeFloors.length) {
      engineRef.current?.requestRender?.();
      return;
    }

    const { min, max } = combinedBounds;
    const w = Math.max(max[0] - min[0], 12);
    const d = Math.max(max[2] - min[2], 12);
    const cx = (min[0] + max[0]) / 2;
    const cz = (min[2] + max[2]) / 2;
    const hw = w / 2;
    const hd = d / 2;

    // 1 InstancedMesh for all floor tint planes
    const planeGeo = new THREE.PlaneGeometry(w, d);
    planeGeo.rotateX(-Math.PI / 2);
    const planeMat = new THREE.MeshBasicMaterial({
      color: "#cbd5e1",
      transparent: true,
      opacity: 0.11,
      side: THREE.FrontSide,
      depthWrite: false,
    });
    const instPlanes = new THREE.InstancedMesh(planeGeo, planeMat, activeFloors.length);
    const dummy = new THREE.Object3D();
    const borderPositions = new Float32Array(activeFloors.length * 8 * 3);
    let bPtr = 0;

    activeFloors.forEach((fl, i) => {
      const y = fl.elevationM - 0.01;
      dummy.position.set(cx, y, cz);
      dummy.updateMatrix();
      instPlanes.setMatrixAt(i, dummy.matrix);

      // 4 perimeter edges (8 vertices) in merged LineSegments
      const x0 = cx - hw;
      const x1 = cx + hw;
      const z0 = cz - hd;
      const z1 = cz + hd;
      borderPositions.set(
        [x0, y, z0, x1, y, z0, x1, y, z0, x1, y, z1, x1, y, z1, x0, y, z1, x0, y, z1, x0, y, z0],
        bPtr
      );
      bPtr += 24;
    });

    instPlanes.instanceMatrix.needsUpdate = true;
    if (typeof instPlanes.computeBoundingBox === "function") instPlanes.computeBoundingBox();
    if (typeof instPlanes.computeBoundingSphere === "function") instPlanes.computeBoundingSphere();
    instPlanes.updateMatrix();
    instPlanes.matrixAutoUpdate = false;
    instPlanes.userData = { excludeFromFit: true };
    gridGroup.add(instPlanes);

    const borderGeo = new THREE.BufferGeometry();
    borderGeo.setAttribute("position", new THREE.BufferAttribute(borderPositions, 3));
    borderGeo.computeBoundingBox();
    borderGeo.computeBoundingSphere();
    const borderLines = new THREE.LineSegments(
      borderGeo,
      new THREE.LineBasicMaterial({ color: "#94a3b8", transparent: true, opacity: 0.45 })
    );
    borderLines.updateMatrix();
    borderLines.matrixAutoUpdate = false;
    borderLines.userData = { excludeFromFit: true };
    gridGroup.add(borderLines);

    engineRef.current?.requestRender?.();
  }, [showFloorPlanes, displayFloors, combinedBounds, visibleFloors]);

  // ── Downscaled Plan Underlay Canvas (decoupled from archOpacity to avoid GPU re-upload) ─
  useEffect(() => {
    const underlayGroup = planUnderlayGroupRef.current;
    const eng = engineRef.current;
    if (!underlayGroup || !eng) return;
    disposeThreeObject(underlayGroup);
    underlayGroup.clear();
    planUnderlayMatRef.current = null;

    if (!showFloorPlanes || !planSkin?.canvas || !(sheet?.widthPx > 0) || !(sheet?.upp > 0)) {
      eng.requestRender?.();
      return;
    }

    const rawAligns = bimModel?.sheet_alignments;
    let sheetAlign = null;
    if (rawAligns && typeof rawAligns === "object" && sheetId) {
      if (rawAligns[sheetId]) {
        sheetAlign = rawAligns[sheetId];
      } else {
        const baseSid = String(sheetId).replace(/#1$/, "");
        for (const [k, v] of Object.entries(rawAligns)) {
          if (String(k).replace(/#1$/, "") === baseSid) {
            sheetAlign = v;
            break;
          }
        }
      }
    }
    const underlayFloorIdx = Number.isInteger(sheetAlign?.floor_index)
      ? sheetAlign.floor_index
      : Number.isInteger(bimModel?.ground_index)
        ? bimModel.ground_index
        : 0;
    if (visibleFloors && !visibleFloors.has(underlayFloorIdx)) {
      eng.requestRender?.();
      return;
    }

    const underlayFloor = displayFloors.find((f) => f.index === underlayFloorIdx);
    const underlayElevY = underlayFloor
      ? underlayFloor.elevationM
      : Array.isArray(bimModel?.levels) && bimModel.levels.length > 0
        ? bimSceneData.levels.floorElevationM(underlayFloorIdx)
        : sceneData.building.floorElevationM(underlayFloorIdx);

    const mpp = Number(sheetAlign?.meters_per_px) > 0 ? Number(sheetAlign.meters_per_px) : sheet.upp * 0.3048;
    const sw = sheet.widthPx * mpp;
    const sh = sheet.heightPx * mpp;
    const ox = Number(sheetAlign?.origin_x_px) || 0;
    const oy = Number(sheetAlign?.origin_y_px) || 0;
    const rotDeg = Number(sheetAlign?.rotation_deg) || 0;
    const dx = (sheet.widthPx / 2 - ox) * mpp;
    const dy = (sheet.heightPx / 2 - oy) * mpp;
    const rad = (rotDeg * Math.PI) / 180;
    const ucx = dx * Math.cos(rad) - dy * Math.sin(rad);
    const ucz = dx * Math.sin(rad) + dy * Math.cos(rad);

    const maxEdge = eng.isSoftwareGpu ? 1024 : 2048;
    const scaledCanvas = downscalePlanCanvas(planSkin.canvas, maxEdge);
    const tex = new THREE.CanvasTexture(scaledCanvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.anisotropy = Math.min(4, eng.renderer.capabilities.getMaxAnisotropy() || 1);
    const pGeo = new THREE.PlaneGeometry(sw, sh).rotateX(-Math.PI / 2);
    const pMat = new THREE.MeshBasicMaterial({
      map: tex,
      transparent: true,
      opacity: Math.min(0.45, archOpacity * 0.45),
      depthWrite: false,
      side: THREE.FrontSide,
    });
    planUnderlayMatRef.current = pMat;

    const pMesh = new THREE.Mesh(pGeo, pMat);
    pMesh.position.set(ucx, underlayElevY - 0.005, ucz);
    if (Math.abs(rotDeg) > 1e-6) pMesh.rotation.y = -rad;
    pMesh.updateMatrix();
    pMesh.matrixAutoUpdate = false;
    pMesh.userData = { floorIndex: underlayFloorIdx, excludeFromFit: true };
    underlayGroup.add(pMesh);
    eng.requestRender?.();
  }, [showFloorPlanes, planSkin, sheet, sheetId, bimModel, displayFloors, visibleFloors, bimSceneData.levels, sceneData.building]); // eslint-disable-line react-hooks/exhaustive-deps

  // Mutate underlay opacity in-place without re-uploading GPU texture
  useEffect(() => {
    const mat = planUnderlayMatRef.current;
    if (!mat) return;
    mat.opacity = Math.min(0.45, archOpacity * 0.45);
    engineRef.current?.requestRender?.();
  }, [archOpacity]);

  // ── Camera fit & Rebuild MEP / BIM 3D Groups ─────────────────────────────────
  const fitCamera = useCallback((presetName = "iso") => {
    const eng = engineRef.current;
    if (!eng) return;
    const { center, radius } = combinedBoundsRef.current;
    const r = Math.max(radius, 3);
    const dist = r * 2.1;
    const tgt = new THREE.Vector3(center[0], center[1], center[2]);
    let pos;
    if (presetName === "plan" || presetName === "top") pos = new THREE.Vector3(center[0], center[1] + dist, center[2] + 0.05);
    else if (presetName === "front") pos = new THREE.Vector3(center[0], center[1] + r * 0.25, center[2] + dist);
    else if (presetName === "side") pos = new THREE.Vector3(center[0] + dist, center[1] + r * 0.25, center[2]);
    else pos = new THREE.Vector3(center[0] + dist * 0.65, center[1] + dist * 0.58, center[2] + dist * 0.72);
    eng.camera.position.copy(pos);
    eng.camera.near = Math.max(0.15, Math.min(dist / 250, 0.5));
    eng.camera.far = Math.max(400, dist * 12);
    eng.camera.updateProjectionMatrix();
    eng.orbit.target.copy(tgt);
    eng.orbit.update();
    eng.requestRender?.();
  }, []);

  useEffect(() => {
    const eng = engineRef.current;
    if (!eng) return;
    if (mepGroupRef.current) {
      eng.scene.remove(mepGroupRef.current);
      disposeThreeObject(mepGroupRef.current);
      mepGroupRef.current = null;
    }
    const group = buildMepThreeGroup(sceneData, { showNodes: true, showRooms, showClashes });
    group.visible = showMep;
    const pickTargets = [];
    group.traverse((o) => {
      if (o.isMesh && o.userData?.pickType) pickTargets.push(o);
      if (!o.isMesh || !o.material) return;
      const mats = Array.isArray(o.material) ? o.material : [o.material];
      for (const m of mats) {
        if (m.userData._baseOpacity === undefined) m.userData._baseOpacity = m.opacity;
        const eff = m.userData._baseOpacity * mepOpacity;
        m.opacity = eff;
        m.transparent = eff < 0.995;
        m.depthWrite = !m.transparent;
      }
    });
    mepPickTargetsRef.current = pickTargets;
    eng.scene.add(group);
    mepGroupRef.current = group;

    applySectionBoxToScene(
      eng.renderer,
      [group, bimGroupRef.current, archGroupRef.current, archGridGroupRef.current, planUnderlayGroupRef.current],
      sectionBox
    );
    if (visibleFloors) {
      filterStoreyVisibility(archGroupRef.current, visibleFloors);
    }
    const hasMepGeom = sceneData.nodes.length > 0 || sceneData.rooms.length > 0 || sceneData.clashes.length > 0;
    if (!fittedRef.current) {
      fitCamera("iso");
      fittedRef.current = true;
      if (hasMepGeom) fittedModelRef.current = true;
    } else if (hasMepGeom && !fittedModelRef.current && !userInteractedRef.current) {
      fitCamera("iso");
      fittedModelRef.current = true;
    }
    eng.requestRender?.();
  }, [sceneData, showRooms, showClashes, fitCamera]); // eslint-disable-line react-hooks/exhaustive-deps

  // Update MEP layer visibility & opacity without rebuilding MEP meshes
  useEffect(() => {
    const grp = mepGroupRef.current;
    if (!grp) return;
    grp.visible = showMep;
    grp.traverse((o) => {
      if (!o.isMesh || !o.material) return;
      const mats = Array.isArray(o.material) ? o.material : [o.material];
      for (const m of mats) {
        if (m.userData._baseOpacity === undefined) m.userData._baseOpacity = m.opacity;
        const eff = m.userData._baseOpacity * mepOpacity;
        m.opacity = eff;
        m.transparent = eff < 0.995;
        m.depthWrite = !m.transparent;
        m.needsUpdate = true;
      }
    });
    engineRef.current?.requestRender?.();
  }, [showMep, mepOpacity]);

  // ── Mount / Rebuild 3D BIM Group (Architectural + Finishes + Structural + Grids) ─
  useEffect(() => {
    const eng = engineRef.current;
    if (!eng) return;
    if (bimGroupRef.current) {
      eng.scene.remove(bimGroupRef.current);
      disposeThreeObject(bimGroupRef.current);
      bimGroupRef.current = null;
    }
    bimPickTargetsRef.current = [];
    bimEdgeObjectsRef.current = [];
    if (!bimModel) {
      eng.requestRender?.();
      return;
    }
    const bimGroup = buildBimThreeGroup(bimSceneData, {
      archOpacity,
      structOpacity,
      finishOpacity,
      colorMode: bimColorMode,
      renderMode,
      wireframe: renderMode === "wireframe",
      isolateBimId,
      ghostOthersId,
      showGrids,
      showFinishes,
      showLandscape,
      showSiteInfra,
      instanced: true,
    });
    const pickTargets = [];
    const edgeObjects = [];
    bimGroup.traverse((o) => {
      if (o.isMesh && o.userData?.bimPick) pickTargets.push(o);
      if (o.userData?.isBimEdge) edgeObjects.push(o);
    });
    bimPickTargetsRef.current = pickTargets;
    bimEdgeObjectsRef.current = edgeObjects;

    eng.scene.add(bimGroup);
    bimGroupRef.current = bimGroup;
    const lsGrp = bimGroup.getObjectByName("bimLandscapeGroup");
    if (lsGrp) lsGrp.visible = showLandscape;
    const siGrp = bimGroup.getObjectByName("bimSiteInfra");
    if (siGrp) siGrp.visible = showSiteInfra;
    const ssGrp = bimGroup.getObjectByName("bimSiteStructures");
    if (ssGrp) ssGrp.visible = showSiteInfra;

    applySectionBoxToScene(
      eng.renderer,
      [mepGroupRef.current, bimGroup, archGroupRef.current, archGridGroupRef.current, planUnderlayGroupRef.current],
      sectionBox
    );
    if (bimSceneData.bounds?.hasGeometry && !userInteractedRef.current && !fittedBimRef.current) {
      fitCamera("iso");
      fittedRef.current = true;
      fittedModelRef.current = true;
      fittedBimRef.current = true;
    }
    eng.requestRender?.();
  }, [
    bimModel,
    bimSceneData,
    archOpacity,
    structOpacity,
    finishOpacity,
    bimColorMode,
    renderMode,
    isolateBimId,
    ghostOthersId,
    showGrids,
    showFinishes,
    fitCamera,
  ]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Work Plane Helper (only rendered in MEP mode when enabled) ───────────────
  useEffect(() => {
    const eng = engineRef.current;
    if (!eng) return;
    if (workPlaneHelperRef.current) {
      eng.scene.remove(workPlaneHelperRef.current);
      disposeThreeObject(workPlaneHelperRef.current);
      workPlaneHelperRef.current = null;
    }
    if (viewerMode !== "mep" || !showWorkPlane) {
      eng.requestRender?.();
      return;
    }
    const helper = buildWorkPlaneHelper({
      yM: activeWorkPlaneY,
      bounds: combinedBounds,
      gridStepM: Math.max(gridStepM, 0.25),
    });
    eng.scene.add(helper);
    workPlaneHelperRef.current = helper;
    eng.requestRender?.();
  }, [viewerMode, showWorkPlane, activeWorkPlaneY, combinedBounds, gridStepM]);

  // ── Live Routing Preview Helper ──────────────────────────────────────────────
  useEffect(() => {
    const eng = engineRef.current;
    if (!eng) return;
    if (routingPreviewRef.current) {
      eng.scene.remove(routingPreviewRef.current);
      disposeThreeObject(routingPreviewRef.current);
      routingPreviewRef.current = null;
    }
    if (viewerMode !== "mep" || tool !== "draw" || (!routing.chain.length && !routing.previewPoint)) {
      eng.requestRender?.();
      return;
    }

    const grp = new THREE.Group();
    grp.userData.excludeFromFit = true;
    const svcColor = SERVICE_COLORS[routing.service] || "#38bdf8";

    if (routing.previewPoint) {
      const markerColor = routing.snapTarget ? "#facc15" : svcColor;
      const sphere = new THREE.Mesh(
        new THREE.SphereGeometry(routing.snapTarget ? 0.14 : 0.09, 14, 10),
        new THREE.MeshBasicMaterial({ color: markerColor, transparent: true, opacity: 0.9 })
      );
      sphere.position.set(...routing.previewPoint);
      grp.add(sphere);
    }

    if (routing.chain.length && routing.previewPoint) {
      const last = routing.chain[routing.chain.length - 1].pos;
      const pts = [new THREE.Vector3(...last), new THREE.Vector3(...routing.previewPoint)];
      const lineGeo = new THREE.BufferGeometry().setFromPoints(pts);
      const lineMat = new THREE.LineBasicMaterial({ color: svcColor });
      grp.add(new THREE.Line(lineGeo, lineMat));
    }

    eng.scene.add(grp);
    routingPreviewRef.current = grp;
    eng.requestRender?.();
  }, [viewerMode, tool, routing]);

  // ── Section Box Application ──────────────────────────────────────────────────
  useEffect(() => {
    const eng = engineRef.current;
    if (!eng) return;
    if (sectionBoxHelperRef.current) {
      eng.scene.remove(sectionBoxHelperRef.current);
      disposeThreeObject(sectionBoxHelperRef.current);
      sectionBoxHelperRef.current = null;
    }
    applySectionBoxToScene(
      eng.renderer,
      [
        mepGroupRef.current,
        bimGroupRef.current,
        archGroupRef.current,
        archGridGroupRef.current,
        planUnderlayGroupRef.current,
        selectionRingRef.current,
      ],
      sectionBox
    );
    const helper = buildSectionBoxHelper(sectionBox);
    if (helper) {
      eng.scene.add(helper);
      sectionBoxHelperRef.current = helper;
    }
    eng.requestRender?.();
  }, [sectionBox]);

  // ── Selection Ring & Gated TransformControls Attachment ──────────────────────
  useEffect(() => {
    const eng = engineRef.current;
    const anchor = gizmoAnchorRef.current;
    if (!eng || !anchor) return;

    if (selectionRingRef.current) {
      eng.scene.remove(selectionRingRef.current);
      disposeThreeObject(selectionRingRef.current);
      selectionRingRef.current = null;
    }

    const helper = eng.transform.getHelper();
    const selNodeId = selected?.nodeId || (selected?.type === "node" ? selected.id : null);
    const selNode = selNodeId ? sceneData.nodes.find((n) => n.id === selNodeId) : null;
    const selBim = selected?.type === "bim" ? bimSceneData.byId.get(selected.id) || null : null;

    // Gate TransformControls: ONLY attach in MEP mode for MEP nodes, OR when moveGizmoEnabled is explicitly toggled on
    if (viewerMode === "mep" && tool === "select" && selNode) {
      anchor.position.set(selNode.pos[0], selNode.pos[1], selNode.pos[2]);
      anchor.userData = { excludeFromFit: true, nodeId: selNode.id, bimId: null, bimDesc: null };
      eng.transform.attach(anchor);
      helper.visible = true;
    } else if (tool === "select" && selBim && !selBim.isCovering && moveGizmoEnabled) {
      anchor.position.set(selBim.center[0], selBim.center[1], selBim.center[2]);
      anchor.userData = { excludeFromFit: true, nodeId: null, bimId: selBim.id, bimDesc: selBim };
      eng.transform.attach(anchor);
      helper.visible = true;
    } else {
      eng.transform.detach();
      anchor.userData = { excludeFromFit: true, nodeId: null, bimId: null, bimDesc: null };
      helper.visible = false;
    }

    // Exact-geometry selection highlight & vivid color change
    if (selBim) {
      const hl = buildBimSelectionHighlight(selBim, { bimSceneData });
      if (hl) {
        if (sectionBox?.enabled) {
          applySectionBoxToScene(eng.renderer, [hl], sectionBox);
        }
        eng.scene.add(hl);
        selectionRingRef.current = hl;
      }
      eng.requestRender?.();
      return;
    }

    if (selected?.type === "edge") {
      const ed = sceneData.edges.find((x) => x.id === selected.id);
      if (ed && ed.fromPos && ed.toPos) {
        const p0 = new THREE.Vector3(...ed.fromPos);
        const p1 = new THREE.Vector3(...ed.toPos);
        const dir = new THREE.Vector3().subVectors(p1, p0);
        const len = dir.length();
        if (len > 1e-4) {
          const rad = Math.max((ed.diameterM || 0.08) * 0.65, 0.045);
          const cylGeo = new THREE.CylinderGeometry(rad, rad, len, 14);
          const cylMat = new THREE.MeshLambertMaterial({
            color: new THREE.Color("#0ea5e9"),
            emissive: new THREE.Color("#0284c7"),
            emissiveIntensity: 0.45,
            transparent: true,
            opacity: 0.92,
            depthWrite: false,
            polygonOffset: true,
            polygonOffsetFactor: -3,
            polygonOffsetUnits: -6,
          });
          const cyl = new THREE.Mesh(cylGeo, cylMat);
          cyl.position.copy(p0).addScaledVector(dir, 0.5);
          cyl.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir.normalize());
          cyl.renderOrder = 5;
          cyl.userData = { excludeFromFit: true, excludeFromPick: true, isSelectionHighlight: true };
          if (sectionBox?.enabled) {
            applySectionBoxToScene(eng.renderer, [cyl], sectionBox);
          }
          eng.scene.add(cyl);
          selectionRingRef.current = cyl;
          eng.requestRender?.();
          return;
        }
      }
    }

    let highlightPos = null;
    if (selNode) highlightPos = selNode.pos;
    else if (selected?.data?.pos) highlightPos = selected.data.pos;

    if (highlightPos) {
      const ringGeo = new THREE.SphereGeometry(0.18, 16, 12);
      const ringMat = new THREE.MeshBasicMaterial({
        color: "#0ea5e9",
        wireframe: true,
        transparent: true,
        opacity: 0.92,
      });
      const ring = new THREE.Mesh(ringGeo, ringMat);
      ring.position.set(...highlightPos);
      ring.userData = { excludeFromFit: true, excludeFromPick: true, isSelectionHighlight: true };
      if (sectionBox?.enabled) {
        applySectionBoxToScene(eng.renderer, [ring], sectionBox);
      }
      eng.scene.add(ring);
      selectionRingRef.current = ring;
    }
    eng.requestRender?.();
  }, [selected, tool, viewerMode, moveGizmoEnabled, sceneData, bimSceneData, sectionBox]);

  // ── Keyboard Shortcuts ───────────────────────────────────────────────────────
  useEffect(() => {
    const onKeyDown = (e) => {
      if (alignPickerOpen) {
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopImmediatePropagation();
          setAlignPickerOpen(false);
        }
        return;
      }
      if (/INPUT|SELECT|TEXTAREA/.test(e.target?.tagName || "")) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (e.shiftKey) handleRedo();
        else handleUndo();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") {
        e.preventDefault();
        e.stopImmediatePropagation();
        handleRedo();
        return;
      }
      const k = e.key.toLowerCase();
      if (k === "v") {
        setTool("select");
        return;
      }
      if (k === "d" && viewerModeRef.current === "mep") {
        setTool("draw");
        return;
      }
      if (k === "t" && viewerModeRef.current === "mep") {
        setTool("split");
        return;
      }
      if (k === "g" && selected?.type === "bim") {
        e.preventDefault();
        setMoveGizmoEnabled((v) => !v);
        return;
      }
      if (k === "x" || k === "y" || k === "z") {
        if (toolRef.current === "draw") {
          setRouting((r) => setRoutingAxisLock(r, k.toUpperCase()));
        }
        return;
      }
      if (k === "enter" && toolRef.current === "draw") {
        setRouting((r) => ({ ...r, chain: [], previewPoint: null, snapTarget: null }));
        return;
      }
      if (k === "escape") {
        if (buildPopoverOpen) {
          e.preventDefault();
          e.stopImmediatePropagation();
          setBuildPopoverOpen(false);
          return;
        }
        if (toolRef.current === "draw" && routingRef.current.chain.length > 0) {
          e.preventDefault();
          e.stopImmediatePropagation();
          setRouting((r) => ({ ...r, chain: [], previewPoint: null, snapTarget: null }));
          return;
        }
        if (isolateBimId || ghostOthersId || moveGizmoEnabled) {
          e.preventDefault();
          e.stopImmediatePropagation();
          setIsolateBimId(null);
          setGhostOthersId(null);
          setMoveGizmoEnabled(false);
          return;
        }
        onClose?.();
        return;
      }
      if ((k === "delete" || k === "backspace") && selected) {
        e.preventDefault();
        if (selected.type === "bim" && selected.id) {
          deleteBimElement(selected.id);
        } else if (selected.nodeId || selected.type === "node") {
          const nid = selected.nodeId || selected.id;
          commitMechxEdit(deleteElementsInMechx(mechxRef.current, { nodeIds: [nid] }), { persist: true });
          setSelected(null);
        } else if (selected.type === "edge") {
          commitMechxEdit(deleteElementsInMechx(mechxRef.current, { edgeIds: [selected.id] }), { persist: true });
          setSelected(null);
        }
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [
    handleUndo,
    handleRedo,
    selected,
    commitMechxEdit,
    deleteBimElement,
    buildPopoverOpen,
    alignPickerOpen,
    isolateBimId,
    ghostOthersId,
    moveGizmoEnabled,
    onClose,
  ]);

  // ── Actions ──────────────────────────────────────────────────────────────────
  const flyToPoint = useCallback((pt, dist = 4.0) => {
    const eng = engineRef.current;
    if (!eng || !pt) return;
    flyAnimRef.current = {
      alpha: 0,
      target: new THREE.Vector3(pt[0], pt[1], pt[2]),
      camPos: new THREE.Vector3(pt[0] + dist * 0.7, pt[1] + dist * 0.55, pt[2] + dist * 0.75),
    };
    eng.requestRender?.();
  }, []);

  const toggleIsolateBim = useCallback((bimId) => {
    if (!bimId) return;
    setGhostOthersId(null);
    setIsolateBimId((prev) => (prev === bimId ? null : bimId));
  }, []);

  const toggleGhostOthersBim = useCallback((bimId) => {
    if (!bimId) return;
    setIsolateBimId(null);
    setGhostOthersId((prev) => (prev === bimId ? null : bimId));
  }, []);

  const clearVisibilityFilters = useCallback(() => {
    setIsolateBimId(null);
    setGhostOthersId(null);
  }, []);

  const handleSoloFloor = useCallback((floorIndex) => {
    setVisibleFloors((prev) => {
      if (prev && prev.size === 1 && prev.has(floorIndex)) {
        return null;
      }
      return new Set([floorIndex]);
    });
  }, []);

  const handleExportIfc4 = async () => {
    if (!projectId) return;
    const activeDisciplines = [];
    if (showArch || showFinishes) activeDisciplines.push("architectural");
    if (showStruct) activeDisciplines.push("structural");
    if (showMep) activeDisciplines.push("mep");
    const exportList = activeDisciplines.length ? activeDisciplines : ["architectural", "structural", "mep"];

    setBusy(true);
    setErrorMsg("");
    setStatusMsg(tx("Exporting unified IFC4…"));
    try {
      const qs = encodeURIComponent(exportList.join(","));
      const res = await authedFetch(`/api/projects/${encodeURIComponent(projectId)}/bim/ifc/export?disciplines=${qs}`);
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(String(d?.detail || `${res.status} ${res.statusText}`));
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${(mechx.project?.name || projectName || projectId || "project").replace(/[^\w.-]+/g, "_")}-bim.ifc`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      setStatusMsg(tx("Unified IFC4 exported"));
    } catch (err) {
      setErrorMsg(String(err?.message || err));
      setStatusMsg(tx("IFC4 export failed"));
    } finally {
      setBusy(false);
    }
  };

  const applyNodeZOffset = (nodeId, newZOffsetM) => {
    const val = Number(newZOffsetM);
    if (!Number.isFinite(val)) return;
    const next = JSON.parse(JSON.stringify(mechx));
    const idx = (next.network?.nodes || []).findIndex((n) => n.id === nodeId);
    if (idx < 0) return;
    next.network.nodes[idx].z_offset_m = Number(val.toFixed(4));
    delete next.network.nodes[idx].zOffsetM;
    commitMechxEdit(next, { persist: true });
  };

  const handleInsertRiserToFloor = () => {
    if (!routing.chain.length) return;
    const delta = Number(elevationDeltaInput);
    const last = routing.chain[routing.chain.length - 1];
    const targetElev = Number.isFinite(delta) && Math.abs(delta) > 1e-4 ? last.pos[1] + delta : null;
    const res = insertVerticalRiserStep(routing, mechx, {
      targetFloorIndex: riserTargetFloor,
      targetElevationM: targetElev,
      building: sceneData.building,
      calibrations: sceneData.calibrations,
    });
    setRouting(res.session);
    if (res.mechx !== mechx) commitMechxEdit(res.mechx, { persist: true });
  };

  // Selected entity descriptors
  const selectedNode = useMemo(() => {
    const nid = selected?.nodeId || (selected?.type === "node" ? selected.id : null);
    return nid ? sceneData.nodes.find((n) => n.id === nid) || null : null;
  }, [selected, sceneData.nodes]);

  const selectedEdge = useMemo(() => {
    return selected?.type === "edge" ? sceneData.edges.find((e) => e.id === selected.id) || null : null;
  }, [selected, sceneData.edges]);

  const selectedClash = useMemo(() => {
    return selected?.type === "clash" ? sceneData.clashes.find((c) => c.id === selected.id) || selected.data : null;
  }, [selected, sceneData.clashes]);

  const selectedRoom = useMemo(() => {
    return selected?.type === "room"
      ? selected.data || sceneData.rooms.find((r) => r.id === selected.id) || null
      : null;
  }, [selected, sceneData.rooms]);

  const selectedBimEl = useMemo(() => {
    return selected?.type === "bim" ? bimSceneData.byId.get(selected.id) || null : null;
  }, [selected, bimSceneData]);

  const attachedFinishes = useMemo(() => {
    const coverings = (bimSceneData?.allElements || []).filter((c) => c.isCovering);
    if (selectedBimEl && !selectedBimEl.isCovering) {
      const raw = selectedBimEl.raw || {};
      const inline = [
        ...(Array.isArray(selectedBimEl.finishes) ? selectedBimEl.finishes : []),
        ...(Array.isArray(raw.finishes) ? raw.finishes : []),
        ...(Array.isArray(raw.room_finishes) ? raw.room_finishes : []),
      ];
      const seenInline = new Set();
      const dedupInline = inline.filter((item) => {
        const key = typeof item === "string" ? item : JSON.stringify(item);
        if (seenInline.has(key)) return false;
        seenInline.add(key);
        return true;
      });
      const elRooms = new Set(
        [
          selectedBimEl.room,
          raw.room,
          ...(Array.isArray(selectedBimEl.adjacentRooms) ? selectedBimEl.adjacentRooms : []),
          ...(Array.isArray(raw.adjacent_rooms) ? raw.adjacent_rooms : []),
        ]
          .map((r) => String(r || "").trim().toLowerCase())
          .filter(Boolean)
      );
      const matched = coverings.filter((c) => {
        if (c.raw?.wall_id && c.raw.wall_id === selectedBimEl.id) return true;
        if (c.raw?.host_id && c.raw.host_id === selectedBimEl.id) return true;
        if (c.room && elRooms.has(c.room.trim().toLowerCase())) return true;
        return false;
      });
      return { inline: dedupInline, coverings: matched };
    }
    if (selectedRoom) {
      const rName = String(selectedRoom.name || selectedRoom.label || "").trim().toLowerCase();
      const inline = Array.isArray(selectedRoom.finishes) ? selectedRoom.finishes : [];
      const matched = rName
        ? coverings.filter((c) => c.room && c.room.toLowerCase() === rName)
        : [];
      return { inline, coverings: matched };
    }
    return { inline: [], coverings: [] };
  }, [selectedBimEl, selectedRoom, bimSceneData]);

  // Keep editable BIM Inspector draft synced when selected BIM element changes
  useEffect(() => {
    if (!selectedBimEl || selectedBimEl.isCovering) {
      setBimDraft(null);
      return;
    }
    setBimDraft(makeBimDraft(selectedBimEl));
  }, [selectedBimEl]);

  const sheetAlignmentsList = useMemo(() => {
    const raw = bimModel?.sheet_alignments;
    if (!raw || typeof raw !== "object") return [];
    return Object.entries(raw).map(([sid, val]) => ({
      sheetId: String(val?.sheet_id || sid),
      floorIndex: val?.floor_index ?? 0,
      floorName: String(val?.floor_name || ""),
      method: String(val?.method || "sheet_origin"),
      matchedGrids: Array.isArray(val?.matched_grids) ? val.matched_grids.map(String) : [],
      confidence: Number(val?.confidence ?? 0),
      manualEdit: Boolean(val?.manual_edit),
    }));
  }, [bimModel?.sheet_alignments]);

  useEffect(() => {
    if (!sheetAlignmentsList.length) {
      if (alignSheetId) setAlignSheetId("");
      return;
    }
    if (alignSheetId && sheetAlignmentsList.some((s) => s.sheetId === alignSheetId)) return;
    const ungridded = sheetAlignmentsList.find((s) => s.matchedGrids.length === 0);
    setAlignSheetId((ungridded || sheetAlignmentsList[0]).sheetId);
  }, [sheetAlignmentsList, alignSheetId]);

  const handleSaveBimDraft = async () => {
    if (!selectedBimEl || !bimDraft) return;
    const patch = {
      name: bimDraft.name.trim() || selectedBimEl.name,
      floor_index: Number.isFinite(Number(bimDraft.floor_index))
        ? Math.trunc(Number(bimDraft.floor_index))
        : selectedBimEl.floorIndex,
      manual_edit: true,
    };
    if (selectedBimEl.kind === "wall") patch.tag = bimDraft.code.trim();
    else patch.code = bimDraft.code.trim();

    const zOff = Number(bimDraft.z_offset_m);
    if (Number.isFinite(zOff)) patch.z_offset_m = Number(zOff.toFixed(4));

    const addPos = (key) => {
      const n = Number(bimDraft[key]);
      if (Number.isFinite(n) && n > 0) patch[key] = Number(n.toFixed(4));
    };
    if (selectedBimEl.kind === "wall") {
      addPos("thickness_m");
      addPos("height_m");
    } else if (selectedBimEl.kind === "column") {
      addPos("width_m");
      addPos("depth_m");
      addPos("height_m");
    } else if (selectedBimEl.kind === "beam" || selectedBimEl.kind === "tie_beam") {
      addPos("width_m");
      addPos("depth_m");
    } else if (selectedBimEl.kind === "footing") {
      addPos("width_m");
      addPos("length_m");
      addPos("depth_m");
    } else if (selectedBimEl.kind === "slab") {
      addPos("thickness_m");
    }
    if (selectedBimEl.discipline === "structural" || selectedBimEl.kind === "slab") {
      patch.concrete_grade = bimDraft.concrete_grade.trim();
    }
    await patchBimElement(selectedBimEl.id, patch);
  };

  // Adaptive Color Legend items
  const showMepLegend = viewerMode === "mep" && activeThemeSource === "mep";
  const bimLegendItems = useMemo(() => {
    if (showMepLegend) return [];
    try {
      return normalizeLegendItems(getBimColorLegend(bimColorMode, bimSceneData));
    } catch {
      return [];
    }
  }, [showMepLegend, bimColorMode, bimSceneData]);

  // Unified Color Theme dropdown value & handler
  const colorDropdownValue = showMepLegend ? `mep:${mepColorMode}` : `bim:${bimColorMode}`;
  const handleColorThemeChange = (val) => {
    if (val.startsWith("mep:")) {
      setMepColorMode(val.slice(4));
      setActiveThemeSource("mep");
    } else if (val.startsWith("bim:")) {
      setBimColorMode(val.slice(4));
      setActiveThemeSource("bim");
    }
  };

  const activeDesignIssues = useMemo(
    () => sceneData.issues.filter((i) => !i.is_verify),
    [sceneData.issues]
  );
  const totalIssuesCount = sceneData.clashes.length + activeDesignIssues.length;

  const btnStyle = (active = false) => ({
    padding: "3px 8px",
    fontSize: 11,
    fontFamily: "var(--f-mono)",
    cursor: "pointer",
    border: `1px solid ${active ? "var(--cobalt)" : "var(--ink-faint)"}`,
    background: active ? "var(--cobalt)" : "var(--surface-pop)",
    color: active ? "var(--accent-contrast)" : "var(--ink)",
    borderRadius: "var(--r-1)",
    whiteSpace: "nowrap",
  });

  const segBtnStyle = (active = false) => ({
    padding: "3px 9px",
    fontSize: 11,
    fontFamily: "var(--f-mono)",
    fontWeight: active ? 600 : 500,
    cursor: "pointer",
    border: "none",
    background: active ? "var(--cobalt)" : "transparent",
    color: active ? "var(--accent-contrast)" : "var(--ink-soft)",
    borderRadius: "var(--r-1)",
    whiteSpace: "nowrap",
  });

  const tabBtnStyle = (active = false) => ({
    flex: 1,
    padding: "7px 8px",
    fontSize: 11,
    fontFamily: "var(--f-mono)",
    fontWeight: active ? 700 : 500,
    letterSpacing: "0.04em",
    textTransform: "uppercase",
    cursor: "pointer",
    border: "none",
    borderBottom: `2px solid ${active ? "var(--cobalt)" : "transparent"}`,
    background: active ? "var(--paper-cream)" : "var(--paper-bright)",
    color: active ? "var(--cobalt)" : "var(--ink-muted)",
    whiteSpace: "nowrap",
  });

  const inputStyle = {
    width: 84,
    fontFamily: "var(--f-mono)",
    fontSize: 11.5,
    padding: "2px 5px",
    background: "var(--surface-pop)",
    color: "var(--ink)",
    border: "1px solid var(--ink-faint)",
    borderRadius: "var(--r-1)",
  };

  const panelCard = {
    background: "var(--paper-bright)",
    color: "var(--ink)",
    borderColor: "var(--ink-faint)",
    fontSize: 12,
  };

  const buildCanRun = buildOpts.architectural || buildOpts.structural || buildOpts.mep;
  const activeTitle = mechx.project?.name || projectName || sheetLabel || "3D BIM";
  const selectedBimId = selected?.type === "bim" ? selected.id : null;

  return (
    <div
      data-mep-view3d="1"
      style={{
        position: "fixed",
        inset: 0,
        zIndex: Z.modal,
        background: "var(--paper-bright)",
        color: "var(--ink)",
        display: "flex",
        flexDirection: "column",
      }}
    >
      {/* ── Mode-Aware Simplified Top Bar (Single Clean Row) ─────────────────── */}
      <div style={{ position: "relative", flexShrink: 0 }}>
        <div
          data-bim-topbar="1"
          style={{
            height: 44,
            background: "var(--paper-cream)",
            borderBottom: "1px solid var(--ink-faint)",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            padding: "0 10px",
            overflowX: "auto",
          }}
        >
          {/* Left: View mode pill + Project Title + [Inspect BIM | MEP Authoring] */}
          <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0, flexShrink: 0 }}>
            {viewModeToggle || (
              <span style={{ ...S.chip, fontWeight: 600 }}>{tx("3D BIM")}</span>
            )}
            <strong
              title={activeTitle}
              style={{
                fontFamily: "var(--f-display)",
                fontSize: 13,
                whiteSpace: "nowrap",
                maxWidth: 150,
                overflow: "hidden",
                textOverflow: "ellipsis",
              }}
            >
              {activeTitle}
            </strong>

            <div
              role="group"
              data-viewer-mode-switch="1"
              aria-label={tx("Viewer mode")}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 2,
                padding: 2,
                background: "var(--paper-bright)",
                border: "1px solid var(--ink-faint)",
                borderRadius: "var(--r-1)",
              }}
            >
              <button
                type="button"
                data-mode-inspect="1"
                style={segBtnStyle(viewerMode === "inspect")}
                onClick={() => handleViewerModeChange("inspect")}
              >
                {tx("Inspect BIM")}
              </button>
              <button
                type="button"
                data-mode-mep="1"
                style={segBtnStyle(viewerMode === "mep")}
                onClick={() => handleViewerModeChange("mep")}
              >
                {tx("MEP Authoring")}
              </button>
            </div>
          </div>

          {/* Center: Color Theme dropdown + Undo / Redo */}
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 11, color: "var(--ink-muted)" }}>
              <span style={{ fontFamily: "var(--f-mono)", textTransform: "uppercase", fontSize: 9.5, letterSpacing: "0.08em" }}>
                {tx("Color")}
              </span>
              <select
                aria-label={tx("Color theme")}
                data-bim-color-theme="1"
                value={colorDropdownValue}
                onChange={(e) => handleColorThemeChange(e.target.value)}
                style={{
                  fontSize: 11,
                  fontFamily: "var(--f-mono)",
                  padding: "3px 7px",
                  background: "var(--surface-pop)",
                  color: "var(--ink)",
                  border: "1px solid var(--ink-faint)",
                  borderRadius: "var(--r-1)",
                  cursor: "pointer",
                }}
              >
                <optgroup label={tx("BIM Model")}>
                  {bimColorModeList.map((m) => (
                    <option key={`bim:${m.id}`} value={`bim:${m.id}`}>
                      {tx(m.label)}
                    </option>
                  ))}
                </optgroup>
                {viewerMode === "mep" && (
                  <optgroup label={tx("MEP Network")}>
                    {MEP_COLOR_MODES.map((m) => (
                      <option key={`mep:${m.id}`} value={`mep:${m.id}`}>
                        {tx(m.label)}
                      </option>
                    ))}
                  </optgroup>
                )}
              </select>
            </label>

            <div style={{ width: 1, height: 18, background: "var(--ink-faint)" }} />

            <div style={{ display: "inline-flex", alignItems: "center", gap: 3 }}>
              <button
                type="button"
                style={btnStyle(false)}
                disabled={!historyCounts.past}
                onClick={handleUndo}
                title={tx("Undo (Ctrl+Z)")}
              >
                ↶
              </button>
              <button
                type="button"
                style={btnStyle(false)}
                disabled={!historyCounts.future}
                onClick={handleRedo}
                title={tx("Redo (Ctrl+Y)")}
              >
                ↷
              </button>
            </div>
          </div>

          {/* Right: MEP Authoring actions (MEP mode only) + Build 3D BIM + Export IFC4 + Drawer toggles */}
          <div style={{ display: "flex", alignItems: "center", gap: 5, flexShrink: 0 }}>
            {viewerMode === "mep" && (
              <>
                <button
                  type="button"
                  style={btnStyle(tool === "draw")}
                  onClick={() => setTool((t) => (t === "draw" ? "select" : "draw"))}
                >
                  {tx("Route 3D (D)")}
                </button>
                <button
                  type="button"
                  style={btnStyle(tool === "split")}
                  onClick={() => setTool((t) => (t === "split" ? "select" : "split"))}
                >
                  {tx("Insert Tee (T)")}
                </button>
                {tool === "draw" && (
                  <>
                    <select
                      value={routing.service}
                      onChange={(e) => setRouting((r) => setRoutingService(r, e.target.value))}
                      style={{
                        fontSize: 11,
                        padding: "3px 5px",
                        background: "var(--surface-pop)",
                        color: "var(--ink)",
                        border: "1px solid var(--ink-faint)",
                        borderRadius: "var(--r-1)",
                      }}
                    >
                      {ALL_SERVICES.map((svc) => (
                        <option key={svc} value={svc}>
                          {SERVICE_LABELS[svc].code} · {SERVICE_LABELS[svc].name}
                        </option>
                      ))}
                    </select>
                    {["X", "Y", "Z"].map((ax) => (
                      <button
                        key={ax}
                        type="button"
                        style={btnStyle(routing.axisLock === ax)}
                        onClick={() => setRouting((r) => setRoutingAxisLock(r, ax))}
                        title={ax === "Z" ? tx("Vertical Z riser/drop lock") : tx("Orthogonal {{ax}} axis lock", { ax })}
                      >
                        {ax}
                      </button>
                    ))}
                    {routing.chain.length > 0 && (
                      <button
                        type="button"
                        style={btnStyle(false)}
                        onClick={() => setRouting((r) => ({ ...r, chain: [], previewPoint: null, snapTarget: null }))}
                      >
                        {tx("End Run")}
                      </button>
                    )}
                  </>
                )}
                {projectId && (
                  <button
                    type="button"
                    style={btnStyle(false)}
                    disabled={busy}
                    onClick={() => persistAndResolve(mechx)}
                  >
                    {busy ? tx("Solving…") : tx("Solve & Clash Check")}
                  </button>
                )}
                <div style={{ width: 1, height: 18, background: "var(--ink-faint)" }} />
              </>
            )}

            {projectId && (
              <>
                <button
                  type="button"
                  data-build-bim-btn="1"
                  style={btnStyle(buildPopoverOpen)}
                  disabled={busy}
                  onClick={() => setBuildPopoverOpen((v) => !v)}
                  title={tx("Generate 3D Architectural, Structural, and MEP BIM from project drawings")}
                >
                  {tx("Build 3D BIM")}
                </button>
                <button
                  type="button"
                  style={btnStyle(false)}
                  disabled={busy}
                  onClick={handleExportIfc4}
                  title={tx("Export unified IFC4 (active disciplines)")}
                >
                  {tx("Export IFC4")}
                </button>
              </>
            )}

            <button
              type="button"
              style={btnStyle(leftOpen)}
              onClick={() => setLeftOpen((v) => !v)}
              title={tx("Toggle left panel")}
            >
              ◧
            </button>
            <button
              type="button"
              style={btnStyle(rightOpen)}
              onClick={() => setRightOpen((v) => !v)}
              title={tx("Toggle right panel")}
            >
              ◨
            </button>
            {onClose && (
              <button type="button" style={btnStyle(false)} onClick={onClose} title={tx("Close (Esc)")}>
                ×
              </button>
            )}
          </div>
        </div>

        {/* ── Build 3D BIM Popover ──────────────────────────────────────────── */}
        {projectId && buildPopoverOpen && (
          <div
            data-build-bim-popover="1"
            style={{
              position: "absolute",
              top: "100%",
              right: 14,
              marginTop: 4,
              width: 310,
              zIndex: Z.popover,
              background: "var(--paper-cream)",
              color: "var(--ink)",
              border: "1px solid var(--cobalt)",
              borderRadius: "var(--r-1)",
              boxShadow: "var(--shadow-2)",
              padding: 12,
              display: "flex",
              flexDirection: "column",
              gap: 8,
              fontSize: 12,
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <strong style={{ fontFamily: "var(--f-display)", fontSize: 13 }}>{tx("Build 3D BIM")}</strong>
              <button
                type="button"
                style={{ ...btnStyle(false), padding: "1px 6px" }}
                onClick={() => setBuildPopoverOpen(false)}
                title={tx("Close")}
              >
                ×
              </button>
            </div>

            <div>
              <div style={S.monoLabel}>{tx("Disciplines")}</div>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 5, fontSize: 11.5 }}>
                <label style={{ display: "flex", alignItems: "center", gap: 4 }}>
                  <input
                    type="checkbox"
                    checked={buildOpts.architectural}
                    onChange={(e) => setBuildOpts((o) => ({ ...o, architectural: e.target.checked }))}
                  />
                  {tx("Architectural")}
                </label>
                <label style={{ display: "flex", alignItems: "center", gap: 4 }}>
                  <input
                    type="checkbox"
                    checked={buildOpts.structural}
                    onChange={(e) => setBuildOpts((o) => ({ ...o, structural: e.target.checked }))}
                  />
                  {tx("Structural")}
                </label>
                <label style={{ display: "flex", alignItems: "center", gap: 4 }}>
                  <input
                    type="checkbox"
                    checked={buildOpts.mep}
                    onChange={(e) => setBuildOpts((o) => ({ ...o, mep: e.target.checked }))}
                  />
                  {tx("MEP")}
                </label>
              </div>
            </div>

            <div>
              <div style={S.monoLabel}>{tx("Options")}</div>
              <div style={{ display: "flex", flexDirection: "column", gap: 4, marginTop: 5, fontSize: 11.5 }}>
                <label style={{ display: "flex", alignItems: "center", gap: 5 }}>
                  <input
                    type="checkbox"
                    checked={buildOpts.forceLevels}
                    onChange={(e) => setBuildOpts((o) => ({ ...o, forceLevels: e.target.checked }))}
                  />
                  {tx("Re-detect Floors")}
                </label>
                <label style={{ display: "flex", alignItems: "center", gap: 5 }}>
                  <input
                    type="checkbox"
                    checked={buildOpts.forceAlign}
                    onChange={(e) => setBuildOpts((o) => ({ ...o, forceAlign: e.target.checked }))}
                  />
                  {tx("Re-align Grids")}
                </label>
              </div>
            </div>

            <div style={{ display: "flex", gap: 6, marginTop: 2 }}>
              <button
                type="button"
                style={{ ...btnStyle(true), flex: 1 }}
                disabled={busy || !buildCanRun}
                onClick={handleBuild3dBim}
              >
                {busy ? tx("Building 3D BIM…") : tx("Run Build 3D BIM")}
              </button>
              <button type="button" style={btnStyle(false)} onClick={() => setBuildPopoverOpen(false)}>
                {tx("Close")}
              </button>
            </div>

            {buildSummary && (
              <div
                style={{
                  padding: "6px 8px",
                  background: "var(--tint-active)",
                  border: "1px solid var(--c-positive)",
                  borderRadius: "var(--r-1)",
                  fontSize: 11,
                  fontFamily: "var(--f-mono)",
                  color: "var(--ink)",
                  lineHeight: 1.5,
                }}
              >
                {tx("Levels: {{levels}} · Sheets: {{sheets}} · Arch: {{arch}} · Struct: {{struct}} · MEP: {{mep}} · Clashes: {{clashes}}", {
                  levels: summaryCount(buildSummary.levels),
                  sheets: summaryCount(buildSummary.sheets_aligned),
                  arch: summaryCount(buildSummary.architectural),
                  struct: summaryCount(buildSummary.structural),
                  mep: summaryCount(buildSummary.mep),
                  clashes: summaryCount(buildSummary.clashes),
                })}
              </div>
            )}
          </div>
        )}
      </div>

      {/* ── Main 3-Column Viewport + Left/Right Drawers ─────────────────────── */}
      <div style={{ flex: 1, display: "flex", minHeight: 0, position: "relative" }}>
        {/* ── Clean Left Sidebar (Tabbed: Model | Alignment) ────────────────── */}
        {leftOpen && (
          <div
            style={{
              width: 274,
              ...panelCard,
              borderRight: "1px solid var(--ink-faint)",
              display: "flex",
              flexDirection: "column",
              flexShrink: 0,
              minHeight: 0,
            }}
          >
            {/* Left Sidebar Tab Header */}
            <div style={{ display: "flex", borderBottom: "1px solid var(--ink-faint)", flexShrink: 0 }}>
              <button
                type="button"
                data-left-tab="model"
                style={tabBtnStyle(leftTab === "model")}
                onClick={() => setLeftTab("model")}
              >
                {tx("Model")}
              </button>
              <button
                type="button"
                data-left-tab="alignment"
                style={tabBtnStyle(leftTab === "alignment")}
                onClick={() => setLeftTab("alignment")}
              >
                {tx("Alignment")}
                {sheetAlignmentsList.length > 0 ? ` (${sheetAlignmentsList.length})` : ""}
              </button>
            </div>

            <div style={{ flex: 1, overflowY: "auto", minHeight: 0 }}>
              {leftTab === "model" && (
                <>
                  {/* Disciplines */}
                  <div style={S.panelSection} data-bim-layers="1">
                    <div style={S.monoLabel}>{tx("Disciplines")}</div>
                    <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 8, fontSize: 11.5 }}>
                      {/* Architectural */}
                      <div>
                        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                          <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                            <input type="checkbox" checked={showArch} onChange={(e) => setShowArch(e.target.checked)} />
                            <span>{tx("Architectural")}</span>
                            {bimSceneData.counts.architectural > 0 && (
                              <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                                {bimSceneData.counts.architectural}
                              </span>
                            )}
                          </label>
                          <span style={{ fontFamily: "var(--f-mono)", fontSize: 10.5, color: "var(--ink-muted)" }}>
                            {Math.round(archOpacity * 100)}%
                          </span>
                        </div>
                        <input
                          type="range"
                          min="0.1"
                          max="1"
                          step="0.05"
                          value={archOpacity}
                          disabled={!showArch}
                          onChange={(e) => setArchOpacity(Number(e.target.value))}
                          aria-label={tx("Architectural opacity")}
                          style={{ width: "100%", marginTop: 2 }}
                        />
                      </div>

                      {/* Finishes */}
                      <div data-bim-finishes-layer="1">
                        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                          <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                            <input type="checkbox" checked={showFinishes} onChange={(e) => setShowFinishes(e.target.checked)} />
                            <span>{tx("Finishes")}</span>
                            {bimSceneData.counts.coverings > 0 && (
                              <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                                {bimSceneData.counts.coverings}
                              </span>
                            )}
                          </label>
                          <span style={{ fontFamily: "var(--f-mono)", fontSize: 10.5, color: "var(--ink-muted)" }}>
                            {Math.round(finishOpacity * 100)}%
                          </span>
                        </div>
                        <input
                          type="range"
                          min="0.1"
                          max="1"
                          step="0.05"
                          value={finishOpacity}
                          disabled={!showFinishes}
                          onChange={(e) => setFinishOpacity(Number(e.target.value))}
                          aria-label={tx("Finishes opacity")}
                          style={{ width: "100%", marginTop: 2 }}
                        />
                      </div>

                      {/* Structural */}
                      <div>
                        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                          <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                            <input type="checkbox" checked={showStruct} onChange={(e) => setShowStruct(e.target.checked)} />
                            <span>{tx("Structural")}</span>
                            {bimSceneData.counts.structural > 0 && (
                              <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                                {bimSceneData.counts.structural}
                              </span>
                            )}
                          </label>
                          <span style={{ fontFamily: "var(--f-mono)", fontSize: 10.5, color: "var(--ink-muted)" }}>
                            {Math.round(structOpacity * 100)}%
                          </span>
                        </div>
                        <input
                          type="range"
                          min="0.1"
                          max="1"
                          step="0.05"
                          value={structOpacity}
                          disabled={!showStruct}
                          onChange={(e) => setStructOpacity(Number(e.target.value))}
                          aria-label={tx("Structural opacity")}
                          style={{ width: "100%", marginTop: 2 }}
                        />
                      </div>

                      {/* MEP (only when MEP elements exist OR in MEP Authoring mode) */}
                      {(hasMepElements || viewerMode === "mep") && (
                        <div>
                          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                            <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                              <input type="checkbox" checked={showMep} onChange={(e) => setShowMep(e.target.checked)} />
                              <span>{tx("MEP")}</span>
                              {sceneData.edges.length > 0 && (
                                <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                                  {sceneData.edges.length}
                                </span>
                              )}
                            </label>
                            <span style={{ fontFamily: "var(--f-mono)", fontSize: 10.5, color: "var(--ink-muted)" }}>
                              {Math.round(mepOpacity * 100)}%
                            </span>
                          </div>
                          <input
                            type="range"
                            min="0.1"
                            max="1"
                            step="0.05"
                            value={mepOpacity}
                            disabled={!showMep}
                            onChange={(e) => setMepOpacity(Number(e.target.value))}
                            aria-label={tx("MEP opacity")}
                            style={{ width: "100%", marginTop: 2 }}
                          />
                        </div>
                      )}
                    </div>

                    {projectId && bimSceneData.counts.unreviewed > 0 && (
                      <button
                        type="button"
                        style={{
                          ...btnStyle(false),
                          width: "100%",
                          marginTop: 10,
                          borderColor: "var(--c-warning)",
                          color: "var(--c-warning)",
                        }}
                        disabled={busy}
                        onClick={handleAcceptBimProposals}
                      >
                        {tx("Accept All Proposals ({{n}})", { n: bimSceneData.counts.unreviewed })}
                      </button>
                    )}

                    <div style={{ fontSize: 10.5, color: "var(--ink-muted)", marginTop: 7 }}>
                      {bimSceneData.counts.total > 0
                        ? tx("{{n}} BIM elements · {{u}} proposed", {
                            n: bimSceneData.counts.total,
                            u: bimSceneData.counts.unreviewed,
                          })
                        : storeysMeta.some((s) => s.has_glb)
                          ? tx("IFC GLB shell ({{n}} storeys)", { n: storeysMeta.filter((s) => s.has_glb).length })
                          : tx("No 3D BIM built yet — click Build 3D BIM")}
                    </div>
                  </div>

                  {/* Storeys with 1-click Solo */}
                  <div style={S.panelSection}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <span style={S.monoLabel}>{tx("Storeys")}</span>
                      <button
                        type="button"
                        style={{
                          fontSize: 10.5,
                          fontFamily: "var(--f-mono)",
                          background: visibleFloors ? "var(--tint-select)" : "transparent",
                          border: visibleFloors ? "1px solid var(--cobalt)" : "none",
                          borderRadius: "var(--r-1)",
                          padding: visibleFloors ? "1px 6px" : "0 2px",
                          color: "var(--cobalt)",
                          cursor: "pointer",
                        }}
                        onClick={() => setVisibleFloors(null)}
                      >
                        {tx("All")}
                      </button>
                    </div>
                    <div style={{ display: "flex", flexDirection: "column", gap: 4, marginTop: 7 }}>
                      {displayFloors.map((f) => {
                        const idx = f.index;
                        const checked = !visibleFloors || visibleFloors.has(idx);
                        const isSolo = Boolean(visibleFloors && visibleFloors.size === 1 && visibleFloors.has(idx));
                        const sign = f.elevationM >= 0 ? "+" : "";
                        const storeySwatch =
                          bimColorMode === "storey" && typeof storeyColorForIndex === "function"
                            ? storeyColorForIndex(idx)
                            : null;
                        return (
                          <div
                            key={idx}
                            style={{
                              display: "flex",
                              alignItems: "center",
                              justifyContent: "space-between",
                              gap: 4,
                              padding: "2px 4px",
                              borderRadius: "var(--r-1)",
                              background: isSolo ? "var(--tint-select)" : "transparent",
                              fontSize: 11.5,
                            }}
                          >
                            <label
                              style={{
                                display: "flex",
                                alignItems: "center",
                                gap: 5,
                                minWidth: 0,
                                flex: 1,
                                cursor: "pointer",
                              }}
                            >
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => {
                                  const next = new Set(
                                    visibleFloors || displayFloors.map((fl) => fl.index)
                                  );
                                  if (next.has(idx)) next.delete(idx);
                                  else next.add(idx);
                                  setVisibleFloors(next.size === displayFloors.length ? null : next);
                                }}
                              />
                              {storeySwatch && (
                                <span
                                  style={{
                                    width: 8,
                                    height: 8,
                                    borderRadius: 2,
                                    backgroundColor: storeySwatch,
                                    flexShrink: 0,
                                  }}
                                />
                              )}
                              <span
                                title={f.name}
                                style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                              >
                                {f.name}
                              </span>
                            </label>
                            <span
                              style={{
                                fontFamily: "var(--f-mono)",
                                fontSize: 10.5,
                                color: "var(--ink-muted)",
                                whiteSpace: "nowrap",
                              }}
                            >
                              {`${sign}${f.elevationM.toFixed(1)}m`}
                            </span>
                            <button
                              type="button"
                              data-storey-solo={idx}
                              onClick={() => handleSoloFloor(idx)}
                              title={isSolo ? tx("Show all storeys") : tx("Isolate {{floor}}", { floor: f.name })}
                              style={{
                                padding: "1px 5px",
                                fontSize: 9.5,
                                fontFamily: "var(--f-mono)",
                                cursor: "pointer",
                                border: `1px solid ${isSolo ? "var(--cobalt)" : "var(--ink-faint)"}`,
                                background: isSolo ? "var(--cobalt)" : "var(--surface-pop)",
                                color: isSolo ? "var(--accent-contrast)" : "var(--ink-muted)",
                                borderRadius: "var(--r-1)",
                                flexShrink: 0,
                              }}
                            >
                              {tx("Solo")}
                            </button>
                          </div>
                        );
                      })}
                    </div>
                  </div>

                  {/* Helpers: Structural Grids, Floor Planes, Section Box */}
                  <div style={S.panelSection}>
                    <div style={S.monoLabel}>{tx("Helpers")}</div>
                    <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 7, fontSize: 11.5 }}>
                      <label style={{ display: "flex", alignItems: "center", justifyContent: "space-between", cursor: "pointer" }}>
                        <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <input type="checkbox" checked={showGrids} onChange={(e) => setShowGrids(e.target.checked)} />
                          <span>{tx("Structural Grids")}</span>
                        </span>
                        {bimSceneData.counts.grids > 0 && (
                          <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                            {bimSceneData.counts.grids}
                          </span>
                        )}
                      </label>

                      <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                        <input
                          type="checkbox"
                          checked={showLandscape}
                          onChange={(e) => {
                            const next = e.target.checked;
                            setShowLandscape(next);
                            const lsGrp = bimGroupRef.current?.getObjectByName("bimLandscapeGroup");
                            if (lsGrp) {
                              lsGrp.visible = next;
                              engineRef.current?.requestRender?.();
                            }
                          }}
                        />
                        <span>{tx("Ground & Landscape")}</span>
                      </label>

                      <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                        <input
                          type="checkbox"
                          checked={showSiteInfra}
                          onChange={(e) => {
                            const next = e.target.checked;
                            setShowSiteInfra(next);
                            const siGrp = bimGroupRef.current?.getObjectByName("bimSiteInfra");
                            const ssGrp = bimGroupRef.current?.getObjectByName("bimSiteStructures");
                            if (siGrp) siGrp.visible = next;
                            if (ssGrp) ssGrp.visible = next;
                            engineRef.current?.requestRender?.();
                          }}
                        />
                        <span>{tx("Roads & Site Infra")}</span>
                      </label>

                      <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                        <input
                          type="checkbox"
                          checked={showFloorPlanes}
                          onChange={(e) => setShowFloorPlanes(e.target.checked)}
                        />
                        <span>{tx("Floor Planes")}</span>
                      </label>

                      <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                        <input
                          type="checkbox"
                          checked={sectionBox.enabled}
                          onChange={(e) => setSectionBox((b) => ({ ...b, enabled: e.target.checked }))}
                        />
                        <span>{tx("Section Box")}</span>
                      </label>
                    </div>

                    {sectionBox.enabled && (
                      <div
                        style={{
                          display: "flex",
                          flexDirection: "column",
                          gap: 5,
                          marginTop: 8,
                          paddingTop: 8,
                          borderTop: "1px dashed var(--ink-faint)",
                          fontSize: 11,
                        }}
                      >
                        {[
                          [0, "X"],
                          [1, "Z (Up)"],
                          [2, "Y"],
                        ].map(([axis, label]) => (
                          <div key={axis}>
                            <div style={{ display: "flex", justifyContent: "space-between", color: "var(--ink-muted)" }}>
                              <span>{label}</span>
                              <span style={{ fontFamily: "var(--f-mono)" }}>
                                {sectionBox.min[axis].toFixed(1)}..{sectionBox.max[axis].toFixed(1)}m
                              </span>
                            </div>
                            <div style={{ display: "flex", gap: 4 }}>
                              <input
                                type="range"
                                min={sectionBox.bounds.min[axis]}
                                max={sectionBox.bounds.max[axis]}
                                step="0.2"
                                value={sectionBox.min[axis]}
                                onChange={(e) => setSectionBox((b) => updateSectionBoxFace(b, axis, "min", e.target.value))}
                                style={{ width: "50%" }}
                              />
                              <input
                                type="range"
                                min={sectionBox.bounds.min[axis]}
                                max={sectionBox.bounds.max[axis]}
                                step="0.2"
                                value={sectionBox.max[axis]}
                                onChange={(e) => setSectionBox((b) => updateSectionBoxFace(b, axis, "max", e.target.value))}
                                style={{ width: "50%" }}
                              />
                            </div>
                          </div>
                        ))}
                        <button
                          type="button"
                          style={btnStyle(false)}
                          onClick={() => setSectionBox((b) => resetSectionBoxBounds(b, combinedBounds))}
                        >
                          {tx("Reset Box")}
                        </button>
                      </div>
                    )}
                  </div>

                  {/* MEP Authoring Section (ONLY shown in MEP mode) */}
                  {viewerMode === "mep" && (
                    <>
                      <div style={S.panelSection}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                          <span style={S.monoLabel}>{tx("3D Work Plane")}</span>
                          <label style={{ fontSize: 11, display: "flex", alignItems: "center", gap: 4 }}>
                            <input
                              type="checkbox"
                              checked={showWorkPlane}
                              onChange={(e) => setShowWorkPlane(e.target.checked)}
                            />
                            {tx("Show")}
                          </label>
                        </div>
                        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6, marginTop: 6 }}>
                          <select
                            value={workPlaneMode}
                            onChange={(e) => setWorkPlaneMode(e.target.value)}
                            style={{ ...inputStyle, width: "100%" }}
                          >
                            {WORK_PLANE_MODES.map((m) => (
                              <option key={m.id} value={m.id}>{tx(m.label)}</option>
                            ))}
                          </select>
                          <select
                            value={workPlaneFloor}
                            onChange={(e) => setWorkPlaneFloor(Number(e.target.value))}
                            disabled={workPlaneMode === "custom"}
                            style={{ ...inputStyle, width: "100%" }}
                          >
                            {displayFloors.map((f) => (
                              <option key={f.index} value={f.index}>{f.name}</option>
                            ))}
                          </select>
                        </div>
                        {workPlaneMode === "custom" && (
                          <label style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 6, fontSize: 11.5 }}>
                            <span>{tx("Elevation Z (m)")}</span>
                            <input
                              type="number"
                              step="0.1"
                              value={workPlaneCustomZ}
                              onChange={(e) => setWorkPlaneCustomZ(Number(e.target.value))}
                              style={{ ...inputStyle, width: 76 }}
                            />
                          </label>
                        )}
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 6, fontSize: 11 }}>
                          <span style={{ fontFamily: "var(--f-mono)" }}>{tx("Z = {{z}} m", { z: activeWorkPlaneY.toFixed(2) })}</span>
                          <select value={gridStepM} onChange={(e) => setGridStepM(Number(e.target.value))} style={{ ...inputStyle, width: "auto" }}>
                            <option value={0.1}>{tx("0.10 m snap")}</option>
                            <option value={0.25}>{tx("0.25 m snap")}</option>
                            <option value={0.5}>{tx("0.50 m snap")}</option>
                            <option value={1.0}>{tx("1.00 m snap")}</option>
                          </select>
                        </div>

                        {tool === "draw" && routing.chain.length > 0 && (
                          <div style={{ marginTop: 8, paddingTop: 8, borderTop: "1px dashed var(--ink-faint)" }}>
                            <div style={S.monoLabel}>{tx("Vertical Riser / Drop Step")}</div>
                            <div style={{ display: "flex", gap: 4, marginTop: 4 }}>
                              <select
                                value={riserTargetFloor}
                                onChange={(e) => setRiserTargetFloor(Number(e.target.value))}
                                style={{ ...inputStyle, flex: 1, width: "auto" }}
                              >
                                {displayFloors.map((f) => (
                                  <option key={f.index} value={f.index}>{f.name}</option>
                                ))}
                              </select>
                              <input
                                type="number"
                                step="0.1"
                                placeholder={tx("ΔZ m")}
                                value={elevationDeltaInput}
                                onChange={(e) => setElevationDeltaInput(e.target.value)}
                                style={{ ...inputStyle, width: 58 }}
                                title={tx("Optional exact Z delta in meters (0 = use target floor ceiling)")}
                              />
                              <button type="button" style={btnStyle(false)} onClick={handleInsertRiserToFloor}>
                                {tx("Riser")}
                              </button>
                            </div>
                          </div>
                        )}
                      </div>

                      <div style={S.panelSection}>
                        <div style={S.monoLabel}>{tx("MEP Services")}</div>
                        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 4, marginTop: 7 }}>
                          {ALL_SERVICES.map((svc) => {
                            const on = visibleServices.has(svc);
                            const swatch = SERVICE_COLORS[svc];
                            return (
                              <label key={svc} style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 11 }}>
                                <input
                                  type="checkbox"
                                  checked={on}
                                  onChange={() => {
                                    const next = new Set(visibleServices);
                                    if (next.has(svc)) next.delete(svc);
                                    else next.add(svc);
                                    setVisibleServices(next);
                                  }}
                                />
                                <span style={{ width: 9, height: 9, backgroundColor: swatch, display: "inline-block", flexShrink: 0 }} />
                                <span>{SERVICE_LABELS[svc].code}</span>
                              </label>
                            );
                          })}
                        </div>
                        <div style={{ display: "flex", gap: 12, marginTop: 8, paddingTop: 6, borderTop: "1px dashed var(--ink-faint)", fontSize: 11 }}>
                          <label style={{ display: "flex", alignItems: "center", gap: 4 }}>
                            <input type="checkbox" checked={showRooms} onChange={(e) => setShowRooms(e.target.checked)} />
                            {tx("HVAC Rooms")}
                          </label>
                          <label style={{ display: "flex", alignItems: "center", gap: 4 }}>
                            <input type="checkbox" checked={showClashes} onChange={(e) => setShowClashes(e.target.checked)} />
                            {tx("Clashes")}
                          </label>
                        </div>
                      </div>
                    </>
                  )}
                </>
              )}

              {/* Alignment Tab */}
              {leftTab === "alignment" && (
                <div style={S.panelSection} data-bim-sheet-alignment="1">
                  <div style={S.monoLabel}>{tx("Sheet Alignment")}</div>
                  {!projectId ? (
                    <div style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 6 }}>
                      {tx("Save or open a project to manage sheet alignment.")}
                    </div>
                  ) : sheetAlignmentsList.length === 0 ? (
                    <div style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 6 }}>
                      {tx("No aligned sheets yet. Run Build 3D BIM to align plan sheets.")}
                    </div>
                  ) : (
                    <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 8 }}>
                      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                        {sheetAlignmentsList.map((al) => {
                          const lackingGrids = al.matchedGrids.length === 0;
                          const active = alignSheetId === al.sheetId;
                          return (
                            <button
                              key={al.sheetId}
                              type="button"
                              onClick={() => setAlignSheetId(al.sheetId)}
                              style={{
                                textAlign: "left",
                                padding: "5px 7px",
                                background: active ? "var(--tint-select)" : "var(--surface-pop)",
                                border: `1px solid ${active ? "var(--cobalt)" : "var(--ink-faint)"}`,
                                borderRadius: "var(--r-1)",
                                color: "var(--ink)",
                                cursor: "pointer",
                                fontSize: 11,
                              }}
                            >
                              <div style={{ display: "flex", justifyContent: "space-between", gap: 4 }}>
                                <span style={{ fontFamily: "var(--f-mono)", fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                                  {al.floorName || al.sheetId}
                                </span>
                                <span style={{ fontSize: 10, color: lackingGrids ? "var(--c-warning)" : "var(--c-positive)", whiteSpace: "nowrap" }}>
                                  {alignMethodLabel(al.method)}
                                </span>
                              </div>
                              <div style={{ fontSize: 10, color: "var(--ink-muted)", marginTop: 2 }}>
                                {al.matchedGrids.length > 0
                                  ? tx("Grids: {{grids}}", { grids: al.matchedGrids.join(", ") })
                                  : tx("No grids matched — manual offset available")}
                              </div>
                            </button>
                          );
                        })}
                      </div>

                      {alignSheetId && (
                        <div style={{ paddingTop: 8, borderTop: "1px dashed var(--ink-faint)", display: "flex", flexDirection: "column", gap: 6 }}>
                          <div style={{ fontSize: 10.5, color: "var(--ink-muted)", fontFamily: "var(--f-mono)", wordBreak: "break-all" }}>
                            {tx("Manual Offset · {{sheet}}", { sheet: alignSheetId })}
                          </div>
                          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                            <label style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: 10.5 }}>
                              <span>{tx("dX (m)")}</span>
                              <input
                                type="number"
                                step="0.1"
                                value={alignDx}
                                onChange={(e) => setAlignDx(e.target.value)}
                                style={{ ...inputStyle, width: "100%" }}
                              />
                            </label>
                            <label style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: 10.5 }}>
                              <span>{tx("dY (m)")}</span>
                              <input
                                type="number"
                                step="0.1"
                                value={alignDy}
                                onChange={(e) => setAlignDy(e.target.value)}
                                style={{ ...inputStyle, width: "100%" }}
                              />
                            </label>
                          </div>
                          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                            <button
                              type="button"
                              style={{ ...btnStyle(false), width: "100%" }}
                              disabled={busy}
                              onClick={() => handleApplySheetOffset(alignSheetId, alignDx, alignDy)}
                            >
                              {tx("Apply Offset")}
                            </button>
                            <button
                              type="button"
                              data-bim-pick-2-points="1"
                              style={{ ...btnStyle(true), width: "100%" }}
                              disabled={busy}
                              onClick={() => setAlignPickerOpen(true)}
                            >
                              {tx("Pick 2 Points")}
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        )}

        {/* ── Center WebGL Viewport ─────────────────────────────────────────── */}
        <div ref={mountRef} style={{ flex: 1, position: "relative", overflow: "hidden", minWidth: 0 }}>
          {lost && (
            <div
              style={{
                position: "absolute",
                inset: 0,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                background: "var(--scrim)",
                color: "var(--accent-contrast)",
                zIndex: Z.modal,
              }}
            >
              {tx("WebGL graphics context lost. Close and reopen the 3D view.")}
            </div>
          )}

          {errorMsg && (
            <div
              style={{
                position: "absolute",
                top: 10,
                left: 10,
                maxWidth: 420,
                padding: "6px 10px",
                background: "var(--paper-cream)",
                border: "1px solid var(--c-danger)",
                color: "var(--c-danger)",
                fontSize: 11.5,
                borderRadius: "var(--r-1)",
                zIndex: Z.popover,
              }}
            >
              {errorMsg}
            </div>
          )}

          {viewerMode === "mep" && tool === "draw" && routing.snapTarget && (
            <div
              style={{
                position: "absolute",
                bottom: 58,
                left: 12,
                ...S.chip,
                zIndex: Z.canvasUi,
              }}
            >
              {tx("Snap:")} {routing.snapTarget.label} ({routing.snapTarget.type})
            </div>
          )}

          {/* Lightweight Hover Tooltip (updated directly via DOM ref for 60fps orbit/pan) */}
          <div
            ref={hoverTooltipRef}
            data-bim-hover-tooltip="1"
            style={{
              ...S.tooltip,
              position: "absolute",
              top: 0,
              left: 0,
              display: "none",
              pointerEvents: "none",
              willChange: "transform",
              maxWidth: 320,
              overflow: "hidden",
              textOverflow: "ellipsis",
            }}
          />

          {/* Floating Bottom-Center Viewport Toolbar */}
          <BimViewportBar
            renderMode={renderMode}
            onRenderModeChange={setRenderMode}
            onCameraPreset={fitCamera}
            sectionBoxEnabled={sectionBox.enabled}
            onToggleSectionBox={() => setSectionBox((b) => ({ ...b, enabled: !b.enabled }))}
            hasBimSelection={Boolean(selectedBimId)}
            selectedBimId={selectedBimId}
            isolateBimId={isolateBimId}
            ghostOthersId={ghostOthersId}
            onIsolateSelected={() => toggleIsolateBim(selectedBimId)}
            onGhostOthersSelected={() => toggleGhostOthersBim(selectedBimId)}
            onClearVisibilityFilter={clearVisibilityFilters}
          />
        </div>

        {/* ── Clean Right Sidebar (Tabbed: Inspector | Issues (N)) ──────────── */}
        {rightOpen && (
          <div
            style={{
              width: 312,
              ...panelCard,
              borderLeft: "1px solid var(--ink-faint)",
              display: "flex",
              flexDirection: "column",
              flexShrink: 0,
              minHeight: 0,
            }}
          >
            {/* Right Sidebar Tab Header */}
            <div style={{ display: "flex", borderBottom: "1px solid var(--ink-faint)", flexShrink: 0 }}>
              <button
                type="button"
                data-right-tab="inspector"
                style={tabBtnStyle(rightTab === "inspector")}
                onClick={() => setRightTab("inspector")}
              >
                {tx("Inspector")}
              </button>
              <button
                type="button"
                data-right-tab="issues"
                style={tabBtnStyle(rightTab === "issues")}
                onClick={() => setRightTab("issues")}
              >
                {tx("Issues")} ({totalIssuesCount})
              </button>
            </div>

            <div style={{ flex: 1, overflowY: "auto", minHeight: 0 }}>
              {rightTab === "inspector" && (
                <>
                  {/* Compact Adaptive Legend */}
                  <div style={{ ...S.panelSection, padding: "10px 14px" }} data-bim-legend="1">
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <span style={S.monoLabel}>
                        {showMepLegend
                          ? tx("MEP Legend · {{mode}}", { mode: mepColorMode })
                          : tx("Legend · {{mode}}", {
                              mode:
                                bimColorModeList.find((m) => m.id === bimColorMode)?.label || bimColorMode,
                            })}
                      </span>
                    </div>

                    {!showMepLegend && bimLegendItems.length > 0 && (
                      <div
                        style={{
                          display: "flex",
                          flexWrap: "wrap",
                          gap: "5px 10px",
                          marginTop: 7,
                          fontSize: 11,
                        }}
                      >
                        {bimLegendItems.map((item) => (
                          <div
                            key={item.key}
                            style={{ display: "inline-flex", alignItems: "center", gap: 5, minWidth: 0 }}
                          >
                            <span
                              style={{
                                width: 9,
                                height: 9,
                                borderRadius: 2,
                                backgroundColor: item.color,
                                border: "1px solid var(--ink-faint)",
                                flexShrink: 0,
                              }}
                            />
                            <span style={{ color: "var(--ink-soft)" }}>{item.label}</span>
                            {item.count !== null && (
                              <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                                ({item.count})
                              </span>
                            )}
                          </div>
                        ))}
                      </div>
                    )}

                    {showMepLegend && mepColorMode === "service" && (
                      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 4, marginTop: 6, fontSize: 11 }}>
                        {ALL_SERVICES.map((svc) => (
                          <div key={svc} style={{ display: "flex", alignItems: "center", gap: 5 }}>
                            <span style={{ width: 9, height: 9, backgroundColor: SERVICE_COLORS[svc], display: "inline-block" }} />
                            <span>{SERVICE_LABELS[svc].name}</span>
                          </div>
                        ))}
                      </div>
                    )}

                    {showMepLegend && mepColorMode === "pressure" && (
                      <div style={{ marginTop: 6, fontSize: 11 }}>
                        <div style={{ display: "flex", height: 10, borderRadius: 2, overflow: "hidden" }}>
                          {[0, 0.5, 0.9, 1.0, 1.5, 2.0].map((r, idx) => (
                            <div
                              key={idx}
                              style={{
                                flex: 1,
                                backgroundColor: pressureHeatmapColor(
                                  r * sceneData.targetResidualKpa,
                                  sceneData.targetResidualKpa
                                ),
                              }}
                            />
                          ))}
                        </div>
                        <div style={{ display: "flex", justifyContent: "space-between", marginTop: 4, fontFamily: "var(--f-mono)" }}>
                          <span>{`<${Math.round(sceneData.targetResidualKpa)} kPa`}</span>
                          <span>{tx("Target {{v}} kPa", { v: Math.round(sceneData.targetResidualKpa) })}</span>
                          <span>{tx("High")}</span>
                        </div>
                      </div>
                    )}

                    {showMepLegend && mepColorMode === "velocity" && (
                      <div style={{ display: "flex", gap: 10, marginTop: 6, fontSize: 11 }}>
                        <span>● <span style={{ color: "var(--c-positive)" }}>{tx("OK")}</span></span>
                        <span>● <span style={{ color: "var(--cobalt)" }}>{tx("Low")}</span></span>
                        <span>● <span style={{ color: "var(--c-danger)" }}>{tx("High")}</span></span>
                      </div>
                    )}

                    {showMepLegend && mepColorMode === "issues" && (
                      <div style={{ display: "flex", gap: 10, marginTop: 6, fontSize: 11 }}>
                        <span>● <span style={{ color: "var(--c-danger)" }}>{tx("Clash")}</span></span>
                        <span>● <span style={{ color: "var(--c-warning)" }}>{tx("Issue")}</span></span>
                        <span style={{ color: "var(--ink-muted)" }}>{tx("● Compliant (dim)")}</span>
                      </div>
                    )}
                  </div>

                  {/* Estimator-First Inspector */}
                  <div style={{ ...S.panelSection, borderBottom: "none" }} data-bim-inspector="1">
                    <BimInspectorPanel
                      bimModel={bimModel}
                      bimSceneData={bimSceneData}
                      displayFloors={displayFloors}
                      finishesRollup={finishesRollup}
                      selectedBimEl={selectedBimEl}
                      selectedRoom={selectedRoom}
                      selectedNode={selectedNode}
                      selectedEdge={selectedEdge}
                      selectedClash={selectedClash}
                      attachedFinishes={attachedFinishes}
                      bimDraft={bimDraft}
                      setBimDraft={setBimDraft}
                      busy={busy}
                      projectId={projectId}
                      isolateBimId={isolateBimId}
                      ghostOthersId={ghostOthersId}
                      moveGizmoEnabled={moveGizmoEnabled}
                      onToggleIsolate={toggleIsolateBim}
                      onToggleGhostOthers={toggleGhostOthersBim}
                      onToggleMoveGizmo={() => setMoveGizmoEnabled((v) => !v)}
                      onFocusPoint={flyToPoint}
                      onSaveBimDraft={handleSaveBimDraft}
                      onDeleteBimElement={deleteBimElement}
                      onSelectElement={setSelected}
                      onApplyNodeZOffset={applyNodeZOffset}
                      onDeleteNode={(nid) => {
                        commitMechxEdit(deleteElementsInMechx(mechx, { nodeIds: [nid] }), { persist: true });
                        setSelected(null);
                      }}
                      onSplitEdge={(edge) => {
                        const mid = [
                          (edge.fromPos[0] + edge.toPos[0]) / 2,
                          (edge.fromPos[1] + edge.toPos[1]) / 2,
                          (edge.fromPos[2] + edge.toPos[2]) / 2,
                        ];
                        const res = splitEdgeInMechx(mechx, edge.id, mid, sceneData.building, sceneData.calibrations);
                        if (res.teeNodeId) {
                          commitMechxEdit(res.mechx, { persist: true });
                          setSelected({ type: "node", id: res.teeNodeId });
                        }
                      }}
                      onDeleteEdge={(eid) => {
                        commitMechxEdit(deleteElementsInMechx(mechx, { edgeIds: [eid] }), { persist: true });
                        setSelected(null);
                      }}
                      btnStyle={btnStyle}
                      inputStyle={inputStyle}
                    />
                  </div>
                </>
              )}

              {/* Issues Tab: 3D Clashes + Design Issues */}
              {rightTab === "issues" && (
                <>
                  <div style={S.panelSection}>
                    <div style={S.monoLabel}>{tx("3D Clashes ({{n}})", { n: sceneData.clashes.length })}</div>
                    {sceneData.clashes.length === 0 ? (
                      <div style={{ fontSize: 11.5, color: "var(--c-positive)", marginTop: 6 }}>
                        {tx("Zero 3D spatial clashes detected.")}
                      </div>
                    ) : (
                      <div style={{ display: "flex", flexDirection: "column", gap: 5, marginTop: 6 }}>
                        {sceneData.clashes.map((c) => {
                          const clr = CLASH_COLORS[c.kind] || "#ef4444";
                          return (
                            <button
                              key={c.id}
                              type="button"
                              onClick={() => {
                                setSelected({ type: "clash", id: c.id, data: c });
                                setRightTab("inspector");
                                flyToPoint(c.pos, 3.2);
                              }}
                              style={{
                                textAlign: "left",
                                padding: "6px 8px",
                                background: "var(--surface-pop)",
                                border: "1px solid var(--ink-faint)",
                                borderLeft: `3px solid ${clr}`,
                                borderRadius: "var(--r-1)",
                                color: "var(--ink)",
                                cursor: "pointer",
                                fontSize: 11.5,
                              }}
                            >
                              <div style={{ fontWeight: 600 }}>{c.title}</div>
                              <div style={{ fontSize: 10.5, color: "var(--ink-muted)" }}>{c.message}</div>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>

                  <div style={{ ...S.panelSection, borderBottom: "none" }}>
                    <div style={S.monoLabel}>
                      {tx("Design Issues ({{n}})", { n: activeDesignIssues.length })}
                    </div>
                    {activeDesignIssues.length === 0 ? (
                      <div style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 6 }}>
                        {tx("No open design issues.")}
                      </div>
                    ) : (
                      <div style={{ display: "flex", flexDirection: "column", gap: 4, marginTop: 6 }}>
                        {activeDesignIssues.slice(0, 25).map((iss, idx) => (
                          <button
                            key={iss.key || idx}
                            type="button"
                            onClick={() => {
                              if (iss.node_id) {
                                const nd = sceneData.nodes.find((n) => n.id === iss.node_id);
                                if (nd) {
                                  setSelected({ type: "node", id: nd.id, nodeId: nd.id, data: nd });
                                  setRightTab("inspector");
                                  flyToPoint(nd.pos, 3.5);
                                }
                              } else if (iss.edge_id) {
                                const ed = sceneData.edges.find((e) => e.id === iss.edge_id);
                                if (ed) {
                                  setSelected({ type: "edge", id: ed.id, data: ed });
                                  setRightTab("inspector");
                                  flyToPoint(
                                    [
                                      (ed.fromPos[0] + ed.toPos[0]) / 2,
                                      (ed.fromPos[1] + ed.toPos[1]) / 2,
                                      (ed.fromPos[2] + ed.toPos[2]) / 2,
                                    ],
                                    3.5
                                  );
                                }
                              }
                            }}
                            style={{
                              textAlign: "left",
                              padding: "5px 7px",
                              background: "var(--surface-pop)",
                              border: "1px solid var(--ink-faint)",
                              borderRadius: "var(--r-1)",
                              color: "var(--ink)",
                              cursor: "pointer",
                              fontSize: 11,
                            }}
                          >
                            <div style={{ fontWeight: 600 }}>
                              [{iss.severity || "info"}] {iss.kind}
                            </div>
                            <div style={{ fontSize: 10.5, color: "var(--ink-muted)" }}>
                              {iss.node_id || iss.edge_id || iss.panel_id || iss.sheet_id || "Project"}
                            </div>
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>
          </div>
        )}
      </div>

      {/* ── Bottom Instrument Status Strip ──────────────────────────────────── */}
      <div
        style={{
          height: 28,
          background: "var(--status-bg)",
          color: "var(--status-fg)",
          fontFamily: "var(--f-mono)",
          fontSize: 11,
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "0 12px",
          flexShrink: 0,
        }}
      >
        <span>
          <span ref={cursorReadoutRef}>
            {viewerMode === "mep"
              ? `Work Plane Z = ${activeWorkPlaneY.toFixed(2)} m`
              : tx("Inspect BIM · Orbit: Drag · Pan: Right-Drag · Move: G")}
          </span>
          {viewerMode === "mep" && tool === "draw" && routing.axisLock ? ` · LOCK ${routing.axisLock}` : ""}
        </span>
        <span>
          {tx("{{bim}} BIM · {{storeys}} storeys", {
            bim: bimSceneData.counts.total,
            storeys: displayFloors.length,
          })}
          {hasMepElements
            ? ` · ${tx("{{nodes}} nodes · {{runs}} runs", {
                nodes: sceneData.nodes.length,
                runs: sceneData.edges.length,
              })}`
            : ""}
          {sceneData.clashes.length > 0 ? ` · ${tx("{{clashes}} clashes", { clashes: sceneData.clashes.length })}` : ""}
          {statusMsg ? ` · ${statusMsg}` : ""}
        </span>
      </div>

      {projectId && (
        <SheetAlignmentPickerModal
          open={alignPickerOpen && Boolean(alignSheetId)}
          projectId={projectId}
          sheetId={alignSheetId}
          sheetName={
            sheetAlignmentsList.find((s) => s.sheetId === alignSheetId)?.floorName
              ? `${alignSheetId} (${sheetAlignmentsList.find((s) => s.sheetId === alignSheetId).floorName})`
              : alignSheetId
          }
          alignment={bimModel?.sheet_alignments?.[alignSheetId] || null}
          onClose={() => setAlignPickerOpen(false)}
          onSaved={async (data) => {
            if (data?.sheet_alignments || data?.grids) {
              setBimModel((prev) => ({
                ...(prev || { schema: "ibk.bim_model.v1", levels: [], elements: [], grids: [], sheet_alignments: {} }),
                rev: data.rev ?? prev?.rev ?? 0,
                ...(data.sheet_alignments ? { sheet_alignments: data.sheet_alignments } : {}),
                ...(data.grids ? { grids: data.grids } : {}),
              }));
            }
            await loadBimModel(projectId);
            const nextClashes = await refreshClashesOnly(projectId);
            setStatusMsg(tx("2-point sheet alignment saved ({{clashes}} clashes)", { clashes: nextClashes.length }));
          }}
        />
      )}
    </div>
  );
}
