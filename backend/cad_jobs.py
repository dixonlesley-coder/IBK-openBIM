"""Background CAD (DWG/DXF) conversion jobs with live progress and per-sheet previews."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time
import uuid

import durable
import metering
import plan_index
import platform_compat
import store

log = logging.getLogger("spline.cad_jobs")

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cad-job")
_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, "_JobHandle"]] = {}
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_FINISHED_TTL_S = 1800.0

_STAGE_LABELS = {
    "queued": "Queued for CAD conversion…",
    "converting_dwg": "Reading DWG drawing geometry…",
    "reading_cad": "Parsing CAD entities & layers…",
    "detecting_sheets": "Detecting drawing sheets…",
    "rendering_sheets": "Rendering vector sheets & thumbnails…",
    "saving": "Saving CAD sheets to project…",
    "done": "Sheets ready",
    "failed": "Conversion failed",
    "cancelled": "Conversion cancelled",
}


class JobCancelled(Exception):
    """Raised cleanly when a user cancels an active CAD conversion job."""


class _JobHandle:
    def __init__(self, job_dir: Path, status: dict, caller_user: dict | None):
        self.job_dir = job_dir
        self.status = status
        self.caller_user = caller_user
        self.cancel_event = threading.Event()
        self.proc = None


def _jobs_root(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / "source" / ".cad-jobs"


def _write_status_file(job_dir: Path, status: dict) -> None:
    try:
        job_dir.mkdir(parents=True, exist_ok=True)
        path = job_dir / "status.json"
        tmp = job_dir / ".status.json.tmp"
        tmp.write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
        durable.replace_with_retry(tmp, path)
    except OSError:
        pass


def _sweep_stale(root: Path) -> None:
    if not root.is_dir():
        return
    cutoff = time.time() - _FINISHED_TTL_S
    try:
        for d in root.iterdir():
            if not d.is_dir():
                continue
            sp = d / "status.json"
            try:
                mtime = sp.stat().st_mtime if sp.is_file() else d.stat().st_mtime
                if mtime < cutoff:
                    shutil.rmtree(d, ignore_errors=True)
            except OSError:
                continue
    except OSError:
        pass


def _snapshot(handle: _JobHandle) -> dict:
    with _LOCK:
        st = dict(handle.status)
        if st.get("state") in ("queued", "running"):
            st["elapsed_s"] = round(max(0.0, time.time() - float(st.get("started_at") or time.time())), 1)
        st["sheets"] = [dict(s) for s in handle.status.get("sheets") or []]
        return st


def _update(handle: _JobHandle, **fields) -> dict:
    with _LOCK:
        handle.status.update(fields)
        handle.status["updated_at"] = time.time()
        if handle.status.get("state") in ("queued", "running"):
            handle.status["elapsed_s"] = round(
                max(0.0, time.time() - float(handle.status.get("started_at") or time.time())), 1
            )
        st = dict(handle.status)
        st["sheets"] = [dict(s) for s in handle.status.get("sheets") or []]
    _write_status_file(handle.job_dir, st)
    return st


def _map_sheets(project_id: str, job_id: str, raw_sheets: list[dict]) -> list[dict]:
    out = []
    for item in raw_sheets or []:
        if not isinstance(item, dict):
            continue
        page = int(item.get("page") or len(out) + 1)
        row = {
            "page": page,
            "layout": str(item.get("layout") or ""),
            "sheet_no": str(item.get("sheet_no") or ""),
            "sheet_title": str(item.get("sheet_title") or ""),
            "width_in": item.get("width_in"),
            "height_in": item.get("height_in"),
        }
        if item.get("preview_file"):
            row["preview_url"] = f"/api/projects/{project_id}/cad-jobs/{job_id}/preview/{page}"
        out.append(row)
    return out


def _run_job(
    handle: _JobHandle,
    *,
    project_id: str,
    job_id: str,
    filename: str,
    input_path: Path,
    document_type,
    orig_sha: str,
) -> None:
    import main
    from reading.settings import SETTINGS

    source_dir = store.PROJECTS_DIR / project_id / "source"
    work_dir = handle.job_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    progress_file = handle.job_dir / "progress.json"
    preview_dir = handle.job_dir / "previews"
    ext = Path(filename).suffix.lower()
    is_dwg = ext == ".dwg"
    dwg_started = None
    dwg_recorded = False

    def _check_cancel() -> None:
        if handle.cancel_event.is_set():
            raise JobCancelled("Conversion cancelled")

    try:
        _check_cancel()
        data = input_path.read_bytes()
        dwg_report = None
        src_dxf = data
        if is_dwg:
            from reading.cad import dwg_to_dxf

            if main._CAD_MAX_BYTES > 0 and len(data) > main._CAD_MAX_BYTES:
                raise ValueError("the drawing is too large to convert")
            mode = SETTINGS.modes["dwg"]
            if mode == "off":
                raise ValueError("DWG reading is disabled; export it from AutoCAD as DXF or PDF")
            _update(
                handle,
                state="running",
                stage="converting_dwg",
                stage_label=_STAGE_LABELS["converting_dwg"],
                pct=10,
            )
            dwg_started = time.monotonic()
            dxf_bytes, dwg_report = dwg_to_dxf(data)
            dwg_report["ms"] = round((time.monotonic() - dwg_started) * 1000)
            main._record_dwg_attempt(dwg_report)
            dwg_recorded = True
            _check_cancel()
            src_dxf = dxf_bytes
            if mode == "shadow":
                raise ValueError("DWG shadow conversion succeeded; export it from AutoCAD as DXF or PDF until enabled")
        else:
            _update(
                handle,
                state="running",
                stage="reading_cad",
                stage_label=_STAGE_LABELS["reading_cad"],
                pct=20,
            )

        def _on_progress(prog: dict) -> None:
            if handle.cancel_event.is_set():
                return
            stage = str(prog.get("stage") or "reading_cad")
            done = int(prog.get("sheets_done") or 0)
            total = int(prog.get("sheets_total") or 0)
            curr = str(prog.get("current_sheet") or "")
            if stage == "reading_cad":
                pct = 28
            elif stage == "detecting_sheets":
                pct = 40
            elif stage == "rendering_sheets":
                frac = (done / max(1, total)) if total > 0 else 0.0
                pct = max(45, min(92, 45 + int(47 * frac)))
            elif stage == "saving":
                pct = 95
            else:
                pct = int(handle.status.get("pct") or 25)
            label = str(prog.get("message") or _STAGE_LABELS.get(stage) or "")
            sheets = _map_sheets(project_id, job_id, prog.get("sheets") or [])
            _update(
                handle,
                state="running",
                stage=stage,
                stage_label=label,
                pct=pct,
                sheets_done=done,
                sheets_total=total,
                current_sheet=curr,
                sheets=sheets,
            )

        def _set_proc(proc) -> None:
            with _LOCK:
                handle.proc = proc

        safe = main._plain_upload_name(filename) or Path(filename).name
        stem = safe[: -len(ext)] if ext else safe
        cad_mode = main._cad_mode()

        if cad_mode == "pdf":
            try:
                pdf_bytes, report = main._cad_to_pdf(
                    src_dxf,
                    progress_file=progress_file,
                    preview_dir=preview_dir,
                    cancel_event=handle.cancel_event,
                    on_progress=_on_progress,
                    proc_hook=_set_proc,
                )
                _check_cancel()
                if report.get("split_mode") == "model_single":
                    v_frames = main._vision_detect_dwg_frames(pdf_bytes, report)
                    _check_cancel()
                    if v_frames:
                        _update(
                            handle,
                            stage="detecting_sheets",
                            stage_label="Re-splitting detected Model Space sheets…",
                            pct=42,
                        )
                        pdf_bytes, report = main._cad_to_pdf(
                            src_dxf,
                            explicit_frames=v_frames,
                            progress_file=progress_file,
                            preview_dir=preview_dir,
                            cancel_event=handle.cancel_event,
                            on_progress=_on_progress,
                            proc_hook=_set_proc,
                        )
            finally:
                _set_proc(None)

            _check_cancel()
            _update(
                handle,
                state="running",
                stage="saving",
                stage_label="Saving PDF sheets to project…",
                pct=97,
            )
            cad_meta = report.pop("_cad_meta", None)
            name = f"{stem}.pdf"
            staged_pdf = work_dir / name
            staged_pdf.write_bytes(pdf_bytes)
            sheets_meta = report.get("sheets") or []
            entry: dict = {
                "name": name,
                "bytes": len(pdf_bytes),
                "sha256": hashlib.sha256(pdf_bytes).hexdigest(),
                "kind": "plan",
                "orig_sha256": orig_sha,
                "converted_from": ext.lstrip("."),
                "pages": len(sheets_meta),
                "cad": {
                    "layouts": [str(sh.get("layout", "")) for sh in sheets_meta],
                    "sheet_nos": [str(sh.get("sheet_no", "")) for sh in sheets_meta],
                    "sheet_titles": [str(sh.get("sheet_title", "")) for sh in sheets_meta],
                    "split_mode": report.get("split_mode") or "paper_space",
                    "text_lines": sum(int(sh.get("text_lines") or 0) for sh in sheets_meta),
                    "pictures_not_drawn": sum(int(sh.get("pictures") or 0) for sh in sheets_meta),
                },
                "_staged": str(staged_pdf),
            }
            if isinstance(cad_meta, dict):
                entry["_cad_meta"] = json.dumps(cad_meta, ensure_ascii=False).encode("utf-8")
            if is_dwg:
                originals = work_dir / ".originals"
                originals.mkdir(exist_ok=True)
                original = originals / f"{orig_sha}.dwg"
                original.write_bytes(data)
                entry["original"] = {
                    "name": safe,
                    "path": f".originals/{original.name}",
                    "bytes": len(data),
                    "sha256": orig_sha,
                }
                entry["cad"]["dwg"] = dwg_report
        else:
            # Native ibk-cad-scene/1 pipeline (zero PDF creation)
            try:
                manifest, report = main._cad_to_scene(
                    src_dxf,
                    bundle_dir=work_dir,
                    stem=stem,
                    orig_name=safe,
                    orig_sha256=orig_sha,
                    converted_from=ext.lstrip("."),
                    progress_file=progress_file,
                    preview_dir=preview_dir,
                    cancel_event=handle.cancel_event,
                    on_progress=_on_progress,
                    proc_hook=_set_proc,
                )
                _check_cancel()
                if report.get("split_mode") == "model_single":
                    v_frames = main._vision_detect_cad_frames(work_dir, manifest, report)
                    _check_cancel()
                    if v_frames:
                        _update(
                            handle,
                            stage="detecting_sheets",
                            stage_label="Re-splitting detected Model Space sheets…",
                            pct=42,
                        )
                        shutil.rmtree(work_dir / f"{stem}.cad.sheets", ignore_errors=True)
                        (work_dir / f"{stem}.cad").unlink(missing_ok=True)
                        manifest, report = main._cad_to_scene(
                            src_dxf,
                            bundle_dir=work_dir,
                            stem=stem,
                            orig_name=safe,
                            orig_sha256=orig_sha,
                            converted_from=ext.lstrip("."),
                            explicit_frames=v_frames,
                            progress_file=progress_file,
                            preview_dir=preview_dir,
                            cancel_event=handle.cancel_event,
                            on_progress=_on_progress,
                            proc_hook=_set_proc,
                        )
            finally:
                _set_proc(None)

            _check_cancel()
            _update(
                handle,
                state="running",
                stage="saving",
                stage_label=_STAGE_LABELS["saving"],
                pct=97,
            )
            import cad_scene
            import sheet_image
            cad_meta = report.pop("_cad_meta", None)
            name = f"{stem}.cad"
            staged_manifest = work_dir / name
            manifest_bytes = staged_manifest.read_bytes()
            sheets_meta = report.get("sheets") or []
            text_lines = 0
            unit_codes: list[str] = []
            for sh_row in manifest.get("sheets") or []:
                try:
                    sc = cad_scene.load_cad_scene(work_dir, str(sh_row["sheet_id"]))
                    text_lines += len(sheet_image.cad_scene_words_and_lines(sc)[1])
                    unit_codes.append(str((sc.get("units") or {}).get("code") or "mm"))
                except Exception:  # noqa: BLE001
                    unit_codes.append("mm")

            entry = {
                "name": name,
                "bytes": len(manifest_bytes),
                "sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                "kind": "plan",
                "format": "cad",
                "orig_sha256": orig_sha,
                "converted_from": ext.lstrip("."),
                "pages": len(sheets_meta),
                "cad": {
                    "layouts": [str(sh.get("layout", "")) for sh in sheets_meta],
                    "sheet_nos": [str(sh.get("sheet_no", "")) for sh in sheets_meta],
                    "sheet_titles": [str(sh.get("sheet_title", "")) for sh in sheets_meta],
                    "split_mode": report.get("split_mode") or "paper_space",
                    "entity_count": sum(int(sh.get("entity_count") or 0) for sh in sheets_meta),
                    "text_lines": text_lines,
                    "pictures_not_drawn": 0,
                    "units": unit_codes,
                },
                "_staged": str(staged_manifest),
            }
            if isinstance(cad_meta, dict):
                entry["_cad_meta"] = json.dumps(cad_meta, ensure_ascii=False).encode("utf-8")
            originals = work_dir / ".originals"
            originals.mkdir(exist_ok=True)
            original = originals / f"{orig_sha}{ext}"
            original.write_bytes(data)
            entry["original"] = {
                "name": safe,
                "path": f".originals/{original.name}",
                "bytes": len(data),
                "sha256": orig_sha,
            }
            if is_dwg and dwg_report is not None:
                entry["cad"]["dwg"] = dwg_report

        staged = [entry]
        tok = metering.CALLER.set(handle.caller_user) if handle.caller_user is not None else None
        try:
            doc_type = main._sort_staged(staged, document_type, [])
            saved, added, base_len = main._commit_upload(
                project_id, staged, doc_type, {orig_sha}, credit=work_dir, schedule_finishes=False
            )
            revised = main._revision_report(project_id, saved, base_len)
        finally:
            if tok is not None:
                metering.CALLER.reset(tok)

        _check_cancel()
        if saved:
            main._queue_upload_specs(project_id, saved)
        plan_index.schedule(project_id)
        if added > 0 and any(
            isinstance(r, dict)
            and r.get("kind") == "plan"
            and r.get("document_role") != "specification"
            and Path(str(r.get("name") or "")).suffix.lower() in (".cad", ".pdf")
            for r in saved[base_len:]
        ):
            try:
                import detail_finishes
                detail_finishes.schedule_auto_detail_finishes(project_id)
            except Exception:  # noqa: BLE001
                log.debug("cad job %s: skipped scheduling detail finishes for %s", job_id, project_id, exc_info=True)

        done_count = max(int(handle.status.get("sheets_done") or 0), len(sheets_meta))
        total_count = max(int(handle.status.get("sheets_total") or 0), len(sheets_meta))
        _update(
            handle,
            state="completed",
            stage="done",
            stage_label=_STAGE_LABELS["done"],
            pct=100,
            sheets_done=done_count,
            sheets_total=total_count,
            result={
                "added": added,
                "source_files": saved,
                "revised": revised,
                "filename": saved[-1]["name"] if added and saved else name,
            },
        )
    except JobCancelled:
        _update(
            handle,
            state="cancelled",
            stage="cancelled",
            stage_label=_STAGE_LABELS["cancelled"],
            error="Conversion cancelled.",
        )
    except Exception as exc:  # noqa: BLE001 - report clean error message to status card
        if is_dwg and dwg_started is not None and not dwg_recorded:
            try:
                main._record_dwg_attempt({"ms": round((time.monotonic() - dwg_started) * 1000), "failed": True})
            except Exception:  # noqa: BLE001
                pass
        log.warning("cad job %s failed for %s (%s): %s", job_id, project_id, filename, exc)
        _update(
            handle,
            state="failed",
            stage="failed",
            stage_label=_STAGE_LABELS["failed"],
            error=str(exc) or "CAD conversion failed.",
        )
    finally:
        input_path.unlink(missing_ok=True)
        shutil.rmtree(work_dir, ignore_errors=True)
        try:
            source_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


def start_job(
    project_id: str,
    filename: str,
    input_path: Path,
    document_type,
    *,
    orig_sha: str,
) -> dict:
    """Persist input bytes and spawn an async CAD conversion worker; return initial job status."""
    root = _jobs_root(project_id)
    _sweep_stale(root)
    job_id = uuid.uuid4().hex[:16]
    job_dir = root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix.lower() or ".dwg"
    saved_input = job_dir / f"input{ext}"
    shutil.copy2(input_path, saved_input)
    (job_dir / "previews").mkdir(exist_ok=True)

    now = time.time()
    status = {
        "job_id": job_id,
        "project_id": project_id,
        "filename": str(filename),
        "document_type": document_type,
        "orig_sha256": orig_sha,
        "state": "queued",
        "stage": "queued",
        "stage_label": _STAGE_LABELS["queued"],
        "pct": 2,
        "sheets_done": 0,
        "sheets_total": 0,
        "current_sheet": "",
        "started_at": now,
        "updated_at": now,
        "elapsed_s": 0.0,
        "sheets": [],
        "error": None,
        "result": None,
    }
    caller_user = metering.CALLER.get()
    handle = _JobHandle(job_dir, status, caller_user)
    with _LOCK:
        _JOBS.setdefault(project_id, {})[job_id] = handle
    _write_status_file(job_dir, status)
    _EXECUTOR.submit(
        _run_job,
        handle,
        project_id=project_id,
        job_id=job_id,
        filename=filename,
        input_path=saved_input,
        document_type=document_type,
        orig_sha=orig_sha,
    )
    return _snapshot(handle)


def _read_disk_status(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("state") in ("queued", "running"):
        data["state"] = "failed"
        data["stage"] = "failed"
        data["stage_label"] = _STAGE_LABELS["failed"]
        data["error"] = "Server restarted before CAD conversion finished."
        try:
            tmp = path.parent / ".status.json.tmp"
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            durable.replace_with_retry(tmp, path)
        except OSError:
            pass
    return data


def list_jobs(project_id: str) -> list[dict]:
    if not store.is_safe_id(project_id):
        return []
    root = _jobs_root(project_id)
    _sweep_stale(root)
    registered_names: set[str] = set()
    try:
        proj = store.get_project(project_id)
    except Exception:  # noqa: BLE001
        proj = None
    if isinstance(proj, dict):
        for entry in proj.get("source_files") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if name:
                registered_names.add(name.lower())
                stem = Path(name).stem.lower()
                if stem:
                    registered_names.add(stem)
            orig = entry.get("original")
            if isinstance(orig, dict):
                oname = str(orig.get("name") or "").strip()
                if oname:
                    registered_names.add(oname.lower())
                    ostem = Path(oname).stem.lower()
                    if ostem:
                        registered_names.add(ostem)

    out: dict[str, dict] = {}
    with _LOCK:
        handles = list((_JOBS.get(project_id) or {}).values())
    for h in handles:
        st = _snapshot(h)
        out[st["job_id"]] = st
    if root.is_dir():
        for d in root.iterdir():
            if not d.is_dir() or d.name in out:
                continue
            sp = d / "status.json"
            if not sp.is_file():
                continue
            data = _read_disk_status(sp)
            if data and data.get("job_id"):
                out[data["job_id"]] = data

    if registered_names:
        stale_ids: list[str] = []
        for jid, st in list(out.items()):
            if st.get("state") != "failed":
                continue
            fname = str(st.get("filename") or "").strip()
            if not fname:
                continue
            f_lower = fname.lower()
            f_stem = Path(fname).stem.lower()
            if f_lower in registered_names or (f_stem and f_stem in registered_names):
                stale_ids.append(jid)
                out.pop(jid, None)
        if stale_ids:
            with _LOCK:
                proj_jobs = _JOBS.get(project_id)
                if proj_jobs is not None:
                    for jid in stale_ids:
                        proj_jobs.pop(jid, None)
            for jid in stale_ids:
                if _JOB_ID_RE.fullmatch(jid or ""):
                    shutil.rmtree(root / jid, ignore_errors=True)

    jobs = sorted(out.values(), key=lambda x: float(x.get("started_at") or 0), reverse=True)
    return jobs


def get_job(project_id: str, job_id: str) -> dict | None:
    if not store.is_safe_id(project_id) or not _JOB_ID_RE.fullmatch(job_id or ""):
        return None
    with _LOCK:
        h = (_JOBS.get(project_id) or {}).get(job_id)
    if h is not None:
        return _snapshot(h)
    sp = _jobs_root(project_id) / job_id / "status.json"
    return _read_disk_status(sp) if sp.is_file() else None


_PREVIEW_DEFAULT_W = 2400
_PREVIEW_MAX_W = 4096


def _render_job_preview_width(pdf_path: Path, out_path: Path, width: int) -> bool:
    try:
        try:
            import pdfium_guard  # noqa: F401
        except ImportError:
            pass
        import pypdfium2 as pdfium
        from PIL import Image  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    try:
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            pg = doc[0]
            try:
                w_pt, h_pt = pg.get_size()
                scale = max(0.05, min(12.0, float(width) / max(float(w_pt), 1.0)))
                max_side = float(_PREVIEW_MAX_W)
                if max(float(w_pt), float(h_pt)) * scale > max_side:
                    scale = max_side / max(float(w_pt), float(h_pt), 1.0)
                img = pg.render(scale=scale).to_pil().convert("RGB")
                tmp_path = out_path.parent / f".{out_path.name}.{os.getpid()}.tmp"
                img.save(str(tmp_path), format="WEBP", lossless=True, method=0, quality=10)
                durable.replace_with_retry(tmp_path, out_path)
                return True
            finally:
                pg.close()
        finally:
            doc.close()
    except Exception:  # noqa: BLE001
        return False


def _render_cad_preview_width(project_id: str, job_id: str, page: int, out_path: Path, width: int) -> bool:
    """Re-render a native ``.cad`` scene preview up to 4096px from either work dir or committed source dir."""
    try:
        import cad_scene
    except ImportError:
        return False
    candidates: list[tuple[Path, str]] = []
    job = get_job(project_id, job_id)
    if job and isinstance(job.get("result"), dict):
        fname = str(job["result"].get("filename") or "")
        if fname.lower().endswith(".cad"):
            candidates.append((store.PROJECTS_DIR / project_id / "source", fname))
    work_dir = _jobs_root(project_id) / job_id / "work"
    if work_dir.is_dir():
        for cf in sorted(work_dir.glob("*.cad")):
            candidates.append((work_dir, cf.name))
    for sdir, cname in candidates:
        try:
            sid = f"{cname}#{int(page)}" if int(page) > 1 else cname
            scene = cad_scene.load_cad_scene(sdir, sid)
            webp_bytes = cad_scene.render_cad_scene_image(scene, width=width, dark=False, fmt="WEBP")
            cad_scene._atomic_write_bytes(out_path, webp_bytes)
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def preview_path(project_id: str, job_id: str, page: int, width: int | None = None) -> Path | None:
    if not store.is_safe_id(project_id) or not _JOB_ID_RE.fullmatch(job_id or "") or page < 1:
        return None
    pdir = _jobs_root(project_id) / job_id / "previews"
    base = pdir / f"sheet_{int(page):03d}.webp"
    if width is not None and int(width) > _PREVIEW_DEFAULT_W:
        req_w = max(_PREVIEW_DEFAULT_W, min(_PREVIEW_MAX_W, ((int(width) + 255) // 256) * 256))
        hi = pdir / f"sheet_{int(page):03d}.w{req_w}.webp"
        if hi.is_file():
            return hi
        single_pdf = pdir / f"sheet_{int(page):03d}.pdf"
        if single_pdf.is_file() and _render_job_preview_width(single_pdf, hi, req_w):
            return hi
        if _render_cad_preview_width(project_id, job_id, int(page), hi, req_w):
            return hi
    return base if base.is_file() else None


def cancel_job(project_id: str, job_id: str) -> dict | None:
    if not store.is_safe_id(project_id) or not _JOB_ID_RE.fullmatch(job_id or ""):
        return None
    proc = None
    with _LOCK:
        h = (_JOBS.get(project_id) or {}).get(job_id)
        if h is None:
            sp = _jobs_root(project_id) / job_id / "status.json"
            return _read_disk_status(sp) if sp.is_file() else None
        if h.status.get("state") in ("completed", "failed", "cancelled"):
            return _snapshot(h)
        h.cancel_event.set()
        proc = h.proc
    if proc is not None:
        try:
            platform_compat.kill_process_group(proc)
        except Exception:  # noqa: BLE001
            pass
    return _update(
        h,
        state="cancelled",
        stage="cancelled",
        stage_label=_STAGE_LABELS["cancelled"],
        error="Conversion cancelled.",
    )


def dismiss_job(project_id: str, job_id: str) -> str:
    """Return 'not_found' | 'running' | 'dismissed'."""
    if not store.is_safe_id(project_id) or not _JOB_ID_RE.fullmatch(job_id or ""):
        return "not_found"
    with _LOCK:
        proj = _JOBS.get(project_id) or {}
        h = proj.get(job_id)
        if h is not None:
            if h.status.get("state") in ("queued", "running"):
                return "running"
            proj.pop(job_id, None)
    jdir = _jobs_root(project_id) / job_id
    existed = h is not None or jdir.exists()
    if not existed:
        return "not_found"
    shutil.rmtree(jdir, ignore_errors=True)
    return "dismissed"
