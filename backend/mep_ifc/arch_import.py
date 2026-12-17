"""Architectural IFC2x3 / IFC4 / IFC4x3 importer & coordinate/unit normalizer.

Normalizes every imported IFC model to SI meters relative to the building/site
placement and persists ``ifc_origin_transform`` so exported MEP IFC4 models
align back onto the architect's IFC to the millimeter.
"""
from __future__ import annotations

import math
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.util.element
    import ifcopenshell.util.placement
    import ifcopenshell.util.unit
    import numpy as np
    import trimesh
else:
    class _LazyModule:
        __slots__ = ("_name", "_submodules", "_ns", "_alias", "_mod")

        def __init__(
            self,
            name: str,
            *,
            submodules: tuple[str, ...] = (),
            ns: dict[str, Any] | None = None,
            alias: str | None = None,
        ) -> None:
            object.__setattr__(self, "_name", name)
            object.__setattr__(self, "_submodules", submodules)
            object.__setattr__(self, "_ns", ns)
            object.__setattr__(self, "_alias", alias)
            object.__setattr__(self, "_mod", None)

        def _load(self):
            mod = object.__getattribute__(self, "_mod")
            if mod is None:
                import importlib

                mod = importlib.import_module(object.__getattribute__(self, "_name"))
                for sub in object.__getattribute__(self, "_submodules"):
                    importlib.import_module(f"{mod.__name__}.{sub}")
                object.__setattr__(self, "_mod", mod)
                ns = object.__getattribute__(self, "_ns")
                alias = object.__getattribute__(self, "_alias")
                if ns is not None and alias and ns.get(alias) is self:
                    ns[alias] = mod
            return mod

        def __getattr__(self, attr: str) -> Any:
            return getattr(self._load(), attr)

        def __setattr__(self, attr: str, value: Any) -> None:
            setattr(self._load(), attr, value)

    ifcopenshell = _LazyModule(
        "ifcopenshell",
        submodules=("geom", "util.element", "util.placement", "util.unit"),
        ns=globals(),
        alias="ifcopenshell",
    )
    np = _LazyModule("numpy", ns=globals(), alias="np")
    trimesh = _LazyModule("trimesh", ns=globals(), alias="trimesh")

from mep_engine.geometry.building import BuildingLevels, Floor
from mep_engine.geometry.structural_grid import GridFamily, canonical_grid_label
from mep_engine.network.network import ServiceType
from mep_engine.standards.ventilation import RoomType
from mep_engine.units import Length

STRUCTURAL_IFC_CLASSES: tuple[str, ...] = (
    "IfcBeam",
    "IfcColumn",
    "IfcSlab",
    "IfcWall",
    "IfcWallStandardCase",
    "IfcFooting",
    "IfcCurtainWall",
    "IfcMember",
    "IfcStair",
    "IfcRamp",
)

ARCH_MESH_CLASSES: tuple[str, ...] = (
    *STRUCTURAL_IFC_CLASSES,
    "IfcRoof",
    "IfcDoor",
    "IfcWindow",
    "IfcCovering",
    "IfcRailing",
    "IfcPlate",
)

_ROOM_TYPE_HINTS: tuple[tuple[tuple[str, ...], RoomType], ...] = (
    (("toilet", "wc", "restroom", "lavatory", "kamar mandi", "km/wc", "km"), RoomType.toilet),
    (("commercial kitchen", "dapur komersial", "kitchen", "pantry", "dapur"), RoomType.commercialKitchen),
    (("server", "data center", "mdf", "idf", "panel room"), RoomType.serverRoom),
    (("corridor", "hallway", "koridor", "lorong"), RoomType.corridor),
    (("lobby", "foyer", "reception", "lobi"), RoomType.lobby),
    (("meeting", "conference", "rapat", "boardroom"), RoomType.meetingRoom),
    (("classroom", "kelas", "lecture"), RoomType.classroom),
    (("restaurant", "dining", "cafe", "kantin"), RoomType.restaurant),
    (("retail", "shop", "store", "toko"), RoomType.retail),
    (("lab", "laboratory"), RoomType.laboratory),
    (("ward", "patient", "icu", "rawat"), RoomType.hospitalWard),
    (("bedroom", "bed", "kamar tidur"), RoomType.bedroom),
    (("living", "lounge", "ruang tamu", "keluarga"), RoomType.livingRoom),
    (("storage", "warehouse", "gudang", "janitor"), RoomType.corridor),
    (("office", "kantor", "workstation", "workspace"), RoomType.office),
)


# ── Shared pipe/duct outer dimension helpers ─────────────────────────────────

# Approximate ISO/SNI nominal -> outer diameter (mm) for PVC/PPR/steel pipes.
_PIPE_OD_MM: dict[int, float] = {
    15: 21.3,
    20: 26.7,
    25: 33.4,
    32: 42.2,
    40: 48.3,
    50: 60.3,
    65: 73.0,
    80: 88.9,
    100: 114.3,
    125: 141.3,
    150: 168.3,
    200: 219.1,
    250: 273.0,
    300: 323.9,
    350: 355.6,
    400: 406.4,
}


def outer_diameter_mm(nominal_mm: float, service: ServiceType | str | None = None) -> float:
    """Return physical outer diameter in mm for a pipe/duct nominal bore."""
    dn = float(nominal_mm)
    if dn <= 0.0:
        return 25.0
    svc_name = service.value if isinstance(service, ServiceType) else str(service or "")
    if svc_name in ("duct", "returnAir", "exhaust"):
        # Sheet-metal / PU duct nominal bore is already outer or +2mm wall.
        return dn
    dn_int = int(round(dn))
    if dn_int in _PIPE_OD_MM:
        return _PIPE_OD_MM[dn_int]
    # Standard ~10-15% wall allowance interpolation
    return round(dn * 1.12 + 4.0, 2)


# ── IFC loading & coordinate/unit normalization ──────────────────────────────


def load_ifc_file(source: str | Path | bytes | ifcopenshell.file) -> ifcopenshell.file:
    """Open an IFC2x3 / IFC4 / IFC4x3 file from path, bytes, or existing handle."""
    if isinstance(source, ifcopenshell.file):
        return source
    if isinstance(source, (bytes, bytearray)):
        text = bytes(source).decode("utf-8", errors="replace")
        try:
            return ifcopenshell.file.from_string(text)
        except Exception:
            with tempfile.NamedTemporaryFile(suffix=".ifc", delete=True) as tmp:
                tmp.write(bytes(source))
                tmp.flush()
                return ifcopenshell.open(tmp.name)
    return ifcopenshell.open(str(source))


def _by_type_safe(ifc: ifcopenshell.file, cls_name: str) -> list[Any]:
    """Query ``ifc.by_type(cls_name)`` without failing if cls_name is absent in schema."""
    try:
        return list(ifc.by_type(cls_name))
    except RuntimeError:
        return []


@dataclass(frozen=True)
class IfcOriginTransform:
    """Affine mapping between IFC world SI meters and OpenTakeoff sheet-SI meters.

    Sheet-SI meters frame:
      - ``x_m``: right on 2D plan sheet (``node.x * mpp``)
      - ``y_m``: down on 2D plan sheet (``node.y * mpp``) -> Three.js ``+Z``
      - ``z_m``: elevation up from ground datum (``node_elevation().meters``) -> Three.js ``+Y``

    Mapping from IFC world meters ``p_w``:
      1. Undo building rotation: ``p_rot = R^T @ p_w`` (where ``R`` is 3x3 rotation of
         IfcBuilding/IfcSite placement; identity for axis-aligned models).
      2. Translate & Y-flip:
         ``x_m = p_rot[0] - ox_m``
         ``y_m = (oy_top_m - p_rot[1]) if y_flip else (p_rot[1] - oy_top_m)``
         ``z_m = p_rot[2] - oz_m``
    """

    unit_scale: float = 1.0
    ox_m: float = 0.0
    oy_top_m: float = 0.0
    oz_m: float = 0.0
    y_flip: bool = True
    default_mpp: float = 0.02
    sheet_w_px: float = 1684.0
    sheet_h_px: float = 1190.0
    rotation_3x3: tuple[tuple[float, float, float], ...] = (
        (1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
        (0.0, 0.0, 1.0),
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "unit_scale": float(self.unit_scale),
            "ox_m": float(self.ox_m),
            "oy_top_m": float(self.oy_top_m),
            "oz_m": float(self.oz_m),
            "y_flip": bool(self.y_flip),
            "default_mpp": float(self.default_mpp),
            "sheet_w_px": float(self.sheet_w_px),
            "sheet_h_px": float(self.sheet_h_px),
            "rotation_3x3": [list(row) for row in self.rotation_3x3],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> IfcOriginTransform:
        if not isinstance(raw, Mapping):
            return cls()
        rot_raw = raw.get("rotation_3x3")
        rot = (
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0),
        )
        if isinstance(rot_raw, Sequence) and len(rot_raw) == 3:
            try:
                rot = tuple(
                    tuple(float(v) for v in row) for row in rot_raw  # type: ignore[misc]
                )
            except (TypeError, ValueError):
                pass
        return cls(
            unit_scale=float(raw.get("unit_scale") or 1.0),
            ox_m=float(raw.get("ox_m") or 0.0),
            oy_top_m=float(raw.get("oy_top_m") or 0.0),
            oz_m=float(raw.get("oz_m") or 0.0),
            y_flip=bool(raw.get("y_flip", True)),
            default_mpp=float(raw.get("default_mpp") or 0.02),
            sheet_w_px=float(raw.get("sheet_w_px") or 1684.0),
            sheet_h_px=float(raw.get("sheet_h_px") or 1190.0),
            rotation_3x3=rot,
        )

    def ifc_world_to_sheet_m(self, pt: Sequence[float]) -> tuple[float, float, float]:
        """Convert IFC world SI meters ``(X, Y, Z)`` -> sheet-SI ``(x_m, y_m, z_m)``."""
        r = np.asarray(self.rotation_3x3, dtype=float)
        p_rot = r.T @ np.asarray([float(pt[0]), float(pt[1]), float(pt[2])], dtype=float)
        x_m = float(p_rot[0]) - self.ox_m
        y_m = (self.oy_top_m - float(p_rot[1])) if self.y_flip else (float(p_rot[1]) - self.oy_top_m)
        z_m = float(p_rot[2]) - self.oz_m
        return x_m, y_m, z_m

    def sheet_m_to_ifc_world(self, pt: Sequence[float]) -> tuple[float, float, float]:
        """Convert sheet-SI ``(x_m, y_m, z_m)`` -> IFC world SI meters ``(X, Y, Z)``."""
        r = np.asarray(self.rotation_3x3, dtype=float)
        px = float(pt[0]) + self.ox_m
        py = (self.oy_top_m - float(pt[1])) if self.y_flip else (float(pt[1]) + self.oy_top_m)
        pz = float(pt[2]) + self.oz_m
        p_w = r @ np.asarray([px, py, pz], dtype=float)
        return float(p_w[0]), float(p_w[1]), float(p_w[2])

    def transform_vertices_to_sheet_m(self, verts: np.ndarray) -> np.ndarray:
        """Vectorized conversion of ``(N, 3)`` IFC world meters -> sheet-SI ``(x_m, y_m, z_m)``."""
        if verts.size == 0:
            return verts.reshape(0, 3)
        r = np.asarray(self.rotation_3x3, dtype=float)
        p_rot = verts @ r  # (R^T @ v^T)^T == v @ R
        out = np.empty_like(p_rot, dtype=float)
        out[:, 0] = p_rot[:, 0] - self.ox_m
        out[:, 1] = (self.oy_top_m - p_rot[:, 1]) if self.y_flip else (p_rot[:, 1] - self.oy_top_m)
        out[:, 2] = p_rot[:, 2] - self.oz_m
        return out

    def sheet_m_to_three(self, pt: Sequence[float]) -> tuple[float, float, float]:
        """Convert sheet-SI ``(x_m, y_m, z_m)`` -> Three.js Y-up ``(x_m, z_m, y_m)``."""
        return float(pt[0]), float(pt[2]), float(pt[1])


def ifc_to_sheet_xy(
    x_ifc_m: float, y_ifc_m: float, z_ifc_m: float, origin: IfcOriginTransform
) -> tuple[float, float, float]:
    return origin.ifc_world_to_sheet_m((x_ifc_m, y_ifc_m, z_ifc_m))


def sheet_to_ifc_xy(
    x_m: float, y_m: float, z_m: float, origin: IfcOriginTransform
) -> tuple[float, float, float]:
    return origin.sheet_m_to_ifc_world((x_m, y_m, z_m))


def _placement_matrix_m(product: Any, unit_scale: float) -> np.ndarray:
    """Return 4x4 world placement matrix with translation converted to SI meters."""
    if product is None or getattr(product, "ObjectPlacement", None) is None:
        return np.eye(4, dtype=float)
    try:
        mat = np.array(
            ifcopenshell.util.placement.get_local_placement(product.ObjectPlacement),
            dtype=float,
        )
        mat[:3, 3] *= float(unit_scale)
        return mat
    except Exception:
        return np.eye(4, dtype=float)


def _geom_settings() -> ifcopenshell.geom.settings:
    s = ifcopenshell.geom.settings()
    s.set(s.USE_WORLD_COORDS, True)
    return s


def _extract_mesh_world_m(
    product: Any, unit_scale: float, settings: ifcopenshell.geom.settings
) -> tuple[np.ndarray, np.ndarray] | None:
    """Tessellate an IFC product via ifcopenshell.geom into (verts_world_m, faces).

    Note: ``ifcopenshell.geom.create_shape`` already converts length units to SI meters!
    """
    if getattr(product, "Representation", None) is None:
        return None
    try:
        shape = ifcopenshell.geom.create_shape(settings, product)
        verts = np.asarray(shape.geometry.verts, dtype=float).reshape(-1, 3)
        faces = np.asarray(shape.geometry.faces, dtype=int).reshape(-1, 3)
        if verts.shape[0] >= 3 and faces.shape[0] >= 1:
            return verts, faces
    except Exception:
        pass
    return None


def _fallback_box_from_product(product: Any, unit_scale: float) -> tuple[np.ndarray, np.ndarray]:
    """Fallback tessellation when an element lacks an ifcopenshell.geom mesh."""
    mat = _placement_matrix_m(product, unit_scale)
    # Try to inspect Representation -> IfcExtrudedAreaSolid / BoundingBox extents
    dx, dy, dz = 0.4, 0.4, 0.4
    try:
        rep = getattr(product, "Representation", None)
        if rep is not None:
            for r in rep.Representations or []:
                for item in r.Items or []:
                    if item.is_a("IfcBoundingBox"):
                        dx = max(0.05, float(item.XDim) * unit_scale)
                        dy = max(0.05, float(item.YDim) * unit_scale)
                        dz = max(0.05, float(item.ZDim) * unit_scale)
                    elif item.is_a("IfcExtrudedAreaSolid"):
                        dz = max(0.05, float(item.Depth) * unit_scale)
                        prof = item.SweptArea
                        if prof is not None and prof.is_a("IfcRectangleProfileDef"):
                            dx = max(0.05, float(prof.XDim) * unit_scale)
                            dy = max(0.05, float(prof.YDim) * unit_scale)
                        elif prof is not None and prof.is_a("IfcCircleProfileDef"):
                            d = max(0.05, 2.0 * float(prof.Radius) * unit_scale)
                            dx = dy = d
    except Exception:
        pass
    box = trimesh.creation.box(extents=(dx, dy, dz))
    box.apply_translation((0.0, 0.0, dz / 2.0))
    box.apply_transform(mat)
    return np.asarray(box.vertices, dtype=float), np.asarray(box.faces, dtype=int)


def _compute_obb(verts: np.ndarray) -> dict[str, Any]:
    """Compute a tight 3D OBB {center, axes, half_extents} for vertices in sheet-SI meters."""
    if verts.shape[0] < 4:
        vmin = verts.min(axis=0)
        vmax = verts.max(axis=0)
        c = (vmin + vmax) / 2.0
        he = np.maximum((vmax - vmin) / 2.0, 1e-3)
        return {
            "center": [float(c[0]), float(c[1]), float(c[2])],
            "axes": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
            "half_extents": [float(he[0]), float(he[1]), float(he[2])],
        }
    try:
        mesh = trimesh.Trimesh(vertices=verts, process=False)
        to_origin, extents = trimesh.bounds.oriented_bounds(mesh)
        # to_origin maps world -> OBB local (centered at 0).
        inv = np.linalg.inv(to_origin)
        center = inv[:3, 3]
        axes = inv[:3, :3].T  # row i is local axis i in world coords
        half_ext = np.maximum(np.asarray(extents, dtype=float) / 2.0, 1e-3)
        return {
            "center": [float(center[0]), float(center[1]), float(center[2])],
            "axes": [[float(x) for x in row] for row in axes],
            "half_extents": [float(half_ext[0]), float(half_ext[1]), float(half_ext[2])],
        }
    except Exception:
        vmin = verts.min(axis=0)
        vmax = verts.max(axis=0)
        c = (vmin + vmax) / 2.0
        he = np.maximum((vmax - vmin) / 2.0, 1e-3)
        return {
            "center": [float(c[0]), float(c[1]), float(c[2])],
            "axes": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
            "half_extents": [float(he[0]), float(he[1]), float(he[2])],
        }


# ── Storey, Space, Grid, Obstacle extraction ─────────────────────────────────


def _infer_room_type(name: str) -> RoomType:
    low = (name or "").lower()
    for words, rtype in _ROOM_TYPE_HINTS:
        if any(w in low for w in words):
            return rtype
    return RoomType.office


def _storey_elevation_m(storey: Any, unit_scale: float) -> float:
    elev = getattr(storey, "Elevation", None)
    if elev is not None:
        return float(elev) * unit_scale
    mat = _placement_matrix_m(storey, unit_scale)
    return float(mat[2, 3])


def _extract_storeys(
    ifc: ifcopenshell.file, unit_scale: float
) -> tuple[list[dict[str, Any]], int, list[dict[str, Any]]]:
    """Return (floors_json, ground_index, raw_storeys_meta)."""
    raw_storeys = _by_type_safe(ifc, "IfcBuildingStorey")
    if not raw_storeys:
        meta = [{"ifc_id": None, "guid": None, "name": "Lantai 1", "elevation_m": 0.0, "height_m": 3.5, "index": 0}]
        return [{"name": "Lantai 1", "height_m": 3.5}], 0, meta

    entries = []
    for st in raw_storeys:
        elev = _storey_elevation_m(st, unit_scale)
        name = str(getattr(st, "Name", None) or getattr(st, "LongName", None) or f"Level {len(entries) + 1}")
        entries.append((elev, st, name))
    entries.sort(key=lambda t: (round(t[0], 6), t[2]))

    # Compute floor-to-floor heights
    heights: list[float] = []
    for i in range(len(entries)):
        if i + 1 < len(entries):
            dh = entries[i + 1][0] - entries[i][0]
            heights.append(max(0.5, min(20.0, dh)) if dh > 0.1 else 3.5)
        else:
            # Top floor: reuse typical floor height or default 3.5m
            typical = heights[-1] if heights else 3.5
            heights.append(typical)

    # Find ground_index: closest elevation to 0.0 (preferring >= -0.05m when tied)
    ground_idx = 0
    best_score = float("inf")
    for idx, (elev, _st, _name) in enumerate(entries):
        penalty = 0.0 if elev >= -0.05 else 0.01
        score = abs(elev) + penalty
        if score < best_score:
            best_score = score
            ground_idx = idx

    floors_json = [{"name": entries[i][2], "height_m": round(heights[i], 4)} for i in range(len(entries))]
    meta = [
        {
            "index": i,
            "ifc_id": entries[i][1].id(),
            "guid": getattr(entries[i][1], "GlobalId", None),
            "name": entries[i][2],
            "elevation_m": round(entries[i][0], 6),
            "height_m": round(heights[i], 4),
        }
        for i in range(len(entries))
    ]
    return floors_json, ground_idx, meta


def _match_floor_index(
    product: Any,
    z_center_world_m: float,
    storey_meta: list[dict[str, Any]],
    storey_by_ifc_id: dict[int, int],
) -> int:
    try:
        container = ifcopenshell.util.element.get_container(product)
        if container is not None and container.is_a("IfcBuildingStorey") and container.id() in storey_by_ifc_id:
            return storey_by_ifc_id[container.id()]
    except Exception:
        pass
    if not storey_meta:
        return 0
    best_i = 0
    best_dist = float("inf")
    for s in storey_meta:
        e0 = s["elevation_m"]
        h = s["height_m"]
        if e0 - 0.15 <= z_center_world_m <= e0 + h + 0.05:
            return int(s["index"])
        d = abs(z_center_world_m - (e0 + h * 0.5))
        if d < best_dist:
            best_dist = d
            best_i = int(s["index"])
    return best_i


def _curve_2d_points(curve: Any, unit_scale: float) -> list[tuple[float, float]]:
    if curve is None:
        return []
    try:
        if curve.is_a("IfcPolyline"):
            pts = []
            for cp in curve.Points or []:
                coords = cp.Coordinates
                pts.append((float(coords[0]) * unit_scale, float(coords[1]) * unit_scale))
            return pts
        if curve.is_a("IfcIndexedPolyCurve"):
            pts_list = curve.Points.CoordList
            return [(float(p[0]) * unit_scale, float(p[1]) * unit_scale) for p in pts_list]
        if curve.is_a("IfcTrimmedCurve"):
            base = curve.BasisCurve
            pts = _curve_2d_points(base, unit_scale)
            if pts:
                return pts
            if base is not None and base.is_a("IfcLine"):
                p0 = base.Pnt.Coordinates
                d = base.Dir.Orientation.DirectionRatios
                t1 = 0.0
                t2 = 10.0
                for tr in curve.Trim1 or []:
                    if hasattr(tr, "wrappedValue"):
                        t1 = float(tr.wrappedValue)
                for tr in curve.Trim2 or []:
                    if hasattr(tr, "wrappedValue"):
                        t2 = float(tr.wrappedValue)
                return [
                    ((float(p0[0]) + t1 * float(d[0])) * unit_scale, (float(p0[1]) + t1 * float(d[1])) * unit_scale),
                    ((float(p0[0]) + t2 * float(d[0])) * unit_scale, (float(p0[1]) + t2 * float(d[1])) * unit_scale),
                ]
    except Exception:
        pass
    return []


@dataclass
class StructuralObstacle:
    """Cached 3D structural obstacle in normalized sheet-SI meters."""

    id: str
    ifc_class: str
    name: str
    floor_index: int
    aabb_min: tuple[float, float, float]
    aabb_max: tuple[float, float, float]
    obb: dict[str, Any]
    guid: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ifc_class": self.ifc_class,
            "name": self.name,
            "guid": self.guid,
            "floor_index": self.floor_index,
            "aabb_min": list(self.aabb_min),
            "aabb_max": list(self.aabb_max),
            "obb": self.obb,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> StructuralObstacle:
        return cls(
            id=str(raw["id"]),
            ifc_class=str(raw.get("ifc_class") or "IfcBuildingElementProxy"),
            name=str(raw.get("name") or raw["id"]),
            floor_index=int(raw.get("floor_index") or 0),
            aabb_min=tuple(float(v) for v in raw["aabb_min"]),  # type: ignore[arg-type]
            aabb_max=tuple(float(v) for v in raw["aabb_max"]),  # type: ignore[arg-type]
            obb=dict(raw["obb"]),
            guid=raw.get("guid"),
        )


@dataclass
class ArchImportResult:
    """Output of importing an architectural IFC file."""

    mechx: dict[str, Any]
    origin_transform: IfcOriginTransform
    storey_meta: list[dict[str, Any]]
    obstacles: list[StructuralObstacle]
    storey_meshes_world: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    rooms_count: int = 0
    grids_count: int = 0
    glbs: dict[int, bytes] = field(default_factory=dict)
    floor_cuts: list[dict[str, Any]] = field(default_factory=list)


def import_arch_ifc(
    ifc_source: str | Path | bytes | ifcopenshell.file,
    *,
    existing_mechx: Mapping[str, Any] | None = None,
    meters_per_pixel: float = 0.02,
    project_name: str | None = None,
    replace_rooms: bool = True,
    replace_grids: bool = True,
    margin_m: float = 2.0,
) -> ArchImportResult:
    """Import an architectural IFC2x3/IFC4/IFC4x3 model into iSystem structures.

    Extracts storeys (``BuildingLevels``), ``IfcSpace`` rooms, ``IfcGrid`` axes,
    and structural obstacles (``IfcBeam``, ``IfcColumn``, ``IfcSlab``, ``IfcWall``,
    ``IfcFooting``, etc.), normalizing everything to SI meters relative to
    ``IfcSite``/``IfcBuilding`` placement.
    """
    ifc = load_ifc_file(ifc_source)
    unit_scale = float(ifcopenshell.util.unit.calculate_unit_scale(ifc) or 1.0)
    settings = _geom_settings()

    # Determine site/building rotation & origin
    bldg = next(iter(_by_type_safe(ifc, "IfcBuilding")), None)
    site = next(iter(_by_type_safe(ifc, "IfcSite")), None)
    ref_ent = bldg or site
    ref_mat = _placement_matrix_m(ref_ent, unit_scale)
    rot_3x3 = tuple(tuple(float(ref_mat[i, j]) for j in range(3)) for i in range(3))
    rot_np = np.asarray(rot_3x3, dtype=float)

    floors_json, ground_idx, storey_meta = _extract_storeys(ifc, unit_scale)
    oz_m = float(storey_meta[ground_idx]["elevation_m"]) if storey_meta else 0.0
    storey_by_ifc_id = {int(s["ifc_id"]): int(s["index"]) for s in storey_meta if s.get("ifc_id") is not None}

    # Tessellate architectural/structural elements + spaces once so we have exact world bounds
    raw_elements: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for cls_name in ARCH_MESH_CLASSES:
        for prod in _by_type_safe(ifc, cls_name):
            if prod.id() in seen_ids:
                continue
            seen_ids.add(prod.id())
            mesh = _extract_mesh_world_m(prod, unit_scale, settings)
            if mesh is None:
                mesh = _fallback_box_from_product(prod, unit_scale)
            verts_w, faces = mesh
            raw_elements.append(
                {
                    "product": prod,
                    "ifc_class": prod.is_a(),
                    "is_structural": cls_name in STRUCTURAL_IFC_CLASSES,
                    "verts_w": verts_w,
                    "faces": faces,
                }
            )

    space_items: list[dict[str, Any]] = []
    for sp in _by_type_safe(ifc, "IfcSpace"):
        mesh = _extract_mesh_world_m(sp, unit_scale, settings)
        if mesh is None:
            mesh = _fallback_box_from_product(sp, unit_scale)
        space_items.append({"product": sp, "verts_w": mesh[0], "faces": mesh[1]})

    # Compute building XY bounds in building-rotated local meters
    all_pts: list[np.ndarray] = []
    for item in raw_elements:
        if item["verts_w"].size:
            all_pts.append(item["verts_w"] @ rot_np)
    for item in space_items:
        if item["verts_w"].size:
            all_pts.append(item["verts_w"] @ rot_np)

    if all_pts:
        stacked = np.vstack(all_pts)
        min_x = float(stacked[:, 0].min())
        max_x = float(stacked[:, 0].max())
        min_y = float(stacked[:, 1].min())
        max_y = float(stacked[:, 1].max())
    else:
        bx, by = float(ref_mat[0, 3]), float(ref_mat[1, 3])
        min_x, max_x = bx, bx + 20.0
        min_y, max_y = by, by + 15.0

    ox_m = min_x - margin_m
    oy_top_m = max_y + margin_m
    span_x_m = max(10.0, (max_x - min_x) + 2.0 * margin_m)
    span_y_m = max(10.0, (max_y - min_y) + 2.0 * margin_m)
    mpp = float(meters_per_pixel) if meters_per_pixel > 0 else 0.02
    sheet_w_px = max(800.0, round(span_x_m / mpp, 2))
    sheet_h_px = max(600.0, round(span_y_m / mpp, 2))

    origin = IfcOriginTransform(
        unit_scale=unit_scale,
        ox_m=ox_m,
        oy_top_m=oy_top_m,
        oz_m=oz_m,
        y_flip=True,
        default_mpp=mpp,
        sheet_w_px=sheet_w_px,
        sheet_h_px=sheet_h_px,
        rotation_3x3=rot_3x3,
    )

    # Shift storey_meta elevations relative to ground datum (oz_m)
    for s in storey_meta:
        s["elevation_m"] = round(float(s["elevation_m"]) - oz_m, 6)

    # Prepare sheets (one per storey)
    sheets: list[dict[str, Any]] = []
    sheet_floors: dict[str, int] = {}
    calibrations: dict[str, float] = {}
    floor_to_sheet_id: dict[int, str] = {}
    for s in storey_meta:
        idx = int(s["index"])
        sid = f"ifc_storey_{idx}.pdf"
        sheets.append(
            {
                "id": sid,
                "name": s["name"],
                "pdfPath": None,
                "pageIndex": 0,
                "w": sheet_w_px,
                "h": sheet_h_px,
            }
        )
        sheet_floors[sid] = idx
        calibrations[sid] = mpp
        floor_to_sheet_id[idx] = sid

    # Build StructuralObstacles and per-storey transformed meshes
    obstacles: list[StructuralObstacle] = []
    storey_meshes_sheet: dict[int, list[dict[str, Any]]] = {int(s["index"]): [] for s in storey_meta}
    obs_counter = 0

    for item in raw_elements:
        prod = item["product"]
        verts_w = item["verts_w"]
        faces = item["faces"]
        z_center_w = float(verts_w[:, 2].mean()) if verts_w.size else oz_m
        fl_idx = _match_floor_index(prod, z_center_w, storey_meta, storey_by_ifc_id)
        verts_s = origin.transform_vertices_to_sheet_m(verts_w)
        guid = getattr(prod, "GlobalId", None)
        ename = str(getattr(prod, "Name", None) or f"{item['ifc_class']}_{prod.id()}")

        storey_meshes_sheet.setdefault(fl_idx, []).append(
            {
                "id": f"ifc_{prod.id()}",
                "guid": guid,
                "ifc_class": item["ifc_class"],
                "name": ename,
                "verts": verts_s,
                "faces": faces,
            }
        )

        if item["is_structural"] and verts_s.size:
            obs_counter += 1
            vmin = verts_s.min(axis=0)
            vmax = verts_s.max(axis=0)
            obb = _compute_obb(verts_s)
            obstacles.append(
                StructuralObstacle(
                    id=f"obs_{obs_counter}_{prod.id()}",
                    ifc_class=item["ifc_class"],
                    name=ename,
                    guid=guid,
                    floor_index=fl_idx,
                    aabb_min=(float(vmin[0]), float(vmin[1]), float(vmin[2])),
                    aabb_max=(float(vmax[0]), float(vmax[1]), float(vmax[2])),
                    obb=obb,
                )
            )

    # Extract IfcSpace -> RoomArea
    rooms: list[dict[str, Any]] = []
    for i, sp_item in enumerate(space_items):
        sp = sp_item["product"]
        verts_w = sp_item["verts_w"]
        z_center_w = float(verts_w[:, 2].mean()) if verts_w.size else oz_m
        fl_idx = _match_floor_index(sp, z_center_w, storey_meta, storey_by_ifc_id)
        sid = floor_to_sheet_id.get(fl_idx, sheets[0]["id"])
        verts_s = origin.transform_vertices_to_sheet_m(verts_w)
        if verts_s.size == 0:
            continue
        vmin = verts_s.min(axis=0)
        vmax = verts_s.max(axis=0)
        ceil_m = max(1.5, min(12.0, float(vmax[2] - vmin[2])))
        raw_name = str(
            getattr(sp, "LongName", None) or getattr(sp, "Name", None) or f"Space {i + 1}"
        )
        rooms.append(
            {
                "id": f"ifc_room_{sp.id()}",
                "sheetId": sid,
                "floor": fl_idx,
                "ax": round(float(vmin[0]) / mpp, 3),
                "ay": round(float(vmin[1]) / mpp, 3),
                "bx": round(float(vmax[0]) / mpp, 3),
                "by": round(float(vmax[1]) / mpp, 3),
                "roomType": _infer_room_type(raw_name).name,
                "ceiling_m": round(ceil_m, 3),
                "name": raw_name,
            }
        )

    # Extract IfcGrid -> GridLine
    grid_lines: list[dict[str, Any]] = []
    seen_grid_keys: set[tuple[str, str, str]] = set()
    for grid in _by_type_safe(ifc, "IfcGrid"):
        grid_mat = _placement_matrix_m(grid, unit_scale)
        axes_groups = (
            list(getattr(grid, "UAxes", None) or []),
            list(getattr(grid, "VAxes", None) or []),
            list(getattr(grid, "WAxes", None) or []),
        )
        for group_idx, group in enumerate(axes_groups):
            for ax_idx, axis in enumerate(group):
                pts_2d = _curve_2d_points(getattr(axis, "AxisCurve", None), unit_scale)
                if len(pts_2d) < 2:
                    continue
                p0_w = grid_mat @ np.array([pts_2d[0][0], pts_2d[0][1], 0.0, 1.0])
                p1_w = grid_mat @ np.array([pts_2d[-1][0], pts_2d[-1][1], 0.0, 1.0])
                s0 = origin.ifc_world_to_sheet_m(p0_w[:3])
                s1 = origin.ifc_world_to_sheet_m(p1_w[:3])
                dx = abs(s1[0] - s0[0])
                dy = abs(s1[1] - s0[1])
                if dx <= dy:
                    family = GridFamily.column
                    pos_px = ((s0[0] + s1[0]) * 0.5) / mpp
                    fallback_lbl = str(ax_idx + 1)
                else:
                    family = GridFamily.row
                    pos_px = ((s0[1] + s1[1]) * 0.5) / mpp
                    fallback_lbl = chr(ord("A") + (ax_idx % 26))
                raw_tag = str(getattr(axis, "AxisTag", None) or fallback_lbl)
                cleaned = re.sub(r"[^A-Za-z0-9]", "", raw_tag)[:3] or fallback_lbl
                label = canonical_grid_label(cleaned) or fallback_lbl
                for s in sheets:
                    sid = s["id"]
                    dedup = (sid, family.value, label)
                    if dedup in seen_grid_keys:
                        continue
                    seen_grid_keys.add(dedup)
                    grid_lines.append(
                        {
                            "id": f"ifc_grid_{grid.id()}_{group_idx}_{ax_idx}_{s['pageIndex']}_{len(grid_lines)}",
                            "sheetId": sid,
                            "axis": "col" if family == GridFamily.column else "row",
                            "pos": round(pos_px, 3),
                            "label": label,
                        }
                    )

    # Assemble updated mechx
    base = dict(existing_mechx) if isinstance(existing_mechx, Mapping) else {}
    proj = dict(base.get("project") or {})
    if project_name:
        proj["name"] = project_name
    elif not proj.get("name"):
        ifc_proj = next(iter(_by_type_safe(ifc, "IfcProject")), None)
        proj["name"] = str(getattr(ifc_proj, "Name", None) or "IFC Project")
    proj["floors"] = floors_json
    proj["ground_index"] = ground_idx
    existing_cals = dict(proj.get("calibrations") or {})
    existing_cals.update(calibrations)
    proj["calibrations"] = existing_cals
    proj["ifc_origin_transform"] = origin.to_dict()

    existing_sheets = [s for s in (base.get("sheets") or []) if not str(s.get("id", "")).startswith("ifc_storey_")]
    merged_sheets = existing_sheets + sheets
    merged_sf = dict(base.get("sheetFloors") or {})
    merged_sf.update(sheet_floors)

    if replace_rooms:
        merged_rooms = [r for r in (base.get("rooms") or []) if not str(r.get("id", "")).startswith("ifc_room_")] + rooms
    else:
        merged_rooms = list(base.get("rooms") or []) + rooms

    if replace_grids:
        merged_grids = [g for g in (base.get("gridLines") or []) if not str(g.get("id", "")).startswith("ifc_grid_")] + grid_lines
    else:
        merged_grids = list(base.get("gridLines") or []) + grid_lines

    mechx = {
        "version": int(base.get("version") or 2),
        "project": proj,
        "sheets": merged_sheets,
        "viewports": dict(base.get("viewports") or {}),
        "sheetFloors": merged_sf,
        "settings": dict(base.get("settings") or {}),
        "measurements": list(base.get("measurements") or []),
        "tanks": list(base.get("tanks") or []),
        "rooms": merged_rooms,
        "referenceLines": list(base.get("referenceLines") or []),
        "gridLines": merged_grids,
        "network": dict(base.get("network") or {"nodes": [], "edges": []}),
    }
    if base.get("electrical") is not None:
        mechx["electrical"] = base["electrical"]

    return ArchImportResult(
        mechx=mechx,
        origin_transform=origin,
        storey_meta=storey_meta,
        obstacles=obstacles,
        storey_meshes_world=storey_meshes_sheet,
        rooms_count=len(rooms),
        grids_count=len(grid_lines),
    )


def building_levels_from_mechx(mechx: Mapping[str, Any]) -> BuildingLevels:
    """Construct BuildingLevels from a mechx dict."""
    proj = mechx.get("project") or {}
    floors_raw = proj.get("floors") or [{"name": "Lantai 1", "height_m": 3.5}]
    floors = [Floor(str(f.get("name") or f"L{i+1}"), Length(float(f.get("height_m") or 3.5))) for i, f in enumerate(floors_raw)]
    gi = int(proj.get("ground_index") or 0)
    return BuildingLevels(floors, ground_index=gi)
