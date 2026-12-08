"""Declarative trade support; a name never grants permission or automation."""
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class SuiteDefinition:
    id: str
    version: str
    trades: tuple[str, ...]
    measurements: tuple[str, ...]
    condition_forms: tuple[str, ...]
    extraction_adapter: str | None
    tools: tuple[str, ...]
    verifiers: tuple[str, ...]
    outputs: tuple[str, ...]
    available: bool
    support_level: str
    automation_status: str
    workflows: tuple[str, ...] = ()


DEFINITIONS = {
    "flooring": SuiteDefinition("flooring", "1", ("flooring",),
        ("area", "linear", "count", "surface"), ("finish", "base", "transition", "tile", "roll"),
        "flooring.legacy.v1", ("derive_base", "derive_transitions", "set_roll_setup", "set_estimating_rule"),
        ("quantity_arithmetic",), ("condition_report", "roll_plan", "tile_layout"),
        True, "assisted_trade_workflow", "experimental",
        ("page_suggestions", "flooring_extraction", "substrate_risk", "compliance_review", "finish_cross_reference", "site_walk", "final_review", "manual_conditions", "tile_layout", "roll_goods", "membranes", "base", "transitions", "stairs", "prep", "attic_stock", "source_derivation")),
    # Plumbing (2026-10-18): the fixture schedule gives the marks, trade_takeoff counts every tag on the trade's plan sheets
    # server-side (no model call). Counting is automatic; pricing the fixtures and rough-in is not.
    "plumbing": SuiteDefinition("plumbing", "1", ("plumbing",),
        ("count",), ("fixture_count",), None, ("trade_takeoff",),
        ("schedule_qty_check",), ("condition_report", "fixture_counts", "mep_hydraulics", "riser_schematic", "mep_bom"),
        True, "automatic_fixture_counts", "experimental",
        ("fixture_schedule", "tag_counts", "schedule_qty_check", "mep_water_sizing", "mep_drainage_storm", "mep_bom_bridge", "needs_you")),
    # Electrical: devices by the symbol sweep seeded on the indexed legend (as every trade), tagged light fixtures by
    # trade_takeoff, drawn conduit and wire by the systems tools; panels from the indexed schedules (2026-10-29: the
    # one-call electrical_takeoff and its own legend reader are gone).
    "electrical": SuiteDefinition("electrical", "1", ("electrical", "lighting"),
        ("count", "linear"), ("device_count", "light_fixture", "branch_wire", "conduit"), None,
        ("symbol_sweep", "trade_takeoff"), ("schedule_qty_check", "circuit_coverage"),
        ("condition_report", "device_counts", "wire_conduit_lf", "panel_schedule", "sld_schematic", "mep_bom"),
        True, "automatic_device_counts_estimated_wire", "experimental",
        ("legend_devices", "panel_schedules", "circuits", "branch_wire", "conduit", "light_fixtures", "puil_electrical_solve", "mep_duty_sync", "mep_bom_bridge", "needs_you")),
    # Doors & Windows (2026-10-18): doors_windows_takeoff reads the door and window schedules and the tags on the plans.
    # Counts are automatic; hardware pricing, glazing specs and installation labor are not.
    "doors_windows": SuiteDefinition("doors_windows", "1", ("doors_windows", "doors", "windows"),
        ("count",), ("door_type", "window_type"), None, ("doors_windows_takeoff",),
        ("schedule_tag_match",), ("condition_report", "door_counts", "window_counts"),
        True, "automatic_schedule_counts", "experimental",
        ("door_schedule", "window_schedule", "tag_match", "frames", "hardware_sets", "needs_you")),
    "drywall": SuiteDefinition("drywall", "1", ("drywall",),
        ("linear", "surface", "area"), ("wall", "wall_openings", "board_purchase"), None, (), ("quantity_arithmetic",), ("condition_report", "wall_measurements"),
        True, "assisted_authored_walls", "unsupported", ("authored_wall_area", "board_purchase", "reviewed_run_proposals")),
    # Exterior and specialty trades (2026-11-20, ported from the open-source app's trade suites, suites/trade_math.py): each
    # turns quantities already taken off (roof planes and typed edges, elevation faces and openings, frame openings, ACT
    # areas) into the trade's accessory quantities, proposed as pending build-up rows. The documents supply every pitch,
    # depth, module and spacing; allowances are named as allowances.
    "roofing": SuiteDefinition("roofing", "1", ("roofing",),
        ("area", "linear", "count"), ("roof_field", "roof_edge", "roof_penetration"), None,
        ("roof_takeoff", "roof_accessories", "soffit_fascia_takeoff"), ("quantity_arithmetic",),
        ("condition_report", "roof_accessories"),
        True, "assisted_trade_workflow", "experimental",
        ("roof_plan_read", "slope_factor", "squares", "drip_edge", "starter", "ridge_cap", "ice_water", "needs_you")),
    "siding": SuiteDefinition("siding", "1", ("siding",),
        ("area", "linear"), ("wall_face", "opening", "corner"), None,
        ("siding_takeoff", "soffit_fascia_takeoff"), ("quantity_arithmetic",), ("condition_report", "siding_quantities"),
        True, "assisted_trade_workflow", "experimental",
        ("net_wall_area", "opening_trim", "starter", "corners", "lap_pieces")),
    "soffit_fascia": SuiteDefinition("soffit_fascia", "1", ("siding", "roofing"),
        ("linear",), ("soffit", "fascia"), None,
        ("soffit_fascia_takeoff",), ("quantity_arithmetic",), ("condition_report", "soffit_quantities"),
        True, "assisted_trade_workflow", "experimental",
        ("soffit_area", "fascia", "wall_receiver", "intake_vent")),
    # Insulation (2026-11-21, Pass 2): quantities from conditions already measured (suites/insulation, math in
    # suites/trade_math.insulation_quantities). No tool, no extraction: the estimator names R-value, thickness, height.
    "insulation": SuiteDefinition("insulation", "1", ("insulation",),
        ("area", "linear"), ("wall_batt", "roof_board", "spray_foam"), None, (), ("quantity_arithmetic",),
        ("condition_report", "insulation_quantities"),
        True, "assisted_authored_quantities", "unsupported", ("wall_batts", "roof_board", "spray_foam", "r_value", "waste")),
    "glazing": SuiteDefinition("glazing", "1", ("glazing",),
        ("area", "count", "linear"), ("frame_opening",), None,
        ("glazing_takeoff",), ("quantity_arithmetic",), ("condition_report", "glazing_quantities"),
        True, "assisted_trade_workflow", "experimental",
        ("frame_grid", "lites", "glass_area", "mullions", "sealant")),
    "acoustical_ceilings": SuiteDefinition("acoustical_ceilings", "1", ("acoustical ceiling", "ceiling"),
        ("area", "linear", "count"), ("act_area",), None,
        ("ceiling_takeoff", "ceiling_grid"), ("quantity_arithmetic",), ("condition_report", "ceiling_grid"),
        True, "assisted_trade_workflow", "experimental",
        ("ceiling_types", "tiles", "main_runners", "cross_tees", "hangers", "wall_angle")),
}

# iSystem MEP Engineering Suites (CSI Divisions 21, 22, 23, 26): kept in MEP_DEFINITIONS so company switchable
# DEFINITIONS / catalog() retain their exact 11-suite contract while MEP endpoints, estimating bridges and guidance
# inspect full specialty definitions.
MEP_DEFINITIONS = {
    "hvac": SuiteDefinition(
        "hvac", "1", ("mechanical", "hvac"),
        ("area", "linear", "count"), ("duct_run", "air_terminal", "hvac_equipment", "room_load"),
        "isystem.mep.v1", ("mep_seed_from_takeoff", "mep_solve", "mep_push_estimate"),
        ("sni_ventilation_check", "terminal_face_velocity", "duct_static_fan_duty"),
        ("condition_report", "duct_sizing", "cooling_loads", "riser_schematic", "calc_report", "mep_bom"),
        True, "engineered_mep_workflow", "experimental",
        ("room_ventilation", "cooling_load", "duct_sizing", "duct_static", "fan_duty", "mep_bom_bridge", "verify_review"),
    ),
    "fire_protection": SuiteDefinition(
        "fire_protection", "1", ("fire sprinkler", "fire protection"),
        ("linear", "count"), ("sprinkler_pipe", "standpipe_hydrant", "fire_head_valve", "fire_pump_tank"),
        "isystem.mep.v1", ("mep_seed_from_takeoff", "mep_solve", "mep_push_estimate"),
        ("sni_sprinkler_hydraulics", "standpipe_residual_pressure", "fire_water_reserve", "fire_pressure_class"),
        ("condition_report", "fire_hydraulics", "fire_zones", "riser_schematic", "calc_report", "mep_bom"),
        True, "engineered_mep_workflow", "experimental",
        ("hazard_classification", "sprinkler_sizing", "standpipe_hydraulics", "fire_zones", "fire_pump_rating", "fire_reserve", "mep_bom_bridge", "verify_review"),
    ),
    "plumbing_engineering": SuiteDefinition(
        "plumbing_engineering", "1", ("plumbing",),
        ("linear", "count"), ("water_pipe", "drainage_vent_pipe", "storm_pipe", "plumbing_fixture_equipment"),
        "isystem.mep.v1", ("mep_seed_from_takeoff", "mep_solve", "mep_push_estimate"),
        ("sni_hunter_ubap", "residual_pressure_solve", "manning_drainage_slope", "water_reserve"),
        ("condition_report", "water_hydraulics", "pressure_heatmap", "riser_schematic", "calc_report", "mep_bom"),
        True, "engineered_mep_workflow", "experimental",
        ("water_supply_sizing", "pressure_solve", "prv_zoning", "tank_fill_reserve", "drainage_vent_sizing", "storm_sizing", "hot_water_recirc", "mep_bom_bridge", "verify_review"),
    ),
    "electrical_engineering": SuiteDefinition(
        "electrical_engineering", "1", ("electrical", "lighting"),
        ("linear", "count"), ("panelboard", "feeder_cable", "branch_circuit", "protective_device"),
        "isystem.mep.v1", ("mep_seed_from_takeoff", "mep_solve", "mep_push_estimate"),
        ("puil_cable_ampacity", "voltage_drop_cumulative", "fault_ads_selectivity", "genset_step_load"),
        ("condition_report", "panel_schedule", "sld_schematic", "calc_report", "mep_bom"),
        True, "engineered_mep_workflow", "experimental",
        ("mep_duty_sync", "puil_cable_breaker_sizing", "fault_study", "selectivity_check", "genset_mv_study", "mep_bom_bridge", "verify_review"),
    ),
}

ALL_DEFINITIONS = {**DEFINITIONS, **MEP_DEFINITIONS}


def catalog():
    return [asdict(definition) for definition in DEFINITIONS.values()]


def mep_catalog():
    return [asdict(definition) for definition in MEP_DEFINITIONS.values()]


def get_definition(suite_id: str) -> SuiteDefinition | None:
    return ALL_DEFINITIONS.get(suite_id)

