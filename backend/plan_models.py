"""Windows and walls via Claude/Gemini multimodal vision (``ai_features.vision_json``).

The window & storefront detector and the wall detector send rendered sheet PNGs to Claude/Gemini via
``ai_features.vision_json("windows", ...)`` and ``ai_features.vision_json("walls", ...)``, converting normalized
coordinates into standard pencil suggestions. When the user is signed out (``ai_features.vision_available()`` is False),
free local vector takeoff tools remain available.

What a sheet's read holds is kept beside the project (index/plan_models/<kind>.json), so opening the panel again costs
nothing; "Find again" is the only thing that calls the model again. Nothing is written to the takeoff: the person
reviews the finds (project_record/model_suites.py links them to the window schedule and the wall types).
"""
from __future__ import annotations

import base64
import io
import json
import logging
import math
import os
import re
import threading
import time
from pathlib import Path

log = logging.getLogger("otp.plan_models")
BENT_RATIO = 1.15     # a centreline this much longer than the model's length: the wall turns a corner
TIMEOUT_S = 290.0
MAX_PIXELS = 60_000_000
STATUS_TTL_S = 60.0

MODELS: dict[str, dict] = {
    "windows": {"env": "OTP_WINDOW_DETECT_MODEL", "slug": "window-detector", "px_per_ft": 20.0, "shape": "boxes",
                "classes": ["window", "storefront"], "noun": "window detector",
                "trade": "doors_windows", "words": ("window", "windows", "storefront", "storefronts", "glazing")},
    "walls": {"env": "OTP_WALL_DETECT_MODEL", "slug": "wall-detector", "px_per_ft": 24.0, "shape": "lines",
              "classes": ["interior", "exterior", "existing_poche"], "noun": "wall detector", "pdf": False,
              "trade": "framing", "words": ("wall", "walls", "partition", "partitions", "framing", "drywall", "studs")},
}
# Ready for a floors model; rooms run through floor_model.py.
NOT_OFFERED = {
    "floors": {"env": "OTP_FLOOR_DETECT_MODEL", "slug": "floor-detector", "px_per_ft": 24.0, "shape": "areas",
               "classes": [], "noun": "floor detector", "pdf": False,
               "trade": "floors", "words": ("floor", "floors", "flooring", "floor area", "floor areas")}
}
# The door detector is its own module (door_detect.py); listed here so the takeoff tool and procedures find it.
DOOR_MODEL = {"slug": "claude-gemini-door-vision", "noun": "door detector", "trade": "doors_windows",
              "words": ("door", "doors", "door frames", "openings")}


# ── one registry for every takeoff model (owner 2026-12-03: "this should work whenever a new model is added") ──────────
# A model is one MODELS entry: its shape (boxes / lines / areas) decides how its finds are read, stored, shown and
# quantified (EA / LF / SF); its "trade" is the procedure its finds feed (conditions, schedule ties); its "words" are what
# a person calls the object. The takeoff tool, the plan-model routes and the procedures all read it from here.
def takeoff_objects(catalogue: bool = True) -> dict[str, dict]:
    """{object: {"kind", "slug", "trade", "words", "shape"}}: doors, every offered plan model and, with ``catalogue``,
    every other drawing model in the company's My models (catalogue_models: no code per model)."""
    out = {"doors": {"kind": "doors", "slug": DOOR_MODEL["slug"], "trade": DOOR_MODEL["trade"],
                     "words": DOOR_MODEL["words"], "shape": "boxes", "noun": DOOR_MODEL["noun"]}}
    for kind, m in MODELS.items():
        out[kind] = {"kind": kind, "slug": slug(kind), "trade": m.get("trade") or kind,
                     "words": tuple(m.get("words") or (kind,)), "shape": m["shape"], "noun": m["noun"]}
    if catalogue:
        for s_, m in catalogue_models().items():
            out[s_] = {"kind": s_, "slug": s_, "trade": "model:" + s_, "words": m["words"], "shape": "generic",
                       "noun": m["noun"], "generic": True}
    return out


def _norm_words(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip() + " "


# a model's word that names something else here: "wall finishes" are painted / tiled faces, "curtain wall" is glazing,
# "door hardware" is a schedule of sets, "demo walls" come out (architecture review 2026-12-03)
_NOT_THE_OBJECT_AFTER = r"(finish|finishes|base|covering|coverings|tile|paint|painting|hardware|schedule|schedules|" \
                        r"treatment|treatments|protection|signage|blinds|film|frames? only)"
_NOT_THE_OBJECT_BEFORE = r"(curtain|demo|demolition|demolish|existing|remove|removed|removal|retaining|shear|party)"
# a finish trade's verb before the object ("paint the walls", "tile the walls"): the finish, not the object itself
_NOT_THE_OBJECT_VERB = r"\b(paint|painting|repaint|patch|skim|wallpaper|finish|finishing|tile|tiling|cover|covering)" \
                       r"(\s+(the|all|every|all the|of the|those|these))?\s*$"


def object_for(what: str, catalogue: bool = True) -> str | None:
    """The one takeoff object a person's words name ("doors", "a walls takeoff", "storefront", "HVAC equipment" when the
    company has such a model), or None. Whole words only; a word that names something else here ("wall finishes",
    "curtain wall", "door hardware") is not the object; two objects ("doors and windows") are a trade's takeoff, not one
    model's. The longest match wins; on a tie the company's own catalogue model does, and its slug said outright always
    does."""
    said = _norm_words(what)
    hits: dict[str, tuple] = {}
    for obj, o in takeoff_objects(catalogue).items():
        for w in (obj, o["slug"], *o["words"]):
            n = _norm_words(w)
            if not n.strip():
                continue
            for m in re.finditer(re.escape(n.strip()), said):
                if said[m.start() - 1:m.start()] != " " or said[m.end():m.end() + 1] != " ":
                    continue
                if re.match(r"\s*" + _NOT_THE_OBJECT_AFTER + r"\b", said[m.end():]) or \
                        re.search(r"\b" + _NOT_THE_OBJECT_BEFORE + r"\s*$", said[:m.start()]) or \
                        re.search(_NOT_THE_OBJECT_VERB, said[:m.start()]):
                    continue
                score = (len(n) + (1000 if w in (obj, o["slug"]) and "-" in w else 0), 1 if o.get("generic") else 0)
                if obj not in hits or score > hits[obj]:
                    hits[obj] = score
    if not hits:
        return None
    best = max(hits, key=hits.get)
    # a second object named on its own ("doors and windows"): not one model's takeoff. One object's words inside the
    # other's ("window" inside "window detector") is the same ask, so only objects whose words do not overlap count.
    others = [k for k in hits if k != best and not _overlap(best, k, said, catalogue)]
    return None if others else best


def _overlap(a: str, b: str, said: str, catalogue: bool) -> bool:
    """Whether every place b's words match in what was said lies inside a match of a's (the same words, not a second
    object)."""
    objs = takeoff_objects(catalogue)
    spans = lambda k: [(m.start(), m.end()) for w in (k, objs[k]["slug"], *objs[k]["words"])   # noqa: E731
                       if _norm_words(w).strip()
                       for m in re.finditer(r"(?<= )" + re.escape(_norm_words(w).strip()) + r"(?= )", said)]
    sa, sb = spans(a), spans(b)
    return bool(sb) and all(any(x0 <= y0 and y1 <= x1 for x0, x1 in sa) for y0, y1 in sb)


def kind_for_trade(trade: str) -> str | None:
    """The plan model whose finds a trade's procedure reads (framing -> walls, doors_windows -> windows, model:<slug> ->
    that catalogue model)."""
    t = str(trade or "").strip().lower()
    if t.startswith("model:"):
        return t[6:] or None
    return next((k for k, m in MODELS.items() if t in (k, m.get("trade"))), None)


CATALOGUE_TTL_S = 120.0
GENERIC_PX_PER_FT = 24.0
_STOP = set("""a an and the of for with on in to by from model models detector detectors detection finder segmenter
segmentation counter count ai plan plans drawing drawings sheet sheets takeoff v1 v2 v3 v4 beta pro lite
yolo detr rf onnx ready made""".split())
_cat = {"at": 0.0, "rows": {}}
_cat_lock = threading.Lock()


def _plural(w: str) -> str:
    return w[:-1] + "ies" if w.endswith("y") and w[-2:-1] not in "aeiou" else w + ("es" if w.endswith(("s", "x", "ch", "sh")) else "s")


def model_words(name: str, slug_: str, classes) -> tuple[str, ...]:
    words = []
    toks = [t for t in re.findall(r"[a-z0-9]+", f"{name}".lower()) if t not in _STOP and not t.isdigit()]
    if toks:
        words.append(" ".join(toks))
    for t in toks + [c for c in (str(c).lower().replace("_", " ").strip() for c in classes or []) if c]:
        if len(t) >= 3:
            words += [t, _plural(t)]
    words.append(slug_.lower())
    return tuple(dict.fromkeys(w for w in words if w))


def _known_slugs() -> set[str]:
    return {DOOR_MODEL["slug"], *(slug(k) for k in MODELS), *(m["slug"] for m in NOT_OFFERED.values())}


def catalogue_models(fresh: bool = False) -> dict[str, dict]:
    """Custom external catalogues are not used; built-in Claude/Gemini vision models stand."""
    return {}


def forget_catalogue() -> None:
    with _cat_lock:
        _cat.update(at=0.0, rows={})


CACHE_VERSION = 1
CACHE_VERSIONS = {"walls": 2}


def cache_version(kind: str) -> int:
    return CACHE_VERSIONS.get(kind, CACHE_VERSION)


class ModelError(Exception):
    def __init__(self, status: int, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status = status
        self.detail = detail


def spec(kind: str) -> dict:
    if kind in MODELS:
        return MODELS[kind]
    c = catalogue_models().get(kind) or _generic_seen.get(kind)
    if c is None:
        raise ModelError(404, f"no plan model for {kind!r}")
    _generic_seen[kind] = c
    return {"slug": c["slug"], "px_per_ft": c["px_per_ft"], "shape": "generic", "out_shape": c["out_shape"],
            "classes": c["classes"], "noun": c["noun"], "generic": True, "trade": "model:" + c["slug"], "words": c["words"]}


_generic_seen: dict[str, dict] = {}


def slug(kind: str) -> str:
    m = spec(kind)
    return ((os.getenv(m["env"], "") if m.get("env") else "") or m["slug"]).strip()


def tool_name(kind: str) -> str:
    return slug(kind).replace("-", "_") + "_predict"


# ── whether the model can run ───────────────────────────────────────────────────────────────────────────────────────
_status_cache: dict = {}
_status_lock = threading.Lock()


def status(kind: str, fresh: bool = False) -> dict:
    """{available, reason?, message?, model}. Never raises."""
    try:
        import ai_features
        ready = bool(ai_features.vision_available())
    except Exception:  # noqa: BLE001
        ready = False
    if ready:
        return {"available": True, "model": slug(kind), "title": spec(kind)["noun"]}
    return {
        "available": False,
        "reason": "signed_out",
        "model": slug(kind),
        "message": f"Sign in with Google or Claude in Settings → Account & AI to run the {spec(kind)['noun']}; local vector takeoff tools remain available.",
    }


def warm(slug_: str) -> None:
    """No-op for multimodal API vision."""
    return None


def forget_status() -> None:
    with _status_lock:
        _status_cache.clear()


# ── the model's answer, read into one shape ─────────────────────────────────────────────────────────────────────────
def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _class_index(v, classes: list[str]) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and float(v).is_integer():
        i = int(v)
        return i if 0 <= i < len(classes) else None
    s = str(v or "").strip().lower().replace(" ", "_").replace("-", "_")
    if s in classes:
        return classes.index(s)
    aliases = {"existing": "existing_poche", "poche": "existing_poche", "ext": "exterior", "int": "interior",
               "curtain_wall": "storefront", "curtainwall": "storefront"}
    return classes.index(aliases[s]) if aliases.get(s) in classes else None


def read_boxes(js, classes: list[str]) -> list[list]:
    """[[x0, y0, x1, y1, score, class], ...] from a detector answer; raises ModelError when it is not one."""
    out = (js.get("outputs") or js) if isinstance(js, dict) else {}
    rows = out.get("boxes") if isinstance(out, dict) else None
    if rows is None and isinstance(out, dict) and isinstance(out.get("windows"), list):
        rows = []
        for w in out["windows"]:
            if not isinstance(w, dict):
                raise ModelError(502, "the window detector returned an invalid answer")
            b = w.get("box") or w.get("bbox")
            rows.append([*(b or [])[:4], w.get("score", w.get("confidence")), w.get("class", w.get("subtype", w.get("label")))])
    if not isinstance(rows, list):
        raise ModelError(502, "the detector returned an invalid answer")
    boxes = []
    for b in rows:
        if not isinstance(b, (list, tuple)) or len(b) < 6:
            raise ModelError(502, "the detector returned an invalid answer")
        xy = [_num(v) for v in b[:4]]
        score, cls = _num(b[4]), _class_index(b[5], classes)
        if None in xy or score is None or cls is None:
            raise ModelError(502, "the detector returned an invalid answer")
        x0, y0, x1, y1 = min(xy[0], xy[2]), min(xy[1], xy[3]), max(xy[0], xy[2]), max(xy[1], xy[3])
        boxes.append([x0, y0, x1, y1, max(0.0, min(1.0, score)), cls])
    return boxes


def _centreline(points: list[list[float]]) -> tuple[list[list[float]], float]:
    """A wall outline's centreline (its long axis, end to end) and its thickness, both in the outline's units."""
    n = len(points)
    cx, cy = sum(p[0] for p in points) / n, sum(p[1] for p in points) / n
    sxx = sum((p[0] - cx) ** 2 for p in points)
    syy = sum((p[1] - cy) ** 2 for p in points)
    sxy = sum((p[0] - cx) * (p[1] - cy) for p in points)
    ang = 0.5 * math.atan2(2 * sxy, sxx - syy)
    ux, uy = math.cos(ang), math.sin(ang)
    along = [(p[0] - cx) * ux + (p[1] - cy) * uy for p in points]
    across = [-(p[0] - cx) * uy + (p[1] - cy) * ux for p in points]
    a0, a1 = min(along), max(along)
    return [[cx + a0 * ux, cy + a0 * uy], [cx + a1 * ux, cy + a1 * uy]], max(across) - min(across)


def read_walls(js, classes: list[str]) -> list[dict]:
    """[{points: [[x, y], ...], score, cls, thickness_px}] in render px from a wall answer; raises ModelError."""
    out = (js.get("outputs") or js) if isinstance(js, dict) else {}
    if not isinstance(out, dict):
        raise ModelError(502, "the wall detector returned an invalid answer")
    walls = []

    def pts(v):
        if not isinstance(v, list) or len(v) < 2:
            return None
        got = [[_num(p[0]), _num(p[1])] for p in v if isinstance(p, (list, tuple)) and len(p) >= 2]
        return got if len(got) == len(v) and all(None not in p for p in got) else None

    if isinstance(out.get("walls"), list):
        for w in out["walls"]:
            if not isinstance(w, dict):
                raise ModelError(502, "the wall detector returned an invalid answer")
            if w.get("poly_pt") is not None:
                # the wall model's own answer (verified live 2026-12-01): each wall's outline "poly_pt" -- in the INPUT
                # IMAGE's pixels despite the name -- with "conf", "subtype" and its own length_ft / thickness_in / area_sf
                outline = pts(w.get("poly_pt"))
                score = _num(w.get("conf", w.get("score", w.get("confidence"))))
                cls = _class_index(w.get("subtype", w.get("class")), classes)
                if outline is None or len(outline) < 3 or score is None or cls is None:
                    raise ModelError(502, "the wall detector returned an invalid answer")
                line, thick = _centreline(outline)
                holes = [h for h in (pts(r) for r in (w.get("holes_pt") or []) if isinstance(r, list)) if h and len(h) >= 3]
                walls.append({"points": line, "outline": outline, "holes": holes, "score": score, "cls": cls, "thickness_px": thick,
                              "length_ft": _num(w.get("length_ft")), "thickness_in": _num(w.get("thickness_in")),
                              "area_sf": _num(w.get("area_sf"))})
                continue
            p = pts(w.get("points") or w.get("polyline") or w.get("line") or w.get("centerline"))
            score = _num(w.get("score", w.get("confidence")))
            cls = _class_index(w.get("class", w.get("subtype", w.get("label"))), classes)
            if p is None or score is None or cls is None:
                raise ModelError(502, "the wall detector returned an invalid answer")
            walls.append({"points": p, "score": score, "cls": cls, "thickness_px": _num(w.get("thickness_px"))})
    elif isinstance(out.get("segments"), list):
        for s in out["segments"]:
            if not isinstance(s, (list, tuple)) or len(s) < 6:
                raise ModelError(502, "the wall detector returned an invalid answer")
            xy = [_num(v) for v in s[:4]]
            score, cls = _num(s[4]), _class_index(s[5], classes)
            if None in xy or score is None or cls is None:
                raise ModelError(502, "the wall detector returned an invalid answer")
            walls.append({"points": [xy[:2], xy[2:]], "score": score, "cls": cls,
                          "thickness_px": _num(s[6]) if len(s) > 6 else None})
    elif isinstance(out.get("polygons"), list):
        for g in out["polygons"]:
            p = pts(g.get("points") if isinstance(g, dict) else g)
            score = _num(g.get("score", g.get("confidence"))) if isinstance(g, dict) else None
            cls = _class_index(g.get("class", g.get("subtype")), classes) if isinstance(g, dict) else None
            if p is None or len(p) < 3 or score is None or cls is None:
                raise ModelError(502, "the wall detector returned an invalid answer")
            line, thick = _centreline(p)
            walls.append({"points": line, "score": score, "cls": cls, "thickness_px": thick})
    else:
        raise ModelError(502, "the wall detector returned an invalid answer")
    for w in walls:
        w["score"] = max(0.0, min(1.0, w["score"]))
    return walls


# ── a wall's centreline from its outline ────────────────────────────────────────────────────────────────────────────
MATCH_TOL = 0.02          # a drawn line within 2 % of the model's length_ft is that length
MAX_SKELETON_CELLS = 1_800_000
CENTRELINE_VERSION = 2    # architectural T-square rectification + non-room pinhole filtering (2026-12-03)
_ORTHO_SNAP_TAN = math.tan(math.radians(7.0))   # <= 7 deg from H/V snaps to exact 0/90 deg; true angled walls stay angled


def _thin(mask):
    """Zhang-Suen thinning of a boolean mask (numpy): one-cell-wide skeleton, connectivity kept."""
    import numpy as np
    img = mask.astype(np.uint8).copy()
    while True:
        changed = False
        for step in (0, 1):
            p = np.pad(img, 1)
            n = [p[:-2, 1:-1], p[:-2, 2:], p[1:-1, 2:], p[2:, 2:], p[2:, 1:-1], p[2:, :-2], p[1:-1, :-2], p[:-2, :-2]]   # P2..P9
            b = sum(x.astype(np.int16) for x in n)
            a = sum(((n[i] == 0) & (n[(i + 1) % 8] == 1)).astype(np.int16) for i in range(8))
            if step == 0:
                c1, c2 = n[0] * n[2] * n[4], n[2] * n[4] * n[6]
            else:
                c1, c2 = n[0] * n[2] * n[6], n[0] * n[4] * n[6]
            kill = (img == 1) & (b >= 2) & (b <= 6) & (a == 1) & (c1 == 0) & (c2 == 0)
            if kill.any():
                img[kill] = 0
                changed = True
        if not changed:
            return img.astype(bool)


def _longest_path(skel) -> list[tuple[int, int]]:
    """The longest path through a skeleton's cells (two breadth-first sweeps: a tree's diameter), as (row, col)."""
    from collections import deque
    import numpy as np
    cells = set(map(tuple, np.argwhere(skel)))
    if not cells:
        return []
    nbrs = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]

    def sweep(start):
        prev, far, q = {start: None}, start, deque([start])
        while q:
            c = q.popleft()
            far = c
            for dr, dc in nbrs:
                n = (c[0] + dr, c[1] + dc)
                if n in cells and n not in prev:
                    prev[n] = c
                    q.append(n)
        return far, prev
    a, _ = sweep(next(iter(cells)))
    b, prev = sweep(a)
    path, c = [], b
    while c is not None:
        path.append(c)
        c = prev[c]
    return path


def _simplify(pts, tol):
    """Douglas-Peucker."""
    if len(pts) < 3:
        return pts
    (x0, y0), (x1, y1) = pts[0], pts[-1]
    dx, dy = x1 - x0, y1 - y0
    L = math.hypot(dx, dy) or 1e-12
    dists = [abs(dy * (x - x0) - dx * (y - y0)) / L for x, y in pts[1:-1]]
    i = max(range(len(dists)), key=dists.__getitem__)
    if dists[i] <= tol:
        return [pts[0], pts[-1]]
    return _simplify(pts[:i + 2], tol)[:-1] + _simplify(pts[i + 1:], tol)


def centreline(outline) -> list[list[float]]:
    """A wall's centreline from its outline (image px): the outline rasterised, thinned to its skeleton (medial axis),
    the skeleton's longest path, simplified. An L-shaped wall's line turns its corner. Falls back to the outline's long
    axis when the outline is too small to thin."""
    import numpy as np
    from PIL import Image, ImageDraw
    xs, ys = [p[0] for p in outline], [p[1] for p in outline]
    area = polygon_area(outline)
    perim = polyline_length(list(outline) + [outline[0]])
    thick = 2 * area / perim if perim else 0
    if thick <= 0:
        return _centreline(outline)[0]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    cell = max(thick / 6.0, 0.5, math.sqrt(max(w * h, 1) / MAX_SKELETON_CELLS))
    W, H = int(w / cell) + 3, int(h / cell) + 3
    img = Image.new("1", (W, H), 0)
    ImageDraw.Draw(img).polygon([((x - min(xs)) / cell + 1, (y - min(ys)) / cell + 1) for x, y in outline], fill=1)
    path = _longest_path(_thin(np.array(img, dtype=bool)))
    if len(path) < 2:
        return _centreline(outline)[0]
    pts = [((c + 0.5 - 1) * cell + min(xs), (r + 0.5 - 1) * cell + min(ys)) for r, c in path]
    return [[float(p[0]), float(p[1])] for p in _simplify(pts, max(cell * 1.5, thick * 0.25))]


_N8 = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))


def _trace_all(skel) -> list[list[tuple[int, int]]]:
    """Every branch of a skeleton, as (row, col) cell paths between its ends and junctions (each edge once); a closed
    loop with no junction (a wall ring around a room) walked once (approach from the wall-geometry demo, 2026-12-01)."""
    import numpy as np
    on = set(map(tuple, np.argwhere(skel)))
    nb = lambda q: [(q[0] + a, q[1] + b) for a, b in _N8 if (q[0] + a, q[1] + b) in on]  # noqa: E731
    nodes = {q for q in on if len(nb(q)) != 2}
    seen, paths = set(), []
    for n in nodes:
        for first in nb(n):
            if (n, first) in seen:
                continue
            path, prev, cur = [n], n, first
            seen.add((n, first))
            while True:
                path.append(cur)
                if cur in nodes:
                    seen.add((cur, prev))
                    break
                nxt = [q for q in nb(cur) if q != prev and q not in path[-3:]]
                if not nxt:
                    break
                prev, cur = cur, nxt[0]
            paths.append(path)
    left = on - {q for pth in paths for q in pth}
    while left:
        start = left.pop()
        path, prev, cur = [start], None, start
        while True:
            nxt = [q for q in nb(cur) if q != prev and q in left]
            if not nxt:
                break
            prev, cur = cur, nxt[0]
            left.discard(cur)
            path.append(cur)
        if len(path) > 2:
            paths.append(path + [start])
    return paths


def _dist_transform(mask):
    """Octagonal distance transform in cell units (pure NumPy, ~4% of Euclidean, O(wall half-thickness) steps)."""
    import numpy as np
    cur = mask.copy()
    dist = np.zeros(mask.shape, dtype=np.float32)
    step = 0
    while cur.any():
        dist[cur] += 1.0
        p = np.pad(cur, 1, constant_values=False)
        if step % 2 == 0:
            cur = p[1:-1, 1:-1] & p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]
        else:
            cur = (p[1:-1, 1:-1] & p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]
                   & p[:-2, :-2] & p[:-2, 2:] & p[2:, :-2] & p[2:, 2:])
        step += 1
    return dist


def _seg_orient(p0, p1) -> str:
    dx, dy = abs(p1[0] - p0[0]), abs(p1[1] - p0[1])
    if dx == 0 and dy == 0:
        return "H"
    if dy <= dx * _ORTHO_SNAP_TAN:
        return "H"
    if dx <= dy * _ORTHO_SNAP_TAN:
        return "V"
    return "D"


def _is_real_room_hole(hole, thick: float) -> bool:
    """True only for genuine architectural voids (rooms, closets, shafts), not pinholes or skinny hollow-wall slots."""
    if not hole or len(hole) < 3:
        return False
    ha = polygon_area(hole)
    hp = polyline_length(list(hole) + [hole[0]])
    if ha <= 0 or hp <= 0:
        return False
    xs = [p[0] for p in hole]
    ys = [p[1] for p in hole]
    min_dim = min(max(xs) - min(xs), max(ys) - min(ys))
    equiv_half_w = 2.0 * ha / hp
    return (
        min_dim >= max(2.2 * thick, 10.0)
        and equiv_half_w >= max(0.85 * thick, 4.0)
        and ha >= max(6.0 * thick * thick, 150.0)
    )


def _max_chord_dev(pts) -> float:
    if len(pts) < 3:
        return 0.0
    (x0, y0), (x1, y1) = pts[0], pts[-1]
    dx, dy = x1 - x0, y1 - y0
    L = math.hypot(dx, dy)
    if L < 1e-6:
        return max(math.hypot(x - x0, y - y0) for x, y in pts[1:-1])
    return max(abs(dy * (x - x0) - dx * (y - y0)) / L for x, y in pts[1:-1])


def _clean_branch_polyline(pts, thick: float, r_u: float, r_v: float, deg_u: int, deg_v: int, is_loop: bool):
    """Remove zigzags, beveled 90 deg corner chamfers, thickness-step jogs, and crooked Y-fork / free-end hooks."""
    if len(pts) < 2:
        return pts
    pts = list(pts)
    if is_loop and len(pts) >= 2:
        pts[-1] = pts[0]
    if not is_loop and len(pts) >= 3:
        if _max_chord_dev(pts) <= max(0.65 * thick, 0.9 * max(r_u, r_v)):
            return [pts[0], pts[-1]]

    chamfer_max = max(3.6 * thick, 3.2 * max(r_u, r_v))
    jog_max = max(0.95 * thick, 1.0 * max(r_u, r_v))
    for _ in range(8):
        changed = False
        clean = [pts[0]]
        for p in pts[1:]:
            if math.dist(clean[-1], p) > 1e-6:
                clean.append(p)
        if is_loop and len(clean) >= 3:
            if math.dist(clean[0], clean[-1]) > 1e-6:
                clean.append(clean[0])
            else:
                clean[-1] = clean[0]
        pts = clean
        if len(pts) < 3:
            break

        # Short crooked diagonal hook right at a junction (Y-fork) or free end
        if not is_loop and len(pts) >= 3:
            o0, o1 = _seg_orient(pts[0], pts[1]), _seg_orient(pts[1], pts[2])
            hook_u = max(2.8 * thick, 2.8 * r_u) if deg_u >= 3 else max(2.0 * thick, 2.0 * r_u)
            if o0 == "D" and o1 in ("H", "V") and math.dist(pts[0], pts[1]) <= hook_u:
                pts[0] = (pts[0][0], pts[1][1]) if o1 == "H" else (pts[1][0], pts[0][1])
                pts.pop(1)
                changed = True
                if len(pts) < 3:
                    break
            o_last, o_prev = _seg_orient(pts[-2], pts[-1]), _seg_orient(pts[-3], pts[-2])
            hook_v = max(2.8 * thick, 2.8 * r_v) if deg_v >= 3 else max(2.0 * thick, 2.0 * r_v)
            if o_last == "D" and o_prev in ("H", "V") and math.dist(pts[-2], pts[-1]) <= hook_v:
                pts[-1] = (pts[-1][0], pts[-2][1]) if o_prev == "H" else (pts[-2][0], pts[-1][1])
                pts.pop(-2)
                changed = True
                if len(pts) < 3:
                    break

        # Internal triplets: H-D-V beveled corner chamfer or H-short-H / V-short-V thickness jog
        if len(pts) >= 4:
            i = 0
            while i <= len(pts) - 4:
                a, b, c, d = pts[i], pts[i + 1], pts[i + 2], pts[i + 3]
                o1, o2, o3 = _seg_orient(a, b), _seg_orient(b, c), _seg_orient(c, d)
                l1, l2, l3 = math.dist(a, b), math.dist(b, c), math.dist(c, d)
                if o2 == "D" and l2 <= chamfer_max and ((o1 == "H" and o3 == "V") or (o1 == "V" and o3 == "H")):
                    corner = (0.5 * (c[0] + d[0]), 0.5 * (a[1] + b[1])) if o1 == "H" else (0.5 * (a[0] + b[0]), 0.5 * (c[1] + d[1]))
                    pts[i + 1:i + 3] = [corner]
                    changed = True
                    break
                if o1 == "H" and o3 == "H" and l2 <= chamfer_max:
                    y1, y3 = 0.5 * (a[1] + b[1]), 0.5 * (c[1] + d[1])
                    if abs(y1 - y3) <= jog_max:
                        ym = (y1 * l1 + y3 * l3) / max(l1 + l3, 1e-6)
                        pts[i], pts[i + 3] = (a[0], ym), (d[0], ym)
                        del pts[i + 1:i + 3]
                        changed = True
                        break
                if o1 == "V" and o3 == "V" and l2 <= chamfer_max:
                    x1, x3 = 0.5 * (a[0] + b[0]), 0.5 * (c[0] + d[0])
                    if abs(x1 - x3) <= jog_max:
                        xm = (x1 * l1 + x3 * l3) / max(l1 + l3, 1e-6)
                        pts[i], pts[i + 3] = (xm, a[1]), (xm, d[1])
                        del pts[i + 1:i + 3]
                        changed = True
                        break
                i += 1

        # Two-segment beveled corner chain (H - D1 - D2 - V)
        if not changed and len(pts) >= 5:
            i = 0
            while i <= len(pts) - 5:
                a, b, c, d, e = pts[i], pts[i + 1], pts[i + 2], pts[i + 3], pts[i + 4]
                o1, o2, o3, o4 = _seg_orient(a, b), _seg_orient(b, c), _seg_orient(c, d), _seg_orient(d, e)
                if o2 == "D" and o3 == "D" and math.dist(b, d) <= chamfer_max and ((o1 == "H" and o4 == "V") or (o1 == "V" and o4 == "H")):
                    corner = (0.5 * (d[0] + e[0]), 0.5 * (a[1] + b[1])) if o1 == "H" else (0.5 * (a[0] + b[0]), 0.5 * (d[1] + e[1]))
                    pts[i + 1:i + 4] = [corner]
                    changed = True
                    break
                i += 1

        # Closed-loop wrap-around corner chamfer
        if is_loop and not changed and len(pts) >= 5:
            o_last, o_first = _seg_orient(pts[-2], pts[-1]), _seg_orient(pts[0], pts[1])
            if o_last == "D" and math.dist(pts[-2], pts[-1]) <= chamfer_max and o_first in ("H", "V"):
                o_prev = _seg_orient(pts[-3], pts[-2])
                if (o_prev == "H" and o_first == "V") or (o_prev == "V" and o_first == "H"):
                    corner = ((0.5 * (pts[0][0] + pts[1][0]), 0.5 * (pts[-3][1] + pts[-2][1])) if o_prev == "H"
                              else (0.5 * (pts[-3][0] + pts[-2][0]), 0.5 * (pts[0][1] + pts[1][1])))
                    pts = [corner] + pts[1:-2] + [corner]
                    changed = True

        # Merge consecutive collinear H-H or V-V segments
        if not changed and len(pts) >= 3:
            merged_pts = [pts[0]]
            for k in range(1, len(pts) - 1):
                o_a, o_b = _seg_orient(merged_pts[-1], pts[k]), _seg_orient(pts[k], pts[k + 1])
                if o_a == o_b and o_a in ("H", "V"):
                    d1 = (pts[k][0] - merged_pts[-1][0]) if o_a == "H" else (pts[k][1] - merged_pts[-1][1])
                    d2 = (pts[k + 1][0] - pts[k][0]) if o_a == "H" else (pts[k + 1][1] - pts[k][1])
                    if d1 * d2 > 0:
                        changed = True
                        continue
                merged_pts.append(pts[k])
            merged_pts.append(pts[-1])
            pts = merged_pts
        if not changed:
            break
    return pts


def wall_network(outline, holes=None) -> tuple[list[list[list[float]]], float]:
    """Every centreline branch of a wall outline (image px) and the network's length in px (review 2026-12-01, on
    a clinic plan (A1.0); rectified 2026-12-03 after a centreline review). Non-room pinholes and skinny hollow-wall
    slots are ignored before thinning; local wall thickness guides spur/loop pruning and X-crossing contraction; orthogonal
    runs are snapped and coordinate-locked across junctions for crisp 90 deg corners and T-junctions while angled walls stay
    angled; free ends extend flush along their rectified axis to the wall end-cap. -> ([branch polylines], network length px)."""
    import numpy as np
    from PIL import Image, ImageDraw
    if not outline or len(outline) < 3:
        return [], 0.0
    xs, ys = [p[0] for p in outline], [p[1] for p in outline]
    min_x, min_y = min(xs), min(ys)
    outer_area = polygon_area(outline)
    outer_perim = polyline_length(list(outline) + [outline[0]])
    raw_holes = [h for h in (holes or []) if len(h) >= 3]
    big_holes = [h for h in raw_holes if polygon_area(h) >= 150.0]
    area0 = outer_area - sum(polygon_area(h) for h in big_holes)
    perim0 = outer_perim + sum(polyline_length(list(h) + [h[0]]) for h in big_holes)
    thick0 = 2.0 * area0 / perim0 if perim0 and area0 > 0 else (2.0 * outer_area / outer_perim if outer_perim else 0.0)
    if thick0 <= 0:
        line = _centreline(outline)[0]
        return [line], polyline_length(line)

    real_holes = [h for h in raw_holes if _is_real_room_hole(h, thick0)]
    area = outer_area - sum(polygon_area(h) for h in real_holes)
    perim = outer_perim + sum(polyline_length(list(h) + [h[0]]) for h in real_holes)
    thick = 2.0 * area / perim if perim and area > 0 else thick0

    w, h = max(xs) - min_x, max(ys) - min_y
    cell = max(thick / 6.0, 0.5, math.sqrt(max(w * h, 1.0) / MAX_SKELETON_CELLS))
    W, H = int(w / cell) + 3, int(h / cell) + 3
    to = lambda ring: [((x - min_x) / cell + 1.0, (y - min_y) / cell + 1.0) for x, y in ring]  # noqa: E731
    img = Image.new("1", (W, H), 0)
    d = ImageDraw.Draw(img)
    d.polygon(to(outline), fill=1)
    for hole in real_holes:
        d.polygon(to(hole), fill=0)

    mask = np.array(img, dtype=bool)
    dist_px = _dist_transform(mask) * cell
    paths = _trace_all(_thin(mask))
    if not paths:
        line = _centreline(outline)[0]
        return [line], polyline_length(line)

    def to_xy(rc):
        return ((rc[1] + 0.5 - 1.0) * cell + min_x, (rc[0] + 0.5 - 1.0) * cell + min_y)

    def local_r_cell(rc) -> float:
        r, c = rc
        return max(float(dist_px[r, c]), thick * 0.35) if (0 <= r < H and 0 <= c < W) else thick * 0.5

    def path_len_px(pth) -> float:
        return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pth, pth[1:])) * cell

    def junctions(paths_, rad: int = 1):
        """Each path end -> its junction: ends within Chebyshev radius `rad` cells are one junction."""
        cells = {q for pth in paths_ for q in (pth[0], pth[-1])}
        root = {}
        offs = _N8 if rad == 1 else [(dr, dc) for dr in range(-rad, rad + 1) for dc in range(-rad, rad + 1) if dr or dc]
        for q in cells:
            if q in root:
                continue
            stack, root[q] = [q], q
            while stack:
                c = stack.pop()
                for a, b in offs:
                    n = (c[0] + a, c[1] + b)
                    if n in cells and n not in root:
                        root[n] = q
                        stack.append(n)
        return root

    # Stage 1: prune micro-loops and local-thickness corner/pilaster whiskers
    for _ in range(8):
        changed = False
        J = junctions(paths)
        new_paths = []
        for pth in paths:
            if J[pth[0]] == J[pth[-1]] and path_len_px(pth) < max(2.5 * thick, 3.2 * local_r_cell(pth[0])):
                changed = True
                continue
            new_paths.append(pth)
        paths = new_paths
        J = junctions(paths)
        deg = {}
        for pth in paths:
            for q in (pth[0], pth[-1]):
                deg[J[q]] = deg.get(J[q], 0) + 1
        keep = []
        for pth in paths:
            d0, d1 = deg[J[pth[0]]], deg[J[pth[-1]]]
            if (d0 == 1) != (d1 == 1):
                j_cell, t_cell = (pth[0], pth[-1]) if d0 > 1 else (pth[-1], pth[0])
                rj = local_r_cell(j_cell)
                elen = math.hypot(t_cell[0] - j_cell[0], t_cell[1] - j_cell[1]) * cell
                if path_len_px(pth) < max(1.45 * thick, 2.1 * rj) or elen < max(1.25 * thick, 1.8 * rj):
                    changed = True
                    continue
            keep.append(pth)
        paths = keep
        if not changed:
            break

    # Merge degree-2 junctions (an L's corner is one continuous run)
    merged = True
    while merged:
        merged = False
        J = junctions(paths)
        at = {}
        for i, pth in enumerate(paths):
            for q in (pth[0], pth[-1]):
                at.setdefault(J[q], []).append(i)
        for j, idx in at.items():
            if len(idx) == 2 and idx[0] != idx[1]:
                a, b = paths[idx[0]], paths[idx[1]]
                a = a if J[a[-1]] == j else a[::-1]
                b = b if J[b[0]] == j else b[::-1]
                paths = [p_ for k_, p_ in enumerate(paths) if k_ not in idx] + [a + b]
                merged = True
                break

    # Stage 2: canonical node graph + short junction-bridge contraction (fixes staggered + crossings)
    J = junctions(paths, rad=2)
    cluster_cells: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for q, root in J.items():
        cluster_cells.setdefault(root, []).append(q)
    root_to_nid, node_xy, node_r = {}, {}, {}
    for idx_n, (root, qlist) in enumerate(cluster_cells.items()):
        root_to_nid[root] = idx_n
        xys = [to_xy(q) for q in qlist]
        node_xy[idx_n] = (sum(p[0] for p in xys) / len(xys), sum(p[1] for p in xys) / len(xys))
        node_r[idx_n] = max(local_r_cell(q) for q in qlist)

    edges = []
    for pth in paths:
        u, v = root_to_nid[J[pth[0]]], root_to_nid[J[pth[-1]]]
        pts = [to_xy(rc) for rc in pth]
        is_loop = (u == v and len(pth) > 2)
        if not is_loop:
            pts[0], pts[-1] = node_xy[u], node_xy[v]
        edges.append([u, v, pts, is_loop])

    for _ in range(8):
        deg = {}
        for u, v, _, _ in edges:
            deg[u] = deg.get(u, 0) + 1
            deg[v] = deg.get(v, 0) + 1
        contracted = False
        for ei, (u, v, _, is_loop) in enumerate(edges):
            if is_loop or u == v:
                continue
            if deg.get(u, 0) >= 3 and deg.get(v, 0) >= 3:
                rmax = max(node_r[u], node_r[v])
                if math.dist(node_xy[u], node_xy[v]) <= max(1.8 * thick, 2.5 * rmax):
                    mid = (0.5 * (node_xy[u][0] + node_xy[v][0]), 0.5 * (node_xy[u][1] + node_xy[v][1]))
                    node_xy[u], node_r[u] = mid, rmax
                    new_edges = []
                    for ej, (eu, ev, epts, eloop) in enumerate(edges):
                        if ej == ei:
                            continue
                        if eu == v:
                            eu = u
                        if ev == v:
                            ev = u
                        if eu == u:
                            epts[0] = mid
                        if ev == u:
                            epts[-1] = mid
                        if eu == ev and not eloop and polyline_length(epts) < max(2.5 * thick, 3.2 * rmax):
                            continue
                        new_edges.append([eu, ev, epts, eloop])
                    edges = new_edges
                    contracted = True
                    break
        if not contracted:
            break

    deg = {}
    for u, v, _, _ in edges:
        deg[u] = deg.get(u, 0) + 1
        deg[v] = deg.get(v, 0) + 1

    # Stage 3: simplify & rectify each branch (chamfers, thickness jogs, Y-hooks)
    simp_tol = max(cell * 1.6, thick * 0.35)
    cleaned_edges = []
    for u, v, pts, is_loop in edges:
        if is_loop and len(pts) >= 4:
            far_i = max(range(1, len(pts) - 1), key=lambda k: math.dist(pts[0], pts[k]))
            s_pts = _simplify(pts[:far_i + 1], simp_tol)[:-1] + _simplify(pts[far_i:], simp_tol)
            if math.dist(s_pts[0], s_pts[-1]) > 1e-6:
                s_pts.append(s_pts[0])
        else:
            s_pts = _simplify(pts, simp_tol)
        c_pts = _clean_branch_polyline(s_pts, thick, node_r[u], node_r[v], deg.get(u, 1), deg.get(v, 1), is_loop)
        if len(c_pts) >= 2:
            cleaned_edges.append([u, v, c_pts, is_loop])

    # Stage 4: global atomic segment graph + collinear coordinate locking across shared junctions
    next_nid = (max(node_xy) + 1) if node_xy else 0
    atom_xy, atom_orig, atom_r = dict(node_xy), dict(node_xy), dict(node_r)
    segs = []

    def sample_r(pt) -> float:
        cc = int(round((pt[0] - min_x) / cell + 1.0 - 0.5))
        rr = int(round((pt[1] - min_y) / cell + 1.0 - 0.5))
        return max(float(dist_px[rr, cc]), thick * 0.35) if (0 <= rr < H and 0 <= cc < W) else thick * 0.5

    for u, v, c_pts, is_loop in cleaned_edges:
        if is_loop and len(c_pts) >= 3:
            ring = c_pts[:-1] if len(c_pts) >= 4 and math.dist(c_pts[0], c_pts[-1]) <= max(2.5 * thick, 3.0 * cell) else c_pts
            if len(ring) < 3:
                continue
            nids = []
            for p in ring:
                nid = next_nid
                next_nid += 1
                atom_xy[nid] = atom_orig[nid] = p
                atom_r[nid] = sample_r(p)
                nids.append(nid)
            pairs = [(nids[k], nids[(k + 1) % len(nids)]) for k in range(len(nids))]
        else:
            nids = [u]
            for p in c_pts[1:-1]:
                nid = next_nid
                next_nid += 1
                atom_xy[nid] = atom_orig[nid] = p
                atom_r[nid] = sample_r(p)
                nids.append(nid)
            nids.append(v)
            pairs = list(zip(nids, nids[1:]))
        for a, b in pairs:
            pa, pb = atom_xy[a], atom_xy[b]
            L = math.dist(pa, pb)
            if L < 1e-6:
                continue
            ori = _seg_orient(pa, pb)
            val = 0.5 * (pa[1] + pb[1]) if ori == "H" else (0.5 * (pa[0] + pb[0]) if ori == "V" else 0.0)
            segs.append([a, b, ori, L, val])

    if not segs:
        line = _centreline(outline)[0]
        return [line], polyline_length(line)

    parent = list(range(len(segs)))

    def uf_find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def uf_union(a, b):
        ra, rb = uf_find(a), uf_find(b)
        if ra != rb:
            parent[rb] = ra

    inc: dict[int, list[int]] = {}
    for si, (a, b, _, _, _) in enumerate(segs):
        inc.setdefault(a, []).append(si)
        inc.setdefault(b, []).append(si)

    for nid, sids in inc.items():
        tol_lock = max(0.95 * thick, 1.6 * atom_r.get(nid, thick * 0.5))
        hs = [si for si in sids if segs[si][2] == "H"]
        vs = [si for si in sids if segs[si][2] == "V"]
        for i in range(len(hs)):
            for j in range(i + 1, len(hs)):
                if abs(segs[hs[i]][4] - segs[hs[j]][4]) <= tol_lock:
                    uf_union(hs[i], hs[j])
        for i in range(len(vs)):
            for j in range(i + 1, len(vs)):
                if abs(segs[vs[i]][4] - segs[vs[j]][4]) <= tol_lock:
                    uf_union(vs[i], vs[j])

    grp_num: dict[int, float] = {}
    grp_den: dict[int, float] = {}
    for si, (_, _, ori, L, val) in enumerate(segs):
        if ori in ("H", "V"):
            r = uf_find(si)
            grp_num[r] = grp_num.get(r, 0.0) + val * L
            grp_den[r] = grp_den.get(r, 0.0) + L
    seg_locked = {si: grp_num[uf_find(si)] / max(grp_den[uf_find(si)], 1e-6)
                  for si, (_, _, ori, _, _) in enumerate(segs) if ori in ("H", "V")}

    for nid, sids in inc.items():
        ox, oy = atom_orig[nid]
        nx, ny = ox, oy
        hs = [si for si in sids if segs[si][2] == "H"]
        vs = [si for si in sids if segs[si][2] == "V"]
        ds = [si for si in sids if segs[si][2] == "D"]
        if hs:
            ny = sum(seg_locked[si] * segs[si][3] for si in hs) / sum(segs[si][3] for si in hs)
        if vs:
            nx = sum(seg_locked[si] * segs[si][3] for si in vs) / sum(segs[si][3] for si in vs)
        if hs and not vs and ds:
            best_d = max(ds, key=lambda si: segs[si][3])
            pa, pb = atom_orig[segs[best_d][0]], atom_orig[segs[best_d][1]]
            ddx, ddy = pb[0] - pa[0], pb[1] - pa[1]
            if abs(ddy) > 1e-3:
                ix = pa[0] + (ny - pa[1]) * (ddx / ddy)
                if abs(ix - ox) <= max(1.5 * thick, 2.0 * atom_r.get(nid, thick * 0.5)):
                    nx = ix
        elif vs and not hs and ds:
            best_d = max(ds, key=lambda si: segs[si][3])
            pa, pb = atom_orig[segs[best_d][0]], atom_orig[segs[best_d][1]]
            ddx, ddy = pb[0] - pa[0], pb[1] - pa[1]
            if abs(ddx) > 1e-3:
                iy = pa[1] + (nx - pa[0]) * (ddy / ddx)
                if abs(iy - oy) <= max(1.5 * thick, 2.0 * atom_r.get(nid, thick * 0.5)):
                    ny = iy
        if math.hypot(nx - ox, ny - oy) <= max(2.2 * thick, 2.8 * atom_r.get(nid, thick * 0.5)):
            atom_xy[nid] = (nx, ny)

    # Stage 5: flush free-end extension along rectified axis to wall end-cap (clamped inside outline)
    for nid, sids in inc.items():
        if len(sids) != 1:
            continue
        si = sids[0]
        a, b = segs[si][0], segs[si][1]
        other = b if a == nid else a
        px, py = atom_xy[nid]
        qx, qy = atom_xy[other]
        dx, dy = px - qx, py - qy
        L = math.hypot(dx, dy)
        if L < 1e-6:
            continue
        ux, uy = dx / L, dy / L
        max_ext = min(max(0.75 * thick, 1.15 * atom_r.get(nid, thick * 0.5)), 1.35 * thick)
        step_px = max(0.5 * cell, 0.5)
        dist_hit, cur_d, saw_inside = 0.0, step_px, False
        while cur_d <= max_ext:
            cc = int(round((px + ux * cur_d - min_x) / cell + 1.0 - 0.5))
            rr = int(round((py + uy * cur_d - min_y) / cell + 1.0 - 0.5))
            if 0 <= rr < H and 0 <= cc < W and mask[rr, cc]:
                saw_inside, dist_hit = True, cur_d
            elif saw_inside or cur_d > cell:
                break
            cur_d += step_px
        ext = max(0.0, dist_hit - 0.5 * cell) if saw_inside else (thick * 0.5)
        atom_xy[nid] = (px + ux * ext, py + uy * ext)

    # Stage 6: re-assemble clean branch polylines and collapse collinear interior vertices
    live_segs = [(a, b) for a, b, _, _, _ in segs if a != b and math.dist(atom_xy[a], atom_xy[b]) >= max(0.25 * cell, 0.25)]
    adj: dict[int, list[int]] = {}
    for ei, (a, b) in enumerate(live_segs):
        adj.setdefault(a, []).append(ei)
        adj.setdefault(b, []).append(ei)
    used = [False] * len(live_segs)
    raw_branches = []

    def walk_from(start_node, start_ei):
        chain, cur_n, cur_ei = [start_node], start_node, start_ei
        while True:
            used[cur_ei] = True
            a, b = live_segs[cur_ei]
            nxt_n = b if a == cur_n else a
            chain.append(nxt_n)
            if len(adj.get(nxt_n, [])) != 2 or nxt_n == start_node:
                break
            nxt_eis = [e for e in adj[nxt_n] if not used[e]]
            if not nxt_eis:
                break
            cur_n, cur_ei = nxt_n, nxt_eis[0]
        return chain

    for nid, eis in adj.items():
        if len(eis) != 2:
            for ei in eis:
                if not used[ei]:
                    raw_branches.append((walk_from(nid, ei), False))
    for ei in range(len(live_segs)):
        if not used[ei]:
            raw_branches.append((walk_from(live_segs[ei][0], ei), True))

    out, total = [], 0.0
    min_branch_len = max(thick * 0.5, 2.0 * cell)
    for chain, is_loop in raw_branches:
        pts = [atom_xy[n] for n in chain]
        if len(pts) < 2:
            continue
        simp = [pts[0]]
        for k in range(1, len(pts) - 1):
            a, b, c = simp[-1], pts[k], pts[k + 1]
            abx, aby, bcx, bcy = b[0] - a[0], b[1] - a[1], c[0] - b[0], c[1] - b[1]
            lab, lbc = math.hypot(abx, aby), math.hypot(bcx, bcy)
            if lab < 1e-6 or lbc < 1e-6:
                continue
            if abs(abx * bcy - aby * bcx) / (lab * lbc) < 0.005 and (abx * bcx + aby * bcy) / (lab * lbc) > 0.99:
                continue
            simp.append(b)
        simp.append(pts[-1])
        if is_loop and len(simp) >= 4 and math.dist(simp[0], simp[-1]) < 1e-3:
            a, b, c = simp[-2], simp[0], simp[1]
            abx, aby, bcx, bcy = b[0] - a[0], b[1] - a[1], c[0] - b[0], c[1] - b[1]
            lab, lbc = math.hypot(abx, aby), math.hypot(bcx, bcy)
            if lab > 1e-6 and lbc > 1e-6 and abs(abx * bcy - aby * bcx) / (lab * lbc) < 0.005 and (abx * bcx + aby * bcy) / (lab * lbc) > 0.99:
                simp = simp[1:-1] + [simp[1]]
        line = [[float(x), float(y)] for x, y in simp]
        L = polyline_length(line)
        if L >= min_branch_len:
            out.append(line)
            total += L
    if not out:
        line = _centreline(outline)[0]
        return [line], polyline_length(line)
    return out, total


def wall_faces(outline, holes=None) -> list[list[list[float]]]:
    """A wall's drawn faces as closed rings: its outline and each inner ring (the room side of a wall loop)."""
    rings = []
    for ring in [outline] + list(holes or []):
        if ring and len(ring) >= 3:
            rings.append([[float(p[0]), float(p[1])] for p in ring] + [[float(ring[0][0]), float(ring[0][1])]])
    return rings


def match_length(points, target, thick) -> tuple[list[list[float]], bool]:
    """The centreline made the model's length: a skeleton stops short of a wall's free ends (by about half its
    thickness each), so both ends are carried on along their own direction until the line is `target` long. Done only
    when the change is small (a thickness or 15 % of the length); otherwise the line stays as drawn and says so."""
    drawn = polyline_length(points)
    if not target or target <= 0 or drawn <= 0:
        return points, False
    diff = target - drawn
    if abs(diff) <= 0.001 * target:
        return points, True
    if abs(diff) > max(2 * thick, 0.15 * target):
        return points, False
    pts = [[float(p[0]), float(p[1])] for p in points]
    for end, nxt in ((0, 1), (len(pts) - 1, len(pts) - 2)):
        ex, ey = pts[end][0] - pts[nxt][0], pts[end][1] - pts[nxt][1]
        seg = math.hypot(ex, ey)
        if seg <= 0 or (diff < 0 and seg <= abs(diff) / 2):
            return points, False
        k = (diff / 2) / seg
        pts[end] = [pts[end][0] + ex * k, pts[end][1] + ey * k]
    return pts, abs(polyline_length(pts) - target) <= MATCH_TOL * target


def read_areas(js) -> list[dict]:
    """[{points: [[x, y], ...], score, label}] in render px from a floors answer; raises ModelError."""
    out = (js.get("outputs") or js) if isinstance(js, dict) else {}
    rows = next((out.get(k) for k in ("floors", "polygons", "rooms") if isinstance(out, dict) and isinstance(out.get(k), list)), None)
    if rows is None:
        raise ModelError(502, "the floor detector returned an invalid answer")
    areas = []
    for g in rows:
        if not isinstance(g, dict):
            raise ModelError(502, "the floor detector returned an invalid answer")
        raw = g.get("points") or g.get("polygon") or g.get("ring") or []
        pts = [[_num(p[0]), _num(p[1])] for p in raw if isinstance(p, (list, tuple)) and len(p) >= 2]
        score = _num(g.get("score", g.get("confidence")))
        if len(pts) < 3 or len(pts) != len(raw) or any(None in p for p in pts) or score is None:
            raise ModelError(502, "the floor detector returned an invalid answer")
        label = g.get("finish", g.get("label", g.get("class", g.get("subtype"))))
        areas.append({"points": pts, "score": max(0.0, min(1.0, score)), "label": str(label) if label not in (None, "") else None})
    return areas


LINEAR_RATIO = 4.0      # an outline at least this many times longer than it is wide is measured along its length
AREA_MIN_SF = 80.0      # a compact outline this large is an area (a room, a zone); smaller, one thing (a unit, a fixture)


def read_predictions(js, classes: list[str]) -> list[dict]:
    """[{points, label, score}] in image px from the platform's standard answer ({"predictions": [{label, confidence,
    bbox [l, t, w, h], polygon}]}); a box detector's own {"boxes": [...]} is read too. Raises ModelError."""
    out = (js.get("outputs") or js) if isinstance(js, dict) else {}
    rows = out.get("predictions") if isinstance(out, dict) else None
    if rows is None and isinstance(out, dict) and ("boxes" in out or "windows" in out):
        names = classes or []
        return [{"points": [[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]], "score": b[4],
                 "label": names[b[5]] if b[5] < len(names) else str(b[5])} for b in read_boxes(js, names or [str(i) for i in range(99)])]
    if not isinstance(rows, list):
        raise ModelError(502, "the model returned an answer with no predictions")
    items = []
    for p in rows:
        if not isinstance(p, dict):
            raise ModelError(502, "the model returned an invalid prediction")
        raw = p.get("polygon") or []
        if raw and not isinstance(raw[0], (list, tuple)):          # a flat [x, y, x, y, ...] ring
            raw = [raw[i:i + 2] for i in range(0, len(raw) - 1, 2)]
        pts = [[_num(q[0]), _num(q[1])] for q in raw if isinstance(q, (list, tuple)) and len(q) >= 2]
        if len(pts) < 3 or any(None in q for q in pts):
            b = [_num(v) for v in (p.get("bbox") or [])[:4]]
            if len(b) < 4 or None in b:
                raise ModelError(502, "the model returned a prediction with no outline or box")
            pts = [[b[0], b[1]], [b[0] + b[2], b[1]], [b[0] + b[2], b[1] + b[3]], [b[0], b[1] + b[3]]]
        score = _num(p.get("confidence", p.get("score")))
        label = p.get("label", p.get("class"))
        items.append({"points": pts, "score": max(0.0, min(1.0, score if score is not None else 1.0)),
                      "label": str(label) if label not in (None, "") else None})
    return items


def measure_outline(points, out_shape: str, pxf: float) -> dict:
    """How one find is quantified: a box is 1 EA; an outline long and thin is LF along its centreline (a duct, a pipe, a
    run of wall), a large compact one SF (a room, a zone), any other 1 EA (a unit, a fixture). Lengths in ft, areas SF."""
    area = polygon_area(points) / (pxf * pxf)
    if out_shape == "box":
        return {"measure": "ea", "area_sf": round(area, 2)}
    perim = polyline_length(list(points) + [points[0]]) / pxf
    q = (perim / 4.0) ** 2 - area                     # the rectangle of this perimeter and area: L, t roots of x^2 - P/2 x + A
    length = perim / 4.0 + math.sqrt(q) if q > 0 else perim / 4.0
    width = area / length if length > 0 else 0.0
    dims = {"length_ft": round(length, 2), "width_in": round(width * 12, 1), "area_sf": round(area, 2)}
    if width > 0 and length / width >= LINEAR_RATIO:
        return {"measure": "lf", **dims}
    return {"measure": "sf" if area >= AREA_MIN_SF else "ea", **dims}


def polygon_area(points) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1]))) / 2.0


def polyline_length(points) -> float:
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


# ── the call ────────────────────────────────────────────────────────────────────────────────────────────────────────
def page_pdf(source, page: int) -> bytes:
    """One page of a PDF as a PDF of its own (the wall and floors models read the vector page), stored the way it looks:
    a page kept sideways with a /Rotate flag (common in architects' sets) has the rotation baked into its drawing and the
    flag cleared, so a model that ignores the flag reads it in the same frame as the picture sent beside it and as the
    canvas (the 12-01 wall hookup read rotated sheets sideways). The project's own file is never changed."""
    import io
    import pypdf
    reader = pypdf.PdfReader(str(source))
    w = pypdf.PdfWriter()
    pg = w.add_page(reader.pages[page - 1])
    if (pg.rotation or 0) % 360:
        try:
            pg.transfer_rotation_to_content()
        except Exception:  # noqa: BLE001 - a heavy page (pypdf token limit): send it as stored, the way 1.0.15 did
            w = pypdf.PdfWriter()
            w.add_page(pypdf.PdfReader(str(source)).pages[page - 1])
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


_VISION_LONG_SIDE = 1800

_WINDOW_SYSTEM = (
    "You detect windows and storefront glazing on architectural floor plan sheets. Respond with JSON only."
)
_WINDOW_PROMPT = (
    "Locate all windows and storefront glazing runs on this floor plan image. Return JSON in this exact shape:\n"
    '{"windows": [{"bbox_norm": [x0, y0, x1, y1], "subtype": "window"|"storefront", "confidence": 0.0-1.0, "tag": "<mark or empty>"}]}\n'
    "All bbox_norm coordinates must be normalized [0.0..1.0] of image width/height with x0 < x1 and y0 < y1."
)

_WALL_SYSTEM = (
    "You detect architectural walls and partitions on floor plan sheets. Respond with JSON only."
)
_WALL_PROMPT = (
    "Trace all walls visible on this floor plan image as centrelines or outlines. Return JSON in this exact shape:\n"
    '{"walls": [{"points_norm": [[x, y], ...], "subtype": "interior"|"exterior"|"existing_poche", '
    '"confidence": 0.0-1.0, "thickness_in": 6.0}]}\n'
    "All points_norm coordinates must be normalized [0.0..1.0] of image width/height."
)


def _png_size(png: bytes) -> tuple[int, int]:
    try:
        from PIL import Image
        with Image.open(io.BytesIO(png)) as im:
            return im.size
    except Exception:  # noqa: BLE001
        return 1000, 1000


def _shrink_png(png: bytes, max_side: int = _VISION_LONG_SIDE) -> bytes:
    try:
        from PIL import Image
        with Image.open(io.BytesIO(png)) as im:
            if max(im.size) <= max_side:
                return png
            copy = im.convert("RGB")
            copy.thumbnail((max_side, max_side))
            buf = io.BytesIO()
            copy.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:  # noqa: BLE001
        return png


def predict(kind: str, png: bytes, px_per_ft: float, pdf: bytes | None = None) -> dict:
    """Run Claude/Gemini multimodal vision on one rendered sheet PNG for 'windows' or 'walls'. Raises ModelError."""
    import ai_features

    if not ai_features.vision_available():
        raise ModelError(
            402,
            "Sign in with Google or Claude in Settings → Account & AI to run AI plan models.",
            {"code": "ai_sign_in_required", "sign_in_url": "/settings#account-ai", "feature": kind},
        )

    prompt = _WINDOW_PROMPT if kind == "windows" else _WALL_PROMPT
    system = _WINDOW_SYSTEM if kind == "windows" else _WALL_SYSTEM
    try:
        js = ai_features.vision_json(
            kind,
            _shrink_png(png),
            "image/png",
            prompt,
            system=system,
            max_tokens=4096,
        )
    except ai_features.AiSignInRequired as e:
        raise ModelError(402, str(e), e.to_http_detail()) from None
    except ai_features.AiFeatureError as e:
        raise ModelError(e.status, str(e), e.to_http_detail()) from None
    except Exception as e:  # noqa: BLE001
        raise ModelError(502, str(e) or f"the {spec(kind)['noun']} could not complete") from None

    if not isinstance(js, dict):
        raise ModelError(502, f"the {spec(kind)['noun']} returned an invalid answer")

    img_w, img_h = _png_size(png)
    out = dict(js)

    if kind == "windows" and isinstance(out.get("windows"), list):
        norm_windows = []
        for w in out["windows"]:
            if not isinstance(w, dict):
                continue
            nw = dict(w)
            bn = nw.get("bbox_norm")
            if isinstance(bn, (list, tuple)) and len(bn) == 4 and "box" not in nw and "bbox" not in nw:
                nw["bbox"] = [float(bn[0]) * img_w, float(bn[1]) * img_h, float(bn[2]) * img_w, float(bn[3]) * img_h]
            if "score" not in nw and "confidence" not in nw:
                nw["score"] = 0.85
            norm_windows.append(nw)
        out["windows"] = norm_windows

    if kind == "walls" and isinstance(out.get("walls"), list):
        norm_walls = []
        for w in out["walls"]:
            if not isinstance(w, dict):
                continue
            nw = dict(w)
            pn = nw.get("points_norm")
            if isinstance(pn, (list, tuple)) and len(pn) >= 2 and "points" not in nw and "poly_pt" not in nw:
                nw["points"] = [[float(p[0]) * img_w, float(p[1]) * img_h] for p in pn if isinstance(p, (list, tuple)) and len(p) >= 2]
            on = nw.get("outline_norm")
            if isinstance(on, (list, tuple)) and len(on) >= 3 and "poly_pt" not in nw:
                nw["poly_pt"] = [[float(p[0]) * img_w, float(p[1]) * img_h] for p in on if isinstance(p, (list, tuple)) and len(p) >= 2]
            if nw.get("thickness_in") and "thickness_px" not in nw:
                try:
                    nw["thickness_px"] = float(nw["thickness_in"]) / 12.0 * float(px_per_ft)
                except (TypeError, ValueError):
                    pass
            if "score" not in nw and "confidence" not in nw and "conf" not in nw:
                nw["score"] = 0.85
            norm_walls.append(nw)
        out["walls"] = norm_walls

    return out


# ── one sheet ───────────────────────────────────────────────────────────────────────────────────────────────────────
_cache_lock = threading.Lock()


def cache_path(project_dir, kind: str) -> Path:
    return Path(project_dir) / "index" / "plan_models" / f"{kind}.json"


# ── existing walls only where the sheet says so ──────────────────────────────────────────────────────────────────────
# Review 2026-12-03 (a multifamily A101C): the wall model calls a grey-filled (poched) wall "existing_poche", and a new
# building's interior partitions are often drawn grey-filled: 352 LF came back "existing" on a new building and fell out
# of the takeoff. A poched wall is existing only on a sheet whose text says the plan shows existing or demolished work
# (a legend or keynote: EXISTING WALL, EXISTING TO REMAIN, TO BE REMOVED, DEMO/DEMOLITION, (E) WALL); everywhere else it
# is an interior wall. A general note such as "verify existing conditions" is not such a legend.
_EXISTING_LEGEND = re.compile(
    r"\bEXISTING\s+(?:[A-Z0-9-]+\s+){0,3}?(?:WALLS?|PARTITIONS?|CONSTRUCTION|TO\s+REMAIN)\b"
    r"|\b(?:TO\s+BE|BE)\s+(?:REMOVED|DEMOLISHED)\b"
    r"|\bDEMO(?:LITION|LISH|LISHED)?\b"
    r"|\(E\)\s*(?:WALLS?|PARTITIONS?)\b", re.I)


def has_existing_legend(text: str) -> bool:
    """True when a sheet's text marks existing or demolished work (see _EXISTING_LEGEND)."""
    return bool(_EXISTING_LEGEND.search(" ".join(str(text or "").split())))


def _sheet_text(source: Path, page: int) -> str:
    import pdfdoc
    with pdfdoc.open_pdf(source) as doc:
        return doc[page - 1].get_text("text") if 1 <= page <= doc.page_count else ""


def existing_walls_by_legend(walls: list[dict], legend: bool) -> int:
    """Without an existing/demo legend on the sheet, every "existing_poche" wall is an interior wall (model_kind keeps
    what the model said). Changes ``walls`` in place; -> how many were moved."""
    if legend:
        return 0
    n = 0
    for w in walls:
        if w.get("kind") == "existing_poche":
            w["kind"], w["model_kind"] = "interior", "existing_poche"
            n += 1
    return n


def refresh_wall_centrelines(project_dir, sheet_key: str, read: dict) -> dict:
    """Recompute clean rectified centrelines from already-cached wall outlines (zero model call / zero credits) when a
    saved read predates ``CENTRELINE_VERSION``. Persists the refreshed read in place when a cache file exists."""
    if not isinstance(read, dict) or read.get("centreline_v") == CENTRELINE_VERSION:
        return read
    page_pt = read.get("page_pt")
    fpp = read.get("fpp")
    walls_in = read.get("walls") or []
    if not page_pt or len(page_pt) < 2 or not fpp or not any(w.get("outline_norm") for w in walls_in):
        return read
    W, H = float(page_pt[0]), float(page_pt[1])
    pxf = float((read.get("downscaled") or {}).get("px_per_ft") or MODELS["walls"]["px_per_ft"])
    z = pxf * float(fpp)
    Ww, Hh = W * z, H * z
    if Ww <= 0 or Hh <= 0 or pxf <= 0:
        return read
    frac = lambda pts_: [[round(q[0] / Ww, 6), round(q[1] / Hh, 6)] for q in pts_]  # noqa: E731
    walls_out = []
    for w in walls_in:
        on = w.get("outline_norm")
        if not on or len(on) < 3:
            walls_out.append(dict(w))
            continue
        outline = [[float(p[0]) * Ww, float(p[1]) * Hh] for p in on]
        fn = w.get("faces_norm") or []
        holes = [[[float(p[0]) * Ww, float(p[1]) * Hh] for p in ring[:-1]] for ring in fn[1:] if len(ring) >= 4]
        branches, net_px = wall_network(outline, holes)
        main_pts = max(branches, key=polyline_length)
        nw = dict(w)
        nw["points_norm"] = frac(main_pts)
        nw["branches_norm"] = [frac(b) for b in branches]
        nw["length_ft"] = round(net_px / pxf, 2)
        nw["length_from"] = "network"
        walls_out.append(nw)
    out = {**read, "walls": [w for w in walls_out if (w.get("length_ft") or 0) > 0], "centreline_v": CENTRELINE_VERSION}
    if project_dir is not None and cache_path(project_dir, "walls").exists():
        try:
            _store(project_dir, "walls", sheet_key, out)
        except OSError:
            pass
    return out


def apply_existing_rule(project_dir, sheet_key: str, read: dict) -> dict:
    """A wall read stored before the rule (no ``existing_legend``): the rule applied to a copy, from the sheet's text."""
    if "existing_legend" in read or not any(w.get("kind") == "existing_poche" for w in read.get("walls") or []):
        return read
    import page_tools
    try:
        file, page = page_tools.parse_key(sheet_key)
        legend = has_existing_legend(_sheet_text(Path(project_dir) / "source" / Path(file).name, page))
    except Exception:  # noqa: BLE001 - a sheet whose text cannot be read keeps what the model said
        return read
    out = {**read, "walls": [dict(w) for w in read["walls"]], "existing_legend": legend}
    existing_walls_by_legend(out["walls"], legend)
    return out


def cached(project_dir, kind: str) -> dict:
    """{sheet key: read} of every sheet the model has read for this project; {} before any."""
    try:
        got = json.loads(cache_path(project_dir, kind).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(got, dict) or got.get("version") != cache_version(kind):
        return {}
    return got.get("sheets") if isinstance(got.get("sheets"), dict) else {}


def _store(project_dir, kind: str, sheet_key: str, read: dict | None) -> None:
    from project_record import doors_placed
    with _cache_lock:
        sheets = cached(project_dir, kind)
        if read is None:
            sheets.pop(sheet_key, None)
        else:
            sheets[sheet_key] = read
        doors_placed._atomic_json(cache_path(project_dir, kind), {"version": cache_version(kind), "sheets": sheets})


def source_sig(source) -> list:
    """The sheet's PDF as it is on disk (size, modified time): a read is reused only while this is unchanged."""
    st = Path(source).stat()
    return [int(st.st_size), int(st.st_mtime_ns)]


def reusable_read(project_id: str, sheet_key: str, kind: str, fpp: float | None = None) -> dict | None:
    """The stored read of this sheet when running the model again would read the same thing: the same PDF (its size and
    modified time, or for a read stored before that was kept, a file not modified since the read), the same read format
    and, when given, the same scale. A re-run then costs nothing (punch list 2026-12-04: re-running walls on A1.0
    charged the $1 wall model again for the same drawing)."""
    import page_tools
    import store
    try:
        file, page = page_tools.parse_key(sheet_key)
        canon = page_tools.sheet_key(file, page)
        project_dir = store.PROJECTS_DIR / project_id
        source = project_dir / "source" / Path(file).name
        read = cached(project_dir, kind).get(canon)
        if not isinstance(read, dict) or not source.exists():
            return None
        if MODELS.get(kind, {}).get("shape") == "lines" and read.get("centreline_v") != CENTRELINE_VERSION:
            return None
        sig = read.get("source_sig")
        if sig is not None:
            if list(sig) != source_sig(source):
                return None
        elif source.stat().st_mtime > float(read.get("at") or 0):
            return None
        if fpp is not None and read.get("fpp") and abs(float(read["fpp"]) - float(fpp)) > 1e-9 * max(1.0, float(fpp)):
            return None
        return read
    except (OSError, ValueError, TypeError):
        return None


def local_vector_fallback(source: Path, page: int, kind: str, fpp: float) -> dict:
    """Free local vector fallback when AI vision is signed out."""
    if kind == "walls":
        try:
            import served_reading
            raw = served_reading.placed(source, page - 1, "walls", fpp)
            if raw and isinstance(raw.get("walls"), list):
                return {"status": "ok", "source": "local_vector", "walls": raw["walls"]}
        except Exception:  # noqa: BLE001
            pass
    return {"status": "off", "source": "local_vector", kind: []}


def run(project_id: str, sheet_key: str, kind: str, again: bool = False) -> dict:
    """Run the model on one sheet, keep its read, and answer it (again=True: the person asked for a fresh read, the stored
    one is not reused). -> {"status": "ok" | "off" | "no_scale", ...}"""
    import door_detect
    import main
    import page_tools
    import pdfdoc
    import store
    m = spec(kind)
    st = status(kind, fresh=True)
    if not st["available"]:
        return {"status": "off", **{k: v for k, v in st.items() if k != "available"}}
    file, page = page_tools.parse_key(sheet_key)
    canon = page_tools.sheet_key(file, page)
    project_dir = store.PROJECTS_DIR / project_id
    source = project_dir / "source" / Path(file).name
    if not source.exists():
        raise ModelError(404, f"{sheet_key}: no such sheet")
    upp = door_detect._sheet_upp(main._read_annotations(project_id), sheet_key)
    if not upp and main.ensure_verified_scale(project_id, sheet_key):    # the drawing's dimensions confirm its printed scale
        upp = door_detect._sheet_upp(main._read_annotations(project_id), sheet_key)
    if not upp:
        main.note_scale_needed(project_id, sheet_key)     # the chat turn offers the printed scale as one click
        return {"status": "no_scale", "message": f"Set this sheet's scale first: the {m['noun']} reads the plan at a known size."}
    fpp = 2.0 * upp                       # feet per PDF point (canvas px = 2 pt)
    prior = None if again else reusable_read(project_id, canon, kind, fpp)
    if prior is not None:
        # the same PDF at the same scale was read before: its read answers, the model is not called (nothing charged)
        return {"status": "ok", "sheet_id": canon, "found": len(prior.get(kind) or []), "model": slug(kind), "reused": True,
                "charged_credits": 0}
    pxf = float(m["px_per_ft"])
    z = pxf * fpp                         # render px per point
    with pdfdoc.open_pdf(source) as doc:
        if not 1 <= page <= doc.page_count:
            raise ModelError(404, f"{sheet_key}: the file has {doc.page_count} page(s)")
        W, H = doc[page - 1].rect.width, doc[page - 1].rect.height
    downscaled = None
    if W * z * H * z > MAX_PIXELS:
        # a small-scale sheet (1/16", 1/32": warehouses, plants, site plans) is read at the largest render the cap allows, not
        # refused (review 2026-12-03: 2 of 22 graded sheets were 422'd). The same pxf goes to the model and to every length,
        # area and thickness below, so feet stay right
        z = (MAX_PIXELS / max(W * H, 1.0)) ** 0.5
        downscaled = {"px_per_ft": round(z / fpp, 2), "model_px_per_ft": pxf}
        pxf = z / fpp
    png = pdfdoc.render_png(source, page, scale=z)
    t0 = time.monotonic()
    js = predict(kind, png, pxf, page_pdf(source, page) if m.get("pdf") else None)
    out = (js.get("outputs") or js) if isinstance(js.get("outputs"), dict) else js
    model = out.get("model") if isinstance(out.get("model"), dict) else {}
    read = {"sheet": canon, "at": time.time(), "model": slug(kind), "model_version": str(model.get("version") or ""),
            "source_sig": source_sig(source),
            "page_pt": [round(W, 3), round(H, 3)], "fpp": fpp, **({"downscaled": downscaled} if downscaled else {}),
            **({"charged_credits": js["charged_credits"]} if "charged_credits" in js else {})}
    if m["shape"] == "generic":
        norm = lambda pts_: [[round(q[0] / z / W, 6), round(q[1] / z / H, 6)] for q in pts_]  # noqa: E731
        finds = []
        for it in read_predictions(js, m["classes"]):
            pts = it["points"]
            q = measure_outline(pts, m["out_shape"], pxf)
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            f = {"box_norm": [round(min(xs) / z / W, 6), round(min(ys) / z / H, 6), round(max(xs) / z / W, 6), round(max(ys) / z / H, 6)],
                 "kind": it["label"] or m["noun"], "score": round(it["score"], 3), **q}
            if m["out_shape"] != "box":
                f["points_norm"] = norm(pts)
            if q["measure"] == "lf":
                try:
                    f["line_norm"] = norm(centreline(pts))
                except Exception:  # noqa: BLE001 - a centreline that cannot be traced: the outline's long axis
                    f["line_norm"] = norm(_centreline(pts)[0])
            finds.append(f)
        read[kind] = finds
        n = len(finds)
    elif m["shape"] == "boxes":
        read[kind] = [{"box_norm": [round(b[0] / z / W, 6), round(b[1] / z / H, 6), round(b[2] / z / W, 6), round(b[3] / z / H, 6)],
                            "kind": m["classes"][b[5]], "score": round(b[4], 3),
                            "width_ft": round(max(b[2] - b[0], b[3] - b[1]) / pxf, 2)}
                           for b in read_boxes(js, m["classes"])]
        n = len(read[kind])
    elif m["shape"] == "areas":
        read[kind] = [{"points_norm": [[round(p[0] / z / W, 6), round(p[1] / z / H, 6)] for p in a["points"]],
                           "kind": a["label"] or "floor", "label": a["label"], "score": round(a["score"], 3),
                           "area_sf": round(polygon_area(a["points"]) / (pxf * pxf), 1)} for a in read_areas(js)]
        read[kind] = [a for a in read[kind] if a["area_sf"] > 0]
        n = len(read[kind])
    else:
        frac = lambda pts_: [[round(q[0] / z / W, 6), round(q[1] / z / H, 6)] for q in pts_]  # noqa: E731
        walls = []
        for w in read_walls(js, m["classes"]):
            # an outlined wall is measured along its whole centreline network; its faces (outline and inner rings) kept for a
            # faces takeoff; a thickness past 4 ft is not a wall's (an envelope's width) and is left out
            model_ft = w.get("length_ft") if w.get("length_ft") and w["length_ft"] > 0 else None
            branches, faces = [w["points"]], []
            if w.get("outline"):
                # every branch of the wall's centreline network (a T, a row of offices), measured whole: the model's own
                # length_ft counts one run and undercounts a connected network (review 2026-12-01, a clinic plan (A1.0))
                branches, net_px = wall_network(w["outline"], w.get("holes"))
                faces = wall_faces(w["outline"], w.get("holes"))
                length = net_px / pxf
                w["points"] = max(branches, key=polyline_length)
            else:
                length = model_ft or polyline_length(w["points"]) / pxf
            thick = w.get("thickness_in") if w.get("thickness_in") is not None else (w["thickness_px"] / pxf * 12 if w.get("thickness_px") else None)
            faces_ft = sum(polyline_length(f) for f in faces) / pxf if faces else 0.0
            walls.append({"points_norm": frac(w["points"]), "kind": m["classes"][w["cls"]], "score": round(w["score"], 3),
                          "length_ft": round(length, 2), "length_from": "network" if w.get("outline") else "model",
                          **({"model_length_ft": round(model_ft, 2)} if model_ft else {}),
                          **({"branches_norm": [frac(b) for b in branches]} if len(branches) > 1 or w.get("outline") else {}),
                          **({"faces_norm": [frac(f) for f in faces], "faces_ft": round(faces_ft, 2)} if faces else {}),
                          **({"outline_norm": frac(w["outline"])} if w.get("outline") else {}),
                          **({"thickness_in": round(thick, 1)} if thick and 0 < thick <= 48 else {})})
        read[kind] = [w for w in walls if w["length_ft"] > 0]
        read["centreline_v"] = CENTRELINE_VERSION
        if any(w["kind"] == "existing_poche" for w in read[kind]):
            try:
                read["existing_legend"] = has_existing_legend(_sheet_text(source, page))
            except Exception:  # noqa: BLE001 - the sheet's text could not be read: the model's own labels stand
                read["existing_legend"] = None
            if read["existing_legend"] is False:
                read["existing_as_interior"] = existing_walls_by_legend(read[kind], False)
        else:
            read["existing_legend"] = None
        n = len(read[kind])
    left = _keep_main_plan(project_dir, canon, kind, m, read)
    n = len(read[kind])
    _store(project_dir, kind, canon, read)
    log.info("%s %s/%s: %d finds in %.1fs", kind, project_id, canon, n, time.monotonic() - t0)
    return {"status": "ok", "sheet_id": canon, "found": n, "model": slug(kind), **left,
            **({"existing_as_interior": read["existing_as_interior"],
                "existing_note": "The model's grey-filled (existing) walls are counted as interior: the sheet has no "
                                 "existing/demolition legend."} if read.get("existing_as_interior") else {}),
            **({"charged_credits": read["charged_credits"]} if "charged_credits" in read else {})}


# models whose own drawing is the sheet's other plan: a ceiling model reads the reflected ceiling plan, a roof model the roof
NOT_FLOOR_PLAN_MODELS = re.compile(r"ceiling|rcp|roof|site|landscap|paving", re.I)


def _find_point(f: dict):
    if f.get("box_norm"):
        b = f["box_norm"]
        return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    pts = f.get("line_norm") or f.get("points_norm") or []
    if not pts:
        return None
    if f.get("line_norm") and len(pts) >= 2:
        return ((pts[0][0] + pts[-1][0]) / 2, (pts[0][1] + pts[-1][1]) / 2)
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def _keep_main_plan(project_dir, sheet_key: str, kind: str, m: dict, read: dict) -> dict:
    """Keep only the finds on the sheet's main floor plan when the sheet also draws a finish plan, a ceiling plan or
    details of the same floor (Porterville ADU A1-101, 2026-12-03: one floor taken off three times, 298 LF). The sheet's
    drawings come from their title strips (plan_views); a sheet with no titled main plan, or a read the box would empty,
    keeps every find. -> {"plan_drawing", "left_out_of_plan", "other_drawings"} for the receipt, or {}."""
    import plan_views
    import sheet_image
    finds = read.get(kind) or []
    if not finds or NOT_FLOOR_PLAN_MODELS.search(f"{kind} {m.get('noun', '')} {slug(kind)}"):
        return {}
    try:
        views = sheet_image.find_tags(Path(project_dir) / "source", sheet_key, [], linework=False).get("views") or []
    except Exception:  # noqa: BLE001 - no title strips read (set not indexed yet): every find is kept
        return {}
    boxes = plan_views.main_plan_boxes(views)
    if not boxes:
        return {}
    keep, drop = [], []
    for f in finds:
        pt = _find_point(f)
        (keep if pt is None or plan_views.in_boxes(pt, boxes) else drop).append(f)
    if not drop or not keep:
        return {}
    others = []
    for f in drop:
        i = plan_views.view_of(_find_point(f), views)
        t = views[i]["title"] if i is not None else None
        if t and t not in others:
            others.append(t)
    read[kind] = keep
    read["left_out_of_plan"] = {"plan": [b["title"] for b in boxes], "count": len(drop), "drawings": others}
    return {"plan_drawing": " / ".join(b["title"] for b in boxes), "left_out_of_plan": len(drop),
            "other_drawings": others,
            "note": (f"Kept the {len(keep)} find(s) on {' / '.join(b['title'] for b in boxes)}; left out {len(drop)} on the "
                     f"sheet's other drawings ({', '.join(others) or 'details and schedules'}), which draw the same floor again.")}


def clear(project_id: str, sheet_key: str, kind: str) -> None:
    import page_tools
    import store
    spec(kind)
    file, page = page_tools.parse_key(sheet_key)
    _store(store.PROJECTS_DIR / project_id, kind, page_tools.sheet_key(file, page), None)
