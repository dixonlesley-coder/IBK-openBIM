"""CAD sheet-splitting and lossless CAD metadata extraction for DWG / DXF drawings.

Handles:
  1. Separating multi-sheet CAD drawings into 1 PDF page per sheet:
     - Uses real Paper-Space layouts when present (ignoring empty AutoCAD Layout1/2 stubs).
     - Detects & splits title-block / border frames arranged side-by-side in Model Space
       (via closed border rectangles, axis-aligned outer border lines, repeated INSERT title
       blocks, or well-separated spatial islands), sorted in reading order.
  2. Deriving exact scale (``units_per_px`` in OpenTakeoff feet-per-canvas-pixel at 2.0 px/pt)
     from Paper-Space viewport zoom + ``$INSUNITS``, or Model-Space CAD units + ``$INSUNITS``
     + ``DIMENSION`` entities.
  3. Extracting lossless per-sheet CAD hints (layers, block counts & title-block attributes,
     DIMENSION readings, and key schedule/callouts) to ground AI Vision indexing & rebar parsing.
"""
from __future__ import annotations

import math
import re
from statistics import median
from typing import Any

import scale_labels

FEET_PER_METER = 1.0 / 0.3048
PX_PER_PT = float(scale_labels.PX_PER_PT)

INSUNITS_MAP: dict[int, tuple[str, float | None]] = {
    0: ("unitless", None),
    1: ("in", 0.0254),
    2: ("ft", 0.3048),
    3: ("mi", 1609.344),
    4: ("mm", 0.001),
    5: ("cm", 0.01),
    6: ("m", 1.0),
    7: ("km", 1000.0),
    8: ("uin", 0.0254e-6),
    9: ("mil", 0.0254e-3),
    10: ("yd", 0.9144),
    14: ("dm", 0.1),
}

_ISO_WIDTHS_MM = (1189.0, 841.0, 594.0, 420.0, 297.0)
_STANDARD_RATIOS = (1, 2, 5, 10, 20, 25, 40, 50, 75, 100, 125, 150, 200, 250, 300, 400, 500, 1000, 2000)

_TITLE_BLOCK_HINT_RE = re.compile(
    r"(?:kop|title|border|frame|etiket|sheet|format|kops|a[0-4]|tb[_-]|stamp)",
    re.I,
)
_SHEET_NO_ATTR_KEYS = ("SHEET", "SHEET_NO", "SHEETNO", "DWG_NO", "DWGNO", "NO_GAMBAR", "NO.GAMBAR", "NOMOR", "DRG_NO")
_TITLE_ATTR_KEYS = ("TITLE", "SHEET_TITLE", "DRAWING_TITLE", "JUDUL", "NAMA_GAMBAR", "DESCRIPTION", "NAME")
_SCALE_ATTR_KEYS = ("SCALE", "SKALA")


def is_real_paper_layout(layout) -> bool:
    """True when a Paper-Space layout holds actual plotted content (not an empty default stub)."""
    if layout is None or getattr(layout, "name", "") == "Model":
        return False
    if len(layout) <= 1:
        return False
    vps = [vp for vp in layout.query("VIEWPORT") if vp.dxf.get("status", 1) > 0]
    if len(vps) >= 2:
        return True
    non_vp = sum(1 for e in layout if e.dxftype() != "VIEWPORT")
    return non_vp >= 3


def text_corners(t: dict) -> list[tuple[float, float]]:
    a, b, c, d, e, f = t["m"]
    w, h = t["width"], t["cap"]
    return [(e, f), (e + a * w, f + b * w), (e + c * h, f + d * h), (e + a * w + c * h, f + b * w + d * h)]


def content_bounds(lines: list, fills: list, texts: list[dict]) -> tuple[float, float, float, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for _lw, pts, _l in lines:
        for x, y in pts:
            xs.append(x)
            ys.append(y)
    for rings, _l in fills:
        for pts in rings:
            for x, y in pts:
                xs.append(x)
                ys.append(y)
    for t in texts:
        for x, y in text_corners(t):
            xs.append(x)
            ys.append(y)
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def _rect_valid(x0: float, y0: float, x1: float, y1: float, total_area: float) -> bool:
    w, h = x1 - x0, y1 - y0
    if w <= 1e-6 or h <= 1e-6:
        return False
    area = w * h
    if total_area > 0 and area < 0.015 * total_area:
        return False
    aspect = max(w, h) / max(1e-9, min(w, h))
    return 1.10 <= aspect <= 2.35


def _dedup_outer_frames(cands: list[tuple[float, float, float, float, str]]) -> list[tuple[float, float, float, float, str]]:
    """Collapse inner double-borders onto their enclosing outer frame and drop sub-boxes strictly inside a frame."""
    if not cands:
        return []
    # Largest area first
    ordered = sorted(cands, key=lambda b: -((b[2] - b[0]) * (b[3] - b[1])))
    kept: list[tuple[float, float, float, float, str]] = []
    for x0, y0, x1, y1, src in ordered:
        w, h = x1 - x0, y1 - y0
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        area = w * h
        skip = False
        for kx0, ky0, kx1, ky1, _ksrc in kept:
            kw, kh = kx1 - kx0, ky1 - ky0
            karea = kw * kh
            # Strictly inside an already-kept larger outer frame
            tol_x = 0.04 * kw
            tol_y = 0.04 * kh
            if x0 >= kx0 - tol_x and x1 <= kx1 + tol_x and y0 >= ky0 - tol_y and y1 <= ky1 + tol_y:
                skip = True
                break
            # Substantial overlap (>= 35% of this smaller box) -> likely same sheet border
            ix0, iy0 = max(x0, kx0), max(y0, ky0)
            ix1, iy1 = min(x1, kx1), min(y1, ky1)
            if ix1 > ix0 and iy1 > iy0 and ((ix1 - ix0) * (iy1 - iy0)) / max(1e-9, area) > 0.35:
                skip = True
                break
            if abs(cx - (kx0 + kx1) / 2.0) < 0.1 * max(w, kw) and abs(cy - (ky0 + ky1) / 2.0) < 0.1 * max(h, kh) and area < 1.1 * karea:
                skip = True
                break
        if not skip:
            kept.append((x0, y0, x1, y1, src))
    return kept


def _extract_rect_candidates(lines: list, bounds: tuple[float, float, float, float]) -> list[tuple[float, float, float, float, str]]:
    ax0, ay0, ax1, ay1 = bounds
    aw, ah = max(1e-6, ax1 - ax0), max(1e-6, ay1 - ay0)
    total_area = aw * ah
    cands: list[tuple[float, float, float, float, str]] = []

    h_segs: list[tuple[float, float, float]] = []  # (y, x0, x1)
    v_segs: list[tuple[float, float, float]] = []  # (x, y0, y1)

    for _lw, pts, _layer in lines:
        if len(pts) in (4, 5):
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            rw, rh = x1 - x0, y1 - y0
            if rw > 0 and rh > 0:
                tol = 0.008 * max(rw, rh)
                if len(pts) == 4 or (abs(pts[0][0] - pts[-1][0]) <= tol and abs(pts[0][1] - pts[-1][1]) <= tol):
                    if all(abs(p[0] - x0) <= tol or abs(p[0] - x1) <= tol for p in pts) and all(
                        abs(p[1] - y0) <= tol or abs(p[1] - y1) <= tol for p in pts
                    ):
                        if _rect_valid(x0, y0, x1, y1, total_area):
                            cands.append((x0, y0, x1, y1, "polyline_rect"))
        # Record significant horizontal & vertical segments for 4-LINE borders
        for i in range(len(pts) - 1):
            p0, p1 = pts[i], pts[i + 1]
            dx, dy = abs(p1[0] - p0[0]), abs(p1[1] - p0[1])
            if dx >= 0.06 * aw and dy <= max(1e-4, 0.004 * dx):
                h_segs.append(((p0[1] + p1[1]) / 2.0, min(p0[0], p1[0]), max(p0[0], p1[0])))
            elif dy >= 0.06 * ah and dx <= max(1e-4, 0.004 * dy):
                v_segs.append(((p0[0] + p1[0]) / 2.0, min(p0[1], p1[1]), max(p0[1], p1[1])))

    # Reconstruct axis-aligned boxes from matching 4-LINE segments
    if len(h_segs) >= 2 and len(v_segs) >= 2 and len(h_segs) <= 600 and len(v_segs) <= 600:
        # Bucket by approximate X span to avoid O(N^2) blowup
        for i in range(len(h_segs)):
            y_a, x0_a, x1_a = h_segs[i]
            w_a = x1_a - x0_a
            tol = 0.015 * w_a
            for j in range(i + 1, len(h_segs)):
                y_b, x0_b, x1_b = h_segs[j]
                if abs(x0_a - x0_b) > tol or abs(x1_a - x1_b) > tol:
                    continue
                y0, y1 = min(y_a, y_b), max(y_a, y_b)
                h_box = y1 - y0
                if not _rect_valid(min(x0_a, x0_b), y0, max(x1_a, x1_b), y1, total_area):
                    continue
                tol_v = 0.015 * max(w_a, h_box)
                has_left = any(abs(vx - x0_a) <= tol_v and vy0 <= y0 + tol_v and vy1 >= y1 - tol_v for vx, vy0, vy1 in v_segs)
                if not has_left:
                    continue
                has_right = any(abs(vx - x1_a) <= tol_v and vy0 <= y0 + tol_v and vy1 >= y1 - tol_v for vx, vy0, vy1 in v_segs)
                if has_right:
                    cands.append((min(x0_a, x0_b), y0, max(x1_a, x1_b), y1, "four_lines"))

    return cands


def _extract_block_frame_candidates(doc, bounds: tuple[float, float, float, float]) -> list[tuple[float, float, float, float, str]]:
    ax0, ay0, ax1, ay1 = bounds
    total_area = max(1e-6, (ax1 - ax0) * (ay1 - ay0))
    msp = doc.modelspace()
    inserts_by_name: dict[str, list] = {}
    for ins in msp.query("INSERT"):
        name = str(ins.dxf.get("name") or "")
        if not name or name.startswith("*"):
            continue
        inserts_by_name.setdefault(name, []).append(ins)

    # Check repeated blocks OR title-block-named blocks
    cands: list[tuple[float, float, float, float, str]] = []
    for name, items in inserts_by_name.items():
        if len(items) < 2 and not _TITLE_BLOCK_HINT_RE.search(name):
            continue
        blk = doc.blocks.get(name)
        if blk is None:
            continue
        bxs: list[float] = []
        bys: list[float] = []
        for e in blk:
            et = e.dxftype()
            try:
                if et == "LINE":
                    bxs.extend([e.dxf.start.x, e.dxf.end.x])
                    bys.extend([e.dxf.start.y, e.dxf.end.y])
                elif et in ("LWPOLYLINE", "POLYLINE"):
                    for pt in e.get_points("xy"):
                        bxs.append(pt[0])
                        bys.append(pt[1])
            except Exception:  # noqa: BLE001
                continue
        if not bxs:
            continue
        bx0, bx1 = min(bxs), max(bxs)
        by0, by1 = min(bys), max(bys)
        for ins in items:
            try:
                ip = ins.dxf.insert
                xs = float(ins.dxf.get("xscale", 1.0) or 1.0)
                ys = float(ins.dxf.get("yscale", 1.0) or 1.0)
                rot = math.radians(float(ins.dxf.get("rotation", 0.0) or 0.0))
                if abs(rot) > 0.05:
                    continue
                px0, px1 = sorted((ip.x + bx0 * xs, ip.x + bx1 * xs))
                py0, py1 = sorted((ip.y + by0 * ys, ip.y + by1 * ys))
                if _rect_valid(px0, py0, px1, py1, total_area):
                    cands.append((px0, py0, px1, py1, "block_frame"))
            except Exception:  # noqa: BLE001
                continue
    return cands


def _extract_island_candidates(lines: list, texts: list[dict], bounds: tuple[float, float, float, float]) -> list[tuple[float, float, float, float, str]]:
    """Fallback when drawings are arranged side-by-side without outer border rectangles."""
    ax0, ay0, ax1, ay1 = bounds
    aw, ah = ax1 - ax0, ay1 - ay0
    if aw <= 0 or ah <= 0:
        return []
    aspect = max(aw, ah) / max(1e-9, min(aw, ah))
    if aspect < 2.2:
        return []

    spans: list[tuple[float, float, float, float]] = []
    for _lw, pts, _l in lines:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        if xs and ys:
            spans.append((min(xs), min(ys), max(xs), max(ys)))
    for t in texts:
        cs = text_corners(t)
        spans.append((min(c[0] for c in cs), min(c[1] for c in cs), max(c[0] for c in cs), max(c[1] for c in cs)))
    if len(spans) < 10:
        return []

    horizontal_strip = aw >= ah
    intervals = sorted((s[0], s[2]) if horizontal_strip else (s[1], s[3]) for s in spans)
    gap_thresh = 0.03 * (aw if horizontal_strip else ah)
    groups: list[tuple[float, float]] = []
    cur_s, cur_e = intervals[0]
    for s, e in intervals[1:]:
        if s - cur_e > gap_thresh:
            groups.append((cur_s, cur_e))
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    groups.append((cur_s, cur_e))
    if len(groups) < 2:
        return []

    out: list[tuple[float, float, float, float, str]] = []
    for g0, g1 in groups:
        sub = [
            s for s in spans
            if ((s[0] >= g0 - 1e-6 and s[2] <= g1 + 1e-6) if horizontal_strip else (s[1] >= g0 - 1e-6 and s[3] <= g1 + 1e-6))
        ]
        if len(sub) < 5:
            continue
        bx0 = min(s[0] for s in sub)
        by0 = min(s[1] for s in sub)
        bx1 = max(s[2] for s in sub)
        by1 = max(s[3] for s in sub)
        pad_x = 0.02 * max(1.0, bx1 - bx0)
        pad_y = 0.02 * max(1.0, by1 - by0)
        out.append((bx0 - pad_x, by0 - pad_y, bx1 + pad_x, by1 + pad_y, "spatial_island"))
    return out if len(out) >= 2 else []


def _extract_title_from_frame(doc, bbox: tuple[float, float, float, float], texts: list[dict], index: int) -> tuple[str, str, str]:
    x0, y0, x1, y1 = bbox
    sheet_no = ""
    sheet_title = ""
    # Check INSERT ATTRIBs inside frame first
    try:
        for ins in doc.modelspace().query("INSERT"):
            if not getattr(ins, "attribs", None):
                continue
            ip = ins.dxf.insert
            if x0 - 1e-3 <= ip.x <= x1 + 1e-3 and y0 - 1e-3 <= ip.y <= y1 + 1e-3:
                for att in ins.attribs:
                    tag = str(att.dxf.get("tag") or "").strip().upper()
                    val = str(att.dxf.get("text") or "").strip()
                    if not val:
                        continue
                    if tag in _SHEET_NO_ATTR_KEYS and not sheet_no:
                        sheet_no = val
                    elif tag in _TITLE_ATTR_KEYS and not sheet_title:
                        sheet_title = val
    except Exception:  # noqa: BLE001
        pass

    name = sheet_no or f"Sheet-{index + 1}"
    return name, sheet_no, sheet_title


def detect_model_frames(doc, rec, texts: list[dict]) -> list[dict[str, Any]]:
    """Detect >= 2 sheet frames inside Model Space and return them sorted in reading order, else []."""
    bounds = content_bounds(rec.lines, rec.fills, texts)
    if bounds is None:
        return []
    rect_cands = _extract_rect_candidates(rec.lines, bounds)
    blk_cands = _extract_block_frame_candidates(doc, bounds)
    frames = _dedup_outer_frames(rect_cands + blk_cands)

    # Precompute line bboxes once before checking every frame (avoids O(frames * vertices) scan).
    line_bboxes: list[tuple[float, float, float, float, list[tuple[float, float]]]] = []
    for _lw, pts, _l in rec.lines:
        if pts:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            line_bboxes.append((min(xs), min(ys), max(xs), max(ys), pts))

    # Filter out frames that hold almost no drawing/text entities
    non_empty: list[tuple[float, float, float, float, str]] = []
    for fx0, fy0, fx1, fy1, src in frames:
        pad = 0.01 * max(fx1 - fx0, fy1 - fy0)
        xlo, ylo, xhi, yhi = fx0 - pad, fy0 - pad, fx1 + pad, fy1 + pad
        n_inside = 0
        for bx0, by0, bx1, by1, pts in line_bboxes:
            if bx1 < xlo or bx0 > xhi or by1 < ylo or by0 > yhi:
                continue
            if (xlo <= bx0 and bx1 <= xhi and ylo <= by0 and by1 <= yhi) or any(
                xlo <= px <= xhi and ylo <= py <= yhi for px, py in pts
            ):
                n_inside += 1
                if n_inside >= 6:
                    break
        if n_inside < 6:
            for t in texts:
                ex, ey = t["m"][4], t["m"][5]
                if xlo <= ex <= xhi and ylo <= ey <= yhi:
                    n_inside += 1
                    if n_inside >= 6:
                        break
        if n_inside >= 5:
            non_empty.append((fx0, fy0, fx1, fy1, src))

    if len(non_empty) < 2:
        island = _extract_island_candidates(rec.lines, texts, bounds)
        if len(island) >= 2:
            non_empty = island
        else:
            return []

    # Sort top-to-bottom (CAD Y descending) by row band, then left-to-right (X ascending)
    med_h = median([fy1 - fy0 for _x0, fy0, _x1, fy1, _s in non_empty])
    row_tol = max(1e-3, 0.45 * med_h)
    sorted_by_top = sorted(non_empty, key=lambda b: -b[3])
    rows: list[list[tuple[float, float, float, float, str]]] = []
    for box in sorted_by_top:
        cy = (box[1] + box[3]) / 2.0
        for row in rows:
            rcy = median([(b[1] + b[3]) / 2.0 for b in row])
            if abs(cy - rcy) <= row_tol:
                row.append(box)
                break
        else:
            rows.append([box])

    ordered: list[tuple[float, float, float, float, str]] = []
    for row in rows:
        ordered.extend(sorted(row, key=lambda b: b[0]))

    out: list[dict[str, Any]] = []
    for idx, (fx0, fy0, fx1, fy1, src) in enumerate(ordered):
        name, sheet_no, sheet_title = _extract_title_from_frame(doc, (fx0, fy0, fx1, fy1), texts, idx)
        out.append({
            "frame_index": idx,
            "bbox": [fx0, fy0, fx1, fy1],
            "name": name,
            "sheet_no": sheet_no,
            "sheet_title": sheet_title,
            "source": src,
        })
    return out


def crop_sheet_geometry(
    rec_lines: list,
    rec_fills: list,
    texts: list[dict],
    bbox: tuple[float, float, float, float],
) -> tuple[list, list, list[dict]]:
    """Filter lines, fills, and text entities intersecting a frame bbox."""
    fx0, fy0, fx1, fy1 = bbox
    pad = 0.01 * max(fx1 - fx0, fy1 - fy0, 1e-6)
    xlo, ylo, xhi, yhi = fx0 - pad, fy0 - pad, fx1 + pad, fy1 + pad

    c_lines = [
        item for item in rec_lines
        if any(xlo <= x <= xhi and ylo <= y <= yhi for x, y in item[1])
    ]
    c_fills = [
        item for item in rec_fills
        if any(xlo <= x <= xhi and ylo <= y <= yhi for pts in item[0] for x, y in pts)
    ]
    c_texts = [
        t for t in texts
        if any(xlo <= cx <= xhi and ylo <= cy <= yhi for cx, cy in text_corners(t))
    ]
    return c_lines, c_fills, c_texts


def partition_geometry_by_frames(
    rec_lines: list,
    rec_fills: list,
    texts: list[dict],
    frames: list[dict[str, Any]],
) -> list[tuple[list, list, list[dict]]]:
    """Partition geometry across all Model-Space sheet frames in O(entities + frames) instead of O(entities * frames)."""
    n_frames = len(frames)
    if n_frames == 0:
        return []
    frame_boxes: list[tuple[float, float, float, float, int]] = []
    for idx, fr in enumerate(frames):
        fx0, fy0, fx1, fy1 = fr["bbox"]
        pad = 0.01 * max(fx1 - fx0, fy1 - fy0, 1e-6)
        frame_boxes.append((fx0 - pad, fy0 - pad, fx1 + pad, fy1 + pad, idx))
    # Sort frames by xlo so inner loops can stop as soon as xlo > ex1
    sorted_frames = sorted(frame_boxes, key=lambda b: b[0])
    buckets: list[tuple[list, list, list[dict]]] = [([], [], []) for _ in range(n_frames)]

    for item in rec_lines:
        pts = item[1]
        if not pts:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        ex0, ex1 = min(xs), max(xs)
        ey0, ey1 = min(ys), max(ys)
        for xlo, ylo, xhi, yhi, idx in sorted_frames:
            if xlo > ex1:
                break
            if xhi < ex0 or yhi < ey0 or ylo > ey1:
                continue
            if (xlo <= ex0 and ex1 <= xhi and ylo <= ey0 and ey1 <= yhi) or any(
                xlo <= x <= xhi and ylo <= y <= yhi for x, y in pts
            ):
                buckets[idx][0].append(item)

    for item in rec_fills:
        rings = item[0]
        if not rings:
            continue
        xs = [x for pts in rings for x, _y in pts]
        ys = [y for pts in rings for _x, y in pts]
        if not xs:
            continue
        ex0, ex1 = min(xs), max(xs)
        ey0, ey1 = min(ys), max(ys)
        for xlo, ylo, xhi, yhi, idx in sorted_frames:
            if xlo > ex1:
                break
            if xhi < ex0 or yhi < ey0 or ylo > ey1:
                continue
            if (xlo <= ex0 and ex1 <= xhi and ylo <= ey0 and ey1 <= yhi) or any(
                xlo <= x <= xhi and ylo <= y <= yhi for pts in rings for x, y in pts
            ):
                buckets[idx][1].append(item)

    for t in texts:
        cs = text_corners(t)
        xs = [c[0] for c in cs]
        ys = [c[1] for c in cs]
        ex0, ex1 = min(xs), max(xs)
        ey0, ey1 = min(ys), max(ys)
        for xlo, ylo, xhi, yhi, idx in sorted_frames:
            if xlo > ex1:
                break
            if xhi < ex0 or yhi < ey0 or ylo > ey1:
                continue
            if (xlo <= ex0 and ex1 <= xhi and ylo <= ey0 and ey1 <= yhi) or any(
                xlo <= cx <= xhi and ylo <= cy <= yhi for cx, cy in cs
            ):
                buckets[idx][2].append(t)

    return buckets


def _parse_dim_numeric(raw_text: str) -> tuple[float | None, str]:
    """Parse CAD DIMENSION override or display text -> (value_in_assumed_meters_or_unit, kind)."""
    s = str(raw_text or "").strip()
    if not s or "<>" in s:
        return None, ""
    # Remove AutoCAD formatting codes like \A1; \P {\H0.8x;...}
    clean = re.sub(r"\{\\[^;]*;|\\[A-Za-z][^;]*;|[{}]", "", s)
    clean = re.sub(r"\\S[^;]*;", "", clean).strip()
    # Imperial feet-inches
    m_imp = re.search(r"(\d+(?:\.\d+)?)\s*['’]\s*-?\s*(\d+(?:\.\d+)?)\s*[\"”]?", clean)
    if m_imp:
        ft = float(m_imp.group(1)) + float(m_imp.group(2)) / 12.0
        return ft * 0.3048, "m"
    m_num = re.search(r"(?<![A-Za-z0-9.])(\d{1,6}(?:[.,]\d{1,3})?)(?![A-Za-z0-9.])", clean)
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


def _snap_metric_scale_label(ratio: float, *, allow_arbitrary: bool = True) -> str | None:
    if not math.isfinite(ratio) or ratio <= 0:
        return None
    best_std = None
    best_err = 0.0251
    for std in _STANDARD_RATIOS:
        err = abs(ratio - std) / std
        if err <= 0.025 and err < best_err:
            best_err = err
            best_std = f"1:{std}"
    if best_std:
        return best_std
    if allow_arbitrary and 1.0 <= ratio <= 5000.0:
        rounded = int(round(ratio))
        if abs(ratio - rounded) / max(1.0, rounded) <= 0.015:
            return f"1:{rounded}"
    return None


def _collect_cad_dimensions(doc, layout_name: str, bbox: tuple[float, float, float, float], ox: float, oy: float, mx: float, my: float) -> list[dict[str, Any]]:
    dims_out: list[dict[str, Any]] = []
    w = max(1e-9, mx - ox)
    h = max(1e-9, my - oy)
    x0, y0, x1, y1 = bbox
    pad = 0.02 * max(w, h)
    try:
        space = doc.modelspace() if layout_name == "Model" else doc.layouts.get(layout_name)
        entities = list(space.query("DIMENSION")) if space is not None else []
        if layout_name != "Model" and not entities:
            entities = list(doc.modelspace().query("DIMENSION"))
    except Exception:  # noqa: BLE001
        return []

    for dim in entities:
        try:
            actual = float(dim.dxf.get("actual_measurement") or 0.0)
            if actual <= 0:
                continue
            pt = dim.dxf.get("text_midpoint") or dim.dxf.get("defpoint")
            if pt is not None and layout_name == "Model":
                if not (x0 - pad <= pt.x <= x1 + pad and y0 - pad <= pt.y <= y1 + pad):
                    continue
            text = str(dim.dxf.get("text") or "")
            pos_norm = (
                [round((pt.x - ox) / w, 4), round(1.0 - (pt.y - oy) / h, 4)]
                if pt is not None and layout_name == "Model"
                else None
            )
            dims_out.append({
                "actual": round(actual, 4),
                "text": text,
                **({"pos_norm": pos_norm} if pos_norm else {}),
            })
        except Exception:  # noqa: BLE001
            continue
    return dims_out[:80]


def compute_sheet_cad_meta(
    doc,
    layout,
    bbox: tuple[float, float, float, float],
    pdf_k: float,
    pdf_w_pt: float,
    pdf_h_pt: float,
    texts: list[dict],
    used_layers: list[str],
    *,
    frame_index: int = 0,
    frame_name: str = "",
    sheet_no: str = "",
    sheet_title: str = "",
    split_mode: str = "paper_space",
) -> dict[str, Any]:
    """Compute exact CAD scale + lossless text/dimension/block hints for one PDF output page."""
    insunits_code = int(doc.header.get("$INSUNITS", 0) or 0)
    insunits_name, meters_per_unit = INSUNITS_MAP.get(insunits_code, ("unitless", None))

    ox, oy, mx, my = bbox
    span_w = max(1e-9, mx - ox)
    span_h = max(1e-9, my - oy)

    # Check primary Paper Space model viewport zoom when on a Paper Space layout
    viewport_ratio = None
    plot_paper_units = 0
    if layout.name != "Model":
        try:
            plot_paper_units = int(layout.dxf_layout.dxf.get("plot_paper_units", 0) or 0)
            vps = [vp for vp in layout.query("VIEWPORT") if vp.dxf.get("status", 1) > 1 and float(vp.dxf.get("height") or 0) > 0]
            if not vps:
                vps = [vp for vp in layout.query("VIEWPORT") if vp.dxf.get("status", 1) > 0 and float(vp.dxf.get("height") or 0) > 0]
                if len(vps) > 1:
                    vps = vps[1:]
                else:
                    vps = []
            if vps:
                # Largest viewport by paper area is typically the main plan viewport
                main_vp = max(vps, key=lambda v: float(v.dxf.get("width") or 0) * float(v.dxf.get("height") or 0))
                vh = float(main_vp.dxf.get("view_height") or 0)
                ph = float(main_vp.dxf.get("height") or 0)
                if vh > 0 and ph > 0:
                    viewport_ratio = vh / ph
        except Exception:  # noqa: BLE001
            viewport_ratio = None

    dims = _collect_cad_dimensions(doc, layout.name, bbox, ox, oy, mx, my)

    # If $INSUNITS is unset (0), try inferring mm vs m from DIMENSION strings + frame span
    inferred_unit = insunits_name
    if meters_per_unit is None:
        raw_vals = []
        for dm in dims:
            val, kind = _parse_dim_numeric(dm.get("text", ""))
            if val and kind == "m":
                meters_per_unit = val / max(1e-9, dm["actual"])
                inferred_unit = "dim_m"
                break
            if dm["actual"] > 0:
                raw_vals.append(dm["actual"])
        if meters_per_unit is None and raw_vals:
            med_actual = median(raw_vals)
            # In architectural/structural CAD: typical room/grid dim >= 500 -> mm; 1..50 -> m
            if med_actual >= 400.0:
                meters_per_unit = 0.001
                inferred_unit = "inferred_mm"
            elif 0.5 <= med_actual <= 80.0:
                meters_per_unit = 1.0
                inferred_unit = "inferred_m"
        if meters_per_unit is None and split_mode == "model_frames":
            # Model-Space scaled ISO border frame heuristic (e.g., 841mm * 100 = 84100 units)
            long_cad = max(span_w, span_h)
            if long_cad >= 12000.0:
                meters_per_unit = 0.001
                inferred_unit = "frame_mm"

    # Compute exact CAD scale (units_per_px in OpenTakeoff feet-per-canvas-pixel at PX_PER_PT = 2.0)
    units_per_px: float | None = None
    cad_scale_ratio: float | None = None
    cad_scale_label: str | None = None
    confidence = "low"

    if meters_per_unit is not None and pdf_k > 0:
        if layout.name != "Model" and viewport_ratio:
            meters_per_pdf_pt = (viewport_ratio * meters_per_unit) / pdf_k
            units_per_px = (meters_per_pdf_pt * FEET_PER_METER) / PX_PER_PT
            paper_m_per_unit = (0.001 if plot_paper_units == 1 else 0.0254)
            cad_scale_ratio = (viewport_ratio * meters_per_unit) / paper_m_per_unit
            cad_scale_label = _snap_metric_scale_label(cad_scale_ratio)
            confidence = "high" if insunits_code != 0 else "medium"
        elif layout.name == "Model":
            meters_per_pdf_pt = meters_per_unit / pdf_k
            units_per_px = (meters_per_pdf_pt * FEET_PER_METER) / PX_PER_PT
            # Estimate nominal ratio if frame matches an ISO sheet width * R (e.g. A1=841mm, A3=420mm)
            long_mm = max(span_w, span_h) * meters_per_unit * 1000.0
            best_iso: tuple[float, int, float, str] | None = None
            for pref_idx, iso_w in enumerate((841.0, 420.0, 594.0, 1189.0, 297.0)):
                est_r = long_mm / iso_w
                snap = _snap_metric_scale_label(est_r, allow_arbitrary=False)
                if snap:
                    std_val = float(snap.split(":", 1)[1])
                    err = abs(est_r - std_val) / std_val
                    cand = (round(err, 5), pref_idx, est_r, snap)
                    if best_iso is None or cand < best_iso:
                        best_iso = cand
            if best_iso is not None:
                cad_scale_ratio = best_iso[2]
                cad_scale_label = best_iso[3]
            if insunits_code != 0 and (len(dims) >= 1 or cad_scale_label or split_mode == "model_frames"):
                confidence = "high"
            elif insunits_code != 0 or len(dims) >= 3:
                confidence = "medium"

    # Collect block & title-block attribute hints inside bbox
    title_block_attribs: dict[str, str] = {}
    block_counts: dict[str, int] = {}
    try:
        space = doc.modelspace() if layout.name == "Model" else layout
        pad = 0.02 * max(span_w, span_h)
        for ins in space.query("INSERT"):
            bname = str(ins.dxf.get("name") or "")
            if not bname or bname.startswith("*"):
                continue
            if layout.name == "Model":
                ip = ins.dxf.insert
                if not (ox - pad <= ip.x <= mx + pad and oy - pad <= ip.y <= my + pad):
                    continue
            block_counts[bname] = block_counts.get(bname, 0) + 1
            for att in getattr(ins, "attribs", ()) or ():
                tag = str(att.dxf.get("tag") or "").strip().upper()
                val = str(att.dxf.get("text") or "").strip()
                if tag and val and len(title_block_attribs) < 25:
                    title_block_attribs[tag] = val
    except Exception:  # noqa: BLE001
        pass

    top_blocks = [
        {"name": n, "count": c}
        for n, c in sorted(block_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:40]
    ]

    # Collect concise normalized key_texts prioritizing rebar, dimensions, schedules, and title block items
    key_texts: list[dict[str, Any]] = []
    seen_txt: set[tuple[str, float, float]] = set()
    for t in texts:
        s = " ".join(str(t.get("text") or "").split())
        if not s or len(s) > 160:
            continue
        nx = round(max(0.0, min(1.0, (t["m"][4] - ox) / span_w)), 3)
        ny = round(max(0.0, min(1.0, 1.0 - (t["m"][5] - oy) / span_h)), 3)
        key = (s, round(nx, 2), round(ny, 2))
        if key in seen_txt:
            continue
        seen_txt.add(key)
        key_texts.append({"text": s, "pos": [nx, ny], "layer": str(t.get("layer") or "0")})
        if len(key_texts) >= 240:
            break

    return {
        "layout": frame_name or layout.name,
        "sheet_no": sheet_no,
        "sheet_title": sheet_title,
        "frame_index": frame_index,
        "split_mode": split_mode,
        "insunits_code": insunits_code,
        "insunits": inferred_unit,
        "meters_per_cad_unit": meters_per_unit,
        "viewport_ratio": round(viewport_ratio, 6) if viewport_ratio else None,
        "pdf_k": pdf_k,
        "pdf_width_pt": round(pdf_w_pt, 2),
        "pdf_height_pt": round(pdf_h_pt, 2),
        "units_per_px": round(units_per_px, 10) if units_per_px else None,
        "cad_scale_ratio": round(cad_scale_ratio, 3) if cad_scale_ratio else None,
        "cad_scale_label": cad_scale_label,
        "confidence": confidence,
        "layers": list(used_layers[:80]),
        "blocks": top_blocks,
        "title_block_attribs": title_block_attribs,
        "dimensions": dims,
        "key_texts": key_texts,
    }
