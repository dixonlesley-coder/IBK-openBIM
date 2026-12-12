"""End-to-end tests for the Unified 3D BIM Pipeline (`bim_model`, `bim_builder`, `bim_api`, `export_unified_ifc`, MCP tools).

Covers:
1. Full ``POST /api/projects/{id}/bim/build`` from 2D CAD/PDF + Structural Rebar
   (``K1``, ``B1``, ``TB1``, ``PC1``, ``PL1``) + Architectural walls/doors/windows/slabs + MEP runs.
2. Live ``obstacles.json`` sync preserving external Arch ``.ifc`` obstacles and immediately
   catching MEP-vs-Structure clashes against auto-built Beam ``B1`` (``IfcBeam``).
3. ``PATCH /api/projects/{id}/bim/elements/{id}`` moving Beam ``B1`` clears the clash and
   marks ``manual_edit=True`` (protected against subsequent rebuilds).
4. ``DELETE /bim/elements/{id}``, ``POST /bim/accept`` (with discipline/id filters), and
   ``PUT /bim`` optimistic ``expected_rev`` 409 conflict & alignment-field preservation.
5. ``GET /api/projects/{id}/bim/ifc/export`` verified with ``ifcopenshell`` for
   ``IfcWall``, ``IfcRelVoidsElement``, ``IfcOpeningElement``, ``IfcRelFillsElement``,
   ``IfcDoor``, ``IfcWindow``, ``IfcColumn``, ``IfcBeam``, ``IfcFooting``, ``IfcSlab``,
   ``Pset_IBK_StructuralRebar``, ``IfcGrid``, and ``IfcPipeSegment`` (+ discipline filter).
6. Vector CAD/PDF double-line wall extraction + rebar plan-tag & structural-grid fallback.
7. MCP tools: ``bim_build_3d``, ``bim_export_unified_ifc``, ``bim_detect_levels``, ``bim_align_sheets``.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element
import pytest
from fastapi.testclient import TestClient

import agent_tokens
import agent_tools
import bim_model
import config
import main
import mep_api
import otp_users
import rebar_details
import store
from agent_runtime import agent_routes, tool_catalog
from agent_runtime.tool_effects import effects_for
from conftest import TEST_ROSTER
from export_units import M_PER_FT
from mep_ifc.mesh_cache import load_obstacles
import agent_runtime.transport as transport


def _make_vector_arch_mep_pdf(path: Path) -> None:
    """Create a synthetic vector PDF with column grids A/B/1/2, double-line walls, door/window tags, and MEP CW run."""
    import pdf_fixtures as pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=792.0, height=612.0)

    # Structural column grid lines & bubbles (A=150pt, B=450pt; 1=150pt, 2=450pt)
    for gx, lbl in ((150.0, "A"), (450.0, "B")):
        page.draw_line((gx, 90.0), (gx, 520.0), width=0.3)
        page.draw_circle((gx, 72.0), 12.0, width=0.5)
        page.insert_text((gx - 4.0, 76.0), lbl, fontsize=10)
    for gy, lbl in ((150.0, "1"), (450.0, "2")):
        page.draw_line((90.0, gy), (650.0, gy), width=0.3)
        page.draw_circle((72.0, gy), 12.0, width=0.5)
        page.insert_text((68.0, gy + 4.0), lbl, fontsize=10)

    # Double-line architectural wall along top (y=150..154pt -> ~0.16m thick at mpp=0.02, 2 px/pt)
    page.draw_line((150.0, 148.0), (450.0, 148.0), width=0.8)
    page.draw_line((150.0, 152.0), (450.0, 152.0), width=0.8)
    page.insert_text((240.0, 146.0), "D1", fontsize=8)
    page.insert_text((360.0, 146.0), "W1", fontsize=8)

    # Double-line architectural wall along bottom (y=448..452pt)
    page.draw_line((150.0, 448.0), (450.0, 448.0), width=0.8)
    page.draw_line((150.0, 452.0), (450.0, 452.0), width=0.8)

    # Double-line architectural wall along left (x=148..152pt)
    page.draw_line((148.0, 150.0), (148.0, 450.0), width=0.8)
    page.draw_line((152.0, 150.0), (152.0, 450.0), width=0.8)

    # Structural plan tags (for plan-tag extraction test)
    page.insert_text((150.0, 155.0), "K1", fontsize=8)
    page.insert_text((450.0, 155.0), "K1", fontsize=8)
    page.insert_text((295.0, 155.0), "B1", fontsize=8)

    # Vector Cold Water MEP line crossing y=300pt horizontally
    page.draw_line((200.0, 300.0), (420.0, 300.0), color=(0.0, 0.3, 0.9), width=1.4)
    page.insert_text((280.0, 294.0), '2" CW', fontsize=8)

    doc.save(path)


@pytest.fixture
def bim_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(store, "PROJECTS_DIR", projects)
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(otp_users, "ROLES", tuple(set(TEST_ROSTER.values())))
    otp_users.save([
        {"email": f"{n.split()[0].lower()}@acme.test", "name": n, "role": r, "pw": ""}
        for n, r in TEST_ROSTER.items()
    ])
    pdir = projects / "p1"
    (pdir / "source").mkdir(parents=True)
    (pdir / "project.json").write_text(json.dumps({"id": "p1", "name": "IBK BIM Tower", "owner": "Pat Manager"}))

    _make_vector_arch_mep_pdf(pdir / "source" / "A101.pdf")

    # Canvas units_per_px such that meters_per_px == 0.02 exactly (page 792x612pt -> 1584x1224px -> 31.68m x 24.48m)
    upp_ft_per_px = 0.02 / M_PER_FT
    # Coordinates on A101.pdf (w_px=1584, h_px=1224, mpp=0.02 -> 1m = 50px):
    #   Grid A = 300px (6.0m), Grid B = 900px (18.0m) -> span 12.0m
    #   Grid 1 = 300px (6.0m), Grid 2 = 900px (18.0m) -> span 12.0m
    #   Beam B1 runs horizontally at y=600px (12.0m) from x=300px (6.0m) to x=900px (18.0m)
    #   MEP CW pipe runs vertically at x=600px (12.0m) from y=400px (8.0m) to y=800px (16.0m) at ceiling Z=3.20m
    #   -> Pipe crosses Beam B1 (depth=0.60m, z=[2.90, 3.50]) squarely at (12.0m, 12.0m, 3.20m)!
    ann_dir = pdir / "takeoff_canvas"
    ann_dir.mkdir(parents=True, exist_ok=True)
    (ann_dir / "annotations.json").write_text(json.dumps({
        "schema": "spline.takeoff_canvas.v1",
        "project_id": "p1",
        "rev": 1,
        "sheets": [{"sheet_id": "A101.pdf", "units_per_px": upp_ft_per_px}],
        "conditions": [
            {"id": "c_wall", "finish_tag": "W-1", "name": "Exterior Masonry Wall 200mm", "trade": "framing", "measure_type": "linear"},
            {"id": "c_door", "finish_tag": "D1", "name": "Entry Door 900x2100", "trade": "doors_windows", "measure_type": "count"},
            {"id": "c_win", "finish_tag": "W1", "name": "Window 1200x1200", "trade": "doors_windows", "measure_type": "count"},
            {"id": "c_floor", "finish_tag": "FL-1", "name": "Office Floor Tile", "trade": "flooring", "measure_type": "area"},
            {"id": "c_k1", "finish_tag": "K1", "rebar_code": "K1", "name": "Column K1 (400x400 mm)", "trade": "concrete", "measure_type": "count"},
            {"id": "c_b1", "finish_tag": "B1", "rebar_code": "B1", "name": "Beam B1 (300x600 mm)", "trade": "concrete", "measure_type": "linear"},
            {"id": "c_tb1", "finish_tag": "TB1", "rebar_code": "TB1", "name": "Tie Beam TB1 (250x500 mm)", "trade": "concrete", "measure_type": "linear"},
            {"id": "c_pc1", "finish_tag": "PC1", "rebar_code": "PC1", "name": "Footing PC1 (1500x1500x500 mm)", "trade": "concrete", "measure_type": "count"},
            {"id": "c_pl1", "finish_tag": "PL1", "rebar_code": "PL1", "name": "Slab PL1 (t=120 mm)", "trade": "concrete", "measure_type": "area"},
            {"id": "c_cw", "finish_tag": "CW-1", "name": "Cold Water Main", "trade": "plumbing", "measure_type": "linear"},
        ],
        "shapes": [
            # Perimeter architectural walls (6..18m in X, 6..18m in Y)
            {
                "id": "sh_wall_north", "sheet_id": "A101.pdf", "condition_id": "c_wall",
                "type": "polyline", "verts_norm": [[300 / 1584, 300 / 1224], [900 / 1584, 300 / 1224]],
            },
            {
                "id": "sh_wall_south", "sheet_id": "A101.pdf", "condition_id": "c_wall",
                "type": "polyline", "verts_norm": [[300 / 1584, 900 / 1224], [900 / 1584, 900 / 1224]],
            },
            # Door on north wall at x=450px (9.0m -> offset 3.0m), Window at x=750px (15.0m -> offset 9.0m)
            {
                "id": "sh_door_1", "sheet_id": "A101.pdf", "condition_id": "c_door",
                "type": "count", "verts_norm": [[450 / 1584, 300 / 1224]],
            },
            {
                "id": "sh_win_1", "sheet_id": "A101.pdf", "condition_id": "c_win",
                "type": "count", "verts_norm": [[750 / 1584, 300 / 1224]],
            },
            # Architectural floor slab
            {
                "id": "sh_floor_1", "sheet_id": "A101.pdf", "condition_id": "c_floor",
                "type": "polygon",
                "verts_norm": [
                    [300 / 1584, 300 / 1224], [900 / 1584, 300 / 1224],
                    [900 / 1584, 900 / 1224], [300 / 1584, 900 / 1224],
                ],
            },
            # Structural Columns K1 at 4 grid corners
            {
                "id": "sh_k1", "sheet_id": "A101.pdf", "condition_id": "c_k1",
                "type": "count",
                "verts_norm": [
                    [300 / 1584, 300 / 1224], [900 / 1584, 300 / 1224],
                    [300 / 1584, 900 / 1224], [900 / 1584, 900 / 1224],
                ],
            },
            # Structural Beam B1 across center y=600px (12.0m), x=300..900px (6..18m)
            {
                "id": "sh_b1", "sheet_id": "A101.pdf", "condition_id": "c_b1",
                "type": "polyline",
                "verts_norm": [[300 / 1584, 600 / 1224], [900 / 1584, 600 / 1224]],
            },
            # Structural Tie Beam TB1 along north edge y=300px
            {
                "id": "sh_tb1", "sheet_id": "A101.pdf", "condition_id": "c_tb1",
                "type": "polyline",
                "verts_norm": [[300 / 1584, 300 / 1224], [900 / 1584, 300 / 1224]],
            },
            # Structural Footing PC1 at column corners
            {
                "id": "sh_pc1", "sheet_id": "A101.pdf", "condition_id": "c_pc1",
                "type": "count",
                "verts_norm": [[300 / 1584, 300 / 1224], [900 / 1584, 900 / 1224]],
            },
            # Structural Slab PL1
            {
                "id": "sh_pl1", "sheet_id": "A101.pdf", "condition_id": "c_pl1",
                "type": "polygon",
                "verts_norm": [
                    [300 / 1584, 300 / 1224], [900 / 1584, 300 / 1224],
                    [900 / 1584, 900 / 1224], [300 / 1584, 900 / 1224],
                ],
            },
            # MEP Cold Water pipe crossing Beam B1 at x=600px, y=400..800px
            {
                "id": "sh_cw_cross", "sheet_id": "A101.pdf", "condition_id": "c_cw",
                "type": "polyline",
                "verts_norm": [[600 / 1584, 400 / 1224], [600 / 1584, 800 / 1224]],
            },
        ],
    }))

    # Persist all 5 structural rebar member types (K1, B1, TB1, PC1, PL1)
    rebar_details.save_raw("p1", None, [
        {
            "code": "K1", "type": "column", "width_mm": 400, "depth_mm": 400, "height_m": 3.5,
            "concrete_grade": "K-300 / fc' 25 MPa", "main_bars": "12D16", "stirrups_end": "Ø10-100", "stirrups_mid": "Ø10-150",
            "linked_condition_id": "c_k1",
        },
        {
            "code": "B1", "type": "beam", "width_mm": 300, "depth_mm": 600,
            "concrete_grade": "K-300 / fc' 25 MPa",
            "top_support": "6D19", "top_mid": "3D19", "bot_support": "3D19", "bot_mid": "5D19",
            "side_bars": "2D13", "stirrups_end": "Ø10-100", "stirrups_mid": "Ø10-150",
            "linked_condition_id": "c_b1",
        },
        {
            "code": "TB1", "type": "tie_beam", "width_mm": 250, "depth_mm": 500,
            "concrete_grade": "K-250 / fc' 20 MPa", "main_bars": "4D16", "stirrups_end": "Ø10-150",
            "linked_condition_id": "c_tb1",
        },
        {
            "code": "PC1", "type": "footing", "width_mm": 1500, "length_mm": 1500, "depth_mm": 500,
            "concrete_grade": "K-300 / fc' 25 MPa", "bot_x": "D16-150", "bot_y": "D16-150", "stirrups_end": "Ø10-200",
            "linked_condition_id": "c_pc1",
        },
        {
            "code": "PL1", "type": "slab", "thickness_mm": 120,
            "concrete_grade": "K-250 / fc' 20 MPa", "bot_x": "M8-150",
            "linked_condition_id": "c_pl1",
        },
    ])

    # Pre-seed an external imported Arch IFC obstacle to verify sync_obstacles_from_bim preserves it
    ifc_dir = pdir / "ifc"
    ifc_dir.mkdir(parents=True, exist_ok=True)
    (ifc_dir / "obstacles.json").write_text(json.dumps({
        "version": 1,
        "obstacles": [{
            "id": "obs_ext_arch_1",
            "ifc_class": "IfcColumn",
            "name": "External Arch Column",
            "guid": "EXT-GUID-001",
            "floor_index": 0,
            "aabb_min": [99.0, 99.0, 0.0],
            "aabb_max": [99.5, 99.5, 3.5],
            "obb": {
                "center": [99.25, 99.25, 1.75],
                "axes": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
                "half_extents": [0.25, 0.25, 1.75],
            },
            "source": "arch_ifc",
        }],
    }))

    # Seed grids in bim_model.json (simulating @levels-aligner output if bim_levels hasn't run yet)
    bim_model.save_bim("p1", {
        "levels": [
            {"index": 0, "name": "Ground Floor", "elevation_m": 0.0, "height_m": 3.5, "ceiling_height_m": 2.9, "source": "section_vision", "manual_edit": False},
            {"index": 1, "name": "Level 2", "elevation_m": 3.5, "height_m": 3.5, "ceiling_height_m": 2.9, "source": "section_vision", "manual_edit": False},
        ],
        "ground_index": 0,
        "grids": [
            {"id": "grid_x_A", "label": "A", "axis": "x", "coord_m": 6.0, "min_m": 5.0, "max_m": 19.0},
            {"id": "grid_x_B", "label": "B", "axis": "x", "coord_m": 18.0, "min_m": 5.0, "max_m": 19.0},
            {"id": "grid_y_1", "label": "1", "axis": "y", "coord_m": 6.0, "min_m": 5.0, "max_m": 19.0},
            {"id": "grid_y_2", "label": "2", "axis": "y", "coord_m": 18.0, "min_m": 5.0, "max_m": 19.0},
        ],
        "sheet_alignments": {
            "A101.pdf": {
                "sheet_id": "A101.pdf", "floor_index": 0, "floor_name": "Ground Floor",
                "origin_x_px": 0.0, "origin_y_px": 0.0, "meters_per_px": 0.02,
                "rotation_deg": 0.0, "method": "grid_vector", "matched_grids": ["A", "B", "1", "2"],
                "confidence": "high", "manual_edit": True,
            }
        },
    })

    def factory(**_):
        c = TestClient(main.app)
        c.cookies.clear()
        return c

    monkeypatch.setattr(transport, "client_factory", lambda: factory)
    client = TestClient(main.app)
    client.cookies.clear()
    import users
    client.cookies.set("spline_session", users.make_token("Pat Manager"))
    token = agent_tokens.mint("Pat Manager")
    mcp_headers = {"X-Spline-Agent-Token": token, "X-OTP-Connector": "opentakeoff-mcp/test"}
    return client, mcp_headers, projects


def test_full_bim_build_clash_patch_clear_and_unified_ifc4_export(bim_ws):
    client, _mcp_headers, projects = bim_ws

    # 1. Run 1-click POST /api/projects/p1/bim/build across all 3 disciplines
    r_build = client.post("/api/projects/p1/bim/build", json={
        "disciplines": ["architectural", "structural", "mep"],
    })
    assert r_build.status_code == 200, r_build.text
    built = r_build.json()
    assert built["project_id"] == "p1"
    assert built["rev"] >= 2

    summ = built["summary"]
    assert summ["levels"] >= 1
    assert summ["architectural"]["walls"] >= 2
    assert summ["architectural"]["openings"] >= 2  # Door D1 + Window W1 snapped onto wall
    assert summ["architectural"]["slabs"] >= 1
    assert summ["structural"]["columns"] == 4
    assert summ["structural"]["beams"] == 1
    assert summ["structural"]["tie_beams"] == 1
    assert summ["structural"]["footings"] == 2
    assert summ["structural"]["slabs"] == 1
    assert summ["mep"]["edges"] >= 1
    assert summ["obstacles"] >= 11

    bim = built["bim"]
    elements = bim["elements"]
    walls_with_openings = [e for e in elements if e["kind"] == "wall" and e["openings"]]
    assert walls_with_openings, "expected door & window openings snapped onto architectural wall"
    opening_kinds = {op["kind"] for w in walls_with_openings for op in w["openings"]}
    assert {"door", "window"} <= opening_kinds

    beam_b1 = next(e for e in elements if e["kind"] == "beam" and e["code"] == "B1")
    assert beam_b1["width_m"] == pytest.approx(0.30)
    assert beam_b1["depth_m"] == pytest.approx(0.60)
    assert beam_b1["z_offset_m"] == pytest.approx(2.90)  # 3.50 - 0.60 -> Z=[2.90, 3.50]
    assert beam_b1["rebar_code"] == "B1"

    # 2. Verify obstacles.json preserved external Arch IFC obstacle AND added BIM obstacles
    obs_raw = json.loads((projects / "p1" / "ifc" / "obstacles.json").read_text())["obstacles"]
    assert any(o["id"] == "obs_ext_arch_1" and o.get("source") == "arch_ifc" for o in obs_raw)
    assert any(o["id"] == f"bim_obs_{beam_b1['id']}" and o.get("source") == "bim_model" for o in obs_raw)
    loaded_obs = load_obstacles(projects / "p1" / "ifc" / "obstacles.json")
    assert any(o.ifc_class == "IfcBeam" for o in loaded_obs)

    # 3. POST /api/projects/p1/mep/clashes immediately catches pipe-vs-Beam B1 clash!
    r_clash1 = client.post("/api/projects/p1/mep/clashes", json={"clearance_mm": 0.0, "include_structure": True})
    assert r_clash1.status_code == 200, r_clash1.text
    clashes1 = r_clash1.json()["clashes"]
    beam_clashes = [c for c in clashes1 if c["kind"] == "clash-mep-structure" and c["obstacle_type"] == "IfcBeam"]
    assert beam_clashes, f"expected MEP-vs-Beam B1 clash, got {clashes1}"

    # 4. PATCH /api/projects/p1/bim/elements/{id} moving Beam B1 clears the clash!
    #    Move Beam B1 in Y from 12.0m to 17.5m (clear of the pipe spanning y=8..16m)
    r_patch = client.patch(f"/api/projects/p1/bim/elements/{beam_b1['id']}", json={
        "y1_m": 17.5,
        "y2_m": 17.5,
    })
    assert r_patch.status_code == 200, r_patch.text
    patched = r_patch.json()
    assert patched["element"]["y1_m"] == pytest.approx(17.5)
    assert patched["element"]["manual_edit"] is True
    assert patched["obstacles_synced"] >= 11

    r_clash2 = client.post("/api/projects/p1/mep/clashes", json={"clearance_mm": 0.0, "include_structure": True})
    assert r_clash2.status_code == 200
    clashes2 = r_clash2.json()["clashes"]
    assert not any(c["obstacle_type"] == "IfcBeam" for c in clashes2), f"expected Beam B1 clash cleared, got {clashes2}"

    # 5. Re-running POST /bim/build MUST preserve Beam B1's manual_edit position!
    r_rebuild = client.post("/api/projects/p1/bim/build", json={"disciplines": ["architectural", "structural"]})
    assert r_rebuild.status_code == 200
    beam_after = next(e for e in r_rebuild.json()["bim"]["elements"] if e["id"] == beam_b1["id"])
    assert beam_after["y1_m"] == pytest.approx(17.5)
    assert beam_after["manual_edit"] is True

    # 6. GET /api/projects/p1/bim/ifc/export -> verify EVERY IFC4 entity & Pset_IBK_StructuralRebar with ifcopenshell!
    r_ifc = client.get("/api/projects/p1/bim/ifc/export?disciplines=architectural,structural,mep")
    assert r_ifc.status_code == 200, r_ifc.text
    assert r_ifc.headers["content-type"].startswith("application/x-step")
    ifc_bytes = r_ifc.content
    assert len(ifc_bytes) > 2000

    ifc = ifcopenshell.file.from_string(ifc_bytes.decode("utf-8"))
    assert ifc.schema == "IFC4"
    assert len(ifc.by_type("IfcProject")) == 1
    assert len(ifc.by_type("IfcSite")) == 1
    assert len(ifc.by_type("IfcBuilding")) == 1
    assert len(ifc.by_type("IfcBuildingStorey")) >= 1

    # Architectural entities + void/fill topology
    walls_ifc = ifc.by_type("IfcWall")
    openings_ifc = ifc.by_type("IfcOpeningElement")
    doors_ifc = ifc.by_type("IfcDoor")
    windows_ifc = ifc.by_type("IfcWindow")
    assert len(walls_ifc) >= 2
    assert len(openings_ifc) >= 2
    assert len(doors_ifc) >= 1
    assert len(windows_ifc) >= 1
    assert len(ifc.by_type("IfcRelVoidsElement")) >= 2
    assert len(ifc.by_type("IfcRelFillsElement")) >= 2

    # Verify wall with opening tessellates cleanly via ifcopenshell.geom
    geom_settings = ifcopenshell.geom.settings()
    wall_shape = ifcopenshell.geom.create_shape(geom_settings, walls_ifc[0])
    assert len(wall_shape.geometry.verts) >= 24  # valid 3D mesh

    # Structural entities + Pset_IBK_StructuralRebar
    cols_ifc = ifc.by_type("IfcColumn")
    beams_ifc = ifc.by_type("IfcBeam")
    ftgs_ifc = ifc.by_type("IfcFooting")
    slabs_ifc = ifc.by_type("IfcSlab")
    assert len(cols_ifc) == 4
    assert len(beams_ifc) == 2  # Beam B1 + Tie Beam TB1
    assert len(ftgs_ifc) == 2
    assert len(slabs_ifc) >= 2  # Arch slab + Structural slab PL1

    col_psets = ifcopenshell.util.element.get_psets(cols_ifc[0])
    assert "Pset_IBK_StructuralRebar" in col_psets
    rp_col = col_psets["Pset_IBK_StructuralRebar"]
    assert rp_col["Code"] == "K1"
    assert rp_col["MemberType"] == "column"
    assert rp_col["ConcreteGrade"] == "K-300 / fc' 25 MPa"
    assert "12D16" in rp_col["ReinforcementSpec"]
    assert rp_col["BasisUnit"] == "m"
    assert rp_col["RebarFactorKgPerUnit"] > 15.0
    assert rp_col["RebarRatioKgPerM3"] > 100.0

    ftg_psets = ifcopenshell.util.element.get_psets(ftgs_ifc[0])
    rp_ftg = ftg_psets["Pset_IBK_StructuralRebar"]
    assert rp_ftg["Code"] == "PC1"
    assert rp_ftg["BasisUnit"] == "ea"
    assert rp_ftg["RebarKgPerM2"] > 0.0

    # Structural Grid (IfcGrid + UAxes/VAxes)
    grids_ifc = ifc.by_type("IfcGrid")
    assert len(grids_ifc) == 1
    assert {ax.AxisTag for ax in grids_ifc[0].UAxes} >= {"A", "B"}
    assert {ax.AxisTag for ax in grids_ifc[0].VAxes} >= {"1", "2"}

    # MEP Pipe Segment
    pipes_ifc = ifc.by_type("IfcPipeSegment")
    assert len(pipes_ifc) >= 1

    # Discipline filtering (?disciplines=structural omits IfcWall & IfcPipeSegment)
    r_ifc_str = client.get("/api/projects/p1/bim/ifc/export?disciplines=structural")
    assert r_ifc_str.status_code == 200
    ifc_str = ifcopenshell.file.from_string(r_ifc_str.content.decode("utf-8"))
    assert len(ifc_str.by_type("IfcColumn")) == 4
    assert len(ifc_str.by_type("IfcBeam")) == 2
    assert len(ifc_str.by_type("IfcWall")) == 0
    assert len(ifc_str.by_type("IfcPipeSegment")) == 0


def test_bim_crud_accept_delete_and_optimistic_conflict(bim_ws):
    client, _mcp_headers, projects = bim_ws

    # Upsert an unreviewed wall & an unreviewed column via PUT /bim
    r0 = client.get("/api/projects/p1/bim")
    assert r0.status_code == 200
    cur_rev = r0.json()["rev"]

    # Stale expected_rev must return 409
    r_stale = client.put("/api/projects/p1/bim", json={"expected_rev": cur_rev + 99, "elements": []})
    assert r_stale.status_code == 409

    # Save 2 unreviewed elements without passing levels/grids -> preserves existing levels & grids!
    r_put = client.put("/api/projects/p1/bim", json={
        "expected_rev": cur_rev,
        "elements": [
            {
                "id": "w_prop", "kind": "wall", "discipline": "architectural",
                "name": "Proposed Wall", "floor_index": 0,
                "x1_m": 0.0, "y1_m": 0.0, "x2_m": 5.0, "y2_m": 0.0,
                "thickness_m": 0.15, "height_m": 3.5, "reviewed": False, "manual_edit": False,
            },
            {
                "id": "c_prop", "kind": "column", "discipline": "structural",
                "name": "Proposed Col", "code": "K1", "floor_index": 0,
                "x_m": 2.5, "y_m": 2.5, "width_m": 0.4, "depth_m": 0.4, "height_m": 3.5,
                "reviewed": False, "manual_edit": False,
            },
        ],
    })
    assert r_put.status_code == 200
    data = r_put.json()
    assert len(data["levels"]) == 2
    assert len(data["grids"]) == 4
    assert data["summary"]["unreviewed"] == 2

    # Accept only architectural proposals
    r_acc = client.post("/api/projects/p1/bim/accept", json={"discipline": "architectural"})
    assert r_acc.status_code == 200
    assert r_acc.json()["accepted_count"] == 1

    got = client.get("/api/projects/p1/bim").json()
    by_id = {e["id"]: e for e in got["elements"]}
    assert by_id["w_prop"]["reviewed"] is True
    assert by_id["c_prop"]["reviewed"] is False

    # Delete c_prop -> also removed from obstacles.json
    r_del = client.delete("/api/projects/p1/bim/elements/c_prop")
    assert r_del.status_code == 200
    assert r_del.json()["deleted_id"] == "c_prop"
    obs_ids = {o["id"] for o in json.loads((projects / "p1" / "ifc" / "obstacles.json").read_text())["obstacles"]}
    assert "bim_obs_c_prop" not in obs_ids
    assert "bim_obs_w_prop" in obs_ids
    assert "obs_ext_arch_1" in obs_ids

    # Delete missing element -> 404
    assert client.delete("/api/projects/p1/bim/elements/does_not_exist").status_code == 404


def test_vector_wall_extraction_and_grid_structural_fallback(bim_ws):
    """When Canvas shapes are absent, builder extracts double-line PDF walls & grid/tag structural members."""
    client, _mcp_headers, projects = bim_ws

    # Clear Canvas shapes (keep sheets + scale calibration only)
    ann_path = projects / "p1" / "takeoff_canvas" / "annotations.json"
    ann = json.loads(ann_path.read_text())
    ann["shapes"] = []
    ann_path.write_text(json.dumps(ann))

    r = client.post("/api/projects/p1/bim/build", json={"disciplines": ["architectural", "structural"]})
    assert r.status_code == 200, r.text
    body = r.json()
    els = body["bim"]["elements"]

    # Double-line walls from A101.pdf + door/window tags D1/W1
    walls = [e for e in els if e["kind"] == "wall"]
    assert len(walls) >= 3
    assert any(w["source"] in ("pdf_vector", "cad_vector") for w in walls)
    assert any(len(w["openings"]) >= 1 for w in walls)

    # Structural members built via plan tags (K1, B1) and structural grid fallback (TB1, PC1, PL1)
    kinds = {e["kind"] for e in els if e["discipline"] == "structural"}
    assert {"column", "beam", "tie_beam", "footing", "slab"} <= kinds


def test_bim_mcp_tools_registered_and_executable(bim_ws):
    client, mcp_headers, _projects = bim_ws
    mcp_client = TestClient(main.app)
    mcp_client.cookies.clear()
    expected_bim_tools = {"bim_detect_levels", "bim_align_sheets", "bim_build_3d", "bim_export_unified_ifc"}

    assert expected_bim_tools <= set(agent_tools.BY_NAME)
    cat = mcp_client.get("/api/mcp/tools", headers=mcp_headers).json()
    by_name = {t["name"]: t for t in cat["tools"]}
    assert expected_bim_tools <= set(by_name)
    for name in expected_bim_tools:
        assert by_name[name]["stage"] in {"setup", "measure", "revise", "handoff"}
        assert tool_catalog.bundle_for(agent_tools.BY_NAME[name]) != "other"
        assert effects_for(name) is not None
        assert agent_routes.allowed(
            agent_tools.BY_NAME[name]["path"].replace("{project_id}", "p1"),
            agent_tools.BY_NAME[name]["method"],
        )

    # Execute bim_build_3d and bim_export_unified_ifc through /api/mcp/tools/{name}
    r1 = mcp_client.post(
        "/api/mcp/tools/bim_build_3d",
        json={"project_id": "p1", "arguments": {"disciplines": ["architectural", "structural", "mep"]}},
        headers=mcp_headers,
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["is_error"] is False, b1
    assert b1["json"]["summary"]["structural"]["columns"] == 4

    r2 = mcp_client.post(
        "/api/mcp/tools/bim_export_unified_ifc",
        json={"project_id": "p1", "arguments": {"disciplines": "architectural,structural,mep"}},
        headers=mcp_headers,
    )
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["is_error"] is False, b2
    assert b2["json"]["ok"] is True
    assert b2["json"]["bytes"] > 2000
    assert b2["json"]["filename"].endswith(".ifc")

    # Also exercise bim_detect_levels & bim_align_sheets via MCP
    r3 = mcp_client.post(
        "/api/mcp/tools/bim_detect_levels",
        json={"project_id": "p1", "arguments": {"force": False}},
        headers=mcp_headers,
    )
    assert r3.status_code == 200 and r3.json()["is_error"] is False, r3.text

    r4 = mcp_client.post(
        "/api/mcp/tools/bim_align_sheets",
        json={"project_id": "p1", "arguments": {"force": True}},
        headers=mcp_headers,
    )
    assert r4.status_code == 200 and r4.json()["is_error"] is False, r4.text


def test_bim_levels_routes_nonzero_grid_alignment_clash_and_auth(bim_ws):
    """End-to-end test with real bim_levels Grid A-1=(0,0) offset, manual nudge, clash detection, and auth."""
    client, _mcp_headers, _projects = bim_ws

    # 1. Force real bim_levels detect-levels + align-sheets (shifts Grid A-1 at 300px,300px -> world 0,0!)
    r_lv = client.post("/api/projects/p1/bim/detect-levels", json={"force": True})
    assert r_lv.status_code == 200, r_lv.text
    assert len(r_lv.json()["levels"]) >= 1

    r_al = client.post("/api/projects/p1/bim/align-sheets", json={"force": True})
    assert r_al.status_code == 200, r_al.text
    al_data = r_al.json()
    assert "A101.pdf" in al_data["sheet_alignments"]
    a101_align = al_data["sheet_alignments"]["A101.pdf"]
    # Grid A=150pt(300px), 1=150pt(300px) -> origin_x_px ~ 300, origin_y_px ~ 300
    assert a101_align["origin_x_px"] == pytest.approx(300.0, abs=10.0)
    assert a101_align["origin_y_px"] == pytest.approx(300.0, abs=10.0)

    # 2. Build 3D BIM under non-zero grid alignment -> Beam B1 is at world y=6.0m (0..12m in X),
    #    while MEP pipe is stored in sheet px (600px, 400..800px).
    #    sync_obstacles_from_bim transforms Beam B1 into M101/A101 sheet-SI frame so clash.py catches it!
    r_build = client.post("/api/projects/p1/bim/build", json={"disciplines": ["architectural", "structural", "mep"]})
    assert r_build.status_code == 200, r_build.text
    assert r_build.json()["summary"]["clashes"]["mep_structure"] >= 1

    # 3. Manual sheet offset nudge via PUT /bim/align-sheets/{sheet_id}
    r_nudge = client.put("/api/projects/p1/bim/align-sheets/A101.pdf", json={"dx_m": 0.5, "dy_m": -0.25})
    assert r_nudge.status_code == 200, r_nudge.text
    assert r_nudge.json()["alignment"]["manual_edit"] is True

    # 4. Read-only seat (Olive Owner) can GET /bim & export IFC, but gets 403 on write routes
    import users
    ro_client = TestClient(main.app)
    ro_client.cookies.set("spline_session", users.make_token("Olive Owner"))
    assert ro_client.get("/api/projects/p1/bim").status_code == 200
    assert ro_client.get("/api/projects/p1/bim/ifc/export").status_code == 200
    assert ro_client.post("/api/projects/p1/bim/build", json={}).status_code == 403
    assert ro_client.post("/api/projects/p1/bim/accept", json={}).status_code == 403

