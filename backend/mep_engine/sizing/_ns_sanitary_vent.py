"""Sanitary/vent DFU sizing, stack/gravity clamps, uniform vent stacks, air open boundaries, and fire test-line chains.

Ported verbatim from packages/mechx_engine/lib/sizing/network_sizing.dart
(lines 6621-7278 and lines 9347-10388).
Re-exported by network_sizing.py.
"""
from __future__ import annotations

import math
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from ..hydraulics import manning_velocity
from ..network.biconnected import cycle_blocks
from ..network.network import (
    EdgeKind,
    FlowRegime,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
)
from ..standards.sni import FlushSystem
from ..units import Diameter, FlowRate, Length, Velocity
from ._ns_basics import _K_DIAMETER_EPS_M, apply_size_override
from ._ns_roots import _is_fire_mover, _is_fire_service, _mover_sides, fire_hop_sources
from ._types import (
    EdgeSizing,
    SizingContext,
    dual_dataclass,
    dual_kwargs,
    export_camel_aliases,
)

_kDiameterEpsM: float = _K_DIAMETER_EPS_M


@dual_kwargs
def _size_sanitary_edge(
    edge: NetEdge,
    dfu: float,
    ctx: SizingContext,
    *,
    water_closet_count: int = 0,
    carries_dn50_trap: bool = False,
) -> EdgeSizing:
    from . import drainage_sizing as drain

    is_stack = edge.kind == EdgeKind.riser
    is_vent = edge.service == ServiceType.vent
    # The drain this load needs: the DFU table, floored by the WC count and the
    # DN50-trap rule. Drain edges take it directly; vents take half of it.
    drain_mm = drain.drain_diameter_for_dfu(dfu, is_stack=is_stack).in_millimeters
    wc_floor = drain.min_drain_mm_for_wc_count(water_closet_count, is_stack=is_stack)
    if wc_floor > drain_mm:
        drain_mm = wc_floor
    if carries_dn50_trap and drain_mm < drain.k_min_trap_drain_mm:
        drain_mm = drain.k_min_trap_drain_mm
    d = (
        drain.vent_diameter_for_dfu(dfu, served_drain_mm=drain_mm)
        if is_vent
        else Diameter.mm(drain_mm)
    )
    overloaded = (
        drain.vent_dfu_exceeds_table(dfu)
        if is_vent
        else drain.drain_dfu_exceeds_table(dfu, is_stack=is_stack)
    )
    return _sanitary_edge_sizing(
        edge,
        d,
        ctx,
        code_minimum=d,
        over_capacity=overloaded,
    )


_sizeSanitaryEdge = _size_sanitary_edge


def _is_dn50_trap_node(node: NetNode | None) -> bool:
    """True when node is a terminal whose trap is DN50 minimum (Round 9)."""
    if node is None:
        return False
    if node.component == NodeComponent.floorDrain:
        return True
    f = node.fixture
    if f is None:
        return False
    from . import drainage_sizing as drain

    return bool(drain.is_dn50_trap_fixture(f))


_isDn50TrapNode = _is_dn50_trap_node


def _is_water_closet_node(node: NetNode | None) -> bool:
    """True when node carries a water-closet fixture type (water-drainage-7)."""
    f = node.fixture if node is not None else None
    if f is None:
        return False
    from . import drainage_sizing as drain

    return bool(drain.is_water_closet(f))


_isWaterClosetNode = _is_water_closet_node


@dual_kwargs
def _sanitary_edge_sizing(
    edge: NetEdge,
    diameter: Diameter,
    ctx: SizingContext,
    *,
    stack_raised_for_branch: bool = False,
    code_minimum: Diameter,
    over_capacity: bool = False,
) -> EdgeSizing:
    """Build the EdgeSizing for a sanitary (drainage/vent) edge at an already-chosen diameter."""
    from . import drainage_sizing as drain
    from .drainage_advisory import laid_gravity_slope

    is_vent = edge.service == ServiceType.vent
    v = (
        Velocity(0.0)
        if is_vent
        else manning_velocity(
            manning_n=ctx.drainage_manning_n,
            hydraulic_radius=Length(diameter.meters / 4.0),
            slope=laid_gravity_slope(edge, ctx.drainage_slope, diameter.in_millimeters),
        )
    )
    return EdgeSizing(
        edge_id=edge.id,
        service=edge.service,
        flow=FlowRate(0.0),
        diameter=diameter,
        velocity=v,
        over_capacity=over_capacity,
        stack_raised_for_branch=stack_raised_for_branch,
        self_cleansing_ok=(
            is_vent
            or v.meters_per_second >= drain.k_self_cleansing_velocity_mps
            or diameter.meters <= code_minimum.meters + _K_DIAMETER_EPS_M
        ),
    )


_sanitaryEdgeSizing = _sanitary_edge_sizing


@dual_kwargs
def _floor_relief_vents(
    *,
    net: Network,
    sanitary: dict[str, EdgeSizing],
    ctx: SizingContext,
    edge_ids: Iterable[str],
) -> None:
    """Round 48 — floor relief / yoke vents between a soil stack and its vent stack."""
    drain_riser_mm: dict[str, float] = {}
    vent_riser_mm: dict[str, float] = {}
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        r = x
        while r in parent and parent[r] != r:
            r = parent[r]
        return r

    for e in net.edges:
        if e.kind != EdgeKind.riser:
            continue
        s = sanitary.get(e.id)
        if s is None:
            continue
        if e.service == ServiceType.drainage:
            m = drain_riser_mm
        elif e.service == ServiceType.vent:
            m = vent_riser_mm
        else:
            continue
        mm = s.diameter.in_millimeters
        for n in (e.from_id, e.to_id):
            if mm > m.get(n, 0.0):
                m[n] = mm
        if e.service == ServiceType.drainage:
            parent.setdefault(e.from_id, e.from_id)
            parent.setdefault(e.to_id, e.to_id)
            ra, rb = find(e.from_id), find(e.to_id)
            if ra != rb:
                parent[rb] = ra

    if not drain_riser_mm or not vent_riser_mm:
        return

    def floor_of(nid: str) -> int:
        nn = net.node_by_id(nid)
        return nn.floor_index if nn is not None else 0

    foot_floor: dict[str, int] = {}
    for n in drain_riser_mm.keys():
        g = find(n)
        f = floor_of(n)
        if f < foot_floor.get(g, 1 << 30):
            foot_floor[g] = f

    # Candidate ties: (edge, drainage node, floor_mm) per soil-stack group.
    ties: dict[str, list[tuple[str, str, float]]] = {}
    for eid in sorted(edge_ids):
        e = net.edge_by_id(eid)
        if e is None or e.service != ServiceType.vent or e.kind != EdgeKind.run:
            continue
        if eid not in sanitary:
            continue
        for d, v in ((e.from_id, e.to_id), (e.to_id, e.from_id)):
            soil = drain_riser_mm.get(d)
            stack = vent_riser_mm.get(v)
            if soil is None or stack is None:
                continue
            if d in vent_riser_mm:
                continue  # stack-vent continuation
            ties.setdefault(find(d), []).append((eid, d, soil if soil < stack else stack))
            break

    for g in sorted(ties.keys()):
        lst = ties[g]
        lst.sort(key=lambda item: (floor_of(item[1]), item[0]))
        below = foot_floor.get(g, 0)
        for eid, d, floor_mm in lst:
            f = floor_of(d)
            relieved = f - below
            if f > below:
                below = f
            if relieved < 2:
                continue  # a per-storey branch-vent tie
            s = sanitary[eid]
            if floor_mm <= s.diameter.in_millimeters + 1e-9:
                continue
            e = net.edge_by_id(eid)
            assert e is not None
            sanitary[eid] = _sanitary_edge_sizing(
                e,
                Diameter.mm(floor_mm),
                ctx,
                code_minimum=Diameter.mm(floor_mm),
                over_capacity=s.over_capacity,
            )


_floorReliefVents = _floor_relief_vents


@dual_kwargs
def _floor_vent_stack_lengths(
    *,
    net: Network,
    sanitary: dict[str, EdgeSizing],
    ctx: SizingContext,
    edge_ids: Iterable[str],
    length_m: Callable[[NetEdge], float],
) -> None:
    """Round 58 / 59 — UPC Table 703.2 maximum developed length per vent stack."""
    sorted_ids = sorted(edge_ids)
    risers: list[NetEdge] = []
    for eid in sorted_ids:
        e = net.edge_by_id(eid)
        if (
            e is not None
            and e.kind == EdgeKind.riser
            and e.service == ServiceType.vent
            and eid in sanitary
        ):
            risers.append(e)
    if not risers:
        return

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        r = x
        while r in parent and parent[r] != r:
            r = parent[r]
        parent[x] = r
        return r

    for e in risers:
        parent.setdefault(e.from_id, e.from_id)
        parent.setdefault(e.to_id, e.to_id)
        a, b = find(e.from_id), find(e.to_id)
        if a != b:
            parent[a] = b

    # Round 59 — offset vent stacks joined through bare degree-2 bend nodes.
    group_nodes: dict[str, list[str]] = {}
    for nid in list(parent.keys()):
        group_nodes.setdefault(find(nid), []).append(nid)

    def floor_of(nid: str) -> int:
        nn = net.node_by_id(nid)
        return nn.floor_index if nn is not None else 0

    lo_f: dict[str, int] = {}
    hi_f: dict[str, int] = {}
    for g_key, g_val in group_nodes.items():
        lo_f[g_key] = min(floor_of(nid) for nid in g_val)
        hi_f[g_key] = max(floor_of(nid) for nid in g_val)

    vent_runs: dict[str, list[NetEdge]] = {}
    for eid in sorted_ids:
        e = net.edge_by_id(eid)
        if (
            e is None
            or e.kind != EdgeKind.run
            or e.service != ServiceType.vent
            or eid not in sanitary
        ):
            continue
        vent_runs.setdefault(e.from_id, []).append(e)
        vent_runs.setdefault(e.to_id, []).append(e)

    def is_bare_bend(nid: str) -> bool:
        if nid in parent:
            return False
        n = net.node_by_id(nid)
        return (
            n is not None
            and n.role == NodeRole.main
            and n.component is None
            and len(vent_runs.get(nid, ())) == 2
        )

    offset_runs: dict[str, list[NetEdge]] = {}
    pending_offsets: list[tuple[str, str, list[NetEdge]]] = []
    for g in sorted(group_nodes.keys()):
        for top in sorted(group_nodes[g]):
            if floor_of(top) != hi_f[g]:
                continue
            for first in vent_runs.get(top, ()):
                chain: list[NetEdge] = [first]
                prev = top
                cur = first.to_id if first.from_id == top else first.from_id
                seen: set[str] = {top}
                while is_bare_bend(cur) and cur not in seen:
                    seen.add(cur)
                    nxt = next(x for x in vent_runs[cur] if x.id != chain[-1].id)
                    chain.append(nxt)
                    prev = cur
                    cur = nxt.to_id if nxt.from_id == prev else nxt.from_id
                if cur not in parent:
                    continue
                h = find(cur)
                if (
                    h == find(top)
                    or floor_of(cur) != lo_f[h]
                    or floor_of(cur) != floor_of(top)
                ):
                    continue
                pending_offsets.append((top, cur, chain))

    offset_length: dict[str, float] = {}
    for a, b, chain in pending_offsets:
        ra, rb = find(a), find(b)
        if ra == rb:
            continue
        parent[ra] = rb
        offset_length[rb] = offset_length.get(rb, 0.0) + offset_length.pop(ra, 0.0)
        lst = offset_runs.setdefault(rb, [])
        lst.extend(offset_runs.pop(ra, ()))
        lst.extend(chain)
        for x in chain:
            l_val = float(length_m(x))
            if math.isfinite(l_val) and l_val > 0.0:
                offset_length[rb] = offset_length.get(rb, 0.0) + l_val

    group_length: dict[str, float] = {}
    for e in risers:
        g = find(e.from_id)
        l_val = float(length_m(e))
        if math.isfinite(l_val) and l_val > 0.0:
            group_length[g] = group_length.get(g, 0.0) + l_val
    for o_key, o_val in offset_length.items():
        g = find(o_key)
        group_length[g] = group_length.get(g, 0.0) + o_val

    offset_run_group: dict[str, str] = {}
    for o_key, o_edges in offset_runs.items():
        fo = find(o_key)
        for x in o_edges:
            offset_run_group[x.id] = fo

    from . import drainage_sizing as drain

    target_edges: list[NetEdge] = [*risers]
    for eid in sorted(offset_run_group.keys()):
        e_obj = net.edge_by_id(eid)
        assert e_obj is not None
        target_edges.append(e_obj)

    for e in target_edges:
        g_id = offset_run_group.get(e.id)
        if g_id is None:
            g_id = find(e.from_id)
        total = group_length.get(g_id, 0.0)
        if total <= 0.0:
            continue
        s = sanitary[e.id]
        mm = s.diameter.in_millimeters
        need = drain.vent_diameter_for_length(mm, total)
        exceeds = drain.vent_length_exceeds_table(total)
        if need <= mm + 1e-9 and not exceeds:
            continue
        d = Diameter.mm(need if need > mm else mm)
        sanitary[e.id] = _sanitary_edge_sizing(
            e,
            d,
            ctx,
            stack_raised_for_branch=s.stack_raised_for_branch,
            code_minimum=d,
            over_capacity=(s.over_capacity or exceeds),
        )


_floorVentStackLengths = _floor_vent_stack_lengths


def _clamp_drainage_stacks_to_branches(
    *,
    net: Network,
    sanitary: dict[str, EdgeSizing],
    edge_parents: Mapping[str, str] | None = None,
    edgeParents: Mapping[str, str] | None = None,
    ctx: SizingContext,
    service: ServiceType = ServiceType.drainage,
    raise_fn: Callable[[NetEdge, EdgeSizing, Diameter, EdgeSizing | None], EdgeSizing]
    | None = None,
    raiseFn: Callable[[NetEdge, EdgeSizing, Diameter, EdgeSizing | None], EdgeSizing]
    | None = None,
    raise_sizing: Callable[
        [NetEdge, EdgeSizing, Diameter, EdgeSizing | None], EdgeSizing
    ]
    | None = None,
    raiseSizing: Callable[
        [NetEdge, EdgeSizing, Diameter, EdgeSizing | None], EdgeSizing
    ]
    | None = None,
    **kwargs: Any,
) -> None:
    """N17 — clamp drainage / rainwater stacks so no stack segment sizes below a branch feeding it."""
    parents = edge_parents if edge_parents is not None else edgeParents
    if parents is None:
        raise TypeError(
            "_clamp_drainage_stacks_to_branches requires 'edge_parents' (or 'edgeParents')"
        )
    raiser = (
        raise_fn
        or raiseFn
        or raise_sizing
        or raiseSizing
        or kwargs.pop("raise", None)
    )
    if kwargs:
        unexpected = ", ".join(repr(k) for k in kwargs.keys())
        raise TypeError(
            f"_clamp_drainage_stacks_to_branches got unexpected keyword argument(s): {unexpected}"
        )

    child_edges_at: dict[str, list[str]] = {}
    for eid, parent_node in parents.items():
        child_edges_at.setdefault(parent_node, []).append(eid)

    def away_node_of(e: NetEdge) -> str:
        root_side = parents.get(e.id)
        return e.to_id if e.from_id == root_side else e.from_id

    memo: dict[str, float] = {}
    governing_of: dict[str, str | None] = {}

    def effective_mm(edge_id: str) -> float:
        cached = memo.get(edge_id)
        if cached is not None:
            return cached
        edge = net.edge_by_id(edge_id)
        assert edge is not None
        max_mm = sanitary[edge_id].diameter.in_millimeters
        governing: str | None = None
        for child_id in child_edges_at.get(away_node_of(edge), ()):
            child = net.edge_by_id(child_id)
            if child is None or child.service != service or child_id not in sanitary:
                continue
            is_riser = child.kind == EdgeKind.riser
            child_mm = (
                effective_mm(child_id)
                if is_riser
                else sanitary[child_id].diameter.in_millimeters
            )
            if child_mm > max_mm:
                max_mm = child_mm
                governing = governing_of[child_id] if is_riser else child_id
        memo[edge_id] = max_mm
        governing_of[edge_id] = governing
        return max_mm

    for edge_id in parents.keys():
        edge = net.edge_by_id(edge_id)
        if (
            edge is None
            or edge.kind != EdgeKind.riser
            or edge.service != service
            or edge_id not in sanitary
        ):
            continue
        base = sanitary[edge_id].diameter.in_millimeters
        effective = effective_mm(edge_id)
        if effective > base and raiser is not None:
            gov = governing_of.get(edge_id)
            sanitary[edge_id] = raiser(
                edge,
                sanitary[edge_id],
                Diameter.mm(effective),
                None if gov is None else sanitary.get(gov),
            )
        elif effective > base:
            sanitary[edge_id] = _sanitary_edge_sizing(
                edge,
                Diameter.mm(effective),
                ctx,
                stack_raised_for_branch=True,
                over_capacity=sanitary[edge_id].over_capacity,
                code_minimum=Diameter.mm(effective),
            )


_clampDrainageStacksToBranches = _clamp_drainage_stacks_to_branches


@dual_kwargs
def _clamp_gravity_no_reducer(
    *,
    net: Network,
    result: dict[str, EdgeSizing],
    edge_flow_from: Mapping[str, str],
    size_overrides: Mapping[str, Diameter],
    ctx: SizingContext,
) -> None:
    """Round 25 / 35 — IPC 704.2 no-reducer-in-direction-of-flow clamp on gravity networks."""

    def is_gravity(s: ServiceType) -> bool:
        return s in (ServiceType.drainage, ServiceType.rainwater)

    def stops_propagation(node_id: str) -> bool:
        n = net.node_by_id(node_id)
        if n is None:
            return True
        if n.role == NodeRole.plant:
            return True
        return n.component in (
            NodeComponent.pump,
            NodeComponent.boosterSet,
            NodeComponent.groundTank,
        )

    arriving: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if not is_gravity(e.service) or e.id not in result:
            continue
        frm = edge_flow_from.get(e.id)
        if frm is None:
            continue
        to = e.to_id if frm == e.from_id else e.from_id
        arriving.setdefault(to, []).append(e)

    memo_up: dict[str, tuple[float, str | None]] = {}
    busy: set[str] = set()

    def upstream(e: NetEdge) -> tuple[float, str | None]:
        cached = memo_up.get(e.id)
        if cached is not None:
            return cached
        if e.id in busy:
            return (0.0, None)
        busy.add(e.id)
        m = 0.0
        gov: str | None = None
        frm = edge_flow_from.get(e.id)
        if frm is not None and not stops_propagation(frm):
            for up in arriving.get(frm, ()):
                if up.id == e.id or up.service != e.service:
                    continue
                own = result[up.id].diameter.meters
                above = upstream(up)
                eff = max(own, above[0])
                if eff > m + _K_DIAMETER_EPS_M:
                    m = eff
                    gov = up.id if own >= eff - _K_DIAMETER_EPS_M else above[1]
        busy.remove(e.id)
        res = (m, gov)
        memo_up[e.id] = res
        return res

    raises: dict[str, tuple[float, str | None]] = {}
    for e in net.edges:
        if not is_gravity(e.service):
            continue
        sized = result.get(e.id)
        if sized is None or edge_flow_from.get(e.id) is None:
            continue
        up = upstream(e)
        if up[0] > sized.diameter.meters + _K_DIAMETER_EPS_M:
            raises[e.id] = up

    for eid, (up_m, gov_id) in raises.items():
        e = net.edge_by_id(eid)
        assert e is not None
        sized = result[e.id]
        if e.id in size_overrides:
            result[e.id] = sized.with_gravity_flags(below_minimum=True)
            continue
        raised = Diameter(up_m)
        governing = None if gov_id is None else result.get(gov_id)
        nxt = apply_size_override(
            sized,
            raised,
            ctx=ctx,
            edge=e,
            code_minimum=raised,
            manning_run=(
                e.service == ServiceType.rainwater and e.kind != EdgeKind.riser
            ),
        ).with_gravity_flags(raised=True)
        if (
            e.service == ServiceType.rainwater
            and nxt.over_capacity
            and governing is not None
            and not governing.over_capacity
            and governing.flow.cubic_meters_per_second
            >= sized.flow.cubic_meters_per_second * (1.0 - 1e-9)
            and raised.meters >= governing.diameter.meters - _K_DIAMETER_EPS_M
        ):
            nxt = EdgeSizing(
                edge_id=nxt.edge_id,
                service=nxt.service,
                flow=nxt.flow,
                diameter=nxt.diameter,
                velocity=nxt.velocity,
                over_capacity=False,
                stack_raised_for_branch=nxt.stack_raised_for_branch,
                flow_from_id=nxt.flow_from_id,
                self_cleansing_ok=nxt.self_cleansing_ok,
                loop_unbalanced=nxt.loop_unbalanced,
                demand_curve_extrapolated=nxt.demand_curve_extrapolated,
                below_code_minimum=nxt.below_code_minimum,
            )
        result[e.id] = nxt


_clampGravityNoReducer = _clamp_gravity_no_reducer


@dual_dataclass
class _StandbyLeg:
    """One standby leg of a duty/standby parallel set (Round 13)."""

    edge_ids: list[str]
    from_node_ids: list[str]
    duty_edge_ids: list[str]

    def __hash__(self) -> int:
        return hash(
            (
                tuple(self.edge_ids),
                tuple(self.from_node_ids),
                tuple(self.duty_edge_ids),
            )
        )


@dual_kwargs
def flush_system_for_root(
    net: Network,
    service: ServiceType,
    root_id: str,
    flush_valve_node_ids: set[str] | frozenset[str],
) -> FlushSystem:
    """Round 27 — demand-curve branch of the service component containing root_id."""
    if service != ServiceType.coldWater or not flush_valve_node_ids:
        return FlushSystem.flushTank
    adj: dict[str, list[str]] = {}
    for e in net.edges:
        if e.service != service:
            continue
        adj.setdefault(e.from_id, []).append(e.to_id)
        adj.setdefault(e.to_id, []).append(e.from_id)
    seen: set[str] = {root_id}
    stack: list[str] = [root_id]
    while stack:
        n = stack.pop()
        if n in flush_valve_node_ids:
            return FlushSystem.flushValve
        for m in adj.get(n, ()):
            if m not in seen:
                seen.add(m)
                stack.append(m)
    return FlushSystem.flushTank


@dual_kwargs
def _uniform_vent_stacks(
    net: Network,
    units: Mapping[str, float],
    *,
    edge_parent: Mapping[str, str] | None = None,
) -> dict[str, float]:
    """Round 12 / 25 / 26 / 27 / 30 — uniform DFU load per connected vertical vent stack."""
    risers: list[NetEdge] = [
        e
        for eid in units.keys()
        if (e := net.edge_by_id(eid)) is not None
        and e.kind == EdgeKind.riser
        and e.service == ServiceType.vent
    ]
    if not risers:
        return dict(units)

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        r = x
        while r in parent and parent[r] != r:
            r = parent[r]
        parent[x] = r
        return r

    def union(e: NetEdge) -> None:
        parent.setdefault(e.from_id, e.from_id)
        parent.setdefault(e.to_id, e.to_id)
        ra, rb = find(e.from_id), find(e.to_id)
        if ra != rb:
            parent[ra] = rb

    for e in risers:
        union(e)

    drain_nodes: set[str] = set()
    drain_stack_nodes: set[str] = set()
    for e in net.edges:
        if e.service != ServiceType.drainage:
            continue
        drain_nodes.add(e.from_id)
        drain_nodes.add(e.to_id)
        if e.kind == EdgeKind.riser:
            drain_stack_nodes.add(e.from_id)
            drain_stack_nodes.add(e.to_id)

    parent_keys = list(parent.keys())
    branch_groups: set[str] = {
        find(n)
        for n in parent_keys
        if n in drain_nodes and n not in drain_stack_nodes
    }

    def stack_end(n: str) -> bool:
        return n in parent and find(n) not in branch_groups

    group_bottom: dict[str, int] = {}
    group_top: dict[str, int] = {}
    for n in parent_keys:
        nn = net.node_by_id(n)
        if nn is None:
            continue
        f = nn.floor_index
        g = find(n)
        if f < group_bottom.get(g, f + 1):
            group_bottom[g] = f
        if f > group_top.get(g, f - 1):
            group_top[g] = f

    riser_group_of: dict[str, str] = {n: find(n) for n in parent_keys}

    vent_degree: dict[str, int] = {}
    vent_run_count: dict[str, int] = {}
    vent_adj: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if e.service != ServiceType.vent:
            continue
        for n in (e.from_id, e.to_id):
            vent_degree[n] = vent_degree.get(n, 0) + 1
            vent_adj.setdefault(n, []).append(e)
            if e.kind != EdgeKind.riser:
                vent_run_count[n] = vent_run_count.get(n, 0) + 1

    group_touches_drain: set[str] = {
        riser_group_of[n] for n in parent_keys if n in drain_nodes
    }

    def offset_link(lower: str, upper: str) -> bool:
        if not stack_end(lower) or not stack_end(upper):
            return False
        gl, gu = riser_group_of[lower], riser_group_of[upper]
        if gl == gu:
            return False
        nl, nu = net.node_by_id(lower), net.node_by_id(upper)
        fl = nl.floor_index if nl is not None else None
        fu = nu.floor_index if nu is not None else None
        if fl is None or fu is None or fl != fu:
            return False
        if gu not in group_touches_drain and vent_run_count.get(upper, 0) >= 2:
            return False
        return fl == group_top.get(gl) and fu == group_bottom.get(gu)

    def bare_bend(n: str) -> bool:
        if n in parent or n in drain_nodes:
            return False
        if vent_degree.get(n) != 2 or vent_run_count.get(n) != 2:
            return False
        node = net.node_by_id(n)
        return (
            node is not None
            and node.component is None
            and node.role == NodeRole.main
        )

    chains: list[tuple[str, str, NetEdge, NetEdge, list[NetEdge]]] = []
    seen_run: set[str] = set()
    run_ids = sorted(
        eid
        for eid in units.keys()
        if (e := net.edge_by_id(eid)) is not None
        and e.kind != EdgeKind.riser
        and e.service == ServiceType.vent
    )

    def extend(frm: str, via: NetEdge) -> tuple[str, NetEdge, list[NetEdge]]:
        node = via.to_id if via.from_id == frm else via.from_id
        edge = via
        path: list[NetEdge] = []
        seen: set[str] = {frm}
        while bare_bend(node) and node not in seen:
            seen.add(node)
            nxt = next(x for x in vent_adj[node] if x.id != edge.id)
            if nxt.id not in units:
                break
            path.append(nxt)
            edge = nxt
            node = nxt.to_id if nxt.from_id == node else nxt.from_id
        return (node, edge, path)

    for eid in run_ids:
        if eid in seen_run:
            continue
        e0 = net.edge_by_id(eid)
        assert e0 is not None
        v_node, ev, pv = extend(e0.from_id, e0)
        u_node, eu, pu = extend(e0.to_id, e0)
        edges = [*reversed(pu), e0, *pv]
        for x in edges:
            seen_run.add(x.id)
        chains.append((u_node, v_node, eu, ev, edges))

    for c_u, c_v, _eu, _ev, _edges in chains:
        for a, b in ((c_u, c_v), (c_v, c_u)):
            g_a = riser_group_of.get(a)
            if g_a is not None and b in drain_nodes:
                group_touches_drain.add(g_a)

    def base_end(n: str) -> bool:
        nn = net.node_by_id(n)
        return (
            stack_end(n)
            and (nn.floor_index if nn is not None else None)
            == group_bottom.get(find(n))
        )

    def base_link(vent_end: str, other: str) -> bool:
        return (
            base_end(vent_end)
            and other not in parent
            and other in drain_stack_nodes
        )

    stack_runs: list[NetEdge] = [
        x
        for c_u, c_v, _eu, _ev, c_edges in chains
        if (
            offset_link(c_u, c_v)
            or offset_link(c_v, c_u)
            or base_link(c_u, c_v)
            or base_link(c_v, c_u)
        )
        for x in c_edges
    ]

    headers = [
        (c_u, c_v, c_eu, c_ev, c_edges)
        for c_u, c_v, c_eu, c_ev, c_edges in chains
        if (
            stack_end(c_u)
            and stack_end(c_v)
            and riser_group_of[c_u] != riser_group_of[c_v]
            and not offset_link(c_u, c_v)
            and not offset_link(c_v, c_u)
        )
    ]

    def floor_of(n: str) -> int | None:
        nn = net.node_by_id(n)
        return nn.floor_index if nn is not None else None

    def continues_above(g: str, f: int) -> bool:
        for r in risers:
            if riser_group_of.get(r.from_id) != g:
                continue
            fa, fb = floor_of(r.from_id), floor_of(r.to_id)
            if fa is not None and fb is not None and min(fa, fb) >= f:
                return True
        return False

    def receives(header: NetEdge, j: str) -> bool:
        p = edge_parent.get(header.id) if edge_parent is not None else None
        if p is not None:
            return p == j
        f = floor_of(j)
        return f is not None and continues_above(riser_group_of[j], f)

    junction_floor: dict[str, int] = {}
    header_load_at: dict[str, float] = {}
    drained_bound: dict[str, float] = {}
    for c_u, c_v, c_eu, c_ev, c_edges in headers:
        if edge_parent is not None and any(x.id not in edge_parent for x in c_edges):
            continue
        for j, ej in ((c_u, c_eu), (c_v, c_ev)):
            g = riser_group_of[j]
            f = floor_of(j)
            if f is None:
                continue
            if not receives(ej, j):
                drained_bound[g] = max(drained_bound.get(g, 0.0), units[ej.id])
                continue
            if f <= group_bottom.get(g, f):
                continue
            if f < junction_floor.get(g, f + 1):
                junction_floor[g] = f
            header_load_at[g] = header_load_at.get(g, 0.0) + units[ej.id]

    def vtr_leaf(n: str) -> bool:
        node = net.node_by_id(n)
        return (
            vent_degree.get(n) == 1
            and n not in drain_nodes
            and node is not None
            and node.component is None
            and node.role == NodeRole.main
        )

    if edge_parent is not None:
        for c_u, c_v, c_eu, c_ev, _c_edges in chains:
            for j, ej, o in ((c_u, c_eu, c_v), (c_v, c_ev, c_u)):
                if not stack_end(j) or o in parent or o in drain_nodes:
                    continue
                if vtr_leaf(o):
                    continue
                g = riser_group_of[j]
                fj = floor_of(j)
                if fj != group_top.get(g):
                    continue
                p = edge_parent.get(ej.id)
                if p is None or p == j:
                    continue
                load = units[ej.id] - (
                    header_load_at.get(g, 0.0)
                    if junction_floor.get(g) == fj
                    else 0.0
                )
                drained_bound[g] = max(drained_bound.get(g, 0.0), load)

    def above_junction(e: NetEdge) -> bool:
        g = riser_group_of.get(e.from_id)
        jf = None if g is None else junction_floor.get(g)
        if jf is None:
            return False
        fa, fb = floor_of(e.from_id), floor_of(e.to_id)
        if fa is None or fb is None:
            return False
        return min(fa, fb) >= jf

    shared = [e for e in risers if above_junction(e)]
    for e in stack_runs:
        union(e)
    members = [*(e for e in risers if not above_junction(e)), *stack_runs]
    if len(members) + len(shared) < 2:
        return dict(units)

    stack_max: dict[str, float] = {}
    for e in members:
        k = find(e.from_id)
        v_val = units[e.id]
        if v_val > stack_max.get(k, 0.0):
            stack_max[k] = v_val
    for g, v_val in drained_bound.items():
        k = find(g)
        if k in stack_max and v_val > stack_max[k]:
            stack_max[k] = v_val
    for e in shared:
        k = find(e.from_id)
        rg = riser_group_of.get(e.from_id)
        own = max(
            0.0,
            units[e.id] - (header_load_at.get(rg, 0.0) if rg is not None else 0.0),
        )
        if own > stack_max.get(k, 0.0):
            stack_max[k] = own

    def vtr_run_link(top: str, leaf: str) -> bool:
        if not stack_end(top) or leaf in parent:
            return False
        if vent_degree.get(leaf) != 1 or leaf in drain_nodes:
            return False
        ft, fl = floor_of(top), floor_of(leaf)
        rg = riser_group_of.get(top)
        if (
            ft is None
            or ft != fl
            or ft != (group_top.get(rg) if rg is not None else None)
        ):
            return False
        node = net.node_by_id(leaf)
        return (
            node is not None
            and node.component is None
            and node.role == NodeRole.main
        )

    vtr_runs: list[tuple[NetEdge, str]] = []
    for eid in units.keys():
        e = net.edge_by_id(eid)
        if e is None or e.kind == EdgeKind.riser or e.service != ServiceType.vent:
            continue
        if vtr_run_link(e.from_id, e.to_id):
            vtr_runs.append((e, e.from_id))
        elif vtr_run_link(e.to_id, e.from_id):
            vtr_runs.append((e, e.to_id))

    if edge_parent is not None:
        for t in riser_group_of.keys():
            if not stack_end(t):
                continue
            g = riser_group_of[t]
            if floor_of(t) != group_top.get(g):
                continue
            incident = vent_adj.get(t, ())
            if not any(e.kind != EdgeKind.riser for e in incident):
                continue
            is_root = True
            total_sum = 0.0
            for e in incident:
                p = edge_parent.get(e.id)
                u_val = units.get(e.id)
                if p is None or u_val is None:
                    continue
                if p != t:
                    is_root = False
                    break
                total_sum += u_val
            if not is_root:
                continue
            k = find(t)
            if k not in stack_max:
                continue
            jf = junction_floor.get(g)
            ft = floor_of(t)
            own = max(
                0.0,
                total_sum
                - (
                    header_load_at.get(g, 0.0)
                    if (jf is not None and ft is not None and jf <= ft)
                    else 0.0
                ),
            )
            if own > stack_max[k]:
                stack_max[k] = own

    for e, top in vtr_runs:
        k = find(top)
        if k not in stack_max:
            continue
        rg = riser_group_of.get(top)
        own = max(
            0.0,
            units[e.id] - (header_load_at.get(rg, 0.0) if rg is not None else 0.0),
        )
        if own > stack_max[k]:
            stack_max[k] = own

    out = dict(units)
    for e in members:
        out[e.id] = stack_max.get(find(e.from_id), units[e.id])
    for e, top in vtr_runs:
        m_val = stack_max.get(find(top))
        if m_val is not None:
            out[e.id] = max(units[e.id], m_val)
    for e in shared:
        out[e.id] = max(units[e.id], stack_max.get(find(e.from_id), 0.0))
    return out


_uniformVentStacks = _uniform_vent_stacks


def _unpack_bridge_edge(e: Any) -> tuple[str, str, str]:
    if isinstance(e, tuple) and len(e) == 3:
        return (str(e[0]), str(e[1]), str(e[2]))
    if isinstance(e, Mapping):
        eid = e["id"]
        frm = e.get("from", e.get("from_id", e.get("fromId", e.get("from_node"))))
        to = e.get("to", e.get("to_id", e.get("toId", e.get("to_node"))))
        if frm is None or to is None:
            raise TypeError(f"Cannot unpack bridge edge from {e!r}")
        return (str(eid), str(frm), str(to))
    eid = e.id
    frm = getattr(
        e,
        "from_node",
        getattr(
            e,
            "from_id",
            getattr(e, "fromId", getattr(e, "from_", getattr(e, "from", None))),
        ),
    )
    to = getattr(
        e,
        "to_node",
        getattr(e, "to_id", getattr(e, "toId", getattr(e, "to", None))),
    )
    if frm is None or to is None:
        raise TypeError(f"Cannot unpack bridge edge from {e!r}")
    return (str(eid), str(frm), str(to))


@dual_kwargs
def _bridge_far_side_sums(
    *,
    edges: Sequence[Any],
    root: str,
    weight: Mapping[str, float],
) -> dict[str, float]:
    """Iterative Tarjan bridge test returning far-side weight sum per bridge edge."""
    adjacency: dict[str, list[tuple[str, str]]] = {}
    for raw in edges:
        eid, frm, to = _unpack_bridge_edge(raw)
        adjacency.setdefault(frm, []).append((eid, to))
        adjacency.setdefault(to, []).append((eid, frm))

    tin: dict[str, int] = {}
    low: dict[str, int] = {}
    sub: dict[str, float] = {}
    out: dict[str, float] = {}
    timer = 0
    # Frame: (node, via_edge, next_index)
    stack: list[tuple[str, str | None, int]] = []
    parent_of: dict[str, str] = {}
    tin[root] = timer
    low[root] = timer
    timer += 1
    sub[root] = float(weight.get(root, 0.0))
    stack.append((root, None, 0))
    while stack:
        top_node, top_via, top_next = stack.pop()
        links = adjacency.get(top_node, ())
        if top_next < len(links):
            stack.append((top_node, top_via, top_next + 1))
            link_eid, link_other = links[top_next]
            if link_eid == top_via:
                continue
            seen = tin.get(link_other)
            if seen is not None:
                low[top_node] = min(low[top_node], seen)
            else:
                tin[link_other] = timer
                low[link_other] = timer
                timer += 1
                sub[link_other] = float(weight.get(link_other, 0.0))
                parent_of[link_other] = top_node
                stack.append((link_other, link_eid, 0))
            continue
        p = parent_of.get(top_node)
        if p is None:
            continue
        low[p] = min(low[p], low[top_node])
        sub[p] = sub[p] + sub[top_node]
        if low[top_node] > tin[p]:
            assert top_via is not None
            out[top_via] = sub[top_node]
    return out


_bridgeFarSideSums = _bridge_far_side_sums


_AIR_OPEN_BOUNDARY_CACHE: dict[
    int,
    tuple[
        weakref.ref[Network],
        list[NetNode],
        list[NetEdge],
        int,
        int,
        frozenset[str],
    ],
] = {}


def air_open_boundary_leaves(net: Network) -> frozenset[str]:
    """Round 32 — bare air leaves treated by the sizer as an air unit's open boundary."""
    net_id = id(net)
    cached = _AIR_OPEN_BOUNDARY_CACHE.get(net_id)
    if cached is not None:
        ref, c_nodes, c_edges, c_nlen, c_elen, c_res = cached
        if (
            ref() is net
            and c_nodes is net.nodes
            and c_edges is net.edges
            and c_nlen == len(net.nodes)
            and c_elen == len(net.edges)
        ):
            return c_res

    air_edges = [e for e in net.edges if e.service.regime == FlowRegime.air]
    out: set[str] = set()
    if air_edges:
        from .network_sizing import auto_size_network

        auto_size_network(
            Network(nodes=net.nodes, edges=air_edges),
            SizingContext(),
            leaf_demand={
                ServiceType.duct: FlowRate(0.05),
                ServiceType.returnAir: FlowRate(0.05),
                ServiceType.exhaust: FlowRate(0.05),
            },
            node_flow_demand={
                n.id: n.airflow for n in net.nodes if n.airflow is not None
            },
            air_intake_leaves_out=out,
        )
    frozen = frozenset(out)
    try:
        ref = weakref.ref(
            net,
            lambda _r, _k=net_id: _AIR_OPEN_BOUNDARY_CACHE.pop(_k, None),
        )
        _AIR_OPEN_BOUNDARY_CACHE[net_id] = (
            ref,
            net.nodes,
            net.edges,
            len(net.nodes),
            len(net.edges),
            frozen,
        )
    except TypeError:
        pass
    return frozen


@dual_dataclass
class FireTestLine:
    """Round 67 / 72 — a fire pump test / recirculation line."""

    edge_ids: list[str]
    join_id: str
    tank_id: str

    def __hash__(self) -> int:
        return hash((tuple(self.edge_ids), self.join_id, self.tank_id))


class _TestLineMoverIndex:
    """Round 74 — each fire mover's sides on a stripped network + series-chain upstream view."""

    def __init__(
        self,
        stripped: Network,
        hop: Any,
        s_adj: Mapping[str, list[NetEdge]],
    ) -> None:
        if isinstance(hop, Mapping):
            suction_start = hop.get("suction_start", hop.get("suctionStart"))
        else:
            suction_start = getattr(
                hop, "suction_start", getattr(hop, "suctionStart", None)
            )
        assert suction_start is not None
        self._suction_start: dict[str, dict[str, bool]] = suction_start
        self.sides_of: dict[str, dict[str, set[str]]] = {}
        self.interior_of: dict[str, dict[str, set[str]]] = {}
        self._upstream: dict[str, set[str]] = {}
        for mover_id in self._suction_start.keys():
            interior: dict[str, set[str]] = {}
            self.sides_of[mover_id] = _mover_sides(
                stripped, mover_id, s_adj, interior_out=interior
            )
            self.interior_of[mover_id] = interior

    @property
    def sidesOf(self) -> dict[str, dict[str, set[str]]]:
        return self.sides_of

    @property
    def interiorOf(self) -> dict[str, dict[str, set[str]]]:
        return self.interior_of

    @dual_kwargs
    def side_nodes(self, m: str, *, suction: bool) -> set[str]:
        out: set[str] = set()
        for leg_key, is_suct in self._suction_start[m].items():
            if is_suct == suction:
                out.update(self.interior_of[m].get(leg_key, ()))
                if suction:
                    out.update(self.sides_of[m].get(leg_key, ()))
        return out

    sideNodes = side_nodes

    def upstream_of(self, m: str) -> set[str]:
        cached = self._upstream.get(m)
        if cached is not None:
            return cached
        out: set[str] = set()
        queue: list[str] = [m]
        while queue:
            cur = queue.pop()
            suct = self.side_nodes(cur, suction=True)
            for u in self._suction_start.keys():
                if u == m or u in out:
                    continue
                if any(nid in suct for nid in self.side_nodes(u, suction=False)):
                    out.add(u)
                    queue.append(u)
        self._upstream[m] = out
        return out

    upstreamOf = upstream_of

    def on_upstream_suction(self, m: str, node_id: str) -> bool:
        return any(
            node_id in self.side_nodes(u, suction=True)
            and node_id not in self.side_nodes(u, suction=False)
            for u in self.upstream_of(m)
        )

    onUpstreamSuction = on_upstream_suction


@dual_kwargs
def fire_test_line_chains(
    net: Network,
    *,
    elevation_of: Callable[[NetNode], float] | None = None,
) -> list[FireTestLine]:
    """Round 67 / 72 / 74 / 75 — fire pump test / recirculation lines of net."""
    adj: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if not _is_fire_service(e.service):
            continue
        adj.setdefault(e.from_id, []).append(e)
        adj.setdefault(e.to_id, []).append(e)

    def is_tank(n: NetNode | None) -> bool:
        return (
            n is not None
            and n.role == NodeRole.plant
            and n.component in (NodeComponent.groundTank, NodeComponent.roofTank)
        )

    candidates: list[FireTestLine] = []
    for tank in net.nodes:
        if not is_tank(tank):
            continue
        at = adj.get(tank.id, ())
        if len(at) < 2:
            continue
        for first in at:
            chain: list[str] = []
            cur = tank.id
            edge = first
            seen: set[str] = {tank.id}
            join: str | None = None
            while True:
                chain.append(edge.id)
                nxt = edge.to_id if edge.from_id == cur else edge.from_id
                if nxt in seen:
                    break
                seen.add(nxt)
                nn = net.node_by_id(nxt)
                if (
                    nn is None
                    or nn.role == NodeRole.plant
                    or nn.role == NodeRole.fixture
                ):
                    break
                onward = [x for x in adj.get(nxt, ()) if x.id != edge.id]
                if len(onward) >= 2:
                    join = nxt
                    break
                if len(onward) != 1:
                    break
                cur = nxt
                edge = onward[0]
            if join is None:
                continue
            candidates.append(
                FireTestLine(
                    edge_ids=list(reversed(chain)),
                    join_id=join,
                    tank_id=tank.id,
                )
            )

    # Round 72 — closed-loop metering test line / pump bypass to suction header.
    header_candidates: list[tuple[list[str], str, str]] = []
    fire_edges = [
        (e.id, e.from_id, e.to_id)
        for e in net.edges
        if _is_fire_service(e.service)
    ]
    block_of_edge: dict[str, int] = {}
    block_has_mover: set[int] = set()
    blocks = cycle_blocks(fire_edges)
    for i, blk in enumerate(blocks):
        for eid in blk:
            block_of_edge[eid] = i
            e = net.edge_by_id(eid)
            assert e is not None
            for end in (e.from_id, e.to_id):
                n = net.node_by_id(end)
                if n is not None and _is_fire_mover(n):
                    block_has_mover.add(i)

    def pass_node(nid: str) -> bool:
        n = net.node_by_id(nid)
        return (
            n is not None
            and n.role != NodeRole.plant
            and n.role != NodeRole.fixture
            and len(adj.get(nid, ())) == 2
        )

    def junction(nid: str) -> bool:
        n = net.node_by_id(nid)
        return (
            n is not None
            and n.role != NodeRole.plant
            and n.role != NodeRole.fixture
            and len(adj.get(nid, ())) >= 3
        )

    taken: set[str] = set()
    sorted_edges = sorted(
        eid for eid, _, _ in fire_edges if block_of_edge.get(eid) in block_has_mover
    )

    def walk_header(frm: str, e0: NetEdge) -> tuple[list[str], str] | None:
        edges_out: list[str] = []
        cur = frm
        edge = e0
        seen: set[str] = {frm}
        while True:
            edges_out.append(edge.id)
            nxt = edge.to_id if edge.from_id == cur else edge.from_id
            if nxt in seen:
                return None
            seen.add(nxt)
            if not pass_node(nxt):
                return (edges_out, nxt)
            onward = [x for x in adj[nxt] if x.id != edge.id]
            cur = nxt
            edge = onward[0]

    for start_id in sorted_edges:
        if start_id in taken:
            continue
        start = net.edge_by_id(start_id)
        assert start is not None
        fwd = walk_header(start.from_id, start)
        back = walk_header(start.to_id, start)
        if fwd is None or back is None:
            continue
        back_edges, back_end = back
        fwd_edges, fwd_end = fwd
        ordered = [*reversed(back_edges), *fwd_edges[1:]]
        taken.update(ordered)
        a, b = back_end, fwd_end
        if a == b or not junction(a) or not junction(b):
            continue
        header_candidates.append((ordered, a, b))

    if not candidates and not header_candidates:
        return []

    def context(
        strip_ids: set[str],
    ) -> tuple[Network, _TestLineMoverIndex, dict[str, dict[str, bool]]]:
        stripped = Network(
            nodes=net.nodes,
            edges=[e for e in net.edges if e.id not in strip_ids],
        )
        hop = fire_hop_sources(stripped, elevation_of=elevation_of)
        s_adj: dict[str, list[NetEdge]] = {}
        for e in stripped.edges:
            if not _is_fire_service(e.service):
                continue
            s_adj.setdefault(e.from_id, []).append(e)
            s_adj.setdefault(e.to_id, []).append(e)
        ix = _TestLineMoverIndex(stripped, hop, s_adj)
        return (stripped, ix, hop.suction_start)

    def tank_verified(
        c: FireTestLine,
        cx: tuple[Network, _TestLineMoverIndex, dict[str, dict[str, bool]]],
    ) -> bool:
        stripped, ix, suction_start = cx
        for mover_id, legs in suction_start.items():
            interior = ix.interior_of[mover_id]
            sides = ix.sides_of[mover_id]
            suction_reaches_tank = (
                any(
                    is_suct and c.tank_id in sides.get(leg_key, ())
                    for leg_key, is_suct in legs.items()
                )
                or ix.on_upstream_suction(mover_id, c.tank_id)
            )
            discharge_holds_join = any(
                (not is_suct)
                and c.join_id in interior.get(leg_key, ())
                and any(
                    (nn := stripped.node_by_id(nid)) is not None
                    and nn.role == NodeRole.fixture
                    for nid in interior[leg_key]
                )
                for leg_key, is_suct in legs.items()
            )
            if suction_reaches_tank and discharge_holds_join:
                return True
        return False

    def header_verified(
        c: tuple[list[str], str, str],
        cx: tuple[Network, _TestLineMoverIndex, dict[str, dict[str, bool]]],
    ) -> FireTestLine | None:
        c_edges, c_a, c_b = c
        stripped, ix, suction_start = cx
        for mover_id, legs in suction_start.items():
            interior = ix.interior_of[mover_id]
            sides = ix.sides_of[mover_id]

            def on_suction(
                nid: str,
                _legs: dict[str, bool] = legs,
                _int: dict[str, set[str]] = interior,
                _sides: dict[str, set[str]] = sides,
            ) -> bool:
                return any(
                    is_suct
                    and (nid in _int.get(leg_key, ()) or nid in _sides.get(leg_key, ()))
                    for leg_key, is_suct in _legs.items()
                )

            def on_discharge(
                nid: str,
                _legs: dict[str, bool] = legs,
                _int: dict[str, set[str]] = interior,
            ) -> bool:
                return any(
                    (not is_suct) and nid in _int.get(leg_key, ())
                    for leg_key, is_suct in _legs.items()
                )

            def feeds_terminals(
                nid: str,
                _legs: dict[str, bool] = legs,
                _int: dict[str, set[str]] = interior,
            ) -> bool:
                return any(
                    (not is_suct)
                    and nid in _int.get(leg_key, ())
                    and any(
                        (nn := stripped.node_by_id(x)) is not None
                        and nn.role == NodeRole.fixture
                        for x in _int[leg_key]
                    )
                    for leg_key, is_suct in _legs.items()
                )

            for d, s in ((c_a, c_b), (c_b, c_a)):
                if (
                    feeds_terminals(d)
                    and not on_discharge(s)
                    and (on_suction(s) or ix.on_upstream_suction(mover_id, s))
                ):
                    return FireTestLine(
                        edge_ids=(list(c_edges) if d == c_a else list(reversed(c_edges))),
                        join_id=d,
                        tank_id=s,
                    )
        return None

    chain_of: dict[str, set[str]] = {}
    for i, cand in enumerate(candidates):
        chain_of[f"t{i}"] = set(cand.edge_ids)
    for i, hcand in enumerate(header_candidates):
        chain_of[f"h{i}"] = set(hcand[0])

    accepted: dict[str, FireTestLine] = {}

    def judge(
        key: str,
        strip_ids: set[str],
        shared: tuple[Network, _TestLineMoverIndex, dict[str, dict[str, bool]]]
        | None = None,
    ) -> FireTestLine | None:
        cx = shared if shared is not None else context(strip_ids)
        if key.startswith("t"):
            c = candidates[int(key[1:])]
            return c if tank_verified(c, cx) else None
        return header_verified(header_candidates[int(key[1:])], cx)

    ends_of: dict[str, set[str]] = {}
    for i, cand in enumerate(candidates):
        ends_of[f"t{i}"] = {cand.tank_id, cand.join_id}
    for i, hcand in enumerate(header_candidates):
        ends_of[f"h{i}"] = {hcand[1], hcand[2]}

    fire_edge_list = [e for e in net.edges if _is_fire_service(e.service)]

    def components(keys_set: set[str]) -> int:
        gone_edges: set[str] = {eid for k in keys_set for eid in chain_of[k]}
        gone_nodes: set[str] = set()
        for k in keys_set:
            ends_k = ends_of[k]
            for eid in chain_of[k]:
                e = net.edge_by_id(eid)
                assert e is not None
                for n in (e.from_id, e.to_id):
                    if n not in ends_k:
                        gone_nodes.add(n)
        parent: dict[str, str] = {}

        def find(x: str) -> str:
            r = x
            while parent[r] != r:
                r = parent[r]
            c_node = x
            while parent[c_node] != r:
                nx = parent[c_node]
                parent[c_node] = r
                c_node = nx
            return r

        for e in fire_edge_list:
            for n in (e.from_id, e.to_id):
                if n not in gone_nodes:
                    parent.setdefault(n, n)
        count = len(parent)
        for e in fire_edge_list:
            if e.id in gone_edges:
                continue
            ra, rb = find(e.from_id), find(e.to_id)
            if ra != rb:
                parent[ra] = rb
                count -= 1
        return count

    mover_adjacent_memo: dict[str, bool] = {}

    def mover_adjacent(nid: str) -> bool:
        hit = mover_adjacent_memo.get(nid)
        if hit is not None:
            return hit
        res = False
        for e0 in adj.get(nid, ()):
            cur = nid
            edge = e0
            seen: set[str] = {nid}
            while True:
                nxt = edge.to_id if edge.from_id == cur else edge.from_id
                if nxt in seen:
                    break
                seen.add(nxt)
                nn = net.node_by_id(nxt)
                if nn is None:
                    break
                if _is_fire_mover(nn):
                    res = True
                    break
                if (
                    nn.role == NodeRole.plant
                    or nn.role == NodeRole.fixture
                    or len(adj.get(nxt, ())) != 2
                ):
                    break
                cur = nxt
                edge = next(x for x in adj[nxt] if x.id != edge.id)
            if res:
                break
        mover_adjacent_memo[nid] = res
        return res

    def loop_like(key: str) -> bool:
        return all(
            mover_adjacent(n) or is_tank(net.node_by_id(n)) for n in ends_of[key]
        )

    def judge_isolated(key: str, order: list[str]) -> FireTestLine | None:
        strip: set[str] = {key, *accepted.keys()}
        base = components(strip)
        for d in order:
            if d in strip or not loop_like(d):
                continue
            if components({*strip, d}) <= base:
                strip.add(d)
        return judge(key, {eid for k in strip for eid in chain_of[k]})

    keys = list(chain_of.keys())
    reversed_keys = list(reversed(keys))
    grew = True
    while grew:
        grew = False
        for key in keys:
            if key in accepted:
                continue
            line = judge_isolated(key, keys)
            if line is None:
                line = judge_isolated(key, reversed_keys)
            if line is not None:
                accepted[key] = line
                grew = True

    return [accepted[key] for key in keys if key in accepted]


export_camel_aliases(globals())
