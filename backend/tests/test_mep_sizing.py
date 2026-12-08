"""Comprehensive unit tests for the Wave 1 MEP+Fire+HVAC+BOM Sizing Engine Python port.

Ported from packages/mechx_engine/test/*sizing*_test.dart, fire_*_test.dart,
bom_test.dart, consumables_test.dart, pipe_optimizer_test.dart, pump_test.dart,
fan_test.dart, hot_water_test.dart, room_air_test.dart, cooling_load_test.dart,
supply_design_test.dart, and backlog_g1/g2/w1/w5/a2/a3/z1 audit-round tests.
"""
from __future__ import annotations

import importlib
import math
import random

import pytest

from mep_engine.geometry.building import BuildingLevels, Floor, MountingHeights
from mep_engine.geometry.calibration import ScaleCalibration
from mep_engine.hydraulics import head_loss_darcy, manning_flow_full, manning_velocity
from mep_engine.network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    Point2D,
    ServiceType,
    node_elevation,
)
from mep_engine.standards.sni import (
    FlushSystem,
    Occupancy,
    PipeMaterial,
    PlumbingFixture,
    SniProfile,
    VerificationStatus,
)
from mep_engine.units import (
    Area,
    Diameter,
    FlowRate,
    Head,
    Length,
    Power,
    Pressure,
    Velocity,
)


ALL_32_MODULES = (
    "water_supply_sizing",
    "supply_design",
    "pipe_optimizer",
    "operating_point",
    "pump",
    "tank_fill",
    "hot_water",
    "water_heater",
    "drainage_sizing",
    "drainage_advisory",
    "ejector",
    "storm_sizing",
    "duct_sizing",
    "grille_sizing",
    "air_velocity",
    "room_air",
    "cooling_load",
    "cooling_load_detailed",
    "fan",
    "fire_sprinkler",
    "fire_sprinkler_hydraulic",
    "fire_standpipe",
    "fire_index_friction",
    "fire_pump_rating",
    "fire_pump_suction",
    "fire_water_reserve",
    "fire_zones",
    "sprinkler_feed_main",
    "standpipe_outlet_pressure",
    "network_sizing",
    "bom",
    "consumables",
)


def _node(
    nid: str,
    x: float = 0.0,
    y: float = 0.0,
    *,
    sheet_id: str = "s1",
    floor_index: int = 0,
    role: NodeRole = NodeRole.main,
    component: NodeComponent | None = None,
    fixture: PlumbingFixture | None = None,
    tank_capacity_litres: float | None = None,
    tank_refill_hours: float | None = None,
) -> NetNode:
    return NetNode(
        id=nid,
        sheet_id=sheet_id,
        position=Point2D(x, y),
        floor_index=floor_index,
        role=role,
        component=component,
        fixture=fixture,
        tank_capacity_litres=tank_capacity_litres,
        tank_refill_hours=tank_refill_hours,
    )


# ── 0. Module completeness & dual-casing contract ───────────────────────────


@pytest.mark.parametrize("mod_name", ALL_32_MODULES)
def test_all_32_sizing_modules_importable(mod_name: str) -> None:
    mod = importlib.import_module(f"mep_engine.sizing.{mod_name}")
    assert mod is not None


def test_enum_str_and_index_conventions() -> None:
    from mep_engine.sizing.air_velocity import VelocityBandVerdict
    from mep_engine.sizing.bom import FittingType
    from mep_engine.sizing.fire_pump_rating import FirePressureClass
    from mep_engine.sizing.fire_sprinkler import FireHazardClass
    from mep_engine.sizing.fire_standpipe import StandpipeClass
    from mep_engine.sizing.fire_water_reserve import FireTankVerdict
    from mep_engine.sizing.network_sizing import DuctShape, DuctSizingMethod
    from mep_engine.sizing.room_air import AirEquipmentKind

    assert isinstance(DuctShape.round, str)
    assert DuctShape.round == "round"
    assert DuctShape.round.index == 0
    assert DuctShape.rectangular.index == 1
    assert DuctSizingMethod.equalFriction == "equalFriction"
    assert FireHazardClass.ordinaryHazard1 == "ordinaryHazard1"
    assert FireHazardClass.extraHazard.index == 3
    assert StandpipeClass.classII == "classII"
    assert AirEquipmentKind.fcu == "fcu"
    assert isinstance(VelocityBandVerdict, type)
    assert FireTankVerdict.undersized == "undersized"
    assert FirePressureClass.pn16 == "pn16"
    assert FittingType.elbow.index < FittingType.tee.index


# ── 1. Water supply sizing & supply design ──────────────────────────────────


def test_water_supply_sizing() -> None:
    from mep_engine.sizing.water_supply_sizing import (
        design_flow_for_fixture_units,
        designFlowForFixtureUnits,
        size_for_flow,
        sizeForFlow,
        standard_pipe_diameters_mm,
        standardPipeDiametersMm,
    )

    assert len(standard_pipe_diameters_mm) == 12
    assert standardPipeDiametersMm[0] == 15.0
    assert standardPipeDiametersMm[-1] == 200.0
    assert list(standard_pipe_diameters_mm) == sorted(standard_pipe_diameters_mm)

    r = size_for_flow(flow=FlowRate(0.005), max_velocity=Velocity(2.0))
    r_camel = sizeForFlow(flow=FlowRate(0.005), maxVelocity=Velocity(2.0))
    assert r == r_camel
    assert r.diameter.in_millimeters == pytest.approx(65.0, abs=1e-3)
    assert r.velocity.meters_per_second == pytest.approx(1.507, abs=5e-3)
    assert r.reynolds > 0
    assert 0.01 < r.friction_factor < 0.05
    assert r.head_loss_per_metre.meters > 0
    assert r.headLossPerMetre.meters > 0
    assert r.over_velocity is False

    # Overload fallback -> DN200 + overVelocity
    big = size_for_flow(flow=FlowRate(1.0))
    assert big.diameter.in_millimeters == pytest.approx(200.0)
    assert big.overVelocity is True

    # Demand curve helper
    assert design_flow_for_fixture_units(100).in_liters_per_second == pytest.approx(
        3.03333, abs=0.05
    )
    assert designFlowForFixtureUnits(0).inLitersPerSecond == pytest.approx(0.0, abs=1e-9)


def test_supply_design() -> None:
    from mep_engine.sizing.supply_design import (
        SupplyDesignCriteria,
        compute_required_pump_head,
        computeRequiredPumpHead,
    )

    c = SupplyDesignCriteria.recommended()
    assert c.targetFixtureResidualPressure.inBar == pytest.approx(2.25, abs=1e-12)
    assert c.targetResidualHead.meters == pytest.approx(22.9358, abs=1e-3)

    h = compute_required_pump_head(
        static_lift=Length(40.0),
        friction_loss=Head(10.0),
        target_residual_pressure=Pressure(225000.0),
    )
    assert h.meters == pytest.approx(72.9358, abs=1e-3)
    assert computeRequiredPumpHead(
        staticLift=Length(35.0),
        frictionLoss=Head(8.0),
        targetResidualPressure=c.target_fixture_residual_pressure,
    ).meters == pytest.approx(
        c.requiredPumpHead(staticLift=Length(35.0), frictionLoss=Head(8.0)).meters,
        abs=1e-12,
    )

    friction = head_loss_darcy(
        friction_factor=0.02,
        length=Length(100.0),
        diameter=Diameter.mm(50.0),
        velocity=Velocity(2.0),
    )
    assert c.required_pump_head(static_lift=Length(35.0), friction_loss=friction).meters == pytest.approx(
        66.0907, abs=1e-3
    )


# ── 2. Pump, Fan, Operating Point ───────────────────────────────────────────


def test_pump_and_fan_sizing() -> None:
    from mep_engine.sizing.fan import size_fan, sizeFan
    from mep_engine.sizing.pump import (
        motor_oversized_for,
        select_motor,
        size_pump,
        sizePump,
        standard_motor_kw,
    )

    assert len(standard_motor_kw) == 26
    assert standard_motor_kw[0] == pytest.approx(0.37)
    assert standard_motor_kw[-1] == pytest.approx(315.0)

    duty_a = size_pump(
        flow=FlowRate(0.02),
        head=Head(30.0),
        pump_efficiency=0.70,
        motor_efficiency=0.90,
    )
    assert duty_a.hydraulic_power.watts == pytest.approx(5886.0, abs=1e-6)
    assert duty_a.shaft_power.watts == pytest.approx(8408.5714286, abs=1e-3)
    assert duty_a.motor_input_power.watts == pytest.approx(9342.8571429, abs=1e-3)
    assert duty_a.selectedMotor.inKiloWatts == pytest.approx(11.0, abs=1e-9)

    duty_b = sizePump(
        flow=FlowRate(0.002),
        head=Head(10.0),
        pumpEfficiency=0.65,
        motorEfficiency=0.88,
    )
    assert duty_b.hydraulicPower.watts == pytest.approx(196.2, abs=1e-6)
    assert duty_b.selectedMotor.inKiloWatts == pytest.approx(0.37, abs=1e-9)

    assert select_motor(Power.kilo_watts(11.001)).in_kilo_watts == pytest.approx(15.0)
    assert select_motor(Power.kilo_watts(75.001)).in_kilo_watts == pytest.approx(90.0)
    assert motor_oversized_for(Power.kilo_watts(315.001)) is True
    assert motor_oversized_for(Power.kilo_watts(315.0)) is False

    fan_duty = size_fan(airflow=FlowRate(2.0), total_static_pressure=Pressure(300.0))
    assert fan_duty == sizeFan(airflow=FlowRate(2.0), totalStaticPressure=Pressure(300.0))
    assert fan_duty.air_power.watts == pytest.approx(600.0, abs=1e-9)
    assert fan_duty.shaft_power.watts == pytest.approx(600.0 / 0.65, abs=1e-6)
    assert fan_duty.selected_motor.in_kilo_watts == pytest.approx(1.1, abs=1e-9)


# ── 3. Hot-Water Recirculation & Water Heater (G-2) ─────────────────────────


def test_hot_water_recirculation_and_water_heater() -> None:
    from mep_engine.sizing.hot_water import (
        heat_loss_from_length,
        size_hot_water_recirculation,
    )
    from mep_engine.sizing.water_heater import (
        size_water_heater,
        sizeWaterHeater,
        water_heater_phases,
    )

    hw = size_hot_water_recirculation(
        heat_loss=Power(4186.0),
        loop_length=Length(40.0),
        return_diameter=Diameter.mm(25.0),
        allowable_drop_k=5.0,
    )
    assert hw.recirc_flow.in_liters_per_second == pytest.approx(0.2, abs=1e-9)
    assert hw.loop_head.meters == pytest.approx(0.3566842499711116, abs=1e-9)
    assert hw.return_temp_c == pytest.approx(55.0, abs=1e-12)
    assert hw.legionella_risk is False

    hw_risk = size_hot_water_recirculation(
        heat_loss=Power(4186.0),
        loop_length=Length(30.0),
        return_diameter=Diameter.mm(25.0),
        allowable_drop_k=8.0,
    )
    assert hw_risk.returnTempC == pytest.approx(52.0)
    assert hw_risk.legionellaRisk is True
    assert heat_loss_from_length(loop_length=Length(50.0)).watts == pytest.approx(1250.0)

    # Backlog G-2: 6 public lavatories -> 40.8825 L/h recovery, 100 L tank, 2 kW
    wh = size_water_heater(
        fixtures=[PlumbingFixture.lavatory] * 6,
        occupancy=Occupancy.public,
    )
    assert wh is not None
    assert wh.column == "office"
    assert wh.hourly_demand_lph == pytest.approx(36.0 * 3.785411784, abs=1e-9)
    assert wh.recovery_lph == pytest.approx(40.8825, abs=5e-4)
    assert wh.storage_required_l == pytest.approx(81.7649, abs=5e-4)
    assert wh.tank_l == 100
    assert wh.heating_kw_required == pytest.approx(1.69776, abs=5e-5)
    assert wh.element_kw == 2
    assert water_heater_phases(wh.element_kw) == 1

    # Private apartment column
    wh_priv = sizeWaterHeater(
        fixtures=[
            PlumbingFixture.lavatory,
            PlumbingFixture.shower,
            PlumbingFixture.lavatory,
            PlumbingFixture.kitchenSink,
        ],
        occupancy=Occupancy.private,
    )
    assert wh_priv is not None
    assert wh_priv.column == "apartment"
    assert wh_priv.tankL == 80
    assert wh_priv.elementKw == 3

    # None rated -> None
    assert (
        size_water_heater(
            fixtures=[PlumbingFixture.waterClosetFlushValve, None],
            occupancy=Occupancy.public,
        )
        is None
    )


# ── 4. Tank Fill (W-1..W-3) & Auto Tank Capacity (W-5) ──────────────────────


def test_tank_fill_and_auto_tank_capacities() -> None:
    from mep_engine.sizing.network_sizing import SizingContext, auto_size_network
    from mep_engine.sizing.tank_fill import (
        auto_tank_capacities,
        standard_tank_litres,
        tank_fill_flow,
        tank_refill_hours_of,
    )

    gt = _node(
        "gt",
        role=NodeRole.plant,
        component=NodeComponent.groundTank,
        tank_capacity_litres=20000.0,
    )
    rt = _node(
        "rt",
        role=NodeRole.plant,
        component=NodeComponent.roofTank,
        tank_capacity_litres=10000.0,
    )
    assert tank_fill_flow(gt).in_liters_per_second == pytest.approx(1.388889, abs=1e-5)
    assert tank_fill_flow(rt).in_liters_per_second == pytest.approx(2.777778, abs=1e-5)
    assert tank_refill_hours_of(gt) == 4.0
    assert tank_refill_hours_of(rt) == 1.0
    assert tank_fill_flow(_node("p", role=NodeRole.plant, component=NodeComponent.pump, tank_capacity_litres=5000.0)) is None

    # W-5 tank ladder
    assert standard_tank_litres(1) == 250
    assert standard_tank_litres(251) == 500
    assert standard_tank_litres(600) == 650
    assert standard_tank_litres(10001) == 15000
    assert standard_tank_litres(100001) == 110000

    # Shophouse-like cold-water system: WM -> GT -> TP -> RT -> LAV + WC
    nodes = [
        _node("WM", 0, 0, role=NodeRole.main, component=NodeComponent.waterMeter),
        _node("GT", 50, 0, role=NodeRole.plant, component=NodeComponent.groundTank, tank_capacity_litres=6000.0),
        _node("TP", 100, 0, role=NodeRole.plant, component=NodeComponent.pump),
        _node("RT", 100, 0, floor_index=2, role=NodeRole.plant, component=NodeComponent.roofTank, tank_capacity_litres=2000.0),
        _node("FX", 200, 0, floor_index=1, role=NodeRole.fixture, fixture=PlumbingFixture.lavatory),
    ]
    edges = [
        NetEdge(id="e_wm_gt", from_id="WM", to_id="GT", service=ServiceType.coldWater),
        NetEdge(id="e_gt_tp", from_id="GT", to_id="TP", service=ServiceType.coldWater),
        NetEdge(id="e_tp_rt", from_id="TP", to_id="RT", service=ServiceType.coldWater, kind=EdgeKind.riser),
        NetEdge(id="e_rt_fx", from_id="RT", to_id="FX", service=ServiceType.coldWater),
    ]
    net = Network(nodes=nodes, edges=edges)
    sz = auto_size_network(
        net,
        SizingContext(),
        leaf_demand={ServiceType.coldWater: FlowRate(0.0002)},
        leaf_fixture_units={ServiceType.coldWater: 2.0},
        node_fixture_units={"FX": 12.5},
    )
    # WM -> GT carries GT's 6000 L / 4 h = 0.416667 L/s -> DN20
    assert sz["e_wm_gt"].flow.in_liters_per_second == pytest.approx(0.416667, abs=1e-5)
    assert sz["e_wm_gt"].diameter.in_millimeters == 20
    assert sz["e_wm_gt"].flow_from_id == "WM"
    # GT -> TP -> RT carries RT's 2000 L / 1 h = 0.555556 L/s -> DN20
    assert sz["e_gt_tp"].flow.in_liters_per_second == pytest.approx(0.555556, abs=1e-5)
    assert sz["e_tp_rt"].flow.in_liters_per_second == pytest.approx(0.555556, abs=1e-5)
    assert sz["e_tp_rt"].diameter.in_millimeters == 20

    # W-5 autoTankCapacities when tank capacities are unset
    unset_nodes = [
        _node("WM", 0, 0, role=NodeRole.main, component=NodeComponent.waterMeter),
        _node("GT", 50, 0, role=NodeRole.plant, component=NodeComponent.groundTank),
        _node("TP", 100, 0, role=NodeRole.plant, component=NodeComponent.pump),
        _node("RT", 100, 0, floor_index=2, role=NodeRole.plant, component=NodeComponent.roofTank),
        _node("FX", 200, 0, floor_index=1, role=NodeRole.fixture, fixture=PlumbingFixture.lavatory),
    ]
    unset_net = Network(nodes=unset_nodes, edges=edges)
    fu_out: dict[str, float] = {}
    sz_u = auto_size_network(
        unset_net,
        SizingContext(),
        leaf_demand={ServiceType.coldWater: FlowRate(0.0002)},
        leaf_fixture_units={ServiceType.coldWater: 2.0},
        node_fixture_units={"FX": 12.5},
        fixture_units_out=fu_out,
    )
    auto_caps = auto_tank_capacities(
        net=unset_net,
        edge_units=fu_out,
        flow_from_of=lambda eid: sz_u[eid].flow_from_id if eid in sz_u else None,
        daily_litres=600.0,
    )
    assert auto_caps["GT"].roof_target is False
    assert auto_caps["GT"].litres == 650
    assert auto_caps["RT"].roof_target is True
    assert auto_caps["RT"].litres == 250


# ── 5. Gravity Drainage, Advisory, Ejector, Storm ───────────────────────────


def test_drainage_and_storm_sizing() -> None:
    from mep_engine.sizing.drainage_sizing import (
        drain_diameter_for_dfu,
        drainage_fixture_unit,
        min_drain_mm_for_wc_count,
        partial_full_capacity_factor,
        size_for_flow,
        standard_drain_diameters_mm,
        vent_diameter_for_dfu,
    )
    from mep_engine.sizing.storm_sizing import (
        rainwater_design_flow,
        size_rainwater_downpipe,
        standard_downpipe_capacities,
    )

    assert drainage_fixture_unit(PlumbingFixture.waterClosetFlushValve) == 8
    assert drainage_fixture_unit(PlumbingFixture.lavatory) == 1
    assert drainage_fixture_unit(PlumbingFixture.hoseBibb) == 0

    assert drain_diameter_for_dfu(3, is_stack=False).in_millimeters == 40
    assert drain_diameter_for_dfu(6, is_stack=False).in_millimeters == 50
    assert drain_diameter_for_dfu(12, is_stack=False).in_millimeters == 65
    assert drain_diameter_for_dfu(20, is_stack=False).in_millimeters == 75
    assert drain_diameter_for_dfu(10, is_stack=True).in_millimeters == 50
    assert vent_diameter_for_dfu(1, served_drain_mm=75).in_millimeters == 40
    assert vent_diameter_for_dfu(84, served_drain_mm=100).in_millimeters == 75
    assert min_drain_mm_for_wc_count(2, is_stack=False) == 75
    assert min_drain_mm_for_wc_count(3, is_stack=False) == 100

    assert partial_full_capacity_factor(0.5) == pytest.approx(0.5, abs=1e-9)
    assert partial_full_capacity_factor(1.0) == pytest.approx(1.0, abs=1e-12)
    assert partial_full_capacity_factor(0.75) == pytest.approx(0.9120, abs=1e-3)
    assert partial_full_capacity_factor(0.94) == pytest.approx(1.076, abs=5e-3)
    assert list(standard_drain_diameters_mm) == [50, 75, 100, 125, 150, 200, 250, 300]

    r1 = size_for_flow(
        flow=FlowRate.liters_per_second(4.0), slope=0.01, fill_ratio=0.5, manning_n=0.010
    )
    assert r1.diameter.in_millimeters == pytest.approx(125.0)
    assert r1.full_bore_velocity.meters_per_second == pytest.approx(0.99213, abs=1e-3)
    assert r1.self_cleansing is True
    assert manning_flow_full(Diameter.mm(100), manning_n=0.010, slope=0.01).cubic_meters_per_second < 0.008

    # Storm sizing
    q_rw = rainwater_design_flow(intensity_mm_per_hr=200, roof_area_m2=100)
    assert q_rw.in_liters_per_second == pytest.approx(5.5556, abs=1e-3)
    q_half = rainwater_design_flow(
        intensity_mm_per_hr=200, roof_area_m2=100, runoff_coefficient=0.5
    )
    assert q_half.cubic_meters_per_second == pytest.approx(0.5 * q_rw.cubic_meters_per_second)
    dp = size_rainwater_downpipe(q_rw)
    assert dp.diameter.in_millimeters == 100
    assert dp.over_capacity is False
    assert dp.capacity_lps == 10.5
    assert size_rainwater_downpipe(FlowRate(0.5)).overCapacity is True
    assert len(standard_downpipe_capacities) >= 5


# ── 6. HVAC Ducts, Grilles, Room Air, Cooling Load ──────────────────────────


def test_hvac_duct_grille_room_air_and_cooling_load() -> None:
    from mep_engine.sizing.cooling_load import (
        ac_input_power_w,
        btu_per_hr_to_pk,
        cooling_load_btu_per_hr,
        estimate_cooling_load,
        ladder_pk,
        pk_to_btu_per_hr,
        select_ac,
    )
    from mep_engine.sizing.duct_sizing import (
        rectangular_equivalent_diameter,
        size_by_equal_friction,
        size_by_velocity,
        standard_duct_diameters_mm,
    )
    from mep_engine.sizing.grille_sizing import (
        GrilleApplication,
        recommended_face_velocity,
        select_standard_grille,
        size_grille,
    )
    from mep_engine.sizing.network_sizing import DuctShape, DuctSizingMethod
    from mep_engine.sizing.room_air import AirEquipmentKind, air_change_flow, size_room_air

    assert len(standard_duct_diameters_mm) == 17
    dv = size_by_velocity(airflow=FlowRate(0.5), max_velocity=Velocity(5.0))
    assert dv.diameter.in_millimeters == pytest.approx(400.0)
    assert dv.actual_velocity.meters_per_second == pytest.approx(3.979, abs=1e-2)
    assert dv.over_capacity is False

    def_res = size_by_equal_friction(airflow=FlowRate.cubic_meters_per_hour(500.0))
    assert def_res.diameter.in_millimeters == pytest.approx(250.0)
    assert def_res.friction_per_metre_pa <= 1.0
    assert rectangular_equivalent_diameter(Length(0.4), Length(0.2)).in_millimeters == pytest.approx(
        304.7, abs=0.5
    )

    assert recommended_face_velocity(GrilleApplication.bedroom).meters_per_second == pytest.approx(2.0)
    assert recommended_face_velocity(GrilleApplication.office).meters_per_second == pytest.approx(3.0)
    g = size_grille(airflow=FlowRate(0.2), max_face_velocity=Velocity(2.0))
    assert g.free_area.square_meters == pytest.approx(0.1)
    assert g.gross_face_area.square_meters == pytest.approx(0.125)
    sg = select_standard_grille(airflow=FlowRate(0.2), max_face_velocity=Velocity(2.0))
    assert sg.gross_face_area.square_meters == pytest.approx(0.135)
    assert sg.face_velocity.meters_per_second == pytest.approx(1.8519, abs=1e-3)

    # Room air (ACH -> CFM -> terminals + trunk + fan duty)
    q_ach = air_change_flow(
        floor_area=Area(50.0), ceiling_height=Length(3.0), air_changes_per_hour=6.0
    )
    assert q_ach.cubic_meters_per_second == pytest.approx(0.25)
    assert q_ach.in_cubic_feet_per_minute == pytest.approx(529.72, abs=0.02)

    ra = size_room_air(
        floor_area=Area(50.0),
        ceiling_height=Length(3.0),
        air_changes_per_hour=6.0,
        equipment_kind=AirEquipmentKind.fcu,
        grille_application=GrilleApplication.office,
    )
    assert ra.supply.count == 1
    assert ra.supply_duct_round is not None
    assert ra.supply_duct_round.diameter.in_millimeters == pytest.approx(315.0)
    assert ra.equipment.total_static_pressure.pascals > 100.0

    ra_rect = size_room_air(
        floor_area=Area(50.0),
        ceiling_height=Length(3.0),
        air_changes_per_hour=6.0,
        duct_shape=DuctShape.rectangular,
        duct_method=DuctSizingMethod.equalFriction,
    )
    assert ra_rect.supply_duct_round is None
    assert ra_rect.supply_duct_rect is not None

    # Cooling load
    assert pk_to_btu_per_hr(1.0) == pytest.approx(9000.0)
    assert btu_per_hr_to_pk(9000.0) == pytest.approx(1.0)
    assert cooling_load_btu_per_hr(
        floor_area=Area(20.0), ceiling_height=Length(3.6), density_btu_per_hr_per_m2=600.0
    ) == pytest.approx(14400.0)
    assert select_ac(12000.0).pk == 1.5
    assert select_ac(12001.0).pk == 2.0
    assert ladder_pk(13000.0) == 2.0
    assert ac_input_power_w(cooling_btu_per_hr=9000.0) == pytest.approx(879.2, abs=0.3)
    cl = estimate_cooling_load(
        floor_area=Area(20.0), ceiling_height=Length(3.0), density_btu_per_hr_per_m2=600.0
    )
    assert cl.recommended.pk == 1.5


# ── 7. Fire Protection (Sprinkler, Standpipe, Reserve, PN Classes, Zones Z-1)


def test_fire_sprinkler_reserve_and_pressure_classes() -> None:
    from mep_engine.sizing.bom import build_bom, build_component_takeoff
    from mep_engine.sizing.fire_index_friction import fire_systems
    from mep_engine.sizing.fire_pump_rating import (
        FirePressureClass,
        fire_pressure_class_for,
        fire_pump_downstream_edge_ids,
    )
    from mep_engine.sizing.fire_sprinkler import (
        FireHazardClass,
        design_sprinkler_system,
    )
    from mep_engine.sizing.fire_water_reserve import (
        FireTankVerdict,
        fire_water_reserve,
        judge_fire_tank,
    )
    from mep_engine.sizing.network_sizing import EdgeSizing
    from mep_engine.sizing.standpipe_outlet_pressure import StandpipeOutletPressure

    oh1 = design_sprinkler_system(hazard=FireHazardClass.ordinaryHazard1)
    assert oh1.design_area_value.square_meters == pytest.approx(72.0)
    assert oh1.required_flow.in_liters_per_second == pytest.approx(6.0)
    assert oh1.sprinkler_count == 6
    assert oh1.flow_per_sprinkler.in_liters_per_second == pytest.approx(1.0)

    lh = design_sprinkler_system(hazard=FireHazardClass.lightHazard)
    assert lh.required_flow.in_liters_per_second == pytest.approx(3.15)
    assert lh.sprinkler_count == 5

    eh = design_sprinkler_system(hazard=FireHazardClass.extraHazard)
    assert eh.required_flow.in_liters_per_second == pytest.approx(2600.0 / 60.0)
    assert eh.sprinkler_count == 29

    # Backlog A-2 fire water reserve
    res = fire_water_reserve(
        rated_flow=FlowRate.liters_per_second(31.5451),
        standpipe=True,
        sprinkler=True,
        hazard=FireHazardClass.lightHazard,
    )
    assert res is not None
    assert res.duration_min == 30
    assert round(res.volume_litres) == 56781
    assert judge_fire_tank(capacity_litres=None, required_litres=56781) == FireTankVerdict.unset
    assert judge_fire_tank(capacity_litres=50000, required_litres=56781) == FireTankVerdict.undersized
    assert judge_fire_tank(capacity_litres=60000, required_litres=56781) == FireTankVerdict.ok

    # Backlog A-3 pressure classes & PRV hose valves
    assert fire_pressure_class_for(1210.0) == FirePressureClass.standard
    assert fire_pressure_class_for(1210.1) == FirePressureClass.pn16
    assert fire_pressure_class_for(175.051 * 9.81) == FirePressureClass.pn25
    assert fire_pressure_class_for(1.4 * 210.681 * 9.81) == FirePressureClass.zoneRequired

    op = StandpipeOutletPressure(
        outlet_id="HB0",
        floor_index=0,
        hose_station=False,
        static_kpa=1341.5,
        residual_kpa=None,
        regulated=False,
    )
    assert op.prv_hose_valve is True

    # Downstream edges + BOM pressureClass + ComponentLine variant
    net = Network(
        nodes=[
            _node("GT", 10, 0, floor_index=0, role=NodeRole.plant, component=NodeComponent.groundTank),
            _node("FP", 20, 0, floor_index=0, role=NodeRole.plant, component=NodeComponent.pump),
            _node("J", 30, 0, floor_index=0),
            _node("J1", 30, 0, floor_index=1),
            _node("HB0", 40, 0, floor_index=0, role=NodeRole.fixture, component=NodeComponent.hydrantBox),
            _node("HB1", 40, 0, floor_index=1, role=NodeRole.fixture, component=NodeComponent.hydrantBox),
        ],
        edges=[
            NetEdge(id="s", from_id="GT", to_id="FP", service=ServiceType.fireHydrant),
            NetEdge(id="d", from_id="FP", to_id="J", service=ServiceType.fireHydrant),
            NetEdge(id="b0", from_id="J", to_id="HB0", service=ServiceType.fireHydrant),
            NetEdge(id="r", from_id="J", to_id="J1", service=ServiceType.fireHydrant, kind=EdgeKind.riser),
            NetEdge(id="b1", from_id="J1", to_id="HB1", service=ServiceType.fireHydrant),
        ],
    )
    sizing = {
        eid: EdgeSizing(
            edge_id=eid,
            service=ServiceType.fireHydrant,
            flow=FlowRate.liters_per_second(5.0),
            diameter=Diameter.mm(mm),
            velocity=Velocity(1.0),
            flow_from_id=frm,
        )
        for eid, frm, mm in (
            ("s", "GT", 150),
            ("d", "FP", 125),
            ("b0", "J", 65),
            ("r", "J", 100),
            ("b1", "J1", 65),
        )
    }
    sys_single = fire_systems(net)[0]
    assert fire_pump_downstream_edge_ids(net=net, system=sys_single, sizing=sizing) == [
        "b0",
        "b1",
        "d",
        "r",
    ]
    bldg = BuildingLevels([Floor("L1", Length(4.0)), Floor("L2", Length(4.0))])
    classed_bom = build_bom(
        net=net,
        sizing=sizing,
        calibration_by_sheet={},
        building=bldg,
        pressure_class_by_edge_id={eid: "PN16" for eid in ("b0", "b1", "d", "r")},
    )
    assert sum(l.segment_count for l in classed_bom if l.pressure_class == "PN16") == 4
    comp_lines = build_component_takeoff(
        net=net,
        sizing=sizing,
        variant_by_node_id={"HB0": "pressure-regulating, inlet 1342 kPa"},
    )
    hb_lines = [l for l in comp_lines if l.component == NodeComponent.hydrantBox]
    assert len(hb_lines) == 2


def test_fire_zones_z1_two_zone_and_order_independence() -> None:
    from mep_engine.sizing.fire_standpipe import standpipe_flow
    from mep_engine.sizing.fire_zones import (
        FireBreakTankRequirement,
        fire_fill_path_edge_ids,
        fire_relay_fill_head_m,
        fire_zoned,
        fire_zones,
        k_fire_break_tank_duration_min,
    )
    from mep_engine.sizing.network_sizing import SizingContext, auto_size_network

    q500 = 31.5451
    q750 = 47.3176
    assert standpipe_flow(1).in_liters_per_second == pytest.approx(q500, abs=1e-4)
    assert standpipe_flow(2).in_liters_per_second == pytest.approx(q750, abs=1e-4)

    building = BuildingLevels([Floor(f"L{i}", Length(4.0)) for i in range(6)])

    def fn(nid: str, x: float, y: float, floor: int = 0, c: NodeComponent | None = None) -> NetNode:
        role = (
            NodeRole.main
            if c is None
            else (
                NodeRole.fixture
                if c in (NodeComponent.hydrantBox, NodeComponent.sprinklerHead)
                else NodeRole.plant
            )
        )
        return _node(nid, x, y, sheet_id=f"s{floor}", floor_index=floor, role=role, component=c)

    def fe(eid: str, a: str, b: str, k: EdgeKind = EdgeKind.run) -> NetEdge:
        return NetEdge(id=eid, from_id=a, to_id=b, service=ServiceType.fireHydrant, kind=k)

    nodes = [
        fn("FT", 100, 300, c=NodeComponent.groundTank),
        fn("P1", 100, 250, c=NodeComponent.pump),
        *[x for f in range(3) for x in (fn(f"H{f}", 100, 200, floor=f), fn(f"BX{f}", 200, 200, floor=f, c=NodeComponent.hydrantBox))],
        fn("BT", 100, 300, floor=2, c=NodeComponent.roofTank),
        fn("P2", 100, 250, floor=2, c=NodeComponent.pump),
        fn("K2", 100, 150, floor=2),
        *[
            x
            for f in range(3, 6)
            for x in (
                fn(f"A{f}", 300, 150, floor=f),
                fn(f"AX{f}", 400, 150, floor=f, c=NodeComponent.hydrantBox),
                fn(f"C{f}", 0, 150, floor=f),
                fn(f"CX{f}", 0, 50, floor=f, c=NodeComponent.hydrantBox),
            )
        ],
        fn("A2", 300, 150, floor=2),
        fn("C2", 0, 150, floor=2),
    ]
    edges = [
        fe("s1", "FT", "P1"),
        fe("d1", "P1", "H0"),
        fe("r1", "H0", "H1", EdgeKind.riser),
        fe("r2", "H1", "H2", EdgeKind.riser),
        *[fe(f"b{f}", f"H{f}", f"BX{f}") for f in range(3)],
        fe("f", "H2", "BT"),
        fe("s2", "BT", "P2"),
        fe("d2", "P2", "K2"),
        fe("ka", "K2", "A2"),
        fe("kc", "K2", "C2"),
        *[
            e
            for f in range(3, 6)
            for e in (
                fe(f"ra{f}", f"A{f - 1}", f"A{f}", EdgeKind.riser),
                fe(f"rc{f}", f"C{f - 1}", f"C{f}", EdgeKind.riser),
                fe(f"ba{f}", f"A{f}", f"AX{f}"),
                fe(f"bc{f}", f"C{f}", f"CX{f}"),
            )
        ],
    ]
    net = Network(nodes=nodes, edges=edges)
    z_fn = lambda n: node_elevation(n, building).meters
    zones = fire_zones(net, elevation_of=z_fn)
    assert len(zones) == 2
    assert fire_zoned(zones) is True
    assert zones[0].number == 1 and zones[0].fill_tank_id == "BT"
    assert zones[1].number == 2 and zones[1].suction_tank_id == "BT" and zones[1].upstream == 0
    assert fire_fill_path_edge_ids(net, zones[0].system, "BT") == {"r1", "r2", "f"}

    cal = {f"s{f}": ScaleCalibration(0.02) for f in range(6)}
    sized = auto_size_network(
        net,
        SizingContext(),
        leaf_demand={
            ServiceType.fireHydrant: FlowRate(0.005),
            ServiceType.fireSprinkler: FlowRate(0.001),
        },
        hydrant_design_flow=standpipe_flow(2),
        building=building,
        calibration_by_sheet=cal,
    )
    for eid in ("r1", "r2", "f"):
        assert sized[eid].flow.in_liters_per_second == pytest.approx(q750, abs=1e-4)

    # Renamed + reversed order-independence
    rev_net = Network(
        nodes=[
            _node(
                f"z_{n.id}",
                n.x,
                n.y,
                sheet_id=n.sheet_id,
                floor_index=n.floor_index,
                role=n.role,
                component=n.component,
            )
            for n in reversed(net.nodes)
        ],
        edges=[
            NetEdge(
                id=f"z_{e.id}",
                from_id=f"z_{e.from_id}",
                to_id=f"z_{e.to_id}",
                service=e.service,
                kind=e.kind,
            )
            for e in reversed(net.edges)
        ],
    )
    sized_rev = auto_size_network(
        rev_net,
        SizingContext(),
        leaf_demand={
            ServiceType.fireHydrant: FlowRate(0.005),
            ServiceType.fireSprinkler: FlowRate(0.001),
        },
        hydrant_design_flow=standpipe_flow(2),
        building=building,
        calibration_by_sheet=cal,
    )
    for e in net.edges:
        assert sized_rev[f"z_{e.id}"].diameter.in_millimeters == sized[e.id].diameter.in_millimeters
        assert sized_rev[f"z_{e.id}"].flow.cubic_meters_per_second == pytest.approx(
            sized[e.id].flow.cubic_meters_per_second, abs=1e-12
        )

    assert fire_relay_fill_head_m(lift_m=8.0, friction_m=1.25) == pytest.approx(14.25)
    req = FireBreakTankRequirement(rated_flow=FlowRate(q750 / 1000.0))
    assert k_fire_break_tank_duration_min == 30
    assert req.volume_litres == pytest.approx(85171.68, abs=0.05)


# ── 8. Network Sizing (G-1 per-pipe curve, N17, loops, check valves) ────────


def test_network_sizing_regimes_g1_n17_and_loops() -> None:
    from mep_engine.sizing.network_sizing import (
        SizingContext,
        accumulate_flows,
        auto_size_network,
        autoSizeNetwork,
        size_edge,
    )

    ctx = SizingContext()
    assert size_edge(
        NetEdge(id="e", from_id="a", to_id="b", service=ServiceType.coldWater),
        FlowRate(0.005),
        ctx,
    ).diameter.in_millimeters == 65
    assert size_edge(
        NetEdge(id="e", from_id="a", to_id="b", service=ServiceType.duct),
        FlowRate(0.5),
        ctx,
    ).diameter.in_millimeters == 400
    assert size_edge(
        NetEdge(id="e", from_id="a", to_id="b", service=ServiceType.drainage),
        FlowRate(0.004),
        ctx,
    ).diameter.in_millimeters == 125

    # Branching accumulation
    tee = Network(
        nodes=[_node("root", 0, 0), _node("a", 100, 0), _node("b", 200, -50), _node("c", 200, 50)],
        edges=[
            NetEdge(id="e1", from_id="root", to_id="a", service=ServiceType.duct),
            NetEdge(id="e2", from_id="a", to_id="b", service=ServiceType.duct),
            NetEdge(id="e3", from_id="a", to_id="c", service=ServiceType.duct),
        ],
    )
    flows = accumulate_flows(
        net=tee,
        service=ServiceType.duct,
        root_id="root",
        terminal_demand={"b": FlowRate(0.10), "c": FlowRate(0.20)},
    )
    assert flows["e1"].cubic_meters_per_second == pytest.approx(0.30)

    # Backlog G-1: per-pipe flush-valve vs flush-tank Hunter curve + order-independence
    def build_g1(p: str = "") -> Network:
        return Network(
            nodes=[
                _node(f"{p}P", 0, 0, role=NodeRole.plant),
                _node(f"{p}J", 100, 0),
                _node(f"{p}WC", 200, 0, role=NodeRole.fixture, fixture=PlumbingFixture.waterClosetFlushValve),
                _node(f"{p}K", 100, 100),
                _node(f"{p}L1", 200, 100, role=NodeRole.fixture, fixture=PlumbingFixture.lavatory),
                _node(f"{p}L2", 200, 200, role=NodeRole.fixture, fixture=PlumbingFixture.lavatory),
            ],
            edges=[
                NetEdge(id=f"{p}pj", from_id=f"{p}P", to_id=f"{p}J", service=ServiceType.coldWater),
                NetEdge(id=f"{p}jw", from_id=f"{p}J", to_id=f"{p}WC", service=ServiceType.coldWater),
                NetEdge(id=f"{p}jk", from_id=f"{p}J", to_id=f"{p}K", service=ServiceType.coldWater),
                NetEdge(id=f"{p}k1", from_id=f"{p}K", to_id=f"{p}L1", service=ServiceType.coldWater),
                NetEdge(id=f"{p}k2", from_id=f"{p}K", to_id=f"{p}L2", service=ServiceType.coldWater),
            ],
        )

    s_g1 = auto_size_network(
        build_g1(),
        ctx,
        leaf_demand={ServiceType.coldWater: FlowRate(0.0)},
        leaf_fixture_units={ServiceType.coldWater: 1.0},
        node_fixture_units={"WC": 10.0, "L1": 1.0, "L2": 1.0},
        flush_system=FlushSystem.flushValve,
        flush_valve_node_ids={"WC"},
    )
    assert s_g1["pj"].flow.in_liters_per_second == pytest.approx(0.96778, abs=5e-5)
    assert s_g1["jw"].flow.in_liters_per_second == pytest.approx(0.88333, abs=5e-5)
    assert s_g1["jk"].flow.in_liters_per_second == pytest.approx(0.10, abs=1e-9)
    assert s_g1["k1"].flow.in_liters_per_second == pytest.approx(0.05, abs=1e-9)

    rng = random.Random(7)
    for t in range(8):
        p = f"x{t}-"
        g_net = build_g1(p)
        n_shuf = list(g_net.nodes)
        e_shuf = list(g_net.edges)
        rng.shuffle(n_shuf)
        rng.shuffle(e_shuf)
        st = autoSizeNetwork(
            Network(nodes=n_shuf, edges=e_shuf),
            ctx,
            leafDemand={ServiceType.coldWater: FlowRate(0.0)},
            leafFixtureUnits={ServiceType.coldWater: 1.0},
            nodeFixtureUnits={f"{p}WC": 10.0, f"{p}L1": 1.0, f"{p}L2": 1.0},
            flushSystem=FlushSystem.flushValve,
            flushValveNodeIds={f"{p}WC"},
        )
        for k in s_g1:
            assert st[f"{p}{k}"].flow.in_liters_per_second == pytest.approx(
                s_g1[k].flow.in_liters_per_second, abs=1e-12
            )

    # N17: drainage stack raised to match larger branch (20 DFU -> DN75 branch vs DN65 stack)
    n17_net = Network(
        nodes=[
            _node("root", 0, 0, floor_index=0, role=NodeRole.plant),
            _node("j", 0, 0, floor_index=1),
            _node("fx", 100, 0, floor_index=1),
        ],
        edges=[
            NetEdge(id="R1", from_id="root", to_id="j", service=ServiceType.drainage, kind=EdgeKind.riser),
            NetEdge(id="B", from_id="j", to_id="fx", service=ServiceType.drainage),
        ],
    )
    s_n17 = auto_size_network(
        n17_net, ctx, leaf_demand={}, node_drainage_units={"fx": 20.0}
    )
    assert s_n17["B"].diameter.in_millimeters == 75
    assert s_n17["R1"].diameter.in_millimeters == 75
    assert s_n17["R1"].stack_raised_for_branch is True

    # Round 79: symmetric ring main balances middle/far pipe to 0 flow -> still floored at flowing bore!
    ring_net = Network(
        nodes=[
            _node("P", 0, 0, role=NodeRole.plant, component=NodeComponent.groundTank),
            _node("A", 100, -100),
            _node("B", 100, 100),
            _node("FA", 200, -100, role=NodeRole.fixture),
            _node("FB", 200, 100, role=NodeRole.fixture),
        ],
        edges=[
            NetEdge(id="pa", from_id="P", to_id="A", service=ServiceType.coldWater),
            NetEdge(id="pb", from_id="P", to_id="B", service=ServiceType.coldWater),
            NetEdge(id="ab", from_id="A", to_id="B", service=ServiceType.coldWater),
            NetEdge(id="afa", from_id="A", to_id="FA", service=ServiceType.coldWater),
            NetEdge(id="bfb", from_id="B", to_id="FB", service=ServiceType.coldWater),
        ],
    )
    s_ring = auto_size_network(
        ring_net,
        ctx,
        leaf_demand={ServiceType.coldWater: FlowRate(0.002)},
    )
    assert "ab" in s_ring
    assert s_ring["ab"].flow.cubic_meters_per_second == pytest.approx(0.0)
    assert s_ring["ab"].diameter.in_millimeters >= s_ring["afa"].diameter.in_millimeters


# ── 9. Pipe Optimizer, BOM, and Consumables ─────────────────────────────────


def test_pipe_optimizer_bom_and_consumables() -> None:
    from mep_engine.sizing.bom import (
        FittingType,
        build_bom,
        computeBom,
        compute_bom,
    )
    from mep_engine.sizing.consumables import (
        PipeJoinMethod,
        estimate_consumables,
        fitting_sockets,
        join_method_for_service,
    )
    from mep_engine.sizing.network_sizing import EdgeSizing
    from mep_engine.sizing.pipe_optimizer import (
        build_pipe_chains,
        plan_stock_cuts,
        stock_length_m_for_service,
    )

    assert stock_length_m_for_service(ServiceType.fireSprinkler) == 6.0
    assert stock_length_m_for_service(ServiceType.coldWater) == 4.0

    p1 = plan_stock_cuts([9.0], 4.0)
    assert p1.full_bars == 2
    assert p1.total_bars == 3
    assert p1.waste_m == pytest.approx(3.0)

    p2 = plan_stock_cuts([1.5, 1.5], 4.0)
    assert p2.total_bars == 1
    assert p2.waste_m == pytest.approx(1.0)

    # Collinear pipe chain merge
    c_nodes = [_node(f"n{i}", i * 100.0, 0.0) for i in range(4)]
    c_edges = [
        NetEdge(id=f"e{i}", from_id=f"n{i}", to_id=f"n{i + 1}", service=ServiceType.coldWater)
        for i in range(3)
    ]
    c_net = Network(nodes=c_nodes, edges=c_edges)
    c_sizing = {
        e.id: EdgeSizing(
            edge_id=e.id,
            service=ServiceType.coldWater,
            flow=FlowRate(0.001),
            diameter=Diameter.mm(25.0),
            velocity=Velocity(1.0),
        )
        for e in c_edges
    }
    chains = build_pipe_chains(
        net=c_net,
        sizing=c_sizing,
        calibration_by_sheet={"s1": ScaleCalibration(0.05)},
        building=BuildingLevels([Floor("G", Length(3.0))]),
    )
    assert len(chains) == 1
    assert chains[0].length_m == pytest.approx(15.0, abs=1e-6)

    # BOM (2 runs + 1 riser)
    bldg = BuildingLevels([Floor("Ground", Length(4.0)), Floor("Level 1", Length(3.5))])
    b_net = Network(
        nodes=[
            _node("n0", 0, 0, floor_index=0),
            _node("n1", 100, 0, floor_index=0),
            _node("n2", 100, 75, floor_index=0),
            _node("n3", 0, 0, floor_index=1),
        ],
        edges=[
            NetEdge(id="e1", from_id="n0", to_id="n1", service=ServiceType.coldWater, kind=EdgeKind.run),
            NetEdge(id="e2", from_id="n1", to_id="n2", service=ServiceType.coldWater, kind=EdgeKind.run),
            NetEdge(id="e3", from_id="n3", to_id="n0", service=ServiceType.coldWater, kind=EdgeKind.riser),
        ],
    )
    b_sizing = {
        "e1": EdgeSizing("e1", ServiceType.coldWater, FlowRate(0.001), Diameter(0.025), Velocity(1.0)),
        "e2": EdgeSizing("e2", ServiceType.coldWater, FlowRate(0.001), Diameter(0.025), Velocity(1.0)),
        "e3": EdgeSizing("e3", ServiceType.coldWater, FlowRate(0.001), Diameter(0.050), Velocity(0.5)),
    }
    bom_lines = build_bom(
        net=b_net,
        sizing=b_sizing,
        calibration_by_sheet={"s1": ScaleCalibration(0.05)},
        building=bldg,
    )
    assert bom_lines == compute_bom(
        net=b_net,
        sizing=b_sizing,
        calibration_by_sheet={"s1": ScaleCalibration(0.05)},
        building=bldg,
    )
    assert bom_lines == computeBom(
        net=b_net,
        sizing=b_sizing,
        calibrationBySheet={"s1": ScaleCalibration(0.05)},
        building=bldg,
    )
    assert len(bom_lines) == 2
    run_line = next(l for l in bom_lines if l.kind == EdgeKind.run)
    riser_line = next(l for l in bom_lines if l.kind == EdgeKind.riser)
    assert run_line.diameter_mm == 25 and run_line.segment_count == 2
    assert run_line.total_length.meters == pytest.approx(8.750, abs=1e-9)
    assert riser_line.diameter_mm == 50 and riser_line.segment_count == 1
    assert riser_line.total_length.meters == pytest.approx(3.500, abs=1e-9)

    # Consumables
    assert join_method_for_service(ServiceType.drainage) == PipeJoinMethod.solventWeld
    assert join_method_for_service(ServiceType.coldWater) == PipeJoinMethod.heatFusion
    assert join_method_for_service(ServiceType.fireSprinkler) == PipeJoinMethod.threaded
    assert fitting_sockets(FittingType.elbow) == 2
    assert fitting_sockets(FittingType.tee) == 3
    assert fitting_sockets(FittingType.cross) == 4
    cons = estimate_consumables(
        solvent_joints_by_dn={100: 200}, duct_seal_metres=25.0, threaded_joints=65
    )
    assert cons.pvc_cement_ml == pytest.approx(1200.0)
    assert cons.pvc_cement_cans == 2
    assert cons.duct_sealant_cartridges == 3
    assert cons.thread_tape_rolls == 3
