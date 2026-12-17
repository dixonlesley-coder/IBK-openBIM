import { useMemo, useState } from "react";
import { Icon } from "../../brand/icons.jsx";
import { tx } from "../../i18n/index.js";
import { aciToHex } from "../../lib/cad/coords.js";

const QUICK_ACI = [7, 1, 2, 3, 4, 5, 6, 8, 9, 30, 40, 92, 130, 150, 170, 210];
const LINETYPES = ["CONTINUOUS", "DASHED", "CENTER", "HIDDEN", "PHANTOM", "DOT"];
const LINEWEIGHTS = [0.09, 0.13, 0.18, 0.25, 0.35, 0.5, 0.7, 1.0];

function SnowflakeIcon({ size = 14 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" aria-hidden="true">
      <path d="M12 2v20M4.93 6.5l14.14 11M19.07 6.5L4.93 17.5" />
      <path d="M9.5 4.5L12 7l2.5-2.5M9.5 19.5L12 17l2.5 2.5M4.5 9.5L7 12l-2.5 2.5M19.5 9.5L17 12l2.5 2.5" />
    </svg>
  );
}

function IsolateIcon({ size = 14 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="7" strokeDasharray="3 2.5" />
      <circle cx="12" cy="12" r="2.6" fill="currentColor" stroke="none" />
    </svg>
  );
}

function resolveSwatchHex(layer, darkMode) {
  if (layer?.color && typeof layer.color === "string" && /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(layer.color.trim())) {
    return layer.color.trim();
  }
  return aciToHex(layer?.aci ?? 7, darkMode);
}

/**
 * CAD Layer Manager panel (floating or docked).
 * @param {object} props
 * @param {Array<object>} props.layers
 * @param {Array<object>} [props.entities]
 * @param {string} [props.currentLayer]
 * @param {Array<object>} [props.conditions]
 * @param {boolean} [props.darkMode]
 * @param {boolean} [props.docked]
 * @param {boolean} [props.readOnly]
 * @param {(layerName: string) => void} [props.onSetCurrentLayer]
 * @param {(layerName: string, patch: object) => void} [props.onUpdateLayer]
 * @param {(updates: Array<{ name: string, patch: object }>) => void} [props.onBatchUpdateLayers]
 * @param {(layer: object) => void} [props.onAddLayer]
 * @param {(oldName: string, newName: string) => void} [props.onRenameLayer]
 * @param {(layerName: string) => void} [props.onDeleteLayer]
 * @param {() => void} [props.onLockBaseLayers]
 * @param {(layerName: string) => void} [props.onIsolateLayer]
 * @param {() => void} [props.onUnisolateLayers]
 * @param {(layerName: string, conditionId: string) => void} [props.onBindLayerToCondition]
 * @param {() => void} [props.onClose]
 */
export default function CadLayerManager({
  layers = [],
  entities = [],
  currentLayer = "0",
  conditions = [],
  darkMode = true,
  docked = false,
  readOnly = false,
  onSetCurrentLayer,
  onUpdateLayer,
  onBatchUpdateLayers,
  onAddLayer,
  onRenameLayer,
  onDeleteLayer,
  onLockBaseLayers,
  onIsolateLayer,
  onUnisolateLayers,
  onBindLayerToCondition,
  onClose,
}) {
  const [query, setQuery] = useState("");
  const [newName, setNewName] = useState("");
  const [adding, setAdding] = useState(false);
  const [editingName, setEditingName] = useState(null);
  const [draftRename, setDraftRename] = useState("");
  const [swatchOpen, setSwatchOpen] = useState(null);
  const [bindOpen, setBindOpen] = useState(null);
  const [isolatedSnapshot, setIsolatedSnapshot] = useState(null);

  const entityCounts = useMemo(() => {
    const counts = new Map();
    for (const ent of entities) {
      const name = ent?.layer || "0";
      counts.set(name, (counts.get(name) || 0) + 1);
    }
    return counts;
  }, [entities]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return layers;
    return layers.filter((l) => String(l?.name || "").toLowerCase().includes(q));
  }, [layers, query]);

  const hasBaseUnlocked = useMemo(
    () => layers.some((l) => l?.is_base && !l?.locked),
    [layers]
  );

  const applyBatch = (updates) => {
    if (!updates.length) return;
    if (onBatchUpdateLayers) {
      onBatchUpdateLayers(updates);
      return;
    }
    for (const u of updates) onUpdateLayer?.(u.name, u.patch);
  };

  const handleLockBase = () => {
    if (readOnly) return;
    if (onLockBaseLayers) {
      onLockBaseLayers();
      return;
    }
    const updates = layers
      .filter((l) => l?.is_base && !l.locked)
      .map((l) => ({ name: l.name, patch: { locked: true } }));
    applyBatch(updates);
  };

  const handleIsolate = (name) => {
    if (isolatedSnapshot?.target === name) {
      if (onUnisolateLayers) {
        onUnisolateLayers();
      } else {
        const updates = Object.entries(isolatedSnapshot.prev).map(([lname, wasOn]) => ({
          name: lname,
          patch: { on: wasOn },
        }));
        applyBatch(updates);
      }
      setIsolatedSnapshot(null);
      return;
    }
    if (onIsolateLayer) {
      setIsolatedSnapshot({ target: name, prev: {} });
      onIsolateLayer(name);
      onSetCurrentLayer?.(name);
      return;
    }
    const prev = {};
    const updates = [];
    for (const l of layers) {
      prev[l.name] = l.on !== false;
      const wantOn = l.name === name;
      if ((l.on !== false) !== wantOn) updates.push({ name: l.name, patch: { on: wantOn } });
    }
    applyBatch(updates);
    setIsolatedSnapshot({ target: name, prev });
    onSetCurrentLayer?.(name);
  };

  const handleUnisolate = () => {
    if (onUnisolateLayers) {
      onUnisolateLayers();
    } else if (isolatedSnapshot?.prev && Object.keys(isolatedSnapshot.prev).length) {
      const updates = Object.entries(isolatedSnapshot.prev).map(([lname, wasOn]) => ({
        name: lname,
        patch: { on: wasOn },
      }));
      applyBatch(updates);
    } else {
      const updates = layers
        .filter((l) => l.on === false || l.frozen)
        .map((l) => ({ name: l.name, patch: { on: true, frozen: false } }));
      applyBatch(updates);
    }
    setIsolatedSnapshot(null);
  };

  const submitAddLayer = (e) => {
    e.preventDefault();
    const trimmed = newName.trim();
    if (!trimmed || readOnly) return;
    if (layers.some((l) => String(l.name).toLowerCase() === trimmed.toLowerCase())) return;
    onAddLayer?.({
      name: trimmed,
      aci: 7,
      color: null,
      linetype: "CONTINUOUS",
      lineweight_mm: 0.25,
      on: true,
      frozen: false,
      locked: false,
      is_base: false,
    });
    setNewName("");
    setAdding(false);
  };

  const commitRename = (oldName) => {
    const next = draftRename.trim();
    setEditingName(null);
    if (!next || next === oldName || oldName === "0" || readOnly) return;
    if (layers.some((l) => l.name === next)) return;
    onRenameLayer?.(oldName, next);
  };

  return (
    <aside
      className={`cad-panel${docked ? " is-docked" : ""}`}
      data-cad-theme={darkMode ? "dark" : "light"}
      aria-label={tx("CAD Layer Manager")}
    >
      <div className="cad-panel-head">
        <Icon name="layers" size={15} />
        <strong>{tx("Layers")} ({layers.length})</strong>
        {!readOnly && (
          <button type="button" className="cad-icon-btn" title={tx("New layer")} aria-label={tx("New layer")} onClick={() => setAdding((v) => !v)}>
            <Icon name="plus" size={14} />
          </button>
        )}
        {onClose && (
          <button type="button" className="cad-icon-btn" title={tx("Close layers")} aria-label={tx("Close layers")} onClick={onClose}>
            <Icon name="close" size={14} />
          </button>
        )}
      </div>

      <div className="cad-panel-toolbar">
        <input
          type="search"
          className="cad-input"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={tx("Filter layers…")}
          aria-label={tx("Filter layers")}
          style={{ flex: "1 1 140px" }}
        />
        {!readOnly && (
          <button
            type="button"
            className="cad-btn"
            disabled={!hasBaseUnlocked}
            onClick={handleLockBase}
            title={tx("Lock every imported base layer so drafting edits never alter original plan linework")}
          >
            <Icon name="lock" size={12} />
            <span>{tx("Lock Base Layers")}</span>
          </button>
        )}
        {(isolatedSnapshot || layers.some((l) => l.on === false)) && !readOnly && (
          <button type="button" className="cad-btn" onClick={handleUnisolate} title={tx("Show all layers")}>
            <Icon name="eye" size={12} />
            <span>{tx("Unisolate")}</span>
          </button>
        )}
      </div>

      {adding && !readOnly && (
        <form className="cad-panel-toolbar" onSubmit={submitAddLayer}>
          <input
            type="text"
            className="cad-input is-mono"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            placeholder={tx("Layer name (e.g. A-WALL-NEW)")}
            autoFocus
            style={{ flex: 1 }}
          />
          <button type="submit" className="cad-btn is-primary">{tx("Add")}</button>
          <button type="button" className="cad-btn" onClick={() => { setAdding(false); setNewName(""); }}>{tx("Cancel")}</button>
        </form>
      )}

      <div className="cad-panel-body">
        {filtered.length === 0 && (
          <div style={{ padding: "14px 12px", fontSize: 12, color: "var(--cad-ink-muted)" }}>
            {tx("No matching layers.")}
          </div>
        )}
        {filtered.map((layer) => {
          const isCurrent = layer.name === currentLayer;
          const isOn = layer.on !== false;
          const isFrozen = !!layer.frozen;
          const isLocked = !!layer.locked;
          const count = entityCounts.get(layer.name) ?? layer.entity_count ?? 0;
          const hex = resolveSwatchHex(layer, darkMode);
          const isIsolated = isolatedSnapshot?.target === layer.name;

          return (
            <div key={layer.name} className="cad-layer-row" data-current={isCurrent || undefined}>
              <div className="cad-layer-row-top">
                <input
                  type="radio"
                  name="cad-current-layer"
                  checked={isCurrent}
                  disabled={readOnly || isFrozen}
                  title={tx("Set {{name}} as current drafting layer", { name: layer.name })}
                  aria-label={tx("Current layer {{name}}", { name: layer.name })}
                  onChange={() => onSetCurrentLayer?.(layer.name)}
                />

                <button
                  type="button"
                  className="cad-swatch"
                  style={{ "--swatch": hex }}
                  disabled={readOnly}
                  title={tx("Layer color")}
                  aria-label={tx("Change color for {{name}}", { name: layer.name })}
                  onClick={() => setSwatchOpen((cur) => (cur === layer.name ? null : layer.name))}
                />

                {editingName === layer.name ? (
                  <input
                    type="text"
                    className="cad-input is-mono"
                    value={draftRename}
                    autoFocus
                    onChange={(e) => setDraftRename(e.target.value)}
                    onBlur={() => commitRename(layer.name)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") commitRename(layer.name);
                      if (e.key === "Escape") setEditingName(null);
                    }}
                    style={{ height: 22, flex: 1 }}
                  />
                ) : (
                  <span
                    className="cad-layer-name"
                    title={`${layer.name}${layer.is_base ? " · " + tx("Base layer") : ""}`}
                    onDoubleClick={() => {
                      if (!readOnly && layer.name !== "0") {
                        setEditingName(layer.name);
                        setDraftRename(layer.name);
                      }
                    }}
                  >
                    {layer.name}
                  </span>
                )}

                <span className="cad-count-badge" title={tx("Entities on layer")}>{count}</span>

                <button
                  type="button"
                  className="cad-icon-btn"
                  aria-pressed={!isOn}
                  disabled={readOnly}
                  title={isOn ? tx("Turn layer off") : tx("Turn layer on")}
                  aria-label={tx("Toggle visibility for {{name}}", { name: layer.name })}
                  onClick={() => onUpdateLayer?.(layer.name, { on: !isOn })}
                >
                  <Icon name={isOn ? "eye" : "eyeOff"} size={13} />
                </button>

                <button
                  type="button"
                  className="cad-icon-btn"
                  aria-pressed={isFrozen}
                  disabled={readOnly || isCurrent}
                  title={isCurrent ? tx("Cannot freeze current layer") : isFrozen ? tx("Thaw layer") : tx("Freeze layer")}
                  aria-label={tx("Freeze {{name}}", { name: layer.name })}
                  onClick={() => onUpdateLayer?.(layer.name, { frozen: !isFrozen })}
                >
                  <SnowflakeIcon size={13} />
                </button>

                <button
                  type="button"
                  className="cad-icon-btn"
                  aria-pressed={isLocked}
                  disabled={readOnly}
                  title={isLocked ? tx("Unlock layer") : tx("Lock layer")}
                  aria-label={tx("Lock {{name}}", { name: layer.name })}
                  onClick={() => onUpdateLayer?.(layer.name, { locked: !isLocked })}
                >
                  <Icon name={isLocked ? "lock" : "unlock"} size={13} />
                </button>
              </div>

              <div className="cad-layer-row-meta">
                <select
                  className="cad-input"
                  disabled={readOnly}
                  value={String(layer.linetype || "CONTINUOUS").toUpperCase()}
                  aria-label={tx("Linetype for {{name}}", { name: layer.name })}
                  onChange={(e) => onUpdateLayer?.(layer.name, { linetype: e.target.value })}
                  style={{ height: 22, fontSize: 10.5, padding: "0 4px", flex: "1 1 82px", minWidth: 74 }}
                >
                  {LINETYPES.map((lt) => <option key={lt} value={lt}>{lt}</option>)}
                </select>

                <select
                  className="cad-input is-mono"
                  disabled={readOnly}
                  value={String(layer.lineweight_mm ?? 0.25)}
                  aria-label={tx("Lineweight for {{name}}", { name: layer.name })}
                  onChange={(e) => onUpdateLayer?.(layer.name, { lineweight_mm: Number(e.target.value) })}
                  style={{ height: 22, fontSize: 10.5, padding: "0 4px", width: 58, flex: "0 0 58px" }}
                >
                  {LINEWEIGHTS.map((lw) => <option key={lw} value={String(lw)}>{lw}mm</option>)}
                </select>

                <button
                  type="button"
                  className="cad-icon-btn"
                  aria-pressed={isIsolated}
                  disabled={readOnly}
                  title={isIsolated ? tx("Unisolate layer") : tx("Isolate this layer")}
                  aria-label={tx("Isolate {{name}}", { name: layer.name })}
                  onClick={() => handleIsolate(layer.name)}
                >
                  <IsolateIcon size={13} />
                </button>

                {conditions.length > 0 && !readOnly && (
                  <button
                    type="button"
                    className="cad-btn"
                    style={{ height: 22, fontSize: 10.5, padding: "0 6px" }}
                    title={tx("Bind all geometry on this layer to an estimating condition")}
                    onClick={() => setBindOpen((cur) => (cur === layer.name ? null : layer.name))}
                  >
                    {tx("Bind →")}
                  </button>
                )}

                {layer.name !== "0" && !readOnly && (
                  <button
                    type="button"
                    className="cad-icon-btn"
                    title={tx("Rename layer")}
                    aria-label={tx("Rename {{name}}", { name: layer.name })}
                    onClick={() => { setEditingName(layer.name); setDraftRename(layer.name); }}
                  >
                    <Icon name="edit" size={12} />
                  </button>
                )}

                {layer.name !== "0" && !isCurrent && !readOnly && (
                  <button
                    type="button"
                    className="cad-icon-btn"
                    disabled={count > 0}
                    title={count > 0 ? tx("Move or erase entities on this layer before deleting") : tx("Delete layer")}
                    aria-label={tx("Delete {{name}}", { name: layer.name })}
                    onClick={() => onDeleteLayer?.(layer.name)}
                  >
                    <Icon name="trash" size={12} />
                  </button>
                )}
              </div>

              {swatchOpen === layer.name && !readOnly && (
                <div className="cad-swatch-palette" role="group" aria-label={tx("Layer color palette")}>
                  {QUICK_ACI.map((aci) => (
                    <button
                      key={aci}
                      type="button"
                      className="cad-swatch"
                      style={{ "--swatch": aciToHex(aci, darkMode) }}
                      title={`ACI ${aci}`}
                      onClick={() => {
                        onUpdateLayer?.(layer.name, { aci, color: null });
                        setSwatchOpen(null);
                      }}
                    />
                  ))}
                  <label style={{ gridColumn: "span 8", display: "flex", alignItems: "center", gap: 8, marginTop: 4, fontSize: 11 }}>
                    <span>{tx("Custom hex")}</span>
                    <input
                      type="color"
                      value={hex}
                      onChange={(e) => onUpdateLayer?.(layer.name, { color: e.target.value.toUpperCase() })}
                      style={{ width: 28, height: 22, padding: 0, border: 0, cursor: "pointer" }}
                    />
                  </label>
                </div>
              )}

              {bindOpen === layer.name && conditions.length > 0 && !readOnly && (
                <div className="cad-swatch-palette" style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  <div style={{ fontSize: 10.5, color: "var(--cad-ink-muted)" }}>
                    {tx("Bind {{count}} entities on {{name}} → Condition", { count, name: layer.name })}
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                    {conditions.map((c) => (
                      <button
                        key={c.id}
                        type="button"
                        className="cad-btn"
                        style={{ height: 24, fontSize: 11 }}
                        onClick={() => {
                          onBindLayerToCondition?.(layer.name, c.id);
                          setBindOpen(null);
                        }}
                      >
                        <span className="cad-swatch" style={{ "--swatch": c.color || "#38bdf8", width: 10, height: 10 }} />
                        <span>{c.finish_tag || c.name}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </aside>
  );
}
