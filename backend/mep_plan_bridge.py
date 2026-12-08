"""Plan-to-MEP Local Extraction Bridge (`backend/mep_plan_bridge.py`).

Wires OpenTakeoff's local open-source drawing readers (``linear_networks.py``,
``grids.py``, ``riser_diagrams.py``, and local ``annotations.json`` count markers)
into reviewable **pencil MEP proposals** (``reviewed: False`` metadata on
proposed nodes, edges, grid lines, building-level hints, and electrical panel
circuits in ``mep_model.json``).

Safety & Idempotency Rules:
  1. Manual MEP items (anything without ``origin.method == "mep_plan_bridge"``)
     and accepted proposals (``reviewed is True``) are NEVER overwritten or
     removed.
  2. Re-running a bridge function with ``replace=True`` replaces only its own
     unreviewed (``reviewed is False``) proposals from the same source & sheet,
     producing deterministic IDs so repeated runs are idempotent.
  3. Local-first & honest free/paid boundary: ``propose_runs_from_linear_networks``,
     ``propose_grids_from_sheet``, ``propose_risers_from_diagram``, and local
     ``annotations.json`` device extraction run 100% offline/free via open-source
     readers. Optional indexed schedule reading uses ``plan_reading.require()``
     only when explicitly requested (never silently degrading a paid feature).
"""
from __future__ import annotations

import copy
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import mep_api
import mep_estimating_bridge as bridge
import page_tools
import store
from mep_engine.geometry.building import BuildingLevels, Floor
from mep_engine.geometry.structural_grid import (
    GridFamily,
    GridLine,
    canonical_grid_label,
    next_grid_label,
)
from mep_engine.network.network import EdgeKind, NodeComponent, NodeRole, ServiceType
from mep_engine.units import Length
from project_lock import project_write_lock

BRIDGE_METHOD = "mep_plan_bridge"
PX_PER_PT = 2.0

# Canonical linear-network system label -> iSystem ServiceType value
LINEAR_SYSTEM_MAP: dict[str, str] = {
    "CW": ServiceType.coldWater.value,
    "DCW": ServiceType.coldWater.value,
    "COLDWATER": ServiceType.coldWater.value,
    "HW": ServiceType.hotWater.value,
    "DHW": ServiceType.hotWater.value,
    "HWR": ServiceType.hotWater.value,
    "HWC": ServiceType.hotWater.value,
    "HWS": ServiceType.hotWater.value,
    "HOTWATER": ServiceType.hotWater.value,
    "SAN": ServiceType.drainage.value,
    "SS": ServiceType.drainage.value,
    "W": ServiceType.drainage.value,
    "SANITARY": ServiceType.drainage.value,
    "WASTE": ServiceType.drainage.value,
    "SOIL": ServiceType.drainage.value,
    "V": ServiceType.vent.value,
    "VTR": ServiceType.vent.value,
    "VENT": ServiceType.vent.value,
    "ST": ServiceType.rainwater.value,
    "SD": ServiceType.rainwater.value,
    "RL": ServiceType.rainwater.value,
    "STORM": ServiceType.rainwater.value,
    "STORMWATER": ServiceType.rainwater.value,
    "RAINWATER": ServiceType.rainwater.value,
    "SA": ServiceType.duct.value,
    "SUPPLYAIR": ServiceType.duct.value,
    "RA": ServiceType.returnAir.value,
    "RETURNAIR": ServiceType.returnAir.value,
    "EA": ServiceType.exhaust.value,
    "KEX": ServiceType.exhaust.value,
    "GEX": ServiceType.exhaust.value,
    "EXHAUST": ServiceType.exhaust.value,
    "EXHAUSTAIR": ServiceType.exhaust.value,
    "SP": ServiceType.fireSprinkler.value,
    "FP": ServiceType.fireSprinkler.value,
    "FS": ServiceType.fireSprinkler.value,
    "SPRINKLER": ServiceType.fireSprinkler.value,
    "FH": ServiceType.fireHydrant.value,
    "HYDRANT": ServiceType.fireHydrant.value,
}

_VALID_SERVICES: frozenset[str] = frozenset(s.value for s in ServiceType)

_ELECTRICAL_DEVICE_HINTS: tuple[tuple[tuple[str, ...], dict[str, Any]], ...] = (
    (("panel", "switchboard", "mdp", "subpanel", "db"), {"kind": "panel", "watts": 0.0}),
    (("receptacle", "outlet", "duplex", "gfci", "socket", "plug"), {"kind": "receptacle", "watts": 180.0, "load_kind": "socket"}),
    (("light", "luminaire", "troffer", "sconce", "downlight", "fixture"), {"kind": "lighting", "watts": 60.0, "load_kind": "lighting"}),
    (("switch", "dimmer", "occupancy"), {"kind": "switch", "watts": 0.0, "load_kind": "lighting"}),
    (("motor", "pump", "fan", "ahu", "fcu", "chiller"), {"kind": "motor", "watts": 1500.0, "load_kind": "motor"}),
    (("water heater", "heater"), {"kind": "heater", "watts": 2000.0, "load_kind": "heating"}),
)


def map_linear_system(label: str | None) -> str | None:
    """Map a drawing system abbreviation (CW, DCW, HW, SAN, V, ST, SA, RA, EA, SP, FH, ...) to ServiceType."""
    if not label:
        return None
    raw = str(label).strip()
    if raw in _VALID_SERVICES:
        return raw
    # Strip riser uncertainty suffixes like "water? (dashed)"
    if "?" in raw:
        head = raw.split("?", 1)[0].strip().upper()
        if head == "WATER":
            return ServiceType.coldWater.value
    cleaned = re.sub(r"[^A-Z0-9]", "", raw.upper())
    if cleaned in LINEAR_SYSTEM_MAP:
        return LINEAR_SYSTEM_MAP[cleaned]
    for tok in re.split(r"[^A-Z0-9]+", raw.upper()):
        if tok in LINEAR_SYSTEM_MAP:
            return LINEAR_SYSTEM_MAP[tok]
    return None


def _safe_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw)).strip("_") or "item"


def _is_bridge_pencil(item: Mapping[str, Any], *, source: str | None = None, sheet_id: str | None = None) -> bool:
    if not isinstance(item, Mapping):
        return False
    if item.get("reviewed") is not False:
        return False
    origin = item.get("origin")
    if not isinstance(origin, Mapping) or origin.get("method") != BRIDGE_METHOD:
        return False
    if source is not None and origin.get("source") != source:
        return False
    if sheet_id is not None and origin.get("sheet_id") is not None:
        if page_tools.parse_key(str(origin["sheet_id"])) != page_tools.parse_key(sheet_id):
            return False
    return True


def resolve_sheet_pdf(project_id: str, sheet_id: str) -> tuple[Path, int, str]:
    """Return ``(pdf_path, zero_based_page_no, canonical_sheet_id)`` for a project sheet."""
    name, one_based = page_tools.parse_key(sheet_id)
    page_no = max(0, one_based - 1)
    root = (store.PROJECTS_DIR / project_id / "source").resolve()
    path = (root / Path(name).name).resolve()
    if path.parent != root or not path.is_file():
        raise FileNotFoundError(f"source sheet missing: {name}")
    return path, page_no, sheet_id


def _sheet_floor_index(mechx: Mapping[str, Any], sheet_id: str, explicit_floor: int | None = None) -> int:
    if explicit_floor is not None:
        return int(explicit_floor)
    sf = mechx.get("sheetFloors") or {}
    if sheet_id in sf:
        return int(sf[sheet_id])
    target_key = page_tools.parse_key(sheet_id)
    for k, v in sf.items():
        if page_tools.parse_key(str(k)) == target_key:
            return int(v)
    return 0


def _sheet_size_px(project_id: str, sheet_id: str, mechx: Mapping[str, Any]) -> tuple[float, float]:
    got = mep_api._sheet_px(project_id, sheet_id)
    if got is not None:
        return got
    target_key = page_tools.parse_key(sheet_id)
    for s in mechx.get("sheets") or []:
        if isinstance(s, Mapping) and s.get("id") and page_tools.parse_key(str(s["id"])) == target_key:
            w, h = float(s.get("w") or 0), float(s.get("h") or 0)
            if w > 0 and h > 0:
                return w, h
    return 2384.0, 1684.0


def _load_model_unlocked(project_id: str) -> tuple[dict[str, Any], int, dict[str, Any]]:
    ann = bridge.read_project_annotations(project_id)
    rec = mep_api._read_model(project_id)
    if rec is None:
        if store.get_project(project_id) is None:
            raise FileNotFoundError(f"project not found: {project_id}")
        return mep_api._default_mechx(project_id, ann), 0, ann
    return copy.deepcopy(rec["mechx"]), int(rec["rev"]), ann


def _save_model_locked(
    project_id: str,
    mechx: dict[str, Any],
    ann: Mapping[str, Any],
    *,
    expected_rev: int | None = None,
    current_rev: int = 0,
) -> dict[str, Any]:
    prev = mep_api._read_model(project_id)
    if expected_rev is not None:
        if prev is None:
            if int(expected_rev) != 0:
                raise ValueError(f"mep_model_conflict: expected rev {expected_rev}, found 0")
        else:
            mep_api._check_rev(prev, expected_rev)
    mep_api._validate_mechx(mep_api.effective_mechx(project_id, mechx, ann))
    next_rev = (prev["rev"] if prev is not None else current_rev) + 1
    return mep_api._write_model(project_id, mechx, next_rev)


def _merge_pencil_list(
    existing: Sequence[Mapping[str, Any]],
    proposed: Sequence[dict[str, Any]],
    *,
    source: str,
    sheet_id: str | None = None,
    replace: bool = True,
) -> list[dict[str, Any]]:
    """Merge ``proposed`` items into ``existing`` without touching manual or accepted items."""
    kept: list[dict[str, Any]] = []
    protected_ids: set[str] = set()
    for item in existing:
        if not isinstance(item, Mapping):
            continue
        if replace and _is_bridge_pencil(item, source=source, sheet_id=sheet_id):
            continue
        item_copy = copy.deepcopy(dict(item))
        kept.append(item_copy)
        if item_copy.get("id"):
            protected_ids.add(str(item_copy["id"]))

    by_id: dict[str, int] = {str(it["id"]): idx for idx, it in enumerate(kept) if it.get("id")}
    for p in proposed:
        pid = str(p["id"])
        if pid in protected_ids:
            # Never overwrite a manual or accepted item that shares an ID
            continue
        if pid in by_id:
            kept[by_id[pid]] = copy.deepcopy(p)
        else:
            by_id[pid] = len(kept)
            kept.append(copy.deepcopy(p))
    return kept


def _extract_network_runs(net: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Extract straight-leg polylines from a ``linear_networks`` network dict."""
    import linear_networks as ln

    edges = list(net.get("edges") or [])
    nodes = list(net.get("nodes") or [])
    if not nodes or not edges:
        return []
    try:
        runs = ln.runs(dict(net))
        if runs:
            return runs
    except Exception:  # noqa: BLE001 - fall back to raw non-detail edges
        pass

    detail = set(net.get("detail_edges") or ())
    edge_systems = list(net.get("edge_system") or [None] * len(edges))
    edge_sizes = list(net.get("edge_size") or ["unsized"] * len(edges))
    out: list[dict[str, Any]] = []
    for k, edge in enumerate(edges):
        if k in detail or len(edge) < 2:
            continue
        u, v = int(edge[0]), int(edge[1])
        if u == v or u >= len(nodes) or v >= len(nodes):
            continue
        length_pt = float(edge[2]) if len(edge) > 2 else math.hypot(
            nodes[v][0] - nodes[u][0], nodes[v][1] - nodes[u][1]
        )
        if length_pt <= 0:
            continue
        out.append({
            "points": [nodes[u], nodes[v]],
            "length_pt": length_pt,
            "size": edge_sizes[k] if k < len(edge_sizes) else "unsized",
            **({"system": edge_systems[k]} if k < len(edge_systems) and edge_systems[k] else {}),
        })
    return out


def propose_runs_from_linear_networks(
    project_id: str,
    sheet_id: str,
    *,
    floor_index: int | None = None,
    system_filter: Sequence[str] | None = None,
    min_pt: float = 24.0,
    replace: bool = True,
    expected_rev: int | None = None,
    cache_dir: Path | None = None,
    persist: bool = True,
    networks_result: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read ``linear_networks.sheet_networks`` and stage reviewable pencil NetNodes/NetEdges."""
    import linear_networks as ln

    if networks_result is None:
        pdf_path, page_no, _ = resolve_sheet_pdf(project_id, sheet_id)
        networks_result = ln.sheet_networks(pdf_path, page_no, cache_dir=cache_dir)

    nets = list(networks_result.get("networks") or [])
    allowed_services: set[str] | None = None
    if system_filter:
        allowed_services = set()
        for s in system_filter:
            mapped = map_linear_system(s)
            allowed_services.add(mapped or str(s))

    def _apply(mechx: dict[str, Any], ann: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        fl_idx = _sheet_floor_index(mechx, sheet_id, floor_index)
        mechx.setdefault("sheetFloors", {}).setdefault(sheet_id, fl_idx)
        safe_sid = _safe_id(sheet_id)

        proposed_nodes: list[dict[str, Any]] = []
        proposed_edges: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        services_detected: set[str] = set()

        for net in nets:
            net_id = net.get("id", len(proposed_edges) + 1)
            if net.get("not_trade"):
                skipped.append({"network_id": net_id, "reason": str(net["not_trade"])})
                continue

            raw_sys = net.get("system")
            if not raw_sys:
                for lb in net.get("labels") or ():
                    if isinstance(lb, Mapping) and lb.get("system") and not lb.get("note"):
                        raw_sys = lb["system"]
                        break
            default_service = map_linear_system(raw_sys)
            runs = _extract_network_runs(net)
            if not runs:
                skipped.append({"network_id": net_id, "reason": "no measurable runs"})
                continue

            # Snap endpoints within 1.0 px inside the same (network, service) so branches share nodes
            point_node_map: dict[tuple[str, int, int], str] = {}
            node_seq = 0
            edge_seq = 0

            def _node_for(svc: str, pt_x: float, pt_y: float) -> str:
                nonlocal node_seq
                px_x = round(float(pt_x) * PX_PER_PT, 2)
                px_y = round(float(pt_y) * PX_PER_PT, 2)
                key = (svc, int(round(px_x)), int(round(px_y)))
                if key in point_node_map:
                    return point_node_map[key]
                node_seq += 1
                nid = f"pb_ln_{safe_sid}_{net_id}_n{node_seq}"
                point_node_map[key] = nid
                proposed_nodes.append({
                    "id": nid,
                    "sheetId": sheet_id,
                    "x": px_x,
                    "y": px_y,
                    "floor": fl_idx,
                    "role": NodeRole.main.name,
                    "reviewed": False,
                    "origin": {
                        "method": BRIDGE_METHOD,
                        "source": "linear_networks",
                        "sheet_id": sheet_id,
                        "network_id": net_id,
                        "system_label": raw_sys or svc,
                        "reviewed": False,
                    },
                })
                return nid

            net_edges_added = 0
            for run in runs:
                if float(run.get("length_pt") or 0.0) < min_pt and not raw_sys and not run.get("system"):
                    continue
                svc = map_linear_system(run.get("system")) or default_service
                if not svc:
                    continue
                if allowed_services is not None and svc not in allowed_services:
                    continue
                pts = list(run.get("points") or [])
                if len(pts) < 2:
                    continue
                services_detected.add(svc)
                nids = [_node_for(svc, p[0], p[1]) for p in pts]
                for a_nid, b_nid in zip(nids, nids[1:]):
                    if a_nid == b_nid:
                        continue
                    edge_seq += 1
                    eid = f"pb_ln_{safe_sid}_{net_id}_e{edge_seq}"
                    proposed_edges.append({
                        "id": eid,
                        "from": a_nid,
                        "to": b_nid,
                        "service": svc,
                        "kind": EdgeKind.run.name,
                        "reviewed": False,
                        "origin": {
                            "method": BRIDGE_METHOD,
                            "source": "linear_networks",
                            "sheet_id": sheet_id,
                            "network_id": net_id,
                            "system_label": run.get("system") or raw_sys or svc,
                            "detected_size": run.get("size"),
                            "reviewed": False,
                        },
                    })
                    net_edges_added += 1

            if net_edges_added == 0:
                skipped.append({
                    "network_id": net_id,
                    "reason": f"unmapped or filtered system ({raw_sys!r})",
                })

        net_block = mechx.setdefault("network", {"nodes": [], "edges": []})
        net_block["nodes"] = _merge_pencil_list(
            net_block.get("nodes") or [],
            proposed_nodes,
            source="linear_networks",
            sheet_id=sheet_id,
            replace=replace,
        )
        net_block["edges"] = _merge_pencil_list(
            net_block.get("edges") or [],
            proposed_edges,
            source="linear_networks",
            sheet_id=sheet_id,
            replace=replace,
        )
        report = {
            "project_id": project_id,
            "sheet_id": sheet_id,
            "floor_index": fl_idx,
            "proposed_nodes": len(proposed_nodes),
            "proposed_edges": len(proposed_edges),
            "services_detected": sorted(services_detected),
            "skipped_networks": skipped[:40],
            "reviewed": False,
            "source_mode": "local_linear_networks",
        }
        return mechx, report

    if not persist:
        mechx, rev, ann = _load_model_unlocked(project_id)
        updated, report = _apply(mechx, ann)
        report["rev"] = rev
        report["mechx"] = updated
        return report

    with project_write_lock(project_id):
        mechx, cur_rev, ann = _load_model_unlocked(project_id)
        updated, report = _apply(mechx, ann)
        saved = _save_model_locked(project_id, updated, ann, expected_rev=expected_rev, current_rev=cur_rev)
        report["rev"] = saved["rev"]
        return report


def propose_grids_from_sheet(
    project_id: str,
    sheet_id: str,
    *,
    include_unlabelled: bool = False,
    replace: bool = True,
    expected_rev: int | None = None,
    persist: bool = True,
    detected_grids: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Read column grid bubbles/axes via ``grids.py`` and normalize into ``GridLine`` pencil proposals."""
    import grids
    import pdfdoc
    from mep_engine.geometry.structural_grid import normalized_grid

    raw_grids: list[dict[str, Any]] = []
    if detected_grids is not None:
        raw_grids = [dict(g) for g in detected_grids]
    else:
        pdf_path, page_no, _ = resolve_sheet_pdf(project_id, sheet_id)
        doc = pdfdoc.open_pdf(str(pdf_path))
        try:
            page = doc[page_no]
            rot = int(getattr(page, "rotation", 0) or 0) % 360
            rm = page.rotation_matrix if rot else None
            for g in grids.read_grids(page, keep_bubbles=True):
                axis = str(g.get("axis") or "")
                pos_pt = float(g.get("pos") or 0.0)
                ext = g.get("ext") or (0.0, 0.0)
                mid_along = (float(ext[0]) + float(ext[1])) * 0.5
                if rm is not None:
                    pt = pdfdoc.Point(pos_pt, mid_along) * rm if axis == "v" else pdfdoc.Point(mid_along, pos_pt) * rm
                    vis_axis = ("h" if axis == "v" else "v") if rot in (90, 270) else axis
                    vis_pos = float(pt.x if vis_axis == "v" else pt.y)
                else:
                    vis_axis = axis
                    vis_pos = pos_pt
                raw_grids.append({**g, "axis": vis_axis, "pos_px": vis_pos * PX_PER_PT})
        finally:
            doc.close()

    def _apply(mechx: dict[str, Any], ann: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        w_px, h_px = _sheet_size_px(project_id, sheet_id, mechx)
        safe_sid = _safe_id(sheet_id)
        candidates: list[GridLine] = []
        meta_by_id: dict[str, dict[str, Any]] = {}

        used_labels: dict[GridFamily, set[str]] = {GridFamily.column: set(), GridFamily.row: set()}
        for g in raw_grids:
            lbl = g.get("label")
            if isinstance(lbl, str):
                canon = canonical_grid_label(lbl)
                if canon:
                    fam = GridFamily.column if g.get("axis") == "v" else GridFamily.row
                    used_labels[fam].add(canon)

        for idx, g in enumerate(raw_grids, 1):
            ax = str(g.get("axis") or "")
            if ax not in ("v", "h"):
                continue
            fam = GridFamily.column if ax == "v" else GridFamily.row
            pos_px = float(g["pos_px"]) if "pos_px" in g else float(g.get("pos") or 0.0) * PX_PER_PT
            raw_lbl = g.get("label")
            inferred = False
            if raw_lbl is None:
                if not include_unlabelled:
                    continue
                raw_lbl = next_grid_label(used_labels[fam], fam)
                if raw_lbl is None:
                    continue
                used_labels[fam].add(raw_lbl)
                inferred = True
            canon = canonical_grid_label(str(raw_lbl))
            if canon is None:
                continue
            gid = f"pb_grid_{safe_sid}_{'col' if fam == GridFamily.column else 'row'}_{idx}"
            gl = GridLine(id=gid, sheet_id=sheet_id, family=fam, position=round(pos_px, 2), label=canon)
            candidates.append(gl)
            meta_by_id[gid] = {
                "confidence": g.get("confidence"),
                "label_inferred": inferred,
            }

        norm = normalized_grid(candidates, sheet_id, sheet_width_px=w_px, sheet_height_px=h_px)
        proposed_grids: list[dict[str, Any]] = []
        for gl in norm.lines:
            meta = meta_by_id.get(gl.id) or {}
            proposed_grids.append({
                "id": gl.id,
                "sheetId": gl.sheet_id,
                "axis": "col" if gl.family == GridFamily.column else "row",
                "pos": gl.position,
                "label": gl.label,
                "reviewed": False,
                "origin": {
                    "method": BRIDGE_METHOD,
                    "source": "grids",
                    "sheet_id": sheet_id,
                    "confidence": meta.get("confidence"),
                    "label_inferred": bool(meta.get("label_inferred")),
                    "reviewed": False,
                },
            })

        mechx["gridLines"] = _merge_pencil_list(
            mechx.get("gridLines") or [],
            proposed_grids,
            source="grids",
            sheet_id=sheet_id,
            replace=replace,
        )
        report = {
            "project_id": project_id,
            "sheet_id": sheet_id,
            "proposed_grids": len(proposed_grids),
            "columns": len(norm.columns),
            "rows": len(norm.rows),
            "dropped": norm.dropped,
            "grids": [{"label": g["label"], "axis": g["axis"], "pos": g["pos"]} for g in proposed_grids],
            "reviewed": False,
            "source_mode": "local_grids",
        }
        return mechx, report

    if not persist:
        mechx, rev, ann = _load_model_unlocked(project_id)
        updated, report = _apply(mechx, ann)
        report["rev"] = rev
        report["mechx"] = updated
        return report

    with project_write_lock(project_id):
        mechx, cur_rev, ann = _load_model_unlocked(project_id)
        updated, report = _apply(mechx, ann)
        saved = _save_model_locked(project_id, updated, ann, expected_rev=expected_rev, current_rev=cur_rev)
        report["rev"] = saved["rev"]
        return report


def _level_sort_key(level_key: str) -> tuple[int, int]:
    k = str(level_key).strip().upper()
    if k == "ROOF":
        return (2, 0)
    if k.startswith("L") and k[1:].isdigit():
        return (1, int(k[1:]))
    if k in ("B1", "BASEMENT"):
        return (0, -1)
    return (1, 0)


def _display_level_name(level_key: str) -> str:
    k = str(level_key).strip().upper()
    if k == "L0":
        return "B1"
    if k == "ROOF":
        return "Roof"
    return k


def propose_risers_from_diagram(
    project_id: str,
    sheet_id: str,
    *,
    target_sheet_id: str | None = None,
    default_floor_height_m: float = 3.5,
    apply_level_hints: bool = False,
    replace: bool = True,
    expected_rev: int | None = None,
    persist: bool = True,
    diagrams_result: Sequence[Mapping[str, Any]] | None = None,
    storey_heights_ft: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Read ``riser_diagrams.py`` vertical stacks & storey crossings -> BuildingLevels hints + EdgeKind.riser links."""
    import linear_networks as ln
    import riser_diagrams as rd

    if diagrams_result is None:
        pdf_path, page_no, _ = resolve_sheet_pdf(project_id, sheet_id)
        page = ln.read_page(pdf_path, page_no)
        storey_heights_ft = rd.floor_heights(ln.set_levels(pdf_path))
        diagrams_result = rd.read(
            page,
            storey_heights_ft,
            rd.set_linetypes(pdf_path),
            rd.page_ticks(pdf_path, page_no),
        )

    diagrams = list(diagrams_result or [])
    heights_ft = dict(storey_heights_ft or {})
    dest_sheet = target_sheet_id or sheet_id

    def _apply(mechx: dict[str, Any], ann: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        # 1. Collect ordered building level keys from all diagrams
        all_level_keys: list[str] = []
        seen_keys: set[str] = set()
        for d in diagrams:
            for lv in d.get("levels") or []:
                k = str(lv.get("key") or "").strip().upper()
                if k and k not in seen_keys:
                    seen_keys.add(k)
                    all_level_keys.append(k)
        all_level_keys.sort(key=_level_sort_key)

        # Build BuildingLevels hints (excluding ROOF as a separate storey if levels above L1 exist)
        storey_keys = [k for k in all_level_keys if k != "ROOF"]
        proposed_floors: list[dict[str, Any]] = []
        for k in storey_keys:
            h_ft = heights_ft.get(k)
            h_m = round(float(h_ft) * 0.3048, 3) if h_ft else float(default_floor_height_m)
            h_m = max(0.5, min(20.0, h_m))
            proposed_floors.append({"name": _display_level_name(k), "height_m": h_m})

        ground_idx = 0
        if "L0" in storey_keys and "L1" in storey_keys:
            ground_idx = storey_keys.index("L1")

        # Validate with BuildingLevels engine dataclass
        if proposed_floors:
            bl = BuildingLevels(
                [Floor(f["name"], Length(f["height_m"])) for f in proposed_floors],
                ground_index=ground_idx,
            )
            level_hints = {
                "floors": [{"name": f.name, "height_m": round(f.height.meters, 3)} for f in bl.floors],
                "ground_index": bl.ground_index,
                "levels_detected": all_level_keys,
                "has_roof": "ROOF" in seen_keys,
                "reviewed": False,
                "origin": {
                    "method": BRIDGE_METHOD,
                    "source": "riser_diagrams",
                    "sheet_id": sheet_id,
                    "reviewed": False,
                },
            }
        else:
            level_hints = {
                "floors": [],
                "ground_index": 0,
                "levels_detected": [],
                "has_roof": False,
                "reviewed": False,
            }

        proj = mechx.setdefault("project", {})
        if level_hints["floors"]:
            proj["buildingLevelHints"] = level_hints
            if apply_level_hints:
                # Only update project.floors if there's a single default floor or previous bridge proposal
                cur_floors = proj.get("floors") or []
                is_default = (
                    len(cur_floors) <= 1
                    or (isinstance(proj.get("buildingProposalMeta"), Mapping)
                        and proj["buildingProposalMeta"].get("reviewed") is False)
                )
                if is_default:
                    proj["floors"] = copy.deepcopy(level_hints["floors"])
                    proj["ground_index"] = level_hints["ground_index"]
                    proj["buildingProposalMeta"] = {
                        "reviewed": False,
                        "origin": level_hints["origin"],
                    }

        # Map storey key -> floor_index in active project.floors
        active_floors = proj.get("floors") or [{"name": "Lantai 1", "height_m": 3.5}]
        key_to_floor: dict[str, int] = {}
        for i, sk in enumerate(storey_keys):
            key_to_floor[sk] = min(i, max(0, len(active_floors) - 1))
        if "ROOF" in seen_keys:
            key_to_floor["ROOF"] = max(0, len(active_floors) - 1)

        # 2. Propose vertical riser NetNodes & EdgeKind.riser NetEdges
        safe_sid = _safe_id(sheet_id)
        proposed_nodes: list[dict[str, Any]] = []
        proposed_edges: list[dict[str, Any]] = []
        node_seq = 0
        edge_seq = 0
        systems_detected: set[str] = set()

        for d_idx, d in enumerate(diagrams, 1):
            d_levels = [str(lv.get("key") or "").strip().upper() for lv in d.get("levels") or []]
            d_levels_sorted = sorted(d_levels, key=_level_sort_key)
            for r_idx, riser in enumerate(d.get("risers") or [], 1):
                x_px = round(float(riser.get("x") or 0.0) * PX_PER_PT, 2)
                for p_idx, piece in enumerate(riser.get("pieces") or [], 1):
                    svc = map_linear_system(piece.get("system"))
                    if not svc:
                        continue
                    systems_detected.add(svc)
                    piece_storeys = [
                        str(sk).strip().upper()
                        for sk, share in (piece.get("storeys") or {}).items()
                        if float(share or 0.0) > 0.0
                    ]
                    if not piece_storeys:
                        continue
                    piece_storeys.sort(key=_level_sort_key)
                    lo_key = piece_storeys[0]
                    # Top level is one level above the highest spanned storey if available in ladder
                    hi_key = piece_storeys[-1]
                    if hi_key in d_levels_sorted:
                        hi_pos = d_levels_sorted.index(hi_key)
                        if hi_pos + 1 < len(d_levels_sorted):
                            hi_key = d_levels_sorted[hi_pos + 1]

                    fl_lo = key_to_floor.get(lo_key, 0)
                    fl_hi = key_to_floor.get(hi_key, min(fl_lo + 1, max(0, len(active_floors) - 1)))
                    if fl_hi == fl_lo and len(active_floors) > 1 and fl_lo + 1 < len(active_floors):
                        fl_hi = fl_lo + 1

                    y_bot = round(float(piece.get("y_bottom") or riser.get("y_bottom") or (r_idx * 40.0)) * PX_PER_PT, 2)
                    y_top = round(float(piece.get("y_top") or riser.get("y_top") or (r_idx * 40.0)) * PX_PER_PT, 2)

                    node_seq += 1
                    nid_lo = f"pb_rs_{safe_sid}_d{d_idx}_r{r_idx}_p{p_idx}_lo"
                    nid_hi = f"pb_rs_{safe_sid}_d{d_idx}_r{r_idx}_p{p_idx}_hi"
                    origin_meta = {
                        "method": BRIDGE_METHOD,
                        "source": "riser_diagrams",
                        "sheet_id": sheet_id,
                        "diagram_title": str(d.get("title") or ""),
                        "system_raw": str(piece.get("system") or ""),
                        "detected_size": str(piece.get("size") or "unsized"),
                        "storeys": dict(piece.get("storeys") or {}),
                        "reviewed": False,
                    }
                    proposed_nodes.append({
                        "id": nid_lo,
                        "sheetId": dest_sheet,
                        "x": x_px,
                        "y": y_bot,
                        "floor": fl_lo,
                        "role": NodeRole.main.name,
                        "component": NodeComponent.riser.name,
                        "reviewed": False,
                        "origin": origin_meta,
                    })
                    proposed_nodes.append({
                        "id": nid_hi,
                        "sheetId": dest_sheet,
                        "x": x_px,
                        "y": y_top,
                        "floor": fl_hi,
                        "role": NodeRole.main.name,
                        "component": NodeComponent.riser.name,
                        "reviewed": False,
                        "origin": origin_meta,
                    })
                    edge_seq += 1
                    proposed_edges.append({
                        "id": f"pb_rs_{safe_sid}_d{d_idx}_r{r_idx}_p{p_idx}_e",
                        "from": nid_lo,
                        "to": nid_hi,
                        "service": svc,
                        "kind": EdgeKind.riser.name,
                        "reviewed": False,
                        "origin": origin_meta,
                    })

        net_block = mechx.setdefault("network", {"nodes": [], "edges": []})
        net_block["nodes"] = _merge_pencil_list(
            net_block.get("nodes") or [],
            proposed_nodes,
            source="riser_diagrams",
            sheet_id=sheet_id,
            replace=replace,
        )
        net_block["edges"] = _merge_pencil_list(
            net_block.get("edges") or [],
            proposed_edges,
            source="riser_diagrams",
            sheet_id=sheet_id,
            replace=replace,
        )
        report = {
            "project_id": project_id,
            "sheet_id": sheet_id,
            "diagrams_count": len(diagrams),
            "building_level_hints": level_hints,
            "proposed_nodes": len(proposed_nodes),
            "proposed_edges": len(proposed_edges),
            "systems_detected": sorted(systems_detected),
            "reviewed": False,
            "source_mode": "local_riser_diagrams",
        }
        return mechx, report

    if not persist:
        mechx, rev, ann = _load_model_unlocked(project_id)
        updated, report = _apply(mechx, ann)
        report["rev"] = rev
        report["mechx"] = updated
        return report

    with project_write_lock(project_id):
        mechx, cur_rev, ann = _load_model_unlocked(project_id)
        updated, report = _apply(mechx, ann)
        saved = _save_model_locked(project_id, updated, ann, expected_rev=expected_rev, current_rev=cur_rev)
        report["rev"] = saved["rev"]
        return report


def _classify_electrical_label(label: str) -> dict[str, Any] | None:
    low = label.lower()
    for words, spec in _ELECTRICAL_DEVICE_HINTS:
        if any(re.search(rf"\b{re.escape(w)}", low) for w in words):
            return dict(spec)
    return None


def _is_electrical_condition(cond: Mapping[str, Any] | None) -> bool:
    if not cond:
        return False
    trade = str(cond.get("trade") or "").strip().lower()
    if trade in ("electrical", "lighting", "power", "fire alarm", "low voltage"):
        return True
    label = mep_api._label(cond)
    return _classify_electrical_label(label) is not None and any(
        w in label for w in ("panel", "receptacle", "outlet", "switch", "luminaire", "troffer", "circuit", "electrical", "light")
    )


def _read_indexed_schedules_if_permitted(project_id: str) -> list[dict[str, Any]]:
    """Read indexed schedules ONLY via ``plan_reading.require()`` (raises ``PaidFeatureLocked`` when unavailable)."""
    import plan_reading

    plan_reading.require()
    try:
        import plan_index
        graph = plan_index.graph(store.PROJECTS_DIR / project_id) or {}
        tables = list(graph.get("tables") or [])
        return [t for t in tables if isinstance(t, dict)]
    except Exception:  # noqa: BLE001
        return []


def propose_devices_from_annotations_or_schedules(
    project_id: str,
    *,
    sheet_id: str | None = None,
    include_indexed_schedules: bool = False,
    replace: bool = True,
    expected_rev: int | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Map ``symbol_sweep`` / ``trade_takeoff`` count markers & optional indexed schedules
    into proposed ``NetNode`` fixtures/equipment or ``ElectricalProject`` panel circuits.

    Offline / free mode (``include_indexed_schedules=False``): reads local
    ``annotations.json`` only. Setting ``include_indexed_schedules=True`` gates
    explicitly on ``plan_reading.require()`` so paid-feature enforcement is
    never silently degraded.
    """
    indexed_tables: list[dict[str, Any]] = []
    source_mode = "local_annotations_only"
    if include_indexed_schedules:
        indexed_tables = _read_indexed_schedules_if_permitted(project_id)
        source_mode = "local_annotations+indexed_schedules"

    def _apply(mechx: dict[str, Any], ann: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        conds = {c.get("id"): c for c in ann.get("conditions") or [] if isinstance(c, Mapping)}
        target_key = page_tools.parse_key(sheet_id) if sheet_id else None

        proposed_nodes: list[dict[str, Any]] = []
        proposed_panels: list[dict[str, Any]] = []
        circuits_by_floor: dict[int, list[dict[str, Any]]] = {}
        px_cache: dict[str, tuple[float, float]] = {}

        def _px(sid: str) -> tuple[float, float]:
            if sid not in px_cache:
                px_cache[sid] = _sheet_size_px(project_id, sid, mechx)
            return px_cache[sid]

        for shape in ann.get("shapes") or []:
            if not isinstance(shape, Mapping):
                continue
            sid = str(shape.get("sheet_id") or "")
            if not sid:
                continue
            if target_key is not None and page_tools.parse_key(sid) != target_key:
                continue
            stype = str(shape.get("type") or "")
            role = str(shape.get("measure_role") or "")
            origin_method = str(((shape.get("origin") or {}).get("method") or "")).lower()
            is_count = stype == "count" or role == "count" or origin_method in (
                "symbol_sweep", "trade_takeoff", "propose_symbol_count", "count_takeoff"
            )
            if not is_count:
                continue
            verts = shape.get("verts_norm") or []
            if not verts:
                continue

            cond = conds.get(shape.get("condition_id"))
            label_txt = " ".join(
                str(x or "") for x in (
                    (cond or {}).get("finish_tag"),
                    (cond or {}).get("name"),
                    shape.get("label"),
                )
            ).strip()
            fl_idx = _sheet_floor_index(mechx, sid)
            w_px, h_px = _px(sid)
            shape_id = str(shape.get("id") or f"sh_{len(proposed_nodes) + 1}")
            safe_sh = _safe_id(shape_id)

            if _is_electrical_condition(cond) or _classify_electrical_label(label_txt):
                elec_spec = _classify_electrical_label(label_txt) or {"kind": "receptacle", "watts": 180.0, "load_kind": "socket"}
                if elec_spec["kind"] == "panel":
                    for i, pt in enumerate(verts):
                        x_px = round(float(pt[0]) * w_px, 2)
                        y_px = round(float(pt[1]) * h_px, 2)
                        pid = f"pb_ep_{safe_sh}_{i}"
                        proposed_panels.append({
                            "id": pid,
                            "name": label_txt or f"Panel {shape_id}",
                            "tag": (cond or {}).get("finish_tag") or None,
                            "system": "threePhase",
                            "voltage": 400.0,
                            "x": x_px,
                            "y": y_px,
                            "floorIndex": fl_idx,
                            "circuits": [],
                            "reviewed": False,
                            "origin": {
                                "method": BRIDGE_METHOD,
                                "source": "annotations",
                                "sheet_id": sid,
                                "shape_id": shape_id,
                                "shape_origin": origin_method or "count",
                                "reviewed": False,
                            },
                        })
                else:
                    qty = len(verts)
                    watts = float(elec_spec.get("watts") or 180.0) * qty
                    lkind = elec_spec.get("load_kind", "socket")
                    cid = f"pb_ec_{safe_sh}"
                    circuits_by_floor.setdefault(fl_idx, []).append({
                        "id": cid,
                        "name": f"{label_txt or 'Branch Circuit'} (x{qty})",
                        "role": "branch",
                        "loadKind": lkind,
                        "isLighting": lkind == "lighting",
                        "loadW": round(watts, 1),
                        "points": qty,
                        "demandFactor": 1.0,
                        "phases": 1,
                        "length": 15.0,
                        "reviewed": False,
                        "origin": {
                            "method": BRIDGE_METHOD,
                            "source": "annotations",
                            "sheet_id": sid,
                            "shape_id": shape_id,
                            "count": qty,
                            "shape_origin": origin_method or "count",
                            "reviewed": False,
                        },
                    })
                continue

            # Mechanical / Plumbing / Fire fixture or component
            trade = mep_api._trade_key(cond or {}) or "plumbing"
            _def_svc, def_comp, _def_room = mep_api.TRADE_SERVICE.get(trade, ("coldWater", None, "office"))
            hint = mep_api._hints(mep_api._label(cond) + " " + str(shape.get("label") or "").lower())
            comp = hint.get("component") or def_comp
            fixture = hint.get("fixture")
            if comp is None and fixture is None:
                fixture = "lavatory"
            node_role = NodeRole.fixture.name
            if comp:
                try:
                    node_role = NodeComponent(comp).role.name
                except ValueError:
                    pass

            for i, pt in enumerate(verts):
                x_px = round(float(pt[0]) * w_px, 2)
                y_px = round(float(pt[1]) * h_px, 2)
                nid = f"pb_dv_{safe_sh}_{i}"
                node_dict: dict[str, Any] = {
                    "id": nid,
                    "sheetId": sid,
                    "x": x_px,
                    "y": y_px,
                    "floor": fl_idx,
                    "role": node_role,
                    "reviewed": False,
                    "origin": {
                        "method": BRIDGE_METHOD,
                        "source": "annotations",
                        "sheet_id": sid,
                        "shape_id": shape_id,
                        "shape_origin": origin_method or "count",
                        "reviewed": False,
                    },
                }
                if fixture:
                    node_dict["fixture"] = fixture
                elif comp:
                    node_dict["component"] = comp
                proposed_nodes.append(node_dict)

        # Optional indexed schedule rows (only populated when include_indexed_schedules=True & permitted)
        for t_idx, tbl in enumerate(indexed_tables):
            title = str((tbl.get("title") or {}).get("text") if isinstance(tbl.get("title"), dict) else (tbl.get("title") or ""))
            if "panel" in title.lower():
                pid = f"pb_sched_panel_{t_idx}"
                proposed_panels.append({
                    "id": pid,
                    "name": title or f"Scheduled Panel {t_idx + 1}",
                    "system": "threePhase",
                    "voltage": 400.0,
                    "floorIndex": 0,
                    "circuits": [],
                    "reviewed": False,
                    "origin": {
                        "method": BRIDGE_METHOD,
                        "source": "indexed_schedule",
                        "table_title": title,
                        "reviewed": False,
                    },
                })

        # Merge proposed NetNodes
        net_block = mechx.setdefault("network", {"nodes": [], "edges": []})
        net_block["nodes"] = _merge_pencil_list(
            net_block.get("nodes") or [],
            proposed_nodes,
            source="annotations",
            sheet_id=sheet_id,
            replace=replace,
        )

        # Merge proposed ElectricalPanels & Circuits without modifying manual panels/circuits
        elec = copy.deepcopy(mechx.get("electrical") or {"panels": []})
        existing_panels = list(elec.get("panels") or [])
        merged_panels = _merge_pencil_list(
            existing_panels,
            proposed_panels,
            source="annotations",
            sheet_id=sheet_id,
            replace=replace,
        )

        # Attach proposed circuits onto an existing or auto-created pencil distribution panel per floor
        circuits_added = 0
        for fl_idx, fl_circuits in sorted(circuits_by_floor.items()):
            target_panel = next(
                (p for p in merged_panels if isinstance(p, dict) and int(p.get("floorIndex") or 0) == fl_idx),
                None,
            )
            if target_panel is None:
                target_panel = {
                    "id": f"pb_ep_floor_{fl_idx}",
                    "name": f"LP-{fl_idx + 1} (Proposed)",
                    "system": "threePhase",
                    "voltage": 400.0,
                    "floorIndex": fl_idx,
                    "circuits": [],
                    "reviewed": False,
                    "origin": {
                        "method": BRIDGE_METHOD,
                        "source": "annotations",
                        "sheet_id": sheet_id,
                        "reviewed": False,
                    },
                }
                merged_panels.append(target_panel)
            existing_ckts = list(target_panel.get("circuits") or [])
            target_panel["circuits"] = _merge_pencil_list(
                existing_ckts,
                fl_circuits,
                source="annotations",
                sheet_id=sheet_id,
                replace=replace,
            )
            circuits_added += len(fl_circuits)

        elec["panels"] = merged_panels
        mechx["electrical"] = elec

        report = {
            "project_id": project_id,
            "sheet_id": sheet_id,
            "proposed_nodes": len(proposed_nodes),
            "proposed_panels": len(proposed_panels),
            "proposed_circuits": circuits_added,
            "indexed_tables_used": len(indexed_tables),
            "reviewed": False,
            "source_mode": source_mode,
        }
        return mechx, report

    if not persist:
        mechx, rev, ann = _load_model_unlocked(project_id)
        updated, report = _apply(mechx, ann)
        report["rev"] = rev
        report["mechx"] = updated
        return report

    with project_write_lock(project_id):
        mechx, cur_rev, ann = _load_model_unlocked(project_id)
        updated, report = _apply(mechx, ann)
        saved = _save_model_locked(project_id, updated, ann, expected_rev=expected_rev, current_rev=cur_rev)
        report["rev"] = saved["rev"]
        return report
