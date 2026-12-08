// React hook encapsulating 2D MEP Canvas state, undo/redo, drawing tools, node dragging & API sync.
import { useCallback, useEffect, useRef, useState } from "react";
import { mepActionBridge, mepApi } from "./mepApi.js";
import {
  addMepGridLine,
  addMepRiser,
  addMepRoom,
  addMepRunSegment,
  deleteMepSelection,
  duplicateFloorToTarget,
  placeMepElement,
  probeHeatmapAt,
  snapOrthoPoint,
} from "./mepGeometry.js";

export function useMepCanvas({ projectId, active, sheetKey, openSheets }) {
  const [mechx, setMechx] = useState(null);
  const [rev, setRev] = useState(null);
  const [solve, setSolve] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const [tool, setTool] = useState("select"); // select | run | riser | component | room | grid
  const [service, setService] = useState("coldWater");
  const [component, setComponent] = useState("pump");
  const [fixture, setFixture] = useState("");
  const [ortho, setOrtho] = useState(true);
  const [heatmapOn, setHeatmapOn] = useState(false);
  const [riserTargetFloor, setRiserTargetFloor] = useState(1);
  const [selection, setSelection] = useState(null); // { type: "node"|"edge"|"room"|"grid", id }
  const [hiddenServices, setHiddenServices] = useState(() => new Set());
  const [draft, setDraft] = useState(null);
  const [probe, setProbe] = useState(null);
  const [straightenPreview, setStraightenPreview] = useState(null);

  const [undoStack, setUndoStack] = useState([]);
  const [redoStack, setRedoStack] = useState([]);
  const mechxRef = useRef(null);
  const revRef = useRef(null);
  const dragNodeRef = useRef(null);
  const savePromiseRef = useRef(null);
  mechxRef.current = mechx;
  revRef.current = rev;

  const saveMechx = useCallback(
    async (nextMechx) => {
      if (!projectId || !nextMechx) return;
      const p = (async () => {
        try {
          const res = await mepApi.putModel(projectId, {
            expected_rev: revRef.current,
            project_name: nextMechx.project?.name,
            building: {
              floors: nextMechx.project?.floors,
              ground_index: nextMechx.project?.ground_index,
              calibrations: nextMechx.project?.calibrations,
              sheetFloors: nextMechx.sheetFloors,
            },
            settings: nextMechx.settings,
            network: nextMechx.network,
            rooms: nextMechx.rooms,
            grids: nextMechx.gridLines || nextMechx.grid_lines || [],
            electrical: nextMechx.electrical,
          });
          setRev(res.rev);
          revRef.current = res.rev;
        } catch (e) {
          setError(e.message);
        }
      })();
      savePromiseRef.current = p;
      await p;
    },
    [projectId],
  );

  const mutateMechx = useCallback(
    (nextMechx, { pushUndo = true, persist = true, rev: nextRev = null } = {}) => {
      const prev = mechxRef.current;
      if (pushUndo && prev) {
        setUndoStack((s) => [...s.slice(-29), prev]);
        setRedoStack([]);
      }
      setMechx(nextMechx);
      mechxRef.current = nextMechx;
      if (nextRev != null) {
        setRev(nextRev);
        revRef.current = nextRev;
      }
      if (persist) saveMechx(nextMechx);
    },
    [saveMechx],
  );

  const loadAndSolve = useCallback(
    async (runSolve = true) => {
      if (!projectId) return;
      setBusy(true);
      setError("");
      try {
        const m = await mepApi.getModel(projectId);
        setMechx(m.model);
        setRev(m.rev);
        mechxRef.current = m.model;
        revRef.current = m.rev;
        if (runSolve) {
          const s = await mepApi.solve(projectId);
          setSolve(s);
        }
      } catch (e) {
        setError(e.message);
      } finally {
        setBusy(false);
      }
    },
    [projectId],
  );

  useEffect(() => {
    if (active && !mechx) loadAndSolve(true);
  }, [active, mechx, loadAndSolve]);

  const undo = useCallback(() => {
    if (!undoStack.length) return;
    const prev = undoStack[undoStack.length - 1];
    const cur = mechxRef.current;
    setUndoStack((s) => s.slice(0, -1));
    if (cur) setRedoStack((s) => [...s, cur]);
    setMechx(prev);
    mechxRef.current = prev;
    setStraightenPreview(null);
    saveMechx(prev);
  }, [undoStack, saveMechx]);

  const redo = useCallback(() => {
    if (!redoStack.length) return;
    const next = redoStack[redoStack.length - 1];
    const cur = mechxRef.current;
    setRedoStack((s) => s.slice(0, -1));
    if (cur) setUndoStack((s) => [...s, cur]);
    setMechx(next);
    mechxRef.current = next;
    setStraightenPreview(null);
    saveMechx(next);
  }, [redoStack, saveMechx]);

  const solveNow = useCallback(async () => {
    if (!projectId) return;
    setBusy(true);
    setError("");
    try {
      if (savePromiseRef.current) await savePromiseRef.current;
      const s = await mepApi.solve(projectId);
      setSolve(s);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }, [projectId]);

  const seedFromTakeoff = useCallback(async () => {
    if (!projectId) return;
    setBusy(true);
    setError("");
    try {
      await mepApi.seedFromTakeoff(projectId, { expected_rev: revRef.current });
      await loadAndSolve(true);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }, [projectId, loadAndSolve]);

  const previewStraighten = useCallback(async () => {
    if (!projectId) return;
    setBusy(true);
    setError("");
    try {
      if (savePromiseRef.current) await savePromiseRef.current;
      const res = await mepApi.straightenRuns(projectId, {
        sheet_id: sheetKey || undefined,
        allow_45: true,
        preview: true,
      });
      setStraightenPreview(res);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }, [projectId, sheetKey]);

  const applyStraighten = useCallback(async () => {
    if (!projectId || !straightenPreview) return;
    if (!straightenPreview.added_elbows) {
      setStraightenPreview(null);
      return;
    }
    const prev = mechxRef.current;
    setBusy(true);
    setError("");
    try {
      if (savePromiseRef.current) await savePromiseRef.current;
      const res = await mepApi.straightenRuns(projectId, {
        sheet_id: sheetKey || undefined,
        allow_45: true,
        preview: false,
        expected_rev: revRef.current,
      });
      if (res.applied && res.model) {
        if (prev) {
          setUndoStack((s) => [...s.slice(-29), prev]);
          setRedoStack([]);
        }
        setMechx(res.model);
        mechxRef.current = res.model;
        setRev(res.rev);
        revRef.current = res.rev;
      }
      setStraightenPreview(null);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }, [projectId, sheetKey, straightenPreview]);

  const cancelStraighten = useCallback(() => {
    setStraightenPreview(null);
  }, []);

  useEffect(() => {
    if (!active) {
      mepActionBridge.publish({
        straightenPreview: null,
        previewStraighten: null,
        applyStraighten: null,
        cancelStraighten: null,
      });
      return;
    }
    mepActionBridge.publish({
      straightenPreview,
      previewStraighten,
      applyStraighten,
      cancelStraighten,
    });
  }, [active, straightenPreview, previewStraighten, applyStraighten, cancelStraighten]);

  useEffect(() => () => {
    mepActionBridge.publish({
      straightenPreview: null,
      previewStraighten: null,
      applyStraighten: null,
      cancelStraighten: null,
    });
  }, []);

  const deleteSelection = useCallback(() => {
    if (!mechxRef.current || !selection) return;
    mutateMechx(deleteMepSelection(mechxRef.current, selection));
    setSelection(null);
  }, [selection, mutateMechx]);

  const duplicateFloor = useCallback(
    (fromFloor, toFloor) => {
      if (!mechxRef.current) return;
      const sf = mechxRef.current.sheetFloors || {};
      const targetSheet = (mechxRef.current.sheets || []).find((s) => Number(sf[s.id] ?? 0) === Number(toFloor))?.id || sheetKey;
      mutateMechx(duplicateFloorToTarget(mechxRef.current, fromFloor, toFloor, targetSheet));
    },
    [mutateMechx, sheetKey],
  );

  const toggleService = useCallback((svcId) => {
    setHiddenServices((prev) => {
      const next = new Set(prev);
      if (next.has(svcId)) next.delete(svcId);
      else next.add(svcId);
      return next;
    });
  }, []);

  const floorOfSheet = useCallback(
    (sid) => Number(mechxRef.current?.sheetFloors?.[sid] ?? 0),
    [],
  );

  const handleSheetClick = useCallback(
    (panelKey, x, y, scale) => {
      const cur = mechxRef.current;
      if (!cur || !panelKey) return;
      const fl = floorOfSheet(panelKey);
      const snapPx = 14 / Math.max(0.2, scale || 1);

      if (tool === "select") {
        setSelection(null);
        return;
      }

      if (tool === "run") {
        if (!draft || draft.kind !== "run" || draft.sheetId !== panelKey) {
          const step = addMepRunSegment(cur, { sheetId: panelKey, floor: fl, fromNodeId: null, x, y, service, snapPx });
          if (step.mechx !== cur) mutateMechx(step.mechx);
          setDraft({ sheetId: panelKey, kind: "run", fromNodeId: step.nodeId, fromPt: step.point, cursorPt: step.point, service });
        } else {
          const pt = snapOrthoPoint(draft.fromPt, { x, y }, ortho);
          const step = addMepRunSegment(cur, {
            sheetId: panelKey,
            floor: fl,
            fromNodeId: draft.fromNodeId,
            x: pt.x,
            y: pt.y,
            service,
            snapPx,
          });
          mutateMechx(step.mechx);
          setDraft({ sheetId: panelKey, kind: "run", fromNodeId: step.nodeId, fromPt: step.point, cursorPt: step.point, service });
        }
        return;
      }

      if (tool === "riser") {
        const res = addMepRiser(cur, {
          sheetId: panelKey,
          fromFloor: fl,
          toFloor: riserTargetFloor,
          x,
          y,
          service,
          snapPx,
        });
        mutateMechx(res.mechx);
        if (res.nodeIds?.[0]) setSelection({ type: "node", id: res.nodeIds[0] });
        return;
      }

      if (tool === "component") {
        const res = placeMepElement(cur, {
          sheetId: panelKey,
          floor: fl,
          x,
          y,
          component: component || undefined,
          fixture: fixture || undefined,
          snapPx,
        });
        mutateMechx(res.mechx);
        setSelection({ type: "node", id: res.nodeId });
        return;
      }

      if (tool === "room") {
        if (!draft || draft.kind !== "room" || draft.sheetId !== panelKey) {
          setDraft({ sheetId: panelKey, kind: "room", fromPt: { x, y }, cursorPt: { x, y } });
        } else {
          if (Math.hypot(x - draft.fromPt.x, y - draft.fromPt.y) > 8) {
            const res = addMepRoom(cur, {
              sheetId: panelKey,
              floor: fl,
              ax: draft.fromPt.x,
              ay: draft.fromPt.y,
              bx: x,
              by: y,
            });
            mutateMechx(res.mechx);
            setSelection({ type: "room", id: res.roomId });
          }
          setDraft(null);
        }
        return;
      }

      if (tool === "grid") {
        if (!draft || draft.kind !== "grid" || draft.sheetId !== panelKey) {
          setDraft({ sheetId: panelKey, kind: "grid", fromPt: { x, y }, cursorPt: { x, y } });
        } else {
          if (Math.hypot(x - draft.fromPt.x, y - draft.fromPt.y) > 4) {
            const res = addMepGridLine(cur, {
              sheetId: panelKey,
              x1: draft.fromPt.x,
              y1: draft.fromPt.y,
              x2: x,
              y2: y,
            });
            mutateMechx(res.mechx);
            setSelection({ type: "grid", id: res.gridId });
          }
          setDraft(null);
        }
      }
    },
    [tool, draft, ortho, service, riserTargetFloor, component, fixture, floorOfSheet, mutateMechx],
  );

  const handleSheetMove = useCallback(
    (panelKey, x, y) => {
      if (dragNodeRef.current) {
        const { id, origMechx } = dragNodeRef.current;
        const cur = mechxRef.current;
        if (cur) {
          const next = {
            ...cur,
            network: {
              ...(cur.network || {}),
              nodes: (cur.network?.nodes || []).map((n) => (n.id === id ? { ...n, x, y } : n)),
            },
          };
          setMechx(next);
          mechxRef.current = next;
        }
        void origMechx;
        return;
      }
      if (draft && draft.sheetId === panelKey) {
        const pt = draft.kind === "run" ? snapOrthoPoint(draft.fromPt, { x, y }, ortho) : { x, y };
        setDraft((d) => (d ? { ...d, cursorPt: pt } : null));
      }
      if (heatmapOn && solve?.pressure_heatmap?.grids) {
        const g = solve.pressure_heatmap.grids.find((gr) => gr.sheet_id === panelKey);
        setProbe(g ? probeHeatmapAt(g, x, y) : null);
      } else if (probe) {
        setProbe(null);
      }
    },
    [draft, ortho, heatmapOn, solve, probe],
  );

  const startDragNode = useCallback((node) => {
    if (!mechxRef.current) return;
    dragNodeRef.current = { id: node.id, origMechx: mechxRef.current };
  }, []);

  const endDragNode = useCallback(() => {
    if (!dragNodeRef.current) return;
    const { origMechx } = dragNodeRef.current;
    dragNodeRef.current = null;
    if (mechxRef.current && mechxRef.current !== origMechx) {
      setUndoStack((s) => [...s.slice(-29), origMechx]);
      setRedoStack([]);
      saveMechx(mechxRef.current);
    }
  }, [saveMechx]);

  const finishDraft = useCallback(() => setDraft(null), []);

  const handleKeyDown = useCallback(
    (e) => {
      if (!active) return false;
      const tag = e.target?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.target?.isContentEditable) return false;
      const lower = e.key.toLowerCase();
      if ((e.metaKey || e.ctrlKey) && lower === "z") {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
        return true;
      }
      if (straightenPreview) {
        if (e.key === "Enter") {
          e.preventDefault();
          applyStraighten();
          return true;
        }
        if (e.key === "Escape") {
          e.preventDefault();
          cancelStraighten();
          return true;
        }
      }
      if (lower === "o") {
        e.preventDefault();
        setOrtho((v) => !v);
        return true;
      }
      if (lower === "r") {
        e.preventDefault();
        setDraft(null);
        setTool("riser");
        return true;
      }
      if (lower === "a") {
        e.preventDefault();
        setDraft(null);
        setTool("grid");
        return true;
      }
      if (e.key === "Escape" || e.key === "Enter") {
        if (draft) {
          e.preventDefault();
          setDraft(null);
          return true;
        }
      }
      if ((e.key === "Delete" || e.key === "Backspace") && selection) {
        e.preventDefault();
        deleteSelection();
        return true;
      }
      return false;
    },
    [active, draft, selection, straightenPreview, undo, redo, deleteSelection, applyStraighten, cancelStraighten],
  );

  // Handle ?sheet=...&node=...&edge=... focus on mount
  const deepFocusedRef = useRef(false);
  useEffect(() => {
    if (!active || !mechx || deepFocusedRef.current || typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const s = params.get("sheet");
    const nid = params.get("node");
    const eid = params.get("edge");
    if (s && openSheets && s !== sheetKey) {
      openSheets([s]);
    }
    if (nid) setSelection({ type: "node", id: nid });
    else if (eid) setSelection({ type: "edge", id: eid });
    deepFocusedRef.current = true;
  }, [active, mechx, sheetKey, openSheets]);

  return {
    mechx,
    rev,
    solve,
    busy,
    error,
    tool,
    setTool: (t) => { setDraft(null); setTool(t); },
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
    selection,
    setSelection,
    hiddenServices,
    toggleService,
    draft,
    probe,
    straightenPreview,
    previewStraighten,
    applyStraighten,
    cancelStraighten,
    canUndo: undoStack.length > 0,
    canRedo: redoStack.length > 0,
    undo,
    redo,
    mutateMechx,
    solveNow,
    seedFromTakeoff,
    deleteSelection,
    duplicateFloor,
    handleSheetClick,
    handleSheetMove,
    startDragNode,
    endDragNode,
    finishDraft,
    handleKeyDown,
    reload: () => loadAndSolve(true),
  };
}
