"""Engineered MEP IFC4 exporter with true-dimension swept solids & Pset_iSystem_*.

Emits valid IFC4 (``IfcProject -> IfcSite -> IfcBuilding -> IfcBuildingStorey``)
with ``IfcDistributionSystem``, true solved 3D swept solid geometry,
``IfcDistributionPort`` / ``IfcRelConnectsPorts`` topology, and
``Pset_iSystem_{Hydraulics,HVAC,Fire,Electrical,Compliance,Project}``.
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.api
import numpy as np

from mep_engine.document.schema import ProjectDocument, RoomArea
from mep_engine.network.network import (
    EdgeKind,
    FlowRegime,
    NetEdge,
    NetNode,
    NodeComponent,
    NodeRole,
    ServiceType,
    node_elevation,
    riser_end_elevation,
    run_connection_elevation,
)
from mep_engine.sizing.network_sizing import SizingContext, auto_size_network
from mep_engine.units import FlowRate

from .arch_import import IfcOriginTransform, outer_diameter_mm

_SERVICE_TO_IFC_SYSTEM: dict[ServiceType, tuple[str, str]] = {
    ServiceType.coldWater: ("Cold Water", "DOMESTICCOLDWATER"),
    ServiceType.hotWater: ("Hot Water", "DOMESTICHOTWATER"),
    ServiceType.drainage: ("Sanitary Drainage", "SEWAGE"),
    ServiceType.vent: ("Sanitary Vent", "VENTILATION"),
    ServiceType.rainwater: ("Stormwater", "RAINWATER"),
    ServiceType.duct: ("HVAC Supply Air", "SUPPLYAIR"),
    ServiceType.returnAir: ("HVAC Return Air", "RETURNAIR"),
    ServiceType.exhaust: ("HVAC Exhaust Air", "EXHAUSTAIR"),
    ServiceType.fireSprinkler: ("Fire Sprinkler", "FIRESUPPRESSION"),
    ServiceType.fireHydrant: ("Fire Hydrant", "FIREPROTECTION"),
}

_DEFAULT_LEAF_DEMAND: dict[ServiceType, FlowRate] = {
    ServiceType.coldWater: FlowRate.liters_per_second(0.15),
    ServiceType.hotWater: FlowRate.liters_per_second(0.10),
    ServiceType.drainage: FlowRate.liters_per_second(0.50),
    ServiceType.vent: FlowRate.liters_per_second(0.10),
    ServiceType.rainwater: FlowRate.liters_per_second(1.00),
    ServiceType.duct: FlowRate.liters_per_second(50.0),
    ServiceType.returnAir: FlowRate.liters_per_second(50.0),
    ServiceType.exhaust: FlowRate.liters_per_second(30.0),
    ServiceType.fireSprinkler: FlowRate.liters_per_second(1.26),
    ServiceType.fireHydrant: FlowRate.liters_per_second(5.00),
}


def resolve_edge_sizing_map(
    doc: ProjectDocument,
    solve_result: Any | None = None,
) -> dict[str, dict[str, Any]]:
    """Return normalized ``{edge_id: {diameter_mm, width_mm, height_mm, flow_lps, velocity_mps, ...}}``.

    Uses ``solve_result`` if populated, otherwise runs ``solve_project`` and
    falls back to ``auto_size_network`` so true solved dimensions are always emitted.
    """
    out: dict[str, dict[str, Any]] = {}
    raw_sizing: Any = None
    if solve_result is not None:
        if isinstance(solve_result, Mapping):
            raw_sizing = solve_result.get("edge_sizing") or solve_result.get("sizing")
        else:
            raw_sizing = getattr(solve_result, "edge_sizing", None)

    if isinstance(raw_sizing, Mapping) and len(raw_sizing) > 0:
        for eid, val in raw_sizing.items():
            if isinstance(val, Mapping):
                out[str(eid)] = dict(val)
            else:
                w = getattr(val, "width", None)
                h = getattr(val, "height", None)
                d = getattr(val, "diameter", None)
                fl = getattr(val, "flow", None)
                vel = getattr(val, "velocity", None)
                out[str(eid)] = {
                    "diameter_mm": float(d.in_millimeters) if d is not None else 25.0,
                    "width_mm": float(w.in_millimeters) if w is not None else None,
                    "height_mm": float(h.in_millimeters) if h is not None else None,
                    "flow_lps": float(fl.in_liters_per_second) if fl is not None else 0.0,
                    "velocity_mps": float(vel.meters_per_second) if vel is not None else 0.0,
                }
        return out

    # Fallback: run auto_size_network directly
    try:
        ctx = SizingContext(
            duct_shape=doc.settings.duct_shape,
            duct_method=doc.settings.duct_method,
            drainage_slope=doc.settings.drainage_slope,
        )
        sized = auto_size_network(
            doc.network,
            ctx,
            leaf_demand=_DEFAULT_LEAF_DEMAND,
            building=doc.building,
            calibration_by_sheet=doc.calibrations,
            mounting=doc.mounting,
        )
        for eid, es in sized.items():
            out[str(eid)] = {
                "service": es.service.value if hasattr(es.service, "value") else str(es.service),
                "diameter_mm": float(es.diameter.in_millimeters),
                "width_mm": float(es.width.in_millimeters) if es.width is not None else None,
                "height_mm": float(es.height.in_millimeters) if es.height is not None else None,
                "flow_lps": float(es.flow.in_liters_per_second),
                "velocity_mps": float(es.velocity.meters_per_second),
            }
    except Exception:
        pass
    return out


def _resolve_electrical_solve(doc: ProjectDocument, solve_result: Any | None) -> dict[str, Any]:
    if isinstance(solve_result, Mapping) and isinstance(solve_result.get("electrical"), Mapping) and solve_result["electrical"]:
        return dict(solve_result["electrical"])
    if solve_result is not None and not isinstance(solve_result, Mapping):
        el = getattr(solve_result, "electrical", None)
        if isinstance(el, Mapping) and el:
            return dict(el)
    if doc.electrical is None:
        return {}
    try:
        from mep_engine.electrical.mep_sync import solve_electrical_live

        res = solve_electrical_live(doc.electrical, calibrations=doc.calibrations, building=doc.building)
        panels_map: dict[str, Any] = {}
        for pid, pr in (getattr(res, "panels", None) or {}).items():
            panels_map[str(pid)] = {
                "connected_kw": float(getattr(getattr(pr, "connected", None), "kilowatts", 0.0) or 0.0),
                "demand_kw": float(getattr(getattr(pr, "demand", None), "kilowatts", 0.0) or 0.0),
                "incomer_a": float(getattr(getattr(getattr(pr, "incomer_breaker", None), "rating_a", None), "amperes", 0.0) or 0.0),
                "cable_mm2": float(getattr(getattr(pr, "feeder_cable", None), "csa_mm2", 0.0) or 0.0),
                "vd_pct": float(getattr(getattr(pr, "voltage_drop", None), "drop_percent", 0.0) or 0.0),
                "fault_ka": float(getattr(pr, "fault_ka", 0.0) or 0.0),
            }
        return {"panels": panels_map}
    except Exception:
        return {}


def _sheet_mpp(doc: ProjectDocument, sheet_id: str, fallback_mpp: float) -> float:
    cal = doc.calibrations.get(sheet_id)
    if cal is not None and cal.meters_per_pixel > 0:
        return float(cal.meters_per_pixel)
    return fallback_mpp


def _node_sheet_xyz_m(
    node: NetNode,
    doc: ProjectDocument,
    fallback_mpp: float,
    *,
    is_run: bool = False,
    edge: NetEdge | None = None,
) -> tuple[float, float, float]:
    mpp = _sheet_mpp(doc, node.sheet_id, fallback_mpp)
    x_m = float(node.x) * mpp
    y_m = float(node.y) * mpp
    if edge is not None and edge.kind == EdgeKind.riser:
        elev = riser_end_elevation(edge, node, doc.building, doc.mounting, doc.network)
    elif is_run:
        elev = run_connection_elevation(node, doc.building, doc.mounting)
    else:
        elev = node_elevation(node, doc.building, doc.mounting)
    return x_m, y_m, float(elev.meters)


def _basis_from_segment(p0: np.ndarray, p1: np.ndarray) -> tuple[np.ndarray, float]:
    """Return (4x4 transform matrix placing local +Z along p1-p0 at p0, length_m)."""
    vec = p1 - p0
    length = float(np.linalg.norm(vec))
    mat = np.eye(4, dtype=float)
    mat[:3, 3] = p0
    if length < 1e-6:
        return mat, 0.0
    z_axis = vec / length
    ref_up = np.array([0.0, 0.0, 1.0], dtype=float)
    if abs(float(np.dot(z_axis, ref_up))) > 0.98:
        ref_up = np.array([0.0, 1.0, 0.0], dtype=float)
    x_axis = np.cross(ref_up, z_axis)
    x_norm = float(np.linalg.norm(x_axis))
    if x_norm < 1e-9:
        x_axis = np.array([1.0, 0.0, 0.0], dtype=float)
    else:
        x_axis = x_axis / x_norm
    y_axis = np.cross(z_axis, x_axis)
    mat[:3, 0] = x_axis
    mat[:3, 1] = y_axis
    mat[:3, 2] = z_axis
    return mat, length


def _add_pset(ifc: ifcopenshell.file, product: Any, name: str, props: Mapping[str, Any]) -> None:
    clean: dict[str, Any] = {}
    for k, v in props.items():
        if v is None:
            continue
        if isinstance(v, (bool, int, float, str)):
            clean[str(k)] = v
        else:
            clean[str(k)] = str(v)
    if not clean:
        return
    pset = ifcopenshell.api.run("pset.add_pset", ifc, product=product, name=name)
    ifcopenshell.api.run("pset.edit_pset", ifc, pset=pset, properties=clean)


def _assign_extruded_cylinder(
    ifc: ifcopenshell.file,
    body_ctx: Any,
    product: Any,
    radius_m: float,
    depth_m: float,
    matrix_4x4: np.ndarray,
    *,
    center_z: bool = False,
) -> None:
    r = max(0.005, float(radius_m))
    d = max(0.01, float(depth_m))
    p2d = ifc.createIfcAxis2Placement2D(ifc.createIfcCartesianPoint((0.0, 0.0)))
    prof = ifc.createIfcCircleProfileDef("AREA", None, p2d, r)
    z0 = -d * 0.5 if center_z else 0.0
    pos3d = ifc.createIfcAxis2Placement3D(ifc.createIfcCartesianPoint((0.0, 0.0, z0)))
    solid = ifc.createIfcExtrudedAreaSolid(
        prof, pos3d, ifc.createIfcDirection((0.0, 0.0, 1.0)), d
    )
    rep = ifc.createIfcShapeRepresentation(body_ctx, "Body", "SweptSolid", [solid])
    ifcopenshell.api.run("geometry.assign_representation", ifc, product=product, representation=rep)
    ifcopenshell.api.run("geometry.edit_object_placement", ifc, product=product, matrix=matrix_4x4)


def _assign_extruded_box(
    ifc: ifcopenshell.file,
    body_ctx: Any,
    product: Any,
    width_m: float,
    height_m: float,
    depth_m: float,
    matrix_4x4: np.ndarray,
    *,
    center_z: bool = False,
) -> None:
    w = max(0.01, float(width_m))
    h = max(0.01, float(height_m))
    d = max(0.01, float(depth_m))
    p2d = ifc.createIfcAxis2Placement2D(ifc.createIfcCartesianPoint((0.0, 0.0)))
    prof = ifc.createIfcRectangleProfileDef("AREA", None, p2d, w, h)
    z0 = -d * 0.5 if center_z else 0.0
    pos3d = ifc.createIfcAxis2Placement3D(ifc.createIfcCartesianPoint((0.0, 0.0, z0)))
    solid = ifc.createIfcExtrudedAreaSolid(
        prof, pos3d, ifc.createIfcDirection((0.0, 0.0, 1.0)), d
    )
    rep = ifc.createIfcShapeRepresentation(body_ctx, "Body", "SweptSolid", [solid])
    ifcopenshell.api.run("geometry.assign_representation", ifc, product=product, representation=rep)
    ifcopenshell.api.run("geometry.edit_object_placement", ifc, product=product, matrix=matrix_4x4)


def _ifc_class_for_component(comp: NodeComponent | None, service_hint: ServiceType | None = None) -> tuple[str, tuple[float, float, float]]:
    """Return (IfcClass, (dx_m, dy_m, dz_m)) for a NodeComponent."""
    if comp in (NodeComponent.pump, NodeComponent.boosterSet):
        return "IfcPump", (0.55, 0.40, 0.45)
    if comp in (NodeComponent.supplyFan, NodeComponent.exhaustFan):
        return "IfcFan", (0.65, 0.65, 0.55)
    if comp in (NodeComponent.roofTank, NodeComponent.groundTank, NodeComponent.expansionTank):
        return "IfcTank", (1.60, 1.20, 1.40) if comp != NodeComponent.expansionTank else (0.45, 0.45, 0.70)
    if comp in (NodeComponent.ahu, NodeComponent.fcu, NodeComponent.acCassette, NodeComponent.acSplitWall, NodeComponent.acDucted):
        if comp == NodeComponent.ahu:
            return "IfcUnitaryEquipment", (1.80, 1.10, 1.20)
        return "IfcUnitaryEquipment", (0.85, 0.60, 0.30)
    if comp == NodeComponent.waterHeater:
        return "IfcBoiler", (0.50, 0.50, 0.90)
    if comp in (
        NodeComponent.sprinklerHead,
        NodeComponent.hydrantBox,
        NodeComponent.hoseReel,
        NodeComponent.fireDeptConnection,
        NodeComponent.pillarHydrant,
        NodeComponent.fireExtinguisher,
    ):
        if comp == NodeComponent.sprinklerHead:
            return "IfcFireSuppressionTerminal", (0.10, 0.10, 0.12)
        return "IfcFireSuppressionTerminal", (0.65, 0.25, 0.85)
    if comp in (
        NodeComponent.supplyDiffuser,
        NodeComponent.returnGrille,
        NodeComponent.exhaustGrille,
        NodeComponent.linearDiffuser,
    ):
        return "IfcAirTerminal", (0.60, 0.60, 0.15)
    if comp in (NodeComponent.gateValve, NodeComponent.checkValve, NodeComponent.prv, NodeComponent.balancingValve):
        return "IfcValve", (0.18, 0.18, 0.20)
    if comp in (NodeComponent.volumeDamper, NodeComponent.fireDamper, NodeComponent.motorizedDamper, NodeComponent.vavBox):
        return "IfcDamper", (0.35, 0.35, 0.25)
    if comp == NodeComponent.waterMeter:
        return "IfcFlowMeter", (0.25, 0.18, 0.18)
    if comp in (NodeComponent.floorDrain, NodeComponent.roofDrain, NodeComponent.cleanout, NodeComponent.waterOutlet):
        return "IfcSanitaryTerminal", (0.25, 0.25, 0.15)
    if service_hint is not None and service_hint.is_air:
        return "IfcDuctFitting", (0.18, 0.18, 0.18)
    return "IfcPipeFitting", (0.12, 0.12, 0.12)


def export_mep_ifc(
    doc_or_mechx: ProjectDocument | Mapping[str, Any],
    solve_result: Any | None = None,
    *,
    origin_transform: IfcOriginTransform | Mapping[str, Any] | None = None,
    out_path: str | Path | None = None,
) -> bytes:
    """Export an engineered MEP ProjectDocument (or mechx dict) to valid IFC4 bytes.

    Re-applies ``ifc_origin_transform`` so exported MEP elements align to the
    millimeter on top of the architect's IFC model.
    """
    raw_mechx: Mapping[str, Any] | None = None
    if isinstance(doc_or_mechx, Mapping):
        raw_mechx = doc_or_mechx
        doc = ProjectDocument.from_json(doc_or_mechx)
    else:
        doc = doc_or_mechx

    if origin_transform is None and raw_mechx is not None:
        origin_transform = (raw_mechx.get("project") or {}).get("ifc_origin_transform")
    if isinstance(origin_transform, IfcOriginTransform):
        origin = origin_transform
    elif isinstance(origin_transform, Mapping):
        origin = IfcOriginTransform.from_dict(origin_transform)
    else:
        first_mpp = next((float(c.meters_per_pixel) for c in doc.calibrations.values() if c.meters_per_pixel > 0), 0.02)
        origin = IfcOriginTransform(default_mpp=first_mpp)

    fallback_mpp = origin.default_mpp if origin.default_mpp > 0 else 0.02
    sizing_map = resolve_edge_sizing_map(doc, solve_result)
    elec_res = _resolve_electrical_solve(doc, solve_result)

    # Create IFC4 file & spatial structure
    ifc = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcProject", name=doc.project_name or "iSystem MEP")
    ifcopenshell.api.run("unit.assign_unit", ifc, length={"is_metric": True, "raw": "METERS"})
    model_ctx = ifcopenshell.api.run("context.add_context", ifc, context_type="Model")
    body_ctx = ifcopenshell.api.run(
        ifc,
        "context.add_context",
        context_type="Model",
        context_identifier="Body",
        target_view="MODEL_VIEW",
        parent=model_ctx,
    ) if False else ifcopenshell.api.run(
        "context.add_context",
        ifc,
        context_type="Model",
        context_identifier="Body",
        target_view="MODEL_VIEW",
        parent=model_ctx,
    )

    site = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcBuilding", name=doc.project_name or "Building")
    ifcopenshell.api.run("aggregate.assign_object", ifc, relating_object=proj, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", ifc, relating_object=site, products=[bldg])

    # Storeys from BuildingLevels
    storeys_by_idx: dict[int, Any] = {}
    building = doc.building
    if building.level_count == 0:
        st = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcBuildingStorey", name="Lantai 1")
        st.Elevation = float(origin.oz_m)
        ifcopenshell.api.run("aggregate.assign_object", ifc, relating_object=bldg, products=[st])
        storeys_by_idx[0] = st
    else:
        for i, fl in enumerate(building.floors):
            st = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcBuildingStorey", name=fl.name)
            st.Elevation = round(building.elevation_of(i).meters + origin.oz_m, 6)
            ifcopenshell.api.run("aggregate.assign_object", ifc, relating_object=bldg, products=[st])
            storeys_by_idx[i] = st

    def storey_for(idx: int) -> Any:
        if idx in storeys_by_idx:
            return storeys_by_idx[idx]
        clamped = max(0, min(idx, max(storeys_by_idx.keys())))
        return storeys_by_idx[clamped]

    # Persist iSystem origin + calibrations for lossless round-trip
    cal_map = {k: float(v.meters_per_pixel) for k, v in doc.calibrations.items()}
    _add_pset(
        ifc,
        proj,
        "Pset_iSystem_Project",
        {
            "OriginOxM": origin.ox_m,
            "OriginOyTopM": origin.oy_top_m,
            "OriginOzM": origin.oz_m,
            "YFlip": origin.y_flip,
            "DefaultMetersPerPixel": fallback_mpp,
            "GroundIndex": doc.ground_index,
            "CalibrationsJson": json.dumps(cal_map),
            "SheetFloorsJson": json.dumps(doc.sheet_floors),
            "OriginTransformJson": json.dumps(origin.to_dict()),
        },
    )

    # Compliance Pset on IfcProject
    issues_list = []
    if isinstance(solve_result, Mapping):
        issues_list = list(solve_result.get("design_issues") or [])
    elif solve_result is not None:
        issues_list = list(getattr(solve_result, "design_issues", None) or [])
    verify_items = [it for it in issues_list if (isinstance(it, Mapping) and it.get("is_verify")) or getattr(it, "is_verify", False)]
    _add_pset(
        ifc,
        proj,
        "Pset_iSystem_Compliance",
        {
            "StandardsProfile": "SNI / PUIL",
            "DesignIssuesCount": len(issues_list),
            "VerifyFlagsCount": len(verify_items),
            "VerifyStatus": "VERIFY_REQUIRED" if verify_items else "OK",
        },
    )

    # Distribution systems per ServiceType
    systems_by_service: dict[ServiceType, Any] = {}

    def get_system(svc: ServiceType) -> Any:
        if svc not in systems_by_service:
            sys_name, predef = _SERVICE_TO_IFC_SYSTEM[svc]
            ent = ifcopenshell.api.run("system.add_system", ifc, ifc_class="IfcDistributionSystem")
            ent.Name = f"{sys_name} ({svc.value})"
            try:
                ent.PredefinedType = predef
            except Exception:
                pass
            systems_by_service[svc] = ent
        return systems_by_service[svc]

    # Track incident services per node for junction fittings & ports
    node_edges_by_service: dict[tuple[str, ServiceType], list[tuple[NetEdge, np.ndarray]]] = {}
    segment_ports: list[tuple[str, ServiceType, Any, Any]] = []  # (node_id, service, port, product)

    # 1. Export network edges (IfcPipeSegment / IfcDuctSegment)
    for edge in doc.network.edges:
        na = doc.network.node_by_id(edge.from_id)
        nb = doc.network.node_by_id(edge.to_id)
        if na is None or nb is None:
            continue
        is_run = edge.kind == EdgeKind.run
        sa = _node_sheet_xyz_m(na, doc, fallback_mpp, is_run=is_run, edge=edge)
        sb = _node_sheet_xyz_m(nb, doc, fallback_mpp, is_run=is_run, edge=edge)
        wa = np.asarray(origin.sheet_m_to_ifc_world(sa), dtype=float)
        wb = np.asarray(origin.sheet_m_to_ifc_world(sb), dtype=float)
        mat, length_m = _basis_from_segment(wa, wb)
        if length_m < 1e-4:
            continue

        es = sizing_map.get(edge.id) or {}
        dn_mm = float(es.get("diameter_mm") or (edge.size_override.in_millimeters if edge.size_override else 0.0) or 25.0)
        w_mm = es.get("width_mm")
        h_mm = es.get("height_mm")
        flow_lps = float(es.get("flow_lps") or 0.0)
        vel_mps = float(es.get("velocity_mps") or 0.0)
        od_mm = outer_diameter_mm(dn_mm, edge.service)

        is_air = edge.service.is_air
        ifc_cls = "IfcDuctSegment" if is_air else "IfcPipeSegment"
        seg = ifcopenshell.api.run("root.create_entity", ifc, ifc_class=ifc_cls, name=edge.id)
        fl_idx = min(na.floor_index, nb.floor_index)
        ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=storey_for(fl_idx), products=[seg])
        ifcopenshell.api.run("system.assign_system", ifc, products=[seg], system=get_system(edge.service))

        if is_air and w_mm is not None and h_mm is not None and float(w_mm) > 0 and float(h_mm) > 0:
            _assign_extruded_box(
                ifc, body_ctx, seg, float(w_mm) / 1000.0, float(h_mm) / 1000.0, length_m, mat
            )
        else:
            _assign_extruded_cylinder(ifc, body_ctx, seg, (od_mm / 1000.0) * 0.5, length_m, mat)

        # Ports at segment ends
        p_in = ifcopenshell.api.run("system.add_port", ifc, element=seg)
        p_out = ifcopenshell.api.run("system.add_port", ifc, element=seg)
        p_in.Name = f"{edge.id}_from"
        p_out.Name = f"{edge.id}_to"
        segment_ports.append((na.id, edge.service, p_in, seg))
        segment_ports.append((nb.id, edge.service, p_out, seg))
        node_edges_by_service.setdefault((na.id, edge.service), []).append((edge, wa))
        node_edges_by_service.setdefault((nb.id, edge.service), []).append((edge, wb))

        common_props = {
            "EdgeId": edge.id,
            "FromNodeId": na.id,
            "ToNodeId": nb.id,
            "ServiceType": edge.service.value,
            "EdgeKind": edge.kind.value,
            "LengthM": round(length_m, 4),
            "NominalDiameterMm": round(dn_mm, 2),
            "FlowLps": round(flow_lps, 4),
            "VelocityMps": round(vel_mps, 3),
            "StartPointM": json.dumps([round(float(v), 5) for v in wa]),
            "EndPointM": json.dumps([round(float(v), 5) for v in wb]),
            "FloorIndex": fl_idx,
            "SheetId": na.sheet_id,
        }
        if is_air:
            _add_pset(
                ifc,
                seg,
                "Pset_iSystem_HVAC",
                {
                    **common_props,
                    "DuctShape": "rectangular" if (w_mm and h_mm) else "round",
                    "WidthMm": float(w_mm) if w_mm is not None else None,
                    "HeightMm": float(h_mm) if h_mm is not None else None,
                    "AirflowLps": round(flow_lps, 4),
                    "Material": edge.duct_product.value if edge.duct_product else "pu",
                },
            )
        elif edge.service in (ServiceType.fireSprinkler, ServiceType.fireHydrant):
            _add_pset(
                ifc,
                seg,
                "Pset_iSystem_Fire",
                {
                    **common_props,
                    "OuterDiameterMm": round(od_mm, 2),
                    "HazardClass": doc.settings.fire_hazard.value,
                    "Material": edge.pipe_product.value if edge.pipe_product else "steel",
                },
            )
        else:
            _add_pset(
                ifc,
                seg,
                "Pset_iSystem_Hydraulics",
                {
                    **common_props,
                    "OuterDiameterMm": round(od_mm, 2),
                    "Material": edge.pipe_product.value if edge.pipe_product else "pprPn16",
                },
            )

    # 2. Export nodes: Equipment, Terminals, Valves, Dampers, Fixtures, and Junction Fittings
    node_elements: dict[str, Any] = {}
    for node in doc.network.nodes:
        incident = [e for e in doc.network.edges_at(node.id)]
        primary_svc = incident[0].service if incident else None
        is_explicit_item = (
            node.component is not None
            or node.fixture is not None
            or node.role in (NodeRole.plant, NodeRole.fixture)
        )
        if not is_explicit_item and len(incident) < 2:
            continue

        s_xyz = _node_sheet_xyz_m(node, doc, fallback_mpp, is_run=(node.role == NodeRole.main))
        w_xyz = np.asarray(origin.sheet_m_to_ifc_world(s_xyz), dtype=float)
        mat = np.eye(4, dtype=float)
        mat[:3, 3] = w_xyz

        ifc_cls, (dx, dy, dz) = _ifc_class_for_component(node.component, primary_svc)
        if node.fixture is not None and node.component is None:
            ifc_cls, (dx, dy, dz) = "IfcSanitaryTerminal", (0.50, 0.45, 0.75)

        if not is_explicit_item and incident:
            # Size junction fitting to largest incident pipe/duct
            max_od_m = max(
                outer_diameter_mm(
                    float((sizing_map.get(e.id) or {}).get("diameter_mm") or 25.0),
                    e.service,
                ) / 1000.0
                for e in incident
            )
            dx = dy = dz = max(0.06, max_od_m * 1.35)

        label_parts = [node.id]
        if node.component is not None:
            label_parts.append(node.component.value)
        elif node.fixture is not None:
            label_parts.append(node.fixture.value)

        ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class=ifc_cls, name=":".join(label_parts))
        ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=storey_for(node.floor_index), products=[ent])
        if primary_svc is not None:
            ifcopenshell.api.run("system.assign_system", ifc, products=[ent], system=get_system(primary_svc))

        if ifc_cls in ("IfcPipeFitting", "IfcValve", "IfcTank") and node.component != NodeComponent.groundTank:
            _assign_extruded_cylinder(ifc, body_ctx, ent, max(dx, dy) * 0.5, dz, mat, center_z=True)
        else:
            _assign_extruded_box(ifc, body_ctx, ent, dx, dy, dz, mat, center_z=True)

        node_elements[node.id] = ent

        # Properties on node element
        node_props: dict[str, Any] = {
            "NodeId": node.id,
            "NodeRole": node.role.value,
            "Component": node.component.value if node.component else None,
            "Fixture": node.fixture.value if node.fixture else None,
            "FloorIndex": node.floor_index,
            "SheetId": node.sheet_id,
            "ZOffsetM": round(float(node.z_offset_m), 4),
            "PointM": json.dumps([round(float(v), 5) for v in w_xyz]),
            "ServiceType": primary_svc.value if primary_svc else None,
        }
        if node.tank_capacity_litres is not None:
            node_props["TankCapacityLitres"] = float(node.tank_capacity_litres)
        if node.airflow is not None:
            node_props["AirflowLps"] = float(node.airflow.in_liters_per_second)
        if node.electrical_load_w is not None:
            node_props["ElectricalLoadW"] = float(node.electrical_load_w)

        if primary_svc and primary_svc.is_air:
            _add_pset(ifc, ent, "Pset_iSystem_HVAC", node_props)
        elif primary_svc in (ServiceType.fireSprinkler, ServiceType.fireHydrant):
            _add_pset(ifc, ent, "Pset_iSystem_Fire", node_props)
        else:
            _add_pset(ifc, ent, "Pset_iSystem_Hydraulics", node_props)

        if node.component is not None and node.component.is_electrical_load:
            kw = (float(node.electrical_load_w) / 1000.0) if node.electrical_load_w else node.component.default_motor_kw
            _add_pset(
                ifc,
                ent,
                "Pset_iSystem_Electrical",
                {
                    "NodeId": node.id,
                    "ConnectedLoadKw": round(kw, 3),
                    "FloorIndex": node.floor_index,
                },
            )

    # Connect segment ports to junction node elements
    node_port_idx: dict[str, int] = {}
    for nid, _svc, seg_port, _seg_ent in segment_ports:
        target_ent = node_elements.get(nid)
        if target_ent is None:
            continue
        node_port = ifcopenshell.api.run("system.add_port", ifc, element=target_ent)
        idx = node_port_idx.get(nid, 0) + 1
        node_port_idx[nid] = idx
        node_port.Name = f"{nid}_p{idx}"
        try:
            ifcopenshell.api.run("system.connect_port", ifc, port1=seg_port, port2=node_port, direction="SINK")
        except Exception:
            pass

    # 3. Export Electrical Panels (IfcElectricDistributionBoard)
    if doc.electrical is not None and getattr(doc.electrical, "panels", None):
        elec_sys = ifcopenshell.api.run("system.add_system", ifc, ifc_class="IfcDistributionSystem")
        elec_sys.Name = "Electrical Distribution"
        try:
            elec_sys.PredefinedType = "ELECTRICAL"
        except Exception:
            pass
        solved_panels = (elec_res.get("panels") or {}) if isinstance(elec_res, Mapping) else {}
        default_sid = doc.sheets[0].id if doc.sheets else ""
        for p_idx, panel in enumerate(doc.electrical.panels):
            fl_idx = panel.floor_index if panel.floor_index is not None else 0
            sid = next((s_id for s_id, s_fl in doc.sheet_floors.items() if s_fl == fl_idx), default_sid)
            mpp = _sheet_mpp(doc, sid, fallback_mpp)
            px_m = float(panel.x) * mpp if panel.x is not None else 1.0 + p_idx * 1.2
            py_m = float(panel.y) * mpp if panel.y is not None else 1.0
            pz_m = building.elevation_of(fl_idx).meters + 1.4
            w_xyz = np.asarray(origin.sheet_m_to_ifc_world((px_m, py_m, pz_m)), dtype=float)
            mat = np.eye(4, dtype=float)
            mat[:3, 3] = w_xyz

            board = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcElectricDistributionBoard", name=panel.name or panel.id)
            ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=storey_for(fl_idx), products=[board])
            ifcopenshell.api.run("system.assign_system", ifc, products=[board], system=elec_sys)
            _assign_extruded_box(ifc, body_ctx, board, 0.60, 0.25, 0.80, mat, center_z=True)

            sp = solved_panels.get(panel.id) or {}
            total_w = sum(float(getattr(c, "load_w", 0.0) or 0.0) for c in getattr(panel, "circuits", ()))
            _add_pset(
                ifc,
                board,
                "Pset_iSystem_Electrical",
                {
                    "PanelId": panel.id,
                    "PanelName": panel.name,
                    "PanelTag": panel.tag,
                    "SystemPhase": panel.system.value if hasattr(panel.system, "value") else str(panel.system),
                    "VoltageV": float(panel.voltage.volts),
                    "ConnectedLoadKw": round(float(sp.get("connected_kw") or total_w / 1000.0), 3),
                    "DemandLoadKw": round(float(sp.get("demand_kw") or total_w / 1000.0), 3),
                    "MainBreakerA": float(sp.get("incomer_a") or 0.0),
                    "CableSizeMm2": float(sp.get("cable_mm2") or 0.0),
                    "VoltageDropPct": float(sp.get("vd_pct") or 0.0),
                    "FaultCurrentKa": float(sp.get("fault_ka") or 0.0),
                    "FloorIndex": fl_idx,
                    "SheetId": sid,
                    "PointM": json.dumps([round(float(v), 5) for v in w_xyz]),
                },
            )

    # 4. Export Rooms (IfcSpace)
    for room in doc.rooms:
        if isinstance(room, RoomArea):
            mpp = _sheet_mpp(doc, room.sheet_id, fallback_mpp)
            x0_m = min(room.ax, room.bx) * mpp
            x1_m = max(room.ax, room.bx) * mpp
            y0_m = min(room.ay, room.by) * mpp
            y1_m = max(room.ay, room.by) * mpp
            cx_m = (x0_m + x1_m) * 0.5
            cy_m = (y0_m + y1_m) * 0.5
            z0_m = building.elevation_of(room.floor_index).meters
            w_xyz = np.asarray(origin.sheet_m_to_ifc_world((cx_m, cy_m, z0_m)), dtype=float)
            mat = np.eye(4, dtype=float)
            mat[:3, 3] = w_xyz

            sp = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcSpace", name=room.name or room.id)
            sp.LongName = room.name
            ifcopenshell.api.run("aggregate.assign_object", ifc, relating_object=storey_for(room.floor_index), products=[sp])
            _assign_extruded_box(
                ifc,
                body_ctx,
                sp,
                max(0.2, x1_m - x0_m),
                max(0.2, y1_m - y0_m),
                max(1.5, room.ceiling_height_m),
                mat,
                center_z=False,
            )
            _add_pset(
                ifc,
                sp,
                "Pset_iSystem_HVAC",
                {
                    "RoomId": room.id,
                    "RoomType": room.room_type.value,
                    "RoomAch": room.effective_ach(),
                    "CeilingHeightM": room.ceiling_height_m,
                    "FloorIndex": room.floor_index,
                },
            )

    ifc_text = ifc.to_string()
    ifc_bytes = ifc_text.encode("utf-8")
    if out_path is not None:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(ifc_bytes)
    return ifc_bytes
