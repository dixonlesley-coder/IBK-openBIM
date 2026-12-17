"""FastAPI routes for Bidirectional IFC4 & 3D Spatial Clash Detection.

Routes:
  - ``POST /api/projects/{project_id}/mep/ifc/import-arch``
  - ``POST /api/projects/{project_id}/mep/ifc/import-mep``
  - ``GET  /api/projects/{project_id}/mep/ifc/export``
  - ``GET  /api/projects/{project_id}/mep/ifc/storeys``
  - ``GET  /api/projects/{project_id}/mep/ifc/storeys/{storey_idx}.glb``
  - ``POST /api/projects/{project_id}/mep/clashes``
"""
from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

import mep_api
import store
from project_lock import project_write_lock

router = APIRouter(tags=["mep-ifc"])


def _ifc_dir(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / "ifc"


def _source_dir(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / "source"


async def _ifc_payload(request: Request) -> tuple[bytes, dict[str, Any]]:
    """Extract raw IFC bytes and options from multipart upload, JSON, or raw body."""
    ctype = (request.headers.get("content-type") or "").lower()
    if ctype.startswith("multipart/"):
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(422, "upload an .ifc file in the 'file' form field")
        raw = await upload.read()
        opts = {k: v for k, v in form.items() if k != "file"}
        return raw, opts

    if "application/json" in ctype:
        try:
            body = await request.json()
        except ValueError as error:
            raise HTTPException(422, f"invalid JSON payload: {error}") from error
        if not isinstance(body, dict):
            raise HTTPException(422, "JSON body must be an object")
        opts = {k: v for k, v in body.items() if k not in ("ifc_base64", "ifc_text", "ifc")}
        if isinstance(body.get("ifc_base64"), str):
            try:
                return base64.b64decode(body["ifc_base64"]), opts
            except ValueError as error:
                raise HTTPException(422, f"invalid base64 IFC: {error}") from error
        text = body.get("ifc_text") if isinstance(body.get("ifc_text"), str) else body.get("ifc")
        if isinstance(text, str):
            return text.encode("utf-8"), opts
        raise HTTPException(422, "JSON body must provide 'ifc_base64' or 'ifc_text'")

    raw = await request.body()
    if not raw:
        raise HTTPException(422, "empty IFC upload")
    return raw, dict(request.query_params)


def _truthy(v: Any, default: bool = True) -> bool:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(v)


def _float_opt(v: Any, default: float) -> float:
    if v is None or v == "":
        return default
    try:
        val = float(v)
        return val if val > 0 else default
    except (TypeError, ValueError):
        return default


# ── Architectural IFC Import ────────────────────────────────────────────────


@router.post("/api/projects/{project_id}/mep/ifc/import-arch")
async def ifc_import_arch(
    project_id: str,
    request: Request,
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    raw_ifc, opts = await _ifc_payload(request)
    q = dict(request.query_params)
    merged_opts = {**opts, **q}
    mpp = _float_opt(merged_opts.get("meters_per_pixel"), 0.02)
    gen_cuts = _truthy(merged_opts.get("generate_floor_cuts"), True)
    reg_sheets = _truthy(merged_opts.get("register_sheets"), True)
    replace_rooms = _truthy(merged_opts.get("replace_rooms"), True)
    replace_grids = _truthy(merged_opts.get("replace_grids"), True)
    expected = merged_opts.get("expected_rev")
    expected_rev = int(expected) if expected not in (None, "") else None

    with project_write_lock(project_id):
        if store.get_project(project_id) is None:
            raise HTTPException(404, "project not found")
        prev = mep_api._read_model(project_id)
        if prev is not None:
            mep_api._check_rev(prev, expected_rev)
            existing_mechx = prev["mechx"]
            next_rev = prev["rev"] + 1
        else:
            existing_mechx = mep_api._default_mechx(project_id, mep_api._annotations(project_id))
            next_rev = 1

        from mep_ifc import build_storey_meshes, generate_floor_cut_pdfs, import_arch_ifc

        try:
            arch_res = import_arch_ifc(
                raw_ifc,
                existing_mechx=existing_mechx,
                meters_per_pixel=mpp,
                replace_rooms=replace_rooms,
                replace_grids=replace_grids,
            )
        except Exception as error:  # noqa: BLE001
            raise HTTPException(422, f"failed to parse architectural IFC: {error}") from error

        # Build storey GLBs & persist obstacles.json
        glbs = build_storey_meshes(arch_res, _ifc_dir(project_id))

        # Optionally generate calibrated 2D 1.2m cut PDFs
        floor_cuts: list[dict[str, Any]] = []
        if gen_cuts:
            cuts = generate_floor_cut_pdfs(
                arch_res,
                _source_dir(project_id),
                register_project_id=project_id if reg_sheets else None,
            )
            floor_cuts = [{k: v for k, v in c.items() if k != "pdf_bytes"} for c in cuts]

        mep_api._validate_mechx(arch_res.mechx)
        rec = mep_api._write_model(project_id, arch_res.mechx, next_rev)

    return {
        "project_id": project_id,
        "rev": rec["rev"],
        "storeys": arch_res.storey_meta,
        "rooms_imported": arch_res.rooms_count,
        "grids_imported": arch_res.grids_count,
        "obstacles_count": len(arch_res.obstacles),
        "glbs_generated": sorted(glbs.keys()),
        "floor_cuts": floor_cuts,
        "ifc_origin_transform": arch_res.origin_transform.to_dict(),
        "summary": mep_api._summary(rec["mechx"]),
    }


# ── MEP IFC Import ──────────────────────────────────────────────────────────


@router.post("/api/projects/{project_id}/mep/ifc/import-mep")
async def ifc_import_mep(
    project_id: str,
    request: Request,
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    raw_ifc, opts = await _ifc_payload(request)
    merged_opts = {**opts, **dict(request.query_params)}
    merge = _truthy(merged_opts.get("merge"), True)
    do_solve = _truthy(merged_opts.get("solve"), False)
    preserve_sizes = _truthy(merged_opts.get("preserve_imported_sizes"), False)
    default_sheet_id = merged_opts.get("default_sheet_id") or None
    mpp = _float_opt(merged_opts.get("meters_per_pixel"), 0.02)
    expected = merged_opts.get("expected_rev")
    expected_rev = int(expected) if expected not in (None, "") else None

    with project_write_lock(project_id):
        if store.get_project(project_id) is None:
            raise HTTPException(404, "project not found")
        prev = mep_api._read_model(project_id)
        if prev is not None:
            mep_api._check_rev(prev, expected_rev)
            existing_mechx = prev["mechx"]
            next_rev = prev["rev"] + 1
        else:
            existing_mechx = mep_api._default_mechx(project_id, mep_api._annotations(project_id))
            next_rev = 1

        from mep_ifc import import_mep_ifc

        try:
            imp_res = import_mep_ifc(
                raw_ifc,
                existing_mechx=existing_mechx,
                default_meters_per_pixel=mpp,
                merge=merge,
                default_sheet_id=default_sheet_id,
                preserve_imported_sizes=preserve_sizes,
            )
        except Exception as error:  # noqa: BLE001
            raise HTTPException(422, f"failed to parse MEP IFC: {error}") from error

        mep_api._validate_mechx(mep_api.effective_mechx(project_id, imp_res.mechx, mep_api._annotations(project_id)))
        rec = mep_api._write_model(project_id, imp_res.mechx, next_rev)

    out: dict[str, Any] = {
        "project_id": project_id,
        "rev": rec["rev"],
        "imported": {
            "nodes": imp_res.nodes_imported,
            "edges": imp_res.edges_imported,
            "panels": imp_res.panels_imported,
            "systems": imp_res.systems_detected,
            "reviewed": False,
        },
        "ifc_origin_transform": imp_res.origin_transform.to_dict(),
        "summary": mep_api._summary(rec["mechx"]),
    }
    if do_solve:
        try:
            out["solve"] = mep_api._public(
                mep_api._run_solve(project_id, rec, sections=("water", "fire", "hvac", "electrical", "design_issues"))
            )
        except Exception as error:  # noqa: BLE001
            out["solve_error"] = f"{type(error).__name__}: {error}"
    return out


# ── Engineered MEP IFC4 Export ──────────────────────────────────────────────


@router.get("/api/projects/{project_id}/mep/ifc/export")
def ifc_export(
    project_id: str,
    user: dict = Depends(mep_api._read_user),
) -> Response:
    from mep_ifc import export_mep_ifc

    rec = mep_api._load_or_init(project_id)
    eff = mep_api.effective_mechx(project_id, rec["mechx"], mep_api._annotations(project_id))
    doc = mep_api._validate_mechx(eff)
    try:
        solve_res = mep_api._solve_doc(doc, sync_duties=True)
    except Exception:
        solve_res = None

    origin_raw = (rec["mechx"].get("project") or {}).get("ifc_origin_transform")
    ifc_bytes = export_mep_ifc(doc, solve_res, origin_transform=origin_raw)
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", doc.project_name or project_id).strip("_") or project_id
    return Response(
        ifc_bytes,
        media_type="application/x-step",
        headers={
            "Content-Disposition": f'attachment; filename="{stem}-mep.ifc"',
            "X-Mep-Rev": str(rec["rev"]),
        },
    )


# ── Storey GLBs ─────────────────────────────────────────────────────────────


@router.get("/api/projects/{project_id}/mep/ifc/storeys")
def ifc_storeys(
    project_id: str,
    user: dict = Depends(mep_api._read_user),
) -> dict[str, Any]:
    from mep_engine.geometry.building import BuildingLevels, Floor
    from mep_engine.units import Length
    from mep_ifc import load_obstacles

    rec = mep_api._load_or_init(project_id)
    mechx = rec["mechx"]
    proj = mechx.get("project") or {}
    floors_raw = proj.get("floors") or [{"name": "Lantai 1", "height_m": 3.5}]
    ground_idx = int(proj.get("ground_index") or 0)
    building = BuildingLevels(
        [Floor(str(f.get("name") or f"L{i+1}"), Length(float(f.get("height_m") or 3.5))) for i, f in enumerate(floors_raw)],
        ground_index=ground_idx,
    )
    ifc_dir = _ifc_dir(project_id)
    obstacles = load_obstacles(ifc_dir / "obstacles.json")
    obs_by_floor: dict[int, int] = {}
    for o in obstacles:
        obs_by_floor[o.floor_index] = obs_by_floor.get(o.floor_index, 0) + 1

    storeys = []
    for i, fl in enumerate(building.floors):
        glb_path = ifc_dir / f"storey_{i}.glb"
        storeys.append(
            {
                "index": i,
                "name": fl.name,
                "elevation_m": round(building.elevation_of(i).meters, 4),
                "height_m": round(fl.height.meters, 4),
                "glb_url": f"/api/projects/{project_id}/mep/ifc/storeys/{i}.glb",
                "has_glb": glb_path.exists(),
                "obstacle_count": obs_by_floor.get(i, 0),
            }
        )
    return {"project_id": project_id, "storeys": storeys}


@router.get("/api/projects/{project_id}/mep/ifc/storeys/{storey_idx}.glb")
def ifc_storey_glb(
    project_id: str,
    storey_idx: int,
    user: dict = Depends(mep_api._read_user),
) -> Response:
    if storey_idx < 0:
        raise HTTPException(404, "storey not found")
    glb_path = _ifc_dir(project_id) / f"storey_{storey_idx}.glb"
    if not glb_path.exists():
        raise HTTPException(404, f"storey {storey_idx} GLB mesh not cached")
    return Response(
        glb_path.read_bytes(),
        media_type="model/gltf-binary",
        headers={"Content-Disposition": f'inline; filename="storey_{storey_idx}.glb"'},
    )


# ── 3D Spatial Clash & Clearance Check ──────────────────────────────────────


class ClashBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clearance_mm: float = Field(0.0, ge=0.0, le=2000.0)
    include_structure: bool = True
    floor_index: int | None = None


@router.post("/api/projects/{project_id}/mep/clashes")
def mep_clashes(
    project_id: str,
    body: ClashBody | None = None,
    user: dict = Depends(mep_api._read_user),
) -> dict[str, Any]:
    from mep_engine.geometry.clash import detect_clashes
    from mep_ifc import load_obstacles

    body = body or ClashBody()
    rec = mep_api._load_or_init(project_id)
    doc = mep_api._document(project_id, rec)
    try:
        solve_res = mep_api._solve_doc(doc, sync_duties=False)
    except Exception:
        solve_res = None

    obstacles = load_obstacles(_ifc_dir(project_id) / "obstacles.json") if body.include_structure else []
    report = detect_clashes(
        doc,
        solve_res,
        obstacles,
        clearance_mm=body.clearance_mm,
        include_structure=body.include_structure,
        floor_index=body.floor_index,
    )
    payload = report.to_dict()
    return {
        "project_id": project_id,
        "rev": rec["rev"],
        **payload,
    }
