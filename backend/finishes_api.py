"""HTTP API router for Architectural Detail Finishes extraction, manual editing, and 3D BIM/Takeoff sync.

Routes:
  - ``GET  /api/projects/{project_id}/detail-finishes``
  - ``POST /api/projects/{project_id}/detail-finishes/extract``
  - ``PUT  /api/projects/{project_id}/detail-finishes``
  - ``POST /api/projects/{project_id}/detail-finishes/apply``
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

import ai_features
import deps
import detail_finishes
import mep_api
import store

router = APIRouter(tags=["detail-finishes"])


def _require_project(project_id: str) -> dict[str, Any]:
    if not store.is_safe_id(project_id):
        raise HTTPException(status_code=403, detail="invalid project id")
    rec = store.get_project(project_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="project not found")
    return rec


class ExtractFinishesBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    sheet_ids: list[str] | None = None
    force: bool = False
    auto_apply: bool = True


class SaveFinishesBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    materials: list[dict[str, Any]] | None = None
    assignments: list[dict[str, Any]] | None = None
    auto_apply: bool = True
    status: str | None = None
    sheets_scanned: list[str] | None = None


class ApplyFinishesBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    rebuild_bim: bool = True
    sync_takeoffs: bool = True


def _format_response(
    project_id: str,
    doc: dict[str, Any],
    *,
    applied: dict[str, Any] | None = None,
    ok: bool | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        **doc,
        "project_id": project_id,
        "vision_available": bool(ai_features.vision_available()),
        "sign_in_url": str(doc.get("sign_in_url") or ai_features.SIGN_IN_URL),
        "detail_finishes": doc,
    }
    if applied is not None:
        out["bim_rev"] = int(applied.get("bim_rev") or 0)
        out["coverings_count"] = int(applied.get("coverings_count") or 0)
        out["takeoff_shapes_count"] = int(applied.get("takeoff_shapes_count") or 0)
        out["applied_summary"] = applied.get("applied_summary") or doc.get("applied_summary") or {}
        out["ok"] = bool(applied.get("ok", True)) if ok is None else bool(ok)
    elif ok is not None:
        out["ok"] = bool(ok)
    return out


@router.get("/api/projects/{project_id}/detail-finishes")
def get_detail_finishes(
    project_id: str,
    _: None = Depends(deps.require_auth),
    user: dict = Depends(mep_api._read_user),
) -> dict[str, Any]:
    _ = user
    _require_project(project_id)
    doc = detail_finishes.load_detail_finishes(project_id)
    return _format_response(project_id, doc)


@router.post("/api/projects/{project_id}/detail-finishes/extract")
def extract_detail_finishes(
    project_id: str,
    body: ExtractFinishesBody | None = Body(default=None),
    _: None = Depends(deps.require_auth),
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    _ = user
    _require_project(project_id)
    opts = body or ExtractFinishesBody()
    doc = detail_finishes.extract_project_detail_finishes(
        project_id,
        sheet_ids=opts.sheet_ids,
        force=opts.force,
    )
    applied: dict[str, Any] | None = None
    if doc.get("status") == "ready" and opts.auto_apply:
        applied = detail_finishes.apply_detail_finishes_to_project(
            project_id,
            rebuild_bim=True,
            sync_takeoffs=True,
            finishes_doc=doc,
        )
        doc = applied["detail_finishes"]
    is_ok = doc.get("status") not in ("sign_in_required", "error")
    return _format_response(project_id, doc, applied=applied, ok=is_ok)


@router.put("/api/projects/{project_id}/detail-finishes")
def put_detail_finishes(
    project_id: str,
    body: SaveFinishesBody,
    _: None = Depends(deps.require_auth),
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    _ = user
    _require_project(project_id)
    existing = detail_finishes.load_detail_finishes(project_id)
    materials = body.materials if body.materials is not None else existing.get("materials") or []
    assignments = body.assignments if body.assignments is not None else existing.get("assignments") or []

    next_status = str(body.status or "").strip().lower()
    if next_status not in ("ready", "manual", "idle"):
        cur_st = str(existing.get("status") or "").strip().lower()
        next_status = "ready" if cur_st == "ready" else ("manual" if (materials or assignments) else "idle")

    payload = {
        **existing,
        "materials": materials,
        "assignments": assignments,
        "sheets_scanned": body.sheets_scanned if body.sheets_scanned is not None else existing.get("sheets_scanned") or [],
        "status": next_status,
        "provider": existing.get("provider") or "manual",
    }
    saved = detail_finishes.save_detail_finishes(project_id, payload)
    applied: dict[str, Any] | None = None
    if body.auto_apply:
        applied = detail_finishes.apply_detail_finishes_to_project(
            project_id,
            rebuild_bim=True,
            sync_takeoffs=True,
            finishes_doc=saved,
        )
        saved = applied["detail_finishes"]
    return _format_response(project_id, saved, applied=applied, ok=True)


@router.post("/api/projects/{project_id}/detail-finishes/apply")
def apply_detail_finishes(
    project_id: str,
    body: ApplyFinishesBody | None = Body(default=None),
    _: None = Depends(deps.require_auth),
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    _ = user
    _require_project(project_id)
    opts = body or ApplyFinishesBody()
    applied = detail_finishes.apply_detail_finishes_to_project(
        project_id,
        rebuild_bim=opts.rebuild_bim,
        sync_takeoffs=opts.sync_takeoffs,
    )
    return _format_response(project_id, applied["detail_finishes"], applied=applied, ok=True)
