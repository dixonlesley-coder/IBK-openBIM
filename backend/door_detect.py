"""Claude/Gemini multimodal vision door detector: locates missed door swings and tags on rendered sheet PNGs
via ``ai_features.vision_json("doors", ...)`` and merges them with the sheet's door read (``door_detect_core.fuse``).

Doors found only by AI vision come in as pencil suggestions labelled "check". When the user is signed out
(``ai_features.vision_available()`` is False), the free local vector door detector (``os_reading.doors`` /
``doors_windows_takeoff``) remains active on its own.
"""
from __future__ import annotations

import io
import logging
import math
import os
import threading
import time
from pathlib import Path

import door_detect_core as core

log = logging.getLogger("otp.door_detect")
DEFAULT_SLUG = "claude-gemini-door-vision"
TIMEOUT_S = 290.0
MAX_PIXELS = 60_000_000
TILE_TRIGGER_PX = 2600       # sheets larger than this on either side are tiled into overlapping crops
TILE_OVERLAP = 0.12
VISION_LONG_SIDE = 1800
DOOR_KIND = {"single_swing": "swing", "double_swing": "pair", "cased_opening": "cased opening"}
V2_SUBTYPES = ["single_swing", "double_swing", "sliding", "pocket", "bifold", "overhead", "cased_opening"]

_DOOR_SYSTEM = (
    "You detect architectural doors (single swing, double swing, sliding, pocket, bifold, overhead, cased opening) "
    "and their door tags on construction floor plans. Respond with JSON only."
)
_DOOR_PROMPT = (
    "Locate all doors visible on this floor plan image. Return JSON in this exact shape:\n"
    '{"doors": [{"x_norm": 0.0-1.0, "y_norm": 0.0-1.0, "w_norm": 0.0-1.0, "h_norm": 0.0-1.0, '
    '"tag": "<door tag or empty>", "swing": "single_swing|double_swing|sliding|pocket|bifold|overhead|cased_opening", '
    '"confidence": 0.0-1.0}]}\n'
    "x_norm and y_norm are the top-left corner of the door opening/swing bounding box as fractions of image width/height; "
    "w_norm and h_norm are the normalized width and height."
)


class DoorDetectError(Exception):
    def __init__(self, status: int, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status = status
        self.detail = detail


def slug() -> str:
    return (os.getenv("OTP_DOOR_DETECT_MODEL", "") or DEFAULT_SLUG).strip()


def tool_name() -> str:
    return slug().replace("-", "_") + "_predict"


def warm(slug_: str | None = None) -> None:
    """No-op for multimodal API vision (no GPU cold-start warmup needed)."""
    return None


def mode() -> str:
    """'vision' when AI vision is ready and OTP_DOOR_DETECT != off, else 'off'."""
    if os.getenv("OTP_DOOR_DETECT", "").strip().lower() == "off":
        return "off"
    try:
        import ai_features
        return "vision" if ai_features.vision_available() else "off"
    except Exception:  # noqa: BLE001
        return "off"


def status() -> dict:
    """Whether the AI vision door detector can run: {available, reason?, message?, model?}. Never raises."""
    if os.getenv("OTP_DOOR_DETECT", "").strip().lower() == "off":
        return {"available": False, "reason": "off",
                "message": "Using local vector and OCR door detection."}
    if mode() == "off":
        return {"available": False, "reason": "signed_out",
                "message": "Sign in with Google or Claude in Settings → Account & AI for AI vision door detection; local vector detection remains active."}
    return {"available": True, "model": slug()}


def priced() -> dict:
    return {"title": "AI vision door detector", "price_usd": None, "model": slug()}


def run_allowed(headers, sheets: int) -> bool:
    """AI vision runs using the user's own Google/Claude sign-in with no per-sheet billing gate."""
    return mode() != "off"


OPENING_HALF_FT = 0.5
PAIR_JAMB_FT = 0.35
PAIR_OFFSET_FT = 0.35
PAIR_SIZE_RATIO = 0.6


def pair_leaves(leaves: list, px_per_ft: float) -> list:
    """Two single leaves of one double door: their opening lines (p1-p2) collinear on one wall, about the same width, and
    meeting end to end where the leaves close on each other."""
    def length(sg):
        return math.hypot(sg[1][0] - sg[0][0], sg[1][1] - sg[0][1])
    out, used = [], set()
    jamb, off = PAIR_JAMB_FT * px_per_ft, PAIR_OFFSET_FT * px_per_ft
    for i, (sa, ba) in enumerate(leaves):
        if i in used:
            continue
        la = length(sa)
        if la <= 0:
            continue
        ux, uy = (sa[1][0] - sa[0][0]) / la, (sa[1][1] - sa[0][1]) / la
        for j in range(i + 1, len(leaves)):
            if j in used:
                continue
            sb, bb = leaves[j]
            lb = length(sb)
            if lb <= 0 or min(la, lb) < PAIR_SIZE_RATIO * max(la, lb):
                continue
            vx, vy = (sb[1][0] - sb[0][0]) / lb, (sb[1][1] - sb[0][1]) / lb
            if abs(ux * vy - uy * vx) > 0.1:
                continue
            if any(abs((q[0] - sa[0][0]) * uy - (q[1] - sa[0][1]) * ux) > off for q in sb):
                continue
            if min(math.hypot(p[0] - q[0], p[1] - q[1]) for p in sa for q in sb) > jamb:
                continue
            ta = sorted(((q[0] - sa[0][0]) * ux + (q[1] - sa[0][1]) * uy) for q in sa)
            tb = sorted(((q[0] - sa[0][0]) * ux + (q[1] - sa[0][1]) * uy) for q in sb)
            if min(ta[1], tb[1]) - max(ta[0], tb[0]) > jamb:
                continue
            out.append((leaves[i], leaves[j]))
            used.update((i, j))
            break
    return out


def _image_size(png: bytes) -> tuple[int, int]:
    try:
        from PIL import Image
        with Image.open(io.BytesIO(png)) as im:
            return im.size
    except Exception:  # noqa: BLE001
        return 1000, 1000


def _resize_png_if_needed(png: bytes, max_side: int = VISION_LONG_SIDE) -> bytes:
    try:
        from PIL import Image
        with Image.open(io.BytesIO(png)) as im:
            w, h = im.size
            if max(w, h) <= max_side:
                return png
            copy = im.convert("RGB")
            copy.thumbnail((max_side, max_side))
            buf = io.BytesIO()
            copy.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:  # noqa: BLE001
        return png


def _call_vision_tiles(png: bytes, img_w: int, img_h: int) -> list[dict]:
    """Call ai_features.vision_json on the sheet (or 2x2 overlapping tiles when very large)."""
    import ai_features

    def _query(tile_bytes: bytes) -> list[dict]:
        ans = ai_features.vision_json(
            "doors",
            _resize_png_if_needed(tile_bytes),
            "image/png",
            _DOOR_PROMPT,
            system=_DOOR_SYSTEM,
            max_tokens=4096,
        )
        if isinstance(ans, list):
            return [d for d in ans if isinstance(d, dict)]
        if isinstance(ans, dict):
            rows = ans.get("doors") or ans.get("openings") or []
            return [d for d in rows if isinstance(d, dict)] if isinstance(rows, list) else []
        raise DoorDetectError(502, "the door detector returned an unreadable answer")

    if max(img_w, img_h) <= TILE_TRIGGER_PX:
        return _query(png)

    from PIL import Image
    with Image.open(io.BytesIO(png)) as im:
        im = im.convert("RGB")
        mx, my = img_w / 2.0, img_h / 2.0
        ox, oy = img_w * TILE_OVERLAP, img_h * TILE_OVERLAP
        crops = [
            (0, 0, int(mx + ox), int(my + oy)),
            (int(mx - ox), 0, img_w, int(my + oy)),
            (0, int(my - oy), int(mx + ox), img_h),
            (int(mx - ox), int(my - oy), img_w, img_h),
        ]
        all_doors: list[dict] = []
        for x0, y0, x1, y1 in crops:
            cw, ch = max(1, x1 - x0), max(1, y1 - y0)
            buf = io.BytesIO()
            im.crop((x0, y0, x1, y1)).save(buf, format="PNG")
            for d in _query(buf.getvalue()):
                nd = dict(d)
                if all(k in nd for k in ("x_norm", "y_norm", "w_norm", "h_norm")):
                    nd["x_norm"] = (x0 + float(nd["x_norm"]) * cw) / img_w
                    nd["y_norm"] = (y0 + float(nd["y_norm"]) * ch) / img_h
                    nd["w_norm"] = float(nd["w_norm"]) * cw / img_w
                    nd["h_norm"] = float(nd["h_norm"]) * ch / img_h
                elif isinstance(nd.get("bbox_norm"), (list, tuple)) and len(nd["bbox_norm"]) == 4:
                    b = [float(v) for v in nd["bbox_norm"]]
                    nd["bbox_norm"] = [
                        (x0 + b[0] * cw) / img_w,
                        (y0 + b[1] * ch) / img_h,
                        (x0 + b[2] * cw) / img_w,
                        (y0 + b[3] * ch) / img_h,
                    ]
                all_doors.append(nd)
        return all_doors


def _subtype_index(raw_swing: str, classes: list[str]) -> int:
    s = str(raw_swing or "single_swing").strip().lower().replace(" ", "_").replace("-", "_")
    aliases = {
        "swing": "single_swing",
        "single": "single_swing",
        "pair": "double_swing",
        "double": "double_swing",
        "cased": "cased_opening",
        "opening": "cased_opening",
    }
    s = aliases.get(s, s)
    if s in classes:
        return classes.index(s)
    return 0


def predict(png: bytes, px_per_ft: float) -> dict:
    """Detect doors on a rendered sheet PNG via ai_features.vision_json('doors', ...).
    Returns {"boxes": [[x0, y0, x1, y1, score, class_idx], ...], "classes": [...], "doors": [...]}.
    Raises DoorDetectError."""
    import ai_features

    if os.getenv("OTP_DOOR_DETECT", "").strip().lower() == "off":
        raise DoorDetectError(503, "AI vision door detector is turned off (OTP_DOOR_DETECT=off)")
    if not ai_features.vision_available():
        raise DoorDetectError(402, "Sign in with Google or Claude in Settings → Account & AI to run the door detector.",
                              {"code": "ai_sign_in_required", "sign_in_url": "/settings#account-ai"})

    img_w, img_h = _image_size(png)
    try:
        items = _call_vision_tiles(png, img_w, img_h)
    except ai_features.AiSignInRequired as e:
        raise DoorDetectError(402, str(e), e.to_http_detail()) from None
    except ai_features.AiFeatureError as e:
        raise DoorDetectError(e.status, str(e), e.to_http_detail()) from None
    except DoorDetectError:
        raise
    except Exception as e:  # noqa: BLE001
        raise DoorDetectError(502, str(e) or "AI vision door detection failed") from None

    classes = list(V2_SUBTYPES)
    boxes: list[list] = []
    half = OPENING_HALF_FT * float(px_per_ft)
    leaves = []

    for d in items:
        cls_idx = _subtype_index(d.get("swing") or d.get("subtype") or d.get("kind") or "single_swing", classes)
        conf = float(d.get("confidence") if d.get("confidence") is not None else d.get("conf") or d.get("score") or 0.85)
        conf = max(0.0, min(1.0, conf))

        p1, p2 = d.get("p1"), d.get("p2")
        seg = None
        box_px = None
        if all(isinstance(q, list) and len(q) == 2 for q in (p1, p2)):
            seg = ((float(p1[0]), float(p1[1])), (float(p2[0]), float(p2[1])))
            box_px = [min(p1[0], p2[0]) - half, min(p1[1], p2[1]) - half, max(p1[0], p2[0]) + half, max(p1[1], p2[1]) + half]
        elif all(k in d for k in ("x_norm", "y_norm", "w_norm", "h_norm")):
            x0 = float(d["x_norm"]) * img_w
            y0 = float(d["y_norm"]) * img_h
            x1 = x0 + max(0.0, float(d["w_norm"])) * img_w
            y1 = y0 + max(0.0, float(d["h_norm"])) * img_h
            box_px = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
        elif isinstance(d.get("bbox_norm"), (list, tuple)) and len(d["bbox_norm"]) == 4:
            b = [float(v) for v in d["bbox_norm"]]
            box_px = [min(b[0], b[2]) * img_w, min(b[1], b[3]) * img_h, max(b[0], b[2]) * img_w, max(b[1], b[3]) * img_h]
        elif isinstance(d.get("bbox_pt") or d.get("box") or d.get("xyxy"), (list, tuple)):
            raw_b = d.get("bbox_pt") or d.get("box") or d.get("xyxy")
            if len(raw_b) == 4:
                box_px = [float(v) for v in raw_b]

        if not box_px or box_px[2] <= box_px[0] or box_px[3] <= box_px[1]:
            continue
        box = [box_px[0], box_px[1], box_px[2], box_px[3], conf, cls_idx]
        if seg is not None and classes[cls_idx] == "single_swing":
            leaves.append((seg, box))
        boxes.append(box)

    if leaves:
        pair_cls = classes.index("double_swing")
        for (s1, b1), (s2, b2) in pair_leaves(leaves, float(px_per_ft)):
            pts = [*s1, *s2]
            boxes = [b for b in boxes if b is not b1 and b is not b2]
            boxes.append([min(q[0] for q in pts) - half, min(q[1] for q in pts) - half,
                          max(q[0] for q in pts) + half, max(q[1] for q in pts) + half,
                          max(b1[4], b2[4]), pair_cls])

    if len(boxes) > 1:
        boxes = core.merge_boxes(boxes, core.SETTINGS["detect"]["merge_overlap"])

    return {"doors": items, "boxes": boxes, "classes": classes}


def _sheet_upp(ann: dict, key: str) -> float | None:
    import page_tools
    canon = page_tools.sheet_key(*page_tools.parse_key(key))
    for s in ann.get("sheets") or []:
        if isinstance(s, dict) and isinstance(s.get("sheet_id"), str) and page_tools.sheet_key(*page_tools.parse_key(s["sheet_id"])) == canon:
            v = s.get("units_per_px")
            return float(v) if isinstance(v, (int, float)) and v > 0 else None
    return None


def indexed_doors(project_dir: Path, sheet_key: str, fpp: float | None = None) -> list[dict] | None:
    """The Plan Indexer's doors on the sheet ({at_norm, width_in, ...}), or None when the indexer has not read it."""
    import page_tools
    import served_reading
    file, page = page_tools.parse_key(sheet_key)
    try:
        read = served_reading.placed(Path(project_dir) / "source" / Path(file).name, page - 1, "doors", fpp)
    except served_reading.NotIndexed:
        return None
    except Exception:  # noqa: BLE001
        return None
    if not read or "doors" not in read:
        return None
    try:
        from project_record.door_suite import reviewed_read
        read = reviewed_read(project_dir, sheet_key, read)
    except Exception:  # noqa: BLE001
        pass
    from project_record import doors_placed
    return doors_placed.plan_door_rows(read)


V2_MIN_SCORE = 0.5


def v2_settings(classes) -> dict:
    """door_detect_core.fuse's settings for vision classes (every class at V2_MIN_SCORE, no swing-box pass)."""
    if not classes or list(classes) == list(core.SETTINGS["model"]["classes"]):
        return core.SETTINGS
    fusion = {**core.SETTINGS["fusion"], "class_minimums": {str(i): V2_MIN_SCORE for i in range(len(classes))},
              "agree_classes": tuple(range(len(classes))), "swing_box": {**core.SETTINGS["fusion"]["swing_box"], "off": True}}
    return {**core.SETTINGS, "fusion": fusion}


_RUNS: dict = {}
_RUNS_LOCK = threading.Lock()
RECENT_S = 600.0


def model_doors(project_id: str, sheet_key: str, fuse_drawn: bool = False) -> dict:
    """Run AI vision door detection on one sheet, sharing results across callers within RECENT_S."""
    import copy
    from concurrent.futures import Future
    import store
    key = (str(store.PROJECTS_DIR / project_id), sheet_key, bool(fuse_drawn))
    with _RUNS_LOCK:
        hit = _RUNS.get(key)
        if hit and time.monotonic() - hit[0] < RECENT_S:
            fut, mine = hit[1], False
        else:
            fut, mine = Future(), True
            _RUNS[key] = (time.monotonic(), fut)
    if not mine:
        return copy.deepcopy(fut.result())
    try:
        res = _model_doors(project_id, sheet_key, fuse_drawn)
    except BaseException as e:
        with _RUNS_LOCK:
            _RUNS.pop(key, None)
        fut.set_exception(e)
        raise
    if not isinstance(res, dict) or res.get("status") not in (None, "ok"):
        with _RUNS_LOCK:
            _RUNS.pop(key, None)
    fut.set_result(res)
    return copy.deepcopy(res)


def start_model_doors(project_id: str, sheet_key: str) -> None:
    """Start the door model on the sheet in the background; never raises, never waits."""
    def go():
        try:
            model_doors(project_id, sheet_key)
        except Exception:  # noqa: BLE001
            log.info("door model prestart on %s/%s failed", project_id, sheet_key, exc_info=True)
    threading.Thread(target=go, name="door-model-prestart", daemon=True).start()


def _model_doors(project_id: str, sheet_key: str, fuse_drawn: bool = False) -> dict:
    """Find doors on one sheet via AI vision that the Plan Indexer or local vector reader missed. Writes nothing."""
    import main
    import page_tools
    import pdfdoc
    import store
    st = status()
    if not st["available"]:
        return {"status": "off", **{k: v for k, v in st.items() if k != "available"}}
    file, page = page_tools.parse_key(sheet_key)
    project_dir = store.PROJECTS_DIR / project_id
    source = project_dir / "source" / Path(file).name
    if not source.exists():
        from agent_core import sheet_input
        try:
            sheet_key = sheet_input._resolve(project_id, sheet_key, sheet_input._sheet_keys(project_id))
        except sheet_input.SheetInputError as e:
            raise DoorDetectError(404, str(e)) from None
        file, page = page_tools.parse_key(sheet_key)
        source = project_dir / "source" / Path(file).name
    upp = _sheet_upp(main._read_annotations(project_id), sheet_key)
    if not upp and main.ensure_verified_scale(project_id, sheet_key):
        upp = _sheet_upp(main._read_annotations(project_id), sheet_key)
    if not upp:
        return {"status": "no_scale", "message": "Set this sheet's scale first: the detector reads doors at a known size."}
    reader = indexed_doors(project_dir, sheet_key, 2.0 * upp)
    drawn = _drawn_door_boxes(project_id, sheet_key, 2.0 * upp) if reader is None and fuse_drawn else None
    alone = reader is None and drawn is None
    reader = reader or []
    fpp = 2.0 * upp
    ppf = 1.0 / fpp
    pxf = float(core.SETTINGS["detect"]["px_per_ft"])
    z = pxf * fpp
    with pdfdoc.open_pdf(source) as doc:
        if not 1 <= page <= doc.page_count:
            raise DoorDetectError(404, f"{sheet_key}: the file has {doc.page_count} page(s)")
        pg = doc[page - 1]
        W, H = pg.rect.width, pg.rect.height
        rotation = int(getattr(pg, "rotation", 0) or 0) % 360
    if W * z * H * z > MAX_PIXELS:
        z = (MAX_PIXELS / max(W * H, 1.0)) ** 0.5
        pxf = z / fpp
    reader_boxes = [core.reader_box((d["at_norm"][0] * W, d["at_norm"][1] * H), d.get("width_in") or 36, ppf) for d in reader]
    reader_boxes += [[c[0] * W, c[1] * H, c[2] * W, c[3] * H] for c in (turn_box_norm(b, rotation) for b in drawn or [])]
    png = pdfdoc.render_png(source, page, scale=z)
    t0 = time.monotonic()
    js = predict(png, pxf)
    det = [[b[0] / z, b[1] / z, b[2] / z, b[3] / z, float(b[4]), int(b[5])] for b in js["boxes"]]
    fused = core.fuse(reader_boxes, det, ppf, v2_settings(js.get("classes")))
    classes = js.get("classes") or core.SETTINGS["model"]["classes"]
    name = lambda i: classes[i] if 0 <= i < len(classes) else str(i)  # noqa: E731
    doors = [{"at_norm": [round((b[0] + b[2]) / 2 / W, 6), round((b[1] + b[3]) / 2 / H, 6)],
              "box_norm": [round(b[0] / W, 6), round(b[1] / H, 6), round(b[2] / W, 6), round(b[3] / H, 6)],
              "kind": DOOR_KIND.get(name(b[5]), name(b[5]).replace("_", " ")),
              "detected_as": name(b[5]), "score": round(b[4], 3)}
             for b in fused["added"]]
    import existing_zone
    gone = existing_zone.flags(project_id, sheet_key, [d["at_norm"] for d in doors])
    existing = sum(gone)
    doors = [d for d, f in zip(doors, gone) if not f]
    import doors_windows_takeoff as dwt
    spots = dwt._walkin_words(project_dir, sheet_key) if doors else []
    page_ft = [W * fpp, H * fpp]
    walkin = [d for d in doors if spots and dwt._near_walkin({"at": d["at_norm"], "page_ft": page_ft}, spots)]
    doors = [d for d in doors if d not in walkin]
    log.info("door detect %s/%s: %d boxes, %d indexed doors, %d found in %.1fs", project_id, sheet_key, len(det),
             len(reader), len(doors), time.monotonic() - t0)
    return {"status": "ok", "sheet_id": sheet_key, "doors": doors, "reader_doors": len(reader_boxes), "agreed": len(fused["agreed"]),
            "fused_with": "plan_indexer" if reader else ("open_source_reader" if drawn is not None else "none"),
            "detector_boxes": len(det), "already_found": len(det) - len(fused["added"]), "model": slug(),
            **({"left_out_existing": existing} if existing else {}),
            **({"left_out_walkin": len(walkin), "walkin_note": "walk-in box door(s) (usually by the equipment vendor): not counted"}
               if walkin else {}),
            "note": ("Doors from AI vision door detection (no Plan Indexer read of this sheet to compare with): each is a suggestion to check."
                     if alone else "Doors the door reader did not find drawn on this sheet, from AI vision: each is a suggestion to check."
                     if drawn is not None else "Doors the Plan Indexer's door read does not have, from AI vision: each is a suggestion to check.")}


def turn_box_norm(box, rotation: int) -> list:
    """A box in fractions of the unrotated page -> the same box in fractions of the page as drawn."""
    x0, y0, x1, y1 = (float(v) for v in box)
    r = int(rotation or 0) % 360
    if r == 90:
        return [1 - y1, x0, 1 - y0, x1]
    if r == 180:
        return [1 - x1, 1 - y1, 1 - x0, 1 - y0]
    if r == 270:
        return [y0, 1 - x1, y1, 1 - x0]
    return [x0, y0, x1, y1]


def _drawn_door_boxes(project_id: str, sheet_key: str, fpp: float) -> list | None:
    """The boxes (page fractions) of the doors the open-source door reader finds drawn on the sheet."""
    import os_reading
    try:
        got = os_reading.doors(project_id, sheet_key, fpp)
    except (FileNotFoundError, os_reading.Unavailable):
        return None
    return [d["bbox_norm"] for d in got.get("doors") or [] if isinstance(d.get("bbox_norm"), list) and len(d["bbox_norm"]) == 4]
