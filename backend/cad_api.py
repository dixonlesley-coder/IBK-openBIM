"""FastAPI router for native CAD (ibk-cad-scene/1) creation, load, save, delta patch, and DWG/DXF/PDF export.

Routes:
  - ``GET   /api/projects/{project_id}/cad/sheets``
  - ``POST  /api/projects/{project_id}/cad/sheets``
  - ``GET   /api/projects/{project_id}/cad/sheet`` (``?sheet=<key>``)
  - ``GET   /api/projects/{project_id}/cad/sheets/{sheet_name}`` (``?page=1``)
  - ``PUT   /api/projects/{project_id}/cad/sheet`` (``?sheet=<key>``)
  - ``PUT   /api/projects/{project_id}/cad/sheets/{sheet_name}`` (``?page=1``)
  - ``PATCH /api/projects/{project_id}/cad/sheet`` (``?sheet=<key>``)
  - ``PATCH /api/projects/{project_id}/cad/sheets/{sheet_name}`` (``?page=1``)
  - ``POST  /api/projects/{project_id}/cad/export``
  - ``GET   /api/projects/{project_id}/cad/export``
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import logging
import re
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

import cad_scene
import deps
import display_format
import metering
import plan_index
from collab import workspace as shared_workspace
import store
import upload_limits
from project_access import can_access
from project_lock import project_write_lock

log = logging.getLogger("spline.cad_api")
router = APIRouter(tags=["cad"])


def _require_project(project_id: str) -> dict[str, Any]:
    if not store.is_safe_id(project_id):
        raise HTTPException(status_code=404, detail="project not found")
    rec = store.get_project(project_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="project not found")
    return rec


def _require_editor(project_id: str, request: Request) -> dict[str, Any]:
    user = deps.current_user(request)
    if deps.is_read_only(user) or not can_access(project_id, user, "edit"):
        raise HTTPException(status_code=403, detail="project editing permission required")
    return user


def _source_dir(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / "source"


def _resolve_sheet_id(sheet_name: str, page: int = 1) -> str:
    raw = str(sheet_name or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="sheet identifier is required")
    if "#" in raw:
        return raw
    return raw if int(page or 1) <= 1 else f"{raw}#{int(page)}"


def _safe_cad_stem(raw: str, fallback: str = "CAD-Sheet") -> str:
    s = re.split(r"[\\/]", str(raw or ""))[-1]
    s = "".join(ch for ch in s if ch >= " " and ch != "\x7f").replace(":", "_")
    s = s.strip().rstrip(". ")
    if s.lower().endswith(".cad"):
        s = s[:-4]
    s = re.sub(r"[^\w\-. ]+", "_", s).strip(" .")
    if not s or s in {".", ".."}:
        s = fallback
    return s[:120]


def _manifest_summary(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": manifest.get("schema", cad_scene.SCHEMA_MANIFEST),
        "name": manifest.get("name"),
        "orig_name": manifest.get("orig_name"),
        "converted_from": manifest.get("converted_from"),
        "split_mode": manifest.get("split_mode"),
        "pages": int(manifest.get("pages") or len(manifest.get("sheets") or [])),
        "sheets": list(manifest.get("sheets") or []),
    }


def _cad_meta_from_scenes(
    scenes: list[dict[str, Any]],
    *,
    split_mode: str = "blank",
    dxf_version: str = "R2010",
) -> dict[str, Any]:
    first_units = (scenes[0].get("units") or {}) if scenes else {}
    return {
        "version": 1,
        "dxf_version": dxf_version,
        "insunits_code": int(first_units.get("insunits") or 0),
        "insunits": str(first_units.get("code") or "mm"),
        "split_mode": split_mode,
        "sheets": [
            {
                "layout": str(sc.get("layout") or ""),
                "sheet_no": str(sc.get("sheet_no") or ""),
                "sheet_title": str(sc.get("sheet_title") or ""),
                "frame_index": idx,
                "split_mode": split_mode,
                "insunits_code": int((sc.get("units") or {}).get("insunits") or 0),
                "insunits": str((sc.get("units") or {}).get("code") or "mm"),
                "meters_per_cad_unit": float((sc.get("units") or {}).get("meters_per_unit") or 0.001),
                "units_per_px": float((sc.get("viewport") or {}).get("units_per_px") or 0.0),
                "cad_scale_label": (sc.get("units") or {}).get("scale_hint"),
                "confidence": "high" if (sc.get("units") or {}).get("verified") else "medium",
                "layers": [
                    str(l.get("name") or "")
                    for l in (sc.get("layers") or [])
                    if l.get("on", True) and not l.get("frozen", False)
                ],
            }
            for idx, sc in enumerate(scenes)
        ],
    }


def _cad_summary_from_manifest(manifest: dict[str, Any], scenes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    m_sheets = manifest.get("sheets") or []
    src = scenes if scenes is not None else m_sheets
    text_lines = 0
    if scenes is not None:
        import sheet_image
        text_lines = sum(len(sheet_image.cad_scene_words_and_lines(sc)[1]) for sc in scenes)
    return {
        "layouts": [str(s.get("layout") or "") for s in src],
        "sheet_nos": [str(s.get("sheet_no") or "") for s in src],
        "sheet_titles": [str(s.get("sheet_title") or "") for s in src],
        "split_mode": str(manifest.get("split_mode") or "blank"),
        "entity_count": sum(
            len(s.get("entities") or []) if "entities" in s else int(s.get("entity_count") or 0)
            for s in src
        ),
        "text_lines": text_lines,
        "pictures_not_drawn": 0,
        "units": [str((s.get("units") or {}).get("code") or "mm") for s in src],
    }


def _sync_bundle_shared(source_dir: Path, cad_name: str) -> None:
    if not shared_workspace.enabled():
        return
    base = cad_scene._safe_basename(cad_name)
    m_path = source_dir / base
    if m_path.is_file():
        upload_limits.write(m_path, m_path.read_bytes())
    sheets_dir = source_dir / f"{base}.sheets"
    if sheets_dir.is_dir():
        for sp in sorted(sheets_dir.iterdir()):
            if sp.is_file():
                upload_limits.write(sp, sp.read_bytes())


def _write_sibling_cad_meta(source_dir: Path, cad_name: str, cad_meta: dict[str, Any] | None) -> None:
    if not isinstance(cad_meta, dict):
        return
    stem = Path(cad_name).stem
    meta_path = source_dir / f"{stem}.cad_meta.json"
    data = json.dumps(cad_meta, ensure_ascii=False).encode("utf-8")
    if shared_workspace.enabled():
        upload_limits.write(meta_path, data)
    else:
        cad_scene._atomic_write_bytes(meta_path, data)


def _refresh_source_entry(
    project_id: str,
    source_dir: Path,
    cad_name: str,
    manifest: dict[str, Any],
    *,
    touch: bool = True,
) -> dict[str, Any] | None:
    m_path = source_dir / cad_scene._safe_basename(cad_name)
    if not m_path.is_file():
        return None
    m_bytes = m_path.read_bytes()
    m_sha = hashlib.sha256(m_bytes).hexdigest()

    # Rebuild sibling .cad_meta.json from manifest / loaded scenes if needed
    existing_meta: dict[str, Any] = {}
    meta_path = source_dir / f"{Path(cad_name).stem}.cad_meta.json"
    if meta_path.is_file():
        try:
            existing_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing_meta = {}
    if isinstance(manifest.get("cad_meta"), dict):
        cad_meta = manifest["cad_meta"]
    else:
        loaded_scenes: list[dict[str, Any]] = []
        for row in manifest.get("sheets") or []:
            try:
                loaded_scenes.append(cad_scene.load_cad_scene(source_dir, str(row["sheet_id"])))
            except Exception:  # noqa: BLE001
                pass
        cad_meta = _cad_meta_from_scenes(
            loaded_scenes,
            split_mode=str(manifest.get("split_mode") or existing_meta.get("split_mode") or "blank"),
            dxf_version=str(existing_meta.get("dxf_version") or "R2010"),
        ) if loaded_scenes else existing_meta
    if cad_meta:
        _write_sibling_cad_meta(source_dir, cad_name, cad_meta)

    updated_entry: dict[str, Any] | None = None

    def _mutate(rec: dict[str, Any]) -> None:
        nonlocal updated_entry
        saved = list(rec.get("source_files") or [])
        for idx, item in enumerate(saved):
            if isinstance(item, dict) and Path(str(item.get("name") or "")).name == cad_name:
                nxt = dict(item)
                nxt["bytes"] = len(m_bytes)
                nxt["sha256"] = m_sha
                nxt["format"] = "cad"
                nxt["pages"] = int(manifest.get("pages") or len(manifest.get("sheets") or []))
                cad_info = dict(nxt.get("cad") or {})
                cad_info.update(_cad_summary_from_manifest(manifest))
                if "dwg" in (item.get("cad") or {}):
                    cad_info["dwg"] = item["cad"]["dwg"]
                nxt["cad"] = cad_info
                saved[idx] = nxt
                updated_entry = nxt
                break
        rec["source_files"] = saved

    store.mutate_project(project_id, _mutate, touch=touch)
    _sync_bundle_shared(source_dir, cad_name)
    return updated_entry


def _uploader_dict() -> dict[str, Any] | None:
    user = metering.CALLER.get()
    if not user or user.get("role") in ("service",):
        return None
    from collab.identity import user_id as stable_id

    uid = stable_id(user)
    if user.get("role") == "agent":
        return {
            "user_id": "agent",
            "name": "Assistant",
            "kind": "agent",
            **({"on_behalf_of_id": uid} if uid else {}),
        }
    name = str(user.get("name") or "")[:120]
    return {"user_id": uid or name, "name": name} if (uid or name) else None


def _normalize_patch_ops(raw_patch: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Normalize frontend cadHistory.js patch conventions to cad_scene.apply_cad_patch conventions."""
    patch = dict(raw_patch)

    # Normalize layer_ops (rename.newName -> new_name; op="set" -> "upsert"; unwrap patch={...})
    raw_lops = patch.get("layer_ops")
    if isinstance(raw_lops, list):
        norm_lops: list[dict[str, Any]] = []
        for lop in raw_lops:
            if not isinstance(lop, dict):
                continue
            item = dict(lop)
            op = str(item.get("op") or "").strip().lower()
            if op == "set":
                op = "upsert"
                item["op"] = op
            if op == "rename":
                old_n = item.get("old_name") or item.get("name")
                new_n = item.get("new_name") or item.get("newName")
                if old_n and new_n:
                    item["old_name"] = old_n
                    item["new_name"] = new_n
            elif op in ("add", "upsert", "update") and not isinstance(item.get("layer"), dict):
                if isinstance(item.get("patch"), dict):
                    merged = dict(item["patch"])
                    if item.get("name") and not merged.get("name"):
                        merged["name"] = item["name"]
                    item["layer"] = merged
                elif item.get("name"):
                    rest = {k: v for k, v in item.items() if k not in ("op", "patch")}
                    item["layer"] = rest
            norm_lops.append(item)
        patch["layer_ops"] = norm_lops

    # Separate block deletions (blocks_upsert[name] = None) from upserts
    del_blocks: list[str] = []
    raw_bu = patch.get("blocks_upsert")
    if isinstance(raw_bu, dict):
        kept_bu: dict[str, Any] = {}
        for bname, bdef in raw_bu.items():
            if bdef is None:
                del_blocks.append(str(bname))
            elif isinstance(bdef, dict):
                kept_bu[str(bname)] = bdef
        patch["blocks_upsert"] = kept_bu

    return patch, del_blocks


def _extract_base_rev(request: Request, body: dict[str, Any] | None = None) -> int | None:
    if isinstance(body, dict) and "base_rev" in body:
        val = body["base_rev"]
        if val is None:
            return None
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise HTTPException(status_code=400, detail="base_rev must be a nonnegative integer")
        return val
    return deps.model_base_rev(request, None)


# ── Request Bodies ──────────────────────────────────────────────────────────


class CreateCadSheetBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = ""
    units_code: str = "mm"
    width: float | None = Field(default=None, gt=0)
    height: float | None = Field(default=None, gt=0)
    grid_spacing: float | None = Field(default=None, gt=0)
    sheet_no: str = ""
    sheet_title: str = ""
    layout: str = ""
    append_to: str | None = None


class CadExportBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    format: Literal["dwg", "dxf", "pdf"] = "dxf"
    scope: Literal["sheet", "all_combined", "all_zip"] = "sheet"
    sheet_id: str | None = None
    cad_file: str | None = None
    include_cad: bool = True
    include_takeoff: bool = True
    include_pencil: bool = False
    version: str = "ACAD2018"
    units: str = "native"


# ── Sheet CRUD & Patch Routes ───────────────────────────────────────────────


@router.get("/api/projects/{project_id}/cad/sheets")
def list_cad_sheets(project_id: str, _: None = Depends(deps.require_auth)) -> dict[str, Any]:
    rec = _require_project(project_id)
    src_dir = _source_dir(project_id)
    out: list[dict[str, Any]] = []
    for entry in rec.get("source_files") or []:
        if not isinstance(entry, dict) or entry.get("kind") == "attachment" or entry.get("superseded_by"):
            continue
        name = Path(str(entry.get("name") or "")).name
        if not name.lower().endswith(".cad"):
            continue
        if not (src_dir / name).is_file():
            continue
        try:
            manifest = cad_scene.read_cad_manifest(src_dir, name)
        except Exception:  # noqa: BLE001
            continue
        out.append({
            "name": name,
            "sha256": entry.get("sha256") or "",
            "converted_from": entry.get("converted_from") or manifest.get("converted_from") or "",
            "pages": int(manifest.get("pages") or len(manifest.get("sheets") or [])),
            "cad": entry.get("cad") or {},
            "manifest": _manifest_summary(manifest),
        })
    return {"project_id": project_id, "sheets": out}


@router.post("/api/projects/{project_id}/cad/sheets")
def create_cad_sheet(
    project_id: str,
    body: CreateCadSheetBody,
    request: Request,
    _: None = Depends(deps.require_auth),
) -> dict[str, Any]:
    _require_project(project_id)
    _require_editor(project_id, request)
    source_dir = _source_dir(project_id)
    source_dir.mkdir(parents=True, exist_ok=True)

    uploader = _uploader_dict()
    created_entry: dict[str, Any] = {}
    created_scene: dict[str, Any] = {}
    created_manifest: dict[str, Any] = {}
    created_sid = ""

    with project_write_lock(project_id):
        rec = _require_project(project_id)
        saved = list(rec.get("source_files") or [])

        if body.append_to:
            target_cad = cad_scene._safe_basename(body.append_to)
            if not target_cad.lower().endswith(".cad"):
                target_cad = f"{target_cad}.cad"
            try:
                manifest = cad_scene.read_cad_manifest(source_dir, target_cad)
            except FileNotFoundError:
                raise HTTPException(status_code=404, detail=f"CAD drawing {target_cad!r} not found") from None
            existing_scenes = [
                cad_scene.load_cad_scene(source_dir, str(row["sheet_id"]))
                for row in (manifest.get("sheets") or [])
            ]
            next_page = len(existing_scenes) + 1
            created_sid = f"{target_cad}#{next_page}" if next_page > 1 else target_cad
            try:
                new_scene = cad_scene.create_blank_cad_scene(
                    created_sid,
                    name=body.name or body.sheet_title,
                    units_code=body.units_code,
                    width=body.width,
                    height=body.height,
                    grid_spacing=body.grid_spacing,
                    sheet_no=body.sheet_no,
                    sheet_title=body.sheet_title,
                    layout=body.layout,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from None
            all_scenes = [*existing_scenes, new_scene]
            cad_meta = _cad_meta_from_scenes(
                all_scenes,
                split_mode=str(manifest.get("split_mode") or "blank"),
            )
            created_manifest = cad_scene.write_cad_bundle(
                source_dir,
                Path(target_cad).stem,
                all_scenes,
                orig_name=str(manifest.get("orig_name") or target_cad),
                orig_sha256=str(manifest.get("orig_sha256") or ""),
                converted_from=str(manifest.get("converted_from") or "blank"),
                split_mode=str(manifest.get("split_mode") or "blank"),
                cad_meta=cad_meta,
            )
            _write_sibling_cad_meta(source_dir, target_cad, cad_meta)
            _sync_bundle_shared(source_dir, target_cad)
            m_bytes = (source_dir / target_cad).read_bytes()
            m_sha = hashlib.sha256(m_bytes).hexdigest()
            for idx, item in enumerate(saved):
                if isinstance(item, dict) and item.get("name") == target_cad:
                    nxt = dict(item)
                    nxt["bytes"] = len(m_bytes)
                    nxt["sha256"] = m_sha
                    nxt["pages"] = len(all_scenes)
                    nxt["cad"] = _cad_summary_from_manifest(created_manifest, all_scenes)
                    saved[idx] = nxt
                    created_entry = nxt
                    break
            if not created_entry:
                created_entry = {
                    "name": target_cad,
                    "bytes": len(m_bytes),
                    "sha256": m_sha,
                    "kind": "plan",
                    "format": "cad",
                    "orig_sha256": str(manifest.get("orig_sha256") or m_sha),
                    "converted_from": str(manifest.get("converted_from") or "blank"),
                    "pages": len(all_scenes),
                    "cad": _cad_summary_from_manifest(created_manifest, all_scenes),
                    **({"uploaded_by": uploader} if uploader else {}),
                }
                saved.append(created_entry)
            store.mutate_project(project_id, lambda r: r.__setitem__("source_files", saved))
            created_scene = new_scene
        else:
            raw_name = body.name or body.sheet_no or body.sheet_title or "CAD-Sheet"
            base_stem = _safe_cad_stem(raw_name)
            existing_names = {s.get("name") for s in saved if isinstance(s, dict)}
            stem = base_stem
            idx = 2
            while f"{stem}.cad" in existing_names or (source_dir / f"{stem}.cad").exists():
                stem = f"{base_stem}-{idx}"
                idx += 1
            cad_name = f"{stem}.cad"
            created_sid = cad_name
            try:
                new_scene = cad_scene.create_blank_cad_scene(
                    created_sid,
                    name=body.name or body.sheet_title,
                    units_code=body.units_code,
                    width=body.width,
                    height=body.height,
                    grid_spacing=body.grid_spacing,
                    sheet_no=body.sheet_no,
                    sheet_title=body.sheet_title,
                    layout=body.layout,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from None

            orig_sha = hashlib.sha256(f"{cad_name}:{uuid.uuid4().hex}".encode("utf-8")).hexdigest()
            cad_meta = _cad_meta_from_scenes([new_scene], split_mode="blank")
            created_manifest = cad_scene.write_cad_bundle(
                source_dir,
                stem,
                [new_scene],
                orig_name=cad_name,
                orig_sha256=orig_sha,
                converted_from="blank",
                split_mode="blank",
                cad_meta=cad_meta,
            )
            _write_sibling_cad_meta(source_dir, cad_name, cad_meta)
            _sync_bundle_shared(source_dir, cad_name)
            m_bytes = (source_dir / cad_name).read_bytes()
            m_sha = hashlib.sha256(m_bytes).hexdigest()
            created_entry = {
                "name": cad_name,
                "bytes": len(m_bytes),
                "sha256": m_sha,
                "kind": "plan",
                "format": "cad",
                "orig_sha256": orig_sha,
                "converted_from": "blank",
                "pages": 1,
                "cad": _cad_summary_from_manifest(created_manifest, [new_scene]),
                **({"uploaded_by": uploader} if uploader else {}),
            }
            saved.append(created_entry)
            store.mutate_project(project_id, lambda r: r.__setitem__("source_files", saved))
            created_scene = new_scene

    if created_scene.get("entities"):
        try:
            plan_index.schedule(project_id)
        except Exception:  # noqa: BLE001
            log.debug("plan_index.schedule skipped after blank CAD creation", exc_info=True)

    return {
        "sheet_id": created_sid,
        "entry": created_entry,
        "scene": created_scene,
        "manifest": _manifest_summary(created_manifest),
    }


def _load_scene_response(project_id: str, sheet_id: str) -> dict[str, Any]:
    _require_project(project_id)
    source_dir = _source_dir(project_id)
    try:
        if shared_workspace.enabled():
            cad_base, _ = cad_scene._parse_sheet_key(sheet_id)
            safe_base = cad_scene._safe_basename(cad_base)
            shared_workspace.materialize(source_dir / safe_base)
            sheet_path = cad_scene.resolve_cad_sheet_path(source_dir, sheet_id)
            shared_workspace.materialize(sheet_path)
        scene = cad_scene.load_cad_scene(source_dir, sheet_id)
        manifest = cad_scene.read_cad_manifest(source_dir, sheet_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"CAD sheet {sheet_id!r} not found") from None
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {**scene, "manifest": _manifest_summary(manifest)}


@router.get("/api/projects/{project_id}/cad/sheet")
def get_cad_sheet_by_query(
    project_id: str,
    sheet: str = Query(..., min_length=1),
    _: None = Depends(deps.require_auth),
) -> dict[str, Any]:
    return _load_scene_response(project_id, sheet)


@router.get("/api/projects/{project_id}/cad/sheets/{sheet_name}")
def get_cad_sheet(
    project_id: str,
    sheet_name: str,
    page: int = Query(1, ge=1),
    _: None = Depends(deps.require_auth),
) -> dict[str, Any]:
    return _load_scene_response(project_id, _resolve_sheet_id(sheet_name, page))


_DISPLAY_ENTITY_KEYS = frozenset({"color", "aci", "linetype", "lineweight_mm", "takeoff_binding"})
_DISPLAY_LAYER_KEYS = frozenset({"name", "locked", "color", "aci", "linetype", "lineweight_mm", "on", "frozen", "is_base"})


def _patch_requires_finishes_sync(norm_patch: dict[str, Any], del_blocks: list[str] | None = None) -> bool:
    """Return True when a CAD patch alters geometry, layer bindings/names, blocks, or calibration."""
    if norm_patch.get("add") or norm_patch.get("delete") or norm_patch.get("blocks_upsert") or del_blocks:
        return True
    if isinstance(norm_patch.get("units"), dict) and norm_patch["units"]:
        return True
    if norm_patch.get("frame") is not None or norm_patch.get("wcs_origin") is not None:
        return True

    for upd in norm_patch.get("update") or ():
        if not isinstance(upd, dict):
            continue
        fields = upd.get("patch") if isinstance(upd.get("patch"), dict) else {k: v for k, v in upd.items() if k != "id"}
        if any(k not in _DISPLAY_ENTITY_KEYS for k in fields):
            return True

    raw_lops = norm_patch.get("layer_ops")
    if isinstance(raw_lops, dict):
        lops_list = [{"op": "upsert", "name": k, **(v if isinstance(v, dict) else {})} for k, v in raw_lops.items()]
    else:
        lops_list = list(raw_lops or ())
    for lop in lops_list:
        if not isinstance(lop, dict):
            continue
        op = str(lop.get("op") or "upsert").strip().lower()
        if op not in ("add", "upsert", "update", "set"):
            return True
        inner = (
            lop.get("layer")
            if isinstance(lop.get("layer"), dict)
            else (lop.get("patch") if isinstance(lop.get("patch"), dict) else lop)
        )
        spec_keys = {k for k in inner if k not in ("op", "layer", "patch")}
        if any(k not in _DISPLAY_LAYER_KEYS for k in spec_keys):
            return True

    return False


def _sync_finishes_after_cad_edit(project_id: str, saved_scene: dict[str, Any]) -> dict[str, Any]:
    try:
        import bim_builder
        import detail_finishes

        fdoc = detail_finishes.load_detail_finishes(project_id)
        if fdoc.get("status") not in ("ready", "manual") or not (fdoc.get("materials") or fdoc.get("assignments")):
            return saved_scene

        rebuilt_bim_ok = False
        try:
            bim_builder.build_3d_bim(project_id, disciplines=("architectural", "structural", "mep"))
            rebuilt_bim_ok = True
        except Exception:  # noqa: BLE001
            log.warning("cad_api: bim_builder pre-rebuild failed for %s; falling back inside apply", project_id, exc_info=True)

        estimate_synced = False
        with project_write_lock(project_id):
            latest_doc = detail_finishes.load_detail_finishes(project_id)
            if latest_doc.get("status") not in ("ready", "manual") or not (
                latest_doc.get("materials") or latest_doc.get("assignments")
            ):
                return saved_scene
            applied = detail_finishes.apply_detail_finishes_to_project(
                project_id,
                rebuild_bim=not rebuilt_bim_ok,
                sync_takeoffs=True,
                finishes_doc=latest_doc,
            )

            try:
                import main as _main
                from modules.estimator_guide import pipeline

                rec = store.get_project(project_id)
                if rec is not None and pipeline.load_model(project_id) is not None and not pipeline.bid_is_locked(rec):
                    user = metering.CALLER.get() or {"name": "CAD Sync", "role": "estimator"}
                    _main._commit_annotations(project_id, None, {}, {}, user=user)
                    estimate_synced = True
            except HTTPException:
                log.debug("cad_api: skipped estimate sync after CAD edit for %s", project_id, exc_info=True)
            except Exception:  # noqa: BLE001
                log.warning("cad_api: estimate sync after CAD edit failed for %s", project_id, exc_info=True)

        out = dict(saved_scene)
        out["finishes_synced"] = True
        out["applied_summary"] = applied.get("applied_summary") or {}
        if estimate_synced:
            out["estimate_synced"] = True
        return out
    except Exception:  # noqa: BLE001
        log.warning("cad_api: detail finishes sync failed for %s", project_id, exc_info=True)
    return saved_scene


def _save_scene_impl(
    project_id: str,
    sheet_id: str,
    body: dict[str, Any],
    request: Request,
) -> dict[str, Any]:
    _require_project(project_id)
    _require_editor(project_id, request)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="request body must be a JSON object")

    base_rev = _extract_base_rev(request, body)
    if isinstance(body.get("scene"), dict):
        scene_in = dict(body["scene"])
    else:
        scene_in = {k: v for k, v in body.items() if k not in ("base_rev", "manifest")}
    scene_in.pop("manifest", None)

    source_dir = _source_dir(project_id)
    try:
        cad_base, _ = cad_scene._parse_sheet_key(sheet_id)
        lock_key = str((source_dir / cad_scene._safe_basename(cad_base)).resolve())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    with cad_scene._bundle_lock(lock_key):
        try:
            cur = cad_scene.load_cad_scene(source_dir, sheet_id)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"CAD sheet {sheet_id!r} not found") from None
        except IndexError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

        cur_rev = int(cur.get("rev") or 1)
        if base_rev is not None and base_rev != cur_rev:
            raise HTTPException(
                status_code=409,
                detail=f"CAD revision conflict for {sheet_id}: expected rev {base_rev}, current rev is {cur_rev}",
            )
        saved_scene = cad_scene.save_cad_scene(source_dir, sheet_id, scene_in)
        manifest = cad_scene.read_cad_manifest(source_dir, sheet_id)

    _refresh_source_entry(project_id, source_dir, manifest["name"], manifest, touch=True)
    return _sync_finishes_after_cad_edit(project_id, saved_scene)


@router.put("/api/projects/{project_id}/cad/sheet")
def put_cad_sheet_by_query(
    project_id: str,
    request: Request,
    sheet: str | None = Query(None),
    body: dict[str, Any] = Body(...),
    _: None = Depends(deps.require_auth),
) -> dict[str, Any]:
    target = sheet or (body.get("sheet_id") if isinstance(body, dict) else None) or ""
    if not target:
        raise HTTPException(status_code=400, detail="sheet query parameter or body.sheet_id is required")
    return _save_scene_impl(project_id, str(target), body, request)


@router.put("/api/projects/{project_id}/cad/sheets/{sheet_name}")
def put_cad_sheet(
    project_id: str,
    sheet_name: str,
    request: Request,
    page: int = Query(1, ge=1),
    body: dict[str, Any] = Body(...),
    _: None = Depends(deps.require_auth),
) -> dict[str, Any]:
    return _save_scene_impl(project_id, _resolve_sheet_id(sheet_name, page), body, request)


def _patch_scene_impl(
    project_id: str,
    sheet_id: str,
    body: dict[str, Any],
    request: Request,
) -> dict[str, Any]:
    _require_project(project_id)
    _require_editor(project_id, request)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="patch body must be a JSON object")

    base_rev = _extract_base_rev(request, body)
    norm_patch, del_blocks = _normalize_patch_ops(body)
    if base_rev is not None:
        norm_patch["base_rev"] = base_rev
    needs_finishes_sync = _patch_requires_finishes_sync(norm_patch, del_blocks)

    source_dir = _source_dir(project_id)
    try:
        cad_base, page_num = cad_scene._parse_sheet_key(sheet_id)
        safe_base = cad_scene._safe_basename(cad_base)
        lock_key = str((source_dir / safe_base).resolve())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    with cad_scene._bundle_lock(lock_key):
        try:
            saved_scene = cad_scene.apply_cad_patch(source_dir, sheet_id, norm_patch)
            if del_blocks:
                blocks = dict(saved_scene.get("blocks") or {})
                changed_blocks = False
                for bname in del_blocks:
                    if bname in blocks:
                        blocks.pop(bname, None)
                        changed_blocks = True
                if changed_blocks:
                    saved_scene["blocks"] = blocks
                    if saved_scene.get("entities"):
                        saved_scene["extents"] = cad_scene._compute_extents(saved_scene["entities"], blocks)
                    sheet_path = cad_scene.resolve_cad_sheet_path(source_dir, sheet_id)
                    gz_bytes = gzip.compress(
                        json.dumps(saved_scene, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                        compresslevel=5,
                    )
                    cad_scene._atomic_write_bytes(sheet_path, gz_bytes)
                    manifest = cad_scene.read_cad_manifest(source_dir, sheet_id)
                    for idx, row in enumerate(manifest.get("sheets") or []):
                        if int(row.get("page") or 0) == page_num:
                            manifest["sheets"][idx] = cad_scene._manifest_sheet_row(saved_scene, str(row["file"]))
                            break
                    cad_scene._atomic_write_bytes(
                        source_dir / safe_base,
                        json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                    )
            manifest = cad_scene.read_cad_manifest(source_dir, sheet_id)
        except cad_scene.ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"CAD sheet {sheet_id!r} not found") from None
        except IndexError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    _refresh_source_entry(project_id, source_dir, manifest["name"], manifest, touch=True)
    if not needs_finishes_sync:
        return saved_scene
    return _sync_finishes_after_cad_edit(project_id, saved_scene)


@router.patch("/api/projects/{project_id}/cad/sheet")
def patch_cad_sheet_by_query(
    project_id: str,
    request: Request,
    sheet: str | None = Query(None),
    body: dict[str, Any] = Body(...),
    _: None = Depends(deps.require_auth),
) -> dict[str, Any]:
    target = sheet or (body.get("sheet_id") if isinstance(body, dict) else None) or ""
    if not target:
        raise HTTPException(status_code=400, detail="sheet query parameter or body.sheet_id is required")
    return _patch_scene_impl(project_id, str(target), body, request)


@router.patch("/api/projects/{project_id}/cad/sheets/{sheet_name}")
def patch_cad_sheet(
    project_id: str,
    sheet_name: str,
    request: Request,
    page: int = Query(1, ge=1),
    body: dict[str, Any] = Body(...),
    _: None = Depends(deps.require_auth),
) -> dict[str, Any]:
    return _patch_scene_impl(project_id, _resolve_sheet_id(sheet_name, page), body, request)


# ── DWG / DXF / Vector Plot PDF Export ──────────────────────────────────────


def _clean_file_part(raw: str, fallback: str = "drawing") -> str:
    s = re.sub(r"[^\w \-.]+", "", str(raw or "").replace("#", " p")).strip()
    return s or fallback


def _filtered_annotations(project_id: str, *, include_pencil: bool = False) -> dict[str, Any]:
    import main as _main

    with project_write_lock(project_id), _main._ANN_LOCK:
        ann = _main._read_annotations(project_id)
    shapes = []
    for sh in ann.get("shapes") or []:
        if not isinstance(sh, dict):
            continue
        origin = sh.get("origin") if isinstance(sh.get("origin"), dict) else {}
        if origin.get("rejected"):
            continue
        if not include_pencil and origin.get("reviewed") is False:
            continue
        shapes.append(sh)
    return {**ann, "shapes": shapes}


def _collect_export_scenes(
    rec: dict[str, Any],
    source_dir: Path,
    *,
    scope: str,
    sheet_id: str | None,
    cad_file: str | None,
) -> list[dict[str, Any]]:
    if scope == "sheet":
        target = str(sheet_id or "").strip()
        if not target:
            cad_entries = [
                e for e in (rec.get("source_files") or [])
                if isinstance(e, dict)
                and not e.get("superseded_by")
                and e.get("kind") != "attachment"
                and str(e.get("name") or "").lower().endswith(".cad")
                and (source_dir / Path(str(e["name"])).name).is_file()
            ]
            if not cad_entries:
                raise HTTPException(status_code=404, detail="no CAD sheets found in this project")
            target = Path(str(cad_entries[0]["name"])).name
        try:
            return [cad_scene.load_cad_scene(source_dir, target)]
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"CAD sheet {target!r} not found") from None
        except IndexError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    # scope in ("all_combined", "all_zip") — always collect ALL active .cad sheets across the project
    _ = cad_file
    scenes: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    for e in rec.get("source_files") or []:
        if not isinstance(e, dict) or e.get("superseded_by") or e.get("kind") == "attachment":
            continue
        name = Path(str(e.get("name") or "")).name
        if not name.lower().endswith(".cad"):
            continue
        if name in seen_files or not (source_dir / name).is_file():
            continue
        seen_files.add(name)
        manifest = cad_scene.read_cad_manifest(source_dir, name)
        for row in manifest.get("sheets") or []:
            scenes.append(cad_scene.load_cad_scene(source_dir, str(row["sheet_id"])))
    if not scenes:
        raise HTTPException(status_code=404, detail="no CAD sheets found in this project")
    return scenes


def _dwg_version_arg(version: str) -> str:
    v = str(version or "ACAD2018").strip().upper()
    mapping = {
        "R2018": "ACAD2018",
        "ACAD2018": "ACAD2018",
        "AC1032": "ACAD2018",
        "R2013": "ACAD2013",
        "ACAD2013": "ACAD2013",
        "AC1027": "ACAD2013",
        "R2010": "ACAD2010",
        "ACAD2010": "ACAD2010",
        "AC1024": "ACAD2010",
        "R2007": "ACAD2007",
        "ACAD2007": "ACAD2007",
        "AC1021": "ACAD2007",
        "R2004": "ACAD2004",
        "ACAD2004": "ACAD2004",
        "AC1018": "ACAD2004",
        "R2000": "ACAD2000",
        "ACAD2000": "ACAD2000",
        "AC1015": "ACAD2000",
    }
    return mapping.get(v, "ACAD2018")


def _plot_scene_to_pdf_bytes(
    scene: dict[str, Any],
    *,
    include_cad: bool,
    include_takeoff: bool,
    annotations: dict[str, Any] | None,
    units_override: str | None,
) -> bytes:
    import cad_to_pdf
    import pdfdoc

    dxf_bytes = cad_scene.scenes_to_dxf_bytes(
        [scene],
        include_cad=include_cad,
        include_takeoff=include_takeoff,
        annotations=annotations,
        combined=False,
        units_override=units_override,
        dxf_version="R2010",
    )
    with tempfile.TemporaryDirectory(prefix="otp-cad-plot-") as td:
        dxf_p = Path(td) / "sheet.dxf"
        pdf_p = Path(td) / "sheet.pdf"
        dxf_p.write_bytes(dxf_bytes)
        try:
            cad_to_pdf.convert(str(dxf_p), str(pdf_p))
            if pdf_p.is_file():
                return pdf_p.read_bytes()
        except Exception:  # noqa: BLE001 - empty blank CAD sheet falls back to scaled blank page
            pass

    vp = scene.get("viewport") or {}
    w_pt = max(72.0, float(vp.get("logical_w") or 2400.0) / 2.0)
    h_pt = max(72.0, float(vp.get("logical_h") or 1695.0) / 2.0)
    doc = pdfdoc.open()
    try:
        doc.new_page(width=w_pt, height=h_pt)
        return doc.tobytes()
    finally:
        doc.close()


def _merge_pdf_bytes(pages_pdf: list[bytes]) -> bytes:
    if len(pages_pdf) == 1:
        return pages_pdf[0]
    import pdfdoc

    merged = pdfdoc.open()
    try:
        for chunk in pages_pdf:
            part = pdfdoc.open(stream=chunk)
            try:
                merged.insert_pdf(part)
            finally:
                part.close()
        return merged.tobytes()
    finally:
        merged.close()


def _run_cad_export(project_id: str, rec: dict[str, Any], opts: CadExportBody) -> Response:
    units_norm = str(opts.units or "native").strip().lower()
    if units_norm not in ("native", "mm", "cm", "m", "in", "ft"):
        raise HTTPException(status_code=422, detail='units must be "native", "mm", "cm", "m", "in", or "ft"')
    if not opts.include_cad and not opts.include_takeoff:
        raise HTTPException(status_code=422, detail="select include_cad and/or include_takeoff to export")

    units_override = None if units_norm == "native" else units_norm
    source_dir = _source_dir(project_id)
    scenes = _collect_export_scenes(
        rec,
        source_dir,
        scope=opts.scope,
        sheet_id=opts.sheet_id,
        cad_file=opts.cad_file,
    )
    ann = _filtered_annotations(project_id, include_pencil=opts.include_pencil) if opts.include_takeoff else None
    stem = _clean_file_part(rec.get("name") or project_id, project_id)
    unit_tag = units_override or "native"
    dxf_ver = str(opts.version or "R2010")
    dwg_ver = _dwg_version_arg(opts.version)

    if opts.format == "dxf":
        if opts.scope == "all_zip":
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for sc in scenes:
                    dxf_b = cad_scene.scenes_to_dxf_bytes(
                        [sc],
                        include_cad=opts.include_cad,
                        include_takeoff=opts.include_takeoff,
                        annotations=ann,
                        combined=False,
                        units_override=units_override,
                        dxf_version=dxf_ver,
                    )
                    part_name = _clean_file_part(sc.get("sheet_id") or sc.get("sheet_no") or "sheet")
                    zf.writestr(f"{stem} - {part_name} - {unit_tag}.dxf", dxf_b)
            fname = f"{stem} - cad-dxf - {unit_tag}.zip"
            return Response(
                content=buf.getvalue(),
                media_type="application/zip",
                headers={
                    "Content-Disposition": display_format.content_disposition(fname, plain_ok=True),
                    "X-Spline-Cad-Sheets": str(len(scenes)),
                },
            )

        dxf_bytes = cad_scene.scenes_to_dxf_bytes(
            scenes,
            include_cad=opts.include_cad,
            include_takeoff=opts.include_takeoff,
            annotations=ann,
            combined=(opts.scope == "all_combined"),
            units_override=units_override,
            dxf_version=dxf_ver,
        )
        part_name = (
            _clean_file_part(scenes[0].get("sheet_id") or "sheet")
            if opts.scope == "sheet"
            else "combined"
        )
        fname = f"{stem} - {part_name} - {unit_tag}.dxf"
        return Response(
            content=dxf_bytes,
            media_type="application/dxf",
            headers={
                "Content-Disposition": display_format.content_disposition(fname, plain_ok=True),
                "X-Spline-Cad-Sheets": str(len(scenes)),
            },
        )

    if opts.format == "dwg":
        try:
            if opts.scope == "all_zip":
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                    for sc in scenes:
                        dxf_b = cad_scene.scenes_to_dxf_bytes(
                            [sc],
                            include_cad=opts.include_cad,
                            include_takeoff=opts.include_takeoff,
                            annotations=ann,
                            combined=False,
                            units_override=units_override,
                            dxf_version="R2010",
                        )
                        dwg_b, _rep = cad_scene.export_cad_dwg_bytes(dxf_b, version=dwg_ver)
                        part_name = _clean_file_part(sc.get("sheet_id") or sc.get("sheet_no") or "sheet")
                        zf.writestr(f"{stem} - {part_name} - {unit_tag}.dwg", dwg_b)
                fname = f"{stem} - cad-dwg - {unit_tag}.zip"
                return Response(
                    content=buf.getvalue(),
                    media_type="application/zip",
                    headers={
                        "Content-Disposition": display_format.content_disposition(fname, plain_ok=True),
                        "X-Spline-Cad-Sheets": str(len(scenes)),
                    },
                )

            dxf_bytes = cad_scene.scenes_to_dxf_bytes(
                scenes,
                include_cad=opts.include_cad,
                include_takeoff=opts.include_takeoff,
                annotations=ann,
                combined=(opts.scope == "all_combined"),
                units_override=units_override,
                dxf_version="R2010",
            )
            dwg_bytes, _rep = cad_scene.export_cad_dwg_bytes(dxf_bytes, version=dwg_ver)
        except ValueError as exc:
            msg = str(exc)
            status = 503 if ("install ODA" in msg or "unavailable" in msg or "not found" in msg.lower()) else 502
            raise HTTPException(status_code=status, detail=msg) from None

        part_name = (
            _clean_file_part(scenes[0].get("sheet_id") or "sheet")
            if opts.scope == "sheet"
            else "combined"
        )
        fname = f"{stem} - {part_name} - {unit_tag}.dwg"
        return Response(
            content=dwg_bytes,
            media_type="application/acad",
            headers={
                "Content-Disposition": display_format.content_disposition(fname, plain_ok=True),
                "X-Spline-Cad-Sheets": str(len(scenes)),
            },
        )

    # opts.format == "pdf"
    per_sheet_pdfs = [
        _plot_scene_to_pdf_bytes(
            sc,
            include_cad=opts.include_cad,
            include_takeoff=opts.include_takeoff,
            annotations=ann,
            units_override=units_override,
        )
        for sc in scenes
    ]
    if opts.scope == "all_zip":
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for sc, pdf_b in zip(scenes, per_sheet_pdfs):
                part_name = _clean_file_part(sc.get("sheet_id") or sc.get("sheet_no") or "sheet")
                zf.writestr(f"{stem} - {part_name}.pdf", pdf_b)
        fname = f"{stem} - cad-pdf.zip"
        return Response(
            content=buf.getvalue(),
            media_type="application/zip",
            headers={
                "Content-Disposition": display_format.content_disposition(fname, plain_ok=True),
                "X-Spline-Cad-Sheets": str(len(scenes)),
            },
        )

    merged_pdf = _merge_pdf_bytes(per_sheet_pdfs)
    part_name = _clean_file_part(scenes[0].get("sheet_id") or "sheet") if opts.scope == "sheet" else "combined"
    fname = f"{stem} - {part_name}.pdf"
    return Response(
        content=merged_pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": display_format.content_disposition(fname, plain_ok=True),
            "X-Spline-Cad-Sheets": str(len(scenes)),
        },
    )


@router.post("/api/projects/{project_id}/cad/export")
def export_cad_post(
    project_id: str,
    body: CadExportBody,
    _: None = Depends(deps.require_auth),
) -> Response:
    rec = _require_project(project_id)
    return _run_cad_export(project_id, rec, body)


@router.get("/api/projects/{project_id}/cad/export")
def export_cad_get(
    project_id: str,
    format: Literal["dwg", "dxf", "pdf"] = "dxf",
    scope: Literal["sheet", "all_combined", "all_zip"] = "sheet",
    sheet_id: str | None = Query(None),
    sheet: str | None = Query(None),
    cad_file: str | None = Query(None),
    include_cad: bool = True,
    include_takeoff: bool = True,
    include_pencil: bool = False,
    version: str = "ACAD2018",
    units: str = "native",
    _: None = Depends(deps.require_auth),
) -> Response:
    rec = _require_project(project_id)
    opts = CadExportBody(
        format=format,
        scope=scope,
        sheet_id=sheet_id or sheet,
        cad_file=cad_file,
        include_cad=include_cad,
        include_takeoff=include_takeoff,
        include_pencil=include_pencil,
        version=version,
        units=units,
    )
    return _run_cad_export(project_id, rec, opts)
