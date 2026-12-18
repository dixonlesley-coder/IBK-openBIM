"""POST /api/projects/{id}/canvas/page-tools — rotate, reorder, delete, extract, merge and insert pages of a plan file.

The open-source app edits the PDF in the browser and keeps it there; Premium keeps plan files on its server, so the
edit runs here (pdf_page_tools.py, pypdf) and the takeoff is remapped here (page_tools.py) in the same request:

  1. the edited bytes are added the way any upload is (main.ingest_source_bytes), under the original's name, so they
     land as a NEW REVISION of that file (A101.pdf -> A101-2.pdf, revises A101.pdf). The original's bytes are never
     touched and it stays in the project as the superseded revision: nothing is lost and the edit can be undone by
     opening the old revision;
  2. every shape, markup, approval, scale, stitch membership, tab and agent candidate on the old file's pages moves to
     the new file's pages; on a turned page the geometry turns with it. One annotations write, under the project lock;
  3. a page that still carries takeoff is never deleted (409 with the counts), and a page that is a member of a
     stitch is never turned (409: remove it from the stitch first) — both would put measured work on the wrong ink.

Extract makes a new, separate file (no revision link, no takeoff copied: copying would count it twice). Merge makes a
revision of the first file that also supersedes the others; their takeoff moves onto the merged pages.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

import page_tools
import store
from deps import current_user, is_read_only, require_auth

if TYPE_CHECKING:
    import pdf_page_tools
else:
    class _LazyPdfPageTools:
        __slots__ = ("_mod",)

        def __init__(self) -> None:
            object.__setattr__(self, "_mod", None)

        def _load(self):
            mod = object.__getattribute__(self, "_mod")
            if mod is None:
                import pdf_page_tools as _ppt

                object.__setattr__(self, "_mod", _ppt)
                if globals().get("pdf_page_tools") is self:
                    globals()["pdf_page_tools"] = _ppt
                mod = _ppt
            return mod

        def __getattr__(self, attr: str) -> Any:
            return getattr(self._load(), attr)

        def __setattr__(self, attr: str, value: Any) -> None:
            setattr(self._load(), attr, value)

    pdf_page_tools = _LazyPdfPageTools()

log = logging.getLogger("otp.page_tools")
router = APIRouter()


class PageToolBody(BaseModel):
    model_config = {"extra": "forbid"}
    op: Literal["rotate", "reorder", "delete", "extract", "merge", "insert"]
    file: str = Field(min_length=1, max_length=400)
    pages: list[int] | None = Field(default=None, max_length=5000)        # rotate / delete / extract
    angle: int | None = None                                              # rotate (90 | 180 | 270 clockwise)
    order: list[int] | None = Field(default=None, max_length=5000)        # reorder: old page numbers, new order
    files: list[str] | None = Field(default=None, max_length=50)          # merge: the other files, in order
    source_file: str | None = Field(default=None, max_length=400)         # insert: the file whose pages go in
    insert_after: int | None = None                                       # insert: 0 = before page 1
    base_rev: int | None = None                                           # the canvas's annotations rev (409 if moved)
    drop_takeoff: bool = False                                            # delete: the person confirmed losing the pages' takeoff


def _entry(saved: list, name: str) -> dict:
    row = next((s for s in saved if isinstance(s, dict) and s.get("name") == name), None)
    if row is None or not name.lower().endswith(".pdf"):
        raise HTTPException(404, detail=f"{name} is not a PDF in this project")
    if row.get("kind") == "attachment":
        raise HTTPException(409, detail=f"{name} is an attachment, not a plan file")
    if row.get("superseded_by"):
        raise HTTPException(409, detail={"code": "superseded", "current": row["superseded_by"],
                                         "message": f"{name} has a newer revision ({row['superseded_by']}); edit that one."})
    return row


def _read_bytes(project_id: str, name: str) -> bytes:
    from collab import workspace as shared_workspace
    path = store.PROJECTS_DIR / project_id / "source" / Path(name).name
    try:
        if shared_workspace.enabled():
            path = shared_workspace.materialize(path)
        return path.read_bytes()
    except (OSError, FileNotFoundError):
        raise HTTPException(404, detail=f"{name}: the file is missing from the project") from None


def _shown_dims(data: bytes) -> list[tuple[float, float]]:
    """Each page's shown (w, h) in points, after /Rotate and the crop box."""
    from pypdf import PdfReader
    out = []
    for pg in PdfReader(io.BytesIO(data)).pages:
        box = pg.cropbox
        w, h = float(box.width), float(box.height)
        out.append((h, w) if int(pg.get("/Rotate", 0) or 0) % 180 else (w, h))
    return out


def _mark_page_edit(project_id: str, names: set[str], new_name: str) -> None:
    """A file a page edit superseded takes no new takeoff (its work moved to the revision); the gallery says so."""
    from project_lock import project_write_lock

    def mark(rec):
        for s in rec.get("source_files") or []:
            if isinstance(s, dict) and s.get("name") in names:
                s["superseded_by"] = new_name
                s["superseded_reason"] = "page_edit"
    with project_write_lock(project_id):
        store.mutate_project(project_id, mark)


def superseded_by_edit(project_id: str) -> dict[str, str]:
    """{file name: the revision that replaced it} for files a page edit superseded."""
    rec = store.get_project(project_id) or {}
    return {s["name"]: s.get("superseded_by") or "" for s in rec.get("source_files") or []
            if isinstance(s, dict) and s.get("superseded_reason") == "page_edit" and s.get("name")}


def refuse_new_takeoff_on_superseded(project_id: str, previous: dict, body: dict) -> None:
    """The annotations write seam's guard: no NEW shape or markup on a file a page edit superseded (HTTP 409)."""
    gone = superseded_by_edit(project_id)
    if not gone:
        return
    for coll in ("shapes", "markups"):
        before = {r.get("id") for r in previous.get(coll) or [] if isinstance(r, dict)}
        for r in body.get(coll) or []:
            if not isinstance(r, dict) or r.get("id") in before or not isinstance(r.get("sheet_id"), str):
                continue
            f, _ = page_tools.parse_key(r["sheet_id"])
            if f in gone:
                raise HTTPException(409, detail={"code": "sheet_superseded", "sheet_id": r["sheet_id"], "current": gone[f],
                                                 "message": f"{f} was superseded by {gone[f]} (a page edit); its takeoff moved there. Draw on {gone[f]}."})


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _carry_over_index_caches(
    project_id: str,
    project_dir: Path,
    source_maps: list[tuple[str, str, dict[int, int]]],
    new_name: str,
    new_sha: str,
    new_total: int,
    *,
    km: dict[str, str | None] | None = None,
    rotated_sources: set[tuple[str, int]] | None = None,
) -> dict[str, int]:
    """Carry over AI Vision cache, vision scale cache, scale_reads.json, .cad_meta.json,
    and cached page word observations for kept pages after a PDF page edit."""
    rotated = rotated_sources or set()
    stats = {"vision": 0, "vision_scale": 0, "scale_reads": 0, "cad_meta": 0, "pages": 0, "rebar_details": 0}
    if not new_sha or new_total <= 0 or not source_maps:
        return stats
    index_dir = project_dir / "index"

    # 1. AI Vision per-sheet cache (index/plan_index_vision_cache/{sha}_p{p}.v{ver}.json)
    try:
        try:
            import local_plan_indexer
            vision_dir_name = local_plan_indexer.VISION_CACHE_DIRNAME
            compat_versions = tuple(local_plan_indexer.VISION_CACHE_COMPAT_VERSIONS)
        except Exception:  # noqa: BLE001
            vision_dir_name = "plan_index_vision_cache"
            compat_versions = (3, 2)
        vdir = index_dir / vision_dir_name
        if vdir.is_dir():
            for src_name, src_sha, pmap in source_maps:
                if not src_sha:
                    continue
                for old_p, new_p in pmap.items():
                    if new_p is None or (src_name, old_p) in rotated:
                        continue
                    for ver in compat_versions:
                        src_file = vdir / f"{src_sha}_p{old_p}.v{ver}.json"
                        if not src_file.is_file():
                            continue
                        try:
                            doc = json.loads(src_file.read_text(encoding="utf-8"))
                            if isinstance(doc, dict):
                                doc["sheet"] = page_tools.sheet_key(new_name, new_p)
                                dst_file = vdir / f"{new_sha}_p{new_p}.v{ver}.json"
                                _atomic_write_bytes(dst_file, json.dumps(doc, ensure_ascii=False).encode("utf-8"))
                                stats["vision"] += 1
                        except Exception:  # noqa: BLE001
                            log.debug("vision cache carry-over skipped for %s p%s", src_name, old_p, exc_info=True)
                        break
    except Exception:  # noqa: BLE001
        log.debug("vision cache carry-over failed for %s", project_id, exc_info=True)

    # 2. AI Vision scale cache (index/vision_scale_cache/{sha}_p{p}.*.json)
    try:
        vs_dir = index_dir / "vision_scale_cache"
        if vs_dir.is_dir():
            for src_name, src_sha, pmap in source_maps:
                if not src_sha:
                    continue
                for old_p, new_p in pmap.items():
                    if new_p is None or (src_name, old_p) in rotated:
                        continue
                    prefix = f"{src_sha}_p{old_p}."
                    for src_file in vs_dir.glob(f"{prefix}*.json"):
                        suffix = src_file.name[len(prefix):]
                        dst_file = vs_dir / f"{new_sha}_p{new_p}.{suffix}"
                        try:
                            raw = src_file.read_bytes()
                            try:
                                doc = json.loads(raw)
                                if isinstance(doc, dict) and "sheet" in doc:
                                    doc["sheet"] = page_tools.sheet_key(new_name, new_p)
                                    raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
                            except Exception:  # noqa: BLE001
                                pass
                            _atomic_write_bytes(dst_file, raw)
                            stats["vision_scale"] += 1
                        except Exception:  # noqa: BLE001
                            log.debug("vision scale cache carry-over skipped for %s", src_file.name, exc_info=True)
    except Exception:  # noqa: BLE001
        log.debug("vision scale cache carry-over failed for %s", project_id, exc_info=True)

    # 3. scale_reads.json (index/scale_reads.json)
    try:
        sr_path = index_dir / "scale_reads.json"
        if sr_path.is_file():
            sr_doc = json.loads(sr_path.read_text(encoding="utf-8"))
            reads = sr_doc.get("reads") if isinstance(sr_doc, dict) else None
            if isinstance(reads, dict):
                changed = False
                for src_name, src_sha, pmap in source_maps:
                    for old_p, new_p in pmap.items():
                        if new_p is None:
                            continue
                        # Primary format: "<sha256>:<0-based-page>"
                        old_sha_key = f"{src_sha}:{old_p - 1}" if src_sha else ""
                        new_sha_key = f"{new_sha}:{new_p - 1}"
                        if old_sha_key and old_sha_key in reads:
                            reads[new_sha_key] = reads[old_sha_key]
                            stats["scale_reads"] += 1
                            changed = True
                        # Legacy sheet-key fallback
                        new_key = page_tools.sheet_key(new_name, new_p)
                        candidates = [page_tools.sheet_key(src_name, old_p)]
                        if old_p == 1:
                            candidates.append(f"{src_name}#1")
                        for old_key in candidates:
                            if old_key in reads:
                                reads[new_key] = reads[old_key]
                                stats["scale_reads"] += 1
                                changed = True
                                break
                if changed:
                    _atomic_write_bytes(sr_path, json.dumps(sr_doc, ensure_ascii=False).encode("utf-8"))
    except Exception:  # noqa: BLE001
        log.debug("scale_reads carry-over failed for %s", project_id, exc_info=True)

    # 4. .cad_meta.json sidecar (source/{new_stem}.cad_meta.json)
    try:
        loaded_meta: dict[str, dict[str, Any]] = {}
        first_meta: dict[str, Any] | None = None
        for src_name, _src_sha, _pmap in source_maps:
            if src_name in loaded_meta:
                continue
            cm_path = store.cad_meta_path(project_id, src_name)
            if cm_path and cm_path.is_file():
                try:
                    cm = json.loads(cm_path.read_text(encoding="utf-8"))
                    if isinstance(cm, dict) and isinstance(cm.get("sheets"), list):
                        loaded_meta[src_name] = cm
                        if first_meta is None:
                            first_meta = cm
                except Exception:  # noqa: BLE001
                    pass
        if first_meta is not None:
            new_sheets: list[dict[str, Any] | None] = [None] * new_total
            for src_name, _src_sha, pmap in source_maps:
                cm = loaded_meta.get(src_name)
                if not cm:
                    continue
                old_sheets = cm.get("sheets") or []
                for old_p, new_p in pmap.items():
                    if new_p is None or not (1 <= new_p <= new_total) or not (1 <= old_p <= len(old_sheets)):
                        continue
                    entry = old_sheets[old_p - 1]
                    if isinstance(entry, dict):
                        new_sheets[new_p - 1] = {**entry, "frame_index": new_p - 1}
                        stats["cad_meta"] += 1
            final_sheets = [
                sh if sh is not None else {"layout": "", "frame_index": idx}
                for idx, sh in enumerate(new_sheets)
            ]
            out_meta = {**first_meta, "sheets": final_sheets}
            dst_meta = project_dir / "source" / f"{Path(new_name).stem}.cad_meta.json"
            _atomic_write_bytes(dst_meta, json.dumps(out_meta, ensure_ascii=False).encode("utf-8"))
    except Exception:  # noqa: BLE001
        log.debug("cad_meta carry-over failed for %s", project_id, exc_info=True)

    # 5. Page word cache (index/pages/{new_sha}.v{INDEX_VERSION}{_reading_suffix()}.json.gz)
    if not rotated:
        try:
            import plan_index
            pages_by_sha: dict[str, dict[int, dict[str, Any]]] = {}
            for _src_name, src_sha, _pmap in source_maps:
                if not src_sha or src_sha in pages_by_sha:
                    continue
                plist = plan_index._pages_for(project_dir, src_sha)
                if isinstance(plist, list):
                    pages_by_sha[src_sha] = {
                        int(pg.get("page") or (i + 1)): pg
                        for i, pg in enumerate(plist)
                        if isinstance(pg, dict)
                    }
            assembled: dict[int, dict[str, Any]] = {}
            for _src_name, src_sha, pmap in source_maps:
                by_p = pages_by_sha.get(src_sha)
                if not by_p:
                    continue
                for old_p, new_p in pmap.items():
                    if new_p is None or not (1 <= new_p <= new_total):
                        continue
                    pg = by_p.get(old_p)
                    if pg is not None:
                        assembled[new_p] = {**pg, "page": new_p}
            if len(assembled) == new_total:
                ordered = [assembled[p] for p in range(1, new_total + 1)]
                dst_pages = plan_index._pages_path(project_dir, new_sha)
                _atomic_write_bytes(dst_pages, gzip.compress(json.dumps({"pages": ordered}).encode("utf-8"), 6))
                stats["pages"] = len(ordered)
        except Exception:  # noqa: BLE001
            log.debug("pages cache carry-over failed for %s", project_id, exc_info=True)

    # 6. structural_rebar.json sheet-key remap (source_sheet, plan_lengths_m, plan_areas_m2, floor_breakdown)
    if km:
        try:
            rd_path = project_dir / "structural_rebar.json"
            if rd_path.is_file():
                rd_doc = json.loads(rd_path.read_text(encoding="utf-8"))
                members = rd_doc.get("members") if isinstance(rd_doc, dict) else None
                if isinstance(members, list):
                    def _remap_key(k: Any) -> tuple[bool, str | None]:
                        s = str(k or "").strip()
                        if not s:
                            return False, s
                        if s in km:
                            return True, km[s]
                        if s.endswith("#1") and s[:-2] in km:
                            return True, km[s[:-2]]
                        if "#" not in s and f"{s}#1" in km:
                            return True, km[f"{s}#1"]
                        return False, s

                    rd_changed = False
                    for m in members:
                        if not isinstance(m, dict):
                            continue
                        hit, mapped = _remap_key(m.get("source_sheet"))
                        if hit and mapped != m.get("source_sheet"):
                            m["source_sheet"] = mapped or ""
                            rd_changed = True
                        for map_field in ("plan_lengths_m", "plan_areas_m2"):
                            raw_map = m.get(map_field)
                            if isinstance(raw_map, dict) and raw_map:
                                new_map: dict[str, Any] = {}
                                map_changed = False
                                for sk, val in raw_map.items():
                                    h_sk, m_sk = _remap_key(sk)
                                    if h_sk:
                                        map_changed = True
                                        if m_sk:
                                            new_map[m_sk] = val
                                    else:
                                        new_map[sk] = val
                                if map_changed:
                                    m[map_field] = new_map
                                    rd_changed = True
                        fb = m.get("floor_breakdown")
                        if isinstance(fb, list) and fb:
                            new_fb = []
                            fb_changed = False
                            for row in fb:
                                if not isinstance(row, dict):
                                    new_fb.append(row)
                                    continue
                                h_fb, m_fb = _remap_key(row.get("sheet_id"))
                                if h_fb:
                                    fb_changed = True
                                    if m_fb:
                                        new_fb.append({**row, "sheet_id": m_fb})
                                else:
                                    new_fb.append(row)
                            if fb_changed:
                                m["floor_breakdown"] = new_fb
                                rd_changed = True
                    if rd_changed:
                        _atomic_write_bytes(rd_path, json.dumps(rd_doc, ensure_ascii=False, indent=2).encode("utf-8"))
                        stats["rebar_details"] = len(members)
        except Exception:  # noqa: BLE001
            log.debug("rebar_details remap failed for %s", project_id, exc_info=True)

    return stats


def _add_revision(main, project_id: str, name: str, data: bytes) -> str:
    """Add `data` as a revision of `name`; returns the new file's name."""
    sha = hashlib.sha256(data).hexdigest()
    # named after the chain's FIRST file, so revisions read plan-2, plan-3 … (not plan-2-2); the upload's revision
    # linking still attaches it to the chain's current tip, which is `name`
    record = store.get_project(project_id) or {}
    root = main._chain_names(record.get("source_files") or [], name)
    res = main.ingest_source_bytes(project_id, [(root[-1] if root else name, data)])
    row = next((s for s in res["source_files"] if isinstance(s, dict) and s.get("sha256") == sha), None)
    if row is None or not res.get("added"):
        same = row.get("name") if row else "another file"
        raise HTTPException(409, detail={"code": "same_as_existing", "message": (
            f"The edited pages are identical to {same}, which is already in the project; nothing was changed.")})
    return row["name"]


@router.post("/api/projects/{project_id}/canvas/page-tools")
def page_tool(project_id: str, body: PageToolBody, request: Request, _: None = Depends(require_auth)) -> dict:
    import main
    from project_access import can_access
    from project_lock import project_write_lock

    user = current_user(request)
    if not store.is_safe_id(project_id) or store.get_project(project_id) is None:
        raise HTTPException(404, detail="project not found")
    if is_read_only(user) or not can_access(project_id, user, "edit"):
        raise HTTPException(403, detail="project editing permission required")
    record = store.get_project(project_id)
    saved = list(record.get("source_files") or [])
    name = Path(body.file).name
    _entry(saved, name)
    data = _read_bytes(project_id, name)
    old_sha = hashlib.sha256(data).hexdigest()
    total = pdf_page_tools.page_count(data)
    ann = main._read_annotations(project_id)
    if body.base_rev is not None and int(ann.get("rev") or 0) != body.base_rev:
        raise HTTPException(409, detail={"code": "annotations_changed", "current_rev": ann.get("rev", 0),
                                         "message": "The takeoff changed since this page view loaded; reload and try again."})
    dims_before = _shown_dims(data)
    rotations_old: dict[int, int] = {}
    dropped: dict[str, int] = {}
    others: list[tuple[str, bytes, int]] = []
    try:
        if body.op == "rotate":
            pages = body.pages or []
            angle = pdf_page_tools.normalize_angle(body.angle)
            if not pages or not angle:
                raise HTTPException(422, detail="Rotate needs pages and an angle of 90, 180 or 270.")
            stitched = _stitched(ann, [page_tools.sheet_key(name, p) for p in pages])
            if stitched:
                raise HTTPException(409, detail={"code": "stitched", "sheets": stitched, "message": (
                    f"{', '.join(stitched)} is part of a stitched sheet; remove it from the stitch before turning it, "
                    "or the measured composite would no longer match its ink.")})
            rotations_old = {p: angle for p in pages}
            new = pdf_page_tools.rotate_pages(data, rotations_old)
            mapping = {p: p for p in range(1, total + 1)}
        elif body.op == "reorder":
            order = body.order or []
            new = pdf_page_tools.reorder_pages(data, order)
            mapping = {old: i + 1 for i, old in enumerate(order)}
        elif body.op == "delete":
            pages = sorted(set(body.pages or []))
            for p in pages:
                pdf_page_tools._check_page(p, total)
            keys = [page_tools.sheet_key(name, p) for p in pages]
            busy = page_tools.touched_keys(ann, keys)
            # the open-source app asks before deleting a page with takeoff on it (OpenTakeoff #647's delete-page dialog)
            # and deletes both; here the person's confirmation is drop_takeoff — never a stitch member's page, whose
            # composite would lose its ink
            stitched = _stitched(ann, keys) if body.drop_takeoff else []
            if stitched:
                raise HTTPException(409, detail={"code": "stitched", "sheets": stitched, "message": (
                    f"{', '.join(stitched)} is part of a stitched sheet; remove it from the stitch before deleting it.")})
            if body.drop_takeoff:
                dropped = busy
            if busy and not body.drop_takeoff:
                raise HTTPException(409, detail={"code": "page_has_takeoff", "sheets": busy, "message": (
                    "Not deleted: " + ", ".join(f"{k} carries {n} takeoff item{'s' if n != 1 else ''}" for k, n in busy.items())
                    + ". Move or delete that work first; deleting the page would lose it.")})
            new = pdf_page_tools.delete_pages(data, pages)
            kept = [p for p in range(1, total + 1) if p not in set(pages)]
            mapping = {p: (kept.index(p) + 1 if p in kept else None) for p in range(1, total + 1)}
        elif body.op == "extract":
            pages = body.pages or []
            new = pdf_page_tools.extract_pages(data, pages)
            stem = name[:-4]
            import page_sort   # "p1-3" for a run, "p1+3" for pages that are not: the name says which pages are in it
            label = f"{stem} p{page_sort.ranges(pages).replace(', ', '+')}.pdf"
            res = main.ingest_source_bytes(project_id, [(label, new)])
            sha = hashlib.sha256(new).hexdigest()
            row = next((s for s in res["source_files"] if isinstance(s, dict) and s.get("sha256") == sha), None)
            if row and row.get("name"):
                ext_map = {p: i + 1 for i, p in enumerate(pages)}
                _carry_over_index_caches(
                    project_id,
                    store.PROJECTS_DIR / project_id,
                    [(name, old_sha, ext_map)],
                    row["name"],
                    sha,
                    len(pages),
                    km=page_tools.key_map(name, ext_map, total, new_file=row["name"]),
                )
            return {"op": "extract", "file": name, "new_file": row and row.get("name"), "pages": pages,
                    "moved": {}, "source_files": res["source_files"]}
        elif body.op in ("merge", "insert"):
            names = [Path(n).name for n in (body.files or ([body.source_file] if body.source_file else []))]
            if not names:
                raise HTTPException(422, detail="Choose the file to bring in.")
            if name in names or len(set(names)) != len(names):
                raise HTTPException(422, detail="A file can be merged once, and not into itself.")
            for n in names:
                _entry(saved, n)
                b = _read_bytes(project_id, n)
                others.append((n, b, pdf_page_tools.page_count(b)))
            if body.op == "merge":
                new = pdf_page_tools.merge_documents([data] + [b for _, b, _ in others])
                mapping = {p: p for p in range(1, total + 1)}
                at = total
            else:
                if len(others) != 1:
                    raise HTTPException(422, detail="Insert brings in one file.")
                at = max(0, min(total, int(body.insert_after if body.insert_after is not None else total)))
                new, _ = pdf_page_tools.insert_pages(data, others[0][1], at)
                n_in = others[0][2]
                mapping = {p: (p if p <= at else p + n_in) for p in range(1, total + 1)}
        else:   # pragma: no cover - Literal guards it
            raise HTTPException(422, detail="unknown page tool")
    except pdf_page_tools.PageToolError as e:
        raise HTTPException(422, detail=str(e)) from None

    new_name = _add_revision(main, project_id, name, new)
    _mark_page_edit(project_id, {name} | {n for n, _, _ in others}, new_name)
    km = page_tools.key_map(name, mapping, total, new_file=new_name)
    source_maps: list[tuple[str, str, dict[int, int]]] = [
        (name, old_sha, {p: np for p, np in mapping.items() if np is not None})
    ]
    if others:
        offset = at
        for n, b_other, cnt in others:
            other_map = {q: offset + q for q in range(1, cnt + 1)}
            km.update(page_tools.key_map(n, other_map, cnt, new_file=new_name))
            source_maps.append((n, hashlib.sha256(b_other).hexdigest(), other_map))
            offset += cnt
        with project_write_lock(project_id):   # the other files are superseded by the merged one too
            def mark(rec):
                for s in rec.get("source_files") or []:
                    if isinstance(s, dict) and s.get("name") == new_name:
                        s["merged_from"] = [name] + [n for n, _, _ in others]
            store.mutate_project(project_id, mark)
    _carry_over_index_caches(
        project_id,
        store.PROJECTS_DIR / project_id,
        source_maps,
        new_name,
        hashlib.sha256(new).hexdigest(),
        pdf_page_tools.page_count(new),
        km=km,
        rotated_sources={(name, p) for p in rotations_old},
    )
    rotations_new = {page_tools.sheet_key(new_name, mapping[p]): a for p, a in rotations_old.items()}
    dims_new = {page_tools.sheet_key(new_name, mapping[p]): dims_before[p - 1] for p in rotations_old}
    with project_write_lock(project_id), main._ANN_LOCK:
        current = main._read_annotations(project_id)
        moved = page_tools.remap_document(current, km)
        moved = page_tools.rotate_document(moved, rotations_new, dims_new)
        moved, roll_review = page_tools.rotate_rolls(moved, rotations_new, dims_new)
        rev = main._write_annotations(project_id, moved, server_state=True)
    record = store.get_project(project_id) or {}
    log.info("page tool %s on %s/%s -> %s", body.op, project_id, name, new_name)
    return {"op": body.op, "file": name, "new_file": new_name, "rev": rev,
            "moved": {k: v for k, v in km.items() if v and not k.endswith("#1")},
            "rotated": rotations_new, "review": roll_review, "source_files": record.get("source_files", []),
            **({"dropped": dropped} if dropped else {})}


def _stitched(ann: dict, keys: list[str]) -> list[str]:
    members = {page_tools.sheet_key(*page_tools.parse_key(m["key"]))
               for st in ann.get("stitches") or [] if isinstance(st, dict)
               for m in st.get("members") or [] if isinstance(m, dict) and isinstance(m.get("key"), str)}
    return [k for k in keys if page_tools.sheet_key(*page_tools.parse_key(k)) in members]


# ── stitched sheets (stitch_tools.py): the Assistant's stitch_sheets / align_stitch ──

class StitchBody(BaseModel):
    model_config = {"extra": "forbid"}
    sheet_ids: list[str] = Field(min_length=2, max_length=4)
    name: str | None = Field(default=None, max_length=120)


class StitchPoint(BaseModel):
    model_config = {"extra": "forbid"}
    sheet_id: str = Field(min_length=1, max_length=400)
    point_norm: list[float] = Field(min_length=2, max_length=2)


class StitchNudge(BaseModel):
    model_config = {"extra": "forbid"}
    sheet_id: str = Field(min_length=1, max_length=400)
    dx: float = Field(ge=-100000, le=100000)
    dy: float = Field(ge=-100000, le=100000)


class AlignBody(BaseModel):
    model_config = {"extra": "forbid"}
    anchor: StitchPoint | None = None
    moving: StitchPoint | None = None
    nudge: StitchNudge | None = None
    check_only: bool = False


def _editor(project_id: str, request: Request) -> None:
    from project_access import can_access
    user = current_user(request)
    if not store.is_safe_id(project_id) or store.get_project(project_id) is None:
        raise HTTPException(404, detail="project not found")
    if is_read_only(user) or not can_access(project_id, user, "edit"):
        raise HTTPException(403, detail="project editing permission required")


@router.post("/api/projects/{project_id}/canvas/stitches")
def stitch_sheets(project_id: str, body: StitchBody, request: Request, _: None = Depends(require_auth)) -> dict:
    import stitch_tools
    _editor(project_id, request)
    return stitch_tools.create(project_id, body.sheet_ids, body.name)


@router.post("/api/projects/{project_id}/canvas/stitches/{stitch_id}/align")
def align_stitch(project_id: str, stitch_id: str, body: AlignBody, request: Request, _: None = Depends(require_auth)) -> dict:
    import main
    import stitch_tools
    _editor(project_id, request)
    if body.check_only:
        ann = main._read_annotations(project_id)
        st = next((s for s in ann.get("stitches") or [] if isinstance(s, dict) and s.get("id") == stitch_id), None)
        if st is None:
            raise HTTPException(404, detail=f"{stitch_id}: no such stitch")
        check = stitch_tools.seam_check(project_id, st, stitch_tools._upp(ann, stitch_id))
        stitch_tools._store_check(project_id, stitch_id, check, aligned=bool(st.get("aligned")))
        return {"stitch_id": stitch_id, "members": st["members"], "seam_check": check}
    if body.nudge is None and (body.anchor is None or body.moving is None):
        raise HTTPException(422, detail="Give anchor and moving points, or a nudge.")
    return stitch_tools.align(project_id, stitch_id,
                              anchor=body.anchor.model_dump() if body.anchor else None,
                              moving=body.moving.model_dump() if body.moving else None,
                              nudge=body.nudge.model_dump() if body.nudge else None)


class DeleteSheetsBody(BaseModel):
    model_config = {"extra": "forbid"}
    sheets: list[str] = Field(default_factory=list, max_length=2000)
    all: bool = False
    drop_takeoff: bool = False
    base_rev: int | None = None


@router.post("/api/projects/{project_id}/canvas/sheets/delete")
def delete_sheets(project_id: str, body: DeleteSheetsBody, request: Request, _: None = Depends(require_auth)) -> dict:
    """Delete one, several, or all plan sheets by key, filename, sheet number, or custom sheet name.

    Single-page files or whole multi-page PDFs (when every page is selected or ``all=True``) are removed
    through ``main.remove_document`` (leaving a restore token). Partial page deletions inside a multi-page
    PDF delegate to ``page_tool(op="delete")`` so remaining annotations remap cleanly.
    """
    import main
    import plan_index
    from project_access import can_access

    user = current_user(request)
    if not store.is_safe_id(project_id) or store.get_project(project_id) is None:
        raise HTTPException(404, detail="project not found")
    if is_read_only(user) or not can_access(project_id, user, "edit"):
        raise HTTPException(403, detail="project editing permission required")

    record = store.get_project(project_id) or {}
    ann = main._read_annotations(project_id)
    cur_rev = body.base_rev
    if cur_rev is not None and int(ann.get("rev") or 0) != cur_rev:
        raise HTTPException(409, detail={"code": "annotations_changed", "current_rev": ann.get("rev", 0),
                                         "message": "The takeoff changed since this page view loaded; reload and try again."})

    saved = [r for r in (record.get("source_files") or []) if isinstance(r, dict)]
    project_dir = store.PROJECTS_DIR / project_id
    src_dir = project_dir / "source"
    sheet_names_map = ann.get("sheet_names") if isinstance(ann.get("sheet_names"), dict) else {}

    active_files: dict[str, dict[str, Any]] = {}
    alias_to_refs: dict[str, list[tuple[str, int]]] = {}
    stem_to_files: dict[str, list[str]] = {}

    def _add_alias(alias: str, target: tuple[str, int]) -> None:
        key = alias.strip().lower()
        if not key:
            return
        bucket = alias_to_refs.setdefault(key, [])
        if target not in bucket:
            bucket.append(target)

    for entry in saved:
        fname = Path(str(entry.get("name") or "")).name
        if not fname or entry.get("kind") == "attachment" or entry.get("superseded_by"):
            continue
        is_pdf = fname.lower().endswith(".pdf")
        if is_pdf:
            total = int(entry.get("pages") or 0)
            if total <= 0:
                try:
                    total = pdf_page_tools.page_count(_read_bytes(project_id, fname))
                except HTTPException:
                    continue
        else:
            if not (src_dir / fname).exists():
                continue
            total = 1

        active_files[fname] = {"is_pdf": is_pdf, "total": total, "sha": str(entry.get("sha256") or "")}
        stem_to_files.setdefault(Path(fname).stem.lower(), []).append(fname)

        indexed_pages = []
        if is_pdf and entry.get("sha256"):
            try:
                indexed_pages = plan_index._pages_for(project_dir, str(entry["sha256"])) or []
            except Exception:  # noqa: BLE001
                indexed_pages = []
        idx_by_page = {int(p.get("page") or 0): p for p in indexed_pages if isinstance(p, dict) and p.get("page")}

        for p in range(1, total + 1):
            skey = page_tools.sheet_key(fname, p)
            _add_alias(skey, (fname, p))
            _add_alias(f"{fname}#{p}", (fname, p))
            if total == 1:
                _add_alias(fname, (fname, p))
            cname = sheet_names_map.get(skey) or sheet_names_map.get(f"{fname}#{p}") or ""
            if isinstance(cname, str) and cname.strip():
                _add_alias(cname, (fname, p))
            ip = idx_by_page.get(p) or {}
            for field in ("sheet_no", "sheet_number", "sheet_name", "title", "label"):
                val = ip.get(field)
                if isinstance(val, str) and val.strip():
                    _add_alias(val, (fname, p))

    by_file: dict[str, set[int]] = {}
    unmatched: list[str] = []

    if body.all:
        for fname, info in active_files.items():
            by_file[fname] = set(range(1, info["total"] + 1))
    else:
        for raw_target in body.sheets:
            target = str(raw_target or "").strip()
            if not target:
                continue
            low = target.lower()
            matched_file = next((fn for fn in active_files if fn.lower() == low), None)
            if matched_file is not None:
                by_file.setdefault(matched_file, set()).update(range(1, active_files[matched_file]["total"] + 1))
                continue
            refs = alias_to_refs.get(low)
            if refs:
                for fn, pg in refs:
                    by_file.setdefault(fn, set()).add(pg)
                continue
            stems = stem_to_files.get(low) or []
            if len(stems) == 1:
                fn = stems[0]
                by_file.setdefault(fn, set()).update(range(1, active_files[fn]["total"] + 1))
                continue
            unmatched.append(target)

    if not by_file:
        msg = "No active sheets in this project matched." if body.all else f"Could not find matching sheet(s): {', '.join(unmatched or body.sheets)}"
        raise HTTPException(404, detail={"code": "sheets_not_found", "unmatched": unmatched, "message": msg})

    whole_files: list[str] = []
    partial_files: list[tuple[str, list[int]]] = []
    for fname, pages in by_file.items():
        info = active_files[fname]
        if (not info["is_pdf"]) or len(pages) >= info["total"]:
            whole_files.append(fname)
        else:
            partial_files.append((fname, sorted(pages)))

    if not body.drop_takeoff:
        for fname in whole_files:
            cnt = main._file_takeoffs(project_id, fname)
            if cnt > 0:
                raise HTTPException(
                    409,
                    detail={
                        "code": "page_has_takeoff",
                        "file": fname,
                        "takeoffs": cnt,
                        "message": f"{fname} carries {cnt} takeoff item{'s' if cnt != 1 else ''}; pass drop_takeoff=true to remove it anyway.",
                    },
                )

    deleted_sheets: list[str] = []
    removed_files: list[str] = []
    edited_files: list[dict[str, Any]] = []
    restore_tokens: list[dict[str, str]] = []

    for fname in whole_files:
        total = active_files[fname]["total"]
        res = main.remove_document(project_id, fname, request)
        removed_files.append(fname)
        if res.get("token"):
            restore_tokens.append({"file": fname, "token": str(res["token"])})
        for p in range(1, total + 1):
            deleted_sheets.append(page_tools.sheet_key(fname, p))

    if body.all:
        for _ in range(100):
            rec_now = store.get_project(project_id) or {}
            remaining: list[tuple[str, int]] = []
            for entry in rec_now.get("source_files") or []:
                if not isinstance(entry, dict):
                    continue
                fname = Path(str(entry.get("name") or "")).name
                if not fname or entry.get("kind") == "attachment" or entry.get("superseded_by"):
                    continue
                if fname.lower().endswith(".pdf"):
                    total = int(entry.get("pages") or 0)
                    if total <= 0:
                        try:
                            total = pdf_page_tools.page_count(_read_bytes(project_id, fname))
                        except HTTPException:
                            total = 1
                else:
                    total = 1
                remaining.append((fname, max(1, total)))
            if not remaining:
                break
            if not body.drop_takeoff:
                for fname, _total in remaining:
                    cnt = main._file_takeoffs(project_id, fname)
                    if cnt > 0:
                        raise HTTPException(
                            409,
                            detail={
                                "code": "page_has_takeoff",
                                "file": fname,
                                "takeoffs": cnt,
                                "message": f"{fname} carries {cnt} takeoff item{'s' if cnt != 1 else ''}; pass drop_takeoff=true to remove it anyway.",
                            },
                        )
            for fname, total in remaining:
                res = main.remove_document(project_id, fname, request)
                removed_files.append(fname)
                if res.get("token"):
                    restore_tokens.append({"file": fname, "token": str(res["token"])})
                for p in range(1, total + 1):
                    deleted_sheets.append(page_tools.sheet_key(fname, p))

    for fname, pages in partial_files:
        res = page_tool(
            project_id,
            PageToolBody(op="delete", file=fname, pages=pages, drop_takeoff=body.drop_takeoff, base_rev=cur_rev),
            request,
        )
        if res.get("rev") is not None:
            cur_rev = int(res["rev"])
        edited_files.append({"file": fname, "new_file": res.get("new_file"), "deleted_pages": pages, "rev": res.get("rev")})
        for p in pages:
            deleted_sheets.append(page_tools.sheet_key(fname, p))

    return {
        "ok": True,
        "deleted_sheets": deleted_sheets,
        "removed_files": removed_files,
        "edited_files": edited_files,
        "restore_tokens": restore_tokens,
        "unmatched": unmatched,
        "rev": cur_rev,
    }
