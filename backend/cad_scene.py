#!/usr/bin/env python3
"""Native CAD scene engine: DXF <-> ibk-cad-scene/1 <-> DXF/DWG + fast Pillow rasterization.

Replaces lossy CAD->PDF flattening with a lossless, double-precision, Y-up CAD scene graph
stored under ``PROJECTS_DIR/<project_id>/source/``:

  - ``<stem>.cad``                              UTF-8 JSON manifest (``ibk-cad-manifest/1``)
  - ``<stem>.cad.sheets/sheet_NNN.cad.json.gz`` gzipped UTF-8 JSON scene (``ibk-cad-scene/1``)

Coordinate contract (shared with frontend ``lib/cad/coords.js``):
  - World coordinates are double-precision Y-up (CCW positive).
  - ``nx = (wx - frame.minX) / (frame.maxX - frame.minX)``
  - ``ny = 1.0 - (wy - frame.minY) / (frame.maxY - frame.minY)``
  - ``logical_x = nx * viewport.logical_w``, ``logical_y = ny * viewport.logical_h``
  - ``viewport.units_per_px = (frame.maxX - frame.minX) * units.meters_per_unit * (1 / 0.3048) / viewport.logical_w``
"""
from __future__ import annotations

import argparse
import copy
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
from statistics import median
import sys
import tempfile
import threading
from types import SimpleNamespace
from typing import Any
import uuid

_BACKEND_DIR = Path(__file__).resolve().parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import ezdxf
from ezdxf import recover
from ezdxf.colors import DXF_DEFAULT_COLORS, int2rgb, rgb2int
from ezdxf.math import Vec2, Vec3

import cad_sheets
import cad_to_pdf
import scale_labels

SCHEMA_MANIFEST = "ibk-cad-manifest/1"
SCHEMA_SCENE = "ibk-cad-scene/1"
FEET_PER_METER = 1.0 / 0.3048
PX_PER_PT = float(scale_labels.PX_PER_PT)

UNIT_METERS: dict[str, float] = {
    "mm": 0.001,
    "cm": 0.01,
    "m": 1.0,
    "in": 0.0254,
    "ft": 0.3048,
}
UNIT_CODE_TO_INSUNITS: dict[str, int] = {
    "in": 1,
    "ft": 2,
    "mm": 4,
    "cm": 5,
    "m": 6,
}
INSUNITS_TO_CODE: dict[int, str] = {v: k for k, v in UNIT_CODE_TO_INSUNITS.items()}
# Exotic $INSUNITS codes scaled into one of the 5 canonical unit codes
_EXOTIC_INSUNITS_SCALE: dict[int, tuple[str, float]] = {
    3: ("ft", 5280.0),      # miles -> ft
    7: ("m", 1000.0),       # km -> m
    8: ("in", 1e-6),        # microinches -> in
    9: ("in", 1e-3),        # mils -> in
    10: ("ft", 3.0),        # yards -> ft
    14: ("cm", 10.0),       # decimeters -> cm
}

# Takeoff DXF export palette (mirrors frontend/src/lib/dxf.js)
OT_PREFIX = "OT"
OT_CONDITION_COLORS = (5, 3, 1, 2, 4, 6, 30, 40, 90, 150, 200, 210, 32, 92, 172, 12)
OT_COLOR_LABELS = 7
OT_COLOR_HOLE = 8

_BUNDLE_LOCKS_GUARD = threading.Lock()
_BUNDLE_LOCKS: dict[str, threading.RLock] = {}

_FORBIDDEN_SYMBOL_RE = re.compile(r'[<>/\\":;?*|,=`]+')


class TooComplex(Exception):
    """Raised when a drawing exceeds the entity / block-expansion safety cap."""


class ConflictError(ValueError):
    """Raised when ``apply_cad_patch`` sees a ``base_rev`` mismatch."""


def _bundle_lock(key: str) -> threading.RLock:
    with _BUNDLE_LOCKS_GUARD:
        lk = _BUNDLE_LOCKS.get(key)
        if lk is None:
            lk = _BUNDLE_LOCKS[key] = threading.RLock()
        return lk


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _write_progress(progress_path: Path | None, payload: dict[str, Any]) -> None:
    if progress_path is None:
        return
    try:
        _atomic_write_bytes(progress_path, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    except OSError:
        pass


def _parse_sheet_key(sheet_id: str) -> tuple[str, int]:
    s = str(sheet_id or "").strip()
    if "#" in s:
        base, _, tail = s.rpartition("#")
        if base and tail.isdigit() and int(tail) >= 1:
            return base, int(tail)
    return s, 1


def _safe_basename(name: str) -> str:
    clean = str(name or "").replace("\\", "/").strip()
    if not clean or "/" in clean or clean in (".", "..") or "\x00" in clean:
        raise ValueError(f"unsafe CAD resource name: {name!r}")
    return clean


def _hex_from_truecolor(tc: Any) -> str | None:
    if tc is None:
        return None
    try:
        val = int(tc)
        if val <= 0:
            return None
        r, g, b = int2rgb(val)
        return f"#{r:02X}{g:02X}{b:02X}"
    except Exception:  # noqa: BLE001
        return None


def _rgb_from_hex(hx: str | None) -> tuple[int, int, int] | None:
    if not hx or not isinstance(hx, str):
        return None
    s = hx.strip().lstrip("#")
    if len(s) == 6:
        try:
            return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
        except ValueError:
            return None
    return None


def _ensure_light_contrast_rgb(rgb: tuple[int, int, int], *, dark: bool = False) -> tuple[int, int, int]:
    """Match Light Paper contrast remapping in cadRendererWebGL/cadRenderer2D."""
    if dark:
        return rgb
    r, g, b = rgb
    if r > 235 and g > 235 and b > 235:
        return (55, 65, 81)
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    lum = 0.2126 * rf + 0.7152 * gf + 0.0722 * bf
    if lum <= 0.52:
        return rgb
    if rf > 0.8 and gf > 0.75 and bf < 0.35:
        return (180, 83, 9)    # #B45309 amber
    if gf > 0.75 and rf < 0.35 and bf > 0.75:
        return (3, 105, 161)   # #0369A1 deep cyan-blue
    if gf > 0.75 and rf < 0.35 and bf < 0.35:
        return (21, 128, 61)   # #15803D deep green
    k = max(0.35, min(0.75, 0.42 / max(lum, 0.001)))
    return (int(round(r * k)), int(round(g * k)), int(round(b * k)))


def _aci_to_rgb(aci: int, *, dark: bool = False) -> tuple[int, int, int]:
    idx = int(aci or 7)
    if idx < 0 or idx > 255:
        idx = 7
    if idx == 7 or idx == 0:
        return (243, 244, 246) if dark else (17, 24, 39)
    try:
        rgb_int = DXF_DEFAULT_COLORS[idx]
        r, g, b = int2rgb(rgb_int)
        if dark and r < 30 and g < 30 and b < 30:
            return (229, 231, 235)
        return _ensure_light_contrast_rgb((r, g, b), dark=dark)
    except Exception:  # noqa: BLE001
        return (243, 244, 246) if dark else (17, 24, 39)


def _resolve_entity_rgb(
    ent: dict[str, Any],
    layer_map: dict[str, dict[str, Any]],
    *,
    dark: bool = False,
    parent_rgb: tuple[int, int, int] | None = None,
) -> tuple[int, int, int]:
    hx = _rgb_from_hex(ent.get("color"))
    if hx is not None:
        return _ensure_light_contrast_rgb(hx, dark=dark)
    aci = ent.get("aci")
    if aci is None:
        aci = 256
    aci = int(aci)
    if aci == 0 and parent_rgb is not None:
        return parent_rgb
    if aci == 256 or aci < 0:
        lay = layer_map.get(str(ent.get("layer") or "0"))
        if lay is not None:
            lhx = _rgb_from_hex(lay.get("color"))
            if lhx is not None:
                return _ensure_light_contrast_rgb(lhx, dark=dark)
            return _aci_to_rgb(int(lay.get("aci", 7) or 7), dark=dark)
        return _aci_to_rgb(7, dark=dark)
    return _aci_to_rgb(aci, dark=dark)


def _lineweight_mm(raw_lw: Any, *, default: float | None = None) -> float | None:
    if raw_lw is None:
        return default
    try:
        v = int(raw_lw)
    except (TypeError, ValueError):
        try:
            fv = float(raw_lw)
            return round(fv, 3) if fv > 0 else default
        except (TypeError, ValueError):
            return default
    if v in (-1, -2):  # BYLAYER / BYBLOCK
        return default
    if v == -3:  # DEFAULT
        return 0.25
    if v >= 0:
        return round(max(0.0, v / 100.0), 3)
    return default


def _dxf_text_plain(ent) -> str:
    if ent.dxftype() == "MTEXT":
        try:
            txt = ent.plain_text()
            if txt is not None:
                return str(txt)
        except Exception:  # noqa: BLE001
            pass
        raw = str(ent.text or "")
        raw = raw.replace("\\P", "\n").replace("\\p", "\n")
        raw = re.sub(r"\{\\[^;]*;|\\[A-Za-z][^;]*;|[{}]", "", raw)
        return raw
    return str(ent.dxf.get("text") or "")


def _bulge_to_arc_pts(
    p1: tuple[float, float],
    p2: tuple[float, float],
    bulge: float,
    steps_per_circle: int = 48,
) -> list[tuple[float, float]]:
    """Sample a bulge segment from p1 to p2 (in world Y-up) into intermediate + end points."""
    if abs(bulge) <= 1e-9:
        return [p2]
    x1, y1 = p1
    x2, y2 = p2
    dx, dy = x2 - x1, y2 - y1
    chord = math.hypot(dx, dy)
    if chord <= 1e-12:
        return [p2]
    theta = 4.0 * math.atan(bulge)
    sin_half = math.sin(theta / 2.0)
    if abs(sin_half) <= 1e-12:
        return [p2]
    r = abs(chord / (2.0 * sin_half))
    # Signed distance from chord midpoint to center along left-hand normal
    cot_half = (1.0 - bulge * bulge) / (2.0 * bulge)
    mx, my = (x1 + x2) * 0.5, (y1 + y2) * 0.5
    cx = mx - dy * 0.5 * cot_half
    cy = my + dx * 0.5 * cot_half
    a1 = math.atan2(y1 - cy, x1 - cx)
    n_steps = max(4, min(96, int(math.ceil(abs(theta) / (2.0 * math.pi) * steps_per_circle))))
    out: list[tuple[float, float]] = []
    for i in range(1, n_steps):
        ang = a1 + theta * (i / n_steps)
        out.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    out.append(p2)
    return out


def _sample_lwpoly_pts(pts: list[list[float]], closed: bool) -> list[tuple[float, float]]:
    if not pts:
        return []
    out: list[tuple[float, float]] = [(float(pts[0][0]), float(pts[0][1]))]
    n = len(pts)
    limit = n if closed else n - 1
    for i in range(limit):
        cur = pts[i]
        nxt = pts[(i + 1) % n]
        b = float(cur[2]) if len(cur) >= 3 else 0.0
        p1 = (float(cur[0]), float(cur[1]))
        p2 = (float(nxt[0]), float(nxt[1]))
        if abs(b) > 1e-9:
            out.extend(_bulge_to_arc_pts(p1, p2, b))
        else:
            out.append(p2)
    return out


def _sample_arc_pts(cx: float, cy: float, r: float, start_rad: float, end_rad: float, steps: int = 48) -> list[tuple[float, float]]:
    sweep = (end_rad - start_rad) % (2.0 * math.pi)
    if sweep <= 1e-9:
        sweep = 2.0 * math.pi
    n = max(6, min(96, int(math.ceil(sweep / (2.0 * math.pi) * steps))))
    return [(cx + r * math.cos(start_rad + sweep * (i / n)), cy + r * math.sin(start_rad + sweep * (i / n))) for i in range(n + 1)]


def _sample_ellipse_pts(
    cx: float, cy: float, mx: float, my: float, ratio: float, start_param: float, end_param: float, steps: int = 48
) -> list[tuple[float, float]]:
    a_len = math.hypot(mx, my)
    if a_len <= 1e-12:
        return [(cx, cy)]
    # Minor axis is 90 deg CCW from major axis, scaled by ratio
    nx, ny = -my * ratio, mx * ratio
    span = end_param - start_param
    if abs(span) <= 1e-9:
        span = 2.0 * math.pi
    elif span < 0:
        span = span % (2.0 * math.pi)
    n = max(8, min(96, int(math.ceil(abs(span) / (2.0 * math.pi) * steps))))
    pts: list[tuple[float, float]] = []
    for i in range(n + 1):
        t = start_param + span * (i / n)
        c_t, s_t = math.cos(t), math.sin(t)
        pts.append((cx + mx * c_t + nx * s_t, cy + my * c_t + ny * s_t))
    return pts


def _wall_boundary_polygons(ent: dict[str, Any]) -> tuple[list[list[tuple[float, float]]], list[tuple[float, float]]]:
    """Compute wall outline polygon(s) and centerline points in world Y-up coords."""
    raw_pts = [(float(p[0]), float(p[1])) for p in (ent.get("pts") or []) if len(p) >= 2]
    if len(raw_pts) < 2:
        return [], raw_pts
    t = max(1e-6, float(ent.get("thickness") or 0.2))
    just = str(ent.get("justification") or "center").lower()
    if just == "left":
        d_left, d_right = t, 0.0
    elif just == "right":
        d_left, d_right = 0.0, -t
    else:
        d_left, d_right = t * 0.5, -t * 0.5

    def _offset_chain(pts: list[tuple[float, float]], offset: float) -> list[tuple[float, float]]:
        n = len(pts)
        normals: list[tuple[float, float]] = []
        for i in range(n - 1):
            dx = pts[i + 1][0] - pts[i][0]
            dy = pts[i + 1][1] - pts[i][1]
            ln = math.hypot(dx, dy)
            if ln <= 1e-12:
                normals.append((0.0, 1.0))
            else:
                normals.append((-dy / ln, dx / ln))
        res: list[tuple[float, float]] = []
        res.append((pts[0][0] + normals[0][0] * offset, pts[0][1] + normals[0][1] * offset))
        for i in range(1, n - 1):
            n0 = normals[i - 1]
            n1 = normals[i]
            bx, by = n0[0] + n1[0], n0[1] + n1[1]
            blen = math.hypot(bx, by)
            if blen <= 1e-9:
                res.append((pts[i][0] + n0[0] * offset, pts[i][1] + n0[1] * offset))
            else:
                bx, by = bx / blen, by / blen
                denom = max(0.25, n0[0] * bx + n0[1] * by)
                scale = offset / denom
                res.append((pts[i][0] + bx * scale, pts[i][1] + by * scale))
        res.append((pts[-1][0] + normals[-1][0] * offset, pts[-1][1] + normals[-1][1] * offset))
        return res

    left = _offset_chain(raw_pts, d_left)
    right = _offset_chain(raw_pts, d_right)
    poly = left + list(reversed(right))
    return [poly], raw_pts


def _clip_segment_box(
    x1: float, y1: float, x2: float, y2: float, bx0: float, by0: float, bx1: float, by1: float
) -> tuple[float, float, float, float] | None:
    """Liang-Barsky segment clip to [bx0, bx1] x [by0, by1]."""
    dx = x2 - x1
    dy = y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - bx0), (dx, bx1 - x1), (-dy, y1 - by0), (dy, by1 - y1)):
        if abs(p) <= 1e-15:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return None
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return None
                if r < t1:
                    t1 = r
    return (x1 + t0 * dx, y1 + t0 * dy, x1 + t1 * dx, y1 + t1 * dy)


def _entity_bbox_local(
    ent: dict[str, Any],
    blocks: dict[str, dict[str, Any]],
    *,
    _depth: int = 0,
    _blk_cache: dict[str, tuple[float, float, float, float] | None] | None = None,
) -> tuple[float, float, float, float] | None:
    et = ent.get("type")
    if et == "LINE":
        x1, y1 = float(ent["x1"]), float(ent["y1"])
        x2, y2 = float(ent["x2"]), float(ent["y2"])
        return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)
    if et == "LWPOLYLINE":
        pts = _sample_lwpoly_pts(ent.get("pts") or [], bool(ent.get("closed")))
        if not pts:
            return None
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)
    if et == "CIRCLE":
        cx, cy, r = float(ent["cx"]), float(ent["cy"]), abs(float(ent["r"]))
        return cx - r, cy - r, cx + r, cy + r
    if et == "ARC":
        cx, cy, r = float(ent["cx"]), float(ent["cy"]), abs(float(ent["r"]))
        sa = float(ent["startAngle"])
        ea = float(ent["endAngle"])
        pts = _sample_arc_pts(cx, cy, r, sa, ea, steps=32)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)
    if et == "ELLIPSE":
        pts = _sample_ellipse_pts(
            float(ent["cx"]),
            float(ent["cy"]),
            float(ent["mx"]),
            float(ent["my"]),
            float(ent["ratio"]),
            float(ent["startParam"]),
            float(ent["endParam"]),
            steps=32,
        )
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)
    if et == "SPLINE":
        pts = ent.get("sampled") or ent.get("controlPts") or []
        if not pts:
            return None
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        return min(xs), min(ys), max(xs), max(ys)
    if et == "HATCH":
        xs: list[float] = []
        ys: list[float] = []
        for loop in ent.get("loops") or []:
            for p in _sample_lwpoly_pts(loop, True):
                xs.append(p[0])
                ys.append(p[1])
        if not xs:
            return None
        return min(xs), min(ys), max(xs), max(ys)
    if et in ("TEXT", "MTEXT"):
        x, y = float(ent["x"]), float(ent["y"])
        h = max(1e-6, abs(float(ent.get("height") or 1.0)))
        txt = str(ent.get("text") or "")
        w_est = max(h, len(txt) * h * 0.6)
        ang = math.radians(float(ent.get("rotation") or 0.0))
        ca, sa = math.cos(ang), math.sin(ang)
        corners = [
            (x, y),
            (x + ca * w_est, y + sa * w_est),
            (x - sa * h, y + ca * h),
            (x + ca * w_est - sa * h, y + sa * w_est + ca * h),
        ]
        return (
            min(c[0] for c in corners),
            min(c[1] for c in corners),
            max(c[0] for c in corners),
            max(c[1] for c in corners),
        )
    if et == "DIMENSION":
        pts = [ent.get("p1"), ent.get("p2"), ent.get("defPt"), ent.get("textPos")]
        valid = [(float(p[0]), float(p[1])) for p in pts if isinstance(p, (list, tuple)) and len(p) >= 2]
        if not valid:
            return None
        return min(p[0] for p in valid), min(p[1] for p in valid), max(p[0] for p in valid), max(p[1] for p in valid)
    if et == "WALL":
        polys, ctr = _wall_boundary_polygons(ent)
        pts = [p for poly in polys for p in poly] or ctr
        if not pts:
            return None
        return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)
    if et == "INSERT":
        bname = str(ent.get("block") or "")
        bx, by = float(ent.get("x") or 0.0), float(ent.get("y") or 0.0)
        sx = float(ent.get("sx") or 1.0)
        sy = float(ent.get("sy") or 1.0)
        rot = math.radians(float(ent.get("rotation") or 0.0))
        blk = blocks.get(bname)
        if not blk or _depth >= 8:
            return bx, by, bx, by
        if _blk_cache is None:
            _blk_cache = {}
        if bname in _blk_cache:
            bb = _blk_cache[bname]
        else:
            bxs: list[float] = []
            bys: list[float] = []
            base = blk.get("base") or [0.0, 0.0]
            ox, oy = float(base[0]), float(base[1])
            for ce in blk.get("entities") or []:
                cbb = _entity_bbox_local(ce, blocks, _depth=_depth + 1, _blk_cache=_blk_cache)
                if cbb is not None:
                    bxs.extend([cbb[0] - ox, cbb[2] - ox])
                    bys.extend([cbb[1] - oy, cbb[3] - oy])
            bb = (min(bxs), min(bys), max(bxs), max(bys)) if bxs else None
            _blk_cache[bname] = bb
        if bb is None:
            return bx, by, bx, by
        ca, sa = math.cos(rot), math.sin(rot)
        corners = []
        for lx in (bb[0], bb[2]):
            for ly in (bb[1], bb[3]):
                px, py = lx * sx, ly * sy
                corners.append((bx + px * ca - py * sa, by + px * sa + py * ca))
        return (
            min(c[0] for c in corners),
            min(c[1] for c in corners),
            max(c[0] for c in corners),
            max(c[1] for c in corners),
        )
    return None


def _compute_extents(entities: list[dict[str, Any]], blocks: dict[str, dict[str, Any]]) -> dict[str, float]:
    cache: dict[str, tuple[float, float, float, float] | None] = {}
    x0, y0, x1, y1 = math.inf, math.inf, -math.inf, -math.inf
    for ent in entities:
        bb = _entity_bbox_local(ent, blocks, _blk_cache=cache)
        if bb is None:
            continue
        if bb[0] < x0:
            x0 = bb[0]
        if bb[1] < y0:
            y0 = bb[1]
        if bb[2] > x1:
            x1 = bb[2]
        if bb[3] > y1:
            y1 = bb[3]
    if not math.isfinite(x0):
        return {"minX": 0.0, "minY": 0.0, "maxX": 100.0, "maxY": 100.0}
    if x1 - x0 <= 1e-9:
        x0 -= 0.5
        x1 += 0.5
    if y1 - y0 <= 1e-9:
        y0 -= 0.5
        y1 += 0.5
    return {"minX": float(x0), "minY": float(y0), "maxX": float(x1), "maxY": float(y1)}


def _transform_point(x: float, y: float, mat: tuple[float, float, float, float, float, float]) -> tuple[float, float]:
    a, b, c, d, tx, ty = mat
    return (a * x + c * y + tx, b * x + d * y + ty)


def compose_affine(
    parent_mat: tuple[float, float, float, float, float, float],
    local_mat: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    """Compose two 2D affine transforms ``parent_mat * local_mat`` without copying entities."""
    pa, pb, pc, pd, ptx, pty = parent_mat
    la, lb, lc, ld, ltx, lty = local_mat
    return (
        pa * la + pc * lb,
        pb * la + pd * lb,
        pa * lc + pc * ld,
        pb * lc + pd * ld,
        pa * ltx + pc * lty + ptx,
        pb * ltx + pd * lty + pty,
    )


def _transform_entity(ent: dict[str, Any], mat: tuple[float, float, float, float, float, float]) -> dict[str, Any]:
    """Return a copy of ``ent`` transformed by 2D affine ``(a, b, c, d, tx, ty)``."""
    a, b, c, d, tx, ty = mat
    scale_x = math.hypot(a, b)
    scale_y = math.hypot(c, d)
    scale_s = (scale_x + scale_y) * 0.5
    rot_rad = math.atan2(b, a)
    rot_deg = math.degrees(rot_rad)
    det = a * d - b * c
    mirrored = det < 0.0

    out = ent.copy()
    et = out.get("type")
    if et == "LINE":
        x1, y1 = float(out["x1"]), float(out["y1"])
        x2, y2 = float(out["x2"]), float(out["y2"])
        out["x1"] = a * x1 + c * y1 + tx
        out["y1"] = b * x1 + d * y1 + ty
        out["x2"] = a * x2 + c * y2 + tx
        out["y2"] = b * x2 + d * y2 + ty
    elif et == "LWPOLYLINE":
        new_pts = []
        for p in out.get("pts") or []:
            px, py = float(p[0]), float(p[1])
            nx = a * px + c * py + tx
            ny = b * px + d * py + ty
            if len(p) >= 3 and abs(float(p[2])) > 1e-9:
                bulge = -float(p[2]) if mirrored else float(p[2])
                new_pts.append([nx, ny, bulge])
            else:
                new_pts.append([nx, ny])
        out["pts"] = new_pts
    elif et == "CIRCLE":
        cx, cy = float(out["cx"]), float(out["cy"])
        out["cx"] = a * cx + c * cy + tx
        out["cy"] = b * cx + d * cy + ty
        out["r"] = abs(float(out["r"])) * scale_s
    elif et == "ARC":
        ocx, ocy = float(out["cx"]), float(out["cy"])
        orad = float(out["r"])
        cx = a * ocx + c * ocy + tx
        cy = b * ocx + d * ocy + ty
        r = abs(orad) * scale_s
        sa = float(out["startAngle"])
        ea = float(out["endAngle"])
        sx1, sy1 = ocx + orad * math.cos(sa), ocy + orad * math.sin(sa)
        sx2, sy2 = ocx + orad * math.cos(ea), ocy + orad * math.sin(ea)
        p1x, p1y = a * sx1 + c * sy1 + tx, b * sx1 + d * sy1 + ty
        p2x, p2y = a * sx2 + c * sy2 + tx, b * sx2 + d * sy2 + ty
        a1 = math.atan2(p1y - cy, p1x - cx) % (2.0 * math.pi)
        a2 = math.atan2(p2y - cy, p2x - cx) % (2.0 * math.pi)
        out["cx"], out["cy"], out["r"] = cx, cy, r
        if mirrored:
            out["startAngle"], out["endAngle"] = a2, a1
        else:
            out["startAngle"], out["endAngle"] = a1, a2
    elif et == "ELLIPSE":
        ocx, ocy = float(out["cx"]), float(out["cy"])
        omx, omy = float(out["mx"]), float(out["my"])
        out["cx"] = a * ocx + c * ocy + tx
        out["cy"] = b * ocx + d * ocy + ty
        out["mx"] = a * omx + c * omy
        out["my"] = b * omx + d * omy
        if mirrored:
            sp, ep = float(out["startParam"]), float(out["endParam"])
            out["startParam"], out["endParam"] = -ep, -sp
    elif et == "SPLINE":
        new_ctrl = []
        for p in out.get("controlPts") or []:
            px, py = float(p[0]), float(p[1])
            new_ctrl.append([a * px + c * py + tx, b * px + d * py + ty])
        out["controlPts"] = new_ctrl
        new_samp = []
        for p in out.get("sampled") or []:
            px, py = float(p[0]), float(p[1])
            new_samp.append([a * px + c * py + tx, b * px + d * py + ty])
        out["sampled"] = new_samp
    elif et == "HATCH":
        new_loops = []
        for loop in out.get("loops") or []:
            nl = []
            for p in loop:
                px, py = float(p[0]), float(p[1])
                nx = a * px + c * py + tx
                ny = b * px + d * py + ty
                if len(p) >= 3 and abs(float(p[2])) > 1e-9:
                    nl.append([nx, ny, -float(p[2]) if mirrored else float(p[2])])
                else:
                    nl.append([nx, ny])
            new_loops.append(nl)
        out["loops"] = new_loops
        out["scale"] = float(out.get("scale") or 1.0) * scale_s
        out["angle"] = (float(out.get("angle") or 0.0) + rot_deg) % 360.0
    elif et in ("TEXT", "MTEXT"):
        ox, oy = float(out["x"]), float(out["y"])
        out["x"] = a * ox + c * oy + tx
        out["y"] = b * ox + d * oy + ty
        out["height"] = max(1e-6, float(out.get("height") or 1.0) * scale_s)
        out["rotation"] = (float(out.get("rotation") or 0.0) + rot_deg) % 360.0
        if out.get("width"):
            out["width"] = float(out["width"]) * scale_s
    elif et == "DIMENSION":
        for k in ("p1", "p2", "defPt", "textPos"):
            p = out.get(k)
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                px, py = float(p[0]), float(p[1])
                out[k] = [a * px + c * py + tx, b * px + d * py + ty]
        if out.get("dimType") != "angular":
            out["measured"] = float(out.get("measured") or 0.0) * scale_s
    elif et == "INSERT":
        ox, oy = float(out["x"]), float(out["y"])
        out["x"] = a * ox + c * oy + tx
        out["y"] = b * ox + d * oy + ty
        out["sx"] = float(out.get("sx") or 1.0) * scale_s
        out["sy"] = float(out.get("sy") or 1.0) * (-scale_s if mirrored else scale_s)
        out["rotation"] = (float(out.get("rotation") or 0.0) + rot_deg) % 360.0
    elif et == "WALL":
        new_pts = []
        for p in out.get("pts") or []:
            px, py = float(p[0]), float(p[1])
            new_pts.append([a * px + c * py + tx, b * px + d * py + ty])
        out["pts"] = new_pts
        out["thickness"] = float(out.get("thickness") or 0.2) * scale_s
        out["height"] = float(out.get("height") or 3.0) * scale_s
        openings = out.get("openings")
        if openings:
            new_openings = []
            for op in openings:
                op_copy = {**op}
                for k in ("offset", "width", "height", "sill"):
                    if k in op_copy and op_copy[k] is not None:
                        op_copy[k] = float(op_copy[k]) * scale_s
                new_openings.append(op_copy)
            out["openings"] = new_openings
    return out


def _extract_ezdxf_entity(
    e,
    *,
    id_prefix: str,
    seq: int,
    span_hint: float = 1000.0,
    layer_override: str | None = None,
) -> dict[str, Any] | None:
    """Convert one ezdxf entity to a canonical ``cad_scene_v1`` dict, or None if skipped."""
    et = e.dxftype()
    if et in ("WIPEOUT", "IMAGE", "OLE2FRAME", "VIEWPORT", "ATTDEF"):
        return None

    handle = str(e.dxf.get("handle") or f"{seq:X}")
    layer = layer_override or str(e.dxf.get("layer") or "0")
    aci = int(e.dxf.get("color", 256) if e.dxf.get("color", 256) is not None else 256)
    tc = _hex_from_truecolor(e.dxf.get("true_color"))
    linetype = str(e.dxf.get("linetype") or "BYLAYER")
    lw_mm = _lineweight_mm(e.dxf.get("lineweight"), default=None)
    ent_id = f"{id_prefix}_{seq}"

    def _base(typ: str, z: float = 0.0) -> dict[str, Any]:
        return {
            "id": ent_id,
            "handle": handle,
            "type": typ,
            "layer": layer,
            "aci": aci,
            "color": tc,
            "linetype": linetype,
            "lineweight_mm": lw_mm,
            "z": float(z),
            "takeoff_binding": None,
        }

    try:
        if et == "LINE":
            s = e.dxf.start
            t = e.dxf.end
            return {
                **_base("LINE", (float(s.z) + float(t.z)) * 0.5),
                "x1": float(s.x),
                "y1": float(s.y),
                "x2": float(t.x),
                "y2": float(t.y),
            }

        if et == "LWPOLYLINE":
            ocs = e.ocs()
            elev = float(e.dxf.get("elevation", 0.0) or 0.0)
            flip_b = ocs.uz.z < 0.0
            non_trivial_ocs = abs(ocs.uz.x) > 1e-6 or abs(ocs.uz.y) > 1e-6 or abs(ocs.uz.z - 1.0) > 1e-6
            pts: list[list[float]] = []
            for x, y, b in e.get_points("xyb"):
                if non_trivial_ocs:
                    wp = ocs.to_wcs(Vec3(float(x), float(y), elev))
                    wx, wy = float(wp.x), float(wp.y)
                else:
                    wx, wy = float(x), float(y)
                bulge = -float(b) if flip_b else float(b)
                if abs(bulge) > 1e-9:
                    pts.append([wx, wy, bulge])
                else:
                    pts.append([wx, wy])
            if len(pts) < 2:
                return None
            return {
                **_base("LWPOLYLINE", elev),
                "pts": pts,
                "closed": bool(e.closed),
            }

        if et == "POLYLINE":
            if getattr(e, "is_polygon_mesh", False) or getattr(e, "is_poly_face_mesh", False):
                return None
            is_3d = bool(getattr(e, "is_3d_polyline", False))
            ocs = e.ocs() if not is_3d else None
            flip_b = bool(ocs is not None and ocs.uz.z < 0.0)
            pts = []
            z0 = 0.0
            for idx, v in enumerate(e.vertices):
                loc = v.dxf.location
                if idx == 0:
                    z0 = float(loc.z)
                if ocs is not None and (abs(ocs.uz.x) > 1e-6 or abs(ocs.uz.y) > 1e-6 or abs(ocs.uz.z - 1.0) > 1e-6):
                    wp = ocs.to_wcs(loc)
                    wx, wy = float(wp.x), float(wp.y)
                else:
                    wx, wy = float(loc.x), float(loc.y)
                b = float(v.dxf.get("bulge", 0.0) or 0.0)
                if flip_b:
                    b = -b
                if abs(b) > 1e-9:
                    pts.append([wx, wy, b])
                else:
                    pts.append([wx, wy])
            if len(pts) < 2:
                return None
            return {
                **_base("LWPOLYLINE", z0),
                "pts": pts,
                "closed": bool(e.is_closed),
            }

        if et == "CIRCLE":
            ocs = e.ocs()
            c = ocs.to_wcs(e.dxf.center) if abs(ocs.uz.z - 1.0) > 1e-6 or abs(ocs.uz.x) > 1e-6 or abs(ocs.uz.y) > 1e-6 else e.dxf.center
            r = abs(float(e.dxf.radius or 0.0))
            if r <= 0.0:
                return None
            return {**_base("CIRCLE", float(c.z)), "cx": float(c.x), "cy": float(c.y), "r": r}

        if et == "ARC":
            ocs = e.ocs()
            c_o = Vec3(e.dxf.center)
            r = abs(float(e.dxf.radius or 0.0))
            if r <= 0.0:
                return None
            sa_deg = float(e.dxf.start_angle)
            ea_deg = float(e.dxf.end_angle)
            if abs(ocs.uz.x) <= 1e-6 and abs(ocs.uz.y) <= 1e-6 and abs(ocs.uz.z - 1.0) <= 1e-6:
                cx, cy, cz = float(c_o.x), float(c_o.y), float(c_o.z)
                sa = math.radians(sa_deg) % (2.0 * math.pi)
                ea = math.radians(ea_deg) % (2.0 * math.pi)
            else:
                cw = ocs.to_wcs(c_o)
                cx, cy, cz = float(cw.x), float(cw.y), float(cw.z)
                sp = ocs.to_wcs(c_o + Vec3.from_deg_angle(sa_deg, r))
                ep = ocs.to_wcs(c_o + Vec3.from_deg_angle(ea_deg, r))
                a1 = math.atan2(sp.y - cy, sp.x - cx) % (2.0 * math.pi)
                a2 = math.atan2(ep.y - cy, ep.x - cx) % (2.0 * math.pi)
                sa, ea = (a2, a1) if ocs.uz.z < 0 else (a1, a2)
            return {**_base("ARC", cz), "cx": cx, "cy": cy, "r": r, "startAngle": sa, "endAngle": ea}

        if et == "ELLIPSE":
            c = e.dxf.center
            ma = e.dxf.major_axis
            ratio = abs(float(e.dxf.ratio or 1.0))
            sp = float(e.dxf.get("start_param", 0.0) or 0.0)
            ep = float(e.dxf.get("end_param", 2.0 * math.pi) or 2.0 * math.pi)
            ext = e.dxf.get("extrusion", (0.0, 0.0, 1.0))
            if float(ext[2]) < 0.0:
                sp, ep = -ep, -sp
            return {
                **_base("ELLIPSE", float(c.z)),
                "cx": float(c.x),
                "cy": float(c.y),
                "mx": float(ma.x),
                "my": float(ma.y),
                "ratio": max(1e-6, min(1.0, ratio)),
                "startParam": sp,
                "endParam": ep,
            }

        if et == "SPLINE":
            cpts = [[float(p[0]), float(p[1])] for p in e.control_points]
            if not cpts and len(e.fit_points) >= 2:
                try:
                    tool = e.construction_tool()
                    cpts = [[float(p[0]), float(p[1])] for p in tool.control_points]
                except Exception:  # noqa: BLE001
                    cpts = [[float(p[0]), float(p[1])] for p in e.fit_points]
            deg = int(e.dxf.get("degree", 3) or 3)
            closed = bool(e.closed)
            flat_d = max(1e-4, span_hint / 600.0)
            try:
                sampled = [[float(p.x), float(p.y)] for p in e.flattening(distance=flat_d)]
            except Exception:  # noqa: BLE001
                sampled = list(cpts)
            if not sampled and not cpts:
                return None
            return {
                **_base("SPLINE", 0.0),
                "controlPts": cpts or sampled,
                "degree": deg,
                "closed": closed,
                "sampled": sampled or cpts,
            }

        if et == "HATCH":
            ocs = e.ocs()
            elev = float(e.dxf.elevation.z) if hasattr(e.dxf, "elevation") else 0.0
            non_trivial_ocs = abs(ocs.uz.x) > 1e-6 or abs(ocs.uz.y) > 1e-6 or abs(ocs.uz.z - 1.0) > 1e-6
            flip_b = ocs.uz.z < 0.0
            loops: list[list[list[float]]] = []
            for path in e.paths:
                if hasattr(path, "vertices"):
                    lp: list[list[float]] = []
                    for x, y, b in path.vertices:
                        if non_trivial_ocs:
                            wp = ocs.to_wcs(Vec3(float(x), float(y), elev))
                            wx, wy = float(wp.x), float(wp.y)
                        else:
                            wx, wy = float(x), float(y)
                        bulge = -float(b) if flip_b else float(b)
                        if abs(bulge) > 1e-9:
                            lp.append([wx, wy, bulge])
                        else:
                            lp.append([wx, wy])
                    if len(lp) >= 2:
                        loops.append(lp)
                else:
                    # EdgePath: flatten smoothly into polyline loop
                    try:
                        from ezdxf.path import make_path
                        p_obj = make_path(e)
                        for sub in p_obj.sub_paths() if p_obj.has_sub_paths else [p_obj]:
                            pts_f = [[float(v.x), float(v.y)] for v in sub.flattening(distance=max(1e-4, span_hint / 600.0))]
                            if len(pts_f) >= 3:
                                loops.append(pts_f)
                        break
                    except Exception:  # noqa: BLE001
                        pts_e: list[list[float]] = []
                        for edge in getattr(path, "edges", ()):
                            if hasattr(edge, "start"):
                                s = edge.start
                                pts_e.append([float(s[0]), float(s[1])])
                        if len(pts_e) >= 3:
                            loops.append(pts_e)
            if not loops:
                return None
            solid = bool(e.dxf.get("solid_fill", 1))
            return {
                **_base("HATCH", elev),
                "loops": loops,
                "solid": solid,
                "pattern": str(e.dxf.get("pattern_name") or ("SOLID" if solid else "ANSI31")),
                "scale": float(e.dxf.get("pattern_scale", 1.0) or 1.0),
                "angle": float(e.dxf.get("pattern_angle", 0.0) or 0.0),
            }

        if et in ("SOLID", "TRACE", "3DFACE"):
            vkeys = ("vtx0", "vtx1", "vtx2", "vtx3")
            raw_v = [e.dxf.get(k) for k in vkeys if e.dxf.hasattr(k)]
            if len(raw_v) < 3:
                return None
            # DXF SOLID/TRACE orders vertices (0, 1, 3, 2)
            if et in ("SOLID", "TRACE") and len(raw_v) == 4:
                ordered = [raw_v[0], raw_v[1], raw_v[3], raw_v[2]]
            else:
                ordered = raw_v
            pts = [[float(v.x), float(v.y)] for v in ordered]
            # Dedupe closing repeat
            if len(pts) > 3 and math.hypot(pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1]) < 1e-9:
                pts.pop()
            if len(pts) < 3:
                return None
            return {
                **_base("HATCH", float(ordered[0].z)),
                "loops": [pts],
                "solid": True,
                "pattern": "SOLID",
                "scale": 1.0,
                "angle": 0.0,
            }

        if et == "TEXT":
            txt = str(e.dxf.get("text") or "")
            if not txt.strip():
                return None
            align_enum, p1, p2 = e.get_placement()
            halign = int(e.dxf.get("halign", 0) or 0)
            valign = int(e.dxf.get("valign", 0) or 0)
            pos = p2 if (p2 is not None and (halign != 0 or valign != 0)) else (p1 if p1 is not None else e.dxf.insert)
            return {
                **_base("TEXT", float(getattr(pos, "z", 0.0))),
                "x": float(pos.x),
                "y": float(pos.y),
                "text": txt,
                "height": max(1e-6, float(e.dxf.get("height", 2.5) or 2.5)),
                "rotation": float(e.dxf.get("rotation", 0.0) or 0.0),
                "align": getattr(align_enum, "name", str(align_enum)) or "LEFT",
                "width": float(e.dxf.get("width", 1.0) or 1.0),
                "style": str(e.dxf.get("style") or "Standard"),
            }

        if et == "MTEXT":
            txt = _dxf_text_plain(e)
            if not txt.strip():
                return None
            pos = e.dxf.insert
            try:
                rot = float(e.get_rotation())
            except Exception:  # noqa: BLE001
                rot = float(e.dxf.get("rotation", 0.0) or 0.0)
            try:
                ap = int(e.dxf.get("attachment_point", 1) or 1)
                ap_map = {
                    1: "TOP_LEFT", 2: "TOP_CENTER", 3: "TOP_RIGHT",
                    4: "MIDDLE_LEFT", 5: "MIDDLE_CENTER", 6: "MIDDLE_RIGHT",
                    7: "BOTTOM_LEFT", 8: "BOTTOM_CENTER", 9: "BOTTOM_RIGHT",
                }
                align_name = ap_map.get(ap, "TOP_LEFT")
            except Exception:  # noqa: BLE001
                align_name = "TOP_LEFT"
            return {
                **_base("MTEXT", float(pos.z)),
                "x": float(pos.x),
                "y": float(pos.y),
                "text": txt,
                "height": max(1e-6, float(e.dxf.get("char_height", 2.5) or 2.5)),
                "rotation": rot,
                "align": align_name,
                "width": float(e.dxf.get("width", 0.0) or 0.0),
                "style": str(e.dxf.get("style") or "Standard"),
            }

        if et == "DIMENSION":
            dt_code = int(e.dxf.get("dimtype", 0) or 0) & 7
            dt_map = {0: "linear", 1: "aligned", 2: "angular", 3: "diameter", 4: "radius", 5: "angular", 6: "linear"}
            dim_type = dt_map.get(dt_code, "linear")
            def_pt = e.dxf.get("defpoint") or Vec3(0, 0, 0)
            p1_v = e.dxf.get("defpoint2") or e.dxf.get("defpoint4") or def_pt
            p2_v = e.dxf.get("defpoint3") or e.dxf.get("defpoint5") or def_pt
            tpos_v = e.dxf.get("text_midpoint") or Vec3((p1_v.x + p2_v.x) * 0.5, (p1_v.y + p2_v.y) * 0.5, 0)
            p1 = [float(p1_v.x), float(p1_v.y)]
            p2 = [float(p2_v.x), float(p2_v.y)]
            def_pt_xy = [float(def_pt.x), float(def_pt.y)]
            text_pos = [float(tpos_v.x), float(tpos_v.y)]
            raw_override = e.dxf.get("text")
            text_override = str(raw_override) if raw_override not in (None, "", "<>") else None
            measured = float(e.dxf.get("actual_measurement") or 0.0)
            if measured <= 0.0 and dim_type in ("linear", "aligned"):
                measured = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            return {
                **_base("DIMENSION", float(def_pt.z)),
                "dimType": dim_type,
                "p1": p1,
                "p2": p2,
                "defPt": def_pt_xy,
                "textPos": text_pos,
                "textOverride": text_override,
                "measured": float(measured),
            }

        if et == "INSERT":
            bname = str(e.dxf.get("name") or "")
            if not bname:
                return None
            ip = e.dxf.insert
            attribs: dict[str, str] = {}
            for att in getattr(e, "attribs", ()) or ():
                tag = str(att.dxf.get("tag") or "").strip()
                val = str(att.dxf.get("text") or "")
                if tag:
                    attribs[tag] = val
            return {
                **_base("INSERT", float(ip.z)),
                "block": bname,
                "x": float(ip.x),
                "y": float(ip.y),
                "sx": float(e.dxf.get("xscale", 1.0) or 1.0),
                "sy": float(e.dxf.get("yscale", 1.0) or 1.0),
                "rotation": float(e.dxf.get("rotation", 0.0) or 0.0),
                "attribs": attribs,
            }
    except Exception:  # noqa: BLE001 - malformed individual entity never aborts sheet parse
        return None
    return None


def _extract_layers(doc, extra_names: list[str]) -> list[dict[str, Any]]:
    layers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for lay in doc.layers:
        name = str(lay.dxf.name)
        seen.add(name)
        raw_color = int(lay.dxf.get("color", 7) or 7)
        aci = abs(raw_color) if raw_color != 0 else 7
        tc = _hex_from_truecolor(lay.dxf.get("true_color"))
        lt = str(lay.dxf.get("linetype") or "CONTINUOUS")
        lw = _lineweight_mm(lay.dxf.get("lineweight"), default=0.25)
        layers.append({
            "name": name,
            "aci": aci,
            "color": tc,
            "linetype": lt,
            "lineweight_mm": lw if lw is not None else 0.25,
            "on": bool(lay.is_on()),
            "frozen": bool(lay.is_frozen()),
            "locked": bool(lay.is_locked()),
            "is_base": True,
        })
    for nm in extra_names:
        if nm and nm not in seen:
            seen.add(nm)
            layers.append({
                "name": nm,
                "aci": 7,
                "color": None,
                "linetype": "CONTINUOUS",
                "lineweight_mm": 0.25,
                "on": True,
                "frozen": False,
                "locked": False,
                "is_base": True,
            })
    return layers


def _extract_blocks(doc, *, span_hint: float = 1000.0) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Extract all non-layout blocks + memoized expanded entity counts for block-bomb guarding."""
    raw_blocks: dict[str, dict[str, Any]] = {}
    for blk in doc.blocks:
        bname = str(blk.name)
        if bname.startswith(("*Model_Space", "*Paper_Space")):
            continue
        bp = blk.base_point
        ents: list[dict[str, Any]] = []
        seq = 1
        for e in blk:
            parsed = _extract_ezdxf_entity(e, id_prefix=f"blk_{bname}", seq=seq, span_hint=span_hint)
            if parsed is not None:
                ents.append(parsed)
                seq += 1
        raw_blocks[bname] = {
            "base": [float(bp.x), float(bp.y)],
            "entities": ents,
        }

    # Memoized recursive expanded entity count (cycle-safe)
    memo: dict[str, int] = {}
    visiting: set[str] = set()
    cap_sentinel = 10_000_000_000

    def _expanded_count(bname: str) -> int:
        if bname in memo:
            return memo[bname]
        if bname in visiting:
            return 1
        blk = raw_blocks.get(bname)
        if blk is None:
            return 1
        visiting.add(bname)
        total = 0
        for ent in blk["entities"]:
            if ent["type"] == "INSERT":
                total += _expanded_count(ent["block"])
            else:
                total += 1
            if total > cap_sentinel:
                total = cap_sentinel
                break
        visiting.remove(bname)
        memo[bname] = total
        return total

    counts = {bn: _expanded_count(bn) for bn in raw_blocks}
    return raw_blocks, counts


def _collect_referenced_blocks(entities: list[dict[str, Any]], all_blocks: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    used: dict[str, dict[str, Any]] = {}
    stack = [ent["block"] for ent in entities if ent.get("type") == "INSERT"]
    while stack:
        bn = stack.pop()
        if bn in used:
            continue
        blk = all_blocks.get(bn)
        if blk is None:
            continue
        used[bn] = blk
        for ce in blk.get("entities") or []:
            if ce.get("type") == "INSERT" and ce["block"] not in used:
                stack.append(ce["block"])
    return used


def _entity_expanded_cost(ent: dict[str, Any], block_counts: dict[str, int]) -> int:
    if ent.get("type") == "INSERT":
        return max(1, int(block_counts.get(ent["block"], 1)))
    return 1


def _trim_scene_outliers(
    entities: list[dict[str, Any]],
    blocks: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """Trim stray faraway outliers (>5x core, or >20x core on small/single-axis scenes)."""
    if not entities:
        return entities, _compute_extents(entities, blocks)
    cache: dict[str, tuple[float, float, float, float] | None] = {}
    bbs: list[tuple[dict[str, Any], tuple[float, float, float, float]]] = []
    xs: list[float] = []
    ys: list[float] = []
    for ent in entities:
        bb = _entity_bbox_local(ent, blocks, _blk_cache=cache)
        if bb is None:
            continue
        bbs.append((ent, bb))
        xs.extend((bb[0], bb[2]))
        ys.extend((bb[1], bb[3]))
    if len(bbs) < 4:
        return entities, _compute_extents(entities, blocks)
    full_x0, full_x1 = min(xs), max(xs)
    full_y0, full_y1 = min(ys), max(ys)
    full_w = max(1e-9, full_x1 - full_x0)
    full_h = max(1e-9, full_y1 - full_y0)

    if len(xs) >= 40:
        xs_s = sorted(xs)
        ys_s = sorted(ys)
        n = len(xs_s)
        i0 = min(n - 1, max(0, int(0.02 * (n - 1))))
        i1 = min(n - 1, max(i0, int(0.98 * (n - 1))))
        qx0, qx1 = xs_s[i0], xs_s[i1]
        qy0, qy1 = ys_s[i0], ys_s[i1]
        cw, ch = qx1 - qx0, qy1 - qy0
        if cw > 0 and ch > 0 and cw < 0.20 * full_w and ch < 0.20 * full_h:
            pad = 0.15 * max(cw, ch)
            px0, py0, px1, py1 = qx0 - pad, qy0 - pad, qx1 + pad, qy1 + pad
            kept = [
                ent for ent, bb in bbs
                if not (bb[2] < px0 or bb[0] > px1 or bb[3] < py0 or bb[1] > py1)
            ]
            if kept:
                return kept, _compute_extents(kept, blocks)

    # Robust core check for smaller (<20 entities) or single-axis (>20x) outliers
    mids_x = sorted((bb[0] + bb[2]) * 0.5 for _, bb in bbs)
    mids_y = sorted((bb[1] + bb[3]) * 0.5 for _, bb in bbs)
    med_x = mids_x[len(mids_x) // 2]
    med_y = mids_y[len(mids_y) // 2]
    by_dist = sorted(
        bbs,
        key=lambda item: max(abs((item[1][0] + item[1][2]) * 0.5 - med_x), abs((item[1][1] + item[1][3]) * 0.5 - med_y)),
    )
    k = max(3, len(bbs) - max(1, len(bbs) // 5))
    core_bbs = [bb for _, bb in by_dist[:k]]
    qx0 = min(bb[0] for bb in core_bbs)
    qx1 = max(bb[2] for bb in core_bbs)
    qy0 = min(bb[1] for bb in core_bbs)
    qy1 = max(bb[3] for bb in core_bbs)
    cw, ch = qx1 - qx0, qy1 - qy0
    if not ((cw > 0 or ch > 0) and (cw < 0.05 * full_w or ch < 0.05 * full_h)):
        return entities, {"minX": full_x0, "minY": full_y0, "maxX": full_x1, "maxY": full_y1}

    pad = max(1.0, 0.25 * max(cw, ch))
    px0, py0, px1, py1 = qx0 - pad, qy0 - pad, qx1 + pad, qy1 + pad
    kept = [
        ent for ent, bb in bbs
        if not (bb[2] < px0 or bb[0] > px1 or bb[3] < py0 or bb[1] > py1)
    ]
    if not kept:
        return entities, {"minX": full_x0, "minY": full_y0, "maxX": full_x1, "maxY": full_y1}
    return kept, _compute_extents(kept, blocks)


def _parse_dim_text_meters(raw_text: str) -> tuple[float | None, str]:
    """Parse DIMENSION display/override text into (value_in_meters_or_raw, unit_tag)."""
    s = str(raw_text or "").strip()
    if not s or "<>" in s:
        return None, ""
    clean = re.sub(r"\{\\[^;]*;|\\[A-Za-z][^;]*;|[{}]", "", s)
    clean = re.sub(r"\\S[^;]*;", "", clean).strip()
    # Imperial feet-inches: e.g. 10'-6", 12'-0", 10' 6"
    m_imp = re.search(r"(\d+(?:\.\d+)?)\s*['’]\s*-?\s*(\d+(?:\.\d+)?)\s*[\"”]?", clean)
    if m_imp:
        ft = float(m_imp.group(1)) + float(m_imp.group(2)) / 12.0
        return ft * 0.3048, "ft"
    m_ft = re.search(r"(\d+(?:\.\d+)?)\s*(?:['’]|\bft\b|\bfeet\b)", clean, re.I)
    if m_ft:
        return float(m_ft.group(1)) * 0.3048, "ft"
    m_in = re.search(r"(\d+(?:\.\d+)?)\s*(?:[\"”]|\bin\b|\binch(?:es)?\b)", clean, re.I)
    if m_in:
        return float(m_in.group(1)) * 0.0254, "in"

    m_num = re.search(r"(?<![A-Za-z0-9.])(\d{1,7}(?:[.,]\d{1,4})?)(?![A-Za-z0-9.])", clean)
    if not m_num:
        return None, ""
    try:
        val = float(m_num.group(1).replace(",", ""))
    except ValueError:
        return None, ""
    if val <= 0:
        return None, ""
    low = clean.lower()
    if "mm" in low:
        return val / 1000.0, "mm"
    if "cm" in low:
        return val / 100.0, "cm"
    if re.search(r"\bm\b", low):
        return val, "m"
    return val, "raw"


def _verify_units(
    insunits_code: int,
    dim_entities: list[dict[str, Any]],
    span: float,
    split_mode: str,
    *,
    vp_ratio: float | None = None,
    scale_hint: str | None = None,
    paper_scale_ratio: float | None = None,
    detail_regions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Cross-check $INSUNITS with DIMENSION texts vs geometric distance."""
    explicit_votes: dict[str, int] = {}
    raw_matches_unit = False
    raw_mags: list[float] = []

    base_code = INSUNITS_TO_CODE.get(insunits_code)
    if insunits_code in _EXOTIC_INSUNITS_SCALE:
        base_code = _EXOTIC_INSUNITS_SCALE[insunits_code][0]

    for dm in dim_entities:
        if dm.get("dimType") == "angular":
            continue
        p1, p2 = dm.get("p1"), dm.get("p2")
        geom_dist = 0.0
        if isinstance(p1, (list, tuple)) and isinstance(p2, (list, tuple)) and len(p1) >= 2 and len(p2) >= 2:
            geom_dist = math.hypot(float(p2[0]) - float(p1[0]), float(p2[1]) - float(p1[1]))
        if geom_dist <= 1e-6:
            geom_dist = float(dm.get("measured") or 0.0)
        if geom_dist <= 1e-6:
            continue

        raw_mags.append(geom_dist)
        override = dm.get("textOverride")
        if not override:
            continue
        parsed_val, tag = _parse_dim_text_meters(override)
        if parsed_val is None:
            continue
        if tag in ("mm", "cm", "m", "in", "ft"):
            implied_mpu = parsed_val / geom_dist
            best_c = min(UNIT_METERS.items(), key=lambda kv: abs(implied_mpu - kv[1]) / kv[1])
            if abs(implied_mpu - best_c[1]) / best_c[1] <= 0.08:
                explicit_votes[best_c[0]] = explicit_votes.get(best_c[0], 0) + 2
        elif tag == "raw":
            ratio = parsed_val / geom_dist
            if 0.95 <= ratio <= 1.05:
                raw_matches_unit = True
                if base_code in ("mm", "cm", "in", "ft"):
                    explicit_votes[base_code] = explicit_votes.get(base_code, 0) + 1
                elif base_code == "m":
                    if parsed_val >= 1000.0:
                        explicit_votes["mm"] = explicit_votes.get("mm", 0) + 1
                    else:
                        explicit_votes["m"] = explicit_votes.get("m", 0) + 1
                elif parsed_val >= 400.0:
                    explicit_votes["mm"] = explicit_votes.get("mm", 0) + 1
                elif 0.5 <= parsed_val <= 80.0:
                    explicit_votes["m"] = explicit_votes.get("m", 0) + 1
            elif 950.0 <= ratio <= 1050.0:
                # e.g. geom_dist = 6.0 (m), text = "6000" (mm)
                explicit_votes["m"] = explicit_votes.get("m", 0) + 1
            elif 0.00095 <= ratio <= 0.00105:
                # e.g. geom_dist = 6000 (mm), text = "6.0" (m)
                explicit_votes["mm"] = explicit_votes.get("mm", 0) + 1
            elif 11.4 <= ratio <= 12.6:
                explicit_votes["ft"] = explicit_votes.get("ft", 0) + 1
            elif 0.079 <= ratio <= 0.088:
                explicit_votes["in"] = explicit_votes.get("in", 0) + 1

    sorted_votes = [k for k, _v in sorted(explicit_votes.items(), key=lambda kv: -kv[1])]

    if base_code is not None:
        # $INSUNITS explicitly specified
        if sorted_votes and sorted_votes[0] != base_code:
            # Conflict between $INSUNITS and DIMENSION measurements!
            suggested = []
            for c in [*sorted_votes, base_code, "mm", "m", "ft"]:
                if c not in suggested:
                    suggested.append(c)
            return {
                "insunits": insunits_code,
                "code": base_code,
                "meters_per_unit": UNIT_METERS[base_code],
                "verified": False,
                "verification_source": "insunits",
                "needs_verification": True,
                "suggested_codes": suggested[:4],
                "scale_hint": scale_hint,
                "paper_scale_ratio": paper_scale_ratio,
                "detail_regions": list(detail_regions or []),
            }
        if sorted_votes and sorted_votes[0] == base_code or (raw_matches_unit and dim_entities):
            src = "dimension_match"
        elif vp_ratio is not None:
            src = "viewport"
        else:
            src = "insunits"
        return {
            "insunits": insunits_code,
            "code": base_code,
            "meters_per_unit": UNIT_METERS[base_code],
            "verified": True,
            "verification_source": src,
            "needs_verification": False,
            "suggested_codes": [base_code],
            "scale_hint": scale_hint,
            "paper_scale_ratio": paper_scale_ratio,
            "detail_regions": list(detail_regions or []),
        }

    # $INSUNITS == 0 (unitless) or unknown: infer best guess, always flag needs_verification=True
    if sorted_votes:
        inferred = sorted_votes[0]
        src = "dimension_match"
    elif raw_mags:
        med = median(raw_mags)
        inferred = "mm" if med >= 400.0 else ("m" if med <= 80.0 else "mm")
        src = "dimension_match"
    elif split_mode == "model_frames" or span >= 12000.0:
        inferred = "mm"
        src = "default"
    elif 0.5 <= span <= 200.0:
        inferred = "m"
        src = "default"
    else:
        inferred = "mm"
        src = "default"

    suggested = [inferred]
    for c in (*sorted_votes, "mm", "m", "ft", "cm", "in"):
        if c not in suggested:
            suggested.append(c)
    return {
        "insunits": insunits_code,
        "code": inferred,
        "meters_per_unit": UNIT_METERS[inferred],
        "verified": False,
        "verification_source": src,
        "needs_verification": True,
        "suggested_codes": suggested[:4],
        "scale_hint": scale_hint,
        "paper_scale_ratio": paper_scale_ratio,
        "detail_regions": list(detail_regions or []),
    }


def _default_grid_spacing(units_code: str, span: float) -> float:
    if units_code == "mm":
        return 1000.0 if span >= 5000.0 else 100.0
    if units_code == "cm":
        return 100.0 if span >= 500.0 else 10.0
    if units_code == "m":
        return 1.0 if span >= 5.0 else 0.1
    if units_code == "ft":
        return 1.0 if span >= 10.0 else 0.5
    if units_code == "in":
        return 12.0 if span >= 120.0 else 1.0
    return max(1.0, round(span / 50.0, 2))


def _compute_viewport(
    frame: dict[str, float],
    meters_per_unit: float,
    *,
    logical_w_hint: float | None = None,
) -> dict[str, float]:
    fw = max(1e-6, float(frame["maxX"]) - float(frame["minX"]))
    fh = max(1e-6, float(frame["maxY"]) - float(frame["minY"]))
    if logical_w_hint is not None and logical_w_hint > 0:
        lw = float(logical_w_hint)
        lh = lw * (fh / fw)
        long_side = max(lw, lh)
        if long_side > 8192.0:
            s = 8192.0 / long_side
            lw *= s
            lh *= s
        elif long_side < 640.0:
            s = 640.0 / long_side
            lw *= s
            lh *= s
    else:
        long_side = float(cad_to_pdf.MODEL_SHEET_IN * 72.0 * PX_PER_PT)  # 5184.0
        if fw >= fh:
            lw = long_side
            lh = long_side * (fh / fw)
        else:
            lh = long_side
            lw = long_side * (fw / fh)
    upp = fw * meters_per_unit * FEET_PER_METER / lw
    return {
        "logical_w": round(lw, 6),
        "logical_h": round(lh, 6),
        "units_per_px": round(upp, 12),
    }


def _entities_to_frame_proxy(entities: list[dict[str, Any]], blocks: dict[str, dict[str, Any]]):
    """Build lightweight (rec_proxy, texts_proxy) for cad_sheets.detect_model_frames."""
    lines: list[tuple[float, list[tuple[float, float]], str]] = []
    fills: list[tuple[list[list[tuple[float, float]]], str]] = []
    texts: list[dict[str, Any]] = []

    def _emit_ent(ent: dict[str, Any], mat: tuple[float, float, float, float, float, float] | None = None, depth: int = 0) -> None:
        e = _transform_entity(ent, mat) if mat is not None else ent
        et = e.get("type")
        lay = str(e.get("layer") or "0")
        if et == "LINE":
            lines.append((0.25, [(e["x1"], e["y1"]), (e["x2"], e["y2"])], lay))
        elif et == "LWPOLYLINE":
            pts = _sample_lwpoly_pts(e.get("pts") or [], bool(e.get("closed")))
            if bool(e.get("closed")) and len(pts) >= 3:
                pts = [*pts, pts[0]]
            if len(pts) >= 2:
                lines.append((0.25, pts, lay))
        elif et == "CIRCLE":
            pts = _sample_arc_pts(e["cx"], e["cy"], e["r"], 0.0, 2.0 * math.pi, steps=24)
            lines.append((0.25, pts, lay))
        elif et == "ARC":
            pts = _sample_arc_pts(e["cx"], e["cy"], e["r"], e["startAngle"], e["endAngle"], steps=24)
            lines.append((0.25, pts, lay))
        elif et in ("TEXT", "MTEXT"):
            h = max(1e-6, float(e.get("height") or 1.0))
            txt = str(e.get("text") or "")
            ang = math.radians(float(e.get("rotation") or 0.0))
            ca, sa = math.cos(ang), math.sin(ang)
            texts.append({
                "m": [ca, sa, -sa, ca, float(e["x"]), float(e["y"])],
                "cap": h,
                "width": max(h, len(txt) * h * 0.6),
                "text": txt,
                "layer": lay,
            })
        elif et == "HATCH":
            rings = [_sample_lwpoly_pts(lp, True) for lp in (e.get("loops") or [])]
            rings = [r for r in rings if len(r) >= 3]
            if rings:
                fills.append((rings, lay))
        elif et == "INSERT":
            attribs = e.get("attribs") or {}
            if isinstance(attribs, dict):
                ax, ay = float(e.get("x") or 0.0), float(e.get("y") or 0.0)
                ah = max(1.0, abs(float(e.get("sy") or 1.0)) * 2.5)
                for aval in attribs.values():
                    sval = str(aval or "").strip()
                    if sval:
                        texts.append({
                            "m": [1.0, 0.0, 0.0, 1.0, ax, ay],
                            "cap": ah,
                            "width": max(ah, len(sval) * ah * 0.6),
                            "text": sval,
                            "layer": lay,
                        })
            if depth < 2:
                blk = blocks.get(e["block"])
                if blk is not None:
                    base = blk.get("base") or [0.0, 0.0]
                    ox, oy = float(base[0]), float(base[1])
                    sx, sy = float(e.get("sx") or 1.0), float(e.get("sy") or 1.0)
                    rot = math.radians(float(e.get("rotation") or 0.0))
                    ca, sa = math.cos(rot), math.sin(rot)
                    # Combine block offset and insert TRS
                    m_a = ca * sx
                    m_b = sa * sx
                    m_c = -sa * sy
                    m_d = ca * sy
                    m_tx = float(e["x"]) - (m_a * ox + m_c * oy)
                    m_ty = float(e["y"]) - (m_b * ox + m_d * oy)
                    for ce in (blk.get("entities") or [])[:40]:
                        _emit_ent(ce, (m_a, m_b, m_c, m_d, m_tx, m_ty), depth + 1)

    for ent in entities:
        _emit_ent(ent)
    return SimpleNamespace(lines=lines, fills=fills), texts


def _partition_entities_by_frames(
    entities: list[dict[str, Any]],
    blocks: dict[str, dict[str, Any]],
    frames: list[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    n = len(frames)
    buckets: list[list[dict[str, Any]]] = [[] for _ in range(n)]
    if n == 0:
        return buckets
    frame_boxes = []
    for idx, fr in enumerate(frames):
        fx0, fy0, fx1, fy1 = fr["bbox"]
        pad = 0.01 * max(fx1 - fx0, fy1 - fy0, 1e-6)
        frame_boxes.append((fx0 - pad, fy0 - pad, fx1 + pad, fy1 + pad, idx))
    sorted_frames = sorted(frame_boxes, key=lambda b: b[0])
    cache: dict[str, tuple[float, float, float, float] | None] = {}
    for ent in entities:
        bb = _entity_bbox_local(ent, blocks, _blk_cache=cache)
        if bb is None:
            continue
        ex0, ey0, ex1, ey1 = bb
        for xlo, ylo, xhi, yhi, idx in sorted_frames:
            if xlo > ex1:
                break
            if xhi < ex0 or yhi < ey0 or ylo > ey1:
                continue
            buckets[idx].append(ent)
    return buckets


def _clip_or_filter_entity_to_box(
    ent: dict[str, Any],
    blocks: dict[str, dict[str, Any]],
    bx0: float,
    by0: float,
    bx1: float,
    by1: float,
) -> dict[str, Any] | None:
    """Clip LINE / simple LWPOLYLINE to viewport box, or filter by bbox intersection."""
    pad = 0.01 * max(bx1 - bx0, by1 - by0, 1e-6)
    et = ent.get("type")
    if et == "LINE":
        clipped = _clip_segment_box(
            float(ent["x1"]), float(ent["y1"]), float(ent["x2"]), float(ent["y2"]),
            bx0 - pad, by0 - pad, bx1 + pad, by1 + pad,
        )
        if clipped is None:
            return None
        out = dict(ent)
        out["x1"], out["y1"], out["x2"], out["y2"] = clipped
        return out
    bb = _entity_bbox_local(ent, blocks)
    if bb is None:
        return None
    if bb[2] < bx0 - pad or bb[0] > bx1 + pad or bb[3] < by0 - pad or bb[1] > by1 + pad:
        return None
    return ent


def _load_ezdxf_from_bytes(dxf_bytes: bytes) -> tuple[Any, int]:
    """Load DXF from bytes with ezdxf + recover fallback."""
    recovered = 0
    with tempfile.NamedTemporaryFile(suffix=".dxf", delete=False) as tmp:
        tmp.write(dxf_bytes)
        tmp_path = Path(tmp.name)
    try:
        try:
            doc = ezdxf.readfile(str(tmp_path))
        except Exception:  # noqa: BLE001
            doc, auditor = recover.readfile(str(tmp_path))
            recovered = len(auditor.errors)
        return doc, recovered
    finally:
        tmp_path.unlink(missing_ok=True)


def parse_dxf_to_scenes(
    dxf_bytes: bytes,
    filename: str = "drawing.dxf",
    *,
    max_entities: int = 0,
    progress_file: str | Path | None = None,
    preview_dir: str | Path | None = None,
    explicit_norm_frames: list[list[float]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse raw DXF bytes into canonical ``ibk-cad-scene/1`` sheet dicts + report metadata."""
    progress_path = Path(progress_file) if progress_file else None
    preview_path = Path(preview_dir) if preview_dir else None

    progress_state: dict[str, Any] = {
        "stage": "reading_cad",
        "pct_inner": 0.05,
        "message": "Reading CAD entities...",
        "sheets_done": 0,
        "sheets_total": 0,
        "current_sheet": "",
        "sheets": [],
    }
    _write_progress(progress_path, progress_state)

    doc, recovered = _load_ezdxf_from_bytes(dxf_bytes)
    cad_to_pdf.unwrap_degenerate_mtext(doc)

    insunits_code = int(doc.header.get("$INSUNITS", 0) or 0)
    exotic_scale = 1.0
    if insunits_code in _EXOTIC_INSUNITS_SCALE:
        exotic_scale = _EXOTIC_INSUNITS_SCALE[insunits_code][1]

    span_hint = 50000.0 if insunits_code == 4 else 100.0
    try:
        extmin = doc.header.get("$EXTMIN")
        extmax = doc.header.get("$EXTMAX")
        if extmin is not None and extmax is not None:
            dx = float(extmax[0]) - float(extmin[0])
            dy = float(extmax[1]) - float(extmin[1])
            if 0.01 < dx < 1e9 and 0.01 < dy < 1e9:
                span_hint = max(dx, dy)
    except Exception:  # noqa: BLE001
        pass

    all_blocks, block_counts = _extract_blocks(doc, span_hint=span_hint)

    # Discover layouts (real paper space tabs vs model space)
    selected_layouts, split_mode = cad_to_pdf.sheets_of(doc)
    layout_total = len(selected_layouts)
    progress_state.update({
        "stage": "detecting_sheets",
        "pct_inner": 0.25,
        "message": "Detecting drawing sheets...",
        "sheets_total": layout_total if split_mode == "paper_space" else 0,
    })
    _write_progress(progress_path, progress_state)

    # Extract Model Space entities once (used for model space sheets AND Paper Space VIEWPORTs)
    msp = doc.modelspace()
    msp_entities: list[dict[str, Any]] = []
    msp_cost = 0
    for seq_idx, e in enumerate(msp, 1):
        ent = _extract_ezdxf_entity(e, id_prefix="m", seq=seq_idx, span_hint=span_hint)
        if ent is None:
            continue
        if exotic_scale != 1.0:
            ent = _transform_entity(ent, (exotic_scale, 0.0, 0.0, exotic_scale, 0.0, 0.0))
        msp_cost += _entity_expanded_cost(ent, block_counts)
        if max_entities and msp_cost > max_entities:
            raise TooComplex(f"the drawing is too complex: more than {max_entities:,} CAD entities")
        msp_entities.append(ent)

    all_block_scaled = all_blocks
    if exotic_scale != 1.0:
        all_block_scaled = {
            bn: {
                "base": [b["base"][0] * exotic_scale, b["base"][1] * exotic_scale],
                "entities": [_transform_entity(ce, (exotic_scale, 0.0, 0.0, exotic_scale, 0.0, 0.0)) for ce in b["entities"]],
            }
            for bn, b in all_blocks.items()
        }

    scenes: list[dict[str, Any]] = []
    cad_index_titles: dict[str, str] = {}
    stem = Path(filename).stem or "drawing"
    cad_name = f"{stem}.cad"

    def _record_scene_progress(scene: dict[str, Any], total_est: int) -> None:
        page_num = len(scenes)
        prev_file = None
        if preview_path is not None:
            try:
                preview_path.mkdir(parents=True, exist_ok=True)
                webp_bytes = render_cad_scene_image(scene, width=2400, dark=False, fmt="WEBP")
                fname = f"sheet_{page_num:03d}.webp"
                _atomic_write_bytes(preview_path / fname, webp_bytes)
                prev_file = fname
            except Exception:  # noqa: BLE001
                prev_file = None

        fw = max(1e-6, scene["frame"]["maxX"] - scene["frame"]["minX"])
        fh = max(1e-6, scene["frame"]["maxY"] - scene["frame"]["minY"])
        m_per_u = float(scene["units"]["meters_per_unit"])
        w_in = round(fw * m_per_u / 0.0254, 2)
        h_in = round(fh * m_per_u / 0.0254, 2)
        tot = max(page_num, int(total_est or 0))
        progress_state["sheets"].append({
            "page": page_num,
            "layout": scene["layout"],
            "sheet_no": scene["sheet_no"],
            "sheet_title": scene["sheet_title"],
            "width_in": w_in,
            "height_in": h_in,
            **({"preview_file": prev_file} if prev_file else {}),
        })
        progress_state.update({
            "stage": "rendering_sheets",
            "pct_inner": 0.30 + 0.62 * (page_num / max(1, tot)),
            "message": f"Parsed {page_num} of {tot} sheet{'s' if tot != 1 else ''}",
            "sheets_done": page_num,
            "sheets_total": tot,
            "current_sheet": str(scene["sheet_no"] or scene["layout"] or f"Sheet {page_num}"),
        })
        _write_progress(progress_path, progress_state)

    def _build_scene(
        *,
        page_num: int,
        layout_name: str,
        sheet_no: str,
        sheet_title: str,
        entities: list[dict[str, Any]],
        frame_dict: dict[str, float],
        extents_dict: dict[str, float],
        units_dict: dict[str, Any],
        logical_w_hint: float | None = None,
    ) -> dict[str, Any]:
        used_blocks = _collect_referenced_blocks(entities, all_block_scaled)
        referenced_layers = [e["layer"] for e in entities]
        for b in used_blocks.values():
            referenced_layers.extend(ce["layer"] for ce in b.get("entities") or [])
        layers = _extract_layers(doc, referenced_layers)
        vp = _compute_viewport(frame_dict, float(units_dict["meters_per_unit"]), logical_w_hint=logical_w_hint)
        span_w = max(1e-6, frame_dict["maxX"] - frame_dict["minX"], frame_dict["maxY"] - frame_dict["minY"])
        grid_sp = _default_grid_spacing(units_dict["code"], span_w)
        sheet_id = cad_name if page_num == 1 else f"{cad_name}#{page_num}"
        return {
            "schema": SCHEMA_SCENE,
            "sheet_id": sheet_id,
            "page": page_num,
            "rev": 1,
            "layout": layout_name,
            "sheet_no": sheet_no,
            "sheet_title": sheet_title,
            "units": units_dict,
            "extents": extents_dict,
            "frame": frame_dict,
            "wcs_origin": {"x": 0.0, "y": 0.0, "rotation_deg": 0.0},
            "viewport": vp,
            "grid": {"spacing": grid_sp, "major_every": 5, "visible": True},
            "layers": layers,
            "blocks": used_blocks,
            "entities": entities,
        }

    for lay in selected_layouts:
        if lay.name == "Model":
            if not msp_entities:
                continue
            rec_proxy, text_proxy = _entities_to_frame_proxy(msp_entities, all_block_scaled)
            frames: list[dict[str, Any]] = []
            if explicit_norm_frames and len(explicit_norm_frames) >= 2:
                ext_all = _compute_extents(msp_entities, all_block_scaled)
                ax0, ay0, ax1, ay1 = ext_all["minX"], ext_all["minY"], ext_all["maxX"], ext_all["maxY"]
                aw, ah = max(1e-6, ax1 - ax0), max(1e-6, ay1 - ay0)
                for idx, nf in enumerate(explicit_norm_frames):
                    if len(nf) != 4:
                        continue
                    nx0, ny0, nx1, ny1 = [max(0.0, min(1.0, float(v))) for v in nf]
                    cx0, cx1 = ax0 + min(nx0, nx1) * aw, ax0 + max(nx0, nx1) * aw
                    cy0, cy1 = ay1 - max(ny0, ny1) * ah, ay1 - min(ny0, ny1) * ah
                    if cx1 > cx0 and cy1 > cy0:
                        frames.append({
                            "frame_index": idx,
                            "bbox": [cx0, cy0, cx1, cy1],
                            "name": f"Sheet-{idx + 1}",
                            "sheet_no": "",
                            "sheet_title": "",
                        })
            if not frames:
                frames = cad_sheets.detect_model_frames(doc, rec_proxy, text_proxy)

            if len(frames) >= 2:
                split_mode = "model_frames"
                total_frames = len(frames)
                progress_state.update({
                    "stage": "rendering_sheets",
                    "pct_inner": 0.30,
                    "message": f"Detected {total_frames} sheets in Model Space...",
                    "sheets_total": total_frames,
                })
                _write_progress(progress_path, progress_state)
                buckets = _partition_entities_by_frames(msp_entities, all_block_scaled, frames)
                for fr, bucket_ents in zip(frames, buckets):
                    if not bucket_ents:
                        continue
                    fx0, fy0, fx1, fy1 = [float(v) for v in fr["bbox"]]
                    frame_dict = {"minX": fx0, "minY": fy0, "maxX": fx1, "maxY": fy1}
                    extents_dict = _compute_extents(bucket_ents, all_block_scaled)
                    _, b_texts = _entities_to_frame_proxy(bucket_ents, all_block_scaled)
                    parsed_idx = cad_sheets.extract_drawing_index_from_cad_texts(b_texts, (fx0, fy0, fx1, fy1))
                    for k_no, k_title in parsed_idx.items():
                        cad_index_titles.setdefault(k_no, k_title)
                    sno = str(fr.get("sheet_no") or "")
                    stitle = str(fr.get("sheet_title") or "")
                    if not sno or not stitle:
                        ano, atitle = cad_sheets.extract_layout_title(doc, lay, (fx0, fy0, fx1, fy1), b_texts)
                        sno = sno or ano
                        stitle = stitle or atitle
                    dims = [e for e in bucket_ents if e.get("type") == "DIMENSION"]
                    span_f = max(fx1 - fx0, fy1 - fy0)
                    units_dict = _verify_units(insunits_code, dims, span_f, split_mode)
                    # Estimate nominal ISO scale hint if matching A1..A4 * R
                    long_mm = span_f * float(units_dict["meters_per_unit"]) * 1000.0
                    for iso_w in (841.0, 420.0, 594.0, 1189.0, 297.0):
                        snap = cad_sheets._snap_metric_scale_label(long_mm / iso_w, allow_arbitrary=False)
                        if snap:
                            units_dict["scale_hint"] = snap
                            units_dict["paper_scale_ratio"] = float(snap.split(":", 1)[1])
                            break
                    page_num = len(scenes) + 1
                    sc = _build_scene(
                        page_num=page_num,
                        layout_name=str(fr.get("name") or sno or f"Sheet-{page_num}"),
                        sheet_no=sno,
                        sheet_title=stitle,
                        entities=bucket_ents,
                        frame_dict=frame_dict,
                        extents_dict=extents_dict,
                        units_dict=units_dict,
                    )
                    scenes.append(sc)
                    _record_scene_progress(sc, total_frames)
                continue

            # Single Model Space sheet
            trimmed_ents, extents_dict = _trim_scene_outliers(msp_entities, all_block_scaled)
            frame_dict = dict(extents_dict)
            _, m_texts = _entities_to_frame_proxy(trimmed_ents, all_block_scaled)
            bbox_t = (frame_dict["minX"], frame_dict["minY"], frame_dict["maxX"], frame_dict["maxY"])
            parsed_idx = cad_sheets.extract_drawing_index_from_cad_texts(m_texts, bbox_t)
            for k_no, k_title in parsed_idx.items():
                cad_index_titles.setdefault(k_no, k_title)
            sno, stitle = cad_sheets.extract_layout_title(doc, lay, bbox_t, m_texts)
            dims = [e for e in trimmed_ents if e.get("type") == "DIMENSION"]
            span_f = max(frame_dict["maxX"] - frame_dict["minX"], frame_dict["maxY"] - frame_dict["minY"])
            units_dict = _verify_units(insunits_code, dims, span_f, split_mode)
            long_mm = span_f * float(units_dict["meters_per_unit"]) * 1000.0
            for iso_w in (841.0, 420.0, 594.0, 1189.0, 297.0):
                snap = cad_sheets._snap_metric_scale_label(long_mm / iso_w, allow_arbitrary=False)
                if snap:
                    units_dict["scale_hint"] = snap
                    units_dict["paper_scale_ratio"] = float(snap.split(":", 1)[1])
                    break
            sc = _build_scene(
                page_num=len(scenes) + 1,
                layout_name="Model",
                sheet_no=sno,
                sheet_title=stitle,
                entities=trimmed_ents,
                frame_dict=frame_dict,
                extents_dict=extents_dict,
                units_dict=units_dict,
            )
            scenes.append(sc)
            _record_scene_progress(sc, 1)
            continue

        # Paper Space Layout
        cad_to_pdf.mark_paper_viewport(lay)
        vps_all = [vp for vp in lay.query("VIEWPORT") if int(vp.dxf.get("status", 1) or 0) > 0 and float(vp.dxf.get("height") or 0) > 0 and float(vp.dxf.get("width") or 0) > 0]
        model_vps = [vp for vp in vps_all if int(vp.dxf.get("status", 1) or 0) > 1]
        if not model_vps and len(vps_all) > 1:
            model_vps = vps_all[1:]

        main_vp = None
        S = 1.0  # model world units per paper-space unit
        if model_vps:
            main_vp = max(model_vps, key=lambda v: float(v.dxf.get("width") or 0) * float(v.dxf.get("height") or 0))
            vh = float(main_vp.dxf.get("view_height") or 0.0)
            ph = float(main_vp.dxf.get("height") or 0.0)
            if vh > 0.0 and ph > 0.0:
                S = vh / ph

        # Paper-space own entities (excluding VIEWPORT and WIPEOUT), scaled by S
        lay_entities: list[dict[str, Any]] = []
        lay_cost = 0
        lay_span = cad_to_pdf._estimate_layout_span(doc, lay)
        mat_paper = (S * exotic_scale, 0.0, 0.0, S * exotic_scale, 0.0, 0.0)
        for seq_idx, e in enumerate(lay, 1):
            ent = _extract_ezdxf_entity(e, id_prefix=f"p_{lay.name}", seq=seq_idx, span_hint=lay_span)
            if ent is None:
                continue
            lay_cost += _entity_expanded_cost(ent, block_counts)
            if max_entities and (msp_cost + lay_cost) > max_entities:
                raise TooComplex(f"the drawing is too complex: more than {max_entities:,} CAD entities")
            lay_entities.append(_transform_entity(ent, mat_paper))

        detail_regions: list[dict[str, Any]] = []
        vp_entities: list[dict[str, Any]] = []
        for vp_idx, vp in enumerate(model_vps):
            vc_p = vp.dxf.center
            vw = float(vp.dxf.width)
            vh_p = float(vp.dxf.height)
            v_h = float(vp.dxf.get("view_height") or 0.0)
            if vw <= 0.0 or vh_p <= 0.0 or v_h <= 0.0:
                continue
            vp_scale = vh_p / v_h  # paper units per model unit
            tot_scale = vp_scale * S
            twist = math.radians(float(vp.dxf.get("view_twist_angle", 0.0) or 0.0))
            v_center = vp.dxf.get("view_center_point") or Vec2(0, 0)
            # Also account for view_target_point if non-zero
            v_target = vp.dxf.get("view_target_point") or Vec3(0, 0, 0)
            dcx = float(v_center.x) + float(v_target.x)
            dcy = float(v_center.y) + float(v_target.y)

            ca, sa = math.cos(twist) * tot_scale, math.sin(twist) * tot_scale
            # Maps model (mx, my) -> sheet world (wx, wy)
            tx = float(vc_p.x) * S * exotic_scale - (ca * dcx - sa * dcy)
            ty = float(vc_p.y) * S * exotic_scale - (sa * dcx + ca * dcy)
            vp_mat = (ca, sa, -sa, ca, tx, ty)

            bx0 = (float(vc_p.x) - vw * 0.5) * S * exotic_scale
            by0 = (float(vc_p.y) - vh_p * 0.5) * S * exotic_scale
            bx1 = (float(vc_p.x) + vw * 0.5) * S * exotic_scale
            by1 = (float(vc_p.y) + vh_p * 0.5) * S * exotic_scale

            try:
                vp_frozen = {str(fn) for fn in (vp.frozen_layers or ())}
            except Exception:  # noqa: BLE001
                vp_frozen = set()

            for me in msp_entities:
                if me.get("layer") in vp_frozen:
                    continue
                t_ent = _transform_entity(me, vp_mat)
                clipped = _clip_or_filter_entity_to_box(t_ent, all_block_scaled, bx0, by0, bx1, by1)
                if clipped is not None:
                    clipped["id"] = f"{clipped['id']}_vp{vp_idx}"
                    vp_entities.append(clipped)

            if vp is not main_vp and abs(tot_scale - 1.0) > 0.02:
                mult = round(1.0 / tot_scale, 6)
                detail_regions.append({
                    "id": f"vp_{vp_idx}",
                    "label": f"Detail ({round(S / tot_scale, 2):g})",
                    "minX": bx0,
                    "minY": by0,
                    "maxX": bx1,
                    "maxY": by1,
                    "scale_multiplier": mult,
                })

        combined_ents = lay_entities + vp_entities
        if not combined_ents:
            continue
        trimmed_ents, extents_dict = _trim_scene_outliers(combined_ents, all_block_scaled)
        frame_dict = dict(extents_dict)
        fw = max(1e-6, frame_dict["maxX"] - frame_dict["minX"])
        fh = max(1e-6, frame_dict["maxY"] - frame_dict["minY"])

        # Compute logical_w matching cad_to_pdf paper scale so units_per_px aligns with scale_labels
        paper_span = max(fw, fh) / max(1e-9, S * exotic_scale)
        pdf_k = cad_to_pdf._paper_space_scale(lay, paper_span)
        logical_w_hint = (fw / max(1e-9, S * exotic_scale)) * pdf_k * PX_PER_PT

        _, lay_texts = _entities_to_frame_proxy(trimmed_ents, all_block_scaled)
        bbox_t = (frame_dict["minX"], frame_dict["minY"], frame_dict["maxX"], frame_dict["maxY"])
        parsed_idx = cad_sheets.extract_drawing_index_from_cad_texts(lay_texts, bbox_t)
        for k_no, k_title in parsed_idx.items():
            cad_index_titles.setdefault(k_no, k_title)
        sno, stitle = cad_sheets.extract_layout_title(doc, lay, bbox_t, lay_texts)
        # Note: extract_layout_title queries Model/Paper attributes in unscaled layout coords;
        # fallback to lay_texts already handles scaled paper texts cleanly.
        dims = [e for e in trimmed_ents if e.get("type") == "DIMENSION"]
        units_dict = _verify_units(
            insunits_code,
            dims,
            max(fw, fh),
            split_mode,
            vp_ratio=S if main_vp is not None else None,
            detail_regions=detail_regions,
        )
        # Determine metric scale label & ratio when paper viewport exists (including $INSUNITS=0 inferred metric units)
        m_per_u_eff = UNIT_METERS.get(INSUNITS_TO_CODE.get(insunits_code, ""), None)
        if m_per_u_eff is None and insunits_code in _EXOTIC_INSUNITS_SCALE:
            m_per_u_eff = UNIT_METERS[_EXOTIC_INSUNITS_SCALE[insunits_code][0]]
        if m_per_u_eff is None and units_dict.get("code") in ("mm", "cm", "m"):
            m_per_u_eff = float(units_dict.get("meters_per_unit") or 0.0) or None
        if main_vp is not None and m_per_u_eff is not None:
            paper_m_per_unit = (pdf_k / 72.0) * 0.0254
            ratio_val = (S * exotic_scale * m_per_u_eff) / max(1e-12, paper_m_per_unit)
            units_dict["paper_scale_ratio"] = round(ratio_val, 3)
            units_dict["scale_hint"] = cad_sheets._snap_metric_scale_label(ratio_val)
        sc = _build_scene(
            page_num=len(scenes) + 1,
            layout_name=lay.name,
            sheet_no=sno,
            sheet_title=stitle,
            entities=trimmed_ents,
            frame_dict=frame_dict,
            extents_dict=extents_dict,
            units_dict=units_dict,
            logical_w_hint=logical_w_hint,
        )
        scenes.append(sc)
        _record_scene_progress(sc, max(1, layout_total))

    # Backfill titles from DAFTAR GAMBAR / SHEET INDEX across all sheets
    if cad_index_titles:
        for sc in scenes:
            sno = str(sc.get("sheet_no") or "").strip()
            if sno and not str(sc.get("sheet_title") or "").strip():
                norm_no = re.sub(r"[\s\-_]", "", sno.upper())
                if cad_index_titles.get(norm_no):
                    sc["sheet_title"] = cad_index_titles[norm_no]
        for ps_row in progress_state.get("sheets") or []:
            sno = str(ps_row.get("sheet_no") or "").strip()
            if sno and not str(ps_row.get("sheet_title") or "").strip():
                norm_no = re.sub(r"[\s\-_]", "", sno.upper())
                if cad_index_titles.get(norm_no):
                    ps_row["sheet_title"] = cad_index_titles[norm_no]

    if not scenes:
        raise ValueError("the drawing has nothing to draw on any layout or in model space")

    progress_state.update({
        "stage": "saving",
        "pct_inner": 0.95,
        "message": "Saving CAD scene sheets...",
    })
    _write_progress(progress_path, progress_state)

    cad_meta = {
        "version": 1,
        "dxf_version": doc.dxfversion,
        "insunits_code": insunits_code,
        "insunits": cad_sheets.INSUNITS_MAP.get(insunits_code, ("unitless", None))[0],
        "split_mode": split_mode,
        "sheets": [
            {
                "layout": sc["layout"],
                "sheet_no": sc["sheet_no"],
                "sheet_title": sc["sheet_title"],
                "frame_index": idx,
                "split_mode": split_mode,
                "insunits_code": insunits_code,
                "insunits": sc["units"]["code"],
                "meters_per_cad_unit": sc["units"]["meters_per_unit"],
                "units_per_px": sc["viewport"]["units_per_px"],
                "cad_scale_label": sc["units"].get("scale_hint"),
                "confidence": "high" if sc["units"]["verified"] else "medium",
                "layers": [l["name"] for l in sc["layers"] if l.get("on", True) and not l.get("frozen", False)],
            }
            for idx, sc in enumerate(scenes)
        ],
    }
    report = {
        "dxf_version": doc.dxfversion,
        "recovered_errors": recovered,
        "split_mode": split_mode,
        "cad_meta": cad_meta,
        "sheets": [
            {
                "page": sc["page"],
                "sheet_id": sc["sheet_id"],
                "layout": sc["layout"],
                "sheet_no": sc["sheet_no"],
                "sheet_title": sc["sheet_title"],
                "entity_count": len(sc["entities"]),
                "layers": len(sc["layers"]),
            }
            for sc in scenes
        ],
    }
    return scenes, report


def create_blank_cad_scene(
    sheet_id: str,
    name: str = "",
    *,
    units_code: str = "mm",
    width: float | None = None,
    height: float | None = None,
    grid_spacing: float | None = None,
    sheet_no: str = "",
    sheet_title: str = "",
    layout: str = "",
) -> dict[str, Any]:
    """Create an empty, calibrated ``ibk-cad-scene/1`` drafting sheet."""
    code = str(units_code or "mm").strip().lower()
    if code not in UNIT_METERS:
        raise ValueError(f"unsupported CAD units_code {units_code!r}; choose mm, cm, m, in, or ft")

    defaults = {
        "mm": (84100.0, 59400.0, 1000.0, "1:100", 100.0),
        "cm": (8410.0, 5940.0, 100.0, "1:100", 100.0),
        "m": (84.1, 59.4, 1.0, "1:100", 100.0),
        "ft": (144.0, 96.0, 1.0, '1/4" = 1\'-0"', 48.0),
        "in": (1728.0, 1152.0, 12.0, '1/4" = 1\'-0"', 48.0),
    }
    def_w, def_h, def_grid, scale_hint, paper_ratio = defaults[code]
    w = float(width) if (width is not None and float(width) > 0) else def_w
    h = float(height) if (height is not None and float(height) > 0) else def_h
    gs = float(grid_spacing) if (grid_spacing is not None and float(grid_spacing) > 0) else def_grid

    frame = {"minX": 0.0, "minY": 0.0, "maxX": w, "maxY": h}
    m_per_u = UNIT_METERS[code]
    # Keep ISO A1 at 1:100 aligned to 841mm * 144/25.4 logical px when default dimensions are used
    lw_hint = None
    if width is None and height is None and code in ("mm", "cm", "m"):
        lw_hint = 841.0 * (72.0 / 25.4) * PX_PER_PT
    elif width is None and height is None and code in ("ft", "in"):
        lw_hint = 36.0 * 72.0 * PX_PER_PT
    vp = _compute_viewport(frame, m_per_u, logical_w_hint=lw_hint)

    _base_name, page_num = _parse_sheet_key(sheet_id)
    layers = [
        {"name": "0", "aci": 7, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "on": True, "frozen": False, "locked": False, "is_base": False},
        {"name": "A-WALL", "aci": 3, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.35, "on": True, "frozen": False, "locked": False, "is_base": False},
        {"name": "A-DOOR", "aci": 1, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "on": True, "frozen": False, "locked": False, "is_base": False},
        {"name": "A-ANNO", "aci": 2, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.18, "on": True, "frozen": False, "locked": False, "is_base": False},
    ]
    return {
        "schema": SCHEMA_SCENE,
        "sheet_id": str(sheet_id),
        "page": page_num,
        "rev": 1,
        "layout": layout or name or "Model",
        "sheet_no": str(sheet_no or ""),
        "sheet_title": str(sheet_title or name or ""),
        "units": {
            "insunits": UNIT_CODE_TO_INSUNITS[code],
            "code": code,
            "meters_per_unit": m_per_u,
            "verified": True,
            "verification_source": "manual",
            "needs_verification": False,
            "suggested_codes": [code],
            "scale_hint": scale_hint,
            "paper_scale_ratio": paper_ratio,
            "detail_regions": [],
        },
        "extents": dict(frame),
        "frame": frame,
        "wcs_origin": {"x": 0.0, "y": 0.0, "rotation_deg": 0.0},
        "viewport": vp,
        "grid": {"spacing": gs, "major_every": 5, "visible": True},
        "layers": layers,
        "blocks": {},
        "entities": [],
    }


def _manifest_sheet_row(scene: dict[str, Any], rel_file: str) -> dict[str, Any]:
    return {
        "page": int(scene.get("page") or 1),
        "sheet_id": str(scene.get("sheet_id") or ""),
        "file": rel_file,
        "layout": str(scene.get("layout") or ""),
        "sheet_no": str(scene.get("sheet_no") or ""),
        "sheet_title": str(scene.get("sheet_title") or ""),
        "units": copy.deepcopy(scene.get("units") or {}),
        "logical_w": float(scene["viewport"]["logical_w"]),
        "logical_h": float(scene["viewport"]["logical_h"]),
        "units_per_px": float(scene["viewport"]["units_per_px"]),
        "entity_count": len(scene.get("entities") or []),
    }


def write_cad_bundle(
    source_dir: str | Path,
    stem: str,
    scenes: list[dict[str, Any]],
    *,
    orig_name: str,
    orig_sha256: str,
    converted_from: str,
    split_mode: str,
    cad_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write ``<stem>.cad`` manifest and ``<stem>.cad.sheets/sheet_NNN.cad.json.gz`` files atomically."""
    src_dir = Path(source_dir)
    src_dir.mkdir(parents=True, exist_ok=True)
    clean_stem = _safe_basename(stem[:-4] if stem.lower().endswith(".cad") else stem)
    cad_name = f"{clean_stem}.cad"
    sheets_rel_dir = f"{cad_name}.sheets"
    sheets_dir = src_dir / sheets_rel_dir
    sheets_dir.mkdir(parents=True, exist_ok=True)

    lock = _bundle_lock(str((src_dir / cad_name).resolve()))
    with lock:
        manifest_sheets: list[dict[str, Any]] = []
        for idx, raw_scene in enumerate(scenes, 1):
            sc = copy.deepcopy(raw_scene)
            sheet_id = cad_name if idx == 1 else f"{cad_name}#{idx}"
            sc["schema"] = SCHEMA_SCENE
            sc["sheet_id"] = sheet_id
            sc["page"] = idx
            sc.setdefault("rev", 1)
            fname = f"sheet_{idx:03d}.cad.json.gz"
            rel_file = f"{sheets_rel_dir}/{fname}"
            gz_bytes = gzip.compress(json.dumps(sc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), compresslevel=5)
            _atomic_write_bytes(sheets_dir / fname, gz_bytes)
            manifest_sheets.append(_manifest_sheet_row(sc, rel_file))

        manifest: dict[str, Any] = {
            "schema": SCHEMA_MANIFEST,
            "name": cad_name,
            "converted_from": str(converted_from),
            "orig_name": str(orig_name),
            "orig_sha256": str(orig_sha256),
            "split_mode": str(split_mode),
            "pages": len(manifest_sheets),
            "sheets": manifest_sheets,
        }
        if cad_meta is not None:
            manifest["cad_meta"] = cad_meta
        _atomic_write_bytes(src_dir / cad_name, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        return manifest


def read_cad_manifest(source_dir: str | Path, cad_name: str) -> dict[str, Any]:
    src_dir = Path(source_dir)
    base, _page = _parse_sheet_key(cad_name)
    safe = _safe_basename(base)
    manifest_path = src_dir / safe
    if not manifest_path.is_file():
        raise FileNotFoundError(f"CAD manifest missing: {safe}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != SCHEMA_MANIFEST:
        raise ValueError(f"invalid CAD manifest: {safe}")
    return data


def _resolve_cad_sheet(source_dir: str | Path, sheet_id: str) -> tuple[Path, int, dict[str, Any]]:
    src_dir = Path(source_dir).resolve()
    cad_name, page_num = _parse_sheet_key(sheet_id)
    manifest = read_cad_manifest(src_dir, cad_name)
    sheets = manifest.get("sheets") or []
    row = next((r for r in sheets if int(r.get("page") or 0) == page_num), None)
    if row is None:
        raise IndexError(f"page {page_num} of {len(sheets)} in {cad_name}")
    sheet_path = (src_dir / str(row["file"])).resolve()
    if src_dir not in sheet_path.parents:
        raise ValueError(f"unsafe sheet file path in manifest: {row.get('file')!r}")
    return sheet_path, page_num, manifest


def resolve_cad_sheet_path(source_dir: str | Path, sheet_id: str) -> Path:
    """Resolve ``sheet_id`` (``<stem>.cad`` or ``<stem>.cad#N``) -> path to ``sheet_NNN.cad.json.gz``."""
    sheet_path, _page_num, _manifest = _resolve_cad_sheet(source_dir, sheet_id)
    if not sheet_path.is_file():
        raise FileNotFoundError(f"CAD sheet missing: {sheet_path.name}")
    return sheet_path


def load_cad_scene(source_dir: str | Path, sheet_id: str) -> dict[str, Any]:
    sheet_path = resolve_cad_sheet_path(source_dir, sheet_id)
    raw = gzip.decompress(sheet_path.read_bytes())
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or data.get("schema") != SCHEMA_SCENE:
        raise ValueError(f"invalid CAD scene file: {sheet_path.name}")
    return data


def save_cad_scene(source_dir: str | Path, sheet_id: str, scene: dict[str, Any]) -> dict[str, Any]:
    """Persist ``scene`` atomically, bump ``rev``, and update manifest summary metadata."""
    src_dir = Path(source_dir)
    cad_name, page_num = _parse_sheet_key(sheet_id)
    lock = _bundle_lock(str((src_dir / _safe_basename(cad_name)).resolve()))
    with lock:
        sheet_path, _p, manifest = _resolve_cad_sheet(src_dir, sheet_id)
        cur_rev = 0
        if sheet_path.is_file():
            try:
                cur_data = json.loads(gzip.decompress(sheet_path.read_bytes()).decode("utf-8"))
                cur_rev = int(cur_data.get("rev") or 0)
            except Exception:  # noqa: BLE001
                cur_rev = 0
        sc = copy.deepcopy(scene)
        sc["schema"] = SCHEMA_SCENE
        sc["sheet_id"] = cad_name if page_num == 1 else f"{cad_name}#{page_num}"
        sc["page"] = page_num
        sc["rev"] = max(cur_rev, int(sc.get("rev") or 0)) + 1

        blocks = sc.get("blocks") or {}
        entities = sc.get("entities") or []
        if entities:
            ext = _compute_extents(entities, blocks)
            sc["extents"] = ext
        elif not isinstance(sc.get("extents"), dict):
            sc["extents"] = dict(sc.get("frame") or {"minX": 0.0, "minY": 0.0, "maxX": 100.0, "maxY": 100.0})

        frame = sc.get("frame") or sc["extents"]
        sc["frame"] = frame
        units = sc.get("units") or {}
        m_per_u = float(units.get("meters_per_unit") or UNIT_METERS.get(units.get("code", "mm"), 0.001))
        vp = sc.get("viewport") or {}
        lw = float(vp.get("logical_w") or 2400.0)
        fw = max(1e-6, float(frame["maxX"]) - float(frame["minX"]))
        fh = max(1e-6, float(frame["maxY"]) - float(frame["minY"]))
        vp["logical_w"] = lw
        vp["logical_h"] = float(vp.get("logical_h") or round(lw * (fh / fw), 6))
        vp["units_per_px"] = round(fw * m_per_u * FEET_PER_METER / lw, 12)
        sc["viewport"] = vp

        gz_bytes = gzip.compress(json.dumps(sc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), compresslevel=5)
        _atomic_write_bytes(sheet_path, gz_bytes)

        # Update manifest row
        for idx, row in enumerate(manifest.get("sheets") or []):
            if int(row.get("page") or 0) == page_num:
                manifest["sheets"][idx] = _manifest_sheet_row(sc, str(row["file"]))
                break
        _atomic_write_bytes(src_dir / _safe_basename(cad_name), json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        return sc


def apply_cad_patch(source_dir: str | Path, sheet_id: str, patch_ops: dict[str, Any]) -> dict[str, Any]:
    """Apply an atomic patch (add/update/delete/layer_ops/blocks_upsert/units/grid) with optional rev check."""
    src_dir = Path(source_dir)
    cad_name, _page_num = _parse_sheet_key(sheet_id)
    lock = _bundle_lock(str((src_dir / _safe_basename(cad_name)).resolve()))
    with lock:
        scene = load_cad_scene(src_dir, sheet_id)
        cur_rev = int(scene.get("rev") or 1)
        base_rev = patch_ops.get("base_rev")
        if base_rev is not None and int(base_rev) != cur_rev:
            raise ConflictError(f"CAD revision conflict for {sheet_id}: expected rev {base_rev}, current rev is {cur_rev}")

        entities: list[dict[str, Any]] = list(scene.get("entities") or [])
        by_id: dict[str, int] = {str(e["id"]): i for i, e in enumerate(entities) if e.get("id")}

        # 1. Delete entities
        for del_id in patch_ops.get("delete") or []:
            sid = str(del_id)
            if sid in by_id:
                entities[by_id[sid]] = None  # type: ignore[call-overload]
        entities = [e for e in entities if e is not None]
        by_id = {str(e["id"]): i for i, e in enumerate(entities) if e.get("id")}

        # 2. Update entities
        for upd in patch_ops.get("update") or []:
            if not isinstance(upd, dict) or not upd.get("id"):
                continue
            eid = str(upd["id"])
            idx = by_id.get(eid)
            if idx is None:
                continue
            fields = upd.get("patch") if isinstance(upd.get("patch"), dict) else {k: v for k, v in upd.items() if k != "id"}
            merged = dict(entities[idx])
            merged.update(copy.deepcopy(fields))
            merged["id"] = eid
            entities[idx] = merged

        # 3. Add entities
        for new_ent in patch_ops.get("add") or []:
            if not isinstance(new_ent, dict):
                continue
            ent = copy.deepcopy(new_ent)
            eid = str(ent.get("id") or f"cad_{uuid.uuid4().hex[:12]}")
            ent["id"] = eid
            ent.setdefault("handle", uuid.uuid4().hex[:6].upper())
            ent.setdefault("layer", "0")
            ent.setdefault("aci", 256)
            ent.setdefault("color", None)
            ent.setdefault("linetype", "BYLAYER")
            ent.setdefault("lineweight_mm", None)
            ent.setdefault("z", 0.0)
            ent.setdefault("takeoff_binding", None)
            if eid in by_id:
                entities[by_id[eid]] = ent
            else:
                by_id[eid] = len(entities)
                entities.append(ent)

        # 4. Layer operations
        layers: list[dict[str, Any]] = list(scene.get("layers") or [])
        lay_by_name: dict[str, int] = {str(l["name"]): i for i, l in enumerate(layers)}
        raw_lops = patch_ops.get("layer_ops")
        if isinstance(raw_lops, dict):
            lops_list = [{"op": "upsert", "name": k, **(v if isinstance(v, dict) else {})} for k, v in raw_lops.items()]
        else:
            lops_list = list(raw_lops or [])
        for lop in lops_list:
            if not isinstance(lop, dict):
                continue
            op = str(lop.get("op") or "upsert").lower()
            if op in ("add", "upsert", "update", "set"):
                inner = lop.get("layer") if isinstance(lop.get("layer"), dict) else (lop.get("patch") if isinstance(lop.get("patch"), dict) else lop)
                spec = dict(inner)
                spec.pop("op", None)
                spec.pop("layer", None)
                spec.pop("patch", None)
                lname = str(lop.get("name") or spec.get("name") or "").strip()
                if not lname:
                    continue
                spec["name"] = lname
                if lname in lay_by_name:
                    cur_l = dict(layers[lay_by_name[lname]])
                    cur_l.update(spec)
                    layers[lay_by_name[lname]] = cur_l
                else:
                    lay_by_name[lname] = len(layers)
                    layers.append({
                        "name": lname,
                        "aci": int(spec.get("aci", 7) or 7),
                        "color": spec.get("color"),
                        "linetype": str(spec.get("linetype") or "CONTINUOUS"),
                        "lineweight_mm": float(spec.get("lineweight_mm") or 0.25),
                        "on": bool(spec.get("on", True)),
                        "frozen": bool(spec.get("frozen", False)),
                        "locked": bool(spec.get("locked", False)),
                        "is_base": bool(spec.get("is_base", False)),
                    })
            elif op == "rename":
                old_n = str(lop.get("old_name") or lop.get("name") or "").strip()
                new_n = str(lop.get("new_name") or lop.get("newName") or "").strip()
                if old_n and new_n and old_n != "0" and old_n in lay_by_name and new_n not in lay_by_name:
                    idx_l = lay_by_name.pop(old_n)
                    layers[idx_l]["name"] = new_n
                    lay_by_name[new_n] = idx_l
                    for ent in entities:
                        if ent.get("layer") == old_n:
                            ent["layer"] = new_n
            elif op == "delete":
                lname = str(lop.get("name") or "").strip()
                if lname and lname != "0" and lname in lay_by_name:
                    idx_l = lay_by_name.pop(lname)
                    layers.pop(idx_l)
                    lay_by_name = {str(l["name"]): i for i, l in enumerate(layers)}

        # Ensure every entity's layer exists in layer table
        for ent in entities:
            ln = str(ent.get("layer") or "0")
            if ln not in lay_by_name:
                lay_by_name[ln] = len(layers)
                layers.append({
                    "name": ln, "aci": 7, "color": None, "linetype": "CONTINUOUS",
                    "lineweight_mm": 0.25, "on": True, "frozen": False, "locked": False, "is_base": False,
                })

        # 5. Blocks upsert / delete
        blocks = dict(scene.get("blocks") or {})
        for bname, bdef in (patch_ops.get("blocks_upsert") or {}).items():
            if bdef is None:
                blocks.pop(str(bname), None)
            elif isinstance(bdef, dict):
                blocks[str(bname)] = copy.deepcopy(bdef)

        # 6. Units update
        if isinstance(patch_ops.get("units"), dict):
            units = dict(scene.get("units") or {})
            u_patch = patch_ops["units"]
            units.update(u_patch)
            code = str(units.get("code") or "mm").lower()
            if code in UNIT_METERS:
                units["code"] = code
                units["insunits"] = UNIT_CODE_TO_INSUNITS[code]
                units["meters_per_unit"] = UNIT_METERS[code]
            if "verified" in u_patch and u_patch["verified"] and "needs_verification" not in u_patch:
                units["needs_verification"] = False
            scene["units"] = units

        # 7. Grid & metadata updates
        if isinstance(patch_ops.get("grid"), dict):
            grid = dict(scene.get("grid") or {})
            grid.update(patch_ops["grid"])
            scene["grid"] = grid
        for meta_k in ("sheet_no", "sheet_title", "layout", "frame", "wcs_origin"):
            if meta_k in patch_ops and patch_ops[meta_k] is not None:
                scene[meta_k] = copy.deepcopy(patch_ops[meta_k])

        scene["entities"] = entities
        scene["layers"] = layers
        scene["blocks"] = blocks
        return save_cad_scene(src_dir, sheet_id, scene)


def render_cad_scene_image(
    scene: dict[str, Any],
    width: int = 1600,
    *,
    dark: bool = False,
    crop: tuple[float, float, float, float] | list[float] | None = None,
    fmt: str = "WEBP",
    overlay_ann: dict[str, Any] | None = None,
    grid_ppf: float | None = None,
) -> bytes:
    """Fast Pillow rasterizer for WebP thumbnails (up to 4096px) and PNG inspection crops."""
    from PIL import Image, ImageDraw, ImageFont

    frame = scene.get("frame") or scene.get("extents") or {"minX": 0.0, "minY": 0.0, "maxX": 100.0, "maxY": 100.0}
    fmin_x, fmin_y = float(frame["minX"]), float(frame["minY"])
    fmax_x, fmax_y = float(frame["maxX"]), float(frame["maxY"])
    full_w = max(1e-9, fmax_x - fmin_x)
    full_h = max(1e-9, fmax_y - fmin_y)

    if crop is not None and len(crop) == 4:
        cx0 = max(0.0, min(1.0, float(crop[0])))
        cy0 = max(0.0, min(1.0, float(crop[1])))
        cx1 = max(0.0, min(1.0, float(crop[2])))
        cy1 = max(0.0, min(1.0, float(crop[3])))
        if cx1 - cx0 < 1e-4 or cy1 - cy0 < 1e-4:
            cx0, cy0, cx1, cy1 = 0.0, 0.0, 1.0, 1.0
    else:
        cx0, cy0, cx1, cy1 = 0.0, 0.0, 1.0, 1.0

    wx0 = fmin_x + cx0 * full_w
    wx1 = fmin_x + cx1 * full_w
    wy1 = fmax_y - cy0 * full_h
    wy0 = fmax_y - cy1 * full_h
    vw = max(1e-9, wx1 - wx0)
    vh = max(1e-9, wy1 - wy0)

    target_px = max(64, min(4096, int(width or 1600)))
    if vw >= vh:
        img_w = target_px
        img_h = max(1, int(round(target_px * (vh / vw))))
    else:
        img_h = target_px
        img_w = max(1, int(round(target_px * (vw / vh))))

    bg = (20, 24, 31) if dark else (255, 255, 255)
    img = Image.new("RGB", (img_w, img_h), bg)
    draw = ImageDraw.Draw(img, "RGBA")

    def to_px(wx: float, wy: float) -> tuple[float, float]:
        return ((wx - wx0) / vw * img_w, (wy1 - wy) / vh * img_h)

    scale_px = img_w / vw

    # Optional calibrated measuring grid (grid_ppf in PDF points per foot)
    if grid_ppf and float(grid_ppf) > 0:
        vp = scene.get("viewport") or {}
        page_w_pt = float(vp.get("logical_w") or img_w) / PX_PER_PT
        crop_w_ft = ((cx1 - cx0) * page_w_pt) / float(grid_ppf)
        if crop_w_ft > 0:
            px_per_ft = img_w / crop_w_ft
            if px_per_ft >= 2.0:
                nx = min(2000, int(crop_w_ft) + 1)
                crop_h_ft = crop_w_ft * (img_h / max(1, img_w))
                ny = min(2000, int(crop_h_ft) + 1)
                minor_col = (55, 65, 81, 140) if dark else (184, 191, 217, 180)
                major_col = (56, 189, 248, 200) if dark else (51, 107, 242, 210)
                for i in range(nx + 1):
                    px_x = i * px_per_ft
                    draw.line([(px_x, 0), (px_x, img_h)], fill=major_col if i % 5 == 0 else minor_col, width=2 if i % 5 == 0 else 1)
                for j in range(ny + 1):
                    px_y = j * px_per_ft
                    draw.line([(0, px_y), (img_w, px_y)], fill=major_col if j % 5 == 0 else minor_col, width=2 if j % 5 == 0 else 1)

    layer_map = {str(l["name"]): l for l in (scene.get("layers") or [])}
    blocks = scene.get("blocks") or {}

    try:
        def _font(sz: int):
            return ImageFont.load_default(size=max(8, min(64, sz)))
    except TypeError:
        def _font(_sz: int):
            return ImageFont.load_default()

    def _draw_ent(
        ent: dict[str, Any],
        *,
        depth: int = 0,
        parent_rgb: tuple[int, int, int] | None = None,
        parent_layer: str | None = None,
    ) -> None:
        lay_name = str(ent.get("layer") or "0")
        if lay_name == "0" and parent_layer:
            lay_name = parent_layer
        lay = layer_map.get(lay_name)
        if lay is not None and (not lay.get("on", True) or lay.get("frozen", False)):
            return

        rgb = _resolve_entity_rgb({**ent, "layer": lay_name}, layer_map, dark=dark, parent_rgb=parent_rgb)
        et = ent.get("type")
        lw_px = max(1, min(6, int(round(max(0.15, float(ent.get("lineweight_mm") or 0.25)) * 2.5))))

        if et == "LINE":
            p1, p2 = to_px(ent["x1"], ent["y1"]), to_px(ent["x2"], ent["y2"])
            draw.line([p1, p2], fill=rgb, width=lw_px)
        elif et == "LWPOLYLINE":
            pts = _sample_lwpoly_pts(ent.get("pts") or [], bool(ent.get("closed")))
            if len(pts) >= 2:
                px_pts = [to_px(x, y) for x, y in pts]
                if ent.get("closed"):
                    px_pts.append(px_pts[0])
                draw.line(px_pts, fill=rgb, width=lw_px)
        elif et == "CIRCLE":
            cx, cy, r = float(ent["cx"]), float(ent["cy"]), abs(float(ent["r"]))
            x0, y0 = to_px(cx - r, cy + r)
            x1, y1 = to_px(cx + r, cy - r)
            draw.ellipse([x0, y0, x1, y1], outline=rgb, width=lw_px)
        elif et == "ARC":
            pts = _sample_arc_pts(float(ent["cx"]), float(ent["cy"]), abs(float(ent["r"])), float(ent["startAngle"]), float(ent["endAngle"]))
            if len(pts) >= 2:
                draw.line([to_px(x, y) for x, y in pts], fill=rgb, width=lw_px)
        elif et == "ELLIPSE":
            pts = _sample_ellipse_pts(
                float(ent["cx"]), float(ent["cy"]), float(ent["mx"]), float(ent["my"]),
                float(ent["ratio"]), float(ent["startParam"]), float(ent["endParam"]),
            )
            if len(pts) >= 2:
                draw.line([to_px(x, y) for x, y in pts], fill=rgb, width=lw_px)
        elif et == "SPLINE":
            pts = ent.get("sampled") or ent.get("controlPts") or []
            if len(pts) >= 2:
                px_pts = [to_px(float(p[0]), float(p[1])) for p in pts]
                if ent.get("closed"):
                    px_pts.append(px_pts[0])
                draw.line(px_pts, fill=rgb, width=lw_px)
        elif et == "HATCH":
            loops = ent.get("loops") or []
            solid = bool(ent.get("solid", True))
            for li, loop in enumerate(loops):
                pts = _sample_lwpoly_pts(loop, True)
                if len(pts) < 3:
                    continue
                px_pts = [to_px(x, y) for x, y in pts]
                if solid and li == 0:
                    draw.polygon(px_pts, fill=rgb)
                elif solid and li > 0:
                    draw.polygon(px_pts, fill=bg)
                else:
                    draw.line([*px_pts, px_pts[0]], fill=rgb, width=1)
        elif et == "WALL":
            polys, ctr = _wall_boundary_polygons(ent)
            for poly in polys:
                if len(poly) >= 3:
                    px_poly = [to_px(x, y) for x, y in poly]
                    draw.polygon(px_poly, fill=(*rgb, 45), outline=rgb)
            if len(ctr) >= 2:
                draw.line([to_px(x, y) for x, y in ctr], fill=rgb, width=max(1, lw_px))
        elif et in ("TEXT", "MTEXT"):
            px, py = to_px(float(ent["x"]), float(ent["y"]))
            h_px = max(7, min(72, int(round(float(ent.get("height") or 1.0) * scale_px))))
            txt = str(ent.get("text") or "").splitlines()[0][:120]
            if txt and -200 <= px <= img_w + 200 and -200 <= py <= img_h + 200:
                draw.text((px, max(0.0, py - h_px)), txt, fill=rgb, font=_font(h_px))
        elif et == "DIMENSION":
            p1, p2, dpt, tpos = ent.get("p1"), ent.get("p2"), ent.get("defPt"), ent.get("textPos")
            if p1 and p2:
                draw.line([to_px(p1[0], p1[1]), to_px(p2[0], p2[1])], fill=rgb, width=1)
            if dpt and p2:
                draw.line([to_px(p2[0], p2[1]), to_px(dpt[0], dpt[1])], fill=rgb, width=1)
            if tpos:
                lbl = str(ent.get("textOverride") or round(float(ent.get("measured") or 0.0), 2))
                tx_p, ty_p = to_px(tpos[0], tpos[1])
                draw.text((tx_p, ty_p), lbl, fill=rgb, font=_font(11))
        elif et == "INSERT" and depth < 6:
            blk = blocks.get(str(ent.get("block") or ""))
            if blk is not None:
                base = blk.get("base") or [0.0, 0.0]
                ox, oy = float(base[0]), float(base[1])
                sx, sy = float(ent.get("sx") or 1.0), float(ent.get("sy") or 1.0)
                rot = math.radians(float(ent.get("rotation") or 0.0))
                ca, sa = math.cos(rot), math.sin(rot)
                m_a, m_b = ca * sx, sa * sx
                m_c, m_d = -sa * sy, ca * sy
                m_tx = float(ent["x"]) - (m_a * ox + m_c * oy)
                m_ty = float(ent["y"]) - (m_b * ox + m_d * oy)
                mat = (m_a, m_b, m_c, m_d, m_tx, m_ty)
                for ce in blk.get("entities") or []:
                    _draw_ent(
                        _transform_entity(ce, mat),
                        depth=depth + 1,
                        parent_rgb=rgb,
                        parent_layer=lay_name,
                    )

    for ent in scene.get("entities") or []:
        _draw_ent(ent)

    # Optional takeoff overlay (mirrors sheet_image._draw_overlay)
    if isinstance(overlay_ann, dict):
        sheet_key = str(scene.get("sheet_id") or "")
        for s in overlay_ann.get("shapes") or []:
            if _parse_sheet_key(str(s.get("sheet_id") or "")) != _parse_sheet_key(sheet_key):
                continue
            verts = s.get("verts_norm") or []
            if not verts:
                continue
            pending = (s.get("origin") or {}).get("reviewed") is False
            col = (38, 89, 230) if pending else (217, 26, 26)
            pts_px = [
                ((float(nx) - cx0) / max(1e-9, cx1 - cx0) * img_w, (float(ny) - cy0) / max(1e-9, cy1 - cy0) * img_h)
                for nx, ny in verts
            ]
            role = s.get("measure_role") or "floor_area"
            if role == "count" or len(pts_px) == 1:
                px_x, px_y = pts_px[0]
                r_px = max(4, img_w // 180)
                draw.ellipse([px_x - r_px, px_y - r_px, px_x + r_px, px_y + r_px], outline=col, width=2)
            else:
                closed = role in ("floor_area", "deduct")
                if closed and len(pts_px) >= 3:
                    draw.polygon(pts_px, fill=(*col, 55), outline=col)
                    draw.line([*pts_px, pts_px[0]], fill=col, width=3)
                else:
                    draw.line(pts_px, fill=col, width=3)

    buf = io.BytesIO()
    fmt_u = fmt.upper()
    if fmt_u == "PNG":
        img.save(buf, format="PNG")
    else:
        img.save(buf, format="WEBP", lossless=True, method=0, quality=10)
    return buf.getvalue()


def _sanitize_symbol_name(raw: str, fallback: str = "LAYER") -> str:
    s = _FORBIDDEN_SYMBOL_RE.sub("-", str(raw or "").strip())
    s = re.sub(r"\s+", " ", s).strip("-")
    if not s:
        s = fallback
    return s[:64]


def _ot_layer_name(tag: str, suffix: str = "") -> str:
    base = _FORBIDDEN_SYMBOL_RE.sub("-", str(tag or "").strip())
    base = re.sub(r"\s+", " ", base)
    base = re.sub(r"-{2,}", "-", base).strip("-").upper()
    if not base:
        base = "UNTAGGED"
    if len(base) > 48:
        base = base[:48].rstrip("-")
    return f"{OT_PREFIX}-{base}-{suffix}" if suffix else f"{OT_PREFIX}-{base}"


def _polygon_centroid(pts: list[tuple[float, float]]) -> tuple[float, float]:
    a = cx = cy = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        a += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(a) < 1e-12:
        return sum(p[0] for p in pts) / max(1, n), sum(p[1] for p in pts) / max(1, n)
    a *= 0.5
    return cx / (6.0 * a), cy / (6.0 * a)


def _norm_dxf_version(ver: str) -> str:
    v = str(ver or "R2010").strip().upper()
    mapping = {
        "ACAD2018": "R2018",
        "AC1032": "R2018",
        "R2018": "R2018",
        "ACAD2013": "R2013",
        "AC1027": "R2013",
        "R2013": "R2013",
        "ACAD2010": "R2010",
        "AC1024": "R2010",
        "R2010": "R2010",
        "ACAD2007": "R2007",
        "AC1021": "R2007",
        "R2007": "R2007",
        "ACAD2004": "R2004",
        "AC1018": "R2004",
        "R2004": "R2004",
        "ACAD2000": "R2000",
        "AC1015": "R2000",
        "R2000": "R2000",
    }
    return mapping.get(v, "R2010")


def scenes_to_dxf_bytes(
    scenes: dict[str, Any] | list[dict[str, Any]],
    *,
    include_cad: bool = True,
    include_takeoff: bool = True,
    annotations: dict[str, Any] | None = None,
    combined: bool = False,
    units_override: str | None = None,
    dxf_version: str = "R2010",
) -> bytes:
    """Export one or more ``cad-scene/1`` sheets to audit-clean DXF bytes."""
    scene_list = [scenes] if isinstance(scenes, dict) else list(scenes)
    if not scene_list:
        raise ValueError("no CAD scenes provided for DXF export")

    ver = _norm_dxf_version(dxf_version)
    doc = ezdxf.new(ver, setup=True)
    # Ensure $DIMSTYLE and header symbol references exist in tables (required by ACadSharp DwgWriter)
    if doc.header.get("$DIMSTYLE") not in doc.dimstyles:
        doc.header["$DIMSTYLE"] = "Standard"

    primary_units = str((scene_list[0].get("units") or {}).get("code") or "mm").lower()
    target_code = str(units_override or primary_units).lower()
    if target_code not in UNIT_METERS:
        raise ValueError(f"unsupported DXF export units {units_override!r}")

    doc.header["$INSUNITS"] = UNIT_CODE_TO_INSUNITS[target_code]
    doc.header["$MEASUREMENT"] = 0 if target_code in ("in", "ft") else 1
    doc.header["$LUNITS"] = 4 if target_code in ("in", "ft") else 2
    target_m = UNIT_METERS[target_code]

    known_ltypes = {lt.dxf.name.upper(): lt.dxf.name for lt in doc.linetypes}
    known_styles = {st.dxf.name.upper(): st.dxf.name for st in doc.styles}

    def _ensure_layer(name: str, *, aci: int = 7, color_hex: str | None = None, linetype: str = "CONTINUOUS", lineweight_mm: float = 0.25, on: bool = True, frozen: bool = False, locked: bool = False) -> str:
        safe = _sanitize_symbol_name(name, "0")
        lt_real = known_ltypes.get(str(linetype or "CONTINUOUS").upper(), "Continuous")
        lw_val = max(0, min(211, int(round(float(lineweight_mm or 0.25) * 100.0))))
        if safe not in doc.layers:
            lay = doc.layers.add(safe)
        else:
            lay = doc.layers.get(safe)
        if safe != "0":
            lay.dxf.linetype = lt_real
            lay.dxf.lineweight = lw_val
            if aci and 1 <= int(aci) <= 255:
                lay.color = int(aci)
            rgb = _rgb_from_hex(color_hex)
            if rgb is not None:
                lay.rgb = rgb
            if not on:
                lay.off()
            if frozen:
                lay.freeze()
            if locked:
                lay.lock()
        return safe

    def _emit_entity(space, ent: dict[str, Any], scale: float, ox: float = 0.0, oy: float = 0.0) -> None:
        et = ent.get("type")
        layer = _ensure_layer(str(ent.get("layer") or "0"))
        attribs: dict[str, Any] = {"layer": layer}
        aci = ent.get("aci")
        if aci is not None and 0 <= int(aci) <= 256:
            attribs["color"] = int(aci)
        rgb = _rgb_from_hex(ent.get("color"))
        if rgb is not None:
            attribs["true_color"] = rgb2int(rgb)
        lt = str(ent.get("linetype") or "BYLAYER")
        if lt.upper() in ("BYLAYER", "BYBLOCK"):
            attribs["linetype"] = lt
        elif lt.upper() in known_ltypes:
            attribs["linetype"] = known_ltypes[lt.upper()]
        if ent.get("lineweight_mm") is not None:
            attribs["lineweight"] = max(0, min(211, int(round(float(ent["lineweight_mm"]) * 100.0))))

        def tx(wx: float, wy: float) -> tuple[float, float]:
            return (float(wx) * scale + ox, float(wy) * scale + oy)

        z = float(ent.get("z") or 0.0) * scale

        if et == "LINE":
            p1, p2 = tx(ent["x1"], ent["y1"]), tx(ent["x2"], ent["y2"])
            space.add_line((p1[0], p1[1], z), (p2[0], p2[1], z), dxfattribs=attribs)
        elif et == "LWPOLYLINE":
            pts_in = ent.get("pts") or []
            if len(pts_in) >= 2:
                pts_dxf = [(*tx(p[0], p[1]), 0.0, 0.0, float(p[2]) if len(p) >= 3 else 0.0) for p in pts_in]
                space.add_lwpolyline(pts_dxf, format="xyseb", close=bool(ent.get("closed")), dxfattribs=attribs)
        elif et == "CIRCLE":
            r = abs(float(ent["r"])) * scale
            if r > 0:
                cx, cy = tx(ent["cx"], ent["cy"])
                space.add_circle((cx, cy, z), radius=r, dxfattribs=attribs)
        elif et == "ARC":
            r = abs(float(ent["r"])) * scale
            if r > 0:
                cx, cy = tx(ent["cx"], ent["cy"])
                space.add_arc(
                    (cx, cy, z),
                    radius=r,
                    start_angle=math.degrees(float(ent["startAngle"])) % 360.0,
                    end_angle=math.degrees(float(ent["endAngle"])) % 360.0,
                    dxfattribs=attribs,
                )
        elif et == "ELLIPSE":
            cx, cy = tx(ent["cx"], ent["cy"])
            mx, my = float(ent["mx"]) * scale, float(ent["my"]) * scale
            ratio = max(1e-6, float(ent.get("ratio") or 1.0))
            if ratio > 1.0:
                mx, my = -my * ratio, mx * ratio
                ratio = 1.0 / ratio
            if math.hypot(mx, my) > 1e-9:
                space.add_ellipse(
                    (cx, cy, z),
                    major_axis=(mx, my, 0.0),
                    ratio=min(1.0, ratio),
                    start_param=float(ent.get("startParam", 0.0)),
                    end_param=float(ent.get("endParam", 2.0 * math.pi)),
                    dxfattribs=attribs,
                )
        elif et == "SPLINE":
            cpts = [(*tx(p[0], p[1]), z) for p in (ent.get("controlPts") or [])]
            deg = max(1, min(11, int(ent.get("degree") or 3)))
            if len(cpts) >= deg + 1:
                if ent.get("closed"):
                    sp = space.add_spline(degree=deg, dxfattribs=attribs)
                    sp.set_closed(cpts, degree=deg)
                else:
                    space.add_open_spline(control_points=cpts, degree=deg, dxfattribs=attribs)
            else:
                sampled = ent.get("sampled") or ent.get("controlPts") or []
                if len(sampled) >= 2:
                    pts_dxf = [(*tx(p[0], p[1]), 0.0, 0.0, 0.0) for p in sampled]
                    space.add_lwpolyline(pts_dxf, format="xyseb", close=bool(ent.get("closed")), dxfattribs=attribs)
        elif et == "HATCH":
            loops = ent.get("loops") or []
            if loops:
                hatch = space.add_hatch(dxfattribs=attribs)
                if ent.get("solid", True):
                    hatch.set_solid_fill()
                else:
                    hatch.set_pattern_fill(
                        str(ent.get("pattern") or "ANSI31"),
                        scale=max(1e-4, float(ent.get("scale") or 1.0) * scale),
                        angle=float(ent.get("angle") or 0.0),
                    )
                for lp in loops:
                    if len(lp) >= 2:
                        poly = [(*tx(p[0], p[1]), float(p[2]) if len(p) >= 3 else 0.0) for p in lp]
                        hatch.paths.add_polyline_path(poly, is_closed=True)
        elif et == "TEXT":
            txt = str(ent.get("text") or "").replace("\r", " ").replace("\n", " ")
            if txt.strip():
                px, py = tx(ent["x"], ent["y"])
                style = known_styles.get(str(ent.get("style") or "Standard").upper(), "Standard")
                t_attr = {
                    **attribs,
                    "height": max(1e-4, float(ent.get("height") or 1.0) * scale),
                    "rotation": float(ent.get("rotation") or 0.0),
                    "width": max(0.01, float(ent.get("width") or 1.0)),
                    "style": style,
                }
                space.add_text(txt, dxfattribs=t_attr).set_placement((px, py, z))
        elif et == "MTEXT":
            txt = str(ent.get("text") or "")
            if txt.strip():
                px, py = tx(ent["x"], ent["y"])
                style = known_styles.get(str(ent.get("style") or "Standard").upper(), "Standard")
                mt_attr = {
                    **attribs,
                    "char_height": max(1e-4, float(ent.get("height") or 1.0) * scale),
                    "rotation": float(ent.get("rotation") or 0.0),
                    "width": max(0.0, float(ent.get("width") or 0.0) * scale),
                    "style": style,
                    "insert": (px, py, z),
                }
                space.add_mtext(txt, dxfattribs=mt_attr)
        elif et == "DIMENSION":
            p1 = tx(*(ent.get("p1") or [0.0, 0.0])[:2])
            p2 = tx(*(ent.get("p2") or [1.0, 0.0])[:2])
            dpt = tx(*(ent.get("defPt") or [0.0, 0.0])[:2])
            dt = str(ent.get("dimType") or "aligned").lower()
            override = ent.get("textOverride") or "<>"
            try:
                if dt == "radius":
                    dim = space.add_radius_dim(center=p1, mpoint=p2, text=override, dxfattribs=attribs)
                elif dt == "diameter":
                    dim = space.add_diameter_dim(center=p1, mpoint=p2, text=override, dxfattribs=attribs)
                elif dt == "linear":
                    dim = space.add_linear_dim(base=dpt, p1=p1, p2=p2, text=override, dxfattribs=attribs)
                elif dt == "angular":
                    dim = space.add_angular_dim_2l(
                        base=dpt,
                        line1=(dpt, p1),
                        line2=(dpt, p2),
                        text=override,
                        dxfattribs=attribs,
                    )
                else:
                    dim = space.add_aligned_dim(
                        p1=p1,
                        p2=p2,
                        distance=max(1e-4, math.hypot(dpt[0] - p2[0], dpt[1] - p2[1])),
                        text=override,
                        dxfattribs=attribs,
                    )
                dim.render()
            except Exception:  # noqa: BLE001
                space.add_line((p1[0], p1[1], z), (p2[0], p2[1], z), dxfattribs=attribs)
        elif et == "INSERT":
            bname = _sanitize_symbol_name(str(ent.get("block") or ""), "BLK")
            if bname not in doc.blocks:
                doc.blocks.new(bname)
            px, py = tx(ent["x"], ent["y"])
            ins = space.add_blockref(
                bname,
                (px, py, z),
                dxfattribs={
                    **attribs,
                    "xscale": float(ent.get("sx") or 1.0),
                    "yscale": float(ent.get("sy") or 1.0),
                    "rotation": float(ent.get("rotation") or 0.0),
                },
            )
            if isinstance(ent.get("attribs"), dict) and ent["attribs"]:
                try:
                    blk_def = doc.blocks.get(bname)
                    attdef_tags = {
                        str(a.dxf.tag) for a in (blk_def.query("ATTDEF") if blk_def is not None else ())
                    }
                    auto_map = {k: str(v) for k, v in ent["attribs"].items() if k in attdef_tags}
                    if auto_map:
                        ins.add_auto_attribs(auto_map)
                    for k, v in ent["attribs"].items():
                        if k not in attdef_tags:
                            ins.add_attrib(str(k), str(v), (px, py, z), dxfattribs=attribs)
                except Exception:  # noqa: BLE001
                    pass
        elif et == "WALL":
            polys, ctr = _wall_boundary_polygons(ent)
            for poly in polys:
                if len(poly) >= 3:
                    pts_dxf = [(*tx(x, y), 0.0, 0.0, 0.0) for x, y in poly]
                    space.add_lwpolyline(pts_dxf, format="xyseb", close=True, dxfattribs=attribs)
            if len(ctr) >= 2:
                cl_layer = _ensure_layer(f"{layer}-CENTER", aci=8)
                pts_c = [(*tx(x, y), 0.0, 0.0, 0.0) for x, y in ctr]
                space.add_lwpolyline(pts_c, format="xyseb", close=False, dxfattribs={**attribs, "layer": cl_layer})
            # Emit opening jamb marks along wall centerline
            openings = ent.get("openings") or []
            if openings and len(ctr) >= 2:
                op_layer = _ensure_layer(f"{layer}-OPENINGS", aci=1)
                t_w = max(1e-6, float(ent.get("thickness") or 0.2))
                for op in openings:
                    off = float(op.get("offset") or 0.0)
                    ow = float(op.get("width") or 0.0)
                    if ow <= 0:
                        continue
                    # Walk along centerline to locate opening start & end
                    rem = off
                    for si in range(len(ctr) - 1):
                        ax, ay = ctr[si]
                        bx, by = ctr[si + 1]
                        slen = math.hypot(bx - ax, by - ay)
                        if slen <= 1e-9:
                            continue
                        if rem <= slen:
                            ux, uy = (bx - ax) / slen, (by - ay) / slen
                            nx, ny = -uy * (t_w * 0.5), ux * (t_w * 0.5)
                            for d_at in (rem, min(slen, rem + ow)):
                                cx_w, cy_w = ax + ux * d_at, ay + uy * d_at
                                p_a = tx(cx_w - nx, cy_w - ny)
                                p_b = tx(cx_w + nx, cy_w + ny)
                                space.add_line((p_a[0], p_a[1], z), (p_b[0], p_b[1], z), dxfattribs={**attribs, "layer": op_layer})
                            break
                        rem -= slen

    def _emit_takeoff(space, scene: dict[str, Any], scale: float, ox: float = 0.0, oy: float = 0.0) -> None:
        if not include_takeoff or not isinstance(annotations, dict):
            return
        frame = scene.get("frame") or scene.get("extents") or {"minX": 0.0, "minY": 0.0, "maxX": 100.0, "maxY": 100.0}
        fmin_x, fmin_y = float(frame["minX"]), float(frame["minY"])
        fw = max(1e-9, float(frame["maxX"]) - fmin_x)
        fh = max(1e-9, float(frame["maxY"]) - fmin_y)
        scene_sheet_key = _parse_sheet_key(str(scene.get("sheet_id") or ""))

        def norm_to_out(pt_n: list[float]) -> tuple[float, float]:
            wx = fmin_x + float(pt_n[0]) * fw
            wy = fmin_y + (1.0 - float(pt_n[1])) * fh
            return wx * scale + ox, wy * scale + oy

        conditions = annotations.get("conditions") or []
        cond_by_id = {c.get("id"): c for c in conditions if isinstance(c, dict)}
        cond_color = {c.get("id"): OT_CONDITION_COLORS[i % len(OT_CONDITION_COLORS)] for i, c in enumerate(conditions) if isinstance(c, dict)}
        text_h = (0.3 if target_code == "m" else (300.0 if target_code == "mm" else 1.0))

        def _world_ring_out(ring: list) -> list[tuple[float, float, float, float, float]]:
            return [
                (float(p[0]) * scale + ox, float(p[1]) * scale + oy, 0.0, 0.0, float(p[2]) if len(p) >= 3 else 0.0)
                for p in ring if len(p) >= 2
            ]

        for s in annotations.get("shapes") or []:
            if not isinstance(s, dict):
                continue
            if _parse_sheet_key(str(s.get("sheet_id") or "")) != scene_sheet_key:
                continue
            cond = cond_by_id.get(s.get("condition_id"))
            tag = (cond or {}).get("finish_tag") or (cond or {}).get("name") or ""
            color = cond_color.get(s.get("condition_id"), OT_COLOR_LABELS)
            role = s.get("measure_role") or "floor_area"
            verts = s.get("verts_norm") or []
            cad_w = s.get("cad_world") if isinstance(s.get("cad_world"), dict) else None
            cad_ents: list[dict[str, Any]] = []
            if cad_w:
                if isinstance(cad_w.get("entities"), list) and cad_w["entities"]:
                    cad_ents = [e for e in cad_w["entities"] if isinstance(e, dict)]
                elif isinstance(cad_w.get("entity"), dict):
                    cad_ents = [cad_w["entity"]]

            if role == "count":
                at = None
                if cad_ents:
                    ce = cad_ents[0]
                    if ce.get("type") in ("CIRCLE", "ARC", "ELLIPSE"):
                        at = (float(ce["cx"]) * scale + ox, float(ce["cy"]) * scale + oy)
                    elif ce.get("type") in ("INSERT", "TEXT", "MTEXT"):
                        at = (float(ce["x"]) * scale + ox, float(ce["y"]) * scale + oy)
                if at is None and cad_w and isinstance(cad_w.get("outer") or cad_w.get("pts"), list):
                    src_pts = cad_w.get("outer") or cad_w.get("pts")
                    if src_pts:
                        at = (float(src_pts[0][0]) * scale + ox, float(src_pts[0][1]) * scale + oy)
                if at is None and verts:
                    at = norm_to_out(verts[0])
                if at is None:
                    continue
                lay = _ensure_layer(_ot_layer_name(tag, "COUNT"), aci=color)
                r_out = 0.5 * (UNIT_METERS["ft"] / target_m)
                space.add_circle(at, radius=r_out, dxfattribs={"layer": lay, "color": color})
            elif role in ("surface_area", "linear"):
                lay = _ensure_layer(_ot_layer_name(tag, "LINEAR" if role == "linear" else "WALL"), aci=color)
                if cad_ents:
                    for ce in cad_ents:
                        _emit_entity(space, {**ce, "layer": lay, "aci": color, "color": None}, scale, ox, oy)
                    continue
                raw_ring = cad_w.get("outer") or cad_w.get("pts") if cad_w else None
                if isinstance(raw_ring, list) and len(raw_ring) >= 2:
                    dxf_pts = _world_ring_out(raw_ring)
                elif len(verts) >= 2:
                    dxf_pts = [(*norm_to_out(v), 0.0, 0.0, 0.0) for v in verts]
                else:
                    continue
                space.add_lwpolyline(dxf_pts, format="xyseb", close=False, dxfattribs={"layer": lay, "color": color})
            elif role in ("floor_area", "deduct"):
                if role == "deduct" and s.get("cuts_shape_id"):
                    continue
                lay = _ensure_layer(_ot_layer_name(tag, "DEDUCT" if role == "deduct" else ""), aci=color)
                raw_ring = cad_w.get("outer") or cad_w.get("pts") if cad_w else None
                holes_dxf: list[list[tuple[float, float, float, float, float]]] = []
                if isinstance(raw_ring, list) and len(raw_ring) >= 2:
                    dxf_pts = _world_ring_out(raw_ring)
                    pts_2d = [(p[0], p[1]) for p in dxf_pts]
                    holes_dxf = [_world_ring_out(h) for h in (cad_w.get("holes") or []) if isinstance(h, list) and len(h) >= 2]
                    space.add_lwpolyline(dxf_pts, format="xyseb", close=True, dxfattribs={"layer": lay, "color": color})
                elif cad_ents:
                    for ce in cad_ents:
                        _emit_entity(space, {**ce, "layer": lay, "aci": color, "color": None}, scale, ox, oy)
                        for h in (ce.get("holes") or []):
                            if isinstance(h, list) and len(h) >= 2:
                                holes_dxf.append(_world_ring_out(h))
                    if not holes_dxf and cad_w:
                        for h in (cad_w.get("holes") or []):
                            if isinstance(h, list) and len(h) >= 2:
                                holes_dxf.append(_world_ring_out(h))
                    if verts:
                        pts_2d = [norm_to_out(v) for v in verts]
                    elif isinstance(cad_ents[0].get("pts"), list) and len(cad_ents[0]["pts"]) >= 2:
                        pts_2d = [(float(p[0]) * scale + ox, float(p[1]) * scale + oy) for p in cad_ents[0]["pts"] if len(p) >= 2]
                    elif cad_ents[0].get("type") == "CIRCLE":
                        pts_2d = [(float(cad_ents[0]["cx"]) * scale + ox, float(cad_ents[0]["cy"]) * scale + oy)]
                    else:
                        pts_2d = []
                elif len(verts) >= 3:
                    pts_2d = [norm_to_out(v) for v in verts]
                    dxf_pts = [(x, y, 0.0, 0.0, 0.0) for x, y in pts_2d]
                    space.add_lwpolyline(dxf_pts, format="xyseb", close=True, dxfattribs={"layer": lay, "color": color})
                else:
                    continue
                if not holes_dxf:
                    holes_dxf = [
                        [(*norm_to_out(v), 0.0, 0.0, 0.0) for v in h]
                        for h in (s.get("verts_norm_holes") or [])
                        if isinstance(h, list) and len(h) >= 3
                    ]
                if holes_dxf:
                    h_lay = _ensure_layer(_ot_layer_name(tag, "HOLE"), aci=OT_COLOR_HOLE)
                    for hp in holes_dxf:
                        space.add_lwpolyline(hp, format="xyseb", close=True, dxfattribs={"layer": h_lay, "color": OT_COLOR_HOLE})
                if role == "floor_area" and pts_2d and isinstance(s.get("label"), str) and s["label"].strip():
                    l_lay = _ensure_layer(f"{OT_PREFIX}-LABELS", aci=OT_COLOR_LABELS)
                    cx, cy = _polygon_centroid(pts_2d)
                    space.add_text(
                        s["label"].strip().replace("\r", " ").replace("\n", " "),
                        dxfattribs={"layer": l_lay, "color": OT_COLOR_LABELS, "height": text_h},
                    ).set_placement((cx, cy))

    x_cursor = 0.0
    used_layout_names = {"MODEL", "LAYOUT1"}
    for idx, scene in enumerate(scene_list):
        sc_units = str((scene.get("units") or {}).get("code") or target_code).lower()
        sc_m = float((scene.get("units") or {}).get("meters_per_unit") or UNIT_METERS.get(sc_units, target_m))
        scale = sc_m / target_m

        # Register layers
        for lay in scene.get("layers") or []:
            _ensure_layer(
                str(lay.get("name") or "0"),
                aci=int(lay.get("aci") or 7),
                color_hex=lay.get("color"),
                linetype=str(lay.get("linetype") or "CONTINUOUS"),
                lineweight_mm=float(lay.get("lineweight_mm") or 0.25),
                on=bool(lay.get("on", True)),
                frozen=bool(lay.get("frozen", False)),
                locked=bool(lay.get("locked", False)),
            )

        # Register blocks (if include_cad)
        if include_cad:
            for bname, bdef in (scene.get("blocks") or {}).items():
                safe_bn = _sanitize_symbol_name(bname, "BLK")
                if safe_bn not in doc.blocks:
                    base = bdef.get("base") or [0.0, 0.0]
                    blk = doc.blocks.new(safe_bn, base_point=(float(base[0]) * scale, float(base[1]) * scale))
                    for ce in bdef.get("entities") or []:
                        _emit_entity(blk, ce, scale, 0.0, 0.0)

        if len(scene_list) == 1 or combined:
            space = doc.modelspace()
            frame = scene.get("frame") or scene.get("extents") or {"minX": 0.0, "minY": 0.0, "maxX": 100.0, "maxY": 100.0}
            ox = (x_cursor - float(frame["minX"]) * scale) if combined and idx > 0 else 0.0
            oy = (-float(frame["minY"]) * scale) if combined and idx > 0 else 0.0
            if include_cad:
                for ent in scene.get("entities") or []:
                    _emit_entity(space, ent, scale, ox, oy)
            _emit_takeoff(space, scene, scale, ox, oy)
            if combined:
                fw_out = max(1.0, (float(frame["maxX"]) - float(frame["minX"])) * scale)
                x_cursor += fw_out * 1.15
        else:
            raw_lname = _sanitize_symbol_name(str(scene.get("sheet_no") or scene.get("layout") or f"Sheet-{idx + 1}"), f"Sheet-{idx + 1}")
            lname = raw_lname
            sfx = 2
            while lname.upper() in used_layout_names:
                lname = f"{raw_lname[:56]}_{sfx}"
                sfx += 1
            used_layout_names.add(lname.upper())
            space = doc.layouts.new(lname)
            if include_cad:
                for ent in scene.get("entities") or []:
                    _emit_entity(space, ent, scale, 0.0, 0.0)
            _emit_takeoff(space, scene, scale, 0.0, 0.0)

    out_stream = io.StringIO()
    doc.write(out_stream)
    return out_stream.getvalue().encode("utf-8")


def export_cad_dwg_bytes(dxf_bytes: bytes, *, version: str = "ACAD2018") -> tuple[bytes, dict[str, Any]]:
    """Convert exported DXF bytes into native DWG bytes via ``reading.cad.dxf_to_dwg``."""
    from reading import cad as reading_cad

    return reading_cad.dxf_to_dwg(dxf_bytes, version=version)


def _cli() -> None:
    parser = argparse.ArgumentParser(description="Native CAD ibk-cad-scene/1 parser CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_parse = sub.add_parser("parse", help="Parse a DXF file into an ibk-cad-manifest/1 bundle")
    p_parse.add_argument("input_dxf")
    p_parse.add_argument("out_manifest")
    p_parse.add_argument("--max-entities", type=int, default=0)
    p_parse.add_argument("--progress-file", default=None)
    p_parse.add_argument("--preview-dir", default=None)
    p_parse.add_argument("--meta-out", "--meta", dest="meta_out", default=None)
    p_parse.add_argument("--frames-json", default=None)
    p_parse.add_argument("--bundle-dir", default=None)
    p_parse.add_argument("--stem", default=None)
    p_parse.add_argument("--orig-name", default=None)
    p_parse.add_argument("--orig-sha256", default=None)
    p_parse.add_argument("--converted-from", default="dxf")

    ns = parser.parse_args()
    if ns.cmd == "parse":
        try:
            in_path = Path(ns.input_dxf)
            raw_bytes = in_path.read_bytes()
            orig_sha = ns.orig_sha256 or hashlib.sha256(raw_bytes).hexdigest()
            orig_name = ns.orig_name or in_path.name
            explicit_frames = None
            if ns.frames_json:
                explicit_frames = json.loads(Path(ns.frames_json).read_text(encoding="utf-8"))
            scenes, report = parse_dxf_to_scenes(
                raw_bytes,
                orig_name,
                max_entities=int(ns.max_entities or 0),
                progress_file=ns.progress_file,
                preview_dir=ns.preview_dir,
                explicit_norm_frames=explicit_frames,
            )
            out_manifest_path = Path(ns.out_manifest)
            bundle_dir = Path(ns.bundle_dir) if ns.bundle_dir else out_manifest_path.parent
            if ns.stem:
                stem = ns.stem
            elif out_manifest_path.name.lower().endswith(".cad"):
                stem = out_manifest_path.stem
            else:
                stem = Path(orig_name).stem
            manifest = write_cad_bundle(
                bundle_dir,
                stem,
                scenes,
                orig_name=orig_name,
                orig_sha256=orig_sha,
                converted_from=ns.converted_from,
                split_mode=report["split_mode"],
                cad_meta=report.get("cad_meta"),
            )
            bundle_manifest_path = (bundle_dir / manifest["name"]).resolve()
            if out_manifest_path.resolve() != bundle_manifest_path:
                _atomic_write_bytes(out_manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
            if ns.meta_out and isinstance(report.get("cad_meta"), dict):
                _atomic_write_bytes(Path(ns.meta_out), json.dumps(report["cad_meta"], ensure_ascii=False).encode("utf-8"))
            print(json.dumps({
                "ok": True,
                "name": manifest["name"],
                "pages": manifest["pages"],
                "split_mode": manifest["split_mode"],
                "sheets": report["sheets"],
                "cad_meta": report.get("cad_meta"),
            }, ensure_ascii=False))
        except TooComplex as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            sys.exit(1)
        except MemoryError:
            print(json.dumps({"ok": False, "error": "the drawing is too complex to draw within the memory limit"}))
            sys.exit(1)
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": str(exc).strip() or "the drawing could not be read"}))
            sys.exit(1)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).strip()
            print(json.dumps({"ok": False, "error": msg or type(exc).__name__}))
            sys.exit(1)


if __name__ == "__main__":
    _cli()
