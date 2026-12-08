"""Tests for Wave 4:
1. Plan-to-MEP Local Extraction Bridge (`mep_plan_bridge.py`)
2. Offline Windows ODAFileConverter DWG -> DXF (`dwg_converter.py`) + `cad_to_pdf.py` `.dwg` hook
3. 22 MEP & Bidirectional IFC4 MCP/Assistant Tools (`mep_mcp_tools.py`)
4. Dependency & License Manifest (`requirements.txt`, `desktop/requirements-desktop.in`)
"""
from __future__ import annotations

import base64
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import ezdxf
import ifcopenshell
import ifcopenshell.api
import numpy as np
import pytest
from fastapi.testclient import TestClient

import agent_core.mcp as core_mcp
import agent_runtime.transport as transport
import agent_tokens
import agent_tools
import cad_to_pdf
import config
import dwg_converter
import main
import mep_api
import mep_plan_bridge
import otp_users
import plan_reading
import store
from agent_runtime import agent_routes, tool_catalog
from agent_runtime.tool_effects import effects_for
from conftest import TEST_ROSTER
from mep_engine.geometry.building import Floor
from mep_engine.units import Length

FIXTURES = Path(__file__).parent / "fixtures" / "isystem_oracles"
ROOT = Path(__file__).resolve().parents[2]


# ── Helpers ─────────────────────────────────────────────────────────────────

def _make_vector_plan_pdf(path: Path) -> None:
    """Create a synthetic vector PDF with labelled CW, SAN, SA runs and column grids A, B, 1, 2."""
    import pdf_fixtures as pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=792.0, height=612.0)

    # Column grid lines & bubbles (v at x=150, 400; h at y=150, 400)
    # Bubble circles + labels outside plan region
    for gx, lbl in ((150.0, "A"), (400.0, "B")):
        page.draw_line((gx, 90.0), (gx, 520.0), width=0.3)
        page.draw_circle((gx, 72.0), 12.0, width=0.5)
        page.insert_text((gx - 4.0, 76.0), lbl, fontsize=10)
    for gy, lbl in ((150.0, "1"), (400.0, "2")):
        page.draw_line((90.0, gy), (650.0, gy), width=0.3)
        page.draw_circle((72.0, gy), 12.0, width=0.5)
        page.insert_text((68.0, gy + 4.0), lbl, fontsize=10)

    # Vector MEP pipe/duct runs (blue CW, green SAN, orange SA)
    page.draw_line((180.0, 200.0), (360.0, 200.0), color=(0.0, 0.3, 0.9), width=1.2)
    page.draw_line((360.0, 200.0), (360.0, 320.0), color=(0.0, 0.3, 0.9), width=1.2)
    page.insert_text((240.0, 194.0), '2" CW', fontsize=8)

    page.draw_line((180.0, 260.0), (420.0, 260.0), color=(0.0, 0.6, 0.2), width=1.4)
    page.insert_text((260.0, 254.0), '4" SAN', fontsize=8)

    page.draw_line((200.0, 350.0), (500.0, 350.0), color=(0.9, 0.4, 0.0), width=1.6)
    page.insert_text((310.0, 344.0), '16x12 SA', fontsize=8)

    doc.save(path)


def _make_synthetic_arch_ifc_bytes() -> bytes:
    f = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="Test Tower")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "MILLIMETERS"})
    ctx = ifcopenshell.api.run("context.add_context", f, context_type="Model")
    body = ifcopenshell.api.run(
        "context.add_context", f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=ctx
    )
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="Bldg")
    st_l1 = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1")
    st_l1.Elevation = 0.0
    st_l2 = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="L2")
    st_l2.Elevation = 3500.0
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=proj, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[bldg])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=bldg, products=[st_l1, st_l2])

    # Structural beam at y=4000mm, z=3050..3450mm
    beam = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBeam", name="Beam B1")
    ifcopenshell.api.run("spatial.assign_container", f, relating_structure=st_l1, products=[beam])
    p2d = f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((6000.0, 200.0)))
    prof = f.createIfcRectangleProfileDef("AREA", None, p2d, 12000.0, 400.0)
    pos3d = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 0.0, 0.0)))
    solid = f.createIfcExtrudedAreaSolid(prof, pos3d, f.createIfcDirection((0.0, 0.0, 1.0)), 400.0)
    rep = f.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])
    ifcopenshell.api.run("geometry.assign_representation", f, product=beam, representation=rep)
    mat = np.eye(4, dtype=float)
    mat[1, 3] = 3800.0
    mat[2, 3] = 3050.0
    ifcopenshell.api.run("geometry.edit_object_placement", f, product=beam, matrix=mat, is_si=False)

    # Space
    sp = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSpace", name="Office 101")
    sp.LongName = "Office 101"
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=st_l1, products=[sp])
    p2d_s = f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((3000.0, 3000.0)))
    prof_s = f.createIfcRectangleProfileDef("AREA", None, p2d_s, 6000.0, 6000.0)
    solid_s = f.createIfcExtrudedAreaSolid(prof_s, pos3d, f.createIfcDirection((0.0, 0.0, 1.0)), 3000.0)
    rep_s = f.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid_s])
    ifcopenshell.api.run("geometry.assign_representation", f, product=sp, representation=rep_s)
    mat_s = np.eye(4, dtype=float)
    ifcopenshell.api.run("geometry.edit_object_placement", f, product=sp, matrix=mat_s, is_si=False)
    return f.to_string().encode("utf-8")


@pytest.fixture
def mcp_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(store, "PROJECTS_DIR", projects)
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(otp_users, "ROLES", tuple(set(TEST_ROSTER.values())))
    otp_users.save([
        {"email": f"{n.split()[0].lower()}@acme.test", "name": n, "role": r, "pw": ""}
        for n, r in TEST_ROSTER.items()
    ])
    (projects / "p1" / "source").mkdir(parents=True)
    (projects / "p1" / "project.json").write_text(json.dumps({"id": "p1", "name": "BIM Tower", "owner": "Pat Manager"}))
    _make_vector_plan_pdf(projects / "p1" / "source" / "M101.pdf")
    ann_dir = projects / "p1" / "takeoff_canvas"
    ann_dir.mkdir(parents=True, exist_ok=True)
    (ann_dir / "annotations.json").write_text(json.dumps({
        "schema": "spline.takeoff_canvas.v1",
        "project_id": "p1",
        "rev": 1,
        "sheets": [{"sheet_id": "M101.pdf", "units_per_px": 0.05}],
        "conditions": [
            {"id": "c_lav", "finish_tag": "P-1", "name": "Lavatory", "trade": "plumbing", "measure_kind": "count"},
            {"id": "c_rec", "finish_tag": "E-1", "name": "Duplex Receptacle", "trade": "electrical", "measure_kind": "count"},
            {"id": "c_cw", "finish_tag": "CW-1", "name": "Cold Water Main", "trade": "plumbing", "measure_kind": "linear"},
        ],
        "shapes": [
            {
                "id": "sh_lav1", "sheet_id": "M101.pdf", "condition_id": "c_lav",
                "type": "count", "measure_role": "count", "verts_norm": [[0.25, 0.35], [0.30, 0.35]],
                "origin": {"method": "trade_takeoff"},
            },
            {
                "id": "sh_rec1", "sheet_id": "M101.pdf", "condition_id": "c_rec",
                "type": "count", "measure_role": "count", "verts_norm": [[0.40, 0.45], [0.45, 0.45], [0.50, 0.45]],
                "origin": {"method": "symbol_sweep"},
            },
            {
                "id": "sh_cw1", "sheet_id": "M101.pdf", "condition_id": "c_cw",
                "type": "polyline", "measure_role": "linear", "verts_norm": [[0.15, 0.25], [0.55, 0.25]],
            },
        ],
    }))

    def factory(**_):
        c = TestClient(main.app)
        c.cookies.clear()
        return c

    monkeypatch.setattr(transport, "client_factory", lambda: factory)
    client = TestClient(main.app)
    client.cookies.clear()
    token = agent_tokens.mint("Pat Manager")
    headers = {"X-Spline-Agent-Token": token, "X-OTP-Connector": "opentakeoff-mcp/test"}
    return client, headers, projects


# ── 1. Plan-to-MEP Local Extraction Bridge ──────────────────────────────────

def test_linear_system_mapping_covers_all_10_services():
    expected = {
        "CW": "coldWater", "DCW": "coldWater",
        "HW": "hotWater", "DHW": "hotWater", "HWR": "hotWater",
        "SAN": "drainage", "SS": "drainage", "W": "drainage",
        "V": "vent", "VTR": "vent",
        "ST": "rainwater", "SD": "rainwater", "RL": "rainwater", "STORM": "rainwater",
        "SA": "duct",
        "RA": "returnAir",
        "EA": "exhaust", "KEX": "exhaust", "GEX": "exhaust",
        "SP": "fireSprinkler", "FP": "fireSprinkler", "FS": "fireSprinkler",
        "FH": "fireHydrant",
    }
    for abbr, svc in expected.items():
        assert mep_plan_bridge.map_linear_system(abbr) == svc


def test_propose_runs_from_linear_networks_is_idempotent_and_preserves_manual(mcp_ws):
    client, headers, projects = mcp_ws
    # Seed a manual node & edge first
    r = client.put("/api/projects/p1/mep", json={
        "network": {
            "nodes": [{"id": "manual_n1", "sheetId": "M101.pdf", "x": 100.0, "y": 100.0, "floor": 0, "role": "main"}],
            "edges": [],
        }
    }, headers=headers)
    assert r.status_code == 200

    res1 = mep_plan_bridge.propose_runs_from_linear_networks("p1", "M101.pdf", min_pt=10.0)
    assert res1["proposed_edges"] >= 3
    assert {"coldWater", "drainage", "duct"} <= set(res1["services_detected"])
    assert res1["reviewed"] is False

    cur1 = mep_api._read_model("p1")["mechx"]
    nodes1 = cur1["network"]["nodes"]
    edges1 = cur1["network"]["edges"]
    assert any(n["id"] == "manual_n1" for n in nodes1)
    assert all(e["reviewed"] is False and e["origin"]["method"] == "mep_plan_bridge" for e in edges1)

    # Re-run is idempotent and keeps manual node intact
    res2 = mep_plan_bridge.propose_runs_from_linear_networks("p1", "M101.pdf", min_pt=10.0)
    assert res2["proposed_edges"] == res1["proposed_edges"]
    cur2 = mep_api._read_model("p1")["mechx"]
    assert len(cur2["network"]["edges"]) == len(edges1)
    assert any(n["id"] == "manual_n1" for n in cur2["network"]["nodes"])


def test_propose_grids_from_sheet_reads_and_normalizes_local_pdf_grids(mcp_ws):
    client, headers, _projects = mcp_ws
    # Add a manual grid line C
    r = client.put("/api/projects/p1/mep", json={
        "grids": [{"id": "manual_gC", "sheetId": "M101.pdf", "axis": "col", "pos": 1100.0, "label": "C"}]
    }, headers=headers)
    assert r.status_code == 200
    res = mep_plan_bridge.propose_grids_from_sheet("p1", "M101.pdf")
    assert res["proposed_grids"] >= 4
    labels = {g["label"] for g in res["grids"]}
    assert {"A", "B", "1", "2"} <= labels
    mechx = mep_api._read_model("p1")["mechx"]
    grid_by_id = {g["id"]: g for g in mechx["gridLines"]}
    assert "manual_gC" in grid_by_id
    proposed = [g for g in mechx["gridLines"] if g["id"] != "manual_gC"]
    assert all(g["reviewed"] is False and g["origin"]["source"] == "grids" for g in proposed)


def test_propose_risers_from_diagram_stages_level_hints_and_vertical_risers(mcp_ws):
    _client, _h, _projects = mcp_ws
    synthetic_diagrams = [{
        "title": "DOMESTIC WATER RISER DIAGRAM",
        "levels": [
            {"key": "L0", "y": 500.0},
            {"key": "L1", "y": 400.0},
            {"key": "L2", "y": 300.0},
            {"key": "ROOF", "y": 200.0},
        ],
        "risers": [{
            "x": 220.0,
            "y_top": 200.0,
            "y_bottom": 500.0,
            "pieces": [
                {"system": "CW", "size": '2"', "y_top": 200.0, "y_bottom": 500.0, "storeys": {"L0": 1.0, "L1": 1.0, "L2": 1.0}},
                {"system": "SAN", "size": '4"', "y_top": 300.0, "y_bottom": 500.0, "storeys": {"L0": 1.0, "L1": 1.0}},
            ],
        }],
    }]
    res = mep_plan_bridge.propose_risers_from_diagram(
        "p1",
        "M101.pdf",
        apply_level_hints=True,
        diagrams_result=synthetic_diagrams,
        storey_heights_ft={"L0": 12.0, "L1": 11.5, "L2": 11.5},
    )
    assert res["proposed_edges"] == 2
    assert set(res["systems_detected"]) == {"coldWater", "drainage"}
    hints = res["building_level_hints"]
    assert hints["ground_index"] == 1
    assert [f["name"] for f in hints["floors"]] == ["B1", "L1", "L2"]
    mechx = mep_api._read_model("p1")["mechx"]
    riser_edges = [e for e in mechx["network"]["edges"] if e.get("kind") == "riser"]
    assert len(riser_edges) == 2
    assert all(e["reviewed"] is False for e in riser_edges)


def test_propose_devices_local_only_and_strict_paid_schedule_gate(mcp_ws, monkeypatch):
    _client, _h, _projects = mcp_ws
    # Local-only mode succeeds without plan_reading
    monkeypatch.setattr(plan_reading, "allowed", lambda: False)
    res = mep_plan_bridge.propose_devices_from_annotations_or_schedules("p1", sheet_id="M101.pdf")
    assert res["source_mode"] == "local_annotations_only"
    assert res["proposed_nodes"] == 2
    assert res["proposed_circuits"] == 1
    mechx = mep_api._read_model("p1")["mechx"]
    doc = mep_api._validate_mechx(mep_api.effective_mechx("p1", mechx, mep_plan_bridge.bridge.read_project_annotations("p1")))
    assert len(doc.electrical.panels) == 1
    assert doc.electrical.panels[0].circuits[0].points == 3

    # Explicit indexed-schedule request never silently degrades when locked
    import kentucky_ai
    with pytest.raises(kentucky_ai.PaidFeatureLocked):
        mep_plan_bridge.propose_devices_from_annotations_or_schedules(
            "p1", sheet_id="M101.pdf", include_indexed_schedules=True
        )


# ── 2. Offline Windows ODAFileConverter DWG -> DXF + cad_to_pdf hook ────────

def test_oda_dwg_converter_resolution_order_and_args(tmp_path: Path):
    env_bin = str(tmp_path / "env" / "ODAFileConverter.exe")
    bundled_bin = str(tmp_path / "app" / "oda" / "ODAFileConverter.exe")
    pf_old = r"C:\Program Files\ODA\ODAFileConverter 24.1.0\ODAFileConverter.exe"
    pf_new = r"C:\Program Files\ODA\ODAFileConverter 25.4.0\ODAFileConverter.exe"
    existing = {env_bin, bundled_bin, pf_old, pf_new}

    # 1. ODA_CONVERTER env wins
    got1 = dwg_converter.OdaDwgConverter.resolve_binary(
        environ={"ODA_CONVERTER": env_bin},
        app_dir=str(tmp_path / "app"),
        exists=lambda p: p in existing,
        extra_candidates=[pf_new, pf_old],
        is_windows=True,
    )
    assert got1 == env_bin

    # 2. Bundled {app}/oda/ODAFileConverter.exe beats Program Files
    got2 = dwg_converter.OdaDwgConverter.resolve_binary(
        environ={},
        app_dir=str(tmp_path / "app"),
        exists=lambda p: p in existing,
        extra_candidates=[pf_new, pf_old],
        is_windows=True,
    )
    assert got2 == bundled_bin

    # 3. Windows Program Files auto-detection picks newest version folder first
    cands = dwg_converter.OdaDwgConverter.system_oda_candidates(
        is_windows=True,
        environ={"ProgramFiles": r"C:\Program Files"},
        list_subdirs=lambda d: [r"C:\Program Files\ODA\ODAFileConverter 24.1.0", r"C:\Program Files\ODA\ODAFileConverter 25.4.0"]
        if d == r"C:\Program Files\ODA" else [],
    )
    assert cands[0] == pf_new and cands[1] == pf_old
    got3 = dwg_converter.OdaDwgConverter.resolve_binary(
        environ={},
        app_dir=str(tmp_path / "empty"),
        exists=lambda p: p in {pf_old, pf_new},
        extra_candidates=cands,
        is_windows=True,
    )
    assert got3 == pf_new

    # 4. PATH fallback
    got4 = dwg_converter.OdaDwgConverter.resolve_binary(
        environ={},
        app_dir=str(tmp_path / "empty"),
        exists=lambda _p: False,
        extra_candidates=[],
        is_windows=True,
        which=lambda exe: f"/usr/local/bin/{exe}",
    )
    assert got4 == "/usr/local/bin/ODAFileConverter.exe"

    assert dwg_converter.OdaDwgConverter.oda_args("/in", "/out") == [
        "/in", "/out", "ACAD2018", "DXF", "0", "1", "*.DWG"
    ]


def test_oda_dwg_converter_and_cad_to_pdf_hook_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Create a fake ODAFileConverter script that writes a real DXF with live CAD text
    fake_oda = tmp_path / "fake_oda.py"
    fake_oda.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "import ezdxf\n"
        "in_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2])\n"
        "for f in in_dir.glob('*.dwg'):\n"
        "    if b'FAIL' in f.read_bytes():\n"
        "        sys.exit(2)\n"
        "    doc = ezdxf.new('R2010')\n"
        "    msp = doc.modelspace()\n"
        "    msp.add_line((0, 0), (100, 0))\n"
        "    msp.add_text('ODA DWG TEST', dxfattribs={'height': 5}).set_placement((10, 10))\n"
        "    doc.saveas(out_dir / f'{f.stem}.dxf')\n"
    )
    wrapper = tmp_path / ("ODAFileConverter.bat" if os.name == "nt" else "ODAFileConverter")
    wrapper.write_text(f"#!/usr/bin/env python3\nimport runpy, sys\nsys.argv[0] = {str(fake_oda)!r}\nrunpy.run_path({str(fake_oda)!r}, run_name='__main__')\n")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)

    dwg_file = tmp_path / "plan.dwg"
    dwg_file.write_bytes(b"AC1032FAKE")
    out_dir = tmp_path / "out"

    monkeypatch.setenv("ODA_CONVERTER", str(wrapper))
    res = dwg_converter.OdaDwgConverter().to_dxf(dwg_file, out_dir)
    assert res.is_ok and res.dxf_path is not None
    assert "dxf_" in Path(res.dxf_path).parent.name

    # Stale DXF guard: failing reconversion of same DWG path must fail cleanly
    dwg_file.write_bytes(b"FAIL")
    res_fail = dwg_converter.OdaDwgConverter().to_dxf(dwg_file, out_dir)
    assert res_fail.status == dwg_converter.DwgConvertStatus.failed

    # cad_to_pdf.convert .dwg hook converts DWG -> DXF -> vector PDF with live text
    dwg_file.write_bytes(b"AC1032GOOD")
    pdf_out = tmp_path / "plan.pdf"
    rep = cad_to_pdf.convert(str(dwg_file), str(pdf_out))
    assert rep["converted_from"] == "dwg"
    assert pdf_out.is_file() and pdf_out.read_bytes().startswith(b"%PDF-")

    # Missing converter returns converter_not_found cleanly
    monkeypatch.delenv("ODA_CONVERTER", raising=False)
    monkeypatch.setattr(dwg_converter.OdaDwgConverter, "resolve_binary", staticmethod(lambda **_kw: None))
    missing = dwg_converter.OdaDwgConverter().to_dxf(dwg_file, out_dir)
    assert missing.status == dwg_converter.DwgConvertStatus.converter_not_found


# ── 3. All 22 MEP & Bidirectional IFC4 MCP Tools ─────────────────────────────

EXPECTED_MEP_TOOLS = {
    "mep_get_summary",
    "mep_list_issues",
    "mep_list_clashes",
    "mep_get_panel_schedule",
    "mep_get_equipment_schedule",
    "mep_get_bom",
    "mep_get_riser_layout",
    "mep_get_electrical_sld",
    "mep_propose_building_levels",
    "mep_propose_rooms",
    "mep_propose_network_runs",
    "mep_propose_elevation_offset",
    "mep_propose_electrical_panels",
    "mep_propose_from_takeoff",
    "mep_propose_from_plan_vectors",
    "mep_propose_bom_to_estimate",
    "mep_solve",
    "mep_sync_electrical_duties",
    "mep_import_mechx",
    "mep_import_ifc",
    "mep_export_ifc",
    "mep_export_calc_report",
}


def test_all_22_mep_tools_registered_in_catalog_bundles_stages_and_routes(mcp_ws):
    client, headers, _projects = mcp_ws
    assert len(EXPECTED_MEP_TOOLS) == 22
    assert EXPECTED_MEP_TOOLS <= set(agent_tools.BY_NAME)

    cat = client.get("/api/mcp/tools", headers=headers).json()
    by_name = {t["name"]: t for t in cat["tools"]}
    assert EXPECTED_MEP_TOOLS <= set(by_name)
    for name in EXPECTED_MEP_TOOLS:
        assert by_name[name]["stage"] in {"setup", "measure", "revise", "handoff"}
        assert tool_catalog.bundle_for(agent_tools.BY_NAME[name]) != "other"
        assert effects_for(name) is not None
        assert agent_routes.allowed(
            agent_tools.BY_NAME[name]["path"].replace("{project_id}", "p1"),
            agent_tools.BY_NAME[name]["method"],
        )


def test_mep_mcp_tools_full_bim_clash_solve_estimate_export_flow(mcp_ws):
    client, headers, _projects = mcp_ws

    def call(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        r = client.post(
            f"/api/mcp/tools/{name}",
            json={"project_id": "p1", "arguments": args or {}},
            headers=headers,
        )
        assert r.status_code == 200, (name, r.text)
        body = r.json()
        assert body["is_error"] is False, (name, body)
        return body["json"]

    # 1. Import architectural IFC (creates storeys, space, Beam B1 at y=3.8..4.2m z=3.05..3.45m, GLBs, floor cuts)
    arch_b64 = base64.b64encode(_make_synthetic_arch_ifc_bytes()).decode("ascii")
    imp_arch = call("mep_import_ifc", {"kind": "arch", "ifc_base64": arch_b64, "meters_per_pixel": 0.02})
    assert imp_arch["rooms_imported"] == 1
    assert imp_arch["obstacles_count"] >= 1
    assert imp_arch["glbs_generated"] == [0, 1]

    # 2. Propose building levels, rooms, network runs (pipe crossing Beam B1 at z=3.20m), and panel
    lvl = call("mep_propose_building_levels", {
        "floors": [{"name": "L1", "height_m": 3.5}, {"name": "L2", "height_m": 3.5}],
        "sheet_floors": {"M101.pdf": 0},
    })
    assert lvl["reviewed"] is False

    rms = call("mep_propose_rooms", {
        "rooms": [{"id": "rm_101", "sheet_id": "M101.pdf", "ax": 100, "ay": 100, "bx": 300, "by": 300, "room_type": "office", "name": "Office 101"}],
    })
    assert rms["proposed_rooms"] == 1 and rms["reviewed"] is False

    # Beam B1 in IFC was placed at y_ifc=3.8..4.2m -> sheet_m y = oy_top_m - y_ifc.
    # Let's read the obstacle bounding box from mep_model/ifc or use arch space coords:
    # Beam B1 local y=3.8..4.2m inside 6m space (0..6m), so sheet_y_m = 6.0 - 4.0 = 2.0m -> at mpp=0.02, y_px=100px!
    runs = call("mep_propose_network_runs", {
        "nodes": [
            {"id": "cw_plant", "sheet_id": "M101.pdf", "x": 50.0, "y": 50.0, "floor": 0, "role": "plant", "component": "pump"},
            {"id": "cw_m1", "sheet_id": "M101.pdf", "x": 150.0, "y": 50.0, "floor": 0, "role": "main"},
            {"id": "cw_m2", "sheet_id": "M101.pdf", "x": 150.0, "y": 250.0, "floor": 0, "role": "main"},
            {"id": "cw_fx", "sheet_id": "M101.pdf", "x": 200.0, "y": 250.0, "floor": 0, "role": "fixture", "fixture": "lavatory"},
        ],
        "edges": [
            {"id": "e_sup", "from": "cw_plant", "to": "cw_m1", "service": "coldWater"},
            {"id": "e_cross", "from": "cw_m1", "to": "cw_m2", "service": "coldWater"},
            {"id": "e_br", "from": "cw_m2", "to": "cw_fx", "service": "coldWater"},
        ],
    })
    assert runs["proposed_nodes"] == 4 and runs["proposed_edges"] == 3 and runs["reviewed"] is False

    ep = call("mep_propose_electrical_panels", {
        "panels": [{
            "id": "mdp_1", "name": "MDP-1", "system": "threePhase", "voltage": 400, "floor_index": 0,
            "circuits": [{"id": "c_ltg", "name": "Lighting L1", "load_w": 1200, "points": 10, "length_m": 25, "phases": 1, "load_kind": "lighting"}],
        }],
    })
    assert ep["proposed_panels"] == 1 and ep["reviewed"] is False

    # 3. Detect Beam B1 clash -> duck pipe under beam -> re-check clashes cleared!
    clashes1 = call("mep_list_clashes", {"clearance_mm": 25.0})
    assert any(c["kind"] == "clash-mep-structure" and c["obstacle_type"] == "IfcBeam" for c in clashes1["clashes"])

    off = call("mep_propose_elevation_offset", {
        "offsets": [
            {"node_id": "cw_m1", "z_offset_m": -0.45, "reason": "Duck under Beam B1"},
            {"node_id": "cw_m2", "z_offset_m": -0.45, "reason": "Duck under Beam B1"},
        ]
    })
    assert len(off["updated"]) == 2 and off["reviewed"] is False

    clashes2 = call("mep_list_clashes", {"clearance_mm": 0.0})
    assert not any(c["obstacle_type"] == "IfcBeam" for c in clashes2["clashes"])

    # 4. Propose from takeoff & local plan vectors
    t_seed = call("mep_propose_from_takeoff", {"trades": ["plumbing"]})
    assert t_seed["seeded"]["edges"] >= 1 or t_seed["seeded"]["nodes"] >= 1

    pv = call("mep_propose_from_plan_vectors", {"sheet_id": "M101.pdf", "mode": "all"})
    assert pv["reviewed"] is False and "runs" in pv["results"] and "grids" in pv["results"]

    # 5. Solve, sync duties, inspect all read views
    sol = call("mep_solve", {"sync_duties": True})
    assert "bom_rows" in sol and len(sol["bom_rows"]) > 0

    synced = call("mep_sync_electrical_duties", {})
    assert synced["panels"] >= 1

    summ = call("mep_get_summary", {"include_elements": True})
    assert summ["pending_proposals"]["total"] > 0

    issues = call("mep_list_issues", {})
    assert "issues" in issues

    psched = call("mep_get_panel_schedule", {})
    assert "electrical" in psched

    esched = call("mep_get_equipment_schedule", {})
    assert "equipment_nodes" in esched

    bom = call("mep_get_bom", {})
    assert bom["total_rows"] > 0

    riser = call("mep_get_riser_layout", {})
    assert "riser_layout" in riser

    sld = call("mep_get_electrical_sld", {})
    assert "electrical_sld_layout" in sld

    # 6. Push BOM to estimate (pending isystem_mep_v1 proposals)
    push = call("mep_propose_bom_to_estimate", {"propose": True})
    assert push["propose"] is True and len(push["added"]) > 0

    # 7. Export IFC4 & Calc Report (md + pdf)
    exp_ifc = call("mep_export_ifc", {})
    assert exp_ifc["ok"] is True and exp_ifc["bytes"] > 500 and exp_ifc["filename"].endswith(".ifc")

    exp_md = call("mep_export_calc_report", {"format": "md", "lang": "bilingual"})
    assert exp_md["ok"] is True and exp_md["bytes"] > 200 and exp_md["filename"].endswith(".md")

    exp_pdf = call("mep_export_calc_report", {"format": "pdf", "lang": "en"})
    assert exp_pdf["ok"] is True and exp_pdf["bytes"] > 1000 and exp_pdf["filename"].endswith(".pdf")

    # 8. Import .mechx fixture
    house = json.loads((FIXTURES / "house.mechx.json").read_text())
    imp_m = call("mep_import_mechx", {"mechx": house, "solve": True})
    assert imp_m["decoded"]["nodes"] > 0 and "solve" in imp_m


def test_requirements_include_ifcopenshell_and_trimesh():
    req_txt = (ROOT / "backend" / "requirements.txt").read_text()
    desk_in = (ROOT / "desktop" / "requirements-desktop.in").read_text()
    assert "ifcopenshell>=0.8.0" in req_txt
    assert "trimesh>=4.0" in req_txt
    assert "ifcopenshell>=0.8.0" in desk_in
    assert "trimesh>=4.0" in desk_in
