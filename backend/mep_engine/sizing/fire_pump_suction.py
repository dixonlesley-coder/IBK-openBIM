"""Round 61 — the fire pump's SUCTION and DISCHARGE pipe + yard hydrant mains.

Ported verbatim from packages/mechx_engine/lib/sizing/fire_pump_suction.dart.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from typing import Any

from ..hydraulics import velocity_from_flow
from ..network.biconnected import cycle_blocks
from ..network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    is_supply_inlet_component,
)
from ..units import Diameter, FlowRate, Velocity
from ._types import (
    EdgeSizing,
    SizingContext,
    dual_dataclass,
    dual_kwargs,
    export_camel_aliases,
)
from . import water_supply_sizing as water
from .fire_standpipe import k_min_yard_main_diameter_mm, k_yard_hydrant_flow_lps

try:
    from ..standards.sni import StandardValue, VerificationStatus
except ImportError:
    from ..standards.profile import StandardValue, VerificationStatus

# NFPA 20 suction velocity limit (m/s) at 150 % of rated flow: 15 ft/s.
k_fire_pump_suction_max_velocity_mps: float = 4.572
kFirePumpSuctionMaxVelocityMps: float = k_fire_pump_suction_max_velocity_mps

# The overload multiple the suction velocity is judged at (NFPA 20: 150 %).
k_fire_pump_suction_overload_factor: float = 1.5
kFirePumpSuctionOverloadFactor: float = k_fire_pump_suction_overload_factor


@dual_dataclass
class FirePumpPipeRow:
    """One row of NFPA 20 Table 4.28(a) — minimum suction / discharge pipe sizes."""

    gpm: float
    suction_mm: float
    discharge_mm: float

    def __iter__(self) -> Iterator[float]:
        yield self.gpm
        yield self.suction_mm
        yield self.discharge_mm


# NFPA 20 Table 4.28(a) — minimum suction / discharge pipe sizes (mm) by rated pump capacity (gpm).
k_fire_pump_pipe_table: list[FirePumpPipeRow] = [
    FirePumpPipeRow(gpm=25.0, suction_mm=25.0, discharge_mm=25.0),
    FirePumpPipeRow(gpm=50.0, suction_mm=40.0, discharge_mm=32.0),
    FirePumpPipeRow(gpm=100.0, suction_mm=50.0, discharge_mm=50.0),
    FirePumpPipeRow(gpm=150.0, suction_mm=65.0, discharge_mm=65.0),
    FirePumpPipeRow(gpm=200.0, suction_mm=80.0, discharge_mm=80.0),
    FirePumpPipeRow(gpm=250.0, suction_mm=90.0, discharge_mm=80.0),
    FirePumpPipeRow(gpm=300.0, suction_mm=100.0, discharge_mm=100.0),
    FirePumpPipeRow(gpm=400.0, suction_mm=100.0, discharge_mm=100.0),
    FirePumpPipeRow(gpm=450.0, suction_mm=125.0, discharge_mm=125.0),
    FirePumpPipeRow(gpm=500.0, suction_mm=125.0, discharge_mm=125.0),
    FirePumpPipeRow(gpm=750.0, suction_mm=150.0, discharge_mm=150.0),
    FirePumpPipeRow(gpm=1000.0, suction_mm=200.0, discharge_mm=150.0),
    FirePumpPipeRow(gpm=1250.0, suction_mm=200.0, discharge_mm=200.0),
    FirePumpPipeRow(gpm=1500.0, suction_mm=200.0, discharge_mm=200.0),
    FirePumpPipeRow(gpm=2000.0, suction_mm=250.0, discharge_mm=200.0),
    FirePumpPipeRow(gpm=2500.0, suction_mm=250.0, discharge_mm=250.0),
    FirePumpPipeRow(gpm=3000.0, suction_mm=300.0, discharge_mm=250.0),
]
kFirePumpPipeTable = k_fire_pump_pipe_table

_GPM_PER_LPS: float = 60.0 / 3.785411784


def fire_pump_pipe_row(flow: FlowRate) -> FirePumpPipeRow:
    """The Table 4.28(a) row for a pump rated at flow."""
    gpm = flow.in_liters_per_second * _GPM_PER_LPS
    for r in k_fire_pump_pipe_table:
        if r.gpm >= gpm - 1e-6:
            return r
    return k_fire_pump_pipe_table[-1]


fire_pump_suction_verify_checklist: list[StandardValue[Any]] = [
    StandardValue(
        k_fire_pump_suction_max_velocity_mps,
        unit="m/s",
        citation="NFPA 20 4.16.6 — fire-pump suction velocity at 150 % flow",
        status=VerificationStatus.notAnSniClause,
        note=(
            "The fire-pump suction pipe keeps <= 15 ft/s (4.57 m/s) with the "
            "pump at 150 % of rated flow (SNI 03-1745 / 03-6570 defer to "
            "NFPA 20); verify the edition adopted."
        ),
    ),
    StandardValue(
        500.0,
        unit="gpm",
        citation="NFPA 20 Table 4.28(a) — minimum suction / discharge sizes",
        status=VerificationStatus.notAnSniClause,
        note=(
            "Fire-pump suction and discharge pipes floor at the Table "
            "4.28(a) size for the rated flow (500 gpm: 5 in / 5 in; 750 gpm: "
            "6 in / 6 in); verify against the adopted NFPA 20 edition."
        ),
    ),
]
firePumpSuctionVerifyChecklist = fire_pump_suction_verify_checklist


def _is_fire(e: NetEdge) -> bool:
    return e.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler)


def _is_mover(n: NetNode | None) -> bool:
    return n is not None and n.component in (
        NodeComponent.pump,
        NodeComponent.boosterSet,
    )


def _series_at_least(mm: float) -> float:
    """Smallest DN of the pressurized pipe series at or above mm."""
    for d in water.standard_pipe_diameters_mm:
        if d >= mm - 1e-9:
            return d
    return water.standard_pipe_diameters_mm[-1]


@dual_kwargs
def raise_fire_pump_suction_and_discharge(
    net: Network,
    sizing: dict[str, EdgeSizing],
    overridden: set[str] | frozenset[str] = frozenset(),
    exclude_edge_ids: set[str] | frozenset[str] = frozenset(),
    stop_node_ids: set[str] | frozenset[str] = frozenset(),
    rated_flow_by_pump: Mapping[str, FlowRate] | None = None,
) -> set[str]:
    """Raise every fire pump's SUCTION and DISCHARGE pipe per NFPA 20."""
    rated_by_pump: Mapping[str, FlowRate] = (
        rated_flow_by_pump if rated_flow_by_pump is not None else {}
    )
    raised: set[str] = set()
    pumps: set[str] = set()
    for e in net.edges:
        if not _is_fire(e):
            continue
        if _is_mover(net.node_by_id(e.from_id)):
            pumps.add(e.from_id)
        if _is_mover(net.node_by_id(e.to_id)):
            pumps.add(e.to_id)
    pumps.difference_update(stop_node_ids)
    if not pumps:
        return raised

    adj: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if not _is_fire(e) or e.id in exclude_edge_ids:
            continue
        adj.setdefault(e.from_id, []).append(e)
        adj.setdefault(e.to_id, []).append(e)

    def other(e: NetEdge, nid: str) -> str:
        return e.to_id if e.from_id == nid else e.from_id

    def inflow_at(e: NetEdge, nid: str) -> bool:
        s = sizing.get(e.id)
        return s is not None and s.flow_from_id is not None and s.flow_from_id != nid

    def outflow_at(e: NetEdge, nid: str) -> bool:
        s = sizing.get(e.id)
        return s is not None and s.flow_from_id == nid

    def leads_to_mover(e: NetEdge, frm: str) -> bool:
        cur = frm
        edge = e
        walked: set[str] = set()
        while edge.id not in walked:
            walked.add(edge.id)
            nxt = other(edge, cur)
            n = net.node_by_id(nxt)
            if _is_mover(n):
                return True
            links = adj.get(nxt, ())
            if n is None or len(links) != 2 or n.role == NodeRole.plant:
                return False
            cur = nxt
            edge = next(x for x in links if x.id != edge.id)
        return False

    def leads_to_inlet(e: NetEdge, frm: str) -> bool:
        cur = frm
        edge = e
        walked: set[str] = set()
        while edge.id not in walked:
            walked.add(edge.id)
            nxt = other(edge, cur)
            n = net.node_by_id(nxt)
            if n is not None and is_supply_inlet_component(n.component):
                return True
            links = adj.get(nxt, ())
            if n is None or len(links) != 2 or n.role == NodeRole.plant:
                return False
            cur = nxt
            edge = next(x for x in links if x.id != edge.id)
        return False

    suction: list[str] = []
    suction_set: set[str] = set()
    discharge: list[str] = []
    discharge_set: set[str] = set()
    branch_discharge: set[str] = set()
    main_discharge: set[str] = set()
    rated: dict[str, FlowRate] = {}

    def add_suction(eid: str) -> None:
        if eid not in suction_set:
            suction_set.add(eid)
            suction.append(eid)

    def add_discharge(eid: str) -> None:
        if eid not in discharge_set:
            discharge_set.add(eid)
            discharge.append(eid)

    def rate(edge_id: str, pump: str) -> None:
        q = rated_by_pump.get(pump)
        if q is None:
            return
        cur = rated.get(edge_id)
        if cur is None or cur.cubic_meters_per_second < q.cubic_meters_per_second:
            rated[edge_id] = q

    def is_branch_off_main(e: NetEdge, node: str, pump: str) -> bool:
        q_fr = rated_by_pump.get(pump)
        s_e = sizing.get(e.id)
        if q_fr is None or s_e is None:
            return False
        q = q_fr.cubic_meters_per_second
        own = s_e.flow.cubic_meters_per_second
        if q <= 0.0 or own >= 0.5 * q:
            return False
        return any(
            x.id != e.id
            and outflow_at(x, node)
            and (
                (s_x := sizing.get(x.id)) is not None
                and s_x.flow.cubic_meters_per_second >= q * (1.0 - 1e-9)
            )
            for x in adj.get(node, ())
        )

    def carries_rated(e: NetEdge, pump: str) -> bool:
        q_fr = rated_by_pump.get(pump)
        s_e = sizing.get(e.id)
        if q_fr is None or s_e is None:
            return True
        q = q_fr.cubic_meters_per_second
        own = s_e.flow.cubic_meters_per_second
        if q <= 0.0:
            return True
        return own >= q * (1.0 - 1e-9)

    for p in sorted(pumps):
        # Suction walk upstream
        stack = [p]
        seen: set[str] = {p}
        while stack:
            cur = stack.pop()
            for e in adj.get(cur, ()):
                if not inflow_at(e, cur):
                    continue
                add_suction(e.id)
                rate(e.id, p)
                up = other(e, cur)
                n = net.node_by_id(up)
                if n is None or n.role == NodeRole.plant or _is_mover(n):
                    continue
                if is_supply_inlet_component(n.component):
                    continue
                links = adj.get(up, ())
                if len(links) > 2 and not all(
                    leads_to_mover(x, up) for x in links if outflow_at(x, up)
                ):
                    continue
                if n.role == NodeRole.fixture:
                    continue
                if up not in seen:
                    seen.add(up)
                    stack.append(up)

        # Discharge walk downstream
        dstack: list[tuple[str, bool, bool, bool]] = [(p, False, False, False)]
        dseen: set[str] = {p}
        while dstack:
            cur, past_header, at_header, on_branch = dstack.pop()
            for e in adj.get(cur, ()):
                if not outflow_at(e, cur):
                    continue
                branch = is_branch_off_main(e, p, p) if cur == p else on_branch
                if e.kind == EdgeKind.riser and branch and cur != p:
                    continue
                if e.kind == EdgeKind.riser:
                    if not past_header or (at_header and carries_rated(e, p)):
                        add_discharge(e.id)
                        (branch_discharge if branch else main_discharge).add(e.id)
                        rate(e.id, p)
                    continue
                if past_header and not carries_rated(e, p):
                    continue
                add_discharge(e.id)
                (branch_discharge if branch else main_discharge).add(e.id)
                rate(e.id, p)
                nxt = other(e, cur)
                n = net.node_by_id(nxt)
                if (
                    n is None
                    or n.role == NodeRole.plant
                    or n.role == NodeRole.fixture
                    or _is_mover(n)
                ):
                    continue
                links = [
                    x
                    for x in adj.get(nxt, ())
                    if x.id == e.id or not leads_to_inlet(x, nxt)
                ]
                header = past_header
                is_header = len(links) <= 2 and at_header
                if len(links) > 2:
                    ins = [x for x in links if inflow_at(x, nxt)]
                    if len(ins) < 2 or not all(leads_to_mover(x, nxt) for x in ins):
                        continue
                    header = True
                    is_header = True
                if nxt not in dseen:
                    dseen.add(nxt)
                    dstack.append((nxt, header, is_header, branch))

    max_mm = water.standard_pipe_diameters_mm[-1]

    def raise_edge(eid: str, *, is_suction: bool) -> None:
        if eid in overridden:
            return
        s = sizing.get(eid)
        if s is None or s.flow.cubic_meters_per_second <= 0.0:
            return
        r0 = rated.get(eid)
        flow = (
            r0
            if (
                r0 is not None
                and r0.cubic_meters_per_second
                > s.flow.cubic_meters_per_second + 1e-12
            )
            else s.flow
        )
        own_flow = (
            not is_suction
            and eid in branch_discharge
            and eid not in main_discharge
        )
        stored = s.flow if own_flow else flow
        row = fire_pump_pipe_row(flow)
        table_mm = _series_at_least(
            min(max_mm, row.suction_mm if is_suction else row.discharge_mm)
        )
        floor_mm = max(s.diameter.in_millimeters, table_mm)
        over = s.over_capacity
        if is_suction:
            r = water.size_for_flow(
                flow=FlowRate(
                    flow.cubic_meters_per_second * k_fire_pump_suction_overload_factor
                ),
                max_velocity=Velocity(k_fire_pump_suction_max_velocity_mps),
                min_diameter=Diameter.mm(floor_mm),
            )
            floor_mm = max(floor_mm, r.diameter.in_millimeters)
            over = over or r.over_velocity
        if floor_mm <= s.diameter.in_millimeters + 1e-9 and stored == s.flow:
            return
        d = Diameter.mm(max(floor_mm, s.diameter.in_millimeters))
        sizing[eid] = s.with_bore(
            d,
            velocity_from_flow(stored, d),
            flow=stored,
            over_capacity=over,
        )
        raised.add(eid)

    for eid in suction:
        raise_edge(eid, is_suction=True)
    for eid in discharge:
        if eid not in suction_set:
            raise_edge(eid, is_suction=False)
    return raised


@dual_kwargs
def raise_yard_hydrant_mains(
    net: Network,
    sizing: dict[str, EdgeSizing],
    ctx: SizingContext,
    overridden: set[str] | frozenset[str] = frozenset(),
    exclude_edge_ids: set[str] | frozenset[str] = frozenset(),
    stop_node_ids: set[str] | frozenset[str] = frozenset(),
) -> set[str]:
    """Round 61 / 62 / 65 / 66 — raise fire pipes supplying yard (pillar) hydrants."""
    raised: set[str] = set()
    if not any(n.component == NodeComponent.pillarHydrant for n in net.nodes):
        return raised

    out: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if not _is_fire(e) or e.id in exclude_edge_ids:
            continue
        s_e = sizing.get(e.id)
        frm = s_e.flow_from_id if s_e is not None else None
        if frm is None:
            continue
        out.setdefault(frm, []).append(e)

    memo: dict[str, bool] = {}

    def down(nid: str, path: set[str]) -> bool:
        if nid in memo:
            return memo[nid]
        n = net.node_by_id(nid)
        if n is not None and n.component == NodeComponent.pillarHydrant:
            memo[nid] = True
            return True
        if nid in stop_node_ids:
            memo[nid] = False
            return False
        if nid in path:
            return False
        path.add(nid)
        any_down = False
        for e in out.get(nid, ()):
            to = e.to_id if e.from_id == nid else e.from_id
            if down(to, path):
                any_down = True
        path.remove(nid)
        memo[nid] = any_down
        return any_down

    def reaches_pillar(e: NetEdge) -> bool:
        s_e = sizing.get(e.id)
        frm = s_e.flow_from_id if s_e is not None else None
        if frm is None:
            return False
        to = e.to_id if e.from_id == frm else e.from_id
        return down(to, set())

    ring_arms = _yard_ring_arms(
        net,
        sizing,
        reaches_pillar=reaches_pillar,
        exclude_edge_ids=exclude_edge_ids,
        stop_node_ids=stop_node_ids,
    )

    yard = FlowRate(k_yard_hydrant_flow_lps / 1000.0)
    for e in net.edges:
        if not _is_fire(e) or e.id in exclude_edge_ids:
            continue
        s = sizing.get(e.id)
        frm = s.flow_from_id if s is not None else None
        if s is None or frm is None:
            continue
        to = e.to_id if e.from_id == frm else e.from_id
        if e.id not in ring_arms and not down(to, set()):
            continue
        q = (
            s.flow
            if s.flow.cubic_meters_per_second >= yard.cubic_meters_per_second
            else yard
        )
        if e.id in overridden:
            if q != s.flow:
                sizing[e.id] = s.with_bore(
                    s.diameter,
                    velocity_from_flow(q, s.diameter),
                    flow=q,
                )
                raised.add(e.id)
            continue
        fire_min = ctx.fire_minimum_for(e)
        min_mm = max(
            k_min_yard_main_diameter_mm,
            fire_min.in_millimeters if fire_min is not None else 0.0,
        )
        r = water.size_for_flow(
            flow=q,
            max_velocity=ctx.max_fire_velocity,
            min_diameter=Diameter.mm(min_mm),
        )
        d_mm = max(s.diameter.in_millimeters, r.diameter.in_millimeters)
        if q == s.flow and d_mm <= s.diameter.in_millimeters + 1e-9:
            continue
        d = Diameter.mm(d_mm)
        sizing[e.id] = s.with_bore(
            d,
            velocity_from_flow(q, d),
            flow=q,
            over_capacity=s.over_capacity or r.over_velocity,
        )
        raised.add(e.id)
    return raised


def _yard_ring_arms(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    *,
    reaches_pillar: Callable[[NetEdge], bool],
    exclude_edge_ids: set[str] | frozenset[str] = frozenset(),
    stop_node_ids: set[str] | frozenset[str] = frozenset(),
) -> set[str]:
    """Round 65 / 66 — arms of every fire CYCLE group supplying a yard hydrant."""

    def is_tank(nid: str) -> bool:
        n = net.node_by_id(nid)
        return n is not None and n.component in (
            NodeComponent.groundTank,
            NodeComponent.roofTank,
        )

    edges = sorted(
        (
            e
            for e in net.edges
            if _is_fire(e)
            and e.id not in exclude_edge_ids
            and sizing.get(e.id) is not None
            and e.from_id not in stop_node_ids
            and e.to_id not in stop_node_ids
            and e.from_id != e.to_id
        ),
        key=lambda x: x.id,
    )
    if len(edges) < 3:
        return set()

    def key(e: NetEdge, nid: str) -> str:
        return f"{nid}|tank|{e.id}" if is_tank(nid) else nid

    by_id = {e.id: e for e in edges}
    groups = [
        [by_id[eid] for eid in block]
        for block in cycle_blocks(
            [(e.id, key(e, e.from_id), key(e, e.to_id)) for e in edges]
        )
    ]
    return {
        e.id
        for g in groups
        if any(reaches_pillar(arm) for arm in g)
        for e in g
    }


export_camel_aliases(globals())
