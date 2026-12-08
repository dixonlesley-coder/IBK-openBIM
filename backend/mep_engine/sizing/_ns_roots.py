"""Deterministic component root selection, fire hop orientation, and peer pump-room mirroring.

Ported verbatim from packages/mechx_engine/lib/sizing/network_sizing.dart (lines 959-2565).
Re-exported by network_sizing.py.
"""
from __future__ import annotations

import functools
import math
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ..hydraulics import velocity_from_flow
from ..network.network import (
    EdgeKind,
    FlowRegime,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    is_supply_inlet_component,
)
from ..units import Diameter, FlowRate
from ._types import EdgeSizing, dual_dataclass, dual_kwargs, export_camel_aliases


def _is_fire_service(service: ServiceType) -> bool:
    return service in (ServiceType.fireSprinkler, ServiceType.fireHydrant)


def _is_fire_mover(n: NetNode) -> bool:
    return n.role == NodeRole.plant and n.component in (
        NodeComponent.pump,
        NodeComponent.boosterSet,
    )


_isFireMover = _is_fire_mover


def _is_terminal_air_unit(comp: NodeComponent | None) -> bool:
    return comp in (
        NodeComponent.fcu,
        NodeComponent.acCassette,
        NodeComponent.acSplitWall,
        NodeComponent.acDucted,
    )


_isTerminalAirUnit = _is_terminal_air_unit


def is_terminal_air_unit(comp: NodeComponent | None) -> bool:
    return _is_terminal_air_unit(comp)


def _fire_rank_component(
    comp: NodeComponent | None,
    node_id: str,
    fire_suction_tanks: set[str] | frozenset[str],
) -> NodeComponent | None:
    if comp == NodeComponent.roofTank and node_id in fire_suction_tanks:
        return NodeComponent.groundTank
    return comp


_fireRankComponent = _fire_rank_component


def _supply_plant_rank(comp: NodeComponent | None, degree: int) -> int:
    if comp == NodeComponent.groundTank:
        return 0 if degree == 1 else 1
    if comp == NodeComponent.roofTank and degree == 1:
        return 2
    if _is_terminal_air_unit(comp):
        return 4
    return 3


_supplyPlantRank = _supply_plant_rank


def supply_plant_rank(comp: NodeComponent | None, degree: int) -> int:
    return _supply_plant_rank(comp, degree)


def ejector_pit_ids_for(net: Network, service: ServiceType) -> set[str] | None:
    if service != ServiceType.drainage:
        return None
    from . import ejector

    pits: set[str] = set()
    for pump in ejector.drawn_ejector_pump_ids(net):
        pit = ejector.ejector_pit_of(net, pump)
        if pit is not None:
            pits.add(pit.pit_id)
    return pits


def _mover_sides(
    net: Network,
    mover_id: str,
    adj: Mapping[str, list[NetEdge]],
    *,
    interior_out: dict[str, set[str]] | None = None,
) -> dict[str, set[str]]:
    """Round 66 r4 — plants reached from each fire edge at mover_id."""
    out: dict[str, set[str]] = {}
    for start in adj.get(mover_id, ()):
        first = start.to_id if start.from_id == mover_id else start.from_id
        reached: set[str] = set()
        interior: set[str] = set()
        seen: set[str] = {mover_id, first}
        stack: list[str] = [first]
        while stack:
            nid = stack.pop()
            n = net.node_by_id(nid)
            if n is None:
                continue
            if n.role == NodeRole.plant:
                reached.add(nid)
                continue
            interior.add(nid)
            for e in adj.get(nid, ()):
                o = e.to_id if e.from_id == nid else e.from_id
                if o not in seen:
                    seen.add(o)
                    stack.append(o)
        out[start.id] = reached
        if interior_out is not None:
            interior_out[start.id] = interior
    return out


_moverSides = _mover_sides


def _mover_suction_start(
    net: Network,
    sides: Mapping[str, set[str]],
    sources: set[str] | frozenset[str],
    pumped_into: set[str] | frozenset[str],
    elevation_of: Callable[[NetNode], float],
    *,
    mover_floor: int | None = None,
    interior: Mapping[str, set[str]] | None = None,
    leg_sides: set[str] | frozenset[str] = frozenset(),
    pumped_sides: set[str] | frozenset[str] = frozenset(),
    entry_sides: set[str] | frozenset[str] = frozenset(),
    undecided_mover_sides: set[str] | frozenset[str] = frozenset(),
) -> tuple[str | None, bool]:
    """Round 66 r4 — decide at which side a fire mover takes suction."""
    if len(sides) < 2:
        return (None, False)
    interior_map = interior or {}

    def kind_rank(n: NetNode, side_id: str) -> int:
        if n.component == NodeComponent.groundTank:
            return 0
        if n.component == NodeComponent.roofTank:
            if side_id in leg_sides or (mover_floor is not None and n.floor_index <= mover_floor):
                return 0
            return 2
        return 1

    def sub_rank(n: NetNode, side_id: str) -> int:
        return 1 if (n.component == NodeComponent.roofTank and side_id not in leg_sides) else 0

    def cmp_rank(a: tuple[int, int, float], b: tuple[int, int, float]) -> int:
        if a[0] != b[0]:
            return -1 if a[0] < b[0] else 1
        if a[1] != b[1]:
            return -1 if a[1] < b[1] else 1
        if abs(a[2] - b[2]) <= 1e-9:
            return 0
        return -1 if a[2] < b[2] else 1

    ids = sorted(sides.keys())
    discharge = {sid for sid in ids if any(p in pumped_into for p in sides[sid])}
    best: dict[str, tuple[int, int, float]] = {}

    def offer(sid: str, r: tuple[int, int, float]) -> None:
        cur = best.get(sid)
        if cur is None or cmp_rank(r, cur) < 0:
            best[sid] = r

    for sid in ids:
        if sid in discharge:
            continue
        for p in sides[sid]:
            if p not in sources:
                continue
            n = net.node_by_id(p)
            assert n is not None
            offer(sid, (kind_rank(n, sid), sub_rank(n, sid), float(elevation_of(n))))
        if sid in pumped_sides or sid in entry_sides:
            offer(sid, (1, 0, -math.inf))

    at: str | None = None
    tie = False
    for sid in best:
        if at is None:
            at = sid
            continue
        c = cmp_rank(best[sid], best[at])
        if c < 0:
            at = sid
            tie = False
        elif c == 0:
            tie = True

    for sid in undecided_mover_sides:
        if sid == at and not tie:
            continue
        if sid in discharge or sid in pumped_sides:
            continue
        pick = best[at] if at is not None else None
        if pick is None or pick[0] >= 1:
            return (None, True)

    if at is not None:
        return (None if tie else at, False)

    free = [sid for sid in ids if sid not in discharge]
    if discharge:
        return (free[0] if len(free) == 1 else None, False)

    def has_terminal(sid: str) -> bool:
        return any(
            (n := net.node_by_id(nid)) is not None and n.role == NodeRole.fixture
            for nid in interior_map.get(sid, ())
        )

    dry = [sid for sid in ids if not has_terminal(sid)]
    return (dry[0] if (len(dry) == 1 and len(dry) < len(ids)) else None, False)


_moverSuctionStart = _mover_suction_start


@dual_dataclass
class FireHopSources:
    seeds: list[str]
    destinations: set[str]
    discharge_only: dict[str, set[str]]
    suction_start: dict[str, dict[str, bool]]
    suction_tanks: set[str]
    break_tanks: dict[str, set[str]]


def fire_service_join_nodes(net: Network) -> set[str]:
    """Round 55 — nodes touching BOTH a fireHydrant edge and a fireSprinkler edge."""
    h: set[str] = set()
    sp: set[str] = set()
    for e in net.edges:
        if e.service == ServiceType.fireHydrant:
            h.add(e.from_id)
            h.add(e.to_id)
        elif e.service == ServiceType.fireSprinkler:
            sp.add(e.from_id)
            sp.add(e.to_id)
    return h & sp


@dual_kwargs
def fire_hop_sources(
    net: Network,
    *,
    elevation_of: Callable[[NetNode], float] | None = None,
) -> FireHopSources:
    """Round 66 r4 — fire pump-room source/suction/discharge analysis."""
    from .fire_index_friction import fire_rating_systems, fire_transfer_destination_tank

    elev: Callable[[NetNode], float] = (
        elevation_of if elevation_of is not None else (lambda n: float(n.floor_index))
    )
    adj: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if not _is_fire_service(e.service):
            continue
        adj.setdefault(e.from_id, []).append(e)
        adj.setdefault(e.to_id, []).append(e)

    destinations: set[str] = set()
    pumped_into: dict[str, set[str]] = {}
    for sys in fire_rating_systems(net):
        t = fire_transfer_destination_tank(net, sys, elev)
        if t is None:
            continue
        destinations.add(t.id)
        for nid in sys.node_ids:
            n = net.node_by_id(nid)
            if n is not None and _is_fire_mover(n):
                pumped_into.setdefault(nid, set()).add(t.id)

    sources: set[str] = set()
    for nid in adj:
        n = net.node_by_id(nid)
        if (
            n is not None
            and n.role == NodeRole.plant
            and not is_supply_inlet_component(n.component)
            and not _is_fire_mover(n)
        ):
            sources.add(nid)

    suction_start: dict[str, dict[str, bool]] = {}
    on_suction: set[str] = set()
    on_discharge: set[str] = set()
    discharge_reach: dict[str, set[str]] = {}

    mover_ids = [
        nid
        for nid in sorted(adj.keys())
        if (n := net.node_by_id(nid)) is not None and _is_fire_mover(n)
    ]
    sides_of: dict[str, dict[str, set[str]]] = {}
    interior_of: dict[str, dict[str, set[str]]] = {}
    for mid in mover_ids:
        interior: dict[str, set[str]] = {}
        sides_of[mid] = _mover_sides(net, mid, adj, interior_out=interior)
        interior_of[mid] = interior

    def is_entry(node_id: str) -> bool:
        n = net.node_by_id(node_id)
        return (
            n is not None
            and n.role != NodeRole.fixture
            and n.role != NodeRole.plant
            and (n.component is None or n.component == NodeComponent.waterMeter)
            and len(adj.get(node_id, ())) == 1
        )

    def is_inlet_plant(node_id: str) -> bool:
        n = net.node_by_id(node_id)
        return (
            n is not None
            and n.role == NodeRole.plant
            and is_supply_inlet_component(n.component)
        )

    def is_tank_plant(node_id: str) -> bool:
        n = net.node_by_id(node_id)
        return n is not None and n.component in (
            NodeComponent.groundTank,
            NodeComponent.roofTank,
        )

    settled: set[str] = set()
    wait_for_pumped = True
    while len(settled) < len(mover_ids):
        progress = False
        for mid in mover_ids:
            if mid in settled:
                continue
            sides = sides_of[mid]
            interior = interior_of[mid]

            def separated(edge_id: str, _int: dict[str, set[str]] = interior) -> bool:
                target = _int[edge_id]
                return all(k == edge_id or not (v & target) for k, v in _int.items())

            pumped: set[str] = set()
            undecided: set[str] = set()
            entries: set[str] = set()
            for edge_id, reached in sides.items():
                if any(is_entry(x) for x in interior[edge_id]):
                    entries.add(edge_id)
                if any(is_inlet_plant(x) for x in reached) and not any(
                    is_tank_plant(x) for x in reached
                ):
                    entries.add(edge_id)
                for other in reached:
                    if other not in sides_of:
                        continue
                    legs = suction_start.get(other)
                    if legs is None:
                        if other not in settled and not all(
                            other in x for x in sides.values()
                        ):
                            undecided.add(edge_id)
                        continue
                    on_its_discharge = False
                    on_its_suction = False
                    for le, is_suction in legs.items():
                        if mid not in sides_of[other][le]:
                            continue
                        if is_suction:
                            on_its_suction = True
                        else:
                            on_its_discharge = True
                    if on_its_discharge and not on_its_suction:
                        pumped.add(edge_id)

            leg_sides = {
                edge_id
                for edge_id, inner in interior.items()
                if len(sides[edge_id]) == 1
                and all(
                    len(adj.get(nid, ())) <= 2
                    and (nn := net.node_by_id(nid)) is not None
                    and nn.role != NodeRole.fixture
                    for nid in inner
                )
            }
            mnode = net.node_by_id(mid)
            assert mnode is not None
            start, postpone = _mover_suction_start(
                net,
                sides,
                sources,
                pumped_into.get(mid, set()),
                elev,
                mover_floor=mnode.floor_index,
                interior=interior,
                leg_sides=leg_sides,
                pumped_sides=pumped,
                entry_sides=entries,
                undecided_mover_sides=(undecided if wait_for_pumped else set()),
            )
            if postpone:
                continue
            settled.add(mid)
            progress = True
            if start is None or not separated(start):
                continue
            legs_out: dict[str, bool] = {}
            for edge_id, reached in sides.items():
                if not separated(edge_id):
                    continue
                legs_out[edge_id] = edge_id == start
                (on_suction if edge_id == start else on_discharge).update(reached)
                if edge_id == start:
                    continue
                for t in reached:
                    discharge_reach.setdefault(t, set()).update(interior[edge_id])
            suction_start[mid] = legs_out

        if not progress:
            if not wait_for_pumped:
                break
            wait_for_pumped = False
        else:
            wait_for_pumped = True

    discharge_only: dict[str, set[str]] = {
        sid: discharge_reach.get(sid, set())
        for sid in sources
        if sid in on_discharge and sid not in on_suction
    }
    break_tanks: dict[str, set[str]] = {
        sid: discharge_reach.get(sid, set())
        for sid in sources
        if sid in on_discharge and sid in on_suction and is_tank_plant(sid)
    }
    seeds = [
        sid
        for sid in sorted(sources)
        if sid not in destinations and sid not in discharge_only
    ]
    if any(sid not in break_tanks for sid in seeds):
        seeds = [sid for sid in seeds if sid not in break_tanks]

    if not seeds:
        entry_seeds: set[str] = set()
        for m, legs in suction_start.items():
            start_key = next(le for le, is_s in legs.items() if is_s)
            inner_m: dict[str, set[str]] = {}
            _mover_sides(net, m, adj, interior_out=inner_m)
            for nid in inner_m.get(start_key, ()):
                if is_entry(nid):
                    entry_seeds.add(nid)
            for nid in sides_of.get(m, {}).get(start_key, ()):
                if is_inlet_plant(nid):
                    entry_seeds.add(nid)
        seeds.extend(sorted(entry_seeds))

    suction_tanks: set[str] = {
        sid
        for sid in on_suction
        if sid not in on_discharge
        and (n := net.node_by_id(sid)) is not None
        and n.component == NodeComponent.roofTank
    }

    return FireHopSources(
        seeds=seeds,
        destinations=destinations,
        discharge_only=discharge_only,
        suction_start=suction_start,
        suction_tanks=suction_tanks,
        break_tanks=break_tanks,
    )


@dual_kwargs
def fire_source_hops(
    net: Network,
    *,
    elevation_of: Callable[[NetNode], float] | None = None,
) -> dict[str, int]:
    """Round 54 — hops from the nearest fire source across BOTH fire services."""
    adj: dict[str, list[str]] = {}
    for e in net.edges:
        if not _is_fire_service(e.service):
            continue
        adj.setdefault(e.from_id, []).append(e.to_id)
        adj.setdefault(e.to_id, []).append(e.from_id)

    out: dict[str, int] = {}
    queue: list[str] = []
    for sid in fire_hop_sources(net, elevation_of=elevation_of).seeds:
        out[sid] = 0
        queue.append(sid)
    if not queue:
        for nid in sorted(adj.keys()):
            n = net.node_by_id(nid)
            if n is not None and _is_fire_mover(n):
                out[nid] = 0
                queue.append(nid)
    i = 0
    while i < len(queue):
        cur = queue[i]
        i += 1
        for o in adj.get(cur, ()):
            if o in out:
                continue
            out[o] = out[cur] + 1
            queue.append(o)
    return out


@dual_kwargs
def _mirror_peer_pump_rooms_across_services(
    net: Network,
    result: dict[str, EdgeSizing],
    *,
    jockey_leg_flows: Mapping[str, FlowRate] | None = None,
    overridden: set[str] | frozenset[str] = frozenset(),
    parallel_leg_edge_ids_out: set[str] | None = None,
) -> None:
    """Round 70 — mirror peer fire pump rooms over the combined fire network."""
    from .fire_index_friction import fire_systems

    jockey_map = jockey_leg_flows or {}
    adj: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if not _is_fire_service(e.service):
            continue
        adj.setdefault(e.from_id, []).append(e)
        adj.setdefault(e.to_id, []).append(e)
    if not adj:
        return

    def degree(nid: str) -> int:
        return len(adj.get(nid, ()))

    def other(e: NetEdge, nid: str) -> str:
        return e.to_id if e.from_id == nid else e.from_id

    def is_mover(nid: str) -> bool:
        n = net.node_by_id(nid)
        return n is not None and n.component in (NodeComponent.pump, NodeComponent.boosterSet)

    def passable(nid: str) -> bool:
        node = net.node_by_id(nid)
        if node is None:
            return False
        if is_mover(nid):
            return True
        return node.role != NodeRole.fixture and node.role != NodeRole.plant

    tanks0 = [
        n.id
        for n in net.nodes
        if n.component == NodeComponent.groundTank and degree(n.id) == 1
    ]
    if len(tanks0) < 2:
        return
    hop = fire_hop_sources(net)
    excluded: set[str] = (
        set(hop.destinations) | set(hop.break_tanks.keys()) | set(hop.discharge_only.keys())
    )

    # _RoomEdge tuple: (id, from_node, role, jockey_id)
    def leg_from(
        header: str, first: NetEdge
    ) -> tuple[list[tuple[str, str, str, str | None]], str, bool] | None:
        at = header
        e = first
        seen_mover = False
        jockey: str | None = None
        seen: set[str] = {header}
        raw: list[tuple[str, str, bool]] = []
        while True:
            raw.append((e.id, at, seen_mover))
            at = other(e, at)
            if at in seen:
                return None
            seen.add(at)
            if degree(at) != 2:
                break
            if not passable(at):
                return None
            if is_mover(at):
                seen_mover = True
                if at in jockey_map:
                    jockey = at
            prev = e
            e = next(x for x in adj[at] if x.id != prev.id)
        edges = [
            (eid, frm, ("d" if after else "s"), jockey) for eid, frm, after in raw
        ]
        return (edges, at, seen_mover)

    def room_of(t: str) -> list[tuple[str, str, str, str | None]] | None:
        out: list[tuple[str, str, str, str | None]] = []
        at = t
        if len(adj.get(t, ())) != 1:
            return None
        e = adj[t][0]
        seen_mover = False
        seen: set[str] = {t}
        while True:
            out.append((e.id, at, ("d" if seen_mover else "s"), None))
            at = other(e, at)
            if at in seen:
                return None
            seen.add(at)
            if degree(at) == 2:
                if not passable(at):
                    return None
                if is_mover(at):
                    if at in jockey_map:
                        return None
                    seen_mover = True
                prev = e
                e = next(x for x in adj[at] if x.id != prev.id)
                continue
            if degree(at) < 2:
                return None
            if seen_mover:
                return out
            if not passable(at) or is_mover(at):
                return None
            in_edge = e
            legs = [leg_from(at, x) for x in adj[at] if x.id != in_edge.id]
            if len(legs) < 2 or any(l is None or not l[2] for l in legs):
                return None
            valid_legs = [l for l in legs if l is not None]
            exit_node = valid_legs[0][1]
            if (
                any(l[1] != exit_node for l in valid_legs)
                or degree(exit_node) != len(valid_legs) + 1
                or not passable(exit_node)
                or is_mover(exit_node)
            ):
                return None
            if not any(l[0][0][3] is None for l in valid_legs):
                return None
            for l in valid_legs:
                out.extend(l[0])
            leg_ids = {x[0] for l in valid_legs for x in l[0]}
            onward = [x for x in adj[exit_node] if x.id not in leg_ids]
            if len(onward) != 1:
                return None
            e = onward[0]
            at = exit_node
            seen.add(exit_node)
            while True:
                out.append((e.id, at, "d", None))
                at = other(e, at)
                if at in seen:
                    return None
                seen.add(at)
                if degree(at) != 2 or not passable(at) or is_mover(at):
                    break
                prev = e
                e = next(x for x in adj[at] if x.id != prev.id)
            return out

    rooms: dict[str, list[tuple[str, str, str, str | None]]] = {}
    for t in tanks0:
        if t in excluded:
            continue
        r = room_of(t)
        if r is not None:
            rooms[t] = r
    if len(rooms) < 2:
        return

    systems = fire_systems(net)
    groups: dict[int, list[str]] = {}
    for t in sorted(rooms.keys()):
        idx = next((i for i, s in enumerate(systems) if t in s.node_ids), -1)
        if idx >= 0:
            groups.setdefault(idx, []).append(t)

    for tanks in groups.values():
        if len(tanks) < 2:
            continue
        q = 0.0
        bore: dict[str, float] = {}
        for t in tanks:
            for eid, _frm, role, jck in rooms[t]:
                s = result.get(eid)
                if s is None:
                    continue
                key = role if jck is None else f"j{role}"
                if s.diameter.in_millimeters > bore.get(key, 0.0):
                    bore[key] = s.diameter.in_millimeters
                if jck is None and s.flow.cubic_meters_per_second > q:
                    q = s.flow.cubic_meters_per_second
        if q <= 0.0:
            continue

        duty: str | None = None
        for pass_num in (0, 1):
            for t in tanks:
                first_id = rooms[t][0][0]
                s_first = result.get(first_id)
                f = s_first.flow.cubic_meters_per_second if s_first is not None else 0.0
                if f < q - 1e-12:
                    continue
                if (
                    pass_num == 0
                    and parallel_leg_edge_ids_out is not None
                    and first_id in parallel_leg_edge_ids_out
                ):
                    continue
                duty = t
                break
            if duty is not None:
                break

        for t in tanks:
            for eid, frm, role, jck in rooms[t]:
                edge = net.edge_by_id(eid)
                if edge is None:
                    continue
                cur = result.get(eid)
                flow = (
                    FlowRate(q)
                    if jck is None
                    else jockey_map.get(jck, cur.flow if cur is not None else FlowRate(0.0))
                )
                key = role if jck is None else f"j{role}"
                ref_mm = bore.get(
                    key, cur.diameter.in_millimeters if cur is not None else 0.0
                )
                if ref_mm <= 0.0:
                    continue
                keep = cur is not None and eid in overridden
                mm = (
                    cur.diameter.in_millimeters
                    if (keep and cur is not None)
                    else max(ref_mm, cur.diameter.in_millimeters if cur is not None else 0.0)
                )
                raise_flow = cur is None or (
                    cur.flow.cubic_meters_per_second < q - 1e-12
                    if jck is None
                    else abs(
                        cur.flow.cubic_meters_per_second - flow.cubic_meters_per_second
                    )
                    > 1e-12
                )
                grow = cur is None or mm > cur.diameter.in_millimeters + 1e-9
                turn = (cur.flow_from_id if cur is not None else None) != frm
                if t != duty and parallel_leg_edge_ids_out is not None:
                    parallel_leg_edge_ids_out.add(eid)
                if not raise_flow and not grow and not turn:
                    continue
                f_use = flow if raise_flow else cur.flow  # type: ignore[union-attr]
                d_use = Diameter.mm(mm)
                result[eid] = (
                    EdgeSizing(
                        edge_id=eid,
                        service=edge.service,
                        flow=f_use,
                        diameter=d_use,
                        velocity=velocity_from_flow(f_use, d_use),
                        flow_from_id=frm,
                    )
                    if cur is None
                    else cur.with_bore(
                        d_use, velocity_from_flow(f_use, d_use), flow=f_use
                    ).with_flow_from(frm)
                )


_mirrorPeerPumpRoomsAcrossServices = _mirror_peer_pump_rooms_across_services


def _riser_top_spans(
    net: Network,
    service: ServiceType,
    tops: set[str] | frozenset[str],
) -> dict[str, int]:
    """Round 30 r2 — number of storeys each riser top's riser-only chain spans."""
    if not tops:
        return {}
    adj: dict[str, list[str]] = {}
    for e in net.edges:
        if e.service != service or e.kind != EdgeKind.riser:
            continue
        adj.setdefault(e.from_id, []).append(e.to_id)
        adj.setdefault(e.to_id, []).append(e.from_id)
    out: dict[str, int] = {}
    for t in tops:
        tn = net.node_by_id(t)
        top = tn.floor_index if tn is not None else 0
        low = top
        seen: set[str] = {t}
        stack: list[str] = [t]
        while stack:
            nid = stack.pop()
            nn = net.node_by_id(nid)
            f = nn.floor_index if nn is not None else top
            if f < low:
                low = f
            for o in adj.get(nid, ()):
                if o not in seen:
                    seen.add(o)
                    stack.append(o)
        out[t] = top - low
    return out


_riserTopSpans = _riser_top_spans


def _note_riser_ends(
    net: Network,
    e: NetEdge,
    uppers: set[str],
    lowers: set[str],
) -> None:
    """Round 30 — record a riser's upper/lower end by floor (then explicit elevation)."""
    a = net.node_by_id(e.from_id)
    b = net.node_by_id(e.to_id)
    if a is None or b is None:
        return
    if a.floor_index != b.floor_index:
        c = -1 if a.floor_index < b.floor_index else 1
    else:
        ae = a.elevation.meters if a.elevation is not None else 0.0
        be = b.elevation.meters if b.elevation is not None else 0.0
        if ae == be:
            return
        c = -1 if ae < be else 1
    uppers.add(a.id if c > 0 else b.id)
    lowers.add(b.id if c > 0 else a.id)


_noteRiserEnds = _note_riser_ends


def _gravity_outfalls(
    *,
    net: Network,
    service: ServiceType,
    component: list[str],
    root: str,
    degree: Callable[[str], int],
    demand_keys: set[str] | frozenset[str],
    incident: Callable[[str], list[tuple[str, str]]],
) -> list[str]:
    """Round 15 / 60 / 74 — multiple outfalls of a drainage/rainwater component."""
    if service not in (ServiceType.drainage, ServiceType.rainwater):
        return []
    root_node = net.node_by_id(root)
    if (
        root_node is None
        or root_node.role == NodeRole.plant
        or root_node.role == NodeRole.fixture
        or degree(root) != 1
    ):
        return []

    root_elev_m = root_node.elevation.meters if root_node.elevation is not None else 0.0

    def tied_with_root(n: NetNode) -> bool:
        ne = n.elevation.meters if n.elevation is not None else 0.0
        return n.floor_index == root_node.floor_index and ne == root_elev_m

    def rises(edge: NetEdge, from_id: str) -> bool:
        me = net.node_by_id(from_id)
        up = net.node_by_id(edge.to_id if edge.from_id == from_id else edge.from_id)
        if me is None or up is None:
            return False
        if up.floor_index != me.floor_index:
            return up.floor_index > me.floor_index
        ue = up.elevation.meters if up.elevation is not None else 0.0
        me_e = me.elevation.meters if me.elevation is not None else 0.0
        return ue > me_e

    def is_stack_foot(nid: str) -> bool:
        seen: set[str] = {nid}
        queue: list[str] = [nid]
        qi = 0
        while qi < len(queue):
            cur = queue[qi]
            qi += 1
            for edge_id, nxt in incident(cur):
                edge = net.edge_by_id(edge_id)
                if edge is None:
                    continue
                if edge.kind == EdgeKind.riser:
                    if rises(edge, cur):
                        return True
                    continue
                if nxt == root or nxt in seen:
                    continue
                n = net.node_by_id(nxt)
                if (
                    n is None
                    or n.role == NodeRole.plant
                    or n.role == NodeRole.fixture
                    or n.component is not None
                    or nxt in demand_keys
                    or degree(nxt) < 2
                    or not tied_with_root(n)
                ):
                    continue
                seen.add(nxt)
                queue.append(nxt)
        return False

    out: list[NetNode] = [root_node]
    for nid in component:
        if nid == root or degree(nid) != 1 or nid in demand_keys:
            continue
        n = net.node_by_id(nid)
        if (
            n is None
            or n.role == NodeRole.plant
            or n.role == NodeRole.fixture
            or n.component is not None
        ):
            continue
        if not tied_with_root(n) or not is_stack_foot(nid):
            continue
        out.append(n)
    if len(out) < 2:
        return []
    out.sort(key=lambda n: (n.floor_index, n.x, n.y, n.id))
    return [n.id for n in out]


_gravityOutfalls = _gravity_outfalls


def _pick_component_root(
    *,
    component: list[str],
    leaves: list[str],
    degree: Callable[[str], int],
    role_of: Callable[[str], NodeRole | None],
    demand_keys: set[str] | frozenset[str],
    service: ServiceType,
    node_of: Callable[[str], NetNode | None],
    drawn_from_ids: set[str] | frozenset[str],
    riser_end_ids: set[str] | frozenset[str] = frozenset(),
    riser_top_ids: set[str] | frozenset[str] = frozenset(),
    riser_top_span: Mapping[str, int] | None = None,
    neighbours_of: Callable[[str], Iterable[str]] | None = None,
    ejector_pit_ids: set[str] | None = None,
    fire_source_hops_map: Mapping[str, int] | None = None,
    fire_join_ids: set[str] | frozenset[str] = frozenset(),
    fire_discharge_only_ids: Mapping[str, set[str]] | None = None,
    fire_suction_tank_ids: set[str] | frozenset[str] = frozenset(),
    cold_makeup_ids: set[str] | frozenset[str] = frozenset(),
) -> str:
    """Deterministic and physical root-choice ladder for a connected component."""
    top_span = riser_top_span or {}
    hops_map = fire_source_hops_map or {}
    discharge_only = fire_discharge_only_ids or {}

    def neighbours(nid: str) -> Iterable[str]:
        return neighbours_of(nid) if neighbours_of is not None else ()

    highest_first = service == ServiceType.vent

    def height_cmp(a: str, b: str) -> int:
        na, nb = node_of(a), node_of(b)
        fa = na.floor_index if na is not None else 0
        fb = nb.floor_index if nb is not None else 0
        if fa != fb:
            c = -1 if fa < fb else 1
        else:
            ea = na.elevation.meters if (na is not None and na.elevation is not None) else 0.0
            eb = nb.elevation.meters if (nb is not None and nb.elevation is not None) else 0.0
            c = 0 if ea == eb else (-1 if ea < eb else 1)
        return -c if highest_first else c

    def by_height(a: str, b: str) -> int:
        c = height_cmp(a, b)
        if c != 0:
            return c
        return -1 if a < b else (1 if a > b else 0)

    def plant_rank(nid: str) -> int:
        if service.regime == FlowRegime.gravity:
            return 0 if degree(nid) <= 1 else 1
        nn = node_of(nid)
        return _supply_plant_rank(
            _fire_rank_component(nn.component if nn is not None else None, nid, fire_suction_tank_ids),
            degree(nid),
        )

    gravity = service.regime == FlowRegime.gravity

    def is_mover_component(c: NodeComponent | None) -> bool:
        return c in (NodeComponent.pump, NodeComponent.boosterSet)

    def is_pass_through_plant(nid: str) -> bool:
        if not gravity or role_of(nid) != NodeRole.plant:
            return False
        if degree(nid) < 2:
            return False
        nn = node_of(nid)
        comp = nn.component if nn is not None else None
        if comp is None:
            return False
        if comp != NodeComponent.groundTank:
            return True
        if ejector_pit_ids is not None:
            return nid in ejector_pit_ids
        from . import ejector

        def leads_to_mover(m: str) -> bool:
            prev = nid
            cur = m
            seen: set[str] = {nid}
            while cur not in seen:
                seen.add(cur)
                n = node_of(cur)
                if role_of(cur) == NodeRole.plant and is_mover_component(
                    n.component if n is not None else None
                ):
                    return True
                if not ejector.is_ejector_pass_through_node(n) or degree(cur) != 2:
                    return False
                nxt = next((x for x in neighbours(cur) if x != prev), "")
                if not nxt:
                    return False
                prev = cur
                cur = nxt
            return False

        return any(leads_to_mover(m) for m in neighbours(nid))

    def is_inline_mover(nid: str) -> bool:
        if gravity or role_of(nid) != NodeRole.plant or degree(nid) < 2:
            return False
        nn = node_of(nid)
        c = nn.component if nn is not None else None
        return is_mover_component(c) or c in (
            NodeComponent.supplyFan,
            NodeComponent.exhaustFan,
        )

    def is_deferred_plant(nid: str) -> bool:
        if gravity or role_of(nid) != NodeRole.plant:
            return False
        nn = node_of(nid)
        return _is_terminal_air_unit(nn.component if nn is not None else None) or (
            nid in demand_keys
        )

    component_set = set(component)
    plants = [
        nid
        for nid in component
        if role_of(nid) == NodeRole.plant
        and not is_pass_through_plant(nid)
        and not is_inline_mover(nid)
        and not is_deferred_plant(nid)
        and not (
            _is_fire_service(service)
            and any(x in component_set for x in discharge_only.get(nid, ()))
        )
    ]

    def plant_cmp(a: str, b: str) -> int:
        ra, rb = plant_rank(a), plant_rank(b)
        if ra != rb:
            return -1 if ra < rb else 1
        if service == ServiceType.hotWater:
            ca = 0 if a in cold_makeup_ids else 1
            cb = 0 if b in cold_makeup_ids else 1
            if ca != cb:
                return -1 if ca < cb else 1
        return by_height(a, b)

    plants.sort(key=functools.cmp_to_key(plant_cmp))

    inline_sinks_only = (
        gravity
        and bool(plants)
        and all(degree(nid) >= 2 for nid in plants)
        and any(
            role_of(nid) != NodeRole.fixture
            and role_of(nid) != NodeRole.plant
            and nid not in demand_keys
            for nid in leaves
        )
    )

    min_mover_hops = (
        min(hops_map.get(nid, 0) for nid in plants) if plants else 0
    )

    def is_upstream_join(nid: str) -> bool:
        return (
            nid in fire_join_ids
            and role_of(nid) != NodeRole.plant
            and hops_map.get(nid, 1 << 30) < min_mover_hops
        )

    fed_through_other_fire_service = (
        _is_fire_service(service)
        and bool(hops_map)
        and bool(plants)
        and all(
            is_mover_component((nn := node_of(nid)) and nn.component)
            and hops_map.get(nid, 0) > 0
            for nid in plants
        )
        and any(is_upstream_join(nid) for nid in component)
    )

    if plants and not inline_sinks_only and not fed_through_other_fire_service:
        best = node_of(plants[0])
        if (
            service in (ServiceType.coldWater, ServiceType.hotWater)
            and best is not None
            and best.component == NodeComponent.roofTank
            and degree(plants[0]) >= 2
        ):
            meters = [
                nid
                for nid in leaves
                if (mn := node_of(nid)) is not None
                and mn.component == NodeComponent.waterMeter
                and nid not in demand_keys
            ]
            meters.sort(key=functools.cmp_to_key(by_height))
            if meters:
                return meters[0]
        return plants[0]

    if _is_fire_service(service) and hops_map:
        def is_join(nid: str) -> bool:
            return is_upstream_join(nid) if fed_through_other_fire_service else (nid in fire_join_ids)

        mains_entries = sorted(
            nid
            for nid in component
            if hops_map.get(nid) == 0 and role_of(nid) != NodeRole.plant
        )
        if mains_entries:
            return mains_entries[0]

        entries = [
            nid
            for nid in component
            if nid in hops_map
            and role_of(nid) != NodeRole.plant
            and (
                is_join(nid)
                or (role_of(nid) != NodeRole.fixture and nid not in demand_keys)
            )
        ]
        entries.sort(key=lambda nid: (0 if is_join(nid) else 1, hops_map[nid], nid))
        if entries:
            return entries[0]

    def drawn_rank(nid: str) -> int:
        return 0 if nid in drawn_from_ids else 1

    supply = not gravity

    def is_intake_of_terminal_unit(leaf: str) -> bool:
        if gravity or service.regime != FlowRegime.air:
            return False
        n = node_of(leaf)
        if n is None or n.component is not None or n.role != NodeRole.main:
            return False
        prev = leaf
        nbrs = list(neighbours(leaf))
        cur: str | None = nbrs[0] if nbrs else None
        seen: set[str] = {leaf}
        while cur is not None and cur not in seen:
            seen.add(cur)
            cn = node_of(cur)
            c = cn.component if cn is not None else None
            if is_deferred_plant(cur):
                return (cur not in demand_keys) and _is_terminal_air_unit(c)
            is_damper = c in (
                NodeComponent.motorizedDamper,
                NodeComponent.volumeDamper,
                NodeComponent.fireDamper,
            )
            if not is_damper or degree(cur) != 2 or cur in demand_keys:
                return False
            p = prev
            prev = cur
            nxt = next((m for m in neighbours(cur) if m != p), "")
            if not nxt:
                return False
            cur = nxt
        return False

    free_leaves = [
        nid
        for nid in leaves
        if role_of(nid) != NodeRole.fixture
        and nid not in demand_keys
        and not is_pass_through_plant(nid)
        and not is_deferred_plant(nid)
        and not is_intake_of_terminal_unit(nid)
    ]

    def leaf_cmp(a: str, b: str) -> int:
        if supply:
            da, db = drawn_rank(a), drawn_rank(b)
            if da != db:
                return -1 if da < db else 1
            ra = 0 if a in riser_end_ids else 1
            rb = 0 if b in riser_end_ids else 1
            if ra != rb:
                return -1 if ra < rb else 1
            return by_height(a, b)
        h = height_cmp(a, b)
        if h != 0:
            return h
        da, db = drawn_rank(a), drawn_rank(b)
        if da != db:
            return -1 if da < db else 1
        return -1 if a < b else (1 if a > b else 0)

    free_leaves.sort(key=functools.cmp_to_key(leaf_cmp))
    if free_leaves:
        return free_leaves[0]

    if service == ServiceType.vent:
        tops = [
            nid
            for nid in component
            if nid in riser_top_ids
            and role_of(nid) != NodeRole.fixture
            and nid not in demand_keys
        ]

        def top_cmp(a: str, b: str) -> int:
            sa, sb = top_span.get(a, 0), top_span.get(b, 0)
            if sa != sb:
                return -1 if sb < sa else 1
            return by_height(a, b)

        tops.sort(key=functools.cmp_to_key(top_cmp))
        if tops:
            return tops[0]

    movers = [nid for nid in component if is_inline_mover(nid)]
    movers.sort(key=functools.cmp_to_key(by_height))
    if movers:
        return movers[0]

    deferred_plants = [
        nid
        for nid in component
        if is_deferred_plant(nid) and not is_pass_through_plant(nid)
    ]

    def deferred_cmp(a: str, b: str) -> int:
        da = 1 if a in demand_keys else 0
        db = 1 if b in demand_keys else 0
        if da != db:
            return -1 if da < db else 1
        return by_height(a, b)

    deferred_plants.sort(key=functools.cmp_to_key(deferred_cmp))
    if deferred_plants:
        return deferred_plants[0]

    hub: str | None = None
    hub_degree = 1
    for nid in component:
        d = degree(nid)
        if d <= 1:
            continue
        if role_of(nid) == NodeRole.fixture or nid in demand_keys:
            continue
        if hub is None or d > hub_degree or (d == hub_degree and nid < hub):
            hub = nid
            hub_degree = d
    if hub is not None:
        return hub
    if leaves:
        return min(leaves)
    return min(component)


_pickComponentRoot = _pick_component_root


@dual_kwargs
def service_component_roots(
    net: Network,
    service: ServiceType,
    *,
    demand_node_ids: set[str] | frozenset[str] = frozenset(),
) -> dict[str, str]:
    """The source ROOT of every connected component of service, keyed by member node id."""
    adjacency: dict[str, list[str]] = {}
    nodes: list[str] = []
    nodes_set: set[str] = set()
    drawn_from_ids: set[str] = set()
    riser_end_ids: set[str] = set()
    riser_uppers: set[str] = set()
    riser_lowers: set[str] = set()
    for e in net.edges:
        if e.service != service:
            continue
        for endpoint in (e.from_id, e.to_id):
            if endpoint not in nodes_set:
                nodes_set.add(endpoint)
                nodes.append(endpoint)
        drawn_from_ids.add(e.from_id)
        if e.kind == EdgeKind.riser:
            riser_end_ids.add(e.from_id)
            riser_end_ids.add(e.to_id)
            _note_riser_ends(net, e, riser_uppers, riser_lowers)
        adjacency.setdefault(e.from_id, []).append(e.to_id)
        adjacency.setdefault(e.to_id, []).append(e.from_id)

    def degree(nid: str) -> int:
        return len(adjacency.get(nid, ()))

    def role_of(nid: str) -> NodeRole | None:
        nn = net.node_by_id(nid)
        return nn.role if nn is not None else None

    riser_tops = riser_uppers - riser_lowers
    riser_top_span = (
        _riser_top_spans(net, service, riser_tops)
        if service == ServiceType.vent
        else {}
    )

    fire_hops = fire_source_hops(net) if _is_fire_service(service) else {}
    fire_hop_info = fire_hop_sources(net) if _is_fire_service(service) else None
    fire_discharge_only: dict[str, set[str]] = (
        {}
        if fire_hop_info is None
        else {**fire_hop_info.discharge_only, **fire_hop_info.break_tanks}
    )
    fire_joins = fire_service_join_nodes(net) if _is_fire_service(service) else set()
    cold_makeup: set[str] = (
        {
            endpoint
            for e in net.edges
            if e.service == ServiceType.coldWater
            for endpoint in (e.from_id, e.to_id)
        }
        if service == ServiceType.hotWater
        else set()
    )

    out: dict[str, str] = {}
    seen: set[str] = set()
    for start in nodes:
        if start in seen:
            continue
        component: list[str] = []
        stack: list[str] = [start]
        seen.add(start)
        while stack:
            nid = stack.pop()
            component.append(nid)
            for other in adjacency.get(nid, ()):
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        root = _pick_component_root(
            component=component,
            leaves=[nid for nid in component if degree(nid) == 1],
            degree=degree,
            role_of=role_of,
            demand_keys=demand_node_ids,
            service=service,
            node_of=net.node_by_id,
            drawn_from_ids=drawn_from_ids,
            riser_end_ids=riser_end_ids,
            riser_top_ids=riser_tops,
            riser_top_span=riser_top_span,
            neighbours_of=lambda nid: adjacency.get(nid, ()),
            ejector_pit_ids=ejector_pit_ids_for(net, service),
            fire_source_hops_map=fire_hops,
            fire_join_ids=fire_joins,
            fire_discharge_only_ids=fire_discharge_only,
            fire_suction_tank_ids=(
                fire_hop_info.suction_tanks if fire_hop_info is not None else set()
            ),
            cold_makeup_ids=cold_makeup,
        )
        for nid in component:
            out[nid] = root
    return out


export_camel_aliases(globals())
