"""Network sizing dispatcher — turns a drawn Network + demands into a sized pipe/duct per edge.

Ported verbatim from packages/mechx_engine/lib/sizing/network_sizing.dart.
Routes each edge to the correct §7 code path (pressurized / gravity / air),
performing tree accumulation, Hardy–Cross loop balancing, check-valve directional
cutting and envelope solving, sanitary DFU & vent stack rules, storm downpipe vs
collector sizing, fire standpipe/sprinkler/pump-room/break-tank/FDC/test-line rules,
and W-1..W-3 tank-fill rules.
"""
from __future__ import annotations

import functools
import math
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ..geometry.building import BuildingLevels, MountingHeights
from ..geometry.calibration import ScaleCalibration
from ..hydraulics import velocity_from_flow
from ..network.biconnected import cycle_blocks
from ..network.hardy_cross import balance_flows
from ..network.network import (
    EdgeKind,
    FlowRegime,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    draw_order_compare,
    edge_length,
    is_inline_device_component,
    is_non_demand_terminal,
    is_supply_inlet_component,
    natural_id_compare,
    node_elevation,
    run_pixel_length,
)
from ..standards.sni import FlushSystem, SniProfile
from ..units import Diameter, FlowRate
from . import water_supply_sizing as water
from ._ns_basics import (
    ParentLink,
    SpanningTree,
    _K_DIAMETER_EPS_M,
    _accumulate_on_tree,
    _accumulateOnTree,
    _floor_zero_balanced_loop_edges,
    _floorZeroBalancedLoopEdges,
    accumulate_fixture_units,
    accumulate_flows,
    accumulateFixtureUnits,
    accumulateFlows,
    apply_size_override,
    applySizeOverride,
    service_spanning_tree,
    serviceSpanningTree,
    size_edge,
    size_network,
    sizeEdge,
    sizeNetwork,
)
from ._ns_roots import (
    FireHopSources,
    _fire_rank_component,
    _fireRankComponent,
    _gravity_outfalls,
    _gravityOutfalls,
    _is_fire_mover,
    _is_terminal_air_unit,
    _isFireMover,
    _isTerminalAirUnit,
    _mirror_peer_pump_rooms_across_services,
    _mirrorPeerPumpRoomsAcrossServices,
    _mover_sides,
    _mover_suction_start,
    _moverSides,
    _moverSuctionStart,
    _note_riser_ends,
    _noteRiserEnds,
    _pick_component_root,
    _pickComponentRoot,
    _riser_top_spans,
    _riserTopSpans,
    _supply_plant_rank,
    _supplyPlantRank,
    ejector_pit_ids_for,
    ejectorPitIdsFor,
    fire_hop_sources,
    fire_service_join_nodes,
    fire_source_hops,
    fireHopSources,
    fireServiceJoinNodes,
    fireSourceHops,
    is_terminal_air_unit,
    isTerminalAirUnit,
    service_component_roots,
    serviceComponentRoots,
    supply_plant_rank,
    supplyPlantRank,
)
from ._types import (
    DuctShape,
    DuctSizingMethod,
    EdgeSizing,
    SizingContext,
    dual_dataclass,
    dual_kwargs,
    export_camel_aliases,
    fire_minimum_diameter,
    fireMinimumDiameter,
    k_default_leaf_dfu,
    kDefaultLeafDfu,
    same_bent_pipe_legs,
    sameBentPipeLegs,
)

try:
    from ._ns_check_valves import (
        CheckValveAmbiguity,
        _CheckValvePlan,
        _classify_loop_check_valves,
        _classifyLoopCheckValves,
        _Cv,
        _is_forest,
        _isForest,
        _jockey_leg_edges,
        _jockeyLegEdges,
        _MoverLeg,
        jockey_leg_edge_ids,
        jockeyLegEdgeIds,
    )
except ImportError:  # pragma: no cover - loaded lazily while helper finishes
    pass

try:
    from ._ns_sanitary_vent import (
        FireTestLine,
        _bridge_far_side_sums,
        _bridgeFarSideSums,
        _clamp_drainage_stacks_to_branches,
        _clamp_gravity_no_reducer,
        _clampDrainageStacksToBranches,
        _clampGravityNoReducer,
        _floor_relief_vents,
        _floor_vent_stack_lengths,
        _floorReliefVents,
        _floorVentStackLengths,
        _is_dn50_trap_node,
        _is_water_closet_node,
        _isDn50TrapNode,
        _isWaterClosetNode,
        _sanitary_edge_sizing,
        _sanitaryEdgeSizing,
        _size_sanitary_edge,
        _sizeSanitaryEdge,
        _StandbyLeg,
        _uniform_vent_stacks,
        _uniformVentStacks,
        air_open_boundary_leaves,
        airOpenBoundaryLeaves,
        fire_test_line_chains,
        fireTestLineChains,
        flush_system_for_root,
        flushSystemForRoot,
    )
except ImportError:  # pragma: no cover - loaded lazily while helper finishes
    pass


@dual_dataclass
class _EnvelopeScenarioResult:
    flows: dict[str, FlowRate]
    from_map: dict[str, str]
    units: dict[str, float]
    ring: set[str]
    amb: dict[str, Any]
    against: set[str]
    mover_against: set[str]
    unbalanced: set[str]
    parallel: set[str]


@dual_kwargs
def auto_size_network(
    net: Network,
    ctx: SizingContext,
    *,
    leaf_demand: Mapping[ServiceType, FlowRate],
    leaf_fixture_units: Mapping[ServiceType, float] | None = None,
    node_fixture_units: Mapping[str, float] | None = None,
    node_drainage_units: Mapping[str, float] | None = None,
    node_flow_demand: Mapping[str, FlowRate] | None = None,
    size_overrides: Mapping[str, Diameter] | None = None,
    sprinkler_demand_cap: FlowRate | None = None,
    hydrant_design_flow: FlowRate | None = None,
    flush_system: FlushSystem = FlushSystem.flushTank,
    flush_valve_node_ids: set[str] | frozenset[str] = frozenset(),
    building: BuildingLevels | None = None,
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    mounting: MountingHeights = MountingHeights(),
    water_closet_node_ids: set[str] | frozenset[str] = frozenset(),
    fixture_units_out: dict[str, float] | None = None,
    parallel_leg_edge_ids_out: set[str] | None = None,
    check_valve_feeds_ring_out: set[str] | None = None,
    check_valve_ambiguous_out: dict[str, Any] | None = None,
    check_valve_against_pump_out: set[str] | None = None,
    mover_against_balance_out: set[str] | None = None,
    disagreeing_set_movers_out: set[str] | None = None,
    air_intake_leaves_out: set[str] | None = None,
    jockey_leg_flows: Mapping[str, FlowRate] | None = None,
    profile: Any = None,
) -> dict[str, EdgeSizing]:
    """Auto-size the whole drawn network with a default demand policy."""
    from . import ejector
    from . import fire_pump_suction as firesuction
    from ._ns_check_valves import jockey_leg_edge_ids
    from ._ns_sanitary_vent import _sanitary_edge_sizing, fire_test_line_chains
    from .fire_index_friction import is_fire_service

    overrides = dict(size_overrides) if size_overrides else {}
    jockey_flows = dict(jockey_leg_flows) if jockey_leg_flows else {}

    sets = (
        ejector.duplex_ejector_sets(net)
        if any(e.service == ServiceType.drainage for e in net.edges)
        else []
    )
    standby_ids: set[str] = {
        eid for st in sets for leg in st.standby for eid in leg.edge_ids
    }
    rated_flow_by_pump: dict[str, FlowRate] = {}

    test_lines = (
        fire_test_line_chains(
            net,
            elevation_of=(
                None
                if building is None
                else (lambda n: node_elevation(n, building, mounting).meters)
            ),
        )
        if any(is_fire_service(e.service) for e in net.edges)
        else []
    )
    test_line_ids: set[str] = {eid for t in test_lines for eid in t.edge_ids}
    fire_net = (
        net
        if not test_line_ids
        else Network(
            nodes=net.nodes,
            edges=[e for e in net.edges if e.id not in test_line_ids],
        )
    )
    solve_net = (
        net
        if (not standby_ids and not test_line_ids)
        else Network(
            nodes=net.nodes,
            edges=[
                e
                for e in net.edges
                if e.id not in standby_ids and e.id not in test_line_ids
            ],
        )
    )

    result = _auto_size_network_core(
        solve_net,
        ctx,
        leaf_demand=leaf_demand,
        leaf_fixture_units=leaf_fixture_units,
        node_fixture_units=node_fixture_units,
        node_drainage_units=node_drainage_units,
        node_flow_demand=node_flow_demand,
        size_overrides=overrides,
        sprinkler_demand_cap=sprinkler_demand_cap,
        hydrant_design_flow=hydrant_design_flow,
        flush_system=flush_system,
        flush_valve_node_ids=flush_valve_node_ids,
        building=building,
        calibration_by_sheet=calibration_by_sheet,
        mounting=mounting,
        water_closet_node_ids=water_closet_node_ids,
        fixture_units_out=fixture_units_out,
        parallel_leg_edge_ids_out=parallel_leg_edge_ids_out,
        check_valve_feeds_ring_out=check_valve_feeds_ring_out,
        check_valve_ambiguous_out=check_valve_ambiguous_out,
        check_valve_against_pump_out=check_valve_against_pump_out,
        mover_against_balance_out=mover_against_balance_out,
        disagreeing_set_movers_out=disagreeing_set_movers_out,
        air_intake_leaves_out=air_intake_leaves_out,
        jockey_leg_flows=jockey_flows,
        fire_pump_rated_flow_out=rated_flow_by_pump,
        profile=profile,
    )

    jockey_edge_ids: set[str] = {
        eid for jid in jockey_flows for eid in jockey_leg_edge_ids(fire_net, jid)
    }
    overridden_keys = set(overrides.keys())
    jockey_stop_nodes = set(jockey_flows.keys())

    _mirror_peer_pump_rooms_across_services(
        fire_net,
        result,
        jockey_leg_flows=jockey_flows,
        overridden=overridden_keys,
        parallel_leg_edge_ids_out=parallel_leg_edge_ids_out,
    )
    firesuction.raise_yard_hydrant_mains(
        fire_net,
        result,
        ctx,
        overridden=overridden_keys,
        exclude_edge_ids=jockey_edge_ids,
        stop_node_ids=jockey_stop_nodes,
    )
    firesuction.raise_fire_pump_suction_and_discharge(
        fire_net,
        result,
        overridden=overridden_keys,
        exclude_edge_ids=jockey_edge_ids,
        stop_node_ids=jockey_stop_nodes,
        rated_flow_by_pump=rated_flow_by_pump,
    )

    # Fire pump test lines carry no fire-event flow: sized at zero flow on fire pipe min.
    for t in test_lines:
        frm = t.join_id
        for eid in t.edge_ids:
            e = net.edge_by_id(eid)
            assert e is not None
            r = water.size_for_flow(
                flow=FlowRate(0.0),
                max_velocity=ctx.max_fire_velocity,
                material=ctx.pipe_material,
                min_diameter=ctx.fire_minimum_for(e),
            )
            sized = EdgeSizing(
                edge_id=eid,
                service=e.service,
                flow=FlowRate(0.0),
                diameter=r.diameter,
                velocity=r.velocity,
                flow_from_id=frm,
            )
            ov = overrides.get(eid)
            result[eid] = (
                sized
                if ov is None
                else apply_size_override(sized, ov, ctx=ctx, edge=e).with_flow_from(frm)
            )
            frm = e.to_id if e.from_id == frm else e.from_id

    if not any(e.service == ServiceType.drainage for e in net.edges):
        return result

    min_bore = ejector.k_ejector_force_main_min_bore_mm
    leaving: dict[str, list[NetEdge]] = {}
    for e in solve_net.edges:
        if e.service != ServiceType.drainage:
            continue
        es = result.get(e.id)
        frm_id = es.flow_from_id if es is not None else None
        if frm_id is not None:
            leaving.setdefault(frm_id, []).append(e)

    def floor_edge(edge: NetEdge, *, force_main: bool) -> None:
        eid = edge.id
        sized = result.get(eid)
        if (
            sized is None
            or sized.service != ServiceType.drainage
            or sized.diameter.in_millimeters >= min_bore - 1e-9
        ):
            return
        if eid in overrides:
            if not force_main:
                result[eid] = sized.with_gravity_flags(below_minimum=True)
            return
        raised = _sanitary_edge_sizing(
            edge,
            Diameter.mm(min_bore),
            ctx,
            code_minimum=Diameter.mm(min_bore),
            over_capacity=sized.over_capacity,
        )
        result[eid] = (
            raised.with_gravity_flags(
                raised=(sized.stack_raised_for_branch if force_main else True)
            )
            .with_loop_unbalanced(sized.loop_unbalanced)
            .with_flow_from(sized.flow_from_id)
        )

    for pump_id in ejector.drawn_ejector_pump_ids(solve_net):
        steps = ejector.ejector_force_main_steps(solve_net, pump_id)
        for step in steps:
            floor_edge(step.edge, force_main=True)
        if not steps:
            continue
        step_ids = {s.edge.id for s in steps}
        at = steps[-1].to
        seen_nodes: set[str] = {pump_id}
        while at not in seen_nodes:
            seen_nodes.add(at)
            out_edges = [e for e in leaving.get(at, ()) if e.id not in step_ids]
            if len(out_edges) != 1:
                break
            e = out_edges[0]
            floor_edge(e, force_main=False)
            at = e.to_id if e.from_id == at else e.from_id

    for st in sets:
        duty = st.duty

        def duty_at(ids: list[str] | tuple[str, ...], i: int) -> EdgeSizing | None:
            if not ids:
                return None
            return result.get(ids[i if i < len(ids) else len(ids) - 1])

        def mirror(
            eid: str,
            from_id: str,
            src: EdgeSizing | None,
            src_id: str | None,
        ) -> None:
            edge = net.edge_by_id(eid)
            if src is None or edge is None:
                return
            m = EdgeSizing(
                edge_id=eid,
                service=edge.service,
                flow=src.flow,
                diameter=src.diameter,
                velocity=src.velocity,
                width=src.width,
                height=src.height,
                over_capacity=src.over_capacity,
                stack_raised_for_branch=src.stack_raised_for_branch,
                flow_from_id=from_id,
                self_cleansing_ok=src.self_cleansing_ok,
                loop_unbalanced=src.loop_unbalanced,
                demand_curve_extrapolated=src.demand_curve_extrapolated,
                below_code_minimum=src.below_code_minimum,
            )
            ov = overrides.get(eid)
            if ov is not None:
                m = apply_size_override(
                    m,
                    ov,
                    ctx=ctx,
                    edge=edge,
                    code_minimum=m.diameter,
                    minimum_compliant=m.diameter,
                ).with_flow_from(from_id)
            result[eid] = m
            if src_id is not None and fixture_units_out is not None:
                u = fixture_units_out.get(src_id)
                if u is not None:
                    fixture_units_out[eid] = u
            if parallel_leg_edge_ids_out is not None:
                parallel_leg_edge_ids_out.add(eid)

        for leg in st.standby:
            for i in range(len(leg.pit_edge_ids)):
                src_ids = duty.pit_edge_ids
                src_id = src_ids[i if i < len(src_ids) else len(src_ids) - 1]
                mirror(leg.pit_edge_ids[i], leg.pit_from_ids[i], result.get(src_id), src_id)
            for i in range(len(leg.discharge_edge_ids)):
                src_ids = duty.discharge_edge_ids
                src_id = (
                    None
                    if not src_ids
                    else src_ids[i if i < len(src_ids) else len(src_ids) - 1]
                )
                mirror(
                    leg.discharge_edge_ids[i],
                    leg.discharge_from_ids[i],
                    duty_at(src_ids, i),
                    src_id,
                )

    return result


@dual_kwargs
def _auto_size_network_core(
    net: Network,
    ctx: SizingContext,
    *,
    leaf_demand: Mapping[ServiceType, FlowRate],
    leaf_fixture_units: Mapping[ServiceType, float] | None = None,
    node_fixture_units: Mapping[str, float] | None = None,
    node_drainage_units: Mapping[str, float] | None = None,
    node_flow_demand: Mapping[str, FlowRate] | None = None,
    size_overrides: Mapping[str, Diameter] | None = None,
    sprinkler_demand_cap: FlowRate | None = None,
    hydrant_design_flow: FlowRate | None = None,
    flush_system: FlushSystem = FlushSystem.flushTank,
    flush_valve_node_ids: set[str] | frozenset[str] = frozenset(),
    building: BuildingLevels | None = None,
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    mounting: MountingHeights = MountingHeights(),
    water_closet_node_ids: set[str] | frozenset[str] = frozenset(),
    fixture_units_out: dict[str, float] | None = None,
    parallel_leg_edge_ids_out: set[str] | None = None,
    check_valve_feeds_ring_out: set[str] | None = None,
    check_valve_ambiguous_out: dict[str, Any] | None = None,
    check_valve_against_pump_out: set[str] | None = None,
    mover_against_balance_out: set[str] | None = None,
    disagreeing_set_movers_out: set[str] | None = None,
    air_intake_leaves_out: set[str] | None = None,
    jockey_leg_flows: Mapping[str, FlowRate] | None = None,
    fire_pump_rated_flow_out: dict[str, FlowRate] | None = None,
    profile: Any = None,
) -> dict[str, EdgeSizing]:
    from . import drainage_sizing as drain
    from . import storm_sizing as storm
    from ._ns_check_valves import (
        _classify_loop_check_valves,
        _is_forest,
        _jockey_leg_edges,
    )
    from ._ns_sanitary_vent import (
        _bridge_far_side_sums,
        _clamp_drainage_stacks_to_branches,
        _clamp_gravity_no_reducer,
        _floor_relief_vents,
        _floor_vent_stack_lengths,
        _is_dn50_trap_node,
        _is_water_closet_node,
        _size_sanitary_edge,
        _uniform_vent_stacks,
    )
    from .fire_index_friction import (
        FireSystem,
        fire_fill_destination_tank,
        fire_rating_systems,
        fire_system_design_flow,
        fire_system_has_terminal,
        fire_transfer_destination_tank,
        fire_transfer_fed_flow,
        fire_transfer_fed_systems,
        is_fire_service,
        is_fire_system_boundary,
    )
    from .fire_sprinkler import k_min_sprinkler_pipe_diameter_mm
    from .fire_standpipe import (
        StandpipeClass,
        k_fdc_min_bore_mm,
        k_yard_hydrant_flow_lps,
        parallel_standpipe_count,
        standpipe_flow,
    )
    from .fire_zones import fire_fill_path_edge_ids
    from .tank_fill import tank_fill_flow

    leaf_fu_map = dict(leaf_fixture_units) if leaf_fixture_units else {}
    node_fu_map = dict(node_fixture_units) if node_fixture_units else {}
    node_dfu_map = dict(node_drainage_units) if node_drainage_units else {}
    node_flow_map = dict(node_flow_demand) if node_flow_demand else {}
    overrides = dict(size_overrides) if size_overrides else {}
    cal_map = dict(calibration_by_sheet) if calibration_by_sheet else {}
    jockey_map = dict(jockey_leg_flows) if jockey_leg_flows else {}

    profile = profile if profile is not None else SniProfile()
    rating_systems = list(fire_rating_systems(net))
    fire_service_change_nodes = fire_service_join_nodes(net)

    def elevation_of(n: NetNode) -> float:
        return (
            node_elevation(n, building, mounting).meters
            if building is not None
            else float(n.floor_index)
        )

    fire_hops = fire_source_hops(net, elevation_of=elevation_of)
    fire_hop_seeds = fire_hop_sources(net, elevation_of=elevation_of)

    # Key FireSystem dictionaries by id(s) (matching Dart's identity-based Map<FireSystem, V>)
    transfer_tank: dict[int, str | None] = {
        id(s): (
            t.id if (t := fire_transfer_destination_tank(net, s, elevation_of)) is not None else None
        )
        for s in rating_systems
    }
    fill_tank: dict[int, str | None] = {
        id(s): (
            t.id if (t := fire_fill_destination_tank(net, s, elevation_of)) is not None else None
        )
        for s in rating_systems
    }

    def destination_tank_of(s: FireSystem) -> str | None:
        tt = transfer_tank.get(id(s))
        return tt if tt is not None else fill_tank.get(id(s))

    def is_class_ii(s: FireSystem) -> bool:
        tank = transfer_tank.get(id(s))
        if tank is None:
            return bool(s.has_hydrant and s.standpipe_class(net) == StandpipeClass.classII)
        fed = fire_transfer_fed_systems(
            net,
            s,
            tank,
            rating_systems,
            destination_tank_of=destination_tank_of,
        )
        return bool(fed) and all(is_class_ii(fs) for fs in fed)

    owners_of: dict[str, list[FireSystem]] = {}
    for s in rating_systems:
        for e in s.edges:
            owners_of.setdefault(e.id, []).append(s)

    class_ii_hydrant_edge_ids: set[str] = {
        e.id
        for e in net.edges
        if e.service == ServiceType.fireHydrant
        and bool(owners_of.get(e.id))
        and all(is_class_ii(s) for s in owners_of[e.id])
    }
    if class_ii_hydrant_edge_ids:
        ctx = ctx.with_hose_station_edges(
            set(ctx.hose_station_edge_ids) | class_ii_hydrant_edge_ids
        )

    all_flows: dict[str, FlowRate] = {}
    zero_balanced_edge_ids: set[str] = set()
    sanitary: dict[str, EdgeSizing] = {}
    storm_sizing: dict[str, EdgeSizing] = {}
    loop_unbalanced_edges: set[str] = set()
    demand_extrapolated_edges: set[str] = set()
    edge_flow_from: dict[str, str] = {}
    fill_edge_flow_from: dict[str, str] = {}

    def is_water_supply(s: ServiceType) -> bool:
        return s in (ServiceType.coldWater, ServiceType.hotWater)

    cold_nodes: set[str] = set()
    hot_nodes: set[str] = set()
    for e in net.edges:
        if e.service == ServiceType.coldWater:
            cold_nodes.add(e.from_id)
            cold_nodes.add(e.to_id)
        elif e.service == ServiceType.hotWater:
            hot_nodes.add(e.from_id)
            hot_nodes.add(e.to_id)

    dual_supply_nodes: set[str] = {
        nid
        for nid in (cold_nodes & hot_nodes)
        if (nn := net.node_by_id(nid)) is None or nn.role != NodeRole.plant
    }
    dual_factor: float = profile.dual_supply_fixture_unit_factor.value

    heater_hot_units: dict[str, float] = {}
    heater_hot_fixtures: dict[str, dict[str, float]] = {}

    def is_sanitary(s: ServiceType) -> bool:
        return s in (ServiceType.drainage, ServiceType.vent)

    services: list[ServiceType] = []
    seen_services: set[ServiceType] = set()
    for e in net.edges:
        if e.service not in seen_services:
            seen_services.add(e.service)
            services.append(e.service)
    if ServiceType.hotWater in services and ServiceType.coldWater in services:
        services.remove(ServiceType.hotWater)
        services.insert(services.index(ServiceType.coldWater), ServiceType.hotWater)
    if ServiceType.vent in services:
        services.remove(ServiceType.vent)
        services.append(ServiceType.vent)

    drainage_through_dfu: dict[str, float] = {}
    drainage_parent_node: dict[str, str] = {}

    for service in services:
        service_flush_default = (
            FlushSystem.flushTank if service == ServiceType.hotWater else flush_system
        )
        demand = leaf_demand.get(service, FlowRate(0.0))
        use_ubap = is_water_supply(service) and (service in leaf_fu_map)
        fu_per_leaf = float(leaf_fu_map.get(service, 0.0))
        svc_fixture_units: dict[str, float] = (
            {
                **node_fu_map,
                **{
                    hk: node_fu_map.get(hk, 0.0) + hv
                    for hk, hv in heater_hot_units.items()
                },
            }
            if (service == ServiceType.coldWater and heater_hot_units)
            else node_fu_map
        )

        def note_heater(root_id: str, units_map: Mapping[str, float]) -> None:
            if service != ServiceType.hotWater:
                return
            if root_id not in cold_nodes:
                return
            rn = net.node_by_id(root_id)
            if rn is None or rn.role != NodeRole.plant:
                return
            total = 0.0
            fixtures: dict[str, float] = {}
            for uk, uv in units_map.items():
                if uv <= 0.0:
                    continue
                total += uv
                if uk in dual_supply_nodes and dual_factor > 0.0:
                    fixtures[uk] = uv / dual_factor
            if total <= 0.0:
                return
            heater_hot_units[root_id] = heater_hot_units.get(root_id, 0.0) + total
            heater_hot_fixtures.setdefault(root_id, {}).update(fixtures)

        adjacency: dict[str, list[tuple[str, str]]] = {}
        nodes_list: list[str] = []
        nodes_set: set[str] = set()
        drawn_from_ids: set[str] = set()
        riser_end_ids: set[str] = set()
        riser_uppers: set[str] = set()
        riser_lowers: set[str] = set()
        for e in net.edges:
            if e.service != service:
                continue
            drawn_from_ids.add(e.from_id)
            if e.kind == EdgeKind.riser:
                riser_end_ids.add(e.from_id)
                riser_end_ids.add(e.to_id)
                _note_riser_ends(net, e, riser_uppers, riser_lowers)
            for ep in (e.from_id, e.to_id):
                if ep not in nodes_set:
                    nodes_set.add(ep)
                    nodes_list.append(ep)
            adjacency.setdefault(e.from_id, []).append((e.id, e.to_id))
            adjacency.setdefault(e.to_id, []).append((e.id, e.from_id))

        def degree(nid: str) -> int:
            return len(adjacency.get(nid, ()))

        def role_of(nid: str) -> NodeRole | None:
            nn = net.node_by_id(nid)
            return nn.role if nn is not None else None

        def bears_default_demand(nid: str) -> bool:
            node = net.node_by_id(nid)
            comp = node.component if node is not None else None
            if (
                is_non_demand_terminal(comp)
                or is_inline_device_component(comp)
                or is_supply_inlet_component(comp)
            ):
                return False
            if node is not None and node.role == NodeRole.plant:
                return False
            if (
                is_fire_service(service)
                and node is not None
                and node.role != NodeRole.fixture
                and node.component is None
                and nid in fire_service_change_nodes
            ):
                return False
            if degree(nid) == 1:
                return True
            return node is not None and node.role == NodeRole.fixture

        vent_seeds: dict[str, float] = {}
        if service == ServiceType.vent and drainage_through_dfu:
            ties = [nid for nid in nodes_list if nid in drainage_through_dfu]
            ties_set = set(ties)

            def drain_riser_between(a: str, b: str) -> bool:
                return any(
                    e.service == ServiceType.drainage
                    and e.kind == EdgeKind.riser
                    and ((e.from_id == a and e.to_id == b) or (e.from_id == b and e.to_id == a))
                    for e in net.edges
                )

            def stack_base(t: str) -> str:
                cur = t
                seen_sb: set[str] = {t}
                while True:
                    nxt = drainage_parent_node.get(cur)
                    if (
                        nxt is None
                        or nxt not in drainage_through_dfu
                        or not drain_riser_between(cur, nxt)
                        or nxt in seen_sb
                    ):
                        return cur
                    seen_sb.add(nxt)
                    cur = nxt

            def root_ward_tie(t: str) -> str | None:
                up = drainage_parent_node.get(t)
                seen_rw: set[str] = {t}
                while up is not None and up not in ties_set and up not in seen_rw:
                    seen_rw.add(up)
                    up = drainage_parent_node.get(up)
                return up if (up is not None and up in ties_set) else None

            for t in ties:
                vent_seeds[t] = (
                    drainage_through_dfu[stack_base(t)]
                    if root_ward_tie(t) is None
                    else drainage_through_dfu[t]
                )
            for t in ties:
                up = root_ward_tie(t)
                if up is not None:
                    vent_seeds[up] = vent_seeds[up] - drainage_through_dfu[t]
            for tk, tv in list(vent_seeds.items()):
                vent_seeds[tk] = 0.0 if tv <= 1e-9 else tv

        drainage_units_for_service: dict[str, float] = (
            node_dfu_map if not vent_seeds else {**node_dfu_map, **vent_seeds}
        )

        explicit_demand_keys: set[str] = (
            set(drainage_units_for_service.keys())
            if is_sanitary(service)
            else (set(svc_fixture_units.keys()) if use_ubap else set(node_flow_map.keys()))
        )

        riser_tops = riser_uppers - riser_lowers
        riser_top_span = (
            _riser_top_spans(net, service, riser_tops)
            if service == ServiceType.vent
            else {}
        )

        def pick_root(component: list[str], leaves: list[str]) -> str:
            return _pick_component_root(
                component=component,
                leaves=leaves,
                degree=degree,
                role_of=role_of,
                demand_keys=explicit_demand_keys,
                service=service,
                node_of=net.node_by_id,
                drawn_from_ids=drawn_from_ids,
                riser_end_ids=riser_end_ids,
                riser_top_ids=riser_tops,
                riser_top_span=riser_top_span,
                ejector_pit_ids=ejector_pit_ids_for(net, service),
                fire_source_hops_map=fire_hops,
                fire_join_ids=fire_service_change_nodes,
                fire_discharge_only_ids={
                    **fire_hop_seeds.discharge_only,
                    **fire_hop_seeds.break_tanks,
                },
                fire_suction_tank_ids=(
                    fire_hop_seeds.suction_tanks if is_fire_service(service) else set()
                ),
                cold_makeup_ids=(cold_nodes if service == ServiceType.hotWater else set()),
                neighbours_of=lambda nid: [l[1] for l in adjacency.get(nid, ())],
            )

        load_free_set: set[str] = set()

        def terminal_map(
            component: list[str],
            root_id: str,
            explicit: Mapping[str, Any],
            default_for_leaf: Any,
        ) -> dict[str, Any]:
            out_tm: dict[str, Any] = {}
            for nid in component:
                if nid == root_id or nid in load_free_set:
                    continue
                if nid in explicit and explicit[nid] is not None:
                    out_tm[nid] = explicit[nid]
                elif bears_default_demand(nid):
                    out_tm[nid] = default_for_leaf
            return out_tm

        seen: set[str] = set()
        for start in nodes_list:
            if start in seen:
                continue
            component: list[str] = []
            stack: list[str] = [start]
            seen.add(start)
            while stack:
                nid = stack.pop()
                component.append(nid)
                for _eid, other in adjacency.get(nid, ()):
                    if other not in seen:
                        seen.add(other)
                        stack.append(other)

            leaves = [nid for nid in component if degree(nid) == 1]
            picked_root = pick_root(component, leaves)
            regime = service.regime

            per_pipe_flush = (
                service != ServiceType.hotWater and bool(flush_valve_node_ids)
            )
            service_flush = (
                service_flush_default
                if not per_pipe_flush
                else (
                    FlushSystem.flushValve
                    if any(nid in flush_valve_node_ids for nid in component)
                    else FlushSystem.flushTank
                )
            )

            def pipe_flush(serves_flush_valve: bool) -> FlushSystem:
                if not per_pipe_flush:
                    return service_flush
                return (
                    FlushSystem.flushValve if serves_flush_valve else FlushSystem.flushTank
                )

            outfalls = _gravity_outfalls(
                net=net,
                service=service,
                component=component,
                root=picked_root,
                degree=degree,
                demand_keys=explicit_demand_keys,
                incident=lambda nid: list(adjacency.get(nid, ())),
            )
            root = picked_root if not outfalls else outfalls[0]
            extra_roots = outfalls[1:] if len(outfalls) > 1 else []

            # Round 15 — PDAM fill branch into inline ground tank
            fill_leaves: set[str] = set()
            root_node_for_fill = net.node_by_id(root)
            if (
                regime == FlowRegime.pressurized
                and root_node_for_fill is not None
                and root_node_for_fill.component == NodeComponent.groundTank
                and degree(root) >= 2
            ):
                def is_mover_node(nid: str) -> bool:
                    nn = net.node_by_id(nid)
                    return nn is not None and nn.component in (
                        NodeComponent.pump,
                        NodeComponent.boosterSet,
                    )

                claimed: set[str] = {root}
                branches: list[tuple[list[str], dict[str, str]]] = []
                for first_eid, first_other in adjacency[root]:
                    if first_other in claimed:
                        continue
                    nodes_in_branch: list[str] = [first_other]
                    flow_from_b: dict[str, str] = {first_eid: first_other}
                    claimed.add(first_other)
                    bi = 0
                    while bi < len(nodes_in_branch):
                        bn = nodes_in_branch[bi]
                        bi += 1
                        for leid, lother in adjacency[bn]:
                            if lother == root or lother in claimed:
                                continue
                            claimed.add(lother)
                            nodes_in_branch.append(lother)
                            flow_from_b[leid] = lother
                    branches.append((nodes_in_branch, flow_from_b))
                if any(any(is_mover_node(bn) for bn in bnodes) for bnodes, _ in branches):
                    for bnodes, bff in branches:
                        if any(is_mover_node(bn) for bn in bnodes):
                            continue
                        if any(
                            role_of(bn) == NodeRole.fixture or bn in explicit_demand_keys
                            for bn in bnodes
                        ):
                            continue
                        for bn in bnodes:
                            if degree(bn) == 1 and role_of(bn) != NodeRole.plant:
                                fill_leaves.add(bn)
                        fill_edge_flow_from.update(bff)

            # Round 16 / 17 — AHU fresh-air intake chain (through inline dampers)
            air_intake_edges: dict[str, str] = {}
            air_intake_leaves: set[str] = set()
            if regime == FlowRegime.air and role_of(root) == NodeRole.plant:
                def is_intake_accessory(nid: str) -> bool:
                    nn = net.node_by_id(nid)
                    return (
                        nn is not None
                        and degree(nid) == 2
                        and nid not in explicit_demand_keys
                        and nn.component
                        in (
                            NodeComponent.motorizedDamper,
                            NodeComponent.volumeDamper,
                            NodeComponent.fireDamper,
                        )
                    )

                for leid, lother in adjacency.get(root, ()):
                    chain_ai: list[tuple[str, str]] = [(leid, lother)]
                    seen_ai: set[str] = {root, lother}
                    cur_ai = lother
                    via_ai = leid
                    while is_intake_accessory(cur_ai):
                        nxt_eid, nxt_other = next(
                            x for x in adjacency[cur_ai] if x[0] != via_ai
                        )
                        if nxt_other in seen_ai:
                            break
                        seen_ai.add(nxt_other)
                        chain_ai.append((nxt_eid, nxt_other))
                        via_ai = nxt_eid
                        cur_ai = nxt_other
                    ln = net.node_by_id(cur_ai)
                    if (
                        degree(cur_ai) == 1
                        and ln is not None
                        and ln.component is None
                        and ln.role == NodeRole.main
                        and cur_ai not in explicit_demand_keys
                    ):
                        air_intake_leaves.add(cur_ai)
                        for ceid, cnode in chain_ai:
                            air_intake_edges[ceid] = cnode

            def is_open_vtr(nid: str) -> bool:
                if nid == root or degree(nid) != 1 or nid in explicit_demand_keys:
                    return False
                node = net.node_by_id(nid)
                if node is None or node.component is not None or node.role != NodeRole.main:
                    return False
                e = net.edge_by_id(adjacency[nid][0][0])
                if e is None:
                    return False
                o = net.node_by_id(e.to_id if e.from_id == nid else e.from_id)
                if o is None:
                    return False
                if e.kind == EdgeKind.riser:
                    return o.floor_index < node.floor_index
                if o.floor_index != node.floor_index:
                    return False
                from_below = False
                for r_eid, r_other in adjacency.get(o.id, ()):
                    r_edge = net.edge_by_id(r_eid)
                    if r_edge is None or r_edge.kind != EdgeKind.riser:
                        continue
                    rn_other = net.node_by_id(r_other)
                    if rn_other is None:
                        continue
                    f = rn_other.floor_index
                    if f > o.floor_index:
                        return False
                    if f < o.floor_index:
                        from_below = True
                return from_below

            vent_terminals: set[str] = (
                {nid for nid in component if is_open_vtr(nid)}
                if service == ServiceType.vent
                else set()
            )
            load_free_set = set(outfalls) | fill_leaves | air_intake_leaves | vent_terminals
            if air_intake_leaves_out is not None:
                air_intake_leaves_out.update(air_intake_leaves)

            component_set = set(component)
            component_edges = [
                e
                for e in net.edges
                if e.service == service
                and e.from_id in component_set
                and e.to_id in component_set
            ]
            is_looped = len(component_edges) > len(component) - 1

            cv_node_ids: set[str] = set()
            mover_node_ids: set[str] = set()
            demand_node_ids: set[str] = set()
            if is_looped and regime == FlowRegime.pressurized:
                by_id = {n.id: n for n in net.nodes}
                ends: set[str] = set()
                for e in component_edges:
                    ends.add(e.from_id)
                    ends.add(e.to_id)
                for eid_n in ends:
                    nn = by_id.get(eid_n)
                    c = nn.component if nn is not None else None
                    if c == NodeComponent.checkValve:
                        cv_node_ids.add(eid_n)
                    if c in (
                        NodeComponent.pump,
                        NodeComponent.boosterSet,
                        NodeComponent.supplyFan,
                    ):
                        mover_node_ids.add(eid_n)
                    if eid_n != root and (
                        eid_n in explicit_demand_keys or bears_default_demand(eid_n)
                    ):
                        demand_node_ids.add(eid_n)

            return_chain_keys: set[str] = set()

            def fire_node_order(a: str, b: str) -> int:
                na, nb = net.node_by_id(a), net.node_by_id(b)
                if na is None or nb is None:
                    return natural_id_compare(a, b)
                return draw_order_compare(na, nb)

            def classify(
                closed_mover_legs: set[str] | frozenset[str] = frozenset(),
                hot_water_set_movers_out: set[str] | None = None,
            ) -> list[Any]:
                return _classify_loop_check_valves(
                    component_edges=component_edges,
                    root=root,
                    is_check_valve=lambda nid: nid in cv_node_ids,
                    is_mover=lambda nid: nid in mover_node_ids,
                    is_demand=lambda nid: nid in demand_node_ids,
                    closed_mover_legs=set(closed_mover_legs),
                    return_chain_envelope=(service == ServiceType.hotWater),
                    return_chain_keys_out=return_chain_keys,
                    jockey_mover_ids=set(jockey_map.keys()),
                    leg_size_overrides=overrides,
                    ignore_drawn_mover_direction=is_fire_service(service),
                    disagreeing_set_movers_out=(
                        hot_water_set_movers_out
                        if hot_water_set_movers_out is not None
                        else disagreeing_set_movers_out
                    ),
                    orient_disagreeing_sets=(
                        service != ServiceType.hotWater
                        or hot_water_set_movers_out is not None
                    ),
                    skip_root_ended_sets=(hot_water_set_movers_out is not None),
                    node_order=(fire_node_order if is_fire_service(service) else None),
                )

            cv_plans = (
                classify() if (is_looped and regime == FlowRegime.pressurized) else []
            )

            def run_component(cv_plan: Any | None) -> set[str]:
                if service == ServiceType.hotWater and cv_plan is not None:
                    if check_valve_feeds_ring_out is not None:
                        check_valve_feeds_ring_out.update(cv_plan.feeds_ring_valve_ids)
                if cv_plan is not None and check_valve_ambiguous_out is not None:
                    check_valve_ambiguous_out.update(cv_plan.ambiguous_valves)

                check_valve_edge_ids: set[str] = (
                    set(cv_plan.deferred_edge_ids) if cv_plan is not None else set()
                )
                cut_breaks_loops = bool(check_valve_edge_ids) and _is_forest(
                    [
                        (e.from_id, e.to_id)
                        for e in component_edges
                        if e.id not in check_valve_edge_ids
                    ]
                )
                deferred: set[str] = check_valve_edge_ids if cut_breaks_loops else set()
                standby_legs: list[Any] = (
                    list(cv_plan.standby_legs)
                    if (cut_breaks_loops and cv_plan is not None)
                    else []
                )
                return_valve_flow_from: dict[str, str] = (
                    dict(cv_plan.return_valve_flow_from) if cv_plan is not None else {}
                )
                return_free_loop_edges = (
                    component_edges
                    if not return_valve_flow_from
                    else [e for e in component_edges if e.id not in return_valve_flow_from]
                )

                def zero_return_valves() -> None:
                    for ek, ev in return_valve_flow_from.items():
                        all_flows[ek] = FlowRate(0.0)
                        edge_flow_from[ek] = ev
                        if use_ubap and fixture_units_out is not None:
                            fixture_units_out[ek] = 0.0

                def size_zero_pockets(valves: list[Any]) -> None:
                    if not valves:
                        return
                    c_adj: dict[str, list[NetEdge]] = {}
                    for e in component_edges:
                        c_adj.setdefault(e.from_id, []).append(e)
                        c_adj.setdefault(e.to_id, []).append(e)

                    def is_zero(e: NetEdge) -> bool:
                        q_e = all_flows.get(e.id)
                        return abs(q_e.cubic_meters_per_second if q_e is not None else 0.0) <= 1e-15

                    pocket_edges: set[str] = set()
                    for c in valves:
                        for st_node, inlet_side in ((c.up_node, True), (c.down_node, False)):
                            seen_zp: set[str] = {st_node}
                            st_zp: list[str] = [st_node]
                            while st_zp:
                                n_zp = st_zp.pop()
                                for e in c_adj.get(n_zp, ()):
                                    m_zp = e.to_id if e.from_id == n_zp else e.from_id
                                    mn_zp = net.node_by_id(m_zp)
                                    if (
                                        m_zp == c.id
                                        or (
                                            mn_zp is not None
                                            and mn_zp.component == NodeComponent.checkValve
                                        )
                                        or not is_zero(e)
                                    ):
                                        continue
                                    if e.id not in pocket_edges:
                                        pocket_edges.add(e.id)
                                        all_flows[e.id] = FlowRate(0.0)
                                        edge_flow_from[e.id] = m_zp if inlet_side else n_zp
                                        if use_ubap and fixture_units_out is not None:
                                            fixture_units_out[e.id] = 0.0
                                    if m_zp not in seen_zp:
                                        seen_zp.add(m_zp)
                                        st_zp.append(m_zp)

                mover_valve_ids: set[str] = (
                    {vid for leg in cv_plan.mover_legs for vid in leg.valve_ids}
                    if cv_plan is not None
                    else set()
                )
                peer_oriented_edges: set[str] = set()

                def orient_mover_legs(plan: Any | None) -> set[str]:
                    against_keys: set[str] = set()
                    if plan is None:
                        return against_keys
                    for leg in plan.mover_legs:
                        if any(eid in peer_oriented_edges for eid in leg.edge_ids):
                            continue
                        against = False
                        for idx_l, eid in enumerate(leg.edge_ids):
                            q_l = all_flows.get(eid)
                            qv = q_l.cubic_meters_per_second if q_l is not None else 0.0
                            if abs(qv) <= 1e-15:
                                continue
                            frm_cur = edge_flow_from.get(eid)
                            if frm_cur is not None and frm_cur != leg.from_node_ids[idx_l]:
                                against = True
                            edge_flow_from[eid] = leg.from_node_ids[idx_l]
                        if not against:
                            continue
                        against_keys.add(leg.key)
                        if not leg.valve_ids:
                            if mover_against_balance_out is not None:
                                mover_against_balance_out.update(leg.pump_ids)
                        else:
                            if check_valve_against_pump_out is not None:
                                check_valve_against_pump_out.update(leg.valve_ids)
                    return against_keys

                closing_edge_ids: set[str] = set()

                def with_closing(m: dict[str, float]) -> dict[str, float]:
                    closing = [e for e in component_edges if e.id not in m]
                    if not closing:
                        return m
                    out_wc = dict(m)
                    for e in closing:
                        closing_edge_ids.add(e.id)
                        fn_e = net.node_by_id(e.from_id)
                        tn_e = net.node_by_id(e.to_id)
                        if (
                            e.id in deferred
                            and bool(return_valve_flow_from)
                            and (fn_e is None or fn_e.component != NodeComponent.checkValve)
                            and (tn_e is None or tn_e.component != NodeComponent.checkValve)
                        ):
                            out_wc[e.id] = 0.0
                            continue
                        cv_node: str | None = None
                        if e.id in deferred:
                            cv_node = (
                                e.from_id
                                if (fn_e is not None and fn_e.component == NodeComponent.checkValve)
                                else e.to_id
                            )
                        best_wc = 0.0
                        for o in component_edges:
                            if o.id == e.id or o.id not in m:
                                continue
                            touches = (
                                (o.from_id == cv_node or o.to_id == cv_node)
                                if cv_node is not None
                                else (
                                    o.from_id == e.from_id
                                    or o.from_id == e.to_id
                                    or o.to_id == e.from_id
                                    or o.to_id == e.to_id
                                )
                            )
                            if touches and m[o.id] > best_wc:
                                best_wc = m[o.id]
                        out_wc[e.id] = best_wc
                    return out_wc

                def flag_gravity_closing() -> None:
                    if regime != FlowRegime.gravity:
                        return
                    loop_unbalanced_edges.update(closing_edge_ids)

                def mirror_peer_sources() -> None:
                    if (
                        regime != FlowRegime.gravity
                        and role_of(root) == NodeRole.plant
                        and degree(root) == 1
                    ):
                        root_node = net.node_by_id(root)
                        suction_tanks = (
                            fire_hop_seeds.suction_tanks if is_fire_service(service) else set()
                        )
                        root_rank = _supply_plant_rank(
                            _fire_rank_component(
                                root_node.component if root_node is not None else None,
                                root,
                                suction_tanks,
                            ),
                            1,
                        )
                        root_edge = adjacency[root][0][0]
                        q_re = all_flows.get(root_edge)
                        q = q_re.cubic_meters_per_second if q_re is not None else 0.0
                        units_re = (
                            fixture_units_out.get(root_edge)
                            if fixture_units_out is not None
                            else None
                        )
                        peers = (
                            sorted(
                                nid
                                for nid in component
                                if nid != root
                                and role_of(nid) == NodeRole.plant
                                and degree(nid) == 1
                                and not (
                                    is_fire_service(service)
                                    and nid in fire_hop_seeds.break_tanks
                                )
                                and nid not in explicit_demand_keys
                                and _supply_plant_rank(
                                    _fire_rank_component(
                                        (nn := net.node_by_id(nid)) and nn.component,
                                        nid,
                                        suction_tanks,
                                    ),
                                    1,
                                )
                                == root_rank
                            )
                            if root_rank < 4
                            else []
                        )

                        def is_mover_node_p(nid: str) -> bool:
                            nn = net.node_by_id(nid)
                            return nn is not None and nn.component in (
                                NodeComponent.pump,
                                NodeComponent.boosterSet,
                            )

                        def demand_free(nid: str) -> bool:
                            return (nid not in explicit_demand_keys) and (
                                not bears_default_demand(nid)
                            )

                        def parallel_set_at(
                            header: str, in_edge: str | None
                        ) -> tuple[list[tuple[list[tuple[str, str]], FlowRate | None]], str] | None:
                            outs = [l for l in adjacency[header] if l[0] != in_edge]
                            if len(outs) < 2:
                                return None
                            exit_n: str | None = None
                            legs_ps: list[tuple[list[tuple[str, str]], FlowRate | None]] = []
                            for l0_eid, l0_other in outs:
                                leg_ps: list[tuple[str, str]] = [(l0_eid, header)]
                                at_ps = l0_other
                                prev_ps = l0_eid
                                mover_seen = False
                                jockey_q: FlowRate | None = None
                                seen_ps: set[str] = {header}
                                while (
                                    degree(at_ps) == 2
                                    and at_ps != root
                                    and at_ps not in seen_ps
                                ):
                                    seen_ps.add(at_ps)
                                    if not demand_free(at_ps):
                                        return None
                                    if is_mover_node_p(at_ps):
                                        mover_seen = True
                                        if jockey_q is None:
                                            jockey_q = jockey_map.get(at_ps)
                                    nxt_eid, nxt_other = next(
                                        l for l in adjacency[at_ps] if l[0] != prev_ps
                                    )
                                    leg_ps.append((nxt_eid, at_ps))
                                    prev_ps = nxt_eid
                                    at_ps = nxt_other
                                if not mover_seen or at_ps == header or at_ps == root:
                                    return None
                                if exit_n is not None and exit_n != at_ps:
                                    return None
                                exit_n = at_ps
                                legs_ps.append((leg_ps, jockey_q))
                            if (
                                exit_n is None
                                or degree(exit_n) != len(legs_ps) + 1
                                or not demand_free(exit_n)
                            ):
                                return None
                            return (legs_ps, exit_n)

                        for s_peer in (peers if q > 0.0 else ()):
                            bridge: list[tuple[str, str]] = []
                            jockey_legs: list[tuple[str, str, FlowRate]] = []
                            past_set: set[str] = set()
                            cur_p = s_peer
                            prev_edge: str | None = None
                            reached_root = False
                            visited_headers: set[str] = set()
                            while True:
                                links_p = [
                                    l for l in adjacency[cur_p] if l[0] != prev_edge
                                ]
                                if len(links_p) != 1:
                                    pset = None
                                    if cur_p not in visited_headers:
                                        visited_headers.add(cur_p)
                                        if is_fire_service(service):
                                            pset = parallel_set_at(cur_p, prev_edge)
                                    if pset is None:
                                        break
                                    pset_legs, pset_exit = pset
                                    for leg_items, jq_opt in pset_legs:
                                        for lid, lfrm in leg_items:
                                            if jq_opt is not None:
                                                jockey_legs.append((lid, lfrm, jq_opt))
                                            else:
                                                bridge.append((lid, lfrm))
                                                past_set.add(lid)
                                    leg_edges = {
                                        lid for leg_items, _ in pset_legs for lid, _ in leg_items
                                    }
                                    onward_p = [
                                        l for l in adjacency[pset_exit] if l[0] not in leg_edges
                                    ]
                                    if len(onward_p) != 1:
                                        break
                                    l_eid, l_other = onward_p[0]
                                    bridge.append((l_eid, pset_exit))
                                    past_set.add(l_eid)
                                    prev_edge = l_eid
                                    cur_p = l_other
                                else:
                                    l_eid, l_other = links_p[0]
                                    bridge.append((l_eid, cur_p))
                                    if visited_headers:
                                        past_set.add(l_eid)
                                    prev_edge = l_eid
                                    cur_p = l_other

                                if cur_p == root:
                                    reached_root = True
                                    break
                                if degree(cur_p) != 2 or not demand_free(cur_p):
                                    if (
                                        degree(cur_p) > 2
                                        and demand_free(cur_p)
                                        and is_fire_service(service)
                                        and cur_p not in visited_headers
                                        and parallel_set_at(cur_p, prev_edge) is not None
                                    ):
                                        continue
                                    break

                            if reached_root:
                                continue
                            for bid, bfrm in bridge:
                                cur_bf = all_flows.get(bid)
                                if (cur_bf.cubic_meters_per_second if cur_bf is not None else 0.0) >= q:
                                    if bid in past_set:
                                        edge_flow_from[bid] = bfrm
                                        if parallel_leg_edge_ids_out is not None:
                                            parallel_leg_edge_ids_out.add(bid)
                                        peer_oriented_edges.add(bid)
                                    continue
                                if bid in past_set:
                                    peer_oriented_edges.add(bid)
                                all_flows[bid] = FlowRate(q)
                                edge_flow_from[bid] = bfrm
                                if units_re is not None and fixture_units_out is not None:
                                    fixture_units_out[bid] = units_re
                                if parallel_leg_edge_ids_out is not None:
                                    parallel_leg_edge_ids_out.add(bid)
                            for jid, jfrm, jq in jockey_legs:
                                all_flows[jid] = jq
                                edge_flow_from[jid] = jfrm
                                peer_oriented_edges.add(jid)
                                if parallel_leg_edge_ids_out is not None:
                                    parallel_leg_edge_ids_out.add(jid)

                def mirror_standby_legs(legs: list[Any]) -> None:
                    for leg in legs:
                        q_sl = 0.0
                        units_sl: float | None = None
                        for did in leg.duty_edge_ids:
                            f_d = all_flows.get(did)
                            fv = f_d.cubic_meters_per_second if f_d is not None else 0.0
                            if fv > q_sl:
                                q_sl = fv
                            if fixture_units_out is not None:
                                u_d = fixture_units_out.get(did)
                                if u_d is not None and (units_sl is None or u_d > units_sl):
                                    units_sl = u_d
                        if q_sl <= 0.0:
                            continue
                        for i_sl, leid in enumerate(leg.edge_ids):
                            all_flows[leid] = FlowRate(q_sl)
                            edge_flow_from[leid] = leg.from_node_ids[i_sl]
                            if units_sl is not None and fixture_units_out is not None:
                                fixture_units_out[leid] = units_sl
                            closing_edge_ids.discard(leid)
                            if parallel_leg_edge_ids_out is not None:
                                parallel_leg_edge_ids_out.add(leid)

                if (
                    is_looped
                    and not cut_breaks_loops
                    and regime in (FlowRegime.pressurized, FlowRegime.air)
                ):
                    demand_flow: dict[str, float] = {}
                    node_ubap_for_bridges: dict[str, float] = {}
                    if use_ubap:
                        node_ubap: dict[str, float] = {}
                        total_ubap = 0.0
                        for nid in component:
                            if nid == root:
                                continue
                            raw_u = svc_fixture_units.get(
                                nid, fu_per_leaf if bears_default_demand(nid) else 0.0
                            )
                            ubap = raw_u * (dual_factor if nid in dual_supply_nodes else 1.0)
                            if ubap > 0.0:
                                node_ubap[nid] = ubap
                                total_ubap += ubap
                        ring_flush = pipe_flush(
                            any(nid in flush_valve_node_ids for nid in node_ubap)
                        )
                        if profile.demand_curve_exceeded(total_ubap, system=ring_flush):
                            for e in component_edges:
                                demand_extrapolated_edges.add(e.id)
                        node_ubap_for_bridges = node_ubap
                        note_heater(root, node_ubap)
                        if total_ubap > 0.0:
                            total_flow = profile.probable_flow_for_fixture_units(
                                total_ubap, system=ring_flush
                            ).cubic_meters_per_second
                            for nk, nv in node_ubap.items():
                                demand_flow[nk] = total_flow * (nv / total_ubap)
                    else:
                        for nid in component:
                            if nid == root:
                                continue
                            exp_f = node_flow_map.get(nid)
                            f_val = (
                                exp_f.cubic_meters_per_second
                                if exp_f is not None
                                else (
                                    demand.cubic_meters_per_second
                                    if bears_default_demand(nid)
                                    else 0.0
                                )
                            )
                            if f_val != 0.0:
                                demand_flow[nid] = f_val

                    def calc_edge_len(e: NetEdge) -> float:
                        if building is not None:
                            lm = edge_length(
                                e,
                                net,
                                calibration_by_sheet=cal_map,
                                building=building,
                                mounting=mounting,
                            ).meters
                            if lm > 0.0:
                                return lm
                        px = run_pixel_length(e, net)
                        return px if px > 1.0 else 1.0

                    length_by_id: dict[str, float] = {
                        e.id: calc_edge_len(e) for e in component_edges
                    }
                    hc_standby = list(cv_plan.standby_legs) if cv_plan is not None else []
                    hc_standby_edges = {
                        eid for leg in hc_standby for eid in leg.edge_ids
                    }
                    base_loop_edges = (
                        return_free_loop_edges
                        if not hc_standby_edges
                        else [e for e in return_free_loop_edges if e.id not in hc_standby_edges]
                    )
                    closed_feed: dict[str, str] = {}
                    loop_edges = base_loop_edges

                    def do_balance(es: list[NetEdge]) -> Any:
                        return balance_flows(
                            edges=[(e.id, e.from_id, e.to_id) for e in es],
                            root=root,
                            demand=demand_flow,
                            resistance=lambda eid: length_by_id[eid],
                            exponent=(2.0 if regime == FlowRegime.air else 1.852),
                        )

                    balanced = do_balance(loop_edges)
                    feed_valves_list = list(cv_plan.feed_valves) if cv_plan is not None else []
                    for _guard in range(64):
                        reversed_cvs = [
                            c
                            for c in feed_valves_list
                            if c.id not in mover_valve_ids
                            and c.in_e.id not in closed_feed
                            and (
                                (1.0 if c.in_e.from_id == c.up_node else -1.0)
                                * balanced.edge_flow.get(c.in_e.id, 0.0)
                            )
                            < -1e-12
                        ]
                        if not reversed_cvs:
                            break
                        nxt_closed = dict(closed_feed)
                        for c in reversed_cvs:
                            nxt_closed[c.in_e.id] = c.up_node
                            nxt_closed[c.out_e.id] = c.id
                        candidate = [e for e in base_loop_edges if e.id not in nxt_closed]
                        reach: set[str] = {root}
                        st_r: list[str] = [root]
                        c_adj_r: dict[str, list[str]] = {}
                        for e in candidate:
                            c_adj_r.setdefault(e.from_id, []).append(e.to_id)
                            c_adj_r.setdefault(e.to_id, []).append(e.from_id)
                        while st_r:
                            for m_r in c_adj_r.get(st_r.pop(), ()):
                                if m_r not in reach:
                                    reach.add(m_r)
                                    st_r.append(m_r)
                        if not all(dk in reach for dk in demand_flow):
                            break
                        closed_feed = nxt_closed
                        loop_edges = candidate
                        balanced = do_balance(loop_edges)

                    flowing_block_edges: set[str] = set()
                    for blk in cycle_blocks([(e.id, e.from_id, e.to_id) for e in loop_edges]):
                        if any(abs(balanced.edge_flow.get(bid, 0.0)) > 1e-12 for bid in blk):
                            flowing_block_edges.update(blk)

                    for ek, ev_q in balanced.edge_flow.items():
                        if abs(ev_q) <= 1e-12:
                            if ek in flowing_block_edges:
                                all_flows[ek] = FlowRate(0.0)
                                zero_balanced_edge_ids.add(ek)
                            continue
                        all_flows[ek] = FlowRate(abs(ev_q))

                    if use_ubap and node_ubap_for_bridges:
                        bridge_edges = [
                            {"id": e.id, "from": e.from_id, "to": e.to_id}
                            for e in loop_edges
                        ]
                        far = _bridge_far_side_sums(
                            edges=bridge_edges,
                            root=root,
                            weight=node_ubap_for_bridges,
                        )
                        far_valves = (
                            _bridge_far_side_sums(
                                edges=bridge_edges,
                                root=root,
                                weight={
                                    nk: 1.0
                                    for nk in node_ubap_for_bridges
                                    if nk in flush_valve_node_ids
                                },
                            )
                            if per_pipe_flush
                            else {}
                        )
                        for fk, fv in far.items():
                            if fv <= 0.0:
                                continue
                            all_flows[fk] = profile.probable_flow_for_fixture_units(
                                fv,
                                system=pipe_flush(far_valves.get(fk, 0.0) > 0.0),
                            )

                    if not balanced.converged:
                        for e in loop_edges:
                            loop_unbalanced_edges.add(e.id)

                    for e in loop_edges:
                        q_s = balanced.edge_flow.get(e.id, 0.0)
                        if q_s > 1e-12:
                            edge_flow_from[e.id] = e.from_id
                        elif q_s < -1e-12:
                            edge_flow_from[e.id] = e.to_id

                    zero_return_valves()
                    closed_valves: list[Any] = []
                    for c in feed_valves_list:
                        if c.in_e.id in hc_standby_edges:
                            continue
                        if (
                            c.in_e.id not in closed_feed
                            and abs(balanced.edge_flow.get(c.in_e.id, 0.0)) > 1e-12
                        ):
                            continue
                        closed_feed[c.in_e.id] = c.up_node
                        closed_feed[c.out_e.id] = c.id
                        closed_valves.append(c)
                    for ck, cv_from in closed_feed.items():
                        all_flows[ck] = FlowRate(0.0)
                        edge_flow_from[ck] = cv_from
                        if use_ubap and fixture_units_out is not None:
                            fixture_units_out[ck] = 0.0
                    mirror_standby_legs(hc_standby)
                    mirror_peer_sources()
                    if check_valve_feeds_ring_out is not None:
                        for c in closed_valves:
                            check_valve_feeds_ring_out.discard(c.id)
                    ret_valves = list(cv_plan.return_valves) if cv_plan is not None else []
                    size_zero_pockets([*ret_valves, *closed_valves])
                    return orient_mover_legs(cv_plan)

                if is_sanitary(service):
                    terminal_units = terminal_map(
                        component, root, drainage_units_for_service, k_default_leaf_dfu
                    )
                    edge_parents: dict[str, str] = {}
                    edge_units = with_closing(
                        accumulate_fixture_units(
                            net=net,
                            service=service,
                            root_id=root,
                            terminal_units=terminal_units,
                            edge_parent=edge_parents,
                            extra_root_ids=extra_roots,
                        )
                    )
                    flag_gravity_closing()
                    if service == ServiceType.vent:
                        edge_units = _uniform_vent_stacks(
                            net, edge_units, edge_parent=edge_parents
                        )
                    wc_terminals: dict[str, float] = {
                        nid: 1.0
                        for nid in component
                        if nid != root
                        and (
                            _is_water_closet_node(net.node_by_id(nid))
                            or nid in water_closet_node_ids
                        )
                    }
                    edge_wc_count = (
                        {}
                        if not wc_terminals
                        else with_closing(
                            accumulate_fixture_units(
                                net=net,
                                service=service,
                                root_id=root,
                                terminal_units=wc_terminals,
                                extra_root_ids=extra_roots,
                            )
                        )
                    )
                    trap_terminals: dict[str, float] = {
                        nid: 1.0
                        for nid in component
                        if nid != root and _is_dn50_trap_node(net.node_by_id(nid))
                    }
                    edge_trap_count = (
                        {}
                        if not trap_terminals
                        else with_closing(
                            accumulate_fixture_units(
                                net=net,
                                service=service,
                                root_id=root,
                                terminal_units=trap_terminals,
                                extra_root_ids=extra_roots,
                            )
                        )
                    )
                    if fixture_units_out is not None:
                        fixture_units_out.update(edge_units)
                    for euk, euv in edge_units.items():
                        edge = net.edge_by_id(euk)
                        assert edge is not None
                        sanitary[euk] = _size_sanitary_edge(
                            edge,
                            euv,
                            ctx,
                            water_closet_count=round(edge_wc_count.get(euk, 0.0)),
                            carries_dn50_trap=(edge_trap_count.get(euk, 0.0) > 0.0),
                        )
                        if edge.service == ServiceType.drainage:
                            parent = edge_parents.get(euk)
                            if parent is not None:
                                child = edge.to_id if parent == edge.from_id else edge.from_id
                                edge_flow_from[euk] = child
                                drainage_through_dfu[child] = euv
                                drainage_parent_node[child] = parent
                    if service == ServiceType.vent:
                        _floor_relief_vents(
                            net=net,
                            sanitary=sanitary,
                            ctx=ctx,
                            edge_ids=list(edge_units.keys()),
                        )
                        if building is not None:
                            _floor_vent_stack_lengths(
                                net=net,
                                sanitary=sanitary,
                                ctx=ctx,
                                edge_ids=list(edge_units.keys()),
                                length_m=lambda e: edge_length(
                                    e,
                                    net,
                                    calibration_by_sheet=cal_map,
                                    building=building,
                                    mounting=mounting,
                                ).meters,
                            )
                    if service == ServiceType.drainage:
                        _clamp_drainage_stacks_to_branches(
                            net=net,
                            sanitary=sanitary,
                            edge_parents=edge_parents,
                            ctx=ctx,
                        )
                elif service == ServiceType.rainwater:
                    terminal_demand = terminal_map(component, root, node_flow_map, demand)
                    edge_parents = {}
                    acc_storm = accumulate_flows(
                        net=net,
                        service=service,
                        root_id=root,
                        terminal_demand=terminal_demand,
                        edge_parent=edge_parents,
                        extra_root_ids=extra_roots,
                    )
                    flows_rw = {
                        fk: FlowRate(fv)
                        for fk, fv in with_closing(
                            {k: v.cubic_meters_per_second for k, v in acc_storm.items()}
                        ).items()
                    }
                    flag_gravity_closing()
                    for fk, fv in flows_rw.items():
                        edge = net.edge_by_id(fk)
                        assert edge is not None
                        if edge.kind != EdgeKind.riser:
                            g = drain.size_for_flow(
                                flow=fv,
                                slope=ctx.drainage_slope,
                                fill_ratio=ctx.drainage_fill_ratio,
                                manning_n=ctx.drainage_manning_n,
                            )
                            storm_sizing[fk] = EdgeSizing(
                                edge_id=fk,
                                service=service,
                                flow=fv,
                                diameter=g.diameter,
                                velocity=g.full_bore_velocity,
                                over_capacity=(
                                    g.usable_capacity.cubic_meters_per_second
                                    < fv.cubic_meters_per_second
                                ),
                                self_cleansing_ok=g.self_cleansing,
                            )
                        else:
                            r_st = storm.size_rainwater_downpipe(fv)
                            storm_sizing[fk] = EdgeSizing(
                                edge_id=fk,
                                service=service,
                                flow=fv,
                                diameter=r_st.diameter,
                                velocity=velocity_from_flow(fv, r_st.diameter),
                                over_capacity=r_st.over_capacity,
                            )
                        parent = edge_parents.get(fk)
                        if parent is not None:
                            edge_flow_from[fk] = (
                                edge.to_id if parent == edge.from_id else edge.from_id
                            )

                    def raise_storm(
                        _edge: NetEdge,
                        base: EdgeSizing,
                        raised: Diameter,
                        governing: EdgeSizing | None,
                    ) -> EdgeSizing:
                        return EdgeSizing(
                            edge_id=base.edge_id,
                            service=base.service,
                            flow=base.flow,
                            diameter=raised,
                            velocity=velocity_from_flow(base.flow, raised),
                            over_capacity=(
                                base.over_capacity
                                and not (
                                    governing is not None
                                    and not governing.over_capacity
                                    and governing.flow.cubic_meters_per_second
                                    >= base.flow.cubic_meters_per_second * (1.0 - 1e-9)
                                    and raised.meters >= governing.diameter.meters - 1e-9
                                )
                            ),
                            stack_raised_for_branch=True,
                        )

                    _clamp_drainage_stacks_to_branches(
                        net=net,
                        sanitary=storm_sizing,
                        edge_parents=edge_parents,
                        ctx=ctx,
                        service=ServiceType.rainwater,
                        raise_fn=raise_storm,
                    )
                elif use_ubap:
                    terminal_units = {
                        tk: tv * (dual_factor if tk in dual_supply_nodes else 1.0)
                        for tk, tv in terminal_map(
                            component, root, svc_fixture_units, fu_per_leaf
                        ).items()
                    }
                    note_heater(root, terminal_units)
                    edge_parents = {}
                    edge_units = with_closing(
                        accumulate_fixture_units(
                            net=net,
                            service=service,
                            root_id=root,
                            terminal_units=terminal_units,
                            edge_parent=edge_parents,
                            deferred_edge_ids=deferred,
                        )
                    )
                    if service == ServiceType.coldWater and heater_hot_fixtures:
                        parent_edge_of: dict[str, str] = {}
                        for pe_k, pe_v in edge_parents.items():
                            e_p = net.edge_by_id(pe_k)
                            if e_p is None:
                                continue
                            child_n = e_p.to_id if e_p.from_id == pe_v else e_p.from_id
                            parent_edge_of[child_n] = pe_k

                        def path_to_root(nid: str) -> list[str]:
                            out_p: list[str] = []
                            seen_p: set[str] = {nid}
                            cur_n = nid
                            while True:
                                pe = parent_edge_of.get(cur_n)
                                if pe is None:
                                    break
                                out_p.append(pe)
                                up_n = edge_parents[pe]
                                if up_n in seen_p:
                                    break
                                seen_p.add(up_n)
                                cur_n = up_n
                            return out_p

                        for h_id in sorted(heater_hot_fixtures.keys()):
                            if h_id not in terminal_units:
                                continue
                            h_path = set(path_to_root(h_id))
                            fx_map = heater_hot_fixtures[h_id]
                            for f_id in sorted(fx_map.keys()):
                                if f_id not in terminal_units:
                                    continue
                                overlap = (2.0 * dual_factor - 1.0) * fx_map[f_id]
                                if overlap <= 0.0:
                                    continue
                                for pe in path_to_root(f_id):
                                    if pe not in h_path:
                                        continue
                                    v_cur = edge_units.get(pe)
                                    if v_cur is None:
                                        continue
                                    edge_units[pe] = 0.0 if v_cur - overlap < 0.0 else v_cur - overlap

                    mains_feed_from: dict[str, str] = {}
                    if service == ServiceType.coldWater:
                        rn = net.node_by_id(root)
                        if rn is not None and rn.component in (
                            NodeComponent.groundTank,
                            NodeComponent.roofTank,
                        ):
                            def svc_at(nid: str) -> list[NetEdge]:
                                return [e for e in net.edges_at(nid) if e.service == service]

                            delivered = 0.0
                            stubs: list[NetEdge] = []
                            for e in svc_at(root):
                                u_e = edge_units.get(e.id, 0.0)
                                if u_e > 0.0:
                                    if edge_parents.get(e.id) == root:
                                        delivered += u_e
                                else:
                                    stubs.append(e)
                            if delivered > 0.0:
                                for first_st in stubs:
                                    chain_mf: list[tuple[str, str]] = []
                                    cur_mf = root
                                    edge_mf = first_st
                                    seen_mf: set[str] = {root}
                                    is_meter = False
                                    while True:
                                        nxt_mf = (
                                            edge_mf.to_id
                                            if edge_mf.from_id == cur_mf
                                            else edge_mf.from_id
                                        )
                                        if nxt_mf in seen_mf:
                                            break
                                        seen_mf.add(nxt_mf)
                                        chain_mf.append((edge_mf.id, nxt_mf))
                                        nn_mf = net.node_by_id(nxt_mf)
                                        links_mf = svc_at(nxt_mf)
                                        if nn_mf is None:
                                            break
                                        if len(links_mf) == 1:
                                            is_meter = nn_mf.component == NodeComponent.waterMeter
                                            break
                                        if (
                                            len(links_mf) != 2
                                            or nn_mf.role != NodeRole.main
                                            or (
                                                nn_mf.component is not None
                                                and not is_inline_device_component(nn_mf.component)
                                            )
                                        ):
                                            break
                                        cur_mf = nxt_mf
                                        edge_mf = next(
                                            x for x in links_mf if x.id != edge_mf.id
                                        )
                                    if not is_meter:
                                        continue
                                    for mf_eid, mf_far in chain_mf:
                                        if edge_units.get(mf_eid, 0.0) > 0.0:
                                            continue
                                        edge_units[mf_eid] = delivered
                                        mains_feed_from[mf_eid] = mf_far

                    valves_beyond = (
                        with_closing(
                            accumulate_fixture_units(
                                net=net,
                                service=service,
                                root_id=root,
                                terminal_units={
                                    nid: 1.0
                                    for nid in component
                                    if nid in flush_valve_node_ids
                                    and terminal_units.get(nid, 0.0) > 0.0
                                },
                                deferred_edge_ids=deferred,
                            )
                        )
                        if per_pipe_flush
                        else {}
                    )
                    tank_serves_valve = bool(mains_feed_from) and any(
                        vv > 0.0
                        and edge_parents.get(vk) == root
                        and edge_units.get(vk, 0.0) > 0.0
                        for vk, vv in valves_beyond.items()
                    )

                    fill_flow_of: dict[str, float] = {}
                    fill_direct_units: dict[str, float] = {}
                    if service == ServiceType.coldWater:
                        filled: dict[str, float] = {}
                        for nid in component:
                            if nid == root:
                                continue
                            q_tf = tank_fill_flow(net.node_by_id(nid))
                            if q_tf is not None:
                                filled[nid] = q_tf.cubic_meters_per_second
                        if filled:
                            parent_edge_of_tf: dict[str, str] = {}
                            below_units: dict[str, float] = {}
                            for pe_k, pe_v in edge_parents.items():
                                e_tf = net.edge_by_id(pe_k)
                                if e_tf is None:
                                    continue
                                child_tf = (
                                    e_tf.to_id if e_tf.from_id == pe_v else e_tf.from_id
                                )
                                parent_edge_of_tf[child_tf] = pe_k
                                below_units[pe_v] = below_units.get(pe_v, 0.0) + edge_units.get(
                                    pe_k, 0.0
                                )
                            for t_id in sorted(filled.keys()):
                                below = below_units.get(t_id, 0.0)
                                seen_t: set[str] = {t_id}
                                cur_t = t_id
                                while True:
                                    pe = parent_edge_of_tf.get(cur_t)
                                    if pe is None:
                                        break
                                    fill_flow_of[pe] = fill_flow_of.get(pe, 0.0) + filled[t_id]
                                    fill_direct_units[pe] = (
                                        fill_direct_units.get(pe, edge_units.get(pe, 0.0))
                                        - below
                                    )
                                    up_t = edge_parents[pe]
                                    if up_t == root or up_t in filled or up_t in seen_t:
                                        break
                                    seen_t.add(up_t)
                                    cur_t = up_t
                        if mains_feed_from:
                            root_fill = tank_fill_flow(net.node_by_id(root))
                            out_fill = 0.0
                            out_units = 0.0
                            for pe_k, pe_v in edge_parents.items():
                                if pe_v != root:
                                    continue
                                u_pe = edge_units.get(pe_k, 0.0)
                                if u_pe <= 0.0 or pe_k in mains_feed_from:
                                    continue
                                out_fill += fill_flow_of.get(pe_k, 0.0)
                                out_units += (
                                    fill_direct_units.get(pe_k, 0.0)
                                    if pe_k in fill_flow_of
                                    else u_pe
                                )
                            for mf_id in mains_feed_from:
                                if root_fill is not None:
                                    fill_flow_of[mf_id] = root_fill.cubic_meters_per_second
                                    fill_direct_units[mf_id] = 0.0
                                elif out_fill > 0.0:
                                    fill_flow_of[mf_id] = out_fill
                                    fill_direct_units[mf_id] = out_units

                    if fixture_units_out is not None:
                        fixture_units_out.update(edge_units)
                    for euk, euv in edge_units.items():
                        edge_flush = pipe_flush(
                            tank_serves_valve
                            if euk in mains_feed_from
                            else (valves_beyond.get(euk, 0.0) > 0.0)
                        )
                        fill_val = fill_flow_of.get(euk)
                        units_val = (
                            euv
                            if fill_val is None
                            else max(0.0, fill_direct_units.get(euk, 0.0))
                        )
                        if fill_val is None:
                            all_flows[euk] = profile.probable_flow_for_fixture_units(
                                units_val, system=edge_flush
                            )
                        else:
                            extra_q = (
                                profile.probable_flow_for_fixture_units(
                                    units_val, system=edge_flush
                                ).cubic_meters_per_second
                                if units_val > 1e-9
                                else 0.0
                            )
                            all_flows[euk] = FlowRate(fill_val + extra_q)
                        if units_val > 1e-9 and profile.demand_curve_exceeded(
                            units_val, system=edge_flush
                        ):
                            demand_extrapolated_edges.add(euk)
                        parent_mf = mains_feed_from.get(euk) or edge_parents.get(euk)
                        if parent_mf is not None:
                            edge_flow_from[euk] = parent_mf
                else:
                    terminal_demand = terminal_map(component, root, node_flow_map, demand)
                    if service.is_air:
                        air_units = [
                            nid
                            for nid in component
                            if nid != root
                            and _is_terminal_air_unit(
                                (nn := net.node_by_id(nid)) and nn.component
                            )
                            and (td := terminal_demand.get(nid)) is not None
                            and td.cubic_meters_per_second > 0.0
                        ]
                        if air_units:
                            probe_parents: dict[str, str] = {}
                            probe = accumulate_flows(
                                net=net,
                                service=service,
                                root_id=root,
                                terminal_demand={
                                    **terminal_demand,
                                    **{u: FlowRate(0.0) for u in air_units},
                                },
                                edge_parent=probe_parents,
                                deferred_edge_ids=deferred,
                            )
                            for u in air_units:
                                downstream_q = 0.0
                                for p_eid, p_parent in probe_parents.items():
                                    if p_parent == u:
                                        continue
                                    e_p = net.edge_by_id(p_eid)
                                    if e_p is None or (e_p.from_id != u and e_p.to_id != u):
                                        continue
                                    pq = probe.get(p_eid)
                                    downstream_q = (
                                        pq.cubic_meters_per_second if pq is not None else 0.0
                                    )
                                    break
                                if downstream_q <= 0.0:
                                    continue
                                own_q = terminal_demand[u].cubic_meters_per_second
                                terminal_demand[u] = FlowRate(
                                    own_q - downstream_q if own_q > downstream_q else 0.0
                                )
                    edge_parents = {}
                    acc_f = accumulate_flows(
                        net=net,
                        service=service,
                        root_id=root,
                        terminal_demand=terminal_demand,
                        edge_parent=edge_parents,
                        deferred_edge_ids=deferred,
                    )
                    all_flows.update(
                        {
                            fk: FlowRate(fv)
                            for fk, fv in with_closing(
                                {k: v.cubic_meters_per_second for k, v in acc_f.items()}
                            ).items()
                        }
                    )
                    edge_flow_from.update(edge_parents)
                    if air_intake_edges:
                        delivered_air = 0.0
                        for leid, _lother in adjacency[root]:
                            if leid in air_intake_edges:
                                continue
                            af = all_flows.get(leid)
                            delivered_air += (
                                af.cubic_meters_per_second if af is not None else 0.0
                            )
                        for aie_k, aie_v in air_intake_edges.items():
                            all_flows[aie_k] = FlowRate(delivered_air)
                            edge_flow_from[aie_k] = aie_v
                            closing_edge_ids.discard(aie_k)

                if cut_breaks_loops:
                    zero_return_valves()
                mirror_standby_legs(standby_legs)
                mirror_peer_sources()

                if cv_plan is not None:
                    def zero_flow_id(eid: str) -> bool:
                        qf = all_flows.get(eid)
                        return abs(qf.cubic_meters_per_second if qf is not None else 0.0) <= 1e-15

                    closed_valves_t = [
                        c
                        for c in cv_plan.feed_valves
                        if zero_flow_id(c.in_e.id) and zero_flow_id(c.out_e.id)
                    ]
                    for c in closed_valves_t:
                        for ce, cfrm in ((c.in_e, c.up_node), (c.out_e, c.id)):
                            if ce.id in all_flows:
                                continue
                            all_flows[ce.id] = FlowRate(0.0)
                            edge_flow_from[ce.id] = cfrm
                            if use_ubap and fixture_units_out is not None:
                                fixture_units_out[ce.id] = 0.0
                    if check_valve_feeds_ring_out is not None:
                        for c in closed_valves_t:
                            check_valve_feeds_ring_out.discard(c.id)
                    size_zero_pockets([*cv_plan.return_valves, *closed_valves_t])
                    orient_mover_legs(cv_plan)
                return set()

            if not cv_plans:
                run_component(None)
                continue

            # Round 27 r7 / r8 — ENVELOPE solve across all plausible discharge scenarios
            keys = [e.id for e in component_edges]
            ring_before = set(check_valve_feeds_ring_out) if check_valve_feeds_ring_out is not None else set()
            amb_before = dict(check_valve_ambiguous_out) if check_valve_ambiguous_out is not None else {}
            against_before = set(check_valve_against_pump_out) if check_valve_against_pump_out is not None else set()
            mover_against_before = set(mover_against_balance_out) if mover_against_balance_out is not None else set()
            unbalanced_before = set(loop_unbalanced_edges)
            parallel_before = set(parallel_leg_edge_ids_out) if parallel_leg_edge_ids_out is not None else set()

            def restore() -> None:
                for k in keys:
                    all_flows.pop(k, None)
                    edge_flow_from.pop(k, None)
                    if fixture_units_out is not None:
                        fixture_units_out.pop(k, None)
                if check_valve_feeds_ring_out is not None:
                    check_valve_feeds_ring_out.clear()
                    check_valve_feeds_ring_out.update(ring_before)
                if check_valve_ambiguous_out is not None:
                    check_valve_ambiguous_out.clear()
                    check_valve_ambiguous_out.update(amb_before)
                if check_valve_against_pump_out is not None:
                    check_valve_against_pump_out.clear()
                    check_valve_against_pump_out.update(against_before)
                if mover_against_balance_out is not None:
                    mover_against_balance_out.clear()
                    mover_against_balance_out.update(mover_against_before)
                loop_unbalanced_edges.clear()
                loop_unbalanced_edges.update(unbalanced_before)
                if parallel_leg_edge_ids_out is not None:
                    parallel_leg_edge_ids_out.clear()
                    parallel_leg_edge_ids_out.update(parallel_before)

            results_env: list[_EnvelopeScenarioResult] = []

            def run_plan(plan: Any) -> set[str]:
                restore()
                against_keys = run_component(plan)
                results_env.append(
                    _EnvelopeScenarioResult(
                        flows={k: all_flows[k] for k in keys if k in all_flows},
                        from_map={k: edge_flow_from[k] for k in keys if k in edge_flow_from},
                        units=(
                            {
                                k: fixture_units_out[k]
                                for k in keys
                                if k in fixture_units_out
                            }
                            if fixture_units_out is not None
                            else {}
                        ),
                        ring=(
                            set(check_valve_feeds_ring_out) - ring_before
                            if check_valve_feeds_ring_out is not None
                            else set()
                        ),
                        amb=(
                            {
                                aid: al
                                for aid, al in check_valve_ambiguous_out.items()
                                if amb_before.get(aid) != al
                            }
                            if check_valve_ambiguous_out is not None
                            else {}
                        ),
                        against=(
                            set(check_valve_against_pump_out) - against_before
                            if check_valve_against_pump_out is not None
                            else set()
                        ),
                        mover_against=(
                            set(mover_against_balance_out) - mover_against_before
                            if mover_against_balance_out is not None
                            else set()
                        ),
                        unbalanced=set(loop_unbalanced_edges) - unbalanced_before,
                        parallel=(
                            set(parallel_leg_edge_ids_out) - parallel_before
                            if parallel_leg_edge_ids_out is not None
                            else set()
                        ),
                    )
                )
                return against_keys

            against_legs: set[str] = set()
            for plan in cv_plans:
                against_legs.update(run_plan(plan))

            hw_set_movers: set[str] = set()
            hw_set_first = len(results_env)
            if service == ServiceType.hotWater and cv_plans:
                oriented = classify(set(), hw_set_movers)
                if hw_set_movers:
                    for plan in oriented:
                        run_plan(plan)
            hw_set_end = len(results_env)

            closed_set = set(against_legs) | set(return_chain_keys)
            leg_count = max((len(p.mover_legs) for p in cv_plans), default=0)
            pass_env = 0
            while closed_set and pass_env <= leg_count:
                pass_env += 1
                closed_plans = classify(closed_set)
                joint = True
                if not closed_plans and len(closed_set) > 1:
                    joint = False
                    closed_plans = [
                        p for k_cs in sorted(closed_set) for p in classify({k_cs})
                    ]
                grown = set(closed_set)
                for plan in closed_plans:
                    grown.update(run_plan(plan))
                if not joint or len(grown) == len(closed_set):
                    break
                closed_set = grown

            if len(results_env) == 1:
                continue

            restore()
            winner: dict[str, int] = {}
            for k in keys:
                best_idx = -1
                for idx_r, r_env in enumerate(results_env):
                    q_env = r_env.flows.get(k)
                    if q_env is None:
                        continue
                    if (
                        best_idx < 0
                        or q_env.cubic_meters_per_second
                        > results_env[best_idx].flows[k].cubic_meters_per_second + 1e-15
                    ):
                        best_idx = idx_r
                if best_idx < 0:
                    continue
                winner[k] = best_idx
                all_flows[k] = results_env[best_idx].flows[k]
                frm_w = results_env[best_idx].from_map.get(k)
                if frm_w is not None:
                    edge_flow_from[k] = frm_w
                fu_w = results_env[best_idx].units.get(k)
                if fu_w is not None and fixture_units_out is not None:
                    fixture_units_out[k] = fu_w

            c_adj_env: dict[str, list[NetEdge]] = {}
            for e in component_edges:
                c_adj_env.setdefault(e.from_id, []).append(e)
                c_adj_env.setdefault(e.to_id, []).append(e)

            def pipes_of(node_id: str) -> list[str]:
                return [e.id for e in c_adj_env.get(node_id, ())]

            def leg_of(node_id: str) -> list[str]:
                out_lo: list[str] = []
                out_lo_set: set[str] = set()
                seen_lo: set[str] = {node_id}
                for first_e in c_adj_env.get(node_id, ()):
                    e_cur = first_e
                    n_cur = node_id
                    while True:
                        if e_cur.id not in out_lo_set:
                            out_lo_set.add(e_cur.id)
                            out_lo.append(e_cur.id)
                        m_cur = e_cur.to_id if e_cur.from_id == n_cur else e_cur.from_id
                        if m_cur == root or m_cur in seen_lo:
                            break
                        seen_lo.add(m_cur)
                        es_m = c_adj_env.get(m_cur, [])
                        if len(es_m) != 2:
                            break
                        e_cur = next(x for x in es_m if x.id != e_cur.id)
                        n_cur = m_cur
                return out_lo

            def wins(idx_w: int, edge_ids: Iterable[str]) -> bool:
                return any(winner.get(eid) == idx_w for eid in edge_ids)

            for p_hw in sorted(hw_set_movers):
                for idx_hw in range(hw_set_first, hw_set_end):
                    if wins(idx_hw, leg_of(p_hw)):
                        if disagreeing_set_movers_out is not None:
                            disagreeing_set_movers_out.add(p_hw)
                        break

            for idx_r, r_env in enumerate(results_env):
                if check_valve_feeds_ring_out is not None:
                    check_valve_feeds_ring_out.update(
                        v for v in r_env.ring if wins(idx_r, pipes_of(v))
                    )
                if check_valve_against_pump_out is not None:
                    check_valve_against_pump_out.update(
                        v for v in r_env.against if wins(idx_r, leg_of(v))
                    )
                if mover_against_balance_out is not None:
                    mover_against_balance_out.update(
                        p for p in r_env.mover_against if wins(idx_r, leg_of(p))
                    )
                loop_unbalanced_edges.update(
                    e_id for e_id in r_env.unbalanced if winner.get(e_id) == idx_r
                )
                if parallel_leg_edge_ids_out is not None:
                    parallel_leg_edge_ids_out.update(
                        e_id for e_id in r_env.parallel if winner.get(e_id) == idx_r
                    )

            if check_valve_ambiguous_out is not None:
                amb_ids = sorted({aid for r_env in results_env for aid in r_env.amb})
                for aid in amb_ids:
                    label = None
                    for idx_r, r_env in enumerate(results_env):
                        if wins(idx_r, pipes_of(aid)):
                            label = r_env.amb.get(aid)
                            if label is not None:
                                break
                    if label is None:
                        label = next(
                            r_env.amb[aid] for r_env in results_env if aid in r_env.amb
                        )
                    check_valve_ambiguous_out[aid] = label

    # Sprinkler remote-area cap
    if sprinkler_demand_cap is not None:
        cap_m3s = sprinkler_demand_cap.cubic_meters_per_second
        for e in net.edges:
            if e.service != ServiceType.fireSprinkler:
                continue
            q_sp = all_flows.get(e.id)
            if q_sp is not None and q_sp.cubic_meters_per_second > cap_m3s:
                all_flows[e.id] = sprinkler_demand_cap

    def is_tank(nid: str) -> bool:
        return is_fire_system_boundary(net.node_by_id(nid))

    fire_edges = [e for e in net.edges if is_fire_service(e.service)]
    fire_adj: dict[str, list[NetEdge]] = {}
    for e in fire_edges:
        fire_adj.setdefault(e.from_id, []).append(e)
        fire_adj.setdefault(e.to_id, []).append(e)

    def home_of(e: NetEdge) -> FireSystem | None:
        for s in owners_of.get(e.id, ()):
            if e.id not in s.source_edge_ids:
                return s
        return None

    edge_ids_of: dict[int, set[str]] = {
        id(s): {e.id for e in s.edges} for s in rating_systems
    }

    def downstream_of(
        e: NetEdge,
        *,
        scope: set[str] | None = None,
        unoriented: bool = False,
    ) -> list[NetEdge]:
        frm = edge_flow_from.get(e.id)
        oriented = frm in (e.from_id, e.to_id)
        if not oriented and not unoriented:
            return []
        starts = (
            [e.from_id, e.to_id]
            if not oriented
            else [e.to_id if frm == e.from_id else e.from_id]
        )
        out_ds: list[NetEdge] = []
        reached: set[str] = {e.id}
        seen_ds: set[str] = set()
        st_ds: list[str] = []
        for s_n in starts:
            if not is_tank(s_n) and s_n not in seen_ds:
                seen_ds.add(s_n)
                st_ds.append(s_n)
        while st_ds:
            cur_ds = st_ds.pop()
            for x in fire_adj.get(cur_ds, ()):
                if scope is not None and x.id not in scope:
                    continue
                xf = edge_flow_from.get(x.id)
                xo = xf in (x.from_id, x.to_id)
                if (xf != cur_ds) if xo else (not unoriented):
                    continue
                if x.id in reached:
                    continue
                reached.add(x.id)
                out_ds.append(x)
                o_ds = x.to_id if x.from_id == cur_ds else x.from_id
                if is_tank(o_ds):
                    continue
                if o_ds not in seen_ds:
                    seen_ds.add(o_ds)
                    st_ds.append(o_ds)
        return out_ds

    # Hydrant standpipe design flow
    if hydrant_design_flow is not None and hydrant_design_flow.cubic_meters_per_second > 0.0:
        per_box = leaf_demand.get(ServiceType.fireHydrant, FlowRate(0.0)).cubic_meters_per_second
        hydrant_edges = [e for e in net.edges if e.service == ServiceType.fireHydrant]
        hydrant_adj: dict[str, list[NetEdge]] = {}
        for e in hydrant_edges:
            hydrant_adj.setdefault(e.from_id, []).append(e)
            hydrant_adj.setdefault(e.to_id, []).append(e)

        on_cycle: set[str] = set()
        ring_edges_of: dict[str, list[NetEdge]] = {}
        seen_node_ring: set[str] = set()

        def end_key(x: NetEdge, nid: str) -> str:
            return f"{nid}#{x.id}" if is_tank(nid) else nid

        for e0 in hydrant_edges:
            start_r = e0.to_id if is_tank(e0.from_id) else e0.from_id
            if is_tank(start_r) or start_r in seen_node_ring:
                continue
            comp_nodes: set[str] = {start_r}
            comp_edges_map: dict[str, NetEdge] = {}
            st_ring: list[str] = [start_r]
            while st_ring:
                cur_r = st_ring.pop()
                for x in fire_adj.get(cur_r, ()):
                    comp_edges_map[x.id] = x
                    o_r = x.to_id if x.from_id == cur_r else x.from_id
                    if is_tank(o_r):
                        continue
                    if o_r not in comp_nodes:
                        comp_nodes.add(o_r)
                        st_ring.append(o_r)
            seen_node_ring.update(comp_nodes)
            virtual_nodes: set[str] = set()
            for x in comp_edges_map.values():
                virtual_nodes.add(end_key(x, x.from_id))
                virtual_nodes.add(end_key(x, x.to_id))
            if len(comp_edges_map) <= len(virtual_nodes) - 1:
                continue
            c_ids = sorted(comp_edges_map.keys())
            comp_list = [comp_edges_map[cid] for cid in c_ids]
            group_of: dict[str, int] = {}
            g_idx = 0
            for blk in cycle_blocks(
                [
                    (
                        cid,
                        end_key(comp_edges_map[cid], comp_edges_map[cid].from_id),
                        end_key(comp_edges_map[cid], comp_edges_map[cid].to_id),
                    )
                    for cid in c_ids
                ]
            ):
                for bid in blk:
                    group_of[bid] = g_idx
                g_idx += 1
            cyc = set(group_of.keys())
            hydrant_groups = {
                group_of[cid]
                for cid in cyc
                if comp_edges_map[cid].service == ServiceType.fireHydrant
            }
            for cid in cyc:
                if group_of[cid] not in hydrant_groups:
                    continue
                on_cycle.add(cid)
                ring_edges_of[cid] = comp_list

        class_ii_flow = standpipe_flow(1, standpipe_class=StandpipeClass.classII)

        def sprinkler_downstream(e: NetEdge) -> bool:
            home = home_of(e)
            for x in downstream_of(
                e,
                scope=(None if home is None else edge_ids_of[id(home)]),
                unoriented=True,
            ):
                if x.service != ServiceType.fireSprinkler:
                    continue
                for end_id in (x.from_id, x.to_id):
                    nn = net.node_by_id(end_id)
                    if (
                        nn is not None
                        and nn.role == NodeRole.fixture
                        and not is_supply_inlet_component(nn.component)
                    ):
                        return True
            return False

        def with_sprinkler_floor(e: NetEdge, flow: FlowRate) -> FlowRate:
            if (
                sprinkler_demand_cap is not None
                and sprinkler_demand_cap.cubic_meters_per_second
                > flow.cubic_meters_per_second
                and sprinkler_downstream(e)
            ):
                return sprinkler_demand_cap
            return flow

        def ring_flow(e: NetEdge) -> FlowRate:
            home = home_of(e)
            home_ids = None if home is None else edge_ids_of[id(home)]
            ring = ring_edges_of[e.id]
            stacks = max(
                1,
                parallel_standpipe_count(
                    net, [x for x in ring if home_ids is None or x.id in home_ids]
                ),
            )
            served = standpipe_flow(stacks)
            return with_sprinkler_floor(
                e,
                (
                    served
                    if served.cubic_meters_per_second
                    < hydrant_design_flow.cubic_meters_per_second
                    else hydrant_design_flow
                ),
            )

        for e in hydrant_edges:
            q_h = all_flows.get(e.id)
            if q_h is None:
                continue
            home = home_of(e)
            if home is not None and not home.standpipe_term_applies(net):
                continue
            home_hydrant = (
                None
                if home is None
                else {x.id for x in home.edges if x.service == ServiceType.fireHydrant}
            )

            def downstream_hydrant(
                _e: NetEdge = e, _hh: set[str] | None = home_hydrant
            ) -> list[NetEdge] | None:
                frm = edge_flow_from.get(_e.id)
                if frm != _e.from_id and frm != _e.to_id:
                    return None
                down = _e.to_id if frm == _e.from_id else _e.from_id
                seen_dh: set[str] = {down}
                reached_dh: set[str] = {_e.id}
                ds_list: list[NetEdge] = [_e]
                st_dh: list[str] = [down]
                while st_dh:
                    cur_dh = st_dh.pop()
                    for x in hydrant_adj.get(cur_dh, ()):
                        if _hh is not None and x.id not in _hh:
                            continue
                        if x.id in reached_dh:
                            continue
                        reached_dh.add(x.id)
                        ds_list.append(x)
                        o_dh = x.to_id if x.from_id == cur_dh else x.from_id
                        if o_dh not in seen_dh:
                            seen_dh.add(o_dh)
                            st_dh.append(o_dh)
                return ds_list

            downstream = downstream_hydrant()

            def feeds_stack(_ds: list[NetEdge] | None = downstream) -> bool:
                return (
                    _ds is not None
                    and any(x.kind == EdgeKind.riser for x in _ds)
                    and parallel_standpipe_count(net, _ds) >= 1
                )

            if e.id in class_ii_hydrant_edge_ids:
                trunk = (
                    e.id in on_cycle
                    or e.kind == EdgeKind.riser
                    or q_h.cubic_meters_per_second > per_box * (1.0 + 1e-9) + 1e-12
                    or feeds_stack()
                )
                if trunk:
                    flow_h = class_ii_flow
                    if (
                        sprinkler_demand_cap is not None
                        and sprinkler_demand_cap.cubic_meters_per_second
                        > flow_h.cubic_meters_per_second
                        and sprinkler_downstream(e)
                    ):
                        flow_h = sprinkler_demand_cap
                    all_flows[e.id] = flow_h
                continue

            if e.id in on_cycle:
                all_flows[e.id] = ring_flow(e)
                continue

            trunk = (
                e.kind == EdgeKind.riser
                or q_h.cubic_meters_per_second > per_box * (1.0 + 1e-9) + 1e-12
                or feeds_stack()
            )
            if not trunk:
                continue
            flow_h = hydrant_design_flow
            if downstream is not None:
                stacks = max(1, parallel_standpipe_count(net, downstream))
                served = standpipe_flow(stacks)
                if served.cubic_meters_per_second < flow_h.cubic_meters_per_second:
                    flow_h = served
            all_flows[e.id] = with_sprinkler_floor(e, flow_h)

        def is_hydrant_outlet(nid: str) -> bool:
            nn = net.node_by_id(nid)
            return nn is not None and nn.component in (
                NodeComponent.hydrantBox,
                NodeComponent.hoseReel,
            )

        standpipe_sprinkler: set[str] = set()
        class_ii_sprinkler: set[str] = set()
        for e in fire_edges:
            q_f = all_flows.get(e.id)
            if q_f is None:
                continue
            home = home_of(e)
            if home is None or not home.standpipe_term_applies(net):
                continue
            class_ii = all(is_class_ii(s) for s in owners_of[e.id])

            def mark_trunk(_e: NetEdge = e, _c2: bool = class_ii) -> None:
                if _e.service != ServiceType.fireSprinkler:
                    return
                standpipe_sprinkler.add(_e.id)
                if _c2:
                    class_ii_sprinkler.add(_e.id)

            if e.id in on_cycle:
                if e.service == ServiceType.fireHydrant:
                    continue
                target = class_ii_flow if class_ii else ring_flow(e)
                mark_trunk()
            else:
                down_f = downstream_of(e, scope=edge_ids_of[id(home)], unoriented=True)
                outlets: set[str] = {
                    end_id
                    for x in (e, *down_f)
                    for end_id in (x.from_id, x.to_id)
                    if is_hydrant_outlet(end_id)
                }
                trunk = (
                    len(outlets) >= 2
                    or (e.kind == EdgeKind.riser and bool(outlets))
                    or (
                        bool(outlets)
                        and any(x.kind == EdgeKind.riser for x in down_f)
                        and parallel_standpipe_count(net, [e, *down_f]) >= 1
                    )
                )
                if not trunk:
                    continue
                mark_trunk()
                if class_ii:
                    target = class_ii_flow
                else:
                    stacks = max(1, parallel_standpipe_count(net, [e, *down_f]))
                    served = standpipe_flow(stacks)
                    target = (
                        served
                        if served.cubic_meters_per_second
                        < hydrant_design_flow.cubic_meters_per_second
                        else hydrant_design_flow
                    )
            target = with_sprinkler_floor(e, target)
            if target.cubic_meters_per_second > q_f.cubic_meters_per_second + 1e-12:
                all_flows[e.id] = target

        if standpipe_sprinkler:
            ctx = ctx.with_hose_station_edges(
                set(ctx.hose_station_edge_ids) | class_ii_sprinkler
            ).with_standpipe_edges(set(ctx.standpipe_edge_ids) | standpipe_sprinkler)

    def has_pump(s: FireSystem) -> bool:
        return any(
            (nn := net.node_by_id(nid)) is not None
            and nn.component in (NodeComponent.pump, NodeComponent.boosterSet)
            for nid in s.node_ids
        )

    design_flow_by_system: dict[int, FlowRate | None] = {}

    def design_flow_of(s: FireSystem) -> FlowRate | None:
        sid = id(s)
        if sid in design_flow_by_system:
            return design_flow_by_system[sid]
        if s.standpipe_term_applies(net) and hydrant_design_flow is None:
            design_flow_by_system[sid] = None
            return None
        own = fire_system_design_flow(
            net,
            s,
            sprinkler_demand=sprinkler_demand_cap,
            standpipe_cap=hydrant_design_flow,
        )
        fill = fill_tank.get(sid)
        if own is not None and fill is not None and has_pump(s):
            fed = fire_transfer_fed_flow(
                net,
                s,
                fill,
                rating_systems,
                sprinkler_demand=sprinkler_demand_cap,
                destination_tank_of=destination_tank_of,
                standpipe_cap=hydrant_design_flow,
            )
            if fed is not None and fed.cubic_meters_per_second > own.cubic_meters_per_second:
                design_flow_by_system[sid] = fed
                return fed
        if own is not None or not has_pump(s):
            design_flow_by_system[sid] = own
            return own
        tank = destination_tank_of(s)
        if tank is None:
            design_flow_by_system[sid] = None
            return None
        res_df = fire_transfer_fed_flow(
            net,
            s,
            tank,
            rating_systems,
            sprinkler_demand=sprinkler_demand_cap,
            destination_tank_of=destination_tank_of,
            standpipe_cap=hydrant_design_flow,
        )
        design_flow_by_system[sid] = res_df
        return res_df

    for s in rating_systems:
        if fire_system_has_terminal(net, s) or not has_pump(s):
            continue
        q_sys = design_flow_of(s)
        if q_sys is None:
            continue
        for e in s.edges:
            if e.id in s.source_edge_ids:
                continue
            if e.id in all_flows:
                all_flows[e.id] = q_sys

    # Backlog Z-1 — lower zone room filling next break tank along fill path
    for s in rating_systems:
        fill = fill_tank.get(id(s))
        if fill is None or not fire_system_has_terminal(net, s) or not has_pump(s):
            continue
        fed = fire_transfer_fed_flow(
            net,
            s,
            fill,
            rating_systems,
            sprinkler_demand=sprinkler_demand_cap,
            destination_tank_of=destination_tank_of,
            standpipe_cap=hydrant_design_flow,
        )
        if fed is None or not (fed.cubic_meters_per_second > 0.0):
            continue
        for eid in fire_fill_path_edge_ids(net, s, fill):
            q_fp = all_flows.get(eid)
            if (
                q_fp is not None
                and fed.cubic_meters_per_second > q_fp.cubic_meters_per_second + 1e-12
            ):
                all_flows[eid] = fed

    for e in fire_edges:
        best_src: FlowRate | None = None
        for s in owners_of.get(e.id, ()):
            if e.id not in s.source_edge_ids:
                continue
            q_s = design_flow_of(s)
            if q_s is not None and (
                best_src is None
                or q_s.cubic_meters_per_second > best_src.cubic_meters_per_second
            ):
                best_src = q_s
        if best_src is not None and e.id in all_flows:
            all_flows[e.id] = best_src

    fire_pump_rated: dict[str, FlowRate] = {}
    for s in rating_systems:
        q_pr = design_flow_of(s)
        if s.yard_hydrant_ids(net) and (
            q_pr is None or q_pr.cubic_meters_per_second < k_yard_hydrant_flow_lps / 1000.0
        ):
            q_pr = FlowRate(k_yard_hydrant_flow_lps / 1000.0)
        if q_pr is None or q_pr.cubic_meters_per_second <= 0.0:
            continue
        for nid in s.node_ids:
            nn = net.node_by_id(nid)
            if nn is None or nn.component not in (NodeComponent.pump, NodeComponent.boosterSet):
                continue
            if nid in jockey_map:
                continue
            prev_pr = fire_pump_rated.get(nid)
            if prev_pr is None or prev_pr.cubic_meters_per_second < q_pr.cubic_meters_per_second:
                fire_pump_rated[nid] = q_pr
    if fire_pump_rated_flow_out is not None:
        fire_pump_rated_flow_out.update(fire_pump_rated)

    mixed_system_ids: set[int] = {
        id(s)
        for s in rating_systems
        if any(e.service == ServiceType.fireHydrant for e in s.edges)
        and any(e.service == ServiceType.fireSprinkler for e in s.edges)
    }
    fresh_fire_edge_ids: set[str] = set()
    reoriented_fire_edge_ids: set[str] = set()
    if mixed_system_ids:
        def in_mixed(e: NetEdge) -> bool:
            return any(id(s) in mixed_system_ids for s in owners_of.get(e.id, ()))

        for e in fire_edges:
            if e.id in all_flows and e.id in edge_flow_from:
                continue
            if not in_mixed(e):
                continue
            ha = fire_hops.get(e.from_id)
            hb = fire_hops.get(e.to_id)
            if ha is None or hb is None or ha == hb:
                continue
            edge_flow_from[e.id] = e.from_id if ha < hb else e.to_id
            fresh_fire_edge_ids.add(e.id)

        for mover in net.nodes:
            if mover.role != NodeRole.plant or mover.component not in (
                NodeComponent.pump,
                NodeComponent.boosterSet,
            ):
                continue
            legs_ms = fire_hop_seeds.suction_start.get(mover.id)
            for start_e in fire_adj.get(mover.id, ()):
                on_suction = legs_ms.get(start_e.id) if legs_ms is not None else None
                here = mover.id
                edge_cur = start_e
                seen_mv: set[str] = {mover.id}
                while True:
                    if not in_mixed(edge_cur) or edge_cur.id not in all_flows:
                        break
                    nxt = edge_cur.to_id if edge_cur.from_id == here else edge_cur.from_id
                    h_here = fire_hops.get(here)
                    h_next = fire_hops.get(nxt)
                    next_verdict = (
                        None
                        if nxt == mover.id
                        else fire_hop_seeds.suction_start.get(nxt, {}).get(edge_cur.id)
                    )
                    if next_verdict is not None:
                        lower = here if next_verdict else nxt
                    elif on_suction is not None:
                        lower = nxt if on_suction else here
                    elif h_here is None or h_next is None or h_here == h_next:
                        lower = None
                    else:
                        lower = here if h_here < h_next else nxt

                    if lower is not None and edge_flow_from.get(edge_cur.id) != lower:
                        edge_flow_from[edge_cur.id] = lower
                        if edge_cur.id not in fresh_fire_edge_ids:
                            reoriented_fire_edge_ids.add(edge_cur.id)
                    nn = net.node_by_id(nxt)
                    onward_mv = [x for x in fire_adj.get(nxt, ()) if x.id != edge_cur.id]
                    if (
                        nxt in seen_mv
                        or nn is None
                        or nn.role == NodeRole.plant
                        or len(onward_mv) != 1
                    ):
                        break
                    seen_mv.add(nxt)
                    here = nxt
                    edge_cur = onward_mv[0]

    for _pass in range(4):
        if not mixed_system_ids:
            break
        changed = False
        for e in fire_edges:
            q_m = all_flows.get(e.id)
            if q_m is None and e.id in fresh_fire_edge_ids:
                q_m = FlowRate(0.0)
            if q_m is None:
                continue
            owners = owners_of.get(e.id, [])
            if not any(id(s) in mixed_system_ids for s in owners):
                continue
            scope_m: set[str] = {eid for s in owners for eid in edge_ids_of[id(s)]}
            best_m = q_m.cubic_meters_per_second
            for x in downstream_of(
                e, scope=(scope_m if scope_m else None), unoriented=True
            ):
                if x.service == e.service and e.id not in reoriented_fire_edge_ids:
                    continue
                qx = all_flows.get(x.id)
                qxv = qx.cubic_meters_per_second if qx is not None else 0.0
                if qxv > best_m + 1e-12:
                    best_m = qxv
            if best_m > q_m.cubic_meters_per_second + 1e-12:
                all_flows[e.id] = FlowRate(best_m)
                changed = True
        if not changed:
            break

    if fresh_fire_edge_ids or reoriented_fire_edge_ids:
        raised = {
            eid
            for eid in fresh_fire_edge_ids
            if (qf := all_flows.get(eid)) is not None and qf.cubic_meters_per_second > 0.0
        }
        for eid in fresh_fire_edge_ids:
            if eid not in raised:
                edge_flow_from.pop(eid, None)
        touched = raised | reoriented_fire_edge_ids
        carrying: set[str] = set(raised)
        for e in fire_edges:
            qf = all_flows.get(e.id)
            if (
                qf is not None
                and qf.cubic_meters_per_second > 0.0
                and any(id(s) in mixed_system_ids for s in owners_of.get(e.id, ()))
            ):
                carrying.add(e.id)

        by_ends: dict[tuple[str, str], list[tuple[str, list[str]]]] = {}
        for pump in net.nodes:
            if pump.role != NodeRole.plant or pump.component not in (
                NodeComponent.pump,
                NodeComponent.boosterSet,
            ):
                continue
            at_p = fire_adj.get(pump.id, [])
            if len(at_p) != 2 or not all(e.id in carrying for e in at_p):
                continue
            leg_ids: list[str] = []
            ends_p: list[str] = []
            for start_e in at_p:
                here = pump.id
                edge_cur = start_e
                seen_p2: set[str] = {pump.id}
                while True:
                    leg_ids.append(edge_cur.id)
                    nxt = edge_cur.to_id if edge_cur.from_id == here else edge_cur.from_id
                    onward_p2 = [x for x in fire_adj.get(nxt, ()) if x.id != edge_cur.id]
                    nn = net.node_by_id(nxt)
                    if (
                        nxt in seen_p2
                        or nn is None
                        or nn.role == NodeRole.plant
                        or len(onward_p2) != 1
                        or onward_p2[0].id not in carrying
                    ):
                        ends_p.append(nxt)
                        break
                    seen_p2.add(nxt)
                    here = nxt
                    edge_cur = onward_p2[0]
            ends_p.sort()
            by_ends.setdefault((ends_p[0], ends_p[1]), []).append((pump.id, leg_ids))

        def group_cmp(
            a: tuple[str, list[str]], b: tuple[str, list[str]]
        ) -> int:
            na, nb = net.node_by_id(a[0]), net.node_by_id(b[0])
            if na is None or nb is None:
                return natural_id_compare(a[0], b[0])
            return draw_order_compare(na, nb)

        for group in by_ends.values():
            if len(group) < 2:
                continue
            if not any(any(lid in touched for lid in m_legs) for _pid, m_legs in group):
                continue
            group.sort(key=functools.cmp_to_key(group_cmp))
            if parallel_leg_edge_ids_out is not None:
                for _pid, leg_ids in group[1:]:
                    parallel_leg_edge_ids_out.update(leg_ids)

    result = size_network(net, all_flows, ctx, size_overrides=overrides)
    _floor_zero_balanced_loop_edges(
        net=net,
        result=result,
        all_flows=all_flows,
        edge_flow_from=edge_flow_from,
        zero_balanced=zero_balanced_edge_ids,
        size_overrides=overrides,
    )

    for sk, sv in sanitary.items():
        ov = overrides.get(sk)
        result[sk] = (
            sv
            if ov is None
            else apply_size_override(
                sv,
                ov,
                ctx=ctx,
                edge=net.edge_by_id(sk),
                code_minimum=sv.diameter,
                minimum_compliant=sv.diameter,
            )
        )
    for stk, stv in storm_sizing.items():
        ov = overrides.get(stk)
        e_st = net.edge_by_id(stk)
        result[stk] = (
            stv
            if ov is None
            else apply_size_override(
                stv,
                ov,
                ctx=ctx,
                manning_run=(e_st is None or e_st.kind != EdgeKind.riser),
                minimum_compliant=stv.diameter,
            )
        )

    _clamp_gravity_no_reducer(
        net=net,
        result=result,
        edge_flow_from=edge_flow_from,
        size_overrides=overrides,
        ctx=ctx,
    )

    for eid in loop_unbalanced_edges:
        sized = result.get(eid)
        if sized is not None:
            result[eid] = sized.with_loop_unbalanced(True)
    for eid in demand_extrapolated_edges:
        sized = result.get(eid)
        if sized is not None:
            result[eid] = sized.with_demand_curve_extrapolated(True)

    edge_flow_from.update(fill_edge_flow_from)

    # Round 34 / 37 / 55 / 62 / 63 — FDC supply inlet chains
    for inlet in net.nodes:
        if not is_supply_inlet_component(inlet.component):
            continue
        incident = net.edges_at(inlet.id)
        if len(incident) != 1:
            continue
        cur_in = inlet.id
        edge_in = incident[0]
        seen_in: set[str] = set()
        chain_in: list[NetEdge] = []
        join_node: str | None = None
        while edge_in.id not in seen_in:
            seen_in.add(edge_in.id)
            if result.get(edge_in.id) is None and not is_fire_service(edge_in.service):
                break
            edge_flow_from[edge_in.id] = cur_in
            chain_in.append(edge_in)
            nxt_in = edge_in.to_id if edge_in.from_id == cur_in else edge_in.from_id
            next_node = net.node_by_id(nxt_in)
            fire_chain = is_fire_service(edge_in.service)
            onward_in = [
                e
                for e in net.edges_at(nxt_in)
                if e.id != edge_in.id
                and (is_fire_service(e.service) if fire_chain else e.service == edge_in.service)
            ]
            if (
                len(onward_in) != 1
                or next_node is None
                or next_node.role == NodeRole.plant
                or next_node.role == NodeRole.fixture
            ):
                join_node = nxt_in
                break
            cur_in = nxt_in
            edge_in = onward_in[0]

        fire = edge_in.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler)
        if not fire or join_node is None or not chain_in:
            continue
        chain_ids = {e.id for e in chain_in}
        design_lps = 0.0
        for e in net.edges_at(join_node):
            if e.id in chain_ids or not is_fire_service(e.service):
                continue
            r_j = result.get(e.id)
            q_j = r_j.flow.in_liters_per_second if r_j is not None else 0.0
            if q_j > design_lps:
                design_lps = q_j
        for s in rating_systems:
            if join_node not in s.node_ids:
                continue
            for nid in s.node_ids:
                q_pr2 = fire_pump_rated.get(nid)
                qv2 = q_pr2.in_liters_per_second if q_pr2 is not None else 0.0
                if qv2 > design_lps:
                    design_lps = qv2
        for e in chain_in:
            ov = overrides.get(e.id)
            if ov is not None and result.get(e.id) is not None:
                continue
            fmin = ctx.fire_minimum_for(e)
            r_fdc = water.size_for_flow(
                flow=FlowRate.liters_per_second(design_lps),
                max_velocity=ctx.max_fire_velocity,
                material=ctx.pipe_material,
                min_diameter=Diameter.mm(
                    max(k_fdc_min_bore_mm, fmin.in_millimeters if fmin is not None else 0.0)
                ),
            )
            sized_fdc = EdgeSizing(
                edge_id=e.id,
                service=e.service,
                flow=FlowRate.liters_per_second(design_lps),
                diameter=r_fdc.diameter,
                velocity=r_fdc.velocity,
                over_capacity=r_fdc.over_velocity,
            )
            result[e.id] = (
                sized_fdc
                if ov is None
                else apply_size_override(sized_fdc, ov, ctx=ctx, edge=e)
            )

    # Round 50 / 67 / 71 — roof tank gravity feed / standby into pumped standpipe
    def carries(eid: str) -> bool:
        r_c = result.get(eid)
        return (r_c.flow.cubic_meters_per_second if r_c is not None else 0.0) > 1e-12

    for tank in net.nodes:
        if tank.component != NodeComponent.roofTank:
            continue
        standby = (
            tank.id in fire_hop_seeds.discharge_only
            and tank.id not in fire_hop_seeds.suction_tanks
            and tank.id not in fire_hop_seeds.break_tanks
            and tank.id not in fire_hop_seeds.destinations
        )
        for first_rt in net.edges_at(tank.id):
            if not is_fire_service(first_rt.service):
                continue
            if carries(first_rt.id) and not standby:
                continue
            cur_rt = tank.id
            edge_rt = first_rt
            seen_rt: set[str] = {tank.id}
            chain_rt: list[tuple[NetEdge, str]] = []
            join_node_rt: str | None = None
            while True:
                if carries(edge_rt.id) and not standby:
                    break
                chain_rt.append((edge_rt, cur_rt))
                nxt_rt = edge_rt.to_id if edge_rt.from_id == cur_rt else edge_rt.from_id
                if nxt_rt in seen_rt:
                    break
                seen_rt.add(nxt_rt)
                onward_rt = [
                    e
                    for e in net.edges_at(nxt_rt)
                    if e.id != edge_rt.id and is_fire_service(e.service)
                ]
                nn_rt = net.node_by_id(nxt_rt)
                pass_through = (
                    standby
                    and len(onward_rt) == 1
                    and nn_rt is not None
                    and nn_rt.role != NodeRole.plant
                    and nn_rt.role != NodeRole.fixture
                )
                if not pass_through and any(carries(e.id) for e in onward_rt):
                    join_node_rt = nxt_rt
                    break
                if (
                    len(onward_rt) != 1
                    or nn_rt is None
                    or nn_rt.role == NodeRole.plant
                    or nn_rt.role == NodeRole.fixture
                ):
                    break
                cur_rt = nxt_rt
                edge_rt = onward_rt[0]

            if join_node_rt is None or not chain_rt:
                continue
            chain_rt_ids = {e.id for e, _ in chain_rt}
            design_lps_rt = 0.0
            join_mm_rt = 0.0
            for e in net.edges_at(join_node_rt):
                if e.id in chain_rt_ids or not is_fire_service(e.service):
                    continue
                r_j = result.get(e.id)
                if r_j is None:
                    continue
                q_j = r_j.flow.in_liters_per_second
                if q_j > design_lps_rt + 1e-12 or (
                    abs(q_j - design_lps_rt) <= 1e-12
                    and r_j.diameter.in_millimeters > join_mm_rt
                ):
                    design_lps_rt = q_j
                    join_mm_rt = r_j.diameter.in_millimeters
            if design_lps_rt <= 0.0:
                continue
            for e, frm_rt in chain_rt:
                edge_flow_from[e.id] = frm_rt
                as_riser = NetEdge(
                    id=e.id,
                    from_id=e.from_id,
                    to_id=e.to_id,
                    service=e.service,
                    kind=EdgeKind.riser,
                )
                prior = result.get(e.id) if standby else None
                chain_lps = max(
                    design_lps_rt,
                    prior.flow.in_liters_per_second if prior is not None else 0.0,
                )
                fmin_r = ctx.fire_minimum_for(as_riser)
                floor_mm = max(
                    max(
                        join_mm_rt,
                        prior.diameter.in_millimeters if prior is not None else 0.0,
                    ),
                    fmin_r.in_millimeters if fmin_r is not None else 0.0,
                )
                r_rt = water.size_for_flow(
                    flow=FlowRate.liters_per_second(chain_lps),
                    max_velocity=ctx.max_fire_velocity,
                    material=ctx.pipe_material,
                    min_diameter=Diameter.mm(floor_mm),
                )
                sized_rt = EdgeSizing(
                    edge_id=e.id,
                    service=e.service,
                    flow=FlowRate.liters_per_second(chain_lps),
                    diameter=r_rt.diameter,
                    velocity=r_rt.velocity,
                    over_capacity=r_rt.over_velocity,
                )
                ov = overrides.get(e.id)
                result[e.id] = (
                    sized_rt
                    if ov is None
                    else apply_size_override(sized_rt, ov, ctx=ctx, edge=e)
                )

    # Round 67 / 71 — break tank fill sizing across fire services
    def leg_reaches_mover(node_id: str, via: NetEdge) -> bool:
        cur_lr = node_id
        edge_lr = via
        seen_lr: set[str] = {node_id}
        while True:
            nxt_lr = edge_lr.to_id if edge_lr.from_id == cur_lr else edge_lr.from_id
            if nxt_lr in seen_lr:
                return False
            seen_lr.add(nxt_lr)
            nn_lr = net.node_by_id(nxt_lr)
            if nn_lr is None:
                return False
            if _is_fire_mover(nn_lr):
                return True
            if nn_lr.role == NodeRole.plant or nn_lr.role == NodeRole.fixture:
                return False
            onward_lr = [
                x
                for x in net.edges_at(nxt_lr)
                if x.id != edge_lr.id and is_fire_service(x.service)
            ]
            if len(onward_lr) != 1:
                return False
            cur_lr = nxt_lr
            edge_lr = onward_lr[0]

    for tank_id, fed_from in fire_hop_seeds.break_tanks.items():
        suction_legs: list[NetEdge] = []
        fills: list[tuple[list[tuple[NetEdge, str]], str]] = []
        for first_bt in net.edges_at(tank_id):
            if not is_fire_service(first_bt.service):
                continue
            cur_bt = tank_id
            edge_bt = first_bt
            seen_bt: set[str] = {tank_id}
            chain_bt: list[tuple[NetEdge, str]] = []
            end_bt: str | None = None
            to_mover = False
            while True:
                chain_bt.append((edge_bt, cur_bt))
                nxt_bt = edge_bt.to_id if edge_bt.from_id == cur_bt else edge_bt.from_id
                if nxt_bt in seen_bt:
                    break
                seen_bt.add(nxt_bt)
                nn_bt = net.node_by_id(nxt_bt)
                if nn_bt is None:
                    break
                if _is_fire_mover(nn_bt):
                    to_mover = True
                    break
                onward_bt = [
                    x
                    for x in net.edges_at(nxt_bt)
                    if x.id != edge_bt.id and is_fire_service(x.service)
                ]
                if nn_bt.role == NodeRole.plant or nn_bt.role == NodeRole.fixture:
                    break
                if len(onward_bt) != 1:
                    if len(onward_bt) >= 2 and all(
                        leg_reaches_mover(nxt_bt, x) for x in onward_bt
                    ):
                        to_mover = True
                        break
                    end_bt = nxt_bt
                    break
                cur_bt = nxt_bt
                edge_bt = onward_bt[0]
            if to_mover:
                suction_legs.append(first_bt)
            elif end_bt is not None and end_bt in fed_from:
                fills.append((chain_bt, end_bt))

        q_bt = 0.0
        for e in suction_legs:
            r_sl = result.get(e.id)
            f_sl = r_sl.flow.in_liters_per_second if r_sl is not None else 0.0
            if f_sl > q_bt:
                q_bt = f_sl
        if q_bt <= 0.0:
            continue
        for chain_bt, join_node_bt in fills:
            chain_bt_ids = {e.id for e, _ in chain_bt}
            join_mm_bt = 0.0
            for x in net.edges_at(join_node_bt):
                if x.id in chain_bt_ids or not is_fire_service(x.service):
                    continue
                r_x = result.get(x.id)
                if r_x is None or r_x.flow.cubic_meters_per_second <= 1e-12:
                    continue
                if r_x.diameter.in_millimeters > join_mm_bt:
                    join_mm_bt = r_x.diameter.in_millimeters
            ordered_bt = list(reversed(chain_bt))
            frm_bt = join_node_bt
            for e, _ in ordered_bt:
                edge_flow_from[e.id] = frm_bt
                frm_bt = e.to_id if e.from_id == frm_bt else e.from_id
                as_riser = NetEdge(
                    id=e.id,
                    from_id=e.from_id,
                    to_id=e.to_id,
                    service=e.service,
                    kind=EdgeKind.riser,
                )
                fmin_bt = ctx.fire_minimum_for(as_riser)
                floor_mm_bt = max(
                    join_mm_bt,
                    fmin_bt.in_millimeters if fmin_bt is not None else 0.0,
                )
                r_bt = water.size_for_flow(
                    flow=FlowRate.liters_per_second(q_bt),
                    max_velocity=ctx.max_fire_velocity,
                    material=ctx.pipe_material,
                    min_diameter=Diameter.mm(floor_mm_bt),
                )
                sized_bt = EdgeSizing(
                    edge_id=e.id,
                    service=e.service,
                    flow=FlowRate.liters_per_second(q_bt),
                    diameter=r_bt.diameter,
                    velocity=r_bt.velocity,
                    over_capacity=r_bt.over_velocity,
                )
                ov = overrides.get(e.id)
                result[e.id] = (
                    sized_bt
                    if ov is None
                    else apply_size_override(sized_bt, ov, ctx=ctx, edge=e)
                )

    # Round 37 / 55 — jockey pump leg sizing
    for mover_id, q_jck in jockey_map.items():
        mover_n = net.node_by_id(mover_id)
        if mover_n is None:
            continue
        for e in _jockey_leg_edges(net, mover_id):
            if parallel_leg_edge_ids_out is not None:
                parallel_leg_edge_ids_out.discard(e.id)
            current = result.get(e.id)
            if current is None:
                continue
            r_jck = water.size_for_flow(
                flow=q_jck,
                max_velocity=ctx.max_fire_velocity,
                material=ctx.pipe_material,
                min_diameter=Diameter.mm(k_min_sprinkler_pipe_diameter_mm),
            )
            ov = overrides.get(e.id)
            if ov is not None:
                result[e.id] = apply_size_override(
                    EdgeSizing(
                        edge_id=e.id,
                        service=e.service,
                        flow=q_jck,
                        diameter=r_jck.diameter,
                        velocity=r_jck.velocity,
                        over_capacity=r_jck.over_velocity,
                        flow_from_id=current.flow_from_id,
                    ),
                    ov,
                    ctx=ctx,
                    edge=e,
                )
                continue
            result[e.id] = EdgeSizing(
                edge_id=e.id,
                service=e.service,
                flow=q_jck,
                diameter=r_jck.diameter,
                velocity=r_jck.velocity,
                over_capacity=r_jck.over_velocity,
            )

    # Attach read-only flow orientation last (flipping extract air)
    for eid, frm_final in edge_flow_from.items():
        sized_f = result.get(eid)
        if sized_f is None:
            continue
        frm_use: str | None = frm_final
        if sized_f.service.is_extract_air and frm_use is not None:
            e_f = net.edge_by_id(eid)
            if e_f is not None:
                frm_use = e_f.to_id if frm_use == e_f.from_id else e_f.from_id
        result[eid] = sized_f.with_flow_from(frm_use)

    return result


_autoSizeNetworkCore = _auto_size_network_core
autoSizeNetwork = auto_size_network

export_camel_aliases(globals())
