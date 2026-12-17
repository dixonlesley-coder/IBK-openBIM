"""FastAPI routes for Unified 3D BIM (Levels, Sheet Alignment, 3D Build, Element Edit, Unified IFC4).

Routes:
  - ``GET    /api/projects/{project_id}/bim``
  - ``PUT    /api/projects/{project_id}/bim``
  - ``POST   /api/projects/{project_id}/bim/detect-levels``
  - ``POST   /api/projects/{project_id}/bim/align-sheets``
  - ``PUT    /api/projects/{project_id}/bim/align-sheets/{sheet_id:path}``
  - ``POST   /api/projects/{project_id}/bim/build``
  - ``PATCH  /api/projects/{project_id}/bim/elements/{element_id}``
  - ``DELETE /api/projects/{project_id}/bim/elements/{element_id}``
  - ``POST   /api/projects/{project_id}/bim/accept``
  - ``GET    /api/projects/{project_id}/bim/ifc/export``
"""
from __future__ import annotations

import inspect
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

import bim_model
import mep_api
import store

router = APIRouter(tags=["bim"])


def _require_project(project_id: str) -> dict[str, Any]:
    if not store.is_safe_id(project_id):
        raise HTTPException(403, "invalid project id")
    rec = store.get_project(project_id)
    if rec is None:
        raise HTTPException(404, "project not found")
    return rec


def _import_bim_levels():
    try:
        import bim_levels
        return bim_levels
    except ImportError as exc:
        raise HTTPException(503, f"bim_levels module is not available: {exc}") from exc


def _call_flex(fn, *args, **kwargs):
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    return fn(*args, **{k: v for k, v in kwargs.items() if k in params})


# ── Request Bodies ──────────────────────────────────────────────────────────


class BimSaveBody(BaseModel):
    model_config = ConfigDict(extra="allow")
    levels: list[dict[str, Any]] | None = None
    ground_index: int | None = None
    manual_locked: bool | None = None
    grids: list[dict[str, Any]] | None = None
    sheet_alignments: dict[str, dict[str, Any]] | None = None
    elements: list[dict[str, Any]] | None = None
    expected_rev: int | None = None


class ForceBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    force: bool = False


class ManualAlignBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    origin_x_px: float | None = None
    origin_y_px: float | None = None
    dx_m: float | None = None
    dy_m: float | None = None
    p1_px: list[float] | None = None
    p2_px: list[float] | None = None
    target1_m: list[float] | None = None
    target2_m: list[float] | None = None
    rotation_deg: float | None = None
    floor_index: int | None = None


class BimBuildBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    disciplines: list[str] | None = None
    sheet_ids: list[str] | None = None
    force_levels: bool = False
    force_align: bool = False


class BimElementPatchBody(BaseModel):
    model_config = ConfigDict(extra="allow")


class BimAcceptBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    discipline: str | None = None
    ids: list[str] | None = None


# ── Model Read / Write ──────────────────────────────────────────────────────


@router.get("/api/projects/{project_id}/bim")
def get_bim(project_id: str, user: dict = Depends(mep_api._read_user)) -> dict[str, Any]:
    _require_project(project_id)
    bim = bim_model.load_bim(project_id)
    return {**bim, "summary": bim_model.bim_summary(bim)}


@router.put("/api/projects/{project_id}/bim")
def put_bim(project_id: str, body: BimSaveBody, user: dict = Depends(mep_api._edit_user)) -> dict[str, Any]:
    _require_project(project_id)
    payload = body.model_dump(exclude_none=True)
    expected_rev = payload.pop("expected_rev", None)
    try:
        saved = bim_model.save_bim(project_id, payload, expected_rev=expected_rev)
    except bim_model.BimConflictError as exc:
        raise HTTPException(
            409,
            {"error": "bim_model_conflict", "rev": exc.current_rev, "expected_rev": exc.expected_rev},
        ) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    bim_model.sync_obstacles_from_bim(project_id, saved)
    return {**saved, "summary": bim_model.bim_summary(saved)}


# ── Levels & Multi-Sheet Grid Alignment ─────────────────────────────────────


@router.post("/api/projects/{project_id}/bim/detect-levels")
def detect_levels(
    project_id: str,
    body: ForceBody | None = None,
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    _require_project(project_id)
    body = body or ForceBody()
    mod = _import_bim_levels()
    res = mod.extract_project_levels(project_id, force=body.force) or {}
    bim = bim_model.load_bim(project_id)
    out = dict(res) if isinstance(res, dict) else {}
    out.update({
        "project_id": project_id,
        "rev": bim["rev"],
        "levels": bim["levels"],
        "ground_index": bim["ground_index"],
        "manual_locked": bim["manual_locked"],
        "summary": bim_model.bim_summary(bim),
    })
    return out


@router.post("/api/projects/{project_id}/bim/align-sheets")
def align_sheets(
    project_id: str,
    body: ForceBody | None = None,
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    _require_project(project_id)
    body = body or ForceBody()
    mod = _import_bim_levels()
    res = mod.align_project_sheets(project_id, force=body.force) or {}
    bim = bim_model.load_bim(project_id)
    out = dict(res) if isinstance(res, dict) else {}
    out.update({
        "project_id": project_id,
        "rev": bim["rev"],
        "grids": bim["grids"],
        "sheet_alignments": bim["sheet_alignments"],
        "summary": bim_model.bim_summary(bim),
    })
    return out


@router.put("/api/projects/{project_id}/bim/align-sheets/{sheet_id:path}")
def set_sheet_alignment(
    project_id: str,
    sheet_id: str,
    body: ManualAlignBody,
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    _require_project(project_id)
    mod = _import_bim_levels()
    kw = body.model_dump(exclude_none=True)
    try:
        res = _call_flex(mod.set_sheet_manual_alignment, project_id, sheet_id, **kw)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    bim = bim_model.load_bim(project_id)
    bim_model.sync_obstacles_from_bim(project_id, bim)
    alignment = (
        res.get("alignment")
        if isinstance(res, dict) and isinstance(res.get("alignment"), dict)
        else bim["sheet_alignments"].get(sheet_id)
    )
    return {
        "project_id": project_id,
        "rev": bim["rev"],
        "sheet_id": sheet_id,
        "alignment": alignment,
        "sheet_alignments": bim["sheet_alignments"],
        "grids": bim["grids"],
    }


# ── 1-Click 3D BIM Build ────────────────────────────────────────────────────


@router.post("/api/projects/{project_id}/bim/build")
def build_bim(
    project_id: str,
    body: BimBuildBody | None = None,
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    import bim_builder

    _require_project(project_id)
    body = body or BimBuildBody()
    disciplines = tuple(body.disciplines) if body.disciplines else ("architectural", "structural", "mep")
    try:
        return bim_builder.build_3d_bim(
            project_id,
            disciplines=disciplines,
            sheet_ids=body.sheet_ids,
            force_levels=body.force_levels,
            force_align=body.force_align,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


# ── Interactive 3D Element Editing & Proposal Acceptance ────────────────────


@router.patch("/api/projects/{project_id}/bim/elements/{element_id}")
def patch_bim_element(
    project_id: str,
    element_id: str,
    body: BimElementPatchBody,
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    _require_project(project_id)
    patch_data = body.model_dump(exclude_unset=True)
    try:
        saved, updated, obs_count = bim_model.patch_element(
            project_id, element_id, patch_data, sync_obstacles=True
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "project_id": project_id,
        "rev": saved["rev"],
        "element": updated,
        "obstacles_synced": obs_count,
    }


@router.delete("/api/projects/{project_id}/bim/elements/{element_id}")
def delete_bim_element(
    project_id: str,
    element_id: str,
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    _require_project(project_id)
    try:
        saved, _removed, obs_count = bim_model.delete_element(
            project_id, element_id, sync_obstacles=True
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {
        "project_id": project_id,
        "rev": saved["rev"],
        "deleted_id": element_id,
        "obstacles_synced": obs_count,
    }


@router.post("/api/projects/{project_id}/bim/accept")
def accept_bim_proposals(
    project_id: str,
    body: BimAcceptBody | None = None,
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    _require_project(project_id)
    body = body or BimAcceptBody()
    saved, accepted = bim_model.accept_proposals(
        project_id, discipline=body.discipline, ids=body.ids
    )
    return {
        "project_id": project_id,
        "rev": saved["rev"],
        "accepted_count": accepted,
        "elements_count": len(saved["elements"]),
    }


# ── Unified Multi-Discipline IFC4 Export ────────────────────────────────────


@router.get("/api/projects/{project_id}/bim/ifc/export")
def export_bim_ifc(
    project_id: str,
    disciplines: str = Query("architectural,structural,mep"),
    user: dict = Depends(mep_api._read_user),
) -> Response:
    import rebar_details
    from mep_ifc.ifc_export import export_unified_ifc

    proj_rec = _require_project(project_id)
    disc_list = [d.strip().lower() for d in str(disciplines or "").split(",") if d.strip()]
    if not disc_list:
        disc_list = ["architectural", "structural", "mep"]

    bim = bim_model.load_bim(project_id)
    try:
        rebar_data = rebar_details.resolve_project_rebar(project_id)
    except Exception:  # noqa: BLE001
        rebar_data = {"members": []}

    doc = None
    solve_res = None
    origin_raw = None
    if "mep" in disc_list:
        try:
            mep_rec = mep_api._load_or_init(project_id)
            eff = mep_api.effective_mechx(project_id, mep_rec["mechx"], mep_api._annotations(project_id))
            doc = mep_api._validate_mechx(eff)
            origin_raw = (mep_rec["mechx"].get("project") or {}).get("ifc_origin_transform")
            try:
                solve_res = mep_api._solve_doc(doc, sync_duties=True)
            except Exception:  # noqa: BLE001
                solve_res = None
        except Exception:  # noqa: BLE001
            doc = None

    ifc_bytes = export_unified_ifc(
        doc,
        solve_res,
        bim_model=bim,
        rebar_data=rebar_data,
        disciplines=tuple(disc_list),
        origin_transform=origin_raw,
    )
    raw_name = str(proj_rec.get("name") or project_id)
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_name).strip("_") or project_id
    return Response(
        ifc_bytes,
        media_type="application/x-step",
        headers={
            "Content-Disposition": f'attachment; filename="{stem}-bim.ifc"',
            "X-Bim-Rev": str(bim["rev"]),
        },
    )
