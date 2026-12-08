"""Interactive Mechanical Riser Schematic JSON Layout Builder.

Produces lightweight, deterministic JSON models for OpenTakeoff's React SVG Riser
Schematic view (replacing iSystem's 44k-LOC A3 PDF/DXF CAD plotters while preserving
riser_tags, floor bands, lane offsets, coincident spreading, and RiserSystem filtering).
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..document.schema import ProjectDocument
from ..geometry.building import BuildingLevels, Floor, MountingHeights
from ..network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    displayed_node_elevation,
    edge_length,
)
from ..sizing._types import dual_kwargs, export_camel_aliases
from ..units import FlowRate, Head, Length, Power
from .number_format import format_pump_head, format_tank_capacity, k_auto_mark
from .riser_tags import (
    RiserSystem,
    cleanout_at_stack_base_ids,
    coincident_spread_dx,
    drainage_stack_bases_lacking_cleanout,
    drawn_water_feed_equipment,
    element_tags,
    equipment_detail,
    equipment_node_tags,
    ffl_label,
    floor_fan_outs,
    floor_locator_token,
    k_riser_lane_band_fraction,
    k_riser_self_contained_ac_lane,
    k_riser_system_ac_lane,
    riser_edge_lane_offsets,
    riser_end_node_ids,
    riser_feed_note,
    riser_function_for,
    riser_layout_positions,
    riser_run_neighbours,
    riser_service_code,
    riser_service_lane,
    riser_service_lanes,
    riser_system_lane,
    riser_system_network,
    riser_systems_present,
    riser_tags,
    vent_soil_tee_node_ids,
    vent_top_terminal_ids,
)

_SYSTEM_ALIASES: dict[str, str] = {
    "all": "all",
    "*": "all",
    "combined": "all",
    "overview": "all",
    "cleanwater": RiserSystem.cleanWater.value,
    "clean_water": RiserSystem.cleanWater.value,
    "cw": RiserSystem.cleanWater.value,
    "wastevent": RiserSystem.wasteVent.value,
    "waste_vent": RiserSystem.wasteVent.value,
    "dwv": RiserSystem.wasteVent.value,
    "rainwater": RiserSystem.rainwater.value,
    "rw": RiserSystem.rainwater.value,
    "storm": RiserSystem.rainwater.value,
    "fire": RiserSystem.fire.value,
    "fp": RiserSystem.fire.value,
    "fireprotection": RiserSystem.fire.value,
    "fire_protection": RiserSystem.fire.value,
    "hvac": RiserSystem.hvac.value,
    "air": RiserSystem.hvac.value,
}

_SERVICE_META: dict[ServiceType, tuple[str, str, str]] = {
    ServiceType.coldWater: ("Cold water", "Air bersih", "#2563eb"),
    ServiceType.hotWater: ("Hot water", "Air panas", "#ea580c"),
    ServiceType.drainage: ("Drainage", "Air kotor & bekas", "#92400e"),
    ServiceType.vent: ("Vent", "Ven", "#16a34a"),
    ServiceType.rainwater: ("Rainwater", "Air hujan", "#0891b2"),
    ServiceType.duct: ("Supply air", "Udara pasok", "#0d9488"),
    ServiceType.returnAir: ("Return air", "Udara balik", "#7c3aed"),
    ServiceType.exhaust: ("Exhaust air", "Udara buang", "#64748b"),
    ServiceType.fireSprinkler: ("Fire sprinkler", "Sprinkler", "#dc2626"),
    ServiceType.fireHydrant: ("Fire hydrant", "Hidran", "#991b1b"),
}

_MATERIAL_CODES: dict[str, str] = {
    "pvc": "PVC",
    "pvcAw": "PVC-AW",
    "pvcD": "PVC-D",
    "ppr": "PPR",
    "hdpe": "HDPE",
    "galvanizedIron": "GI",
    "blackSteel": "BS",
    "blackSteelSch40": "BS",
    "blackSteelSch80": "BS-80",
    "castIron": "CI",
    "copper": "CU",
    "bjls": "BJLS",
}

_FIXTURE_LABELS: dict[str, str] = {
    "waterClosetFlushTank": "WC",
    "waterClosetFlushValve": "WC (FV)",
    "urinalFlushValve": "Urinal",
    "urinal": "Urinal",
    "lavatory": "Lavatory",
    "shower": "Shower",
    "bathtub": "Bathtub",
    "kitchenSink": "Sink",
    "sink": "Sink",
    "serviceSink": "Service sink",
    "washingMachine": "Washer",
    "hoseBibb": "Hose bibb",
    "bidet": "Bidet",
    "floorDrain": "FD",
}


def normalize_riser_system(system: str | RiserSystem | None) -> str:
    """Normalize a system selector to 'all' or a canonical RiserSystem value."""
    if system is None:
        return "all"
    if isinstance(system, RiserSystem):
        return system.value
    key = str(system).strip()
    if not key:
        return "all"
    for r in RiserSystem:
        if key == r.value:
            return r.value
    mapped = _SYSTEM_ALIASES.get(key.lower())
    if mapped is not None:
        return mapped
    raise ValueError(
        f"Unsupported riser system {system!r}; expected one of "
        f"['all', 'cleanWater', 'wasteVent', 'rainwater', 'fire', 'hvac']"
    )


def _extract_doc_parts(
    doc: Any,
) -> tuple[Network, BuildingLevels, MountingHeights, dict[str, Any], bool, str]:
    if isinstance(doc, Mapping):
        doc = ProjectDocument.from_json(doc)
    if isinstance(doc, Network):
        max_fl = max((n.floor_index for n in doc.nodes), default=0)
        floors = [Floor(name=f"Level {i + 1}", height=Length(3.5)) for i in range(max_fl + 1)]
        return (
            doc,
            BuildingLevels(floors=floors, ground_index=0),
            MountingHeights(),
            {},
            True,
            "bilingual",
        )
    net: Network = doc.network
    building: BuildingLevels = doc.building
    mounting: MountingHeights = doc.mounting
    calibrations: dict[str, Any] = dict(getattr(doc, "calibrations", {}) or {})
    settings = getattr(doc, "settings", None)
    upfeed = bool(getattr(settings, "upfeed", False)) if settings is not None else False
    doc_ctrl = getattr(settings, "document_control", None) if settings is not None else None
    lang_obj = getattr(doc_ctrl, "drawing_language", "bilingual") if doc_ctrl is not None else "bilingual"
    lang_str = str(getattr(lang_obj, "value", lang_obj))
    return net, building, mounting, calibrations, not upfeed, lang_str


def _solve_as_dict(doc: Any, solve_result: Any) -> tuple[dict[str, Any], Network | None]:
    """Extract a normalized oracle-shaped dict and optional solved sizing_network."""
    if solve_result is None:
        try:
            from ..orchestrator.solver import solve_project  # type: ignore[import-not-found]
            if not isinstance(doc, Network):
                doc_obj = ProjectDocument.from_json(doc) if isinstance(doc, Mapping) else doc
                solve_result = solve_project(doc_obj)
        except Exception:
            return {}, None

    if solve_result is None:
        return {}, None

    sizing_net: Network | None = getattr(solve_result, "sizing_network", None)
    if isinstance(solve_result, Mapping):
        return dict(solve_result), sizing_net

    to_dict_fn = getattr(solve_result, "to_dict", None) or getattr(solve_result, "toJson", None)
    if callable(to_dict_fn):
        raw = to_dict_fn()
        if isinstance(raw, Mapping):
            return dict(raw), sizing_net

    # Fallback attribute extraction if a lightweight custom object was passed
    out: dict[str, Any] = {}
    for k in (
        "edge_lengths_m",
        "edge_fixture_units",
        "edge_sizing",
        "node_elevations_m",
        "water_solve",
        "tanks_and_reserve",
        "fire",
        "hvac_and_hw",
        "bom",
    ):
        val = getattr(solve_result, k, None)
        if val is not None:
            out[k] = val
    return out, sizing_net


def _material_abbrev(edge: NetEdge, service: ServiceType) -> str:
    if service.is_air:
        dp = getattr(edge, "duct_product", None)
        if dp is not None:
            s = str(getattr(dp, "value", dp))
            return _MATERIAL_CODES.get(s, s.upper())
        return "BJLS"
    pp = getattr(edge, "pipe_product", None)
    if pp is not None:
        s = str(getattr(pp, "value", pp))
        return _MATERIAL_CODES.get(s, s.upper())
    mat = getattr(edge, "material", None)
    if mat is not None:
        s = str(getattr(mat, "value", mat))
        return _MATERIAL_CODES.get(s, s.upper())
    if service in (ServiceType.fireSprinkler, ServiceType.fireHydrant):
        return "BS"
    if service in (ServiceType.coldWater, ServiceType.hotWater):
        return "PPR"
    return "PVC"


def _node_display_label(
    node: NetNode,
    equip_tags: Mapping[str, str],
    cleanout_ids: set[str],
    vtr_ids: set[str],
) -> str:
    explicit_lbl = getattr(node, "label", None)
    if explicit_lbl:
        return str(explicit_lbl)
    etag = equip_tags.get(node.id)
    if etag:
        return etag
    if node.id in cleanout_ids:
        return "CO"
    if node.id in vtr_ids:
        return "VTR"
    if node.fixture is not None:
        fx = str(getattr(node.fixture, "value", node.fixture))
        return _FIXTURE_LABELS.get(fx, fx)
    if node.component is not None:
        comp_lbl = getattr(node.component, "label", None)
        if comp_lbl:
            return str(comp_lbl)
        return str(getattr(node.component, "value", node.component))
    return node.id


def _resolve_node_detail(
    node: NetNode,
    solve_dict: Mapping[str, Any],
) -> str | None:
    c = node.component
    if c is None:
        return None

    # Tank capacity (explicit or auto-sized)
    if c in (
        NodeComponent.roofTank,
        NodeComponent.groundTank,
        NodeComponent.expansionTank,
    ):
        auto_map = (
            solve_dict.get("tanks_and_reserve", {}).get("auto_tank_capacities_l", {})
            if isinstance(solve_dict.get("tanks_and_reserve"), Mapping)
            else {}
        )
        auto_entry = auto_map.get(node.id) if isinstance(auto_map, Mapping) else None
        if isinstance(auto_entry, Mapping) and auto_entry.get("litres"):
            return f"{format_tank_capacity(float(auto_entry['litres']))} {k_auto_mark}"
        return equipment_detail(node)

    # Supply / transfer pumps & fire pumps
    if c in (NodeComponent.pump, NodeComponent.boosterSet):
        ws = solve_dict.get("water_solve", {})
        if isinstance(ws, Mapping):
            movers = ws.get("supply_mover_duties", {})
            if isinstance(movers, Mapping) and isinstance(movers.get(node.id), Mapping):
                d = movers[node.id]
                return equipment_detail(
                    node,
                    motor=Power.kilo_watts(float(d.get("motor_kw", 0.0))),
                    flow=FlowRate.liters_per_second(float(d.get("flow_lps", 0.0))),
                    head=Head(float(d.get("head_m", 0.0))),
                )
            if ws.get("primary_supply_pump_node_id") == node.id and isinstance(
                ws.get("pump_duty"), Mapping
            ):
                d = ws["pump_duty"]
                return equipment_detail(
                    node,
                    motor=Power.kilo_watts(float(d.get("motor_kw", 0.0))),
                    flow=FlowRate.liters_per_second(float(d.get("flow_lps", 0.0))),
                    head=Head(float(d.get("head_m", 0.0))),
                )
        fire = solve_dict.get("fire", {})
        if isinstance(fire, Mapping):
            bases = (
                fire.get("standpipe", {}).get("system_bases", [])
                if isinstance(fire.get("standpipe"), Mapping)
                else []
            )
            for b in bases:
                if not isinstance(b, Mapping):
                    continue
                if b.get("duty_pump_id") == node.id or node.id in (b.get("pump_ids") or ()):
                    rat = b.get("rating")
                    if isinstance(rat, Mapping):
                        return (
                            f"Q {float(rat.get('rated_flow_lps', 0.0)):.1f} L/s \u00b7 "
                            f"H {format_pump_head(float(rat.get('rated_head_m', 0.0)))} m \u00b7 "
                            f"{float(rat.get('selected_motor_kw', 0.0)):.1f} kW"
                        )

    # HVAC fans / AHUs / FCUs
    if c in (
        NodeComponent.ahu,
        NodeComponent.fcu,
        NodeComponent.supplyFan,
        NodeComponent.exhaustFan,
    ):
        hvac = solve_dict.get("hvac_and_hw", {})
        if isinstance(hvac, Mapping):
            fd = hvac.get("fan_duty", {})
            if isinstance(fd, Mapping):
                for key in ("supply_by_root", "exhaust_by_root"):
                    by_root = fd.get(key, {})
                    if isinstance(by_root, Mapping) and isinstance(by_root.get(node.id), Mapping):
                        d = by_root[node.id]
                        kw = float(d.get("motor_kw", 0.0))
                        lps = float(d.get("airflow_lps", 0.0))
                        pa = float(d.get("total_static_pa", 0.0))
                        if kw > 0:
                            return f"{lps:.0f} L/s \u00b7 {pa:.0f} Pa \u00b7 {Power.kilo_watts(kw).in_kilo_watts:.2f} kW"

    return equipment_detail(node)


def _edge_sizing_info(
    edge: NetEdge,
    edge_sizing_map: Mapping[str, Any],
    edge_lengths_map: Mapping[str, Any],
    edge_fu_map: Mapping[str, Any],
    net: Network,
    calibrations: Mapping[str, Any],
    building: BuildingLevels,
    mounting: MountingHeights,
) -> dict[str, Any]:
    raw_s = edge_sizing_map.get(edge.id)
    diameter_mm: int | None = None
    width_mm: int | None = None
    height_mm: int | None = None
    flow_lps: float = 0.0
    velocity_mps: float = 0.0
    flow_from_id: str | None = None

    if isinstance(raw_s, Mapping):
        d_val = raw_s.get("diameter_mm")
        if d_val is not None:
            diameter_mm = round(float(d_val))
        w_val = raw_s.get("width_mm")
        h_val = raw_s.get("height_mm")
        if w_val is not None and h_val is not None:
            width_mm = round(float(w_val))
            height_mm = round(float(h_val))
        flow_lps = float(raw_s.get("flow_lps") or 0.0)
        velocity_mps = float(raw_s.get("velocity_mps") or 0.0)
        flow_from_id = raw_s.get("flow_from_id")
    elif raw_s is not None:
        diameter_mm = round(raw_s.diameter.in_millimeters)
        if getattr(raw_s, "is_rectangular", False):
            width_mm = round(raw_s.width.in_millimeters)
            height_mm = round(raw_s.height.in_millimeters)
        flow_lps = float(raw_s.flow.in_liters_per_second)
        velocity_mps = float(raw_s.velocity.meters_per_second)
        flow_from_id = getattr(raw_s, "flow_from_id", None)

    if width_mm is not None and height_mm is not None:
        size_label = f"{width_mm}x{height_mm}"
        size_code = size_label
    elif diameter_mm is not None and diameter_mm > 0:
        size_label = f"\u00d8{diameter_mm}" if edge.service.is_air else f"DN{diameter_mm}"
        size_code = f"\u00d8{diameter_mm}" if edge.service.is_air else str(diameter_mm)
    else:
        size_label = ""
        size_code = ""

    raw_len = edge_lengths_map.get(edge.id)
    if isinstance(raw_len, (int, float)):
        length_m = float(raw_len)
    elif hasattr(raw_len, "meters"):
        length_m = float(raw_len.meters)
    else:
        length_m = edge_length(
            edge,
            net,
            calibration_by_sheet=calibrations,
            building=building,
            mounting=mounting,
        ).meters

    fu_raw = edge_fu_map.get(edge.id)
    fu_val = round(float(fu_raw), 2) if isinstance(fu_raw, (int, float)) else None

    return {
        "diameter_mm": diameter_mm,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "size_label": size_label,
        "size_code": size_code,
        "flow_lps": round(flow_lps, 3),
        "velocity_mps": round(velocity_mps, 3),
        "length_m": round(length_m, 2),
        "fixture_units": fu_val,
        "flow_from_id": flow_from_id,
    }


@dual_kwargs
def build_riser_layout(
    doc: Any,
    solve_result: Any = None,
    system: str | RiserSystem = "all",
) -> dict[str, Any]:
    """Build interactive Mechanical Riser Schematic layout JSON for React SVG rendering."""
    active_system = normalize_riser_system(system)
    raw_net, building, mounting, calibrations, downfeed, lang_str = _extract_doc_parts(doc)
    solve_dict, solved_net = _solve_as_dict(doc, solve_result)
    full_net = solved_net if solved_net is not None else raw_net

    available_enums = riser_systems_present(full_net)
    systems_available = [r.value for r in available_enums]

    if active_system == "all":
        sub_net = full_net
        lane_fn = riser_service_lane
        ac_lane = k_riser_self_contained_ac_lane
    else:
        rs_enum = RiserSystem(active_system)
        sub_net = riser_system_network(full_net, rs_enum.services)
        lane_fn = lambda s, _rs=rs_enum: riser_system_lane(_rs, s)  # noqa: E731
        ac_lane = k_riser_system_ac_lane

    # Determine floor count (at least 1 or max node floor + 1)
    max_node_floor = max((n.floor_index for n in full_net.nodes), default=-1)
    level_count = max(building.level_count, max_node_floor + 1, 1)
    band_h_norm = 1.0 / level_count

    # Fan-out summary per floor on the filtered sub-network
    equip_tags = equipment_node_tags(full_net)
    top_floor_idx = level_count - 1
    cleanout_ids = cleanout_at_stack_base_ids(full_net)
    lacking_cleanout_ids = drainage_stack_bases_lacking_cleanout(full_net)
    vent_tee_ids = vent_soil_tee_node_ids(full_net)
    vtr_ids = vent_top_terminal_ids(full_net, top_floor=top_floor_idx)

    fan_outs_list = floor_fan_outs(
        sub_net,
        label_of=lambda n: _node_display_label(n, equip_tags, cleanout_ids, vtr_ids),
    )
    fan_out_by_floor = {
        fo.floor_index: {
            "labels": list(fo.labels),
            "overflow": fo.overflow,
            "groups": [{"label": g.label, "count": g.count} for g in fo.groups],
            "group_overflow": fo.group_overflow,
        }
        for fo in fan_outs_list
    }

    floors_json: list[dict[str, Any]] = []
    floor_center_y: dict[int, float] = {}
    for idx in range(level_count):
        if idx < building.level_count:
            fl_name = building.floors[idx].name
            fl_height = building.floors[idx].height.meters
            elev_m = building.elevation_of(idx).meters
        else:
            fl_name = f"Level {idx + 1}"
            fl_height = 3.5
            base_elev = (
                building.elevation_of(building.level_count - 1).meters + building.floors[-1].height.meters
                if building.level_count > 0
                else 0.0
            )
            elev_m = base_elev + (idx - building.level_count) * 3.5

        band_top = (level_count - 1 - idx) * band_h_norm
        band_bottom = (level_count - idx) * band_h_norm
        y_center = (band_top + band_bottom) / 2.0
        floor_center_y[idx] = y_center
        floors_json.append(
            {
                "index": idx,
                "name": fl_name,
                "level_code": floor_locator_token(idx, building),
                "height_m": round(fl_height, 3),
                "elevation_m": round(elev_m, 3),
                "ffl_label": ffl_label(elev_m),
                "y_norm": round(y_center, 4),
                "band_top_norm": round(band_top, 4),
                "band_bottom_norm": round(band_bottom, 4),
                "fan_out": fan_out_by_floor.get(
                    idx,
                    {"labels": [], "overflow": 0, "groups": [], "group_overflow": 0},
                ),
            }
        )

    # Horizontal positions + coincident spread on virtual 1000-unit canvas
    base_x_map = riser_layout_positions(sub_net)
    virtual_w = 1000.0
    pad_norm = 0.08
    span_norm = 1.0 - 2.0 * pad_norm
    virtual_x = {
        nid: (pad_norm + t * span_norm) * virtual_w
        for nid, t in base_x_map.items()
    }
    floor_of = {n.id: n.floor_index for n in sub_net.nodes}
    spread_dx = coincident_spread_dx(
        x=virtual_x,
        floor_of=floor_of,
        step=28.0,
        run_neighbours=riser_run_neighbours(sub_net),
        riser_end_ids=riser_end_node_ids(sub_net),
    )
    node_x_norm: dict[str, float] = {}
    for nid, vx in virtual_x.items():
        shifted = (vx + spread_dx.get(nid, 0.0)) / virtual_w
        node_x_norm[nid] = min(0.96, max(0.04, shifted))

    node_lanes = riser_service_lanes(sub_net, lane_of=lane_fn, ac_lane=ac_lane)
    edge_lane_deltas = riser_edge_lane_offsets(sub_net, lane_of=lane_fn, ac_lane=ac_lane)

    def clamp_in_band(fl_idx: int, y_val: float) -> float:
        top = (level_count - 1 - fl_idx) * band_h_norm + 0.12 * band_h_norm
        bot = (level_count - fl_idx) * band_h_norm - 0.12 * band_h_norm
        return min(bot, max(top, y_val))

    node_y_norm: dict[str, float] = {}
    for n in sub_net.nodes:
        fl_idx = min(max(n.floor_index, 0), level_count - 1)
        cy = floor_center_y[fl_idx]
        lane_val = node_lanes.get(n.id, 0.0)
        y_raw = cy + lane_val * k_riser_lane_band_fraction * band_h_norm
        node_y_norm[n.id] = clamp_in_band(fl_idx, y_raw)

    # Solved pressures & node elevations
    node_elev_map = (
        solve_dict.get("node_elevations_m", {})
        if isinstance(solve_dict.get("node_elevations_m"), Mapping)
        else {}
    )
    ws_dict = (
        solve_dict.get("water_solve", {})
        if isinstance(solve_dict.get("water_solve"), Mapping)
        else {}
    )
    delivered_kpa = ws_dict.get("delivered_kpa", {}) if isinstance(ws_dict.get("delivered_kpa"), Mapping) else {}
    static_kpa = ws_dict.get("static_kpa", {}) if isinstance(ws_dict.get("static_kpa"), Mapping) else {}

    nodes_json: list[dict[str, Any]] = []
    for n in sub_net.nodes:
        ne_entry = node_elev_map.get(n.id)
        if isinstance(ne_entry, Mapping) and ne_entry.get("displayed_m") is not None:
            elev_m = float(ne_entry["displayed_m"])
        elif building.level_count > 0:
            elev_m = displayed_node_elevation(full_net, n, building, mounting).meters
        else:
            elev_m = 0.0

        etag = equip_tags.get(n.id)
        if etag is None and n.id in cleanout_ids:
            etag = "CO"
        elif etag is None and n.id in vtr_ids:
            etag = "VTR"

        comp_str = str(getattr(n.component, "value", n.component)) if n.component is not None else None
        fix_str = str(getattr(n.fixture, "value", n.fixture)) if n.fixture is not None else None
        role_str = str(getattr(n.role, "value", n.role))
        deliv = delivered_kpa.get(n.id)
        stat = static_kpa.get(n.id)

        nodes_json.append(
            {
                "id": n.id,
                "label": _node_display_label(n, equip_tags, cleanout_ids, vtr_ids),
                "role": role_str,
                "component": comp_str,
                "fixture": fix_str,
                "floor_index": n.floor_index,
                "sheet_id": n.sheet_id,
                "elevation_m": round(elev_m, 3),
                "x_norm": round(node_x_norm.get(n.id, 0.5), 4),
                "y_norm": round(node_y_norm.get(n.id, 0.5), 4),
                "tag": etag or "",
                "detail": _resolve_node_detail(n, solve_dict),
                "delivered_kpa": round(float(deliv), 2) if isinstance(deliv, (int, float)) else None,
                "static_kpa": round(float(stat), 2) if isinstance(stat, (int, float)) else None,
                "vent_soil_tee": n.id in vent_tee_ids,
                "lacks_cleanout": n.id in lacking_cleanout_ids,
            }
        )

    # Edge tags, functions, sizing
    full_riser_tags = riser_tags(full_net, None)
    full_elem_tags = element_tags(full_net, building=building)
    edge_sizing_map = (
        solve_dict.get("edge_sizing", {})
        if isinstance(solve_dict.get("edge_sizing"), Mapping)
        else {}
    )
    edge_lengths_map = (
        solve_dict.get("edge_lengths_m", {})
        if isinstance(solve_dict.get("edge_lengths_m"), Mapping)
        else {}
    )
    edge_fu_map = (
        solve_dict.get("edge_fixture_units", {})
        if isinstance(solve_dict.get("edge_fixture_units"), Mapping)
        else {}
    )
    flow_from_map: dict[str, str] = {}
    for eid, s_val in edge_sizing_map.items():
        ff = s_val.get("flow_from_id") if isinstance(s_val, Mapping) else getattr(s_val, "flow_from_id", None)
        if isinstance(ff, str) and ff:
            flow_from_map[eid] = ff

    def build_pipe_tag(edge: NetEdge, sz: Mapping[str, Any]) -> tuple[str, str | None]:
        fn = riser_function_for(full_net, edge, downfeed=downfeed, flow_from=flow_from_map)
        fn_code = fn.code if fn is not None else None
        svc_code = riser_service_code(edge.service)
        mat_code = _material_abbrev(edge, edge.service)
        parts = [
            p
            for p in (sz["size_code"], svc_code, mat_code, fn_code)
            if p
        ]
        return "-".join(parts), fn_code

    # Group vertical riser edges into columns by riser_id
    columns_by_id: dict[str, dict[str, Any]] = {}
    branches_json: list[dict[str, Any]] = []

    for e in sub_net.edges:
        a = sub_net.node_by_id(e.from_id)
        b = sub_net.node_by_id(e.to_id)
        if a is None or b is None:
            continue
        sz = _edge_sizing_info(
            e,
            edge_sizing_map,
            edge_lengths_map,
            edge_fu_map,
            full_net,
            calibrations,
            building,
            mounting,
        )
        pipe_tag, fn_code = build_pipe_tag(e, sz)
        elem_tag = full_elem_tags.get(e.id, riser_service_code(e.service))
        svc_str = e.service.value
        mat_code = _material_abbrev(e, e.service)

        if e.kind == EdgeKind.riser:
            r_id = full_riser_tags.get(e.id, elem_tag)
            lower_n = a if a.floor_index <= b.floor_index else b
            upper_n = b if lower_n is a else a
            col_x = round(node_x_norm.get(lower_n.id, 0.5), 4)
            col = columns_by_id.get(r_id)
            if col is None:
                col = {
                    "riser_id": r_id,
                    "service": svc_str,
                    "service_code": riser_service_code(e.service),
                    "x_norm": col_x,
                    "bottom_floor_index": lower_n.floor_index,
                    "top_floor_index": upper_n.floor_index,
                    "edges": [],
                }
                columns_by_id[r_id] = col
            else:
                col["bottom_floor_index"] = min(col["bottom_floor_index"], lower_n.floor_index)
                col["top_floor_index"] = max(col["top_floor_index"], upper_n.floor_index)

            col["edges"].append(
                {
                    "id": e.id,
                    "from_id": e.from_id,
                    "to_id": e.to_id,
                    "from_floor": a.floor_index,
                    "to_floor": b.floor_index,
                    "service": svc_str,
                    "kind": e.kind.value,
                    "x_norm": col["x_norm"],
                    "y1_norm": round(node_y_norm.get(e.from_id, 0.5), 4),
                    "y2_norm": round(node_y_norm.get(e.to_id, 0.5), 4),
                    "tag": r_id,
                    "pipe_tag": pipe_tag,
                    "function": fn_code,
                    "material": mat_code,
                    **sz,
                }
            )
        else:
            fl_idx = min(max(a.floor_index, 0), level_count - 1)
            y1 = node_y_norm.get(e.from_id, 0.5)
            y2 = node_y_norm.get(e.to_id, 0.5)
            delta = edge_lane_deltas.get(e.id, 0.0)
            lane_y = clamp_in_band(
                fl_idx,
                y1 + delta * k_riser_lane_band_fraction * band_h_norm,
            )
            branches_json.append(
                {
                    "id": e.id,
                    "from_id": e.from_id,
                    "to_id": e.to_id,
                    "floor_index": a.floor_index,
                    "service": svc_str,
                    "kind": e.kind.value,
                    "x1_norm": round(node_x_norm.get(e.from_id, 0.5), 4),
                    "y1_norm": round(y1, 4),
                    "x2_norm": round(node_x_norm.get(e.to_id, 0.5), 4),
                    "y2_norm": round(y2, 4),
                    "lane_y_norm": round(lane_y, 4),
                    "tag": elem_tag,
                    "pipe_tag": pipe_tag,
                    "function": fn_code,
                    "material": mat_code,
                    **sz,
                }
            )

    # Sort columns left-to-right by x_norm then riser_id
    columns_json = sorted(
        columns_by_id.values(),
        key=lambda c: (c["x_norm"], c["riser_id"]),
    )

    # Build legend for active services, functions, and feed note
    present_services = sorted(
        {e.service for e in sub_net.edges},
        key=lambda s: s.index,
    )
    legend_json: list[dict[str, Any]] = []
    for svc in present_services:
        en_lbl, id_lbl, color = _SERVICE_META[svc]
        legend_json.append(
            {
                "code": riser_service_code(svc),
                "service": svc.value,
                "category": "service",
                "label_en": en_lbl,
                "label_id": id_lbl,
                "color": color,
            }
        )

    present_functions = sorted(
        {
            e_item["function"]
            for col in columns_json
            for e_item in col["edges"]
            if e_item.get("function")
        }
        | {b_item["function"] for b_item in branches_json if b_item.get("function")}
    )
    _FN_LABELS: dict[str, tuple[str, str]] = {
        "GRAVITASI": ("Gravity feed from roof tank", "Suplai gravitasi dari tangki atap"),
        "BOOSTER": ("Booster-pumped supply", "Suplai pompa booster"),
        "TRANSFER": ("Transfer pumping, ground to roof tank", "Pompa transfer, tangki bawah ke atap"),
    }
    for fn_code in present_functions:
        en_lbl, id_lbl = _FN_LABELS.get(fn_code, (fn_code, fn_code))
        legend_json.append(
            {
                "code": fn_code,
                "service": None,
                "category": "function",
                "label_en": en_lbl,
                "label_id": id_lbl,
                "color": "#475569",
            }
        )

    water_equip = drawn_water_feed_equipment(full_net)
    feed_note_text = (
        riser_feed_note(
            downfeed=downfeed,
            has_roof_tank=water_equip.has_roof_tank,
            has_pump=water_equip.has_pump,
            has_water_meter=water_equip.has_water_meter,
            detailed=True,
            language=lang_str,
        )
        if water_equip.any_water_node
        else None
    )

    return {
        "systems_available": systems_available,
        "active_system": active_system,
        "feed_note": feed_note_text,
        "floors": floors_json,
        "columns": columns_json,
        "nodes": nodes_json,
        "branches": branches_json,
        "legend": legend_json,
        "stack_advisories": {
            "cleanout_ids": sorted(cleanout_ids),
            "lacking_cleanout_ids": lacking_cleanout_ids,
            "vent_soil_tee_ids": sorted(vent_tee_ids),
            "vtr_ids": sorted(vtr_ids),
        },
    }


export_camel_aliases(globals())
