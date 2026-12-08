"""Interactive Electrical Panel Tree & One-Line SLD JSON Layout Builder.

Produces lightweight, deterministic JSON models for OpenTakeoff's React SVG
Electrical Panel Tree & One-Line SLD view:
{
  sources: {utility, transformer, genset, transfer_switch},
  panels: [{id, name, tag, floor_index, parent_id, service_entrance, essential,
            incomer_a, demand_kva, fault_ka, vd_pct, warnings,
            circuits: [{id, name, load_kind, phases, kw, ib_a, breaker_a,
                        cable_mm2, cable_type, length_m, vd_pct,
                        cumulative_vd_pct, ads_ok, mep_source}]}],
  edges: [...],
  summary: {...}
}
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..document.schema import ProjectDocument
from ..sizing._types import dual_kwargs, export_camel_aliases


def _extract_raw_elec_project(doc: Any) -> dict[str, Any]:
    """Extract raw electrical project dict from ProjectDocument, dict, or ElectricalProject."""
    if doc is None:
        return {}
    if isinstance(doc, Mapping):
        elec = doc.get("electrical")
        if isinstance(elec, Mapping):
            return dict(elec)
        # Maybe doc itself is an electrical project dict
        if "panels" in doc and "network" not in doc:
            return dict(doc)
        return {}

    elec_attr = getattr(doc, "electrical", None)
    if elec_attr is None:
        return {}
    if isinstance(elec_attr, Mapping):
        return dict(elec_attr)
    raw = getattr(elec_attr, "raw", None)
    if isinstance(raw, Mapping):
        return dict(raw)
    to_json_fn = getattr(elec_attr, "to_json", None) or getattr(elec_attr, "toJson", None)
    if callable(to_json_fn):
        res = to_json_fn()
        if isinstance(res, Mapping):
            return dict(res)
    return {}


def _try_typed_elec_to_oracle_dict(elec_obj: Any, raw_proj: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert a typed ElectricalSystemResult / bundle into the normalized electrical dict."""
    if elec_obj is None:
        return None
    if isinstance(elec_obj, Mapping):
        if "panels" in elec_obj:
            return dict(elec_obj)
        return None
    to_dict_fn = getattr(elec_obj, "to_dict", None) or getattr(elec_obj, "toJson", None)
    if callable(to_dict_fn):
        d = to_dict_fn()
        if isinstance(d, Mapping) and "panels" in d:
            return dict(d)

    # Check if elec_obj is an ElectricalSystemResult or wrapper holding .result / .system_result
    sys_res = getattr(elec_obj, "result", None) or getattr(elec_obj, "system_result", None) or elec_obj
    adv_res = getattr(elec_obj, "advanced", None) or getattr(elec_obj, "advanced_study", None)
    panels_map = getattr(sys_res, "panels", None)
    order = getattr(sys_res, "order", None)
    if not isinstance(panels_map, Mapping) or order is None:
        return None

    model_panels = {
        p.get("id"): p
        for p in (raw_proj.get("panels") or ())
        if isinstance(p, Mapping) and isinstance(p.get("id"), str)
    }
    model_circuits: dict[str, tuple[str, Mapping[str, Any]]] = {}
    for pid, mp in model_panels.items():
        for mc in mp.get("circuits") or ():
            if isinstance(mc, Mapping) and isinstance(mc.get("id"), str):
                model_circuits[mc["id"]] = (pid, mc)

    fault_study = getattr(adv_res, "fault", None) if adv_res is not None else None
    fault_panels = getattr(fault_study, "panels", {}) if fault_study is not None else {}
    fault_circuits = getattr(fault_study, "circuits", {}) if fault_study is not None else {}

    out_panels: dict[str, Any] = {}
    out_circuits: dict[str, Any] = {}
    out_feeders: dict[str, Any] = {}

    for pid in order:
        p = panels_map.get(pid)
        if p is None:
            continue
        mp = model_panels.get(pid, {})
        pf = fault_panels.get(pid) if isinstance(fault_panels, Mapping) else None
        inc = getattr(p, "incomer", None)
        inc_b = getattr(inc, "breaker", None) if inc is not None else None
        bus = getattr(p, "busbar", None)
        pb = getattr(p, "phase_balance", None)
        c_list = getattr(p, "circuits", ()) or ()

        out_panels[pid] = {
            "panel_id": pid,
            "name": getattr(p, "name", mp.get("name", pid)),
            "tag": getattr(p, "tag", mp.get("tag")),
            "system": str(getattr(getattr(p, "system", None), "value", mp.get("system", "threePhase"))),
            "voltage_v": float(mp.get("voltage", 400.0)),
            "essential": bool(mp.get("essential", False)),
            "fed_by_circuit_id": mp.get("fedByCircuitId") or mp.get("fed_by_circuit_id"),
            "riser_floor": mp.get("floorIndex") if "floorIndex" in mp else mp.get("floor_index"),
            "connected_w": float(getattr(p, "connected_w", getattr(p, "connectedW", 0.0))),
            "demand_w": float(getattr(p, "demand_w", getattr(p, "demandW", 0.0))),
            "demand_va": float(getattr(p, "demand_va", getattr(p, "demandVa", 0.0))),
            "demand_current_a": float(getattr(getattr(p, "demand_current", None), "amperes", 0.0)),
            "incomer": {
                "device_class": str(getattr(getattr(inc_b, "device_class", None), "code", "MCCB")),
                "rating_a": float(getattr(getattr(inc_b, "rating_a", None), "amperes", 0.0)),
                "poles": int(getattr(inc, "poles", 3)) if inc is not None else 3,
                "breaking_ka": getattr(pf, "incomer_ka", getattr(pf, "incomerKa", None)) if pf is not None else None,
            },
            "busbar": {
                "width_mm": float(getattr(bus, "width_mm", getattr(bus, "widthMm", 0.0))) if bus else 0.0,
                "thickness_mm": float(getattr(bus, "thickness_mm", getattr(bus, "thicknessMm", 0.0))) if bus else 0.0,
                "csa_mm2": float(getattr(bus, "csa_mm2", getattr(bus, "csaMm2", 0.0))) if bus else 0.0,
                "parallel_bars": int(getattr(bus, "parallel_bars", getattr(bus, "parallelBars", 1))) if bus else 1,
            },
            "prospective_fault_ka": getattr(pf, "prospective_fault_ka", getattr(pf, "prospectiveFaultkA", None)) if pf else None,
            "phase_balance": {
                "imbalance_percent": float(getattr(pb, "imbalance_percent", getattr(pb, "imbalancePercent", 0.0))) if pb else 0.0,
            },
            "circuit_ids": [getattr(c, "circuit_id", getattr(c, "circuitId", "")) for c in c_list],
        }

        for r in c_list:
            cid = str(getattr(r, "circuit_id", getattr(r, "circuitId", "")))
            _, mc = model_circuits.get(cid, (pid, {}))
            cf = fault_circuits.get(cid) if isinstance(fault_circuits, Mapping) else None
            lk = str(getattr(getattr(r, "load_kind", None), "value", mc.get("loadKind", "general")))
            feeds_pid = mc.get("feedsPanelId") or mc.get("feeds_panel_id")
            is_feeder = lk == "feeder" or bool(feeds_pid)
            brk = getattr(r, "breaker", None)
            cbl = getattr(r, "cable", None)
            gnd = getattr(r, "grounding", None)
            vd = getattr(r, "voltage_drop", getattr(r, "voltageDrop", None))
            rcd = getattr(r, "rcd", None)

            c_dict = {
                "circuit_id": cid,
                "panel_id": pid,
                "name": getattr(r, "name", mc.get("name", cid)),
                "load_kind": lk,
                "feeds_panel_id": feeds_pid,
                "source_equipment_id": mc.get("sourceEquipmentId") or mc.get("source_equipment_id"),
                "life_safety": bool(mc.get("lifeSafety", mc.get("life_safety", False))),
                "three_phase": bool(getattr(r, "three_phase", getattr(r, "threePhase", False))),
                "phase": str(getattr(getattr(r, "phase", None), "value", "threePhase")),
                "load_w": float(getattr(r, "load_w", getattr(r, "loadW", 0.0))),
                "connected_w": float(getattr(r, "connected_w_or_load", getattr(r, "connectedWOrLoad", getattr(r, "load_w", 0.0)))),
                "run_current_a": float(getattr(getattr(r, "run_current_a", getattr(r, "runCurrentA", None)), "amperes", 0.0)),
                "design_current_a": float(getattr(getattr(r, "design_current", getattr(r, "designCurrent", None)), "amperes", 0.0)),
                "length_m": float(getattr(r, "length_m", getattr(r, "lengthM", 0.0))),
                "breaker": {
                    "device_class": str(getattr(getattr(brk, "device_class", None), "code", "MCB")),
                    "rating_a": float(getattr(getattr(brk, "rating_a", None), "amperes", 0.0)),
                    "curve": str(getattr(getattr(brk, "curve", None), "value", "c")),
                    "breaking_ka": getattr(cf, "breaker_ka", getattr(cf, "breakerKa", None)) if cf else None,
                },
                "cable": {
                    "cable_type": str(getattr(gnd, "cable_type", getattr(gnd, "cableType", mc.get("cableType") or "NYY"))),
                    "cable_spec": str(getattr(gnd, "cable_spec", getattr(gnd, "cableSpec", ""))),
                    "csa_mm2": float(getattr(cbl, "csa_mm2", getattr(cbl, "csaMm2", 0.0))) if cbl else 0.0,
                    "parallel_runs": int(getattr(cbl, "runs_per_phase", getattr(cbl, "runsPerPhase", 1)) or 1) if cbl else 1,
                    "cores": int(getattr(gnd, "cores", 3)) if gnd else 3,
                },
                "voltage_drop": {
                    "drop_percent": float(getattr(vd, "drop_percent", getattr(vd, "dropPercent", 0.0))) if vd else 0.0,
                    "limit_percent": float(getattr(vd, "limit_percent", getattr(vd, "limitPercent", 5.0))) if vd else 5.0,
                    "within_limit": bool(getattr(vd, "within_limit", getattr(vd, "withinLimit", True))) if vd else True,
                    "cumulative_drop_percent": float(getattr(r, "cumulative_drop_percent", getattr(r, "cumulativeDropPercent", 0.0))),
                },
                "fault": None
                if cf is None
                else {
                    "fault_ka": float(getattr(cf, "fault_ka", getattr(cf, "faultkA", 0.0))),
                    "ads_ok": bool(getattr(cf, "ads_ok", getattr(cf, "adsOk", True))),
                },
                "rcd": {
                    "required": bool(getattr(rcd, "required", False)) if rcd else False,
                    "rating_ma": int(getattr(rcd, "rating_ma", getattr(rcd, "ratingMa", 0))) if rcd else 0,
                },
            }
            out_circuits[cid] = c_dict
            if is_feeder:
                out_feeders[cid] = c_dict

    warnings_raw = getattr(elec_obj, "warnings", None) or getattr(sys_res, "warnings", ()) or ()
    warnings_list = [
        {
            "code": getattr(w, "code", ""),
            "severity": str(getattr(getattr(w, "severity", None), "value", "warning")),
            "panel_id": getattr(w, "panel_id", getattr(w, "panelId", None)),
            "circuit_id": getattr(w, "circuit_id", getattr(w, "circuitId", None)),
            "message": getattr(w, "message", ""),
        }
        for w in warnings_raw
    ]

    supply_obj = getattr(sys_res, "supply", None)
    earth_obj = getattr(sys_res, "earthing", None)
    return {
        "panel_order": list(order),
        "panels": out_panels,
        "circuits": out_circuits,
        "feeders": out_feeders,
        "supply_study": {
            "origin_fault_ka": getattr(fault_study, "origin_fault_ka", getattr(fault_study, "originFaultkA", None)),
            "earthing": {
                "system": str(getattr(getattr(earth_obj, "system", None), "value", raw_proj.get("earthingSystem", "tnCs"))),
            },
            "system_supply": {
                "connected_w": float(getattr(supply_obj, "connected_w", getattr(supply_obj, "connectedW", 0.0))) if supply_obj else 0.0,
                "demand_w": float(getattr(supply_obj, "demand_w", getattr(supply_obj, "demandW", 0.0))) if supply_obj else 0.0,
                "demand_va": float(getattr(getattr(supply_obj, "demand_va", getattr(supply_obj, "demandVa", None)), "volt_amperes", 0.0)) if supply_obj else 0.0,
                "system": str(getattr(getattr(supply_obj, "system", None), "value", "threePhase")) if supply_obj else "threePhase",
                "voltage_v": float(getattr(getattr(supply_obj, "voltage", None), "volts", 400.0)) if supply_obj else 400.0,
            },
        },
        "genset": None,
        "mv_protection": None,
        "warnings": warnings_list,
    }


def extract_solved_electrical_dict(doc: Any, solve_result: Any = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (raw_electrical_project_dict, solved_electrical_dict_or_empty)."""
    raw_proj = _extract_raw_elec_project(doc)

    if solve_result is None and doc is not None:
        try:
            from ..orchestrator.solver import solve_project  # type: ignore[import-not-found]
            doc_obj = ProjectDocument.from_json(doc) if isinstance(doc, Mapping) and "network" in doc else doc
            if isinstance(doc_obj, ProjectDocument):
                solve_result = solve_project(doc_obj)
        except Exception:
            pass

    solved_elec: dict[str, Any] | None = None
    if isinstance(solve_result, Mapping):
        if "electrical" in solve_result and isinstance(solve_result["electrical"], Mapping):
            solved_elec = dict(solve_result["electrical"])
        elif "panel_order" in solve_result and "panels" in solve_result:
            solved_elec = dict(solve_result)
    elif solve_result is not None:
        to_dict_fn = getattr(solve_result, "to_dict", None) or getattr(solve_result, "toJson", None)
        if callable(to_dict_fn):
            d = to_dict_fn()
            if isinstance(d, Mapping) and isinstance(d.get("electrical"), Mapping):
                solved_elec = dict(d["electrical"])
        if solved_elec is None:
            elec_attr = getattr(solve_result, "electrical", None)
            solved_elec = _try_typed_elec_to_oracle_dict(elec_attr, raw_proj)
            if solved_elec is None:
                solved_elec = _try_typed_elec_to_oracle_dict(solve_result, raw_proj)

    return raw_proj, (solved_elec or {})


def _assign_tree_coordinates(
    panel_ids: list[str],
    parent_by_id: Mapping[str, str | None],
) -> dict[str, tuple[int, float, float]]:
    """Compute (depth, x_norm, y_norm) for each panel in a forest DAG."""
    if not panel_ids:
        return {}
    id_set = set(panel_ids)
    children: dict[str | None, list[str]] = {pid: [] for pid in panel_ids}
    children[None] = []
    for pid in panel_ids:
        par = parent_by_id.get(pid)
        if par not in id_set or par == pid:
            par = None
        children[par].append(pid)

    depths: dict[str, int] = {}
    visited: set[str] = set()

    def walk(pid: str, depth: int) -> None:
        if pid in visited:
            return
        visited.add(pid)
        depths[pid] = depth
        for ch in children.get(pid, ()):
            walk(ch, depth + 1)

    for root in children[None]:
        walk(root, 0)
    for pid in panel_ids:
        if pid not in visited:
            walk(pid, 0)

    max_depth = max(depths.values(), default=0)
    by_depth: dict[int, list[str]] = {}
    for pid in panel_ids:
        by_depth.setdefault(depths[pid], []).append(pid)

    coords: dict[str, tuple[int, float, float]] = {}
    total_rows = max_depth + 1
    for d, row_pids in by_depth.items():
        # Leave top band (0.0..0.22) for utility/transformer/genset sources
        y_norm = 0.30 if total_rows == 1 else 0.24 + (d / max(1, total_rows - 1)) * 0.68
        k = len(row_pids)
        for idx, pid in enumerate(row_pids):
            x_norm = 0.5 if k == 1 else 0.08 + (idx / (k - 1)) * 0.84
            coords[pid] = (d, round(x_norm, 4), round(y_norm, 4))
    return coords


@dual_kwargs
def build_electrical_sld_layout(
    doc: Any,
    solve_result: Any = None,
) -> dict[str, Any]:
    """Build interactive Electrical Panel Tree & One-Line SLD layout JSON."""
    raw_proj, solved = extract_solved_electrical_dict(doc, solve_result)
    raw_panels_list = raw_proj.get("panels") if isinstance(raw_proj.get("panels"), list) else []
    solved_panels_map = solved.get("panels") if isinstance(solved.get("panels"), Mapping) else {}

    if not raw_panels_list and not solved_panels_map:
        return {
            "sources": {
                "utility": None,
                "transformer": None,
                "genset": None,
                "transfer_switch": None,
            },
            "panels": [],
            "edges": [],
            "summary": {
                "panel_count": 0,
                "circuit_count": 0,
                "feeder_count": 0,
                "connected_kw": 0.0,
                "demand_kw": 0.0,
                "demand_kva": 0.0,
                "supply_level": None,
                "system": None,
                "voltage_v": None,
                "earthing_system": None,
                "origin_fault_ka": None,
                "power_factor": None,
                "warning_count": 0,
                "error_count": 0,
            },
        }

    raw_panel_by_id: dict[str, Mapping[str, Any]] = {
        p["id"]: p
        for p in raw_panels_list
        if isinstance(p, Mapping) and isinstance(p.get("id"), str)
    }
    raw_circuit_by_id: dict[str, Mapping[str, Any]] = {}
    feeder_parent_by_panel: dict[str, tuple[str, str]] = {}
    for pid, rp in raw_panel_by_id.items():
        for rc in rp.get("circuits") or ():
            if not isinstance(rc, Mapping) or not isinstance(rc.get("id"), str):
                continue
            cid = rc["id"]
            raw_circuit_by_id[cid] = rc
            target = rc.get("feedsPanelId") or rc.get("feeds_panel_id")
            if isinstance(target, str) and target:
                feeder_parent_by_panel[target] = (pid, cid)

    solved_circuits_map = solved.get("circuits") if isinstance(solved.get("circuits"), Mapping) else {}
    for cid, sc in solved_circuits_map.items():
        if not isinstance(sc, Mapping):
            continue
        target = sc.get("feeds_panel_id")
        src_pid = sc.get("panel_id")
        if isinstance(target, str) and target and isinstance(src_pid, str) and src_pid:
            feeder_parent_by_panel[target] = (src_pid, cid)

    panel_order: list[str] = []
    if isinstance(solved.get("panel_order"), list) and solved["panel_order"]:
        panel_order = [str(x) for x in solved["panel_order"]]
    else:
        panel_order = list(raw_panel_by_id.keys())

    # Warnings grouped by panel_id
    all_warnings = solved.get("warnings") if isinstance(solved.get("warnings"), list) else []
    warnings_by_panel: dict[str, list[dict[str, Any]]] = {}
    for w in all_warnings:
        if not isinstance(w, Mapping):
            continue
        wpid = w.get("panel_id")
        if isinstance(wpid, str) and wpid:
            warnings_by_panel.setdefault(wpid, []).append(
                {
                    "code": str(w.get("code") or ""),
                    "severity": str(w.get("severity") or "warning"),
                    "circuit_id": w.get("circuit_id"),
                    "message": str(w.get("message") or ""),
                }
            )

    supply_study = solved.get("supply_study") if isinstance(solved.get("supply_study"), Mapping) else {}
    service_root_ids = {
        str(sr.get("panel_id"))
        for sr in (supply_study.get("service_roots") or ())
        if isinstance(sr, Mapping) and sr.get("panel_id")
    }

    parent_by_id: dict[str, str | None] = {}
    feeder_cid_by_panel: dict[str, str | None] = {}
    for pid in panel_order:
        if pid in feeder_parent_by_panel:
            par_pid, f_cid = feeder_parent_by_panel[pid]
            parent_by_id[pid] = par_pid
            feeder_cid_by_panel[pid] = f_cid
        else:
            parent_by_id[pid] = None
            feeder_cid_by_panel[pid] = None

    if not service_root_ids:
        service_root_ids = {pid for pid, par in parent_by_id.items() if par is None}

    tree_coords = _assign_tree_coordinates(panel_order, parent_by_id)

    panels_json: list[dict[str, Any]] = []
    feeder_edges: list[dict[str, Any]] = []
    total_circuits = 0

    for pid in panel_order:
        sp = solved_panels_map.get(pid) if isinstance(solved_panels_map.get(pid), Mapping) else {}
        rp = raw_panel_by_id.get(pid, {})
        parent_id = parent_by_id.get(pid)
        feeding_cid = feeder_cid_by_panel.get(pid) or sp.get("fed_by_circuit_id")

        # Bus arrival VD% from feeding circuit
        panel_vd_pct = 0.0
        if feeding_cid and isinstance(solved_circuits_map.get(feeding_cid), Mapping):
            f_vd = solved_circuits_map[feeding_cid].get("voltage_drop")
            if isinstance(f_vd, Mapping):
                panel_vd_pct = float(
                    f_vd.get("cumulative_drop_percent")
                    if f_vd.get("cumulative_drop_percent") is not None
                    else (f_vd.get("drop_percent") or 0.0)
                )

        inc = sp.get("incomer") if isinstance(sp.get("incomer"), Mapping) else {}
        bus = sp.get("busbar") if isinstance(sp.get("busbar"), Mapping) else {}
        pb = sp.get("phase_balance") if isinstance(sp.get("phase_balance"), Mapping) else {}

        floor_idx = sp.get("riser_floor")
        if floor_idx is None:
            floor_idx = rp.get("floorIndex") if "floorIndex" in rp else rp.get("floor_index")

        cids: list[str] = []
        if isinstance(sp.get("circuit_ids"), list):
            cids = [str(c) for c in sp["circuit_ids"]]
        elif isinstance(rp.get("circuits"), list):
            cids = [str(c["id"]) for c in rp["circuits"] if isinstance(c, Mapping) and "id" in c]

        circuits_out: list[dict[str, Any]] = []
        for cid in cids:
            sc = solved_circuits_map.get(cid) if isinstance(solved_circuits_map.get(cid), Mapping) else {}
            rc = raw_circuit_by_id.get(cid, {})

            three_ph = bool(
                sc.get("three_phase")
                if "three_phase" in sc
                else (rc.get("phases") == 3 or rc.get("threePhase", False))
            )
            phases_int = 3 if three_ph else 1
            phase_code = str(sc.get("phase") or ("threePhase" if three_ph else "L1"))
            load_w = float(
                sc.get("load_w")
                if sc.get("load_w") is not None
                else (rc.get("loadW") or rc.get("powerW") or 0.0)
            )
            ib_a = float(
                sc.get("run_current_a")
                if sc.get("run_current_a") is not None
                else (sc.get("design_current_a") or 0.0)
            )
            brk = sc.get("breaker") if isinstance(sc.get("breaker"), Mapping) else {}
            cbl = sc.get("cable") if isinstance(sc.get("cable"), Mapping) else {}
            vd = sc.get("voltage_drop") if isinstance(sc.get("voltage_drop"), Mapping) else {}
            flt = sc.get("fault") if isinstance(sc.get("fault"), Mapping) else None
            rcd = sc.get("rcd") if isinstance(sc.get("rcd"), Mapping) else {}

            breaker_a = float(brk.get("rating_a") or 0.0)
            breaker_cls = str(brk.get("device_class") or "MCB")
            breaker_curve = str(brk.get("curve") or "c").upper()
            cable_mm2 = float(cbl.get("csa_mm2") or 0.0)
            cable_type = str(cbl.get("cable_type") or rc.get("cableType") or "NYY")
            cable_spec = str(cbl.get("cable_spec") or "")
            parallel_runs = int(cbl.get("parallel_runs") or 1)
            cores = int(cbl.get("cores") or (5 if three_ph else 3))
            if not cable_spec and cable_mm2 > 0:
                csa_txt = str(int(cable_mm2)) if cable_mm2 == int(cable_mm2) else f"{cable_mm2:.1f}"
                base_lbl = f"{cable_type} {cores}x{csa_txt} mm2"
                cable_spec = f"{parallel_runs}x({base_lbl})" if parallel_runs > 1 else base_lbl

            length_m = float(
                sc.get("length_m")
                if sc.get("length_m") is not None
                else (rc.get("lengthM") or rc.get("length") or 0.0)
            )
            vd_pct = float(vd.get("drop_percent") or 0.0)
            cum_vd_pct = float(
                vd.get("cumulative_drop_percent")
                if vd.get("cumulative_drop_percent") is not None
                else vd_pct
            )
            ads_ok = bool(flt["ads_ok"]) if isinstance(flt, Mapping) and flt.get("ads_ok") is not None else None
            mep_src = (
                sc.get("source_equipment_id")
                or rc.get("sourceEquipmentId")
                or rc.get("mepLoadSource")
            )
            feeds_target = sc.get("feeds_panel_id") or rc.get("feedsPanelId")
            load_kind = str(sc.get("load_kind") or rc.get("loadKind") or ("feeder" if feeds_target else "general"))
            life_safety = bool(sc.get("life_safety", rc.get("lifeSafety", False)))

            c_item = {
                "id": cid,
                "name": str(sc.get("name") or rc.get("name") or cid),
                "load_kind": load_kind,
                "feeds_panel_id": feeds_target,
                "phases": phases_int,
                "phase_code": phase_code,
                "kw": round(load_w / 1000.0, 3),
                "ib_a": round(ib_a, 2),
                "breaker_a": breaker_a,
                "breaker_class": breaker_cls,
                "breaker_curve": breaker_curve,
                "breaker_ka": brk.get("breaking_ka"),
                "cable_mm2": cable_mm2,
                "cable_type": cable_type,
                "cable_label": cable_spec,
                "parallel_runs": parallel_runs,
                "length_m": round(length_m, 2),
                "vd_pct": round(vd_pct, 2),
                "cumulative_vd_pct": round(cum_vd_pct, 2),
                "vd_within_limit": bool(vd.get("within_limit", True)),
                "ads_ok": ads_ok,
                "fault_ka": round(float(flt["fault_ka"]), 2) if isinstance(flt, Mapping) and flt.get("fault_ka") is not None else None,
                "rcd_ma": int(rcd["rating_ma"]) if rcd.get("required") and rcd.get("rating_ma") else None,
                "life_safety": life_safety,
                "mep_source": mep_src,
            }
            circuits_out.append(c_item)
            total_circuits += 1

            if isinstance(feeds_target, str) and feeds_target:
                feeder_edges.append(
                    {
                        "id": f"edge_{pid}_{feeds_target}_{cid}",
                        "kind": "feeder",
                        "from_id": pid,
                        "to_id": feeds_target,
                        "circuit_id": cid,
                        "label": c_item["cable_label"] or c_item["name"],
                        "breaker_a": breaker_a,
                        "breaker_class": breaker_cls,
                        "cable_mm2": cable_mm2,
                        "cable_type": cable_type,
                        "length_m": round(length_m, 2),
                        "vd_pct": round(vd_pct, 2),
                        "life_safety": life_safety,
                    }
                )

        depth, x_norm, y_norm = tree_coords.get(pid, (0, 0.5, 0.5))
        demand_va = float(sp.get("demand_va") or 0.0)
        demand_w = float(sp.get("demand_w") or 0.0)
        connected_w = float(sp.get("connected_w") or 0.0)
        fault_ka = sp.get("prospective_fault_ka")
        p_name = str(sp.get("name") or rp.get("name") or pid)
        p_tag = sp.get("tag") or rp.get("tag") or p_name

        panels_json.append(
            {
                "id": pid,
                "name": p_name,
                "tag": str(p_tag),
                "floor_index": int(floor_idx) if isinstance(floor_idx, (int, float)) else None,
                "parent_id": parent_id,
                "fed_by_circuit_id": feeding_cid,
                "service_entrance": pid in service_root_ids,
                "essential": bool(sp.get("essential", rp.get("essential", False))),
                "ups_backed": bool(rp.get("upsBacked", rp.get("ups_backed", False))),
                "system": str(sp.get("system") or rp.get("system") or "threePhase"),
                "voltage_v": float(sp.get("voltage_v") or rp.get("voltage") or 400.0),
                "incomer_a": float(inc.get("rating_a") or 0.0),
                "incomer_class": str(inc.get("device_class") or "MCCB"),
                "incomer_poles": int(inc.get("poles") or 3),
                "incomer_ka": inc.get("breaking_ka"),
                "busbar_csa_mm2": float(bus.get("csa_mm2") or 0.0),
                "connected_kw": round(connected_w / 1000.0, 2),
                "demand_kw": round(demand_w / 1000.0, 2),
                "demand_kva": round(demand_va / 1000.0, 2),
                "demand_current_a": round(float(sp.get("demand_current_a") or 0.0), 1),
                "fault_ka": round(float(fault_ka), 2) if isinstance(fault_ka, (int, float)) else None,
                "vd_pct": round(panel_vd_pct, 2),
                "phase_imbalance_pct": round(float(pb.get("imbalance_percent") or 0.0), 1),
                "depth": depth,
                "x_norm": x_norm,
                "y_norm": y_norm,
                "warnings": warnings_by_panel.get(pid, []),
                "circuits": circuits_out,
            }
        )

    # Build sources block: {utility, transformer, genset, transfer_switch}
    sys_supply = (
        supply_study.get("system_supply")
        if isinstance(supply_study.get("system_supply"), Mapping)
        else {}
    )
    supply_design = (
        supply_study.get("supply_design")
        if isinstance(supply_study.get("supply_design"), Mapping)
        else {}
    )
    earthing_info = (
        supply_study.get("earthing")
        if isinstance(supply_study.get("earthing"), Mapping)
        else {}
    )
    pf_info = (
        supply_study.get("power_factor")
        if isinstance(supply_study.get("power_factor"), Mapping)
        else {}
    )
    mv_prot = solved.get("mv_protection") if isinstance(solved.get("mv_protection"), Mapping) else None
    genset_solved = solved.get("genset") if isinstance(solved.get("genset"), Mapping) else None
    raw_sources = raw_proj.get("sources") if isinstance(raw_proj.get("sources"), Mapping) else {}
    raw_gen = raw_sources.get("generator") if isinstance(raw_sources.get("generator"), Mapping) else None

    supply_kind = str(raw_proj.get("supplyKind") or "pln")
    supply_level = str(supply_design.get("level") or ("mv" if raw_proj.get("transformerKva") else "lv"))
    lv_volts = float(supply_design.get("lv_voltage_v") or sys_supply.get("voltage_v") or 400.0)
    mv_volts = supply_design.get("mv_voltage_v")
    origin_fault_ka = supply_study.get("origin_fault_ka")

    utility_source: dict[str, Any] = {
        "id": "src_utility",
        "kind": supply_kind,
        "label": "PLN MV 20 kV" if supply_level == "mv" else f"PLN LV {int(lv_volts)} V",
        "level": supply_level,
        "system": str(sys_supply.get("system") or "threePhase"),
        "lv_voltage_v": lv_volts,
        "mv_voltage_v": float(mv_volts) if isinstance(mv_volts, (int, float)) else None,
        "declared_capacity_va": raw_proj.get("supplyCapacityVa"),
        "recommended_daya_va": supply_study.get("recommended_daya_va"),
        "origin_fault_ka": round(float(origin_fault_ka), 2) if isinstance(origin_fault_ka, (int, float)) else None,
        "origin_fault_basis": supply_study.get("origin_fault_basis"),
        "x_norm": 0.35,
        "y_norm": 0.05,
    }

    tx_kva = supply_design.get("transformer_kva")
    if tx_kva is None and raw_proj.get("transformerKva"):
        tx_kva = float(raw_proj["transformerKva"]) / 1000.0 if float(raw_proj["transformerKva"]) > 5000 else float(raw_proj["transformerKva"])

    transformer_source: dict[str, Any] | None = None
    if supply_level == "mv" or (isinstance(tx_kva, (int, float)) and tx_kva > 0):
        transformer_source = {
            "id": "src_transformer",
            "kva": float(tx_kva) if isinstance(tx_kva, (int, float)) else None,
            "units": int(supply_design.get("units") or 1),
            "dual_transformer": bool(raw_proj.get("dualTransformer", False)),
            "impedance_pct": supply_design.get("impedance_pct"),
            "primary_flc_a": supply_design.get("primary_flc_a"),
            "secondary_flc_a": supply_design.get("secondary_flc_a"),
            "mv_protection": mv_prot.get("device") if isinstance(mv_prot, Mapping) else None,
            "mv_protection_detail": dict(mv_prot) if isinstance(mv_prot, Mapping) else None,
            "x_norm": 0.35,
            "y_norm": 0.14,
        }

    genset_source: dict[str, Any] | None = None
    transfer_switch_source: dict[str, Any] | None = None
    if genset_solved is not None or raw_gen is not None:
        gs = genset_solved or {}
        rg = raw_gen or {}
        ol_sizing = gs.get("one_line_sizing") if isinstance(gs.get("one_line_sizing"), Mapping) else {}
        unf_sizing = gs.get("unforced_sizing") if isinstance(gs.get("unforced_sizing"), Mapping) else {}
        g_start = gs.get("genset_start") if isinstance(gs.get("genset_start"), Mapping) else {}
        step_ld = gs.get("step_load") if isinstance(gs.get("step_load"), Mapping) else {}

        raw_kva_va = rg.get("kva")
        declared_kva = gs.get("declared_kva")
        if declared_kva is None and isinstance(raw_kva_va, (int, float)):
            declared_kva = float(raw_kva_va) / 1000.0 if float(raw_kva_va) > 5000 else float(raw_kva_va)
        rating_kva = ol_sizing.get("rating_kva") or declared_kva or unf_sizing.get("rating_kva")
        transfer_mode = str(gs.get("transfer") or rg.get("transfer") or "ats").lower()
        backed_ids = list(gs.get("backed_panel_ids") or [p["id"] for p in panels_json if p["essential"]])
        if not backed_ids and panels_json:
            backed_ids = [p["id"] for p in panels_json if p["service_entrance"]]

        genset_source = {
            "id": "src_genset",
            "rating_kva": round(float(rating_kva), 1) if isinstance(rating_kva, (int, float)) else None,
            "declared_kva": round(float(declared_kva), 1) if isinstance(declared_kva, (int, float)) else None,
            "units": int(gs.get("units") or ol_sizing.get("units") or rg.get("units") or 1),
            "mode": str(gs.get("mode") or rg.get("mode") or "standby"),
            "governing": ol_sizing.get("governing"),
            "backed_panel_ids": backed_ids,
            "backup_fraction": gs.get("effective_backup_fraction"),
            "start_dip_pct": round(float(g_start["estimated_dip_pct"]), 1) if g_start.get("estimated_dip_pct") is not None else None,
            "step_load_ok": (not bool(step_ld["exceeded"])) if "exceeded" in step_ld else None,
            "x_norm": 0.68,
            "y_norm": 0.05,
        }
        ts_label = "COS" if transfer_mode in ("manual", "cos") else "ATS"
        transfer_switch_source = {
            "id": "src_transfer_switch",
            "kind": transfer_mode,
            "label": ts_label,
            "backed_panel_ids": backed_ids,
            "interlock": "mechanical + electrical",
            "x_norm": 0.68,
            "y_norm": 0.14,
        }

    # Build source -> root edges + panel feeder edges
    source_edges: list[dict[str, Any]] = []
    root_pids = [p["id"] for p in panels_json if p["service_entrance"]]
    if transformer_source is not None:
        source_edges.append(
            {
                "id": "edge_utility_transformer",
                "kind": "source",
                "from_id": "src_utility",
                "to_id": "src_transformer",
                "label": transformer_source.get("mv_protection") or "20 kV MV",
            }
        )
        upstream_normal = "src_transformer"
    else:
        upstream_normal = "src_utility"

    for rpid in root_pids:
        source_edges.append(
            {
                "id": f"edge_{upstream_normal}_{rpid}",
                "kind": "source",
                "from_id": upstream_normal,
                "to_id": rpid,
                "label": "Main incoming",
            }
        )

    if genset_source is not None and transfer_switch_source is not None:
        source_edges.append(
            {
                "id": "edge_genset_transfer",
                "kind": "standby_source",
                "from_id": "src_genset",
                "to_id": "src_transfer_switch",
                "label": f"{genset_source.get('rating_kva') or ''} kVA".strip(),
            }
        )
        for bpid in transfer_switch_source["backed_panel_ids"]:
            source_edges.append(
                {
                    "id": f"edge_transfer_{bpid}",
                    "kind": "standby_source",
                    "from_id": "src_transfer_switch",
                    "to_id": bpid,
                    "label": transfer_switch_source["label"],
                }
            )

    edges_json = source_edges + feeder_edges

    connected_w_total = float(sys_supply.get("connected_w") or sum(p["connected_kw"] * 1000.0 for p in panels_json if p["service_entrance"]))
    demand_w_total = float(sys_supply.get("demand_w") or sum(p["demand_kw"] * 1000.0 for p in panels_json if p["service_entrance"]))
    demand_va_total = float(sys_supply.get("demand_va") or sum(p["demand_kva"] * 1000.0 for p in panels_json if p["service_entrance"]))
    error_count = sum(1 for w in all_warnings if isinstance(w, Mapping) and w.get("severity") == "error")

    summary_json = {
        "panel_count": len(panels_json),
        "circuit_count": total_circuits,
        "feeder_count": len(feeder_edges),
        "connected_kw": round(connected_w_total / 1000.0, 2),
        "demand_kw": round(demand_w_total / 1000.0, 2),
        "demand_kva": round(demand_va_total / 1000.0, 2),
        "supply_level": supply_level,
        "system": str(sys_supply.get("system") or "threePhase"),
        "voltage_v": lv_volts,
        "earthing_system": earthing_info.get("system") or raw_proj.get("earthingSystem"),
        "origin_fault_ka": utility_source["origin_fault_ka"],
        "power_factor": pf_info.get("existing_pf"),
        "recommended_cap_bank_kvar": pf_info.get("bank_kvar"),
        "warning_count": len(all_warnings),
        "error_count": error_count,
    }

    return {
        "sources": {
            "utility": utility_source,
            "transformer": transformer_source,
            "genset": genset_source,
            "transfer_switch": transfer_switch_source,
        },
        "panels": panels_json,
        "edges": edges_json,
        "summary": summary_json,
    }


export_camel_aliases(globals())
