// Pure CAD undo/redo stack and atomic PATCH payload builder/inverter.
// Zero DOM, React, or Vite-only dependencies.

const clone = (v) => (v == null ? v : structuredClone(v));

/**
 * Strip empty/no-op fields so PATCH payloads sent over the wire stay minimal.
 */
export function compactCadPatch(patch = {}) {
  const out = {};
  if (patch.base_rev != null) out.base_rev = patch.base_rev;
  if (Array.isArray(patch.add) && patch.add.length) out.add = clone(patch.add);
  if (Array.isArray(patch.update) && patch.update.length) out.update = clone(patch.update);
  if (Array.isArray(patch.delete) && patch.delete.length) {
    out.delete = patch.delete.map((d) => (typeof d === "string" ? d : d?.id)).filter(Boolean);
  }
  if (Array.isArray(patch.layer_ops) && patch.layer_ops.length) out.layer_ops = clone(patch.layer_ops);
  if (patch.blocks_upsert && Object.keys(patch.blocks_upsert).length) out.blocks_upsert = clone(patch.blocks_upsert);
  if (patch.units != null) out.units = clone(patch.units);
  if (patch.grid != null) out.grid = clone(patch.grid);
  return out;
}

/**
 * Compute the exact inverse PATCH for `forwardPatch` given `beforeScene`.
 */
export function invertCadPatch(beforeScene = {}, forwardPatch = {}) {
  const ents = beforeScene.entities || [];
  const byId = new Map(ents.map((e, idx) => [e.id, { e, idx }]));
  const inv = {};

  if (Array.isArray(forwardPatch.add) && forwardPatch.add.length) {
    inv.delete = forwardPatch.add.map((e) => e.id).filter(Boolean);
  }

  if (Array.isArray(forwardPatch.delete) && forwardPatch.delete.length) {
    const restored = [];
    for (const item of forwardPatch.delete) {
      const id = typeof item === "string" ? item : item?.id;
      const found = id ? byId.get(id) : null;
      if (found) restored.push(clone(found.e));
    }
    if (restored.length) inv.add = restored;
  }

  if (Array.isArray(forwardPatch.update) && forwardPatch.update.length) {
    const prevUpdates = [];
    for (const u of forwardPatch.update) {
      const found = u?.id ? byId.get(u.id) : null;
      if (found) prevUpdates.push(clone(found.e));
    }
    if (prevUpdates.length) inv.update = prevUpdates;
  }

  if (Array.isArray(forwardPatch.layer_ops) && forwardPatch.layer_ops.length) {
    const layers = beforeScene.layers || [];
    const layerByName = new Map(layers.map((l) => [l.name, l]));
    const invOps = [];
    // Invert in reverse order so sequential layer ops unwind cleanly
    for (let i = forwardPatch.layer_ops.length - 1; i >= 0; i--) {
      const op = forwardPatch.layer_ops[i];
      if (!op || !op.name) continue;
      if (op.op === "rename" && op.newName) {
        invOps.push({ op: "rename", name: op.newName, newName: op.name });
      } else if (op.op === "delete") {
        const old = layerByName.get(op.name);
        if (old) invOps.push({ op: "upsert", name: op.name, layer: clone(old) });
      } else {
        const old = layerByName.get(op.name);
        if (old) invOps.push({ op: "upsert", name: op.name, layer: clone(old) });
        else invOps.push({ op: "delete", name: op.name });
      }
    }
    if (invOps.length) inv.layer_ops = invOps;
  }

  if (forwardPatch.blocks_upsert && Object.keys(forwardPatch.blocks_upsert).length) {
    const prevBlocks = beforeScene.blocks || {};
    const invBlocks = {};
    for (const name of Object.keys(forwardPatch.blocks_upsert)) {
      invBlocks[name] = name in prevBlocks ? clone(prevBlocks[name]) : null;
    }
    inv.blocks_upsert = invBlocks;
  }

  if (forwardPatch.units != null) {
    inv.units = clone(beforeScene.units ?? null);
  }

  if (forwardPatch.grid != null) {
    inv.grid = clone(beforeScene.grid ?? null);
  }

  return compactCadPatch(inv);
}

/**
 * Purely apply an atomic PATCH payload to a `cad_scene_v1` object, returning a new scene.
 */
export function applyCadPatch(scene = {}, patch = {}, opts = {}) {
  const next = {
    ...scene,
    entities: Array.isArray(scene.entities) ? [...scene.entities] : [],
    layers: Array.isArray(scene.layers) ? [...scene.layers] : [],
    blocks: scene.blocks ? { ...scene.blocks } : {},
  };

  // Deletes
  if (Array.isArray(patch.delete) && patch.delete.length) {
    const delSet = new Set(patch.delete.map((d) => (typeof d === "string" ? d : d?.id)).filter(Boolean));
    next.entities = next.entities.filter((e) => !delSet.has(e.id));
  }

  // Updates
  if (Array.isArray(patch.update) && patch.update.length) {
    const updMap = new Map(patch.update.filter((u) => u?.id).map((u) => [u.id, u]));
    next.entities = next.entities.map((e) => {
      const u = updMap.get(e.id);
      if (!u) return e;
      return u.type ? clone(u) : { ...e, ...clone(u) };
    });
  }

  // Adds (skip duplicate IDs safely by replacing if already present)
  if (Array.isArray(patch.add) && patch.add.length) {
    const existing = new Map(next.entities.map((e, i) => [e.id, i]));
    for (const item of patch.add) {
      if (!item) continue;
      const cloned = clone(item);
      if (cloned.id && existing.has(cloned.id)) {
        next.entities[existing.get(cloned.id)] = cloned;
      } else {
        if (cloned.id) existing.set(cloned.id, next.entities.length);
        next.entities.push(cloned);
      }
    }
  }

  // Layer ops
  if (Array.isArray(patch.layer_ops) && patch.layer_ops.length) {
    const layers = next.layers.map((l) => ({ ...l }));
    for (const op of patch.layer_ops) {
      if (!op || !op.name) continue;
      const idx = layers.findIndex((l) => l.name === op.name);
      if (op.op === "delete") {
        if (idx >= 0) layers.splice(idx, 1);
      } else if (op.op === "rename" && op.newName) {
        if (idx >= 0) layers[idx] = { ...layers[idx], name: op.newName };
        next.entities = next.entities.map((e) => (e.layer === op.name ? { ...e, layer: op.newName } : e));
      } else if (op.op === "upsert" || op.op === "add" || op.op === "update" || op.op === "set") {
        const payload = op.layer || op.patch || (() => {
          const { op: _o, name: _n, ...rest } = op;
          return rest;
        })();
        if (idx >= 0) {
          layers[idx] = op.op === "upsert" && op.layer ? clone(op.layer) : { ...layers[idx], ...clone(payload), name: op.name };
        } else {
          layers.push({
            aci: 7,
            color: null,
            linetype: "CONTINUOUS",
            lineweight_mm: 0.25,
            on: true,
            frozen: false,
            locked: false,
            is_base: false,
            ...clone(payload),
            name: op.name,
          });
        }
      }
    }
    next.layers = layers;
  }

  // Blocks upsert/delete
  if (patch.blocks_upsert && typeof patch.blocks_upsert === "object") {
    for (const [bName, bDef] of Object.entries(patch.blocks_upsert)) {
      if (bDef === null) delete next.blocks[bName];
      else next.blocks[bName] = clone(bDef);
    }
  }

  // Units & Grid
  if (patch.units != null) {
    next.units = patch.units.code && patch.units.meters_per_unit
      ? clone(patch.units)
      : { ...(next.units || {}), ...clone(patch.units) };
  }
  if (patch.grid != null) {
    next.grid = { ...(next.grid || {}), ...clone(patch.grid) };
  }

  if (opts.bumpRev && typeof next.rev === "number") {
    next.rev += 1;
  }
  return next;
}

/**
 * Coalesce a sequence of CAD patches into a single atomic PATCH payload (for batched saves).
 */
export function mergeCadPatches(patches = []) {
  const added = new Map();
  const updated = new Map();
  const deleted = new Set();
  const layerOps = [];
  const blocksUpsert = {};
  let units = null;
  let grid = null;
  let base_rev = null;

  for (const p of patches) {
    if (!p) continue;
    if (base_rev == null && p.base_rev != null) base_rev = p.base_rev;
    for (const item of p.add || []) {
      if (!item?.id) continue;
      deleted.delete(item.id);
      added.set(item.id, clone(item));
    }
    for (const item of p.update || []) {
      if (!item?.id) continue;
      if (added.has(item.id)) {
        const cur = added.get(item.id);
        added.set(item.id, item.type ? clone(item) : { ...cur, ...clone(item) });
      } else {
        const cur = updated.get(item.id);
        updated.set(item.id, cur && !item.type ? { ...cur, ...clone(item) } : clone(item));
      }
    }
    for (const d of p.delete || []) {
      const id = typeof d === "string" ? d : d?.id;
      if (!id) continue;
      if (added.has(id)) {
        added.delete(id);
      } else {
        updated.delete(id);
        deleted.add(id);
      }
    }
    if (Array.isArray(p.layer_ops)) layerOps.push(...clone(p.layer_ops));
    if (p.blocks_upsert) Object.assign(blocksUpsert, clone(p.blocks_upsert));
    if (p.units != null) units = units ? { ...units, ...clone(p.units) } : clone(p.units);
    if (p.grid != null) grid = grid ? { ...grid, ...clone(p.grid) } : clone(p.grid);
  }

  return compactCadPatch({
    ...(base_rev != null ? { base_rev } : {}),
    add: [...added.values()],
    update: [...updated.values()],
    delete: [...deleted],
    layer_ops: layerOps,
    blocks_upsert: blocksUpsert,
    ...(units != null ? { units } : {}),
    ...(grid != null ? { grid } : {}),
  });
}

export class CadHistory {
  constructor(opts = {}) {
    this.cap = Math.max(1, Number(opts.cap) || 200);
    this.undoStack = [];
    this.redoStack = [];
  }

  canUndo() {
    return this.undoStack.length > 0;
  }

  canRedo() {
    return this.redoStack.length > 0;
  }

  peekUndo() {
    return this.undoStack.length ? this.undoStack[this.undoStack.length - 1] : null;
  }

  peekRedo() {
    return this.redoStack.length ? this.redoStack[this.redoStack.length - 1] : null;
  }

  clear() {
    this.undoStack = [];
    this.redoStack = [];
  }

  /**
   * Record a forward PATCH against `beforeScene`, build its exact inverse, and return `{ scene, entry }`.
   */
  record(beforeScene, rawPatch, label = "CAD Edit") {
    const forward = compactCadPatch(rawPatch);
    const inverse = invertCadPatch(beforeScene, forward);
    const nextScene = applyCadPatch(beforeScene, forward);
    const entry = {
      label,
      forward,
      inverse,
      ts: Date.now(),
    };
    this.undoStack.push(entry);
    if (this.undoStack.length > this.cap) {
      this.undoStack = this.undoStack.slice(this.undoStack.length - this.cap);
    }
    this.redoStack = [];
    return { scene: nextScene, entry };
  }

  pushEntry(entry) {
    if (!entry) return;
    this.undoStack.push(entry);
    if (this.undoStack.length > this.cap) {
      this.undoStack = this.undoStack.slice(this.undoStack.length - this.cap);
    }
    this.redoStack = [];
  }

  undo(currentScene) {
    if (!this.undoStack.length) return null;
    const entry = this.undoStack.pop();
    this.redoStack.push(entry);
    const scene = applyCadPatch(currentScene, entry.inverse);
    return { scene, patch: clone(entry.inverse), label: entry.label };
  }

  redo(currentScene) {
    if (!this.redoStack.length) return null;
    const entry = this.redoStack.pop();
    this.undoStack.push(entry);
    const scene = applyCadPatch(currentScene, entry.forward);
    return { scene, patch: clone(entry.forward), label: entry.label };
  }

  summary() {
    return {
      canUndo: this.canUndo(),
      canRedo: this.canRedo(),
      undoLabel: this.peekUndo()?.label ?? null,
      redoLabel: this.peekRedo()?.label ?? null,
      undoCount: this.undoStack.length,
      redoCount: this.redoStack.length,
    };
  }
}
