"""End-to-end integration tests for Detail Finishes API, upload/CAD hooks, 3D BIM coverings, IFC4 IfcCovering, and BOQ export."""
from __future__ import annotations

import io
import json
import time
from pathlib import Path

import ezdxf
import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element
import ifcopenshell.validate
import openpyxl
import pytest
from fastapi.testclient import TestClient

import ai_features
import bim_model
import cad_scene
import config
import detail_finishes
import main
import otp_users
import plan_index
import store
import users
from conftest import TEST_ROSTER


def _make_arch_finishes_dxf_bytes() -> bytes:
    """Create a synthetic mm-scale DXF with 2 architectural rooms (KAMAR MANDI & BEDROOM),
    double-line walls, door/window tags, and a finish detail callout."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()

    # Outer frame
    msp.add_lwpolyline([(0, 0), (30000, 0), (30000, 20000), (0, 20000)], close=True, dxfattribs={"layer": "A-BORDER"})

    # Room 1: KAMAR MANDI (x=2000..5000mm -> 3.0m, y=10000..13000mm -> 3.0m => 9.0 m2)
    # Double-line walls on A-WALL (200mm thick)
    # North wall (y=13000)
    msp.add_line((2000, 13100), (5000, 13100), dxfattribs={"layer": "A-WALL"})
    msp.add_line((2000, 12900), (5000, 12900), dxfattribs={"layer": "A-WALL"})
    # South wall (y=10000)
    msp.add_line((2000, 10100), (5000, 10100), dxfattribs={"layer": "A-WALL"})
    msp.add_line((2000, 9900), (5000, 9900), dxfattribs={"layer": "A-WALL"})
    # West wall (x=2000)
    msp.add_line((1900, 10000), (1900, 13000), dxfattribs={"layer": "A-WALL"})
    msp.add_line((2100, 10000), (2100, 13000), dxfattribs={"layer": "A-WALL"})
    # East wall (x=5000)
    msp.add_line((4900, 10000), (4900, 13000), dxfattribs={"layer": "A-WALL"})
    msp.add_line((5100, 10000), (5100, 13000), dxfattribs={"layer": "A-WALL"})

    msp.add_text("D1", dxfattribs={"height": 300, "layer": "A-DOOR"}).set_placement((3400, 10150))
    msp.add_text("W1", dxfattribs={"height": 300, "layer": "A-GLAZ"}).set_placement((3400, 12850))
    msp.add_text("KAMAR MANDI", dxfattribs={"height": 350, "layer": "A-ANNO"}).set_placement((2500, 11400))

    # Room 2: BEDROOM (x=7000..12000mm -> 5.0m, y=9000..13000mm -> 4.0m => 20.0 m2)
    msp.add_lwpolyline([(7000, 9000), (12000, 9000), (12000, 13000), (7000, 13000)], close=True, dxfattribs={"layer": "A-WALL"})
    msp.add_text("BEDROOM", dxfattribs={"height": 350, "layer": "A-ANNO"}).set_placement((8400, 11000))

    msp.add_text("A-101 GROUND FLOOR & FINISH PLAN", dxfattribs={"height": 600, "layer": "A-ANNO"}).set_placement((2000, 2000))
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _sample_vision_payload() -> dict:
    return {
        "provider": "gemini",
        "materials": [
            {"code": "HT-1", "name": "Homogeneous Tile 60x60", "category": "floor_ceramic", "thickness_mm": 40.0, "color_hex": "#d9cfc1", "waste_pct": 10.0},
            {"code": "WT-3060", "name": "Keramik Dinding 30x60", "category": "wall_ceramic", "thickness_mm": 20.0, "color_hex": "#e7dfd3", "waste_pct": 10.0},
            {"code": "PT-WR", "name": "Cat Weatherproof", "category": "wall_paint", "thickness_mm": 1.0, "color_hex": "#dbeafe", "waste_pct": 5.0},
            {"code": "WPC-1", "name": "WPC Fluted Wall Panel", "category": "wall_panel", "thickness_mm": 18.0, "color_hex": "#b07d4f", "waste_pct": 8.0},
            {"code": "CLG-WR", "name": "Plafon Gypsum WR 9mm", "category": "ceiling", "thickness_mm": 12.0, "color_hex": "#f8fafc", "waste_pct": 8.0},
            {"code": "SK-1", "name": "Plint Kayu 100mm", "category": "skirting", "thickness_mm": 15.0, "color_hex": "#8b5e3c", "waste_pct": 8.0},
            {"code": "WP-1", "name": "Waterproofing Membrane", "category": "waterproofing", "thickness_mm": 3.0, "color_hex": "#0ea5e9", "waste_pct": 10.0},
        ],
        "assignments": [
            {
                "id": "asgn_bath",
                "room_match": "KAMAR MANDI",
                "room_aliases": ["BATHROOM", "TOILET", "WC"],
                "floor_code": "HT-1",
                "ceiling_code": "CLG-WR",
                "ceiling_height_m": 2.6,
                "drop_ceiling_riser_m": 0.15,
                "wall_bands": [
                    {"code": "WT-3060", "z_from_m": 0.0, "z_to_m": 2.4, "faces": ["ALL"]},
                    {"code": "PT-WR", "z_from_m": 2.4, "z_to_m": 2.6, "faces": ["ALL"]},
                ],
                "skirting_code": None,
                "skirting_height_m": 0.0,
                "waterproofing_code": "WP-1",
                "waterproofing_upturn_m": 0.3,
                "confidence": 0.95,
            },
            {
                "id": "asgn_bed",
                "room_match": "BEDROOM",
                "room_aliases": ["MASTER BEDROOM", "KAMAR TIDUR"],
                "floor_code": "HT-1",
                "ceiling_code": "CLG-WR",
                "ceiling_height_m": 2.8,
                "drop_ceiling_riser_m": 0.0,
                "wall_bands": [
                    {"code": "WPC-1", "z_from_m": 0.0, "z_to_m": 2.8, "faces": ["N"]},
                    {"code": "PT-WR", "z_from_m": 0.0, "z_to_m": 2.8, "faces": ["E", "S", "W"]},
                ],
                "skirting_code": "SK-1",
                "skirting_height_m": 0.10,
                "waterproofing_code": None,
                "waterproofing_upturn_m": 0.0,
                "confidence": 0.94,
            },
        ],
    }


@pytest.fixture()
def fin_api_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(plan_index, "schedule", lambda *_a, **_k: None)
    monkeypatch.setattr(otp_users, "ROLES", tuple(set(TEST_ROSTER.values())))
    otp_users.save([
        {"email": f"{n.split()[0].lower()}@acme.test", "name": n, "role": r, "pw": ""}
        for n, r in TEST_ROSTER.items()
    ])
    old_caller = detail_finishes.VISION_CALLER
    detail_finishes.VISION_CALLER = None

    pdir = tmp_path / "p-fin-api"
    (pdir / "source").mkdir(parents=True)
    (pdir / "project.json").write_text(
        json.dumps({"id": "p-fin-api", "name": "IBK Finishes Tower", "owner": "Pat Manager", "source_files": []}),
        encoding="utf-8",
    )
    client = TestClient(main.app)
    yield client, "p-fin-api", pdir
    detail_finishes.wait_for_auto_detail_finishes("p-fin-api", timeout_s=5.0)
    detail_finishes.VISION_CALLER = old_caller


def test_finishes_routes_auth_signed_out_upload_and_manual_apply(fin_api_ws, monkeypatch: pytest.MonkeyPatch):
    client, pid, pdir = fin_api_ws
    monkeypatch.setattr(ai_features, "vision_available", lambda: False)

    # 1. Anonymous caller receives 401
    anon = TestClient(main.app)
    anon.cookies.clear()
    assert anon.get(f"/api/projects/{pid}/detail-finishes").status_code == 401
    assert anon.post(f"/api/projects/{pid}/detail-finishes/extract", json={}).status_code == 401

    # 2. Read-only user (Olive Owner) gets 200 on GET, 403 on write endpoints
    ro = TestClient(main.app)
    ro.cookies.set("spline_session", users.make_token("Olive Owner"))
    assert ro.get(f"/api/projects/{pid}/detail-finishes").status_code == 200
    assert ro.post(f"/api/projects/{pid}/detail-finishes/extract", json={}).status_code == 403
    assert ro.put(f"/api/projects/{pid}/detail-finishes", json={"materials": [], "assignments": []}).status_code == 403
    assert ro.post(f"/api/projects/{pid}/detail-finishes/apply", json={}).status_code == 403

    # 3. Invalid & missing project IDs
    assert client.get("/api/projects/evil_id/detail-finishes").status_code == 403
    assert client.get("/api/projects/nonexistent-proj/detail-finishes").status_code == 404

    # 4. Signed-out DXF upload auto-triggers schedule_auto_detail_finishes -> writes clean sign_in_required
    r_up = client.post(
        f"/api/projects/{pid}/upload",
        files=[("files", ("A-101.dxf", _make_arch_finishes_dxf_bytes(), "application/dxf"))],
    )
    assert r_up.status_code == 200, r_up.text
    assert detail_finishes.wait_for_auto_detail_finishes(pid, timeout_s=8.0) is True

    r_get = client.get(f"/api/projects/{pid}/detail-finishes")
    assert r_get.status_code == 200
    g_body = r_get.json()
    assert g_body["status"] == "sign_in_required"
    assert g_body["vision_available"] is False
    assert g_body["sign_in_url"] == "/settings#account-ai"

    # Explicit POST /extract while signed out returns clean sign_in_required
    r_ext = client.post(f"/api/projects/{pid}/detail-finishes/extract", json={})
    assert r_ext.status_code == 200
    assert r_ext.json()["status"] == "sign_in_required"
    assert r_ext.json()["ok"] is False

    # 5. Manual PUT /detail-finishes + POST /apply works without AI sign-in!
    payload = _sample_vision_payload()
    r_put = client.put(
        f"/api/projects/{pid}/detail-finishes",
        json={"materials": payload["materials"], "assignments": payload["assignments"], "auto_apply": False},
    )
    assert r_put.status_code == 200, r_put.text
    assert r_put.json()["status"] == "manual"

    r_app = client.post(f"/api/projects/{pid}/detail-finishes/apply", json={"rebuild_bim": True, "sync_takeoffs": True})
    assert r_app.status_code == 200, r_app.text
    app_data = r_app.json()
    assert app_data["ok"] is True
    assert app_data["coverings_count"] > 0
    assert app_data["takeoff_shapes_count"] > 0
    assert app_data["applied_summary"]["rooms_matched"] >= 2

    bim = json.loads((pdir / "bim_model.json").read_text(encoding="utf-8"))
    assert any(el.get("type") == "covering" and el.get("kind") == "covering" for el in bim["elements"])


def test_upload_auto_vision_live_cad_patch_bim_ifc4_and_boq_e2e(fin_api_ws):
    client, pid, pdir = fin_api_ws
    payload = _sample_vision_payload()
    vision_calls: list[str] = []

    def _caller(_project_id: str, sheet_id: str, _png: bytes, **_kw):
        vision_calls.append(sheet_id)
        return payload

    detail_finishes.VISION_CALLER = _caller

    # 1. Async CAD chunk upload auto-triggers detail_finishes after cad_jobs commits!
    dxf_bytes = _make_arch_finishes_dxf_bytes()
    r_chunk = client.post(
        f"/api/projects/{pid}/upload-chunk",
        data={"upload_id": "fin-cad-1", "name": "ArchFinishes.dxf", "index": "0", "total": "1", "async_cad": "1"},
        files={"chunk": ("chunk", dxf_bytes, "application/octet-stream")},
    )
    assert r_chunk.status_code == 200, r_chunk.text
    job_id = r_chunk.json()["job"]["job_id"]

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        st = client.get(f"/api/projects/{pid}/cad-jobs/{job_id}").json()
        if st["state"] in ("completed", "failed", "cancelled"):
            assert st["state"] == "completed", st
            break
        time.sleep(0.05)

    assert detail_finishes.wait_for_auto_detail_finishes(pid, timeout_s=15.0) is True
    assert len(vision_calls) >= 1

    # 2. Verify GET /detail-finishes, 3D BIM coverings + wall/room finish metadata, and Takeoff shapes
    r_df = client.get(f"/api/projects/{pid}/detail-finishes")
    assert r_df.status_code == 200
    df_json = r_df.json()
    assert df_json["status"] == "ready"
    assert df_json["applied_summary"]["rooms_matched"] == 2
    by_mat_before = {t["code"]: t for t in df_json["applied_summary"]["totals_by_material"]}
    ht_area_before = by_mat_before["HT-1"]["area_m2"]
    ht_vol_before = by_mat_before["HT-1"]["volume_m3"]
    assert ht_area_before == pytest.approx(29.0, abs=0.25)  # 9.0 + 20.0 m2
    assert ht_vol_before == pytest.approx(ht_area_before * 0.04, abs=1e-3)

    r_bim = client.get(f"/api/projects/{pid}/bim")
    assert r_bim.status_code == 200
    bim_json = r_bim.json()
    assert bim_json["summary"]["by_kind"]["covering"] > 0
    coverings = [e for e in bim_json["elements"] if e.get("type") == "covering"]
    assert {"floor", "ceiling", "wall_band", "skirting", "waterproofing"} <= {c.get("subtype") for c in coverings}

    # Verify bim_builder.build_3d_bim attaches room_finishes onto architectural walls & bim["rooms"]
    r_build = client.post(f"/api/projects/{pid}/bim/build", json={"disciplines": ["architectural", "structural", "mep"]})
    assert r_build.status_code == 200, r_build.text
    built = r_build.json()
    assert built["summary"]["architectural"]["coverings"] >= len(coverings)
    walls_with_finishes = [e for e in built["bim"]["elements"] if e["kind"] == "wall" and e.get("room_finishes")]
    assert len(walls_with_finishes) >= 1
    assert len(built["bim"].get("rooms") or []) >= 2

    # Verify annotations.json has metric finish takeoff shapes (m2 / m / m3)
    ann_before = client.get(f"/api/projects/{pid}/canvas/annotations").json()
    df_shapes_before = [s for s in ann_before["shapes"] if (s.get("origin") or {}).get("source") == "detail_finishes"]
    assert len(df_shapes_before) > 0
    assert any((s.get("computed") or {}).get("volume_m3", 0) > 0 for s in df_shapes_before)

    # 3. PATCH /cad/sheets/{sheet_id} expanding BEDROOM east wall from x=12000mm to x=14000mm (+8 m2)
    src_dir = pdir / "source"
    sc = cad_scene.load_cad_scene(src_dir, "ArchFinishes.cad")
    bed_poly_ent = next(e for e in sc["entities"] if e.get("type") == "LWPOLYLINE" and e.get("layer") == "A-WALL")
    updated_ent = dict(bed_poly_ent)
    updated_ent["pts"] = [[7000.0, 9000.0], [14000.0, 9000.0], [14000.0, 13000.0], [7000.0, 13000.0]]

    r_patch = client.patch(
        f"/api/projects/{pid}/cad/sheets/ArchFinishes.cad",
        json={"base_rev": sc["rev"], "update": [updated_ent]},
    )
    assert r_patch.status_code == 200, r_patch.text
    p_json = r_patch.json()
    assert p_json.get("finishes_synced") is True
    by_mat_after = {t["code"]: t for t in p_json["applied_summary"]["totals_by_material"]}
    assert by_mat_after["HT-1"]["area_m2"] > ht_area_before + 7.0
    assert by_mat_after["HT-1"]["volume_m3"] > ht_vol_before + 0.25

    # Verify live-updated BIM coverings & annotations reflect the expanded bedroom
    bim_after = client.get(f"/api/projects/{pid}/bim").json()
    bed_floor_cov = next(
        e for e in bim_after["elements"]
        if e.get("type") == "covering" and e.get("subtype") == "floor" and "BEDROOM" in str(e.get("room") or "").upper()
    )
    assert bed_floor_cov["area_m2"] == pytest.approx(28.0, abs=0.25)

    ann_after = client.get(f"/api/projects/{pid}/canvas/annotations").json()
    bed_floor_shp = next(
        s for s in ann_after["shapes"]
        if (s.get("origin") or {}).get("source") == "detail_finishes"
        and (s.get("origin") or {}).get("subtype") == "floor"
        and "BEDROOM" in str((s.get("origin") or {}).get("room") or "").upper()
    )
    assert bed_floor_shp["computed"]["area_m2"] == pytest.approx(28.0, abs=0.25)
    assert bed_floor_shp["computed"]["volume_m3"] == pytest.approx(28.0 * 0.04, abs=1e-3)

    # PUT /cad/sheets/{sheet_id} shrinking BEDROOM back to 12000mm also live-syncs finishes
    sc_now = cad_scene.load_cad_scene(src_dir, "ArchFinishes.cad")
    for ent in sc_now["entities"]:
        if ent.get("id") == bed_poly_ent["id"]:
            ent["pts"] = [[7000.0, 9000.0], [12000.0, 9000.0], [12000.0, 13000.0], [7000.0, 13000.0]]
    r_put_cad = client.put(
        f"/api/projects/{pid}/cad/sheets/ArchFinishes.cad",
        json={"base_rev": sc_now["rev"], "scene": sc_now},
    )
    assert r_put_cad.status_code == 200, r_put_cad.text
    assert r_put_cad.json().get("finishes_synced") is True
    by_mat_put = {t["code"]: t for t in r_put_cad.json()["applied_summary"]["totals_by_material"]}
    assert by_mat_put["HT-1"]["area_m2"] == pytest.approx(29.0, abs=0.25)

    # 4. Test covering PATCH / accept / manual_edit protection / DELETE in bim_model CRUD
    bim_cur = client.get(f"/api/projects/{pid}/bim").json()
    bed_floor_cov = next(
        e for e in bim_cur["elements"]
        if e.get("type") == "covering" and e.get("subtype") == "floor" and "BEDROOM" in str(e.get("room") or "").upper()
    )
    r_cov_patch = client.patch(
        f"/api/projects/{pid}/bim/elements/{bed_floor_cov['id']}",
        json={"thickness_mm": 50.0},
    )
    assert r_cov_patch.status_code == 200
    assert r_cov_patch.json()["element"]["manual_edit"] is True
    assert r_cov_patch.json()["element"]["thickness_mm"] == pytest.approx(50.0)
    assert r_cov_patch.json()["element"]["thickness_m"] == pytest.approx(0.05)

    r_acc = client.post(f"/api/projects/{pid}/bim/accept", json={"discipline": "architectural"})
    assert r_acc.status_code == 200 and r_acc.json()["accepted_count"] >= 1

    # Re-running POST /bim/build preserves manual_edit=True covering thickness_mm=50.0!
    r_rebuild2 = client.post(f"/api/projects/{pid}/bim/build", json={"disciplines": ["architectural"]})
    assert r_rebuild2.status_code == 200
    rebuilt_cov = next(e for e in r_rebuild2.json()["bim"]["elements"] if e["id"] == bed_floor_cov["id"])
    assert rebuilt_cov["thickness_mm"] == pytest.approx(50.0)
    assert rebuilt_cov["manual_edit"] is True

    # DELETE /bim/elements/{cov_id} deletes a covering cleanly, and re-applying restores it
    r_del_cov = client.delete(f"/api/projects/{pid}/bim/elements/{bed_floor_cov['id']}")
    assert r_del_cov.status_code == 200
    assert not any(e["id"] == bed_floor_cov["id"] for e in client.get(f"/api/projects/{pid}/bim").json()["elements"])
    assert client.post(f"/api/projects/{pid}/detail-finishes/apply", json={"rebuild_bim": False, "sync_takeoffs": False}).status_code == 200
    assert any(e["id"] == bed_floor_cov["id"] for e in client.get(f"/api/projects/{pid}/bim").json()["elements"])

    # 5. GET /bim/ifc/export -> parse with ifcopenshell & validate IFC4 schema cleanly!
    r_ifc = client.get(f"/api/projects/{pid}/bim/ifc/export?disciplines=architectural,structural,mep")
    assert r_ifc.status_code == 200, r_ifc.text
    ifc = ifcopenshell.file.from_string(r_ifc.content.decode("utf-8"))
    assert ifc.schema == "IFC4"
    covs_ifc = ifc.by_type("IfcCovering")
    assert len(covs_ifc) >= 6

    predefs = {c.PredefinedType for c in covs_ifc}
    assert {"FLOORING", "CEILING", "SKIRTINGBOARD", "MEMBRANE", "CLADDING"} <= predefs

    geom_settings = ifcopenshell.geom.settings()
    for cov_ent in covs_ifc:
        psets = ifcopenshell.util.element.get_psets(cov_ent)
        assert "Pset_CoveringCommon" in psets
        assert "IBK_FinishSpec" in psets
        spec = psets["IBK_FinishSpec"]
        assert spec.get("MaterialCode")
        assert spec.get("MaterialName")
        assert spec.get("Category")
        assert spec.get("Room")
        assert spec.get("SourceSheet")

        qtos = ifcopenshell.util.element.get_psets(cov_ent, qtos_only=True)
        assert "Qto_CoveringBaseQuantities" in qtos
        qto = qtos["Qto_CoveringBaseQuantities"]
        assert qto["NetArea"] > 0.0
        assert qto["Width"] > 0.0
        assert qto["NetVolume"] > 0.0

        shape = ifcopenshell.geom.create_shape(geom_settings, cov_ent)
        assert len(shape.geometry.verts) >= 24

    logger = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(ifc, logger)
    assert logger.statements == [], f"IFC4 schema validation errors: {logger.statements}"

    # Structural-only IFC export omits IfcCovering
    r_ifc_str = client.get(f"/api/projects/{pid}/bim/ifc/export?disciplines=structural")
    assert r_ifc_str.status_code == 200
    assert len(ifcopenshell.file.from_string(r_ifc_str.content.decode("utf-8")).by_type("IfcCovering")) == 0

    # 6. GET /exports/boq.xlsx?audit=true includes 02_ARCHITECTURAL ceramic/paint/wall-panel/ceiling items
    r_boq = client.get(f"/api/projects/{pid}/exports/boq.xlsx?audit=true")
    assert r_boq.status_code == 200, r_boq.text
    wb = openpyxl.load_workbook(io.BytesIO(r_boq.content), data_only=False)
    assert "02_ARCHITECTURAL" in wb.sheetnames
    assert "Measurement_Audit" in wb.sheetnames

    ws_arch = wb["02_ARCHITECTURAL"]
    arch_tags = {str(ws_arch.cell(row=r, column=3).value or "").strip() for r in range(6, ws_arch.max_row + 1)}
    assert {"HT-1", "WT-3060", "PT-WR", "WPC-1", "CLG-WR", "SK-1", "WP-1"} <= arch_tags

    ws_aud = wb["Measurement_Audit"]
    aud_hdrs = [ws_aud.cell(row=1, column=c).value for c in range(1, 14)]
    assert "Thickness (mm)" in aud_hdrs and "Volume (m³)" in aud_hdrs

    # 7. Explicit POST /detail-finishes/extract?force=true refreshes cleanly
    r_reext = client.post(f"/api/projects/{pid}/detail-finishes/extract", json={"force": True, "auto_apply": True})
    assert r_reext.status_code == 200
    assert r_reext.json()["ok"] is True
    assert r_reext.json()["status"] == "ready"


def test_sync_upload_with_vision_caller_auto_triggers_coverings_and_takeoffs(fin_api_ws):
    client, pid, pdir = fin_api_ws
    payload = _sample_vision_payload()
    calls: list[str] = []

    def _caller(_project_id: str, sheet_id: str, _png: bytes, **_kw):
        calls.append(sheet_id)
        return payload

    detail_finishes.VISION_CALLER = _caller
    r_up = client.post(
        f"/api/projects/{pid}/upload",
        files=[("files", ("SyncPlan.dxf", _make_arch_finishes_dxf_bytes(), "application/dxf"))],
    )
    assert r_up.status_code == 200, r_up.text
    assert detail_finishes.wait_for_auto_detail_finishes(pid, timeout_s=15.0) is True
    assert len(calls) >= 1

    df_doc = client.get(f"/api/projects/{pid}/detail-finishes").json()
    assert df_doc["status"] == "ready"
    assert df_doc["applied_summary"]["coverings_count"] > 0
    assert df_doc["applied_summary"]["takeoff_shapes_count"] > 0
    assert (pdir / "bim_model.json").is_file()
    bim = json.loads((pdir / "bim_model.json").read_text(encoding="utf-8"))
    assert any(el.get("type") == "covering" for el in bim["elements"])


def test_bim_levels_ignores_sheet_codes_and_excludes_detail_sheets(fin_api_ws):
    import bim_levels

    _client, pid, pdir = fin_api_ws
    # 1. Verify sheet numbers never parse as negative elevations while real negative callouts still work
    assert bim_levels.parse_elevation_m("A-101 Fitout Plan") is None
    assert bim_levels.parse_elevation_m("S-201") is None
    assert bim_levels.parse_elevation_m("M-101") is None
    assert bim_levels.parse_elevation_m("E-101") is None
    assert bim_levels.parse_elevation_m("AR-201") is None
    assert bim_levels.parse_elevation_m("EL. -3.50") == pytest.approx(-3.5)
    assert bim_levels.parse_elevation_m("FFL -4.20 m") == pytest.approx(-4.2)
    assert bim_levels.parse_elevation_m("Level -1 (-3.5m)") == pytest.approx(-3.5)
    assert bim_levels.parse_elevation_m("-3.20") == pytest.approx(-3.2)

    # 2. Multi-sheet CAD bundle: sheet 1 = A-101 Fitout Plan, sheet 2 = A-201 INTERIOR FINISH DETAILS
    src = pdir / "source"
    sc1 = cad_scene.create_blank_cad_scene(
        "office.cad", "A-101 Fitout Plan", units_code="mm", width=20000.0, height=15000.0, sheet_no="A-101"
    )
    sc1["layout"] = "A-101 Fitout Plan"
    sc1["entities"] = [
        {"id": "t1", "type": "TEXT", "layer": "A-ANNO", "text": "A-101 Fitout Plan", "x": 1000.0, "y": 1000.0, "height": 300.0},
    ]
    sc2 = cad_scene.create_blank_cad_scene(
        "office.cad#2", "INTERIOR FINISH DETAILS", units_code="mm", width=20000.0, height=15000.0, sheet_no="A-201"
    )
    sc2["layout"] = "A-201 DETAILS"
    sc2["entities"] = [
        {"id": "t2", "type": "TEXT", "layer": "A-ANNO", "text": "A-201 INTERIOR FINISH DETAILS", "x": 1000.0, "y": 1000.0, "height": 300.0},
    ]
    cad_scene.write_cad_bundle(
        src, "office", [sc1, sc2], orig_name="office.dxf", orig_sha256="sha_office", converted_from="blank", split_mode="paper_space"
    )
    store.update_project(pid, source_files=[{"name": "office.cad", "kind": "plan", "format": "cad", "sha256": "sha_office", "pages": 2}])

    # Seed annotations.json where sheet 2 has short label "A-201" + units_per_px (simulating detail_finishes sync)
    ann_dir = pdir / "takeoff_canvas"
    ann_dir.mkdir(parents=True, exist_ok=True)
    (ann_dir / "annotations.json").write_text(json.dumps({
        "schema": "spline.takeoff_canvas.v1",
        "project_id": pid,
        "rev": 1,
        "sheets": [
            {"sheet_id": "office.cad", "label": "A-101", "units_per_px": 0.025},
            {"sheet_id": "office.cad#2", "label": "A-201", "units_per_px": 0.025},
        ],
        "conditions": [],
        "shapes": [],
    }), encoding="utf-8")

    lvl_res = bim_levels.extract_project_levels(pid, force=True)
    assert len(lvl_res["levels"]) == 1
    assert lvl_res["levels"][0]["name"] == "Ground Floor"
    assert lvl_res["levels"][0]["elevation_m"] == pytest.approx(0.0)
    assert "office.cad#2" not in lvl_res["sheet_floors"]

    al_res = bim_levels.align_project_sheets(pid, force=True)
    assert "office.cad" in al_res["sheet_alignments"]
    assert "office.cad#2" not in al_res["sheet_alignments"]


def test_bim_builder_excludes_detail_sheets_insert_stub_walls_and_parses_opening_dims(fin_api_ws):
    import bim_builder

    _client, pid, pdir = fin_api_ws
    src = pdir / "source"

    # Sheet 1: 8m x 6m room with double-line A-WALL + INSERTs (DOOR-SLIDE-4000X2600, WINDOW-2400x1800, WIN-1200)
    # whose block definitions contain 4-pt closed LWPOLYLINE frames that MUST NOT become stub walls!
    sc1 = cad_scene.create_blank_cad_scene(
        "villa.cad", "VILLA GROUND FLOOR PLAN", units_code="mm", width=20000.0, height=15000.0, sheet_no="A-101"
    )
    sc1["layout"] = "A-101 VILLA PLAN"
    sc1["blocks"] = {
        "DOOR-SLIDE-4000X2600": {
            "base": [0.0, 0.0],
            "entities": [
                {"id": "bd1", "type": "LWPOLYLINE", "layer": "A-DOOR", "closed": True, "pts": [[-2000.0, -75.0], [2000.0, -75.0], [2000.0, 75.0], [-2000.0, 75.0]]},
            ],
        },
        "WINDOW-2400x1800": {
            "base": [0.0, 0.0],
            "entities": [
                {"id": "bw1", "type": "LWPOLYLINE", "layer": "A-GLAZ", "closed": True, "pts": [[-1200.0, -75.0], [1200.0, -75.0], [1200.0, 75.0], [-1200.0, 75.0]]},
            ],
        },
        "WIN-1200": {
            "base": [0.0, 0.0],
            "entities": [
                {"id": "bw2", "type": "LWPOLYLINE", "layer": "0", "closed": True, "pts": [[-600.0, -75.0], [600.0, -75.0], [600.0, 75.0], [-600.0, 75.0]]},
            ],
        },
    }
    sc1["entities"] = [
        # South wall (8.0m, y=4000)
        {"id": "ws1", "type": "LINE", "layer": "A-WALL", "x1": 2000.0, "y1": 3925.0, "x2": 10000.0, "y2": 3925.0},
        {"id": "ws2", "type": "LINE", "layer": "A-WALL", "x1": 2000.0, "y1": 4075.0, "x2": 10000.0, "y2": 4075.0},
        # North wall (8.0m, y=10000)
        {"id": "wn1", "type": "LINE", "layer": "A-WALL", "x1": 2000.0, "y1": 9925.0, "x2": 10000.0, "y2": 9925.0},
        {"id": "wn2", "type": "LINE", "layer": "A-WALL", "x1": 2000.0, "y1": 10075.0, "x2": 10000.0, "y2": 10075.0},
        # West wall (6.0m, x=2000)
        {"id": "ww1", "type": "LINE", "layer": "A-WALL", "x1": 1925.0, "y1": 4000.0, "x2": 1925.0, "y2": 10000.0},
        {"id": "ww2", "type": "LINE", "layer": "A-WALL", "x1": 2075.0, "y1": 4000.0, "x2": 2075.0, "y2": 10000.0},
        # East wall (6.0m, x=10000)
        {"id": "we1", "type": "LINE", "layer": "A-WALL", "x1": 9925.0, "y1": 4000.0, "x2": 9925.0, "y2": 10000.0},
        {"id": "we2", "type": "LINE", "layer": "A-WALL", "x1": 10075.0, "y1": 4000.0, "x2": 10075.0, "y2": 10000.0},
        # Openings
        {"id": "ins_d", "type": "INSERT", "layer": "A-DOOR", "block": "DOOR-SLIDE-4000X2600", "x": 6000.0, "y": 4000.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0, "attribs": {}},
        {"id": "ins_w1", "type": "INSERT", "layer": "A-GLAZ", "block": "WINDOW-2400x1800", "x": 6000.0, "y": 10000.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0, "attribs": {"SILL": "400"}},
        {"id": "ins_w2", "type": "INSERT", "layer": "A-GLAZ", "block": "WIN-1200", "x": 10000.0, "y": 7000.0, "sx": 1.0, "sy": 1.0, "rotation": 90.0, "attribs": {}},
    ]

    # Sheet 2: Detail & elevation sheet with border lines that MUST NOT become walls
    sc2 = cad_scene.create_blank_cad_scene(
        "villa.cad#2", "MATERIAL & ELEVATION DETAILS", units_code="mm", width=20000.0, height=15000.0, sheet_no="A-201"
    )
    sc2["layout"] = "A-201 DETAILS"
    sc2["entities"] = [
        {"id": "det1", "type": "LINE", "layer": "0", "x1": 500.0, "y1": 500.0, "x2": 19500.0, "y2": 500.0},
        {"id": "det2", "type": "LINE", "layer": "0", "x1": 500.0, "y1": 700.0, "x2": 19500.0, "y2": 700.0},
    ]

    cad_scene.write_cad_bundle(
        src, "villa", [sc1, sc2], orig_name="villa.dwg", orig_sha256="sha_villa", converted_from="blank", split_mode="paper_space"
    )
    store.update_project(pid, source_files=[{"name": "villa.cad", "kind": "plan", "format": "cad", "sha256": "sha_villa", "pages": 2}])
    ann_dir = pdir / "takeoff_canvas"
    ann_dir.mkdir(parents=True, exist_ok=True)
    (ann_dir / "annotations.json").write_text(json.dumps({
        "schema": "spline.takeoff_canvas.v1",
        "project_id": pid,
        "rev": 1,
        "sheets": [
            {"sheet_id": "villa.cad", "label": "A-101"},
            {"sheet_id": "villa.cad#2", "label": "A-201", "units_per_px": 0.025},
        ],
        "conditions": [],
        "shapes": [],
    }), encoding="utf-8")

    built = bim_builder.build_3d_bim(pid, disciplines=["architectural"])
    walls = [e for e in built["bim"]["elements"] if e["kind"] == "wall"]
    # Exactly 4 perimeter walls from sheet 1; zero walls from sheet 2; zero stub walls from window blocks!
    assert len(walls) == 4
    assert all(w["source_sheet"] == "villa.cad" for w in walls)
    lengths = sorted(round(((w["x2_m"] - w["x1_m"]) ** 2 + (w["y2_m"] - w["y1_m"]) ** 2) ** 0.5, 2) for w in walls)
    assert lengths == [6.0, 6.0, 8.0, 8.0]

    all_ops = [op for w in walls for op in (w.get("openings") or [])]
    by_tag = {op["tag"]: op for op in all_ops}
    assert "DOOR-SLIDE-4000X2600" in by_tag
    assert by_tag["DOOR-SLIDE-4000X2600"]["kind"] == "door"
    assert by_tag["DOOR-SLIDE-4000X2600"]["width_m"] == pytest.approx(4.0, abs=1e-3)
    assert by_tag["DOOR-SLIDE-4000X2600"]["height_m"] == pytest.approx(2.6, abs=1e-3)

    assert "WINDOW-2400X1800" in by_tag
    assert by_tag["WINDOW-2400X1800"]["kind"] == "window"
    assert by_tag["WINDOW-2400X1800"]["width_m"] == pytest.approx(2.4, abs=1e-3)
    assert by_tag["WINDOW-2400X1800"]["height_m"] == pytest.approx(1.8, abs=1e-3)
    assert by_tag["WINDOW-2400X1800"]["sill_m"] == pytest.approx(0.4, abs=1e-3)

    assert "WIN-1200" in by_tag
    assert by_tag["WIN-1200"]["kind"] == "window"
    assert by_tag["WIN-1200"]["width_m"] == pytest.approx(1.2, abs=1e-3)


def test_ifc_export_zero_sill_storefront_and_waste_pct(fin_api_ws):
    from mep_ifc.ifc_export import export_unified_ifc

    _client, pid, _pdir = fin_api_ws
    bim = bim_model.save_bim(pid, {
        "levels": [{"index": 0, "name": "Ground Floor", "elevation_m": 0.0, "height_m": 3.5}],
        "elements": [
            {
                "id": "w_sf",
                "kind": "wall",
                "discipline": "architectural",
                "floor_index": 0,
                "x1_m": 0.0,
                "y1_m": 0.0,
                "x2_m": 10.0,
                "y2_m": 0.0,
                "thickness_m": 0.2,
                "height_m": 3.5,
                "openings": [
                    {"id": "op_sf1", "kind": "window", "offset_m": 2.0, "width_m": 4.5, "height_m": 3.0, "sill_m": 0.0, "tag": "SF1"},
                ],
            },
            {
                "id": "cov_waste_10",
                "kind": "covering",
                "type": "covering",
                "subtype": "floor",
                "category": "floor_ceramic",
                "discipline": "architectural",
                "floor_index": 0,
                "material_code": "HT-60",
                "material_name": "Homogeneous Tile",
                "room": "SHOWROOM",
                "source_sheet": "A-101.cad",
                "thickness_mm": 35.0,
                "waste_pct": 10.0,
                "polygon_m": [[0.0, 0.0], [10.0, 0.0], [10.0, 8.0], [0.0, 8.0]],
            },
            {
                "id": "cov_waste_8",
                "kind": "covering",
                "type": "covering",
                "subtype": "ceiling",
                "category": "ceiling",
                "discipline": "architectural",
                "floor_index": 0,
                "material_code": "CLG-1",
                "material_name": "Gypsum Board",
                "room": "SHOWROOM",
                "source_sheet": "A-101.cad",
                "thickness_mm": 12.0,
                "z_from_m": 3.2,
                "material_waste_pct": 8.0,
                "polygon_m": [[0.0, 0.0], [10.0, 0.0], [10.0, 8.0], [0.0, 8.0]],
            },
        ],
    })
    ifc_bytes = export_unified_ifc(None, None, bim_model=bim, disciplines=["architectural"])
    ifc = ifcopenshell.file.from_string(ifc_bytes.decode("utf-8"))
    logger = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(ifc, logger)
    assert logger.statements == []

    wins = ifc.by_type("IfcWindow")
    assert len(wins) == 1
    sf1 = wins[0]
    assert sf1.OverallWidth == pytest.approx(4.5, abs=1e-3)
    assert sf1.OverallHeight == pytest.approx(3.0, abs=1e-3)
    mat_sf1 = ifcopenshell.util.placement.get_local_placement(sf1.ObjectPlacement)
    assert float(mat_sf1[2, 3]) == pytest.approx(0.0, abs=1e-3)

    cov_psets = {c.Tag: ifcopenshell.util.element.get_psets(c)["IBK_FinishSpec"] for c in ifc.by_type("IfcCovering")}
    assert cov_psets["HT-60"]["WastePct"] == pytest.approx(10.0, abs=1e-4)
    assert cov_psets["CLG-1"]["WastePct"] == pytest.approx(8.0, abs=1e-4)


def test_bim_builder_cm_inch_openings_attdef_curved_walls_superseded_and_design_issues(fin_api_ws):
    import bim_builder
    import mep_api

    client, pid, pdir = fin_api_ws
    src = pdir / "source"

    # A. Verify cm ($INSUNITS=5) and inch ($INSUNITS=1) opening dim parsing directly
    assert bim_builder._parse_opening_dims(
        "STOREFRONT-450x300cm", "window", attribs={"WIDTH": "450cm", "HEIGHT": "300cm", "SILL": "0"}, units_code="cm"
    ) == pytest.approx((4.5, 3.0, 0.0), abs=1e-3)
    assert bim_builder._parse_opening_dims(
        "W1", "window", attribs={"WIDTH": '60"', "HEIGHT": '48"', "SILL": '36"'}, units_code="in"
    ) == pytest.approx((1.524, 1.2192, 0.9144), abs=1e-3)
    assert bim_builder._parse_opening_dims(
        "D-ROLL-120\"x120\"", "door", units_code="in"
    ) == pytest.approx((3.048, 3.048, 0.0), abs=1e-3)

    # B. Superseded Rev1.cad MUST be skipped; Rev2.cad (#1 curved wall + ATTDEF door + #2 Detail) -> 0 Rev1 walls & 0 multi-sheet-floor warnings!
    sc_rev1 = cad_scene.create_blank_cad_scene(
        "Rev1.cad", "GROUND FLOOR PLAN", units_code="mm", width=20000.0, height=15000.0, sheet_no="A-101"
    )
    sc_rev1["entities"] = [
        {"id": "r1_w1", "type": "LINE", "layer": "A-WALL", "x1": 1000.0, "y1": 1000.0, "x2": 15000.0, "y2": 1000.0},
    ]
    cad_scene.write_cad_bundle(
        src, "Rev1", [sc_rev1], orig_name="Rev1.dxf", orig_sha256="sha_r1", converted_from="blank", split_mode="paper_space"
    )

    sc_rev2_p1 = cad_scene.create_blank_cad_scene(
        "Rev2.cad", "MOSQUE GROUND FLOOR PLAN", units_code="in", width=800.0, height=600.0, sheet_no="A-101"
    )
    sc_rev2_p1["layout"] = "A-101 PLAN"
    sc_rev2_p1["blocks"] = {
        "DOOR-TAGGED": {
            "base": [0.0, 0.0],
            "entities": [
                {"id": "d_leaf", "type": "LINE", "layer": "A-DOOR", "x1": -18.0, "y1": 0.0, "x2": 18.0, "y2": 0.0},
                {"id": "d_att", "type": "ATTDEF", "layer": "A-ANNO", "text": "TAG", "x": 150.0, "y": 40.0, "height": 6.0},
            ],
        },
    }
    sc_rev2_p1["entities"] = [
        # Straight south wall (240 in = 6.096 m) + curved semicircular bulge north Mihrab (R=120 in = 3.048 m) + ARC wall
        {"id": "w_s", "type": "LINE", "layer": "A-WALL", "x1": 100.0, "y1": 100.0, "x2": 340.0, "y2": 100.0},
        {"id": "w_curve", "type": "LWPOLYLINE", "layer": "A-WALL", "closed": False, "pts": [[100.0, 300.0, 1.0], [340.0, 300.0]]},
        {"id": "w_arc", "type": "ARC", "layer": "A-WALL", "cx": 550.0, "cy": 250.0, "r": 60.0, "startAngle": 0.0, "endAngle": 3.14159},
        {"id": "ins_d1", "type": "INSERT", "layer": "A-DOOR", "block": "DOOR-TAGGED", "x": 220.0, "y": 100.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0, "attribs": {"TAG": "D1"}},
    ]
    sc_rev2_p2 = cad_scene.create_blank_cad_scene(
        "Rev2.cad#2", "INTERIOR FINISH DETAILS", units_code="in", width=800.0, height=600.0, sheet_no="A-201"
    )
    sc_rev2_p2["layout"] = "A-201 DETAILS"
    sc_rev2_p2["entities"] = [
        {"id": "d_ln", "type": "LINE", "layer": "0", "x1": 10.0, "y1": 10.0, "x2": 790.0, "y2": 10.0},
    ]
    cad_scene.write_cad_bundle(
        src, "Rev2", [sc_rev2_p1, sc_rev2_p2], orig_name="Rev2.dxf", orig_sha256="sha_r2", converted_from="blank", split_mode="paper_space"
    )

    store.update_project(pid, source_files=[
        {"name": "Rev1.cad", "kind": "plan", "format": "cad", "sha256": "sha_r1", "pages": 1, "superseded_by": "Rev2.cad"},
        {"name": "Rev2.cad", "kind": "plan", "format": "cad", "sha256": "sha_r2", "pages": 2},
    ])
    # Pre-seed stale alignment for superseded Rev1.cad and annotations for Rev2.cad#1 & #2
    bim_model.save_bim(pid, {
        "levels": [{"index": 0, "name": "Ground Floor", "elevation_m": 0.0, "height_m": 3.5}],
        "sheet_alignments": {"Rev1.cad": {"sheet_id": "Rev1.cad", "floor_index": 0, "manual_edit": True}},
        "elements": [],
    })
    ann_dir = pdir / "takeoff_canvas"
    ann_dir.mkdir(parents=True, exist_ok=True)
    (ann_dir / "annotations.json").write_text(json.dumps({
        "schema": "spline.takeoff_canvas.v1",
        "project_id": pid,
        "rev": 1,
        "sheets": [
            {"sheet_id": "Rev1.cad", "label": "A-101", "units_per_px": 0.025},
            {"sheet_id": "Rev2.cad", "label": "A-101"},
            {"sheet_id": "Rev2.cad#2", "label": "A-201"},
        ],
        "conditions": [],
        "shapes": [],
    }), encoding="utf-8")

    built = bim_builder.build_3d_bim(pid, disciplines=["architectural"])
    walls = [e for e in built["bim"]["elements"] if e["kind"] == "wall"]
    # Superseded Rev1.cad MUST be completely absent from walls AND pruned from sheet_alignments!
    assert all(w["source_sheet"] == "Rev2.cad" for w in walls)
    assert "Rev1.cad" not in built["bim"]["sheet_alignments"]
    assert "Rev2.cad#2" not in built["bim"]["sheet_alignments"]
    # Curved bulge + ARC tessellated into host wall chords (more than just the 1 straight wall!)
    assert len(walls) >= 10
    # Door D1 bbox ignored ATTDEF at x=150" so width is ~36" (0.9144 m), NOT 168" (4.26 m)!
    d1 = next(op for w in walls for op in (w.get("openings") or []) if op["tag"] == "D1")
    assert d1["width_m"] == pytest.approx(36.0 * 0.0254, abs=0.02)

    # C. Verify MEP solve design_issues produces ZERO false multi-sheet-floor warnings on Plan + Detail CAD set
    r_solve = client.post(f"/api/projects/{pid}/mep/solve", json={"include": ["design_issues"]})
    assert r_solve.status_code == 200, r_solve.text
    raw_di = r_solve.json().get("design_issues") or []
    issues = raw_di.get("issues") or [] if isinstance(raw_di, dict) else raw_di
    assert not any(iss.get("kind") == "multi-sheet-floor" for iss in issues)

    # Also verify direct design_issues fallback excludes explicit detail-named Sheet even without cad_manifest
    from mep_engine.document.schema import Sheet
    from mep_engine.orchestrator.design_issues import collect_design_issues
    from mep_engine.orchestrator.project_solver import solve_project

    rec = mep_api._load_or_init(pid)
    doc = mep_api._document(pid, rec)
    assert [s.id for s in doc.sheets] == ["Rev2.cad"]
    doc.sheets.append(Sheet(id="Rev2.cad#2", name="A-201 INTERIOR FINISH DETAILS"))
    doc.sheet_floors["Rev2.cad#2"] = 0
    direct_issues = collect_design_issues(solve_project(doc))
    assert not any(iss.kind == "multi-sheet-floor" for iss in direct_issues)


