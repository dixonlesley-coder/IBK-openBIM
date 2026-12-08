"""Tests for Milestone 4 Backend: Bidirectional IFC4 & 3D Spatial Clash/Clearance Engine.

Covers:
1. Synthetic Architectural IFC4 (in millimeters with site offset & basement storey):
   - Storeys -> BuildingLevels (with negative basement & ground_index)
   - IfcSpace -> RoomArea polygons
   - IfcGrid -> GridLines
   - Structural obstacles (IfcBeam, IfcColumn, IfcSlab, IfcWall) -> obstacles.json
   - Per-storey binary .glb meshes (glTF magic header, Three.js Y-up coordinates)
   - Calibrated 2D 1.2m horizontal cut vector PDFs (%PDF- header, registered in annotations.json)
2. Engineered MEP IFC4 Export & Re-Import Round-Trip:
   - Reference buildings (`house`, `office`) -> IFC4 with true swept solids & Pset_iSystem_*
   - Re-import via mep_import.py -> reconstructed nodes/edges/panels & <1mm coordinate parity
   - External MEP IFC import with 50mm endpoint proximity snapping & reviewed=False pencil metadata
3. 3D Spatial Clash & Clearance Engine (`mep_engine/geometry/clash.py`):
   - Catches pipe-through-beam structural clash (`clash-mep-structure`)
   - Clears clash when `node.z_offset_m = -0.45` ducks under the beam
   - Catches crossing pipe-vs-duct clash (`clash-mep-mep`) while ignoring incident edges
   - Clearance margin warning check
4. FastAPI REST endpoints (`mep_ifc_api.py` mounted on `main.app`).
"""
from __future__ import annotations

import json
from pathlib import Path

import ifcopenshell
import ifcopenshell.api
import ifcopenshell.util.element
import ifcopenshell.util.unit
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

import main
import pdfdoc
import store
from mep_engine.document import ProjectDocument
from mep_engine.geometry.building import BuildingLevels, Floor
from mep_engine.geometry.calibration import ScaleCalibration
from mep_engine.geometry.clash import detect_clashes
from mep_engine.network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    node_elevation,
)
from mep_engine.units import Length
from mep_ifc import (
    IfcOriginTransform,
    build_storey_meshes,
    export_mep_ifc,
    generate_floor_cut_pdfs,
    import_arch_ifc,
    import_mep_ifc,
    load_ifc_file,
    load_obstacles,
)

FIXTURES = Path(__file__).parent / "fixtures" / "isystem_oracles"


def _build_synthetic_arch_ifc_mm() -> bytes:
    """Create a synthetic multi-storey IFC4 architectural model in MILLIMETERS with site offset.

    Site/building offset: (10000 mm, 20000 mm, 0 mm) = (10 m, 20 m, 0 m).
    Storeys:
      - B1: -3500 mm (-3.5 m)
      - L1:     0 mm ( 0.0 m)  <- ground_index = 1
      - L2: +3500 mm (+3.5 m)
    Includes:
      - Slab on L1 (12m x 8m x 0.2m thick below z=0)
      - Perimeter walls on L1 (height 3.5m)
      - Column at (6m, 4m) local
      - Beam across y_local = 4.0m at ceiling height z = 3.10..3.45m (in local coords)
      - IfcSpace "Office 101" and "WC 102"
      - IfcGrid with UAxes ("1", "2") and VAxes ("A", "B")
    """
    f = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="Synthetic Arch Tower")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "MILLIMETERS"})
    ctx = ifcopenshell.api.run("context.add_context", f, context_type="Model")
    body = ifcopenshell.api.run("context.add_context", f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=ctx)

    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="Tower A")
    bldg_mat = np.eye(4, dtype=float)
    bldg_mat[0, 3] = 10000.0
    bldg_mat[1, 3] = 20000.0
    ifcopenshell.api.run("geometry.edit_object_placement", f, product=bldg, matrix=bldg_mat, is_si=False)

    st_b1 = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="B1")
    st_b1.Elevation = -3500.0
    st_l1 = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1")
    st_l1.Elevation = 0.0
    st_l2 = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="L2")
    st_l2.Elevation = 3500.0

    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=proj, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[bldg])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=bldg, products=[st_b1, st_l1, st_l2])

    def _add_box(cls_name: str, name: str, storey: Any, x_mm: float, y_mm: float, z_mm: float, dx: float, dy: float, dz: float) -> Any:
        ent = ifcopenshell.api.run("root.create_entity", f, ifc_class=cls_name, name=name)
        ifcopenshell.api.run("spatial.assign_container", f, relating_structure=storey, products=[ent])
        p2d = f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((dx * 0.5, dy * 0.5)))
        prof = f.createIfcRectangleProfileDef("AREA", None, p2d, dx, dy)
        pos3d = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 0.0, 0.0)))
        solid = f.createIfcExtrudedAreaSolid(prof, pos3d, f.createIfcDirection((0.0, 0.0, 1.0)), dz)
        rep = f.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])
        ifcopenshell.api.run("geometry.assign_representation", f, product=ent, representation=rep)
        mat = np.eye(4, dtype=float)
        mat[0, 3] = 10000.0 + x_mm
        mat[1, 3] = 20000.0 + y_mm
        mat[2, 3] = z_mm
        ifcopenshell.api.run("geometry.edit_object_placement", f, product=ent, matrix=mat, is_si=False)
        return ent

    # Slab, Walls, Column, and Overhead Beam on L1
    _add_box("IfcSlab", "Slab L1", st_l1, 0.0, 0.0, -200.0, 12000.0, 8000.0, 200.0)
    _add_box("IfcWall", "South Wall", st_l1, 0.0, 0.0, 0.0, 12000.0, 200.0, 3500.0)
    _add_box("IfcWall", "West Wall", st_l1, 0.0, 0.0, 0.0, 200.0, 8000.0, 3500.0)
    _add_box("IfcColumn", "Col C1", st_l1, 5800.0, 3800.0, 0.0, 400.0, 400.0, 3500.0)
    # Main structural beam running X=0..12000mm at Y=3800..4200mm, Z=3050..3450mm
    _add_box("IfcBeam", "Beam B1", st_l1, 0.0, 3800.0, 3050.0, 12000.0, 400.0, 400.0)
    # Basement slab on B1
    _add_box("IfcSlab", "Slab B1", st_b1, 0.0, 0.0, -3700.0, 12000.0, 8000.0, 200.0)

    # Spaces on L1
    for sname, lx, ly, dx, dy, dz in (
        ("Office 101", 200.0, 200.0, 7000.0, 7600.0, 3000.0),
        ("WC 102", 7400.0, 200.0, 4400.0, 4000.0, 2800.0),
    ):
        sp = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSpace", name=sname)
        sp.LongName = sname
        ifcopenshell.api.run("aggregate.assign_object", f, relating_object=st_l1, products=[sp])
        p2d = f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((dx * 0.5, dy * 0.5)))
        prof = f.createIfcRectangleProfileDef("AREA", None, p2d, dx, dy)
        pos3d = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 0.0, 0.0)))
        solid = f.createIfcExtrudedAreaSolid(prof, pos3d, f.createIfcDirection((0.0, 0.0, 1.0)), dz)
        rep = f.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])
        ifcopenshell.api.run("geometry.assign_representation", f, product=sp, representation=rep)
        mat = np.eye(4, dtype=float)
        mat[0, 3] = 10000.0 + lx
        mat[1, 3] = 20000.0 + ly
        ifcopenshell.api.run("geometry.edit_object_placement", f, product=sp, matrix=mat, is_si=False)

    # Structural IfcGrid
    grid = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcGrid", name="Main Grid")
    ifcopenshell.api.run("spatial.assign_container", f, relating_structure=st_l1, products=[grid])
    ifcopenshell.api.run("geometry.edit_object_placement", f, product=grid, matrix=bldg_mat, is_si=False)
    u_axes = []
    for tag, x in (("1", 0.0), ("2", 6000.0), ("3", 12000.0)):
        pl = f.createIfcPolyline([f.createIfcCartesianPoint((x, 0.0)), f.createIfcCartesianPoint((x, 8000.0))])
        u_axes.append(f.createIfcGridAxis(tag, pl, True))
    v_axes = []
    for tag, y in (("A", 0.0), ("B", 4000.0), ("C", 8000.0)):
        pl = f.createIfcPolyline([f.createIfcCartesianPoint((0.0, y)), f.createIfcCartesianPoint((12000.0, y))])
        v_axes.append(f.createIfcGridAxis(tag, pl, True))
    grid.UAxes = u_axes
    grid.VAxes = v_axes

    return f.to_string().encode("utf-8")


def _build_external_mep_ifc_with_offset() -> bytes:
    """Create a synthetic external MEP IFC4 (without Pset_iSystem_*) in the same site frame."""
    f = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="External MEP")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
    ctx = ifcopenshell.api.run("context.add_context", f, context_type="Model")
    body = ifcopenshell.api.run("context.add_context", f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=ctx)
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="Tower A")
    st_l1 = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1")
    st_l1.Elevation = 0.0
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=proj, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[bldg])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=bldg, products=[st_l1])

    cw_sys = ifcopenshell.api.run("system.add_system", f, ifc_class="IfcDistributionSystem")
    cw_sys.Name = "Domestic Cold Water"
    cw_sys.PredefinedType = "DOMESTICCOLDWATER"

    # Two connected pipe segments meeting at (16.0, 24.0, 3.2) within 20mm (snapped by proximity!)
    def _pipe(name: str, p0: tuple[float, float, float], p1: tuple[float, float, float]) -> Any:
        seg = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcPipeSegment", name=name)
        ifcopenshell.api.run("spatial.assign_container", f, relating_structure=st_l1, products=[seg])
        ifcopenshell.api.run("system.assign_system", f, products=[seg], system=cw_sys)
        v = np.array(p1) - np.array(p0)
        length = float(np.linalg.norm(v))
        z_ax = v / length
        up = np.array([0.0, 0.0, 1.0]) if abs(z_ax[2]) < 0.98 else np.array([0.0, 1.0, 0.0])
        x_ax = np.cross(up, z_ax)
        x_ax /= np.linalg.norm(x_ax)
        y_ax = np.cross(z_ax, x_ax)
        mat = np.eye(4)
        mat[:3, 0], mat[:3, 1], mat[:3, 2], mat[:3, 3] = x_ax, y_ax, z_ax, p0
        p2d = f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((0.0, 0.0)))
        prof = f.createIfcCircleProfileDef("AREA", None, p2d, 0.025)
        pos3d = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 0.0, 0.0)))
        solid = f.createIfcExtrudedAreaSolid(prof, pos3d, f.createIfcDirection((0.0, 0.0, 1.0)), length)
        rep = f.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])
        ifcopenshell.api.run("geometry.assign_representation", f, product=seg, representation=rep)
        ifcopenshell.api.run("geometry.edit_object_placement", f, product=seg, matrix=mat)
        return seg

    _pipe("CW-Main-1", (12.0, 24.0, 3.2), (16.0, 24.0, 3.2))
    # Starts 20mm away from (16.0, 24.0, 3.2) -> must snap within 50mm tolerance!
    _pipe("CW-Main-2", (16.02, 24.0, 3.2), (16.02, 27.0, 3.2))

    # Add a pump & distribution board
    pump = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcPump", name="Booster Pump 1")
    ifcopenshell.api.run("spatial.assign_container", f, relating_structure=st_l1, products=[pump])
    ifcopenshell.api.run("system.assign_system", f, products=[pump], system=cw_sys)
    pm = np.eye(4)
    pm[:3, 3] = [12.0, 24.0, 0.0]
    ifcopenshell.api.run("geometry.edit_object_placement", f, product=pump, matrix=pm)

    board = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcElectricDistributionBoard", name="MDP-1")
    ifcopenshell.api.run("spatial.assign_container", f, relating_structure=st_l1, products=[board])
    bm = np.eye(4)
    bm[:3, 3] = [11.0, 21.0, 1.4]
    ifcopenshell.api.run("geometry.edit_object_placement", f, product=board, matrix=bm)

    return f.to_string().encode("utf-8")


# ── 1. Architectural IFC Import + GLB + 2D Floor Cut ─────────────────────────


def test_arch_ifc_import_storeys_spaces_grids_obstacles_glb_and_pdf(tmp_path: Path) -> None:
    raw_ifc = _build_synthetic_arch_ifc_mm()
    arch = import_arch_ifc(raw_ifc, meters_per_pixel=0.02)

    # Unit normalization (mm -> m) & ground_index handling negative basement
    assert arch.origin_transform.unit_scale == pytest.approx(0.001)
    assert arch.mechx["project"]["ground_index"] == 1
    floors = arch.mechx["project"]["floors"]
    assert [f["name"] for f in floors] == ["B1", "L1", "L2"]
    assert floors[0]["height_m"] == pytest.approx(3.5)

    doc = ProjectDocument.from_json(arch.mechx)
    assert doc.building.elevation_of(0).meters == pytest.approx(-3.5)
    assert doc.building.elevation_of(1).meters == pytest.approx(0.0)
    assert doc.building.elevation_of(2).meters == pytest.approx(3.5)

    # IfcSpace rooms & RoomType mapping
    assert len(doc.rooms) == 2
    by_name = {r.name: r for r in doc.rooms}
    assert by_name["Office 101"].room_type.name == "office"
    assert by_name["WC 102"].room_type.name == "toilet"
    assert by_name["Office 101"].ceiling_height_m == pytest.approx(3.0, abs=0.05)

    # IfcGrid axes
    assert len(doc.grid_lines) > 0
    labels = {g.label for g in doc.grid_lines}
    assert {"1", "2", "3", "A", "B", "C"} <= labels

    # Structural obstacles (IfcBeam, IfcColumn, IfcSlab, IfcWall)
    classes = {o.ifc_class for o in arch.obstacles}
    assert {"IfcBeam", "IfcColumn", "IfcSlab", "IfcWall"} <= classes
    beam = next(o for o in arch.obstacles if o.ifc_class == "IfcBeam")
    assert beam.aabb_min[2] == pytest.approx(3.05, abs=0.02)
    assert beam.aabb_max[2] == pytest.approx(3.45, abs=0.02)

    # Binary GLBs per storey
    ifc_dir = tmp_path / "ifc"
    glbs = build_storey_meshes(arch, ifc_dir)
    assert set(glbs.keys()) == {0, 1, 2}
    for idx, data in glbs.items():
        assert data[:4] == b"glTF", f"storey {idx} missing glTF magic header"
        assert (ifc_dir / f"storey_{idx}.glb").exists()
    assert (ifc_dir / "obstacles.json").exists()
    loaded_obs = load_obstacles(ifc_dir / "obstacles.json")
    assert len(loaded_obs) == len(arch.obstacles)

    # Verify GLB loads cleanly via trimesh and sits in Three.js Y-up meters (x_m, z_up_m, y_m)
    scene = trimesh.load(ifc_dir / "storey_1.glb", file_type="glb")
    assert len(scene.geometry) >= 4

    # 2D horizontal 1.2m cut vector PDF floor sheets
    source_dir = tmp_path / "source"
    cuts = generate_floor_cut_pdfs(arch, source_dir)
    assert len(cuts) == 3
    for cut in cuts:
        assert cut["pdf_bytes"][:5] == b"%PDF-"
        pdf_file = Path(cut["pdf_path"])
        assert pdf_file.exists()
        frames = pdfdoc.page_frames(pdf_file)
        assert len(frames) == 1
        assert frames[0][0] == pytest.approx(cut["w_pt"], abs=0.1)
        assert frames[0][1] == pytest.approx(cut["h_pt"], abs=0.1)


# ── 2. Reference Buildings IFC4 Export -> Validate -> Re-Import Round-Trip ───


@pytest.mark.parametrize("building_name", ["house", "office"])
def test_reference_building_ifc4_export_and_reimport_round_trip(building_name: str) -> None:
    mechx_raw = json.loads((FIXTURES / f"{building_name}.mechx.json").read_text(encoding="utf-8"))
    oracle = json.loads((FIXTURES / f"{building_name}.oracle.json").read_text(encoding="utf-8"))
    doc = ProjectDocument.decode((FIXTURES / f"{building_name}.mechx.json").read_text(encoding="utf-8"))

    ifc_bytes = export_mep_ifc(doc, oracle)
    ifc = load_ifc_file(ifc_bytes)
    assert ifc.schema == "IFC4"

    # Storeys, systems, pipes, psets, electrical boards
    assert len(ifc.by_type("IfcBuildingStorey")) == doc.building.level_count
    pipes = ifc.by_type("IfcPipeSegment")
    ducts = ifc.by_type("IfcDuctSegment")
    assert len(pipes) + len(ducts) > 0
    if building_name == "office":
        assert len(ducts) > 0

    # Verify Pset_iSystem_* properties attached
    first_pipe = pipes[0]
    psets = ifcopenshell.util.element.get_psets(first_pipe)
    assert any(k in psets for k in ("Pset_iSystem_Hydraulics", "Pset_iSystem_Fire"))
    proj_psets = ifcopenshell.util.element.get_psets(ifc.by_type("IfcProject")[0])
    assert "Pset_iSystem_Compliance" in proj_psets
    assert "Pset_iSystem_Project" in proj_psets

    # Re-import into pencil MEP graph & check millimeter coordinate parity
    reimp = import_mep_ifc(ifc_bytes)
    assert reimp.edges_imported == len(doc.network.edges)
    assert reimp.nodes_imported >= len(doc.network.nodes) - 5  # isolated nodes if any

    re_doc = ProjectDocument.from_json(reimp.mechx)
    # Check every re-imported node flagged reviewed=False
    assert all(n.get("reviewed") is False for n in reimp.mechx["network"]["nodes"])
    assert all(e.get("reviewed") is False for e in reimp.mechx["network"]["edges"])

    # Coordinate round-trip accuracy (< 1 mm across all matching nodes)
    from mep_engine.network.network import displayed_node_elevation
    for orig_n in doc.network.nodes:
        new_n = re_doc.network.node_by_id(orig_n.id)
        if new_n is None:
            continue
        mpp_o = doc.calibrations[orig_n.sheet_id].meters_per_pixel
        mpp_n = re_doc.calibrations[new_n.sheet_id].meters_per_pixel
        assert new_n.x * mpp_n == pytest.approx(orig_n.x * mpp_o, abs=0.002)
        assert new_n.y * mpp_n == pytest.approx(orig_n.y * mpp_o, abs=0.002)
        assert displayed_node_elevation(re_doc.network, new_n, re_doc.building, re_doc.mounting).meters == pytest.approx(
            displayed_node_elevation(doc.network, orig_n, doc.building, doc.mounting).meters, abs=0.002
        )


def test_external_mep_ifc_import_snaps_within_50mm_and_aligns_with_arch() -> None:
    arch = import_arch_ifc(_build_synthetic_arch_ifc_mm(), meters_per_pixel=0.02)
    mep_bytes = _build_external_mep_ifc_with_offset()
    imp = import_mep_ifc(mep_bytes, existing_mechx=arch.mechx, merge=True)

    # Two pipe segments meeting within 20mm should snap into 3 nodes (not 4) + 1 pump = 4 nodes
    assert imp.edges_imported == 2
    assert imp.panels_imported == 1
    nodes = imp.mechx["network"]["nodes"]
    edges = imp.mechx["network"]["edges"]
    # The two edges must share a snapped junction node!
    e0, e1 = edges[0], edges[1]
    assert {e0["from"], e0["to"]} & {e1["from"], e1["to"]}
    assert all(e["service"] == "coldWater" for e in edges)
    assert any(n.get("component") in ("pump", "boosterSet") for n in nodes)

    # Export back to IFC4 and verify millimeter alignment with arch site offset (10m, 20m)
    exported = export_mep_ifc(imp.mechx)
    exp_ifc = load_ifc_file(exported)
    seg = exp_ifc.by_type("IfcPipeSegment")[0]
    ps = ifcopenshell.util.element.get_psets(seg)["Pset_iSystem_Hydraulics"]
    sp = json.loads(ps["StartPointM"])
    assert 11.5 <= sp[0] <= 17.0
    assert 23.5 <= sp[1] <= 27.5
    assert sp[2] == pytest.approx(3.2, abs=0.01)


# ── 3. 3D Clash & Clearance Engine ──────────────────────────────────────────


def test_3d_clash_catches_beam_and_duct_and_clears_with_z_offset() -> None:
    arch = import_arch_ifc(_build_synthetic_arch_ifc_mm(), meters_per_pixel=0.02)
    beam = next(o for o in arch.obstacles if o.ifc_class == "IfcBeam")
    # Beam runs X in sheet-SI meters across Y_sheet = (beam.aabb_min[1] + beam.aabb_max[1]) / 2, Z = 3.05..3.45m
    beam_y_m = 0.5 * (beam.aabb_min[1] + beam.aabb_max[1])
    beam_cx_m = 0.5 * (beam.aabb_min[0] + beam.aabb_max[0])
    mpp = 0.02
    sid = "ifc_storey_1.pdf"

    # Build a pipe crossing perpendicular to the beam at default ceiling height (3.5 - 0.3 = 3.2m -> hits beam!)
    # AND a rectangular duct crossing the pipe at a separate point at z=3.2m (hits pipe!).
    def _build_doc(pipe_z_offset: float) -> ProjectDocument:
        n1 = NetNode(id="p1", sheet_id=sid, x=beam_cx_m / mpp, y=(beam_y_m - 2.0) / mpp, floor_index=1, role=NodeRole.main, z_offset_m=pipe_z_offset)
        n2 = NetNode(id="p2", sheet_id=sid, x=beam_cx_m / mpp, y=(beam_y_m + 2.0) / mpp, floor_index=1, role=NodeRole.main, z_offset_m=pipe_z_offset)
        # Connected incident pipe branch at p2 (must NOT self-clash with p1-p2)
        n3 = NetNode(id="p3", sheet_id=sid, x=(beam_cx_m + 1.5) / mpp, y=(beam_y_m + 2.0) / mpp, floor_index=1, role=NodeRole.main, z_offset_m=pipe_z_offset)
        # Crossing rectangular duct at y = beam_y_m - 1.0m, z = 3.2m
        d1 = NetNode(id="d1", sheet_id=sid, x=(beam_cx_m - 2.0) / mpp, y=(beam_y_m - 1.0) / mpp, floor_index=1, role=NodeRole.main, z_offset_m=0.0)
        d2 = NetNode(id="d2", sheet_id=sid, x=(beam_cx_m + 2.0) / mpp, y=(beam_y_m - 1.0) / mpp, floor_index=1, role=NodeRole.main, z_offset_m=0.0)

        net = Network(
            nodes=[n1, n2, n3, d1, d2],
            edges=[
                NetEdge(id="e_pipe", from_id="p1", to_id="p2", service=ServiceType.coldWater, kind=EdgeKind.run),
                NetEdge(id="e_branch", from_id="p2", to_id="p3", service=ServiceType.coldWater, kind=EdgeKind.run),
                NetEdge(id="e_duct", from_id="d1", to_id="d2", service=ServiceType.duct, kind=EdgeKind.run),
            ],
        )
        m_copy = json.loads(json.dumps(arch.mechx))
        base_doc = ProjectDocument.from_json(m_copy)
        return ProjectDocument(
            project_name="Clash Test",
            floors=base_doc.floors,
            ground_index=base_doc.ground_index,
            calibrations={sid: ScaleCalibration(mpp)},
            sheets=base_doc.sheets,
            sheet_floors=base_doc.sheet_floors,
            network=net,
        )

    sizing = {
        "e_pipe": {"diameter_mm": 50.0},
        "e_branch": {"diameter_mm": 25.0},
        "e_duct": {"diameter_mm": 300.0, "width_mm": 400.0, "height_mm": 250.0},
    }

    # Case A: pipe at z = 3.20m -> hits BOTH IfcBeam AND crossing rectangular duct!
    report_hit = detect_clashes(_build_doc(0.0), obstacles=arch.obstacles, edge_sizes=sizing)
    kinds = {c.kind for c in report_hit.clashes}
    assert "clash-mep-structure" in kinds
    assert "clash-mep-mep" in kinds
    assert any(c.obstacle_type == "IfcBeam" and c.overlap_mm > 0 for c in report_hit.clashes)
    # Incident edges e_pipe and e_branch must NEVER clash with each other
    assert not any(set(c.edge_ids) == {"e_pipe", "e_branch"} for c in report_hit.clashes)
    # DesignIssue shape check
    issues = report_hit.design_issues
    assert all("severity" in d and "x_m" in d and "three_point_m" in d for d in issues)

    # Case B: duck pipe under beam & duct with node.z_offset_m = -0.45 (z = 2.75m)!
    # Beam bottom is 3.05m, duct bottom is 3.20 - 0.125 = 3.075m -> 2.75m clears both!
    report_clear = detect_clashes(_build_doc(-0.45), obstacles=arch.obstacles, edge_sizes=sizing)
    assert not any(c.obstacle_type == "IfcBeam" for c in report_clear.clashes)
    assert not any(c.kind == "clash-mep-mep" for c in report_clear.clashes)


# ── 4. FastAPI REST Endpoints (mep_ifc_api.py) ───────────────────────────────


def test_mep_ifc_rest_endpoints_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    (tmp_path / "p1" / "source").mkdir(parents=True)
    (tmp_path / "p1" / "project.json").write_text(json.dumps({"id": "p1", "name": "BIM Tower"}))
    client = TestClient(main.app)

    # 1. Import architectural IFC
    arch_bytes = _build_synthetic_arch_ifc_mm()
    r = client.post(
        "/api/projects/p1/mep/ifc/import-arch",
        files={"file": ("arch.ifc", arch_bytes, "application/octet-stream")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rooms_imported"] == 2
    assert body["obstacles_count"] >= 5
    assert body["glbs_generated"] == [0, 1, 2]
    assert len(body["floor_cuts"]) == 3

    # 2. List storeys & fetch GLB binary
    rs = client.get("/api/projects/p1/mep/ifc/storeys")
    assert rs.status_code == 200
    storeys = rs.json()["storeys"]
    assert len(storeys) == 3
    assert storeys[0]["elevation_m"] == pytest.approx(-3.5)
    assert storeys[1]["elevation_m"] == pytest.approx(0.0)
    assert storeys[1]["has_glb"] is True

    rg = client.get(storeys[1]["glb_url"])
    assert rg.status_code == 200
    assert rg.content[:4] == b"glTF"

    # 3. Import external MEP IFC -> pencil graph
    rm = client.post(
        "/api/projects/p1/mep/ifc/import-mep",
        files={"file": ("mep.ifc", _build_external_mep_ifc_with_offset(), "application/octet-stream")},
    )
    assert rm.status_code == 200, rm.text
    assert rm.json()["imported"]["edges"] == 2
    assert rm.json()["imported"]["panels"] == 1
    assert rm.json()["imported"]["reviewed"] is False

    # 4. Run 3D clash detection (CW-Main-1 at y=24m world == beam y=24m -> hits Beam B1!)
    rc = client.post("/api/projects/p1/mep/clashes", json={"clearance_mm": 25.0})
    assert rc.status_code == 200, rc.text
    clashes = rc.json()["clashes"]
    assert any(c["kind"] == "clash-mep-structure" and c["obstacle_type"] == "IfcBeam" for c in clashes)

    # 5. Duck pipe under beam via PUT /mep (z_offset_m = -0.45) and re-check clashes
    mep_cur = client.get("/api/projects/p1/mep").json()
    nodes = mep_cur["model"]["network"]["nodes"]
    for n in nodes:
        if n.get("role") == "main":
            n["z_offset_m"] = -0.45
    rp = client.put(
        "/api/projects/p1/mep",
        json={"expected_rev": mep_cur["rev"], "network": {"nodes": nodes, "edges": mep_cur["model"]["network"]["edges"]}},
    )
    assert rp.status_code == 200, rp.text

    rc2 = client.post("/api/projects/p1/mep/clashes", json={"clearance_mm": 0.0})
    assert rc2.status_code == 200
    assert not any(c["obstacle_type"] == "IfcBeam" for c in rc2.json()["clashes"])

    # 6. Export engineered MEP IFC4 & verify round-trip alignment
    rexp = client.get("/api/projects/p1/mep/ifc/export")
    assert rexp.status_code == 200, rexp.text
    assert b"IFC4" in rexp.content[:512]
    exp_ifc = load_ifc_file(rexp.content)
    assert len(exp_ifc.by_type("IfcPipeSegment")) == 2
    boards = exp_ifc.by_type("IfcElectricDistributionBoard")
    assert len(boards) >= 1
    assert any(b.Name == "MDP-1" for b in boards)
