"""Round 30..33 — sewage ejector pit detection, force-main walk, duplex sets, and duty point.

Ported verbatim from packages/mechx_engine/lib/sizing/ejector.dart.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ..geometry.building import BuildingLevels, MountingHeights
from ..geometry.calibration import ScaleCalibration
from ..hydraulics import head_loss_hazen_williams
from ..network.network import (
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    edge_length,
    riser_end_elevation,
)
from ..standards.products import hazen_williams_c_for
from ..standards.sni import SniProfile
from ..units import FlowRate, Head
from ._types import EdgeSizing, dual_dataclass, dual_kwargs, export_camel_aliases

if TYPE_CHECKING:
    from .pump import PumpDuty

# Default Hazen–Williams C of an ejector force main with no product set. // VERIFY
K_EJECTOR_FORCE_MAIN_HW_C: float = 140.0
k_ejector_force_main_hw_c: float = K_EJECTOR_FORCE_MAIN_HW_C

# Inline devices a force main passes straight through (Round 31).
K_EJECTOR_FORCE_MAIN_INLINE_COMPONENTS: frozenset[NodeComponent] = frozenset(
    {
        NodeComponent.checkValve,
        NodeComponent.gateValve,
        NodeComponent.balancingValve,
        NodeComponent.strainer,
        NodeComponent.riser,
    }
)
k_ejector_force_main_inline_components: frozenset[NodeComponent] = (
    K_EJECTOR_FORCE_MAIN_INLINE_COMPONENTS
)

# Minimum bore of a sewage-ejector force main (Round 32, binding-2: 2 in solids -> DN50).
K_EJECTOR_FORCE_MAIN_MIN_BORE_MM: float = 50.0
k_ejector_force_main_min_bore_mm: float = K_EJECTOR_FORCE_MAIN_MIN_BORE_MM


def _leg_leads_to_ejector(
    net: Network,
    edge: NetEdge,
    from_id: str,
    *,
    ejector_ids: set[str],
    pit_ids: set[str],
) -> bool:
    here = from_id
    e = edge
    seen: set[str] = {from_id}
    while True:
        nxt = e.to_id if e.from_id == here else e.from_id
        if nxt in seen:
            return False
        seen.add(nxt)
        nn = net.node_by_id(nxt)
        if nn is None:
            return False
        c = nn.component
        if nxt in ejector_ids or nxt in pit_ids:
            return True
        if c in (
            NodeComponent.pump,
            NodeComponent.boosterSet,
            NodeComponent.groundTank,
        ):
            return False
        if nn.role != NodeRole.main or (
            c is not None and c not in k_ejector_force_main_inline_components
        ):
            return False
        onward = [
            x
            for x in net.edges_at(nxt)
            if x.service == ServiceType.drainage and x.id != e.id
        ]
        if len(onward) != 1:
            return False
        here = nxt
        e = onward[0]


@dual_kwargs
def is_ejector_pass_through_node(n: NetNode | None) -> bool:
    """Round 33 — whether n is a suction / discharge pass-through node."""
    return (
        n is not None
        and n.role == NodeRole.main
        and (
            n.component is None
            or n.component in k_ejector_force_main_inline_components
        )
    )


@dual_dataclass
class EjectorPitStep:
    """One step in an ejector's suction chain from the pit to the pump ({NetEdge edge, String from})."""

    edge: NetEdge
    from_id: str

    @property
    def from_(self) -> str:
        return self.from_id

    def __iter__(self):
        yield self.edge
        yield self.from_id


# Expose `getattr(step, "from")` for exact Dart record field-name parity.
setattr(EjectorPitStep, "from", property(lambda self: self.from_id))


@dual_dataclass
class EjectorPit:
    """The pit a drawn ejector draws from and its pit -> pump suction chain."""

    pit_id: str
    chain: list[EjectorPitStep]

    def __iter__(self):
        yield self.pit_id
        yield self.chain


@dual_kwargs
def ejector_pit_of(net: Network, pump_id: str) -> EjectorPit | None:
    """Round 33 — the PIT drawn ejector pump_id draws from (suction side), or None."""
    best: EjectorPit | None = None
    for start in net.edges_at(pump_id):
        if start.service != ServiceType.drainage:
            continue
        here = pump_id
        edge = start
        walked: list[tuple[NetEdge, str]] = []
        seen: set[str] = {pump_id}
        pit: str | None = None
        while True:
            nxt = edge.to_id if edge.from_id == here else edge.from_id
            if nxt in seen:
                break
            seen.add(nxt)
            walked.append((edge, nxt))
            nn = net.node_by_id(nxt)
            if nn is None:
                break
            if nn.component == NodeComponent.groundTank:
                pit = nxt
                break
            if not is_ejector_pass_through_node(nn):
                break
            onward = [
                e
                for e in net.edges_at(nxt)
                if e.service == ServiceType.drainage and e.id != edge.id
            ]
            if len(onward) != 1:
                break
            here = nxt
            edge = onward[0]
        if pit is None:
            continue
        # Pit -> pump order, each edge with its pit-side node.
        chain = [
            EjectorPitStep(edge=w_edge, from_id=w_to)
            for w_edge, w_to in reversed(walked)
        ]
        cand = EjectorPit(pit_id=pit, chain=chain)
        if best is None:
            best = cand
            continue
        pit_floor = (net.node_by_id(pit).floor_index if net.node_by_id(pit) is not None else 0)  # type: ignore[union-attr]
        best_floor = (
            net.node_by_id(best.pit_id).floor_index  # type: ignore[union-attr]
            if net.node_by_id(best.pit_id) is not None
            else 0
        )
        if (len(chain), pit_floor, pit) < (len(best.chain), best_floor, best.pit_id):
            best = cand
    return best


@dual_kwargs
def drawn_ejector_pump_ids(net: Network) -> list[str]:
    """Drawn ejector pumps of net: pump / boosterSet carrying drainage and no supply/fire edge."""
    ids: list[str] = []
    for n in net.nodes:
        if n.component not in (NodeComponent.pump, NodeComponent.boosterSet):
            continue
        services = {e.service for e in net.edges_at(n.id)}
        if ServiceType.drainage not in services:
            continue
        if any(
            s not in (ServiceType.drainage, ServiceType.vent) for s in services
        ):
            continue
        ids.append(n.id)
    ids.sort()
    return ids


@dual_dataclass
class EjectorForceMainStep:
    """One step along an ejector's force main ({NetEdge edge, String to})."""

    edge: NetEdge
    to: str

    @property
    def to_id(self) -> str:
        return self.to

    @property
    def toId(self) -> str:
        return self.to

    def __iter__(self):
        yield self.edge
        yield self.to


@dual_kwargs
def ejector_force_main_steps(
    net: Network,
    pump_id: str,
) -> list[EjectorForceMainStep]:
    """The FORCE MAIN of ejector pump_id, walked away from its pit through pass-throughs/headers."""
    incident = [
        e for e in net.edges_at(pump_id) if e.service == ServiceType.drainage
    ]

    def is_pit(nid: str) -> bool:
        n = net.node_by_id(nid)
        return n is not None and n.component == NodeComponent.groundTank

    ejector_ids = set(drawn_ejector_pump_ids(net))
    pit_of = ejector_pit_of(net, pump_id)
    suction_edge_id = pit_of.chain[-1].edge.id if pit_of is not None else None
    pit_ids: set[str] = set()
    if pit_of is not None:
        pit_ids.add(pit_of.pit_id)
    for e in incident:
        far = e.to_id if e.from_id == pump_id else e.from_id
        if is_pit(far):
            pit_ids.add(far)

    steps: list[EjectorForceMainStep] = []
    for start in incident:
        far = start.to_id if start.from_id == pump_id else start.from_id
        if is_pit(far) or start.id == suction_edge_id:
            continue
        edge = start
        here = pump_id
        seen: set[str] = {pump_id}
        while True:
            nxt = edge.to_id if edge.from_id == here else edge.from_id
            nn = net.node_by_id(nxt)
            if nn is None or nxt in seen:
                break
            seen.add(nxt)
            steps.append(EjectorForceMainStep(edge=edge, to=nxt))
            onward = [
                e
                for e in net.edges_at(nxt)
                if e.service == ServiceType.drainage and e.id != edge.id
            ]
            pass_through = nn.role == NodeRole.main and (
                nn.component is None
                or nn.component in k_ejector_force_main_inline_components
            )
            if not pass_through:
                break
            forward = [
                e
                for e in onward
                if not _leg_leads_to_ejector(
                    net,
                    e,
                    nxt,
                    ejector_ids=ejector_ids,
                    pit_ids=pit_ids,
                )
            ]
            if len(forward) != 1:
                break
            here = nxt
            edge = forward[0]
    return steps


@dual_dataclass
class DuplexEjectorLeg:
    """One leg of a duplex ejector set (Round 32, binding-2)."""

    pump_id: str
    pit_edge_ids: list[str]
    pit_from_ids: list[str]
    discharge_edge_ids: list[str]
    discharge_from_ids: list[str]

    @property
    def pit_edge_id(self) -> str:
        """The suction edge touching the pump."""
        return self.pit_edge_ids[-1]

    @property
    def edge_ids(self) -> list[str]:
        """Every edge of the leg (suction chain first)."""
        return [*self.pit_edge_ids, *self.discharge_edge_ids]


@dual_dataclass
class DuplexEjectorSet:
    """A duplex ('pompa sewage duplex') ejector set: >=2 ejectors sharing one pit and one header."""

    pit_id: str
    header_id: str
    duty: DuplexEjectorLeg
    standby: list[DuplexEjectorLeg]


@dual_kwargs
def duplex_ejector_sets(net: Network) -> list[DuplexEjectorSet]:
    """The duplex ejector sets of net, sorted by pit then header id."""
    by_key: dict[str, list[tuple[str, str, DuplexEjectorLeg]]] = {}

    def other(e: NetEdge, nid: str) -> str:
        return e.to_id if e.from_id == nid else e.from_id

    for pump_id in drawn_ejector_pump_ids(net):
        drain = [
            e for e in net.edges_at(pump_id) if e.service == ServiceType.drainage
        ]
        if len(drain) != 2:
            continue
        pit_of = ejector_pit_of(net, pump_id)
        if pit_of is None:
            continue
        pit_edge = pit_of.chain[-1].edge
        pit = pit_of.pit_id
        edge = next(e for e in drain if e.id != pit_edge.id)
        here = pump_id
        ids: list[str] = []
        froms: list[str] = []
        seen: set[str] = {pump_id}
        header: str | None = None
        while True:
            nxt = other(edge, here)
            if nxt in seen:
                break
            seen.add(nxt)
            ids.append(edge.id)
            froms.append(here)
            nn = net.node_by_id(nxt)
            if nn is None:
                break
            onward = [
                e
                for e in net.edges_at(nxt)
                if e.service == ServiceType.drainage and e.id != edge.id
            ]
            pass_through = nn.role == NodeRole.main and (
                nn.component is None
                or nn.component in k_ejector_force_main_inline_components
            )
            if pass_through and len(onward) == 1:
                here = nxt
                edge = onward[0]
                continue
            header = nxt
            break
        if header is None or header == pit:
            continue
        key = f"{pit}\x00{header}"
        by_key.setdefault(key, []).append(
            (
                pit,
                header,
                DuplexEjectorLeg(
                    pump_id=pump_id,
                    pit_edge_ids=[c.edge.id for c in pit_of.chain],
                    pit_from_ids=[c.from_id for c in pit_of.chain],
                    discharge_edge_ids=ids,
                    discharge_from_ids=froms,
                ),
            )
        )

    out: list[DuplexEjectorSet] = []
    for k in sorted(by_key.keys()):
        g = by_key[k]
        if len(g) < 2:
            continue
        g.sort(key=lambda item: item[2].pump_id)
        out.append(
            DuplexEjectorSet(
                pit_id=g[0][0],
                header_id=g[0][1],
                duty=g[0][2],
                standby=[x[2] for x in g[1:]],
            )
        )
    return out


@dual_dataclass
class EjectorDutyPoint:
    """Duty point of a sewage ejector ({FlowRate flow, Head head, Head staticLift})."""

    flow: FlowRate
    head: Head
    static_lift: Head

    def __iter__(self):
        yield self.flow
        yield self.head
        yield self.static_lift


@dual_kwargs
def ejector_duty_point(
    net: Network,
    pump_id: str,
    sizing: Mapping[str, EdgeSizing],
    edge_fixture_units: Mapping[str, float],
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    profile: Any = None,
) -> EjectorDutyPoint | None:
    """The ejector duty point of pump_id, or None when it carries no recorded DFU."""
    pump = net.node_by_id(pump_id)
    if pump is None or building.level_count == 0:
        return None
    incident = [
        e for e in net.edges_at(pump_id) if e.service == ServiceType.drainage
    ]
    if not incident:
        return None
    dfu = 0.0
    for e in incident:
        dfu = max(dfu, float(edge_fixture_units.get(e.id, 0.0)))
    if dfu <= 0.0:
        return None

    m = mounting if mounting is not None else MountingHeights()
    cals = calibration_by_sheet if calibration_by_sheet is not None else {}
    prof = profile if profile is not None else SniProfile()
    flow = prof.probable_flow_for_fixture_units(dfu)

    def elev_of(n: NetNode, via: NetEdge) -> float:
        return riser_end_elevation(via, n, building, m).meters

    base = elev_of(pump, incident[0])
    top = base
    friction = 0.0
    for step in ejector_force_main_steps(net, pump_id):
        edge = step.edge
        nn = net.node_by_id(step.to)
        assert nn is not None
        top = max(top, elev_of(nn, edge))
        sz = sizing.get(edge.id)
        if sz is not None and sz.diameter.meters > 0.0:
            length = edge_length(
                edge,
                net,
                calibration_by_sheet=cals,
                building=building,
                mounting=m,
            )
            if length.meters > 0.0:
                hw_c = (
                    hazen_williams_c_for(edge.pipe_product)
                    if edge.pipe_product is not None
                    else k_ejector_force_main_hw_c
                )
                friction += head_loss_hazen_williams(
                    flow=flow,
                    length=length,
                    diameter=sz.diameter,
                    hazen_williams_c=hw_c,
                ).meters

    lift = max(0.0, top - base)
    return EjectorDutyPoint(
        flow=flow,
        head=Head(lift + friction),
        static_lift=Head(lift),
    )


@dual_kwargs
def ejector_pump_duty(
    net: Network,
    pump_id: str,
    sizing: Mapping[str, EdgeSizing],
    edge_fixture_units: Mapping[str, float],
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
) -> PumpDuty | None:
    """ejector_duty_point sized through size_pump (None when no duty point or head <= 0)."""
    p = ejector_duty_point(
        net=net,
        pump_id=pump_id,
        sizing=sizing,
        edge_fixture_units=edge_fixture_units,
        building=building,
        mounting=mounting,
        calibration_by_sheet=calibration_by_sheet,
    )
    if p is None or p.head.meters <= 0.0:
        return None
    from .pump import size_pump

    return size_pump(flow=p.flow, head=p.head)


export_camel_aliases(globals())
