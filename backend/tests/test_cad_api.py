"""End-to-end integration tests for the native CAD API router (`cad_api`), Canvas CAD integration,
document removal/restore, `sheet_image` CAD adapters, `local_plan_indexer` CAD ingestion,
and `bim_levels` / `bim_builder` native `.cad` 3D BIM + IFC4 synthesis.
"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import ezdxf
import ifcopenshell
import pytest
from fastapi.testclient import TestClient

import bim_builder
import bim_levels
import cad_scene
import config
import local_plan_indexer as lpi
import main
import otp_users
import plan_index
import rebar_details
import sheet_image
import store
import users
from conftest import TEST_ROSTER, put_ann
from export_units import M_PER_FT


def _make_arch_struct_dxf_bytes() -> bytes:
    """Create a realistic mm-unit architectural + structural DXF with grid bubbles, double-line walls,
    door/window tags, and rebar tags (K1, B1) — zero real customer data."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()

    # Outer border frame (1:100 ISO A1 in mm: 84100 x 59400)
    msp.add_lwpolyline([(0, 0), (84100, 0), (84100, 59400), (0, 59400)], close=True, dxfattribs={"layer": "A-BORDER"})

    # Structural grids: X grids A=10000, B=30000; Y grids 1=15000, 2=45000
    for gx, lbl in ((10000.0, "A"), (30000.0, "B")):
        msp.add_line((gx, 6000.0), (gx, 52000.0), dxfattribs={"layer": "S-GRID"})
        msp.add_circle((gx, 53500.0), radius=1200.0, dxfattribs={"layer": "S-GRID"})
        msp.add_text(lbl, dxfattribs={"height": 900.0, "layer": "S-GRID"}).set_placement((gx - 250.0, 53100.0))
    for gy, lbl in ((15000.0, "1"), (45000.0, "2")):
        msp.add_line((5000.0, gy), (50000.0, gy), dxfattribs={"layer": "S-GRID"})
        msp.add_circle((3500.0, gy), radius=1200.0, dxfattribs={"layer": "S-GRID"})
        msp.add_text(lbl, dxfattribs={"height": 900.0, "layer": "S-GRID"}).set_placement((3250.0, gy - 400.0))

    # Double-line architectural walls on A-WALL (200mm thick along Y=45000 and Y=15000)
    msp.add_line((10000.0, 44900.0), (30000.0, 44900.0), dxfattribs={"layer": "A-WALL"})
    msp.add_line((10000.0, 45100.0), (30000.0, 45100.0), dxfattribs={"layer": "A-WALL"})
    msp.add_line((10000.0, 14900.0), (30000.0, 14900.0), dxfattribs={"layer": "A-WALL"})
    msp.add_line((10000.0, 15100.0), (30000.0, 15100.0), dxfattribs={"layer": "A-WALL"})

    # Door & window tags near north wall
    msp.add_text("D1", dxfattribs={"height": 500.0, "layer": "A-DOOR"}).set_placement((15000.0, 45300.0))
    msp.add_text("W1", dxfattribs={"height": 500.0, "layer": "A-GLAZ"}).set_placement((24000.0, 45300.0))

    # Structural tags & title block text
    msp.add_text("K1", dxfattribs={"height": 500.0, "layer": "S-COLS"}).set_placement((10000.0, 45200.0))
    msp.add_text("K1", dxfattribs={"height": 500.0, "layer": "S-COLS"}).set_placement((30000.0, 45200.0))
    msp.add_text("B1", dxfattribs={"height": 500.0, "layer": "S-BEAM"}).set_placement((20000.0, 15200.0))
    msp.add_text("GROUND FLOOR PLAN", dxfattribs={"height": 1200.0, "layer": "A-ANNO"}).set_placement((55000.0, 4000.0))
    msp.add_text("A-101", dxfattribs={"height": 1500.0, "layer": "A-ANNO"}).set_placement((76000.0, 2000.0))

    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


@pytest.fixture
def cad_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(plan_index, "schedule", lambda pid: None)
    monkeypatch.setattr(otp_users, "ROLES", tuple(set(TEST_ROSTER.values())))
    otp_users.save([
        {"email": f"{n.split()[0].lower()}@acme.test", "name": n, "role": r, "pw": ""}
        for n, r in TEST_ROSTER.items()
    ])
    pdir = tmp_path / "p1"
    (pdir / "source").mkdir(parents=True)
    (pdir / "project.json").write_text(
        json.dumps({"id": "p1", "name": "Maple CAD Plaza", "owner": "Pat Manager", "source_files": []}),
        encoding="utf-8",
    )
    client = TestClient(main.app)
    return client, tmp_path


def test_create_get_put_patch_and_conflict_on_native_cad_sheets(cad_ws):
    client, tmp_path = cad_ws

    # 1. Create a blank native CAD sheet (mm)
    r_create = client.post(
        "/api/projects/p1/cad/sheets",
        json={
            "name": "Level 1 Drafting",
            "units_code": "mm",
            "sheet_no": "A-101",
            "sheet_title": "LEVEL 1 FLOOR PLAN",
            "layout": "A-101",
        },
    )
    assert r_create.status_code == 200, r_create.text
    created = r_create.json()
    sheet_id = created["sheet_id"]
    assert sheet_id == "Level_1_Drafting.cad" or sheet_id == "Level 1 Drafting.cad"
    assert created["entry"]["format"] == "cad"
    assert created["entry"]["converted_from"] == "blank"
    assert created["scene"]["schema"] == "ibk-cad-scene/1"
    assert created["scene"]["rev"] == 1
    assert created["scene"]["units"]["code"] == "mm"

    # Invalid units_code returns 422
    r_bad = client.post("/api/projects/p1/cad/sheets", json={"name": "Bad", "units_code": "furlongs"})
    assert r_bad.status_code == 422

    # 2. List CAD sheets & canvas/sheets + WebP thumb
    r_list = client.get("/api/projects/p1/cad/sheets")
    assert r_list.status_code == 200
    assert len(r_list.json()["sheets"]) == 1

    r_cs = client.get("/api/projects/p1/canvas/sheets")
    assert r_cs.status_code == 200
    cs_entry = r_cs.json()["sheets"][0]
    assert cs_entry["name"] == sheet_id
    assert cs_entry["format"] == "cad"
    assert cs_entry["pages"] == 1
    assert len(cs_entry["cad_sheets"]) == 1

    r_thumb1 = client.get(f"/api/projects/p1/canvas/thumb/{sheet_id}", params={"page": 1, "w": 320})
    assert r_thumb1.status_code == 200
    assert r_thumb1.headers["content-type"] == "image/webp"
    assert r_thumb1.content[:4] == b"RIFF" and r_thumb1.content[8:12] == b"WEBP"

    # 3. GET by path param & query param
    r_get = client.get(f"/api/projects/p1/cad/sheets/{sheet_id}")
    assert r_get.status_code == 200
    sc = r_get.json()
    assert sc["sheet_no"] == "A-101"
    assert sc["manifest"]["pages"] == 1

    r_get_q = client.get("/api/projects/p1/cad/sheet", params={"sheet": sheet_id})
    assert r_get_q.status_code == 200
    assert r_get_q.json()["sheet_id"] == sheet_id

    # 4. Append a 2nd sheet page to the same .cad bundle & fetch via ?page=2 and ?sheet=...#2
    r_append = client.post(
        "/api/projects/p1/cad/sheets",
        json={"append_to": sheet_id, "sheet_no": "A-102", "sheet_title": "LEVEL 2 PLAN", "units_code": "mm"},
    )
    assert r_append.status_code == 200, r_append.text
    sid2 = r_append.json()["sheet_id"]
    assert sid2 == f"{sheet_id}#2"
    r_p2 = client.get(f"/api/projects/p1/cad/sheets/{sheet_id}", params={"page": 2})
    assert r_p2.status_code == 200 and r_p2.json()["sheet_no"] == "A-102"
    r_p2_q = client.get("/api/projects/p1/cad/sheet", params={"sheet": sid2})
    assert r_p2_q.status_code == 200 and r_p2_q.json()["sheet_id"] == sid2

    # 5. Atomic PATCH with cadHistory.js conventions (add entity, layer_ops rename with newName, block upsert + delete)
    r_patch = client.patch(
        f"/api/projects/p1/cad/sheets/{sheet_id}",
        json={
            "base_rev": 1,
            "add": [
                {"id": "e_line_1", "type": "LINE", "layer": "A-WALL", "x1": 1000, "y1": 1000, "x2": 9000, "y2": 1000},
                {
                    "id": "e_wall_1",
                    "type": "WALL",
                    "layer": "A-WALL",
                    "pts": [[1000, 2000], [9000, 2000]],
                    "thickness": 200,
                    "height": 3200,
                    "wall_type": "Brick 200mm",
                },
            ],
            "layer_ops": [
                {"op": "set", "name": "A-FURN", "patch": {"aci": 6, "on": True, "locked": False}},
                {"op": "rename", "name": "A-ANNO", "newName": "A-TEXT"},
            ],
            "blocks_upsert": {
                "SYM_COL": {"base": [0, 0], "entities": [{"id": "bc1", "type": "CIRCLE", "layer": "0", "cx": 0, "cy": 0, "r": 200}]},
            },
            "grid": {"spacing": 500.0},
        },
    )
    assert r_patch.status_code == 200, r_patch.text
    patched = r_patch.json()
    assert patched["rev"] == 2
    assert len(patched["entities"]) == 2
    assert "SYM_COL" in patched["blocks"]
    layer_names = [l["name"] for l in patched["layers"]]
    assert "A-FURN" in layer_names and "A-TEXT" in layer_names and "A-ANNO" not in layer_names
    assert patched["grid"]["spacing"] == 500.0

    # Stale base_rev returns 409 Conflict
    r_conflict = client.patch(
        f"/api/projects/p1/cad/sheets/{sheet_id}",
        json={"base_rev": 1, "delete": ["e_line_1"]},
    )
    assert r_conflict.status_code == 409

    # Block deletion via blocks_upsert: {name: None}
    r_del_blk = client.patch(
        "/api/projects/p1/cad/sheets/" + sheet_id,
        json={"base_rev": 2, "blocks_upsert": {"SYM_COL": None}},
    )
    assert r_del_blk.status_code == 200
    assert r_del_blk.json()["rev"] == 3
    assert "SYM_COL" not in r_del_blk.json()["blocks"]

    # Full PUT with stale base_rev -> 409, current base_rev -> 200
    r_put_stale = client.put(
        f"/api/projects/p1/cad/sheets/{sheet_id}",
        json={"base_rev": 2, "scene": patched},
    )
    assert r_put_stale.status_code == 409

    r_put_ok = client.put(
        f"/api/projects/p1/cad/sheets/{sheet_id}",
        json={"base_rev": 3, "scene": r_del_blk.json()},
    )
    assert r_put_ok.status_code == 200
    assert r_put_ok.json()["rev"] == 4

    # Thumbnail refreshes cleanly on rev change
    r_thumb2 = client.get(f"/api/projects/p1/canvas/thumb/{sheet_id}", params={"page": 1, "w": 320})
    assert r_thumb2.status_code == 200
    assert r_thumb2.content[:4] == b"RIFF"

    # Read-only viewer (Olive Owner) cannot create/put/patch CAD sheets (403)
    viewer_tok = users.make_token("Olive Owner")
    assert client.post("/api/projects/p1/cad/sheets", json={"name": "Nope"}, cookies={"spline_session": viewer_tok}).status_code == 403
    assert client.patch("/api/projects/p1/cad/sheet", params={"sheet": sheet_id}, json={"base_rev": 4}, cookies={"spline_session": viewer_tok}).status_code == 403


def test_cad_export_dxf_plot_pdf_zip_and_dwg(cad_ws, monkeypatch: pytest.MonkeyPatch):
    client, tmp_path = cad_ws

    # Upload a DXF + create a second blank CAD sheet
    dxf_bytes = _make_arch_struct_dxf_bytes()
    r_up = client.post("/api/projects/p1/upload", files=[("files", ("GroundPlan.dxf", dxf_bytes, "application/dxf"))])
    assert r_up.status_code == 200 and r_up.json()["added"] == 1
    assert r_up.json()["source_files"][0]["name"] == "GroundPlan.cad"

    r_blank = client.post("/api/projects/p1/cad/sheets", json={"name": "DetailBlank", "units_code": "mm", "sheet_no": "A-501"})
    assert r_blank.status_code == 200
    blank_sid = r_blank.json()["sheet_id"]

    # Add accepted + pending + rejected takeoff annotations on GroundPlan.cad
    put_ann(
        client,
        {
            "sheets": [{"sheet_id": "GroundPlan.cad", "units_per_px": 0.02 / M_PER_FT}],
            "conditions": [{"id": "c_flr", "finish_tag": "CPT-1", "name": "Carpet Tile", "trade": "flooring", "measure_type": "area"}],
            "shapes": [
                {
                    "id": "sh_acc",
                    "sheet_id": "GroundPlan.cad",
                    "condition_id": "c_flr",
                    "measure_role": "floor_area",
                    "verts_norm": [[0.2, 0.2], [0.4, 0.2], [0.4, 0.4], [0.2, 0.4]],
                    "origin": {"method": "manual", "reviewed": True},
                },
                {
                    "id": "sh_pend",
                    "sheet_id": "GroundPlan.cad",
                    "condition_id": "c_flr",
                    "measure_role": "floor_area",
                    "verts_norm": [[0.5, 0.5], [0.6, 0.5], [0.6, 0.6], [0.5, 0.6]],
                    "origin": {"method": "mcp_agent_v1", "reviewed": False},
                },
                {
                    "id": "sh_rej",
                    "sheet_id": "GroundPlan.cad",
                    "condition_id": "c_flr",
                    "measure_role": "floor_area",
                    "verts_norm": [[0.7, 0.7], [0.8, 0.7], [0.8, 0.8], [0.7, 0.8]],
                    "origin": {"method": "mcp_agent_v1", "reviewed": True, "rejected": True},
                },
            ],
        },
        project_id="p1",
    )

    # 1. DXF single sheet export (includes CAD + accepted takeoff, excludes pending/rejected!)
    r_dxf = client.post(
        "/api/projects/p1/cad/export",
        json={"format": "dxf", "scope": "sheet", "sheet_id": "GroundPlan.cad", "include_cad": True, "include_takeoff": True, "units": "m"},
    )
    assert r_dxf.status_code == 200, r_dxf.text
    doc = ezdxf.read(io.StringIO(r_dxf.content.decode("utf-8", errors="ignore")))
    assert doc.header.get("$INSUNITS") == 6  # overridden to meters
    ot_polys = [e for e in doc.modelspace() if str(e.dxf.layer).startswith("OT-CPT-1") and e.dxftype() == "LWPOLYLINE"]
    assert len(ot_polys) == 1  # only accepted shape, not pending or rejected!

    # 2. DXF all_zip export (must include ALL project .cad files even when cad_file is passed)
    r_zip = client.post(
        "/api/projects/p1/cad/export",
        json={"format": "dxf", "scope": "all_zip", "cad_file": "GroundPlan.cad", "include_cad": True, "include_takeoff": False},
    )
    assert r_zip.status_code == 200 and r_zip.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
        assert len(zf.namelist()) == 2

    # 3. Vector Plot PDF (single sheet + all_combined including empty blank fallback, even when cad_file is passed!)
    r_pdf = client.get(
        "/api/projects/p1/cad/export",
        params={"format": "pdf", "scope": "all_combined", "cad_file": "GroundPlan.cad", "include_cad": True, "include_takeoff": True},
    )
    assert r_pdf.status_code == 200
    assert r_pdf.headers["content-type"] == "application/pdf"
    assert r_pdf.content.startswith(b"%PDF")
    import pdfdoc
    with pdfdoc.open_pdf(r_pdf.content) as pdoc:
        assert len(pdoc) == 2
        assert "GROUND FLOOR PLAN" in pdoc[0].get_text()

    # 4. DWG export: clean 503 when converter missing, or real DWG bytes when mocked/installed
    def fake_dwg(dxf_b: bytes, *, version: str = "ACAD2018"):
        return b"AC1032MOCKDWG" + dxf_b[:32], {"ok": True, "engine": "mock-dwg", "version": version}

    with monkeypatch.context() as mp:
        mp.setattr(cad_scene, "export_cad_dwg_bytes", fake_dwg)
        r_dwg = client.post(
            "/api/projects/p1/cad/export",
            json={"format": "dwg", "scope": "sheet", "sheet_id": "GroundPlan.cad", "version": "ACAD2018"},
        )
        assert r_dwg.status_code == 200
        assert r_dwg.content.startswith(b"AC1032MOCKDWG")

    def missing_dwg(dxf_b: bytes, *, version: str = "ACAD2018"):
        raise ValueError("DWG export failed (unavailable); install ODA File Converter")

    with monkeypatch.context() as mp:
        mp.setattr(cad_scene, "export_cad_dwg_bytes", missing_dwg)
        r_dwg_503 = client.post(
            "/api/projects/p1/cad/export",
            json={"format": "dwg", "scope": "sheet", "sheet_id": "GroundPlan.cad"},
        )
        assert r_dwg_503.status_code == 503


def test_remove_and_restore_cad_bundle_preserves_sheets_dir(cad_ws):
    client, tmp_path = cad_ws
    client.post("/api/projects/p1/upload", files=[("files", ("PlanA.dxf", _make_arch_struct_dxf_bytes(), "application/dxf"))])
    src_dir = tmp_path / "p1" / "source"
    assert (src_dir / "PlanA.cad").is_file()
    assert (src_dir / "PlanA.cad.sheets" / "sheet_001.cad.json.gz").is_file()

    r_del = client.delete("/api/projects/p1/documents/PlanA.cad")
    assert r_del.status_code == 200
    tok = r_del.json()["token"]
    assert not (src_dir / "PlanA.cad").exists()
    assert not (src_dir / "PlanA.cad.sheets").exists()

    r_res = client.post("/api/projects/p1/documents/restore", json={"token": tok})
    assert r_res.status_code == 200
    assert (src_dir / "PlanA.cad").is_file()
    assert (src_dir / "PlanA.cad.sheets" / "sheet_001.cad.json.gz").is_file()
    sc = cad_scene.load_cad_scene(src_dir, "PlanA.cad")
    assert sc["sheet_id"] == "PlanA.cad"


def test_sheet_image_and_local_plan_indexer_on_native_cad(cad_ws, monkeypatch: pytest.MonkeyPatch):
    client, tmp_path = cad_ws
    monkeypatch.setattr(config, "AGENT_TOKEN", "cad-agent-tok")
    hdr = {"X-Spline-Agent-Token": "cad-agent-tok"}

    r_up = client.post("/api/projects/p1/upload", files=[("files", ("ArchPlan.dxf", _make_arch_struct_dxf_bytes(), "application/dxf"))])
    assert r_up.status_code == 200 and r_up.json()["added"] == 1
    src_dir = tmp_path / "p1" / "source"

    # 1. sheet_image contracts on .cad
    w_pt, h_pt, rot = sheet_image.sheet_page_pt(src_dir, "ArchPlan.cad")
    assert w_pt > 100 and h_pt > 100 and rot == 0

    r_img = client.get("/api/projects/p1/canvas/sheet-image", params={"sheet": "ArchPlan.cad", "px": 600, "grid": "1/4"}, headers=hdr)
    assert r_img.status_code == 200
    assert r_img.content[:4] == b"\x89PNG"
    assert r_img.headers["X-Sheet-Page"] == "1/1"

    txt_res = sheet_image.search_sheet_text(src_dir, "ArchPlan.cad", "GROUND FLOOR")
    assert txt_res["count"] >= 1
    tags_res = sheet_image.find_tags(src_dir, "ArchPlan.cad", ["D1", "K1", "B1"])
    assert len(tags_res["marks"]["K1"]) == 2
    assert len(tags_res["marks"]["D1"]) == 1

    vec_res = sheet_image.extract_sheet_vectors(src_dir, "ArchPlan.cad")
    assert vec_res["seg_count"] >= 8
    assert "A-WALL" in [l["name"] for l in vec_res.get("layers") or []]
    ink_res = sheet_image.extract_sheet_ink(src_dir, "ArchPlan.cad")
    assert ink_res["seg_count"] >= 8 and len(ink_res["texts"]) >= 4

    # 2. local_plan_indexer + query_page_locally on .cad (zero PDFs!)
    proj_rec = store.get_project("p1")
    cad_sha = proj_rec["source_files"][0]["sha256"]
    idx_out = lpi.index_drawings_locally("p1", tmp_path / "p1", proj_rec["source_files"])
    assert cad_sha in idx_out["drawings"]["pages"]
    si_rows = {row["page"]: row for row in idx_out["drawings"]["sheet_index"][cad_sha]}
    assert si_rows[1]["sheet_no"] == "A-101"
    assert idx_out["record"]["entities"]["sheet:ArchPlan.cad"]["facts"]["number"] == "A-101"
    q_res = lpi.query_page_locally(
        src_dir / "ArchPlan.cad",
        0,
        "page-text",
        {"calls": [{"fn": "search_sheet_text", "q": "GROUND FLOOR"}, {"fn": "native_words"}]},
    )
    assert q_res["results"][0]["count"] >= 1
    assert any(w["text"] == "A-101" for w in q_res["results"][1])


def test_bim_levels_alignment_3d_build_and_ifc_from_native_cad(cad_ws):
    client, tmp_path = cad_ws
    r_up = client.post("/api/projects/p1/upload", files=[("files", ("S101.dxf", _make_arch_struct_dxf_bytes(), "application/dxf"))])
    assert r_up.status_code == 200 and r_up.json()["added"] == 1
    src_dir = tmp_path / "p1" / "source"
    assert not list(src_dir.glob("*.pdf"))

    # Add a native WALL entity via PATCH onto S101.cad as well
    sc = cad_scene.load_cad_scene(src_dir, "S101.cad")
    r_patch = client.patch(
        "/api/projects/p1/cad/sheets/S101.cad",
        json={
            "base_rev": sc["rev"],
            "add": [
                {
                    "id": "native_w_east",
                    "type": "WALL",
                    "layer": "A-WALL",
                    "pts": [[30000.0, 15000.0], [30000.0, 45000.0]],
                    "thickness": 200.0,
                    "height": 3400.0,
                    "wall_type": "Precast 200mm",
                    "openings": [{"kind": "door", "offset": 12000.0, "width": 1000.0, "height": 2100.0, "sill": 0.0, "tag": "D2"}],
                }
            ],
        },
    )
    assert r_patch.status_code == 200

    # Seed structural rebar specs for K1 and B1
    rebar_details.save_raw(
        "p1",
        None,
        [
            {"code": "K1", "type": "column", "width_mm": 400, "depth_mm": 400, "height_m": 3.5, "concrete_grade": "K-300", "main_bars": "8D16"},
            {"code": "B1", "type": "beam", "width_mm": 300, "depth_mm": 600, "concrete_grade": "K-300", "top_support": "4D19"},
        ],
    )

    # Run Level detection + Multi-Sheet Grid alignment + Unified 3D BIM build + IFC4 export
    lvl_res = bim_levels.extract_project_levels("p1", force=True)
    assert len(lvl_res["levels"]) >= 1

    align_res = bim_levels.align_project_sheets("p1", force=True)
    assert "S101.cad" in align_res["sheet_alignments"]
    grid_labels = {(g["axis"], g["label"]) for g in align_res["grids"]}
    assert ("x", "A") in grid_labels and ("x", "B") in grid_labels
    assert ("y", "1") in grid_labels and ("y", "2") in grid_labels

    build_res = bim_builder.build_3d_bim("p1", force_levels=True, force_align=True)
    elements = build_res["bim"]["elements"]
    walls = [e for e in elements if e["kind"] == "wall"]
    cols = [e for e in elements if e["kind"] == "column"]
    beams = [e for e in elements if e["kind"] == "beam"]
    assert any(w.get("source") == "cad_native" for w in walls)
    assert any(w.get("source") == "cad_vector" for w in walls)
    assert any(op["tag"] == "D2" for w in walls for op in (w.get("openings") or []))
    assert len(cols) >= 2 and len(beams) >= 1

    # Export unified IFC4 via HTTP endpoint and parse with ifcopenshell
    r_ifc = client.get("/api/projects/p1/bim/ifc/export?disciplines=architectural,structural")
    assert r_ifc.status_code == 200, r_ifc.text
    ifc_bytes = r_ifc.content
    assert b"IFC4" in ifc_bytes[:512]
    model = ifcopenshell.file.from_string(ifc_bytes.decode("utf-8"))
    assert len(model.by_type("IfcWall")) >= 2
    assert len(model.by_type("IfcDoor")) >= 1
    assert len(model.by_type("IfcColumn")) >= 2
    assert len(model.by_type("IfcBeam")) >= 1
    assert len(model.by_type("IfcGrid")) >= 1


def test_marked_pdf_plan_search_index_and_canvas_helpers_on_native_cad(cad_ws, monkeypatch: pytest.MonkeyPatch):
    client, tmp_path = cad_ws
    r_up = client.post("/api/projects/p1/upload", files=[("files", ("PlanA.dxf", _make_arch_struct_dxf_bytes(), "application/dxf"))])
    assert r_up.status_code == 200 and r_up.json()["added"] == 1
    src_dir = tmp_path / "p1" / "source"
    assert not list(src_dir.glob("*.pdf"))

    # Add a native WALL with a door opening and a DOOR block INSERT for drawn-doors verification
    sc = cad_scene.load_cad_scene(src_dir, "PlanA.cad")
    r_patch = client.patch(
        "/api/projects/p1/cad/sheets/PlanA.cad",
        json={
            "base_rev": sc["rev"],
            "add": [
                {
                    "id": "wall_door_1",
                    "type": "WALL",
                    "layer": "A-WALL",
                    "pts": [[10000.0, 20000.0], [22000.0, 20000.0]],
                    "thickness": 200.0,
                    "height": 3000.0,
                    "openings": [{"kind": "door", "offset": 3000.0, "width": 900.0, "height": 2100.0, "sill": 0.0, "tag": "D3"}],
                },
                {"id": "ins_door_1", "type": "INSERT", "layer": "A-DOOR", "block": "DOOR-900", "x": 18000.0, "y": 30000.0},
            ],
        },
    )
    assert r_patch.status_code == 200

    # Add kept takeoff shape + markup on PlanA.cad
    r_ann = put_ann(
        client,
        {
            "sheets": [{"sheet_id": "PlanA.cad", "units_per_px": 0.02 / M_PER_FT}],
            "conditions": [{"id": "c_flr", "finish_tag": "CPT-1", "name": "Carpet Tile", "trade": "flooring", "measure_type": "area"}],
            "shapes": [
                {
                    "id": "sh_cad_1",
                    "sheet_id": "PlanA.cad",
                    "condition_id": "c_flr",
                    "measure_role": "floor_area",
                    "verts_norm": [[0.2, 0.2], [0.4, 0.2], [0.4, 0.4], [0.2, 0.4]],
                    "origin": {"method": "manual", "reviewed": True},
                },
            ],
            "markups": [
                {"id": "mk_1", "sheet_id": "PlanA.cad", "kind": "note", "x": 0.3, "y": 0.3, "text": "ROOM 101 CARPET"},
            ],
        },
        project_id="p1",
    )
    assert r_ann.status_code == 200

    # 1. Marked set · PDF (GET /canvas/export) works on .cad in both light and dark modes (zero PdfStreamError!)
    import pdfdoc
    for dark_flag in ("false", "true"):
        r_exp = client.get("/api/projects/p1/canvas/export", params={"dark": dark_flag})
        assert r_exp.status_code == 200, r_exp.text
        assert r_exp.headers["content-type"] == "application/pdf"
        assert r_exp.content.startswith(b"%PDF")
        with pdfdoc.open_pdf(r_exp.content) as pdoc:
            assert len(pdoc) >= 2  # legend + marked sheet
            if dark_flag == "false":
                assert "GROUND FLOOR PLAN" in pdoc[1].get_text()

    # 2. /canvas/ocr-text and /canvas/drawn-doors return HTTP 200 on .cad (and 404 on missing .cad)
    r_ocr = client.get("/api/projects/p1/canvas/ocr-text", params={"sheet": "PlanA.cad"})
    assert r_ocr.status_code == 200, r_ocr.text
    ocr_j = r_ocr.json()
    assert ocr_j["status"] == "native_cad"
    assert ocr_j["index"]["textLayer"] is True
    assert ocr_j["index"]["pictures"] == []
    assert ocr_j["line_count"] >= 4
    assert any(w["text"] == "A-101" for w in ocr_j["words"])
    assert client.get("/api/projects/p1/canvas/ocr-text", params={"sheet": "Missing.cad"}).status_code == 404

    r_doors = client.get("/api/projects/p1/canvas/drawn-doors", params={"sheet": "PlanA.cad"})
    assert r_doors.status_code == 200, r_doors.text
    doors_j = r_doors.json()
    assert doors_j["source"] == "native_cad"
    assert doors_j["count"] >= 2
    assert len(doors_j["doors"]) >= 2
    assert client.get("/api/projects/p1/canvas/drawn-doors", params={"sheet": "Missing.cad"}).status_code == 404

    # 3. plan-search works on unindexed .cad immediately, AND plan_index.summary + _build index .cad cleanly
    r_ps1 = client.get("/api/projects/p1/canvas/plan-search", params={"q": "GROUND FLOOR"})
    assert r_ps1.status_code == 200, r_ps1.text
    ps1 = r_ps1.json()
    assert ps1["files_total"] == 1 and ps1["count"] >= 1
    assert ps1["hits"][0]["sheet_id"] == "PlanA.cad"

    summ = plan_index.summary("p1")
    assert summ["files_uploaded"] == 1 and summ["pages_uploaded"] == 1
    assert any(f["name"] == "PlanA.cad" for f in summ["files"])

    import plan_indexer_client
    with monkeypatch.context() as mp:
        mp.setattr(plan_indexer_client, "STANDIN", None)
        plan_index._build("p1", tmp_path / "p1")
    summ_after = plan_index.summary("p1")
    assert summ_after["pages_indexed"] == 1
    assert any(s["sheet_id"] == "PlanA.cad" for s in summ_after["sheets"])
    r_ps2 = client.get("/api/projects/p1/canvas/plan-search", params={"q": "A-101"})
    assert r_ps2.status_code == 200, r_ps2.text
    ps2 = r_ps2.json()
    assert ps2["pages_indexed"] == 1 and ps2["count"] >= 1
    assert ps2["hits"][0]["sheet_id"] == "PlanA.cad"


def test_blank_cad_sheet_never_flagged_as_scanned_or_scheduled_prematurely(cad_ws, monkeypatch: pytest.MonkeyPatch):
    client, tmp_path = cad_ws
    scheduled: list[str] = []
    monkeypatch.setattr(plan_index, "schedule", lambda pid: scheduled.append(pid))

    r_create = client.post(
        "/api/projects/p1/cad/sheets",
        json={"name": "BlankDraft", "units_code": "mm", "sheet_no": "A-001"},
    )
    assert r_create.status_code == 200, r_create.text
    assert scheduled == []  # empty blank CAD sheet should not spam plan_index.schedule

    proj_rec = store.get_project("p1")
    cad_entry = proj_rec["source_files"][0]
    cad_sha = cad_entry["sha256"]

    # Even when local_plan_indexer / plan_index explicitly runs across the blank .cad sheet,
    # it must NEVER be classified as a raster scan ("scanned page has no searchable text").
    idx_out = lpi.index_drawings_locally("p1", tmp_path / "p1", proj_rec["source_files"])
    page_row = idx_out["drawings"]["pages"][cad_sha]["pages"][0]
    assert page_row["has_text"] is True
    assert page_row["reading"]["engines"][0]["status"] == "read"
    assert idx_out["drawings"]["text_coverage"][cad_sha]["pages"]["1"]["scanned"] is False
    assert idx_out["search_index"]["not_searched"] == []
    assert idx_out["record"]["report"]["scanned_sheets"] == []
    assert idx_out["record"]["parts"]["plans"]["text_coverage"]["scanned"] == []

    import plan_indexer_client
    with monkeypatch.context() as mp:
        mp.setattr(plan_indexer_client, "STANDIN", None)
        plan_index._build("p1", tmp_path / "p1")
    summ = plan_index.summary("p1")
    assert summ["state"] == "ready"
    assert summ["scanned_pages"] == []
    assert summ["pages_indexed"] == 1


def _make_finishes_rooms_dxf(*, title_prefix: str = "A-101") -> bytes:
    """Create a synthetic mm-scale DXF with two rooms (STUDIO 5x4m, RESTROOM 3x3m) + title block."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("A-WALL", color=3)
    doc.layers.add("A-ROOM", color=2)
    doc.layers.add("A-DOOR", color=1)
    doc.layers.add("A-DIM", color=6)
    doc.layers.add("A-FURN", color=5)
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (30000, 0), (30000, 20000), (0, 20000)], close=True, dxfattribs={"layer": "A-BORDER"})
    msp.add_lwpolyline([(2000, 2000), (7000, 2000), (7000, 6000), (2000, 6000)], close=True, dxfattribs={"layer": "A-WALL"})
    msp.add_lwpolyline([(9000, 2000), (12000, 2000), (12000, 5000), (9000, 5000)], close=True, dxfattribs={"layer": "A-WALL"})
    msp.add_text("STUDIO", dxfattribs={"height": 350, "layer": "A-ROOM"}).set_placement((3500, 3800))
    msp.add_text("RESTROOM", dxfattribs={"height": 350, "layer": "A-ROOM"}).set_placement((9500, 3400))
    msp.add_text("D1", dxfattribs={"height": 300, "layer": "A-DOOR"}).set_placement((10500, 2050))
    msp.add_text(f"{title_prefix} FLOOR PLAN", dxfattribs={"height": 600, "layer": "A-ANNO"}).set_placement((2000, 17500))
    msp.add_text(title_prefix, dxfattribs={"height": 900, "layer": "A-ANNO"}).set_placement((26000, 1500))
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _seed_finishes_for_rooms(client: TestClient, project_id: str) -> None:
    mats = [
        {"code": "HT-60", "name": "Homogeneous Tile 60x60", "category": "floor_ceramic", "thickness_mm": 40.0, "color_hex": "#d9cfc1", "waste_pct": 10.0},
        {"code": "K-30", "name": "Non-Slip Ceramic 30x30", "category": "floor_ceramic", "thickness_mm": 30.0, "color_hex": "#cbd5e1", "waste_pct": 10.0},
        {"code": "PT-INT", "name": "Interior Matte Paint", "category": "wall_paint", "thickness_mm": 1.0, "color_hex": "#dbeafe", "waste_pct": 5.0},
    ]
    assigns = [
        {
            "id": "a_studio",
            "room_match": "STUDIO",
            "floor_code": "HT-60",
            "ceiling_height_m": 2.8,
            "wall_bands": [{"code": "PT-INT", "z_from_m": 0.0, "z_to_m": 2.8, "faces": ["ALL"]}],
        },
        {
            "id": "a_restroom",
            "room_match": "RESTROOM",
            "floor_code": "K-30",
            "ceiling_height_m": 2.6,
            "wall_bands": [{"code": "PT-INT", "z_from_m": 0.0, "z_to_m": 2.6, "faces": ["ALL"]}],
        },
    ]
    r_put = client.put(
        f"/api/projects/{project_id}/detail-finishes",
        json={"materials": mats, "assignments": assigns, "auto_apply": True},
    )
    assert r_put.status_code == 200, r_put.text


def test_patch_cad_display_ops_skip_finishes_wipe_and_preserve_concurrent_put(cad_ws, monkeypatch: pytest.MonkeyPatch):
    client, tmp_path = cad_ws
    import detail_finishes

    monkeypatch.setattr(detail_finishes, "schedule_auto_detail_finishes", lambda *_a, **_k: None)
    r_up = client.post("/api/projects/p1/upload", files=[("files", ("Rooms.dxf", _make_finishes_rooms_dxf(), "application/dxf"))])
    assert r_up.status_code == 200 and r_up.json()["added"] == 1
    _seed_finishes_for_rooms(client, "p1")

    df0 = client.get("/api/projects/p1/detail-finishes").json()
    tots0 = {t["code"]: t["area_m2"] for t in df0["applied_summary"]["totals_by_material"]}
    assert tots0["HT-60"] == pytest.approx(20.0, abs=0.2)
    assert tots0["K-30"] == pytest.approx(9.0, abs=0.2)

    # 1. Isolate A-WALL (hides A-ROOM / A-DOOR), lock A-DIM, and restyle entity linetype/aci:
    #    MUST NOT rebuild/wipe finishes (K-30 stays 9.0 m2!)
    src_dir = tmp_path / "p1" / "source"
    sc = cad_scene.load_cad_scene(src_dir, "Rooms.cad")
    studio_ent = next(e for e in sc["entities"] if e.get("type") == "LWPOLYLINE" and e.get("layer") == "A-WALL")
    r_iso = client.patch(
        "/api/projects/p1/cad/sheet?sheet=Rooms.cad",
        json={
            "base_rev": sc["rev"],
            "layer_ops": [
                {"op": "upsert", "name": "A-WALL", "patch": {"on": True}},
                {"op": "upsert", "name": "A-ROOM", "patch": {"on": False}},
                {"op": "upsert", "name": "A-DOOR", "patch": {"on": False}},
                {"op": "upsert", "name": "A-DIM", "patch": {"locked": True}},
            ],
            "update": [{"id": studio_ent["id"], "linetype": "DASHED", "aci": 4}],
        },
    )
    assert r_iso.status_code == 200, r_iso.text
    assert "finishes_synced" not in r_iso.json()

    df_after_iso = client.get("/api/projects/p1/detail-finishes").json()
    tots_iso = {t["code"]: t["area_m2"] for t in df_after_iso["applied_summary"]["totals_by_material"]}
    assert tots_iso["K-30"] == pytest.approx(9.0, abs=0.2)

    # Unisolate A-ROOM / A-DOOR cleanly
    sc2 = cad_scene.load_cad_scene(src_dir, "Rooms.cad")
    r_uniso = client.patch(
        "/api/projects/p1/cad/sheet?sheet=Rooms.cad",
        json={
            "base_rev": sc2["rev"],
            "layer_ops": [
                {"op": "upsert", "name": "A-ROOM", "patch": {"on": True, "frozen": False}},
                {"op": "upsert", "name": "A-DOOR", "patch": {"on": True, "frozen": False}},
            ],
        },
    )
    assert r_uniso.status_code == 200 and "finishes_synced" not in r_uniso.json()

    # 2. Concurrent PUT /detail-finishes during a geometry STRETCH PATCH must NOT be overwritten
    sc3 = cad_scene.load_cad_scene(src_dir, "Rooms.cad")
    real_build = bim_builder.build_3d_bim
    fired = {"done": False}

    def _build_with_interleaved_put(project_id: str, *args, **kwargs):
        res = real_build(project_id, *args, **kwargs)
        if not fired["done"]:
            fired["done"] = True
            cur_df = detail_finishes.load_detail_finishes(project_id)
            upd_mats = []
            for m in cur_df["materials"]:
                mc = dict(m)
                if mc["code"] == "HT-60":
                    mc["thickness_mm"] = 45.0
                elif mc["code"] == "PT-INT":
                    mc["waste_pct"] = 8.0
                upd_mats.append(mc)
            detail_finishes.save_detail_finishes(project_id, {**cur_df, "materials": upd_mats})
        return res

    monkeypatch.setattr(bim_builder, "build_3d_bim", _build_with_interleaved_put)
    stretched = dict(studio_ent)
    stretched["pts"] = [[2000.0, 2000.0], [8000.0, 2000.0], [8000.0, 6000.0], [2000.0, 6000.0]]  # 5x4 -> 6x4 = 24 m2
    r_stretch = client.patch(
        "/api/projects/p1/cad/sheet?sheet=Rooms.cad",
        json={"base_rev": sc3["rev"], "update": [stretched]},
    )
    assert r_stretch.status_code == 200, r_stretch.text
    assert r_stretch.json().get("finishes_synced") is True
    assert fired["done"] is True

    df_final = client.get("/api/projects/p1/detail-finishes").json()
    mats_final = {m["code"]: m for m in df_final["materials"]}
    assert mats_final["HT-60"]["thickness_mm"] == pytest.approx(45.0)
    assert mats_final["PT-INT"]["waste_pct"] == pytest.approx(8.0)
    tots_final = {t["code"]: t["area_m2"] for t in df_final["applied_summary"]["totals_by_material"]}
    assert tots_final["HT-60"] == pytest.approx(24.0, abs=0.2)


def test_cad_stretch_syncs_unlocked_model_and_sets_metric_units_system(cad_ws, monkeypatch: pytest.MonkeyPatch):
    client, tmp_path = cad_ws
    import detail_finishes
    import settings
    from modules.estimator_guide import pipeline

    monkeypatch.setattr(detail_finishes, "schedule_auto_detail_finishes", lambda *_a, **_k: None)
    settings.update_settings(units_system="imperial")  # company default is imperial, CAD project is metric mm

    r_up = client.post("/api/projects/p1/upload", files=[("files", ("MetricPlan.dxf", _make_finishes_rooms_dxf(), "application/dxf"))])
    assert r_up.status_code == 200 and r_up.json()["added"] == 1
    _seed_finishes_for_rooms(client, "p1")

    # Seed model.json via canvas/commit (or seed_model_from_canvas) -> must inherit CAD metric units_system
    r_commit = client.post("/api/projects/p1/canvas/commit", json={})
    assert r_commit.status_code == 200, r_commit.text
    model_before = pipeline.load_model("p1")
    assert model_before is not None and model_before.units_system == "metric"
    ht_before = next(si for si in model_before.scope_items if si.finish_tag == "HT-60")
    assert ht_before.measure.area_sf == pytest.approx(20.0 / (M_PER_FT ** 2), rel=0.02)

    # Stretch STUDIO 5x4 -> 6x4 (+4 m2) via PATCH /cad/sheet -> model.json MUST sync!
    src_dir = tmp_path / "p1" / "source"
    sc = cad_scene.load_cad_scene(src_dir, "MetricPlan.cad")
    studio_ent = next(e for e in sc["entities"] if e.get("type") == "LWPOLYLINE" and e.get("layer") == "A-WALL")
    stretched = dict(studio_ent)
    stretched["pts"] = [[2000.0, 2000.0], [8000.0, 2000.0], [8000.0, 6000.0], [2000.0, 6000.0]]
    r_patch = client.patch(
        "/api/projects/p1/cad/sheet?sheet=MetricPlan.cad",
        json={"base_rev": sc["rev"], "update": [stretched]},
    )
    assert r_patch.status_code == 200 and r_patch.json().get("estimate_synced") is True

    model_after = pipeline.load_model("p1")
    ht_after = next(si for si in model_after.scope_items if si.finish_tag == "HT-60")
    assert ht_after.measure.area_sf == pytest.approx(24.0 / (M_PER_FT ** 2), rel=0.02)

    # Lock bid as submitted -> subsequent CAD edit MUST NOT mutate submitted model.json
    assert client.post("/api/projects/p1/status", json={"status": "submitted"}).status_code == 200
    sc2 = cad_scene.load_cad_scene(src_dir, "MetricPlan.cad")
    stretched2 = dict(studio_ent)
    stretched2["pts"] = [[2000.0, 2000.0], [9000.0, 2000.0], [9000.0, 6000.0], [2000.0, 6000.0]]  # 28 m2
    r_patch_locked = client.patch(
        "/api/projects/p1/cad/sheet?sheet=MetricPlan.cad",
        json={"base_rev": sc2["rev"], "update": [stretched2]},
    )
    assert r_patch_locked.status_code == 200
    assert "estimate_synced" not in r_patch_locked.json()
    model_locked = pipeline.load_model("p1")
    ht_locked = next(si for si in model_locked.scope_items if si.finish_tag == "HT-60")
    assert ht_locked.measure.area_sf == pytest.approx(24.0 / (M_PER_FT ** 2), rel=0.02)


def test_unit_verification_cm_and_unitless_paper_scale_hint_and_outliers(tmp_path: Path):
    import subprocess
    import sys

    # 1. $INSUNITS=5 (cm) with unitless "1000" DIMENSION must NOT falsely flag mm conflict
    doc_cm = ezdxf.new("R2010", setup=True)
    doc_cm.header["$INSUNITS"] = 5  # cm
    msp_cm = doc_cm.modelspace()
    msp_cm.add_line((0, 0), (1000, 0))
    msp_cm.add_aligned_dim((0, 0), (1000, 0), distance=50.0, text="1000").render()
    buf_cm = io.StringIO()
    doc_cm.write(buf_cm)
    scenes_cm, _ = cad_scene.parse_dxf_to_scenes(buf_cm.getvalue().encode("utf-8"), "Centimeters.dxf")
    u_cm = scenes_cm[0]["units"]
    assert u_cm["code"] == "cm"
    assert u_cm["verified"] is True
    assert u_cm["needs_verification"] is False

    # 2. $INSUNITS=0 Paper Space with DIMENSION + (1e7,1e7) outlier populates scale_hint and trims outlier
    doc_ps = ezdxf.new("R2010", setup=True)
    doc_ps.header["$INSUNITS"] = 0
    msp_ps = doc_ps.modelspace()
    msp_ps.add_lwpolyline([(0, 0), (10000, 0), (10000, 8000), (0, 8000)], close=True)
    msp_ps.add_aligned_dim((0, 0), (10000, 0), distance=-500, text="10000").render()
    lay = doc_ps.layouts.new("A-101")
    lay.dxf_layout.dxf.plot_paper_units = 1
    lay.add_lwpolyline([(0, 0), (841, 0), (841, 594), (0, 594)], close=True)
    lay.add_viewport(center=(420.5, 297), size=(841, 594), view_center_point=(420.5, 297), view_height=594)
    lay.add_viewport(center=(300, 300), size=(300, 240), view_center_point=(5000, 4000), view_height=24000)
    lay.add_line((1e7, 1e7), (1e7 + 10, 1e7 + 10), dxfattribs={"layer": "STRAY"})
    buf_ps = io.StringIO()
    doc_ps.write(buf_ps)
    scenes_ps, _ = cad_scene.parse_dxf_to_scenes(buf_ps.getvalue().encode("utf-8"), "UnitlessPS.dxf")
    u_ps = scenes_ps[0]["units"]
    assert u_ps["code"] == "mm"
    assert u_ps["scale_hint"] == "1:100"
    assert scenes_ps[0]["frame"]["maxX"] < 1e6

    # 3. Multi-frame Model Space DXF with (1e7,1e7) outlier still splits into 2 model_frames
    doc_mf = ezdxf.new("R2010", setup=True)
    doc_mf.header["$INSUNITS"] = 4
    msp_mf = doc_mf.modelspace()
    for ox, sno in ((0.0, "A-101"), (100000.0, "A-102")):
        msp_mf.add_lwpolyline([(ox, 0), (ox + 84100, 0), (ox + 84100, 59400), (ox, 59400)], close=True)
        for k in range(6):
            msp_mf.add_line((ox + 5000, 5000 + k * 2000), (ox + 25000, 5000 + k * 2000))
        msp_mf.add_text(sno, dxfattribs={"height": 1200}).set_placement((ox + 70000, 3000))
    msp_mf.add_line((1e7, 1e7), (1e7 + 100, 1e7 + 100))
    buf_mf = io.StringIO()
    doc_mf.write(buf_mf)
    scenes_mf, rep_mf = cad_scene.parse_dxf_to_scenes(buf_mf.getvalue().encode("utf-8"), "TwoFramesOutlier.dxf")
    assert rep_mf["split_mode"] == "model_frames"
    assert len(scenes_mf) == 2

    # 4. Small (<20 entity) Model Space DXF with (1e7,1e7) outlier trims outlier
    doc_sm = ezdxf.new("R2010", setup=True)
    doc_sm.header["$INSUNITS"] = 4
    msp_sm = doc_sm.modelspace()
    msp_sm.add_lwpolyline([(0, 0), (10000, 0), (10000, 8000), (0, 8000)], close=True)
    for y in (1000, 2000, 3000, 4000):
        msp_sm.add_line((1000, y), (9000, y))
    msp_sm.add_line((1e7, 1e7), (1e7 + 10, 1e7 + 10))
    buf_sm = io.StringIO()
    doc_sm.write(buf_sm)
    scenes_sm, _ = cad_scene.parse_dxf_to_scenes(buf_sm.getvalue().encode("utf-8"), "SmallOutlier.dxf")
    assert scenes_sm[0]["frame"]["maxX"] < 1e6

    # 5. CLI error message strips "ValueError: " prefix
    empty_dxf = tmp_path / "empty.dxf"
    doc_empty = ezdxf.new("R2010")
    doc_empty.saveas(empty_dxf)
    res = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "cad_scene.py"), "parse", str(empty_dxf), str(tmp_path / "out.cad")],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res.returncode == 1
    err_payload = json.loads(res.stdout.strip().splitlines()[-1])
    assert err_payload["ok"] is False
    assert not err_payload["error"].startswith("ValueError:")


def test_cad_addenda_sheet_number_revision_supersede_and_remove_prunes_alignments(cad_ws, monkeypatch: pytest.MonkeyPatch):
    client, tmp_path = cad_ws
    import bim_model
    import detail_finishes

    monkeypatch.setattr(detail_finishes, "schedule_auto_detail_finishes", lambda *_a, **_k: None)

    # 1. Upload Rev1_Building.dxf (A-101)
    r1 = client.post(
        "/api/projects/p1/upload",
        files=[("files", ("Rev1_Building.dxf", _make_finishes_rooms_dxf(title_prefix="A-101"), "application/dxf"))],
    )
    assert r1.status_code == 200 and r1.json()["added"] == 1

    # Seed bim_model.json sheet_alignments for Rev1_Building.cad
    bim_model.save_bim("p1", {"sheet_alignments": {"Rev1_Building.cad": {"dx_m": 1.0, "dy_m": 2.0}}})

    # Verify GET /addenda lists .cad file via is_sheet_file()
    r_add_list = client.get("/api/projects/p1/addenda")
    assert r_add_list.status_code == 200
    assert any(f["name"] == "Rev1_Building.cad" for f in r_add_list.json()["files"])

    # 2. Upload renamed Rev2_Building.dxf covering A-101 -> auto-supersedes Rev1_Building.cad!
    r2 = client.post(
        "/api/projects/p1/upload",
        files=[("files", ("Rev2_Building.dxf", _make_finishes_rooms_dxf(title_prefix="A-101"), "application/dxf"))],
    )
    assert r2.status_code == 200, r2.text
    j2 = r2.json()
    by_name = {sf["name"]: sf for sf in j2["source_files"]}
    assert by_name["Rev1_Building.cad"]["superseded_by"] == "Rev2_Building.cad"
    assert by_name["Rev2_Building.cad"]["revises"] == "Rev1_Building.cad"
    assert by_name["Rev2_Building.cad"]["rev"] == 2
    assert any(rv["name"] == "Rev2_Building.cad" and rv["revises"] == "Rev1_Building.cad" for rv in j2["revised"])

    # Recording Rev2_Building.cad as an addendum works without crashing on .cad (even without Plan Indexer)
    r_rec = client.post("/api/projects/p1/addenda", json={"files": ["Rev2_Building.cad"], "number": "1"})
    assert r_rec.status_code == 200, r_rec.text
    assert r_rec.json()["recorded"]["pages"][0]["sheet_id"] == "Rev2_Building.cad"

    # 3. Deleting Rev1_Building.cad prunes its sheet_alignments entry from bim_model.json
    r_del = client.delete("/api/projects/p1/documents/Rev1_Building.cad")
    assert r_del.status_code == 200, r_del.text
    bim_after = bim_model.load_bim("p1")
    assert "Rev1_Building.cad" not in (bim_after.get("sheet_alignments") or {})



