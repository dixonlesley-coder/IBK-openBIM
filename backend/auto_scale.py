"""Printed scales applied by themselves, when the sheet leaves no doubt (owner 2026-12-05: "the most automated version
will be the best ... the most reliable": a sheet with a clear printed scale never stops anyone, and no wrong scale is
ever applied).

decide() reads one sheet's printed scale notes, the view titles they sit under, and the dimension strings drawn on it,
and answers one of:

  apply  one plan scale, unambiguous, and either
           - two independent signals agree: the printed note plus the drawing's own dimension strings measured at it
             (signals = 2), or
           - one signal only, the sheet prints ONE scale and nothing contradicts it (single_source: the card says so);
  ask    the sheet is ambiguous: several plan scales (AS NOTED with differently scaled views), the dimensions measure a
         different scale than the note says, NOT TO SCALE, or no printed scale at all; ``choices`` are the views found;
  keep   the sheet already has a scale a person (or the agent) set: never replaced.

Nothing here calls a model: the printed text is the free reader's (os_reading) or the Plan Indexer's served lines, and the
dimension check reads the sheet's own vector linework (pdfdoc.get_drawings, free geometry). ensure() applies an
``apply`` decision through main._set_sheet_scale with origin via "auto_printed" (actor "assistant", confirmed), which a
person's own pick or calibration replaces like any other scale.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
import math
import os
import re
from pathlib import Path

log = logging.getLogger(__name__)

VIA = "auto_printed"
ORIGIN_SAID = "auto (printed)"
VIA_VISION = "auto_vision"
ORIGIN_VISION_SAID = "auto (AI Vision)"
VISION_SCALE_ENV = "OTP_VISION_SCALE"
_DISABLED_VALUES = ("0", "false", "no", "off")

AS_NOTED = re.compile(r"\bAS\s+(NOTED|SHOWN|INDICATED)\b", re.I)
NOT_TO_SCALE = re.compile(r"\bNOT\s+TO\s+SCALE\b|(?<![A-Za-z])N\.?\s?T\.?\s?S\.?(?![A-Za-z])", re.I)
# a note that names a plan in a sentence ("DEEPEN FTG LOCALLY AS PER PLAN"), not a plan view's title
NOTE_WORDS = re.compile(r"\b(PER|SEE|REFER|ON|FOR|WHERE|UNLESS|BY)\b", re.I)
# a dimension string: 12'-6", 12' - 6 1/2", 3'-0"; never a scale note (those carry "=")
FT_IN = re.compile(r"(?<![\d/.'\"])(\d{1,3})\s*['’′]\s*-?\s*(\d{1,2})(?:\s*-?\s*(\d{1,2})/(\d{1,2}))?\s*[\"”″]")

# the dimension vote: a dimension string is measured at a scale when two stops on its line (extension lines, ticks,
# the dimension line's own ends) lie its length apart, within this tolerance, with the string between them
DIM_TOL_REL = 0.012
DIM_TOL_PT = 0.8
DIM_MIN_FT = 2.0            # 1'-6" and shorter: the stops of a short string match too many scales by chance
DIM_MAX = 400               # strings read per sheet
DIM_LINE_MIN = 6.0          # points: shorter is a glyph stroke or a tick
VOTE_MIN = 5                # dimension strings that must measure the winning scale
VOTE_SHARE = 0.15           # ... and at least this share of those read
VOTE_MARGIN = 3.0           # ... and this many times the runner-up's count


# ── reading one sheet ───────────────────────────────────────────────────────────────────────────────────────────────
def _source(project_id: str, sheet_id: str) -> tuple[Path, int]:
    import store
    from canvas_export import _parse_key
    fname, page_no = _parse_key(sheet_id)
    return store.PROJECTS_DIR / project_id / "source" / Path(fname).name, page_no


def page_lines(project_id: str, sheet_id: str) -> tuple[list[dict], float, float]:
    """The sheet's printed text lines [{text, bbox (page fractions, the page as shown)}] and the shown page's size in
    points. The free reader's lines when it answers for this project, else the Plan Indexer's served lines."""
    import os_reading
    if os_reading.use(project_id):
        p = os_reading.page(project_id, sheet_id)
        if not p:
            return [], 0.0, 0.0
        return os_reading._page_lines(p), float(p.get("width_pt") or p["width_px"] / 2), float(p.get("height_pt") or p["height_px"] / 2)
    import pdfdoc
    import served_reading
    path, page_no = _source(project_id, sheet_id)
    with pdfdoc.open_pdf(path) as doc:
        page = doc[page_no]
        m = page.rotation_matrix
        W, H = float(page.rect.width), float(page.rect.height)
    out = []
    for ln, text in served_reading.line_texts(path, page_no):
        r = pdfdoc.Rect(ln["bbox"]) * m
        r.normalize()
        out.append({"text": str(text), "bbox": [r.x0 / W, r.y0 / H, r.x1 / W, r.y1 / H]})
    return out, W, H


def segments(path: Path, page_no: int) -> tuple[list[tuple], float, float]:
    """The sheet's straight line segments in points, the page as shown: [(x0, y0, x1, y1)]. Free geometry."""
    import pdfdoc
    out = []
    with pdfdoc.open_pdf(path) as doc:
        page = doc[page_no]
        W, H = float(page.rect.width), float(page.rect.height)
        rm = page.rotation_matrix if page.rotation else None
        for d in page.get_drawings(styles=False) or []:
            for it in d.get("items") or []:
                if not it or it[0] != "l":
                    continue
                a, b = it[1], it[2]
                if rm is not None:
                    a, b = a * rm, b * rm
                out.append((float(a.x), float(a.y), float(b.x), float(b.y)))
            for it in d.get("items") or []:
                if it and it[0] == "re":          # a rectangle's four sides
                    r = it[1]
                    if rm is not None:
                        r = pdfdoc.Rect(r) * rm
                        r.normalize()
                    out += [(r.x0, r.y0, r.x1, r.y0), (r.x0, r.y1, r.x1, r.y1), (r.x0, r.y0, r.x0, r.y1), (r.x1, r.y0, r.x1, r.y1)]
    return out, W, H


# ── the printed notes and the views they belong to ─────────────────────────────────────────────────────────────────
def notes(lines: list[dict]) -> list[dict]:
    """Every standard scale note [{label, title, plan, bbox}]: ``title`` is the view title it belongs to (the nearest
    title just above it, or on its own line), ``plan`` whether that title names a plan view (not a detail, section,
    elevation, enlarged or key plan)."""
    import scale_labels
    from reading.text_tables import _collapse_spaced_letters

    titles = [ln for ln in lines if scale_labels.is_view_title(_collapse_spaced_letters(ln["text"]))]
    out = []
    for ln in lines:
        norm_text = _collapse_spaced_letters(ln["text"])
        for label in scale_labels.scales_in(norm_text):
            if label not in scale_labels.NOTE_SCALES:
                continue
            bx = ln["bbox"]
            near = ln if scale_labels.is_view_title(norm_text) else None
            if near is None:
                best = None
                for t in titles:
                    tb = t["bbox"]
                    dy = bx[1] - tb[3]
                    overlap = min(bx[2], tb[2]) - max(bx[0], tb[0])
                    if -0.005 <= dy <= 0.04 and overlap > -0.02 and (best is None or dy < best[0]):
                        best = (dy, t)
                near = best[1] if best else None
            title = re.sub(r"\s+", " ", _collapse_spaced_letters(near["text"])).strip() if near is not None else ""
            if near is ln:
                title = re.split(r"\b(?:SCALE|SKALA)\b|\d+/?\d*\s*[\"”]\s*=|(?<![\d.:/])1\s*:\s*\d{2,4}", title, flags=re.I)[0].strip(" :-") or title
            plan = (bool(title) and bool(scale_labels.PLAN_TITLE.search(title)) and not scale_labels.NOT_PLAN.search(title)
                    and not NOTE_WORDS.search(title))
            tb = near["bbox"] if near is not None else bx
            out.append({"label": label, "title": title, "plan": plan, "bbox": bx,
                        "anchor": [min(bx[0], tb[0]), min(bx[1], tb[1]), max(bx[2], tb[2]), max(bx[3], tb[3])]})
    return out


# ── each view's own region ──────────────────────────────────────────────────────────────────────────────────────────
VIEW_MIN = 0.03          # a view box narrower or shorter than this (page fraction) is not a view: ask
ROW_TOL = 0.03           # titles whose bottoms are this close sit on one row of views


def view_boxes(found: list[dict], segs: list[tuple], W: float, H: float) -> list[dict] | None:
    """Each scaled view's region on the page [{label, title, bounds_norm}], or None when the sheet cannot be cut into
    views with no doubt. A view's title sits under its drawing (the usual layout), so a view's cell runs from its title
    up to the title above it, and from its title's left edge to the next title on its row; inside the cell the box is
    the drawing actually there (its line work and the title). Boxes that would overlap, a note with no title, or a cell
    with no drawing -> None (the person draws the box: the Scale menu's viewport tool)."""
    vs = []
    for n in found:
        a = n.get("anchor") or n["bbox"]
        if any(abs(a[0] - u["a"][0]) < 0.01 and abs(a[3] - u["a"][3]) < 0.01 for u in vs):
            return None                       # two notes in one place: cannot tell the views apart
        vs.append({"label": n["label"], "title": n.get("title") or "", "a": a})
    if len(vs) < 2 or not W or not H:
        return None
    norm = [(x0 / W, y0 / H, x1 / W, y1 / H) for x0, y0, x1, y1 in segs]
    longv = [s for s in norm if abs(s[0] - s[2]) < 0.002 and abs(s[1] - s[3]) > 0.6]
    longh = [s for s in norm if abs(s[1] - s[3]) < 0.002 and abs(s[0] - s[2]) > 0.6]
    right = min([s[0] for s in longv if s[0] > max(v["a"][2] for v in vs) + 0.005] or [1.0])
    top = max([s[1] for s in longh if s[1] < min(v["a"][1] for v in vs) - 0.02] or [0.0])
    out = []
    left = max([s[0] for s in longv if s[0] < min(v["a"][0] for v in vs) - 0.02] or [0.0])
    for v in vs:
        bottom = v["a"][3] + 0.005
        row = [u for u in vs if u is not v and abs(u["a"][3] - v["a"][3]) <= ROW_TOL]
        # a view's cell starts just left of its title (its number bubble), or at the frame when it is first on its row
        x0 = v["a"][0] - 0.02 if any(u["a"][0] < v["a"][0] for u in row) else left
        x1 = min([u["a"][0] - 0.02 for u in row if u["a"][0] > v["a"][0]] or [right])
        above = [u for u in vs if u is not v and u["a"][3] < v["a"][1] - 0.005 and u["a"][0] < x1 and u["a"][2] > x0]
        y0 = max([u["a"][3] + 0.005 for u in above] or [top])
        inner = [s for s in norm if max(abs(s[0] - s[2]), abs(s[1] - s[3])) < 0.5
                 and x0 <= (s[0] + s[2]) / 2 <= x1 and y0 <= (s[1] + s[3]) / 2 <= bottom]
        if len(inner) < 20:
            return None                       # no drawing above the title: not a view this can box
        # the drawing in the cell, kept inside the cell
        bx = [max(x0, min([min(s[0], s[2]) for s in inner] + [v["a"][0]]) - 0.004),
              max(y0, min([min(s[1], s[3]) for s in inner]) - 0.004),
              min(x1, max([max(s[0], s[2]) for s in inner] + [v["a"][2]]) + 0.004),
              min(bottom, max([max(s[1], s[3]) for s in inner] + [v["a"][3]]) + 0.004)]
        if bx[2] - bx[0] < VIEW_MIN or bx[3] - bx[1] < VIEW_MIN:
            return None
        out.append({"label": v["label"], "title": v["title"], "bounds_norm": [round(c, 5) for c in bx]})
    for i, a in enumerate(out):
        for b in out[i + 1:]:
            A, B = a["bounds_norm"], b["bounds_norm"]
            if A[0] < B[2] and B[0] < A[2] and A[1] < B[3] and B[1] < A[3]:
                return None                   # two views' boxes overlap: which scale a point is at is not certain
    return out


# ── the dimension strings, measured ─────────────────────────────────────────────────────────────────────────────────
def _feet(m) -> float:
    ft, inch = int(m.group(1)), int(m.group(2))
    frac = int(m.group(3)) / int(m.group(4)) if m.group(3) and m.group(4) and int(m.group(4)) else 0.0
    return ft + (inch + frac) / 12.0


def dimension_strings(lines: list[dict], W: float, H: float) -> list[dict]:
    """[{feet, box (points), horizontal}] for each line that is one dimension string (a note with a dimension in its
    sentence is not one)."""
    out = []
    for ln in lines:
        t = ln["text"].strip()
        if "=" in t or len(t) > 18:
            continue
        ms = list(FT_IN.finditer(t))
        if len(ms) != 1:
            continue
        f = _feet(ms[0])
        if f < DIM_MIN_FT or f > 400:
            continue
        b = ln["bbox"]
        box = (b[0] * W, b[1] * H, b[2] * W, b[3] * H)
        w, h = box[2] - box[0], box[3] - box[1]
        out.append({"feet": f, "box": box, "horizontal": w >= h})
        if len(out) >= DIM_MAX:
            break
    return out


class _Grid:
    """Segments bucketed by position for the stops near one string."""

    def __init__(self, segs: list[tuple], cell: float = 48.0):
        self.cell, self.cells = cell, {}
        for s in segs:
            x0, y0, x1, y1 = s
            for gx in range(int(min(x0, x1) // cell), int(max(x0, x1) // cell) + 1):
                for gy in range(int(min(y0, y1) // cell), int(max(y0, y1) // cell) + 1):
                    self.cells.setdefault((gx, gy), []).append(s)

    def near(self, x0, y0, x1, y1):
        c = self.cell
        seen, out = set(), []
        for gx in range(int(x0 // c), int(x1 // c) + 1):
            for gy in range(int(y0 // c), int(y1 // c) + 1):
                for s in self.cells.get((gx, gy), ()):
                    if id(s) not in seen:
                        seen.add(id(s))
                        out.append(s)
        return out


def _lengths(grid: _Grid, d: dict) -> list[float]:
    """The lengths of the dimension lines a string may label: segments along its axis, in the band just beside it, that
    run under (or over) its centre. A stroked string's own glyph strokes are shorter than DIM_LINE_MIN and left out."""
    x0, y0, x1, y1 = d["box"]
    if not d["horizontal"]:
        x0, y0, x1, y1 = y0, x0, y1, x1
    th = max(y1 - y0, 2.0)
    band = (y0 - 1.5 * th, y1 + 1.5 * th)
    cx = (x0 + x1) / 2
    reach = 2000.0
    q = (x0 - 8, band[0], x1 + 8, band[1]) if d["horizontal"] else (band[0], x0 - 8, band[1], x1 + 8)
    rows: dict[float, list] = {}
    for s in grid.near(*q):
        ax0, ay0, ax1, ay1 = s if d["horizontal"] else (s[1], s[0], s[3], s[2])
        if abs(ay1 - ay0) > 0.3 or not (band[0] <= ay0 <= band[1]):
            continue
        rows.setdefault(round(ay0 * 2) / 2, []).append((min(ax0, ax1), max(ax0, ax1)))
    out = []
    gap = (x1 - x0) + 8.0          # a dimension line broken around its own string
    for pieces in rows.values():
        pieces.sort()
        runs = [list(pieces[0])]
        for lo, hi in pieces[1:]:
            if lo <= runs[-1][1] + gap:
                runs[-1][1] = max(runs[-1][1], hi)
            else:
                runs.append([lo, hi])
        for lo, hi in pieces + [tuple(r) for r in runs if r not in pieces]:
            if hi - lo >= DIM_LINE_MIN and lo - 2 <= cx <= hi + 2 and hi - lo <= reach:
                out.append(hi - lo)
    return out


def dimension_vote(lines: list[dict], segs: list[tuple], W: float, H: float, candidates: list[str] | None = None) -> dict:
    """How many dimension strings each standard architectural scale measures: {"counts": {label: n}, "read": n,
    "winner": label | None, "agree": "29 of 50 dimension lines agree"}. A string is measured at a scale when a dimension
    line beside it is its length at that scale (DIM_TOL_REL). A winner needs VOTE_MIN strings, VOTE_SHARE of those read
    and VOTE_MARGIN times the runner-up."""
    import scale_labels
    labels = candidates or [lab for _inch, lab in scale_labels.ARCH]
    counts = {lab: 0 for lab in labels}
    fpp = {lab: scale_labels.SCALES[lab] for lab in labels if lab in scale_labels.SCALES}     # feet per point
    dims = dimension_strings(lines, W, H) if fpp else []
    if not dims or not segs or not fpp:
        return {"counts": counts, "read": 0, "winner": None}
    grid = _Grid(segs)
    read = 0
    for d in dims:
        lens = _lengths(grid, d)
        if not lens:
            continue
        read += 1
        for lab, f in fpp.items():
            L = d["feet"] / f
            tol = max(DIM_TOL_PT, DIM_TOL_REL * L)
            counts[lab] += any(abs(x - L) <= tol for x in lens)
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    top, n = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0
    winner = top if n >= VOTE_MIN and n >= VOTE_SHARE * read and n >= VOTE_MARGIN * max(second, 0.34) else None
    return {"counts": counts, "read": read, "winner": winner,
            **({"agree": f"{n} of {read} dimension lines agree"} if winner else {})}


# ── AI Vision scale parsing ──────────────────────────────────────────────────────────────────────────────────────────
_VISION_SCALE_PROMPT = """Analyze this construction / architectural / structural / MEP drawing sheet image.
Read ALL printed drawing scale(s) from the title block (e.g. SCALE, SKALA) AND from every plan/section/elevation/detail view title in ANY language (including AutoCAD SHX vector text, rotated text, or scanned pages).

Return ONLY a valid JSON object with this exact shape:
{
  "scale": "Primary plan drawing scale (e.g. '1:100', '1:50', '1/4\\" = 1\\'-0\\"', '1\\" = 20\\'', 'NTS') or null",
  "scale_where": "Short note of where it was read (e.g. 'title block (SKALA 1:100)' or 'view title (DENAH PONDASI 1:100)') or null",
  "is_not_to_scale": false,
  "scale_views": [
    {"title": "View title", "scale": "1:100", "is_plan": true, "bbox": [x0, y0, x1, y1]}
  ]
}

Rules:
- For "scale": return the primary plan scale cleanly (e.g. "1:50", "1:100", "1:150", "1:200", '1/4" = 1\\'-0"', '1/8" = 1\\'-0"', '1" = 20\\'').
- If the title block says "AS NOTED" / "SESUAI GAMBAR" / "TERLAMPIR" / "VARIES", prefer the main plan view title scale (e.g. "DENAH LANTAI 1 SKALA 1:100") as "scale".
- Separate metric architectural/structural drawing scales (`1:50`, `1:100`, `1:150`, `1:200`) from pipe/roof slope ratios (`1:100` drainage fall, `i = 1:100`, `1:12` ramp/roof slope, `2%` fall) and detail mini-scales / key-plan mini-scales — IGNORE slope ratios and detail callout scales when setting the sheet's drawing scale.
- If multiple views on the sheet use DIFFERENT scales, return each view in "scale_views" with normalized [x0, y0, x1, y1] coordinates in [0.0, 1.0] (top-left origin) and set "scale" to null unless one main plan scale applies to the whole sheet.
- Set "is_not_to_scale": true and "scale": "NTS" when the sheet says NOT TO SCALE / NTS / TANPA SKALA or is a cover/drawing-list/notes/schedule sheet with no scaled drawing view.
"""


def vision_scale_enabled() -> bool:
    """True unless OTP_VISION_SCALE disables it, whenever an AI Vision model (Claude/Gemini) is signed in."""
    if os.environ.get(VISION_SCALE_ENV, "").strip().lower() in _DISABLED_VALUES:
        return False
    try:
        import ai_features
        return bool(ai_features.vision_available())
    except Exception:  # noqa: BLE001
        return False


def _clamp_vision_box(box) -> list[float] | None:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        vals = [float(v) for v in box]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in vals):
        return None
    mx = max(abs(v) for v in vals)
    if 1.0 < mx <= 100.0:
        vals = [v / 100.0 for v in vals]
    elif 100.0 < mx <= 1000.0:
        vals = [v / 1000.0 for v in vals]
    x0 = max(0.0, min(1.0, min(vals[0], vals[2])))
    y0 = max(0.0, min(1.0, min(vals[1], vals[3])))
    x1 = max(0.0, min(1.0, max(vals[0], vals[2])))
    y1 = max(0.0, min(1.0, max(vals[1], vals[3])))
    if x1 - x0 < 0.03 or y1 - y0 < 0.03:
        return None
    return [round(x0, 5), round(y0, 5), round(x1, 5), round(y1, 5)]


def vision_parse_scale(project_id: str, sheet_id: str) -> dict | None:
    """Parse a sheet's scale via AI Vision (reusing plan_index_vision_cache or vision_scale_cache when available)."""
    import ai_features
    import durable
    import local_plan_indexer as lpi
    import pdfdoc
    import scale_labels
    import scale_reads
    import store

    try:
        path, page_no = _source(project_id, sheet_id)
        if path.suffix.lower() == ".cad":
            return None
        if not path.is_file():
            return None
        project_dir = store.PROJECTS_DIR / project_id
        sha = scale_reads._sha(project_id, sheet_id) or lpi._file_sha256(path)
        p_1based = page_no + 1

        idx_cache = project_dir / "index" / lpi.VISION_CACHE_DIRNAME / f"{sha}_p{p_1based}.v{lpi.VISION_CACHE_VERSION}.json"
        scale_cache = project_dir / "index" / lpi.VISION_SCALE_CACHE_DIRNAME / f"{sha}_p{p_1based}.v1.json"
        for cpath in (idx_cache, scale_cache):
            if cpath.is_file():
                try:
                    cached = json.loads(cpath.read_text(encoding="utf-8"))
                    if isinstance(cached, dict) and (
                        "scale" in cached or "scale_views" in cached or "is_not_to_scale" in cached
                    ):
                        return cached
                except (OSError, ValueError):
                    pass

        if not vision_scale_enabled():
            return None

        w, h = pdfdoc.page_size(path, p_1based)
        long_edge = max(1.0, float(w), float(h))
        render_scale = min(2.0, max(0.75, 1800.0 / long_edge))
        png = pdfdoc.render_png(path, page=p_1based, scale=render_scale)
        raw = ai_features.vision_json("scale_read", png, "image/png", _VISION_SCALE_PROMPT, max_tokens=1024)
        if not isinstance(raw, dict):
            return None

        out = {
            "version": 1,
            "sheet_id": sheet_id,
            "scale": str(raw.get("scale") or "").strip() or None,
            "scale_where": str(raw.get("scale_where") or "").strip() or None,
            "is_not_to_scale": bool(raw.get("is_not_to_scale")),
            "scale_views": raw.get("scale_views") if isinstance(raw.get("scale_views"), list) else [],
        }
        try:
            scale_cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = scale_cache.with_name(f".{scale_cache.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            durable.replace_with_retry(tmp, scale_cache)
        except OSError:
            log.debug("vision scale cache write skipped for %s %s", project_id, sheet_id, exc_info=True)

        canon_lbl, canon_upp = scale_labels.vision_scale_upp(out.get("scale"))
        if canon_lbl and canon_upp:
            where = out.get("scale_where") or ""
            scale_reads.remember(
                project_id,
                sheet_id,
                {
                    "label": canon_lbl,
                    "source": "ai_vision",
                    "why": f"AI Vision read {canon_lbl}" + (f" from {where}" if where else " from sheet image"),
                    "where": where,
                    "view_title": where,
                    "ft_per_pt": canon_upp * scale_labels.PX_PER_PT,
                    "upp": canon_upp,
                    "dims": {"measured": 0, "agree": 0},
                    "verified": False,
                    "printed": True,
                    "ai": True,
                },
                indexed=False,
            )
        return out
    except Exception:  # noqa: BLE001 - never crash scaling on a vision failure
        log.warning("AI Vision scale parse failed for %s %s", project_id, sheet_id, exc_info=True)
        return None


def _decide_from_vision(
    vdata: dict,
    lines: list[dict],
    segs: list[tuple] | None,
    W: float,
    H: float,
) -> dict | None:
    """Turn an AI Vision / drawing-index scale payload into an auto_scale decide() verdict."""
    import scale_labels

    if not isinstance(vdata, dict):
        return None
    is_ai_vision = vdata.get("source") != "drawing_index"
    norm_views: list[dict] = []
    for sv in vdata.get("scale_views") or vdata.get("views") or []:
        if not isinstance(sv, dict):
            continue
        sv_lbl, sv_upp = scale_labels.vision_scale_upp(sv.get("scale") or sv.get("label"))
        if not sv_lbl or not sv_upp:
            continue
        title_s = str(sv.get("title") or "").strip()
        box = _clamp_vision_box(sv.get("bounds_norm") or sv.get("bbox"))
        is_plan = bool(sv.get("is_plan")) or (
            bool(title_s)
            and bool(scale_labels.PLAN_TITLE.search(title_s))
            and not scale_labels.NOT_PLAN.search(title_s)
        )
        norm_views.append({
            "label": sv_lbl,
            "upp": sv_upp,
            "title": title_s,
            "is_plan": is_plan,
            **({"bounds_norm": box} if box else {}),
        })

    raw_scale = vdata.get("scale") or vdata.get("label")
    canon_label, canon_upp = scale_labels.vision_scale_upp(raw_scale)
    is_nts = bool(vdata.get("is_not_to_scale")) or scale_labels.is_nts_text(raw_scale)

    if is_nts and not norm_views and not canon_label:
        return {
            "decision": "ask",
            "reason": "nts",
            "choices": [],
            "ai_vision": is_ai_vision,
            "why": "AI Vision read NOT TO SCALE",
        }

    distinct_view_labels = list(dict.fromkeys(v["label"] for v in norm_views))
    seen_ch, choices = set(), []
    for v in sorted(norm_views, key=lambda item: (not item["is_plan"], item["label"])):
        k = (v["label"], v["title"])
        if k not in seen_ch:
            seen_ch.add(k)
            choices.append({"label": v["label"], "title": v["title"]})

    if len(distinct_view_labels) > 1:
        if all(v.get("bounds_norm") for v in norm_views):
            boxed = [
                {"label": v["label"], "title": v["title"], "bounds_norm": v["bounds_norm"]}
                for v in norm_views
            ]
            overlaps = any(
                a["bounds_norm"][0] < b["bounds_norm"][2]
                and b["bounds_norm"][0] < a["bounds_norm"][2]
                and a["bounds_norm"][1] < b["bounds_norm"][3]
                and b["bounds_norm"][1] < a["bounds_norm"][3]
                for i, a in enumerate(boxed)
                for b in boxed[i + 1 :]
            )
            if not overlaps:
                from agent_runtime.calibration import regions_supported

                plain = [
                    {
                        "schema_version": "opentakeoff.calibration_region.v1",
                        "id": f"vision-{i + 1}",
                        "bounds_norm": v["bounds_norm"],
                        "units_per_px": norm_views[i]["upp"],
                        "confirmed": True,
                    }
                    for i, v in enumerate(boxed)
                ]
                if regions_supported(plain):
                    return {
                        "decision": "ask",
                        "reason": "views",
                        "choices": choices,
                        "views": boxed,
                        "ai_vision": is_ai_vision,
                        "why": f"AI Vision read {len(distinct_view_labels)} scales across {len(boxed)} views",
                    }
        return {
            "decision": "ask",
            "reason": "several",
            "choices": choices,
            "ai_vision": is_ai_vision,
            "why": f"AI Vision read {len(distinct_view_labels)} scales across views",
        }

    if not canon_label and len(distinct_view_labels) == 1:
        canon_label = norm_views[0]["label"]
        canon_upp = norm_views[0]["upp"]

    if not canon_label or not canon_upp:
        return None

    where = str(vdata.get("scale_where") or vdata.get("where") or "").strip()
    view_title = str(vdata.get("view_title") or (norm_views[0]["title"] if len(norm_views) == 1 else "") or "").strip()
    signals = ["AI Vision"] if is_ai_vision else ["drawing index"]
    agree = ""
    if segs is not None and lines and canon_label in scale_labels.SCALES:
        vote = dimension_vote(lines, segs, W, H)
        if vote.get("winner"):
            if vote["winner"] != canon_label:
                return {
                    "decision": "ask",
                    "reason": "conflict",
                    "choices": [{"label": canon_label, "title": view_title or where}, {"label": vote["winner"], "title": "measured from the dimensions"}],
                    "ai_vision": is_ai_vision,
                    "why": f"AI Vision read {canon_label} but dimensions measure {vote['winner']}",
                    "vote": vote,
                }
            signals.append("dimension strings")
            agree = vote.get("agree", "")

    single_choice = [{"label": canon_label, "title": view_title or where}]
    why_prefix = (f"AI Vision read {canon_label}" + (f" from {where}" if where else " from sheet image")) if is_ai_vision else (
        f"read from drawing index ({canon_label})"
    )
    return {
        "decision": "apply",
        "label": canon_label,
        "units_per_px": canon_upp,
        "title": view_title,
        "as_noted": False,
        "signals": signals,
        "single_source": len(signals) < 2,
        "agree": agree,
        "choices": choices or single_choice,
        "ai_vision": is_ai_vision,
        "where": where,
        "why": why_prefix + (f"; {agree}" if agree else ""),
    }


# ── the decision ────────────────────────────────────────────────────────────────────────────────────────────────────
def decide_from(lines: list[dict], segs: list[tuple] | None, W: float, H: float, indexer_read: dict | None = None) -> dict:
    """The decision for one sheet from its lines and segments (pure: the tests and the accuracy run call it)."""
    import scale_labels
    found = notes(lines)
    labels = list(dict.fromkeys(n["label"] for n in found))
    texts = " ".join(ln["text"] for ln in lines)
    as_noted = bool(AS_NOTED.search(texts))
    plan_labels = list(dict.fromkeys(n["label"] for n in found if n["plan"]))

    def views(rows):
        seen, out = set(), []
        for n in rows:
            key = (n["label"], n["title"])
            if key not in seen:
                seen.add(key)
                out.append({"label": n["label"], "title": n["title"]})
        return out

    choices = views(sorted(found, key=lambda n: (not n["plan"], n["label"])))
    if not labels:
        nts = scale_labels.is_nts_text(texts)
        return {"decision": "ask", "reason": "nts" if nts else "none", "choices": [],
                "why": "marked NOT TO SCALE" if nts else "no printed scale"}
    if len(labels) > 1:
        # several scales on one sheet (a plan at 1/8", an enlarged plan at 1/4", details at 1-1/2"): never one value for
        # the whole sheet. Each view keeps its own printed scale in its own box; a person confirms the boxes in one click
        # (owner 2026-12-05). Unboxable -> the person picks per view.
        boxes = view_boxes(found, segs, W, H) if segs is not None else None
        why = (f"{len(labels)} scales printed on one sheet" + (" (AS NOTED)" if as_noted else ""))
        if boxes:
            return {"decision": "ask", "reason": "views", "choices": choices, "views": boxes,
                    "why": why + f"; {len(boxes)} views boxed, each at its own scale"}
        return {"decision": "ask", "reason": "several", "choices": choices, "why": why + "; views not boxed"}
    # the candidate: the sheet's only scale
    if len(plan_labels) == 1:
        label = plan_labels[0]
        title = next(n["title"] for n in found if n["plan"] and n["label"] == label)
    elif not plan_labels and len(labels) == 1:
        label, title = labels[0], next((n["title"] for n in found if n["title"]), "")
    elif segs is not None and not plan_labels:
        # several scales and no plan title: the one the dimensions measure, when it is printed here (a plan at 1/8" with
        # a 1/2" detail beside it, its title not read as one)
        vote = dimension_vote(lines, segs, W, H)
        if vote.get("winner") not in labels:
            return {"decision": "ask", "reason": "several", "choices": choices, "vote": vote,
                    "why": f"{len(labels)} scales printed and none under a plan title" + (" (AS NOTED)" if as_noted else "")}
        label, title = vote["winner"], next((n["title"] for n in found if n["label"] == vote["winner"] and n["title"]), "")
    else:
        return {"decision": "ask", "reason": "several", "choices": choices,
                "why": (f"{len(plan_labels)} plan views at different scales" if len(plan_labels) > 1 else
                        f"{len(labels)} scales printed and none under a plan title") + (" (AS NOTED)" if as_noted else "")}
    single_scale = len(labels) == 1
    vote = dimension_vote(lines, segs or [], W, H) if segs is not None else {"winner": None, "read": 0, "counts": {}}
    signals = ["printed note"]
    agree = ""
    if vote.get("winner"):
        if vote["winner"] != label:
            return {"decision": "ask", "reason": "conflict", "choices": choices + [{"label": vote["winner"], "title": "measured from the dimensions"}],
                    "why": f"the note says {label} but the dimensions measure {vote['winner']}", "vote": vote}
        signals.append("dimension strings")
        agree = vote.get("agree", "")
    if indexer_read and indexer_read.get("verified") and indexer_read.get("label") == label and len(signals) == 1:
        signals.append("the Plan Indexer's dimension check")
    if indexer_read and indexer_read.get("verified") and indexer_read.get("label") not in (None, label):
        return {"decision": "ask", "reason": "conflict", "choices": choices,
                "why": f"the note says {label} but the Plan Indexer measured {indexer_read.get('label')}"}
    if len(signals) < 2 and not (single_scale and any(n["plan"] for n in found)):
        # one signal and the sheet prints other scales too: not sure enough to apply by itself
        return {"decision": "ask", "reason": "unchecked", "choices": choices,
                "why": f"{len(labels)} scales printed; {label} under the plan title, but no dimension string confirms it"}
    upp = scale_labels.label_upp(label)
    return {"decision": "apply", "label": label, "units_per_px": upp, "title": title, "as_noted": as_noted,
            "signals": signals, "single_source": len(signals) < 2, "agree": agree, "choices": choices,
            "why": ("read from the view title " + repr(title) if title else "the sheet's only printed scale")
                   + (f"; {agree}" if agree else "; single source (no dimension string checked it)" if len(signals) < 2 else
                      f"; checked by {signals[1]}")}


VIA_CAD = "auto_cad"
ORIGIN_CAD_SAID = "auto (CAD geometry)"
VIA_CAD_VISION = "auto_cad_vision"
ORIGIN_CAD_VISION_SAID = "auto (CAD + AI Vision)"


def _cad_sheet_meta(project_id: str, sheet_id: str) -> dict | None:
    """Return sibling .cad_meta.json page metadata when this sheet originated from a DWG/DXF."""
    try:
        import store
        from canvas_export import _parse_key
        fname, page_no = _parse_key(sheet_id)
        meta_path = store.cad_meta_path(project_id, fname)
        if meta_path is None or not meta_path.is_file():
            return None
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
        sheets = payload.get("sheets") or []
        if 0 <= page_no < len(sheets) and isinstance(sheets[page_no], dict):
            return sheets[page_no]
    except Exception:  # noqa: BLE001
        return None
    return None


_CAD_UNIT_MISMATCH_FACTORS = (25.4, 10.0, 100.0, 1000.0, 1.0 / 25.4, 1.0 / 10.0, 1.0 / 100.0, 1.0 / 1000.0)


def _unit_mismatch_factor(cad_upp: float, ref_upp: float, tol: float = 0.06) -> float | None:
    """Return the unit-conversion factor if ``cad_upp / ref_upp`` matches a known CAD unit mismatch (e.g. 25.4x in-vs-mm)."""
    if cad_upp <= 0 or ref_upp <= 0:
        return None
    ratio = cad_upp / ref_upp
    for factor in _CAD_UNIT_MISMATCH_FACTORS:
        if abs(ratio - factor) / factor <= tol:
            return factor
    return None


def _decide_with_cad_meta(
    cad_meta: dict,
    vision_data: dict | None,
    lines: list[dict],
    segs: list[tuple] | None,
    W: float,
    H: float,
) -> dict | None:
    cad_upp = cad_meta.get("units_per_px")
    conf = str(cad_meta.get("confidence") or "low")
    if not isinstance(cad_upp, (int, float)) or cad_upp <= 0 or conf not in ("high", "medium"):
        return None
    cad_upp = float(cad_upp)
    cad_lbl = str(cad_meta.get("cad_scale_label") or "").strip()

    if isinstance(vision_data, dict):
        vd = _decide_from_vision(vision_data, lines, segs, W, H)
        if vd is not None:
            if vd.get("reason") in ("views", "several"):
                return vd
            if vd.get("decision") == "apply" and isinstance(vd.get("units_per_px"), (int, float)) and vd["units_per_px"] > 0:
                v_upp = float(vd["units_per_px"])
                rel_diff = abs(v_upp - cad_upp) / max(1e-9, cad_upp)
                if rel_diff <= 0.08:
                    lbl = cad_lbl or vd.get("label") or "CAD 1:1"
                    where = vd.get("where") or cad_meta.get("layout") or "CAD + AI Vision"
                    return {
                        "decision": "apply",
                        "label": lbl,
                        "units_per_px": cad_upp,
                        "title": vd.get("title") or cad_meta.get("sheet_title") or "",
                        "as_noted": False,
                        "signals": ["CAD geometry", "AI Vision"],
                        "single_source": False,
                        "agree": f"CAD geometry matches Vision ({lbl})",
                        "choices": [{"label": lbl, "title": str(where)}],
                        "ai_vision": True,
                        "cad_geometry": True,
                        "where": str(where),
                        "why": f"Exact CAD geometry calibrated at {lbl} and verified with AI Vision",
                    }
                factor = _unit_mismatch_factor(cad_upp, v_upp)
                if factor is not None:
                    fixed_upp = cad_upp / factor
                    lbl = str(vd.get("label") or cad_lbl or "CAD 1:1")
                    where = vd.get("where") or cad_meta.get("layout") or "CAD + AI Vision"
                    return {
                        "decision": "apply",
                        "label": lbl,
                        "units_per_px": fixed_upp,
                        "title": vd.get("title") or cad_meta.get("sheet_title") or "",
                        "as_noted": False,
                        "signals": ["CAD geometry (unit-corrected)", "AI Vision"],
                        "single_source": False,
                        "agree": f"CAD geometry corrected by {factor:g}x to match AI Vision ({lbl})",
                        "choices": [{"label": lbl, "title": str(where)}],
                        "ai_vision": True,
                        "cad_geometry": True,
                        "where": str(where),
                        "why": f"CAD geometry unit-corrected ({factor:g}x) to match AI Vision ({lbl})",
                    }
                if cad_meta.get("split_mode") in ("model_frames", "model_single") and conf == "high":
                    ratio = v_upp / cad_upp
                    valid_unit_factors = (0.001, 0.01, 0.1, 1.0 / 25.4, 1.0 / 12.0, 10.0, 12.0, 25.4, 100.0, 1000.0)
                    if not any(abs(ratio - f) / f <= 0.15 for f in valid_unit_factors):
                        lbl = cad_lbl or "CAD 1:1"
                        layout_name = str(cad_meta.get("layout") or "CAD")
                        v_lbl = str(vd.get("label") or "").strip()
                        return {
                            "decision": "apply",
                            "label": lbl,
                            "units_per_px": cad_upp,
                            "title": vd.get("title") or str(cad_meta.get("sheet_title") or ""),
                            "as_noted": False,
                            "signals": ["CAD geometry"],
                            "single_source": True,
                            "agree": "",
                            "choices": [{"label": lbl, "title": layout_name}],
                            "ai_vision": False,
                            "cad_geometry": True,
                            "where": f"CAD {cad_meta.get('split_mode') or 'geometry'} ({cad_meta.get('insunits') or 'units'})",
                            "why": (
                                f"Exact CAD geometry scale {lbl} from {layout_name} preserved "
                                f"(ignored non-unit-factor AI Vision ratio {ratio:.2f}x"
                                + (f" for {v_lbl}" if v_lbl else "")
                                + ")"
                            ),
                        }
                return vd

    if lines:
        local_d = decide_from(lines, segs, W, H, None)
        if local_d.get("reason") == "nts":
            return local_d
        if local_d.get("decision") == "apply" and isinstance(local_d.get("units_per_px"), (int, float)) and local_d["units_per_px"] > 0:
            l_upp = float(local_d["units_per_px"])
            factor = _unit_mismatch_factor(cad_upp, l_upp)
            if factor is not None:
                fixed_upp = cad_upp / factor
                lbl = str(local_d.get("label") or cad_lbl or "CAD 1:1")
                layout_name = str(cad_meta.get("layout") or "CAD")
                return {
                    "decision": "apply",
                    "label": lbl,
                    "units_per_px": fixed_upp,
                    "title": local_d.get("title") or str(cad_meta.get("sheet_title") or ""),
                    "as_noted": False,
                    "signals": ["CAD geometry (unit-corrected)", "printed note"],
                    "single_source": False,
                    "agree": f"CAD geometry corrected by {factor:g}x to match printed scale ({lbl})",
                    "choices": [{"label": lbl, "title": layout_name}],
                    "ai_vision": False,
                    "cad_geometry": True,
                    "where": f"CAD {cad_meta.get('split_mode') or 'geometry'} (unit-corrected)",
                    "why": f"CAD geometry unit-corrected ({factor:g}x) to match printed scale {lbl}",
                }

    if conf == "high":
        lbl = cad_lbl or "CAD 1:1"
        layout_name = str(cad_meta.get("layout") or "CAD")
        return {
            "decision": "apply",
            "label": lbl,
            "units_per_px": cad_upp,
            "title": str(cad_meta.get("sheet_title") or ""),
            "as_noted": False,
            "signals": ["CAD geometry"],
            "single_source": True,
            "agree": "",
            "choices": [{"label": lbl, "title": layout_name}],
            "ai_vision": False,
            "cad_geometry": True,
            "where": f"CAD {cad_meta.get('split_mode') or 'geometry'} ({cad_meta.get('insunits') or 'units'})",
            "why": f"Exact CAD geometry scale {lbl} from {layout_name}",
        }
    return None


def decide(project_id: str, sheet_id: str) -> dict:
    """decide_from for a sheet of the project, combining CAD geometry + AI Vision when available."""
    lines, W, H = [], 0.0, 0.0
    lines_error = False
    try:
        lines, W, H = page_lines(project_id, sheet_id)
    except Exception:  # noqa: BLE001 - unread locally: AI Vision can still read the rendered sheet
        log.debug("auto scale: lines unread for %s %s", project_id, sheet_id, exc_info=True)
        lines_error = True
    segs = None
    if any(scale_labels_in(ln["text"]) for ln in lines):
        try:
            path, page_no = _source(project_id, sheet_id)
            segs, _w, _h = segments(path, page_no)
        except Exception:  # noqa: BLE001 - no geometry: one signal only
            log.debug("auto scale: drawings unread for %s %s", project_id, sheet_id, exc_info=True)
    read = None
    try:
        import scale_reads
        _found, read = scale_reads.lookup(project_id, sheet_id)
    except Exception:  # noqa: BLE001
        read = None

    cad_meta = _cad_sheet_meta(project_id, sheet_id)
    vdata = read if isinstance(read, dict) and read.get("source") in ("ai_vision", "drawing_index") else None
    if cad_meta is not None:
        if vdata is None and vision_scale_enabled():
            vdata = vision_parse_scale(project_id, sheet_id)
        cad_d = _decide_with_cad_meta(cad_meta, vdata, lines, segs, W, H)
        if cad_d is not None:
            return cad_d

    local_read = read if isinstance(read, dict) and not read.get("ai") and read.get("source") != "drawing_index" else None
    local_d = (
        decide_from(lines, segs, W, H, local_read)
        if not lines_error
        else {"decision": "ask", "reason": "unread", "choices": [], "why": "the sheet's text could not be read"}
    )
    if local_d.get("decision") == "apply":
        return local_d
    if isinstance(read, dict) and read.get("source") in ("ai_vision", "drawing_index"):
        vd = _decide_from_vision(read, lines, segs, W, H)
        if vd is not None:
            return vd
    if vision_scale_enabled():
        vdata = vision_parse_scale(project_id, sheet_id)
        if isinstance(vdata, dict):
            vd = _decide_from_vision(vdata, lines, segs, W, H)
            if vd is not None:
                return vd
    return local_d


def scale_labels_in(text: str) -> list[str]:
    import scale_labels
    return scale_labels.scales_in(text)


def said(label: str, sheet: str, d: dict) -> str:
    """Human-readable provenance for an auto-applied scale."""
    if d.get("cad_geometry") and d.get("ai_vision"):
        where = str(d.get("where") or d.get("title") or sheet).strip()
        return f"Scale {label} set from exact CAD geometry + AI Vision ({where})"
    if d.get("cad_geometry"):
        where = str(d.get("where") or d.get("title") or sheet).strip()
        return f"Scale {label} set from exact CAD geometry ({where})"
    if d.get("ai_vision"):
        where = str(d.get("where") or d.get("title") or "").strip()
        tail = f" ({d['agree']})" if d.get("agree") else ""
        if where:
            return f"Scale {label} set by AI Vision ({where}){tail}"
        return f"Scale {label} set by AI Vision from {sheet}{tail}"
    where = f"{sheet}'s view title ({d['title']})" if d.get("title") else f"{sheet}'s scale note"
    tail = f", {d['agree']}" if d.get("agree") else (", single source: no dimension string checked it" if d.get("single_source") else "")
    return f"Scale {label} read from {where}{tail}"


def _origin_of(entry: dict | None) -> dict:
    o = (entry or {}).get("scale_origin")
    return o if isinstance(o, dict) else {}


def heal_stale_cad_scales(project_id: str, doc: dict) -> list[str]:
    """Idempotently heal stale 25.4x (or 10x/100x/1000x) assistant auto_cad / auto_cad_vision scales in `doc`
    in place, and clear bogus single-source auto_cad scales on N.T.S. sheets with no shapes.
    Strictly never touches human-set scales or manual calibrations."""
    if not isinstance(doc, dict):
        return []
    sheets = doc.get("sheets")
    if not isinstance(sheets, list) or not sheets:
        return []
    import scale_labels
    import scale_reads

    sheets_with_shapes = {
        str(sh.get("sheet_id") or "").removesuffix("#1")
        for sh in (doc.get("shapes") or [])
        if isinstance(sh, dict) and sh.get("sheet_id")
    }
    healed: list[str] = []
    for entry in sheets:
        if not isinstance(entry, dict):
            continue
        sid = str(entry.get("sheet_id") or "").strip()
        if not sid:
            continue
        so = _origin_of(entry)
        if so.get("actor") != "assistant" or so.get("via") not in (VIA_CAD, VIA_CAD_VISION):
            continue
        stored_upp = entry.get("units_per_px")
        if not isinstance(stored_upp, (int, float)) or stored_upp <= 0:
            continue
        stored_upp = float(stored_upp)

        sr = None
        try:
            got_sr = scale_reads.lookup(project_id, sid)
            sr = got_sr[1] if isinstance(got_sr, tuple) and len(got_sr) == 2 else got_sr
        except Exception:  # noqa: BLE001
            sr = None

        ref_upp: float | None = None
        ref_lbl: str = ""
        if isinstance(sr, dict) and isinstance(sr.get("upp"), (int, float)) and sr["upp"] > 0 and sr.get("label"):
            ref_upp = float(sr["upp"])
            ref_lbl = str(sr["label"])
        else:
            sel_lbl = str(so.get("selected_label") or "").strip()
            if sel_lbl:
                try:
                    lu = scale_labels.label_upp(sel_lbl)
                    if isinstance(lu, (int, float)) and lu > 0:
                        ref_upp = float(lu)
                        ref_lbl = sel_lbl
                except Exception:  # noqa: BLE001
                    pass

        if ref_upp is not None and ref_lbl:
            factor = _unit_mismatch_factor(stored_upp, ref_upp)
            if factor is not None:
                fixed_upp = round(ref_upp, 10)
                entry["units_per_px"] = fixed_upp
                so["units_per_px"] = fixed_upp
                so["selected_label"] = ref_lbl
                so["healed_unit_factor"] = factor
                entry["scale_origin"] = so
                healed.append(sid)
                continue

        # Case 2: N.T.S. boilerplate sheet wrongly stamped by single-source auto_cad at 25.4x ratio
        is_single_src = bool(
            so.get("single_source")
            or (isinstance(so.get("auto_read"), dict) and so["auto_read"].get("single_source"))
        )
        if (
            so.get("via") == VIA_CAD
            and is_single_src
            and sr is None
            and stored_upp > 1.0
            and sid.removesuffix("#1") not in sheets_with_shapes
        ):
            entry.pop("units_per_px", None)
            entry.pop("scale_origin", None)
            healed.append(sid)

    return healed


def _persist_healed_cad_scales(project_id: str) -> list[str]:
    """Run heal_stale_cad_scales under lock and persist via _write_annotations(server_state=True) if changed."""
    import main
    try:
        with main.project_write_lock(project_id), main._ANN_LOCK:
            doc = main._read_annotations(project_id)
            healed = heal_stale_cad_scales(project_id, doc)
            if healed:
                main._write_annotations(project_id, doc, server_state=True)
            return healed
    except Exception:  # noqa: BLE001
        log.debug("heal_stale_cad_scales persist skipped for %s", project_id, exc_info=True)
        return []


def ensure(project_id: str, sheet_id: str, *, sheet_label: str = "") -> dict | None:
    """Apply the printed / CAD / AI Vision scale to a sheet with none confirmed when decide() says apply.
    A confirmed scale (a person's, the agent's, an earlier auto one) is never overwritten."""
    import main
    sid = sheet_id.removesuffix("#1")
    _persist_healed_cad_scales(project_id)
    with main.project_write_lock(project_id), main._ANN_LOCK:
        cur = next((x for x in main._read_annotations(project_id).get("sheets") or []
                    if isinstance(x, dict) and x.get("sheet_id") in (sid, sid + "#1")), None)
    if cur and cur.get("units_per_px"):
        o = _origin_of(cur)
        if o.get("confirmed", True) is not False:
            return None                       # confirmed (or a person's calibration): kept
        if o.get("actor") not in ("assistant", "agent"):
            return None
    d = decide(project_id, sheet_id)
    if d.get("decision") != "apply":
        return None
    if cur and cur.get("units_per_px") and _origin_of(cur).get("selected_label") not in (None, d["label"]):
        return None                           # an unconfirmed scale of another value: the person's one click decides
    sheet = sheet_label or main._sheet_said_label(project_id, sid)
    is_cad = bool(d.get("cad_geometry"))
    is_vision = bool(d.get("ai_vision"))
    if is_cad and is_vision:
        via = VIA_CAD_VISION
        origin_said = ORIGIN_CAD_VISION_SAID
    elif is_cad:
        via = VIA_CAD
        origin_said = ORIGIN_CAD_SAID
    elif is_vision:
        via = VIA_VISION
        origin_said = ORIGIN_VISION_SAID
    else:
        via = VIA
        origin_said = ORIGIN_SAID
    origin = {"selected_label": d["label"], "units_per_px": d["units_per_px"], "actor": "assistant", "via": via,
              "confirmed": True, "auto": True, "printed": True, "origin": origin_said,
              **({"ai_vision": True} if is_vision else {}),
              **({"cad_geometry": True} if is_cad else {}),
              "auto_read": {"sheet": sheet, "view_title": d.get("title") or "", "where": d.get("where") or "",
                            "signals": d.get("signals") or [], "single_source": bool(d.get("single_source")),
                            "why": d.get("why") or ""}}
    entry, _rev = main._set_sheet_scale(project_id, sid, d["units_per_px"], origin)
    return {"sheet_id": entry["sheet_id"], "label": d["label"], "units_per_px": d["units_per_px"], "confirmed": True,
            "printed": True, "confirmed_by": "assistant", "auto": True, "origin": origin_said,
            **({"ai_vision": True} if is_vision else {}),
            **({"cad_geometry": True} if is_cad else {}),
            "view_title": d.get("title") or "", "where": d.get("where") or "",
            "single_source": bool(d.get("single_source")), "signals": d.get("signals") or [],
            "why": d.get("why") or "", "said": said(d["label"], sheet, d), "source": via}


def apply_views(
    project_id: str,
    sheet_id: str,
    views: list[dict],
    *,
    sheet_label: str = "",
    ai_vision: bool = False,
) -> dict | None:
    """A person's one click on a sheet with several scaled views: each view's own scale in its own box
    (calibration_regions, confirmed by that click)."""
    import main
    import re as _re
    import scale_labels
    sid = sheet_id.removesuffix("#1")
    rows = []
    for i, v in enumerate(views):
        slug = _re.sub(r"[^a-zA-Z0-9]+", "-", v.get("title") or "view").strip("-")[:40] or "view"
        upp = scale_labels.label_upp(v["label"]) or scale_labels.vision_scale_upp(v["label"])[1]
        if not upp:
            return None
        rows.append({"schema_version": "opentakeoff.calibration_region.v1", "id": f"auto-{i + 1}-{slug}",
                     "bounds_norm": list(v["bounds_norm"]), "units_per_px": upp,
                     "confirmed": True, "label": v["label"], "title": v.get("title") or ""})
    from agent_runtime.calibration import regions_supported
    plain = [{k: r[k] for k in ("schema_version", "id", "bounds_norm", "units_per_px", "confirmed")} for r in rows]
    if not regions_supported(plain):
        return None
    main_view = max(views, key=lambda v: (v["bounds_norm"][2] - v["bounds_norm"][0]) * (v["bounds_norm"][3] - v["bounds_norm"][1]))
    sheet = sheet_label or main._sheet_said_label(project_id, sid)
    via = VIA_VISION if ai_vision else VIA
    origin_said = ORIGIN_VISION_SAID if ai_vision else ORIGIN_SAID
    with main.project_write_lock(project_id), main._ANN_LOCK:
        ann = main._read_annotations(project_id)
        entry = next((x for x in ann.setdefault("sheets", []) if isinstance(x, dict) and x.get("sheet_id") in (sid, sid + "#1")), None)
        if entry is not None and (entry.get("calibration_regions") or entry.get("calibration_axes")
                                  or (entry.get("units_per_px") and _origin_of(entry).get("confirmed", True) is not False)):
            return None
        if entry is None:
            entry = {"sheet_id": sid}
            ann["sheets"].append(entry)
        upp = scale_labels.label_upp(main_view["label"]) or scale_labels.vision_scale_upp(main_view["label"])[1]
        entry["units_per_px"] = upp
        entry["calibration_regions"] = plain
        entry["scale_origin"] = {"selected_label": main_view["label"], "units_per_px": upp, "actor": "user", "via": via,
                                 "confirmed": True, "auto": True, "printed": True, "origin": origin_said,
                                 **({"ai_vision": True} if ai_vision else {}),
                                 "views": [{k: r[k] for k in ("id", "label", "title", "bounds_norm")} for r in rows],
                                 "auto_read": {"sheet": sheet, "view_title": main_view.get("title") or "",
                                               "signals": ["AI Vision"] if ai_vision else ["printed notes"],
                                               "single_source": True, "why": f"{len(rows)} views, each at its own scale"},
                                 "ts": main.datetime.now(main.timezone.utc).isoformat()}
        main._write_annotations(project_id, ann)
    listing = "; ".join(f"{r['title']} {r['label']}" for r in rows)
    return {"sheet_id": sid, "label": main_view["label"], "units_per_px": upp, "confirmed": True, "printed": True,
            "auto": True, "origin": origin_said, **({"ai_vision": True} if ai_vision else {}),
            "views": [{k: r[k] for k in ("id", "label", "title", "bounds_norm")} for r in rows],
            "said": f"Scales read from {sheet}'s {len(rows)} view titles, each view at its own: {listing}", "source": via}


def survey(project_id: str, sheet_ids: list[str], *, apply: bool = True, person: bool = False) -> dict:
    """Every sheet of a set at once: {applied, kept, ask, summary}."""
    import main
    import floor_auto
    import scale_reads

    # Pre-warm uncached unscaled sheets concurrently when AI Vision scaling is active.
    if vision_scale_enabled() and len(sheet_ids) > 1:
        to_warm: list[str] = []
        for sid in sheet_ids[:40]:
            try:
                if not floor_auto.scale_missing(project_id, sid):
                    continue
            except Exception:  # noqa: BLE001
                continue
            found, got = scale_reads.lookup(project_id, sid)
            if not (found and isinstance(got, dict) and got.get("label")):
                to_warm.append(sid)
        if len(to_warm) > 1:
            import ai_features
            max_w = ai_features.vision_concurrency(len(to_warm), env_var="OTP_VISION_SCALE_CONCURRENCY")
            with ThreadPoolExecutor(max_workers=max_w, thread_name_prefix="vision-scale") as pool:
                futs = [pool.submit(vision_parse_scale, project_id, sid) for sid in to_warm]
                for fut in as_completed(futs):
                    try:
                        fut.result()
                    except Exception:  # noqa: BLE001
                        pass

    if apply:
        _persist_healed_cad_scales(project_id)
    applied, kept, ask = [], [], []
    for sid in sheet_ids:
        label = main._sheet_said_label(project_id, sid)
        try:
            missing = floor_auto.scale_missing(project_id, sid)
        except Exception:  # noqa: BLE001
            missing = True
        if not missing:
            kept.append({"sheet_id": sid, "sheet": label})
            continue
        got = ensure(project_id, sid, sheet_label=label) if apply else None
        if got:
            applied.append({**got, "sheet": label})
            continue
        d = decide(project_id, sid)
        if d.get("reason") == "views" and apply and person:
            got = apply_views(project_id, sid, d["views"], sheet_label=label, ai_vision=bool(d.get("ai_vision")))
            if got:
                applied.append({**got, "sheet": label})
                continue
        if d.get("decision") == "apply" and not apply:
            applied.append({"sheet_id": sid, "sheet": label, "label": d["label"], "would_apply": True,
                            "said": said(d["label"], label, d), "single_source": bool(d.get("single_source"))})
            continue
        ask.append({"sheet_id": sid, "sheet": label, "reason": d.get("reason"), "why": d.get("why") or "",
                    "choices": d.get("choices") or [], **({"views": d["views"]} if d.get("views") else {})})
    # the sheets a click settles first (views to pick from), then not to scale, then none printed
    order = {"views": 0, "conflict": 0, "several": 1, "unchecked": 2, "nts": 3, "none": 4}
    ask.sort(key=lambda a: order.get(a.get("reason") or "", 5))
    return {"applied": applied, "kept": kept, "ask": ask, "summary": ask_summary(ask)}


def apply_after_index(project_id: str) -> dict:
    """Automatically set scales on every unambiguous sheet right after plan indexing finishes."""
    import plan_index
    import plan_indexer_client

    if not project_id or project_id == plan_indexer_client.SAMPLE_PROJECT_ID:
        return {"applied": [], "kept": [], "ask": [], "summary": ""}
    summary = plan_index.summary(project_id, sheets=True) or {}
    sheet_ids = list(dict.fromkeys(
        str(s.get("sheet_id") or "").removesuffix("#1")
        for s in (summary.get("sheets") or [])
        if isinstance(s, dict) and s.get("sheet_id") and not s.get("superseded_by")
    ))
    if not sheet_ids:
        return {"applied": [], "kept": [], "ask": [], "summary": ""}
    return survey(project_id, sheet_ids[:400], apply=True, person=False)


def ask_summary(ask: list[dict], shown: int = 8) -> str:
    """One question for the whole set: '3 sheets need a scale: A-501 (2 views), A-601 (not to scale), G-001 (no scale
    printed)'; past ``shown`` sheets, 'and N more'."""
    if not ask:
        return ""

    def why(a):
        n = len({c.get("label") for c in a.get("choices") or []})
        return {"views": f"{len(a.get('views') or [])} views boxed, each at its own scale", "several": f"{n} views", "conflict": "note and dimensions disagree", "nts": "not to scale",
                "none": "no scale printed",
                "unchecked": "not a plan view, unchecked" if n == 1 else f"{n} scales, unchecked"}.get(a.get("reason") or "", a.get("why") or "")
    head = f"{len(ask)} sheet{'s' if len(ask) != 1 else ''} need{'s' if len(ask) == 1 else ''} a scale: "
    more = f", and {len(ask) - shown} more" if len(ask) > shown else ""
    return head + ", ".join(f"{a['sheet']} ({why(a)})" for a in ask[:shown]) + more
