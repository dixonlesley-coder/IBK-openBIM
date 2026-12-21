"""MEP takeoff engineering calculations: duct sheet metal, vertical risers, and routed homeruns.

All estimated routing lengths (vertical risers and Manhattan homeruns) carry
``routed_estimate=True`` so downstream estimates and UI badges never confuse
estimated lengths with directly traced vector geometry.
"""
from __future__ import annotations

import math
import re
from typing import Any

M_TO_FT = 3.280839895013123
M2_TO_SF = 10.763910416709722
KG_TO_LBS = 2.2046226218487757
IN_TO_M = 0.0254
MM_TO_M = 0.001

# SMACNA galvanized sheet steel unit weights (lbs / sf) by gauge number
_GAUGE_LB_PER_SF = {
    26: 0.906,
    24: 1.156,
    22: 1.406,
    20: 1.656,
    18: 2.156,
}

# Rectangular duct callouts: 600x300, 600x300mm, 24"x12", 24in x 12in, 600×300
_RECT_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(mm|\"|''|″|in)?\s*[xX×]\s*(\d+(?:\.\d+)?)\s*(mm|\"|''|″|in)?\s*$",
    re.I,
)
# Round duct callouts: Ø300, Ø300mm, 300Ø, 12"Ø, Ø12", DIA 300, 300 DIA
_ROUND_PREFIX_RE = re.compile(
    r"^\s*(?:[ØøΦφ]|DIA(?:METER)?\.?)\s*(\d+(?:\.\d+)?)\s*(mm|\"|''|″|in)?\s*$",
    re.I,
)
_ROUND_SUFFIX_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(mm|\"|''|″|in)?\s*(?:[ØøΦφ]|DIA(?:METER)?\.?|ROUND)\s*$",
    re.I,
)


def _is_imperial_unit(unit_tok: str) -> bool:
    u = (unit_tok or "").strip().lower()
    return u in ('"', "''", "″", "in")


def _is_metric_unit(unit_tok: str) -> bool:
    return (unit_tok or "").strip().lower() == "mm"


def _resolve_is_metric(units: tuple[str, ...], dims: tuple[float, ...], metric: bool) -> bool:
    if any(_is_metric_unit(u) for u in units):
        return True
    if any(_is_imperial_unit(u) for u in units):
        return False
    if metric:
        return True
    # No explicit unit suffix: duct dimensions >= 100 are millimeters (e.g. "600x300", "Ø300")
    return max(dims) >= 100.0


def parse_duct_size(text: str, metric: bool = False) -> dict[str, Any] | None:
    """Parse a rectangular or round duct size string into normalized metric dimensions.

    Supports formats such as:
    - Rectangular: ``"600x300"``, ``"600x300mm"``, ``"24\\\"x12\\\""``
    - Round: ``"Ø300"``, ``"Ø300mm"``, ``"12\\\"Ø"``, ``"Ø12\\\""``
    """
    raw = str(text or "").strip()
    if not raw:
        return None

    m = _RECT_RE.match(raw)
    if m:
        w_val = float(m.group(1))
        h_val = float(m.group(3))
        if w_val <= 0 or h_val <= 0:
            return None
        is_mm = _resolve_is_metric((m.group(2) or "", m.group(4) or ""), (w_val, h_val), metric)
        scale = MM_TO_M if is_mm else IN_TO_M
        w_m = w_val * scale
        h_m = h_val * scale
        label = (
            f"{int(round(w_val))}x{int(round(h_val))}mm"
            if is_mm
            else f'{w_val:g}"x{h_val:g}"'
        )
        return {
            "shape": "rectangular",
            "width_m": round(w_m, 6),
            "height_m": round(h_m, 6),
            "width_mm": round(w_m * 1000.0, 2),
            "height_mm": round(h_m * 1000.0, 2),
            "unit": "mm" if is_mm else "in",
            "raw": raw,
            "label": label,
        }

    rm = _ROUND_PREFIX_RE.match(raw) or _ROUND_SUFFIX_RE.match(raw)
    if rm:
        d_val = float(rm.group(1))
        if d_val <= 0:
            return None
        is_mm = _resolve_is_metric((rm.group(2) or "",), (d_val,), metric)
        scale = MM_TO_M if is_mm else IN_TO_M
        d_m = d_val * scale
        label = f"Ø{int(round(d_val))}mm" if is_mm else f'Ø{d_val:g}"'
        return {
            "shape": "round",
            "diameter_m": round(d_m, 6),
            "diameter_mm": round(d_m * 1000.0, 2),
            "unit": "mm" if is_mm else "in",
            "raw": raw,
            "label": label,
        }

    return None


def smacna_gauge(max_dim_in: float, shape: str = "rectangular") -> tuple[int, float]:
    """Return ``(gauge, lb_per_sf)`` from SMACNA low/medium pressure galvanized duct tables."""
    d = max(0.0, float(max_dim_in))
    if shape == "round":
        if d <= 8.0:
            gauge = 26
        elif d <= 14.0:
            gauge = 24
        elif d <= 26.0:
            gauge = 22
        elif d <= 36.0:
            gauge = 20
        else:
            gauge = 18
    else:
        if d <= 12.0:
            gauge = 26
        elif d <= 30.0:
            gauge = 24
        elif d <= 54.0:
            gauge = 22
        elif d <= 84.0:
            gauge = 20
        else:
            gauge = 18
    return gauge, _GAUGE_LB_PER_SF[gauge]


def duct_sheet_metal(size: dict[str, Any] | str, length_m: float, metric: bool = False) -> dict[str, Any]:
    """Compute duct perimeter, surface area (m2 & sf), SMACNA gauge, and galvanized sheet weight (kg & lbs)."""
    parsed = parse_duct_size(size, metric=metric) if isinstance(size, str) else dict(size or {})
    if not parsed or parsed.get("shape") not in ("rectangular", "round"):
        raise ValueError(f"Unrecognized duct size: {size!r}")

    len_m = max(0.0, float(length_m or 0.0))
    shape = parsed["shape"]

    if shape == "rectangular":
        w_m = float(parsed["width_m"])
        h_m = float(parsed["height_m"])
        perimeter_m = 2.0 * (w_m + h_m)
        max_dim_in = max(w_m, h_m) / IN_TO_M
    else:
        d_m = float(parsed["diameter_m"])
        perimeter_m = math.pi * d_m
        max_dim_in = d_m / IN_TO_M

    surface_area_m2 = perimeter_m * len_m
    surface_area_sf = surface_area_m2 * M2_TO_SF
    gauge, lb_per_sf = smacna_gauge(max_dim_in, shape)
    weight_lbs = surface_area_sf * lb_per_sf
    weight_kg = weight_lbs / KG_TO_LBS

    return {
        "shape": shape,
        "length_m": round(len_m, 4),
        "length_lf": round(len_m * M_TO_FT, 4),
        "perimeter_m": round(perimeter_m, 4),
        "perimeter_ft": round(perimeter_m * M_TO_FT, 4),
        "surface_area_m2": round(surface_area_m2, 4),
        "surface_area_sf": round(surface_area_sf, 4),
        "smacna_gauge": gauge,
        "weight_lb_per_sf": lb_per_sf,
        "weight_kg": round(weight_kg, 4),
        "weight_lbs": round(weight_lbs, 4),
        "size": parsed,
    }


def _normalize_levels(levels: dict[str, Any] | list[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    if isinstance(levels, dict):
        for k, v in levels.items():
            key = str(k).strip()
            if not key:
                continue
            if isinstance(v, dict):
                elev = v.get("elevation_m", v.get("elevation", v.get("z")))
            else:
                elev = v
            if isinstance(elev, (int, float)):
                out[key] = float(elev)
    elif isinstance(levels, list):
        for idx, row in enumerate(levels):
            if not isinstance(row, dict):
                continue
            key = str(row.get("name") or row.get("id") or row.get("level") or idx).strip()
            elev = row.get("elevation_m", row.get("elevation", row.get("z")))
            if key and isinstance(elev, (int, float)):
                out[key] = float(elev)
    return out


def estimate_riser_lengths(
    stops: list[Any],
    levels: dict[str, Any] | list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute vertical riser length (``m`` and ``lf``) from floor elevations and stop levels."""
    elev_map = _normalize_levels(levels)
    elev_lower = {k.lower(): (k, v) for k, v in elev_map.items()}

    matched: list[dict[str, Any]] = []
    missing: list[str] = []
    extra_stub_m = 0.0

    for stop in stops or []:
        stub = 0.0
        if isinstance(stop, dict):
            lvl_raw = str(stop.get("level") or stop.get("floor") or stop.get("name") or "").strip()
            stub = float(stop.get("stub_m") or stop.get("offset_m") or 0.0)
        else:
            lvl_raw = str(stop or "").strip()
        if not lvl_raw:
            continue
        found = elev_lower.get(lvl_raw.lower())
        if found is None:
            missing.append(lvl_raw)
            continue
        canon_name, elev_m = found
        extra_stub_m += max(0.0, stub)
        matched.append({"level": canon_name, "elevation_m": elev_m, "stub_m": max(0.0, stub)})

    # Deduplicate by level name (keep max stub if repeated) and sort by elevation
    by_level: dict[str, dict[str, Any]] = {}
    for row in matched:
        k = row["level"]
        if k not in by_level:
            by_level[k] = dict(row)
        else:
            by_level[k]["stub_m"] = max(by_level[k]["stub_m"], row["stub_m"])
    ordered = sorted(by_level.values(), key=lambda r: r["elevation_m"])

    segments: list[dict[str, Any]] = []
    for a, b in zip(ordered, ordered[1:]):
        seg_m = max(0.0, b["elevation_m"] - a["elevation_m"])
        segments.append(
            {
                "from_level": a["level"],
                "to_level": b["level"],
                "from_m": round(a["elevation_m"], 4),
                "to_m": round(b["elevation_m"], 4),
                "length_m": round(seg_m, 4),
                "length_lf": round(seg_m * M_TO_FT, 4),
            }
        )

    if len(ordered) >= 2:
        min_e = ordered[0]["elevation_m"]
        max_e = ordered[-1]["elevation_m"]
        vertical_m = max(0.0, max_e - min_e)
    elif len(ordered) == 1:
        min_e = max_e = ordered[0]["elevation_m"]
        vertical_m = 0.0
    else:
        min_e = max_e = 0.0
        vertical_m = 0.0

    total_m = vertical_m + extra_stub_m
    return {
        "stops": ordered,
        "missing_levels": missing,
        "min_elevation_m": round(min_e, 4),
        "max_elevation_m": round(max_e, 4),
        "vertical_span_m": round(vertical_m, 4),
        "extra_stub_m": round(extra_stub_m, 4),
        "total_m": round(total_m, 4),
        "total_lf": round(total_m * M_TO_FT, 4),
        "segments": segments,
        "routed_estimate": True,
    }


def estimate_homerun_lengths(
    panel_norm: tuple[float, float] | list[float],
    circuit_norms: list[Any],
    scale_m_per_norm: float | tuple[float, float] | list[float],
    vertical_drop_m: float = 2.5,
) -> dict[str, Any]:
    """Compute Manhattan routed branch cable lengths plus vertical drops from panel to circuits.

    Every run and the summary dict explicitly set ``routed_estimate=True``.
    """
    if not panel_norm or len(panel_norm) < 2:
        raise ValueError("panel_norm must be a 2-element (x, y) coordinate")
    px, py = float(panel_norm[0]), float(panel_norm[1])

    if isinstance(scale_m_per_norm, (tuple, list)) and len(scale_m_per_norm) >= 2:
        sx, sy = float(scale_m_per_norm[0]), float(scale_m_per_norm[1])
    else:
        sx = sy = float(scale_m_per_norm)
    if sx < 0 or sy < 0:
        raise ValueError("scale_m_per_norm must be non-negative")

    drop_m = max(0.0, float(vertical_drop_m))
    runs: list[dict[str, Any]] = []
    sum_horiz = 0.0
    sum_vert = 0.0

    for idx, item in enumerate(circuit_norms or []):
        label = f"C-{idx + 1}"
        if isinstance(item, dict):
            at = item.get("at") or item.get("norm")
            label = str(item.get("circuit") or item.get("label") or label)
        else:
            at = item
        if not at or len(at) < 2:
            continue
        cx, cy = float(at[0]), float(at[1])
        horiz_m = abs(cx - px) * sx + abs(cy - py) * sy
        total_m = horiz_m + drop_m
        sum_horiz += horiz_m
        sum_vert += drop_m
        runs.append(
            {
                "circuit": label,
                "at": [cx, cy],
                "horizontal_m": round(horiz_m, 4),
                "horizontal_lf": round(horiz_m * M_TO_FT, 4),
                "vertical_drop_m": round(drop_m, 4),
                "total_m": round(total_m, 4),
                "total_lf": round(total_m * M_TO_FT, 4),
                "routed_estimate": True,
            }
        )

    sum_total = sum_horiz + sum_vert
    return {
        "panel_norm": [px, py],
        "vertical_drop_m": round(drop_m, 4),
        "routed_estimate": True,
        "estimate_basis": "manhattan_routed_plus_vertical_drop",
        "runs": runs,
        "total_horizontal_m": round(sum_horiz, 4),
        "total_vertical_m": round(sum_vert, 4),
        "total_m": round(sum_total, 4),
        "total_lf": round(sum_total * M_TO_FT, 4),
    }
