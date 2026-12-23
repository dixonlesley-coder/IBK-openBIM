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
_SHEET_NO_ATTR_KEYS = (
    "SHEET", "SHEET_NO", "SHEETNO", "DWG_NO", "DWGNO", "DWG_CODE", "DRAWING_CODE",
    "NO_GAMBAR", "NO.GAMBAR", "KODE_GAMBAR", "NOMOR", "DRG_NO",
)
_TITLE_ATTR_KEYS = (
    "TITLE", "SHEET_TITLE", "DRAWING_TITLE", "JUDUL", "JUDUL_GAMBAR", "JUDUL_1",
    "TITLE1", "TITLE_1", "NAMA_GAMBAR", "DESCRIPTION", "NAME",
)
_SCALE_ATTR_KEYS = ("SCALE", "SKALA")

_PAGE_PLACEHOLDER_RE = re.compile(r"^(?:(?i:p\.|pg\.?|page)\s*\d+|p\d+)$")
_MONTH_YEAR_RE = re.compile(
    r"^(?:JAN|FEB|MAR|APR|MAY|MEI|JUN|JUL|AUG|AGU|AGT|SEP|SEPT|OCT|OKT|NOV|DEC|DES|"
    r"JANUARI|FEBRUARI|MARET|APRIL|JUNI|JULI|AGUSTUS|SEPTEMBER|OKTOBER|NOVEMBER|DESEMBER|"
    r"JANUARY|FEBRUARY|MARCH|JUNE|JULY|AUGUST|OCTOBER|DECEMBER)[-.\s/]*(?:19|20)\d{2}$",
    re.I,
)
_CAD_SHEET_NO_RE = re.compile(
    r"^(?:\d{1,4}[-. ])?[A-Z]{1,4}(?:[-. ][A-Z]{1,3})?[-. ]?\d{1,4}(?:-\d{1,3}|\.\d{1,2}){0,2}(?:[A-Z]{1,2}|[a-z])?$"
)
_CAD_LABELED_NO_RE = re.compile(
    r"^(?:SHEET(?:\s+NO\.?|\s+NUMBER|\s*#)?|DWG\.?(?:\s+CODE|\s+NO\.?|\s*#)?|"
    r"DRAWING(?:\s+CODE|\s+NO\.?|\s+NUMBER)?|"
    r"NO\.?\s*GAMBAR|NOMOR\s+GAMBAR|KODE\s+GAMBAR)\s*[:.]?\s*"
    r"((?:\d{1,4}[-. ])?[A-Z]{1,4}(?:[-. ][A-Z]{1,3})?[-. ]?\d{1,4}(?:-\d{1,3}|\.\d{1,2}){0,2}(?:[A-Z]{1,2}|[a-z])?)\s*$",
    re.I,
)
_CAD_INDEX_HEAD_RE = re.compile(
    r"^(?:[A-Z]+\s+)?(?:SHEET\s+INDEX|DRAWING\s+INDEX|INDEX\s+OF\s+(?:DRAWINGS|SHEETS)|"
    r"DRAWING\s+LIST|SHEET\s+LIST|LIST\s+OF\s+(?:DRAWINGS|SHEETS)|"
    r"DAFTAR\s+(?:ISI\s+)?GAMBAR(?:\s+[A-Z0-9&/\-]+){0,4})\s*:?\s*$",
    re.I,
)
_CAD_INDEX_SCALE_TAIL_RE = re.compile(
    r"\s+(?:N\.?\s*T\.?\s*S\.?|TANPA\s+SKALA|AS\s+SHOWN|VARIES|"
    r"(?:SKALA\s*:?\s*)?1\s*:\s*\d+(?:\s*[,/&]\s*1\s*:\s*\d+)*|"
    r"\d+(?:\s*-\s*\d+/\d+|/\d+)?\s*\"\s*=\s*1'\s*-?\s*0?\"?)\s*$",
    re.I,
)
_CAD_NO_HEADER_RE = re.compile(
    r"\b(?:NO\.?\s*GAMBAR|NOMOR\s+GAMBAR|KODE\s+GAMBAR|"
    r"DRAWING\s+(?:CODE|NO\.?|NUMBER)|DWG\.?\s*(?:CODE|NO\.?|NUMBER|#)|"
    r"SHEET\s+(?:NO\.?|NUMBER|#))",
    re.I,
)
_CAD_TITLE_CORE = (
    r"(?:SHEET\s+TITLE|DRAWING\s+TITLE|SHEET\s+NAME|DRAWING\s+NAME|"
    r"JUDUL\s+GAMBAR|NAMA\s+GAMBAR|JUDUL|TITLE)"
)
_CAD_TITLE_LABEL_RE = re.compile(
    rf"^{_CAD_TITLE_CORE}(?:\s*[:/|.\-–—]\s*{_CAD_TITLE_CORE})?\s*[:/|.\-–—]?\s*(.*)$",
    re.I,
)
_CAD_TITLE_ONLY_RE = re.compile(
    rf"^{_CAD_TITLE_CORE}(?:\s*[:/|.\-–—]\s*{_CAD_TITLE_CORE})?\s*[:/|.\-–—]*$",
    re.I,
)
_CAD_TB_SKIP_RE = re.compile(
    r"^(?:SCALE\b|SKALA\b|DATE\b|TANGGAL\b|TGL\b|DRAWN\b|CHECKED\b|APPROVED\b|APPROVAL\s+BY\b|"
    r"DIGAMBAR\b|DIPERIKSA\b|DISETUJUI\b|MENYETUJUI\b|"
    r"PROJECT\s*(?:NO|NUMBER|#)\b|PROJECT(?:\s*[:/|]|$)|PROYEK(?:\s*[:/|]|$)|JOB\s*(?:NO|#)\b|"
    r"ISSUE[D]?\b|REV(?:ISION|ISI)?S?\b|ARCHITECT\b|ARSITEK\b|OWNER\b|PEMILIK\b|CLIENT\b|"
    r"ENGINEER\b|CONSULTANT\b|KONSULTAN\b|PERENCANA\b|KONTRAKTOR\b|"
    r"STATUS\s+GAMBAR\b|DRAWING\s+(?:STATUS|BY|CHECK|CODE|NO\.?|NUMBER|TITLE|NAME)\b|"
    r"NO\.?\s*(?:GAMBAR|PROYEK|HAL|LEMBAR)\b|NOMOR\s+GAMBAR\b|KODE\s+GAMBAR\b|"
    r"TANPA\s+SKALA\b|N\.?T\.?S\.?\b|LIST\s+OF\s+PROPERTIES\b|"
    r"SHEET\b|DWG\b|OF\s+\d+\b|NORTH\b|KEY\s*PLAN\b|SEAL\b|COPYRIGHT\b)",
    re.I,
)
_CAD_TITLE_HINT_RE = re.compile(
    r"\b(?:PLAN|PLANS|RCP|SCHEDULE|SCHEDULES|ELEVATION|ELEVATIONS|SECTION|SECTIONS|"
    r"DETAIL|DETAILS|NOTES|COVER\s+SHEET|TITLE\s*SHEET|LEGEND|DIAGRAM|INDEX|RISER|"
    r"DENAH|POTONGAN|TAMPAK|RENCANA|LAYOUT|"
    r"DAFTAR\s+(?:ISI\s+)?GAMBAR|DAFTAR\s+(?:KOLOM|BALOK|PONDASI|PINTU|JENDELA|MATERIAL|TULANGAN|PLAT|PELAT)|"
    r"JADWAL|LEGENDA|SKEMA|PENULANGAN|CATATAN\s+UMUM|ISOMETRI(?:K)?|PERSPEKTIF)\b",
    re.I,
)


def _is_paper_canvas_viewport(vp, named_handle: str | None = None) -> bool:
    """True when ``vp`` is the layout's own Paper-Space canvas viewport (not a Model-Space view)."""
    try:
        if named_handle and vp.dxf.handle == named_handle:
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        if int(vp.dxf.get("id", 0) or 0) == 1:
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        c = vp.dxf.get("center")
        v = vp.dxf.get("view_center_point")
        h = float(vp.dxf.get("height") or 0.0)
        vh = float(vp.dxf.get("view_height") or 0.0)
        if c is not None and v is not None and h > 0.0 and vh > 0.0:
            tol = 1e-6 * max(1.0, abs(h))
            if abs(float(c.x) - float(v.x)) < tol and abs(float(c.y) - float(v.y)) < tol and abs(h - vh) < tol:
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def is_real_paper_layout(layout) -> bool:
    """True when a Paper-Space layout holds actual plotted content (not an empty default stub)."""
    if layout is None or getattr(layout, "name", "") == "Model":
        return False
    if len(layout) <= 1:
        return False
    named = None
    try:
        dxf_lay = getattr(layout, "dxf_layout", None)
        if dxf_lay is not None:
            named = dxf_lay.dxf.get("viewport_handle")
    except Exception:  # noqa: BLE001
        named = None
    active_vps = [vp for vp in layout.query("VIEWPORT") if vp.dxf.get("status", 1) > 0]
    model_vps = [vp for vp in active_vps if not _is_paper_canvas_viewport(vp, named)]
    if len(model_vps) >= 2:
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


def _rect_valid(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    total_area: float,
    *,
    min_area_ratio: float = 0.015,
) -> bool:
    w, h = x1 - x0, y1 - y0
    if w <= 1e-6 or h <= 1e-6:
        return False
    area = w * h
    if total_area > 0 and area < min_area_ratio * total_area:
        return False
    aspect = max(w, h) / max(1e-9, min(w, h))
    return 1.10 <= aspect <= 2.35


def _filter_small_consistent_frames(
    cands: list[tuple[float, float, float, float, str]],
    total_area: float,
) -> list[tuple[float, float, float, float, str]]:
    """Keep standard-area frames (>= 1.5% of total_area) plus smaller frames that belong to a
    consistent-size repeated sheet family (>= 2 frames within 3% W/H tolerance) or explicit
    title-block-named frames (>= 0.05% of total_area)."""
    if not cands:
        return []
    kept: list[tuple[float, float, float, float, str]] = []
    small: list[tuple[float, float, float, float, str]] = []
    for cand in cands:
        x0, y0, x1, y1, src = cand
        area = (x1 - x0) * (y1 - y0)
        if total_area <= 0 or area >= 0.015 * total_area:
            kept.append(cand)
        else:
            small.append(cand)
    if not small:
        return kept

    # Group small candidates by consistent (w, h) within 3% relative tolerance
    # (comparing distinct positions so inner/duplicate borders at the same spot don't self-confirm).
    for idx, cand in enumerate(small):
        x0, y0, x1, y1, src = cand
        w, h = x1 - x0, y1 - y0
        cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
        area = w * h
        is_tb = src.endswith(":tb")
        if is_tb and total_area > 0 and area >= 0.0005 * total_area:
            kept.append(cand)
            continue
        peers = 0
        for jdx, other in enumerate(small):
            if idx == jdx:
                continue
            ox0, oy0, ox1, oy1, _osrc = other
            ow, oh = ox1 - ox0, oy1 - oy0
            if abs(w - ow) <= 0.03 * max(w, ow) and abs(h - oh) <= 0.03 * max(h, oh):
                ocx, ocy = (ox0 + ox1) * 0.5, (oy0 + oy1) * 0.5
                if abs(cx - ocx) > 0.25 * max(w, ow) or abs(cy - ocy) > 0.25 * max(h, oh):
                    peers += 1
                    break
        if peers >= 1:
            kept.append(cand)
    return kept


def _dedup_outer_frames(cands: list[tuple[float, float, float, float, str]]) -> list[tuple[float, float, float, float, str]]:
    """Collapse inner double-borders onto their enclosing outer frame and drop sub-boxes strictly inside a frame.

    Also drops multi-sheet container rectangles (non-title-block outer boxes that enclose >= 2
    disjoint title-block/KOP frames) so a grouping boundary drawn around a grid of sheets does not
    swallow all the individual sheets inside it.
    """
    if not cands:
        return []
    # Largest area first
    ordered = sorted(cands, key=lambda b: -((b[2] - b[0]) * (b[3] - b[1])))

    # Drop multi-sheet container boxes that enclose >= 2 disjoint :tb frames covering a meaningful share.
    tb_cands = [c for c in ordered if c[4].endswith(":tb")]
    if len(tb_cands) >= 2:
        filtered: list[tuple[float, float, float, float, str]] = []
        for cand in ordered:
            kx0, ky0, kx1, ky1, ksrc = cand
            kw, kh = kx1 - kx0, ky1 - ky0
            karea = kw * kh
            k_is_tb = ksrc.endswith(":tb")
            tol_x = 0.04 * kw
            tol_y = 0.04 * kh
            enclosed_tb: list[tuple[float, float, float, float]] = []
            for tx0, ty0, tx1, ty1, _tsrc in tb_cands:
                tarea = (tx1 - tx0) * (ty1 - ty0)
                if tarea >= 0.65 * karea:
                    continue
                if k_is_tb and tarea < 0.02 * karea:
                    continue
                if tx0 >= kx0 - tol_x and tx1 <= kx1 + tol_x and ty0 >= ky0 - tol_y and ty1 <= ky1 + tol_y:
                    # Keep only disjoint enclosed :tb frames (collapse double-borders of the same inner sheet)
                    is_dup = False
                    for ex0, ey0, ex1, ey1 in enclosed_tb:
                        ix0, iy0 = max(tx0, ex0), max(ty0, ey0)
                        ix1, iy1 = min(tx1, ex1), min(ty1, ey1)
                        if ix1 > ix0 and iy1 > iy0 and ((ix1 - ix0) * (iy1 - iy0)) / max(1e-9, tarea) > 0.35:
                            is_dup = True
                            break
                    if not is_dup:
                        enclosed_tb.append((tx0, ty0, tx1, ty1))
            if len(enclosed_tb) >= 2:
                covered = sum((ex1 - ex0) * (ey1 - ey0) for ex0, ey0, ex1, ey1 in enclosed_tb)
                min_cover = 0.20 if k_is_tb else 0.08
                if covered >= min_cover * karea:
                    continue
            filtered.append(cand)
        ordered = filtered

    kept: list[tuple[float, float, float, float, str]] = []
    for x0, y0, x1, y1, src in ordered:
        w, h = x1 - x0, y1 - y0
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        area = w * h
        is_tb = src.endswith(":tb")
        skip = False
        replace_idx: int | None = None
        for ki, (kx0, ky0, kx1, ky1, ksrc) in enumerate(kept):
            kw, kh = kx1 - kx0, ky1 - ky0
            karea = kw * kh
            k_is_tb = ksrc.endswith(":tb")
            # Strictly inside an already-kept larger outer frame
            tol_x = 0.04 * kw
            tol_y = 0.04 * kh
            if x0 >= kx0 - tol_x and x1 <= kx1 + tol_x and y0 >= ky0 - tol_y and y1 <= ky1 + tol_y:
                if is_tb and not k_is_tb and karea < 1.8 * area:
                    replace_idx = ki
                skip = True
                break
            # Substantial overlap (>= 35% of this smaller box) -> likely same sheet border
            ix0, iy0 = max(x0, kx0), max(y0, ky0)
            ix1, iy1 = min(x1, kx1), min(y1, ky1)
            if ix1 > ix0 and iy1 > iy0 and ((ix1 - ix0) * (iy1 - iy0)) / max(1e-9, area) > 0.35:
                if is_tb and not k_is_tb and karea < 1.8 * area:
                    replace_idx = ki
                skip = True
                break
            if abs(cx - (kx0 + kx1) / 2.0) < 0.1 * max(w, kw) and abs(cy - (ky0 + ky1) / 2.0) < 0.1 * max(h, kh) and area < 1.1 * karea:
                if is_tb and not k_is_tb and karea < 1.8 * area:
                    replace_idx = ki
                skip = True
                break
        if replace_idx is not None:
            kept[replace_idx] = (x0, y0, x1, y1, src)
        elif not skip:
            kept.append((x0, y0, x1, y1, src))
    return [(x0, y0, x1, y1, src[:-3] if src.endswith(":tb") else src) for x0, y0, x1, y1, src in kept]


def _extract_rect_candidates(lines: list, bounds: tuple[float, float, float, float]) -> list[tuple[float, float, float, float, str]]:
    ax0, ay0, ax1, ay1 = bounds
    aw, ah = max(1e-6, ax1 - ax0), max(1e-6, ay1 - ay0)
    total_area = aw * ah
    cands: list[tuple[float, float, float, float, str]] = []

    h_segs: list[tuple[float, float, float, bool]] = []  # (y, x0, x1, is_tb)
    v_segs: list[tuple[float, float, float, bool]] = []  # (x, y0, y1, is_tb)

    for _lw, pts, layer in lines:
        is_tb_layer = bool(_TITLE_BLOCK_HINT_RE.search(str(layer or "")))
        min_ratio = 0.0001 if is_tb_layer else 0.0005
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
                        if _rect_valid(x0, y0, x1, y1, total_area, min_area_ratio=min_ratio):
                            cands.append((x0, y0, x1, y1, "polyline_rect:tb" if is_tb_layer else "polyline_rect"))
        # Record significant horizontal & vertical segments for 4-LINE borders
        for i in range(len(pts) - 1):
            p0, p1 = pts[i], pts[i + 1]
            dx, dy = abs(p1[0] - p0[0]), abs(p1[1] - p0[1])
            if dx >= 0.015 * aw and dy <= max(1e-4, 0.004 * dx):
                h_segs.append(((p0[1] + p1[1]) / 2.0, min(p0[0], p1[0]), max(p0[0], p1[0]), is_tb_layer))
            elif dy >= 0.015 * ah and dx <= max(1e-4, 0.004 * dy):
                v_segs.append(((p0[0] + p1[0]) / 2.0, min(p0[1], p1[1]), max(p0[1], p1[1]), is_tb_layer))

    # Reconstruct axis-aligned boxes from matching 4-LINE segments
    if len(h_segs) > 600:
        h_segs = sorted(h_segs, key=lambda s: -(s[2] - s[1]))[:600]
    if len(v_segs) > 600:
        v_segs = sorted(v_segs, key=lambda s: -(s[2] - s[1]))[:600]
    if len(h_segs) >= 2 and len(v_segs) >= 2:
        for i in range(len(h_segs)):
            y_a, x0_a, x1_a, tb_a = h_segs[i]
            w_a = x1_a - x0_a
            tol = 0.015 * w_a
            for j in range(i + 1, len(h_segs)):
                y_b, x0_b, x1_b, tb_b = h_segs[j]
                if abs(x0_a - x0_b) > tol or abs(x1_a - x1_b) > tol:
                    continue
                y0, y1 = min(y_a, y_b), max(y_a, y_b)
                h_box = y1 - y0
                is_tb = tb_a and tb_b
                if not _rect_valid(
                    min(x0_a, x0_b), y0, max(x1_a, x1_b), y1, total_area,
                    min_area_ratio=0.0001 if is_tb else 0.0005,
                ):
                    continue
                tol_v = 0.015 * max(w_a, h_box)
                has_left = any(abs(vx - x0_a) <= tol_v and vy0 <= y0 + tol_v and vy1 >= y1 - tol_v for vx, vy0, vy1, _tb in v_segs)
                if not has_left:
                    continue
                has_right = any(abs(vx - x1_a) <= tol_v and vy0 <= y0 + tol_v and vy1 >= y1 - tol_v for vx, vy0, vy1, _tb in v_segs)
                if has_right:
                    cands.append((min(x0_a, x0_b), y0, max(x1_a, x1_b), y1, "four_lines:tb" if is_tb else "four_lines"))

    return _filter_small_consistent_frames(cands, total_area)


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
        is_tb_name = bool(_TITLE_BLOCK_HINT_RE.search(name))
        if len(items) < 2 and not is_tb_name:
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
        min_ratio = 0.0001 if is_tb_name else 0.0005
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
                if _rect_valid(px0, py0, px1, py1, total_area, min_area_ratio=min_ratio):
                    cands.append((px0, py0, px1, py1, "block_frame:tb" if is_tb_name else "block_frame"))
            except Exception:  # noqa: BLE001
                continue
    return _filter_small_consistent_frames(cands, total_area)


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


def extract_title_from_cad_texts(
    texts: list[dict],
    bbox: tuple[float, float, float, float],
) -> tuple[str, str]:
    """Extract (sheet_no, sheet_title) from CAD text entities inside ``bbox``."""
    ox, oy, mx, my = bbox
    span_w = max(1e-6, mx - ox)
    span_h = max(1e-6, my - oy)
    pad = 0.02 * max(span_w, span_h)

    try:
        from project_record import inventory, sheets as sheetmeta
    except Exception:  # noqa: BLE001
        inventory = None
        sheetmeta = None

    def _valid_no(tok: str) -> str:
        s = str(tok or "").strip(" :;-–—")
        if (
            not s
            or _PAGE_PLACEHOLDER_RE.match(s)
            or _MONTH_YEAR_RE.match(s)
            or not _CAD_SHEET_NO_RE.match(s)
            or not any(c.isdigit() for c in s)
            or not any(c.isalpha() for c in s)
            or re.fullmatch(r"[A-Z]{1,2}\d+[msx]", s)
        ):
            return ""
        if sheetmeta is not None:
            parsed = sheetmeta.parse_number(s)
            if not parsed:
                return ""
            m_lead = re.match(r"^(?:\d{1,4}[-. ])?([A-Za-z]{1,4})", s)
            if m_lead and len(m_lead.group(1)) == 4 and m_lead.group(1).upper() not in sheetmeta.FOUR_LETTER:
                return ""
        return s.upper()

    def _valid_title(cand: str, sheet_no: str) -> str:
        t = re.sub(r"\s+", " ", str(cand or "")).strip(" :;-–—/|")
        if not t or len(t) < 3 or len(t) > 110:
            return ""
        if t.lower() in ("null", "none", "n/a", "untitled"):
            return ""
        if _PAGE_PLACEHOLDER_RE.match(t):
            return ""
        if sheet_no and re.sub(r"[\s\-_]", "", t.upper()) == re.sub(r"[\s\-_]", "", sheet_no.upper()):
            return ""
        if (
            _CAD_SHEET_NO_RE.match(t)
            or _CAD_TITLE_ONLY_RE.match(t)
            or _CAD_NO_HEADER_RE.search(t)
            or _CAD_TB_SKIP_RE.match(t)
            or (inventory is not None and inventory.is_stamp(t))
        ):
            return ""
        if re.fullmatch(r"[\d\W]+", t):
            return ""
        return t

    placed: list[tuple[float, float, float, float, str]] = []
    for t in texts or []:
        txt = re.sub(r"\s+", " ", str(t.get("text") or "")).strip()
        if not txt:
            continue
        cs = text_corners(t)
        if not cs:
            continue
        if not any(ox - pad <= cx <= mx + pad and oy - pad <= cy <= my + pad for cx, cy in cs):
            continue
        xs = [(cx - ox) / span_w for cx, _cy in cs]
        ys = [1.0 - (cy - oy) / span_h for _cx, cy in cs]
        nx0 = max(0.0, min(1.0, min(xs)))
        nx1 = max(nx0 + 1e-4, min(1.0, max(xs)))
        ny0 = max(0.0, min(1.0, min(ys)))
        ny1 = max(ny0 + 1e-4, min(1.0, max(ys)))
        placed.append((nx0, ny0, nx1, ny1, txt))

    if not placed:
        return "", ""

    placed.sort(key=lambda it: ((it[1] + it[3]) * 0.5, it[0]))
    grouped: list[list[tuple[float, float, float, float, str]]] = []
    for it in placed:
        ih = max(1e-4, it[3] - it[1])
        icy = (it[1] + it[3]) * 0.5
        for grp in reversed(grouped[-12:]):
            last = grp[-1]
            lh = max(1e-4, last[3] - last[1])
            lcy = (last[1] + last[3]) * 0.5
            if abs(lcy - icy) <= 0.55 * min(ih, lh) and -0.5 * ih <= it[0] - last[2] <= 3.0 * max(ih, lh):
                grp.append(it)
                break
        else:
            grouped.append([it])

    line_dicts: list[dict[str, Any]] = []
    for grp in grouped:
        grp.sort(key=lambda it: it[0])
        line_dicts.append({
            "text": " ".join(it[4] for it in grp),
            "bbox": [
                min(it[0] for it in grp),
                min(it[1] for it in grp),
                max(it[2] for it in grp),
                max(it[3] for it in grp),
            ],
        })
    line_dicts.sort(key=lambda l: (l["bbox"][1], l["bbox"][0]))

    # 1. Sheet number: labeled line, header cell look-below, or standalone token in title block.
    sheet_no = ""
    for ld in sorted(line_dicts, key=lambda l: (-(l["bbox"][0] + l["bbox"][1]))):
        m = _CAD_LABELED_NO_RE.match(ld["text"].strip())
        if m:
            cand = m.group(1).upper()
            if not _PAGE_PLACEHOLDER_RE.match(cand) and not _MONTH_YEAR_RE.match(cand):
                sheet_no = cand
                break

    if not sheet_no:
        below_cands: list[tuple[float, str]] = []
        for idx, ld in enumerate(line_dicts):
            bx = ld["bbox"]
            if bx[0] < 0.55 or bx[1] < 0.50:
                continue
            txt = ld["text"].strip()
            m_hdr = _CAD_NO_HEADER_RE.search(txt)
            if not m_hdr:
                continue
            bw = max(1e-6, bx[2] - bx[0])
            tlen = max(1, len(txt))
            hcx = bx[0] + ((m_hdr.start() + m_hdr.end()) * 0.5 / tlen) * bw
            for nxt in line_dicts[idx + 1 :]:
                nbx = nxt["bbox"]
                dy = nbx[1] - bx[3]
                if dy > 0.095:
                    break
                if dy < -0.002:
                    continue
                if nbx[2] < bx[0] - 0.04 or nbx[0] > bx[2] + 0.06:
                    continue
                ntxt = nxt["text"].strip()
                if not ntxt or _CAD_NO_HEADER_RE.search(ntxt) or _CAD_TB_SKIP_RE.match(ntxt):
                    continue
                collapsed = re.sub(r"\s*([.\-])\s*", r"\1", ntxt)
                toks = [collapsed] + ([tok for tok in collapsed.split() if tok != collapsed] if " " in collapsed else [])
                for tok in toks:
                    sno = _valid_no(tok)
                    if sno:
                        ncx = (nbx[0] + nbx[2]) * 0.5
                        score = (nbx[3] - nbx[1]) * 5.0 - abs(ncx - hcx) * 4.0 - dy * 2.0 + nbx[0] * 0.2 + nbx[1] * 0.2
                        below_cands.append((score, sno))
                        break
        if below_cands:
            below_cands.sort(key=lambda c: -c[0])
            sheet_no = below_cands[0][1]

    if not sheet_no:
        tb_no_cands: list[tuple[float, str]] = []
        for nx0, ny0, nx1, ny1, txt in placed:
            if (nx0 >= 0.65 and ny0 >= 0.65) or (nx0 >= 0.78 and ny0 >= 0.50) or (ny0 >= 0.84 and nx0 >= 0.50):
                sno = _valid_no(txt)
                if sno:
                    tb_no_cands.append((nx0 + ny0 + (ny1 - ny0) * 10.0, sno))
        for ld in line_dicts:
            nx0, ny0, nx1, ny1 = ld["bbox"]
            if (nx0 >= 0.65 and ny0 >= 0.65) or (nx0 >= 0.78 and ny0 >= 0.50) or (ny0 >= 0.84 and nx0 >= 0.50):
                collapsed = re.sub(r"\s*([.\-])\s*", r"\1", ld["text"].strip())
                toks = [collapsed] + ([tok for tok in collapsed.split() if tok != collapsed] if " " in collapsed else [])
                for tok in toks:
                    sno = _valid_no(tok)
                    if sno:
                        tb_no_cands.append((nx0 + ny0 + (ny1 - ny0) * 10.0, sno))
        if tb_no_cands:
            tb_no_cands.sort(key=lambda c: -c[0])
            sheet_no = tb_no_cands[0][1]

    # 2. Sheet title: explicit label in title block, keyword line in title block, or prominent view heading.
    sheet_title = ""
    tb_lines = [ld for ld in line_dicts if ld["bbox"][0] >= 0.55 and ld["bbox"][1] >= 0.45]
    for i, ld in enumerate(tb_lines):
        m = _CAD_TITLE_LABEL_RE.match(ld["text"].strip())
        if not m:
            continue
        inline = _valid_title(m.group(1), sheet_no)
        if inline:
            sheet_title = inline
            break
        max_x = max(ld["bbox"][2] + 0.08, ld["bbox"][0] + 0.16)
        for j in range(i + 1, min(len(tb_lines), i + 6)):
            nxt = tb_lines[j]
            dy = nxt["bbox"][1] - ld["bbox"][3]
            if dy > 0.095:
                break
            if dy < 0:
                continue
            if not (ld["bbox"][0] - 0.06 <= nxt["bbox"][0] <= max_x):
                continue
            ntxt = nxt["text"].strip()
            if _CAD_TITLE_ONLY_RE.match(ntxt):
                continue
            if _CAD_TB_SKIP_RE.match(ntxt) and nxt["bbox"][0] <= ld["bbox"][0] + 0.04:
                break
            below = _valid_title(ntxt, sheet_no)
            if below:
                if j + 1 < len(tb_lines):
                    nxt2 = tb_lines[j + 1]
                    if (
                        0 <= nxt2["bbox"][1] - nxt["bbox"][3] <= 0.020
                        and ld["bbox"][0] - 0.06 <= nxt2["bbox"][0] <= max_x
                        and not _CAD_TITLE_ONLY_RE.match(nxt2["text"].strip())
                    ):
                        extra = _valid_title(nxt2["text"], sheet_no)
                        if extra and not (inventory is not None and inventory.is_generic_title(extra)) and len(below) + 1 + len(extra) <= 110:
                            below = f"{below} {extra}"
                sheet_title = below
                break
        if sheet_title:
            break

    if not sheet_title:
        tb_cands: list[tuple[float, str]] = []
        for ld in tb_lines:
            if ld["bbox"][0] < 0.65 and ld["bbox"][1] < 0.75:
                continue
            t_ok = _valid_title(ld["text"], sheet_no)
            if not t_ok or (inventory is not None and inventory.is_generic_title(t_ok)):
                continue
            if _CAD_TITLE_HINT_RE.search(t_ok):
                height_bonus = (ld["bbox"][3] - ld["bbox"][1]) * 20.0
                pos_bonus = 1.0 if ld["bbox"][0] >= 0.70 and ld["bbox"][1] >= 0.65 else 0.0
                tb_cands.append((pos_bonus + height_bonus + ld["bbox"][1], t_ok))
        if tb_cands:
            tb_cands.sort(key=lambda item: -item[0])
            sheet_title = tb_cands[0][1]

    if not sheet_title:
        view_cands: list[tuple[int, float, float, str]] = []
        for ld in line_dicts:
            bx = ld["bbox"]
            if bx[0] >= 0.78:
                continue
            raw_t = ld["text"].strip()
            if not raw_t or raw_t.endswith(".") or len(raw_t.split()) > 9:
                continue
            if re.match(r"^\s*[A-Z]{1,3}-?\d+[.\-]\d", raw_t):
                continue
            if re.search(r"\b(?:DENAH|POTONGAN|TAMPAK|RENCANA|(?:FLOOR|FRAMING|FOUNDATION|ROOF|SITE)\s+PLANS?)\b", raw_t, re.I) and not re.search(
                r"\b(?:NOTES?|CATATAN|LEGEND|LEGENDA|SCHEDULE|DAFTAR|SEE|REFER|FOR|TO|OF|WITH)\b", raw_t, re.I
            ):
                cleaned = re.sub(r"^\s*[A-Z]?\d{1,2}\s+", "", raw_t).strip()
                t_ok = _valid_title(cleaned, sheet_no) or _valid_title(raw_t, sheet_no)
                if t_ok and not (inventory is not None and inventory.is_generic_title(t_ok)):
                    in_bottom_center = 0 if (0.15 <= bx[0] <= 0.78 and 0.70 <= bx[1] <= 0.96) else 1
                    view_cands.append((in_bottom_center, -(bx[3] - bx[1]), -bx[1], t_ok))
        if view_cands:
            view_cands.sort()
            sheet_title = view_cands[0][3]

    return sheet_no, sheet_title


def extract_drawing_index_from_cad_texts(
    texts: list[dict],
    bbox: tuple[float, float, float, float],
) -> dict[str, str]:
    """Extract {NORM_SHEET_NO: sheet_title} from DAFTAR GAMBAR / SHEET INDEX tables in CAD texts."""
    ox, oy, mx, my = bbox
    span_w = max(1e-6, mx - ox)
    span_h = max(1e-6, my - oy)
    pad = 0.02 * max(span_w, span_h)

    try:
        from project_record import sheets as sheetmeta
    except Exception:  # noqa: BLE001
        sheetmeta = None

    def _valid_idx_no(tok: str) -> str:
        s = str(tok or "").strip(" :;-–—")
        if (
            not s
            or _PAGE_PLACEHOLDER_RE.match(s)
            or _MONTH_YEAR_RE.match(s)
            or not _CAD_SHEET_NO_RE.match(s)
            or not any(c.isdigit() for c in s)
            or not any(c.isalpha() for c in s)
            or re.fullmatch(r"[A-Z]{1,2}\d+[msx]", s)
        ):
            return ""
        if sheetmeta is not None:
            parsed = sheetmeta.parse_number(s)
            if not parsed:
                return ""
            m_lead = re.match(r"^(?:\d{1,4}[-. ])?([A-Za-z]{1,4})", s)
            if m_lead and len(m_lead.group(1)) == 4 and m_lead.group(1).upper() not in sheetmeta.FOUR_LETTER:
                return ""
        return s.upper()

    placed: list[tuple[float, float, float, float, str]] = []
    for t in texts or []:
        txt = re.sub(r"\s+", " ", str(t.get("text") or "")).strip()
        if not txt:
            continue
        cs = text_corners(t)
        if not cs:
            continue
        if not any(ox - pad <= cx <= mx + pad and oy - pad <= cy <= my + pad for cx, cy in cs):
            continue
        xs = [(cx - ox) / span_w for cx, _cy in cs]
        ys = [1.0 - (cy - oy) / span_h for _cx, cy in cs]
        nx0 = max(0.0, min(1.0, min(xs)))
        nx1 = max(nx0 + 1e-4, min(1.0, max(xs)))
        ny0 = max(0.0, min(1.0, min(ys)))
        ny1 = max(ny0 + 1e-4, min(1.0, max(ys)))
        placed.append((nx0, ny0, nx1, ny1, txt))

    if not placed:
        return {}

    placed.sort(key=lambda it: ((it[1] + it[3]) * 0.5, it[0]))
    heights = sorted(max(1e-4, it[3] - it[1]) for it in placed)
    med_h = heights[len(heights) // 2] or 0.008

    rows_raw: list[list[tuple[float, float, float, float, str]]] = []
    for it in placed:
        ih = max(1e-4, it[3] - it[1])
        icy = (it[1] + it[3]) * 0.5
        for grp in reversed(rows_raw[-12:]):
            gy0 = min(g[1] for g in grp)
            gy1 = max(g[3] for g in grp)
            gcy = (gy0 + gy1) * 0.5
            gh = max(1e-4, gy1 - gy0)
            if abs(gcy - icy) <= 0.55 * max(ih, gh):
                grp.append(it)
                break
        else:
            rows_raw.append([it])

    for grp in rows_raw:
        grp.sort(key=lambda it: it[0])
    rows_raw.sort(key=lambda grp: (min(it[1] for it in grp), grp[0][0]))

    hdr_kw_re = re.compile(
        r"\b(?:SHEET|NUMBER|NO\.?|GAMBAR|KODE|LEMBAR|TITLE|JUDUL|NAMA|DESCRIPTION|SKALA|SCALE|KETERANGAN|REMARKS?)\b",
        re.I,
    )
    ord_hdr_re = re.compile(r"^(?:NOMOR|NO\.?|#|URUT)$", re.I)
    sheet_hdr_re = re.compile(r"^(?:KODE|NO\.?|NOMOR|SHEET|DWG\.?|DRAWING)$", re.I)
    scale_hdr_re = re.compile(r"^(?:SKALA|SCALE)$", re.I)

    out: dict[str, str] = {}
    for ri, row in enumerate(rows_raw):
        row_text = " ".join(it[4] for it in row).strip()
        # Look either at a whole heading row or at a sub-segment inside a row outside title block.
        row_x0 = row[0][0]
        if row_x0 >= 0.78:
            continue
        heading_hit = _CAD_INDEX_HEAD_RE.match(row_text)
        if not heading_hit:
            continue
        head_y1 = max(it[3] for it in row)
        head_x0 = row[0][0]
        head_x1 = row[-1][2]
        x_lo = max(0.0, head_x0 - med_h * 4)
        right_cap = 0.765
        x_hi = min(right_cap, max(head_x1, head_x0) + 0.65)

        body: list[list[tuple[float, float, float, float, str]]] = []
        last_y = head_y1
        for nxt in rows_raw[ri + 1 :]:
            ny0 = min(it[1] for it in nxt)
            gap_limit = med_h * (7.5 if not body else 4.5)
            if ny0 - last_y > gap_limit:
                break
            if not body:
                cand_w = [it for it in nxt if it[0] <= right_cap]
                if len(cand_w) >= 2:
                    nx0, nx1 = min(it[0] for it in cand_w), max(it[2] for it in cand_w)
                    if nx0 < head_x1 + med_h * 4 and nx1 > head_x0 - med_h * 4:
                        x_lo = max(0.0, min(x_lo, nx0 - med_h * 4))
                        x_hi = min(right_cap, max(x_hi, nx1 + med_h * 6))
            words_in = [it for it in nxt if x_lo <= it[0] <= x_hi]
            if not words_in:
                continue
            body.append(words_in)
            last_y = max(it[3] for it in words_in)
            if len(body) > 300:
                break
        if not body:
            continue

        start_idx = 0
        while start_idx < min(2, len(body)):
            rtxt = " ".join(it[4] for it in body[start_idx]).upper()
            has_sno = any(_valid_idx_no(tok) for it in body[start_idx] for tok in it[4].split())
            if hdr_kw_re.search(rtxt) and not has_sno:
                start_idx += 1
            else:
                break
        if start_idx >= len(body):
            continue

        hdr_cells = [it for r in body[:start_idx] for it in r]
        sheet_xs: list[float] = []
        ord_pairs: list[tuple[float, float]] = []
        for brow in body[start_idx:]:
            for wi, it in enumerate(brow):
                if _valid_idx_no(it[4]):
                    sheet_xs.append(it[0])
                    if wi > 0 and re.fullmatch(r"\d{1,4}\.?", brow[wi - 1][4].strip()):
                        ord_pairs.append((it[0], brow[wi - 1][0]))

        clusters: list[float] = []
        for sx in sorted(sheet_xs):
            if not clusters or sx - clusters[-1] > max(0.12, med_h * 12):
                clusters.append(sx)

        panels: list[tuple[float, float]] = []
        if len(clusters) >= 2:
            splits: list[float] = [x_lo]
            for ci in range(1, len(clusters)):
                prev_cx, cur_cx = clusters[ci - 1], clusters[ci]
                bx: float | None = None
                for hw in sorted(hdr_cells, key=lambda h_it: h_it[0]):
                    if prev_cx + med_h * 4 < hw[0] < cur_cx - med_h * 0.5:
                        ht = hw[4].strip()
                        if ord_hdr_re.match(ht.split()[0]) or ord_hdr_re.match(ht):
                            bx = hw[0] - med_h * 1.5
                            break
                if bx is None:
                    for hw in sorted(hdr_cells, key=lambda h_it: h_it[0]):
                        if prev_cx + med_h * 4 < hw[0] < cur_cx - med_h * 0.5:
                            ht = hw[4].strip()
                            if sheet_hdr_re.match(ht.split()[0]) or sheet_hdr_re.match(ht):
                                bx = hw[0] - med_h * 1.5
                                break
                if bx is None:
                    near_ords = [
                        ox for sx, ox in ord_pairs
                        if abs(sx - cur_cx) <= med_h * 8 and prev_cx + med_h * 4 < ox < cur_cx
                    ]
                    if near_ords:
                        bx = min(near_ords) - med_h * 1.5
                if bx is None:
                    bx = cur_cx - med_h * 1.5
                splits.append(max(splits[-1] + med_h * 4, bx))
            splits.append(x_hi + 0.01)
            for pi in range(len(splits) - 1):
                panels.append((splits[pi], splits[pi + 1]))
        else:
            panels.append((x_lo, x_hi + 0.01))

        for p_lo, p_hi in panels:
            p_sxs = [sx for sx in sheet_xs if p_lo <= sx < p_hi]
            p_sx = min(p_sxs) if p_sxs else p_lo
            scale_x0: float | None = None
            for hw in hdr_cells:
                if p_lo <= hw[0] < p_hi and scale_hdr_re.match(hw[4].strip()):
                    if hw[0] > p_sx + med_h * 3:
                        scale_x0 = hw[0] - med_h * 2.5
                        break

            for brow in body[start_idx:]:
                prow = [it for it in brow if p_lo <= (it[0] + it[2]) * 0.5 < p_hi]
                if not prow:
                    continue
                idx_pos = 0
                if re.fullmatch(r"\d{1,4}\.?", prow[0][4].strip()) and len(prow) >= 2:
                    idx_pos = 1
                sno = _valid_idx_no(prow[idx_pos][4])
                if not sno:
                    continue
                rest = prow[idx_pos + 1 :]
                if scale_x0 is not None:
                    rest = [it for it in rest if it[0] < scale_x0]
                title_txt = re.sub(r"\s+", " ", " ".join(it[4] for it in rest)).strip(" -–—:")
                if title_txt:
                    m_sc = _CAD_INDEX_SCALE_TAIL_RE.search(title_txt)
                    if m_sc:
                        stripped = title_txt[: m_sc.start()].strip(" -–—:")
                        if stripped:
                            title_txt = stripped
                if title_txt and len(title_txt) >= 3 and not _PAGE_PLACEHOLDER_RE.match(title_txt):
                    norm_key = re.sub(r"[\s\-_]", "", sno.upper())
                    out.setdefault(norm_key, title_txt)

    return out


def extract_layout_title(
    doc,
    layout,
    bbox: tuple[float, float, float, float],
    texts: list[dict],
) -> tuple[str, str]:
    """Extract (sheet_no, sheet_title) from block ATTRIBs on ``layout``, falling back to CAD text entities."""
    x0, y0, x1, y1 = bbox
    sheet_no = ""
    sheet_title = ""
    is_model = getattr(layout, "name", "") == "Model"
    try:
        for ins in layout.query("INSERT"):
            if not getattr(ins, "attribs", None):
                continue
            if is_model:
                ip = ins.dxf.insert
                if not (x0 - 1e-3 <= ip.x <= x1 + 1e-3 and y0 - 1e-3 <= ip.y <= y1 + 1e-3):
                    continue
            for att in ins.attribs:
                tag = str(att.dxf.get("tag") or "").strip().upper()
                val = str(att.dxf.get("text") or "").strip()
                if not val:
                    continue
                if tag in _SHEET_NO_ATTR_KEYS and not sheet_no and not _PAGE_PLACEHOLDER_RE.match(val) and not _MONTH_YEAR_RE.match(val):
                    sheet_no = val
                elif tag in _TITLE_ATTR_KEYS and not sheet_title and not _CAD_TITLE_ONLY_RE.match(val):
                    sheet_title = val
    except Exception:  # noqa: BLE001
        pass

    if not sheet_no or not sheet_title:
        txt_no, txt_title = extract_title_from_cad_texts(texts, bbox)
        if not sheet_no and txt_no:
            sheet_no = txt_no
        if not sheet_title and txt_title:
            sheet_title = txt_title

    return sheet_no, sheet_title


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
                    if tag in _SHEET_NO_ATTR_KEYS and not sheet_no and not _PAGE_PLACEHOLDER_RE.match(val):
                        sheet_no = val
                    elif tag in _TITLE_ATTR_KEYS and not sheet_title and not _CAD_TITLE_ONLY_RE.match(val):
                        sheet_title = val
    except Exception:  # noqa: BLE001
        pass

    if not sheet_no or not sheet_title:
        txt_no, txt_title = extract_title_from_cad_texts(texts, bbox)
        if not sheet_no and txt_no:
            sheet_no = txt_no
        if not sheet_title and txt_title:
            sheet_title = txt_title

    name = sheet_no or f"Sheet-{index + 1}"
    return name, sheet_no, sheet_title


def _trim_outlier_primitives(
    lines: list,
    fills: list,
    texts: list[dict],
) -> tuple[list, list, list[dict]]:
    """Drop extreme faraway outlier primitives separated by >5x core span on X or Y."""
    line_bbs: list[tuple[float, float, float, float] | None] = []
    fill_bbs: list[tuple[float, float, float, float] | None] = []
    text_bbs: list[tuple[float, float, float, float] | None] = []
    all_bbs: list[tuple[float, float, float, float]] = []

    for _lw, pts, _l in lines:
        if pts:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            bb = (min(xs), min(ys), max(xs), max(ys))
            line_bbs.append(bb)
            all_bbs.append(bb)
        else:
            line_bbs.append(None)
    for rings, _l in fills:
        xs = [x for pts in rings for x, _y in pts]
        ys = [y for pts in rings for _x, y in pts]
        if xs and ys:
            bb = (min(xs), min(ys), max(xs), max(ys))
            fill_bbs.append(bb)
            all_bbs.append(bb)
        else:
            fill_bbs.append(None)
    for t in texts:
        cs = text_corners(t)
        if cs:
            xs = [c[0] for c in cs]
            ys = [c[1] for c in cs]
            bb = (min(xs), min(ys), max(xs), max(ys))
            text_bbs.append(bb)
            all_bbs.append(bb)
        else:
            text_bbs.append(None)

    if len(all_bbs) < 4:
        return lines, fills, texts

    def _axis_core_range(intervals: list[tuple[float, float]]) -> tuple[float, float] | None:
        n = len(intervals)
        ordered = sorted(intervals, key=lambda iv: (iv[0], iv[1]))
        prefix_max: list[float] = []
        pm = ordered[0][1]
        for s, e in ordered:
            if e > pm:
                pm = e
            prefix_max.append(pm)
        suffix_min: list[float] = [0.0] * n
        sm = ordered[-1][0]
        for idx in range(n - 1, -1, -1):
            if ordered[idx][0] < sm:
                sm = ordered[idx][0]
            suffix_min[idx] = sm
        suffix_max: list[float] = [0.0] * n
        sx = ordered[-1][1]
        for idx in range(n - 1, -1, -1):
            if ordered[idx][1] > sx:
                sx = ordered[idx][1]
            suffix_max[idx] = sx

        full_lo, full_hi = ordered[0][0], suffix_max[0]
        q05 = ordered[max(0, int(0.05 * (n - 1)))][0]
        q95 = ordered[min(n - 1, int(0.95 * (n - 1)))][1]
        robust_span = max(1e-6, q95 - q05)
        lo_cut: float | None = None
        hi_cut: float | None = None
        for idx in range(n - 1):
            left_hi = prefix_max[idx]
            right_lo = ordered[idx + 1][0]
            if right_lo <= left_hi:
                continue
            gap = right_lo - left_hi
            left_count = idx + 1
            right_count = n - left_count
            if right_count >= 0.60 * n:
                core_span = min(max(1e-6, full_hi - right_lo), robust_span)
                if (right_count >= 0.75 * n and gap > 5.0 * core_span) or (gap > 20.0 * core_span):
                    lo_cut = right_lo
            if left_count >= 0.60 * n:
                core_span = min(max(1e-6, left_hi - full_lo), robust_span)
                if (left_count >= 0.75 * n and gap > 5.0 * core_span) or (gap > 20.0 * core_span):
                    hi_cut = left_hi
                    break
        if lo_cut is None and hi_cut is None:
            return None
        return (lo_cut if lo_cut is not None else full_lo, hi_cut if hi_cut is not None else full_hi)

    xr = _axis_core_range([(bb[0], bb[2]) for bb in all_bbs])
    yr = _axis_core_range([(bb[1], bb[3]) for bb in all_bbs])
    if xr is None and yr is None:
        return lines, fills, texts

    def _keep(bb: tuple[float, float, float, float] | None) -> bool:
        if bb is None:
            return False
        if xr is not None and (bb[2] < xr[0] or bb[0] > xr[1]):
            return False
        if yr is not None and (bb[3] < yr[0] or bb[1] > yr[1]):
            return False
        return True

    t_lines = [item for item, bb in zip(lines, line_bbs) if _keep(bb)]
    t_fills = [item for item, bb in zip(fills, fill_bbs) if _keep(bb)]
    t_texts = [item for item, bb in zip(texts, text_bbs) if _keep(bb)]
    if not t_lines and not t_fills and not t_texts:
        return lines, fills, texts
    return t_lines, t_fills, t_texts


def detect_model_frames(doc, rec, texts: list[dict]) -> list[dict[str, Any]]:
    """Detect >= 2 sheet frames inside Model Space and return them sorted in reading order, else []."""
    c_lines, c_fills, c_texts = rec.lines, rec.fills, texts
    for _pass in range(3):
        n_lines, n_fills, n_texts = _trim_outlier_primitives(c_lines, c_fills, c_texts)
        if len(n_lines) == len(c_lines) and len(n_fills) == len(c_fills) and len(n_texts) == len(c_texts):
            break
        c_lines, c_fills, c_texts = n_lines, n_fills, n_texts
    bounds = content_bounds(c_lines, c_fills, c_texts)
    if bounds is None:
        return []
    rect_cands = _extract_rect_candidates(c_lines, bounds)
    blk_cands = _extract_block_frame_candidates(doc, bounds)
    frames = _dedup_outer_frames(rect_cands + blk_cands)

    # Precompute line bboxes once before checking every frame (avoids O(frames * vertices) scan).
    line_bboxes: list[tuple[float, float, float, float, list[tuple[float, float]]]] = []
    for _lw, pts, _l in c_lines:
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
            for t in c_texts:
                ex, ey = t["m"][4], t["m"][5]
                if xlo <= ex <= xhi and ylo <= ey <= yhi:
                    n_inside += 1
                    if n_inside >= 6:
                        break
        if n_inside >= 5:
            non_empty.append((fx0, fy0, fx1, fy1, src))

    if len(non_empty) < 2:
        island = _extract_island_candidates(c_lines, c_texts, bounds)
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


def _best_model_iso_scale(long_mm: float) -> tuple[float, int, float, str] | None:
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
    return best_iso


def _should_correct_insunits_in_to_mm(
    texts: list[dict],
    title_block_attribs: dict[str, str],
    dims: list[dict],
    plot_paper_units: int,
    *,
    long_mm: float | None = None,
) -> bool:
    """Return True when metric evidence indicates an $INSUNITS=1 (inches) drawing is actually mm."""
    all_text_vals = [str(t.get("text") or "") for t in (texts or [])]
    for tag, val in (title_block_attribs or {}).items():
        v = str(val or "")
        all_text_vals.append(v)
        if re.search(r"\b(?:SKALA|SCALE)\b", str(tag or ""), re.I) and v:
            all_text_vals.append(f"{tag}: {v}")
    has_metric_text = any(
        re.search(r"(?:SKALA|SCALE)\s*[:=]?\s*1\s*:\s*\d+", s, re.I)
        for s in all_text_vals
    ) or (
        any(re.search(r"\b(?:SKALA|SCALE)\b", s, re.I) for s in all_text_vals)
        and any(re.search(r"\b1\s*:\s*\d{1,4}\b", s) for s in all_text_vals)
    )
    dim_vals = [float(dm["actual"]) for dm in dims if float(dm.get("actual") or 0) > 0]
    has_imperial_dim = any(("'" in str(dm.get("text") or "") or '"' in str(dm.get("text") or "")) for dm in dims)
    has_mm_dims = bool(dim_vals and not has_imperial_dim and median(dim_vals) >= 400.0)
    if plot_paper_units == 1 or has_metric_text or has_mm_dims:
        return True
    if long_mm is not None and long_mm > 500_000.0 and not has_imperial_dim:
        return True
    return False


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

    # Collect block & title-block attribute hints inside bbox before scale guard
    # so metric evidence in title-block attributes is visible to the $INSUNITS=1 check.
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

    # Compute exact CAD scale (units_per_px in OpenTakeoff feet-per-canvas-pixel at PX_PER_PT = 2.0)
    units_per_px: float | None = None
    cad_scale_ratio: float | None = None
    cad_scale_label: str | None = None
    confidence = "low"

    if meters_per_unit is not None and pdf_k > 0:
        if layout.name != "Model" and viewport_ratio:
            meters_per_pdf_pt = (viewport_ratio * meters_per_unit) / pdf_k
            units_per_px = (meters_per_pdf_pt * FEET_PER_METER) / PX_PER_PT
            paper_m_per_unit = (pdf_k / 72.0) * 0.0254
            cad_scale_ratio = (viewport_ratio * meters_per_unit) / paper_m_per_unit
            cad_scale_label = _snap_metric_scale_label(cad_scale_ratio)
            confidence = "high" if insunits_code != 0 else "medium"
            # Guard against AutoCAD mm drawings saved with default $INSUNITS=1 (inches),
            # which inflate Paper Space scale ratios by 25.4x (e.g. 1:150 -> 1:3810).
            if insunits_code == 1 and cad_scale_ratio and cad_scale_ratio >= 100.0:
                corrected_ratio = cad_scale_ratio / 25.4
                corrected_lbl = _snap_metric_scale_label(corrected_ratio, allow_arbitrary=False)
                if corrected_lbl and _should_correct_insunits_in_to_mm(
                    texts,
                    title_block_attribs,
                    dims,
                    plot_paper_units,
                ):
                    meters_per_unit = 0.001
                    inferred_unit = "mm (from in)"
                    meters_per_pdf_pt = (viewport_ratio * meters_per_unit) / pdf_k
                    units_per_px = (meters_per_pdf_pt * FEET_PER_METER) / PX_PER_PT
                    cad_scale_ratio = corrected_ratio
                    cad_scale_label = corrected_lbl
                    confidence = "medium"
        elif layout.name == "Model":
            meters_per_pdf_pt = meters_per_unit / pdf_k
            units_per_px = (meters_per_pdf_pt * FEET_PER_METER) / PX_PER_PT
            # Estimate nominal ratio if frame matches an ISO sheet width * R (e.g. A1=841mm, A3=420mm)
            long_mm = max(span_w, span_h) * meters_per_unit * 1000.0
            best_iso = _best_model_iso_scale(long_mm)
            if best_iso is not None:
                cad_scale_ratio = best_iso[2]
                cad_scale_label = best_iso[3]
            if insunits_code != 0 and (len(dims) >= 1 or cad_scale_label or split_mode == "model_frames"):
                confidence = "high"
            elif insunits_code != 0 or len(dims) >= 3:
                confidence = "medium"
            # Guard against AutoCAD mm drawings saved with default $INSUNITS=1 (inches),
            # which inflate Model Space frame spans by 25.4x (e.g. A1 1:100 -> 2,136,140 mm).
            if insunits_code == 1:
                corrected_long_mm = long_mm / 25.4
                corrected_iso = _best_model_iso_scale(corrected_long_mm)
                if corrected_iso is not None:
                    std_val = float(corrected_iso[3].split(":", 1)[1])
                    if 10.0 <= std_val <= 1000.0 and _should_correct_insunits_in_to_mm(
                        texts,
                        title_block_attribs,
                        dims,
                        plot_paper_units,
                        long_mm=long_mm,
                    ):
                        meters_per_unit = 0.001
                        inferred_unit = "mm (from in)"
                        meters_per_pdf_pt = meters_per_unit / pdf_k
                        units_per_px = (meters_per_pdf_pt * FEET_PER_METER) / PX_PER_PT
                        long_mm = corrected_long_mm
                        cad_scale_ratio = corrected_iso[2]
                        cad_scale_label = corrected_iso[3]
                        confidence = "medium"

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
