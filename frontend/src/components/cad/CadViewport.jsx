import { forwardRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  applyGripDrag,
  applyGridSnap,
  applyOrthoPolar,
  buildLayerMap,
  CadSpatialIndex,
  DEFAULT_OSNAP_MODES,
  findEnclosedRoom,
  findOsnap,
  formatCadLength,
  getCommandPreview,
  getEntityGrips,
  isEntityLocked,
  screenToWorld,
  worldToNorm,
  worldToScreen,
} from "../../lib/cad/index.js";
import { createCadWebGLRenderer } from "./cadRendererWebGL.js";
import { renderCadHud2D, renderCadWorld2D } from "./cadRenderer2D.js";

function clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

const CadViewport = forwardRef(function CadViewport(
  {
    scene = null,
    tf = { x: 0, y: 0, scale: 1 },
    tfRef = null,
    panelOffset = { x: 0, y: 0 },
    mode = "takeoff",
    darkMode = true,
    readOnly = false,
    transparentBg = false,
    forceCanvas2D = false,
    gridOn = true,
    snapOn = false,
    orthoOn = false,
    polarOn = true,
    osnapOn = true,
    osnapModes = DEFAULT_OSNAP_MODES,
    showBindings = false,
    conditionsById = {},
    commandState = null,
    selectedIds = [],
    currentLayer = "0",
    onSelectIds,
    onCommandPoint,
    onCommandText,
    onCommitPatch,
    onCursorMove,
    onDoubleClickEntity,
    onUndo,
    onRedo,
    onToggleGrid,
    onToggleSnap,
    onToggleOrtho,
    onTogglePolar,
    onToggleOsnap,
    onFocusCommandInput,
    onZoomExtents,
    standalonePanZoom = false,
    onTransformChange,
  },
  ref
) {
  const hostRef = useRef(null);
  const baseCanvasRef = useRef(null);
  const hudCanvasRef = useRef(null);
  const glRendererRef = useRef(null);
  const glInitSettledRef = useRef(false);
  const [usingWebGL, setUsingWebGL] = useState(false);
  const [viewSize, setViewSize] = useState({ w: 800, h: 600 });

  // Live mutable interaction state (keeps 60fps pointer moves free of React reconciliation lag)
  const hudDynRef = useRef({
    osnap: null,
    trackingRay: null,
    cursorScreen: null,
    cursorWorld: null,
    activeRay: null,
    hoveredId: null,
    hotGripIndex: -1,
    marquee: null,
    previewRoom: null,
    commandPreview: null,
    dynamicInput: "",
    dragGrip: null,
  });

  const panStateRef = useRef(null);
  const spacePanRef = useRef({ down: false, downAt: 0, dragged: false });
  const midPanRef = useRef({ active: false, button: -1, startX: 0, startY: 0, moved: false });
  const midClickRef = useRef({ lastUpAt: 0 });
  const marqueeStartRef = useRef(null);
  const rafRef = useRef(0);
  const roomHoverTimerRef = useRef(0);

  const interactive = mode === "cad";

  const getCursorMode = useCallback(() => {
    if (!interactive) return "select";
    if (panStateRef.current || midPanRef.current.active) return "grabbing";
    if (spacePanRef.current.down) return "grab";
    return "none";
  }, [interactive]);

  const syncCursorAttr = useCallback(() => {
    if (hostRef.current) {
      hostRef.current.dataset.cursor = getCursorMode();
    }
  }, [getCursorMode]);

  const layerMap = useMemo(() => buildLayerMap(scene?.layers || []), [scene?.layers]);
  const entities = scene?.entities || [];
  const blocks = scene?.blocks || {};

  const spatialIndex = useMemo(() => {
    const idx = new CadSpatialIndex();
    idx.rebuild(entities, blocks);
    return idx;
  }, [entities, blocks]);

  const hudEntities = useMemo(() => {
    const out = [];
    for (const e of entities) {
      if (!e) continue;
      if (
        e.type === "TEXT" ||
        e.type === "MTEXT" ||
        e.type === "DIMENSION" ||
        e.type === "INSERT" ||
        (e.type === "WALL" && Array.isArray(e.openings) && e.openings.length > 0)
      ) {
        out.push(e);
      }
    }
    return out;
  }, [entities]);

  const hudSpatialIndex = useMemo(() => {
    const idx = new CadSpatialIndex();
    idx.rebuild(hudEntities, blocks);
    return idx;
  }, [hudEntities, blocks]);

  const boundEntities = useMemo(() => {
    const out = [];
    for (const e of entities) {
      if (e?.takeoff_binding) out.push(e);
    }
    return out;
  }, [entities]);

  const entityById = useMemo(() => {
    const m = new Map();
    for (const e of entities) if (e?.id) m.set(e.id, e);
    return m;
  }, [entities]);

  const selectedSet = useMemo(() => new Set(selectedIds || []), [selectedIds]);

  const selectedEntities = useMemo(
    () => (selectedIds || []).map((id) => entityById.get(id)).filter(Boolean),
    [selectedIds, entityById]
  );

  // Interactive grips when in SELECT mode with <= 25 selected entities
  const grips = useMemo(() => {
    if (!interactive || (commandState?.activeCommand && commandState.activeCommand !== "SELECT")) return [];
    if (selectedEntities.length === 0 || selectedEntities.length > 25) return [];
    const out = [];
    for (const ent of selectedEntities) {
      if (isEntityLocked(ent, layerMap)) continue;
      for (const g of getEntityGrips(ent)) {
        out.push({ ...g, entity: ent });
      }
    }
    return out;
  }, [interactive, commandState?.activeCommand, selectedEntities, layerMap]);

  const getActiveTf = useCallback(() => {
    const raw = tfRef?.current || tf || { x: 0, y: 0, scale: 1 };
    return {
      x: Number(raw.x) || 0,
      y: Number(raw.y) || 0,
      scale: Number(raw.scale ?? raw.s ?? 1) || 1,
    };
  }, [tf, tfRef]);

  const makeViewTf = useCallback(
    (overrideTf = null) => {
      const t = overrideTf
        ? { x: Number(overrideTf.x) || 0, y: Number(overrideTf.y) || 0, scale: Number(overrideTf.scale ?? overrideTf.s ?? 1) || 1 }
        : getActiveTf();
      return {
        x: t.x,
        y: t.y,
        scale: t.scale,
        xOffset: Number(panelOffset?.x) || 0,
        panelOffsetX: Number(panelOffset?.x) || 0,
        panelOffsetY: Number(panelOffset?.y) || 0,
        viewW: viewSize.w,
        viewH: viewSize.h,
      };
    },
    [getActiveTf, panelOffset?.x, panelOffset?.y, viewSize.w, viewSize.h]
  );

  const toWorld = useCallback(
    (sx, sy, overrideTf = null) => {
      const vtf = makeViewTf(overrideTf);
      const frame = scene?.frame || scene?.extents || { minX: 0, minY: 0, maxX: 1000, maxY: 1000 };
      const viewport = scene?.viewport || { logical_w: 1600, logical_h: 1200 };
      return screenToWorld(sx, sy - vtf.panelOffsetY * vtf.scale, frame, viewport, vtf);
    },
    [makeViewTf, scene?.frame, scene?.extents, scene?.viewport]
  );

  const toScreen = useCallback(
    (wx, wy, overrideTf = null) => {
      const vtf = makeViewTf(overrideTf);
      const frame = scene?.frame || scene?.extents || { minX: 0, minY: 0, maxX: 1000, maxY: 1000 };
      const viewport = scene?.viewport || { logical_w: 1600, logical_h: 1200 };
      const [sx, sy] = worldToScreen(wx, wy, frame, viewport, vtf);
      return [sx, sy + vtf.panelOffsetY * vtf.scale];
    },
    [makeViewTf, scene?.frame, scene?.extents, scene?.viewport]
  );

  const pxPerWorld = useCallback(
    (overrideTf = null) => {
      const vtf = makeViewTf(overrideTf);
      const frame = scene?.frame || scene?.extents || { minX: 0, minY: 0, maxX: 1000, maxY: 1000 };
      const fw = Math.max(1e-9, (frame.maxX ?? 1000) - (frame.minX ?? 0));
      const lw = Math.max(1, Number(scene?.viewport?.logical_w) || 1600);
      return (lw / fw) * vtf.scale;
    },
    [makeViewTf, scene?.frame, scene?.extents, scene?.viewport?.logical_w]
  );

  // Measure host container size
  useEffect(() => {
    const el = hostRef.current;
    if (!el) return undefined;
    const update = () => {
      const r = el.getBoundingClientRect();
      const w = Math.max(1, Math.round(r.width));
      const h = Math.max(1, Math.round(r.height));
      setViewSize((prev) => (prev.w === w && prev.h === h ? prev : { w, h }));
    };
    update();
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(update);
      ro.observe(el);
      return () => ro.disconnect();
    }
    window.addEventListener("resize", update);
    return () => window.removeEventListener("resize", update);
  }, []);

  // Initialize WebGL2 renderer synchronously before browser paint/rAF so Canvas2D never poisons baseCanvas
  useLayoutEffect(() => {
    const base = baseCanvasRef.current;
    if (!base || forceCanvas2D) {
      glInitSettledRef.current = true;
      setUsingWebGL(false);
      return undefined;
    }
    const glr = createCadWebGLRenderer(base);
    glRendererRef.current = glr;
    glInitSettledRef.current = true;
    setUsingWebGL(glr.isSupported());
    const unsub = glr.onContextEvent(({ lost }) => {
      setUsingWebGL(!lost && glr.isSupported());
    });
    return () => {
      glInitSettledRef.current = false;
      unsub();
      glr.dispose();
      glRendererRef.current = null;
    };
  }, [forceCanvas2D]);

  // Draw frame function (imperative so 60fps pan/zoom never waits for React)
  const drawNow = useCallback(
    (overrideTf = null) => {
      const dpr = window.devicePixelRatio || 1;
      const vtf = makeViewTf(overrideTf);
      const baseCanvas = baseCanvasRef.current;
      const hudCanvas = hudCanvasRef.current;
      const glr = glRendererRef.current;

      const webglActive = !forceCanvas2D && glr && glr.isSupported();
      if (webglActive) {
        glr.resize(vtf.viewW, vtf.viewH, dpr);
        glr.render(vtf, darkMode, { transparent: transparentBg });
      } else if (baseCanvas && (forceCanvas2D || glInitSettledRef.current)) {
        const pw = Math.max(1, Math.round(vtf.viewW * dpr));
        const ph = Math.max(1, Math.round(vtf.viewH * dpr));
        if (baseCanvas.width !== pw) baseCanvas.width = pw;
        if (baseCanvas.height !== ph) baseCanvas.height = ph;
        const bctx = baseCanvas.getContext("2d");
        if (bctx) {
          renderCadWorld2D(bctx, scene, vtf, {
            darkMode,
            dpr,
            transparent: transparentBg,
            spatialIndex,
          });
        }
      }

      if (hudCanvas) {
        const pw = Math.max(1, Math.round(vtf.viewW * dpr));
        const ph = Math.max(1, Math.round(vtf.viewH * dpr));
        if (hudCanvas.width !== pw) hudCanvas.width = pw;
        if (hudCanvas.height !== ph) hudCanvas.height = ph;
        const hctx = hudCanvas.getContext("2d");
        if (hctx) {
          const dyn = hudDynRef.current;
          renderCadHud2D(hctx, scene, vtf, {
            darkMode,
            dpr,
            gridVisible: gridOn,
            drawTextAndDims: !!webglActive,
            spatialIndex,
            hudSpatialIndex,
            hudEntities,
            entityById,
            boundEntities,
            selectedIds: selectedSet,
            hoveredId: dyn.hoveredId,
            conditionsById,
            showBindings,
            grips,
            hotGripIndex: dyn.hotGripIndex,
            trackingRay: dyn.trackingRay,
            previewRoom: dyn.previewRoom,
            commandPreview: dyn.commandPreview,
            marquee: dyn.marquee,
            osnap: osnapOn ? dyn.osnap : null,
            cursorScreen: dyn.cursorScreen,
            showCrosshair: interactive && !panStateRef.current && !midPanRef.current.active && !spacePanRef.current.down && !dyn.marquee,
            showPickbox: !commandState?.activeCommand || commandState.activeCommand === "SELECT",
            dynamicInput: dyn.dynamicInput,
          });
        }
      }
    },
    [
      makeViewTf,
      forceCanvas2D,
      darkMode,
      transparentBg,
      scene,
      spatialIndex,
      hudSpatialIndex,
      hudEntities,
      entityById,
      boundEntities,
      gridOn,
      selectedSet,
      conditionsById,
      showBindings,
      grips,
      osnapOn,
      interactive,
      commandState?.activeCommand,
    ]
  );

  const scheduleDraw = useCallback(
    (overrideTf = null) => {
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = 0;
        drawNow(overrideTf);
      });
    },
    [drawNow]
  );

  useEffect(() => () => { if (rafRef.current) cancelAnimationFrame(rafRef.current); }, []);

  // Re-upload WebGL geometry only when entities/blocks/frame change
  useEffect(() => {
    const glr = glRendererRef.current;
    if (glr && glr.isSupported()) {
      glr.setScene(scene, darkMode);
    }
    scheduleDraw();
  }, [scene?.entities, scene?.blocks, scene?.frame, scene?.viewport, usingWebGL]); // eslint-disable-line react-hooks/exhaustive-deps

  // Fast O(1) layer visibility/color update without rebuilding VBOs
  useEffect(() => {
    const glr = glRendererRef.current;
    if (glr && glr.isSupported() && scene?.layers) {
      glr.updateLayers(scene.layers);
    }
    scheduleDraw();
  }, [scene?.layers, darkMode, gridOn, tf, viewSize, selectedIds, commandState, showBindings, osnapOn, scheduleDraw]);

  // Snap computation shared by CAD mode & Takeoff mode
  const computeSnapAt = useCallback(
    (sx, sy, opts = {}) => {
      const rawWorld = toWorld(sx, sy);
      const pxW = pxPerWorld();
      const tolWorld = (opts.tolPx ?? 12) / Math.max(1e-6, pxW);
      const prevPt = opts.prevPt ?? (commandState?.points?.length ? commandState.points[commandState.points.length - 1] : null);
      const useOsnap = opts.osnapOn ?? osnapOn;
      const useModes = opts.osnapModes ?? osnapModes;
      const useOrtho = opts.orthoOn ?? orthoOn;
      const usePolar = opts.polarOn ?? polarOn;
      const useGrid = opts.snapOn ?? snapOn;

      let osnap = null;
      if (useOsnap && scene) {
        osnap = findOsnap(spatialIndex, entities, blocks, layerMap, rawWorld, tolWorld, useModes, prevPt);
      }

      let effective = osnap ? osnap.pt : rawWorld;
      let trackingRay = null;
      let activeRay = null;

      if (prevPt) {
        const op = applyOrthoPolar(prevPt, effective, { ortho: useOrtho, polar: usePolar, polarStepDeg: 45 });
        if (!osnap && op.locked) {
          effective = op.pt;
        }
        if (op.locked && op.guideRay) {
          trackingRay = { ...op.guideRay, ortho: op.mode === "ortho" };
        }
        const dx = effective[0] - prevPt[0], dy = effective[1] - prevPt[1];
        const len = Math.hypot(dx, dy);
        if (len > 1e-12) activeRay = [dx / len, dy / len];
      }

      if (!osnap && !trackingRay && useGrid) {
        effective = applyGridSnap(effective, scene?.grid?.spacing || 100);
      }

      return { rawWorld, worldPt: effective, osnap, trackingRay, activeRay };
    },
    [toWorld, pxPerWorld, commandState?.points, osnapOn, osnapModes, orthoOn, polarOn, snapOn, scene, spatialIndex, entities, blocks, layerMap]
  );

  // Imperative bridge for TakeoffCanvas.jsx (used in Takeoff mode AND 60fps zoom/pan)
  useImperativeHandle(
    ref,
    () => ({
      renderFrame: (overrideTf) => scheduleDraw(overrideTf),
      isUsingWebGL: () => usingWebGL,
      focus: () => hostRef.current?.focus(),
      worldToClient: (wx, wy) => {
        const rect = hostRef.current?.getBoundingClientRect();
        const [sx, sy] = toScreen(wx, wy);
        return rect ? [rect.left + sx, rect.top + sy] : [sx, sy];
      },
      clientToWorld: (clientX, clientY) => {
        const rect = hostRef.current?.getBoundingClientRect();
        const sx = rect ? clientX - rect.left : clientX;
        const sy = rect ? clientY - rect.top : clientY;
        return toWorld(sx, sy);
      },
      snapAtClient: (clientX, clientY, opts = {}) => {
        const rect = hostRef.current?.getBoundingClientRect();
        const sx = rect ? clientX - rect.left : clientX;
        const sy = rect ? clientY - rect.top : clientY;
        const snap = computeSnapAt(sx, sy, opts);
        const frame = scene?.frame || { minX: 0, minY: 0, maxX: 1, maxY: 1 };
        const normPt = worldToNorm(snap.worldPt[0], snap.worldPt[1], frame);
        hudDynRef.current.osnap = snap.osnap;
        hudDynRef.current.trackingRay = snap.trackingRay;
        hudDynRef.current.cursorScreen = [sx, sy];
        hudDynRef.current.cursorWorld = snap.worldPt;
        scheduleDraw();
        return { ...snap, normPt };
      },
      pickEntityAtClient: (clientX, clientY, tolPx = 10) => {
        const rect = hostRef.current?.getBoundingClientRect();
        const sx = rect ? clientX - rect.left : clientX;
        const sy = rect ? clientY - rect.top : clientY;
        const wpt = toWorld(sx, sy);
        const tol = tolPx / Math.max(1e-6, pxPerWorld());
        const entity = spatialIndex.hitTest(wpt[0], wpt[1], tol, layerMap, blocks);
        return entity ? { entity, worldPt: wpt } : null;
      },
      pickRoomAtClient: (clientX, clientY, opts = {}) => {
        const rect = hostRef.current?.getBoundingClientRect();
        const sx = rect ? clientX - rect.left : clientX;
        const sy = rect ? clientY - rect.top : clientY;
        const wpt = toWorld(sx, sy);
        const room = findEnclosedRoom(entities, wpt, { layerMap, blocks, gapTol: opts.gapTol ?? 0 });
        return { room, worldPt: wpt };
      },
      previewRoomAtClient: (clientX, clientY, opts = {}) => {
        const rect = hostRef.current?.getBoundingClientRect();
        const sx = rect ? clientX - rect.left : clientX;
        const sy = rect ? clientY - rect.top : clientY;
        const wpt = toWorld(sx, sy);
        const room = findEnclosedRoom(entities, wpt, { layerMap, blocks, gapTol: opts.gapTol ?? 0 });
        hudDynRef.current.previewRoom = room;
        scheduleDraw();
        return { room, worldPt: wpt };
      },
      clearHudOverlays: () => {
        hudDynRef.current.osnap = null;
        hudDynRef.current.trackingRay = null;
        hudDynRef.current.previewRoom = null;
        scheduleDraw();
      },
    }),
    [scheduleDraw, usingWebGL, toScreen, toWorld, computeSnapAt, scene?.frame, pxPerWorld, spatialIndex, layerMap, blocks, entities]
  );

  // Build command context for getCommandPreview
  const buildCmdContext = useCallback(
    () => ({
      entities,
      blocks,
      layerMap,
      spatialIndex,
      activeLayer: currentLayer,
      units: scene?.units,
      unitsCode: scene?.units?.code || "mm",
    }),
    [entities, blocks, layerMap, spatialIndex, currentLayer, scene?.units]
  );

  // Pointer Move in CAD Draft mode
  const handlePointerMove = (e) => {
    if (!interactive) return;
    const rect = hostRef.current?.getBoundingClientRect();
    if (!rect) return;
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;

    // Standalone pan
    if (panStateRef.current) {
      e.stopPropagation();
      const ps = panStateRef.current;
      const next = { ...ps.startTf, x: ps.startTf.x + (e.clientX - ps.cx), y: ps.startTf.y + (e.clientY - ps.cy) };
      onTransformChange?.(next);
      scheduleDraw(next);
      return;
    }

    const dyn = hudDynRef.current;
    dyn.cursorScreen = [sx, sy];

    // Marquee selection drag
    if (marqueeStartRef.current) {
      e.stopPropagation();
      const ms = marqueeStartRef.current;
      if (Math.hypot(sx - ms.sx, sy - ms.sy) > 4 || ms.active) {
        ms.active = true;
        dyn.marquee = {
          x1: ms.sx,
          y1: ms.sy,
          x2: sx,
          y2: sy,
          mode: sx >= ms.sx ? "window" : "crossing",
        };
        dyn.osnap = null;
        dyn.commandPreview = null;
        scheduleDraw();
      }
      return;
    }

    const activeCmd = commandState?.activeCommand || "SELECT";
    const isIdleSelect = activeCmd === "SELECT" && !dyn.dragGrip;
    const snap = computeSnapAt(sx, sy, {
      prevPt: dyn.dragGrip ? [dyn.dragGrip.grip.x, dyn.dragGrip.grip.y] : undefined,
      osnapOn: isIdleSelect ? false : osnapOn,
    });
    dyn.cursorWorld = snap.worldPt;
    dyn.osnap = isIdleSelect ? null : snap.osnap;
    dyn.trackingRay = isIdleSelect ? null : snap.trackingRay;
    dyn.activeRay = snap.activeRay;
    onCursorMove?.({ worldPt: snap.worldPt, screenPt: [sx, sy], osnap: dyn.osnap, activeRay: snap.activeRay });

    // Active Grip Dragging
    if (dyn.dragGrip) {
      e.stopPropagation();
      if (!dyn.dragGrip.moved && Math.hypot(e.clientX - dyn.dragGrip.startX, e.clientY - dyn.dragGrip.startY) > 3) {
        dyn.dragGrip.moved = true;
      }
      if (!dyn.dragGrip.moved) {
        return;
      }
      const updated = applyGripDrag(dyn.dragGrip.entity, dyn.dragGrip.grip.idx, snap.worldPt);
      dyn.commandPreview = {
        entities: [updated],
        rubberBand: [[dyn.dragGrip.grip.x, dyn.dragGrip.grip.y], snap.worldPt],
      };
      const dist = Math.hypot(snap.worldPt[0] - dyn.dragGrip.grip.x, snap.worldPt[1] - dyn.dragGrip.grip.y);
      dyn.dynamicInput = formatCadLength(dist, scene?.units?.code || "mm");
      scheduleDraw();
      return;
    }

    // Idle hover: grips + entity hit (no OSNAP marker over idle grips)
    if (activeCmd === "SELECT") {
      let hotIdx = -1;
      for (let i = 0; i < grips.length; i++) {
        const [gx, gy] = toScreen(grips[i].x, grips[i].y);
        if (Math.hypot(gx - sx, gy - sy) <= 9) {
          hotIdx = i;
          break;
        }
      }
      dyn.hotGripIndex = hotIdx;
      const tolWorld = 8 / Math.max(1e-6, pxPerWorld());
      const hit = hotIdx >= 0 ? null : spatialIndex.hitTest(snap.rawWorld[0], snap.rawWorld[1], tolWorld, layerMap, blocks);
      dyn.hoveredId = hit?.id || null;
      dyn.osnap = null;
      dyn.trackingRay = null;
      dyn.commandPreview = null;
      dyn.dynamicInput = "";
      dyn.previewRoom = null;
      scheduleDraw();
      return;
    }

    // Active command preview
    const preview = getCommandPreview(commandState, snap.worldPt, buildCmdContext());
    dyn.commandPreview = {
      entities: preview.entities || [],
      guides: preview.guides || [],
      points: commandState?.points || [],
    };
    if (preview.crossingBox) {
      const [s1x, s1y] = toScreen(preview.crossingBox.minX, preview.crossingBox.maxY);
      const [s2x, s2y] = toScreen(preview.crossingBox.maxX, preview.crossingBox.minY);
      dyn.marquee = { x1: s1x, y1: s1y, x2: s2x, y2: s2y, mode: "crossing" };
    } else {
      dyn.marquee = null;
    }

    if (preview.readout) {
      const lenStr = formatCadLength(preview.readout.dist, scene?.units?.code || "mm");
      dyn.dynamicInput = `${lenStr}  ∠ ${preview.readout.angleDeg.toFixed(1)}°`;
    } else {
      dyn.dynamicInput = "";
    }

    // ROOM hover boundary preview (throttled)
    if (activeCmd === "ROOM") {
      if (roomHoverTimerRef.current) clearTimeout(roomHoverTimerRef.current);
      roomHoverTimerRef.current = setTimeout(() => {
        const rm = findEnclosedRoom(entities, snap.worldPt, { layerMap, blocks, gapTol: 0 });
        hudDynRef.current.previewRoom = rm;
        scheduleDraw();
      }, 40);
    } else {
      dyn.previewRoom = null;
    }

    scheduleDraw();
  };

  const handlePointerDown = (e) => {
    if (!interactive) return;
    hostRef.current?.focus({ preventScroll: true });

    // Middle-mouse or Space+drag pans: update cursor cleanly and delegate pan when embedded in TakeoffCanvas
    if (e.button === 1 || (e.button === 0 && spacePanRef.current.down)) {
      e.preventDefault();
      if (e.button === 0) spacePanRef.current.dragged = true;
      midPanRef.current = { active: true, button: e.button, startX: e.clientX, startY: e.clientY, moved: false };
      syncCursorAttr();
      scheduleDraw();
      if (standalonePanZoom) {
        e.stopPropagation();
        panStateRef.current = { cx: e.clientX, cy: e.clientY, startTf: getActiveTf() };
        syncCursorAttr();
        try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* ignore */ }
      }
      return;
    }

    if (e.button !== 0) return;
    e.preventDefault();
    if (typeof window !== "undefined") window.getSelection?.()?.removeAllRanges?.();
    e.stopPropagation();

    const rect = hostRef.current?.getBoundingClientRect();
    if (!rect) return;
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const activeCmd = commandState?.activeCommand || "SELECT";
    const dyn = hudDynRef.current;

    if (activeCmd === "SELECT") {
      // Check if clicking on a grip handle
      if (!readOnly && dyn.hotGripIndex >= 0 && grips[dyn.hotGripIndex]) {
        const g = grips[dyn.hotGripIndex];
        dyn.dragGrip = { entity: g.entity, grip: g, startX: e.clientX, startY: e.clientY, moved: false };
        try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* ignore */ }
        return;
      }
      // Start potential marquee or click selection
      marqueeStartRef.current = { sx, sy, active: false, shift: e.shiftKey };
      try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* ignore */ }
      return;
    }

    // Active command point placement
    if (readOnly && !["DIST", "AREA", "SELECT"].includes(activeCmd)) return;
    const snap = computeSnapAt(sx, sy);
    const tolWorld = 10 / Math.max(1e-6, pxPerWorld());
    const hitEntity = spatialIndex.hitTest(snap.rawWorld[0], snap.rawWorld[1], tolWorld, layerMap, blocks);
    onCommandPoint?.(snap.worldPt, { hitEntity, osnap: snap.osnap, activeRay: snap.activeRay });
  };

  const handlePointerUp = (e) => {
    if (!interactive) return;
    if (panStateRef.current) {
      e.stopPropagation();
      const wasMiddle = e.button === 1 && !midPanRef.current.moved;
      panStateRef.current = null;
      midPanRef.current.active = false;
      syncCursorAttr();
      try { e.currentTarget.releasePointerCapture(e.pointerId); } catch { /* ignore */ }
      if (wasMiddle) {
        const now = performance.now();
        if (now - midClickRef.current.lastUpAt < 350) {
          midClickRef.current.lastUpAt = 0;
          onZoomExtents?.();
        } else {
          midClickRef.current.lastUpAt = now;
        }
      }
      scheduleDraw();
      return;
    }
    if (e.button !== 0) return;

    const dyn = hudDynRef.current;

    if (dyn.dragGrip) {
      e.stopPropagation();
      const dg = dyn.dragGrip;
      const moved = dg.moved || Math.hypot(e.clientX - dg.startX, e.clientY - dg.startY) > 3;
      dyn.dragGrip = null;
      dyn.commandPreview = null;
      dyn.dynamicInput = "";
      try { e.currentTarget.releasePointerCapture(e.pointerId); } catch { /* ignore */ }
      if (moved) {
        const rect = hostRef.current?.getBoundingClientRect();
        const sx = rect ? e.clientX - rect.left : 0;
        const sy = rect ? e.clientY - rect.top : 0;
        const snap = computeSnapAt(sx, sy, { prevPt: [dg.grip.x, dg.grip.y] });
        const dist = Math.hypot(snap.worldPt[0] - dg.grip.x, snap.worldPt[1] - dg.grip.y);
        if (dist > 1e-6) {
          const updated = applyGripDrag(dg.entity, dg.grip.idx, snap.worldPt);
          if (JSON.stringify(updated) !== JSON.stringify(dg.entity)) {
            onCommitPatch?.({ update: [updated], label: `Grip edit ${updated.type}` });
          }
        }
      }
      scheduleDraw();
      return;
    }

    if (marqueeStartRef.current) {
      e.stopPropagation();
      const ms = marqueeStartRef.current;
      marqueeStartRef.current = null;
      try { e.currentTarget.releasePointerCapture(e.pointerId); } catch { /* ignore */ }

      const rect = hostRef.current?.getBoundingClientRect();
      const sx = rect ? e.clientX - rect.left : ms.sx;
      const sy = rect ? e.clientY - rect.top : ms.sy;

      if (ms.active && dyn.marquee) {
        const w1 = toWorld(ms.sx, ms.sy);
        const w2 = toWorld(sx, sy);
        const hits = spatialIndex.selectMarquee(
          { minX: w1[0], minY: w1[1], maxX: w2[0], maxY: w2[1] },
          dyn.marquee.mode,
          layerMap,
          blocks
        );
        dyn.marquee = null;
        const hitIds = hits.map((h) => h.id).filter(Boolean);
        if (ms.shift) {
          const next = new Set(selectedIds || []);
          for (const id of hitIds) next.add(id);
          onSelectIds?.([...next]);
        } else {
          onSelectIds?.(hitIds);
        }
        scheduleDraw();
        return;
      }

      // Single click selection
      const rawWorld = toWorld(sx, sy);
      const tolWorld = 10 / Math.max(1e-6, pxPerWorld());
      const hit = spatialIndex.hitTest(rawWorld[0], rawWorld[1], tolWorld, layerMap, blocks);
      if (hit?.id) {
        if (ms.shift) {
          const next = new Set(selectedIds || []);
          if (next.has(hit.id)) next.delete(hit.id);
          else next.add(hit.id);
          onSelectIds?.([...next]);
        } else {
          onSelectIds?.([hit.id]);
        }
      } else if (!ms.shift) {
        onSelectIds?.([]);
      }
      scheduleDraw();
    }
  };

  const handleDoubleClick = (e) => {
    if (!interactive) return;
    if (e.button === 1) {
      e.preventDefault();
      e.stopPropagation();
      onZoomExtents?.();
      return;
    }
    e.stopPropagation();
    const rect = hostRef.current?.getBoundingClientRect();
    if (!rect) return;
    const rawWorld = toWorld(e.clientX - rect.left, e.clientY - rect.top);
    const tolWorld = 10 / Math.max(1e-6, pxPerWorld());
    const hit = spatialIndex.hitTest(rawWorld[0], rawWorld[1], tolWorld, layerMap, blocks);
    if (hit) onDoubleClickEntity?.(hit);
  };

  const handleContextMenu = (e) => {
    if (!interactive) return;
    const activeCmd = commandState?.activeCommand || "SELECT";
    if (activeCmd !== "SELECT") {
      e.preventDefault();
      e.stopPropagation();
      onCommandText?.(""); // Right-click finishes/advances active AutoCAD command
    }
  };

  const handleWheel = (e) => {
    if (!standalonePanZoom || !interactive) return;
    e.preventDefault();
    const rect = hostRef.current?.getBoundingClientRect();
    if (!rect) return;
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const cur = getActiveTf();
    const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
    const nextScale = clamp(cur.scale * factor, 0.02, 400);
    const k = nextScale / cur.scale;
    const next = {
      scale: nextScale,
      x: sx - (sx - cur.x) * k,
      y: sy - (sy - cur.y) * k,
    };
    onTransformChange?.(next);
    scheduleDraw(next);
  };

  // Track global middle/space pan completion even when TakeoffCanvas container captures pointer
  useEffect(() => {
    if (!interactive) return undefined;
    const onWinMove = (e) => {
      if (!midPanRef.current.active) return;
      if (Math.hypot(e.clientX - midPanRef.current.startX, e.clientY - midPanRef.current.startY) > 4) {
        midPanRef.current.moved = true;
        if (midPanRef.current.button === 0 && spacePanRef.current.down) spacePanRef.current.dragged = true;
      }
    };
    const onWinUp = (e) => {
      if (!midPanRef.current.active) return;
      const { button, moved } = midPanRef.current;
      midPanRef.current.active = false;
      syncCursorAttr();
      scheduleDraw();
      if (!standalonePanZoom && button === 1 && !moved) {
        const now = performance.now();
        if (now - midClickRef.current.lastUpAt < 350) {
          midClickRef.current.lastUpAt = 0;
          onZoomExtents?.();
        } else {
          midClickRef.current.lastUpAt = now;
        }
      }
    };
    window.addEventListener("pointermove", onWinMove);
    window.addEventListener("pointerup", onWinUp);
    window.addEventListener("pointercancel", onWinUp);
    return () => {
      window.removeEventListener("pointermove", onWinMove);
      window.removeEventListener("pointerup", onWinUp);
      window.removeEventListener("pointercancel", onWinUp);
    };
  }, [interactive, standalonePanZoom, syncCursorAttr, scheduleDraw, onZoomExtents]);

  // Keyboard shortcuts when CAD Draft mode is active
  useEffect(() => {
    if (!interactive) return undefined;
    const onKeyDown = (e) => {
      if (e.key === "F3") { e.preventDefault(); onToggleOsnap?.(); return; }
      if (e.key === "F7") { e.preventDefault(); onToggleGrid?.(); return; }
      if (e.key === "F8") { e.preventDefault(); onToggleOrtho?.(); return; }
      if (e.key === "F9") { e.preventDefault(); onToggleSnap?.(); return; }
      if (e.key === "F10") { e.preventDefault(); onTogglePolar?.(); return; }

      if (e.target?.matches?.("input, textarea, select, [contenteditable='true']")) return;

      if (e.code === "Space") {
        e.preventDefault();
        if (!e.repeat && !spacePanRef.current.down) {
          spacePanRef.current = { down: true, downAt: Date.now(), dragged: false };
          syncCursorAttr();
          scheduleDraw();
        }
        return;
      }

      if (e.key === "Escape") {
        e.preventDefault();
        if (commandState?.activeCommand && commandState.activeCommand !== "SELECT") {
          onCommandText?.("ESC");
        } else if (selectedIds?.length) {
          onSelectIds?.([]);
        }
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) onRedo?.();
        else onUndo?.();
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "y") {
        e.preventDefault();
        onRedo?.();
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "a") {
        e.preventDefault();
        onSelectIds?.(entities.map((ent) => ent.id).filter(Boolean));
        return;
      }
      if (e.key === "Delete" || e.key === "Backspace") {
        if (!readOnly && selectedIds?.length && (!commandState?.activeCommand || commandState.activeCommand === "SELECT")) {
          e.preventDefault();
          onCommandText?.("ERASE");
        }
        return;
      }
      if (e.key === "Enter") {
        e.preventDefault();
        onCommandText?.("");
        return;
      }
      if (!e.metaKey && !e.ctrlKey && !e.altKey && e.key === "0" && (!commandState?.activeCommand || commandState.activeCommand === "SELECT")) {
        if (onZoomExtents) {
          e.preventDefault();
          onZoomExtents();
        }
        return;
      }
      if (!e.metaKey && !e.ctrlKey && !e.altKey && e.key.length === 1 && /[a-z0-9@.]/i.test(e.key)) {
        onFocusCommandInput?.(e.key);
      }
    };
    const onKeyUp = (e) => {
      if (e.code === "Space" && spacePanRef.current.down) {
        const shortTap = !spacePanRef.current.dragged && Date.now() - spacePanRef.current.downAt < 280;
        spacePanRef.current = { down: false, downAt: 0, dragged: false };
        syncCursorAttr();
        scheduleDraw();
        if (shortTap && !e.target?.matches?.("input, textarea, select, [contenteditable='true']")) {
          e.preventDefault();
          onCommandText?.("");
        }
      }
    };
    const onBlur = () => {
      if (spacePanRef.current.down || midPanRef.current.active) {
        spacePanRef.current = { down: false, downAt: 0, dragged: false };
        midPanRef.current.active = false;
        syncCursorAttr();
        scheduleDraw();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
    };
  }, [
    interactive,
    commandState?.activeCommand,
    selectedIds,
    entities,
    readOnly,
    syncCursorAttr,
    scheduleDraw,
    onCommandText,
    onSelectIds,
    onUndo,
    onRedo,
    onToggleGrid,
    onToggleSnap,
    onToggleOrtho,
    onTogglePolar,
    onToggleOsnap,
    onFocusCommandInput,
    onZoomExtents,
  ]);

  const cursorMode = getCursorMode();

  return (
    <div
      ref={hostRef}
      tabIndex={interactive ? 0 : -1}
      className="cad-viewport"
      data-cad-theme={darkMode ? "dark" : "light"}
      data-passive={!interactive || undefined}
      data-transparent-bg={transparentBg || undefined}
      data-cursor={cursorMode}
      data-renderer={usingWebGL ? "webgl2" : "canvas2d"}
      onPointerMove={handlePointerMove}
      onPointerDown={handlePointerDown}
      onPointerUp={handlePointerUp}
      onPointerCancel={handlePointerUp}
      onDoubleClick={handleDoubleClick}
      onContextMenu={handleContextMenu}
      onWheel={handleWheel}
      onPointerLeave={() => {
        hudDynRef.current.cursorScreen = null;
        hudDynRef.current.osnap = null;
        scheduleDraw();
      }}
    >
      <canvas ref={baseCanvasRef} className="cad-canvas-base" aria-hidden="true" />
      <canvas ref={hudCanvasRef} className="cad-canvas-hud" aria-hidden="true" />
    </div>
  );
});

export default CadViewport;
