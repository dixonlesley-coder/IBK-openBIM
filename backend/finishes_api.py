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


_NON_ARCH_TRADES = {"mechanical", "electrical", "plumbing", "fire_protection", "hvac", "mep", "rebar"}
_ARCH_SHEET_RE = None


def _norm_sheet_key(sid: Any) -> str:
    s = str(sid or "").strip()
    return s[:-2] if s.endswith("#1") else s


def build_architectural_summary(project_id: str) -> dict[str, Any]:
    """Aggregate all Architectural Canvas/AI takeoff items per sheet plus Detail Finishes materials & assignments."""
    import re
    from typing import Mapping
    import bim_levels
    import boq_export
    import main as _main
    import plan_index
    from project_lock import project_write_lock

    with project_write_lock(project_id), _main._ANN_LOCK:
        ann = _main._read_annotations(project_id)

    df_doc = detail_finishes.load_detail_finishes(project_id) or {}
    materials = list(df_doc.get("materials") or [])
    assignments = list(df_doc.get("assignments") or [])

    # Sheet metadata map
    s_info: dict[str, tuple[str, str]] = {}
    all_arch_sheets: list[dict[str, str]] = []
    try:
        raw_sheets = (plan_index.summary(project_id, sheets=True) or {}).get("sheets") or []
    except Exception:  # noqa: BLE001
        raw_sheets = []
    if not raw_sheets:
        try:
            raw_sheets = bim_levels._collect_project_sheets(project_id) or []
        except Exception:  # noqa: BLE001
            raw_sheets = []

    for sh in raw_sheets:
        if not isinstance(sh, Mapping) or sh.get("superseded_by"):
            continue
        sk = _norm_sheet_key(sh.get("sheet_id") or sh.get("key") or "")
        if not sk:
            continue
        vis = sh.get("vision") if isinstance(sh.get("vision"), Mapping) else {}
        cad = sh.get("cad_meta") if isinstance(sh.get("cad_meta"), Mapping) else {}
        sno = str(sh.get("sheet_no") or vis.get("sheet_no") or cad.get("sheet_no") or "").strip()
        stitle = str(sh.get("title") or vis.get("sheet_title") or cad.get("sheet_title") or "").strip()
        s_info[sk] = (sno, stitle)
        if re.match(r"^(?:A|AR|ARCH|ID|I)[-\s\d]", sno, re.I) or re.search(
            r"\b(?:ARCH|ARSITEK|FINISH|FLOOR\s+PLAN|CEILING|RCP|DOOR|WINDOW|ELEVATION|TAMPAK|DENAH\s+LANTAI|DENAH\s+PLAFOND|DENAH\s+KUSEN)\b",
            stitle,
            re.I,
        ):
            all_arch_sheets.append({"sheet_id": sk, "sheet_no": sno, "sheet_title": stitle})

    s_levels = ann.get("sheet_levels") if isinstance(ann.get("sheet_levels"), dict) else {}
    s_titles = {sk: info[1] for sk, info in s_info.items()}
    s_vocab = {str(x).strip() for x in (ann.get("shape_labels") or []) if isinstance(x, str) and x.strip()}
    upp_by_sheet = {
        str(s.get("sheet_id")): float(s.get("units_per_px") or 0)
        for s in (ann.get("sheets") or [])
        if isinstance(s, Mapping) and s.get("sheet_id")
    }
    conds = {
        str(c.get("id")): c
        for c in (ann.get("conditions") or [])
        if isinstance(c, Mapping) and c.get("id")
    }

    source_dir = store.PROJECTS_DIR / project_id / "source"
    frames: dict[str, tuple[float, float]] = {}

    sheets_agg: dict[str, dict[str, Any]] = {}
    trade_agg: dict[tuple[str, str], dict[str, Any]] = {}
    total_area = 0.0
    total_len = 0.0
    total_cnt = 0.0

    for sh in ann.get("shapes") or []:
        if not isinstance(sh, Mapping):
            continue
        origin = sh.get("origin") if isinstance(sh.get("origin"), Mapping) else {}
        if origin.get("rejected") or origin.get("reviewed") is False:
            continue
        cid = str(sh.get("condition_id") or "")
        cond = conds.get(cid)
        if not cond:
            continue
        trade = str(cond.get("trade") or "architectural").strip().lower()
        if trade in _NON_ARCH_TRADES or cond.get("rebar_code") or (trade == "concrete" and not cond.get("finish_code")):
            continue
        raw_sid = str(sh.get("sheet_id") or "")
        sk = _norm_sheet_key(raw_sid)
        if not sk:
            continue
        area_nm, _room = boq_export._resolve_shape_area_room(sh, cond, s_levels, s_titles, s_vocab)
        qty_val, unit_str, _role = boq_export._shape_qty(sh, cond, source_dir, upp_by_sheet, frames, "metric")
        q = float(qty_val or 0.0)
        if q <= 0:
            continue

        info_no, info_title = s_info.get(sk, ("", ""))
        s_entry = sheets_agg.setdefault(sk, {
            "sheet_id": sk,
            "sheet_no": info_no or "",
            "sheet_title": info_title or "",
            "floor_name": area_nm or "",
            "item_count": 0,
            "area_m2": 0.0,
            "length_m": 0.0,
            "count_ea": 0,
            "_items": {},
        })
        u_low = str(unit_str or "").strip().lower()
        if u_low in ("m²", "m2", "sqm", "sf"):
            s_entry["area_m2"] = round(s_entry["area_m2"] + q, 2)
            total_area += q
        elif u_low in ("m", "lm", "lf"):
            s_entry["length_m"] = round(s_entry["length_m"] + q, 2)
            total_len += q
        else:
            s_entry["count_ea"] += int(round(q))
            total_cnt += q

        tag = str(cond.get("finish_tag") or cond.get("tag") or cond.get("finish_code") or "").strip()
        name = str(cond.get("name") or tag or cid).strip()
        src = "detail_finishes" if cond.get("detail_finish_code") else ("ai_takeoff" if origin.get("ai") or origin.get("source") == "ai" else "canvas")
        it = s_entry["_items"].setdefault(cid, {
            "condition_id": cid,
            "tag": tag,
            "name": name,
            "trade": trade,
            "unit": unit_str or "m²",
            "qty": 0.0,
            "count": 0,
            "source": src,
        })
        it["qty"] = round(it["qty"] + q, 3)
        it["count"] += 1

        tk = (trade, unit_str or "m²")
        t_row = trade_agg.setdefault(tk, {"trade": trade, "unit": unit_str or "m²", "qty": 0.0, "item_count": 0, "sheets": set()})
        t_row["qty"] = round(t_row["qty"] + q, 3)
        t_row["item_count"] += 1
        t_row["sheets"].add(sk)

    def _sheet_sort_key(sh: Mapping[str, Any]) -> tuple[int, str, str]:
        sid = str(sh.get("sheet_id") or "")
        m_p = re.search(r"#(\d+)$", sid)
        pno = int(m_p.group(1)) if m_p else 1
        return (pno, str(sh.get("sheet_no") or ""), sid)

    sheets_out: list[dict[str, Any]] = []
    total_items = 0
    for sh in sorted(sheets_agg.values(), key=_sheet_sort_key):
        items_list = sorted(sh.pop("_items").values(), key=lambda x: (x["trade"], x["tag"], x["name"]))
        sh["items"] = items_list
        sh["item_count"] = len(items_list)
        total_items += len(items_list)
        sheets_out.append(sh)

    by_trade_out = [
        {
            "trade": r["trade"],
            "unit": r["unit"],
            "qty": round(r["qty"], 2),
            "item_count": r["item_count"],
            "sheet_count": len(r["sheets"]),
        }
        for r in sorted(trade_agg.values(), key=lambda x: (x["trade"], x["unit"]))
    ]

    return {
        "project_id": project_id,
        "totals": {
            "sheet_count": len(sheets_out),
            "item_count": total_items,
            "total_area_m2": round(total_area, 2),
            "total_length_m": round(total_len, 2),
            "total_count": int(round(total_cnt)),
            "materials_count": len(materials),
            "assignments_count": len(assignments),
        },
        "sheets": sheets_out,
        "by_trade": by_trade_out,
        "all_arch_sheets": all_arch_sheets,
        "detail_finishes": {
            "status": str(df_doc.get("status") or "idle"),
            "materials": materials,
            "assignments": assignments,
            "sheets_scanned": list(df_doc.get("sheets_scanned") or []),
            "applied_summary": df_doc.get("applied_summary") or {},
        },
    }


@router.get("/api/projects/{project_id}/architectural-summary")
def get_architectural_summary(
    project_id: str,
    _: None = Depends(deps.require_auth),
    user: dict = Depends(mep_api._read_user),
) -> dict[str, Any]:
    _ = user
    _require_project(project_id)
    return build_architectural_summary(project_id)


@router.post("/api/projects/{project_id}/architectural-summary/push-estimate")
def push_architectural_to_estimate(
    project_id: str,
    _: None = Depends(deps.require_auth),
    user: dict = Depends(mep_api._edit_user),
) -> dict[str, Any]:
    import re
    from modules.estimator_guide import pipeline
    from modules.estimator_guide.model import EstimateLine, Measure, ScopeItem, WorksheetModel

    _ = user
    _require_project(project_id)

    df_doc = detail_finishes.load_detail_finishes(project_id) or {}
    if df_doc.get("materials") or df_doc.get("assignments"):
        try:
            detail_finishes.apply_detail_finishes_to_project(
                project_id,
                rebuild_bim=True,
                sync_takeoffs=True,
            )
        except Exception:  # noqa: BLE001
            pass

    summary = build_architectural_summary(project_id)
    # Aggregate across all sheets by condition_id so each architectural item gets one clean Estimate line
    by_cond: dict[str, dict[str, Any]] = {}
    for sh in summary.get("sheets") or []:
        for it in sh.get("items") or []:
            cid = str(it.get("condition_id") or "")
            if not cid:
                continue
            acc = by_cond.setdefault(cid, {
                "condition_id": cid,
                "tag": it.get("tag") or "",
                "name": it.get("name") or cid,
                "trade": it.get("trade") or "architectural",
                "unit": it.get("unit") or "m²",
                "qty": 0.0,
                "sheets": [],
            })
            acc["qty"] = round(acc["qty"] + float(it.get("qty") or 0.0), 3)
            sh_lbl = sh.get("sheet_no") or sh.get("sheet_id")
            if sh_lbl and sh_lbl not in acc["sheets"]:
                acc["sheets"].append(sh_lbl)

    wm = pipeline.load_model(project_id)
    if wm is None:
        wm = WorksheetModel(project_id=project_id)

    wm.scope_items = [si for si in (wm.scope_items or []) if not str(si.id).startswith("arch_scope_")]
    wm.estimate_lines = [ln for ln in (wm.estimate_lines or []) if not str(ln.id).startswith("arch_est_")]

    scope_written = 0
    lines_written = 0
    seen_slugs: dict[str, int] = {}
    for cid, row in by_cond.items():
        qty = float(row["qty"] or 0.0)
        if qty <= 0:
            continue
        base_slug = re.sub(r"[^a-z0-9]+", "_", cid.lower()).strip("_") or "item"
        seen_slugs[base_slug] = seen_slugs.get(base_slug, 0) + 1
        slug = base_slug if seen_slugs[base_slug] == 1 else f"{base_slug}_{seen_slugs[base_slug]}"
        scope_id = f"arch_scope_{slug}"
        u_raw = str(row["unit"] or "m²").strip()
        u_low = u_raw.lower()
        unit_norm = "m2" if u_low in ("m²", "m2", "sqm") else ("m" if u_low in ("m", "lm") else ("ea" if u_low == "ea" else u_raw))
        measure = Measure(count=int(round(qty))) if unit_norm == "ea" else Measure()
        first_sheet = str(row["sheets"][0]) if row.get("sheets") else ""
        wm.scope_items.append(
            ScopeItem(
                id=scope_id,
                trade=str(row["trade"] or "architectural"),
                finish_tag=str(row["tag"] or ""),
                source_sheet=first_sheet,
                measure=measure,
            )
        )
        scope_written += 1
        wm.estimate_lines.append(
            EstimateLine(
                id=f"arch_est_{slug}",
                scope_item_ref=scope_id,
                finish_tag=str(row["tag"] or ""),
                item=str(row["name"]),
                role="finish",
                cost_category="material",
                unit=unit_norm,
                basis="manual",
                qty=round(qty, 3),
                base_qty=round(qty, 3),
                rationale=f"Architectural takeoff across {', '.join(row['sheets'][:6])}" if row["sheets"] else "Architectural takeoff",
            )
        )
        lines_written += 1

    pipeline.save_model(project_id, wm)
    return {
        "ok": True,
        "estimate_push": {
            "scope_items_written": scope_written,
            "lines_written": lines_written,
        },
        **summary,
    }
