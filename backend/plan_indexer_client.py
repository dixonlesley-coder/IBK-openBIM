"""Local on-device Plan & Specification Indexer client.

Plan and specification indexing ALWAYS runs 100% locally on-device via ``local_plan_indexer``
and ``local_spec_indexer`` (or in-process test stand-ins ``STANDIN`` / ``REFRESH_STANDIN`` /
``SPEC_STANDIN``). No files or bytes are ever uploaded to an external indexing service.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

import ai_features
from ai_features import AiFeatureError, AiSignInRequired

log = logging.getLogger("spline.plan_indexer")

FEATURE = "plan_indexer"
CLIENT_VERSION = 1
RETRY_MAX_S = 300.0


class IndexerError(AiFeatureError):
    """Raised when local plan or specification indexing fails."""


class JobExpired(IndexerError):
    """Kept for compatibility with local/test stand-in state transitions."""


class IndexerRefused(IndexerError):
    """Raised when an index payload or file hash validation fails."""


class IndexerBusy(IndexerError):
    """Kept for compatibility with callers catching transient indexer errors."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class JobStopped(IndexerError):
    """Raised when indexing was cancelled by the user."""


STOPPED_MESSAGE = "Indexing stopped"
GONE = (404, 410)


def blocked(project_dir: Path, files: list[dict]) -> bool:
    """True while this set must not be re-indexed due to a final error or backoff."""
    got = ledger(project_dir)["sets"].get(set_key([f for f in files if not f.get("superseded_by")])) or {}
    return got.get("state") == "error" and (bool(got.get("final")) or float(got.get("retry_at") or 0) > time.time())


def _ledger_path(project_dir: Path) -> Path:
    return Path(project_dir) / "index" / "plan_indexer.json"


class _Ledger(dict):
    base: dict = {}


_LEDGER_LOCK = threading.Lock()


def _read_ledger(project_dir: Path) -> dict:
    try:
        data = json.loads(_ledger_path(project_dir).read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("files", {})
    data.setdefault("sets", {})
    return data


def ledger(project_dir: Path) -> dict:
    data = _Ledger(_read_ledger(project_dir))
    data.base = json.loads(json.dumps(data))
    return data


def _merge(disk: dict, mine: dict, base: dict) -> dict:
    out = dict(disk)
    for k in set(mine) | set(base):
        if mine.get(k) == base.get(k):
            continue
        if k not in mine:
            out.pop(k, None)
        else:
            out[k] = mine[k]
    return out


def _save_ledger(project_dir: Path, data: dict) -> None:
    path = _ledger_path(project_dir)
    if not Path(project_dir).is_dir():
        return
    with _LEDGER_LOCK:
        if isinstance(data, _Ledger):
            disk, base = _read_ledger(project_dir), data.base
            merged = _merge(
                {k: v for k, v in disk.items() if k not in ("files", "sets")},
                {k: v for k, v in data.items() if k not in ("files", "sets")},
                {k: v for k, v in base.items() if k not in ("files", "sets")},
            )
            for part in ("files", "sets"):
                merged[part] = _merge(disk.get(part) or {}, data.get(part) or {}, base.get(part) or {})
            data.clear()
            data.update(merged)
            data.base = json.loads(json.dumps(merged))
        path.parent.mkdir(exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, sort_keys=True))
        os.replace(tmp, path)


def set_key(files: list[dict]) -> str:
    rows = sorted((f["name"], f["sha256"]) for f in files if not f.get("superseded_by"))
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def retry_in(project_dir: Path, files: list[dict]) -> int:
    live = [f for f in files or [] if not f.get("superseded_by")]
    got = ledger(project_dir)["sets"].get(set_key(live)) or {} if live else {}
    if got.get("state") != "error":
        return 0
    if got.get("final"):
        return int(RETRY_MAX_S)
    return max(0, int(float(got.get("retry_at") or 0) - time.time() + 0.999))


def status(project_dir: Path, files: list[dict]) -> dict:
    """Return index status: ready | pending | locked | error | stopped | empty."""
    if not files:
        return {"state": "empty", "feature": FEATURE}
    led = ledger(project_dir)
    key = set_key(files)
    got = led["sets"].get(key) or {}
    if got.get("state") == "ready":
        return {"state": "ready", "feature": FEATURE, "indexed_at": got.get("at")}
    if led.get("locked"):
        err = AiSignInRequired(feature=FEATURE)
        return {
            "state": "locked",
            "feature": FEATURE,
            "title": "Plan Indexer",
            "message": err.message,
            "signed_in": bool(led["locked"].get("signed_in")),
        }
    if got.get("state") == "error":
        return {
            "state": "error",
            "feature": FEATURE,
            "message": got.get("error", ""),
            **({"code": got["code"]} if got.get("code") else {}),
        }
    if got.get("state") == "stopped":
        return {"state": "stopped", "feature": FEATURE, "message": STOPPED_MESSAGE, "stopped_at": got.get("at")}
    return {"state": "pending", "feature": FEATURE, **({"job": got["uid"]} if got.get("uid") else {})}


def mark_locked(project_dir: Path) -> None:
    led = ledger(project_dir)
    led["locked"] = {"signed_in": ai_features.signed_in_now(), "at": time.time()}
    _save_ledger(project_dir, led)


def _source_bytes(project_dir: Path, f: dict) -> bytes:
    pdf = Path(project_dir) / "source" / f["name"]
    try:
        from collab import workspace
        pdf = workspace.materialize(pdf)
    except Exception:  # noqa: BLE001 - files-only workspaces read the path directly
        pass
    body = pdf.read_bytes()
    if not hashlib.sha256(body).hexdigest().startswith(f["sha256"]):
        raise IndexerError(f"{f['name']} changed on disk since it was uploaded; upload it again")
    return body


RESULT_SCHEMA = "opentakeoff.indexer.result.v1"
SHA_KEYED = ("pages", "sheet_index", "doors", "walls", "windows", "page_text", "page_blocks", "text_coverage")


def _gz_json(path: Path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(gzip.compress(json.dumps(doc, separators=(",", ":")).encode(), 6))
    os.replace(tmp, path)


def _json(path: Path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc))
    os.replace(tmp, path)


def _accepted_schema(schema: object) -> bool:
    if schema is None or schema == RESULT_SCHEMA:
        return True
    return isinstance(schema, str) and schema.endswith(".indexer.result.v1")


def store_result(
    project_id: str,
    project_dir: Path,
    body: dict,
    *,
    graph_path: Path | None = None,
    index_version: int = 1,
    inputs_sent: bool = False,
) -> dict:
    """Write an ``opentakeoff.indexer.result.v1`` answer into the project's local index stores."""
    if not isinstance(body, dict):
        raise IndexerError("the Plan Indexer produced an answer this app does not understand")
    if not _accepted_schema(body.get("schema")):
        raise IndexerError(f"the Plan Indexer produced {body.get('schema')!r}, not {RESULT_SCHEMA}")
    project_dir = Path(project_dir)
    wrote: dict = {}
    drawings = body.get("drawings") if isinstance(body.get("drawings"), dict) else {}
    import plan_index
    if isinstance(body.get("documents"), list):
        import document_split
        got = document_split.apply(project_id or project_dir.name, project_dir, body["documents"])
        if got:
            wrote["documents"] = got
        alias = document_split.aliases(project_dir)
        if alias:
            drawings = {
                **drawings,
                **{
                    part: {alias.get(k, k): v for k, v in drawings[part].items()}
                    for part in SHA_KEYED
                    if isinstance(drawings.get(part), dict)
                },
            }
    for sha, entry in (drawings.get("pages") or {}).items():
        rows = (entry or {}).get("pages") if isinstance(entry, dict) else None
        if isinstance(rows, list) and plan_index._SHA_RE.fullmatch(str(sha)):
            if plan_index._pages_for(project_dir, sha) != rows:
                _gz_json(plan_index._pages_path(project_dir, sha), {"pages": rows})
            wrote["pages"] = wrote.get("pages", 0) + 1
    g = drawings.get("graph")
    graph = g.get("graph") if isinstance(g, dict) and isinstance(g.get("graph"), dict) else None
    if graph is None and isinstance(body.get("graph"), dict):
        graph = body["graph"]
    if graph is not None:
        _write_graph(Path(graph_path or plan_index._graph_path(project_dir)), graph, index_version)
        wrote["graph"] = 1
    record = body.get("record")
    if isinstance(record, dict) and record:
        from project_record import storage as record_storage
        record_storage.save(project_dir, record, inputs_sent=inputs_sent)
        wrote["record"] = 1
    import sheet_index
    for sha, rows in (drawings.get("sheet_index") or {}).items():
        if isinstance(rows, list) and plan_index._SHA_RE.fullmatch(str(sha)):
            _json(sheet_index._cache_path(project_dir, sha), rows)
            wrote["sheet_index"] = wrote.get("sheet_index", 0) + 1
    scales = drawings.get("scale_reads")
    if isinstance(scales, dict):
        import scale_reads
        reads = scales.get("reads") if isinstance(scales.get("reads"), dict) else scales
        _json(
            project_dir / "index" / "scale_reads.json",
            {"version": scale_reads._VERSION, "reads": reads, "unindexed": scales.get("unindexed") or {}},
        )
        wrote["scale_reads"] = len(reads)
    legends = drawings.get("legends")
    if isinstance(legends, dict):
        import legend_index
        _gz_json(legend_index._path(project_dir), legends)
        legend_index._LOADED.clear()
        wrote["legends"] = 1
    for part, folder in (("doors", "door_reader"), ("walls", "wall_reader"), ("windows", "window_reader")):
        for sha, entry in (drawings.get(part) or {}).items():
            if isinstance(entry, dict) and plan_index._SHA_RE.fullmatch(str(sha)) and "read" in entry:
                version = int(entry.get("reader_version") or 0)
                _json(project_dir / "index" / folder / f"{sha}.v{version}.json", entry["read"])
                wrote[part] = wrote.get(part, 0) + 1
    for sha, texts in (drawings.get("page_text") or {}).items():
        path = _source_path(project_dir, sha)
        if isinstance(texts, list) and path is not None:
            from modules.estimator_guide import doc_locate
            _json(doc_locate._texts_cache(path), [str(t or "") for t in texts])
            wrote["page_text"] = wrote.get("page_text", 0) + 1
    for sha, pages in (drawings.get("page_blocks") or {}).items():
        path = _source_path(project_dir, sha)
        if isinstance(pages, list) and path is not None:
            import sheet_image
            _json(sheet_image._blocks_file(path), pages)
            wrote["page_blocks"] = wrote.get("page_blocks", 0) + 1
    info = drawings.get("plans_info")
    if isinstance(info, dict):
        import title_block
        data = info.get("data") if isinstance(info.get("data"), dict) else info
        _json(project_dir / "index" / "plans_info.json", {"key": title_block.plans_key(project_dir), "data": data})
        title_block._FROM_PLANS.clear()
        wrote["plans_info"] = 1
    search = body.get("search_index") if isinstance(body.get("search_index"), dict) else {}
    if isinstance(search.get("units"), list):
        units = [
            u for u in search["units"]
            if isinstance(u, dict) and str(u.get("text") or "").strip() and u.get("sheet_id")
        ]
        _gz_json(
            project_dir / "index" / "search_index.json.gz",
            {
                "engine": search.get("engine"),
                "units": units,
                "searched": list(search.get("searched") or []),
                "not_searched": list(search.get("not_searched") or []),
            },
        )
        wrote["search_units"] = len(units)
    for name, doc in (search.get("ocr") or {}).items() if isinstance(search.get("ocr"), dict) else ():
        if isinstance(doc, dict) and doc.get("sheet_id") and isinstance(doc.get("words"), list):
            from agent_v2 import retrieval
            path = retrieval.ocr_path(project_dir, str(doc["sheet_id"]))
            if re.fullmatch(r"[A-Za-z0-9._-]+\.json", str(name)):
                path = path.with_name(str(name))
            _json(path, doc)
            wrote["ocr"] = wrote.get("ocr", 0) + 1
    from project_record import text_coverage
    for sha, doc in (drawings.get("text_coverage") or {}).items():
        if isinstance(doc, dict) and isinstance(doc.get("pages"), dict) and plan_index._SHA_RE.fullmatch(str(sha)):
            _json(
                text_coverage.cache_path(project_dir, sha),
                {"version": doc.get("version") or text_coverage.COVERAGE_VERSION, "sha256": sha, **doc},
            )
            wrote["text_coverage"] = wrote.get("text_coverage", 0) + 1
    specs = body.get("specifications") if isinstance(body.get("specifications"), dict) else {}
    if specs.get("generations"):
        from specifications import storage as spec_storage
        for sha, pointer in (specs.get("active") or {}).items():
            gid = (pointer or {}).get("generation_id") if isinstance(pointer, dict) else pointer
            generation = _unwrap_generation(((specs.get("generations") or {}).get(sha) or {}).get(gid))
            if generation:
                spec_storage.publish(project_id, generation)
                wrote["specifications"] = wrote.get("specifications", 0) + 1
    elif body.get("generation"):
        from specifications import storage as spec_storage
        spec_storage.publish(project_id, body["generation"])
        wrote["specifications"] = 1
    return wrote


def _unwrap_generation(doc):
    if isinstance(doc, dict) and isinstance(doc.get("generation"), dict) and "id" not in doc:
        return doc["generation"]
    return doc


def _local_uid() -> str:
    try:
        import local_plan_indexer
        return local_plan_indexer.LOCAL_UID
    except Exception:  # noqa: BLE001
        return "local-on-device"


def fetch_result(project_dir: Path, uid: str = "") -> dict:
    """Run local plan indexing and store missing artifacts (e.g., page_blocks). Returns what was written."""
    import local_plan_indexer
    import plan_index
    import plan_reading
    plan_reading.require()
    project_dir = Path(project_dir)
    files = plan_index.plan_files(project_dir, plan_index._record(project_dir))
    body = local_plan_indexer.index_drawings_locally(project_dir.name, project_dir, files)
    return store_result(project_dir.name, project_dir, body)


def _source_path(project_dir: Path, sha: str) -> Path | None:
    import plan_index
    if not plan_index._SHA_RE.fullmatch(str(sha)):
        return None
    try:
        rows = json.loads((project_dir / "project.json").read_text()).get("source_files") or []
    except (OSError, ValueError, AttributeError):
        return None
    for r in rows:
        if isinstance(r, dict) and sha in (r.get("sha256"), r.get("indexer_sha256")) and r.get("name"):
            path = project_dir / "source" / Path(str(r["name"])).name
            return path if path.is_file() else None
    return None


def _read_graph(path: Path) -> dict | None:
    try:
        return (json.loads(gzip.decompress(path.read_bytes())) or {}).get("graph")
    except (OSError, ValueError, EOFError):
        return None


def _write_graph(path: Path, graph: dict, index_version: int) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(gzip.compress(json.dumps({"version": index_version, "graph": graph}).encode(), 6))
    os.replace(tmp, path)


STANDIN = None
REFRESH_STANDIN = None
SPEC_STANDIN = None
if os.environ.get("OTP_TEST_INDEXER_STANDIN", "").endswith(".py"):
    try:
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("_otp_test_standin_jobs", os.environ["OTP_TEST_INDEXER_STANDIN"])
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        STANDIN = _mod.drawings_result
        REFRESH_STANDIN = getattr(_mod, "refresh_result", None)
        SPEC_STANDIN = getattr(_mod, "spec_result", None)
    except (ImportError, OSError, AttributeError):
        pass


def index_plans(
    project_id: str,
    project_dir: Path,
    files: list[dict],
    pages_path=None,
    *,
    index_version: int,
    graph_path: Path,
    extra: dict | None = None,
    context: dict | None = None,
) -> dict | None:
    """Index the plan set locally on-device and store its graph and record."""
    project_dir = Path(project_dir)
    live = [f for f in files if not f.get("superseded_by")]
    led = ledger(project_dir)
    key = set_key(live)
    if not live:
        return None
    try:
        if project_id == SAMPLE_PROJECT_ID:
            return _sample_job(project_id, project_dir, live, led, key, graph_path, index_version)
        if STANDIN is not None:
            return _standin_job(project_id, project_dir, live, led, key, graph_path, index_version, context)
        return _local_job(project_id, project_dir, live, led, key, graph_path, index_version, context)
    except AiSignInRequired as e:
        led["locked"] = {"signed_in": ai_features.signed_in_now(), "at": time.time()}
        _save_ledger(project_dir, led)
        return None
    except JobStopped:
        log.info("plan indexer: %s indexing stopped", project_id)
        led["sets"][key] = {"state": "stopped", "uid": (led["sets"].get(key) or {}).get("uid"), "at": time.time()}
        _save_ledger(project_dir, led)
        return None
    except (IndexerError, AiFeatureError, OSError, ValueError) as e:
        log.warning("plan indexer: %s not indexed: %s", project_id, e)
        led["sets"][key] = _error_entry(led["sets"].get(key) or {}, e)
        _save_ledger(project_dir, led)
        return None


def _local_job(project_id, project_dir, live, led, key, graph_path, index_version, context):
    """On-device local Plan Indexer pass."""
    import local_plan_indexer
    import plan_reading
    plan_reading.require()
    led.pop("locked", None)
    got = led["sets"].get(key) or {}
    stored = all(_pages_stored(project_dir, f["sha256"]) for f in live)
    if got.get("state") == "ready" and Path(graph_path).exists() and stored:
        return None
    if got.get("state") == "stopped":
        return None
    if blocked(project_dir, live):
        return None
    for f in live:
        _source_bytes(project_dir, f)
    uid = local_plan_indexer.LOCAL_UID
    led["sets"] = {key: {"state": "pending", "uid": uid, "at": time.time()}}
    for f in live:
        seen = led["files"].get(f["sha256"]) or {}
        led["files"][f["sha256"]] = {
            **seen,
            "name": f["name"],
            "kinds": sorted({*(seen.get("kinds") or []), "auto"}),
            "at": time.time(),
        }
    _save_ledger(project_dir, led)
    body = local_plan_indexer.index_drawings_locally(
        project_id,
        project_dir,
        live,
        on_progress=_progress_saver(project_dir, context, stop_key=key),
    )
    if (_read_ledger(project_dir).get("sets", {}).get(key) or {}).get("state") == "stopped":
        return None
    wrote = store_result(project_id, project_dir, body, graph_path=Path(graph_path), index_version=index_version)
    if not wrote.get("graph"):
        raise IndexerError("the Plan Indexer produced no sheet graph")
    graph = _read_graph(Path(graph_path))
    key = _key_after(project_dir, key, wrote)
    specs_active = ((body.get("specifications") or {}).get("active") or {}) if isinstance(body, dict) else {}
    if wrote.get("specifications") and isinstance(specs_active, dict):
        for spec_sha in specs_active:
            led["files"].setdefault(spec_sha, {}).update(specs_uid=uid, specs_published=time.time())
    led["sets"] = {key: {"state": "ready", "uid": uid, "at": time.time(), "wrote": wrote}}
    _save_ledger(project_dir, led)
    import app_events
    app_events.track("plan_set_indexed")
    return graph


def _progress_saver(project_dir: Path, context: dict | None, *, stop_key: str | None = None):
    st = (context or {}).get("st")
    if not isinstance(st, dict):
        return None
    pdir = Path(project_dir)

    def save(prog: dict) -> None:
        if stop_key and ((_read_ledger(pdir).get("sets") or {}).get(stop_key) or {}).get("state") == "stopped":
            raise JobStopped(STOPPED_MESSAGE)
        raw = dict(prog or {})
        file_sha = str(raw.pop("file_sha", "") or "").strip()
        file_pages_read = raw.pop("file_pages_read", None)
        next_prog = {"stage": "indexer", **raw}
        changed = next_prog != st.get("progress")
        if file_sha and file_pages_read is not None:
            try:
                cnt = max(0, int(file_pages_read))
            except (TypeError, ValueError):
                cnt = None
            if cnt is not None:
                fentry = st.setdefault("files", {}).setdefault(file_sha, {})
                prev = int(fentry.get("pages_read") or 0)
                if cnt > prev:
                    fentry["pages_read"] = cnt
                    changed = True
        if not changed:
            return
        st["progress"] = next_prog
        import plan_index
        plan_index._save_state(pdir, st)
    return save


def cancel(project_dir: Path, files: list[dict]) -> dict:
    """Stop the set's running local index job."""
    project_dir = Path(project_dir)
    live = [f for f in files if not f.get("superseded_by")]
    key = set_key(live)
    got = ledger(project_dir)["sets"].get(key) or {}
    uid = got.get("uid") if got.get("state") == "pending" else None
    if not uid:
        return {"state": "not_running"}
    led = ledger(project_dir)
    led["sets"][key] = {"state": "stopped", "uid": uid, "at": time.time()}
    _save_ledger(project_dir, led)
    return {"state": "stopped"}


def clear_stopped(project_dir: Path) -> bool:
    led = ledger(project_dir)
    stopped = [k for k, v in led["sets"].items() if v.get("state") == "stopped"]
    for k in stopped:
        led["sets"].pop(k, None)
    if stopped:
        _save_ledger(project_dir, led)
    return bool(stopped)


def _error_entry(prev: dict, e: Exception) -> dict:
    return {"state": "error", "error": str(e)[:300], "final": True, "at": time.time()}


def clear_wait(project_dir: Path) -> bool:
    led = ledger(project_dir)
    waited = False
    for entry in led["sets"].values():
        if isinstance(entry, dict) and entry.get("state") == "error":
            for key in ("final", "retry_at", "attempts"):
                waited = entry.pop(key, None) is not None or waited
    if waited:
        _save_ledger(project_dir, led)
    return waited


def forget_set(project_dir: Path) -> None:
    led = ledger(project_dir)
    led["sets"] = {}
    led["generation"] = int(led.get("generation") or 0) + 1
    _save_ledger(project_dir, led)


def _standin_job(project_id, project_dir, live, led, key, graph_path, index_version, context):
    import plan_reading
    plan_reading.require()
    got = led["sets"].get(key) or {}
    if got.get("state") == "ready" and all(_pages_stored(project_dir, f["sha256"]) for f in live):
        return None
    body = STANDIN(project_id, project_dir, live, context)
    wrote = store_result(project_id, project_dir, body, graph_path=Path(graph_path), index_version=index_version)
    key = _key_after(project_dir, key, wrote)
    led["sets"] = {key: {"state": "ready", "uid": "standin", "at": time.time(), "wrote": wrote}}
    _save_ledger(project_dir, led)
    return _read_graph(Path(graph_path)) if wrote.get("graph") else None


SAMPLE_PROJECT_ID = "demo-tour"
SAMPLE_UID = "sample"


def _sample_job(project_id, project_dir, live, led, key, graph_path, index_version):
    got = led["sets"].get(key) or {}
    if got.get("state") == "ready" and Path(graph_path).exists() and all(_pages_stored(project_dir, f["sha256"]) for f in live):
        return None
    from modules import demo_tour
    body = demo_tour.index_result()
    if not body:
        led["sets"] = {key: {"state": "error", "at": time.time(), "message": "the sample project's index is missing"}}
        _save_ledger(project_dir, led)
        return None
    wrote = store_result(project_id, project_dir, body, graph_path=Path(graph_path), index_version=index_version)
    led["sets"] = {key: {"state": "ready", "uid": SAMPLE_UID, "at": time.time(), "wrote": wrote}}
    _save_ledger(project_dir, led)
    return _read_graph(Path(graph_path)) if wrote.get("graph") else None


def _key_after(project_dir: Path, key: str, wrote: dict) -> str:
    if not (wrote.get("documents") or {}).get("split"):
        return key
    try:
        rows = json.loads((Path(project_dir) / "project.json").read_text()).get("source_files") or []
    except (OSError, ValueError, AttributeError):
        return key
    import plan_index
    files = plan_index.plan_files(Path(project_dir), {"source_files": rows})
    return set_key(files) if files else key


def _pages_stored(project_dir: Path, sha: str) -> bool:
    import plan_index
    return plan_index._pages_for(project_dir, sha) is not None


def mark_gone(project_dir: Path, uid: str) -> None:
    led = ledger(project_dir)
    hit = False
    for k, v in (led.get("sets") or {}).items():
        if v.get("uid") == uid and v.get("state") != "expired":
            led["sets"][k] = {**v, "state": "expired"}
            hit = True
    if hit:
        _save_ledger(project_dir, led)


def refresh_record(project_dir: Path, parts: set[str] | None = None, payload: dict | None = None) -> dict | None:
    """Rebuild the project record locally after schedule review, corrections, or takeoff canvas changes."""
    project_dir = Path(project_dir)
    led = ledger(project_dir)
    ready = [(k, v) for k, v in led["sets"].items() if v.get("state") == "ready" and v.get("uid")]
    if not ready:
        has_local_specs = any(
            isinstance(v, dict) and v.get("specs_published") for v in (led.get("files") or {}).values()
        )
        if not has_local_specs:
            return None
        entry = {"uid": _local_uid()}
    else:
        _key, entry = ready[-1]
    if entry.get("uid") == SAMPLE_UID:
        return None
    body = {k: (payload or {})[k] for k in ("schedule_review", "corrections", "canvas") if k in (payload or {})}
    if REFRESH_STANDIN is not None:
        return _standin_refresh(project_dir, parts, body)
    try:
        import local_plan_indexer
        import plan_reading
        plan_reading.require()
        result = local_plan_indexer.refresh_record_locally(project_dir, set(parts or ()), body)
    except (AiFeatureError, ValueError, OSError):
        return None
    return _store_refreshed(project_dir, result)


def _store_refreshed(project_dir: Path, result: dict) -> dict | None:
    record = result.get("record") if isinstance(result, dict) else None
    if not isinstance(record, dict):
        return None
    store_result(
        "",
        project_dir,
        inputs_sent=True,
        body={
            "schema": result.get("schema"),
            "record": record,
            **({"search_index": result["search_index"]} if result.get("search_index") else {}),
        },
    )
    return record


def _standin_refresh(project_dir: Path, parts, body: dict) -> dict | None:
    import plan_reading
    try:
        plan_reading.require()
    except AiSignInRequired:
        return None
    return _store_refreshed(project_dir, REFRESH_STANDIN(project_dir, set(parts or ()), body))


def index_specs(project_id: str, project_dir: Path, rows: list[dict]) -> dict:
    """Index specification PDFs locally on-device and publish their evidence generations."""
    project_dir = Path(project_dir)
    led = ledger(project_dir)
    published = []
    try:
        import plan_reading
        plan_reading.require()
        for f in rows:
            entry = led["files"].get(f["sha256"]) or {}
            if entry.get("specs_published"):
                continue
            if SPEC_STANDIN is not None:
                if not store_result(project_id, project_dir, SPEC_STANDIN(project_id, project_dir, f)).get("specifications"):
                    raise IndexerError(f"the Plan Indexer sent no specification generation for {f['name']}")
                led["files"].setdefault(f["sha256"], {})["specs_published"] = time.time()
                _save_ledger(project_dir, led)
                published.append(f["sha256"])
                continue
            _source_bytes(project_dir, f)
            import local_plan_indexer
            import local_spec_indexer
            body = local_spec_indexer.index_spec_file_locally(project_id, project_dir, f)
            if not store_result(project_id, project_dir, body).get("specifications"):
                raise IndexerError(f"the Plan Indexer produced no specification generation for {f['name']}")
            info = led["files"].setdefault(f["sha256"], {})
            info["name"] = f.get("name") or info.get("name", "")
            info["specs_uid"] = local_plan_indexer.LOCAL_UID
            info["specs_published"] = time.time()
            _save_ledger(project_dir, led)
            published.append(f["sha256"])
    except AiSignInRequired as e:
        return {
            "state": "locked",
            "published": published,
            "signed_in": ai_features.signed_in_now(),
            "message": e.message,
        }
    except (IndexerError, AiFeatureError, OSError, ValueError) as e:
        return {"state": "error", "published": published, "message": str(e)[:300]}
    return {"state": "ready", "published": published, "message": ""}
