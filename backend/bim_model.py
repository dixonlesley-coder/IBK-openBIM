"""Unified Editable 3D BIM Model Store (`ibk.bim_model.v1`).

Persists project-wide 3D Architectural & Structural BIM elements alongside
building levels, structural grid axes, and multi-sheet alignments in
``PROJECTS_DIR/<project_id>/bim_model.json``.

Coordinate contract (world SI meters, matching ``mesh_cache.py``, ``clash.py``,
``scene3dMep.js``, and ``scene3dBim.js``):
  - ``+x_m``: east (right on 2D plan sheet)
  - ``+y_m``: south (down on 2D plan sheet -> Three.js ``+Z``)
  - ``+z_m``: vertical UP (``±0.00`` = ``ground_index`` floor elevation -> Three.js ``+Y``)

Vertical placement convention across all 6 element kinds:
  ``z_bottom = floor_elevation_m + z_offset_m``, extruding UPWARD by the
  element's vertical thickness (``height_m`` for wall/column, ``depth_m`` for
  beam/tie_beam/footing, ``thickness_m`` for slab).
"""
from __future__ import annotations

import copy
import json
import logging
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import store
from collab.workspace import atomic_write
from project_lock import project_write_lock

log = logging.getLogger("spline.bim_model")

SCHEMA_VERSION = "ibk.bim_model.v1"
BIM_FILENAME = "bim_model.json"
OBSTACLE_SOURCE_BIM = "bim_model"
OBSTACLE_ID_PREFIX = "bim_obs_"

VALID_KINDS: tuple[str, ...] = ("wall", "slab", "roof", "landscape", "stair", "column", "beam", "tie_beam", "footing", "covering")
VALID_DISCIPLINES: tuple[str, ...] = ("architectural", "structural")

_KIND_TO_IFC_CLASS: dict[str, str] = {
    "wall": "IfcWall",
    "slab": "IfcSlab",
    "roof": "IfcRoof",
    "landscape": "IfcGeographicElement",
    "stair": "IfcStairFlight",
    "column": "IfcColumn",
    "beam": "IfcBeam",
    "tie_beam": "IfcBeam",
    "footing": "IfcFooting",
}

_ALIGNMENT_TOP_KEYS: tuple[str, ...] = (
    "levels",
    "ground_index",
    "manual_locked",
    "grids",
    "sheet_alignments",
)


class BimConflictError(ValueError):
    """Raised when an optimistic-concurrency write supplies a stale ``expected_rev``."""

    def __init__(self, current_rev: int, expected_rev: int) -> None:
        self.current_rev = int(current_rev)
        self.expected_rev = int(expected_rev)
        super().__init__(f"bim_model_conflict: expected rev {expected_rev}, current rev {current_rev}")


# ── Numeric & ID helpers ────────────────────────────────────────────────────


def _num(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _pos(val: Any, default: float, *, minimum: float = 0.01) -> float:
    v = _num(val, default)
    return round(max(minimum, v), 4)


def _r4(val: Any, default: float = 0.0) -> float:
    return round(_num(val, default), 4)


def _safe_id(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw or "")).strip("_")
    return cleaned or f"el_{uuid.uuid4().hex[:8]}"


def _bim_path(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / BIM_FILENAME


def _obstacles_path(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / "ifc" / "obstacles.json"


# ── Normalization ───────────────────────────────────────────────────────────


def _default_levels_from_mep(project_id: str) -> tuple[list[dict[str, Any]], int]:
    """Seed initial storey list from ``mep_model.json`` when ``bim_model.json`` does not exist yet."""
    mep_path = store.PROJECTS_DIR / project_id / "mep_model.json"
    if mep_path.is_file():
        try:
            raw = json.loads(mep_path.read_text(encoding="utf-8"))
            mechx = raw.get("mechx") if isinstance(raw, Mapping) else None
            proj = (mechx or {}).get("project") if isinstance(mechx, Mapping) else None
            floors = (proj or {}).get("floors") if isinstance(proj, Mapping) else None
            if isinstance(floors, list) and floors:
                g_idx = int(_num((proj or {}).get("ground_index"), 0))
                g_idx = max(0, min(g_idx, len(floors) - 1))
                heights = [max(0.5, _num(f.get("height_m"), 3.5)) for f in floors if isinstance(f, Mapping)]
                if len(heights) == len(floors):
                    out: list[dict[str, Any]] = []
                    for i, fl in enumerate(floors):
                        elev = 0.0
                        if i > g_idx:
                            elev = sum(heights[g_idx:i])
                        elif i < g_idx:
                            elev = -sum(heights[i:g_idx])
                        h = heights[i]
                        out.append({
                            "index": i,
                            "name": str(fl.get("name") or f"Level {i + 1}"),
                            "elevation_m": round(elev, 4),
                            "height_m": round(h, 4),
                            "ceiling_height_m": round(max(1.8, h - 0.6), 4),
                            "source": "mep_model",
                            "manual_edit": False,
                        })
                    return out, g_idx
        except (OSError, ValueError, TypeError):
            pass
    return [
        {
            "index": 0,
            "name": "Lantai 1",
            "elevation_m": 0.0,
            "height_m": 3.5,
            "ceiling_height_m": 2.9,
            "source": "default",
            "manual_edit": False,
        }
    ], 0


def default_bim(project_id: str) -> dict[str, Any]:
    levels, ground_index = _default_levels_from_mep(project_id)
    return {
        "schema": SCHEMA_VERSION,
        "project_id": project_id,
        "rev": 0,
        "levels": levels,
        "ground_index": ground_index,
        "manual_locked": False,
        "grids": [],
        "sheet_alignments": {},
        "elements": [],
        "updated_at": "",
    }


def normalize_level(raw: Mapping[str, Any], index: int) -> dict[str, Any]:
    height_m = _pos(raw.get("height_m"), 3.5, minimum=0.3)
    ceil_raw = raw.get("ceiling_height_m")
    ceil_m = _pos(ceil_raw, max(1.8, height_m - 0.6), minimum=0.5) if ceil_raw is not None else round(max(1.8, height_m - 0.6), 4)
    return {
        "index": int(_num(raw.get("index"), index)),
        "name": str(raw.get("name") or f"Level {index + 1}").strip(),
        "elevation_m": _r4(raw.get("elevation_m"), 0.0),
        "height_m": height_m,
        "ceiling_height_m": ceil_m,
        "source": str(raw.get("source") or "default").strip(),
        "manual_edit": bool(raw.get("manual_edit", False)),
    }


def normalize_grid(raw: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    axis = str(raw.get("axis") or "x").strip().lower()
    if axis not in ("x", "y"):
        axis = "x" if axis in ("v", "col", "column", "u") else "y"
    label = str(raw.get("label") or f"G{index + 1}").strip()
    gid = str(raw.get("id") or f"grid_{axis}_{_safe_id(label)}").strip()
    min_m = _r4(raw.get("min_m"), 0.0)
    max_m = _r4(raw.get("max_m"), 10.0)
    if max_m < min_m:
        min_m, max_m = max_m, min_m
    return {
        "id": gid,
        "label": label,
        "axis": axis,
        "coord_m": _r4(raw.get("coord_m"), 0.0),
        "min_m": min_m,
        "max_m": max_m,
    }


def normalize_opening(raw: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    kind = str(raw.get("kind") or "door").strip().lower()
    if kind not in ("door", "window"):
        kind = "window" if "win" in kind or "jend" in kind else "door"
    default_w = 0.9 if kind == "door" else 1.2
    default_h = 2.1 if kind == "door" else 1.2
    default_sill = 0.0 if kind == "door" else 0.9
    oid = str(raw.get("id") or f"op_{kind}_{index + 1}").strip()
    return {
        "id": oid,
        "kind": kind,
        "offset_m": max(0.0, _r4(raw.get("offset_m"), 0.0)),
        "width_m": _pos(raw.get("width_m"), default_w, minimum=0.15),
        "height_m": _pos(raw.get("height_m"), default_h, minimum=0.2),
        "sill_m": max(0.0, _r4(raw.get("sill_m"), default_sill)),
        "tag": str(raw.get("tag") or "").strip(),
    }


def _normalize_xy_poly(poly_raw: Any) -> list[list[float]]:
    poly: list[list[float]] = []
    if not isinstance(poly_raw, Sequence) or isinstance(poly_raw, (str, bytes)):
        return poly
    for pt in poly_raw:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            poly.append([_r4(pt[0]), _r4(pt[1])])
        elif isinstance(pt, Mapping) and ("x" in pt or "x_m" in pt) and ("y" in pt or "y_m" in pt):
            poly.append([_r4(pt.get("x_m", pt.get("x"))), _r4(pt.get("y_m", pt.get("y")))])
    return poly


def _normalize_xyz_poly(poly_raw: Any) -> list[list[float]]:
    """Normalize a sequence of 3D `[x_m, y_m, z_offset_m]` points for sloped surfaces/polylines."""
    poly: list[list[float]] = []
    if not isinstance(poly_raw, Sequence) or isinstance(poly_raw, (str, bytes)):
        return poly
    for pt in poly_raw:
        if isinstance(pt, (list, tuple)) and len(pt) >= 3:
            poly.append([_r4(pt[0]), _r4(pt[1]), _r4(pt[2])])
        elif isinstance(pt, Mapping) and ("x" in pt or "x_m" in pt) and ("y" in pt or "y_m" in pt):
            z_val = pt.get("z_m", pt.get("z_offset_m", pt.get("z", 0.0)))
            poly.append([_r4(pt.get("x_m", pt.get("x"))), _r4(pt.get("y_m", pt.get("y"))), _r4(z_val)])
    return poly


def _normalize_polyline(line_raw: Any) -> list[list[float]]:
    """Normalize a 2D `[x, y]` or 3D `[x, y, z_offset_m]` polyline for curbs, drainage, and markings."""
    pts: list[list[float]] = []
    if not isinstance(line_raw, Sequence) or isinstance(line_raw, (str, bytes)):
        return pts
    for pt in line_raw:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            if len(pt) >= 3 and pt[2] is not None:
                pts.append([_r4(pt[0]), _r4(pt[1]), _r4(pt[2])])
            else:
                pts.append([_r4(pt[0]), _r4(pt[1])])
        elif isinstance(pt, Mapping) and ("x" in pt or "x_m" in pt) and ("y" in pt or "y_m" in pt):
            if any(k in pt for k in ("z", "z_m", "z_offset_m")):
                z_val = pt.get("z_m", pt.get("z_offset_m", pt.get("z", 0.0)))
                pts.append([_r4(pt.get("x_m", pt.get("x"))), _r4(pt.get("y_m", pt.get("y"))), _r4(z_val)])
            else:
                pts.append([_r4(pt.get("x_m", pt.get("x"))), _r4(pt.get("y_m", pt.get("y")))])
    return pts


def _normalize_vec(raw_vec: Any) -> list[float] | None:
    if isinstance(raw_vec, (list, tuple)) and len(raw_vec) >= 2:
        out = [_r4(raw_vec[0]), _r4(raw_vec[1])]
        if len(raw_vec) >= 3 and raw_vec[2] is not None:
            out.append(_r4(raw_vec[2]))
        return out
    return None


def _preserve_finish_meta(out: dict[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    for key in ("room", "room_id", "adjacent_rooms", "finishes", "room_finishes", "finish_metadata"):
        if key in raw and raw[key] is not None:
            out[key] = copy.deepcopy(raw[key])
    if raw.get("site_structure") is not None:
        out["site_structure"] = bool(raw.get("site_structure"))
    bldg = str(raw.get("building") or "").strip().lower()
    if bldg:
        out["building"] = bldg
    return out


def _normalize_holes_m(raw_holes: Any) -> list[list[list[float]]]:
    if not isinstance(raw_holes, Sequence) or isinstance(raw_holes, (str, bytes)):
        return []
    holes: list[list[list[float]]] = []
    for h in raw_holes:
        hp = _normalize_xy_poly(h)
        if len(hp) >= 3:
            holes.append(hp)
    return holes


def _normalize_stair_flight(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "x1_m": _r4(raw.get("x1_m"), 0.0),
        "y1_m": _r4(raw.get("y1_m"), 0.0),
        "z1_m": _r4(raw.get("z1_m"), 0.0),
        "x2_m": _r4(raw.get("x2_m"), 1.0),
        "y2_m": _r4(raw.get("y2_m"), 0.0),
        "z2_m": _r4(raw.get("z2_m"), 1.75),
        "width_m": _pos(raw.get("width_m"), 1.2, minimum=0.4),
        "risers": max(1, int(_num(raw.get("risers"), 10))),
        "tread_m": _pos(raw.get("tread_m"), 0.28, minimum=0.15),
        "riser_m": _pos(raw.get("riser_m"), 0.175, minimum=0.08),
    }


def _normalize_stair_landing(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    poly = _normalize_xy_poly(raw.get("polygon_m"))
    if len(poly) < 3:
        return None
    return {
        "polygon_m": poly,
        "z_m": _r4(raw.get("z_m"), 0.0),
        "thickness_m": _pos(raw.get("thickness_m"), 0.15, minimum=0.05),
    }


def normalize_element(raw: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    raw_type = str(raw.get("type") or "").strip().lower().replace("-", "_").replace(" ", "_")
    raw_kind = str(raw.get("kind") or ("covering" if raw_type == "covering" else "wall")).strip().lower().replace("-", "_").replace(" ", "_")
    kind = "covering" if (raw_type == "covering" or raw_kind == "covering") else raw_kind
    if kind not in VALID_KINDS:
        raise ValueError(f"unsupported BIM element kind: {kind!r}")

    default_disc = "architectural" if kind in ("wall", "roof", "landscape", "stair", "covering") else "structural"
    disc = str(raw.get("discipline") or default_disc).strip().lower()
    if disc not in VALID_DISCIPLINES:
        disc = default_disc

    eid = str(raw.get("id") or f"bim_{kind}_{index + 1}_{uuid.uuid4().hex[:6]}").strip()
    floor_index = int(_num(raw.get("floor_index"), 0))
    source = str(raw.get("source") or ("detail_finishes" if kind == "covering" else "manual")).strip()
    source_sheet = str(raw.get("source_sheet") or "").strip()
    manual_edit = bool(raw.get("manual_edit", False))
    reviewed = bool(raw.get("reviewed", False))

    if kind == "covering":
        z_from = _r4(raw.get("z_from_m"), _r4(raw.get("z_offset_m"), 0.0))
        z_to = _r4(raw.get("z_to_m"), z_from)
        z_off = _r4(raw.get("z_offset_m"), z_from) if raw.get("z_offset_m") is not None else z_from
        thick_mm_raw = _num(raw.get("thickness_mm"), -1.0)
        thick_m_raw = _num(raw.get("thickness_m"), -1.0)
        if thick_mm_raw >= 0:
            thick_mm = round(thick_mm_raw, 4)
            thick_m = round(thick_mm / 1000.0 if thick_mm > 0 else max(0.0, thick_m_raw), 6)
        elif thick_m_raw >= 0:
            thick_m = round(thick_m_raw, 6)
            thick_mm = round(thick_m_raw * 1000.0, 4)
        else:
            thick_mm = 0.0
            thick_m = 0.0

        mat_code = str(raw.get("material_code") or raw.get("code") or "").strip()
        mat_name = str(raw.get("material_name") or raw.get("name") or mat_code or f"Covering {index + 1}").strip()
        area_m2 = round(max(0.0, _num(raw.get("area_m2"), 0.0)), 4)
        gross_area_m2 = round(max(area_m2, _num(raw.get("gross_area_m2"), area_m2)), 4)
        out: dict[str, Any] = {
            "id": eid,
            "type": "covering",
            "kind": "covering",
            "discipline": "architectural" if disc not in VALID_DISCIPLINES else disc,
            "name": str(raw.get("name") or (f"{mat_code} {mat_name}".strip() if mat_code and mat_code != mat_name else mat_name)).strip(),
            "subtype": str(raw.get("subtype") or "").strip().lower(),
            "category": str(raw.get("category") or "").strip().lower(),
            "surface": str(raw.get("surface") or "").strip().lower(),
            "material_code": mat_code,
            "material_name": mat_name,
            "color_hex": str(raw.get("color_hex") or "").strip(),
            "room": str(raw.get("room") or "").strip(),
            "room_id": str(raw.get("room_id") or "").strip(),
            "face": str(raw.get("face") or "").strip(),
            "floor_index": floor_index,
            "z_from_m": z_from,
            "z_to_m": z_to,
            "z_offset_m": z_off,
            "thickness_mm": thick_mm,
            "thickness_m": thick_m,
            "area_m2": area_m2,
            "gross_area_m2": gross_area_m2,
            "length_m": round(max(0.0, _num(raw.get("length_m"), 0.0)), 4),
            "volume_m3": round(max(0.0, _num(raw.get("volume_m3"), 0.0)), 6),
            "waste_pct": round(
                max(
                    0.0,
                    _num(
                        raw.get("waste_pct") if raw.get("waste_pct") is not None else raw.get("material_waste_pct"),
                        0.0,
                    ),
                ),
                4,
            ),
            "source": source,
            "source_sheet": source_sheet,
            "manual_edit": manual_edit,
            "reviewed": reviewed,
        }
        poly = _normalize_xy_poly(raw.get("polygon_m"))
        if poly:
            out["polygon_m"] = poly
        raw_holes = raw.get("holes_m")
        if isinstance(raw_holes, Sequence) and not isinstance(raw_holes, (str, bytes)):
            holes = [_normalize_xy_poly(h) for h in raw_holes]
            holes = [h for h in holes if len(h) >= 3]
            if holes:
                out["holes_m"] = holes
        for vec_key in ("start_m", "end_m", "normal_m"):
            vec = _normalize_vec(raw.get(vec_key))
            if vec is not None:
                out[vec_key] = vec
        if raw.get("openings") is not None:
            cov_ops = [
                normalize_opening(op, oi)
                for oi, op in enumerate(raw.get("openings") or [])
                if isinstance(op, Mapping)
            ]
            cov_ops.sort(key=lambda o: (o["offset_m"], o["id"]))
            out["openings"] = cov_ops
        for k, v in raw.items():
            if k not in out and v is not None:
                out[str(k)] = copy.deepcopy(v)
        return out

    if kind == "wall":
        openings = [
            normalize_opening(op, oi)
            for oi, op in enumerate(raw.get("openings") or [])
            if isinstance(op, Mapping)
        ]
        openings.sort(key=lambda o: (o["offset_m"], o["id"]))
        return _preserve_finish_meta({
            "id": eid,
            "kind": "wall",
            "discipline": "architectural",
            "name": str(raw.get("name") or f"Wall {index + 1}").strip(),
            "tag": str(raw.get("tag") or "").strip(),
            "floor_index": floor_index,
            "x1_m": _r4(raw.get("x1_m"), 0.0),
            "y1_m": _r4(raw.get("y1_m"), 0.0),
            "x2_m": _r4(raw.get("x2_m"), 1.0),
            "y2_m": _r4(raw.get("y2_m"), 0.0),
            "thickness_m": _pos(raw.get("thickness_m"), 0.15, minimum=0.04),
            "height_m": _pos(raw.get("height_m"), 3.5, minimum=0.2),
            "z_offset_m": _r4(raw.get("z_offset_m"), 0.0),
            "material": str(raw.get("material") or "Masonry").strip(),
            "openings": openings,
            "source": source,
            "source_sheet": source_sheet,
            "manual_edit": manual_edit,
            "reviewed": reviewed,
        }, raw)

    if kind == "landscape":
        subtype = str(raw.get("subtype") or "lawn").strip().lower()
        poly = _normalize_xy_poly(raw.get("polygon_m"))
        poly3d = _normalize_xyz_poly(raw.get("polygon_3d_m"))
        pline = _normalize_polyline(raw.get("polyline_m"))
        out_ls: dict[str, Any] = {
            "id": eid,
            "kind": "landscape",
            "discipline": "architectural",
            "name": str(raw.get("name") or subtype.title()).strip(),
            "subtype": subtype,
            "floor_index": floor_index,
            "z_offset_m": _r4(raw.get("z_offset_m"), 0.0),
            "thickness_m": _pos(raw.get("thickness_m"), 0.12, minimum=0.01),
            "color_hex": str(raw.get("color_hex") or "").strip(),
            "material": str(raw.get("material") or subtype.title()).strip(),
            "source": source,
            "source_sheet": source_sheet,
            "manual_edit": manual_edit,
            "reviewed": reviewed,
        }
        if poly:
            out_ls["polygon_m"] = poly
        if len(poly3d) >= 3:
            out_ls["polygon_3d_m"] = poly3d
            if not poly:
                out_ls["polygon_m"] = [[p[0], p[1]] for p in poly3d]
        if len(pline) >= 2:
            out_ls["polyline_m"] = pline
        if raw.get("width_m") is not None:
            out_ls["width_m"] = _pos(raw.get("width_m"), 0.2, minimum=0.04)
        if raw.get("grated") is not None:
            out_ls["grated"] = bool(raw.get("grated"))
        if raw.get("rotation_deg") is not None:
            out_ls["rotation_deg"] = _r4(raw.get("rotation_deg"), 0.0)
        if subtype == "tree":
            out_ls["x_m"] = _r4(raw.get("x_m"), 0.0)
            out_ls["y_m"] = _r4(raw.get("y_m"), 0.0)
            out_ls["radius_m"] = _pos(raw.get("radius_m"), 1.8, minimum=0.3)
            out_ls["height_m"] = _pos(raw.get("height_m"), 5.0, minimum=0.8)
        elif subtype == "hoop":
            out_ls["x_m"] = _r4(raw.get("x_m"), 0.0)
            out_ls["y_m"] = _r4(raw.get("y_m"), 0.0)
            out_ls["height_m"] = _pos(raw.get("height_m"), 3.05, minimum=1.5)
            out_ls["rotation_deg"] = _r4(raw.get("rotation_deg"), 0.0)
        else:
            if raw.get("x_m") is not None:
                out_ls["x_m"] = _r4(raw.get("x_m"), 0.0)
                out_ls["y_m"] = _r4(raw.get("y_m"), 0.0)
                if raw.get("radius_m") is not None:
                    out_ls["radius_m"] = _pos(raw.get("radius_m"), 1.8, minimum=0.3)
            if raw.get("height_m") is not None:
                out_ls["height_m"] = _pos(raw.get("height_m"), 0.15, minimum=0.01)
        return _preserve_finish_meta(out_ls, raw)

    if kind == "stair":
        risers = max(1, int(_num(raw.get("risers"), 20)))
        rise_m = _pos(raw.get("rise_m"), 3.5, minimum=0.3)
        tread_m = _pos(raw.get("tread_m"), 0.28, minimum=0.15)
        riser_m = _pos(raw.get("riser_m"), round(rise_m / risers, 4), minimum=0.08)
        run_m = _pos(raw.get("run_m"), round(tread_m * max(1, risers - 1), 4), minimum=0.5)
        width_m = _pos(raw.get("width_m"), 1.2, minimum=0.4)
        flights = [
            _normalize_stair_flight(fl)
            for fl in (raw.get("flights") or [])
            if isinstance(fl, Mapping)
        ]
        landings = [
            nl for ln in (raw.get("landings") or [])
            if isinstance(ln, Mapping) and (nl := _normalize_stair_landing(ln)) is not None
        ]
        out_st: dict[str, Any] = {
            "id": eid,
            "kind": "stair",
            "discipline": disc,
            "name": str(raw.get("name") or f"Stair {index + 1}").strip(),
            "tag": str(raw.get("tag") or "ST").strip(),
            "floor_index": floor_index,
            "x_m": _r4(raw.get("x_m"), 0.0),
            "y_m": _r4(raw.get("y_m"), 0.0),
            "z_offset_m": _r4(raw.get("z_offset_m"), 0.0),
            "rotation_deg": _r4(raw.get("rotation_deg"), 0.0),
            "width_m": width_m,
            "run_m": run_m,
            "rise_m": rise_m,
            "risers": risers,
            "tread_m": tread_m,
            "riser_m": riser_m,
            "waist_thickness_m": _pos(raw.get("waist_thickness_m"), 0.15, minimum=0.05),
            "landing_depth_m": _pos(raw.get("landing_depth_m"), width_m, minimum=0.5),
            "material": str(raw.get("material") or "Reinforced Concrete").strip(),
            "source": source,
            "source_sheet": source_sheet,
            "manual_edit": manual_edit,
            "reviewed": reviewed,
        }
        if flights:
            out_st["flights"] = flights
        if landings:
            out_st["landings"] = landings
        return _preserve_finish_meta(out_st, raw)

    if kind == "roof":
        poly = _normalize_xy_poly(raw.get("polygon_m"))
        poly3d = _normalize_xyz_poly(raw.get("polygon_3d_m"))
        if len(poly3d) >= 3 and not poly:
            poly = [[p[0], p[1]] for p in poly3d]
        thickness_m = _pos(raw.get("thickness_m"), 0.15, minimum=0.03)
        z_off = _r4(raw.get("z_offset_m"), 0.0)
        slope_deg = round(max(0.0, min(60.0, _num(raw.get("slope_deg"), 0.0))), 2)
        raw_style = str(raw.get("roof_style") or ("flat" if slope_deg <= 0.5 else "hip")).strip().lower()
        roof_style = raw_style if raw_style in ("flat", "gable", "hip", "shed") else ("flat" if slope_deg <= 0.5 else "hip")
        raw_axis = str(raw.get("ridge_axis") or "auto").strip().lower()
        ridge_axis = raw_axis if raw_axis in ("auto", "x", "y") else "auto"
        code = str(raw.get("code") or raw.get("tag") or "").strip().upper()
        out_rf: dict[str, Any] = {
            "id": eid,
            "kind": "roof",
            "discipline": disc,
            "name": str(raw.get("name") or (f"Roof {code}" if code else f"Roof {index + 1}")).strip(),
            "tag": str(raw.get("tag") or code or "RF").strip(),
            "code": code,
            "floor_index": floor_index,
            "polygon_m": poly,
            "thickness_m": thickness_m,
            "z_offset_m": z_off,
            "slope_deg": slope_deg,
            "roof_style": roof_style,
            "ridge_axis": ridge_axis,
            "material": str(raw.get("material") or "Metal Roof").strip(),
            "source": source,
            "source_sheet": source_sheet,
            "manual_edit": manual_edit,
            "reviewed": reviewed,
        }
        if len(poly3d) >= 3:
            out_rf["polygon_3d_m"] = poly3d
        return _preserve_finish_meta(out_rf, raw)

    if kind == "slab":
        poly = _normalize_xy_poly(raw.get("polygon_m"))
        holes = _normalize_holes_m(raw.get("holes_m"))
        thickness_m = _pos(raw.get("thickness_m"), 0.12 if disc == "structural" else 0.15, minimum=0.03)
        z_off = _r4(raw.get("z_offset_m"), -thickness_m) if raw.get("z_offset_m") is not None else round(-thickness_m, 4)
        code = str(raw.get("code") or raw.get("rebar_code") or "").strip().upper()
        out_slab: dict[str, Any] = {
            "id": eid,
            "kind": "slab",
            "discipline": disc,
            "name": str(raw.get("name") or (f"Slab {code}" if code else f"Slab {index + 1}")).strip(),
            "code": code,
            "floor_index": floor_index,
            "polygon_m": poly,
            "thickness_m": thickness_m,
            "z_offset_m": z_off,
            "concrete_grade": str(raw.get("concrete_grade") or ("K-300 / fc' 25 MPa" if disc == "structural" else "")).strip(),
            "rebar_code": str(raw.get("rebar_code") or code).strip().upper(),
            "source": source,
            "source_sheet": source_sheet,
            "manual_edit": manual_edit,
            "reviewed": reviewed,
        }
        if holes:
            out_slab["holes_m"] = holes
        for area_k in ("gross_area_m2", "void_area_m2", "net_area_m2"):
            if raw.get(area_k) is not None:
                out_slab[area_k] = round(max(0.0, _num(raw.get(area_k), 0.0)), 4)
        return _preserve_finish_meta(out_slab, raw)

    if kind == "column":
        code = str(raw.get("code") or raw.get("rebar_code") or "").strip().upper()
        return _preserve_finish_meta({
            "id": eid,
            "kind": "column",
            "discipline": "structural",
            "name": str(raw.get("name") or (f"Column {code}" if code else f"Column {index + 1}")).strip(),
            "code": code,
            "floor_index": floor_index,
            "x_m": _r4(raw.get("x_m"), 0.0),
            "y_m": _r4(raw.get("y_m"), 0.0),
            "width_m": _pos(raw.get("width_m"), 0.4, minimum=0.08),
            "depth_m": _pos(raw.get("depth_m"), 0.4, minimum=0.08),
            "height_m": _pos(raw.get("height_m"), 3.5, minimum=0.2),
            "z_offset_m": _r4(raw.get("z_offset_m"), 0.0),
            "rotation_deg": _r4(raw.get("rotation_deg"), 0.0),
            "concrete_grade": str(raw.get("concrete_grade") or "K-300 / fc' 25 MPa").strip(),
            "rebar_code": str(raw.get("rebar_code") or code).strip().upper(),
            "source": source,
            "source_sheet": source_sheet,
            "manual_edit": manual_edit,
            "reviewed": reviewed,
        }, raw)

    if kind in ("beam", "tie_beam"):
        code = str(raw.get("code") or raw.get("rebar_code") or "").strip().upper()
        width_m = _pos(raw.get("width_m"), 0.3 if kind == "beam" else 0.25, minimum=0.08)
        depth_m = _pos(raw.get("depth_m"), 0.5 if kind == "beam" else 0.4, minimum=0.08)
        default_z = round(3.5 - depth_m, 4) if kind == "beam" else round(-depth_m, 4)
        z_off = _r4(raw.get("z_offset_m"), default_z) if raw.get("z_offset_m") is not None else default_z
        label_prefix = "Beam" if kind == "beam" else "Tie Beam"
        return _preserve_finish_meta({
            "id": eid,
            "kind": kind,
            "discipline": "structural",
            "name": str(raw.get("name") or (f"{label_prefix} {code}" if code else f"{label_prefix} {index + 1}")).strip(),
            "code": code,
            "floor_index": floor_index,
            "x1_m": _r4(raw.get("x1_m"), 0.0),
            "y1_m": _r4(raw.get("y1_m"), 0.0),
            "x2_m": _r4(raw.get("x2_m"), 1.0),
            "y2_m": _r4(raw.get("y2_m"), 0.0),
            "width_m": width_m,
            "depth_m": depth_m,
            "z_offset_m": z_off,
            "concrete_grade": str(raw.get("concrete_grade") or "K-300 / fc' 25 MPa").strip(),
            "rebar_code": str(raw.get("rebar_code") or code).strip().upper(),
            "source": source,
            "source_sheet": source_sheet,
            "manual_edit": manual_edit,
            "reviewed": reviewed,
        }, raw)

    # footing
    code = str(raw.get("code") or raw.get("rebar_code") or "").strip().upper()
    width_m = _pos(raw.get("width_m"), 1.5, minimum=0.2)
    length_m = _pos(raw.get("length_m"), width_m, minimum=0.2)
    depth_m = _pos(raw.get("depth_m"), 0.5, minimum=0.1)
    z_off = _r4(raw.get("z_offset_m"), -depth_m) if raw.get("z_offset_m") is not None else round(-depth_m, 4)
    return _preserve_finish_meta({
        "id": eid,
        "kind": "footing",
        "discipline": "structural",
        "name": str(raw.get("name") or (f"Footing {code}" if code else f"Footing {index + 1}")).strip(),
        "code": code,
        "floor_index": floor_index,
        "x_m": _r4(raw.get("x_m"), 0.0),
        "y_m": _r4(raw.get("y_m"), 0.0),
        "width_m": width_m,
        "length_m": length_m,
        "depth_m": depth_m,
        "z_offset_m": z_off,
        "concrete_grade": str(raw.get("concrete_grade") or "K-300 / fc' 25 MPa").strip(),
        "rebar_code": str(raw.get("rebar_code") or code).strip().upper(),
        "source": source,
        "source_sheet": source_sheet,
        "manual_edit": manual_edit,
        "reviewed": reviewed,
    }, raw)


def normalize_bim(project_id: str, raw: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return default_bim(project_id)

    raw_levels = raw.get("levels")
    if isinstance(raw_levels, list) and raw_levels:
        levels = [normalize_level(lv, idx) for idx, lv in enumerate(raw_levels) if isinstance(lv, Mapping)]
        for i, lv in enumerate(levels):
            lv["index"] = i
        ground_index = int(_num(raw.get("ground_index"), 0))
        ground_index = max(0, min(ground_index, len(levels) - 1)) if levels else 0
    else:
        levels, ground_index = _default_levels_from_mep(project_id)

    grids = [
        normalize_grid(g, idx)
        for idx, g in enumerate(raw.get("grids") or [])
        if isinstance(g, Mapping)
    ]

    raw_align = raw.get("sheet_alignments")
    sheet_alignments: dict[str, dict[str, Any]] = {}
    if isinstance(raw_align, Mapping):
        for sid, al in raw_align.items():
            if isinstance(al, Mapping):
                sheet_alignments[str(sid)] = dict(al)

    elements: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, el in enumerate(raw.get("elements") or []):
        if not isinstance(el, Mapping):
            continue
        try:
            norm = normalize_element(el, idx)
        except ValueError:
            continue
        if norm["id"] in seen_ids:
            continue
        seen_ids.add(norm["id"])
        elements.append(norm)

    out = {
        "schema": SCHEMA_VERSION,
        "project_id": project_id,
        "rev": max(0, int(_num(raw.get("rev"), 0))),
        "levels": levels,
        "ground_index": ground_index,
        "manual_locked": bool(raw.get("manual_locked", False)),
        "grids": grids,
        "sheet_alignments": sheet_alignments,
        "elements": elements,
        "updated_at": str(raw.get("updated_at") or ""),
    }
    if isinstance(raw.get("rooms"), list):
        out["rooms"] = [copy.deepcopy(r) for r in raw["rooms"] if isinstance(r, Mapping)]
    return out


def level_elevation_and_height(bim: Mapping[str, Any], floor_index: int) -> tuple[float, float]:
    """Return ``(elevation_m, height_m)`` for ``floor_index`` from ``bim['levels']``."""
    levels = bim.get("levels") or []
    if not levels:
        return round(float(floor_index) * 3.5, 4), 3.5
    by_idx = {int(lv.get("index", i)): lv for i, lv in enumerate(levels) if isinstance(lv, Mapping)}
    if floor_index in by_idx:
        lv = by_idx[floor_index]
        return float(lv.get("elevation_m") or 0.0), max(0.5, float(lv.get("height_m") or 3.5))
    clamped = max(0, min(int(floor_index), len(levels) - 1))
    lv = levels[clamped]
    return float(lv.get("elevation_m") or 0.0), max(0.5, float(lv.get("height_m") or 3.5))


def bim_summary(bim: Mapping[str, Any]) -> dict[str, Any]:
    elements = bim.get("elements") or []
    by_kind = {k: 0 for k in VALID_KINDS}
    arch_cnt = 0
    struct_cnt = 0
    unreviewed = 0
    openings = 0
    for el in elements:
        if not isinstance(el, Mapping):
            continue
        et = str(el.get("type") or "").lower()
        k = "covering" if et == "covering" else str(el.get("kind") or "")
        if k in by_kind:
            by_kind[k] += 1
        disc = str(el.get("discipline") or ("architectural" if k in ("wall", "covering") else "structural")).lower()
        if disc == "architectural":
            arch_cnt += 1
        else:
            struct_cnt += 1
        if el.get("reviewed") is False:
            unreviewed += 1
        if k == "wall":
            openings += len(el.get("openings") or [])
    return {
        "levels": len(bim.get("levels") or []),
        "grids": len(bim.get("grids") or []),
        "sheets_aligned": len(bim.get("sheet_alignments") or {}),
        "total_elements": len(elements),
        "architectural": arch_cnt,
        "structural": struct_cnt,
        "openings": openings,
        "unreviewed": unreviewed,
        "by_kind": by_kind,
    }


# ── Atomic Load / Save ──────────────────────────────────────────────────────


def _read_raw_disk(project_id: str) -> dict[str, Any] | None:
    path = _bim_path(project_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        log.warning("bim_model: failed reading %s", path, exc_info=True)
        return None


def _write_disk_locked(project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    path = _bim_path(project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if hasattr(store, "keep_previous_save") and path.exists():
        try:
            store.keep_previous_save(path)
        except Exception:  # noqa: BLE001
            pass
    atomic_write(path, json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8"))
    return payload


def load_bim(project_id: str) -> dict[str, Any]:
    """Load and normalize ``bim_model.json`` for ``project_id`` (returns defaults if missing)."""
    with project_write_lock(project_id):
        raw = _read_raw_disk(project_id)
    return normalize_bim(project_id, raw)


def save_bim(
    project_id: str,
    data: Mapping[str, Any],
    *,
    expected_rev: int | None = None,
    preserve_alignment_fields: bool = False,
) -> dict[str, Any]:
    """Atomically validate and persist ``bim_model.json`` under ``project_write_lock``.

    Any top-level section omitted from ``data`` (or all alignment fields when
    ``preserve_alignment_fields=True``) is preserved from the current on-disk
    ``bim_model.json`` so concurrent writes from ``bim_levels.py`` are never
    clobbered.
    """
    with project_write_lock(project_id):
        disk_raw = _read_raw_disk(project_id)
        cur = normalize_bim(project_id, disk_raw)
        if expected_rev is not None and cur["rev"] != int(expected_rev):
            raise BimConflictError(cur["rev"], int(expected_rev))

        merged = copy.deepcopy(cur)
        for key in (*_ALIGNMENT_TOP_KEYS, "elements", "rooms"):
            if preserve_alignment_fields and key in _ALIGNMENT_TOP_KEYS and disk_raw is not None:
                continue
            if key in data and data[key] is not None:
                merged[key] = copy.deepcopy(data[key])

        normalized = normalize_bim(project_id, merged)
        normalized["rev"] = cur["rev"] + 1
        normalized["updated_at"] = datetime.now(timezone.utc).isoformat()
        return _write_disk_locked(project_id, normalized)


# ── Element CRUD & Protected Merge ──────────────────────────────────────────


def merge_elements(
    project_id: str,
    new_elements: Sequence[Mapping[str, Any]],
    *,
    replace_disciplines: Sequence[str] | None = None,
    replace_sources: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Merge auto-built BIM elements into ``bim_model.json`` while preserving:
      - ``levels``, ``ground_index``, ``manual_locked``, ``grids``, ``sheet_alignments``
      - every existing element with ``manual_edit=True`` or ``reviewed=True``.
    """
    rep_disc = {str(d).strip().lower() for d in (replace_disciplines or ())}
    rep_src = {str(s).strip() for s in (replace_sources or ())} if replace_sources is not None else None

    with project_write_lock(project_id):
        cur = normalize_bim(project_id, _read_raw_disk(project_id))
        kept: list[dict[str, Any]] = []
        protected_ids: set[str] = set()

        for el in cur["elements"]:
            is_protected = bool(el.get("manual_edit")) or bool(el.get("reviewed"))
            if is_protected:
                kept.append(copy.deepcopy(el))
                protected_ids.add(el["id"])
                continue
            disc_match = not rep_disc or str(el.get("discipline") or "").lower() in rep_disc
            src_match = rep_src is None or str(el.get("source") or "") in rep_src
            if disc_match and src_match:
                continue
            kept.append(copy.deepcopy(el))

        by_id = {el["id"]: idx for idx, el in enumerate(kept)}
        for idx, raw_el in enumerate(new_elements):
            if not isinstance(raw_el, Mapping):
                continue
            norm = normalize_element(raw_el, len(kept) + idx)
            if norm["id"] in protected_ids:
                continue
            if norm["id"] in by_id:
                kept[by_id[norm["id"]]] = norm
            else:
                by_id[norm["id"]] = len(kept)
                kept.append(norm)

        cur["elements"] = kept
        cur["rev"] = cur["rev"] + 1
        cur["updated_at"] = datetime.now(timezone.utc).isoformat()
        return _write_disk_locked(project_id, cur)


def upsert_element(
    project_id: str,
    element: Mapping[str, Any],
    *,
    sync_obstacles: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Insert or replace a single BIM element by ID and optionally sync ``obstacles.json``."""
    with project_write_lock(project_id):
        cur = normalize_bim(project_id, _read_raw_disk(project_id))
        norm = normalize_element(element, len(cur["elements"]))
        replaced = False
        for i, existing in enumerate(cur["elements"]):
            if existing["id"] == norm["id"]:
                cur["elements"][i] = norm
                replaced = True
                break
        if not replaced:
            cur["elements"].append(norm)
        cur["rev"] = cur["rev"] + 1
        cur["updated_at"] = datetime.now(timezone.utc).isoformat()
        saved = _write_disk_locked(project_id, cur)
    if sync_obstacles:
        sync_obstacles_from_bim(project_id, saved)
    return saved, norm


def patch_element(
    project_id: str,
    element_id: str,
    patch: Mapping[str, Any],
    *,
    sync_obstacles: bool = True,
) -> tuple[dict[str, Any], dict[str, Any], int]:
    """Patch fields on an existing BIM element (marking ``manual_edit=True`` by default).

    Returns ``(saved_bim, updated_element, obstacles_synced_count)``.
    Raises ``KeyError`` if ``element_id`` is not found.
    """
    with project_write_lock(project_id):
        cur = normalize_bim(project_id, _read_raw_disk(project_id))
        target_idx = next((i for i, e in enumerate(cur["elements"]) if e["id"] == element_id), None)
        if target_idx is None:
            raise KeyError(f"BIM element not found: {element_id}")
        merged = dict(cur["elements"][target_idx])
        for k, v in patch.items():
            if k in ("id", "kind", "type") and v is None:
                continue
            if k == "id":
                continue  # ID is immutable via PATCH
            if v is not None:
                merged[k] = v
        if "z_from_m" in patch and "z_offset_m" not in patch and patch.get("z_from_m") is not None:
            merged["z_offset_m"] = patch["z_from_m"]
        if "thickness_mm" in patch and "thickness_m" not in patch:
            merged.pop("thickness_m", None)
        if "manual_edit" not in patch:
            merged["manual_edit"] = True
        norm = normalize_element(merged, target_idx)
        cur["elements"][target_idx] = norm
        cur["rev"] = cur["rev"] + 1
        cur["updated_at"] = datetime.now(timezone.utc).isoformat()
        saved = _write_disk_locked(project_id, cur)
    obs_count = sync_obstacles_from_bim(project_id, saved) if sync_obstacles else 0
    return saved, norm, obs_count


def delete_element(
    project_id: str,
    element_id: str,
    *,
    sync_obstacles: bool = True,
) -> tuple[dict[str, Any], dict[str, Any], int]:
    """Delete a BIM element by ID and optionally re-sync ``obstacles.json``.

    Returns ``(saved_bim, deleted_element, obstacles_synced_count)``.
    Raises ``KeyError`` if ``element_id`` is not found.
    """
    with project_write_lock(project_id):
        cur = normalize_bim(project_id, _read_raw_disk(project_id))
        target_idx = next((i for i, e in enumerate(cur["elements"]) if e["id"] == element_id), None)
        if target_idx is None:
            raise KeyError(f"BIM element not found: {element_id}")
        removed = cur["elements"].pop(target_idx)
        cur["rev"] = cur["rev"] + 1
        cur["updated_at"] = datetime.now(timezone.utc).isoformat()
        saved = _write_disk_locked(project_id, cur)
    obs_count = sync_obstacles_from_bim(project_id, saved) if sync_obstacles else 0
    return saved, removed, obs_count


def accept_proposals(
    project_id: str,
    *,
    discipline: str | None = None,
    ids: Sequence[str] | None = None,
) -> tuple[dict[str, Any], int]:
    """Mark unreviewed BIM proposals as ``reviewed=True`` (optionally filtered by discipline/ids)."""
    disc_filter = str(discipline).strip().lower() if discipline else None
    id_filter = {str(i) for i in ids} if ids else None

    with project_write_lock(project_id):
        cur = normalize_bim(project_id, _read_raw_disk(project_id))
        accepted = 0
        for el in cur["elements"]:
            if el.get("reviewed") is True:
                continue
            if disc_filter and str(el.get("discipline") or "").lower() != disc_filter:
                continue
            if id_filter is not None and el["id"] not in id_filter:
                continue
            el["reviewed"] = True
            accepted += 1
        if accepted > 0:
            cur["rev"] = cur["rev"] + 1
            cur["updated_at"] = datetime.now(timezone.utc).isoformat()
            saved = _write_disk_locked(project_id, cur)
        else:
            saved = cur
    return saved, accepted


# ── Structural Obstacles Sync for 3D Clash Detection ────────────────────────


def _world_m_to_mep_sheet_m(
    alignment: Mapping[str, Any] | None,
    x_m: float,
    y_m: float,
) -> tuple[float, float]:
    """Transform BIM world SI meters into the sheet-SI frame ``(x_px * mpp, y_px * mpp)`` used by ``clash.py``."""
    if not isinstance(alignment, Mapping):
        return float(x_m), float(y_m)
    mpp = float(alignment.get("meters_per_px") or 0.0)
    if mpp <= 0 or not math.isfinite(mpp):
        return float(x_m), float(y_m)
    ox = float(alignment.get("origin_x_px") or 0.0)
    oy = float(alignment.get("origin_y_px") or 0.0)
    rot_deg = float(alignment.get("rotation_deg") or 0.0)
    if abs(ox) < 1e-6 and abs(oy) < 1e-6 and abs(rot_deg) < 1e-6:
        return float(x_m), float(y_m)

    try:
        import bim_levels
        if hasattr(bim_levels, "world_m_to_sheet_px"):
            sx_px, sy_px = bim_levels.world_m_to_sheet_px(alignment, x_m, y_m)
            return float(sx_px) * mpp, float(sy_px) * mpp
    except Exception:  # noqa: BLE001
        pass

    rad = math.radians(-rot_deg)
    c, s = math.cos(rad), math.sin(rad)
    rx = float(x_m) * c - float(y_m) * s
    ry = float(x_m) * s + float(y_m) * c
    return rx + ox * mpp, ry + oy * mpp


def _primary_mep_alignment_by_floor(
    project_id: str,
    bim: Mapping[str, Any],
) -> dict[int, Mapping[str, Any]]:
    """Find the active MEP sheet alignment per floor so BIM obstacles land in ``clash.py``'s exact sheet-SI frame."""
    aligns = bim.get("sheet_alignments")
    if not isinstance(aligns, Mapping) or not aligns:
        return {}

    mep_path = store.PROJECTS_DIR / project_id / "mep_model.json"
    if not mep_path.is_file():
        return {}
    try:
        raw = json.loads(mep_path.read_text(encoding="utf-8"))
        mechx = raw.get("mechx") if isinstance(raw, Mapping) else None
    except (OSError, ValueError):
        return {}
    if not isinstance(mechx, Mapping):
        return {}

    import page_tools

    align_by_key: dict[tuple[str, int], Mapping[str, Any]] = {}
    for sid, al in aligns.items():
        if isinstance(al, Mapping):
            align_by_key[page_tools.parse_key(str(sid))] = al

    def _find_align(sid: str) -> Mapping[str, Any] | None:
        if sid in aligns and isinstance(aligns[sid], Mapping):
            return aligns[sid]
        return align_by_key.get(page_tools.parse_key(sid))

    # Prefer sheets that actually carry MEP network nodes on each floor
    out: dict[int, Mapping[str, Any]] = {}
    nodes = ((mechx.get("network") or {}).get("nodes") or []) if isinstance(mechx.get("network"), Mapping) else []
    for n in nodes:
        if not isinstance(n, Mapping):
            continue
        sid = str(n.get("sheetId") or n.get("sheet_id") or "")
        if not sid:
            continue
        fl = int(_num(n.get("floor"), 0))
        if fl in out:
            continue
        al = _find_align(sid)
        if al is not None:
            out[fl] = al

    # Fallback: sheetFloors mapping
    sheet_floors = mechx.get("sheetFloors") or {}
    if isinstance(sheet_floors, Mapping):
        for sid, fl_raw in sheet_floors.items():
            fl = int(_num(fl_raw, 0))
            if fl in out:
                continue
            al = _find_align(str(sid))
            if al is not None:
                out[fl] = al

    return out


def _aabb_from_obb(
    center: tuple[float, float, float],
    axes: list[list[float]],
    half_extents: tuple[float, float, float],
) -> tuple[list[float], list[float]]:
    """Compute exact tight world AABB from an OBB ``(center, row-axes, half_extents)``."""
    aabb_min = [0.0, 0.0, 0.0]
    aabb_max = [0.0, 0.0, 0.0]
    for dim in range(3):
        radius = (
            abs(axes[0][dim]) * half_extents[0]
            + abs(axes[1][dim]) * half_extents[1]
            + abs(axes[2][dim]) * half_extents[2]
        )
        aabb_min[dim] = round(center[dim] - radius, 5)
        aabb_max[dim] = round(center[dim] + radius, 5)
    return aabb_min, aabb_max


def element_to_obstacle_dict(
    el: Mapping[str, Any],
    bim: Mapping[str, Any],
    *,
    align_to_sheet: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Convert a single BIM element into a ``StructuralObstacle`` dict (with ``source='bim_model'``)."""
    kind = str(el.get("kind") or "")
    ifc_class = _KIND_TO_IFC_CLASS.get(kind)
    if not ifc_class:
        return None

    fl_idx = int(_num(el.get("floor_index"), 0))
    elev_m, _fl_h = level_elevation_and_height(bim, fl_idx)
    z_bot = elev_m + float(_num(el.get("z_offset_m"), 0.0))

    center: tuple[float, float, float]
    axes: list[list[float]]
    he: tuple[float, float, float]

    if kind in ("wall", "beam", "tie_beam"):
        p1x, p1y = _world_m_to_mep_sheet_m(align_to_sheet, _num(el.get("x1_m")), _num(el.get("y1_m")))
        p2x, p2y = _world_m_to_mep_sheet_m(align_to_sheet, _num(el.get("x2_m")), _num(el.get("y2_m")))
        dx = p2x - p1x
        dy = p2y - p1y
        length = math.hypot(dx, dy)
        if length < 1e-4:
            return None
        ux, uy = dx / length, dy / length
        vx, vy = -uy, ux
        w = max(0.02, _num(el.get("thickness_m") if kind == "wall" else el.get("width_m"), 0.2))
        dz = max(0.02, _num(el.get("height_m") if kind == "wall" else el.get("depth_m"), 0.4))
        center = (0.5 * (p1x + p2x), 0.5 * (p1y + p2y), z_bot + 0.5 * dz)
        axes = [[ux, uy, 0.0], [vx, vy, 0.0], [0.0, 0.0, 1.0]]
        he = (0.5 * length, 0.5 * w, 0.5 * dz)

    elif kind in ("column", "footing"):
        cx, cy = _world_m_to_mep_sheet_m(align_to_sheet, _num(el.get("x_m")), _num(el.get("y_m")))
        w = max(0.05, _num(el.get("width_m"), 0.4))
        d_plan = max(0.05, _num(el.get("depth_m") if kind == "column" else el.get("length_m"), w))
        dz = max(0.05, _num(el.get("height_m") if kind == "column" else el.get("depth_m"), 3.5 if kind == "column" else 0.5))
        rot_deg = _num(el.get("rotation_deg"), 0.0) if kind == "column" else 0.0
        if isinstance(align_to_sheet, Mapping):
            rot_deg -= float(align_to_sheet.get("rotation_deg") or 0.0)
        rad = math.radians(rot_deg)
        c, s = math.cos(rad), math.sin(rad)
        center = (cx, cy, z_bot + 0.5 * dz)
        axes = [[c, s, 0.0], [-s, c, 0.0], [0.0, 0.0, 1.0]]
        he = (0.5 * w, 0.5 * d_plan, 0.5 * dz)

    elif kind in ("slab", "roof"):
        poly = el.get("polygon_m") or []
        if not isinstance(poly, Sequence) or len(poly) < 3:
            return None
        pts = [_world_m_to_mep_sheet_m(align_to_sheet, _num(pt[0]), _num(pt[1])) for pt in poly if len(pt) >= 2]
        if len(pts) < 3:
            return None
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        if (x1 - x0) < 1e-3 or (y1 - y0) < 1e-3:
            return None
        dz = max(0.02, _num(el.get("thickness_m"), 0.12))
        if kind == "roof":
            slope_deg = max(0.0, min(60.0, _num(el.get("slope_deg"), 0.0)))
            if slope_deg > 0.5:
                dz += 0.5 * min(x1 - x0, y1 - y0) * math.tan(math.radians(slope_deg))
        center = (0.5 * (x0 + x1), 0.5 * (y0 + y1), z_bot + 0.5 * dz)
        axes = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        he = (0.5 * (x1 - x0), 0.5 * (y1 - y0), 0.5 * dz)

    else:
        return None

    aabb_min, aabb_max = _aabb_from_obb(center, axes, he)
    el_id = str(el.get("id") or "")
    name = str(el.get("name") or el.get("code") or el.get("tag") or el_id)
    return {
        "id": f"{OBSTACLE_ID_PREFIX}{el_id}",
        "ifc_class": ifc_class,
        "name": name,
        "guid": None,
        "floor_index": fl_idx,
        "aabb_min": aabb_min,
        "aabb_max": aabb_max,
        "obb": {
            "center": [round(c, 5) for c in center],
            "axes": [[round(v, 6) for v in row] for row in axes],
            "half_extents": [round(h, 5) for h in he],
        },
        "source": OBSTACLE_SOURCE_BIM,
        "bim_element_id": el_id,
    }


def sync_obstacles_from_bim(
    project_id: str,
    bim: Mapping[str, Any] | None = None,
) -> int:
    """Build ``StructuralObstacle`` OBBs for all BIM elements and persist to ``ifc/obstacles.json``.

    Preserves any existing obstacles whose ``source != 'bim_model'`` (for
    example, obstacles imported from an external Architectural ``.ifc`` file).
    Returns the total number of BIM obstacles written.
    """
    with project_write_lock(project_id):
        cur_bim = normalize_bim(project_id, bim) if bim is not None else load_bim(project_id)
        obs_path = _obstacles_path(project_id)

        preserved: list[dict[str, Any]] = []
        if obs_path.is_file():
            try:
                raw = json.loads(obs_path.read_text(encoding="utf-8"))
                items = raw.get("obstacles") if isinstance(raw, Mapping) else raw
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, Mapping):
                            continue
                        is_bim = (
                            item.get("source") == OBSTACLE_SOURCE_BIM
                            or str(item.get("id") or "").startswith(OBSTACLE_ID_PREFIX)
                        )
                        if not is_bim:
                            preserved.append(dict(item))
            except (OSError, ValueError):
                preserved = []

        mep_align_by_floor = _primary_mep_alignment_by_floor(project_id, cur_bim)
        bim_obstacles: list[dict[str, Any]] = []
        for el in cur_bim.get("elements") or []:
            fl_idx = int(_num(el.get("floor_index"), 0))
            align = mep_align_by_floor.get(fl_idx)
            obs = element_to_obstacle_dict(el, cur_bim, align_to_sheet=align)
            if obs is not None:
                bim_obstacles.append(obs)

        obs_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "obstacles": [*preserved, *bim_obstacles]}
        atomic_write(obs_path, json.dumps(payload, indent=2).encode("utf-8"))
        return len(bim_obstacles)
