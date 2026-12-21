"""AI Vision Architectural Detail-Finish Extraction, Multi-Surface Takeoff & 3D BIM Coverings.

Reads architectural finish detail sheets, interior elevations, reflected ceiling plans,
material schedules, and finish callouts using the user's signed-in Claude/Gemini AI
Vision session (with lossless CAD grounding hints), computes exact room/wall-band/opening
deducted surface areas, linear skirting runs, waterproofing upturns, and material volumes
(m³), and emits:
  - 3D BIM covering elements (`type="covering"`, `kind="covering"`) aligned in world SI meters
  - Takeoff Canvas conditions & shapes (`annotations.json`) for metric/imperial BOQ export
"""
from __future__ import annotations

import copy
import hashlib
import inspect
import json
import logging
import math
import re
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import polygonize, unary_union

import ai_features
import page_tools
import store
from collab.workspace import atomic_write
from export_units import M_PER_FT
from project_lock import project_write_lock

log = logging.getLogger("spline.detail_finishes")

SCHEMA_VERSION = "ibk-detail-finishes/1"
STORAGE_FILENAME = "detail_finishes.json"
CACHE_FILENAME = "detail_finishes_cache.json"

FT_PER_M = 1.0 / M_PER_FT
SQFT_PER_M2 = FT_PER_M * FT_PER_M

CATEGORIES: tuple[str, ...] = (
    "floor_ceramic",
    "floor_stone",
    "floor_wood_vinyl",
    "floor_epoxy",
    "wall_ceramic",
    "wall_paint",
    "wall_panel",
    "ceiling",
    "skirting",
    "waterproofing",
)

# Optional test/QA vision hook: (project_id, sheet_id, png_bytes, context=...) -> dict
# Production always routes through ai_features.vision_json("detail_finishes", ...).
VISION_CALLER: Callable[..., Any] | None = None

_CATEGORY_META: dict[str, dict[str, Any]] = {
    "floor_ceramic": {
        "surface": "floor",
        "unit": "m2",
        "thickness_mm": 40.0,
        "color_hex": "#e2d6c3",
        "waste_pct": 10.0,
        "trade": "flooring",
        "measure_kind": "area",
        "measure_role": "floor_area",
    },
    "floor_stone": {
        "surface": "floor",
        "unit": "m2",
        "thickness_mm": 50.0,
        "color_hex": "#d6d3d1",
        "waste_pct": 10.0,
        "trade": "flooring",
        "measure_kind": "area",
        "measure_role": "floor_area",
    },
    "floor_wood_vinyl": {
        "surface": "floor",
        "unit": "m2",
        "thickness_mm": 12.0,
        "color_hex": "#c89d6c",
        "waste_pct": 8.0,
        "trade": "flooring",
        "measure_kind": "area",
        "measure_role": "floor_area",
    },
    "floor_epoxy": {
        "surface": "floor",
        "unit": "m2",
        "thickness_mm": 3.0,
        "color_hex": "#94a3b8",
        "waste_pct": 5.0,
        "trade": "flooring",
        "measure_kind": "area",
        "measure_role": "floor_area",
    },
    "wall_ceramic": {
        "surface": "wall",
        "unit": "m2",
        "thickness_mm": 20.0,
        "color_hex": "#d9cfc1",
        "waste_pct": 10.0,
        "trade": "wall covering",
        "measure_kind": "area",
        "measure_role": "surface_area",
        "labor_class": "wall",
    },
    "wall_paint": {
        "surface": "wall",
        "unit": "m2",
        "thickness_mm": 1.0,
        "color_hex": "#e2e8f0",
        "waste_pct": 5.0,
        "trade": "paint",
        "measure_kind": "area",
        "measure_role": "surface_area",
    },
    "wall_panel": {
        "surface": "wall",
        "unit": "m2",
        "thickness_mm": 18.0,
        "color_hex": "#b07d4f",
        "waste_pct": 8.0,
        "trade": "wall covering",
        "measure_kind": "area",
        "measure_role": "surface_area",
    },
    "ceiling": {
        "surface": "ceiling",
        "unit": "m2",
        "thickness_mm": 12.0,
        "color_hex": "#f8fafc",
        "waste_pct": 8.0,
        "trade": "acoustical ceiling",
        "measure_kind": "area",
        "measure_role": "floor_area",
    },
    "skirting": {
        "surface": "skirting",
        "unit": "m",
        "thickness_mm": 15.0,
        "color_hex": "#8b5e3c",
        "waste_pct": 8.0,
        "trade": "skirting",
        "measure_kind": "linear",
        "measure_role": "linear",
    },
    "waterproofing": {
        "surface": "floor",
        "unit": "m2",
        "thickness_mm": 3.0,
        "color_hex": "#0ea5e9",
        "waste_pct": 10.0,
        "trade": "waterproofing",
        "measure_kind": "area",
        "measure_role": "floor_area",
    },
}

_DETAIL_PRIORITY_RE = re.compile(
    r"\b(?:FINISH(?:ES|ING)?|MATERIAL|INTERIOR|ELEVATION|ELEVATIONS|TAMPAK|SECTION|POTONGAN|"
    r"DETAIL|RCP|REFLECTED|CEILING|PLAFON|DADO|WAINSCOT|WATERPROOF|SKIRTING|PLINT|"
    r"SCHEDULE|DAFTAR\s+MATERIAL|TOILET|BATHROOM|KAMAR\s*MANDI|RENCANA\s+LANTAI|RENCANA\s+PLAFON)\b",
    re.I,
)
_PLAN_HINT_RE = re.compile(
    r"\b(?:FLOOR\s*PLAN|DENAH|LAYOUT|UNIT\s*PLAN|PLAN|LANTAI|LT\.?\s*\d|GROUND)\b",
    re.I,
)
_NON_ARCH_RE = re.compile(
    r"\b(?:STRUCTUR\w*|STRUKTUR|REBAR|TULANGAN|PEMBESIAN|KOLOM|BALOK|PONDASI|PILE\s*CAP|"
    r"PLUMBING|SANITARY|HVAC|MECHANICAL|DUCTING|ELECTRICAL|LIGHTING\s+PANEL|SINGLE\s*LINE|"
    r"SPRINKLER|HYDRANT|RISER|ISOMETRIC|SITE\s*PLAN|TOPOGRAPHY)\b",
    re.I,
)
_NON_PLAN_SHEET_RE = re.compile(
    r"\b(?:SECTIONS?|POTONGAN|ELEVATIONS?|TAMPAK|DETAILS?|SCHEDULES?|DAFTAR|LEGENDS?|COVERS?|NOTES|INDEX)\b",
    re.I,
)
_DOOR_BLOCK_RE = re.compile(r"(?:^|[-_\s])(?:DOOR|PINTU|DR|SWING|ENTRY|EXIT|D\d+|P\d+|PJ\d+)(?:$|[-_\s\d])", re.I)
_WINDOW_BLOCK_RE = re.compile(r"(?:^|[-_\s])(?:WIN(?:DOW)?|JENDELA|GLAZ\w*|BV|BOVEN|LOUV(?:ER|RE)|W\d+|J\d+)(?:$|[-_\s\d])", re.I)
_BOVEN_RE = re.compile(r"\b(?:BV|BOVEN|HIGH\s*WIN|TRANSOM)\b", re.I)
_WALL_LAYER_RE = re.compile(
    r"(?:^|[-_\s])(?:A[-_]?WALL|WALL|DINDING|PART(?:ITION)?|MASONRY|BATA|ARS[-_]?DINDING|ARCH[-_]?WALL)",
    re.I,
)
_ROOM_LAYER_RE = re.compile(
    r"(?:^|[-_\s])(?:ROOM|ROOMS|AREA|AREAS|SPACE|RUANG|FLOOR[-_]?ZONE|ZONE|FINISH[-_]?BOUNDARY)(?:$|[-_\s0-9])",
    re.I,
)
_IGNORE_LAYER_RE = re.compile(
    r"(?:^|[-_\s])(?:GRID|GRIDS|BORDER|TITLE|FRAME|TB|DIM|DIMS|DIMENSION|HATCH|ANNO|NOTE|NOTES|FURN|FURNITURE|SANITARY|FIXTURE)(?:$|[-_\s0-9])",
    re.I,
)
_DETAIL_LAYER_RE = re.compile(
    r"(?:^|[-_\s])(?:A[-_]?DETAIL|DETAIL|DETAILS|DETAIL[-_]?BOX|CALLOUT)(?:$|[-_\s0-9])",
    re.I,
)
_VOID_LABEL_RE = re.compile(r"\b(?:VOID|SHAFT|DUCT\s*(?:SHAFT|CHASE)|CHASE|RISER|STAIRWELL|ELEVATOR|LIFT\s*SHAFT|OPEN\s+TO\s+BELOW|HOLE)\b", re.I)
_VOID_ONLY_RE = re.compile(
    r"^\s*(?:VOID(?:\s+(?:AREA|SPACE|SHAFT|HOLE))?|SHAFT|DUCT\s*(?:SHAFT|CHASE)|CHASE|"
    r"(?:MECH|MEP|PIPE|ELEVATOR|LIFT)?\s*(?:SHAFT|RISER)|STAIRWELL|OPEN\s+TO\s+BELOW|HOLE)\s*(?:\d+[A-Z]?)?\s*$",
    re.I,
)
_STRUCTURED_TEXT_RE = re.compile(
    r"(?:^(?:MAT|ASSIGN|BAND)\||\|.*\||^z\s*=|\b(?:WALL\s+ELEVATION|FINISH\s+SCHEDULE|MATERIAL\s+LEGEND|SCALE\s*1\s*:)\b|^\s*DETAIL\s+1\s*:\s*\d+\b)",
    re.I,
)
_DETAIL_CALLOUT_TEXT_RE = re.compile(r"\bDETAIL\s+1\s*:\s*\d+\b", re.I)
_SKIP_TEXT_RE = re.compile(
    r"^(?:[A-Z]{1,2}\d{0,2}|[A-Z]{1,4}-\d{1,4}|[0-9]{1,5}(?:[.,][0-9]+)?(?:\s*(?:mm|cm|m|ft|'))?|"
    r"(?:FFL|SFL|TOC|TOS|SSL|EL(?:EV)?\.?|PEIL)\s*[:=]?\s*[+\-±]?\s*[\d.,]+.*|"
    r"D\d{1,3}[A-Z]?|W\d{1,3}[A-Z]?|P\d{1,3}[A-Z]?|J\d{1,3}[A-Z]?|"
    r"K\d{1,3}|B\d{1,3}|TB\d{1,3}|PC\d{1,3}|S\d{1,3}|1\s*:\s*\d+|N\.?T\.?S\.?)$",
    re.I,
)
_ROOM_TEXT_BOOST_RE = re.compile(
    r"\b(?:BATH(?:ROOM)?|OUTDOOR\s+BATH|TOILET|WC|RESTROOM|KAMAR\s*MANDI|BEDROOM|KAMAR\s*TIDUR|MASTER|"
    r"LIVING|VILLA\s+LIVING|RUANG\s*TAMU|RUANG\s*KELUARGA|DINING|KITCHEN|DAPUR|PANTRY|LOBBY|FOYER|"
    r"RECEPTION|BOARDROOM|SUITE|STUDIO|CORRIDOR|KORIDOR|HALL(?:WAY)?|OFFICE|OPEN\s+OFFICE|KANTOR|"
    r"MEETING|CONFERENCE|BALCONY|BALKON|TERRACE|TERAS|CLASSROOM|CLINIC|CAFE|MOSQUE|MUSHOLA|PRAYER|"
    r"WAREHOUSE|RUKO|TOKO|GARAGE|CARPORT|LAUNDRY|SERVICE|MAID|UTILITY|STORAGE|GUDANG)\b",
    re.I,
)

_FACE_ALIASES: dict[str, str] = {
    "ALL": "ALL",
    "*": "ALL",
    "N": "N",
    "NORTH": "N",
    "UTARA": "N",
    "S": "S",
    "SOUTH": "S",
    "SELATAN": "S",
    "E": "E",
    "EAST": "E",
    "TIMUR": "E",
    "W": "W",
    "WEST": "W",
    "BARAT": "W",
    "FEATURE": "FEATURE",
    "ACCENT": "FEATURE",
    "HEADBOARD": "FEATURE",
    "OTHER": "OTHER",
    "REMAINING": "OTHER",
    "REST": "OTHER",
}

_FALLBACK_ROOMS = frozenset({"ALL", "DEFAULT", "GENERAL", "*", "TYPICAL"})


# ── Numeric & Normalization Helpers ───────────────────────────────────────────


def _num(val: Any, default: float = 0.0) -> float:
    if isinstance(val, bool):
        return default
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _opt_num(val: Any) -> float | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _norm_hex(raw: Any, fallback: str = "#cbd5e1") -> str:
    s = str(raw or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
        return s.lower()
    if re.fullmatch(r"#[0-9a-fA-F]{3}", s):
        return ("#" + "".join(c * 2 for c in s[1:])).lower()
    if re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return ("#" + s).lower()
    return fallback


def _safe_id(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw or "")).strip("_")
    return cleaned or f"df_{uuid.uuid4().hex[:6]}"


def _infer_category(raw_cat: Any, surface: Any = "", name: str = "", code: str = "") -> str:
    c = str(raw_cat or "").strip().lower().replace("-", "_").replace(" ", "_")
    if c in CATEGORIES:
        return c
    alias_map = {
        "ceramic": "floor_ceramic",
        "tile": "floor_ceramic",
        "porcelain": "floor_ceramic",
        "stone": "floor_stone",
        "marble": "floor_stone",
        "granite": "floor_stone",
        "wood": "floor_wood_vinyl",
        "vinyl": "floor_wood_vinyl",
        "lvt": "floor_wood_vinyl",
        "parquet": "floor_wood_vinyl",
        "epoxy": "floor_epoxy",
        "paint": "wall_paint",
        "panel": "wall_panel",
        "wall_covering": "wall_panel",
        "wallcovering": "wall_panel",
        "wpc": "wall_panel",
        "plint": "skirting",
        "base": "skirting",
        "baseboard": "skirting",
        "membrane": "waterproofing",
    }
    if c in alias_map:
        return alias_map[c]

    blob = f"{surface} {name} {code}".lower()
    surf = str(surface or "").strip().lower()
    if any(k in blob for k in ("waterproof", "membrane", "wp-", "anti bocor", "pelapis kedap")):
        return "waterproofing"
    if any(k in blob for k in ("skirting", "plint", "baseboard", "wood base", "rubber base")):
        return "skirting"
    if surf == "ceiling" or any(k in blob for k in ("ceiling", "plafon", "gypsum", "clg", "act", "soffit")):
        return "ceiling"
    if surf == "wall" or any(k in blob for k in ("wall", "dinding", "dado", "wt-", "pt-", "wpc", "fluted", "panel", "cat ")):
        if any(k in blob for k in ("wpc", "fluted", "panel", "hpl", "acoustic", "slat", "wallpaper", "wallcovering")):
            return "wall_panel"
        if any(k in blob for k in ("tile", "keramik", "ceramic", "porcelain", "ht", "dado", "wt-")):
            return "wall_ceramic"
        return "wall_paint"
    if any(k in blob for k in ("epoxy", "polyurethane", "hardener")):
        return "floor_epoxy"
    if any(k in blob for k in ("wood", "parquet", "parket", "vinyl", "lvt", "vct", "spc", "laminate")):
        return "floor_wood_vinyl"
    if any(k in blob for k in ("marble", "marmer", "granit", "stone", "batu alam", "andesit", "terrazzo")):
        return "floor_stone"
    return "floor_ceramic"


def normalize_material(raw: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    code = str(raw.get("code") or raw.get("tag") or raw.get("finish_tag") or f"MAT-{index + 1}").strip().upper()
    name = str(raw.get("name") or raw.get("description") or code).strip()
    cat = _infer_category(raw.get("category"), raw.get("surface") or "", name, code)
    meta = _CATEGORY_META[cat]
    surface = str(raw.get("surface") or meta["surface"]).strip().lower()
    if surface not in ("floor", "wall", "ceiling", "skirting"):
        surface = meta["surface"]
    unit = str(raw.get("unit") or meta["unit"]).strip().lower().replace("²", "2")
    if unit not in ("m2", "m"):
        unit = meta["unit"]

    raw_thick = _opt_num(raw.get("thickness_mm"))
    if raw_thick is None and _opt_num(raw.get("thickness_m")) is not None:
        raw_thick = float(raw["thickness_m"]) * 1000.0
    thickness_mm = round(max(0.0, raw_thick if raw_thick is not None else float(meta["thickness_mm"])), 3)

    raw_waste = _opt_num(raw.get("waste_pct"))
    waste_pct = round(max(0.0, raw_waste if raw_waste is not None else float(meta["waste_pct"])), 2)

    bbox_raw = raw.get("bbox_norm") if raw.get("bbox_norm") is not None else raw.get("bbox")
    bbox_norm: list[float] | None = None
    if isinstance(bbox_raw, (list, tuple)) and len(bbox_raw) == 4:
        vals = [_opt_num(v) for v in bbox_raw]
        if all(v is not None for v in vals):
            bbox_norm = [round(max(0.0, min(1.0, float(v))), 5) for v in vals]

    return {
        "code": code,
        "name": name,
        "category": cat,
        "surface": surface,
        "unit": unit,
        "thickness_mm": thickness_mm,
        "color_hex": _norm_hex(raw.get("color_hex") or raw.get("color"), meta["color_hex"]),
        "waste_pct": waste_pct,
        "spec_notes": str(raw.get("spec_notes") or raw.get("notes") or "").strip(),
        "source_sheet": str(raw.get("source_sheet") or "").strip(),
        **({"bbox_norm": bbox_norm} if bbox_norm is not None else {}),
        "manual_edit": bool(raw.get("manual_edit", False)),
    }


def _normalize_faces(raw_faces: Any) -> list[str]:
    if not raw_faces:
        return ["ALL"]
    if isinstance(raw_faces, str):
        items = [x.strip() for x in re.split(r"[,;/|]+", raw_faces) if x.strip()]
    elif isinstance(raw_faces, (list, tuple, set)):
        items = [str(x or "").strip() for x in raw_faces if str(x or "").strip()]
    else:
        return ["ALL"]
    out: list[str] = []
    for item in items:
        mapped = _FACE_ALIASES.get(item.upper(), item.upper())
        if mapped not in out:
            out.append(mapped)
    return out or ["ALL"]


def normalize_assignment(raw: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    aid = str(raw.get("id") or f"asgn_{index + 1}").strip()
    room_match = str(raw.get("room_match") or raw.get("room") or "ALL").strip()
    aliases_raw = raw.get("room_aliases") or []
    if isinstance(aliases_raw, str):
        aliases_raw = [x.strip() for x in aliases_raw.split(",") if x.strip()]
    room_aliases = list(dict.fromkeys(str(a).strip() for a in aliases_raw if str(a or "").strip()))

    ceil_h_raw = _opt_num(raw.get("ceiling_height_m"))
    ceiling_height_m = round(max(0.5, ceil_h_raw if ceil_h_raw is not None else 2.8), 4)
    riser_raw = _opt_num(raw.get("drop_ceiling_riser_m"))
    drop_ceiling_riser_m = round(max(0.0, riser_raw if riser_raw is not None else 0.0), 4)

    bands_out: list[dict[str, Any]] = []
    for wb in raw.get("wall_bands") or []:
        if not isinstance(wb, Mapping):
            continue
        bcode = str(wb.get("code") or wb.get("material_code") or "").strip().upper()
        if not bcode:
            continue
        z0 = round(max(0.0, _num(wb.get("z_from_m"), 0.0)), 4)
        z1_raw = _opt_num(wb.get("z_to_m"))
        z1 = round(z1_raw if (z1_raw is not None and z1_raw > z0) else max(z0 + 0.1, ceiling_height_m), 4)
        bands_out.append({
            "code": bcode,
            "z_from_m": z0,
            "z_to_m": z1,
            "faces": _normalize_faces(wb.get("faces")),
        })

    skirting_code = str(raw.get("skirting_code") or "").strip().upper() or None
    sk_h_raw = _opt_num(raw.get("skirting_height_m"))
    if skirting_code and (sk_h_raw is None or sk_h_raw <= 0.0):
        skirting_height_m = 0.1
    else:
        skirting_height_m = round(max(0.0, sk_h_raw or 0.0), 4)

    wp_code = str(raw.get("waterproofing_code") or "").strip().upper() or None
    wp_up_raw = _opt_num(raw.get("waterproofing_upturn_m"))
    waterproofing_upturn_m = round(max(0.0, wp_up_raw if wp_up_raw is not None else (0.3 if wp_code else 0.0)), 4)

    floor_code = str(raw.get("floor_code") or "").strip().upper() or None
    ceiling_code = str(raw.get("ceiling_code") or "").strip().upper() or None

    conf_raw = _opt_num(raw.get("confidence"))
    confidence = round(max(0.0, min(1.0, conf_raw if conf_raw is not None else 0.9)), 3)

    return {
        "id": aid,
        "room_match": room_match,
        "room_aliases": room_aliases,
        "floor_code": floor_code,
        "ceiling_code": ceiling_code,
        "ceiling_height_m": ceiling_height_m,
        "drop_ceiling_riser_m": drop_ceiling_riser_m,
        "wall_bands": bands_out,
        "skirting_code": skirting_code,
        "skirting_height_m": skirting_height_m,
        "waterproofing_code": wp_code,
        "waterproofing_upturn_m": waterproofing_upturn_m,
        "source_sheet": str(raw.get("source_sheet") or "").strip(),
        "confidence": confidence,
        "manual_edit": bool(raw.get("manual_edit", False)),
    }


def default_doc() -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "status": "idle",
        "sign_in_url": ai_features.SIGN_IN_URL,
        "provider": "",
        "updated_at": "",
        "sheets_scanned": [],
        "materials": [],
        "assignments": [],
        "applied_summary": {
            "rooms_matched": 0,
            "rooms_total": 0,
            "coverings_count": 0,
            "takeoff_shapes_count": 0,
            "totals_by_material": [],
        },
    }


def normalize_doc(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    base = default_doc()
    if not isinstance(raw, Mapping):
        return base

    mats: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for idx, m in enumerate(raw.get("materials") or []):
        if not isinstance(m, Mapping):
            continue
        nm = normalize_material(m, idx)
        if nm["code"] in seen_codes:
            continue
        seen_codes.add(nm["code"])
        mats.append(nm)

    assigns: list[dict[str, Any]] = []
    seen_aids: set[str] = set()
    for idx, a in enumerate(raw.get("assignments") or []):
        if not isinstance(a, Mapping):
            continue
        na = normalize_assignment(a, idx)
        if na["id"] in seen_aids:
            na["id"] = f"{na['id']}_{idx + 1}"
        seen_aids.add(na["id"])
        assigns.append(na)

    status = str(raw.get("status") or base["status"]).strip().lower()
    if status not in ("idle", "ready", "sign_in_required", "running", "error", "manual"):
        status = "ready" if (mats or assigns) else "idle"

    summary = raw.get("applied_summary")
    if not isinstance(summary, Mapping):
        summary = base["applied_summary"]

    out: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "status": status,
        "sign_in_url": str(raw.get("sign_in_url") or ai_features.SIGN_IN_URL),
        "provider": str(raw.get("provider") or "").strip().lower(),
        "updated_at": str(raw.get("updated_at") or ""),
        "sheets_scanned": [str(s) for s in (raw.get("sheets_scanned") or []) if str(s or "").strip()],
        "materials": mats,
        "assignments": assigns,
        "applied_summary": {
            "rooms_matched": int(summary.get("rooms_matched") or 0),
            "rooms_total": int(summary.get("rooms_total") or 0),
            "coverings_count": int(summary.get("coverings_count") or 0),
            "takeoff_shapes_count": int(summary.get("takeoff_shapes_count") or 0),
            "totals_by_material": list(summary.get("totals_by_material") or []),
        },
    }
    if raw.get("error"):
        out["error"] = str(raw["error"])
    return out


# ── Storage ───────────────────────────────────────────────────────────────────


def _doc_path(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / STORAGE_FILENAME


def _cache_path(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / CACHE_FILENAME


def load_detail_finishes(project_id: str) -> dict[str, Any]:
    """Load and normalize ``PROJECTS_DIR/<project_id>/detail_finishes.json``."""
    p = _doc_path(project_id)
    if not p.is_file():
        return default_doc()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return normalize_doc(raw)
    except (OSError, ValueError):
        log.warning("detail_finishes: failed reading %s", p, exc_info=True)
        return default_doc()


def save_detail_finishes(project_id: str, doc: Mapping[str, Any]) -> dict[str, Any]:
    """Atomically normalize and save ``PROJECTS_DIR/<project_id>/detail_finishes.json``."""
    norm = normalize_doc(doc)
    if not norm.get("provider"):
        norm["provider"] = "manual" if (norm["materials"] or norm["assignments"]) else ""
    if norm["status"] == "idle" and (norm["materials"] or norm["assignments"]):
        norm["status"] = "manual"
    norm["updated_at"] = datetime.now(timezone.utc).isoformat()
    p = _doc_path(project_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    with project_write_lock(project_id):
        atomic_write(
            p,
            json.dumps(norm, indent=2, ensure_ascii=False).encode("utf-8"),
            before_replace=store.keep_previous_save,
        )
    return norm


def _load_vision_cache(project_id: str) -> dict[str, dict[str, Any]]:
    p = _cache_path(project_id)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return dict(raw) if isinstance(raw, Mapping) else {}
    except (OSError, ValueError):
        return {}


def _save_vision_cache(project_id: str, cache: Mapping[str, Any]) -> None:
    p = _cache_path(project_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    with project_write_lock(project_id):
        atomic_write(p, json.dumps(dict(cache), indent=2, ensure_ascii=False).encode("utf-8"))


# ── Sheet Selection & Vision Extraction ───────────────────────────────────────


def _superseded_source_names(project_id: str) -> set[str]:
    """Return filenames in ``project['source_files']`` marked ``superseded_by``."""
    rec = store.get_project(project_id) or {}
    out: set[str] = set()
    for sf in rec.get("source_files") or []:
        if isinstance(sf, Mapping) and (sf.get("superseded_by") or sf.get("superseded")):
            name = str(sf.get("name") or "").strip()
            if name:
                out.add(name)
    return out


def _discover_project_sheets(project_id: str) -> list[dict[str, Any]]:
    """Collect active sheets in the project from plan_index, annotations, and source files."""
    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    project_dir = store.PROJECTS_DIR / project_id
    src_dir = project_dir / "source"
    superseded = _superseded_source_names(project_id)

    def _add(sid: str, *, sheet_no: str = "", title: str = "", layout: str = "") -> None:
        if not sid:
            return
        pk = page_tools.parse_key(sid)
        if pk[0] in superseded:
            return
        cur = by_key.get(pk)
        if cur is None:
            by_key[pk] = {
                "sheet_id": sid,
                "file": pk[0],
                "page": pk[1],
                "sheet_no": sheet_no.strip(),
                "title": title.strip(),
                "layout": layout.strip(),
            }
        else:
            if sheet_no and not cur["sheet_no"]:
                cur["sheet_no"] = sheet_no.strip()
            if title and not cur["title"]:
                cur["title"] = title.strip()
            if layout and not cur["layout"]:
                cur["layout"] = layout.strip()

    try:
        import plan_index
        summ = plan_index.summary(project_id, sheets=True) or {}
        for sh in summ.get("sheets") or []:
            if isinstance(sh, Mapping) and not sh.get("superseded_by"):
                _add(
                    str(sh.get("sheet_id") or sh.get("key") or ""),
                    sheet_no=str(sh.get("sheet_no") or ""),
                    title=str(sh.get("title") or ""),
                )
    except Exception:  # noqa: BLE001
        pass

    try:
        import main as _main
        with project_write_lock(project_id), _main._ANN_LOCK:
            ann = _main._read_annotations(project_id)
        for sh in ann.get("sheets") or []:
            if isinstance(sh, Mapping) and sh.get("sheet_id"):
                _add(str(sh["sheet_id"]), title=str(sh.get("label") or sh.get("page_label") or ""))
    except Exception:  # noqa: BLE001
        pass

    if src_dir.is_dir():
        for cad_f in sorted(src_dir.glob("*.cad")):
            if cad_f.name in superseded:
                continue
            try:
                import cad_scene
                manifest = cad_scene.read_cad_manifest(src_dir, cad_f.name)
                for row in manifest.get("sheets") or []:
                    _add(
                        str(row.get("sheet_id") or ""),
                        sheet_no=str(row.get("sheet_no") or ""),
                        title=str(row.get("sheet_title") or ""),
                        layout=str(row.get("layout") or ""),
                    )
            except Exception:  # noqa: BLE001
                _add(cad_f.name)

        for pdf_f in sorted(src_dir.glob("*.pdf")):
            if pdf_f.name.startswith("ifc_storey_") or pdf_f.name in superseded:
                continue
            try:
                import pdfdoc
                with pdfdoc.open_pdf(pdf_f) as doc:
                    n_pages = max(1, len(doc))
            except Exception:  # noqa: BLE001
                n_pages = 1
            for pno in range(1, n_pages + 1):
                _add(page_tools.sheet_key(pdf_f.name, pno))

    return list(by_key.values())


def select_detail_sheets(
    project_id: str,
    sheet_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Select candidate detail/elevation/section/RCP/finish-schedule sheets (or explicit ``sheet_ids``)."""
    all_sheets = _discover_project_sheets(project_id)
    if sheet_ids:
        wanted = [str(s).strip() for s in sheet_ids if str(s).strip()]
        by_pk = {page_tools.parse_key(sh["sheet_id"]): sh for sh in all_sheets}
        selected: list[dict[str, Any]] = []
        seen_pk: set[tuple[str, int]] = set()
        for sid in wanted:
            pk = page_tools.parse_key(sid)
            if pk in seen_pk:
                continue
            seen_pk.add(pk)
            if pk in by_pk:
                selected.append(by_pk[pk])
            else:
                selected.append({"sheet_id": sid, "file": pk[0], "page": pk[1], "sheet_no": "", "title": "", "layout": ""})
        return selected

    src_dir = store.PROJECTS_DIR / project_id / "source"
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, sh in enumerate(all_sheets):
        sno = str(sh.get("sheet_no") or "").upper()
        title = str(sh.get("title") or "")
        layout = str(sh.get("layout") or "")
        fname = str(sh.get("file") or "")
        blob = f"{sno} {title} {layout} {fname}"
        score = 0

        if _DETAIL_PRIORITY_RE.search(blob):
            score += 50
        if re.match(r"^(?:A|AR|ID|AF|I)-?[2-9]\d{1,2}\b", sno):
            score += 35
        elif re.match(r"^(?:A|AR|ID|AF|I)-?1\d{1,2}\b", sno):
            score += 20
        if _PLAN_HINT_RE.search(blob):
            score += 15
        if _NON_ARCH_RE.search(blob) and not _DETAIL_PRIORITY_RE.search(blob):
            score -= 40

        # Peek CAD texts for finish material keywords on .cad sheets
        if fname.lower().endswith(".cad") and (src_dir / Path(fname).name).is_file():
            try:
                import cad_scene
                sc = cad_scene.load_cad_scene(src_dir, sh["sheet_id"])
                texts = " ".join(
                    str(e.get("text") or "")
                    for e in (sc.get("entities") or [])
                    if e.get("type") in ("TEXT", "MTEXT")
                )
                if _DETAIL_PRIORITY_RE.search(texts) or re.search(
                    r"\b(?:HT|WT|PT|WP|SK|CLG|WPC|KERAMIK|MARBLE|EPOXY|PLAFON|PLINT)\b", texts, re.I
                ):
                    score += 30
            except Exception:  # noqa: BLE001
                pass

        scored.append((score, -idx, sh))

    scored.sort(reverse=True)
    positive = [sh for sc, _neg, sh in scored if sc > 0]
    if positive:
        return positive[:12]
    return [sh for _sc, _neg, sh in scored[:8]]


def _sheet_sha256(project_id: str, sh: Mapping[str, Any]) -> str:
    src_dir = store.PROJECTS_DIR / project_id / "source"
    fname = Path(str(sh.get("file") or page_tools.parse_key(str(sh["sheet_id"]))[0])).name
    page_1 = int(sh.get("page") or page_tools.parse_key(str(sh["sheet_id"]))[1])
    path = src_dir / fname
    h = hashlib.sha256()
    if fname.lower().endswith(".cad"):
        try:
            import cad_scene
            sc_path = cad_scene.resolve_cad_sheet_path(src_dir, str(sh["sheet_id"]))
            h.update(sc_path.read_bytes())
            return f"cad:{page_1}:{h.hexdigest()}"
        except Exception:  # noqa: BLE001
            pass
    if path.is_file():
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return f"file:{page_1}:{h.hexdigest()}"
    return f"missing:{sh['sheet_id']}"


_DETAIL_FINISHES_SYSTEM = (
    "You are a senior architectural quantity surveyor and BIM specification analyst fluent in "
    "both English and Indonesian construction drawings (Denah, Potongan, Tampak, Detail Kamar Mandi / "
    "Toilet, Rencana Lantai & Plafon, Daftar Material / Finishing Schedule). Return ONLY valid JSON."
)

_DETAIL_FINISHES_PROMPT = """Analyze this architectural drawing / finish detail / elevation / RCP / schedule sheet.
Extract EVERY architectural finish material specification and room/zone surface assignment across ALL 10 categories:
  - floor_ceramic: Homogeneous Tile (HT), Keramik Lantai, Porcelain Tile + mortar/screed bed
  - floor_stone: Marble (Marmer), Granite, Andesit, Terrazzo, Batu Alam
  - floor_wood_vinyl: Parquet (Parket), Laminate, SPC, LVT, VCT, Vinyl Sheet, Wood Floor
  - floor_epoxy: Epoxy Flooring, Polyurethane Floor Coating, Floor Hardener
  - wall_ceramic: Keramik Dinding, Wall Tile, Dado Tile, Backsplash (note height band z_from_m..z_to_m!)
  - wall_paint: Cat Dinding (Interior/Eksterior/Weatherproof), Emulsion Paint, Skim Coat
  - wall_panel: WPC Fluted Wall Panel, HPL Cladding, Acoustic Wall Panel, Wood Slat, Wallcovering
  - ceiling: Plafon Gypsum, Plafon PVC, Acoustic Ceiling (ACT), Drop Ceiling / Cove / Riser
  - skirting: Plint Keramik, Plint Kayu, PVC / Rubber Skirting (note height in m, e.g. 0.10)
  - waterproofing: Waterproofing Membrane / Coating + wall upturn height (e.g. 0.30 m)

Return ONLY a valid JSON object with this exact schema:
{
  "materials": [
    {
      "code": "HT-1",
      "name": "Homogeneous Tile 60x60 Polished",
      "category": "floor_ceramic",
      "surface": "floor",
      "unit": "m2",
      "thickness_mm": 40.0,
      "color_hex": "#d9cfc1",
      "waste_pct": 10.0,
      "spec_notes": "600x600 polished porcelain + 30mm mortar bed",
      "bbox_norm": [0.1, 0.2, 0.4, 0.5]
    }
  ],
  "assignments": [
    {
      "id": "asgn_1",
      "room_match": "BATHROOM",
      "room_aliases": ["KAMAR MANDI", "TOILET", "WC"],
      "floor_code": "K-30",
      "ceiling_code": "CLG-WR",
      "ceiling_height_m": 2.6,
      "drop_ceiling_riser_m": 0.0,
      "wall_bands": [
        { "code": "WT-3060", "z_from_m": 0.0, "z_to_m": 2.4, "faces": ["ALL"] },
        { "code": "PT-WR", "z_from_m": 2.4, "z_to_m": 2.6, "faces": ["ALL"] }
      ],
      "skirting_code": null,
      "skirting_height_m": 0.0,
      "waterproofing_code": "WP-1",
      "waterproofing_upturn_m": 0.3,
      "confidence": 0.94
    }
  ]
}

Rules:
- Detect wet rooms from BOTH room names (Bathroom, Toilet, WC, Shower, Kamar Mandi, KM/WC) AND wet-area anti-slip ceramic floor finish tags (e.g., `30x30`, `K-30`, anti-slip/matte ceramic). Include interior toilet cubicle/partition walls (both faces) for wet-area wall tile when shown.
- Read vertical height bands carefully from sections/elevations (e.g. ceramic dado 0.0..2.4 m + upper paint 2.4..2.6 m or 3.0 m).
- Read feature/accent walls and stone cladding accurately into `faces`: use `["ACCENT"]`, `["FEATURE"]`, or the specific face (`["N"]`, `["S"]`, `["E"]`, `["W"]`) when only one feature wall is clad — never blindly emit `["ALL"]`.
- Exclude `VOID` / `OPEN TO BELOW` / stairwells / shafts from ceiling assignments.
- Always capture waterproofing + upturn height (`0.30 m` for wet rooms, `0.20 m` for roof/balcony) when shown or implied by wet-area or flat concrete roof deck (`DAK BETON` / `ATAP BETON`) details. NEVER apply roof waterproofing to pitched/metal roofing (`Spandek`, `Zyncalume`, `Galvalume`), and keep `Gravel / Drainage Cell` (`Batu Split + Drainage Cell`) and `Floor Hardener` as separate finish conditions — never conflate them with waterproofing.
- Convert cm/m dimensions consistently (thickness in mm, heights and risers in meters) and preserve exact printed units, thicknesses, and material dimensions in `spec_notes` (e.g. "600x600", "t=10mm").
- Distinguish architectural finish tags/callouts (e.g. `HT-1`, `K-30`, `WT-3060`, `PT-WR`, `CLG-1`, `PL-1`, `WP-1`) from structural rebar tags (`D16`, `Ø10-150`, `M8-150`), structural grid bubbles (`A`, `B`, `1`, `2`), and elevation markers (`±0.00`, `FFL +3.50`); DO NOT extract structural tags as finish materials.
- Ignore title block metadata, project stamps, revision tables, approval signatures, and general drafting boilerplate.
- If this sheet contains NO architectural finish schedules, room material tags, or detail specs, return {"materials": [], "assignments": []}.
"""


def _active_vision_provider_name() -> str:
    try:
        from agent_runtime import provider_settings
        model = str(provider_settings.model_for("detail_finishes") or "").lower()
        if "claude" in model:
            return "claude"
        import google_ai_account
        if google_ai_account.session_source() == "claude_cli":
            return "claude"
    except Exception:  # noqa: BLE001
        pass
    return "gemini"


def _invoke_vision_caller(
    project_id: str,
    sheet_id: str,
    png_bytes: bytes,
    context: dict[str, Any],
) -> Any:
    caller = VISION_CALLER
    assert caller is not None
    try:
        sig = inspect.signature(caller)
        if "context" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            return caller(project_id, sheet_id, png_bytes, context=context)
    except (ValueError, TypeError):
        pass
    return caller(project_id, sheet_id, png_bytes)


def extract_project_detail_finishes(
    project_id: str,
    *,
    sheet_ids: Sequence[str] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Run AI Vision detail-finish extraction across candidate architectural sheets with SHA-256 caching."""
    existing = load_detail_finishes(project_id)

    if VISION_CALLER is None and not ai_features.vision_available():
        out = {
            **existing,
            "schema": SCHEMA_VERSION,
            "status": "sign_in_required",
            "sign_in_url": ai_features.SIGN_IN_URL,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        p = _doc_path(project_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        with project_write_lock(project_id):
            atomic_write(p, json.dumps(out, indent=2, ensure_ascii=False).encode("utf-8"))
        return out

    targets = select_detail_sheets(project_id, sheet_ids=sheet_ids)
    cache = {} if force else _load_vision_cache(project_id)
    src_dir = store.PROJECTS_DIR / project_id / "source"

    import local_plan_indexer
    import sheet_image

    extracted_materials: list[dict[str, Any]] = []
    extracted_assignments: list[dict[str, Any]] = []
    scanned_sheets: list[str] = []
    errors: list[str] = []
    provider_used = _active_vision_provider_name() if VISION_CALLER is None else "gemini"
    slot_results: dict[int, dict[str, Any]] = {}
    uncached: list[tuple[int, Mapping[str, Any], str]] = []

    for idx_t, sh in enumerate(targets):
        sid = str(sh["sheet_id"])
        sha = _sheet_sha256(project_id, sh)
        cached_entry = cache.get(sid) if (not force and isinstance(cache.get(sid), Mapping)) else None
        if cached_entry and cached_entry.get("sha256") == sha:
            slot_results[idx_t] = {
                "kind": "cached",
                "sid": sid,
                "materials": list(cached_entry.get("materials") or []),
                "assignments": list(cached_entry.get("assignments") or []),
            }
        else:
            uncached.append((idx_t, sh, sha))

    def _scan_one_sheet(item: tuple[int, Mapping[str, Any], str]) -> tuple[int, dict[str, Any]]:
        idx_t, sh, sha = item
        sid = str(sh["sheet_id"])
        try:
            png_bytes, _img_meta = sheet_image.render_sheet_image(src_dir, sid, px=1800)
        except Exception as exc:  # noqa: BLE001
            log.warning("detail_finishes: failed rendering sheet %s (%s): %s", sid, project_id, exc)
            return idx_t, {"kind": "error", "error": f"{sid}: {exc}"}

        fname = Path(str(sh.get("file") or page_tools.parse_key(sid)[0])).name
        page_1 = int(sh.get("page") or page_tools.parse_key(sid)[1])
        cad_hints = local_plan_indexer._load_cad_grounding_hints(src_dir / fname, page_1)
        prompt = _DETAIL_FINISHES_PROMPT + cad_hints

        try:
            if VISION_CALLER is not None:
                ans = _invoke_vision_caller(
                    project_id,
                    sid,
                    png_bytes,
                    {
                        "sheet_id": sid,
                        "sheet_no": sh.get("sheet_no") or "",
                        "title": sh.get("title") or "",
                        "cad_hints": cad_hints,
                    },
                )
            else:
                ans = ai_features.vision_json(
                    "detail_finishes",
                    png_bytes,
                    "image/png",
                    prompt,
                    system=_DETAIL_FINISHES_SYSTEM,
                    max_tokens=6144,
                )
        except ai_features.AiSignInRequired:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("detail_finishes: AI vision call failed on %s (%s): %s", sid, project_id, exc)
            return idx_t, {"kind": "error", "error": f"{sid}: {exc}"}

        if not isinstance(ans, Mapping):
            return idx_t, {"kind": "skip"}
        return idx_t, {
            "kind": "ok",
            "sid": sid,
            "sha": sha,
            "provider": str(ans.get("provider") or "").strip().lower(),
            "materials": list(ans.get("materials") or []),
            "assignments": list(ans.get("assignments") or []),
        }

    sign_in_exc: ai_features.AiSignInRequired | None = None
    if uncached:
        max_w = ai_features.vision_concurrency(len(uncached), env_var="OTP_VISION_FINISHES_CONCURRENCY")
        with ThreadPoolExecutor(max_workers=max_w, thread_name_prefix="detail-finishes-vision") as pool:
            futs = [pool.submit(_scan_one_sheet, item) for item in uncached]
            try:
                for fut in as_completed(futs):
                    idx_t, res_t = fut.result()
                    slot_results[idx_t] = res_t
            except ai_features.AiSignInRequired as exc:
                sign_in_exc = exc
                for fut in futs:
                    fut.cancel()

    if sign_in_exc is not None:
        out = {
            **existing,
            "schema": SCHEMA_VERSION,
            "status": "sign_in_required",
            "sign_in_url": ai_features.SIGN_IN_URL,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        p = _doc_path(project_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        with project_write_lock(project_id):
            atomic_write(p, json.dumps(out, indent=2, ensure_ascii=False).encode("utf-8"))
        return out

    for idx_t in range(len(targets)):
        res_t = slot_results.get(idx_t)
        if not res_t or res_t.get("kind") == "skip":
            continue
        if res_t.get("kind") == "error":
            errors.append(str(res_t["error"]))
            continue
        sid = str(res_t["sid"])
        if res_t.get("kind") == "cached":
            scanned_sheets.append(sid)
            for m in res_t.get("materials") or []:
                if isinstance(m, Mapping):
                    extracted_materials.append(normalize_material({**m, "source_sheet": sid}, len(extracted_materials)))
            for a in res_t.get("assignments") or []:
                if isinstance(a, Mapping):
                    extracted_assignments.append(normalize_assignment({**a, "source_sheet": sid}, len(extracted_assignments)))
            continue
        if res_t.get("provider"):
            provider_used = str(res_t["provider"])
        raw_mats = [normalize_material({**m, "source_sheet": sid}, idx) for idx, m in enumerate(res_t.get("materials") or []) if isinstance(m, Mapping)]
        raw_asgns = [normalize_assignment({**a, "source_sheet": sid}, idx) for idx, a in enumerate(res_t.get("assignments") or []) if isinstance(a, Mapping)]
        scanned_sheets.append(sid)
        extracted_materials.extend(raw_mats)
        extracted_assignments.extend(raw_asgns)
        cache[sid] = {
            "sha256": str(res_t["sha"]),
            "scanned_at": datetime.now(timezone.utc).isoformat(),
            "materials": raw_mats,
            "assignments": raw_asgns,
        }

    if cache:
        _save_vision_cache(project_id, cache)

    if errors and not scanned_sheets:
        out = {
            **existing,
            "schema": SCHEMA_VERSION,
            "status": "error",
            "sign_in_url": ai_features.SIGN_IN_URL,
            "error": "; ".join(errors[:3]),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        p = _doc_path(project_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        with project_write_lock(project_id):
            atomic_write(p, json.dumps(out, indent=2, ensure_ascii=False).encode("utf-8"))
        return out

    # Merge preserving manual_edit=True materials & assignments
    mat_by_code: dict[str, dict[str, Any]] = {m["code"]: dict(m) for m in existing["materials"]}
    for item in extracted_materials:
        old = mat_by_code.get(item["code"])
        if old is None or (not old.get("manual_edit")):
            mat_by_code[item["code"]] = item

    asgn_list: list[dict[str, Any]] = []
    manual_by_match: dict[str, dict[str, Any]] = {}
    existing_by_match: dict[str, dict[str, Any]] = {}
    for a in existing["assignments"]:
        key = str(a["room_match"]).strip().upper()
        if a.get("manual_edit"):
            manual_by_match[key] = dict(a)
            asgn_list.append(dict(a))
        else:
            existing_by_match[key] = dict(a)

    seen_matches = set(manual_by_match.keys())
    for item in extracted_assignments:
        key = str(item["room_match"]).strip().upper()
        if key in manual_by_match:
            continue
        if key in seen_matches:
            # Avoid duplicate auto-extracted entries for the same room_match; keep higher confidence / newer
            prev_idx = next((i for i, x in enumerate(asgn_list) if str(x["room_match"]).strip().upper() == key), None)
            if prev_idx is not None and item["confidence"] >= asgn_list[prev_idx]["confidence"]:
                asgn_list[prev_idx] = {**item, "id": asgn_list[prev_idx]["id"]}
            continue
        seen_matches.add(key)
        old = existing_by_match.get(key)
        asgn_list.append({**item, "id": old["id"]} if old else item)

    # Preserve non-manual existing assignments from unscanned sheets when targeted scan ran
    if sheet_ids:
        for key, old in existing_by_match.items():
            if key not in seen_matches:
                asgn_list.append(old)
                seen_matches.add(key)

    merged_doc = normalize_doc({
        **existing,
        "schema": SCHEMA_VERSION,
        "status": "ready",
        "sign_in_url": ai_features.SIGN_IN_URL,
        "provider": provider_used,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "sheets_scanned": list(dict.fromkeys([*(existing["sheets_scanned"] if sheet_ids else []), *scanned_sheets])),
        "materials": list(mat_by_code.values()),
        "assignments": asgn_list,
    })
    merged_doc["status"] = "ready"
    p = _doc_path(project_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    with project_write_lock(project_id):
        atomic_write(
            p,
            json.dumps(merged_doc, indent=2, ensure_ascii=False).encode("utf-8"),
            before_replace=store.keep_previous_save,
        )
    return merged_doc


# ── Analytical Bulge Geometry & Coordinate Helpers ────────────────────────────


def _bulge_loop_signed_area(pts: Sequence[Sequence[float]]) -> float:
    """Exact analytical signed area of a closed bulge polyline (matching cadMetrics.js)."""
    n = len(pts)
    if n < 2:
        return 0.0
    area = 0.0
    for i in range(n):
        p1 = pts[i]
        p2 = pts[(i + 1) % n]
        x1, y1 = float(p1[0]), float(p1[1])
        x2, y2 = float(p2[0]), float(p2[1])
        area += 0.5 * (x1 * y2 - x2 * y1)
        b = float(p1[2]) if len(p1) >= 3 else 0.0
        if abs(b) > 1e-9:
            chord = math.hypot(x2 - x1, y2 - y1)
            if chord > 1e-9:
                theta = 4.0 * math.atan(b)
                sin_half = math.sin(abs(theta) * 0.5)
                if abs(sin_half) > 1e-9:
                    r = chord / (2.0 * sin_half)
                    area += 0.5 * r * r * (theta - math.sin(theta))
    return area


def _bulge_loop_length(pts: Sequence[Sequence[float]], closed: bool = True) -> float:
    """Exact arc-aware perimeter/length of a bulge polyline (matching cadMetrics.js)."""
    n = len(pts)
    if n < 2:
        return 0.0
    total = 0.0
    count = n if closed else (n - 1)
    for i in range(count):
        p1 = pts[i]
        p2 = pts[(i + 1) % n]
        x1, y1 = float(p1[0]), float(p1[1])
        x2, y2 = float(p2[0]), float(p2[1])
        chord = math.hypot(x2 - x1, y2 - y1)
        if chord <= 1e-12:
            continue
        b = float(p1[2]) if len(p1) >= 3 else 0.0
        if abs(b) > 1e-9:
            theta = abs(4.0 * math.atan(b))
            sin_half = math.sin(theta * 0.5)
            if abs(sin_half) > 1e-9:
                r = chord / (2.0 * sin_half)
                total += r * theta
                continue
        total += chord
    return total


def _resolve_sheet_transform(
    project_id: str,
    sheet_id: str,
    bim: Mapping[str, Any],
    ann: Mapping[str, Any],
    mechx: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], float, float]:
    """Return ``(alignment_dict, logical_w_px, logical_h_px)`` matching bim_builder.py."""
    import bim_builder

    al = bim_builder._resolve_sheet_alignment(project_id, sheet_id, bim, ann, mechx)
    w_px, h_px = bim_builder._sheet_size_px(project_id, sheet_id, mechx)
    return al, max(1.0, float(w_px)), max(1.0, float(h_px))


def _px_to_world_m(alignment: Mapping[str, Any], x_px: float, y_px: float) -> tuple[float, float]:
    import bim_levels
    wx, wy = bim_levels.sheet_px_to_world_m(alignment, x_px, y_px)
    return float(wx), float(wy)


def _world_m_to_norm(
    alignment: Mapping[str, Any],
    w_px: float,
    h_px: float,
    x_m: float,
    y_m: float,
) -> list[float]:
    import bim_levels
    px_x, px_y = bim_levels.world_m_to_sheet_px(alignment, x_m, y_m)
    nx = max(0.0, min(1.0, float(px_x) / max(1.0, w_px)))
    ny = max(0.0, min(1.0, float(px_y) / max(1.0, h_px)))
    return [round(nx, 6), round(ny, 6)]


def _world_m_to_cad_xy(
    alignment: Mapping[str, Any],
    w_px: float,
    h_px: float,
    frame: Mapping[str, Any],
    x_m: float,
    y_m: float,
) -> list[float]:
    import bim_levels
    px_x, px_y = bim_levels.world_m_to_sheet_px(alignment, x_m, y_m)
    nx = float(px_x) / max(1.0, w_px)
    ny = float(px_y) / max(1.0, h_px)
    fx0 = float(frame.get("minX") or 0.0)
    fy0 = float(frame.get("minY") or 0.0)
    fw = max(1e-9, float(frame.get("maxX") or 1.0) - fx0)
    fh = max(1e-9, float(frame.get("maxY") or 1.0) - fy0)
    return [round(fx0 + nx * fw, 6), round(fy0 + (1.0 - ny) * fh, 6)]


# ── Topological Wall Polygonization & Opening Projection ──────────────────────


def _snap_and_node_wall_segments(
    segments: Sequence[tuple[float, float, float, float]],
    snap_tol: float = 0.35,
) -> list[LineString]:
    """Snap near-touching wall endpoints (e.g. face-stopped T-junctions) and node all crossings."""
    pts_segs = [
        ((float(x1), float(y1)), (float(x2), float(y2)))
        for x1, y1, x2, y2 in segments
        if math.hypot(float(x2) - float(x1), float(y2) - float(y1)) >= 0.08
    ]
    if not pts_segs:
        return []

    # Collect unique endpoints first and snap within tol
    anchors: list[tuple[float, float]] = []

    def _snap_pt(p: tuple[float, float]) -> tuple[float, float]:
        for ax, ay in anchors:
            if math.hypot(p[0] - ax, p[1] - ay) <= snap_tol * 0.6:
                return (ax, ay)
        anchors.append(p)
        return p

    snapped: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for a, b in pts_segs:
        sa, sb = _snap_pt(a), _snap_pt(b)
        if math.hypot(sb[0] - sa[0], sb[1] - sa[1]) >= 0.08:
            snapped.append((sa, sb))

    # Snap free endpoints to interior of nearby perpendicular/other segments (T-junction closure)
    lines_initial = [LineString([a, b]) for a, b in snapped]
    extended: list[LineString] = []
    for idx, (a, b) in enumerate(snapped):
        na, nb = a, b
        for endpoint_idx, ep in enumerate((a, b)):
            pt_obj = Point(ep)
            best_d = snap_tol
            best_proj: tuple[float, float] | None = None
            for j, line_j in enumerate(lines_initial):
                if j == idx:
                    continue
                d = pt_obj.distance(line_j)
                if 1e-5 < d <= best_d:
                    proj_pt = line_j.interpolate(line_j.project(pt_obj))
                    best_d = d
                    best_proj = (float(proj_pt.x), float(proj_pt.y))
            if best_proj is not None:
                if endpoint_idx == 0:
                    na = best_proj
                else:
                    nb = best_proj
        if math.hypot(nb[0] - na[0], nb[1] - na[1]) >= 0.08:
            extended.append(LineString([na, nb]))

    if not extended:
        return []
    noded = unary_union(MultiLineString(extended))
    return [noded] if noded.geom_type == "LineString" else list(getattr(noded, "geoms", [noded]))


def _seg_match_score(
    ax1: float, ay1: float, ax2: float, ay2: float,
    bx1: float, by1: float, bx2: float, by2: float,
    perp_tol: float = 0.35,
) -> tuple[bool, float, float]:
    """Return ``(matched, perp_dist, overlap_m)`` between two segments."""
    adx, ady = ax2 - ax1, ay2 - ay1
    bdx, bdy = bx2 - bx1, by2 - by1
    la = math.hypot(adx, ady)
    lb = math.hypot(bdx, bdy)
    if la < 1e-4 or lb < 1e-4:
        return False, 1e9, 0.0
    ux, uy = adx / la, ady / la
    vx, vy = bdx / lb, bdy / lb
    if abs(ux * vx + uy * vy) < 0.95:
        return False, 1e9, 0.0

    # Perpendicular distance using midpoint of shorter or segment a
    t1 = (bx1 - ax1) * ux + (by1 - ay1) * uy
    t2 = (bx2 - ax1) * ux + (by2 - ay1) * uy
    lo, hi = max(0.0, min(t1, t2)), min(la, max(t1, t2))
    ov_m = max(0.0, hi - lo)
    if ov_m < min(0.25, 0.35 * min(la, lb)):
        return False, 1e9, 0.0

    mid_t = 0.5 * (lo + hi)
    mx_a = ax1 + mid_t * ux
    my_a = ay1 + mid_t * uy
    perp = abs((mx_a - bx1) * (-vy) + (my_a - by1) * vx)
    return perp <= perp_tol, perp, ov_m


def _resolve_opening_host_axes(
    walls_pool: Sequence[Mapping[str, Any]],
    floor_index: int,
    extra_openings: Sequence[Mapping[str, Any]],
    room_edges: Sequence[tuple[float, float, float, float]],
) -> dict[int, tuple[float, float, float]]:
    """Map each extra opening index -> ``(min_perp_m, host_ux, host_uy)`` so openings never bleed around corners."""
    candidates: list[tuple[float, float, float, float]] = [
        (float(w["x1_m"]), float(w["y1_m"]), float(w["x2_m"]), float(w["y2_m"]))
        for w in walls_pool
        if int(w.get("floor_index") or 0) == floor_index
    ]
    if not candidates:
        candidates = list(room_edges)

    host_map: dict[int, tuple[float, float, float]] = {}
    for ex_idx, ex in enumerate(extra_openings):
        ex_x, ex_y = float(ex.get("x_m") or 0.0), float(ex.get("y_m") or 0.0)
        snap_r = float(ex.get("snap_tol_m") or 0.45)
        ax_vec = ex.get("axis_vec")
        best_score = (1e9, 0.0, 0.0, 0.0)  # (effective_score, raw_perp, ux, uy)
        for wx1, wy1, wx2, wy2 in candidates:
            wdx, wdy = wx2 - wx1, wy2 - wy1
            wlen = math.hypot(wdx, wdy)
            if wlen < 0.05:
                continue
            wux, wuy = wdx / wlen, wdy / wlen
            along = (ex_x - wx1) * wux + (ex_y - wy1) * wuy
            if along < -0.15 or along > wlen + 0.15:
                continue
            clamped = max(0.0, min(wlen, along))
            perp = math.hypot(ex_x - (wx1 + clamped * wux), ex_y - (wy1 + clamped * wuy))
            if perp > snap_r:
                continue
            penalty = 0.0
            if ax_vec and len(ax_vec) == 2:
                dot = abs(float(ax_vec[0]) * wux + float(ax_vec[1]) * wuy)
                if dot < 0.5:
                    penalty = 0.30
            eff = perp + penalty
            if eff < best_score[0]:
                best_score = (eff, perp, wux, wuy)
        if best_score[0] < 1e8:
            host_map[ex_idx] = (best_score[1], best_score[2], best_score[3])
    return host_map


def _project_openings_onto_edge(
    sx1: float, sy1: float, sx2: float, sy2: float,
    matched_walls: Sequence[Mapping[str, Any]],
    extra_openings: Sequence[Mapping[str, Any]],
    host_map: Mapping[int, tuple[float, float, float]] | None = None,
) -> list[dict[str, Any]]:
    """Project openings from matched walls and CAD point openings onto segment (sx1,sy1)->(sx2,sy2)."""
    dx, dy = sx2 - sx1, sy2 - sy1
    seg_len = math.hypot(dx, dy)
    if seg_len < 0.05:
        return []
    ux, uy = dx / seg_len, dy / seg_len
    raw_ops: list[dict[str, Any]] = []

    for w in matched_walls:
        wx1, wy1, wx2, wy2 = float(w["x1_m"]), float(w["y1_m"]), float(w["x2_m"]), float(w["y2_m"])
        wlen = math.hypot(wx2 - wx1, wy2 - wy1)
        if wlen < 1e-4:
            continue
        wux, wuy = (wx2 - wx1) / wlen, (wy2 - wy1) / wlen
        for op in w.get("openings") or []:
            if not isinstance(op, Mapping):
                continue
            ow = float(op.get("width_m") or 0.0)
            oh = float(op.get("height_m") or 0.0)
            osill = max(0.0, float(op.get("sill_m") or 0.0))
            if ow <= 0.05 or oh <= 0.05:
                continue
            oc = float(op.get("offset_m") or 0.0) + 0.5 * ow
            ox, oy = wx1 + oc * wux, wy1 + oc * wuy
            along = (ox - sx1) * ux + (oy - sy1) * uy
            if along + 0.5 * ow < -0.08 or along - 0.5 * ow > seg_len + 0.08:
                continue
            c0 = max(0.0, along - 0.5 * ow)
            c1 = min(seg_len, along + 0.5 * ow)
            if c1 - c0 >= 0.08:
                raw_ops.append({
                    "id": str(op.get("id") or f"op_{len(raw_ops) + 1}"),
                    "kind": str(op.get("kind") or "door").lower(),
                    "tag": str(op.get("tag") or ""),
                    "offset_m": round(c0, 4),
                    "width_m": round(c1 - c0, 4),
                    "height_m": round(oh, 4),
                    "sill_m": round(osill, 4),
                    "_priority": int(op.get("priority") or 3),
                })

    for ex_idx, ex in enumerate(extra_openings):
        if host_map is not None:
            host_info = host_map.get(ex_idx)
            if host_info is None:
                continue
            best_perp, h_ux, h_uy = host_info
            if abs(ux * h_ux + uy * h_uy) < 0.90:
                continue
        else:
            best_perp = 1e9
        ex_x, ex_y = float(ex.get("x_m") or 0.0), float(ex.get("y_m") or 0.0)
        along = (ex_x - sx1) * ux + (ex_y - sy1) * uy
        if along < -0.15 or along > seg_len + 0.15:
            continue
        clamped_t = max(0.0, min(seg_len, along))
        perp = math.hypot(ex_x - (sx1 + clamped_t * ux), ex_y - (sy1 + clamped_t * uy))
        snap_r = float(ex.get("snap_tol_m") or 0.45)
        if perp > snap_r:
            continue
        if host_map is not None and perp > best_perp + 0.12:
            continue
        ow = float(ex.get("width_m") or 0.9)
        oh = float(ex.get("height_m") or 2.1)
        osill = max(0.0, float(ex.get("sill_m") or 0.0))
        c0 = max(0.0, along - 0.5 * ow)
        c1 = min(seg_len, along + 0.5 * ow)
        if c1 - c0 >= 0.08:
            raw_ops.append({
                "id": str(ex.get("id") or f"cadop_{len(raw_ops) + 1}"),
                "kind": str(ex.get("kind") or "door").lower(),
                "tag": str(ex.get("tag") or ""),
                "offset_m": round(c0, 4),
                "width_m": round(c1 - c0, 4),
                "height_m": round(oh, 4),
                "sill_m": round(osill, 4),
                "_priority": int(ex.get("priority") or 2),
            })

    # Deduplicate overlapping openings: higher-specificity sources (CAD explicit dims / WALL.openings)
    # strictly win over hardcoded defaults (0.9m/1.2m) and raw txtop_* word guesses.
    raw_ops.sort(key=lambda o: (-o["_priority"], -o["width_m"], o["offset_m"]))
    deduped: list[dict[str, Any]] = []
    for op in raw_ops:
        c_mid = op["offset_m"] + 0.5 * op["width_m"]
        op_end = op["offset_m"] + op["width_m"]
        dup = False
        for prev in deduped:
            p_mid = prev["offset_m"] + 0.5 * prev["width_m"]
            p_end = prev["offset_m"] + prev["width_m"]
            ov_len = max(0.0, min(op_end, p_end) - max(op["offset_m"], prev["offset_m"]))
            min_w = max(0.1, min(op["width_m"], prev["width_m"]))
            same_spot = abs(c_mid - p_mid) <= 0.55 or (ov_len / min_w) >= 0.40
            if same_spot and (abs(op["sill_m"] - prev["sill_m"]) <= 0.35 or op["_priority"] < prev["_priority"]):
                dup = True
                break
        if not dup:
            deduped.append({k: v for k, v in op.items() if k != "_priority"})
    deduped.sort(key=lambda o: (o["offset_m"], o["id"]))
    return deduped


def _inward_normal_and_face(poly: Polygon, x1: float, y1: float, x2: float, y2: float) -> tuple[tuple[float, float], str]:
    """Return ``((nx, ny), face)`` where ``(nx, ny)`` points strictly INTO ``poly`` and ``face`` is N/S/E/W."""
    dx, dy = x2 - x1, y2 - y1
    L = math.hypot(dx, dy)
    if L < 1e-9:
        return (0.0, 1.0), "N"
    cand = (-dy / L, dx / L)
    mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
    eps = min(0.08, max(0.005, L * 0.05))
    in_pos = poly.contains(Point(mx + cand[0] * eps, my + cand[1] * eps))
    in_neg = poly.contains(Point(mx - cand[0] * eps, my - cand[1] * eps))
    if in_pos and not in_neg:
        nx, ny = cand
    elif in_neg and not in_pos:
        nx, ny = -cand[0], -cand[1]
    else:
        c = poly.centroid
        if (c.x - mx) * cand[0] + (c.y - my) * cand[1] >= 0:
            nx, ny = cand
        else:
            nx, ny = -cand[0], -cand[1]

    # Outward direction is (-nx, -ny); in BIM world SI: +x = East, +y = South, -y = North
    ox, oy = -nx, -ny
    if abs(oy) >= abs(ox):
        face = "N" if oy < 0.0 else "S"
    else:
        face = "E" if ox > 0.0 else "W"
    return (round(nx, 6), round(ny, 6)), face


def _build_room_record(
    *,
    room_id: str,
    name: str,
    floor_index: int,
    floor_name: str,
    source_sheet: str,
    poly: Polygon,
    walls_pool: Sequence[Mapping[str, Any]],
    extra_openings: Sequence[Mapping[str, Any]],
    default_wall_h: float,
    exact_area_m2: float | None = None,
    exact_perim_m: float | None = None,
    cad_outer_raw: Sequence[Sequence[float]] | None = None,
    cad_holes_raw: Sequence[Sequence[Sequence[float]]] | None = None,
) -> dict[str, Any]:
    simp = poly.simplify(1e-4, preserve_topology=True)
    if simp.is_empty or simp.geom_type != "Polygon":
        simp = poly
    simp = orient(simp, sign=1.0)
    ext_pts = [[round(float(x), 5), round(float(y), 5)] for x, y in list(simp.exterior.coords)[:-1]]
    holes_pts = [
        [[round(float(x), 5), round(float(y), 5)] for x, y in list(ring.coords)[:-1]]
        for ring in simp.interiors
        if len(ring.coords) >= 4
    ]

    area_m2 = round(float(exact_area_m2 if exact_area_m2 is not None else simp.area), 6)
    perim_m = round(float(exact_perim_m if exact_perim_m is not None else simp.length), 6)

    n_v = len(ext_pts)
    room_edges: list[tuple[float, float, float, float]] = [
        (ext_pts[i][0], ext_pts[i][1], ext_pts[(i + 1) % n_v][0], ext_pts[(i + 1) % n_v][1])
        for i in range(n_v)
        if math.hypot(ext_pts[(i + 1) % n_v][0] - ext_pts[i][0], ext_pts[(i + 1) % n_v][1] - ext_pts[i][1]) >= 0.08
    ]
    host_map = _resolve_opening_host_axes(walls_pool, floor_index, extra_openings, room_edges)

    segments: list[dict[str, Any]] = []
    for i in range(n_v):
        p1 = ext_pts[i]
        p2 = ext_pts[(i + 1) % n_v]
        seg_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        if seg_len < 0.08:
            continue
        norm_m, face = _inward_normal_and_face(simp, p1[0], p1[1], p2[0], p2[1])
        matched_walls: list[Mapping[str, Any]] = []
        best_thick = 0.0
        best_h = default_wall_h
        for w in walls_pool:
            if int(w.get("floor_index") or 0) != floor_index:
                continue
            wt = float(w.get("thickness_m") or 0.15)
            ok, _perp, _ov = _seg_match_score(
                p1[0], p1[1], p2[0], p2[1],
                float(w["x1_m"]), float(w["y1_m"]), float(w["x2_m"]), float(w["y2_m"]),
                perp_tol=max(0.35, wt * 1.5),
            )
            if ok:
                matched_walls.append(w)
                if wt > best_thick:
                    best_thick = wt
                if float(w.get("height_m") or 0) > 0:
                    best_h = float(w["height_m"])

        half_t = best_thick * 0.5 if best_thick > 0 else 0.0
        s_pt = [round(p1[0] + norm_m[0] * half_t, 5), round(p1[1] + norm_m[1] * half_t, 5)]
        e_pt = [round(p2[0] + norm_m[0] * half_t, 5), round(p2[1] + norm_m[1] * half_t, 5)]
        seg_ops = _project_openings_onto_edge(
            p1[0], p1[1], p2[0], p2[1], matched_walls, extra_openings, host_map=host_map
        )
        segments.append({
            "index": len(segments),
            "center_start_m": p1,
            "center_end_m": p2,
            "start_m": s_pt,
            "end_m": e_pt,
            "normal_m": list(norm_m),
            "face": face,
            "length_m": round(seg_len, 6),
            "wall_thickness_m": round(best_thick, 4),
            "wall_height_m": round(best_h, 4),
            "openings": seg_ops,
        })

    return {
        "id": room_id,
        "name": name,
        "floor_index": floor_index,
        "floor_name": floor_name,
        "source_sheet": source_sheet,
        "polygon_m": ext_pts,
        "holes_m": holes_pts,
        "area_m2": area_m2,
        "perimeter_m": perim_m,
        "segments": segments,
        "cad_outer_raw": [list(p) for p in cad_outer_raw] if cad_outer_raw else None,
        "cad_holes_raw": [[list(p) for p in h] for h in cad_holes_raw] if cad_holes_raw else None,
        "_poly": simp,
    }


def _parse_attrib_length_m(raw_val: Any, key_name: str = "", default_units: str = "mm") -> float | None:
    if raw_val is None or isinstance(raw_val, bool):
        return None
    s = str(raw_val).strip()
    if not s:
        return None
    # Feet-inches notation e.g. 9'-0" or 3'-6"
    m_fi = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*'\s*[- ]?\s*(\d+(?:\.\d+)?)?\s*\"?$", s)
    if m_fi:
        ft = float(m_fi.group(1))
        inch = float(m_fi.group(2) or 0.0)
        if math.isfinite(ft) and math.isfinite(inch) and ft >= 0 and inch >= 0:
            return round((ft + inch / 12.0) * 0.3048, 4)

    m = re.search(r'([+-]?\d+(?:\.\d+)?)\s*(mm|cm|m|in(?:ch(?:es)?)?|ft|feet|"|\')?(?![a-z])', s, re.I)
    if not m:
        return None
    val = float(m.group(1))
    if not math.isfinite(val) or val < 0:
        return None
    unit = (m.group(2) or "").lower()
    k_up = key_name.upper()
    if unit == "mm" or "_MM" in k_up:
        return round(val / 1000.0, 4)
    if unit == "cm" or "_CM" in k_up:
        return round(val / 100.0, 4)
    if unit in ('"', "in", "inch", "inches") or "_IN" in k_up:
        return round(val * 0.0254, 4)
    if unit in ("'", "ft", "feet") or "_FT" in k_up:
        return round(val * 0.3048, 4)
    if unit == "m" or "_M" in k_up:
        return round(val, 4)
    du = str(default_units or "mm").lower()
    if du == "cm" and val > 10.0:
        return round(val / 100.0, 4)
    if du in ("in", "ft") and val > 10.0:
        return round(val * 0.0254, 4)
    return round(val / 1000.0 if val > 10.0 else val, 4)


def _convert_dim_pair_to_m(w_raw: float, u_w: str, h_raw: float, u_h: str, default_units: str) -> tuple[float, float]:
    def _one(val: float, u: str, peer_u: str) -> float:
        uu = (u or peer_u or "").lower()
        if uu == "mm":
            return val / 1000.0
        if uu == "cm":
            return val / 100.0
        if uu in ('"', "in", "inch", "inches"):
            return val * 0.0254
        if uu in ("'", "ft", "feet"):
            return val * 0.3048
        if uu == "m":
            return val
        du = str(default_units or "mm").lower()
        if du == "cm":
            return (val / 100.0) if (w_raw <= 600.0 and h_raw <= 450.0) else (val / 1000.0)
        if du in ("in", "ft"):
            return (val * 0.0254) if (w_raw <= 240.0 and h_raw <= 180.0) else (val / 1000.0)
        return (val / 1000.0) if val >= 20.0 else val

    return _one(w_raw, u_w, u_h), _one(h_raw, u_h, u_w)


def _insert_geom_bbox_local(ent: Mapping[str, Any], blocks: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    """Compute INSERT bounding box from geometric sub-entities only (ignoring ATTDEF/TEXT tags)."""
    import cad_scene

    bname = str(ent.get("block") or "")
    blk = blocks.get(bname)
    if not isinstance(blk, Mapping):
        return None
    geom_ents = [
        ce for ce in (blk.get("entities") or [])
        if isinstance(ce, Mapping) and ce.get("type") not in ("ATTDEF", "ATTRIB", "TEXT", "MTEXT")
    ]
    if not geom_ents:
        return None
    base = blk.get("base") or [0.0, 0.0]
    ox, oy = float(base[0]), float(base[1])
    sx, sy = float(ent.get("sx") or 1.0), float(ent.get("sy") or 1.0)
    rot = math.radians(float(ent.get("rotation") or 0.0))
    ca, sa = math.cos(rot), math.sin(rot)
    m_a, m_b = ca * sx, sa * sx
    m_c, m_d = -sa * sy, ca * sy
    m_tx = float(ent.get("x") or 0.0) - (m_a * ox + m_c * oy)
    m_ty = float(ent.get("y") or 0.0) - (m_b * ox + m_d * oy)
    mat = (m_a, m_b, m_c, m_d, m_tx, m_ty)
    xs: list[float] = []
    ys: list[float] = []
    for ce in geom_ents:
        te = cad_scene._transform_entity(dict(ce), mat)
        et = te.get("type")
        if et == "LINE":
            xs.extend([float(te["x1"]), float(te["x2"])])
            ys.extend([float(te["y1"]), float(te["y2"])])
        elif et in ("LWPOLYLINE", "POLYLINE"):
            for pt in te.get("pts") or []:
                xs.append(float(pt[0]))
                ys.append(float(pt[1]))
        elif et in ("CIRCLE", "ARC"):
            cx, cy, r = float(te.get("x") or 0.0), float(te.get("y") or 0.0), float(te.get("r") or 0.0)
            xs.extend([cx - r, cx + r])
            ys.extend([cy - r, cy + r])
    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _parse_opening_dims_from_insert(
    bname: str,
    attribs: Mapping[str, Any],
    bw_m: float,
    bh_m: float,
    is_win: bool,
    units_code: str = "mm",
) -> tuple[float, float, float, bool]:
    blob = f"{bname} " + " ".join(f"{k}={v}" for k, v in attribs.items())

    # Parse explicit sill attribute or text callout (SILL / SILL_MM / SILL_H / SILL_M / SILL_IN / SILL="36\"")
    explicit_sill: float | None = None
    for ak, av in attribs.items():
        if str(ak).strip().upper() in ("SILL", "SILL_MM", "SILL_H", "SILL_M", "SILL_CM", "SILL_IN", "SILL_FT", "SILL_HEIGHT"):
            parsed_s = _parse_attrib_length_m(av, str(ak), default_units=units_code)
            if parsed_s is not None and 0.0 <= parsed_s <= 5.0:
                explicit_sill = parsed_s
                break
    if explicit_sill is None:
        m_sill = re.search(r'\bSILL(?:_MM|_CM|_IN|_FT|_H|_M)?\s*[:= ]\s*(\d+(?:\.\d+)?)\s*(mm|cm|m|in|"|ft|\')?', blob, re.I)
        if m_sill:
            s_m = _parse_attrib_length_m(m_sill.group(1) + (m_sill.group(2) or ""), "SILL", default_units=units_code)
            if s_m is not None and 0.0 <= s_m <= 5.0:
                explicit_sill = s_m

    def _default_sill() -> float:
        if explicit_sill is not None:
            return explicit_sill
        return 1.8 if _BOVEN_RE.search(blob) else (0.9 if is_win else 0.0)

    # Check explicit WIDTH / HEIGHT attributes
    att_w: float | None = None
    att_h: float | None = None
    for ak, av in attribs.items():
        ku = str(ak).strip().upper()
        if ku in ("W", "WIDTH", "WIDTH_MM", "WIDTH_CM", "WIDTH_M", "WIDTH_IN", "WIDTH_FT"):
            pw = _parse_attrib_length_m(av, ku, default_units=units_code)
            if pw is not None and 0.3 <= pw <= 8.0:
                att_w = pw
        elif ku in ("H", "HEIGHT", "HEIGHT_MM", "HEIGHT_CM", "HEIGHT_M", "HEIGHT_IN", "HEIGHT_FT"):
            ph = _parse_attrib_length_m(av, ku, default_units=units_code)
            if ph is not None and 0.2 <= ph <= 6.0:
                att_h = ph
    if att_w is not None and att_h is not None:
        return round(att_w, 4), round(att_h, 4), _default_sill(), True

    # Unit-aware WxH pattern in block name or attributes (mm, cm, in/", ft/', m)
    m_pair = re.search(
        r'(\d+(?:\.\d+)?)\s*(mm|cm|m|in|"|ft|\')?\s*[x×]\s*(\d+(?:\.\d+)?)\s*(mm|cm|m|in|"|ft|\')?',
        blob,
        re.I,
    )
    if m_pair:
        w_raw = float(m_pair.group(1))
        u_w = m_pair.group(2) or ""
        h_raw = float(m_pair.group(3))
        u_h = m_pair.group(4) or ""
        w, h = _convert_dim_pair_to_m(w_raw, u_w, h_raw, u_h, units_code)
        if 0.3 <= w <= 8.0 and 0.2 <= h <= 6.0:
            return round(att_w or w, 4), round(att_h or h, 4), _default_sill(), True

    m_single = re.search(r'(?:[-_\s]|^)(\d+(?:\.\d+)?)\s*(mm|cm|in|"|ft|\')?(?:[-_\s]|$)', bname, re.I)
    w_est: float | None = att_w
    explicit = att_w is not None or att_h is not None or explicit_sill is not None
    if w_est is None and m_single:
        cand_w = _parse_attrib_length_m(m_single.group(1) + (m_single.group(2) or ""), "W", default_units=units_code)
        if cand_w is not None and 0.45 <= cand_w <= 6.0:
            w_est = cand_w
            explicit = True
    if w_est is None:
        span_max = max(bw_m, bh_m)
        if 0.45 <= span_max <= 6.0:
            w_est = round(span_max, 4)
            explicit = True
    if is_win:
        w = w_est or 1.2
        if _BOVEN_RE.search(blob):
            return round(w, 4), round(att_h or 0.4, 4), (explicit_sill if explicit_sill is not None else 1.8), explicit
        return round(w, 4), round(att_h or 1.2, 4), _default_sill(), explicit
    return round(w_est or 0.9, 4), round(att_h or 2.1, 4), (explicit_sill if explicit_sill is not None else 0.0), explicit


def _collect_cad_sheet_data(
    project_id: str,
    bim: Mapping[str, Any],
    ann: Mapping[str, Any],
    mechx: Mapping[str, Any] | None,
    *,
    void_polys_out: dict[int, list[Polygon]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[tuple[int, str, float, float]], dict[int, list[dict[str, Any]]]]:
    """Read native ``.cad`` plan scenes into ``(cad_rooms, sheet_ctx_by_id, text_labels, openings_by_floor)``."""
    import bim_levels
    import cad_scene
    import sheet_image

    src_dir = store.PROJECTS_DIR / project_id / "source"
    if not src_dir.is_dir():
        return [], {}, [], {}

    superseded = _superseded_source_names(project_id)
    levels = bim.get("levels") or []
    sheet_ctx: dict[str, dict[str, Any]] = {}
    all_cad_rooms: list[dict[str, Any]] = []
    all_text_labels: list[tuple[int, str, float, float]] = []
    cad_openings_by_floor: dict[int, list[dict[str, Any]]] = {}

    # Enrich sheet titles from plan_index if available
    pi_meta: dict[tuple[str, int], tuple[str, str]] = {}
    try:
        import plan_index
        for sh in (plan_index.summary(project_id, sheets=True) or {}).get("sheets") or []:
            if isinstance(sh, Mapping) and not sh.get("superseded_by"):
                sid_pi = str(sh.get("sheet_id") or sh.get("key") or "")
                if sid_pi and page_tools.parse_key(sid_pi)[0] not in superseded:
                    pi_meta[page_tools.parse_key(sid_pi)] = (
                        str(sh.get("sheet_no") or ""),
                        str(sh.get("title") or ""),
                    )
    except Exception:  # noqa: BLE001
        pass

    cad_files = sorted(src_dir.glob("*.cad"))
    for cad_f in cad_files:
        if cad_f.name in superseded:
            continue
        try:
            manifest = cad_scene.read_cad_manifest(src_dir, cad_f.name)
        except Exception:  # noqa: BLE001
            continue
        for row in manifest.get("sheets") or []:
            sid = str(row.get("sheet_id") or "")
            if not sid:
                continue
            try:
                scene = cad_scene.load_cad_scene(src_dir, sid)
            except Exception:  # noqa: BLE001
                continue

            pi_no, pi_title = pi_meta.get(page_tools.parse_key(sid), ("", ""))
            sno = str(scene.get("sheet_no") or row.get("sheet_no") or pi_no or "")
            stitle = str(scene.get("sheet_title") or row.get("sheet_title") or pi_title or "")
            layout = str(scene.get("layout") or row.get("layout") or "")
            blob = f"{sno} {stitle} {layout} {pi_title}".strip()
            kind = bim_levels._classify_sheet_kind(
                vision_kind=None,
                title=stitle or pi_title,
                sheet_no=sno,
                cad_layout=layout,
                has_scale=True,
            )
            has_wall_entities = any(e.get("type") == "WALL" for e in (scene.get("entities") or []))
            if not has_wall_entities:
                if kind in ("detail", "section", "elevation", "cover", "schedule"):
                    continue
                if _NON_PLAN_SHEET_RE.search(blob) and not re.search(
                    r"\b(?:FLOOR\s*PLAN|DENAH|UNIT\s*PLAN)\b", blob, re.I
                ):
                    continue
            if _NON_ARCH_RE.search(blob) and not _PLAN_HINT_RE.search(blob) and not has_wall_entities:
                continue

            frame = scene.get("frame") or scene.get("extents") or {}
            try:
                fx0, fy0 = float(frame["minX"]), float(frame["minY"])
                fw = max(1e-9, float(frame["maxX"]) - fx0)
                fh = max(1e-9, float(frame["maxY"]) - fy0)
            except (KeyError, TypeError, ValueError):
                continue

            al, w_px, h_px = _resolve_sheet_transform(project_id, sid, bim, ann, mechx)
            fl_idx = int(al.get("floor_index") or 0)
            fl_name = str(al.get("floor_name") or "").strip()
            if not fl_name and 0 <= fl_idx < len(levels):
                fl_name = str(levels[fl_idx].get("name") or f"Level {fl_idx + 1}")
            if not fl_name:
                fl_name = f"Level {fl_idx + 1}"
            fl_h = float(levels[fl_idx].get("height_m") or 3.5) if 0 <= fl_idx < len(levels) else 3.5

            vp = scene.get("viewport") or {}
            vp_upp = _opt_num(vp.get("units_per_px"))
            al_upp = float(al.get("meters_per_px") or 0.02) * FT_PER_M
            exact_upp = (
                round(float(vp_upp), 12)
                if (vp_upp is not None and vp_upp > 0 and abs(float(vp_upp) - al_upp) <= max(1e-9, al_upp * 1e-6))
                else round(al_upp, 12)
            )
            units_dict = scene.get("units") or {}
            units_code = str(units_dict.get("code") or "mm").lower()
            m_per_u = float(units_dict.get("meters_per_unit") or 0.001)
            layer_map = {str(l["name"]): l for l in (scene.get("layers") or []) if isinstance(l, Mapping) and l.get("name")}
            blocks = scene.get("blocks") or {}

            detail_regions = list(units_dict.get("detail_regions") or scene.get("detail_regions") or [])
            scaled_detail_boxes: list[tuple[float, float, float, float]] = []
            for dr in detail_regions:
                if not isinstance(dr, Mapping):
                    continue
                try:
                    mult = float(dr.get("scale_multiplier") if dr.get("scale_multiplier") is not None else 1.0)
                    if abs(mult - 1.0) <= 1e-4:
                        continue
                    bx0, by0 = float(dr["minX"]), float(dr["minY"])
                    bx1, by1 = float(dr["maxX"]), float(dr["maxY"])
                    scaled_detail_boxes.append((min(bx0, bx1), min(by0, by1), max(bx0, bx1), max(by0, by1)))
                except (KeyError, TypeError, ValueError):
                    continue

            def _in_detail_box(cx: float, cy: float) -> bool:
                return any(x0 <= cx <= x1 and y0 <= cy <= y1 for x0, y0, x1, y1 in scaled_detail_boxes)

            def to_world(wx: float, wy: float) -> tuple[float, float]:
                px_x = (float(wx) - fx0) / fw * w_px
                px_y = (1.0 - (float(wy) - fy0) / fh) * h_px
                return _px_to_world_m(al, px_x, px_y)

            sheet_ctx[sid] = {
                "sheet_id": sid,
                "alignment": al,
                "w_px": w_px,
                "h_px": h_px,
                "frame": frame,
                "units_code": units_code,
                "meters_per_unit": m_per_u,
                "units_per_px": exact_upp,
                "detail_regions": detail_regions,
                "floor_index": fl_idx,
                "floor_name": fl_name,
            }

            cad_walls: list[dict[str, Any]] = []
            wall_segs_for_poly: list[tuple[float, float, float, float]] = []
            wall_layer_lines: list[tuple[float, float, float, float]] = []
            explicit_room_polys: list[dict[str, Any]] = []
            void_polys: list[Polygon] = []
            extra_openings: list[dict[str, Any]] = []
            labels: list[tuple[str, float, float]] = []
            void_labels_local: list[tuple[str, float, float]] = []

            def _walk(ent: Mapping[str, Any], *, depth: int = 0, parent_layer: str | None = None) -> None:
                lay_name = str(ent.get("layer") or "0")
                if lay_name == "0" and parent_layer:
                    lay_name = parent_layer
                lay = layer_map.get(lay_name)
                if lay is not None and (not lay.get("on", True) or lay.get("frozen", False)):
                    return
                et = ent.get("type")
                is_wall_lay = bool(_WALL_LAYER_RE.search(lay_name))
                is_room_lay = bool(_ROOM_LAYER_RE.search(lay_name))
                is_detail_lay = bool(_DETAIL_LAYER_RE.search(lay_name)) and not is_wall_lay and not is_room_lay
                is_ignore_lay = bool(_IGNORE_LAYER_RE.search(lay_name)) or is_detail_lay

                if et == "WALL":
                    pts = ent.get("pts") or []
                    if pts and _in_detail_box(sum(float(p[0]) for p in pts) / len(pts), sum(float(p[1]) for p in pts) / len(pts)):
                        return
                    thick_m = max(0.05, min(1.0, float(ent.get("thickness") or (0.15 / m_per_u)) * m_per_u))
                    h_m = max(0.3, min(20.0, float(ent["height"]) * m_per_u)) if ent.get("height") else fl_h
                    raw_ops = ent.get("openings") or []
                    cum_m = 0.0
                    for si in range(len(pts) - 1):
                        wx1, wy1 = to_world(pts[si][0], pts[si][1])
                        wx2, wy2 = to_world(pts[si + 1][0], pts[si + 1][1])
                        slen = math.hypot(wx2 - wx1, wy2 - wy1)
                        if slen < 0.12:
                            cum_m += slen
                            continue
                        w_ops: list[dict[str, Any]] = []
                        for oi, op in enumerate(raw_ops):
                            if not isinstance(op, Mapping):
                                continue
                            off_m = float(op.get("offset") or 0.0) * m_per_u
                            op_seg = op.get("seg_index")
                            if op_seg is not None and int(op_seg) != si:
                                continue
                            if op_seg is None and not (cum_m - 1e-4 <= off_m <= cum_m + slen + 1e-4):
                                continue
                            local_off = off_m if op_seg is not None else max(0.0, off_m - cum_m)
                            okind = "window" if str(op.get("kind") or "").lower() == "window" else "door"
                            ow = max(0.2, min(slen, float(op.get("width") or (0.9 / m_per_u)) * m_per_u))
                            oh = max(0.2, min(h_m, float(op.get("height") or ((2.1 if okind == "door" else 1.2) / m_per_u)) * m_per_u))
                            osill = max(0.0, float(op.get("sill") or ((0.0 if okind == "door" else 0.9) / m_per_u)) * m_per_u)
                            w_ops.append({
                                "id": f"op_{si}_{oi}",
                                "kind": okind,
                                "offset_m": round(local_off, 4),
                                "width_m": round(ow, 4),
                                "height_m": round(oh, 4),
                                "sill_m": round(osill, 4),
                                "tag": str(op.get("tag") or ("W" if okind == "window" else "D")),
                                "priority": 4,
                            })
                        cad_walls.append({
                            "floor_index": fl_idx,
                            "x1_m": wx1,
                            "y1_m": wy1,
                            "x2_m": wx2,
                            "y2_m": wy2,
                            "thickness_m": thick_m,
                            "height_m": h_m,
                            "openings": w_ops,
                        })
                        wall_segs_for_poly.append((wx1, wy1, wx2, wy2))
                        cum_m += slen

                elif et == "LINE" and not is_ignore_lay:
                    x1c, y1c = float(ent["x1"]), float(ent["y1"])
                    x2c, y2c = float(ent["x2"]), float(ent["y2"])
                    if _in_detail_box(0.5 * (x1c + x2c), 0.5 * (y1c + y2c)):
                        return
                    wx1, wy1 = to_world(x1c, y1c)
                    wx2, wy2 = to_world(x2c, y2c)
                    if math.hypot(wx2 - wx1, wy2 - wy1) >= 0.30 and is_wall_lay:
                        wall_layer_lines.append((wx1, wy1, wx2, wy2))

                elif et == "LWPOLYLINE" and not is_ignore_lay:
                    raw_pts = ent.get("pts") or []
                    closed = bool(ent.get("closed"))
                    has_bulge = any(len(p) >= 3 and abs(float(p[2] or 0.0)) > 1e-6 for p in raw_pts)
                    if raw_pts:
                        cx_cad = sum(float(p[0]) for p in raw_pts) / len(raw_pts)
                        cy_cad = sum(float(p[1]) for p in raw_pts) / len(raw_pts)
                        if _in_detail_box(cx_cad, cy_cad):
                            return
                    if closed and (len(raw_pts) >= 3 or (len(raw_pts) == 2 and has_bulge)):
                        sampled = cad_scene._sample_lwpoly_pts(raw_pts, True)
                        w_sampled = [to_world(p[0], p[1]) for p in sampled]
                        xs = [p[0] for p in w_sampled]
                        ys = [p[1] for p in w_sampled]
                        dx, dy = max(xs) - min(xs), max(ys) - min(ys)
                        # Check for outer border frame spanning > 82% of sheet
                        raw_xs = [float(p[0]) for p in raw_pts]
                        raw_ys = [float(p[1]) for p in raw_pts]
                        if (max(raw_xs) - min(raw_xs)) >= 0.85 * fw and (max(raw_ys) - min(raw_ys)) >= 0.85 * fh:
                            return
                        # Thin 4-vertex rectangular wall
                        if len(raw_pts) == 4 and not has_bulge and 0.05 <= min(dx, dy) <= 0.45 and max(dx, dy) >= 0.60 and not is_room_lay:
                            if dx >= dy:
                                ym = 0.5 * (min(ys) + max(ys))
                                cad_walls.append({
                                    "floor_index": fl_idx,
                                    "x1_m": min(xs), "y1_m": ym, "x2_m": max(xs), "y2_m": ym,
                                    "thickness_m": min(dx, dy), "height_m": fl_h, "openings": [],
                                })
                                wall_segs_for_poly.append((min(xs), ym, max(xs), ym))
                            else:
                                xm = 0.5 * (min(xs) + max(xs))
                                cad_walls.append({
                                    "floor_index": fl_idx,
                                    "x1_m": xm, "y1_m": min(ys), "x2_m": xm, "y2_m": max(ys),
                                    "thickness_m": min(dx, dy), "height_m": fl_h, "openings": [],
                                })
                                wall_segs_for_poly.append((xm, min(ys), xm, max(ys)))
                            return

                        try:
                            poly = Polygon(w_sampled).buffer(0)
                        except Exception:  # noqa: BLE001
                            poly = Polygon()
                        if poly.is_empty or poly.geom_type != "Polygon" or poly.area < 0.40:
                            return
                        raw_holes = ent.get("holes") or []
                        exact_area_world = abs(_bulge_loop_signed_area(raw_pts))
                        exact_perim_world = _bulge_loop_length(raw_pts, True)
                        sampled_holes_m: list[list[tuple[float, float]]] = []
                        for h_ring in raw_holes:
                            h_bulge = any(len(p) >= 3 and abs(float(p[2] or 0.0)) > 1e-6 for p in h_ring)
                            if len(h_ring) >= 3 or (len(h_ring) == 2 and h_bulge):
                                exact_area_world -= abs(_bulge_loop_signed_area(h_ring))
                                exact_perim_world += _bulge_loop_length(h_ring, True)
                                hs = [to_world(p[0], p[1]) for p in cad_scene._sample_lwpoly_pts(h_ring, True)]
                                if len(hs) >= 3:
                                    sampled_holes_m.append(hs)
                        if sampled_holes_m:
                            try:
                                poly = Polygon(w_sampled, sampled_holes_m).buffer(0)
                            except Exception:  # noqa: BLE001
                                pass
                        # Exact scale ratio between CAD world and BIM world (honoring sheet alignment overrides)
                        mpp_val = float(al.get("meters_per_px") or 0.0)
                        cad_to_bim_scale = (mpp_val * w_px / fw) if mpp_val > 0 else m_per_u
                        exact_a_m2 = max(0.0, exact_area_world * cad_to_bim_scale * cad_to_bim_scale)
                        exact_p_m = max(0.0, exact_perim_world * cad_to_bim_scale)
                        if is_wall_lay and not is_room_lay:
                            # Closed wall loop -> wall edges (sample curves when bulges exist)
                            wpts = w_sampled if has_bulge else [to_world(p[0], p[1]) for p in raw_pts]
                            for a, b in zip(wpts, [*wpts[1:], wpts[0]]):
                                if math.hypot(b[0] - a[0], b[1] - a[1]) >= 0.08:
                                    cad_walls.append({
                                        "floor_index": fl_idx,
                                        "x1_m": a[0], "y1_m": a[1], "x2_m": b[0], "y2_m": b[1],
                                        "thickness_m": 0.15, "height_m": fl_h, "openings": [],
                                    })
                                    wall_segs_for_poly.append((a[0], a[1], b[0], b[1]))
                        else:
                            explicit_room_polys.append({
                                "poly": poly,
                                "layer": lay_name,
                                "is_room_lay": is_room_lay,
                                "exact_area_m2": exact_a_m2,
                                "exact_perim_m": exact_p_m,
                                "cad_outer_raw": raw_pts,
                                "cad_holes_raw": raw_holes,
                            })
                    elif is_wall_lay and len(raw_pts) >= 2:
                        wpts = [to_world(p[0], p[1]) for p in (cad_scene._sample_lwpoly_pts(raw_pts, False) if has_bulge else raw_pts)]
                        for a, b in zip(wpts, wpts[1:]):
                            if math.hypot(b[0] - a[0], b[1] - a[1]) >= 0.08:
                                wall_layer_lines.append((a[0], a[1], b[0], b[1]))

                elif et in ("TEXT", "MTEXT"):
                    if is_detail_lay:
                        return
                    tx_c, ty_c = float(ent.get("x") or 0.0), float(ent.get("y") or 0.0)
                    if _in_detail_box(tx_c, ty_c):
                        return
                    txt = re.sub(r"\s+", " ", str(ent.get("text") or "").strip())
                    if not txt or _SKIP_TEXT_RE.match(txt) or _STRUCTURED_TEXT_RE.search(txt) or _DETAIL_CALLOUT_TEXT_RE.search(txt):
                        return
                    wx, wy = to_world(tx_c, ty_c)
                    if _VOID_ONLY_RE.match(txt):
                        void_labels_local.append((txt, wx, wy))
                        return
                    labels.append((txt, wx, wy))
                    all_text_labels.append((fl_idx, txt, wx, wy))

                elif et == "INSERT":
                    ix_raw, iy_raw = float(ent.get("x") or 0.0), float(ent.get("y") or 0.0)
                    if _in_detail_box(ix_raw, iy_raw) or is_detail_lay:
                        return
                    bname = str(ent.get("block") or "")
                    attribs = ent.get("attribs") if isinstance(ent.get("attribs"), Mapping) else {}
                    blob = f"{bname} {lay_name} " + " ".join(str(v) for v in attribs.values())
                    is_door = bool(_DOOR_BLOCK_RE.search(blob))
                    is_win = bool(_WINDOW_BLOCK_RE.search(blob)) and not is_door
                    blk = blocks.get(bname)
                    if is_door or is_win:
                        wx, wy = to_world(ix_raw, iy_raw)
                        bw_m, bh_m = 0.0, 0.0
                        axis_vec: list[float] | None = None
                        if isinstance(blk, Mapping) and blk.get("entities"):
                            bb = _insert_geom_bbox_local(ent, blocks)
                            if bb is not None:
                                bw_m = abs(bb[2] - bb[0]) * m_per_u
                                bh_m = abs(bb[3] - bb[1]) * m_per_u
                                if max(bw_m, bh_m) >= 0.30 and (min(bw_m, bh_m) < 0.02 or max(bw_m, bh_m) >= 1.8 * min(bw_m, bh_m)):
                                    dx_l, dy_l = (1.0, 0.0) if bw_m >= bh_m else (0.0, 1.0)
                                    px0_w, py0_w = to_world(ix_raw, iy_raw)
                                    px1_w, py1_w = to_world(ix_raw + dx_l / max(1e-6, m_per_u), iy_raw + dy_l / max(1e-6, m_per_u))
                                    adx, ady = px1_w - px0_w, py1_w - py0_w
                                    al_n = math.hypot(adx, ady)
                                    if al_n > 1e-6:
                                        axis_vec = [round(adx / al_n, 5), round(ady / al_n, 5)]
                        ow, oh, osill, has_explicit = _parse_opening_dims_from_insert(
                            bname, attribs, bw_m, bh_m, is_win, units_code=units_code
                        )
                        extra_openings.append({
                            "id": str(ent.get("id") or f"ins_{len(extra_openings) + 1}"),
                            "kind": "window" if is_win else "door",
                            "x_m": wx,
                            "y_m": wy,
                            "width_m": ow,
                            "height_m": oh,
                            "sill_m": osill,
                            "tag": (str(attribs.get("TAG") or attribs.get("MARK") or bname)[:16]).upper(),
                            "snap_tol_m": 0.45,
                            "priority": 4 if has_explicit else 3,
                            **({"axis_vec": axis_vec} if axis_vec is not None else {}),
                        })
                    else:
                        for ak, av in attribs.items():
                            if str(ak).strip().upper() in ("TAG", "MARK", "SILL", "SILL_MM", "WIDTH", "HEIGHT", "SIZE"):
                                continue
                            sval = re.sub(r"\s+", " ", str(av or "").strip())
                            if sval and not _SKIP_TEXT_RE.match(sval) and not _STRUCTURED_TEXT_RE.search(sval) and not _DETAIL_CALLOUT_TEXT_RE.search(sval) and len(sval) >= 2:
                                wx, wy = to_world(ix_raw, iy_raw)
                                if _VOID_ONLY_RE.match(sval):
                                    void_labels_local.append((sval, wx, wy))
                                else:
                                    labels.append((sval, wx, wy))
                                    all_text_labels.append((fl_idx, sval, wx, wy))
                    if not is_door and not is_win and depth < 4 and isinstance(blk, Mapping):
                        base = blk.get("base") or [0.0, 0.0]
                        ox, oy = float(base[0]), float(base[1])
                        sx, sy = float(ent.get("sx") or 1.0), float(ent.get("sy") or 1.0)
                        rot = math.radians(float(ent.get("rotation") or 0.0))
                        ca, sa = math.cos(rot), math.sin(rot)
                        m_a, m_b = ca * sx, sa * sx
                        m_c, m_d = -sa * sy, ca * sy
                        m_tx = ix_raw - (m_a * ox + m_c * oy)
                        m_ty = iy_raw - (m_b * ox + m_d * oy)
                        mat = (m_a, m_b, m_c, m_d, m_tx, m_ty)
                        for ce in blk.get("entities") or []:
                            if isinstance(ce, Mapping):
                                _walk(cad_scene._transform_entity(dict(ce), mat), depth=depth + 1, parent_layer=lay_name)

            for ent in scene.get("entities") or []:
                if isinstance(ent, Mapping):
                    _walk(ent)

            # Pair double-line wall_layer_lines into centerlines (like bim_builder)
            import bim_builder
            used_wl: set[int] = set()
            for i in range(len(wall_layer_lines)):
                if i in used_wl:
                    continue
                a = wall_layer_lines[i]
                best_j, best_perp = -1, 1e9
                for j in range(i + 1, len(wall_layer_lines)):
                    if j in used_wl:
                        continue
                    perp, ov = bim_builder._seg_distance_and_overlap(a, wall_layer_lines[j])
                    if 0.07 <= perp <= 0.42 and ov >= 0.70 and perp < best_perp:
                        best_perp, best_j = perp, j
                if best_j >= 0:
                    used_wl.add(i)
                    used_wl.add(best_j)
                    b = wall_layer_lines[best_j]
                    ax1, ay1, ax2, ay2 = a
                    la = math.hypot(ax2 - ax1, ay2 - ay1)
                    ux, uy = (ax2 - ax1) / la, (ay2 - ay1) / la
                    bx1, by1, bx2, by2 = b
                    if (bx2 - bx1) * ux + (by2 - by1) * uy < 0:
                        bx1, by1, bx2, by2 = bx2, by2, bx1, by1
                    cx1, cy1 = 0.5 * (ax1 + bx1), 0.5 * (ay1 + by1)
                    cx2, cy2 = 0.5 * (ax2 + bx2), 0.5 * (ay2 + by2)
                    cad_walls.append({
                        "floor_index": fl_idx,
                        "x1_m": cx1, "y1_m": cy1, "x2_m": cx2, "y2_m": cy2,
                        "thickness_m": best_perp, "height_m": fl_h, "openings": [],
                    })
                    wall_segs_for_poly.append((cx1, cy1, cx2, cy2))
            for i, seg in enumerate(wall_layer_lines):
                if i not in used_wl:
                    cad_walls.append({
                        "floor_index": fl_idx,
                        "x1_m": seg[0], "y1_m": seg[1], "x2_m": seg[2], "y2_m": seg[3],
                        "thickness_m": 0.15, "height_m": fl_h, "openings": [],
                    })
                    wall_segs_for_poly.append(seg)

            # Door/window text tags near walls (only when no INSERT opening already sits nearby)
            try:
                ins_points = [(float(e["x_m"]), float(e["y_m"])) for e in extra_openings]
                words, _l, _b, _w, _h = sheet_image.cad_scene_words_and_lines(scene)
                for wd in words:
                    txt = str(wd[4] or "").strip()
                    if not txt:
                        continue
                    okind = None
                    if bim_builder._DOOR_TAG_WORD_RE.match(txt):
                        okind = "door"
                    elif bim_builder._WINDOW_TAG_WORD_RE.match(txt):
                        okind = "window"
                    if okind is None:
                        continue
                    wx, wy = _px_to_world_m(al, float(wd[0] + wd[2]), float(wd[1] + wd[3]))
                    if any(math.hypot(wx - ix, wy - iy) <= 0.85 for ix, iy in ins_points):
                        continue
                    extra_openings.append({
                        "id": f"txtop_{txt}_{len(extra_openings) + 1}",
                        "kind": okind,
                        "x_m": wx,
                        "y_m": wy,
                        "width_m": 0.9 if okind == "door" else 1.2,
                        "height_m": 2.1 if okind == "door" else 1.2,
                        "sill_m": 0.0 if okind == "door" else 0.9,
                        "tag": txt.upper(),
                        "snap_tol_m": 0.45,
                        "priority": 1,
                    })
            except Exception:  # noqa: BLE001
                pass

            # Build polygonized rooms from walls
            sheet_rooms: list[dict[str, Any]] = []
            if wall_segs_for_poly:
                noded = _snap_and_node_wall_segments(wall_segs_for_poly, snap_tol=0.35)
                if noded:
                    for raw_poly in polygonize(noded):
                        if not isinstance(raw_poly, Polygon) or raw_poly.area < 0.5:
                            continue
                        # Filter thin wall cavities (area/perimeter hydraulic radius)
                        if raw_poly.length > 0 and (4.0 * raw_poly.area / raw_poly.length) < 0.35:
                            continue
                        sheet_rooms.append({
                            "poly": raw_poly,
                            "from_walls": True,
                            "exact_area_m2": None,
                            "exact_perim_m": None,
                            "cad_outer_raw": None,
                            "cad_holes_raw": None,
                        })

            # Identify void polygons from explicit LWPOLYLINEs (preferring smallest enclosing polygon for void labels)
            ep_void_indices: set[int] = set()
            for _vtxt, vx, vy in void_labels_local:
                pt_v = Point(vx, vy)
                cands = [
                    (ep["poly"].area, i)
                    for i, ep in enumerate(explicit_room_polys)
                    if ep["poly"].contains(pt_v)
                ]
                if cands:
                    cands.sort()
                    cand_i = cands[0][1]
                    p_cand = explicit_room_polys[cand_i]["poly"]
                    non_void_inside = [
                        txt for txt, lx, ly in labels
                        if p_cand.contains(Point(lx, ly))
                        and not any(
                            other_ep["poly"].area < p_cand.area and other_ep["poly"].contains(Point(lx, ly))
                            for j, other_ep in enumerate(explicit_room_polys) if j != cand_i
                        )
                    ]
                    if not non_void_inside:
                        ep_void_indices.add(cand_i)

            # Handle explicit room LWPOLYLINEs (including island holes & bulge curves)
            for ep_i, ep in enumerate(explicit_room_polys):
                p_ep = ep["poly"]
                if ep_i in ep_void_indices:
                    void_polys.append(p_ep)
                    continue
                inside_labels = [txt for txt, lx, ly in labels if p_ep.contains(Point(lx, ly))]

                # Check if a smaller room polygon sits cleanly inside an existing wall-cycle (could be island or room poly)
                matched_idx = None
                for ri, sr in enumerate(sheet_rooms):
                    sp = sr["poly"]
                    inter = p_ep.intersection(sp).area
                    union = p_ep.union(sp).area
                    if union > 0 and (inter / union) >= 0.72:
                        matched_idx = ri
                        break
                if matched_idx is not None:
                    # Enrich wall-cycle room with CAD outer/holes if explicit polyline has holes or curves
                    if ep["cad_holes_raw"] or any(len(pt) >= 3 and abs(float(pt[2])) > 1e-9 for pt in (ep["cad_outer_raw"] or [])):
                        sheet_rooms[matched_idx]["exact_area_m2"] = ep["exact_area_m2"]
                        sheet_rooms[matched_idx]["exact_perim_m"] = ep["exact_perim_m"]
                        sheet_rooms[matched_idx]["cad_outer_raw"] = ep["cad_outer_raw"]
                        sheet_rooms[matched_idx]["cad_holes_raw"] = ep["cad_holes_raw"]
                        sheet_rooms[matched_idx]["poly"] = p_ep
                elif ep["is_room_lay"] or inside_labels or not sheet_rooms:
                    # Also detect if it is a small unlabeled island inside a much bigger room
                    parent_room = next(
                        (sr for sr in sheet_rooms if sr["poly"].contains(p_ep) and p_ep.area < 0.30 * sr["poly"].area),
                        None,
                    )
                    if parent_room is not None and not inside_labels:
                        void_polys.append(p_ep)
                    else:
                        sheet_rooms.append({
                            "poly": p_ep,
                            "from_walls": False,
                            "exact_area_m2": ep["exact_area_m2"],
                            "exact_perim_m": ep["exact_perim_m"],
                            "cad_outer_raw": ep["cad_outer_raw"],
                            "cad_holes_raw": ep["cad_holes_raw"],
                        })

            # Identify wall-enclosed void/shaft polygons from void_labels_local
            sr_void_indices: set[int] = set()
            for _vtxt, vx, vy in void_labels_local:
                pt_v = Point(vx, vy)
                cands_sr = [(sr["poly"].area, i) for i, sr in enumerate(sheet_rooms) if sr["poly"].contains(pt_v)]
                if cands_sr:
                    cands_sr.sort()
                    cand_i = cands_sr[0][1]
                    p_cand = sheet_rooms[cand_i]["poly"]
                    non_void_inside = [
                        txt for txt, lx, ly in labels
                        if p_cand.contains(Point(lx, ly))
                        and not any(
                            other_sr["poly"].area < p_cand.area and other_sr["poly"].contains(Point(lx, ly))
                            for j, other_sr in enumerate(sheet_rooms) if j != cand_i
                        )
                    ]
                    if not non_void_inside:
                        sr_void_indices.add(cand_i)
            if sr_void_indices:
                for vi in sorted(sr_void_indices):
                    void_polys.append(sheet_rooms[vi]["poly"])
                sheet_rooms = [sr for i, sr in enumerate(sheet_rooms) if i not in sr_void_indices]

            # Subtract void/island polygons from enclosing rooms
            if void_polys:
                if void_polys_out is not None:
                    void_polys_out.setdefault(fl_idx, []).extend(void_polys)
                for sr in sheet_rooms:
                    p = sr["poly"]
                    changed = False
                    for vp_poly in void_polys:
                        if p.contains(vp_poly) and vp_poly.area < 0.5 * p.area:
                            p = p.difference(vp_poly)
                            changed = True
                    if isinstance(p, Polygon) and p.area > 0.4:
                        sr["poly"] = p
                        if changed:
                            sr["exact_area_m2"] = None
                            sr["exact_perim_m"] = None

            # Label each room from contained text tags
            for idx_r, sr in enumerate(sheet_rooms):
                poly = sr["poly"]
                contained = [
                    txt for txt, lx, ly in labels if poly.contains(Point(lx, ly))
                ]
                if contained:
                    # Prefer explicit room-word text over miscellaneous notes
                    contained.sort(key=lambda t: (0 if _ROOM_TEXT_BOOST_RE.search(t) else 1, len(t)))
                    rname = contained[0]
                else:
                    rname = f"Room {idx_r + 1}"
                if _VOID_ONLY_RE.match(rname) or _DETAIL_CALLOUT_TEXT_RE.search(rname):
                    continue
                all_cad_rooms.append(
                    _build_room_record(
                        room_id=f"cad_room_{_safe_id(sid)}_{idx_r + 1}",
                        name=rname,
                        floor_index=fl_idx,
                        floor_name=fl_name,
                        source_sheet=sid,
                        poly=poly,
                        walls_pool=cad_walls,
                        extra_openings=extra_openings,
                        default_wall_h=fl_h,
                        exact_area_m2=sr.get("exact_area_m2"),
                        exact_perim_m=sr.get("exact_perim_m"),
                        cad_outer_raw=sr.get("cad_outer_raw"),
                        cad_holes_raw=sr.get("cad_holes_raw"),
                    )
                )
            if extra_openings:
                cad_openings_by_floor.setdefault(fl_idx, []).extend(extra_openings)
                # Also record CAD void text points on floor for BIM room void filtering
            if void_labels_local and void_polys_out is not None:
                for _vt, vx, vy in void_labels_local:
                    void_polys_out.setdefault(fl_idx, []).append(Point(vx, vy).buffer(0.05))

    return all_cad_rooms, sheet_ctx, all_text_labels, cad_openings_by_floor


def _extract_rooms_from_bim(
    project_id: str,
    bim: Mapping[str, Any],
    ann: Mapping[str, Any],
    mechx: Mapping[str, Any] | None,
    text_labels: Sequence[tuple[int, str, float, float]],
    sheet_ctx: dict[str, dict[str, Any]],
    cad_openings_by_floor: Mapping[int, Sequence[Mapping[str, Any]]] | None = None,
    *,
    void_polys_by_floor: Mapping[int, Sequence[Any]] | None = None,
) -> list[dict[str, Any]]:
    """Extract architectural rooms directly from ``bim_model['elements']`` walls & slabs."""
    elements = list(bim.get("elements") or [])
    walls = [el for el in elements if isinstance(el, Mapping) and str(el.get("kind") or "").lower() == "wall"]
    if not walls:
        return []

    levels = bim.get("levels") or []
    walls_by_floor: dict[int, list[Mapping[str, Any]]] = {}
    for w in walls:
        walls_by_floor.setdefault(int(w.get("floor_index") or 0), []).append(w)

    # Also build annotation room labels in BIM world space for labeling BIM rooms.
    # Keep real drawing/annotation labels separate from synthetic bim["rooms"] bbox centroids
    # so a room centroid sitting inside an inner void shaft never blocks void detection.
    real_labels: list[tuple[int, str, float, float]] = []
    bim_room_labels: list[tuple[int, str, float, float]] = []
    bim_void_pts: dict[int, list[tuple[float, float]]] = {}
    for fl_i, txt, lx, ly in text_labels:
        if _VOID_ONLY_RE.match(txt):
            bim_void_pts.setdefault(fl_i, []).append((lx, ly))
        elif not _DETAIL_CALLOUT_TEXT_RE.search(txt):
            real_labels.append((fl_i, txt, lx, ly))

    for sh in ann.get("shapes") or []:
        if not isinstance(sh, Mapping):
            continue
        origin = sh.get("origin") if isinstance(sh.get("origin"), Mapping) else {}
        if origin.get("source") == "detail_finishes" or origin.get("rejected"):
            continue
        if (sh.get("measure_role") or "floor_area") != "floor_area":
            continue
        lbl = str(origin.get("room") or sh.get("label") or "").strip()
        if " — " in lbl:
            lbl = lbl.split(" — ", 1)[1].strip()
        verts = sh.get("verts_norm") or []
        sid = str(sh.get("sheet_id") or "")
        if not lbl or len(verts) < 3 or not sid:
            continue
        al, w_px, h_px = _resolve_sheet_transform(project_id, sid, bim, ann, mechx)
        fl_i = int(al.get("floor_index") or 0)
        pts_m = [_px_to_world_m(al, float(v[0]) * w_px, float(v[1]) * h_px) for v in verts if len(v) >= 2]
        if len(pts_m) >= 3:
            c = Polygon(pts_m).centroid
            if _VOID_ONLY_RE.match(lbl):
                bim_void_pts.setdefault(fl_i, []).append((float(c.x), float(c.y)))
            else:
                real_labels.append((fl_i, lbl, float(c.x), float(c.y)))

    # Collect bim_model["rooms"] labels into a separate fallback list
    for rm in bim.get("rooms") or []:
        if isinstance(rm, Mapping) and rm.get("name"):
            fl_i = int(rm.get("floor_index") or 0)
            if rm.get("x_m") is not None and rm.get("y_m") is not None:
                r_txt = str(rm["name"])
                if _VOID_ONLY_RE.match(r_txt):
                    bim_void_pts.setdefault(fl_i, []).append((float(rm["x_m"]), float(rm["y_m"])))
                else:
                    bim_room_labels.append((fl_i, r_txt, float(rm["x_m"]), float(rm["y_m"])))

    out_rooms: list[dict[str, Any]] = []
    for fl_idx, fl_walls in sorted(walls_by_floor.items()):
        fl_name = f"Level {fl_idx + 1}"
        fl_h = 3.5
        if 0 <= fl_idx < len(levels) and isinstance(levels[fl_idx], Mapping):
            fl_name = str(levels[fl_idx].get("name") or fl_name)
            fl_h = float(levels[fl_idx].get("height_m") or 3.5)

        src_sheet = next((str(w.get("source_sheet") or "") for w in fl_walls if w.get("source_sheet")), "")
        if not src_sheet:
            for sid, al in (bim.get("sheet_alignments") or {}).items():
                if isinstance(al, Mapping) and int(al.get("floor_index") or 0) == fl_idx:
                    src_sheet = str(sid)
                    break
        if not src_sheet:
            src_sheet = next(iter(sheet_ctx.keys()), "") or next(
                (str(s.get("sheet_id") or "") for s in (ann.get("sheets") or []) if isinstance(s, Mapping) and s.get("sheet_id")),
                "A-101.cad",
            )
        if src_sheet and src_sheet not in sheet_ctx:
            al, w_px, h_px = _resolve_sheet_transform(project_id, src_sheet, bim, ann, mechx)
            sheet_ctx[src_sheet] = {
                "sheet_id": src_sheet,
                "alignment": al,
                "w_px": w_px,
                "h_px": h_px,
                "frame": None,
                "units_code": "m",
                "meters_per_unit": 1.0,
                "detail_regions": [],
                "floor_index": fl_idx,
                "floor_name": fl_name,
            }

        segs = [(float(w["x1_m"]), float(w["y1_m"]), float(w["x2_m"]), float(w["y2_m"])) for w in fl_walls]
        noded = _snap_and_node_wall_segments(segs, snap_tol=0.35)
        if not noded:
            continue

        polys = [p for p in polygonize(noded) if isinstance(p, Polygon) and p.area >= 0.5]
        polys = [p for p in polys if p.length > 0 and (4.0 * p.area / p.length) >= 0.35]

        # Separate wall-enclosed void/shaft polygons from real rooms and subtract CAD/BIM voids
        fl_void_geoms: list[Polygon] = [
            vp for vp in ((void_polys_by_floor or {}).get(fl_idx) or ())
            if isinstance(vp, Polygon) and vp.area >= 0.20
        ]
        void_markers: list[tuple[float, float]] = list(bim_void_pts.get(fl_idx) or ())
        for vp in ((void_polys_by_floor or {}).get(fl_idx) or ()):
            if isinstance(vp, Polygon) and vp.area < 0.20:
                vc = vp.centroid
                void_markers.append((float(vc.x), float(vc.y)))

        void_poly_idx: set[int] = set()
        for vx, vy in void_markers:
            pt_v = Point(vx, vy)
            cands_b = [(p.area, i) for i, p in enumerate(polys) if p.contains(pt_v)]
            if cands_b:
                cands_b.sort()
                cand_i = cands_b[0][1]
                p_cand = polys[cand_i]
                non_void_inside = [
                    txt for f_i, txt, lx, ly in real_labels
                    if f_i == fl_idx and p_cand.contains(Point(lx, ly))
                    and not any(
                        polys[j].area < p_cand.area and polys[j].contains(Point(lx, ly))
                        for j in range(len(polys)) if j != cand_i
                    )
                ]
                if not non_void_inside:
                    void_poly_idx.add(cand_i)
        if void_poly_idx:
            for vi in sorted(void_poly_idx):
                fl_void_geoms.append(polys[vi])
            polys = [p for i, p in enumerate(polys) if i not in void_poly_idx]

        if fl_void_geoms:
            cleaned_polys: list[Polygon] = []
            for p in polys:
                if any(
                    vg.area > 0 and p.area > 0 and p.intersection(vg).area >= 0.80 * p.area
                    for vg in fl_void_geoms
                ):
                    continue
                cur_p = p
                for vg in fl_void_geoms:
                    if 0.001 <= vg.area < 0.5 * cur_p.area and (
                        cur_p.contains(vg) or cur_p.intersection(vg).area >= 0.001
                    ):
                        cleaned_p = cur_p.difference(vg)
                        if not isinstance(cleaned_p, Polygon) and hasattr(cleaned_p, "geoms"):
                            parts = [g for g in cleaned_p.geoms if isinstance(g, Polygon) and g.area >= 0.5]
                            cleaned_p = max(parts, key=lambda g: g.area) if parts else Polygon()
                        if isinstance(cleaned_p, Polygon) and not cleaned_p.is_empty and cleaned_p.area >= 0.5:
                            cur_p = cleaned_p
                if isinstance(cur_p, Polygon) and cur_p.area >= 0.5:
                    cleaned_polys.append(cur_p)
            polys = cleaned_polys

        fl_extra_ops = list((cad_openings_by_floor or {}).get(fl_idx) or ())
        for idx_p, poly in enumerate(polys):
            contained = [
                txt for f_i, txt, lx, ly in real_labels
                if f_i == fl_idx and poly.contains(Point(lx, ly))
            ]
            if not contained:
                contained = [
                    txt for f_i, txt, lx, ly in bim_room_labels
                    if f_i == fl_idx and poly.contains(Point(lx, ly))
                ]
            if not contained and poly.interiors:
                ext_poly = Polygon(poly.exterior)
                contained = [
                    txt for f_i, txt, lx, ly in bim_room_labels
                    if f_i == fl_idx and ext_poly.contains(Point(lx, ly))
                    and not any(
                        j != idx_p and polys[j].area < poly.area and polys[j].contains(Point(lx, ly))
                        for j in range(len(polys))
                    )
                ]
            if contained:
                contained.sort(key=lambda t: (0 if _ROOM_TEXT_BOOST_RE.search(t) else 1, len(t)))
                rname = contained[0]
            else:
                rname = f"Room {idx_p + 1}"
            if _VOID_ONLY_RE.match(rname) or _DETAIL_CALLOUT_TEXT_RE.search(rname):
                continue
            out_rooms.append(
                _build_room_record(
                    room_id=f"bim_room_f{fl_idx}_{idx_p + 1}",
                    name=rname,
                    floor_index=fl_idx,
                    floor_name=fl_name,
                    source_sheet=src_sheet,
                    poly=poly,
                    walls_pool=fl_walls,
                    extra_openings=fl_extra_ops,
                    default_wall_h=fl_h,
                )
            )
    return out_rooms


def _extract_rooms_from_annotations(
    project_id: str,
    bim: Mapping[str, Any],
    ann: Mapping[str, Any],
    mechx: Mapping[str, Any] | None,
    sheet_ctx: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Fallback room extraction from existing non-detail-finish floor_area shapes in annotations.json."""
    cond_trade = {
        str(c.get("id")): str(c.get("trade") or "").lower()
        for c in (ann.get("conditions") or [])
        if isinstance(c, Mapping) and c.get("id")
    }
    levels = bim.get("levels") or []
    out: list[dict[str, Any]] = []
    for idx_s, sh in enumerate(ann.get("shapes") or []):
        if not isinstance(sh, Mapping):
            continue
        origin = sh.get("origin") if isinstance(sh.get("origin"), Mapping) else {}
        if origin.get("source") == "detail_finishes" or origin.get("rejected"):
            continue
        if (sh.get("measure_role") or "floor_area") != "floor_area":
            continue
        if cond_trade.get(str(sh.get("condition_id") or "")) in ("acoustical ceiling", "ceiling", "waterproofing"):
            continue
        verts = sh.get("verts_norm") or []
        sid = str(sh.get("sheet_id") or "")
        if len(verts) < 3 or not sid:
            continue
        al, w_px, h_px = _resolve_sheet_transform(project_id, sid, bim, ann, mechx)
        fl_idx = int(al.get("floor_index") or 0)
        fl_name = str(al.get("floor_name") or "").strip() or (
            str(levels[fl_idx].get("name") or f"Level {fl_idx + 1}") if 0 <= fl_idx < len(levels) else f"Level {fl_idx + 1}"
        )
        fl_h = float(levels[fl_idx].get("height_m") or 3.5) if 0 <= fl_idx < len(levels) else 3.5
        if sid not in sheet_ctx:
            sheet_ctx[sid] = {
                "sheet_id": sid,
                "alignment": al,
                "w_px": w_px,
                "h_px": h_px,
                "frame": None,
                "units_code": "m",
                "meters_per_unit": 1.0,
                "detail_regions": [],
                "floor_index": fl_idx,
                "floor_name": fl_name,
            }
        pts_m = [_px_to_world_m(al, float(v[0]) * w_px, float(v[1]) * h_px) for v in verts if len(v) >= 2]
        holes_m = [
            [_px_to_world_m(al, float(v[0]) * w_px, float(v[1]) * h_px) for v in ring if len(v) >= 2]
            for ring in (sh.get("verts_norm_holes") or [])
            if isinstance(ring, list) and len(ring) >= 3
        ]
        try:
            poly = Polygon(pts_m, [h for h in holes_m if len(h) >= 3]).buffer(0)
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(poly, Polygon) or poly.area < 0.4:
            continue
        raw_lbl = str(origin.get("room") or sh.get("label") or f"Room {idx_s + 1}").strip()
        if " — " in raw_lbl:
            raw_lbl = raw_lbl.split(" — ", 1)[1].strip()
        out.append(
            _build_room_record(
                room_id=f"ann_room_{_safe_id(str(sh.get('id') or idx_s + 1))}",
                name=raw_lbl,
                floor_index=fl_idx,
                floor_name=fl_name,
                source_sheet=sid,
                poly=poly,
                walls_pool=[],
                extra_openings=[],
                default_wall_h=fl_h,
            )
        )
    return out


# ── Room-to-Recipe Assignment Matching ────────────────────────────────────────

_ASSIGN_STOP_TOKENS = frozenset({
    "void", "hole", "shaft", "chase", "riser", "with", "and", "the", "of", "in",
    "room", "rm", "area", "zone", "space", "floor", "wall", "new",
})


def _norm_tokens(text: str) -> tuple[str, set[str]]:
    clean = " ".join(re.split(r"[^a-z0-9]+", str(text or "").lower())).strip()
    return clean, set(clean.split()) if clean else set()


def _match_assignment(room_name: str, assignments: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    if not assignments:
        return None
    r_norm, r_tokens = _norm_tokens(room_name)
    best_score = -1.0
    best_asgn: Mapping[str, Any] | None = None
    fallbacks: list[Mapping[str, Any]] = []

    for a in assignments:
        rm = str(a.get("room_match") or "").strip()
        if rm.upper() in _FALLBACK_ROOMS:
            fallbacks.append(a)
            continue
        candidates = [rm, *(a.get("room_aliases") or [])]
        local_best = 0.0
        for cand in candidates:
            c_norm, c_tokens = _norm_tokens(str(cand))
            if not c_norm:
                continue
            if c_norm == r_norm:
                local_best = max(local_best, 1000.0 + len(c_norm))
            elif re.search(r"(?<![a-z0-9])" + re.escape(c_norm) + r"(?![a-z0-9])", r_norm):
                local_best = max(local_best, 500.0 + len(c_norm))
            elif len(c_norm) >= 3 and (c_norm in r_norm or (len(r_norm) >= 3 and r_norm in c_norm)):
                local_best = max(local_best, 200.0 + len(c_norm))
            elif c_tokens and r_tokens:
                c_sig = (c_tokens - _ASSIGN_STOP_TOKENS) or c_tokens
                r_sig = (r_tokens - _ASSIGN_STOP_TOKENS) or r_tokens
                ov = len(c_sig & r_sig)
                if ov > 0:
                    local_best = max(local_best, 50.0 * ov + len(c_norm) * 0.1)
        if local_best > 0:
            score = local_best + float(a.get("confidence") or 0.0)
            if score > best_score:
                best_score = score
                best_asgn = a

    if best_asgn is not None:
        return best_asgn
    return fallbacks[0] if fallbacks else None


# ── Multi-Surface Finish Computation (Coverings + Takeoffs + Volumes) ─────────


def _band_matches_segment(
    band: Mapping[str, Any],
    seg: Mapping[str, Any],
    feature_seg_idx: int | None,
    claimed_other_indices: set[int],
) -> bool:
    faces = _normalize_faces(band.get("faces"))
    if "ALL" in faces:
        return True
    s_idx = int(seg["index"])
    if "FEATURE" in faces and feature_seg_idx is not None and s_idx == feature_seg_idx:
        return True
    if "OTHER" in faces and s_idx not in claimed_other_indices:
        return True
    return str(seg.get("face") or "").upper() in faces


def _pick_feature_segment(segments: Sequence[Mapping[str, Any]]) -> int | None:
    if not segments:
        return None
    # Prefer solid wall (0 openings) and longest span, with deterministic N -> E -> W -> S tie-break
    face_pri = {"N": 0, "E": 1, "W": 2, "S": 3}
    best = max(
        segments,
        key=lambda s: (
            1 if not (s.get("openings") or []) else 0,
            round(float(s.get("length_m") or 0.0), 3),
            -face_pri.get(str(s.get("face") or ""), 9),
        ),
    )
    return int(best["index"])


def _subtract_door_intervals(length_m: float, openings: Sequence[Mapping[str, Any]]) -> list[tuple[float, float]]:
    """Return non-door sub-intervals ``[(s0, s1), ...]`` along ``[0, length_m]`` for floor-level skirting."""
    cuts: list[tuple[float, float]] = []
    for op in openings:
        if float(op.get("sill_m") or 0.0) > 0.02:
            continue
        a = max(0.0, float(op.get("offset_m") or 0.0))
        b = min(length_m, a + float(op.get("width_m") or 0.0))
        if b > a + 1e-4:
            cuts.append((a, b))
    if not cuts:
        return [(0.0, length_m)] if length_m > 0.01 else []
    cuts.sort()
    merged: list[tuple[float, float]] = []
    for a, b in cuts:
        if merged and a <= merged[-1][1] + 1e-4:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    out: list[tuple[float, float]] = []
    cursor = 0.0
    for a, b in merged:
        if a - cursor > 0.01:
            out.append((cursor, a))
        cursor = max(cursor, b)
    if length_m - cursor > 0.01:
        out.append((cursor, length_m))
    return out


def compute_finish_takeoffs_and_coverings(
    project_id: str,
    finishes_doc: Mapping[str, Any] | None = None,
    *,
    bim_model: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute exact 3D BIM coverings, Takeoff Canvas shapes/conditions, and m²/m/m³ material totals."""
    import main as _main

    doc = normalize_doc(finishes_doc) if finishes_doc is not None else load_detail_finishes(project_id)
    materials_by_code: dict[str, dict[str, Any]] = {m["code"]: dict(m) for m in doc["materials"]}
    assignments = list(doc["assignments"])

    if bim_model is not None:
        bim = dict(bim_model)
    else:
        import bim_model as _bm
        bim = _bm.load_bim(project_id)

    try:
        with project_write_lock(project_id), _main._ANN_LOCK:
            ann = _main._read_annotations(project_id)
    except Exception:  # noqa: BLE001
        ann = {"sheets": [], "conditions": [], "shapes": []}

    mechx: Mapping[str, Any] | None = None
    mep_path = store.PROJECTS_DIR / project_id / "mep_model.json"
    if mep_path.is_file():
        try:
            raw_mep = json.loads(mep_path.read_text(encoding="utf-8"))
            mechx = raw_mep.get("mechx") if isinstance(raw_mep, Mapping) else None
        except (OSError, ValueError):
            mechx = None

    void_polys_by_floor: dict[int, list[Polygon]] = {}
    cad_rooms, sheet_ctx, text_labels, cad_openings_by_floor = _collect_cad_sheet_data(
        project_id, bim, ann, mechx, void_polys_out=void_polys_by_floor
    )
    bim_rooms = _extract_rooms_from_bim(
        project_id,
        bim,
        ann,
        mechx,
        text_labels,
        sheet_ctx,
        cad_openings_by_floor,
        void_polys_by_floor=void_polys_by_floor,
    )

    # Combine rooms cleanly: BIM wall rooms take alignment priority; append any CAD rooms on floors/areas not covered
    rooms: list[dict[str, Any]] = list(bim_rooms)
    for cr in cad_rooms:
        cpoly = cr["_poly"]
        dup = False
        for br in bim_rooms:
            if br["floor_index"] != cr["floor_index"]:
                continue
            bpoly = br["_poly"]
            union_a = cpoly.union(bpoly).area
            if union_a > 0 and (cpoly.intersection(bpoly).area / union_a) >= 0.60:
                # Preserve exact CAD bulge/hole metadata and CAD room name if BIM room was generic
                if br["name"].startswith("Room ") and not cr["name"].startswith("Room "):
                    br["name"] = cr["name"]
                if (cr.get("cad_outer_raw") and not br.get("cad_outer_raw")) or (cr.get("holes_m") and not br.get("holes_m")):
                    br["cad_outer_raw"] = cr["cad_outer_raw"]
                    br["cad_holes_raw"] = cr["cad_holes_raw"]
                    br["polygon_m"] = cr["polygon_m"]
                    br["holes_m"] = cr["holes_m"]
                    br["area_m2"] = cr["area_m2"]
                    br["perimeter_m"] = cr["perimeter_m"]
                    if cr.get("segments") and len(cr["segments"]) > len(br.get("segments") or []):
                        old_segs = list(br.get("segments") or [])
                        new_segs = copy.deepcopy(cr["segments"])
                        for nsg in new_segs:
                            if not nsg.get("openings"):
                                for osg in old_segs:
                                    if osg.get("openings") and osg.get("face") == nsg.get("face"):
                                        nsg["openings"] = _project_openings_onto_edge(
                                            nsg["center_start_m"][0], nsg["center_start_m"][1],
                                            nsg["center_end_m"][0], nsg["center_end_m"][1],
                                            [{
                                                "x1_m": osg["center_start_m"][0], "y1_m": osg["center_start_m"][1],
                                                "x2_m": osg["center_end_m"][0], "y2_m": osg["center_end_m"][1],
                                                "openings": osg["openings"],
                                            }],
                                            [],
                                        )
                                        break
                        br["segments"] = new_segs
                dup = True
                break
        if not dup:
            rooms.append(cr)

    if not rooms:
        rooms = _extract_rooms_from_annotations(project_id, bim, ann, mechx, sheet_ctx)

    def _mat_or_fallback(code: str, fallback_cat: str) -> dict[str, Any]:
        up = code.strip().upper()
        if up in materials_by_code:
            return materials_by_code[up]
        return normalize_material({"code": up, "name": up, "category": fallback_cat})

    def _to_norm(sid: str, pt_m: Sequence[float]) -> list[float]:
        ctx = sheet_ctx.get(sid)
        if not ctx:
            return [0.1, 0.1]
        return _world_m_to_norm(ctx["alignment"], ctx["w_px"], ctx["h_px"], float(pt_m[0]), float(pt_m[1]))

    def _to_cad_world_poly(sid: str, poly_m: Sequence[Sequence[float]], holes_m: Sequence[Sequence[Sequence[float]]], raw_outer=None, raw_holes=None) -> dict[str, Any] | None:
        ctx = sheet_ctx.get(sid)
        if not ctx or not ctx.get("frame"):
            return None
        frame = ctx["frame"]
        outer = [list(p) for p in raw_outer] if raw_outer else [
            _world_m_to_cad_xy(ctx["alignment"], ctx["w_px"], ctx["h_px"], frame, pt[0], pt[1]) for pt in poly_m
        ]
        holes = [[list(p) for p in h] for h in raw_holes] if raw_holes else [
            [_world_m_to_cad_xy(ctx["alignment"], ctx["w_px"], ctx["h_px"], frame, pt[0], pt[1]) for pt in ring]
            for ring in holes_m
        ]
        return {
            "schema": "cad_world_v1",
            "units_code": ctx["units_code"],
            "meters_per_unit": ctx["meters_per_unit"],
            "detail_regions": ctx["detail_regions"],
            "outer": outer,
            "holes": holes,
            "closed": True,
        }

    def _to_cad_world_line(sid: str, p1_m: Sequence[float], p2_m: Sequence[float]) -> dict[str, Any] | None:
        ctx = sheet_ctx.get(sid)
        if not ctx or not ctx.get("frame"):
            return None
        frame = ctx["frame"]
        c1 = _world_m_to_cad_xy(ctx["alignment"], ctx["w_px"], ctx["h_px"], frame, p1_m[0], p1_m[1])
        c2 = _world_m_to_cad_xy(ctx["alignment"], ctx["w_px"], ctx["h_px"], frame, p2_m[0], p2_m[1])
        return {
            "schema": "cad_world_v1",
            "units_code": ctx["units_code"],
            "meters_per_unit": ctx["meters_per_unit"],
            "detail_regions": ctx["detail_regions"],
            "entities": [{"type": "LINE", "x1": c1[0], "y1": c1[1], "x2": c2[0], "y2": c2[1]}],
        }

    levels = bim.get("levels") or []
    bim_coverings: list[dict[str, Any]] = []
    takeoff_shapes: list[dict[str, Any]] = []
    used_conditions: dict[str, dict[str, Any]] = {}
    material_totals: dict[str, dict[str, Any]] = {}
    rooms_matched = 0
    matched_room_summaries: list[dict[str, Any]] = []

    def _ensure_condition(mat: dict[str, Any]) -> str:
        code = mat["code"]
        cid = f"df_{re.sub(r'[^a-zA-Z0-9]+', '_', code.lower()).strip('_')}"
        if cid not in used_conditions:
            meta = _CATEGORY_META.get(mat["category"], _CATEGORY_META["floor_ceramic"])
            full_name = f"{code} — {mat['name']}" if code.lower() not in mat["name"].lower() else mat["name"]
            waste_pct_val = float(mat.get("waste_pct") or 0.0)
            waste_frac = round(waste_pct_val / 100.0, 6)
            unit_u = "lf" if meta["measure_role"] == "linear" else "sf"
            basis_u = (
                "perimeter_lf"
                if meta["measure_role"] == "linear"
                else ("wall_sf" if meta["measure_role"] == "surface_area" else "area_sf")
            )
            used_conditions[cid] = {
                "id": cid,
                "name": full_name,
                "finish_tag": code,
                "tag": code,
                "trade": meta["trade"],
                "measure_kind": meta["measure_kind"],
                "measure_role": meta["measure_role"],
                "color": mat["color_hex"],
                "fill": mat["color_hex"],
                "thickness_mm": mat["thickness_mm"],
                "waste_pct": waste_pct_val,
                "material_waste_pct": waste_pct_val,
                "buildup": [{
                    "key": f"df_bld_{cid}",
                    "item": full_name,
                    "role": "finish",
                    "cost_category": "material",
                    "unit": unit_u,
                    "basis": basis_u,
                    "waste_pct": waste_frac,
                    "waste_src": "condition",
                    "src": "detail_finishes",
                    "spec": str(mat.get("notes") or mat["name"] or "")[:200],
                }],
                "category": mat["category"],
                "finish_category": mat["category"],
                "detail_finish": True,
                "detail_finishes_source": "detail_finishes",
                **({"labor_class": meta["labor_class"]} if meta.get("labor_class") else {}),
            }
        return cid

    def _accumulate_material(mat: dict[str, Any], *, area_m2: float = 0.0, length_m: float = 0.0, volume_m3: float = 0.0) -> None:
        code = mat["code"]
        bucket = material_totals.setdefault(code, {
            "code": code,
            "name": mat["name"],
            "category": mat["category"],
            "surface": mat["surface"],
            "unit": mat["unit"],
            "area_m2": 0.0,
            "length_m": 0.0,
            "volume_m3": 0.0,
            "thickness_mm": mat["thickness_mm"],
            "waste_pct": mat["waste_pct"],
            "color_hex": mat["color_hex"],
        })
        bucket["area_m2"] = round(bucket["area_m2"] + area_m2, 4)
        bucket["length_m"] = round(bucket["length_m"] + length_m, 4)
        bucket["volume_m3"] = round(bucket["volume_m3"] + volume_m3, 6)

    for r_idx, rm in enumerate(rooms):
        asgn = _match_assignment(rm["name"], assignments)
        if asgn is None:
            continue
        rooms_matched += 1
        sid = rm["source_sheet"] or next(iter(sheet_ctx.keys()), "A-101.cad")
        fl_idx = int(rm["floor_index"])
        fl_name = rm["floor_name"]
        room_name = rm["name"]
        area_label = f"{fl_name} — {room_name}" if fl_name else room_name
        poly_m = rm["polygon_m"]
        holes_m = rm["holes_m"]
        room_area_m2 = float(rm["area_m2"])
        room_perim_m = float(rm["perimeter_m"])
        segs = rm["segments"]
        asgn_src = str(asgn.get("source_sheet") or sid)

        lv_ceil = (
            _opt_num(levels[fl_idx].get("ceiling_height_m"))
            if (0 <= fl_idx < len(levels) and isinstance(levels[fl_idx], Mapping))
            else None
        )
        ceil_h_m = float(asgn.get("ceiling_height_m") or lv_ceil or 2.8)
        riser_m = max(0.0, float(asgn.get("drop_ceiling_riser_m") or 0.0))

        # Precompute net floor-level perimeter (deducting door openings with sill == 0)
        door_sill0_w = sum(
            float(op["width_m"])
            for sg in segs
            for op in sg.get("openings") or []
            if float(op.get("sill_m") or 0.0) <= 0.02
        )
        net_perim_m = max(0.0, room_perim_m - door_sill0_w)

        poly_norm = [_to_norm(sid, pt) for pt in poly_m]
        holes_norm = [[_to_norm(sid, pt) for pt in ring] for ring in holes_m if len(ring) >= 3]
        room_applied: dict[str, Any] = {
            "room_id": rm["id"],
            "room": room_name,
            "floor_index": fl_idx,
            "floor_name": fl_name,
            "assignment_id": asgn["id"],
            "room_match": asgn["room_match"],
            "area_m2": round(room_area_m2, 4),
            "perimeter_m": round(room_perim_m, 4),
        }

        # 1. Floor Finish
        if asgn.get("floor_code"):
            mat = _mat_or_fallback(str(asgn["floor_code"]), "floor_ceramic")
            thick_mm = float(mat["thickness_mm"])
            vol_m3 = round(room_area_m2 * (thick_mm / 1000.0), 6)
            cid = _ensure_condition(mat)
            cov_id = f"cov_floor_{_safe_id(rm['id'])}_{_safe_id(mat['code'])}"
            bim_coverings.append({
                "id": cov_id,
                "kind": "covering",
                "type": "covering",
                "subtype": "floor",
                "discipline": "architectural",
                "name": f"{mat['code']} — {room_name} Floor",
                "code": mat["code"],
                "material_code": mat["code"],
                "material_name": mat["name"],
                "category": mat["category"],
                "room": room_name,
                "floor_index": fl_idx,
                "polygon_m": poly_m,
                **({"holes_m": holes_m} if holes_m else {}),
                "z_from_m": 0.0,
                "z_to_m": round(max(0.002, thick_mm / 1000.0), 4),
                "z_offset_m": 0.0,
                "thickness_mm": thick_mm,
                "waste_pct": float(mat["waste_pct"]),
                "area_m2": round(room_area_m2, 4),
                "length_m": 0.0,
                "volume_m3": vol_m3,
                "color_hex": mat["color_hex"],
                "source": "detail_finishes",
                "source_sheet": mat.get("source_sheet") or asgn_src,
                "manual_edit": False,
                "reviewed": False,
            })
            cw_poly = _to_cad_world_poly(
                sid, poly_m, holes_m, rm.get("cad_outer_raw"), rm.get("cad_holes_raw")
            )
            if cw_poly is not None:
                cw_poly["thickness_mm"] = thick_mm
            takeoff_shapes.append({
                "id": f"df_shp_floor_{r_idx + 1}_{_safe_id(mat['code'])}",
                "sheet_id": sid,
                "condition_id": cid,
                "measure_role": "floor_area",
                "label": area_label,
                "thickness_mm": thick_mm,
                "verts_norm": poly_norm,
                **({"verts_norm_holes": holes_norm} if holes_norm else {}),
                **({"cad_world": cw_poly} if cw_poly is not None else {}),
                "computed": {
                    "area_m2": round(room_area_m2, 4),
                    "area_sf": round(room_area_m2 * SQFT_PER_M2, 6),
                    "perimeter_lf": round(room_perim_m * FT_PER_M, 6),
                    "length_m": round(room_perim_m, 4),
                    "thickness_mm": thick_mm,
                    "volume_m3": vol_m3,
                },
                "origin": {
                    "source": "detail_finishes",
                    "actor": "ai:detail_finishes",
                    "reviewed": True,
                    "subtype": "floor",
                    "material_code": mat["code"],
                    "category": mat["category"],
                    "room": room_name,
                    "source_sheet": mat.get("source_sheet") or asgn_src,
                },
            })
            _accumulate_material(mat, area_m2=room_area_m2, volume_m3=vol_m3)
            room_applied["floor_code"] = mat["code"]

        # 2. Ceiling Finish (with drop_ceiling_riser_m)
        if asgn.get("ceiling_code"):
            mat = _mat_or_fallback(str(asgn["ceiling_code"]), "ceiling")
            thick_mm = float(mat["thickness_mm"])
            clg_area_m2 = round(room_area_m2 + room_perim_m * riser_m, 6)
            vol_m3 = round(clg_area_m2 * (thick_mm / 1000.0), 6)
            cid = _ensure_condition(mat)
            cov_id = f"cov_ceil_{_safe_id(rm['id'])}_{_safe_id(mat['code'])}"
            bim_coverings.append({
                "id": cov_id,
                "kind": "covering",
                "type": "covering",
                "subtype": "ceiling",
                "discipline": "architectural",
                "name": f"{mat['code']} — {room_name} Ceiling",
                "code": mat["code"],
                "material_code": mat["code"],
                "material_name": mat["name"],
                "category": mat["category"],
                "room": room_name,
                "floor_index": fl_idx,
                "polygon_m": poly_m,
                **({"holes_m": holes_m} if holes_m else {}),
                "z_from_m": round(ceil_h_m, 4),
                "z_to_m": round(ceil_h_m + max(0.004, thick_mm / 1000.0), 4),
                "z_offset_m": round(ceil_h_m, 4),
                "drop_ceiling_riser_m": riser_m,
                "thickness_mm": thick_mm,
                "waste_pct": float(mat["waste_pct"]),
                "area_m2": round(clg_area_m2, 4),
                "length_m": 0.0,
                "volume_m3": vol_m3,
                "color_hex": mat["color_hex"],
                "source": "detail_finishes",
                "source_sheet": mat.get("source_sheet") or asgn_src,
                "manual_edit": False,
                "reviewed": False,
            })
            cw_clg = (
                _to_cad_world_poly(sid, poly_m, holes_m, rm.get("cad_outer_raw"), rm.get("cad_holes_raw"))
                if riser_m <= 1e-6
                else None
            )
            if cw_clg is not None:
                cw_clg["thickness_mm"] = thick_mm
            takeoff_shapes.append({
                "id": f"df_shp_ceil_{r_idx + 1}_{_safe_id(mat['code'])}",
                "sheet_id": sid,
                "condition_id": cid,
                "measure_role": "floor_area",
                "label": area_label,
                "thickness_mm": thick_mm,
                "drop_ceiling_riser_m": riser_m,
                "verts_norm": poly_norm,
                **({"verts_norm_holes": holes_norm} if holes_norm else {}),
                **({"cad_world": cw_clg} if cw_clg is not None else {}),
                "computed": {
                    "area_m2": round(clg_area_m2, 4),
                    "area_sf": round(clg_area_m2 * SQFT_PER_M2, 6),
                    "perimeter_lf": round(room_perim_m * FT_PER_M, 6),
                    "length_m": round(room_perim_m, 4),
                    "ceiling_height_m": ceil_h_m,
                    "drop_ceiling_riser_m": riser_m,
                    "thickness_mm": thick_mm,
                    "volume_m3": vol_m3,
                },
                "origin": {
                    "source": "detail_finishes",
                    "actor": "ai:detail_finishes",
                    "reviewed": True,
                    "subtype": "ceiling",
                    "drop_ceiling_riser_m": riser_m,
                    "material_code": mat["code"],
                    "category": mat["category"],
                    "room": room_name,
                    "source_sheet": mat.get("source_sheet") or asgn_src,
                },
            })
            _accumulate_material(mat, area_m2=clg_area_m2, volume_m3=vol_m3)
            room_applied["ceiling_code"] = mat["code"]

        # 3. Wall Bands (multi-height bands + face selection + exact Z-clipped opening deductions)
        bands = list(asgn.get("wall_bands") or [])
        feature_idx = _pick_feature_segment(segs)
        specific_claims: set[int] = set()
        for wb in bands:
            faces_u = _normalize_faces(wb.get("faces"))
            if "ALL" not in faces_u and "OTHER" not in faces_u:
                for sg in segs:
                    if ("FEATURE" in faces_u and feature_idx == sg["index"]) or (sg["face"] in faces_u):
                        specific_claims.add(int(sg["index"]))

        for b_idx, wb in enumerate(bands):
            mat = _mat_or_fallback(str(wb["code"]), "wall_paint")
            thick_mm = float(mat["thickness_mm"])
            z0 = max(0.0, float(wb["z_from_m"]))
            z1 = max(z0, float(wb["z_to_m"]))
            band_h = z1 - z0
            if band_h <= 1e-4:
                continue
            cid = _ensure_condition(mat)
            for sg in segs:
                if not _band_matches_segment(wb, sg, feature_idx, specific_claims):
                    continue
                L_m = float(sg["length_m"])
                gross_m2 = L_m * band_h
                open_m2 = 0.0
                clipped_ops: list[dict[str, Any]] = []
                for op in sg.get("openings") or []:
                    op_w = float(op["width_m"])
                    op_h = float(op["height_m"])
                    op_sill = float(op["sill_m"])
                    z_overlap = max(0.0, min(z1, op_sill + op_h) - max(z0, op_sill))
                    if z_overlap > 1e-4 and op_w > 1e-4:
                        open_m2 += op_w * z_overlap
                        clipped_ops.append({
                            **op,
                            "band_overlap_m": round(z_overlap, 4),
                            "deduct_m2": round(op_w * z_overlap, 4),
                        })
                net_m2 = max(0.0, gross_m2 - open_m2)
                if net_m2 <= 1e-5:
                    continue
                vol_m3 = round(net_m2 * (thick_mm / 1000.0), 6)

                cov_id = f"cov_wb_{_safe_id(rm['id'])}_{b_idx + 1}_{sg['index']}_{_safe_id(mat['code'])}"
                bim_coverings.append({
                    "id": cov_id,
                    "kind": "covering",
                    "type": "covering",
                    "subtype": "wall_band",
                    "discipline": "architectural",
                    "name": f"{mat['code']} — {room_name} ({sg['face']} {z0:g}-{z1:g}m)",
                    "code": mat["code"],
                    "material_code": mat["code"],
                    "material_name": mat["name"],
                    "category": mat["category"],
                    "room": room_name,
                    "floor_index": fl_idx,
                    "face": sg["face"],
                    "start_m": list(sg["start_m"]),
                    "end_m": list(sg["end_m"]),
                    "normal_m": list(sg["normal_m"]),
                    "z_from_m": round(z0, 4),
                    "z_to_m": round(z1, 4),
                    "z_offset_m": round(z0, 4),
                    "openings": clipped_ops,
                    "thickness_mm": thick_mm,
                    "waste_pct": float(mat["waste_pct"]),
                    "length_m": round(L_m, 4),
                    "gross_area_m2": round(gross_m2, 4),
                    "openings_m2": round(min(open_m2, gross_m2), 4),
                    "area_m2": round(net_m2, 4),
                    "volume_m3": vol_m3,
                    "color_hex": mat["color_hex"],
                    "source": "detail_finishes",
                    "source_sheet": mat.get("source_sheet") or asgn_src,
                    "manual_edit": False,
                    "reviewed": False,
                })

                p1_n = _to_norm(sid, sg["center_start_m"])
                p2_n = _to_norm(sid, sg["center_end_m"])
                cw_line = _to_cad_world_line(sid, sg["center_start_m"], sg["center_end_m"])
                if cw_line is not None:
                    cw_line["thickness_mm"] = thick_mm
                open_sf = round(min(open_m2, gross_m2) * SQFT_PER_M2, 6)
                gross_sf = round(gross_m2 * SQFT_PER_M2, 6)
                net_sf = round(net_m2 * SQFT_PER_M2, 6)
                takeoff_shapes.append({
                    "id": f"df_shp_wb_{r_idx + 1}_{b_idx + 1}_{sg['index']}_{_safe_id(mat['code'])}",
                    "sheet_id": sid,
                    "condition_id": cid,
                    "measure_role": "surface_area",
                    "label": area_label,
                    "height_ft": round(band_h * FT_PER_M, 6),
                    "thickness_mm": thick_mm,
                    "wall": {"z_from_m": round(z0, 4), "z_to_m": round(z1, 4), "face": sg["face"]},
                    "verts_norm": [p1_n, p2_n],
                    **({"cad_world": cw_line} if cw_line is not None else {}),
                    "computed": {
                        "area_m2": round(net_m2, 4),
                        "area_sf": net_sf,
                        "wall_sf": gross_sf,
                        "wall_sf_net": net_sf,
                        "openings_sf": open_sf,
                        "openings_m2": round(min(open_m2, gross_m2), 4),
                        "perimeter_lf": round(L_m * FT_PER_M, 6),
                        "length_m": round(L_m, 4),
                        "thickness_mm": thick_mm,
                        "volume_m3": vol_m3,
                    },
                    "origin": {
                        "source": "detail_finishes",
                        "actor": "ai:detail_finishes",
                        "reviewed": True,
                        "subtype": "wall_band",
                        "z_from_m": round(z0, 4),
                        "z_to_m": round(z1, 4),
                        "face": sg["face"],
                        "segment_index": sg["index"],
                        "material_code": mat["code"],
                        "category": mat["category"],
                        "room": room_name,
                        "source_sheet": mat.get("source_sheet") or asgn_src,
                        "derived": {
                            "openings_sf": open_sf,
                            "openings_m2": round(min(open_m2, gross_m2), 4),
                            "gross_sf": gross_sf,
                            "gross_m2": round(gross_m2, 4),
                            "openings": [str(op.get("tag") or op.get("kind") or "OP") for op in clipped_ops],
                        },
                    },
                })
                _accumulate_material(mat, area_m2=net_m2, volume_m3=vol_m3)

        # 4. Skirting / Plint (linear net run minus sill=0 doors)
        sk_h = float(asgn.get("skirting_height_m") or 0.0)
        if asgn.get("skirting_code") and sk_h > 0.0:
            mat = _mat_or_fallback(str(asgn["skirting_code"]), "skirting")
            thick_mm = float(mat["thickness_mm"])
            cid = _ensure_condition(mat)
            for sg in segs:
                L_m = float(sg["length_m"])
                door_ops = [op for op in (sg.get("openings") or []) if float(op.get("sill_m") or 0.0) <= 0.02]
                sub_intervals = _subtract_door_intervals(L_m, door_ops)
                seg_net_len = sum(b - a for a, b in sub_intervals)
                if seg_net_len <= 0.01:
                    continue
                sk_area_m2 = round(seg_net_len * sk_h, 6)
                sk_vol_m3 = round(sk_area_m2 * (thick_mm / 1000.0), 6)
                cov_id = f"cov_sk_{_safe_id(rm['id'])}_{sg['index']}_{_safe_id(mat['code'])}"
                bim_coverings.append({
                    "id": cov_id,
                    "kind": "covering",
                    "type": "covering",
                    "subtype": "skirting",
                    "discipline": "architectural",
                    "name": f"{mat['code']} — {room_name} Skirting ({sg['face']})",
                    "code": mat["code"],
                    "material_code": mat["code"],
                    "material_name": mat["name"],
                    "category": mat["category"],
                    "room": room_name,
                    "floor_index": fl_idx,
                    "face": sg["face"],
                    "start_m": list(sg["start_m"]),
                    "end_m": list(sg["end_m"]),
                    "normal_m": list(sg["normal_m"]),
                    "z_from_m": 0.0,
                    "z_to_m": round(sk_h, 4),
                    "z_offset_m": 0.0,
                    "openings": door_ops,
                    "thickness_mm": thick_mm,
                    "waste_pct": float(mat["waste_pct"]),
                    "length_m": round(seg_net_len, 4),
                    "area_m2": round(sk_area_m2, 4),
                    "volume_m3": sk_vol_m3,
                    "color_hex": mat["color_hex"],
                    "source": "detail_finishes",
                    "source_sheet": mat.get("source_sheet") or asgn_src,
                    "manual_edit": False,
                    "reviewed": False,
                })

                # Emit linear takeoff per contiguous non-door sub-segment so verts_norm & cad_world never double-deduct doors
                cs = sg["center_start_m"]
                ce = sg["center_end_m"]
                ux_s = (ce[0] - cs[0]) / max(1e-9, L_m)
                uy_s = (ce[1] - cs[1]) / max(1e-9, L_m)
                for sub_i, (sa, sb) in enumerate(sub_intervals):
                    sub_len = sb - sa
                    sub_area = round(sub_len * sk_h, 6)
                    sub_vol = round(sub_area * (thick_mm / 1000.0), 6)
                    pa_m = [cs[0] + ux_s * sa, cs[1] + uy_s * sa]
                    pb_m = [cs[0] + ux_s * sb, cs[1] + uy_s * sb]
                    cw_sk = _to_cad_world_line(sid, pa_m, pb_m)
                    if cw_sk is not None:
                        cw_sk["thickness_mm"] = thick_mm
                        cw_sk["skirting_height_m"] = sk_h
                    takeoff_shapes.append({
                        "id": f"df_shp_sk_{r_idx + 1}_{sg['index']}_{sub_i}_{_safe_id(mat['code'])}",
                        "sheet_id": sid,
                        "condition_id": cid,
                        "measure_role": "linear",
                        "label": area_label,
                        "thickness_mm": thick_mm,
                        "skirting_height_m": sk_h,
                        "verts_norm": [_to_norm(sid, pa_m), _to_norm(sid, pb_m)],
                        **({"cad_world": cw_sk} if cw_sk is not None else {}),
                        "computed": {
                            "perimeter_lf": round(sub_len * FT_PER_M, 6),
                            "length_m": round(sub_len, 4),
                            "area_m2": round(sub_area, 4),
                            "skirting_face_m2": round(sub_area, 4),
                            "thickness_mm": thick_mm,
                            "volume_m3": sub_vol,
                        },
                        "origin": {
                            "source": "detail_finishes",
                            "actor": "ai:detail_finishes",
                            "reviewed": True,
                            "subtype": "skirting",
                            "face": sg["face"],
                            "segment_index": sg["index"],
                            "skirting_height_m": sk_h,
                            "material_code": mat["code"],
                            "category": mat["category"],
                            "room": room_name,
                            "source_sheet": mat.get("source_sheet") or asgn_src,
                        },
                    })
                _accumulate_material(mat, area_m2=sk_area_m2, length_m=seg_net_len, volume_m3=sk_vol_m3)
            room_applied["skirting_code"] = mat["code"]

        # 5. Waterproofing (floor area + net perimeter * upturn_m)
        if asgn.get("waterproofing_code"):
            mat = _mat_or_fallback(str(asgn["waterproofing_code"]), "waterproofing")
            thick_mm = float(mat["thickness_mm"])
            upturn_m = max(0.0, float(asgn.get("waterproofing_upturn_m") or 0.0))
            wp_area_m2 = round(room_area_m2 + net_perim_m * upturn_m, 6)
            wp_vol_m3 = round(wp_area_m2 * (thick_mm / 1000.0), 6)
            cid = _ensure_condition(mat)
            cov_id = f"cov_wp_{_safe_id(rm['id'])}_{_safe_id(mat['code'])}"
            bim_coverings.append({
                "id": cov_id,
                "kind": "covering",
                "type": "covering",
                "subtype": "waterproofing",
                "discipline": "architectural",
                "name": f"{mat['code']} — {room_name} Waterproofing",
                "code": mat["code"],
                "material_code": mat["code"],
                "material_name": mat["name"],
                "category": mat["category"],
                "room": room_name,
                "floor_index": fl_idx,
                "polygon_m": poly_m,
                **({"holes_m": holes_m} if holes_m else {}),
                "z_from_m": 0.0,
                "z_to_m": round(max(0.002, thick_mm / 1000.0), 4),
                "z_offset_m": 0.0,
                "upturn_m": upturn_m,
                "net_perimeter_m": round(net_perim_m, 4),
                "thickness_mm": thick_mm,
                "waste_pct": float(mat["waste_pct"]),
                "area_m2": round(wp_area_m2, 4),
                "length_m": 0.0,
                "volume_m3": wp_vol_m3,
                "color_hex": mat["color_hex"],
                "source": "detail_finishes",
                "source_sheet": mat.get("source_sheet") or asgn_src,
                "manual_edit": False,
                "reviewed": False,
            })
            cw_wp = (
                _to_cad_world_poly(sid, poly_m, holes_m, rm.get("cad_outer_raw"), rm.get("cad_holes_raw"))
                if upturn_m <= 1e-6
                else None
            )
            if cw_wp is not None:
                cw_wp["thickness_mm"] = thick_mm
            takeoff_shapes.append({
                "id": f"df_shp_wp_{r_idx + 1}_{_safe_id(mat['code'])}",
                "sheet_id": sid,
                "condition_id": cid,
                "measure_role": "floor_area",
                "label": area_label,
                "thickness_mm": thick_mm,
                "upturn_m": upturn_m,
                "net_perimeter_m": round(net_perim_m, 4),
                "verts_norm": poly_norm,
                **({"verts_norm_holes": holes_norm} if holes_norm else {}),
                **({"cad_world": cw_wp} if cw_wp is not None else {}),
                "computed": {
                    "area_m2": round(wp_area_m2, 4),
                    "area_sf": round(wp_area_m2 * SQFT_PER_M2, 6),
                    "perimeter_lf": round(net_perim_m * FT_PER_M, 6),
                    "length_m": round(net_perim_m, 4),
                    "floor_area_m2": round(room_area_m2, 4),
                    "net_perimeter_m": round(net_perim_m, 4),
                    "upturn_m": upturn_m,
                    "thickness_mm": thick_mm,
                    "volume_m3": wp_vol_m3,
                },
                "origin": {
                    "source": "detail_finishes",
                    "actor": "ai:detail_finishes",
                    "reviewed": True,
                    "subtype": "waterproofing",
                    "upturn_m": upturn_m,
                    "net_perimeter_m": round(net_perim_m, 4),
                    "material_code": mat["code"],
                    "category": mat["category"],
                    "room": room_name,
                    "source_sheet": mat.get("source_sheet") or asgn_src,
                },
            })
            _accumulate_material(mat, area_m2=wp_area_m2, volume_m3=wp_vol_m3)
            room_applied["waterproofing_code"] = mat["code"]

        matched_room_summaries.append(room_applied)

    totals_list = sorted(material_totals.values(), key=lambda x: (x["category"], x["code"]))
    applied_summary = {
        "rooms_matched": rooms_matched,
        "rooms_total": len(rooms),
        "coverings_count": len(bim_coverings),
        "takeoff_shapes_count": len(takeoff_shapes),
        "totals_by_material": totals_list,
    }
    clean_rooms = [{k: v for k, v in rm.items() if k != "_poly"} for rm in rooms]

    return {
        "project_id": project_id,
        "rooms": clean_rooms,
        "matched_rooms": matched_room_summaries,
        "bim_coverings": bim_coverings,
        "conditions": list(used_conditions.values()),
        "takeoff_shapes": takeoff_shapes,
        "sheet_contexts": {
            sid: {
                "sheet_id": sid,
                "units_code": ctx.get("units_code") or "mm",
                "units_per_px": (
                    ctx["units_per_px"]
                    if ctx.get("units_per_px") is not None
                    else round(float(ctx["alignment"].get("meters_per_px") or 0.02) * FT_PER_M, 12)
                ),
                "floor_name": ctx["floor_name"],
            }
            for sid, ctx in sheet_ctx.items()
        },
        "applied_summary": applied_summary,
    }


def _sync_takeoffs_to_annotations(
    project_id: str,
    conditions: Sequence[Mapping[str, Any]],
    takeoff_shapes: Sequence[Mapping[str, Any]],
    sheet_contexts: Mapping[str, Mapping[str, Any]],
) -> int:
    """Merge detail-finishes conditions & shapes into ``annotations.json`` without touching user shapes."""
    import main as _main

    superseded = _superseded_source_names(project_id)
    with project_write_lock(project_id), _main._ANN_LOCK:
        ann = _main._read_annotations(project_id)

        # Ensure every referenced sheet is registered with scale so canvas/BOQ stays calibrated
        existing_sheets = [
            s for s in (ann.get("sheets") or [])
            if isinstance(s, dict) and s.get("sheet_id") and page_tools.parse_key(str(s["sheet_id"]))[0] not in superseded
        ]
        by_sheet = {
            page_tools.parse_key(str(s.get("sheet_id") or "")): s
            for s in existing_sheets
        }
        for sid, sctx in sheet_contexts.items():
            pk = page_tools.parse_key(sid)
            if pk[0] in superseded:
                continue
            if pk not in by_sheet:
                new_s = {
                    "sheet_id": sid,
                    **({"units_per_px": sctx["units_per_px"]} if float(sctx.get("units_per_px") or 0) > 0 else {}),
                }
                existing_sheets.append(new_s)
                by_sheet[pk] = new_s
            elif not by_sheet[pk].get("units_per_px") and float(sctx.get("units_per_px") or 0) > 0:
                by_sheet[pk]["units_per_px"] = sctx["units_per_px"]
        ann["sheets"] = existing_sheets

        # Keep all user/agent shapes not generated by detail_finishes
        kept_shapes = [
            s for s in (ann.get("shapes") or [])
            if isinstance(s, dict) and (s.get("origin") or {}).get("source") != "detail_finishes"
        ]

        # Reconcile conditions (preserve existing user buildup/pricing/trade while updating finish metadata)
        cur_conds = [dict(c) for c in (ann.get("conditions") or []) if isinstance(c, dict)]
        by_cid = {str(c.get("id")): c for c in cur_conds if c.get("id")}
        by_tag = {
            str(c.get("finish_tag") or c.get("tag") or "").strip().upper(): c
            for c in cur_conds
            if str(c.get("finish_tag") or c.get("tag") or "").strip()
        }

        cid_remap: dict[str, str] = {}
        active_cids: set[str] = set()
        for cond in conditions:
            orig_cid = str(cond["id"])
            tag_u = str(cond.get("finish_tag") or "").strip().upper()
            target = by_cid.get(orig_cid) or by_tag.get(tag_u)
            if target is not None:
                cid_remap[orig_cid] = str(target["id"])
                active_cids.add(str(target["id"]))
                target["thickness_mm"] = cond["thickness_mm"]
                target["category"] = cond["category"]
                target["material_waste_pct"] = cond["material_waste_pct"]
                if not target.get("color"):
                    target["color"] = cond["color"]
                if not target.get("fill"):
                    target["fill"] = cond.get("fill") or cond["color"]
                if target.get("detail_finishes_source") == "detail_finishes":
                    target["name"] = cond["name"]
                    target["trade"] = cond["trade"]
                    target["measure_kind"] = cond["measure_kind"]
                    target["measure_role"] = cond["measure_role"]
                    target["color"] = cond["color"]
                    target["fill"] = cond.get("fill") or cond["color"]
                    target["waste_pct"] = cond["waste_pct"]
                    cur_bu = target.get("buildup")
                    if not cur_bu or (
                        isinstance(cur_bu, list)
                        and all(isinstance(r, Mapping) and r.get("src") == "detail_finishes" for r in cur_bu)
                    ):
                        target["buildup"] = copy.deepcopy(cond.get("buildup") or [])
                elif not target.get("buildup") and cond.get("buildup"):
                    target["buildup"] = copy.deepcopy(cond["buildup"])
                    target["waste_pct"] = cond["waste_pct"]
            else:
                new_c = copy.deepcopy(dict(cond))
                cur_conds.append(new_c)
                by_cid[orig_cid] = new_c
                if tag_u:
                    by_tag[tag_u] = new_c
                cid_remap[orig_cid] = orig_cid
                active_cids.add(orig_cid)

        # Clean up orphaned detail_finishes conditions that no longer have shapes
        kept_shape_cids = {str(s.get("condition_id") or "") for s in kept_shapes}
        final_conds = [
            c for c in cur_conds
            if c.get("detail_finishes_source") != "detail_finishes"
            or str(c.get("id") or "") in active_cids
            or str(c.get("id") or "") in kept_shape_cids
        ]

        new_shapes: list[dict[str, Any]] = []
        for sh in takeoff_shapes:
            sc = copy.deepcopy(dict(sh))
            sc["condition_id"] = cid_remap.get(str(sc["condition_id"]), str(sc["condition_id"]))
            new_shapes.append(sc)

        ann["conditions"] = final_conds
        ann["shapes"] = [*kept_shapes, *new_shapes]
        is_imperial_cad = any(
            str(sctx.get("units_code") or "").lower() in ("in", "ft")
            for sctx in sheet_contexts.values()
        )
        ann.setdefault("units", "imperial" if is_imperial_cad else "metric")
        return _main._write_annotations(project_id, ann, server_state=True)


def _merge_coverings_into_bim(
    project_id: str,
    bim_coverings: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Merge covering elements into ``bim_model.json``, protecting manual/reviewed elements."""
    import bim_model

    if "covering" in getattr(bim_model, "VALID_KINDS", ()):
        return bim_model.merge_elements(
            project_id,
            bim_coverings,
            replace_disciplines=["architectural"],
            replace_sources=["detail_finishes"],
        )

    # Fallback when bim_model.py has not yet enabled kind="covering"
    with project_write_lock(project_id):
        disk = bim_model._read_raw_disk(project_id)
        cur = copy.deepcopy(disk) if isinstance(disk, dict) else bim_model.default_bim(project_id)
        kept: list[dict[str, Any]] = []
        protected_ids: set[str] = set()
        for el in cur.get("elements") or []:
            if not isinstance(el, Mapping):
                continue
            is_prot = bool(el.get("manual_edit")) or bool(el.get("reviewed"))
            if is_prot:
                kept.append(dict(el))
                if el.get("id"):
                    protected_ids.add(str(el["id"]))
                continue
            if str(el.get("source") or "") == "detail_finishes" and str(el.get("discipline") or "architectural").lower() == "architectural":
                continue
            kept.append(dict(el))
        for cov in bim_coverings:
            if str(cov.get("id") or "") not in protected_ids:
                kept.append(copy.deepcopy(dict(cov)))
        cur["elements"] = kept
        cur["rev"] = int(cur.get("rev") or 0) + 1
        cur["updated_at"] = datetime.now(timezone.utc).isoformat()
        return bim_model._write_disk_locked(project_id, cur)


def apply_detail_finishes_to_project(
    project_id: str,
    *,
    rebuild_bim: bool = True,
    sync_takeoffs: bool = True,
    finishes_doc: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply detail-finish recipes to 3D BIM coverings and Takeoff Canvas shapes/BOQ."""
    import bim_model

    doc = normalize_doc(finishes_doc) if finishes_doc is not None else load_detail_finishes(project_id)

    bim_data: dict[str, Any]
    if rebuild_bim:
        try:
            import bim_builder
            built = bim_builder.build_3d_bim(project_id, disciplines=("architectural", "structural", "mep"))
            bim_data = dict(built.get("bim") or bim_model.load_bim(project_id))
        except Exception:  # noqa: BLE001
            log.warning("detail_finishes: bim_builder fallback for %s", project_id, exc_info=True)
            bim_data = bim_model.load_bim(project_id)
    else:
        bim_data = bim_model.load_bim(project_id)

    computed = compute_finish_takeoffs_and_coverings(project_id, doc, bim_model=bim_data)

    saved_bim = _merge_coverings_into_bim(project_id, computed["bim_coverings"])
    bim_rev = int(saved_bim.get("rev") or 0)

    if sync_takeoffs:
        _sync_takeoffs_to_annotations(
            project_id,
            computed["conditions"],
            computed["takeoff_shapes"],
            computed["sheet_contexts"],
        )

    doc["applied_summary"] = computed["applied_summary"]
    if doc["status"] == "idle" and (doc["materials"] or doc["assignments"]):
        doc["status"] = "manual"
    doc["updated_at"] = datetime.now(timezone.utc).isoformat()
    p = _doc_path(project_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    with project_write_lock(project_id):
        atomic_write(
            p,
            json.dumps(doc, indent=2, ensure_ascii=False).encode("utf-8"),
            before_replace=store.keep_previous_save,
        )

    return {
        "ok": True,
        "detail_finishes": doc,
        "bim_rev": bim_rev,
        "coverings_count": len(computed["bim_coverings"]),
        "takeoff_shapes_count": len(computed["takeoff_shapes"]),
        "applied_summary": computed["applied_summary"],
    }


# ── Non-Blocking Background Extraction & Apply Scheduler ──────────────────────

_AUTO_LOCK = threading.Lock()
_AUTO_RUNNING: set[str] = set()
_AUTO_PENDING: dict[str, bool] = {}
_AUTO_EVENTS: dict[str, threading.Event] = {}


def schedule_auto_detail_finishes(
    project_id: str,
    *,
    sheet_ids: Sequence[str] | None = None,
    force: bool = False,
) -> bool:
    """Schedule non-blocking AI detail-finish extraction + apply in a deduplicated background thread."""
    if not store.is_safe_id(project_id) or store.get_project(project_id) is None:
        return False

    with _AUTO_LOCK:
        ev = _AUTO_EVENTS.get(project_id)
        if ev is None:
            ev = threading.Event()
            _AUTO_EVENTS[project_id] = ev
        ev.clear()
        if project_id in _AUTO_RUNNING:
            _AUTO_PENDING[project_id] = True
            return False
        _AUTO_RUNNING.add(project_id)

    def _run() -> None:
        cur_sheets = list(sheet_ids) if sheet_ids else None
        cur_force = force
        try:
            while True:
                try:
                    extracted = extract_project_detail_finishes(
                        project_id,
                        sheet_ids=cur_sheets,
                        force=cur_force,
                    )
                    if extracted.get("status") == "ready" and (
                        extracted.get("materials") or extracted.get("assignments")
                    ):
                        apply_detail_finishes_to_project(
                            project_id,
                            rebuild_bim=True,
                            sync_takeoffs=True,
                            finishes_doc=extracted,
                        )
                except Exception:  # noqa: BLE001
                    log.exception("detail_finishes: background auto extraction failed for %s", project_id)

                with _AUTO_LOCK:
                    if _AUTO_PENDING.pop(project_id, False):
                        cur_sheets = None
                        cur_force = False
                        continue
                    _AUTO_RUNNING.discard(project_id)
                    ev_done = _AUTO_EVENTS.get(project_id)
                    if ev_done is not None:
                        ev_done.set()
                    break
        finally:
            with _AUTO_LOCK:
                _AUTO_RUNNING.discard(project_id)
                ev_done = _AUTO_EVENTS.get(project_id)
                if ev_done is not None:
                    ev_done.set()

    threading.Thread(
        target=_run,
        name=f"detail-finishes-{project_id[:24]}",
        daemon=True,
    ).start()
    return True


def wait_for_auto_detail_finishes(project_id: str, timeout_s: float = 10.0) -> bool:
    """Wait for any in-flight ``schedule_auto_detail_finishes`` run on ``project_id`` to settle."""
    with _AUTO_LOCK:
        if project_id not in _AUTO_RUNNING:
            return True
        ev = _AUTO_EVENTS.get(project_id)
    if ev is None:
        return True
    return ev.wait(timeout=timeout_s)
