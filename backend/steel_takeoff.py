"""Structural steel takeoff catalog, parametric calculator, schedule builder,
drawing callout extractor, and drawing-vs-BOQ section spec comparator.

Standards covered: JIS G 3192 / JIS G 3350 / SNI 07-7178 / AISC equivalents.
Steel density: 7850 kg/m3 (7.85 kg/m2 per mm thickness).
"""
from __future__ import annotations

import math
import re
from typing import Any, Iterable

STEEL_DENSITY_KG_M3 = 7850.0
PLATE_KG_PER_M2_PER_MM = 7.85
DEFAULT_CONNECTION_PLATE_PCT = 8.0
DEFAULT_WASTE_PCT = 5.0
DEFAULT_PAINT_TYPE = "zinc_chromate"


# ---------------------------------------------------------------------------
# Helpers for geometry -> mass & paint surface
# ---------------------------------------------------------------------------

def _round(value: float, digits: int = 3) -> float:
    return round(float(value), digits)


def _wf_paint_m2_per_m(h: float, b: float, tw: float, tf: float) -> float:
    """Exterior paint perimeter (m2/m) of a WF / H-Beam section."""
    del tf  # outer perimeter cancels internal flange face overlap
    return (4.0 * b + 2.0 * h - 2.0 * tw) / 1000.0


def _wf_area_mm2(h: float, b: float, tw: float, tf: float) -> float:
    return 2.0 * b * tf + max(0.0, h - 2.0 * tf) * tw


def _cnp_paint_m2_per_m(h: float, b: float, c: float, t: float) -> float:
    """Both-sides paint surface (m2/m) of a light lip C-channel (CNP)."""
    developed_mm = max(0.0, h + 2.0 * b + 2.0 * c - 4.0 * t)
    return (2.0 * developed_mm) / 1000.0


def _cnp_area_mm2(h: float, b: float, c: float, t: float) -> float:
    """Approximate cross-sectional area (mm2) for an arbitrary lipped C-channel."""
    developed_mm = max(0.0, h + 2.0 * b + 2.0 * c - 4.0 * t)
    return developed_mm * t


def _hollow_paint_m2_per_m(h: float, b: float) -> float:
    """Exterior paint perimeter (m2/m) of a SHS/RHS hollow section."""
    return 2.0 * (h + b) / 1000.0


def _hollow_area_mm2(h: float, b: float, t: float) -> float:
    return max(0.0, 2.0 * t * (h + b - 2.0 * t))


def _angle_paint_m2_per_m(h: float, b: float) -> float:
    """Total paint perimeter (m2/m) of an L-angle section."""
    return 2.0 * (h + b) / 1000.0


def _angle_area_mm2(h: float, b: float, t: float) -> float:
    return max(0.0, t * (h + b - t))


def _round_bar_area_mm2(d: float) -> float:
    return math.pi * (d / 2.0) ** 2


def _round_bar_paint_m2_per_m(d: float) -> float:
    return math.pi * d / 1000.0


# ---------------------------------------------------------------------------
# Catalog: JIS / SNI / AISC standard sections
# ---------------------------------------------------------------------------

def _wf_entry(h: float, b: float, tw: float, tf: float, kg_per_m: float, family: str = "WF") -> dict[str, Any]:
    prefix = "H" if family == "H_BEAM" else "WF"
    def _fmt(v: float) -> str:
        return str(int(v)) if float(v).is_integer() else f"{v:g}"
    key = f"{prefix} {_fmt(h)}x{_fmt(b)}x{_fmt(tw)}x{_fmt(tf)}"
    return {
        "section": key,
        "family": family,
        "dims": {"h": h, "b": b, "tw": tw, "tf": tf},
        "kg_per_m": kg_per_m,
        "paint_m2_per_m": _round(_wf_paint_m2_per_m(h, b, tw, tf), 4),
        "standard": "JIS G 3192 / SNI",
        "source": "catalog",
    }


def _cnp_entry(h: float, b: float, c: float, t: float, kg_per_m: float) -> dict[str, Any]:
    def _fmt(v: float) -> str:
        return str(int(v)) if float(v).is_integer() else f"{v:g}"
    key = f"CNP {_fmt(h)}x{_fmt(b)}x{_fmt(c)}x{_fmt(t)}"
    return {
        "section": key,
        "family": "CNP",
        "dims": {"h": h, "b": b, "c": c, "t": t},
        "kg_per_m": kg_per_m,
        "paint_m2_per_m": _round(_cnp_paint_m2_per_m(h, b, c, t), 4),
        "standard": "JIS G 3350 / SNI",
        "source": "catalog",
    }


def _hollow_entry(h: float, b: float, t: float, kg_per_m: float | None = None) -> dict[str, Any]:
    if kg_per_m is None:
        kg_per_m = _hollow_area_mm2(h, b, t) * (STEEL_DENSITY_KG_M3 / 1e6)
    def _fmt(v: float) -> str:
        return str(int(v)) if float(v).is_integer() else f"{v:g}"
    family = "SHS" if abs(h - b) < 1e-6 else "RHS"
    key = f"HOLLOW {_fmt(h)}x{_fmt(b)}x{_fmt(t)}"
    return {
        "section": key,
        "family": family,
        "dims": {"h": h, "b": b, "t": t},
        "kg_per_m": _round(kg_per_m, 3),
        "paint_m2_per_m": _round(_hollow_paint_m2_per_m(h, b), 4),
        "standard": "JIS G 3466 / SNI",
        "source": "catalog",
    }


def _angle_entry(h: float, b: float, t: float, kg_per_m: float) -> dict[str, Any]:
    def _fmt(v: float) -> str:
        return str(int(v)) if float(v).is_integer() else f"{v:g}"
    key = f"L {_fmt(h)}x{_fmt(b)}x{_fmt(t)}"
    return {
        "section": key,
        "family": "ANGLE",
        "dims": {"h": h, "b": b, "t": t},
        "kg_per_m": kg_per_m,
        "paint_m2_per_m": _round(_angle_paint_m2_per_m(h, b), 4),
        "standard": "JIS G 3192 / SNI",
        "source": "catalog",
    }


def _round_bar_entry(d: float, kg_per_m: float | None = None) -> dict[str, Any]:
    if kg_per_m is None:
        kg_per_m = _round_bar_area_mm2(d) * (STEEL_DENSITY_KG_M3 / 1e6)
    d_str = str(int(d)) if float(d).is_integer() else f"{d:g}"
    return {
        "section": f"Ø{d_str}",
        "family": "ROUND_BAR",
        "dims": {"d": d},
        "kg_per_m": _round(kg_per_m, 3),
        "paint_m2_per_m": _round(_round_bar_paint_m2_per_m(d), 4),
        "standard": "SNI 2052 / JIS G 3112",
        "source": "catalog",
    }


# Wide Flange (WF 100x50 .. 600x200) — JIS G 3192 / SNI standard weights (kg/m)
_WF_CATALOG_ROWS = [
    (100, 50, 5, 7, 9.3),
    (125, 60, 6, 8, 13.2),
    (150, 75, 5, 7, 14.0),
    (175, 90, 5, 8, 18.1),
    (200, 100, 5.5, 8, 21.3),
    (250, 125, 6, 9, 29.6),
    (300, 150, 6.5, 9, 36.7),
    (350, 175, 7, 11, 49.6),
    (400, 200, 8, 13, 66.0),
    (450, 200, 9, 14, 76.0),
    (500, 200, 10, 16, 89.6),
    (600, 200, 11, 17, 106.0),
]

# H-Beam (compact square-flange series) — JIS G 3192
_HBEAM_CATALOG_ROWS = [
    (100, 100, 6, 8, 17.2),
    (125, 125, 6.5, 9, 23.8),
    (150, 150, 7, 10, 31.5),
    (175, 175, 7.5, 11, 40.2),
    (200, 200, 8, 12, 49.9),
    (250, 250, 9, 14, 72.4),
    (300, 300, 10, 15, 94.0),
    (350, 350, 12, 19, 137.0),
    (400, 400, 13, 21, 172.0),
]

# Light Lip C-Channel (CNP / C-Channel) — JIS G 3350 / SNI
_CNP_CATALOG_ROWS = [
    (75, 45, 15, 2.3, 3.25),
    (100, 50, 20, 2.3, 4.06),
    (100, 50, 20, 3.2, 5.50),
    (125, 50, 20, 2.3, 4.51),
    (125, 50, 20, 3.2, 6.13),
    (150, 50, 20, 2.3, 4.51),
    (150, 50, 20, 3.2, 6.76),
    (150, 65, 20, 2.3, 5.50),
    (150, 65, 20, 3.2, 7.51),
    (200, 75, 20, 2.3, 6.76),
    (200, 75, 20, 3.2, 9.27),
    (200, 75, 25, 3.2, 9.52),
]

# Square / Rectangular Hollow Sections (SHS / RHS)
_HOLLOW_CATALOG_ROWS = [
    (20, 20, 1.6, 0.92),
    (25, 25, 1.6, 1.17),
    (30, 30, 2.0, 1.76),
    (40, 40, 2.0, 2.39),
    (40, 40, 2.3, 2.72),
    (50, 50, 2.0, 3.01),
    (50, 50, 2.3, 3.44),
    (50, 50, 3.2, 4.69),
    (60, 60, 2.3, 4.16),
    (60, 60, 3.2, 5.69),
    (75, 75, 2.3, 5.25),
    (75, 75, 3.2, 7.20),
    (80, 80, 3.2, 7.70),
    (100, 100, 3.2, 9.72),
    (100, 100, 4.5, 13.45),
    (125, 125, 4.5, 16.98),
    (150, 150, 4.5, 20.52),
    (40, 20, 1.6, 1.42),
    (50, 25, 2.0, 2.26),
    (60, 30, 2.3, 3.08),
    (60, 40, 2.3, 3.44),
    (80, 40, 2.3, 4.16),
    (80, 40, 3.2, 5.69),
    (100, 50, 2.3, 5.25),
    (100, 50, 3.2, 7.20),
    (120, 60, 3.2, 8.71),
    (150, 75, 3.2, 10.97),
    (150, 100, 4.5, 16.98),
    (200, 100, 4.5, 20.52),
]

# Equal Angle L sections — JIS G 3192 / SNI
_ANGLE_CATALOG_ROWS = [
    (25, 25, 3, 1.12),
    (30, 30, 3, 1.36),
    (40, 40, 3, 1.83),
    (40, 40, 4, 2.42),
    (50, 50, 4, 3.06),
    (50, 50, 5, 3.77),
    (60, 60, 5, 4.57),
    (60, 60, 6, 5.42),
    (65, 65, 6, 5.91),
    (70, 70, 6, 6.38),
    (75, 75, 6, 6.85),
    (75, 75, 7, 7.90),
    (75, 75, 9, 9.96),
    (80, 80, 8, 9.66),
    (90, 90, 7, 9.59),
    (90, 90, 9, 12.2),
    (100, 100, 7, 10.7),
    (100, 100, 10, 14.9),
    (120, 120, 12, 21.6),
    (150, 150, 12, 27.3),
    (150, 150, 15, 33.6),
]

# Round Bar (plain/deformed tie rods, ikatan angin, trekstang) Ø8 .. Ø25
_ROUND_BAR_CATALOG_ROWS = [
    (8, 0.395),
    (10, 0.617),
    (12, 0.888),
    (14, 1.21),
    (16, 1.58),
    (19, 2.23),
    (20, 2.47),
    (22, 2.98),
    (25, 3.85),
]


def _build_catalog() -> dict[str, dict[str, Any]]:
    cat: dict[str, dict[str, Any]] = {}
    for row in _WF_CATALOG_ROWS:
        e = _wf_entry(*row, family="WF")
        cat[e["section"].upper()] = e
    for row in _HBEAM_CATALOG_ROWS:
        e = _wf_entry(*row, family="H_BEAM")
        cat[e["section"].upper()] = e
    for row in _CNP_CATALOG_ROWS:
        e = _cnp_entry(*row)
        cat[e["section"].upper()] = e
    for row in _HOLLOW_CATALOG_ROWS:
        e = _hollow_entry(*row)
        cat[e["section"].upper()] = e
    for row in _ANGLE_CATALOG_ROWS:
        e = _angle_entry(*row)
        cat[e["section"].upper()] = e
    for row in _ROUND_BAR_CATALOG_ROWS:
        e = _round_bar_entry(*row)
        cat[e["section"].upper()] = e
    return cat


STEEL_CATALOG: dict[str, dict[str, Any]] = _build_catalog()


def _fmt_num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{float(v):g}"


def _clean_text(text: str) -> str:
    s = str(text or "").strip()
    s = s.replace("×", "x").replace("X", "x")
    s = s.replace("ø", "Ø").replace("Φ", "Ø").replace("φ", "Ø")
    s = re.sub(r"\s+", " ", s)
    return s


# ---------------------------------------------------------------------------
# Lookup + Parametric Fallback
# ---------------------------------------------------------------------------

_NUM = r"\d+(?:\.\d+)?"
_WF_RE = re.compile(
    rf"^(?:WF|W|H[- ]?BEAM|HB|H)[- ]?({_NUM})\s*x\s*({_NUM})\s*x\s*({_NUM})\s*x\s*({_NUM})(?:\s*MM)?$",
    re.I,
)
_CNP_RE = re.compile(
    rf"^(?:CNP|C[- ]?CHANNEL|C)[- ]?({_NUM})\s*x\s*({_NUM})\s*x\s*({_NUM})\s*x\s*({_NUM})(?:\s*MM)?$",
    re.I,
)
_HOLLOW_RE = re.compile(
    rf"^(?:HOLLOW|HOL|SHS|RHS|HSS|PIPA\s+KOTAK)[- ]?({_NUM})\s*x\s*({_NUM})\s*x\s*({_NUM})(?:\s*MM)?$",
    re.I,
)
_ANGLE_RE = re.compile(
    rf"^(?:ANGLE\s+)?L[- ]?({_NUM})\s*x\s*({_NUM})\s*x\s*({_NUM})(?:\s*MM)?$",
    re.I,
)
_PLATE_THK_RE = re.compile(
    rf"^(?:STEEL\s+)?(?:PLATE|PLAT|PL)[- ]?(?:T\s*=\s*|THK\s*=\s*|THK\s+)?({_NUM})\s*(?:MM)?$",
    re.I,
)
_PLATE_DIM_RE = re.compile(
    rf"^(?:STEEL\s+)?(?:PLATE|PLAT|PL)[- ]?({_NUM})\s*x\s*({_NUM})(?:\s*MM)?$",
    re.I,
)
_ROUND_BAR_RE = re.compile(
    rf"^(?:ROUND\s*BAR\s+|RB[- ]?|DIA\.?[- ]?|Ø\s*)({_NUM})(?:\s*MM)?$",
    re.I,
)


def lookup_section(spec: str) -> dict[str, Any] | None:
    """Resolve a steel section string via catalog lookup, falling back to parametric formulas."""
    cleaned = _clean_text(spec)
    if not cleaned:
        return None
    upper = cleaned.upper()

    # WF / H-Beam
    m = _WF_RE.match(upper)
    if m:
        h, b, tw, tf = (float(g) for g in m.groups())
        is_hbeam = upper.startswith("H") and not upper.startswith("HOLLOW")
        prefix = "H" if is_hbeam else "WF"
        family = "H_BEAM" if is_hbeam else "WF"
        key = f"{prefix} {_fmt_num(h)}x{_fmt_num(b)}x{_fmt_num(tw)}x{_fmt_num(tf)}"
        if key.upper() in STEEL_CATALOG:
            return dict(STEEL_CATALOG[key.upper()])
        # Try alternate prefix in catalog (e.g. H vs WF)
        alt_prefix = "WF" if is_hbeam else "H"
        alt_key = f"{alt_prefix} {_fmt_num(h)}x{_fmt_num(b)}x{_fmt_num(tw)}x{_fmt_num(tf)}"
        if alt_key.upper() in STEEL_CATALOG:
            entry = dict(STEEL_CATALOG[alt_key.upper()])
            entry["section"] = key
            return entry
        kg_m = _wf_area_mm2(h, b, tw, tf) * (STEEL_DENSITY_KG_M3 / 1e6)
        return {
            "section": key,
            "family": family,
            "dims": {"h": h, "b": b, "tw": tw, "tf": tf},
            "kg_per_m": _round(kg_m, 3),
            "paint_m2_per_m": _round(_wf_paint_m2_per_m(h, b, tw, tf), 4),
            "standard": "parametric",
            "source": "parametric",
        }

    # CNP / C-Channel
    m = _CNP_RE.match(upper)
    if m:
        h, b, c, t = (float(g) for g in m.groups())
        key = f"CNP {_fmt_num(h)}x{_fmt_num(b)}x{_fmt_num(c)}x{_fmt_num(t)}"
        if key.upper() in STEEL_CATALOG:
            return dict(STEEL_CATALOG[key.upper()])
        kg_m = _cnp_area_mm2(h, b, c, t) * (STEEL_DENSITY_KG_M3 / 1e6)
        return {
            "section": key,
            "family": "CNP",
            "dims": {"h": h, "b": b, "c": c, "t": t},
            "kg_per_m": _round(kg_m, 3),
            "paint_m2_per_m": _round(_cnp_paint_m2_per_m(h, b, c, t), 4),
            "standard": "parametric",
            "source": "parametric",
        }

    # Hollow / SHS / RHS
    m = _HOLLOW_RE.match(upper)
    if m:
        h, b, t = (float(g) for g in m.groups())
        key = f"HOLLOW {_fmt_num(h)}x{_fmt_num(b)}x{_fmt_num(t)}"
        if key.upper() in STEEL_CATALOG:
            return dict(STEEL_CATALOG[key.upper()])
        family = "SHS" if abs(h - b) < 1e-6 else "RHS"
        kg_m = _hollow_area_mm2(h, b, t) * (STEEL_DENSITY_KG_M3 / 1e6)
        return {
            "section": key,
            "family": family,
            "dims": {"h": h, "b": b, "t": t},
            "kg_per_m": _round(kg_m, 3),
            "paint_m2_per_m": _round(_hollow_paint_m2_per_m(h, b), 4),
            "standard": "parametric",
            "source": "parametric",
        }

    # Angle L
    m = _ANGLE_RE.match(upper)
    if m:
        h, b, t = (float(g) for g in m.groups())
        key = f"L {_fmt_num(h)}x{_fmt_num(b)}x{_fmt_num(t)}"
        if key.upper() in STEEL_CATALOG:
            return dict(STEEL_CATALOG[key.upper()])
        kg_m = _angle_area_mm2(h, b, t) * (STEEL_DENSITY_KG_M3 / 1e6)
        return {
            "section": key,
            "family": "ANGLE",
            "dims": {"h": h, "b": b, "t": t},
            "kg_per_m": _round(kg_m, 3),
            "paint_m2_per_m": _round(_angle_paint_m2_per_m(h, b), 4),
            "standard": "parametric",
            "source": "parametric",
        }

    # Plate with width x thickness (mm)
    m = _PLATE_DIM_RE.match(upper)
    if m:
        w, t = (float(g) for g in m.groups())
        kg_per_m2 = _round(t * PLATE_KG_PER_M2_PER_MM, 3)
        kg_per_m = _round((w / 1000.0) * t * PLATE_KG_PER_M2_PER_MM, 3)
        paint_m2_per_m = _round(2.0 * (w + t) / 1000.0, 4)
        return {
            "section": f"PLATE {_fmt_num(w)}x{_fmt_num(t)}",
            "family": "PLATE",
            "dims": {"w": w, "t": t},
            "kg_per_m": kg_per_m,
            "kg_per_m2": kg_per_m2,
            "paint_m2_per_m": paint_m2_per_m,
            "standard": "parametric",
            "source": "parametric",
        }

    # Plate by thickness only (PLATE T=Nmm)
    m = _PLATE_THK_RE.match(upper)
    if m:
        t = float(m.group(1))
        kg_per_m2 = _round(t * PLATE_KG_PER_M2_PER_MM, 3)
        return {
            "section": f"PLATE T={_fmt_num(t)}mm",
            "family": "PLATE",
            "dims": {"t": t},
            "kg_per_m": kg_per_m2,
            "kg_per_m2": kg_per_m2,
            "paint_m2_per_m": 2.0,
            "standard": "parametric",
            "source": "parametric",
        }

    # Round bar ØD
    m = _ROUND_BAR_RE.match(upper)
    if m:
        d = float(m.group(1))
        key = f"Ø{_fmt_num(d)}"
        if key.upper() in STEEL_CATALOG:
            return dict(STEEL_CATALOG[key.upper()])
        kg_m = _round_bar_area_mm2(d) * (STEEL_DENSITY_KG_M3 / 1e6)
        return {
            "section": key,
            "family": "ROUND_BAR",
            "dims": {"d": d},
            "kg_per_m": _round(kg_m, 3),
            "paint_m2_per_m": _round(_round_bar_paint_m2_per_m(d), 4),
            "standard": "parametric",
            "source": "parametric",
        }

    return None


# ---------------------------------------------------------------------------
# Schedule tonnage & zinc chromate paint calculator
# ---------------------------------------------------------------------------

def compute_steel_schedule(
    members: Iterable[dict[str, Any]],
    connection_plate_pct: float = DEFAULT_CONNECTION_PLATE_PCT,
    waste_pct: float = DEFAULT_WASTE_PCT,
) -> dict[str, Any]:
    """Compute per-member and total steel tonnage and zinc chromate paint surface.

    Each member dict supports:
      - section (str): e.g. "WF 250x125x6x9", "CNP 200x75x20x3.2", "PLATE T=12mm"
      - length_m (float): member length in meters (required for linear profiles)
      - area_m2 (float): plate surface area in m2 (optional for PLATE sections)
      - qty (float/int): member count (default 1)
      - name / mark / label (str): optional identifier
      - kg_per_m / paint_m2_per_m (float): optional explicit overrides
    """
    conn_factor = max(0.0, float(connection_plate_pct)) / 100.0
    waste_factor = max(0.0, float(waste_pct)) / 100.0

    rows: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []

    tot_net = 0.0
    tot_plate = 0.0
    tot_waste = 0.0
    tot_paint = 0.0

    for idx, item in enumerate(members or ()):
        raw_section = str(item.get("section") or item.get("profile") or item.get("spec") or "").strip()
        qty = float(item.get("qty") if item.get("qty") is not None else item.get("count", 1) or 1)
        length_m = float(item.get("length_m") if item.get("length_m") is not None else item.get("length", 0.0) or 0.0)
        area_m2 = item.get("area_m2")
        label = str(item.get("name") or item.get("mark") or item.get("label") or f"M-{idx + 1}")

        info = lookup_section(raw_section)
        kg_per_m = item.get("kg_per_m")
        paint_per_m = item.get("paint_m2_per_m")

        if info is None and kg_per_m is None:
            unresolved.append({"index": idx, "label": label, "section": raw_section, "reason": "unknown_section"})
            continue

        family = info["family"] if info else "CUSTOM"
        norm_section = info["section"] if info else raw_section
        source = info["source"] if info else "override"

        if family == "PLATE" and area_m2 is not None:
            a = float(area_m2)
            kg_m2 = float(info["kg_per_m2"]) if info else float(kg_per_m or 0.0)
            net_kg = kg_m2 * a * qty
            paint_m2 = 2.0 * a * qty
            unit_kg_m = kg_m2
            unit_paint_m = 2.0
        else:
            unit_kg_m = float(kg_per_m) if kg_per_m is not None else float(info["kg_per_m"])
            unit_paint_m = float(paint_per_m) if paint_per_m is not None else float(info["paint_m2_per_m"])
            net_kg = unit_kg_m * length_m * qty
            paint_m2 = unit_paint_m * length_m * qty

        plate_kg = net_kg * conn_factor
        waste_kg = (net_kg + plate_kg) * waste_factor
        total_kg = net_kg + plate_kg + waste_kg

        tot_net += net_kg
        tot_plate += plate_kg
        tot_waste += waste_kg
        tot_paint += paint_m2

        rows.append({
            "label": label,
            "section": norm_section,
            "raw_section": raw_section,
            "family": family,
            "source": source,
            "qty": qty,
            "length_m": _round(length_m, 3),
            "kg_per_m": _round(unit_kg_m, 3),
            "paint_m2_per_m": _round(unit_paint_m, 4),
            "net_kg": _round(net_kg, 2),
            "plate_kg": _round(plate_kg, 2),
            "plate_is_allowance": True,
            "waste_kg": _round(waste_kg, 2),
            "total_kg": _round(total_kg, 2),
            "paint_area_m2": _round(paint_m2, 2),
            "paint_type": DEFAULT_PAINT_TYPE,
        })

    tot_all = tot_net + tot_plate + tot_waste
    return {
        "members": rows,
        "unresolved": unresolved,
        "totals": {
            "member_count": len(rows),
            "unresolved_count": len(unresolved),
            "net_kg": _round(tot_net, 2),
            "plate_kg": _round(tot_plate, 2),
            "plate_is_allowance": True,
            "waste_kg": _round(tot_waste, 2),
            "total_kg": _round(tot_all, 2),
            "net_ton": _round(tot_net / 1000.0, 4),
            "total_ton": _round(tot_all / 1000.0, 4),
            "paint_area_m2": _round(tot_paint, 2),
            "paint_type": DEFAULT_PAINT_TYPE,
            "connection_plate_pct": float(connection_plate_pct),
            "waste_pct": float(waste_pct),
        },
        "assumptions": [
            f"Connection plates / bolts allowance: {connection_plate_pct:g}% of net steel weight (allowance, verify against shop drawings).",
            f"Cutting & fabrication waste allowance: {waste_pct:g}% applied to net + plate weight.",
            f"Surface coating area assumes {DEFAULT_PAINT_TYPE} primer.",
        ],
    }


# ---------------------------------------------------------------------------
# Drawing / BOQ callout extraction
# ---------------------------------------------------------------------------

_CALLOUT_PATTERNS = [
    # WF / H-Beam: WF 250x125x6x9, H-Beam 200x200x8x12
    re.compile(rf"\b((?:WF|H[- ]?BEAM|HB)[- ]?{_NUM}\s*[xX×]\s*{_NUM}\s*[xX×]\s*{_NUM}\s*[xX×]\s*{_NUM})\b", re.I),
    # CNP / C-Channel: CNP 200x75x20x3.2, C-150x50x20x2.3
    re.compile(rf"\b((?:CNP|C[- ]?CHANNEL|C)[- ]?{_NUM}\s*[xX×]\s*{_NUM}\s*[xX×]\s*{_NUM}\s*[xX×]\s*{_NUM})\b", re.I),
    # Hollow / SHS / RHS: HOLLOW 100x100x3.2, SHS 75x75x3, RHS 100x50x2.3
    re.compile(rf"\b((?:HOLLOW|SHS|RHS|HSS)[- ]?{_NUM}\s*[xX×]\s*{_NUM}\s*[xX×]\s*{_NUM})\b", re.I),
    # Angle L: L 50x50x5, L50x50x5
    re.compile(rf"\b(L[- ]?{_NUM}\s*[xX×]\s*{_NUM}\s*[xX×]\s*{_NUM})\b", re.I),
    # Plate: PLATE T=12mm, PLAT T=8mm, PL 10mm, PLATE 200x10
    re.compile(rf"\b((?:STEEL\s+)?(?:PLATE|PLAT|PL)[- ]?(?:T\s*=\s*\d+(?:\.\d+)?(?:\s*mm)?|{_NUM}\s*[xX×]\s*{_NUM}(?:\s*mm)?|{_NUM}\s*mm))\b", re.I),
    # Round bar: Ø12, Ø16, RB 12 (avoid rebar @ spacing matches via negative lookahead)
    re.compile(rf"((?:RB[- ]?|Ø|ø|Φ)\s*{_NUM})(?!\s*(?:@|-|\s*\d))", re.I),
]


def extract_steel_callouts_from_text(text: str) -> list[dict[str, Any]]:
    """Extract normalized structural steel section callouts from drawing/BOQ text."""
    raw_text = str(text or "")
    if not raw_text.strip():
        return []

    found: list[dict[str, Any]] = []
    seen_spans: list[tuple[int, int]] = []

    for pat in _CALLOUT_PATTERNS:
        for m in pat.finditer(raw_text):
            span = m.span(1)
            # Skip overlapping matches claimed by a more specific pattern
            if any(span[0] < s1 and span[1] > s0 for s0, s1 in seen_spans):
                continue
            token = m.group(1).strip()
            info = lookup_section(token)
            if info is None:
                continue
            seen_spans.append(span)
            found.append({
                "raw": token,
                "section": info["section"],
                "family": info["family"],
                "kg_per_m": info["kg_per_m"],
                "paint_m2_per_m": info["paint_m2_per_m"],
                "source": info["source"],
                "span": list(span),
            })

    found.sort(key=lambda r: r["span"][0])
    return found


# ---------------------------------------------------------------------------
# Drawing vs BOQ section spec comparison
# ---------------------------------------------------------------------------

def _normalize_spec_map(items: Any) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """Convert dict/list/str specs into (role->section_str, role->lookup_info)."""
    raw_map: dict[str, str] = {}
    info_map: dict[str, dict[str, Any]] = {}

    if isinstance(items, dict):
        for role, sec in items.items():
            key = str(role).strip().lower()
            raw_map[key] = str(sec).strip()
            info = lookup_section(raw_map[key])
            if info:
                info_map[key] = info
    elif isinstance(items, (list, tuple)):
        counts: dict[str, int] = {}
        for item in items:
            if isinstance(item, dict):
                sec = str(item.get("section") or item.get("profile") or item.get("raw") or "").strip()
                role = str(item.get("role") or item.get("mark") or item.get("name") or item.get("label") or "").strip().lower()
            else:
                sec = str(item).strip()
                role = ""
            info = lookup_section(sec)
            if not role:
                fam = (info["family"] if info else "UNKNOWN").lower()
                idx = counts.get(fam, 0) + 1
                counts[fam] = idx
                role = fam if idx == 1 else f"{fam}_{idx}"
            raw_map[role] = sec
            if info:
                info_map[role] = info
    return raw_map, info_map


def compare_section_specs(drawing_sections: Any, boq_sections: Any) -> dict[str, Any]:
    """Compare drawing steel sections against BOQ sections and flag mismatches.

    Reports exact kg/m ratio (drawing / boq), delta kg/m, and % delta.
    """
    drw_raw, drw_info = _normalize_spec_map(drawing_sections)
    boq_raw, boq_info = _normalize_spec_map(boq_sections)

    all_keys = sorted(set(drw_raw) | set(boq_raw))
    matches: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []
    only_in_drawing: list[dict[str, Any]] = []
    only_in_boq: list[dict[str, Any]] = []

    for key in all_keys:
        in_drw = key in drw_raw
        in_boq = key in boq_raw
        if in_drw and not in_boq:
            info = drw_info.get(key)
            only_in_drawing.append({
                "key": key,
                "drawing_section": info["section"] if info else drw_raw[key],
                "drawing_kg_per_m": info["kg_per_m"] if info else None,
            })
            continue
        if in_boq and not in_drw:
            info = boq_info.get(key)
            only_in_boq.append({
                "key": key,
                "boq_section": info["section"] if info else boq_raw[key],
                "boq_kg_per_m": info["kg_per_m"] if info else None,
            })
            continue

        d_info = drw_info.get(key)
        b_info = boq_info.get(key)
        d_sec = d_info["section"] if d_info else drw_raw[key]
        b_sec = b_info["section"] if b_info else boq_raw[key]
        d_kg = d_info["kg_per_m"] if d_info else None
        b_kg = b_info["kg_per_m"] if b_info else None

        if d_sec.upper() == b_sec.upper():
            matches.append({
                "key": key,
                "section": d_sec,
                "kg_per_m": d_kg,
            })
            continue

        ratio = None
        delta_kg = None
        delta_pct = None
        severity = "warning"
        if d_kg is not None and b_kg is not None and b_kg > 0:
            ratio = _round(d_kg / b_kg, 4)
            delta_kg = _round(d_kg - b_kg, 3)
            delta_pct = _round(((d_kg - b_kg) / b_kg) * 100.0, 2)
            if abs(delta_pct) >= 20.0:
                severity = "critical"
            elif abs(delta_pct) < 5.0:
                severity = "minor"

        mismatches.append({
            "key": key,
            "drawing_section": d_sec,
            "boq_section": b_sec,
            "drawing_kg_per_m": d_kg,
            "boq_kg_per_m": b_kg,
            "ratio": ratio,
            "delta_kg_per_m": delta_kg,
            "delta_pct": delta_pct,
            "severity": severity,
            "mismatch": True,
        })

    return {
        "has_mismatches": bool(mismatches),
        "matches": matches,
        "mismatches": mismatches,
        "only_in_drawing": only_in_drawing,
        "only_in_boq": only_in_boq,
    }
