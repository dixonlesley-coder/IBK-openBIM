"""Structural Reinforced-Concrete Rebar Details engine, kg/m & kg/m² calculator, AI Vision extractor, and Canvas sync.

Supports full reinforced-concrete scope:
  - column     (basis: m)   — main longitudinal bars + 135° seismic stirrups/crossties (confine & mid zones)
  - beam       (basis: m)   — top/bottom support (tumpuan) + mid-span (lapangan) + side web bars + stirrups
  - tie_beam   (basis: m)   — ground/tie beams / sloof (side formwork by default, top/bot + stirrups)
  - footing    (basis: ea)  — isolated footings & pile caps (bottom/top X+Y mats + perimeter ties, plus kg/m² factor)
  - slab       (basis: m²)  — bottom/top X+Y bars or wiremesh (M6..M12), plus concrete m³/m² & formwork m²/m²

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
from typing import Any, Mapping

import store
from project_lock import project_write_lock

log = logging.getLogger("spline.rebar_details")

SCHEMA_VERSION = "ibk.rebar_details.v1"
STORAGE_FILENAME = "structural_rebar.json"

STEEL_CONST_KG_PER_MM2_M = math.pi * 7850.0 / 4.0 / 1_000_000.0  # 0.006165375582...

VALID_MEMBER_TYPES: tuple[str, ...] = ("column", "beam", "tie_beam", "footing", "slab")

DEFAULT_SETTINGS: dict[str, Any] = {
    "lap_d": 40.0,
    "stock_length_m": 12.0,
    "waste_pct": 5.0,
    "hook_d": 10.0,
    "cover_column_mm": 40.0,
    "cover_beam_mm": 40.0,
    "cover_tie_beam_mm": 50.0,
    "cover_footing_mm": 50.0,
    "cover_slab_mm": 25.0,
    "beam_support_ratio": 0.5,
    "column_confine_ratio": 0.3333,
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


def _num(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def normalize_settings(raw: Mapping[str, Any] | None) -> dict[str, float]:
    out = dict(DEFAULT_SETTINGS)
    if not isinstance(raw, Mapping):
        return out
    for k, default_v in DEFAULT_SETTINGS.items():
        if k in raw:
            v = _num(raw.get(k), default_v)
            if k in ("stock_length_m", "lap_d") and v <= 0:
                continue
            if k == "waste_pct" and v < 0:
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
    }
    s = aliases.get(s, s)
    if s in VALID_MEMBER_TYPES:
        return s
    hint = f"{code} {title}".upper()
    if re.search(r"\b(?:TB|SLF|SLOOF)\d*\b", hint):
        return "tie_beam"
    if re.search(r"\b(?:PC|FP|FT|F)\d+\b|PILE\s*CAP|FOOT|PONDASI", hint):
        return "footing"
    if re.search(r"\b(?:PL|S|SL)\d*\b|SLAB|PLAT|PELAT", hint):
        return "slab"
    if re.search(r"\b(?:B|GB|RB|BALOK)\d*\b|BEAM", hint):
        return "beam"
    return "column"


def parse_bar_spec(text: Any) -> list[dict[str, Any]]:
    """Parse structural rebar/stirrup notations into structured dictionaries.

    Supports:
      - Longitudinal: ``12D16``, ``4D19+2D16``, ``2x4D16``, ``6#5``, ``8T20``, ``8Ø16``
      - Stirrups / Spacing: ``Ø10-100/150``, ``P10-100``, ``D13-150``, ``D10-150 T&B``, ``#4 @ 8"``
      - Wiremesh: ``M8-150``, ``M10-150 (2 lapis)``, ``BCR-M8``
    """
    raw = str(text or "").strip()
    if not raw or raw in ("-", "—", "none", "None"):
        return []
    up = raw.upper().replace("∅", "Ø").replace("PHI", "Ø").replace("×", "x").replace("X", "x")
    up = re.sub(r"\s+", " ", up)
    is_tb = bool(re.search(r"\bT\s*[&/+]\s*B\b|\b2\s*LAPIS\b|\bDOUBLE\b|\bTOP\s*(?:AND|&)\s*BOT", up))

    # Strip non-spec tail annotations like "T&B" for parsing
    clean = re.sub(r"\b(?:T\s*[&/+]\s*B|2\s*LAPIS|DOUBLE\s*LAYER|TOP\s*&\s*BOT(?:TOM)?)\b", "", up).strip()
    out: list[dict[str, Any]] = []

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

    return out


def _add_bar_weight(
    by_dia: dict[str, dict[str, Any]],
    dia_mm: float,
    grade: str,
    net_kg: float,
    lap_hook_kg: float,
) -> None:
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
        "lap_hook_kg_per_unit": 0.0,
    })
    entry["net_kg_per_unit"] = round(entry["net_kg_per_unit"] + net_kg, 5)
    entry["lap_hook_kg_per_unit"] = round(entry["lap_hook_kg_per_unit"] + lap_hook_kg, 5)


def compute_member_metrics(member: Mapping[str, Any], settings_raw: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Deterministically compute unit & total steel/concrete/formwork factors for one structural member."""
    st = normalize_settings(settings_raw)
    mtype = normalize_member_type(member.get("type"), str(member.get("code") or ""), str(member.get("name") or ""))

    b_mm = max(0.0, _num(member.get("width_mm"), 400.0 if mtype in ("column", "beam", "tie_beam") else 1500.0))
    h_mm = max(0.0, _num(member.get("depth_mm"), 400.0 if mtype == "column" else (600.0 if mtype == "beam" else 500.0)))
    len_mm = max(0.0, _num(member.get("length_mm"), b_mm if mtype == "footing" else 0.0))
    thick_mm = max(0.0, _num(member.get("thickness_mm"), 120.0 if mtype == "slab" else h_mm))

    lap_d = st["lap_d"]
    stock_m = st["stock_length_m"]
    waste_pct = st["waste_pct"]
    hook_d = st["hook_d"]

    by_dia: dict[str, dict[str, Any]] = {}
    concrete_m3 = 0.0
    formwork_m2 = 0.0
    basis_unit = "m"
    extra: dict[str, Any] = {}

    if mtype == "column":
        basis_unit = "m"
        cov = max(0.0, _num(member.get("cover_mm"), st["cover_column_mm"]))
        bw_m, bd_m = b_mm / 1000.0, h_mm / 1000.0
        concrete_m3 = bw_m * bd_m
        formwork_m2 = 2.0 * (bw_m + bd_m)

        for spec in parse_bar_spec(member.get("main_bars") or ""):
            if spec["kind"] == "count":
                w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                net_kg = spec["count"] * 1.0 * w
                lap_frac = (lap_d * spec["dia_mm"] / 1000.0) / stock_m
                _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], net_kg, net_kg * lap_frac)

        stir_text = str(member.get("stirrups_end") or member.get("stirrups") or "").strip()
        stir_mid = str(member.get("stirrups_mid") or "").strip()
        if stir_text and stir_mid and "/" not in stir_text:
            sp_mid_pars = parse_bar_spec(stir_mid)
            sp_end_pars = parse_bar_spec(stir_text)
        else:
            sp_end_pars = parse_bar_spec(stir_text)
            sp_mid_pars = []

        if sp_end_pars:
            sp_item = sp_end_pars[0]
            s_end = max(25.0, _num(sp_item.get("end_spacing_mm"), 150.0))
            s_mid = max(25.0, _num((sp_mid_pars[0].get("spacing_mm") if sp_mid_pars else sp_item.get("mid_spacing_mm")), s_end))
            r_conf = st["column_confine_ratio"]
            bars_per_m = (r_conf * 1000.0 / s_end) + ((1.0 - r_conf) * 1000.0 / s_mid)
            core_b = max(40.0, b_mm - 2.0 * cov)
            core_h = max(40.0, h_mm - 2.0 * cov)
            legs_x = max(2, int(_num(member.get("legs_x"), 2)))
            legs_y = max(2, int(_num(member.get("legs_y"), 2)))
            extra_legs_mm = max(0, legs_x - 2) * core_h + max(0, legs_y - 2) * core_b
            crossties_count = (max(0, legs_x - 2) + max(0, legs_y - 2))
            closed_loops = 1 + crossties_count
            hook_each_mm = 2.0 * max(hook_d * sp_item["dia_mm"], 75.0)
            net_len_m = (2.0 * (core_b + core_h) + extra_legs_mm) / 1000.0
            hook_len_m = (closed_loops * hook_each_mm) / 1000.0
            w = bar_unit_weight_kg_per_m(sp_item["dia_mm"])
            _add_bar_weight(
                by_dia,
                sp_item["dia_mm"],
                sp_item["grade"],
                bars_per_m * net_len_m * w,
                bars_per_m * hook_len_m * w,
            )

    elif mtype in ("beam", "tie_beam"):
        basis_unit = "m"
        cov = max(0.0, _num(member.get("cover_mm"), st["cover_tie_beam_mm"] if mtype == "tie_beam" else st["cover_beam_mm"]))
        bw_m, bd_m = b_mm / 1000.0, h_mm / 1000.0
        concrete_m3 = bw_m * bd_m
        sides_only = bool(member.get("formwork_sides_only")) if "formwork_sides_only" in member else (mtype == "tie_beam")
        formwork_m2 = (2.0 * bd_m) if sides_only else (bw_m + 2.0 * bd_m)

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
                        _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], net_kg, net_kg * lap_frac)
        else:
            # Simple beam/sloof entry using single main_bars spec
            for spec in parse_bar_spec(member.get("main_bars") or ""):
                if spec["kind"] == "count":
                    w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                    net_kg = spec["count"] * 1.0 * w
                    lap_frac = (lap_d * spec["dia_mm"] / 1000.0) / stock_m
                    _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], net_kg, net_kg * lap_frac)

        stir_text = str(member.get("stirrups_end") or member.get("stirrups") or "").strip()
        stir_mid = str(member.get("stirrups_mid") or "").strip()
        sp_end_pars = parse_bar_spec(stir_text)
        sp_mid_pars = parse_bar_spec(stir_mid) if (stir_text and stir_mid and "/" not in stir_text) else []
        if sp_end_pars:
            sp_item = sp_end_pars[0]
            s_end = max(25.0, _num(sp_item.get("end_spacing_mm"), 150.0))
            s_mid = max(25.0, _num((sp_mid_pars[0].get("spacing_mm") if sp_mid_pars else sp_item.get("mid_spacing_mm")), s_end))
            bars_per_m = (r_sup * 1000.0 / s_end) + (r_mid * 1000.0 / s_mid)
            core_b = max(40.0, b_mm - 2.0 * cov)
            core_h = max(40.0, h_mm - 2.0 * cov)
            legs_x = max(2, int(_num(member.get("legs_x"), 2)))
            extra_legs_mm = max(0, legs_x - 2) * core_h
            closed_loops = 1 + max(0, legs_x - 2)
            hook_each_mm = 2.0 * max(hook_d * sp_item["dia_mm"], 75.0)
            net_len_m = (2.0 * (core_b + core_h) + extra_legs_mm) / 1000.0
            hook_len_m = (closed_loops * hook_each_mm) / 1000.0
            w = bar_unit_weight_kg_per_m(sp_item["dia_mm"])
            _add_bar_weight(
                by_dia,
                sp_item["dia_mm"],
                sp_item["grade"],
                bars_per_m * net_len_m * w,
                bars_per_m * hook_len_m * w,
            )

    elif mtype == "footing":
        basis_unit = "ea"
        cov = max(0.0, _num(member.get("cover_mm"), st["cover_footing_mm"]))
        b_m, l_m, h_m = b_mm / 1000.0, max(100.0, len_mm or b_mm) / 1000.0, h_mm / 1000.0
        concrete_m3 = b_m * l_m * h_m
        formwork_m2 = 2.0 * (b_m + l_m) * h_m
        eff_b_mm = max(100.0, b_mm - 2.0 * cov)
        eff_l_mm = max(100.0, (len_mm or b_mm) - 2.0 * cov)
        hook_vert_mm = max(150.0, h_mm - 2.0 * cov)

        mat_layers = (
            (member.get("bot_x") or member.get("main_bars"), eff_l_mm, eff_b_mm, True),
            (member.get("bot_y") or member.get("bot_x") or member.get("main_bars"), eff_b_mm, eff_l_mm, True),
            (member.get("top_x"), eff_l_mm, eff_b_mm, True),
            (member.get("top_y") or (member.get("top_x") if not member.get("top_y") and member.get("top_x") else ""), eff_b_mm, eff_l_mm, True),
        )
        # Avoid double-counting when bot_x already carries "T&B" if top_x isn't separately supplied
        parsed_bot_x = parse_bar_spec(member.get("bot_x") or member.get("main_bars") or "")
        bot_x_tb = bool(parsed_bot_x and parsed_bot_x[0].get("two_layers"))
        for idx_layer, (spec_str, span_along_mm, bar_len_mm, allow_hook) in enumerate(mat_layers):
            if idx_layer in (2, 3) and not spec_str:
                continue
            for spec in parse_bar_spec(spec_str or ""):
                n_layers = 2 if (idx_layer in (0, 1) and not member.get("top_x") and (bot_x_tb or spec.get("two_layers"))) else 1
                w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                if spec["kind"] == "count":
                    n_bars = spec["count"] * n_layers
                    one_len_m = bar_len_mm / 1000.0
                    one_hook_m = (2.0 * hook_vert_mm / 1000.0) if allow_hook else 0.0
                    _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], n_bars * one_len_m * w, n_bars * one_hook_m * w)
                else:
                    sp = max(50.0, _num(spec.get("spacing_mm"), 150.0))
                    n_bars = (math.ceil(span_along_mm / sp) + 1) * n_layers
                    one_len_m = bar_len_mm / 1000.0
                    one_hook_m = (2.0 * hook_vert_mm / 1000.0) if allow_hook else 0.0
                    _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], n_bars * one_len_m * w, n_bars * one_hook_m * w)

        # Optional side / perimeter ties on deep pile caps
        for spec in parse_bar_spec(member.get("stirrups_end") or member.get("stirrups") or member.get("side_bars") or ""):
            if spec["kind"] == "spaced":
                sp = max(50.0, _num(spec.get("spacing_mm"), 200.0))
                n_ties = max(1, int(math.floor(max(100.0, h_mm - 2.0 * cov) / sp)))
                w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                perim_m = 2.0 * (eff_b_mm + eff_l_mm) / 1000.0
                hook_m = (2.0 * max(hook_d * spec["dia_mm"], 75.0)) / 1000.0
                _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], n_ties * perim_m * w, n_ties * hook_m * w)

        extra["footprint_m2"] = round(b_m * l_m, 4)

    elif mtype == "slab":
        basis_unit = "m²"
        t_m = thick_mm / 1000.0
        concrete_m3 = t_m
        formwork_m2 = 1.0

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
            _add_bar_weight(by_dia, parsed_bx[0]["dia_mm"], "M", net_per_m2, net_per_m2 * 0.10)

        if not mesh_done:
            for spec_str in layer_specs:
                for spec in parse_bar_spec(spec_str or ""):
                    sp = max(50.0, _num(spec.get("spacing_mm"), 150.0))
                    w = bar_unit_weight_kg_per_m(spec["dia_mm"])
                    net_kg = (1000.0 / sp) * w
                    lap_frac = (lap_d * spec["dia_mm"] / 1000.0) / stock_m
                    _add_bar_weight(by_dia, spec["dia_mm"], spec["grade"], net_kg, net_kg * lap_frac)

    net_kg = round(sum(v["net_kg_per_unit"] for v in by_dia.values()), 4)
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

    return {
        "basis_unit": basis_unit,
        "concrete_unit_m3": round(concrete_m3, 4),
        "formwork_unit_m2": round(formwork_m2, 4),
        "net_kg_per_unit": net_kg,
        "lap_hook_kg_per_unit": lap_hook_kg,
        "waste_kg_per_unit": waste_kg,
        "rebar_unit_kg": rebar_unit_kg,
        "rebar_ratio_kg_per_m3": ratio_kg_m3,
        "bars_by_diameter": bars_breakdown,
        **extra,
    }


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

    b_mm = max(0.0, _num(raw.get("width_mm"), 400.0 if mtype in ("column", "beam", "tie_beam") else 1500.0))
    h_mm = max(0.0, _num(raw.get("depth_mm"), 400.0 if mtype == "column" else (600.0 if mtype == "beam" else 500.0)))
    len_mm = max(0.0, _num(raw.get("length_mm"), b_mm if mtype == "footing" else 0.0))
    thick_mm = max(0.0, _num(raw.get("thickness_mm"), 120.0 if mtype == "slab" else h_mm))
    height_m = max(0.1, _num(raw.get("height_m"), 3.5 if mtype == "column" else 0.0)) if mtype == "column" else 0.0

    default_grade = "K-300 / fc' 25 MPa"
    out = {
        "id": mid,
        "code": code,
        "type": mtype,
        "name": name or _default_member_name(mtype, code, b_mm, h_mm, len_mm, thick_mm),
        "concrete_grade": str(raw.get("concrete_grade") or default_grade).strip(),
        "width_mm": round(b_mm, 1),
        "depth_mm": round(h_mm, 1),
        "length_mm": round(len_mm, 1),
        "thickness_mm": round(thick_mm, 1),
        "height_m": round(height_m, 3),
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
        "manual_edit": bool(raw.get("manual_edit")),
        "notes": str(raw.get("notes") or "").strip(),
    }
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
    return f"Concrete Slab {code} (t={int(round(t))} mm)"


def format_rebar_spec_summary(m: Mapping[str, Any]) -> str:
    mtype = m.get("type")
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
            "sheet_label": boq_export._display_sheet(sid, s_info),
            "area": area,
            "room": room,
            "qty": float(qty_val or 0.0),
            "unit": unit_str,
            "role": role_str,
        })

    settings = raw["settings"]
    resolved_members: list[dict[str, Any]] = []
    covered_condition_ids: set[str] = set()
    covered_tags: set[str] = set()
    totals_by_dia: dict[str, dict[str, Any]] = {}
    total_concrete = 0.0
    total_formwork = 0.0
    total_rebar = 0.0

    for idx, mem in enumerate(raw["members"]):
        metrics = compute_member_metrics(mem, settings)
        linked_cid = mem.get("linked_condition_id") or ""
        if not linked_cid or linked_cid not in conds:
            linked_cid = cond_by_tag.get(mem["code"], "")

        canvas_shapes = shapes_by_cond.get(linked_cid, []) if linked_cid else []
        by_area: dict[str, dict[str, Any]] = {}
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
                else:
                    eff_q = q_raw
                sl = by_area.setdefault(cs["area"], {"area": cs["area"], "qty": 0.0, "sheets": set(), "rooms": set()})
                sl["qty"] += eff_q
                if cs["sheet_label"]:
                    sl["sheets"].add(cs["sheet_label"])
                if cs["room"]:
                    sl["rooms"].add(cs["room"])
            measured_qty = sum(sl["qty"] for sl in by_area.values())

        # Fallback to explicit override or AI tag counts when canvas shapes don't provide quantity
        if measured_qty <= 0:
            if mem.get("quantity_override") is not None and mem["quantity_override"] > 0:
                qty_source = "override"
                measured_qty = float(mem["quantity_override"])
                by_area = {"General / Unassigned": {"area": "General / Unassigned", "qty": measured_qty, "sheets": set(), "rooms": set()}}
                if linked_cid:
                    covered_condition_ids.add(linked_cid)
                covered_tags.add(mem["code"])
            elif mem.get("area_counts") or (mem.get("ai_count") is not None and mem["ai_count"] > 0):
                qty_source = "ai_count"
                ac_map = dict(mem.get("area_counts") or {})
                if not ac_map and mem.get("ai_count"):
                    ac_map = {"General / Unassigned": float(mem["ai_count"])}
                for area_nm, cnt_val in ac_map.items():
                    q_use = cnt_val * float(mem.get("height_m") or 3.5) if mem["type"] == "column" else float(cnt_val)
                    by_area[area_nm] = {"area": area_nm, "qty": q_use, "sheets": set(), "rooms": set()}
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

        mem_conc = round(measured_qty * metrics["concrete_unit_m3"], 3)
        mem_form = round(measured_qty * metrics["formwork_unit_m2"], 3)
        mem_rebar = round(measured_qty * metrics["rebar_unit_kg"], 2)
        total_concrete += mem_conc
        total_formwork += mem_form
        total_rebar += mem_rebar

        for bd in metrics["bars_by_diameter"]:
            dkey = bd["label"]
            agg = totals_by_dia.setdefault(dkey, {
                "label": dkey,
                "dia_mm": bd["dia_mm"],
                "grade": bd["grade"],
                "unit_weight_kg_per_m": bd["unit_weight_kg_per_m"],
                "total_kg": 0.0,
            })
            agg["total_kg"] = round(agg["total_kg"] + measured_qty * bd["total_kg_per_unit"], 2)

        resolved_members.append({
            **mem,
            "linked_condition_id": linked_cid,
            "metrics": metrics,
            "spec_summary": format_rebar_spec_summary(mem),
            "measured_qty": round(measured_qty, 4),
            "qty_source": qty_source,
            "area_breakdown": area_breakdown,
            "total_concrete_m3": mem_conc,
            "total_formwork_m2": mem_form,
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

    return {
        "schema": SCHEMA_VERSION,
        "project_id": project_id,
        "settings": settings,
        "members": resolved_members,
        "covered_condition_ids": sorted(covered_condition_ids),
        "covered_tags": sorted(covered_tags),
        "totals": {
            "member_count": len(resolved_members),
            "concrete_m3": round(total_concrete, 2),
            "formwork_m2": round(total_formwork, 2),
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
      "type": "column | beam | tie_beam | footing | slab",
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
- For beams & tie_beam: extract BOTH support (tumpuan) and mid-span (lapangan) top/bottom bars cleanly into top_support, top_mid, bot_support, bot_mid, plus stirrups_end and stirrups_mid. If only a single main bar row is given, put it in main_bars.
- For columns: put main vertical bars in main_bars (e.g. "12D16") and hoop/tie spacing in stirrups_end / stirrups_mid (and count legs_x / legs_y from internal crossties drawn in the section).
- For footings / pile caps: width_mm (B), length_mm (L), depth_mm (H), and mat bars in bot_x, bot_y, top_x, top_y.
- For slabs: thickness_mm and mesh/bars in bot_x, bot_y, top_x, top_y (e.g. "M8-150" or "Ø10-150").
- Preserve exact member codes (K1, K2, B1, TB1, PC1, S1, etc.).
- If there are NO structural concrete member rebar details on this sheet, return {"members": []}."""

_STRUCTURAL_HINT_RE = re.compile(
    r"\b(?:STRUCTUR\w*|STRUKTUR|KOLOM|BALOK|SLOOF|PONDASI|PILE\s*CAP|FOOTING|FOOTPLAT|"
    r"SLAB|PELAT|REBAR|REINFORC\w*|TULANGAN|PEMBESIAN|DETAIL\s*(?:KOLOM|BALOK|PONDASI))\b",
    re.I,
)


def _sheet_pdf_page(project_id: str, sheet_id: str) -> tuple[Path, int]:
    from canvas_export import _parse_key
    fname, p0 = _parse_key(sheet_id)
    return store.PROJECTS_DIR / project_id / "source" / Path(fname).name, p0 + 1


def extract_rebar_details(
    project_id: str,
    sheet_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Run AI Vision (+ lossless CAD grounding hints) on structural sheets and merge extracted rebar members."""
    import ai_features
    import local_plan_indexer
    import pdfdoc
    import plan_index

    summary = plan_index.summary(project_id, sheets=True) or {}
    all_sheets = [s for s in (summary.get("sheets") or []) if isinstance(s, Mapping) and not s.get("superseded_by")]

    targets: list[str] = []
    if sheet_ids:
        targets = [str(s).strip() for s in sheet_ids if str(s).strip()]
    else:
        for sh in all_sheets:
            sid = str(sh.get("sheet_id") or "")
            sno = str(sh.get("sheet_no") or "").strip().upper()
            title = str(sh.get("title") or "")
            if sno.startswith(("S", "ST")) or _STRUCTURAL_HINT_RE.search(title):
                targets.append(sid)
        if not targets:
            # Check structural schedules
            for tbl in summary.get("schedules") or []:
                if isinstance(tbl, Mapping) and tbl.get("sheet"):
                    if "structural" in str(tbl.get("kind") or "").lower() or _STRUCTURAL_HINT_RE.search(str(tbl.get("title") or "")):
                        targets.append(str(tbl["sheet"]))
        if not targets:
            targets = [str(sh.get("sheet_id") or "") for sh in all_sheets[:8] if sh.get("sheet_id")]

    targets = list(dict.fromkeys(targets))
    extracted: list[dict[str, Any]] = []
    scanned_sheets: list[str] = []

    for sid in targets:
        pdf_path, p_1based = _sheet_pdf_page(project_id, sid)
        if not pdf_path.is_file():
            continue
        with pdfdoc.open_pdf(pdf_path) as doc:
            if p_1based < 1 or p_1based > len(doc):
                continue
            pg = doc[p_1based - 1]
            long_edge = max(1.0, float(pg.rect.width), float(pg.rect.height))
            render_scale = min(2.0, max(0.8, 1800.0 / long_edge))
        png = pdfdoc.render_png(pdf_path, page=p_1based, scale=render_scale)
        cad_hints = local_plan_indexer._load_cad_grounding_hints(pdf_path, p_1based)
        ans = ai_features.vision_json(
            "rebar_detail",
            png,
            "image/png",
            _REBAR_EXTRACT_PROMPT + cad_hints,
            max_tokens=6144,
        )
        scanned_sheets.append(sid)
        rows = ans.get("members") if isinstance(ans, dict) else (ans if isinstance(ans, list) else [])
        for row in rows or []:
            if isinstance(row, Mapping) and (row.get("code") or row.get("tag")):
                nm = normalize_member({**row, "source_sheet": sid}, len(extracted))
                extracted.append(nm)

    with project_write_lock(project_id):
        cur = load_raw(project_id)
        by_code = {m["code"]: dict(m) for m in cur["members"]}
        added = 0
        updated = 0
        for item in extracted:
            code = item["code"]
            old = by_code.get(code)
            if old is None:
                by_code[code] = item
                added += 1
            elif not old.get("manual_edit"):
                # Preserve user links, overrides & AI counts across re-scans
                merged = {
                    **item,
                    "id": old["id"],
                    "linked_condition_id": old.get("linked_condition_id") or "",
                    "quantity_override": old.get("quantity_override"),
                    "ai_count": old.get("ai_count"),
                    "area_counts": old.get("area_counts") or {},
                }
                by_code[code] = merged
                updated += 1
        save_raw(project_id, cur["settings"], list(by_code.values()))

    resolved = resolve_project_rebar(project_id)
    return {
        **resolved,
        "scan": {
            "sheets_scanned": scanned_sheets,
            "extracted_count": len(extracted),
            "added": added,
            "updated": updated,
        },
    }


def auto_count_plan_tags(project_id: str, sheet_ids: list[str] | None = None) -> dict[str, Any]:
    """Count occurrences of existing rebar codes (K1, PC1, B1, ...) on structural framing/foundation plans."""
    import boq_export
    import main as _main
    import pdfdoc
    import plan_index

    with project_write_lock(project_id):
        cur = load_raw(project_id)
    members = list(cur["members"])
    if not members:
        return resolve_project_rebar(project_id)

    with project_write_lock(project_id), _main._ANN_LOCK:
        ann = _main._read_annotations(project_id)
    s_levels = ann.get("sheet_levels") if isinstance(ann.get("sheet_levels"), dict) else {}

    summary = plan_index.summary(project_id, sheets=True) or {}
    all_sheets = [s for s in (summary.get("sheets") or []) if isinstance(s, Mapping) and not s.get("superseded_by")]
    if sheet_ids:
        wanted = set(str(s) for s in sheet_ids)
        targets = [s for s in all_sheets if s.get("sheet_id") in wanted]
    else:
        targets = [
            s for s in all_sheets
            if re.search(r"\b(?:PLAN|DENAH|LAYOUT|PONDASI|FOUNDATION|FRAMING|KOLOM|BALOK|SLAB)\b", str(s.get("title") or ""), re.I)
            and not re.search(r"\b(?:DETAIL|SCHEDULE|DAFTAR)\b", str(s.get("title") or ""), re.I)
        ] or all_sheets

    code_patterns = {
        m["code"]: re.compile(r"(?<![A-Za-z0-9])" + re.escape(m["code"]) + r"(?![A-Za-z0-9])", re.I)
        for m in members
    }
    counts_by_code: dict[str, dict[str, float]] = {m["code"]: {} for m in members}

    for sh in targets:
        sid = str(sh.get("sheet_id") or "")
        stitle = str(sh.get("title") or "")
        area_name = (
            boq_export.normalize_area_name(str(s_levels.get(sid) or ""))
            or boq_export.extract_floor_from_title(stitle)
            or "General / Unassigned"
        )
        pdf_path, p_1based = _sheet_pdf_page(project_id, sid)
        if not pdf_path.is_file():
            continue
        words = []
        try:
            words = pdfdoc.page_words(pdf_path, page=p_1based) or []
        except Exception:  # noqa: BLE001
            words = []
        joined = " ".join(str(w[4]) for w in words if len(w) >= 5 and str(w[4]).strip())
        if joined:
            for code, rx in code_patterns.items():
                hits = len(rx.findall(joined))
                if hits > 0:
                    counts_by_code[code][area_name] = counts_by_code[code].get(area_name, 0.0) + float(hits)

    for m in members:
        cmap = counts_by_code.get(m["code"]) or {}
        if cmap:
            m["area_counts"] = {k: round(v, 2) for k, v in cmap.items()}
            m["ai_count"] = round(sum(cmap.values()), 2)

    with project_write_lock(project_id):
        save_raw(project_id, cur["settings"], members)
    return resolve_project_rebar(project_id)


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
            elif mtype in ("beam", "tie_beam"):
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
