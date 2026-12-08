"""Node-pressure solves (upfeed pressurized and gravity downfeed) + over-pressure checks.

Ported verbatim from packages/mechx_engine/lib/network/pressure_solve.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping

from ..geometry.building import BuildingLevels, MountingHeights
from ..hydraulics import (
    head_from_pressure,
    head_loss_hazen_williams,
    minor_loss_head,
    pressure_from_head,
    velocity_from_flow,
)
from ..units import FlowRate, Head, Length, Pressure
from .network import (
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    _default_mounting,
    _with_z_offset,
    edge_length,
    is_delivery_fixture,
    is_inline_device_component,
    is_non_demand_terminal,
    is_supply_inlet_component,
    node_elevation,
)
from .oriented_paths import AdjacencyLink, oriented_path_cost

if TYPE_CHECKING:
    from ..geometry.calibration import ScaleCalibration
    from ..sizing.network_sizing import EdgeSizing
    from ..standards.products import PipeProduct
    from ..standards.sni import PipeMaterial, StandardsProfile


def _flow_from_id(sz: Any) -> str | None:
    if sz is None:
        return None
    return getattr(sz, "flow_from_id", getattr(sz, "flowFromId", None))


def _default_pipe_material(material: PipeMaterial | None) -> Any:
    if material is not None:
        return material
    from ..standards.sni import PipeMaterial

    return PipeMaterial.pvc


def _default_sni_profile(profile: StandardsProfile | None) -> Any:
    if profile is not None:
        return profile
    from ..standards.sni import SniProfile

    return SniProfile()


def _hazen_williams_c_for_product(product: PipeProduct) -> float:
    from ..standards import products as _products

    fn = getattr(_products, "hazen_williams_c_for", None) or getattr(
        _products, "hazenWilliamsCFor"
    )
    return float(fn(product))


def _profile_hazen_williams_c(profile: Any, material: Any) -> float:
    fn = getattr(profile, "hazen_williams_c", None) or getattr(
        profile, "hazenWilliamsC"
    )
    return float(fn(material))


@dataclass(frozen=True, init=False)
class PressureSolution:
    """Result of [solve_pressurized]: residual pressures, pump head, and critical node."""

    residual_pressure: dict[str, Pressure]
    required_pump_head: Head
    critical_node_id: str
    target_held_by_design: bool = False
    no_flow_static_pressure: dict[str, Pressure]
    delivery_node_ids: set[str]

    def __init__(
        self,
        *,
        residual_pressure: Mapping[str, Pressure] | None = None,
        residualPressure: Mapping[str, Pressure] | None = None,
        required_pump_head: Head | None = None,
        requiredPumpHead: Head | None = None,
        critical_node_id: str | None = None,
        criticalNodeId: str | None = None,
        target_held_by_design: bool | None = None,
        targetHeldByDesign: bool | None = None,
        no_flow_static_pressure: Mapping[str, Pressure] | None = None,
        noFlowStaticPressure: Mapping[str, Pressure] | None = None,
        delivery_node_ids: Iterable[str] | None = None,
        deliveryNodeIds: Iterable[str] | None = None,
    ) -> None:
        rp = (
            residual_pressure
            if residual_pressure is not None
            else residualPressure
        )
        rph = (
            required_pump_head
            if required_pump_head is not None
            else requiredPumpHead
        )
        cn = (
            critical_node_id
            if critical_node_id is not None
            else criticalNodeId
        )
        if rp is None or rph is None or cn is None:
            raise TypeError(
                "PressureSolution requires residual_pressure, required_pump_head, and critical_node_id"
            )
        thbd = (
            target_held_by_design
            if target_held_by_design is not None
            else (targetHeldByDesign if targetHeldByDesign is not None else False)
        )
        nfsp = (
            no_flow_static_pressure
            if no_flow_static_pressure is not None
            else noFlowStaticPressure
        )
        dni = (
            delivery_node_ids
            if delivery_node_ids is not None
            else deliveryNodeIds
        )
        object.__setattr__(self, "residual_pressure", dict(rp))
        object.__setattr__(self, "required_pump_head", rph)
        object.__setattr__(self, "critical_node_id", cn)
        object.__setattr__(self, "target_held_by_design", bool(thbd))
        object.__setattr__(
            self,
            "no_flow_static_pressure",
            dict(nfsp) if nfsp is not None else {},
        )
        object.__setattr__(
            self,
            "delivery_node_ids",
            set(dni) if dni is not None else set(),
        )

    @property
    def residualPressure(self) -> dict[str, Pressure]:
        return self.residual_pressure

    @property
    def requiredPumpHead(self) -> Head:
        return self.required_pump_head

    @property
    def criticalNodeId(self) -> str:
        return self.critical_node_id

    @property
    def targetHeldByDesign(self) -> bool:
        return self.target_held_by_design

    @property
    def noFlowStaticPressure(self) -> dict[str, Pressure]:
        return self.no_flow_static_pressure

    @property
    def deliveryNodeIds(self) -> set[str]:
        return self.delivery_node_ids


@dataclass(frozen=True, init=False, slots=True)
class UpfeedOverPressure:
    """One delivery node whose pressure exceeds SNI fixture limits."""

    node_id: str
    flowing: Pressure
    no_flow: Pressure
    over_relief: bool

    def __init__(
        self,
        *,
        node_id: str | None = None,
        nodeId: str | None = None,
        flowing: Pressure,
        no_flow: Pressure | None = None,
        noFlow: Pressure | None = None,
        over_relief: bool | None = None,
        overRelief: bool | None = None,
    ) -> None:
        nid = node_id if node_id is not None else nodeId
        nf = no_flow if no_flow is not None else noFlow
        orel = over_relief if over_relief is not None else overRelief
        if nid is None or nf is None or orel is None:
            raise TypeError(
                "UpfeedOverPressure requires node_id, flowing, no_flow, and over_relief"
            )
        object.__setattr__(self, "node_id", nid)
        object.__setattr__(self, "flowing", flowing)
        object.__setattr__(self, "no_flow", nf)
        object.__setattr__(self, "over_relief", bool(orel))

    @property
    def nodeId(self) -> str:
        return self.node_id

    @property
    def noFlow(self) -> Pressure:
        return self.no_flow

    @property
    def overRelief(self) -> bool:
        return self.over_relief


def _delivery_over_pressure(
    *,
    delivery_node_ids: set[str],
    residual: Mapping[str, Pressure],
    no_flow: Mapping[str, Pressure],
    profile: Any,
) -> list[UpfeedOverPressure]:
    max_fix_sv = getattr(profile, "max_fixture_static_pressure", None) or getattr(
        profile, "maxFixtureStaticPressure"
    )
    relief_sv = getattr(
        profile, "mandatory_pressure_relief_threshold", None
    ) or getattr(profile, "mandatoryPressureReliefThreshold")
    max_fix = max_fix_sv.value.pascals
    relief = relief_sv.value.pascals

    out: list[UpfeedOverPressure] = []
    for nid in delivery_node_ids:
        flowing = residual.get(nid)
        nf = no_flow.get(nid)
        if flowing is None or nf is None:
            continue
        if flowing.pascals <= max_fix and nf.pascals <= max_fix:
            continue
        out.append(
            UpfeedOverPressure(
                node_id=nid,
                flowing=flowing,
                no_flow=nf,
                over_relief=nf.pascals >= relief,
            )
        )
    out.sort(key=lambda item: (-item.no_flow.pascals, item.node_id))
    return out


def upfeed_over_pressure(
    solution: PressureSolution,
    *,
    profile: StandardsProfile | None = None,
) -> list[UpfeedOverPressure]:
    """Judge-only upfeed fixture over-pressure check (mech-building-2)."""
    prof = _default_sni_profile(profile)
    return _delivery_over_pressure(
        delivery_node_ids=solution.delivery_node_ids,
        residual=solution.residual_pressure,
        no_flow=solution.no_flow_static_pressure,
        profile=prof,
    )


upfeedOverPressure = upfeed_over_pressure


def downfeed_over_pressure(
    solution: DownfeedSolution,
    *,
    profile: StandardsProfile | None = None,
) -> list[UpfeedOverPressure]:
    """Round 16 — judge-only fixture over-pressure check on a gravity downfeed solve."""
    prof = _default_sni_profile(profile)
    return _delivery_over_pressure(
        delivery_node_ids=solution.delivery_node_ids,
        residual=solution.residual_pressure,
        no_flow=solution.no_flow_static_pressure,
        profile=prof,
    )


downfeedOverPressure = downfeed_over_pressure


def pressure_delivery_nodes(
    *,
    net: Network,
    candidates: Iterable[str],
    degree_of: Callable[[str], int] | None = None,
    degreeOf: Callable[[str], int] | None = None,
    incident_edges: Callable[[str], Iterable[NetEdge]] | None = None,
    incidentEdges: Callable[[str], Iterable[NetEdge]] | None = None,
    sizing: Mapping[str, EdgeSizing],
    source_id: str | None = None,
    sourceId: str | None = None,
    fallback_to_all: bool = True,
    fallbackToAll: bool | None = None,
    loaded_open_ends_out: set[str] | None = None,
    loadedOpenEndsOut: set[str] | None = None,
) -> set[str]:
    """Round 33 (hydraulics-3-1 / 3-4) — the ONE delivery-node rule of the pressure solves."""
    deg_fn = degree_of if degree_of is not None else degreeOf
    inc_fn = incident_edges if incident_edges is not None else incidentEdges
    if deg_fn is None or inc_fn is None:
        raise TypeError(
            "pressure_delivery_nodes requires degree_of/degreeOf and incident_edges/incidentEdges"
        )
    src = source_id if source_id is not None else sourceId
    fb = fallbackToAll if fallbackToAll is not None else fallback_to_all
    loaded_out = (
        loaded_open_ends_out
        if loaded_open_ends_out is not None
        else loadedOpenEndsOut
    )

    cand_list = list(candidates)
    out: set[str] = set()
    loaded: set[str] = set()
    for nid in cand_list:
        if nid == src:
            continue
        n = net.node_by_id(nid)
        if n is None:
            continue
        if is_delivery_fixture(n):
            out.add(nid)
            continue
        if (
            n.role == NodeRole.plant
            or is_non_demand_terminal(n.component)
            or is_inline_device_component(n.component)
            or is_supply_inlet_component(n.component)
            or deg_fn(nid) != 1
        ):
            continue
        e = next(iter(inc_fn(nid)))
        sz = sizing.get(e.id)
        ff = _flow_from_id(sz)
        if (
            sz is not None
            and ff is not None
            and ff != nid
            and sz.flow.cubic_meters_per_second > 0.0
        ):
            out.add(nid)
            loaded.add(nid)

    if out:
        if loaded_out is not None:
            loaded_out.update(loaded)
        return out

    leaves: set[str] = {
        nid for nid in cand_list if nid != src and deg_fn(nid) == 1
    }
    if leaves or not fb:
        return leaves
    return set(cand_list)


pressureDeliveryNodes = pressure_delivery_nodes


def _delivery_nodes(
    net: Network,
    reached: Iterable[str],
    source_id: str,
    adjacency: Mapping[str, list[AdjacencyLink]],
    sizing: Mapping[str, EdgeSizing],
    *,
    loaded_open_ends_out: set[str] | None = None,
) -> set[str]:
    return pressure_delivery_nodes(
        net=net,
        candidates=reached,
        source_id=source_id,
        degree_of=lambda nid: len(adjacency.get(nid, ())),
        incident_edges=lambda nid: [lnk.edge for lnk in adjacency.get(nid, ())],
        sizing=sizing,
        loaded_open_ends_out=loaded_open_ends_out,
    )


def pressure_judge_elevation(
    node: NetNode,
    *,
    service: ServiceType,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
    is_loaded_open_end: bool | None = None,
    isLoadedOpenEnd: bool | None = None,
) -> Length:
    """Round 33 r2 (hydraulics-3-4) — the elevation a pressure solve judges [node] at."""
    loaded = (
        is_loaded_open_end
        if is_loaded_open_end is not None
        else isLoadedOpenEnd
    )
    if loaded is None:
        raise TypeError(
            "pressure_judge_elevation requires is_loaded_open_end/isLoadedOpenEnd"
        )
    m = _default_mounting(mounting)
    if (
        loaded
        and (service == ServiceType.coldWater or service == ServiceType.hotWater)
        and node.role == NodeRole.main
        and node.elevation is None
        and node.mount_height is None
        and not is_delivery_fixture(node)
    ):
        return _with_z_offset(
            building.fixture_elevation_of(node.floor_index, m),
            node.z_offset_m,
        )
    return node_elevation(node, building, m)


pressureJudgeElevation = pressure_judge_elevation


@dataclass(frozen=True, slots=True)
class _NodeCost:
    friction: Head
    elevation_gain: Length


def _apply_inline_devices(
    *,
    net: Network,
    source_id: str,
    adjacency: Mapping[str, list[AdjacencyLink]],
    reached: Iterable[str],
    flowing_head: dict[str, float],
    static_head: dict[str, float],
    setpoint_head: float,
    mover_heads: Mapping[str, Head] | None = None,
    datum_tank_of: Mapping[str, str] | None = None,
) -> bool:
    movers = mover_heads if mover_heads is not None else {}
    datums = datum_tank_of if datum_tank_of is not None else {}

    devices: list[str] = []
    for nid in reached:
        if nid == source_id:
            continue
        node = net.node_by_id(nid)
        is_prv = node is not None and node.component == NodeComponent.prv
        has_mover = nid in movers and movers[nid].meters > 0.0
        if is_prv or has_mover:
            devices.append(nid)
    if not devices:
        return False

    parent: dict[str, str] = {}
    hop: dict[str, int] = {source_id: 0}
    queue: list[str] = [source_id]
    i = 0
    while i < len(queue):
        n = queue[i]
        i += 1
        for lnk in adjacency.get(n, ()):
            if lnk.other in hop:
                continue
            hop[lnk.other] = hop[n] + 1
            parent[lnk.other] = n
            queue.append(lnk.other)

    children: dict[str, list[str]] = {}
    for c, p in parent.items():
        children.setdefault(p, []).append(c)

    devices.sort(key=lambda nid: (hop.get(nid, 0), nid))

    def shift(root: str, d_flow: float, d_static: float) -> None:
        datum = datums.get(root)
        stack: list[str] = [root]
        while stack:
            n = stack.pop()
            if datums.get(n) != datum:
                continue
            if n in flowing_head:
                flowing_head[n] = flowing_head[n] + d_flow
            if n in static_head:
                static_head[n] = static_head[n] + d_static
            stack.extend(children.get(n, ()))

    reduced_flowing = False
    for r in devices:
        in_flow = flowing_head.get(r)
        if in_flow is None:
            continue
        boost = movers[r].meters if r in movers else 0.0
        if boost > 0.0:
            shift(r, boost, boost)
            continue
        d_flow = in_flow - setpoint_head
        d_static = static_head.get(r, in_flow) - setpoint_head
        if d_flow <= 0.0 and d_static <= 0.0:
            continue
        if d_flow > 0.0:
            reduced_flowing = True
        shift(
            r,
            -d_flow if d_flow > 0.0 else 0.0,
            -d_static if d_static > 0.0 else 0.0,
        )
    return reduced_flowing


@dataclass(frozen=True, slots=True)
class PrvHeldNodesResult:
    """Nodes held downstream of drawn PRVs on a supply network."""

    held_by: dict[str, str]
    inlet_of: dict[str, str]
    inlet_edge_of: dict[str, NetEdge]

    @property
    def heldBy(self) -> dict[str, str]:
        return self.held_by

    @property
    def inletOf(self) -> dict[str, str]:
        return self.inlet_of

    @property
    def inletEdgeOf(self) -> dict[str, NetEdge]:
        return self.inlet_edge_of


def prv_held_nodes(
    net: Network,
    *,
    service: ServiceType,
    source_id: str | None = None,
    sourceId: str | None = None,
) -> PrvHeldNodesResult:
    """Round 58 — the nodes a drawn PRV HOLDS on the [service] network fed from [source_id]."""
    src = source_id if source_id is not None else sourceId
    if src is None:
        raise TypeError("prv_held_nodes requires source_id/sourceId")

    adjacency: dict[str, list[AdjacencyLink]] = {}
    for e in net.edges:
        if e.service != service:
            continue
        adjacency.setdefault(e.from_id, []).append(AdjacencyLink(edge=e, other=e.to_id))
        adjacency.setdefault(e.to_id, []).append(AdjacencyLink(edge=e, other=e.from_id))

    def is_break_tank(nid: str) -> bool:
        if nid == src:
            return False
        node = net.node_by_id(nid)
        return node is not None and node.component in (
            NodeComponent.groundTank,
            NodeComponent.roofTank,
        )

    held_by: dict[str, str] = {}
    inlet_of: dict[str, str] = {}
    inlet_edge_of: dict[str, NetEdge] = {}
    seen: set[str] = {src}
    queue: list[str] = [src]
    i = 0
    while i < len(queue):
        n = queue[i]
        i += 1
        for lnk in adjacency.get(n, ()):
            o = lnk.other
            if o in seen:
                continue
            seen.add(o)
            o_node = net.node_by_id(o)
            if o_node is not None and o_node.component == NodeComponent.prv:
                held_by[o] = o
                inlet_of[o] = n
                inlet_edge_of[o] = lnk.edge
            elif not is_break_tank(n):
                if n in held_by:
                    held_by[o] = held_by[n]
            queue.append(o)

    return PrvHeldNodesResult(
        held_by=held_by,
        inlet_of=inlet_of,
        inlet_edge_of=inlet_edge_of,
    )


prvHeldNodes = prv_held_nodes


@dataclass(frozen=True, slots=True)
class PrvInletOwed:
    """Inlet node and owed pressure for a drawn PRV to arrive at setpoint."""

    inlet: str
    owed: Pressure


def prv_inlet_owed_pressure(
    *,
    net: Network,
    service: ServiceType,
    held: PrvHeldNodesResult,
    sizing: Mapping[str, EdgeSizing],
    setpoint: Pressure,
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    calibrationBySheet: Mapping[str, ScaleCalibration] | None = None,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
) -> dict[str, PrvInletOwed]:
    """Round 58 — residual each drawn PRV's inlet node must carry."""
    cals = (
        calibration_by_sheet
        if calibration_by_sheet is not None
        else calibrationBySheet
    )
    if cals is None:
        raise TypeError(
            "prv_inlet_owed_pressure requires calibration_by_sheet/calibrationBySheet"
        )
    m = _default_mounting(mounting)
    out: dict[str, PrvInletOwed] = {}
    inlet_of_map = getattr(held, "inlet_of", getattr(held, "inletOf", {}))
    inlet_edge_map = getattr(
        held, "inlet_edge_of", getattr(held, "inletEdgeOf", {})
    )

    def z(n: NetNode) -> float:
        return pressure_judge_elevation(
            n,
            service=service,
            building=building,
            mounting=m,
            is_loaded_open_end=False,
        ).meters

    for prv_id, inlet_id in inlet_of_map.items():
        edge = inlet_edge_map.get(prv_id)
        prv = net.node_by_id(prv_id)
        inlet = net.node_by_id(inlet_id)
        if edge is None or prv is None or inlet is None:
            continue
        sz = sizing.get(edge.id)
        loss = supply_edge_loss_head(
            net=net,
            edge=edge,
            arriving_id=prv_id,
            sizing=sizing,
            flow=sz.flow if sz is not None else FlowRate(0.0),
            length=edge_length(
                edge,
                net,
                calibration_by_sheet=cals,
                building=building,
                mounting=m,
            ),
        )
        rise = z(prv) - z(inlet)
        out[prv_id] = PrvInletOwed(
            inlet=inlet_id,
            owed=Pressure(
                setpoint.pascals + pressure_from_head(Head(loss.meters + rise)).pascals
            ),
        )
    return out


prvInletOwedPressure = prv_inlet_owed_pressure


def supply_edge_loss_head(
    *,
    net: Network,
    edge: NetEdge,
    arriving_id: str | None = None,
    arrivingId: str | None = None,
    sizing: Mapping[str, EdgeSizing],
    flow: FlowRate,
    length: Length,
    material: PipeMaterial | None = None,
) -> Head:
    """Round 58 — head lost over [edge] arriving at [arriving_id]."""
    arr = arriving_id if arriving_id is not None else arrivingId
    if arr is None:
        raise TypeError("supply_edge_loss_head requires arriving_id/arrivingId")
    s = sizing.get(edge.id)
    if s is None:
        return Head(0.0)
    mat = _default_pipe_material(material)
    c = (
        _hazen_williams_c_for_product(edge.pipe_product)
        if edge.pipe_product is not None
        else _profile_hazen_williams_c(_default_sni_profile(None), mat)
    )
    h = head_loss_hazen_williams(
        flow=flow,
        length=length,
        diameter=s.diameter,
        hazen_williams_c=c,
    ).meters
    arr_node = net.node_by_id(arr)
    k = (
        arr_node.component.minor_loss_k
        if (arr_node is not None and arr_node.component is not None)
        else 0.0
    )
    if k > 0.0:
        h += minor_loss_head(
            k=k,
            velocity=velocity_from_flow(flow, s.diameter),
        ).meters
    return Head(h)


supplyEdgeLossHead = supply_edge_loss_head


def assumed_pump_source_elevation(
    source: NetNode | None,
    building: BuildingLevels,
) -> Length | None:
    """Round 47 — datum of the pump an upfeed solve ASSUMES at a non-plant source."""
    if source is None or source.role == NodeRole.plant:
        return None
    if source.elevation is not None or source.mount_height is not None:
        return None
    return _with_z_offset(
        building.elevation_of(source.floor_index),
        source.z_offset_m,
    )


assumedPumpSourceElevation = assumed_pump_source_elevation


def solve_pressurized(
    *,
    net: Network,
    service: ServiceType,
    source_id: str | None = None,
    sourceId: str | None = None,
    edge_flows: Mapping[str, FlowRate] | None = None,
    edgeFlows: Mapping[str, FlowRate] | None = None,
    sizing: Mapping[str, EdgeSizing],
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    calibrationBySheet: Mapping[str, ScaleCalibration] | None = None,
    building: BuildingLevels,
    target_residual: Pressure | None = None,
    targetResidual: Pressure | None = None,
    material: PipeMaterial | None = None,
    mounting: MountingHeights | None = None,
    prv_setpoint: Pressure | None = None,
    prvSetpoint: Pressure | None = None,
    mover_heads: Mapping[str, Head] | None = None,
    moverHeads: Mapping[str, Head] | None = None,
    source_elevation: Length | None = None,
    sourceElevation: Length | None = None,
) -> PressureSolution:
    """Solve a pressurized supply [service] network fed from [source_id]."""
    src_id = source_id if source_id is not None else sourceId
    eflows = edge_flows if edge_flows is not None else edgeFlows
    cals = (
        calibration_by_sheet
        if calibration_by_sheet is not None
        else calibrationBySheet
    )
    t_res = target_residual if target_residual is not None else targetResidual
    if src_id is None or eflows is None or cals is None or t_res is None:
        raise TypeError(
            "solve_pressurized requires source_id, edge_flows, calibration_by_sheet, and target_residual"
        )

    mat = _default_pipe_material(material)
    m = _default_mounting(mounting)
    p_set = prv_setpoint if prv_setpoint is not None else prvSetpoint
    movers = (
        mover_heads
        if mover_heads is not None
        else (moverHeads if moverHeads is not None else {})
    )
    src_elev = (
        source_elevation if source_elevation is not None else sourceElevation
    )

    profile = _default_sni_profile(None)
    hw_c = _profile_hazen_williams_c(profile, mat)
    target_head = head_from_pressure(t_res)
    setpoint_head = head_from_pressure(p_set if p_set is not None else t_res).meters

    source = net.node_by_id(src_id)
    adjacency: dict[str, list[AdjacencyLink]] = {}
    for e in net.edges:
        if e.service != service:
            continue
        adjacency.setdefault(e.from_id, []).append(AdjacencyLink(edge=e, other=e.to_id))
        adjacency.setdefault(e.to_id, []).append(AdjacencyLink(edge=e, other=e.from_id))

    source_datum = (
        src_elev
        if src_elev is not None
        else (Length(0.0) if source is None else node_elevation(source, building, m))
    )

    def edge_friction_arriving(edge: NetEdge, arriving: str) -> float:
        edge_sizing = sizing.get(edge.id)
        if edge_sizing is None:
            return 0.0
        flow = eflows.get(edge.id, FlowRate(0.0))
        length = edge_length(
            edge,
            net,
            calibration_by_sheet=cals,
            building=building,
            mounting=m,
        )
        edge_c = (
            _hazen_williams_c_for_product(edge.pipe_product)
            if edge.pipe_product is not None
            else hw_c
        )
        ef = head_loss_hazen_williams(
            flow=flow,
            length=length,
            diameter=edge_sizing.diameter,
            hazen_williams_c=edge_c,
        ).meters
        arr_node = net.node_by_id(arriving)
        k = (
            arr_node.component.minor_loss_k
            if (arr_node is not None and arr_node.component is not None)
            else 0.0
        )
        if k > 0.0:
            v = velocity_from_flow(flow, edge_sizing.diameter)
            ef += minor_loss_head(k=k, velocity=v).meters
        return ef

    friction = oriented_path_cost(
        source_id=src_id,
        adjacency=adjacency,
        flow_from_of=lambda e: _flow_from_id(sizing.get(e.id)),
        edge_cost=edge_friction_arriving,
    )

    loaded_ends: set[str] = set()
    delivery = _delivery_nodes(
        net,
        friction.keys(),
        src_id,
        adjacency,
        sizing,
        loaded_open_ends_out=loaded_ends,
    )

    costs: dict[str, _NodeCost] = {}
    for nid, f_val in friction.items():
        n = net.node_by_id(nid)
        elev = (
            source_datum
            if n is None
            else pressure_judge_elevation(
                n,
                service=service,
                building=building,
                mounting=m,
                is_loaded_open_end=(nid in loaded_ends),
            )
        )
        costs[nid] = _NodeCost(
            Head(f_val),
            Length(elev.meters - source_datum.meters),
        )

    required_pump_head = target_head.meters
    critical_node_id = src_id
    for nid, cost in costs.items():
        if nid not in delivery:
            continue
        req = cost.friction.meters + cost.elevation_gain.meters + target_head.meters
        if req > required_pump_head:
            required_pump_head = req
            critical_node_id = nid

    critical_before_prv = critical_node_id
    source_head = (
        required_pump_head
        if not movers
        else (movers[src_id].meters if src_id in movers else 0.0)
    )
    flowing_head: dict[str, float] = {}
    static_head: dict[str, float] = {}
    for nid, cost in costs.items():
        flowing_head[nid] = (
            source_head - cost.friction.meters - cost.elevation_gain.meters
        )
        static_head[nid] = source_head - cost.elevation_gain.meters

    prv_reduced = _apply_inline_devices(
        net=net,
        source_id=src_id,
        adjacency=adjacency,
        reached=costs.keys(),
        flowing_head=flowing_head,
        static_head=static_head,
        setpoint_head=setpoint_head,
        mover_heads={k: v for k, v in movers.items() if k != src_id},
    )

    residual_pressure = {
        k: pressure_from_head(Head(v)) for k, v in flowing_head.items()
    }
    no_flow_static = {
        k: pressure_from_head(Head(v)) for k, v in static_head.items()
    }

    held_by_design = True
    if prv_reduced or bool(movers):
        tol_m = 1e-6
        worst: float | None = None
        # Iterate in BFS order (matching Dart's LinkedHashSet on friction.keys)
        for nid in costs.keys():
            if nid not in delivery or nid == src_id:
                continue
            h = flowing_head.get(nid)
            if h is None:
                continue
            if (
                worst is None
                or h < worst
                or (h == worst and nid < critical_node_id)
            ):
                worst = h
                critical_node_id = nid
        if worst is not None and worst < target_head.meters - tol_m:
            held_by_design = False
        else:
            critical_node_id = critical_before_prv

    return PressureSolution(
        residual_pressure=residual_pressure,
        required_pump_head=Head(required_pump_head),
        critical_node_id=critical_node_id,
        target_held_by_design=held_by_design,
        no_flow_static_pressure=no_flow_static,
        delivery_node_ids=delivery - {src_id},
    )


solvePressurized = solve_pressurized


@dataclass(frozen=True, init=False)
class DownfeedSolution:
    """Result of [solve_downfeed]: gravity-fed residual pressure and shortfall."""

    residual_pressure: dict[str, Pressure]
    critical_node_id: str
    min_residual: Pressure
    booster_head_required: Head
    target_held_by_design: bool = False
    no_flow_static_pressure: dict[str, Pressure]
    delivery_node_ids: set[str]

    def __init__(
        self,
        *,
        residual_pressure: Mapping[str, Pressure] | None = None,
        residualPressure: Mapping[str, Pressure] | None = None,
        critical_node_id: str | None = None,
        criticalNodeId: str | None = None,
        min_residual: Pressure | None = None,
        minResidual: Pressure | None = None,
        booster_head_required: Head | None = None,
        boosterHeadRequired: Head | None = None,
        target_held_by_design: bool | None = None,
        targetHeldByDesign: bool | None = None,
        no_flow_static_pressure: Mapping[str, Pressure] | None = None,
        noFlowStaticPressure: Mapping[str, Pressure] | None = None,
        delivery_node_ids: Iterable[str] | None = None,
        deliveryNodeIds: Iterable[str] | None = None,
    ) -> None:
        rp = (
            residual_pressure
            if residual_pressure is not None
            else residualPressure
        )
        cn = (
            critical_node_id
            if critical_node_id is not None
            else criticalNodeId
        )
        mr = min_residual if min_residual is not None else minResidual
        bhr = (
            booster_head_required
            if booster_head_required is not None
            else boosterHeadRequired
        )
        if rp is None or cn is None or mr is None or bhr is None:
            raise TypeError(
                "DownfeedSolution requires residual_pressure, critical_node_id, min_residual, and booster_head_required"
            )
        thbd = (
            target_held_by_design
            if target_held_by_design is not None
            else (targetHeldByDesign if targetHeldByDesign is not None else False)
        )
        nfsp = (
            no_flow_static_pressure
            if no_flow_static_pressure is not None
            else noFlowStaticPressure
        )
        dni = (
            delivery_node_ids
            if delivery_node_ids is not None
            else deliveryNodeIds
        )
        object.__setattr__(self, "residual_pressure", dict(rp))
        object.__setattr__(self, "critical_node_id", cn)
        object.__setattr__(self, "min_residual", mr)
        object.__setattr__(self, "booster_head_required", bhr)
        object.__setattr__(self, "target_held_by_design", bool(thbd))
        object.__setattr__(
            self,
            "no_flow_static_pressure",
            dict(nfsp) if nfsp is not None else {},
        )
        object.__setattr__(
            self,
            "delivery_node_ids",
            set(dni) if dni is not None else set(),
        )

    @property
    def residualPressure(self) -> dict[str, Pressure]:
        return self.residual_pressure

    @property
    def criticalNodeId(self) -> str:
        return self.critical_node_id

    @property
    def minResidual(self) -> Pressure:
        return self.min_residual

    @property
    def boosterHeadRequired(self) -> Head:
        return self.booster_head_required

    @property
    def targetHeldByDesign(self) -> bool:
        return self.target_held_by_design

    @property
    def noFlowStaticPressure(self) -> dict[str, Pressure]:
        return self.no_flow_static_pressure

    @property
    def deliveryNodeIds(self) -> set[str]:
        return self.delivery_node_ids

    @property
    def gravity_sufficient(self) -> bool:
        return self.booster_head_required.meters <= 0.0

    @property
    def gravitySufficient(self) -> bool:
        return self.gravity_sufficient


def downfeed_tank_regions(
    *,
    net: Network,
    service: ServiceType,
    source_tank_id: str | None = None,
    sourceTankId: str | None = None,
    sizing: Mapping[str, EdgeSizing],
    delivery_node_ids: set[str] | None = None,
    deliveryNodeIds: set[str] | None = None,
) -> dict[str, set[str]]:
    """Round 70 — nodes each intermediate storage (break) tank feeds on [service]."""
    src_tank = source_tank_id if source_tank_id is not None else sourceTankId
    if src_tank is None:
        raise TypeError("downfeed_tank_regions requires source_tank_id/sourceTankId")
    deliv = (
        delivery_node_ids
        if delivery_node_ids is not None
        else deliveryNodeIds
    )

    def is_tank(nid: str) -> bool:
        node = net.node_by_id(nid)
        return node is not None and node.component in (
            NodeComponent.groundTank,
            NodeComponent.roofTank,
        )

    adj: dict[str, list[str]] = {}
    for e in net.edges:
        if e.service != service:
            continue
        adj.setdefault(e.from_id, []).append(e.to_id)
        adj.setdefault(e.to_id, []).append(e.from_id)

    comp: set[str] = {src_tank}
    queue: list[str] = [src_tank]
    i = 0
    while i < len(queue):
        cur = queue[i]
        i += 1
        for nb in adj.get(cur, ()):
            if nb not in comp:
                comp.add(nb)
                queue.append(nb)

    tanks: set[str] = {nid for nid in comp if is_tank(nid)}
    if len(tanks) < 2 or src_tank not in tanks:
        return {}

    down: dict[str, list[str]] = {}
    for e in net.edges:
        if e.service != service:
            continue
        frm = _flow_from_id(sizing.get(e.id))
        if frm == e.from_id:
            down.setdefault(e.from_id, []).append(e.to_id)
        elif frm == e.to_id:
            down.setdefault(e.to_id, []).append(e.from_id)

    def region_of(t: str) -> set[str]:
        seen: set[str] = {t}
        stack: list[str] = [t]
        while stack:
            n = stack.pop()
            for nb in down.get(n, ()):
                if is_tank(nb) or nb in seen:
                    continue
                seen.add(nb)
                stack.append(nb)
        seen.discard(t)
        return seen

    source_region = region_of(src_tank)

    def elev_of(nid: str) -> float:
        node = net.node_by_id(nid)
        return float(node.floor_index) if node is not None else 0.0

    others = sorted(
        [t for t in tanks if t != src_tank],
        key=lambda tid: (-elev_of(tid), tid),
    )
    claimed: set[str] = set(source_region)
    result: dict[str, set[str]] = {}
    for t in others:
        r = region_of(t) - claimed
        if deliv is not None and not any(nid in deliv for nid in r):
            continue
        if not r:
            continue
        claimed.update(r)
        result[t] = r
    return result


downfeedTankRegions = downfeed_tank_regions


def solve_downfeed(
    *,
    net: Network,
    service: ServiceType,
    tank_id: str | None = None,
    tankId: str | None = None,
    edge_flows: Mapping[str, FlowRate] | None = None,
    edgeFlows: Mapping[str, FlowRate] | None = None,
    sizing: Mapping[str, EdgeSizing],
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    calibrationBySheet: Mapping[str, ScaleCalibration] | None = None,
    building: BuildingLevels,
    target_residual: Pressure | None = None,
    targetResidual: Pressure | None = None,
    tank_static_head: Head | None = None,
    tankStaticHead: Head | None = None,
    material: PipeMaterial | None = None,
    mounting: MountingHeights | None = None,
    prv_setpoint: Pressure | None = None,
    prvSetpoint: Pressure | None = None,
    mover_heads: Mapping[str, Head] | None = None,
    moverHeads: Mapping[str, Head] | None = None,
) -> DownfeedSolution:
    """Solve a gravity DOWNFEED distribution fed from a roof tank at [tank_id]."""
    t_id = tank_id if tank_id is not None else tankId
    eflows = edge_flows if edge_flows is not None else edgeFlows
    cals = (
        calibration_by_sheet
        if calibration_by_sheet is not None
        else calibrationBySheet
    )
    t_res = target_residual if target_residual is not None else targetResidual
    if t_id is None or eflows is None or cals is None or t_res is None:
        raise TypeError(
            "solve_downfeed requires tank_id, edge_flows, calibration_by_sheet, and target_residual"
        )

    t_static = (
        tank_static_head
        if tank_static_head is not None
        else (tankStaticHead if tankStaticHead is not None else Head(0.0))
    )
    mat = _default_pipe_material(material)
    m = _default_mounting(mounting)
    p_set = prv_setpoint if prv_setpoint is not None else prvSetpoint
    movers = (
        mover_heads
        if mover_heads is not None
        else (moverHeads if moverHeads is not None else {})
    )

    profile = _default_sni_profile(None)
    hw_c = _profile_hazen_williams_c(profile, mat)
    target_head = head_from_pressure(t_res)
    setpoint_head = head_from_pressure(p_set if p_set is not None else t_res).meters

    tank = net.node_by_id(t_id)
    tank_elevation = (
        building.roof_elevation
        if tank is None
        else node_elevation(tank, building, m)
    )

    adjacency: dict[str, list[AdjacencyLink]] = {}
    for e in net.edges:
        if e.service != service:
            continue
        adjacency.setdefault(e.from_id, []).append(AdjacencyLink(edge=e, other=e.to_id))
        adjacency.setdefault(e.to_id, []).append(AdjacencyLink(edge=e, other=e.from_id))

    def edge_friction_arriving(edge: NetEdge, arriving: str) -> float:
        edge_sizing = sizing.get(edge.id)
        if edge_sizing is None:
            return 0.0
        flow = eflows.get(edge.id, FlowRate(0.0))
        length = edge_length(
            edge,
            net,
            calibration_by_sheet=cals,
            building=building,
            mounting=m,
        )
        edge_c = (
            _hazen_williams_c_for_product(edge.pipe_product)
            if edge.pipe_product is not None
            else hw_c
        )
        ef = head_loss_hazen_williams(
            flow=flow,
            length=length,
            diameter=edge_sizing.diameter,
            hazen_williams_c=edge_c,
        ).meters
        arr_node = net.node_by_id(arriving)
        k = (
            arr_node.component.minor_loss_k
            if (arr_node is not None and arr_node.component is not None)
            else 0.0
        )
        if k > 0.0:
            v = velocity_from_flow(flow, edge_sizing.diameter)
            ef += minor_loss_head(k=k, velocity=v).meters
        return ef

    friction = oriented_path_cost(
        source_id=t_id,
        adjacency=adjacency,
        flow_from_of=lambda e: _flow_from_id(sizing.get(e.id)),
        edge_cost=edge_friction_arriving,
    )

    loaded_ends: set[str] = set()
    delivery = _delivery_nodes(
        net,
        friction.keys(),
        t_id,
        adjacency,
        sizing,
        loaded_open_ends_out=loaded_ends,
    )

    regions = downfeed_tank_regions(
        net=net,
        service=service,
        source_tank_id=t_id,
        sizing=sizing,
        delivery_node_ids=delivery,
    )
    datum_tank: dict[str, str] = {}
    region_friction: dict[str, dict[str, float]] = {}
    for bt_id, r_nodes in regions.items():
        region_friction[bt_id] = oriented_path_cost(
            source_id=bt_id,
            adjacency=adjacency,
            flow_from_of=lambda e: _flow_from_id(sizing.get(e.id)),
            edge_cost=edge_friction_arriving,
        )
        for nid in r_nodes:
            datum_tank[nid] = bt_id

    flowing_head: dict[str, float] = {}
    static_head: dict[str, float] = {}
    for nid, f0 in friction.items():
        n = net.node_by_id(nid)
        n_elev = (
            tank_elevation
            if n is None
            else pressure_judge_elevation(
                n,
                service=service,
                building=building,
                mounting=m,
                is_loaded_open_end=(nid in loaded_ends),
            )
        )
        bt = datum_tank.get(nid)
        f = f0
        gravity = t_static.meters + (tank_elevation.meters - n_elev.meters)
        if bt is not None:
            tn = net.node_by_id(bt)
            assert tn is not None
            gravity = node_elevation(tn, building, m).meters - n_elev.meters
            f = region_friction[bt].get(nid, f0)
        flowing_head[nid] = gravity - f
        static_head[nid] = gravity

    _apply_inline_devices(
        net=net,
        source_id=t_id,
        adjacency=adjacency,
        reached=friction.keys(),
        flowing_head=flowing_head,
        static_head=static_head,
        setpoint_head=setpoint_head,
        mover_heads=movers,
        datum_tank_of=datum_tank,
    )

    residual_pressure: dict[str, Pressure] = {}
    no_flow_static: dict[str, Pressure] = {}
    min_residual_head = float("inf")
    critical_node_id: str | None = None
    for nid in friction.keys():
        rh = flowing_head[nid]
        residual_pressure[nid] = pressure_from_head(Head(rh))
        no_flow_static[nid] = pressure_from_head(Head(static_head[nid]))
        if nid != t_id and nid in delivery and rh < min_residual_head:
            min_residual_head = rh
            critical_node_id = nid

    if critical_node_id is None:
        critical_node_id = t_id
        min_residual_head = t_static.meters

    deficit = target_head.meters - min_residual_head
    return DownfeedSolution(
        residual_pressure=residual_pressure,
        critical_node_id=critical_node_id,
        min_residual=pressure_from_head(Head(min_residual_head)),
        booster_head_required=Head(deficit if deficit > 0.0 else 0.0),
        no_flow_static_pressure=no_flow_static,
        delivery_node_ids=delivery - {t_id},
    )


solveDownfeed = solve_downfeed
