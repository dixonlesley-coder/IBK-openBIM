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
  const archGroupRef = useRef(null);
  const archGridGroupRef = useRef(null);
  const workPlaneHelperRef = useRef(null);
  const routingPreviewRef = useRef(null);
  const sectionBoxHelperRef = useRef(null);
  const selectionRingRef = useRef(null);
  const gizmoAnchorRef = useRef(null);
  const fittedRef = useRef(false);
  const flyAnimRef = useRef(null);

  // Model + Solve + Clashes state
  const [mechx, setMechx] = useState(() => initialModel || defaultEmptyMechx(projectName || "MEP 3D"));
  const [rev, setRev] = useState(0);
  const [solveResult, setSolveResult] = useState(() => initialSolve || null);
  const [clashes, setClashes] = useState([]);
  const [storeysMeta, setStoreysMeta] = useState([]);
  const [statusMsg, setStatusMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [lost, setLost] = useState(false);

  // Undo / Redo stacks
  const historyRef = useRef({ past: [], future: [] });
  const [historyCounts, setHistoryCounts] = useState({ past: 0, future: 0 });
  const syncHistoryCounts = () =>
    setHistoryCounts({ past: historyRef.current.past.length, future: historyRef.current.future.length });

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

  // Architectural & layer visibility state
  const [archOpacity, setArchOpacity] = useState(0.32);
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

  const activeWorkPlaneY = useMemo(
    () =>
      resolveWorkPlaneY({
        mode: workPlaneMode,
        floorIndex: workPlaneFloor,
        customElevationM: workPlaneCustomZ,
        building: sceneData.building,
      }),
    [workPlaneMode, workPlaneFloor, workPlaneCustomZ, sceneData.building]
  );
  const workPlaneYRef = useRef(activeWorkPlaneY);
  workPlaneYRef.current = activeWorkPlaneY;
  const workPlaneFloorRef = useRef(workPlaneFloor);
  workPlaneFloorRef.current = workPlaneFloor;
  const gridStepRef = useRef(gridStepM);
  gridStepRef.current = gridStepM;

  // Keep sectionBox bounds synced when building bounds expand significantly
  useEffect(() => {
    setSectionBox((prev) => {
      if (prev.enabled) return { ...prev, bounds: sceneData.bounds };
      return createSectionBox(sceneData.bounds);
    });
  }, [sceneData.bounds]);

  // ── Backend API load / save / solve / clashes ───────────────────────────────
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
      try {
        const clRes = await authedFetch(`/api/projects/${encodeURIComponent(pid)}/mep/clashes`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ clearance_mm: 25.0, include_structure: true }),
        });
        if (clRes.ok) {
          const clJson = await clRes.json();
          setClashes(Array.isArray(clJson.clashes) ? clJson.clashes : []);
        }
      } catch {
        /* clash endpoint optional when no IFC or not ready */
      }
    },
    []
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

  const commitMechxEdit = useCallback(
    (nextMechx, { persist = true } = {}) => {
      historyRef.current.past.push(mechxRef.current);
      if (historyRef.current.past.length > 50) historyRef.current.past.shift();
      historyRef.current.future = [];
      syncHistoryCounts();
      setMechx(nextMechx);
      if (persist) persistAndResolve(nextMechx);
    },
    [persistAndResolve]
  );

  const handleUndo = useCallback(() => {
    const past = historyRef.current.past;
    if (!past.length) return;
    const prev = past.pop();
    historyRef.current.future.push(mechxRef.current);
    syncHistoryCounts();
    setMechx(prev);
    setSelected(null);
    persistAndResolve(prev);
  }, [persistAndResolve]);

  const handleRedo = useCallback(() => {
    const future = historyRef.current.future;
    if (!future.length) return;
    const nxt = future.pop();
    historyRef.current.past.push(mechxRef.current);
    syncHistoryCounts();
    setMechx(nxt);
    setSelected(null);
    persistAndResolve(nxt);
  }, [persistAndResolve]);

  // Initial load from backend when projectId is present
  useEffect(() => {
    if (!projectId) return;
    let cancelled = false;
    (async () => {
      setBusy(true);
      setStatusMsg(tx("Loading MEP model…"));
      try {
        const res = await authedFetch(`/api/projects/${encodeURIComponent(projectId)}/mep`);
        if (res.ok && !cancelled) {
          const data = await res.json();
          setRev(data.rev || 0);
          if (data.model) setMechx(data.model);
          await refreshSolveAndClashes(projectId);
          setStatusMsg(tx("Ready (rev {{rev}})", { rev: data.rev || 0 }));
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
  }, [projectId, refreshSolveAndClashes]);

  // ── Mount Three.js renderer, cameras, OrbitControls, TransformControls ───────
  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return undefined;

    const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setClearColor(0x0f1419, 1);
    renderer.localClippingEnabled = false;
    mount.appendChild(renderer.domElement);

    const threeScene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(45, 1, 0.05, 2000);
    camera.position.set(15, 18, 22);

    const orbit = new OrbitControls(camera, renderer.domElement);
    orbit.enableDamping = true;
    orbit.screenSpacePanning = true;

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

    engineRef.current = { renderer, scene: threeScene, camera, orbit, transform };

    const resize = () => {
      const w = mount.clientWidth || 1;
      const h = mount.clientHeight || 1;
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(mount);

    const onLost = (e) => {
      e.preventDefault();
      setLost(true);
    };
    renderer.domElement.addEventListener("webglcontextlost", onLost);

    // TransformControls drag handling
    let draggingNodeId = null;
    transform.addEventListener("dragging-changed", (ev) => {
      orbit.enabled = !ev.value;
      if (ev.value) {
        draggingNodeId = gizmoAnchor.userData.nodeId || null;
      } else if (draggingNodeId) {
        const pos = [gizmoAnchor.position.x, gizmoAnchor.position.y, gizmoAnchor.position.z];
        const sd = sceneDataRef.current;
        const updated = moveNodeInMechx(mechxRef.current, draggingNodeId, pos, sd.building, sd.calibrations);
        draggingNodeId = null;
        commitMechxEdit(updated, { persist: true });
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

    const onPointerMove = (e) => {
      const rc = rayAt(e.clientX, e.clientY);
      const sd = sceneDataRef.current;
      const hitPt = intersectWorkPlaneRaycaster(rc, workPlaneYRef.current);
      if (hitPt) setCursor3d(hitPt);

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

      // Raycast MEP group for select / split
      const targets = [];
      if (mepGroupRef.current) {
        mepGroupRef.current.traverse((o) => {
          if (o.isMesh && o.userData?.pickType && visibleChain(o)) targets.push(o);
        });
      }
      const hits = rc.intersectObjects(targets, false);
      if (!hits.length) {
        if (toolRef.current === "select") setSelected(null);
        return;
      }
      const top = hits[0];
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

    let raf = 0;
    const loop = () => {
      raf = requestAnimationFrame(loop);
      if (flyAnimRef.current) {
        const anim = flyAnimRef.current;
        anim.alpha = Math.min(1, anim.alpha + 0.12);
        camera.position.lerp(anim.camPos, 0.2);
        orbit.target.lerp(anim.target, 0.2);
        if (anim.alpha >= 1) flyAnimRef.current = null;
      }
      orbit.update();
      renderer.render(threeScene, camera);
    };
    loop();

    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      renderer.domElement.removeEventListener("webglcontextlost", onLost);
      renderer.domElement.removeEventListener("pointermove", onPointerMove);
      renderer.domElement.removeEventListener("pointerdown", onPointerDown);
      renderer.domElement.removeEventListener("pointerup", onPointerUp);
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

  // Update architectural opacity / wireframe dynamically without reloading GLBs
  useEffect(() => {
    const archGroup = archGroupRef.current;
    if (!archGroup) return;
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
  }, [archOpacity, archWireframe]);

  // ── Stacked Floor-Plan Grid Planes (always available, especially without IFC shell) ──
  useEffect(() => {
    const gridGroup = archGridGroupRef.current;
    if (!gridGroup) return;
    disposeThreeObject(gridGroup);
    gridGroup.clear();
    if (!showFloorPlanes) return;

    const b = sceneData.building;
    const { min, max } = sceneData.bounds;
    const w = Math.max(max[0] - min[0], 12);
    const d = Math.max(max[2] - min[2], 12);
    const cx = (min[0] + max[0]) / 2;
    const cz = (min[2] + max[2]) / 2;

    b.floors.forEach((fl, idx) => {
      if (visibleFloors && !visibleFloors.has(idx)) return;
      const y = b.floorElevationM(idx);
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

    // Optional calibrated plan underlay canvas on ground floor
    if (planSkin?.canvas && sheet?.widthPx > 0 && sheet?.upp > 0) {
      const mpp = sheet.upp * 0.3048;
      const sw = sheet.widthPx * mpp;
      const sh = sheet.heightPx * mpp;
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
      pMesh.position.set(sw / 2, b.floorElevationM(0) - 0.005, sh / 2);
      pMesh.userData = { floorIndex: 0, excludeFromFit: true };
      gridGroup.add(pMesh);
    }
  }, [showFloorPlanes, sceneData.building, sceneData.bounds, visibleFloors, planSkin, sheet, archOpacity]);

  // ── Rebuild MEP 3D Group on sceneData change ─────────────────────────────────
  const fitCamera = useCallback((presetName = "iso") => {
    const eng = engineRef.current;
    if (!eng) return;
    const { center, radius } = sceneDataRef.current.bounds;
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
    eng.scene.add(group);
    mepGroupRef.current = group;

    applySectionBoxToScene(eng.renderer, [group, archGroupRef.current, archGridGroupRef.current], sectionBox);
    if (visibleFloors) {
      filterStoreyVisibility(archGroupRef.current, visibleFloors);
    }
    if (!fittedRef.current) {
      fitCamera("iso");
      fittedRef.current = true;
    }
  }, [sceneData, showRooms, showClashes, fitCamera]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Work Plane Helper ────────────────────────────────────────────────────────
  useEffect(() => {
    const eng = engineRef.current;
    if (!eng) return;
    if (workPlaneHelperRef.current) {
      eng.scene.remove(workPlaneHelperRef.current);
      disposeThreeObject(workPlaneHelperRef.current);
      workPlaneHelperRef.current = null;
    }
    if (!showWorkPlane) return;
    const helper = buildWorkPlaneHelper({
      yM: activeWorkPlaneY,
      bounds: sceneData.bounds,
      gridStepM: Math.max(gridStepM, 0.25),
    });
    eng.scene.add(helper);
    workPlaneHelperRef.current = helper;
  }, [showWorkPlane, activeWorkPlaneY, sceneData.bounds, gridStepM]);

  // ── Live Routing Preview Helper ──────────────────────────────────────────────
  useEffect(() => {
    const eng = engineRef.current;
    if (!eng) return;
    if (routingPreviewRef.current) {
      eng.scene.remove(routingPreviewRef.current);
      disposeThreeObject(routingPreviewRef.current);
      routingPreviewRef.current = null;
    }
    if (tool !== "draw" || (!routing.chain.length && !routing.previewPoint)) return;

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
      [mepGroupRef.current, archGroupRef.current, archGridGroupRef.current],
      sectionBox
    );
    const helper = buildSectionBoxHelper(sectionBox);
    if (helper) {
      eng.scene.add(helper);
      sectionBoxHelperRef.current = helper;
    }
  }, [sectionBox]);

  // ── Selection Ring & TransformControls Attachment ────────────────────────────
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

    if (tool === "select" && selNode) {
      anchor.position.set(selNode.pos[0], selNode.pos[1], selNode.pos[2]);
      anchor.userData.nodeId = selNode.id;
      eng.transform.attach(anchor);
      helper.visible = true;
    } else {
      eng.transform.detach();
      anchor.userData.nodeId = null;
      helper.visible = false;
    }

    // Visual selection highlight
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
  }, [selected, tool, sceneData]);

  // ── Keyboard Shortcuts ───────────────────────────────────────────────────────
  useEffect(() => {
    const onKeyDown = (e) => {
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
        if (selected.nodeId || selected.type === "node") {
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
  }, [handleUndo, handleRedo, selected, commitMechxEdit, onClose]);

  // ── Actions ──────────────────────────────────────────────────────────────────
  const flyToPoint = useCallback((pt, dist = 4.0) => {
    const eng = engineRef.current;
    if (!eng || !pt) return;
    flyAnimRef.current = {
      alpha: 0,
      target: new THREE.Vector3(pt[0], pt[1], pt[2]),
      camPos: new THREE.Vector3(pt[0] + dist * 0.7, pt[1] + dist * 0.55, pt[2] + dist * 0.75),
    };
  }, []);

  const handleExportIfc4 = async () => {
    if (!projectId) return;
    setBusy(true);
    setStatusMsg(tx("Exporting IFC4…"));
    try {
      const res = await authedFetch(`/api/projects/${encodeURIComponent(projectId)}/mep/ifc/export`);
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(String(d?.detail || `${res.status} ${res.statusText}`));
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${(mechx.project?.name || projectId || "mep").replace(/[^\w.-]+/g, "_")}-mep.ifc`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      setStatusMsg(tx("IFC4 exported"));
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

  const btnStyle = (active = false) => ({
    padding: "4px 8px",
    fontSize: 11.5,
    fontFamily: "var(--f-mono)",
    cursor: "pointer",
    border: `1px solid ${active ? "var(--cobalt)" : "var(--ink-faint)"}`,
    background: active ? "var(--cobalt)" : "var(--surface-pop)",
    color: active ? "var(--accent-contrast)" : "var(--ink)",
    borderRadius: "var(--r-1)",
    whiteSpace: "nowrap",
  });

  const panelCard = {
    background: "var(--paper-bright)",
    color: "var(--ink)",
    borderColor: "var(--ink-faint)",
    fontSize: 12,
  };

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
      <div
        style={{
          height: 46,
          background: "var(--paper-cream)",
          borderBottom: "1px solid var(--ink-faint)",
          display: "flex",
          alignItems: "center",
          gap: 8,
          padding: "0 10px",
          overflowX: "auto",
          flexShrink: 0,
        }}
      >
        {viewModeToggle}
        <strong style={{ fontFamily: "var(--f-display)", fontSize: 13, whiteSpace: "nowrap" }}>
          {mechx.project?.name || projectName || sheetLabel || "MEP 3D"}
        </strong>

        <div style={{ width: 1, height: 22, background: "var(--ink-faint)" }} />

        {/* Tools */}
        <div style={{ display: "flex", gap: 4 }}>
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
                style={{ fontSize: 11.5, padding: "3px 6px", background: "var(--surface-pop)", color: "var(--ink)", border: "1px solid var(--ink-faint)" }}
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

        <div style={{ width: 1, height: 22, background: "var(--ink-faint)" }} />

        {/* Undo / Redo */}
        <button style={btnStyle(false)} disabled={!historyCounts.past} onClick={handleUndo} title={tx("Undo (Ctrl+Z)")}>
          ↶ {tx("Undo")}
        </button>
        <button style={btnStyle(false)} disabled={!historyCounts.future} onClick={handleRedo} title={tx("Redo (Ctrl+Y)")}>
          ↷ {tx("Redo")}
        </button>

        <div style={{ width: 1, height: 22, background: "var(--ink-faint)" }} />

        {/* Color Modes */}
        <div style={{ display: "flex", gap: 3 }}>
          {COLOR_MODES.map((m) => (
            <button key={m.id} style={btnStyle(colorMode === m.id)} onClick={() => setColorMode(m.id)}>
              {tx(m.label)}
            </button>
          ))}
        </div>

        <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 6 }}>
          {projectId && (
            <>
              <button style={btnStyle(false)} disabled={busy} onClick={() => persistAndResolve(mechx)}>
                {busy ? tx("Solving…") : tx("Solve & Clash Check")}
              </button>
              <button style={btnStyle(false)} disabled={busy} onClick={handleExportIfc4}>
                {tx("Export IFC4")}
              </button>
            </>
          )}
          <button style={btnStyle(false)} onClick={() => fitCamera("plan")}>{tx("Plan")}</button>
          <button style={btnStyle(false)} onClick={() => fitCamera("iso")}>{tx("3D Iso")}</button>
          <button style={btnStyle(false)} onClick={() => setLeftOpen((v) => !v)}>{leftOpen ? "◧" : "◨"}</button>
          <button style={btnStyle(false)} onClick={() => setRightOpen((v) => !v)}>{rightOpen ? "◨" : "◧"}</button>
          {onClose && (
            <button style={btnStyle(false)} onClick={onClose} title={tx("Close (Esc)")}>
              ×
            </button>
          )}
        </div>
      </div>

      {/* ── Main 3-Column Viewport + Left/Right Drawers ─────────────────────── */}
      <div style={{ flex: 1, display: "flex", minHeight: 0, position: "relative" }}>
        {/* Left Drawer: Work Plane, Arch Context, Storeys, Services, Section Box */}
        {leftOpen && (
          <div
            style={{
              width: 276,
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
                  {sceneData.building.floors.map((f, i) => (
                    <option key={i} value={i}>{f.name}</option>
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
                      {sceneData.building.floors.map((f, i) => (
                        <option key={i} value={i}>{f.name}</option>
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

            {/* Architectural Context */}
            <div style={S.panelSection}>
              <div style={S.monoLabel}>{tx("Architectural Context")}</div>
              <label style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 6, fontSize: 11.5 }}>
                <span>{tx("Opacity")} ({Math.round(archOpacity * 100)}%)</span>
                <input
                  type="range"
                  min="0.05"
                  max="1"
                  step="0.05"
                  value={archOpacity}
                  onChange={(e) => setArchOpacity(Number(e.target.value))}
                  style={{ width: 120 }}
                />
              </label>
              <div style={{ display: "flex", gap: 10, marginTop: 6, fontSize: 11.5 }}>
                <label>
                  <input type="checkbox" checked={archWireframe} onChange={(e) => setArchWireframe(e.target.checked)} />{" "}
                  {tx("Wireframe")}
                </label>
                <label>
                  <input type="checkbox" checked={showFloorPlanes} onChange={(e) => setShowFloorPlanes(e.target.checked)} />{" "}
                  {tx("Floor Grids")}
                </label>
              </div>
              <div style={{ display: "flex", gap: 10, marginTop: 4, fontSize: 11.5 }}>
                <label>
                  <input type="checkbox" checked={showRooms} onChange={(e) => setShowRooms(e.target.checked)} />{" "}
                  {tx("HVAC Rooms")}
                </label>
                <label>
                  <input type="checkbox" checked={showClashes} onChange={(e) => setShowClashes(e.target.checked)} />{" "}
                  {tx("Clashes")}
                </label>
              </div>
              <div style={{ fontSize: 10.5, color: "var(--ink-muted)", marginTop: 4 }}>
                {storeysMeta.some((s) => s.has_glb)
                  ? tx("IFC GLB shell loaded ({{n}} storeys)", { n: storeysMeta.filter((s) => s.has_glb).length })
                  : tx("No IFC shell uploaded — showing stacked floor grids")}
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
                {sceneData.building.floors.map((f, i) => {
                  const checked = !visibleFloors || visibleFloors.has(i);
                  return (
                    <label key={i} style={{ display: "flex", justifyContent: "space-between", fontSize: 11.5 }}>
                      <span>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => {
                            const next = new Set(
                              visibleFloors || sceneData.building.floors.map((_, idx) => idx)
                            );
                            if (next.has(i)) next.delete(i);
                            else next.add(i);
                            setVisibleFloors(next.size === sceneData.building.floors.length ? null : next);
                          }}
                        />{" "}
                        {f.name}
                      </span>
                      <span style={{ fontFamily: "var(--f-mono)", color: "var(--ink-muted)" }}>
                        +{sceneData.building.floorElevationM(i).toFixed(2)}m
                      </span>
                    </label>
                  );
                })}
              </div>
            </div>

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
                    onClick={() => setSectionBox((b) => resetSectionBoxBounds(b, sceneData.bounds))}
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

        {/* Right Drawer: Inspector, Color Legend, Clashes & Issues */}
        {rightOpen && (
          <div
            style={{
              width: 300,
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
            <div style={S.panelSection}>
              <div style={S.monoLabel}>{tx("Inspector")}</div>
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

              {!selectedNode && !selectedEdge && !selectedClash && (
                <div style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 6 }}>
                  {tx("Click any pipe, duct, node, equipment, or clash sphere in 3D.")}
                </div>
              )}
            </div>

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
          {tx("{{nodes}} nodes · {{runs}} runs · {{clashes}} clashes", {
            nodes: sceneData.nodes.length,
            runs: sceneData.edges.length,
            clashes: sceneData.clashes.length,
          })}
          {statusMsg ? ` · ${statusMsg}` : ""}
        </span>
      </div>
    </div>
  );
}
