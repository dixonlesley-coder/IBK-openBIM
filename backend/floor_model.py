"""AI vision floor/room detection via Claude/Gemini multimodal vision (``ai_features.vision_json("rooms", ...)``).

Renders ONE plan page to PNG, extracts text room labels from the page, and asks Claude/Gemini to return
room boundary polygons (``rooms: [{name, label, polygon_norm: [[x,y],...], confidence}]``). Results are
converted into the standard ``FeatureCollection`` (``visual_norm`` frame) and candidate rows for
``agent_runtime.candidates.register`` (kind ``floor_model``).

When the user is signed out (``ai_features.vision_available()`` is False), ``mode()`` is ``"off"`` and
floors are traced locally from wall lines / flood detection.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import threading
import time
import uuid
from pathlib import Path

JOBS_KEY = "_floor_model_jobs"
JOB_TTL_S = 7 * 24 * 3600
TIMEOUT_S = 30.0
MAX_JOBS = 200
PUBLISH_VERSION = 9
VISION_LONG_SIDE = 1600

NOT_ON_ACCOUNT = "AI vision room detection is signed out; rooms are traced locally from the wall lines"
MODEL_LOG_NAME = "claude-gemini-rooms"

_LOCAL_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()
_RESULT_CACHE: dict[str, dict] = {}

_ROOM_SYSTEM = (
    "You detect enclosed architectural rooms and floor areas on floor plan sheets. "
    "Respond with JSON only, no markdown or commentary."
)


def _room_prompt(labels: list[str]) -> str:
    hint = f" Visible room labels/tags on this sheet include: {', '.join(labels[:80])}." if labels else ""
    return (
        "Detect every enclosed room / floor area polygon on this floor plan image." + hint + "\n"
        "Return JSON in this exact shape:\n"
        '{"rooms": [{"name": "<room name>", "label": "<room number or tag>", '
        '"polygon_norm": [[x, y], ...], "confidence": 0.0-1.0}]}\n'
        "Each polygon_norm must have >= 3 vertices with normalized coordinates [0.0..1.0] of image width/height."
    )


class FloorModelError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def mode() -> str:
    """'vision' when AI vision is available and OTP_FLOOR_MODEL != off, else 'off'."""
    if os.getenv("OTP_FLOOR_MODEL", "").strip().lower() == "off":
        return "off"
    try:
        import ai_features
        return "vision" if ai_features.vision_available() else "off"
    except Exception:  # noqa: BLE001
        return "off"


def configured() -> bool:
    return mode() != "off" and not not_on_account()


ABSENT_RECHECK_S = 600.0
_ABSENT: dict = {"until": 0.0, "logged": False}


def not_on_account() -> bool:
    return time.monotonic() < _ABSENT["until"]


def note_absent(status: int = 404) -> None:
    _ABSENT["until"] = time.monotonic() + ABSENT_RECHECK_S
    _AVAILABLE.update(ok=False, until=_ABSENT["until"])


AVAILABLE_UP_S, AVAILABLE_DOWN_S, AVAILABLE_PROBE_S = 300.0, 120.0, 4.0
_AVAILABLE: dict = {"ok": None, "until": 0.0}


def available(transport=None) -> bool:
    """configured() and not marked down recently. Never raises."""
    if not configured():
        return False
    now = time.monotonic()
    if _AVAILABLE["ok"] is False and now < _AVAILABLE["until"]:
        return False
    return True


def mark_down() -> None:
    _AVAILABLE.update(ok=False, until=time.monotonic() + AVAILABLE_DOWN_S)


def FLOOR_SLUG() -> str:  # noqa: N802
    return "claude-gemini-rooms"


def page_pdf(source_pdf: Path, page: int) -> bytes:
    """One page as its own PDF (rotation and crop box kept)."""
    import io
    from pypdf import PdfReader, PdfWriter
    src = PdfReader(source_pdf)
    if not 0 <= page < len(src.pages):
        raise IndexError(f"page {page + 1} of {len(src.pages)}")
    out = PdfWriter()
    out.add_page(src.pages[page])
    try:
        out.compress_identical_objects(remove_identicals=True, remove_orphans=True)
    except Exception:  # noqa: BLE001
        logging.getLogger("spline").info("page %s of %s sent without object dedupe", page + 1, source_pdf.name, exc_info=True)
        out = PdfWriter()
        out.add_page(src.pages[page])
    buf = io.BytesIO()
    out.write(buf)
    return buf.getvalue()


def _extract_room_labels(source_pdf: Path, page: int) -> tuple[list[str], float, float]:
    """Extract readable room labels/numbers and page dimensions (W, H) in points."""
    import pdfdoc
    with pdfdoc.open_pdf(source_pdf) as doc:
        if not 0 <= page < doc.page_count:
            raise IndexError(f"page {page + 1} of {doc.page_count}")
        pg = doc[page]
        W, H = float(pg.rect.width), float(pg.rect.height)
        words = pg.get_text("words") or []
    labels: list[str] = []
    seen: set[str] = set()
    for w in words:
        tok = str(w[4] if len(w) > 4 else "").strip()
        if not tok or len(tok) > 24 or tok in seen:
            continue
        if any(ch.isalnum() for ch in tok):
            seen.add(tok)
            labels.append(tok)
            if len(labels) >= 120:
                break
    return labels, W, H


def _poly_area_norm(pts: list[list[float]]) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1]))) / 2.0


def _rooms_to_feature_collection(raw_rooms: list[dict], W: float, H: float, ppf: float | None) -> dict:
    features = []
    total_sf = 0.0
    scale_sf = (W * H * float(ppf) * float(ppf)) if (ppf and ppf > 0) else 0.0
    for idx, r in enumerate(raw_rooms):
        if not isinstance(r, dict):
            continue
        raw_poly = r.get("polygon_norm") or r.get("polygon") or r.get("points") or []
        pts: list[list[float]] = []
        for p in raw_poly:
            if not isinstance(p, (list, tuple)) or len(p) < 2:
                continue
            try:
                x, y = float(p[0]), float(p[1])
            except (TypeError, ValueError):
                continue
            if math.isfinite(x) and math.isfinite(y):
                pts.append([round(max(0.0, min(1.0, x)), 5), round(max(0.0, min(1.0, y)), 5)])
        if len(pts) < 3:
            continue
        if pts[0] != pts[-1]:
            pts = pts + [list(pts[0])]
        area_sf = round(_poly_area_norm(pts[:-1]) * scale_sf, 2) if scale_sf else None
        if area_sf:
            total_sf += area_sf
        label = str(r.get("label") or r.get("name") or "").strip()
        features.append({
            "type": "Feature",
            "id": f"room_{idx}",
            "geometry": {"type": "Polygon", "coordinates": [pts]},
            "properties": {
                "index": idx,
                "area_sf": area_sf,
                "source": "room",
                "label": label,
                "name": str(r.get("name") or "").strip(),
                "confidence": r.get("confidence", 0.85),
            },
        })
    return {
        "type": "FeatureCollection",
        "properties": {
            "model": MODEL_LOG_NAME,
            "total_sf": round(total_sf, 1),
            "frame": "visual_norm",
        },
        "features": features,
    }


def detect_rooms_vision(source_pdf: Path, page: int, ppf: float | None = None) -> dict:
    """Synchronously run AI vision room detection on one page and return a GeoJSON FeatureCollection."""
    import ai_features
    import pdfdoc

    labels, W, H = _extract_room_labels(source_pdf, page)
    scale = min(3.0, max(1.0, VISION_LONG_SIDE / max(W, H, 1.0)))
    png = pdfdoc.render_png(source_pdf, page + 1, scale=scale)
    ans = ai_features.vision_json(
        "rooms",
        png,
        "image/png",
        _room_prompt(labels),
        system=_ROOM_SYSTEM,
        max_tokens=4096,
    )
    if isinstance(ans, dict) and ans.get("type") == "FeatureCollection" and isinstance(ans.get("features"), list):
        return ans
    raw_rooms = ans.get("rooms") if isinstance(ans, dict) else (ans if isinstance(ans, list) else [])
    if not isinstance(raw_rooms, list):
        raise FloorModelError(502, "AI vision room detector returned an unreadable response")
    return _rooms_to_feature_collection(raw_rooms, W, H, ppf)


def local_room_fallback(source_pdf: Path, page: int, ppf: float | None = None) -> dict:
    """Free local vector/flood room detection fallback when AI vision is signed out."""
    try:
        import os_reading
        sheet = f"{source_pdf.name}#{page + 1}" if page > 0 else source_pdf.name
        got = os_reading.rooms(source_pdf.parent.parent.name, sheet, ppf)
        feats = []
        for idx, r in enumerate(got.get("rooms") or []):
            pts = r.get("verts_norm") or []
            if len(pts) < 3:
                continue
            ring = [list(p) for p in pts] + [list(pts[0])]
            feats.append({
                "type": "Feature",
                "id": f"local_{idx}",
                "geometry": {"type": "Polygon", "coordinates": [ring]},
                "properties": {"index": idx, "area_sf": r.get("area_sf"), "source": "room", "label": r.get("label") or ""},
            })
        return {"type": "FeatureCollection", "properties": {"model": "local_vector", "total_sf": 0.0, "frame": "visual_norm"}, "features": feats}
    except Exception:  # noqa: BLE001
        return {"type": "FeatureCollection", "properties": {"model": "local_vector", "total_sf": 0.0, "frame": "visual_norm"}, "features": []}


def _run_job(job_id: str, cache_key: str, source_pdf: Path, page: int, ppf: float | None) -> None:
    started = time.time()
    with _JOBS_LOCK:
        if job_id in _LOCAL_JOBS:
            _LOCAL_JOBS[job_id]["status"] = "running"
            _LOCAL_JOBS[job_id]["started"] = started
    try:
        fc = detect_rooms_vision(source_pdf, page, ppf)
        finished = time.time()
        payload = {
            "id": job_id,
            "status": "done",
            "rooms": fc,
            "created": started,
            "started": started,
            "finished": finished,
            "seconds": round(finished - started, 3),
        }
        with _JOBS_LOCK:
            _RESULT_CACHE[cache_key] = fc
            _LOCAL_JOBS[job_id] = payload
    except Exception as exc:  # noqa: BLE001
        finished = time.time()
        with _JOBS_LOCK:
            _LOCAL_JOBS[job_id] = {
                "id": job_id,
                "status": "failed",
                "error": str(exc) or type(exc).__name__,
                "created": started,
                "started": started,
                "finished": finished,
            }


def start(source_pdf: Path, page: int, ppf: float | None, transport=None, project_id: str | None = None) -> dict:
    """Start AI vision room detection on one page -> {id, status, position}."""
    if not configured():
        raise FloorModelError(503, "AI vision room detection requires Google or Claude sign-in")
    data = page_pdf(source_pdf, page)
    cache_key = hashlib.sha256(data + f"|{ppf or 0:.6f}".encode()).hexdigest()
    job_id = f"vis_{uuid.uuid4().hex[:16]}"
    now = time.time()
    with _JOBS_LOCK:
        cached_fc = _RESULT_CACHE.get(cache_key)
        if cached_fc is not None:
            _LOCAL_JOBS[job_id] = {
                "id": job_id,
                "status": "done",
                "rooms": cached_fc,
                "created": now,
                "started": now,
                "finished": now,
                "seconds": 0.0,
            }
            return {"id": job_id, "status": "done", "position": 0}
        _LOCAL_JOBS[job_id] = {"id": job_id, "status": "queued", "created": now}
    threading.Thread(target=_run_job, args=(job_id, cache_key, source_pdf, page, ppf), name=f"rooms-{job_id}", daemon=True).start()
    return {"id": job_id, "status": "queued", "position": 0}


def _log(usd: float, latency_ms: int, project_id: str | None) -> None:
    import ai_context
    import ai_log
    ai_log.log_call(model=MODEL_LOG_NAME, kind="floor_model", project_id=project_id, user=ai_context.USER.get() or None,
                    latency_ms=latency_ms, usd=float(usd or 0.0))


def health(transport=None) -> dict:
    """What /api/reading/health reports: mode and status. Never raises."""
    m = mode()
    if m == "off":
        return {"mode": "off", "model": None, "status": "off",
                "reason": "Sign in with Google or Claude in Settings → Account & AI for AI room detection; rooms are traced locally from the wall lines."}
    return {"mode": m, "model": MODEL_LOG_NAME, "status": "on"}


def status(job_id: str, transport=None) -> dict:
    with _JOBS_LOCK:
        rec = _LOCAL_JOBS.get(job_id)
    if rec is None:
        raise FloorModelError(404, f"floor model job {job_id!r} not found")
    return dict(rec)


def click(job_id: str, x: float, y: float, transport=None) -> dict:
    st = status(job_id, transport=transport)
    if st.get("status") != "done":
        raise FloorModelError(409, f"floor model job {job_id!r} is {st.get('status')}")
    feats = (st.get("rooms") or {}).get("features") or []
    try:
        from shapely.geometry import Point, shape
        pt = Point(float(x), float(y))
        matches = []
        for f in feats:
            try:
                geom = shape(f["geometry"])
                if geom.is_valid and not geom.is_empty and geom.covers(pt):
                    matches.append((geom.area, f))
            except Exception:  # noqa: BLE001
                continue
        if matches:
            _, best = min(matches, key=lambda item: item[0])
            return {"source": best.get("properties", {}).get("source", "room"), "feature": best}
    except ImportError:
        pass
    return {"source": None, "feature": None}


def remember(ann: dict, job_id: str, sheet_id: str, owner: str, before: dict) -> None:
    jobs = ann.setdefault(JOBS_KEY, {})
    now = time.time()
    for k in [k for k, v in jobs.items() if now - v.get("created", 0) > JOB_TTL_S]:
        del jobs[k]
    while len(jobs) >= MAX_JOBS:
        del jobs[min(jobs, key=lambda k: jobs[k].get("created", 0))]
    jobs[job_id] = {"sheet_id": sheet_id, "owner": owner, "created": now, "before": before}


def job(ann: dict, job_id: str, owner: str) -> dict | None:
    rec = (ann.get(JOBS_KEY) or {}).get(job_id)
    return rec if rec and rec.get("owner") == owner else None


def publish_once(ann: dict, job_id: str, out: dict) -> bool:
    rec = (ann.get(JOBS_KEY) or {}).get(job_id)
    if rec is None or rec.get("published", {}).get("analysis_id") == out.get("analysis_id"):
        return False
    out["publish_version"] = PUBLISH_VERSION
    rec["published"] = out
    return True


def published_live(ann: dict, rec: dict, project_id: str, owner: str, fetch) -> dict | None:
    out = rec.get("published") or {}
    ids = [r["candidate_id"] for r in out.get("rooms", []) if r.get("candidate_id")]
    if not out or not ids or out.get("publish_version") != PUBLISH_VERSION:
        return None
    from datetime import datetime, timezone
    try:
        first = fetch(project_id, ann, ids[0], owner)
        now = datetime.now(timezone.utc).isoformat()
        for cid in ids[1:]:
            record = fetch(project_id, ann, cid, owner, fresh=False)
            if record["expires_at"] <= now or record["dependencies"] != first["dependencies"]:
                return None
    except Exception:  # noqa: BLE001
        return None
    return {**out, "repeat": True,
            "repeat_note": "Same finished result and the same candidate IDs as the earlier status call; nothing was re-run "
                           "or re-registered. Rooms already proposed still show here; check get_annotations for what is pending."}


def box(verts) -> list | None:
    pts = [p for p in (verts or []) if isinstance(p, (list, tuple)) and len(p) == 2]
    if not pts:
        return None
    return [round(min(p[0] for p in pts), 4), round(min(p[1] for p in pts), 4), round(max(p[0] for p in pts), 4), round(max(p[1] for p in pts), 4)]


def rows(feature_collection: dict) -> list[dict]:
    out = []
    for f in feature_collection.get("features", []):
        rings, repaired = _repaired(f["geometry"]["coordinates"])
        ext = [list(p) for p in rings[0][:-1]] if rings and rings[0][:1] == rings[0][-1:] else [list(p) for p in rings[0]]
        props = f.get("properties") or {}
        row = {"verts_norm": ext, "room": str(props.get("label") or props.get("name") or ""), "area_sf_model": props.get("area_sf"),
               "index": props.get("index"), "source": props.get("source", "room")}
        if len(rings) > 1:
            row["holes_norm"] = [[list(p) for p in r] for r in rings[1:]]
        if row["source"] == "face":
            row["note"] = "assembled face the floor model did not keep as a room: check it is floor before proposing"
        elif repaired:
            row["note"] = "outline repaired (the model's outline or an island in it crossed itself; area unchanged): check it"
        out.append(row)
    return out


def _repaired(rings: list) -> tuple[list, bool]:
    try:
        from shapely.geometry import Polygon
        from shapely.ops import unary_union
        from shapely.validation import make_valid
        poly = Polygon(rings[0], rings[1:])
        if poly.is_valid or poly.area <= 0:
            return rings, False

        def polygons(g):
            return [g] if g.geom_type == "Polygon" else [p for part in getattr(g, "geoms", []) for p in polygons(part)]

        def one_piece(g, of):
            parts = polygons(g)
            if not parts:
                return None
            big = max(parts, key=lambda q: q.area)
            return big if big.is_valid and of > 0 and abs(big.area / of - 1) <= 0.01 else None

        outline = Polygon(rings[0])
        outline_parts = polygons(make_valid(outline)) if not outline.is_valid else [outline]
        if not outline_parts:
            return rings, False
        outline_ok = one_piece(unary_union(outline_parts), sum(q.area for q in outline_parts))
        if outline_ok is None:
            return rings, False
        holes = [h for r in rings[1:] for h in polygons(make_valid(Polygon(r)))]
        if any(not outline_ok.buffer(1e-9).intersects(h) for h in holes):
            return rings, False
        hole_area = unary_union(holes).intersection(outline_ok).area if holes else 0.0
        big = one_piece(outline_ok.difference(unary_union(holes)) if holes else outline_ok, outline_ok.area - hole_area)
        if big is None:
            return rings, False
        return [[list(c) for c in big.exterior.coords]] + [[list(c) for c in r.coords] for r in big.interiors], True
    except (ValueError, TypeError, ImportError):
        return rings, False


def charged(ann: dict, job_id: str, st: dict, project_id: str | None) -> bool:
    rec = (ann.get(JOBS_KEY) or {}).get(job_id)
    if rec is None or "charged_usd" not in st or rec.get("charged_usd") is not None:
        return False
    rec["charged_usd"] = float(st["charged_usd"] or 0.0)
    _log(rec["charged_usd"], int(timing(st).get("model_s", 0.0) * 1000), project_id)
    return True


def timing(st: dict) -> dict:
    out = {}
    created, started, finished = (st.get(k) for k in ("created", "started", "finished"))
    if isinstance(st.get("seconds"), (int, float)):
        out["model_s"] = round(float(st["seconds"]), 1)
    elif started and finished:
        out["model_s"] = round(max(0.0, finished - started), 1)
    if created and started:
        out["queue_s"] = round(max(0.0, started - created), 1)
    if created and finished:
        out["wall_s"] = round(max(0.0, finished - created), 1)
    return out
