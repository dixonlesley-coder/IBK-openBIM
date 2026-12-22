"""Automatic Floor/Level & Elevation Detection (Step 3 automation) and Multi-Sheet Structural Grid X/Y Alignment.

Persists canonical building levels, structural grid lattice, and per-sheet pixel-to-world-meter
alignments into ``PROJECTS_DIR/<project_id>/bim_model.json`` (schema ``ibk.bim_model.v1``), while
syncing floor definitions and sheet-to-floor mappings safely into ``mep_model.json``,
``annotations.json`` (``sheet_levels``), and non-manually-edited column heights in
``structural_rebar.json``.

Coordinate contract (shared with ``mesh_cache.py``, ``scene3dMep.js``, and ``bim_builder.py``):
  - Sheet pixels ``(x_px, y_px)``: rendered canvas pixels (``2.0`` px per PDF point), origin top-left,
    ``+x_px`` right, ``+y_px`` down.
  - World SI meters ``(x_m, y_m, z_m)``: ``+x_m`` east, ``+y_m`` south, ``z_m`` vertical UP
    (``±0.00 m`` pinned at ``ground_index``).
  - Structural grids:
      * ``axis == "x"``: vertical grid line at constant ``x = coord_m`` spanning ``y in [min_m, max_m]``.
      * ``axis == "y"``: horizontal grid line at constant ``y = coord_m`` spanning ``x in [min_m, max_m]``.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any

import store
from collab.workspace import atomic_write
from export_units import M_PER_FT
from project_lock import project_write_lock

log = logging.getLogger("spline.bim_levels")

BIM_MODEL_FILE = "bim_model.json"
BIM_MODEL_SCHEMA = "ibk.bim_model.v1"
DEFAULT_FLOOR_HEIGHT_M = 3.5
MIN_FLOOR_HEIGHT_M = 0.5
MIN_AUTO_STOREY_HEIGHT_M = 2.0
MAX_FLOOR_HEIGHT_M = 20.0
PX_PER_PT = 2.0

_SOURCE_PRIORITY: dict[str, int] = {
    "manual": 0,
    "section_marker": 1,
    "plan_elevation": 2,
    "plan_title": 3,
    "rebar_hint": 4,
    "mep_hint": 5,
    "default": 6,
}

# ── Floor naming & elevation parsing ─────────────────────────────────────────

_SECTION_SHEET_RE = re.compile(
    r"\b(?:SECTION|SECTIONS|BUILDING\s+SECTION|CROSS\s+SECTION|LONGITUDINAL\s+SECTION|"
    r"POTONGAN|IRISAN)\b",
    re.I,
)
_ELEVATION_SHEET_RE = re.compile(
    r"\b(?:ELEVATION|ELEVATIONS|EXTERIOR\s+ELEV|INTERIOR\s+ELEV|TAMPAK|FASAD|FACADE)\b",
    re.I,
)
_COVER_SHEET_RE = re.compile(
    r"\b(?:COVER\s*SHEET|TITLE\s*SHEET|DRAWING\s+(?:LIST|INDEX)|SHEET\s+(?:LIST|INDEX)|"
    r"DAFTAR\s+GAMBAR|GENERAL\s+NOTES|CATATAN\s+UMUM)\b",
    re.I,
)
_SCHEDULE_SHEET_RE = re.compile(
    r"\b(?:SCHEDULE|SCHEDULES|DAFTAR\s+(?:KOLOM|BALOK|PONDASI|PINTU|JENDELA|PERALATAN)|"
    r"JADWAL|TABEL|REKAPITULASI|LEGEND|LEGENDA)\b",
    re.I,
)
_DETAIL_SHEET_RE = re.compile(
    r"\b(?:DETAIL|DETAILS|ENLARGED|TYPICAL\s+DETAIL|PEMBESIAN|DETAIL\s+(?:KOLOM|BALOK|PONDASI|TANGGA))\b",
    re.I,
)
_PLAN_SHEET_RE = re.compile(
    r"\b(?:PLAN|PLANS|DENAH|LAYOUT|FRAMING|RCP|CEILING|PLAFOND|FOUNDATION|PONDASI|"
    r"TIE\s*BEAM|SLOOF|ROOF|ATAP|DAK|FLOOR|LANTAI|LT\.?\s*\d|BASEMENT|MEZZANINE|"
    r"PLUMBING|HVAC|DUCTING|ELECTRICAL|LIGHTING|POWER|SPRINKLER|HYDRANT|FIRE)\b",
    re.I,
)
_FOUNDATION_TITLE_RE = re.compile(
    r"\b(?:PONDASI|FOUNDATION|TIE\s*BEAM|SLOOF|PILE\s*CAP|FOOTING|FOOTPLAT|SUBSTRUCTURE|PEDESTAL)\b",
    re.I,
)

_FLOOR_PATTERNS: tuple[tuple[re.Pattern[str], Any], ...] = (
    (re.compile(r"\b(?:SEMI[-\s]*BASEMENT|LOWER\s+GROUND|(?:LANTAI|LT\.?)\s*[-]?\s*L\.?G\.?F?|L\.?G\.?F?)\b", re.I), lambda m: "Semi Basement"),
    (re.compile(r"\b(?:SUB[-\s]*BASEMENT|LANTAI\s+BASEMENT|LT\.?\s*BASEMENT|BASEMENT)\s*[-#]?\s*(\d+)\b", re.I), lambda m: f"Basement {int(m.group(1))}"),
    (re.compile(r"\b(?:LANTAI\s+BASEMENT|LT\.?\s*BASEMENT|BASEMENT)\b", re.I), lambda m: "Basement 1"),
    (re.compile(r"(?<![A-Z0-9])B\s*[-]?\s*(\d)(?![0-9A-Z])", re.I), lambda m: f"Basement {int(m.group(1))}"),
    (re.compile(r"\b(?:UPPER\s+GROUND|(?:LANTAI|LT\.?)\s*[-]?\s*U\.?G\.?)\b", re.I), lambda m: "Upper Ground"),
    (re.compile(r"\b(?:GROUND\s*FLOOR|LANTAI\s+DASAR|LT\.?\s*DASAR|G\.?F\.?|GROUND)\b", re.I), lambda m: "Ground Floor"),
    (re.compile(r"\b(?:LANTAI\s+MEZZANINE|LT\.?\s*MEZZANINE|MEZZANINE|MEZZ\.?)\b", re.I), lambda m: "Mezzanine"),
    (re.compile(r"\b(?:(?:LANTAI|LT\.?)\s*[-]?\s*(?:MEP|M)\b|MEP\s+(?:FLOOR|LEVEL))\b", re.I), lambda m: "MEP Floor"),
    (re.compile(r"\b(?:LANTAI\s+ATAP|LT\.?\s*ATAP|DAK\s*ATAP|ROOF\s*DECK|ROOF\s*TOP|TOP\s+OF\s+ROOF|ROOF|ATAP|DAK)\b", re.I), lambda m: "Roof"),
    (re.compile(r"\bPODIUM\s*[-#]?\s*(\d+)\b", re.I), lambda m: f"Podium {int(m.group(1))}"),
    (re.compile(r"\bPODIUM\b", re.I), lambda m: "Podium"),
    (re.compile(r"\b(?:LANTAI|LT\.?|LEVEL|LVL\.?|FLOOR|FL\.?)\s*[-#]?\s*(\d{1,2})\b", re.I), lambda m: f"Level {int(m.group(1))}"),
    (re.compile(r"\b(\d{1,2})(?:ST|ND|RD|TH)\s+FLOOR\b", re.I), lambda m: f"Level {int(m.group(1))}"),
    (re.compile(r"\bFIRST\s+FLOOR\b", re.I), lambda m: "Level 1"),
    (re.compile(r"\bSECOND\s+FLOOR\b", re.I), lambda m: "Level 2"),
    (re.compile(r"\bTHIRD\s+FLOOR\b", re.I), lambda m: "Level 3"),
    (re.compile(r"\bFOURTH\s+FLOOR\b", re.I), lambda m: "Level 4"),
    (re.compile(r"\bFIFTH\s+FLOOR\b", re.I), lambda m: "Level 5"),
    (re.compile(r"(?<![A-Z0-9])L\s*[-.]?\s*(\d{1,2})(?![0-9A-Z])"), lambda m: f"Level {int(m.group(1))}"),
)

_NON_STOREY_MARKER_RE = re.compile(
    r"\b(?:BORDES|TANGGA|STAIR|STAIRS|LANDING|TOILET|WC|RAMP|BIDANG\s+PERSAMAAN|"
    r"BALOK|SLAB\s*t\s*=|PELAT\s*t\s*=|DAK\s+BETON\s*t\s*=|KANOPI|CANOPY|"
    r"PARAPET|HANDRAIL|SILL|HEAD|OVERHANG)\b",
    re.I,
)
_NON_STOREY_SHEET_RE = re.compile(
    r"\b(?:DENAH\s+TANGGA|DETAIL\s+TANGGA|STAIR\s+(?:PLAN|DETAIL)|"
    r"DETAIL\s+LEVEL\s+TOILET|DETAIL\s+PILE\s*CAP|DETAIL\s+PENULANGAN)\b",
    re.I,
)
_AUXILIARY_BUILDING_SHEET_RE = re.compile(
    r"\b(?:SITE\s*PLAN|BLOK\s*PLAN|BLOCK\s*PLAN|DENAH\s+SITUASI|POS\s+(?:SATPAM|JAGA)|GUARD\s*HOUSE|SECURITY\s+POST|"
    r"KANTIN|CANTEEN|GAPURA|LAPANGAN|"
    r"RUANG\s+UTILITAS|UTILITY\s+(?:ROOM|BUILDING|SHED)|PAGAR|FENCE|"
    r"DENAH\s+TANGGA|DETAIL\s+TANGGA|TITIK\s+PANCANG|PILING\s+PLAN|RANGKA\s+ATAP)\b",
    re.I,
)


def _is_auxiliary_sheet(sh: Mapping[str, Any]) -> bool:
    """Return True for site plans, outbuildings, utility sheds, stairs, fences, and roof-framing sheets."""
    title = str(sh.get("title") or "")
    cad_layout = str((sh.get("cad_meta") or {}).get("layout") or "") if isinstance(sh.get("cad_meta"), Mapping) else ""
    stem = Path(str(sh.get("file") or "")).stem.replace("_", " ")
    blob = f"{title} {cad_layout} {stem}".strip()
    return bool(blob and _AUXILIARY_BUILDING_SHEET_RE.search(blob))


def _is_datum_or_grid_label(name: str) -> bool:
    """Return True for generic/datum-only or grid-qualified labels (e.g. ``FFL (Grid D-E / 2-3)``)."""
    s = re.sub(r"\s+", " ", str(name or "").strip())
    if not s or canonical_floor_name(s):
        return False
    return bool(
        _is_generic_level_label(s)
        or _DATUM_PREFIX_LABEL_RE.search(s)
        or re.search(r"\(\s*grid\b|\bgrid\s+[A-Z0-9]", s, re.I)
    )
_GENERIC_LEVEL_LABEL_RE = re.compile(
    r"^(?:(?:ELV|EL|ELEV|ELEVASI|S\.?F\.?L\.?|F\.?F\.?L\.?|S\.?S\.?L\.?|T\.?O\.?S\.?|T\.?O\.?C\.?|SL|PEIL)\.?"
    r"(?:\s*[:=]?\s*[±+\-]?\s*\d*(?:[.,]\d+)?\s*(?:mm|cm|m)?)?|"
    r"[±+\-]?\s*\d+(?:[.,]\d+)?\s*(?:mm|cm|m)?|LEVEL|FLOOR)$",
    re.I,
)
_DATUM_PREFIX_LABEL_RE = re.compile(
    r"^(?:F\.?F\.?L\.?|S\.?F\.?L\.?|S\.?S\.?L\.?|T\.?O\.?C\.?|T\.?O\.?S\.?|EL(?:EV(?:ATION|ASI)?)?\.?|PEIL)\b",
    re.I,
)
_SFL_PREFIX_LABEL_RE = re.compile(r"^(?:S\.?F\.?L\.?|S\.?S\.?L\.?|T\.?O\.?C\.?|T\.?O\.?S\.?)\b", re.I)


def _is_generic_level_label(name: str) -> bool:
    s = re.sub(r"\s+", " ", str(name or "").strip())
    if not s:
        return True
    return bool(_GENERIC_LEVEL_LABEL_RE.match(s))


def _level_name_rank(name: str) -> int:
    """Lower rank is better when choosing the winning label for merged levels at the same elevation."""
    s = re.sub(r"\s+", " ", str(name or "").strip())
    if not s or _is_generic_level_label(s):
        return 5
    if canonical_floor_name(s):
        return 0
    if not _DATUM_PREFIX_LABEL_RE.search(s):
        return 1
    if not _SFL_PREFIX_LABEL_RE.search(s):
        return 2  # FFL / EL / PEIL preferred over SFL / SSL / TOC / TOS
    return 3

_FT_IN_ELEV_RE = re.compile(
    r"(?:(?:EL\.?|ELEV\.?|FFL|SFL|TOC|TOS|SSL|T\.O\.S\.?|F\.F\.L\.?)\s*[:=]?\s*)?"
    r"([+\-±])?\s*(\d{1,3})\s*['’′]\s*-?\s*(\d{1,2}(?:\.\d+)?)?\s*(?:[\"”″])?",
    re.I,
)
_ELEV_CALLOUT_RE = re.compile(
    r"(?:\b(?P<tag>EL(?:EV(?:ATION|ASI)?)?\.?|F\.?F\.?L\.?|S\.?F\.?L\.?|T\.?O\.?C\.?|T\.?O\.?S\.?|S\.?S\.?L\.?|PEIL)\s*[:=]?\s*|(?<![A-Za-z0-9_/-]))"
    r"(?P<sign>±|\+/-|\+-|\+|-)"
    r"(?(tag)\s*|(?=\d))\s*(?P<num>\d+(?:[.,]\d+)?)\s*(?P<unit>mm|cm|m)?(?![A-Za-z0-9/])",
    re.I,
)
_BARE_TAGGED_ELEV_RE = re.compile(
    r"\b(?P<tag>EL(?:EV(?:ATION|ASI)?)?\.?|F\.?F\.?L\.?|S\.?F\.?L\.?|T\.?O\.?C\.?|T\.?O\.?S\.?|S\.?S\.?L\.?|PEIL)\s*[:=]?\s*"
    r"(?P<sign>±|\+/-|\+-|\+|-)?\s*(?P<num>\d+(?:[.,]\d+)?)\s*(?P<unit>mm|cm|m)?(?![A-Za-z0-9/])",
    re.I,
)
_CEILING_HEIGHT_RE = re.compile(
    r"\b(?:CEILING\s*(?:HEIGHT|HT|EL(?:EV)?)?|CLEAR\s*HEIGHT|PLAFOND|C\.?H\.?)\s*[:=]?\s*"
    r"[+\-±]?\s*(\d+(?:[.,]\d+)?)\s*(mm|cm|m|ft|')?",
    re.I,
)
_GRID_LAYER_RE = re.compile(r"(?:^|[-_\s])(?:GRID|GRIDS|GRD|AXIS|AS|GRIDLINE|S-GRID|A-GRID)(?:$|[-_\s0-9])", re.I)
_GRID_LABEL_RE = re.compile(r"^(?:[A-Z]{1,2}(?:\.\d{1,2})?|\d{1,3}(?:\.\d{1,2})?|[A-Z]{1,2}\d{1,3}(?:\.\d)?|\d{1,3}[A-Z])$")


def _search_elev_callout(text: str) -> re.Match[str] | None:
    """Search for an elevation callout in free text, ignoring bare untagged/unitless small integers like 'Level -1'."""
    for m in _ELEV_CALLOUT_RE.finditer(text):
        has_tag = bool(m.group("tag"))
        has_unit = bool(m.group("unit"))
        num_str = m.group("num") or ""
        has_dec = ("." in num_str) or ("," in num_str)
        sign_str = m.group("sign") or ""
        try:
            raw_v = float(num_str.replace(",", "."))
        except ValueError:
            raw_v = 0.0
        if has_tag or has_unit or has_dec or sign_str in ("±", "+/-", "+-") or abs(raw_v) >= 300.0:
            return m
    return _BARE_TAGGED_ELEV_RE.search(text)


def canonical_floor_name(raw: Any) -> str:
    """Extract & canonicalize an English or Indonesian floor/level name, or return '' if unrecognized."""
    text = re.sub(r"\s+", " ", str(raw or "").strip())
    if not text:
        return ""
    for pat, builder in _FLOOR_PATTERNS:
        m = pat.search(text)
        if m:
            return str(builder(m))
    return ""


def _is_basement_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    return "basement" in low or low in ("b1", "b2", "b3", "lg", "lower ground")


def _is_roof_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    return "roof" in low or "atap" in low or low == "dak"


def _is_foundation_title(text: str) -> bool:
    return bool(_FOUNDATION_TITLE_RE.search(str(text or "")))


def _floor_order_key(name: str) -> tuple[int, float, str]:
    """Natural architectural bottom-to-top sort key when elevations are unavailable."""
    canon = canonical_floor_name(name) or str(name or "").strip()
    low = canon.lower()
    if "semi basement" in low:
        return (15, -0.5, low)
    m_b = re.search(r"basement\s*(\d+)?", low)
    if m_b:
        n = int(m_b.group(1)) if m_b.group(1) else 1
        return (10, float(-n), low)
    if "ground floor" in low or "dasar" in low:
        return (20, 0.0, low)
    if "upper ground" in low:
        return (22, 0.25, low)
    if "mezzanine" in low:
        return (25, 0.5, low)
    if "podium" in low:
        m_p = re.search(r"(\d+)", low)
        return (28, float(m_p.group(1)) if m_p else 0.0, low)
    m_l = re.search(r"level\s*(\d+)", low)
    if m_l:
        return (30, float(m_l.group(1)), low)
    if "mep floor" in low:
        return (80, 0.0, low)
    if _is_roof_name(low):
        return (90, 0.0, low)
    return (50, 0.0, low)


def parse_elevation_m(raw: Any, *, allow_negative: bool = True, max_abs_m: float = 500.0) -> float | None:
    """Parse an elevation value or callout string into meters, converting mm (+3500 -> 3.5) and ft-in safely."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val):
            return None
        if abs(val) >= 300.0:
            val /= 1000.0
        if (not allow_negative and val <= 0.0) or abs(val) > max_abs_m:
            return None
        return round(val, 4)

    text = str(raw).strip()
    if not text or text.lower() in ("null", "none", "n/a", "-", "—"):
        return None

    # Feet-inches format (e.g. "+12'-6\"", "EL. 14'-0\"")
    if "'" in text or "’" in text or "′" in text:
        m_ft = _FT_IN_ELEV_RE.search(text)
        if m_ft:
            sign = -1.0 if m_ft.group(1) == "-" else 1.0
            ft = float(m_ft.group(2))
            inch = float(m_ft.group(3) or 0.0)
            val = sign * (ft + inch / 12.0) * M_PER_FT
            if (not allow_negative and val <= 0.0) or abs(val) > max_abs_m:
                return None
            return round(val, 4)

    m_plain = re.match(
        r"^\s*(?P<sign>±|\+/-|\+-|\+|-)?\s*(?P<num>\d+(?:[.,]\d+)?)\s*(?P<unit>mm|cm|m)?\s*$",
        text,
        re.I,
    )
    m = m_plain if m_plain is not None else _search_elev_callout(text)
    if m is None:
        return None

    sign_tok = (m.group("sign") or "").strip()
    raw_num = m.group("num")
    unit_tok = (m.group("unit") or "").strip().lower()
    num_tok = raw_num
    if "," in num_tok and "." not in num_tok:
        parts = num_tok.split(",")
        num_tok = "".join(parts) if len(parts[-1]) == 3 else num_tok.replace(",", ".")
    elif "," in num_tok and "." in num_tok:
        num_tok = num_tok.replace(",", "")
    try:
        val = float(num_tok)
    except ValueError:
        return None
    if not math.isfinite(val):
        return None
    if sign_tok == "-":
        val = -val
    if sign_tok in ("±", "+/-", "+-") and abs(val) < 1e-9:
        val = 0.0

    if unit_tok == "mm":
        val /= 1000.0
    elif unit_tok == "cm":
        val /= 100.0
    elif unit_tok != "m":
        has_short_dec = "." in raw_num and len(raw_num.split(".")[-1]) <= 2
        if not has_short_dec and abs(val) >= 300.0:
            val /= 1000.0

    if (not allow_negative and val <= 0.0) or abs(val) > max_abs_m:
        return None
    return round(val, 4)


def _normalize_marker_set_units(markers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize a list of elevation markers consistently when the entire set is expressed in millimeters."""
    elevs = [float(m["elevation_m"]) for m in markers if m.get("elevation_m") is not None]
    if not elevs:
        return markers
    # Detect if any unscaled mm values slipped in (e.g. mixed 0, 150, 3500 -> already 3.5 after parse_elevation_m,
    # or 200, 400 when max >= 150 with small level count).
    non_zero = sorted(abs(e) for e in elevs if abs(e) > 1e-6)
    if non_zero and len(elevs) <= 30 and min(non_zero) >= 150.0:
        for m in markers:
            if m.get("elevation_m") is not None:
                m["elevation_m"] = round(float(m["elevation_m"]) / 1000.0, 4)
    return markers


# ── BIM model atomic persistence ─────────────────────────────────────────────

def _bim_path(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / BIM_MODEL_FILE


def _empty_bim(project_id: str) -> dict[str, Any]:
    return {
        "schema": BIM_MODEL_SCHEMA,
        "project_id": project_id,
        "rev": 0,
        "levels": [],
        "ground_index": 0,
        "manual_locked": False,
        "grids": [],
        "sheet_alignments": {},
        "elements": [],
        "updated_at": "",
    }


def _read_bim_unlocked(project_id: str) -> dict[str, Any]:
    p = _bim_path(project_id)
    if not p.is_file():
        return _empty_bim(project_id)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            base = _empty_bim(project_id)
            base.update(raw)
            base["schema"] = BIM_MODEL_SCHEMA
            base["project_id"] = project_id
            base["rev"] = int(raw.get("rev") or 0)
            base["levels"] = list(raw.get("levels") or []) if isinstance(raw.get("levels"), list) else []
            base["ground_index"] = int(raw.get("ground_index") or 0)
            base["manual_locked"] = bool(raw.get("manual_locked"))
            base["grids"] = list(raw.get("grids") or []) if isinstance(raw.get("grids"), list) else []
            base["sheet_alignments"] = (
                dict(raw.get("sheet_alignments") or {})
                if isinstance(raw.get("sheet_alignments"), Mapping)
                else {}
            )
            base["elements"] = list(raw.get("elements") or []) if isinstance(raw.get("elements"), list) else []
            return base
    except (OSError, ValueError):
        log.warning("bim_levels: failed reading %s", p, exc_info=True)
    return _empty_bim(project_id)


def _write_bim_locked(project_id: str, bim: dict[str, Any]) -> dict[str, Any]:
    """Caller MUST hold ``project_write_lock(project_id)``."""
    out = dict(bim)
    out["schema"] = BIM_MODEL_SCHEMA
    out["project_id"] = project_id
    out["rev"] = int(out.get("rev") or 0) + 1
    out["updated_at"] = datetime.now(timezone.utc).isoformat()
    p = _bim_path(project_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(
        p,
        json.dumps(out, indent=2, ensure_ascii=False).encode("utf-8"),
        before_replace=store.keep_previous_save,
    )
    return out


# ── Coordinate transforms (sheet px <-> world SI meters) ─────────────────────

def _alignment_mpp(alignment: Mapping[str, Any]) -> float:
    raw = alignment.get("meters_per_px")
    if raw is not None:
        try:
            v = float(raw)
            if math.isfinite(v) and v > 0.0:
                return v
        except (TypeError, ValueError):
            pass
    upp = alignment.get("units_per_px")
    if upp is not None:
        try:
            v = float(upp) * M_PER_FT
            if math.isfinite(v) and v > 0.0:
                return v
        except (TypeError, ValueError):
            pass
    return 0.0


def sheet_px_to_world_m(alignment: Mapping[str, Any], x_px: float, y_px: float) -> tuple[float, float]:
    """Convert rendered sheet canvas pixels ``(x_px, y_px)`` to world SI meters ``(x_m, y_m)``."""
    ox = float(alignment.get("origin_x_px") or 0.0)
    oy = float(alignment.get("origin_y_px") or 0.0)
    mpp = _alignment_mpp(alignment)
    rot_deg = float(alignment.get("rotation_deg") or 0.0)
    dx_m = (float(x_px) - ox) * mpp
    dy_m = (float(y_px) - oy) * mpp
    if abs(rot_deg) < 1e-9:
        return (dx_m, dy_m)
    theta = math.radians(rot_deg)
    c, s = math.cos(theta), math.sin(theta)
    return (dx_m * c - dy_m * s, dx_m * s + dy_m * c)


def world_m_to_sheet_px(alignment: Mapping[str, Any], x_m: float, y_m: float) -> tuple[float, float]:
    """Convert world SI meters ``(x_m, y_m)`` back to rendered sheet canvas pixels ``(x_px, y_px)``."""
    ox = float(alignment.get("origin_x_px") or 0.0)
    oy = float(alignment.get("origin_y_px") or 0.0)
    mpp = _alignment_mpp(alignment)
    if mpp <= 0.0:
        raise ValueError("alignment meters_per_px must be positive")
    rot_deg = float(alignment.get("rotation_deg") or 0.0)
    xm, ym = float(x_m), float(y_m)
    if abs(rot_deg) < 1e-9:
        return (ox + xm / mpp, oy + ym / mpp)
    theta = math.radians(rot_deg)
    c, s = math.cos(theta), math.sin(theta)
    dx_m = xm * c + ym * s
    dy_m = -xm * s + ym * c
    return (ox + dx_m / mpp, oy + dy_m / mpp)


# ── Sheet discovery & metadata gathering ─────────────────────────────────────

def _norm_sheet_id(sheet_id: str) -> str:
    return str(sheet_id or "").strip().removesuffix("#1")


def _parse_sheet_key(sheet_id: str) -> tuple[str, int]:
    """Return ``(filename, page_1based)`` from a canonical sheet_id like ``plans.pdf`` or ``plans.pdf#2``."""
    s = str(sheet_id or "").strip()
    if "#" in s:
        fname, pstr = s.rsplit("#", 1)
        try:
            p = max(1, int(pstr))
            return fname, p
        except ValueError:
            pass
    return s, 1


def _sheet_key(fname: str, page_1based: int) -> str:
    return fname if int(page_1based) <= 1 else f"{fname}#{int(page_1based)}"


def _load_cad_meta_for_sheet(project_dir: Path, fname: str, page_1based: int) -> dict[str, Any] | None:
    meta: dict[str, Any] = {}
    try:
        meta_path = project_dir / "source" / f"{Path(fname).stem}.cad_meta.json"
        if not meta_path.is_file():
            alt = project_dir / "source" / "_unreferenced" / f"{Path(fname).stem}.cad_meta.json"
            if alt.is_file():
                meta_path = alt
        if meta_path.is_file():
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
            sheets = payload.get("sheets") or []
            idx = int(page_1based) - 1
            if 0 <= idx < len(sheets) and isinstance(sheets[idx], dict):
                meta = dict(sheets[idx])
    except Exception:  # noqa: BLE001
        pass
    if str(fname).lower().endswith(".cad"):
        try:
            import cad_scene
            sc = cad_scene.load_cad_scene(project_dir / "source", _sheet_key(fname, page_1based))
            units = sc.get("units") or {}
            vp = sc.get("viewport") or {}
            fr = sc.get("frame") or {}
            meta.setdefault("layout", str(sc.get("layout") or ""))
            if not meta.get("sheet_no") and sc.get("sheet_no"):
                meta["sheet_no"] = str(sc["sheet_no"])
            if not meta.get("sheet_title") and sc.get("sheet_title"):
                meta["sheet_title"] = str(sc["sheet_title"])
            if vp.get("units_per_px"):
                meta.setdefault("units_per_px", float(vp["units_per_px"]))
            if vp.get("logical_w") and vp.get("logical_h"):
                meta.setdefault("pdf_width_pt", float(vp["logical_w"]) / PX_PER_PT)
                meta.setdefault("pdf_height_pt", float(vp["logical_h"]) / PX_PER_PT)
            if units.get("meters_per_unit"):
                meta.setdefault("meters_per_cad_unit", float(units["meters_per_unit"]))
            if isinstance(fr, Mapping) and all(k in fr for k in ("minX", "minY", "maxX", "maxY")):
                meta.setdefault("cad_bbox", [float(fr["minX"]), float(fr["minY"]), float(fr["maxX"]), float(fr["maxY"])])
            meta["_cad_scene"] = sc
        except Exception:  # noqa: BLE001
            pass
    return meta or None


def _classify_sheet_kind(
    *,
    vision_kind: str | None,
    title: str,
    sheet_no: str,
    cad_layout: str = "",
    has_scale: bool = False,
) -> str:
    if vision_kind in ("plan", "section", "elevation", "detail", "schedule", "cover"):
        return vision_kind
    blob = f"{title} {cad_layout}".strip()
    sno = str(sheet_no or "").strip().upper()
    if _SECTION_SHEET_RE.search(blob):
        return "section"
    if _ELEVATION_SHEET_RE.search(blob):
        return "elevation"
    if _COVER_SHEET_RE.search(blob):
        return "cover"
    if _SCHEDULE_SHEET_RE.search(blob) and not re.search(r"\b(?:FLOOR\s+PLAN|DENAH)\b", blob, re.I):
        return "schedule"
    if _DETAIL_SHEET_RE.search(blob) and not re.search(r"\b(?:FLOOR\s+PLAN|DENAH\s+(?:LANTAI|LT|PONDASI|BALOK|KOLOM|ATAP|ROOF))\b", blob, re.I):
        return "detail"
    if _PLAN_SHEET_RE.search(blob):
        return "plan"
    # Sheet-number conventions (e.g. A-301 section, A-201 elevation, S-00 cover)
    if re.match(r"^[A-Z]-?00\b", sno):
        return "cover"
    if has_scale:
        return "plan"
    return "plan"


def _read_page_text_lines(project_dir: Path, fname: str, page_1based: int, cad_meta: Mapping[str, Any] | None) -> list[str]:
    """Extract readable text lines from PDF words, native .cad scenes, and CAD key_texts (best-effort, non-throwing)."""
    lines: list[str] = []
    pdf_path = project_dir / "source" / Path(fname).name
    if pdf_path.is_file() and pdf_path.suffix.lower() == ".cad":
        try:
            import sheet_image
            sc = cad_meta.get("_cad_scene") if isinstance(cad_meta, Mapping) else None
            if not isinstance(sc, Mapping):
                import cad_scene
                sc = cad_scene.load_cad_scene(pdf_path.parent, _sheet_key(fname, page_1based))
            _w, cad_lines, _b, _W, _H = sheet_image.cad_scene_words_and_lines(dict(sc))
            for ln in cad_lines:
                txt = str(ln.get("text") or "").strip()
                if txt:
                    lines.append(txt)
        except Exception:  # noqa: BLE001
            pass
    elif pdf_path.is_file():
        try:
            import pdfdoc
            words = pdfdoc.page_words(pdf_path, page=page_1based) or []
            if words:
                # Group words by visual Y band into lines
                w_sorted = sorted(words, key=lambda w: ((float(w[1]) + float(w[3])) * 0.5, float(w[0])))
                groups: list[list[tuple]] = []
                for wd in w_sorted:
                    txt = str(wd[4] or "").strip()
                    if not txt:
                        continue
                    cy = (float(wd[1]) + float(wd[3])) * 0.5
                    wh = max(2.0, float(wd[3]) - float(wd[1]))
                    placed = False
                    for grp in reversed(groups[-10:]):
                        gcy = sum((float(x[1]) + float(x[3])) * 0.5 for x in grp) / len(grp)
                        if abs(gcy - cy) <= max(4.0, 0.75 * wh):
                            grp.append(wd)
                            placed = True
                            break
                    if not placed:
                        groups.append([wd])
                for grp in groups:
                    grp.sort(key=lambda x: float(x[0]))
                    s = " ".join(str(x[4]).strip() for x in grp if str(x[4]).strip())
                    if s:
                        lines.append(s)
        except Exception:  # noqa: BLE001
            pass
    if isinstance(cad_meta, Mapping):
        for kt in cad_meta.get("key_texts") or []:
            if isinstance(kt, Mapping) and kt.get("text"):
                lines.append(str(kt["text"]).strip())
    return lines


def _collect_project_sheets(project_id: str) -> list[dict[str, Any]]:
    """Return enriched sheet metadata list for every active sheet in the project."""
    import local_plan_indexer as lpi
    import plan_index

    project_dir = store.PROJECTS_DIR / project_id
    rec = store.get_project(project_id) or {}
    sf_list = [sf for sf in (rec.get("source_files") or []) if isinstance(sf, Mapping) and sf.get("name")]
    superseded_names = {Path(str(sf["name"])).name for sf in sf_list if sf.get("superseded_by")}
    attachment_names = {Path(str(sf["name"])).name for sf in sf_list if sf.get("kind") == "attachment"}
    active_sf_names = {
        Path(str(sf["name"])).name
        for sf in sf_list
        if not sf.get("superseded_by") and sf.get("kind") != "attachment"
    }
    src_dir = project_dir / "source"
    has_src_files_on_disk = src_dir.is_dir() and (any(src_dir.glob("*.pdf")) or any(src_dir.glob("*.cad")))

    def _is_active_file(fname_val: str) -> bool:
        fn = Path(str(fname_val or "")).name
        if not fn or fn in superseded_names or fn in attachment_names:
            return False
        if sf_list and fn not in active_sf_names:
            return False
        if has_src_files_on_disk and not (src_dir / fn).is_file():
            return False
        return True

    sha_by_name: dict[str, str] = {}
    for sf in sf_list:
        if not sf.get("superseded_by"):
            sha = str(sf.get("sha256") or "").strip().lower()
            if sha:
                sha_by_name[str(sf["name"])] = sha

    by_sid: dict[str, dict[str, Any]] = {}
    try:
        summ = plan_index.summary(project_id, sheets=True) or {}
    except Exception:  # noqa: BLE001
        summ = {}
    for f in summ.get("files") or []:
        if isinstance(f, Mapping) and f.get("name") and f.get("sha256") and not f.get("superseded_by"):
            if _is_active_file(str(f["name"])):
                sha_by_name.setdefault(str(f["name"]), str(f["sha256"]).lower())
    for sh in summ.get("sheets") or []:
        if not isinstance(sh, Mapping) or sh.get("superseded_by"):
            continue
        sid = _norm_sheet_id(str(sh.get("sheet_id") or ""))
        if not sid:
            continue
        fname = str(sh.get("file") or _parse_sheet_key(sid)[0])
        if not _is_active_file(fname):
            continue
        page = int(sh.get("page") or _parse_sheet_key(sid)[1])
        by_sid[sid] = {
            "sheet_id": sid,
            "file": fname,
            "page": page,
            "sheet_no": str(sh.get("sheet_no") or "").strip(),
            "title": str(sh.get("title") or "").strip(),
            "scale": sh.get("scale") if isinstance(sh.get("scale"), Mapping) else None,
            "scale_label": str(sh.get("scale_label") or (sh.get("scale") if isinstance(sh.get("scale"), str) else "") or "").strip(),
        }

    # Include any sheets registered in annotations.json that aren't in plan_index yet
    try:
        import main as _main
        with project_write_lock(project_id), _main._ANN_LOCK:
            ann = _main._read_annotations(project_id)
    except Exception:  # noqa: BLE001
        ann = {}
    for sh in ann.get("sheets") or []:
        if not isinstance(sh, Mapping) or not sh.get("sheet_id"):
            continue
        sid = _norm_sheet_id(str(sh["sheet_id"]))
        fname, page = _parse_sheet_key(sid)
        if not _is_active_file(fname):
            continue
        if sid not in by_sid:
            by_sid[sid] = {
                "sheet_id": sid,
                "file": fname,
                "page": page,
                "sheet_no": "",
                "title": str(sh.get("label") or sh.get("page_label") or "").strip(),
                "scale": None,
            }
        if sh.get("units_per_px"):
            try:
                upp = float(sh["units_per_px"])
                if upp > 0:
                    by_sid[sid]["ann_units_per_px"] = upp
            except (TypeError, ValueError):
                pass
        if sh.get("scale_label") and not by_sid[sid].get("scale_label"):
            by_sid[sid]["scale_label"] = str(sh["scale_label"]).strip()

    # Always include active .cad bundles from source_files (even when PDFs are already indexed)
    for sf in rec.get("source_files") or []:
        if not isinstance(sf, Mapping) or sf.get("superseded_by") or not sf.get("name"):
            continue
        fname = str(sf["name"])
        if not fname.lower().endswith(".cad"):
            continue
        cad_path = project_dir / "source" / Path(fname).name
        if not cad_path.is_file():
            continue
        try:
            import cad_scene
            manifest = cad_scene.read_cad_manifest(cad_path.parent, cad_path.name)
            for row in manifest.get("sheets") or []:
                pno = int(row.get("page") or 1)
                sid = _sheet_key(fname, pno)
                if sid not in by_sid:
                    by_sid[sid] = {
                        "sheet_id": sid,
                        "file": fname,
                        "page": pno,
                        "sheet_no": str(row.get("sheet_no") or "").strip(),
                        "title": str(row.get("sheet_title") or "").strip(),
                        "scale": None,
                    }
        except Exception:  # noqa: BLE001
            pass

    # Fallback: discover PDFs from source_files if plan_index & annotations were both empty
    if not by_sid:
        for sf in rec.get("source_files") or []:
            if not isinstance(sf, Mapping) or sf.get("superseded_by") or not sf.get("name"):
                continue
            fname = str(sf["name"])
            pdf_path = project_dir / "source" / Path(fname).name
            n_pages = 1
            if pdf_path.is_file() and not fname.lower().endswith(".cad"):
                try:
                    import pdfdoc
                    with pdfdoc.open_pdf(pdf_path) as doc:
                        n_pages = max(1, len(doc))
                except Exception:  # noqa: BLE001
                    n_pages = 1
            for pno in range(1, n_pages + 1):
                sid = _sheet_key(fname, pno)
                by_sid[sid] = {
                    "sheet_id": sid,
                    "file": fname,
                    "page": pno,
                    "sheet_no": "",
                    "title": "",
                    "scale": None,
                }

    out: list[dict[str, Any]] = []
    for sid, info in by_sid.items():
        fname = info["file"]
        page = int(info["page"])
        pdf_path = project_dir / "source" / Path(fname).name
        sha = sha_by_name.get(fname)
        if not sha and pdf_path.is_file():
            try:
                sha = lpi._file_sha256(pdf_path)
                sha_by_name[fname] = sha
            except Exception:  # noqa: BLE001
                sha = ""
        vision = lpi.read_vision_cache(project_dir, sha, page, skey=sid) if sha else None
        cad_meta = _load_cad_meta_for_sheet(project_dir, fname, page)
        title = info["title"]
        sheet_no = (
            info["sheet_no"]
            or (str(vision.get("sheet_no") or "").strip() if isinstance(vision, Mapping) else "")
            or (str(cad_meta.get("sheet_no") or "").strip() if isinstance(cad_meta, Mapping) else "")
        )
        vis_title = str(vision.get("sheet_title") or "").strip() if isinstance(vision, Mapping) else ""
        cad_title = str(cad_meta.get("sheet_title") or "").strip() if isinstance(cad_meta, Mapping) else ""
        is_generic_info = not title or (sheet_no and title.upper() == sheet_no.upper()) or bool(re.fullmatch(r"(?:[A-Z]{1,3}[-.]?\d{1,3}[A-Z]?|Sheet\s*\d+)", title, re.I))
        if is_generic_info:
            title = vis_title or cad_title or title
        cad_layout = str(cad_meta.get("layout") or "").strip() if isinstance(cad_meta, Mapping) else ""
        has_scale = bool(
            info.get("ann_units_per_px")
            or (isinstance(info.get("scale"), Mapping) and info["scale"].get("upp"))
            or (isinstance(cad_meta, Mapping) and cad_meta.get("units_per_px"))
        )
        kind = _classify_sheet_kind(
            vision_kind=vision.get("sheet_kind") if isinstance(vision, Mapping) else None,
            title=title or Path(fname).stem.replace("_", " "),
            sheet_no=sheet_no,
            cad_layout=f"{cad_layout} {Path(fname).stem.replace('_', ' ')}".strip(),
            has_scale=has_scale,
        )
        out.append({
            **info,
            "sha": sha or "",
            "pdf_path": pdf_path,
            "sheet_no": sheet_no,
            "title": title,
            "cad_meta": cad_meta,
            "vision": vision,
            "sheet_kind": kind,
        })
    return out


# ── Text-based level & elevation extraction ──────────────────────────────────

def _extract_level_markers_from_lines(lines: Sequence[str]) -> list[dict[str, Any]]:
    """Extract (label, elevation_m, ceiling_height_m) markers from section/elevation text lines."""
    markers: list[dict[str, Any]] = []
    ceiling_hints: list[float] = []

    cleaned = [re.sub(r"\s+", " ", str(ln or "").strip()) for ln in lines if str(ln or "").strip()]
    for idx, line in enumerate(cleaned):
        if _NON_STOREY_MARKER_RE.search(line):
            continue
        mc = _CEILING_HEIGHT_RE.search(line)
        if mc:
            ch = parse_elevation_m(f"{mc.group(1)} {mc.group(2) or ''}", allow_negative=False, max_abs_m=25.0)
            if ch is not None and 1.8 <= ch <= 15.0:
                ceiling_hints.append(ch)

        fl_name = canonical_floor_name(line)
        elev_m = None
        m_e = _search_elev_callout(line)
        if m_e:
            elev_m = parse_elevation_m(m_e.group(0), allow_negative=True)
        if fl_name and elev_m is None:
            # Check immediately adjacent line (label above/below elevation callout in sections)
            for delta in (1, -1):
                j = idx + delta
                if 0 <= j < len(cleaned) and not canonical_floor_name(cleaned[j]) and not _NON_STOREY_MARKER_RE.search(cleaned[j]):
                    m_adj = _search_elev_callout(cleaned[j])
                    if m_adj:
                        elev_m = parse_elevation_m(m_adj.group(0), allow_negative=True)
                        if elev_m is not None:
                            break
        if fl_name and elev_m is not None:
            markers.append({"label": fl_name, "elevation_m": elev_m, "ceiling_height_m": None})
        elif not fl_name and elev_m is not None and m_e and (m_e.groupdict().get("tag") or abs(elev_m) >= 0.0):
            # Capture tagged standalone elevation markers like "FFL +4.00" or "EL. +3500"
            tag = str(m_e.groupdict().get("tag") or "").upper()
            if tag or re.search(r"[+\-±]\s*\d+[.,]\d{2}\b", line):
                markers.append({"label": "", "elevation_m": elev_m, "ceiling_height_m": None, "_tag": tag})

    markers = _normalize_marker_set_units(markers)
    if ceiling_hints and len(markers) == 1 and markers[0]["ceiling_height_m"] is None:
        markers[0]["ceiling_height_m"] = ceiling_hints[0]
    return markers


def _extract_rebar_level_hints(project_id: str) -> tuple[dict[str, float], float | None]:
    """Tier 3: Read column heights / level hints from ``structural_rebar.json`` and graph structural tables.

    Returns ``(height_by_floor_name, default_column_height_m)``.
    """
    by_floor: dict[str, float] = {}
    generic_heights: list[float] = []

    rebar_path = store.PROJECTS_DIR / project_id / "structural_rebar.json"
    if rebar_path.is_file():
        try:
            import rebar_details
            raw = rebar_details.load_raw(project_id)
            for m in raw.get("members") or []:
                if not isinstance(m, Mapping) or m.get("type") != "column":
                    continue
                h_m = float(m.get("height_m") or 0.0)
                if not (MIN_FLOOR_HEIGHT_M <= h_m <= MAX_FLOOR_HEIGHT_M):
                    continue
                blob = f"{m.get('name') or ''} {m.get('notes') or ''}"
                fl = canonical_floor_name(blob)
                if fl:
                    by_floor.setdefault(fl, round(h_m, 4))
                elif isinstance(m.get("area_counts"), Mapping) and len(m["area_counts"]) == 1:
                    only_area = next(iter(m["area_counts"].keys()))
                    fl_a = canonical_floor_name(only_area)
                    if fl_a:
                        by_floor.setdefault(fl_a, round(h_m, 4))
                    else:
                        generic_heights.append(round(h_m, 4))
                else:
                    generic_heights.append(round(h_m, 4))
        except Exception:  # noqa: BLE001
            pass

    # Also check indexed structural column schedules in graph.json
    graph_path = store.PROJECTS_DIR / project_id / "index" / "graph.json"
    if graph_path.is_file():
        try:
            gpayload = json.loads(graph_path.read_text(encoding="utf-8"))
            graph = gpayload.get("graph") if isinstance(gpayload.get("graph"), Mapping) else gpayload
            for tbl in (graph.get("tables") or []) if isinstance(graph, Mapping) else []:
                if not isinstance(tbl, Mapping):
                    continue
                t_title = str((tbl.get("title") or {}).get("text") if isinstance(tbl.get("title"), Mapping) else (tbl.get("title") or ""))
                if "structural" not in str(tbl.get("kind") or "").lower() and not re.search(r"\b(?:KOLOM|COLUMN)\b", t_title, re.I):
                    continue
                for row in tbl.get("rows") or []:
                    if not isinstance(row, Mapping):
                        continue
                    cells = row.get("cells") or {}
                    row_fl = ""
                    row_h = None
                    for col, cell in cells.items():
                        txt = str((cell.get("text") if isinstance(cell, Mapping) else cell) or "").strip()
                        if not txt:
                            continue
                        if re.search(r"LEVEL|LANTAI|FLOOR|ELEV", str(col), re.I):
                            row_fl = row_fl or canonical_floor_name(txt)
                        if re.search(r"HEIGHT|TINGGI|H\s*\(M\)", str(col), re.I):
                            val = parse_elevation_m(txt, allow_negative=False, max_abs_m=MAX_FLOOR_HEIGHT_M)
                            if val is not None and MIN_FLOOR_HEIGHT_M <= val <= MAX_FLOOR_HEIGHT_M:
                                row_h = val
                    if row_h is not None:
                        if row_fl:
                            by_floor.setdefault(row_fl, round(row_h, 4))
                        else:
                            generic_heights.append(round(row_h, 4))
        except Exception:  # noqa: BLE001
            pass

    default_h = round(float(median(generic_heights)), 4) if generic_heights else None
    return by_floor, default_h


# ── Level aggregation & floor-to-sheet mapping ───────────────────────────────

def _merge_level_candidate(
    levels: list[dict[str, Any]],
    *,
    name: str,
    elevation_m: float | None,
    ceiling_height_m: float | None,
    source: str,
    manual_edit: bool = False,
    height_m: float | None = None,
) -> None:
    """Merge one candidate floor level into ``levels`` obeying strict authority priority."""
    raw_name = str(name or "").strip()
    if not manual_edit and raw_name and _NON_STOREY_MARKER_RE.search(raw_name):
        return
    prio = _SOURCE_PRIORITY.get(source, 9)
    canon = canonical_floor_name(raw_name) or ("" if _is_generic_level_label(raw_name) else raw_name)
    if not canon and elevation_m is None:
        return

    match = None
    # 1. Exact canonical name match
    if canon:
        for lv in levels:
            if lv["name"].lower() == canon.lower():
                match = lv
                break
    # 2. Elevation proximity match (within 0.15 m, or 0.18 m when generic/datum-only -> same floor,
    # e.g. FFL -3.65 vs SFL -3.65, FFL ±0.00 vs SFL -0.05, or Ground Floor vs Level 1 at 0.00)
    if match is None and elevation_m is not None:
        for lv in levels:
            if lv.get("elevation_m") is None:
                continue
            if manual_edit and lv.get("manual_edit"):
                continue
            lv_name = lv["name"]
            tol_m = 0.18 if (_is_generic_level_label(canon) or _is_generic_level_label(lv_name)) else 0.15
            if abs(float(lv["elevation_m"]) - float(elevation_m)) <= tol_m:
                match = lv
                break

    if match is None:
        levels.append({
            "name": canon,
            "elevation_m": round(float(elevation_m), 4) if elevation_m is not None else None,
            "ceiling_height_m": round(float(ceiling_height_m), 4) if ceiling_height_m is not None else None,
            "height_m": round(float(height_m), 4) if height_m is not None else None,
            "source": source,
            "_prio": prio,
            "manual_edit": bool(manual_edit),
        })
        return

    cur_prio = int(match.get("_prio", 9))
    if manual_edit:
        match["manual_edit"] = True
    # Name upgrade: prefer canonical storey name > descriptive > FFL > SFL > generic/empty;
    # on equal rank, prefer higher authority priority (lower prio), and prefer Ground Floor over Level 1 near 0.0.
    if canon and not _is_generic_level_label(canon):
        cur_rank = _level_name_rank(match["name"])
        new_rank = _level_name_rank(canon)
        if (
            _is_generic_level_label(match["name"])
            or new_rank < cur_rank
            or (new_rank == cur_rank and prio < cur_prio and match["name"] != canon)
            or (match["name"] == "Level 1" and canon == "Ground Floor" and abs(float(match.get("elevation_m") or 0.0)) <= 0.05)
        ):
            match["name"] = canon
    # Elevation upgrade: strict authority priority (lower prio wins; fill if missing)
    if elevation_m is not None:
        if match.get("elevation_m") is None or prio < cur_prio:
            match["elevation_m"] = round(float(elevation_m), 4)
            match["source"] = source
            match["_prio"] = prio
    elif prio < cur_prio and match.get("elevation_m") is None:
        match["source"] = source
        match["_prio"] = prio
    # Ceiling height upgrade
    if ceiling_height_m is not None and (match.get("ceiling_height_m") is None or prio < cur_prio):
        match["ceiling_height_m"] = round(float(ceiling_height_m), 4)
    if height_m is not None and (match.get("height_m") is None or prio < cur_prio):
        match["height_m"] = round(float(height_m), 4)


def _filter_noisy_elevation_markers(with_elev: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop noisy unnamed/generic spot elevations and sub-2.0 m datum/ruler clusters.

    Preserves all ``manual_edit=True`` entries and explicitly named storeys.
    """
    if len(with_elev) <= 1:
        return with_elev

    def _is_explicit(x: Mapping[str, Any]) -> bool:
        return bool(x.get("manual_edit")) or not _is_generic_level_label(str(x.get("name") or ""))

    ordered = sorted(with_elev, key=lambda x: (float(x["elevation_m"]), _floor_order_key(str(x.get("name") or ""))))
    explicit = [x for x in ordered if _is_explicit(x)]
    unnamed = [x for x in ordered if not _is_explicit(x)]
    if not unnamed:
        return ordered

    if explicit:
        explicit_elevs = [float(x["elevation_m"]) for x in explicit]
        # 1. Drop unnamed/generic markers within MIN_AUTO_STOREY_HEIGHT_M of any explicit storey
        surviving_unnamed = [
            u for u in unnamed
            if all(abs(float(u["elevation_m"]) - ev) >= MIN_AUTO_STOREY_HEIGHT_M for ev in explicit_elevs)
        ]
        # 2. Drop unnamed/generic markers that belong to a dense (< 2.0 m) spot-elevation / scale-bar cluster
        kept_unnamed: list[dict[str, Any]] = []
        if len(surviving_unnamed) == 1:
            kept_unnamed = surviving_unnamed
        elif surviving_unnamed:
            s_elevs = [float(u["elevation_m"]) for u in surviving_unnamed]
            for i, u in enumerate(surviving_unnamed):
                near_prev = (i > 0) and (abs(s_elevs[i] - s_elevs[i - 1]) < MIN_AUTO_STOREY_HEIGHT_M)
                near_next = (i + 1 < len(s_elevs)) and (abs(s_elevs[i + 1] - s_elevs[i]) < MIN_AUTO_STOREY_HEIGHT_M)
                if not (near_prev or near_next):
                    kept_unnamed.append(u)
        combined = explicit + kept_unnamed
        combined.sort(key=lambda x: (float(x["elevation_m"]), _floor_order_key(str(x.get("name") or ""))))
        return combined

    # No explicit named storeys: greedily keep levels spaced >= MIN_AUTO_STOREY_HEIGHT_M apart,
    # anchored at the elevation closest to ±0.00 m.
    anchor_idx = min(range(len(ordered)), key=lambda i: abs(float(ordered[i]["elevation_m"])))
    kept = [ordered[anchor_idx]]
    last_ev = float(ordered[anchor_idx]["elevation_m"])
    for x in ordered[anchor_idx + 1:]:
        ev = float(x["elevation_m"])
        if ev - last_ev >= MIN_AUTO_STOREY_HEIGHT_M:
            kept.append(x)
            last_ev = ev
    last_ev = float(ordered[anchor_idx]["elevation_m"])
    for x in reversed(ordered[:anchor_idx]):
        ev = float(x["elevation_m"])
        if last_ev - ev >= MIN_AUTO_STOREY_HEIGHT_M:
            kept.append(x)
            last_ev = ev
    kept.sort(key=lambda x: (float(x["elevation_m"]), _floor_order_key(str(x.get("name") or ""))))
    return kept or ordered


def _finalize_levels(
    candidates: list[dict[str, Any]],
    rebar_by_floor: Mapping[str, float],
    rebar_default_h: float | None,
    *,
    has_roof_sheet: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """Resolve missing names/elevations, sort bottom-to-top, pin ``ground_index``, and compute exact ``height_m``."""
    if not candidates:
        h = rebar_default_h if rebar_default_h is not None else DEFAULT_FLOOR_HEIGHT_M
        return (
            [{
                "index": 0,
                "name": "Ground Floor",
                "elevation_m": 0.0,
                "height_m": round(float(h), 4),
                "ceiling_height_m": None,
                "source": "rebar_hint" if rebar_default_h is not None else "default",
                "manual_edit": False,
            }],
            0,
        )

    # Deduplicate unnamed elevation-only entries that coincide within 0.15 m
    deduped: list[dict[str, Any]] = []
    for c in sorted(candidates, key=lambda x: (int(x.get("_prio", 9)), 0 if x.get("name") else 1)):
        _merge_level_candidate(
            deduped,
            name=c.get("name") or "",
            elevation_m=c.get("elevation_m"),
            ceiling_height_m=c.get("ceiling_height_m"),
            source=c.get("source") or "default",
            manual_edit=bool(c.get("manual_edit")),
            height_m=c.get("height_m"),
        )
    items = deduped

    # Separate those with elevations from those without
    with_elev = [x for x in items if x.get("elevation_m") is not None]
    without_elev = [x for x in items if x.get("elevation_m") is None]

    # Name any unnamed elevation markers intelligently after filtering noisy spot/ruler clusters
    if with_elev:
        with_elev = _filter_noisy_elevation_markers(with_elev)
        with_elev.sort(key=lambda x: (float(x["elevation_m"]), _floor_order_key(x["name"])))
        # Collapse grid-qualified / datum-only levels (e.g. "FFL (Grid D-E / 2-3)" at -2.79 m)
        # that sit within < 1.8 m of a canonical storey (e.g. "Upper Ground" at -3.65 m).
        canonical_elevs = [
            float(x["elevation_m"])
            for x in with_elev
            if canonical_floor_name(str(x.get("name") or ""))
        ]
        if canonical_elevs:
            with_elev = [
                x for x in with_elev
                if (
                    bool(x.get("manual_edit"))
                    or not _is_datum_or_grid_label(str(x.get("name") or ""))
                    or all(abs(float(x["elevation_m"]) - ce) >= 1.8 for ce in canonical_elevs)
                )
            ]
        used_names = {str(x.get("name") or "").strip().lower() for x in with_elev if x.get("name")}
        above_counter = 1
        below_counter = 1
        for x in with_elev:
            if not x["name"]:
                ev = float(x["elevation_m"])
                if abs(ev) <= 0.05 and "ground floor" not in used_names:
                    x["name"] = "Ground Floor"
                elif ev < -0.05:
                    while f"basement {below_counter}" in used_names:
                        below_counter += 1
                    x["name"] = f"Basement {below_counter}"
                    below_counter += 1
                else:
                    above_counter += 1
                    while f"level {above_counter}" in used_names:
                        above_counter += 1
                    x["name"] = f"Level {above_counter}"
                used_names.add(x["name"].lower())

        # Prevent duplicate canonical name on the top-most level (e.g. "Level 2" at both +5.21 and +16.36).
        if len(with_elev) >= 2:
            top = with_elev[-1]
            top_name_low = str(top.get("name") or "").strip().lower()
            has_lower_same = any(
                str(lv.get("name") or "").strip().lower() == top_name_low
                for lv in with_elev[:-1]
            )
            has_lower_roof = any(_is_roof_name(str(lv.get("name") or "")) for lv in with_elev[:-1])
            if has_lower_same and not top.get("manual_edit") and not _is_roof_name(top_name_low) and not has_lower_roof:
                roof_in_without = next((w for w in without_elev if _is_roof_name(str(w.get("name") or ""))), None)
                has_mezz_or_mep_below = any(
                    any(k in str(lv.get("name") or "").lower() for k in ("mezz", "mep"))
                    for lv in with_elev[:-1]
                )
                if roof_in_without is not None:
                    top["name"] = "Roof"
                    without_elev.remove(roof_in_without)
                elif has_roof_sheet or has_mezz_or_mep_below:
                    top["name"] = "Roof"

    # Determine typical floor height from known elevation steps -> rebar hint -> 3.50m default
    known_steps: list[float] = []
    for i in range(len(with_elev) - 1):
        dh = float(with_elev[i + 1]["elevation_m"]) - float(with_elev[i]["elevation_m"])
        if MIN_FLOOR_HEIGHT_M <= dh <= MAX_FLOOR_HEIGHT_M:
            known_steps.append(dh)
    typical_h = (
        round(float(median(known_steps)), 4)
        if known_steps
        else (rebar_default_h if rebar_default_h is not None else DEFAULT_FLOOR_HEIGHT_M)
    )

    if with_elev and without_elev:
        # Place elevation-less named floors in architectural order relative to elevated levels
        ordered = sorted(with_elev + without_elev, key=lambda x: _floor_order_key(x["name"]))
        # Forward pass from elevated anchors
        for i, item in enumerate(ordered):
            if item.get("elevation_m") is not None:
                continue
            prev_e = next((ordered[j] for j in range(i - 1, -1, -1) if ordered[j].get("elevation_m") is not None), None)
            next_e = next((ordered[j] for j in range(i + 1, len(ordered)) if ordered[j].get("elevation_m") is not None), None)
            if prev_e is not None and next_e is not None:
                prev_idx = ordered.index(prev_e)
                next_idx = ordered.index(next_e)
                frac = (i - prev_idx) / max(1, next_idx - prev_idx)
                item["elevation_m"] = round(
                    float(prev_e["elevation_m"]) + frac * (float(next_e["elevation_m"]) - float(prev_e["elevation_m"])),
                    4,
                )
            elif prev_e is not None:
                step = rebar_by_floor.get(prev_e["name"]) or typical_h
                item["elevation_m"] = round(float(prev_e["elevation_m"]) + step, 4)
            elif next_e is not None:
                step = rebar_by_floor.get(item["name"]) or typical_h
                item["elevation_m"] = round(float(next_e["elevation_m"]) - step, 4)
            else:
                item["elevation_m"] = 0.0
        ordered.sort(key=lambda x: (float(x["elevation_m"]), _floor_order_key(x["name"])))
    elif with_elev:
        ordered = sorted(with_elev, key=lambda x: (float(x["elevation_m"]), _floor_order_key(x["name"])))
    else:
        # No elevations anywhere: sort by natural architectural order and step by rebar hint / 3.50m
        ordered = sorted(without_elev, key=lambda x: _floor_order_key(x["name"]))
        g_idx = next((i for i, x in enumerate(ordered) if not _is_basement_name(x["name"])), 0)
        ordered[g_idx]["elevation_m"] = 0.0
        cur_e = 0.0
        for i in range(g_idx + 1, len(ordered)):
            prev_name = ordered[i - 1]["name"]
            step = ordered[i - 1].get("height_m") or rebar_by_floor.get(prev_name) or typical_h
            if ordered[i - 1]["source"] == "plan_title" and prev_name in rebar_by_floor:
                ordered[i - 1]["source"] = "rebar_hint"
            cur_e += float(step)
            ordered[i]["elevation_m"] = round(cur_e, 4)
        cur_e = 0.0
        for i in range(g_idx - 1, -1, -1):
            step = ordered[i].get("height_m") or rebar_by_floor.get(ordered[i]["name"]) or typical_h
            cur_e -= float(step)
            ordered[i]["elevation_m"] = round(cur_e, 4)

    # Pin ground_index: ±0.00 first, else lowest non-basement floor
    ground_idx = 0
    zero_cands = [
        (abs(float(lv["elevation_m"])), 0 if not _is_basement_name(lv["name"]) else 1, 0 if float(lv["elevation_m"]) >= -0.05 else 1, i)
        for i, lv in enumerate(ordered)
        if abs(float(lv["elevation_m"])) <= 0.05
    ]
    if zero_cands:
        zero_cands.sort()
        ground_idx = zero_cands[0][3]
    else:
        non_basement = [i for i, lv in enumerate(ordered) if not _is_basement_name(lv["name"])]
        if non_basement:
            # Prefer lowest non-basement with elevation >= -0.25 if any
            non_neg = [i for i in non_basement if float(ordered[i]["elevation_m"]) >= -0.25]
            ground_idx = non_neg[0] if non_neg else non_basement[0]
        else:
            ground_idx = 0

    # Compute exact floor-to-floor height_m between adjacent levels
    out_levels: list[dict[str, Any]] = []
    computed_heights: list[float] = []
    for i, lv in enumerate(ordered):
        is_manual = bool(lv.get("manual_edit"))
        explicit_h = lv.get("height_m")
        if is_manual and explicit_h is not None and MIN_FLOOR_HEIGHT_M <= float(explicit_h) <= MAX_FLOOR_HEIGHT_M:
            h_m = float(explicit_h)
        elif i + 1 < len(ordered):
            dh = float(ordered[i + 1]["elevation_m"]) - float(lv["elevation_m"])
            if dh > 0.1:
                h_m = max(MIN_FLOOR_HEIGHT_M, min(MAX_FLOOR_HEIGHT_M, dh))
            else:
                h_m = rebar_by_floor.get(lv["name"]) or typical_h
        else:
            # Top level: use explicit rebar hint for this floor if non-roof, else last typical height
            if not _is_roof_name(lv["name"]) and lv["name"] in rebar_by_floor:
                h_m = rebar_by_floor[lv["name"]]
            elif computed_heights:
                h_m = computed_heights[-1]
            else:
                h_m = rebar_default_h if rebar_default_h is not None else DEFAULT_FLOOR_HEIGHT_M

        h_m = round(max(MIN_FLOOR_HEIGHT_M, min(MAX_FLOOR_HEIGHT_M, float(h_m))), 4)
        computed_heights.append(h_m)
        out_levels.append({
            "index": i,
            "name": lv["name"] or f"Level {i + 1}",
            "elevation_m": round(float(lv["elevation_m"]), 4),
            "height_m": h_m,
            "ceiling_height_m": round(float(lv["ceiling_height_m"]), 4) if lv.get("ceiling_height_m") is not None else None,
            "source": str(lv.get("source") or "default"),
            "manual_edit": is_manual,
        })

    return out_levels, ground_idx


def _match_level_index(
    levels: Sequence[Mapping[str, Any]],
    ground_index: int,
    *,
    floor_name: str = "",
    elevation_m: float | str | None = None,
    title: str = "",
) -> int:
    """Resolve a sheet's canonical ``floor_index`` against ``levels``."""
    if not levels:
        return 0
    # 1. Exact elevation match (within 0.20 m), accepting numeric or string callouts
    elev_val = parse_elevation_m(elevation_m, allow_negative=True) if elevation_m is not None else None
    if elev_val is None:
        for cand_raw in (floor_name, title):
            m_e = _search_elev_callout(str(cand_raw or ""))
            if m_e:
                elev_val = parse_elevation_m(m_e.group(0), allow_negative=True)
                if elev_val is not None:
                    break
    if elev_val is not None:
        best = min(
            ((abs(float(lv.get("elevation_m") or 0.0) - float(elev_val)), int(lv["index"])) for lv in levels),
            key=lambda t: t[0],
        )
        if best[0] <= 0.20:
            return best[1]

    # 2. Exact raw label match (case-insensitive)
    for cand_raw in (floor_name, title):
        raw_s = re.sub(r"\s+", " ", str(cand_raw or "").strip()).lower()
        if not raw_s:
            continue
        for lv in levels:
            lv_s = re.sub(r"\s+", " ", str(lv.get("name") or "").strip()).lower()
            if lv_s and lv_s == raw_s:
                return int(lv["index"])

    # 3. Canonical name match & architectural aliases
    for cand_raw in (floor_name, title):
        canon = canonical_floor_name(cand_raw)
        if not canon:
            continue
        canon_low = canon.lower()
        for lv in levels:
            if str(lv.get("name") or "").strip().lower() == canon_low:
                return int(lv["index"])
        # Handle Ground Floor <-> Level 1 alias when near 0.0
        if canon == "Level 1":
            for lv in levels:
                if str(lv.get("name") or "").strip().lower() == "ground floor":
                    return int(lv["index"])
        if canon == "Ground Floor":
            for lv in levels:
                if str(lv.get("name") or "").strip().lower() == "level 1" and abs(float(lv.get("elevation_m") or 0.0)) <= 0.05:
                    return int(lv["index"])
        # Mezzanine / MEP partial matches
        if canon == "Mezzanine":
            for lv in levels:
                if "mezz" in str(lv.get("name") or "").lower():
                    return int(lv["index"])
        if canon == "MEP Floor":
            for lv in levels:
                if "mep" in str(lv.get("name") or "").lower():
                    return int(lv["index"])
        # Roof / Atap / Dak -> named roof level, else top level
        if canon == "Roof":
            for lv in reversed(levels):
                if _is_roof_name(str(lv.get("name") or "")):
                    return int(lv["index"])
            return int(levels[-1]["index"])
        # Basement / Semi Basement / Lower Ground -> matching below-ground level if present
        if _is_basement_name(canon):
            below_levels = [lv for lv in levels if _is_basement_name(str(lv.get("name") or "")) or float(lv.get("elevation_m") or 0.0) < -0.25]
            if below_levels:
                if "semi" in canon_low or "lower" in canon_low:
                    return int(below_levels[-1]["index"])
                return int(below_levels[0]["index"])

    # 4. Foundation / Tie-beam plans map to lowest level (index 0)
    if _is_foundation_title(f"{floor_name} {title}"):
        return 0

    return max(0, min(int(ground_index), len(levels) - 1))


# ── Syncing to mep_model.json, annotations.json, structural_rebar.json ───────

def _sync_mep_model_levels(
    project_id: str,
    levels: Sequence[Mapping[str, Any]],
    ground_index: int,
    sheet_floors: Mapping[str, int],
    *,
    force: bool = False,
) -> bool:
    """Sync ``floors``, ``ground_index``, and ``sheetFloors`` into ``mep_model.json`` via ``mep_api`` helpers."""
    import mep_api

    floors_payload = [
        {"name": str(lv["name"]), "height_m": round(float(lv["height_m"]), 4)}
        for lv in levels
    ]
    if not floors_payload:
        return False

    with project_write_lock(project_id):
        ann = mep_api._annotations(project_id)
        rec = mep_api._read_model(project_id)
        if rec is None:
            mechx = mep_api._default_mechx(project_id, ann)
            cur_rev = 0
        else:
            mechx = copy.deepcopy(rec["mechx"])
            cur_rev = int(rec["rev"])

        proj = mechx.setdefault("project", {})
        cur_floors = proj.get("floors") or []
        meta = proj.get("bimLevelsMeta") if isinstance(proj.get("bimLevelsMeta"), Mapping) else None

        # Detect whether user or IFC import manually customized MEP floors
        is_default_mep = (
            len(cur_floors) <= 1
            and (
                not cur_floors
                or (
                    str(cur_floors[0].get("name") or "").strip().lower() in ("lantai 1", "ground floor", "level 1", "floor 1")
                    and abs(float(cur_floors[0].get("height_m") or 3.5) - 3.5) < 1e-3
                )
            )
        )
        matches_prev_auto = (
            meta is not None
            and isinstance(meta.get("floors_snapshot"), list)
            and cur_floors == meta["floors_snapshot"]
        )
        is_unreviewed_bridge = (
            isinstance(proj.get("buildingProposalMeta"), Mapping)
            and proj["buildingProposalMeta"].get("reviewed") is False
        )
        has_ifc_arch = bool(proj.get("ifc_origin_transform"))
        can_update_floors = force or (not has_ifc_arch and (is_default_mep or matches_prev_auto or is_unreviewed_bridge))

        changed = False
        if can_update_floors:
            if proj.get("floors") != floors_payload or int(proj.get("ground_index") or 0) != int(ground_index):
                proj["floors"] = floors_payload
                proj["ground_index"] = int(ground_index)
                proj["bimLevelsMeta"] = {
                    "source": "bim_levels",
                    "floors_snapshot": copy.deepcopy(floors_payload),
                    "ground_index": int(ground_index),
                }
                changed = True

        # Ensure sheets referenced in sheet_floors exist in mechx["sheets"]
        known_sids = {str(s.get("id")) for s in (mechx.get("sheets") or []) if isinstance(s, Mapping)}
        max_fl = max(0, len(proj.get("floors") or floors_payload) - 1)
        prev_auto_sf = set((meta.get("auto_sheet_floors") or []) if isinstance(meta, Mapping) else [])
        cur_sf = dict(mechx.get("sheetFloors") or {})
        new_auto_sf = set(prev_auto_sf)

        for sid, fl_idx in sheet_floors.items():
            clamped = max(0, min(int(fl_idx), max_fl))
            if sid not in known_sids:
                w, h = mep_api._sheet_px(project_id, sid) or (2384.0, 1684.0)
                mechx.setdefault("sheets", []).append({
                    "id": sid,
                    "name": sid,
                    "pdfPath": None,
                    "pageIndex": 0,
                    "w": w,
                    "h": h,
                })
                known_sids.add(sid)
                changed = True
            existing_val = cur_sf.get(sid)
            if (
                force
                or existing_val is None
                or sid in prev_auto_sf
                or (existing_val == 0 and is_default_mep)
                or int(existing_val) > max_fl
            ):
                if cur_sf.get(sid) != clamped:
                    cur_sf[sid] = clamped
                    changed = True
                new_auto_sf.add(sid)

        # Prune superseded/inactive PDF ghost sheets from sheetFloors & mechx["sheets"]
        # (never drop sheets that still host MEP network nodes).
        try:
            proj_rec = store.get_project(project_id) or {}
        except Exception:  # noqa: BLE001
            proj_rec = {}
        active_files = {
            str(sf["name"])
            for sf in (proj_rec.get("source_files") or [])
            if isinstance(sf, Mapping) and sf.get("name") and not sf.get("superseded_by")
        }
        if active_files:
            node_sids = {
                str(nd.get("sheetId"))
                for nd in ((mechx.get("network") or {}).get("nodes") or [])
                if isinstance(nd, Mapping) and nd.get("sheetId")
            }

            def _is_stale_sheet_id(sid: str) -> bool:
                if sid in node_sids:
                    return False
                fname = _parse_sheet_key(sid)[0]
                return bool(fname) and fname not in active_files

            stale_sf_keys = [k for k in list(cur_sf.keys()) if _is_stale_sheet_id(str(k))]
            for k in stale_sf_keys:
                cur_sf.pop(k, None)
                new_auto_sf.discard(str(k))
                changed = True
            cur_sheets_list = mechx.get("sheets") or []
            kept_sheets = [
                s for s in cur_sheets_list
                if not (isinstance(s, Mapping) and s.get("id") and _is_stale_sheet_id(str(s["id"])))
            ]
            if len(kept_sheets) != len(cur_sheets_list):
                mechx["sheets"] = kept_sheets
                changed = True

        if changed or rec is None:
            mechx["sheetFloors"] = cur_sf
            if isinstance(proj.get("bimLevelsMeta"), dict):
                proj["bimLevelsMeta"]["auto_sheet_floors"] = sorted(new_auto_sf)
            try:
                mep_api._validate_mechx(mep_api.effective_mechx(project_id, mechx, ann))
            except Exception:  # noqa: BLE001
                log.warning("bim_levels: skipped invalid MEP model sync for %s", project_id, exc_info=True)
                return False
            mep_api._write_model(project_id, mechx, cur_rev + 1)
            return True
    return False


def _sync_annotations_sheet_levels(
    project_id: str,
    sheet_levels_map: Mapping[str, str],
    *,
    force: bool = False,
) -> dict[str, str]:
    """Sync plan sheet -> floor_name mapping into ``annotations.json['sheet_levels']`` without clobbering manual edits."""
    if not sheet_levels_map:
        return {}
    import main as _main

    with project_write_lock(project_id), _main._ANN_LOCK:
        ann = _main._read_annotations(project_id)
        cur_sl = dict(ann.get("sheet_levels") or {}) if isinstance(ann.get("sheet_levels"), Mapping) else {}
        prev_auto = dict(ann.get("_bim_auto_sheet_levels") or {}) if isinstance(ann.get("_bim_auto_sheet_levels"), Mapping) else {}
        changed = False

        for sid, fname in sheet_levels_map.items():
            existing = str(cur_sl.get(sid) or "").strip()
            was_auto = sid in prev_auto and prev_auto.get(sid) == existing
            if force or not existing or was_auto:
                if cur_sl.get(sid) != fname:
                    cur_sl[sid] = fname
                    changed = True
                prev_auto[sid] = fname

        if changed:
            ann["sheet_levels"] = cur_sl
            ann["_bim_auto_sheet_levels"] = prev_auto
            _main._write_annotations(project_id, ann)
        return cur_sl


def _sync_rebar_column_heights(
    project_id: str,
    levels: Sequence[Mapping[str, Any]],
    ground_index: int,
    sheet_floors: Mapping[str, int],
) -> int:
    """Update non-manually-edited column ``height_m`` in ``structural_rebar.json`` if present."""
    rebar_path = store.PROJECTS_DIR / project_id / "structural_rebar.json"
    if not rebar_path.is_file() or not levels:
        return 0
    import rebar_details

    by_idx = {int(lv["index"]): float(lv["height_m"]) for lv in levels}
    by_name = {str(lv["name"]).lower(): float(lv["height_m"]) for lv in levels}
    default_h = by_idx.get(ground_index, float(levels[0]["height_m"]))

    updated = 0
    with project_write_lock(project_id):
        cur = rebar_details.load_raw(project_id)
        members = list(cur.get("members") or [])
        if not members:
            return 0
        for m in members:
            if m.get("type") != "column" or m.get("manual_edit"):
                continue
            target_h: float | None = None
            src_sid = _norm_sheet_id(str(m.get("source_sheet") or ""))
            if src_sid and src_sid in sheet_floors:
                target_h = by_idx.get(int(sheet_floors[src_sid]))
            if target_h is None:
                fl_hint = canonical_floor_name(f"{m.get('name') or ''} {m.get('notes') or ''}")
                if fl_hint and fl_hint.lower() in by_name:
                    target_h = by_name[fl_hint.lower()]
            if target_h is None and isinstance(m.get("area_counts"), Mapping) and len(m["area_counts"]) == 1:
                only_area = canonical_floor_name(next(iter(m["area_counts"].keys())))
                if only_area and only_area.lower() in by_name:
                    target_h = by_name[only_area.lower()]
            if target_h is None:
                target_h = default_h
            old_h = float(m.get("height_m") or DEFAULT_FLOOR_HEIGHT_M)
            if abs(target_h - old_h) > 1e-4:
                m["height_m"] = round(float(target_h), 4)
                updated += 1
        if updated > 0:
            rebar_details.save_raw(project_id, cur["settings"], members)
    return updated


# ── Public API: Level Extraction ─────────────────────────────────────────────

def extract_project_levels(project_id: str, *, force: bool = False) -> dict[str, Any]:
    """Detect building levels, elevations, floor-to-floor heights, and sheet-to-floor mappings.

    Authority priority:
      1. Section / Elevation sheet ``level_markers`` (Vision + PDF/CAD text)
      2. Plan sheet elevation markings & title tags
      3. Structural column schedule / ``structural_rebar.json`` elevation/height hints
      4. ``3.50 m`` floor-to-floor default when unstated

    Preserves ``manual_locked`` and per-floor ``manual_edit=True`` entries unless ``force=True``.
    """
    project_dir = store.PROJECTS_DIR / project_id
    sheets = _collect_project_sheets(project_id)

    with project_write_lock(project_id):
        cur_bim = _read_bim_unlocked(project_id)

    manual_locked = bool(cur_bim.get("manual_locked"))
    existing_levels = [dict(lv) for lv in (cur_bim.get("levels") or []) if isinstance(lv, Mapping)]

    # Respect manual_locked unless force=True
    if manual_locked and not force and existing_levels:
        levels = existing_levels
        ground_index = max(0, min(int(cur_bim.get("ground_index") or 0), len(levels) - 1))
        sheet_floors, sheet_levels_names = _map_sheets_to_levels(project_id, sheets, levels, ground_index, force=False)
        mep_synced = _sync_mep_model_levels(project_id, levels, ground_index, sheet_floors, force=False)
        _sync_annotations_sheet_levels(project_id, sheet_levels_names, force=False)
        return {
            "project_id": project_id,
            "rev": int(cur_bim.get("rev") or 0),
            "levels": levels,
            "ground_index": ground_index,
            "manual_locked": True,
            "sheet_floors": sheet_floors,
            "sheet_levels": sheet_levels_names,
            "rebar_columns_updated": 0,
            "mep_synced": mep_synced,
        }

    candidates: list[dict[str, Any]] = []

    # Tier 1: Section & Elevation sheets (highest auto authority)
    for sh in sheets:
        if sh["sheet_kind"] not in ("section", "elevation"):
            continue
        if _is_auxiliary_sheet(sh):
            continue
        vis = sh.get("vision")
        vis_elevated_count = 0
        if isinstance(vis, Mapping) and vis.get("level_markers"):
            markers = _normalize_marker_set_units([dict(m) for m in vis["level_markers"] if isinstance(m, Mapping)])
            for mk in markers:
                if mk.get("elevation_m") is not None:
                    vis_elevated_count += 1
                _merge_level_candidate(
                    candidates,
                    name=str(mk.get("label") or ""),
                    elevation_m=mk.get("elevation_m"),
                    ceiling_height_m=mk.get("ceiling_height_m"),
                    source="section_marker",
                )
        # Skip raw PDF/CAD text line scraping when Vision already returned structured elevated level markers
        # (raw text scraping on sections frequently emits spot elevations and 1 m datum ticks).
        if vis_elevated_count >= 2:
            continue
        lines = _read_page_text_lines(project_dir, sh["file"], sh["page"], sh.get("cad_meta"))
        if lines:
            for mk in _extract_level_markers_from_lines(lines):
                _merge_level_candidate(
                    candidates,
                    name=str(mk.get("label") or ""),
                    elevation_m=mk.get("elevation_m"),
                    ceiling_height_m=mk.get("ceiling_height_m"),
                    source="section_marker",
                )

    # Tier 2: Plan sheets (elevation callouts -> plan_elevation; title/floor_name -> plan_title)
    for sh in sheets:
        if sh["sheet_kind"] in ("section", "elevation", "cover", "schedule", "detail"):
            continue
        vis = sh.get("vision")
        title = sh.get("title") or ""
        if _NON_STOREY_SHEET_RE.search(title) or _is_auxiliary_sheet(sh):
            continue
        cad_layout = str((sh.get("cad_meta") or {}).get("layout") or "")
        vis_floor = str(vis.get("floor_name") or "").strip() if isinstance(vis, Mapping) else ""
        vis_elev = vis.get("elevation_m") if isinstance(vis, Mapping) else None
        vis_ceil = vis.get("ceiling_height_m") if isinstance(vis, Mapping) else None

        # Any level_markers reported on a plan sheet
        if isinstance(vis, Mapping) and vis.get("level_markers"):
            markers = _normalize_marker_set_units([dict(m) for m in vis["level_markers"] if isinstance(m, Mapping)])
            for mk in markers:
                mk_lbl = str(mk.get("label") or "").strip()
                if mk_lbl and _NON_STOREY_MARKER_RE.search(mk_lbl):
                    continue
                mk_elev = mk.get("elevation_m")
                _merge_level_candidate(
                    candidates,
                    name=mk_lbl or vis_floor or canonical_floor_name(title),
                    elevation_m=mk_elev,
                    ceiling_height_m=mk.get("ceiling_height_m") or vis_ceil,
                    source="plan_elevation" if mk_elev is not None else "plan_title",
                )

        # Title / layout / Vision floor_name + elevation
        fl_name = canonical_floor_name(vis_floor) or canonical_floor_name(title) or canonical_floor_name(cad_layout)
        elev_m = parse_elevation_m(vis_elev, allow_negative=True) if vis_elev is not None else None
        if elev_m is None:
            # Check for elevation printed in title itself (e.g. "DENAH LANTAI 2 (EL. +4.00)")
            m_te = _search_elev_callout(title)
            if m_te:
                elev_m = parse_elevation_m(m_te.group(0), allow_negative=True)
        if elev_m is None and fl_name:
            # Scan plan text for explicit FFL/EL callout matching this floor
            lines = _read_page_text_lines(project_dir, sh["file"], sh["page"], sh.get("cad_meta"))
            for ln in lines[:120]:
                if re.search(r"\b(?:F\.?F\.?L\.?|S\.?F\.?L\.?|EL(?:EV(?:ASI)?)?\.?|PEIL)\b", ln, re.I):
                    m_ln = _BARE_TAGGED_ELEV_RE.search(ln) or _search_elev_callout(ln)
                    if m_ln:
                        val = parse_elevation_m(m_ln.group(0), allow_negative=True)
                        if val is not None:
                            # If line also names another floor, ignore mismatch
                            ln_fl = canonical_floor_name(ln)
                            if not ln_fl or ln_fl.lower() == fl_name.lower():
                                elev_m = val
                                break
        if fl_name or elev_m is not None:
            # Skip foundation-only titles without explicit storey elevation (they map to lowest storey)
            if not fl_name and _is_foundation_title(title) and elev_m is None:
                continue
            _merge_level_candidate(
                candidates,
                name=fl_name,
                elevation_m=elev_m,
                ceiling_height_m=vis_ceil,
                source="plan_elevation" if elev_m is not None else "plan_title",
            )

    # Tier 3: Structural column schedule / rebar elevation & height hints
    rebar_by_floor, rebar_default_h = _extract_rebar_level_hints(project_id)
    if not candidates and rebar_by_floor:
        for fl_name, h_m in rebar_by_floor.items():
            _merge_level_candidate(
                candidates,
                name=fl_name,
                elevation_m=None,
                ceiling_height_m=None,
                source="rebar_hint",
                height_m=h_m,
            )

    # Preserve per-floor manual_edit=True entries from existing bim_model.json unless force=True
    if not force:
        for lv in existing_levels:
            if lv.get("manual_edit"):
                _merge_level_candidate(
                    candidates,
                    name=str(lv.get("name") or ""),
                    elevation_m=lv.get("elevation_m"),
                    ceiling_height_m=lv.get("ceiling_height_m"),
                    source="manual",
                    manual_edit=True,
                    height_m=lv.get("height_m"),
                )

    has_roof_sheet = any(
        sh.get("sheet_kind") == "plan"
        and not _is_auxiliary_sheet(sh)
        and not _NON_STOREY_SHEET_RE.search(str(sh.get("title") or ""))
        and canonical_floor_name(
            f"{(sh.get('vision') or {}).get('floor_name') if isinstance(sh.get('vision'), Mapping) else ''} "
            f"{sh.get('title') or ''}"
        ) == "Roof"
        for sh in sheets
    )
    levels, ground_index = _finalize_levels(
        candidates,
        rebar_by_floor,
        rebar_default_h,
        has_roof_sheet=has_roof_sheet,
    )
    sheet_floors, sheet_levels_names = _map_sheets_to_levels(project_id, sheets, levels, ground_index, force=force)

    # Persist into bim_model.json (preserving grids, sheet_alignments, elements)
    with project_write_lock(project_id):
        bim = _read_bim_unlocked(project_id)
        bim["levels"] = levels
        bim["ground_index"] = ground_index
        if force:
            bim["manual_locked"] = False
        # Keep non-manual sheet_alignments floor metadata in sync and prune superseded/removed files
        active_sids = {str(sh.get("sheet_id") or "") for sh in sheets}
        pruned_alignments: dict[str, Any] = {}
        for sid, al in (bim.get("sheet_alignments") or {}).items():
            if sid not in active_sids:
                continue
            if isinstance(al, dict) and not al.get("manual_edit") and sid in sheet_floors:
                fi = sheet_floors[sid]
                al["floor_index"] = fi
                al["floor_name"] = levels[fi]["name"]
            pruned_alignments[sid] = al
        bim["sheet_alignments"] = pruned_alignments
        saved_bim = _write_bim_locked(project_id, bim)

    mep_synced = _sync_mep_model_levels(project_id, levels, ground_index, sheet_floors, force=force)
    _sync_annotations_sheet_levels(project_id, sheet_levels_names, force=force)
    rebar_updated = _sync_rebar_column_heights(project_id, levels, ground_index, sheet_floors)

    return {
        "project_id": project_id,
        "rev": int(saved_bim["rev"]),
        "levels": levels,
        "ground_index": ground_index,
        "manual_locked": bool(saved_bim.get("manual_locked")),
        "sheet_floors": sheet_floors,
        "sheet_levels": sheet_levels_names,
        "rebar_columns_updated": rebar_updated,
        "mep_synced": mep_synced,
    }


def _map_sheets_to_levels(
    project_id: str,
    sheets: Sequence[Mapping[str, Any]],
    levels: Sequence[Mapping[str, Any]],
    ground_index: int,
    *,
    force: bool = False,
) -> tuple[dict[str, int], dict[str, str]]:
    """Map every plan sheet to ``(floor_index, floor_name)`` preserving manual ``sheet_levels`` when not forced."""
    existing_sl: dict[str, str] = {}
    prev_auto_sl: dict[str, str] = {}
    try:
        import main as _main
        with project_write_lock(project_id), _main._ANN_LOCK:
            ann = _main._read_annotations(project_id)
        if isinstance(ann.get("sheet_levels"), Mapping):
            existing_sl = {str(k): str(v) for k, v in ann["sheet_levels"].items() if v}
        if isinstance(ann.get("_bim_auto_sheet_levels"), Mapping):
            prev_auto_sl = {str(k): str(v) for k, v in ann["_bim_auto_sheet_levels"].items() if v}
    except Exception:  # noqa: BLE001
        pass

    sheet_floors: dict[str, int] = {}
    sheet_levels_names: dict[str, str] = {}

    # A uniform all-"Ground Floor" / all-"Level 1" / all-"Lantai 1" / all-ground sheet_levels map
    # without _bim_auto_sheet_levels is a legacy default, not a manual per-sheet override by the user.
    ground_name_low = str(levels[ground_index]["name"] or "").strip().lower() if 0 <= ground_index < len(levels) else ""
    sl_unique = {str(v).strip().lower() for v in existing_sl.values() if str(v).strip()}
    uniform_default_sl = (
        not prev_auto_sl
        and len(existing_sl) >= 3
        and len(sl_unique) == 1
        and next(iter(sl_unique)) in {"ground floor", "level 1", "lantai 1", ground_name_low}
    )

    for sh in sheets:
        if sh.get("sheet_kind") != "plan":
            continue
        sid = str(sh["sheet_id"])
        vis = sh.get("vision") if isinstance(sh.get("vision"), Mapping) else {}
        cad = sh.get("cad_meta") if isinstance(sh.get("cad_meta"), Mapping) else {}
        title = f"{sh.get('title') or ''} {cad.get('layout') or ''}".strip()

        manual_sl = ""
        if not force and not uniform_default_sl and sid in existing_sl and prev_auto_sl.get(sid) != existing_sl[sid]:
            manual_sl = existing_sl[sid]

        if manual_sl:
            fl_idx = _match_level_index(levels, ground_index, floor_name=manual_sl, title=title)
            sheet_floors[sid] = fl_idx
            sheet_levels_names[sid] = manual_sl
            continue

        fl_idx = _match_level_index(
            levels,
            ground_index,
            floor_name=str(vis.get("floor_name") or ""),
            elevation_m=vis.get("elevation_m"),
            title=title,
        )
        sheet_floors[sid] = fl_idx
        sheet_levels_names[sid] = str(levels[fl_idx]["name"]) if 0 <= fl_idx < len(levels) else "Ground Floor"

    return sheet_floors, sheet_levels_names


# ── Structural Grid Detection & Multi-Sheet X/Y Alignment ────────────────────

def _norm_grid_label(raw: Any) -> str | None:
    s = re.sub(r"\s+", "", str(raw or "").strip().upper())
    if not s or len(s) > 8:
        return None
    if not _GRID_LABEL_RE.match(s):
        return None
    if re.match(r"^0\d", s):
        return None
    return s


def _grid_label_sort_key(label: str) -> tuple[int, int, str]:
    s = str(label or "").strip().upper()
    m_num = re.fullmatch(r"(\d+)(?:\.(\d+))?", s)
    if m_num:
        return (0, int(m_num.group(1)), m_num.group(2) or "")
    m_alpha = re.fullmatch(r"([A-Z]+)(?:\.(\d+))?", s)
    if m_alpha:
        letters = m_alpha.group(1)
        return (1, len(letters), letters + (f".{m_alpha.group(2)}" if m_alpha.group(2) else ""))
    return (2, len(s), s)


_RATIO_SCALE_RE = re.compile(r"\b1\s*[:/]\s*(\d+(?:\.\d+)?)\b")


def _parse_ratio_scale_denominator(sh: Mapping[str, Any]) -> float | None:
    """Extract numeric denominator N from a sheet's printed/label ``1:N`` scale, if present."""
    sources: list[Any] = [sh.get("scale_label"), sh.get("scale")]
    for sub_key in ("cad_meta", "vision"):
        sub = sh.get(sub_key)
        if isinstance(sub, Mapping):
            sources.append(sub.get("scale_label"))
            sources.append(sub.get("scale"))
    for src in sources:
        if isinstance(src, Mapping):
            for num_key in ("denominator", "ratio", "n"):
                nv = src.get(num_key)
                if isinstance(nv, (int, float)) and not isinstance(nv, bool):
                    fv = float(nv)
                    if 1.0 <= fv <= 10000.0:
                        return fv
            for txt_key in ("label", "scale_label", "text", "raw", "display"):
                tv = src.get(txt_key)
                if isinstance(tv, str) and tv.strip():
                    m = _RATIO_SCALE_RE.search(tv)
                    if m:
                        fv = float(m.group(1))
                        if 1.0 <= fv <= 10000.0:
                            return fv
        elif isinstance(src, str) and src.strip():
            m = _RATIO_SCALE_RE.search(src)
            if m:
                fv = float(m.group(1))
                if 1.0 <= fv <= 10000.0:
                    return fv
    return None


def _resolve_sheet_scale_and_size(
    project_id: str,
    sh: Mapping[str, Any],
    mep_calibrations: Mapping[str, float],
) -> tuple[float, float, float]:
    """Return ``(meters_per_px, width_px, height_px)`` for one sheet."""
    sid = str(sh["sheet_id"])
    mpp = 0.0
    if sid in mep_calibrations and float(mep_calibrations[sid]) > 0:
        mpp = float(mep_calibrations[sid])
    elif sh.get("ann_units_per_px") and float(sh["ann_units_per_px"]) > 0:
        mpp = float(sh["ann_units_per_px"]) * M_PER_FT
    elif isinstance(sh.get("cad_meta"), Mapping) and sh["cad_meta"].get("units_per_px"):
        try:
            v = float(sh["cad_meta"]["units_per_px"]) * M_PER_FT
            if v > 0:
                mpp = v
        except (TypeError, ValueError):
            pass
    elif isinstance(sh.get("scale"), Mapping) and sh["scale"].get("upp"):
        try:
            v = float(sh["scale"]["upp"]) * M_PER_FT
            if v > 0:
                mpp = v
        except (TypeError, ValueError):
            pass

    # Defensive 25.4x meters_per_px sanity guard (mm-vs-inch calibration corruption)
    if mpp > 0.0:
        scale_n = _parse_ratio_scale_denominator(sh)
        if scale_n is not None and scale_n > 0.0:
            true_mpp = scale_n * 0.0254 / 144.0
            bad_mpp = 25.4 * true_mpp
            if abs(mpp - bad_mpp) / bad_mpp <= 0.02:
                log.warning(
                    "bim_levels: detected 25.4x meters_per_px anomaly on %s "
                    "(got %.8f vs expected %.8f for 1:%g); using true printed scale",
                    sid,
                    mpp,
                    true_mpp,
                    scale_n,
                )
                mpp = true_mpp

    w_px, h_px = 0.0, 0.0
    pdf_path = sh.get("pdf_path")
    page_1based = int(sh.get("page") or 1)
    if isinstance(pdf_path, Path) and pdf_path.is_file():
        try:
            import pdfdoc
            w_pt, h_pt = pdfdoc.page_size(pdf_path, page_1based)
            w_px, h_px = float(w_pt) * PX_PER_PT, float(h_pt) * PX_PER_PT
        except Exception:  # noqa: BLE001
            pass
    if (w_px <= 0 or h_px <= 0) and isinstance(sh.get("cad_meta"), Mapping):
        w_pt = float(sh["cad_meta"].get("pdf_width_pt") or 0.0)
        h_pt = float(sh["cad_meta"].get("pdf_height_pt") or 0.0)
        if w_pt > 0 and h_pt > 0:
            w_px, h_px = w_pt * PX_PER_PT, h_pt * PX_PER_PT
    if w_px <= 0 or h_px <= 0:
        w_px, h_px = 2384.0, 1684.0
    return mpp, w_px, h_px


def _detect_grids_vector_pdf(pdf_path: Path, page_1based: int) -> list[dict[str, Any]]:
    """Detect labelled structural grid lines via ``grids.py`` in visual canvas pixel coordinates."""
    if not pdf_path.is_file():
        return []
    import grids
    import pdfdoc

    out: list[dict[str, Any]] = []
    try:
        with pdfdoc.open_pdf(pdf_path) as doc:
            p0 = int(page_1based) - 1
            if p0 < 0 or p0 >= len(doc):
                return []
            page = doc[p0]
            rot = int(getattr(page, "rotation", 0) or 0) % 360
            rm = page.rotation_matrix if rot else None
            for g in grids.read_grids(page, keep_bubbles=True):
                lbl = _norm_grid_label(g.get("label"))
                if not lbl:
                    continue
                ax_raw = str(g.get("axis") or "")
                if ax_raw not in ("v", "h"):
                    continue
                pos_pt = float(g.get("pos") or 0.0)
                ext = g.get("ext") or (0.0, 0.0)
                e0, e1 = float(ext[0]), float(ext[1])
                if rm is not None:
                    p_a = (pdfdoc.Point(pos_pt, e0) if ax_raw == "v" else pdfdoc.Point(e0, pos_pt)) * rm
                    p_b = (pdfdoc.Point(pos_pt, e1) if ax_raw == "v" else pdfdoc.Point(e1, pos_pt)) * rm
                    vis_ax = ("h" if ax_raw == "v" else "v") if rot in (90, 270) else ax_raw
                    if vis_ax == "v":
                        vis_pos = (float(p_a.x) + float(p_b.x)) * 0.5
                        vis_ext = (min(float(p_a.y), float(p_b.y)), max(float(p_a.y), float(p_b.y)))
                    else:
                        vis_pos = (float(p_a.y) + float(p_b.y)) * 0.5
                        vis_ext = (min(float(p_a.x), float(p_b.x)), max(float(p_a.x), float(p_b.x)))
                else:
                    vis_ax = ax_raw
                    vis_pos = pos_pt
                    vis_ext = (min(e0, e1), max(e0, e1))

                world_axis = "x" if vis_ax == "v" else "y"
                out.append({
                    "label": lbl,
                    "axis": world_axis,
                    "pos_px": round(vis_pos * PX_PER_PT, 3),
                    "ext_px": (round(vis_ext[0] * PX_PER_PT, 2), round(vis_ext[1] * PX_PER_PT, 2)),
                    "confidence": float(g.get("confidence") or 0.8),
                    "source": "grid_vector",
                })
    except Exception:  # noqa: BLE001
        log.debug("bim_levels: vector grid read failed for %s p%d", pdf_path, page_1based, exc_info=True)
    return out


def _detect_grids_from_cad_scene(scene: Mapping[str, Any] | None, w_px: float, h_px: float) -> list[dict[str, Any]]:
    """Detect structural grid lines and bubble labels natively from an ibk-cad-scene/1 scene."""
    if not isinstance(scene, Mapping):
        return []
    frame = scene.get("frame") or scene.get("extents") or {}
    try:
        fx0, fy0 = float(frame["minX"]), float(frame["minY"])
        fw = max(1e-9, float(frame["maxX"]) - fx0)
        fh = max(1e-9, float(frame["maxY"]) - fy0)
    except (KeyError, TypeError, ValueError):
        return []

    inv_fw_w = w_px / fw
    inv_fh_h = h_px / fh
    min_line_span = 0.14 * min(fw, fh)
    min_v_px = 0.15 * h_px
    min_h_px = 0.15 * w_px

    layer_map = {str(l["name"]): l for l in (scene.get("layers") or []) if isinstance(l, dict) and l.get("name")}
    hidden_layers: set[str] = set()
    grid_layer_cache: dict[str, bool] = {}
    for lname, lobj in layer_map.items():
        if not lobj.get("on", True) or lobj.get("frozen", False):
            hidden_layers.add(lname)
        grid_layer_cache[lname] = bool(_GRID_LAYER_RE.search(lname))

    def _is_grid_layer(lname: str) -> bool:
        cached = grid_layer_cache.get(lname)
        if cached is not None:
            return cached
        val = bool(_GRID_LAYER_RE.search(lname))
        grid_layer_cache[lname] = val
        return val

    blocks = scene.get("blocks") or {}
    v_lines: list[tuple[float, float, float]] = []  # (x_px, y0_px, y1_px)
    h_lines: list[tuple[float, float, float]] = []  # (y_px, x0_px, x1_px)
    bubbles: list[tuple[str, float, float, bool]] = []  # (label, x_px, y_px, on_grid_layer)
    circles: list[tuple[float, float, float]] = []

    def _extract_insert_attribs(ent: Mapping[str, Any], ix: float, iy: float) -> tuple[tuple[str, float, float], ...]:
        attribs = ent.get("attribs")
        if not attribs:
            return ()
        out_att: list[tuple[str, float, float]] = []
        if isinstance(attribs, dict):
            for av in attribs.values():
                lbl = _norm_grid_label(av)
                if lbl:
                    out_att.append((lbl, ix, iy))
        elif isinstance(attribs, list):
            for att in attribs:
                if isinstance(att, Mapping):
                    lbl = _norm_grid_label(att.get("text"))
                    if lbl:
                        try:
                            ax = float(att.get("x") or ix)
                            ay = float(att.get("y") or iy)
                        except (TypeError, ValueError):
                            ax, ay = ix, iy
                        out_att.append((lbl, ax, ay))
        return tuple(out_att)

    def _insert_local_mat(
        ent: Mapping[str, Any],
        blk: Mapping[str, Any],
    ) -> tuple[float, float, float, float, float, float]:
        base = blk.get("base") or [0.0, 0.0]
        ox, oy = float(base[0]), float(base[1])
        sx, sy = float(ent.get("sx") or 1.0), float(ent.get("sy") or 1.0)
        rot = math.radians(float(ent.get("rotation") or 0.0))
        ca, sa = math.cos(rot), math.sin(rot)
        m_a, m_b = ca * sx, sa * sx
        m_c, m_d = -sa * sy, ca * sy
        m_tx = float(ent.get("x") or 0.0) - (m_a * ox + m_c * oy)
        m_ty = float(ent.get("y") or 0.0) - (m_b * ox + m_d * oy)
        return (m_a, m_b, m_c, m_d, m_tx, m_ty)

    # Precompute cycle-safe memoized grid-relevant items per block (no deepcopy / _transform_entity).
    blk_grid_items: dict[str, list[tuple[Any, ...]]] = {}
    _visiting_blks: set[str] = set()

    def _get_blk_items(bname: str) -> list[tuple[Any, ...]]:
        if not bname:
            return []
        cached = blk_grid_items.get(bname)
        if cached is not None:
            return cached
        if bname in _visiting_blks:
            return []
        blk = blocks.get(bname)
        if not isinstance(blk, Mapping):
            blk_grid_items[bname] = []
            return []
        _visiting_blks.add(bname)
        items: list[tuple[Any, ...]] = []
        for ce in blk.get("entities") or []:
            if not isinstance(ce, Mapping):
                continue
            raw_lay = str(ce.get("layer") or "0")
            if raw_lay != "0" and raw_lay in hidden_layers:
                continue
            et = ce.get("type")
            if et == "LINE":
                try:
                    x1, y1 = float(ce["x1"]), float(ce["y1"])
                    x2, y2 = float(ce["x2"]), float(ce["y2"])
                except (KeyError, TypeError, ValueError):
                    continue
                items.append(("LINE", raw_lay, x1, y1, x2, y2, math.hypot(x2 - x1, y2 - y1)))
            elif et == "CIRCLE":
                try:
                    cx, cy = float(ce["cx"]), float(ce["cy"])
                    abs_r = abs(float(ce.get("r") or 0.0))
                except (KeyError, TypeError, ValueError):
                    continue
                items.append(("CIRCLE", raw_lay, cx, cy, abs_r))
            elif et in ("TEXT", "MTEXT"):
                lbl = _norm_grid_label(ce.get("text"))
                if lbl:
                    try:
                        tx, ty = float(ce["x"]), float(ce["y"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    items.append(("TEXT", raw_lay, tx, ty, lbl))
            elif et == "INSERT":
                try:
                    ix, iy = float(ce.get("x") or 0.0), float(ce.get("y") or 0.0)
                except (TypeError, ValueError):
                    ix, iy = 0.0, 0.0
                valid_attribs = _extract_insert_attribs(ce, ix, iy)
                child_bname = str(ce.get("block") or "")
                child_items = _get_blk_items(child_bname)
                if valid_attribs or child_items:
                    local_mat: tuple[float, float, float, float, float, float] | None = None
                    if child_items:
                        child_blk = blocks.get(child_bname)
                        if isinstance(child_blk, Mapping):
                            try:
                                local_mat = _insert_local_mat(ce, child_blk)
                            except (KeyError, TypeError, ValueError, IndexError):
                                local_mat = None
                    items.append(("INSERT", raw_lay, valid_attribs, child_bname, local_mat))
        _visiting_blks.remove(bname)
        blk_grid_items[bname] = items
        return items

    def _walk_block(
        items: list[tuple[Any, ...]],
        mat: tuple[float, float, float, float, float, float],
        scale_s: float,
        max_scale: float,
        depth: int,
        parent_layer: str | None,
    ) -> None:
        ma, mb, mc, md, mtx, mty = mat
        for item in items:
            raw_lay = item[1]
            lay_name = parent_layer if (raw_lay == "0" and parent_layer) else raw_lay
            if lay_name in hidden_layers:
                continue
            kind = item[0]
            if kind == "LINE":
                if item[6] * max_scale < min_line_span:
                    continue
                x1, y1, x2, y2 = item[2], item[3], item[4], item[5]
                wx1 = ma * x1 + mc * y1 + mtx
                wy1 = mb * x1 + md * y1 + mty
                wx2 = ma * x2 + mc * y2 + mtx
                wy2 = mb * x2 + md * y2 + mty
                px1 = (wx1 - fx0) * inv_fw_w
                py1 = h_px - (wy1 - fy0) * inv_fh_h
                px2 = (wx2 - fx0) * inv_fw_w
                py2 = h_px - (wy2 - fy0) * inv_fh_h
                if abs(px2 - px1) <= 2.5 and abs(py2 - py1) >= min_v_px:
                    v_lines.append((0.5 * (px1 + px2), py1 if py1 < py2 else py2, py2 if py2 > py1 else py1))
                elif abs(py2 - py1) <= 2.5 and abs(px2 - px1) >= min_h_px:
                    h_lines.append((0.5 * (py1 + py2), px1 if px1 < px2 else px2, px2 if px2 > px1 else px1))
            elif kind == "CIRCLE":
                r_px = item[4] * scale_s * inv_fw_w
                if 3.0 <= r_px <= 60.0:
                    cx, cy = item[2], item[3]
                    wcx = ma * cx + mc * cy + mtx
                    wcy = mb * cx + md * cy + mty
                    circles.append(((wcx - fx0) * inv_fw_w, h_px - (wcy - fy0) * inv_fh_h, r_px))
            elif kind == "TEXT":
                tx, ty, lbl = item[2], item[3], item[4]
                wtx = ma * tx + mc * ty + mtx
                wty = mb * tx + md * ty + mty
                bubbles.append((lbl, (wtx - fx0) * inv_fw_w, h_px - (wty - fy0) * inv_fh_h, _is_grid_layer(lay_name)))
            elif kind == "INSERT":
                valid_attribs, child_bname, local_mat = item[2], item[3], item[4]
                if valid_attribs:
                    on_grid_lay = _is_grid_layer(lay_name)
                    for lbl, ax, ay in valid_attribs:
                        wax = ma * ax + mc * ay + mtx
                        way = mb * ax + md * ay + mty
                        bubbles.append((lbl, (wax - fx0) * inv_fw_w, h_px - (way - fy0) * inv_fh_h, on_grid_lay))
                if depth < 4 and local_mat is not None:
                    child_items = blk_grid_items.get(child_bname)
                    if child_items:
                        la, lb, lc, ld, ltx, lty = local_mat
                        na = ma * la + mc * lb
                        nb = mb * la + md * lb
                        nc = ma * lc + mc * ld
                        nd = mb * lc + md * ld
                        ntx = ma * ltx + mc * lty + mtx
                        nty = mb * ltx + md * lty + mty
                        sx_c = math.hypot(na, nb)
                        sy_c = math.hypot(nc, nd)
                        s_c = (sx_c + sy_c) * 0.5
                        max_s_c = (sx_c if sx_c >= sy_c else sy_c) if abs(na * nc + nb * nd) <= 1e-9 else math.hypot(sx_c, sy_c)
                        _walk_block(child_items, (na, nb, nc, nd, ntx, nty), s_c, max_s_c, depth + 1, lay_name)

    for ent in scene.get("entities") or []:
        if not isinstance(ent, Mapping):
            continue
        lay_name = str(ent.get("layer") or "0")
        if lay_name in hidden_layers:
            continue
        et = ent.get("type")
        if et == "LINE":
            try:
                x1, y1 = float(ent["x1"]), float(ent["y1"])
                x2, y2 = float(ent["x2"]), float(ent["y2"])
            except (KeyError, TypeError, ValueError):
                continue
            if math.hypot(x2 - x1, y2 - y1) < min_line_span:
                continue
            px1 = (x1 - fx0) * inv_fw_w
            py1 = h_px - (y1 - fy0) * inv_fh_h
            px2 = (x2 - fx0) * inv_fw_w
            py2 = h_px - (y2 - fy0) * inv_fh_h
            if abs(px2 - px1) <= 2.5 and abs(py2 - py1) >= min_v_px:
                v_lines.append((0.5 * (px1 + px2), py1 if py1 < py2 else py2, py2 if py2 > py1 else py1))
            elif abs(py2 - py1) <= 2.5 and abs(px2 - px1) >= min_h_px:
                h_lines.append((0.5 * (py1 + py2), px1 if px1 < px2 else px2, px2 if px2 > px1 else px1))
        elif et == "CIRCLE":
            try:
                r_px = abs(float(ent.get("r") or 0.0)) * inv_fw_w
                if 3.0 <= r_px <= 60.0:
                    cx, cy = float(ent["cx"]), float(ent["cy"])
                    circles.append(((cx - fx0) * inv_fw_w, h_px - (cy - fy0) * inv_fh_h, r_px))
            except (KeyError, TypeError, ValueError):
                continue
        elif et in ("TEXT", "MTEXT"):
            lbl = _norm_grid_label(ent.get("text"))
            if lbl:
                try:
                    tx, ty = float(ent["x"]), float(ent["y"])
                except (KeyError, TypeError, ValueError):
                    continue
                bubbles.append((lbl, (tx - fx0) * inv_fw_w, h_px - (ty - fy0) * inv_fh_h, _is_grid_layer(lay_name)))
        elif et == "INSERT":
            try:
                ix, iy = float(ent.get("x") or 0.0), float(ent.get("y") or 0.0)
            except (TypeError, ValueError):
                ix, iy = 0.0, 0.0
            valid_attribs = _extract_insert_attribs(ent, ix, iy)
            if valid_attribs:
                on_grid_lay = _is_grid_layer(lay_name)
                for lbl, ax, ay in valid_attribs:
                    bubbles.append((lbl, (ax - fx0) * inv_fw_w, h_px - (ay - fy0) * inv_fh_h, on_grid_lay))
            bname = str(ent.get("block") or "")
            child_items = _get_blk_items(bname)
            if child_items:
                blk = blocks.get(bname)
                if isinstance(blk, Mapping):
                    try:
                        c_mat = _insert_local_mat(ent, blk)
                    except (KeyError, TypeError, ValueError, IndexError):
                        continue
                    na, nb, nc, nd = c_mat[0], c_mat[1], c_mat[2], c_mat[3]
                    sx_c = math.hypot(na, nb)
                    sy_c = math.hypot(nc, nd)
                    s_c = (sx_c + sy_c) * 0.5
                    max_s_c = (sx_c if sx_c >= sy_c else sy_c) if abs(na * nc + nb * nd) <= 1e-9 else math.hypot(sx_c, sy_c)
                    _walk_block(child_items, c_mat, s_c, max_s_c, 1, lay_name)

    if not bubbles:
        return []

    out: list[dict[str, Any]] = []
    # Match bubbles inside a circle or on a grid layer to vertical/horizontal grid lines
    tol_px = max(14.0, 0.018 * max(w_px, h_px))
    matched_x: set[str] = set()
    matched_y: set[str] = set()

    if len(circles) > 200:
        max_r = max(c[2] for c in circles)
        cell_size = max(64.0, 2.0 * max_r)
        inv_cell = 1.0 / cell_size
        circle_grid: dict[tuple[int, int], list[tuple[float, float, float]]] = defaultdict(list)
        for cx, cy, r in circles:
            r_hit = r * 1.45
            circle_grid[(math.floor(cx * inv_cell), math.floor(cy * inv_cell))].append((cx, cy, r_hit * r_hit))

        def _in_circle(bx: float, by: float) -> bool:
            gx = math.floor(bx * inv_cell)
            gy = math.floor(by * inv_cell)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    bucket = circle_grid.get((gx + dx, gy + dy))
                    if not bucket:
                        continue
                    for cx, cy, r2 in bucket:
                        ddx = bx - cx
                        ddy = by - cy
                        if ddx * ddx + ddy * ddy <= r2:
                            return True
            return False
    else:
        circle_sq = [(cx, cy, (r * 1.45) ** 2) for cx, cy, r in circles]

        def _in_circle(bx: float, by: float) -> bool:
            for cx, cy, r2 in circle_sq:
                ddx = bx - cx
                ddy = by - cy
                if ddx * ddx + ddy * ddy <= r2:
                    return True
            return False

    for lbl, bx, by, on_grid in bubbles:
        in_c = on_grid or _in_circle(bx, by)
        if not in_c:
            continue
        best_v = min(
            (vl for vl in v_lines if abs(vl[0] - bx) <= tol_px and (by <= vl[1] + tol_px * 2 or by >= vl[2] - tol_px * 2)),
            key=lambda vl: abs(vl[0] - bx),
            default=None,
        )
        if best_v is not None and lbl not in matched_x:
            matched_x.add(lbl)
            out.append({
                "label": lbl,
                "axis": "x",
                "pos_px": round(best_v[0], 3),
                "ext_px": (round(best_v[1], 2), round(best_v[2], 2)),
                "confidence": 0.92,
                "source": "grid_vector",
            })
        best_h = min(
            (hl for hl in h_lines if abs(hl[0] - by) <= tol_px and (bx <= hl[1] + tol_px * 2 or bx >= hl[2] - tol_px * 2)),
            key=lambda hl: abs(hl[0] - by),
            default=None,
        )
        if best_h is not None and lbl not in matched_y:
            matched_y.add(lbl)
            out.append({
                "label": lbl,
                "axis": "y",
                "pos_px": round(best_h[0], 3),
                "ext_px": (round(best_h[1], 2), round(best_h[2], 2)),
                "confidence": 0.92,
                "source": "grid_vector",
            })

    if out:
        return out

    # Fallback: align horizontal/vertical bubble rows on grid layers when grid lines weren't drawn separately
    grid_cands = [(lbl, bx / w_px, by / h_px) for lbl, bx, by, on_grid in bubbles if on_grid]
    if len(grid_cands) >= 2:
        row_groups: list[list[tuple[str, float, float]]] = []
        for item in sorted(grid_cands, key=lambda t: t[2]):
            for grp in row_groups:
                if abs(grp[0][2] - item[2]) <= 0.035:
                    grp.append(item)
                    break
            else:
                row_groups.append([item])
        for grp in row_groups:
            if len({x[0] for x in grp}) >= 2:
                for lbl, nx, _ny in grp:
                    out.append({"label": lbl, "axis": "x", "pos_px": round(nx * w_px, 3), "ext_px": (round(0.1 * h_px, 2), round(0.9 * h_px, 2)), "confidence": 0.85, "source": "grid_vector"})
        col_groups: list[list[tuple[str, float, float]]] = []
        for item in sorted(grid_cands, key=lambda t: t[1]):
            for grp in col_groups:
                if abs(grp[0][1] - item[1]) <= 0.035:
                    grp.append(item)
                    break
            else:
                col_groups.append([item])
        for grp in col_groups:
            if len({x[0] for x in grp}) >= 2:
                for lbl, _nx, ny in grp:
                    out.append({"label": lbl, "axis": "y", "pos_px": round(ny * h_px, 3), "ext_px": (round(0.1 * w_px, 2), round(0.9 * w_px, 2)), "confidence": 0.85, "source": "grid_vector"})
    return out


def _detect_grids_from_cad_meta(cad_meta: Mapping[str, Any] | None, w_px: float, h_px: float) -> list[dict[str, Any]]:
    """Recover structural grid bubble labels from CAD ``.cad_meta.json`` grid layers if vector detection missed them."""
    if not isinstance(cad_meta, Mapping):
        return []
    key_texts = cad_meta.get("key_texts") or []
    cands: list[tuple[str, float, float]] = []
    for kt in key_texts:
        if not isinstance(kt, Mapping):
            continue
        layer = str(kt.get("layer") or "")
        if not _GRID_LAYER_RE.search(layer):
            continue
        lbl = _norm_grid_label(kt.get("text"))
        pos = kt.get("pos")
        if not lbl or not (isinstance(pos, (list, tuple)) and len(pos) >= 2):
            continue
        try:
            nx, ny = float(pos[0]), float(pos[1])
        except (TypeError, ValueError):
            continue
        if 0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0:
            cands.append((lbl, nx, ny))
    if len(cands) < 2:
        return []

    out: list[dict[str, Any]] = []
    # Bubbles in a horizontal row (same ny within 0.035) define vertical "x" grids
    row_groups: list[list[tuple[str, float, float]]] = []
    for item in sorted(cands, key=lambda t: t[2]):
        placed = False
        for grp in row_groups:
            if abs(grp[0][2] - item[2]) <= 0.035:
                grp.append(item)
                placed = True
                break
        if not placed:
            row_groups.append([item])
    for grp in row_groups:
        if len({x[0] for x in grp}) >= 2:
            for lbl, nx, _ny in grp:
                out.append({
                    "label": lbl,
                    "axis": "x",
                    "pos_px": round(nx * w_px, 3),
                    "ext_px": (round(0.1 * h_px, 2), round(0.9 * h_px, 2)),
                    "confidence": 0.85,
                    "source": "grid_vector",
                })

    # Bubbles in a vertical column (same nx within 0.035) define horizontal "y" grids
    col_groups: list[list[tuple[str, float, float]]] = []
    for item in sorted(cands, key=lambda t: t[1]):
        placed = False
        for grp in col_groups:
            if abs(grp[0][1] - item[1]) <= 0.035:
                grp.append(item)
                placed = True
                break
        if not placed:
            col_groups.append([item])
    for grp in col_groups:
        if len({x[0] for x in grp}) >= 2:
            for lbl, _nx, ny in grp:
                out.append({
                    "label": lbl,
                    "axis": "y",
                    "pos_px": round(ny * h_px, 3),
                    "ext_px": (round(0.1 * w_px, 2), round(0.9 * w_px, 2)),
                    "confidence": 0.85,
                    "source": "grid_vector",
                })
    return out


def _detect_grids_from_vision(vision: Mapping[str, Any] | None, w_px: float, h_px: float) -> list[dict[str, Any]]:
    """Convert Vision ``grid_bubbles`` into sheet pixel grid lines."""
    if not isinstance(vision, Mapping):
        return []
    out: list[dict[str, Any]] = []
    for gb in vision.get("grid_bubbles") or []:
        if not isinstance(gb, Mapping):
            continue
        lbl = _norm_grid_label(gb.get("label"))
        if not lbl:
            continue
        ax = str(gb.get("axis") or "").strip().lower()
        try:
            pos_norm = float(gb.get("pos_norm"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(pos_norm) and 0.0 <= pos_norm <= 1.0):
            continue
        if ax in ("v", "x", "col"):
            out.append({
                "label": lbl,
                "axis": "x",
                "pos_px": round(pos_norm * w_px, 3),
                "ext_px": (round(0.1 * h_px, 2), round(0.9 * h_px, 2)),
                "confidence": 0.72,
                "source": "grid_vision",
            })
        elif ax in ("h", "y", "row"):
            out.append({
                "label": lbl,
                "axis": "y",
                "pos_px": round(pos_norm * h_px, 3),
                "ext_px": (round(0.1 * w_px, 2), round(0.9 * w_px, 2)),
                "confidence": 0.72,
                "source": "grid_vision",
            })
    return out


def _dedupe_sheet_grids(raw_grids: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    """Return ``{"x": {label: entry}, "y": {label: entry}}`` keeping highest priority / confidence."""
    res: dict[str, dict[str, dict[str, Any]]] = {"x": {}, "y": {}}
    prio_map = {"grid_vector": 0, "grid_mep": 1, "grid_vision": 2}
    for g in raw_grids:
        ax = str(g.get("axis") or "")
        lbl = str(g.get("label") or "")
        if ax not in ("x", "y") or not lbl:
            continue
        cur = res[ax].get(lbl)
        p_new = prio_map.get(str(g.get("source") or ""), 5)
        p_cur = prio_map.get(str(cur.get("source") or ""), 5) if cur else 9
        if cur is None or p_new < p_cur or (p_new == p_cur and float(g.get("confidence") or 0.0) > float(cur.get("confidence") or 0.0)):
            res[ax][lbl] = dict(g)
    return res


def _solve_axis_origin(
    sheet_axis_grids: Mapping[str, Mapping[str, Any]],
    canon_axis: Mapping[str, float],
    mpp: float,
    *,
    sign: float = 1.0,
) -> tuple[float | None, list[str], float]:
    """Solve robust 1D origin_px from matched grids along one axis.

    Returns ``(origin_px, matched_labels, residual_m)``.
    For ``sign == +1``: ``coord_m = (pos_px - origin_px) * mpp`` => ``origin_px = pos_px - coord_m / mpp``.
    For ``sign == -1``: ``coord_m = -(pos_px - origin_px) * mpp`` => ``origin_px = pos_px + coord_m / mpp``.
    """
    if mpp <= 0.0:
        return None, [], float("inf")
    cands: list[tuple[float, str]] = []
    for lbl, g in sheet_axis_grids.items():
        if lbl in canon_axis:
            ox = float(g["pos_px"]) - sign * (float(canon_axis[lbl]) / mpp)
            cands.append((ox, lbl))
    if not cands:
        return None, [], float("inf")
    med_o = float(median([c[0] for c in cands]))
    tol_px = max(2.0, 0.35 / mpp)
    inliers = [c for c in cands if abs(c[0] - med_o) <= tol_px] or cands
    origin_px = sum(c[0] for c in inliers) / len(inliers)
    residual_m = max(abs(c[0] - origin_px) * mpp for c in inliers) if inliers else 0.0
    matched = sorted([c[1] for c in inliers], key=_grid_label_sort_key)
    return origin_px, matched, residual_m


def _cad_wcs_alignment(
    sh: Mapping[str, Any],
    mpp: float,
    ref_cad_origin_m: tuple[float, float] | None,
) -> dict[str, Any] | None:
    """Compute CAD WCS fallback alignment when ``.cad_meta.json`` or native ``.cad`` carries explicit WCS bounds/origin."""
    cad = sh.get("cad_meta")
    if not isinstance(cad, Mapping) or mpp <= 0.0:
        return None
    if isinstance(cad.get("wcs_origin_px"), (list, tuple)) and len(cad["wcs_origin_px"]) >= 2:
        ox = float(cad["wcs_origin_px"][0])
        oy = float(cad["wcs_origin_px"][1])
        return {"origin_x_px": round(ox, 3), "origin_y_px": round(oy, 3), "rotation_deg": 0.0, "method": "cad_wcs", "confidence": 0.75}
    sc = cad.get("_cad_scene") if isinstance(cad.get("_cad_scene"), Mapping) else None
    if isinstance(sc, Mapping) and isinstance(sc.get("frame"), Mapping):
        try:
            fr = sc["frame"]
            vp = sc.get("viewport") or {}
            units = sc.get("units") or {}
            mcu = float(units.get("meters_per_unit") or 0.0)
            lw = float(vp.get("logical_w") or 0.0)
            lh = float(vp.get("logical_h") or 0.0)
            min_x, min_y, max_x, max_y = float(fr["minX"]), float(fr["minY"]), float(fr["maxX"]), float(fr["maxY"])
            fw, fh = max_x - min_x, max_y - min_y
            if mcu > 0 and lw > 0 and lh > 0 and fw > 1e-6 and fh > 1e-6:
                ref_x_m, ref_y_m = ref_cad_origin_m if ref_cad_origin_m is not None else (0.0, 0.0)
                wcs = sc.get("wcs_origin") or {}
                ref_x_c = ref_x_m / mcu - float(wcs.get("x") or 0.0)
                ref_y_c = ref_y_m / mcu - float(wcs.get("y") or 0.0)
                origin_x_px = (ref_x_c - min_x) / fw * lw
                origin_y_px = (max_y - ref_y_c) / fh * lh
                return {
                    "origin_x_px": round(origin_x_px, 3),
                    "origin_y_px": round(origin_y_px, 3),
                    "rotation_deg": round(float(wcs.get("rotation_deg") or 0.0), 4),
                    "method": "cad_wcs",
                    "confidence": 0.8,
                }
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    bbox = cad.get("cad_bbox") or cad.get("wcs_bbox")
    m_per_cad = cad.get("meters_per_cad_unit")
    pdf_k = cad.get("pdf_k")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4 and m_per_cad and pdf_k:
        try:
            ox_c, oy_c, mx_c, my_c = [float(v) for v in bbox]
            k = float(pdf_k)
            mcu = float(m_per_cad)
            margin_pt = float(cad.get("margin_pt") if cad.get("margin_pt") is not None else 18.0)
            ref_x_m, ref_y_m = ref_cad_origin_m if ref_cad_origin_m is not None else (0.0, 0.0)
            ref_x_c = ref_x_m / mcu
            ref_y_c = ref_y_m / mcu
            origin_x_px = ((ref_x_c - ox_c) * k + margin_pt) * PX_PER_PT
            origin_y_px = ((my_c - ref_y_c) * k + margin_pt) * PX_PER_PT
            return {
                "origin_x_px": round(origin_x_px, 3),
                "origin_y_px": round(origin_y_px, 3),
                "rotation_deg": 0.0,
                "method": "cad_wcs",
                "confidence": 0.75,
            }
        except (TypeError, ValueError, ZeroDivisionError):
            return None
    return None


def align_project_sheets(project_id: str, *, force: bool = False) -> dict[str, Any]:
    """Detect structural grids across plan sheets, build the canonical X/Y grid lattice, and align all sheets.

    Priority per sheet: ``grid_vector`` > ``grid_vision`` > ``cad_wcs`` > ``sheet_origin``.
    Preserves sheets with ``manual_edit=True`` unless ``force=True``.
    """
    import mep_api

    with project_write_lock(project_id):
        cur_bim = _read_bim_unlocked(project_id)

    if not cur_bim.get("levels"):
        extract_project_levels(project_id, force=False)
        with project_write_lock(project_id):
            cur_bim = _read_bim_unlocked(project_id)

    levels = list(cur_bim.get("levels") or [])
    ground_index = max(0, min(int(cur_bim.get("ground_index") or 0), max(0, len(levels) - 1)))
    existing_alignments = dict(cur_bim.get("sheet_alignments") or {})

    # Read MEP calibrations, sheetFloors, and any confirmed gridLines
    mep_calibrations: dict[str, float] = {}
    mep_sheet_floors: dict[str, int] = {}
    mep_grids_by_sheet: dict[str, list[dict[str, Any]]] = defaultdict(list)
    try:
        mep_rec = mep_api._read_model(project_id)
        if mep_rec and isinstance(mep_rec.get("mechx"), Mapping):
            mechx = mep_rec["mechx"]
            for k, v in ((mechx.get("project") or {}).get("calibrations") or {}).items():
                try:
                    fv = float(v)
                    if fv > 0:
                        mep_calibrations[_norm_sheet_id(str(k))] = fv
                except (TypeError, ValueError):
                    pass
            for k, v in (mechx.get("sheetFloors") or {}).items():
                try:
                    mep_sheet_floors[_norm_sheet_id(str(k))] = int(v)
                except (TypeError, ValueError):
                    pass
            for gl in mechx.get("gridLines") or []:
                if not isinstance(gl, Mapping):
                    continue
                sid_g = _norm_sheet_id(str(gl.get("sheetId") or gl.get("sheet_id") or ""))
                lbl = _norm_grid_label(gl.get("label"))
                ax_g = str(gl.get("axis") or "").lower()
                if sid_g and lbl and ax_g in ("col", "row", "x", "y"):
                    mep_grids_by_sheet[sid_g].append({
                        "label": lbl,
                        "axis": "x" if ax_g in ("col", "x") else "y",
                        "pos_px": float(gl.get("pos") or 0.0),
                        "ext_px": None,
                        "confidence": 0.85,
                        "source": "grid_mep",
                    })
    except Exception:  # noqa: BLE001
        pass

    sheets = _collect_project_sheets(project_id)
    plan_sheets = [
        sh for sh in sheets
        if (
            sh["sheet_kind"] == "plan"
            or (sh["sheet_kind"] not in ("cover", "schedule", "section", "elevation", "detail") and sh.get("ann_units_per_px"))
        )
        and not _is_auxiliary_sheet(sh)
    ]

    # Per-sheet scale, floor, and grid detection
    sheet_data: dict[str, dict[str, Any]] = {}
    positive_mpps: list[float] = []
    for sh in plan_sheets:
        sid = sh["sheet_id"]
        mpp, w_px, h_px = _resolve_sheet_scale_and_size(project_id, sh, mep_calibrations)
        if mpp > 0:
            positive_mpps.append(mpp)
        fl_idx = mep_sheet_floors.get(sid)
        if fl_idx is None or fl_idx < 0 or fl_idx >= len(levels):
            vis = sh.get("vision") if isinstance(sh.get("vision"), Mapping) else {}
            fl_idx = _match_level_index(
                levels,
                ground_index,
                floor_name=str(vis.get("floor_name") or ""),
                elevation_m=vis.get("elevation_m"),
                title=sh.get("title") or "",
            )
        fl_name = str(levels[fl_idx]["name"]) if 0 <= fl_idx < len(levels) else "Ground Floor"

        if isinstance(sh.get("pdf_path"), Path) and sh["pdf_path"].suffix.lower() == ".cad":
            sc = (sh.get("cad_meta") or {}).get("_cad_scene") if isinstance(sh.get("cad_meta"), Mapping) else None
            vec_grids = _detect_grids_from_cad_scene(sc, w_px, h_px)
        else:
            vec_grids = _detect_grids_vector_pdf(sh["pdf_path"], sh["page"])
        if not vec_grids:
            vec_grids = _detect_grids_from_cad_meta(sh.get("cad_meta"), w_px, h_px)
        vis_grids = _detect_grids_from_vision(sh.get("vision"), w_px, h_px)
        mep_grids = mep_grids_by_sheet.get(sid) or []
        merged_grids = _dedupe_sheet_grids([*vec_grids, *mep_grids, *vis_grids])

        has_vec = any(g.get("source") in ("grid_vector", "grid_mep") for ax in ("x", "y") for g in merged_grids[ax].values())
        has_vis = any(g.get("source") == "grid_vision" for ax in ("x", "y") for g in merged_grids[ax].values())

        sheet_data[sid] = {
            "sheet": sh,
            "sheet_id": sid,
            "floor_index": fl_idx,
            "floor_name": fl_name,
            "mpp": mpp,
            "w_px": w_px,
            "h_px": h_px,
            "grids": merged_grids,
            "has_vec": has_vec,
            "has_vis": has_vis,
        }

    # Build canonical grid lattice from scaled sheets that have detected grids
    scaled_with_grids = [
        sd for sd in sheet_data.values()
        if sd["mpp"] > 0 and (sd["grids"]["x"] or sd["grids"]["y"])
    ]

    canon_x: dict[str, float] = {}
    canon_y: dict[str, float] = {}
    canon_x_samples: dict[str, list[float]] = defaultdict(list)
    canon_y_samples: dict[str, list[float]] = defaultdict(list)
    ext_x_m: dict[str, list[float]] = defaultdict(list)  # Y bounds for each X grid
    ext_y_m: dict[str, list[float]] = defaultdict(list)  # X bounds for each Y grid
    anchor_x: str | None = None
    anchor_y: str | None = None
    solved_grid_align: dict[str, dict[str, Any]] = {}

    if scaled_with_grids:
        x_counts: Counter[str] = Counter()
        y_counts: Counter[str] = Counter()
        for sd in scaled_with_grids:
            for lbl in sd["grids"]["x"]:
                x_counts[lbl] += 1
            for lbl in sd["grids"]["y"]:
                y_counts[lbl] += 1

        shared_x = [lbl for lbl, cnt in x_counts.items() if cnt >= 2] or list(x_counts.keys())
        shared_y = [lbl for lbl, cnt in y_counts.items() if cnt >= 2] or list(y_counts.keys())

        # Pick anchor_x / anchor_y: first shared label in natural architectural order (e.g. A and 1)
        if shared_x:
            shared_x.sort(key=_grid_label_sort_key)
            anchor_x = shared_x[0]
        if shared_y:
            shared_y.sort(key=_grid_label_sort_key)
            anchor_y = shared_y[0]

        # Pick reference sheet containing both anchors (or most grids + vector preference + ground floor)
        def _ref_score(sd: dict[str, Any]) -> tuple[int, int, int, int, int]:
            has_ax = 0 if (anchor_x and anchor_x in sd["grids"]["x"]) else 1
            has_ay = 0 if (anchor_y and anchor_y in sd["grids"]["y"]) else 1
            vec_prio = 0 if sd["has_vec"] else 1
            total_g = -(len(sd["grids"]["x"]) + len(sd["grids"]["y"]))
            dist_g = abs(int(sd["floor_index"]) - ground_index)
            return (has_ax + has_ay, vec_prio, total_g, dist_g, int(sd["floor_index"]))

        ref_sd = min(scaled_with_grids, key=_ref_score)
        ref_mpp = ref_sd["mpp"]

        # Re-check anchor_x/y if ref_sd only had one axis
        if anchor_x and anchor_x in ref_sd["grids"]["x"]:
            ref_ox = float(ref_sd["grids"]["x"][anchor_x]["pos_px"])
        elif ref_sd["grids"]["x"]:
            anchor_x = sorted(ref_sd["grids"]["x"].keys(), key=_grid_label_sort_key)[0]
            ref_ox = float(ref_sd["grids"]["x"][anchor_x]["pos_px"])
        else:
            ref_ox = 0.0

        if anchor_y and anchor_y in ref_sd["grids"]["y"]:
            ref_oy = float(ref_sd["grids"]["y"][anchor_y]["pos_px"])
        elif ref_sd["grids"]["y"]:
            anchor_y = sorted(ref_sd["grids"]["y"].keys(), key=_grid_label_sort_key)[0]
            ref_oy = float(ref_sd["grids"]["y"][anchor_y]["pos_px"])
        else:
            ref_oy = 0.0

        for lbl, g in ref_sd["grids"]["x"].items():
            cm = (float(g["pos_px"]) - ref_ox) * ref_mpp
            canon_x[lbl] = cm
            canon_x_samples[lbl].append(cm)
        for lbl, g in ref_sd["grids"]["y"].items():
            cm = (float(g["pos_px"]) - ref_oy) * ref_mpp
            canon_y[lbl] = cm
            canon_y_samples[lbl].append(cm)

        ref_matched = [*(f"x:{l}" for l in sorted(ref_sd["grids"]["x"], key=_grid_label_sort_key)),
                       *(f"y:{l}" for l in sorted(ref_sd["grids"]["y"], key=_grid_label_sort_key))]
        ref_method = "grid_vector" if ref_sd["has_vec"] else "grid_vision"
        ref_conf = 0.95 if (ref_method == "grid_vector" and len(ref_sd["grids"]["x"]) >= 1 and len(ref_sd["grids"]["y"]) >= 1) else (0.80 if ref_method == "grid_vision" else 0.65)
        solved_grid_align[ref_sd["sheet_id"]] = {
            "origin_x_px": round(ref_ox, 3),
            "origin_y_px": round(ref_oy, 3),
            "rotation_deg": 0.0,
            "method": ref_method,
            "matched_grids": ref_matched,
            "confidence": ref_conf,
        }

        # Iteratively align remaining grid-bearing sheets & expand canonical lattice
        remaining = [sd for sd in scaled_with_grids if sd["sheet_id"] != ref_sd["sheet_id"]]
        for _pass in range(len(remaining) + 1):
            progressed = False
            next_remaining: list[dict[str, Any]] = []
            for sd in remaining:
                mpp_s = sd["mpp"]
                # Try 0-deg standard orientation first
                ox_px, mx_lbls, res_x = _solve_axis_origin(sd["grids"]["x"], canon_x, mpp_s, sign=1.0)
                oy_px, my_lbls, res_y = _solve_axis_origin(sd["grids"]["y"], canon_y, mpp_s, sign=1.0)
                rot_deg = 0.0

                # Check 90° / -90° swapped grid axes if 0-deg matched nothing
                if not mx_lbls and not my_lbls:
                    # Sheet X labels match canon_y and Sheet Y labels match canon_x
                    # For rot = +90 deg: x_m = -(y_px - oy)*mpp, y_m = (x_px - ox)*mpp
                    s90_y, m90_y, r90_y = _solve_axis_origin(sd["grids"]["x"], canon_y, mpp_s, sign=1.0)
                    s90_x, m90_x, r90_x = _solve_axis_origin(sd["grids"]["y"], canon_x, mpp_s, sign=-1.0)
                    # For rot = -90 deg: x_m = (y_px - oy)*mpp, y_m = -(x_px - ox)*mpp
                    sm90_y, mm90_y, rm90_y = _solve_axis_origin(sd["grids"]["x"], canon_y, mpp_s, sign=-1.0)
                    sm90_x, mm90_x, rm90_x = _solve_axis_origin(sd["grids"]["y"], canon_x, mpp_s, sign=1.0)
                    if (len(m90_x) + len(m90_y)) > 0 and (len(m90_x) + len(m90_y), -(r90_x + r90_y)) >= (len(mm90_x) + len(mm90_y), -(rm90_x + rm90_y)):
                        ox_px, oy_px = s90_y, s90_x
                        mx_lbls, my_lbls = m90_x, m90_y
                        res_x, res_y = r90_x, r90_y
                        rot_deg = 90.0
                    elif (len(mm90_x) + len(mm90_y)) > 0:
                        ox_px, oy_px = sm90_y, sm90_x
                        mx_lbls, my_lbls = mm90_x, mm90_y
                        res_x, res_y = rm90_x, rm90_y
                        rot_deg = -90.0

                if not mx_lbls and not my_lbls:
                    next_remaining.append(sd)
                    continue

                progressed = True
                ox_final = float(ox_px) if ox_px is not None else 0.0
                oy_final = float(oy_px) if oy_px is not None else 0.0

                # Register/refine canonical grid coordinates (standard 0-deg)
                if abs(rot_deg) < 1e-6:
                    if ox_px is not None:
                        for lbl, g in sd["grids"]["x"].items():
                            cm = (float(g["pos_px"]) - ox_final) * mpp_s
                            canon_x_samples[lbl].append(cm)
                            if lbl != anchor_x:
                                canon_x[lbl] = sum(canon_x_samples[lbl]) / len(canon_x_samples[lbl])
                    if oy_px is not None:
                        for lbl, g in sd["grids"]["y"].items():
                            cm = (float(g["pos_px"]) - oy_final) * mpp_s
                            canon_y_samples[lbl].append(cm)
                            if lbl != anchor_y:
                                canon_y[lbl] = sum(canon_y_samples[lbl]) / len(canon_y_samples[lbl])

                method = "grid_vector" if sd["has_vec"] else "grid_vision"
                n_x, n_y = len(mx_lbls), len(my_lbls)
                max_res = max(res_x if n_x else 0.0, res_y if n_y else 0.0)
                if method == "grid_vector":
                    if n_x >= 2 and n_y >= 2 and max_res <= 0.25:
                        conf = 0.95
                    elif n_x >= 1 and n_y >= 1:
                        conf = 0.85
                    else:
                        conf = 0.60
                else:
                    if n_x >= 2 and n_y >= 2:
                        conf = 0.80
                    elif n_x >= 1 and n_y >= 1:
                        conf = 0.70
                    else:
                        conf = 0.50

                solved_grid_align[sd["sheet_id"]] = {
                    "origin_x_px": round(ox_final, 3),
                    "origin_y_px": round(oy_final, 3),
                    "rotation_deg": rot_deg,
                    "method": method,
                    "matched_grids": [*(f"x:{l}" for l in mx_lbls), *(f"y:{l}" for l in my_lbls)],
                    "confidence": conf,
                }
            remaining = next_remaining
            if not progressed:
                break

        # Collect world-meter line extents from all aligned sheets
        for sid, al in solved_grid_align.items():
            sd = sheet_data[sid]
            al_full = {**al, "meters_per_px": sd["mpp"]}
            for lbl, g in sd["grids"]["x"].items():
                ep = g.get("ext_px")
                if ep and len(ep) == 2:
                    _, y0_m = sheet_px_to_world_m(al_full, float(g["pos_px"]), float(ep[0]))
                    _, y1_m = sheet_px_to_world_m(al_full, float(g["pos_px"]), float(ep[1]))
                    ext_x_m[lbl].extend([y0_m, y1_m])
            for lbl, g in sd["grids"]["y"].items():
                ep = g.get("ext_px")
                if ep and len(ep) == 2:
                    x0_m, _ = sheet_px_to_world_m(al_full, float(ep[0]), float(g["pos_px"]))
                    x1_m, _ = sheet_px_to_world_m(al_full, float(ep[1]), float(g["pos_px"]))
                    ext_y_m[lbl].extend([x0_m, x1_m])

    # Assemble canonical grids list [{id, label, axis, coord_m, min_m, max_m}]
    all_x_vals = list(canon_x.values())
    all_y_vals = list(canon_y.values())
    pad_m = 2.0
    default_y_min = (min(all_y_vals) - pad_m) if all_y_vals else -pad_m
    default_y_max = (max(all_y_vals) + pad_m) if all_y_vals else 10.0
    default_x_min = (min(all_x_vals) - pad_m) if all_x_vals else -pad_m
    default_x_max = (max(all_x_vals) + pad_m) if all_x_vals else 10.0

    grids_out: list[dict[str, Any]] = []
    for lbl, cm in sorted(canon_x.items(), key=lambda kv: (kv[1], _grid_label_sort_key(kv[0]))):
        ys = ext_x_m.get(lbl) or []
        mn = min(default_y_min, min(ys)) if ys else default_y_min
        mx = max(default_y_max, max(ys)) if ys else default_y_max
        if mx - mn < 1.0:
            mn, mx = min(mn, -pad_m), max(mx, pad_m)
        slug = re.sub(r"[^A-Za-z0-9]+", "_", lbl).strip("_") or "g"
        grids_out.append({
            "id": f"grid_x_{slug}",
            "label": lbl,
            "axis": "x",
            "coord_m": round(float(cm), 4),
            "min_m": round(float(mn), 4),
            "max_m": round(float(mx), 4),
        })
    for lbl, cm in sorted(canon_y.items(), key=lambda kv: (kv[1], _grid_label_sort_key(kv[0]))):
        xs = ext_y_m.get(lbl) or []
        mn = min(default_x_min, min(xs)) if xs else default_x_min
        mx = max(default_x_max, max(xs)) if xs else default_x_max
        if mx - mn < 1.0:
            mn, mx = min(mn, -pad_m), max(mx, pad_m)
        slug = re.sub(r"[^A-Za-z0-9]+", "_", lbl).strip("_") or "g"
        grids_out.append({
            "id": f"grid_y_{slug}",
            "label": lbl,
            "axis": "y",
            "coord_m": round(float(cm), 4),
            "min_m": round(float(mn), 4),
            "max_m": round(float(mx), 4),
        })

    # Reference CAD WCS origin if any sheet carries cad_bbox or native _cad_scene
    ref_cad_origin_m: tuple[float, float] | None = None
    for sd in sheet_data.values():
        cad = sd["sheet"].get("cad_meta")
        if isinstance(cad, Mapping) and isinstance(cad.get("cad_bbox"), (list, tuple)) and len(cad["cad_bbox"]) == 4 and cad.get("meters_per_cad_unit"):
            mcu = float(cad["meters_per_cad_unit"])
            ref_cad_origin_m = (float(cad["cad_bbox"][0]) * mcu, float(cad["cad_bbox"][3]) * mcu)
            break
        sc = cad.get("_cad_scene") if isinstance(cad, Mapping) else None
        if isinstance(sc, Mapping) and isinstance(sc.get("frame"), Mapping):
            mcu = float((sc.get("units") or {}).get("meters_per_unit") or 0.0)
            fr = sc["frame"]
            if mcu > 0:
                ref_cad_origin_m = (float(fr["minX"]) * mcu, float(fr["maxY"]) * mcu)
                break

    # Build final sheet_alignments preserving manual_edit=True sheets unless force=True or file removed/superseded
    active_sids = {str(sh.get("sheet_id") or "") for sh in sheets}
    final_alignments: dict[str, dict[str, Any]] = {}
    if not force:
        for sid, old_al in existing_alignments.items():
            if sid in active_sids and isinstance(old_al, Mapping) and old_al.get("manual_edit"):
                final_alignments[sid] = dict(old_al)

    fallback_mpp = round(float(median(positive_mpps)), 8) if positive_mpps else 0.0
    for sid, sd in sheet_data.items():
        if not force and sid in final_alignments and final_alignments[sid].get("manual_edit"):
            continue
        mpp_s = sd["mpp"] if sd["mpp"] > 0 else fallback_mpp
        if sid in solved_grid_align:
            sol = solved_grid_align[sid]
            final_alignments[sid] = {
                "sheet_id": sid,
                "floor_index": int(sd["floor_index"]),
                "floor_name": sd["floor_name"],
                "origin_x_px": float(sol["origin_x_px"]),
                "origin_y_px": float(sol["origin_y_px"]),
                "meters_per_px": round(float(mpp_s), 8),
                "rotation_deg": round(float(sol["rotation_deg"]), 4),
                "method": str(sol["method"]),
                "matched_grids": list(sol["matched_grids"]),
                "confidence": round(float(sol["confidence"]), 3),
                "manual_edit": False,
            }
            continue

        cad_al = _cad_wcs_alignment(sd["sheet"], mpp_s, ref_cad_origin_m)
        if cad_al is not None:
            final_alignments[sid] = {
                "sheet_id": sid,
                "floor_index": int(sd["floor_index"]),
                "floor_name": sd["floor_name"],
                "origin_x_px": float(cad_al["origin_x_px"]),
                "origin_y_px": float(cad_al["origin_y_px"]),
                "meters_per_px": round(float(mpp_s), 8),
                "rotation_deg": round(float(cad_al["rotation_deg"]), 4),
                "method": "cad_wcs",
                "matched_grids": [],
                "confidence": float(cad_al["confidence"]),
                "manual_edit": False,
            }
            continue

        final_alignments[sid] = {
            "sheet_id": sid,
            "floor_index": int(sd["floor_index"]),
            "floor_name": sd["floor_name"],
            "origin_x_px": 0.0,
            "origin_y_px": 0.0,
            "meters_per_px": round(float(mpp_s), 8),
            "rotation_deg": 0.0,
            "method": "sheet_origin",
            "matched_grids": [],
            "confidence": 0.25 if mpp_s > 0 else 0.1,
            "manual_edit": False,
        }

    with project_write_lock(project_id):
        bim = _read_bim_unlocked(project_id)
        bim["grids"] = grids_out
        bim["sheet_alignments"] = final_alignments
        saved_bim = _write_bim_locked(project_id, bim)

    return {
        "project_id": project_id,
        "rev": int(saved_bim["rev"]),
        "anchor": {"x": anchor_x, "y": anchor_y},
        "grids": grids_out,
        "sheet_alignments": final_alignments,
    }


# ── Public API: Manual Alignment Override / 2-Point Nudge ────────────────────

def _normalize_deg(deg: float) -> float:
    d = (float(deg) + 180.0) % 360.0 - 180.0
    return 180.0 if abs(d + 180.0) < 1e-9 else round(d, 4)


def set_sheet_manual_alignment(
    project_id: str,
    sheet_id: str,
    *,
    origin_x_px: float | None = None,
    origin_y_px: float | None = None,
    dx_m: float | None = None,
    dy_m: float | None = None,
    p1_px: Sequence[float] | None = None,
    p2_px: Sequence[float] | None = None,
    target1_m: Sequence[float] | None = None,
    target2_m: Sequence[float] | None = None,
    rotation_deg: float | None = None,
    floor_index: int | None = None,
) -> dict[str, Any]:
    """Manually align or nudge a sheet via explicit origin, world-meter offset, or 1-/2-point pinning.

    Marks ``manual_edit=True`` so subsequent auto-alignments preserve this sheet unless ``force=True``.
    """
    sid = _norm_sheet_id(sheet_id)
    if not sid:
        raise ValueError("sheet_id is required")

    with project_write_lock(project_id):
        bim = _read_bim_unlocked(project_id)
        levels = list(bim.get("levels") or [])
        ground_index = max(0, min(int(bim.get("ground_index") or 0), max(0, len(levels) - 1)))
        alignments = dict(bim.get("sheet_alignments") or {})
        cur = dict(alignments.get(sid) or {})

        # Resolve meters_per_px if missing on a newly aligned sheet
        mpp = _alignment_mpp(cur)
        if mpp <= 0.0:
            try:
                import mep_api
                mep_rec = mep_api._read_model(project_id)
                if mep_rec and isinstance(mep_rec.get("mechx"), Mapping):
                    mep_cals = ((mep_rec["mechx"].get("project") or {}).get("calibrations") or {})
                    mpp = float(mep_cals.get(sid) or mep_cals.get(f"{sid}#1") or 0.0)
                if mpp <= 0.0:
                    ann = mep_api._annotations(project_id)
                    cals = mep_api.takeoff_calibrations(ann)
                    mpp = float(cals.get(sid) or cals.get(f"{sid}#1") or 0.0)
            except Exception:  # noqa: BLE001
                mpp = 0.0

        cur_ox = float(cur.get("origin_x_px") or 0.0)
        cur_oy = float(cur.get("origin_y_px") or 0.0)
        cur_rot = float(cur.get("rotation_deg") or 0.0)
        cur_fl = int(cur.get("floor_index") if cur.get("floor_index") is not None else ground_index)
        cur_fl_name = str(cur.get("floor_name") or (levels[cur_fl]["name"] if 0 <= cur_fl < len(levels) else "Ground Floor"))

        # 1. Two-point or single-point alignment
        if p1_px is not None:
            if len(p1_px) < 2:
                raise ValueError("p1_px must have at least 2 coordinates [x_px, y_px]")
            x1_px, y1_px = float(p1_px[0]), float(p1_px[1])
            if p2_px is not None:
                if len(p2_px) < 2:
                    raise ValueError("p2_px must have at least 2 coordinates [x_px, y_px]")
                x2_px, y2_px = float(p2_px[0]), float(p2_px[1])
                dp_x, dp_y = x2_px - x1_px, y2_px - y1_px
                len_px = math.hypot(dp_x, dp_y)
                if len_px < 1e-6:
                    raise ValueError("p1_px and p2_px must be distinct points")
                if target1_m is not None and target2_m is not None:
                    if len(target1_m) < 2 or len(target2_m) < 2:
                        raise ValueError("target1_m and target2_m must have at least 2 coordinates [x_m, y_m]")
                    t1x, t1y = float(target1_m[0]), float(target1_m[1])
                    t2x, t2y = float(target2_m[0]), float(target2_m[1])
                    dt_x, dt_y = t2x - t1x, t2y - t1y
                    len_m = math.hypot(dt_x, dt_y)
                    if len_m < 1e-6:
                        raise ValueError("target1_m and target2_m must be distinct points")
                    mpp = len_m / len_px
                    angle_px = math.atan2(dp_y, dp_x)
                    angle_m = math.atan2(dt_y, dt_x)
                    theta = math.radians(rotation_deg) if rotation_deg is not None else (angle_m - angle_px)
                    cur_rot = _normalize_deg(math.degrees(theta))
                    c, s = math.cos(theta), math.sin(theta)
                    # O = P1 - R(-theta) * (T1 / mpp)
                    shift_x = (t1x * c + t1y * s) / mpp
                    shift_y = (-t1x * s + t1y * c) / mpp
                    cur_ox = x1_px - shift_x
                    cur_oy = y1_px - shift_y
                else:
                    # 2-point origin (p1 -> target1 or (0,0)) + X-axis direction (p1 -> p2)
                    t1x, t1y = (float(target1_m[0]), float(target1_m[1])) if target1_m is not None else (0.0, 0.0)
                    theta = math.radians(rotation_deg) if rotation_deg is not None else -math.atan2(dp_y, dp_x)
                    cur_rot = _normalize_deg(math.degrees(theta))
                    if mpp > 0.0:
                        c, s = math.cos(theta), math.sin(theta)
                        cur_ox = x1_px - (t1x * c + t1y * s) / mpp
                        cur_oy = y1_px - (-t1x * s + t1y * c) / mpp
                    else:
                        cur_ox, cur_oy = x1_px, y1_px
            else:
                # 1-point pin: map p1_px -> target1_m (default (0, 0))
                t1x, t1y = (float(target1_m[0]), float(target1_m[1])) if target1_m is not None else (0.0, 0.0)
                if rotation_deg is not None:
                    cur_rot = _normalize_deg(rotation_deg)
                if mpp > 0.0:
                    theta = math.radians(cur_rot)
                    c, s = math.cos(theta), math.sin(theta)
                    cur_ox = x1_px - (t1x * c + t1y * s) / mpp
                    cur_oy = y1_px - (-t1x * s + t1y * c) / mpp
                else:
                    cur_ox, cur_oy = x1_px, y1_px
        else:
            if rotation_deg is not None:
                cur_rot = _normalize_deg(rotation_deg)
            if origin_x_px is not None:
                cur_ox = float(origin_x_px)
            if origin_y_px is not None:
                cur_oy = float(origin_y_px)

        # 2. World-meter nudge (dx_m, dy_m): shifts every point's world coordinate by (+dx_m, +dy_m)
        if dx_m is not None or dy_m is not None:
            if mpp <= 0.0:
                raise ValueError("cannot apply dx_m/dy_m nudge without a positive meters_per_px scale")
            nx_m = float(dx_m or 0.0)
            ny_m = float(dy_m or 0.0)
            theta = math.radians(cur_rot)
            c, s = math.cos(theta), math.sin(theta)
            cur_ox -= (nx_m * c + ny_m * s) / mpp
            cur_oy -= (-nx_m * s + ny_m * c) / mpp

        # 3. Optional floor_index override
        if floor_index is not None:
            if levels:
                cur_fl = max(0, min(int(floor_index), len(levels) - 1))
                cur_fl_name = str(levels[cur_fl]["name"])
            else:
                cur_fl = max(0, int(floor_index))
                cur_fl_name = f"Level {cur_fl + 1}"

        updated_entry: dict[str, Any] = {
            "sheet_id": sid,
            "floor_index": cur_fl,
            "floor_name": cur_fl_name,
            "origin_x_px": round(cur_ox, 4),
            "origin_y_px": round(cur_oy, 4),
            "meters_per_px": round(mpp, 8),
            "rotation_deg": round(cur_rot, 4),
            "method": "manual",
            "matched_grids": list(cur.get("matched_grids") or []),
            "confidence": 1.0,
            "manual_edit": True,
        }
        alignments[sid] = updated_entry
        bim["sheet_alignments"] = alignments
        saved_bim = _write_bim_locked(project_id, bim)

    # Sync floor override into mep_model.json and annotations.json if floor_index was changed
    if floor_index is not None and levels:
        try:
            _sync_mep_model_levels(project_id, levels, ground_index, {sid: cur_fl}, force=True)
        except Exception:  # noqa: BLE001
            log.debug("bim_levels: MEP sheetFloor sync skipped on manual align for %s", project_id, exc_info=True)
        try:
            _sync_annotations_sheet_levels(project_id, {sid: cur_fl_name}, force=True)
        except Exception:  # noqa: BLE001
            log.debug("bim_levels: annotations sheet_levels sync skipped on manual align for %s", project_id, exc_info=True)

    return {
        "project_id": project_id,
        "sheet_id": sid,
        "rev": int(saved_bim["rev"]),
        "alignment": updated_entry,
        "sheet_alignments": alignments,
        "grids": list(saved_bim.get("grids") or []),
    }


# ── Post-index automation hook ───────────────────────────────────────────────

def apply_after_index(project_id: str) -> dict[str, Any]:
    """Safe, non-throwing post-index runner that detects levels and aligns plan sheets."""
    try:
        import plan_indexer_client
        sample_id = getattr(plan_indexer_client, "SAMPLE_PROJECT_ID", None)
    except Exception:  # noqa: BLE001
        sample_id = None

    if not project_id or (sample_id and project_id == sample_id):
        return {"project_id": project_id or "", "skipped": True, "levels": None, "alignment": None}

    levels_res: dict[str, Any] | None = None
    align_res: dict[str, Any] | None = None
    try:
        levels_res = extract_project_levels(project_id, force=False)
    except Exception:  # noqa: BLE001
        log.warning("bim_levels: extract_project_levels failed after index for %s", project_id, exc_info=True)
    try:
        align_res = align_project_sheets(project_id, force=False)
    except Exception:  # noqa: BLE001
        log.warning("bim_levels: align_project_sheets failed after index for %s", project_id, exc_info=True)
    return {
        "project_id": project_id,
        "skipped": False,
        "levels": levels_res,
        "alignment": align_res,
    }
