"""Structural Reinforced-Concrete Rebar Details engine, kg/m & kg/m² calculator, AI Vision extractor, and Canvas sync.

Supports full reinforced-concrete scope:
  - column     (basis: m)   — main longitudinal bars + 135° seismic stirrups/crossties (confine & mid zones)
  - beam       (basis: m)   — top/bottom support (tumpuan) + mid-span (lapangan) + side web bars + stirrups
  - tie_beam   (basis: m)   — ground/tie beams / sloof (side formwork by default, top/bot + stirrups)
  - footing    (basis: ea)  — isolated footings & pile caps (bottom/top X+Y mats + perimeter ties, plus kg/m² factor)
  - slab       (basis: m²)  — bottom/top X+Y bars or wiremesh (M6..M12), plus concrete m³/m² & formwork m²/m²
  - bored_pile (basis: m)   — cast-in-place bored/strauss piles (longitudinal bars + helical spiral, drilling m', concrete m³, no formwork)
  - driven_pile(basis: m)   — precast mini/spun/driven piles (supply & driving m', zero site rebar/concrete/formwork)

Uses ISO / SNI standard steel unit weight ``w = 0.00616537558 * d^2`` kg/m, explicit ``40d`` lap splices
per ``12m`` stock bar, ``135°`` hooks (`2 * max(hook_d * d, 75 mm)`), and editable cutting waste % (default 5%).
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

import store
from project_lock import project_write_lock

log = logging.getLogger("spline.rebar_details")

SCHEMA_VERSION = "ibk.rebar_details.v1"
STORAGE_FILENAME = "structural_rebar.json"

STEEL_CONST_KG_PER_MM2_M = math.pi * 7850.0 / 4.0 / 1_000_000.0  # 0.006165375582...

VALID_MEMBER_TYPES: tuple[str, ...] = (
    "column",
    "beam",
    "tie_beam",
    "footing",
    "slab",
    "bored_pile",
    "driven_pile",
)

DEFAULT_SETTINGS: dict[str, Any] = {
    "lap_d": 40.0,
    "stock_length_m": 12.0,
    "waste_pct": 5.0,
    "hook_d": 10.0,
    "cover_column_mm": 40.0,
    "cover_beam_mm": 40.0,
    "cover_tie_beam_mm": 50.0,
    "cover_footing_mm": 75.0,
    "cover_slab_mm": 25.0,
    "cover_bored_pile_mm": 75.0,
    "beam_support_ratio": 0.5,
    "column_confine_ratio": 0.3333,
    "column_splice_per_story": True,
    "beam_anchorage_d": 40.0,
    "beam_default_span_m": 5.0,
    "deduct_joints": False,
    "lean_concrete_thickness_mm": 50.0,
    "excavation_clearance_m": 0.20,
}

# ASTM A615 / Imperial bar #3..#11 nominal metric diameters (mm)
_US_BAR_MM: dict[int, float] = {
    3: 9.525,
    4: 12.7,
    5: 15.875,
    6: 19.05,
    7: 22.225,
    8: 25.4,
    9: 28.65,
    10: 32.26,
    11: 35.81,
}


def bar_unit_weight_kg_per_m(dia_mm: float) -> float:
    """ISO / SNI steel bar theoretical linear weight in kg/m."""
    d = float(dia_mm or 0.0)
    if d <= 0:
        return 0.0
    return STEEL_CONST_KG_PER_MM2_M * (d ** 2)


_LC_KEY_RE = re.compile(r"\b(?:LANTAI\s+KERJA|LEAN\s+CONCRETE|BLINDING\s+CONCRETE)\b", re.I)
_LC_THICK_UNIT_RE = re.compile(r"\b(?:t\s*[=:]?\s*)?(\d{1,3}(?:\.\d+)?)\s*(mm|cm)\b", re.I)
_LC_THICK_BARE_RE = re.compile(r"\b(30|40|50|60|70|75|80|100|120|150)\b")
_LC_GRADE_RE = re.compile(r"\b(K-?\s*(?:100|125|150|175)|B0|fc['’]?\s*(?:10|12|14\.5)\s*MPa)\b", re.I)

_GROUND_AREA_RE = re.compile(
    r"\b(?:FOUNDATION|SUBSTRUCTURE|BASEMENT|SEMI[\s-]*BASEMENT|LOWER\s+GROUND|UPPER\s+GROUND|"
    r"GROUND\s+FLOOR|LANTAI\s+DASAR|LT\.?\s*DASAR|LT\.?\s*UG|LT\.?\s*LG|SOG|SLAB\s+ON\s+GRADE|"
    r"AT\s+GRADE|LEVEL\s*0|FLOOR\s*0|B[1-4]|P\.?UG|P\.?LG|UG|LG|PEDESTAL|PONDASI|TIE\s+BEAM|SLOOF)\b",
    re.I,
)
_ELEVATED_AREA_RE = re.compile(
    r"\b(?:LEVEL\s*[1-9]|LT\.?\s*[1-9]|LANTAI\s*[1-9]|MEZZANINE|MEP|ROOF|ATAP|DAK|PENTHOUSE|"
    r"UPPER\s+FLOOR|TYPICAL\s+FLOOR)\b",
    re.I,
)


def detect_lean_concrete_spec_from_texts(pages: list[tuple[str, str]] | list[str]) -> dict[str, Any]:
    """Detect Lean Concrete / Lantai Kerja (LC) thickness (mm) and grade from structural/arch detail drawings."""
    evidence: list[dict[str, Any]] = []
    detected_mm: list[float] = []
    detected_grade: str = ""

    for idx, item in enumerate(pages or []):
        if isinstance(item, tuple) and len(item) >= 2:
            label, text = str(item[0]), str(item[1] or "")
        else:
            label, text = f"page {idx + 1}", str(item or "")
        if not text:
            continue
        for m in _LC_KEY_RE.finditer(text):
            lo, hi = max(0, m.start() - 80), min(len(text), m.end() + 80)
            window = text[lo:hi]
            thick_mm: float | None = None
            mu = _LC_THICK_UNIT_RE.search(window)
            if mu:
                val = float(mu.group(1))
                unit = mu.group(2).lower()
                mm = val * 10.0 if unit == "cm" else val
                if 30.0 <= mm <= 150.0:
                    thick_mm = round(mm, 1)
            if thick_mm is None:
                # Look for bare mm callout right beside LANTAI KERJA / LEAN CONCRETE (e.g. "50 LANTAI KERJA", "LEAN CONCRETE ELV-1.05 50")
                near_lo, near_hi = max(0, m.start() - 40), min(len(text), m.end() + 40)
                mb = _LC_THICK_BARE_RE.search(text[near_lo:near_hi])
                if mb:
                    thick_mm = float(mb.group(1))
            if not detected_grade:
                mg = _LC_GRADE_RE.search(window)
                if mg:
                    detected_grade = re.sub(r"\s+", " ", mg.group(1)).strip().upper()
            if thick_mm is not None:
                detected_mm.append(thick_mm)
                evidence.append({
                    "page": label,
                    "thickness_mm": thick_mm,
                    "snippet": re.sub(r"\s+", " ", window).strip()[:160],
                })
                break

    if detected_mm:
        # Most frequent detected thickness (ties broken by first seen)
        best_mm = max(dict.fromkeys(detected_mm), key=lambda v: detected_mm.count(v))
        return {
            "thickness_mm": float(best_mm),
            "grade": detected_grade or "K-100 / B0",
            "source": "detail_drawings_detected",
            "evidence": evidence[:6],
        }
    return {
        "thickness_mm": 50.0,
        "grade": detected_grade or "K-100 / B0",
        "source": "standard_default_50mm",
        "evidence": [],
    }


def inspect_project_lean_concrete_spec(project_dir: Path | str) -> dict[str, Any]:
    """Read a project's cached drawing page texts to auto-detect Lean Concrete / Lantai Kerja thickness & grade."""
    pdir = Path(project_dir)
    superseded: set[str] = set()
    proj_json = pdir / "project.json"
    if proj_json.is_file():
        try:
            proj = json.loads(proj_json.read_text(encoding="utf-8"))
            for sf in proj.get("source_files") or []:
                if isinstance(sf, dict) and sf.get("superseded_by") and sf.get("name"):
                    superseded.add(str(sf["name"]).lower())
        except Exception:
            pass

    pages: list[tuple[str, str]] = []
    pt_dir = pdir / "index" / "page_texts"
    if pt_dir.is_dir():
        for jf in sorted(pt_dir.glob("*.json")):
            pdf_name = jf.name.split(".pdf.")[0] + ".pdf" if ".pdf." in jf.name else jf.stem
            if pdf_name.lower() in superseded:
                continue
            try:
                raw = json.loads(jf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(raw, list):
                for idx, txt in enumerate(raw):
                    if isinstance(txt, str) and txt.strip():
                        pages.append((f"{pdf_name} p.{idx + 1}", txt))
    return detect_lean_concrete_spec_from_texts(pages)


def is_ground_or_basement_area(area_name: str, sheets: Iterable[str] = ()) -> bool:
    """True when an area/sheet represents ground floor, basement, or substructure (eligible for Lean Concrete)."""
    area_s = str(area_name or "").strip()
    if area_s:
        if _GROUND_AREA_RE.search(area_s):
            return True
        if _ELEVATED_AREA_RE.search(area_s):
            return False
    for sh in sheets or ():
        sh_s = str(sh or "").strip()
        if sh_s and _GROUND_AREA_RE.search(sh_s) and not _ELEVATED_AREA_RE.search(sh_s):
            return True
    return False


def lean_concrete_footprint_unit(
    member: Mapping[str, Any],
    area_name: str,
    sheets: Iterable[str] = (),
) -> float:
    """Ground-contact Lean Concrete footprint area (m²) per member basis unit (ea, m, or m²).

    - Footings & pile caps: always ground-contact -> width * length (m²/ea).
    - Tie beams / sloof: always ground-contact -> width (m²/m).
    - Slabs: ground/basement/substructure only -> 1.0 (m²/m²); 0.0 on elevated floors.
    - Bored piles, driven piles, columns & elevated beams: 0.0.
    """
    mtype = normalize_member_type(member.get("type"), str(member.get("code") or ""), str(member.get("name") or ""))
    if mtype in ("bored_pile", "driven_pile"):
        return 0.0
    if mtype == "footing":
        w_m = _num(member.get("width_mm"), 0.0) / 1000.0
        l_m = (_num(member.get("length_mm"), 0.0) or _num(member.get("width_mm"), 0.0)) / 1000.0
        return round(w_m * l_m, 6) if (w_m > 0 and l_m > 0) else 0.0
    if mtype == "tie_beam":
        w_m = _num(member.get("width_mm"), 0.0) / 1000.0
        return round(w_m, 6) if w_m > 0 else 0.0
    if mtype == "slab":
        return 1.0 if is_ground_or_basement_area(area_name, sheets) else 0.0
    return 0.0


def soil_excavation_params(
    member: Mapping[str, Any],
    *,
    lc_thickness_mm: float = 50.0,
) -> dict[str, Any] | None:
    """Return foundation pit / tie-beam trench excavation geometry for footings and tie beams.

    Applies ONLY to ``footing`` (pile caps / pad footings) and ``tie_beam`` (sloof / ground beams),
    never bored/driven piles, elevated beams, columns, or bulk site cut-and-fill.
    """
    mtype = normalize_member_type(member.get("type"), str(member.get("code") or ""), str(member.get("name") or ""))
    if mtype in ("bored_pile", "driven_pile"):
        return None
    lc_m = max(0.0, float(lc_thickness_mm or 0.0)) / 1000.0
    if mtype == "footing":
        w_m = _num(member.get("width_mm"), 0.0) / 1000.0
        l_m = (_num(member.get("length_mm"), 0.0) or _num(member.get("width_mm"), 0.0)) / 1000.0
        d_m = _num(member.get("depth_mm"), 0.0) / 1000.0
        if w_m <= 0 or l_m <= 0:
            return None
        h_exc = _num(member.get("excavation_depth_m"), 0.0)
        if h_exc <= 0:
            h_exc = round(d_m + lc_m + 0.30, 3)
        return {"kind": "footing", "w_m": round(w_m, 4), "l_m": round(l_m, 4), "depth_m": round(h_exc, 3)}
    if mtype == "tie_beam":
        w_m = _num(member.get("width_mm"), 0.0) / 1000.0
        d_m = _num(member.get("depth_mm"), 0.0) / 1000.0
        if w_m <= 0 or d_m <= 0:
            return None
        h_exc = _num(member.get("excavation_depth_m"), 0.0)
        if h_exc <= 0:
            h_exc = round(d_m + lc_m, 3)
        return {"kind": "tie_beam", "w_m": round(w_m, 4), "l_m": 1.0, "depth_m": round(h_exc, 3)}
    return None


def _num(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def normalize_settings(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = dict(DEFAULT_SETTINGS)
    if not isinstance(raw, Mapping):
        return out
    for k, default_v in DEFAULT_SETTINGS.items():
        if k in raw:
            if isinstance(default_v, bool):
                rv = raw.get(k)
                if isinstance(rv, str):
                    out[k] = rv.strip().lower() not in ("0", "false", "no", "off", "")
                else:
                    out[k] = bool(rv)
                continue
            v = _num(raw.get(k), float(default_v))
            if k in ("stock_length_m", "lap_d", "beam_default_span_m") and v <= 0:
                continue
            if k in ("waste_pct", "beam_anchorage_d", "lean_concrete_thickness_mm", "excavation_clearance_m") and v < 0:
                v = 0.0
            if k in ("beam_support_ratio", "column_confine_ratio"):
                v = max(0.0, min(1.0, v))
            out[k] = round(float(v), 4)
    return out


def normalize_member_type(raw: Any, code: str = "", title: str = "") -> str:
    s = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "kolom": "column", "col": "column", "columns": "column",
        "balok": "beam", "beams": "beam", "girder": "beam",
        "sloof": "tie_beam", "tiebeam": "tie_beam", "tie_beams": "tie_beam", "ground_beam": "tie_beam",
        "pondasi": "footing", "pile_cap": "footing", "pilecap": "footing", "footings": "footing",
        "footplat": "footing", "pad_footing": "footing", "telapak": "footing",
        "pelat": "slab", "plat": "slab", "slabs": "slab", "slab_on_grade": "slab",
        "pile": "bored_pile", "bored_pile": "bored_pile", "borepile": "bored_pile",
        "bore_pile": "bored_pile", "strauss": "bored_pile", "strauss_pile": "bored_pile",
        "straus_pile": "bored_pile", "tiang_bor": "bored_pile",
        "driven_pile": "driven_pile", "mini_pile": "driven_pile", "minipile": "driven_pile",
        "spun_pile": "driven_pile", "pc_pile": "driven_pile", "tiang_pancang": "driven_pile",
        "pancang": "driven_pile",
    }
    s = aliases.get(s, s)
    if s in VALID_MEMBER_TYPES:
        return s
    hint = f"{code} {title}".upper()
    if re.search(r"\b(?:STRAUSS?|BORED\s*PILE|BORE\s*PILE|TIANG\s*BOR)\b", hint):
        return "bored_pile"
    if re.search(r"\b(?:MINI\s*PILE|MINIPILE|SPUN\s*PILE|DRIVEN\s*PILE|TIANG\s*PANCANG|PANCANG)\b", hint):
        return "driven_pile"
    if re.search(r"\bBP(?:\d+|-[A-Z0-9]*)\b", hint) and not re.search(r"\bBALOK\b", hint):
        return "bored_pile"
    if re.search(r"\bMP(?:\d+|-[A-Z0-9]*)\b", hint):
        return "driven_pile"
    if re.search(r"\b(?:TB|SLF|SLOOF)\d*\b", hint):
        return "tie_beam"
    if re.search(r"\b(?:PC|FP|FT|F)\d+\b|PILE\s*CAP|FOOT|PONDASI", hint):
        return "footing"
    if re.search(r"\b(?:PL|S|SL)\d*\b|SLAB|PLAT|PELAT", hint):
        return "slab"
    if re.search(r"\b(?:B|GB|RB|BALOK)\d*\b|BEAM", hint):
        return "beam"
    return "column"


class BarSpecResult(list):
    """List of parsed bar specs that also exposes unrecognized tokens via ``.unparsed`` and ``['unparsed']``."""

    def __init__(self, specs: list[dict[str, Any]] | None = None, unparsed: list[str] | None = None):
        super().__init__(specs or [])
        self.unparsed: list[str] = list(unparsed or [])

    def __getitem__(self, key: Any) -> Any:
        if key == "unparsed":
            return self.unparsed
        if key == "specs":
            return list(self)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key == "unparsed":
            return self.unparsed
        if key == "specs":
            return list(self)
        return default


def parse_bar_spec(text: Any) -> BarSpecResult:
    """Parse structural rebar/stirrup notations into structured dictionaries.

    Supports:
      - Longitudinal: ``12D16``, ``4D19+2D16``, ``2x4D16``, ``6#5``, ``8T20``, ``8Ø16``
      - Stirrups / Spacing: ``Ø10-100/150``, ``P10-100``, ``D13-150``, ``D10-150 T&B``, ``#4 @ 8"``
      - Wiremesh: ``M8-150``, ``M10-150 (2 lapis)``, ``BCR-M8``

    Unrecognized tokens are preserved in ``result.unparsed`` / ``result["unparsed"]``
    instead of being silently dropped.
    """
    raw = str(text or "").strip()
    if not raw or raw in ("-", "—", "none", "None"):
        return BarSpecResult()
    up = raw.upper().replace("∅", "Ø").replace("PHI", "Ø").replace("×", "x").replace("X", "x")
    up = re.sub(r"\s+", " ", up)
    is_tb = bool(re.search(r"\bT\s*[&/+]\s*B\b|\b2\s*LAPIS\b|\bDOUBLE\b|\bTOP\s*(?:AND|&)\s*BOT", up))

    # Strip non-spec tail annotations like "T&B" for parsing
    clean = re.sub(r"\b(?:T\s*[&/+]\s*B|2\s*LAPIS|DOUBLE\s*LAYER|TOP\s*&\s*BOT(?:TOM)?)\b", "", up).strip()
    out: list[dict[str, Any]] = []
    unparsed: list[str] = []

    for part in re.split(r"[+;]", clean):
        p = part.strip()
        if not p:
            continue

        # 1. Wiremesh notation: M8-150 or M8@150 or M8 (defaults spacing 150mm)
        m_mesh = re.match(r"^(?:WIREMESH\s*)?M\s*(\d{1,2}(?:\.\d+)?)\s*(?:[-@/]\s*(\d{2,4}))?", p)
        if m_mesh:
            dia = float(m_mesh.group(1))
            sp = float(m_mesh.group(2) or 150.0)
            out.append({
                "kind": "mesh",
                "count": 1,
                "dia_mm": dia,
                "grade": "M",
                "spacing_mm": sp,
                "end_spacing_mm": sp,
                "mid_spacing_mm": sp,
                "two_layers": is_tb,
            })
            continue

        # 2. US / Imperial spaced bar: #4 @ 8" or #5 @ 150mm or 6-#5
        m_us_sp = re.match(r"^#(\d{1,2})\s*[@-]\s*(\d+(?:\.\d+)?)\s*(?:\"|\bIN\b|MM)?", p)
        if m_us_sp:
            bar_no = int(m_us_sp.group(1))
            dia = _US_BAR_MM.get(bar_no, bar_no * 3.175)
            sp_val = float(m_us_sp.group(2))
            sp_mm = sp_val * 25.4 if ('"' in p or "IN" in p or sp_val < 36) else sp_val
            out.append({
                "kind": "spaced",
                "count": 1,
                "dia_mm": round(dia, 2),
                "grade": f"#{bar_no}",
                "spacing_mm": round(sp_mm, 1),
                "end_spacing_mm": round(sp_mm, 1),
                "mid_spacing_mm": round(sp_mm, 1),
                "two_layers": is_tb,
            })
            continue

        # 3. Metric dual-zone / single-zone spaced notation: Ø10-100/150, P10-100/200, D13-150
        m_sp = re.match(
            r"^(?:(\d+)\s*[x*]\s*)?(D|Ø|P|T|R|Y|B|S)?\s*(\d{1,2}(?:\.\d+)?)\s*[-@]\s*(\d{2,4})(?:\s*/\s*(\d{2,4}))?",
            p,
        )
        if m_sp:
            qty = int(m_sp.group(1) or 1)
            grade = m_sp.group(2) or "Ø"
            dia = float(m_sp.group(3))
            s1 = float(m_sp.group(4))
            s2 = float(m_sp.group(5) or s1)
            out.append({
                "kind": "spaced",
                "count": qty,
                "dia_mm": dia,
                "grade": "Ø" if grade in ("P", "R", "Ø", "") else grade,
                "spacing_mm": s1,
                "end_spacing_mm": s1,
                "mid_spacing_mm": s2,
                "two_layers": is_tb,
            })
            continue

        # 4. Longitudinal count notation: 12D16, 2x4D19, 4Ø12, 6#5
        m_cnt = re.match(
            r"^(?:(\d+)\s*[x*]\s*)?(\d+)\s*[-]?\s*(D|Ø|P|T|R|Y|#)\s*(\d{1,2}(?:\.\d+)?)",
            p,
        )
        if m_cnt:
            mult = int(m_cnt.group(1) or 1)
            cnt = int(m_cnt.group(2)) * mult
            sym = m_cnt.group(3)
            raw_d = float(m_cnt.group(4))
            if sym == "#":
                dia = _US_BAR_MM.get(int(raw_d), raw_d * 3.175)
                grade = f"#{int(raw_d)}"
            else:
                dia = raw_d
                grade = "Ø" if sym in ("P", "R", "Ø") else sym
            out.append({
                "kind": "count",
                "count": cnt,
                "dia_mm": dia,
                "grade": grade,
            })
            continue

        unparsed.append(p)

    return BarSpecResult(out, unparsed)


def _add_bar_weight(
    by_dia: dict[str, dict[str, Any]],
    dia_mm: float,
    grade: str,
    net_kg: float,
    lap_hook_kg: float = 0.0,
    *,
    lap_splice_kg: float | None = None,
    hook_anchorage_kg: float | None = None,
) -> None:
    if lap_splice_kg is None and hook_anchorage_kg is None:
        lap_s = float(lap_hook_kg or 0.0)
        hook_a = 0.0
    else:
        lap_s = float(lap_splice_kg or 0.0)
        hook_a = float(hook_anchorage_kg or 0.0)
        lap_hook_kg = lap_s + hook_a
    if dia_mm <= 0 or (net_kg <= 0 and lap_hook_kg <= 0):
        return
    clean_g = "D" if str(grade).upper() in ("D", "T", "Y") else ("M" if str(grade).upper() == "M" else ("Ø" if str(grade).upper() in ("Ø", "P", "R", "") else str(grade)))
    key = f"{clean_g}{int(round(dia_mm)) if abs(dia_mm - round(dia_mm)) < 0.05 else dia_mm}"
    entry = by_dia.setdefault(key, {
        "label": key,
        "dia_mm": round(float(dia_mm), 2),
        "grade": clean_g,
        "unit_weight_kg_per_m": round(bar_unit_weight_kg_per_m(dia_mm), 4),
        "net_kg_per_unit": 0.0,
        "lap_splice_kg_per_unit": 0.0,
        "hook_anchorage_kg_per_unit": 0.0,
        "lap_hook_kg_per_unit": 0.0,
    })
    entry["net_kg_per_unit"] = round(entry["net_kg_per_unit"] + net_kg, 5)
    entry["lap_splice_kg_per_unit"] = round(entry["lap_splice_kg_per_unit"] + lap_s, 5)
    entry["hook_anchorage_kg_per_unit"] = round(entry["hook_anchorage_kg_per_unit"] + hook_a, 5)
    entry["lap_hook_kg_per_unit"] = round(entry["lap_hook_kg_per_unit"] + lap_hook_kg, 5)


def _is_pedestal_member(member: Mapping[str, Any]) -> bool:
    blob = f"{member.get('code') or ''} {member.get('name') or ''} {member.get('floor_tag') or ''}"
    return bool(re.search(r"\bPEDESTAL\b", blob, re.I))


def _extract_pile_main_bars(member: Mapping[str, Any]) -> tuple[int, float, str]:
    """Extract (count, dia_mm, grade) for a bored_pile from dict or string main_bars."""
    mb = member.get("main_bars")
    if isinstance(mb, Mapping):
        cnt = max(0, int(_num(mb.get("count"), 0)))
        dia = max(0.0, _num(mb.get("dia_mm"), 0.0))
        grade = str(mb.get("grade") or "D").strip().upper() or "D"
        return cnt, dia, grade
    if isinstance(mb, str) and mb.strip():
        for sp in parse_bar_spec(mb):
            if sp.get("kind") == "count":
                return int(sp.get("count") or 0), float(sp.get("dia_mm") or 0.0), str(sp.get("grade") or "D")
    return 0, 0.0, "D"


def _extract_pile_stirrups(member: Mapping[str, Any]) -> dict[str, Any]:
    """Extract normalized spiral/hoop stirrup dict for a bored_pile from dict or string fields."""
    st_raw = member.get("stirrups")
    if isinstance(st_raw, Mapping):
        dia = max(0.0, _num(st_raw.get("dia_mm"), 0.0))
        sp_c = max(25.0, _num(st_raw.get("spacing_confine_mm"), 150.0))
        sp_m = max(25.0, _num(st_raw.get("spacing_mid_mm"), sp_c))
        legs = max(1, int(_num(st_raw.get("legs"), 1)))
        is_spiral = bool(st_raw.get("is_spiral", True))
        grade = str(st_raw.get("grade") or "D").strip().upper() or "D"
        return {
            "dia_mm": round(dia, 2),
            "spacing_confine_mm": round(sp_c, 1),
            "spacing_mid_mm": round(sp_m, 1),
            "legs": legs,
            "is_spiral": is_spiral,
            "grade": grade,
        }
    raw_end = str(st_raw if isinstance(st_raw, str) else (member.get("stirrups_end") or "")).strip()
    raw_mid = str(member.get("stirrups_mid") or "").strip()
    if not raw_end and not raw_mid:
        return {"dia_mm": 0.0, "spacing_confine_mm": 150.0, "spacing_mid_mm": 200.0, "legs": 1, "is_spiral": True, "grade": "D"}
    blob = f"{raw_end} {raw_mid}".upper()
    is_spiral = not (bool(re.search(r"\b(?:HOOP|RING|CLOSED\s+TIE)\b", blob)) and "SPIRAL" not in blob)
    clean_end = re.sub(r"\b(?:SPIRAL|SENGKANG|BEGEL|HOOP|TIES)\b", "", raw_end, flags=re.I).strip()
    clean_mid = re.sub(r"\b(?:SPIRAL|SENGKANG|BEGEL|HOOP|TIES)\b", "", raw_mid, flags=re.I).strip()
    p_end = parse_bar_spec(clean_end)
    p_mid = parse_bar_spec(clean_mid) if (clean_mid and "/" not in clean_end) else []
    item = p_end[0] if p_end else (p_mid[0] if p_mid else None)
    if not item:
        return {"dia_mm": 0.0, "spacing_confine_mm": 150.0, "spacing_mid_mm": 200.0, "legs": 1, "is_spiral": is_spiral, "grade": "D"}
    sp_c = max(25.0, _num(item.get("end_spacing_mm") or item.get("spacing_mm"), 150.0))
    sp_m = max(25.0, _num((p_mid[0].get("spacing_mm") if p_mid else item.get("mid_spacing_mm")), sp_c))
    return {
        "dia_mm": round(float(item.get("dia_mm") or 0.0), 2),
        "spacing_confine_mm": round(sp_c, 1),
        "spacing_mid_mm": round(sp_m, 1),
        "legs": max(1, int(_num(item.get("count"), 1))),
        "is_spiral": is_spiral,
        "grade": str(item.get("grade") or "D"),
    }


def compute_member_metrics(member: Mapping[str, Any], settings_raw: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Deterministically compute unit & total steel/concrete/formwork/pile factors for one structural member."""
    st = normalize_settings(settings_raw)
    mtype = normalize_member_type(member.get("type"), str(member.get("code") or ""), str(member.get("name") or ""))

    b_mm = max(0.0, _num(member.get("width_mm"), 400.0 if mtype in ("column", "beam", "tie_beam", "bored_pile") else (250.0 if mtype == "driven_pile" else 1500.0)))
    h_mm = max(0.0, _num(member.get("depth_mm"), 400.0 if mtype in ("column", "bored_pile") else (250.0 if mtype == "driven_pile" else (600.0 if mtype == "beam" else 500.0))))
    len_mm = max(0.0, _num(member.get("length_mm"), b_mm if mtype == "footing" else 0.0))
    thick_mm = max(0.0, _num(member.get("thickness_mm"), 120.0 if mtype == "slab" else h_mm))

    lap_d = float(st["lap_d"])
    stock_m = float(st["stock_length_m"])
    waste_pct = float(st["waste_pct"])
    hook_d = float(st["hook_d"])
    col_splice_per_story = bool(st.get("column_splice_per_story", True))
    beam_anchorage_d = float(st.get("beam_anchorage_d", 40.0))
    beam_default_span_m = max(1.0, float(st.get("beam_default_span_m", 5.0)))

    by_dia: dict[str, dict[str, Any]] = {}
    concrete_m3 = 0.0
    formwork_m2 = 0.0
    net_concrete_m3 = 0.0
    net_formwork_m2 = 0.0
    drilling_m = 0.0
    driving_m = 0.0
    basis_unit = "m"
    extra: dict[str, Any] = {}

    if mtype == "column":
        basis_unit = "m"
        cov = max(0.0, _num(member.get("cover_mm"), st["cover_column_mm"]))
        bw_m, bd_m = b_mm / 1000.0, h_mm / 1000.0
        concrete_m3 = bw_m * bd_m
        formwork_m2 = 2.0 * (bw_m + bd_m)
        raw_h = _num(member.get("height_m"), 3.5)
        is_ped = _is_pedestal_member(member)
        min_col_h = 0.6 if is_ped else 1.8
        col_height_m = raw_h if raw_h >= min_col_h else (1.5 if is_ped else 3.5)
        eff_splice_len_m = min(stock_m, max(1.2 if is_ped else 2.4, col_height_m)) if col_splice_per_story else stock_m

        beam_depth_m = max(0.0, _num(member.get("beam_depth_mm") or member.get("intersecting_beam_depth_mm"), 0.0)) / 1000.0
        clear_h_m = max(0.0, col_height_m - beam_depth_m)
        clear_ratio = (clear_h_m / col_height_m) if col_height_m > 0 else 1.0
        net_concrete_m3 = concrete_m3 * clear_ratio
        net_formwork_m2 = formwork_m2 * clear_ratio

        for spec in parse_bar_spec(member.get("main_bars") or ""):
            if spec["kind"] == "count":
                w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                net_kg = spec["count"] * 1.0 * w
                lap_frac = (lap_d * spec["dia_mm"] / 1000.0) / max(0.5, eff_splice_len_m)
                _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], net_kg, lap_splice_kg=net_kg * lap_frac, hook_anchorage_kg=0.0)

        stir_text = str(member.get("stirrups_end") or member.get("stirrups") or "").strip()
        stir_mid = str(member.get("stirrups_mid") or "").strip()
        if stir_text and stir_mid and "/" not in stir_text:
            sp_mid_pars = parse_bar_spec(stir_mid)
            sp_end_pars = parse_bar_spec(stir_text)
        else:
            sp_end_pars = parse_bar_spec(stir_text)
            sp_mid_pars = []

        if sp_end_pars or sp_mid_pars:
            r_conf = st["column_confine_ratio"]
            core_b = max(40.0, b_mm - 2.0 * cov)
            core_h = max(40.0, h_mm - 2.0 * cov)
            legs_x = max(2, int(_num(member.get("legs_x"), 2)))
            legs_y = max(2, int(_num(member.get("legs_y"), 2)))
            extra_legs_mm = max(0, legs_x - 2) * core_h + max(0, legs_y - 2) * core_b
            crossties_count = (max(0, legs_x - 2) + max(0, legs_y - 2))
            closed_loops = 1 + crossties_count
            net_len_m = (2.0 * (core_b + core_h) + extra_legs_mm) / 1000.0
            n_sets = max(len(sp_end_pars), len(sp_mid_pars))
            for idx_sp in range(n_sets):
                sp_item = sp_end_pars[idx_sp] if idx_sp < len(sp_end_pars) else sp_mid_pars[idx_sp]
                mid_item = sp_mid_pars[idx_sp] if idx_sp < len(sp_mid_pars) else None
                qty_sp = max(1, int(_num(sp_item.get("count"), 1)))
                s_end = max(25.0, _num(sp_item.get("end_spacing_mm"), 150.0))
                s_mid = max(25.0, _num((mid_item.get("spacing_mm") if mid_item else sp_item.get("mid_spacing_mm")), s_end))
                bars_per_m = qty_sp * ((r_conf * 1000.0 / s_end) + ((1.0 - r_conf) * 1000.0 / s_mid))
                hook_each_mm = 2.0 * max(hook_d * sp_item["dia_mm"], 75.0)
                hook_len_m = (closed_loops * hook_each_mm) / 1000.0
                w = bar_unit_weight_kg_per_m(sp_item["dia_mm"])
                _add_bar_weight(
                    by_dia,
                    sp_item["dia_mm"],
                    sp_item["grade"],
                    bars_per_m * net_len_m * w,
                    lap_splice_kg=0.0,
                    hook_anchorage_kg=bars_per_m * hook_len_m * w,
                )

    elif mtype in ("beam", "tie_beam"):
        basis_unit = "m"
        cov = max(0.0, _num(member.get("cover_mm"), st["cover_tie_beam_mm"] if mtype == "tie_beam" else st["cover_beam_mm"]))
        bw_m, bd_m = b_mm / 1000.0, h_mm / 1000.0
        concrete_m3 = bw_m * bd_m
        sides_only = bool(member.get("formwork_sides_only")) if "formwork_sides_only" in member else (mtype == "tie_beam")
        formwork_m2 = (2.0 * bd_m) if sides_only else (bw_m + 2.0 * bd_m)
        span_m = _num(member.get("measured_avg_span_m"), 0.0)
        if span_m < 0.8:
            span_m = beam_default_span_m

        col_width_m = max(0.0, _num(member.get("column_width_mm") or member.get("support_width_mm"), 0.0)) / 1000.0
        slab_thick_m = max(0.0, _num(member.get("slab_thickness_mm"), 0.0)) / 1000.0
        clear_span_m = max(0.0, span_m - col_width_m)
        clear_span_ratio = (clear_span_m / span_m) if span_m > 0 else 1.0
        net_concrete_m3 = concrete_m3 * clear_span_ratio
        eff_side_d_m = max(0.0, bd_m - slab_thick_m)
        net_fw_per_clear_m = (2.0 * eff_side_d_m) if sides_only else (bw_m + 2.0 * eff_side_d_m)
        net_formwork_m2 = net_fw_per_clear_m * clear_span_ratio

        r_sup = st["beam_support_ratio"]
        r_mid = 1.0 - r_sup
        zones = (
            (member.get("top_support"), r_sup),
            (member.get("top_mid"), r_mid),
            (member.get("bot_support"), r_sup),
            (member.get("bot_mid"), r_mid),
            (member.get("side_bars"), 1.0),
        )
        has_zone_bars = any(str(z[0] or "").strip() for z in zones)
        if has_zone_bars:
            for spec_str, ratio in zones:
                if ratio <= 0:
                    continue
                for spec in parse_bar_spec(spec_str or ""):
                    if spec["kind"] == "count":
                        w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                        net_kg = spec["count"] * ratio * w
                        lap_frac = (lap_d * spec["dia_mm"] / 1000.0) / stock_m
                        _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], net_kg, lap_splice_kg=net_kg * lap_frac, hook_anchorage_kg=0.0)

            # Extra support / mid-span bar development & end-anchorage extensions (e.g. 40d per cutoff/support end)
            if beam_anchorage_d > 0:
                def _total_by_dia(spec_s: Any) -> dict[tuple[float, str], int]:
                    acc: dict[tuple[float, str], int] = {}
                    for sp_i in parse_bar_spec(spec_s or ""):
                        if sp_i["kind"] == "count":
                            k = (float(sp_i["dia_mm"]), str(sp_i["grade"]))
                            acc[k] = acc.get(k, 0) + int(sp_i["count"])
                    return acc

                top_s_map = _total_by_dia(member.get("top_support"))
                top_m_map = _total_by_dia(member.get("top_mid"))
                bot_s_map = _total_by_dia(member.get("bot_support"))
                bot_m_map = _total_by_dia(member.get("bot_mid"))
                for (dia_mm, grade), sup_cnt in top_s_map.items():
                    extra_top = max(0, sup_cnt - top_m_map.get((dia_mm, grade), 0))
                    if extra_top > 0:
                        w = bar_unit_weight_kg_per_m(dia_mm)
                        anch_len_per_m = (beam_anchorage_d * dia_mm / 1000.0) / span_m
                        _add_bar_weight(by_dia, dia_mm, grade, 0.0, lap_splice_kg=0.0, hook_anchorage_kg=extra_top * anch_len_per_m * w)
                for (dia_mm, grade), mid_cnt in bot_m_map.items():
                    extra_bot = max(0, mid_cnt - bot_s_map.get((dia_mm, grade), 0))
                    if extra_bot > 0:
                        w = bar_unit_weight_kg_per_m(dia_mm)
                        anch_len_per_m = (beam_anchorage_d * dia_mm / 1000.0) / span_m
                        _add_bar_weight(by_dia, dia_mm, grade, 0.0, lap_splice_kg=0.0, hook_anchorage_kg=extra_bot * anch_len_per_m * w)
        else:
            # Simple beam/sloof entry using single main_bars spec
            for spec in parse_bar_spec(member.get("main_bars") or ""):
                if spec["kind"] == "count":
                    w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                    net_kg = spec["count"] * 1.0 * w
                    lap_frac = (lap_d * spec["dia_mm"] / 1000.0) / stock_m
                    _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], net_kg, lap_splice_kg=net_kg * lap_frac, hook_anchorage_kg=0.0)

        stir_text = str(member.get("stirrups_end") or member.get("stirrups") or "").strip()
        stir_mid = str(member.get("stirrups_mid") or "").strip()
        sp_end_pars = parse_bar_spec(stir_text)
        sp_mid_pars = parse_bar_spec(stir_mid) if (stir_text and stir_mid and "/" not in stir_text) else []
        if sp_end_pars or sp_mid_pars:
            core_b = max(40.0, b_mm - 2.0 * cov)
            core_h = max(40.0, h_mm - 2.0 * cov)
            legs_x = max(2, int(_num(member.get("legs_x"), 2)))
            extra_legs_mm = max(0, legs_x - 2) * core_h
            closed_loops = 1 + max(0, legs_x - 2)
            net_len_m = (2.0 * (core_b + core_h) + extra_legs_mm) / 1000.0
            n_sets = max(len(sp_end_pars), len(sp_mid_pars))
            for idx_sp in range(n_sets):
                sp_item = sp_end_pars[idx_sp] if idx_sp < len(sp_end_pars) else sp_mid_pars[idx_sp]
                mid_item = sp_mid_pars[idx_sp] if idx_sp < len(sp_mid_pars) else None
                qty_sp = max(1, int(_num(sp_item.get("count"), 1)))
                s_end = max(25.0, _num(sp_item.get("end_spacing_mm"), 150.0))
                s_mid = max(25.0, _num((mid_item.get("spacing_mm") if mid_item else sp_item.get("mid_spacing_mm")), s_end))
                bars_per_m = qty_sp * ((r_sup * 1000.0 / s_end) + (r_mid * 1000.0 / s_mid))
                hook_each_mm = 2.0 * max(hook_d * sp_item["dia_mm"], 75.0)
                hook_len_m = (closed_loops * hook_each_mm) / 1000.0
                w = bar_unit_weight_kg_per_m(sp_item["dia_mm"])
                _add_bar_weight(
                    by_dia,
                    sp_item["dia_mm"],
                    sp_item["grade"],
                    bars_per_m * net_len_m * w,
                    lap_splice_kg=0.0,
                    hook_anchorage_kg=bars_per_m * hook_len_m * w,
                )

    elif mtype == "footing":
        basis_unit = "ea"
        cov = max(0.0, _num(member.get("cover_mm"), st["cover_footing_mm"]))
        b_m, l_m, h_m = b_mm / 1000.0, max(100.0, len_mm or b_mm) / 1000.0, h_mm / 1000.0
        concrete_m3 = b_m * l_m * h_m
        formwork_m2 = 2.0 * (b_m + l_m) * h_m
        net_concrete_m3 = concrete_m3
        net_formwork_m2 = formwork_m2
        eff_b_mm = max(100.0, b_mm - 2.0 * cov)
        eff_l_mm = max(100.0, (len_mm or b_mm) - 2.0 * cov)
        max_vert_mm = max(150.0, h_mm - 2.0 * cov)
        has_top_mat = bool(str(member.get("top_x") or "").strip() or str(member.get("top_y") or "").strip())

        mat_layers = (
            (member.get("bot_x") or member.get("main_bars"), eff_l_mm, eff_b_mm, True),
            (member.get("bot_y") or member.get("bot_x") or member.get("main_bars"), eff_b_mm, eff_l_mm, True),
            (member.get("top_x"), eff_l_mm, eff_b_mm, True),
            (member.get("top_y") or (member.get("top_x") if not member.get("top_y") and member.get("top_x") else ""), eff_b_mm, eff_l_mm, True),
        )
        # Avoid double-counting when bot_x already carries "T&B" if top_x isn't separately supplied
        parsed_bot_x = parse_bar_spec(member.get("bot_x") or member.get("main_bars") or "")
        bot_x_tb = bool(parsed_bot_x and parsed_bot_x[0].get("two_layers"))
        is_double_mat = has_top_mat or bot_x_tb
        for idx_layer, (spec_str, span_along_mm, bar_len_mm, allow_hook) in enumerate(mat_layers):
            if idx_layer in (2, 3) and not spec_str:
                continue
            for spec in parse_bar_spec(spec_str or ""):
                n_layers = 2 if (idx_layer in (0, 1) and not member.get("top_x") and (bot_x_tb or spec.get("two_layers"))) else 1
                w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                if spec["kind"] == "count":
                    n_bars = spec["count"] * n_layers
                else:
                    sp = max(50.0, _num(spec.get("spacing_mm"), 150.0))
                    n_bars = (math.ceil(span_along_mm / sp) + 1) * n_layers
                one_len_m = bar_len_mm / 1000.0
                # ACI 318 / SNI 2847 standard 90° hook extension is 12d (capped at cap depth - 2*cover).
                # Single-mat isolated footings allow up to 16d; double-mat deep pile caps use 12d per mat
                # so top & bottom layers do not double-stack full-height vertical cages on every face.
                if allow_hook:
                    hook_mult = 12.0 if is_double_mat else 16.0
                    hook_leg_mm = min(max_vert_mm, max(150.0, hook_mult * float(spec["dia_mm"])))
                    one_hook_m = 2.0 * hook_leg_mm / 1000.0
                else:
                    one_hook_m = 0.0
                one_lap_m = (lap_d * spec["dia_mm"] / 1000.0) * math.floor(one_len_m / stock_m) if one_len_m > stock_m else 0.0
                _add_bar_weight(
                    by_dia,
                    spec["dia_mm"],
                    spec["grade"],
                    n_bars * one_len_m * w,
                    lap_splice_kg=n_bars * one_lap_m * w,
                    hook_anchorage_kg=n_bars * one_hook_m * w,
                )

        # Optional side / perimeter ties on deep pile caps
        for spec in parse_bar_spec(member.get("stirrups_end") or member.get("stirrups") or member.get("side_bars") or ""):
            if spec["kind"] == "spaced":
                sp = max(50.0, _num(spec.get("spacing_mm"), 200.0))
                n_ties = max(1, int(math.floor(max(100.0, h_mm - 2.0 * cov) / sp)))
                w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                perim_m = 2.0 * (eff_b_mm + eff_l_mm) / 1000.0
                hook_m = (2.0 * max(hook_d * spec["dia_mm"], 75.0)) / 1000.0
                _add_bar_weight(
                    by_dia,
                    spec["dia_mm"],
                    spec["grade"],
                    n_ties * perim_m * w,
                    lap_splice_kg=0.0,
                    hook_anchorage_kg=n_ties * hook_m * w,
                )

        extra["footprint_m2"] = round(b_m * l_m, 4)

    elif mtype == "slab":
        basis_unit = "m²"
        t_m = thick_mm / 1000.0
        concrete_m3 = t_m
        formwork_m2 = 1.0
        slab_overlap_m2 = max(0.0, _num(member.get("overlap_area_m2"), 0.0))
        if slab_overlap_m2 <= 0:
            slab_overlap_m2 = max(0.0, _num(member.get("beam_overlap_area_m2"), 0.0)) + max(0.0, _num(member.get("column_overlap_area_m2"), 0.0))
        slab_area_ref = max(0.0, _num(member.get("measured_area_m2") or member.get("quantity_override"), 0.0))
        if slab_overlap_m2 > 0 and slab_area_ref > 0:
            slab_net_ratio = max(0.0, slab_area_ref - slab_overlap_m2) / slab_area_ref
        else:
            slab_net_ratio = 1.0
        net_concrete_m3 = concrete_m3 * slab_net_ratio
        net_formwork_m2 = formwork_m2 * slab_net_ratio

        bot_x_s = str(member.get("bot_x") or member.get("main_bars") or "").strip()
        bot_y_s = str(member.get("bot_y") or "").strip() or bot_x_s
        top_x_s = str(member.get("top_x") or "").strip()
        top_y_s = str(member.get("top_y") or "").strip() or top_x_s

        parsed_bx = parse_bar_spec(bot_x_s)
        is_double = bool(parsed_bx and parsed_bx[0].get("two_layers"))
        if is_double and not top_x_s:
            top_x_s = bot_x_s
            top_y_s = bot_y_s

        layer_specs = [bot_x_s, bot_y_s]
        if top_x_s:
            layer_specs.extend([top_x_s, top_y_s])

        # Check wiremesh shortcut first (one mesh sheet = BOTH X & Y wires)
        mesh_done = False
        if parsed_bx and parsed_bx[0]["kind"] == "mesh":
            mesh_done = True
            n_sheets = 2 if (is_double or bool(member.get("top_x"))) else 1
            sp = max(75.0, _num(parsed_bx[0].get("spacing_mm"), 150.0))
            w = bar_unit_weight_kg_per_m(parsed_bx[0]["dia_mm"])
            # Standard mesh sheet weight per m² = 2 directions * (1000 / spacing) * w_bar
            net_per_m2 = n_sheets * 2.0 * (1000.0 / sp) * w
            # Typical 150-200mm mesh overlap splice = ~10%
            _add_bar_weight(by_dia, parsed_bx[0]["dia_mm"], "M", net_per_m2, lap_splice_kg=net_per_m2 * 0.10, hook_anchorage_kg=0.0)

        if not mesh_done:
            for spec_str in layer_specs:
                for spec in parse_bar_spec(spec_str or ""):
                    sp = max(50.0, _num(spec.get("spacing_mm"), 150.0))
                    w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                    net_kg = (1000.0 / sp) * w
                    lap_frac = (lap_d * spec["dia_mm"] / 1000.0) / stock_m
                    _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], net_kg, lap_splice_kg=net_kg * lap_frac, hook_anchorage_kg=0.0)

    elif mtype == "bored_pile":
        basis_unit = "m"
        dia_mm = max(100.0, _num(member.get("diameter_mm"), b_mm or 400.0))
        cov = max(0.0, _num(member.get("cover_mm"), st.get("cover_bored_pile_mm", 75.0)))
        concrete_m3 = round(math.pi * (dia_mm / 2000.0) ** 2, 6)
        formwork_m2 = 0.0
        net_concrete_m3 = concrete_m3
        net_formwork_m2 = 0.0
        drilling_m = 1.0
        driving_m = 0.0

        cnt_main, d_main, g_main = _extract_pile_main_bars(member)
        if cnt_main > 0 and d_main > 0:
            w_main = bar_unit_weight_kg_per_m(d_main)
            net_main = cnt_main * w_main
            lap_frac = (lap_d * d_main / 1000.0) / max(0.5, stock_m)
            _add_bar_weight(by_dia, d_main, g_main, net_main, lap_splice_kg=net_main * lap_frac, hook_anchorage_kg=0.0)

        sp_info = _extract_pile_stirrups(member)
        d_spiral = float(sp_info.get("dia_mm") or 0.0)
        if d_spiral > 0:
            core_dia_m = max(0.10, (dia_mm - 2.0 * cov) / 1000.0)
            sp_conf = max(25.0, float(sp_info.get("spacing_confine_mm") or 150.0))
            sp_mid = max(25.0, float(sp_info.get("spacing_mid_mm") or sp_conf))
            avg_sp_m = max(0.05, 0.5 * (sp_conf + sp_mid) / 1000.0)
            w_spiral = bar_unit_weight_kg_per_m(d_spiral)
            if sp_info.get("is_spiral", True):
                spiral_len_per_m = math.hypot(math.pi * core_dia_m, avg_sp_m) / avg_sp_m
                _add_bar_weight(by_dia, d_spiral, str(sp_info.get("grade") or "D"), spiral_len_per_m * w_spiral, lap_splice_kg=0.0, hook_anchorage_kg=0.0)
            else:
                hoops_per_m = 1.0 / avg_sp_m
                hoop_len_m = math.pi * core_dia_m
                hook_len_m = (2.0 * max(hook_d * d_spiral, 75.0)) / 1000.0
                _add_bar_weight(by_dia, d_spiral, str(sp_info.get("grade") or "D"), hoops_per_m * hoop_len_m * w_spiral, lap_splice_kg=0.0, hook_anchorage_kg=hoops_per_m * hook_len_m * w_spiral)

    elif mtype == "driven_pile":
        basis_unit = "m"
        concrete_m3 = 0.0
        formwork_m2 = 0.0
        net_concrete_m3 = 0.0
        net_formwork_m2 = 0.0
        drilling_m = 0.0
        driving_m = 1.0

    net_kg = round(sum(v["net_kg_per_unit"] for v in by_dia.values()), 4)
    lap_splice_kg = round(sum(v["lap_splice_kg_per_unit"] for v in by_dia.values()), 4)
    hook_anchorage_kg = round(sum(v["hook_anchorage_kg_per_unit"] for v in by_dia.values()), 4)
    lap_hook_kg = round(sum(v["lap_hook_kg_per_unit"] for v in by_dia.values()), 4)
    waste_kg = round((net_kg + lap_hook_kg) * (waste_pct / 100.0), 4)
    rebar_unit_kg = round((net_kg + lap_hook_kg) * (1.0 + waste_pct / 100.0), 3)
    ratio_kg_m3 = round(rebar_unit_kg / concrete_m3, 1) if concrete_m3 > 0 else 0.0

    # For footings, also compute rebar kg/m² of footprint so estimators can check slab-equivalent density
    if mtype == "footing" and extra.get("footprint_m2", 0) > 0:
        extra["rebar_kg_per_m2"] = round(rebar_unit_kg / extra["footprint_m2"], 3)

    bars_breakdown = []
    for k in sorted(by_dia.keys(), key=lambda key: (by_dia[key]["dia_mm"], key)):
        b = by_dia[k]
        b_tot = round((b["net_kg_per_unit"] + b["lap_hook_kg_per_unit"]) * (1.0 + waste_pct / 100.0), 4)
        bars_breakdown.append({**b, "total_kg_per_unit": b_tot})

    conc_digits = 6 if mtype in ("bored_pile", "driven_pile") else 4
    conc_val = round(concrete_m3, conc_digits)
    fw_val = round(formwork_m2, 4)
    net_conc_val = round(net_concrete_m3, conc_digits)
    net_fw_val = round(net_formwork_m2, 4)
    spec_summary = format_rebar_spec_summary(member)

    return {
        "basis_unit": basis_unit,
        "concrete_unit_m3": conc_val,
        "concrete_m3_per_unit": conc_val,
        "formwork_unit_m2": fw_val,
        "formwork_m2_per_unit": fw_val,
        "drilling_m_per_unit": round(drilling_m, 4),
        "driving_m_per_unit": round(driving_m, 4),
        "net_concrete_unit_m3": net_conc_val,
        "net_formwork_unit_m2": net_fw_val,
        "net_concrete_m3": net_conc_val,
        "net_formwork_m2": net_fw_val,
        "net_kg_per_unit": net_kg,
        "lap_splice_kg_per_unit": lap_splice_kg,
        "hook_anchorage_kg_per_unit": hook_anchorage_kg,
        "overlap_kg_per_unit": lap_hook_kg,
        "lap_hook_kg_per_unit": lap_hook_kg,
        "waste_kg_per_unit": waste_kg,
        "rebar_unit_kg": rebar_unit_kg,
        "rebar_kg_per_unit": rebar_unit_kg,
        "rebar_ratio_kg_per_m3": ratio_kg_m3,
        "bars_by_diameter": bars_breakdown,
        "bar_summary": spec_summary,
        "spec_summary": spec_summary,
        **extra,
    }


def compute_member_factors(member: Mapping[str, Any], settings: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Alias for ``compute_member_metrics`` using the ``settings`` parameter name."""
    return compute_member_metrics(member, settings_raw=settings)


def normalize_member(raw: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    code = str(raw.get("code") or raw.get("tag") or f"M-{index + 1}").strip().upper()
    name = str(raw.get("name") or raw.get("description") or "").strip()
    mtype = normalize_member_type(raw.get("type"), code, name)
    mid = str(raw.get("id") or f"rb_{re.sub(r'[^a-zA-Z0-9]+', '_', code.lower()).strip('_') or index}").strip()

    def _int_opt(v, default):
        val = int(_num(v, default))
        return max(1, val)

    area_counts = raw.get("area_counts") if isinstance(raw.get("area_counts"), Mapping) else {}
    clean_area_counts = {
        str(k).strip(): round(max(0.0, _num(v, 0.0)), 4)
        for k, v in area_counts.items()
        if str(k).strip() and _num(v, 0.0) > 0
    }

    qty_ovr = raw.get("quantity_override")
    qty_ovr_val = round(max(0.0, _num(qty_ovr, 0.0)), 4) if qty_ovr not in (None, "") else None
    ai_cnt = raw.get("ai_count")
    ai_cnt_val = round(max(0.0, _num(ai_cnt, 0.0)), 4) if ai_cnt not in (None, "") else None

    if mtype == "bored_pile":
        dia_mm = _num(raw.get("diameter_mm"), 0.0) or _num(raw.get("width_mm"), 0.0) or 400.0
        dia_mm = max(100.0, dia_mm)
        b_mm = dia_mm
        h_mm = dia_mm
        len_mm = 0.0
        thick_mm = 0.0
        height_m = 0.0
    elif mtype == "driven_pile":
        opt_dia = _num(raw.get("diameter_mm"), 0.0)
        b_mm = max(0.0, _num(raw.get("width_mm"), opt_dia if opt_dia > 0 else 250.0))
        h_mm = max(0.0, _num(raw.get("depth_mm"), opt_dia if opt_dia > 0 else 250.0))
        len_mm = 0.0
        thick_mm = 0.0
        height_m = 0.0
    else:
        b_mm = max(0.0, _num(raw.get("width_mm"), 400.0 if mtype in ("column", "beam", "tie_beam") else 1500.0))
        h_mm = max(0.0, _num(raw.get("depth_mm"), 400.0 if mtype == "column" else (600.0 if mtype == "beam" else 500.0)))
        len_mm = max(0.0, _num(raw.get("length_mm"), b_mm if mtype == "footing" else 0.0))
        thick_mm = max(0.0, _num(raw.get("thickness_mm"), 120.0 if mtype == "slab" else h_mm))
        if mtype == "column":
            raw_height = _num(raw.get("height_m"), 3.5)
            is_ped = bool(re.search(r"\bPEDESTAL\b", f"{code} {name} {raw.get('floor_tag') or ''}", re.I))
            min_col_h = 0.6 if is_ped else 1.8
            height_m = max(0.1, raw_height) if raw.get("manual_edit") else (raw_height if raw_height >= min_col_h else (1.5 if is_ped else 3.5))
        else:
            height_m = 0.0

    default_grade = "K-300 / fc' 25 MPa"
    plan_tag = str(raw.get("plan_tag") or "").strip().upper() or code
    floor_tag = str(raw.get("floor_tag") or "").strip().upper()
    plan_lengths = raw.get("plan_lengths_m") if isinstance(raw.get("plan_lengths_m"), Mapping) else {}
    clean_plan_lengths = {
        str(k).strip(): round(max(0.0, _num(v, 0.0)), 4)
        for k, v in plan_lengths.items()
        if str(k).strip() and _num(v, 0.0) > 0
    }
    plan_areas = raw.get("plan_areas_m2") if isinstance(raw.get("plan_areas_m2"), Mapping) else {}
    clean_plan_areas = {
        str(k).strip(): round(max(0.0, _num(v, 0.0)), 4)
        for k, v in plan_areas.items()
        if str(k).strip() and _num(v, 0.0) > 0
    }
    raw_fb = raw.get("floor_breakdown") if isinstance(raw.get("floor_breakdown"), list) else []
    clean_fb = [dict(x) for x in raw_fb if isinstance(x, Mapping)]

    out = {
        "id": mid,
        "code": code,
        "plan_tag": plan_tag,
        "floor_tag": floor_tag,
        "type": mtype,
        "name": name or _default_member_name(mtype, code, b_mm, h_mm, len_mm, thick_mm),
        "concrete_grade": str(raw.get("concrete_grade") or default_grade).strip(),
        "width_mm": round(b_mm, 1),
        "depth_mm": round(h_mm, 1),
        "length_mm": round(len_mm, 1),
        "thickness_mm": round(thick_mm, 1),
        "height_m": round(height_m, 3),
        "excavation_depth_m": round(_num(raw.get("excavation_depth_m"), 0.0), 3) if _num(raw.get("excavation_depth_m"), 0.0) > 0 else None,
        "cover_mm": _num(raw.get("cover_mm"), 0.0) or None,
        "legs_x": _int_opt(raw.get("legs_x"), 2),
        "legs_y": _int_opt(raw.get("legs_y"), 2),
        "main_bars": str(raw.get("main_bars") or "").strip(),
        "stirrups_end": str(raw.get("stirrups_end") or raw.get("stirrups") or "").strip(),
        "stirrups_mid": str(raw.get("stirrups_mid") or "").strip(),
        "top_support": str(raw.get("top_support") or "").strip(),
        "top_mid": str(raw.get("top_mid") or "").strip(),
        "bot_support": str(raw.get("bot_support") or "").strip(),
        "bot_mid": str(raw.get("bot_mid") or "").strip(),
        "side_bars": str(raw.get("side_bars") or "").strip(),
        "bot_x": str(raw.get("bot_x") or "").strip(),
        "bot_y": str(raw.get("bot_y") or "").strip(),
        "top_x": str(raw.get("top_x") or "").strip(),
        "top_y": str(raw.get("top_y") or "").strip(),
        "formwork_sides_only": bool(raw["formwork_sides_only"]) if "formwork_sides_only" in raw else (mtype == "tie_beam"),
        "source_sheet": str(raw.get("source_sheet") or "").strip(),
        "source_bbox": raw.get("source_bbox") if isinstance(raw.get("source_bbox"), list) and len(raw["source_bbox"]) == 4 else None,
        "linked_condition_id": str(raw.get("linked_condition_id") or "").strip(),
        "quantity_override": qty_ovr_val,
        "ai_count": ai_cnt_val,
        "area_counts": clean_area_counts,
        "measured_count": max(0, int(_num(raw.get("measured_count"), 0))),
        "measured_length_m": round(max(0.0, _num(raw.get("measured_length_m"), 0.0)), 4),
        "measured_area_m2": round(max(0.0, _num(raw.get("measured_area_m2"), 0.0)), 4),
        "measured_span_count": max(0, int(_num(raw.get("measured_span_count"), 0))),
        "measured_avg_span_m": round(max(0.0, _num(raw.get("measured_avg_span_m"), 0.0)), 3),
        "measurement_method": str(raw.get("measurement_method") or "").strip(),
        "plan_lengths_m": clean_plan_lengths,
        "plan_areas_m2": clean_plan_areas,
        "floor_breakdown": clean_fb,
        "manual_edit": bool(raw.get("manual_edit")),
        "notes": str(raw.get("notes") or "").strip(),
        "assumed_defaults": [str(x) for x in (raw.get("assumed_defaults") or []) if str(x).strip()],
        "low_confidence": bool(raw.get("low_confidence") or raw.get("assumed_defaults")),
    }
    if mtype == "bored_pile":
        cnt_m, dia_m, _g_m = _extract_pile_main_bars(raw)
        sp_info = _extract_pile_stirrups(raw)
        out["basis"] = "m"
        out["diameter_mm"] = round(b_mm, 1)
        out["pile_length_m"] = round(max(0.0, _num(raw.get("pile_length_m"), 0.0)), 3)
        out["pile_count"] = max(0, int(_num(raw.get("pile_count"), 0)))
        out["cover_mm"] = round(_num(raw.get("cover_mm"), 75.0) or 75.0, 1)
        out["main_bars"] = {"count": cnt_m, "dia_mm": round(dia_m, 2)}
        out["stirrups"] = {
            "dia_mm": round(float(sp_info.get("dia_mm") or 0.0), 2),
            "spacing_confine_mm": round(float(sp_info.get("spacing_confine_mm") or 150.0), 1),
            "spacing_mid_mm": round(float(sp_info.get("spacing_mid_mm") or 150.0), 1),
            "legs": int(sp_info.get("legs") or 1),
            "is_spiral": bool(sp_info.get("is_spiral", True)),
        }
        if not out["stirrups_end"] and out["stirrups"]["dia_mm"] > 0:
            d_i = int(round(out["stirrups"]["dia_mm"]))
            sc_i = int(round(out["stirrups"]["spacing_confine_mm"]))
            sm_i = int(round(out["stirrups"]["spacing_mid_mm"]))
            out["stirrups_end"] = f"D{d_i}-{sc_i}"
            out["stirrups_mid"] = f"D{d_i}-{sm_i}"
    elif mtype == "driven_pile":
        opt_dia = _num(raw.get("diameter_mm"), 0.0)
        out["basis"] = "m"
        if opt_dia > 0:
            out["diameter_mm"] = round(opt_dia, 1)
        out["pile_length_m"] = round(max(0.0, _num(raw.get("pile_length_m"), 0.0)), 3)
        out["pile_count"] = max(0, int(_num(raw.get("pile_count"), 0)))
    return out


def _default_member_name(mtype: str, code: str, b: float, h: float, l: float, t: float) -> str:
    if mtype == "column":
        return f"Column {code} ({int(round(b))}x{int(round(h))} mm)"
    if mtype == "beam":
        return f"Beam {code} ({int(round(b))}x{int(round(h))} mm)"
    if mtype == "tie_beam":
        return f"Tie Beam / Sloof {code} ({int(round(b))}x{int(round(h))} mm)"
    if mtype == "footing":
        return f"Footing / Pile Cap {code} ({int(round(b))}x{int(round(l))}x{int(round(h))} mm)"
    if mtype == "bored_pile":
        return f"Bored / Strauss Pile {code} (Ø{int(round(b))} mm)"
    if mtype == "driven_pile":
        return f"Driven / Mini Pile {code} ({int(round(b))}x{int(round(h))} mm)"
    return f"Concrete Slab {code} (t={int(round(t))} mm)"


def format_rebar_spec_summary(m: Mapping[str, Any]) -> str:
    mtype = normalize_member_type(m.get("type"), str(m.get("code") or ""), str(m.get("name") or ""))
    if mtype == "bored_pile":
        parts = []
        cnt_m, dia_m, g_m = _extract_pile_main_bars(m)
        if cnt_m > 0 and dia_m > 0:
            d_s = str(int(round(dia_m))) if abs(dia_m - round(dia_m)) < 0.05 else f"{dia_m:g}"
            parts.append(f"{cnt_m}{g_m}{d_s}")
        sp = _extract_pile_stirrups(m)
        d_sp = float(sp.get("dia_mm") or 0.0)
        if d_sp > 0:
            d_s = str(int(round(d_sp))) if abs(d_sp - round(d_sp)) < 0.05 else f"{d_sp:g}"
            sc = int(round(float(sp.get("spacing_confine_mm") or 150.0)))
            sm = int(round(float(sp.get("spacing_mid_mm") or sc)))
            sp_str = f"{sc}/{sm}" if sm != sc else f"{sc}"
            prefix = "Spiral" if sp.get("is_spiral", True) else "Hoop"
            parts.append(f"{prefix} {sp.get('grade') or 'D'}{d_s}-{sp_str}")
        return "; ".join(parts)
    if mtype == "driven_pile":
        dia = _num(m.get("diameter_mm"), 0.0)
        w = _num(m.get("width_mm"), 250.0)
        h = _num(m.get("depth_mm"), 250.0)
        p_len = _num(m.get("pile_length_m"), 0.0)
        dim_s = f"Ø{int(round(dia))} mm" if dia > 0 else f"{int(round(w))}x{int(round(h))} mm"
        return f"Precast {dim_s}" + (f", L={p_len:g} m" if p_len > 0 else "")
    if mtype == "column":
        parts = [m.get("main_bars") or ""]
        st = m.get("stirrups_end") or ""
        if m.get("stirrups_mid") and m["stirrups_mid"] != st and "/" not in st:
            st = f"{st} / {m['stirrups_mid']}"
        if st:
            parts.append(f"Stirrup {st}")
        return ", ".join(p for p in parts if p)
    if mtype in ("beam", "tie_beam"):
        parts = []
        if m.get("top_support") or m.get("bot_support"):
            parts.append(f"Sup: T {m.get('top_support') or '-'} / B {m.get('bot_support') or '-'}")
        if m.get("top_mid") or m.get("bot_mid"):
            parts.append(f"Mid: T {m.get('top_mid') or '-'} / B {m.get('bot_mid') or '-'}")
        if not parts and m.get("main_bars"):
            parts.append(str(m["main_bars"]))
        if m.get("side_bars"):
            parts.append(f"Side {m['side_bars']}")
        st = m.get("stirrups_end") or ""
        if m.get("stirrups_mid") and m["stirrups_mid"] != st and "/" not in st:
            st = f"{st} / {m['stirrups_mid']}"
        if st:
            parts.append(f"Stirrup {st}")
        return "; ".join(parts)
    if mtype == "footing":
        parts = []
        if m.get("bot_x") or m.get("bot_y"):
            parts.append(f"Bot X:{m.get('bot_x') or '-'} Y:{m.get('bot_y') or m.get('bot_x') or '-'}")
        if m.get("top_x") or m.get("top_y"):
            parts.append(f"Top X:{m.get('top_x') or '-'} Y:{m.get('top_y') or m.get('top_x') or '-'}")
        if not parts and m.get("main_bars"):
            parts.append(str(m["main_bars"]))
        if m.get("stirrups_end"):
            parts.append(f"Ties {m['stirrups_end']}")
        return "; ".join(parts)
    parts = []
    if m.get("bot_x") or m.get("bot_y"):
        parts.append(f"Bot X:{m.get('bot_x') or '-'} Y:{m.get('bot_y') or m.get('bot_x') or '-'}")
    if m.get("top_x") or m.get("top_y"):
        parts.append(f"Top X:{m.get('top_x') or '-'} Y:{m.get('top_y') or m.get('top_x') or '-'}")
    if not parts and m.get("main_bars"):
        parts.append(str(m["main_bars"]))
    return "; ".join(parts)


# ── Persistence & Project Quantity Resolution ─────────────────────────────────

def _storage_path(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / STORAGE_FILENAME


def load_raw(project_id: str) -> dict[str, Any]:
    path = _storage_path(project_id)
    if not path.is_file():
        return {"schema": SCHEMA_VERSION, "settings": dict(DEFAULT_SETTINGS), "members": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "schema": SCHEMA_VERSION,
                "settings": normalize_settings(data.get("settings")),
                "members": [
                    normalize_member(m, idx)
                    for idx, m in enumerate(data.get("members") or [])
                    if isinstance(m, Mapping)
                ],
                "updated_at": data.get("updated_at") or "",
            }
    except (OSError, ValueError):
        log.warning("rebar_details: failed reading %s", path, exc_info=True)
    return {"schema": SCHEMA_VERSION, "settings": dict(DEFAULT_SETTINGS), "members": []}


def save_raw(project_id: str, settings: Mapping[str, Any] | None, members: list[Mapping[str, Any]]) -> dict[str, Any]:
    norm_settings = normalize_settings(settings)
    seen_codes: set[str] = set()
    norm_members: list[dict[str, Any]] = []
    for idx, m in enumerate(members or []):
        if not isinstance(m, Mapping):
            continue
        nm = normalize_member(m, idx)
        code_k = nm["code"]
        if code_k in seen_codes:
            continue
        seen_codes.add(code_k)
        norm_members.append(nm)

    payload = {
        "schema": SCHEMA_VERSION,
        "settings": norm_settings,
        "members": norm_members,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    path = _storage_path(project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return payload


def save_rebar_details(
    project_id: str,
    settings: Mapping[str, Any] | None,
    members: list[Mapping[str, Any]],
) -> dict[str, Any]:
    """Atomically save structural_rebar.json (alias for ``save_raw``)."""
    return save_raw(project_id, settings, members)


def _norm_sheet_key(sid: Any) -> str:
    s = str(sid or "").strip()
    return s[:-2] if s.endswith("#1") else s


def resolve_project_rebar(
    project_id: str,
    *,
    ann: Mapping[str, Any] | None = None,
    sheet_info: Mapping[str, tuple[str, str]] | None = None,
    sheet_levels: Mapping[str, Any] | None = None,
    sheet_titles: Mapping[str, str] | None = None,
    vocab: set[str] | None = None,
) -> dict[str, Any]:
    """Load rebar details, compute engineering factors, and resolve quantities from Canvas / overrides."""
    import boq_export
    import main as _main

    with project_write_lock(project_id):
        raw = load_raw(project_id)
    if ann is None:
        with project_write_lock(project_id), _main._ANN_LOCK:
            ann = _main._read_annotations(project_id)
    if sheet_info is None:
        s_info: dict[str, tuple[str, str]] = {}
        try:
            import plan_index
            for sh in plan_index.summary(project_id).get("sheets") or []:
                sid = str(sh.get("sheet_id") or sh.get("key") or "")
                if sid:
                    s_info[sid] = (str(sh.get("sheet_no") or "").strip(), str(sh.get("title") or "").strip())
        except Exception:  # noqa: BLE001
            s_info = {}
    else:
        s_info = dict(sheet_info)

    s_levels = sheet_levels if sheet_levels is not None else (
        ann.get("sheet_levels") if isinstance(ann.get("sheet_levels"), dict) else {}
    )
    s_titles = sheet_titles if sheet_titles is not None else {sid: info[1] for sid, info in s_info.items()}
    s_vocab = vocab if vocab is not None else {
        str(x).strip() for x in (ann.get("shape_labels") or []) if isinstance(x, str) and x.strip()
    }

    conds = {
        str(c.get("id")): c
        for c in (ann.get("conditions") or [])
        if isinstance(c, Mapping) and c.get("id")
    }
    upp_by_sheet = {
        str(s.get("sheet_id")): float(s.get("units_per_px") or 0)
        for s in (ann.get("sheets") or [])
        if isinstance(s, Mapping) and s.get("sheet_id")
    }
    cond_by_tag: dict[str, str] = {}
    for cid, c in conds.items():
        for t in (c.get("rebar_code"), c.get("finish_tag"), c.get("tag")):
            tk = str(t or "").strip().upper()
            if tk and tk not in cond_by_tag:
                cond_by_tag[tk] = cid

    source_dir = store.PROJECTS_DIR / project_id / "source"
    frames: dict[str, tuple[float, float]] = {}

    shapes_by_cond: dict[str, list[dict[str, Any]]] = {}
    for sh in ann.get("shapes") or []:
        if not isinstance(sh, Mapping):
            continue
        origin = sh.get("origin") if isinstance(sh.get("origin"), Mapping) else {}
        if origin.get("rejected") or origin.get("reviewed") is False:
            continue
        cid = str(sh.get("condition_id") or "")
        if not cid or cid not in conds:
            continue
        cond = conds[cid]
        sid = str(sh.get("sheet_id") or "")
        area, room = boq_export._resolve_shape_area_room(sh, cond, s_levels, s_titles, s_vocab)
        qty_val, unit_str, role_str = boq_export._shape_qty(sh, cond, source_dir, upp_by_sheet, frames, "metric")
        shapes_by_cond.setdefault(cid, []).append({
            "sheet_id": _norm_sheet_key(sid),
            "sheet_label": boq_export._display_sheet(sid, s_info),
            "area": area,
            "room": room,
            "qty": float(qty_val or 0.0),
            "unit": unit_str,
            "role": role_str,
        })

    settings = raw["settings"]
    deduct_joints = bool(settings.get("deduct_joints", False))

    # Infer project-level default joint dimensions from peer members when individual members omit them
    beam_depths_mm = [_num(m.get("depth_mm"), 0.0) for m in raw["members"] if m.get("type") == "beam" and _num(m.get("depth_mm"), 0.0) > 0]
    col_widths_mm = [_num(m.get("width_mm"), 0.0) for m in raw["members"] if m.get("type") == "column" and _num(m.get("width_mm"), 0.0) > 0]
    slab_thicks_mm = [_num(m.get("thickness_mm"), 0.0) for m in raw["members"] if m.get("type") == "slab" and _num(m.get("thickness_mm"), 0.0) > 0]
    default_beam_depth_mm = (sum(beam_depths_mm) / len(beam_depths_mm)) if beam_depths_mm else 0.0
    default_col_width_mm = (sum(col_widths_mm) / len(col_widths_mm)) if col_widths_mm else 0.0
    default_slab_thick_mm = (sum(slab_thicks_mm) / len(slab_thicks_mm)) if slab_thicks_mm else 0.0

    # Pre-compute project-level slab beam/column overlap area when slabs don't carry explicit overlap_area_m2
    project_col_plan_area_m2 = 0.0
    project_beam_plan_area_m2 = 0.0
    project_slab_gross_area_m2 = 0.0
    for _m in raw["members"]:
        _mt = _m.get("type")
        _q = float(_m.get("quantity_override") or 0.0)
        if _mt == "column":
            _cnt = int(_m.get("measured_count") or 0)
            if _cnt <= 0 and _q > 0:
                _cnt = max(1, int(round(_q / max(0.5, _num(_m.get("height_m"), 3.5)))))
            project_col_plan_area_m2 += _cnt * (_num(_m.get("width_mm"), 0.0) / 1000.0) * (_num(_m.get("depth_mm"), 0.0) / 1000.0)
        elif _mt == "beam":
            _blen = float(_m.get("measured_length_m") or _q or 0.0)
            _sp = max(0.8, _num(_m.get("measured_avg_span_m"), settings.get("beam_default_span_m", 5.0)))
            _cw_m = (_num(_m.get("column_width_mm"), default_col_width_mm)) / 1000.0
            _clear_ratio = max(0.0, _sp - _cw_m) / _sp if _sp > 0 else 1.0
            project_beam_plan_area_m2 += _blen * _clear_ratio * (_num(_m.get("width_mm"), 0.0) / 1000.0)
        elif _mt == "slab":
            project_slab_gross_area_m2 += float(_m.get("measured_area_m2") or _q or 0.0)
    project_slab_overlap_m2 = project_col_plan_area_m2 + project_beam_plan_area_m2

    resolved_members: list[dict[str, Any]] = []
    covered_condition_ids: set[str] = set()
    covered_tags: set[str] = set()
    totals_by_dia: dict[str, dict[str, Any]] = {}
    total_gross_concrete = 0.0
    total_gross_formwork = 0.0
    total_net_concrete = 0.0
    total_net_formwork = 0.0
    total_concrete = 0.0
    total_formwork = 0.0
    total_rebar = 0.0
    total_net_rebar = 0.0
    total_lap_splice = 0.0
    total_hook_anchorage = 0.0
    total_overlap = 0.0
    total_waste = 0.0

    for idx, mem in enumerate(raw["members"]):
        metrics_mem = dict(mem)
        if mem["type"] == "column" and not metrics_mem.get("beam_depth_mm") and default_beam_depth_mm > 0:
            metrics_mem["beam_depth_mm"] = default_beam_depth_mm
        elif mem["type"] in ("beam", "tie_beam"):
            if not metrics_mem.get("column_width_mm") and default_col_width_mm > 0:
                metrics_mem["column_width_mm"] = default_col_width_mm
            if mem["type"] == "beam" and not metrics_mem.get("slab_thickness_mm") and default_slab_thick_mm > 0:
                metrics_mem["slab_thickness_mm"] = default_slab_thick_mm
        elif mem["type"] == "slab" and not metrics_mem.get("overlap_area_m2") and project_slab_overlap_m2 > 0 and project_slab_gross_area_m2 > 0:
            _sa = float(mem.get("measured_area_m2") or mem.get("quantity_override") or 0.0)
            if _sa > 0:
                metrics_mem["measured_area_m2"] = _sa
                metrics_mem["overlap_area_m2"] = project_slab_overlap_m2 * (_sa / project_slab_gross_area_m2)

        metrics = compute_member_metrics(metrics_mem, settings)
        linked_cid = mem.get("linked_condition_id") or ""
        if not linked_cid or linked_cid not in conds:
            linked_cid = cond_by_tag.get(mem["code"], "")

        canvas_shapes = shapes_by_cond.get(linked_cid, []) if linked_cid else []
        by_area: dict[str, dict[str, Any]] = {}
        by_sheet_raw: dict[str, dict[str, Any]] = {}
        qty_source = "manual"
        measured_qty = 0.0

        if canvas_shapes:
            qty_source = "canvas"
            covered_condition_ids.add(linked_cid)
            cond_tag = str(conds[linked_cid].get("finish_tag") or "").strip()
            if cond_tag:
                covered_tags.add(cond_tag)
            covered_tags.add(mem["code"])

            for cs in canvas_shapes:
                q_raw = float(cs["qty"] or 0.0)
                if q_raw == 0:
                    continue
                if mem["type"] == "column" and cs["unit"] == "EA":
                    eff_q = q_raw * float(mem.get("height_m") or 3.5)
                    sh_cnt = int(round(q_raw))
                else:
                    eff_q = q_raw
                    sh_cnt = int(round(q_raw)) if cs["unit"] == "EA" else 1
                area_cs = cs["area"]
                if mem["type"] in ("bored_pile", "driven_pile"):
                    area_cs = "Foundation / Substructure"
                elif mem["type"] in ("footing", "tie_beam") and not is_ground_or_basement_area(area_cs):
                    area_cs = "Foundation / Substructure"
                sl = by_area.setdefault(area_cs, {"area": area_cs, "qty": 0.0, "sheets": set(), "rooms": set()})
                sl["qty"] += eff_q
                if cs["sheet_label"]:
                    sl["sheets"].add(cs["sheet_label"])
                if cs["room"]:
                    sl["rooms"].add(cs["room"])
                sk = cs.get("sheet_id") or ""
                if sk:
                    sb = by_sheet_raw.setdefault(sk, {
                        "sheet_id": sk,
                        "sheet_no": cs["sheet_label"] or "",
                        "floor_name": cs["area"] or "",
                        "count": 0,
                        "span_count": 0,
                        "height_m": float(mem.get("height_m") or 0.0),
                        "qty": 0.0,
                    })
                    sb["qty"] += eff_q
                    sb["count"] += sh_cnt
                    if mem["type"] in ("beam", "tie_beam"):
                        sb["span_count"] += 1
            measured_qty = sum(sl["qty"] for sl in by_area.values())

        # Fallback to explicit override, geometric plan measurement, or AI tag counts when canvas shapes don't provide quantity
        if measured_qty <= 0:
            default_area = "Foundation / Substructure" if mem["type"] in ("bored_pile", "driven_pile") else "General / Unassigned"
            if mem.get("quantity_override") is not None and mem["quantity_override"] > 0:
                qty_source = "override"
                measured_qty = float(mem["quantity_override"])
                by_area = {default_area: {"area": default_area, "qty": measured_qty, "sheets": set(), "rooms": set()}}
                if linked_cid:
                    covered_condition_ids.add(linked_cid)
                covered_tags.add(mem["code"])
            elif (
                (mem["type"] in ("column", "beam", "tie_beam", "bored_pile", "driven_pile") and float(mem.get("measured_length_m") or 0.0) > 0)
                or (mem["type"] == "slab" and float(mem.get("measured_area_m2") or 0.0) > 0)
                or (mem["type"] == "footing" and int(mem.get("measured_count") or 0) > 0)
            ):
                qty_source = "plan_measured"
                fb_rows = mem.get("floor_breakdown") or []
                for fb in fb_rows:
                    if not isinstance(fb, Mapping):
                        continue
                    area_nm = str(fb.get("floor_name") or default_area)
                    if mem["type"] in ("bored_pile", "driven_pile"):
                        area_nm = "Foundation / Substructure"
                    elif mem["type"] in ("footing", "tie_beam") and not is_ground_or_basement_area(area_nm):
                        area_nm = "Foundation / Substructure"
                    if mem["type"] in ("column", "beam", "tie_beam", "bored_pile", "driven_pile"):
                        q_val = float(fb.get("length_m") or 0.0)
                    elif mem["type"] == "slab":
                        q_val = float(fb.get("area_m2") or 0.0)
                    else:
                        q_val = float(fb.get("count") or 0.0)
                    if q_val <= 0:
                        continue
                    sl = by_area.setdefault(area_nm, {"area": area_nm, "qty": 0.0, "sheets": set(), "rooms": set()})
                    sl["qty"] += q_val
                    sh_lbl = str(fb.get("sheet_no") or fb.get("sheet_id") or "").strip()
                    if sh_lbl:
                        sl["sheets"].add(sh_lbl)
                    sk = _norm_sheet_key(fb.get("sheet_id") or "")
                    if sk:
                        sb = by_sheet_raw.setdefault(sk, {
                            "sheet_id": sk,
                            "sheet_no": str(fb.get("sheet_no") or "").strip(),
                            "floor_name": area_nm,
                            "count": 0,
                            "span_count": 0,
                            "height_m": float(fb.get("height_m") or mem.get("height_m") or 0.0),
                            "qty": 0.0,
                        })
                        sb["qty"] += q_val
                        sb["count"] += int(fb.get("count") or 0)
                        if mem["type"] in ("beam", "tie_beam"):
                            sb["span_count"] += int(fb.get("count") or 0)
                        if fb.get("height_m"):
                            sb["height_m"] = float(fb["height_m"])
                measured_qty = sum(sl["qty"] for sl in by_area.values())
                if measured_qty <= 0:
                    if mem["type"] in ("column", "beam", "tie_beam", "bored_pile", "driven_pile"):
                        measured_qty = float(mem.get("measured_length_m") or 0.0)
                    elif mem["type"] == "slab":
                        measured_qty = float(mem.get("measured_area_m2") or 0.0)
                    else:
                        measured_qty = float(mem.get("measured_count") or 0.0)
                    by_area = {default_area: {"area": default_area, "qty": measured_qty, "sheets": set(), "rooms": set()}}
                if linked_cid:
                    covered_condition_ids.add(linked_cid)
                covered_tags.add(mem["code"])
            elif mem["type"] in ("bored_pile", "driven_pile") and int(mem.get("pile_count") or 0) > 0 and float(mem.get("pile_length_m") or 0.0) > 0:
                qty_source = "pile_schedule"
                measured_qty = round(int(mem["pile_count"]) * float(mem["pile_length_m"]), 4)
                by_area = {"Foundation / Substructure": {"area": "Foundation / Substructure", "qty": measured_qty, "sheets": set(), "rooms": set()}}
                if linked_cid:
                    covered_condition_ids.add(linked_cid)
                covered_tags.add(mem["code"])
            elif mem.get("area_counts") or (mem.get("ai_count") is not None and mem["ai_count"] > 0):
                qty_source = "ai_count"
                ac_map = dict(mem.get("area_counts") or {})
                if not ac_map and mem.get("ai_count"):
                    ac_map = {default_area: float(mem["ai_count"])}
                for area_nm, cnt_val in ac_map.items():
                    target_area = "Foundation / Substructure" if mem["type"] in ("bored_pile", "driven_pile") else area_nm
                    if mem["type"] == "column":
                        q_use = cnt_val * float(mem.get("height_m") or 3.5)
                    elif mem["type"] in ("bored_pile", "driven_pile") and float(mem.get("pile_length_m") or 0.0) > 0:
                        q_use = cnt_val * float(mem["pile_length_m"])
                    else:
                        q_use = float(cnt_val)
                    sl = by_area.setdefault(target_area, {"area": target_area, "qty": 0.0, "sheets": set(), "rooms": set()})
                    sl["qty"] += q_use
                measured_qty = sum(sl["qty"] for sl in by_area.values())
                if linked_cid:
                    covered_condition_ids.add(linked_cid)
                covered_tags.add(mem["code"])

        area_breakdown = [
            {
                "area": sl["area"],
                "qty": round(sl["qty"], 4),
                "sheets": sorted(sl["sheets"]),
                "rooms": sorted(sl["rooms"]),
            }
            for sl in sorted(by_area.values(), key=lambda x: boq_export.area_sort_key(x["area"]))
            if round(sl["qty"], 4) != 0
        ]

        # When a column spans sheets with different story heights (e.g. 1.4m Pedestal + 4.0m LG),
        # compute per-sheet metrics with each sheet's actual height so lap splices & totals stay exact.
        use_per_sheet_col_metrics = (
            mem["type"] == "column"
            and len(by_sheet_raw) >= 1
            and any(
                float(sb.get("height_m") or 0.0) > 0
                and (
                    abs(float(sb.get("height_m") or 0.0) - float(mem.get("height_m") or 0.0)) > 0.05
                    or str(sb.get("floor_name") or "").strip().lower() == "pedestal"
                )
                for sb in by_sheet_raw.values()
            )
        )

        sheet_breakdown: dict[str, dict[str, Any]] = {}
        sheet_metrics_list: list[tuple[float, dict[str, Any]]] = []
        for sk, sb in by_sheet_raw.items():
            sq = float(sb.get("qty") or 0.0)
            if sq <= 0:
                continue
            sh_h = float(sb.get("height_m") or 0.0)
            sh_floor = str(sb.get("floor_name") or "").strip()
            if use_per_sheet_col_metrics and sh_h > 0:
                sh_mem = {
                    **metrics_mem,
                    "height_m": sh_h,
                    "floor_tag": "PEDESTAL" if sh_floor.lower() == "pedestal" else (mem.get("floor_tag") or ""),
                }
                sh_met = compute_member_metrics(sh_mem, settings)
            else:
                sh_met = metrics
            sheet_metrics_list.append((sq, sh_met))
            sheet_breakdown[sk] = {
                "sheet_id": sk,
                "sheet_no": sb.get("sheet_no") or "",
                "floor_name": sh_floor,
                "count": int(sb.get("count") or 0),
                "span_count": int(sb.get("span_count") or 0),
                "height_m": round(sh_h, 3),
                "qty": round(sq, 4),
                "concrete_m3": round(sq * sh_met["concrete_unit_m3"], 3),
                "formwork_m2": round(sq * sh_met["formwork_unit_m2"], 3),
                "net_concrete_m3": round(sq * sh_met["net_concrete_unit_m3"], 3),
                "net_formwork_m2": round(sq * sh_met["net_formwork_unit_m2"], 3),
                "net_rebar_kg": round(sq * sh_met["net_kg_per_unit"], 2),
                "lap_splice_kg": round(sq * sh_met["lap_splice_kg_per_unit"], 2),
                "hook_anchorage_kg": round(sq * sh_met["hook_anchorage_kg_per_unit"], 2),
                "overlap_kg": round(sq * sh_met["overlap_kg_per_unit"], 2),
                "waste_kg": round(sq * sh_met["waste_kg_per_unit"], 2),
                "rebar_kg": round(sq * sh_met["rebar_unit_kg"], 2),
            }

        if use_per_sheet_col_metrics and sheet_metrics_list:
            mem_gross_conc = round(sum(sb["concrete_m3"] for sb in sheet_breakdown.values()), 3)
            mem_gross_form = round(sum(sb["formwork_m2"] for sb in sheet_breakdown.values()), 3)
            mem_net_conc = round(sum(sb["net_concrete_m3"] for sb in sheet_breakdown.values()), 3)
            mem_net_form = round(sum(sb["net_formwork_m2"] for sb in sheet_breakdown.values()), 3)
            mem_rebar = round(sum(sb["rebar_kg"] for sb in sheet_breakdown.values()), 2)
            mem_net = round(sum(sb["net_rebar_kg"] for sb in sheet_breakdown.values()), 2)
            mem_lap = round(sum(sb["lap_splice_kg"] for sb in sheet_breakdown.values()), 2)
            mem_hook = round(sum(sb["hook_anchorage_kg"] for sb in sheet_breakdown.values()), 2)
            mem_overlap = round(sum(sb["overlap_kg"] for sb in sheet_breakdown.values()), 2)
            mem_waste = round(sum(sb["waste_kg"] for sb in sheet_breakdown.values()), 2)
            for sq, sh_met in sheet_metrics_list:
                for bd in sh_met["bars_by_diameter"]:
                    dkey = bd["label"]
                    agg = totals_by_dia.setdefault(dkey, {
                        "label": dkey,
                        "dia_mm": bd["dia_mm"],
                        "grade": bd["grade"],
                        "unit_weight_kg_per_m": bd["unit_weight_kg_per_m"],
                        "total_kg": 0.0,
                        "net_kg": 0.0,
                        "overlap_kg": 0.0,
                    })
                    agg["total_kg"] = round(agg["total_kg"] + sq * bd["total_kg_per_unit"], 2)
                    agg["net_kg"] = round(agg["net_kg"] + sq * bd["net_kg_per_unit"], 2)
                    agg["overlap_kg"] = round(agg["overlap_kg"] + sq * bd["lap_hook_kg_per_unit"], 2)
        else:
            mem_gross_conc = round(measured_qty * metrics["concrete_unit_m3"], 3)
            mem_gross_form = round(measured_qty * metrics["formwork_unit_m2"], 3)
            mem_net_conc = round(measured_qty * metrics["net_concrete_unit_m3"], 3)
            mem_net_form = round(measured_qty * metrics["net_formwork_unit_m2"], 3)
            mem_rebar = round(measured_qty * metrics["rebar_unit_kg"], 2)
            mem_net = round(measured_qty * metrics["net_kg_per_unit"], 2)
            mem_lap = round(measured_qty * metrics["lap_splice_kg_per_unit"], 2)
            mem_hook = round(measured_qty * metrics["hook_anchorage_kg_per_unit"], 2)
            mem_overlap = round(measured_qty * metrics["overlap_kg_per_unit"], 2)
            mem_waste = round(measured_qty * metrics["waste_kg_per_unit"], 2)
            for bd in metrics["bars_by_diameter"]:
                dkey = bd["label"]
                agg = totals_by_dia.setdefault(dkey, {
                    "label": dkey,
                    "dia_mm": bd["dia_mm"],
                    "grade": bd["grade"],
                    "unit_weight_kg_per_m": bd["unit_weight_kg_per_m"],
                    "total_kg": 0.0,
                    "net_kg": 0.0,
                    "overlap_kg": 0.0,
                })
                agg["total_kg"] = round(agg["total_kg"] + measured_qty * bd["total_kg_per_unit"], 2)
                agg["net_kg"] = round(agg["net_kg"] + measured_qty * bd["net_kg_per_unit"], 2)
                agg["overlap_kg"] = round(agg["overlap_kg"] + measured_qty * bd["lap_hook_kg_per_unit"], 2)

        mem_conc = mem_net_conc if deduct_joints else mem_gross_conc
        mem_form = mem_net_form if deduct_joints else mem_gross_form
        total_gross_concrete += mem_gross_conc
        total_gross_formwork += mem_gross_form
        total_net_concrete += mem_net_conc
        total_net_formwork += mem_net_form
        total_concrete += mem_conc
        total_formwork += mem_form
        total_rebar += mem_rebar
        total_net_rebar += mem_net
        total_lap_splice += mem_lap
        total_hook_anchorage += mem_hook
        total_overlap += mem_overlap
        total_waste += mem_waste

        resolved_members.append({
            **mem,
            "linked_condition_id": linked_cid,
            "metrics": metrics,
            "spec_summary": format_rebar_spec_summary(mem),
            "measured_qty": round(measured_qty, 4),
            "qty_source": qty_source,
            "area_breakdown": area_breakdown,
            "sheet_breakdown": sheet_breakdown,
            "total_concrete_m3": mem_conc,
            "total_formwork_m2": mem_form,
            "gross_concrete_m3": mem_gross_conc,
            "gross_formwork_m2": mem_gross_form,
            "net_concrete_m3": mem_net_conc,
            "net_formwork_m2": mem_net_form,
            "total_net_rebar_kg": mem_net,
            "total_lap_splice_kg": mem_lap,
            "total_hook_anchorage_kg": mem_hook,
            "total_overlap_kg": mem_overlap,
            "total_waste_kg": mem_waste,
            "total_rebar_kg": mem_rebar,
        })

    diameter_summary = []
    stock_m = settings["stock_length_m"]
    for item in sorted(totals_by_dia.values(), key=lambda x: (x["dia_mm"], x["label"])):
        uw = item["unit_weight_kg_per_m"] or bar_unit_weight_kg_per_m(item["dia_mm"])
        est_m = round(item["total_kg"] / uw, 2) if uw > 0 else 0.0
        est_bars = round(est_m / stock_m, 1) if stock_m > 0 else 0.0
        diameter_summary.append({
            **item,
            "total_length_m": est_m,
            "estimated_stock_bars": est_bars,
        })

    # Build per-sheet summary across all resolved members for the Structural workspace tab
    sheets_agg: dict[str, dict[str, Any]] = {}
    s_info_norm = {_norm_sheet_key(k): v for k, v in s_info.items()}
    # Supplement sheet metadata from _collect_all_sheets when plan_index.summary is empty
    if not s_info_norm:
        try:
            for sh in _collect_all_sheets(project_id, {}):
                sk = _norm_sheet_key(sh.get("sheet_id") or "")
                if sk:
                    s_info_norm[sk] = (str(sh.get("sheet_no") or "").strip(), str(sh.get("title") or "").strip())
        except Exception:  # noqa: BLE001
            pass

    for rm in resolved_members:
        sb_map = rm.get("sheet_breakdown") or {}
        for sk, sb in sb_map.items():
            if float(sb.get("qty") or 0.0) <= 0:
                continue
            info_no, info_title = s_info_norm.get(sk, ("", ""))
            entry = sheets_agg.setdefault(sk, {
                "sheet_id": sk,
                "sheet_no": sb.get("sheet_no") or info_no or "",
                "sheet_title": info_title or "",
                "floor_name": sb.get("floor_name") or "",
                "member_count": 0,
                "concrete_m3": 0.0,
                "formwork_m2": 0.0,
                "net_rebar_kg": 0.0,
                "lap_splice_kg": 0.0,
                "hook_anchorage_kg": 0.0,
                "overlap_kg": 0.0,
                "waste_kg": 0.0,
                "rebar_kg": 0.0,
                "items": [],
            })
            entry["member_count"] += 1
            entry["concrete_m3"] = round(entry["concrete_m3"] + float(sb.get("concrete_m3") or 0.0), 3)
            entry["formwork_m2"] = round(entry["formwork_m2"] + float(sb.get("formwork_m2") or 0.0), 3)
            entry["net_rebar_kg"] = round(entry["net_rebar_kg"] + float(sb.get("net_rebar_kg") or 0.0), 2)
            entry["lap_splice_kg"] = round(entry["lap_splice_kg"] + float(sb.get("lap_splice_kg") or 0.0), 2)
            entry["hook_anchorage_kg"] = round(entry["hook_anchorage_kg"] + float(sb.get("hook_anchorage_kg") or 0.0), 2)
            entry["overlap_kg"] = round(entry["overlap_kg"] + float(sb.get("overlap_kg") or 0.0), 2)
            entry["waste_kg"] = round(entry["waste_kg"] + float(sb.get("waste_kg") or 0.0), 2)
            entry["rebar_kg"] = round(entry["rebar_kg"] + float(sb.get("rebar_kg") or 0.0), 2)
            entry["items"].append({
                "code": rm["code"],
                "type": rm["type"],
                "name": rm["name"],
                "floor_tag": rm.get("floor_tag") or "",
                "count": int(sb.get("count") or 0),
                "span_count": int(sb.get("span_count") or 0),
                "height_m": float(sb.get("height_m") or rm.get("height_m") or 0.0),
                "qty": float(sb.get("qty") or 0.0),
                "basis_unit": rm["metrics"]["basis_unit"],
                "concrete_m3": float(sb.get("concrete_m3") or 0.0),
                "formwork_m2": float(sb.get("formwork_m2") or 0.0),
                "net_rebar_kg": float(sb.get("net_rebar_kg") or 0.0),
                "overlap_kg": float(sb.get("overlap_kg") or 0.0),
                "rebar_kg": float(sb.get("rebar_kg") or 0.0),
                "spec_summary": rm.get("spec_summary") or "",
            })

    def _sheet_sort_key(sh: Mapping[str, Any]) -> tuple[int, str, str]:
        sid = str(sh.get("sheet_id") or "")
        m_p = re.search(r"#(\d+)$", sid)
        pno = int(m_p.group(1)) if m_p else 1
        return (pno, str(sh.get("sheet_no") or ""), sid)

    sheets_summary = []
    for sh in sorted(sheets_agg.values(), key=_sheet_sort_key):
        sh["rebar_ton"] = round(sh["rebar_kg"] / 1000.0, 3)
        sheets_summary.append(sh)

    lc_spec = inspect_project_lean_concrete_spec(store.PROJECTS_DIR / project_id)
    if "lean_concrete_thickness_mm" in (raw.get("settings") or {}):
        lc_spec = {**lc_spec, "thickness_mm": float(settings.get("lean_concrete_thickness_mm", 50.0)), "source": "user_setting"}
    else:
        settings["lean_concrete_thickness_mm"] = float(lc_spec.get("thickness_mm", 50.0))

    return {
        "schema": SCHEMA_VERSION,
        "project_id": project_id,
        "settings": settings,
        "lean_concrete": lc_spec,
        "members": resolved_members,
        "sheets_summary": sheets_summary,
        "covered_condition_ids": sorted(covered_condition_ids),
        "covered_tags": sorted(covered_tags),
        "totals": {
            "member_count": len(resolved_members),
            "sheet_count": len(sheets_summary),
            "concrete_m3": round(total_concrete, 2),
            "formwork_m2": round(total_formwork, 2),
            "gross_concrete_m3": round(total_gross_concrete, 2),
            "gross_formwork_m2": round(total_gross_formwork, 2),
            "net_concrete_m3": round(total_net_concrete, 2),
            "net_formwork_m2": round(total_net_formwork, 2),
            "joint_deduction_concrete_m3": round(total_gross_concrete - total_net_concrete, 2),
            "joint_deduction_formwork_m2": round(total_gross_formwork - total_net_formwork, 2),
            "net_rebar_kg": round(total_net_rebar, 2),
            "lap_splice_kg": round(total_lap_splice, 2),
            "hook_anchorage_kg": round(total_hook_anchorage, 2),
            "overlap_kg": round(total_overlap, 2),
            "waste_kg": round(total_waste, 2),
            "rebar_kg": round(total_rebar, 2),
            "rebar_ton": round(total_rebar / 1000.0, 3),
            "by_diameter": diameter_summary,
        },
        "updated_at": raw.get("updated_at") or "",
    }


# ── AI Vision + CAD Extraction ────────────────────────────────────────────────

_REBAR_EXTRACT_PROMPT = """Analyze this structural concrete reinforcement detail / schedule drawing sheet.
Read EVERY column, beam, tie beam / sloof, pile cap / footing, and slab member type table or drawn cross-section detail on this sheet
(including Indonesian KOLOM, BALOK, SLOOF, PONDASI / PILE CAP / FOOTPLAT, PELAT LANTAI and English schedules).

Return ONLY a valid JSON object with this exact shape:
{
  "members": [
    {
      "code": "K1",
      "type": "column | beam | tie_beam | footing | slab | bored_pile | driven_pile",
      "name": "Column K1 (400x400 mm)",
      "concrete_grade": "K-300 / fc' 25 MPa",
      "width_mm": 400,
      "depth_mm": 400,
      "length_mm": 0,
      "thickness_mm": 0,
      "height_m": 3.5,
      "legs_x": 2,
      "legs_y": 2,
      "main_bars": "12D16",
      "stirrups_end": "D10-100",
      "stirrups_mid": "D10-150",
      "top_support": "4D16",
      "top_mid": "2D16",
      "bot_support": "2D16",
      "bot_mid": "4D16",
      "side_bars": "",
      "bot_x": "D13-150",
      "bot_y": "D13-150",
      "top_x": "",
      "top_y": "",
      "bbox": [0.1, 0.1, 0.4, 0.4],
      "notes": ""
    }
  ]
}

Rules:
- Convert all section dimensions to millimeters (e.g. 40x60 cm -> width_mm: 400, depth_mm: 600).
- Bar type & mesh accuracy:
  * Distinguish plain round bars (`Ø`/`P`, e.g. `Ø10-150`, `P8-100`) from deformed bars (`D`/`BJTD`, e.g. `D16`, `12D19`). Never silently swap `Ø`/`P` and `D`.
  * Distinguish welded wiremesh (`M8-150`, `M10-150`) from loose spaced rebar (`Ø10-150`, `D13-150`).
  * Distinguish single-layer vs double-layer (`2×` / `2 lapis` / `T&B` / top + bottom) slab mats; populate `top_x`/`top_y` as well as `bot_x`/`bot_y` when double-layer.
- For beams & tie_beam:
  * Preserve exact Indonesian/English beam schedule columns: `TUMPUAN` = support (`top_support`, `bot_support`, `stirrups_end`), `LAPANGAN` = mid-span (`top_mid`, `bot_mid`, `stirrups_mid`), `ATAS` = top, `BAWAH` = bottom, `SENGKANG`/`BEGEL` = stirrups (`stirrups_end`, `stirrups_mid`), `PINGGANG` = side web bars (`side_bars`).
  * Handle merged/ditto cells carefully: `"` or a blank cell visually carried down in a merged row inherits the value above, whereas `-` / `—` / `none` means explicitly NO bar in that slot (leave empty `""`).
  * If only a single main bar row is given, put it in `main_bars`.
- For columns:
  * Put main vertical bars in `main_bars` (e.g. "12D16") and hoop/tie spacing in `stirrups_end` / `stirrups_mid` (and count `legs_x` / `legs_y` from internal crossties drawn in the section).
  * Capture compound stirrup/tie sets completely (closed outer hoop + inner diamond/crossties separated with `+` or spaces) so leg counts and steel weights are never dropped.
  * Capture floor-scoped column codes verbatim (e.g. `K1-LG`, `K1-1`, `K1-2`, `K1-M`) and note the applicable storey/floor range in `notes`.
  * Clearly mark practical/stiffener columns (e.g. `KP`, `Kolom Praktis`) and masonry lintel / tall-wall practical beams (`BL`, `Balok Lintel`, `BP`, `Balok Praktis` — excluding parapets by default; typically `11x11`/`11x15 cm`, `4D10 + Ø6-150`, measured in `m'`) in `notes` so they stay separated from primary structural columns (`K1`/`K2`) and beams (`B1`/`B2`) and are never double-counted.
- Joint & dimension accuracy:
  * Double-check member section dimensions (`width_mm`, `depth_mm`, `length_mm`, `thickness_mm`) against the printed units (`cm` vs `mm` vs `m`) to avoid 10x decimal typos (e.g. pile cap depth `700 mm`, not `7000 mm`).
  * Record the exact printed bar spacing and diameter (e.g. `D13-150`, `Ø10-100/150`) and never collapse separate `TUMPUAN` and `LAPANGAN` zones into one averaged spacing.
  * Note whether structural framing dimensions represent center-to-center gross spans (so joint deductions at beam-column and slab-beam intersections can be audited explicitly).
- For footings / pile caps: `width_mm` (B), `length_mm` (L), `depth_mm` (H), and mat bars in `bot_x`, `bot_y`, `top_x`, `top_y`.
- For slabs: `thickness_mm` and mesh/bars in `bot_x`, `bot_y`, `top_x`, `top_y` (e.g. "M8-150" or "Ø10-150").
- For foundation piles (`bored_pile` & `driven_pile`):
  * Cast-in-place `bored_pile` (Strauss / Bored Pile / Tiang Bor): extract `diameter_mm` (`ØD`), `pile_length_m` (`L`), `pile_count`, longitudinal `main_bars` (e.g. `10D13`), and helical `stirrups` (`SPIRAL D10-150/200`) — includes drilling (`m'`), cast-in-place concrete (`m³`), and rebar (`kg`), with zero formwork.
  * Precast `driven_pile` (Mini Pile / Spun Pile / Tiang Pancang): extract `width_mm`/`depth_mm` (`WxH`, e.g. `250x250`) or `diameter_mm` (`ØD`), `pile_length_m` (`L`), and `pile_count` — supply & driving (`m'`), no cast-in-place rebar/concrete/formwork.
  * Cross-check total pile count against pile caps (`PC2×2 + PC3×3 + PC4×4`, etc.) and flag any conflict across foundation drawings (e.g. Strauss/Bored Pile vs Precast Mini Pile) as a cited multiple-choice Question in the Questions tab.
- Preserve exact member codes (K1, K1-1, K2, KP, B1, TB1, PC1, S1, BP1, MP1, etc.).
- DO NOT extract (skip): general/typical detailing notes, stair rebar (`Tangga`), canopies (`Kanopi`), fences (`Pagar`), GWT/STP tanks, and facade fins (`Sirip Fasad`).
- If there are NO qualifying structural concrete member rebar details on this sheet, return {"members": []}."""

_STRUCTURAL_HINT_RE = re.compile(
    r"\b(?:STRUCTUR\w*|STRUKTUR|KOLOM|BALOK|SLOOF|PONDASI|PILE\s*CAP|FOOTING|FOOTPLAT|"
    r"SLAB|PELAT|REBAR|REINFORC\w*|TULANGAN|PEMBESIAN|DETAIL\s*(?:KOLOM|BALOK|PONDASI))\b",
    re.I,
)

_REBAR_SCHEDULE_DETAIL_RE = re.compile(
    r"\b(?:DETAIL\s+(?:PENULANGAN|PEMBESIAN|KOLOM|BALOK|PELAT|PLAT|PILE\s*CAP|PONDASI|FOOTING|SLOOF|TIE\s*BEAM|STRUKTUR)|"
    r"(?:COLUMN|BEAM|SLAB|FOOTING|PILE\s*CAP|REBAR|REINFORCEMENT|BAR\s*BENDING)\s*(?:SCHEDULE|DETAIL|DETAILS|TABLE)|"
    r"PENULANGAN|PEMBESIAN|DAFTAR\s+(?:TULANGAN|KOLOM|BALOK|PONDASI|PELAT)|TABEL\s+(?:KOLOM|BALOK|TULANGAN))\b",
    re.I,
)
_EXCLUDE_DETAIL_RE = re.compile(
    r"\b(?:TANGGA|STAIR|STAIRS|KANOPI|CANOPY|GROUND\s*WATER\s*TANK|GWT|SEPTIC|STP|"
    r"CATATAN|GENERAL\s+NOTES|COVER|DAFTAR\s+GAMBAR|SHEET\s+LIST|SITE\s+PLAN|"
    r"POTONGAN|SECTION|TAMPAK|ELEVATION|TOILET|RAMP|PARAPET|PAGAR|FENCE|"
    r"STANDAR[DT]?\s+DETAIL|TYPICAL\s+DETAIL|GENERAL\s+DETAIL|DETAIL\s+STANDAR|"
    r"SIRIP\s+FASAD|FACADE\s+FIN|MACHINE\s+FOUNDATION|PENINGGIAN\s+LANTAI)\b",
    re.I,
)
_PURE_PLAN_RE = re.compile(r"\b(?:DENAH|FLOOR\s+PLAN|FRAMING\s+PLAN|COLUMN\s+PLAN|BEAM\s+PLAN|SLAB\s+PLAN|LAYOUT\s+PLAN)\b", re.I)


def _sheet_pdf_page(project_id: str, sheet_id: str) -> tuple[Path, int]:
    from canvas_export import _parse_key
    fname, p0 = _parse_key(sheet_id)
    return store.PROJECTS_DIR / project_id / "source" / Path(fname).name, p0 + 1


def _load_vision_cache_by_sheet(project_id: str) -> dict[str, dict[str, Any]]:
    """Load all cached plan_index v2/v3 vision JSONs for active (non-superseded) sheets of ``project_id``."""
    out: dict[str, dict[str, Any]] = {}
    superseded_files: set[str] = set()
    try:
        rec = store.get_project(project_id) or {}
        for sf in rec.get("source_files") or []:
            if isinstance(sf, Mapping) and sf.get("superseded_by") and sf.get("name"):
                superseded_files.add(str(sf["name"]).strip())
    except Exception:  # noqa: BLE001
        pass
    cache_dir = store.PROJECTS_DIR / project_id / "index" / "plan_index_vision_cache"
    if cache_dir.is_dir():
        # Read v2 first, then v3 so v3 wins
        files = sorted(cache_dir.glob("*.json"), key=lambda p: (1 if ".v3." in p.name else 0, p.name))
        for fp in files:
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("sheet"):
                    skey = str(data["sheet"])
                    fname = skey.split("#", 1)[0].strip()
                    if superseded_files and fname in superseded_files:
                        continue
                    out[skey] = data
            except (OSError, ValueError):
                continue
    return out


def _normalize_floor_tag(raw: str) -> tuple[str, str]:
    """Normalize a floor qualifier like 'LANTAI - LG' or 'LANTAI - 2' into (short_tag, display_label)."""
    s = re.sub(r"\s+", " ", str(raw or "").strip()).upper()
    if not s:
        return "", ""
    if re.search(r"\b(?:LG|L\.?G\.?|LOWER\s+GROUND|SEMI\s*BASEMENT)\b", s):
        return "LG", "Lantai LG"
    if re.search(r"\b(?:UG|U\.?G\.?|UPPER\s+GROUND)\b", s):
        return "UG", "Lantai UG"
    if re.search(r"\b(?:GF|G\.?F\.?|GROUND\s*FLOOR|DASAR)\b", s):
        return "GF", "Ground Floor"
    if re.search(r"\b(?:MEP|M)\b", s) and not re.search(r"\bMEZZ", s):
        return "M", "Lantai M / MEP"
    if re.search(r"\bMEZZ", s):
        return "MEZZ", "Mezzanine"
    if re.search(r"\b(?:ATAP|ROOF|DAK)\b", s):
        return "R", "Roof"
    m_b = re.search(r"\b(?:BASEMENT|B)\s*[-]?\s*(\d+)\b", s)
    if m_b:
        return f"B{int(m_b.group(1))}", f"Basement {int(m_b.group(1))}"
    m_n = re.search(r"\b(?:LANTAI|LT\.?|LEVEL|LVL\.?|L)\s*[-]?\s*(\d{1,2})\b", s)
    if m_n:
        n = int(m_n.group(1))
        return str(n), f"Lantai {n}"
    m_d = re.fullmatch(r"(\d{1,2})", s)
    if m_d:
        n = int(m_d.group(1))
        return str(n), f"Lantai {n}"
    return "", ""


def _parse_dims_mm(text: str) -> tuple[float, float] | None:
    m = re.search(r"(\d{2,4})\s*[xX×]\s*(\d{2,4})", str(text or ""))
    if not m:
        return None
    a, b = float(m.group(1)), float(m.group(2))
    # Convert cm (e.g. 40x60) to mm if both are small
    if a <= 90 and b <= 120:
        a *= 10.0
        b *= 10.0
    return a, b


def _clean_bar_cell(val: Any) -> str:
    s = re.sub(r"\s+", " ", str(val or "").strip())
    if not s or s in ("-", "—", "none", "None", "N/A"):
        return ""
    # Normalize "24 D 25" -> "24D25", "D13 - 100" -> "D13-100"
    s = re.sub(r"(\d+)\s+(D|Ø|P|T|R|Y)\s*(\d+)", r"\1\2\3", s, flags=re.I)
    s = re.sub(r"(D|Ø|P|T|R|Y|M)\s*(\d+)\s*[-@]\s*(\d+)", r"\1\2-\3", s, flags=re.I)
    return s


def _estimate_column_legs(
    main_bars: str,
    width_mm: float = 0.0,
    depth_mm: float = 0.0,
    cover_mm: float = 40.0,
) -> tuple[int, int]:
    """Estimate column stirrup leg counts using ACI 318 / SNI 2847 §18.7.5.2(e) (hx <= 350 mm)."""
    specs = parse_bar_spec(main_bars)
    total = sum(int(s.get("count") or 0) for s in specs if s.get("kind") == "count")
    if total < 8:
        return 2, 2
    max_bars_side = max(2, (total // 4) + 1)
    if width_mm > 0 and depth_mm > 0:
        core_b = max(40.0, float(width_mm) - 2.0 * float(cover_mm or 40.0))
        core_h = max(40.0, float(depth_mm) - 2.0 * float(cover_mm or 40.0))
        lx = min(max_bars_side, max(2, int(math.ceil(core_b / 350.0)) + 1))
        ly = min(max_bars_side, max(2, int(math.ceil(core_h / 350.0)) + 1))
        return lx, ly
    if total >= 12:
        return 3, 3
    return 2, 2


def _pick_heavier_bar_spec(a: str, b: str) -> str:
    """Return the heavier bar spec between two zone columns (e.g. left vs right support)."""
    if not a:
        return b
    if not b:
        return a
    def _score(s: str) -> float:
        tot = 0.0
        for sp in parse_bar_spec(s):
            w = bar_unit_weight_kg_per_m(sp["dia_mm"])
            if sp["kind"] == "count":
                tot += sp["count"] * w
            elif sp["kind"] == "spaced":
                tot += (1000.0 / max(25.0, sp.get("spacing_mm") or 150.0)) * w
        return tot
    return a if _score(a) >= _score(b) else b


def _parse_indexed_structural_tables(sheet_id: str, cache_entry: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Deterministically parse structural column/beam/tie-beam/slab/footing tables from plan_index vision cache."""
    if not isinstance(cache_entry, Mapping):
        return []
    tables = cache_entry.get("tables") or []
    if not isinstance(tables, list) or not tables:
        return []

    extracted: list[dict[str, Any]] = []
    for tbl in tables:
        if not isinstance(tbl, Mapping):
            continue
        kind = str(tbl.get("kind") or "").lower()
        title = str(tbl.get("title") or "").strip()
        headers = [str(h or "").strip() for h in (tbl.get("headers") or [])]
        rows = [r for r in (tbl.get("rows") or []) if isinstance(r, list)]
        if not rows:
            continue
        hdr_blob = " ".join([title] + headers).upper()
        if kind != "structural" and not _STRUCTURAL_HINT_RE.search(hdr_blob):
            continue
        bbox = tbl.get("bbox") if isinstance(tbl.get("bbox"), list) and len(tbl["bbox"]) == 4 else None

        # ── Case A: Column schedule table (e.g. UKURAN KOLOM / TYPE KOLOM / BAWAH TENGAH ATAS) ──
        if re.search(r"\b(?:KOLOM|COLUMN)\b", hdr_blob):
            cur_col: dict[str, Any] | None = None

            def _flush_col() -> None:
                if cur_col and cur_col.get("code") and (cur_col.get("main_bars") or cur_col.get("stirrups_end")):
                    lx, ly = _estimate_column_legs(
                        cur_col.get("main_bars") or "",
                        _num(cur_col.get("width_mm"), 0.0),
                        _num(cur_col.get("depth_mm"), 0.0),
                        _num(cur_col.get("cover_mm"), 40.0),
                    )
                    cur_col.setdefault("legs_x", lx)
                    cur_col.setdefault("legs_y", ly)
                    extracted.append(normalize_member(cur_col, len(extracted)))

            for row in rows:
                cells = [str(c or "").strip() for c in row]
                c0 = cells[0] if cells else ""
                c0_up = c0.upper()
                vals = [_clean_bar_cell(c) for c in cells[1:]]
                non_empty_vals = [v for v in vals if v]

                # Sub-header row identifying a column type: "K1 550 X 550 LANTAI - LG" or "K2 350 x 350"
                m_col = re.match(
                    r"^(?:TYPE\s*(?:KOLOM|COLUMN)\s*[:=]?\s*)?([A-Z]{1,3}\d+[A-Z0-9\-]*)\b(.*)$",
                    c0_up,
                )
                is_prop_row = bool(re.search(r"\b(?:TULANGAN|MAIN|LONGITUDINAL|SENGKANG|BEGEL|STIRRUP|TIES|SELIMUT|COVER|DIMENSI|UKURAN|MUTU|BETON)\b", c0_up))
                if m_col and not is_prop_row and not non_empty_vals:
                    _flush_col()
                    base_code = m_col.group(1).strip().upper()
                    rest = m_col.group(2) or ""
                    dims = _parse_dims_mm(rest) or _parse_dims_mm(hdr_blob) or (400.0, 400.0)
                    fl_tag, fl_lbl = _normalize_floor_tag(rest)
                    full_code = f"{base_code}-{fl_tag}" if fl_tag else base_code
                    disp_name = (
                        f"Column {base_code} ({fl_lbl}, {int(dims[0])}x{int(dims[1])} mm)"
                        if fl_lbl
                        else f"Column {base_code} ({int(dims[0])}x{int(dims[1])} mm)"
                    )
                    cur_col = {
                        "code": full_code,
                        "plan_tag": base_code,
                        "floor_tag": fl_tag,
                        "type": "column",
                        "name": disp_name,
                        "width_mm": dims[0],
                        "depth_mm": dims[1],
                        "source_sheet": sheet_id,
                        "source_bbox": bbox,
                    }
                    continue

                if cur_col is None:
                    continue

                if re.search(r"\b(?:TULANGAN|MAIN|LONGITUDINAL)\b", c0_up) and non_empty_vals:
                    best_main = non_empty_vals[0]
                    for v in non_empty_vals[1:]:
                        best_main = _pick_heavier_bar_spec(best_main, v)
                    cur_col["main_bars"] = best_main
                elif re.search(r"\b(?:SENGKANG|BEGEL|STIRRUP|TIES|LINKS)\b", c0_up) and non_empty_vals:
                    # Columns: BAWAH (end), TENGAH (mid), ATAS (end)
                    end_s = _pick_heavier_bar_spec(vals[0] if len(vals) > 0 else "", vals[2] if len(vals) > 2 else "")
                    mid_s = vals[1] if len(vals) > 1 and vals[1] else end_s
                    cur_col["stirrups_end"] = end_s or non_empty_vals[0]
                    cur_col["stirrups_mid"] = mid_s or cur_col["stirrups_end"]
                elif re.search(r"\b(?:SELIMUT|COVER)\b", c0_up) and non_empty_vals:
                    m_cov = re.search(r"(\d+(?:\.\d+)?)", non_empty_vals[0])
                    if m_cov:
                        cur_col["cover_mm"] = float(m_cov.group(1))
            _flush_col()
            continue

        # ── Case B: Beam / Tie-Beam schedule table (e.g. UKURAN BALOK 350 x 700, TYPE BALOK: BU1-1, BU2-1...) ──
        if re.search(r"\b(?:BALOK|BEAM|SLOOF|TIE\s*BEAM|TUMPUAN|LAPANGAN)\b", hdr_blob):
            dims = _parse_dims_mm(headers[0] if headers else "") or _parse_dims_mm(title)
            codes: list[str] = []
            # Check title for a code if not in a TYPE BALOK row
            m_title_code = re.search(r"TYPE\s+BALOK\s*[:=]?\s*(.+)$", title, re.I)
            if m_title_code:
                codes = [c.strip().upper() for c in re.split(r"[,;/&]+", m_title_code.group(1)) if c.strip()]

            # Identify support/mid column indices from headers
            sup_cols: list[int] = []
            mid_cols: list[int] = []
            for h_idx, h_txt in enumerate(headers[1:], start=1):
                hu = h_txt.upper()
                if re.search(r"\b(?:TUMPUAN|SUP|END|KIRI|KANAN|LEFT|RIGHT)\b", hu):
                    sup_cols.append(h_idx)
                elif re.search(r"\b(?:LAPANGAN|MID|CENTER|TENGAH)\b", hu):
                    mid_cols.append(h_idx)
            if not sup_cols and len(headers) >= 4:
                sup_cols = [1, 3]
            if not mid_cols and len(headers) >= 3:
                mid_cols = [2]

            top_sup = top_mid = bot_sup = bot_mid = side_bars = stir_end = stir_mid = ""
            cover_mm: float | None = None

            def _flush_beam() -> None:
                nonlocal codes, top_sup, top_mid, bot_sup, bot_mid, side_bars, stir_end, stir_mid, cover_mm
                if not codes or not any((top_sup, top_mid, bot_sup, bot_mid, stir_end, side_bars)):
                    return
                b_mm, h_mm = dims or (300.0, 500.0)
                for code in codes:
                    mtype = "tie_beam" if re.match(r"^(?:TB|SLF|SLOOF|GB)\d*", code) else "beam"
                    extracted.append(normalize_member({
                        "code": code,
                        "plan_tag": code,
                        "type": mtype,
                        "width_mm": b_mm,
                        "depth_mm": h_mm,
                        "cover_mm": cover_mm,
                        "top_support": top_sup,
                        "top_mid": top_mid,
                        "bot_support": bot_sup,
                        "bot_mid": bot_mid,
                        "side_bars": side_bars,
                        "stirrups_end": stir_end,
                        "stirrups_mid": stir_mid,
                        "source_sheet": sheet_id,
                        "source_bbox": bbox,
                    }, len(extracted)))
                codes = []
                top_sup = top_mid = bot_sup = bot_mid = side_bars = stir_end = stir_mid = ""
                cover_mm = None

            for row in rows:
                cells = [str(c or "").strip() for c in row]
                c0 = cells[0] if cells else ""
                c0_up = c0.upper()
                if re.search(r"\bTYPE\s*(?:BALOK|BEAM|SLOOF|TIE\s*BEAM)\b", c0_up):
                    _flush_beam()
                    raw_codes = re.sub(r"^.*?\bTYPE\s*(?:BALOK|BEAM|SLOOF|TIE\s*BEAM)\s*[:=]?\s*", "", c0_up)
                    parsed_codes = [
                        re.sub(r"[^A-Z0-9\-/]", "", tok).strip("-/")
                        for tok in re.split(r"[,;&]+", raw_codes)
                        if tok.strip()
                    ]
                    parsed_codes = [c for c in parsed_codes if c and any(ch.isdigit() for ch in c)]
                    if parsed_codes:
                        codes = parsed_codes
                    row_dims = _parse_dims_mm(" ".join(cells))
                    if row_dims:
                        dims = row_dims
                    continue
                if not any((top_sup, top_mid, bot_sup, bot_mid, stir_end)) and _parse_dims_mm(c0) and not any(cells[1:]):
                    dims = _parse_dims_mm(c0) or dims
                    continue

                def _col_best(idxs: list[int]) -> str:
                    best = ""
                    for ci in idxs:
                        if ci < len(cells):
                            best = _pick_heavier_bar_spec(best, _clean_bar_cell(cells[ci]))
                    return best

                any_val = next((_clean_bar_cell(c) for c in cells[1:] if _clean_bar_cell(c)), "")
                if re.search(r"\b(?:ATAS|TOP)\b", c0_up):
                    top_sup = _col_best(sup_cols) or any_val
                    top_mid = _col_best(mid_cols) or top_sup
                elif re.search(r"\b(?:BAWAH|BOT|BOTTOM)\b", c0_up):
                    bot_sup = _col_best(sup_cols) or any_val
                    bot_mid = _col_best(mid_cols) or bot_sup
                elif re.search(r"\b(?:SENGKANG|BEGEL|STIRRUP|TIES)\b", c0_up):
                    stir_end = _col_best(sup_cols) or any_val
                    stir_mid = _col_best(mid_cols) or stir_end
                elif re.search(r"\b(?:PINGGANG|SIDE|SKIN|WAIST|WEB)\b", c0_up):
                    side_bars = _col_best(sup_cols + mid_cols) or any_val
                elif re.search(r"\b(?:SELIMUT|COVER)\b", c0_up) and any_val:
                    m_cov = re.search(r"(\d+(?:\.\d+)?)", any_val)
                    if m_cov:
                        cover_mm = float(m_cov.group(1))

            _flush_beam()
            continue

    return extracted


def _parse_graphical_detail_sheet_text(
    project_id: str,
    sheet_id: str,
    cache_entry: Mapping[str, Any] | None,
    existing_codes: set[str],
) -> list[dict[str, Any]]:
    """Deterministic fallback parser for graphical detail views (DETAIL PC2/PC3, DETAIL S1/S2/S3) when Vision is unavailable."""
    import pdfdoc

    views = (cache_entry.get("scale_views") or []) if isinstance(cache_entry, Mapping) else []
    if not views:
        return []
    pdf_path, p_1based = _sheet_pdf_page(project_id, sheet_id)
    if not pdf_path.is_file():
        return []
    try:
        with pdfdoc.open_pdf(pdf_path) as doc:
            if p_1based < 1 or p_1based > len(doc):
                return []
            pg = doc[p_1based - 1]
            pw = max(1.0, float(pg.rect.width))
            ph = max(1.0, float(pg.rect.height))
        words = pdfdoc.page_words(pdf_path, page=p_1based) or []
    except Exception:  # noqa: BLE001
        return []

    norm_words: list[tuple[float, float, str]] = []
    for w in words:
        if len(w) < 5:
            continue
        txt = str(w[4]).strip()
        if not txt:
            continue
        cx = ((float(w[0]) + float(w[2])) * 0.5) / pw
        cy = ((float(w[1]) + float(w[3])) * 0.5) / ph
        norm_words.append((cx, cy, txt))

    out: list[dict[str, Any]] = []
    seen_local: set[str] = set()
    for vw in views:
        if not isinstance(vw, Mapping):
            continue
        vtitle = str(vw.get("title") or "").strip().upper()
        bbox = vw.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4:
            continue

        # Match slab details ("DETAIL S1", "DETAIL S2", "DETAIL PL1") or pile cap/footing details ("DETAIL PC2", "DETAIL F1")
        m_slab = re.search(r"\bDETAIL\s+(S\d+|PL\d+)\b", vtitle)
        m_ftg = re.search(r"\bDETAIL\s+(PC\d+|FP\d+|FT\d+|F\d+)\b", vtitle)
        if not m_slab and not m_ftg:
            continue

        code = (m_slab.group(1) if m_slab else m_ftg.group(1)).upper()
        if code in existing_codes or code in seen_local:
            continue

        x0, y0, x1, y1 = [float(v) for v in bbox]
        pad = 0.03
        v_txt = " ".join(t for cx, cy, t in norm_words if (x0 - pad) <= cx <= (x1 + pad) and (y0 - pad) <= cy <= (y1 + pad))
        v_up = v_txt.upper()

        if m_slab:
            # Extract slab thickness (e.g. t=120mm, t=12cm, 120, 130, 150)
            assumed_defaults: list[str] = []
            thick_mm = 120.0
            m_t = re.search(r"\b(?:T|H|TEBAL)\s*[:=]?\s*(\d{2,3})\s*(MM|CM)?\b", v_up)
            if m_t:
                tv = float(m_t.group(1))
                unit = (m_t.group(2) or "").upper()
                thick_mm = tv * 10.0 if (unit == "CM" or tv <= 40) else tv
            else:
                assumed_defaults.append("thickness_mm=120")
            # Extract rebar or wiremesh callout inside view
            bar_matches = re.findall(r"(?:M\s*\d{1,2}(?:\s*[-@]\s*\d{2,3})?|[DØP]\s*\d{1,2}\s*[-@]\s*\d{2,3})", v_up)
            if bar_matches:
                bot_spec = _clean_bar_cell(bar_matches[0])
            else:
                bot_spec = "D10-150"
                assumed_defaults.append("bot_x/bot_y=D10-150")
            is_double = bool(re.search(r"\b(?:2\s*LAPIS|DOUBLE|T\s*[&/+]\s*B|TOP|ATAS)\b", v_up)) or len(bar_matches) >= 2
            top_spec = _clean_bar_cell(bar_matches[1]) if len(bar_matches) >= 2 else (bot_spec if is_double else "")
            seen_local.add(code)
            out.append(normalize_member({
                "code": code,
                "plan_tag": code,
                "type": "slab",
                "thickness_mm": thick_mm,
                "bot_x": bot_spec,
                "bot_y": bot_spec,
                "top_x": top_spec,
                "top_y": top_spec,
                "source_sheet": sheet_id,
                "source_bbox": bbox,
                "notes": "Extracted from graphical detail view text",
                "assumed_defaults": assumed_defaults,
                "low_confidence": bool(assumed_defaults),
            }, len(out)))
        elif m_ftg:
            # Extract pile cap / footing dimensions & mat bars
            assumed_defaults = []
            dims_3 = re.search(r"(\d{3,4})\s*[xX×]\s*(\d{3,4})\s*[xX×]\s*(\d{3,4})", v_up)
            dims_2 = _parse_dims_mm(v_up)
            if dims_3:
                b_mm, l_mm, h_mm = float(dims_3.group(1)), float(dims_3.group(2)), float(dims_3.group(3))
            elif dims_2:
                b_mm, l_mm = dims_2
                h_mm = 700.0
                assumed_defaults.append("depth_mm=700")
            else:
                # Look for standalone mm dimensions (e.g. 1200, 2400, 800) inside the view
                nums = sorted({int(n) for n in re.findall(r"\b(\d{3,4})\b", v_up) if 400 <= int(n) <= 5000})
                if len(nums) >= 3:
                    h_mm, b_mm, l_mm = float(nums[0]), float(nums[-2]), float(nums[-1])
                elif len(nums) == 2:
                    h_mm, b_mm, l_mm = float(nums[0]), float(nums[1]), float(nums[1])
                else:
                    b_mm, l_mm, h_mm = 1500.0, 1500.0, 700.0
                    assumed_defaults.extend(["width_mm=1500", "length_mm=1500", "depth_mm=700"])
            bar_matches = re.findall(r"[DØP]\s*\d{1,2}\s*[-@]\s*\d{2,3}", v_up)
            if bar_matches:
                bot_spec = _clean_bar_cell(bar_matches[0])
            else:
                bot_spec = "D16-150"
                assumed_defaults.append("bot_x/bot_y=D16-150")
            top_spec = _clean_bar_cell(bar_matches[1]) if len(bar_matches) >= 2 else bot_spec
            seen_local.add(code)
            out.append(normalize_member({
                "code": code,
                "plan_tag": code,
                "type": "footing",
                "width_mm": b_mm,
                "length_mm": l_mm,
                "depth_mm": h_mm,
                "bot_x": bot_spec,
                "bot_y": bot_spec,
                "top_x": top_spec,
                "top_y": top_spec,
                "source_sheet": sheet_id,
                "source_bbox": bbox,
                "notes": "Extracted from graphical detail view text",
                "assumed_defaults": assumed_defaults,
                "low_confidence": bool(assumed_defaults),
            }, len(out)))
    return out


def _expand_vision_member_rows(rows: list[Any], sheet_id: str, start_idx: int) -> list[dict[str, Any]]:
    """Normalize AI Vision rows, splitting comma-grouped beam codes and preserving multi-floor column variants."""
    out: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, Mapping) or not (row.get("code") or row.get("tag")):
            continue
        raw_code = str(row.get("code") or row.get("tag") or "").strip()
        # Split comma/slash-grouped codes like "BU1-1, BU2-1, BU3-1, BU4-1"
        if "," in raw_code or ";" in raw_code:
            parts = [p.strip().upper() for p in re.split(r"[,;]+", raw_code) if p.strip()]
            for p in parts:
                out.append(normalize_member({**row, "code": p, "plan_tag": p, "source_sheet": sheet_id}, start_idx + len(out)))
            continue
        # Handle floor-qualified column code like "K1 LANTAI LG" or "K1 (Lantai 2)"
        fl_tag, fl_lbl = _normalize_floor_tag(f"{raw_code} {row.get('floor_tag') or ''} {row.get('name') or ''}")
        base_m = re.match(r"^([A-Z]{1,3}\d+[A-Z0-9\-]*)", raw_code.upper())
        if fl_tag and base_m and normalize_member_type(row.get("type"), raw_code, str(row.get("name") or "")) == "column":
            base_code = base_m.group(1)
            full_code = base_code if base_code.endswith(f"-{fl_tag}") else f"{base_code}-{fl_tag}"
            plan_tag = re.sub(rf"-{re.escape(fl_tag)}$", "", full_code)
            out.append(normalize_member({
                **row,
                "code": full_code,
                "plan_tag": plan_tag or base_code,
                "floor_tag": fl_tag,
                "source_sheet": sheet_id,
            }, start_idx + len(out)))
            continue
        out.append(normalize_member({**row, "source_sheet": sheet_id}, start_idx + len(out)))
    return out


def _title_from_cad_layout(layout: str) -> str:
    """Synthesize a readable structural plan title from short CAD layout names (PC, TB, K.UG, B.2, P.1, etc.)."""
    lay = re.sub(r"\s+", "", str(layout or "").strip().upper())
    if not lay:
        return ""
    if lay == "PC":
        return "DENAH PILE CAP"
    if lay == "TB":
        return "DENAH TIE BEAM"
    if lay == "TP":
        return "DENAH TITIK PONDASI"
    if lay == "PD":
        return "DENAH KOLOM PEDESTAL"
    m = re.fullmatch(r"([KBP])\.([A-Z0-9]+)", lay)
    if m:
        kind_map = {"K": "DENAH KOLOM", "B": "DENAH BALOK", "P": "DENAH PELAT"}
        fl_map = {"MZ": "MEZZANINE", "RT": "ATAP", "RF": "ATAP", "ROOF": "ATAP"}
        fl = fl_map.get(m.group(2), m.group(2))
        return f"{kind_map[m.group(1)]} LT. {fl}"
    return ""


def _collect_all_sheets(project_id: str, summary: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return all active sheets from plan_index.summary, falling back to bim_levels._collect_project_sheets."""
    raw_sheets = [
        dict(s)
        for s in (summary.get("sheets") or [])
        if isinstance(s, Mapping) and not s.get("superseded_by")
    ]
    if raw_sheets:
        for s in raw_sheets:
            if not s.get("sheet_id") and s.get("key"):
                s["sheet_id"] = str(s["key"])
        return raw_sheets
    try:
        import bim_levels
        collected = bim_levels._collect_project_sheets(project_id)
        out: list[dict[str, Any]] = []
        for sh in collected or []:
            if not isinstance(sh, Mapping):
                continue
            sid = str(sh.get("sheet_id") or "")
            if not sid:
                continue
            vis = sh.get("vision") if isinstance(sh.get("vision"), Mapping) else {}
            cad = sh.get("cad_meta") if isinstance(sh.get("cad_meta"), Mapping) else {}
            layout = str(cad.get("layout") or "").strip()
            title = str(sh.get("title") or vis.get("sheet_title") or cad.get("sheet_title") or "").strip()
            if not title and layout:
                title = _title_from_cad_layout(layout)
            out.append({
                "sheet_id": sid,
                "sheet_no": str(sh.get("sheet_no") or vis.get("sheet_no") or cad.get("sheet_no") or "").strip(),
                "title": title,
                "layout": layout,
                "sheet_kind": str(sh.get("sheet_kind") or vis.get("sheet_kind") or "").strip().lower(),
            })
        return out
    except Exception:  # noqa: BLE001
        return []


_REBAR_TABLE_TITLE_RE = re.compile(
    r"\b(?:UKURAN\s+(?:KOLOM|BALOK)|TYPE\s+(?:KOLOM|BALOK)|PENULANGAN|PEMBESIAN|TULANGAN|"
    r"COLUMN\s+SCHEDULE|BEAM\s+SCHEDULE|REBAR\s+SCHEDULE|SLAB\s+SCHEDULE|FOOTING\s+SCHEDULE|PILE\s*CAP)\b",
    re.I,
)


def _select_detail_schedule_sheets(
    all_sheets: list[Mapping[str, Any]],
    summary: Mapping[str, Any],
    vision_cache: Mapping[str, dict[str, Any]],
) -> list[str]:
    """Select ONLY structural rebar schedule & detail sheets (never all 50+ plans/sections)."""
    scored: list[tuple[int, str]] = []
    seen: set[str] = set()
    active_files = {
        str(s.get("sheet_id") or "").split("#", 1)[0].strip()
        for s in all_sheets
        if isinstance(s, Mapping) and s.get("sheet_id")
    }
    _ANCILLARY_RE = re.compile(r"\b(?:POS\s*SATPAM|SECURITY|GUARD|PAGAR|FENCE|RUANG\s*UTILITAS|UTILITY|TANGGA|STAIR|CANOPY|KANOPI)\b", re.I)

    def _add(sid: str, prio: int) -> None:
        if not sid or sid in seen:
            return
        if active_files and sid.split("#", 1)[0].strip() not in active_files:
            return
        seen.add(sid)
        scored.append((prio, sid))

    # 1. Highest priority: detail/schedule sheets that ALREADY have structural rebar tables in plan_index_vision_cache
    for sid, vc in vision_cache.items():
        v_title = str(vc.get("sheet_title") or "")
        v_no = str(vc.get("sheet_no") or "").strip().upper()
        v_kind = str(vc.get("sheet_kind") or "").lower()
        if v_no.startswith("SD-") or _EXCLUDE_DETAIL_RE.search(v_title):
            continue
        tbls = vc.get("tables") or []
        has_rebar_tbl = any(
            isinstance(t, Mapping)
            and (
                _REBAR_TABLE_TITLE_RE.search(str(t.get("title") or ""))
                or (
                    str(t.get("kind") or "").lower() == "structural"
                    and v_kind in ("schedule", "detail")
                    and not _PURE_PLAN_RE.search(v_title)
                    and not _EXCLUDE_DETAIL_RE.search(v_title)
                )
            )
            for t in tbls
        )
        if has_rebar_tbl:
            _add(sid, 1 if _ANCILLARY_RE.search(v_title) else 0)
    for tbl in summary.get("schedules") or []:
        if isinstance(tbl, Mapping) and tbl.get("sheet"):
            if _REBAR_TABLE_TITLE_RE.search(str(tbl.get("title") or "")):
                _add(str(tbl["sheet"]), 0)

    # 2. Detail / schedule sheets whose title or views specifically describe RC member rebar details
    for sh in all_sheets:
        sid = str(sh.get("sheet_id") or "")
        if not sid or sid in seen:
            continue
        vc = vision_cache.get(sid) or {}
        sno = str(sh.get("sheet_no") or vc.get("sheet_no") or "").strip().upper()
        title = str(sh.get("title") or vc.get("sheet_title") or "")
        kind = str(vc.get("sheet_kind") or sh.get("sheet_kind") or "").lower()
        if sno.startswith("SD-") or _EXCLUDE_DETAIL_RE.search(title) or _PURE_PLAN_RE.search(title):
            continue
        if _REBAR_SCHEDULE_DETAIL_RE.search(title):
            _add(sid, 2 if _ANCILLARY_RE.search(title) else 1)
            continue
        if kind in ("schedule", "detail") and _STRUCTURAL_HINT_RE.search(title):
            _add(sid, 3 if _ANCILLARY_RE.search(title) else 2)

    # 3. Fallback if project has no recognized detail/schedule titles at all
    if not scored:
        for sh in all_sheets:
            sid = str(sh.get("sheet_id") or "")
            sno = str(sh.get("sheet_no") or "").strip().upper()
            title = str(sh.get("title") or "")
            if _EXCLUDE_DETAIL_RE.search(title) or _PURE_PLAN_RE.search(title):
                continue
            if sno.startswith(("S", "ST")) or _STRUCTURAL_HINT_RE.search(title):
                _add(sid, 3)
        if not scored:
            for sh in all_sheets[:8]:
                _add(str(sh.get("sheet_id") or ""), 4)

    scored.sort(key=lambda x: x[0])
    return [sid for _, sid in scored]


def extract_rebar_details(
    project_id: str,
    sheet_ids: list[str] | None = None,
    *,
    auto_measure: bool | None = None,
) -> dict[str, Any]:
    """Extract structural rebar members from indexed schedules + AI Vision (per-sheet isolated), then auto-measure plans."""
    import ai_features
    import local_plan_indexer
    import pdfdoc
    import plan_index

    summary = plan_index.summary(project_id, sheets=True) or {}
    all_sheets = _collect_all_sheets(project_id, summary)
    vision_cache = _load_vision_cache_by_sheet(project_id)

    if sheet_ids:
        targets = [str(s).strip() for s in sheet_ids if str(s).strip()]
    else:
        targets = _select_detail_schedule_sheets(all_sheets, summary, vision_cache)

    targets = list(dict.fromkeys(targets))
    extracted: list[dict[str, Any]] = []
    scanned_sheets: list[str] = []
    indexed_table_sheets: list[str] = []
    vision_sheets: list[str] = []
    errors: list[dict[str, str]] = []

    from concurrent.futures import ThreadPoolExecutor

    # Pass 1: Instant deterministic extraction from structured tables (Step A)
    per_sheet_results: dict[str, list[dict[str, Any]]] = {}
    vision_jobs: list[tuple[str, Path, int]] = []
    for sid in targets:
        vc = vision_cache.get(sid)
        sheet_extracted: list[dict[str, Any]] = []

        # Step A: Instant deterministic extraction from already-indexed structural tables
        if vc:
            tbl_members = _parse_indexed_structural_tables(sid, vc)
            if tbl_members:
                sheet_extracted.extend(tbl_members)
                indexed_table_sheets.append(sid)

        per_sheet_results[sid] = sheet_extracted

        # Graphical detail views (e.g. DETAIL PC2/PC3, DETAIL S1/S2/S3) run AI Vision FIRST so exact
        # dimensions/depths/bar layers are read accurately; deterministic text parsing runs as fallback in Pass 3.
        existing_local_codes = {m["code"] for m in sheet_extracted}
        has_missing_graphical_detail = False
        if vc and isinstance(vc.get("scale_views"), list):
            for vw in vc["scale_views"]:
                vt = str((vw or {}).get("title") or "").upper() if isinstance(vw, Mapping) else ""
                m_det = re.search(r"\bDETAIL\s+(S\d+|PL\d+|PC\d+|FP\d+|FT\d+|F\d+)\b", vt)
                if m_det and m_det.group(1) not in existing_local_codes:
                    has_missing_graphical_detail = True
                    break

        needs_vision = (not sheet_extracted) or has_missing_graphical_detail
        pdf_path, p_1based = _sheet_pdf_page(project_id, sid)
        if needs_vision and pdf_path.is_file():
            vision_jobs.append((sid, pdf_path, p_1based))

    # Pass 2: Parallel AI Vision for graphical detail / non-tabular sheets (preserving target order on merge)
    if vision_jobs:
        def _run_vision(job: tuple[str, Path, int]) -> tuple[str, list[dict[str, Any]], str | None]:
            sid_v, pdf_p, p1 = job
            try:
                with pdfdoc.open_pdf(pdf_p) as doc:
                    if not (1 <= p1 <= len(doc)):
                        return sid_v, [], None
                    pg = doc[p1 - 1]
                    long_edge = max(1.0, float(pg.rect.width), float(pg.rect.height))
                    render_scale = min(2.0, max(0.8, 1800.0 / long_edge))
                    png = pdfdoc.render_png(pdf_p, page=p1, scale=render_scale)
                cad_hints = local_plan_indexer._load_cad_grounding_hints(pdf_p, p1)
                ans = ai_features.vision_json(
                    "rebar_detail",
                    png,
                    "image/png",
                    _REBAR_EXTRACT_PROMPT + cad_hints,
                    max_tokens=6144,
                )
                rows = ans.get("members") if isinstance(ans, dict) else (ans if isinstance(ans, list) else [])
                return sid_v, _expand_vision_member_rows(rows, sid_v, 0), None
            except Exception as exc:  # noqa: BLE001 - isolate per-sheet Vision errors
                log.warning("rebar_details: vision extraction failed on %s: %s", sid_v, exc)
                return sid_v, [], str(exc)

        import ai_features
        max_w = ai_features.vision_concurrency(len(vision_jobs), env_var="OTP_VISION_REBAR_CONCURRENCY")
        with ThreadPoolExecutor(max_workers=max_w, thread_name_prefix="rebar-vision") as pool:
            vision_outcomes = list(pool.map(_run_vision, vision_jobs))

        for sid_v, vis_members, err_msg in vision_outcomes:
            if err_msg is not None:
                errors.append({"sheet_id": sid_v, "error": err_msg})
                continue
            vision_sheets.append(sid_v)
            sheet_extracted = per_sheet_results[sid_v]
            seen_sh = {m["code"] for m in sheet_extracted}
            for vm in vis_members:
                if vm["code"] not in seen_sh:
                    sheet_extracted.append(vm)
                    seen_sh.add(vm["code"])

    # Pass 3: Deterministic graphical detail text fallback ONLY for details still missing (e.g. offline/Vision error)
    for sid in targets:
        vc = vision_cache.get(sid)
        sheet_extracted = per_sheet_results.get(sid) or []
        if vc:
            seen_sh = {m["code"] for m in sheet_extracted}
            fallback_det = _parse_graphical_detail_sheet_text(project_id, sid, vc, seen_sh)
            if fallback_det:
                sheet_extracted.extend(fallback_det)
        pdf_path, _ = _sheet_pdf_page(project_id, sid)
        if sheet_extracted or sid in vision_sheets or pdf_path.is_file():
            scanned_sheets.append(sid)
        extracted.extend(sheet_extracted)

    _TYPE_CODE_SUFFIX = {
        "column": "COL",
        "beam": "BM",
        "tie_beam": "TB",
        "footing": "FTG",
        "slab": "SLAB",
        "bored_pile": "BP",
        "driven_pile": "MP",
    }

    superseded_files: set[str] = set()
    if sheet_ids is None:
        rec_meta = store.get_project(project_id) or {}
        for sf in rec_meta.get("source_files") or []:
            if isinstance(sf, Mapping) and sf.get("superseded_by") and sf.get("name"):
                superseded_files.add(str(sf["name"]).strip())

    with project_write_lock(project_id):
        cur = load_raw(project_id)
        prior_by_code_type: dict[tuple[str, str], dict[str, Any]] = {}
        by_code: dict[str, dict[str, Any]] = {}
        for m in cur["members"]:
            md = dict(m)
            prior_by_code_type[(md["code"], md.get("type") or "")] = md
            if sheet_ids is None:
                # On full set scan, keep manual_edit members pinned; freshly extracted active schedule sheets
                # rebuild non-manual entries in priority order so previously clobbered types (e.g. S1) self-heal.
                if md.get("manual_edit"):
                    by_code[md["code"]] = md
            else:
                by_code[md["code"]] = md
        added = 0
        updated = 0
        for item in extracted:
            code = item["code"]
            old = by_code.get(code)
            if old is not None and old.get("type") != item.get("type"):
                # Never clobber a member of a different structural category (e.g. Slab S1 vs Sloof S1)
                suffix = _TYPE_CODE_SUFFIX.get(str(item.get("type") or ""), "ALT")
                alt_code = f"{code}-{suffix}"
                item = {
                    **item,
                    "code": alt_code,
                    "plan_tag": item.get("plan_tag") or code,
                    "id": f"rb_{re.sub(r'[^a-zA-Z0-9]+', '_', alt_code.lower()).strip('_')}",
                }
                code = alt_code
                old = by_code.get(code)
            if old is None:
                prev_same = prior_by_code_type.get((code, item.get("type") or ""))
                if prev_same is not None:
                    by_code[code] = {
                        **item,
                        "id": prev_same["id"],
                        "linked_condition_id": prev_same.get("linked_condition_id") or "",
                        "quantity_override": prev_same.get("quantity_override"),
                    }
                    updated += 1
                else:
                    by_code[code] = item
                    added += 1
            elif not old.get("manual_edit"):
                # Preserve user links, overrides & measurements across re-scans
                merged = {
                    **item,
                    "id": old["id"],
                    "linked_condition_id": old.get("linked_condition_id") or "",
                    "quantity_override": old.get("quantity_override"),
                    "ai_count": old.get("ai_count"),
                    "area_counts": old.get("area_counts") or {},
                    "measured_count": old.get("measured_count") or 0,
                    "measured_length_m": old.get("measured_length_m") or 0.0,
                    "measured_area_m2": old.get("measured_area_m2") or 0.0,
                    "measured_span_count": old.get("measured_span_count") or 0,
                    "measured_avg_span_m": old.get("measured_avg_span_m") or 0.0,
                    "measurement_method": old.get("measurement_method") or "",
                    "plan_lengths_m": old.get("plan_lengths_m") or {},
                    "plan_areas_m2": old.get("plan_areas_m2") or {},
                    "floor_breakdown": old.get("floor_breakdown") or [],
                }
                by_code[code] = merged
                updated += 1
        save_raw(project_id, cur["settings"], list(by_code.values()))

    should_measure = (sheet_ids is None) if auto_measure is None else bool(auto_measure)
    measure_meta: dict[str, Any] = {}
    if should_measure and (added > 0 or updated > 0 or extracted):
        try:
            measured_res = auto_count_plan_tags(project_id)
            measure_meta = measured_res.get("measurement") or {}
            # On full structural set scan, prune stale 0-qty boilerplate members from excluded standard-detail sheets
            if sheet_ids is None and scanned_sheets:
                scanned_norm = {_norm_sheet_key(s) for s in scanned_sheets}
                kept_raw: list[dict[str, Any]] = []
                pruned = 0
                with project_write_lock(project_id):
                    cur_after = load_raw(project_id)
                    resolved_by_code = {m["code"]: m for m in (measured_res.get("members") or [])}
                    for rm in cur_after["members"]:
                        res_m = resolved_by_code.get(rm["code"]) or {}
                        has_qty = float(res_m.get("measured_qty") or 0.0) > 0
                        src_norm = _norm_sheet_key(rm.get("source_sheet") or "")
                        if (
                            not rm.get("manual_edit")
                            and not has_qty
                            and src_norm
                            and src_norm not in scanned_norm
                        ):
                            pruned += 1
                            continue
                        kept_raw.append(rm)
                    if pruned > 0:
                        save_raw(project_id, cur_after["settings"], kept_raw)
                        resolved = resolve_project_rebar(project_id)
                    else:
                        resolved = {k: v for k, v in measured_res.items() if k != "measurement"}
            else:
                resolved = {k: v for k, v in measured_res.items() if k != "measurement"}
        except Exception as exc:  # noqa: BLE001
            log.warning("rebar_details: auto-measure after extract failed: %s", exc, exc_info=True)
            resolved = resolve_project_rebar(project_id)
    else:
        resolved = resolve_project_rebar(project_id)

    return {
        **resolved,
        "scan": {
            "sheets_scanned": scanned_sheets,
            "indexed_table_sheets": indexed_table_sheets,
            "vision_sheets": vision_sheets,
            "extracted_count": len(extracted),
            "added": added,
            "updated": updated,
            "auto_measured": should_measure,
            "errors": errors,
            **({"measurement": measure_meta} if measure_meta else {}),
        },
    }


# ── Automatic Geometric Plan Measurement (Counts, Meters, m², Floor Heights) ─

_PLAN_COL_RE = re.compile(r"\b(?:KOLOM|COLUMN)\b", re.I)
_PLAN_BEAM_RE = re.compile(r"\b(?:BALOK|PEMBALOKAN|BEAM|FRAMING)\b", re.I)
_PLAN_TIE_BEAM_RE = re.compile(r"\b(?:TIE\s*BEAM|SLOOF|GROUND\s*BEAM|PONDASI|FOUNDATION)\b", re.I)
_PLAN_FOOTING_RE = re.compile(r"\b(?:PILE\s*CAP|PONDASI|FOOTING|FOOTPLAT|FOUNDATION)\b", re.I)
_PLAN_SLAB_RE = re.compile(r"\b(?:PELAT|PLAT|SLAB)\b", re.I)
_PLAN_SKIP_RE = re.compile(
    r"\b(?:DETAIL|SCHEDULE|DAFTAR|TABEL|POTONGAN|SECTION|TAMPAK|ELEVATION|"
    r"TANGGA|STAIR|COVER|CATATAN|NOTES|SITE\s+PLAN|KANOPI|CANOPY)\b",
    re.I,
)


def _sheet_matches_member_type(mtype: str, title: str, has_dedicated: Mapping[str, bool]) -> bool:
    t = str(title or "")
    if mtype == "column":
        return bool(_PLAN_COL_RE.search(t)) if has_dedicated.get("column") else True
    if mtype == "tie_beam":
        return bool(_PLAN_TIE_BEAM_RE.search(t)) if has_dedicated.get("tie_beam") else True
    if mtype == "beam":
        if has_dedicated.get("beam"):
            return bool(_PLAN_BEAM_RE.search(t)) and not (bool(_PLAN_TIE_BEAM_RE.search(t)) and not re.search(r"\bBALOK\b", t, re.I))
        return True
    if mtype == "footing":
        return bool(_PLAN_FOOTING_RE.search(t)) if has_dedicated.get("footing") else True
    if mtype == "slab":
        return bool(_PLAN_SLAB_RE.search(t)) if has_dedicated.get("slab") else True
    return True


def _floor_tag_matches(
    floor_tag: str,
    sheet_title: str,
    floor_name: str,
    *,
    has_lg_plan: bool = True,
    available_variants: set[str] | None = None,
) -> bool:
    if not floor_tag:
        return True
    ft = floor_tag.strip().upper()
    is_pedestal = bool(re.search(r"\bPEDESTAL\b", f"{sheet_title} {floor_name}", re.I))
    if is_pedestal:
        if ft == "PEDESTAL":
            return True
        if available_variants and "PEDESTAL" in available_variants:
            return False
        # Map pedestal column plan to the lowest-story column reinforcement spec (LG > UG > GF > 1)
        for pref in ("LG", "UG", "GF", "1"):
            if available_variants is None or pref in available_variants:
                return ft == pref
        return False
    s_tag, _ = _normalize_floor_tag(sheet_title)
    f_tag, _ = _normalize_floor_tag(floor_name)
    cand_tags = {t for t in (s_tag, f_tag) if t}
    if ft in cand_tags:
        return True
    if ft == "LG" and not has_lg_plan and "UG" in cand_tags:
        return True
    if ft == "1" and ("GF" in cand_tags or (has_lg_plan and "UG" in cand_tags)):
        return True
    if ft == "GF" and "1" in cand_tags:
        return True
    if ft in ("M", "MEP") and ("M" in cand_tags or "MEP" in cand_tags or "MEZZ" in cand_tags):
        return True
    return False


_STD_METRIC_SCALES: tuple[int, ...] = (10, 20, 25, 30, 40, 50, 75, 100, 125, 150, 200, 250, 300, 400, 500, 1000)


def _effective_sheet_upp(
    ann_sheet: Mapping[str, Any] | None,
    scale_read: Mapping[str, Any] | None,
) -> float | None:
    """Return effective feet-per-px for a sheet, correcting any 25.4x auto_cad INSUNITS=in bug."""
    ann_upp = float(ann_sheet.get("units_per_px") or 0.0) if isinstance(ann_sheet, Mapping) else 0.0
    sr_upp = float(scale_read.get("units_per_px") or 0.0) if isinstance(scale_read, Mapping) else 0.0
    if sr_upp <= 0 and isinstance(scale_read, Mapping) and scale_read.get("scale"):
        try:
            import scale_labels
            sr_upp = float(scale_labels.label_upp(str(scale_read["scale"])) or 0.0)
        except Exception:  # noqa: BLE001
            sr_upp = 0.0
    if ann_upp > 0:
        origin = ann_sheet.get("scale_origin") if isinstance(ann_sheet, Mapping) and isinstance(ann_sheet.get("scale_origin"), Mapping) else {}
        via = str(origin.get("via") or "")
        where = str((origin.get("auto_read") or {}).get("where") or "") if isinstance(origin.get("auto_read"), Mapping) else ""
        sel_lbl = str(origin.get("selected_label") or "")
        if via in ("auto_cad", "auto_cad_vision") and sr_upp > 0:
            ratio = ann_upp / sr_upp
            if abs(ratio - 25.4) / 25.4 <= 0.06:
                return ann_upp / 25.4
        # Catch 25.4x INSUNITS=in CAD scales at ANY scale (including 1:50 -> 1:1270 where ann_upp < 1.0)
        if via in ("auto_cad", "auto_cad_vision"):
            m_sel = re.search(r"1\s*:\s*(\d+(?:\.\d+)?)", sel_lbl)
            if m_sel:
                sel_n = float(m_sel.group(1))
                m_wh = re.search(r"1\s*:\s*(\d+(?:\.\d+)?)", where)
                if m_wh:
                    wh_n = float(m_wh.group(1))
                    if wh_n > 0 and abs((sel_n / wh_n) - 25.4) / 25.4 <= 0.06:
                        return ann_upp / 25.4
                if sel_n >= 250.0:
                    div_n = sel_n / 25.4
                    if any(abs(div_n - s) / s <= 0.02 for s in _STD_METRIC_SCALES):
                        return ann_upp / 25.4
        if ann_upp > 1.0 and (via in ("auto_cad", "auto_cad_vision") or "(in)" in where.lower()):
            corrected = ann_upp / 25.4
            if 0.005 <= corrected <= 0.35:
                return corrected
        return ann_upp
    return sr_upp if sr_upp > 0 else None


def _extract_border_grids_from_tokens(
    norm_tokens: list[tuple[float, float, float, float, str]],
) -> tuple[list[float], list[float]]:
    """Detect aligned single-letter vertical grid bubbles (A..N) and numeric horizontal grid bubbles (1..12) from page words."""
    letter_pts = [(cx, cy) for cx, cy, _w, _h, txt in norm_tokens if re.fullmatch(r"[A-N]", txt)]
    num_pts = [(cx, cy) for cx, cy, _w, _h, txt in norm_tokens if re.fullmatch(r"[1-9]|1[0-2]", txt)]

    def _best_row_cluster(pts: list[tuple[float, float]], axis: int) -> list[float]:
        # axis=0 -> cluster by y (pts[i][1]), return sorted x's; axis=1 -> cluster by x (pts[i][0]), return sorted y's
        if len(pts) < 3:
            return []
        best: list[float] = []
        for _i, p in enumerate(pts):
            ref = p[1] if axis == 0 else p[0]
            grp = [q[0] if axis == 0 else q[1] for q in pts if abs((q[1] if axis == 0 else q[0]) - ref) <= 0.015]
            uniq = sorted(set(round(v, 3) for v in grp))
            # Merge points within 0.02 along the grid axis
            merged: list[float] = []
            for v in uniq:
                if not merged or v - merged[-1] >= 0.025:
                    merged.append(v)
            if len(merged) > len(best):
                best = merged
        return best if len(best) >= 3 else []

    return _best_row_cluster(letter_pts, 0), _best_row_cluster(num_pts, 1)


def _measure_beam_span_on_grids(
    cx: float,
    cy: float,
    w_norm: float,
    h_norm: float,
    v_grids: list[float],
    h_grids: list[float],
    m_per_nx: float,
    m_per_ny: float,
) -> tuple[float, tuple[Any, ...]] | None:
    """Snap a beam tag (cx, cy) to its structural grid bay segment and return (span_m, dedup_key)."""
    if len(v_grids) < 2 and len(h_grids) < 2:
        return None

    def _enclosing(vals: list[float], pos: float) -> tuple[int, float, float] | None:
        for i in range(len(vals) - 1):
            if vals[i] - 0.015 <= pos <= vals[i + 1] + 0.015:
                return i, vals[i], vals[i + 1]
        return None

    # Distance to nearest horizontal grid line (beam runs horizontally between v_grids)
    # vs nearest vertical grid line (beam runs vertically between h_grids)
    best_h_dist = min((abs(cy - y) for y in h_grids), default=9.0)
    best_h_idx = min(range(len(h_grids)), key=lambda i: abs(cy - h_grids[i])) if h_grids else -1
    best_v_dist = min((abs(cx - x) for x in v_grids), default=9.0)
    best_v_idx = min(range(len(v_grids)), key=lambda i: abs(cx - v_grids[i])) if v_grids else -1

    enc_x = _enclosing(v_grids, cx)
    enc_y = _enclosing(h_grids, cy)
    on_grid_tol = 0.028
    tight_grid_tol = 0.012
    is_vertical_text = bool(w_norm > 0 and h_norm > w_norm * 1.15)
    is_horizontal_text = bool(h_norm > 0 and w_norm > h_norm * 1.15)

    # Primary beam sitting along a horizontal grid line (never snap clearly vertical text unless directly on grid)
    if (
        enc_x is not None
        and best_h_dist <= (tight_grid_tol if is_vertical_text else on_grid_tol)
        and best_h_dist <= best_v_dist
    ):
        span_m = (enc_x[2] - enc_x[1]) * m_per_nx
        if 0.6 <= span_m <= 22.0:
            return span_m, ("H", best_h_idx, enc_x[0])
    # Primary beam sitting along a vertical grid line (never snap clearly horizontal interior secondary tags to a V-grid!)
    if (
        enc_y is not None
        and best_v_dist <= (tight_grid_tol if is_horizontal_text else on_grid_tol)
        and best_v_dist < best_h_dist
    ):
        span_m = (enc_y[2] - enc_y[1]) * m_per_ny
        if 0.6 <= span_m <= 22.0:
            return span_m, ("V", best_v_idx, enc_y[0])

    # Interior / secondary beam inside a grid bay: use text bbox orientation (vertical text -> vertical span)
    if enc_x is not None and enc_y is not None:
        span_x = (enc_x[2] - enc_x[1]) * m_per_nx
        span_y = (enc_y[2] - enc_y[1]) * m_per_ny
        if is_vertical_text and 0.6 <= span_y <= 22.0:
            return span_y, ("IV", enc_x[0], enc_y[0], round(cx, 2))
        if not is_vertical_text and 0.6 <= span_x <= 22.0:
            return span_x, ("IH", enc_x[0], enc_y[0], round(cy, 2))
        if 0.6 <= span_x <= 22.0:
            return span_x, ("IH", enc_x[0], enc_y[0], round(cy, 2))
        if 0.6 <= span_y <= 22.0:
            return span_y, ("IV", enc_x[0], enc_y[0], round(cx, 2))

    # Fallback to whichever enclosing interval exists
    if enc_x is not None:
        span_m = (enc_x[2] - enc_x[1]) * m_per_nx
        if 0.6 <= span_m <= 22.0:
            return span_m, ("FX", enc_x[0], round(cy, 2))
    if enc_y is not None:
        span_m = (enc_y[2] - enc_y[1]) * m_per_ny
        if 0.6 <= span_m <= 22.0:
            return span_m, ("FY", enc_y[0], round(cx, 2))
    return None


def _measure_slab_bay_on_grids(
    cx: float,
    cy: float,
    v_grids: list[float],
    h_grids: list[float],
    m_per_nx: float,
    m_per_ny: float,
) -> tuple[float, tuple[int, int]] | None:
    """Find the structural grid bay enclosing slab tag (cx, cy) and return (area_m2, (ix, iy))."""
    if len(v_grids) < 2 or len(h_grids) < 2:
        return None
    ix = next((i for i in range(len(v_grids) - 1) if v_grids[i] - 0.005 <= cx <= v_grids[i + 1] + 0.005), None)
    iy = next((j for j in range(len(h_grids) - 1) if h_grids[j] - 0.005 <= cy <= h_grids[j + 1] + 0.005), None)
    if ix is None or iy is None:
        return None
    w_m = (v_grids[ix + 1] - v_grids[ix]) * m_per_nx
    h_m = (h_grids[iy + 1] - h_grids[iy]) * m_per_ny
    area_m2 = w_m * h_m
    if 1.0 <= area_m2 <= 300.0:
        return area_m2, (ix, iy)
    return None


def _extract_void_x_boxes(
    pdf_path: Path,
    page_1based: int,
    pw: float,
    ph: float,
    x_max_plan: float = 0.85,
) -> list[tuple[float, float, float, float]]:
    """Detect CAD void/opening 'X' cross rectangles (pairs of opposite-slope diagonal vectors sharing a bbox)."""
    import pdfdoc

    try:
        with pdfdoc.open_pdf(pdf_path) as doc:
            if not (1 <= page_1based <= len(doc)):
                return []
            pg = doc[page_1based - 1]
            drawings = pg.get_drawings() or []
    except Exception:  # noqa: BLE001
        return []

    diags: list[tuple[float, float, float, float, int]] = []
    for d in drawings:
        for it in d.get("items") or []:
            if not it or it[0] != "l" or len(it) < 3:
                continue
            p_a, p_b = it[1], it[2]
            x0, y0 = float(p_a.x) / pw, float(p_a.y) / ph
            x1, y1 = float(p_b.x) / pw, float(p_b.y) / ph
            dx, dy = abs(x1 - x0), abs(y1 - y0)
            if dx < 0.025 or dy < 0.025 or max(x0, x1) > x_max_plan:
                continue
            slope_sign = 1 if (x1 - x0) * (y1 - y0) > 0 else -1
            diags.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1), slope_sign))

    void_boxes: list[tuple[float, float, float, float]] = []
    for i, a in enumerate(diags):
        if a[4] != 1:
            continue
        for b in diags:
            if b[4] != -1:
                continue
            if (
                abs(a[0] - b[0]) <= 0.015
                and abs(a[1] - b[1]) <= 0.015
                and abs(a[2] - b[2]) <= 0.015
                and abs(a[3] - b[3]) <= 0.015
            ):
                box = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))
                if not any(
                    abs(box[0] - u[0]) < 0.015 and abs(box[1] - u[1]) < 0.015
                    and abs(box[2] - u[2]) < 0.015 and abs(box[3] - u[3]) < 0.015
                    for u in void_boxes
                ):
                    void_boxes.append(box)
                break
    return void_boxes


def _measure_slabs_on_sheet_grids(
    hits_by_code: Mapping[str, list[tuple[float, float]]],
    v_grids: list[float],
    h_grids: list[float],
    m_per_nx: float,
    m_per_ny: float,
    med_area_m2: float,
    void_boxes: list[tuple[float, float, float, float]] | None = None,
) -> dict[str, tuple[float, int, bool]]:
    """Measure slab m² across all slab types on one sheet using shared-bay partitioning + cantilever strip geometry.

    - Interior hits within structural grids are grouped per grid bay ``(ix, iy)`` across ALL slab types;
      when multiple slab types share a subdivided bay (e.g. S1 + S2 split by a secondary beam), the bay
      area is partitioned proportionally by each type's distinct tag count instead of double-counting.
    - Perimeter cantilever tags lying outside ``v_grids`` or ``h_grids`` (within 3.5 m of the outer grid)
      are measured as overhang strips ``segment_length * cantilever_width`` (deduplicated per edge segment)
      instead of being multiplied by a full interior grid bay area.
    """
    has_grids = bool(m_per_nx > 0 and m_per_ny > 0 and len(v_grids) >= 2 and len(h_grids) >= 2)
    tol = 0.005
    max_cant_dist_m = 3.5

    bay_hits: dict[tuple[int, int], dict[str, int]] = {}
    cant_strips: dict[str, dict[tuple[Any, ...], float]] = {}
    fallback_pts: dict[str, set[tuple[Any, ...]]] = {}
    used_grid_by_code: dict[str, bool] = {}

    for code, raw_pts in hits_by_code.items():
        # Spatially deduplicate duplicate hits of the same slab tag (e.g. callout + elevation box)
        pts: list[tuple[float, float]] = []
        for cx, cy in raw_pts:
            if not any(math.hypot(cx - px, cy - py) < 0.012 for px, py in pts):
                pts.append((cx, cy))
        if not pts:
            continue

        for cx, cy in pts:
            if has_grids:
                ix = next((i for i in range(len(v_grids) - 1) if v_grids[i] - tol <= cx <= v_grids[i + 1] + tol), None)
                iy = next((j for j in range(len(h_grids) - 1) if h_grids[j] - tol <= cy <= h_grids[j + 1] + tol), None)
                if ix is not None and iy is not None:
                    w_m = (v_grids[ix + 1] - v_grids[ix]) * m_per_nx
                    h_m = (h_grids[iy + 1] - h_grids[iy]) * m_per_ny
                    if 1.0 <= w_m * h_m <= 300.0:
                        bmap = bay_hits.setdefault((ix, iy), {})
                        bmap[code] = bmap.get(code, 0) + 1
                        used_grid_by_code[code] = True
                        continue

                # Perimeter cantilever strip along top or bottom outer grid edge
                if ix is not None and (cy < h_grids[0] - tol or cy > h_grids[-1] + tol):
                    side = "T" if cy < h_grids[0] else "B"
                    dist_m = (h_grids[0] - cy) * m_per_ny if side == "T" else (cy - h_grids[-1]) * m_per_ny
                    if 0.05 <= dist_m <= max_cant_dist_m:
                        w_cant = max(0.5, min(2.5, 1.4 * dist_m))
                        seg_len = (v_grids[ix + 1] - v_grids[ix]) * m_per_nx
                        if 0.5 <= seg_len <= 25.0:
                            cant_strips.setdefault(code, {})[(side, ix)] = seg_len * w_cant
                            used_grid_by_code[code] = True
                            continue

                # Perimeter cantilever strip along left or right outer grid edge
                if iy is not None and (cx < v_grids[0] - tol or cx > v_grids[-1] + tol):
                    side = "L" if cx < v_grids[0] else "R"
                    dist_m = (v_grids[0] - cx) * m_per_nx if side == "L" else (cx - v_grids[-1]) * m_per_nx
                    if 0.05 <= dist_m <= max_cant_dist_m:
                        w_cant = max(0.5, min(2.5, 1.4 * dist_m))
                        seg_len = (h_grids[iy + 1] - h_grids[iy]) * m_per_ny
                        if 0.5 <= seg_len <= 25.0:
                            cant_strips.setdefault(code, {})[(side, iy)] = seg_len * w_cant
                            used_grid_by_code[code] = True
                            continue

                # Outer corner cantilever patch (outside both v_grids and h_grids)
                dx_m = (v_grids[0] - cx) * m_per_nx if cx < v_grids[0] else ((cx - v_grids[-1]) * m_per_nx if cx > v_grids[-1] else 0.0)
                dy_m = (h_grids[0] - cy) * m_per_ny if cy < h_grids[0] else ((cy - h_grids[-1]) * m_per_ny if cy > h_grids[-1] else 0.0)
                if 0.05 <= dx_m <= max_cant_dist_m and 0.05 <= dy_m <= max_cant_dist_m:
                    sx = "L" if cx < v_grids[0] else "R"
                    sy = "T" if cy < h_grids[0] else "B"
                    w_x = max(0.5, min(2.5, 1.4 * dx_m))
                    w_y = max(0.5, min(2.5, 1.4 * dy_m))
                    cant_strips.setdefault(code, {})[("C", sx, sy)] = w_x * w_y
                    used_grid_by_code[code] = True
                    continue

            fallback_pts.setdefault(code, set()).add(("PT", round(cx, 2), round(cy, 2)))

    out_area: dict[str, float] = {}
    out_cnt: dict[str, int] = {}
    v_boxes = void_boxes or []
    for (ix, iy), cmap in bay_hits.items():
        bx0, bx1 = v_grids[ix], v_grids[ix + 1]
        by0, by1 = h_grids[iy], h_grids[iy + 1]
        bay_norm_area = max(1e-9, (bx1 - bx0) * (by1 - by0))
        bay_area = (bx1 - bx0) * m_per_nx * (by1 - by0) * m_per_ny
        # Deduct any CAD void 'X' opening partially occupying this grid bay (e.g. half-void mezzanine bay)
        if v_boxes:
            void_frac = 0.0
            for vx0, vy0, vx1, vy1 in v_boxes:
                ox = max(0.0, min(bx1, vx1) - max(bx0, vx0))
                oy = max(0.0, min(by1, vy1) - max(by0, vy0))
                if ox > 0 and oy > 0:
                    f = (ox * oy) / bay_norm_area
                    if f >= 0.08:
                        void_frac += f
            if 0.08 <= void_frac < 0.90:
                bay_area *= max(0.1, 1.0 - min(0.85, void_frac))
        tot_h = sum(cmap.values())
        if tot_h <= 0:
            continue
        for code, h_cnt in cmap.items():
            out_area[code] = out_area.get(code, 0.0) + bay_area * (h_cnt / tot_h)
            out_cnt[code] = out_cnt.get(code, 0) + 1

    for code, smap in cant_strips.items():
        for area_m2 in smap.values():
            out_area[code] = out_area.get(code, 0.0) + area_m2
            out_cnt[code] = out_cnt.get(code, 0) + 1

    for code, pts_set in fallback_pts.items():
        if pts_set:
            out_area[code] = out_area.get(code, 0.0) + len(pts_set) * med_area_m2
            out_cnt[code] = out_cnt.get(code, 0) + len(pts_set)

    return {
        code: (round(out_area[code], 2), out_cnt[code], bool(used_grid_by_code.get(code)))
        for code in out_area
        if out_cnt.get(code, 0) > 0
    }


_MAIN_SECTION_RE = re.compile(r"\b(?:POTONGAN\s*\d|BUILDING\s+SECTION|CROSS\s+SECTION|LONGITUDINAL\s+SECTION)\b", re.I)
_SKIP_SECTION_RE = re.compile(
    r"\b(?:PAGAR|FENCE|RANGKA\s*ATAP|ROOF\s*TRUSS|UTILITAS|UTILITY|SATPAM|GUARD|SITE\s*PLAN|DETAIL|TANGGA|STAIR)\b",
    re.I,
)


def _extract_section_story_heights(
    project_id: str,
    all_sheets: list[Mapping[str, Any]],
) -> dict[str, Any]:
    """Read clean vertically-aligned ELV ±X.XXX stacks from main building section drawings.

    Returns ``{"elevations": [...], "tier_heights": [...], "pedestal_height_m": float|None,
    "story_heights": [...], "tier_count": int}``.
    """
    import pdfdoc

    best_elevs: list[float] = []
    best_score: tuple[int, int] = (0, 0)

    def _score_elev_col(col: list[float]) -> tuple[int, int]:
        if len(col) < 2:
            return (0, 0)
        deltas = [round(col[i + 1] - col[i], 3) for i in range(len(col) - 1)]
        story_deltas = [d for d in deltas if 2.0 <= d <= 12.0]
        if not story_deltas:
            # Reject uniform 1.0 m site-contour / topographic ruler ticks with zero building stories
            return (0, 0)
        sub_noise = sum(1 for d in deltas if d < 2.0)
        # Prefer more real building stories; on tie prefer cleaner stacks with fewer sub-story pit/step ticks
        return (len(story_deltas), -sub_noise)

    for sh in all_sheets:
        sid = str(sh.get("sheet_id") or "")
        stitle = str(sh.get("title") or "")
        if not sid or not _MAIN_SECTION_RE.search(stitle) or _SKIP_SECTION_RE.search(stitle):
            continue
        pdf_path, p_1based = _sheet_pdf_page(project_id, sid)
        if not pdf_path.is_file():
            continue
        try:
            with pdfdoc.open_pdf(pdf_path) as doc:
                if not (1 <= p_1based <= len(doc)):
                    continue
                pg = doc[p_1based - 1]
                pw = max(1.0, float(pg.rect.width))
                ph = max(1.0, float(pg.rect.height))
            words = pdfdoc.page_words(pdf_path, page=p_1based) or []
        except Exception:  # noqa: BLE001
            continue

        # Pair signed decimal elevations (e.g. "+1.210", "-2.790") near "ELV"/"EL." tokens, or aligned in a column
        elv_pts: list[tuple[float, float, float]] = []
        elv_labels = [
            (((float(w[0]) + float(w[2])) * 0.5) / pw, ((float(w[1]) + float(w[3])) * 0.5) / ph)
            for w in words
            if len(w) >= 5 and re.fullmatch(r"(?:ELV|EL|ELEV|FFL|SFL)\.?:?", str(w[4]).strip(), re.I)
        ]
        for w in words:
            if len(w) < 5:
                continue
            txt = str(w[4]).strip()
            m_el = re.fullmatch(r"(?:(?:ELV|EL|ELEV|FFL|SFL)\.?\s*[:=]?\s*)?([+\-±])\s*(\d+\.\d{2,3})", txt, re.I)
            if not m_el:
                continue
            sign = -1.0 if m_el.group(1) == "-" else 1.0
            val = sign * float(m_el.group(2))
            if abs(val) > 250.0:
                continue
            cx = ((float(w[0]) + float(w[2])) * 0.5) / pw
            cy = ((float(w[1]) + float(w[3])) * 0.5) / ph
            if elv_labels and not any(abs(cx - lx) <= 0.04 and abs(cy - ly) <= 0.015 for lx, ly in elv_labels):
                continue
            elv_pts.append((cx, cy, round(val, 3)))

        if len(elv_pts) < 3:
            continue
        # Find the cleanest vertically-aligned elevation column (x within ±0.03)
        for cx0, _cy0, _v0 in elv_pts:
            col_vals = sorted(set(v for cx, _cy, v in elv_pts if abs(cx - cx0) <= 0.03))
            dedup: list[float] = []
            for v in col_vals:
                if not dedup or v - dedup[-1] >= 0.5:
                    dedup.append(v)
            sc = _score_elev_col(dedup)
            if sc > best_score:
                best_score = sc
                best_elevs = dedup

    if len(best_elevs) < 2:
        return {"elevations": [], "tier_heights": [], "pedestal_height_m": None, "story_heights": [], "tier_count": 0}

    tier_heights = [round(best_elevs[i + 1] - best_elevs[i], 3) for i in range(len(best_elevs) - 1)]
    ped_h: float | None = None
    story_heights: list[float] = []
    if tier_heights and 0.5 <= tier_heights[0] <= 2.5 and best_elevs[0] < 0.0:
        ped_h = tier_heights[0]
        story_heights = [h for h in tier_heights[1:] if 2.0 <= h <= 12.0]
    else:
        story_heights = [h for h in tier_heights if 2.0 <= h <= 12.0]

    return {
        "elevations": best_elevs,
        "tier_heights": tier_heights,
        "pedestal_height_m": ped_h,
        "story_heights": story_heights,
        "tier_count": len(tier_heights),
    }


def auto_count_plan_tags(project_id: str, sheet_ids: list[str] | None = None) -> dict[str, Any]:
    """Automatically count columns/footings and measure beam meters & slab m² on structural plans using BIM levels & grids."""
    import bim_levels
    import boq_export
    import main as _main
    import pdfdoc
    import plan_index

    with project_write_lock(project_id):
        cur = load_raw(project_id)
    members = [dict(m) for m in cur["members"]]
    if not members:
        return resolve_project_rebar(project_id)

    # Ensure clean BIM levels & grid alignments exist (refresh if missing or old noisy levels)
    with project_write_lock(project_id):
        bim_doc = bim_levels._read_bim_unlocked(project_id)
    levels = list(bim_doc.get("levels") or [])
    alignments = dict(bim_doc.get("sheet_alignments") or {})
    if not levels or len(levels) > 14 or (
        len(levels) >= 4
        and sorted(float(lv.get("height_m") or 3.5) for lv in levels)[len(levels) // 2] < 1.8
    ):
        try:
            lv_res = bim_levels.extract_project_levels(project_id, force=False)
            levels = list(lv_res.get("levels") or levels)
            with project_write_lock(project_id):
                bim_doc = bim_levels._read_bim_unlocked(project_id)
            alignments = dict(bim_doc.get("sheet_alignments") or alignments)
        except Exception:  # noqa: BLE001
            pass
    if not alignments:
        try:
            al_res = bim_levels.align_project_sheets(project_id)
            alignments = dict(al_res.get("sheet_alignments") or alignments)
        except Exception:  # noqa: BLE001
            pass

    height_by_floor_lower: dict[str, float] = {}
    for lv in levels:
        nm = str(lv.get("name") or "").strip().lower()
        hm = float(lv.get("height_m") or 0.0)
        if nm and 2.2 <= hm <= 12.0:
            height_by_floor_lower[nm] = hm

    with project_write_lock(project_id), _main._ANN_LOCK:
        ann = _main._read_annotations(project_id)
    s_levels = ann.get("sheet_levels") if isinstance(ann.get("sheet_levels"), dict) else {}
    ann_sheets_by_id = {
        str(s.get("sheet_id")): s
        for s in (ann.get("sheets") or [])
        if isinstance(s, Mapping) and s.get("sheet_id")
    }

    scale_reads_map: dict[str, dict[str, Any]] = {}
    sr_path = store.PROJECTS_DIR / project_id / "index" / "scale_reads.json"
    if sr_path.is_file():
        try:
            sr_data = json.loads(sr_path.read_text(encoding="utf-8"))
            if isinstance(sr_data, dict):
                reads_obj = sr_data.get("reads") if isinstance(sr_data.get("reads"), dict) else sr_data
                rec_sr = store.get_project(project_id) or {}
                sha_to_name: dict[str, str] = {}
                for sf in rec_sr.get("source_files") or []:
                    if isinstance(sf, Mapping) and sf.get("sha256") and sf.get("name"):
                        sha_k = str(sf["sha256"])
                        if sha_k not in sha_to_name or not sf.get("superseded_by"):
                            sha_to_name[sha_k] = str(sf["name"])
                for k, v in reads_obj.items():
                    if not isinstance(v, dict):
                        continue
                    ks = str(k)
                    scale_reads_map[ks] = v
                    if ":" in ks:
                        sha_part, p0_part = ks.split(":", 1)
                        fname = sha_to_name.get(sha_part)
                        if fname and p0_part.isdigit():
                            p1 = int(p0_part) + 1
                            skey = f"{fname}#{p1}" if p1 > 1 else fname
                            scale_reads_map[skey] = v
                            if p1 == 1:
                                scale_reads_map[f"{fname}#1"] = v
        except (OSError, ValueError):
            pass

    summary = plan_index.summary(project_id, sheets=True) or {}
    all_sheets = _collect_all_sheets(project_id, summary)
    if sheet_ids:
        wanted = set(str(s) for s in sheet_ids)
        targets = [s for s in all_sheets if s.get("sheet_id") in wanted]
    else:
        targets = [
            s for s in all_sheets
            if re.search(r"\b(?:PLAN|DENAH|LAYOUT|PONDASI|FOUNDATION|FRAMING|KOLOM|BALOK|SLAB|PELAT|TIE\s*BEAM|SLOOF)\b", str(s.get("title") or ""), re.I)
            and not _PLAN_SKIP_RE.search(str(s.get("title") or ""))
        ] or all_sheets

    has_dedicated = {
        "column": any(_PLAN_COL_RE.search(str(s.get("title") or "")) for s in targets),
        "beam": any(_PLAN_BEAM_RE.search(str(s.get("title") or "")) for s in targets),
        "tie_beam": any(_PLAN_TIE_BEAM_RE.search(str(s.get("title") or "")) for s in targets),
        "footing": any(_PLAN_FOOTING_RE.search(str(s.get("title") or "")) for s in targets),
        "slab": any(_PLAN_SLAB_RE.search(str(s.get("title") or "")) for s in targets),
    }

    # Pre-check which plan_tags have floor-specific variants (e.g. K1-LG, K1-1, K1-2, K1-M)
    floor_variants_by_tag: dict[str, set[str]] = {}
    for m in members:
        pt = str(m.get("plan_tag") or m["code"]).upper()
        ft = str(m.get("floor_tag") or "").upper()
        if ft:
            floor_variants_by_tag.setdefault(pt, set()).add(ft)

    tag_patterns = {
        m["code"]: re.compile(r"(?<![A-Za-z0-9\-])" + re.escape(str(m.get("plan_tag") or m["code"])) + r"(?![A-Za-z0-9\-])", re.I)
        for m in members
    }

    # Per-member accumulators
    acc_counts: dict[str, dict[str, float]] = {m["code"]: {} for m in members}
    acc_lengths: dict[str, dict[str, float]] = {m["code"]: {} for m in members}
    acc_areas: dict[str, dict[str, float]] = {m["code"]: {} for m in members}
    acc_spans: dict[str, int] = {m["code"]: 0 for m in members}
    acc_breakdown: dict[str, list[dict[str, Any]]] = {m["code"]: [] for m in members}
    acc_method: dict[str, str] = {m["code"]: "" for m in members}

    beam_default_span = float(cur["settings"].get("beam_default_span_m") or 5.0)
    plan_sheets_measured = 0
    vision_cache = _load_vision_cache_by_sheet(project_id)

    # Extract clean inter-story & pedestal heights from main building section drawings
    # (used when BIM levels are noisy/missing or for sub-story pedestals).
    sec_info = _extract_section_story_heights(project_id, all_sheets)
    sec_pedestal_h: float | None = sec_info.get("pedestal_height_m")
    sec_story_heights: list[float] = list(sec_info.get("story_heights") or [])
    sec_tier_count: int = int(sec_info.get("tier_count") or 0)
    bim_levels_noisy = bool(len(levels) > 12 or not height_by_floor_lower)

    # Check if any column plan sheet explicitly targets LG (otherwise K1-LG maps to K.UG)
    has_lg_plan = any(
        _PLAN_COL_RE.search(str(s.get("title") or ""))
        and _normalize_floor_tag(str(s.get("title") or ""))[0] == "LG"
        for s in targets
    )

    # Build scale-matched template grids from vision-indexed plan sheets for unindexed sibling plans
    # (keyed by effective upp so a 1:50 utility sheet never inherits 1:150 main-building grids).
    template_grids_pool: list[tuple[float, list[float], list[float]]] = []
    for vsid, vc in vision_cache.items():
        if str(vc.get("sheet_kind") or "").lower() != "plan":
            continue
        gb = vc.get("grid_bubbles") or []
        vs = sorted(set(
            round((float(g["pos_norm"]) / 100.0 if float(g["pos_norm"]) > 1.0 else float(g["pos_norm"])), 4)
            for g in gb
            if isinstance(g, Mapping) and str(g.get("axis") or "").lower() == "v" and g.get("pos_norm") is not None
        ))
        hs = sorted(set(
            round((float(g["pos_norm"]) / 100.0 if float(g["pos_norm"]) > 1.0 else float(g["pos_norm"])), 4)
            for g in gb
            if isinstance(g, Mapping) and str(g.get("axis") or "").lower() == "h" and g.get("pos_norm") is not None
        ))
        vs = [x for x in vs if 0.01 <= x <= 0.95]
        hs = [y for y in hs if 0.01 <= y <= 0.95]
        if len(vs) >= 2 and len(hs) >= 2:
            v_upp = _effective_sheet_upp(ann_sheets_by_id.get(vsid), scale_reads_map.get(vsid)) or 0.0
            template_grids_pool.append((v_upp, vs, hs))

    def _pick_template_grids(sheet_upp: float | None) -> tuple[list[float], list[float]]:
        if not template_grids_pool:
            return [], []
        best_v: list[float] = []
        best_h: list[float] = []
        for t_upp, vs, hs in template_grids_pool:
            if sheet_upp and sheet_upp > 0 and t_upp > 0:
                if abs(sheet_upp - t_upp) / max(sheet_upp, t_upp) > 0.08:
                    continue
            if len(vs) + len(hs) > len(best_v) + len(best_h):
                best_v, best_h = vs, hs
        return list(best_v), list(best_h)

    # Order main-building non-pedestal column sheets bottom-to-top to map clean section story heights
    _ANCILLARY_PLAN_RE = re.compile(r"\b(?:POS\s*SATPAM|SECURITY|GUARD|PAGAR|FENCE|RUANG\s*UTILITAS|UTILITY)\b", re.I)
    main_col_sheets: list[dict[str, Any]] = [
        s for s in targets
        if _PLAN_COL_RE.search(str(s.get("title") or ""))
        and not re.search(r"\bPEDESTAL\b", str(s.get("title") or ""), re.I)
        and not _ANCILLARY_PLAN_RE.search(str(s.get("title") or ""))
    ]
    has_roof_col_plan = any(
        re.search(r"\b(?:ATAP|ROOF|DAK)\b", str(s.get("title") or ""), re.I)
        for s in main_col_sheets
    )
    sec_height_by_sid: dict[str, float] = {}
    if sec_story_heights and main_col_sheets:
        # Match main column sheets to section story heights (bottom-to-top, roof gets top tier)
        non_roof_cols = [s for s in main_col_sheets if not re.search(r"\b(?:ATAP|ROOF|DAK)\b", str(s.get("title") or ""), re.I)]
        roof_cols = [s for s in main_col_sheets if re.search(r"\b(?:ATAP|ROOF|DAK)\b", str(s.get("title") or ""), re.I)]
        for s_r in roof_cols:
            sec_height_by_sid[str(s_r.get("sheet_id") or "")] = sec_story_heights[-1]
        avail_lower = sec_story_heights[:-1] if (roof_cols and len(sec_story_heights) >= 2) else sec_story_heights
        for idx_c, s_c in enumerate(non_roof_cols):
            sid_c = str(s_c.get("sheet_id") or "")
            if idx_c < len(avail_lower):
                sec_height_by_sid[sid_c] = avail_lower[idx_c]
            elif avail_lower:
                sec_height_by_sid[sid_c] = avail_lower[-1]

    # Track per-sheet column points & metadata for duplicate adjacent upper-floor column detection
    col_sheet_records: dict[str, list[dict[str, Any]]] = {}

    for sh in targets:
        sid = str(sh.get("sheet_id") or "")
        sno = str(sh.get("sheet_no") or "").strip()
        stitle = str(sh.get("title") or "")
        al = alignments.get(sid) if isinstance(alignments.get(sid), Mapping) else {}
        is_pedestal_sheet = bool(re.search(r"\bPEDESTAL\b", stitle, re.I))
        is_ancillary_sheet = bool(_ANCILLARY_PLAN_RE.search(stitle))

        # Resolve floor name & real story height
        al_floor = str(al.get("floor_name") or "").strip()
        title_floor = "Pedestal" if is_pedestal_sheet else (
            bim_levels.canonical_floor_name(stitle) or boq_export.extract_floor_from_title(stitle)
        )
        ann_floor = boq_export.normalize_area_name(str(s_levels.get(sid) or ""))
        floor_name = title_floor or al_floor or ann_floor or "General / Unassigned"

        if is_pedestal_sheet:
            story_height_m: float | None = sec_pedestal_h if (sec_pedestal_h and 0.5 <= sec_pedestal_h <= 2.5) else 1.5
        else:
            bim_h = (
                height_by_floor_lower.get(floor_name.lower())
                or height_by_floor_lower.get(al_floor.lower())
                or None
            )
            sec_h = sec_height_by_sid.get(sid)
            if bim_levels_noisy and sec_h is not None:
                story_height_m = sec_h
            else:
                story_height_m = bim_h or sec_h

        pdf_path, p_1based = _sheet_pdf_page(project_id, sid)
        if not pdf_path.is_file():
            continue
        try:
            with pdfdoc.open_pdf(pdf_path) as doc:
                if p_1based < 1 or p_1based > len(doc):
                    continue
                pg = doc[p_1based - 1]
                pw = max(1.0, float(pg.rect.width))
                ph = max(1.0, float(pg.rect.height))
            words = pdfdoc.page_words(pdf_path, page=p_1based) or []
        except Exception:  # noqa: BLE001
            continue
        if not words:
            continue
        plan_sheets_measured += 1

        # Sheet calibration -> meters per normalized page unit
        upp = _effective_sheet_upp(ann_sheets_by_id.get(sid), scale_reads_map.get(sid))
        m_per_nx = (upp * 0.3048 * pw * 2.0) if (upp and upp > 0) else 0.0
        m_per_ny = (upp * 0.3048 * ph * 2.0) if (upp and upp > 0) else 0.0

        # Extract normalized words first (needed for border grid detection too)
        raw_tokens: list[tuple[float, float, float, float, str]] = []
        for w in words:
            if len(w) < 5:
                continue
            txt = str(w[4]).strip()
            if not txt:
                continue
            x0, y0, x1, y1 = float(w[0]) / pw, float(w[1]) / ph, float(w[2]) / pw, float(w[3]) / ph
            cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
            raw_tokens.append((cx, cy, abs(x1 - x0), abs(y1 - y0), txt))

        # Extract sorted structural grid coordinates (normalized 0..1):
        # 1) sheet_alignment.grids  2) vision_cache.grid_bubbles
        # 3) same-scale sibling vision template grids (avoids stretched SHX bubble offset)
        # 4) page border bubble words fallback
        v_grids: list[float] = []
        h_grids: list[float] = []
        al_grids = al.get("grids") if isinstance(al.get("grids"), Mapping) else {}
        for g in (al_grids.get("v") or al_grids.get("vertical") or []):
            pos = float(g.get("pos_norm")) if isinstance(g, Mapping) and g.get("pos_norm") is not None else (float(g) if isinstance(g, (int, float)) else None)
            if pos is not None and 0.01 <= pos <= 0.95:
                v_grids.append(pos)
        for g in (al_grids.get("h") or al_grids.get("horizontal") or []):
            pos = float(g.get("pos_norm")) if isinstance(g, Mapping) and g.get("pos_norm") is not None else (float(g) if isinstance(g, (int, float)) else None)
            if pos is not None and 0.01 <= pos <= 0.95:
                h_grids.append(pos)
        if len(v_grids) < 2 or len(h_grids) < 2:
            vc_sh = vision_cache.get(sid) or {}
            for g in (vc_sh.get("grid_bubbles") or []):
                if not isinstance(g, Mapping) or g.get("pos_norm") is None:
                    continue
                pos = float(g["pos_norm"])
                if pos > 1.0:
                    pos /= 100.0
                if not (0.01 <= pos <= 0.95):
                    continue
                ax = str(g.get("axis") or "").lower()
                if ax == "v" and len(v_grids) < 20:
                    v_grids.append(pos)
                elif ax == "h" and len(h_grids) < 20:
                    h_grids.append(pos)
        if (len(v_grids) < 2 or len(h_grids) < 2) and not is_ancillary_sheet:
            tv, th = _pick_template_grids(upp)
            if len(v_grids) < 2 and len(tv) >= 2:
                v_grids = tv
            if len(h_grids) < 2 and len(th) >= 2:
                h_grids = th
        if len(v_grids) < 2 or len(h_grids) < 2:
            bv, bh = _extract_border_grids_from_tokens(raw_tokens)
            if len(v_grids) < 2 and len(bv) >= 2:
                v_grids = bv
            if len(h_grids) < 2 and len(bh) >= 2:
                h_grids = bh
        v_grids = sorted(set(round(x, 4) for x in v_grids))
        h_grids = sorted(set(round(y, 4) for y in h_grids))
        has_calibrated_grids = bool(m_per_nx > 0 and m_per_ny > 0 and (len(v_grids) >= 2 or len(h_grids) >= 2))

        # Median grid bay length & area as clean fallbacks for edge tags
        bay_xs = [(v_grids[i + 1] - v_grids[i]) * m_per_nx for i in range(len(v_grids) - 1) if 0.6 <= (v_grids[i + 1] - v_grids[i]) * m_per_nx <= 22.0]
        bay_ys = [(h_grids[i + 1] - h_grids[i]) * m_per_ny for i in range(len(h_grids) - 1) if 0.6 <= (h_grids[i + 1] - h_grids[i]) * m_per_ny <= 22.0]
        all_bays = sorted(bay_xs + bay_ys)
        med_bay_m = all_bays[len(all_bays) // 2] if all_bays else beam_default_span
        med_area_m2 = (bay_xs[len(bay_xs) // 2] * bay_ys[len(bay_ys) // 2]) if (bay_xs and bay_ys) else 25.0

        # Filter words outside title block (right margin x > 0.85 on wide landscape sheets with grids)
        x_max_plan = 0.85 if has_calibrated_grids else 1.0
        norm_tokens = [tok for tok in raw_tokens if tok[0] <= x_max_plan]

        tie_beam_plan_tags = {
            str(mm.get("plan_tag") or mm["code"]).upper()
            for mm in members
            if mm.get("type") == "tie_beam"
        }
        sheet_slab_hits: dict[str, list[tuple[float, float]]] = {}

        for m in members:
            code = m["code"]
            mtype = m["type"]
            if not _sheet_matches_member_type(mtype, stitle, has_dedicated):
                continue
            ft = str(m.get("floor_tag") or "").upper()
            pt = str(m.get("plan_tag") or code).upper()
            if mtype == "slab" and pt in tie_beam_plan_tags and _PLAN_TIE_BEAM_RE.search(stitle):
                # On combined foundation/sloof/slab utility sheets (e.g. STR-01-44), tags matching a
                # tie-beam plan_tag (e.g. S1 sloof) belong to the tie beam, not the main building slab.
                continue
            avail_v = floor_variants_by_tag.get(pt)
            if ft and not _floor_tag_matches(ft, stitle, floor_name, has_lg_plan=has_lg_plan, available_variants=avail_v):
                continue
            # If this is a generic member (no floor_tag) but floor-specific variants exist for this floor, skip to avoid double-counting
            if not ft and pt in floor_variants_by_tag:
                if any(_floor_tag_matches(vft, stitle, floor_name, has_lg_plan=has_lg_plan, available_variants=avail_v) for vft in floor_variants_by_tag[pt]):
                    continue

            rx = tag_patterns[code]
            hits: list[tuple[float, float, float, float]] = []
            for cx, cy, wn, hn, txt in norm_tokens:
                if rx.search(txt):
                    hits.append((cx, cy, wn, hn))
            if not hits:
                continue

            if mtype == "column":
                # Spatial deduplication (1.2% of page width)
                unique_pts: list[tuple[float, float]] = []
                for cx, cy, _wn, _hn in hits:
                    if not any(math.hypot(cx - ux, cy - uy) < 0.012 for ux, uy in unique_pts):
                        unique_pts.append((cx, cy))
                cnt = len(unique_pts)
                if cnt <= 0:
                    continue
                if is_pedestal_sheet:
                    eff_h = float(story_height_m) if (story_height_m and 0.5 <= float(story_height_m) <= 2.5) else 1.5
                else:
                    raw_mh = float(m.get("height_m") or 0.0)
                    fallback_h = raw_mh if raw_mh >= 2.2 else 3.5
                    eff_h = float(story_height_m) if (story_height_m and float(story_height_m) >= 2.2) else fallback_h
                len_m = round(cnt * eff_h, 3)
                col_sheet_records.setdefault(code, []).append({
                    "sheet_id": sid,
                    "sheet_no": sno,
                    "sheet_title": stitle,
                    "floor_name": floor_name,
                    "count": cnt,
                    "height_m": round(eff_h, 3),
                    "length_m": len_m,
                    "pts": unique_pts,
                    "is_ancillary": is_ancillary_sheet,
                    "used_levels": bool(story_height_m),
                })

            elif mtype == "footing":
                unique_pts = []
                for cx, cy, _wn, _hn in hits:
                    if not any(math.hypot(cx - ux, cy - uy) < 0.015 for ux, uy in unique_pts):
                        unique_pts.append((cx, cy))
                cnt = len(unique_pts)
                if cnt <= 0:
                    continue
                acc_counts[code][floor_name] = acc_counts[code].get(floor_name, 0.0) + float(cnt)
                acc_breakdown[code].append({
                    "sheet_id": sid,
                    "sheet_no": sno,
                    "floor_name": floor_name,
                    "count": cnt,
                })
                acc_method[code] = "plan_tag_count"

            elif mtype in ("beam", "tie_beam"):
                seen_segs: set[tuple[Any, ...]] = set()
                sheet_len = 0.0
                sheet_spans = 0
                used_grid = False
                for cx, cy, wn, hn in hits:
                    if has_calibrated_grids:
                        res = _measure_beam_span_on_grids(cx, cy, wn, hn, v_grids, h_grids, m_per_nx, m_per_ny)
                        if res is not None:
                            span_m, seg_key = res
                            if seg_key in seen_segs:
                                continue
                            seen_segs.add(seg_key)
                            sheet_len += span_m
                            sheet_spans += 1
                            used_grid = True
                            continue
                    # Fallback when outside grids or uncalibrated
                    pt_key = ("PT", round(cx, 2), round(cy, 2))
                    if pt_key in seen_segs:
                        continue
                    seen_segs.add(pt_key)
                    sheet_len += med_bay_m
                    sheet_spans += 1
                if sheet_spans > 0:
                    sheet_len = round(sheet_len, 2)
                    acc_counts[code][floor_name] = acc_counts[code].get(floor_name, 0.0) + float(sheet_spans)
                    acc_lengths[code][sid] = round(acc_lengths[code].get(sid, 0.0) + sheet_len, 2)
                    acc_spans[code] += sheet_spans
                    acc_breakdown[code].append({
                        "sheet_id": sid,
                        "sheet_no": sno,
                        "floor_name": floor_name,
                        "count": sheet_spans,
                        "length_m": sheet_len,
                    })
                    acc_method[code] = "grid_geometry" if used_grid else (acc_method[code] or "plan_bay_estimate")

            elif mtype == "slab":
                sheet_slab_hits[code] = [(cx, cy) for cx, cy, _wn, _hn in hits]

        # Resolve all slab members on this sheet together (shared-bay partitioning + cantilever strips + void deduction)
        if sheet_slab_hits:
            void_boxes = (
                _extract_void_x_boxes(pdf_path, p_1based, pw, ph, x_max_plan=x_max_plan)
                if has_calibrated_grids
                else []
            )
            slab_res = _measure_slabs_on_sheet_grids(
                sheet_slab_hits,
                v_grids if has_calibrated_grids else [],
                h_grids if has_calibrated_grids else [],
                m_per_nx,
                m_per_ny,
                med_area_m2,
                void_boxes=void_boxes,
            )
            for scode, (sheet_area, sheet_bays, used_grid) in slab_res.items():
                acc_counts[scode][floor_name] = acc_counts[scode].get(floor_name, 0.0) + float(sheet_bays)
                acc_areas[scode][sid] = round(acc_areas[scode].get(sid, 0.0) + sheet_area, 2)
                acc_breakdown[scode].append({
                    "sheet_id": sid,
                    "sheet_no": sno,
                    "floor_name": floor_name,
                    "count": sheet_bays,
                    "area_m2": sheet_area,
                })
                acc_method[scode] = "grid_geometry" if used_grid else (acc_method[scode] or "plan_bay_estimate")

    # Commit column sheet records, deduplicating redundant top-of-story column plan sheets
    # (e.g. DENAH KOLOM LT. MEZZANINE + DENAH KOLOM LT. MEP showing the exact same 26 columns
    # when DENAH KOLOM LT. ATAP sits above and total column sheets exceed section tier_count).
    total_main_col_sheets = len({
        rec["sheet_id"]
        for recs in col_sheet_records.values()
        for rec in recs
        if not rec.get("is_ancillary")
    })
    exceeds_section_tiers = bool(sec_tier_count > 0 and total_main_col_sheets > sec_tier_count)

    def _pts_overlap_ratio(pts_a: list[tuple[float, float]], pts_b: list[tuple[float, float]]) -> float:
        if not pts_a or not pts_b:
            return 0.0
        matched = sum(1 for ax, ay in pts_a if any(math.hypot(ax - bx, ay - by) <= 0.018 for bx, by in pts_b))
        return matched / max(len(pts_a), len(pts_b))

    for code, recs in col_sheet_records.items():
        kept_recs: list[dict[str, Any]] = []
        for rec in recs:
            if (
                exceeds_section_tiers
                and has_roof_col_plan
                and kept_recs
                and not rec.get("is_ancillary")
                and rec["count"] == kept_recs[-1]["count"]
                and re.search(r"\bMEP\b", str(rec.get("sheet_title") or ""), re.I)
                and _pts_overlap_ratio(rec["pts"], kept_recs[-1]["pts"]) >= 0.90
            ):
                log.info(
                    "rebar_details: skipping duplicate upper-story column sheet %s (%s) matching %s",
                    rec["sheet_id"],
                    rec["sheet_title"],
                    kept_recs[-1]["sheet_id"],
                )
                continue
            kept_recs.append(rec)

        for rec in kept_recs:
            fn = rec["floor_name"]
            sid_c = rec["sheet_id"]
            acc_counts[code][fn] = acc_counts[code].get(fn, 0.0) + float(rec["count"])
            acc_lengths[code][sid_c] = round(acc_lengths[code].get(sid_c, 0.0) + float(rec["length_m"]), 3)
            acc_breakdown[code].append({
                "sheet_id": sid_c,
                "sheet_no": rec["sheet_no"],
                "floor_name": fn,
                "count": rec["count"],
                "height_m": rec["height_m"],
                "length_m": rec["length_m"],
            })
            acc_method[code] = "bim_levels_and_tags" if rec["used_levels"] else (acc_method[code] or "plan_tag_count")

    measured_members = 0
    for m in members:
        code = m["code"]
        cmap = acc_counts.get(code) or {}
        if not cmap:
            if sheet_ids is None and not m.get("manual_edit"):
                m["area_counts"] = {}
                m["ai_count"] = None
                m["measured_count"] = 0
                m["measured_length_m"] = 0.0
                m["measured_area_m2"] = 0.0
                m["measured_span_count"] = 0
                m["measured_avg_span_m"] = 0.0
                m["plan_lengths_m"] = {}
                m["plan_areas_m2"] = {}
                m["floor_breakdown"] = []
                m["measurement_method"] = ""
            continue
        measured_members += 1
        total_cnt = int(round(sum(cmap.values())))
        m["area_counts"] = {k: round(v, 2) for k, v in cmap.items()}
        m["ai_count"] = float(total_cnt)
        m["measured_count"] = total_cnt
        m["floor_breakdown"] = acc_breakdown.get(code) or []
        m["measurement_method"] = acc_method.get(code) or "plan_tag_count"
        if m["type"] == "column":
            tot_len = round(sum((acc_lengths.get(code) or {}).values()), 3)
            m["measured_length_m"] = tot_len
            m["plan_lengths_m"] = acc_lengths.get(code) or {}
            if total_cnt > 0 and tot_len > 0 and not m.get("manual_edit"):
                m["height_m"] = round(tot_len / total_cnt, 3)
            if not m.get("manual_edit") and m.get("main_bars"):
                est_lx, est_ly = _estimate_column_legs(
                    str(m.get("main_bars") or ""),
                    _num(m.get("width_mm"), 0.0),
                    _num(m.get("depth_mm"), 0.0),
                    _num(m.get("cover_mm"), 40.0),
                )
                if int(m.get("legs_x") or 2) > est_lx:
                    m["legs_x"] = est_lx
                if int(m.get("legs_y") or 2) > est_ly:
                    m["legs_y"] = est_ly
        elif m["type"] in ("beam", "tie_beam"):
            tot_len = round(sum((acc_lengths.get(code) or {}).values()), 2)
            tot_sp = int(acc_spans.get(code) or total_cnt)
            m["measured_length_m"] = tot_len
            m["measured_span_count"] = tot_sp
            m["measured_avg_span_m"] = round(tot_len / tot_sp, 3) if tot_sp > 0 else 0.0
            m["plan_lengths_m"] = acc_lengths.get(code) or {}
        elif m["type"] == "slab":
            tot_area = round(sum((acc_areas.get(code) or {}).values()), 2)
            m["measured_area_m2"] = tot_area
            m["plan_areas_m2"] = acc_areas.get(code) or {}

    with project_write_lock(project_id):
        save_raw(project_id, cur["settings"], members)
    resolved = resolve_project_rebar(project_id)
    return {
        **resolved,
        "measurement": {
            "plan_sheets_measured": plan_sheets_measured,
            "measured_members": measured_members,
            "levels_detected": len(levels),
        },
    }


def sync_to_canvas(project_id: str) -> dict[str, Any]:
    """Create or update Takeoff Canvas conditions for every rebar member so Canvas shapes measure them live."""
    import main as _main

    with project_write_lock(project_id), _main._ANN_LOCK:
        cur = load_raw(project_id)
        ann = _main._read_annotations(project_id)
        conds = list(ann.get("conditions") or [])
        by_id = {str(c.get("id")): c for c in conds if isinstance(c, dict) and c.get("id")}
        by_tag = {
            str(c.get("finish_tag") or c.get("tag") or "").strip().upper(): c
            for c in conds
            if isinstance(c, dict) and str(c.get("finish_tag") or c.get("tag") or "").strip()
        }

        palette = ("#0F766E", "#1D4ED8", "#B45309", "#7C3AED", "#BE123C", "#047857")
        created = 0
        updated = 0
        new_members: list[dict[str, Any]] = []

        for idx, mem in enumerate(cur["members"]):
            code = mem["code"]
            mtype = mem["type"]
            if mtype in ("column", "footing"):
                m_kind = "count"
            elif mtype in ("beam", "tie_beam", "bored_pile", "driven_pile"):
                m_kind = "linear"
            else:
                m_kind = "area"
            height_ft = round(float(mem.get("height_m") or 3.5) / 0.3048, 4) if mtype == "column" else None

            target = by_id.get(mem.get("linked_condition_id") or "") or by_tag.get(code)
            if target is None:
                cid = f"rebar_{re.sub(r'[^a-zA-Z0-9]+', '_', code.lower())}_{uuid.uuid4().hex[:6]}"
                target = {
                    "id": cid,
                    "name": mem["name"],
                    "finish_tag": code,
                    "rebar_code": code,
                    "trade": "concrete",
                    "measure_type": m_kind,
                    "color": palette[idx % len(palette)],
                    "waste_pct": 0.0,
                    **({"height_ft": height_ft} if height_ft else {}),
                }
                conds.append(target)
                by_id[cid] = target
                created += 1
            else:
                target["name"] = mem["name"]
                target["finish_tag"] = code
                target["rebar_code"] = code
                target["trade"] = target.get("trade") or "concrete"
                target["waste_pct"] = 0.0
                if height_ft and not target.get("height_ft"):
                    target["height_ft"] = height_ft
                updated += 1

            new_members.append({**mem, "linked_condition_id": str(target["id"])})

        ann["conditions"] = conds
        _main._write_annotations(project_id, ann)
        save_raw(project_id, cur["settings"], new_members)

    resolved = resolve_project_rebar(project_id)
    return {**resolved, "sync": {"created": created, "updated": updated}}


def push_to_estimate(project_id: str) -> dict[str, Any]:
    """Sync structural rebar conditions to Canvas AND idempotently write Concrete, Formwork & Rebar lines to Estimate."""
    from modules.estimator_guide import pipeline
    from modules.estimator_guide.model import EstimateLine, Measure, ScopeItem, WorksheetModel

    sync_res = sync_to_canvas(project_id)
    members = sync_res.get("members") or []
    settings = sync_res.get("settings") or DEFAULT_SETTINGS

    wm = pipeline.load_model(project_id)
    if wm is None:
        wm = WorksheetModel(project_id=project_id)

    # Idempotently replace previously pushed structural lines & scope items
    wm.scope_items = [si for si in (wm.scope_items or []) if not str(si.id).startswith("rb_scope_")]
    wm.estimate_lines = [ln for ln in (wm.estimate_lines or []) if not str(ln.id).startswith("rb_est_")]

    scope_written = 0
    lines_written = 0
    waste_pct = float(settings.get("waste_pct") or 5.0)
    seen_slugs: dict[str, int] = {}

    for mem in members:
        qty = float(mem.get("measured_qty") or 0.0)
        if qty <= 0:
            continue
        code = str(mem.get("code") or "").strip().upper()
        base_slug = re.sub(r"[^a-z0-9]+", "_", code.lower()).strip("_") or "item"
        seen_slugs[base_slug] = seen_slugs.get(base_slug, 0) + 1
        slug = base_slug if seen_slugs[base_slug] == 1 else f"{base_slug}_{seen_slugs[base_slug]}"
        scope_id = f"rb_scope_{slug}"
        m_cnt = int(mem.get("measured_count") or 0) or None
        breakdown = mem.get("sheet_breakdown") or {}
        first_sheet = ""
        if isinstance(breakdown, dict) and breakdown:
            first_val = next(iter(breakdown.values()))
            if isinstance(first_val, dict):
                first_sheet = str(first_val.get("sheet_no") or first_val.get("sheet_id") or "")
        elif isinstance(breakdown, list) and breakdown and isinstance(breakdown[0], dict):
            first_sheet = str(breakdown[0].get("sheet_no") or breakdown[0].get("sheet_id") or "")
        wm.scope_items.append(
            ScopeItem(
                id=scope_id,
                trade="concrete",
                finish_tag=code,
                source_sheet=first_sheet,
                measure=Measure(count=m_cnt),
            )
        )
        scope_written += 1

        conc = float(mem.get("total_concrete_m3") or 0.0)
        if conc > 0:
            wm.estimate_lines.append(
                EstimateLine(
                    id=f"rb_est_{slug}_conc",
                    scope_item_ref=scope_id,
                    finish_tag=code,
                    item=f"{code} Concrete ({mem.get('concrete_grade') or 'K-300'})",
                    role="concrete",
                    cost_category="material",
                    unit="m3",
                    basis="manual",
                    qty=round(conc, 3),
                    base_qty=round(conc, 3),
                    rationale=f"Measured {qty:.2f} {mem['metrics']['basis_unit']} x {mem['metrics']['concrete_unit_m3']} m3/{mem['metrics']['basis_unit']}",
                )
            )
            lines_written += 1

        form = float(mem.get("total_formwork_m2") or 0.0)
        if form > 0:
            wm.estimate_lines.append(
                EstimateLine(
                    id=f"rb_est_{slug}_form",
                    scope_item_ref=scope_id,
                    finish_tag=code,
                    item=f"{code} Formwork",
                    role="formwork",
                    cost_category="labor",
                    unit="m2",
                    basis="manual",
                    qty=round(form, 3),
                    base_qty=round(form, 3),
                    rationale=f"Measured {qty:.2f} {mem['metrics']['basis_unit']} x {mem['metrics']['formwork_unit_m2']} m2/{mem['metrics']['basis_unit']}",
                )
            )
            lines_written += 1

        rebar_kg = float(mem.get("total_rebar_kg") or 0.0)
        if rebar_kg > 0:
            net_kg = float(mem.get("total_net_rebar_kg") or 0.0)
            ov_kg = float(mem.get("total_overlap_kg") or 0.0)
            w_kg = float(mem.get("total_waste_kg") or 0.0)
            spec = str(mem.get("spec_summary") or "").strip()
            wm.estimate_lines.append(
                EstimateLine(
                    id=f"rb_est_{slug}_rebar",
                    scope_item_ref=scope_id,
                    finish_tag=code,
                    item=f"{code} Reinforcement{f' ({spec})' if spec else ''}",
                    role="rebar",
                    cost_category="material",
                    unit="kg",
                    basis="manual",
                    qty=round(rebar_kg, 2),
                    base_qty=round(net_kg, 2),
                    waste_pct=waste_pct,
                    rationale=f"Net {net_kg:.1f} kg + Overlaps/Hooks {ov_kg:.1f} kg + Waste {w_kg:.1f} kg",
                )
            )
            lines_written += 1

    pipeline.save_model(project_id, wm)
    return {
        **sync_res,
        "estimate_push": {
            "scope_items_written": scope_written,
            "lines_written": lines_written,
        },
    }


# ── Generalized Pile Count, Discrepancy Detection & Questions Integration ────

_PILE_CAP_COUNT_RE = re.compile(r"\bPC\s*[-]?\s*(\d+)\b", re.I)

_BORED_PILE_KEY_RE = re.compile(
    r"\b(?:STRAUSS?\s*PILE|BORED\s*PILE|BORE\s*PILE|BOREPILE|TIANG\s*BOR|STRAUSS)\b",
    re.I,
)
_DRIVEN_PILE_KEY_RE = re.compile(
    r"\b(?:MINI\s*PILE|MINIPILE|SPUN\s*PILE|PC\s*PILE|TIANG\s*PANCANG|DRIVEN\s*PILE)\b"
    r"|\bMP(?:\d+|-[A-Z0-9]+)?(?=\s*[:=]?\s*(?:\d{2,4}\s*[xX×]\s*\d{2,4}|[Ø∅D]\s*\d{2,4}))",
    re.I,
)
_PILE_DIA_RE = re.compile(
    r"(?:[Ø∅]|DIA\.?|DIAMETER|(?<![A-Z0-9])D)\s*(\d{2,4})(?:\s*(mm|cm))?\b",
    re.I,
)
_PILE_RECT_RE = re.compile(
    r"\b(\d{2,4})\s*[xX×]\s*(\d{2,4})\s*(mm|cm)?\b",
    re.I,
)
_PILE_LEN_RE = re.compile(
    r"\bL\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(m|mm|cm)?\b",
    re.I,
)
_PILE_MAIN_REBAR_RE = re.compile(
    r"\b(\d{1,2})\s*[-]?\s*(D|Ø|∅|P|T)\s*(\d{1,2})\b",
    re.I,
)
_PILE_SPIRAL_RE = re.compile(
    r"\b(SPIRAL|SENGKANG|BEGEL|HOOP)?\s*(D|Ø|∅|P|T)\s*(\d{1,2})\s*[-@]\s*(\d{2,3})(?:\s*/\s*(\d{2,3}))?\b",
    re.I,
)
_PILE_GRADE_RE = re.compile(
    r"\b(K-?\s*\d{3}|fc['’]?\s*\d{2}(?:\.\d+)?\s*MPa)\b",
    re.I,
)


def count_piles_from_pile_caps(members: Iterable[Mapping[str, Any]]) -> int:
    """Sum total foundation piles implied by pile caps (e.g. PC2×2 + PC3×3 + PC4×4)."""
    total = 0
    for mem in members or ():
        if not isinstance(mem, Mapping):
            continue
        code = str(mem.get("code") or mem.get("plan_tag") or "").strip()
        name = str(mem.get("name") or "").strip()
        mtype = normalize_member_type(mem.get("type"), code, name)
        if mtype != "footing":
            continue
        n_piles = int(_num(mem.get("piles_per_cap"), 0.0))
        if n_piles <= 0:
            m_pc = _PILE_CAP_COUNT_RE.search(code) or _PILE_CAP_COUNT_RE.search(name)
            if not m_pc:
                continue
            n_piles = int(m_pc.group(1))
        if n_piles <= 0:
            continue

        qty = 0.0
        for key in ("measured_qty", "quantity_override", "measured_count", "ai_count", "count"):
            v = _num(mem.get(key), 0.0)
            if v > 0:
                qty = v
                break
        if qty <= 0 and isinstance(mem.get("area_counts"), Mapping):
            qty = sum(_num(v, 0.0) for v in mem["area_counts"].values() if _num(v, 0.0) > 0)
        if qty > 0:
            total += int(round(qty)) * n_piles
    return total


def _parse_pile_length_m(window: str) -> float:
    m = _PILE_LEN_RE.search(window)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = (m.group(2) or "m").lower()
    if unit == "mm" or (unit == "m" and val > 200.0):
        return round(val / 1000.0, 3)
    if unit == "cm":
        return round(val / 100.0, 3)
    return round(val, 3)


def detect_pile_specs_from_texts(pages: list[tuple[str, str]] | list[str]) -> dict[str, Any]:
    """Parse cast-in-place bored/strauss piles and precast driven/mini/spun piles from sheet texts.

    Flags ``has_discrepancy: True`` when >= 2 conflicting pile specs appear across sheets.
    """
    bored_by_sig: dict[tuple[Any, ...], dict[str, Any]] = {}
    driven_by_sig: dict[tuple[Any, ...], dict[str, Any]] = {}

    for idx, item in enumerate(pages or ()):
        if isinstance(item, tuple) and len(item) >= 2:
            sheet_label, text = str(item[0]).strip(), str(item[1] or "")
        else:
            sheet_label, text = f"page {idx + 1}", str(item or "")
        if not text:
            continue

        # 1. Cast-in-place Bored / Strauss pile matches
        for m in _BORED_PILE_KEY_RE.finditer(text):
            lo, hi = max(0, m.start() - 30), min(len(text), m.end() + 180)
            window = text[lo:hi]
            after = text[m.start():hi]
            snippet = re.sub(r"\s+", " ", window).strip()[:180]

            dia_mm = 0.0
            for md in _PILE_DIA_RE.finditer(after):
                raw_d = float(md.group(1))
                unit = (md.group(2) or "").lower()
                d_mm = raw_d * 10.0 if (unit == "cm" or (raw_d <= 120.0 and raw_d >= 20.0 and unit != "mm")) else raw_d
                if 150.0 <= d_mm <= 2000.0:
                    dia_mm = round(d_mm, 1)
                    break
            if dia_mm <= 0.0:
                dia_mm = 400.0

            pile_len_m = _parse_pile_length_m(after)

            main_bars: dict[str, Any] = {"count": 0, "dia_mm": 0.0}
            for mb in _PILE_MAIN_REBAR_RE.finditer(after):
                cnt = int(mb.group(1))
                d_bar = float(mb.group(3))
                if 3 <= cnt <= 40 and 8.0 <= d_bar <= 40.0:
                    main_bars = {"count": cnt, "dia_mm": round(d_bar, 2)}
                    break

            stirrups: dict[str, Any] = {
                "dia_mm": 0.0,
                "spacing_confine_mm": 150.0,
                "spacing_mid_mm": 200.0,
                "legs": 1,
                "is_spiral": True,
            }
            for ms in _PILE_SPIRAL_RE.finditer(after):
                d_sp = float(ms.group(3))
                sp1 = float(ms.group(4))
                sp2 = float(ms.group(5) or sp1)
                if 6.0 <= d_sp <= 19.0 and 50.0 <= sp1 <= 400.0:
                    kw = (ms.group(1) or "").upper()
                    stirrups = {
                        "dia_mm": round(d_sp, 2),
                        "spacing_confine_mm": round(sp1, 1),
                        "spacing_mid_mm": round(sp2, 1),
                        "legs": 1,
                        "is_spiral": kw != "HOOP",
                    }
                    break

            mg = _PILE_GRADE_RE.search(after)
            grade = re.sub(r"\s+", " ", mg.group(1)).strip() if mg else "K-300 / fc' 25 MPa"

            sig = ("bored_pile", dia_mm, pile_len_m)
            entry = bored_by_sig.get(sig)
            if entry is None:
                code = f"BP{len(bored_by_sig) + 1}"
                len_lbl = f" L={pile_len_m:g}m" if pile_len_m > 0 else ""
                entry = {
                    "code": code,
                    "type": "bored_pile",
                    "name": f"Strauss / Bored Pile Ø{int(round(dia_mm))} mm{len_lbl}",
                    "diameter_mm": dia_mm,
                    "width_mm": dia_mm,
                    "depth_mm": dia_mm,
                    "pile_length_m": pile_len_m,
                    "cover_mm": 75.0,
                    "main_bars": main_bars,
                    "stirrups": stirrups,
                    "concrete_grade": grade,
                    "source_sheet": sheet_label,
                    "sheets": [],
                    "snippets": [],
                }
                bored_by_sig[sig] = entry
            else:
                if main_bars["count"] > 0 and entry["main_bars"]["count"] <= 0:
                    entry["main_bars"] = main_bars
                if stirrups["dia_mm"] > 0 and entry["stirrups"]["dia_mm"] <= 0:
                    entry["stirrups"] = stirrups
            if sheet_label and sheet_label not in entry["sheets"]:
                entry["sheets"].append(sheet_label)
            if len(entry["snippets"]) < 4:
                entry["snippets"].append({"sheet": sheet_label, "snippet": snippet})

        # 2. Precast Driven / Mini / Spun pile matches
        for m in _DRIVEN_PILE_KEY_RE.finditer(text):
            lo, hi = max(0, m.start() - 30), min(len(text), m.end() + 180)
            window = text[lo:hi]
            after = text[m.start():hi]
            snippet = re.sub(r"\s+", " ", window).strip()[:180]
            matched_kw = m.group(0).upper()

            w_mm = 0.0
            h_mm = 0.0
            dia_mm: float | None = None
            mr = _PILE_RECT_RE.search(after)
            if mr and "SPUN" not in matched_kw:
                a, b = float(mr.group(1)), float(mr.group(2))
                unit = (mr.group(3) or "").lower()
                if unit == "cm" or (a <= 80.0 and b <= 80.0 and unit != "mm"):
                    a *= 10.0
                    b *= 10.0
                if 150.0 <= a <= 1000.0 and 150.0 <= b <= 1000.0:
                    w_mm, h_mm = round(a, 1), round(b, 1)
            if w_mm <= 0.0:
                for md in _PILE_DIA_RE.finditer(after):
                    raw_d = float(md.group(1))
                    unit = (md.group(2) or "").lower()
                    d_mm = raw_d * 10.0 if (unit == "cm" or (raw_d <= 120.0 and raw_d >= 20.0 and unit != "mm")) else raw_d
                    if 150.0 <= d_mm <= 1500.0:
                        dia_mm = round(d_mm, 1)
                        w_mm = h_mm = dia_mm
                        break
            if w_mm <= 0.0:
                w_mm = h_mm = 250.0

            pile_len_m = _parse_pile_length_m(after)
            mg = _PILE_GRADE_RE.search(after)
            grade = re.sub(r"\s+", " ", mg.group(1)).strip() if mg else "K-450 / fc' 40 MPa"

            sig = ("driven_pile", dia_mm or 0.0, w_mm, h_mm, pile_len_m)
            entry = driven_by_sig.get(sig)
            if entry is None:
                code = f"MP{len(driven_by_sig) + 1}"
                len_lbl = f" L={pile_len_m:g}m" if pile_len_m > 0 else ""
                if dia_mm:
                    nm = f"Spun / Driven Pile Ø{int(round(dia_mm))} mm{len_lbl}"
                else:
                    nm = f"Precast Mini Pile {int(round(w_mm))}x{int(round(h_mm))} mm{len_lbl}"
                entry = {
                    "code": code,
                    "type": "driven_pile",
                    "name": nm,
                    "width_mm": w_mm,
                    "depth_mm": h_mm,
                    **({"diameter_mm": dia_mm} if dia_mm else {}),
                    "pile_length_m": pile_len_m,
                    "concrete_grade": grade,
                    "source_sheet": sheet_label,
                    "sheets": [],
                    "snippets": [],
                }
                driven_by_sig[sig] = entry
            if sheet_label and sheet_label not in entry["sheets"]:
                entry["sheets"].append(sheet_label)
            if len(entry["snippets"]) < 4:
                entry["snippets"].append({"sheet": sheet_label, "snippet": snippet})

    bored_list = list(bored_by_sig.values())
    driven_list = list(driven_by_sig.values())
    all_specs = bored_list + driven_list
    has_discrepancy = len(all_specs) >= 2
    if has_discrepancy:
        summary = "Conflicting pile specs across sheets: " + " vs ".join(
            f"{s['name']} ({', '.join(s['sheets'])})" for s in all_specs
        )
    elif len(all_specs) == 1:
        s0 = all_specs[0]
        summary = f"Single pile spec detected: {s0['name']} ({', '.join(s0['sheets'])})"
    else:
        summary = "No foundation pile specifications detected."

    return {
        "bored_piles": bored_list,
        "driven_piles": driven_list,
        "specs": all_specs,
        "has_discrepancy": has_discrepancy,
        "summary": summary,
    }


def _normalize_question_citations(
    raw_cits: Iterable[Any] | None,
    fallback_spec: Mapping[str, Any],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in raw_cits or ():
        if isinstance(c, Mapping):
            d = dict(c)
            if d.get("sheet_id") or d.get("ref"):
                out.append(d)
            elif d.get("sheet_label"):
                out.append({**d, "ref": str(d["sheet_label"])})
        elif isinstance(c, str) and c.strip():
            s = c.strip()
            out.append({"ref": s, "sheet_label": s})
    if not out:
        sheets = fallback_spec.get("sheets") or (
            [fallback_spec["source_sheet"]] if fallback_spec.get("source_sheet") else []
        )
        for sh in sheets:
            sh_s = str(sh or "").strip()
            if sh_s:
                out.append({"ref": sh_s, "sheet_label": sh_s})
    if not out:
        out.append({"ref": str(fallback_spec.get("code") or "Foundation Drawing")})
    return out


def build_pile_discrepancy_question(
    option_a_spec: Mapping[str, Any],
    option_b_spec: Mapping[str, Any],
    *,
    title: str = "",
    context: str = "",
    citations_a: Iterable[Any] | None = None,
    citations_b: Iterable[Any] | None = None,
) -> dict[str, Any]:
    """Build a valid ``questions.validate_raise`` payload for a foundation pile type discrepancy."""
    opt_a = normalize_member(option_a_spec, 0)
    opt_b = normalize_member(option_b_spec, 1)

    cits_a = _normalize_question_citations(citations_a, option_a_spec)
    cits_b = _normalize_question_citations(citations_b, option_b_spec)

    label_a = opt_a.get("name") or f"{opt_a['code']} ({opt_a['type']})"
    label_b = opt_b.get("name") or f"{opt_b['code']} ({opt_b['type']})"
    detail_a = format_rebar_spec_summary(opt_a) or opt_a.get("notes") or ""
    detail_b = format_rebar_spec_summary(opt_b) or opt_b.get("notes") or ""

    q_title = str(title or "").strip() or (
        f"Foundation pile type discrepancy: {label_a} vs {label_b}"
    )
    q_context = str(context or "").strip() or (
        f"Foundation drawings show conflicting pile specifications: Option A ({label_a}) "
        f"vs Option B ({label_b}). Select the governing pile specification to carry in the BOQ."
    )

    replace_codes = list(dict.fromkeys([opt_a["code"], opt_b["code"]]))
    option_specs = {"A": opt_a, "B": opt_b}

    return {
        "title": q_title,
        "context": q_context,
        "options": [
            {
                "key": "A",
                "label": label_a,
                "detail": detail_a,
                "citations": cits_a,
            },
            {
                "key": "B",
                "label": label_b,
                "detail": detail_b,
                "citations": cits_b,
            },
        ],
        "citations": cits_a + cits_b,
        "recommended": "A",
        "carried": "A",
        "audience": "estimator",
        "rank": 1,
        "source": "engine:structural_discrepancy",
        "relates_to": {
            "kind": "structural_discrepancy",
            "discrepancy_key": "foundation_pile_type",
            "member_code": opt_a["code"],
            "replace_codes": replace_codes,
            "option_specs": option_specs,
            "structural_discrepancy": ["foundation_pile_type"],
            "option_specs_json": [json.dumps(option_specs, ensure_ascii=False)],
        },
    }


def apply_structural_discrepancy_choice(
    project_id: str,
    relates_to: Mapping[str, Any],
    choice: str,
) -> dict[str, Any]:
    """Apply an estimator's selected structural discrepancy option to ``structural_rebar.json``."""
    choice_key = str(choice or "").strip().upper()
    option_specs: dict[str, Any] = {}
    if isinstance(relates_to, Mapping):
        for key in ("option_specs", "option_specs_json"):
            raw_specs = relates_to.get(key)
            if isinstance(raw_specs, Mapping):
                option_specs = dict(raw_specs)
                break
            if isinstance(raw_specs, list) and raw_specs:
                raw_specs = raw_specs[0]
            if isinstance(raw_specs, str) and raw_specs.strip():
                try:
                    parsed = json.loads(raw_specs)
                    if isinstance(parsed, dict):
                        option_specs = parsed
                        break
                except ValueError:
                    continue

    spec = option_specs.get(choice_key)
    if not isinstance(spec, Mapping):
        return {"applied": False, "choice": choice_key, "reason": "unknown_choice"}

    replace_codes_raw = relates_to.get("replace_codes") if isinstance(relates_to, Mapping) else None
    replace_codes: set[str] = set()
    if isinstance(replace_codes_raw, (list, tuple, set)):
        for c in replace_codes_raw:
            cs = str(c or "").strip().upper()
            if cs:
                replace_codes.add(cs)
    if not replace_codes and isinstance(relates_to, Mapping) and relates_to.get("member_code"):
        mc = relates_to["member_code"]
        if isinstance(mc, (list, tuple, set)):
            for c in mc:
                cs = str(c or "").strip().upper()
                if cs:
                    replace_codes.add(cs)
        else:
            replace_codes.add(str(mc).strip().upper())
    for opt_s in option_specs.values():
        if isinstance(opt_s, Mapping) and opt_s.get("code"):
            replace_codes.add(str(opt_s["code"]).strip().upper())

    with project_write_lock(project_id):
        cur = load_raw(project_id)
        kept = [
            m for m in (cur.get("members") or [])
            if str(m.get("code") or "").strip().upper() not in replace_codes
        ]
        norm_spec = normalize_member(spec, len(kept))
        kept.append(norm_spec)
        save_rebar_details(project_id, cur.get("settings"), kept)

    return {
        "applied": True,
        "choice": choice_key,
        "code": norm_spec["code"],
        "type": norm_spec["type"],
    }


def sync_pile_discrepancy_question(
    project_id: str,
    question_payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Idempotently raise a pile discrepancy question and sync ``structural_rebar.json`` to the active choice."""
    from modules.estimator_guide import pipeline
    from modules.estimator_guide import questions as Q
    from modules.estimator_guide.model import WorksheetModel, question_id

    clean_fields, warnings = Q.validate_raise(dict(question_payload))
    qid = question_id(clean_fields["title"])
    clean_fields.setdefault("raised_by", "OpenTakeoff")
    clean_fields.setdefault("raised_at", datetime.now(timezone.utc).isoformat())
    clean_fields.setdefault("reviewed", True)

    with project_write_lock(project_id):
        model = pipeline.load_model(project_id)
        if model is None:
            model = WorksheetModel(project_id=project_id)
        model = pipeline.record_and_project(
            project_id,
            [{"target": "question_raise", "id": qid, "fields": clean_fields}],
            actor={"by": "OpenTakeoff", "actor_kind": "system", "on_behalf_of": ""},
            initial_model=model,
        )
        q = next((x for x in (getattr(model, "questions", None) or []) if x.id == qid), None)
        if q is not None and q.status == "decided" and str(q.choice or "").strip():
            active_choice = str(q.choice).strip().upper()
            q_status = "decided"
        else:
            active_choice = str((q.carried if q is not None else "") or clean_fields.get("carried") or "A").strip().upper()
            q_status = q.status if q is not None else "open"

        rel_source = question_payload.get("relates_to") if isinstance(question_payload.get("relates_to"), Mapping) else (q.relates_to if q is not None else {})
        applied = apply_structural_discrepancy_choice(project_id, rel_source, active_choice)

    return {
        "question_id": qid,
        "status": q_status,
        "choice": active_choice,
        "applied": applied,
        "warnings": warnings,
    }
