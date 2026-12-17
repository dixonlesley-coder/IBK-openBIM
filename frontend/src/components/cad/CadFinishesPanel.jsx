import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { Icon } from "../../brand/icons.jsx";
import { tx } from "../../i18n/index.js";

export const FINISH_CATEGORIES = [
  { id: "floor_ceramic", label: "Floor Ceramic", surface: "floor", unit: "m2", defaultThickness: 40, defaultWaste: 10, defaultColor: "#d9cfc1" },
  { id: "floor_stone", label: "Floor Stone", surface: "floor", unit: "m2", defaultThickness: 45, defaultWaste: 10, defaultColor: "#cbd5e1" },
  { id: "floor_wood_vinyl", label: "Wood / Vinyl", surface: "floor", unit: "m2", defaultThickness: 12, defaultWaste: 8, defaultColor: "#b5895a" },
  { id: "floor_epoxy", label: "Epoxy Floor", surface: "floor", unit: "m2", defaultThickness: 5, defaultWaste: 5, defaultColor: "#94a3b8" },
  { id: "wall_ceramic", label: "Wall Ceramic", surface: "wall", unit: "m2", defaultThickness: 25, defaultWaste: 10, defaultColor: "#e2d6c3" },
  { id: "wall_paint", label: "Paint", surface: "wall", unit: "m2", defaultThickness: 1, defaultWaste: 5, defaultColor: "#dbeafe" },
  { id: "wall_panel", label: "Wall Panel", surface: "wall", unit: "m2", defaultThickness: 18, defaultWaste: 10, defaultColor: "#b07d4f" },
  { id: "ceiling", label: "Ceiling", surface: "ceiling", unit: "m2", defaultThickness: 12, defaultWaste: 8, defaultColor: "#f1f5f9" },
  { id: "skirting", label: "Skirting", surface: "skirting", unit: "m", defaultThickness: 15, defaultWaste: 8, defaultColor: "#64748b" },
  { id: "waterproofing", label: "Waterproofing", surface: "waterproofing", unit: "m2", defaultThickness: 3, defaultWaste: 10, defaultColor: "#0ea5e9" },
];

const CAT_BY_ID = Object.fromEntries(FINISH_CATEGORIES.map((c) => [c.id, c]));

function categoryMeta(catId) {
  return CAT_BY_ID[catId] || FINISH_CATEGORIES[0];
}

function fmtNum(v, dec = 2) {
  const n = Number(v);
  if (!Number.isFinite(n)) return "0";
  const r = Number(n.toFixed(dec));
  return String(Object.is(r, -0) ? 0 : r);
}

function fmtDraft(v, dec = 3) {
  const n = Number(v);
  if (!Number.isFinite(n)) return "";
  const r = Number(n.toFixed(dec));
  return String(Object.is(r, -0) ? 0 : r);
}

function FinishesIcon({ size = 15 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="square" strokeLinejoin="miter" aria-hidden="true">
      <rect x="4" y="4" width="16" height="16" />
      <line x1="4" y1="12" x2="20" y2="12" />
      <line x1="12" y1="4" x2="12" y2="12" />
      <line x1="9" y1="12" x2="9" y2="20" />
      <line x1="15" y1="12" x2="15" y2="20" />
    </svg>
  );
}

function BufferedNumInput({ value, onCommit, disabled = false, min = 0, step = "any", ariaLabel, className = "cad-input is-mono cad-finishes-input" }) {
  const [draft, setDraft] = useState(() => fmtDraft(value));
  const [focused, setFocused] = useState(false);

  useEffect(() => {
    if (!focused) setDraft(fmtDraft(value));
  }, [value, focused]);

  const commit = () => {
    const next = Number(draft);
    const cur = Number(value);
    if (draft.trim() !== "" && Number.isFinite(next) && next >= min && (!Number.isFinite(cur) || Math.abs(next - cur) > 1e-6)) {
      onCommit?.(next);
    } else {
      setDraft(fmtDraft(value));
    }
  };

  return (
    <input
      type="number"
      min={min}
      step={step}
      className={className}
      disabled={disabled}
      aria-label={ariaLabel}
      value={draft}
      onFocus={() => setFocused(true)}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => {
        setFocused(false);
        commit();
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          e.currentTarget.blur();
        } else if (e.key === "Escape") {
          e.preventDefault();
          setDraft(fmtDraft(value));
          setFocused(false);
          e.currentTarget.blur();
        }
      }}
    />
  );
}

function emptyMaterialDraft() {
  const meta = categoryMeta("floor_ceramic");
  return {
    code: "",
    name: "",
    category: meta.id,
    surface: meta.surface,
    unit: meta.unit,
    thickness_mm: String(meta.defaultThickness),
    waste_pct: String(meta.defaultWaste),
    color_hex: meta.defaultColor,
    spec_notes: "",
    source_sheet: "",
  };
}

function emptyRuleDraft(materials = [], activeSheet = "") {
  const byCat = (cats) => materials.find((m) => cats.includes(m.category))?.code || "";
  return {
    id: `asgn_${Date.now().toString(36)}`,
    room_match: "",
    room_aliases_text: "",
    floor_code: byCat(["floor_ceramic", "floor_stone", "floor_wood_vinyl", "floor_epoxy"]),
    ceiling_code: byCat(["ceiling"]),
    ceiling_height_m: "2.8",
    drop_ceiling_riser_m: "0",
    wall_bands: [
      {
        code: byCat(["wall_ceramic", "wall_paint", "wall_panel"]),
        z_from_m: "0",
        z_to_m: "2.8",
        faces_text: "ALL",
      },
    ],
    skirting_code: byCat(["skirting"]),
    skirting_height_m: "0.1",
    waterproofing_code: byCat(["waterproofing"]),
    waterproofing_upturn_m: "0.3",
    source_sheet: activeSheet || "",
  };
}

function ruleToDraft(rule) {
  return {
    id: rule?.id || `asgn_${Date.now().toString(36)}`,
    room_match: String(rule?.room_match || ""),
    room_aliases_text: Array.isArray(rule?.room_aliases) ? rule.room_aliases.join(", ") : "",
    floor_code: String(rule?.floor_code || ""),
    ceiling_code: String(rule?.ceiling_code || ""),
    ceiling_height_m: String(rule?.ceiling_height_m ?? 2.8),
    drop_ceiling_riser_m: String(rule?.drop_ceiling_riser_m ?? 0),
    wall_bands: Array.isArray(rule?.wall_bands) && rule.wall_bands.length
      ? rule.wall_bands.map((b) => ({
          code: String(b?.code || ""),
          z_from_m: String(b?.z_from_m ?? 0),
          z_to_m: String(b?.z_to_m ?? 2.8),
          faces_text: Array.isArray(b?.faces) && b.faces.length ? b.faces.join(", ") : "ALL",
        }))
      : [],
    skirting_code: String(rule?.skirting_code || ""),
    skirting_height_m: String(rule?.skirting_height_m ?? 0),
    waterproofing_code: String(rule?.waterproofing_code || ""),
    waterproofing_upturn_m: String(rule?.waterproofing_upturn_m ?? 0),
    source_sheet: String(rule?.source_sheet || ""),
  };
}

function draftToRule(draft, original = null) {
  const aliases = String(draft.room_aliases_text || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const bands = (draft.wall_bands || [])
    .filter((b) => String(b.code || "").trim())
    .map((b) => {
      const faces = String(b.faces_text || "ALL")
        .split(",")
        .map((f) => f.trim().toUpperCase())
        .filter(Boolean);
      const z0 = Math.max(0, Number(b.z_from_m) || 0);
      const z1 = Math.max(z0, Number(b.z_to_m) || z0);
      return {
        code: String(b.code || "").trim(),
        z_from_m: z0,
        z_to_m: z1,
        faces: faces.length ? faces : ["ALL"],
      };
    });
  return {
    ...(original || {}),
    id: draft.id || original?.id || `asgn_${Date.now().toString(36)}`,
    room_match: String(draft.room_match || "").trim() || "ALL",
    room_aliases: aliases,
    floor_code: String(draft.floor_code || "").trim() || null,
    ceiling_code: String(draft.ceiling_code || "").trim() || null,
    ceiling_height_m: Math.max(0, Number(draft.ceiling_height_m) || 0),
    drop_ceiling_riser_m: Math.max(0, Number(draft.drop_ceiling_riser_m) || 0),
    wall_bands: bands,
    skirting_code: String(draft.skirting_code || "").trim() || null,
    skirting_height_m: Math.max(0, Number(draft.skirting_height_m) || 0),
    waterproofing_code: String(draft.waterproofing_code || "").trim() || null,
    waterproofing_upturn_m: Math.max(0, Number(draft.waterproofing_upturn_m) || 0),
    source_sheet: String(draft.source_sheet || "").trim() || null,
  };
}

function formatBandText(band) {
  const z0 = Number(band?.z_from_m ?? 0).toFixed(2);
  const z1 = Number(band?.z_to_m ?? 0).toFixed(2);
  const code = band?.code || "—";
  const faces = Array.isArray(band?.faces) ? band.faces.map((f) => String(f).toUpperCase()) : ["ALL"];
  const hasFaceTag = faces.length > 0 && !(faces.length === 1 && faces[0] === "ALL");
  return `${z0}–${z1}m ${code}${hasFaceTag ? ` [${faces.join(",")}]` : ""}`;
}

function RuleEditorForm({
  draft,
  setDraft,
  materials = [],
  sheetOptions = [],
  onSave,
  onCancel,
  submitLabel,
}) {
  const matCodes = materials.map((m) => m.code).filter(Boolean);
  const listId = `finishes-mat-codes-${draft.id || "new"}`;

  return (
    <form
      className="cad-finishes-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave?.();
      }}
    >
      <datalist id={listId}>
        {matCodes.map((c) => <option key={c} value={c} />)}
      </datalist>

      <div className="cad-finishes-fields">
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Room Match")}</span>
          <input
            type="text"
            className="cad-input cad-finishes-input"
            value={draft.room_match}
            placeholder={tx("e.g. BATHROOM or ALL")}
            onChange={(e) => setDraft((d) => ({ ...d, room_match: e.target.value }))}
            required
          />
        </label>
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Room Aliases")}</span>
          <input
            type="text"
            className="cad-input cad-finishes-input"
            value={draft.room_aliases_text}
            placeholder={tx("WC, TOILET")}
            onChange={(e) => setDraft((d) => ({ ...d, room_aliases_text: e.target.value }))}
          />
        </label>
      </div>

      <div className="cad-finishes-fields">
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Floor Code")}</span>
          <input
            type="text"
            list={listId}
            className="cad-input is-mono cad-finishes-input"
            value={draft.floor_code}
            placeholder="HT-1"
            onChange={(e) => setDraft((d) => ({ ...d, floor_code: e.target.value }))}
          />
        </label>
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Source Sheet")}</span>
          {sheetOptions.length > 0 ? (
            <select
              className="cad-input cad-finishes-input"
              value={draft.source_sheet}
              onChange={(e) => setDraft((d) => ({ ...d, source_sheet: e.target.value }))}
            >
              <option value="">{tx("(none)")}</option>
              {sheetOptions.map((s) => (
                <option key={s.key} value={s.key}>{s.label || s.key}</option>
              ))}
            </select>
          ) : (
            <input
              type="text"
              className="cad-input is-mono cad-finishes-input"
              value={draft.source_sheet}
              placeholder="A-201"
              onChange={(e) => setDraft((d) => ({ ...d, source_sheet: e.target.value }))}
            />
          )}
        </label>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "1fr 72px 72px", gap: 6 }}>
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Ceiling Code")}</span>
          <input
            type="text"
            list={listId}
            className="cad-input is-mono cad-finishes-input"
            value={draft.ceiling_code}
            placeholder="CLG-1"
            onChange={(e) => setDraft((d) => ({ ...d, ceiling_code: e.target.value }))}
          />
        </label>
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Height (m)")}</span>
          <input
            type="number"
            min="0"
            step="any"
            className="cad-input is-mono cad-finishes-input"
            value={draft.ceiling_height_m}
            onChange={(e) => setDraft((d) => ({ ...d, ceiling_height_m: e.target.value }))}
          />
        </label>
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Drop (m)")}</span>
          <input
            type="number"
            min="0"
            step="any"
            className="cad-input is-mono cad-finishes-input"
            value={draft.drop_ceiling_riser_m}
            onChange={(e) => setDraft((d) => ({ ...d, drop_ceiling_riser_m: e.target.value }))}
          />
        </label>
      </div>

      <div className="cad-finishes-field">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
          <span className="cad-finishes-field-lbl">{tx("Wall Bands (z0–z1 m · Code · Faces)")}</span>
          <button
            type="button"
            className="cad-btn"
            style={{ height: 20, fontSize: 10.5, padding: "0 6px" }}
            onClick={() =>
              setDraft((d) => ({
                ...d,
                wall_bands: [...(d.wall_bands || []), { code: "", z_from_m: "0", z_to_m: d.ceiling_height_m || "2.8", faces_text: "ALL" }],
              }))
            }
          >
            <Icon name="plus" size={11} />
            <span>{tx("Band")}</span>
          </button>
        </div>
        {(draft.wall_bands || []).map((band, idx) => (
          <div key={idx} style={{ display: "grid", gridTemplateColumns: "52px 52px 1fr 64px 24px", gap: 4, alignItems: "center" }}>
            <input
              type="number"
              min="0"
              step="any"
              className="cad-input is-mono cad-finishes-input"
              aria-label={tx("Band start height (m)")}
              value={band.z_from_m}
              onChange={(e) =>
                setDraft((d) => ({
                  ...d,
                  wall_bands: d.wall_bands.map((b, i) => (i === idx ? { ...b, z_from_m: e.target.value } : b)),
                }))
              }
            />
            <input
              type="number"
              min="0"
              step="any"
              className="cad-input is-mono cad-finishes-input"
              aria-label={tx("Band end height (m)")}
              value={band.z_to_m}
              onChange={(e) =>
                setDraft((d) => ({
                  ...d,
                  wall_bands: d.wall_bands.map((b, i) => (i === idx ? { ...b, z_to_m: e.target.value } : b)),
                }))
              }
            />
            <input
              type="text"
              list={listId}
              className="cad-input is-mono cad-finishes-input"
              placeholder="WT-1"
              aria-label={tx("Wall band material code")}
              value={band.code}
              onChange={(e) =>
                setDraft((d) => ({
                  ...d,
                  wall_bands: d.wall_bands.map((b, i) => (i === idx ? { ...b, code: e.target.value } : b)),
                }))
              }
            />
            <input
              type="text"
              className="cad-input is-mono cad-finishes-input"
              placeholder={tx("ALL or N, S, E, W")}
              aria-label={tx("Wall faces")}
              value={band.faces_text}
              onChange={(e) =>
                setDraft((d) => ({
                  ...d,
                  wall_bands: d.wall_bands.map((b, i) => (i === idx ? { ...b, faces_text: e.target.value } : b)),
                }))
              }
            />
            <button
              type="button"
              className="cad-icon-btn"
              title={tx("Remove band")}
              aria-label={tx("Remove band")}
              onClick={() =>
                setDraft((d) => ({
                  ...d,
                  wall_bands: d.wall_bands.filter((_, i) => i !== idx),
                }))
              }
            >
              <Icon name="trash" size={12} />
            </button>
          </div>
        ))}
      </div>

      <div className="cad-finishes-fields">
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Skirting Code")}</span>
          <input
            type="text"
            list={listId}
            className="cad-input is-mono cad-finishes-input"
            value={draft.skirting_code}
            placeholder="SK-1"
            onChange={(e) => setDraft((d) => ({ ...d, skirting_code: e.target.value }))}
          />
        </label>
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Skirting Height (m)")}</span>
          <input
            type="number"
            min="0"
            step="any"
            className="cad-input is-mono cad-finishes-input"
            value={draft.skirting_height_m}
            onChange={(e) => setDraft((d) => ({ ...d, skirting_height_m: e.target.value }))}
          />
        </label>
      </div>

      <div className="cad-finishes-fields">
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Waterproofing Code")}</span>
          <input
            type="text"
            list={listId}
            className="cad-input is-mono cad-finishes-input"
            value={draft.waterproofing_code}
            placeholder="WP-1"
            onChange={(e) => setDraft((d) => ({ ...d, waterproofing_code: e.target.value }))}
          />
        </label>
        <label className="cad-finishes-field">
          <span className="cad-finishes-field-lbl">{tx("Upturn (m)")}</span>
          <input
            type="number"
            min="0"
            step="any"
            className="cad-input is-mono cad-finishes-input"
            value={draft.waterproofing_upturn_m}
            onChange={(e) => setDraft((d) => ({ ...d, waterproofing_upturn_m: e.target.value }))}
          />
        </label>
      </div>

      <div style={{ display: "flex", gap: 6, justifyContent: "flex-end", marginTop: 2 }}>
        <button type="button" className="cad-btn" onClick={onCancel}>{tx("Cancel")}</button>
        <button type="submit" className="cad-btn is-primary">{submitLabel || tx("Save Rule")}</button>
      </div>
    </form>
  );
}

/**
 * Docked CAD Detail Finishes panel (AI Vision material schedules, room height-band recipes, 3D BIM & Takeoff sync).
 * @param {object} props
 * @param {object|null} [props.finishes]
 * @param {string} [props.busy]
 * @param {string} [props.error]
 * @param {Array<{ key: string, label: string }>} [props.sheetOptions]
 * @param {string} [props.activeSheetKey]
 * @param {boolean} [props.darkMode]
 * @param {boolean} [props.docked]
 * @param {boolean} [props.readOnly]
 * @param {() => void} [props.onExtract]
 * @param {(nextDoc: { materials: Array<object>, assignments: Array<object>, auto_apply?: boolean }) => void} [props.onSave]
 * @param {() => void} [props.onApply]
 * @param {() => void} [props.onOpen3dBim]
 * @param {(sheetKey: string, bboxNorm?: number[]|null) => void} [props.onOpenSourceSheet]
 * @param {() => void} [props.onClose]
 */
export default function CadFinishesPanel({
  finishes = null,
  busy = "",
  error = "",
  sheetOptions = [],
  activeSheetKey = "",
  darkMode = true,
  docked = true,
  readOnly = false,
  onExtract,
  onSave,
  onApply,
  onOpen3dBim,
  onOpenSourceSheet,
  onClose,
}) {
  const [tab, setTab] = useState("materials");
  const [addingMat, setAddingMat] = useState(false);
  const [matDraft, setMatDraft] = useState(() => emptyMaterialDraft());
  const [addingRule, setAddingRule] = useState(false);
  const [newRuleDraft, setNewRuleDraft] = useState(() => emptyRuleDraft([], activeSheetKey));
  const [editingRuleIdx, setEditingRuleIdx] = useState(null);
  const [editRuleDraft, setEditRuleDraft] = useState(null);

  const materials = useMemo(
    () => (Array.isArray(finishes?.materials) ? finishes.materials : []),
    [finishes?.materials]
  );
  const assignments = useMemo(
    () => (Array.isArray(finishes?.assignments) ? finishes.assignments : []),
    [finishes?.assignments]
  );

  const matByCode = useMemo(() => {
    const m = new Map();
    for (const mat of materials) {
      if (mat?.code) m.set(String(mat.code).trim().toUpperCase(), mat);
    }
    return m;
  }, [materials]);

  const summaryByCode = useMemo(() => {
    const m = new Map();
    for (const row of finishes?.applied_summary?.totals_by_material || []) {
      if (row?.code) m.set(String(row.code).trim().toUpperCase(), row);
    }
    return m;
  }, [finishes?.applied_summary?.totals_by_material]);

  const kpis = useMemo(() => {
    const buckets = {
      ceramics: { area: 0, vol: 0 },
      paint: { area: 0, vol: 0 },
      panels: { area: 0, vol: 0 },
      ceilings: { area: 0, vol: 0 },
      skirtingWp: { area: 0, length: 0, vol: 0 },
      totalVol: 0,
    };
    const seenCodes = new Set();
    const accumulate = (cat, area, len, vol) => {
      buckets.totalVol += vol;
      if (cat === "floor_ceramic" || cat === "floor_stone" || cat === "wall_ceramic") {
        buckets.ceramics.area += area;
        buckets.ceramics.vol += vol;
      } else if (cat === "wall_paint") {
        buckets.paint.area += area;
        buckets.paint.vol += vol;
      } else if (cat === "wall_panel") {
        buckets.panels.area += area;
        buckets.panels.vol += vol;
      } else if (cat === "ceiling") {
        buckets.ceilings.area += area;
        buckets.ceilings.vol += vol;
      } else if (cat === "skirting" || cat === "waterproofing") {
        buckets.skirtingWp.area += area;
        buckets.skirtingWp.length += len;
        buckets.skirtingWp.vol += vol;
      }
    };
    for (const mat of materials) {
      const key = String(mat?.code || "").trim().toUpperCase();
      if (key) seenCodes.add(key);
      const row = key ? summaryByCode.get(key) : null;
      const area = Number(row?.area_m2 || 0);
      const len = Number(row?.length_m || 0);
      const thickMm = Number(mat?.thickness_mm ?? row?.thickness_mm ?? 0);
      const vol = row
        ? (Math.abs(thickMm - Number(row.thickness_mm ?? thickMm)) > 1e-6 && area > 0
            ? area * (thickMm / 1000)
            : Number(row.volume_m3 || 0))
        : 0;
      accumulate(mat?.category || row?.category, area, len, vol);
    }
    for (const [key, row] of summaryByCode.entries()) {
      if (seenCodes.has(key)) continue;
      accumulate(row?.category, Number(row?.area_m2 || 0), Number(row?.length_m || 0), Number(row?.volume_m3 || 0));
    }
    return buckets;
  }, [materials, summaryByCode]);

  const status = finishes?.status || (finishes?.vision_available ? "ready" : "manual");
  const visionAvailable = finishes?.vision_available !== false;
  const signInUrl = finishes?.sign_in_url || "/settings#account-ai";
  const isBusy = Boolean(busy);
  const isBlockingBusy = busy === "extract" || busy === "apply";
  const roomsMatched = Number(finishes?.applied_summary?.rooms_matched || 0);
  const coveringsCount = Number(finishes?.applied_summary?.coverings_count || 0);

  const docStateRef = useRef({ materials, assignments });
  useEffect(() => {
    docStateRef.current = { materials, assignments };
  }, [materials, assignments]);

  const commitSave = (nextMaterials, nextAssignments, autoApply = true) => {
    if (readOnly) return;
    docStateRef.current = { materials: nextMaterials, assignments: nextAssignments };
    onSave?.({
      materials: nextMaterials,
      assignments: nextAssignments,
      auto_apply: autoApply,
    });
  };

  const handleUpdateMaterial = (idx, patch) => {
    const curMats = docStateRef.current.materials;
    const curAssigns = docStateRef.current.assignments;
    const next = curMats.map((m, i) => (i === idx ? { ...m, ...patch } : m));
    commitSave(next, curAssigns, curAssigns.length > 0 || coveringsCount > 0);
  };

  const handleDeleteMaterial = (idx) => {
    const curMats = docStateRef.current.materials;
    const curAssigns = docStateRef.current.assignments;
    const next = curMats.filter((_, i) => i !== idx);
    commitSave(next, curAssigns, curAssigns.length > 0 || coveringsCount > 0);
  };

  const handleSubmitNewMaterial = (e) => {
    e.preventDefault();
    const code = String(matDraft.code || "").trim();
    const name = String(matDraft.name || "").trim() || code;
    if (!code || readOnly) return;
    const meta = categoryMeta(matDraft.category);
    const created = {
      code,
      name,
      category: meta.id,
      surface: meta.surface,
      unit: meta.unit,
      thickness_mm: Math.max(0, Number(matDraft.thickness_mm) || 0),
      waste_pct: Math.max(0, Number(matDraft.waste_pct) || 0),
      color_hex: matDraft.color_hex || meta.defaultColor,
      spec_notes: String(matDraft.spec_notes || "").trim(),
      source_sheet: String(matDraft.source_sheet || "").trim() || null,
    };
    const curMats = docStateRef.current.materials;
    const curAssigns = docStateRef.current.assignments;
    const next = [...curMats, created];
    commitSave(next, curAssigns, curAssigns.length > 0 || coveringsCount > 0);
    setMatDraft(emptyMaterialDraft());
    setAddingMat(false);
  };

  const handleSaveNewRule = () => {
    if (readOnly) return;
    const rule = draftToRule(newRuleDraft);
    const curMats = docStateRef.current.materials;
    const curAssigns = docStateRef.current.assignments;
    const next = [...curAssigns, rule];
    commitSave(curMats, next, curMats.length > 0);
    setAddingRule(false);
    setNewRuleDraft(emptyRuleDraft(curMats, activeSheetKey));
  };

  const handleSaveEditedRule = (idx) => {
    if (readOnly || !editRuleDraft) return;
    const curMats = docStateRef.current.materials;
    const curAssigns = docStateRef.current.assignments;
    const updated = draftToRule(editRuleDraft, curAssigns[idx]);
    const next = curAssigns.map((a, i) => (i === idx ? updated : a));
    commitSave(curMats, next, curMats.length > 0);
    setEditingRuleIdx(null);
    setEditRuleDraft(null);
  };

  const handleDeleteRule = (idx) => {
    if (readOnly) return;
    const curMats = docStateRef.current.materials;
    const curAssigns = docStateRef.current.assignments;
    const next = curAssigns.filter((_, i) => i !== idx);
    commitSave(curMats, next, curMats.length > 0);
    if (editingRuleIdx === idx) {
      setEditingRuleIdx(null);
      setEditRuleDraft(null);
    }
  };

  const renderStatusPill = () => {
    if (busy === "extract" || status === "running") {
      return <span className="cad-finishes-pill is-warn" data-finishes-status="running">{tx("Scanning…")}</span>;
    }
    if (busy === "apply") {
      return <span className="cad-finishes-pill is-warn" data-finishes-status="applying">{tx("Applying…")}</span>;
    }
    if (busy === "save") {
      return <span className="cad-finishes-pill is-warn" data-finishes-status="saving">{tx("Saving…")}</span>;
    }
    if (status === "sign_in_required") {
      return (
        <Link to={signInUrl} className="cad-finishes-pill is-warn" data-finishes-status="sign_in_required" title={tx("Open Account & AI Settings to sign in with Google Gemini or Claude")}>
          {tx("Sign in for AI Vision")}
        </Link>
      );
    }
    if (status === "error") {
      return <span className="cad-finishes-pill is-danger" data-finishes-status="error">{tx("Error")}</span>;
    }
    if (status === "manual") {
      return visionAvailable
        ? <span className="cad-finishes-pill" data-finishes-status="manual">{tx("Manual")}</span>
        : (
          <Link to={signInUrl} className="cad-finishes-pill is-warn" data-finishes-status="manual">
            {tx("Sign in for AI Vision")}
          </Link>
        );
    }
    if (!visionAvailable) {
      return (
        <Link to={signInUrl} className="cad-finishes-pill is-warn" data-finishes-status="sign_in_required">
          {tx("Sign in for AI Vision")}
        </Link>
      );
    }
    return <span className="cad-finishes-pill is-ok" data-finishes-status="ready">{tx("AI Vision Ready")}</span>;
  };

  return (
    <aside
      className={`cad-panel cad-finishes-panel${docked ? " is-docked" : ""}`}
      data-cad-theme={darkMode ? "dark" : "light"}
      data-cad-finishes-panel="1"
      aria-label={tx("Detail Finishes")}
    >
      <div className="cad-panel-head">
        <FinishesIcon size={15} />
        <strong>{tx("Detail Finishes")}</strong>
        {renderStatusPill()}
        {onClose && (
          <button
            type="button"
            className="cad-icon-btn"
            title={tx("Close detail finishes")}
            aria-label={tx("Close detail finishes")}
            onClick={onClose}
          >
            <Icon name="close" size={14} />
          </button>
        )}
      </div>

      {(status === "sign_in_required" || (!visionAvailable && status === "idle" && materials.length === 0)) && (
        <div className="cad-finishes-callout" role="status" data-finishes-signin-callout="1">
          <div>
            {tx("AI Vision auto-detection uses Google Gemini or Claude in Account & AI Settings. You can still add and apply materials and room rules manually below.")}
          </div>
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <Link to={signInUrl} className="cad-btn is-primary" style={{ textDecoration: "none" }}>
              <Icon name="sparkle" size={12} />
              <span>{tx("Account AI Settings")}</span>
            </Link>
          </div>
        </div>
      )}

      {(error || finishes?.error) && (
        <div className="cad-finishes-callout is-error" role="alert">
          {error || finishes?.error}
        </div>
      )}

      <div className="cad-finishes-kpis" aria-label={tx("Finish quantity summary")}>
        <div className="cad-finishes-kpi">
          <span className="cad-finishes-kpi-lbl">{tx("Ceramics")}</span>
          <span className="cad-finishes-kpi-val">{fmtNum(kpis.ceramics.area, 1)} m²</span>
          <span className="cad-finishes-kpi-sub">{fmtNum(kpis.ceramics.vol, 3)} m³</span>
        </div>
        <div className="cad-finishes-kpi">
          <span className="cad-finishes-kpi-lbl">{tx("Paint")}</span>
          <span className="cad-finishes-kpi-val">{fmtNum(kpis.paint.area, 1)} m²</span>
          <span className="cad-finishes-kpi-sub">{fmtNum(kpis.paint.vol, 3)} m³</span>
        </div>
        <div className="cad-finishes-kpi">
          <span className="cad-finishes-kpi-lbl">{tx("Wall Panels")}</span>
          <span className="cad-finishes-kpi-val">{fmtNum(kpis.panels.area, 1)} m²</span>
          <span className="cad-finishes-kpi-sub">{fmtNum(kpis.panels.vol, 3)} m³</span>
        </div>
        <div className="cad-finishes-kpi">
          <span className="cad-finishes-kpi-lbl">{tx("Ceilings")}</span>
          <span className="cad-finishes-kpi-val">{fmtNum(kpis.ceilings.area, 1)} m²</span>
          <span className="cad-finishes-kpi-sub">{fmtNum(kpis.ceilings.vol, 3)} m³</span>
        </div>
        <div className="cad-finishes-kpi">
          <span className="cad-finishes-kpi-lbl">{tx("Skirt / WP")}</span>
          <span className="cad-finishes-kpi-val">
            {kpis.skirtingWp.area > 0 && kpis.skirtingWp.length > 0
              ? `${fmtNum(kpis.skirtingWp.length, 1)} m · ${fmtNum(kpis.skirtingWp.area, 1)} m²`
              : kpis.skirtingWp.area > 0
                ? `${fmtNum(kpis.skirtingWp.area, 1)} m²`
                : `${fmtNum(kpis.skirtingWp.length, 1)} m`}
          </span>
          <span className="cad-finishes-kpi-sub">{fmtNum(kpis.skirtingWp.vol, 3)} m³</span>
        </div>
        <div className="cad-finishes-kpi is-total">
          <span className="cad-finishes-kpi-lbl">{tx("Total Vol")}</span>
          <span className="cad-finishes-kpi-val">{fmtNum(kpis.totalVol, 3)} m³</span>
          <span className="cad-finishes-kpi-sub">
            {roomsMatched > 0
              ? tx("{{rooms}} rooms · {{items}} layers", { rooms: roomsMatched, items: coveringsCount })
              : tx("Not applied")}
          </span>
        </div>
      </div>

      <div className="cad-finishes-tabs" role="tablist" aria-label={tx("Detail finishes views")}>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "materials"}
          className="cad-finishes-tab"
          onClick={() => setTab("materials")}
        >
          {tx("Materials")} ({materials.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "assignments"}
          className="cad-finishes-tab"
          onClick={() => setTab("assignments")}
        >
          {tx("Where Applied")} ({assignments.length})
        </button>
      </div>

      {tab === "materials" ? (
        <>
          <div className="cad-finishes-subbar">
            <span style={{ fontSize: 11, color: "var(--cad-ink-muted)" }}>
              {tx("Finish codes, thickness & waste")}
            </span>
            {!readOnly && (
              <button
                type="button"
                className="cad-btn"
                disabled={isBusy}
                onClick={() => setAddingMat((v) => !v)}
              >
                <Icon name="plus" size={12} />
                <span>{tx("Add Material")}</span>
              </button>
            )}
          </div>

          <div className="cad-finishes-body">
            {addingMat && !readOnly && (
              <form className="cad-finishes-form" onSubmit={handleSubmitNewMaterial}>
                <div className="cad-finishes-fields">
                  <label className="cad-finishes-field">
                    <span className="cad-finishes-field-lbl">{tx("Code")}</span>
                    <input
                      type="text"
                      className="cad-input is-mono cad-finishes-input"
                      value={matDraft.code}
                      placeholder="HT-1"
                      autoFocus
                      required
                      onChange={(e) => setMatDraft((d) => ({ ...d, code: e.target.value }))}
                    />
                  </label>
                  <label className="cad-finishes-field">
                    <span className="cad-finishes-field-lbl">{tx("Category")}</span>
                    <select
                      className="cad-input cad-finishes-input"
                      value={matDraft.category}
                      onChange={(e) => {
                        const meta = categoryMeta(e.target.value);
                        setMatDraft((d) => ({
                          ...d,
                          category: meta.id,
                          surface: meta.surface,
                          unit: meta.unit,
                          thickness_mm: String(meta.defaultThickness),
                          waste_pct: String(meta.defaultWaste),
                          color_hex: meta.defaultColor,
                        }));
                      }}
                    >
                      {FINISH_CATEGORIES.map((c) => (
                        <option key={c.id} value={c.id}>{tx(c.label)}</option>
                      ))}
                    </select>
                  </label>
                </div>

                <div style={{ display: "grid", gridTemplateColumns: "1fr 34px", gap: 6, alignItems: "end" }}>
                  <label className="cad-finishes-field">
                    <span className="cad-finishes-field-lbl">{tx("Material Name")}</span>
                    <input
                      type="text"
                      className="cad-input cad-finishes-input"
                      value={matDraft.name}
                      placeholder={tx("e.g. Homogeneous Tile 60x60")}
                      onChange={(e) => setMatDraft((d) => ({ ...d, name: e.target.value }))}
                    />
                  </label>
                  <input
                    type="color"
                    aria-label={tx("Finish color")}
                    value={/^#[0-9a-f]{6}$/i.test(matDraft.color_hex) ? matDraft.color_hex : "#d9cfc1"}
                    onChange={(e) => setMatDraft((d) => ({ ...d, color_hex: e.target.value.toUpperCase() }))}
                    style={{ width: 32, height: 24, padding: 0, border: 0, cursor: "pointer" }}
                  />
                </div>

                <div className="cad-finishes-fields">
                  <label className="cad-finishes-field">
                    <span className="cad-finishes-field-lbl">{tx("Thickness (mm)")}</span>
                    <input
                      type="number"
                      min="0"
                      step="any"
                      className="cad-input is-mono cad-finishes-input"
                      value={matDraft.thickness_mm}
                      onChange={(e) => setMatDraft((d) => ({ ...d, thickness_mm: e.target.value }))}
                    />
                  </label>
                  <label className="cad-finishes-field">
                    <span className="cad-finishes-field-lbl">{tx("Waste (%)")}</span>
                    <input
                      type="number"
                      min="0"
                      step="any"
                      className="cad-input is-mono cad-finishes-input"
                      value={matDraft.waste_pct}
                      onChange={(e) => setMatDraft((d) => ({ ...d, waste_pct: e.target.value }))}
                    />
                  </label>
                </div>

                <div style={{ display: "flex", gap: 6, justifyContent: "flex-end" }}>
                  <button
                    type="button"
                    className="cad-btn"
                    onClick={() => {
                      setAddingMat(false);
                      setMatDraft(emptyMaterialDraft());
                    }}
                  >
                    {tx("Cancel")}
                  </button>
                  <button type="submit" className="cad-btn is-primary">{tx("Add")}</button>
                </div>
              </form>
            )}

            {materials.length === 0 && !addingMat && (
              <div style={{ padding: "14px 6px", fontSize: 12, color: "var(--cad-ink-muted)", lineHeight: 1.5 }}>
                {tx("No finish materials yet. Run AI Vision scan on architectural detail sheets or add a material manually.")}
              </div>
            )}

            {materials.map((mat, idx) => {
              const cat = categoryMeta(mat?.category);
              const key = String(mat?.code || "").trim().toUpperCase();
              const tot = key ? summaryByCode.get(key) : null;
              const areaM2 = Number(tot?.area_m2 || 0);
              const lengthM = Number(tot?.length_m || 0);
              const thickMm = Number(mat?.thickness_mm ?? tot?.thickness_mm ?? cat.defaultThickness);
              const volM3 = tot
                ? (Math.abs(thickMm - Number(tot.thickness_mm ?? thickMm)) > 1e-6 && areaM2 > 0
                    ? areaM2 * (thickMm / 1000)
                    : Number(tot.volume_m3 || 0))
                : 0;
              const swatchHex = mat?.color_hex || cat.defaultColor;

              return (
                <div key={`${mat.code || "mat"}-${idx}`} className="cad-finishes-card" data-finish-material={mat.code || idx}>
                  <div className="cad-finishes-card-head">
                    <span
                      className="cad-swatch"
                      style={{ "--swatch": swatchHex }}
                      title={swatchHex}
                    />
                    <span className="cad-finishes-code">{mat.code || "—"}</span>
                    <span className="cad-finishes-name" title={mat.name || mat.code}>{mat.name || mat.code}</span>
                    <span className="cad-finishes-badge">{tx(cat.label)}</span>
                    {!readOnly && (
                      <button
                        type="button"
                        className="cad-icon-btn"
                        disabled={isBusy}
                        title={tx("Delete material")}
                        aria-label={tx("Delete {{code}}", { code: mat.code || "" })}
                        onClick={() => handleDeleteMaterial(idx)}
                      >
                        <Icon name="trash" size={12} />
                      </button>
                    )}
                  </div>

                  <div className="cad-finishes-metrics">
                    <span>
                      {mat.category === "skirting" || mat.unit === "m"
                        ? `${fmtNum(lengthM, 2)} m${areaM2 > 0 ? ` (${fmtNum(areaM2, 2)} m²)` : ""}`
                        : `${fmtNum(areaM2, 2)} m²`}
                    </span>
                    <span style={{ color: "var(--cad-accent)" }}>{fmtNum(volM3, 3)} m³</span>
                  </div>

                  <div className="cad-finishes-fields">
                    <label className="cad-finishes-field">
                      <span className="cad-finishes-field-lbl">{tx("Thickness (mm)")}</span>
                      <BufferedNumInput
                        value={thickMm}
                        disabled={readOnly || isBlockingBusy}
                        ariaLabel={tx("Thickness (mm) for {{code}}", { code: mat.code || "" })}
                        onCommit={(val) => handleUpdateMaterial(idx, { thickness_mm: val })}
                      />
                    </label>
                    <label className="cad-finishes-field">
                      <span className="cad-finishes-field-lbl">{tx("Waste (%)")}</span>
                      <BufferedNumInput
                        value={mat?.waste_pct ?? cat.defaultWaste}
                        disabled={readOnly || isBlockingBusy}
                        ariaLabel={tx("Waste (%) for {{code}}", { code: mat.code || "" })}
                        onCommit={(val) => handleUpdateMaterial(idx, { waste_pct: val })}
                      />
                    </label>
                  </div>

                  {(mat.spec_notes || mat.source_sheet) && (
                    <div className="cad-finishes-card-foot">
                      <span style={{ fontSize: 10.5, color: "var(--cad-ink-muted)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={mat.spec_notes || ""}>
                        {mat.spec_notes || ""}
                      </span>
                      {mat.source_sheet && onOpenSourceSheet && (
                        <button
                          type="button"
                          className="cad-btn"
                          style={{ height: 22, fontSize: 10.5, padding: "0 6px" }}
                          onClick={() => onOpenSourceSheet(mat.source_sheet, mat.bbox_norm)}
                        >
                          {tx("Open Source Detail")}
                        </button>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </>
      ) : (
        <>
          <div className="cad-finishes-subbar">
            <span style={{ fontSize: 11, color: "var(--cad-ink-muted)" }}>
              {tx("Room & wall-band finish recipes")}
            </span>
            {!readOnly && (
              <button
                type="button"
                className="cad-btn"
                disabled={isBusy}
                onClick={() => {
                  setNewRuleDraft(emptyRuleDraft(materials, activeSheetKey));
                  setAddingRule((v) => !v);
                }}
              >
                <Icon name="plus" size={12} />
                <span>{tx("Add Room Rule")}</span>
              </button>
            )}
          </div>

          <div className="cad-finishes-body">
            {addingRule && !readOnly && (
              <RuleEditorForm
                draft={newRuleDraft}
                setDraft={setNewRuleDraft}
                materials={materials}
                sheetOptions={sheetOptions}
                submitLabel={tx("Add Rule")}
                onSave={handleSaveNewRule}
                onCancel={() => setAddingRule(false)}
              />
            )}

            {assignments.length === 0 && !addingRule && (
              <div style={{ padding: "14px 6px", fontSize: 12, color: "var(--cad-ink-muted)", lineHeight: 1.5 }}>
                {tx("No room finish rules yet. Scan architectural detail sheets or add a room recipe manually.")}
              </div>
            )}

            {assignments.map((rule, idx) => {
              if (editingRuleIdx === idx && editRuleDraft) {
                return (
                  <RuleEditorForm
                    key={rule.id || idx}
                    draft={editRuleDraft}
                    setDraft={setEditRuleDraft}
                    materials={materials}
                    sheetOptions={sheetOptions}
                    submitLabel={tx("Save Rule")}
                    onSave={() => handleSaveEditedRule(idx)}
                    onCancel={() => {
                      setEditingRuleIdx(null);
                      setEditRuleDraft(null);
                    }}
                  />
                );
              }

              const floorMat = rule.floor_code ? matByCode.get(String(rule.floor_code).trim().toUpperCase()) : null;
              const ceilMat = rule.ceiling_code ? matByCode.get(String(rule.ceiling_code).trim().toUpperCase()) : null;
              const sourceMat = rule.source_sheet
                ? materials.find((m) => m.source_sheet === rule.source_sheet && Array.isArray(m.bbox_norm))
                : null;
              const bands = Array.isArray(rule.wall_bands) ? rule.wall_bands : [];

              return (
                <div key={rule.id || idx} className="cad-finishes-card" data-finish-rule={rule.id || idx}>
                  <div className="cad-finishes-card-head">
                    <span className="cad-finishes-code">{rule.room_match || "ALL"}</span>
                    <span className="cad-finishes-name" title={(rule.room_aliases || []).join(", ")}>
                      {Array.isArray(rule.room_aliases) && rule.room_aliases.length > 0
                        ? rule.room_aliases.join(", ")
                        : tx("Default zone rule")}
                    </span>
                    {Number(rule.confidence) > 0 && (
                      <span className="cad-finishes-badge">{Math.round(Number(rule.confidence) * 100)}%</span>
                    )}
                    {!readOnly && (
                      <>
                        <button
                          type="button"
                          className="cad-icon-btn"
                          disabled={isBusy}
                          title={tx("Edit room rule")}
                          aria-label={tx("Edit rule {{name}}", { name: rule.room_match || "" })}
                          onClick={() => {
                            setEditingRuleIdx(idx);
                            setEditRuleDraft(ruleToDraft(rule));
                          }}
                        >
                          <Icon name="edit" size={12} />
                        </button>
                        <button
                          type="button"
                          className="cad-icon-btn"
                          disabled={isBusy}
                          title={tx("Delete room rule")}
                          aria-label={tx("Delete rule {{name}}", { name: rule.room_match || "" })}
                          onClick={() => handleDeleteRule(idx)}
                        >
                          <Icon name="trash" size={12} />
                        </button>
                      </>
                    )}
                  </div>

                  <div className="cad-finishes-recipe-grid">
                    {rule.floor_code && (
                      <div className="cad-finishes-recipe-row">
                        <span className="cad-finishes-recipe-key">{tx("Floor")}</span>
                        <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                          <span className="cad-swatch" style={{ "--swatch": floorMat?.color_hex || "#d9cfc1", width: 11, height: 11 }} />
                          <span className="is-mono">{rule.floor_code}</span>
                        </span>
                      </div>
                    )}

                    {(rule.ceiling_code || Number(rule.ceiling_height_m) > 0) && (
                      <div className="cad-finishes-recipe-row">
                        <span className="cad-finishes-recipe-key">{tx("Ceiling")}</span>
                        <span style={{ display: "inline-flex", alignItems: "center", gap: 5, flexWrap: "wrap" }}>
                          {ceilMat && <span className="cad-swatch" style={{ "--swatch": ceilMat.color_hex || "#f1f5f9", width: 11, height: 11 }} />}
                          <span className="is-mono">
                            {rule.ceiling_code || "—"}
                            {Number(rule.ceiling_height_m) > 0 ? ` · ${fmtNum(rule.ceiling_height_m, 2)} m` : ""}
                            {Number(rule.drop_ceiling_riser_m) > 0 ? ` (+${fmtNum(rule.drop_ceiling_riser_m, 2)} m ${tx("drop")})` : ""}
                          </span>
                        </span>
                      </div>
                    )}

                    {bands.length > 0 && (
                      <div className="cad-finishes-recipe-row" style={{ alignItems: "flex-start" }}>
                        <span className="cad-finishes-recipe-key">{tx("Wall Bands")}</span>
                        <div className="cad-finishes-bands">
                          {bands.map((b, bi) => (
                            <span key={bi} className="cad-finishes-band">{formatBandText(b)}</span>
                          ))}
                        </div>
                      </div>
                    )}

                    {rule.skirting_code && (
                      <div className="cad-finishes-recipe-row">
                        <span className="cad-finishes-recipe-key">{tx("Skirting")}</span>
                        <span className="is-mono">
                          {rule.skirting_code}
                          {Number(rule.skirting_height_m) > 0 ? ` · ${fmtNum(rule.skirting_height_m, 2)} m` : ""}
                        </span>
                      </div>
                    )}

                    {rule.waterproofing_code && (
                      <div className="cad-finishes-recipe-row">
                        <span className="cad-finishes-recipe-key">{tx("Waterproof")}</span>
                        <span className="is-mono">
                          {rule.waterproofing_code}
                          {Number(rule.waterproofing_upturn_m) > 0 ? ` · ${fmtNum(rule.waterproofing_upturn_m, 2)} m` : ""}
                        </span>
                      </div>
                    )}
                  </div>

                  {rule.source_sheet && onOpenSourceSheet && (
                    <div className="cad-finishes-card-foot">
                      <span className="is-mono" style={{ fontSize: 10.5, color: "var(--cad-ink-muted)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {rule.source_sheet}
                      </span>
                      <button
                        type="button"
                        className="cad-btn"
                        style={{ height: 22, fontSize: 10.5, padding: "0 6px" }}
                        onClick={() => onOpenSourceSheet(rule.source_sheet, sourceMat?.bbox_norm)}
                      >
                        {tx("Open Source Detail")}
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}

      <div className="cad-finishes-actions">
        <div className="cad-finishes-actions-row">
          <button
            type="button"
            className="cad-btn"
            style={{ flex: 1 }}
            disabled={isBusy || readOnly}
            onClick={() => onExtract?.()}
            title={tx("Scan architectural detail, elevation, and finish schedule sheets with AI Vision")}
          >
            <Icon name="sparkle" size={13} />
            <span>{busy === "extract" ? tx("Scanning Details…") : tx("Scan Details (AI Vision)")}</span>
          </button>
        </div>
        <div className="cad-finishes-actions-row">
          <button
            type="button"
            className="cad-btn is-primary"
            style={{ flex: 1 }}
            disabled={isBusy || readOnly || (materials.length === 0 && assignments.length === 0)}
            onClick={() => onApply?.()}
            title={tx("Compute room surfaces & openings, update 3D BIM coverings, and sync Takeoff quantities")}
          >
            <Icon name="check" size={13} />
            <span>{busy === "apply" ? tx("Applying…") : tx("Apply to 3D BIM & Takeoff")}</span>
          </button>
          {onOpen3dBim && (
            <button
              type="button"
              className="cad-btn"
              onClick={onOpen3dBim}
              title={tx("Open 3D BIM & MEP view to inspect applied 3D finishes")}
            >
              <Icon name="product" size={13} />
              <span>{tx("3D BIM")}</span>
            </button>
          )}
        </div>
      </div>
    </aside>
  );
}
