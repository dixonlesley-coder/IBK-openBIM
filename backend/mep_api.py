"""Engineered MEP (iSystem port) routes: ``/api/mep/suites`` and ``/api/projects/{project_id}/mep/...``.

The engineered topology lives in ``PROJECTS_DIR/<id>/mep_model.json`` (never in ``annotations.json``), saved crash-safe
(``atomic_write`` + ``store.keep_previous_save`` .bak, under ``project_write_lock``) with an optimistic ``rev`` counter:
a write that names ``expected_rev`` gets a 409 when somebody else saved first.

Units: the engine is strict SI. OpenTakeoff stores a sheet scale as ``units_per_px`` (feet per rendered pixel); the bridge
``meters_per_px = units_per_px * M_PER_FT`` is applied here, at the boundary, for every sheet that has no explicit
calibration in the MEP model. Pixels are rendered pixels (2 per page point), the same frame ``trade_suites_api`` measures in.
"""
from __future__ import annotations

import dataclasses
import enum
import inspect
import json
import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

import store
from collab.workspace import atomic_write
from deps import current_user, is_read_only
from export_units import M_PER_FT
from project_access import can_access
from project_lock import project_write_lock
from suites.registry import mep_catalog

router = APIRouter(tags=["mep"])

MODEL_FILE = "mep_model.json"
MODEL_SCHEMA = "isystem.mep_model.v1"
PX_PER_PT = 2.0                      # rendered pixels per PDF point: the takeoff canvas frame
SEED_PREFIX = "tk_"                  # ids of nodes/edges/rooms seeded from takeoff shapes (re-seed replaces only these)

SECTIONS = ("building", "settings", "network", "rooms", "grids", "electrical", "document_control", "acknowledged_issues")
TRADE_SERVICE = {                    # condition trade -> (default edge service, default point component, default room type)
    "hvac": ("duct", "supplyDiffuser", "office"), "mechanical": ("duct", "supplyDiffuser", "office"),
    "plumbing": ("coldWater", None, "toilet"), "fire sprinkler": ("fireSprinkler", "sprinklerHead", "office"),
    "fire protection": ("fireSprinkler", "sprinklerHead", "office"), "fire": ("fireSprinkler", "sprinklerHead", "office"),
}
LABEL_HINTS = (                      # finish_tag / name words -> engine enums
    (("hydrant",), {"service": "fireHydrant", "component": "hydrantBox"}),
    (("sprinkler",), {"service": "fireSprinkler", "component": "sprinklerHead"}),
    (("return",), {"service": "returnAir", "component": "returnGrille"}),
    (("exhaust",), {"service": "exhaust", "component": "exhaustGrille"}),
    (("supply", "diffuser"), {"service": "duct", "component": "supplyDiffuser"}),
    (("fcu", "fan coil"), {"component": "fcu"}), (("ahu",), {"component": "ahu"}),
    (("hot water", "hw"), {"service": "hotWater"}),
    (("drain", "waste", "sewer"), {"service": "drainage"}), (("vent",), {"service": "vent"}),
    (("storm", "rain"), {"service": "rainwater"}),
    (("water closet", "wc", "toilet"), {"fixture": "waterClosetFlushTank"}), (("urinal",), {"fixture": "urinalFlushTank"}),
    (("lavatory", "basin", "sink"), {"fixture": "lavatory"}), (("shower",), {"fixture": "shower"}),
    (("floor drain",), {"component": "floorDrain"}),
)
ROOM_HINTS = (("toilet", "toilet"), ("wc", "toilet"), ("corridor", "corridor"), ("lobby", "lobby"), ("meeting", "meetingRoom"),
              ("bed", "bedroom"), ("living", "livingRoom"), ("class", "classroom"), ("retail", "retail"),
              ("restaurant", "restaurant"), ("server", "serverRoom"), ("kitchen", "commercialKitchen"), ("lab", "laboratory"),
              ("ward", "hospitalWard"), ("office", "office"))


# ── auth ────────────────────────────────────────────────────────────────────

def _read_user(project_id: str, user: dict = Depends(current_user)) -> dict:
    if not store.is_safe_id(project_id) or not can_access(project_id, user, "read"):
        raise HTTPException(403, "project access required")
    return user


def _edit_user(project_id: str, user: dict = Depends(current_user)) -> dict:
    if not store.is_safe_id(project_id) or not can_access(project_id, user, "read"):
        raise HTTPException(403, "project access required")
    if is_read_only(user) or not can_access(project_id, user, "edit"):
        raise HTTPException(403, "project editing permission required")
    return user


# ── generic helpers ─────────────────────────────────────────────────────────

def _jsonable(obj: Any, _depth: int = 0) -> Any:
    """Serialize engine results (dataclasses, enums, unit quantities, slots classes) to plain JSON."""
    if _depth > 40:
        return None
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, enum.Enum):
        return obj.name if not isinstance(obj.value, (int, float, str)) or isinstance(obj.value, int) else obj.value
    if isinstance(obj, Mapping):
        return {(k.name if isinstance(k, enum.Enum) else str(k)): _jsonable(v, _depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_jsonable(v, _depth + 1) for v in obj]
    for meth in ("to_dict", "to_json"):
        fn = getattr(obj, meth, None)
        if callable(fn):
            try:
                return _jsonable(fn(), _depth + 1)
            except TypeError:
                pass
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _jsonable(getattr(obj, f.name, None), _depth + 1) for f in dataclasses.fields(obj)}
    for attr in ("meters", "value", "si_value"):                       # unit quantities
        if hasattr(obj, attr) and not callable(getattr(obj, attr)):
            return _jsonable(getattr(obj, attr), _depth + 1)
    slots = [s for c in type(obj).__mro__ for s in getattr(c, "__slots__", ()) if not s.startswith("_")]
    if slots:
        return {s: _jsonable(getattr(obj, s, None), _depth + 1) for s in slots}
    if hasattr(obj, "__dict__"):
        return {k: _jsonable(v, _depth + 1) for k, v in vars(obj).items() if not k.startswith("_")}
    return str(obj)


def _call_flex(fn, *args, **kwargs):
    """Call fn with the keyword arguments its signature accepts (the engine exposes snake_case and camelCase variants)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    return fn(*args, **{k: v for k, v in kwargs.items() if k in params})


def _engine(module: str, *names: str):
    """Late import of an engine entry point; a missing piece answers 503 instead of breaking the router."""
    import importlib
    try:
        mod = importlib.import_module(module)
    except ImportError as error:
        raise HTTPException(503, f"MEP engine module {module} is not available: {error}") from error
    for name in names:
        fn = getattr(mod, name, None)
        if fn is not None:
            return fn
    raise HTTPException(503, f"MEP engine entry point {module}.{'/'.join(names)} is not available")


def _optional_engine(module: str, *names: str):
    import importlib
    try:
        mod = importlib.import_module(module)
    except ImportError:
        return None
    for name in names:
        fn = getattr(mod, name, None)
        if fn is not None:
            return fn
    return None


# ── annotations (read-only) and the sheet scale bridge ──────────────────────

def _annotations(project_id: str) -> dict:
    import mep_estimating_bridge as bridge
    return bridge.read_project_annotations(project_id)


def _sheet_px(project_id: str, sheet_id: str) -> tuple[float, float] | None:
    """Rendered-pixel size of a takeoff sheet (page points x 2), or None when its source page is unavailable."""
    try:
        import sheet_image
        w, h, _rot = sheet_image.sheet_page_pt(store.PROJECTS_DIR / project_id / "source", sheet_id)
        return float(w) * PX_PER_PT, float(h) * PX_PER_PT
    except Exception:  # noqa: BLE001 - missing/unsupported source: the caller degrades gracefully
        return None


def takeoff_calibrations(ann: Mapping[str, Any]) -> dict[str, float]:
    """``{sheet_id: meters_per_pixel}`` from annotations: ``units_per_px`` (ft/px) x 0.3048."""
    out: dict[str, float] = {}
    for sheet in ann.get("sheets") or []:
        if not isinstance(sheet, Mapping) or not sheet.get("sheet_id"):
            continue
        try:
            upp = float(sheet.get("units_per_px") or 0)
        except (TypeError, ValueError):
            continue
        if upp > 0 and math.isfinite(upp):
            out[str(sheet["sheet_id"])] = upp * M_PER_FT
    return out


_MEP_NON_PLAN_RE = re.compile(
    r"\b(?:SECTIONS?|POTONGAN|ELEVATIONS?|TAMPAK|DETAILS?|SCHEDULES?|DAFTAR|LEGENDS?|COVERS?|NOTES|INDEX)\b",
    re.I,
)
_MEP_FLOOR_PLAN_RE = re.compile(
    r"\b(?:FLOOR\s+PLAN|DENAH\s+(?:LANTAI|LT|PONDASI|BALOK|KOLOM|ATAP|ROOF))\b",
    re.I,
)


def _sheet_classification_sets(project_id: str) -> tuple[set[str], dict[str, str]]:
    """Return ``(excluded_sids, title_by_sid)`` for detail/non-plan, superseded, or removed sheets."""
    excluded: set[str] = set()
    titles: dict[str, str] = {}
    rec = store.get_project(project_id) or {}
    sf_list = [sf for sf in (rec.get("source_files") or []) if isinstance(sf, Mapping) and sf.get("name")]
    superseded_names = {Path(str(sf["name"])).name for sf in sf_list if sf.get("superseded_by")}
    attachment_names = {Path(str(sf["name"])).name for sf in sf_list if sf.get("kind") == "attachment"}
    active_sf_names = {
        Path(str(sf["name"])).name
        for sf in sf_list
        if not sf.get("superseded_by") and sf.get("kind") != "attachment"
    }
    src_dir = store.PROJECTS_DIR / project_id / "source"
    has_src_files_on_disk = src_dir.is_dir() and (any(src_dir.glob("*.pdf")) or any(src_dir.glob("*.cad")))

    def _check_blob(sid: str, blob: str, *, explicitly_non_plan: bool = False) -> None:
        fname = Path(sid.rsplit("#", 1)[0]).name
        if fname in superseded_names or fname in attachment_names:
            excluded.add(sid)
            return
        if sf_list and fname not in active_sf_names:
            excluded.add(sid)
            return
        if has_src_files_on_disk and not (src_dir / fname).is_file():
            excluded.add(sid)
            return
        if explicitly_non_plan:
            excluded.add(sid)
            return
        if _MEP_NON_PLAN_RE.search(blob) and not _MEP_FLOOR_PLAN_RE.search(blob):
            excluded.add(sid)

    try:
        import plan_index
        summ = plan_index.summary(project_id, sheets=True) or {}
        for sh in summ.get("sheets") or []:
            if not isinstance(sh, Mapping):
                continue
            sid = str(sh.get("sheet_id") or sh.get("key") or "").strip()
            if not sid:
                continue
            ttl = str(sh.get("title") or "").strip()
            sno = str(sh.get("sheet_no") or "").strip()
            if ttl:
                titles[sid] = ttl
            kind = str(sh.get("kind") or sh.get("sheet_kind") or "").strip().lower()
            is_non = bool(sh.get("superseded_by")) or kind in ("detail", "schedule", "elevation", "section", "cover")
            _check_blob(sid, f"{sno} {ttl} {sid}", explicitly_non_plan=is_non)
    except Exception:  # noqa: BLE001
        pass

    if src_dir.is_dir():
        import cad_scene
        for cad_f in sorted(src_dir.glob("*.cad")):
            try:
                manifest = cad_scene.read_cad_manifest(src_dir, cad_f.name)
            except Exception:  # noqa: BLE001
                continue
            for row in manifest.get("sheets") or []:
                sid = str(row.get("sheet_id") or "").strip()
                if not sid:
                    continue
                ttl = str(row.get("sheet_title") or "").strip()
                lay = str(row.get("layout") or "").strip()
                sno = str(row.get("sheet_no") or "").strip()
                if ttl:
                    titles.setdefault(sid, ttl)
                _check_blob(sid, f"{sno} {ttl} {lay} {sid}")
    return excluded, titles


def _drawn_mep_sheet_ids(mechx: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    net = mechx.get("network") if isinstance(mechx.get("network"), Mapping) else {}
    for n in net.get("nodes") or []:
        if isinstance(n, Mapping) and (n.get("sheetId") or n.get("sheet_id")):
            out.add(str(n.get("sheetId") or n.get("sheet_id")))
    for r in mechx.get("rooms") or []:
        if isinstance(r, Mapping) and (r.get("sheetId") or r.get("sheet_id")):
            out.add(str(r.get("sheetId") or r.get("sheet_id")))
    for g in mechx.get("gridLines") or []:
        if isinstance(g, Mapping) and (g.get("sheetId") or g.get("sheet_id")):
            out.add(str(g.get("sheetId") or g.get("sheet_id")))
    for rl in mechx.get("referenceLines") or []:
        if isinstance(rl, Mapping) and (rl.get("sheetId") or rl.get("sheet_id")):
            out.add(str(rl.get("sheetId") or rl.get("sheet_id")))
    elec = mechx.get("electrical") if isinstance(mechx.get("electrical"), Mapping) else {}
    for p in elec.get("panels") or []:
        if isinstance(p, Mapping) and (p.get("sheetId") or p.get("sheet_id")):
            out.add(str(p.get("sheetId") or p.get("sheet_id")))
    return out


def effective_mechx(project_id: str, mechx: Mapping[str, Any], ann: Mapping[str, Any]) -> dict[str, Any]:
    """The model as the engine sees it: a copy where every takeoff sheet exists and, absent an explicit calibration in the
    MEP model, carries the takeoff scale converted to SI."""
    doc = json.loads(json.dumps(mechx))
    project = doc.setdefault("project", {})
    calibrations = project.setdefault("calibrations", {})
    excluded_sids, titles_by_sid = _sheet_classification_sets(project_id)
    drawn_sids = _drawn_mep_sheet_ids(doc)

    # Filter stale non-plan / superseded sheets that carry no drawn MEP work
    kept_sheets: list[dict[str, Any]] = []
    for s in doc.get("sheets") or []:
        if not isinstance(s, dict):
            continue
        sid_s = str(s.get("id") or "")
        if not sid_s:
            continue
        if sid_s in excluded_sids and sid_s not in drawn_sids:
            continue
        lbl = str(s.get("name") or "")
        if sid_s not in drawn_sids and _MEP_NON_PLAN_RE.search(lbl) and not _MEP_FLOOR_PLAN_RE.search(lbl):
            continue
        kept_sheets.append(s)
    doc["sheets"] = kept_sheets
    if isinstance(doc.get("sheetFloors"), dict):
        kept_ids = {str(s["id"]) for s in kept_sheets}
        doc["sheetFloors"] = {k: v for k, v in doc["sheetFloors"].items() if k in kept_ids or k in drawn_sids}

    sheets = doc["sheets"]
    known = {s.get("id") for s in sheets if isinstance(s, dict)}
    for sheet in ann.get("sheets") or []:
        sid = sheet.get("sheet_id") if isinstance(sheet, Mapping) else None
        if not sid or sid in known:
            continue
        if sid in excluded_sids and sid not in drawn_sids:
            continue
        lbl = str(sheet.get("label") or sheet.get("page_label") or titles_by_sid.get(sid) or sid)
        if sid not in drawn_sids and _MEP_NON_PLAN_RE.search(lbl) and not _MEP_FLOOR_PLAN_RE.search(lbl):
            continue
        w, h = _sheet_px(project_id, sid) or (2384.0, 1684.0)
        sheets.append({"id": sid, "name": lbl, "pdfPath": None,
                       "pageIndex": 0, "w": w, "h": h})
        known.add(sid)
    for sid, mpp in takeoff_calibrations(ann).items():
        if sid in known or sid in drawn_sids:
            calibrations.setdefault(sid, mpp)
    return doc


def calibration_report(mechx: Mapping[str, Any], ann: Mapping[str, Any]) -> list[dict[str, Any]]:
    explicit = (mechx.get("project") or {}).get("calibrations") or {}
    bridged = takeoff_calibrations(ann)
    rows = []
    for sid in list(dict.fromkeys([*explicit.keys(), *bridged.keys()])):
        if sid in explicit:
            rows.append({"sheet_id": sid, "meters_per_pixel": float(explicit[sid]), "source": "mep_model"})
        else:
            rows.append({"sheet_id": sid, "meters_per_pixel": bridged[sid], "source": "takeoff_units_per_px",
                         "units_per_px_ft": bridged[sid] / M_PER_FT})
    return rows


# ── mep_model.json persistence ──────────────────────────────────────────────

def _model_path(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / MODEL_FILE


def _default_mechx(project_id: str, ann: Mapping[str, Any]) -> dict[str, Any]:
    rec = store.get_project(project_id) or {}
    excluded_sids, titles_by_sid = _sheet_classification_sets(project_id)
    sheets = []
    for sheet in ann.get("sheets") or []:
        sid = sheet.get("sheet_id") if isinstance(sheet, Mapping) else None
        if not sid or sid in excluded_sids:
            continue
        lbl = str(sheet.get("label") or sheet.get("page_label") or titles_by_sid.get(sid) or sid)
        if _MEP_NON_PLAN_RE.search(lbl) and not _MEP_FLOOR_PLAN_RE.search(lbl):
            continue
        w, h = _sheet_px(project_id, sid) or (2384.0, 1684.0)
        sheets.append({"id": sid, "name": lbl, "pdfPath": None,
                       "pageIndex": 0, "w": w, "h": h})
    return {
        "version": 2,
        "project": {"name": str(rec.get("name") or project_id), "floors": [{"name": "Lantai 1", "height_m": 3.5}],
                    "calibrations": {}},
        "sheets": sheets, "viewports": {}, "sheetFloors": {s["id"]: 0 for s in sheets},
        "settings": {}, "measurements": [], "tanks": [], "rooms": [], "referenceLines": [],
        "network": {"nodes": [], "edges": []},
    }


def _read_model(project_id: str) -> dict[str, Any] | None:
    p = _model_path(project_id)
    if not p.exists():
        return None
    try:
        rec = store.read_record(p, project_id, label="MEP model (mep_model.json)")
    except store.ProjectUnreadable as error:
        raise HTTPException(503, "the MEP model could not be read and there is no earlier save to restore; nothing was "
                                 "changed: put back a copy of mep_model.json") from error
    except (ValueError, OSError) as error:
        raise HTTPException(503, "the MEP model could not be read; restore mep_model.json before further work") from error
    if not isinstance(rec, dict) or not isinstance(rec.get("mechx"), dict):
        raise HTTPException(503, "mep_model.json is invalid; restore it before further work")
    rec["rev"] = int(rec.get("rev") or 0)
    return rec


def _write_model(project_id: str, mechx: dict[str, Any], rev: int) -> dict[str, Any]:
    """Caller holds ``project_write_lock``. Writes crash-safe (previous save kept as .bak) and returns the record."""
    rec = {"schema": MODEL_SCHEMA, "project_id": project_id, "rev": rev, "mechx": mechx}
    p = _model_path(project_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(p, json.dumps(rec, ensure_ascii=False).encode("utf-8"), before_replace=store.keep_previous_save)
    return rec


def _load_or_init(project_id: str) -> dict[str, Any]:
    """The saved model, creating (and saving) an empty valid one synced with the project's sheets when absent."""
    with project_write_lock(project_id):
        rec = _read_model(project_id)
        if rec is not None:
            return rec
        if store.get_project(project_id) is None:
            raise HTTPException(404, "project not found")
        return _write_model(project_id, _default_mechx(project_id, _annotations(project_id)), 1)


def _check_rev(rec: Mapping[str, Any], expected_rev: int | None) -> None:
    if expected_rev is not None and int(expected_rev) != int(rec["rev"]):
        raise HTTPException(409, {"error": "mep_model_conflict", "rev": rec["rev"],
                                  "message": "the MEP model changed since you loaded it; reload and reapply your edit"})


def _validate_mechx(mechx: Mapping[str, Any]):
    from mep_engine.document import ProjectDocument
    try:
        return ProjectDocument.from_json(mechx)
    except HTTPException:
        raise
    except Exception as error:  # noqa: BLE001 - any decode failure is the caller's invalid document
        raise HTTPException(422, f"invalid MEP model: {error}") from error


def _document(project_id: str, rec: Mapping[str, Any]):
    return _validate_mechx(effective_mechx(project_id, rec["mechx"], _annotations(project_id)))


def _summary(mechx: Mapping[str, Any]) -> dict[str, Any]:
    net = mechx.get("network") or {}
    edges = net.get("edges") or []
    services: dict[str, int] = {}
    for e in edges:
        services[str(e.get("service"))] = services.get(str(e.get("service")), 0) + 1
    return {"project_name": (mechx.get("project") or {}).get("name"),
            "floors": len((mechx.get("project") or {}).get("floors") or []),
            "sheets": len(mechx.get("sheets") or []), "nodes": len(net.get("nodes") or []), "edges": len(edges),
            "edges_by_service": services, "rooms": len(mechx.get("rooms") or []),
            "panels": len(((mechx.get("electrical") or {}).get("panels")) or [])}


def _model_response(project_id: str, rec: Mapping[str, Any]) -> dict[str, Any]:
    ann = _annotations(project_id)
    return {"project_id": project_id, "rev": rec["rev"], "schema": MODEL_SCHEMA, "model": rec["mechx"],
            "summary": _summary(rec["mechx"]), "calibrations": calibration_report(rec["mechx"], ann),
            "suites": mep_catalog()}


# ── suites ──────────────────────────────────────────────────────────────────

@router.get("/api/mep/suites")
def mep_suites(user: dict = Depends(current_user)) -> dict:
    return {"suites": mep_catalog()}


# ── model read / write ──────────────────────────────────────────────────────

class MepPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_rev: int | None = None
    project_name: str | None = None
    building: dict[str, Any] | None = None
    settings: dict[str, Any] | None = None
    network: dict[str, Any] | None = None
    rooms: list[dict[str, Any]] | None = None
    grids: list[dict[str, Any]] | None = None
    electrical: dict[str, Any] | None = None
    document_control: dict[str, Any] | None = None
    acknowledged_issues: list[dict[str, Any]] | None = None


def _apply_sections(mechx: dict[str, Any], body: MepPut) -> dict[str, Any]:
    out = json.loads(json.dumps(mechx))
    project = out.setdefault("project", {})
    if body.project_name is not None:
        project["name"] = body.project_name
    if body.building is not None:
        b = dict(body.building)
        if "sheet_floors" in b:
            out["sheetFloors"] = b.pop("sheet_floors")
        if "sheetFloors" in b:
            out["sheetFloors"] = b.pop("sheetFloors")
        if "floors" in b:
            project["floors"] = b.pop("floors")
        if "calibrations" in b:
            project["calibrations"] = b.pop("calibrations")
        for key, alias in (("ground_index", "ground_index"), ("ceiling_drop_m", "ceilingDropM"),
                           ("fixture_height_m", "fixtureHeightM")):
            if key in b:
                project[alias] = b.pop(key)
        project.update(b)
    if body.settings is not None:
        out["settings"] = {**(out.get("settings") or {}), **body.settings}
    if body.document_control is not None:
        out["settings"] = {**(out.get("settings") or {}), **body.document_control}
    if body.acknowledged_issues is not None:
        out["settings"] = {**(out.get("settings") or {}), "acknowledgedIssues": body.acknowledged_issues}
    if body.network is not None:
        out["network"] = {**(out.get("network") or {}), **body.network}
    if body.rooms is not None:
        out["rooms"] = body.rooms
    if body.grids is not None:
        out["gridLines"] = body.grids
    if body.electrical is not None:
        out["electrical"] = body.electrical
    return out


@router.get("/api/projects/{project_id}/mep")
def get_mep(project_id: str, user: dict = Depends(_read_user)) -> dict:
    return _model_response(project_id, _load_or_init(project_id))


@router.put("/api/projects/{project_id}/mep")
def put_mep(project_id: str, body: MepPut, user: dict = Depends(_edit_user)) -> dict:
    with project_write_lock(project_id):
        rec = _load_or_init(project_id)
        _check_rev(rec, body.expected_rev)
        mechx = _apply_sections(rec["mechx"], body)
        _validate_mechx(effective_mechx(project_id, mechx, _annotations(project_id)))
        rec = _write_model(project_id, mechx, rec["rev"] + 1)
    return _model_response(project_id, rec)


# ── .mechx import / export ──────────────────────────────────────────────────

async def _mechx_payload(request: Request) -> tuple[dict[str, Any], dict[str, Any]]:
    """(.mechx dict, options) from an uploaded file (multipart) or a JSON body (raw .mechx or {mechx, ...options})."""
    ctype = (request.headers.get("content-type") or "").lower()
    if ctype.startswith("multipart/"):
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(422, "upload a .mechx file in the 'file' form field")
        raw = await upload.read()
        opts = {k: v for k, v in form.items() if k != "file"}
        try:
            return json.loads(raw.decode("utf-8")), opts
        except (UnicodeDecodeError, ValueError) as error:
            raise HTTPException(422, f"not a .mechx JSON file: {error}") from error
    try:
        body = await request.json()
    except ValueError as error:
        raise HTTPException(422, "body must be .mechx JSON") from error
    if not isinstance(body, dict):
        raise HTTPException(422, "body must be a JSON object")
    if isinstance(body.get("mechx"), (dict, str)):
        inner = body["mechx"]
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except ValueError as error:
                raise HTTPException(422, f"mechx is not valid JSON: {error}") from error
        return inner, {k: v for k, v in body.items() if k != "mechx"}
    return body, {}


def _truthy(v: Any, default: bool = True) -> bool:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(v)


@router.post("/api/projects/{project_id}/mep/import-mechx")
async def import_mechx(project_id: str, request: Request, user: dict = Depends(_edit_user)) -> dict:
    from mep_engine.document import ProjectDocument, ProjectDocumentException
    mechx, opts = await _mechx_payload(request)
    try:
        doc = ProjectDocument.from_json(mechx)
    except ProjectDocumentException as error:
        raise HTTPException(422, f"invalid .mechx document: {error}") from error
    except Exception as error:  # noqa: BLE001
        raise HTTPException(422, f"invalid .mechx document: {error}") from error
    expected = opts.get("expected_rev")
    expected = int(expected) if expected not in (None, "") else None
    with project_write_lock(project_id):
        if store.get_project(project_id) is None:
            raise HTTPException(404, "project not found")
        prev = _read_model(project_id)
        if prev is not None:
            _check_rev(prev, expected)
        rec = _write_model(project_id, mechx, (prev["rev"] if prev else 0) + 1)
    out = {"project_id": project_id, "rev": rec["rev"], "imported": _summary(mechx),
           "decoded": {"project_name": doc.project_name, "floors": len(doc.floors), "nodes": len(doc.network.nodes),
                       "edges": len(doc.network.edges), "rooms": len(doc.rooms), "sheets": len(doc.sheets)}}
    if _truthy(opts.get("solve"), True):
        try:
            out["solve"] = _public(_run_solve(project_id, rec, sections=("water", "fire", "hvac", "electrical", "design_issues")))
        except HTTPException as error:
            out["solve_error"] = error.detail
        except Exception as error:  # noqa: BLE001 - the import itself succeeded
            out["solve_error"] = f"{type(error).__name__}: {error}"
    return out


@router.get("/api/projects/{project_id}/mep/export-mechx")
def export_mechx(project_id: str, user: dict = Depends(_read_user)) -> Response:
    rec = _load_or_init(project_id)
    doc = _validate_mechx(rec["mechx"])
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", doc.project_name or project_id).strip("_") or project_id
    return Response(doc.encode(), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}.mechx"', "X-Mep-Rev": str(rec["rev"])})


# ── solve ───────────────────────────────────────────────────────────────────

class SolveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sync_duties: bool = False
    persist_duties: bool = False
    riser_system: str = "all"
    heatmap_floor: int | None = None
    heatmap_resolution_m: float = Field(2.0, gt=0, le=100)
    heatmap_max_cells: int = Field(4000, ge=1, le=100000)
    include: list[str] | None = None


def _solve_doc(doc, sync_duties: bool = False):
    solve_project = _engine("mep_engine.orchestrator", "solve_project", "solveProject")
    result = solve_project(doc)
    if sync_duties:
        sync = _optional_engine("mep_engine.electrical", "sync_mep_duties", "syncMepDuties")
        if sync is not None:
            try:
                synced = _call_flex(sync, doc, result)
            except TypeError:
                synced = None
            if synced is not None:
                _adopt_electrical(doc, synced)
    return result


def _adopt_electrical(doc, synced: Any) -> None:
    """Accept whichever shape the duty sync returns: a document, a project's electrical, or a result with .electrical."""
    cand = getattr(synced, "electrical", synced)
    if hasattr(synced, "to_json") and hasattr(synced, "network"):
        cand = synced.electrical
    if cand is not None and cand is not doc.electrical and not isinstance(cand, (bool, int, float, str)):
        try:
            object.__setattr__(doc, "electrical", cand)
        except Exception:  # noqa: BLE001
            pass


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    for n in names:
        if isinstance(obj, Mapping):
            if obj.get(n) is not None:
                return obj[n]
        elif getattr(obj, n, None) is not None:
            return getattr(obj, n)
    return default


def _node_pressures(doc, result: Any) -> dict[str, float]:
    """``{node_id: pressure_kpa}`` from whatever the solve exposes (per-node map), else the delivery-node residuals."""
    raw = _get(result, "node_pressures_kpa", "node_pressure_kpa", "pressures_kpa", "node_residual_kpa")
    out: dict[str, float] = {}
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            v = _jsonable(v)
            if isinstance(v, (int, float)) and math.isfinite(v):
                out[str(k)] = float(v)
    if out:
        return out
    water = _jsonable(_get(result, "water_solve", "water"))
    if isinstance(water, Mapping):
        delivered = water.get("delivered_kpa")
        if isinstance(delivered, Mapping):
            for k, v in delivered.items():
                if isinstance(v, (int, float)) and math.isfinite(v):
                    out[str(k)] = float(v)
        elif isinstance(delivered, (int, float)) and water.get("critical_node_id"):
            out[str(water["critical_node_id"])] = float(delivered)
    return out


def pressure_heatmap(doc, result: Any, *, floor: int | None, resolution_m: float, max_cells: int) -> dict[str, Any]:
    """IDW-sampled pressure grid per sheet (plan pixels), from the solved node pressures."""
    from mep_engine.pressure_field import FieldBounds, FieldNode, sample_field
    pressures = _node_pressures(doc, result)
    by_sheet: dict[str, list[Any]] = {}
    for n in doc.network.nodes:
        if n.id in pressures and (floor is None or n.floor_index == floor):
            by_sheet.setdefault(n.sheet_id, []).append(n)
    grids = []
    for sid, nodes in by_sheet.items():
        mpp = float(getattr(doc.calibrations.get(sid), "meters_per_pixel", 0) or 0)
        field_nodes = [FieldNode(float(n.x), float(n.y), pressures[n.id]) for n in nodes]
        xs, ys = [n.x for n in nodes], [n.y for n in nodes]
        pad = 50.0
        bounds = FieldBounds(min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
        cell_px = max(resolution_m / mpp, 1.0) if mpp > 0 else max(bounds.width, bounds.height) / 32.0
        while math.ceil(bounds.width / cell_px) * math.ceil(bounds.height / cell_px) > max_cells:
            cell_px *= 1.5
        field = sample_field(field_nodes, bounds, cell_px)
        grids.append({"sheet_id": sid, "unit": "kPa", "cols": field.cols, "rows": field.rows, "cell_px": cell_px,
                      "origin_px": [field.origin_x, field.origin_y], "min": field.min, "max": field.max,
                      "values": [round(v, 3) for v in field.values],
                      "samples": [{"node_id": n.id, "x": n.x, "y": n.y, "kpa": round(pressures[n.id], 3)} for n in nodes]})
    return {"grids": grids, "node_count": len(pressures)}


def _run_solve(project_id: str, rec: Mapping[str, Any], *, sync_duties: bool = False, riser_system: str = "all",
               heatmap_floor: int | None = None, heatmap_resolution_m: float = 2.0, heatmap_max_cells: int = 4000,
               sections: tuple[str, ...] | None = None) -> dict[str, Any]:
    from mep_estimating_bridge import extract_bom_rows
    doc = _document(project_id, rec)
    result = _solve_doc(doc, sync_duties=sync_duties)
    jr = _jsonable(result)
    jr = jr if isinstance(jr, dict) else {"result": jr}
    want = lambda s: sections is None or s in sections  # noqa: E731
    out: dict[str, Any] = {"project_id": project_id, "rev": rec["rev"], "result": jr}
    for key, names in (("water", ("water_solve", "water")), ("fire", ("fire",)), ("hvac", ("hvac_and_hw", "hvac")),
                       ("electrical", ("electrical",)), ("sizing", ("edge_sizing", "sizing")),
                       ("design_issues", ("design_issues", "issues"))):
        if want(key):
            out[key] = next((jr[n] for n in names if n in jr), None)
    if want("bom"):
        try:
            out["bom_rows"] = extract_bom_rows(result)
        except Exception as error:  # noqa: BLE001 - a BOM problem must not hide the solve
            out["bom_rows"], out["bom_error"] = [], f"{type(error).__name__}: {error}"
    if want("heatmap"):
        try:
            out["pressure_heatmap"] = pressure_heatmap(doc, result, floor=heatmap_floor, resolution_m=heatmap_resolution_m,
                                                       max_cells=heatmap_max_cells)
        except Exception as error:  # noqa: BLE001
            out["pressure_heatmap"] = {"grids": [], "error": f"{type(error).__name__}: {error}"}
    layouts = {"riser_layout": ("build_riser_layout", {"system": riser_system}),
               "electrical_sld_layout": ("build_electrical_sld_layout", {})}
    for key, (fname, kw) in layouts.items():
        if not want("layouts"):
            continue
        fn = _optional_engine("mep_engine.report", fname)
        if fn is None:
            out[key] = None
            continue
        try:
            out[key] = _jsonable(_call_flex(fn, doc, result, **kw))
        except Exception as error:  # noqa: BLE001
            out[key] = {"error": f"{type(error).__name__}: {error}"}
    out["_doc"], out["_result"] = doc, result              # stripped by callers before serialization
    return out


def _public(solved: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in solved.items() if not k.startswith("_")}


@router.post("/api/projects/{project_id}/mep/solve")
def solve(project_id: str, body: SolveBody | None = None, user: dict = Depends(_read_user)) -> dict:
    body = body or SolveBody()
    rec = _load_or_init(project_id)
    solved = _run_solve(project_id, rec, sync_duties=body.sync_duties, riser_system=body.riser_system,
                        heatmap_floor=body.heatmap_floor, heatmap_resolution_m=body.heatmap_resolution_m,
                        heatmap_max_cells=body.heatmap_max_cells, sections=tuple(body.include) if body.include else None)
    if body.persist_duties:
        if not can_access(project_id, user, "edit") or is_read_only(user):
            raise HTTPException(403, "project editing permission required to persist duties")
        _persist_electrical(project_id, rec["rev"], solved["_doc"])
        solved["rev"] = _read_model(project_id)["rev"]
    return _public(solved)


# ── duty sync ───────────────────────────────────────────────────────────────

class SyncBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_rev: int | None = None


def _persist_electrical(project_id: str, rev: int, doc) -> dict[str, Any]:
    with project_write_lock(project_id):
        cur = _read_model(project_id)
        if cur is None or cur["rev"] != rev:
            raise HTTPException(409, {"error": "mep_model_conflict", "rev": cur["rev"] if cur else None,
                                      "message": "the MEP model changed during the solve; run it again"})
        mechx = json.loads(json.dumps(cur["mechx"]))
        elec = doc.to_json().get("electrical")
        if elec is not None:
            mechx["electrical"] = elec
        return _write_model(project_id, mechx, cur["rev"] + 1)


@router.post("/api/projects/{project_id}/mep/sync-duties")
def sync_duties(project_id: str, body: SyncBody | None = None, user: dict = Depends(_edit_user)) -> dict:
    body = body or SyncBody()
    rec = _load_or_init(project_id)
    _check_rev(rec, body.expected_rev)
    sync = _engine("mep_engine.electrical", "sync_mep_duties", "syncMepDuties")
    doc = _document(project_id, rec)
    result = _solve_doc(doc, sync_duties=False)
    before = json.dumps(_jsonable((doc.to_json() or {}).get("electrical")), sort_keys=True, default=str)
    try:
        synced = _call_flex(sync, doc, result)
    except TypeError as error:
        raise HTTPException(500, f"duty sync signature mismatch: {error}") from error
    if synced is not None:
        _adopt_electrical(doc, synced)
    after = json.dumps(_jsonable((doc.to_json() or {}).get("electrical")), sort_keys=True, default=str)
    saved = _persist_electrical(project_id, rec["rev"], doc)
    panels = ((_jsonable(doc.to_json().get("electrical")) or {}).get("panels")) or []
    return {"project_id": project_id, "rev": saved["rev"], "changed": before != after, "panels": len(panels),
            "synced": _jsonable(synced) if isinstance(synced, (Mapping, list)) else None}


# ── seed from takeoff ───────────────────────────────────────────────────────

class SeedBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    condition_ids: list[str] | None = None
    shape_ids: list[str] | None = None
    trades: list[str] | None = None
    sheet_floors: dict[str, int] | None = None
    service: str | None = None           # force the edge service for runs
    component: str | None = None         # force the component for counts
    fixture: str | None = None           # force the fixture type for counts
    room_type: str | None = None         # force the room type for areas
    expected_rev: int | None = None
    replace: bool = True                 # re-seeding replaces earlier takeoff-seeded items (manual MEP items are kept)


def _trade_key(cond: Mapping[str, Any]) -> str | None:
    text = str(cond.get("trade") or "").strip().lower()
    if text in TRADE_SERVICE:
        return text
    label = f"{cond.get('finish_tag') or ''} {cond.get('name') or ''} {cond.get('label') or ''}".lower()
    for hint in ("sprinkler", "hvac", "duct", "plumbing", "fire"):
        if hint in label:
            return {"duct": "hvac", "sprinkler": "fire sprinkler"}.get(hint, hint)
    return None


def _label(cond: Mapping[str, Any] | None) -> str:
    if not cond:
        return ""
    return " ".join(str(cond.get(k) or "") for k in ("finish_tag", "name", "label", "description")).lower()


def _hints(label: str) -> dict[str, str]:
    for words, hint in LABEL_HINTS:
        if any(re.search(rf"\b{re.escape(w)}", label) for w in words):
            return hint
    return {}


def _safe_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw))


def seed_model(project_id: str, mechx: dict[str, Any], ann: Mapping[str, Any], body: SeedBody) -> tuple[dict[str, Any], dict[str, Any]]:
    """Add reviewable MEP elements from takeoff shapes. Returns (new mechx, report)."""
    from mep_engine.network.network import NodeComponent, NodeRole, ServiceType
    from mep_engine.standards.sni import FixtureType
    from mep_engine.standards.ventilation import RoomType
    services, components = {s.name for s in ServiceType}, {c.name for c in NodeComponent}
    fixtures, room_types = {f.name for f in FixtureType}, {r.name for r in RoomType}
    for name, valid, what in ((body.service, services, "service"), (body.component, components, "component"),
                              (body.fixture, fixtures, "fixture"), (body.room_type, room_types, "room_type")):
        if name is not None and name not in valid:
            raise HTTPException(422, f"unknown {what} {name!r}; expected one of {sorted(valid)}")

    out = json.loads(json.dumps(mechx))
    conds = {c.get("id"): c for c in ann.get("conditions") or [] if isinstance(c, Mapping)}
    wanted_trades = {t.strip().lower() for t in (body.trades or [])} or set(TRADE_SERVICE)
    picked_conditions = set(body.condition_ids or [])
    picked_shapes = set(body.shape_ids or [])
    explicit = bool(picked_conditions or picked_shapes)

    nodes = {n["id"]: n for n in out["network"].get("nodes") or []}
    edges = {e["id"]: e for e in out["network"].get("edges") or []}
    rooms = {r["id"]: r for r in out.get("rooms") or []}
    if body.replace:
        nodes = {k: v for k, v in nodes.items() if not k.startswith(SEED_PREFIX)}
        edges = {k: v for k, v in edges.items() if not k.startswith(SEED_PREFIX)}
        rooms = {k: v for k, v in rooms.items() if not k.startswith(SEED_PREFIX)}
    sheet_floors = out.setdefault("sheetFloors", {})
    for sid, fl in (body.sheet_floors or {}).items():
        sheet_floors[sid] = int(fl)

    known_sheets = {s.get("id"): s for s in out.get("sheets") or []}
    report = {"rooms": 0, "edges": 0, "nodes": 0, "skipped": []}
    px_cache: dict[str, tuple[float, float] | None] = {}

    def px(sid: str) -> tuple[float, float] | None:
        if sid not in px_cache:
            got = _sheet_px(project_id, sid)
            if got is None and sid in known_sheets:
                s = known_sheets[sid]
                got = (float(s.get("w") or 0), float(s.get("h") or 0)) if s.get("w") and s.get("h") else None
            px_cache[sid] = got
        return px_cache[sid]

    def node_at(shape_id: str, idx: int, sid: str, x: float, y: float, floor: int, **extra) -> str:
        nid = f"{SEED_PREFIX}{_safe_id(shape_id)}_{idx}"
        nodes[nid] = {"id": nid, "sheetId": sid, "x": x, "y": y, "floor": floor, "role": extra.pop("role", "main"), **extra}
        report["nodes"] += 1
        return nid

    for shape in ann.get("shapes") or []:
        if not isinstance(shape, Mapping):
            continue
        sid, stype, shape_id = shape.get("sheet_id"), shape.get("type"), str(shape.get("id") or "")
        cond = conds.get(shape.get("condition_id"))
        if explicit:
            if shape_id not in picked_shapes and shape.get("condition_id") not in picked_conditions:
                continue
            trade = _trade_key(cond or {}) or "plumbing"
        else:
            trade = _trade_key(cond or {})
            if trade is None or trade not in wanted_trades:
                continue
        verts = shape.get("verts_norm") or []
        if stype not in ("polygon", "polyline", "count") or not sid or not shape_id or not verts:
            continue
        size = px(sid)
        if size is None:
            report["skipped"].append({"shape_id": shape_id, "reason": "sheet page size unknown (source page missing)"})
            continue
        pts = [(float(v[0]) * size[0], float(v[1]) * size[1]) for v in verts]
        floor = int(sheet_floors.get(sid, 0))
        sheet_floors.setdefault(sid, floor)
        default_service, default_component, default_room = TRADE_SERVICE[trade]
        hint = _hints(_label(cond))
        label = (cond or {}).get("finish_tag") or (cond or {}).get("name") or ""

        if stype == "polygon" and len(pts) >= 3:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            room_type = body.room_type or next((t for w, t in ROOM_HINTS if w in _label(cond)), None) or default_room
            rid = f"{SEED_PREFIX}{_safe_id(shape_id)}"
            rooms[rid] = {"id": rid, "sheetId": sid, "floor": floor, "ax": min(xs), "ay": min(ys), "bx": max(xs),
                          "by": max(ys), "roomType": room_type, "ceiling_m": 3.0, "name": str(label or rid)}
            report["rooms"] += 1
        elif stype == "polyline" and len(pts) >= 2:
            service = body.service or hint.get("service") or default_service
            ids = [node_at(shape_id, i, sid, x, y, floor) for i, (x, y) in enumerate(pts)]
            for i in range(len(ids) - 1):
                eid = f"{SEED_PREFIX}{_safe_id(shape_id)}_e{i}"
                edges[eid] = {"id": eid, "from": ids[i], "to": ids[i + 1], "service": service, "kind": "run"}
                report["edges"] += 1
        elif stype == "count":
            component = body.component or hint.get("component") or default_component
            fixture = body.fixture or hint.get("fixture")
            if component is None and fixture is None:
                fixture = "lavatory"
            for i, (x, y) in enumerate(pts):
                extra: dict[str, Any] = {"role": "fixture"}
                if fixture:
                    extra["fixture"] = fixture
                elif component:
                    extra["component"] = component
                node_at(shape_id, i, sid, x, y, floor, **extra)

    out["network"]["nodes"], out["network"]["edges"] = list(nodes.values()), list(edges.values())
    out["rooms"] = list(rooms.values())
    return out, report


@router.post("/api/projects/{project_id}/mep/seed-from-takeoff")
def seed_from_takeoff(project_id: str, body: SeedBody | None = None, user: dict = Depends(_edit_user)) -> dict:
    body = body or SeedBody()
    with project_write_lock(project_id):
        rec = _load_or_init(project_id)
        _check_rev(rec, body.expected_rev)
        ann = _annotations(project_id)
        mechx, report = seed_model(project_id, rec["mechx"], ann, body)
        _validate_mechx(effective_mechx(project_id, mechx, ann))
        changed = (report["rooms"] + report["edges"] + report["nodes"]) > 0 or mechx != rec["mechx"]
        rec = _write_model(project_id, mechx, rec["rev"] + 1) if changed else rec
    return {"project_id": project_id, "rev": rec["rev"], "seeded": report, "summary": _summary(rec["mechx"]),
            "note": "Seeded elements are pencil: review them, then solve."}


# ── estimating bridge, pricelist, report ────────────────────────────────────

class PushBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    propose: bool = False


@router.post("/api/projects/{project_id}/mep/push-estimate")
def push_estimate(project_id: str, body: PushBody | None = None, user: dict = Depends(_read_user)) -> dict:
    from mep_estimating_bridge import push_bom_to_estimate
    body = body or PushBody()
    if body.propose and (is_read_only(user) or not can_access(project_id, user, "edit")):
        raise HTTPException(403, "project editing permission required to propose estimate rows")
    rec = _load_or_init(project_id)
    solved = _run_solve(project_id, rec, sections=("bom",))
    try:
        return push_bom_to_estimate(project_id, solved["_result"], propose=body.propose)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


class PricelistBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prices: dict[str, Any] | list[dict[str, Any]]
    currency: str = "IDR"
    exchange_rate_to_usd: float | None = None
    vendor: str = ""


@router.post("/api/projects/{project_id}/mep/import-pricelist")
def import_pricelist(project_id: str, body: PricelistBody, request: Request, user: dict = Depends(_read_user)) -> dict:
    from library_api import _admin
    from mep_estimating_bridge import import_isystem_pricelist
    admin = _admin(request)                                    # the costbook is company-wide: admin only
    try:
        return import_isystem_pricelist(body.prices, currency=body.currency, exchange_rate_to_usd=body.exchange_rate_to_usd,
                                        vendor=body.vendor, by=str(admin.get("name") or "isystem_mep"))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/api/projects/{project_id}/mep/export/calc-report")
def export_calc_report(project_id: str, format: str = "md", lang: str = "bilingual", user: dict = Depends(_read_user)) -> Response:
    fmt, language = format.strip().lower(), lang.strip().lower()
    if fmt not in ("md", "pdf"):
        raise HTTPException(422, "format must be md or pdf")
    if language not in ("bilingual", "id", "en"):
        raise HTTPException(422, "lang must be bilingual, id or en")
    rec = _load_or_init(project_id)
    doc = _document(project_id, rec)
    result = _solve_doc(doc, sync_duties=True)
    gen = _engine("mep_engine.report", "generate_calc_report", "build_calc_report")
    text = _call_flex(gen, doc, result, lang=language, language=language, locale=language)
    text = text if isinstance(text, str) else str(getattr(text, "markdown", text))
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", doc.project_name or project_id).strip("_") or project_id
    if fmt == "md":
        return Response(text, media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{stem}-calc-report.md"'})
    render = _engine("mep_engine.report", "render_calc_report_pdf")
    pdf = _call_flex(render, text, title=f"{doc.project_name} — MEP calculation report")
    return Response(bytes(pdf), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{stem}-calc-report.pdf"'})


# ── 2D engineering actions ──────────────────────────────────────────────────

class StraightenActionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sheet_id: str | None = None
    edge_ids: list[str] | None = None
    allow_45: bool = True
    preview: bool = False
    locked_services: list[str] | None = None
    expected_rev: int | None = None


class AutoPlaceTerminalsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    room_id: str
    expected_rev: int | None = None


class DuplicateFloorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_floor: int
    to_floor: int
    to_sheet_id: str | None = None
    expected_rev: int | None = None


@router.post("/api/projects/{project_id}/mep/actions/straighten")
def action_straighten(project_id: str, body: StraightenActionBody | None = None,
                      user: dict = Depends(_read_user)) -> dict[str, Any]:
    from mep_engine.network.network import ServiceType
    from mep_engine.orchestrator.mep_actions import straighten_sheet_runs

    body = body or StraightenActionBody()
    if not body.preview and (is_read_only(user) or not can_access(project_id, user, "edit")):
        raise HTTPException(403, "project editing permission required to straighten runs")

    valid_services = {s.name for s in ServiceType}
    locked = []
    for s in body.locked_services or ():
        if s not in valid_services:
            raise HTTPException(422, f"unknown service {s!r}")
        locked.append(ServiceType(s))

    def _run(rec: Mapping[str, Any]):
        doc = _document(project_id, rec)
        return straighten_sheet_runs(
            doc,
            sheet_id=body.sheet_id,
            edge_ids=body.edge_ids,
            allow_45=body.allow_45,
            preview=body.preview,
            locked_services=locked,
        )

    if body.preview:
        rec = _load_or_init(project_id)
        _check_rev(rec, body.expected_rev)
        res = _run(rec)
        applied = False
    else:
        with project_write_lock(project_id):
            rec = _load_or_init(project_id)
            _check_rev(rec, body.expected_rev)
            res = _run(rec)
            applied = not res.plan.is_empty
            if applied:
                mechx = json.loads(json.dumps(rec["mechx"]))
                mechx["network"] = res.document.to_json()["network"]
                _validate_mechx(effective_mechx(project_id, mechx, _annotations(project_id)))
                rec = _write_model(project_id, mechx, rec["rev"] + 1)

    return {
        "project_id": project_id,
        "rev": rec["rev"],
        "preview": body.preview,
        "applied": applied,
        "runs": res.preview_runs,
        "skipped": {eid: skip.name for eid, skip in res.plan.skipped.items()},
        "added_pixels": res.added_pixels,
        "added_meters": res.added_meters,
        "added_elbows": len(res.plan.runs),
        "knee_45_count": res.plan.knee_45_count,
        "model": None if body.preview else rec["mechx"],
        "summary": _summary(rec["mechx"]),
    }


@router.post("/api/projects/{project_id}/mep/actions/auto-place-terminals")
def action_auto_place_terminals(project_id: str, body: AutoPlaceTerminalsBody,
                                user: dict = Depends(_edit_user)) -> dict[str, Any]:
    from mep_engine.orchestrator.mep_actions import auto_place_room_terminals

    with project_write_lock(project_id):
        rec = _load_or_init(project_id)
        _check_rev(rec, body.expected_rev)
        doc = _document(project_id, rec)
        try:
            res = auto_place_room_terminals(doc, body.room_id)
        except KeyError as error:
            raise HTTPException(404, f"room {body.room_id!r} not found") from error
        mechx = json.loads(json.dumps(rec["mechx"]))
        mechx["network"] = res.document.to_json()["network"]
        if mechx != rec["mechx"]:
            _validate_mechx(effective_mechx(project_id, mechx, _annotations(project_id)))
            rec = _write_model(project_id, mechx, rec["rev"] + 1)

    return {
        "project_id": project_id,
        "rev": rec["rev"],
        "room_id": body.room_id,
        "placed_node_ids": res.placed_node_ids,
        "all_placed_node_ids": res.all_placed_node_ids,
        "removed_node_ids": res.removed_node_ids,
        "supply_count": res.supply_count,
        "return_count": res.return_count,
        "exhaust_count": res.exhaust_count,
        "model": rec["mechx"],
        "summary": _summary(rec["mechx"]),
    }


@router.post("/api/projects/{project_id}/mep/actions/duplicate-floor")
def action_duplicate_floor(project_id: str, body: DuplicateFloorBody,
                           user: dict = Depends(_edit_user)) -> dict[str, Any]:
    from mep_engine.orchestrator.mep_actions import duplicate_floor_network

    with project_write_lock(project_id):
        rec = _load_or_init(project_id)
        _check_rev(rec, body.expected_rev)
        doc = _document(project_id, rec)
        if doc.floors:
            if not (0 <= body.from_floor < len(doc.floors)):
                raise HTTPException(422, f"from_floor {body.from_floor} out of range 0..{len(doc.floors) - 1}")
            if not (0 <= body.to_floor < len(doc.floors)):
                raise HTTPException(422, f"to_floor {body.to_floor} out of range 0..{len(doc.floors) - 1}")
        res = duplicate_floor_network(doc, body.from_floor, body.to_floor, body.to_sheet_id)
        mechx = json.loads(json.dumps(rec["mechx"]))
        doc_json = res.document.to_json()
        mechx["network"] = doc_json["network"]
        mechx["rooms"] = doc_json["rooms"]
        if mechx != rec["mechx"]:
            _validate_mechx(effective_mechx(project_id, mechx, _annotations(project_id)))
            rec = _write_model(project_id, mechx, rec["rev"] + 1)

    return {
        "project_id": project_id,
        "rev": rec["rev"],
        "from_floor": body.from_floor,
        "to_floor": body.to_floor,
        "to_sheet_id": res.to_sheet_id,
        "copied_nodes": res.copied_nodes,
        "copied_edges": res.copied_edges,
        "copied_rooms": res.copied_rooms,
        "model": rec["mechx"],
        "summary": _summary(rec["mechx"]),
    }
