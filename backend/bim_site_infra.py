"""Generalized Site Plan Registration & Full Site Infrastructure 3D BIM Synthesis.

Registers architectural/civil site plans (``A1-*``, ``SITE PLAN``, ``CUT & FILL``,
``DETAIL AREA ENTRANCE`` / ``PAGAR``) onto the main building's world-meter structural
grid — even when the site plan is drawn rotated (e.g. north-up at ``-15°``) and at
smaller scales (``1:150``–``1:500``).

From the registered site plan's vector geometry, zone labels, and spot elevations,
synthesizes:
  - Public access road, sidewalks, lane/crosswalk markings, and roadside shoulders
  - Sloped entrance/exit ramps (``polygon_3d_m``) and upper drop-off driveway loop
  - Parking lot with painted stall markings
  - Concrete curbs (``KANSTIN``) and open/grated ``U-DITCH`` drainage channels
  - Retaining walls and concentric curved stepped amphitheater / planter terraces
  - Canted sports / basketball court with painted court markings and 3D hoops
  - Accurately placed & elevated site structures: Canteen (with canted sloped roof),
    connecting corridor & pergola canopies, Guardhouse (Pos Satpam), Utility Building
    (Ruang Utilitas), polygonal precast perimeter fence, and Entrance/Exit Portals
  - Collision-free contextual trees and indoor courtyard gardens

When no vector site plan can be grid-registered (e.g. synthetic tests or drawing sets
without a site plan), gracefully falls back to a clean building-bbox site package.
"""
from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import bim_model
import pdfdoc
import store

log = logging.getLogger("spline.bim_site_infra")

_SITE_SHEET_KW = (
    "site", "block", "blok", "situasi", "tapak", "cut & fill", "cut and fill",
    "entrance", "pagar", "a1-", "a0-", "a14-", "str-01-39",
)
_SITE_CANTEEN_RE = re.compile(r"\b(kantin|canteen|cafeteria)\b", re.IGNORECASE)
_SITE_GUARDHOUSE_RE = re.compile(r"\b(pos\s*(?:jaga|satpam)|guard\s*house|guardhouse|security\s*post)\b", re.IGNORECASE)
_SITE_UTILITY_RE = re.compile(r"\b(utilitas|utility|pump\s*house|genset|sampah|substation)\b", re.IGNORECASE)
_SITE_FENCE_RE = re.compile(r"\b(pagar|fence|portal|gate\s*house|entrance)\b", re.IGNORECASE)
_ELV_NUM_RE = re.compile(r"(?:ELV\.?\s*)?([+-]?\d+\.\d{2})\b", re.IGNORECASE)


def _num(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _r3(v: float) -> float:
    return round(float(v), 3)


def _r4(v: float) -> float:
    return round(float(v), 4)


def _rect_poly(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    return [
        [_r4(x0), _r4(y0)],
        [_r4(x1), _r4(y0)],
        [_r4(x1), _r4(y1)],
        [_r4(x0), _r4(y1)],
    ]


def _oriented_rect(
    cx: float,
    cy: float,
    ux: float,
    uy: float,
    half_len: float,
    half_w: float,
) -> list[list[float]]:
    """Return 4-corner polygon centered at (cx, cy) along unit vector (ux, uy)."""
    nx, ny = -uy, ux
    return [
        [_r4(cx - ux * half_len - nx * half_w), _r4(cy - uy * half_len - ny * half_w)],
        [_r4(cx + ux * half_len - nx * half_w), _r4(cy + uy * half_len - ny * half_w)],
        [_r4(cx + ux * half_len + nx * half_w), _r4(cy + uy * half_len + ny * half_w)],
        [_r4(cx - ux * half_len + nx * half_w), _r4(cy - uy * half_len + ny * half_w)],
    ]


def _point_in_poly(px: float, py: float, poly: Sequence[Sequence[float]]) -> bool:
    if len(poly) < 3:
        return False
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _grid_maps(bim: Mapping[str, Any]) -> tuple[dict[str, float], dict[str, float]]:
    gx: dict[str, float] = {}
    gy: dict[str, float] = {}
    for g in bim.get("grids") or []:
        if not isinstance(g, Mapping):
            continue
        lbl = str(g.get("label") or "").strip().upper()
        if not lbl:
            continue
        axis = str(g.get("axis") or "").strip().lower()
        coord = _num(g.get("coord_m"), 0.0)
        if axis == "x":
            gx[lbl] = coord
        elif axis == "y":
            gy[lbl] = coord
    return gx, gy


def _building_bounds(bim: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    gx, gy = _grid_maps(bim)
    if len(gx) >= 2 and len(gy) >= 2:
        xs = sorted(gx.values())
        ys = sorted(gy.values())
        return xs[0], xs[-1], ys[0], ys[-1]
    els = bim.get("elements") or []
    wxs = [c for e in els if e.get("kind") == "wall" and not e.get("site_structure") for c in (_num(e.get("x1_m")), _num(e.get("x2_m")))]
    wys = [c for e in els if e.get("kind") == "wall" and not e.get("site_structure") for c in (_num(e.get("y1_m")), _num(e.get("y2_m")))]
    if wxs and wys:
        return min(wxs), max(wxs), min(wys), max(wys)
    return None


def _site_reference_floor(bim: Mapping[str, Any]) -> tuple[int, float]:
    """Return ``(floor_index, base_elevation_m)`` used as reference floor for site elements."""
    els = bim.get("elements") or []
    wall_floors = sorted({
        int(_num(e.get("floor_index"), 0))
        for e in els
        if e.get("kind") == "wall" and not e.get("site_structure")
    })
    site_fl = wall_floors[0] if wall_floors else int(_num(bim.get("ground_index"), 0))
    elev_m, _h = bim_model.level_elevation_and_height(bim, site_fl)
    return site_fl, float(elev_m)


# ── Rotated 2D Similarity Grid Registration ──────────────────────────────────


def fit_rotated_grid_transform(
    words: Sequence[Sequence[Any]],
    grids: Sequence[Mapping[str, Any]] | Mapping[str, Any],
) -> dict[str, Any] | None:
    """Fit an orthonormal rotated 2D similarity transform ``PDF (x, y) <-> World (x_m, y_m)``.

    Works on both axis-aligned and rotated site plans (e.g. north-up at ``-15°``) at any
    metric drawing scale between ``1:50`` and ``1:1000`` (``1.5 .. 45 pt/m``).
    ``words`` follows the ``pdfdoc.words`` tuple format ``(x0, y0, x1, y1, text, ...)``.
    """
    if isinstance(grids, Mapping):
        gx, gy = _grid_maps(grids)
    else:
        gx, gy = _grid_maps({"grids": grids})
    if len(gx) < 3 or len(gy) < 2:
        return None

    w_by_lbl: dict[str, list[tuple[float, float]]] = {}
    for w in words or []:
        if not isinstance(w, (list, tuple)) or len(w) < 5:
            continue
        s = str(w[4] or "").strip().upper()
        if s in gx or s in gy:
            cx = 0.5 * (_num(w[0]) + _num(w[2]))
            cy = 0.5 * (_num(w[1]) + _num(w[3]))
            w_by_lbl.setdefault(s, []).append((cx, cy))

    x_keys = sorted((k for k in gx if k in w_by_lbl), key=lambda k: gx[k])
    y_keys = sorted((k for k in gy if k in w_by_lbl), key=lambda k: gy[k])
    if len(x_keys) < 3 or len(y_keys) < 2:
        return None

    # Limit per-label candidates to avoid combinatorial blowup on noisy sheets
    cand_x = {k: w_by_lbl[k][:12] for k in x_keys}
    cand_y = {k: w_by_lbl[k][:12] for k in y_keys}

    best_x: tuple[dict[str, tuple[float, float]], float, tuple[float, float], float] | None = None
    for i, k1 in enumerate(x_keys):
        for k2 in x_keys[i + 1:]:
            span_m = gx[k2] - gx[k1]
            if span_m < 6.0:
                continue
            for p1 in cand_x[k1]:
                for p2 in cand_x[k2]:
                    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                    L = math.hypot(dx, dy)
                    if L < 30.0:
                        continue
                    sc = L / span_m
                    if not (1.5 <= sc <= 45.0):
                        continue
                    ux = (dx / L, dy / L)
                    tol = max(3.5, sc * 0.35)
                    inliers: dict[str, tuple[float, float]] = {}
                    err_sum = 0.0
                    for k in x_keys:
                        ex = p1[0] + ux[0] * sc * (gx[k] - gx[k1])
                        ey = p1[1] + ux[1] * sc * (gx[k] - gx[k1])
                        best_p = min(cand_x[k], key=lambda p: math.hypot(p[0] - ex, p[1] - ey))
                        err = math.hypot(best_p[0] - ex, best_p[1] - ey)
                        if err <= tol:
                            inliers[k] = best_p
                            err_sum += err
                    if len(inliers) >= 3:
                        score = len(inliers) * 100.0 - err_sum / len(inliers)
                        if best_x is None or score > best_x[3]:
                            best_x = (inliers, sc, ux, score)

    if best_x is None:
        return None

    x_inliers, sc, ux, _ = best_x
    xk_min = min(x_inliers, key=lambda k: gx[k])
    xk_max = max(x_inliers, key=lambda k: gx[k])
    dx = x_inliers[xk_max][0] - x_inliers[xk_min][0]
    dy = x_inliers[xk_max][1] - x_inliers[xk_min][1]
    L = math.hypot(dx, dy)
    if L < 1e-3 or abs(gx[xk_max] - gx[xk_min]) < 1e-3:
        return None
    sc = L / (gx[xk_max] - gx[xk_min])
    ux = (dx / L, dy / L)

    best_y: tuple[dict[str, tuple[float, float]], tuple[float, float], float] | None = None
    tol_y = max(3.5, sc * 0.35)
    for sgn in (1.0, -1.0):
        uy = (-ux[1] * sgn, ux[0] * sgn)
        for ky in y_keys:
            for py in cand_y[ky]:
                inliers_y: dict[str, tuple[float, float]] = {}
                err_sum = 0.0
                for k in y_keys:
                    ex = py[0] + uy[0] * sc * (gy[k] - gy[ky])
                    ey = py[1] + uy[1] * sc * (gy[k] - gy[ky])
                    best_p = min(cand_y[k], key=lambda p: math.hypot(p[0] - ex, p[1] - ey))
                    err = math.hypot(best_p[0] - ex, best_p[1] - ey)
                    if err <= tol_y:
                        inliers_y[k] = best_p
                        err_sum += err
                if len(inliers_y) >= 2:
                    score = len(inliers_y) * 100.0 - err_sum / len(inliers_y)
                    if best_y is None or score > best_y[2]:
                        best_y = (inliers_y, uy, score)

    if best_y is None:
        return None

    y_inliers, uy, _ = best_y
    cu = sum((p[0] * ux[0] + p[1] * ux[1] - gx[k] * sc) for k, p in x_inliers.items()) / len(x_inliers)
    cv = sum((p[0] * uy[0] + p[1] * uy[1] - gy[k] * sc) for k, p in y_inliers.items()) / len(y_inliers)
    ox = cu * ux[0] + cv * uy[0]
    oy = cu * ux[1] + cv * uy[1]

    def pdf_to_world(px: float, py: float) -> tuple[float, float]:
        rx, ry = px - ox, py - oy
        return (
            (rx * ux[0] + ry * ux[1]) / sc,
            (rx * uy[0] + ry * uy[1]) / sc,
        )

    def world_to_pdf(wx: float, wy: float) -> tuple[float, float]:
        return (
            ox + sc * (wx * ux[0] + wy * uy[0]),
            oy + sc * (wx * ux[1] + wy * uy[1]),
        )

    return {
        "ox": round(ox, 4),
        "oy": round(oy, 4),
        "scale": round(sc, 6),
        "ux": (round(ux[0], 8), round(ux[1], 8)),
        "uy": (round(uy[0], 8), round(uy[1], 8)),
        "nx": len(x_inliers),
        "ny": len(y_inliers),
        "rotation_deg": round(math.degrees(math.atan2(ux[1], ux[0])), 3),
        "pdf_to_world": pdf_to_world,
        "world_to_pdf": world_to_pdf,
    }


def fit_rotated_grid_transform_page(page: Any, grids: Sequence[Mapping[str, Any]] | Mapping[str, Any]) -> dict[str, Any] | None:
    """Convenience wrapper extracting ``pdfdoc.words(page)`` and calling ``fit_rotated_grid_transform``."""
    try:
        words = pdfdoc.words(page)
    except Exception:  # noqa: BLE001
        return None
    return fit_rotated_grid_transform(words, grids)


# ── Site Plan Sheet Discovery & Vector Extraction ────────────────────────────


def _sheet_match_entries(
    bim: Mapping[str, Any],
    target_sheets: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    entries: list[dict[str, str]] = []
    aligns = bim.get("sheet_alignments") if isinstance(bim.get("sheet_alignments"), Mapping) else {}
    for src in (target_sheets or [], aligns.values()):
        for item in src:
            if not isinstance(item, Mapping):
                continue
            sno = str(item.get("sheet_no") or "").strip().upper()
            stitle = str(item.get("sheet_title") or item.get("title") or "").strip()
            key = (sno, stitle.lower())
            if (sno or stitle) and key not in seen:
                seen.add(key)
                entries.append({"sheet_no": sno, "sheet_title": stitle})
    return entries


def _discover_site_pdf_pages(
    project_id: str,
    target_sheets: Sequence[Mapping[str, Any]],
) -> list[tuple[Path, int, str]]:
    """Return candidate ``(pdf_path, zero_based_page, label)`` tuples for site/entrance/cut-fill sheets."""
    candidates: list[tuple[Path, int, str]] = []
    seen: set[tuple[str, int]] = set()

    proj_dir = store.PROJECTS_DIR / project_id
    src_dir = proj_dir / "source"
    if not src_dir.is_dir():
        return candidates

    # 1. Explicit site sheets from target_sheets
    for sh in target_sheets or []:
        blob = f"{sh.get('sheet_no') or ''} {sh.get('title') or ''} {sh.get('sheet_title') or ''} {sh.get('layout') or ''}".lower()
        if not any(k in blob for k in _SITE_SHEET_KW):
            continue
        sid = str(sh.get("sheet_id") or "")
        if not sid:
            continue
        if "#" in sid:
            fn, pstr = sid.rsplit("#", 1)
            pg = max(0, int(_num(pstr, 1)) - 1)
        else:
            fn, pg = sid, 0
        pdf_p = src_dir / fn
        if pdf_p.is_file() and pdf_p.suffix.lower() == ".pdf":
            key = (str(pdf_p.resolve()), pg)
            if key not in seen:
                seen.add(key)
                candidates.append((pdf_p, pg, str(sh.get("sheet_no") or f"{fn}#{pg + 1}")))

    # 2. Fast scan of project source PDFs (site plans are normally in the first 6 pages;
    #    also check entrance/cut-fill pages if present)
    for pdf_p in sorted(src_dir.glob("*.pdf")):
        try:
            with pdfdoc.open(pdf_p) as doc:
                n_pages = len(doc)
                # Always inspect first 6 pages (A1-001 / A1-002 / Site Plan live here)
                probe_pages = list(range(min(6, n_pages)))
                for pg in probe_pages:
                    key = (str(pdf_p.resolve()), pg)
                    if key in seen:
                        continue
                    words = pdfdoc.words(doc[pg])
                    txt = " ".join(str(w[4] or "") for w in words).upper()
                    if any(k in txt for k in ("SITE PLAN", "SITUASI", "TAPAK", "BLOCK PLAN", "BLOK PLAN")):
                        seen.add(key)
                        m_no = re.search(r"\b(A\d+-\d+|STR-\d+-\d+)\b", txt)
                        lbl = m_no.group(1) if m_no else f"{pdf_p.name}#{pg + 1}"
                        candidates.append((pdf_p, pg, lbl))
        except Exception:  # noqa: BLE001
            log.debug("bim_site_infra: skipping unreadable PDF %s", pdf_p, exc_info=True)

    return candidates


def _extract_world_segments(page: Any, tf: Mapping[str, Any], *, min_len_m: float = 2.5) -> list[tuple[float, float, float, float, float]]:
    """Extract deduplicated long world-meter line segments ``(x1, y1, x2, y2, length_m)`` inside drawing frame."""
    p2w = tf["pdf_to_world"]
    pw = float(page.rect.width)
    ph = float(page.rect.height)
    # Exclude titleblock (right 15%) and thin sheet borders
    x_max_pt = pw * 0.855
    margin_pt = min(pw, ph) * 0.02

    try:
        dwgs = pdfdoc.drawings(page)
    except Exception:  # noqa: BLE001
        return []

    seen: set[tuple[int, int, int, int]] = set()
    segs: list[tuple[float, float, float, float, float]] = []
    for d in dwgs:
        for it in (d.get("items") or []):
            if not it or it[0] != "l" or len(it) < 3:
                continue
            p1, p2 = it[1], it[2]
            if (
                p1.x > x_max_pt or p2.x > x_max_pt
                or p1.x < margin_pt or p2.x < margin_pt
                or p1.y < margin_pt or p2.y < margin_pt
                or p1.y > ph - margin_pt or p2.y > ph - margin_pt
            ):
                continue
            w1 = p2w(p1.x, p1.y)
            w2 = p2w(p2.x, p2.y)
            L = math.hypot(w2[0] - w1[0], w2[1] - w1[1])
            if L < min_len_m:
                continue
            k1 = (int(round(w1[0] * 5)), int(round(w1[1] * 5)), int(round(w2[0] * 5)), int(round(w2[1] * 5)))
            k2 = (k1[2], k1[3], k1[0], k1[1])
            if k1 in seen or k2 in seen:
                continue
            seen.add(k1)
            segs.append((w1[0], w1[1], w2[0], w2[1], L))
    segs.sort(key=lambda s: -s[4])
    return segs


def _extract_zone_anchors_and_elevs(
    words: Sequence[Sequence[Any]],
    tf: Mapping[str, Any],
) -> tuple[dict[str, list[tuple[float, float]]], list[tuple[float, float, float]]]:
    """Return ``(anchors_by_zone, spot_elevations[(wx, wy, elv_m)])`` in world meters."""
    p2w = tf["pdf_to_world"]
    anchors: dict[str, list[tuple[float, float]]] = {}
    elevs: list[tuple[float, float, float]] = []

    zone_keywords: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("entrance", ("ENTRANCE", "MASUK")),
        ("exit", ("EXIT", "KELUAR")),
        ("road", ("JALAN", "BAMBU", "ROAD", "STREET")),
        ("parking", ("PARKIR", "PARKING")),
        ("court", ("LAPANGAN", "BASKET", "COURT")),
        ("canteen", ("KANTIN", "CANTEEN", "CAFETERIA")),
        ("amphitheater", ("AMPHI", "AMPHITHEATER")),
        ("utility", ("SAMPAH", "GENSET", "UTILITAS", "UTILITY")),
        ("guardhouse", ("SATPAM", "JAGA", "GUARD")),
        ("drainage", ("U-DITCH", "DITCH", "DRAIN")),
        ("curb", ("KANSTIN", "CURB")),
        ("fence", ("PAGAR", "FENCE", "PORTAL")),
    )

    for w in words or []:
        if len(w) < 5:
            continue
        raw = str(w[4] or "").strip()
        if not raw:
            continue
        up = raw.upper()
        cx = 0.5 * (_num(w[0]) + _num(w[2]))
        cy = 0.5 * (_num(w[1]) + _num(w[3]))
        wx, wy = p2w(cx, cy)

        for zname, kws in zone_keywords:
            if any(k in up for k in kws):
                anchors.setdefault(zname, []).append((wx, wy))

        # Parse numeric spot elevations like -2.94, -0.49, -1.49, -0.17, -2.80
        m = _ELV_NUM_RE.fullmatch(raw)
        if m:
            val = _num(m.group(1), 999.0)
            if -10.0 <= val <= 10.0:
                elevs.append((wx, wy, val))

    return anchors, elevs


def _pick_outer_anchor(pts: Sequence[tuple[float, float]], bx0: float, bx1: float, by0: float, by1: float) -> tuple[float, float] | None:
    """Prefer an anchor outside the main building footprint ``[bx0..bx1] x [by0..by1]``."""
    if not pts:
        return None
    outer = [p for p in pts if not (bx0 <= p[0] <= bx1 and by0 <= p[1] <= by1)]
    chosen = outer or list(pts)
    return (
        sum(p[0] for p in chosen) / len(chosen),
        sum(p[1] for p in chosen) / len(chosen),
    )


def _best_segment_near(
    segs: Sequence[tuple[float, float, float, float, float]],
    *,
    x_range: tuple[float, float],
    y_range: tuple[float, float],
    min_len: float = 5.0,
    orient: str = "any",  # "h" (E-W), "v" (N-S), "diag"
) -> tuple[float, float, float, float, float] | None:
    best = None
    for s in segs:
        x1, y1, x2, y2, L = s
        if L < min_len:
            continue
        mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
        if not (x_range[0] <= mx <= x_range[1] and y_range[0] <= my <= y_range[1]):
            continue
        dx, dy = abs(x2 - x1), abs(y2 - y1)
        if orient == "h" and dx < dy * 2.5:
            continue
        if orient == "v" and dy < dx * 2.5:
            continue
        if orient == "diag" and (dx < 3.0 or dy < 3.0 or (dx / max(dy, 0.01)) < 0.25 or (dx / max(dy, 0.01)) > 4.0):
            continue
        if best is None or L > best[4]:
            best = s
    return best


def extract_site_plan_layout(
    project_id: str,
    bim: Mapping[str, Any],
    target_sheets: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Discover, grid-register, and extract drawing-driven site layout & elevations."""
    bounds = _building_bounds(bim)
    if bounds is None:
        return {"registered": False, "source_sheets": [], "anchors": {}, "elevations_m": {}}
    bx0, bx1, by0, by1 = bounds

    candidates = _discover_site_pdf_pages(project_id, target_sheets)
    if not candidates:
        return {"registered": False, "source_sheets": [], "anchors": {}, "elevations_m": {}}

    registered_pages: list[tuple[Path, int, str, dict[str, Any], list[Any]]] = []
    for pdf_p, pg, lbl in candidates:
        try:
            with pdfdoc.open(pdf_p) as doc:
                if pg >= len(doc):
                    continue
                page = doc[pg]
                words = pdfdoc.words(page)
                tf = fit_rotated_grid_transform(words, bim)
                if tf is not None:
                    registered_pages.append((pdf_p, pg, lbl, tf, words))
        except Exception:  # noqa: BLE001
            log.debug("bim_site_infra: grid fit failed on %s#%d", pdf_p.name, pg + 1, exc_info=True)

    if not registered_pages:
        return {"registered": False, "source_sheets": [], "anchors": {}, "elevations_m": {}}

    # Prefer highest grid inlier count, then largest scale (1:150 / 1:200 over 1:500)
    registered_pages.sort(key=lambda r: (r[3]["nx"] + r[3]["ny"], r[3]["scale"]), reverse=True)

    merged_anchors: dict[str, list[tuple[float, float]]] = {}
    merged_elevs: list[tuple[float, float, float]] = []
    source_sheets: list[str] = []

    for _pdf_p, _pg, lbl, tf, words in registered_pages:
        if lbl not in source_sheets:
            source_sheets.append(lbl)
        anc, elvs = _extract_zone_anchors_and_elevs(words, tf)
        for k, pts in anc.items():
            merged_anchors.setdefault(k, []).extend(pts)
        merged_elevs.extend(elvs)

    # Extract vector linework from the primary (highest-detail) site plan page.
    # Prefer a page that has ENTRANCE/PARKIR/EXIT (upper site plan A1-002) if tied on inliers.
    primary = registered_pages[0]
    for cand in registered_pages:
        if cand[3]["nx"] + cand[3]["ny"] >= primary[3]["nx"] + primary[3]["ny"] and cand[3]["scale"] >= primary[3]["scale"] * 0.9:
            txt = " ".join(str(w[4] or "").upper() for w in cand[4])
            if "PARKIR" in txt or "ENTRANCE" in txt or "EXIT" in txt:
                primary = cand
                break

    prim_pdf, prim_pg, prim_lbl, prim_tf, _prim_words = primary
    with pdfdoc.open(prim_pdf) as doc:
        segs = _extract_world_segments(doc[prim_pg], prim_tf, min_len_m=2.5)

    # Resolve key zone anchors outside main building
    entrance_pt = _pick_outer_anchor(merged_anchors.get("entrance") or [], bx0, bx1, by0, by1)
    exit_pt = _pick_outer_anchor(merged_anchors.get("exit") or [], bx0, bx1, by0, by1)
    parking_pt = _pick_outer_anchor(merged_anchors.get("parking") or [], bx0, bx1, by0, by1)
    court_pt = _pick_outer_anchor(merged_anchors.get("court") or [], bx0, bx1, by0, by1)
    canteen_pt = _pick_outer_anchor(merged_anchors.get("canteen") or [], bx0, bx1, by0, by1)
    utility_pt = _pick_outer_anchor(merged_anchors.get("utility") or [], bx0, bx1, by0, by1)
    amphi_pt = _pick_outer_anchor(merged_anchors.get("amphitheater") or [], bx0, bx1, by0, by1)

    # Resolve spot elevations from parsed text (or site defaults relative to ground)
    def _nearest_elev(pt: tuple[float, float] | None, default_val: float, max_dist: float = 12.0) -> float:
        if pt is None or not merged_elevs:
            return default_val
        cand = min(merged_elevs, key=lambda e: math.hypot(e[0] - pt[0], e[1] - pt[1]))
        if math.hypot(cand[0] - pt[0], cand[1] - pt[1]) <= max_dist:
            return cand[2]
        return default_val

    lower_elv = _nearest_elev(court_pt, -2.94)
    canteen_elv = _nearest_elev(canteen_pt, round(lower_elv + 0.14, 2))
    upper_elv = _nearest_elev(parking_pt, -0.49)
    road_elv = -1.49 if upper_elv > -1.0 else round(upper_elv - 1.0, 2)
    dropoff_elv = -0.17 if upper_elv > -1.0 else round(upper_elv + 0.32, 2)
    corridor_elv = round(lower_elv + 0.16, 2)

    # Extract key vector boundaries in world meters from the registered site plan
    # 1. Frontage / Road edge segment (between EXIT and ENTRANCE, strictly outside main building west edge)
    frontage_seg = _best_segment_near(
        segs,
        x_range=(bx0 - 16.0, bx0 - 0.5),
        y_range=(by0 - 30.0, by0 - 4.0),
        min_len=8.0,
        orient="diag",
    )
    # 2. Retaining wall / amphitheater crest segment
    retaining_seg = _best_segment_near(
        segs,
        x_range=(bx0 + 1.5, bx0 + 8.0),
        y_range=(by0 - 24.0, by0 - 3.0),
        min_len=10.0,
        orient="v",
    )
    # 3. North boundary segment
    north_seg = _best_segment_near(
        segs,
        x_range=(bx0 + 2.0, bx1 - 6.0),
        y_range=(by0 - 30.0, by0 - 21.0),
        min_len=12.0,
        orient="h",
    )
    # 4. East canteen boundary segment
    east_canteen_seg = _best_segment_near(
        segs,
        x_range=(bx0 + 30.0, bx1 - 4.0),
        y_range=(by0 - 26.0, by0 - 1.5),
        min_len=14.0,
        orient="v",
    )
    # 5. Court-canteen divider segment
    court_east_seg = _best_segment_near(
        segs,
        x_range=(bx0 + 24.0, bx0 + 31.0),
        y_range=(by0 - 26.0, by0 - 4.0),
        min_len=12.0,
        orient="v",
    )
    # 6. West parking/utility outer boundary segment
    west_park_seg = _best_segment_near(
        segs,
        x_range=(bx0 - 12.0, bx0 - 5.0),
        y_range=(by0 - 4.0, by1 + 3.0),
        min_len=12.0,
        orient="v",
    )
    # 7. Corridor north edge segment
    corridor_seg = _best_segment_near(
        segs,
        x_range=(bx0 + 10.0, bx1 - 6.0),
        y_range=(by0 - 7.0, by0 - 1.0),
        min_len=14.0,
        orient="h",
    )

    # Order segment endpoints consistently (south->north or west->east)
    def _order_sn(seg: tuple[float, float, float, float, float] | None) -> tuple[tuple[float, float], tuple[float, float]] | None:
        if seg is None:
            return None
        p1, p2 = (seg[0], seg[1]), (seg[2], seg[3])
        return (p1, p2) if p1[1] >= p2[1] else (p2, p1)

    def _order_we(seg: tuple[float, float, float, float, float] | None) -> tuple[tuple[float, float], tuple[float, float]] | None:
        if seg is None:
            return None
        p1, p2 = (seg[0], seg[1]), (seg[2], seg[3])
        return (p1, p2) if p1[0] <= p2[0] else (p2, p1)

    frontage_pts = _order_sn(frontage_seg)
    retaining_pts = _order_sn(retaining_seg)
    north_pts = _order_we(north_seg)
    east_canteen_pts = _order_sn(east_canteen_seg)
    court_east_pts = _order_sn(court_east_seg)
    west_park_pts = _order_sn(west_park_seg)
    corridor_pts = _order_we(corridor_seg)

    # Derive canonical road frontage unit vector & endpoints from extracted frontage segment + ENTRANCE/EXIT anchors
    if frontage_pts is not None:
        fs, fn = frontage_pts
        fdx, fdy = fn[0] - fs[0], fn[1] - fs[1]
        fL = math.hypot(fdx, fdy) or 1.0
        fux, fuy = fdx / fL, fdy / fL  # pointing SW -> NE along road frontage (toward ENTRANCE)
    elif exit_pt and entrance_pt:
        fdx, fdy = entrance_pt[0] - exit_pt[0], entrance_pt[1] - exit_pt[1]
        fL = math.hypot(fdx, fdy) or 1.0
        fux, fuy = fdx / fL, fdy / fL
        fs, fn = exit_pt, entrance_pt
    else:
        fux, fuy = 0.41, -0.912
        fs, fn = (bx0 - 8.95, by0 - 8.1), (bx0 - 2.7, by0 - 22.0)

    # Outward normal from site into public road (pointing NW, i.e. negative x / negative y)
    fnx, fny = -fuy, fux
    if fnx > 0:
        fnx, fny = -fnx, -fny

    # Project frontage line to exact NW entrance corner & SW exit corner
    # Reference point on site frontage fence line:
    f_ref_x, f_ref_y = fs[0], fs[1]
    # North boundary cant:
    if north_pts is not None:
        nw_n, ne_n = north_pts
    else:
        nw_n, ne_n = (bx0 + 1.9, by0 - 26.7), (bx0 + 35.6, by0 - 23.3)

    # East canteen wall:
    if east_canteen_pts is not None:
        ec_s, ec_n = east_canteen_pts
    else:
        ec_s, ec_n = (bx0 + 33.3, by0 - 2.3), (bx0 + 35.5, by0 - 23.3)

    # West parking/utility wall:
    if west_park_pts is not None:
        wp_s, wp_n = west_park_pts
    else:
        wp_s, wp_n = (bx0 - 8.7, by1 + 1.2), (bx0 - 9.3, by0 - 0.3)

    # Retaining wall crest between upper driveway and amphitheater:
    if retaining_pts is not None:
        rw_s, rw_n = retaining_pts
    else:
        rw_s, rw_n = (bx0 + 3.2, by0 - 4.3), (bx0 + 4.8, by0 - 19.9)

    # Court east edge:
    if court_east_pts is not None:
        ce_s, ce_n = court_east_pts
    else:
        ce_s, ce_n = (bx0 + 27.4, by0 - 5.5), (bx0 + 29.3, by0 - 24.0)

    # Corridor north edge:
    corridor_y = corridor_pts[0][1] if corridor_pts is not None else (by0 - 2.3)

    # Compute exact polygonal site boundary vertices (clockwise in plan view):
    # SW corner -> West wall -> EXIT corner -> NW Entrance corner -> North boundary -> NE Canteen corner
    # -> East canteen wall -> East setback -> SE corner -> South boundary
    sw_corner = (wp_s[0], by1 + 1.4)
    west_mid = (wp_n[0], by0 - 0.5)
    # Exit corner: extend frontage line slightly south-west past fs to meet exit_pt
    exit_corner = (f_ref_x - fux * 4.8, f_ref_y - fuy * 4.8)
    # Entrance corner: extend frontage line north-east to y ≈ nw_n[1]
    t_ent = (nw_n[1] - f_ref_y) / (fuy if abs(fuy) > 0.1 else -0.9)
    t_ent = max(14.0, min(26.0, t_ent))
    ent_corner = (f_ref_x + fux * t_ent, f_ref_y + fuy * t_ent)
    ne_corner = (ec_n[0], ec_n[1])
    east_step_in = (ec_s[0], ec_s[1])
    east_step_out = (bx1 + 3.0, ec_s[1])
    se_corner = (bx1 + 3.0, by1 + 1.4)

    site_boundary = [
        [_r4(sw_corner[0]), _r4(sw_corner[1])],
        [_r4(west_mid[0]), _r4(west_mid[1])],
        [_r4(exit_corner[0]), _r4(exit_corner[1])],
        [_r4(ent_corner[0]), _r4(ent_corner[1])],
        [_r4(ne_corner[0]), _r4(ne_corner[1])],
        [_r4(east_step_in[0]), _r4(east_step_in[1])],
        [_r4(east_step_out[0]), _r4(east_step_out[1])],
        [_r4(se_corner[0]), _r4(se_corner[1])],
    ]

    return {
        "registered": True,
        "primary_sheet": prim_lbl,
        "source_sheets": source_sheets,
        "rotation_deg": prim_tf["rotation_deg"],
        "scale_pt_per_m": prim_tf["scale"],
        "bounds": (bx0, bx1, by0, by1),
        "anchors": {
            "entrance": entrance_pt,
            "exit": exit_pt,
            "parking": parking_pt,
            "court": court_pt,
            "canteen": canteen_pt,
            "utility": utility_pt,
            "amphitheater": amphi_pt,
        },
        "elevations_m": {
            "road": road_elv,
            "entrance_mid": round(0.5 * (road_elv + upper_elv), 2),
            "upper_deck": upper_elv,
            "dropoff": dropoff_elv,
            "parking": round(upper_elv, 2),
            "lower_yard": lower_elv,
            "canteen": canteen_elv,
            "corridor": corridor_elv,
        },
        "frontage": {
            "start": [_r4(exit_corner[0]), _r4(exit_corner[1])],
            "end": [_r4(ent_corner[0]), _r4(ent_corner[1])],
            "u": [_r4(fux), _r4(fuy)],
            "n_out": [_r4(fnx), _r4(fny)],
        },
        "retaining_line": [[_r4(rw_s[0]), _r4(rw_s[1])], [_r4(rw_n[0]), _r4(rw_n[1])]],
        "east_canteen_line": [[_r4(ec_s[0]), _r4(ec_s[1])], [_r4(ec_n[0]), _r4(ec_n[1])]],
        "court_east_line": [[_r4(ce_s[0]), _r4(ce_s[1])], [_r4(ce_n[0]), _r4(ce_n[1])]],
        "west_park_line": [[_r4(wp_s[0]), _r4(wp_s[1])], [_r4(wp_n[0]), _r4(wp_n[1])]],
        "corridor_y": _r4(corridor_y),
        "site_boundary": site_boundary,
    }


# ── Registered Full Site Landscape & Civil Infrastructure Builder ────────────


def _build_registered_landscape_and_infra(
    bim: Mapping[str, Any],
    layout: Mapping[str, Any],
) -> list[dict[str, Any]]:
    bx0, bx1, by0, by1 = layout["bounds"]
    site_fl, base_z = _site_reference_floor(bim)
    elvs = layout["elevations_m"]
    src_sheet = str(layout.get("primary_sheet") or "A1-002")

    def z_off(world_z: float) -> float:
        return _r4(world_z - base_z)

    z_road = z_off(elvs["road"])
    z_upper = z_off(elvs["upper_deck"])
    z_drop = z_off(elvs["dropoff"])
    z_park = z_off(elvs["parking"])
    z_lower = z_off(elvs["lower_yard"])
    z_corr = z_off(elvs["corridor"])

    fr = layout["frontage"]
    fx0, fy0 = fr["start"]  # SW (Exit end)
    fx1, fy1 = fr["end"]    # NE (Entrance end)
    fux, fuy = fr["u"]      # SW -> NE unit vector along road
    fnx, fny = fr["n_out"]  # outward into public road (NW)
    front_len = math.hypot(fx1 - fx0, fy1 - fy0)

    rw_s, rw_n = layout["retaining_line"]
    ec_s, ec_n = layout["east_canteen_line"]
    ce_s, ce_n = layout["court_east_line"]
    wp_s, wp_n = layout["west_park_line"]
    corridor_y = float(layout["corridor_y"])

    out: list[dict[str, Any]] = []
    no_tree_polys: list[list[list[float]]] = [
        _rect_poly(bx0 - 1.5, by0 - 1.5, bx1 + 1.5, by1 + 1.5),  # main building + clearance
    ]

    def _add(item: dict[str, Any]) -> None:
        item.setdefault("kind", "landscape")
        item.setdefault("discipline", "architectural")
        item.setdefault("floor_index", site_fl)
        item.setdefault("source", "site_landscape")
        item.setdefault("source_sheet", src_sheet)
        out.append(bim_model.normalize_element(item))

    # ── 1. Public Access Road (e.g. Jl. Bambu Hitam) + Sidewalks + Lane Markings ──
    road_w = 6.0
    road_ext_sw = 18.0
    road_ext_ne = 18.0
    road_gap = 0.65  # space for frontage U-ditch & curb between fence and carriageway
    r_p0x = fx0 - fux * road_ext_sw
    r_p0y = fy0 - fuy * road_ext_sw
    r_p1x = fx1 + fux * road_ext_ne
    r_p1y = fy1 + fuy * road_ext_ne
    r_total_len = front_len + road_ext_sw + road_ext_ne

    road_poly = [
        [_r4(r_p0x + fnx * road_gap), _r4(r_p0y + fny * road_gap)],
        [_r4(r_p1x + fnx * road_gap), _r4(r_p1y + fny * road_gap)],
        [_r4(r_p1x + fnx * (road_gap + road_w)), _r4(r_p1y + fny * (road_gap + road_w))],
        [_r4(r_p0x + fnx * (road_gap + road_w)), _r4(r_p0y + fny * (road_gap + road_w))],
    ]
    no_tree_polys.append(road_poly)
    _add({
        "id": "site_road_main",
        "name": "Public Access Road (Jl. Bambu Hitam)",
        "subtype": "road",
        "polygon_m": road_poly,
        "z_offset_m": _r4(z_road - 0.16),
        "thickness_m": 0.16,
        "color_hex": "#4b5563",
        "material": "Asphalt Roadway",
        "building": "road",
    })

    # Far-side pedestrian sidewalk / shoulder
    sw_poly = [
        [_r4(r_p0x + fnx * (road_gap + road_w)), _r4(r_p0y + fny * (road_gap + road_w))],
        [_r4(r_p1x + fnx * (road_gap + road_w)), _r4(r_p1y + fny * (road_gap + road_w))],
        [_r4(r_p1x + fnx * (road_gap + road_w + 1.3)), _r4(r_p1y + fny * (road_gap + road_w + 1.3))],
        [_r4(r_p0x + fnx * (road_gap + road_w + 1.3)), _r4(r_p0y + fny * (road_gap + road_w + 1.3))],
    ]
    no_tree_polys.append(sw_poly)
    _add({
        "id": "site_road_sidewalk_outer",
        "name": "Roadside Sidewalk",
        "subtype": "sidewalk",
        "polygon_m": sw_poly,
        "z_offset_m": _r4(z_road - 0.04),
        "thickness_m": 0.14,
        "color_hex": "#cbd5e1",
        "material": "Concrete Sidewalk",
        "building": "road",
    })

    # Dashed yellow centerline + white solid edge markings on public road
    rc_off = road_gap + road_w * 0.5
    dash_len = 2.6
    gap_len = 2.4
    d_cursor = 1.0
    dash_idx = 0
    while d_cursor + dash_len < r_total_len - 1.0:
        dash_idx += 1
        s0 = d_cursor
        s1 = d_cursor + dash_len
        _add({
            "id": f"site_road_center_dash_{dash_idx}",
            "name": "Road Centerline Marking",
            "subtype": "road_marking",
            "polyline_m": [
                [_r4(r_p0x + fux * s0 + fnx * rc_off), _r4(r_p0y + fuy * s0 + fny * rc_off), _r4(z_road + 0.015)],
                [_r4(r_p0x + fux * s1 + fnx * rc_off), _r4(r_p0y + fuy * s1 + fny * rc_off), _r4(z_road + 0.015)],
            ],
            "width_m": 0.14,
            "height_m": 0.015,
            "thickness_m": 0.015,
            "z_offset_m": _r4(z_road + 0.015),
            "color_hex": "#facc15",
            "material": "Thermoplastic Road Marking",
            "building": "road",
        })
        d_cursor += dash_len + gap_len

    for side_tag, e_off in (("inner", road_gap + 0.25), ("outer", road_gap + road_w - 0.25)):
        _add({
            "id": f"site_road_edge_mark_{side_tag}",
            "name": f"Road Edge Marking ({side_tag.title()})",
            "subtype": "road_marking",
            "polyline_m": [
                [_r4(r_p0x + fnx * e_off), _r4(r_p0y + fny * e_off), _r4(z_road + 0.015)],
                [_r4(r_p1x + fnx * e_off), _r4(r_p1y + fny * e_off), _r4(z_road + 0.015)],
            ],
            "width_m": 0.12,
            "height_m": 0.015,
            "thickness_m": 0.015,
            "z_offset_m": _r4(z_road + 0.015),
            "color_hex": "#f8fafc",
            "material": "Thermoplastic Road Marking",
            "building": "road",
        })

    # Road outer curb (Kanstin)
    _add({
        "id": "site_curb_road_outer",
        "name": "Road Outer Curb (Kanstin)",
        "subtype": "curb",
        "polyline_m": [
            [_r4(r_p0x + fnx * (road_gap + road_w)), _r4(r_p0y + fny * (road_gap + road_w)), _r4(z_road)],
            [_r4(r_p1x + fnx * (road_gap + road_w)), _r4(r_p1y + fny * (road_gap + road_w)), _r4(z_road)],
        ],
        "width_m": 0.18,
        "height_m": 0.16,
        "thickness_m": 0.16,
        "z_offset_m": z_road,
        "color_hex": "#9ca3af",
        "material": "Precast Concrete Kanstin",
        "building": "road",
    })

    # ── 2. Frontage U-Ditch 300x300 (Open + Grated Crossings at ENTRANCE & EXIT) ──
    # Entrance gate span along frontage: near NE end (front_len - 5.2 .. front_len - 0.6)
    # Exit gate span along frontage: near SW end (0.8 .. 5.2)
    exit_s0, exit_s1 = 0.8, min(5.2, front_len * 0.28)
    ent_s0, ent_s1 = max(exit_s1 + 4.0, front_len - 5.2), max(exit_s1 + 8.0, front_len - 0.6)
    ud_off = 0.32  # just outside the site fence line

    ditch_spans = [
        ("sw_open", -road_ext_sw * 0.5, exit_s0, False, "U-Ditch 300x300 (Terbuka SW)"),
        ("exit_grate", exit_s0, exit_s1, True, "U-Ditch 300x300 + Grill Besi (Exit)"),
        ("mid_open", exit_s1, ent_s0, False, "U-Ditch 300x300 (Terbuka Frontage)"),
        ("ent_grate", ent_s0, ent_s1, True, "U-Ditch 300x300 + Grill Besi (Entrance)"),
        ("ne_open", ent_s1, front_len + road_ext_ne * 0.5, False, "U-Ditch 300x300 (Terbuka NE)"),
    ]
    for dtag, s0, s1, grated, dname in ditch_spans:
        if s1 - s0 < 0.5:
            continue
        _add({
            "id": f"site_uditch_front_{dtag}",
            "name": dname,
            "subtype": "drainage",
            "polyline_m": [
                [_r4(fx0 + fux * s0 + fnx * ud_off), _r4(fy0 + fuy * s0 + fny * ud_off), _r4(z_road - 0.24)],
                [_r4(fx0 + fux * s1 + fnx * ud_off), _r4(fy0 + fuy * s1 + fny * ud_off), _r4(z_road - 0.24)],
            ],
            "width_m": 0.36,
            "height_m": 0.26,
            "thickness_m": 0.26,
            "z_offset_m": _r4(z_road - 0.24),
            "grated": grated,
            "color_hex": "#94a3b8" if grated else "#374151",
            "material": "U-Ditch 300x300 + Grill Besi" if grated else "Precast U-Ditch 300x300 (Terbuka)",
            "building": "drainage",
        })

    # ── 3. Sloped Entrance & Exit Ramps + Upper Drop-Off Driveway Loop ──
    # Inward normal from frontage into site = (-fnx, -fny)
    inx, iny = -fnx, -fny

    def _ramp_poly3d(s0: float, s1: float, depth_in: float, z_outer: float, z_inner: float) -> list[list[float]]:
        # Connects road edge (outward road_gap) across U-ditch into upper deck (inward depth_in)
        p0 = (fx0 + fux * s0 + fnx * road_gap, fy0 + fuy * s0 + fny * road_gap, z_outer)
        p1 = (fx0 + fux * s1 + fnx * road_gap, fy0 + fuy * s1 + fny * road_gap, z_outer)
        p2 = (fx0 + fux * s1 + inx * depth_in, fy0 + fuy * s1 + iny * depth_in, z_inner)
        p3 = (fx0 + fux * s0 + inx * depth_in, fy0 + fuy * s0 + iny * depth_in, z_inner)
        return [[_r4(p[0]), _r4(p[1]), _r4(p[2])] for p in (p0, p1, p2, p3)]

    ent_ramp_3d = _ramp_poly3d(ent_s0, ent_s1, 6.2, z_road, z_upper)
    exit_ramp_3d = _ramp_poly3d(exit_s0, exit_s1, 6.2, z_road, z_upper)
    no_tree_polys.append([[p[0], p[1]] for p in ent_ramp_3d])
    no_tree_polys.append([[p[0], p[1]] for p in exit_ramp_3d])

    _add({
        "id": "site_ramp_entrance",
        "name": "Entrance Driveway Ramp (-1.49m -> -0.49m)",
        "subtype": "driveway",
        "polygon_3d_m": ent_ramp_3d,
        "z_offset_m": z_upper,
        "thickness_m": 0.16,
        "color_hex": "#64748b",
        "material": "Concrete / Paver Entrance Ramp",
        "building": "road",
    })
    _add({
        "id": "site_ramp_exit",
        "name": "Exit Driveway Ramp (-0.49m -> -1.49m)",
        "subtype": "driveway",
        "polygon_3d_m": exit_ramp_3d,
        "z_offset_m": z_upper,
        "thickness_m": 0.16,
        "color_hex": "#64748b",
        "material": "Concrete / Paver Exit Ramp",
        "building": "road",
    })

    # Upper driveway drop-off loop & apron (connecting Entrance ramp, Lobby drop-off, Parking & Exit ramp)
    driveway_poly = [
        [_r4(fx0 + fux * exit_s0 + inx * 5.8), _r4(fy0 + fuy * exit_s0 + iny * 5.8)],
        [_r4(fx0 + fux * ent_s1 + inx * 5.8), _r4(fy0 + fuy * ent_s1 + iny * 5.8)],
        [_r4(rw_n[0] - 0.25), _r4(rw_n[1])],
        [_r4(rw_s[0] - 0.25), _r4(rw_s[1])],
        [_r4(bx0 + 4.0), _r4(by0 - 0.4)],
        [_r4(bx0 - 0.4), _r4(by0 - 0.4)],
        [_r4(wp_n[0] + 0.3), _r4(by0 - 0.4)],
    ]
    no_tree_polys.append(driveway_poly)
    _add({
        "id": "site_driveway_loop",
        "name": "Upper Drop-Off & Circulation Driveway",
        "subtype": "driveway",
        "polygon_m": driveway_poly,
        "z_offset_m": _r4(z_upper - 0.15),
        "thickness_m": 0.15,
        "color_hex": "#64748b",
        "material": "Paving Block / Asphalt Driveway",
        "building": "road",
    })

    # Lobby drop-off raised apron (ELV -0.17 right outside Lobby ±0.00)
    dropoff_poly = _rect_poly(bx0 - 0.2, by0 - 3.6, bx0 + 3.2, by0 - 0.15)
    no_tree_polys.append(dropoff_poly)
    _add({
        "id": "site_dropoff_apron",
        "name": "Lobby Drop-Off Apron (ELV -0.17m)",
        "subtype": "sidewalk",
        "polygon_m": dropoff_poly,
        "z_offset_m": _r4(z_drop - 0.16),
        "thickness_m": 0.16,
        "color_hex": "#cbd5e1",
        "material": "Granite / Concrete Drop-Off Apron",
        "building": "road",
    })

    # ── 4. West Parking Area (PARKIR, ELV -0.48) + Painted Stall Lines ──
    park_x0 = wp_n[0] + 0.25
    park_x1 = bx0 - 0.35
    park_y0 = by0 - 0.4
    park_y1 = by0 + 9.2  # north of Ruang Utilitas (which sits at y ≈ -5.8..+0.8)
    parking_poly = _rect_poly(park_x0, park_y0, park_x1, park_y1)
    no_tree_polys.append(parking_poly)
    _add({
        "id": "site_parking_west",
        "name": "Car & Motorcycle Parking Area (PARKIR)",
        "subtype": "parking",
        "polygon_m": parking_poly,
        "z_offset_m": _r4(z_park - 0.15),
        "thickness_m": 0.15,
        "color_hex": "#788596",
        "material": "Concrete Paving Block (PARKIR)",
        "building": "road",
    })

    # Painted car parking stall lines along west edge (2.5m spacing, 4.8m deep)
    stall_y = park_y0 + 1.2
    stall_i = 0
    while stall_y <= park_y1 - 1.0:
        stall_i += 1
        _add({
            "id": f"site_parking_stall_{stall_i}",
            "name": f"Parking Stall Marking #{stall_i}",
            "subtype": "road_marking",
            "polyline_m": [
                [_r4(park_x0 + 0.3), _r4(stall_y), _r4(z_park + 0.015)],
                [_r4(min(park_x0 + 4.8, park_x1 - 2.6)), _r4(stall_y), _r4(z_park + 0.015)],
            ],
            "width_m": 0.10,
            "height_m": 0.015,
            "thickness_m": 0.015,
            "z_offset_m": _r4(z_park + 0.015),
            "color_hex": "#f8fafc",
            "material": "Parking Bay Paint",
            "building": "road",
        })
        stall_y += 2.6

    # Central guardhouse island planter (inside the entrance/exit loop)
    mid_s = 0.5 * (exit_s1 + ent_s0)
    isl_cx = fx0 + fux * mid_s + inx * 3.0
    isl_cy = fy0 + fuy * mid_s + iny * 3.0
    island_poly = _oriented_rect(isl_cx, isl_cy, fux, fuy, half_len=max(2.6, 0.35 * (ent_s0 - exit_s1)), half_w=2.1)
    no_tree_polys.append(island_poly)
    _add({
        "id": "site_entrance_island",
        "name": "Entrance / Guardhouse Island Planter",
        "subtype": "garden",
        "polygon_m": island_poly,
        "z_offset_m": _r4(z_upper - 0.02),
        "thickness_m": 0.18,
        "color_hex": "#6c9a5e",
        "material": "Landscaped Entrance Island",
        "building": "road",
    })
    # Island Kanstin curb
    _add({
        "id": "site_curb_island",
        "name": "Entrance Island Curb (Kanstin)",
        "subtype": "curb",
        "polyline_m": [[p[0], p[1], _r4(z_upper)] for p in (*island_poly, island_poly[0])],
        "width_m": 0.15,
        "height_m": 0.18,
        "thickness_m": 0.18,
        "z_offset_m": z_upper,
        "color_hex": "#9ca3af",
        "material": "Precast Concrete Kanstin",
        "building": "road",
    })

    # ── 5. Retaining Wall, Upper Kanstin Curb & Open U-Ditch along Amphitheater Crest ──
    rw_dx, rw_dy = rw_n[0] - rw_s[0], rw_n[1] - rw_s[1]
    rw_len = math.hypot(rw_dx, rw_dy) or 1.0
    rw_ux, rw_uy = rw_dx / rw_len, rw_dy / rw_len
    # Normal pointing EAST (down toward amphitheater & basketball court)
    rw_ex, rw_ey = -rw_uy, rw_ux
    if rw_ex < 0:
        rw_ex, rw_ey = -rw_ex, -rw_ey

    retaining_h = max(0.6, elvs["upper_deck"] - elvs["lower_yard"] + 0.15)
    _add({
        "id": "site_retaining_wall_amphi",
        "name": "Amphitheater Retaining Wall (Pas. Bata / Rollag Bata)",
        "subtype": "retaining_wall",
        "polyline_m": [
            [_r4(rw_s[0]), _r4(rw_s[1]), _r4(z_lower)],
            [_r4(rw_n[0]), _r4(rw_n[1]), _r4(z_lower)],
        ],
        "width_m": 0.30,
        "height_m": _r4(retaining_h),
        "thickness_m": _r4(retaining_h),
        "z_offset_m": z_lower,
        "color_hex": "#8c7a6b",
        "material": "Pas. Dinding Bata / Rollag Bata",
        "building": "site_infra",
    })
    _add({
        "id": "site_curb_retaining_crest",
        "name": "Driveway Retaining Curb (Kanstin)",
        "subtype": "curb",
        "polyline_m": [
            [_r4(rw_s[0] - rw_ex * 0.25), _r4(rw_s[1] - rw_ey * 0.25), _r4(z_upper)],
            [_r4(rw_n[0] - rw_ex * 0.25), _r4(rw_n[1] - rw_ey * 0.25), _r4(z_upper)],
        ],
        "width_m": 0.16,
        "height_m": 0.16,
        "thickness_m": 0.16,
        "z_offset_m": z_upper,
        "color_hex": "#9ca3af",
        "material": "Precast Concrete Kanstin",
        "building": "site_infra",
    })
    _add({
        "id": "site_uditch_retaining",
        "name": "Upper Retaining U-Ditch 300x300 (Terbuka)",
        "subtype": "drainage",
        "polyline_m": [
            [_r4(rw_s[0] + rw_ex * 0.35), _r4(rw_s[1] + rw_ey * 0.35), _r4(z_upper - 0.24)],
            [_r4(rw_n[0] + rw_ex * 0.35), _r4(rw_n[1] + rw_ey * 0.35), _r4(z_upper - 0.24)],
        ],
        "width_m": 0.32,
        "height_m": 0.26,
        "thickness_m": 0.26,
        "z_offset_m": _r4(z_upper - 0.24),
        "grated": False,
        "color_hex": "#374151",
        "material": "Precast U-Ditch 300x300 (Terbuka)",
        "building": "drainage",
    })

    # ── 6. Curved Stepped Amphitheater / Planter Terraces (TANGGA / AMPHI) ──
    # 8 concentric curved steps descending from upper deck (-0.49) to lower court (-2.94)
    n_tiers = 8
    total_drop = max(0.8, elvs["upper_deck"] - elvs["lower_yard"])
    tier_step_w = 0.88
    curve_bulge = 2.6  # gentle concave inward bow matching A1-002
    n_arc_pts = 9

    for ti in range(n_tiers):
        frac = (ti + 1) / n_tiers
        tier_top_world = elvs["upper_deck"] - frac * (total_drop - 0.12)
        tier_h = max(0.24, tier_top_world - elvs["lower_yard"])
        d_in = 0.55 + ti * tier_step_w
        d_out = d_in + tier_step_w + 0.04

        inner_arc: list[list[float]] = []
        outer_arc: list[list[float]] = []
        for ai in range(n_arc_pts):
            t = ai / (n_arc_pts - 1)
            bx = rw_s[0] + rw_dx * t
            by = rw_s[1] + rw_dy * t
            # Smooth bow peaking at middle of amphitheater
            bow = curve_bulge * math.sin(math.pi * t) * (0.45 + 0.55 * frac)
            inner_arc.append([_r4(bx + rw_ex * (d_in + bow)), _r4(by + rw_ey * (d_in + bow))])
            outer_arc.append([_r4(bx + rw_ex * (d_out + bow)), _r4(by + rw_ey * (d_out + bow))])

        tier_poly = inner_arc + list(reversed(outer_arc))
        no_tree_polys.append(tier_poly)
        is_planter = (ti in (0, 4))
        _add({
            "id": f"site_amphi_tier_{ti + 1}",
            "name": f"Amphitheater {'Planter ' if is_planter else ''}Terrace Step {ti + 1}",
            "subtype": "garden" if is_planter else "terrace",
            "polygon_m": tier_poly,
            "z_offset_m": z_lower,
            "thickness_m": _r4(tier_h),
            "color_hex": "#6c9a5e" if is_planter else ("#c4beb2" if ti % 2 == 0 else "#b5afa3"),
            "material": "Planted Terrace Step" if is_planter else "Stepped Concrete Amphitheater",
            "building": "site_infra",
        })

    # ── 7. Lower Yard Paving + Canted Basketball Court (AREA LAPANGAN, ELV -2.94) ──
    # Court aligned parallel to court_east_line (slight natural site cant)
    ce_dx, ce_dy = ce_n[0] - ce_s[0], ce_n[1] - ce_s[1]
    ce_L = math.hypot(ce_dx, ce_dy) or 1.0
    c_uy_x, c_uy_y = ce_dx / ce_L, ce_dy / ce_L  # court south -> north axis
    c_ux_x, c_ux_y = -c_uy_y, c_uy_x             # court west -> east axis
    if c_ux_x < 0:
        c_ux_x, c_ux_y = -c_ux_x, -c_ux_y

    court_w = 15.2
    court_l = min(18.2, max(14.5, ce_L - 0.8))
    court_cx = 0.5 * (ce_s[0] + ce_n[0]) - c_ux_x * (court_w * 0.5 + 0.55)
    court_cy = 0.5 * (ce_s[1] + ce_n[1]) - c_ux_y * (court_w * 0.5 + 0.55)
    court_poly = _oriented_rect(court_cx, court_cy, c_ux_x, c_ux_y, half_len=court_w * 0.5, half_w=court_l * 0.5)
    no_tree_polys.append(court_poly)

    # Lower yard ground slab covering court/canteen/corridor yard (strictly north of main building y <= by0)
    lower_yard_poly = [
        [_r4(rw_s[0]), _r4(by0 - 0.15)],
        [_r4(bx1 + 3.0), _r4(by0 - 0.15)],
        [_r4(bx1 + 3.0), _r4(ec_s[1])],
        [_r4(ec_s[0]), _r4(ec_s[1])],
        [_r4(ec_n[0]), _r4(ec_n[1])],
        [_r4(rw_n[0] + 0.2), _r4(ec_n[1] - 2.6)],
        [_r4(rw_n[0]), _r4(rw_n[1])],
    ]
    _add({
        "id": "site_lower_yard_paving",
        "name": "Lower Yard Concrete Paving (ELV -2.94m)",
        "subtype": "paving",
        "polygon_m": lower_yard_poly,
        "z_offset_m": _r4(z_lower - 0.15),
        "thickness_m": 0.15,
        "color_hex": "#cbd3dc",
        "material": "Paving Block / Concrete Yard",
        "building": "site_infra",
    })

    # Tight south & east perimeter walkway apron around main building (zero overlap with building interior)
    _add({
        "id": "site_apron_south",
        "name": "South Perimeter Walkway",
        "subtype": "paving",
        "polygon_m": _rect_poly(wp_s[0], by1 + 0.05, bx1 + 3.0, by1 + 1.4),
        "z_offset_m": _r4(z_corr - 0.15),
        "thickness_m": 0.15,
        "color_hex": "#cbd3dc",
        "material": "Concrete Walkway",
        "building": "site_infra",
    })
    _add({
        "id": "site_apron_east",
        "name": "East Emergency Walkway",
        "subtype": "paving",
        "polygon_m": _rect_poly(bx1 + 0.05, by0 - 0.15, bx1 + 3.0, by1 + 0.05),
        "z_offset_m": _r4(z_corr - 0.15),
        "thickness_m": 0.15,
        "color_hex": "#cbd3dc",
        "material": "Concrete Walkway",
        "building": "site_infra",
    })

    # North boundary open U-Ditch 300x300
    _add({
        "id": "site_uditch_north",
        "name": "North Perimeter U-Ditch 300x300 (Terbuka)",
        "subtype": "drainage",
        "polyline_m": [
            [_r4(rw_n[0] + 1.0), _r4(ec_n[1] - 2.2), _r4(z_lower - 0.22)],
            [_r4(ec_n[0] - 0.4), _r4(ec_n[1] + 0.4), _r4(z_lower - 0.22)],
        ],
        "width_m": 0.32,
        "height_m": 0.26,
        "thickness_m": 0.26,
        "z_offset_m": _r4(z_lower - 0.22),
        "grated": False,
        "color_hex": "#374151",
        "material": "Precast U-Ditch 300x300 (Terbuka)",
        "building": "drainage",
    })

    # Basketball court slab
    _add({
        "id": "ls_court_basket",
        "name": "Sports / Basketball Court (AREA LAPANGAN)",
        "subtype": "court",
        "polygon_m": court_poly,
        "z_offset_m": _r4(z_lower - 0.02),
        "thickness_m": 0.06,
        "color_hex": "#b96a52",
        "material": "Acrylic Sports Court Surfacing",
        "building": "site_infra",
    })

    # Crisp white basketball court markings (boundary, half-court, center circle, 2 key boxes)
    z_cm = _r4(z_lower + 0.055)

    def _cpt(u: float, v: float) -> list[float]:
        return [
            _r4(court_cx + c_ux_x * u + c_uy_x * v),
            _r4(court_cy + c_ux_y * u + c_uy_y * v),
            z_cm,
        ]

    hw_c = court_w * 0.5 - 0.45
    hl_c = court_l * 0.5 - 0.45
    _add({
        "id": "site_court_mark_boundary",
        "name": "Basketball Court Boundary Lines",
        "subtype": "road_marking",
        "polyline_m": [_cpt(-hw_c, -hl_c), _cpt(hw_c, -hl_c), _cpt(hw_c, hl_c), _cpt(-hw_c, hl_c), _cpt(-hw_c, -hl_c)],
        "width_m": 0.08,
        "height_m": 0.012,
        "thickness_m": 0.012,
        "z_offset_m": z_cm,
        "color_hex": "#f8fafc",
        "material": "Court Line Paint",
        "building": "site_infra",
    })
    _add({
        "id": "site_court_mark_half",
        "name": "Basketball Court Half-Court Line",
        "subtype": "road_marking",
        "polyline_m": [_cpt(-hw_c, 0.0), _cpt(hw_c, 0.0)],
        "width_m": 0.08,
        "height_m": 0.012,
        "thickness_m": 0.012,
        "z_offset_m": z_cm,
        "color_hex": "#f8fafc",
        "material": "Court Line Paint",
        "building": "site_infra",
    })
    circle_pts = [
        _cpt(1.8 * math.cos(2.0 * math.pi * i / 16), 1.8 * math.sin(2.0 * math.pi * i / 16))
        for i in range(17)
    ]
    _add({
        "id": "site_court_mark_circle",
        "name": "Basketball Court Center Circle",
        "subtype": "road_marking",
        "polyline_m": circle_pts,
        "width_m": 0.08,
        "height_m": 0.012,
        "thickness_m": 0.012,
        "z_offset_m": z_cm,
        "color_hex": "#f8fafc",
        "material": "Court Line Paint",
        "building": "site_infra",
    })
    for end_tag, sgn in (("south", -1.0), ("north", 1.0)):
        v_base = sgn * hl_c
        v_ft = sgn * (hl_c - 4.2)
        _add({
            "id": f"site_court_mark_key_{end_tag}",
            "name": f"Basketball Key Box ({end_tag.title()})",
            "subtype": "road_marking",
            "polyline_m": [_cpt(-2.1, v_base), _cpt(-2.1, v_ft), _cpt(2.1, v_ft), _cpt(2.1, v_base)],
            "width_m": 0.08,
            "height_m": 0.012,
            "thickness_m": 0.012,
            "z_offset_m": z_cm,
            "color_hex": "#f8fafc",
            "material": "Court Line Paint",
            "building": "site_infra",
        })
        # 3D Basketball hoop facing inward along court axis
        hp = _cpt(0.0, sgn * (hl_c + 0.35))
        # Hoop faces toward court center: vector (-sgn * c_uy_x, -sgn * c_uy_y)
        rot_deg = math.degrees(math.atan2(-(-sgn * c_uy_y), -sgn * c_uy_x))
        _add({
            "id": f"site_court_hoop_{end_tag}",
            "name": f"Basketball Hoop ({end_tag.title()})",
            "subtype": "hoop",
            "x_m": hp[0],
            "y_m": hp[1],
            "height_m": 3.05,
            "rotation_deg": _r4(rot_deg),
            "z_offset_m": _r4(z_lower + 0.04),
            "color_hex": "#334155",
            "material": "Steel Basketball Goal & Backboard",
            "building": "site_infra",
        })

    # ── 8. Indoor Courtyard Gardens (TAMAN DALAM) from detected rooms ──
    _append_courtyard_gardens(bim, site_fl, out)

    # ── 9. Contextual Roadside & Perimeter Trees (collision-checked outside all roads/pads/buildings) ──
    tree_candidates: list[tuple[float, float, float, float, float]] = []
    # Roadside boulevard trees along outer sidewalk of Jl. Bambu Hitam
    s_tree = -road_ext_sw + 4.0
    t_idx = 0
    while s_tree < front_len + road_ext_ne - 4.0:
        t_idx += 1
        tx = fx0 + fux * s_tree + fnx * (road_gap + road_w + 2.6)
        ty = fy0 + fuy * s_tree + fny * (road_gap + road_w + 2.6)
        tree_candidates.append((tx, ty, 1.7 + (t_idx % 3) * 0.25, 5.0 + (t_idx % 3) * 0.6, z_road))
        s_tree += 11.0

    # Framing trees outside east and south site perimeter (contextual greenery)
    for idx, x in enumerate(range(int(bx0 - 6), int(bx1 + 6), 11)):
        tree_candidates.append((float(x), by1 + 4.6, 1.75 + (idx % 2) * 0.25, 4.9 + (idx % 3) * 0.5, z_corr))
    for idx, y in enumerate(range(int(by0 - 20), int(by1 + 2), 9)):
        tree_candidates.append((bx1 + 6.5, float(y), 1.8 + (idx % 2) * 0.2, 5.2 + (idx % 2) * 0.6, z_lower))

    emitted_trees = 0
    for tx, ty, rad, h, tz in tree_candidates:
        if any(_point_in_poly(tx, ty, poly) for poly in no_tree_polys):
            continue
        emitted_trees += 1
        _add({
            "id": f"ls_tree_{emitted_trees}",
            "name": f"Site Tree {emitted_trees}",
            "subtype": "tree",
            "x_m": _r3(tx),
            "y_m": _r3(ty),
            "radius_m": round(rad, 2),
            "height_m": round(h, 2),
            "z_offset_m": _r4(tz - 0.05),
            "color_hex": "#5f8c56",
            "material": "Tree",
        })

    return out


# ── Registered Full Site Structures Builder (Canteen, Canopies, Guardhouse, Utility, Fence, Portals) ──


def _build_registered_site_structures(
    bim: Mapping[str, Any],
    layout: Mapping[str, Any],
    sheet_entries: Sequence[Mapping[str, str]],
) -> list[dict[str, Any]]:
    bx0, bx1, by0, by1 = layout["bounds"]
    site_fl, base_z = _site_reference_floor(bim)
    elvs = layout["elevations_m"]
    src_sheet = str(layout.get("primary_sheet") or "A1-002")

    def _find_sheet(prefix: str, pattern: re.Pattern[str], fallback: str) -> str:
        for ent in sheet_entries:
            sno = ent.get("sheet_no") or ""
            stitle = ent.get("sheet_title") or ""
            if (prefix and sno.startswith(prefix)) or (stitle and pattern.search(stitle)):
                return sno or stitle
        return fallback

    canteen_sheet = _find_sheet("A12-", _SITE_CANTEEN_RE, src_sheet)
    guardhouse_sheet = _find_sheet("A13-", _SITE_GUARDHOUSE_RE, src_sheet)
    utility_sheet = _find_sheet("", _SITE_UTILITY_RE, src_sheet)
    fence_sheet = _find_sheet("A14-", _SITE_FENCE_RE, src_sheet)

    def z_off(world_z: float) -> float:
        return _r4(world_z - base_z)

    z_road = z_off(elvs["road"])
    z_upper = z_off(elvs["upper_deck"])
    z_park = z_off(elvs["parking"])
    z_lower = z_off(elvs["lower_yard"])
    z_canteen = z_off(elvs["canteen"])
    z_corr = z_off(elvs["corridor"])

    fr = layout["frontage"]
    fx0, fy0 = fr["start"]
    fx1, fy1 = fr["end"]
    fux, fuy = fr["u"]
    fnx, fny = fr["n_out"]
    inx, iny = -fnx, -fny
    front_len = math.hypot(fx1 - fx0, fy1 - fy0)
    exit_s0, exit_s1 = 0.8, min(5.2, front_len * 0.28)
    ent_s0, ent_s1 = max(exit_s1 + 4.0, front_len - 5.2), max(exit_s1 + 8.0, front_len - 0.6)

    rw_s, rw_n = layout["retaining_line"]
    ec_s, ec_n = layout["east_canteen_line"]
    ce_s, ce_n = layout["court_east_line"]
    wp_s, wp_n = layout["west_park_line"]
    corridor_y = float(layout["corridor_y"])

    out: list[dict[str, Any]] = []

    def _emit(item: dict[str, Any]) -> None:
        item.setdefault("floor_index", site_fl)
        item.setdefault("source", "site_structures")
        item.setdefault("site_structure", True)
        out.append(bim_model.normalize_element(item))

    # ── 1. AREA KANTIN (Canted East Yard Canteen, ELV -2.80, Open West Front + Sloped Shed Roof) ──
    ec_dx, ec_dy = ec_n[0] - ec_s[0], ec_n[1] - ec_s[1]
    ec_L = math.hypot(ec_dx, ec_dy) or 1.0
    ku_y = (ec_dx / ec_L, ec_dy / ec_L)  # south -> north along east wall
    ku_x = (-ku_y[1], ku_y[0])           # west -> east
    if ku_x[0] < 0:
        ku_x = (-ku_x[0], -ku_x[1])

    cant_depth = 6.2
    cant_s_trim = 1.2
    cant_n_trim = 0.8
    # 4 corners of canted canteen (SW, SE, NE, NW)
    c_se = (ec_s[0] + ku_y[0] * cant_s_trim - ku_x[0] * 0.25, ec_s[1] + ku_y[1] * cant_s_trim - ku_x[1] * 0.25)
    c_ne = (ec_n[0] - ku_y[0] * cant_n_trim - ku_x[0] * 0.25, ec_n[1] - ku_y[1] * cant_n_trim - ku_x[1] * 0.25)
    c_nw = (c_ne[0] - ku_x[0] * cant_depth, c_ne[1] - ku_x[1] * cant_depth)
    c_sw = (c_se[0] - ku_x[0] * cant_depth, c_se[1] - ku_x[1] * cant_depth)
    cant_poly = [[_r4(p[0]), _r4(p[1])] for p in (c_sw, c_se, c_ne, c_nw)]
    cant_h = 3.3

    _emit({
        "id": "site_canteen_slab",
        "kind": "slab",
        "discipline": "architectural",
        "name": "Kantin / Canteen Floor Slab (ELV -2.80m)",
        "polygon_m": cant_poly,
        "thickness_m": 0.15,
        "z_offset_m": _r4(z_canteen - 0.15),
        "source_sheet": canteen_sheet,
        "building": "canteen",
    })
    for wn, p1, p2 in (("east", c_se, c_ne), ("north", c_nw, c_ne), ("south", c_sw, c_se)):
        _emit({
            "id": f"site_canteen_wall_{wn}",
            "kind": "wall",
            "discipline": "architectural",
            "name": f"Kantin / Canteen Wall ({wn.title()})",
            "tag": "W-SITE",
            "x1_m": _r4(p1[0]),
            "y1_m": _r4(p1[1]),
            "x2_m": _r4(p2[0]),
            "y2_m": _r4(p2[1]),
            "thickness_m": 0.15,
            "height_m": cant_h,
            "z_offset_m": z_canteen,
            "material": "Masonry / Plaster",
            "openings": [],
            "source_sheet": canteen_sheet,
            "building": "canteen",
        })
    # Open west colonnade facing basketball court (6 columns)
    n_c_cols = 6
    for ci in range(n_c_cols):
        t = ci / (n_c_cols - 1)
        cx = c_sw[0] + (c_nw[0] - c_sw[0]) * t
        cy = c_sw[1] + (c_nw[1] - c_sw[1]) * t
        _emit({
            "id": f"site_canteen_col_{ci}",
            "kind": "column",
            "discipline": "structural",
            "name": f"Kantin Column {ci + 1}",
            "code": "K-KTN",
            "x_m": _r4(cx),
            "y_m": _r4(cy),
            "width_m": 0.25,
            "depth_m": 0.25,
            "height_m": cant_h,
            "z_offset_m": z_canteen,
            "rotation_deg": _r4(math.degrees(math.atan2(ku_x[1], ku_x[0]))),
            "concrete_grade": "K-250",
            "source_sheet": canteen_sheet,
            "building": "canteen",
        })
    # Canted sloped metal shed roof (Atap Kantin) using true 3D polygon (high on east wall, lower on west eave)
    ov = 0.65
    rf_sw = (c_sw[0] - ku_x[0] * ov - ku_y[0] * ov, c_sw[1] - ku_x[1] * ov - ku_y[1] * ov, _r4(z_canteen + cant_h + 0.12))
    rf_se = (c_se[0] + ku_x[0] * 0.35 - ku_y[0] * ov, c_se[1] + ku_x[1] * 0.35 - ku_y[1] * ov, _r4(z_canteen + cant_h + 0.78))
    rf_ne = (c_ne[0] + ku_x[0] * 0.35 + ku_y[0] * ov, c_ne[1] + ku_x[1] * 0.35 + ku_y[1] * ov, _r4(z_canteen + cant_h + 0.78))
    rf_nw = (c_nw[0] - ku_x[0] * ov + ku_y[0] * ov, c_nw[1] - ku_x[1] * ov + ku_y[1] * ov, _r4(z_canteen + cant_h + 0.12))
    _emit({
        "id": "site_canteen_roof",
        "kind": "roof",
        "discipline": "architectural",
        "name": "Atap Kantin (Sloped Metal Roof)",
        "tag": "RF-KTN",
        "polygon_3d_m": [[_r4(p[0]), _r4(p[1]), p[2]] for p in (rf_sw, rf_se, rf_ne, rf_nw)],
        "thickness_m": 0.12,
        "z_offset_m": _r4(z_canteen + cant_h),
        "slope_deg": 6.0,
        "roof_style": "shed",
        "material": "Spandek Metal Roof",
        "source_sheet": canteen_sheet,
        "building": "canteen",
    })

    # ── 2. Connecting Corridor Canopy (Main Building -> Canteen & Court) & North Pergola ──
    corr_x0 = bx0 + 11.2
    corr_x1 = min(bx1 - 6.0, ec_s[0])
    corr_y0 = min(corridor_y - 2.6, by0 - 4.8)
    corr_y1 = by0 - 0.15
    corr_h = 3.05
    _emit({
        "id": "site_canopy_corridor_roof",
        "kind": "roof",
        "discipline": "architectural",
        "name": "Kanopi Koridor (Connecting Canopy)",
        "tag": "RF-CAN",
        "polygon_3d_m": [
            [_r4(corr_x0), _r4(corr_y1), _r4(z_corr + corr_h + 0.35)],
            [_r4(corr_x1), _r4(corr_y1), _r4(z_corr + corr_h + 0.35)],
            [_r4(corr_x1), _r4(corr_y0), _r4(z_corr + corr_h)],
            [_r4(corr_x0), _r4(corr_y0), _r4(z_corr + corr_h)],
        ],
        "thickness_m": 0.10,
        "z_offset_m": _r4(z_corr + corr_h),
        "slope_deg": 4.5,
        "roof_style": "shed",
        "material": "Steel Frame & Polycarbonate Canopy",
        "source_sheet": canteen_sheet,
        "building": "canopy",
    })
    for ci in range(5):
        cx = corr_x0 + (corr_x1 - corr_x0) * (ci / 4.0)
        _emit({
            "id": f"site_canopy_corridor_col_{ci + 1}",
            "kind": "column",
            "discipline": "structural",
            "name": f"Corridor Canopy Column {ci + 1}",
            "code": "ST-CAN",
            "x_m": _r4(cx),
            "y_m": _r4(corr_y0 + 0.25),
            "width_m": 0.16,
            "depth_m": 0.16,
            "height_m": corr_h,
            "z_offset_m": z_corr,
            "concrete_grade": "SS400 Steel",
            "source_sheet": canteen_sheet,
            "building": "canopy",
        })

    # North Amphitheater Pergola Canopy (shading north court/amphitheater walkway)
    pg_x0 = rw_n[0] + 0.4
    pg_x1 = pg_x0 + 11.8
    pg_y_s = rw_n[1] - 0.6
    pg_y_n = pg_y_s - 4.8
    pg_h = 3.2
    _emit({
        "id": "site_canopy_pergola_roof",
        "kind": "roof",
        "discipline": "architectural",
        "name": "North Amphitheater Pergola Canopy",
        "tag": "RF-PRG",
        "polygon_3d_m": [
            [_r4(pg_x0), _r4(pg_y_s), _r4(z_lower + pg_h)],
            [_r4(pg_x1), _r4(pg_y_s + 1.1), _r4(z_lower + pg_h)],
            [_r4(pg_x1 + 0.4), _r4(pg_y_n + 1.1), _r4(z_lower + pg_h + 0.45)],
            [_r4(pg_x0 + 0.4), _r4(pg_y_n), _r4(z_lower + pg_h + 0.45)],
        ],
        "thickness_m": 0.10,
        "z_offset_m": _r4(z_lower + pg_h),
        "slope_deg": 5.0,
        "roof_style": "shed",
        "material": "Steel Pergola Canopy",
        "source_sheet": src_sheet,
        "building": "canopy",
    })
    for ci in range(4):
        t = ci / 3.0
        px = pg_x0 + (pg_x1 - pg_x0) * t
        py = pg_y_s + 1.1 * t
        _emit({
            "id": f"site_canopy_pergola_col_{ci + 1}",
            "kind": "column",
            "discipline": "structural",
            "name": f"Pergola Column {ci + 1}",
            "code": "ST-PRG",
            "x_m": _r4(px),
            "y_m": _r4(py),
            "width_m": 0.16,
            "depth_m": 0.16,
            "height_m": pg_h,
            "z_offset_m": z_lower,
            "concrete_grade": "SS400 Steel",
            "source_sheet": src_sheet,
            "building": "canopy",
        })

    # ── 3. POS SATPAM (Guardhouse at Central Entrance Island, ELV -0.49, Rotated Parallel to Road) ──
    mid_s = 0.5 * (exit_s1 + ent_s0)
    gh_cx = fx0 + fux * mid_s + inx * 2.8
    gh_cy = fy0 + fuy * mid_s + iny * 2.8
    gh_pts = _oriented_rect(gh_cx, gh_cy, fux, fuy, half_len=1.8, half_w=1.45)  # 3.6m x 2.9m
    gh_h = 2.95
    _emit({
        "id": "site_guardhouse_slab",
        "kind": "slab",
        "discipline": "architectural",
        "name": "Pos Satpam / Guardhouse Floor Slab (ELV -0.49m)",
        "polygon_m": gh_pts,
        "thickness_m": 0.15,
        "z_offset_m": _r4(z_upper - 0.05),
        "source_sheet": guardhouse_sheet,
        "building": "guardhouse",
    })
    gh_sides = [("nw", gh_pts[0], gh_pts[1]), ("ne", gh_pts[1], gh_pts[2]), ("se", gh_pts[2], gh_pts[3]), ("sw", gh_pts[3], gh_pts[0])]
    for sn, p1, p2 in gh_sides:
        slen = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        ops = []
        if sn == "se" and slen >= 1.8:
            ops.append(bim_model.normalize_opening({"id": "op_gh_door", "kind": "door", "offset_m": round(0.5 * (slen - 0.85), 3), "width_m": 0.85, "height_m": 2.1, "sill_m": 0.0, "tag": "D"}))
        elif sn in ("nw", "ne", "sw") and slen >= 1.8:
            ops.append(bim_model.normalize_opening({"id": f"op_gh_win_{sn}", "kind": "window", "offset_m": round(0.5 * (slen - 1.3), 3), "width_m": 1.3, "height_m": 1.15, "sill_m": 0.95, "tag": "W"}))
        _emit({
            "id": f"site_guardhouse_wall_{sn}",
            "kind": "wall",
            "discipline": "architectural",
            "name": f"Pos Satpam Wall ({sn.upper()})",
            "tag": "W-SITE",
            "x1_m": p1[0],
            "y1_m": p1[1],
            "x2_m": p2[0],
            "y2_m": p2[1],
            "thickness_m": 0.15,
            "height_m": gh_h,
            "z_offset_m": _r4(z_upper + 0.10),
            "material": "Masonry / Plaster",
            "openings": ops,
            "source_sheet": guardhouse_sheet,
            "building": "guardhouse",
        })
    gh_roof = _oriented_rect(gh_cx, gh_cy, fux, fuy, half_len=2.35, half_w=1.95)
    _emit({
        "id": "site_guardhouse_roof",
        "kind": "roof",
        "discipline": "architectural",
        "name": "Pos Satpam Flat RC Roof",
        "tag": "RF-GH",
        "polygon_m": gh_roof,
        "thickness_m": 0.15,
        "z_offset_m": _r4(z_upper + gh_h + 0.10),
        "slope_deg": 0.0,
        "roof_style": "flat",
        "material": "Concrete Roof Deck",
        "source_sheet": guardhouse_sheet,
        "building": "guardhouse",
    })

    # ── 4. RUANG UTILITAS / T. SAMPAH & R. GENSET (SW corner beside parking, ELV -0.48) ──
    ut_x0 = wp_s[0] + 0.3
    ut_x1 = bx0 - 0.55
    ut_y0 = by0 + 9.4
    ut_y1 = by1 + 0.4
    ut_h = 3.1
    if ut_x1 - ut_x0 >= 2.5 and ut_y1 - ut_y0 >= 2.5:
        _emit({
            "id": "site_utility_slab",
            "kind": "slab",
            "discipline": "architectural",
            "name": "Ruang Utilitas / T. Sampah & Genset Slab (ELV -0.48m)",
            "polygon_m": _rect_poly(ut_x0, ut_y0, ut_x1, ut_y1),
            "thickness_m": 0.15,
            "z_offset_m": _r4(z_park - 0.15),
            "source_sheet": utility_sheet,
            "building": "utility",
        })
        for sn, x1, y1, x2, y2 in (
            ("north", ut_x0, ut_y0, ut_x1, ut_y0),
            ("south", ut_x0, ut_y1, ut_x1, ut_y1),
            ("west", ut_x0, ut_y0, ut_x0, ut_y1),
            ("east", ut_x1, ut_y0, ut_x1, ut_y1),
        ):
            slen = math.hypot(x2 - x1, y2 - y1)
            ops = []
            if sn == "north" and slen >= 2.2:
                ops.append(bim_model.normalize_opening({"id": "op_ut_door", "kind": "door", "offset_m": round(0.5 * (slen - 1.2), 3), "width_m": 1.2, "height_m": 2.1, "sill_m": 0.0, "tag": "D-UT"}))
            _emit({
                "id": f"site_utility_wall_{sn}",
                "kind": "wall",
                "discipline": "architectural",
                "name": f"Ruang Utilitas Wall ({sn.title()})",
                "tag": "W-SITE",
                "x1_m": _r4(x1),
                "y1_m": _r4(y1),
                "x2_m": _r4(x2),
                "y2_m": _r4(y2),
                "thickness_m": 0.15,
                "height_m": ut_h,
                "z_offset_m": z_park,
                "material": "Masonry / Plaster",
                "openings": ops,
                "source_sheet": utility_sheet,
                "building": "utility",
            })
        _emit({
            "id": "site_utility_roof",
            "kind": "roof",
            "discipline": "architectural",
            "name": "Ruang Utilitas Flat RC Roof",
            "tag": "RF-UT",
            "polygon_m": _rect_poly(ut_x0 - 0.35, ut_y0 - 0.35, ut_x1 + 0.35, ut_y1 + 0.35),
            "thickness_m": 0.15,
            "z_offset_m": _r4(z_park + ut_h),
            "slope_deg": 0.0,
            "roof_style": "flat",
            "material": "Concrete Roof Deck",
            "source_sheet": utility_sheet,
            "building": "utility",
        })

    # ── 5. Polygonal Precast Perimeter Fence (PAGAR PANEL PRECAST KELILING) & Portals ──
    sb = layout["site_boundary"]
    # sb indices: 0=sw, 1=west_mid, 2=exit_corner, 3=ent_corner, 4=ne_corner, 5=east_step_in, 6=east_step_out, 7=se_corner
    # Segment (2 -> 3) is the NW road frontage where ENTRANCE and EXIT gates sit!
    fence_runs: list[tuple[str, tuple[float, float], tuple[float, float], float]] = [
        ("west_lower", sb[0], sb[1], z_park),
        ("west_exit", sb[1], sb[2], z_upper),
        # NW frontage solid section between EXIT and ENTRANCE
        (
            "nw_front_mid",
            (fx0 + fux * exit_s1, fy0 + fuy * exit_s1),
            (fx0 + fux * ent_s0, fy0 + fuy * ent_s0),
            z_upper,
        ),
        ("north", sb[3], sb[4], z_lower),
        ("east_canteen", sb[4], sb[5], z_lower),
        ("east_step", sb[5], sb[6], z_lower),
        ("east_main", sb[6], sb[7], z_corr),
        ("south", sb[7], sb[0], z_corr),
    ]

    post_idx = 0
    for fn, p1, p2, fz in fence_runs:
        seg_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        if seg_len < 0.8:
            continue
        _emit({
            "id": f"site_fence_{fn}",
            "kind": "wall",
            "discipline": "architectural",
            "name": f"Pagar Panel Precast ({fn.replace('_', ' ').title()})",
            "tag": "PG",
            "x1_m": _r4(p1[0]),
            "y1_m": _r4(p1[1]),
            "x2_m": _r4(p2[0]),
            "y2_m": _r4(p2[1]),
            "thickness_m": 0.16,
            "height_m": 2.20,
            "z_offset_m": _r4(fz - 0.05),
            "material": "Precast Concrete Panel Fence",
            "openings": [],
            "source_sheet": fence_sheet,
            "building": "fence",
        })
        # Precast concrete fence posts every ~3.2m
        n_posts = max(2, int(round(seg_len / 3.2)) + 1)
        for pi in range(n_posts):
            t = pi / (n_posts - 1)
            post_idx += 1
            _emit({
                "id": f"site_fence_post_{post_idx}",
                "kind": "column",
                "discipline": "structural",
                "name": f"Precast Fence Post #{post_idx}",
                "code": "PG-COL",
                "x_m": _r4(p1[0] + (p2[0] - p1[0]) * t),
                "y_m": _r4(p1[1] + (p2[1] - p1[1]) * t),
                "width_m": 0.24,
                "depth_m": 0.24,
                "height_m": 2.35,
                "z_offset_m": _r4(fz - 0.05),
                "concrete_grade": "Precast Concrete",
                "source_sheet": fence_sheet,
                "building": "fence",
            })

    # Entrance & Exit Portal Gate Frames aligned along NW road frontage
    for ptag, s0, s1, plabel in (
        ("entrance", ent_s0, ent_s1, "Entrance Portal"),
        ("exit", exit_s0, exit_s1, "Exit Portal"),
    ):
        g0 = (fx0 + fux * s0, fy0 + fuy * s0)
        g1 = (fx0 + fux * s1, fy0 + fuy * s1)
        portal_z = _r4(0.5 * (z_road + z_upper))
        for gi, gp in enumerate((g0, g1), 1):
            _emit({
                "id": f"site_portal_{ptag}_pillar_{gi}",
                "kind": "column",
                "discipline": "structural",
                "name": f"{plabel} Pillar {gi}",
                "code": "PORTAL",
                "x_m": _r4(gp[0]),
                "y_m": _r4(gp[1]),
                "width_m": 0.45,
                "depth_m": 0.45,
                "height_m": 4.30,
                "z_offset_m": portal_z,
                "rotation_deg": _r4(math.degrees(math.atan2(fuy, fux))),
                "concrete_grade": "K-300 / Steel",
                "source_sheet": fence_sheet,
                "building": "fence",
            })
        _emit({
            "id": f"site_portal_{ptag}_beam",
            "kind": "beam",
            "discipline": "structural",
            "name": f"{plabel} Sign Beam",
            "code": "PORTAL",
            "x1_m": _r4(g0[0] - fux * 0.35),
            "y1_m": _r4(g0[1] - fuy * 0.35),
            "x2_m": _r4(g1[0] + fux * 0.35),
            "y2_m": _r4(g1[1] + fuy * 0.35),
            "width_m": 0.42,
            "depth_m": 0.72,
            "z_offset_m": _r4(portal_z + 3.65),
            "concrete_grade": "SS400 Steel / Cladding",
            "source_sheet": fence_sheet,
            "building": "fence",
        })

    return out


# ── Courtyard Gardens & Generic Fallback Builders ────────────────────────────


def _append_courtyard_gardens(bim: Mapping[str, Any], site_fl: int, out: list[dict[str, Any]]) -> None:
    rooms = bim.get("rooms") or []
    g_seq = 0
    for rm in rooms:
        rnm = str(rm.get("name") or "")
        if not re.search(r"\b(?:taman|garden|courtyard)\b", rnm, re.I):
            continue
        poly = rm.get("polygon_m") or []
        if len(poly) < 3:
            continue
        g_seq += 1
        rfl = int(_num(rm.get("floor_index"), site_fl))
        out.append(bim_model.normalize_element({
            "id": f"ls_garden_{g_seq}",
            "kind": "landscape",
            "discipline": "architectural",
            "name": rnm.strip() or f"Courtyard Garden {g_seq}",
            "subtype": "garden",
            "floor_index": rfl,
            "polygon_m": poly,
            "z_offset_m": 0.01,
            "thickness_m": 0.12,
            "color_hex": "#6c9a5e",
            "material": "Planted Courtyard",
            "source": "site_landscape",
        }))
        cx = sum(float(p[0]) for p in poly) / len(poly)
        cy = sum(float(p[1]) for p in poly) / len(poly)
        for ti, (ox, oy, rad, h) in enumerate(((-0.7, -0.8, 0.85, 2.9), (0.8, 0.7, 0.75, 2.5)), 1):
            out.append(bim_model.normalize_element({
                "id": f"ls_garden_tree_{g_seq}_{ti}",
                "kind": "landscape",
                "discipline": "architectural",
                "name": f"Courtyard Tree {ti}",
                "subtype": "tree",
                "floor_index": rfl,
                "x_m": _r3(cx + ox),
                "y_m": _r3(cy + oy),
                "radius_m": rad,
                "height_m": h,
                "z_offset_m": 0.10,
                "color_hex": "#5f8c56",
                "material": "Tree",
                "source": "site_landscape",
            }))


def _build_generic_landscape_and_infra(
    project_id: str,
    bim: Mapping[str, Any],
    target_sheets: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    bounds = _building_bounds(bim)
    if bounds is None:
        return []
    bx0, bx1, by0, by1 = bounds
    site_fl, _base_z = _site_reference_floor(bim)
    out: list[dict[str, Any]] = []
    pad = 2.2

    out.append(bim_model.normalize_element({
        "id": "ls_apron_main",
        "kind": "landscape",
        "discipline": "architectural",
        "name": "Perimeter Walkway",
        "subtype": "paving",
        "floor_index": site_fl,
        "polygon_m": _rect_poly(bx0 - pad, by0 - pad, bx1 + pad, by1 + pad),
        "z_offset_m": -0.18,
        "thickness_m": 0.14,
        "color_hex": "#cbd3dc",
        "material": "Concrete Paving",
        "source": "site_landscape",
    }))

    has_court = False
    has_parking = False
    for rm in bim.get("rooms") or []:
        rnm = str(rm.get("name") or "").lower()
        if "lapangan" in rnm or "basket" in rnm:
            has_court = True
    for sh in target_sheets or []:
        blob = f"{sh.get('sheet_no') or ''} {sh.get('title') or ''} {sh.get('layout') or ''}".lower()
        if "parkir" in blob or "entrance" in blob or "site" in blob:
            has_parking = True

    for lid, lname, poly in (
        ("ls_lawn_north", "North Site Lawn", _rect_poly(bx0 - 16.0, by0 - 22.0, bx1 + 14.0, by0 - pad)),
        ("ls_lawn_south", "South Site Lawn", _rect_poly(bx0 - 16.0, by1 + pad, bx1 + 14.0, by1 + 10.0)),
        ("ls_lawn_west", "West Site Lawn", _rect_poly(bx0 - 16.0, by0 - pad, bx0 - pad, by1 + pad)),
        ("ls_lawn_east", "East Site Lawn", _rect_poly(bx1 + pad, by0 - pad, bx1 + 14.0, by1 + pad)),
    ):
        out.append(bim_model.normalize_element({
            "id": lid,
            "kind": "landscape",
            "discipline": "architectural",
            "name": lname,
            "subtype": "lawn",
            "floor_index": site_fl,
            "polygon_m": poly,
            "z_offset_m": -0.22,
            "thickness_m": 0.14,
            "color_hex": "#89ab78",
            "material": "Grass Lawn",
            "source": "site_landscape",
        }))

    if has_court:
        out.append(bim_model.normalize_element({
            "id": "ls_court_basket",
            "kind": "landscape",
            "discipline": "architectural",
            "name": "Sports / Basketball Court",
            "subtype": "court",
            "floor_index": site_fl,
            "polygon_m": _rect_poly(bx0 + 12.0, by0 - 19.5, bx1 - 2.0, by0 - 4.5),
            "z_offset_m": -0.17,
            "thickness_m": 0.12,
            "color_hex": "#b96a52",
            "material": "Sports Court Surfacing",
            "source": "site_landscape",
        }))

    if has_parking or has_court:
        out.append(bim_model.normalize_element({
            "id": "ls_driveway_entry",
            "kind": "landscape",
            "discipline": "architectural",
            "name": "Parking & Entry Driveway",
            "subtype": "driveway",
            "floor_index": site_fl,
            "polygon_m": _rect_poly(bx0 - 11.5, by0 - 22.0, bx0 + 9.5, by0 - pad),
            "z_offset_m": -0.19,
            "thickness_m": 0.12,
            "color_hex": "#64748b",
            "material": "Asphalt / Paver Driveway",
            "source": "site_landscape",
            "building": "road",
        }))
        # Generic front approach road along north boundary
        out.append(bim_model.normalize_element({
            "id": "site_road_main",
            "kind": "landscape",
            "discipline": "architectural",
            "name": "Front Access Road",
            "subtype": "road",
            "floor_index": site_fl,
            "polygon_m": _rect_poly(bx0 - 20.0, by0 - 28.5, bx1 + 18.0, by0 - 22.5),
            "z_offset_m": -0.22,
            "thickness_m": 0.14,
            "color_hex": "#4b5563",
            "material": "Asphalt Roadway",
            "source": "site_landscape",
            "building": "road",
        }))
        out.append(bim_model.normalize_element({
            "id": "site_curb_road_main",
            "kind": "landscape",
            "discipline": "architectural",
            "name": "Road Curb (Kanstin)",
            "subtype": "curb",
            "floor_index": site_fl,
            "polyline_m": [[_r4(bx0 - 20.0), _r4(by0 - 22.4)], [_r4(bx1 + 18.0), _r4(by0 - 22.4)]],
            "width_m": 0.18,
            "height_m": 0.16,
            "thickness_m": 0.16,
            "z_offset_m": -0.10,
            "color_hex": "#9ca3af",
            "material": "Precast Concrete Kanstin",
            "source": "site_landscape",
            "building": "road",
        }))

    _append_courtyard_gardens(bim, site_fl, out)

    tree_pts: list[tuple[float, float, float, float]] = []
    for idx, x in enumerate(range(int(bx0 - 12), int(bx1 + 12), 9)):
        tree_pts.append((float(x), by1 + 6.8, 1.7 + (idx % 3) * 0.2, 4.8 + (idx % 3) * 0.6))
    for idx, y in enumerate(range(int(by0 - 16), int(by1 + 6), 8)):
        tree_pts.append((bx1 + 8.5, float(y), 1.8 + (idx % 2) * 0.25, 5.1 + (idx % 3) * 0.5))
    for idx, y in enumerate(range(int(by0 - 16), int(by1 + 6), 8)):
        tree_pts.append((bx0 - 13.8, float(y), 1.65 + (idx % 2) * 0.25, 4.9 + (idx % 2) * 0.7))

    for ti, (tx_m, ty_m, rad, h) in enumerate(tree_pts, 1):
        out.append(bim_model.normalize_element({
            "id": f"ls_tree_{ti}",
            "kind": "landscape",
            "discipline": "architectural",
            "name": f"Tree {ti}",
            "subtype": "tree",
            "floor_index": site_fl,
            "x_m": _r3(tx_m),
            "y_m": _r3(ty_m),
            "radius_m": round(rad, 2),
            "height_m": round(h, 2),
            "z_offset_m": -0.08,
            "color_hex": "#5f8c56",
            "material": "Tree",
            "source": "site_landscape",
        }))
    return out


def _build_generic_site_structures(
    bim: Mapping[str, Any],
    sheet_entries: Sequence[Mapping[str, str]],
) -> list[dict[str, Any]]:
    if not sheet_entries:
        return []

    def _find_site_sheet(prefix: str, pattern: re.Pattern[str]) -> str | None:
        for ent in sheet_entries:
            sno = ent["sheet_no"]
            stitle = ent["sheet_title"]
            if (prefix and sno.startswith(prefix)) or (stitle and pattern.search(stitle)):
                return sno or stitle
        return None

    canteen_sheet = _find_site_sheet("A12-", _SITE_CANTEEN_RE)
    guardhouse_sheet = _find_site_sheet("", _SITE_GUARDHOUSE_RE) or _find_site_sheet("A13-", _SITE_GUARDHOUSE_RE)
    utility_sheet = _find_site_sheet("", _SITE_UTILITY_RE)
    if utility_sheet is None:
        for ent in sheet_entries:
            if ent["sheet_no"].startswith("A13-") and not _SITE_GUARDHOUSE_RE.search(ent["sheet_title"]):
                utility_sheet = ent["sheet_no"]
                break
    fence_sheet = _find_site_sheet("A14-", _SITE_FENCE_RE)

    if not any((canteen_sheet, guardhouse_sheet, utility_sheet, fence_sheet)):
        return []

    bounds = _building_bounds(bim)
    if bounds is None:
        return []
    bx0, bx1, by0, by1 = bounds
    site_fl, _base_z = _site_reference_floor(bim)
    out: list[dict[str, Any]] = []

    def _add_box_building(
        bldg: str, label: str, sheet: str,
        x0: float, y0: float, x1: float, y1: float, height_m: float,
        *, open_front: bool = False, has_door: bool = True, roof_style: str = "flat", slope_deg: float = 0.0,
    ) -> None:
        out.append(bim_model.normalize_element({
            "id": f"site_{bldg}_slab",
            "kind": "slab",
            "discipline": "architectural",
            "name": f"{label} Floor Slab",
            "floor_index": site_fl,
            "polygon_m": _rect_poly(x0, y0, x1, y1),
            "thickness_m": 0.15,
            "z_offset_m": -0.08,
            "source": "site_structures",
            "source_sheet": sheet,
            "site_structure": True,
            "building": bldg,
        }))
        w_segs = [("north", x0, y0, x1, y0), ("west", x0, y0, x0, y1), ("east", x1, y0, x1, y1)]
        if not open_front:
            w_segs.append(("south", x0, y1, x1, y1))
        else:
            for ci in range(4):
                cx = round(x0 + (x1 - x0) * (ci / 3.0), 4)
                out.append(bim_model.normalize_element({
                    "id": f"site_{bldg}_col_{ci}",
                    "kind": "column",
                    "discipline": "structural",
                    "name": f"{label} Column {ci + 1}",
                    "code": "KP",
                    "floor_index": site_fl,
                    "x_m": cx,
                    "y_m": round(y1, 4),
                    "width_m": 0.25,
                    "depth_m": 0.25,
                    "height_m": height_m,
                    "z_offset_m": 0.07,
                    "concrete_grade": "K-250",
                    "source": "site_structures",
                    "source_sheet": sheet,
                    "site_structure": True,
                    "building": bldg,
                }))
        for sn, px1, py1, px2, py2 in w_segs:
            ops: list[dict[str, Any]] = []
            slen = math.hypot(px2 - px1, py2 - py1)
            if has_door and sn == "south" and slen >= 2.2:
                ops.append(bim_model.normalize_opening({"id": f"op_{bldg}_door", "kind": "door", "offset_m": round(0.5 * (slen - 0.9), 4), "width_m": 0.9, "height_m": 2.1, "sill_m": 0.0, "tag": "D"}))
            elif sn in ("east", "west") and slen >= 3.2 and bldg == "guardhouse":
                ops.append(bim_model.normalize_opening({"id": f"op_{bldg}_win_{sn}", "kind": "window", "offset_m": round(0.5 * (slen - 1.4), 4), "width_m": 1.4, "height_m": 1.1, "sill_m": 0.95, "tag": "W"}))
            out.append(bim_model.normalize_element({
                "id": f"site_{bldg}_wall_{sn}",
                "kind": "wall",
                "discipline": "architectural",
                "name": f"{label} Wall ({sn.title()})",
                "tag": "W-SITE",
                "floor_index": site_fl,
                "x1_m": round(px1, 4),
                "y1_m": round(py1, 4),
                "x2_m": round(px2, 4),
                "y2_m": round(py2, 4),
                "thickness_m": 0.15,
                "height_m": height_m,
                "z_offset_m": 0.07,
                "material": "Masonry / Plaster",
                "openings": ops,
                "source": "site_structures",
                "source_sheet": sheet,
                "site_structure": True,
                "building": bldg,
            }))
        ov = 0.6
        out.append(bim_model.normalize_element({
            "id": f"site_{bldg}_roof",
            "kind": "roof",
            "discipline": "architectural",
            "name": f"{label} Roof",
            "tag": "RF-SITE",
            "floor_index": site_fl,
            "polygon_m": _rect_poly(x0 - ov, y0 - ov, x1 + ov, y1 + ov),
            "thickness_m": 0.15,
            "z_offset_m": round(height_m + 0.07, 4),
            "slope_deg": slope_deg,
            "roof_style": roof_style,
            "ridge_axis": "x",
            "material": "Spandek Metal Roof" if slope_deg > 0 else "Concrete Roof Deck",
            "source": "site_structures",
            "source_sheet": sheet,
            "site_structure": True,
            "building": bldg,
        }))

    if canteen_sheet:
        _add_box_building("canteen", "Kantin / Canteen", canteen_sheet, bx1 + 4.0, by0 - 14.0, bx1 + 12.5, by0 - 6.0, 3.2, open_front=True, has_door=False, roof_style="shed", slope_deg=6.0)
    if guardhouse_sheet:
        _add_box_building("guardhouse", "Pos Jaga / Guardhouse", guardhouse_sheet, bx0 - 11.0, by0 - 19.0, bx0 - 7.0, by0 - 15.0, 2.9, open_front=False, has_door=True, roof_style="flat", slope_deg=0.0)
    if utility_sheet:
        _add_box_building("utility", "Ruang Utilitas / Utility", utility_sheet, bx0 - 11.5, by1 + 3.2, bx0 - 4.5, by1 + 8.4, 3.1, open_front=False, has_door=True, roof_style="flat", slope_deg=0.0)
    if fence_sheet:
        fx0, fy0 = bx0 - 15.5, by0 - 21.5
        fx1, fy1 = bx1 + 13.5, by1 + 9.5
        for fn, px1, py1, px2, py2 in (
            ("north_w", fx0, fy0, bx0 - 5.5, fy0),
            ("north_e", bx0 + 0.5, fy0, fx1, fy0),
            ("south", fx0, fy1, fx1, fy1),
            ("west", fx0, fy0, fx0, fy1),
            ("east", fx1, fy0, fx1, fy1),
        ):
            out.append(bim_model.normalize_element({
                "id": f"site_fence_{fn}",
                "kind": "wall",
                "discipline": "architectural",
                "name": f"Perimeter Fence ({fn.replace('_', ' ').title()})",
                "tag": "PG",
                "floor_index": site_fl,
                "x1_m": round(px1, 4),
                "y1_m": round(py1, 4),
                "x2_m": round(px2, 4),
                "y2_m": round(py2, 4),
                "thickness_m": 0.20,
                "height_m": 2.20,
                "z_offset_m": -0.05,
                "material": "Masonry / Steel Fence",
                "openings": [],
                "source": "site_structures",
                "source_sheet": fence_sheet,
                "site_structure": True,
                "building": "fence",
            }))
        gate_x0, gate_x1 = bx0 - 5.5, bx0 + 0.5
        for gi, gx in enumerate((gate_x0, gate_x1), 1):
            out.append(bim_model.normalize_element({
                "id": f"site_portal_pillar_{gi}",
                "kind": "column",
                "discipline": "structural",
                "name": f"Entrance Portal Pillar {gi}",
                "code": "PORTAL",
                "floor_index": site_fl,
                "x_m": round(gx, 4),
                "y_m": round(fy0, 4),
                "width_m": 0.45,
                "depth_m": 0.45,
                "height_m": 4.2,
                "z_offset_m": -0.05,
                "concrete_grade": "K-300 / Steel",
                "source": "site_structures",
                "source_sheet": fence_sheet,
                "site_structure": True,
                "building": "fence",
            }))
        out.append(bim_model.normalize_element({
            "id": "site_portal_beam",
            "kind": "beam",
            "discipline": "structural",
            "name": "Entrance Portal Sign Beam",
            "code": "PORTAL",
            "floor_index": site_fl,
            "x1_m": round(gate_x0 - 0.3, 4),
            "y1_m": round(fy0, 4),
            "x2_m": round(gate_x1 + 0.3, 4),
            "y2_m": round(fy0, 4),
            "width_m": 0.40,
            "depth_m": 0.70,
            "z_offset_m": 3.75,
            "concrete_grade": "SS400 Steel / Cladding",
            "source": "site_structures",
            "source_sheet": fence_sheet,
            "site_structure": True,
            "building": "fence",
        }))
    return out


# ── Public Entry Points ──────────────────────────────────────────────────────


def build_landscape_and_infra_elements(
    project_id: str,
    bim: Mapping[str, Any],
    target_sheets: Sequence[Mapping[str, Any]],
    *,
    layout: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build full site landscape, roads, ramps, parking, curbs, drainage, amphitheater, court & trees."""
    site_layout = layout if layout is not None else extract_site_plan_layout(project_id, bim, target_sheets)
    if site_layout.get("registered"):
        return _build_registered_landscape_and_infra(bim, site_layout)
    return _build_generic_landscape_and_infra(project_id, bim, target_sheets)


def build_site_structure_elements(
    project_id: str,
    bim: Mapping[str, Any],
    target_sheets: Sequence[Mapping[str, Any]],
    *,
    layout: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build 3D auxiliary site structures (canteen, canopies, guardhouse, utility, fence & portals)."""
    sheet_entries = _sheet_match_entries(bim, target_sheets)
    site_layout = layout if layout is not None else extract_site_plan_layout(project_id, bim, target_sheets)
    if site_layout.get("registered"):
        return _build_registered_site_structures(bim, site_layout, sheet_entries)
    return _build_generic_site_structures(bim, sheet_entries)
