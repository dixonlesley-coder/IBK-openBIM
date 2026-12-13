// Unified undo/redo history stack for Mep3DAuthoringView covering BOTH:
//   - MEP network/building edits ({ kind: "mep", before, after })
//   - 3D BIM element edits ({ kind: "bim_patch", elemId, beforeElement, afterElement })
//   - 3D BIM element deletes ({ kind: "bim_delete", elemId, deletedElement, deletedIndex })
// Pure, zero-DOM module testable directly under Node.

export const DEFAULT_HISTORY_LIMIT = 50;

function cloneVal(v) {
  if (v === null || v === undefined || typeof v !== "object") return v;
  if (typeof structuredClone === "function") return structuredClone(v);
  return JSON.parse(JSON.stringify(v));
}

export function createHistoryState(maxDepth = DEFAULT_HISTORY_LIMIT) {
  return {
    past: [],
    future: [],
    maxDepth: Math.max(1, Number(maxDepth) || DEFAULT_HISTORY_LIMIT),
  };
}

export function historyCountsOf(state) {
  return {
    past: Array.isArray(state?.past) ? state.past.length : 0,
    future: Array.isArray(state?.future) ? state.future.length : 0,
  };
}

function pushEntry(state, entry) {
  state.past.push(entry);
  const limit = state.maxDepth || DEFAULT_HISTORY_LIMIT;
  while (state.past.length > limit) state.past.shift();
  state.future = [];
  return historyCountsOf(state);
}

export function pushMepHistory(state, beforeMechx, afterMechx) {
  return pushEntry(state, {
    kind: "mep",
    before: cloneVal(beforeMechx),
    after: cloneVal(afterMechx),
  });
}

export function pushBimPatchHistory(state, { elemId, beforeElement, afterElement }) {
  if (!elemId || !beforeElement || !afterElement) return historyCountsOf(state);
  return pushEntry(state, {
    kind: "bim_patch",
    elemId: String(elemId),
    beforeElement: cloneVal(beforeElement),
    afterElement: cloneVal(afterElement),
  });
}

export function pushBimDeleteHistory(state, { elemId, deletedElement, deletedIndex = null }) {
  if (!elemId || !deletedElement) return historyCountsOf(state);
  return pushEntry(state, {
    kind: "bim_delete",
    elemId: String(elemId),
    deletedElement: cloneVal(deletedElement),
    deletedIndex: Number.isInteger(deletedIndex) && deletedIndex >= 0 ? deletedIndex : null,
  });
}

/** Pop the most recent action from past -> future. Returns { entry, counts } or null if empty. */
export function stepUndo(state) {
  if (!state?.past?.length) return null;
  const entry = state.past.pop();
  state.future.push(entry);
  return { entry, counts: historyCountsOf(state) };
}

/** Pop the most recent undone action from future -> past. Returns { entry, counts } or null if empty. */
export function stepRedo(state) {
  if (!state?.future?.length) return null;
  const entry = state.future.pop();
  state.past.push(entry);
  return { entry, counts: historyCountsOf(state) };
}

/**
 * Return a new elements array with `element` restored (replaced in-place if its id exists,
 * else re-inserted at `deletedIndex` or appended).
 */
export function applyBimElementRestore(elements, element, deletedIndex = null) {
  const list = Array.isArray(elements) ? elements.map(cloneVal) : [];
  if (!element || typeof element !== "object" || !element.id) return list;
  const restored = cloneVal(element);
  const existingIdx = list.findIndex((e) => e?.id === restored.id);
  if (existingIdx >= 0) {
    list[existingIdx] = restored;
    return list;
  }
  if (Number.isInteger(deletedIndex) && deletedIndex >= 0 && deletedIndex <= list.length) {
    list.splice(deletedIndex, 0, restored);
    return list;
  }
  list.push(restored);
  return list;
}

/** Return a new elements array with `elemId` removed. */
export function applyBimElementRemove(elements, elemId) {
  if (!Array.isArray(elements)) return [];
  return elements.filter((e) => e?.id !== elemId).map(cloneVal);
}

/** Build a PATCH /api/projects/{id}/bim/elements/{elemId} body from a full BIM element snapshot. */
export function elementToPatchPayload(element) {
  if (!element || typeof element !== "object") return {};
  const copy = cloneVal(element);
  delete copy.id;
  return copy;
}
