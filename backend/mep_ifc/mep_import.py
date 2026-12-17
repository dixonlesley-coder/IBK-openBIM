"""MEP IFC2x3 / IFC4 / IFC4x3 importer reconstructing an editable pencil MEP graph.

Parses pipe/duct/cable-carrier segments, fittings, terminals, pumps, fans,
tanks, valves, dampers, and electrical distribution boards, maps IFC systems
and predefined types to iSystem's 10 ``ServiceType``s + ``NodeComponent``s +
``ElectricalPanel``s, snaps ports & 3D endpoints within 50 mm, and marks
imported items with pencil metadata (``reviewed: False``).
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.util.element
    import ifcopenshell.util.placement
    import ifcopenshell.util.unit
    import numpy as np
else:
    from .arch_import import _LazyModule

    ifcopenshell = _LazyModule(
        "ifcopenshell",
        submodules=("geom", "util.element", "util.placement", "util.unit"),
        ns=globals(),
        alias="ifcopenshell",
    )
    np = _LazyModule("numpy", ns=globals(), alias="np")

from mep_engine.geometry.building import BuildingLevels, Floor, MountingHeights
from mep_engine.network.network import (
    EdgeKind,
    NetNode,
    NodeComponent,
    NodeRole,
    ServiceType,
    node_elevation,
    run_connection_elevation,
)
from mep_engine.standards.sni import PlumbingFixture
from mep_engine.units import Length

from .arch_import import (
    IfcOriginTransform,
    _by_type_safe,
    _extract_storeys,
    _geom_settings,
    _match_floor_index,
    _placement_matrix_m,
    load_ifc_file,
)

SEGMENT_IFC_CLASSES: tuple[str, ...] = (
    "IfcPipeSegment",
    "IfcDuctSegment",
    "IfcCableCarrierSegment",
    "IfcFlowSegment",
)

EQUIPMENT_TERMINAL_IFC_CLASSES: tuple[str, ...] = (
    "IfcPipeFitting",
    "IfcDuctFitting",
    "IfcFlowFitting",
    "IfcFlowTerminal",
    "IfcSanitaryTerminal",
    "IfcFireSuppressionTerminal",
    "IfcAirTerminal",
    "IfcPump",
    "IfcFan",
    "IfcTank",
    "IfcFlowStorageDevice",
    "IfcFlowMovingDevice",
    "IfcUnitaryEquipment",
    "IfcBoiler",
    "IfcSpaceHeater",
    "IfcValve",
    "IfcDamper",
    "IfcFlowController",
    "IfcFlowMeter",
)

ELECTRICAL_BOARD_CLASSES: tuple[str, ...] = (
    "IfcElectricDistributionBoard",
    "IfcElectricDistributionPoint",
)

_SYSTEM_ENUM_MAP: dict[str, ServiceType] = {
    "DOMESTICCOLDWATER": ServiceType.coldWater,
    "COLDWATER": ServiceType.coldWater,
    "COLD": ServiceType.coldWater,
    "DOMESTICHOTWATER": ServiceType.hotWater,
    "HOTWATER": ServiceType.hotWater,
    "HOT": ServiceType.hotWater,
    "SEWAGE": ServiceType.drainage,
    "DRAINAGE": ServiceType.drainage,
    "WASTEWATER": ServiceType.drainage,
    "SOIL": ServiceType.drainage,
    "SANITARY": ServiceType.drainage,
    "VENTILATION": ServiceType.vent,
    "VENT": ServiceType.vent,
    "RAINWATER": ServiceType.rainwater,
    "STORM": ServiceType.rainwater,
    "STORMWATER": ServiceType.rainwater,
    "SUPPLYAIR": ServiceType.duct,
    "AIRCONDITIONING": ServiceType.duct,
    "RETURNAIR": ServiceType.returnAir,
    "EXHAUSTAIR": ServiceType.exhaust,
    "FIRESUPPRESSION": ServiceType.fireSprinkler,
    "SPRINKLER": ServiceType.fireSprinkler,
    "FIREPROTECTION": ServiceType.fireHydrant,
    "HYDRANT": ServiceType.fireHydrant,
    "STANDPIPE": ServiceType.fireHydrant,
}


def _psets_of(product: Any) -> dict[str, dict[str, Any]]:
    try:
        return dict(ifcopenshell.util.element.get_psets(product) or {})
    except Exception:
        return {}


def _first_isystem_pset(psets: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for pname in ("Pset_iSystem_Hydraulics", "Pset_iSystem_HVAC", "Pset_iSystem_Fire", "Pset_iSystem_Electrical"):
        if isinstance(psets.get(pname), Mapping):
            merged.update(psets[pname])
    return merged


def _system_of_product(product: Any) -> Any | None:
    try:
        systems = ifcopenshell.util.element.get_systems(product)
        if systems:
            return systems[0]
    except Exception:
        pass
    for rel in getattr(product, "HasAssignments", None) or ():
        if rel.is_a("IfcRelAssignsToGroup") and getattr(rel, "RelatingGroup", None):
            grp = rel.RelatingGroup
            if grp.is_a("IfcSystem"):
                return grp
    return None


def _map_service(product: Any, psets: Mapping[str, Mapping[str, Any]], isys: Mapping[str, Any]) -> ServiceType:
    # 1. Exact iSystem Pset tag
    raw_svc = isys.get("ServiceType")
    if isinstance(raw_svc, str):
        for st in ServiceType:
            if st.value == raw_svc or st.name == raw_svc:
                return st

    # 2. IfcDistributionSystem PredefinedType / Name
    sys_ent = _system_of_product(product)
    text_parts: list[str] = []
    if sys_ent is not None:
        pre = getattr(sys_ent, "PredefinedType", None)
        if pre and str(pre) not in ("NOTDEFINED", "USERDEFINED"):
            key = str(pre).upper()
            if key in _SYSTEM_ENUM_MAP:
                if key == "VENTILATION" and product.is_a("IfcDuctSegment"):
                    return ServiceType.duct
                return _SYSTEM_ENUM_MAP[key]
        text_parts.append(str(getattr(sys_ent, "Name", "") or ""))

    text_parts.append(str(getattr(product, "PredefinedType", "") or ""))
    text_parts.append(str(getattr(product, "Name", "") or ""))
    text_parts.append(str(getattr(product, "ObjectType", "") or ""))
    combined = " ".join(text_parts).lower()

    is_duct = product.is_a("IfcDuctSegment") or product.is_a("IfcDuctFitting") or product.is_a("IfcAirTerminal") or product.is_a("IfcFan") or product.is_a("IfcDamper")
    if is_duct:
        if "return" in combined or "ra" in combined.split():
            return ServiceType.returnAir
        if "exhaust" in combined or "ea" in combined.split() or "toilet" in combined:
            return ServiceType.exhaust
        return ServiceType.duct

    if "hydrant" in combined or "standpipe" in combined or "hose" in combined:
        return ServiceType.fireHydrant
    if "sprinkler" in combined or "fire" in combined or product.is_a("IfcFireSuppressionTerminal"):
        return ServiceType.fireSprinkler
    if "hot" in combined or "hw" in combined.split():
        return ServiceType.hotWater
    if "rain" in combined or "storm" in combined:
        return ServiceType.rainwater
    if "vent" in combined and not is_duct:
        return ServiceType.vent
    if "drain" in combined or "sew" in combined or "waste" in combined or "soil" in combined or "sanitary" in combined:
        return ServiceType.drainage
    return ServiceType.coldWater


def _map_component_and_fixture(
    product: Any, service: ServiceType, isys: Mapping[str, Any]
) -> tuple[NodeRole, NodeComponent | None, PlumbingFixture | None]:
    # 1. Exact iSystem Pset metadata
    comp: NodeComponent | None = None
    fix: PlumbingFixture | None = None
    raw_comp = isys.get("Component")
    if isinstance(raw_comp, str):
        for c in NodeComponent:
            if c.value == raw_comp or c.name == raw_comp:
                comp = c
                break
    raw_fix = isys.get("Fixture")
    if isinstance(raw_fix, str):
        for f in PlumbingFixture:
            if f.value == raw_fix or f.name == raw_fix:
                fix = f
                break
    raw_role = isys.get("NodeRole")
    role: NodeRole | None = None
    if isinstance(raw_role, str):
        for r in NodeRole:
            if r.value == raw_role or r.name == raw_role:
                role = r
                break

    if comp is not None or fix is not None:
        inferred_role = role or (comp.role if comp is not None else NodeRole.fixture)
        return inferred_role, comp, fix

    cls_name = product.is_a()
    label = " ".join(
        str(getattr(product, attr, "") or "") for attr in ("PredefinedType", "Name", "ObjectType")
    ).lower()

    if cls_name == "IfcPump":
        comp = NodeComponent.boosterSet if "booster" in label else NodeComponent.pump
        return NodeRole.plant, comp, None
    if cls_name == "IfcFan":
        comp = NodeComponent.exhaustFan if (service == ServiceType.exhaust or "exhaust" in label) else NodeComponent.supplyFan
        return NodeRole.plant, comp, None
    if cls_name in ("IfcTank", "IfcFlowStorageDevice"):
        if "expansion" in label:
            return NodeRole.main, NodeComponent.expansionTank, None
        comp = NodeComponent.groundTank if "ground" in label else NodeComponent.roofTank
        return NodeRole.plant, comp, None
    if cls_name == "IfcBoiler":
        return NodeRole.plant, NodeComponent.waterHeater, None
    if cls_name == "IfcUnitaryEquipment":
        if "ahu" in label:
            return NodeRole.plant, NodeComponent.ahu, None
        if "cassette" in label:
            return NodeRole.plant, NodeComponent.acCassette, None
        if "split" in label:
            return NodeRole.plant, NodeComponent.acSplitWall, None
        return NodeRole.plant, NodeComponent.fcu, None
    if cls_name == "IfcFireSuppressionTerminal":
        if "hydrant" in label:
            return NodeRole.fixture, NodeComponent.hydrantBox, None
        if "hose" in label:
            return NodeRole.fixture, NodeComponent.hoseReel, None
        return NodeRole.fixture, NodeComponent.sprinklerHead, None
    if cls_name == "IfcAirTerminal":
        if service == ServiceType.returnAir or "return" in label:
            return NodeRole.fixture, NodeComponent.returnGrille, None
        if service == ServiceType.exhaust or "exhaust" in label:
            return NodeRole.fixture, NodeComponent.exhaustGrille, None
        if "linear" in label:
            return NodeRole.fixture, NodeComponent.linearDiffuser, None
        return NodeRole.fixture, NodeComponent.supplyDiffuser, None
    if cls_name == "IfcValve":
        if "check" in label:
            return NodeRole.main, NodeComponent.checkValve, None
        if "prv" in label or "reducing" in label:
            return NodeRole.main, NodeComponent.prv, None
        if "balanc" in label:
            return NodeRole.main, NodeComponent.balancingValve, None
        return NodeRole.main, NodeComponent.gateValve, None
    if cls_name == "IfcDamper":
        if "fire" in label:
            return NodeRole.main, NodeComponent.fireDamper, None
        if "motor" in label:
            return NodeRole.main, NodeComponent.motorizedDamper, None
        return NodeRole.main, NodeComponent.volumeDamper, None
    if cls_name == "IfcFlowMeter":
        return NodeRole.main, NodeComponent.waterMeter, None
    if cls_name in ("IfcSanitaryTerminal", "IfcFlowTerminal"):
        if "floor" in label and "drain" in label:
            return NodeRole.fixture, NodeComponent.floorDrain, None
        if "roof" in label and "drain" in label:
            return NodeRole.fixture, NodeComponent.roofDrain, None
        if "cleanout" in label:
            return NodeRole.fixture, NodeComponent.cleanout, None
        if "wc" in label or "closet" in label or "toilet" in label:
            return NodeRole.fixture, None, PlumbingFixture.waterClosetFlushTank
        if "urinal" in label:
            return NodeRole.fixture, None, PlumbingFixture.urinalFlushTank
        if "shower" in label:
            return NodeRole.fixture, None, PlumbingFixture.shower
        if "kitchen" in label:
            return NodeRole.fixture, None, PlumbingFixture.kitchenSink
        return NodeRole.fixture, None, PlumbingFixture.lavatory

    # Fitting
    return role or NodeRole.main, None, None


def _extract_segment_endpoints_world_m(
    product: Any,
    unit_scale: float,
    settings: ifcopenshell.geom.settings,
    isys: Mapping[str, Any],
) -> tuple[np.ndarray, np.ndarray]:
    """Extract 3D centerline endpoints ``(p0_world_m, p1_world_m)`` for a pipe/duct segment."""
    sp_raw = isys.get("StartPointM")
    ep_raw = isys.get("EndPointM")
    if isinstance(sp_raw, str) and isinstance(ep_raw, str):
        try:
            sp = json.loads(sp_raw)
            ep = json.loads(ep_raw)
            if len(sp) == 3 and len(ep) == 3:
                return np.asarray(sp, dtype=float), np.asarray(ep, dtype=float)
        except Exception:
            pass

    mat = _placement_matrix_m(product, unit_scale)
    # Try IfcExtrudedAreaSolid direct centerline
    try:
        rep = getattr(product, "Representation", None)
        if rep is not None:
            for r in rep.Representations or []:
                for item in r.Items or []:
                    if item.is_a("IfcExtrudedAreaSolid"):
                        depth = float(item.Depth) * unit_scale
                        d_ratios = item.ExtrudedDirection.DirectionRatios
                        d_vec = np.asarray([float(d_ratios[0]), float(d_ratios[1]), float(d_ratios[2])], dtype=float)
                        nrm = float(np.linalg.norm(d_vec))
                        if nrm > 1e-9:
                            d_vec = d_vec / nrm
                        pos_loc = np.zeros(3, dtype=float)
                        if item.Position and item.Position.Location:
                            c = item.Position.Location.Coordinates
                            pos_loc = np.asarray([float(c[0]), float(c[1]), float(c[2])], dtype=float) * unit_scale
                        p0_w = (mat @ np.append(pos_loc, 1.0))[:3]
                        p1_w = (mat @ np.append(pos_loc + d_vec * depth, 1.0))[:3]
                        return p0_w, p1_w
    except Exception:
        pass

    # Fallback: tessellate and project along principal axis
    try:
        shape = ifcopenshell.geom.create_shape(settings, product)
        verts = np.asarray(shape.geometry.verts, dtype=float).reshape(-1, 3)
        if verts.shape[0] >= 2:
            center = verts.mean(axis=0)
            centered = verts - center
            cov = np.cov(centered.T)
            eigvals, eigvecs = np.linalg.eigh(cov)
            axis = eigvecs[:, int(np.argmax(eigvals))]
            proj = centered @ axis
            p0_w = center + axis * float(proj.min())
            p1_w = center + axis * float(proj.max())
            return p0_w, p1_w
    except Exception:
        pass

    p0_w = mat[:3, 3]
    p1_w = p0_w + mat[:3, 2] * 1.0
    return p0_w, p1_w


def _extract_point_world_m(
    product: Any,
    unit_scale: float,
    settings: ifcopenshell.geom.settings,
    isys: Mapping[str, Any],
) -> np.ndarray:
    pt_raw = isys.get("PointM")
    if isinstance(pt_raw, str):
        try:
            pt = json.loads(pt_raw)
            if len(pt) == 3:
                return np.asarray(pt, dtype=float)
        except Exception:
            pass
    mat = _placement_matrix_m(product, unit_scale)
    if getattr(product, "Representation", None) is not None:
        try:
            shape = ifcopenshell.geom.create_shape(settings, product)
            verts = np.asarray(shape.geometry.verts, dtype=float).reshape(-1, 3)
            if verts.size:
                return verts.mean(axis=0)
        except Exception:
            pass
    return mat[:3, 3].copy()


def _infer_origin_from_mep_ifc(
    ifc: ifcopenshell.file,
    unit_scale: float,
    default_mpp: float,
) -> IfcOriginTransform:
    """Read Pset_iSystem_Project if present, else infer origin from IfcSite/IfcBuilding."""
    for proj in _by_type_safe(ifc, "IfcProject"):
        psets = _psets_of(proj)
        pp = psets.get("Pset_iSystem_Project")
        if isinstance(pp, Mapping):
            raw_json = pp.get("OriginTransformJson")
            if isinstance(raw_json, str):
                try:
                    return IfcOriginTransform.from_dict(json.loads(raw_json))
                except Exception:
                    pass
            return IfcOriginTransform(
                unit_scale=unit_scale,
                ox_m=float(pp.get("OriginOxM") or 0.0),
                oy_top_m=float(pp.get("OriginOyTopM") or 0.0),
                oz_m=float(pp.get("OriginOzM") or 0.0),
                y_flip=bool(pp.get("YFlip", True)),
                default_mpp=float(pp.get("DefaultMetersPerPixel") or default_mpp),
            )

    bldg = next(iter(_by_type_safe(ifc, "IfcBuilding")), None)
    site = next(iter(_by_type_safe(ifc, "IfcSite")), None)
    ref_mat = _placement_matrix_m(bldg or site, unit_scale)
    rot_3x3 = tuple(tuple(float(ref_mat[i, j]) for j in range(3)) for i in range(3))
    _, ground_idx, storey_meta = _extract_storeys(ifc, unit_scale)
    oz_m = float(storey_meta[ground_idx]["elevation_m"]) if storey_meta else float(ref_mat[2, 3])
    return IfcOriginTransform(
        unit_scale=unit_scale,
        ox_m=float(ref_mat[0, 3]),
        oy_top_m=float(ref_mat[1, 3]),
        oz_m=oz_m,
        y_flip=True,
        default_mpp=default_mpp,
        rotation_3x3=rot_3x3,
    )


def _port_connectivity_map(ifc: ifcopenshell.file) -> dict[int, set[int]]:
    """Build element_id -> set of port-connected element_ids from IfcRelConnectsPorts."""
    port_owner: dict[int, int] = {}
    for rel in _by_type_safe(ifc, "IfcRelNests"):
        owner = getattr(rel, "RelatingObject", None)
        if owner is None:
            continue
        for obj in getattr(rel, "RelatedObjects", None) or ():
            if obj.is_a("IfcPort"):
                port_owner[obj.id()] = owner.id()
    for rel in _by_type_safe(ifc, "IfcRelConnectsPortToElement"):
        p = getattr(rel, "RelatingPort", None)
        el = getattr(rel, "RelatedElement", None)
        if p is not None and el is not None:
            port_owner[p.id()] = el.id()

    adj: dict[int, set[int]] = {}
    for rel in _by_type_safe(ifc, "IfcRelConnectsPorts"):
        p1 = getattr(rel, "RelatingPort", None)
        p2 = getattr(rel, "RelatedPort", None)
        if p1 is None or p2 is None:
            continue
        e1 = port_owner.get(p1.id())
        e2 = port_owner.get(p2.id())
        if e1 is not None and e2 is not None and e1 != e2:
            adj.setdefault(e1, set()).add(e2)
            adj.setdefault(e2, set()).add(e1)
    return adj


def _floor_and_z_offset(
    z_m: float,
    role: NodeRole,
    component: NodeComponent | None,
    fixture: PlumbingFixture | None,
    building: BuildingLevels,
    mounting: MountingHeights,
    *,
    hinted_floor: int | None = None,
    is_run_end: bool = False,
) -> tuple[int, float]:
    """Decompose absolute SI elevation ``z_m`` into ``(floor_index, z_offset_m)``."""
    n_floors = building.level_count
    if n_floors <= 0:
        return 0, round(z_m, 4)

    if hinted_floor is not None and 0 <= hinted_floor < n_floors:
        fl_idx = hinted_floor
    else:
        fl_idx = 0
        best_dist = float("inf")
        for i in range(n_floors):
            e0 = building.elevation_of(i).meters
            h = building.floor_height_of(i).meters
            if e0 - 0.15 <= z_m <= e0 + h + 0.05:
                fl_idx = i
                break
            d = abs(z_m - (e0 + h * 0.5))
            if d < best_dist:
                best_dist = d
                fl_idx = i

    temp = NetNode(
        id="_tmp",
        sheet_id="_s",
        x=0.0,
        y=0.0,
        floor_index=fl_idx,
        role=role,
        component=component,
        fixture=fixture,
    )
    base_z = (
        run_connection_elevation(temp, building, mounting).meters
        if is_run_end
        else node_elevation(temp, building, mounting).meters
    )
    z_off = round(z_m - base_z, 4)
    if abs(z_off) < 1e-4:
        z_off = 0.0
    return fl_idx, z_off


@dataclass
class MepImportResult:
    """Reconstructed editable pencil MEP graph from an IFC file."""

    mechx: dict[str, Any]
    origin_transform: IfcOriginTransform
    nodes_imported: int = 0
    edges_imported: int = 0
    panels_imported: int = 0
    systems_detected: list[str] = field(default_factory=list)


def import_mep_ifc(
    ifc_source: str | Path | bytes | ifcopenshell.file,
    *,
    existing_mechx: Mapping[str, Any] | None = None,
    origin_transform: IfcOriginTransform | Mapping[str, Any] | None = None,
    default_meters_per_pixel: float = 0.02,
    snap_tolerance_m: float = 0.05,
    merge: bool = True,
    default_sheet_id: str | None = None,
    preserve_imported_sizes: bool = False,
) -> MepImportResult:
    """Import an MEP IFC file into a pencil iSystem ``mechx`` graph (``reviewed: False``)."""
    ifc = load_ifc_file(ifc_source)
    unit_scale = float(ifcopenshell.util.unit.calculate_unit_scale(ifc) or 1.0)
    settings = _geom_settings()

    base = json.loads(json.dumps(existing_mechx)) if isinstance(existing_mechx, Mapping) else {}
    proj = dict(base.get("project") or {})

    # Resolve origin transform (existing arch import wins -> else IFC Pset_iSystem_Project -> else Site/Building)
    if isinstance(origin_transform, IfcOriginTransform):
        origin = origin_transform
    elif isinstance(origin_transform, Mapping):
        origin = IfcOriginTransform.from_dict(origin_transform)
    elif isinstance(proj.get("ifc_origin_transform"), Mapping):
        origin = IfcOriginTransform.from_dict(proj["ifc_origin_transform"])
    else:
        origin = _infer_origin_from_mep_ifc(ifc, unit_scale, default_meters_per_pixel)

    # Resolve floors / BuildingLevels
    if not proj.get("floors"):
        floors_json, ground_idx, storey_meta = _extract_storeys(ifc, unit_scale)
        for s in storey_meta:
            s["elevation_m"] = round(float(s["elevation_m"]) - origin.oz_m, 6)
        proj["floors"] = floors_json
        proj["ground_index"] = ground_idx
    else:
        floors_json = list(proj["floors"])
        ground_idx = int(proj.get("ground_index") or 0)
        storey_meta = []
        running_z = 0.0
        b_tmp = BuildingLevels([Floor(f["name"], Length(float(f["height_m"]))) for f in floors_json], ground_index=ground_idx)
        for i, f in enumerate(floors_json):
            storey_meta.append(
                {
                    "index": i,
                    "ifc_id": None,
                    "name": f["name"],
                    "elevation_m": b_tmp.elevation_of(i).meters,
                    "height_m": float(f["height_m"]),
                }
            )
    # Also map IFC storey entities in this file to floor indices by elevation
    ifc_storey_map: dict[int, int] = {}
    building = BuildingLevels([Floor(str(f["name"]), Length(float(f["height_m"]))) for f in floors_json], ground_index=ground_idx)
    mounting = MountingHeights(
        ceiling_drop=Length(float(proj.get("ceilingDropM") or 0.3)),
        fixture_height=Length(float(proj.get("fixtureHeightM") or 1.1)),
    )
    for st in _by_type_safe(ifc, "IfcBuildingStorey"):
        elev_rel = (float(getattr(st, "Elevation", 0.0) or 0.0) * unit_scale) - origin.oz_m
        best_i = 0
        best_d = float("inf")
        for i in range(building.level_count):
            d = abs(elev_rel - building.elevation_of(i).meters)
            if d < best_d:
                best_d = d
                best_i = i
        ifc_storey_map[st.id()] = best_i

    # Resolve sheets & calibrations
    sheets = list(base.get("sheets") or [])
    sheet_floors = dict(base.get("sheetFloors") or {})
    calibrations = dict(proj.get("calibrations") or {})

    # Check Pset_iSystem_Project for saved calibrations/sheetFloors
    for ifc_proj in _by_type_safe(ifc, "IfcProject"):
        pp = _psets_of(ifc_proj).get("Pset_iSystem_Project")
        if isinstance(pp, Mapping):
            try:
                cals_raw = json.loads(pp.get("CalibrationsJson") or "{}")
                for k, v in cals_raw.items():
                    calibrations.setdefault(str(k), float(v))
                sf_raw = json.loads(pp.get("SheetFloorsJson") or "{}")
                for k, v in sf_raw.items():
                    sheet_floors.setdefault(str(k), int(v))
            except Exception:
                pass

    if not sheets:
        for i, fl in enumerate(floors_json):
            sid = default_sheet_id or f"ifc_storey_{i}.pdf"
            sheets.append(
                {
                    "id": sid,
                    "name": fl["name"],
                    "pdfPath": None,
                    "pageIndex": 0,
                    "w": origin.sheet_w_px,
                    "h": origin.sheet_h_px,
                }
            )
            sheet_floors.setdefault(sid, i)
            calibrations.setdefault(sid, origin.default_mpp)
            if default_sheet_id:
                break

    floor_to_sheet: dict[int, str] = {}
    for sid, fl in sheet_floors.items():
        floor_to_sheet.setdefault(int(fl), sid)
    fallback_sid = default_sheet_id or sheets[0]["id"]
    fallback_mpp = origin.default_mpp if origin.default_mpp > 0 else 0.02

    def sheet_for_floor(fl_idx: int, explicit_sid: str | None = None) -> tuple[str, float]:
        if explicit_sid and explicit_sid in calibrations:
            return explicit_sid, float(calibrations[explicit_sid])
        sid = explicit_sid or floor_to_sheet.get(fl_idx) or fallback_sid
        mpp = float(calibrations.get(sid) or fallback_mpp)
        calibrations.setdefault(sid, mpp)
        return sid, mpp

    # Port adjacency for connectivity
    port_adj = _port_connectivity_map(ifc)

    # Spatial snap buckets per (service_group, cell)
    tol = max(0.005, float(snap_tolerance_m))
    existing_net = base.get("network") or {}
    nodes_map: dict[str, dict[str, Any]] = {}
    edges_map: dict[str, dict[str, Any]] = {}
    if merge:
        for n in existing_net.get("nodes") or []:
            nodes_map[str(n["id"])] = dict(n)
        for e in existing_net.get("edges") or []:
            edges_map[str(e["id"])] = dict(e)

    # Track 3D points of newly created nodes for proximity snapping
    node_coords: dict[str, tuple[np.ndarray, ServiceType]] = {}
    spatial_buckets: dict[tuple[str, int, int, int], list[str]] = {}
    ifc_elem_node: dict[int, str] = {}
    imported_node_ids: list[str] = []
    imported_edge_ids: list[str] = []
    imported_panel_ids: list[str] = []
    systems_seen: set[str] = set()
    seq_n = len(nodes_map) + 1
    seq_e = len(edges_map) + 1

    def _register_node_coord(nid: str, pt_s: np.ndarray, svc: ServiceType) -> None:
        node_coords[nid] = (pt_s, svc)
        cx, cy, cz = int(math.floor(pt_s[0] / tol)), int(math.floor(pt_s[1] / tol)), int(math.floor(pt_s[2] / tol))
        spatial_buckets.setdefault((svc.value, cx, cy, cz), []).append(nid)

    def _find_snap_node(pt_s: np.ndarray, svc: ServiceType, connected_eids: set[int]) -> str | None:
        # 1. Port-connected node entity (equipment/fitting)
        for ceid in connected_eids:
            if ceid in ifc_elem_node:
                cand_nid = ifc_elem_node[ceid]
                c_pt, _ = node_coords.get(cand_nid, (None, None))
                if c_pt is None or float(np.linalg.norm(c_pt - pt_s)) <= max(tol * 4.0, 0.25):
                    return cand_nid
        # 2. 3D endpoint proximity snap within snap_tolerance_m (50mm default)
        cx, cy, cz = int(math.floor(pt_s[0] / tol)), int(math.floor(pt_s[1] / tol)), int(math.floor(pt_s[2] / tol))
        best_nid: str | None = None
        best_d = tol
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for nid in spatial_buckets.get((svc.value, cx + dx, cy + dy, cz + dz), ()):
                        c_pt, _ = node_coords[nid]
                        d = float(np.linalg.norm(c_pt - pt_s))
                        if d <= best_d:
                            best_d = d
                            best_nid = nid
        return best_nid

    def _create_node(
        *,
        preferred_id: str | None,
        pt_s: np.ndarray,
        svc: ServiceType,
        role: NodeRole,
        comp: NodeComponent | None,
        fix: PlumbingFixture | None,
        hinted_floor: int | None,
        explicit_sid: str | None,
        is_run_end: bool,
        guid: str | None,
        isys: Mapping[str, Any],
    ) -> str:
        nonlocal seq_n
        nid = preferred_id if (preferred_id and preferred_id not in nodes_map) else f"ifc_n_{seq_n}"
        while nid in nodes_map:
            seq_n += 1
            nid = f"ifc_n_{seq_n}"
        seq_n += 1

        if isys.get("FloorIndex") is not None and isys.get("ZOffsetM") is not None:
            fl_idx = max(0, min(int(isys["FloorIndex"]), max(0, building.level_count - 1)))
            z_off = float(isys["ZOffsetM"])
            if abs(z_off) < 1e-4:
                z_off = 0.0
        elif (
            svc == ServiceType.vent
            and building.level_count > 1
            and abs(float(pt_s[2]) - building.roof_elevation.meters) < 1e-2
        ):
            fl_idx = building.level_count - 1
            z_off = 0.0
        else:
            fl_idx, z_off = _floor_and_z_offset(
                float(pt_s[2]),
                role,
                comp,
                fix,
                building,
                mounting,
                hinted_floor=hinted_floor,
                is_run_end=is_run_end,
            )
        sid, mpp = sheet_for_floor(fl_idx, explicit_sid)
        n_dict: dict[str, Any] = {
            "id": nid,
            "sheetId": sid,
            "x": round(float(pt_s[0]) / mpp, 4),
            "y": round(float(pt_s[1]) / mpp, 4),
            "floor": fl_idx,
            "role": role.name,
            "reviewed": False,
        }
        if guid:
            n_dict["ifcGuid"] = guid
        if abs(z_off) >= 1e-4:
            n_dict["z_offset_m"] = z_off
        if comp is not None:
            n_dict["component"] = comp.name
        if fix is not None:
            n_dict["fixture"] = fix.name
        if isys.get("TankCapacityLitres") is not None:
            n_dict["tank_capacity_litres"] = float(isys["TankCapacityLitres"])
        if isys.get("AirflowLps") is not None and comp in (
            NodeComponent.supplyDiffuser,
            NodeComponent.returnGrille,
            NodeComponent.exhaustGrille,
            NodeComponent.linearDiffuser,
            NodeComponent.ahu,
            NodeComponent.fcu,
            NodeComponent.supplyFan,
            NodeComponent.exhaustFan,
        ):
            n_dict["airflow_lps"] = float(isys["AirflowLps"])
        if isys.get("ElectricalLoadW") is not None:
            n_dict["electrical_load_w"] = float(isys["ElectricalLoadW"])

        nodes_map[nid] = n_dict
        imported_node_ids.append(nid)
        _register_node_coord(nid, pt_s, svc)
        return nid

    # Step 1: Import equipment, terminals, valves, dampers, and explicit fittings first
    seen_ifc_ids: set[int] = set()
    for cls_name in EQUIPMENT_TERMINAL_IFC_CLASSES:
        for prod in _by_type_safe(ifc, cls_name):
            if prod.id() in seen_ifc_ids:
                continue
            seen_ifc_ids.add(prod.id())
            psets = _psets_of(prod)
            isys = _first_isystem_pset(psets)
            svc = _map_service(prod, psets, isys)
            systems_seen.add(svc.value)
            role, comp, fix = _map_component_and_fixture(prod, svc, isys)

            # Skip bare non-component fittings here unless they carry explicit NodeId or are ports target
            w_pt = _extract_point_world_m(prod, unit_scale, settings, isys)
            s_pt = np.asarray(origin.ifc_world_to_sheet_m(w_pt), dtype=float)
            hinted_fl = _match_floor_index(prod, float(w_pt[2]), storey_meta, ifc_storey_map) if storey_meta else None
            pref_id = str(isys["NodeId"]) if isinstance(isys.get("NodeId"), str) else None
            explicit_sid = str(isys["SheetId"]) if isinstance(isys.get("SheetId"), str) else None

            nid = _create_node(
                preferred_id=pref_id,
                pt_s=s_pt,
                svc=svc,
                role=role,
                comp=comp,
                fix=fix,
                hinted_floor=hinted_fl,
                explicit_sid=explicit_sid,
                is_run_end=(role == NodeRole.main),
                guid=getattr(prod, "GlobalId", None),
                isys=isys,
            )
            ifc_elem_node[prod.id()] = nid

    # Step 2: Import segments (IfcPipeSegment, IfcDuctSegment, IfcCableCarrierSegment, IfcFlowSegment)
    for cls_name in SEGMENT_IFC_CLASSES:
        for seg in _by_type_safe(ifc, cls_name):
            if seg.id() in seen_ifc_ids:
                continue
            seen_ifc_ids.add(seg.id())
            psets = _psets_of(seg)
            isys = _first_isystem_pset(psets)
            svc = _map_service(seg, psets, isys)
            systems_seen.add(svc.value)

            w0, w1 = _extract_segment_endpoints_world_m(seg, unit_scale, settings, isys)
            s0 = np.asarray(origin.ifc_world_to_sheet_m(w0), dtype=float)
            s1 = np.asarray(origin.ifc_world_to_sheet_m(w1), dtype=float)
            if float(np.linalg.norm(s1 - s0)) < 1e-4:
                continue

            connected_eids = port_adj.get(seg.id(), set())
            pref_from = str(isys["FromNodeId"]) if isinstance(isys.get("FromNodeId"), str) else None
            pref_to = str(isys["ToNodeId"]) if isinstance(isys.get("ToNodeId"), str) else None
            explicit_sid = str(isys["SheetId"]) if isinstance(isys.get("SheetId"), str) else None

            def _resolve_end(pt_s: np.ndarray, w_pt: np.ndarray, pref_id: str | None) -> str:
                if pref_id and pref_id in nodes_map:
                    return pref_id
                snap = _find_snap_node(pt_s, svc, connected_eids)
                if snap is not None:
                    return snap
                h_fl = _match_floor_index(seg, float(w_pt[2]), storey_meta, ifc_storey_map) if storey_meta else None
                return _create_node(
                    preferred_id=pref_id,
                    pt_s=pt_s,
                    svc=svc,
                    role=NodeRole.main,
                    comp=None,
                    fix=None,
                    hinted_floor=h_fl,
                    explicit_sid=explicit_sid,
                    is_run_end=(isys.get("EdgeKind") != "riser"),
                    guid=None,
                    isys={},
                )

            nid_a = _resolve_end(s0, w0, pref_from)
            nid_b = _resolve_end(s1, w1, pref_to)
            if nid_a == nid_b:
                continue

            # Determine run vs riser
            horiz = math.hypot(float(s1[0] - s0[0]), float(s1[1] - s0[1]))
            dz = abs(float(s1[2] - s0[2]))
            fl_a = int(nodes_map[nid_a]["floor"])
            fl_b = int(nodes_map[nid_b]["floor"])
            raw_kind = isys.get("EdgeKind")
            if raw_kind in (EdgeKind.run.value, EdgeKind.riser.value):
                kind = EdgeKind(raw_kind)
            elif horiz < 0.05 and dz >= 0.05 or (fl_a != fl_b and dz > 2.0 * max(horiz, 0.01)):
                kind = EdgeKind.riser
            else:
                kind = EdgeKind.run

            pref_eid = str(isys["EdgeId"]) if isinstance(isys.get("EdgeId"), str) else None
            eid = pref_eid if (pref_eid and pref_eid not in edges_map) else f"ifc_e_{seq_e}"
            while eid in edges_map:
                seq_e += 1
                eid = f"ifc_e_{seq_e}"
            seq_e += 1

            e_dict: dict[str, Any] = {
                "id": eid,
                "from": nid_a,
                "to": nid_b,
                "service": svc.name,
                "kind": kind.name,
                "reviewed": False,
            }
            if getattr(seg, "GlobalId", None):
                e_dict["ifcGuid"] = seg.GlobalId
            if preserve_imported_sizes and isys.get("NominalDiameterMm"):
                try:
                    e_dict["size_override_mm"] = float(isys["NominalDiameterMm"])
                except (TypeError, ValueError):
                    pass
            edges_map[eid] = e_dict
            imported_edge_ids.append(eid)

    # Step 3: Import Electrical Distribution Boards -> electrical.panels
    elec = json.loads(json.dumps(base.get("electrical") or {"panels": []}))
    panels_list = list(elec.get("panels") or []) if merge else []
    existing_panel_ids = {str(p.get("id")) for p in panels_list if isinstance(p, Mapping)}

    for cls_name in ELECTRICAL_BOARD_CLASSES:
        for board in _by_type_safe(ifc, cls_name):
            psets = _psets_of(board)
            isys = _first_isystem_pset(psets)
            w_pt = _extract_point_world_m(board, unit_scale, settings, isys)
            s_pt = np.asarray(origin.ifc_world_to_sheet_m(w_pt), dtype=float)
            fl_idx = int(isys["FloorIndex"]) if isys.get("FloorIndex") is not None else (
                _match_floor_index(board, float(w_pt[2]), storey_meta, ifc_storey_map) if storey_meta else 0
            )
            explicit_sid = str(isys["SheetId"]) if isinstance(isys.get("SheetId"), str) else None
            _, mpp = sheet_for_floor(fl_idx, explicit_sid)

            pid = str(isys.get("PanelId") or f"ifc_panel_{board.id()}")
            while pid in existing_panel_ids:
                pid = f"{pid}_{board.id()}"
            existing_panel_ids.add(pid)
            pname = str(isys.get("PanelName") or getattr(board, "Name", None) or pid)
            sys_phase = str(isys.get("SystemPhase") or "threePhase")
            if sys_phase not in ("singlePhase", "threePhase"):
                sys_phase = "threePhase"
            voltage = float(isys.get("VoltageV") or (400.0 if sys_phase == "threePhase" else 230.0))

            p_dict: dict[str, Any] = {
                "id": pid,
                "name": pname,
                "tag": isys.get("PanelTag"),
                "system": sys_phase,
                "voltage": voltage,
                "x": round(float(s_pt[0]) / mpp, 4),
                "y": round(float(s_pt[1]) / mpp, 4),
                "floorIndex": fl_idx,
                "circuits": [],
                "reviewed": False,
            }
            if getattr(board, "GlobalId", None):
                p_dict["ifcGuid"] = board.GlobalId
            panels_list.append(p_dict)
            imported_panel_ids.append(pid)

    elec["panels"] = panels_list
    proj["ifc_origin_transform"] = origin.to_dict()
    proj["calibrations"] = calibrations
    if not proj.get("name"):
        ifc_proj = next(iter(_by_type_safe(ifc, "IfcProject")), None)
        proj["name"] = str(getattr(ifc_proj, "Name", None) or "Imported MEP IFC")

    mechx = {
        "version": int(base.get("version") or 2),
        "project": proj,
        "sheets": sheets,
        "viewports": dict(base.get("viewports") or {}),
        "sheetFloors": sheet_floors,
        "settings": dict(base.get("settings") or {}),
        "measurements": list(base.get("measurements") or []),
        "tanks": list(base.get("tanks") or []),
        "rooms": list(base.get("rooms") or []),
        "referenceLines": list(base.get("referenceLines") or []),
        "gridLines": list(base.get("gridLines") or []),
        "electrical": elec,
        "network": {"nodes": list(nodes_map.values()), "edges": list(edges_map.values())},
        "ifcImportMeta": {
            "reviewed": False,
            "importedNodeIds": imported_node_ids,
            "importedEdgeIds": imported_edge_ids,
            "importedPanelIds": imported_panel_ids,
        },
    }

    return MepImportResult(
        mechx=mechx,
        origin_transform=origin,
        nodes_imported=len(imported_node_ids),
        edges_imported=len(imported_edge_ids),
        panels_imported=len(imported_panel_ids),
        systems_detected=sorted(systems_seen),
    )
