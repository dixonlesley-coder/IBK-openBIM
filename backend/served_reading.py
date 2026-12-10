"""Plan text served by the local on-device Plan Indexer and in-process test stand-ins."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from pathlib import Path

from ai_features import AiFeatureError, AiSignInRequired

log = logging.getLogger("spline")

FEATURE = "plan_indexer"
QUERY_TIMEOUT_S = 90.0
STANDIN = None
JOB_STANDIN = None
if os.environ.get("OTP_TEST_INDEXER_STANDIN", "").endswith(".py"):
    try:
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("_otp_test_standin", os.environ["OTP_TEST_INDEXER_STANDIN"])
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        STANDIN = _mod.answer
        JOB_STANDIN = getattr(_mod, "job_answer", None)
    except (ImportError, OSError, AttributeError):
        pass
_MEM: dict = {}
_MEM_MAX = 512
_LOCK = threading.Lock()


class NotIndexed(AiFeatureError):
    """The Plan Indexer has not indexed this page (or the set) yet."""


FREE_READER = "free_text_layer"


def free_for(path: Path | None = None, project_id: str = "") -> bool:
    import plan_reading
    if not plan_reading.allowed():
        return True
    if STANDIN is not None:
        return False
    pid = project_id or (_project_dir(Path(path)).name if path is not None else "")
    if not pid:
        return False
    import time
    now = time.monotonic()
    hit = _FREE_FOR.get(pid)
    if hit is not None and now - hit[0] < _FREE_FOR_TTL_S:
        return hit[1]
    try:
        import plan_index
        value = bool(plan_index.free_reading_for(pid))
    except Exception:  # noqa: BLE001
        value = False
    if len(_FREE_FOR) > 256:
        _FREE_FOR.clear()
    _FREE_FOR[pid] = (now, value)
    return value


_FREE_FOR: dict = {}
_FREE_FOR_TTL_S = 10.0


def reader_for(project_id: str, free: str = FREE_READER) -> str:
    return free if free_for(project_id=project_id) else "plan_indexer"


def reader_fields(project_id: str, free: str = FREE_READER, note: str = "") -> dict:
    reader = reader_for(project_id, free)
    if reader == "plan_indexer":
        return {"reader": reader}
    from free_reading import INDEXER_ADDS
    return {"reader": reader, "reader_note": (note + " " if note else "") + INDEXER_ADDS}


def of_page(page) -> tuple[Path, int]:
    source = getattr(page.parent, "source", None)
    if not isinstance(source, (str, Path)):
        raise AiFeatureError("this page was opened from bytes: it has no project source to read through the Plan Indexer")
    return Path(source), int(page.number)


def sheet_id(path: Path, page_no: int) -> str:
    name = Path(path).name
    return name if page_no == 0 else f"{name}#{page_no + 1}"


def _project_dir(path: Path) -> Path:
    return Path(path).parent.parent


def _sha(path: Path) -> str:
    path = Path(path)
    try:
        rows = json.loads((_project_dir(path) / "project.json").read_text()).get("source_files") or []
        for r in rows:
            if isinstance(r, dict) and Path(str(r.get("name") or "")).name == path.name and r.get("sha256"):
                return str(r["sha256"])
    except (OSError, ValueError, AttributeError):
        pass
    st = path.stat()
    key = ("sha", str(path), st.st_size, st.st_mtime_ns)
    if key not in _MEM:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        _MEM[key] = h.hexdigest()
    return _MEM[key]


def _job(project_dir: Path, sha: str) -> str:
    import plan_indexer_client as pic
    led = pic.ledger(project_dir)
    spec = (led.get("files") or {}).get(sha) or {}
    if spec.get("specs_published") and spec.get("specs_uid"):
        return str(spec["specs_uid"])
    ready = [v for v in (led.get("sets") or {}).values() if v.get("state") == "ready" and v.get("uid")]
    if not ready:
        if any(v.get("state") == "expired" for v in (led.get("sets") or {}).values()):
            raise NotIndexed("The Plan Indexer's copy of this plan set expired. Index the set again to read its text.")
        raise NotIndexed("This plan set is not indexed yet. The Plan Indexer reads it first; try again when the index is ready.")
    if ready[-1]["uid"] == pic.SAMPLE_UID:
        raise NotIndexed("The sample project reads only what its saved index holds. Upload your own plans to read more from them.")
    return str(ready[-1]["uid"])


def _local_uid() -> str:
    try:
        import local_plan_indexer
        return local_plan_indexer.LOCAL_UID
    except Exception:  # noqa: BLE001
        return "local-on-device"


def _cache_path(project_dir: Path, sha: str, page_no: int, reader: str, body: dict) -> Path:
    digest = hashlib.sha256(json.dumps([reader, body], sort_keys=True, default=str).encode()).hexdigest()[:24]
    return project_dir / "index" / "served" / sha / f"p{page_no + 1}" / f"{reader}.{digest}.json"


def query_job(project_dir: Path, reader: str, body: dict | None = None, *, timeout_s: float | None = None,
              tables: dict | None = None):
    project_dir, body = Path(project_dir), dict(body or {})
    if JOB_STANDIN is not None:
        return JOB_STANDIN(project_dir, reader, body, tables)
    import plan_reading
    plan_reading.require()
    uid = _local_uid()
    import plan_indexer_client as pic
    sets = list((pic.ledger(project_dir).get("sets") or {}).items())
    ready_sets = [(k, v) for k, v in sets if isinstance(v, dict) and v.get("state") == "ready"]
    key_parts: list = [reader, body]
    set_ready = bool(ready_sets)
    if ready_sets:
        rk, rv = ready_sets[-1]
        key_parts.append(f"{rk}:{rv.get('at', '')}")
    digest = hashlib.sha256(json.dumps(key_parts, sort_keys=True, default=str).encode()).hexdigest()[:24]
    cache = project_dir / "index" / "served" / "job" / uid / f"{reader}.{digest}.json"
    if set_ready:
        with _LOCK:
            if str(cache) in _MEM:
                return _MEM[str(cache)]
        try:
            got = json.loads(cache.read_text())
        except (OSError, ValueError):
            got = None
    else:
        got = None
    if got is None:
        import local_plan_indexer
        got = local_plan_indexer.query_job_locally(project_dir, reader, body)
        if set_ready:
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache.with_name(f".{cache.name}.{os.getpid()}.tmp")
                tmp.write_text(json.dumps(got))
                os.replace(tmp, cache)
            except OSError:
                pass
    if set_ready:
        with _LOCK:
            if len(_MEM) > _MEM_MAX:
                _MEM.clear()
            _MEM[str(cache)] = got
    return got


def query(path: Path, page_no: int, reader: str, body: dict | None = None, *, timeout_s: float | None = None):
    path, body = Path(path), dict(body or {})
    if STANDIN is not None:
        return STANDIN(path, page_no, reader, body)
    project_dir = _project_dir(path)
    sha = _sha(path)
    cache = _cache_path(project_dir, sha, page_no, reader, body)
    with _LOCK:
        if str(cache) in _MEM:
            return _MEM[str(cache)]
    try:
        got = json.loads(cache.read_text())
    except (OSError, ValueError):
        got = None
    if got is None:
        import plan_reading
        plan_reading.require()
        import local_plan_indexer
        got = local_plan_indexer.query_page_locally(path, page_no, reader, body)
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_name(f".{cache.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(got))
            os.replace(tmp, cache)
        except OSError:
            pass
    with _LOCK:
        if len(_MEM) > _MEM_MAX:
            _MEM.clear()
        _MEM[str(cache)] = got
    return got


def page_text(path: Path, page_no: int, calls: list[dict], *, timeout_s: float | None = None) -> list:
    if free_for(path):
        return [_free_call(path, page_no, dict(c)) for c in calls]
    out = []
    for i in range(0, len(calls), 32):
        reply = query(path, page_no, "page-text", {"calls": calls[i:i + 32]}, timeout_s=timeout_s)
        out += list((reply or {}).get("results") or [])
    return out


def _free_call(path: Path, page_no: int, call: dict):
    import free_reading as free_text
    fn = call.pop("fn")
    if fn == "ocr_page_text":
        return ""
    if fn == "ocr_spans":
        return []
    try:
        return free_text.call(path, page_no, fn, **call)
    except LookupError:
        import plan_reading
        plan_reading.require()
        raise


def _one(path: Path, page_no: int, fn: str, *, timeout_s: float | None = None, **kw):
    return page_text(path, page_no, [{"fn": fn, **kw}], timeout_s=timeout_s)[0]


def native_words(path: Path, page_no: int) -> list:
    return [dict(w) for w in _one(path, page_no, "native_words") or []]


def sheet_words(path: Path, page_no: int) -> tuple[list, float, float]:
    words, W, H = _one(path, page_no, "sheet_words")
    return [tuple(w) for w in words], float(W), float(H)


def extract_sheet_text(path: Path, page_no: int, **kw) -> dict:
    if kw.get("crop") is not None:
        kw["crop"] = list(kw["crop"])
    return _one(path, page_no, "extract_sheet_text", **{k: v for k, v in kw.items() if v is not None})


def find_tags(path: Path, page_no: int, marks: list, max_line_words: int = 3, linework: bool = True) -> dict:
    got = _one(path, page_no, "find_tags", marks=[str(m) for m in marks], max_line_words=max_line_words,
               linework=linework)
    by_text = {str(m): m for m in marks}
    got["marks"] = {by_text.get(k, k): v for k, v in (got.get("marks") or {}).items()}
    got["in_notes"] = {by_text.get(k, k): v for k, v in (got.get("in_notes") or {}).items()}
    return got


def search_sheet_text(path: Path, page_no: int, q: str, limit: int = 200) -> dict:
    return _one(path, page_no, "search_sheet_text", q=str(q), limit=int(limit))


def line_texts(path: Path, page_no: int) -> list:
    return [(ln, t) for ln, t in _one(path, page_no, "line_texts") or []]


def ocr_floor_codes(path: Path, page_no: int, rooms: list) -> list:
    if free_for(path):
        return []
    reply = query(path, page_no, "page-ocr", {"rooms": rooms})
    return [(str(c), tuple(p)) for c, p in (reply or {}).get("codes") or []]


def blocks(path: Path, page_no: int) -> list:
    if free_for(path):
        import free_reading as free_text
        return free_text.blocks(path, page_no)
    pages = _result_blocks(Path(path))
    if page_no >= len(pages):
        return []
    return [tuple(b) for b in pages[page_no]]


def plain_text(path: Path, page_no: int) -> str:
    return "".join(str(b[4]) for b in blocks(path, page_no) if len(b) > 4 and (len(b) < 7 or b[6] == 0))


def lines_text(path: Path, page_no: int) -> str:
    got = extract_sheet_text(path, page_no, max_lines=800)
    return "\n".join(str(ln.get("text") or "") for ln in got.get("lines") or [])


PAGE_FETCH_WORKERS = 8


def page_texts(path: Path) -> list[str]:
    import re
    path = Path(path)
    if free_for(path):
        import free_reading as free_text
        return free_text.page_texts(path)
    if STANDIN is not None:
        return STANDIN(path, 0, "page_text", {})
    from modules.estimator_guide import doc_locate
    cache = doc_locate._texts_cache(path)
    try:
        return json.loads(cache.read_text())
    except (OSError, ValueError):
        pass
    import plan_indexer_client as pic
    import plan_reading
    plan_reading.require()
    pic.fetch_result(_project_dir(path), _local_uid())
    try:
        return json.loads(cache.read_text())
    except (OSError, ValueError):
        pass
    import pdfdoc
    with pdfdoc.open_pdf(path) as doc:
        n = doc.page_count
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=PAGE_FETCH_WORKERS, thread_name_prefix="served-pages") as pool:
        texts = [re.sub(r"\s+", " ", t).upper() for t in pool.map(lambda p: lines_text(path, p), range(n))]
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(texts))
    except OSError:
        pass
    return texts


def page_count(path: Path) -> int:
    if free_for(path):
        import free_reading as free_text
        return free_text.page_count(path)
    return len(_result_blocks(Path(path)))


def words(path: Path, page=None, page_no: int | None = None) -> list:
    import pdfdoc
    if page is not None:
        page_no = page.number
        W, H = float(page.rect.width), float(page.rect.height)
        back = page.derotation_matrix if page.rotation else None
    else:
        W, H = _visual_size(path, page_no)
        back = None
    out = []
    for i, w in enumerate(native_words(path, page_no)):
        x0, y0, x1, y1 = w["bbox"]
        r = pdfdoc.Rect(x0 * W, y0 * H, x1 * W, y1 * H)
        if back is not None:
            r = (r * back).normalize()
        out.append((r.x0, r.y0, r.x1, r.y1, str(w["text"]), 0, 0, i))
    return out


def _visual_size(path: Path, page_no: int) -> tuple[float, float]:
    import pdfdoc
    with pdfdoc.open_pdf(path) as doc:
        page = doc[page_no]
        return float(page.rect.width), float(page.rect.height)


def _result_blocks(path: Path) -> list:
    if free_for(path):
        import free_reading as free_text
        return free_text.all_blocks(path)
    if STANDIN is not None:
        return STANDIN(path, 0, "page_blocks", {})
    import sheet_image
    cache = sheet_image._blocks_file(path)
    try:
        return json.loads(cache.read_text())
    except (OSError, ValueError):
        pass
    import plan_indexer_client as pic
    import plan_reading
    project_dir = _project_dir(path)
    plan_reading.require()
    pic.fetch_result(project_dir, _local_uid())
    try:
        return json.loads(cache.read_text())
    except (OSError, ValueError):
        if Path(path).is_file():
            import free_reading as free_text
            pages = free_text.all_blocks(path)
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(pages))
            except OSError:
                pass
            return pages
        raise NotIndexed(f"The Plan Indexer has no text blocks for {path.name}. Index the set again.") from None


OCR_TIMEOUT_S = 240.0


def ocr_page_text(path: Path, page_no: int) -> str:
    return str(_one(path, page_no, "ocr_page_text", timeout_s=OCR_TIMEOUT_S) or "")


def ocr_spans(path: Path, page_no: int, box_norm) -> list[dict]:
    box = [float(v) for v in box_norm]
    return [dict(w) for w in _one(path, page_no, "ocr_spans", box_norm=box, timeout_s=OCR_TIMEOUT_S) or []]


def door_swings_swings(path: Path, page_no: int, fpp: float) -> list[dict]:
    return [dict(sw) for sw in _one(path, page_no, "door_swings_swings", fpp=float(fpp)) or []]


def door_swings_doors(path: Path, page_no: int, fpp: float, lines: list | None = None) -> list[dict]:
    call: dict = {"fpp": float(fpp)}
    if lines is not None:
        call.update(
            with_words=True,
            lines=[
                {"text": str(ln.get("text") or ""), "bbox": [float(v) for v in ln.get("bbox") or ()]}
                for ln in lines
            ],
        )
    return [dict(d) for d in _one(path, page_no, "door_swings_doors", **call) or []]


PLACED = {"doors": "door_reader", "walls": "wall_reader"}


def _placed_pages(project_dir: Path, sha: str, part: str) -> dict | None:
    import re
    best = None
    for p in (Path(project_dir) / "index" / PLACED[part]).glob(f"{sha}.v*.json"):
        m = re.fullmatch(re.escape(sha) + r"\.v(\d+)\.json", p.name)
        if m and (best is None or int(m.group(1)) > best[0]):
            best = (int(m.group(1)), p)
    if best is None:
        return None
    try:
        doc = json.loads(best[1].read_text())
        return {int(k): v for k, v in (doc.get("pages") or {}).items()}
    except (OSError, ValueError, AttributeError):
        return None


def placed(path: Path, page_no: int, part: str, fpp: float | None = None) -> dict | None:
    path = Path(path)
    if part not in PLACED:
        raise ValueError(part)
    if free_for(path):
        raise AiSignInRequired(feature=FEATURE)
    if STANDIN is not None:
        return STANDIN(path, page_no, f"placed_{part}", {"fpp": fpp})
    import plan_reading
    plan_reading.require()
    project_dir, sha = _project_dir(path), _sha(path)
    pages = _placed_pages(project_dir, sha, part)
    if pages is None:
        import plan_indexer_client as pic
        pic.fetch_result(project_dir, _local_uid())
        pages = _placed_pages(project_dir, sha, part)
    if pages is None:
        return None
    read = pages.get(int(page_no) + 1)
    if not isinstance(read, dict) or read.get("skipped") or read.get("failed"):
        return None
    return read
