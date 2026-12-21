"""The Masonry suite's card (ported from OpenTakeoff #663, masonry_takeoff, by Asish Kumar): unit masonry from the net wall face.

masonry_card (trade_suites_api.py) reads a masonry wall condition's shapes: surface runs (a wall traced along its length
at its height) or faces traced on an elevation, the openings cut out of it (deduct shapes on the wall condition, the
openings an M-OPEN condition carries, and the door / window openings a run already carries), and the inputs the
documents state: the unit face, the mortar joint, the mortar rate, the joint reinforcement, vertical bar and grouted cell
spacings, the lintel bearing. It returns net wall SF, units per SF, the unit count before and with waste, mortar,
joint reinforcement, vertical bars and grout, lintel count and lengths, and the bond beam and control joint LF as traced.
propose:true writes them as pending build-up rows (Accept lands them in the estimate).
MIRRORS frontend/src/suites/trades/masonryMath.js and tradeSuites.js masonryRows: the canvas card writes the same rows
(suite "masonry", tool "masonry_card", the same row ids), so either one updates what the other wrote.

    units per SF = 144 / (face length in x face height in)      16 x 8 -> 1.125
    mortar CF    = units / 100 x the stated CF per 100 units
    joint reinforcement LF = run length x (ceil(height in / spacing) - 1): the bed joints strictly below the wall top
    vertical bar LF        = wall face SF / (spacing / 12)
    grout CF               = wall face SF x (12 / cell spacing) x cell area in2 / 144
Bars, reinforcement and grout follow the gross face (openings not deducted): average density, a layout orders more.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from suites.trade_math import ceil, r2, r3, r4

CONDITION_DEFAULTS = {"trade": "masonry", "measure_kind": "area", "unit": "sf"}
WASTE_ALLOWANCE_PCT = 5.0
MM_PER_IN = 25.4
M_PER_FT = 0.3048
M2_PER_SF = M_PER_FT ** 2
M3_PER_CF = M_PER_FT ** 3
# the feeder tags (OpenTakeoff #663): openings, lintels, bond beams and control joints feed the wall condition's rows
FEEDER_PREFIXES = ("M-OPEN", "M-LINTEL", "M-BB", "M-CJ")

GUIDANCE = """\
# MASONRY CARD (Masonry package)

masonry_card {condition, unit} turns a masonry wall condition already drawn (surface runs at the wall height, or faces
traced on an elevation; openings as deducts on it or under M-OPEN) into net wall SF (or m² on metric projects), units per
area, the unit count before and with waste (5% suite allowance unless waste_pct), mortar (mortar_cf_per_100_units), joint
reinforcement (joint_reinf_spacing_in), vertical bars (vertical_bar_spacing_in), grout (grout_spacing_in +
grout_cell_area_in2), lintel lengths (lintel_bearing_in), and M-BB / M-CJ LF as traced. unit is the face as the plans
print it ("16x8" nominal, joint included; or metric "600x200mm" / "400x200mm" with metric=true).

Estimating rules:
- Use clear below-beam wall height (story height minus beam drop), NOT full slab-to-slab height for interior/infill walls,
  and NOT ceiling height. Parapets on roof/dak beton (~1.1 m) stay separate — never double-count concrete parapets as AAC.
- Deduct BOTH door/window openings (including CAD vector exterior glazing bands when schedules/BIM miss bays) AND
  structural column intersections (1D interval overlap per wall; never double-deduct split walls and NEVER emit lintels
  for columns).
- Practical confinement members (Indonesian / SNI masonry):
  * Kolom Praktis (KP): merge collinear split wall segments first, then place at wall corners, T-junctions, free ends,
    wide opening jambs (>= 2.0 m when unbraced), and subdivide only unbraced spans between structural columns / corners /
    T-junctions at spacing <= 3.5 m (panel <= 12 m² / H), skipping any point within 0.55 m of a structural column (K1/K2)
    so split CAD stubs never inflate KP counts. Dimensional check: `Area ÷ 12` is panel COUNT, NOT linear meters — vertical
    KP in m' MUST multiply by wall height H (`Area ÷ 12 × H`). Flag BOQs where KP (m') ≈ `Area ÷ 12` (missing height multiplier).
  * Balok Lintel (BL): `opening width + 2 × 0.20 m` bearing over non-full-height doors/windows (skip full-height openings
    and structural columns).
  * Balok Praktis / Ring Balok (BP): horizontal tie beams along masonry walls taller than 3.0 m are included by default
    (in m'), while parapet coping/ring beams are NOT assumed by default — they are auto-detected from the project's
    structural & architectural detail drawings (ON when detail drawings call out a parapet practical/ring/coping beam,
    OFF when detail drawings show an RC parapet such as M8-150 / Lisplang Beton or plain masonry parapet with no top beam).
- Exclude cantilevered concrete balcony/planter curbs, decorative facade fins, and interior catwalk/void guardrails from
  AAC masonry totals. Separate net block/mortar/plaster quantities from waste allowances.
- Nothing is figured from a missing input: it comes back as needs_you.
"""

_NUM = r"(\d+(?:\.\d+)?(?:[\s-]+\d+/\d+)?|\d+/\d+)"
_UNIT_RE = re.compile(rf"^\s*{_NUM}\s*(\"|in|mm)?\s*[x×]\s*{_NUM}\s*(\"|in|mm)?\s*$", re.I)
_LEN_RE = re.compile(rf"^\s*{_NUM}\s*(\"|in|mm)?\s*$", re.I)


def _num(text: str) -> float:
    """12, 2.5, 2-2/3, 2 2/3, 3/8 -> a number."""
    t = text.strip()
    m = re.match(r"^(\d+(?:\.\d+)?)[\s-]+(\d+)/(\d+)$", t)
    if m:
        return float(m.group(1)) + float(m.group(2)) / float(m.group(3)) if float(m.group(3)) else math.nan
    m = re.match(r"^(\d+)/(\d+)$", t)
    if m:
        return float(m.group(1)) / float(m.group(2)) if float(m.group(2)) else math.nan
    return float(t)


def parse_unit(text, metric: bool = False) -> dict | None:
    """A unit's face as the plans print it: "16x8", '8" x 16"', "7-5/8 x 2-1/4 in", "400x200mm"; a bare "400x200" is mm on
    a metric project. Inches, length >= height. None when it cannot be read, a side is 0, or the two sides name
    different units (never a guess)."""
    m = _UNIT_RE.match(str(text if text is not None else ""))
    if not m:
        return None
    ua, ub = (m.group(2) or "").lower(), (m.group(4) or "").lower()
    named = {u for u in (ua, ub) if u}
    if len({"mm" if u == "mm" else "in" for u in named}) > 1:
        return None
    mm = "mm" in named or (not named and metric)
    a, b = _num(m.group(1)), _num(m.group(3))
    if mm:
        a, b = a / MM_PER_IN, b / MM_PER_IN
    if not (a > 0 and b > 0) or math.isnan(a) or math.isnan(b):
        return None
    return {"length_in": max(a, b), "height_in": min(a, b), "mm": mm}


def parse_joint(text, metric: bool = False) -> float | None:
    """A mortar joint: 3/8, 0.375, 3/8", 10mm (a bare number is mm on a metric project). Inches; None if unreadable."""
    if isinstance(text, (int, float)):
        v = float(text)
    else:
        m = _LEN_RE.match(str(text if text is not None else ""))
        if not m:
            return None
        v = _num(m.group(1))
        unit = (m.group(2) or "").lower()
        if unit == "mm" or (not unit and metric):
            v /= MM_PER_IN
    return v if v >= 0 and not math.isnan(v) else None


def joint_reinforcement_lines(height_ft: float, spacing_in: float) -> int:
    """A line in each bed joint at the spacing strictly below the wall top: 10 ft at 16 in -> 7, 8 ft at 16 in -> 5."""
    if not (height_ft > 0 and spacing_in > 0):
        return 0
    return max(0, ceil(height_ft * 12 / spacing_in) - 1)


def opening_width(ring, view_rotation_deg: float = 0) -> float:
    """An opening's width along the view's ground line (0 = an upright elevation, 90 = one drawn on its side)."""
    if not ring:
        return 0.0
    a = math.radians(view_rotation_deg)
    d = [x * math.cos(a) + y * math.sin(a) for x, y in ring]
    return max(d) - min(d)


def opening_reaches_wall_top(opening, faces, view_rotation_deg: float = 0, tol: float = 0.1):
    """True when the opening runs up to the top of the traced face it sits in (no masonry over it: no lintel), False when
    there is masonry above it, None when no face spans it (the lintel stays counted). Rings in feet, y down."""
    if not opening:
        return None
    a = math.radians(view_rotation_deg)
    gx, gy, ux, uy = math.cos(a), math.sin(a), math.sin(a), -math.cos(a)
    along = lambda p: p[0] * gx + p[1] * gy     # noqa: E731
    up = lambda p: p[0] * ux + p[1] * uy        # noqa: E731
    lo, hi = min(map(along, opening)), max(map(along, opening))
    c = (lo + hi) / 2
    top = -math.inf
    for f in faces or []:
        for i in range(len(f)):
            p, q = f[i], f[(i + 1) % len(f)]
            d1, d2 = along(p), along(q)
            if d1 == d2 or c < min(d1, d2) or c > max(d1, d2):
                continue
            top = max(top, up(p) + (up(q) - up(p)) * ((c - d1) / (d2 - d1)))
    if top == -math.inf:
        return None
    return max(map(up, opening)) >= top - tol


def quantities(q: dict) -> dict:
    """masonryMath.js masonryQuantities, the same numbers for the same inputs.
    q: gross_sf, openings_sf, unit_length_in, unit_height_in (the face, joint included), waste_pct (None = 5% allowance),
    mortar_cf_per_100_units, runs [{length_lf, height_ft}], joint_reinf_spacing_in, vertical_bar_spacing_in,
    grout_spacing_in + grout_cell_area_in2, opening_widths_ft, full_height_openings, lintel_bearing_in."""
    length, height = q["unit_length_in"], q["unit_height_in"]
    if not (length > 0 and height > 0):
        raise ValueError("the unit face must have a positive length and height")
    gross = max(0.0, float(q.get("gross_sf") or 0))
    openings = max(0.0, min(gross, float(q.get("openings_sf") or 0)))
    net = gross - openings
    per_sf = 144 / (length * height)
    stated = q.get("waste_pct")
    waste = WASTE_ALLOWANCE_PCT if stated is None else float(stated)
    runs = q.get("runs") or []
    not_figured: list[str] = []
    out = {"gross_sf": r2(gross), "openings_sf": r2(openings), "net_sf": r2(net), "unit_length_in": r3(length),
           "unit_height_in": r3(height), "units_per_sf": r4(per_sf), "unit_count": ceil(net * per_sf),
           "waste_pct": waste, "waste_source": "suite allowance (5%): override with your standard" if stated is None else "stated",
           "unit_count_order": ceil(net * per_sf * (1 + waste / 100))}
    if q.get("mortar_cf_per_100_units") is not None:
        out["mortar_cf"] = r2(out["unit_count"] / 100 * q["mortar_cf_per_100_units"])
        out["mortar_cf_per_100_units"] = q["mortar_cf_per_100_units"]
    else:
        not_figured.append("mortar (the mortar rate per 100 units, from the spec or the product data)")
    face_sf = sum(max(0.0, r["length_lf"]) * max(0.0, r["height_ft"]) for r in runs)
    if runs:
        out["wall_length_lf"] = r2(sum(max(0.0, r["length_lf"]) for r in runs))
    if (s := q.get("joint_reinf_spacing_in")) is not None:
        if not s > 0:
            raise ValueError("the joint reinforcement spacing must be positive")
        out["joint_reinforcement_lf"] = r2(sum(max(0.0, r["length_lf"]) * joint_reinforcement_lines(r["height_ft"], s) for r in runs))
        out["joint_reinforcement_spacing_in"] = s
    else:
        not_figured.append("joint reinforcement (its vertical spacing, from the structural notes)")
    if (s := q.get("vertical_bar_spacing_in")) is not None:
        if not s > 0:
            raise ValueError("the vertical bar spacing must be positive")
        out["vertical_bar_lf"] = r2(face_sf / (s / 12))
        out["vertical_bar_spacing_in"] = s
    else:
        not_figured.append("vertical bars (their spacing, from the structural notes)")
    gs, ga = q.get("grout_spacing_in"), q.get("grout_cell_area_in2")
    if gs is not None and ga is not None:
        if not (gs > 0 and ga > 0):
            raise ValueError("grout needs a positive cell spacing and cell area")
        out["grout_cf"] = r2(face_sf * (12 / gs) * ga / 144)
        out["grout_spacing_in"] = gs
    else:
        not_figured.append("grout (the grouted cell spacing and each cell's area, from the structural notes and the unit data)")
    widths = q.get("opening_widths_ft") or []
    full = int(q.get("full_height_openings") or 0)
    if widths or full:
        if q.get("lintel_bearing_in") is not None:
            bearing = q["lintel_bearing_in"] / 12
            lens = [r2(w + 2 * bearing) for w in widths]
            out["lintels"] = {"count": len(lens), "lengths_ft": lens, "total_lf": r2(sum(lens)), "bearing_in": q["lintel_bearing_in"]}
            if full:
                out["full_height_openings"] = {"count": full, "note": "full-height: no lintel"}
        else:
            not_figured.append("lintels (the bearing each side of an opening)")
    not_figured.append("cut units at corners, jambs and the top course; reinforcement and grout at jambs, corners and bond beams")
    out["not_figured"] = not_figured
    return out


def metric(q: dict) -> dict:
    """The same quantities in metric (m2, m3, m, mm) for a metric project's reply; the rows stay in the estimate's units."""
    out = {"net_m2": r2(q["net_sf"] * M2_PER_SF), "gross_m2": r2(q["gross_sf"] * M2_PER_SF),
           "openings_m2": r2(q["openings_sf"] * M2_PER_SF), "unit_length_mm": r2(q["unit_length_in"] * MM_PER_IN),
           "unit_height_mm": r2(q["unit_height_in"] * MM_PER_IN), "units_per_m2": r2(q["units_per_sf"] / M2_PER_SF)}
    for k, mk, f in (("mortar_cf", "mortar_m3", M3_PER_CF), ("grout_cf", "grout_m3", M3_PER_CF),
                     ("joint_reinforcement_lf", "joint_reinforcement_m", M_PER_FT), ("vertical_bar_lf", "vertical_bar_m", M_PER_FT),
                     ("wall_length_lf", "wall_length_m", M_PER_FT)):
        if q.get(k) is not None:
            out[mk] = r2(q[k] * f)
    if q.get("lintels"):
        out["lintel_lengths_m"] = [r2(x * M_PER_FT) for x in q["lintels"]["lengths_ft"]]
    return out


# Standard SNI practical confinement rebar weights (kg/m, approximate allowance)
# 4D10 (4 * 0.617 kg/m = 2.468) + Ø6-150 closed stirrup (~0.222 * 0.44m / 0.15m ≈ 0.651 kg/m) ≈ 3.12 kg/m (KP 11x11)
# 4D10 (2.468) + Ø6-150 closed stirrup (~0.222 * 0.52m / 0.15m ≈ 0.770 kg/m) ≈ 3.24 kg/m (BL/BP 11x15)
_KP_REBAR_KG_PER_M = 3.12
_BL_REBAR_KG_PER_M = 3.24

_TOC_PAGE_RE = re.compile(r"\b(?:DAFTAR\s+GAMBAR|DRAWING\s+LIST|SHEET\s+INDEX)\b", re.I)
_SHEET_CODE_RE = re.compile(r"\b(?:STR|SD|AR|A|S|M|E|P)\d?-\d{2,3}\b", re.I)
_PARAPET_PAGE_RE = re.compile(r"\b(?:PARAPET|TANGGUL\s+BATA|LISPLANG\s+BETON)\b", re.I)
_DEDICATED_PARAPET_RE = re.compile(r"\b(?:DETAIL\s+PARAPET|POTONGAN\s+PARAPET|TULANGAN\s+DINDING\s+PARAPET)\b", re.I)
_FULL_SECTION_RE = re.compile(r"\b(?:TIE\s+BEAM|PILE\s*CAP|PONDASI|SLOOF|LT\.?\s*1\b.*\bLT\.?\s*2)\b", re.I | re.S)
_PARAPET_BEAM_POS_RE = re.compile(
    r"\b(?:BALOK\s+PRAKTIS|RING\s*BAL(?:O?K)|BALOK\s+RING|BALOK\s+PARAPET|BALOK\s+TOPI|"
    r"COPING\s+BEAM|PARAPET\s+(?:COPING\s+)?BEAM|BOND\s+BEAM|"
    r"(?:BP|RB)\s*[-:.]?\s*\d{2,3}\s*[x×/]\s*\d{2,3})\b",
    re.I,
)
_RC_PARAPET_RE = re.compile(
    r"\b(?:M(?:6|7|8|9|10|12)\s*[-@]\s*\d{2,3}|TULANGAN\s+DINDING\s+PARAPET|"
    r"D1[03]\s*[@-]\s*\d{2,3}|LISPLANG\s+BETON|PARAPET\s+BETON)\b",
    re.I,
)
_PLAIN_MASONRY_PARAPET_RE = re.compile(
    r"\b(?:PARAPET\s*,?\s*PAS\.?\s*BATA|TANGGUL\s+BATA|PARAPET\s+(?:AAC|BATA\s+RINGAN|HEBEL))\b",
    re.I,
)


def _snippet_around(text: str, start: int, end: int, pad: int = 60) -> str:
    lo = max(0, start - pad)
    hi = min(len(text), end + pad)
    return re.sub(r"\s+", " ", text[lo:hi]).strip()[:180]


def detect_parapet_beam_from_texts(pages: list[tuple[str, str]] | list[str]) -> dict:
    """Inspect structural & architectural drawing page texts to decide if parapets have a coping/ring/practical beam.

    Returns:
      {
        "include_parapet_beams": bool,
        "source": "detail_drawings_detected" | "detail_drawings_verified_absent" | "no_parapet_detail_default_off",
        "reason": str,
        "evidence": [{"page": str, "kind": str, "snippet": str}, ...],
      }
    """
    pos_evidence: list[dict] = []
    neg_evidence: list[dict] = []

    for idx, item in enumerate(pages or []):
        if isinstance(item, tuple) and len(item) >= 2:
            label, text = str(item[0]), str(item[1] or "")
        else:
            label, text = f"page {idx + 1}", str(item or "")
        if not text or not _PARAPET_PAGE_RE.search(text):
            continue
        # Skip drawing list / table-of-contents sheets so index rows never create false positives
        if _TOC_PAGE_RE.search(text) and len(_SHEET_CODE_RE.findall(text)) >= 4:
            continue

        is_dedicated = bool(_DEDICATED_PARAPET_RE.search(text))
        is_full_section = bool(_FULL_SECTION_RE.search(text)) and not is_dedicated

        # 1. Check for explicit positive parapet coping/practical/ring beam callouts
        matched_pos = False
        for m in _PARAPET_BEAM_POS_RE.finditer(text):
            if is_full_section:
                # On full building sections, require the beam callout to be near PARAPET
                win_lo = max(0, m.start() - 160)
                win_hi = min(len(text), m.end() + 160)
                if not _PARAPET_PAGE_RE.search(text[win_lo:win_hi]):
                    continue
            pos_evidence.append({
                "page": label,
                "kind": "positive",
                "snippet": _snippet_around(text, m.start(), m.end()),
            })
            matched_pos = True
            break

        if matched_pos:
            continue

        # 2. Check for verified-absent parapet detail (RC parapet or plain masonry parapet with no top beam)
        m_rc = _RC_PARAPET_RE.search(text)
        if m_rc:
            neg_evidence.append({
                "page": label,
                "kind": "rc_parapet",
                "snippet": _snippet_around(text, m_rc.start(), m_rc.end()),
            })
            continue

        m_plain = _PLAIN_MASONRY_PARAPET_RE.search(text)
        if m_plain:
            neg_evidence.append({
                "page": label,
                "kind": "plain_masonry_parapet",
                "snippet": _snippet_around(text, m_plain.start(), m_plain.end()),
            })

    if pos_evidence:
        return {
            "include_parapet_beams": True,
            "source": "detail_drawings_detected",
            "reason": "Parapet coping/practical/ring beam explicitly called out in detail drawings.",
            "evidence": pos_evidence[:8],
        }
    if neg_evidence:
        return {
            "include_parapet_beams": False,
            "source": "detail_drawings_verified_absent",
            "reason": "Detail drawings show RC parapet (e.g. M8-150 / Lisplang Beton) or plain masonry parapet with no top practical/ring beam.",
            "evidence": neg_evidence[:8],
        }
    return {
        "include_parapet_beams": False,
        "source": "no_parapet_detail_default_off",
        "reason": "No parapet practical/ring beam detail found in drawings; defaulted off unless explicitly specified.",
        "evidence": [],
    }


def inspect_project_parapet_details(project_dir: Path | str) -> dict:
    """Read a project's cached drawing page texts & structural rebar details to auto-detect parapet beams."""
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
            # Filename convention: "<pdf_name>.<bytes>.<mtime_ns>.json"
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

    rebar_json = pdir / "structural_rebar.json"
    if rebar_json.is_file():
        try:
            rd = json.loads(rebar_json.read_text(encoding="utf-8"))
            for mem in rd.get("members") or []:
                if not isinstance(mem, dict):
                    continue
                blob = " ".join(str(mem.get(k) or "") for k in ("code", "title", "member_type", "notes", "rebar_spec"))
                if _PARAPET_PAGE_RE.search(blob):
                    pages.append((f"structural_rebar:{mem.get('code') or mem.get('title') or 'member'}", blob))
        except Exception:
            pass

    return detect_parapet_beam_from_texts(pages)


def _merge_collinear_walls(
    walls_2d: list[dict],
    *,
    angle_tol_deg: float = 3.0,
    perp_tol_m: float = 0.25,
    merge_gap_m: float = 0.60,
) -> list[dict]:
    """Merge collinear split 2D wall segments on the same (floor_index, is_parapet) into continuous runs."""
    cos_tol = math.cos(math.radians(angle_tol_deg))
    groups: list[dict] = []

    for w in walls_2d:
        x1, y1, x2, y2 = float(w["x1_m"]), float(w["y1_m"]), float(w["x2_m"]), float(w["y2_m"])
        dx, dy = x2 - x1, y2 - y1
        seg_len = math.hypot(dx, dy)
        if seg_len <= 0.05:
            continue
        ux, uy = dx / seg_len, dy / seg_len
        # Canonical direction: ux > 0, or ux == 0 and uy > 0
        if ux < -1e-9 or (abs(ux) <= 1e-9 and uy < 0):
            ux, uy = -ux, -uy
        nx, ny = -uy, ux
        d_perp = nx * x1 + ny * y1
        fl = int(w.get("floor_index") or 0)
        is_p = bool(w.get("is_parapet"))
        h_m = float(w.get("height_m") or 0.0)

        matched = None
        for g in groups:
            if g["floor_index"] != fl or g["is_parapet"] != is_p:
                continue
            dot = abs(ux * g["ux"] + uy * g["uy"])
            if dot < cos_tol:
                continue
            # Perpendicular distance of this segment's midpoint to group's line
            mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
            gd = g["nx"] * mx + g["ny"] * my
            if abs(gd - g["d_perp"]) <= perp_tol_m:
                matched = g
                break

        if matched is None:
            matched = {
                "floor_index": fl,
                "is_parapet": is_p,
                "ux": ux,
                "uy": uy,
                "nx": nx,
                "ny": ny,
                "d_perp": d_perp,
                "items": [],
            }
            groups.append(matched)

        gux, guy = matched["ux"], matched["uy"]
        t_a = x1 * gux + y1 * guy
        t_b = x2 * gux + y2 * guy
        t0, t1 = (t_a, t_b) if t_a <= t_b else (t_b, t_a)
        flipped = t_a > t_b
        proj_ops: list[tuple[float, float]] = []
        for op in w.get("openings") or []:
            if not isinstance(op, dict) or str(op.get("kind") or "").lower() == "column":
                continue
            ow = max(0.0, float(op.get("width_m") or 0.0))
            if ow <= 0.05:
                continue
            off = float(op.get("offset_m") if op.get("offset_m") is not None else seg_len * 0.5)
            center = off + 0.5 * ow if off <= max(0.0, seg_len - ow) + 0.25 else off
            c_proj = (t1 - center) if flipped else (t0 + center)
            proj_ops.append((c_proj - 0.5 * ow, c_proj + 0.5 * ow))
        matched["items"].append((t0, t1, h_m, proj_ops))

    merged: list[dict] = []
    for g in groups:
        gux, guy = g["ux"], g["uy"]
        gnx, gny = g["nx"], g["ny"]
        d_perp = g["d_perp"]
        items = sorted(g["items"], key=lambda it: it[0])
        cur_t0, cur_t1, cur_h, cur_ops = items[0][0], items[0][1], items[0][2], list(items[0][3])
        runs_out: list[tuple[float, float, float, list[tuple[float, float]]]] = []
        for t0, t1, hm, ops in items[1:]:
            if t0 - cur_t1 <= merge_gap_m:
                cur_t1 = max(cur_t1, t1)
                cur_h = max(cur_h, hm)
                cur_ops.extend(ops)
            else:
                runs_out.append((cur_t0, cur_t1, cur_h, cur_ops))
                cur_t0, cur_t1, cur_h, cur_ops = t0, t1, hm, list(ops)
        runs_out.append((cur_t0, cur_t1, cur_h, cur_ops))

        for t0, t1, hm, ops in runs_out:
            x1 = gux * t0 + gnx * d_perp
            y1 = guy * t0 + gny * d_perp
            x2 = gux * t1 + gnx * d_perp
            y2 = guy * t1 + gny * d_perp
            merged.append({
                "floor_index": g["floor_index"],
                "is_parapet": g["is_parapet"],
                "x1_m": x1,
                "y1_m": y1,
                "x2_m": x2,
                "y2_m": y2,
                "ux": gux,
                "uy": guy,
                "t0": t0,
                "t1": t1,
                "length_m": max(0.0, t1 - t0),
                "height_m": hm,
                "openings_projected": ops,
            })
    return merged


def compute_practical_members(
    walls: list[dict],
    structural_columns: dict[int, list[tuple[float, float]]] | list[tuple[float, float]] | None = None,
    *,
    max_panel_m2: float = 12.0,
    max_spacing_m: float = 3.5,
    min_spacing_m: float = 2.0,
    col_skip_tol_m: float = 0.55,
    corner_tol_m: float = 0.45,
    wide_opening_jamb_m: float = 2.0,
    lintel_bearing_m: float = 0.20,
    practical_beam_min_height_m: float = 3.0,
    include_practical_beams: bool = True,
    include_parapet_beams: bool | None = None,
    parapet_beam_evidence: dict | None = None,
    kp_section_mm: tuple[int, int] = (110, 110),
    bl_section_mm: tuple[int, int] = (110, 150),
    merge_gap_m: float = 0.60,
) -> dict:
    """Compute geometry-based Kolom Praktis (KP), Balok Lintel (BL), and Balok Praktis / Ring Balok (BP).

    Merges collinear split 2D wall segments before placing KP anchors so split CAD wall stubs never
    inflate column counts, and subdivides only clear unbraced spans between structural columns,
    corners, and T-junctions.
    """
    if include_parapet_beams is not None:
        parapet_on = bool(include_parapet_beams)
        parapet_source = "explicit_override"
    elif isinstance(parapet_beam_evidence, dict):
        parapet_on = bool(parapet_beam_evidence.get("include_parapet_beams"))
        parapet_source = str(parapet_beam_evidence.get("source") or "detail_drawings")
    else:
        parapet_on = False
        parapet_source = "default_off"

    kp_sec_m2 = (kp_section_mm[0] / 1000.0) * (kp_section_mm[1] / 1000.0)
    bl_sec_m2 = (bl_section_mm[0] / 1000.0) * (bl_section_mm[1] / 1000.0)

    def _cols_for_floor(fl: int) -> list[tuple[float, float]]:
        if structural_columns is None:
            return []
        if isinstance(structural_columns, dict):
            return [(float(c[0]), float(c[1])) for c in (structural_columns.get(fl) or [])]
        return [(float(c[0]), float(c[1])) for c in structural_columns]

    has_2d = any(
        all(w.get(k) is not None for k in ("x1_m", "y1_m", "x2_m", "y2_m"))
        for w in (walls or [])
    )
    mode = "geometry_2d" if has_2d else "length_only_estimate"

    walls_2d_for_kp: list[dict] = []
    fallback_kp_by_fl: dict[int, list[float]] = {}
    bl_by_fl: dict[int, list[float]] = {}
    bp_tall_by_fl: dict[int, float] = {}
    bp_parapet_by_fl: dict[int, float] = {}
    net_m2_by_fl: dict[int, float] = {}
    sni_kp_m_by_fl: dict[int, float] = {}
    skipped_at_cols_by_fl: dict[int, int] = {}

    for w in walls or []:
        fl = int(w.get("floor_index") or 0)
        is_parapet = bool(w.get("is_parapet"))
        h_m = max(0.0, float(w.get("height_m") or 0.0))
        coords_ok = all(w.get(k) is not None for k in ("x1_m", "y1_m", "x2_m", "y2_m"))
        if coords_ok:
            x1, y1, x2, y2 = float(w["x1_m"]), float(w["y1_m"]), float(w["x2_m"]), float(w["y2_m"])
            len_m = float(w.get("length_m") or math.hypot(x2 - x1, y2 - y1))
        else:
            x1 = y1 = x2 = y2 = 0.0
            len_m = max(0.0, float(w.get("length_m") or 0.0))
        if len_m <= 0.05 or h_m <= 0.05:
            continue

        col_len_ded = max(0.0, float(w.get("column_deduct_len_m") or 0.0))
        openings = w.get("openings_detail") if w.get("openings_detail") is not None else (w.get("openings") or [])
        s_max = min(max_spacing_m, max(min_spacing_m, max_panel_m2 / max(h_m, 1.0)))

        # Wall net area estimate for SNI panel reference
        op_area_est = 0.0
        for op in openings:
            if not isinstance(op, dict) or str(op.get("kind") or "").lower() == "column":
                continue
            ow = max(0.0, float(op.get("width_m") or 0.0))
            oh = max(0.0, float(op.get("height_m") or 0.0))
            op_area_est += ow * oh
        w_net_m2 = float(w["net_m2"]) if w.get("net_m2") is not None else max(0.0, (len_m - col_len_ded) * h_m - op_area_est)
        net_m2_by_fl[fl] = net_m2_by_fl.get(fl, 0.0) + w_net_m2
        sni_kp_m_by_fl[fl] = sni_kp_m_by_fl.get(fl, 0.0) + (w_net_m2 / max_panel_m2) * h_m

        if coords_ok:
            walls_2d_for_kp.append({
                "floor_index": fl,
                "is_parapet": is_parapet,
                "x1_m": x1,
                "y1_m": y1,
                "x2_m": x2,
                "y2_m": y2,
                "height_m": h_m,
                "openings": openings,
            })
        else:
            n_kp = max(0, math.ceil(len_m / s_max) - 1) + 1
            fallback_kp_by_fl.setdefault(fl, []).extend([h_m] * n_kp)

        # BL lintels (non-full-height, non-column openings)
        if not is_parapet:
            for op in openings:
                if not isinstance(op, dict) or str(op.get("kind") or "").lower() == "column":
                    continue
                ow = max(0.0, float(op.get("width_m") or 0.0))
                oh = max(0.0, float(op.get("height_m") or 0.0))
                if ow <= 0.05:
                    continue
                sill = float(op.get("sill_m") if op.get("sill_m") is not None else (0.9 if str(op.get("kind") or "").lower() == "window" else 0.0))
                if oh > 0 and (sill + oh) >= (h_m - 0.05):
                    continue  # full-height opening: no lintel needed
                bl_len = min(len_m, ow + 2.0 * lintel_bearing_m)
                bl_by_fl.setdefault(fl, []).append(bl_len)

        # BP / Ring Balok (tall-wall tie beams ON by default; parapet beams auto-detected from detail drawings)
        net_run_m = max(0.0, len_m - col_len_ded)
        if is_parapet:
            if parapet_on:
                bp_parapet_by_fl[fl] = bp_parapet_by_fl.get(fl, 0.0) + net_run_m
        elif include_practical_beams and h_m > practical_beam_min_height_m:
            bp_tall_by_fl[fl] = bp_tall_by_fl.get(fl, 0.0) + net_run_m

    # Merge collinear 2D walls per (floor, is_parapet) and subdivide only unbraced spans
    raw_wall_count = len(walls_2d_for_kp) if has_2d else len(walls or [])
    merged_walls = _merge_collinear_walls(walls_2d_for_kp, merge_gap_m=merge_gap_m) if walls_2d_for_kp else []
    merged_wall_count = len(merged_walls) if has_2d else raw_wall_count

    merged_by_fl: dict[int, list[dict]] = {}
    for mw in merged_walls:
        merged_by_fl.setdefault(int(mw["floor_index"]), []).append(mw)

    candidates_by_fl: dict[int, list[tuple[float, float, float]]] = {}
    for fl, mwalls in merged_by_fl.items():
        fl_cols = _cols_for_floor(fl)
        fl_cands = candidates_by_fl.setdefault(fl, [])
        # Collect all merged wall endpoints for T-junction detection
        all_endpts = [
            (idx, mw["x1_m"], mw["y1_m"], mw["x2_m"], mw["y2_m"])
            for idx, mw in enumerate(mwalls)
        ]
        for idx, mw in enumerate(mwalls):
            L = mw["length_m"]
            h_m = mw["height_m"]
            if L <= 0.05 or h_m <= 0.05:
                continue
            x1, y1, ux, uy = mw["x1_m"], mw["y1_m"], mw["ux"], mw["uy"]
            nx, ny = -uy, ux
            s_max = min(max_spacing_m, max(min_spacing_m, max_panel_m2 / max(h_m, 1.0)))

            # 1. Structural column anchors along this continuous wall
            raw_anchors: list[tuple[float, bool]] = []  # (local_s in [0, L], is_struct)
            for cx, cy in fl_cols:
                dx, dy = cx - x1, cy - y1
                s_proj = dx * ux + dy * uy
                p_dist = abs(dx * nx + dy * ny)
                if p_dist <= col_skip_tol_m and -col_skip_tol_m <= s_proj <= L + col_skip_tol_m:
                    raw_anchors.append((max(0.0, min(L, s_proj)), True))

            # 2. Geometric anchors: endpoints + true T-junctions from other merged walls
            geom_ts: list[float] = [0.0, L]
            for oidx, ox1, oy1, ox2, oy2 in all_endpts:
                if oidx == idx:
                    continue
                for ex, ey in ((ox1, oy1), (ox2, oy2)):
                    dx, dy = ex - x1, ey - y1
                    s_proj = dx * ux + dy * uy
                    p_dist = abs(dx * nx + dy * ny)
                    if p_dist <= corner_tol_m and 0.45 < s_proj < L - 0.45:
                        geom_ts.append(s_proj)
            for gt in geom_ts:
                if any(abs(gt - st) <= col_skip_tol_m for st, is_s in raw_anchors if is_s):
                    skipped_at_cols_by_fl[fl] = skipped_at_cols_by_fl.get(fl, 0) + 1
                else:
                    raw_anchors.append((gt, False))

            # Deduplicate anchors along wall within corner_tol_m (prefer is_struct=True)
            raw_anchors.sort(key=lambda a: (a[0], not a[1]))
            anchors: list[tuple[float, bool]] = []
            for st, is_s in raw_anchors:
                if anchors and abs(st - anchors[-1][0]) <= corner_tol_m:
                    if is_s and not anchors[-1][1]:
                        anchors[-1] = (st, True)
                        skipped_at_cols_by_fl[fl] = skipped_at_cols_by_fl.get(fl, 0) + 1
                else:
                    anchors.append((st, is_s))

            # 3. Subdivide ONLY unbraced spans between consecutive anchors where span > s_max
            kp_local_ts: list[float] = [st for st, is_s in anchors if not is_s]
            all_anchor_ts = [st for st, _ in anchors]
            for a_i in range(len(anchors) - 1):
                s_a, s_b = anchors[a_i][0], anchors[a_i + 1][0]
                span = s_b - s_a
                if span > s_max + 0.05:
                    n_bays = math.ceil(span / s_max)
                    for k in range(1, n_bays):
                        s_mid = s_a + span * (k / n_bays)
                        kp_local_ts.append(s_mid)
                        all_anchor_ts.append(s_mid)

            # 4. Wide opening jamb KPs only if no anchor/column already within 1.0m
            if not mw["is_parapet"]:
                t0_wall = mw["t0"]
                for op_t0, op_t1 in mw.get("openings_projected") or []:
                    if (op_t1 - op_t0) < wide_opening_jamb_m:
                        continue
                    for jt_abs in (op_t0, op_t1):
                        jt = max(0.0, min(L, jt_abs - t0_wall))
                        if not any(abs(jt - at) <= 1.0 for at in all_anchor_ts):
                            kp_local_ts.append(jt)
                            all_anchor_ts.append(jt)

            for st in kp_local_ts:
                px, py = x1 + ux * st, y1 + uy * st
                if fl_cols and any(math.hypot(px - cx, py - cy) <= col_skip_tol_m for cx, cy in fl_cols):
                    skipped_at_cols_by_fl[fl] = skipped_at_cols_by_fl.get(fl, 0) + 1
                    continue
                fl_cands.append((px, py, h_m))

    # Deduplicate 2D KP candidates per floor (keep max height at shared junctions)
    kp_heights_by_fl: dict[int, list[float]] = {}
    for fl, pts in candidates_by_fl.items():
        clusters: list[list[float]] = []  # [x, y, max_h]
        for px, py, hm in pts:
            matched = None
            for cl in clusters:
                if math.hypot(px - cl[0], py - cl[1]) <= corner_tol_m:
                    matched = cl
                    break
            if matched is None:
                clusters.append([px, py, hm])
            else:
                if hm > matched[2]:
                    matched[2] = hm
        kp_heights_by_fl[fl] = [cl[2] for cl in clusters]
    for fl, hs in fallback_kp_by_fl.items():
        kp_heights_by_fl.setdefault(fl, []).extend(hs)

    all_floors = sorted(
        set(kp_heights_by_fl) | set(bl_by_fl) | set(bp_tall_by_fl) | set(bp_parapet_by_fl) | set(net_m2_by_fl)
    )
    by_floor: dict[int, dict] = {}
    tot_kp_count = 0
    tot_kp_m = 0.0
    tot_skipped_cols = 0
    tot_bl_count = 0
    tot_bl_m = 0.0
    tot_bp_tall = 0.0
    tot_bp_parapet = 0.0
    tot_net_m2 = 0.0
    tot_sni_kp_m = 0.0

    for fl in all_floors:
        kp_hs = kp_heights_by_fl.get(fl) or []
        bl_ls = bl_by_fl.get(fl) or []
        bpt = bp_tall_by_fl.get(fl, 0.0)
        bpp = bp_parapet_by_fl.get(fl, 0.0)
        nm2 = net_m2_by_fl.get(fl, 0.0)
        skp = sni_kp_m_by_fl.get(fl, 0.0)
        skc = skipped_at_cols_by_fl.get(fl, 0)
        by_floor[fl] = {
            "kp_count": len(kp_hs),
            "kp_m": r2(sum(kp_hs)),
            "skipped_at_structural_columns": skc,
            "bl_count": len(bl_ls),
            "bl_m": r2(sum(bl_ls)),
            "bp_tall_wall_m": r2(bpt),
            "bp_parapet_m": r2(bpp),
            "net_m2": r2(nm2),
            "sni_panel_count": r2(nm2 / max_panel_m2),
            "sni_kp_m_with_height": r2(skp),
        }
        tot_kp_count += len(kp_hs)
        tot_kp_m += sum(kp_hs)
        tot_skipped_cols += skc
        tot_bl_count += len(bl_ls)
        tot_bl_m += sum(bl_ls)
        tot_bp_tall += bpt
        tot_bp_parapet += bpp
        tot_net_m2 += nm2
        tot_sni_kp_m += skp

    tot_bp_m = tot_bp_tall + tot_bp_parapet
    return {
        "mode": mode,
        "kolom_praktis": {
            "count": tot_kp_count,
            "total_m": r2(tot_kp_m),
            "raw_wall_count": raw_wall_count,
            "merged_wall_count": merged_wall_count,
            "section_mm": list(kp_section_mm),
            "concrete_m3": r3(tot_kp_m * kp_sec_m2),
            "rebar_kg": r2(tot_kp_m * _KP_REBAR_KG_PER_M),
            "rebar_spec": "4D10 + Ø6-150 (standard estimate)",
            "rebar_is_standard_estimate": True,
            "skipped_at_structural_columns": tot_skipped_cols,
        },
        "balok_lintel": {
            "count": tot_bl_count,
            "total_m": r2(tot_bl_m),
            "bearing_m": lintel_bearing_m,
            "section_mm": list(bl_section_mm),
            "concrete_m3": r3(tot_bl_m * bl_sec_m2),
            "rebar_kg": r2(tot_bl_m * _BL_REBAR_KG_PER_M),
            "rebar_spec": "4D10 + Ø6-150 (standard estimate)",
            "rebar_is_standard_estimate": True,
        },
        "balok_praktis": {
            "included": bool(include_practical_beams or parapet_on),
            "parapet_included": bool(parapet_on),
            "parapet_source": parapet_source,
            **({"parapet_detail_evidence": parapet_beam_evidence} if isinstance(parapet_beam_evidence, dict) else {}),
            "tall_wall_m": r2(tot_bp_tall),
            "parapet_m": r2(tot_bp_parapet),
            "total_m": r2(tot_bp_m),
            "min_wall_height_m": practical_beam_min_height_m,
            "section_mm": list(bl_section_mm),
            "concrete_m3": r3(tot_bp_m * bl_sec_m2),
            "rebar_kg": r2(tot_bp_m * _BL_REBAR_KG_PER_M),
            "rebar_spec": "4D10 + Ø6-150 (standard estimate)",
            "rebar_is_standard_estimate": True,
        },
        "sni_reference": {
            "max_panel_m2": max_panel_m2,
            "net_m2": r2(tot_net_m2),
            "panel_count": r2(tot_net_m2 / max_panel_m2),
            "kp_m_with_height": r2(tot_sni_kp_m),
            "note": "Area ÷ 12 gives panel/column COUNT, NOT linear meters. Multiply by wall height H for KP (m').",
        },
        "by_floor": by_floor,
    }


def audit_boq_practical_qty(
    net_area_m2: float,
    avg_height_m: float,
    boq_kp_m: float,
    geom_kp_m: float | None = None,
    *,
    max_panel_m2: float = 12.0,
) -> dict:
    """Detect BOQ Kolom Praktis entries that mistakenly used Area ÷ 12 as m' without multiplying by height H."""
    sni_panel_count = max(0.0, float(net_area_m2)) / max_panel_m2
    sni_kp_m = sni_panel_count * max(0.0, float(avg_height_m))
    boq_val = max(0.0, float(boq_kp_m))
    missing_h = (
        avg_height_m >= 2.0
        and sni_panel_count > 0.0
        and abs(boq_val - sni_panel_count) / sni_panel_count <= 0.15
    )
    target_kp_m = float(geom_kp_m) if geom_kp_m is not None else sni_kp_m
    shortfall_m = round(target_kp_m - boq_val, 2)
    warning = ""
    if missing_h:
        warning = (
            f"BOQ Kolom Praktis ({boq_val:.2f} m') matches Area ÷ {max_panel_m2:g} "
            f"({sni_panel_count:.2f} panels) without multiplying by wall height H ({avg_height_m:.2f} m). "
            f"Dimensionally valid SNI KP = {sni_kp_m:.2f} m' (shortfall ≈ {shortfall_m:.2f} m')."
        )
    return {
        "net_area_m2": r2(net_area_m2),
        "avg_height_m": r2(avg_height_m),
        "boq_kp_m": r2(boq_val),
        "sni_panel_count": r2(sni_panel_count),
        "sni_kp_m_with_height": r2(sni_kp_m),
        "geom_kp_m": r2(geom_kp_m) if geom_kp_m is not None else None,
        "shortfall_m": shortfall_m,
        "missing_height_multiplier_suspected": missing_h,
        "warning": warning,
    }


def rows(q: dict, unit_label: str = "", metric: bool = False) -> list[dict]:
    """The rows masonry_card proposes (tradeSuites.js masonryRows): the same row ids and items."""
    face = f" {unit_label}" if unit_label else ""
    lintels = q.get("lintels") or {}
    if metric:
        net_m2 = r2(q["net_sf"] * M2_PER_SF)
        per_m2 = r2(q["units_per_sf"] / M2_PER_SF)
        out = [("units", f"Masonry units{face} (order count, waste included)", "finish", "ea", q["unit_count_order"],
                f"{net_m2:g} m2 net x {per_m2:g} per m2 = {q['unit_count']} units x (1 + {q['waste_pct']:g}% waste)")]
        if q.get("mortar_cf"):
            mortar_m3 = r2(q["mortar_cf"] * M3_PER_CF)
            out.append(("mortar", "Mortar", "material", "m3", mortar_m3,
                        f"{q['unit_count']} units / 100 x {q['mortar_cf_per_100_units']:g} CF ({mortar_m3:g} m3)"))
        if q.get("joint_reinforcement_lf"):
            jr_m = r2(q["joint_reinforcement_lf"] * M_PER_FT)
            sp_mm = r2(q["joint_reinforcement_spacing_in"] * MM_PER_IN)
            out.append(("joint_reinforcement", "Joint reinforcement", "material", "m", jr_m,
                        f"every {sp_mm:g} mm up the wall, below the top course"))
        if q.get("vertical_bar_lf"):
            vb_m = r2(q["vertical_bar_lf"] * M_PER_FT)
            sp_mm = r2(q["vertical_bar_spacing_in"] * MM_PER_IN)
            out.append(("vertical_bars", "Vertical bars", "material", "m", vb_m,
                        f"{sp_mm:g} mm on center, gross face"))
        if q.get("grout_cf"):
            grout_m3 = r2(q["grout_cf"] * M3_PER_CF)
            sp_mm = r2(q["grout_spacing_in"] * MM_PER_IN)
            out.append(("grout", "Grout", "material", "m3", grout_m3,
                        f"cells {sp_mm:g} mm on center, gross face"))
        if (lintels.get("count") or 0) > 0:
            total_m = r2(float(lintels.get("total_lf") or 0.0) * M_PER_FT)
            bearing_mm = r2(float(lintels.get("bearing_in") or 0.0) * MM_PER_IN)
            out.append(("lintels", "Lintels", "material", "m", total_m,
                        f"{lintels['count']} lintels, {bearing_mm:g} mm bearing each side"))
        kp = q.get("practical_columns") or {}
        if float(kp.get("total_m") or 0.0) > 0:
            out.append(("kolom_praktis", "Kolom praktis (practical columns)", "material", "m", r2(float(kp["total_m"])),
                        f"{kp.get('count', 0)} columns (skipped {kp.get('skipped_at_structural_columns', 0)} at structural columns)"))
        bp = q.get("practical_beams") or {}
        if float(bp.get("total_m") or 0.0) > 0:
            out.append(("balok_praktis", "Balok praktis / ring balok", "material", "m", r2(float(bp["total_m"])),
                        f"tall walls {r2(float(bp.get('tall_wall_m') or 0.0)):g} m + parapets {r2(float(bp.get('parapet_m') or 0.0)):g} m"))
    else:
        out = [("units", f"Masonry units{face} (order count, waste included)", "finish", "ea", q["unit_count_order"],
                f"{q['net_sf']:g} SF net x {q['units_per_sf']:g} per SF = {q['unit_count']} units x (1 + {q['waste_pct']:g}% waste)")]
        if q.get("mortar_cf"):
            out.append(("mortar", "Mortar", "material", "cf", q["mortar_cf"], f"{q['unit_count']} units / 100 x {q['mortar_cf_per_100_units']:g} CF"))
        if q.get("joint_reinforcement_lf"):
            out.append(("joint_reinforcement", "Joint reinforcement", "material", "lf", q["joint_reinforcement_lf"],
                        f"every {q['joint_reinforcement_spacing_in']:g} in up the wall, below the top course"))
        if q.get("vertical_bar_lf"):
            out.append(("vertical_bars", "Vertical bars", "material", "lf", q["vertical_bar_lf"], f"{q['vertical_bar_spacing_in']:g} in on center, gross face"))
        if q.get("grout_cf"):
            out.append(("grout", "Grout", "material", "cf", q["grout_cf"], f"cells {q['grout_spacing_in']:g} in on center, gross face"))
        if (lintels.get("count") or 0) > 0:
            out.append(("lintels", "Lintels", "material", "lf", float(lintels.get("total_lf") or 0.0),
                        f"{lintels['count']} lintels, {lintels.get('bearing_in', 0):g} in bearing each side"))
        kp = q.get("practical_columns") or {}
        if float(kp.get("total_m") or 0.0) > 0:
            out.append(("kolom_praktis", "Kolom praktis (practical columns)", "material", "lf", r2(float(kp["total_m"]) / M_PER_FT),
                        f"{kp.get('count', 0)} columns (skipped {kp.get('skipped_at_structural_columns', 0)} at structural columns)"))
        bp = q.get("practical_beams") or {}
        if float(bp.get("total_m") or 0.0) > 0:
            out.append(("balok_praktis", "Balok praktis / ring balok", "material", "lf", r2(float(bp["total_m"]) / M_PER_FT),
                        f"tall walls {r2(float(bp.get('tall_wall_m') or 0.0)):g} m + parapets {r2(float(bp.get('parapet_m') or 0.0)):g} m"))
    return [dict(zip(("row", "item", "role", "unit", "qty", "how"), r)) for r in out if r[4] and r[4] > 0]
