"""Full Project MEP Orchestrator (`solve_project`).

Ports the complete Riverpod calculation graph from iSystem (`sizing_store.dart`,
`tank_fill_store.dart`, `solve_store.dart`, `fire_store.dart`,
`air_warnings_store.dart`, `room_air_store.dart`, `annotation_store.dart`,
`electrical_feed.dart`, `electrical_store.dart`) into a deterministic, pure
Python pipeline:

    ProjectDocument -> solve_project(doc) -> MepSolveResult

Exposes BOTH typed fields (consumed by `design_issues.py`) and `.to_dict()`
matching the golden `<building>.oracle.json` schema consumed by `calc_report.py`,
`riser_layout.py`, `sld_layout.py`, `mep_api.py`, and `mep_estimating_bridge.py`.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cmp_to_key
import math
from typing import Any

from ..document.schema import (
    CoolingLoadMethod,
    DocumentControl,
    ProjectDocument,
    RoomArea,
    room_served_by_drawn_air,
    room_terminal_owner_of,
    room_unit_owner_id,
)
from ..geometry.building import BuildingLevels, MountingHeights
from ..geometry.calibration import ScaleCalibration
from ..hydraulics import head_from_pressure, head_loss_hazen_williams, pressure_from_head
from ..network.duct_static import solve_duct_static
from ..network.hot_water_pressure import (
    hot_water_heaters,
    merge_hot_water_downfeed,
    merge_hot_water_field,
    solve_hot_water_from_heaters,
)
from ..network.network import (
    EdgeKind,
    FlowRegime,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    displayed_node_elevation,
    draw_order_compare,
    downfeed_source_rank,
    edge_length,
    hot_water_node_ids_of,
    is_non_demand_terminal,
    is_supply_inlet_component,
    natural_id_compare,
    node_elevation,
)
from ..network.pressure_solve import (
    DownfeedSolution,
    PressureSolution,
    UpfeedOverPressure,
    assumed_pump_source_elevation,
    downfeed_over_pressure,
    downfeed_tank_regions,
    pressure_delivery_nodes,
    prv_held_nodes,
    prv_inlet_owed_pressure,
    solve_downfeed,
    solve_pressurized,
    upfeed_over_pressure,
)
from ..network.run_chain import chain_head_by_edge, neighbours_through_bends
from ..network.zoning import (
    DownfeedZoneStatic,
    PressureZone,
    compute_downfeed_zones,
    default_prv_setpoint,
    downfeed_zone_statics,
)
from ..sizing._ns_check_valves import CheckValveAmbiguity
from ..sizing._ns_roots import service_component_roots, supply_plant_rank
from ..sizing._ns_sanitary_vent import flush_system_for_root
from ..sizing._types import (
    DartStrEnum,
    DuctShape,
    DuctSizingMethod,
    EdgeSizing,
    SizingContext,
    dual_kwargs,
    export_camel_aliases,
    fire_minimum_diameter,
)
from ..sizing.air_velocity import (
    AirTerminalKind,
    VelocityBandVerdict,
    VelocityCheck,
    check_extract_duct_velocity,
    check_supply_duct_velocity,
    check_terminal_face_velocity,
    check_velocity_band,
    face_velocity_for,
)
from ..sizing.grille_sizing import standard_grille_faces_mm
from ..sizing.bom import (
    BomLine,
    ComponentLine,
    FittingLine,
    build_bom,
    build_component_takeoff,
    build_equipment_takeoff,
    build_fittings,
)
from ..sizing.consumables import (
    ConsumablesEstimate,
    PipeJoinMethod,
    estimate_consumables,
    fitting_sockets,
    join_method_for,
)
from ..sizing.cooling_load import (
    AcSelection,
    CoolingLoad,
    ac_input_power_w,
    select_ac,
)
from ..sizing.drainage_advisory import (
    DrainageAdvisory,
    drainage_advisories,
    laid_gravity_slope,
    laid_steeper_advisory,
    trap_arm_runs,
)
from ..sizing.drainage_sizing import drainage_fixture_unit, k_self_cleansing_velocity_mps
from ..sizing.ejector import drawn_ejector_pump_ids, ejector_pump_duty
from ..sizing.fan import FanDuty, size_fan
from ..sizing.fire_index_friction import (
    FirePumpStage,
    FireSystem,
    FireTerminalKind,
    fire_index_path_friction_m,
    fire_parallel_pump_sets,
    fire_rating_systems,
    fire_series_pump_stages,
    fire_transfer_destination_tank,
    fire_transfer_fed_flow,
)
from ..sizing.fire_pump_rating import (
    FireOverPressureCheck,
    FirePressureClass,
    FirePumpRatingResult,
    FireStageLift,
    check_fire_pump_rating,
    fire_over_pressure_check,
    fire_pressure_class_for,
    fire_pressure_class_label,
    fire_pump_duty,
    fire_staged_over_pressure_check,
    k_jockey_flow_fraction,
)
from ..sizing.fire_sprinkler import (
    FireHazardClass,
    SprinklerDesign,
    design_sprinkler_system,
)
from ..sizing.fire_sprinkler_hydraulic import (
    SprinklerRemoteAreaResult,
    k_default_pendent_k_factor,
    remote_area_hydraulics,
    sprinkler_pump_rated_point,
)
from ..sizing.fire_standpipe import (
    FireStandpipeDesign,
    StandpipeClass,
    design_standpipe,
    drawn_standpipe_riser_count,
    k_hose_outlet_height_m,
    k_yard_hydrant_flow_lps,
    k_yard_hydrant_residual_kpa,
    residual_pressure_kpa,
    standpipe_flow,
    standpipe_static_lift,
)
from ..sizing.fire_water_reserve import (
    FireTankVerdict,
    FireWaterReserve,
    fire_water_reserve,
    judge_fire_tank,
)
from ..sizing.fire_zones import (
    FireBreakTankRequirement,
    FireZone,
    fire_fill_destination_tank,
    fire_relay_fill_head_m,
    fire_zone_break_tank_ids,
    fire_zoned,
    fire_zones,
)
from ..sizing.hot_water import (
    HotWaterRecircDesign,
    heat_loss_from_length,
    k_default_recirc_return_diameter,
    k_recirc_min_developed_length_m,
    size_hot_water_recirculation,
)
from ..sizing.network_sizing import auto_size_network
from ..sizing.pipe_optimizer import (
    build_pipe_chains,
    compute_duct_accessories,
)
from ..sizing.pump import PumpDuty, size_pump
from ..sizing.room_air import (
    AirEquipmentKind,
    RoomAirResult,
    default_internal_static,
)
from ..sizing.sprinkler_feed_main import enlarge_combined_sprinkler_feed_mains
from ..sizing.standpipe_outlet_pressure import (
    StandpipeOutletPressure,
    fire_pump_downstream_edge_ids,
    k_hose_station_max_residual_kpa,
    k_standpipe_outlet_max_static_kpa,
    k_standpipe_prv_set_residual_kpa,
    standpipe_outlet_pressures,
)
from ..sizing.storm_sizing import rainwater_design_flow
from ..sizing.supply_design import SupplyDesignCriteria
from ..sizing.tank_fill import (
    AutoTankCapacity,
    MainsPressureCheck,
    ReserveTank,
    WaterReserve,
    auto_tank_capacities,
    cold_water_hazen_williams_c,
    daily_demand_litres,
    k_tank_inlet_residual_head_m,
    mains_feed_heads,
    mains_pressure_check,
    meter_feeds_to_ground_tanks,
    tank_fill_flow,
    tank_refill_hours_of,
)
from ..sizing.water_heater import WaterHeaterDesign, size_water_heater
from ..sizing.water_supply_sizing import size_for_flow as size_supply_pipe_for_flow
from ..standards.products import CustomFixture, hazen_williams_c_for
from ..standards.profile import StandardsProfile
from ..standards.sni import (
    FlushSystem,
    PipeMaterial,
    SniProfile,
    daily_demand_per_person_default,
    is_flush_valve_fixture,
)
from ..standards.us_ipc_nec import get_standards_bundle
from ..units import Area, Diameter, FlowRate, Head, Length, Power, Pressure, Velocity
from ._feed import (
    MepDutyBinding,
    duplex_ejector_standbys,
    parallel_fire_pump_roles,
    parallel_standby_pumps,
)
from .design_issues import (
    ComplianceItem,
    ComplianceSummary,
    DesignIssue,
    build_compliance_summary_from,
    collect_design_issues,
)

# ── Constants matching Dart app_state / sizing_store / fire_store ───────────

k_supply_service = ServiceType.coldWater
k_default_roof_area_per_outlet: float = 100.0
k_min_fire_stage_head_m: float = 5.0
k_min_fire_stage_lift_m: float = 1.0

k_default_leaf_demand: dict[ServiceType, FlowRate] = {
    ServiceType.duct: FlowRate(0.05),
    ServiceType.returnAir: FlowRate(0.05),
    ServiceType.exhaust: FlowRate(0.03),
    ServiceType.coldWater: FlowRate(0.0002),
    ServiceType.hotWater: FlowRate(0.0002),
    ServiceType.drainage: FlowRate(0.0008),
    ServiceType.vent: FlowRate(0.0004),
    ServiceType.rainwater: FlowRate(0.001),
    ServiceType.fireHydrant: FlowRate(0.005),
}

k_default_leaf_fixture_units: dict[ServiceType, float] = {
    ServiceType.coldWater: 2.0,
    ServiceType.hotWater: 2.0,
}


class FeedStrategy(DartStrEnum):
    upfeed = "upfeed"
    downfeed = "downfeed"


# ── Helper Dataclasses ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class SniShortfall:
    node_id: str
    floor: Pressure
    residual: Pressure


@dataclass(frozen=True)
class SupplyMover:
    node_id: str
    in_edge_id: str | None
    flow: FlowRate
    served: set[str]
    transfer: bool


@dataclass(frozen=True)
class FireStageRating:
    pump_ids: list[str]
    duty_pump_id: str
    head: Head
    rating: FirePumpRatingResult
    duty: PumpDuty
    upstream: int | None
    suction_lift_m: float
    clamped_from_m: float | None = None


@dataclass
class FireSystemBasis:
    system: FireSystem
    pump_ids: list[str]
    sprinkler_only: bool
    standpipe_risers: int
    index_friction_m: float | None
    flow: FlowRate
    head: Head
    rating: FirePumpRatingResult
    standpipe: FireStandpipeDesign | None
    duty: PumpDuty | None
    jockey: PumpDuty | None
    staged_jockey_rating: FirePumpRatingResult | None = None
    sprinkler_governs_combined: bool = False
    standpipe_class: StandpipeClass = StandpipeClass.classI
    static_lift_m: float = 0.0
    stage_heads: dict[str, Head] = field(default_factory=dict)
    stage_duties: dict[str, PumpDuty] = field(default_factory=dict)
    gravity_fed: bool = False
    gravity_source_id: str | None = None
    gravity_available_head_m: float | None = None
    gravity_required_head_m: float | None = None
    duty_pump_id: str | None = None
    stages: list[FireStageRating] = field(default_factory=list)
    transfer: bool = False
    transfer_tank_id: str | None = None
    dry: bool = False
    dry_inlet_id: str | None = None
    dry_required_inlet_head_m: float | None = None
    sprinkler_point_head_m: float | None = None
    fill_tank_id: str | None = None
    fill_flow: FlowRate | None = None
    fill_head_m: float | None = None
    own_flow: FlowRate | None = None
    own_head: Head | None = None

    def duty_for(self, pump_id: str) -> PumpDuty | None:
        return self.stage_duties.get(pump_id, self.duty)

    @property
    def jockey_rating(self) -> FirePumpRatingResult:
        return self.staged_jockey_rating or self.rating

    @property
    def fill_governs_flow(self) -> bool:
        return (
            self.fill_flow is not None
            and self.own_flow is not None
            and self.fill_flow.cubic_meters_per_second
            > self.own_flow.cubic_meters_per_second + 1e-12
        )

    @property
    def fill_governs_head(self) -> bool:
        return (
            self.fill_head_m is not None
            and self.own_head is not None
            and self.fill_head_m > self.own_head.meters + 1e-9
        )

    @property
    def stands_down(self) -> bool:
        return self.gravity_fed or self.transfer or self.dry

    @property
    def gravity_head_short(self) -> bool:
        return (
            self.gravity_fed
            and self.gravity_available_head_m is not None
            and self.gravity_required_head_m is not None
            and self.gravity_available_head_m < self.gravity_required_head_m - 1e-9
        )


@dataclass(frozen=True)
class FirePressureClassLine:
    basis: FireSystemBasis
    pump_id: str | None
    churn_kpa: float
    rated_kpa: float
    friction_share: float | None
    pressure_class: FirePressureClass
    standpipe: bool


@dataclass(frozen=True)
class FireOverPressureItem:
    basis: FireSystemBasis
    check: FireOverPressureCheck
    pump_id: str | None
    standpipe: bool


@dataclass(frozen=True)
class StandpipeOutletOverPressure:
    basis: FireSystemBasis
    pump_id: str | None
    residual: bool
    low_floor: int
    high_floor: int
    max_kpa: float
    min_kpa: float
    lowest_outlet_id: str

    @property
    def limit_kpa(self) -> float:
        return (
            k_hose_station_max_residual_kpa
            if self.residual
            else k_standpipe_outlet_max_static_kpa
        )


@dataclass(frozen=True)
class FireBreakTankCheck:
    tank_id: str
    sheet_id: str
    zone_number: int
    requirement: FireBreakTankRequirement
    capacity_litres: float | None
    verdict: FireTankVerdict
    fill_flow: FlowRate | None
    fill_edge_id: str | None

    @property
    def required_litres(self) -> float:
        return self.requirement.volume_litres


@dataclass(frozen=True)
class FireTankReserve:
    tank_id: str
    sheet_id: str
    basis: FireSystemBasis
    reserve: FireWaterReserve
    capacity_litres: float | None
    verdict: FireTankVerdict

    @property
    def required_litres(self) -> float:
        return self.reserve.volume_litres


@dataclass(frozen=True)
class FireZoneLine:
    zone: FireZone
    basis: FireSystemBasis
    low_floor: int
    high_floor: int
    low_terminal_z: float
    high_terminal_z: float
    pressure: FirePressureClassLine | None
    break_tank: FireBreakTankCheck | None


@dataclass(frozen=True)
class SprinklerPumpCheck:
    demand_lps: float
    pump_lps: float
    required_head_m: float
    pump_head_m: float
    flow_short: bool
    head_short: bool


@dataclass(frozen=True)
class TankFill:
    tank_id: str
    sheet_id: str
    roof: bool
    capacity_litres: float | None
    refill_hours: float
    default_refill: bool
    fill_flow: FlowRate | None
    fill_drawn: bool


@dataclass(frozen=True)
class DownfeedZoneGroup:
    tank_id: str | None
    tank_elevation: Length | None
    tank_elevation_by_floor: dict[int, Length] | None
    zones: list[PressureZone]


@dataclass(frozen=True)
class AirSystem:
    trunk: FlowRate
    stat: Pressure
    fan_node_id: str
    intake: Pressure
    inline_fan_ids: list[str]
    inline_fan_flow: dict[str, FlowRate]
    inline_fan_branch_stat: dict[str, Pressure]
    stat_past_branch_fans: Pressure


@dataclass(frozen=True)
class RoomAirHeadline:
    duty: FanDuty
    unit_id: str | None = None
    estimate: str | None = None  # "estimateRoomOnly" | "estimateNoDucts" | None

    @property
    def drawn(self) -> bool:
        return self.estimate is None


@dataclass(frozen=True)
class HotWaterRecircLoop:
    root_id: str
    circulated_length_m: float
    return_length_m: float
    index_path: list[tuple[Length, Diameter]]
    index_flow_shares: list[float] | None
    drawn_loop_length_m: float | None
    node_ids: set[str]
    loop_edge_shares: dict[str, float]
    loop_edge_from: dict[str, str]


@dataclass(frozen=True)
class HotWaterRecircSystem:
    root_id: str
    design: HotWaterRecircDesign
    drawn_return: bool
    assumed_return_length_m: float
    node_ids: set[str]
    loop_edge_shares: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class AcUnitShare:
    room: RoomArea
    btu_per_hr: float
    unit: AcSelection
    input_w: float


@dataclass(frozen=True)
class NodeFedLoad:
    watts: float
    input: float | None
    source: str


# ── Pure Helpers (1:1 with Dart) ────────────────────────────────────────────


def _target_residual() -> Pressure:
    return SupplyDesignCriteria.recommended().target_fixture_residual_pressure


def _prv_setpoint(profile: StandardsProfile | None = None) -> Pressure:
    prof = profile if profile is not None else SniProfile()
    return default_prv_setpoint(
        target_residual=_target_residual(),
        max_fixture_static=prof.max_fixture_static_pressure.value,
    )


def _supply_edges(net: Network) -> list[NetEdge]:
    return [e for e in net.edges if e.service == k_supply_service]


def _supply_flows(
    edges: Sequence[NetEdge], sizing: Mapping[str, EdgeSizing]
) -> dict[str, FlowRate]:
    return {e.id: sizing[e.id].flow for e in edges if e.id in sizing}


def _is_storage_tank(n: NetNode | None) -> bool:
    return n is not None and n.component in (
        NodeComponent.roofTank,
        NodeComponent.groundTank,
    )


def _is_drawn_air_machine(n: NetNode | None) -> bool:
    return (
        n is not None
        and n.role == NodeRole.plant
        and (
            n.component in (NodeComponent.supplyFan, NodeComponent.exhaustFan, NodeComponent.ahu)
            or n.component
            in (
                NodeComponent.fcu,
                NodeComponent.acCassette,
                NodeComponent.acSplitWall,
                NodeComponent.acDucted,
            )
        )
    )


def _is_terminal_air_unit(c: NodeComponent | None) -> bool:
    return c in (
        NodeComponent.fcu,
        NodeComponent.acCassette,
        NodeComponent.acSplitWall,
        NodeComponent.acDucted,
    )


def _pick_source(
    net: Network,
    edges: Sequence[NetEdge],
    building: BuildingLevels,
    *,
    prefer_highest: bool,
    mounting: MountingHeights = MountingHeights(),
) -> str | None:
    ids: set[str] = set()
    for e in edges:
        ids.add(e.from_id)
        ids.add(e.to_id)
    if not ids:
        return None

    degree: dict[str, int] = {}
    for e in edges:
        degree[e.from_id] = degree.get(e.from_id, 0) + 1
        degree[e.to_id] = degree.get(e.to_id, 0) + 1

    candidates = [n for nid in ids if (n := net.node_by_id(nid)) is not None]
    plants = [n for n in candidates if n.role == NodeRole.plant]

    def elev(n: NetNode) -> float:
        return node_elevation(n, building, mounting).meters

    if not prefer_highest:
        roots = service_component_roots(
            net,
            k_supply_service,
            demand_node_ids={n.id for n in net.nodes if n.role == NodeRole.fixture},
        )
        edge_count: dict[str, int] = {}
        for e in edges:
            r = roots.get(e.from_id)
            if r is not None:
                edge_count[r] = edge_count.get(r, 0) + 1
        sizer_root: str | None = None
        for k, v in edge_count.items():
            if (
                sizer_root is None
                or v > edge_count[sizer_root]
                or (v == edge_count[sizer_root] and k < sizer_root)
            ):
                sizer_root = k
        if sizer_root is not None:
            rn = net.node_by_id(sizer_root)
            if rn is not None and rn.role == NodeRole.plant:
                return sizer_root
        if plants:
            plants.sort(
                key=lambda n: (
                    supply_plant_rank(n.component, degree.get(n.id, 0)),
                    elev(n),
                    n.id,
                )
            )
            return plants[0].id
        return sizer_root

    if plants:
        hot = hot_water_node_ids_of(net)
        plants.sort(
            key=lambda n: (
                downfeed_source_rank(n, hot),
                -elev(n),
                n.id,
            )
        )
        return plants[0].id

    best: NetNode | None = None
    for n in candidates:
        if best is None:
            best = n
            continue
        ne = elev(n)
        be = elev(best)
        if (
            ne > be
            or (ne == be and degree.get(n.id, 0) < degree.get(best.id, 0))
            or (
                ne == be
                and degree.get(n.id, 0) == degree.get(best.id, 0)
                and n.id < best.id
            )
        ):
            best = n
    return best.id if best is not None else None


def worst_sni_shortfall(
    *,
    floors: Mapping[str, Pressure],
    residual: Mapping[str, Pressure],
) -> SniShortfall | None:
    worst: SniShortfall | None = None
    worst_pa = 0.0
    for nid in sorted(floors.keys()):
        r = residual.get(nid)
        if r is None:
            continue
        short = floors[nid].pascals - r.pascals
        if short <= 1e-3:
            continue
        if worst is None or short > worst_pa + 1e-9:
            worst = SniShortfall(node_id=nid, floor=floors[nid], residual=r)
            worst_pa = short
    return worst


def sni_minimum_residual_at(
    *,
    net: Network,
    source_id: str | None,
    critical_node_id: str,
    flush_valve_node_ids: set[str] | frozenset[str],
    profile: StandardsProfile = SniProfile(),
) -> Pressure:
    on_path: set[str] = {critical_node_id}
    if source_id is not None and source_id != critical_node_id:
        adj: dict[str, list[str]] = {}
        for e in _supply_edges(net):
            adj.setdefault(e.from_id, []).append(e.to_id)
            adj.setdefault(e.to_id, []).append(e.from_id)
        for lst in adj.values():
            lst.sort()
        parent: dict[str, str | None] = {source_id: None}
        queue: list[str] = [source_id]
        i = 0
        while i < len(queue):
            here = queue[i]
            i += 1
            if here == critical_node_id:
                break
            for nxt in adj.get(here, ()):
                if nxt in parent:
                    continue
                parent[nxt] = here
                queue.append(nxt)
        if critical_node_id in parent:
            cur: str | None = critical_node_id
            while cur is not None:
                on_path.add(cur)
                cur = parent[cur]
    if any(nid in flush_valve_node_ids for nid in on_path):
        return profile.min_residual_pressure_flush_valve.value
    return profile.min_residual_pressure_faucet.value


def sni_minimum_residual_by_node(
    *,
    net: Network,
    source_id: str | None,
    node_ids: Iterable[str],
    flush_valve_node_ids: set[str] | frozenset[str],
    profile: StandardsProfile = SniProfile(),
) -> dict[str, Pressure]:
    valve = profile.min_residual_pressure_flush_valve.value
    faucet = profile.min_residual_pressure_faucet.value
    flagged: dict[str, bool] = {}
    if source_id is not None:
        adj: dict[str, list[str]] = {}
        for e in _supply_edges(net):
            adj.setdefault(e.from_id, []).append(e.to_id)
            adj.setdefault(e.to_id, []).append(e.from_id)
        for lst in adj.values():
            lst.sort()
        flagged[source_id] = source_id in flush_valve_node_ids
        queue: list[str] = [source_id]
        i = 0
        while i < len(queue):
            here = queue[i]
            i += 1
            for nxt in adj.get(here, ()):
                if nxt in flagged:
                    continue
                flagged[nxt] = flagged[here] or (nxt in flush_valve_node_ids)
                queue.append(nxt)
    return {
        nid: (valve if flagged.get(nid, nid in flush_valve_node_ids) else faucet)
        for nid in node_ids
    }


def source_delivered_flow(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    service: ServiceType,
    root_id: str,
    *,
    edge_fixture_units: Mapping[str, float] = {},
    flush_system: FlushSystem | None = None,
    exclude_edge_ids: set[str] | frozenset[str] = frozenset(),
    profile: StandardsProfile | None = None,
) -> FlowRate:
    def delivers(e: NetEdge) -> bool:
        frm = sizing[e.id].flow_from_id if e.id in sizing else None
        if frm is None:
            return True
        return frm != root_id if service.is_extract_air else frm == root_id

    incident = [
        e
        for e in net.edges
        if e.service == service
        and e.id not in exclude_edge_ids
        and (e.from_id == root_id or e.to_id == root_id)
        and (sizing[e.id].flow.cubic_meters_per_second if e.id in sizing else 0.0) > 0.0
        and delivers(e)
    ]
    if not incident:
        return FlowRate(0.0)
    if len(incident) == 1:
        return sizing[incident[0].id].flow
    summed = 0.0
    largest = 0.0
    for e in incident:
        q = sizing[e.id].flow.cubic_meters_per_second
        summed += q
        if q > largest:
            largest = q
    if flush_system is not None:
        units = [edge_fixture_units.get(e.id) for e in incident]
        if all(u is not None and u > 0.0 for u in units):
            total = sum(float(u) for u in units if u is not None)
            prof = profile if profile is not None else SniProfile()
            q = (
                prof
                .probable_flow_for_fixture_units(total, system=flush_system)
                .cubic_meters_per_second
            )
            return FlowRate(max(q, largest))
    return FlowRate(summed)


def booster_served_nodes(
    net: Network,
    node_id: str,
    in_edge_id: str,
    *,
    sizing: Mapping[str, EdgeSizing] | None = None,
    exclude_edge_ids: set[str] | frozenset[str] = frozenset(),
) -> set[str]:
    adj: dict[str, list[tuple[str, str]]] = {}
    for e in net.edges:
        if e.service != k_supply_service or e.id in exclude_edge_ids:
            continue
        adj.setdefault(e.from_id, []).append((e.id, e.to_id))
        adj.setdefault(e.to_id, []).append((e.id, e.from_id))
    served: set[str] = {node_id}
    stack: list[str] = [node_id]
    while stack:
        n = stack.pop()
        for eid, other in adj.get(n, ()):
            if eid == in_edge_id:
                continue
            if sizing is not None:
                sz = sizing.get(eid)
                frm = sz.flow_from_id if sz is not None else None
                if frm is None or frm != n:
                    continue
            if other not in served:
                served.add(other)
                stack.append(other)
    served.discard(node_id)
    return served


@dual_kwargs
def supply_movers(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    *,
    exclude_edge_ids: set[str] | frozenset[str] = frozenset(),
    root_flow_of: Callable[[str], FlowRate],
) -> list[SupplyMover]:
    roots = service_component_roots(
        net,
        k_supply_service,
        demand_node_ids={n.id for n in net.nodes if n.role == NodeRole.fixture},
    )
    heaters = hot_water_heaters(net)
    ids = sorted(
        n.id
        for n in net.nodes
        if n.component in (NodeComponent.pump, NodeComponent.boosterSet)
    )
    out: list[SupplyMover] = []
    for nid in ids:
        incident = [e for e in net.edges if e.from_id == nid or e.to_id == nid]
        if any(
            e.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler)
            for e in incident
        ):
            continue
        supply = [e for e in incident if e.service == k_supply_service]
        if not supply or nid not in roots:
            continue
        in_edge: str | None = None
        if roots[nid] == nid:
            flow = root_flow_of(nid)
        else:
            best = 0.0
            for e in supply:
                if e.id in exclude_edge_ids:
                    continue
                sz = sizing.get(e.id)
                if sz is None or sz.flow_from_id is None or sz.flow_from_id == nid:
                    continue
                q = sz.flow.cubic_meters_per_second
                if q > best:
                    best = q
                    in_edge = e.id
            if in_edge is None:
                continue
            flow = FlowRate(best)
        if flow.cubic_meters_per_second <= 0.0:
            continue
        served = booster_served_nodes(
            net,
            nid,
            in_edge or "",
            sizing=sizing,
            exclude_edge_ids=exclude_edge_ids,
        )
        transfer = any(_is_storage_tank(net.node_by_id(n)) for n in served)
        for hk, hnodes in heaters.items():
            if hk in served:
                served |= hnodes - {hk}
        out.append(
            SupplyMover(
                node_id=nid,
                in_edge_id=in_edge,
                flow=flow,
                served=served,
                transfer=transfer,
            )
        )
    return out


def _supply_delivery_nodes(
    net: Network,
    candidates: Iterable[str],
    sizing: Mapping[str, EdgeSizing],
) -> set[str]:
    incident: dict[str, list[NetEdge]] = {}
    hot_incident: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if e.service == ServiceType.hotWater:
            hot_incident.setdefault(e.from_id, []).append(e)
            hot_incident.setdefault(e.to_id, []).append(e)
        if e.service != k_supply_service:
            continue
        incident.setdefault(e.from_id, []).append(e)
        incident.setdefault(e.to_id, []).append(e)
    for k, v in hot_incident.items():
        incident.setdefault(k, v)
    cand_list = list(candidates)
    if not cand_list:
        return set()
    return pressure_delivery_nodes(
        net=net,
        candidates=cand_list,
        degree_of=lambda nid: len(incident.get(nid, ())),
        incident_edges=lambda nid: incident.get(nid, ()),
        sizing=sizing,
        fallback_to_all=False,
    )


def _series_mover_heads(
    *,
    net: Network,
    movers: Sequence[SupplyMover],
    residual: Mapping[str, Pressure],
    target: Pressure,
    sizing: Mapping[str, EdgeSizing],
    prv_held_by: Mapping[str, str],
    prv_inlets: Mapping[str, Any],
) -> dict[str, Head]:
    boosters = [m for m in movers if not m.transfer]

    def depth(m: SupplyMover) -> int:
        return sum(
            1 for u in boosters if u.node_id != m.node_id and m.node_id in u.served
        )

    boosters.sort(key=lambda m: (depth(m), m.node_id))
    heads: dict[str, float] = {}
    for m in boosters:
        def upstream(node: str) -> float:
            h = 0.0
            for u in boosters:
                if u.node_id == m.node_id:
                    continue
                hu = heads.get(u.node_id)
                if hu is not None and node in u.served:
                    h += hu
            return h

        downstream = [
            d for d in boosters if d.node_id != m.node_id and d.node_id in m.served
        ]

        def owned_by_downstream(n: str) -> bool:
            return any(d.node_id == n or n in d.served for d in downstream)

        own = _supply_delivery_nodes(
            net,
            [
                n
                for n in m.served
                if not owned_by_downstream(n) and n not in prv_held_by
            ],
            sizing,
        )
        worst = float("-inf")
        for n in own:
            r = residual.get(n)
            if r is None:
                continue
            val = target.pascals - (r.pascals + upstream(n))
            if val > worst:
                worst = val
        for p_key, p_val in prv_inlets.items():
            if p_key not in m.served or owned_by_downstream(p_key):
                continue
            inlet = p_val.inlet
            if inlet in prv_held_by:
                continue
            r = residual.get(inlet)
            if r is None:
                continue
            val = p_val.owed.pascals - (r.pascals + upstream(inlet))
            if val > worst:
                worst = val
        for d in downstream:
            if any(
                o.node_id != d.node_id and d.node_id in o.served for o in downstream
            ):
                continue
            r = residual.get(d.node_id)
            if r is None:
                continue
            val = 0.0 - (r.pascals + upstream(d.node_id))
            if val > worst:
                worst = val
        if worst > 0.0:
            heads[m.node_id] = worst
    return {k: head_from_pressure(Pressure(v)) for k, v in heads.items()}


def _transfer_pump_head(
    *,
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    mover: SupplyMover,
    flow: FlowRate,
    length_of: Callable[[NetEdge], float],
    elevation_of: Callable[[NetNode], float],
    field_out: dict[str, tuple[float, float]] | None = None,
    developed_head_m: float | None = None,
    profile: StandardsProfile | None = None,
) -> Head | None:
    prof = profile if profile is not None else SniProfile()
    hw_c = prof.hazen_williams_c(PipeMaterial.pvc)

    def other(e: NetEdge, nid: str) -> str:
        return e.to_id if e.from_id == nid else e.from_id

    def supply_at(nid: str) -> list[NetEdge]:
        return [
            e
            for e in net.edges
            if e.service == k_supply_service and (e.from_id == nid or e.to_id == nid)
        ]

    def friction(e: NetEdge) -> float:
        sz = sizing.get(e.id)
        if sz is None:
            return 0.0
        q = sz.flow if sz.flow.cubic_meters_per_second > 0 else flow
        c_val = hazen_williams_c_for(e.pipe_product) if e.pipe_product is not None else hw_c
        return head_loss_hazen_williams(
            flow=q,
            length=Length(length_of(e)),
            diameter=sz.diameter,
            hazen_williams_c=c_val,
        ).meters

    upstream_friction = 0.0
    node_id = mover.node_id
    seen: set[str] = {node_id}
    cum_up: dict[str, float] = {node_id: 0.0}
    while not _is_storage_tank(net.node_by_id(node_id)) or node_id == mover.node_id:
        in_e: NetEdge | None = None
        for e in supply_at(node_id):
            sz = sizing.get(e.id)
            f = sz.flow_from_id if sz is not None else None
            if f is not None and f != node_id:
                in_e = e
                break
        if in_e is None:
            break
        up = other(in_e, node_id)
        if up in seen:
            break
        seen.add(up)
        upstream_friction += friction(in_e)
        node_id = up
        cum_up[node_id] = upstream_friction

    source = net.node_by_id(node_id)
    if source is None:
        return None
    pump_node = net.node_by_id(mover.node_id)
    base = elevation_of(source)
    if not _is_storage_tank(source) and pump_node is not None:
        base = min(base, elevation_of(pump_node))

    worst: float | None = None
    visited: set[str] = {mover.node_id}
    stack: list[tuple[str, float]] = [(mover.node_id, 0.0)]
    down_fr: dict[str, float] = {}
    while stack:
        at, fr = stack.pop()
        if at != mover.node_id:
            down_fr[at] = fr
        outs = sorted(
            [
                e
                for e in supply_at(at)
                if sizing.get(e.id) is not None and sizing[e.id].flow_from_id == at
            ],
            key=lambda e: e.id,
        )
        for e in outs:
            far = other(e, at)
            if far in visited:
                continue
            visited.add(far)
            f = fr + friction(e)
            far_node = net.node_by_id(far)
            if _is_storage_tank(far_node):
                assert far_node is not None
                h = elevation_of(far_node) - base + upstream_friction + f + k_tank_inlet_residual_head_m
                if worst is None or h > worst:
                    worst = h
                continue
            stack.append((far, f))

    if worst is None:
        return None
    head = max(0.0, worst)

    if field_out is not None and pump_node is not None:
        h = developed_head_m if developed_head_m is not None else head
        z_pump = elevation_of(pump_node)
        if _is_storage_tank(source):
            field_out[source.id] = (0.0, 0.0)
        for k, val in cum_up.items():
            if k == source.id or k == mover.node_id:
                continue
            nn = net.node_by_id(k)
            if nn is None:
                continue
            g = base - elevation_of(nn)
            field_out[k] = (g - (upstream_friction - val), g)
        suction = base - z_pump - upstream_friction
        field_out[mover.node_id] = (suction + h, base - z_pump + h)
        for k, val in down_fr.items():
            nn = net.node_by_id(k)
            if nn is None:
                continue
            rise = elevation_of(nn) - z_pump
            field_out[k] = (suction + h - rise - val, base - z_pump + h - rise)
    return Head(head)


def _inline_supply_booster(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    *,
    exclude_edge_ids: set[str] | frozenset[str] = frozenset(),
) -> tuple[str, FlowRate, str] | None:
    roots = service_component_roots(
        net,
        k_supply_service,
        demand_node_ids={n.id for n in net.nodes if n.role == NodeRole.fixture},
    )
    best: tuple[str, FlowRate, str] | None = None
    for n in net.nodes:
        if n.component not in (NodeComponent.pump, NodeComponent.boosterSet):
            continue
        if roots.get(n.id) is None or roots.get(n.id) == n.id:
            continue
        incident = [
            e
            for e in net.edges
            if e.service == k_supply_service and (e.from_id == n.id or e.to_id == n.id)
        ]
        if len(incident) < 2:
            continue
        for e in incident:
            if e.id in exclude_edge_ids:
                continue
            sz = sizing.get(e.id)
            if sz is None or sz.flow_from_id is None or sz.flow_from_id == n.id:
                continue
            q = sz.flow.cubic_meters_per_second
            if q <= 0.0:
                continue
            if any(
                _is_storage_tank(net.node_by_id(nid))
                for nid in booster_served_nodes(
                    net, n.id, e.id, sizing=sizing, exclude_edge_ids=exclude_edge_ids
                )
            ):
                continue
            if (
                best is None
                or q > best[1].cubic_meters_per_second + 1e-15
                or (
                    abs(q - best[1].cubic_meters_per_second) <= 1e-15
                    and n.id < best[0]
                )
            ):
                best = (n.id, sz.flow, e.id)
    return best


# ── Hot-Water Recirculation Loops (solve_store.dart lines 3716-4203) ────────


def _shortest_paths(
    adj: Mapping[str, Sequence[NetEdge]],
    src: str,
    length_of: Callable[[NetEdge], float],
) -> tuple[dict[str, float], dict[str, NetEdge]]:
    dist: dict[str, float] = {src: 0.0}
    via: dict[str, NetEdge] = {}
    done: set[str] = set()

    def other_end(e: NetEdge, n: str) -> str:
        return e.to_id if e.from_id == n else e.from_id

    while True:
        best: str | None = None
        for k, v in dist.items():
            if k in done:
                continue
            if (
                best is None
                or v < dist[best] - 1e-12
                or (abs(v - dist[best]) <= 1e-12 and k < best)
            ):
                best = k
        if best is None:
            break
        done.add(best)
        d = dist[best]
        for e in adj.get(best, ()):
            m = other_end(e, best)
            if m in done:
                continue
            nd = d + length_of(e)
            old = dist.get(m)
            if old is None or nd < old - 1e-12:
                dist[m] = nd
                via[m] = e
            elif abs(nd - old) <= 1e-12:
                cur = via.get(m)
                if cur is not None and best < other_end(cur, m):
                    via[m] = e
    return dist, via


def _canonical_return_cycles(
    adj: Mapping[str, Sequence[NetEdge]],
    sizing: Mapping[str, EdgeSizing],
    is_element: Callable[[str], bool],
    *,
    max_cycles: int = 256,
    max_steps: int = 200000,
    directed: bool = True,
) -> list[list[NetEdge]] | None:
    def flow_from(e: NetEdge) -> str | None:
        if not directed:
            return None
        z = sizing.get(e.id)
        if z is None or z.flow_from_id is None:
            return None
        if abs(z.flow.in_liters_per_second) <= 1e-9:
            return None
        return z.flow_from_id

    elements = sorted(nid for nid in adj if is_element(nid))
    rank = {nid: i for i, nid in enumerate(elements)}
    n_el = len(elements)
    by_key: dict[str, list[NetEdge]] = {}
    steps = 0
    over_budget = False

    for s in elements:
        rs = rank.get(s, n_el)
        path_nodes: set[str] = {s}
        path_edges: list[NetEdge] = []

        def dfs(n: str) -> None:
            nonlocal steps, over_budget
            if over_budget:
                return
            for e in adj.get(n, ()):
                steps += 1
                if steps > max_steps:
                    over_budget = True
                    return
                if path_edges and path_edges[-1] is e:
                    continue
                f = flow_from(e)
                if f is not None and f != n:
                    continue
                m = e.to_id if e.from_id == n else e.from_id
                if m == s:
                    if not path_edges:
                        continue
                    cycle = [*path_edges, e]
                    if len({x.id for x in cycle}) != len(cycle):
                        continue
                    key = "\u0000".join(sorted(x.id for x in cycle))
                    if key not in by_key:
                        by_key[key] = cycle
                    if len(by_key) > max_cycles:
                        over_budget = True
                        return
                    continue
                if m in path_nodes or rank.get(m, n_el) <= rs:
                    continue
                path_nodes.add(m)
                path_edges.append(e)
                dfs(m)
                path_edges.pop()
                path_nodes.remove(m)
                if over_budget:
                    return

        dfs(s)
        if over_budget:
            return None

    if directed and not by_key:
        return _canonical_return_cycles(
            adj, sizing, is_element, max_cycles=max_cycles, max_steps=max_steps, directed=False
        )
    return [by_key[k] for k in sorted(by_key.keys())]


def _fundamental_return_cycles(
    adj: Mapping[str, Sequence[NetEdge]],
    src: str,
    is_return_cycle: Callable[[list[NetEdge]], bool],
) -> list[list[NetEdge]]:
    return_cycles: list[list[NetEdge]] = []
    parent: dict[str, NetEdge] = {}
    depth: dict[str, int] = {src: 0}
    queue: list[str] = [src]
    tree_edge_ids: set[str] = set()
    i = 0
    while i < len(queue):
        n = queue[i]
        i += 1
        for e in adj.get(n, ()):
            m = e.to_id if e.from_id == n else e.from_id
            if m in depth:
                continue
            depth[m] = depth[n] + 1
            parent[m] = e
            tree_edge_ids.add(e.id)
            queue.append(m)
    seen: set[str] = set()
    for n in queue:
        for e in adj.get(n, ()):
            if e.id in tree_edge_ids or e.id in seen:
                continue
            seen.add(e.id)
            if e.from_id == e.to_id:
                continue
            a = e.from_id
            b = e.to_id
            up: list[NetEdge] = []
            down: list[NetEdge] = []
            while a != b:
                if depth[a] >= depth[b]:
                    pe = parent[a]
                    up.append(pe)
                    a = pe.to_id if pe.from_id == a else pe.from_id
                else:
                    pe = parent[b]
                    down.append(pe)
                    b = pe.to_id if pe.from_id == b else pe.from_id
            cycle = [*reversed(up), e, *down]
            if is_return_cycle(cycle):
                return_cycles.append(cycle)
    return return_cycles


def _has_drawn_hot_water_pump(net: Network, node_ids: set[str]) -> bool:
    for nid in node_ids:
        n = net.node_by_id(nid)
        c = n.component if n is not None else None
        if c not in (NodeComponent.pump, NodeComponent.boosterSet):
            continue
        svcs = {e.service for e in net.edges_at(nid)}
        if (
            ServiceType.hotWater in svcs
            and k_supply_service not in svcs
            and ServiceType.fireHydrant not in svcs
            and ServiceType.fireSprinkler not in svcs
        ):
            return True
    return False


def _hot_water_recirc_loop_of(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    hw: Sequence[NetEdge],
    root: str,
    roots: Mapping[str, str],
    *,
    length_of: Callable[[NetEdge], float],
    min_developed_length_m: float,
) -> HotWaterRecircLoop | None:
    degree: dict[str, int] = {}
    for e in hw:
        degree[e.from_id] = degree.get(e.from_id, 0) + 1
        degree[e.to_id] = degree.get(e.to_id, 0) + 1
    node_ids = set(degree.keys())

    def dead_end(nid: str) -> bool:
        n = net.node_by_id(nid)
        if n is not None and n.role == NodeRole.fixture:
            return True
        return (
            degree.get(nid, 0) == 1
            and roots.get(nid) != nid
            and (n is None or n.role != NodeRole.plant)
        )

    circulated = [e for e in hw if not dead_end(e.from_id) and not dead_end(e.to_id)]
    if not circulated:
        return None
    total = 0.0
    adj: dict[str, list[NetEdge]] = {}
    for e in circulated:
        total += length_of(e)
        adj.setdefault(e.from_id, []).append(e)
        adj.setdefault(e.to_id, []).append(e)
    if total <= 0.0:
        return None
    for lst in adj.values():
        lst.sort(key=lambda e: e.id)

    src = root if root in adj else min(adj.keys())

    def is_elem(nid: str) -> bool:
        n = net.node_by_id(nid)
        return (
            roots.get(nid) == nid
            or (n is not None and n.role == NodeRole.plant)
            or (n is not None and n.component == NodeComponent.checkValve)
        )

    def is_return_cycle(cycle: list[NetEdge]) -> bool:
        return any(is_elem(c.from_id) or is_elem(c.to_id) for c in cycle)

    return_cycles = _canonical_return_cycles(adj, sizing, is_elem)
    if return_cycles is None:
        return_cycles = _fundamental_return_cycles(adj, src, is_return_cycle)

    if return_cycles:
        count: dict[str, int] = {}
        for c in return_cycles:
            for e in c:
                count[e.id] = count.get(e.id, 0) + 1
        loop_heat = [
            sum(length_of(e) / count[e.id] for e in c) for c in return_cycles
        ]
        heat_sum = sum(loop_heat)
        share_of = [
            (h / heat_sum if heat_sum > 0.0 else 1.0 / len(return_cycles))
            for h in loop_heat
        ]
        edge_share: dict[str, float] = {}
        for i, c in enumerate(return_cycles):
            for e in c:
                edge_share[e.id] = edge_share.get(e.id, 0.0) + share_of[i]

        loop_from: dict[str, str] = {}
        for c in return_cycles:
            at = (
                c[0].to_id
                if len(c) >= 2 and c[0].from_id in (c[1].from_id, c[1].to_id)
                else c[0].from_id
            )
            frm: dict[str, str] = {}
            agree = 0
            for e in c:
                frm[e.id] = at
                z = sizing.get(e.id)
                if (
                    z is not None
                    and z.flow_from_id is not None
                    and abs(z.flow.in_liters_per_second) > 1e-9
                ):
                    agree += 1 if z.flow_from_id == at else -1
                at = e.to_id if e.from_id == at else e.from_id
            for e in c:
                f = frm[e.id]
                loop_from.setdefault(
                    e.id, f if agree >= 0 else (e.to_id if e.from_id == f else e.from_id)
                )

        def d_of(e: NetEdge) -> float:
            return (
                sizing[e.id].diameter.meters
                if e.id in sizing
                else k_default_recirc_return_diameter.meters
            )

        best_i = 0
        best_h = -1.0
        best_len = 0.0
        for i, c in enumerate(return_cycles):
            h = 0.0
            ln = 0.0
            for e in c:
                l = length_of(e)
                ln += l
                d = d_of(e)
                if l <= 0.0 or d <= 0.0:
                    continue
                h += (edge_share[e.id] ** 1.852) * l / (d ** 4.871)
            if h > best_h * (1.0 + 1e-12) + 1e-300 or (
                abs(h - best_h) <= abs(best_h) * 1e-12 and ln > best_len + 1e-12
            ):
                best_h = h
                best_i = i
                best_len = ln
        index = return_cycles[best_i]
        single = len(return_cycles) == 1
        return HotWaterRecircLoop(
            root_id=root,
            circulated_length_m=total,
            return_length_m=0.0,
            index_path=[
                (
                    Length(length_of(e)),
                    sizing[e.id].diameter
                    if e.id in sizing
                    else k_default_recirc_return_diameter,
                )
                for e in index
            ],
            index_flow_shares=None if single else [edge_share[e.id] for e in index],
            drawn_loop_length_m=sum(length_of(e) for e in index),
            node_ids=node_ids,
            loop_edge_shares=edge_share,
            loop_edge_from=loop_from,
        )

    drawn_pump = _has_drawn_hot_water_pump(net, node_ids)
    all_adj: dict[str, list[NetEdge]] = {}
    for e in hw:
        all_adj.setdefault(e.from_id, []).append(e)
        all_adj.setdefault(e.to_id, []).append(e)
    dev_dist, _ = _shortest_paths(all_adj, root if root in all_adj else src, length_of)
    developed = 0.0
    for k, v in dev_dist.items():
        nn = net.node_by_id(k)
        if nn is not None and nn.role == NodeRole.fixture and v > developed:
            developed = v
    if not drawn_pump and developed <= min_developed_length_m + 1e-9:
        return None

    sp_dist, sp_via = _shortest_paths(adj, src, length_of)
    best_len = 0.0
    far: str | None = None
    for k in sorted(sp_dist.keys()):
        v = sp_dist[k]
        if v <= best_len + 1e-12:
            continue
        best_len = v
        far = k
    path: list[NetEdge] = []
    cur = far
    while cur is not None and cur in sp_via:
        e = sp_via[cur]
        path.append(e)
        cur = e.to_id if e.from_id == cur else e.from_id
    best_path = list(reversed(path))
    return HotWaterRecircLoop(
        root_id=root,
        circulated_length_m=total,
        return_length_m=best_len,
        index_path=[
            (
                Length(length_of(e)),
                sizing[e.id].diameter
                if e.id in sizing
                else k_default_recirc_return_diameter,
            )
            for e in best_path
        ],
        index_flow_shares=None,
        drawn_loop_length_m=None,
        node_ids=node_ids,
        loop_edge_shares={},
        loop_edge_from={},
    )


def hot_water_recirc_loops(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    *,
    length_of: Callable[[NetEdge], float],
    min_developed_length_m: float = k_recirc_min_developed_length_m,
) -> list[HotWaterRecircLoop]:
    hw_all = [e for e in net.edges if e.service == ServiceType.hotWater]
    if not hw_all:
        return []
    roots = service_component_roots(
        net,
        ServiceType.hotWater,
        demand_node_ids={n.id for n in net.nodes if n.role == NodeRole.fixture},
    )
    by_root: dict[str, list[NetEdge]] = {}
    for e in hw_all:
        r = roots.get(e.from_id) or roots.get(e.to_id)
        if r is not None:
            by_root.setdefault(r, []).append(e)
    out: list[HotWaterRecircLoop] = []
    for root in sorted(by_root.keys()):
        loop = _hot_water_recirc_loop_of(
            net,
            sizing,
            by_root[root],
            root,
            roots,
            length_of=length_of,
            min_developed_length_m=min_developed_length_m,
        )
        if loop is not None:
            out.append(loop)
    return out


# ── Serialization Helpers matching export_python_oracles_test.dart ────────────


def _pump_duty_dict(d: PumpDuty | None) -> dict[str, Any] | None:
    if d is None:
        return None
    return {
        "flow_lps": d.flow.in_liters_per_second,
        "head_m": d.head.meters,
        "hydraulic_kw": d.hydraulic_power.in_kilo_watts,
        "shaft_kw": d.shaft_power.in_kilo_watts,
        "motor_input_kw": d.motor_input_power.in_kilo_watts,
        "motor_kw": d.selected_motor.in_kilo_watts,
        "motor_oversized": d.motor_oversized,
    }


def _fan_duty_dict(d: FanDuty | None) -> dict[str, Any] | None:
    if d is None:
        return None
    return {
        "airflow_lps": d.airflow.in_liters_per_second,
        "total_static_pa": d.total_static_pressure.pascals,
        "air_power_kw": d.air_power.in_kilo_watts,
        "shaft_kw": d.shaft_power.in_kilo_watts,
        "motor_input_kw": d.motor_input_power.in_kilo_watts,
        "motor_kw": d.selected_motor.in_kilo_watts,
        "motor_oversized": d.motor_oversized,
    }


def _curve_point_dict(pt: Any) -> dict[str, Any]:
    return {
        "label": pt.label,
        "flow_lps": pt.flow.in_liters_per_second,
        "head_m": pt.head.meters,
        "hydraulic_kw": pt.hydraulic_power.in_kilo_watts,
        "shaft_kw": pt.shaft_power.in_kilo_watts,
    }


def _fire_pump_rating_dict(r: FirePumpRatingResult) -> dict[str, Any]:
    return {
        "rated_flow_lps": r.rated_flow.in_liters_per_second,
        "rated_head_m": r.rated_head.meters,
        "churn": _curve_point_dict(r.churn),
        "rated": _curve_point_dict(r.rated),
        "overload": _curve_point_dict(r.overload),
        "selected_motor_kw": r.selected_motor.in_kilo_watts,
        "oversized": r.oversized,
        "jockey_flow_lps": r.jockey_flow.in_liters_per_second,
        "jockey_head_m": r.jockey_head.meters,
        "designation": r.designation.value,
        "standby_recommended": r.standby_recommended,
    }


def _standpipe_design_dict(st: FireStandpipeDesign | None) -> dict[str, Any] | None:
    if st is None:
        return None
    return {
        "standpipe_class": st.standpipe_class.value,
        "required_flow_lps": st.required_flow.in_liters_per_second,
        "top_residual_kpa": st.top_residual_pressure.in_kilo_pascals,
        "min_riser_diameter_mm": st.min_riser_diameter.in_millimeters,
        "pump_head_m": st.pump_head.meters,
        "pump_hydraulic_kw": st.pump_hydraulic_power.in_kilo_watts,
        "pump_shaft_kw": st.pump_shaft_power.in_kilo_watts,
    }


def _hw_recirc_design_dict(d: HotWaterRecircDesign | None) -> dict[str, Any] | None:
    if d is None:
        return None
    return {
        "recirc_flow_lps": d.recirc_flow.in_liters_per_second,
        "loop_head_m": d.loop_head.meters,
        "loop_length_m": d.loop_length.meters,
        "return_temp_c": d.return_temp_c,
        "legionella_risk": d.legionella_risk,
        "pump": _pump_duty_dict(d.pump),
    }


# ── MepSolveResult ──────────────────────────────────────────────────────────


@dataclass
class MepSolveResult:
    """Comprehensive solved project bundle (typed for design_issues + dict for API/report)."""

    document: ProjectDocument
    sizing_network: Network
    document_control: DocumentControl
    feed_strategy: FeedStrategy
    cooling_load_method: CoolingLoadMethod

    edge_lengths_m: dict[str, float]
    edge_fixture_units: dict[str, float]
    edge_sizing: dict[str, EdgeSizing]
    node_elevations_m: dict[str, dict[str, Any]]

    parallel_leg_edge_ids: set[str]
    check_valve_feeds_ring: set[str]
    check_valve_ambiguous: dict[str, CheckValveAmbiguity]
    mover_against_balance: set[str]
    disagreeing_set_movers: set[str]
    sprinkler_feed_enlarged_edge_ids: set[str]

    target_residual: Pressure
    gravity_downfeed_drawn: bool
    downfeed_tank_elevation: Length | None
    upfeed_basis: PressureSolution | None
    upfeed_delivered: PressureSolution | None
    downfeed_unboosted: DownfeedSolution | None
    downfeed_delivered: DownfeedSolution | None
    upfeed_sni_floors: dict[str, Pressure]
    downfeed_sni_floors: dict[str, Pressure]
    upfeed_sni_minimum_residual: Pressure | None
    downfeed_sni_minimum_residual: Pressure | None
    upfeed_over_pressure: list[UpfeedOverPressure]
    downfeed_over_pressure: list[UpfeedOverPressure]
    primary_supply_pump_node_id: str | None
    pump_duty: PumpDuty | None
    supply_mover_duties: dict[str, PumpDuty]
    transfer_pump_node_ids: set[str]
    zones: list[PressureZone]
    zone_statics: list[DownfeedZoneStatic]
    downfeed_zone_groups: list[DownfeedZoneGroup]

    auto_tank_capacities: dict[str, AutoTankCapacity]
    tank_fills: list[TankFill]
    daily_demand_litres: float | None
    water_reserve: WaterReserve
    mains_pressure_checks: list[MainsPressureCheck]

    fire_hazard: FireHazardClass
    per_head_k_factor: float
    sprinkler_head_drawn: bool
    sprinkler_design: SprinklerDesign
    sprinkler_remote_area: SprinklerRemoteAreaResult
    sprinkler_pump_check: SprinklerPumpCheck | None
    standpipe_design_advisory: FireStandpipeDesign
    report_standpipe_design: FireStandpipeDesign | None
    fire_system_bases: list[FireSystemBasis]
    fire_all_gravity_fed: bool
    fire_rated_point: tuple[FlowRate, Head, bool]
    fire_pump_rating: FirePumpRatingResult
    fire_pump_duty: PumpDuty | None
    fire_jockey_duty: PumpDuty | None
    fire_zone_chain: list[FireZone]
    fire_break_tank_ids: set[str]
    fire_break_tank_checks: list[FireBreakTankCheck]
    fire_zone_lines: list[FireZoneLine]
    fire_tank_reserves: list[FireTankReserve]
    fire_pressure_classes: list[FirePressureClassLine]
    fire_pipe_pressure_class_by_edge: dict[str, str]
    fire_over_pressure: list[FireOverPressureItem]
    standpipe_outlet_over_pressure: list[StandpipeOutletOverPressure]
    prv_hose_valves: dict[str, StandpipeOutletPressure]

    air_systems_by_service: dict[ServiceType, list[AirSystem]]
    air_balance: tuple[float, float] | None
    air_unsized: set[str]
    air_over_capacity: set[str]
    air_velocity_checks: dict[str, VelocityCheck]
    water_velocity_checks: dict[str, VelocityCheck]
    over_capacity_edges: set[str]
    below_code_minimum_edges: set[str]
    self_cleansing_defects: set[str]
    demand_curve_extrapolated_edges: set[str]
    loop_unbalanced_edges: set[str]
    drainage_advisories: list[DrainageAdvisory]

    supply_fan_duties_by_root: dict[str, FanDuty]
    exhaust_fan_duties_by_root: dict[str, FanDuty]
    duct_fan: FanDuty | None
    exhaust_fan: FanDuty | None
    room_sizing: dict[str, RoomAirResult | None]
    room_air_headlines: dict[str, RoomAirHeadline]
    room_cooling_loads: dict[str, CoolingLoad]
    ac_units: dict[str, dict[str, Any]]
    water_heater_designs: dict[str, WaterHeaterDesign]
    hot_water_recirc_systems: list[HotWaterRecircSystem]
    hot_water_recirc: HotWaterRecircDesign | None
    hot_water_assumed_return: bool
    hot_water_legionella_temp_c: float | None

    mep_duty_binding: MepDutyBinding
    bom_lines: list[BomLine]
    fittings_lines: list[FittingLine]
    component_takeoff: list[ComponentLine]
    equipment_takeoff: list[ComponentLine]
    consumables_estimate: ConsumablesEstimate

    electrical_panels: list[Any] = field(default_factory=list)
    electrical_warnings: list[Any] = field(default_factory=list)
    electrical_unfed_panels: list[Any] = field(default_factory=list)
    electrical_placement_defects: list[Any] = field(default_factory=list)
    has_electrical_panels: bool = False
    electrical_dict: dict[str, Any] = field(default_factory=dict)

    design_issues: list[DesignIssue] = field(default_factory=list)
    compliance: ComplianceSummary | None = None
    standards_profile: str = "sni_puil"

    # Compatibility helpers for mep_api / mep_estimating_bridge / report
    @property
    def building(self) -> BuildingLevels:
        return self.document.building

    @property
    def node_pressures_kpa(self) -> dict[str, float]:
        sol = (
            self.upfeed_delivered
            if self.feed_strategy == FeedStrategy.upfeed
            else self.downfeed_delivered
        )
        if sol is None:
            return {}
        return {k: v.in_kilo_pascals for k, v in sol.residual_pressure.items()}

    @property
    def mechanical_bom(self) -> list[BomLine]:
        return self.bom_lines

    @property
    def fittings_bom(self) -> list[FittingLine]:
        return self.fittings_lines

    @property
    def consumables_bom(self) -> ConsumablesEstimate:
        return self.consumables_estimate

    def to_dict(self) -> dict[str, Any]:
        net = self.sizing_network
        is_upfeed = self.feed_strategy == FeedStrategy.upfeed
        delivered_sol = self.upfeed_delivered if is_upfeed else self.downfeed_delivered
        delivered_map = delivered_sol.residual_pressure if delivered_sol is not None else {}
        static_map = delivered_sol.no_flow_static_pressure if delivered_sol is not None else {}
        delivery_ids = sorted(delivered_sol.delivery_node_ids) if delivered_sol is not None else []
        critical_id = delivered_sol.critical_node_id if delivered_sol is not None else None

        delivered_kpa: dict[str, float] = {}
        static_kpa: dict[str, float] = {}
        friction_kpa: dict[str, float] = {}
        for nid in sorted(set(delivered_map.keys()) | set(static_map.keys())):
            r = delivered_map.get(nid)
            st = static_map.get(nid)
            if r is not None:
                delivered_kpa[nid] = r.in_kilo_pascals
            if st is not None:
                static_kpa[nid] = st.in_kilo_pascals
            if r is not None and st is not None:
                friction_kpa[nid] = st.in_kilo_pascals - r.in_kilo_pascals

        sni_floors = self.upfeed_sni_floors if is_upfeed else self.downfeed_sni_floors
        sni_min = (
            self.upfeed_sni_minimum_residual
            if is_upfeed
            else self.downfeed_sni_minimum_residual
        )
        over_list = self.upfeed_over_pressure if is_upfeed else self.downfeed_over_pressure

        all_movers_json: dict[str, Any] = {}
        transfer_pumps_json: dict[str, Any] = {}
        for mid in sorted(self.supply_mover_duties.keys()):
            pd = _pump_duty_dict(self.supply_mover_duties[mid])
            is_tr = mid in self.transfer_pump_node_ids
            all_movers_json[mid] = {"is_transfer": is_tr, **(pd or {})}
            if is_tr:
                transfer_pumps_json[mid] = pd

        water_solve_json: dict[str, Any] = {
            "feed_strategy": self.feed_strategy.value,
            "gravity_downfeed_drawn": self.gravity_downfeed_drawn,
            "target_residual_kpa": self.target_residual.in_kilo_pascals,
            "downfeed_tank_elevation_m": (
                None if self.downfeed_tank_elevation is None else self.downfeed_tank_elevation.meters
            ),
            "delivered_kpa": delivered_kpa,
            "static_kpa": static_kpa,
            "friction_kpa": friction_kpa,
            "critical_node_id": critical_id,
            "delivery_node_ids": delivery_ids,
            "required_pump_head_m": (
                None
                if self.upfeed_delivered is None
                else self.upfeed_delivered.required_pump_head.meters
            ),
            "min_residual_kpa": (
                (None if critical_id is None else delivered_kpa.get(critical_id))
                if is_upfeed
                else (
                    None
                    if self.downfeed_delivered is None
                    else self.downfeed_delivered.min_residual.in_kilo_pascals
                )
            ),
            "booster_head_required_m": (
                None
                if self.downfeed_unboosted is None
                else self.downfeed_unboosted.booster_head_required.meters
            ),
            "delivered_booster_head_required_m": (
                None
                if self.downfeed_delivered is None
                else self.downfeed_delivered.booster_head_required.meters
            ),
            "sni_minimum_residual_kpa": (
                None if sni_min is None else sni_min.in_kilo_pascals
            ),
            "sni_floors_kpa": {
                k: sni_floors[k].in_kilo_pascals for k in sorted(sni_floors.keys())
            },
            "gravity_unboosted": None
            if self.downfeed_unboosted is None
            else {
                "critical_node_id": self.downfeed_unboosted.critical_node_id,
                "min_residual_kpa": self.downfeed_unboosted.min_residual.in_kilo_pascals,
                "booster_head_required_m": self.downfeed_unboosted.booster_head_required.meters,
                "gravity_sufficient": self.downfeed_unboosted.gravity_sufficient,
                "residual_kpa": {
                    k: self.downfeed_unboosted.residual_pressure[k].in_kilo_pascals
                    for k in sorted(self.downfeed_unboosted.residual_pressure.keys())
                },
                "static_kpa": {
                    k: self.downfeed_unboosted.no_flow_static_pressure[k].in_kilo_pascals
                    for k in sorted(self.downfeed_unboosted.no_flow_static_pressure.keys())
                },
            },
            "upfeed_basis": None
            if self.upfeed_basis is None
            else {
                "critical_node_id": self.upfeed_basis.critical_node_id,
                "required_pump_head_m": self.upfeed_basis.required_pump_head.meters,
                "target_held_by_design": self.upfeed_basis.target_held_by_design,
                "residual_kpa": {
                    k: self.upfeed_basis.residual_pressure[k].in_kilo_pascals
                    for k in sorted(self.upfeed_basis.residual_pressure.keys())
                },
                "static_kpa": {
                    k: self.upfeed_basis.no_flow_static_pressure[k].in_kilo_pascals
                    for k in sorted(self.upfeed_basis.no_flow_static_pressure.keys())
                },
            },
            "primary_supply_pump_node_id": self.primary_supply_pump_node_id,
            "pump_duty": _pump_duty_dict(self.pump_duty),
            "supply_mover_duties": all_movers_json,
            "transfer_pump": transfer_pumps_json,
            "prv_zones": {
                "zones": [
                    {
                        "bottom_floor_index": z.bottom_floor_index,
                        "top_floor_index": z.top_floor_index,
                    }
                    for z in self.zones
                ],
                "zone_statics": [
                    {
                        "bottom_floor_index": zs.zone.bottom_floor_index,
                        "top_floor_index": zs.zone.top_floor_index,
                        "top_residual_kpa": zs.top_residual.in_kilo_pascals,
                        "bottom_static_kpa": zs.bottom_static.in_kilo_pascals,
                        "within_limit": zs.within_limit,
                        "via_prv": zs.via_prv,
                    }
                    for zs in self.zone_statics
                ],
                "zone_groups": [
                    {
                        "tank_id": g.tank_id,
                        "tank_elevation_m": (
                            None if g.tank_elevation is None else g.tank_elevation.meters
                        ),
                        "zones": [
                            {
                                "bottom_floor_index": z.bottom_floor_index,
                                "top_floor_index": z.top_floor_index,
                            }
                            for z in g.zones
                        ],
                    }
                    for g in self.downfeed_zone_groups
                ],
            },
            "over_pressure": [
                {
                    "node_id": o.node_id,
                    "flowing_kpa": o.flowing.in_kilo_pascals,
                    "no_flow_kpa": o.no_flow.in_kilo_pascals,
                    "over_relief": o.over_relief,
                }
                for o in over_list
            ],
        }

        tanks_and_reserve_json: dict[str, Any] = {
            "auto_tank_capacities_l": {
                k: {
                    "roof_target": self.auto_tank_capacities[k].roof_target,
                    "share": self.auto_tank_capacities[k].share,
                    "target": self.auto_tank_capacities[k].target,
                    "raw_litres": self.auto_tank_capacities[k].raw_litres,
                    "litres": self.auto_tank_capacities[k].litres,
                }
                for k in sorted(self.auto_tank_capacities.keys())
            },
            "tank_fills": [
                {
                    "tank_id": tf.tank_id,
                    "sheet_id": tf.sheet_id,
                    "roof": tf.roof,
                    "capacity_litres": tf.capacity_litres,
                    "refill_hours": tf.refill_hours,
                    "default_refill": tf.default_refill,
                    "fill_flow_lps": (
                        None if tf.fill_flow is None else tf.fill_flow.in_liters_per_second
                    ),
                    "fill_drawn": tf.fill_drawn,
                }
                for tf in self.tank_fills
            ],
            "daily_demand_l": self.daily_demand_litres,
            "water_reserve": {
                "daily_litres": self.water_reserve.daily_litres,
                "stored_litres": self.water_reserve.stored_litres,
                "days": self.water_reserve.days,
                "excluded_tank_ids": list(self.water_reserve.excluded_tank_ids),
                "tanks": [
                    {
                        "tank_id": t.tank_id,
                        "roof": t.roof,
                        "capacity_litres": t.capacity_litres,
                        "fire_reserve_litres": t.fire_reserve_litres,
                    }
                    for t in self.water_reserve.tanks
                ],
            },
            "mains_pressure_checks": [
                {
                    "meter_id": m.meter_id,
                    "tank_id": m.tank_id,
                    "available_m": m.available.meters,
                    "flow_lps": m.flow.in_liters_per_second,
                    "fill_basis": m.fill_basis,
                    "lift_m": m.lift_m,
                    "friction_m": m.friction_m,
                    "inlet_residual_m": m.inlet_residual_m,
                    "required_m": m.required.meters,
                    "inlet_head_m": m.inlet_head.meters,
                    "ok": m.ok,
                }
                for m in self.mains_pressure_checks
            ],
        }

        sd = self.sprinkler_design
        ra = self.sprinkler_remote_area
        sp_chk = self.sprinkler_pump_check
        rp_flow, rp_head, rp_sp = self.fire_rated_point

        fire_json: dict[str, Any] = {
            "hazard": self.fire_hazard.value,
            "sprinkler_head_drawn": self.sprinkler_head_drawn,
            "sprinkler_feed_enlarged_edge_ids": sorted(self.sprinkler_feed_enlarged_edge_ids),
            "sprinkler": {
                "hazard": sd.hazard.value,
                "k_factor": self.per_head_k_factor,
                "design_area_m2": sd.design_area_value.square_meters,
                "required_flow_lps": sd.required_flow.in_liters_per_second,
                "sprinkler_count": sd.sprinkler_count,
                "flow_per_sprinkler_lps": sd.flow_per_sprinkler.in_liters_per_second,
                "remote_area": {
                    "remote_head_flow_lps": ra.remote_head_flow.in_liters_per_second,
                    "density_share_flow_lps": ra.density_share_flow.in_liters_per_second,
                    "remote_head_pressure_kpa": ra.remote_head_pressure.in_kilo_pascals,
                    "min_operating_pressure_kpa": ra.min_operating_pressure.in_kilo_pascals,
                    "branch_line_friction_m": ra.branch_line_friction_head.meters,
                    "branch_base_pressure_kpa": ra.branch_base_pressure.in_kilo_pascals,
                    "remote_area_demand_lps": ra.remote_area_demand.in_liters_per_second,
                    "governed_by_minimum_pressure": ra.governed_by_minimum_pressure,
                },
                "pump_coverage_check": None
                if sp_chk is None
                else {
                    "demand_lps": sp_chk.demand_lps,
                    "pump_lps": sp_chk.pump_lps,
                    "required_head_m": sp_chk.required_head_m,
                    "pump_head_m": sp_chk.pump_head_m,
                    "flow_short": sp_chk.flow_short,
                    "head_short": sp_chk.head_short,
                },
            },
            "standpipe": {
                "advisory": _standpipe_design_dict(self.standpipe_design_advisory),
                "report": _standpipe_design_dict(self.report_standpipe_design),
                "system_bases": [
                    {
                        "pump_ids": list(b.pump_ids),
                        "duty_pump_id": b.duty_pump_id,
                        "sprinkler_only": b.sprinkler_only,
                        "standpipe_risers": b.standpipe_risers,
                        "standpipe_class": b.standpipe_class.value,
                        "static_lift_m": b.static_lift_m,
                        "index_friction_m": b.index_friction_m,
                        "flow_lps": b.flow.in_liters_per_second,
                        "head_m": b.head.meters,
                        "sprinkler_governs_combined": b.sprinkler_governs_combined,
                        "sprinkler_point_head_m": b.sprinkler_point_head_m,
                        "gravity_fed": b.gravity_fed,
                        "transfer": b.transfer,
                        "dry": b.dry,
                        "fill_tank_id": b.fill_tank_id,
                        "fill_flow_lps": (
                            None if b.fill_flow is None else b.fill_flow.in_liters_per_second
                        ),
                        "fill_head_m": b.fill_head_m,
                        "own_flow_lps": (
                            None if b.own_flow is None else b.own_flow.in_liters_per_second
                        ),
                        "own_head_m": None if b.own_head is None else b.own_head.meters,
                        "fill_governs_flow": b.fill_governs_flow,
                        "fill_governs_head": b.fill_governs_head,
                        "rating": _fire_pump_rating_dict(b.rating),
                        "duty": _pump_duty_dict(b.duty),
                        "jockey": _pump_duty_dict(b.jockey),
                        "standpipe": _standpipe_design_dict(b.standpipe),
                    }
                    for b in self.fire_system_bases
                ],
            },
            "fire_pump_rating": {
                "all_gravity_fed": self.fire_all_gravity_fed,
                "rated_point": {
                    "flow_lps": rp_flow.in_liters_per_second,
                    "head_m": rp_head.meters,
                    "sprinkler_only": rp_sp,
                },
                "rating": _fire_pump_rating_dict(self.fire_pump_rating),
                "fire_pump_duty": _pump_duty_dict(self.fire_pump_duty),
                "fire_jockey_duty": _pump_duty_dict(self.fire_jockey_duty),
            },
            "fire_zones": {
                "zone_lines": [
                    {
                        "zone_number": zl.zone.number,
                        "suction_tank_id": zl.zone.suction_tank_id,
                        "fill_tank_id": zl.zone.fill_tank_id,
                        "upstream_zone_index": zl.zone.upstream,
                        "duty_pump_id": zl.basis.duty_pump_id,
                        "low_floor": zl.low_floor,
                        "high_floor": zl.high_floor,
                        "low_terminal_z_m": zl.low_terminal_z,
                        "high_terminal_z_m": zl.high_terminal_z,
                        "flow_lps": zl.basis.flow.in_liters_per_second,
                        "head_m": zl.basis.head.meters,
                        "motor_kw": (
                            None
                            if zl.basis.duty is None
                            else zl.basis.duty.selected_motor.in_kilo_watts
                        ),
                        "pressure_class": (
                            None
                            if zl.pressure is None
                            else zl.pressure.pressure_class.value
                        ),
                        "churn_kpa": None if zl.pressure is None else zl.pressure.churn_kpa,
                    }
                    for zl in self.fire_zone_lines
                ],
                "break_tank_checks": [
                    {
                        "tank_id": bt.tank_id,
                        "sheet_id": bt.sheet_id,
                        "zone_number": bt.zone_number,
                        "rated_flow_lps": bt.requirement.rated_flow.in_liters_per_second,
                        "duration_min": bt.requirement.duration_min,
                        "required_litres": bt.required_litres,
                        "capacity_litres": bt.capacity_litres,
                        "verdict": bt.verdict.value,
                        "fill_flow_lps": (
                            None if bt.fill_flow is None else bt.fill_flow.in_liters_per_second
                        ),
                        "fill_edge_id": bt.fill_edge_id,
                    }
                    for bt in self.fire_break_tank_checks
                ],
            },
            "fire_tank_reserves": [
                {
                    "tank_id": tr.tank_id,
                    "sheet_id": tr.sheet_id,
                    "duty_pump_id": tr.basis.duty_pump_id,
                    "rated_flow_lps": tr.reserve.rated_flow.in_liters_per_second,
                    "duration_min": tr.reserve.duration_min,
                    "required_litres": tr.required_litres,
                    "capacity_litres": tr.capacity_litres,
                    "verdict": tr.verdict.value,
                }
                for tr in self.fire_tank_reserves
            ],
            "fire_pressure_classes": {
                "systems": [
                    {
                        "pump_id": pc.pump_id,
                        "churn_kpa": pc.churn_kpa,
                        "rated_kpa": pc.rated_kpa,
                        "friction_share": pc.friction_share,
                        "pressure_class": pc.pressure_class.value,
                        "standpipe": pc.standpipe,
                    }
                    for pc in self.fire_pressure_classes
                ],
                "by_edge_id": {
                    k: self.fire_pipe_pressure_class_by_edge[k]
                    for k in sorted(self.fire_pipe_pressure_class_by_edge.keys())
                },
            },
            "prv_hose_valves": {
                k: {
                    "floor_index": self.prv_hose_valves[k].floor_index,
                    "hose_station": self.prv_hose_valves[k].hose_station,
                    "static_kpa": self.prv_hose_valves[k].static_kpa,
                    "residual_kpa": self.prv_hose_valves[k].residual_kpa,
                    "regulated": self.prv_hose_valves[k].regulated,
                    "over_static": self.prv_hose_valves[k].over_static,
                    "over_residual": self.prv_hose_valves[k].over_residual,
                }
                for k in sorted(self.prv_hose_valves.keys())
            },
        }

        room_air_list: list[dict[str, Any]] = []
        calibrations = self.document.calibrations
        rooms = self.document.rooms
        for r in rooms:
            cal = calibrations.get(r.sheet_id)
            mpp = cal.meters_per_pixel if cal is not None else None
            rs = self.room_sizing.get(r.id)
            hl = self.room_air_headlines.get(r.id)
            room_air_list.append(
                {
                    "room_id": r.id,
                    "name": r.name,
                    "sheet_id": r.sheet_id,
                    "floor_index": r.floor_index,
                    "room_type": r.room_type.value,
                    "area_m2": None if mpp is None else r.area_m2(mpp),
                    "net_area_m2": None if mpp is None else r.net_area_m2(mpp, rooms),
                    "ceiling_height_m": r.ceiling_height_m,
                    "effective_ach": r.effective_ach(),
                    "equipment_kind": r.equipment_kind.value,
                    "sizing": None
                    if rs is None
                    else {
                        "extract_only": rs.extract_only,
                        "room_volume_m3": rs.room_volume_m3,
                        "airflow_lps": rs.airflow.in_liters_per_second,
                        "airflow_cfm": rs.airflow_cfm,
                        "supply_count": rs.supply.count,
                        "supply_each_lps": rs.supply.airflow_each.in_liters_per_second,
                        "supply_face_mm": [rs.supply.face_mm[0], rs.supply.face_mm[1]],
                        "supply_face_velocity_mps": rs.supply.each.face_velocity.meters_per_second,
                        "return_count": rs.return_.count,
                        "return_each_lps": rs.return_.airflow_each.in_liters_per_second,
                        "return_face_mm": [rs.return_.face_mm[0], rs.return_.face_mm[1]],
                        "return_face_velocity_mps": rs.return_.each.face_velocity.meters_per_second,
                        "supply_duct_diameter_mm": rs.supply_duct_diameter.in_millimeters,
                        "supply_duct_width_mm": (
                            None
                            if rs.supply_duct_rect is None
                            else rs.supply_duct_rect.width.in_millimeters
                        ),
                        "supply_duct_height_mm": (
                            None
                            if rs.supply_duct_rect is None
                            else rs.supply_duct_rect.height.in_millimeters
                        ),
                        "supply_duct_velocity_mps": rs.supply_duct_velocity.meters_per_second,
                        "trunk_over_capacity": rs.trunk_over_capacity,
                        "equipment_duty": _fan_duty_dict(rs.equipment),
                    },
                    "headline": None
                    if hl is None
                    else {
                        "drawn": hl.drawn,
                        "unit_id": hl.unit_id,
                        "estimate_basis": hl.estimate,
                        "duty": _fan_duty_dict(hl.duty),
                    },
                }
            )

        hvac_and_hw_json: dict[str, Any] = {
            "duct_static": {
                "systems_by_service": {
                    svc.value: [
                        {
                            "fan_node_id": sys.fan_node_id,
                            "trunk_lps": sys.trunk.in_liters_per_second,
                            "stat_pa": sys.stat.pascals,
                            "intake_pa": sys.intake.pascals,
                            "stat_past_branch_fans_pa": sys.stat_past_branch_fans.pascals,
                            "inline_fan_ids": list(sys.inline_fan_ids),
                        }
                        for sys in self.air_systems_by_service.get(svc, ())
                    ]
                    for svc in (
                        ServiceType.duct,
                        ServiceType.returnAir,
                        ServiceType.exhaust,
                    )
                },
                "air_balance": None
                if self.air_balance is None
                else {
                    "supply_lps": self.air_balance[0],
                    "return_lps": self.air_balance[1],
                },
                "air_unsized_ids": sorted(self.air_unsized),
                "air_over_capacity_ids": sorted(self.air_over_capacity),
                "air_velocity_checks": {
                    k: {
                        "actual_mps": self.air_velocity_checks[k].actual.meters_per_second,
                        "min_mps": self.air_velocity_checks[k].min.meters_per_second,
                        "max_mps": self.air_velocity_checks[k].max.meters_per_second,
                        "verdict": self.air_velocity_checks[k].verdict.value,
                    }
                    for k in sorted(self.air_velocity_checks.keys())
                },
            },
            "fan_duty": {
                "primary_duct_fan": _fan_duty_dict(self.duct_fan),
                "primary_exhaust_fan": _fan_duty_dict(self.exhaust_fan),
                "supply_by_root": {
                    k: _fan_duty_dict(self.supply_fan_duties_by_root[k])
                    for k in sorted(self.supply_fan_duties_by_root.keys())
                },
                "exhaust_by_root": {
                    k: _fan_duty_dict(self.exhaust_fan_duties_by_root[k])
                    for k in sorted(self.exhaust_fan_duties_by_root.keys())
                },
            },
            "room_air": room_air_list,
            "cooling_load": {
                "method": self.cooling_load_method.value,
                "rooms": {
                    k: {
                        "btu_per_hr": self.room_cooling_loads[k].btu_per_hr,
                        "watts": self.room_cooling_loads[k].watts,
                        "pk": self.room_cooling_loads[k].pk,
                        "recommended_pk": self.room_cooling_loads[k].recommended.pk,
                        "recommended_nominal_btu_per_hr": self.room_cooling_loads[
                            k
                        ].recommended.nominal_btu_per_hr,
                        "exceeds_range": self.room_cooling_loads[k].recommended.exceeds_range,
                    }
                    for k in sorted(self.room_cooling_loads.keys())
                },
                "ac_units": self.ac_units,
            },
            "water_heaters": {
                k: {
                    "column": self.water_heater_designs[k].column,
                    "fixtures": {
                        fk.value: self.water_heater_designs[k].fixtures[fk]
                        for fk in sorted(
                            self.water_heater_designs[k].fixtures.keys(),
                            key=lambda x: x.value,
                        )
                    },
                    "unrated_fixtures": self.water_heater_designs[k].unrated_fixtures,
                    "hourly_demand_lph": self.water_heater_designs[k].hourly_demand_lph,
                    "demand_factor": self.water_heater_designs[k].demand_factor,
                    "storage_factor": self.water_heater_designs[k].storage_factor,
                    "recovery_lph": self.water_heater_designs[k].recovery_lph,
                    "storage_required_l": self.water_heater_designs[k].storage_required_l,
                    "tank_l": self.water_heater_designs[k].tank_l,
                    "heating_kw_required": self.water_heater_designs[k].heating_kw_required,
                    "element_kw": self.water_heater_designs[k].element_kw,
                    "tank_beyond_ladder": self.water_heater_designs[k].tank_beyond_ladder,
                    "element_beyond_ladder": self.water_heater_designs[k].element_beyond_ladder,
                }
                for k in sorted(self.water_heater_designs.keys())
            },
            "hot_water_recirc": {
                "assumed_return": self.hot_water_assumed_return,
                "legionella_return_temp_c": self.hot_water_legionella_temp_c,
                "primary": _hw_recirc_design_dict(self.hot_water_recirc),
                "systems": [
                    {
                        "root_id": s.root_id,
                        "drawn_return": s.drawn_return,
                        "assumed_return_length_m": s.assumed_return_length_m,
                        "design": _hw_recirc_design_dict(s.design),
                    }
                    for s in self.hot_water_recirc_systems
                ],
            },
        }

        bom_json: dict[str, Any] = {
            "mechanical_bom": [
                {
                    "service": b.service.value,
                    "kind": b.kind.value,
                    "diameter_mm": b.diameter_mm,
                    "width_mm": b.width_mm,
                    "height_mm": b.height_mm,
                    "length_m": b.total_length.meters,
                    "segment_count": b.segment_count,
                    "material": b.material,
                    "tag": b.tag,
                    "floor_index": b.floor_index,
                    "manual": b.manual,
                    "assumed": b.assumed,
                    "unmeasured_segments": b.unmeasured_segments,
                    "pressure_class": b.pressure_class,
                }
                for b in self.bom_lines
            ],
            "fittings_bom": [
                {
                    "service": f.service.value,
                    "type": f.type.value,
                    "diameter_mm": f.diameter_mm,
                    "width_mm": f.width_mm,
                    "height_mm": f.height_mm,
                    "count": f.count,
                    "material": f.material,
                }
                for f in self.fittings_lines
            ],
            "component_takeoff": [
                {
                    "service": c.service.value,
                    "component": c.component.value,
                    "size_label": c.size_label,
                    "count": c.count,
                    "assumed": c.assumed,
                    "equipment": c.equipment,
                    "variant": c.variant,
                }
                for c in self.component_takeoff
            ],
            "consumables_bom": {
                "solvent_joints": self.consumables_estimate.solvent_joints,
                "pvc_cement_ml": self.consumables_estimate.pvc_cement_ml,
                "pvc_cement_cans": self.consumables_estimate.pvc_cement_cans,
                "duct_seal_metres": self.consumables_estimate.duct_seal_metres,
                "duct_sealant_cartridges": self.consumables_estimate.duct_sealant_cartridges,
                "threaded_joints": self.consumables_estimate.threaded_joints,
                "thread_tape_rolls": self.consumables_estimate.thread_tape_rolls,
            },
        }

        edge_by_id = {e.id: e for e in net.edges}
        edge_sizing_json: dict[str, Any] = {}
        for eid in sorted(edge_by_id.keys()):
            e = edge_by_id[eid]
            s = self.edge_sizing.get(eid)
            edge_sizing_json[eid] = (
                None
                if s is None
                else {
                    "service": e.service.value,
                    "kind": e.kind.value,
                    "flow_lps": s.flow.in_liters_per_second,
                    "diameter_mm": s.diameter.in_millimeters,
                    "width_mm": None if s.width is None else s.width.in_millimeters,
                    "height_mm": None if s.height is None else s.height.in_millimeters,
                    "velocity_mps": s.velocity.meters_per_second,
                    "flow_from_id": s.flow_from_id,
                    "over_capacity": s.over_capacity,
                    "stack_raised_for_branch": s.stack_raised_for_branch,
                    "self_cleansing_ok": s.self_cleansing_ok,
                    "loop_unbalanced": s.loop_unbalanced,
                    "demand_curve_extrapolated": s.demand_curve_extrapolated,
                    "below_code_minimum": s.below_code_minimum,
                }
            )

        issues_json = [
            {
                "key": i.key,
                "kind": i.kind,
                "severity": i.severity.value,
                "is_verify": i.is_verify,
                "sheet_id": i.locate.sheet_id if i.locate is not None else None,
                "node_id": i.locate.node_id if i.locate is not None else None,
                "edge_id": i.locate.edge_id if i.locate is not None else None,
                "panel_id": i.locate.panel_id if i.locate is not None else None,
                "circuit_id": i.locate.circuit_id if i.locate is not None else None,
            }
            for i in self.design_issues
        ]
        compliance_json = (
            []
            if self.compliance is None
            else [
                {
                    "category": it.category,
                    "pass": it.passed,
                    "detail": it.detail,
                }
                for it in self.compliance.items
            ]
        )

        return {
            "building": self.document.project_name,
            "edge_lengths_m": dict(self.edge_lengths_m),
            "edge_fixture_units": dict(self.edge_fixture_units),
            "edge_sizing": edge_sizing_json,
            "node_elevations_m": dict(self.node_elevations_m),
            "water_solve": water_solve_json,
            "tanks_and_reserve": tanks_and_reserve_json,
            "fire": fire_json,
            "hvac_and_hw": hvac_and_hw_json,
            "bom": bom_json,
            "electrical": dict(self.electrical_dict),
            "design_issues": issues_json,
            "compliance": compliance_json,
            "standards_profile": self.standards_profile,
        }


# ── Main Pipeline: solve_project ────────────────────────────────────────────


def _resize_drawn_recirc_loops(
    net: Network,
    sizing: dict[str, EdgeSizing],
    ctx: SizingContext,
    *,
    size_overrides: Mapping[str, Diameter],
    length_of: Callable[[NetEdge], float],
    flow_temp_c: float,
    delta_t_k: float,
) -> dict[str, EdgeSizing]:
    if not any(e.service == ServiceType.hotWater for e in net.edges):
        return sizing
    loops = hot_water_recirc_loops(net, sizing, length_of=length_of)
    out: dict[str, EdgeSizing] | None = None
    for loop in loops:
        if loop.drawn_loop_length_m is None or not loop.loop_edge_shares:
            continue
        q = (
            size_hot_water_recirculation(
                heat_loss=heat_loss_from_length(
                    loop_length=Length(loop.circulated_length_m + loop.return_length_m)
                ),
                loop_length=Length(loop.return_length_m),
                return_diameter=k_default_recirc_return_diameter,
                flow_temp_c=flow_temp_c,
                allowable_drop_k=delta_t_k,
            ).recirc_flow.cubic_meters_per_second
        )
        if q <= 0.0:
            continue
        for eid in sorted(loop.loop_edge_shares.keys()):
            if eid in size_overrides:
                continue
            edge = net.edge_by_id(eid)
            cur = (out if out is not None else sizing).get(eid)
            if edge is None or cur is None:
                continue
            share = FlowRate(q * loop.loop_edge_shares[eid])
            if cur.flow.cubic_meters_per_second >= share.cubic_meters_per_second - 1e-12:
                continue
            r = size_supply_pipe_for_flow(
                flow=share,
                max_velocity=ctx.max_supply_velocity,
                material=ctx.pipe_material,
                min_diameter=k_default_recirc_return_diameter,
            )
            if out is None:
                out = dict(sizing)
            out[eid] = EdgeSizing(
                edge_id=eid,
                service=edge.service,
                flow=share,
                diameter=r.diameter,
                velocity=r.velocity,
                over_capacity=r.over_velocity,
                flow_from_id=loop.loop_edge_from.get(eid) or cur.flow_from_id,
            )
    return out if out is not None else sizing


def _jockey_leg_flows(
    net: Network,
    sz: Mapping[str, EdgeSizing],
    parallel_legs: set[str],
    remote_area_demand: FlowRate,
    *,
    elevation_of: Callable[[NetNode], float],
) -> tuple[dict[str, FlowRate], set[str]]:
    fire_pumps = {
        n.id
        for n in net.nodes
        if n.component in (NodeComponent.pump, NodeComponent.boosterSet)
        and any(
            e.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler)
            for e in net.edges_at(n.id)
        )
    }
    if len(fire_pumps) < 2:
        return {}, set()
    roles = parallel_fire_pump_roles(
        net,
        fire_pumps,
        bore=lambda eid: sz[eid].diameter.in_millimeters if eid in sz else None,
        parallel_leg_edge_ids=parallel_legs,
        elevation_of=elevation_of,
    )
    if not roles.jockey:
        return {}, set()
    systems = fire_rating_systems(net)
    out: dict[str, FlowRate] = {}
    for pid in roles.jockey:
        sys = next((x for x in systems if pid in x.node_ids), None)
        if sys is None:
            continue
        rated = (
            standpipe_flow(
                sys.standpipe_risers(net), standpipe_class=sys.standpipe_class(net)
            )
            if sys.standpipe_term_applies(net)
            else remote_area_demand
        )
        if rated.cubic_meters_per_second <= 0.0:
            continue
        out[pid] = FlowRate(rated.cubic_meters_per_second * k_jockey_flow_fraction)
    return out, roles.assumed_jockey


def _solve_electrical_section(
    doc: ProjectDocument,
    sizing_net: Network,
    mep_duty_binding: MepDutyBinding,
    *,
    pump_duty: PumpDuty | None,
    supply_mover_duties: Mapping[str, PumpDuty],
    transfer_pump_node_ids: set[str],
    ejector_duties: Mapping[str, PumpDuty],
    hw_circulator_duties: Mapping[str, PumpDuty],
    fire_pump_basis_by_node: Mapping[str, FireSystemBasis],
    fire_pump_duty: PumpDuty | None,
    fire_jockey_duty: PumpDuty | None,
    supply_fan_duties_by_root: Mapping[str, FanDuty],
    exhaust_fan_duties_by_root: Mapping[str, FanDuty],
    duct_fan: FanDuty | None,
    exhaust_fan: FanDuty | None,
    room_sizing: Mapping[str, RoomAirResult | None],
    water_heater_designs: Mapping[str, WaterHeaterDesign],
    cooling_load_method: CoolingLoadMethod,
) -> tuple[list[Any], list[Any], list[Any], list[Any], bool, dict[str, Any]]:
    """Run PUIL electrical solve + advanced study + BOM if electrical modules are available."""
    elec_container = doc.electrical
    if hasattr(elec_container, "to_typed"):
        elec_proj = elec_container.to_typed()
    else:
        elec_proj = elec_container
    if elec_proj is None:
        return [], [], [], [], False, {}

    raw_panels = getattr(elec_proj, "panels", [])
    has_panels = len(raw_panels) > 0

    try:
        from ..electrical.connectivity import (
            electrical_connectivity_defects,
            electrical_placement_defects,
        )
        from ..electrical.advanced_study import (
            compute_advanced_study,
            genset_plant_va,
            genset_start_floor_for,
            genset_start_motors,
            origin_panel_ids_of,
            root_service_basis_va,
            service_per_phase_basis_va,
        )
        from ..electrical.genset_backup import (
            effective_generator_backup_fraction,
            essential_demand_va,
            essential_demand_w,
            genset_backed_panel_ids,
            genset_backup_demand_va,
            genset_backup_demand_w,
            genset_phase_demand_va,
        )
        from ..electrical.load_kind import LoadKind
        from ..electrical.mep_sync import (
            effective_busbar_clearing_time_s,
            effective_origin_fault_level,
            electrical_all_warnings,
            solve_electrical_live,
        )
        from ..electrical.model import ElectricalSystem
        from ..electrical.sources import size_generator
        from ..electrical.supply_design import SupplyLevel, mv_transformer_protection
        from ..standards.puil import PuilProfile
    except ImportError:
        try:
            from ..electrical.connectivity import (
                electrical_connectivity_defects,
                electrical_placement_defects,
            )

            unfed = [d for d in electrical_connectivity_defects(elec_proj) if d.is_unfed_panel]
            place = electrical_placement_defects(elec_proj)
        except Exception:
            unfed = []
            place = []
        raw_dict = elec_container.to_json() if hasattr(elec_container, "to_json") else {}
        return list(raw_panels), [], unfed, place, has_panels, (raw_dict or {})

    profile = get_standards_bundle(
        getattr(doc.settings, "standards_profile", "sni_puil")
    ).electrical
    clearing_s = effective_busbar_clearing_time_s(elec_proj)
    sys_res = solve_electrical_live(
        elec_proj,
        calibrations=doc.calibrations,
        building=doc.building,
        diversity_library=None,
        profile=profile,
    )
    adv = compute_advanced_study(profile, elec_proj, sys_res)
    origin_fault = effective_origin_fault_level(elec_proj, result=sys_res)
    all_warnings = electrical_all_warnings(sys_res, adv)

    unfed = [d for d in electrical_connectivity_defects(elec_proj) if d.is_unfed_panel]
    placement = electrical_placement_defects(elec_proj)

    # Serialize to oracle electrical JSON format
    circuit_model_by_id: dict[str, tuple[Any, Any]] = {
        ci.id: (p, ci) for p in elec_proj.panels for ci in p.circuits
    }
    panel_by_id = {p.id: p for p in elec_proj.panels}
    panels_json: dict[str, Any] = {}
    circuits_json: dict[str, Any] = {}
    feeders_json: dict[str, Any] = {}

    for pid in sys_res.order:
        p = sys_res.panels[pid]
        pm = panel_by_id[pid]
        pf = adv.fault.panels.get(pid)
        panels_json[pid] = {
            "panel_id": pid,
            "name": p.name,
            "tag": p.tag,
            "system": p.system.name,
            "voltage_v": pm.voltage.volts,
            "install_method": pm.install_method.name,
            "diversity_factor": pm.diversity_factor,
            "essential": pm.essential,
            "fed_by_circuit_id": pm.fed_by_circuit_id,
            "riser_floor": pm.floor_index,
            "connected_w": p.connected_w,
            "demand_w": p.demand_w,
            "demand_va": p.demand_va,
            "demand_current_a": p.demand_current.amperes,
            "incomer": {
                "device_class": p.incomer.breaker.device_class.code,
                "rating_a": p.incomer.breaker.rating_a.amperes,
                "curve": p.incomer.breaker.curve.name,
                "poles": p.incomer.poles,
                "sizing_current_a": (
                    None
                    if p.incomer.sizing_current is None
                    else p.incomer.sizing_current.amperes
                ),
                "over_range": p.incomer.over_range,
                "breaking_ka": None if pf is None else pf.incomer_ka,
                "adequate": None if pf is None else pf.incomer_adequate,
            },
            "busbar": {
                "width_mm": p.busbar.width_mm,
                "thickness_mm": p.busbar.thickness_mm,
                "csa_mm2": p.busbar.csa_mm2,
                "parallel_bars": p.busbar.parallel_bars,
                "ampacity_a": p.busbar.ampacity_a.amperes,
                "total_current_a": p.busbar.total_current_a.amperes,
                "sizing_reason": p.busbar.sizing_reason.name,
            },
            "neutral_pe_bars": {
                "neutral_csa_mm2": p.neutral_pe_bars.neutral_csa_mm2,
                "neutral_ampacity_a": p.neutral_pe_bars.neutral_ampacity_a.amperes,
                "pe_csa_mm2": p.neutral_pe_bars.pe_csa_mm2,
                "neutral_oversize_factor": p.neutral_pe_bars.neutral_oversize_factor,
            },
            "prospective_fault_ka": None if pf is None else pf.prospective_fault_ka,
            "phase_balance": {
                "l1_a": p.phase_balance.l1,
                "l2_a": p.phase_balance.l2,
                "l3_a": p.phase_balance.l3,
                "imbalance_percent": p.phase_balance.imbalance_percent,
            },
            "circuit_ids": [r.circuit_id for r in p.circuits],
        }

        for r in p.circuits:
            entry = circuit_model_by_id.get(r.circuit_id)
            m = entry[1] if entry is not None else None
            cf = adv.fault.circuits.get(r.circuit_id)
            is_feeder = r.load_kind == LoadKind.feeder or (
                m is not None and m.feeds_panel_id is not None
            )
            way_data = {
                "circuit_id": r.circuit_id,
                "panel_id": pid,
                "name": r.name,
                "load_kind": r.load_kind.name,
                "feeds_panel_id": None if m is None else m.feeds_panel_id,
                "source_equipment_id": None if m is None else m.source_equipment_id,
                "life_safety": False if m is None else bool(m.life_safety),
                "starter_type": (
                    None
                    if m is None or m.starter_type is None
                    else m.starter_type.name
                ),
                "three_phase": r.three_phase,
                "phase": r.phase.name,
                "cos_phi": None if m is None else m.cos_phi,
                "demand_factor": None if m is None else m.demand_factor,
                "load_w": r.load_w,
                "connected_w": r.connected_w_or_load,
                "design_current_a": r.design_current.amperes,
                "design_current_exact_a": r.design_current_exact_a,
                "run_current_a": r.run_current_a.amperes,
                "length_m": r.length_m,
                "breaker": {
                    "device_class": r.breaker.device_class.code,
                    "rating_a": r.breaker.rating_a.amperes,
                    "curve": r.breaker.curve.name,
                    "poles": 3
                    if r.phase.is_three_phase
                    else (
                        2
                        if (is_feeder and pm.system == ElectricalSystem.threePhase)
                        else 1
                    ),
                    "breaking_ka": None if cf is None else cf.breaker_ka,
                },
                "cable": {
                    "cable_type": r.grounding.cable_type,
                    "cable_spec": r.grounding.cable_spec,
                    "csa_mm2": r.cable.csa_mm2,
                    "parallel_runs": r.cable.runs_per_phase or 1,
                    "pe_csa_mm2": r.grounding.pe_csa_mm2,
                    "neutral_csa_mm2": r.grounding.neutral_csa_mm2,
                    "cores": r.grounding.cores,
                    "derated_iz_a": r.cable.derated_iz.amperes,
                    "base_kha_a": r.cable.base_kha.amperes,
                    "derating_factor": r.cable.derating_factor,
                    "iz_required_a": (
                        None if r.cable.iz_required is None else r.cable.iz_required.amperes
                    ),
                    "vd_driven": r.cable.vd_driven,
                    "raised_for_ads": r.cable_raised_for_ads,
                    "raised_for_downstream_vd": r.cable_raised_for_downstream_vd,
                    "raised_for_selectivity": r.cable_raised_for_selectivity,
                    "raised_for_cumulative_vd": r.cable_raised_for_cumulative_vd,
                },
                "voltage_drop": {
                    "drop_v": r.voltage_drop.drop_v,
                    "drop_percent": r.voltage_drop.drop_percent,
                    "limit_percent": r.voltage_drop.limit_percent,
                    "within_limit": r.voltage_drop.within_limit,
                    "cumulative_drop_percent": r.cumulative_drop_percent,
                },
                "fault": None
                if cf is None
                else {
                    "fault_ka": cf.fault_ka,
                    "zs_ohm": cf.zs_ohm,
                    "zs_max_ohm": cf.zs_max_ohm,
                    "ads_ok": cf.ads_ok,
                    "ads_by_rcd": cf.ads_by_rcd,
                },
                "rcd": {
                    "required": r.rcd.required,
                    "rating_ma": r.rcd.rating_ma,
                    "type": None if r.rcd.type is None else r.rcd.type.name,
                    "time_delayed": r.rcd.time_delayed,
                },
            }
            circuits_json[r.circuit_id] = way_data
            if is_feeder:
                feeders_json[r.circuit_id] = way_data

    service_roots = sorted(origin_panel_ids_of(sys_res, elec_proj))
    earthing = sys_res.earthing
    supply = adv.supply
    pf_study = adv.power_factor

    supply_study_json = {
        "origin_fault_a": origin_fault.amperes,
        "origin_fault_basis": origin_fault.basis.name,
        "origin_fault_ka": adv.fault.origin_fault_ka,
        "busbar_clearing_time_s": clearing_s,
        "service_roots": [
            {"panel_id": rid, "basis_va": root_service_basis_va(elec_proj, sys_res, rid)}
            for rid in service_roots
        ],
        "service_per_phase_basis_va": service_per_phase_basis_va(
            elec_proj, sys_res, service_roots
        ),
        "earthing": {
            "system": earthing.system.name,
            "requires_rcd": earthing.requires_rcd,
            "main_earthing_conductor_mm2": earthing.main_earthing_conductor_mm2,
            "main_bonding_conductor_mm2": earthing.main_bonding_conductor_mm2,
            "electrode_resistance_target_ohm": earthing.electrode_resistance_target.ohms,
        },
        "system_supply": {
            "connected_w": sys_res.supply.connected_w,
            "demand_w": sys_res.supply.demand_w,
            "demand_va": sys_res.supply.demand_va.volt_amperes,
            "system": sys_res.supply.system.name,
            "voltage_v": sys_res.supply.voltage.volts,
        },
        "supply_design": {
            "level": supply.lv_or_mv.name,
            "demand_kva": supply.demand_kva,
            "lv_voltage_v": supply.lv_voltage.volts,
            "mv_voltage_v": None if supply.mv_voltage is None else supply.mv_voltage.volts,
            "transformer_kva": supply.transformer_kva,
            "units": supply.units,
            "declared": supply.declared,
            "declared_below_demand": supply.declared_below_demand,
            "ladder_exceeded": supply.ladder_exceeded,
            "impedance_pct": supply.impedance_pct,
            "primary_flc_a": (
                None if supply.primary_flc is None else supply.primary_flc.amperes
            ),
            "secondary_flc_a": (
                None if supply.secondary_flc is None else supply.secondary_flc.amperes
            ),
        },
        "recommended_daya_va": adv.recommended_daya_va,
        "recommended_daya_three_phase": adv.recommended_daya_three_phase,
        "power_factor": {
            "total_kw": pf_study.total_kw,
            "total_kvar": pf_study.total_kvar,
            "existing_pf": pf_study.existing_pf,
            "uncorrected_pf": pf_study.uncorrected_pf,
            "installed_kvar": pf_study.installed_kvar,
            "leading": pf_study.leading,
            "target_pf": pf_study.target_pf,
            "needed": pf_study.needed,
            "required_kvar": pf_study.required_kvar,
            "bank_kvar": pf_study.bank_kvar,
            "banks": pf_study.banks,
        },
    }

    gen_model = (
        elec_proj.sources.generator if elec_proj.sources is not None else None
    )
    genset_json: dict[str, Any] | None = None
    if gen_model is not None:
        start_floor = genset_start_floor_for(elec_proj, sys_res)
        unforced = size_generator(
            genset_backup_demand_va(elec_proj, sys_res),
            mode=gen_model.mode,
            transfer=gen_model.transfer,
            backup_power=genset_backup_demand_w(elec_proj, sys_res),
            min_kva_for_start=start_floor,
        )
        gs = adv.power_one_line.genset_start if adv.power_one_line is not None else None
        sl = adv.power_one_line.genset_step_load if adv.power_one_line is not None else None
        g_sizing = (
            adv.power_one_line.genset_sizing if adv.power_one_line is not None else None
        )
        genset_json = {
            "declared_kva": (
                None if gen_model.kva is None else gen_model.kva.in_kilovolt_amperes
            ),
            "units": gen_model.units,
            "mode": gen_model.mode.name,
            "transfer": gen_model.transfer.name,
            "backed_panel_ids": sorted(genset_backed_panel_ids(elec_proj)),
            "effective_backup_fraction": effective_generator_backup_fraction(elec_proj),
            "essential_demand_va": essential_demand_va(elec_proj, sys_res),
            "essential_demand_w": essential_demand_w(elec_proj, sys_res),
            "backup_demand_va": genset_backup_demand_va(elec_proj, sys_res).volt_amperes,
            "backup_demand_w": genset_backup_demand_w(elec_proj, sys_res).watts,
            "phase_demand_va": genset_phase_demand_va(elec_proj, sys_res),
            "start_floor_kva": start_floor.in_kilovolt_amperes,
            "genset_plant_va": genset_plant_va(elec_proj, sys_res),
            "start_motors": [
                {
                    "circuit_id": m.circuit_id,
                    "name": m.name,
                    "shaft_kw": m.shaft_power.in_kilo_watts,
                    "starter_type": m.starter_type,
                    "start_kva": (
                        None if m.start_kva is None else m.start_kva.in_kilovolt_amperes
                    ),
                    "life_safety": m.life_safety,
                }
                for m in genset_start_motors(elec_proj, sys=sys_res)
            ],
            "unforced_sizing": {
                "rating_kva": unforced.rating_kva.in_kilovolt_amperes,
                "units": unforced.units,
                "backup_kva": unforced.backup_kva.in_kilovolt_amperes,
                "fuel_lph": unforced.fuel_lph,
                "day_tank_l": unforced.day_tank_l,
                "runtime_hours": unforced.runtime_hours,
            },
            "one_line_sizing": None
            if g_sizing is None
            else {
                "rating_kva": g_sizing.rating_kva.in_kilovolt_amperes,
                "units": g_sizing.units,
                "governing": (
                    None if g_sizing.governing is None else g_sizing.governing.name
                ),
                "floors_kva": None
                if g_sizing.floors_kva is None
                else {
                    "running": g_sizing.floors_kva.running,
                    "start": g_sizing.floors_kva.start,
                    "ads": g_sizing.floors_kva.ads,
                },
            },
            "genset_start": None
            if gs is None
            else {
                "genset_kva": gs.genset_kva.in_kilovolt_amperes,
                "limiting_motor_name": gs.limiting_motor_name,
                "starting_kva": gs.starting_kva.in_kilovolt_amperes,
                "estimated_dip_pct": gs.estimated_dip_pct,
                "acceptable": gs.acceptable,
                "recommended_min_genset_kva": gs.recommended_min_genset_kva.in_kilovolt_amperes,
            },
            "step_load": None
            if sl is None
            else {
                "step_kw": sl.step_kw,
                "rated_kw": sl.rated_kw,
                "allowable_kw": sl.allowable_kw,
                "exceeded": sl.exceeded,
            },
            "genset_ads_failed_circuit_ids": sorted(adv.genset_ads_failed_circuit_ids),
        }

    mv_prot = (
        mv_transformer_protection(supply.transformer_kva, units=supply.units)
        if supply.lv_or_mv == SupplyLevel.mv and supply.transformer_kva is not None
        else None
    )
    mv_protection_json = (
        None
        if mv_prot is None
        else {
            "kva": mv_prot.kva,
            "units": mv_prot.units,
            "flc_a": mv_prot.flc_a,
            "fused": mv_prot.fused,
            "fuse_a": mv_prot.fuse_a,
            "ct_primary_a": mv_prot.ct_primary_a,
            "device": mv_prot.device,
        }
    )

    elec_dict = {
        "panel_order": list(sys_res.order),
        "panels": panels_json,
        "circuits": {k: circuits_json[k] for k in sorted(circuits_json.keys())},
        "feeders": {k: feeders_json[k] for k in sorted(feeders_json.keys())},
        "supply_study": supply_study_json,
        "genset": genset_json,
        "mv_protection": mv_protection_json,
        "electrical_bom": [
            {
                "description": l.description,
                "category": l.category.name,
                "sku": l.sku,
                "price_key": l.price_key,
                "qty": l.qty,
                "runs": l.runs,
                "breaking_capacity_short": l.breaking_capacity_short,
                "device_substituted": l.device_substituted,
            }
            for l in adv.bom.lines
        ],
        "warnings": [
            {
                "code": w.code,
                "severity": w.severity.name,
                "panel_id": w.panel_id,
                "circuit_id": w.circuit_id,
                "message": w.message,
            }
            for w in all_warnings
        ],
    }

    return raw_panels, all_warnings, unfed, placement, has_panels, elec_dict


@dual_kwargs
def solve_project(
    doc: ProjectDocument | Mapping[str, Any],
    *,
    locale: str = "en",
) -> MepSolveResult:
    """Solve a complete ProjectDocument (M + P + Fire + HVAC + BOM + E + Issues)."""
    if isinstance(doc, Mapping):
        doc = ProjectDocument.from_json(doc)

    drawn_net = doc.network
    building = doc.building
    mounting = doc.mounting
    calibrations = doc.calibrations
    settings = doc.settings
    rooms = doc.rooms
    doc_control = settings.document_control

    occupancy = settings.occupancy
    feed_strategy = FeedStrategy.upfeed if settings.upfeed else FeedStrategy.downfeed
    duct_shape = settings.duct_shape
    duct_method = settings.duct_method
    drainage_slope = settings.drainage_slope
    rainfall_intensity = settings.rainfall_mm_per_hr
    runoff_c = settings.runoff_coefficient_storm
    fire_hazard = settings.fire_hazard
    mains_head_m = settings.mains_head_m
    population = settings.population
    demand_per_person = (
        settings.demand_per_person_l
        if settings.demand_per_person_l is not None
        else daily_demand_per_person_default(occupancy)
    )
    daily_demand_l = daily_demand_litres(population, demand_per_person)
    ground_days = settings.ground_storage_days
    roof_fraction = settings.roof_storage_fraction
    hw_flow_temp_c = settings.hot_water_flow_temp_c
    hw_delta_t_k = settings.hot_water_delta_t_k
    cooling_load_method = (
        CoolingLoadMethod.detailed
        if settings.cooling_load_method == "detailed"
        else CoolingLoadMethod.simple
    )
    per_head_k_factor = k_default_pendent_k_factor
    library_by_id: dict[str, CustomFixture] = {f.id: f for f in settings.fixture_library}

    def custom_for(n: NetNode) -> CustomFixture | None:
        return library_by_id.get(n.custom_fixture_id) if n.custom_fixture_id else None

    bundle = get_standards_bundle(getattr(settings, "standards_profile", "sni_puil"))
    profile = bundle.plumbing
    vent_profile = bundle.ventilation

    # ── 1. Auto Tank Capacities (`autoTankCapacitiesProvider` + `sizingNetworkProvider`)
    auto_tanks: dict[str, AutoTankCapacity] = {}
    if daily_demand_l is not None:
        fire_nodes_drawn: set[str] = set()
        cold_nodes_drawn: set[str] = set()
        for e in drawn_net.edges:
            if e.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler):
                fire_nodes_drawn.add(e.from_id)
                fire_nodes_drawn.add(e.to_id)
            elif e.service == ServiceType.coldWater:
                cold_nodes_drawn.add(e.from_id)
                cold_nodes_drawn.add(e.to_id)
        needs_auto = any(
            n.component in (NodeComponent.roofTank, NodeComponent.groundTank)
            and n.id in cold_nodes_drawn
            and n.id not in fire_nodes_drawn
            and (n.tank_capacity_litres or 0.0) <= 0.0
            for n in drawn_net.nodes
        )
        if needs_auto:
            water_only = Network(
                nodes=drawn_net.nodes,
                edges=[
                    e
                    for e in drawn_net.edges
                    if e.service in (ServiceType.coldWater, ServiceType.hotWater)
                ],
            )
            w_fu: dict[str, float] = {}
            w_legs: set[str] = set()
            w_node_fu = {
                n.id: (
                    cf.supply_units
                    if (cf := custom_for(n)) is not None
                    else profile.fixture_unit_load(n.fixture, occupancy=occupancy)
                )
                for n in water_only.nodes
                if custom_for(n) is not None or n.fixture is not None
            }
            w_sz = auto_size_network(
                water_only,
                SizingContext(max_supply_velocity=profile.max_supply_velocity.value),
                leaf_demand=k_default_leaf_demand,
                leaf_fixture_units=k_default_leaf_fixture_units,
                node_fixture_units=w_node_fu,
                building=building,
                calibration_by_sheet=calibrations,
                mounting=mounting,
                fixture_units_out=w_fu,
                parallel_leg_edge_ids_out=w_legs,
                profile=profile,
            )
            auto_tanks = auto_tank_capacities(
                net=water_only,
                edge_units=w_fu,
                flow_from_of=lambda eid: w_sz[eid].flow_from_id if eid in w_sz else None,
                daily_litres=daily_demand_l,
                ground_days=ground_days,
                roof_fraction=roof_fraction,
                exclude_edge_ids=w_legs,
            )

    net = (
        drawn_net
        if not auto_tanks
        else Network(
            nodes=[
                n.copy_with(
                    tank_capacity_litres=auto_tanks[n.id].litres,
                    tank_capacity_auto=True,
                )
                if n.id in auto_tanks
                else n
                for n in drawn_net.nodes
            ],
            edges=drawn_net.edges,
        )
    )

    def length_of(e: NetEdge) -> float:
        return edge_length(
            e,
            net,
            calibration_by_sheet=calibrations,
            building=building,
            mounting=mounting,
        ).meters

    def elev_of(n: NetNode) -> float:
        return node_elevation(n, building, mounting).meters

    # ── 2. Sprinkler / Standpipe Basis + Main Sizing Detail ─────────────────
    sprinkler_design = design_sprinkler_system(hazard=fire_hazard)
    sprinkler_remote = remote_area_hydraulics(
        design=sprinkler_design, k_factor=per_head_k_factor
    )
    standpipe_advisory = design_standpipe(
        risers=drawn_standpipe_riser_count(net),
        building_height=standpipe_static_lift(building),
    )

    sizing_ctx = SizingContext(
        duct_shape=duct_shape,
        duct_method=duct_method,
        drainage_slope=drainage_slope,
        max_supply_velocity=profile.max_supply_velocity.value,
    )

    edge_fixture_units: dict[str, float] = {}
    parallel_legs: set[str] = set()
    check_valve_feeds_ring: set[str] = set()
    check_valve_ambiguous: dict[str, CheckValveAmbiguity] = {}
    check_valve_against_pump: set[str] = set()
    mover_against_balance: set[str] = set()
    disagreeing_set_movers: set[str] = set()

    if net.edges:
        node_fixture_units = {
            n.id: (
                cf.supply_units
                if (cf := custom_for(n)) is not None
                else profile.fixture_unit_load(n.fixture, occupancy=occupancy)
            )
            for n in net.nodes
            if custom_for(n) is not None or n.fixture is not None
        }
        node_flow_demand: dict[str, FlowRate] = {}
        for n in net.nodes:
            if n.airflow is not None:
                node_flow_demand[n.id] = n.airflow
            elif n.roof_area_m2 is not None:
                node_flow_demand[n.id] = rainwater_design_flow(
                    intensity_mm_per_hr=rainfall_intensity,
                    roof_area_m2=n.roof_area_m2,
                    runoff_coefficient=runoff_c,
                )
        node_drainage_units = {
            n.id: (
                cf.drainage_units
                if (cf := custom_for(n)) is not None
                else (
                    profile.drainage_fixture_unit(n.fixture, occupancy=occupancy)
                    if hasattr(profile, "drainage_fixture_unit")
                    else drainage_fixture_unit(n.fixture)
                )
            )
            for n in net.nodes
            if custom_for(n) is not None or n.fixture is not None
        }
        flush_valve_node_ids = {
            n.id
            for n in net.nodes
            if is_flush_valve_fixture(n.fixture)
            or ((cf := custom_for(n)) is not None and cf.is_flush_valve)
        }
        flush_system = (
            FlushSystem.flushValve if flush_valve_node_ids else FlushSystem.flushTank
        )
        water_closet_node_ids = {
            n.id
            for n in net.nodes
            if (cf := custom_for(n)) is not None and cf.is_water_closet
        }
        leaf_demand = {
            **k_default_leaf_demand,
            ServiceType.rainwater: rainwater_design_flow(
                intensity_mm_per_hr=rainfall_intensity,
                roof_area_m2=k_default_roof_area_per_outlet,
                runoff_coefficient=runoff_c,
            ),
            ServiceType.fireSprinkler: sprinkler_remote.remote_head_flow,
        }
        size_overrides = {
            e.id: e.size_override for e in net.edges if e.size_override is not None
        }

        def _run_auto_size(jockey_flows: Mapping[str, FlowRate]) -> dict[str, EdgeSizing]:
            edge_fixture_units.clear()
            parallel_legs.clear()
            check_valve_feeds_ring.clear()
            check_valve_ambiguous.clear()
            check_valve_against_pump.clear()
            mover_against_balance.clear()
            disagreeing_set_movers.clear()
            return auto_size_network(
                net,
                sizing_ctx,
                leaf_demand=leaf_demand,
                leaf_fixture_units=k_default_leaf_fixture_units,
                node_fixture_units=node_fixture_units,
                node_drainage_units=node_drainage_units,
                node_flow_demand=node_flow_demand,
                size_overrides=size_overrides,
                sprinkler_demand_cap=sprinkler_remote.remote_area_demand,
                hydrant_design_flow=standpipe_advisory.required_flow,
                flush_system=flush_system,
                flush_valve_node_ids=flush_valve_node_ids,
                building=building,
                calibration_by_sheet=calibrations,
                mounting=mounting,
                water_closet_node_ids=water_closet_node_ids,
                fixture_units_out=edge_fixture_units,
                parallel_leg_edge_ids_out=parallel_legs,
                check_valve_feeds_ring_out=check_valve_feeds_ring,
                check_valve_ambiguous_out=check_valve_ambiguous,
                check_valve_against_pump_out=check_valve_against_pump,
                mover_against_balance_out=mover_against_balance,
                disagreeing_set_movers_out=disagreeing_set_movers,
                jockey_leg_flows=jockey_flows,
                profile=profile,
            )

        sizing = _run_auto_size({})
        jockey_flows, assumed_jockeys = _jockey_leg_flows(
            net,
            sizing,
            set(parallel_legs),
            sprinkler_remote.remote_area_demand,
            elevation_of=elev_of,
        )
        if jockey_flows:
            sizing = _run_auto_size(jockey_flows)

        sizing = _resize_drawn_recirc_loops(
            net,
            sizing,
            sizing_ctx,
            size_overrides=size_overrides,
            length_of=length_of,
            flow_temp_c=hw_flow_temp_c,
            delta_t_k=hw_delta_t_k,
        )
        feed_enl = enlarge_combined_sprinkler_feed_mains(
            net=net,
            sizing=sizing,
            remote=sprinkler_remote,
            building=building,
            length_of=length_of,
            parallel_leg_edge_ids=set(parallel_legs),
            overridden=set(size_overrides.keys()),
        )
        sizing = feed_enl.sizing
        sprinkler_feed_enlarged_ids = set(feed_enl.enlarged)
        for eid in check_valve_against_pump:
            check_valve_ambiguous[eid] = CheckValveAmbiguity.balanceAgainstPump
    else:
        sizing = {}
        flush_valve_node_ids = set()
        flush_system = FlushSystem.flushTank
        assumed_jockeys = set()
        sprinkler_feed_enlarged_ids = set()

    edge_lengths_m = {e.id: length_of(e) for e in sorted(net.edges, key=lambda x: x.id)}
    edge_fixture_units_sorted = {
        k: edge_fixture_units[k] for k in sorted(edge_fixture_units.keys())
    }
    node_elevations_m = {
        n.id: {
            "floor_index": n.floor_index,
            "role": n.role.value,
            "component": None if n.component is None else n.component.value,
            "fixture": None if n.fixture is None else n.fixture.value,
            "raw_m": elev_of(n),
            "displayed_m": displayed_node_elevation(net, n, building, mounting).meters,
        }
        for n in sorted(net.nodes, key=lambda x: x.id)
    }

    # ── 3. Water Supply Solves, Movers, Transfer, Mains, Zones ──────────────
    target_res = _target_residual()
    prv_sp = _prv_setpoint(profile=profile)
    supply_edges = _supply_edges(net)
    supply_flows = _supply_flows(supply_edges, sizing)

    def _hw_field(
        residual: Mapping[str, Pressure],
        no_flow: Mapping[str, Pressure],
        *,
        exclude_shortfall_heater_ids: set[str] | frozenset[str] = frozenset(),
    ):
        return solve_hot_water_from_heaters(
            net=net,
            cold_residual=residual,
            cold_no_flow=no_flow,
            sizing=sizing,
            calibration_by_sheet=calibrations,
            building=building,
            target_residual=target_res,
            mounting=mounting,
            prv_setpoint=prv_sp,
            exclude_shortfall_heater_ids=exclude_shortfall_heater_ids,
        )

    def _cold_upfeed(
        source: str,
        *,
        mover_heads: Mapping[str, Head] | None = None,
    ) -> PressureSolution:
        return solve_pressurized(
            net=net,
            service=k_supply_service,
            source_id=source,
            edge_flows=supply_flows,
            sizing=sizing,
            calibration_by_sheet=calibrations,
            building=building,
            target_residual=target_res,
            mounting=mounting,
            prv_setpoint=prv_sp,
            source_elevation=assumed_pump_source_elevation(net.node_by_id(source), building),
            mover_heads=mover_heads,
        )

    def _supply_components() -> list[tuple[set[str], list[NetEdge]]]:
        adj: dict[str, list[NetEdge]] = {}
        for e in supply_edges:
            adj.setdefault(e.from_id, []).append(e)
            adj.setdefault(e.to_id, []).append(e)
        seen: set[str] = set()
        out: list[tuple[set[str], list[NetEdge]]] = []
        for start in sorted(adj.keys()):
            if start in seen:
                continue
            seen.add(start)
            comp = {start}
            comp_edges: set[NetEdge] = set()
            stack = [start]
            while stack:
                nid = stack.pop()
                for e in adj.get(nid, ()):
                    comp_edges.add(e)
                    o = e.to_id if e.from_id == nid else e.from_id
                    if o not in seen:
                        seen.add(o)
                        comp.add(o)
                        stack.append(o)
            out.append((comp, list(comp_edges)))
        return out

    # Downfeed tank elevation & gravity drawn
    primary_down_tank = (
        _pick_source(net, supply_edges, building, prefer_highest=True, mounting=mounting)
        if supply_edges
        else None
    )
    downfeed_tank_elevation: Length | None = None
    if feed_strategy == FeedStrategy.downfeed:
        if not supply_edges:
            downfeed_tank_elevation = building.roof_elevation
        else:
            tn = net.node_by_id(primary_down_tank) if primary_down_tank is not None else None
            if tn is None:
                downfeed_tank_elevation = building.roof_elevation
            else:
                te = node_elevation(tn, building, mounting)
                top_fix = building.fixture_elevation_of(
                    building.level_count - 1, mounting
                )
                rk = downfeed_source_rank(tn, hot_water_node_ids_of(net))
                if rk == 0 or (tn.role == NodeRole.plant and rk == 1 and te.meters > top_fix.meters):
                    downfeed_tank_elevation = te

    gravity_downfeed_drawn = (
        feed_strategy == FeedStrategy.downfeed
        and bool(supply_edges)
        and primary_down_tank is not None
        and net.node_by_id(primary_down_tank) is not None
        and downfeed_tank_elevation is not None
    )

    # Extra downfeed tanks & extra supply sources
    extra_downfeed_tanks: list[tuple[str, set[str]]] = []
    if feed_strategy == FeedStrategy.downfeed:
        for comp_nodes, comp_edges in _supply_components():
            if primary_down_tank is not None and primary_down_tank in comp_nodes:
                continue
            t = _pick_source(
                net, comp_edges, building, prefer_highest=True, mounting=mounting
            )
            if t is not None and (
                (nn := net.node_by_id(t)) is not None
                and nn.component == NodeComponent.roofTank
            ):
                extra_downfeed_tanks.append((t, comp_nodes))
        extra_downfeed_tanks.sort(key=lambda x: x[0])

    primary_active = (
        _pick_source(
            net,
            supply_edges,
            building,
            prefer_highest=(feed_strategy != FeedStrategy.upfeed),
            mounting=mounting,
        )
        if supply_edges
        else None
    )
    skip_tanks = {t for t, _ in extra_downfeed_tanks}
    extra_supply_sources: list[tuple[str, set[str]]] = []
    if supply_edges:
        for comp_nodes, comp_edges in _supply_components():
            if primary_active is not None and primary_active in comp_nodes:
                continue
            if any(nid in skip_tanks for nid in comp_nodes):
                continue
            src = _pick_source(
                net, comp_edges, building, prefer_highest=False, mounting=mounting
            )
            if src is None:
                continue
            nn = net.node_by_id(src)
            if nn is None:
                continue
            deg = sum(1 for e in comp_edges if e.from_id == src or e.to_id == src)
            is_src = (
                nn.role == NodeRole.plant
                or nn.component == NodeComponent.waterMeter
                or (deg == 1 and nn.role != NodeRole.fixture and nn.component is None)
            )
            if is_src:
                extra_supply_sources.append((src, comp_nodes))
        extra_supply_sources.sort(key=lambda x: x[0])

    def _extra_supply_field(
        mover_heads: Mapping[str, Head], *, unboosted: bool = False
    ) -> tuple[dict[str, Pressure], dict[str, Pressure], set[str]]:
        res_m: dict[str, Pressure] = {}
        nf_m: dict[str, Pressure] = {}
        del_s: set[str] = set()
        for src, comp_nodes in extra_supply_sources:
            own_heads = (
                {}
                if unboosted
                else {k: v for k, v in mover_heads.items() if k in comp_nodes}
            )
            cold = _cold_upfeed(src, mover_heads=own_heads)
            held_heaters = set(
                prv_held_nodes(net, service=k_supply_service, source_id=src).held_by.keys()
            )
            hot = _hw_field(
                cold.residual_pressure,
                cold.no_flow_static_pressure,
                exclude_shortfall_heater_ids=held_heaters,
            )
            if not own_heads and hot.shortfall.meters > 1e-9:
                raised = Head(cold.required_pump_head.meters + hot.shortfall.meters)
                cold_r = _cold_upfeed(src, mover_heads={src: raised})
                sol = merge_hot_water_field(
                    cold_r,
                    _hw_field(
                        cold_r.residual_pressure,
                        cold_r.no_flow_static_pressure,
                        exclude_shortfall_heater_ids=held_heaters,
                    ),
                    target_residual=target_res,
                    required_pump_head=raised,
                    hot_governs=True,
                )
            else:
                sol = merge_hot_water_field(cold, hot, target_residual=target_res)
            shift = pressure_from_head(sol.required_pump_head).pascals if unboosted else 0.0
            for k, v in sol.residual_pressure.items():
                res_m[k] = Pressure(v.pascals - shift)
            for k, v in sol.no_flow_static_pressure.items():
                nf_m[k] = Pressure(v.pascals - shift)
            del_s |= sol.delivery_node_ids
        return res_m, nf_m, del_s

    def _downfeed_from(
        tank: str, *, mover_heads: Mapping[str, Head] | None = None
    ) -> DownfeedSolution:
        cold = solve_downfeed(
            net=net,
            service=k_supply_service,
            tank_id=tank,
            edge_flows=supply_flows,
            sizing=sizing,
            calibration_by_sheet=calibrations,
            building=building,
            target_residual=target_res,
            mounting=mounting,
            prv_setpoint=prv_sp,
            mover_heads=mover_heads,
        )
        return merge_hot_water_downfeed(
            cold,
            _hw_field(cold.residual_pressure, cold.no_flow_static_pressure),
            target_residual=target_res,
        )

    def _merge_downfeed_tanks(
        base: DownfeedSolution, extras: Sequence[DownfeedSolution]
    ) -> DownfeedSolution:
        if not extras:
            return base
        res_m = dict(base.residual_pressure)
        nf_m = dict(base.no_flow_static_pressure)
        del_s = set(base.delivery_node_ids)
        crit = base.critical_node_id
        min_pa = base.min_residual.pascals
        booster = base.booster_head_required.meters
        for x in extras:
            res_m.update(x.residual_pressure)
            nf_m.update(x.no_flow_static_pressure)
            del_s |= x.delivery_node_ids
            if x.min_residual.pascals < min_pa - 1e-9:
                min_pa = x.min_residual.pascals
                crit = x.critical_node_id
            if x.booster_head_required.meters > booster:
                booster = x.booster_head_required.meters
        return DownfeedSolution(
            residual_pressure=res_m,
            critical_node_id=crit,
            min_residual=Pressure(min_pa),
            booster_head_required=Head(booster),
            target_held_by_design=base.target_held_by_design,
            no_flow_static_pressure=nf_m,
            delivery_node_ids=del_s,
        )

    # Upfeed basis (`solveProvider`)
    upfeed_basis: PressureSolution | None = None
    if feed_strategy == FeedStrategy.upfeed and supply_edges:
        src = _pick_source(
            net, supply_edges, building, prefer_highest=False, mounting=mounting
        )
        if src is not None:
            cold = _cold_upfeed(src)
            held_heaters = set(
                prv_held_nodes(net, service=k_supply_service, source_id=src).held_by.keys()
            )
            hot = _hw_field(
                cold.residual_pressure,
                cold.no_flow_static_pressure,
                exclude_shortfall_heater_ids=held_heaters,
            )
            if hot.is_empty:
                upfeed_basis = cold
            elif hot.shortfall.meters <= 1e-9:
                upfeed_basis = merge_hot_water_field(cold, hot, target_residual=target_res)
            else:
                raised = Head(cold.required_pump_head.meters + hot.shortfall.meters)
                cold_r = _cold_upfeed(src, mover_heads={src: raised})
                hot_r = _hw_field(
                    cold_r.residual_pressure,
                    cold_r.no_flow_static_pressure,
                    exclude_shortfall_heater_ids=held_heaters,
                )
                upfeed_basis = merge_hot_water_field(
                    cold_r,
                    hot_r,
                    target_residual=target_res,
                    required_pump_head=raised,
                    hot_governs=True,
                )

    # Downfeed unboosted (`downfeedProvider`)
    downfeed_unboosted: DownfeedSolution | None = None
    if feed_strategy == FeedStrategy.downfeed and supply_edges and primary_down_tank is not None:
        base_down = _downfeed_from(primary_down_tank)
        downfeed_unboosted = _merge_downfeed_tanks(
            base_down, [_downfeed_from(t) for t, _ in extra_downfeed_tanks]
        )

    # Supply peak flow (`supplyPeakFlowProvider`)
    supply_peak_flow: FlowRate | None = None
    if upfeed_basis is not None:
        peak_q = 0.0
        trunk_edge: NetEdge | None = None
        for e in supply_edges:
            sz = sizing.get(e.id)
            if sz is not None and sz.flow.cubic_meters_per_second > peak_q:
                peak_q = sz.flow.cubic_meters_per_second
                trunk_edge = e
        if peak_q > 0.0 and trunk_edge is not None:
            flow = FlowRate(peak_q)
            s_roots = service_component_roots(
                net,
                k_supply_service,
                demand_node_ids={n.id for n in net.nodes if n.role == NodeRole.fixture},
            )
            rt = s_roots.get(trunk_edge.from_id)
            if rt is not None:
                delivered = source_delivered_flow(
                    net,
                    sizing,
                    k_supply_service,
                    rt,
                    edge_fixture_units=edge_fixture_units,
                    flush_system=flush_system_for_root(
                        net, k_supply_service, rt, flush_valve_node_ids
                    ),
                    exclude_edge_ids=parallel_legs,
                    profile=profile,
                )
                if delivered.cubic_meters_per_second > flow.cubic_meters_per_second:
                    flow = delivered
            supply_peak_flow = flow

    # Supply movers + duties (`_supplyMoversProvider`, `supplyMoverDutiesProvider`)
    def _root_flow_of(root: str) -> FlowRate:
        d = source_delivered_flow(
            net,
            sizing,
            k_supply_service,
            root,
            edge_fixture_units=edge_fixture_units,
            flush_system=flush_system_for_root(
                net, k_supply_service, root, flush_valve_node_ids
            ),
            exclude_edge_ids=parallel_legs,
            profile=profile,
        )
        if d.cubic_meters_per_second > 0.0:
            return d
        return supply_peak_flow if supply_peak_flow is not None else FlowRate(0.0)

    movers = supply_movers(
        net,
        sizing,
        exclude_edge_ids=parallel_legs,
        root_flow_of=_root_flow_of,
    )
    transfer_pump_ids = {m.node_id for m in movers if m.transfer}
    supply_mover_duties: dict[str, PumpDuty] = {}
    if movers:
        held_src = (
            _pick_source(
                net,
                supply_edges,
                building,
                prefer_highest=(upfeed_basis is None),
                mounting=mounting,
            )
            if supply_edges
            else None
        )
        held = (
            prv_held_nodes(net, service=k_supply_service, source_id=held_src)
            if held_src is not None
            else None
        )
        held_by: dict[str, str] = dict(held.held_by) if held is not None else {}
        if held_by:
            for hk, hnodes in hot_water_heaters(net).items():
                pv = held_by.get(hk)
                if pv is None:
                    continue
                for hn in hnodes:
                    held_by.setdefault(hn, pv)

        unboosted: dict[str, Pressure] | None = None
        if upfeed_basis is not None:
            ph = pressure_from_head(upfeed_basis.required_pump_head).pascals
            unboosted = {
                k: Pressure(v.pascals - ph)
                for k, v in upfeed_basis.residual_pressure.items()
            }
        elif downfeed_unboosted is not None:
            unboosted = dict(downfeed_unboosted.residual_pressure)

        ex_res, _, _ = _extra_supply_field({}, unboosted=True)
        if ex_res:
            unboosted = {**ex_res, **(unboosted or {})}

        if unboosted is not None:
            prv_inlets = (
                {}
                if held is None
                else prv_inlet_owed_pressure(
                    net=net,
                    service=k_supply_service,
                    held=held,
                    sizing=sizing,
                    setpoint=prv_sp,
                    calibration_by_sheet=calibrations,
                    building=building,
                    mounting=mounting,
                )
            )
            heads = _series_mover_heads(
                net=net,
                movers=movers,
                residual=unboosted,
                target=target_res,
                sizing=sizing,
                prv_held_by=held_by,
                prv_inlets=prv_inlets,
            )
            for m in movers:
                h = heads.get(m.node_id)
                if h is not None and h.meters > 0.0:
                    supply_mover_duties[m.node_id] = size_pump(flow=m.flow, head=h)

        for m in movers:
            if not m.transfer:
                continue
            h = _transfer_pump_head(
                net=net,
                sizing=sizing,
                mover=m,
                flow=m.flow,
                length_of=length_of,
                elevation_of=elev_of,
                profile=profile,
            )
            if h is not None and h.meters > 0.0:
                supply_mover_duties[m.node_id] = size_pump(flow=m.flow, head=h)

    # Primary supply pump (`pumpDutyProvider`, `primarySupplyPumpNodeProvider`)
    primary_supply_pump_node_id: str | None = None
    pump_duty: PumpDuty | None = None
    best_mid: str | None = None
    for mid, mduty in supply_mover_duties.items():
        if mid in transfer_pump_ids:
            continue
        if best_mid is None:
            best_mid = mid
            continue
        cur_best = supply_mover_duties[best_mid]
        if mduty.flow.cubic_meters_per_second > cur_best.flow.cubic_meters_per_second + 1e-15 or (
            abs(mduty.flow.cubic_meters_per_second - cur_best.flow.cubic_meters_per_second)
            <= 1e-15
            and mid < best_mid
        ):
            best_mid = mid
    if best_mid is not None:
        primary_supply_pump_node_id = best_mid
        pump_duty = supply_mover_duties[best_mid]
    else:
        booster = _inline_supply_booster(net, sizing, exclude_edge_ids=parallel_legs)
        if booster is not None:
            b_nid, b_flow, b_in_eid = booster
            unboosted_res: dict[str, Pressure] | None = None
            if upfeed_basis is not None:
                ph = pressure_from_head(upfeed_basis.required_pump_head).pascals
                unboosted_res = {
                    k: Pressure(v.pascals - ph)
                    for k, v in upfeed_basis.residual_pressure.items()
                }
            elif downfeed_unboosted is not None:
                unboosted_res = downfeed_unboosted.residual_pressure
            if unboosted_res is not None:
                served = booster_served_nodes(
                    net,
                    b_nid,
                    b_in_eid,
                    sizing=sizing,
                    exclude_edge_ids=parallel_legs,
                )
                deliv = _supply_delivery_nodes(net, served, sizing)
                worst_pa = float("-inf")
                for nid in deliv:
                    r = unboosted_res.get(nid)
                    if r is not None:
                        val = target_res.pascals - r.pascals
                        if val > worst_pa:
                            worst_pa = val
                b_head = Head(0.0) if worst_pa == float("-inf") else head_from_pressure(Pressure(worst_pa))
                if b_head.meters > 0.0:
                    pump_duty = size_pump(flow=b_flow, head=b_head)
        elif upfeed_basis is not None and supply_peak_flow is not None:
            pump_duty = size_pump(
                flow=supply_peak_flow, head=upfeed_basis.required_pump_head
            )

    # Transfer side field + mains feed field + delivered fields
    transfer_side_field: dict[str, tuple[Pressure, Pressure]] = {}
    if movers:
        raw_tf: dict[str, tuple[float, float]] = {}
        outlet_of: dict[str, tuple[float, float]] = {}
        for m in movers:
            if not m.transfer:
                continue
            d = supply_mover_duties.get(m.node_id)
            if d is None:
                continue
            f_map: dict[str, tuple[float, float]] = {}
            _transfer_pump_head(
                net=net,
                sizing=sizing,
                mover=m,
                flow=m.flow,
                length_of=length_of,
                elevation_of=elev_of,
                field_out=f_map,
                developed_head_m=d.head.meters,
                profile=profile,
            )
            raw_tf.update(f_map)
            if m.node_id in f_map:
                outlet_of[m.node_id] = f_map[m.node_id]
        if raw_tf:
            for e in net.edges:
                if e.id not in parallel_legs:
                    continue
                for nid in (e.from_id, e.to_id):
                    nn = net.node_by_id(nid)
                    if nn is None or nid in raw_tf:
                        continue
                    if nn.component not in (NodeComponent.pump, NodeComponent.boosterSet):
                        continue
                    nb = neighbours_through_bends(net, nid)
                    for o_id, o_val in outlet_of.items():
                        onb = neighbours_through_bends(net, o_id)
                        if nb & onb:
                            raw_tf[nid] = o_val
                            break
            transfer_side_field = {
                k: (pressure_from_head(Head(v[0])), pressure_from_head(Head(v[1])))
                for k, v in raw_tf.items()
            }

    meter_feeds = meter_feeds_to_ground_tanks(net)
    mains_pressure_checks: list[MainsPressureCheck] = []
    mains_feed_field: dict[str, tuple[Pressure, Pressure]] = {}
    if meter_feeds:
        avail_head = Head(mains_head_m)
        for mf in meter_feeds:
            chk = mains_pressure_check(
                net=net,
                feed=mf,
                sized=sizing,
                available=avail_head,
                length_of=length_of,
                elevation_of=elev_of,
            )
            if chk is not None:
                mains_pressure_checks.append(chk)
            heads_list = mains_feed_heads(
                net=net,
                feed=mf,
                sized=sizing,
                available=avail_head,
                length_of=length_of,
                elevation_of=elev_of,
            )
            if heads_list is not None:
                for h in heads_list:
                    mains_feed_field[h.node_id] = (
                        pressure_from_head(h.flowing),
                        pressure_from_head(h.no_flow),
                    )

    combined_mains_overlay = {**transfer_side_field, **mains_feed_field}

    def _apply_mains_overlay(
        res_map: Mapping[str, Pressure],
        deliv: set[str],
    ) -> dict[str, tuple[Pressure, Pressure]]:
        if not combined_mains_overlay:
            return {}
        return {
            k: v
            for k, v in combined_mains_overlay.items()
            if k in res_map and k not in deliv
        }

    non_transfer_mover_heads = {
        k: v.head
        for k, v in supply_mover_duties.items()
        if k not in transfer_pump_ids and v.head.meters > 0.0
    }

    # Upfeed delivered
    upfeed_delivered: PressureSolution | None = None
    if upfeed_basis is not None:
        ex_r, ex_nf, ex_d = _extra_supply_field(non_transfer_mover_heads)
        if not non_transfer_mover_heads:
            pump_side_up = (
                upfeed_basis
                if not ex_r
                else PressureSolution(
                    residual_pressure={**ex_r, **upfeed_basis.residual_pressure},
                    required_pump_head=upfeed_basis.required_pump_head,
                    critical_node_id=upfeed_basis.critical_node_id,
                    target_held_by_design=upfeed_basis.target_held_by_design,
                    no_flow_static_pressure={
                        **ex_nf,
                        **upfeed_basis.no_flow_static_pressure,
                    },
                    delivery_node_ids=upfeed_basis.delivery_node_ids | ex_d,
                )
            )
        else:
            src = _pick_source(
                net, supply_edges, building, prefer_highest=False, mounting=mounting
            )
            if src is None:
                pump_side_up = upfeed_basis
            else:
                cold_d = _cold_upfeed(src, mover_heads=non_transfer_mover_heads)
                merged = merge_hot_water_field(
                    cold_d,
                    _hw_field(cold_d.residual_pressure, cold_d.no_flow_static_pressure),
                    target_residual=target_res,
                )
                pump_side_up = (
                    merged
                    if not ex_r
                    else PressureSolution(
                        residual_pressure={**ex_r, **merged.residual_pressure},
                        required_pump_head=merged.required_pump_head,
                        critical_node_id=merged.critical_node_id,
                        target_held_by_design=merged.target_held_by_design,
                        no_flow_static_pressure={
                            **ex_nf,
                            **merged.no_flow_static_pressure,
                        },
                        delivery_node_ids=merged.delivery_node_ids | ex_d,
                    )
                )
        overlay = _apply_mains_overlay(
            pump_side_up.residual_pressure, pump_side_up.delivery_node_ids
        )
        if overlay:
            upfeed_delivered = PressureSolution(
                residual_pressure={
                    **pump_side_up.residual_pressure,
                    **{k: v[0] for k, v in overlay.items()},
                },
                required_pump_head=pump_side_up.required_pump_head,
                critical_node_id=pump_side_up.critical_node_id,
                target_held_by_design=pump_side_up.target_held_by_design,
                no_flow_static_pressure={
                    **pump_side_up.no_flow_static_pressure,
                    **{k: v[1] for k, v in overlay.items()},
                },
                delivery_node_ids=pump_side_up.delivery_node_ids,
            )
        else:
            upfeed_delivered = pump_side_up

    # Downfeed delivered
    downfeed_delivered: DownfeedSolution | None = None
    if downfeed_unboosted is not None:
        ex_r, ex_nf, ex_d = _extra_supply_field(non_transfer_mover_heads)

        def _with_extra_down(base: DownfeedSolution) -> DownfeedSolution:
            if not ex_r:
                return base
            crit = base.critical_node_id
            min_pa = base.min_residual.pascals
            for nid in sorted(ex_d):
                rv = ex_r.get(nid)
                if rv is not None and rv.pascals < min_pa - 1e-9:
                    min_pa = rv.pascals
                    crit = nid
            return DownfeedSolution(
                residual_pressure={**ex_r, **base.residual_pressure},
                critical_node_id=crit,
                min_residual=Pressure(min_pa),
                booster_head_required=base.booster_head_required,
                target_held_by_design=base.target_held_by_design,
                no_flow_static_pressure={**ex_nf, **base.no_flow_static_pressure},
                delivery_node_ids=base.delivery_node_ids | ex_d,
            )

        if not non_transfer_mover_heads or primary_down_tank is None:
            pump_side_down = _with_extra_down(downfeed_unboosted)
        else:
            main_del = _downfeed_from(
                primary_down_tank, mover_heads=non_transfer_mover_heads
            )
            others = [
                _downfeed_from(
                    t,
                    mover_heads={
                        k: v for k, v in non_transfer_mover_heads.items() if k in t_nodes
                    },
                )
                for t, t_nodes in extra_downfeed_tanks
            ]
            pump_side_down = _with_extra_down(_merge_downfeed_tanks(main_del, others))

        overlay = _apply_mains_overlay(
            pump_side_down.residual_pressure, pump_side_down.delivery_node_ids
        )
        if overlay:
            downfeed_delivered = DownfeedSolution(
                residual_pressure={
                    **pump_side_down.residual_pressure,
                    **{k: v[0] for k, v in overlay.items()},
                },
                critical_node_id=pump_side_down.critical_node_id,
                min_residual=pump_side_down.min_residual,
                booster_head_required=pump_side_down.booster_head_required,
                target_held_by_design=pump_side_down.target_held_by_design,
                no_flow_static_pressure={
                    **pump_side_down.no_flow_static_pressure,
                    **{k: v[1] for k, v in overlay.items()},
                },
                delivery_node_ids=pump_side_down.delivery_node_ids,
            )
        else:
            downfeed_delivered = pump_side_down

    # SNI / IPC minimum floors & over-pressure
    upfeed_sni_floors = (
        {}
        if upfeed_delivered is None
        else sni_minimum_residual_by_node(
            net=net,
            source_id=_pick_source(
                net, supply_edges, building, prefer_highest=False, mounting=mounting
            ),
            node_ids=upfeed_delivered.delivery_node_ids,
            flush_valve_node_ids=flush_valve_node_ids,
            profile=profile,
        )
    )
    downfeed_sni_floors = (
        {}
        if downfeed_delivered is None
        else sni_minimum_residual_by_node(
            net=net,
            source_id=primary_down_tank,
            node_ids=downfeed_delivered.delivery_node_ids,
            flush_valve_node_ids=flush_valve_node_ids,
            profile=profile,
        )
    )
    upfeed_sni_min_res = (
        None
        if upfeed_delivered is None
        else sni_minimum_residual_at(
            net=net,
            source_id=_pick_source(
                net, supply_edges, building, prefer_highest=False, mounting=mounting
            ),
            critical_node_id=upfeed_delivered.critical_node_id,
            flush_valve_node_ids=flush_valve_node_ids,
            profile=profile,
        )
    )
    downfeed_sni_min_res = (
        None
        if downfeed_delivered is None
        else sni_minimum_residual_at(
            net=net,
            source_id=primary_down_tank,
            critical_node_id=downfeed_delivered.critical_node_id,
            flush_valve_node_ids=flush_valve_node_ids,
            profile=profile,
        )
    )

    upfeed_over = (
        upfeed_over_pressure(upfeed_delivered, profile=profile)
        if upfeed_delivered is not None
        else []
    )
    downfeed_over = (
        downfeed_over_pressure(downfeed_delivered, profile=profile)
        if gravity_downfeed_drawn and downfeed_delivered is not None
        else []
    )

    # Downfeed Zones & Statics
    max_fix_static = profile.max_fixture_static_pressure.value
    effective_zone_p = Pressure(max(1.0, max_fix_static.pascals - prv_sp.pascals))

    def _tank_water_graph():
        adj: dict[str, list[str]] = {}
        for e in net.edges:
            if e.service not in (ServiceType.coldWater, ServiceType.hotWater):
                continue
            adj.setdefault(e.from_id, []).append(e.to_id)
            adj.setdefault(e.to_id, []).append(e.from_id)
        deliv = {
            nid
            for nid in adj
            if (nn := net.node_by_id(nid)) is not None
            and nn.role == NodeRole.fixture
            and not is_non_demand_terminal(nn.component)
        }
        return adj, deliv

    def _tank_reach(
        adj: Mapping[str, list[str]], tank: str, blocked: set[str]
    ) -> set[str]:
        seen = {tank}
        q = [tank]
        i = 0
        while i < len(q):
            cur = q[i]
            i += 1
            for o in adj.get(cur, ()):
                if o in blocked or o in seen:
                    continue
                seen.add(o)
                q.append(o)
        return seen

    def _tank_mover_sets(
        adj: Mapping[str, list[str]], tank: str, component: set[str]
    ) -> list[set[str]]:
        def is_mover(nid: str) -> bool:
            nn = net.node_by_id(nid)
            return (
                nid != tank
                and nn is not None
                and nn.role == NodeRole.plant
                and nn.component in (NodeComponent.pump, NodeComponent.boosterSet)
            )

        def leg_end(mover: str, first: str) -> str:
            prev, cur = mover, first
            seen = {mover}
            while cur not in seen:
                seen.add(cur)
                nn = net.node_by_id(cur)
                links = adj.get(cur, ())
                if (
                    nn is None
                    or nn.role in (NodeRole.plant, NodeRole.fixture)
                    or len(links) != 2
                ):
                    return cur
                nxt = links[1] if links[0] == prev else links[0]
                prev, cur = cur, nxt
            return cur

        by_key: dict[str, set[str]] = {}
        for nid in sorted(component):
            if not is_mover(nid):
                continue
            links = adj.get(nid, ())
            key = (
                "|".join(sorted([leg_end(nid, links[0]), leg_end(nid, links[1])]))
                if len(links) == 2
                else f"#{nid}"
            )
            by_key.setdefault(key, set()).add(nid)
        return [by_key[k] for k in sorted(by_key.keys())]

    def _downfeed_tank_walk(tank: str):
        adj, deliv = _tank_water_graph()
        component = _tank_reach(adj, tank, set())
        reachable = component & deliv
        walls: set[str] = set()
        pipe_sets: list[set[str]] = []
        for st in _tank_mover_sets(adj, tank, component):
            tank_only = _tank_reach(adj, tank, st) & deliv
            tank_only_floors = {
                net.node_by_id(nid).floor_index for nid in tank_only if net.node_by_id(nid)
            }
            is_wall = bool(tank_only_floors) and all(
                net.node_by_id(nid).floor_index in tank_only_floors
                for nid in (reachable - tank_only)
                if net.node_by_id(nid) is not None
            )
            if is_wall:
                walls |= st
            else:
                pipe_sets.append(st)
        return adj, deliv, component, _tank_reach(adj, tank, walls), walls, pipe_sets

    def _downfeed_datum_by_floor(
        tank: str, tank_elev: Length, heads: Mapping[str, Head]
    ) -> dict[int, Length] | None:
        if not heads:
            return None
        adj, deliv, _, fed, walls, pipe_sets = _downfeed_tank_walk(tank)
        if tank not in adj:
            return None
        reachable = fed & deliv
        if not reachable:
            return None
        lift: dict[str, float] = {}
        for st in pipe_sets:
            h = max((heads[nid].meters for nid in st if nid in heads), default=0.0)
            if h <= 0.0:
                continue
            tank_only = _tank_reach(adj, tank, walls | st)
            for nid in reachable:
                if nid not in tank_only:
                    lift[nid] = lift.get(nid, 0.0) + h
        if not lift:
            return None
        levels = building.level_count
        own: dict[int, float] = {}
        for nid in reachable:
            nn = net.node_by_id(nid)
            if nn is None:
                continue
            fl = max(0, min(nn.floor_index, levels - 1))
            lval = lift.get(nid, 0.0)
            if lval > own.get(fl, -1.0):
                own[fl] = lval
        per_floor = [0.0] * levels
        below: float | None = None
        for f in range(levels):
            o = own.get(f)
            per_floor[f] = o if o is not None else (below if below is not None else 0.0)
            if o is not None and (below is None or o > below):
                below = o
        return {f: Length(tank_elev.meters + per_floor[f]) for f in range(levels)}

    water_ids = {
        nid
        for e in net.edges
        if e.service in (ServiceType.coldWater, ServiceType.hotWater)
        for nid in (e.from_id, e.to_id)
    }
    zone_tank_id = (
        primary_down_tank
        if (feed_strategy == FeedStrategy.downfeed and downfeed_tank_elevation is not None)
        else None
    )
    fed_by_tank: set[str] | None = None
    tank_component: set[str] | None = None
    if zone_tank_id is not None and zone_tank_id in water_ids:
        _, _, tank_component, fed_by_tank, _, _ = _downfeed_tank_walk(zone_tank_id)

    def _break_tank_regions(tank: str) -> dict[str, set[str]]:
        return downfeed_tank_regions(
            net=net,
            service=ServiceType.coldWater,
            source_tank_id=tank,
            sizing=sizing,
            delivery_node_ids={
                n.id for n in net.nodes if n.role == NodeRole.fixture
            },
        )

    regions = {} if zone_tank_id is None else _break_tank_regions(zone_tank_id)
    region_of = {nid for s in regions.values() for nid in s}
    if fed_by_tank is not None and region_of:
        fed_by_tank = fed_by_tank - region_of

    lowest_f: int | None = None
    lowest_any: int | None = None
    highest_f: int | None = None
    for n in net.nodes:
        if n.role != NodeRole.fixture or n.id not in water_ids:
            continue
        if n.id in region_of:
            continue
        if tank_component is None or n.id in tank_component:
            if lowest_any is None or n.floor_index < lowest_any:
                lowest_any = n.floor_index
        if fed_by_tank is not None and n.id not in fed_by_tank:
            continue
        if lowest_f is None or n.floor_index < lowest_f:
            lowest_f = n.floor_index
        if (
            fed_by_tank is not None
            and not is_non_demand_terminal(n.component)
            and (highest_f is None or n.floor_index > highest_f)
        ):
            highest_f = n.floor_index
    if lowest_f is None:
        lowest_f = lowest_any

    upfeed_zone_datum: Length | None = None
    if (
        feed_strategy == FeedStrategy.upfeed
        and upfeed_delivered is not None
        and upfeed_delivered.delivery_node_ids
    ):
        best_z: float | None = None
        for nid in upfeed_delivered.delivery_node_ids:
            nn = net.node_by_id(nid)
            st = upfeed_delivered.no_flow_static_pressure.get(nid)
            if nn is None or st is None:
                continue
            z = head_from_pressure(st).meters + elev_of(nn)
            if best_z is None or z > best_z:
                best_z = z
        if best_z is not None:
            upfeed_zone_datum = Length(best_z)

    downfeed_datum_by_floor: dict[int, Length] | None = None
    if (
        downfeed_tank_elevation is not None
        and non_transfer_mover_heads
        and primary_down_tank is not None
    ):
        downfeed_datum_by_floor = _downfeed_datum_by_floor(
            primary_down_tank, downfeed_tank_elevation, non_transfer_mover_heads
        )
    effective_downfeed_datum: Length | None = None
    if downfeed_tank_elevation is not None:
        if downfeed_datum_by_floor is None:
            effective_downfeed_datum = downfeed_tank_elevation
        else:
            top = building.level_count - 1
            effective_downfeed_datum = downfeed_datum_by_floor.get(
                top, downfeed_tank_elevation
            )

    zone_groups: list[DownfeedZoneGroup] = []
    if lowest_f is not None or not region_of:
        datum = upfeed_zone_datum if upfeed_zone_datum is not None else effective_downfeed_datum
        by_fl = None if upfeed_zone_datum is not None else downfeed_datum_by_floor
        zone_groups.append(
            DownfeedZoneGroup(
                tank_id=zone_tank_id,
                tank_elevation=datum,
                tank_elevation_by_floor=by_fl,
                zones=compute_downfeed_zones(
                    building=building,
                    mounting=mounting,
                    max_static_pressure=effective_zone_p,
                    tank_elevation=datum,
                    tank_elevation_by_floor=by_fl,
                    max_fixture_static=max_fix_static,
                    lowest_served_floor=lowest_f if lowest_f is not None else 0,
                    highest_served_floor=highest_f,
                ),
            )
        )

    extra_regions: list[dict[str, set[str]]] = []
    if extra_downfeed_tanks:
        top_f = building.level_count - 1
        for xt, xnodes in extra_downfeed_tanks:
            _, xdeliv, _, xfed, _, _ = _downfeed_tank_walk(xt)
            xr = _break_tank_regions(xt)
            extra_regions.append(xr)
            xr_of = {nid for s in xr.values() for nid in s}
            lo, hi = None, None
            for nid in sorted((xfed & xdeliv) - xr_of):
                nn = net.node_by_id(nid)
                if nn is None:
                    continue
                if lo is None or nn.floor_index < lo:
                    lo = nn.floor_index
                if hi is None or nn.floor_index > hi:
                    hi = nn.floor_index
            if lo is None:
                continue
            xelev = node_elevation(net.node_by_id(xt), building, mounting)
            xbyfl = _downfeed_datum_by_floor(
                xt,
                xelev,
                {k: v for k, v in non_transfer_mover_heads.items() if k in xnodes},
            )
            xdatum = xbyfl.get(top_f, xelev) if xbyfl is not None else xelev
            zone_groups.append(
                DownfeedZoneGroup(
                    tank_id=xt,
                    tank_elevation=xdatum,
                    tank_elevation_by_floor=xbyfl,
                    zones=compute_downfeed_zones(
                        building=building,
                        mounting=mounting,
                        max_static_pressure=effective_zone_p,
                        tank_elevation=xdatum,
                        tank_elevation_by_floor=xbyfl,
                        max_fixture_static=max_fix_static,
                        lowest_served_floor=lo,
                        highest_served_floor=hi,
                    ),
                )
            )

    for reg in [regions, *extra_regions]:
        for t_id, r_nodes in reg.items():
            lo, hi = None, None
            for nid in r_nodes:
                nn = net.node_by_id(nid)
                if (
                    nn is None
                    or nn.role != NodeRole.fixture
                    or is_non_demand_terminal(nn.component)
                ):
                    continue
                if lo is None or nn.floor_index < lo:
                    lo = nn.floor_index
                if hi is None or nn.floor_index > hi:
                    hi = nn.floor_index
            if lo is None:
                continue
            te = node_elevation(net.node_by_id(t_id), building, mounting)
            zone_groups.append(
                DownfeedZoneGroup(
                    tank_id=t_id,
                    tank_elevation=te,
                    tank_elevation_by_floor=None,
                    zones=compute_downfeed_zones(
                        building=building,
                        mounting=mounting,
                        max_static_pressure=effective_zone_p,
                        tank_elevation=te,
                        max_fixture_static=max_fix_static,
                        lowest_served_floor=lo,
                        highest_served_floor=hi,
                    ),
                )
            )

    zones = [z for g in zone_groups for z in g.zones]
    zone_statics = [
        zs
        for g in zone_groups
        for zs in downfeed_zone_statics(
            building=building,
            mounting=mounting,
            zones=g.zones,
            prv_setpoint=prv_sp,
            max_static=max_fix_static,
            tank_elevation=g.tank_elevation,
            tank_elevation_by_floor=g.tank_elevation_by_floor,
        )
    ]

    # Tank fills (`tankFillsProvider`)
    cold_edges_by_node: dict[str, list[NetEdge]] = {}
    fire_node_ids_all: set[str] = set()
    for e in net.edges:
        if e.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler):
            fire_node_ids_all.add(e.from_id)
            fire_node_ids_all.add(e.to_id)
        if e.service == ServiceType.coldWater:
            cold_edges_by_node.setdefault(e.from_id, []).append(e)
            cold_edges_by_node.setdefault(e.to_id, []).append(e)
    tank_fills: list[TankFill] = []
    cold_tank_nodes = sorted(
        [
            n
            for n in net.nodes
            if n.component in (NodeComponent.roofTank, NodeComponent.groundTank)
            and n.id in cold_edges_by_node
            and n.id not in fire_node_ids_all
        ],
        key=lambda n: n.id,
    )
    for t in cold_tank_nodes:
        drawn = any(
            (sz := sizing.get(e.id)) is not None
            and sz.flow.cubic_meters_per_second > 0.0
            and sz.flow_from_id is not None
            and sz.flow_from_id != t.id
            for e in cold_edges_by_node[t.id]
        )
        tank_fills.append(
            TankFill(
                tank_id=t.id,
                sheet_id=t.sheet_id,
                roof=(t.component == NodeComponent.roofTank),
                capacity_litres=t.tank_capacity_litres,
                refill_hours=tank_refill_hours_of(t),
                default_refill=(t.tank_refill_hours is None),
                fill_flow=tank_fill_flow(t),
                fill_drawn=drawn,
            )
        )

    # ── 4. Fire Protection (`fire_store.dart`) ──────────────────────────────
    rating_systems = fire_rating_systems(net)
    sprinkler_head_drawn = any(
        e.service == ServiceType.fireSprinkler for e in net.edges
    ) and any(s.has_sprinkler_head(net) for s in rating_systems)

    def _by_draw_cmp(a: str, b: str) -> int:
        na, nb = net.node_by_id(a), net.node_by_id(b)
        if na is None or nb is None:
            return natural_id_compare(a, b)
        return draw_order_compare(na, nb)

    def _duty_of(sys: FireSystem, ids: Iterable[str]) -> str | None:
        def bore_of(p: str) -> float:
            b = 0.0
            for e in sys.edges:
                if e.from_id != p and e.to_id != p:
                    continue
                d = sizing[e.id].diameter.in_millimeters if e.id in sizing else 0.0
                if d > b:
                    b = d
            return b

        def on_leg(p: str) -> int:
            return (
                1
                if any(
                    (e.from_id == p or e.to_id == p) and e.id in parallel_legs
                    for e in sys.edges
                )
                else 0
            )

        def cmp(a: str, b: str) -> int:
            ba, bb = bore_of(a), bore_of(b)
            if bb != ba:
                return -1 if bb < ba else 1
            la, lb = on_leg(a), on_leg(b)
            if la != lb:
                return la - lb
            return _by_draw_cmp(a, b)

        ranked = sorted(ids, key=cmp_to_key(cmp))
        return ranked[0] if ranked else None

    def _transfer_tank_of(sys: FireSystem) -> NetNode | None:
        return fire_transfer_destination_tank(net, sys, elev_of)

    def _fill_tank_of(sys: FireSystem) -> NetNode | None:
        return fire_fill_destination_tank(net, sys, elev_of)

    def _destination_of(sys: FireSystem) -> str | None:
        t = _transfer_tank_of(sys) or _fill_tank_of(sys)
        return t.id if t is not None else None

    discharge_only_memo: set[str] | None = None

    def _discharge_only_tanks() -> set[str]:
        nonlocal discharge_only_memo
        if discharge_only_memo is None:
            from ..sizing._ns_roots import fire_hop_sources

            discharge_only_memo = set(
                fire_hop_sources(net, elevation_of=elev_of).discharge_only.keys()
            )
        return discharge_only_memo

    def _gravity_check(
        sys: FireSystem, standpipe_class: StandpipeClass
    ) -> tuple[str, float, float] | None:
        n_f = len(building.floors)
        if n_f == 0:
            return None
        rho_g = 1000.0 * 9.81
        kinds: list[FireTerminalKind] = []
        if sys.has_sprinkler_head(net):
            kinds.append(FireTerminalKind.sprinkler)
        if sys.standpipe_term_applies(net):
            kinds.append(FireTerminalKind.hydrant)

        def clamp_f(f: int) -> int:
            return max(0, min(f, n_f - 1))

        def target_of(k: FireTerminalKind) -> float:
            top = clamp_f(
                sys.top_terminal_floor(net, k)
                if sys.top_terminal_floor(net, k) is not None
                else n_f - 1
            )
            return (
                building.ceiling_elevation_of(top).meters
                if k == FireTerminalKind.sprinkler
                else building.elevation_of(top).meters + k_hose_outlet_height_m
            )

        top_target = max((target_of(k) for k in kinds), default=float("-inf"))
        best: str | None = None
        best_elev = float("-inf")
        any_plant = False
        for n in net.nodes:
            if n.id not in sys.node_ids or n.role != NodeRole.plant:
                continue
            if is_supply_inlet_component(n.component):
                continue
            any_plant = True
            z = elev_of(n)
            grav_src = n.component == NodeComponent.roofTank or z >= top_target - 1e-9
            if not grav_src:
                return None
            if z > best_elev + 1e-9 or (
                abs(z - best_elev) <= 1e-9 and best is not None and n.id < best
            ):
                best = n.id
                best_elev = z
        if not any_plant or best is None:
            return None

        def terminal_z(nid: str, k: FireTerminalKind) -> float:
            nn = net.node_by_id(nid)
            f = clamp_f(nn.floor_index if nn is not None else n_f - 1)
            return (
                building.ceiling_elevation_of(f).meters
                if k == FireTerminalKind.sprinkler
                else building.elevation_of(f).meters + k_hose_outlet_height_m
            )

        worst_avail: float | None = None
        worst_need: float | None = None
        for k in kinds:
            by_term: dict[str, float] = {}
            f_m = (
                fire_index_path_friction_m(
                    net=net,
                    system=sys,
                    pump_id=best,
                    sizing=sizing,
                    length_of=length_of,
                    terminals=k,
                    friction_by_terminal_out=by_term,
                )
                or 0.0
            )
            avail = best_elev - target_of(k) - f_m
            if by_term:
                avail = float("inf")
                for tid, tv in by_term.items():
                    a = best_elev - terminal_z(tid, k) - tv
                    if a < avail:
                        avail = a
            need = (
                sprinkler_remote.remote_head_pressure.pascals / rho_g
                if k == FireTerminalKind.sprinkler
                else residual_pressure_kpa(standpipe_class) * 1000.0 / rho_g
            )
            if worst_avail is None or (avail - need) < (worst_avail - (worst_need or 0.0)):
                worst_avail = avail
                worst_need = need
        if worst_avail is None or worst_need is None:
            return None
        return best, worst_avail, worst_need

    fire_system_bases: list[FireSystemBasis] = []
    for sys in rating_systems:
        pumps = sorted(
            n.id
            for n in net.nodes
            if n.id in sys.node_ids
            and n.component in (NodeComponent.pump, NodeComponent.boosterSet)
        )
        has_terminal = sys.top_terminal_floor(net, FireTerminalKind.any) is not None
        if not pumps and not has_terminal:
            continue
        duty_id = _duty_of(sys, pumps)

        def friction_to(kind: FireTerminalKind) -> float | None:
            if duty_id is None:
                return None
            return fire_index_path_friction_m(
                net=net,
                system=sys,
                pump_id=duty_id,
                sizing=sizing,
                length_of=length_of,
                terminals=kind,
            )

        has_bldg_standpipe = (
            sys.top_terminal_floor(net, FireTerminalKind.hydrant) is not None
        )
        sprinkler_only = not sys.standpipe_term_applies(net)
        rated_on_sprinkler = sprinkler_only or (
            not has_bldg_standpipe
            and sys.has_sprinkler_head(net)
            and bool(sys.yard_hydrant_ids(net))
        )
        risers = sys.standpipe_risers(net)
        cls = sys.standpipe_class(net)

        def lift_to(kind: FireTerminalKind, below_floor: int | None = None) -> float:
            return sys.static_lift_m(net, building, kind, below_floor=below_floor)

        def sp_point(f: float | None, lift_m: float):
            return sprinkler_pump_rated_point(
                remote=sprinkler_remote,
                static_lift_m=lift_m,
                index_path_friction=None if f is None else Head(f),
            )

        def st_at(f: float | None, lift_m: float) -> FireStandpipeDesign:
            return design_standpipe(
                risers=risers,
                building_height=Length(lift_m),
                standpipe_class=cls,
                index_path_friction=None if f is None else Head(f),
            )

        standpipe_obj: FireStandpipeDesign | None = None
        sprinkler_governs = False
        sprinkler_pt_head: float | None = None

        if rated_on_sprinkler:
            friction = friction_to(FireTerminalKind.sprinkler)
            pt = sp_point(friction, lift_to(FireTerminalKind.sprinkler))
            flow = pt.flow
            head = pt.head
            if sys.has_sprinkler_head(net):
                sprinkler_pt_head = pt.head.meters
            basis_kind = FireTerminalKind.sprinkler
        else:
            h_fric = friction_to(FireTerminalKind.hydrant)
            st = st_at(h_fric, lift_to(FireTerminalKind.hydrant))
            standpipe_obj = st
            if sys.has_sprinkler_head(net):
                sp_fric = friction_to(FireTerminalKind.sprinkler)
                sp = sp_point(sp_fric, lift_to(FireTerminalKind.sprinkler))
                sprinkler_pt_head = sp.head.meters
                if (
                    sp.flow.cubic_meters_per_second
                    > st.required_flow.cubic_meters_per_second + 1e-12
                ):
                    flow = sp.flow
                    if sp.head.meters > st.pump_head.meters + 1e-9:
                        head = sp.head
                        friction = sp_fric
                        basis_kind = FireTerminalKind.sprinkler
                    else:
                        head = st.pump_head
                        friction = h_fric
                        basis_kind = FireTerminalKind.hydrant
                elif sp.head.meters > st.pump_head.meters + 1e-9:
                    flow = st.required_flow
                    head = sp.head
                    friction = sp_fric
                    sprinkler_governs = True
                    basis_kind = FireTerminalKind.sprinkler
                else:
                    flow = st.required_flow
                    head = st.pump_head
                    friction = h_fric
                    basis_kind = FireTerminalKind.hydrant
            else:
                flow = st.required_flow
                head = st.pump_head
                friction = h_fric
                basis_kind = FireTerminalKind.hydrant

        static_lift = lift_to(basis_kind)

        yard_ids = sys.yard_hydrant_ids(net)
        if yard_ids and building.floors:
            n_f = len(building.floors)
            datum = building.elevation_of(
                max(0, min(sys.datum_floor(net), n_f - 1))
            ).meters
            y_lift = 0.0
            for yid in yard_ids:
                yn = net.node_by_id(yid)
                if yn is not None:
                    y_lift = max(y_lift, elev_of(yn) - datum)
            yf = (
                None
                if duty_id is None
                else fire_index_path_friction_m(
                    net=net,
                    system=sys,
                    pump_id=duty_id,
                    sizing=sizing,
                    length_of=length_of,
                    target_ids=set(yard_ids),
                )
            )
            y_flow = FlowRate(k_yard_hydrant_flow_lps / 1000.0)
            y_head = Head(
                y_lift
                + k_yard_hydrant_residual_kpa * 1000.0 / (1000.0 * 9.81)
                + max(15.0, yf or 0.0)
            )
            has_hose = sys.top_terminal_floor(net, FireTerminalKind.hydrant) is not None
            if not has_hose and not sys.has_sprinkler_head(net):
                flow = y_flow
                head = y_head
                friction = yf
                standpipe_obj = None
                static_lift = y_lift
            else:
                if y_flow.cubic_meters_per_second > flow.cubic_meters_per_second:
                    flow = y_flow
                if y_head.meters > head.meters + 1e-9:
                    head = y_head
                    friction = yf
                    static_lift = y_lift

        transfer_tank = (
            _transfer_tank_of(sys)
            if pumps and not has_terminal and duty_id is not None
            else None
        )
        if transfer_tank is not None:
            assert duty_id is not None
            fed = fire_transfer_fed_flow(
                net,
                sys,
                transfer_tank.id,
                rating_systems,
                sprinkler_demand=sprinkler_remote.remote_area_demand,
                destination_tank_of=_destination_of,
            )
            if fed is not None and fed.cubic_meters_per_second > 0.0:
                flow = fed
            pump_z = elev_of(net.node_by_id(duty_id))
            tank_z = elev_of(transfer_tank)
            f_m = fire_index_path_friction_m(
                net=net,
                system=sys,
                pump_id=duty_id,
                sizing=sizing,
                length_of=length_of,
                target_ids={transfer_tank.id},
            )
            friction = f_m
            static_lift = max(0.0, tank_z - pump_z)
            head = Head(static_lift + max(0.0, f_m or 0.0))
            standpipe_obj = None
            sprinkler_governs = False

        fill_tank = (
            _fill_tank_of(sys)
            if pumps and has_terminal and duty_id is not None
            else None
        )
        own_flow: FlowRate | None = None
        fill_flow: FlowRate | None = None
        own_head: Head | None = None
        fill_head_m: float | None = None
        if fill_tank is not None:
            assert duty_id is not None
            own_flow = flow
            own_head = head
            fed = fire_transfer_fed_flow(
                net,
                sys,
                fill_tank.id,
                rating_systems,
                sprinkler_demand=sprinkler_remote.remote_area_demand,
                destination_tank_of=_destination_of,
            )
            fill_flow = fed
            if fed is not None and fed.cubic_meters_per_second > flow.cubic_meters_per_second:
                flow = fed
            pump_z = elev_of(net.node_by_id(duty_id))
            tank_z = elev_of(fill_tank)
            f_m = fire_index_path_friction_m(
                net=net,
                system=sys,
                pump_id=duty_id,
                sizing=sizing,
                length_of=length_of,
                target_ids={fill_tank.id},
            )
            fh = fire_relay_fill_head_m(lift_m=tank_z - pump_z, friction_m=f_m or 0.0)
            fill_head_m = fh
            if fh > head.meters + 1e-9:
                head = Head(fh)

        rating = check_fire_pump_rating(rated_flow=flow, rated_head=head)
        gravity = _gravity_check(sys, cls) if not pumps else None

        inlets = sorted(
            [
                n
                for n in net.nodes
                if n.id in sys.node_ids and is_supply_inlet_component(n.component)
            ],
            key=cmp_to_key(draw_order_compare),
        )
        other_plant = any(
            n.id in sys.node_ids
            and n.role == NodeRole.plant
            and not is_supply_inlet_component(n.component)
            for n in net.nodes
        )
        mains_entry = any(
            (nn := net.node_by_id(nid)) is not None
            and nn.component == NodeComponent.waterMeter
            and sum(1 for e in sys.edges if e.from_id == nid or e.to_id == nid) == 1
            for nid in sys.node_ids
        )
        dry = (
            not pumps
            and gravity is None
            and has_terminal
            and bool(inlets)
            and not other_plant
            and not mains_entry
        )
        dry_head_m: float | None = None
        if dry:
            inlet = inlets[0]
            f_m = fire_index_path_friction_m(
                net=net,
                system=sys,
                pump_id=inlet.id,
                sizing=sizing,
                length_of=length_of,
                terminals=basis_kind,
            )
            lift = sys.static_lift_m(
                net, building, basis_kind, datum_floor_override=inlet.floor_index
            )
            dry_head_m = (
                sp_point(f_m, lift).head.meters
                if basis_kind == FireTerminalKind.sprinkler
                else st_at(f_m, lift).pump_head.meters
            )

        duty_pump = (
            None
            if gravity is not None or dry or flow.cubic_meters_per_second <= 0.0
            else fire_pump_duty(rated_flow=flow, rated_head=head, rating=rating)
        )
        jockey = (
            None
            if transfer_tank is not None
            or duty_pump is None
            or rating.jockey_flow.cubic_meters_per_second <= 0.0
            else size_pump(flow=rating.jockey_flow, head=rating.jockey_head)
        )

        # Series stages
        stage_heads: dict[str, Head] = {}
        stage_duties: dict[str, PumpDuty] = {}
        stages_out: list[FireStageRating] = []

        def _add_stage(
            ids: list[str], stage_m: float, upstream: int | None, suction_lift_m: float
        ) -> None:
            clamped = stage_m < k_min_fire_stage_head_m - 1e-9
            per_set = Head(max(k_min_fire_stage_head_m, stage_m))
            r = check_fire_pump_rating(rated_flow=flow, rated_head=per_set)
            d = fire_pump_duty(rated_flow=flow, rated_head=per_set, rating=r)
            for pid in ids:
                stage_heads[pid] = per_set
                stage_duties[pid] = d
            stages_out.append(
                FireStageRating(
                    pump_ids=sorted(ids),
                    duty_pump_id=_duty_of(sys, ids)
                    or sorted(ids, key=cmp_to_key(_by_draw_cmp))[0],
                    head=per_set,
                    rating=r,
                    duty=d,
                    upstream=upstream,
                    suction_lift_m=suction_lift_m,
                    clamped_from_m=max(0.0, stage_m) if clamped else None,
                )
            )

        if (
            transfer_tank is None
            and duty_pump is not None
            and len(pumps) >= 2
            and building.floors
        ):
            sets = fire_parallel_pump_sets(net, sys, pumps)
            n_f = len(building.floors)

            def clamp_f(f: int) -> int:
                return max(0, min(f, n_f - 1))

            datum = clamp_f(sys.datum_floor(net))

            def lift_to_floor(f: int) -> float:
                return (
                    building.elevation_of(clamp_f(f)).meters
                    - building.elevation_of(datum).meters
                )

            topo = fire_series_pump_stages(
                net, sys, sets, discharge_only_source_ids=_discharge_only_tanks()
            )

            def zone_friction_of(
                in_zone: Callable[[str], bool], frm: str | None
            ) -> float | None:
                if friction is None or frm is None:
                    return friction
                by_t: dict[str, float] = {}
                f_m = fire_index_path_friction_m(
                    net=net,
                    system=sys,
                    pump_id=frm,
                    sizing=sizing,
                    length_of=length_of,
                    terminals=basis_kind,
                    friction_by_terminal_out=by_t,
                )
                if f_m is None:
                    return friction
                worst_v: float | None = None
                for tid, tv in by_t.items():
                    if not in_zone(tid):
                        continue
                    if worst_v is None or tv > worst_v:
                        worst_v = tv
                return worst_v if worst_v is not None else friction

            if topo is not None and len(topo) >= 2:
                def floor_of_stage(st: FirePumpStage) -> int:
                    return min(
                        (net.node_by_id(pid).floor_index if net.node_by_id(pid) else 0)
                        for pid in st.pump_ids
                    )

                root_stage = next((st for st in topo if st.upstream is None), topo[0])
                root_pump = _duty_of(sys, root_stage.pump_ids)

                def zone_need(zone: FireSystem) -> float | None:
                    if zone.top_terminal_floor(net, basis_kind) is None:
                        return None
                    z_lift = zone.static_lift_m(
                        net, building, basis_kind, datum_floor_override=datum
                    )
                    zf = zone_friction_of(lambda nid: nid in zone.node_ids, root_pump)
                    return (
                        sp_point(zf, z_lift).head.meters
                        if basis_kind == FireTerminalKind.sprinkler
                        else st_at(zf, z_lift).pump_head.meters
                    )

                tips = [
                    k
                    for k in range(len(topo))
                    if not any(x.upstream == k for x in topo)
                ]
                depth_memo: dict[int, int] = {}

                def depth_of(k: int) -> int:
                    if k not in depth_memo:
                        children = [
                            depth_of(x)
                            for x in range(len(topo))
                            if topo[x].upstream == k
                        ]
                        depth_memo[k] = 1 + (max(children) if children else 0)
                    return depth_memo[k]

                cum: dict[int, float] = {}
                for k, st in enumerate(topo):
                    base_h = 0.0 if st.upstream is None else cum.get(st.upstream, 0.0)
                    downs = [x for x in topo if x.upstream == k]
                    if not downs:
                        need = (
                            head.meters
                            if len(tips) == 1
                            else (zone_need(st.discharge) or head.meters)
                        )
                    else:
                        next_floor = min(floor_of_stage(d) for d in downs)
                        zn = zone_need(st.discharge)
                        f_lift = lift_to_floor(next_floor) - base_h
                        if zn is not None:
                            need = zn
                        elif f_lift >= k_min_fire_stage_lift_m:
                            need = lift_to_floor(next_floor)
                        else:
                            need = base_h + (head.meters - base_h) / depth_of(k)
                    raw = need - base_h
                    stage = max(k_min_fire_stage_head_m, raw)
                    cum[k] = base_h + stage
                    _add_stage(
                        st.pump_ids,
                        raw,
                        st.upstream,
                        max(0.0, lift_to_floor(floor_of_stage(st))),
                    )

            if topo is not None:
                datum_z = building.elevation_of(datum).meters
                for st in topo:
                    if st.upstream is not None:
                        continue
                    keys = {
                        ",".join(st.suction_source_ids.get(pid, ()))
                        for pid in st.pump_ids
                    }
                    if len(keys) < 2:
                        continue
                    for pid in st.pump_ids:
                        srcs = [
                            nn
                            for sid in st.suction_source_ids.get(pid, ())
                            if (nn := net.node_by_id(sid)) is not None
                        ]
                        if not srcs:
                            continue
                        src_z = min(elev_of(sn) for sn in srcs)
                        rise = src_z - datum_z
                        if rise <= 1e-9:
                            continue
                        base_h = (
                            stage_heads[pid].meters
                            if pid in stage_heads
                            else head.meters
                        )
                        per_pump = Head(max(k_min_fire_stage_head_m, base_h - rise))
                        r = check_fire_pump_rating(rated_flow=flow, rated_head=per_pump)
                        stage_heads[pid] = per_pump
                        stage_duties[pid] = fire_pump_duty(
                            rated_flow=flow, rated_head=per_pump, rating=r
                        )

            def floor_of_group(g: Sequence[str]) -> int:
                return min(
                    (net.node_by_id(pid).floor_index if net.node_by_id(pid) else 0)
                    for pid in g
                )

            stages_by_floor: list[list[list[str]]] = []
            for g in sets:
                if stages_by_floor and floor_of_group(stages_by_floor[-1][0]) == floor_of_group(g):
                    stages_by_floor[-1].append(g)
                else:
                    stages_by_floor.append([g])
            if topo is None and len(stages_by_floor) >= 2:
                below = 0.0
                for k, grp in enumerate(stages_by_floor):
                    if k == len(stages_by_floor) - 1:
                        need = head.meters
                    else:
                        next_floor = floor_of_group(stages_by_floor[k + 1][0])
                        zone_top = sys.top_terminal_floor(
                            net, basis_kind, below_floor=next_floor
                        )
                        if zone_top is None:
                            need = lift_to_floor(next_floor)
                        else:
                            z_lift = lift_to(basis_kind, below_floor=next_floor)
                            zf = zone_friction_of(
                                lambda nid, nf=next_floor: (
                                    net.node_by_id(nid).floor_index
                                    if net.node_by_id(nid)
                                    else 0
                                )
                                < nf,
                                _duty_of(sys, [x for g in stages_by_floor[0] for x in g]),
                            )
                            need = (
                                sp_point(zf, z_lift).head.meters
                                if basis_kind == FireTerminalKind.sprinkler
                                else st_at(zf, z_lift).pump_head.meters
                            )
                    raw = need - below
                    stage = max(k_min_fire_stage_head_m, raw)
                    below += stage
                    _add_stage(
                        [x for g in grp for x in g],
                        raw,
                        None if k == 0 else k - 1,
                        max(0.0, lift_to_floor(floor_of_group(grp[0]))),
                    )

        staged_jockey_rating: FirePumpRatingResult | None = None
        if len(stages_out) >= 2:
            root_st = next((st for st in stages_out if st.upstream is None), stages_out[0])
            staged_jockey_rating = root_st.rating
            if jockey is not None:
                jockey = size_pump(
                    flow=rating.jockey_flow, head=root_st.rating.jockey_head
                )

        fire_system_bases.append(
            FireSystemBasis(
                system=sys,
                pump_ids=pumps,
                sprinkler_only=sprinkler_only,
                standpipe_risers=risers,
                index_friction_m=friction,
                flow=flow,
                head=head,
                rating=rating,
                standpipe=standpipe_obj,
                duty=duty_pump,
                jockey=jockey,
                staged_jockey_rating=staged_jockey_rating,
                sprinkler_governs_combined=sprinkler_governs,
                standpipe_class=cls,
                static_lift_m=static_lift,
                stage_heads=stage_heads,
                stage_duties=stage_duties,
                gravity_fed=(gravity is not None),
                gravity_source_id=None if gravity is None else gravity[0],
                gravity_available_head_m=None if gravity is None else gravity[1],
                gravity_required_head_m=None if gravity is None else gravity[2],
                duty_pump_id=duty_id,
                stages=stages_out,
                transfer=(transfer_tank is not None),
                transfer_tank_id=None if transfer_tank is None else transfer_tank.id,
                dry=dry,
                dry_inlet_id=inlets[0].id if dry else None,
                dry_required_inlet_head_m=dry_head_m,
                sprinkler_point_head_m=sprinkler_pt_head,
                fill_tank_id=None if fill_tank is None else fill_tank.id,
                fill_flow=fill_flow,
                fill_head_m=fill_head_m,
                own_flow=own_flow,
                own_head=own_head,
            )
        )

    fire_pump_basis_by_node = {
        pid: b for b in fire_system_bases for pid in b.pump_ids
    }
    fire_all_gravity_fed = bool(fire_system_bases) and all(
        b.stands_down for b in fire_system_bases
    )

    governing_fire_basis: FireSystemBasis | None = None
    active_fire_bases = [b for b in fire_system_bases if not b.stands_down]
    if active_fire_bases:
        hyd_bases = [b for b in active_fire_bases if not b.sprinkler_only]
        pool = hyd_bases if hyd_bases else active_fire_bases
        governing_fire_basis = pool[0]
        for b in pool[1:]:
            df = b.flow.cubic_meters_per_second - governing_fire_basis.flow.cubic_meters_per_second
            if df > 1e-12 or (
                abs(df) <= 1e-12 and b.head.meters > governing_fire_basis.head.meters
            ):
                governing_fire_basis = b

    if governing_fire_basis is not None:
        fire_rated_point = (
            governing_fire_basis.flow,
            governing_fire_basis.head,
            governing_fire_basis.sprinkler_only,
        )
    elif fire_system_bases:
        drawn = next((b for b in fire_system_bases if b.transfer), fire_system_bases[0])
        fire_rated_point = (drawn.flow, drawn.head, drawn.sprinkler_only)
    else:
        fire_rated_point = (
            standpipe_advisory.required_flow,
            standpipe_advisory.pump_head,
            False,
        )

    fire_pump_rating = check_fire_pump_rating(
        rated_flow=fire_rated_point[0], rated_head=fire_rated_point[1]
    )
    has_any_fire_edge = any(
        e.service in (ServiceType.fireSprinkler, ServiceType.fireHydrant)
        for e in net.edges
    )
    if (
        not has_any_fire_edge
        or fire_all_gravity_fed
        or fire_rated_point[0].cubic_meters_per_second <= 0.0
    ):
        fire_pump_duty_res: PumpDuty | None = None
    else:
        fire_pump_duty_res = fire_pump_duty(
            rated_flow=fire_rated_point[0],
            rated_head=fire_rated_point[1],
            rating=fire_pump_rating,
        )
    if fire_pump_duty_res is None:
        fire_jockey_duty_res: PumpDuty | None = None
    else:
        jr = (
            governing_fire_basis.jockey_rating
            if governing_fire_basis is not None
            and len(governing_fire_basis.stages) >= 2
            else fire_pump_rating
        )
        fire_jockey_duty_res = (
            size_pump(flow=jr.jockey_flow, head=jr.jockey_head)
            if jr.jockey_flow.cubic_meters_per_second > 0.0
            else None
        )

    report_standpipe_design: FireStandpipeDesign | None = None
    best_st_b: FireSystemBasis | None = None
    for b in fire_system_bases:
        if b.stands_down or b.standpipe is None:
            continue
        if best_st_b is None:
            best_st_b = b
            continue
        df = b.flow.cubic_meters_per_second - best_st_b.flow.cubic_meters_per_second
        if df > 1e-12 or (abs(df) <= 1e-12 and b.head.meters > best_st_b.head.meters):
            best_st_b = b
    report_standpipe_design = None if best_st_b is None else best_st_b.standpipe

    # Sprinkler pump check
    sprinkler_pump_check: SprinklerPumpCheck | None = None
    if sprinkler_head_drawn:
        demand_lps = sprinkler_remote.remote_area_demand.in_liters_per_second
        sp_pumps: list[tuple[PumpDuty, float]] = []
        for b in fire_system_bases:
            if not b.system.has_sprinkler_head(net):
                continue
            if b.gravity_fed or b.dry or b.transfer:
                continue
            own = bool(b.pump_ids) or b.system.standpipe_term_applies(net)
            pmp = b.duty if own else fire_pump_duty_res
            req_h = b.sprinkler_point_head_m
            if pmp is not None and req_h is not None:
                sp_pumps.append((pmp, req_h))
        if sp_pumps:
            worst_chk: SprinklerPumpCheck | None = None
            for pmp, req_h in sp_pumps:
                p_lps = pmp.flow.in_liters_per_second
                r = SprinklerPumpCheck(
                    demand_lps=demand_lps,
                    pump_lps=p_lps,
                    required_head_m=req_h,
                    pump_head_m=pmp.head.meters,
                    flow_short=(demand_lps > p_lps + 1e-9),
                    head_short=(req_h > pmp.head.meters + 1e-9),
                )
                if worst_chk is None:
                    worst_chk = r
                    continue
                r_s = r.flow_short or r.head_short
                w_s = worst_chk.flow_short or worst_chk.head_short
                if r_s != w_s:
                    if r_s:
                        worst_chk = r
                    continue
                df = (demand_lps - r.pump_lps) - (demand_lps - worst_chk.pump_lps)
                if df > 1e-9 or (
                    abs(df) <= 1e-9
                    and (r.required_head_m - r.pump_head_m)
                    > (worst_chk.required_head_m - worst_chk.pump_head_m) + 1e-9
                ):
                    worst_chk = r
            sprinkler_pump_check = worst_chk

    # Fire pressure classes & over-pressure
    fire_pressure_classes: list[FirePressureClassLine] = []
    for b in fire_system_bases:
        if (
            b.stands_down
            or b.flow.cubic_meters_per_second <= 0.0
            or (not b.system.has_sprinkler and not b.system.has_hydrant)
        ):
            continue
        is_sp = not b.system.has_sprinkler_head(net)
        if len(b.stages) >= 2:
            c = fire_staged_over_pressure_check(
                stages=[
                    FireStageLift(st.rating, st.suction_lift_m, st.upstream)
                    for st in b.stages
                ],
                system_rated_head_m=b.head.meters,
                index_friction_m=b.index_friction_m,
            )
            churn, rated, share, p_id = (
                c.churn_kpa,
                c.rated_kpa,
                c.friction_share,
                b.stages[c.stage].duty_pump_id,
            )
        else:
            c = fire_over_pressure_check(
                rating=b.rating, index_friction_m=b.index_friction_m
            )
            churn, rated, share, p_id = (
                c.churn_kpa,
                c.rated_kpa,
                c.friction_share,
                b.duty_pump_id,
            )
        fire_pressure_classes.append(
            FirePressureClassLine(
                basis=b,
                pump_id=p_id,
                churn_kpa=churn,
                rated_kpa=rated,
                friction_share=share,
                pressure_class=fire_pressure_class_for(churn),
                standpipe=is_sp,
            )
        )

    fire_over_pressure = [
        FireOverPressureItem(
            basis=l.basis,
            check=FireOverPressureCheck(
                churn_kpa=l.churn_kpa,
                rated_kpa=l.rated_kpa,
                over=True,
                friction_share=l.friction_share,
            ),
            pump_id=l.pump_id,
            standpipe=l.standpipe,
        )
        for l in fire_pressure_classes
        if l.pressure_class == FirePressureClass.zoneRequired
    ]

    edge_pc_cls: dict[str, FirePressureClass] = {}
    for l in fire_pressure_classes:
        if l.pressure_class == FirePressureClass.standard:
            continue
        for eid in fire_pump_downstream_edge_ids(
            net=net, system=l.basis.system, sizing=sizing
        ):
            cur = edge_pc_cls.get(eid)
            if cur is None or cur.index < l.pressure_class.index:
                edge_pc_cls[eid] = l.pressure_class
    fire_pipe_pressure_class_by_edge = {
        k: fire_pressure_class_label(v) for k, v in edge_pc_cls.items()
    }

    # Standpipe outlet pressures
    standpipe_outlet_over: list[StandpipeOutletOverPressure] = []
    prv_hose_valves: dict[str, StandpipeOutletPressure] = {}
    for b in fire_system_bases:
        if b.stands_down or not b.pump_ids or b.flow.cubic_meters_per_second <= 0.0:
            continue
        if not b.system.has_hose_outlet(net):
            continue
        churn_by_p: dict[str, float] = {}
        rated_by_p: dict[str, float] = {}
        if len(b.stages) >= 2:
            for st in b.stages:
                for pid in st.pump_ids:
                    churn_by_p[pid] = st.rating.churn.head.meters
                    rated_by_p[pid] = st.rating.rated_head.meters
        else:
            for pid in b.pump_ids:
                own = b.stage_heads.get(pid)
                if own is None:
                    churn_by_p[pid] = b.rating.churn.head.meters
                    rated_by_p[pid] = b.rating.rated_head.meters
                else:
                    r = check_fire_pump_rating(rated_flow=b.flow, rated_head=own)
                    churn_by_p[pid] = r.churn.head.meters
                    rated_by_p[pid] = r.rated_head.meters
        root_pump = b.duty_pump_id
        for st in b.stages:
            if st.upstream is None:
                root_pump = st.duty_pump_id
                break
        fric_map: dict[str, float] = {}
        if root_pump is not None:
            f_val = fire_index_path_friction_m(
                net=net,
                system=b.system,
                pump_id=root_pump,
                sizing=sizing,
                length_of=length_of,
                terminals=FireTerminalKind.hydrant,
                friction_by_terminal_out=fric_map,
            )
            if f_val is None:
                fric_map.clear()
        outlets = standpipe_outlet_pressures(
            net=net,
            system=b.system,
            sizing=sizing,
            building=building,
            churn_head_by_pump=churn_by_p,
            rated_head_by_pump=rated_by_p,
            friction_to_outlet_m=fric_map,
        )
        for o in outlets:
            if o.prv_hose_valve:
                prv_hose_valves[o.outlet_id] = o
        for residual_flag in (False, True):
            by_fl: dict[int, list[StandpipeOutletPressure]] = {}
            for o in outlets:
                if o.over_residual if residual_flag else o.over_static:
                    by_fl.setdefault(o.floor_index, []).append(o)
            fls = sorted(by_fl.keys())
            i = 0
            while i < len(fls):
                j = i
                while j + 1 < len(fls) and fls[j + 1] == fls[j] + 1:
                    j += 1
                run = [o for k in range(i, j + 1) for o in by_fl[fls[k]]]

                def kpa_of(o: StandpipeOutletPressure) -> float:
                    return (
                        o.residual_kpa
                        if (residual_flag and o.residual_kpa is not None)
                        else o.static_kpa
                    )

                mx = max(kpa_of(o) for o in run)
                mn = min(kpa_of(o) for o in run)
                standpipe_outlet_over.append(
                    StandpipeOutletOverPressure(
                        basis=b,
                        pump_id=b.duty_pump_id,
                        residual=residual_flag,
                        low_floor=fls[i],
                        high_floor=fls[j],
                        max_kpa=mx,
                        min_kpa=mn,
                        lowest_outlet_id=run[0].outlet_id,
                    )
                )
                i = j + 1

    prv_hose_valve_variants = {
        k: (
            f"pressure-regulating, inlet {v.static_kpa:.0f} kPa static, "
            f"set {k_standpipe_prv_set_residual_kpa:.0f} kPa residual"
        )
        for k, v in prv_hose_valves.items()
    }

    # Fire zones + break tanks + fire reserves
    fire_zone_chain = fire_zones(net, elevation_of=elev_of)
    fire_break_tank_ids = fire_zone_break_tank_ids(fire_zone_chain)

    def _fire_zone_basis(zone: FireZone) -> FireSystemBasis | None:
        for b in fire_system_bases:
            if b.system is zone.system:
                return b
        for b in fire_system_bases:
            if b.system.node_ids == zone.system.node_ids:
                return b
        return None

    fire_break_tank_checks: list[FireBreakTankCheck] = []
    if fire_zoned(fire_zone_chain):
        for z in fire_zone_chain:
            tid = z.suction_tank_id
            up = z.upstream
            if tid is None or up is None:
                continue
            tank = net.node_by_id(tid)
            b = _fire_zone_basis(z)
            if tank is None or b is None or b.stands_down:
                continue
            if b.flow.cubic_meters_per_second <= 0.0:
                continue
            req = FireBreakTankRequirement(rated_flow=b.flow)
            lower = _fire_zone_basis(fire_zone_chain[up])
            fill_edge: str | None = None
            for e in fire_zone_chain[up].system.edges:
                if e.from_id != tid and e.to_id != tid:
                    continue
                sz = sizing.get(e.id)
                if sz is None or sz.flow.cubic_meters_per_second <= 0.0:
                    continue
                if fill_edge is None or natural_id_compare(e.id, fill_edge) < 0:
                    fill_edge = e.id
            fire_break_tank_checks.append(
                FireBreakTankCheck(
                    tank_id=tid,
                    sheet_id=tank.sheet_id,
                    zone_number=z.number,
                    requirement=req,
                    capacity_litres=tank.tank_capacity_litres,
                    verdict=judge_fire_tank(
                        capacity_litres=tank.tank_capacity_litres,
                        required_litres=req.volume_litres,
                    ),
                    fill_flow=None if lower is None else lower.fill_flow,
                    fill_edge_id=fill_edge,
                )
            )

    fire_zone_lines: list[FireZoneLine] = []
    if fire_zoned(fire_zone_chain):
        for z in fire_zone_chain:
            b = _fire_zone_basis(z)
            if b is None:
                continue
            lo: int | None = None
            hi: int | None = None
            zlo: float | None = None
            zhi: float | None = None
            for n in net.nodes:
                if (
                    n.id not in z.system.node_ids
                    or n.role != NodeRole.fixture
                    or is_supply_inlet_component(n.component)
                ):
                    continue
                el = elev_of(n)
                lo = n.floor_index if lo is None else min(lo, n.floor_index)
                hi = n.floor_index if hi is None else max(hi, n.floor_index)
                zlo = el if zlo is None else min(zlo, el)
                zhi = el if zhi is None else max(zhi, el)
            if lo is None or hi is None or zlo is None or zhi is None:
                continue
            fire_zone_lines.append(
                FireZoneLine(
                    zone=z,
                    basis=b,
                    low_floor=lo,
                    high_floor=hi,
                    low_terminal_z=zlo,
                    high_terminal_z=zhi,
                    pressure=next(
                        (l for l in fire_pressure_classes if l.basis is b), None
                    ),
                    break_tank=next(
                        (t for t in fire_break_tank_checks if t.tank_id == z.suction_tank_id),
                        None,
                    ),
                )
            )

    break_tank_set = {c.tank_id for c in fire_break_tank_checks}
    best_reserves: dict[str, FireTankReserve] = {}
    for b in fire_system_bases:
        if b.dry or b.transfer or b.flow.cubic_meters_per_second <= 0.0:
            continue
        r = fire_water_reserve(
            rated_flow=b.flow,
            standpipe=b.system.has_hose_outlet(net),
            sprinkler=b.system.has_sprinkler_head(net),
            hazard=fire_hazard,
        )
        if r is None:
            continue
        for nid in b.system.node_ids:
            nn = net.node_by_id(nid)
            if nn is None or nn.component != NodeComponent.groundTank:
                continue
            if nid in break_tank_set:
                continue
            if not any(
                e.service in (ServiceType.fireSprinkler, ServiceType.fireHydrant)
                for e in net.edges_at(nid)
            ):
                continue
            prev = best_reserves.get(nid)
            if prev is not None and prev.required_litres >= r.volume_litres - 1e-9:
                continue
            best_reserves[nid] = FireTankReserve(
                tank_id=nid,
                sheet_id=nn.sheet_id,
                basis=b,
                reserve=r,
                capacity_litres=nn.tank_capacity_litres,
                verdict=judge_fire_tank(
                    capacity_litres=nn.tank_capacity_litres,
                    required_litres=r.volume_litres,
                ),
            )
    fire_tank_reserves = [
        best_reserves[k]
        for k in sorted(best_reserves.keys(), key=cmp_to_key(natural_id_compare))
    ]

    # Domestic water reserve (`waterReserveProvider`)
    fire_reserve_map = {r.tank_id: r.required_litres for r in fire_tank_reserves}
    reserve_tanks = [
        ReserveTank(
            tank_id=n.id,
            roof=(n.component == NodeComponent.roofTank),
            capacity_litres=(
                None
                if (n.id in fire_node_ids_all and n.id not in fire_reserve_map)
                else n.tank_capacity_litres
            ),
            fire_reserve_litres=(
                fire_reserve_map.get(n.id, 0.0) if n.id in fire_node_ids_all else 0.0
            ),
        )
        for n in sorted(
            [
                n
                for n in net.nodes
                if n.component in (NodeComponent.roofTank, NodeComponent.groundTank)
                and n.id in cold_edges_by_node
            ],
            key=lambda x: x.id,
        )
    ]
    water_reserve = WaterReserve(tanks=reserve_tanks, daily_litres=daily_demand_l)

    # ── 5. Air Systems, Fans, Velocity Checks, Rooms, Cooling ───────────────
    def _air_systems_for(service: ServiceType) -> list[AirSystem]:
        edges = [e for e in net.edges if e.service == service]
        if not edges:
            return []
        flows = {e.id: sizing[e.id].flow for e in edges if e.id in sizing}
        if not any(f.cubic_meters_per_second > 0.0 for f in flows.values()):
            return []
        roots = service_component_roots(
            net,
            service,
            demand_node_ids={n.id for n in net.nodes if n.airflow is not None},
        )
        largest: dict[str, FlowRate] = {}
        for e in edges:
            rt = roots.get(e.from_id)
            f = flows.get(e.id)
            if rt is None or f is None:
                continue
            cur = largest.get(rt)
            if cur is None or f.cubic_meters_per_second > cur.cubic_meters_per_second:
                largest[rt] = f
        out: list[AirSystem] = []
        for rt, val in largest.items():
            delivered = source_delivered_flow(
                net, sizing, service, rt, exclude_edge_ids=parallel_legs
            )
            trunk = delivered if delivered.cubic_meters_per_second > 0.0 else val
            if trunk.cubic_meters_per_second <= 0.0:
                continue
            s = solve_duct_static(
                net=net,
                service=service,
                fan_node_id=rt,
                edge_flows=flows,
                sizing=sizing,
                calibration_by_sheet=calibrations,
                building=building,
                mounting=mounting,
            )
            unit = rt
            movers_air: list[str] = []
            for n in net.nodes:
                if n.id == rt or roots.get(n.id) != rt:
                    continue
                if n.role != NodeRole.plant or n.airflow is not None:
                    continue
                if n.component not in (NodeComponent.supplyFan, NodeComponent.exhaustFan):
                    continue
                if _is_terminal_air_unit(n.component):
                    continue
                on_leg = any(
                    e.service == service
                    and e.id in parallel_legs
                    and (e.from_id == n.id or e.to_id == n.id)
                    for e in net.edges
                )
                if not on_leg:
                    movers_air.append(n.id)

            def through_flow(nid: str) -> float:
                q = 0.0
                for e in edges:
                    if e.from_id != nid and e.to_id != nid:
                        continue
                    f_val = flows.get(e.id)
                    if f_val is not None and f_val.cubic_meters_per_second > q:
                        q = f_val.cubic_meters_per_second
                return q

            def carries_trunk(nid: str) -> bool:
                return (
                    through_flow(nid)
                    >= trunk.cubic_meters_per_second * (1.0 - 1e-9) - 1e-12
                )

            rt_node = net.node_by_id(rt)
            if rt_node is None or rt_node.role != NodeRole.plant:
                hops: dict[str, int] = {rt: 0}
                bfs = [rt]
                idx = 0
                while idx < len(bfs):
                    cur = bfs[idx]
                    idx += 1
                    for e in edges:
                        o = (
                            e.to_id
                            if e.from_id == cur
                            else (e.from_id if e.to_id == cur else None)
                        )
                        if o is None or o in hops:
                            continue
                        hops[o] = hops[cur] + 1
                        bfs.append(o)

                def _m_rank(n: NetNode) -> int:
                    if n.component in (NodeComponent.supplyFan, NodeComponent.exhaustFan):
                        return 0
                    if n.component == NodeComponent.ahu:
                        return 1
                    return 2

                machines = [
                    n
                    for n in net.nodes
                    if roots.get(n.id) == rt
                    and n.role == NodeRole.plant
                    and n.airflow is None
                    and not _is_terminal_air_unit(n.component)
                    and (n.component is not None and n.component.is_electrical_load)
                ]

                def _cmp_m(a: NetNode, b: NetNode) -> int:
                    ta = 0 if carries_trunk(a.id) else 1
                    tb = 0 if carries_trunk(b.id) else 1
                    if ta != tb:
                        return ta - tb
                    ra, rb = _m_rank(a), _m_rank(b)
                    if ra != rb:
                        return ra - rb
                    ha, hb = hops.get(a.id, 1 << 30), hops.get(b.id, 1 << 30)
                    if ha != hb:
                        return ha - hb
                    return draw_order_compare(a, b)

                machines.sort(key=cmp_to_key(_cmp_m))
                if machines:
                    unit = machines[0].id
                else:
                    units_term = sorted(
                        [
                            n
                            for n in net.nodes
                            if roots.get(n.id) == rt
                            and n.role == NodeRole.plant
                            and n.airflow is None
                            and _is_terminal_air_unit(n.component)
                        ],
                        key=lambda n: n.id,
                    )
                    if units_term:
                        unit = units_term[0].id

            inline_fans = sorted(nid for nid in movers_air if nid != unit)
            inline_flow = {nid: FlowRate(through_flow(nid)) for nid in inline_fans}
            branch_stat: dict[str, Pressure] = {}
            for nid in inline_fans:
                q = inline_flow[nid].cubic_meters_per_second
                if q >= trunk.cubic_meters_per_second * (1.0 - 1e-9) - 1e-12:
                    continue
                b_sol = solve_duct_static(
                    net=net,
                    service=service,
                    fan_node_id=nid,
                    edge_flows=flows,
                    sizing=sizing,
                    calibration_by_sheet=calibrations,
                    building=building,
                    mounting=mounting,
                )
                branch_stat[nid] = Pressure(
                    b_sol.total_static_pressure.pascals - b_sol.intake_static_pressure.pascals
                )
            past_branch = (
                s.total_static_pressure
                if not branch_stat
                else solve_duct_static(
                    net=net,
                    service=service,
                    fan_node_id=rt,
                    edge_flows=flows,
                    sizing=sizing,
                    calibration_by_sheet=calibrations,
                    building=building,
                    mounting=mounting,
                    stop_at_node_ids=set(branch_stat.keys()),
                ).total_static_pressure
            )
            out.append(
                AirSystem(
                    trunk=trunk,
                    stat=s.total_static_pressure,
                    fan_node_id=unit,
                    intake=s.intake_static_pressure,
                    inline_fan_ids=inline_fans,
                    inline_fan_flow=inline_flow,
                    inline_fan_branch_stat=branch_stat,
                    stat_past_branch_fans=past_branch,
                )
            )
        out.sort(key=lambda a: (-a.trunk.cubic_meters_per_second, a.fan_node_id))
        return out

    air_systems_by_service = {
        svc: _air_systems_for(svc)
        for svc in (ServiceType.duct, ServiceType.returnAir, ServiceType.exhaust)
    }

    def _air_unit_internal_static(src_node: NetNode | None) -> Pressure:
        if src_node is None:
            return Pressure(0.0)
        if src_node.component == NodeComponent.ahu:
            return default_internal_static(AirEquipmentKind.ahu)
        if src_node.component in (NodeComponent.fcu, NodeComponent.acDucted):
            return default_internal_static(AirEquipmentKind.fcu)
        return Pressure(0.0)

    def _inline_fan_on_trunk(s: AirSystem, nid: str) -> bool:
        q = (
            s.inline_fan_flow[nid].cubic_meters_per_second
            if nid in s.inline_fan_flow
            else 0.0
        )
        return q >= s.trunk.cubic_meters_per_second * (1.0 - 1e-9) - 1e-12

    supplies_air = air_systems_by_service[ServiceType.duct]
    rets_air = air_systems_by_service[ServiceType.returnAir]
    exhausts_air = air_systems_by_service[ServiceType.exhaust]

    airflow_nodes = {n.id for n in net.nodes if n.airflow is not None}
    supply_comp_of = service_component_roots(
        net, ServiceType.duct, demand_node_ids=airflow_nodes
    )
    return_comp_of = service_component_roots(
        net, ServiceType.returnAir, demand_node_ids=airflow_nodes
    )

    def _same_comp(comp_of: Mapping[str, str], a: str, b: str) -> bool:
        ca = comp_of.get(a)
        return ca is not None and ca == comp_of.get(b)

    supply_roots_set = {s.fan_node_id for s in supplies_air}
    consumed_rets: set[str] = set()
    supply_fan_duties_by_root: dict[str, FanDuty] = {}
    for idx, s in enumerate(supplies_air):
        ret_sys: AirSystem | None = next(
            (r for r in rets_air if r.fan_node_id == s.fan_node_id), None
        )
        if ret_sys is None:
            ret_sys = next(
                (r for r in rets_air if _same_comp(return_comp_of, r.fan_node_id, s.fan_node_id)),
                None,
            )
        if (
            ret_sys is None
            and idx == 0
            and rets_air
            and rets_air[0].fan_node_id not in supply_roots_set
            and not _same_comp(supply_comp_of, rets_air[0].fan_node_id, s.fan_node_id)
            and not _is_drawn_air_machine(net.node_by_id(rets_air[0].fan_node_id))
        ):
            ret_sys = rets_air[0]
        if ret_sys is not None:
            consumed_rets.add(ret_sys.fan_node_id)
        supply_index_pa = s.stat_past_branch_fans.pascals - s.intake.pascals
        ret_on_own_fan = ret_sys is not None and any(
            _inline_fan_on_trunk(ret_sys, fid) for fid in ret_sys.inline_fan_ids
        )
        inlet_pa = (
            s.intake.pascals
            if (ret_sys is None or ret_on_own_fan)
            else max(s.intake.pascals, ret_sys.stat_past_branch_fans.pascals)
        )
        internal_pa = _air_unit_internal_static(net.node_by_id(s.fan_node_id)).pascals
        supply_fan_duties_by_root[s.fan_node_id] = size_fan(
            airflow=s.trunk,
            total_static_pressure=Pressure(supply_index_pa + inlet_pa + internal_pa),
        )

    for r in rets_air:
        for fid in r.inline_fan_ids:
            branch = r.inline_fan_branch_stat.get(fid)
            supply_fan_duties_by_root[fid] = (
                size_fan(airflow=r.trunk, total_static_pressure=r.stat)
                if branch is None
                else size_fan(
                    airflow=r.inline_fan_flow[fid], total_static_pressure=branch
                )
            )
    for s in supplies_air:
        for fid in s.inline_fan_ids:
            if fid in supply_fan_duties_by_root:
                continue
            branch = s.inline_fan_branch_stat.get(fid)
            supply_fan_duties_by_root[fid] = (
                size_fan(
                    airflow=s.trunk,
                    total_static_pressure=Pressure(s.stat.pascals - s.intake.pascals),
                )
                if branch is None
                else size_fan(
                    airflow=s.inline_fan_flow[fid], total_static_pressure=branch
                )
            )
    for r in rets_air:
        if r.fan_node_id in consumed_rets or r.fan_node_id in supply_fan_duties_by_root:
            continue
        sup = next(
            (s for s in supplies_air if _same_comp(supply_comp_of, s.fan_node_id, r.fan_node_id)),
            None,
        )
        internal_pa = _air_unit_internal_static(net.node_by_id(r.fan_node_id)).pascals
        if sup is not None:
            supply_fan_duties_by_root[r.fan_node_id] = size_fan(
                airflow=sup.trunk,
                total_static_pressure=Pressure(
                    sup.stat_past_branch_fans.pascals
                    - sup.intake.pascals
                    + max(sup.intake.pascals, r.stat.pascals)
                    + internal_pa
                ),
            )
        else:
            supply_fan_duties_by_root[r.fan_node_id] = size_fan(
                airflow=r.trunk,
                total_static_pressure=Pressure(r.stat.pascals + internal_pa),
            )

    if parallel_legs:
        for svc in (ServiceType.duct, ServiceType.returnAir):
            rts = service_component_roots(net, svc, demand_node_ids=airflow_nodes)
            for n in net.nodes:
                if n.id in supply_fan_duties_by_root or n.role != NodeRole.plant:
                    continue
                if n.airflow is not None or _is_terminal_air_unit(n.component):
                    continue
                rt = rts.get(n.id)
                if rt is None or rt == n.id:
                    continue
                on_leg = any(
                    e.service == svc
                    and e.id in parallel_legs
                    and (e.from_id == n.id or e.to_id == n.id)
                    for e in net.edges
                )
                if not on_leg:
                    continue
                rt_node = net.node_by_id(rt)
                if (
                    n.component in (NodeComponent.supplyFan, NodeComponent.exhaustFan)
                    and (rt_node is None or rt_node.component != n.component)
                ):
                    sys_l = rets_air if svc == ServiceType.returnAir else supplies_air
                    comp_of = (
                        return_comp_of
                        if svc == ServiceType.returnAir
                        else supply_comp_of
                    )
                    owner = next(
                        (
                            rs
                            for rs in sys_l
                            if rs.inline_fan_ids
                            and _same_comp(comp_of, rs.fan_node_id, n.id)
                        ),
                        None,
                    )
                    if owner is not None and owner.inline_fan_ids[0] in supply_fan_duties_by_root:
                        supply_fan_duties_by_root[n.id] = supply_fan_duties_by_root[
                            owner.inline_fan_ids[0]
                        ]
                        continue
                duty = supply_fan_duties_by_root.get(rt)
                if duty is not None and rt_node is not None and rt_node.component == n.component:
                    supply_fan_duties_by_root[n.id] = duty

    exhaust_fan_duties_by_root: dict[str, FanDuty] = {
        ex.fan_node_id: size_fan(
            airflow=ex.trunk, total_static_pressure=ex.stat_past_branch_fans
        )
        for ex in exhausts_air
    }
    for ex in exhausts_air:
        for fid in ex.inline_fan_ids:
            if fid in exhaust_fan_duties_by_root:
                continue
            branch = ex.inline_fan_branch_stat.get(fid)
            exhaust_fan_duties_by_root[fid] = (
                size_fan(airflow=ex.trunk, total_static_pressure=ex.stat)
                if branch is None
                else size_fan(
                    airflow=ex.inline_fan_flow[fid], total_static_pressure=branch
                )
            )
    if parallel_legs and exhausts_air:
        comp_ex = service_component_roots(
            net, ServiceType.exhaust, demand_node_ids=airflow_nodes
        )
        for n in net.nodes:
            if n.id in exhaust_fan_duties_by_root or n.role != NodeRole.plant:
                continue
            if n.airflow is not None or n.component not in (
                NodeComponent.supplyFan,
                NodeComponent.exhaustFan,
            ):
                continue
            on_leg = any(
                e.service == ServiceType.exhaust
                and e.id in parallel_legs
                and (e.from_id == n.id or e.to_id == n.id)
                for e in net.edges
            )
            if not on_leg:
                continue
            cmp_id = comp_ex.get(n.id)
            if cmp_id is None:
                continue
            for ex in exhausts_air:
                if comp_ex.get(ex.fan_node_id) != cmp_id:
                    continue
                rt_node = net.node_by_id(ex.fan_node_id)
                twin_id = (
                    ex.inline_fan_ids[0]
                    if ex.inline_fan_ids
                    and (rt_node is None or rt_node.component != n.component)
                    else ex.fan_node_id
                )
                if twin_id in exhaust_fan_duties_by_root:
                    exhaust_fan_duties_by_root[n.id] = exhaust_fan_duties_by_root[twin_id]
                break

    supply_root_node_id = (
        supplies_air[0].fan_node_id
        if supplies_air
        else (rets_air[0].fan_node_id if rets_air else None)
    )
    exhaust_root_node_id = exhausts_air[0].fan_node_id if exhausts_air else None
    duct_fan = (
        supply_fan_duties_by_root.get(supply_root_node_id)
        if supply_root_node_id is not None
        else None
    )
    exhaust_fan = (
        exhaust_fan_duties_by_root.get(exhaust_root_node_id)
        if exhaust_root_node_id is not None
        else None
    )
    sup_lps = sum(s.trunk.in_liters_per_second for s in supplies_air)
    ret_lps = sum(r.trunk.in_liters_per_second for r in rets_air)
    air_balance = (sup_lps, ret_lps) if (sup_lps > 0.0 or ret_lps > 0.0) else None

    # Air & Water velocity checks + edge defect sets
    air_velocity_checks: dict[str, VelocityCheck] = {}
    for e in net.edges:
        if not e.service.is_air or e.size_override is None:
            continue
        s = sizing.get(e.id)
        if s is None:
            continue
        is_ext = e.service in (ServiceType.returnAir, ServiceType.exhaust)
        air_velocity_checks[e.id] = (
            check_extract_duct_velocity(s.velocity)
            if is_ext
            else check_supply_duct_velocity(s.velocity)
        )
    smallest_grille = min(standard_grille_faces_mm, key=lambda f: f[0] * f[1])
    for n in net.nodes:
        q = n.airflow
        w, h = n.face_width_mm, n.face_height_mm
        if q is None or w is None or h is None:
            continue
        gross = Area((w / 1000.0) * (h / 1000.0))
        v = face_velocity_for(q, gross_face_area=gross)
        is_ret = n.component in (NodeComponent.returnGrille, NodeComponent.exhaustGrille)
        smallest_face = w == smallest_grille[0] and h == smallest_grille[1]
        owner_id = room_terminal_owner_of(n, rooms) if rooms else None
        app = None
        if owner_id is not None:
            for r in rooms:
                if r.id == owner_id:
                    app = vent_profile.grille_application_for(r.room_type)
                    break
        air_velocity_checks[n.id] = check_terminal_face_velocity(
            v,
            AirTerminalKind.returnOrExhaust if is_ret else AirTerminalKind.supply,
            application=app,
            open_min=smallest_face,
        )

    air_unsized: set[str] = set()
    for e in net.edges:
        if not e.service.is_air or e.size_override is not None:
            continue
        s = sizing.get(e.id)
        if s is None or s.flow.cubic_meters_per_second <= 0.0:
            continue
        if s.diameter.meters > 0.0:
            continue
        air_unsized.add(e.id)
    for n in net.nodes:
        if n.airflow is not None and n.airflow.cubic_meters_per_second > 0.0:
            if n.face_width_mm is None or n.face_height_mm is None:
                air_unsized.add(n.id)

    air_over_capacity = {
        e.id
        for e in net.edges
        if e.service.is_air and e.id in sizing and sizing[e.id].over_capacity
    }
    over_capacity_edges = {
        e.id for e in net.edges if e.id in sizing and sizing[e.id].over_capacity
    }
    below_code_minimum_edges = {
        e.id for e in net.edges if e.id in sizing and sizing[e.id].below_code_minimum
    }
    self_cleansing_defects = {
        e.id for e in net.edges if e.id in sizing and not sizing[e.id].self_cleansing_ok
    }
    demand_curve_extrapolated_edges = {
        e.id
        for e in net.edges
        if e.id in sizing and sizing[e.id].demand_curve_extrapolated
    }
    loop_unbalanced_edges = {
        e.id for e in net.edges if e.id in sizing and sizing[e.id].loop_unbalanced
    }

    water_velocity_checks: dict[str, VelocityCheck] = {}
    for e in net.edges:
        if e.service.is_air:
            continue
        s = sizing.get(e.id)
        if s is None or s.velocity.meters_per_second <= 0.0:
            continue
        grav = e.service.regime == FlowRegime.gravity
        if grav and e.kind == EdgeKind.riser:
            continue
        mx_v = (
            profile.max_drain_velocity.value
            if grav
            else (
                sizing_ctx.max_fire_velocity
                if fire_minimum_diameter(e) is not None
                else profile.max_supply_velocity.value
            )
        )
        mn_v = (
            Velocity(k_self_cleansing_velocity_mps)
            if (e.service == ServiceType.drainage and not s.self_cleansing_ok)
            else Velocity(0.0)
        )
        water_velocity_checks[e.id] = check_velocity_band(s.velocity, min=mn_v, max=mx_v)

    # Drainage advisories
    drain_advisories: list[DrainageAdvisory] = []
    chain_head = chain_head_by_edge(net)
    for e in net.edges:
        if e.service != ServiceType.drainage or e.kind == EdgeKind.riser:
            continue
        d_mm = sizing[e.id].diameter.in_millimeters if e.id in sizing else None
        drain_advisories.extend(
            drainage_advisories(
                edge_id=e.id,
                slope=laid_gravity_slope(e, drainage_slope, d_mm),
                diameter_mm=d_mm,
            )
        )
        hid = chain_head.get(e.id, e.id)
        if hid != e.id:
            head_e = net.edge_by_id(hid)
            if (
                head_e is not None
                and head_e.size_override == e.size_override
                and (sizing[hid].diameter.in_millimeters if hid in sizing else None)
                == d_mm
            ):
                continue
        steeper = laid_steeper_advisory(
            edge=e, project_slope=drainage_slope, diameter_mm=d_mm
        )
        if steeper is not None:
            drain_advisories.append(steeper)
    for arm in trap_arm_runs(net=net, sizing=sizing, length_of=length_of):
        d_mm = (
            sizing[arm.first_edge_id].diameter.in_millimeters
            if arm.first_edge_id in sizing
            else None
        )
        if d_mm is None or arm.developed_length_m <= 0.0:
            continue
        drain_advisories.extend(
            drainage_advisories(
                edge_id=arm.first_edge_id,
                slope=0.0,
                developed_length_m=arm.developed_length_m,
                diameter_mm=d_mm,
            )
        )

    # Room Sizing, Cooling Load & Headlines
    room_sizing: dict[str, RoomAirResult | None] = {}
    room_cooling_loads: dict[str, CoolingLoad] = {}
    for r in rooms:
        cal = calibrations.get(r.sheet_id)
        mpp = cal.meters_per_pixel if cal is not None else None
        room_sizing[r.id] = r.sizing(
            mpp,
            duct_shape=duct_shape,
            duct_method=duct_method,
            rooms=rooms,
            ventilation_profile=vent_profile,
        )
        cl = r.cooling_load(
            mpp,
            method=cooling_load_method,
            rooms=rooms,
            ventilation_profile=vent_profile,
        )
        if cl is not None:
            room_cooling_loads[r.id] = cl

    sized_edge_ids = set(sizing.keys())
    room_air_headlines: dict[str, RoomAirHeadline] = {}
    for r in rooms:
        rs = room_sizing.get(r.id)
        if rs is None:
            continue
        extract = rs.extract_only
        duties_map = exhaust_fan_duties_by_root if extract else supply_fan_duties_by_root
        drawn_hl: RoomAirHeadline | None = None
        for n in net.nodes:
            is_unit = (
                n.component == NodeComponent.exhaustFan
                if extract
                else n.component in (NodeComponent.ahu, NodeComponent.fcu)
            )
            if not is_unit:
                continue
            if room_unit_owner_id(n, rooms) != r.id:
                continue
            d = duties_map.get(n.id)
            if d is not None:
                drawn_hl = RoomAirHeadline(duty=d, unit_id=n.id)
                break
        if drawn_hl is not None:
            room_air_headlines[r.id] = drawn_hl
        else:
            served = room_served_by_drawn_air(
                r, rooms, net, sized_edge_ids, extract=extract
            )
            room_air_headlines[r.id] = RoomAirHeadline(
                duty=rs.equipment,
                estimate="estimateRoomOnly" if served else "estimateNoDucts",
            )

    # Water heaters & Hot-water recirculation
    water_heater_designs: dict[str, WaterHeaterDesign] = {}
    heaters = [n.id for n in net.nodes if n.component == NodeComponent.waterHeater]
    if heaters:
        hot_adj: dict[str, list[str]] = {}
        for e in net.edges:
            if e.service == ServiceType.hotWater:
                hot_adj.setdefault(e.from_id, []).append(e.to_id)
                hot_adj.setdefault(e.to_id, []).append(e.from_id)
        for hid in heaters:
            seen = {hid}
            stack = [hid]
            while stack:
                cur = stack.pop()
                for o in hot_adj.get(cur, ()):
                    if o not in seen:
                        seen.add(o)
                        stack.append(o)
            fixtures = [
                None if n.custom_fixture_id is not None else n.fixture
                for nid in seen
                if (n := net.node_by_id(nid)) is not None
                and n.role == NodeRole.fixture
                and n.id != hid
            ]
            wh_d = size_water_heater(fixtures=fixtures, occupancy=occupancy)
            if wh_d is not None:
                water_heater_designs[hid] = wh_d

    hw_loops = hot_water_recirc_loops(net, sizing, length_of=length_of)
    hot_water_recirc_systems: list[HotWaterRecircSystem] = []
    for lp in hw_loops:
        des = size_hot_water_recirculation(
            heat_loss=heat_loss_from_length(
                loop_length=Length(lp.circulated_length_m + lp.return_length_m)
            ),
            loop_length=Length(lp.return_length_m),
            return_diameter=k_default_recirc_return_diameter,
            supply_path=lp.index_path,
            supply_path_flow_shares=lp.index_flow_shares,
            flow_temp_c=hw_flow_temp_c,
            allowable_drop_k=hw_delta_t_k,
        )
        drawn = lp.drawn_loop_length_m
        hot_water_recirc_systems.append(
            HotWaterRecircSystem(
                root_id=lp.root_id,
                design=des
                if drawn is None
                else HotWaterRecircDesign(
                    recirc_flow=des.recirc_flow,
                    loop_head=des.loop_head,
                    pump=des.pump,
                    return_temp_c=des.return_temp_c,
                    loop_length=Length(drawn),
                ),
                drawn_return=(drawn is not None),
                assumed_return_length_m=lp.return_length_m if drawn is None else 0.0,
                node_ids=lp.node_ids,
                loop_edge_shares=lp.loop_edge_shares,
            )
        )
    hot_water_recirc_systems.sort(
        key=lambda s: (-s.design.recirc_flow.cubic_meters_per_second, s.root_id)
    )
    hot_water_recirc = (
        hot_water_recirc_systems[0].design if hot_water_recirc_systems else None
    )
    hot_water_assumed_return = any(
        not s.drawn_return for s in hot_water_recirc_systems
    )
    hot_water_legionella_temp_c = (
        hot_water_recirc.return_temp_c
        if (hot_water_recirc is not None and hot_water_recirc.legionella_risk)
        else None
    )

    # Ejectors + Duty Binding
    ejector_duties: dict[str, PumpDuty] = {}
    ejector_ids = drawn_ejector_pump_ids(net)
    for eid in ejector_ids:
        ed = ejector_pump_duty(
            net=net,
            pump_id=eid,
            sizing=sizing,
            edge_fixture_units=edge_fixture_units,
            building=building,
            mounting=mounting,
            calibration_by_sheet=calibrations,
        )
        if ed is not None:
            ejector_duties[eid] = ed

    fire_pumps_set: set[str] = set()
    supply_pumps_list: list[str] = []
    hw_pumps_set: set[str] = set()
    for n in net.nodes:
        if n.component not in (NodeComponent.pump, NodeComponent.boosterSet):
            continue
        svcs = {e.service for e in net.edges_at(n.id)}
        if ServiceType.fireHydrant in svcs or ServiceType.fireSprinkler in svcs:
            fire_pumps_set.add(n.id)
        elif k_supply_service in svcs:
            supply_pumps_list.append(n.id)
        elif ServiceType.hotWater in svcs:
            hw_pumps_set.add(n.id)

    supply_pump_node: str | None = None
    if supply_pumps_list:
        s_roots = set(
            service_component_roots(
                net,
                k_supply_service,
                demand_node_ids={n.id for n in net.nodes if n.role == NodeRole.fixture},
            ).values()
        )
        booster_nid = (
            b[0]
            if (b := _inline_supply_booster(net, sizing, exclude_edge_ids=parallel_legs))
            is not None
            else None
        )
        if (
            primary_supply_pump_node_id is not None
            and primary_supply_pump_node_id in supply_pumps_list
        ):
            supply_pump_node = primary_supply_pump_node_id
        elif booster_nid is not None and booster_nid in supply_pumps_list:
            supply_pump_node = booster_nid
        else:
            supply_pump_node = next(
                (x for x in supply_pumps_list if x in s_roots), supply_pumps_list[0]
            )

    def _bore_mm(eid: str) -> float | None:
        return sizing[eid].diameter.in_millimeters if eid in sizing else None

    fire_roles = (
        parallel_fire_pump_roles(
            net,
            fire_pumps_set,
            bore=_bore_mm,
            parallel_leg_edge_ids=parallel_legs,
            elevation_of=elev_of,
        )
        if len(fire_pumps_set) >= 2
        else None
    )
    supply_standby = (
        parallel_standby_pumps(
            net,
            supply_pumps_list,
            on_service=lambda e: e.service == k_supply_service,
            bore=_bore_mm,
            parallel_leg_edge_ids=parallel_legs,
            leg_only=True,
        )
        if len(supply_pumps_list) >= 2
        else {}
    )
    hw_standby = (
        parallel_standby_pumps(
            net,
            hw_pumps_set,
            on_service=lambda e: e.service == ServiceType.hotWater,
            bore=_bore_mm,
            parallel_leg_edge_ids=parallel_legs,
            leg_only=True,
        )
        if len(hw_pumps_set) >= 2
        else {}
    )
    if supply_pump_node is not None and supply_pump_node in supply_standby:
        supply_pump_node = supply_standby[supply_pump_node]

    def _elec_load_id(nid: str | None) -> str | None:
        if nid is None:
            return None
        nn = net.node_by_id(nid)
        return (
            nid
            if (
                nn is not None
                and nn.component is not None
                and nn.component.is_electrical_load
            )
            else None
        )

    fire_jockey_set = fire_roles.jockey if fire_roles is not None else set()
    mep_duty_binding = MepDutyBinding(
        fire_pump_node_ids=fire_pumps_set,
        supply_pump_node_id=supply_pump_node,
        supply_fan_node_id=_elec_load_id(supply_root_node_id),
        exhaust_fan_node_id=_elec_load_id(exhaust_root_node_id),
        hw_recirc_pump_node_ids=hw_pumps_set,
        fire_standby_pump_node_ids=(
            fire_roles.standby if fire_roles is not None else set()
        ),
        fire_jockey_pump_node_ids=fire_jockey_set,
        fire_assumed_jockey_pump_node_ids=(
            (fire_roles.assumed_jockey if fire_roles is not None else set())
            | {jid for jid in assumed_jockeys if jid in fire_jockey_set}
        ),
        supply_standby_pump_node_ids=supply_standby,
        hw_standby_pump_node_ids=set(hw_standby.keys()),
        hw_standby_duty_of=hw_standby,
        ejector_standby_pump_node_ids=duplex_ejector_standbys(net, ejector_ids),
    )

    # HW circulator duties (`hwCirculatorDutiesProvider`)
    hw_circulator_duties: dict[str, PumpDuty] = {}
    if hw_pumps_set:
        for sys in hot_water_recirc_systems:
            on_sys = sorted(pid for pid in hw_pumps_set if pid in sys.node_ids)
            if not on_sys:
                continue
            running = [pid for pid in on_sys if pid not in hw_standby]
            if len(running) <= 1:
                for pid in on_sys:
                    hw_circulator_duties[pid] = sys.design.pump
                continue
            for pid in running:
                share = 0.0
                for e in net.edges_at(pid):
                    if e.service != ServiceType.hotWater:
                        continue
                    v = sys.loop_edge_shares.get(e.id)
                    if v is not None and v > share:
                        share = v
                if share <= 0.0:
                    share = 1.0 / len(running)
                hw_circulator_duties[pid] = size_pump(
                    flow=FlowRate(
                        sys.design.recirc_flow.cubic_meters_per_second * share
                    ),
                    head=sys.design.loop_head,
                )
            for pid in on_sys:
                if pid in hw_standby:
                    duty_pid = hw_standby[pid]
                    hw_circulator_duties[pid] = hw_circulator_duties.get(
                        duty_pid, sys.design.pump
                    )

    # AC unit shares & Node fed loads (`acUnitShare`, `nodeFedLoadsProvider`)
    def _mpp_for(sid: str) -> float | None:
        c = calibrations.get(sid)
        return c.meters_per_pixel if c is not None else None

    def _ac_share(node: NetNode) -> AcUnitShare | None:
        owner_id = room_unit_owner_id(node, rooms)
        if owner_id is None:
            return None
        room = next(r for r in rooms if r.id == owner_id)
        load = room.cooling_load(
            _mpp_for(room.sheet_id),
            method=cooling_load_method,
            rooms=rooms,
            ventilation_profile=vent_profile,
        )
        if load is None:
            return None
        count = sum(
            1
            for n in net.nodes
            if RoomArea.is_ac_component(n.component)
            and room_unit_owner_id(n, rooms) == room.id
        )
        if count == 0:
            return None
        per_unit_btu = load.btu_per_hr / count
        per_unit = select_ac(per_unit_btu)
        inp_w = ac_input_power_w(
            cooling_btu_per_hr=(
                per_unit_btu if per_unit.exceeds_range else per_unit.nominal_btu_per_hr
            )
        )
        return AcUnitShare(
            room=room, btu_per_hr=per_unit_btu, unit=per_unit, input_w=inp_w
        )

    # Equipment node duties (`equipmentNodeDutiesProvider`)
    default_motor_eff = 0.9
    equip_node_duties: dict[str, tuple[Power, Power]] = {}
    for n in net.nodes:
        c = n.component
        if c is None or not c.is_electrical_load:
            continue
        if c == NodeComponent.waterHeater:
            wh = water_heater_designs.get(n.id)
            if wh is not None:
                equip_node_duties[n.id] = (wh.element_power, wh.element_power)
            continue
        p_d: PumpDuty | None = None
        f_d: FanDuty | None = None
        if n.id in mep_duty_binding.fire_pump_node_ids:
            basis = fire_pump_basis_by_node.get(n.id)
            is_jk = n.id in mep_duty_binding.fire_jockey_pump_node_ids
            if basis is not None:
                p_d = basis.jockey if is_jk else basis.duty_for(n.id)
            else:
                p_d = fire_jockey_duty_res if is_jk else fire_pump_duty_res
        else:
            d_id = mep_duty_binding.supply_standby_pump_node_ids.get(n.id, n.id)
            if d_id == mep_duty_binding.supply_pump_node_id and pump_duty is not None:
                p_d = pump_duty
            else:
                p_d = supply_mover_duties.get(d_id)
            if p_d is None:
                ej_id = mep_duty_binding.ejector_standby_pump_node_ids.get(n.id, n.id)
                p_d = ejector_duties.get(ej_id)
            if n.id in mep_duty_binding.hw_recirc_pump_node_ids:
                p_d = hw_circulator_duties.get(n.id)
            f_d = supply_fan_duties_by_root.get(n.id) or exhaust_fan_duties_by_root.get(
                n.id
            )
            if n.id == mep_duty_binding.supply_fan_node_id:
                f_d = duct_fan
            if n.id == mep_duty_binding.exhaust_fan_node_id:
                f_d = exhaust_fan
        motor_p = (
            p_d.selected_motor
            if p_d is not None
            else (f_d.selected_motor if f_d is not None else None)
        )
        op_p = (
            p_d.motor_input_power
            if p_d is not None
            else (f_d.motor_input_power if f_d is not None else None)
        )
        if motor_p is not None and op_p is not None and motor_p.watts > 0.0:
            inp_p = Power(max(op_p.watts, motor_p.watts / default_motor_eff))
            equip_node_duties[n.id] = (motor_p, inp_p)

    # Room air unit duties (`roomAirUnitDutiesProvider`)
    room_air_unit_duties: dict[str, FanDuty] = {}
    for r in rooms:
        owned = [
            n
            for n in net.nodes
            if n.component in (NodeComponent.ahu, NodeComponent.fcu)
            and room_unit_owner_id(n, rooms) == r.id
        ]
        if not owned or any(n.id in equip_node_duties for n in owned):
            continue
        rs = room_sizing.get(r.id)
        if rs is None or rs.extract_only:
            continue
        room_air_unit_duties[owned[0].id] = rs.equipment

    node_fed_loads: dict[str, NodeFedLoad] = {}
    for n in net.nodes:
        c = n.component
        if c is None or not c.is_electrical_load:
            continue
        ac_s = _ac_share(n) if RoomArea.is_ac_component(c) else None
        ac_w = ac_s.input_w if ac_s is not None else None
        duty = equip_node_duties.get(n.id)
        ac_gov = ac_w is not None and (duty is None or ac_w >= duty[1].watts)
        inp_w = (
            n.electrical_load_w
            if n.electrical_load_w is not None
            else (ac_w if ac_gov else (duty[1].watts if duty is not None else ac_w))
        )
        if n.electrical_load_w is not None:
            node_fed_loads[n.id] = NodeFedLoad(n.electrical_load_w, inp_w, "explicit")
        elif ac_gov and ac_w is not None:
            node_fed_loads[n.id] = NodeFedLoad(ac_w, inp_w, "roomPk")
        elif duty is not None:
            node_fed_loads[n.id] = NodeFedLoad(duty[0].watts, inp_w, "solvedDuty")
        elif ac_w is not None:
            node_fed_loads[n.id] = NodeFedLoad(ac_w, inp_w, "roomPk")
        elif n.id in room_air_unit_duties:
            ra_d = room_air_unit_duties[n.id]
            m_p = ra_d.selected_motor
            i_w = max(ra_d.motor_input_power.watts, m_p.watts / default_motor_eff)
            node_fed_loads[n.id] = NodeFedLoad(m_p.watts, i_w, "roomAir")
        else:
            node_fed_loads[n.id] = NodeFedLoad(
                c.default_motor_kw * 1000.0, inp_w, "componentDefault"
            )

    ac_units_json: dict[str, dict[str, Any]] = {}
    for n in sorted(net.nodes, key=lambda x: x.id):
        if not RoomArea.is_ac_component(n.component):
            continue
        sh = _ac_share(n)
        fl = node_fed_loads.get(n.id)
        ac_units_json[n.id] = {
            "component": n.component.value,
            "room_id": None if sh is None else sh.room.id,
            "share_btu_per_hr": None if sh is None else sh.btu_per_hr,
            "unit_pk": None if sh is None else sh.unit.pk,
            "unit_nominal_btu_per_hr": (
                None if sh is None else sh.unit.nominal_btu_per_hr
            ),
            "exceeds_range": None if sh is None else sh.unit.exceeds_range,
            "input_w": None if sh is None else sh.input_w,
            "fed_watts": None if fl is None else fl.watts,
            "fed_input_w": None if fl is None else fl.input,
        }

    # ── 6. BOM, Fittings, Components, Equipment, Consumables ────────────────
    if sizing:
        drawn_bom = build_bom(
            net=net,
            sizing=sizing,
            calibration_by_sheet=calibrations,
            building=building,
            mounting=mounting,
            pressure_class_by_edge_id=fire_pipe_pressure_class_by_edge,
        )
        assumed_bom = [
            BomLine(
                service=ServiceType.hotWater,
                kind=EdgeKind.run,
                diameter_mm=round(k_default_recirc_return_diameter.in_millimeters),
                total_length=Length(sys.assumed_return_length_m),
                segment_count=1,
                material="PPR",
                tag="HWR-ASSUMED",
                assumed=True,
            )
            for sys in hot_water_recirc_systems
            if not sys.drawn_return and sys.assumed_return_length_m > 0.0
        ]
        bom_lines = [*drawn_bom, *assumed_bom]
        fittings_lines = build_fittings(
            net=net, sizing=sizing, building=building, mounting=mounting
        )
        pipe_chains = build_pipe_chains(
            net=net,
            sizing=sizing,
            calibration_by_sheet=calibrations,
            building=building,
            mounting=mounting,
        )
    else:
        bom_lines = []
        fittings_lines = []
        pipe_chains = []

    drawn_comp = build_component_takeoff(
        net=net, sizing=sizing, variant_by_node_id=prv_hose_valve_variants
    )
    assumed_comp = [
        ComponentLine(
            service=ServiceType.hotWater,
            component=NodeComponent.pump,
            size_label=f"{sys.design.pump.selected_motor.in_kilo_watts:.2f} kW",
            count=1,
            assumed=True,
        )
        for sys in hot_water_recirc_systems
        if not sys.drawn_return
        and not any(
            (nn := net.node_by_id(nid)) is not None
            and nn.component in (NodeComponent.pump, NodeComponent.boosterSet)
            for nid in sys.node_ids
        )
    ]
    component_takeoff = [*drawn_comp, *assumed_comp]

    duty_label_by_node: dict[str, str] = {}
    for nid, (motor_p, _) in equip_node_duties.items():
        duty_label_by_node[nid] = f"{motor_p.in_kilo_watts:.2f} kW"
    equipment_takeoff = build_equipment_takeoff(
        net=net, duty_by_node_id=duty_label_by_node
    )

    solvent_by_dn: dict[int, int] = {}
    threaded = 0
    for f in fittings_lines:
        joints = fitting_sockets(f.type) * f.count
        jm = join_method_for(f.service, f.material)
        if jm == PipeJoinMethod.solventWeld:
            solvent_by_dn[f.diameter_mm] = solvent_by_dn.get(f.diameter_mm, 0) + joints
        elif jm == PipeJoinMethod.threaded:
            threaded += joints
    for ch in pipe_chains:
        if ch.service.regime == FlowRegime.air:
            continue
        sections = math.ceil(ch.length_m / ch.stock_length_m)
        couplings = sections - 1 if sections > 1 else 0
        if couplings == 0:
            continue
        jm = join_method_for(ch.service, ch.material)
        if jm == PipeJoinMethod.solventWeld:
            solvent_by_dn[ch.diameter_mm] = (
                solvent_by_dn.get(ch.diameter_mm, 0) + couplings
            )
        elif jm == PipeJoinMethod.threaded:
            threaded += couplings
    seal_m = 0.0
    for e in net.edges:
        if e.kind != EdgeKind.run or e.service.regime != FlowRegime.air:
            continue
        s = sizing.get(e.id)
        if s is None:
            continue
        acc = compute_duct_accessories(e, s, edge_lengths_m.get(e.id, 0.0))
        if acc is not None:
            seal_m += acc.gasket_m
    consumables_est = estimate_consumables(
        solvent_joints_by_dn=solvent_by_dn,
        duct_seal_metres=seal_m,
        threaded_joints=threaded,
    )

    # ── 7. Electrical Section ───────────────────────────────────────────────
    (
        elec_panels,
        elec_warnings,
        elec_unfed,
        elec_place_defects,
        has_elec_panels,
        elec_dict,
    ) = _solve_electrical_section(
        doc,
        net,
        mep_duty_binding,
        pump_duty=pump_duty,
        supply_mover_duties=supply_mover_duties,
        transfer_pump_node_ids=transfer_pump_ids,
        ejector_duties=ejector_duties,
        hw_circulator_duties=hw_circulator_duties,
        fire_pump_basis_by_node=fire_pump_basis_by_node,
        fire_pump_duty=fire_pump_duty_res,
        fire_jockey_duty=fire_jockey_duty_res,
        supply_fan_duties_by_root=supply_fan_duties_by_root,
        exhaust_fan_duties_by_root=exhaust_fan_duties_by_root,
        duct_fan=duct_fan,
        exhaust_fan=exhaust_fan,
        room_sizing=room_sizing,
        water_heater_designs=water_heater_designs,
        cooling_load_method=cooling_load_method,
    )

    # ── 8. Assemble MepSolveResult + Design Issues + Compliance ─────────────
    res = MepSolveResult(
        document=doc,
        sizing_network=net,
        document_control=doc_control,
        feed_strategy=feed_strategy,
        cooling_load_method=cooling_load_method,
        edge_lengths_m=edge_lengths_m,
        edge_fixture_units=edge_fixture_units_sorted,
        edge_sizing=sizing,
        node_elevations_m=node_elevations_m,
        parallel_leg_edge_ids=parallel_legs,
        check_valve_feeds_ring=check_valve_feeds_ring,
        check_valve_ambiguous=check_valve_ambiguous,
        mover_against_balance=mover_against_balance,
        disagreeing_set_movers=disagreeing_set_movers,
        sprinkler_feed_enlarged_edge_ids=sprinkler_feed_enlarged_ids,
        target_residual=target_res,
        gravity_downfeed_drawn=gravity_downfeed_drawn,
        downfeed_tank_elevation=downfeed_tank_elevation,
        upfeed_basis=upfeed_basis,
        upfeed_delivered=upfeed_delivered,
        downfeed_unboosted=downfeed_unboosted,
        downfeed_delivered=downfeed_delivered,
        upfeed_sni_floors=upfeed_sni_floors,
        downfeed_sni_floors=downfeed_sni_floors,
        upfeed_sni_minimum_residual=upfeed_sni_min_res,
        downfeed_sni_minimum_residual=downfeed_sni_min_res,
        upfeed_over_pressure=upfeed_over,
        downfeed_over_pressure=downfeed_over,
        primary_supply_pump_node_id=primary_supply_pump_node_id,
        pump_duty=pump_duty,
        supply_mover_duties=supply_mover_duties,
        transfer_pump_node_ids=transfer_pump_ids,
        zones=zones,
        zone_statics=zone_statics,
        downfeed_zone_groups=zone_groups,
        auto_tank_capacities=auto_tanks,
        tank_fills=tank_fills,
        daily_demand_litres=daily_demand_l,
        water_reserve=water_reserve,
        mains_pressure_checks=mains_pressure_checks,
        fire_hazard=fire_hazard,
        per_head_k_factor=per_head_k_factor,
        sprinkler_head_drawn=sprinkler_head_drawn,
        sprinkler_design=sprinkler_design,
        sprinkler_remote_area=sprinkler_remote,
        sprinkler_pump_check=sprinkler_pump_check,
        standpipe_design_advisory=standpipe_advisory,
        report_standpipe_design=report_standpipe_design,
        fire_system_bases=fire_system_bases,
        fire_all_gravity_fed=fire_all_gravity_fed,
        fire_rated_point=fire_rated_point,
        fire_pump_rating=fire_pump_rating,
        fire_pump_duty=fire_pump_duty_res,
        fire_jockey_duty=fire_jockey_duty_res,
        fire_zone_chain=fire_zone_chain,
        fire_break_tank_ids=fire_break_tank_ids,
        fire_break_tank_checks=fire_break_tank_checks,
        fire_zone_lines=fire_zone_lines,
        fire_tank_reserves=fire_tank_reserves,
        fire_pressure_classes=fire_pressure_classes,
        fire_pipe_pressure_class_by_edge=fire_pipe_pressure_class_by_edge,
        fire_over_pressure=fire_over_pressure,
        standpipe_outlet_over_pressure=standpipe_outlet_over,
        prv_hose_valves=prv_hose_valves,
        air_systems_by_service=air_systems_by_service,
        air_balance=air_balance,
        air_unsized=air_unsized,
        air_over_capacity=air_over_capacity,
        air_velocity_checks=air_velocity_checks,
        water_velocity_checks=water_velocity_checks,
        over_capacity_edges=over_capacity_edges,
        below_code_minimum_edges=below_code_minimum_edges,
        self_cleansing_defects=self_cleansing_defects,
        demand_curve_extrapolated_edges=demand_curve_extrapolated_edges,
        loop_unbalanced_edges=loop_unbalanced_edges,
        drainage_advisories=drain_advisories,
        supply_fan_duties_by_root=supply_fan_duties_by_root,
        exhaust_fan_duties_by_root=exhaust_fan_duties_by_root,
        duct_fan=duct_fan,
        exhaust_fan=exhaust_fan,
        room_sizing=room_sizing,
        room_air_headlines=room_air_headlines,
        room_cooling_loads=room_cooling_loads,
        ac_units=ac_units_json,
        water_heater_designs=water_heater_designs,
        hot_water_recirc_systems=hot_water_recirc_systems,
        hot_water_recirc=hot_water_recirc,
        hot_water_assumed_return=hot_water_assumed_return,
        hot_water_legionella_temp_c=hot_water_legionella_temp_c,
        mep_duty_binding=mep_duty_binding,
        bom_lines=bom_lines,
        fittings_lines=fittings_lines,
        component_takeoff=component_takeoff,
        equipment_takeoff=equipment_takeoff,
        consumables_estimate=consumables_est,
        electrical_panels=elec_panels,
        electrical_warnings=elec_warnings,
        electrical_unfed_panels=elec_unfed,
        electrical_placement_defects=elec_place_defects,
        has_electrical_panels=has_elec_panels,
        electrical_dict=elec_dict,
        standards_profile=bundle.profile_id,
    )

    issues = collect_design_issues(res, locale=locale)
    acks_map = {a.key: a for a in settings.acknowledged_issues}
    ack_keys = set(acks_map.keys())
    nothing_designed = (
        not net.nodes and not net.edges and not rooms and not has_elec_panels
    )
    pressure_judged = (
        upfeed_delivered is not None
        or (gravity_downfeed_drawn and downfeed_delivered is not None)
    )
    compliance = build_compliance_summary_from(
        issues=issues,
        electrical_warnings=elec_warnings,
        date="",
        acknowledged=ack_keys,
        acks=acks_map,
        nothing_designed=nothing_designed,
        no_sheets=not doc.sheets,
        no_panels=not has_elec_panels,
        pressure_judged=pressure_judged,
    )
    res.design_issues = issues
    res.compliance = compliance
    return res


export_camel_aliases(globals())
