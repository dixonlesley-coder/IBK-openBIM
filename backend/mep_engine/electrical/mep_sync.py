"""MEP -> Electrical auto-feed, live electrical solve, and board sync seam.

Ported from:
- lib/store/electrical_feed.dart
- lib/store/electrical_store.dart (`effectiveOriginFaultLevel`, `solveElectricalLive`,
  `withAssignedPhases`, `electricalAllWarnings`, `syncMepEquipment`, helpers)
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import re
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, NamedTuple, Sequence

from ..document.schema import CoolingLoadMethod, ProjectDocument, RoomArea, room_unit_owner_id
from ..geometry.building import BuildingLevels
from ..network.network import NetEdge, NetNode, Network, NodeComponent, ServiceType, node_elevation
if TYPE_CHECKING:
    from ..orchestrator._feed import MepDutyBinding
from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..sizing.cooling_load import AcSelection, ac_input_power_w, select_ac
from ..sizing.ejector import drawn_ejector_pump_ids
from ..sizing.fan import FanDuty
from ..sizing.network_sizing import service_component_roots
from ..sizing.pump import PumpDuty, size_pump
from ..sizing.water_heater import water_heater_phases
from ..standards.profile import _DartStrEnum
from ..standards.puil import PuilProfile
from ..units import ApparentPower, Current, FlowRate, Length, Power, Voltage
from .advanced_study import (
    AdvancedStudy,
    compute_advanced_study,
    service_fault_estimate_for,
    study_supply_design,
)
from .compute import compute_system
from .fault import default_lv_utility_fault_ka, estimated_service_fault_level_a
from .geo_length import LayoutPos
from .load_kind import LoadKind, load_defaults, single_phase_max_w
from .load_list import (
    MepEquipmentLoad,
    MepLoadSource,
    build_equipment_circuits,
    default_motor_cos_phi,
    default_motor_efficiency,
)
from .model import (
    CircuitRole,
    ElectricalCircuit,
    ElectricalPanel,
    ElectricalProject,
    ElectricalSystem,
    PanelSource,
    PhaseLine,
    SupplyKind,
)
from .panel_results import (
    ElectricalCircuitResult,
    ElectricalSystemResult,
    ElectricalWarning,
    PhaseAssignment,
)
from .topology import sanitize_feeder_topology

# ── Constants & Provenance (electrical_store.dart) ──────────────────────────

k_phase_stickiness_a: float = 1.0
k_mep_equipment_panel_id: str = "mep-equipment"
k_mep_equipment_feeder_id: str = "mep-equipment-feeder"
k_default_circuit_length: Length = Length(10)
k_mep_parked_suffix: str = ElectricalCircuit.k_mep_parked_name_suffix
_live_busbar_clearing_time_s: float = 0.1

k_supply_service: ServiceType = ServiceType.coldWater

mep_panel_voltage: Voltage = Voltage(400)
k_supply_pump_load_name: str = "Supply / booster pump"
k_supply_fan_load_name: str = "Supply air fan"
k_fire_pump_load_name: str = "Fire pump"
k_exhaust_fan_load_name: str = "Exhaust air fan"
k_hw_recirc_pump_load_name: str = "HW recirculation pump"

mep_minted_circuit_names: set[str] = {
    *[c.label for c in NodeComponent if c.is_electrical_load],
    *[s.label for s in MepLoadSource],
    k_supply_pump_load_name,
    k_supply_fan_load_name,
    k_fire_pump_load_name,
    k_exhaust_fan_load_name,
    k_hw_recirc_pump_load_name,
}

_k_minted_tag_suffix = re.compile(r"^(.*) ([A-Z]+-\d{2,})$")


def is_mep_minted_circuit_name(name: str) -> bool:
    if name in mep_minted_circuit_names:
        return True
    m = _k_minted_tag_suffix.match(name)
    return m is not None and m.group(1) in mep_minted_circuit_names


k_mep_minted_load_kinds: set[LoadKind] = {
    LoadKind.motor,
    LoadKind.pump,
    LoadKind.hvac,
}


class FaultLevelBasis(_DartStrEnum):
    explicit = "explicit"
    serviceEstimate = "serviceEstimate"
    defaultValue = "defaultValue"
    supplyStudyEstimate = "supplyStudyEstimate"
    generatorEstimate = "generatorEstimate"
    inverterEstimate = "inverterEstimate"


def service_fault_estimate_basis(project: ElectricalProject) -> FaultLevelBasis:
    if project.transformer_kva is not None and project.transformer_kva.volt_amperes > 0:
        return FaultLevelBasis.serviceEstimate
    if project.supply_kind == SupplyKind.generator:
        return FaultLevelBasis.generatorEstimate
    if project.supply_kind == SupplyKind.solar:
        return FaultLevelBasis.inverterEstimate
    cap = project.supply_capacity_va.volt_amperes if project.supply_capacity_va is not None else 0.0
    return (
        FaultLevelBasis.serviceEstimate
        if cap > 0
        else FaultLevelBasis.supplyStudyEstimate
    )


class EffectiveFaultLevel(NamedTuple):
    amperes: float
    basis: FaultLevelBasis


@dual_kwargs
def effective_origin_fault_level(
    project: ElectricalProject,
    *,
    demand: ApparentPower | None = None,
    result: ElectricalSystemResult | None = None,
) -> EffectiveFaultLevel:
    explicit = project.origin_fault_level_a
    if explicit is not None:
        return EffectiveFaultLevel(amperes=explicit.amperes, basis=FaultLevelBasis.explicit)
    if result is not None and demand is None:
        est = service_fault_estimate_for(project, result)
    else:
        est = estimated_service_fault_level_a(
            project,
            demand=demand or (result.supply.demand_va if result is not None else None),
            supply=None if result is None else study_supply_design(project, result),
        )
    if est is not None:
        return EffectiveFaultLevel(
            amperes=est.amperes,
            basis=service_fault_estimate_basis(project),
        )
    return EffectiveFaultLevel(
        amperes=default_lv_utility_fault_ka * 1000.0,
        basis=FaultLevelBasis.defaultValue,
    )


def effective_busbar_clearing_time_s(project: ElectricalProject) -> float:
    return (
        project.busbar_clearing_time_s
        if project.busbar_clearing_time_s is not None
        else _live_busbar_clearing_time_s
    )


@dual_kwargs
def solve_electrical_live(
    project: ElectricalProject,
    *,
    calibrations: Mapping[str, Any] | None = None,
    building: BuildingLevels | None = None,
    diversity_library: Any | None = None,
    profile: PuilProfile | None = None,
) -> ElectricalSystemResult:
    """Mirror Dart's `solveElectricalLive` (electrical_store.dart)."""
    prof = profile if profile is not None else PuilProfile()
    cal_map = dict(calibrations) if calibrations is not None else {}

    def solve(origin_fault_a: float) -> ElectricalSystemResult:
        return compute_system(
            prof,
            project,
            calibration_by_sheet=cal_map,
            building=building,
            origin_fault_level=Current(origin_fault_a),
            busbar_clearing_time_s=effective_busbar_clearing_time_s(project),
            diversity_library=diversity_library,
            phase_reassign_threshold_a=k_phase_stickiness_a,
        )

    first = effective_origin_fault_level(project)
    result = solve(first.amperes)
    if first.basis != FaultLevelBasis.explicit:
        second = effective_origin_fault_level(project, result=result)
        if abs(second.amperes - first.amperes) > 1e-9:
            result = solve(second.amperes)
    return result


def with_assigned_phases(
    project: ElectricalProject, result: ElectricalSystemResult
) -> ElectricalProject:
    """Mirror `withAssignedPhases` (electrical_store.dart)."""
    def line_of(a: PhaseAssignment | None) -> PhaseLine | None:
        if a == PhaseAssignment.l1:
            return PhaseLine.l1
        if a == PhaseAssignment.l2:
            return PhaseLine.l2
        if a == PhaseAssignment.l3:
            return PhaseLine.l3
        return None

    changed = False
    panels: list[ElectricalPanel] = []
    for p in project.panels:
        pr = result.panels.get(p.id)
        solved: dict[str, PhaseLine | None] = (
            {c.circuit_id: line_of(c.phase) for c in pr.circuits}
            if pr is not None
            else {}
        )
        panel_changed = False
        circuits: list[ElectricalCircuit] = []
        for c in p.circuits:
            line = solved.get(c.id)
            if line == c.assigned_phase:
                circuits.append(c)
                continue
            panel_changed = True
            circuits.append(
                c.copy_with(clear_assigned_phase=True)
                if line is None
                else c.copy_with(assigned_phase=line)
            )
        if panel_changed:
            changed = True
            panels.append(p.copy_with(circuits=circuits))
        else:
            panels.append(p)
    return project.with_panels(panels) if changed else project


def electrical_all_warnings(
    sys: ElectricalSystemResult, advanced: AdvancedStudy
) -> list[ElectricalWarning]:
    """Mirror `electricalAllWarningsProvider` (electrical_store.dart)."""
    seen: set[tuple[str, str | None, str | None]] = set()
    out: list[ElectricalWarning] = []
    for w in [*sys.warnings, *advanced.fault.warnings, *advanced.warnings]:
        key = (w.code, w.panel_id, w.circuit_id)
        if key in seen:
            continue
        seen.add(key)
        out.append(w)
    return out


# ── MEP->Electrical Auto-Feed (electrical_feed.dart) ────────────────────────


def _is_pump_component(c: NodeComponent | None) -> bool:
    return c in (NodeComponent.pump, NodeComponent.boosterSet)


def _services_at(net: Network, node_id: str) -> set[ServiceType]:
    return {e.service for e in net.edges if e.from_id == node_id or e.to_id == node_id}


def _on_fire_service(s: set[ServiceType]) -> bool:
    return ServiceType.fireHydrant in s or ServiceType.fireSprinkler in s


def _source_for(c: NodeComponent) -> MepLoadSource:
    if c == NodeComponent.pump:
        return MepLoadSource.supplyPump
    if c == NodeComponent.boosterSet:
        return MepLoadSource.boosterPump
    if c in (NodeComponent.supplyFan, NodeComponent.ahu):
        return MepLoadSource.supplyFan
    if c == NodeComponent.exhaustFan:
        return MepLoadSource.exhaustFan
    if c in (
        NodeComponent.fcu,
        NodeComponent.acCassette,
        NodeComponent.acSplitWall,
        NodeComponent.acDucted,
    ):
        return MepLoadSource.hvacUnit
    return MepLoadSource.generic


def _phases_for(c: NodeComponent) -> int:
    if c in (NodeComponent.fcu, NodeComponent.acSplitWall, NodeComponent.acCassette):
        return 1
    return 3


class AcUnitShare(NamedTuple):
    room: RoomArea
    btu_per_hr: float
    unit: AcSelection
    input_w: float

    @property
    def btuPerHr(self) -> float:
        return self.btu_per_hr

    @property
    def inputW(self) -> float:
        return self.input_w


@dual_kwargs
def ac_unit_share(
    net: Network,
    rooms: Sequence[RoomArea],
    mpp_for: Callable[[str], float | None],
    node: NetNode,
    *,
    method: CoolingLoadMethod | str = CoolingLoadMethod.simple,
) -> AcUnitShare | None:
    owner_id = room_unit_owner_id(node, rooms)
    if owner_id is None:
        return None
    room = next(r for r in rooms if r.id == owner_id)
    load = room.cooling_load(mpp_for(room.sheet_id), method=method, rooms=rooms)
    if load is None:
        return None
    count = sum(
        1
        for n in net.nodes
        if RoomArea.is_ac_component(n.component) and room_unit_owner_id(n, rooms) == room.id
    )
    if count == 0:
        return None
    per_unit_btu = load.btu_per_hr / count
    per_unit = select_ac(per_unit_btu)
    inp = ac_input_power_w(
        cooling_btu_per_hr=per_unit_btu if per_unit.exceeds_range else per_unit.nominal_btu_per_hr
    )
    return AcUnitShare(room=room, btu_per_hr=per_unit_btu, unit=per_unit, input_w=inp)


class NodeLoadSource(_DartStrEnum):
    explicit = "explicit"
    solvedDuty = "solvedDuty"
    roomPk = "roomPk"
    roomAir = "roomAir"
    componentDefault = "componentDefault"


@dual_dataclass
class NodeFedLoad:
    watts: float
    input: float | None
    source: NodeLoadSource


@dataclass(frozen=True, slots=True)
class NodeEquipmentDuty:
    motor: Power
    input: Power
    pump: PumpDuty | None = None


@dual_kwargs
def compute_mep_duty_binding(
    net: Network,
    *,
    building: BuildingLevels | None = None,
    mounting: Any | None = None,
    bore_of: Callable[[str], float | None] | None = None,
    parallel_leg_edge_ids: set[str] | frozenset[str] = frozenset(),
    primary_supply_pump_node_id: str | None = None,
    supply_booster_node_id: str | None = None,
    supply_fan_root_node_id: str | None = None,
    exhaust_fan_root_node_id: str | None = None,
    assumed_fire_jockeys: set[str] | frozenset[str] = frozenset(),
) -> MepDutyBinding:
    from ..orchestrator._feed import (
        MepDutyBinding,
        duplex_ejector_standbys,
        parallel_fire_pump_roles,
        parallel_standby_pumps,
    )

    fire: set[str] = set()
    supply_pumps: list[str] = []
    hw_pumps: list[str] = []
    for n in net.nodes:
        if not _is_pump_component(n.component):
            continue
        svc = _services_at(net, n.id)
        if _on_fire_service(svc):
            fire.add(n.id)
        elif k_supply_service in svc:
            supply_pumps.append(n.id)
        elif ServiceType.hotWater in svc:
            hw_pumps.append(n.id)

    supply_pump: str | None = None
    if supply_pumps:
        roots = set(service_component_roots(net, k_supply_service).values())
        if primary_supply_pump_node_id is not None and primary_supply_pump_node_id in supply_pumps:
            supply_pump = primary_supply_pump_node_id
        elif supply_booster_node_id is not None and supply_booster_node_id in supply_pumps:
            supply_pump = supply_booster_node_id
        else:
            supply_pump = next((p for p in supply_pumps if p in roots), supply_pumps[0])

    bore_fn = bore_of if bore_of is not None else (lambda _eid: None)
    if len(fire) < 2:
        roles_standby: set[str] = set()
        roles_jockey: set[str] = set()
        roles_assumed: set[str] = set()
    else:
        roles = parallel_fire_pump_roles(
            net,
            fire,
            bore=bore_fn,
            parallel_leg_edge_ids=parallel_leg_edge_ids,
            elevation_of=(
                (lambda n: node_elevation(n, building, mounting).meters)
                if (building is not None and mounting is not None)
                else None
            ),
        )
        roles_standby = roles.standby
        roles_jockey = roles.jockey
        roles_assumed = roles.assumed_jockey

    supply_standby = (
        {}
        if len(supply_pumps) < 2
        else parallel_standby_pumps(
            net,
            set(supply_pumps),
            on_service=lambda e: e.service == k_supply_service,
            bore=bore_fn,
            parallel_leg_edge_ids=parallel_leg_edge_ids,
            leg_only=True,
        )
    )
    hw_standby = (
        {}
        if len(hw_pumps) < 2
        else parallel_standby_pumps(
            net,
            hw_pumps,
            on_service=lambda e: e.service == ServiceType.hotWater,
            bore=bore_fn,
            parallel_leg_edge_ids=parallel_leg_edge_ids,
            leg_only=True,
        )
    )
    if supply_pump is not None and supply_pump in supply_standby:
        supply_pump = supply_standby[supply_pump]

    def electrical_load_id(nid: str | None) -> str | None:
        if nid is None:
            return None
        node = net.node_by_id(nid)
        c = node.component if node is not None else None
        return nid if (c is not None and c.is_electrical_load) else None

    return MepDutyBinding(
        fire_pump_node_ids=fire,
        supply_pump_node_id=supply_pump,
        supply_fan_node_id=electrical_load_id(supply_fan_root_node_id),
        exhaust_fan_node_id=electrical_load_id(exhaust_fan_root_node_id),
        hw_recirc_pump_node_ids=set(hw_pumps),
        fire_standby_pump_node_ids=roles_standby,
        fire_jockey_pump_node_ids=roles_jockey,
        fire_assumed_jockey_pump_node_ids=(
            roles_assumed | {jid for jid in assumed_fire_jockeys if jid in roles_jockey}
        ),
        supply_standby_pump_node_ids=supply_standby,
        hw_standby_pump_node_ids=set(hw_standby.keys()),
        hw_standby_duty_of=hw_standby,
        ejector_standby_pump_node_ids=duplex_ejector_standbys(net, drawn_ejector_pump_ids(net)),
    )


@dual_kwargs
def compute_node_fed_loads(
    net: Network,
    rooms: Sequence[RoomArea],
    mpp_for: Callable[[str], float | None],
    *,
    duties: Mapping[str, NodeEquipmentDuty] | None = None,
    room_air_units: Mapping[str, Any] | None = None,
    cooling_load_method: CoolingLoadMethod | str = CoolingLoadMethod.simple,
) -> dict[str, NodeFedLoad]:
    duties_map = duties or {}
    room_air_map = room_air_units or {}
    out: dict[str, NodeFedLoad] = {}
    for n in net.nodes:
        c = n.component
        if c is None or not c.is_electrical_load:
            continue
        ac_watts = (
            sh.input_w
            if (RoomArea.is_ac_component(c) and (sh := ac_unit_share(net, rooms, mpp_for, n, method=cooling_load_method)) is not None)
            else None
        )
        duty = duties_map.get(n.id)
        ac_governs = ac_watts is not None and (duty is None or ac_watts >= duty.input.watts)
        inp = n.electrical_load_w if n.electrical_load_w is not None else (
            ac_watts if ac_governs else (duty.input.watts if duty is not None else ac_watts)
        )
        if n.electrical_load_w is not None:
            out[n.id] = NodeFedLoad(n.electrical_load_w, inp, NodeLoadSource.explicit)
        elif ac_governs:
            assert ac_watts is not None
            out[n.id] = NodeFedLoad(ac_watts, inp, NodeLoadSource.roomPk)
        elif duty is not None:
            out[n.id] = NodeFedLoad(duty.motor.watts, inp, NodeLoadSource.solvedDuty)
        elif ac_watts is not None:
            out[n.id] = NodeFedLoad(ac_watts, inp, NodeLoadSource.roomPk)
        elif n.id in room_air_map:
            ra = room_air_map[n.id]
            ra_duty = getattr(ra, "duty", ra)
            motor = ra_duty.selected_motor
            out[n.id] = NodeFedLoad(
                motor.watts,
                MepEquipmentLoad.nameplate_input(
                    ra_duty.motor_input_power, motor, default_motor_efficiency
                ).watts,
                NodeLoadSource.roomAir,
            )
        else:
            out[n.id] = NodeFedLoad(c.default_motor_kw * 1000.0, inp, NodeLoadSource.componentDefault)
    return out


@dual_kwargs
def placed_equipment_loads(
    net: Network,
    bind: MepDutyBinding,
    fed: Mapping[str, NodeFedLoad],
    *,
    transfers: set[str] | frozenset[str] = frozenset(),
) -> list[MepEquipmentLoad]:
    from ..report.riser_tags import equipment_node_tags

    tags = equipment_node_tags(net)
    loads: list[MepEquipmentLoad] = []
    for n in net.nodes:
        c = n.component
        if c is None or not c.is_electrical_load:
            continue
        f = fed.get(n.id)
        if f is None or f.watts <= 0:
            continue
        fire = n.id in bind.fire_pump_node_ids
        standby_target = bind.supply_standby_pump_node_ids.get(n.id)
        transfer = c == NodeComponent.pump and (n.id in transfers or (standby_target in transfers))
        if fire:
            src = MepLoadSource.firePump
        elif n.id in bind.hw_recirc_pump_node_ids:
            src = MepLoadSource.hotWaterRecircPump
        elif transfer:
            src = MepLoadSource.transferPump
        elif c == NodeComponent.waterHeater:
            src = MepLoadSource.waterHeater
        else:
            src = _source_for(c)
        tag = tags.get(n.id, "")
        loads.append(
            MepEquipmentLoad(
                id=f"node-{n.id}",
                name=f"{c.label} {tag}".strip(),
                source=src,
                mechanical_power=Power(f.watts),
                electrical_input_power=None if f.input is None else Power(f.input),
                demand_factor=0.0 if n.id in bind.standby_pump_node_ids else None,
                phases=(
                    water_heater_phases(f.watts / 1000.0, single_phase_max_w=single_phase_max_w)
                    if c == NodeComponent.waterHeater
                    else _phases_for(c)
                ),
                cos_phi=(
                    load_defaults[LoadKind.heating].cos_phi
                    if c == NodeComponent.waterHeater
                    else default_motor_cos_phi
                ),
                motor_efficiency=1.0 if c == NodeComponent.waterHeater else default_motor_efficiency,
                load_pos=LayoutPos(
                    sheet_id=n.sheet_id,
                    floor_index=n.floor_index,
                    x=n.x,
                    y=n.y,
                ),
            )
        )
    return loads


# ── Board Sync Logic (electrical_store.dart) ────────────────────────────────


def _is_minted_demand_factor(c: ElectricalCircuit, legacy: bool) -> bool:
    is_one = abs(c.demand_factor - 1.0) < 1e-9
    is_zero = abs(c.demand_factor) < 1e-9
    if legacy and not c.life_safety:
        return is_one
    return is_one or is_zero


def _parked_mep_way(c: ElectricalCircuit) -> ElectricalCircuit:
    return ElectricalCircuit(
        id=c.id,
        name=c.name if c.name.endswith(k_mep_parked_suffix) else f"{c.name}{k_mep_parked_suffix}",
        role=c.role,
        load_w=c.load_w,
        points=c.points,
        cos_phi=c.cos_phi,
        length=c.length,
        load_kind=c.load_kind,
        is_lighting=c.is_lighting,
        demand_factor=c.demand_factor,
        motor_kw=c.motor_kw,
        phases=c.phases,
        life_safety=c.life_safety,
        cable_type=c.cable_type,
        laying=c.laying,
        cable_override_mm2=c.cable_override_mm2,
        breaker_override_a=c.breaker_override_a,
        grouping_count_override=c.grouping_count_override,
        phase_override=c.phase_override,
        busbar_break_before=c.busbar_break_before,
        feeds_panel_id=c.feeds_panel_id,
        fla_override_a=c.fla_override_a,
        starter_type=c.starter_type,
        load_pos=c.load_pos,
        demand_factor_user_set=c.demand_factor_user_set,
        cos_phi_user_set=c.cos_phi_user_set,
        phases_user_set=c.phases_user_set,
        load_kind_user_set=c.load_kind_user_set,
        legacy_provenance=c.legacy_provenance,
    )


def _refreshed_mep_way(c: ElectricalCircuit, fresh: ElectricalCircuit) -> ElectricalCircuit:
    minted_cable = c.cable_type is None or (c.life_safety and c.cable_type == "FRC")
    minted_demand = (not c.demand_factor_user_set) and _is_minted_demand_factor(
        c, c.legacy_provenance
    )
    minted_name = is_mep_minted_circuit_name(c.name)
    legacy = c.legacy_provenance
    cos_user = c.cos_phi_user_set or (
        legacy
        and abs(c.cos_phi - fresh.cos_phi) > 1e-9
        and abs(c.cos_phi - default_motor_cos_phi) > 1e-9
    )
    phases_user = c.phases_user_set or (legacy and c.phases != fresh.phases)
    demand_user = c.demand_factor_user_set or (legacy and not minted_demand)
    return c.copy_with(
        name=fresh.name if minted_name else None,
        phases=None if phases_user else fresh.phases,
        clear_phases=(not phases_user) and fresh.phases is None,
        load_kind=fresh.load_kind,
        cos_phi=None if cos_user else fresh.cos_phi,
        demand_factor=fresh.demand_factor if minted_demand else None,
        cos_phi_user_set=cos_user,
        phases_user_set=phases_user,
        load_kind_user_set=False,
        demand_factor_user_set=demand_user,
        legacy_provenance=False,
        load_w=fresh.load_w,
        motor_kw=fresh.motor_kw,
        fla_override_a=fresh.fla_override_a,
        clear_fla_override_a=fresh.fla_override_a is None,
        life_safety=fresh.life_safety,
        load_pos=fresh.load_pos,
        clear_load_pos=fresh.load_pos is None,
        cable_type=fresh.cable_type if minted_cable else None,
        clear_cable_type=minted_cable and fresh.cable_type is None,
    )


def _readopted_mep_way(
    parked: ElectricalCircuit, fresh: ElectricalCircuit
) -> ElectricalCircuit:
    new_name = (
        parked.name[: len(parked.name) - len(k_mep_parked_suffix)]
        if parked.name.endswith(k_mep_parked_suffix)
        else parked.name
    )
    return _refreshed_mep_way(
        parked.copy_with(name=new_name, source_equipment_id=fresh.source_equipment_id),
        fresh,
    )


def _is_pristine_derived_way(c: ElectricalCircuit) -> bool:
    return (
        is_mep_minted_circuit_name(c.name)
        and c.role == CircuitRole.branch
        and c.points == 1
        and abs(c.cos_phi - default_motor_cos_phi) < 1e-9
        and not c.is_lighting
        and not c.demand_factor_user_set
        and _is_minted_demand_factor(c, c.legacy_provenance)
        and not c.cos_phi_user_set
        and not c.phases_user_set
        and not c.load_kind_user_set
        and not c.busbar_break_before
        and abs(c.length.meters - k_default_circuit_length.meters) < 1e-9
        and not c.length_user_set
        and (c.cable_type is None or (c.life_safety and c.cable_type == "FRC"))
        and c.laying is None
        and c.cable_override_mm2 is None
        and c.breaker_override_a is None
        and c.grouping_count_override is None
        and c.phase_override is None
        and c.starter_type is None
        and c.feeds_panel_id is None
    )


def _same_circuits(a: Sequence[ElectricalCircuit], b: Sequence[ElectricalCircuit]) -> bool:
    if a is b:
        return True
    if len(a) != len(b):
        return False
    for ca, cb in zip(a, b):
        if ca is cb:
            continue
        if json.dumps(ca.to_json(), sort_keys=True) != json.dumps(cb.to_json(), sort_keys=True):
            return False
    return True


def _fresh_feeder_id(panels: Sequence[ElectricalPanel]) -> str:
    taken = {c.id for p in panels for c in p.circuits}
    if k_mep_equipment_feeder_id not in taken:
        return k_mep_equipment_feeder_id
    i = 1
    while f"c-mep-{i}" in taken:
        i += 1
    return f"c-mep-{i}"


def _sync_mep_feeder_cable(project: ElectricalProject) -> ElectricalProject:
    board = next((p for p in project.panels if p.id == k_mep_equipment_panel_id), None)
    feeder_id = board.fed_by_circuit_id if board is not None else None
    if board is None or feeder_id is None:
        return project
    life = any(c.life_safety and c.load_kind != LoadKind.spare for c in board.circuits)

    def update(c: ElectricalCircuit) -> ElectricalCircuit | None:
        if c.id != feeder_id or c.feeds_panel_id != k_mep_equipment_panel_id:
            return None
        ctype = c.cable_type
        if life and (ctype is None or ctype == ""):
            return c.copy_with(cable_type="FRC", cable_type_auto=True)
        if (not life) and ctype == "FRC" and c.cable_type_auto:
            return c.copy_with(clear_cable_type=True, cable_type_auto=False)
        return None

    changed = False
    panels: list[ElectricalPanel] = []
    for p in project.panels:
        touched = False
        circuits: list[ElectricalCircuit] = []
        for c in p.circuits:
            u = update(c)
            if u is None:
                circuits.append(c)
            else:
                touched = True
                circuits.append(u)
        if touched:
            changed = True
            panels.append(p.copy_with(circuits=circuits))
        else:
            panels.append(p)
    return project.with_panels(panels) if changed else project


def sync_mep_equipment(
    project: ElectricalProject, derived: Sequence[ElectricalCircuit]
) -> ElectricalProject:
    """Mirror `ElectricalProjectController.syncMepEquipment` (electrical_store.dart)."""
    existing = next((p for p in project.panels if p.id == k_mep_equipment_panel_id), None)
    if not derived and existing is None:
        return project

    derived_by_source = {
        c.source_equipment_id: c
        for c in derived
        if c.source_equipment_id is not None
    }
    derived_index = {
        c.source_equipment_id: i
        for i, c in enumerate(derived)
        if c.source_equipment_id is not None
    }

    merged: list[ElectricalCircuit] = []
    refreshed: set[str] = set()
    if existing is not None:
        for c in existing.circuits:
            src = c.source_equipment_id
            if src is None:
                merged.append(c)
                continue
            fresh = derived_by_source.get(src)
            if fresh is None:
                if not _is_pristine_derived_way(c):
                    merged.append(_parked_mep_way(c))
                continue
            merged.append(_refreshed_mep_way(c, fresh))
            refreshed.add(src)

    foreign_ids = {
        c.id
        for p in project.panels
        if p.id != k_mep_equipment_panel_id
        for c in p.circuits
    }
    for c in derived:
        src = c.source_equipment_id
        if src is None or src in refreshed:
            continue
        if c.id in foreign_ids:
            refreshed.add(src)
            continue
        parked_index = next(
            (i for i, m in enumerate(merged) if m.source_equipment_id is None and m.id == c.id),
            -1,
        )
        if parked_index >= 0:
            merged[parked_index] = _readopted_mep_way(merged[parked_index], c)
        else:
            k = derived_index[src]
            at = next(
                (
                    i
                    for i, m in enumerate(merged)
                    if m.source_equipment_id is not None
                    and derived_index.get(m.source_equipment_id, -1) > k
                ),
                -1,
            )
            if at < 0:
                merged.append(c)
            else:
                merged.insert(at, c)
        refreshed.add(src)

    others = [p for p in project.panels if p.id != k_mep_equipment_panel_id]
    if not merged:
        if existing is None:
            return project
        out_project = project.with_panels(sanitize_feeder_topology(others))
        return _sync_mep_feeder_cable(out_project)

    if existing is not None:
        if not _same_circuits(existing.circuits, merged):
            out_project = project.with_panels(
                [
                    existing.copy_with(circuits=merged) if p.id == k_mep_equipment_panel_id else p
                    for p in project.panels
                ]
            )
        else:
            out_project = project
        return _sync_mep_feeder_cable(out_project)

    fed = {c.feeds_panel_id for p in others for c in p.circuits if c.feeds_panel_id is not None}
    roots = [p for p in others if p.id not in fed]
    single_phase_service = bool(roots) and all(
        p.system == ElectricalSystem.singlePhase for p in roots
    )
    mep_system = (
        ElectricalSystem.singlePhase if single_phase_service else ElectricalSystem.threePhase
    )
    mep_voltage = roots[0].voltage if single_phase_service else Voltage(400)
    if len(roots) != 1:
        out_project = project.with_panels(
            [
                *others,
                ElectricalPanel(
                    id=k_mep_equipment_panel_id,
                    name="MEP Equipment",
                    tag="MEP",
                    system=mep_system,
                    voltage=mep_voltage,
                    circuits=merged,
                ),
            ]
        )
        return _sync_mep_feeder_cable(out_project)

    root = roots[0]
    feeder_id = _fresh_feeder_id(others)
    out_project = project.with_panels(
        [
            *[
                p.copy_with(
                    circuits=[
                        *p.circuits,
                        ElectricalCircuit(
                            id=feeder_id,
                            name="Feeder to MEP Equipment",
                            load_kind=LoadKind.feeder,
                            feeds_panel_id=k_mep_equipment_panel_id,
                            length=k_default_circuit_length,
                        ),
                    ]
                )
                if p.id == root.id
                else p
                for p in others
            ],
            ElectricalPanel(
                id=k_mep_equipment_panel_id,
                name="MEP Equipment",
                tag="MEP",
                system=root.system,
                voltage=(
                    root.voltage if root.system == ElectricalSystem.singlePhase else Voltage(400)
                ),
                source_type=PanelSource.feeder,
                fed_by_circuit_id=feeder_id,
                circuits=merged,
            ),
        ]
    )
    return _sync_mep_feeder_cable(out_project)


def _extract_dict_pump_duty(d: Mapping[str, Any] | None) -> PumpDuty | None:
    if not isinstance(d, Mapping):
        return None
    flow_lps = d.get("flow_lps")
    head_m = d.get("head_m")
    motor_kw = d.get("motor_kw")
    if flow_lps is None or head_m is None or motor_kw is None:
        return None
    duty = size_pump(
        flow=FlowRate.liters_per_second(float(flow_lps)),
        head=Head_or_m(float(head_m)),
    )
    return duty


def Head_or_m(m: float) -> Any:
    from ..units import Head

    return Head(m)


def _pump_duty_from_any(obj: Any) -> PumpDuty | None:
    if isinstance(obj, PumpDuty):
        return obj
    if isinstance(obj, Mapping):
        flow_lps = obj.get("flow_lps")
        head_m = obj.get("head_m")
        if flow_lps is not None and head_m is not None:
            return size_pump(
                flow=FlowRate.liters_per_second(float(flow_lps)),
                head=Head_or_m(float(head_m)),
            )
    return None


def _fan_duty_from_any(obj: Any) -> FanDuty | None:
    if isinstance(obj, FanDuty):
        return obj
    if isinstance(obj, Mapping):
        q_lps = obj.get("airflow_lps")
        stat_pa = obj.get("total_static_pa")
        if q_lps is not None and stat_pa is not None:
            from ..sizing.fan import size_fan

            return size_fan(
                airflow=FlowRate.liters_per_second(float(q_lps)),
                total_static=Pressure_or_pa(float(stat_pa)),
            )
    return None


def Pressure_or_pa(pa: float) -> Any:
    from ..units import Pressure

    return Pressure(pa)


def sync_mep_duties(
    doc: ProjectDocument, solve_result: Any | None = None
) -> ElectricalProject:
    """Derive MEP equipment circuits from `doc` (and `solve_result` if provided)
    and return the synced `ElectricalProject` (used by `mep_api.py` & tests).
    """
    project = doc.electrical if doc.electrical is not None else ElectricalProject()
    net = doc.network
    rooms = doc.rooms
    building = doc.building
    mounting = doc.mounting
    settings = doc.settings

    def mpp_for(sheet_id: str) -> float | None:
        cal = doc.calibrations.get(sheet_id)
        return cal.meters_per_pixel if cal is not None else None

    # Extract sizing / duties from solve_result when present (supports dict or MepSolveResult)
    edge_sizing: Mapping[str, Any] = {}
    water_solve: Mapping[str, Any] = {}
    fire_dict: Mapping[str, Any] = {}
    hvac_dict: Mapping[str, Any] = {}
    if solve_result is not None:
        if isinstance(solve_result, Mapping):
            edge_sizing = solve_result.get("edge_sizing") or {}
            water_solve = solve_result.get("water_solve") or {}
            fire_dict = solve_result.get("fire") or {}
            hvac_dict = solve_result.get("hvac_and_hw") or {}
        else:
            edge_sizing = getattr(solve_result, "edge_sizing", None) or {}
            water_solve = getattr(solve_result, "water_solve", None) or {}
            fire_dict = getattr(solve_result, "fire", None) or {}
            hvac_dict = getattr(solve_result, "hvac_and_hw", None) or {}

    def bore_fn(eid: str) -> float | None:
        es = edge_sizing.get(eid)
        if es is None:
            return None
        if isinstance(es, Mapping):
            d = es.get("diameter_mm")
            return float(d) if d is not None else None
        diam = getattr(es, "diameter", None)
        return diam.in_millimeters if diam is not None else None

    primary_supply_pump = (
        water_solve.get("primary_supply_pump_node_id")
        if isinstance(water_solve, Mapping)
        else None
    )
    duct_static = (
        hvac_dict.get("duct_static") if isinstance(hvac_dict, Mapping) else None
    ) or {}
    sys_by_svc = duct_static.get("systems_by_service") or {}
    supply_air_systems = sys_by_svc.get("duct") or []
    exhaust_air_systems = sys_by_svc.get("exhaust") or []
    supply_fan_root = (
        supply_air_systems[0].get("fan_node_id")
        if supply_air_systems and isinstance(supply_air_systems[0], Mapping)
        else None
    )
    exhaust_fan_root = (
        exhaust_air_systems[0].get("fan_node_id")
        if exhaust_air_systems and isinstance(exhaust_air_systems[0], Mapping)
        else None
    )

    bind = compute_mep_duty_binding(
        net,
        building=building,
        mounting=mounting,
        bore_of=bore_fn,
        primary_supply_pump_node_id=primary_supply_pump,
        supply_fan_root_node_id=supply_fan_root,
        exhaust_fan_root_node_id=exhaust_fan_root,
    )

    # Collect per-node duties
    duties: dict[str, NodeEquipmentDuty] = {}
    supply_pump_duty = _pump_duty_from_any(
        water_solve.get("pump_duty") if isinstance(water_solve, Mapping) else None
    )
    mover_duties_raw = (
        water_solve.get("supply_mover_duties") if isinstance(water_solve, Mapping) else None
    ) or {}
    transfer_ids: set[str] = set()
    mover_duties: dict[str, PumpDuty] = {}
    for mid, mdata in mover_duties_raw.items():
        if isinstance(mdata, Mapping) and mdata.get("is_transfer"):
            transfer_ids.add(mid)
        pd = _pump_duty_from_any(mdata)
        if pd is not None:
            mover_duties[mid] = pd

    fire_rating = (fire_dict.get("fire_pump_rating") if isinstance(fire_dict, Mapping) else None) or {}
    fire_pump_duty = _pump_duty_from_any(fire_rating.get("fire_pump_duty"))
    fire_jockey_duty = _pump_duty_from_any(fire_rating.get("fire_jockey_duty"))

    fan_duty_sec = (hvac_dict.get("fan_duty") if isinstance(hvac_dict, Mapping) else None) or {}
    primary_duct_fan = _fan_duty_from_any(fan_duty_sec.get("primary_duct_fan"))
    primary_exhaust_fan = _fan_duty_from_any(fan_duty_sec.get("primary_exhaust_fan"))
    supply_fans_by_root = {
        k: fd
        for k, v in (fan_duty_sec.get("supply_by_root") or {}).items()
        if (fd := _fan_duty_from_any(v)) is not None
    }
    exhaust_fans_by_root = {
        k: fd
        for k, v in (fan_duty_sec.get("exhaust_by_root") or {}).items()
        if (fd := _fan_duty_from_any(v)) is not None
    }

    wh_designs = (hvac_dict.get("water_heaters") if isinstance(hvac_dict, Mapping) else None) or {}

    for n in net.nodes:
        c = n.component
        if c is None or not c.is_electrical_load:
            continue
        if c == NodeComponent.waterHeater and n.id in wh_designs:
            wh = wh_designs[n.id]
            el_kw = wh.get("element_kw") if isinstance(wh, Mapping) else getattr(wh, "element_kw", None)
            if el_kw is not None and float(el_kw) > 0:
                pw = Power.kilo_watts(float(el_kw))
                duties[n.id] = NodeEquipmentDuty(motor=pw, input=pw, pump=None)
                continue
        if n.id in bind.fire_pump_node_ids:
            is_jockey = n.id in bind.fire_jockey_pump_node_ids
            pd = fire_jockey_duty if is_jockey else fire_pump_duty
            if pd is not None and pd.selected_motor.watts > 0:
                duties[n.id] = NodeEquipmentDuty(
                    motor=pd.selected_motor,
                    input=MepEquipmentLoad.nameplate_input(
                        pd.motor_input_power, pd.selected_motor, default_motor_efficiency
                    ),
                    pump=pd,
                )
                continue
        duty_id = bind.supply_standby_pump_node_ids.get(n.id, n.id)
        pd = (
            supply_pump_duty
            if (duty_id == bind.supply_pump_node_id and supply_pump_duty is not None)
            else mover_duties.get(duty_id)
        )
        fd = supply_fans_by_root.get(n.id) or exhaust_fans_by_root.get(n.id)
        if n.id == bind.supply_fan_node_id and primary_duct_fan is not None:
            fd = primary_duct_fan
        if n.id == bind.exhaust_fan_node_id and primary_exhaust_fan is not None:
            fd = primary_exhaust_fan
        motor = pd.selected_motor if pd is not None else (fd.selected_motor if fd is not None else None)
        op = pd.motor_input_power if pd is not None else (fd.motor_input_power if fd is not None else None)
        if motor is not None and op is not None and motor.watts > 0:
            duties[n.id] = NodeEquipmentDuty(
                motor=motor,
                input=MepEquipmentLoad.nameplate_input(op, motor, default_motor_efficiency),
                pump=pd if fd is None else None,
            )

    # Room-air units
    room_air_units: dict[str, FanDuty] = {}
    for ra_item in (hvac_dict.get("room_air") if isinstance(hvac_dict, Mapping) else None) or []:
        if not isinstance(ra_item, Mapping):
            continue
        rid = ra_item.get("room_id")
        sizing = ra_item.get("sizing")
        if not rid or not isinstance(sizing, Mapping) or sizing.get("extract_only"):
            continue
        eq_duty = _fan_duty_from_any(sizing.get("equipment_duty"))
        if eq_duty is None:
            continue
        owned = [
            n
            for n in net.nodes
            if n.component in (NodeComponent.ahu, NodeComponent.fcu)
            and room_unit_owner_id(n, rooms) == rid
        ]
        if owned and not any(n.id in duties for n in owned):
            room_air_units[owned[0].id] = eq_duty

    cooling_method = getattr(settings, "cooling_load_method", CoolingLoadMethod.simple)
    fed = compute_node_fed_loads(
        net,
        rooms,
        mpp_for,
        duties=duties,
        room_air_units=room_air_units,
        cooling_load_method=cooling_method,
    )
    placed_loads = placed_equipment_loads(net, bind, fed, transfers=transfer_ids)

    # Solved-duty loads (when mep_duty_feed_enabled or drawn-return HW recirc)
    duty_loads: list[MepEquipmentLoad] = []
    duty_feed_on = bool(getattr(settings, "mep_duty_feed_enabled", False))
    hw_recirc_sec = (hvac_dict.get("hot_water_recirc") if isinstance(hvac_dict, Mapping) else None) or {}
    hw_systems = hw_recirc_sec.get("systems") or []
    drawn_recirc_loads: list[MepEquipmentLoad] = []
    for idx, hw_sys in enumerate(hw_systems):
        if not isinstance(hw_sys, Mapping):
            continue
        design = hw_sys.get("design") or {}
        hw_pump = _pump_duty_from_any(design.get("pump"))
        if hw_pump is None or hw_pump.selected_motor.watts <= 0:
            continue
        # Only when no pump node is drawn on the hw system (checked if node_ids absent -> skip if hw_pumps non-empty)
        if bind.hw_recirc_pump_node_ids:
            continue
        ld = MepEquipmentLoad.from_pump_duty(
            hw_pump,
            id="hw-recirc-pump" if idx == 0 else f"hw-recirc-pump-{idx + 1}",
            name=k_hw_recirc_pump_load_name if idx == 0 else f"{k_hw_recirc_pump_load_name} {idx + 1}",
            source=MepLoadSource.hotWaterRecircPump,
        )
        if hw_sys.get("drawn_return"):
            drawn_recirc_loads.append(ld)
        if duty_feed_on:
            duty_loads.append(ld)

    if duty_feed_on:
        if bind.supply_pump_node_id is None and supply_pump_duty is not None and supply_pump_duty.selected_motor.watts > 0:
            duty_loads.insert(
                0,
                MepEquipmentLoad.from_pump_duty(
                    supply_pump_duty,
                    id="supply-pump",
                    name=k_supply_pump_load_name,
                    source=MepLoadSource.supplyPump,
                ),
            )
        if bind.supply_fan_node_id is None and primary_duct_fan is not None and primary_duct_fan.selected_motor.watts > 0:
            duty_loads.append(
                MepEquipmentLoad.from_fan_duty(
                    primary_duct_fan,
                    id="supply-fan",
                    name=k_supply_fan_load_name,
                    source=MepLoadSource.supplyFan,
                )
            )
        if bind.exhaust_fan_node_id is None and primary_exhaust_fan is not None and primary_exhaust_fan.selected_motor.watts > 0:
            duty_loads.append(
                MepEquipmentLoad.from_fan_duty(
                    primary_exhaust_fan,
                    id="exhaust-fan",
                    name=k_exhaust_fan_load_name,
                    source=MepLoadSource.exhaustFan,
                )
            )
        if (not bind.fire_pump_node_ids) and fire_pump_duty is not None and fire_pump_duty.selected_motor.watts > 0:
            duty_loads.append(
                MepEquipmentLoad(
                    id="fire-pump",
                    name=k_fire_pump_load_name,
                    source=MepLoadSource.firePump,
                    mechanical_power=fire_pump_duty.selected_motor,
                    electrical_input_power=MepEquipmentLoad.nameplate_input(
                        fire_pump_duty.motor_input_power,
                        fire_pump_duty.selected_motor,
                        default_motor_efficiency,
                    ),
                )
            )
        all_loads = [*duty_loads, *placed_loads]
    else:
        all_loads = [*drawn_recirc_loads, *placed_loads]

    derived_circuits = build_equipment_circuits(all_loads, panel_voltage=mep_panel_voltage)
    return sync_mep_equipment(project, derived_circuits)


export_camel_aliases(globals())
