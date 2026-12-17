"""FastAPI routes for Structural Rebar Details, kg/m & kg/m² factors, AI Vision extraction, and Canvas sync."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

import rebar_details
import store
from deps import require_auth
from project_lock import project_write_lock

router = APIRouter()


class RebarSaveBody(BaseModel):
    model_config = ConfigDict(extra="allow")
    settings: dict[str, Any] | None = None
    members: list[dict[str, Any]] = []


class RebarSheetBody(BaseModel):
    sheet_ids: list[str] | None = None
    auto_measure: bool | None = None


def _require_project(project_id: str) -> None:
    if not store.is_safe_id(project_id) or store.get_project(project_id) is None:
        raise HTTPException(404, "project not found")


@router.get("/api/projects/{project_id}/rebar-details")
def get_rebar_details(project_id: str, _: None = Depends(require_auth)) -> dict[str, Any]:
    _require_project(project_id)
    return rebar_details.resolve_project_rebar(project_id)


@router.put("/api/projects/{project_id}/rebar-details")
def put_rebar_details(project_id: str, body: RebarSaveBody, _: None = Depends(require_auth)) -> dict[str, Any]:
    _require_project(project_id)
    with project_write_lock(project_id):
        rebar_details.save_raw(project_id, body.settings, body.members)
    return rebar_details.resolve_project_rebar(project_id)


@router.post("/api/projects/{project_id}/rebar-details/extract")
def extract_rebar(project_id: str, body: RebarSheetBody | None = None, _: None = Depends(require_auth)) -> dict[str, Any]:
    _require_project(project_id)
    return rebar_details.extract_rebar_details(
        project_id,
        sheet_ids=(body.sheet_ids if body else None),
        auto_measure=(body.auto_measure if body else None),
    )


@router.post("/api/projects/{project_id}/rebar-details/auto-count")
def auto_count_rebar(project_id: str, body: RebarSheetBody | None = None, _: None = Depends(require_auth)) -> dict[str, Any]:
    _require_project(project_id)
    return rebar_details.auto_count_plan_tags(project_id, sheet_ids=(body.sheet_ids if body else None))


@router.post("/api/projects/{project_id}/rebar-details/sync-canvas")
def sync_rebar_canvas(project_id: str, _: None = Depends(require_auth)) -> dict[str, Any]:
    _require_project(project_id)
    return rebar_details.sync_to_canvas(project_id)


@router.post("/api/projects/{project_id}/rebar-details/push-estimate")
def push_rebar_estimate(project_id: str, _: None = Depends(require_auth)) -> dict[str, Any]:
    _require_project(project_id)
    return rebar_details.push_to_estimate(project_id)
