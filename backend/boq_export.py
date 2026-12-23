"""Standardized Contractor Bill of Quantities (BOQ / RAB) Excel (.xlsx) exporter.

Produces a multi-tab, print-ready workbook with:
  1. ``SUMMARY`` — Executive recapitulation tab with 2 editable Gross Margin input
     cells (``$C$8`` Material Margin %, ``$C$9`` Labor Margin %), live cross-sheet links
     to every populated discipline tab, VAT input cell, and GRAND TOTAL.
  2. One worksheet per non-empty project discipline in standard engineering order:
       01_STRUCTURAL, 02_ARCHITECTURAL, 03_PLUMBING, 04_FIRE_PROTECTION, 05_HVAC,
       06_ELECTRICAL (LV + MV + HV), 07_ELECTRONICS (Networking, Sound, Fire Alarm,
       Automation, CCTV, BAS), 08_SITE_CIVIL, 09_GENERAL.
     Each discipline tab is sectioned vertically by Area (A., B., C., ...) with rolled-up
     items, Material + Install rate split, live Excel formulas reactive to the two SUMMARY
     margin cells, and collapsed Base Material Cost / Base Labor Cost input columns at the
     end (``K:L``), excluded from ``print_area`` (``A1:J<end>``).
  3. Optional ``Measurement_Audit`` tab (when ``include_audit=True``) tracing every
     underlying canvas shape and solved MEP item back to its sheet, room, and area.
"""
from __future__ import annotations

import io
import logging
import math
import re
import xml.etree.ElementTree as ET
import zipfile

log = logging.getLogger("spline.boq_export")
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping

from fastapi import HTTPException

import bid_freeze
import costbook
import csv_export
import display_format
import export_units
import main as _main
import pricing as pricing_mod
import settings as app_settings
import store
import trade_catalog
from modules.estimator_guide import pipeline
from project_lock import project_write_lock

# ── Standard ordered disciplines ──────────────────────────────────────────────

DISCIPLINES: tuple[tuple[str, str, str], ...] = (
    ("structural", "01_STRUCTURAL", "Structural Works"),
    ("architectural", "02_ARCHITECTURAL", "Architectural Works"),
    ("plumbing", "03_PLUMBING", "Plumbing Works"),
    ("fire_protection", "04_FIRE_PROTECTION", "Fire Protection Works"),
    ("hvac", "05_HVAC", "HVAC Works"),
    ("electrical", "06_ELECTRICAL", "Electrical Works (LV / MV / HV)"),
    ("electronics", "07_ELECTRONICS", "Electronics & ELV Works"),
    ("site_civil", "08_SITE_CIVIL", "Site & Civil Works"),
    ("general", "09_GENERAL", "General & Preliminaries"),
)

_DISC_MAP: dict[str, tuple[str, str]] = {k: (tab, title) for k, tab, title in DISCIPLINES}
_DISC_ORDER: dict[str, int] = {k: i for i, (k, _tab, _title) in enumerate(DISCIPLINES)}

# Canonical trade IDs mapped directly to BOQ disciplines.
_TRADE_TO_DISC: dict[str, str] = {
    "concrete": "structural",
    "structural steel": "structural",
    "masonry": "structural",
    "carpentry": "structural",
    "flooring": "architectural",
    "drywall": "architectural",
    "paint": "architectural",
    "acoustical ceiling": "architectural",
    "wall covering": "architectural",
    "doors": "architectural",
    "windows": "architectural",
    "doors and windows": "architectural",
    "casework": "architectural",
    "wood base": "architectural",
    "roofing": "architectural",
    "waterproofing": "architectural",
    "insulation": "architectural",
    "glazing": "architectural",
    "siding": "architectural",
    "specialties": "architectural",
    "floor_ceramic": "architectural",
    "floor_stone": "architectural",
    "floor_wood_vinyl": "architectural",
    "floor_epoxy": "architectural",
    "wall_ceramic": "architectural",
    "wall_paint": "architectural",
    "wall_panel": "architectural",
    "ceiling": "architectural",
    "skirting": "architectural",
    "detail_finishes": "architectural",
    "plumbing": "plumbing",
    "fire sprinkler": "fire_protection",
    "mechanical": "hvac",
    "electrical": "electrical",
    "low voltage": "electronics",
    "fire alarm": "electronics",
    "sitework": "site_civil",
    "landscaping": "site_civil",
    "general": "general",
}

_ELECTRONICS_TRADE_WORDS = (
    "electronics", "elv", "low voltage", "fire alarm", "networking", "network",
    "lan", "fiber", "wifi", "sound system", "public address", "pa", "av",
    "audio visual", "automation", "cctv", "access control", "security",
    "bas", "bms", "building automation", "telecom", "telecommunications",
    "structured cabling", "data", "intercom", "matv", "nurse call", "arus lemah",
)
_ELECTRICAL_TRADE_WORDS = (
    "electrical", "electric", "medium voltage", "high voltage", "mv", "hv",
    "mv/hv", "switchgear", "transformer", "transformers", "genset", "generator",
    "power", "lighting", "earthing", "grounding", "lightning", "arus kuat",
)
_FIRE_TRADE_WORDS = ("fire sprinkler", "fire protection", "sprinkler", "hydrant", "fire suppression")
_PLUMBING_TRADE_WORDS = ("plumbing", "sanitary", "water", "drainage", "sewer", "plambing")
_HVAC_TRADE_WORDS = ("mechanical", "hvac", "ductwork", "ventilation", "chilled water", "air conditioning", "ac", "exhaust")
_STRUCTURAL_TRADE_WORDS = ("structural", "struktur", "concrete", "rebar", "masonry", "steel", "carpentry", "foundation", "pondasi")
_ARCH_TRADE_WORDS = (
    "architectural", "arsitektur", "flooring", "drywall", "gypsum", "paint",
    "ceiling", "wall covering", "door", "window", "casework", "millwork",
    "roofing", "waterproofing", "insulation", "glazing", "siding", "specialties", "finishes",
    "detail finishes", "floor ceramic", "floor stone", "floor wood vinyl", "floor epoxy",
    "wall ceramic", "wall paint", "wall panel", "skirting", "plint", "keramik", "wpc", "fluted", "hpl",
)
_SITE_TRADE_WORDS = ("sitework", "site", "civil", "landscaping", "earthwork", "paving", "grading", "utilities")

_ELECTRONICS_KW = (
    "fire alarm", "smoke detector", "heat detector", "facp", "mcfa", "manual call point", "alarm bell", "strobe",
    "cctv", "ip camera", "ptz camera", "nvr", "dvr", "surveillance",
    "access control", "card reader", "maglock", "door controller",
    "networking", "data outlet", "rj45", "cat6", "cat6a", "cat5e", "cat 6", "cat 6a", "cat 5e",
    "fiber optic", "patch panel", "network switch",
    "server rack", "rack server", "wifi", "access point", "structured cabling",
    "sound system", "speaker", "ceiling speaker", "horn speaker", "amplifier", "public address", "pa system", "av ",
    "bas", "bms", "ddc", "building automation", "automation", "plc", "intercom", "matv", "iptv", "nurse call", "elv",
)
_ELECTRICAL_KW = (
    "medium voltage", "high voltage", "20kv", "20 kv", "11kv", "11 kv", "33kv", "33 kv", "150kv", "150 kv",
    "mv cable", "hv cable", "cubicle", "rmu", "ring main unit", "transformer", "trafo", "switchgear",
    "genset", "generator", "ats", "amf", "lvmdp", "mdp", "sdp", "panelboard", "switchboard", "distribution board",
    "breaker", "mcb", "mccb", "acb", "vcb", "sf6", "rcd", "rcbo", "busbar", "busduct",
    "nyy", "nym", "nyfgby", "n2xsy", "xlpe", "frc", "cable tray", "cable ladder", "conduit",
    "lighting", "luminaire", "downlight", "led", "floodlight", "socket", "receptacle", "switch",
    "earthing", "grounding", "lightning", "surge arrester", "spd",
)
_FIRE_KW = (
    "sprinkler", "hydrant", "standpipe", "fire pump", "jockey pump", "siamese", "pillar hydrant",
    "hydrant box", "hose reel", "fm200", "fm-200", "novec", "fire extinguisher", "apar", "flow switch", "alarm valve",
)
_PLUMBING_KW = (
    "water closet", "toilet", "wc", "urinal", "lavatory", "washbasin", "basin", "sink", "shower", "bidet",
    "floor drain", "roof drain", "cleanout", "grease trap", "septic", "stp", "ppr", "pvc", "hdpe",
    "cold water", "hot water", "potable water", "drainage", "sanitary", "sewage", "rainwater", "storm drain",
    "booster pump", "transfer pump", "submersible pump", "water tank", "ground tank", "roof tank", "water heater",
    "gate valve", "check valve", "ball valve", "prv", "water meter",
)
_HVAC_KW = (
    "ahu", "fcu", "vrf", "vrv", "chiller", "cooling tower", "diffuser", "grille", "louver", "damper",
    "duct", "ductwork", "rectangular duct", "round duct", "exhaust fan", "fresh air", "pressurization fan",
    "split ac", "cassette ac", "ducted split", "refrigerant pipe", "duct sealant", "insulation duct",
)
_STRUCTURAL_KW = (
    "concrete", "beton", "rebar", "reinforcing", "reinforcement", "tulangan", "besi beton", "wiremesh", "formwork", "bekisting",
    "pile", "bored pile", "spun pile", "footing", "pile cap", "pondasi", "tie beam", "sloof",
    "column", "kolom", "beam", "balok", "slab", "plat lantai", "shear wall",
    "structural steel", "h beam", "wf beam", "i beam", "base plate", "anchor bolt", "masonry", "cmu", "brick", "bata",
)
_ARCH_PRIORITY_KW = (
    "plafon pvc", "pvc ceiling", "pvc panel", "pvc wall", "pvc wall panel",
    "pvc skirting", "pvc plint", "pvc tile", "pvc flooring", "vinyl pvc",
    "wall ceramic", "wall tile", "keramik", "homogeneous tile", "porcelain",
    "porcelain tile", "porcelain slab", "marble slab", "granite slab", "marmer",
    "batu alam", "natural stone", "terrazzo", "plafon", "cat dinding", "cat tembok", "cat plafon",
    "wall panel", "wpc", "fluted", "fluted panel", "hpl", "plint", "skirting", "meja wastafel",
)
_ARCH_KW = (
    "tile", "keramik", "homogeneous tile", "ht", "porcelain", "porcelain tile",
    "granit", "homogeneous", "marble", "marmer", "batu alam", "natural stone", "andesit",
    "vinyl", "lvt", "vct", "parquet", "parket", "laminate", "spc", "carpet", "terrazzo", "epoxy",
    "gypsum", "drywall", "partition", "partisi", "ceiling", "plafon", "plafon pvc", "pvc ceiling",
    "acoustical", "acoustic", "acoustic panel", "paint", "cat", "cat dinding", "cat tembok", "cat plafon",
    "wall panel", "wpc", "fluted", "fluted panel", "hpl", "plint", "skirting",
    "pvc wall panel", "pvc skirting", "pvc plint",
    "door", "pintu", "window", "jendela", "curtain wall", "glazing", "aluminum frame", "kusen",
    "roof", "atap", "waterproofing", "membrane", "insulation", "rockwool", "glasswool", "casework", "millwork", "vanity cabinet", "kitchen cabinet",
)
_SITE_KW = (
    "earthwork", "excavation", "galian", "backfill", "urugan", "compaction", "asphalt", "aspal",
    "paving", "paving block", "curb", "kanstin", "landscape", "taman", "planting", "irrigation", "fence", "pagar",
)


def _norm(text: Any) -> str:
    return " ".join(re.sub(r"[&/_-]+", " ", str(text or "").lower()).split())


def _compile_kw(words: tuple[str, ...]) -> re.Pattern[str]:
    ordered = sorted({_norm(w) for w in words if _norm(w)}, key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(w) for w in ordered) + r")(?![a-z0-9])")


_ELECTRONICS_TRADE_RX = _compile_kw(_ELECTRONICS_TRADE_WORDS)
_ELECTRICAL_TRADE_RX = _compile_kw(_ELECTRICAL_TRADE_WORDS)
_FIRE_TRADE_RX = _compile_kw(_FIRE_TRADE_WORDS)
_PLUMBING_TRADE_RX = _compile_kw(_PLUMBING_TRADE_WORDS)
_HVAC_TRADE_RX = _compile_kw(_HVAC_TRADE_WORDS)
_STRUCTURAL_TRADE_RX = _compile_kw(_STRUCTURAL_TRADE_WORDS)
_ARCH_TRADE_RX = _compile_kw(_ARCH_TRADE_WORDS)
_SITE_TRADE_RX = _compile_kw(_SITE_TRADE_WORDS)

_ELECTRONICS_KW_RX = _compile_kw(_ELECTRONICS_KW)
_ELECTRICAL_KW_RX = _compile_kw(tuple(w for w in _ELECTRICAL_KW if w != "switch") + ("light switch", "transfer switch", "disconnect switch"))
_FIRE_KW_RX = _compile_kw(_FIRE_KW)
_PLUMBING_KW_RX = _compile_kw(_PLUMBING_KW)
_HVAC_KW_RX = _compile_kw(_HVAC_KW)
_STRUCTURAL_KW_RX = _compile_kw(_STRUCTURAL_KW)
_ARCH_PRIORITY_KW_RX = _compile_kw(_ARCH_PRIORITY_KW)
_ARCH_KW_RX = _compile_kw(_ARCH_KW)
_SITE_KW_RX = _compile_kw(_SITE_KW)


def _sheet_prefix(sheet_no: str) -> str:
    m = re.match(r"^\s*([A-Za-z]{1,4})", str(sheet_no or "").strip())
    return m.group(1).upper() if m else ""


def _csi_discipline(csi_code: str) -> str | None:
    digits = re.sub(r"\D+", "", str(csi_code or ""))
    if len(digits) < 2:
        return None
    div = digits[:2]
    if div == "21":
        return "fire_protection"
    if div == "22":
        return "plumbing"
    if div == "23":
        return "hvac"
    if div in ("25", "27", "28"):
        return "electronics"
    if div == "26":
        return "electrical"
    if digits.startswith("337"):  # Division 33 Electrical Utilities (MV/HV substations & distribution)
        return "electrical"
    if div in ("03", "04", "05"):
        return "structural"
    if digits.startswith("061"):
        return "structural"
    if div in ("06", "07", "08", "09", "10", "11", "12"):
        return "architectural"
    if div in ("31", "32", "33"):
        return "site_civil"
    if div in ("01", "02"):
        return "general"
    return None


def classify_discipline(
    *,
    trade: str = "",
    csi_code: str = "",
    tag: str = "",
    description: str = "",
    sheet_no: str = "",
) -> str:
    """Classify any takeoff/estimate/MEP row into one of the 9 standard BOQ disciplines."""
    # 1. Explicit CSI MasterFormat code
    from_csi = _csi_discipline(csi_code)
    if from_csi:
        return from_csi

    # 2. Trade catalog / whole-word trade tokens (canonical trade matches first; specific electronics before electrical)
    tnorm = _norm(trade)
    if tnorm and tnorm != "general":
        known = trade_catalog.find(trade)
        if known is not None and known.id in _TRADE_TO_DISC:
            return _TRADE_TO_DISC[known.id]
        if tnorm in _TRADE_TO_DISC:
            return _TRADE_TO_DISC[tnorm]
        if _ELECTRONICS_TRADE_RX.search(tnorm):
            return "electronics"
        if _ELECTRICAL_TRADE_RX.search(tnorm):
            return "electrical"
        if _FIRE_TRADE_RX.search(tnorm):
            return "fire_protection"
        if _PLUMBING_TRADE_RX.search(tnorm):
            return "plumbing"
        if _HVAC_TRADE_RX.search(tnorm):
            return "hvac"
        if _STRUCTURAL_TRADE_RX.search(tnorm):
            return "structural"
        if _ARCH_TRADE_RX.search(tnorm):
            return "architectural"
        if _SITE_TRADE_RX.search(tnorm):
            return "site_civil"

    # 3. Description, spec/tag, and sheet prefix heuristics (whole-word matching)
    blob = _norm(f"{tag} {description}")
    pfx = _sheet_prefix(sheet_no)

    if _ELECTRONICS_KW_RX.search(blob) or pfx in ("ELV", "FA", "IT", "DATA", "SEC", "AV", "BAS", "BMS"):
        return "electronics"
    if _ELECTRICAL_KW_RX.search(blob) or pfx in ("E", "EL", "EP", "EE", "MV", "HV"):
        return "electrical"
    if _FIRE_KW_RX.search(blob) or pfx in ("FP", "FS", "FF"):
        return "fire_protection"
    if _ARCH_PRIORITY_KW_RX.search(blob):
        return "architectural"
    if _PLUMBING_KW_RX.search(blob) or pfx in ("P", "PL", "PD"):
        return "plumbing"
    if _HVAC_KW_RX.search(blob) or pfx in ("M", "MC", "MH", "AC", "HV"):
        return "hvac"
    if _STRUCTURAL_KW_RX.search(blob) or pfx in ("S", "ST", "STR"):
        return "structural"
    if _ARCH_KW_RX.search(blob) or pfx in ("A", "AR", "ID", "AF"):
        return "architectural"
    if _SITE_KW_RX.search(blob) or pfx in ("C", "CV", "L", "LD", "SP"):
        return "site_civil"
    return "general"


# ── Area extraction & natural building ordering ───────────────────────────────

_FLOOR_PATTERNS: tuple[tuple[re.Pattern[str], Any], ...] = (
    (re.compile(r"\b(?:SEMI[-\s]*BASEMENT|LOWER\s+BASEMENT)\b", re.I), lambda m: "Semi Basement"),
    (re.compile(r"\b(?:SUB[-\s]*BASEMENT|BASEMENT)\s*[-#]?\s*(\d+)\b", re.I), lambda m: f"Basement {m.group(1)}"),
    (re.compile(r"\bBASEMENT\b", re.I), lambda m: "Basement"),
    (re.compile(r"\bB(\d)\b", re.I), lambda m: f"Basement {m.group(1)}"),
    (re.compile(r"\b(?:GROUND\s+FLOOR|LANTAI\s+DASAR|LT\.?\s*DASAR|GF)\b", re.I), lambda m: "Ground Floor"),
    (re.compile(r"\b(?:MEZZANINE|LANTAI\s+MEZZANINE|MEZZ)\b", re.I), lambda m: "Mezzanine"),
    (re.compile(r"\b(?:PONDASI|FOUNDATION|TIE\s+BEAM|SLOOF|SUBSTRUCTURE)\b", re.I), lambda m: "Foundation / Substructure"),
    (re.compile(r"\b(?:ROOF\s*DECK|ROOF\s*TOP|ROOF|ATAP|DAK\s*ATAP|DAK)\b", re.I), lambda m: "Roof"),
    (re.compile(r"\bTYPICAL\s+(?:FLOOR|LEVEL|LANTAI)\b", re.I), lambda m: "Typical Floor"),
    (re.compile(r"\bPODIUM\s*(\d+)?\b", re.I), lambda m: f"Podium {m.group(1)}" if m.group(1) else "Podium"),
    (re.compile(r"\b(?:FLOOR|LEVEL|LANTAI|LT\.?)\s*[-#]?\s*(\d+)\b", re.I), lambda m: f"Level {m.group(1)}"),
    (re.compile(r"\b(\d+)(?:ST|ND|RD|TH)\s+FLOOR\b", re.I), lambda m: f"Level {m.group(1)}"),
    (re.compile(r"\b(?:L|FL)\s*[-.]?\s*(\d{1,2})\b"), lambda m: f"Level {m.group(1)}"),
)


def extract_floor_from_title(title: str) -> str:
    """Extract a canonical floor/level label from a drawing sheet title or MEP floor name."""
    raw = str(title or "").strip()
    if not raw:
        return ""
    for pat, builder in _FLOOR_PATTERNS:
        m = pat.search(raw)
        if m:
            return builder(m)
    return ""


def normalize_area_name(name: str) -> str:
    raw = " ".join(str(name or "").split()).strip()
    if not raw or raw.lower() in ("unassigned", "none", "-"):
        return ""
    if raw.lower() in ("general / unassigned", "general"):
        return "General / Unassigned"
    if raw.lower() in ("main equipment / common", "common"):
        return "Main Equipment / Common"
    # Canonicalize obvious floor tokens (e.g. "LT. 2" -> "Level 2") while keeping explicit zone names intact
    fl = extract_floor_from_title(raw)
    if fl and re.fullmatch(r"(?:basement\s*\d*|semi\s*basement|ground\s*floor|lantai\s*dasar|gf|mezzanine|mezz|roof|atap|dak|floor\s*\d+|level\s*\d+|lantai\s*\d+|lt\.?\s*\d+|\d+(?:st|nd|rd|th)\s+floor|b\d|l\d{1,2})", raw, re.I):
        return fl
    return raw


def area_sort_key(area: str) -> tuple[int, float, str]:
    a = str(area or "").strip()
    low = a.lower()
    if not a or low == "general / unassigned":
        return (900, 0.0, low)
    if low == "main equipment / common":
        return (800, 0.0, low)
    if "foundation" in low or "substructure" in low or "pondasi" in low:
        return (10, -200.0, low)
    m_b = re.search(r"basement\s*(\d+)?", low)
    if m_b:
        n = int(m_b.group(1)) if m_b.group(1) else 1
        return (20, float(-100 - n), low)
    if "ground floor" in low or "dasar" in low:
        return (30, 0.0, low)
    if "mezzanine" in low:
        return (40, 0.5, low)
    if "podium" in low:
        m_p = re.search(r"(\d+)", low)
        return (45, float(m_p.group(1)) if m_p else 0.0, low)
    m_l = re.search(r"(?:level|floor|lantai)\s*(\d+)", low)
    if m_l:
        return (50, float(m_l.group(1)), low)
    if "typical" in low:
        return (60, 0.0, low)
    if "roof" in low or "atap" in low:
        return (70, 200.0, low)
    return (300, 0.0, low)


def _resolve_shape_area_room(
    shape: Mapping[str, Any],
    cond: Mapping[str, Any],
    sheet_levels: Mapping[str, str],
    sheet_titles: Mapping[str, str],
    vocab: set[str],
) -> tuple[str, str]:
    """Return ``(area, room)`` using Area/Zone label -> variant/sheet level -> fallback."""
    sid = str(shape.get("sheet_id") or "")
    origin = shape.get("origin") if isinstance(shape.get("origin"), Mapping) else {}
    origin_room = str(origin.get("room") or "").strip()
    raw_label = str(shape.get("label") or "").strip()

    floor_hint = normalize_area_name(
        str(cond.get("variant_label") or "")
        or str(sheet_levels.get(sid) or "")
        or extract_floor_from_title(sheet_titles.get(sid, ""))
    )

    if " — " in raw_label:
        left, right = raw_label.split(" — ", 1)
        left_n = normalize_area_name(left)
        return (left_n or floor_hint or "General / Unassigned", right.strip() or origin_room)

    if raw_label:
        if raw_label in vocab or raw_label != origin_room:
            # Explicit Area/Zone chip or user label
            area = normalize_area_name(raw_label) or floor_hint or "General / Unassigned"
            return (area, origin_room)
        # raw_label equals the auto-detected room name -> section by floor if known, keep room
        return (floor_hint or normalize_area_name(raw_label) or "General / Unassigned", origin_room)

    return (floor_hint or "General / Unassigned", origin_room)


# ── Quantity & Cost Helpers ───────────────────────────────────────────────────

def _finite(val: Any) -> float | None:
    if isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _is_labor_line(role: str, category: str) -> bool:
    r = str(role or "").strip().lower()
    c = str(category or "").strip().lower()
    return r == "labor" or c == "labor"


_STICK_RUN_RX = re.compile(
    r"(\d+)\s*[×x]\s*(\d+(?:\.\d+)?)\s*(?:ft|lf)\s+sticks\s*[—–-]\s*(\d+(?:\.\d+)?)\s*(?:lf|ft)\s+(?:of\s+)?run\s+rounded\s+up\s+to\s+whole\s+sticks",
    re.IGNORECASE,
)
_IMPERIAL_LEN_RX = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:ft|lf)\b", re.IGNORECASE)


def _sanitize_metric_note(note: str, units_system: str) -> str:
    """Convert imperial ft/lf stick & run notes to meters when exporting metric BOQs."""
    text = str(note or "")
    if not text or str(units_system or "").strip().lower() != "metric":
        return text

    def _repl_stick(m: re.Match[str]) -> str:
        cnt = m.group(1)
        stick_m = float(m.group(2)) * 0.3048
        run_m = float(m.group(3)) * 0.3048
        return f"{cnt} × {stick_m:.2f} m lengths — {run_m:.2f} m run rounded up to whole lengths"

    out = _STICK_RUN_RX.sub(_repl_stick, text)
    out = _IMPERIAL_LEN_RX.sub(lambda m: f"{float(m.group(1)) * 0.3048:.2f} m", out)
    return out


def _nice_unit(unit: Any, units_system: str) -> str:
    raw = str(unit or "").strip()
    if not raw:
        return "EA"
    converted = export_units.unit_label(raw, units_system)
    if converted != raw:
        return str(converted)
    up = raw.upper()
    if up in ("EA", "PCS", "PC", "NO", "NOS"):
        return "EA"
    if up in ("LS", "LUMP SUM", "LOT"):
        return "LS"
    if up in ("HR", "HRS", "HOUR", "HOURS"):
        return "HR"
    if up in ("SF", "SQFT", "SQ FT", "FT2") and units_system != "metric":
        return "SF"
    if up in ("LF", "FT") and units_system != "metric":
        return "LF"
    if up in ("SY", "YD2", "SQ YD") and units_system != "metric":
        return "SY"
    if up in ("CY", "CF") and units_system != "metric":
        return up
    if up in ("M", "M²", "M2", "M³", "M3", "KG", "TON", "TONS", "KW", "KVA"):
        return up.replace("M2", "m²").replace("M3", "m³") if "M2" in up or "M3" in up else ("m" if up == "M" else raw)
    return raw


def _display_sheet(sheet_id: str, sheet_info: Mapping[str, tuple[str, str]]) -> str:
    sid = str(sheet_id or "").strip()
    if not sid:
        return ""
    no, _title = sheet_info.get(sid, ("", ""))
    if no:
        return no
    return sid.replace("#", " p.")


def _cond_waste_frac(cond: Mapping[str, Any]) -> float:
    """Resolve a condition's waste allowance as a fraction (0.10 == 10%)."""
    is_percent_field = (
        cond.get("detail_finishes_source") == "detail_finishes"
        or cond.get("material_waste_pct") is not None
    )
    raw_cond_w = _finite(cond.get("waste_pct"))
    if raw_cond_w is not None and raw_cond_w > 0:
        if is_percent_field or raw_cond_w > 1.0:
            return max(0.0, raw_cond_w / 100.0)
        return max(0.0, raw_cond_w)
    for b in cond.get("buildup") or []:
        if isinstance(b, Mapping) and str(b.get("role") or "").lower() in ("finish", "material"):
            bw = _finite(b.get("waste_pct"))
            if bw is not None and bw > 0:
                return max(0.0, bw / 100.0 if bw > 1.0 else bw)
    raw_mat_w = _finite(cond.get("material_waste_pct"))
    if raw_mat_w is not None and raw_mat_w > 0:
        return max(0.0, raw_mat_w / 100.0 if raw_mat_w > 1.0 else raw_mat_w)
    return 0.0


def _shape_qty_parts(
    shape: Mapping[str, Any],
    cond: Mapping[str, Any],
    source_dir: Path,
    upp_by_sheet: Mapping[str, float],
    frames: dict[str, tuple[float, float]],
    units_system: str,
) -> tuple[float, float, str, str]:
    """Compute ``(net_qty, bill_qty_with_waste, display_unit, measure_label)`` for one shape."""
    role = str(shape.get("measure_role") or "floor_area")
    computed = dict(shape.get("computed") or {})
    sid = str(shape.get("sheet_id") or "")
    if not computed and role != "count":
        import room_export

        computed = room_export._measured(shape, *room_export._frame(source_dir, sid, upp_by_sheet.get(sid, 0.0), frames))

    mult = _finite(cond.get("multiplier")) or 1.0
    if mult <= 0:
        mult = 1.0
    waste = _cond_waste_frac(cond)

    raw_qty: float | None = None
    imp_unit = "EA"
    if role == "floor_area":
        raw_qty = _finite(computed.get("area_sf"))
        imp_unit = "SF"
    elif role == "deduct":
        if shape.get("cuts_shape_id"):
            u_d = "m²" if units_system == "metric" else "SF"
            return 0.0, 0.0, u_d, role
        raw_qty = -(_finite(computed.get("area_sf")) or 0.0)
        imp_unit = "SF"
    elif role == "surface_area":
        raw_qty = _finite(computed.get("area_sf"))
        imp_unit = "SF"
    elif role == "linear":
        perim = _finite(computed.get("perimeter_lf")) or 0.0
        openings = _finite(((shape.get("origin") or {}).get("derived") or {}).get("openings_lf")) or 0.0
        raw_qty = max(0.0, perim - openings)
        imp_unit = "LF"
    elif role == "volume":
        raw_qty = _finite(computed.get("volume_cy")) or _finite(computed.get("area_sf"))
        imp_unit = "CY" if computed.get("volume_cy") is not None else "SF"
    elif role == "count":
        raw_qty = _finite(computed.get("count")) or 1.0
        imp_unit = "EA"

    if raw_qty is None:
        raw_qty = 0.0
    net_imp = raw_qty * mult
    bill_imp = net_imp * (1.0 + waste)
    q_net, u_label = export_units.qty(net_imp, imp_unit, units_system, 4)
    q_bill, _ = export_units.qty(bill_imp, imp_unit, units_system, 4)
    nice_u = _nice_unit(u_label, units_system)
    return round(float(q_net or 0.0), 4), round(float(q_bill or 0.0), 4), nice_u, role


def _shape_qty(
    shape: Mapping[str, Any],
    cond: Mapping[str, Any],
    source_dir: Path,
    upp_by_sheet: Mapping[str, float],
    frames: dict[str, tuple[float, float]],
    units_system: str,
) -> tuple[float, str, str]:
    """Compute ``(bill_qty, display_unit, measure_label)`` for one shape using canvas/vertex geometry."""
    _net_q, bill_q, nice_u, role = _shape_qty_parts(shape, cond, source_dir, upp_by_sheet, frames, units_system)
    return bill_q, nice_u, role


def _costbook_unit_cost(
    cost_item_ref: str | None,
    book_by_key: Mapping[str, Mapping[str, Any]],
    *,
    units_system: str,
    target_unit: str,
) -> tuple[float | None, float | None]:
    """Return optional ``(base_mat, base_lab)`` from costbook row when referenced."""
    if not cost_item_ref:
        return (None, None)
    row = book_by_key.get(str(cost_item_ref).strip())
    if not isinstance(row, Mapping):
        return (None, None)
    unit_cost = _finite(row.get("unit_cost"))
    if unit_cost is None:
        return (None, None)
    cat = str(row.get("category") or "").strip().lower()
    src_unit = str(row.get("unit") or target_unit)
    # Convert costbook price per source unit if units differ on metric projects
    if units_system == "metric" and export_units.factor(src_unit) is not None and target_unit in ("m", "m²", "m³"):
        unit_cost = float(export_units.price(unit_cost, src_unit, "metric", 4) or unit_cost)
    if cat == "labor":
        return (None, round(unit_cost, 4))
    return (round(unit_cost, 4), None)


def _index_costbook(book: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    items = book.get("items") or {}
    if isinstance(items, Mapping):
        for iid, row in items.items():
            if not isinstance(row, Mapping):
                continue
            d = dict(row)
            out[str(iid)] = d
            code = str(d.get("code") or "").strip()
            if code:
                out.setdefault(code, d)
            for alias in d.get("aliases") or []:
                a = str(alias or "").strip()
                if a:
                    out.setdefault(a, d)
    return out


_DISCRETE_UNITS = {
    "EA", "SET", "UNIT", "UNITS", "LS", "LOT", "LUMP SUM", "POINT", "TITIK",
    "BH", "BUAH", "PCS", "PC", "NO", "NOS", "PANEL", "CAB", "BAY", "PAIR", "SYS", "SYSTEM",
}
_LUMP_UNITS = {"LS", "LOT", "LUMP SUM"}


def _allocate_area_quantities(
    qty_out: float,
    slices: list[dict[str, Any]],
    unit_out: str,
) -> list[tuple[dict[str, Any], float]]:
    """Allocate ``qty_out`` across area slices without fractional splits on discrete/integer units."""
    if not slices:
        return []
    unit_norm = str(unit_out or "").strip().upper()
    if (
        unit_norm in _DISCRETE_UNITS
        and qty_out > 0
        and abs(qty_out - round(qty_out)) < 1e-6
        and len(slices) > 1
    ):
        total_int = int(round(qty_out))
        if unit_norm in _LUMP_UNITS or total_int == 1:
            dom_idx = min(
                range(len(slices)),
                key=lambda i: (
                    -float(slices[i].get("frac") or 0.0),
                    area_sort_key(str(slices[i].get("area") or "")),
                ),
            )
            dom = dict(slices[dom_idx])
            dom["sheets"] = sorted({s for sl in slices for s in (sl.get("sheets") or ()) if s})
            dom["rooms"] = sorted({r for sl in slices for r in (sl.get("rooms") or ()) if r})
            return [(dom, float(total_int))]

        # Largest Remainder Method (Hamilton apportionment) for integer totals >= 2
        raw_fracs = [max(0.0, float(sl.get("frac") or 0.0)) for sl in slices]
        frac_sum = sum(raw_fracs)
        norm_fracs = [f / frac_sum for f in raw_fracs] if frac_sum > 0 else [1.0 / len(slices)] * len(slices)
        exacts = [total_int * f for f in norm_fracs]
        bases = [int(math.floor(e)) for e in exacts]
        rems = [e - b for e, b in zip(exacts, bases)]
        deficit = total_int - sum(bases)
        if deficit > 0:
            order = sorted(
                range(len(slices)),
                key=lambda i: (
                    -rems[i],
                    -raw_fracs[i],
                    area_sort_key(str(slices[i].get("area") or "")),
                ),
            )
            for idx in order[:deficit]:
                bases[idx] += 1
        return [(sl, float(alloc)) for sl, alloc in zip(slices, bases) if alloc > 0]

    return [(sl, round(qty_out * float(sl.get("frac") or 0.0), 4)) for sl in slices]


# ── Unified Build Entry Point ─────────────────────────────────────────────────

def build(
    project_id: str,
    *,
    units: str | None = None,
    include_audit: bool = False,
) -> dict[str, Any]:
    """Build normalized discipline-grouped, area-sectioned BOQ data across Canvas + Estimate + iSystem MEP."""
    if not store.is_safe_id(project_id):
        raise HTTPException(404, "project not found")
    record = store.get_project(project_id)
    if record is None:
        raise HTTPException(404, "project not found")

    with project_write_lock(project_id), _main._ANN_LOCK:
        raw_ann = _main._read_annotations(project_id)
    import voided
    ann = {
        **raw_ann,
        "shapes": voided.counting(raw_ann.get("shapes") or [], voided.voided_map(record)),
    }

    sheet_info: dict[str, tuple[str, str]] = {}
    try:
        import plan_index
        for sh in plan_index.summary(project_id).get("sheets") or []:
            sid = str(sh.get("sheet_id") or sh.get("key") or "")
            if sid:
                sheet_info[sid] = (str(sh.get("sheet_no") or "").strip(), str(sh.get("title") or "").strip())
    except Exception:  # noqa: BLE001
        sheet_info = {}

    sheet_levels = ann.get("sheet_levels") if isinstance(ann.get("sheet_levels"), dict) else {}
    sheet_titles = {sid: info[1] for sid, info in sheet_info.items()}
    vocab = {str(x).strip() for x in (ann.get("shape_labels") or []) if isinstance(x, str) and x.strip()}
    conds_raw = {str(c.get("id")): c for c in (ann.get("conditions") or []) if isinstance(c, dict) and c.get("id")}
    upp_by_sheet = {
        str(s.get("sheet_id")): float(s.get("units_per_px") or 0)
        for s in (ann.get("sheets") or [])
        if isinstance(s, dict) and s.get("sheet_id")
    }

    model = None
    priced = None
    try:
        model = pipeline.load_model(project_id)
        if model is not None:
            try:
                priced = bid_freeze.priced_for(project_id, model=model)
            except HTTPException:
                priced = None
    except Exception as exc:  # noqa: BLE001
        log.warning("boq_export: could not load estimate model/pricing for %s: %s", project_id, exc)
        model = None
        priced = None

    comp_settings = app_settings.get_settings()
    resolved_units = export_units.project_system(project_id, model, comp_settings, units=units)
    if resolved_units not in ("metric", "imperial"):
        resolved_units = "metric"

    currency = str(
        (priced or {}).get("currency")
        or getattr(model, "currency", "")
        or record.get("currency")
        or comp_settings.get("currency")
        or "USD"
    ).strip().upper() or "USD"

    mat_margin_pct = _finite(getattr(model, "material_margin_pct", None))
    if mat_margin_pct is None:
        mat_margin_pct = _finite(comp_settings.get("default_material_margin_pct"))
    if mat_margin_pct is None:
        mat_margin_pct = 0.0

    lab_margin_pct = _finite(getattr(model, "labor_margin_pct", None))
    if lab_margin_pct is None:
        lab_margin_pct = _finite(comp_settings.get("default_labor_margin_pct"))
    if lab_margin_pct is None:
        lab_margin_pct = 0.0

    vat_pct = _finite(getattr(model, "tax_rate_pct", None))
    if vat_pct is None:
        vat_pct = _finite(comp_settings.get("default_tax_rate_pct"))
    if (vat_pct is None or vat_pct == 0.0) and currency == "IDR":
        # Indonesian construction BOQ standard PPN default when tax rate is unset
        vat_pct = 11.0 if vat_pct is None else vat_pct
    if vat_pct is None:
        vat_pct = 0.0

    book = costbook.load_for_pricing()
    book_by_key = _index_costbook(book)
    cost_code_names = {
        str(cid): str(row.get("code") or "")
        for cid, row in (book.get("cost_codes") or {}).items()
        if isinstance(row, Mapping)
    }

    pkg_trades = {
        str(p.get("id")): str(p.get("trade") or p.get("label") or "")
        for p in (record.get("work_packages") or [])
        if isinstance(p, Mapping) and p.get("id")
    }

    # Pre-group accepted canvas shapes by condition_id and record Measurement Audit entries
    source_dir = store.PROJECTS_DIR / project_id / "source"
    frames: dict[str, tuple[float, float]] = {}
    shapes_by_cond: dict[str, list[dict[str, Any]]] = {}
    audit_rows: list[dict[str, Any]] = []

    for sh in ann.get("shapes") or []:
        if not isinstance(sh, Mapping):
            continue
        origin = sh.get("origin") if isinstance(sh.get("origin"), Mapping) else {}
        if origin.get("rejected") or origin.get("reviewed") is False:
            continue
        cid = str(sh.get("condition_id") or "")
        cond = conds_raw.get(cid, {})
        sid = str(sh.get("sheet_id") or "")
        area, room = _resolve_shape_area_room(sh, cond, sheet_levels, sheet_titles, vocab)
        net_qty_val, bill_qty_val, unit_str, role_str = _shape_qty_parts(
            sh, cond, source_dir, upp_by_sheet, frames, resolved_units
        )
        sh_no, _sh_title = sheet_info.get(sid, ("", ""))
        trade = str(cond.get("trade") or pkg_trades.get(str(cond.get("work_package_id") or ""), "") or "")
        desc = str(cond.get("name") or cond.get("description") or cond.get("finish_tag") or cid or "Takeoff item")
        tag = str(cond.get("finish_tag") or cond.get("tag") or "")
        csi = str(cond.get("mep_csi_code") or "")
        disc = classify_discipline(trade=trade, csi_code=csi, tag=tag, description=desc, sheet_no=sh_no)

        sh_computed = sh.get("computed") if isinstance(sh.get("computed"), Mapping) else {}
        thick_mm = _finite(sh_computed.get("thickness_mm")) or _finite(sh.get("thickness_mm")) or _finite(cond.get("thickness_mm"))
        vol_m3 = _finite(sh_computed.get("volume_m3"))
        if vol_m3 is None and thick_mm is not None and thick_mm > 0:
            area_m2_v = _finite(sh_computed.get("area_m2"))
            if area_m2_v is None and role_str in ("floor_area", "surface_area"):
                area_m2_v = net_qty_val if unit_str == "m²" else (net_qty_val * export_units.M2_PER_SF if unit_str == "SF" else None)
            if area_m2_v is not None and area_m2_v > 0:
                vol_m3 = round(area_m2_v * (thick_mm / 1000.0), 6)
        thick_out = round(float(thick_mm), 2) if (thick_mm is not None and thick_mm > 0) else None
        vol_out = round(float(vol_m3), 6) if (vol_m3 is not None and vol_m3 > 0) else None
        sh_source = "detail_finishes" if origin.get("source") == "detail_finishes" else "canvas"
        subtype_str = str(origin.get("subtype") or cond.get("finish_category") or cond.get("category") or "").strip().lower()
        if subtype_str == "ceiling":
            measure_lbl = "ceiling area"
        elif subtype_str == "waterproofing":
            measure_lbl = "waterproofing area"
        elif subtype_str == "skirting":
            measure_lbl = "linear run"
        else:
            measure_lbl = role_str.replace("_", " ")

        info_entry = {
            "shape": sh,
            "cond": cond,
            "sheet_id": sid,
            "sheet_label": _display_sheet(sid, sheet_info),
            "sheet_no": sh_no,
            "area": area,
            "room": room,
            "qty": bill_qty_val,
            "net_qty": net_qty_val,
            "unit": unit_str,
            "role": role_str,
            "disc": disc,
            "thickness_mm": thick_out,
            "volume_m3": vol_out,
        }
        shapes_by_cond.setdefault(cid, []).append(info_entry)
        audit_rows.append({
            "discipline": _DISC_MAP[disc][1],
            "area": area,
            "room": room,
            "sheet": _display_sheet(sid, sheet_info),
            "tag": tag,
            "description": desc,
            "measure": measure_lbl,
            "qty": net_qty_val,
            "unit": unit_str,
            "thickness_mm": thick_out,
            "volume_m3": vol_out,
            "source": sh_source,
            "ref_id": str(sh.get("id") or cid),
        })

    # Track already-covered conditions and MEP BOM keys to prevent double-counting
    covered_cond_ids: set[str] = set()
    covered_tags: set[str] = set()
    covered_mep_keys: set[str] = set()

    for cond in conds_raw.values():
        for b in cond.get("buildup") or []:
            if isinstance(b, Mapping):
                src = b.get("source")
                if isinstance(src, Mapping) and src.get("method") == "isystem_mep_v1" and src.get("row"):
                    covered_mep_keys.add(str(src["row"]))

    raw_items: list[dict[str, Any]] = []

    def _emit_item(
        *,
        disc: str,
        area: str,
        description: str,
        tag: str,
        qty: float,
        unit: str,
        base_mat: float | None,
        base_lab: float | None,
        sheets: Iterable[str] = (),
        rooms: Iterable[str] = (),
        note: str = "",
        pair_key: str = "",
        is_labor: bool = False,
        rebar_link: Mapping[str, Any] | None = None,
        thickness_mm: float | None = None,
        volume_m3: float | None = None,
        group_key: str = "",
        group_title: str = "",
        group_tag: str = "",
    ) -> None:
        if not description or (qty == 0 and base_mat is None and base_lab is None):
            return
        entry: dict[str, Any] = {
            "disc": disc if disc in _DISC_MAP else "general",
            "area": normalize_area_name(area) or "General / Unassigned",
            "description": " ".join(str(description).split()),
            "tag": str(tag or "").strip(),
            "qty": float(qty),
            "unit": unit or "EA",
            "base_mat": base_mat,
            "base_lab": base_lab,
            "sheets": [s for s in sheets if s],
            "rooms": [r for r in rooms if r],
            "note": _sanitize_metric_note(str(note or "").strip(), resolved_units),
            "pair_key": pair_key,
            "is_labor": bool(is_labor),
            "thickness_mm": thickness_mm,
            "volume_m3": volume_m3,
        }
        if rebar_link:
            entry["rebar_link"] = dict(rebar_link)
        if group_key:
            entry["group_key"] = str(group_key)
            entry["group_title"] = " ".join(str(group_title or tag).split())
            entry["group_tag"] = str(group_tag or tag).strip()
        raw_items.append(entry)

    # ── Source 0: Structural Rebar Details (Columns, Beams, Tie Beams, Footings, Slabs) ──
    rebar_data: dict[str, Any] = {"schema": "ibk.rebar_details.v1", "settings": {}, "members": [], "totals": {}}
    rebar_covered_cids: set[str] = set()
    rebar_covered_tags: set[str] = set()
    try:
        import rebar_details
        rebar_data = rebar_details.resolve_project_rebar(
            project_id,
            ann=ann,
            sheet_info=sheet_info,
            sheet_levels=sheet_levels,
            sheet_titles=sheet_titles,
            vocab=vocab,
        )
        for cid_cov in rebar_data.get("covered_condition_ids") or ():
            cid_s = str(cid_cov)
            covered_cond_ids.add(cid_s)
            rebar_covered_cids.add(cid_s)
        for tag_cov in rebar_data.get("covered_tags") or ():
            t_s = str(tag_cov)
            covered_tags.add(t_s)
            rebar_covered_tags.add(t_s.upper())

        lc_spec = rebar_data.get("lean_concrete") or rebar_details.inspect_project_lean_concrete_spec(store.PROJECTS_DIR / project_id)
        lc_thick_mm = float(lc_spec.get("thickness_mm", (rebar_data.get("settings") or {}).get("lean_concrete_thickness_mm", 50.0)))
        lc_grade = str(lc_spec.get("grade") or "K-100 / B0")
        exc_clr_m = float((rebar_data.get("settings") or {}).get("excavation_clearance_m", 0.20))

        for mem in rebar_data.get("members") or []:
            measured_q = float(mem.get("measured_qty") or 0.0)
            if measured_q <= 0:
                continue
            code = str(mem.get("code") or "").strip()
            mem_name = str(mem.get("name") or code).strip()
            m_type = str(mem.get("type") or "").strip().lower()
            grade = str(mem.get("concrete_grade") or "K-300 / fc' 25 MPa").strip()
            spec_sum = str(mem.get("spec_summary") or "").strip()
            mem_notes = str(mem.get("notes") or "").strip()
            metrics = mem.get("metrics") or {}
            basis = str(metrics.get("basis_unit") or mem.get("basis") or "m")
            c_unit = float(metrics.get("concrete_unit_m3") or mem.get("concrete_m3_per_unit") or 0.0)
            f_unit = float(metrics.get("formwork_unit_m2") or mem.get("formwork_m2_per_unit") or 0.0)
            r_unit = float(metrics.get("rebar_unit_kg") or mem.get("rebar_kg_per_unit") or 0.0)
            r_ratio = float(metrics.get("rebar_ratio_kg_per_m3") or 0.0)
            r_kg_m2 = metrics.get("rebar_kg_per_m2")
            raw_drill = metrics.get("drilling_m_per_unit")
            if raw_drill is None:
                raw_drill = mem.get("drilling_m_per_unit")
            drill_unit = float(raw_drill) if raw_drill is not None else (1.0 if m_type == "bored_pile" else 0.0)
            raw_drive = metrics.get("driving_m_per_unit")
            if raw_drive is None:
                raw_drive = mem.get("driving_m_per_unit")
            drive_unit = float(raw_drive) if raw_drive is not None else (1.0 if m_type == "driven_pile" else 0.0)

            linked_cid = str(mem.get("linked_condition_id") or "")
            l_cond = conds_raw.get(linked_cid, {}) if linked_cid else {}
            l_mat, l_lab = _costbook_unit_cost(
                l_cond.get("cost_item_ref"),
                book_by_key,
                units_system=resolved_units,
                target_unit="m³",
            )

            area_slices = list(mem.get("area_breakdown") or []) or [
                {"area": "General / Unassigned", "qty": measured_q, "sheets": [], "rooms": []}
            ]
            for ab in area_slices:
                a_name = str(ab.get("area") or "General / Unassigned")
                a_qty = float(ab.get("qty") or 0.0)
                if a_qty <= 0:
                    continue
                sh_list = list(ab.get("sheets") or ())
                rm_list = list(ab.get("rooms") or ())
                qty_note = f"Basis: {a_qty:g} {basis} ({mem.get('qty_source') or 'manual'})"
                if mem_notes:
                    qty_note = f"{qty_note}; {mem_notes}"
                g_key = f"struct:{code}"
                g_title = f"{code} — {mem_name}"

                # Standard Indonesian RAB order: 1 parent member -> Rebar (kg), Concrete (m³), Formwork (m²)
                if r_unit > 0:
                    if basis == "ea" and r_kg_m2:
                        rate_label = f"{float(r_kg_m2):.2f} kg/m² ({r_unit:.2f} kg/ea, {r_ratio:.1f} kg/m³)"
                    else:
                        rate_label = f"{r_unit:.2f} kg/{basis}, {r_ratio:.1f} kg/m³"
                    spec_part = f" ({spec_sum})" if spec_sum else ""
                    r_sub_desc = f"- Reinforcing Steel{spec_part} [{rate_label}]"
                    r_audit_desc = f"{code} — {mem_name} — Reinforcing Steel{spec_part} [{rate_label}]"
                    _emit_item(
                        disc="structural",
                        area=a_name,
                        description=r_sub_desc,
                        tag=code,
                        qty=round(a_qty * r_unit, 2),
                        unit="kg",
                        base_mat=None,
                        base_lab=None,
                        sheets=sh_list,
                        rooms=rm_list,
                        note=qty_note,
                        rebar_link={"code": code, "metric": "rebar", "area_qty": round(a_qty, 4)},
                        group_key=g_key,
                        group_title=g_title,
                        group_tag=code,
                    )
                    audit_rows.append({
                        "discipline": _DISC_MAP["structural"][1],
                        "area": a_name,
                        "room": ", ".join(rm_list),
                        "sheet": ", ".join(sh_list),
                        "tag": code,
                        "description": r_audit_desc,
                        "measure": f"{basis} rebar factor",
                        "qty": round(a_qty * r_unit, 2),
                        "unit": "kg",
                        "source": "rebar_detail",
                        "ref_id": str(mem.get("id") or code),
                    })
                if c_unit > 0:
                    c_sub_desc = f"- Cast-in-place Concrete ({grade}) [{c_unit:.3f} m³/{basis}]"
                    _emit_item(
                        disc="structural",
                        area=a_name,
                        description=c_sub_desc,
                        tag=code,
                        qty=round(a_qty * c_unit, 2),
                        unit="m³",
                        base_mat=l_mat,
                        base_lab=l_lab,
                        sheets=sh_list,
                        rooms=rm_list,
                        note=qty_note,
                        rebar_link={"code": code, "metric": "concrete", "area_qty": round(a_qty, 4)},
                        group_key=g_key,
                        group_title=g_title,
                        group_tag=code,
                    )
                if f_unit > 0:
                    f_sub_desc = f"- Formwork [{f_unit:.3f} m²/{basis}]"
                    _emit_item(
                        disc="structural",
                        area=a_name,
                        description=f_sub_desc,
                        tag=code,
                        qty=round(a_qty * f_unit, 2),
                        unit="m²",
                        base_mat=None,
                        base_lab=None,
                        sheets=sh_list,
                        rooms=rm_list,
                        note=qty_note,
                        rebar_link={"code": code, "metric": "formwork", "area_qty": round(a_qty, 4)},
                        group_key=g_key,
                        group_title=g_title,
                        group_tag=code,
                    )
                if m_type == "bored_pile" or drill_unit > 0:
                    eff_drill = drill_unit if drill_unit > 0 else 1.0
                    dia_mm = float(mem.get("diameter_mm") or mem.get("width_mm") or 0.0)
                    drill_qty = round(a_qty * eff_drill, 2)
                    dia_part = f" Ø{int(round(dia_mm))} mm" if dia_mm > 0 else ""
                    drill_sub_desc = f"- Borepile Drilling / Pengeboran{dia_part} [{eff_drill:.3f} m/{basis}]"
                    drill_audit_desc = f"{code} — {mem_name} — Borepile Drilling / Pengeboran{dia_part}"
                    _emit_item(
                        disc="structural",
                        area=a_name,
                        description=drill_sub_desc,
                        tag=code,
                        qty=drill_qty,
                        unit="m",
                        base_mat=None,
                        base_lab=None,
                        sheets=sh_list,
                        rooms=rm_list,
                        note=qty_note,
                        rebar_link={
                            "code": code,
                            "metric": "drilling",
                            "area_qty": round(a_qty, 4),
                            "drill_unit": round(eff_drill, 4),
                        },
                        group_key=g_key,
                        group_title=g_title,
                        group_tag=code,
                    )
                    audit_rows.append({
                        "discipline": _DISC_MAP["structural"][1],
                        "area": a_name,
                        "room": ", ".join(rm_list),
                        "sheet": ", ".join(sh_list),
                        "tag": code,
                        "description": drill_audit_desc,
                        "measure": "bored pile drilling",
                        "qty": drill_qty,
                        "unit": "m",
                        "source": "bored_pile_drilling",
                        "ref_id": f"{mem.get('id') or code}:drill",
                    })
                if m_type == "driven_pile" or drive_unit > 0:
                    eff_drive = drive_unit if drive_unit > 0 else 1.0
                    p_dia = float(mem.get("diameter_mm") or 0.0)
                    p_w = float(mem.get("width_mm") or 0.0)
                    p_d = float(mem.get("depth_mm") or 0.0)
                    if p_dia > 0:
                        dim_label = f"Ø{int(round(p_dia))} mm"
                    elif p_w > 0 and p_d > 0:
                        dim_label = f"{int(round(p_w))}×{int(round(p_d))} mm"
                    elif p_w > 0:
                        dim_label = f"{int(round(p_w))}×{int(round(p_w))} mm"
                    else:
                        dim_label = "Precast"
                    drive_qty = round(a_qty * eff_drive, 2)
                    drive_sub_desc = (
                        f"- Precast Pile Supply & Driving / Pengadaan & Pemancangan Tiang "
                        f"({dim_label}) [{eff_drive:.3f} m/{basis}]"
                    )
                    drive_audit_desc = f"{code} — {mem_name} — Precast Pile Supply & Driving ({dim_label})"
                    _emit_item(
                        disc="structural",
                        area=a_name,
                        description=drive_sub_desc,
                        tag=code,
                        qty=drive_qty,
                        unit="m",
                        base_mat=None,
                        base_lab=None,
                        sheets=sh_list,
                        rooms=rm_list,
                        note=qty_note,
                        group_key=g_key,
                        group_title=g_title,
                        group_tag=code,
                    )
                    audit_rows.append({
                        "discipline": _DISC_MAP["structural"][1],
                        "area": a_name,
                        "room": ", ".join(rm_list),
                        "sheet": ", ".join(sh_list),
                        "tag": code,
                        "description": drive_audit_desc,
                        "measure": "driven pile supply & driving",
                        "qty": drive_qty,
                        "unit": "m",
                        "source": "driven_pile_driving",
                        "ref_id": f"{mem.get('id') or code}:drive",
                    })
                    pile_count_raw = int(round(float(mem.get("pile_count") or 0)))
                    pile_len_m = float(mem.get("pile_length_m") or 0.0)
                    if pile_count_raw > 0:
                        cut_qty = round(pile_count_raw * (a_qty / measured_q)) if measured_q > 0 else pile_count_raw
                        if cut_qty <= 0:
                            cut_qty = pile_count_raw
                    else:
                        cut_qty = round(a_qty / max(1.0, pile_len_m))
                    cut_sub_desc = "- Pile Head Cutting & Hacking / Bobokan Kepala Tiang"
                    cut_audit_desc = f"{code} — {mem_name} — Pile Head Cutting & Hacking / Bobokan Kepala Tiang"
                    _emit_item(
                        disc="structural",
                        area=a_name,
                        description=cut_sub_desc,
                        tag=code,
                        qty=float(cut_qty),
                        unit="ea",
                        base_mat=None,
                        base_lab=None,
                        sheets=sh_list,
                        rooms=rm_list,
                        note=qty_note,
                        group_key=g_key,
                        group_title=g_title,
                        group_tag=code,
                    )
                    audit_rows.append({
                        "discipline": _DISC_MAP["structural"][1],
                        "area": a_name,
                        "room": ", ".join(rm_list),
                        "sheet": ", ".join(sh_list),
                        "tag": code,
                        "description": cut_audit_desc,
                        "measure": "pile head cutting",
                        "qty": float(cut_qty),
                        "unit": "ea",
                        "source": "pile_head_cutting",
                        "ref_id": f"{mem.get('id') or code}:cut",
                    })
                lc_fp_unit = (
                    0.0
                    if m_type in ("bored_pile", "driven_pile")
                    else rebar_details.lean_concrete_footprint_unit(mem, a_name, sh_list)
                )
                if lc_thick_mm > 0 and lc_fp_unit > 0:
                    lc_unit_m3 = lc_fp_unit * (lc_thick_mm / 1000.0)
                    lc_qty = round(a_qty * lc_unit_m3, 2)
                    lc_sub_desc = f"- Lean Concrete / Lantai Kerja (LC, t={lc_thick_mm:g} mm, {lc_grade}) [{lc_unit_m3:.4f} m³/{basis}]"
                    lc_audit_desc = f"{code} — {mem_name} — Lean Concrete / Lantai Kerja (LC, t={lc_thick_mm:g} mm, {lc_grade})"
                    _emit_item(
                        disc="structural",
                        area=a_name,
                        description=lc_sub_desc,
                        tag=code,
                        qty=lc_qty,
                        unit="m³",
                        base_mat=None,
                        base_lab=None,
                        sheets=sh_list,
                        rooms=rm_list,
                        note=qty_note,
                        rebar_link={
                            "code": code,
                            "metric": "lean_concrete",
                            "area_qty": round(a_qty, 4),
                            "footprint_unit": round(lc_fp_unit, 6),
                        },
                        group_key=g_key,
                        group_title=g_title,
                        group_tag=code,
                        thickness_mm=lc_thick_mm,
                        volume_m3=lc_qty,
                    )
                    audit_rows.append({
                        "discipline": _DISC_MAP["structural"][1],
                        "area": a_name,
                        "room": ", ".join(rm_list),
                        "sheet": ", ".join(sh_list),
                        "tag": code,
                        "description": lc_audit_desc,
                        "measure": f"lean concrete (t={lc_thick_mm:g} mm)",
                        "qty": lc_qty,
                        "unit": "m³",
                        "thickness_mm": lc_thick_mm,
                        "volume_m3": lc_qty,
                        "source": "lean_concrete",
                        "ref_id": f"{mem.get('id') or code}:lc",
                    })
                exc_p = (
                    None
                    if m_type in ("bored_pile", "driven_pile")
                    else rebar_details.soil_excavation_params(mem, lc_thickness_mm=lc_thick_mm)
                )
                if exc_p:
                    if exc_p["kind"] == "footing":
                        exc_unit_m3 = (exc_p["w_m"] + 2.0 * exc_clr_m) * (exc_p["l_m"] + 2.0 * exc_clr_m) * exc_p["depth_m"]
                    else:
                        exc_unit_m3 = (exc_p["w_m"] + 2.0 * exc_clr_m) * exc_p["depth_m"]
                    exc_qty = round(a_qty * exc_unit_m3, 2)
                    exc_sub_desc = (
                        f"- Soil Excavation / Galian Tanah Pondasi "
                        f"(H={exc_p['depth_m']:.2f} m, +{exc_clr_m:g} m/side) [{exc_unit_m3:.3f} m³/{basis}]"
                    )
                    exc_audit_desc = f"{code} — {mem_name} — Soil Excavation / Galian Tanah Pondasi (H={exc_p['depth_m']:.2f} m)"
                    _emit_item(
                        disc="structural",
                        area=a_name,
                        description=exc_sub_desc,
                        tag=code,
                        qty=exc_qty,
                        unit="m³",
                        base_mat=None,
                        base_lab=None,
                        sheets=sh_list,
                        rooms=rm_list,
                        note=qty_note,
                        rebar_link={
                            "code": code,
                            "metric": "excavation",
                            "area_qty": round(a_qty, 4),
                            "exc_kind": exc_p["kind"],
                            "w_m": exc_p["w_m"],
                            "l_m": exc_p["l_m"],
                            "depth_m": exc_p["depth_m"],
                        },
                        group_key=g_key,
                        group_title=g_title,
                        group_tag=code,
                        volume_m3=exc_qty,
                    )
                    audit_rows.append({
                        "discipline": _DISC_MAP["structural"][1],
                        "area": a_name,
                        "room": ", ".join(rm_list),
                        "sheet": ", ".join(sh_list),
                        "tag": code,
                        "description": exc_audit_desc,
                        "measure": f"soil excavation (H={exc_p['depth_m']:.2f} m)",
                        "qty": exc_qty,
                        "unit": "m³",
                        "volume_m3": exc_qty,
                        "source": "soil_excavation",
                        "ref_id": f"{mem.get('id') or code}:exc",
                    })
    except Exception as exc:  # noqa: BLE001 — broken rebar payload must never block BOQ export
        log.warning("boq_export: could not resolve rebar details for %s: %s", project_id, exc)

    # ── Source 1: Committed Estimate Lines & Direct Pricing ────────────────────
    if model is not None and priced is not None:
        scopes = {s.id: s for s in model.scope_items if not s.excluded}
        est_lines = {ln.id: ln for ln in model.estimate_lines}
        # Map finish_tag -> canvas condition(s) for fallback area lookup
        cond_by_tag: dict[str, str] = {
            str(c.get("finish_tag") or "").strip(): cid
            for cid, c in conds_raw.items()
            if str(c.get("finish_tag") or "").strip()
        }

        for src_line in priced.get("lines") or []:
            line_id = str(src_line.get("id") or "")
            est = est_lines.get(line_id)
            scope_ref = str(src_line.get("scope_item_ref") or getattr(est, "scope_item_ref", "") or "")
            scope = scopes.get(scope_ref)
            if scope is None and scope_ref and any(s.id == scope_ref and s.excluded for s in model.scope_items):
                continue

            tag = str(src_line.get("finish_tag") or getattr(scope, "finish_tag", "") or "").strip()

            # Match canvas condition
            matched_cid = ""
            if scope_ref in conds_raw:
                matched_cid = scope_ref
            elif tag and tag in cond_by_tag:
                matched_cid = cond_by_tag[tag]

            if (
                (tag and tag.upper() in rebar_covered_tags)
                or (scope_ref and scope_ref in rebar_covered_cids)
                or (matched_cid and matched_cid in rebar_covered_cids)
            ):
                continue

            qty_imp = _finite(src_line.get("qty"))
            if qty_imp is None or qty_imp == 0:
                continue

            if tag:
                covered_tags.add(tag)
            if matched_cid:
                covered_cond_ids.add(matched_cid)
            if est and getattr(est, "source", None) and isinstance(est.source, dict):
                if est.source.get("method") == "isystem_mep_v1" and est.source.get("row"):
                    covered_mep_keys.add(str(est.source["row"]))
            raw_unit = str(src_line.get("unit") or "EA")
            q_val, u_label = export_units.qty(qty_imp, raw_unit, resolved_units, 4)
            qty_out = float(q_val or 0.0)
            unit_out = _nice_unit(u_label, resolved_units)

            direct_price = _finite(src_line.get("unit_price"))
            if src_line.get("matched_by") == "stub":
                # Keep stub lines unpriced in editable BOQ unless real pricing exists
                direct_price = None
            if direct_price is not None and resolved_units == "metric":
                direct_price = _finite(export_units.price(direct_price, raw_unit, "metric", 4))

            role = str(src_line.get("role") or "")
            cat = str(src_line.get("cost_category") or "")
            is_lab = _is_labor_line(role, cat)
            base_mat = None if is_lab else direct_price
            base_lab = direct_price if is_lab else None

            raw_code = str(src_line.get("cost_code") or "")
            csi_code = cost_code_names.get(raw_code, raw_code)
            trade = str(
                getattr(scope, "trade", "")
                or pkg_trades.get(str(src_line.get("work_package_id") or ""), "")
                or (conds_raw.get(matched_cid, {}).get("trade") if matched_cid else "")
                or ""
            )
            desc = str(src_line.get("item") or getattr(scope, "description", "") or tag or "BOQ Item")
            cond_name = str(conds_raw.get(matched_cid, {}).get("name") or "").strip() if matched_cid else ""
            if cond_name and tag and desc.strip().upper() == tag.strip().upper():
                desc = cond_name
            cond_shapes = shapes_by_cond.get(matched_cid, [])
            sample_sh_no = cond_shapes[0]["sheet_no"] if cond_shapes else ""
            spec_tag = csi_code if (csi_code and re.match(r"^\d{2}\s+\d{2}", csi_code)) else (tag or csi_code)
            disc = classify_discipline(trade=trade, csi_code=csi_code, tag=tag, description=desc, sheet_no=sample_sh_no)

            # Allocate quantity proportionally across Areas from MeasureBucket -> canvas shapes -> General
            buckets = list(getattr(scope, "measure_by", None) or []) if scope is not None else []
            area_slices: list[dict[str, Any]] = []
            if buckets:
                basis = str(src_line.get("basis") or getattr(est, "basis", "") or "area_sf")
                weights: list[tuple[str, float, str]] = []
                for b in buckets:
                    w = None
                    for field in (basis, "area_sf", "perimeter_lf", "wall_sf", "count", "volume_cy"):
                        val = _finite(getattr(b, field, None))
                        if val is not None and val > 0:
                            w = val
                            break
                    b_floor = normalize_area_name(getattr(b, "floor", ""))
                    b_room = str(getattr(b, "room", "") or "").strip()
                    area_name = b_floor or (cond_shapes[0]["area"] if cond_shapes else "") or "General / Unassigned"
                    weights.append((area_name, w or 1.0, "" if b_room == "Unassigned" else b_room))
                total_w = sum(w for _a, w, _r in weights) or float(len(weights))
                merged_slices: dict[str, dict[str, Any]] = {}
                for area_name, w, rm in weights:
                    sl = merged_slices.setdefault(area_name, {"area": area_name, "weight": 0.0, "rooms": set(), "sheets": set()})
                    sl["weight"] += w / total_w
                    if rm:
                        sl["rooms"].add(rm)
                for cs in cond_shapes:
                    if cs["area"] in merged_slices and cs["sheet_label"]:
                        merged_slices[cs["area"]]["sheets"].add(cs["sheet_label"])
                area_slices = [
                    {"area": a, "frac": sl["weight"], "rooms": sorted(sl["rooms"]), "sheets": sorted(sl["sheets"])}
                    for a, sl in merged_slices.items()
                ]
            elif cond_shapes:
                weights_sh: dict[str, dict[str, Any]] = {}
                total_w = 0.0
                for cs in cond_shapes:
                    w = abs(float(cs["qty"] or 0.0)) or 1.0
                    total_w += w
                    sl = weights_sh.setdefault(cs["area"], {"weight": 0.0, "rooms": set(), "sheets": set()})
                    sl["weight"] += w
                    if cs["room"]:
                        sl["rooms"].add(cs["room"])
                    if cs["sheet_label"]:
                        sl["sheets"].add(cs["sheet_label"])
                area_slices = [
                    {"area": a, "frac": sl["weight"] / (total_w or 1.0), "rooms": sorted(sl["rooms"]), "sheets": sorted(sl["sheets"])}
                    for a, sl in weights_sh.items()
                ]
            else:
                area_slices = [{"area": "General / Unassigned", "frac": 1.0, "rooms": [], "sheets": []}]

            # Pair primary material and primary labor for same scope_item + unit (or arch tag + unit)
            if scope_ref:
                pair_k = f"{scope_ref}:{unit_out}:{tag}"
            elif tag and disc == "architectural":
                pair_k = f"tag:{unit_out}:{tag.upper()}"
            else:
                pair_k = ""
            note_txt = str(src_line.get("qty_note") or getattr(est, "qty_note", "") or "")
            cond_thick = next((cs.get("thickness_mm") for cs in cond_shapes if cs.get("thickness_mm")), None)
            cond_vol_total = sum(float(cs.get("volume_m3") or 0.0) for cs in cond_shapes)
            for sl, sl_qty in _allocate_area_quantities(qty_out, area_slices, unit_out):
                sl_vol = round(cond_vol_total * sl["frac"], 6) if (cond_vol_total > 0 and not is_lab) else None
                _emit_item(
                    disc=disc,
                    area=sl["area"],
                    description=desc,
                    tag=spec_tag,
                    qty=sl_qty,
                    unit=unit_out,
                    base_mat=base_mat,
                    base_lab=base_lab,
                    sheets=sl["sheets"],
                    rooms=sl["rooms"],
                    note=note_txt,
                    pair_key=pair_k,
                    is_labor=is_lab,
                    thickness_mm=cond_thick if sl_vol else None,
                    volume_m3=sl_vol,
                )

    # ── Source 2: Uncommitted Takeoff Canvas Conditions & Shapes ───────────────
    for cid, cond in conds_raw.items():
        tag = str(cond.get("finish_tag") or cond.get("tag") or "").strip()
        if cid in covered_cond_ids or (tag and (tag in covered_tags or tag.upper() in rebar_covered_tags)):
            continue
        cond_shapes = shapes_by_cond.get(cid) or []
        if not cond_shapes:
            continue

        trade = str(cond.get("trade") or pkg_trades.get(str(cond.get("work_package_id") or ""), "") or "")
        csi = str(cond.get("mep_csi_code") or "")
        desc = str(cond.get("name") or cond.get("description") or tag or "Takeoff item")

        # If the condition has explicit buildup rows (such as pushed MEP items or custom assemblies), emit them per area share
        buildups = [b for b in (cond.get("buildup") or []) if isinstance(b, Mapping)]
        if buildups:
            total_area_qty = sum(abs(float(cs["qty"] or 0.0)) for cs in cond_shapes) or float(len(cond_shapes))
            by_area_sh: dict[str, dict[str, Any]] = {}
            for cs in cond_shapes:
                sl = by_area_sh.setdefault(
                    cs["area"],
                    {"qty": 0.0, "sheets": set(), "rooms": set(), "sheet_no": cs["sheet_no"], "thick_mm": None, "vol": 0.0},
                )
                sl["qty"] += float(cs["qty"] or 0.0)
                if sl["thick_mm"] is None and cs.get("thickness_mm"):
                    sl["thick_mm"] = cs["thickness_mm"]
                if cs.get("volume_m3"):
                    sl["vol"] += float(cs["volume_m3"])
                if cs["sheet_label"]:
                    sl["sheets"].add(cs["sheet_label"])
                if cs["room"]:
                    sl["rooms"].add(cs["room"])
            buildup_slices = [
                {
                    "area": area,
                    "frac": (abs(sl["qty"]) / total_area_qty) if total_area_qty else (1.0 / len(by_area_sh)),
                    "qty": sl["qty"],
                    "vol": sl["vol"],
                    "thick_mm": sl["thick_mm"],
                    "sheets": sorted(sl["sheets"]),
                    "rooms": sorted(sl["rooms"]),
                }
                for area, sl in by_area_sh.items()
            ]
            for b in buildups:
                b_desc = str(b.get("item") or desc)
                b_role = str(b.get("role") or "material")
                b_cat = str(b.get("cost_category") or "")
                is_lab = _is_labor_line(b_role, b_cat)
                b_unit = _nice_unit(str(b.get("unit") or cond_shapes[0]["unit"]), resolved_units)
                explicit_qty = _finite(b.get("qty"))
                b_mat, b_lab = _costbook_unit_cost(b.get("cost_item_ref"), book_by_key, units_system=resolved_units, target_unit=b_unit)
                disc = classify_discipline(trade=trade, csi_code=csi, tag=tag, description=b_desc, sheet_no=cond_shapes[0]["sheet_no"])
                keep_vol = not is_lab and (b_role == "finish" or len(buildups) == 1)
                alloc_rows = (
                    _allocate_area_quantities(explicit_qty, buildup_slices, b_unit)
                    if explicit_qty
                    else [(sl, round(float(sl["qty"]), 4)) for sl in buildup_slices]
                )
                for sl, item_qty in alloc_rows:
                    sl_vol = round(float(sl["vol"]), 6) if (keep_vol and sl["vol"] > 0) else None
                    _emit_item(
                        disc=disc,
                        area=sl["area"],
                        description=b_desc,
                        tag=csi or tag,
                        qty=item_qty,
                        unit=b_unit,
                        base_mat=(None if is_lab else b_mat),
                        base_lab=(b_lab if is_lab else None),
                        sheets=sl["sheets"],
                        rooms=sl["rooms"],
                        note=str(b.get("qty_note") or ""),
                        pair_key=f"buildup:{cid}:{b_unit}:{tag}",
                        is_labor=is_lab,
                        thickness_mm=(sl["thick_mm"] if sl_vol else None),
                        volume_m3=sl_vol,
                    )
            continue

        # Direct geometry takeoff condition (1 condition -> 1 BOQ line per area)
        b_mat, b_lab = _costbook_unit_cost(cond.get("cost_item_ref"), book_by_key, units_system=resolved_units, target_unit=cond_shapes[0]["unit"])
        for cs in cond_shapes:
            if cs["qty"] == 0:
                continue
            _emit_item(
                disc=cs["disc"],
                area=cs["area"],
                description=desc,
                tag=csi or tag,
                qty=cs["qty"],
                unit=cs["unit"],
                base_mat=b_mat,
                base_lab=b_lab,
                sheets=[cs["sheet_label"]] if cs["sheet_label"] else (),
                rooms=[cs["room"]] if cs["room"] else (),
                thickness_mm=cs.get("thickness_mm"),
                volume_m3=cs.get("volume_m3"),
            )

    # ── Source 3: Solved iSystem MEP Model (deduplicated against Source 1/2) ─
    try:
        import mep_api
        import mep_estimating_bridge as bridge

        mep_rec = mep_api._read_model(project_id)
        if mep_rec is not None:
            mechx = mep_rec.get("mechx") or {}
            has_content = bool(
                (mechx.get("network") or {}).get("edges")
                or (mechx.get("network") or {}).get("nodes")
                or (mechx.get("tanks"))
                or (mechx.get("electrical") or {}).get("panels")
                or (mechx.get("electrical") or {}).get("circuits")
            )
            if has_content:
                doc = mep_api._document(project_id, mep_rec)
                solve_result = mep_api._solve_doc(doc)
                bom_rows = bridge.extract_bom_rows(solve_result)
                mep_costbook = bridge._costbook_lookup_by_price_key()
                floors_list = [str(getattr(f, "name", "") or "").strip() for f in (getattr(doc, "floors", None) or [])]
                single_floor = normalize_area_name(floors_list[0]) if len(floors_list) == 1 and floors_list[0] else ""

                for row in bom_rows:
                    pkey = str(row.get("price_key") or "")
                    if pkey and pkey in covered_mep_keys:
                        continue
                    csi_code = str(row.get("csi_code") or "")
                    item_desc = str(row.get("item") or pkey)
                    unit = _nice_unit(str(row.get("unit") or "EA"), resolved_units)
                    qty = float(row.get("qty") or 0.0)
                    prov = row.get("provenance") if isinstance(row.get("provenance"), Mapping) else {}
                    spec_obj = bridge.DISCIPLINES.get(csi_code)
                    trade_hint = spec_obj.trade if spec_obj else ""
                    disc = classify_discipline(trade=trade_hint, csi_code=csi_code, tag=pkey, description=item_desc)

                    # Area inference for MEP BOM lines
                    prov_floor = normalize_area_name(str(prov.get("floor") or prov.get("variant") or ""))
                    cat_str = str(prov.get("category") or "").lower()
                    is_central_plant = (
                        cat_str in ("equipment", "electrical_switchboard", "electrical_panel")
                        or any(k in item_desc.lower() for k in ("switchboard", "panelboard", "mdp", "lvmdp", "transformer", "genset", "pump", "tank", "ahu", "chiller", "cooling tower", "facp"))
                    )
                    area = prov_floor or single_floor or ("Main Equipment / Common" if is_central_plant else "General / Unassigned")

                    cb_row = mep_costbook.get(pkey)
                    base_mat = _finite(cb_row.get("unit_cost")) if isinstance(cb_row, Mapping) and str(cb_row.get("category") or "").lower() != "labor" else None
                    base_lab = _finite(cb_row.get("unit_cost")) if isinstance(cb_row, Mapping) and str(cb_row.get("category") or "").lower() == "labor" else None

                    _emit_item(
                        disc=disc,
                        area=area,
                        description=item_desc,
                        tag=csi_code or pkey,
                        qty=qty,
                        unit=unit,
                        base_mat=base_mat,
                        base_lab=base_lab,
                        note=str(row.get("how") or ""),
                    )
                    audit_rows.append({
                        "discipline": _DISC_MAP[disc][1],
                        "area": area,
                        "room": "",
                        "sheet": "",
                        "tag": csi_code or pkey,
                        "description": item_desc,
                        "measure": "mep solved bom",
                        "qty": qty,
                        "unit": unit,
                        "source": "isystem_mep",
                        "ref_id": pkey,
                    })
    except Exception as exc:  # noqa: BLE001 — broken/partial MEP model must never block takeoff BOQ export
        log.warning("boq_export: could not extract MEP model BOM for %s: %s", project_id, exc)

    # ── Pair matching material + labor lines & Rollup within (disc, area) ───
    # Step A: Pair Estimate material & labor rows sharing non-empty pair_key within the same (disc, area)
    paired_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    unpaired: list[dict[str, Any]] = []
    for it in raw_items:
        pk = it.get("pair_key") or ""
        if pk:
            paired_groups.setdefault((it["disc"], it["area"], pk), []).append(it)
        else:
            unpaired.append(it)

    merged_stage: list[dict[str, Any]] = list(unpaired)
    for (_d, _a, _pk), grp in paired_groups.items():
        mats = [g for g in grp if not g.get("is_labor")]
        labs = [g for g in grp if g.get("is_labor")]
        if len(mats) == 1 and len(labs) == 1:
            m_row, l_row = dict(mats[0]), labs[0]
            m_qty = float(m_row["qty"])
            l_qty = float(l_row["qty"])
            qty_compat = (
                (l_qty > 0 and 0.98 * l_qty <= m_qty <= 1.25 * l_qty)
                or abs(m_qty - l_qty) <= max(0.05, 0.25 * max(abs(m_qty), abs(l_qty)))
            )
            if qty_compat:
                if l_qty > 0:
                    m_row["qty"] = l_qty
                    if m_row["base_mat"] is not None:
                        m_row["base_mat"] = round(float(m_row["base_mat"]) * (m_qty / l_qty), 4)
                    if m_qty > l_qty * 1.005:
                        waste_pct = ((m_qty / l_qty) - 1.0) * 100.0
                        waste_note = f"Gross mat. qty: {m_qty:.2f} {m_row['unit']} (+{waste_pct:.1f}% waste)"
                        if waste_note not in m_row["note"]:
                            m_row["note"] = "; ".join(x for x in (m_row["note"], waste_note) if x)
                m_row["base_lab"] = l_row["base_lab"]
                m_row["sheets"] = list(dict.fromkeys([*m_row["sheets"], *l_row["sheets"]]))
                m_row["rooms"] = list(dict.fromkeys([*m_row["rooms"], *l_row["rooms"]]))
                if l_row["note"] and l_row["note"] not in m_row["note"]:
                    m_row["note"] = "; ".join(x for x in (m_row["note"], l_row["note"]) if x)
                merged_stage.append(m_row)
                continue
        merged_stage.extend(grp)

    # Step B: Roll up identical items within the same (disc, area)
    disciplines_out: dict[str, dict[str, Any]] = {}
    for it in merged_stage:
        disc = it["disc"]
        area = it["area"]
        d_bucket = disciplines_out.setdefault(disc, {
            "key": disc,
            "sheet_name": _DISC_MAP[disc][0],
            "title": _DISC_MAP[disc][1],
            "areas": {},
        })
        a_bucket = d_bucket["areas"].setdefault(area, {})
        rkey = (it["description"].lower(), it["tag"].lower(), it["unit"].lower())
        existing = a_bucket.get(rkey)
        if existing is None:
            a_bucket[rkey] = {
                "description": it["description"],
                "tag": it["tag"],
                "qty": float(it["qty"]),
                "unit": it["unit"],
                "base_mat": it["base_mat"],
                "base_lab": it["base_lab"],
                "_mat_w": float(it["qty"]) if it["base_mat"] is not None else 0.0,
                "_lab_w": float(it["qty"]) if it["base_lab"] is not None else 0.0,
                "sheets": list(dict.fromkeys(it["sheets"])),
                "rooms": list(dict.fromkeys(it["rooms"])),
                "notes": [it["note"]] if it["note"] else [],
                "rebar_link": dict(it["rebar_link"]) if it.get("rebar_link") else None,
                "thickness_mm": it.get("thickness_mm"),
                "volume_m3": float(it["volume_m3"]) if it.get("volume_m3") else 0.0,
                "group_key": it.get("group_key") or "",
                "group_title": it.get("group_title") or "",
                "group_tag": it.get("group_tag") or "",
            }
        else:
            add_q = float(it["qty"])
            new_q = existing["qty"] + add_q
            if it["base_mat"] is not None:
                if existing["base_mat"] is None:
                    existing["base_mat"] = it["base_mat"]
                    existing["_mat_w"] = add_q
                else:
                    w0, w1 = existing["_mat_w"], add_q
                    if (w0 + w1) > 0:
                        existing["base_mat"] = round((existing["base_mat"] * w0 + it["base_mat"] * w1) / (w0 + w1), 4)
                    existing["_mat_w"] = w0 + w1
            if it["base_lab"] is not None:
                if existing["base_lab"] is None:
                    existing["base_lab"] = it["base_lab"]
                    existing["_lab_w"] = add_q
                else:
                    w0, w1 = existing["_lab_w"], add_q
                    if (w0 + w1) > 0:
                        existing["base_lab"] = round((existing["base_lab"] * w0 + it["base_lab"] * w1) / (w0 + w1), 4)
                    existing["_lab_w"] = w0 + w1
            existing["qty"] = new_q
            if it.get("volume_m3"):
                existing["volume_m3"] = round(float(existing.get("volume_m3") or 0.0) + float(it["volume_m3"]), 6)
            if existing.get("thickness_mm") is None and it.get("thickness_mm") is not None:
                existing["thickness_mm"] = it["thickness_mm"]
            if existing.get("rebar_link") and it.get("rebar_link"):
                existing["rebar_link"]["area_qty"] = round(
                    float(existing["rebar_link"].get("area_qty") or 0.0)
                    + float(it["rebar_link"].get("area_qty") or 0.0),
                    4,
                )
            for s in it["sheets"]:
                if s and s not in existing["sheets"]:
                    existing["sheets"].append(s)
            for r in it["rooms"]:
                if r and r not in existing["rooms"]:
                    existing["rooms"].append(r)
            if it["note"] and it["note"] not in existing["notes"]:
                existing["notes"].append(it["note"])

    # Sort disciplines, areas, and build final Remarks string
    ordered_disciplines: list[dict[str, Any]] = []
    for disc_key, _tab, _title in DISCIPLINES:
        d_bucket = disciplines_out.get(disc_key)
        if not d_bucket:
            continue
        sorted_areas: list[dict[str, Any]] = []
        for area_name in sorted(d_bucket["areas"].keys(), key=area_sort_key):
            rows_dict = d_bucket["areas"][area_name]
            area_items: list[dict[str, Any]] = []
            for row in rows_dict.values():
                if round(row["qty"], 4) == 0 and row["base_mat"] is None and row["base_lab"] is None:
                    continue
                remarks_parts: list[str] = []
                if row["sheets"]:
                    remarks_parts.append("Sheet: " + ", ".join(row["sheets"][:6]) + ("…" if len(row["sheets"]) > 6 else ""))
                if row["rooms"]:
                    remarks_parts.append("Room: " + ", ".join(row["rooms"][:6]) + ("…" if len(row["rooms"]) > 6 else ""))
                if row.get("thickness_mm") and float(row["thickness_mm"]) > 0 and row.get("volume_m3") and float(row["volume_m3"]) > 0:
                    vol_f = float(row["volume_m3"])
                    vol_s = f"{vol_f:.4f}" if abs(vol_f) < 1.0 else f"{vol_f:.3f}"
                    remarks_parts.append(f"t={float(row['thickness_mm']):g} mm · Vol: {vol_s} m³")
                elif row.get("volume_m3") and float(row["volume_m3"]) > 0:
                    vol_f = float(row["volume_m3"])
                    vol_s = f"{vol_f:.4f}" if abs(vol_f) < 1.0 else f"{vol_f:.3f}"
                    remarks_parts.append(f"Vol: {vol_s} m³")
                if row["notes"]:
                    remarks_parts.append("; ".join(row["notes"][:2]))
                item_payload: dict[str, Any] = {
                    "description": row["description"],
                    "tag": row["tag"],
                    "qty": round(float(row["qty"]), 4),
                    "unit": row["unit"],
                    "base_mat": round(float(row["base_mat"]), 4) if row["base_mat"] is not None else None,
                    "base_lab": round(float(row["base_lab"]), 4) if row["base_lab"] is not None else None,
                    "remarks": " · ".join(remarks_parts),
                }
                if row.get("thickness_mm") and float(row["thickness_mm"]) > 0:
                    item_payload["thickness_mm"] = round(float(row["thickness_mm"]), 2)
                if row.get("volume_m3") and float(row["volume_m3"]) > 0:
                    item_payload["volume_m3"] = round(float(row["volume_m3"]), 6)
                if row.get("rebar_link"):
                    item_payload["rebar_link"] = row["rebar_link"]
                if row.get("group_key"):
                    item_payload["group_key"] = row["group_key"]
                    item_payload["group_title"] = row.get("group_title") or row["tag"]
                    item_payload["group_tag"] = row.get("group_tag") or row["tag"]
                area_items.append(item_payload)
            if area_items:
                sorted_areas.append({"name": area_name, "items": area_items})
        if sorted_areas:
            ordered_disciplines.append({
                "key": disc_key,
                "sheet_name": d_bucket["sheet_name"],
                "title": d_bucket["title"],
                "areas": sorted_areas,
            })

    audit_rows.sort(key=lambda r: (r["discipline"], area_sort_key(r["area"]), r["sheet"], r["description"]))

    return {
        "schema": "ibk.boq_export.v1",
        "project_id": project_id,
        "project_name": str(record.get("name") or project_id),
        "project_address": str(record.get("address") or ""),
        "client_name": str(record.get("client") or record.get("gc_name") or ""),
        "prepared_by": str(comp_settings.get("company_name") or "IBK-openBIM"),
        "date": date.today().isoformat(),
        "currency": currency,
        "units": resolved_units,
        "material_margin_pct": float(mat_margin_pct),
        "labor_margin_pct": float(lab_margin_pct),
        "vat_pct": float(vat_pct),
        "disciplines": ordered_disciplines,
        "rebar_schedule": rebar_data,
        "audit_rows": audit_rows if include_audit else [],
    }


def empty_reason(data: Mapping[str, Any]) -> str:
    if any(d.get("areas") for d in (data.get("disciplines") or [])) or ((data.get("rebar_schedule") or {}).get("members")):
        return ""
    return "the project has no takeoff shapes, estimate lines, or MEP items yet"


# ── Excel Workbook Rendering ──────────────────────────────────────────────────

def _text_cell(ws, row: int, col: int, value: Any) -> Any:
    text = csv_export.xml_safe("" if value is None else str(value))
    cell = ws.cell(row=row, column=col, value=text)
    cell.data_type = "s"
    return cell


def _money_format(currency: str) -> str:
    sym = display_format.currency_symbol(currency).replace('"', "'")
    return f'"{sym}"#,##0.00;[Red]-"{sym}"#,##0.00;"-"'


def _print_setup(ws, *, print_area: str, title_rows: str | None = None, landscape: bool = True) -> None:
    ws.print_area = print_area
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.page_margins.top = ws.page_margins.bottom = 0.5
    if title_rows:
        ws.print_title_rows = title_rows


def _format_cached_val(val: Any) -> tuple[str | None, str]:
    if isinstance(val, str):
        return ("str", csv_export.xml_safe(val))
    try:
        f = float(val or 0.0)
    except (TypeError, ValueError):
        f = 0.0
    if not math.isfinite(f) or abs(f) < 1e-12:
        return (None, "0")
    s = f"{f:.10f}".rstrip("0").rstrip(".")
    return (None, s or "0")


def _formula_cell(
    ws: Any,
    row: int,
    col: int,
    formula: str,
    cached_val: Any,
    cached_map: dict[str, dict[str, tuple[str | None, str]]],
) -> Any:
    cell = ws.cell(row=row, column=col, value=formula)
    cached_map.setdefault(ws.title, {})[cell.coordinate] = _format_cached_val(cached_val)
    return cell


def _inject_cached_formula_values(
    xlsx_bytes: bytes,
    cached_map: Mapping[str, Mapping[str, tuple[str | None, str]]],
) -> bytes:
    """Populate OOXML ``<v>`` cached results on formula cells so Protected View, previewers,
    and ``openpyxl(..., data_only=True)`` display computed numbers while keeping live formulas."""
    if not cached_map:
        return xlsx_bytes

    NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
    ET.register_namespace("", NS_MAIN)
    ET.register_namespace("r", NS_REL)

    in_buf = io.BytesIO(xlsx_bytes)
    out_buf = io.BytesIO()
    with zipfile.ZipFile(in_buf, "r") as zin:
        # Map sheet title -> xl/worksheets/sheetN.xml via workbook.xml + workbook.xml.rels
        rel_targets: dict[str, str] = {}
        try:
            rels_root = ET.fromstring(zin.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root.findall(f"{{{NS_PKG_REL}}}Relationship"):
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target") or ""
                if rid and target:
                    norm = target.lstrip("/")
                    if not norm.startswith("xl/"):
                        norm = f"xl/{norm}"
                    rel_targets[rid] = norm
        except KeyError:
            pass

        path_to_cache: dict[str, Mapping[str, tuple[str | None, str]]] = {}
        try:
            wb_root = ET.fromstring(zin.read("xl/workbook.xml"))
            for sh in wb_root.findall(f".//{{{NS_MAIN}}}sheet"):
                name = sh.attrib.get("name") or ""
                rid = sh.attrib.get(f"{{{NS_REL}}}id") or ""
                target = rel_targets.get(rid)
                if name in cached_map and cached_map[name] and target:
                    path_to_cache[target] = cached_map[name]
        except KeyError:
            pass

        with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                raw = zin.read(item.filename)
                sheet_cache = path_to_cache.get(item.filename)
                if sheet_cache:
                    root = ET.fromstring(raw)
                    c_tag = f"{{{NS_MAIN}}}c"
                    f_tag = f"{{{NS_MAIN}}}f"
                    v_tag = f"{{{NS_MAIN}}}v"
                    for c_el in root.iter(c_tag):
                        coord = c_el.attrib.get("r")
                        if not coord or coord not in sheet_cache:
                            continue
                        f_el = c_el.find(f_tag)
                        if f_el is None:
                            continue
                        val_type, val_str = sheet_cache[coord]
                        if val_type == "str":
                            c_el.set("t", "str")
                        elif "t" in c_el.attrib:
                            del c_el.attrib["t"]
                        v_el = c_el.find(v_tag)
                        if v_el is None:
                            v_el = ET.Element(v_tag)
                            children = list(c_el)
                            f_idx = children.index(f_el)
                            c_el.insert(f_idx + 1, v_el)
                        v_el.text = val_str
                    raw = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                zout.writestr(item, raw)

    return out_buf.getvalue()


def xlsx(data: Mapping[str, Any], *, include_audit: bool = False) -> bytes:
    """Render standardized multi-tab BOQ workbook as ``.xlsx`` bytes."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.pagebreak import Break
    import watermark

    wb = Workbook()
    ws_sum = wb.active
    ws_sum.title = "SUMMARY"
    ws_sum.views.sheetView[0].showGridLines = True

    currency = str(data.get("currency") or "USD")
    money_fmt = _money_format(currency)
    qty_fmt = "#,##0.00"
    pct_fmt = "0.0%"

    navy = "1B365D"
    slate = "334E68"
    sec_fill = PatternFill("solid", fgColor="DCE6F2")
    grp_fill = PatternFill("solid", fgColor="F8FAFC")
    hdr_fill = PatternFill("solid", fgColor=navy)
    sub_fill = PatternFill("solid", fgColor="EEF2F8")
    tot_fill = PatternFill("solid", fgColor="D0DEEE")
    input_fill = PatternFill("solid", fgColor="FFF3B0")

    thin = Side(style="thin", color="CBD5E1")
    med_navy = Side(style="medium", color=navy)
    double_navy = Side(style="double", color=navy)

    border_data = Border(left=thin, right=thin, top=thin, bottom=thin)
    border_sub = Border(top=thin, bottom=med_navy, left=thin, right=thin)
    border_tot = Border(top=med_navy, bottom=double_navy, left=thin, right=thin)
    border_hdr = Border(left=thin, right=thin, top=med_navy, bottom=med_navy)

    f_banner = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    f_hdr = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    f_lbl = Font(name="Calibri", size=10, bold=True, color=slate)
    f_val = Font(name="Calibri", size=10, color="0F172A")
    f_sec = Font(name="Calibri", size=10, bold=True, color=navy)
    f_sub = Font(name="Calibri", size=10, bold=True, color="0F172A")
    f_tot = Font(name="Calibri", size=11, bold=True, color=navy)
    f_note = Font(name="Calibri", size=8, italic=True, color="475569")

    # ── Render Discipline Tabs First to Know Each Sheet's Total Row ───────────
    cached_map: dict[str, dict[str, tuple[str | None, str]]] = {}
    mat_frac = float(data.get("material_margin_pct") or 0.0) / 100.0
    lab_frac = float(data.get("labor_margin_pct") or 0.0) / 100.0
    vat_frac = float(data.get("vat_pct") or 0.0) / 100.0

    rebar_sched = data.get("rebar_schedule") if isinstance(data.get("rebar_schedule"), Mapping) else {}
    rebar_members = [m for m in (rebar_sched.get("members") or []) if isinstance(m, Mapping)]
    rb_waste_frac = float((rebar_sched.get("settings") or {}).get("waste_pct", 5.0)) / 100.0
    lc_thick_mm_xlsx = float(
        (rebar_sched.get("lean_concrete") or {}).get(
            "thickness_mm",
            (rebar_sched.get("settings") or {}).get("lean_concrete_thickness_mm", 50.0),
        )
    )
    exc_clr_xlsx = float((rebar_sched.get("settings") or {}).get("excavation_clearance_m", 0.20))
    rebar_row_by_code: dict[str, int] = {
        str(m.get("code") or "").strip().upper(): 9 + i
        for i, m in enumerate(rebar_members)
        if str(m.get("code") or "").strip()
    }
    rebar_factors_by_code: dict[str, dict[str, float]] = {}
    for m in rebar_members:
        mcode = str(m.get("code") or "").strip().upper()
        if not mcode:
            continue
        mm = m.get("metrics") or {}
        net_u = float(mm.get("net_kg_per_unit") or 0.0)
        lh_u = float(mm.get("lap_hook_kg_per_unit") or 0.0)
        if net_u == 0.0 and lh_u == 0.0 and float(m.get("rebar_kg_per_unit") or 0.0) > 0.0:
            net_u = round(float(m["rebar_kg_per_unit"]) / (1.0 + rb_waste_frac), 3)
        rebar_factors_by_code[mcode] = {
            "J": round((net_u + lh_u) * (1.0 + rb_waste_frac), 3),
            "K": float(mm.get("concrete_unit_m3") or m.get("concrete_m3_per_unit") or 0.0),
            "L": float(mm.get("formwork_unit_m2") or m.get("formwork_m2_per_unit") or 0.0),
        }
    summary_links: list[dict[str, Any]] = []
    disciplines = list(data.get("disciplines") or [])

    for idx, disc in enumerate(disciplines, start=1):
        tab_name = str(disc["sheet_name"])[:31]
        ws = wb.create_sheet(title=tab_name)
        ws.sheet_properties.outlinePr.summaryBelow = True
        ws.sheet_properties.outlinePr.summaryRight = True

        # Row 1: Banner (A1:J1 merged so it stays inside client print area)
        ws.merge_cells("A1:J1")
        _text_cell(ws, 1, 1, f"{idx:02d}. {str(disc['title']).upper()}").font = f_banner
        for c in range(1, 11):
            ws.cell(row=1, column=c).fill = hdr_fill
        ws.row_dimensions[1].height = 26

        # Row 2: Project metadata + live references to SUMMARY margins
        _text_cell(ws, 2, 1, "Project:").font = f_lbl
        ws.merge_cells("B2:E2")
        _text_cell(ws, 2, 2, data.get("project_name") or "").font = f_val
        _text_cell(ws, 2, 6, "Material Margin:").font = f_lbl
        c_m = _formula_cell(ws, 2, 7, "=SUMMARY!$C$8", round(mat_frac, 6), cached_map)
        c_m.number_format = pct_fmt
        c_m.font = f_sub
        _text_cell(ws, 2, 8, "Labor Margin:").font = f_lbl
        c_l = _formula_cell(ws, 2, 9, "=SUMMARY!$C$9", round(lab_frac, 6), cached_map)
        c_l.number_format = pct_fmt
        c_l.font = f_sub
        c_cur = _formula_cell(ws, 2, 10, "=SUMMARY!$F$3", currency, cached_map)
        c_cur.font = f_lbl
        c_cur.alignment = Alignment(horizontal="right")

        # Row 3: Guidance note
        ws.merge_cells("A3:J3")
        _text_cell(
            ws,
            3,
            1,
            "Rates pull dynamically from SUMMARY margins (Material Rate = K/(1-Mat%), Install Rate = L/(1-Lab%)). Expand columns K:L to enter/edit base costs.",
        ).font = f_note

        # Row 5: Column headers A5:L5 (12 columns; K:L at end collapsed)
        headers = (
            "No.", "Description", "Spec / Tag", "Qty", "Unit",
            "Material Rate", "Install Rate", "Unit Rate", "Total Price",
            "Remarks", "Base Material Cost", "Base Labor Cost",
        )
        ws.row_dimensions[5].height = 24
        for c, title in enumerate(headers, start=1):
            cell = _text_cell(ws, 5, c, title)
            cell.font = f_hdr
            cell.fill = hdr_fill
            cell.border = border_hdr
            cell.alignment = Alignment(
                horizontal="center" if c in (1, 5) else ("right" if c in (4, 6, 7, 8, 9, 11, 12) else "left"),
                vertical="center",
                wrap_text=True,
            )

        widths = {
            "A": 8, "B": 42, "C": 15, "D": 12, "E": 8,
            "F": 16, "G": 16, "H": 16, "I": 18, "J": 28,
            "K": 17, "L": 17,
        }
        for col_letter, w in widths.items():
            ws.column_dimensions[col_letter].width = w

        # Collapse Base Material Cost (K) & Base Labor Cost (L) at the end
        ws.column_dimensions.group("K", "L", outline_level=1, hidden=True)
        for col_letter in ("K", "L"):
            ws.column_dimensions[col_letter].outlineLevel = 1
            ws.column_dimensions[col_letter].hidden = True

        ws.freeze_panes = "A6"

        r = 6
        subtotal_rows: list[int] = []
        sub_mat_vals: list[float] = []
        sub_lab_vals: list[float] = []
        sub_tot_vals: list[float] = []

        for a_idx, area in enumerate(disc.get("areas") or []):
            sec_letter = get_column_letter(a_idx + 1) if a_idx < 26 else str(a_idx + 1)
            # Area section header row
            _text_cell(ws, r, 1, f"{sec_letter}.").font = f_sec
            _text_cell(ws, r, 2, str(area["name"]).upper()).font = f_sec
            for c in range(1, 13):
                cell = ws.cell(row=r, column=c)
                cell.fill = sec_fill
                cell.border = border_data
            ws.cell(row=r, column=1).alignment = Alignment(horizontal="center", vertical="center")
            ws.row_dimensions[r].height = 20
            r += 1

            first_item_row = r
            area_mat_sum = 0.0
            area_lab_sum = 0.0
            area_tot_sum = 0.0
            item_no = 0
            active_group = ""
            for item in (area.get("items") or []):
                gkey = str(item.get("group_key") or "")
                if gkey:
                    if gkey != active_group:
                        active_group = gkey
                        item_no += 1
                        # Parent member header row (Cols D..I & K..L left strictly None so SUMPRODUCT/SUM stay clean)
                        c_pno = _text_cell(ws, r, 1, f"{sec_letter}.{item_no}")
                        c_pno.alignment = Alignment(horizontal="center", vertical="center")
                        c_pdesc = _text_cell(ws, r, 2, str(item.get("group_title") or item["tag"]))
                        c_pdesc.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
                        c_ptag = _text_cell(ws, r, 3, str(item.get("group_tag") or item["tag"]))
                        c_ptag.alignment = Alignment(horizontal="left", vertical="center")
                        c_prem = _text_cell(ws, r, 10, item["remarks"])
                        c_prem.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
                        for c in range(1, 13):
                            cell = ws.cell(row=r, column=c)
                            cell.fill = grp_fill
                            cell.border = border_data
                            cell.font = f_note if c == 10 else f_sub
                        ws.row_dimensions[r].height = 20
                        r += 1
                else:
                    active_group = ""
                    item_no += 1

                if not gkey:
                    _text_cell(ws, r, 1, f"{sec_letter}.{item_no}").alignment = Alignment(horizontal="center", vertical="top")
                c_desc = _text_cell(ws, r, 2, item["description"])
                c_desc.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True, indent=(1 if gkey else 0))
                _text_cell(ws, r, 3, item["tag"]).alignment = Alignment(horizontal="left", vertical="top")

                rlink = item.get("rebar_link") if isinstance(item.get("rebar_link"), Mapping) else None
                qty_num: float = float(item["qty"])
                qty_formula: str | None = None
                if rlink:
                    rb_code = str(rlink.get("code") or "").strip().upper()
                    rb_sr = rebar_row_by_code.get(rb_code)
                    rb_metric = str(rlink.get("metric") or "")
                    rb_area_q = float(rlink.get("area_qty") or 0.0)
                    if rb_metric == "lean_concrete":
                        fp_u = float(rlink.get("footprint_unit") or 0.0)
                        if rebar_members and rb_area_q > 0 and fp_u > 0:
                            qty_formula = f"=ROUND({rb_area_q:.4f}*{fp_u:.6f}*(REBAR_SCHEDULE!$C$2/1000),2)"
                            qty_num = round(rb_area_q * fp_u * (lc_thick_mm_xlsx / 1000.0), 2)
                    elif rb_metric == "excavation":
                        ek = str(rlink.get("exc_kind") or "footing")
                        ew = float(rlink.get("w_m") or 0.0)
                        el = float(rlink.get("l_m") or 1.0)
                        ed = float(rlink.get("depth_m") or 0.0)
                        if rebar_members and rb_area_q > 0 and ew > 0 and ed > 0:
                            if ek == "footing":
                                qty_formula = f"=ROUND({rb_area_q:.4f}*({ew:.4f}+2*REBAR_SCHEDULE!$C$7)*({el:.4f}+2*REBAR_SCHEDULE!$C$7)*{ed:.3f},2)"
                                qty_num = round(rb_area_q * (ew + 2.0 * exc_clr_xlsx) * (el + 2.0 * exc_clr_xlsx) * ed, 2)
                            else:
                                qty_formula = f"=ROUND({rb_area_q:.4f}*({ew:.4f}+2*REBAR_SCHEDULE!$C$7)*{ed:.3f},2)"
                                qty_num = round(rb_area_q * (ew + 2.0 * exc_clr_xlsx) * ed, 2)
                    elif rb_metric == "drilling":
                        du = float(rlink.get("drill_unit") or 1.0)
                        if rb_area_q > 0 and du > 0:
                            if abs(du - 1.0) < 1e-6:
                                qty_formula = f"=ROUND({rb_area_q:.4f},2)"
                            else:
                                qty_formula = f"=ROUND({rb_area_q:.4f}*{du:.4f},2)"
                            qty_num = round(rb_area_q * du, 2)
                    else:
                        rb_col = {"rebar": "J", "concrete": "K", "formwork": "L"}.get(rb_metric, "")
                        if rb_sr and rb_col and rb_area_q > 0:
                            qty_formula = f"=ROUND({rb_area_q:.4f}*REBAR_SCHEDULE!{rb_col}{rb_sr},2)"
                            rb_fac = (rebar_factors_by_code.get(rb_code) or {}).get(rb_col)
                            if rb_fac is not None:
                                qty_num = round(rb_area_q * rb_fac, 2)
                if qty_formula is not None:
                    c_qty = _formula_cell(ws, r, 4, qty_formula, qty_num, cached_map)
                else:
                    c_qty = ws.cell(row=r, column=4, value=qty_num)
                c_qty.number_format = qty_fmt
                c_qty.alignment = Alignment(horizontal="right", vertical="top")

                _text_cell(ws, r, 5, item["unit"]).alignment = Alignment(horizontal="center", vertical="top")

                bm_val = item["base_mat"]
                bl_val = item["base_lab"]
                mr_num = (
                    round(float(bm_val) / (1.0 - mat_frac), 2)
                    if isinstance(bm_val, (int, float)) and not isinstance(bm_val, bool) and mat_frac < 1.0
                    else 0.0
                )
                lr_num = (
                    round(float(bl_val) / (1.0 - lab_frac), 2)
                    if isinstance(bl_val, (int, float)) and not isinstance(bl_val, bool) and lab_frac < 1.0
                    else 0.0
                )
                ur_num = round(mr_num + lr_num, 2)
                tot_num = round(qty_num * ur_num, 2)
                area_mat_sum += qty_num * mr_num
                area_lab_sum += qty_num * lr_num
                area_tot_sum += tot_num

                # Client-facing sold rates computed from editable SUMMARY margins & K/L base costs
                c_mr = _formula_cell(ws, r, 6, f"=IF(ISNUMBER(K{r}),IF(SUMMARY!$C$8<1,ROUND(K{r}/(1-SUMMARY!$C$8),2),0),0)", mr_num, cached_map)
                c_mr.number_format = money_fmt
                c_mr.alignment = Alignment(horizontal="right", vertical="top")

                c_lr = _formula_cell(ws, r, 7, f"=IF(ISNUMBER(L{r}),IF(SUMMARY!$C$9<1,ROUND(L{r}/(1-SUMMARY!$C$9),2),0),0)", lr_num, cached_map)
                c_lr.number_format = money_fmt
                c_lr.alignment = Alignment(horizontal="right", vertical="top")

                c_ur = _formula_cell(ws, r, 8, f"=F{r}+G{r}", ur_num, cached_map)
                c_ur.number_format = money_fmt
                c_ur.alignment = Alignment(horizontal="right", vertical="top")

                c_tot = _formula_cell(ws, r, 9, f"=ROUND(D{r}*H{r},2)", tot_num, cached_map)
                c_tot.number_format = money_fmt
                c_tot.alignment = Alignment(horizontal="right", vertical="top")

                if not gkey:
                    c_rem = _text_cell(ws, r, 10, item["remarks"])
                    c_rem.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

                # Collapsed yellow base cost input cells at columns K & L
                c_bm = ws.cell(row=r, column=11, value=bm_val)
                c_bm.number_format = money_fmt
                c_bm.fill = input_fill
                c_bm.alignment = Alignment(horizontal="right", vertical="top")

                c_bl = ws.cell(row=r, column=12, value=bl_val)
                c_bl.number_format = money_fmt
                c_bl.fill = input_fill
                c_bl.alignment = Alignment(horizontal="right", vertical="top")

                for c in range(1, 13):
                    cell = ws.cell(row=r, column=c)
                    cell.font = f_val
                    cell.border = border_data
                r += 1

            last_item_row = r - 1
            if last_item_row >= first_item_row:
                sm_v = round(area_mat_sum, 2)
                sl_v = round(area_lab_sum, 2)
                st_v = round(area_tot_sum, 2)
                _text_cell(ws, r, 2, f"Subtotal — {area['name']}").font = f_sub
                c_sm = _formula_cell(ws, r, 6, f"=ROUND(SUMPRODUCT(D{first_item_row}:D{last_item_row},F{first_item_row}:F{last_item_row}),2)", sm_v, cached_map)
                c_sm.number_format = money_fmt
                c_sl = _formula_cell(ws, r, 7, f"=ROUND(SUMPRODUCT(D{first_item_row}:D{last_item_row},G{first_item_row}:G{last_item_row}),2)", sl_v, cached_map)
                c_sl.number_format = money_fmt
                c_st = _formula_cell(ws, r, 9, f"=SUM(I{first_item_row}:I{last_item_row})", st_v, cached_map)
                c_st.number_format = money_fmt
                for c in range(1, 13):
                    cell = ws.cell(row=r, column=c)
                    cell.font = f_sub
                    cell.fill = sub_fill
                    cell.border = border_sub
                ws.row_dimensions[r].height = 20
                subtotal_rows.append(r)
                sub_mat_vals.append(sm_v)
                sub_lab_vals.append(sl_v)
                sub_tot_vals.append(st_v)
                r += 1

        # Discipline Total Row
        disc_total_row = r
        disc_mat_total = round(sum(sub_mat_vals), 2)
        disc_lab_total = round(sum(sub_lab_vals), 2)
        disc_tot_total = round(sum(sub_tot_vals), 2)
        _text_cell(ws, disc_total_row, 2, f"TOTAL — {str(disc['title']).upper()}").font = f_tot
        if subtotal_rows:
            mat_refs = ",".join(f"F{sr}" for sr in subtotal_rows)
            lab_refs = ",".join(f"G{sr}" for sr in subtotal_rows)
            tot_refs = ",".join(f"I{sr}" for sr in subtotal_rows)
            c_tm = _formula_cell(ws, disc_total_row, 6, f"=SUM({mat_refs})", disc_mat_total, cached_map)
            c_tl = _formula_cell(ws, disc_total_row, 7, f"=SUM({lab_refs})", disc_lab_total, cached_map)
            c_tt = _formula_cell(ws, disc_total_row, 9, f"=SUM({tot_refs})", disc_tot_total, cached_map)
        else:
            c_tm = ws.cell(row=disc_total_row, column=6, value=0)
            c_tl = ws.cell(row=disc_total_row, column=7, value=0)
            c_tt = ws.cell(row=disc_total_row, column=9, value=0)
        for cell in (c_tm, c_tl, c_tt):
            cell.number_format = money_fmt
        for c in range(1, 13):
            cell = ws.cell(row=disc_total_row, column=c)
            cell.font = f_tot
            cell.fill = tot_fill
            cell.border = border_tot
        ws.row_dimensions[disc_total_row].height = 22

        # Print Area locked strictly to A1:J<end> (never prints base cost columns K:L)
        _print_setup(ws, print_area=f"A1:J{disc_total_row}", title_rows="5:5", landscape=True)

        summary_links.append({
            "no": idx,
            "title": disc["title"],
            "sheet_name": tab_name,
            "total_row": disc_total_row,
            "mat_total": disc_mat_total,
            "lab_total": disc_lab_total,
            "tot_total": disc_tot_total,
        })

    # ── Render Executive SUMMARY Sheet ────────────────────────────────────────
    sum_widths = {"A": 8, "B": 36, "C": 22, "D": 20, "E": 20, "F": 22, "G": 14}
    for col_letter, w in sum_widths.items():
        ws_sum.column_dimensions[col_letter].width = w

    ws_sum.merge_cells("A1:G1")
    _text_cell(ws_sum, 1, 1, "BILL OF QUANTITIES — EXECUTIVE SUMMARY").font = f_banner
    for c in range(1, 8):
        ws_sum.cell(row=1, column=c).fill = hdr_fill
    ws_sum.row_dimensions[1].height = 28

    meta_left = [
        ("Project Name:", data.get("project_name") or ""),
        ("Project Address:", data.get("project_address") or ""),
        ("Client / Owner:", data.get("client_name") or ""),
        ("Prepared By:", data.get("prepared_by") or ""),
    ]
    meta_right = [
        ("Date:", data.get("date") or ""),
        ("Currency:", currency),
        ("Units:", "Metric (m, m², m³)" if data.get("units") == "metric" else "Imperial (LF, SF, CY)"),
        ("Source:", "IBK-openBIM Standardized BOQ"),
    ]
    for offset, ((l_lbl, l_val), (r_lbl, r_val)) in enumerate(zip(meta_left, meta_right), start=2):
        _text_cell(ws_sum, offset, 1, l_lbl).font = f_lbl
        ws_sum.merge_cells(start_row=offset, start_column=2, end_row=offset, end_column=4)
        _text_cell(ws_sum, offset, 2, l_val).font = f_val
        _text_cell(ws_sum, offset, 5, r_lbl).font = f_lbl
        ws_sum.merge_cells(start_row=offset, start_column=6, end_row=offset, end_column=7)
        _text_cell(ws_sum, offset, 6, r_val).font = f_val

    # Row 7-9: 2 Editable Gross Margin Input Cells ($C$8 & $C$9)
    ws_sum.merge_cells("A7:G7")
    c_m_hdr = _text_cell(ws_sum, 7, 1, "PRICING MARGINS (GROSS MARGIN — EDIT YELLOW CELLS TO UPDATE ALL DISCIPLINE SHEETS)")
    c_m_hdr.font = f_sec
    for c in range(1, 8):
        ws_sum.cell(row=7, column=c).fill = sec_fill
        ws_sum.cell(row=7, column=c).border = border_data

    mat_frac = float(data.get("material_margin_pct") or 0.0) / 100.0
    lab_frac = float(data.get("labor_margin_pct") or 0.0) / 100.0

    for row_idx, label, frac, hint in (
        (8, "Material Margin (%)", mat_frac, "Applies to Base Material Cost across all sheets: Rate = Base / (1 - Margin%)"),
        (9, "Labor / Install Margin (%)", lab_frac, "Applies to Base Labor Cost across all sheets: Rate = Base / (1 - Margin%)"),
    ):
        ws_sum.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=2)
        _text_cell(ws_sum, row_idx, 1, label).font = f_sub
        inp = ws_sum.cell(row=row_idx, column=3, value=round(frac, 6))
        inp.number_format = pct_fmt
        inp.fill = input_fill
        inp.font = f_tot
        inp.alignment = Alignment(horizontal="right", vertical="center")
        inp.border = border_data
        ws_sum.merge_cells(start_row=row_idx, start_column=4, end_row=row_idx, end_column=7)
        _text_cell(ws_sum, row_idx, 4, hint).font = f_note

    # Row 11: Summary Recapitulation Headers
    sum_headers = ("No.", "Discipline", "Sheet", "Material Total", "Install Total", "Total Price", "% of Total")
    ws_sum.row_dimensions[11].height = 24
    for c, h in enumerate(sum_headers, start=1):
        cell = _text_cell(ws_sum, 11, c, h)
        cell.font = f_hdr
        cell.fill = hdr_fill
        cell.border = border_hdr
        cell.alignment = Alignment(horizontal="center" if c in (1, 3) else ("right" if c >= 4 else "left"), vertical="center")

    first_disc_row = 12
    n_disc = len(summary_links)
    sub_row = first_disc_row + max(1, n_disc)
    vat_row = sub_row + 1
    grand_row = sub_row + 2
    grand_sub_mat = round(sum(float(lk.get("mat_total") or 0.0) for lk in summary_links), 2)
    grand_sub_lab = round(sum(float(lk.get("lab_total") or 0.0) for lk in summary_links), 2)
    grand_sub_tot = round(sum(float(lk.get("tot_total") or 0.0) for lk in summary_links), 2)

    if summary_links:
        for i, link in enumerate(summary_links):
            rr = first_disc_row + i
            tr = link["total_row"]
            sn = link["sheet_name"]
            lk_mat = float(link.get("mat_total") or 0.0)
            lk_lab = float(link.get("lab_total") or 0.0)
            lk_tot = float(link.get("tot_total") or 0.0)
            lk_pct = (lk_tot / grand_sub_tot) if grand_sub_tot > 0 else 0.0
            ws_sum.cell(row=rr, column=1, value=link["no"]).alignment = Alignment(horizontal="center")
            _text_cell(ws_sum, rr, 2, link["title"])
            _text_cell(ws_sum, rr, 3, sn).alignment = Alignment(horizontal="center")

            c_dm = _formula_cell(ws_sum, rr, 4, f"='{sn}'!F{tr}", lk_mat, cached_map)
            c_dl = _formula_cell(ws_sum, rr, 5, f"='{sn}'!G{tr}", lk_lab, cached_map)
            c_dt = _formula_cell(ws_sum, rr, 6, f"='{sn}'!I{tr}", lk_tot, cached_map)
            c_dp = _formula_cell(ws_sum, rr, 7, f"=IF($F${sub_row}>0,F{rr}/$F${sub_row},0)", lk_pct, cached_map)
            for c_num in (c_dm, c_dl, c_dt):
                c_num.number_format = money_fmt
                c_num.alignment = Alignment(horizontal="right")
            c_dp.number_format = pct_fmt
            c_dp.alignment = Alignment(horizontal="right")
            for c in range(1, 8):
                ws_sum.cell(row=rr, column=c).font = f_val
                ws_sum.cell(row=rr, column=c).border = border_data
    else:
        _text_cell(ws_sum, first_disc_row, 2, "No takeoff / BOQ items recorded yet").font = f_note
        for c in range(1, 8):
            ws_sum.cell(row=first_disc_row, column=c).border = border_data

    # Subtotal row
    _text_cell(ws_sum, sub_row, 2, "SUBTOTAL (BEFORE VAT)")
    if summary_links:
        last_disc_row = first_disc_row + len(summary_links) - 1
        _formula_cell(ws_sum, sub_row, 4, f"=SUM(D{first_disc_row}:D{last_disc_row})", grand_sub_mat, cached_map).number_format = money_fmt
        _formula_cell(ws_sum, sub_row, 5, f"=SUM(E{first_disc_row}:E{last_disc_row})", grand_sub_lab, cached_map).number_format = money_fmt
        _formula_cell(ws_sum, sub_row, 6, f"=SUM(F{first_disc_row}:F{last_disc_row})", grand_sub_tot, cached_map).number_format = money_fmt
    else:
        for col_i in (4, 5, 6):
            ws_sum.cell(row=sub_row, column=col_i, value=0).number_format = money_fmt
    c_spct = _formula_cell(ws_sum, sub_row, 7, f"=IF(F{sub_row}>0,1,0)", 1.0 if grand_sub_tot > 0 else 0.0, cached_map)
    c_spct.number_format = pct_fmt
    for c in range(1, 8):
        cell = ws_sum.cell(row=sub_row, column=c)
        cell.font = f_sub
        cell.fill = sub_fill
        cell.border = border_sub

    # VAT row
    vat_amt = round(grand_sub_tot * vat_frac, 2)
    _text_cell(ws_sum, vat_row, 2, "VAT (%)")
    c_vr = ws_sum.cell(row=vat_row, column=5, value=round(vat_frac, 6))
    c_vr.number_format = pct_fmt
    c_vr.fill = input_fill
    c_vr.alignment = Alignment(horizontal="right")
    c_va = _formula_cell(ws_sum, vat_row, 6, f"=ROUND(F{sub_row}*E{vat_row},2)", vat_amt, cached_map)
    c_va.number_format = money_fmt
    c_va.alignment = Alignment(horizontal="right")
    for c in range(1, 8):
        ws_sum.cell(row=vat_row, column=c).font = f_sub
        ws_sum.cell(row=vat_row, column=c).border = border_data

    # Grand Total row
    grand_tot = round(grand_sub_tot + vat_amt, 2)
    _text_cell(ws_sum, grand_row, 2, "GRAND TOTAL")
    c_gt = _formula_cell(ws_sum, grand_row, 6, f"=F{sub_row}+F{vat_row}", grand_tot, cached_map)
    c_gt.number_format = money_fmt
    c_gt.alignment = Alignment(horizontal="right")
    for c in range(1, 8):
        cell = ws_sum.cell(row=grand_row, column=c)
        cell.font = f_tot
        cell.fill = tot_fill
        cell.border = border_tot
    ws_sum.row_dimensions[grand_row].height = 24

    ws_sum.freeze_panes = "A12"
    _print_setup(ws_sum, print_area=f"A1:G{grand_row + 1}", title_rows="11:11", landscape=True)

    # ── Structural Rebar Schedule Tab (live-linked from 01_STRUCTURAL) ──────
    if rebar_members:
        ws_rb = wb.create_sheet(title="REBAR_SCHEDULE")
        rb_settings = dict(rebar_sched.get("settings") or {})

        ws_rb.merge_cells("A1:O1")
        _text_cell(ws_rb, 1, 1, "STRUCTURAL REINFORCEMENT SCHEDULE (REBAR FACTORS & BAR SUMMARY)").font = f_banner
        for c in range(1, 16):
            ws_rb.cell(row=1, column=c).fill = hdr_fill
        ws_rb.row_dimensions[1].height = 26

        assumptions = [
            (2, "Lean Concrete Thickness (mm):", float(lc_thick_mm_xlsx), "0.0", "Editable yellow cell: updates Lean Concrete / Lantai Kerja (LC) volume across ground floor, basement, and substructure items in 01_STRUCTURAL."),
            (3, "Lap Splice Length (× d):", float(rb_settings.get("lap_d", 40.0)), "0.0", "Used in longitudinal splice allowance per stock bar length (default 40d)."),
            (4, "Stock Bar Length (m):", float(rb_settings.get("stock_length_m", 12.0)), "0.0", "Standard bar delivery length used to estimate stock bar counts and lap frequency."),
            (5, "Cutting Waste Allowance (%):", float(rb_settings.get("waste_pct", 5.0)) / 100.0, pct_fmt, "Editable yellow cell: updates every member's Rebar Factor (Col J) and flows live into 01_STRUCTURAL."),
            (6, "135° Stirrup Hook (× d):", float(rb_settings.get("hook_d", 10.0)), "0.0", "Seismic hook bend allowance per closed hoop/crosstie end (min 75 mm each side)."),
            (7, "Excavation Clearance / Side (m):", exc_clr_xlsx, "0.00", "Editable yellow cell: working space per side around footings & tie beams for Soil Excavation (Galian Tanah) in 01_STRUCTURAL."),
        ]
        for ar, lbl, val, num_fmt, hint in assumptions:
            ws_rb.merge_cells(start_row=ar, start_column=1, end_row=ar, end_column=2)
            _text_cell(ws_rb, ar, 1, lbl).font = f_lbl
            c_in = ws_rb.cell(row=ar, column=3, value=val)
            c_in.number_format = num_fmt
            c_in.fill = input_fill
            c_in.font = f_tot
            c_in.alignment = Alignment(horizontal="right", vertical="center")
            c_in.border = border_data
            ws_rb.merge_cells(start_row=ar, start_column=4, end_row=ar, end_column=15)
            _text_cell(ws_rb, ar, 4, hint).font = f_note

        rb_headers = (
            "Code", "Type", "Member Name", "Dimensions (mm)", "Concrete Grade",
            "Reinforcement Spec", "Basis", "Net Steel (kg/u)", "Laps & Hooks (kg/u)",
            "Rebar Factor (kg/u)", "Concrete (m³/u)", "Formwork (m²/u)",
            "Steel Ratio (kg/m³)", "Measured Qty", "Total Rebar (kg)",
        )
        ws_rb.row_dimensions[8].height = 26
        for c, title in enumerate(rb_headers, start=1):
            cell = _text_cell(ws_rb, 8, c, title)
            cell.font = f_hdr
            cell.fill = hdr_fill
            cell.border = border_hdr
            cell.alignment = Alignment(
                horizontal="center" if c in (1, 7) else ("right" if c >= 8 else "left"),
                vertical="center",
                wrap_text=True,
            )

        rb_widths = {
            "A": 10, "B": 18, "C": 28, "D": 18, "E": 19, "F": 38, "G": 9,
            "H": 15, "I": 17, "J": 17, "K": 15, "L": 15, "M": 17, "N": 14, "O": 18,
        }
        for col_letter, w in rb_widths.items():
            ws_rb.column_dimensions[col_letter].width = w

        type_labels = {
            "column": "Column",
            "beam": "Beam",
            "tie_beam": "Tie Beam / Sloof",
            "footing": "Footing / Pile Cap",
            "slab": "Concrete Slab",
            "bored_pile": "Bored / Strauss Pile",
            "driven_pile": "Precast Mini / Spun Pile",
        }
        rb_tot_rebar_sum = 0.0
        rb_stock_len = float(rb_settings.get("stock_length_m", 12.0))
        for idx_m, mem in enumerate(rebar_members):
            rb_r = 9 + idx_m
            m_metrics = mem.get("metrics") or {}
            mtype = str(mem.get("type") or "").strip().lower()
            b_mm = int(round(float(mem.get("width_mm") or 0)))
            h_mm = int(round(float(mem.get("depth_mm") or 0)))
            ln_mm = int(round(float(mem.get("length_mm") or 0)))
            t_mm = int(round(float(mem.get("thickness_mm") or 0)))
            dia_mm = int(round(float(mem.get("diameter_mm") or 0)))
            pile_len_m = float(mem.get("pile_length_m") or 0.0)
            if mtype == "footing":
                dims_txt = f"{b_mm}×{ln_mm or b_mm}×{h_mm}"
            elif mtype == "slab":
                dims_txt = f"t={t_mm or h_mm}"
            elif mtype == "bored_pile":
                dims_txt = f"Ø{dia_mm or b_mm}" + (f" × L={pile_len_m:g}m" if pile_len_m > 0 else "")
            elif mtype == "driven_pile":
                if dia_mm > 0:
                    dims_txt = f"Ø{dia_mm}" + (f" × L={pile_len_m:g}m" if pile_len_m > 0 else "")
                else:
                    dims_txt = f"{b_mm}×{h_mm or b_mm}" + (f" × L={pile_len_m:g}m" if pile_len_m > 0 else "")
            else:
                dims_txt = f"{b_mm}×{h_mm}"

            spec_txt = str(mem.get("spec_summary") or "")
            if mtype == "footing" and m_metrics.get("rebar_kg_per_m2"):
                spec_txt = f"{spec_txt} [{float(m_metrics['rebar_kg_per_m2']):.2f} kg/m²]".strip()

            _text_cell(ws_rb, rb_r, 1, mem.get("code") or "").alignment = Alignment(horizontal="center", vertical="top")
            _text_cell(ws_rb, rb_r, 2, type_labels.get(mtype, mtype.title())).alignment = Alignment(horizontal="left", vertical="top")
            c_mn = _text_cell(ws_rb, rb_r, 3, mem.get("name") or "")
            c_mn.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            _text_cell(ws_rb, rb_r, 4, dims_txt).alignment = Alignment(horizontal="left", vertical="top")
            _text_cell(ws_rb, rb_r, 5, mem.get("concrete_grade") or "").alignment = Alignment(horizontal="left", vertical="top")
            c_sp = _text_cell(ws_rb, rb_r, 6, spec_txt)
            c_sp.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            _text_cell(ws_rb, rb_r, 7, m_metrics.get("basis_unit") or mem.get("basis") or "m").alignment = Alignment(horizontal="center", vertical="top")

            net_kg_u = float(m_metrics.get("net_kg_per_unit") or 0.0)
            lh_kg_u = float(m_metrics.get("lap_hook_kg_per_unit") or 0.0)
            if net_kg_u == 0.0 and lh_kg_u == 0.0 and float(mem.get("rebar_kg_per_unit") or 0.0) > 0.0:
                net_kg_u = round(float(mem["rebar_kg_per_unit"]) / (1.0 + rb_waste_frac), 3)
            fac_kg_u = round((net_kg_u + lh_kg_u) * (1.0 + rb_waste_frac), 3)
            conc_u = float(m_metrics.get("concrete_unit_m3") or mem.get("concrete_m3_per_unit") or 0.0)
            form_u = float(m_metrics.get("formwork_unit_m2") or mem.get("formwork_m2_per_unit") or 0.0)
            ratio_u = round(fac_kg_u / conc_u, 1) if conc_u > 0 else 0.0
            meas_q = float(mem.get("measured_qty") or 0.0)
            tot_rb_kg = round(fac_kg_u * meas_q, 2)
            rb_tot_rebar_sum += tot_rb_kg

            c_net = ws_rb.cell(row=rb_r, column=8, value=net_kg_u)
            c_net.number_format = "#,##0.000"
            c_lh = ws_rb.cell(row=rb_r, column=9, value=lh_kg_u)
            c_lh.number_format = "#,##0.000"
            c_fac = _formula_cell(ws_rb, rb_r, 10, f"=ROUND((H{rb_r}+I{rb_r})*(1+$C$5),3)", fac_kg_u, cached_map)
            c_fac.number_format = "#,##0.000"
            c_con = ws_rb.cell(row=rb_r, column=11, value=conc_u)
            c_con.number_format = "#,##0.000"
            c_frm = ws_rb.cell(row=rb_r, column=12, value=form_u)
            c_frm.number_format = "#,##0.000"
            c_rat = _formula_cell(ws_rb, rb_r, 13, f"=IF(K{rb_r}>0,ROUND(J{rb_r}/K{rb_r},1),0)", ratio_u, cached_map)
            c_rat.number_format = "#,##0.0"
            c_mq = ws_rb.cell(row=rb_r, column=14, value=meas_q)
            c_mq.number_format = qty_fmt
            c_tot_rb = _formula_cell(ws_rb, rb_r, 15, f"=ROUND(J{rb_r}*N{rb_r},2)", tot_rb_kg, cached_map)
            c_tot_rb.number_format = qty_fmt

            for c_num in (c_net, c_lh, c_fac, c_con, c_frm, c_rat, c_mq, c_tot_rb):
                c_num.alignment = Alignment(horizontal="right", vertical="top")
            for c in range(1, 16):
                cell = ws_rb.cell(row=rb_r, column=c)
                cell.font = f_val
                cell.border = border_data

        last_mem_row = 8 + len(rebar_members)
        rb_tot_row = last_mem_row + 1
        _text_cell(ws_rb, rb_tot_row, 3, "TOTAL STRUCTURAL REINFORCEMENT").font = f_tot
        c_sum_rb = _formula_cell(ws_rb, rb_tot_row, 15, f"=SUM(O9:O{last_mem_row})", round(rb_tot_rebar_sum, 2), cached_map)
        c_sum_rb.number_format = qty_fmt
        c_sum_rb.alignment = Alignment(horizontal="right", vertical="center")
        for c in range(1, 16):
            cell = ws_rb.cell(row=rb_tot_row, column=c)
            cell.font = f_tot
            cell.fill = tot_fill
            cell.border = border_tot
        ws_rb.row_dimensions[rb_tot_row].height = 22

        # Bottom table: Summary by Bar Diameter
        dia_banner_r = rb_tot_row + 2
        ws_rb.merge_cells(start_row=dia_banner_r, start_column=1, end_row=dia_banner_r, end_column=7)
        _text_cell(ws_rb, dia_banner_r, 1, "SUMMARY BY BAR DIAMETER").font = f_sec
        for c in range(1, 8):
            ws_rb.cell(row=dia_banner_r, column=c).fill = sec_fill
            ws_rb.cell(row=dia_banner_r, column=c).border = border_data

        dia_hdr_r = dia_banner_r + 1
        dia_headers = (
            "Bar Size", "Diameter (mm)", "Unit Weight (kg/m)",
            "Total Length (m)", "Est. Stock Bars", "Total Weight (kg)", "Total Weight (ton)",
        )
        for c, title in enumerate(dia_headers, start=1):
            cell = _text_cell(ws_rb, dia_hdr_r, c, title)
            cell.font = f_hdr
            cell.fill = hdr_fill
            cell.border = border_hdr
            cell.alignment = Alignment(horizontal="center" if c == 1 else "right", vertical="center", wrap_text=True)

        dia_rows = list((rebar_sched.get("totals") or {}).get("by_diameter") or [])
        dia_first_r = dia_hdr_r + 1
        if dia_rows:
            dia_kg_sum = 0.0
            dia_ton_sum = 0.0
            for d_i, dr_item in enumerate(dia_rows):
                dr = dia_first_r + d_i
                d_len = float(dr_item.get("total_length_m") or 0.0)
                d_kg = float(dr_item.get("total_kg") or 0.0)
                d_bars = math.ceil(d_len / rb_stock_len) if rb_stock_len > 0 else 0
                d_ton = round(d_kg / 1000.0, 3)
                dia_kg_sum += d_kg
                dia_ton_sum += d_ton
                _text_cell(ws_rb, dr, 1, dr_item.get("label") or "").alignment = Alignment(horizontal="center")
                c_dmm = ws_rb.cell(row=dr, column=2, value=float(dr_item.get("dia_mm") or 0.0))
                c_dmm.number_format = "0.0#"
                c_uw = ws_rb.cell(row=dr, column=3, value=float(dr_item.get("unit_weight_kg_per_m") or 0.0))
                c_uw.number_format = "0.000"
                c_dl = ws_rb.cell(row=dr, column=4, value=d_len)
                c_dl.number_format = qty_fmt
                c_sb = _formula_cell(ws_rb, dr, 5, f"=IF($C$4>0,ROUNDUP(D{dr}/$C$4,0),0)", d_bars, cached_map)
                c_sb.number_format = "#,##0"
                c_wk = ws_rb.cell(row=dr, column=6, value=d_kg)
                c_wk.number_format = qty_fmt
                c_wt = _formula_cell(ws_rb, dr, 7, f"=ROUND(F{dr}/1000,3)", d_ton, cached_map)
                c_wt.number_format = "#,##0.000"
                for c_n in (c_dmm, c_uw, c_dl, c_sb, c_wk, c_wt):
                    c_n.alignment = Alignment(horizontal="right")
                for c in range(1, 8):
                    ws_rb.cell(row=dr, column=c).font = f_val
                    ws_rb.cell(row=dr, column=c).border = border_data

            dia_last_r = dia_first_r + len(dia_rows) - 1
            dia_tot_r = dia_last_r + 1
            _text_cell(ws_rb, dia_tot_r, 1, "TOTAL")
            c_df = _formula_cell(ws_rb, dia_tot_r, 6, f"=SUM(F{dia_first_r}:F{dia_last_r})", round(dia_kg_sum, 2), cached_map)
            c_df.number_format = qty_fmt
            c_dg = _formula_cell(ws_rb, dia_tot_r, 7, f"=SUM(G{dia_first_r}:G{dia_last_r})", round(dia_ton_sum, 3), cached_map)
            c_dg.number_format = "#,##0.000"
            for c_n in (c_df, c_dg):
                c_n.alignment = Alignment(horizontal="right")
            for c in range(1, 8):
                cell = ws_rb.cell(row=dia_tot_r, column=c)
                cell.font = f_tot
                cell.fill = tot_fill
                cell.border = border_tot
            end_rb_row = dia_tot_r
        else:
            _text_cell(ws_rb, dia_first_r, 1, "No measured rebar quantities yet.").font = f_note
            end_rb_row = dia_first_r

        ws_rb.freeze_panes = "A9"
        _print_setup(ws_rb, print_area=f"A1:O{end_rb_row}", title_rows="8:8", landscape=True)

    # ── Optional Trailing Measurement Audit Tab ───────────────────────────────
    if include_audit:
        ws_aud = wb.create_sheet(title="Measurement_Audit")
        audit_headers = (
            "Discipline", "Area", "Room", "Sheet", "Spec / Tag",
            "Description", "Measure", "Net Qty", "Unit",
            "Thickness (mm)", "Volume (m³)", "Source", "Ref ID",
        )
        for c, title in enumerate(audit_headers, start=1):
            cell = _text_cell(ws_aud, 1, c, title)
            cell.font = f_hdr
            cell.fill = hdr_fill
            cell.border = border_hdr
        aud_widths = {
            "A": 26, "B": 20, "C": 18, "D": 14, "E": 15, "F": 38, "G": 14,
            "H": 12, "I": 8, "J": 15, "K": 15, "L": 15, "M": 24,
        }
        for col_letter, w in aud_widths.items():
            ws_aud.column_dimensions[col_letter].width = w

        a_rows = list(data.get("audit_rows") or [])
        for r_i, ar in enumerate(a_rows, start=2):
            _text_cell(ws_aud, r_i, 1, ar.get("discipline"))
            _text_cell(ws_aud, r_i, 2, ar.get("area"))
            _text_cell(ws_aud, r_i, 3, ar.get("room"))
            _text_cell(ws_aud, r_i, 4, ar.get("sheet"))
            _text_cell(ws_aud, r_i, 5, ar.get("tag"))
            _text_cell(ws_aud, r_i, 6, ar.get("description"))
            _text_cell(ws_aud, r_i, 7, ar.get("measure"))
            c_aq = ws_aud.cell(row=r_i, column=8, value=float(ar.get("qty") or 0.0))
            c_aq.number_format = qty_fmt
            _text_cell(ws_aud, r_i, 9, ar.get("unit"))
            t_mm = _finite(ar.get("thickness_mm"))
            c_tm = ws_aud.cell(row=r_i, column=10, value=(float(t_mm) if (t_mm is not None and t_mm > 0) else None))
            if t_mm is not None and t_mm > 0:
                c_tm.number_format = "#,##0.#"
                c_tm.alignment = Alignment(horizontal="right")
            v_m3 = _finite(ar.get("volume_m3"))
            c_vm = ws_aud.cell(row=r_i, column=11, value=(float(v_m3) if (v_m3 is not None and v_m3 > 0) else None))
            if v_m3 is not None and v_m3 > 0:
                c_vm.number_format = "#,##0.000"
                c_vm.alignment = Alignment(horizontal="right")
            _text_cell(ws_aud, r_i, 12, ar.get("source"))
            _text_cell(ws_aud, r_i, 13, ar.get("ref_id"))
            for c in range(1, 14):
                ws_aud.cell(row=r_i, column=c).border = border_data
                ws_aud.cell(row=r_i, column=c).font = f_val

        ws_aud.freeze_panes = "A2"
        ws_aud.auto_filter.ref = f"A1:M{max(1, 1 + len(a_rows))}"
        _print_setup(ws_aud, print_area=f"A1:M{max(1, 1 + len(a_rows))}", title_rows="1:1", landscape=True)

    # Stamp footer watermark in-memory directly on Workbook (never re-loads bytes, preserving column outline grouping)
    watermark.stamp_xlsx(wb)

    buf = io.BytesIO()
    wb.save(buf)
    return _inject_cached_formula_values(buf.getvalue(), cached_map)
