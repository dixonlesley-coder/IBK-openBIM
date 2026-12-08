// Engineered MEP API client + shared domain metadata (services, components, fixtures, rooms, standards).
import { authHeaders, authedFetch } from "../../authToken.js";
import { errorMessage } from "../../api.js";
import { downloadFilename, safeFilename } from "../../lib/downloadFilename.js";

async function mepJson(path, opts = {}) {
  const res = await authedFetch(`/api${path}`, {
    ...opts,
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const err = new Error(errorMessage(body.detail, `${res.status} ${res.statusText}`));
    err.status = res.status;
    err.detail = body.detail;
    throw err;
  }
  return res.json();
}

async function mepUpload(path, formData) {
  const h = await authHeaders();
  const headers = h.Authorization ? { Authorization: h.Authorization } : {};
  const res = await authedFetch(`/api${path}`, { method: "POST", body: formData, headers });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const err = new Error(errorMessage(body.detail, `${res.status} ${res.statusText}`));
    err.status = res.status;
    err.detail = body.detail;
    throw err;
  }
  return res.json();
}

async function mepDownload(path, fallbackName) {
  const res = await authedFetch(`/api${path}`);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const err = new Error(errorMessage(body.detail, `${res.status} ${res.statusText}`));
    err.status = res.status;
    err.detail = body.detail;
    throw err;
  }
  const blob = await res.blob();
  const cd = res.headers.get("Content-Disposition") || "";
  const name = downloadFilename(cd, fallbackName);
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = safeFilename(name);
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
  return { name };
}

export const mepApi = {
  listSuites: () => mepJson("/mep/suites"),
  getModel: (projectId) => mepJson(`/projects/${encodeURIComponent(projectId)}/mep`),
  putModel: (projectId, body) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  importMechx: (projectId, fileOrJson, opts = {}) => {
    if (typeof File !== "undefined" && fileOrJson instanceof File) {
      const fd = new FormData();
      fd.append("file", fileOrJson);
      for (const [k, v] of Object.entries(opts)) {
        if (v !== undefined && v !== null) fd.append(k, String(v));
      }
      return mepUpload(`/projects/${encodeURIComponent(projectId)}/mep/import-mechx`, fd);
    }
    return mepJson(`/projects/${encodeURIComponent(projectId)}/mep/import-mechx`, {
      method: "POST",
      body: JSON.stringify({ mechx: fileOrJson, ...opts }),
    });
  },
  downloadMechx: (projectId, name = "project.mechx") =>
    mepDownload(`/projects/${encodeURIComponent(projectId)}/mep/export-mechx`, name),
  solve: (projectId, body = {}) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep/solve`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  syncDuties: (projectId, expectedRev) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep/sync-duties`, {
      method: "POST",
      body: JSON.stringify(expectedRev != null ? { expected_rev: expectedRev } : {}),
    }),
  seedFromTakeoff: (projectId, body = {}) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep/seed-from-takeoff`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  pushEstimate: (projectId, propose = false) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep/push-estimate`, {
      method: "POST",
      body: JSON.stringify({ propose: !!propose }),
    }),
  importPricelist: (projectId, body) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep/import-pricelist`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  downloadCalcReport: (projectId, format = "md", lang = "bilingual") =>
    mepDownload(
      `/projects/${encodeURIComponent(projectId)}/mep/export/calc-report?format=${encodeURIComponent(format)}&lang=${encodeURIComponent(lang)}`,
      `calc-report.${format}`,
    ),
  importArchIfc: (projectId, file) => {
    const fd = new FormData();
    fd.append("file", file);
    return mepUpload(`/projects/${encodeURIComponent(projectId)}/mep/ifc/import-arch`, fd);
  },
  importMepIfc: (projectId, file) => {
    const fd = new FormData();
    fd.append("file", file);
    return mepUpload(`/projects/${encodeURIComponent(projectId)}/mep/ifc/import-mep`, fd);
  },
  downloadExportIfc: (projectId, name = "engineered-mep.ifc") =>
    mepDownload(`/projects/${encodeURIComponent(projectId)}/mep/ifc/export`, name),
  getIfcStoreys: (projectId) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep/ifc/storeys`),
  runClashes: (projectId, body = {}) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep/clashes`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  straightenRuns: (projectId, body = {}) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep/actions/straighten`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  autoPlaceTerminals: (projectId, roomId, expectedRev) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep/actions/auto-place-terminals`, {
      method: "POST",
      body: JSON.stringify({
        room_id: roomId,
        ...(expectedRev != null ? { expected_rev: expectedRev } : {}),
      }),
    }),
  duplicateFloor: (projectId, body = {}) =>
    mepJson(`/projects/${encodeURIComponent(projectId)}/mep/actions/duplicate-floor`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
};

// Lightweight pub/sub bridge so useMepCanvas shares straighten preview/confirm state
// with MepCanvasToolbar and MepCanvasSvg without altering TakeoffCanvas props.
let _bridgeState = {
  straightenPreview: null,
  previewStraighten: null,
  applyStraighten: null,
  cancelStraighten: null,
};
const _bridgeListeners = new Set();

export const mepActionBridge = {
  getSnapshot: () => _bridgeState,
  subscribe: (fn) => {
    _bridgeListeners.add(fn);
    return () => _bridgeListeners.delete(fn);
  },
  publish: (next) => {
    _bridgeState = { ..._bridgeState, ...next };
    for (const fn of _bridgeListeners) fn();
  },
};

// Exact iSystem 10-service visual spec (mirrors lib/ui/canvas/service_style.dart).
export const MEP_SERVICES = [
  { id: "coldWater", code: "CW", label: "Cold water", discipline: "plumbing", color: "#1E4FC4", dash: null, isAir: false },
  { id: "hotWater", code: "HW", label: "Hot water", discipline: "plumbing", color: "#E5673A", dash: null, isAir: false },
  { id: "drainage", code: "SAN", label: "Drainage", discipline: "plumbing", color: "#8A6D3B", dash: null, isAir: false },
  { id: "vent", code: "V", label: "Vent", discipline: "plumbing", color: "#2BB6A3", dash: [6, 4], isAir: false },
  { id: "rainwater", code: "RW", label: "Rainwater", discipline: "plumbing", color: "#3AA0E5", dash: null, isAir: false },
  { id: "duct", code: "SA", label: "Supply air", discipline: "hvac", color: "#8A7BD8", dash: null, isAir: true },
  { id: "returnAir", code: "RA", label: "Return air", discipline: "hvac", color: "#6F8FC0", dash: [6, 4], isAir: true },
  { id: "exhaust", code: "EA", label: "Exhaust air", discipline: "hvac", color: "#5B6470", dash: null, isAir: true },
  { id: "fireSprinkler", code: "SP", label: "Fire sprinkler", discipline: "fire", color: "#D93838", dash: [10, 3, 2, 3], isAir: false },
  { id: "fireHydrant", code: "FH", label: "Fire hydrant", discipline: "fire", color: "#B02525", dash: [10, 3, 2, 3], isAir: false },
];

export const SERVICE_BY_ID = Object.fromEntries(MEP_SERVICES.map((s) => [s.id, s]));

export const DISCIPLINES = [
  { id: "plumbing", label: "Plumbing" },
  { id: "fire", label: "Fire" },
  { id: "hvac", label: "HVAC" },
  { id: "electrical", label: "Electrical" },
];

export const NODE_COMPONENTS = [
  { id: "pump", label: "Pump", group: "plumbing", short: "P" },
  { id: "boosterSet", label: "Booster pump set", group: "plumbing", short: "BP" },
  { id: "roofTank", label: "Roof tank", group: "plumbing", short: "RT" },
  { id: "groundTank", label: "Ground tank", group: "plumbing", short: "GT" },
  { id: "waterMeter", label: "Water meter", group: "plumbing", short: "WM" },
  { id: "waterHeater", label: "Water heater", group: "plumbing", short: "WH" },
  { id: "expansionTank", label: "Expansion tank", group: "plumbing", short: "ET" },
  { id: "gateValve", label: "Gate valve", group: "plumbing", short: "GV" },
  { id: "checkValve", label: "Check valve", group: "plumbing", short: "CV" },
  { id: "prv", label: "PRV", group: "plumbing", short: "PRV" },
  { id: "balancingValve", label: "Balancing valve", group: "plumbing", short: "BV" },
  { id: "strainer", label: "Y-strainer", group: "plumbing", short: "STR" },
  { id: "airVent", label: "Air vent", group: "plumbing", short: "AV" },
  { id: "floorDrain", label: "Floor drain", group: "plumbing", short: "FD" },
  { id: "cleanout", label: "Cleanout", group: "plumbing", short: "CO" },
  { id: "roofDrain", label: "Roof drain", group: "plumbing", short: "RD" },
  { id: "sprinklerHead", label: "Sprinkler head", group: "fire", short: "SP" },
  { id: "hydrantBox", label: "Hydrant box", group: "fire", short: "HB" },
  { id: "hoseReel", label: "Hose reel", group: "fire", short: "HR" },
  { id: "fireExtinguisher", label: "Fire extinguisher", group: "fire", short: "FE" },
  { id: "fireDeptConnection", label: "Siamese FDC", group: "fire", short: "FDC" },
  { id: "pillarHydrant", label: "Pillar hydrant", group: "fire", short: "PH" },
  { id: "ahu", label: "AHU", group: "hvac", short: "AHU" },
  { id: "fcu", label: "FCU", group: "hvac", short: "FCU" },
  { id: "supplyFan", label: "Supply fan", group: "hvac", short: "SF" },
  { id: "exhaustFan", label: "Exhaust fan", group: "hvac", short: "EF" },
  { id: "acCassette", label: "AC cassette", group: "hvac", short: "AC" },
  { id: "acSplitWall", label: "AC split wall", group: "hvac", short: "AC" },
  { id: "acDucted", label: "AC ducted", group: "hvac", short: "AC" },
  { id: "supplyDiffuser", label: "Supply diffuser", group: "hvac", short: "SD" },
  { id: "returnGrille", label: "Return grille", group: "hvac", short: "RG" },
  { id: "exhaustGrille", label: "Exhaust grille", group: "hvac", short: "EG" },
  { id: "linearDiffuser", label: "Linear diffuser", group: "hvac", short: "LD" },
  { id: "volumeDamper", label: "Volume damper", group: "hvac", short: "VD" },
  { id: "fireDamper", label: "Fire damper", group: "hvac", short: "FD" },
  { id: "motorizedDamper", label: "Motorized damper", group: "hvac", short: "MD" },
  { id: "vavBox", label: "VAV box", group: "hvac", short: "VAV" },
];

export const PLUMBING_FIXTURES = [
  { id: "waterClosetFlushTank", label: "WC (flush tank)", short: "WC" },
  { id: "waterClosetFlushValve", label: "WC (flush valve)", short: "WCV" },
  { id: "urinalFlushTank", label: "Urinal (tank)", short: "UR" },
  { id: "urinalFlushValve", label: "Urinal (valve)", short: "URV" },
  { id: "lavatory", label: "Lavatory", short: "LAV" },
  { id: "shower", label: "Shower", short: "SH" },
  { id: "bathtub", label: "Bathtub", short: "BT" },
  { id: "kitchenSink", label: "Kitchen sink", short: "KS" },
  { id: "serviceSink", label: "Service sink", short: "SS" },
  { id: "washingMachine", label: "Washing machine", short: "WM" },
  { id: "hoseBibb", label: "Hose bibb", short: "HB" },
  { id: "bidet", label: "Bidet", short: "BD" },
];

export const ROOM_TYPES = [
  { id: "office", label: "Office" },
  { id: "toilet", label: "Toilet / Restroom" },
  { id: "corridor", label: "Corridor" },
  { id: "lobby", label: "Lobby" },
  { id: "meetingRoom", label: "Meeting room" },
  { id: "bedroom", label: "Bedroom" },
  { id: "livingRoom", label: "Living room" },
  { id: "classroom", label: "Classroom" },
  { id: "retail", label: "Retail" },
  { id: "restaurant", label: "Restaurant" },
  { id: "serverRoom", label: "Server room" },
  { id: "commercialKitchen", label: "Commercial kitchen" },
  { id: "laboratory", label: "Laboratory" },
  { id: "hospitalWard", label: "Hospital ward" },
];

export const PIPE_PRODUCTS = [
  { id: "", label: "Auto (by service)" },
  { id: "ppr", label: "PPR PN16/PN20" },
  { id: "pvc", label: "PVC" },
  { id: "pvcAw", label: "PVC-AW" },
  { id: "pvcD", label: "PVC-D" },
  { id: "hdpe", label: "HDPE" },
  { id: "galvanizedIron", label: "Galvanized Iron (GI)" },
  { id: "blackSteelSch40", label: "Black Steel Sch 40" },
  { id: "blackSteelSch80", label: "Black Steel Sch 80" },
  { id: "castIron", label: "Cast Iron" },
  { id: "copper", label: "Copper" },
];

export const DUCT_PRODUCTS = [
  { id: "", label: "Auto (BJLS)" },
  { id: "bjls", label: "BJLS Galvanized" },
];

// i18n: translate values
export const MEP_CATALOG_LABELS = {
  coldWater: "Cold water",
  hotWater: "Hot water",
  drainage: "Drainage",
  vent: "Vent",
  rainwater: "Rainwater",
  duct: "Supply air",
  returnAir: "Return air",
  exhaust: "Exhaust air",
  fireSprinkler: "Fire sprinkler",
  fireHydrant: "Fire hydrant",
  plumbing: "Plumbing",
  fire: "Fire",
  hvac: "HVAC",
  electrical: "Electrical",
  pump: "Pump",
  boosterSet: "Booster pump set",
  roofTank: "Roof tank",
  groundTank: "Ground tank",
  waterMeter: "Water meter",
  waterHeater: "Water heater",
  expansionTank: "Expansion tank",
  gateValve: "Gate valve",
  checkValve: "Check valve",
  prv: "PRV",
  balancingValve: "Balancing valve",
  strainer: "Y-strainer",
  airVent: "Air vent",
  floorDrain: "Floor drain",
  cleanout: "Cleanout",
  roofDrain: "Roof drain",
  sprinklerHead: "Sprinkler head",
  hydrantBox: "Hydrant box",
  hoseReel: "Hose reel",
  fireExtinguisher: "Fire extinguisher",
  fireDeptConnection: "Siamese FDC",
  pillarHydrant: "Pillar hydrant",
  ahu: "AHU",
  fcu: "FCU",
  supplyFan: "Supply fan",
  exhaustFan: "Exhaust fan",
  acCassette: "AC cassette",
  acSplitWall: "AC split wall",
  acDucted: "AC ducted",
  supplyDiffuser: "Supply diffuser",
  returnGrille: "Return grille",
  exhaustGrille: "Exhaust grille",
  linearDiffuser: "Linear diffuser",
  volumeDamper: "Volume damper",
  fireDamper: "Fire damper",
  motorizedDamper: "Motorized damper",
  vavBox: "VAV box",
  waterClosetFlushTank: "WC (flush tank)",
  waterClosetFlushValve: "WC (flush valve)",
  urinalFlushTank: "Urinal (tank)",
  urinalFlushValve: "Urinal (valve)",
  lavatory: "Lavatory",
  shower: "Shower",
  bathtub: "Bathtub",
  kitchenSink: "Kitchen sink",
  serviceSink: "Service sink",
  washingMachine: "Washing machine",
  hoseBibb: "Hose bibb",
  bidet: "Bidet",
  office: "Office",
  toilet: "Toilet / Restroom",
  corridor: "Corridor",
  lobby: "Lobby",
  meetingRoom: "Meeting room",
  bedroom: "Bedroom",
  livingRoom: "Living room",
  classroom: "Classroom",
  retail: "Retail",
  restaurant: "Restaurant",
  serverRoom: "Server room",
  commercialKitchen: "Commercial kitchen",
  laboratory: "Laboratory",
  hospitalWard: "Hospital ward",
  pipeAuto: "Auto (by service)",
  ppr: "PPR PN16/PN20",
  pvc: "PVC",
  pvcAw: "PVC-AW",
  pvcD: "PVC-D",
  hdpe: "HDPE",
  galvanizedIron: "Galvanized Iron (GI)",
  blackSteelSch40: "Black Steel Sch 40",
  blackSteelSch80: "Black Steel Sch 80",
  castIron: "Cast Iron",
  copper: "Copper",
  ductAuto: "Auto (BJLS)",
  bjls: "BJLS Galvanized",
  tabBuilding: "Building & Standards",
  tabRiser: "Riser Schematic",
  tabSld: "Electrical SLD",
  tabIssues: "Design Issues & // VERIFY",
  riserAll: "All Systems",
  riserCw: "Clean Water",
  riserWw: "Waste & Vent",
  demandAuto: "Auto (by occupancy)",
  demandRes: "Residential (120 L/person/day)",
  demandOff: "Office (50 L/person/day)",
  demandHot: "Hotel (250 L/bed/day)",
  demandHosp: "Hospital (500 L/bed/day)",
  demandSch: "School (50 L/student/day)",
  demandRet: "Retail (30 L/m²/day)",
};

export function formatMepMoney(value, currency = "IDR") {
  const num = Number(value);
  if (!Number.isFinite(num)) return "—";
  const code = String(currency || "IDR").toUpperCase();
  if (code === "IDR") {
    const abs = Math.abs(num);
    const hasDec = Math.abs(abs - Math.round(abs)) > 0.005;
    const formatted = new Intl.NumberFormat("id-ID", {
      minimumFractionDigits: hasDec ? 2 : 0,
      maximumFractionDigits: hasDec ? 2 : 0,
    }).format(abs);
    return `${num < 0 ? "-" : ""}Rp ${formatted}`;
  }
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: code,
  }).format(num);
}

/** Floor elevation relative to ground_index (matching BuildingLevels.elevation_of). */
export function computeFloorElevations(floors = [], groundIndex = 0) {
  const gi = Math.max(0, Math.min(groundIndex || 0, Math.max(0, floors.length - 1)));
  const elevs = new Array(floors.length).fill(0);
  for (let i = gi + 1; i < floors.length; i++) {
    elevs[i] = elevs[i - 1] + (Number(floors[i - 1]?.height_m) || 3.5);
  }
  for (let i = gi - 1; i >= 0; i--) {
    elevs[i] = elevs[i + 1] - (Number(floors[i]?.height_m) || 3.5);
  }
  return elevs;
}
