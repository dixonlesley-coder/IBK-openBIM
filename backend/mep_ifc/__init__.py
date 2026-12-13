"""Bidirectional IFC2x3 / IFC4 / IFC4x3 import, export, mesh cache & floor cuts."""
from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .arch_import import (
        ARCH_MESH_CLASSES,
        STRUCTURAL_IFC_CLASSES,
        ArchImportResult,
        IfcOriginTransform,
        StructuralObstacle,
        building_levels_from_mechx,
        ifc_to_sheet_xy,
        import_arch_ifc,
        load_ifc_file,
        outer_diameter_mm,
        sheet_to_ifc_xy,
    )
    from .ifc_export import export_mep_ifc, export_unified_ifc, resolve_edge_sizing_map
    from .mep_import import MepImportResult, import_mep_ifc
    from .mesh_cache import (
        build_storey_meshes,
        generate_floor_cut_pdfs,
        load_obstacles,
        save_obstacles,
    )

_EXPORTS: dict[str, str] = {
    "ARCH_MESH_CLASSES": ".arch_import",
    "STRUCTURAL_IFC_CLASSES": ".arch_import",
    "ArchImportResult": ".arch_import",
    "IfcOriginTransform": ".arch_import",
    "StructuralObstacle": ".arch_import",
    "building_levels_from_mechx": ".arch_import",
    "ifc_to_sheet_xy": ".arch_import",
    "import_arch_ifc": ".arch_import",
    "load_ifc_file": ".arch_import",
    "outer_diameter_mm": ".arch_import",
    "sheet_to_ifc_xy": ".arch_import",
    "export_mep_ifc": ".ifc_export",
    "export_unified_ifc": ".ifc_export",
    "resolve_edge_sizing_map": ".ifc_export",
    "MepImportResult": ".mep_import",
    "import_mep_ifc": ".mep_import",
    "build_storey_meshes": ".mesh_cache",
    "generate_floor_cut_pdfs": ".mesh_cache",
    "load_obstacles": ".mesh_cache",
    "save_obstacles": ".mesh_cache",
}

__all__ = [
    "ARCH_MESH_CLASSES",
    "STRUCTURAL_IFC_CLASSES",
    "ArchImportResult",
    "IfcOriginTransform",
    "MepImportResult",
    "StructuralObstacle",
    "building_levels_from_mechx",
    "build_storey_meshes",
    "export_mep_ifc",
    "generate_floor_cut_pdfs",
    "ifc_to_sheet_xy",
    "import_arch_ifc",
    "import_mep_ifc",
    "load_ifc_file",
    "load_obstacles",
    "outer_diameter_mm",
    "resolve_edge_sizing_map",
    "save_obstacles",
    "sheet_to_ifc_xy",
]


def __getattr__(name: str) -> Any:
    rel = _EXPORTS.get(name)
    if rel is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod = importlib.import_module(rel, __name__)
    val = getattr(mod, name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
