// Pure Floor & Discipline classifier for the left-edge Sheet Navigator (Option B).
// No React/DOM imports so scripts/test_sheet_floor_nav.mjs can test it directly.

export const DISCIPLINES = {
  arch: { id: "arch", code: "AR", label: "Architectural", color: "#10b981", order: 1 },
  struct: { id: "struct", code: "STR", label: "Structural", color: "#f59e0b", order: 2 },
  mep: { id: "mep", code: "MEP", label: "MEP", color: "#0ea5e9", order: 3 },
  mech: { id: "mech", code: "M", label: "Mechanical", color: "#06b6d4", order: 4 },
  elec: { id: "elec", code: "E", label: "Electrical", color: "#eab308", order: 5 },
  plumb: { id: "plumb", code: "P", label: "Plumbing", color: "#3b82f6", order: 6 },
  civil: { id: "civil", code: "C", label: "Civil", color: "#8b5cf6", order: 7 },
  other: { id: "other", code: "OTH", label: "Other", color: "#94a3b8", order: 99 },
};

export const GEN_GROUPS = [
  { id: "schedules", label: "Schedules & Legends" },
  { id: "elev_sec", label: "Elevations & Sections" },
  { id: "site", label: "Site & General" },
  { id: "details", label: "Details" },
];

const DISC_ORDER = Object.values(DISCIPLINES).sort((a, b) => a.order - b.order);

const FLOOR_PLAN_RE = /\b(DENAH\s+(?:LANTAI|FINISHING|PENEMPATAN|BALOK|PELAT|KOLOM|SLOOF|PONDASI|PILE\s*CAP|ATAP|RANGKA|PLAFOND|PLAFON|MEZANIN|MEZZANIN|TANGGA)|FLOOR\s*PLAN|CEILING\s*PLAN|REFLECTED\s*CEILING|FRAMING\s*PLAN|ROOF\s*PLAN|FOUNDATION\s*PLAN)\b/i;
const SCHEDULE_RE = /\b(NOTASI|SCHEDULE|LEGEND|DAFTAR\s*GAMBAR|DRAWING\s*LIST|SHEET\s*INDEX|TABEL|GENERAL\s*NOTES|CATATAN|TAMPAK\s+DEPAN\s+KUSEN|POTONGAN\s+KUSEN)\b/i;
const ELEV_SEC_RE = /\b(TAMPAK|POTONGAN|ELEVATION|SECTION)\b/i;
const SITE_RE = /\b(SITE\s*PLAN|BLOK\s*PLAN|BLOCK\s*PLAN|KEY\s*PLAN|MASTER\s*PLAN|GAMBAR\s*KERJA|COVER)\b/i;
const DETAIL_RE = /\b(DETAIL|STANDART|STANDARD|TANGGA|TOILET|RAMP|BALKON|PLAFOND\s*DETAIL)\b/i;

function numOf(entry) {
  return String(entry?.number || "").trim().toUpperCase();
}

function titleOf(entry, indexed) {
  return String(entry?.title || indexed?.title || entry?.full || "").trim();
}

export function classifyDiscipline(entry, indexed = null) {
  const rawDisc = String(indexed?.discipline || entry?.discipline || "").trim().toLowerCase();
  if (rawDisc) {
    if (rawDisc.includes("arch") || rawDisc.includes("arsitek")) return "arch";
    if (rawDisc.includes("struct") || rawDisc.includes("struktur")) return "struct";
    if (rawDisc === "mep") return "mep";
    if (rawDisc.includes("mech") || rawDisc.includes("hvac")) return "mech";
    if (rawDisc.includes("elec") || rawDisc.includes("listrik")) return "elec";
    if (rawDisc.includes("plumb") || rawDisc.includes("fire") || rawDisc.includes("sanit")) return "plumb";
    if (rawDisc.includes("civil") || rawDisc.includes("site") || rawDisc.includes("land")) return "civil";
  }

  const num = numOf(entry);
  if (/^(STR|S-?\d)/.test(num)) return "struct";
  if (/^(AR|A-?\d)/.test(num)) return "arch";
  if (/^MEP/.test(num)) return "mep";
  if (/^M-?\d/.test(num)) return "mech";
  if (/^E-?\d/.test(num)) return "elec";
  if (/^(P-?\d|FP)/.test(num)) return "plumb";
  if (/^(C-?\d|L-?\d)/.test(num)) return "civil";

  const blob = `${entry?.key || ""} ${titleOf(entry, indexed)}`.toUpperCase();
  if (/STRUKTUR|_STR_|STRUCT\b/.test(blob)) return "struct";
  if (/ARSITEKTUR|_AR_|ARCH\b|\b(?:KUSEN|DENAH|TAMPAK|POTONGAN|FINISHING|PLAFOND)\b/.test(blob)) return "arch";
  if (/\bMEP\b/.test(blob)) return "mep";

  return "other";
}

function isFloorPlanSheet(entry, indexed = null) {
  const num = numOf(entry);
  const title = titleOf(entry, indexed).toUpperCase();
  if (/^A5-001A\b/.test(num)) return false;
  if (SCHEDULE_RE.test(title)) return false;
  if (FLOOR_PLAN_RE.test(title)) return true;
  if (/^(A2-|A5-|A6-)/.test(num)) return true;
  return false;
}

export function classifyGenCategory(entry, indexed = null) {
  const num = numOf(entry);
  const title = titleOf(entry, indexed).toUpperCase();
  if (isFloorPlanSheet(entry, indexed)) return null;

  if (/^A5-001A\b/.test(num) || SCHEDULE_RE.test(title)) return "schedules";
  if (/^(A3-|A4-)/.test(num) || ELEV_SEC_RE.test(title)) return "elev_sec";
  if (/^A1-/.test(num) || SITE_RE.test(title)) return "site";
  if (/^(A7-|A8-|A9-|STR-02-|STR-03-)/.test(num) || DETAIL_RE.test(title)) return "details";
  return null;
}

function parseFloorToken(text) {
  const s = String(text || "").toUpperCase();
  if (!s.trim()) return null;

  if (/\b(ATAP|ROOF|LT\.?\s*ATAP)\b/.test(s)) {
    return { id: "RF", code: "RF", name: "Roof (Atap)", order: 900 };
  }
  if (/\b(MEP\s*ROOM|LANTAI\s*MEP|MEP\s*FLOOR)\b/.test(s)) {
    return { id: "MEP", code: "MEP", name: "MEP Floor", order: 800 };
  }
  if (/\b(MEZZANIN[E]?|MEZANIN|MEZZ)\b/.test(s)) {
    return { id: "MZ", code: "MZ", name: "Mezzanine", order: 700 };
  }
  const numMatch = s.match(/(?:LANTAI|LT\.?|LEVEL|LVL|FLOOR)\s*(\d{1,2})\b/)
    || s.match(/\b(\d{1,2})(?:ST|ND|RD|TH)\s*FLOOR\b/)
    || s.match(/\bL(\d{1,2})\b/);
  if (numMatch) {
    const n = parseInt(numMatch[1], 10);
    if (Number.isFinite(n) && n >= 1 && n <= 99) {
      return { id: `L${n}`, code: `L${n}`, name: `Level ${n} (Lantai ${n})`, order: 100 + n * 10 };
    }
  }
  if (/\b(LOWER\s*GROUND|(?:LANTAI|LT\.?)\s*LG|LG)\b/.test(s)) {
    return { id: "LG", code: "LG", name: "Lower Ground (LG)", order: 80 };
  }
  if (/\b(SEMI\s*BASEMENT|SB)\b/.test(s)) {
    return { id: "SB", code: "SB", name: "Semi Basement", order: 70 };
  }
  const bMatch = s.match(/\bBASEMENT\s*(\d)?\b/) || s.match(/\bB(\d)\b/);
  if (bMatch) {
    const n = bMatch[1] ? parseInt(bMatch[1], 10) : 1;
    return { id: `B${n}`, code: `B${n}`, name: `Basement ${n}`, order: 60 - n * 10 };
  }
  if (/\b(GROUND\s*FLOOR|LOBBY|LANTAI\s*DASAR|GF)\b/.test(s)) {
    return { id: "GF", code: "GF", name: "Ground Floor", order: 100 };
  }
  return null;
}

export function classifyFloor(entry, indexed = null) {
  const genGroup = classifyGenCategory(entry, indexed);
  if (genGroup) {
    return { id: "GEN", code: "GEN", name: "General & Reference", order: -1000, genGroup };
  }

  const title = titleOf(entry, indexed);
  const num = numOf(entry);
  const explicitLevel = `${entry?.level || ""} ${indexed?.level || ""}`.trim();

  // Prefer explicit title/number floor tokens before generic fallback level labels
  // (e.g. a structural sheet whose sheet_levels defaulted to "Ground Floor" but title says "LANTAI 2").
  const parsed = parseFloorToken(title) || parseFloorToken(num) || parseFloorToken(explicitLevel);
  if (parsed) return { ...parsed, genGroup: null };

  return { id: "GEN", code: "GEN", name: "General & Reference", order: -1000, genGroup: "details" };
}

export function buildFloorNavModel({
  sheetEntries = [],
  indexedByKey = {},
  shapes = [],
  activeKey = "",
  isSuggestion = (s) => !!(s && s.origin && s.origin.reviewed === false),
} = {}) {
  const keptBySheet = new Map();
  const sugBySheet = new Map();
  for (const s of shapes || []) {
    const sid = s?.sheet_id || "";
    if (!sid) continue;
    if (isSuggestion(s)) sugBySheet.set(sid, (sugBySheet.get(sid) || 0) + 1);
    else keptBySheet.set(sid, (keptBySheet.get(sid) || 0) + 1);
  }

  const floorMap = new Map();
  const seenDiscs = new Set();
  let activeFloorId = "";

  for (const entry of sheetEntries || []) {
    const key = entry.key;
    const indexed = indexedByKey[key] || null;
    const discId = classifyDiscipline(entry, indexed);
    const discMeta = DISCIPLINES[discId] || DISCIPLINES.other;
    seenDiscs.add(discId);

    const floor = classifyFloor(entry, indexed);
    const keptCount = keptBySheet.get(key) || 0;
    const suggestedCount = sugBySheet.get(key) || 0;

    if (!floorMap.has(floor.id)) {
      floorMap.set(floor.id, {
        id: floor.id,
        code: floor.code,
        name: floor.name,
        order: floor.order,
        sheets: [],
        suggestedCount: 0,
        keptCount: 0,
      });
    }
    const bucket = floorMap.get(floor.id);
    bucket.suggestedCount += suggestedCount;
    bucket.keptCount += keptCount;
    bucket.sheets.push({
      key,
      number: entry.number || "",
      title: entry.title || entry.full || key,
      full: entry.full || entry.title || key,
      discipline: discId,
      discMeta,
      genGroup: floor.genGroup || null,
      suggestedCount,
      keptCount,
      unscaled: !!entry.unscaled,
    });

    if (key === activeKey) activeFloorId = floor.id;
  }

  const floors = [...floorMap.values()].sort((a, b) => b.order - a.order || a.code.localeCompare(b.code));
  for (const fl of floors) {
    fl.sheets.sort((a, b) => {
      const doff = (a.discMeta.order || 99) - (b.discMeta.order || 99);
      if (doff !== 0) return doff;
      const ak = a.number || a.title || a.key;
      const bk = b.number || b.title || b.key;
      return String(ak).localeCompare(String(bk), undefined, { numeric: true, sensitivity: "base" });
    });
  }

  const disciplines = DISC_ORDER.filter((d) => seenDiscs.has(d.id));
  return { floors, disciplines, activeFloorId, totalSheets: (sheetEntries || []).length };
}
