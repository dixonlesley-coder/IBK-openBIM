"""Comprehensive tests for Standardized Contractor BOQ Excel (.xlsx) export."""
from __future__ import annotations

import io
import json

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import boq_export
import costbook
import main
import plan_index
import settings
import store
from modules.estimator_guide import pipeline
from modules.estimator_guide.model import EstimateLine, Measure, MeasureBucket, ScopeItem, WorksheetModel


@pytest.fixture
def boq_env(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path / "projects")
    (tmp_path / "projects").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SPLINE_PRICING_FILE", "/nonexistent")
    monkeypatch.setattr(costbook, "load_for_pricing", costbook._empty)
    monkeypatch.setattr(
        settings,
        "get_settings",
        lambda: {
            "company_name": "PT Kontraktor Nusantara",
            "currency": "IDR",
            "units_system": "metric",
            "default_material_margin_pct": 15.0,
            "default_labor_margin_pct": 20.0,
            "default_tax_rate_pct": 11.0,
        },
    )
    return tmp_path / "projects"


def test_discipline_classification_all_9_including_mv_hv_electrical_and_electronics():
    # Structural & Architectural & Site & General
    assert boq_export.classify_discipline(trade="concrete", description="K-350 Ready Mix Concrete") == "structural"
    assert boq_export.classify_discipline(description="PONDASI Bored Pile D600", sheet_no="S-101") == "structural"
    assert boq_export.classify_discipline(trade="flooring", description="Homogeneous Tile 600x600") == "architectural"
    assert boq_export.classify_discipline(trade="sitework", description="Asphalt Paving 5cm") == "site_civil"
    assert boq_export.classify_discipline(trade="general", description="Project Mobilization") == "general"

    # Plumbing, Fire Protection, HVAC
    assert boq_export.classify_discipline(trade="plumbing", csi_code="22 11 00", description="PPR-PN16 Pipe DN50") == "plumbing"
    assert boq_export.classify_discipline(trade="fire sprinkler", csi_code="21 13 00", description="Fire Hydrant Box") == "fire_protection"
    assert boq_export.classify_discipline(trade="mechanical", csi_code="23 31 00", description="GI Supply Duct") == "hvac"

    # Electrical encompasses LV + MV + HV
    assert boq_export.classify_discipline(trade="electrical", description="LVMDP Main Switchboard 2500A") == "electrical"
    assert boq_export.classify_discipline(trade="medium voltage", description="20kV RMU Cubicle Switchgear") == "electrical"
    assert boq_export.classify_discipline(description="Oil Immersed Transformer 1600kVA 20kV/400V") == "electrical"
    assert boq_export.classify_discipline(trade="high voltage", description="150kV Overhead HV Line & Genset 1000kVA") == "electrical"
    assert boq_export.classify_discipline(csi_code="26 24 16", description="Sub-Distribution Panel") == "electrical"

    # Electronics encompasses Networking, Sound System, Fire Alarm, Automation, CCTV, BAS
    assert boq_export.classify_discipline(trade="low voltage", description="Cat6A Structured Cabling") == "electronics"
    assert boq_export.classify_discipline(trade="electronics", description="42U Server Rack & Core Network Switch") == "electronics"
    assert boq_export.classify_discipline(description="Public Address Ceiling Speaker 6W PA System") == "electronics"
    assert boq_export.classify_discipline(trade="fire alarm", csi_code="28 46 00", description="Addressable Smoke Detector & FACP") == "electronics"
    assert boq_export.classify_discipline(description="CCTV 4MP IP Dome Camera + NVR") == "electronics"
    assert boq_export.classify_discipline(trade="BAS", description="Building Automation System DDC Controller PLC") == "electronics"
    # Whole-word boundary regression guards (no 'pa' in 'paint', 'lan' in 'landscaping', 'ac' in 'access')
    assert boq_export.classify_discipline(trade="paint", description="Interior Latex Paint") == "architectural"
    assert boq_export.classify_discipline(trade="landscaping", description="Tree Planting") == "site_civil"
    assert boq_export.classify_discipline(description="Access Door Flush Mount") == "architectural"


def test_area_sectioning_ordering_rollup_and_excel_layout(boq_env, monkeypatch):
    pid = store.create_project("Menara IBK Tower", "", "", "")["id"]
    pdir = boq_env / pid

    # Sheet metadata from plan index (for sheet numbers + floor titles)
    monkeypatch.setattr(
        plan_index,
        "summary",
        lambda _pid: {
            "sheets": [
                {"sheet_id": "arch.pdf", "sheet_no": "A-001", "title": "DENAH BASEMENT 1"},
                {"sheet_id": "arch.pdf#2", "sheet_no": "A-101", "title": "GROUND FLOOR FINISH PLAN"},
                {"sheet_id": "arch.pdf#3", "sheet_no": "A-201", "title": "DENAH LANTAI 2"},
                {"sheet_id": "elec.pdf", "sheet_no": "E-101", "title": "20kV MV & LV POWER GROUND FLOOR"},
                {"sheet_id": "elv.pdf", "sheet_no": "ELV-101", "title": "ELECTRONICS & CCTV LEVEL 2"},
            ]
        },
    )

    ann = {
        "units": "metric",
        "shape_labels": ["Zone East"],
        "sheets": [
            {"sheet_id": "arch.pdf", "units_per_px": 0.1},
            {"sheet_id": "arch.pdf#2", "units_per_px": 0.1},
            {"sheet_id": "arch.pdf#3", "units_per_px": 0.1},
            {"sheet_id": "elec.pdf", "units_per_px": 0.1},
            {"sheet_id": "elv.pdf", "units_per_px": 0.1},
        ],
        "conditions": [
            {"id": "c_tile", "finish_tag": "HT-1", "name": "Homogeneous Tile 600x600", "trade": "flooring", "measure_role": "floor_area"},
            {"id": "c_danger", "finish_tag": "HT-X", "name": '=HYPERLINK("https://evil.invalid","Click")', "trade": "paint", "measure_role": "floor_area"},
            {"id": "c_mv", "finish_tag": "MV-SWG", "name": "20kV MV Switchgear Cubicle", "trade": "medium voltage", "measure_role": "count"},
            {"id": "c_cctv", "finish_tag": "CAM-01", "name": "CCTV IP Dome Camera 4MP", "trade": "electronics", "measure_role": "count"},
            {"id": "c_pa", "finish_tag": "PA-SPK", "name": "Public Address Ceiling Speaker", "trade": "sound system", "measure_role": "count"},
            {"id": "c_bas", "finish_tag": "BAS-01", "name": "BAS Automation DDC Controller", "trade": "BAS", "measure_role": "count"},
        ],
        "shapes": [
            # Identical item HT-1 twice on Ground Floor -> rolls up into 1 row with combined qty and rooms!
            {"id": "sh1", "condition_id": "c_tile", "sheet_id": "arch.pdf#2", "measure_role": "floor_area", "label": "Lobby", "origin": {"room": "Lobby"}, "computed": {"area_sf": 100.0}},
            {"id": "sh2", "condition_id": "c_tile", "sheet_id": "arch.pdf#2", "measure_role": "floor_area", "label": "Corridor", "origin": {"room": "Corridor"}, "computed": {"area_sf": 50.0}},
            # Basement 1 section -> sorts BEFORE Ground Floor
            {"id": "sh3", "condition_id": "c_tile", "sheet_id": "arch.pdf", "measure_role": "floor_area", "origin": {"room": "Parking"}, "computed": {"area_sf": 200.0}},
            # Explicit Shape Label Zone East overrides sheet title
            {"id": "sh4", "condition_id": "c_danger", "sheet_id": "arch.pdf#3", "measure_role": "floor_area", "label": "Zone East", "computed": {"area_sf": 107.6391}},
            # Electrical MV
            {"id": "sh5", "condition_id": "c_mv", "sheet_id": "elec.pdf", "measure_role": "count", "computed": {"count": 3}},
            # Electronics (CCTV + PA + BAS)
            {"id": "sh6", "condition_id": "c_cctv", "sheet_id": "elv.pdf", "measure_role": "count", "computed": {"count": 12}},
            {"id": "sh7", "condition_id": "c_pa", "sheet_id": "elv.pdf", "measure_role": "count", "computed": {"count": 8}},
            {"id": "sh8", "condition_id": "c_bas", "sheet_id": "elv.pdf", "measure_role": "count", "computed": {"count": 2}},
        ],
    }
    (pdir / "takeoff_canvas").mkdir(parents=True, exist_ok=True)
    (pdir / "takeoff_canvas" / "annotations.json").write_text(json.dumps(ann))

    # Add an Estimate line for HT-1 with real Material + Labor direct costs so we test live margin formulas!
    import pricing as pricing_mod
    est_mat = EstimateLine(
        id="est_mat",
        scope_item_ref="c_tile",
        finish_tag="HT-1",
        item="Homogeneous Tile 600x600",
        role="finish",
        unit="sf",
        qty=350.0,
        cost_category="material",
        basis="area_sf",
    )
    est_lab = EstimateLine(
        id="est_lab",
        scope_item_ref="c_tile",
        finish_tag="HT-1",
        item="Homogeneous Tile 600x600",
        role="labor",
        unit="sf",
        qty=350.0,
        cost_category="labor",
        basis="area_sf",
    )
    model = WorksheetModel(
        project_id=pid,
        currency="IDR",
        units_system="metric",
        material_margin_pct=20.0,
        labor_margin_pct=25.0,
        tax_rate_pct=11.0,
        scope_items=[
            ScopeItem(
                id="c_tile",
                finish_tag="HT-1",
                trade="flooring",
                description="Homogeneous Tile 600x600",
                measure=Measure(area_sf=350.0),
                measure_by=[
                    MeasureBucket(floor="Basement 1", room="Parking", area_sf=200.0),
                    MeasureBucket(floor="Ground Floor", room="Lobby", area_sf=100.0),
                    MeasureBucket(floor="Ground Floor", room="Corridor", area_sf=50.0),
                ],
            )
        ],
        estimate_lines=[est_mat, est_lab],
        finish_price_overrides={"homogeneous tile 600x600": 10.0},
        labor_rate_overrides={"homogeneous tile 600x600": 5.0, "flooring": 5.0},
        line_overrides={
            pricing_mod.line_key(est_mat): {"unit_cost": 10.0},
            pricing_mod.line_key(est_lab): {"unit_cost": 5.0},
        },
    )
    pipeline.save_model(pid, model)

    data = boq_export.build(pid, include_audit=True)
    # Only Architectural, Electrical, Electronics should be populated (empty Structural/Plumbing/Fire/HVAC/Site/General omitted)
    assert [d["sheet_name"] for d in data["disciplines"]] == [
        "02_ARCHITECTURAL",
        "06_ELECTRICAL",
        "07_ELECTRONICS",
    ]

    arch_disc = data["disciplines"][0]
    area_names = [a["name"] for a in arch_disc["areas"]]
    assert area_names == ["Basement 1", "Ground Floor", "Zone East"]
    # Rolled up HT-1 on Ground Floor: 150 SF -> 13.9355 m², rooms Lobby & Corridor listed in Remarks
    gf_item = arch_disc["areas"][1]["items"][0]
    assert gf_item["description"] == "Homogeneous Tile 600x600"
    assert gf_item["unit"] == "m²"
    assert gf_item["qty"] == pytest.approx(150.0 * (0.3048 ** 2), rel=1e-3)
    assert "Corridor" in gf_item["remarks"] and "Lobby" in gf_item["remarks"]
    assert "A-101" in gf_item["remarks"]
    # Paired material + labor base costs populated cleanly!
    assert gf_item["base_mat"] is not None and gf_item["base_mat"] > 0
    assert gf_item["base_lab"] is not None and gf_item["base_lab"] > 0

    # Render workbook WITHOUT audit
    xb_no_audit = boq_export.xlsx(data, include_audit=False)
    wb1 = load_workbook(io.BytesIO(xb_no_audit), data_only=False)
    assert wb1.sheetnames == ["SUMMARY", "02_ARCHITECTURAL", "06_ELECTRICAL", "07_ELECTRONICS"]

    # Check editable Gross Margin cells on SUMMARY
    ws_sum = wb1["SUMMARY"]
    assert ws_sum["C8"].value == pytest.approx(0.20)
    assert ws_sum["C9"].value == pytest.approx(0.25)
    # Check cross-sheet formula links from SUMMARY to each discipline tab
    assert ws_sum["C12"].value == "02_ARCHITECTURAL"
    assert str(ws_sum["D12"].value).startswith("='02_ARCHITECTURAL'!F")
    assert str(ws_sum["E12"].value).startswith("='02_ARCHITECTURAL'!G")
    assert str(ws_sum["F12"].value).startswith("='02_ARCHITECTURAL'!I")
    assert ws_sum["E16"].value == pytest.approx(0.11)  # VAT rate

    # Check exact columns A5:L5 and collapsed K:L at end + print area A1:J<end>
    ws_arch = wb1["02_ARCHITECTURAL"]
    headers = [ws_arch.cell(row=5, column=c).value for c in range(1, 13)]
    assert headers == [
        "No.", "Description", "Spec / Tag", "Qty", "Unit",
        "Material Rate", "Install Rate", "Unit Rate", "Total Price",
        "Remarks", "Base Material Cost", "Base Labor Cost",
    ]
    assert ws_arch.column_dimensions["K"].hidden is True
    assert ws_arch.column_dimensions["L"].hidden is True
    assert (ws_arch.column_dimensions["K"].outlineLevel or 0) >= 1
    assert (ws_arch.column_dimensions["L"].outlineLevel or 0) >= 1
    print_range = str(ws_arch.print_area).split("!", 1)[-1].replace("$", "")
    assert print_range.startswith("A1:J")
    assert "K" not in print_range and "L" not in print_range

    # Verify live reactive Margin & Pricing formulas on item row 7 (first item after A. BASEMENT 1 header on row 6)
    assert ws_arch["F7"].value == "=IF(ISNUMBER(K7),IF(SUMMARY!$C$8<1,ROUND(K7/(1-SUMMARY!$C$8),2),0),0)"
    assert ws_arch["G7"].value == "=IF(ISNUMBER(L7),IF(SUMMARY!$C$9<1,ROUND(L7/(1-SUMMARY!$C$9),2),0),0)"
    assert ws_arch["H7"].value == "=F7+G7"
    assert ws_arch["I7"].value == "=ROUND(D7*H7,2)"
    assert isinstance(ws_arch["K7"].value, float) and ws_arch["K7"].value > 0
    assert isinstance(ws_arch["L7"].value, float) and ws_arch["L7"].value > 0

    # Verify Area Subtotal uses SUMPRODUCT for Material/Install Totals and SUM for Total Price
    assert "SUMPRODUCT(D7:D7,F7:F7)" in str(ws_arch["F8"].value)
    assert "SUMPRODUCT(D7:D7,G7:G7)" in str(ws_arch["G8"].value)
    assert ws_arch["I8"].value == "=SUM(I7:I7)"

    # Verify formula-injection protection on =HYPERLINK(...) item
    hyper_cells = [
        ws_arch.cell(row=rr, column=2)
        for rr in range(6, ws_arch.max_row + 1)
        if "evil.invalid" in str(ws_arch.cell(row=rr, column=2).value or "")
    ]
    assert len(hyper_cells) == 1
    assert hyper_cells[0].data_type == "s"

    # Verify OpenTakeoff watermark preserved right in footer
    assert "Made with OpenTakeoff" in str(ws_arch.oddFooter.right.text)

    # Verify Electronics tab got CCTV, PA Sound System, and BAS
    ws_elv = wb1["07_ELECTRONICS"]
    elv_descs = " | ".join(str(ws_elv.cell(row=rr, column=2).value or "") for rr in range(6, ws_elv.max_row + 1))
    assert "CCTV" in elv_descs and "Ceiling Speaker" in elv_descs and "BAS Automation" in elv_descs

    # Render workbook WITH audit
    xb_with_audit = boq_export.xlsx(data, include_audit=True)
    wb2 = load_workbook(io.BytesIO(xb_with_audit), data_only=False)
    assert wb2.sheetnames[-1] == "Measurement_Audit"
    assert wb2["Measurement_Audit"].max_row == 1 + len(ann["shapes"])


def test_combines_mep_model_bom_and_deduplicates_pushed_rows(boq_env):
    pid = store.create_project("MEP Hybrid BOQ", "", "", "")["id"]
    pdir = boq_env / pid

    import mep_api
    import mep_estimating_bridge as bridge

    # 1. Pre-pushed iSystem MEP pipe already on canvas -> must NOT be duplicated from mep_model.json
    ann = {
        "units": "metric",
        "sheets": [{"sheet_id": "p1.pdf", "units_per_px": 0.1}],
        "conditions": [
            {
                "id": "mep_cw",
                "finish_tag": "MEP-22-11-00",
                "name": "Water Distribution",
                "trade": "plumbing",
                "mep_csi_code": "22 11 00",
                "buildup": [
                    {
                        "item": "Cold water PPR pipe DN50 (branch)",
                        "unit": "m",
                        "qty": 25.0,
                        "role": "material",
                        "source": {"method": "isystem_mep_v1", "row": bridge.mech_pipe_key("coldWater", "branch", 50)},
                    }
                ],
            }
        ],
        "shapes": [
            {"id": "s1", "condition_id": "mep_cw", "sheet_id": "p1.pdf", "measure_role": "linear", "label": "Ground Floor", "computed": {"perimeter_lf": 82.021}}
        ],
    }
    (pdir / "takeoff_canvas").mkdir(parents=True, exist_ok=True)
    (pdir / "takeoff_canvas" / "annotations.json").write_text(json.dumps(ann))

    # 2. Live mep_model.json with BOTH that already-pushed DN50 pipe AND a new fire sprinkler run not yet pushed
    mep_doc = {
        "schema": "isystem.mep_model.v1",
        "project_id": pid,
        "rev": 1,
        "mechx": {
            "version": 2,
            "project": {"name": "MEP Hybrid BOQ", "floors": [{"name": "Lantai 1", "height_m": 3.5}], "calibrations": {}},
            "sheets": [{"id": "p1.pdf", "name": "p1.pdf", "pdfPath": None, "pageIndex": 0, "w": 2384.0, "h": 1684.0}],
            "settings": {},
            "network": {
                "nodes": [
                    {"id": "n1", "kind": "source", "service": "coldWater", "sheetId": "p1.pdf", "floor": 0, "x": 0.0, "y": 0.0, "z_m": 0.0},
                    {"id": "n2", "kind": "fixture", "service": "coldWater", "sheetId": "p1.pdf", "floor": 0, "x": 25.0, "y": 0.0, "z_m": 0.0, "fixture": "lavatory"},
                    {"id": "f1", "kind": "source", "service": "fireSprinkler", "sheetId": "p1.pdf", "floor": 0, "x": 0.0, "y": 10.0, "z_m": 0.0},
                    {"id": "f2", "kind": "sprinkler", "service": "fireSprinkler", "sheetId": "p1.pdf", "floor": 0, "x": 15.0, "y": 10.0, "z_m": 0.0},
                ],
                "edges": [
                    {"id": "e1", "from": "n1", "to": "n2", "service": "coldWater", "sheetId": "p1.pdf", "diameter_mm": 50, "length_m": 25.0, "material": "PPR"},
                    {"id": "e2", "from": "f1", "to": "f2", "service": "fireSprinkler", "sheetId": "p1.pdf", "diameter_mm": 65, "length_m": 15.0},
                ],
            },
            "tanks": [],
            "rooms": [],
            "referenceLines": [],
        },
    }
    (pdir / "mep_model.json").write_text(json.dumps(mep_doc))

    orig_solve = mep_api._solve_doc

    def fake_solve(doc, sync_duties=False):
        return {
            "mechanical_bom": [
                {"service": "coldWater", "kind": "branch", "diameter_mm": 50, "total_length": 25.0, "segment_count": 1},
                {"service": "fireSprinkler", "kind": "main", "diameter_mm": 65, "total_length": 15.0, "segment_count": 1},
            ]
        }

    mep_api._solve_doc = fake_solve
    try:
        data = boq_export.build(pid, include_audit=True)
    finally:
        mep_api._solve_doc = orig_solve

    by_tab = {d["sheet_name"]: d for d in data["disciplines"]}
    assert "03_PLUMBING" in by_tab
    assert "04_FIRE_PROTECTION" in by_tab

    # Deduplication: coldWater DN50 pipe appears ONCE from canvas (qty 25.0), NOT duplicated by mep_model.json!
    plumbing_items = [it for area in by_tab["03_PLUMBING"]["areas"] for it in area["items"]]
    dn50_rows = [it for it in plumbing_items if "DN50" in it["description"]]
    assert len(dn50_rows) == 1
    assert dn50_rows[0]["qty"] == pytest.approx(25.0)

    fire_items = [it for area in by_tab["04_FIRE_PROTECTION"]["areas"] for it in area["items"]]
    assert any("DN65" in it["description"] and it["qty"] == pytest.approx(15.0) for it in fire_items)


@pytest.mark.anonymous
def test_boq_http_requires_auth(boq_env):
    pid = store.create_project("Auth Check", "", "", "")["id"]
    c = TestClient(main.app)
    assert c.get(f"/api/projects/{pid}/exports/boq.xlsx").status_code == 401


def test_boq_http_endpoints_and_empty_header(boq_env):
    c = TestClient(main.app)
    assert c.get("/api/projects/missing-id/exports/boq.xlsx").status_code == 404
    assert c.get("/api/projects/evil..id/exports/boq.xlsx").status_code == 404

    pid = store.create_project("HTTP BOQ Test", "", "", "")["id"]
    empty_res = c.get(f"/api/projects/{pid}/exports/boq.xlsx")
    assert empty_res.status_code == 200
    assert empty_res.headers.get("X-OTP-Empty")
    assert "attachment" in (empty_res.headers.get("Content-Disposition") or "").lower()
    wb_empty = load_workbook(io.BytesIO(empty_res.content))
    assert wb_empty.sheetnames == ["SUMMARY"]

    pdir = boq_env / pid
    (pdir / "takeoff_canvas").mkdir(parents=True, exist_ok=True)
    (pdir / "takeoff_canvas" / "annotations.json").write_text(json.dumps({
        "units": "metric",
        "sheets": [{"sheet_id": "a.pdf", "units_per_px": 0.1}],
        "conditions": [{"id": "c1", "finish_tag": "E-1", "name": "HV Transformer 1600kVA", "trade": "electrical"}],
        "shapes": [{"id": "s1", "condition_id": "c1", "sheet_id": "a.pdf", "measure_role": "count", "computed": {"count": 1}}],
    }))

    res = c.get(f"/api/projects/{pid}/exports/boq.xlsx?audit=true")
    assert res.status_code == 200
    assert "BOQ (with Audit).xlsx" in (res.headers.get("Content-Disposition") or "")
    assert "X-OTP-Empty" not in res.headers
    wb = load_workbook(io.BytesIO(res.content))
    assert wb.sheetnames == ["SUMMARY", "06_ELECTRICAL", "Measurement_Audit"]
    assert wb["06_ELECTRICAL"].column_dimensions["K"].hidden is True
    assert wb["06_ELECTRICAL"].column_dimensions["L"].hidden is True
    assert "Made with OpenTakeoff" in str(wb["SUMMARY"].oddFooter.right.text)


def test_surface_area_wall_finishes_collapse_and_reach_boq_even_with_stub_estimate(boq_env):
    from modules.estimator_guide.engines import takeoff as T

    pid = store.create_project("Wall Surface BOQ Check", "", "", "")["id"]
    pdir = boq_env / pid
    (pdir / "takeoff_canvas").mkdir(parents=True, exist_ok=True)
    (pdir / "takeoff_canvas" / "annotations.json").write_text(json.dumps({
        "units": "metric",
        "sheets": [{"sheet_id": "a.pdf", "units_per_px": 0.1}],
        "conditions": [
            {"id": "df_wt", "finish_tag": "WT-3060", "name": "WT-3060 — Wall Ceramic", "trade": "flooring", "measure_role": "surface_area"},
            {"id": "df_pt", "finish_tag": "PT-INT", "name": "PT-INT — Wall Paint", "trade": "paint", "measure_role": "surface_area"},
        ],
        "shapes": [
            {"id": "s_wt", "condition_id": "df_wt", "sheet_id": "a.pdf", "measure_role": "surface_area", "label": "Level 1 — Bath", "computed": {"area_sf": 240.0, "area_m2": 22.2967, "thickness_mm": 20.0, "volume_m3": 0.4459}},
            {"id": "s_pt", "condition_id": "df_pt", "sheet_id": "a.pdf", "measure_role": "surface_area", "label": "Level 1 — Living", "computed": {"area_sf": 350.0, "area_m2": 32.5161, "thickness_mm": 1.0, "volume_m3": 0.0325}},
        ],
    }))

    # 1. takeoff.py collapses equal area_sf + wall_sf (produced by main.py for surface_area) cleanly to wall_sf
    model = WorksheetModel(
        project_id=pid,
        currency="USD",
        units_system="metric",
        scope_items=[
            ScopeItem(
                id="df_wt",
                finish_tag="WT-3060",
                trade="flooring",
                description="WT-3060 — Wall Ceramic",
                measure=Measure(source="canvas", area_sf=240.0, wall_sf=240.0, perimeter_lf=80.0),
            ),
            # Simulate an un-priced/stub ScopeItem whose EstimateLine still has qty=None
            ScopeItem(
                id="df_pt",
                finish_tag="PT-INT",
                trade="paint",
                description="PT-INT — Wall Paint",
                measure=Measure(),
            ),
        ],
    )
    T.run_takeoff(model)
    wt_lines = [ln for ln in model.estimate_lines if ln.scope_item_ref == "df_wt"]
    assert len(wt_lines) == 1
    assert not wt_lines[0].needs_qty
    assert wt_lines[0].basis == "wall_sf"
    assert wt_lines[0].unit == "sf"
    assert wt_lines[0].qty == pytest.approx(240.0)

    pt_lines = [ln for ln in model.estimate_lines if ln.scope_item_ref == "df_pt"]
    assert len(pt_lines) == 1 and pt_lines[0].qty is None
    pipeline.save_model(pid, model)

    # 2. boq_export must emit BOTH WT-3060 (from Source 1) and PT-INT (via Source 2 fallback, NOT masked by null stub line!)
    boq = boq_export.build(pid, units="metric", include_audit=True)
    arch = next(d for d in boq["disciplines"] if d["key"] == "architectural")
    items = [it for ar in arch["areas"] for it in ar["items"]]
    tags = {it["tag"] for it in items}
    assert {"WT-3060", "PT-INT"} <= tags
    pt_item = next(it for it in items if it["tag"] == "PT-INT")
    assert pt_item["qty"] == pytest.approx(350.0 * (0.3048 ** 2), rel=1e-3)


def test_boq_http_units_query_waste_pct_full_desc_and_sub1m3_vol_remarks(boq_env):
    c = TestClient(main.app)
    pid = store.create_project("BOQ Wave B Parity", "", "", "")["id"]
    pdir = boq_env / pid
    (pdir / "takeoff_canvas").mkdir(parents=True, exist_ok=True)
    (pdir / "takeoff_canvas" / "annotations.json").write_text(json.dumps({
        "units": "metric",
        "sheets": [{"sheet_id": "a.pdf", "units_per_px": 0.1}],
        "conditions": [
            {
                "id": "df_ht", "finish_tag": "HT-1", "name": "HT-1 — Homogeneous Tile 60x60",
                "trade": "flooring", "measure_role": "floor_area", "thickness_mm": 40.0,
                "waste_pct": 10.0, "material_waste_pct": 10.0, "detail_finishes_source": "detail_finishes",
            },
            {
                "id": "df_pt", "finish_tag": "PT-UPPER", "name": "PT-UPPER — Upper Wall Emulsion",
                "trade": "paint", "measure_role": "surface_area", "thickness_mm": 1.0,
                "waste_pct": 5.0, "material_waste_pct": 5.0, "detail_finishes_source": "detail_finishes",
            },
            {
                "id": "df_clg", "finish_tag": "CLG-1", "name": "CLG-1 — Gypsum Ceiling",
                "trade": "acoustical ceiling", "measure_role": "floor_area", "thickness_mm": 12.0,
                "waste_pct": 8.0, "material_waste_pct": 8.0, "detail_finishes_source": "detail_finishes",
            },
        ],
        "shapes": [
            {"id": "s_ht", "condition_id": "df_ht", "sheet_id": "a.pdf", "measure_role": "floor_area",
             "label": "Level 1 — Hall", "computed": {"area_sf": 107.6391, "area_m2": 10.0, "thickness_mm": 40.0, "volume_m3": 0.4},
             "origin": {"source": "detail_finishes", "subtype": "floor", "room": "Hall"}},
            {"id": "s_pt", "condition_id": "df_pt", "sheet_id": "a.pdf", "measure_role": "surface_area",
             "label": "Level 1 — Hall", "computed": {"area_sf": 466.9384, "area_m2": 43.38, "thickness_mm": 1.0, "volume_m3": 0.04338},
             "origin": {"source": "detail_finishes", "subtype": "wall_band", "room": "Hall"}},
            {"id": "s_clg", "condition_id": "df_clg", "sheet_id": "a.pdf", "measure_role": "floor_area",
             "label": "Level 1 — Hall", "computed": {"area_sf": 107.6391, "area_m2": 10.0, "thickness_mm": 12.0, "volume_m3": 0.12},
             "origin": {"source": "detail_finishes", "subtype": "ceiling", "room": "Hall"}},
        ],
    }))

    # Seed a Source 1 line whose item was bare finish_tag ("HT-1") — BOQ must display the full condition name!
    model = WorksheetModel(
        project_id=pid,
        currency="USD",
        units_system="metric",
        scope_items=[ScopeItem(id="df_ht", finish_tag="HT-1", trade="flooring", measure=Measure(source="canvas", area_sf=107.6391))],
        estimate_lines=[EstimateLine(
            id="EL-1", scope_item_ref="df_ht", finish_tag="HT-1", item="HT-1", role="finish",
            unit="sf", basis="area_sf", base_qty=107.6391, waste_pct=0.10, qty=107.6391 * 1.10,
        )],
    )
    pipeline.save_model(pid, model)

    # 1. Metric HTTP export
    r_m = c.get(f"/api/projects/{pid}/exports/boq.xlsx?audit=true&units=metric")
    assert r_m.status_code == 200
    wb_m = load_workbook(io.BytesIO(r_m.content), data_only=False)
    ws_m = wb_m["02_ARCHITECTURAL"]
    rows_m = {
        str(ws_m.cell(row=r, column=3).value or ""): (
            str(ws_m.cell(row=r, column=2).value or ""),
            float(ws_m.cell(row=r, column=4).value or 0.0),
            str(ws_m.cell(row=r, column=5).value or ""),
            str(ws_m.cell(row=r, column=10).value or ""),
        )
        for r in range(6, ws_m.max_row + 1)
        if ws_m.cell(row=r, column=3).value
    }
    assert rows_m["HT-1"][0] == "HT-1 — Homogeneous Tile 60x60"
    assert rows_m["HT-1"][1] == pytest.approx(11.0, abs=1e-2)  # 10.0 net + 10% waste
    assert rows_m["PT-UPPER"][1] == pytest.approx(43.38 * 1.05, abs=1e-2)
    assert "Vol: 0.0434 m³" in rows_m["PT-UPPER"][3]
    assert rows_m["CLG-1"][1] == pytest.approx(10.8, abs=1e-2)

    ws_aud = wb_m["Measurement_Audit"]
    aud_by_tag = {
        str(ws_aud.cell(row=r, column=5).value or ""): (
            str(ws_aud.cell(row=r, column=7).value or ""),
            float(ws_aud.cell(row=r, column=8).value or 0.0),
        )
        for r in range(2, ws_aud.max_row + 1)
    }
    assert aud_by_tag["HT-1"][1] == pytest.approx(10.0, abs=1e-2)  # Net Qty!
    assert aud_by_tag["CLG-1"][0] == "ceiling area"

    # 2. Imperial HTTP override (?units=imperial) returns uppercase SF & exact parity
    r_i = c.get(f"/api/projects/{pid}/exports/boq.xlsx?audit=true&units=imperial")
    assert r_i.status_code == 200
    wb_i = load_workbook(io.BytesIO(r_i.content), data_only=False)
    ws_i = wb_i["02_ARCHITECTURAL"]
    rows_i = {
        str(ws_i.cell(row=r, column=3).value or ""): (
            float(ws_i.cell(row=r, column=4).value or 0.0),
            str(ws_i.cell(row=r, column=5).value or ""),
        )
        for r in range(6, ws_i.max_row + 1)
        if ws_i.cell(row=r, column=3).value
    }
    assert rows_i["HT-1"][1] == "SF"
    assert rows_i["HT-1"][0] * 0.09290304 == pytest.approx(rows_m["HT-1"][1], rel=1e-4)
    assert rows_i["PT-UPPER"][1] == "SF"
    assert rows_i["PT-UPPER"][0] * 0.09290304 == pytest.approx(rows_m["PT-UPPER"][1], rel=1e-4)


def test_xlsx_formula_cells_include_cached_values_for_protected_view_and_data_only():
    import boq_export

    data = {
        "schema": "ibk.boq_export.v1",
        "project_name": "Cached Formula Test",
        "project_address": "",
        "client_name": "",
        "prepared_by": "IBK-openBIM",
        "date": "2026-12-21",
        "currency": "IDR",
        "units": "metric",
        "material_margin_pct": 20.0,
        "labor_margin_pct": 10.0,
        "vat_pct": 11.0,
        "disciplines": [
            {
                "key": "structural",
                "title": "Structural Works",
                "sheet_name": "01_STRUCTURAL",
                "areas": [
                    {
                        "name": "Foundation / Substructure",
                        "items": [
                            {
                                "description": "- Reinforcing Steel (8D22) [59.97 kg/m, 244.8 kg/m³]",
                                "tag": "TB1",
                                "qty": 17799.70,
                                "unit": "kg",
                                "base_mat": 16000.0,
                                "base_lab": 4500.0,
                                "remarks": "Sheet: STR-01-05 · Basis: 296.81 m",
                                "rebar_link": {"code": "TB1", "metric": "rebar", "area_qty": 296.81},
                                "group_key": "struct:TB1",
                                "group_title": "TB1 — Tie Beam TB1 (350x700 mm)",
                                "group_tag": "TB1",
                            },
                            {
                                "description": "- Cast-in-place Concrete (K-300) [0.245 m³/m]",
                                "tag": "TB1",
                                "qty": 72.72,
                                "unit": "m³",
                                "base_mat": 1000000.0,
                                "base_lab": 270000.0,
                                "remarks": "Sheet: STR-01-05 · Basis: 296.81 m",
                                "rebar_link": {"code": "TB1", "metric": "concrete", "area_qty": 296.81},
                                "group_key": "struct:TB1",
                                "group_title": "TB1 — Tie Beam TB1 (350x700 mm)",
                                "group_tag": "TB1",
                            },
                            {
                                "description": "- Formwork [1.400 m²/m]",
                                "tag": "TB1",
                                "qty": 415.53,
                                "unit": "m²",
                                "base_mat": 150000.0,
                                "base_lab": 90000.0,
                                "remarks": "Sheet: STR-01-05 · Basis: 296.81 m",
                                "rebar_link": {"code": "TB1", "metric": "formwork", "area_qty": 296.81},
                                "group_key": "struct:TB1",
                                "group_title": "TB1 — Tie Beam TB1 (350x700 mm)",
                                "group_tag": "TB1",
                            },
                        ],
                    }
                ],
            }
        ],
        "rebar_schedule": {
            "settings": {"lap_d": 40.0, "stock_length_m": 12.0, "waste_pct": 5.0, "hook_d": 10.0},
            "members": [
                {
                    "code": "TB1",
                    "type": "tie_beam",
                    "name": "Tie Beam TB1",
                    "width_mm": 350,
                    "depth_mm": 700,
                    "concrete_grade": "K-300",
                    "spec_summary": "8D22",
                    "measured_qty": 296.81,
                    "metrics": {
                        "basis_unit": "m",
                        "net_kg_per_unit": 50.0,
                        "lap_hook_kg_per_unit": 7.114,
                        "concrete_unit_m3": 0.245,
                        "formwork_unit_m2": 1.400,
                    },
                }
            ],
            "totals": {
                "by_diameter": [
                    {"label": "D22", "dia_mm": 22.0, "unit_weight_kg_per_m": 2.984, "total_length_m": 600.0, "total_kg": 1790.4}
                ]
            },
        },
        "audit_rows": [],
    }

    raw = boq_export.xlsx(data, include_audit=False)
    wb_f = load_workbook(io.BytesIO(raw), data_only=False)
    wb_v = load_workbook(io.BytesIO(raw), data_only=True)

    # Every formula cell across every worksheet must have a non-None cached value
    missing_cached = []
    for sname in wb_f.sheetnames:
        ws_f = wb_f[sname]
        ws_v = wb_v[sname]
        for row in ws_f.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    if ws_v[cell.coordinate].value is None:
                        missing_cached.append(f"{sname}!{cell.coordinate} ({cell.value})")
    assert missing_cached == []

    # Parent header row A.1 at row 7 (numeric cols strictly None for SUMPRODUCT safety)
    assert wb_v["01_STRUCTURAL"]["A7"].value == "A.1"
    assert wb_v["01_STRUCTURAL"]["B7"].value == "TB1 — Tie Beam TB1 (350x700 mm)"
    assert wb_v["01_STRUCTURAL"]["D7"].value is None
    assert wb_v["01_STRUCTURAL"]["F7"].value is None

    # 3 indented sub-rows in Rebar (kg) -> Concrete (m³) -> Formwork (m²) order
    assert wb_v["01_STRUCTURAL"]["A8"].value is None
    assert wb_v["01_STRUCTURAL"]["E8"].value == "kg"
    assert wb_v["01_STRUCTURAL"]["E9"].value == "m³"
    assert wb_v["01_STRUCTURAL"]["E10"].value == "m²"

    # Live formulas remain intact
    assert str(wb_f["01_STRUCTURAL"]["D8"].value).startswith("=ROUND(296.8100*REBAR_SCHEDULE!J9")
    assert str(wb_f["01_STRUCTURAL"]["D9"].value).startswith("=ROUND(296.8100*REBAR_SCHEDULE!K9")
    assert str(wb_f["01_STRUCTURAL"]["D10"].value).startswith("=ROUND(296.8100*REBAR_SCHEDULE!L9")
    assert wb_f["01_STRUCTURAL"]["G2"].value == "=SUMMARY!$C$8"

    # Cached values match exact computed results
    assert float(wb_v["01_STRUCTURAL"]["D8"].value) > 17000.0
    assert abs(float(wb_v["01_STRUCTURAL"]["D9"].value) - 72.72) < 1e-2
    assert abs(float(wb_v["01_STRUCTURAL"]["D10"].value) - 415.53) < 1e-2
    assert abs(float(wb_v["01_STRUCTURAL"]["G2"].value) - 0.20) < 1e-6
    assert abs(float(wb_v["01_STRUCTURAL"]["I2"].value) - 0.10) < 1e-6
    assert wb_v["01_STRUCTURAL"]["J2"].value == "IDR"
    assert abs(float(wb_v["01_STRUCTURAL"]["F9"].value) - 1250000.0) < 1e-2
    assert abs(float(wb_v["01_STRUCTURAL"]["G9"].value) - 300000.0) < 1e-2
    assert abs(float(wb_v["01_STRUCTURAL"]["H9"].value) - 1550000.0) < 1e-2
    assert float(wb_v["SUMMARY"]["F12"].value) > 0
    assert float(wb_v["REBAR_SCHEDULE"]["J9"].value) > 59.0
    assert float(wb_v["REBAR_SCHEDULE"]["O10"].value) > 17000.0


def test_allocate_area_quantities_discrete_and_continuous():
    # 1. 1 set -> single dominant slice with merged sheets & rooms
    slices_2 = [
        {"area": "Level 2", "frac": 0.30, "sheets": ["E-201"], "rooms": ["Hall"]},
        {"area": "Ground Floor", "frac": 0.70, "sheets": ["E-101"], "rooms": ["Lobby"]},
    ]
    out_set = boq_export._allocate_area_quantities(1.0, slices_2, "set")
    assert len(out_set) == 1
    assert out_set[0][0]["area"] == "Ground Floor"
    assert out_set[0][1] == 1.0
    assert out_set[0][0]["sheets"] == ["E-101", "E-201"]
    assert out_set[0][0]["rooms"] == ["Hall", "Lobby"]

    # 2. 1 LS -> single dominant slice with merged sheets & rooms (even for qty > 1 on LS)
    out_ls = boq_export._allocate_area_quantities(1.0, slices_2, "LS")
    assert len(out_ls) == 1
    assert out_ls[0][0]["area"] == "Ground Floor"
    assert out_ls[0][1] == 1.0
    assert out_ls[0][0]["sheets"] == ["E-101", "E-201"]

    # 3. 19 EA with 0.17 + 18.83 -> 19 on dominant area, zero slice dropped
    slices_19 = [
        {"area": "Basement 1", "frac": 0.17 / 19.0, "sheets": ["E-001"], "rooms": []},
        {"area": "Ground Floor", "frac": 18.83 / 19.0, "sheets": ["E-101"], "rooms": []},
    ]
    out_19 = boq_export._allocate_area_quantities(19.0, slices_19, "EA")
    assert len(out_19) == 1
    assert out_19[0][0]["area"] == "Ground Floor"
    assert out_19[0][1] == 19.0

    # 4. 10 EA across 3 equal areas -> Hamilton apportionment [4, 3, 3] summing to 10
    slices_3 = [
        {"area": "Level 2", "frac": 1.0 / 3.0, "sheets": ["E-201"], "rooms": []},
        {"area": "Ground Floor", "frac": 1.0 / 3.0, "sheets": ["E-101"], "rooms": []},
        {"area": "Level 1", "frac": 1.0 / 3.0, "sheets": ["E-102"], "rooms": []},
    ]
    out_10 = boq_export._allocate_area_quantities(10.0, slices_3, "EA")
    by_area = {sl["area"]: q for sl, q in out_10}
    assert sum(by_area.values()) == 10.0
    assert all(q == int(q) for q in by_area.values())
    assert by_area == {"Ground Floor": 4.0, "Level 1": 3.0, "Level 2": 3.0}

    # 5. Continuous unit (m) stays fractional
    out_m = boq_export._allocate_area_quantities(19.0, slices_19, "m")
    assert len(out_m) == 2
    assert out_m[0][1] == pytest.approx(0.17, abs=1e-4)
    assert out_m[1][1] == pytest.approx(18.83, abs=1e-4)




