"""High-level 2D MEP engineering actions on ProjectDocument.

Pure-Python implementations of:
  - auto_place_room_terminals(doc, room_id)
  - duplicate_floor_network(doc, from_floor, to_floor, to_sheet_id=None)
  - straighten_sheet_runs(doc, sheet_id, edge_ids=None, allow_45=True, preview=False)
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
import math
from typing import Any

from ..document.schema import (
    ProjectDocument,
    RoomArea,
    inside_nested_same_kind_room,
    room_terminal_owner_of,
)
from ..geometry.run_straighten import (
    StraightenPlan,
    apply_straighten_plan,
    plan_straighten_runs,
    straighten_min_leg_px,
)
from ..network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    ServiceType,
    is_supply_air_terminal,
    node_carries_content,
)
from ..network.run_chain import bend_turns, is_bend_node
from ..sizing._types import dual_kwargs


def _doc_with(
    doc: ProjectDocument,
    *,
    network: Network | None = None,
    rooms: Sequence[RoomArea] | None = None,
) -> ProjectDocument:
    return ProjectDocument(
        version=doc.version,
        project_name=doc.project_name,
        floors=doc.floors,
        ground_index=doc.ground_index,
        mounting=doc.mounting,
        calibrations=doc.calibrations,
        stale_calibrations=doc.stale_calibrations,
        sheets=doc.sheets,
        network=network if network is not None else doc.network,
        viewports=doc.viewports,
        sheet_floors=doc.sheet_floors,
        settings=doc.settings,
        electrical=doc.electrical,
        measurements=doc.measurements,
        tanks=doc.tanks,
        rooms=rooms if rooms is not None else doc.rooms,
        reference_lines=doc.reference_lines,
        grid_lines=doc.grid_lines,
        assets=doc.assets,
        network_next_seq=doc.network_next_seq,
        network_tag_seq=doc.network_tag_seq,
        room_next_seq=doc.room_next_seq,
    )


def _next_id(prefix: str, used: set[str], start: int = 1) -> str:
    n = max(1, start)
    while f"{prefix}{n}" in used:
        n += 1
    nid = f"{prefix}{n}"
    used.add(nid)
    return nid


def _prune_dangling_bends(prev: Network, nxt: Network) -> Network:
    """Port of NetworkController._pruneDanglingBends: drop dangling turning bends."""
    nodes = list(nxt.nodes)
    edges = list(nxt.edges)
    pruned_any = False
    while True:
        degree: dict[str, int] = {}
        for e in edges:
            degree[e.from_id] = degree.get(e.from_id, 0) + 1
            degree[e.to_id] = degree.get(e.to_id, 0) + 1
        gone = {
            n.id
            for n in nodes
            if degree.get(n.id, 0) == 1
            and is_bend_node(prev, n.id)
            and bend_turns(prev, n.id)
        }
        if not gone:
            break
        pruned_any = True
        nodes = [n for n in nodes if n.id not in gone]
        edges = [
            e
            for e in edges
            if e.from_id not in gone and e.to_id not in gone
        ]
    if not pruned_any:
        return nxt
    used = {nid for e in edges for nid in (e.from_id, e.to_id)}
    before = {nid for e in nxt.edges for nid in (e.from_id, e.to_id)}
    kept_nodes = [
        n
        for n in nodes
        if n.id in used or n.id not in before or node_carries_content(n)
    ]
    return Network(nodes=kept_nodes, edges=edges)


# ── Auto-place room terminals ───────────────────────────────────────────────


@dataclass(frozen=True)
class AutoPlaceResult:
    document: ProjectDocument
    placed_node_ids: list[str] = field(default_factory=list)
    all_placed_node_ids: list[str] = field(default_factory=list)
    removed_node_ids: list[str] = field(default_factory=list)
    supply_count: int = 0
    return_count: int = 0
    exhaust_count: int = 0


@dual_kwargs
def auto_place_room_terminals(
    doc: ProjectDocument,
    room_id: str,
) -> AutoPlaceResult:
    """Idempotently auto-place sized supply diffusers + return/exhaust grilles in [room_id]."""
    room = next((r for r in doc.rooms if r.id == room_id), None)
    if room is None:
        raise KeyError(f"Room {room_id!r} not found")

    cal = doc.calibrations.get(room.sheet_id)
    mpp = cal.meters_per_pixel if cal is not None else None
    sizing = room.sizing(
        mpp,
        duct_shape=doc.settings.duct_shape,
        duct_method=doc.settings.duct_method,
        rooms=doc.rooms,
    )
    if sizing is None:
        return AutoPlaceResult(document=doc)

    lo_x = min(room.ax, room.bx)
    hi_x = max(room.ax, room.bx)
    lo_y = min(room.ay, room.by)
    hi_y = max(room.ay, room.by)
    w = hi_x - lo_x
    h = hi_y - lo_y
    if w <= 0.0 or h <= 0.0:
        return AutoPlaceResult(document=doc)

    all_rooms = [r for r in doc.rooms if r.id != room.id] + [room]
    prior_ids = {
        node.id
        for node in doc.network.nodes
        if (
            is_supply_air_terminal(node.component)
            or node.component
            in (NodeComponent.returnGrille, NodeComponent.exhaustGrille)
        )
        and room_terminal_owner_of(node, all_rooms) == room.id
    }

    def grid_cells(count: int) -> list[tuple[float, float]]:
        if count <= 0:
            return []
        cols0 = max(1, math.ceil(math.sqrt(count)))
        rows0 = math.ceil(count / cols0)

        def raw(cols: int, rows: int) -> list[tuple[float, float]]:
            return [
                (
                    lo_x + w * (cx + 0.5) / cols,
                    lo_y + h * (ry + 0.5) / rows,
                )
                for ry in range(rows)
                for cx in range(cols)
            ]

        def free(p: tuple[float, float]) -> bool:
            return not inside_nested_same_kind_room(room, p[0], p[1], all_rooms)

        legacy = raw(cols0, rows0)[:count]
        used: set[tuple[float, float]] = {p for p in legacy if free(p)}

        def substitute(p: tuple[float, float]) -> tuple[float, float]:
            for k in range(1, 7):
                best: tuple[float, float] | None = None
                best_d = math.inf
                for q in raw(cols0 + k, rows0 + k):
                    if not free(q) or q in used:
                        continue
                    d = (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2
                    if d < best_d - 1e-9:
                        best_d = d
                        best = q
                if best is not None:
                    used.add(best)
                    return best
            return p

        return [p if free(p) else substitute(p) for p in legacy]

    used_node_ids = {n.id for n in doc.network.nodes}
    nodes = [n for n in doc.network.nodes if n.id not in prior_ids]
    kept_edges = [
        e
        for e in doc.network.edges
        if e.from_id not in prior_ids and e.to_id not in prior_ids
    ]

    supply_face = sizing.supply.face_mm
    return_face = sizing.return_.face_mm
    placed_ids: list[str] = []
    all_placed_ids: list[str] = []

    supply_pts = grid_cells(sizing.supply.count)
    for px, py in supply_pts:
        nid = _next_id("n_", used_node_ids, start=len(used_node_ids) + 1)
        placed_ids.append(nid)
        all_placed_ids.append(nid)
        nodes.append(
            NetNode(
                id=nid,
                sheet_id=room.sheet_id,
                x=px,
                y=py,
                floor_index=room.floor_index,
                role=NodeComponent.supplyDiffuser.role,
                component=NodeComponent.supplyDiffuser,
                airflow=sizing.supply.airflow_each,
                face_width_mm=supply_face[0],
                face_height_mm=supply_face[1],
                auto_placed_room_id=room.id,
            )
        )

    extract_comp = (
        NodeComponent.exhaustGrille
        if sizing.extract_only
        else NodeComponent.returnGrille
    )
    ret_pts = grid_cells(sizing.return_.count)
    for px, py in ret_pts:
        nid = _next_id("n_", used_node_ids, start=len(used_node_ids) + 1)
        if sizing.extract_only:
            placed_ids.append(nid)
        all_placed_ids.append(nid)
        nodes.append(
            NetNode(
                id=nid,
                sheet_id=room.sheet_id,
                x=px,
                y=py,
                floor_index=room.floor_index,
                role=extract_comp.role,
                component=extract_comp,
                airflow=sizing.return_.airflow_each,
                face_width_mm=return_face[0],
                face_height_mm=return_face[1],
                auto_placed_room_id=room.id,
            )
        )

    pruned_net = _prune_dangling_bends(
        doc.network, Network(nodes=nodes, edges=kept_edges)
    )
    new_doc = _doc_with(doc, network=pruned_net)
    return AutoPlaceResult(
        document=new_doc,
        placed_node_ids=placed_ids,
        all_placed_node_ids=all_placed_ids,
        removed_node_ids=sorted(prior_ids),
        supply_count=len(supply_pts),
        return_count=0 if sizing.extract_only else len(ret_pts),
        exhaust_count=len(ret_pts) if sizing.extract_only else 0,
    )


autoPlaceRoomTerminals = auto_place_room_terminals


# ── Duplicate floor network ─────────────────────────────────────────────────


@dataclass(frozen=True)
class DuplicateFloorResult:
    document: ProjectDocument
    to_sheet_id: str | None = None
    copied_nodes: int = 0
    copied_edges: int = 0
    copied_rooms: int = 0


@dual_kwargs
def duplicate_floor_network(
    doc: ProjectDocument,
    from_floor: int,
    to_floor: int,
    to_sheet_id: str | None = None,
) -> DuplicateFloorResult:
    """Clone [from_floor]'s runs, loose equipment, and rooms onto [to_floor] (excluding risers)."""
    target_sheet = to_sheet_id
    if target_sheet is None:
        for s in doc.sheets:
            if int(doc.sheet_floors.get(s.id, 0)) == int(to_floor):
                target_sheet = s.id
                break

    if int(from_floor) == int(to_floor) and target_sheet is None:
        return DuplicateFloorResult(document=doc, to_sheet_id=target_sheet)

    used_rooms = {r.id for r in doc.rooms}
    new_rooms = list(doc.rooms)
    room_id_map: dict[str, str] = {}
    copied_rooms = 0

    for r in doc.rooms:
        if r.floor_index != int(from_floor):
            continue
        if int(from_floor) == int(to_floor) and r.sheet_id == target_sheet:
            continue
        new_rid = _next_id("r_", used_rooms, start=len(used_rooms) + 1)
        room_id_map[r.id] = new_rid
        new_rooms.append(
            RoomArea(
                id=new_rid,
                sheet_id=target_sheet or r.sheet_id,
                floor_index=int(to_floor),
                ax=r.ax,
                ay=r.ay,
                bx=r.bx,
                by=r.by,
                room_type=r.room_type,
                ceiling_height_m=r.ceiling_height_m,
                ach_override=r.ach_override,
                equipment_kind=r.equipment_kind,
                name=r.name,
            )
        )
        copied_rooms += 1

    used_nodes = {n.id for n in doc.network.nodes}
    used_edges = {e.id for e in doc.network.edges}
    new_nodes = list(doc.network.nodes)
    new_edges = list(doc.network.edges)
    clones: dict[str, str] = {}
    copied_nodes = 0
    copied_edges = 0

    def clone_node(n: NetNode) -> str:
        nonlocal copied_nodes
        existing = clones.get(n.id)
        if existing is not None:
            return existing
        nid = _next_id("n_", used_nodes, start=len(used_nodes) + 1)
        clones[n.id] = nid
        mapped_room = (
            room_id_map.get(n.auto_placed_room_id, n.auto_placed_room_id)
            if n.auto_placed_room_id is not None
            else None
        )
        new_nodes.append(
            NetNode(
                id=nid,
                sheet_id=target_sheet or n.sheet_id,
                x=n.x,
                y=n.y,
                floor_index=int(to_floor),
                role=n.role,
                elevation=n.elevation,
                mount_height=n.mount_height,
                z_offset_m=n.z_offset_m,
                fixture=n.fixture,
                airflow=n.airflow,
                custom_fixture_id=n.custom_fixture_id,
                roof_area_m2=n.roof_area_m2,
                component=n.component,
                tank_capacity_litres=n.tank_capacity_litres,
                tank_refill_hours=n.tank_refill_hours,
                tank_capacity_auto=n.tank_capacity_auto,
                electrical_load_w=n.electrical_load_w,
                face_width_mm=n.face_width_mm,
                face_height_mm=n.face_height_mm,
                fitting_type=n.fitting_type,
                auto_placed_room_id=mapped_room,
            )
        )
        copied_nodes += 1
        return nid

    for e in doc.network.edges:
        if e.kind != EdgeKind.run:
            continue
        a = doc.network.node_by_id(e.from_id)
        b = doc.network.node_by_id(e.to_id)
        if a is None or b is None:
            continue
        if a.floor_index != int(from_floor) or b.floor_index != int(from_floor):
            continue
        if int(from_floor) == int(to_floor) and (
            target_sheet is None
            or (a.sheet_id == target_sheet and b.sheet_id == target_sheet)
        ):
            continue
        eid = _next_id("e_", used_edges, start=len(used_edges) + 1)
        new_edges.append(
            NetEdge(
                id=eid,
                from_id=clone_node(a),
                to_id=clone_node(b),
                service=e.service,
                kind=e.kind,
                pipe_product=e.pipe_product,
                duct_product=e.duct_product,
                size_override=e.size_override,
            )
        )
        copied_edges += 1

    touched = {nid for e in doc.network.edges for nid in (e.from_id, e.to_id)}
    for n in doc.network.nodes:
        if n.floor_index != int(from_floor) or n.id in touched:
            continue
        if int(from_floor) == int(to_floor) and (
            target_sheet is None or n.sheet_id == target_sheet
        ):
            continue
        clone_node(n)

    if copied_nodes == 0 and copied_edges == 0 and copied_rooms == 0:
        return DuplicateFloorResult(document=doc, to_sheet_id=target_sheet)

    new_doc = _doc_with(
        doc,
        network=Network(nodes=new_nodes, edges=new_edges),
        rooms=new_rooms,
    )
    return DuplicateFloorResult(
        document=new_doc,
        to_sheet_id=target_sheet,
        copied_nodes=copied_nodes,
        copied_edges=copied_edges,
        copied_rooms=copied_rooms,
    )


duplicateFloorNetwork = duplicate_floor_network


# ── Straighten sheet runs ───────────────────────────────────────────────────


@dataclass(frozen=True)
class StraightenActionResult:
    document: ProjectDocument
    plan: StraightenPlan
    preview: bool = False
    added_pixels: float = 0.0
    added_meters: float | None = 0.0
    preview_runs: list[dict[str, Any]] = field(default_factory=list)


@dual_kwargs
def straighten_sheet_runs(
    doc: ProjectDocument,
    sheet_id: str | None = None,
    edge_ids: Sequence[str] | set[str] | None = None,
    allow_45: bool = True,
    preview: bool = False,
    locked_services: Iterable[ServiceType | str] = (),
) -> StraightenActionResult:
    """Plan (or plan + apply) 1-bend straightening on [sheet_id] / [edge_ids]."""
    if edge_ids is not None:
        wanted = set(edge_ids)
        if sheet_id is not None:
            target_ids = {
                e.id
                for e in doc.network.edges
                if e.id in wanted
                and (a := doc.network.node_by_id(e.from_id)) is not None
                and (b := doc.network.node_by_id(e.to_id)) is not None
                and a.sheet_id == sheet_id
                and b.sheet_id == sheet_id
            }
        else:
            target_ids = wanted
    elif sheet_id is not None:
        target_ids = {
            e.id
            for e in doc.network.edges
            if (a := doc.network.node_by_id(e.from_id)) is not None
            and (b := doc.network.node_by_id(e.to_id)) is not None
            and a.sheet_id == sheet_id
            and b.sheet_id == sheet_id
        }
    else:
        target_ids = {e.id for e in doc.network.edges}

    plan = plan_straighten_runs(
        doc.network,
        edge_ids=target_ids,
        allow_45=allow_45,
        locked_services=locked_services,
        min_leg_px_of=lambda sid: straighten_min_leg_px(doc.calibrations.get(sid)),
    )

    added_px = sum(plan.added_pixels_by_sheet.values())
    if not plan.added_pixels_by_sheet:
        added_m: float | None = 0.0
    elif all(sid in doc.calibrations for sid in plan.added_pixels_by_sheet):
        added_m = sum(
            px * doc.calibrations[sid].meters_per_pixel
            for sid, px in plan.added_pixels_by_sheet.items()
        )
    else:
        added_m = None

    preview_runs: list[dict[str, Any]] = []
    for r in plan.runs:
        e = doc.network.edge_by_id(r.edge_id)
        if e is None:
            continue
        a = doc.network.node_by_id(e.from_id)
        b = doc.network.node_by_id(e.to_id)
        if a is None or b is None:
            continue
        preview_runs.append(
            {
                "edge_id": r.edge_id,
                "sheet_id": a.sheet_id,
                "service": e.service.name,
                "from_pt": [a.x, a.y],
                "to_pt": [b.x, b.y],
                "bend_x": r.bend_x,
                "bend_y": r.bend_y,
                "kind": r.kind.name,
                "is_45": r.is_45,
                "added_pixels": r.added_pixels,
            }
        )

    if preview or plan.is_empty:
        new_doc = doc
    else:
        new_net = apply_straighten_plan(
            doc.network,
            plan,
            building=doc.building,
            mounting=doc.mounting,
        )
        new_doc = _doc_with(doc, network=new_net)

    return StraightenActionResult(
        document=new_doc,
        plan=plan,
        preview=preview,
        added_pixels=added_px,
        added_meters=added_m,
        preview_runs=preview_runs,
    )


straightenSheetRuns = straighten_sheet_runs
