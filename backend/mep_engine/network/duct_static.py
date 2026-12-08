"""Fan total-static-pressure solve for a supply/return/exhaust duct network.

Ported verbatim from packages/mechx_engine/lib/network/duct_static.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable, Mapping

from ..geometry.building import BuildingLevels, MountingHeights
from ..hydraulics import friction_factor_swamee_jain, reynolds, velocity_from_flow
from ..units import Diameter, FlowRate, Pressure, Roughness, Velocity
from .network import (
    NetEdge,
    Network,
    ServiceType,
    _default_mounting,
    edge_length,
    effective_duct_roughness_for,
)
from .oriented_paths import AdjacencyLink, oriented_path_cost

if TYPE_CHECKING:
    from ..geometry.calibration import ScaleCalibration
    from ..sizing.network_sizing import EdgeSizing

_AIR_DENSITY: float = 1.2
_AIR_KINEMATIC_VISCOSITY: float = 1.5e-5
_GALV_STEEL_ROUGHNESS: float = 9.0e-5


def _flow_from_id(sz: Any) -> str | None:
    if sz is None:
        return None
    return getattr(sz, "flow_from_id", getattr(sz, "flowFromId", None))


def _duct_friction_pa_per_metre(
    q: FlowRate,
    d: Diameter,
    *,
    roughness: Roughness | None = None,
) -> float:
    try:
        from ..sizing import duct_sizing as _ds

        fn = getattr(_ds, "duct_friction_pa_per_metre", None) or getattr(
            _ds, "ductFrictionPaPerMetre", None
        )
        if fn is not None:
            return float(fn(q, d, roughness=roughness))
    except ImportError:
        pass
    v = velocity_from_flow(q, d)
    re = reynolds(v, d, kinematic_viscosity=_AIR_KINEMATIC_VISCOSITY)
    eps = roughness.meters if roughness is not None else _GALV_STEEL_ROUGHNESS
    rel_roughness = eps / d.meters
    f = friction_factor_swamee_jain(re, rel_roughness)
    return f * (1.0 / d.meters) * (_AIR_DENSITY * v.meters_per_second * v.meters_per_second / 2.0)


def _air_velocity_pressure_pa(velocity: Velocity) -> float:
    return _AIR_DENSITY * velocity.meters_per_second * velocity.meters_per_second / 2.0


def _duct_fitting_loss_pa(*, c: float, flow: FlowRate, diameter: Diameter) -> float:
    return c * _air_velocity_pressure_pa(velocity_from_flow(flow, diameter))


@dataclass(frozen=True, init=False, slots=True)
class DuctStaticSolution:
    """Result of [solve_duct_static]: fan total static pressure and index terminal."""

    total_static_pressure: Pressure
    critical_node_id: str
    intake_static_pressure: Pressure

    def __init__(
        self,
        *,
        total_static_pressure: Pressure | None = None,
        totalStaticPressure: Pressure | None = None,
        critical_node_id: str | None = None,
        criticalNodeId: str | None = None,
        intake_static_pressure: Pressure | None = None,
        intakeStaticPressure: Pressure | None = None,
    ) -> None:
        tsp = (
            total_static_pressure
            if total_static_pressure is not None
            else totalStaticPressure
        )
        cn = (
            critical_node_id
            if critical_node_id is not None
            else criticalNodeId
        )
        if tsp is None or cn is None:
            raise TypeError(
                "DuctStaticSolution requires total_static_pressure and critical_node_id"
            )
        isp = (
            intake_static_pressure
            if intake_static_pressure is not None
            else (
                intakeStaticPressure
                if intakeStaticPressure is not None
                else Pressure(0.0)
            )
        )
        object.__setattr__(self, "total_static_pressure", tsp)
        object.__setattr__(self, "critical_node_id", cn)
        object.__setattr__(self, "intake_static_pressure", isp)

    @property
    def totalStaticPressure(self) -> Pressure:
        return self.total_static_pressure

    @property
    def criticalNodeId(self) -> str:
        return self.critical_node_id

    @property
    def intakeStaticPressure(self) -> Pressure:
        return self.intake_static_pressure


def solve_duct_static(
    *,
    net: Network,
    service: ServiceType,
    fan_node_id: str | None = None,
    fanNodeId: str | None = None,
    edge_flows: Mapping[str, FlowRate] | None = None,
    edgeFlows: Mapping[str, FlowRate] | None = None,
    sizing: Mapping[str, EdgeSizing],
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    calibrationBySheet: Mapping[str, ScaleCalibration] | None = None,
    building: BuildingLevels,
    terminal_loss: Pressure | None = None,
    terminalLoss: Pressure | None = None,
    fitting_factor: float = 1.3,
    fittingFactor: float | None = None,
    mounting: MountingHeights | None = None,
    stop_at_node_ids: Iterable[str] | None = None,
    stopAtNodeIds: Iterable[str] | None = None,
) -> DuctStaticSolution:
    """Solve the fan total static for the [service] (air) duct tree fed from [fan_node_id]."""
    fan_id = fan_node_id if fan_node_id is not None else fanNodeId
    eflows = edge_flows if edge_flows is not None else edgeFlows
    cals = (
        calibration_by_sheet
        if calibration_by_sheet is not None
        else calibrationBySheet
    )
    if fan_id is None or eflows is None or cals is None:
        raise TypeError(
            "solve_duct_static requires fan_node_id, edge_flows, and calibration_by_sheet"
        )

    t_loss = (
        terminal_loss
        if terminal_loss is not None
        else (terminalLoss if terminalLoss is not None else Pressure(30.0))
    )
    ff = fittingFactor if fittingFactor is not None else fitting_factor
    m = _default_mounting(mounting)
    stop_raw = (
        stop_at_node_ids if stop_at_node_ids is not None else stopAtNodeIds
    )
    stop_ids: set[str] = set(stop_raw) if stop_raw is not None else set()

    adjacency: dict[str, list[AdjacencyLink]] = {}
    for e in net.edges:
        if e.service != service:
            continue
        adjacency.setdefault(e.from_id, []).append(AdjacencyLink(edge=e, other=e.to_id))
        adjacency.setdefault(e.to_id, []).append(AdjacencyLink(edge=e, other=e.from_id))

    def edge_pa_arriving(edge: NetEdge, arriving: str) -> float:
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
        edge_pa = (
            _duct_friction_pa_per_metre(
                flow,
                edge_sizing.diameter,
                roughness=effective_duct_roughness_for(edge),
            )
            * length.meters
            * ff
        )
        arr_node = net.node_by_id(arriving)
        c = (
            arr_node.component.air_loss_c
            if (arr_node is not None and arr_node.component is not None)
            else 0.0
        )
        if c > 0.0:
            w = edge_sizing.width
            h = edge_sizing.height
            if w is not None and h is not None and w.meters > 0.0 and h.meters > 0.0:
                edge_pa += c * _air_velocity_pressure_pa(
                    Velocity(flow.cubic_meters_per_second / (w.meters * h.meters))
                )
            else:
                edge_pa += _duct_fitting_loss_pa(
                    c=c,
                    flow=flow,
                    diameter=edge_sizing.diameter,
                )
        return edge_pa

    # Round 27 / Round 76 — series-side static (intake on supply, discharge on extract).
    extract = service.is_extract_air
    intake_edge_ids: set[str] = set()
    intake_pa = 0.0

    intake_cost: dict[str, float] = {fan_id: 0.0}
    q: list[str] = [fan_id]
    idx = 0
    while idx < len(q):
        n = q[idx]
        idx += 1
        for link in adjacency.get(n, ()):
            frm = _flow_from_id(sizing.get(link.edge.id))
            expected_from = n if extract else link.other
            if frm != expected_from:
                continue
            if link.other in intake_cost:
                continue
            intake_edge_ids.add(link.edge.id)
            c_val = intake_cost[n] + edge_pa_arriving(
                link.edge, link.other if extract else n
            )
            intake_cost[link.other] = c_val
            if c_val > intake_pa:
                intake_pa = c_val
            q.append(link.other)

    outward_adjacency = (
        adjacency
        if not intake_edge_ids
        else {
            k: [lnk for lnk in v if lnk.edge.id not in intake_edge_ids]
            for k, v in adjacency.items()
        }
    )

    walk_adjacency = (
        outward_adjacency
        if not stop_ids
        else {
            k: ([] if (k != fan_id and k in stop_ids) else v)
            for k, v in outward_adjacency.items()
        }
    )

    def flow_from_for_walk(e: NetEdge) -> str | None:
        f = _flow_from_id(sizing.get(e.id))
        if f is None or not e.service.is_extract_air:
            return f
        return e.to_id if f == e.from_id else (e.from_id if f == e.to_id else None)

    static_pa = oriented_path_cost(
        source_id=fan_id,
        adjacency=walk_adjacency,
        flow_from_of=flow_from_for_walk,
        edge_cost=edge_pa_arriving,
    )

    worst = 0.0
    critical_node_id = fan_id
    for nid, pa in static_pa.items():
        if pa > worst:
            worst = pa
            critical_node_id = nid

    return DuctStaticSolution(
        total_static_pressure=Pressure(worst + intake_pa + t_loss.pascals),
        critical_node_id=critical_node_id,
        intake_static_pressure=Pressure(intake_pa),
    )


solveDuctStatic = solve_duct_static
