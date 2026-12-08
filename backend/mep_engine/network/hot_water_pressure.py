"""Hot-water pressure field carried through water heaters from the solved cold field.

Ported verbatim from packages/mechx_engine/lib/network/hot_water_pressure.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Iterable, Mapping

from ..geometry.building import BuildingLevels, MountingHeights
from ..hydraulics import head_from_pressure
from ..units import FlowRate, Head, Pressure
from .network import NetNode, Network, NodeRole, ServiceType, _default_mounting
from .pressure_solve import DownfeedSolution, PressureSolution, solve_pressurized

if TYPE_CHECKING:
    from ..geometry.calibration import ScaleCalibration
    from ..sizing.network_sizing import EdgeSizing


@dataclass(frozen=True, init=False)
class HotWaterField:
    """The hot-water field carried through the heaters."""

    empty: ClassVar[HotWaterField]

    residual: dict[str, Pressure]
    no_flow_static: dict[str, Pressure]
    delivery_node_ids: set[str]
    shortfall: Head
    critical_node_id: str | None
    heater_ids: set[str]

    def __init__(
        self,
        *,
        residual: Mapping[str, Pressure] | None = None,
        no_flow_static: Mapping[str, Pressure] | None = None,
        noFlowStatic: Mapping[str, Pressure] | None = None,
        delivery_node_ids: Iterable[str] | None = None,
        deliveryNodeIds: Iterable[str] | None = None,
        shortfall: Head | None = None,
        critical_node_id: str | None = None,
        criticalNodeId: str | None = None,
        heater_ids: Iterable[str] | None = None,
        heaterIds: Iterable[str] | None = None,
    ) -> None:
        nfs = no_flow_static if no_flow_static is not None else noFlowStatic
        dni = (
            delivery_node_ids
            if delivery_node_ids is not None
            else deliveryNodeIds
        )
        cn = (
            critical_node_id
            if critical_node_id is not None
            else criticalNodeId
        )
        hids = heater_ids if heater_ids is not None else heaterIds
        object.__setattr__(
            self, "residual", dict(residual) if residual is not None else {}
        )
        object.__setattr__(
            self, "no_flow_static", dict(nfs) if nfs is not None else {}
        )
        object.__setattr__(
            self, "delivery_node_ids", set(dni) if dni is not None else set()
        )
        object.__setattr__(
            self, "shortfall", shortfall if shortfall is not None else Head(0.0)
        )
        object.__setattr__(self, "critical_node_id", cn)
        object.__setattr__(
            self, "heater_ids", set(hids) if hids is not None else set()
        )

    @property
    def noFlowStatic(self) -> dict[str, Pressure]:
        return self.no_flow_static

    @property
    def deliveryNodeIds(self) -> set[str]:
        return self.delivery_node_ids

    @property
    def criticalNodeId(self) -> str | None:
        return self.critical_node_id

    @property
    def heaterIds(self) -> set[str]:
        return self.heater_ids

    @property
    def is_empty(self) -> bool:
        return len(self.residual) == 0

    @property
    def isEmpty(self) -> bool:
        return self.is_empty

    @property
    def critical_residual(self) -> Pressure | None:
        if self.critical_node_id is None:
            return None
        return self.residual.get(self.critical_node_id)

    @property
    def criticalResidual(self) -> Pressure | None:
        return self.critical_residual


HotWaterField.empty = HotWaterField()


def hot_water_heaters(net: Network) -> dict[str, set[str]]:
    """The heater of every hot-water component of [net]: a plant node on both cold and hot edges."""
    cold: set[str] = set()
    hot_adj: dict[str, list[str]] = {}
    for e in net.edges:
        if e.service == ServiceType.coldWater:
            cold.add(e.from_id)
            cold.add(e.to_id)
        if e.service == ServiceType.hotWater:
            hot_adj.setdefault(e.from_id, []).append(e.to_id)
            hot_adj.setdefault(e.to_id, []).append(e.from_id)

    out: dict[str, set[str]] = {}
    seen: set[str] = set()
    for start in sorted(hot_adj.keys()):
        if start in seen:
            continue
        comp: set[str] = {start}
        stack: list[str] = [start]
        seen.add(start)
        while stack:
            cur = stack.pop()
            for o in hot_adj.get(cur, ()):
                if o not in seen:
                    seen.add(o)
                    comp.add(o)
                    stack.append(o)
        heaters: list[str] = []
        for nid in comp:
            if nid in cold:
                node: NetNode | None = net.node_by_id(nid)
                if node is not None and node.role == NodeRole.plant:
                    heaters.append(nid)
        heaters.sort()
        if heaters:
            out[heaters[0]] = comp
    return out


hotWaterHeaters = hot_water_heaters


def solve_hot_water_from_heaters(
    *,
    net: Network,
    cold_residual: Mapping[str, Pressure] | None = None,
    coldResidual: Mapping[str, Pressure] | None = None,
    cold_no_flow: Mapping[str, Pressure] | None = None,
    coldNoFlow: Mapping[str, Pressure] | None = None,
    sizing: Mapping[str, EdgeSizing],
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    calibrationBySheet: Mapping[str, ScaleCalibration] | None = None,
    building: BuildingLevels,
    target_residual: Pressure | None = None,
    targetResidual: Pressure | None = None,
    mounting: MountingHeights | None = None,
    prv_setpoint: Pressure | None = None,
    prvSetpoint: Pressure | None = None,
    heater_loss: Head | None = None,
    heaterLoss: Head | None = None,
    exclude_shortfall_heater_ids: Iterable[str] | None = None,
    excludeShortfallHeaterIds: Iterable[str] | None = None,
) -> HotWaterField:
    """Solve the hot-water field through each heater from the solved cold field."""
    c_res = cold_residual if cold_residual is not None else coldResidual
    c_nf = cold_no_flow if cold_no_flow is not None else coldNoFlow
    cals = (
        calibration_by_sheet
        if calibration_by_sheet is not None
        else calibrationBySheet
    )
    t_res = target_residual if target_residual is not None else targetResidual
    if c_res is None or c_nf is None or cals is None or t_res is None:
        raise TypeError(
            "solve_hot_water_from_heaters requires cold_residual, cold_no_flow, calibration_by_sheet, and target_residual"
        )

    m = _default_mounting(mounting)
    p_set = prv_setpoint if prv_setpoint is not None else prvSetpoint
    h_loss = (
        heater_loss
        if heater_loss is not None
        else (heaterLoss if heaterLoss is not None else Head(0.0))
    )
    excl_raw = (
        exclude_shortfall_heater_ids
        if exclude_shortfall_heater_ids is not None
        else excludeShortfallHeaterIds
    )
    excl: set[str] = set(excl_raw) if excl_raw is not None else set()

    heaters = hot_water_heaters(net)
    if not heaters:
        return HotWaterField.empty

    flows: dict[str, FlowRate] = {
        e.id: sizing[e.id].flow
        for e in net.edges
        if e.service == ServiceType.hotWater and e.id in sizing
    }

    residual: dict[str, Pressure] = {}
    no_flow: dict[str, Pressure] = {}
    delivery: set[str] = set()
    solved: set[str] = set()
    shortfall = 0.0

    for heater in sorted(heaters.keys()):
        in_p = c_res.get(heater)
        if in_p is None:
            continue
        inlet = head_from_pressure(in_p).meters - h_loss.meters
        static_p = c_nf.get(heater, in_p)
        static_inlet = head_from_pressure(static_p).meters - h_loss.meters

        def solve(head_m: float) -> PressureSolution:
            return solve_pressurized(
                net=net,
                service=ServiceType.hotWater,
                source_id=heater,
                edge_flows=flows,
                sizing=sizing,
                calibration_by_sheet=cals,
                building=building,
                target_residual=t_res,
                mounting=m,
                prv_setpoint=p_set,
                mover_heads={heater: Head(head_m)},
            )

        flowing = solve(inlet)
        still = solve(static_inlet)
        solved.add(heater)
        for k, v in flowing.residual_pressure.items():
            if k == heater:
                continue
            residual[k] = v
        for k, v in still.no_flow_static_pressure.items():
            if k == heater:
                continue
            no_flow[k] = v
        delivery.update(flowing.delivery_node_ids)
        need = flowing.required_pump_head.meters
        if (
            flowing.delivery_node_ids
            and heater not in excl
            and need - inlet > shortfall
        ):
            shortfall = need - inlet

    critical: str | None = None
    for nid in sorted(delivery):
        r = residual.get(nid)
        if r is None:
            continue
        if critical is None or r.pascals < residual[critical].pascals - 1e-9:
            critical = nid

    return HotWaterField(
        residual=residual,
        no_flow_static=no_flow,
        delivery_node_ids=delivery,
        shortfall=Head(shortfall),
        critical_node_id=critical,
        heater_ids=solved,
    )


solveHotWaterFromHeaters = solve_hot_water_from_heaters


def merge_least_residual(
    cold: Mapping[str, Pressure],
    hot: Mapping[str, Pressure],
) -> dict[str, Pressure]:
    """Round 57 — merge cold & hot residuals taking the LEAST pressure per shared node."""
    out: dict[str, Pressure] = dict(cold)
    for nid, p in hot.items():
        c = out.get(nid)
        out[nid] = p if (c is None or p.pascals < c.pascals) else c
    return out


mergeLeastResidual = merge_least_residual


def merge_worst_static(
    cold: Mapping[str, Pressure],
    hot: Mapping[str, Pressure],
) -> dict[str, Pressure]:
    """Round 57 — merge cold & hot no-flow statics taking the WORST (largest) per shared node."""
    out: dict[str, Pressure] = dict(cold)
    for nid, p in hot.items():
        c = out.get(nid)
        out[nid] = p if (c is None or p.pascals > c.pascals) else c
    return out


mergeWorstStatic = merge_worst_static


def merge_hot_water_field(
    cold: PressureSolution,
    hot: HotWaterField,
    *,
    target_residual: Pressure | None = None,
    targetResidual: Pressure | None = None,
    required_pump_head: Head | None = None,
    requiredPumpHead: Head | None = None,
    hot_governs: bool = False,
    hotGoverns: bool | None = None,
) -> PressureSolution:
    """[cold] (an upfeed solve) with the hot-water field merged in."""
    t_res = target_residual if target_residual is not None else targetResidual
    if t_res is None:
        raise TypeError("merge_hot_water_field requires target_residual/targetResidual")
    rph = (
        required_pump_head
        if required_pump_head is not None
        else requiredPumpHead
    )
    h_gov = hotGoverns if hotGoverns is not None else hot_governs

    if hot.is_empty and rph is None:
        return cold
    hc = hot.critical_node_id
    hr = hot.critical_residual
    held = cold.target_held_by_design
    if hr is not None and hr.pascals < t_res.pascals - 500.0:
        held = False
    critical = cold.critical_node_id
    if hc is not None and hr is not None:
        if h_gov:
            critical = hc
        elif not held:
            cr = cold.residual_pressure.get(cold.critical_node_id)
            if (
                cr is None
                or hr.pascals < cr.pascals - 1e-9
                or cold.target_held_by_design
            ):
                critical = hc

    return PressureSolution(
        residual_pressure=merge_least_residual(cold.residual_pressure, hot.residual),
        required_pump_head=rph if rph is not None else cold.required_pump_head,
        critical_node_id=critical,
        target_held_by_design=held,
        no_flow_static_pressure=merge_worst_static(
            cold.no_flow_static_pressure,
            hot.no_flow_static,
        ),
        delivery_node_ids={*cold.delivery_node_ids, *hot.delivery_node_ids},
    )


mergeHotWaterField = merge_hot_water_field


def merge_hot_water_downfeed(
    cold: DownfeedSolution,
    hot: HotWaterField,
    *,
    target_residual: Pressure | None = None,
    targetResidual: Pressure | None = None,
) -> DownfeedSolution:
    """[cold] (a downfeed solve) with the hot-water field merged in."""
    t_res = target_residual if target_residual is not None else targetResidual
    if t_res is None:
        raise TypeError("merge_hot_water_downfeed requires target_residual/targetResidual")
    if hot.is_empty:
        return cold
    critical = cold.critical_node_id
    min_r = cold.min_residual
    hc = hot.critical_node_id
    if hc is not None and hot.residual[hc].pascals < min_r.pascals - 1e-9:
        critical = hc
        min_r = hot.residual[hc]
    short = t_res.pascals - min_r.pascals
    booster = head_from_pressure(Pressure(short)) if short > 0.0 else Head(0.0)
    return DownfeedSolution(
        residual_pressure=merge_least_residual(cold.residual_pressure, hot.residual),
        critical_node_id=critical,
        min_residual=min_r,
        booster_head_required=(
            booster
            if booster.meters > cold.booster_head_required.meters
            else cold.booster_head_required
        ),
        target_held_by_design=cold.target_held_by_design,
        no_flow_static_pressure=merge_worst_static(
            cold.no_flow_static_pressure,
            hot.no_flow_static,
        ),
        delivery_node_ids={*cold.delivery_node_ids, *hot.delivery_node_ids},
    )


mergeHotWaterDownfeed = merge_hot_water_downfeed
