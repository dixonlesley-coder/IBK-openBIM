"""Tests for Structural Rebar Details engine, REST API, AI Vision extraction, Canvas sync, and BOQ linking."""
from __future__ import annotations

import io
import json
import math

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from reportlab.pdfgen import canvas as rl_canvas

import ai_features
import boq_export
import costbook
import main
import plan_index
import rebar_details
import settings
import store
from modules.estimator_guide import pipeline
from modules.estimator_guide.model import EstimateLine, Measure, MeasureBucket, ScopeItem, WorksheetModel


@pytest.fixture
def rebar_env(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path / "projects")
    (tmp_path / "projects").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SPLINE_PRICING_FILE", "/nonexistent")
    monkeypatch.setattr(costbook, "load_for_pricing", costbook._empty)
    monkeypatch.setattr(
        settings,
        "get_settings",
        lambda: {
            "company_name": "PT Struktur Prima",
            "currency": "IDR",
            "units_system": "metric",
            "default_material_margin_pct": 10.0,
            "default_labor_margin_pct": 15.0,
            "default_tax_rate_pct": 11.0,
        },
    )
    return tmp_path / "projects"


def test_parse_and_compute_all_five_rc_member_types():
    # 1. Column K1 (400x400, 12D16, Ø10-100/150, 3x3 legs)
    k1 = rebar_details.normalize_member({
        "code": "K1",
        "type": "column",
        "width_mm": 400,
        "depth_mm": 400,
        "height_m": 3.5,
        "legs_x": 3,
        "legs_y": 3,
        "main_bars": "12D16",
        "stirrups_end": "Ø10-100",
        "stirrups_mid": "Ø10-150",
    })
    m_k1 = rebar_details.compute_member_metrics(k1)
    assert m_k1["basis_unit"] == "m"
    assert m_k1["concrete_unit_m3"] == pytest.approx(0.16, rel=1e-4)
    assert m_k1["formwork_unit_m2"] == pytest.approx(1.6, rel=1e-4)

    # Check exact 12D16 net + 40d/12m lap weight + waste
    d16_uw = rebar_details.bar_unit_weight_kg_per_m(16)
    assert d16_uw == pytest.approx(math.pi * 7850 / 4e6 * 256, rel=1e-6)
    expected_d16_net = 12 * d16_uw
    expected_d16_lap = expected_d16_net * ((40 * 0.016) / 12.0)
    d16_row = next(b for b in m_k1["bars_by_diameter"] if b["dia_mm"] == 16.0)
    assert d16_row["net_kg_per_unit"] == pytest.approx(expected_d16_net, rel=1e-3)
    assert d16_row["lap_hook_kg_per_unit"] == pytest.approx(expected_d16_lap, rel=1e-3)
    assert m_k1["waste_kg_per_unit"] == pytest.approx((m_k1["net_kg_per_unit"] + m_k1["lap_hook_kg_per_unit"]) * 0.05, abs=0.01)
    assert m_k1["rebar_unit_kg"] == pytest.approx((m_k1["net_kg_per_unit"] + m_k1["lap_hook_kg_per_unit"]) * 1.05, abs=0.01)
    assert m_k1["rebar_ratio_kg_per_m3"] > 120.0

    # 2. Beam B1 (300x600 with top/bot support/mid + side + stirrups)
    b1 = rebar_details.normalize_member({
        "code": "B1",
        "type": "beam",
        "width_mm": 300,
        "depth_mm": 600,
        "top_support": "6D19",
        "top_mid": "3D19",
        "bot_support": "3D19",
        "bot_mid": "5D19",
        "side_bars": "2D13",
        "stirrups_end": "Ø10-100",
        "stirrups_mid": "Ø10-150",
    })
    m_b1 = rebar_details.compute_member_metrics(b1)
    assert m_b1["basis_unit"] == "m"
    assert m_b1["concrete_unit_m3"] == pytest.approx(0.18, rel=1e-4)
    assert m_b1["formwork_unit_m2"] == pytest.approx(1.5, rel=1e-4)  # soffit 0.3 + 2 sides 1.2
    assert {int(b["dia_mm"]) for b in m_b1["bars_by_diameter"]} == {10, 13, 19}

    # 3. Tie Beam / Sloof TB1 (sides-only formwork default)
    tb1 = rebar_details.normalize_member({
        "code": "TB1",
        "type": "tie_beam",
        "width_mm": 250,
        "depth_mm": 500,
        "main_bars": "4D16",
        "stirrups_end": "Ø10-150",
    })
    m_tb1 = rebar_details.compute_member_metrics(tb1)
    assert m_tb1["basis_unit"] == "m"
    assert m_tb1["concrete_unit_m3"] == pytest.approx(0.125, rel=1e-4)
    assert m_tb1["formwork_unit_m2"] == pytest.approx(1.0, rel=1e-4)  # 2 * 0.50m sides only
    assert m_tb1["rebar_unit_kg"] > 8.0

    # 4. Footing / Pile Cap PC1 (1500x1500x500 + bottom mat + perimeter ties)
    pc1 = rebar_details.normalize_member({
        "code": "PC1",
        "type": "footing",
        "width_mm": 1500,
        "length_mm": 1500,
        "depth_mm": 500,
        "bot_x": "D16-150",
        "bot_y": "D16-150",
        "stirrups_end": "Ø10-200",
    })
    m_pc1 = rebar_details.compute_member_metrics(pc1)
    assert m_pc1["basis_unit"] == "ea"
    assert m_pc1["concrete_unit_m3"] == pytest.approx(1.125, rel=1e-4)
    assert m_pc1["formwork_unit_m2"] == pytest.approx(3.0, rel=1e-4)
    assert m_pc1["rebar_kg_per_m2"] == pytest.approx(m_pc1["rebar_unit_kg"] / 2.25, abs=0.02)
    assert {int(b["dia_mm"]) for b in m_pc1["bars_by_diameter"]} == {10, 16}

    # 5. Concrete Slab PL1 (120mm, wiremesh M8-150)
    pl1 = rebar_details.normalize_member({
        "code": "PL1",
        "type": "slab",
        "thickness_mm": 120,
        "bot_x": "M8-150",
    })
    m_pl1 = rebar_details.compute_member_metrics(pl1)
    assert m_pl1["basis_unit"] == "m²"
    assert m_pl1["concrete_unit_m3"] == pytest.approx(0.12, rel=1e-4)
    assert m_pl1["formwork_unit_m2"] == pytest.approx(1.0, rel=1e-4)
    d8_uw = rebar_details.bar_unit_weight_kg_per_m(8)
    expected_mesh = 2.0 * (1000.0 / 150.0) * d8_uw * 1.10 * 1.05
    assert m_pl1["rebar_unit_kg"] == pytest.approx(expected_mesh, abs=0.05)


def test_rebar_api_extract_autocount_sync_and_boq_excel(rebar_env, monkeypatch):
    pid = store.create_project("Struct Tower", "", "", "")["id"]
    pdir = rebar_env / pid
    src_dir = pdir / "source"
    src_dir.mkdir(parents=True, exist_ok=True)

    # Create 2-page PDF: sheet 1 = S-201 Rebar Details, sheet 2 = S-101 Ground Floor Framing Plan
    pdf_path = src_dir / "struct.pdf"
    cv = rl_canvas.Canvas(str(pdf_path), pagesize=(800, 600))
    cv.drawString(72, 500, "COLUMN DETAIL K1 400x400 12D16 Ø10-100/150")
    cv.showPage()
    cv.drawString(72, 500, "K1   K1   K1   K1")
    cv.drawString(72, 420, "PC1   PC1")
    cv.showPage()
    cv.save()

    monkeypatch.setattr(
        plan_index,
        "summary",
        lambda _pid, **_kw: {
            "sheets": [
                {"sheet_id": "struct.pdf", "sheet_no": "S-201", "title": "COLUMN & PILE CAP REBAR DETAILS"},
                {"sheet_id": "struct.pdf#2", "sheet_no": "S-101", "title": "GROUND FLOOR COLUMN & FOUNDATION PLAN"},
            ],
            "schedules": [],
        },
    )

    monkeypatch.setattr(
        ai_features,
        "vision_json",
        lambda feature, *_args, **_kw: {
            "members": [
                {
                    "code": "K1",
                    "type": "column",
                    "width_mm": 400,
                    "depth_mm": 400,
                    "height_m": 3.5,
                    "legs_x": 3,
                    "legs_y": 3,
                    "main_bars": "12D16",
                    "stirrups_end": "Ø10-100",
                    "stirrups_mid": "Ø10-150",
                    "concrete_grade": "K-300",
                },
                {
                    "code": "PC1",
                    "type": "footing",
                    "width_mm": 1500,
                    "length_mm": 1500,
                    "depth_mm": 500,
                    "bot_x": "D16-150",
                    "bot_y": "D16-150",
                    "concrete_grade": "K-300",
                },
            ]
        },
    )

    c = TestClient(main.app)

    # 1. Extract from sheet 1 using mocked AI Vision
    res_ext = c.post(f"/api/projects/{pid}/rebar-details/extract", json={"sheet_ids": ["struct.pdf"]})
    assert res_ext.status_code == 200
    body = res_ext.json()
    assert body["scan"]["added"] == 2
    assert {m["code"] for m in body["members"]} == {"K1", "PC1"}

    # 2. Auto-count tags on plan sheet 2 ("Ground Floor")
    res_cnt = c.post(f"/api/projects/{pid}/rebar-details/auto-count", json={"sheet_ids": ["struct.pdf#2"]})
    assert res_cnt.status_code == 200
    by_code = {m["code"]: m for m in res_cnt.json()["members"]}
    assert by_code["K1"]["measured_qty"] == pytest.approx(4 * 3.5)
    assert by_code["K1"]["area_breakdown"][0]["area"] == "Ground Floor"
    assert by_code["PC1"]["measured_qty"] == pytest.approx(2.0)

    # 3. Sync to Canvas conditions
    res_sync = c.post(f"/api/projects/{pid}/rebar-details/sync-canvas")
    assert res_sync.status_code == 200
    assert res_sync.json()["sync"]["created"] == 2

    # 4. Also add Beam B1, Tie Beam TB1, Slab PL1 via PUT /rebar-details
    existing = [
        {k: m[k] for k in m if k not in ("metrics", "spec_summary", "measured_qty", "qty_source", "area_breakdown", "total_concrete_m3", "total_formwork_m2", "total_rebar_kg")}
        for m in res_sync.json()["members"]
    ]
    existing.extend([
        {
            "code": "B1", "type": "beam", "width_mm": 300, "depth_mm": 600,
            "top_support": "6D19", "top_mid": "3D19", "bot_support": "3D19", "bot_mid": "5D19",
            "stirrups_end": "Ø10-100", "stirrups_mid": "Ø10-150", "quantity_override": 40.0,
        },
        {
            "code": "TB1", "type": "tie_beam", "width_mm": 250, "depth_mm": 500,
            "main_bars": "4D16", "stirrups_end": "Ø10-150", "quantity_override": 30.0,
        },
        {
            "code": "PL1", "type": "slab", "thickness_mm": 120,
            "bot_x": "M8-150", "quantity_override": 100.0,
        },
    ])
    res_put = c.put(f"/api/projects/{pid}/rebar-details", json={"settings": {"waste_pct": 5.0}, "members": existing})
    assert res_put.status_code == 200
    assert len(res_put.json()["members"]) == 5

    # Sync Canvas again so all 5 members have conditions; place Canvas shapes for K1 across Ground Floor & Level 2
    res_sync2 = c.post(f"/api/projects/{pid}/rebar-details/sync-canvas")
    assert res_sync2.status_code == 200
    conds_by_code = {m["code"]: m["linked_condition_id"] for m in res_sync2.json()["members"]}

    with main._ANN_LOCK:
        ann = main._read_annotations(pid)
        ann["sheets"] = [
            {"sheet_id": "struct.pdf", "units_per_px": 0.1},
            {"sheet_id": "struct.pdf#2", "units_per_px": 0.1},
        ]
        ann["shapes"] = [
            {"id": "sh_k1_gf", "condition_id": conds_by_code["K1"], "sheet_id": "struct.pdf#2", "label": "Ground Floor", "measure_role": "count", "computed": {"count": 4}},
            {"id": "sh_k1_l2", "condition_id": conds_by_code["K1"], "sheet_id": "struct.pdf#2", "label": "Level 2", "measure_role": "count", "computed": {"count": 2}},
        ]
        main._write_annotations(pid, ann)

    # Also create an Estimate line referencing K1 condition to prove zero double-counting
    wm = WorksheetModel(
        project_id=pid,
        scope_items=[
            ScopeItem(
                id=conds_by_code["K1"],
                finish_tag="K1",
                trade="concrete",
                description="Old K1 est",
                measure=Measure(count=6),
            )
        ],
        estimate_lines=[
            EstimateLine(
                id="est_k1",
                scope_item_ref=conds_by_code["K1"],
                finish_tag="K1",
                item="Old K1 Unsplit Est",
                role="concrete",
                unit="ea",
                qty=6.0,
                cost_category="material",
                basis="count",
            )
        ],
    )
    pipeline.save_model(pid, wm)

    # 5. Export BOQ Excel via build() and xlsx() + HTTP route
    data = boq_export.build(pid, include_audit=True)
    by_tab = {d["sheet_name"]: d for d in data["disciplines"]}
    assert "01_STRUCTURAL" in by_tab
    struct_items = [it for area in by_tab["01_STRUCTURAL"]["areas"] for it in area["items"]]

    # Verify Old K1 Unsplit Est did NOT leak in (zero double-counting!)
    assert not any("Old K1" in it["description"] for it in struct_items)

    # K1 spans Ground Floor (14m) & Level 2 (7m), each with Concrete, Formwork, and Rebar (kg/m)
    k1_gf_rebar = next(it for area in by_tab["01_STRUCTURAL"]["areas"] if area["name"] == "Ground Floor" for it in area["items"] if it["tag"] == "K1" and it["unit"] == "kg")
    assert "kg/m" in k1_gf_rebar["description"]
    k1_metrics = next(m for m in data["rebar_schedule"]["members"] if m["code"] == "K1")["metrics"]
    assert k1_gf_rebar["qty"] == pytest.approx(round(14.0 * k1_metrics["rebar_unit_kg"], 2))

    # Footing PC1 includes kg/m² factor in description
    pc1_rebar = next(it for it in struct_items if it["tag"] == "PC1" and it["unit"] == "kg")
    assert "kg/m²" in pc1_rebar["description"]
    pl1_rebar = next(it for it in struct_items if it["tag"] == "PL1" and it["unit"] == "kg")
    assert "kg/m²" in pl1_rebar["description"]

    # Render Excel workbook & inspect sheet order, formulas, yellow cells, and Bar Diameter Summary
    xlsx_bytes = boq_export.xlsx(data, include_audit=True)
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    assert wb.sheetnames == ["SUMMARY", "01_STRUCTURAL", "REBAR_SCHEDULE", "Measurement_Audit"]

    ws_rb = wb["REBAR_SCHEDULE"]
    assert ws_rb["C3"].value == 40.0
    assert ws_rb["C4"].value == 12.0
    assert ws_rb["C5"].value == pytest.approx(0.05)
    assert ws_rb["C6"].value == 10.0
    assert ws_rb["J9"].value == "=ROUND((H9+I9)*(1+$C$5),3)"
    assert ws_rb["M9"].value == "=IF(K9>0,ROUND(J9/K9,1),0)"
    assert ws_rb["O9"].value == "=ROUND(J9*N9,2)"

    # Verify Diameter Summary exists
    all_a = [ws_rb.cell(row=r, column=1).value for r in range(1, ws_rb.max_row + 1)]
    assert "SUMMARY BY BAR DIAMETER" in all_a
    assert "D16" in all_a

    # Verify 01_STRUCTURAL Column D cells dynamically reference REBAR_SCHEDULE!J/K/L{sr}
    ws_str = wb["01_STRUCTURAL"]
    d_formulas = [
        str(ws_str.cell(row=r, column=4).value or "")
        for r in range(6, ws_str.max_row + 1)
    ]
    assert any(f.startswith("=ROUND(") and "REBAR_SCHEDULE!J" in f for f in d_formulas)
    assert any(f.startswith("=ROUND(") and "REBAR_SCHEDULE!K" in f for f in d_formulas)
    assert any(f.startswith("=ROUND(") and "REBAR_SCHEDULE!L" in f for f in d_formulas)

    # HTTP GET /boq.xlsx end-to-end
    http_res = c.get(f"/api/projects/{pid}/exports/boq.xlsx?audit=true")
    assert http_res.status_code == 200
    assert "X-OTP-Empty" not in http_res.headers


@pytest.mark.anonymous
def test_rebar_api_requires_auth(rebar_env):
    pid = store.create_project("Auth Rebar", "", "", "")["id"]
    c = TestClient(main.app)
    assert c.get(f"/api/projects/{pid}/rebar-details").status_code == 401
