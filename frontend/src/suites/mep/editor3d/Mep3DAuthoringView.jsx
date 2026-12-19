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
  buildBuildingLevels,
  buildMepSceneData,
  buildMepThreeGroup,
  disposeThreeObject,
  nodeFloorIndex,
  nodeZOffsetM,
  pressureHeatmapColor,
} from "../../../lib/scene3dMep.js";
import {
  buildBimSceneData,
  buildBimThreeGroup,
  computeBimElementDragPatch,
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

const COLOR_MODES = [
  { id: "service", label: "Service" },
  { id: "pressure", label: "Pressure" },
  { id: "velocity", label: "Velocity" },
  { id: "issues", label: "Issues & Clashes" },
];

const TOOLS = [
  { id: "select", label: "Select / Move (V)" },
  { id: "draw", label: "Route 3D (D)" },
  { id: "split", label: "Insert Tee (T)" },
];

function bimKindLabel(kind) {
  switch (kind) {
    case "wall": return tx("Wall");
    case "column": return tx("Column");
    case "beam": return tx("Beam");
    case "tie_beam": return tx("Tie Beam");
    case "footing": return tx("Footing");
    case "slab": return tx("Slab");
    case "covering": return tx("Finish Covering");
    default: return tx("BIM Element");
  }
}

function finishCategoryLabel(category) {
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

function bimDisciplineLabel(discipline) {
  switch (discipline) {
    case "structural": return tx("Structural");
    case "mep": return tx("MEP");
    default: return tx("Architectural");
  }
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

function formatSourceSheetLabel(rawSheet, bimModel) {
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
  const workPlaneHelperRef = useRef(null);
  const routingPreviewRef = useRef(null);
  const sectionBoxHelperRef = useRef(null);
  const selectionRingRef = useRef(null);
  const gizmoAnchorRef = useRef(null);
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
  const [colorMode, setColorMode] = useState("service");
  const [selected, setSelected] = useState(null); // { type, id, data }
  const [routing, setRouting] = useState(() => createRoutingSession("coldWater"));
  const [riserTargetFloor, setRiserTargetFloor] = useState(1);
  const [elevationDeltaInput, setElevationDeltaInput] = useState("0");
  const [cursor3d, setCursor3d] = useState(null);

  // Work plane state
  const [workPlaneMode, setWorkPlaneMode] = useState("ceiling");
  const [workPlaneFloor, setWorkPlaneFloor] = useState(0);
  const [workPlaneCustomZ, setWorkPlaneCustomZ] = useState(3.2);
  const [gridStepM, setGridStepM] = useState(0.25);
  const [showWorkPlane, setShowWorkPlane] = useState(true);

  // Discipline & layer visibility / opacity state
  const [showArch, setShowArch] = useState(true);
  const [showFinishes, setShowFinishes] = useState(true);
  const [showStruct, setShowStruct] = useState(true);
  const [showMep, setShowMep] = useState(true);
  const [showGrids, setShowGrids] = useState(true);
  const [archOpacity, setArchOpacity] = useState(0.65);
  const [finishOpacity, setFinishOpacity] = useState(1.0);
  const [structOpacity, setStructOpacity] = useState(0.92);
  const [mepOpacity, setMepOpacity] = useState(1.0);
  const [archWireframe, setArchWireframe] = useState(false);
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
        colorMode,
        visibleFloors,
        visibleServices,
      }),
    [mechx, solveResult, clashes, calibrationsOverride, colorMode, visibleFloors, visibleServices]
  );
  const sceneDataRef = useRef(sceneData);
  sceneDataRef.current = sceneData;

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
      /* gracefully empty if no bim_model.json yet */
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

      // Reload /mep, /mep/solve, and /mep/clashes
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

      // Fetch architectural IFC storey GLBs if available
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
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    renderer.setClearColor(0x0f1419, 1);
    renderer.localClippingEnabled = false;
    mount.appendChild(renderer.domElement);

    const threeScene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(45, 1, 0.05, 2000);
    camera.position.set(15, 18, 22);

    const orbit = new OrbitControls(camera, renderer.domElement);
    orbit.enableDamping = true;
    orbit.screenSpacePanning = true;
    let isOrbiting = false;
    const onOrbitStart = () => {
      isOrbiting = true;
      userInteractedRef.current = true;
    };
    const onOrbitEnd = () => {
      isOrbiting = false;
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

    threeScene.add(new THREE.AmbientLight(0xffffff, 1.15));
    const keyLight = new THREE.DirectionalLight(0xffffff, 1.45);
    keyLight.position.set(18, 32, 22);
    threeScene.add(keyLight);
    const fillLight = new THREE.DirectionalLight(0xcbd5e1, 0.65);
    fillLight.position.set(-15, 12, -18);
    threeScene.add(fillLight);

    const archGroup = new THREE.Group();
    archGroup.name = "archIfcGroup";
    threeScene.add(archGroup);
    archGroupRef.current = archGroup;

    const archGridGroup = new THREE.Group();
    archGridGroup.name = "archGridGroup";
    threeScene.add(archGridGroup);
    archGridGroupRef.current = archGridGroup;

    let raf = 0;
    let disposed = false;
    const renderFrame = () => {
      raf = 0;
      if (disposed) return;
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
      renderer.render(threeScene, camera);
      if (animating || orbitMoved) {
        raf = requestAnimationFrame(renderFrame);
      }
    };
    const requestRender = () => {
      if (disposed) return;
      if (!raf) raf = requestAnimationFrame(renderFrame);
    };

    engineRef.current = { renderer, scene: threeScene, camera, orbit, transform, requestRender };

    const onOrbitChange = () => requestRender();
    const onTransformChange = () => requestRender();
    orbit.addEventListener("change", onOrbitChange);
    transform.addEventListener("change", onTransformChange);

    const resize = () => {
      const w = mount.clientWidth || 1;
      const h = mount.clientHeight || 1;
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
      requestRender();
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(mount);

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

    // Pointer picking / routing
    const raycaster = new THREE.Raycaster();
    const ndc = new THREE.Vector2();
    let downInfo = null;

    const rayAt = (cx, cy) => {
      const rect = renderer.domElement.getBoundingClientRect();
      ndc.set(((cx - rect.left) / rect.width) * 2 - 1, -((cy - rect.top) / rect.height) * 2 + 1);
      raycaster.setFromCamera(ndc, camera);
      return raycaster;
    };

    let lastCursorTs = 0;
    const onPointerMove = (e) => {
      if (isOrbiting || (e.buttons !== 0 && toolRef.current !== "draw") || transform.dragging) return;
      const now = performance.now();
      const rc = rayAt(e.clientX, e.clientY);
      const sd = sceneDataRef.current;
      const hitPt = intersectWorkPlaneRaycaster(rc, workPlaneYRef.current);
      if (hitPt && (toolRef.current === "draw" || now - lastCursorTs >= 80)) {
        lastCursorTs = now;
        setCursor3d(hitPt);
      }

      if (toolRef.current === "draw") {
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
      }
    };

    const onPointerDown = (e) => {
      downInfo = e.button === 0 ? { x: e.clientX, y: e.clientY, t: performance.now() } : null;
    };

    const onPointerUp = (e) => {
      const d = downInfo;
      downInfo = null;
      if (e.button !== 0 || !d) return;
      if (Math.hypot(e.clientX - d.x, e.clientY - d.y) > 5 || performance.now() - d.t > 450) return;
      if (transform.dragging) return;

      const rc = rayAt(e.clientX, e.clientY);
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

      // Raycast MEP and BIM groups for select / split
      const targets = [];
      if (mepGroupRef.current) {
        mepGroupRef.current.traverse((o) => {
          if (o.isMesh && o.userData?.pickType && visibleChain(o)) targets.push(o);
        });
      }
      if (toolRef.current !== "split" && bimGroupRef.current) {
        bimGroupRef.current.traverse((o) => {
          if (o.isMesh && o.userData?.bimPick && visibleChain(o)) targets.push(o);
        });
      }
      const hits = rc.intersectObjects(targets, false);
      if (!hits.length) {
        if (toolRef.current === "select") setSelected(null);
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
        const instMeta = top.object.isInstancedMesh && Number.isInteger(top.instanceId)
          ? ud.pickMeta?.[top.instanceId]
          : null;
        const hitId = instMeta?.bimId || ud.bimId;
        if (hitId) {
          setSelected({
            type: "bim",
            id: hitId,
            bimId: hitId,
            kind: instMeta?.kind || ud.kind,
            discipline: instMeta?.discipline || ud.discipline,
          });
          return;
        }
      }

      setSelected({
        type: ud.pickType,
        id: ud.pickId,
        nodeId: ud.nodeId || (ud.pickType === "node" ? ud.pickId : null),
        data: ud.clash || ud.node || ud.edge || ud.equipment || ud.room || ud.tank || null,
      });
    };

    renderer.domElement.addEventListener("pointermove", onPointerMove);
    renderer.domElement.addEventListener("pointerdown", onPointerDown);
    renderer.domElement.addEventListener("pointerup", onPointerUp);

    requestRender();

    return () => {
      disposed = true;
      cancelAnimationFrame(raf);
      ro.disconnect();
      renderer.domElement.removeEventListener("webglcontextlost", onLost);
      renderer.domElement.removeEventListener("pointermove", onPointerMove);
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
              gltf.scene.traverse((o) => {
                o.userData.floorIndex = st.index;
                if (o.isMesh && o.material) {
                  const mats = Array.isArray(o.material) ? o.material : [o.material];
                  for (const m of mats) {
                    m.transparent = archOpacity < 1;
                    m.opacity = archOpacity;
                    m.wireframe = archWireframe;
                    m.depthWrite = archOpacity >= 0.99;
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

  // Update architectural GLB visibility / opacity / wireframe dynamically without reloading GLBs
  useEffect(() => {
    const archGroup = archGroupRef.current;
    if (!archGroup) return;
    archGroup.visible = showArch;
    archGroup.traverse((o) => {
      if (!o.isMesh || !o.material) return;
      const mats = Array.isArray(o.material) ? o.material : [o.material];
      for (const m of mats) {
        m.transparent = archOpacity < 1;
        m.opacity = archOpacity;
        m.wireframe = archWireframe;
        m.depthWrite = archOpacity >= 0.99;
        m.needsUpdate = true;
      }
    });
    engineRef.current?.requestRender?.();
  }, [showArch, archOpacity, archWireframe]);

  // ── Stacked Floor-Plan Grid Planes (always available, especially without IFC shell) ──
  useEffect(() => {
    const gridGroup = archGridGroupRef.current;
    if (!gridGroup) return;
    disposeThreeObject(gridGroup);
    gridGroup.clear();
    if (!showFloorPlanes) {
      engineRef.current?.requestRender?.();
      return;
    }

    const { min, max } = combinedBounds;
    const w = Math.max(max[0] - min[0], 12);
    const d = Math.max(max[2] - min[2], 12);
    const cx = (min[0] + max[0]) / 2;
    const cz = (min[2] + max[2]) / 2;

    displayFloors.forEach((fl) => {
      const idx = fl.index;
      if (visibleFloors && !visibleFloors.has(idx)) return;
      const y = fl.elevationM;
      const planeGeo = new THREE.PlaneGeometry(w, d);
      planeGeo.rotateX(-Math.PI / 2);
      const planeMat = new THREE.MeshBasicMaterial({
        color: idx === 0 ? "#cbd5e1" : "#94a3b8",
        transparent: true,
        opacity: idx === 0 ? 0.14 : 0.08,
        side: THREE.DoubleSide,
        depthWrite: false,
      });
      const mesh = new THREE.Mesh(planeGeo, planeMat);
      mesh.position.set(cx, y - 0.01, cz);
      mesh.userData = { floorIndex: idx, excludeFromFit: true };

      const border = new THREE.LineSegments(
        new THREE.EdgesGeometry(planeGeo),
        new THREE.LineBasicMaterial({ color: "#475569", transparent: true, opacity: 0.45 })
      );
      mesh.add(border);
      gridGroup.add(mesh);
    });

    // Optional calibrated plan underlay canvas aligned to active sheet's storey & world transform
    if (planSkin?.canvas && sheet?.widthPx > 0 && sheet?.upp > 0) {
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
      if (!visibleFloors || visibleFloors.has(underlayFloorIdx)) {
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
        const cx = dx * Math.cos(rad) - dy * Math.sin(rad);
        const cz = dx * Math.sin(rad) + dy * Math.cos(rad);
        const tex = new THREE.CanvasTexture(planSkin.canvas);
        tex.colorSpace = THREE.SRGBColorSpace;
        const pGeo = new THREE.PlaneGeometry(sw, sh).rotateX(-Math.PI / 2);
        const pMat = new THREE.MeshBasicMaterial({
          map: tex,
          transparent: true,
          opacity: Math.min(0.65, archOpacity + 0.15),
          depthWrite: false,
          side: THREE.DoubleSide,
        });
        const pMesh = new THREE.Mesh(pGeo, pMat);
        pMesh.position.set(cx, underlayElevY - 0.005, cz);
        if (Math.abs(rotDeg) > 1e-6) pMesh.rotation.y = -rad;
        pMesh.userData = { floorIndex: underlayFloorIdx, excludeFromFit: true };
        gridGroup.add(pMesh);
      }
    }
    engineRef.current?.requestRender?.();
  }, [showFloorPlanes, displayFloors, combinedBounds, sceneData.building, visibleFloors, planSkin, sheet, archOpacity, bimModel, bimSceneData.levels, sheetId]);

  // ── Camera fit & Rebuild MEP / BIM 3D Groups ─────────────────────────────────
  const fitCamera = useCallback((presetName = "iso") => {
    const eng = engineRef.current;
    if (!eng) return;
    const { center, radius } = combinedBoundsRef.current;
    const r = Math.max(radius, 3);
    const dist = r * 2.1;
    const tgt = new THREE.Vector3(center[0], center[1], center[2]);
    let pos;
    if (presetName === "plan") pos = new THREE.Vector3(center[0], center[1] + dist, center[2] + 0.05);
    else if (presetName === "front") pos = new THREE.Vector3(center[0], center[1] + r * 0.25, center[2] + dist);
    else if (presetName === "side") pos = new THREE.Vector3(center[0] + dist, center[1] + r * 0.25, center[2]);
    else pos = new THREE.Vector3(center[0] + dist * 0.65, center[1] + dist * 0.58, center[2] + dist * 0.72);
    eng.camera.position.copy(pos);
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
    group.traverse((o) => {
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
    eng.scene.add(group);
    mepGroupRef.current = group;

    applySectionBoxToScene(
      eng.renderer,
      [group, bimGroupRef.current, archGroupRef.current, archGridGroupRef.current],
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
    if (!bimModel) {
      eng.requestRender?.();
      return;
    }
    const bimGroup = buildBimThreeGroup(bimSceneData, {
      archOpacity,
      structOpacity,
      finishOpacity,
      wireframe: archWireframe,
      showGrids,
      showFinishes,
      instanced: true,
    });
    eng.scene.add(bimGroup);
    bimGroupRef.current = bimGroup;

    applySectionBoxToScene(
      eng.renderer,
      [mepGroupRef.current, bimGroup, archGroupRef.current, archGridGroupRef.current],
      sectionBox
    );
    if (bimSceneData.bounds?.hasGeometry && !userInteractedRef.current && !fittedBimRef.current) {
      fitCamera("iso");
      fittedRef.current = true;
      fittedModelRef.current = true;
      fittedBimRef.current = true;
    }
    eng.requestRender?.();
  }, [bimModel, bimSceneData, archOpacity, structOpacity, finishOpacity, archWireframe, showGrids, showFinishes, fitCamera]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Work Plane Helper ────────────────────────────────────────────────────────
  useEffect(() => {
    const eng = engineRef.current;
    if (!eng) return;
    if (workPlaneHelperRef.current) {
      eng.scene.remove(workPlaneHelperRef.current);
      disposeThreeObject(workPlaneHelperRef.current);
      workPlaneHelperRef.current = null;
    }
    if (!showWorkPlane) {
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
  }, [showWorkPlane, activeWorkPlaneY, combinedBounds, gridStepM]);

  // ── Live Routing Preview Helper ──────────────────────────────────────────────
  useEffect(() => {
    const eng = engineRef.current;
    if (!eng) return;
    if (routingPreviewRef.current) {
      eng.scene.remove(routingPreviewRef.current);
      disposeThreeObject(routingPreviewRef.current);
      routingPreviewRef.current = null;
    }
    if (tool !== "draw" || (!routing.chain.length && !routing.previewPoint)) {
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
  }, [tool, routing]);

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
      [mepGroupRef.current, bimGroupRef.current, archGroupRef.current, archGridGroupRef.current],
      sectionBox
    );
    const helper = buildSectionBoxHelper(sectionBox);
    if (helper) {
      eng.scene.add(helper);
      sectionBoxHelperRef.current = helper;
    }
    eng.requestRender?.();
  }, [sectionBox]);

  // ── Selection Ring & TransformControls Attachment (MEP Nodes + BIM Elements) ─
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

    if (tool === "select" && selNode) {
      anchor.position.set(selNode.pos[0], selNode.pos[1], selNode.pos[2]);
      anchor.userData = { excludeFromFit: true, nodeId: selNode.id, bimId: null, bimDesc: null };
      eng.transform.attach(anchor);
      helper.visible = true;
    } else if (tool === "select" && selBim && !selBim.isCovering) {
      anchor.position.set(selBim.center[0], selBim.center[1], selBim.center[2]);
      anchor.userData = { excludeFromFit: true, nodeId: null, bimId: selBim.id, bimDesc: selBim };
      eng.transform.attach(anchor);
      helper.visible = true;
    } else {
      eng.transform.detach();
      anchor.userData = { excludeFromFit: true, nodeId: null, bimId: null, bimDesc: null };
      helper.visible = false;
    }

    // Visual selection highlight
    if (selBim) {
      const sx = Math.max(selBim.max[0] - selBim.min[0] + 0.08, 0.25);
      const sy = Math.max(selBim.max[1] - selBim.min[1] + 0.08, 0.25);
      const sz = Math.max(selBim.max[2] - selBim.min[2] + 0.08, 0.25);
      const boxGeo = new THREE.EdgesGeometry(new THREE.BoxGeometry(sx, sy, sz));
      const boxMat = new THREE.LineBasicMaterial({ color: "#facc15", transparent: true, opacity: 0.95 });
      const hl = new THREE.LineSegments(boxGeo, boxMat);
      hl.position.set(
        (selBim.min[0] + selBim.max[0]) / 2,
        (selBim.min[1] + selBim.max[1]) / 2,
        (selBim.min[2] + selBim.max[2]) / 2
      );
      hl.userData.excludeFromFit = true;
      eng.scene.add(hl);
      selectionRingRef.current = hl;
      eng.requestRender?.();
      return;
    }

    let highlightPos = null;
    if (selNode) highlightPos = selNode.pos;
    else if (selected?.data?.pos) highlightPos = selected.data.pos;
    else if (selected?.type === "edge") {
      const ed = sceneData.edges.find((x) => x.id === selected.id);
      if (ed) highlightPos = [
        (ed.fromPos[0] + ed.toPos[0]) / 2,
        (ed.fromPos[1] + ed.toPos[1]) / 2,
        (ed.fromPos[2] + ed.toPos[2]) / 2,
      ];
    }

    if (highlightPos) {
      const ringGeo = new THREE.SphereGeometry(0.18, 16, 12);
      const ringMat = new THREE.MeshBasicMaterial({
        color: "#facc15",
        wireframe: true,
        transparent: true,
        opacity: 0.9,
      });
      const ring = new THREE.Mesh(ringGeo, ringMat);
      ring.position.set(...highlightPos);
      ring.userData.excludeFromFit = true;
      eng.scene.add(ring);
      selectionRingRef.current = ring;
    }
    eng.requestRender?.();
  }, [selected, tool, sceneData, bimSceneData]);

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
      if (k === "v") { setTool("select"); return; }
      if (k === "d") { setTool("draw"); return; }
      if (k === "t") { setTool("split"); return; }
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
  }, [handleUndo, handleRedo, selected, commitMechxEdit, deleteBimElement, buildPopoverOpen, alignPickerOpen, onClose]);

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
        ...(Array.isArray(raw.finishes) ? raw.finishes : []),
        ...(Array.isArray(raw.room_finishes) ? raw.room_finishes : []),
      ];
      const elRoom = String(raw.room || "").trim().toLowerCase();
      const matched = coverings.filter((c) => {
        if (c.raw?.wall_id && c.raw.wall_id === selectedBimEl.id) return true;
        if (c.raw?.host_id && c.raw.host_id === selectedBimEl.id) return true;
        if (elRoom && c.room && c.room.toLowerCase() === elRoom) return true;
        return false;
      });
      return { inline, coverings: matched };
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

  // Default Sheet Alignment selector to the first sheet lacking matched grids (or first sheet overall)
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

  const btnStyle = (active = false) => ({
    padding: "2px 6px",
    fontSize: 11,
    fontFamily: "var(--f-mono)",
    cursor: "pointer",
    border: `1px solid ${active ? "var(--cobalt)" : "var(--ink-faint)"}`,
    background: active ? "var(--cobalt)" : "var(--surface-pop)",
    color: active ? "var(--accent-contrast)" : "var(--ink)",
    borderRadius: "var(--r-1)",
    whiteSpace: "nowrap",
  });

  const inputStyle = {
    width: 84,
    fontFamily: "var(--f-mono)",
    fontSize: 11.5,
    padding: "2px 4px",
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
      {/* ── Top Authoring HUD Bar ───────────────────────────────────────────── */}
      <div style={{ position: "relative", flexShrink: 0 }}>
        <div
          data-bim-topbar="1"
          style={{
            minHeight: 42,
            background: "var(--paper-cream)",
            borderBottom: "1px solid var(--ink-faint)",
            display: "flex",
            alignItems: "center",
            flexWrap: "wrap",
            rowGap: 4,
            columnGap: 5,
            padding: "4px 8px",
          }}
        >
          {viewModeToggle}
          <strong
            title={activeTitle}
            style={{
              fontFamily: "var(--f-display)",
              fontSize: 12.5,
              whiteSpace: "nowrap",
              maxWidth: 115,
              overflow: "hidden",
              textOverflow: "ellipsis",
            }}
          >
            {activeTitle}
          </strong>

          <div style={{ width: 1, height: 18, background: "var(--ink-faint)" }} />

          {/* Tools */}
          <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 3 }}>
            {TOOLS.map((t) => (
              <button key={t.id} style={btnStyle(tool === t.id)} onClick={() => setTool(t.id)}>
                {tx(t.label)}
              </button>
            ))}
            {tool === "draw" && (
              <>
                <select
                  value={routing.service}
                  onChange={(e) => setRouting((r) => setRoutingService(r, e.target.value))}
                  style={{ fontSize: 11, padding: "2px 5px", background: "var(--surface-pop)", color: "var(--ink)", border: "1px solid var(--ink-faint)" }}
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
                    style={btnStyle(routing.axisLock === ax)}
                    onClick={() => setRouting((r) => setRoutingAxisLock(r, ax))}
                    title={ax === "Z" ? tx("Vertical Z riser/drop lock") : tx("Orthogonal {{ax}} axis lock", { ax })}
                  >
                    {ax}
                  </button>
                ))}
                {routing.chain.length > 0 && (
                  <button
                    style={btnStyle(false)}
                    onClick={() => setRouting((r) => ({ ...r, chain: [], previewPoint: null, snapTarget: null }))}
                  >
                    {tx("End Run")}
                  </button>
                )}
              </>
            )}
          </div>

          <div style={{ width: 1, height: 18, background: "var(--ink-faint)" }} />

          {/* Undo / Redo */}
          <div style={{ display: "flex", alignItems: "center", gap: 3 }}>
            <button style={btnStyle(false)} disabled={!historyCounts.past} onClick={handleUndo} title={tx("Undo (Ctrl+Z)")}>
              ↶ {tx("Undo")}
            </button>
            <button style={btnStyle(false)} disabled={!historyCounts.future} onClick={handleRedo} title={tx("Redo (Ctrl+Y)")}>
              ↷ {tx("Redo")}
            </button>
          </div>

          <div style={{ width: 1, height: 18, background: "var(--ink-faint)" }} />

          {/* Color Mode */}
          <select
            aria-label={tx("Color")}
            value={colorMode}
            onChange={(e) => setColorMode(e.target.value)}
            style={{
              fontSize: 11,
              fontFamily: "var(--f-mono)",
              padding: "2px 5px",
              background: "var(--surface-pop)",
              color: "var(--ink)",
              border: "1px solid var(--ink-faint)",
              borderRadius: "var(--r-1)",
              cursor: "pointer",
            }}
          >
            {COLOR_MODES.map((m) => (
              <option key={m.id} value={m.id}>
                {tx(m.label)}
              </option>
            ))}
          </select>

          <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", flexWrap: "wrap", gap: 4 }}>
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
                <button style={btnStyle(false)} disabled={busy} onClick={() => persistAndResolve(mechx)}>
                  {busy ? tx("Solving…") : tx("Solve & Clash Check")}
                </button>
                <button
                  style={btnStyle(false)}
                  disabled={busy}
                  onClick={handleExportIfc4}
                  title={tx("Export unified IFC4 (active disciplines)")}
                >
                  {tx("Export IFC4")}
                </button>
              </>
            )}
            <button style={btnStyle(false)} onClick={() => fitCamera("plan")}>{tx("Plan")}</button>
            <button style={btnStyle(false)} onClick={() => fitCamera("iso")}>{tx("3D Iso")}</button>
            <button style={btnStyle(false)} onClick={() => setLeftOpen((v) => !v)} title={tx("Toggle left drawer")}>
              {leftOpen ? "◧" : "◨"}
            </button>
            <button style={btnStyle(false)} onClick={() => setRightOpen((v) => !v)} title={tx("Toggle right drawer")}>
              {rightOpen ? "◨" : "◧"}
            </button>
            {onClose && (
              <button style={btnStyle(false)} onClick={onClose} title={tx("Close (Esc)")}>
                ×
              </button>
            )}
          </div>
        </div>

        {/* ── Build 3D BIM Popover (anchored cleanly below wrapped HUD bar) ── */}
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
        {/* Left Drawer: Work Plane, Discipline Layers, Storeys, Sheet Alignment, Services, Section Box */}
        {leftOpen && (
          <div
            style={{
              width: 282,
              ...panelCard,
              borderRight: "1px solid var(--ink-faint)",
              overflowY: "auto",
              flexShrink: 0,
            }}
          >
            {/* Work Plane */}
            <div style={S.panelSection}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={S.monoLabel}>{tx("3D Work Plane")}</span>
                <label style={{ fontSize: 11 }}>
                  <input type="checkbox" checked={showWorkPlane} onChange={(e) => setShowWorkPlane(e.target.checked)} />{" "}
                  {tx("Show")}
                </label>
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6, marginTop: 6 }}>
                <select
                  value={workPlaneMode}
                  onChange={(e) => setWorkPlaneMode(e.target.value)}
                  style={{ fontSize: 11.5, padding: 3 }}
                >
                  {WORK_PLANE_MODES.map((m) => (
                    <option key={m.id} value={m.id}>{tx(m.label)}</option>
                  ))}
                </select>
                <select
                  value={workPlaneFloor}
                  onChange={(e) => setWorkPlaneFloor(Number(e.target.value))}
                  disabled={workPlaneMode === "custom"}
                  style={{ fontSize: 11.5, padding: 3 }}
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
                    style={{ width: 76, fontSize: 11.5 }}
                  />
                </label>
              )}
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 6, fontSize: 11 }}>
                <span>{tx("Active Z = {{z}} m", { z: activeWorkPlaneY.toFixed(2) })}</span>
                <select value={gridStepM} onChange={(e) => setGridStepM(Number(e.target.value))} style={{ fontSize: 11 }}>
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
                      style={{ flex: 1, fontSize: 11 }}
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
                      style={{ width: 58, fontSize: 11 }}
                      title={tx("Optional exact Z delta in meters (0 = use target floor ceiling)")}
                    />
                    <button style={btnStyle(false)} onClick={handleInsertRiserToFloor}>
                      {tx("Riser")}
                    </button>
                  </div>
                </div>
              )}
            </div>

            {/* Discipline Layer Controls */}
            <div style={S.panelSection} data-bim-layers="1">
              <div style={S.monoLabel}>{tx("Discipline Layers")}</div>

              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 7, fontSize: 11.5 }}>
                {/* Architectural */}
                <div>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                    <label style={{ display: "flex", alignItems: "center", gap: 5 }}>
                      <input type="checkbox" checked={showArch} onChange={(e) => setShowArch(e.target.checked)} />
                      <span>{tx("Architectural")}</span>
                      {bimSceneData.counts.architectural > 0 && (
                        <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                          ({bimSceneData.counts.architectural})
                        </span>
                      )}
                    </label>
                    <span style={{ fontFamily: "var(--f-mono)", fontSize: 10.5, color: "var(--ink-muted)" }}>
                      {Math.round(archOpacity * 100)}%
                    </span>
                  </div>
                  <input
                    type="range"
                    min="0.05"
                    max="1"
                    step="0.05"
                    value={archOpacity}
                    disabled={!showArch}
                    onChange={(e) => setArchOpacity(Number(e.target.value))}
                    aria-label={tx("Architectural opacity")}
                    style={{ width: "100%", marginTop: 2 }}
                  />
                </div>

                {/* Architectural Finishes */}
                <div data-bim-finishes-layer="1">
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                    <label style={{ display: "flex", alignItems: "center", gap: 5 }}>
                      <input type="checkbox" checked={showFinishes} onChange={(e) => setShowFinishes(e.target.checked)} />
                      <span>{tx("Architectural Finishes")}</span>
                      {bimSceneData.counts.coverings > 0 && (
                        <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                          ({bimSceneData.counts.coverings})
                        </span>
                      )}
                    </label>
                    <span style={{ fontFamily: "var(--f-mono)", fontSize: 10.5, color: "var(--ink-muted)" }}>
                      {Math.round(finishOpacity * 100)}%
                    </span>
                  </div>
                  <input
                    type="range"
                    min="0.05"
                    max="1"
                    step="0.05"
                    value={finishOpacity}
                    disabled={!showFinishes}
                    onChange={(e) => setFinishOpacity(Number(e.target.value))}
                    aria-label={tx("Architectural Finishes opacity")}
                    style={{ width: "100%", marginTop: 2 }}
                  />
                  {finishesRollup.count > 0 && (
                    <div
                      style={{
                        marginTop: 3,
                        padding: "4px 6px",
                        background: "var(--surface-pop)",
                        border: "1px solid var(--ink-faint)",
                        borderRadius: "var(--r-1)",
                        fontSize: 10,
                        fontFamily: "var(--f-mono)",
                        color: "var(--ink-muted)",
                        lineHeight: 1.45,
                      }}
                    >
                      <div>
                        {tx("Cer {{cer}} m² · Paint {{pnt}} m² · Panel {{pnl}} m²", {
                          cer: finishesRollup.ceramicM2.toFixed(1),
                          pnt: finishesRollup.paintM2.toFixed(1),
                          pnl: finishesRollup.panelM2.toFixed(1),
                        })}
                      </div>
                      <div>
                        {tx("Ceil {{ceil}} m² · Vol {{vol}} m³", {
                          ceil: finishesRollup.ceilingM2.toFixed(1),
                          vol: finishesRollup.totalVolumeM3.toFixed(3),
                        })}
                      </div>
                    </div>
                  )}
                </div>

                {/* Structural */}
                <div>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                    <label style={{ display: "flex", alignItems: "center", gap: 5 }}>
                      <input type="checkbox" checked={showStruct} onChange={(e) => setShowStruct(e.target.checked)} />
                      <span>{tx("Structural")}</span>
                      {bimSceneData.counts.structural > 0 && (
                        <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                          ({bimSceneData.counts.structural})
                        </span>
                      )}
                    </label>
                    <span style={{ fontFamily: "var(--f-mono)", fontSize: 10.5, color: "var(--ink-muted)" }}>
                      {Math.round(structOpacity * 100)}%
                    </span>
                  </div>
                  <input
                    type="range"
                    min="0.05"
                    max="1"
                    step="0.05"
                    value={structOpacity}
                    disabled={!showStruct}
                    onChange={(e) => setStructOpacity(Number(e.target.value))}
                    aria-label={tx("Structural opacity")}
                    style={{ width: "100%", marginTop: 2 }}
                  />
                </div>

                {/* MEP */}
                <div>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                    <label style={{ display: "flex", alignItems: "center", gap: 5 }}>
                      <input type="checkbox" checked={showMep} onChange={(e) => setShowMep(e.target.checked)} />
                      <span>{tx("MEP")}</span>
                      {sceneData.edges.length > 0 && (
                        <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                          ({sceneData.edges.length})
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

                {/* Structural Grids */}
                <label style={{ display: "flex", alignItems: "center", gap: 5 }}>
                  <input type="checkbox" checked={showGrids} onChange={(e) => setShowGrids(e.target.checked)} />
                  <span>{tx("Structural Grids")}</span>
                  {bimSceneData.counts.grids > 0 && (
                    <span style={{ fontFamily: "var(--f-mono)", fontSize: 10, color: "var(--ink-muted)" }}>
                      ({bimSceneData.counts.grids})
                    </span>
                  )}
                </label>
              </div>

              <div style={{ display: "flex", gap: 10, marginTop: 6, fontSize: 11 }}>
                <label>
                  <input type="checkbox" checked={archWireframe} onChange={(e) => setArchWireframe(e.target.checked)} />{" "}
                  {tx("Wireframe")}
                </label>
                <label>
                  <input type="checkbox" checked={showFloorPlanes} onChange={(e) => setShowFloorPlanes(e.target.checked)} />{" "}
                  {tx("Floor Grids")}
                </label>
              </div>
              <div style={{ display: "flex", gap: 10, marginTop: 4, fontSize: 11 }}>
                <label>
                  <input type="checkbox" checked={showRooms} onChange={(e) => setShowRooms(e.target.checked)} />{" "}
                  {tx("HVAC Rooms")}
                </label>
                <label>
                  <input type="checkbox" checked={showClashes} onChange={(e) => setShowClashes(e.target.checked)} />{" "}
                  {tx("Clashes")}
                </label>
              </div>

              {projectId && bimSceneData.counts.unreviewed > 0 && (
                <button
                  type="button"
                  style={{
                    ...btnStyle(false),
                    width: "100%",
                    marginTop: 8,
                    borderColor: "var(--c-warning)",
                    color: "var(--c-warning)",
                  }}
                  disabled={busy}
                  onClick={handleAcceptBimProposals}
                >
                  {tx("Accept All Proposals ({{n}})", { n: bimSceneData.counts.unreviewed })}
                </button>
              )}

              <div style={{ fontSize: 10.5, color: "var(--ink-muted)", marginTop: 5 }}>
                {bimSceneData.counts.total > 0
                  ? tx("BIM: {{n}} elements ({{u}} proposed)", {
                      n: bimSceneData.counts.total,
                      u: bimSceneData.counts.unreviewed,
                    })
                  : storeysMeta.some((s) => s.has_glb)
                    ? tx("IFC GLB shell loaded ({{n}} storeys)", { n: storeysMeta.filter((s) => s.has_glb).length })
                    : tx("No 3D BIM built yet — click Build 3D BIM above")}
              </div>
            </div>

            {/* Storeys Filter */}
            <div style={S.panelSection}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={S.monoLabel}>{tx("Storeys")}</span>
                <button
                  style={{ fontSize: 10.5, background: "none", border: "none", color: "var(--cobalt)", cursor: "pointer" }}
                  onClick={() => setVisibleFloors(null)}
                >
                  {tx("All")}
                </button>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 3, marginTop: 6 }}>
                {displayFloors.map((f) => {
                  const idx = f.index;
                  const checked = !visibleFloors || visibleFloors.has(idx);
                  const sign = f.elevationM >= 0 ? "+" : "";
                  return (
                    <label key={idx} style={{ display: "flex", justifyContent: "space-between", fontSize: 11.5 }}>
                      <span>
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
                        />{" "}
                        {f.name}
                      </span>
                      <span style={{ fontFamily: "var(--f-mono)", color: "var(--ink-muted)" }}>
                        {`${sign}${f.elevationM.toFixed(2)}m`}
                      </span>
                    </label>
                  );
                })}
              </div>
            </div>

            {/* Sheet Alignment compact section */}
            {projectId && (
              <div style={S.panelSection} data-bim-sheet-alignment="1">
                <div style={S.monoLabel}>{tx("Sheet Alignment")}</div>
                {sheetAlignmentsList.length === 0 ? (
                  <div style={{ fontSize: 11, color: "var(--ink-muted)", marginTop: 5 }}>
                    {tx("No aligned sheets yet. Run Build 3D BIM to align plan sheets.")}
                  </div>
                ) : (
                  <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 6 }}>
                    <div style={{ display: "flex", flexDirection: "column", gap: 4, maxHeight: 130, overflowY: "auto" }}>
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
                              padding: "4px 6px",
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
                            <div style={{ fontSize: 10, color: "var(--ink-muted)", marginTop: 1 }}>
                              {al.matchedGrids.length > 0
                                ? tx("Grids: {{grids}}", { grids: al.matchedGrids.join(", ") })
                                : tx("No grids matched — manual offset available")}
                            </div>
                          </button>
                        );
                      })}
                    </div>

                    {alignSheetId && (
                      <div style={{ paddingTop: 6, borderTop: "1px dashed var(--ink-faint)", display: "flex", flexDirection: "column", gap: 5 }}>
                        <div style={{ fontSize: 10.5, color: "var(--ink-muted)", fontFamily: "var(--f-mono)" }}>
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

            {/* Services Filter */}
            <div style={S.panelSection}>
              <div style={S.monoLabel}>{tx("MEP Services")}</div>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 4, marginTop: 6 }}>
                {ALL_SERVICES.map((svc) => {
                  const on = visibleServices.has(svc);
                  const swatch = SERVICE_COLORS[svc];
                  return (
                    <label key={svc} style={{ display: "flex", alignItems: "center", gap: 4, fontSize: 11 }}>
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
            </div>

            {/* 6-Plane Section Box */}
            <div style={S.panelSection}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={S.monoLabel}>{tx("3D Section Box")}</span>
                <label style={{ fontSize: 11 }}>
                  <input
                    type="checkbox"
                    checked={sectionBox.enabled}
                    onChange={(e) => setSectionBox((b) => ({ ...b, enabled: e.target.checked }))}
                  />{" "}
                  {tx("Active")}
                </label>
              </div>
              {sectionBox.enabled && (
                <div style={{ display: "flex", flexDirection: "column", gap: 4, marginTop: 6, fontSize: 11 }}>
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
                    style={btnStyle(false)}
                    onClick={() => setSectionBox((b) => resetSectionBoxBounds(b, combinedBounds))}
                  >
                    {tx("Reset Box")}
                  </button>
                </div>
              )}
            </div>
          </div>
        )}

        {/* Center WebGL Viewport */}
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
                zIndex: 5,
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
                zIndex: 4,
              }}
            >
              {errorMsg}
            </div>
          )}
          {tool === "draw" && routing.snapTarget && (
            <div
              style={{
                position: "absolute",
                bottom: 12,
                left: 12,
                ...S.chip,
                zIndex: 4,
              }}
            >
              {tx("Snap:")} {routing.snapTarget.label} ({routing.snapTarget.type})
            </div>
          )}
        </div>

        {/* Right Drawer: Inspector (BIM + MEP), Color Legend, Clashes & Issues */}
        {rightOpen && (
          <div
            style={{
              width: 304,
              ...panelCard,
              borderLeft: "1px solid var(--ink-faint)",
              overflowY: "auto",
              flexShrink: 0,
            }}
          >
            {/* Color Mode Legend */}
            <div style={S.panelSection}>
              <div style={S.monoLabel}>{tx("Legend · {{mode}}", { mode: colorMode })}</div>
              {colorMode === "service" && (
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 4, marginTop: 6, fontSize: 11 }}>
                  {ALL_SERVICES.map((svc) => (
                    <div key={svc} style={{ display: "flex", alignItems: "center", gap: 5 }}>
                      <span style={{ width: 10, height: 10, backgroundColor: SERVICE_COLORS[svc], display: "inline-block" }} />
                      <span>{SERVICE_LABELS[svc].name}</span>
                    </div>
                  ))}
                </div>
              )}
              {colorMode === "pressure" && (
                <div style={{ marginTop: 6, fontSize: 11 }}>
                  <div style={{ display: "flex", height: 10, borderRadius: 2, overflow: "hidden" }}>
                    {[0, 0.5, 0.9, 1.0, 1.5, 2.0].map((r, idx) => (
                      <div
                        key={idx}
                        style={{ flex: 1, backgroundColor: pressureHeatmapColor(r * sceneData.targetResidualKpa, sceneData.targetResidualKpa) }}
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
              {colorMode === "velocity" && (
                <div style={{ display: "flex", gap: 10, marginTop: 6, fontSize: 11 }}>
                  <span>● <span style={{ color: "var(--c-positive)" }}>{tx("OK")}</span></span>
                  <span>● <span style={{ color: "var(--cobalt)" }}>{tx("Low")}</span></span>
                  <span>● <span style={{ color: "var(--c-danger)" }}>{tx("High")}</span></span>
                </div>
              )}
              {colorMode === "issues" && (
                <div style={{ display: "flex", gap: 10, marginTop: 6, fontSize: 11 }}>
                  <span>● <span style={{ color: "var(--c-danger)" }}>{tx("Clash")}</span></span>
                  <span>● <span style={{ color: "var(--c-warning)" }}>{tx("Issue")}</span></span>
                  <span style={{ color: "var(--ink-muted)" }}>{tx("● Compliant (dim)")}</span>
                </div>
              )}
            </div>

            {/* Selected Element Inspector */}
            <div style={S.panelSection} data-bim-inspector="1">
              <div style={S.monoLabel}>{tx("Inspector")}</div>

              {/* Finish Material Inspector (Covering) */}
              {selectedBimEl && selectedBimEl.isCovering && (
                <div data-finish-inspector="1" style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 5 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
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
                    <span style={{ fontWeight: 700, fontFamily: "var(--f-mono)", fontSize: 12, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis" }}>
                      {selectedBimEl.materialCode || selectedBimEl.code || selectedBimEl.id}
                      {selectedBimEl.materialName && selectedBimEl.materialName !== selectedBimEl.materialCode
                        ? ` · ${selectedBimEl.materialName}`
                        : ""}
                    </span>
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

                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Room / Zone")}</span>
                    <span style={S.monoReadout}>{selectedBimEl.room || tx("Unassigned")}</span>
                  </div>

                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Height Band")}</span>
                    <span style={S.monoReadout}>
                      {selectedBimEl.coveringShape === "wall_band" || selectedBimEl.coveringShape === "skirting_poly"
                        ? `${Number(selectedBimEl.zFromM ?? 0).toFixed(2)} – ${Number(selectedBimEl.zToM ?? 0).toFixed(2)} m`
                        : `${Number(selectedBimEl.zFromM ?? 0).toFixed(2)} m`}
                    </span>
                  </div>

                  {Number(selectedBimEl.raw?.drop_ceiling_riser_m) > 0 && (
                    <div style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Drop Riser")}</span>
                      <span style={S.monoReadout}>{`${Number(selectedBimEl.raw.drop_ceiling_riser_m).toFixed(2)} m`}</span>
                    </div>
                  )}

                  {Number(selectedBimEl.raw?.upturn_m) > 0 && (
                    <div style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Upturn")}</span>
                      <span style={S.monoReadout}>{`${Number(selectedBimEl.raw.upturn_m).toFixed(2)} m`}</span>
                    </div>
                  )}

                  {selectedBimEl.sourceSheet && (
                    <div style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Source Sheet")}</span>
                      <span
                        title={selectedBimEl.sourceSheet}
                        style={{ ...S.monoReadout, maxWidth: 185, whiteSpace: "normal", wordBreak: "break-word", textAlign: "right" }}
                      >
                        {formatSourceSheetLabel(selectedBimEl.sourceSheet, bimModel)}
                      </span>
                    </div>
                  )}

                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Net Area")}</span>
                    <span style={S.monoReadout}>{`${Number(selectedBimEl.areaM2 || 0).toFixed(2)} m²`}</span>
                  </div>

                  {(selectedBimEl.subtype === "skirting" || selectedBimEl.category === "skirting") && (
                    <div style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Linear")}</span>
                      <span style={S.monoReadout}>{`${Number(selectedBimEl.lengthM || 0).toFixed(2)} m`}</span>
                    </div>
                  )}

                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Thickness")}</span>
                    <span style={S.monoReadout}>{`${Number(selectedBimEl.thicknessMm || 0).toFixed(1)} mm`}</span>
                  </div>

                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Material Volume")}</span>
                    <span style={S.monoReadout}>{`${Number(selectedBimEl.volumeM3 || 0).toFixed(3)} m³`}</span>
                  </div>

                  <div style={{ display: "flex", gap: 6, marginTop: 4 }}>
                    <button
                      type="button"
                      style={{ ...btnStyle(false), flex: 1 }}
                      onClick={() => flyToPoint(selectedBimEl.center, 4.0)}
                    >
                      {tx("Focus")}
                    </button>
                    {projectId && (
                      <button
                        type="button"
                        style={{ ...btnStyle(false), borderColor: "var(--c-danger)", color: "var(--c-danger)" }}
                        disabled={busy}
                        onClick={() => deleteBimElement(selectedBimEl.id)}
                      >
                        {tx("Delete")}
                      </button>
                    )}
                  </div>
                </div>
              )}

              {/* Architectural / Structural BIM Element Inspector */}
              {selectedBimEl && !selectedBimEl.isCovering && bimDraft && (
                <div style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 5 }}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 4 }}>
                    <span style={{ fontWeight: 700, fontFamily: "var(--f-mono)", fontSize: 12 }}>
                      {bimKindLabel(selectedBimEl.kind)} · {selectedBimEl.code || selectedBimEl.id}
                    </span>
                    <span
                      style={{
                        fontSize: 10,
                        fontFamily: "var(--f-mono)",
                        padding: "1px 5px",
                        borderRadius: "var(--r-1)",
                        background: selectedBimEl.reviewed ? "var(--tint-active)" : "var(--paper-shadow)",
                        color: selectedBimEl.reviewed ? "var(--c-positive)" : "var(--c-warning)",
                        border: `1px solid ${selectedBimEl.reviewed ? "var(--c-positive)" : "var(--c-warning)"}`,
                      }}
                    >
                      {selectedBimEl.reviewed ? tx("Reviewed") : tx("Proposal")}
                    </span>
                  </div>

                  <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                    <span style={{ ...S.chip, fontSize: 10, padding: "1px 6px" }}>
                      {bimDisciplineLabel(selectedBimEl.discipline)}
                    </span>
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

                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Center (X, Y, Z)")}</span>
                    <span style={S.monoReadout}>
                      {`${selectedBimEl.center[0].toFixed(2)}, ${selectedBimEl.center[2].toFixed(2)}, ${selectedBimEl.center[1].toFixed(2)} m`}
                    </span>
                  </div>

                  {selectedBimEl.kind === "wall" && (
                    <div style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Length / Openings")}</span>
                      <span style={S.monoReadout}>
                        {tx("{{len}} m · {{ops}} openings", {
                          len: selectedBimEl.lengthM.toFixed(2),
                          ops: selectedBimEl.openings.length,
                        })}
                      </span>
                    </div>
                  )}

                  {(selectedBimEl.kind === "beam" || selectedBimEl.kind === "tie_beam") && (
                    <div style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Span")}</span>
                      <span style={S.monoReadout}>{`${selectedBimEl.lengthM.toFixed(2)} m`}</span>
                    </div>
                  )}

                  <label style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Name")}</span>
                    <input
                      type="text"
                      value={bimDraft.name}
                      onChange={(e) => setBimDraft((d) => ({ ...d, name: e.target.value }))}
                      style={{ ...inputStyle, width: 140 }}
                    />
                  </label>

                  <label style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Code")}</span>
                    <input
                      type="text"
                      value={bimDraft.code}
                      onChange={(e) => setBimDraft((d) => ({ ...d, code: e.target.value }))}
                      style={{ ...inputStyle, width: 100 }}
                    />
                  </label>

                  <label style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Floor")}</span>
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
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Z Offset (m)")}</span>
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
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Width (m)")}</span>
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
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Depth (m)")}</span>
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
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Length (m)")}</span>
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

                  {(selectedBimEl.kind === "wall" || selectedBimEl.kind === "slab") && (
                    <label style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Thickness (m)")}</span>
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
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Height (m)")}</span>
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
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Concrete Grade")}</span>
                      <input
                        type="text"
                        placeholder={tx("e.g. K-300")}
                        value={bimDraft.concrete_grade}
                        onChange={(e) => setBimDraft((d) => ({ ...d, concrete_grade: e.target.value }))}
                        style={{ ...inputStyle, width: 100 }}
                      />
                    </label>
                  )}

                  <div style={{ display: "flex", gap: 6, marginTop: 4 }}>
                    <button
                      type="button"
                      style={{ ...btnStyle(true), flex: 1 }}
                      disabled={busy || !projectId}
                      onClick={handleSaveBimDraft}
                    >
                      {tx("Save")}
                    </button>
                    <button
                      type="button"
                      style={btnStyle(false)}
                      onClick={() => flyToPoint(selectedBimEl.center, 4.5)}
                    >
                      {tx("Focus")}
                    </button>
                    <button
                      type="button"
                      style={{ ...btnStyle(false), borderColor: "var(--c-danger)", color: "var(--c-danger)" }}
                      disabled={busy || !projectId}
                      onClick={() => deleteBimElement(selectedBimEl.id)}
                    >
                      {tx("Delete")}
                    </button>
                  </div>

                  {(attachedFinishes.coverings.length > 0 || attachedFinishes.inline.length > 0) && (
                    <div data-attached-finishes="1" style={{ marginTop: 6, paddingTop: 6, borderTop: "1px dashed var(--ink-faint)", display: "flex", flexDirection: "column", gap: 4 }}>
                      <div style={S.monoLabel}>{tx("Applied Finishes")}</div>
                      {attachedFinishes.coverings.map((cov) => (
                        <button
                          key={cov.id}
                          type="button"
                          onClick={() => {
                            setSelected({ type: "bim", id: cov.id, bimId: cov.id, kind: "covering", discipline: "architectural" });
                            flyToPoint(cov.center, 3.8);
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
                            gap: 6,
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
              )}

              {/* Room + Finishes Inspector */}
              {selectedRoom && !selectedBimEl && (
                <div data-room-inspector="1" style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 5 }}>
                  <div style={{ fontWeight: 700, fontFamily: "var(--f-mono)" }}>
                    {selectedRoom.name || selectedRoom.label || selectedRoom.id}
                  </div>
                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Floor")}</span>
                    <span style={S.monoReadout}>{`F${selectedRoom.floorIndex ?? 0}`}</span>
                  </div>
                  {selectedRoom.area_m2 != null && (
                    <div style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Area")}</span>
                      <span style={S.monoReadout}>{`${Number(selectedRoom.area_m2).toFixed(2)} m²`}</span>
                    </div>
                  )}
                  {(attachedFinishes.coverings.length > 0 || attachedFinishes.inline.length > 0) && (
                    <div style={{ marginTop: 4, paddingTop: 6, borderTop: "1px dashed var(--ink-faint)", display: "flex", flexDirection: "column", gap: 4 }}>
                      <div style={S.monoLabel}>{tx("Room Finishes")}</div>
                      {attachedFinishes.coverings.map((cov) => (
                        <button
                          key={cov.id}
                          type="button"
                          onClick={() => {
                            setSelected({ type: "bim", id: cov.id, bimId: cov.id, kind: "covering", discipline: "architectural" });
                            flyToPoint(cov.center, 3.8);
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
              )}

              {selectedNode && (
                <div style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 5 }}>
                  <div style={{ fontWeight: 700, fontFamily: "var(--f-mono)" }}>{selectedNode.id}</div>
                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Floor / Role")}</span>
                    <span>F{selectedNode.floorIndex} · {selectedNode.role}</span>
                  </div>
                  {(selectedNode.component || selectedNode.fixture) && (
                    <div style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Type")}</span>
                      <span>{selectedNode.component || selectedNode.fixture}</span>
                    </div>
                  )}
                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Plan (X, Y)")}</span>
                    <span style={S.monoReadout}>
                      {selectedNode.pos[0].toFixed(2)}, {selectedNode.pos[2].toFixed(2)} m
                    </span>
                  </div>
                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Base Datum")}</span>
                    <span style={S.monoReadout}>{selectedNode.baseElevationM.toFixed(2)} m</span>
                  </div>
                  <label style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Z Offset (m)")}</span>
                    <input
                      type="number"
                      step="0.05"
                      value={selectedNode.zOffsetM}
                      onChange={(e) => applyNodeZOffset(selectedNode.id, e.target.value)}
                      style={{ width: 76, fontFamily: "var(--f-mono)", fontSize: 11.5 }}
                    />
                  </label>
                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Total Z")}</span>
                    <span style={S.monoReadout}>{selectedNode.elevationM.toFixed(2)} m</span>
                  </div>
                  {selectedNode.pressureKpa !== null && (
                    <div style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Residual P")}</span>
                      <span style={S.monoReadout}>{`${selectedNode.pressureKpa.toFixed(1)} kPa`}</span>
                    </div>
                  )}
                  <div style={{ display: "flex", gap: 6, marginTop: 4 }}>
                    <button
                      style={btnStyle(false)}
                      onClick={() => applyNodeZOffset(selectedNode.id, selectedNode.zOffsetM - 0.45)}
                      title={tx("Lower node by 0.45 m to duck under structural beam")}
                    >
                      {tx("Duck -0.45m")}
                    </button>
                    <button
                      style={btnStyle(false)}
                      onClick={() => {
                        commitMechxEdit(deleteElementsInMechx(mechx, { nodeIds: [selectedNode.id] }), { persist: true });
                        setSelected(null);
                      }}
                    >
                      {tx("Delete")}
                    </button>
                  </div>
                </div>
              )}

              {selectedEdge && (
                <div style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 5 }}>
                  <div style={{ fontWeight: 700, fontFamily: "var(--f-mono)" }}>{selectedEdge.id}</div>
                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Service")}</span>
                    <span>{SERVICE_LABELS[selectedEdge.service]?.name || selectedEdge.service} ({selectedEdge.kind})</span>
                  </div>
                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Length")}</span>
                    <span style={S.monoReadout}>{selectedEdge.lengthM.toFixed(2)} m</span>
                  </div>
                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Size")}</span>
                    <span style={S.monoReadout}>
                      {selectedEdge.shape === "rectangular"
                        ? `${Math.round(selectedEdge.widthM * 1000)}×${Math.round(selectedEdge.heightM * 1000)} mm`
                        : `DN ${Math.round(selectedEdge.diameterMm || selectedEdge.outerDiameterM * 1000)} mm`}
                    </span>
                  </div>
                  {selectedEdge.flowLps !== null && (
                    <div style={S.kvRow}>
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Flow / Vel")}</span>
                      <span style={S.monoReadout}>
                        {`${Number(selectedEdge.flowLps).toFixed(2)} L/s · ${Number(selectedEdge.velocityMps || 0).toFixed(2)} m/s`}
                      </span>
                    </div>
                  )}
                  <div style={{ display: "flex", gap: 6, marginTop: 4 }}>
                    <button
                      style={btnStyle(false)}
                      onClick={() => {
                        const mid = [
                          (selectedEdge.fromPos[0] + selectedEdge.toPos[0]) / 2,
                          (selectedEdge.fromPos[1] + selectedEdge.toPos[1]) / 2,
                          (selectedEdge.fromPos[2] + selectedEdge.toPos[2]) / 2,
                        ];
                        const res = splitEdgeInMechx(mechx, selectedEdge.id, mid, sceneData.building, sceneData.calibrations);
                        if (res.teeNodeId) {
                          commitMechxEdit(res.mechx, { persist: true });
                          setSelected({ type: "node", id: res.teeNodeId });
                        }
                      }}
                    >
                      {tx("Split / Tee")}
                    </button>
                    <button
                      style={btnStyle(false)}
                      onClick={() => {
                        commitMechxEdit(deleteElementsInMechx(mechx, { edgeIds: [selectedEdge.id] }), { persist: true });
                        setSelected(null);
                      }}
                    >
                      {tx("Delete")}
                    </button>
                  </div>
                </div>
              )}

              {selectedClash && (
                <div style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 5 }}>
                  <div style={{ fontWeight: 700, color: "var(--c-danger)" }}>{selectedClash.title}</div>
                  <div style={{ fontSize: 11.5 }}>{selectedClash.message}</div>
                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Overlap")}</span>
                    <span style={S.monoReadout}>{Math.round(selectedClash.overlapMm)} mm</span>
                  </div>
                  <button style={btnStyle(false)} onClick={() => flyToPoint(selectedClash.pos, 3.0)}>
                    {tx("Focus Camera")}
                  </button>
                </div>
              )}

              {!selectedBimEl && !selectedRoom && !selectedNode && !selectedEdge && !selectedClash && (
                <div style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 6 }}>
                  {tx("Click any wall, finish covering, column, beam, slab, pipe, duct, node, equipment, or clash sphere in 3D.")}
                </div>
              )}
            </div>

            {/* Finishes Rollup Summary */}
            {finishesRollup.count > 0 && (
              <div style={S.panelSection} data-bim-finishes-rollup="1">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={S.monoLabel}>{tx("Finishes Rollup ({{n}})", { n: finishesRollup.count })}</span>
                  <span style={{ ...S.monoReadout, fontSize: 11 }}>{`${finishesRollup.totalVolumeM3.toFixed(3)} m³`}</span>
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: 3, marginTop: 6, fontSize: 11.5 }}>
                  <div style={S.kvRow}>
                    <span style={{ color: "var(--ink-muted)" }}>{tx("Ceramic (Floor + Wall)")}</span>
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
                      <span style={{ color: "var(--ink-muted)" }}>{tx("Other Floor Finishes")}</span>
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
                  <div style={{ ...S.kvRow, borderTop: "1px dashed var(--ink-faint)", paddingTop: 4, marginTop: 2 }}>
                    <span style={{ fontWeight: 600 }}>{tx("Total Volume")}</span>
                    <span style={{ ...S.monoReadout, fontWeight: 700 }}>{`${finishesRollup.totalVolumeM3.toFixed(3)} m³`}</span>
                  </div>
                </div>
              </div>
            )}

            {/* 3D Clashes List */}
            <div style={S.panelSection}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={S.monoLabel}>{tx("3D Clashes ({{n}})", { n: sceneData.clashes.length })}</span>
              </div>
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
                        onClick={() => {
                          setSelected({ type: "clash", id: c.id, data: c });
                          flyToPoint(c.pos, 3.2);
                        }}
                        style={{
                          textAlign: "left",
                          padding: "6px 8px",
                          background: "var(--surface-pop)",
                          border: "1px solid var(--ink-faint)",
                          borderLeft: `3px solid ${clr}`,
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

            {/* Design Issues List */}
            <div style={S.panelSection}>
              <div style={S.monoLabel}>
                {tx("Design Issues ({{n}})", { n: sceneData.issues.filter((i) => !i.is_verify).length })}
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 4, marginTop: 6 }}>
                {sceneData.issues
                  .filter((i) => !i.is_verify)
                  .slice(0, 25)
                  .map((iss, idx) => (
                    <button
                      key={iss.key || idx}
                      onClick={() => {
                        if (iss.node_id) {
                          const nd = sceneData.nodes.find((n) => n.id === iss.node_id);
                          if (nd) {
                            setSelected({ type: "node", id: nd.id, nodeId: nd.id, data: nd });
                            flyToPoint(nd.pos, 3.5);
                          }
                        } else if (iss.edge_id) {
                          const ed = sceneData.edges.find((e) => e.id === iss.edge_id);
                          if (ed) {
                            setSelected({ type: "edge", id: ed.id, data: ed });
                            flyToPoint(
                              [(ed.fromPos[0] + ed.toPos[0]) / 2, (ed.fromPos[1] + ed.toPos[1]) / 2, (ed.fromPos[2] + ed.toPos[2]) / 2],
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
          {cursor3d
            ? `X ${cursor3d[0].toFixed(2)}m · Y ${cursor3d[2].toFixed(2)}m · Z ${cursor3d[1].toFixed(2)}m`
            : `Work Plane Z = ${activeWorkPlaneY.toFixed(2)} m`}
          {tool === "draw" && routing.axisLock ? ` · LOCK ${routing.axisLock}` : ""}
        </span>
        <span>
          {tx("{{bim}} BIM · {{nodes}} nodes · {{runs}} runs · {{clashes}} clashes", {
            bim: bimSceneData.counts.total,
            nodes: sceneData.nodes.length,
            runs: sceneData.edges.length,
            clashes: sceneData.clashes.length,
          })}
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
