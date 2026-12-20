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
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import ifcopenshell
    import ifcopenshell.api
    import numpy as np
else:
    from .arch_import import _LazyModule

    ifcopenshell = _LazyModule(
        "ifcopenshell",
        submodules=("api",),
        ns=globals(),
        alias="ifcopenshell",
    )
    np = _LazyModule("numpy", ns=globals(), alias="np")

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


def _add_qto(ifc: ifcopenshell.file, product: Any, name: str, props: Mapping[str, Any]) -> None:
    clean: dict[str, float] = {}
    for k, v in props.items():
        if v is None or isinstance(v, bool):
            continue
        try:
            fv = float(v)
            if math.isfinite(fv):
                clean[str(k)] = fv
        except (TypeError, ValueError):
            continue
    if not clean:
        return
    qto = ifcopenshell.api.run("pset.add_qto", ifc, product=product, name=name)
    ifcopenshell.api.run("pset.edit_qto", ifc, qto=qto, properties=clean)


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


def _close_ring_2d(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    ring: list[tuple[float, float]] = []
    for x, y in pts:
        fx, fy = float(x), float(y)
        if not ring or math.hypot(fx - ring[-1][0], fy - ring[-1][1]) > 1e-6:
            ring.append((fx, fy))
    if len(ring) >= 3 and math.hypot(ring[0][0] - ring[-1][0], ring[0][1] - ring[-1][1]) > 1e-6:
        ring.append(ring[0])
    return ring


def _assign_extruded_polygon(
    ifc: ifcopenshell.file,
    body_ctx: Any,
    product: Any,
    points_2d: list[tuple[float, float]],
    depth_m: float,
    matrix_4x4: np.ndarray,
    *,
    holes_2d: list[list[tuple[float, float]]] | None = None,
    min_depth: float = 0.01,
) -> None:
    if len(points_2d) < 3:
        return
    d = max(float(min_depth), float(depth_m))
    ring = _close_ring_2d(points_2d)
    if len(ring) < 4:
        return
    cpts = [ifc.createIfcCartesianPoint(pt) for pt in ring]
    poly = ifc.createIfcPolyline(cpts)
    void_pls = []
    for hole in holes_2d or []:
        if len(hole) < 3:
            continue
        hring = _close_ring_2d(hole)
        if len(hring) >= 4:
            void_pls.append(ifc.createIfcPolyline([ifc.createIfcCartesianPoint(pt) for pt in hring]))
    if void_pls:
        prof = ifc.createIfcArbitraryProfileDefWithVoids("AREA", None, poly, void_pls)
    else:
        prof = ifc.createIfcArbitraryClosedProfileDef("AREA", None, poly)
    pos3d = ifc.createIfcAxis2Placement3D(ifc.createIfcCartesianPoint((0.0, 0.0, 0.0)))
    solid = ifc.createIfcExtrudedAreaSolid(
        prof, pos3d, ifc.createIfcDirection((0.0, 0.0, 1.0)), d
    )
    rep = ifc.createIfcShapeRepresentation(body_ctx, "Body", "SweptSolid", [solid])
    ifcopenshell.api.run("geometry.assign_representation", ifc, product=product, representation=rep)
    ifcopenshell.api.run("geometry.edit_object_placement", ifc, product=product, matrix=matrix_4x4)


def _wall_or_beam_basis(wa: np.ndarray, wb: np.ndarray) -> tuple[np.ndarray, float]:
    """Return ``(4x4 right-handed placement at wa with +X along wb-wa and +Z up, length_m)``."""
    dx = float(wb[0] - wa[0])
    dy = float(wb[1] - wa[1])
    length = math.hypot(dx, dy)
    mat = np.eye(4, dtype=float)
    mat[:3, 3] = wa
    if length < 1e-6:
        return mat, 0.0
    ux = dx / length
    uy = dy / length
    mat[:3, 0] = [ux, uy, 0.0]
    mat[:3, 1] = [-uy, ux, 0.0]
    mat[:3, 2] = [0.0, 0.0, 1.0]
    return mat, length


def _assign_shifted_box(
    ifc: ifcopenshell.file,
    body_ctx: Any,
    product: Any,
    x_dim_m: float,
    y_dim_m: float,
    z_depth_m: float,
    matrix_4x4: np.ndarray,
    *,
    center_xy: tuple[float, float] = (0.0, 0.0),
) -> None:
    p2d = ifc.createIfcAxis2Placement2D(ifc.createIfcCartesianPoint((float(center_xy[0]), float(center_xy[1]))))
    prof = ifc.createIfcRectangleProfileDef("AREA", None, p2d, max(0.01, float(x_dim_m)), max(0.01, float(y_dim_m)))
    pos3d = ifc.createIfcAxis2Placement3D(ifc.createIfcCartesianPoint((0.0, 0.0, 0.0)))
    solid = ifc.createIfcExtrudedAreaSolid(
        prof, pos3d, ifc.createIfcDirection((0.0, 0.0, 1.0)), max(0.01, float(z_depth_m))
    )
    rep = ifc.createIfcShapeRepresentation(body_ctx, "Body", "SweptSolid", [solid])
    ifcopenshell.api.run("geometry.assign_representation", ifc, product=product, representation=rep)
    ifcopenshell.api.run("geometry.edit_object_placement", ifc, product=product, matrix=matrix_4x4)


def _ifc_add_void_and_filling(
    ifc: ifcopenshell.file,
    wall_ent: Any,
    opening_ent: Any,
    filling_ent: Any,
) -> None:
    """Link ``IfcOpeningElement`` to ``IfcWall`` (``IfcRelVoidsElement``) and filling (``IfcRelFillsElement``)."""
    try:
        ifcopenshell.api.run("feature.add_feature", ifc, feature=opening_ent, element=wall_ent)
    except Exception:
        ifcopenshell.api.run("void.add_opening", ifc, opening=opening_ent, element=wall_ent)
    try:
        ifcopenshell.api.run("feature.add_filling", ifc, opening=opening_ent, element=filling_ent)
    except Exception:
        ifcopenshell.api.run("void.add_filling", ifc, opening=opening_ent, element=filling_ent)


def _node_aligned_sheet_xyz_m(
    node: NetNode,
    doc: ProjectDocument,
    fallback_mpp: float,
    *,
    is_run: bool = False,
    edge: NetEdge | None = None,
    sheet_alignments: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[float, float, float]:
    sx, sy, sz = _node_sheet_xyz_m(node, doc, fallback_mpp, is_run=is_run, edge=edge)
    if not sheet_alignments:
        return sx, sy, sz
    al = sheet_alignments.get(node.sheet_id)
    if al is None:
        try:
            import page_tools
            tk = page_tools.parse_key(node.sheet_id)
            for k, v in sheet_alignments.items():
                if page_tools.parse_key(str(k)) == tk:
                    al = v
                    break
        except Exception:
            al = None
    if not isinstance(al, Mapping):
        return sx, sy, sz
    mpp = float(al.get("meters_per_px") or 0.0)
    if mpp <= 0:
        return sx, sy, sz
    ox = float(al.get("origin_x_px") or 0.0)
    oy = float(al.get("origin_y_px") or 0.0)
    rot_deg = float(al.get("rotation_deg") or 0.0)
    dx = (float(node.x) - ox) * mpp
    dy = (float(node.y) - oy) * mpp
    if abs(rot_deg) > 1e-6:
        rad = math.radians(rot_deg)
        c, s = math.cos(rad), math.sin(rad)
        return dx * c - dy * s, dx * s + dy * c, sz
    return dx, dy, sz


def _emit_mep_into_ifc(
    ifc: ifcopenshell.file,
    body_ctx: Any,
    proj: Any,
    storey_for: Any,
    doc: ProjectDocument,
    solve_result: Any | None,
    origin: IfcOriginTransform,
    fallback_mpp: float,
    *,
    sheet_alignments: Mapping[str, Mapping[str, Any]] | None = None,
) -> None:
    sizing_map = resolve_edge_sizing_map(doc, solve_result)
    elec_res = _resolve_electrical_solve(doc, solve_result)
    building = doc.building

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

    node_edges_by_service: dict[tuple[str, ServiceType], list[tuple[NetEdge, np.ndarray]]] = {}
    segment_ports: list[tuple[str, ServiceType, Any, Any]] = []

    # 1. Export network edges (IfcPipeSegment / IfcDuctSegment)
    for edge in doc.network.edges:
        na = doc.network.node_by_id(edge.from_id)
        nb = doc.network.node_by_id(edge.to_id)
        if na is None or nb is None:
            continue
        is_run = edge.kind == EdgeKind.run
        sa = _node_aligned_sheet_xyz_m(na, doc, fallback_mpp, is_run=is_run, edge=edge, sheet_alignments=sheet_alignments)
        sb = _node_aligned_sheet_xyz_m(nb, doc, fallback_mpp, is_run=is_run, edge=edge, sheet_alignments=sheet_alignments)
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

        s_xyz = _node_aligned_sheet_xyz_m(
            node, doc, fallback_mpp, is_run=(node.role == NodeRole.main), sheet_alignments=sheet_alignments
        )
        w_xyz = np.asarray(origin.sheet_m_to_ifc_world(s_xyz), dtype=float)
        mat = np.eye(4, dtype=float)
        mat[:3, 3] = w_xyz

        ifc_cls, (dx, dy, dz) = _ifc_class_for_component(node.component, primary_svc)
        if node.fixture is not None and node.component is None:
            ifc_cls, (dx, dy, dz) = "IfcSanitaryTerminal", (0.50, 0.45, 0.75)

        if not is_explicit_item and incident:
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


def _attach_structural_rebar_pset(
    ifc: ifcopenshell.file,
    product: Any,
    el: Mapping[str, Any],
    rebar_by_code: Mapping[str, Mapping[str, Any]],
) -> None:
    code = str(el.get("rebar_code") or el.get("code") or "").strip().upper()
    mem = rebar_by_code.get(code) if code else None
    props: dict[str, Any] = {
        "Code": code or str(el.get("name") or el.get("id") or ""),
        "MemberType": str((mem.get("type") if mem else None) or el.get("kind") or ""),
        "ConcreteGrade": str((mem.get("concrete_grade") if mem else None) or el.get("concrete_grade") or "K-300 / fc' 25 MPa"),
    }
    if mem is not None:
        spec = str(mem.get("spec_summary") or "").strip()
        if not spec:
            try:
                import rebar_details
                spec = rebar_details.format_rebar_spec_summary(mem)
            except Exception:
                spec = ""
        props["ReinforcementSpec"] = spec
        metrics = mem.get("metrics") if isinstance(mem.get("metrics"), Mapping) else {}
        if not metrics:
            try:
                import rebar_details
                metrics = rebar_details.compute_member_metrics(mem)
            except Exception:
                metrics = {}
        if metrics:
            if metrics.get("basis_unit"):
                props["BasisUnit"] = str(metrics["basis_unit"])
            if metrics.get("rebar_unit_kg") is not None:
                props["RebarFactorKgPerUnit"] = round(float(metrics["rebar_unit_kg"]), 4)
            if metrics.get("rebar_ratio_kg_per_m3") is not None:
                props["RebarRatioKgPerM3"] = round(float(metrics["rebar_ratio_kg_per_m3"]), 2)
            if metrics.get("rebar_kg_per_m2") is not None:
                props["RebarKgPerM2"] = round(float(metrics["rebar_kg_per_m2"]), 4)
            elif str(mem.get("type") or "") == "slab" and metrics.get("rebar_unit_kg") is not None:
                props["RebarKgPerM2"] = round(float(metrics["rebar_unit_kg"]), 4)
    _add_pset(ifc, product, "Pset_IBK_StructuralRebar", props)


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

    # Create IFC4 file & spatial structure
    ifc = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcProject", name=doc.project_name or "iSystem MEP")
    ifcopenshell.api.run("unit.assign_unit", ifc, length={"is_metric": True, "raw": "METERS"})
    model_ctx = ifcopenshell.api.run("context.add_context", ifc, context_type="Model")
    body_ctx = ifcopenshell.api.run(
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

    _emit_mep_into_ifc(ifc, body_ctx, proj, storey_for, doc, solve_result, origin, fallback_mpp)

    ifc_text = ifc.to_string()
    ifc_bytes = ifc_text.encode("utf-8")
    if out_path is not None:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(ifc_bytes)
    return ifc_bytes


def _covering_predefined_type(category: str, subtype: str, surface: str) -> str:
    cat = str(category or "").strip().lower()
    sub = str(subtype or "").strip().lower()
    surf = str(surface or "").strip().lower()
    if cat.startswith("floor") or sub == "floor":
        return "FLOORING"
    if cat == "ceiling" or sub == "ceiling" or surf == "ceiling":
        return "CEILING"
    if cat == "skirting" or sub == "skirting":
        return "SKIRTINGBOARD"
    if cat == "waterproofing" or sub == "waterproofing":
        return "MEMBRANE"
    if cat.startswith("wall") or sub in ("wall_band", "wall", "wall_panel", "wall_paint", "wall_ceramic") or surf == "wall":
        return "CLADDING"
    if surf == "floor":
        return "FLOORING"
    return "NOTDEFINED"


def _xy_from_pt(pt: Any) -> tuple[float, float] | None:
    if isinstance(pt, (list, tuple)) and len(pt) >= 2:
        return float(pt[0]), float(pt[1])
    if isinstance(pt, Mapping) and ("x" in pt or "x_m" in pt) and ("y" in pt or "y_m" in pt):
        return float(pt.get("x_m", pt.get("x")) or 0.0), float(pt.get("y_m", pt.get("y")) or 0.0)
    return None


def _shoelace_area_2d(pts: list[tuple[float, float]]) -> float:
    if len(pts) < 3:
        return 0.0
    s = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) * 0.5


def _emit_covering_element(
    ifc: ifcopenshell.file,
    body_ctx: Any,
    st_ent: Any,
    el: Mapping[str, Any],
    origin: IfcOriginTransform,
    elev_m: float,
) -> Any | None:
    category = str(el.get("category") or "").strip().lower()
    subtype = str(el.get("subtype") or "").strip().lower()
    surface = str(el.get("surface") or "").strip().lower()
    mat_code = str(el.get("material_code") or el.get("code") or "").strip()
    mat_name = str(el.get("material_name") or el.get("name") or mat_code or "Finish Covering").strip()
    room = str(el.get("room") or "").strip()
    source_sheet = str(el.get("source_sheet") or "").strip()
    face = str(el.get("face") or "").strip()
    color_hex = str(el.get("color_hex") or "").strip()
    ename = str(el.get("name") or (f"{mat_code} - {room}".strip(" -") if mat_code else mat_name) or el.get("id") or "Covering").strip()

    z_from = float(el.get("z_from_m") if el.get("z_from_m") is not None else (el.get("z_offset_m") or 0.0))
    z_bot = elev_m + z_from
    z_to = float(el.get("z_to_m") if el.get("z_to_m") is not None else z_from)
    thick_mm = float(el.get("thickness_mm") or 0.0)
    thick_m = float(el.get("thickness_m") or (thick_mm / 1000.0 if thick_mm > 0 else 0.0))
    if thick_m <= 0.0:
        thick_m = 0.01
    if thick_mm <= 0.0:
        thick_mm = round(thick_m * 1000.0, 4)
    geom_thick_m = max(0.004, thick_m)

    area_m2 = float(el.get("area_m2") or 0.0)
    gross_area_m2 = float(el.get("gross_area_m2") or area_m2)
    length_m_prop = float(el.get("length_m") or 0.0)
    volume_m3 = float(el.get("volume_m3") or 0.0)
    raw_waste = el.get("waste_pct") if el.get("waste_pct") is not None else el.get("material_waste_pct")
    waste_pct = max(0.0, float(raw_waste or 0.0))

    poly_raw = el.get("polygon_m")
    start_raw = el.get("start_m")
    end_raw = el.get("end_m")
    if start_raw is None and el.get("x1_m") is not None and el.get("y1_m") is not None:
        start_raw = [el.get("x1_m"), el.get("y1_m")]
    if end_raw is None and el.get("x2_m") is not None and el.get("y2_m") is not None:
        end_raw = [el.get("x2_m"), el.get("y2_m")]

    cov_ent = None
    has_geom = False

    # Case 1: Horizontal polygon covering (floor / ceiling / waterproofing)
    if isinstance(poly_raw, list) and len(poly_raw) >= 3:
        pts_world = []
        for raw_pt in poly_raw:
            xy = _xy_from_pt(raw_pt)
            if xy is not None:
                pts_world.append(origin.sheet_m_to_ifc_world((xy[0], xy[1], z_bot)))
        if len(pts_world) >= 3:
            pts_2d = [(float(p[0]), float(p[1])) for p in pts_world]
            holes_2d: list[list[tuple[float, float]]] = []
            for raw_h in el.get("holes_m") or []:
                if not isinstance(raw_h, list) or len(raw_h) < 3:
                    continue
                h_pts = []
                for hp in raw_h:
                    hxy = _xy_from_pt(hp)
                    if hxy is not None:
                        hw = origin.sheet_m_to_ifc_world((hxy[0], hxy[1], z_bot))
                        h_pts.append((float(hw[0]), float(hw[1])))
                if len(h_pts) >= 3:
                    holes_2d.append(h_pts)

            if area_m2 <= 0.0:
                hole_area = sum(_shoelace_area_2d(h) for h in holes_2d)
                area_m2 = max(0.0, _shoelace_area_2d(pts_2d) - hole_area)
                if gross_area_m2 <= 0.0:
                    gross_area_m2 = area_m2

            mat = np.eye(4, dtype=float)
            mat[2, 3] = float(pts_world[0][2])
            cov_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcCovering", name=ename)
            _assign_extruded_polygon(
                ifc,
                body_ctx,
                cov_ent,
                pts_2d,
                geom_thick_m,
                mat,
                holes_2d=holes_2d or None,
                min_depth=0.004,
            )
            has_geom = True

    # Case 2: Vertical wall-band / skirting linear covering
    if not has_geom and start_raw is not None and end_raw is not None:
        sxy = _xy_from_pt(start_raw)
        exy = _xy_from_pt(end_raw)
        if sxy is not None and exy is not None:
            wa = np.asarray(origin.sheet_m_to_ifc_world((sxy[0], sxy[1], z_bot)), dtype=float)
            wb = np.asarray(origin.sheet_m_to_ifc_world((exy[0], exy[1], z_bot)), dtype=float)
            mat, seg_len = _wall_or_beam_basis(wa, wb)
            if seg_len >= 1e-3:
                if length_m_prop <= 0.0:
                    length_m_prop = seg_len
                if z_to <= z_from:
                    z_to = z_from + max(0.05, float(el.get("height_m") or el.get("skirting_height_m") or 0.10))
                band_h = max(0.02, z_to - z_from)

                extrude_pos = True
                n_raw = el.get("normal_m")
                nxy = _xy_from_pt(n_raw) if n_raw is not None else None
                if nxy is not None and math.hypot(nxy[0], nxy[1]) > 1e-6:
                    o0 = origin.sheet_m_to_ifc_world((0.0, 0.0, 0.0))
                    on = origin.sheet_m_to_ifc_world((nxy[0], nxy[1], 0.0))
                    nv = np.array([float(on[0] - o0[0]), float(on[1] - o0[1])], dtype=float)
                    extrude_pos = float(np.dot(nv, mat[:2, 1])) >= 0.0

                from shapely.geometry import box as shapely_box
                from shapely.ops import unary_union

                wall_rect = shapely_box(0.0, 0.0, seg_len, band_h)
                cuts = []
                for op in el.get("openings") or []:
                    if not isinstance(op, Mapping):
                        continue
                    u0 = max(0.0, float(op.get("offset_m") or 0.0))
                    u1 = min(seg_len, u0 + max(0.0, float(op.get("width_m") or 0.0)))
                    sill_m = float(op.get("sill_m") or 0.0)
                    op_h = float(op.get("height_m") or 0.0)
                    v0 = max(0.0, sill_m - z_from)
                    v1 = min(band_h, (sill_m + op_h) - z_from)
                    if u1 - u0 > 0.01 and v1 - v0 > 0.01:
                        cuts.append(shapely_box(u0, v0, u1, v1))
                rem = wall_rect.difference(unary_union(cuts)) if cuts else wall_rect
                if rem.is_empty or rem.area < 1e-4:
                    return None
                if gross_area_m2 <= 0.0:
                    gross_area_m2 = seg_len * band_h
                if area_m2 <= 0.0:
                    area_m2 = float(rem.area)

                if rem.geom_type == "Polygon":
                    polys = [rem]
                elif hasattr(rem, "geoms"):
                    polys = [g for g in rem.geoms if g.geom_type == "Polygon" and g.area >= 1e-4]
                else:
                    polys = [wall_rect]

                pos_y = geom_thick_m if extrude_pos else 0.0
                pos3d = ifc.createIfcAxis2Placement3D(
                    ifc.createIfcCartesianPoint((0.0, float(pos_y), 0.0)),
                    ifc.createIfcDirection((0.0, -1.0, 0.0)),
                    ifc.createIfcDirection((1.0, 0.0, 0.0)),
                )
                solids = []
                for poly in polys:
                    ext_ring = _close_ring_2d([(float(x), float(y)) for x, y in poly.exterior.coords])
                    if len(ext_ring) < 4:
                        continue
                    ext_pl = ifc.createIfcPolyline([ifc.createIfcCartesianPoint(pt) for pt in ext_ring])
                    voids = []
                    for interior in poly.interiors:
                        in_ring = _close_ring_2d([(float(x), float(y)) for x, y in interior.coords])
                        if len(in_ring) >= 4:
                            voids.append(ifc.createIfcPolyline([ifc.createIfcCartesianPoint(pt) for pt in in_ring]))
                    if voids:
                        prof = ifc.createIfcArbitraryProfileDefWithVoids("AREA", None, ext_pl, voids)
                    else:
                        prof = ifc.createIfcArbitraryClosedProfileDef("AREA", None, ext_pl)
                    solids.append(
                        ifc.createIfcExtrudedAreaSolid(
                            prof, pos3d, ifc.createIfcDirection((0.0, 0.0, 1.0)), geom_thick_m
                        )
                    )
                if solids:
                    cov_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcCovering", name=ename)
                    rep = ifc.createIfcShapeRepresentation(body_ctx, "Body", "SweptSolid", solids)
                    ifcopenshell.api.run("geometry.assign_representation", ifc, product=cov_ent, representation=rep)
                    ifcopenshell.api.run("geometry.edit_object_placement", ifc, product=cov_ent, matrix=mat)
                    has_geom = True

    if not has_geom or cov_ent is None:
        return None

    predef = _covering_predefined_type(category, subtype, surface)
    try:
        cov_ent.PredefinedType = predef
    except Exception:
        pass
    if mat_code:
        try:
            cov_ent.Tag = mat_code
        except Exception:
            pass
    if category or subtype:
        try:
            cov_ent.ObjectType = category or subtype
        except Exception:
            pass

    ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[cov_ent])

    if volume_m3 <= 0.0 and area_m2 > 0.0:
        volume_m3 = area_m2 * thick_m
    if gross_area_m2 < area_m2:
        gross_area_m2 = area_m2

    _add_pset(
        ifc,
        cov_ent,
        "Pset_CoveringCommon",
        {
            "Reference": mat_code or ename,
            "Finish": mat_name,
            "IsExternal": "exterior" in f"{room} {mat_name}".lower(),
        },
    )
    _add_pset(
        ifc,
        cov_ent,
        "IBK_FinishSpec",
        {
            "MaterialCode": mat_code,
            "MaterialName": mat_name,
            "Category": category or subtype,
            "Subtype": subtype,
            "Room": room,
            "SourceSheet": source_sheet,
            "Face": face,
            "ColorHex": color_hex,
            "ZFromM": round(z_from, 4),
            "ZToM": round(z_to, 4),
            "ThicknessMm": round(thick_mm, 4),
            "WastePct": round(waste_pct, 4),
        },
    )
    qto_props: dict[str, float] = {
        "NetArea": round(area_m2, 4),
        "GrossArea": round(gross_area_m2, 4),
        "Width": round(thick_m, 6),
        "Thickness": round(thick_m, 6),
        "NetVolume": round(volume_m3, 6),
    }
    if length_m_prop > 0.0:
        qto_props["Length"] = round(length_m_prop, 4)
    _add_qto(ifc, cov_ent, "Qto_CoveringBaseQuantities", qto_props)
    return cov_ent


def export_unified_ifc(
    doc_or_mechx: ProjectDocument | Mapping[str, Any] | None = None,
    solve_result: Any | None = None,
    *,
    bim_model: Mapping[str, Any] | None = None,
    rebar_data: Mapping[str, Any] | None = None,
    disciplines: tuple[str, ...] | list[str] = ("architectural", "structural", "mep"),
    origin_transform: IfcOriginTransform | Mapping[str, Any] | None = None,
    out_path: str | Path | None = None,
) -> bytes:
    """Export a unified multi-discipline IFC4 BIM model (Architectural + Structural + MEP).

    Emits valid IFC4 (``IfcProject -> IfcSite -> IfcBuilding -> IfcBuildingStorey``)
    containing:
      - Architectural: ``IfcWall`` with ``IfcRelVoidsElement`` + ``IfcOpeningElement``
        + ``IfcDoor`` / ``IfcWindow`` (``IfcRelFillsElement``), architectural ``IfcSlab``
      - Structural: ``IfcColumn``, ``IfcBeam`` (beams & tie beams), ``IfcFooting``,
        structural ``IfcSlab`` carrying ``Pset_IBK_StructuralRebar``
      - Structural Grids: ``IfcGrid`` / ``IfcGridAxis`` when ``bim_model["grids"]`` is present
      - MEP: ``IfcDistributionSystem`` swept solids, ports, panels, rooms & ``Pset_iSystem_*``.
    """
    disc_set = {str(d).strip().lower() for d in (disciplines or ()) if str(d).strip()}
    if not disc_set:
        disc_set = {"architectural", "structural", "mep"}

    raw_mechx: Mapping[str, Any] | None = None
    doc: ProjectDocument | None = None
    if isinstance(doc_or_mechx, Mapping):
        raw_mechx = doc_or_mechx
        doc = ProjectDocument.from_json(doc_or_mechx)
    elif isinstance(doc_or_mechx, ProjectDocument):
        doc = doc_or_mechx

    if origin_transform is None and raw_mechx is not None:
        origin_transform = (raw_mechx.get("project") or {}).get("ifc_origin_transform")
    if isinstance(origin_transform, IfcOriginTransform):
        origin = origin_transform
    elif isinstance(origin_transform, Mapping):
        origin = IfcOriginTransform.from_dict(origin_transform)
    else:
        first_mpp = (
            next((float(c.meters_per_pixel) for c in doc.calibrations.values() if c.meters_per_pixel > 0), 0.02)
            if doc is not None
            else 0.02
        )
        origin = IfcOriginTransform(default_mpp=first_mpp)

    fallback_mpp = origin.default_mpp if origin.default_mpp > 0 else 0.02
    proj_name = (
        (doc.project_name if doc is not None and doc.project_name else None)
        or str((bim_model or {}).get("project_id") or "IBK-openBIM")
    )

    ifc = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcProject", name=proj_name)
    ifcopenshell.api.run("unit.assign_unit", ifc, length={"is_metric": True, "raw": "METERS"})
    model_ctx = ifcopenshell.api.run("context.add_context", ifc, context_type="Model")
    body_ctx = ifcopenshell.api.run(
        "context.add_context",
        ifc,
        context_type="Model",
        context_identifier="Body",
        target_view="MODEL_VIEW",
        parent=model_ctx,
    )

    site = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcBuilding", name=proj_name)
    ifcopenshell.api.run("aggregate.assign_object", ifc, relating_object=proj, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", ifc, relating_object=site, products=[bldg])

    # Build storeys (prefer bim_model levels, fallback to MEP doc.building)
    storeys_by_idx: dict[int, Any] = {}
    level_elev_by_idx: dict[int, float] = {}
    bim_levels = list((bim_model or {}).get("levels") or []) if isinstance(bim_model, Mapping) else []
    if bim_levels:
        for i, lv in enumerate(bim_levels):
            if not isinstance(lv, Mapping):
                continue
            idx = int(lv.get("index") if lv.get("index") is not None else i)
            elev_m = float(lv.get("elevation_m") or 0.0)
            st = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcBuildingStorey", name=str(lv.get("name") or f"Level {idx + 1}"))
            st.Elevation = round(elev_m + origin.oz_m, 6)
            ifcopenshell.api.run("aggregate.assign_object", ifc, relating_object=bldg, products=[st])
            storeys_by_idx[idx] = st
            level_elev_by_idx[idx] = elev_m
    elif doc is not None and doc.building.level_count > 0:
        for i, fl in enumerate(doc.building.floors):
            elev_m = float(doc.building.elevation_of(i).meters)
            st = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcBuildingStorey", name=fl.name)
            st.Elevation = round(elev_m + origin.oz_m, 6)
            ifcopenshell.api.run("aggregate.assign_object", ifc, relating_object=bldg, products=[st])
            storeys_by_idx[i] = st
            level_elev_by_idx[i] = elev_m
    else:
        st = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcBuildingStorey", name="Lantai 1")
        st.Elevation = float(origin.oz_m)
        ifcopenshell.api.run("aggregate.assign_object", ifc, relating_object=bldg, products=[st])
        storeys_by_idx[0] = st
        level_elev_by_idx[0] = 0.0

    def storey_for(idx: int) -> Any:
        if idx in storeys_by_idx:
            return storeys_by_idx[idx]
        clamped = max(min(storeys_by_idx.keys()), min(idx, max(storeys_by_idx.keys())))
        return storeys_by_idx[clamped]

    def elev_for(idx: int) -> float:
        if idx in level_elev_by_idx:
            return level_elev_by_idx[idx]
        clamped = max(min(level_elev_by_idx.keys()), min(idx, max(level_elev_by_idx.keys())))
        return level_elev_by_idx[clamped]

    # Rebar member lookup for Pset_IBK_StructuralRebar
    rebar_by_code: dict[str, Mapping[str, Any]] = {}
    if isinstance(rebar_data, Mapping):
        for m in rebar_data.get("members") or []:
            if isinstance(m, Mapping) and m.get("code"):
                rebar_by_code[str(m["code"]).strip().upper()] = m

    # 1. Structural Grids (IfcGrid / IfcGridAxis)
    raw_grids = list((bim_model or {}).get("grids") or []) if isinstance(bim_model, Mapping) else []
    if raw_grids:
        u_axes = []
        v_axes = []
        x_coords = [float(g.get("coord_m") or 0.0) for g in raw_grids if isinstance(g, Mapping) and str(g.get("axis") or "").lower() == "x"]
        y_coords = [float(g.get("coord_m") or 0.0) for g in raw_grids if isinstance(g, Mapping) and str(g.get("axis") or "").lower() == "y"]
        x_span = (min(x_coords) - 1.0, max(x_coords) + 1.0) if x_coords else (0.0, 10.0)
        y_span = (min(y_coords) - 1.0, max(y_coords) + 1.0) if y_coords else (0.0, 10.0)

        for g in raw_grids:
            if not isinstance(g, Mapping):
                continue
            axis = str(g.get("axis") or "x").lower()
            coord = float(g.get("coord_m") or 0.0)
            gmin = float(g.get("min_m") if g.get("min_m") is not None else (y_span[0] if axis == "x" else x_span[0]))
            gmax = float(g.get("max_m") if g.get("max_m") is not None else (y_span[1] if axis == "x" else x_span[1]))
            if abs(gmax - gmin) < 0.1:
                gmin, gmax = (y_span if axis == "x" else x_span)
            lbl = str(g.get("label") or g.get("id") or "G")
            if axis == "x":
                p0 = origin.sheet_m_to_ifc_world((coord, gmin, 0.0))
                p1 = origin.sheet_m_to_ifc_world((coord, gmax, 0.0))
                pl = ifc.createIfcPolyline([
                    ifc.createIfcCartesianPoint((float(p0[0]), float(p0[1]))),
                    ifc.createIfcCartesianPoint((float(p1[0]), float(p1[1]))),
                ])
                u_axes.append(ifc.createIfcGridAxis(lbl, pl, True))
            else:
                p0 = origin.sheet_m_to_ifc_world((gmin, coord, 0.0))
                p1 = origin.sheet_m_to_ifc_world((gmax, coord, 0.0))
                pl = ifc.createIfcPolyline([
                    ifc.createIfcCartesianPoint((float(p0[0]), float(p0[1]))),
                    ifc.createIfcCartesianPoint((float(p1[0]), float(p1[1]))),
                ])
                v_axes.append(ifc.createIfcGridAxis(lbl, pl, True))

        # IFC4 requires both UAxes and VAxes on IfcGrid
        if u_axes and not v_axes:
            p0 = origin.sheet_m_to_ifc_world((x_span[0], 0.0, 0.0))
            p1 = origin.sheet_m_to_ifc_world((x_span[1], 0.0, 0.0))
            v_axes.append(ifc.createIfcGridAxis("1", ifc.createIfcPolyline([
                ifc.createIfcCartesianPoint((float(p0[0]), float(p0[1]))),
                ifc.createIfcCartesianPoint((float(p1[0]), float(p1[1]))),
            ]), True))
        elif v_axes and not u_axes:
            p0 = origin.sheet_m_to_ifc_world((0.0, y_span[0], 0.0))
            p1 = origin.sheet_m_to_ifc_world((0.0, y_span[1], 0.0))
            u_axes.append(ifc.createIfcGridAxis("A", ifc.createIfcPolyline([
                ifc.createIfcCartesianPoint((float(p0[0]), float(p0[1]))),
                ifc.createIfcCartesianPoint((float(p1[0]), float(p1[1]))),
            ]), True))

        if u_axes and v_axes:
            grid_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcGrid", name="Structural Grid")
            ground_idx = int((bim_model or {}).get("ground_index") or 0) if isinstance(bim_model, Mapping) else 0
            ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=storey_for(ground_idx), products=[grid_ent])
            ifcopenshell.api.run("geometry.edit_object_placement", ifc, product=grid_ent, matrix=np.eye(4, dtype=float))
            grid_ent.UAxes = u_axes
            grid_ent.VAxes = v_axes

    # 2. Architectural & Structural Elements from bim_model
    bim_elements = list((bim_model or {}).get("elements") or []) if isinstance(bim_model, Mapping) else []
    for el in bim_elements:
        if not isinstance(el, Mapping):
            continue
        el_type = str(el.get("type") or "").lower()
        kind = str(el.get("kind") or ("covering" if el_type == "covering" else "")).lower()
        is_covering = (el_type == "covering") or (kind == "covering")
        disc = str(el.get("discipline") or ("architectural" if (kind == "wall" or is_covering) else "structural")).lower()
        if disc not in disc_set:
            continue

        fl_idx = int(el.get("floor_index") or 0)
        st_ent = storey_for(fl_idx)
        elev_m = elev_for(fl_idx)
        z_bot = elev_m + float(el.get("z_offset_m") or 0.0)
        ename = str(el.get("name") or el.get("code") or el.get("tag") or el.get("id") or kind)

        if is_covering:
            _emit_covering_element(ifc, body_ctx, st_ent, el, origin, elev_m)
            continue

        if kind == "wall":
            wa = np.asarray(origin.sheet_m_to_ifc_world((float(el.get("x1_m") or 0.0), float(el.get("y1_m") or 0.0), z_bot)), dtype=float)
            wb = np.asarray(origin.sheet_m_to_ifc_world((float(el.get("x2_m") or 0.0), float(el.get("y2_m") or 0.0), z_bot)), dtype=float)
            mat, length_m = _wall_or_beam_basis(wa, wb)
            if length_m < 1e-3:
                continue
            thick_m = max(0.04, float(el.get("thickness_m") or 0.15))
            height_m = max(0.2, float(el.get("height_m") or 3.5))

            wall_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcWall", name=ename)
            ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[wall_ent])
            _assign_shifted_box(ifc, body_ctx, wall_ent, length_m, thick_m, height_m, mat, center_xy=(length_m * 0.5, 0.0))
            _add_pset(ifc, wall_ent, "Pset_WallCommon", {
                "Reference": str(el.get("tag") or ename),
                "IsExternal": "exterior" in str(el.get("material") or ename).lower(),
                "Material": str(el.get("material") or "Masonry"),
            })

            # Openings -> IfcOpeningElement + IfcRelVoidsElement + IfcDoor/IfcWindow + IfcRelFillsElement
            x_dir = mat[:3, 0]
            for oi, op in enumerate(el.get("openings") or []):
                if not isinstance(op, Mapping):
                    continue
                op_kind = str(op.get("kind") or "door").lower()
                op_off = max(0.0, float(op.get("offset_m") or 0.0))
                op_w = max(0.15, min(float(op.get("width_m") or (0.9 if op_kind == "door" else 1.2)), length_m - 0.02))
                raw_sill = op.get("sill_m")
                op_sill = max(0.0, float(raw_sill if raw_sill is not None else (0.0 if op_kind == "door" else 0.9)))
                op_h = max(0.2, min(float(op.get("height_m") or (2.1 if op_kind == "door" else 1.2)), height_m - op_sill))
                cx_along = min(length_m - op_w * 0.5, op_off + op_w * 0.5)

                op_mat = mat.copy()
                op_mat[:3, 3] = wa + x_dir * cx_along + np.array([0.0, 0.0, op_sill], dtype=float)

                op_tag = str(op.get("tag") or f"{'D' if op_kind == 'door' else 'W'}{oi + 1}")
                op_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcOpeningElement", name=f"Opening_{op_tag}")
                _assign_shifted_box(ifc, body_ctx, op_ent, op_w, thick_m + 0.06, op_h, op_mat)

                fill_cls = "IfcWindow" if op_kind == "window" else "IfcDoor"
                fill_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class=fill_cls, name=op_tag)
                fill_ent.OverallWidth = round(op_w, 4)
                fill_ent.OverallHeight = round(op_h, 4)
                ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[fill_ent])
                _assign_shifted_box(ifc, body_ctx, fill_ent, op_w, min(thick_m * 0.5, 0.08), op_h, op_mat)

                _ifc_add_void_and_filling(ifc, wall_ent, op_ent, fill_ent)
                # Re-assert world placement cleanly after feature relations
                ifcopenshell.api.run("geometry.edit_object_placement", ifc, product=op_ent, matrix=op_mat)
                ifcopenshell.api.run("geometry.edit_object_placement", ifc, product=fill_ent, matrix=op_mat)

        elif kind == "slab":
            poly_m = el.get("polygon_m") or []
            if len(poly_m) < 3:
                continue
            pts_ifc = [origin.sheet_m_to_ifc_world((float(pt[0]), float(pt[1]), z_bot)) for pt in poly_m if len(pt) >= 2]
            if len(pts_ifc) < 3:
                continue
            pts_2d = [(float(p[0]), float(p[1])) for p in pts_ifc]
            holes_2d: list[list[tuple[float, float]]] = []
            for raw_h in el.get("holes_m") or []:
                if not isinstance(raw_h, list) or len(raw_h) < 3:
                    continue
                h_pts = [
                    (float(hp[0]), float(hp[1]))
                    for pt in raw_h
                    if len(pt) >= 2 and (hp := origin.sheet_m_to_ifc_world((float(pt[0]), float(pt[1]), z_bot))) is not None
                ]
                if len(h_pts) >= 3:
                    holes_2d.append(h_pts)
            thick_m = max(0.03, float(el.get("thickness_m") or 0.12))
            mat = np.eye(4, dtype=float)
            mat[2, 3] = float(pts_ifc[0][2])

            slab_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcSlab", name=ename)
            try:
                slab_ent.PredefinedType = "FLOOR"
            except Exception:
                pass
            ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[slab_ent])
            _assign_extruded_polygon(ifc, body_ctx, slab_ent, pts_2d, thick_m, mat, holes_2d=holes_2d or None)
            if disc == "structural":
                _attach_structural_rebar_pset(ifc, slab_ent, el, rebar_by_code)

        elif kind == "stair":
            flights = el.get("flights") or []
            landings = el.get("landings") or []
            if not flights:
                x0 = float(el.get("x_m") or 0.0)
                y0 = float(el.get("y_m") or 0.0)
                z0 = float(el.get("z_offset_m") or 0.0)
                run_m = max(0.5, float(el.get("run_m") or 3.0))
                rise_m = max(0.3, float(el.get("rise_m") or 3.5))
                rot_rad = math.radians(float(el.get("rotation_deg") or 0.0))
                flights = [{
                    "x1_m": x0, "y1_m": y0, "z1_m": z0,
                    "x2_m": x0 + run_m * math.cos(rot_rad),
                    "y2_m": y0 + run_m * math.sin(rot_rad),
                    "z2_m": z0 + rise_m,
                    "width_m": float(el.get("width_m") or 1.2),
                    "risers": int(el.get("risers") or 20),
                    "tread_m": float(el.get("tread_m") or 0.28),
                    "riser_m": float(el.get("riser_m") or 0.175),
                }]
            for fi, fl_seg in enumerate(flights):
                if not isinstance(fl_seg, Mapping):
                    continue
                z1 = elev_m + float(fl_seg.get("z1_m") or 0.0)
                z2 = elev_m + float(fl_seg.get("z2_m") or 0.0)
                wa = np.asarray(origin.sheet_m_to_ifc_world((float(fl_seg.get("x1_m") or 0.0), float(fl_seg.get("y1_m") or 0.0), z1)), dtype=float)
                wb = np.asarray(origin.sheet_m_to_ifc_world((float(fl_seg.get("x2_m") or 0.0), float(fl_seg.get("y2_m") or 0.0), z2)), dtype=float)
                mat, horiz_len = _wall_or_beam_basis(wa, wb)
                if horiz_len < 0.2:
                    continue
                width_m = max(0.4, float(fl_seg.get("width_m") or el.get("width_m") or 1.2))
                risers = max(1, int(fl_seg.get("risers") or 10))
                rise_seg = abs(float(wb[2] - wa[2]))
                tread_m = float(fl_seg.get("tread_m") or (horiz_len / max(1, risers - 1)))
                riser_m = float(fl_seg.get("riser_m") or (rise_seg / risers))
                fl_name = f"{ename}_F{fi + 1}" if len(flights) > 1 else ename
                sf_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcStairFlight", name=fl_name)
                try:
                    sf_ent.NumberOfRisers = risers
                    sf_ent.NumberOfTreads = max(1, risers - 1)
                    sf_ent.RiserHeight = round(riser_m, 4)
                    sf_ent.TreadLength = round(tread_m, 4)
                except Exception:
                    pass
                ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[sf_ent])
                _assign_shifted_box(ifc, body_ctx, sf_ent, horiz_len, width_m, max(0.2, rise_seg), mat, center_xy=(horiz_len * 0.5, 0.0))
                _add_pset(ifc, sf_ent, "Pset_StairFlightCommon", {
                    "Reference": str(el.get("tag") or "ST"),
                    "NumberOfRiser": risers,
                    "RiserHeight": round(riser_m, 4),
                    "TreadLength": round(tread_m, 4),
                })
            for li, ln in enumerate(landings):
                if not isinstance(ln, Mapping):
                    continue
                lpoly = ln.get("polygon_m") or []
                if len(lpoly) < 3:
                    continue
                lz_top = elev_m + float(ln.get("z_m") or 0.0)
                lthick = max(0.05, float(ln.get("thickness_m") or 0.15))
                lpts_ifc = [origin.sheet_m_to_ifc_world((float(pt[0]), float(pt[1]), lz_top - lthick)) for pt in lpoly if len(pt) >= 2]
                if len(lpts_ifc) < 3:
                    continue
                lmat = np.eye(4, dtype=float)
                lmat[2, 3] = float(lpts_ifc[0][2])
                ln_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcSlab", name=f"{ename}_Landing{li + 1}")
                try:
                    ln_ent.PredefinedType = "LANDING"
                except Exception:
                    pass
                ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[ln_ent])
                _assign_extruded_polygon(ifc, body_ctx, ln_ent, [(float(p[0]), float(p[1])) for p in lpts_ifc], lthick, lmat)

        elif kind == "roof":
            poly_m = el.get("polygon_m") or []
            if len(poly_m) < 3:
                continue
            pts_ifc = [origin.sheet_m_to_ifc_world((float(pt[0]), float(pt[1]), z_bot)) for pt in poly_m if len(pt) >= 2]
            if len(pts_ifc) < 3:
                continue
            pts_2d = [(float(p[0]), float(p[1])) for p in pts_ifc]
            thick_m = max(0.03, float(el.get("thickness_m") or 0.15))
            slope_deg = float(el.get("slope_deg") or 0.0)
            rstyle = str(el.get("roof_style") or "").strip().lower()
            mat = np.eye(4, dtype=float)
            mat[2, 3] = float(pts_ifc[0][2])

            roof_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcRoof", name=ename)
            try:
                if slope_deg <= 0.5 or rstyle == "flat":
                    roof_ent.PredefinedType = "FLAT_ROOF"
                elif rstyle == "hip":
                    roof_ent.PredefinedType = "HIP_ROOF"
                elif rstyle == "shed":
                    roof_ent.PredefinedType = "SHED_ROOF"
                else:
                    roof_ent.PredefinedType = "GABLE_ROOF"
            except Exception:
                pass
            ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[roof_ent])
            _assign_extruded_polygon(ifc, body_ctx, roof_ent, pts_2d, thick_m, mat)

        elif kind == "landscape":
            poly_m = el.get("polygon_m") or []
            if len(poly_m) < 3:
                continue
            pts_ifc = [origin.sheet_m_to_ifc_world((float(pt[0]), float(pt[1]), z_bot)) for pt in poly_m if len(pt) >= 2]
            if len(pts_ifc) < 3:
                continue
            pts_2d = [(float(p[0]), float(p[1])) for p in pts_ifc]
            thick_m = max(0.02, float(el.get("thickness_m") or 0.12))
            mat = np.eye(4, dtype=float)
            mat[2, 3] = float(pts_ifc[0][2])
            try:
                ls_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcGeographicElement", name=ename)
                ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[ls_ent])
                _assign_extruded_polygon(ifc, body_ctx, ls_ent, pts_2d, thick_m, mat)
            except Exception:
                pass

        elif kind == "column":
            w_xyz = np.asarray(origin.sheet_m_to_ifc_world((float(el.get("x_m") or 0.0), float(el.get("y_m") or 0.0), z_bot)), dtype=float)
            width_m = max(0.08, float(el.get("width_m") or 0.4))
            depth_m = max(0.08, float(el.get("depth_m") or 0.4))
            height_m = max(0.2, float(el.get("height_m") or 3.5))
            rot_deg = float(el.get("rotation_deg") or 0.0)
            rad = math.radians(-rot_deg if origin.y_flip else rot_deg)
            c, s = math.cos(rad), math.sin(rad)
            mat = np.eye(4, dtype=float)
            mat[:3, 0] = [c, s, 0.0]
            mat[:3, 1] = [-s, c, 0.0]
            mat[:3, 3] = w_xyz

            col_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcColumn", name=ename)
            ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[col_ent])
            _assign_shifted_box(ifc, body_ctx, col_ent, width_m, depth_m, height_m, mat)
            _attach_structural_rebar_pset(ifc, col_ent, el, rebar_by_code)

        elif kind in ("beam", "tie_beam"):
            wa = np.asarray(origin.sheet_m_to_ifc_world((float(el.get("x1_m") or 0.0), float(el.get("y1_m") or 0.0), z_bot)), dtype=float)
            wb = np.asarray(origin.sheet_m_to_ifc_world((float(el.get("x2_m") or 0.0), float(el.get("y2_m") or 0.0), z_bot)), dtype=float)
            mat, length_m = _wall_or_beam_basis(wa, wb)
            if length_m < 1e-3:
                continue
            width_m = max(0.08, float(el.get("width_m") or 0.3))
            depth_m = max(0.08, float(el.get("depth_m") or 0.5))

            beam_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcBeam", name=ename)
            try:
                beam_ent.PredefinedType = "BEAM"
            except Exception:
                pass
            if kind == "tie_beam":
                beam_ent.ObjectType = "TIE_BEAM"
            ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[beam_ent])
            _assign_shifted_box(ifc, body_ctx, beam_ent, length_m, width_m, depth_m, mat, center_xy=(length_m * 0.5, 0.0))
            _attach_structural_rebar_pset(ifc, beam_ent, el, rebar_by_code)

        elif kind == "footing":
            w_xyz = np.asarray(origin.sheet_m_to_ifc_world((float(el.get("x_m") or 0.0), float(el.get("y_m") or 0.0), z_bot)), dtype=float)
            width_m = max(0.2, float(el.get("width_m") or 1.5))
            length_m = max(0.2, float(el.get("length_m") or width_m))
            depth_m = max(0.1, float(el.get("depth_m") or 0.5))
            mat = np.eye(4, dtype=float)
            mat[:3, 3] = w_xyz

            ftg_ent = ifcopenshell.api.run("root.create_entity", ifc, ifc_class="IfcFooting", name=ename)
            try:
                ftg_ent.PredefinedType = "PAD_FOOTING"
            except Exception:
                pass
            ifcopenshell.api.run("spatial.assign_container", ifc, relating_structure=st_ent, products=[ftg_ent])
            _assign_shifted_box(ifc, body_ctx, ftg_ent, width_m, length_m, depth_m, mat)
            _attach_structural_rebar_pset(ifc, ftg_ent, el, rebar_by_code)

    # 3. MEP Elements
    if "mep" in disc_set and doc is not None:
        sheet_aligns = (bim_model or {}).get("sheet_alignments") if isinstance(bim_model, Mapping) else None
        _emit_mep_into_ifc(
            ifc,
            body_ctx,
            proj,
            storey_for,
            doc,
            solve_result,
            origin,
            fallback_mpp,
            sheet_alignments=sheet_aligns if isinstance(sheet_aligns, Mapping) else None,
        )

    ifc_bytes = ifc.to_string().encode("utf-8")
    if out_path is not None:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(ifc_bytes)
    return ifc_bytes

