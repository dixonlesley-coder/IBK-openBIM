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

    # Check exact 12D16 net + story-level starter/dowel splice (default column_splice_per_story=True)
    # AND stock-bar 40d/12m lap weight (when column_splice_per_story=False)
    d16_uw = rebar_details.bar_unit_weight_kg_per_m(16)
    assert d16_uw == pytest.approx(math.pi * 7850 / 4e6 * 256, rel=1e-6)
    expected_d16_net = 12 * d16_uw
    expected_d16_story_lap = expected_d16_net * ((40 * 0.016) / 3.5)
    d16_row = next(b for b in m_k1["bars_by_diameter"] if b["dia_mm"] == 16.0)
    assert d16_row["net_kg_per_unit"] == pytest.approx(expected_d16_net, rel=1e-3)
    assert d16_row["lap_splice_kg_per_unit"] == pytest.approx(expected_d16_story_lap, rel=1e-3)
    assert m_k1["overlap_kg_per_unit"] == pytest.approx(m_k1["lap_splice_kg_per_unit"] + m_k1["hook_anchorage_kg_per_unit"], abs=1e-3)

    m_k1_stock = rebar_details.compute_member_metrics(k1, {"column_splice_per_story": False})
    expected_d16_stock_lap = expected_d16_net * ((40 * 0.016) / 12.0)
    d16_stock_row = next(b for b in m_k1_stock["bars_by_diameter"] if b["dia_mm"] == 16.0)
    assert d16_stock_row["lap_hook_kg_per_unit"] == pytest.approx(expected_d16_stock_lap, rel=1e-3)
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


def test_automatic_structural_set_scan_parses_indexed_tables_measures_grids_and_overlaps(rebar_env, monkeypatch):
    """End-to-end test: Scan Structural Set (sheet_ids=None) extracts multi-floor columns & comma-grouped beams
    from plan_index_vision_cache, skips pure plan sheets for Vision, measures real column meters, beam span meters,
    and slab m² on calibrated grids, and computes explicit lap/anchorage overlaps."""
    import bim_levels
    import scale_labels

    pid = store.create_project("Auto Structural School", "", "", "")["id"]
    pdir = rebar_env / pid
    src_dir = pdir / "source"
    src_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = pdir / "index" / "plan_index_vision_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 4-page PDF:
    # p1: STR-01-35 Detail Schedule (columns K1-LG, K1-2, TB1)
    # p2: STR-01-36 Detail Schedule (grouped beams BU1-1, BU2-1 + graphical DETAIL S1)
    # p3: STR-01-12 DENAH KOLOM LT. 2 (2 x K1 columns)
    # p4: STR-01-20 DENAH BALOK & PELAT LT. 2 (BU1-1 along grid H0 between V0..V1, S1 inside bay (V0..V1, H0..H1))
    pdf_path = src_dir / "struct_set.pdf"
    cv = rl_canvas.Canvas(str(pdf_path), pagesize=(1000, 800))
    cv.drawString(50, 750, "DETAIL PENULANGAN KOLOM & BALOK")
    cv.showPage()
    cv.drawString(50, 750, "DETAIL PENULANGAN BALOK & PELAT")
    cv.drawString(520, 350, "DETAIL S1 t=120mm D10-150 2 LAPIS")
    cv.showPage()
    # Column plan LT. 2: 2 K1 columns well separated
    cv.drawString(200, 500, "K1")
    cv.drawString(500, 500, "K1")
    cv.showPage()
    # Beam & Slab plan LT. 2:
    # V grids at x=0.20, 0.50 (dx=0.30); H grids at y=0.25, 0.55 (dy=0.30)
    # Note reportlab y=0 is bottom, pdf y=0 is top: pdf_y = 800 - rl_y
    # Put BU1-1 on H0 (pdf_y = 0.25*800 = 200 -> rl_y = 600) at x = 0.35*1000 = 350
    cv.drawString(340, 600, "BU1-1")
    # Put S1 in center of bay (x = 0.35*1000 = 350, pdf_y = 0.40*800 = 320 -> rl_y = 480)
    cv.drawString(345, 480, "S1")
    cv.showPage()
    cv.save()

    # Write cached vision index tables for p1 (STR-01-35) and p2 (STR-01-36)
    (cache_dir / "abc_p1.v3.json").write_text(
        json.dumps({
            "version": 3,
            "sheet": "struct_set.pdf",
            "sheet_no": "STR-01-35",
            "sheet_title": "DETAIL PENULANGAN KOLOM, BALOK & PELAT",
            "sheet_kind": "schedule",
            "tables": [
                {
                    "title": "UKURAN KOLOM - DESKRIPSI",
                    "kind": "structural",
                    "headers": ["TYPE KOLOM", "BAWAH", "TENGAH", "ATAS"],
                    "rows": [
                        ["K1 550 X 550 LANTAI - LG", "", "", ""],
                        ["Tulangan", "24 D 25", "24 D 25", "24 D 25"],
                        ["Sengkang", "D13 - 100", "D13 - 150", "D13 - 100"],
                        ["Selimut Beton", "40mm", "40mm", "40mm"],
                        ["K1 550 X 550 LANTAI - 2", "", "", ""],
                        ["Tulangan", "16 D 25", "16 D 25", "16 D 25"],
                        ["Sengkang", "D10 - 100", "D10 - 150", "D10 - 100"],
                        ["Selimut Beton", "40mm", "40mm", "40mm"],
                    ],
                },
                {
                    "title": "UKURAN BALOK - TYPE BALOK TB1",
                    "kind": "structural",
                    "headers": ["350 x 700", "TUMPUAN KIRI", "LAPANGAN", "TUMPUAN KANAN"],
                    "rows": [
                        ["TYPE BALOK TB1", "", "", ""],
                        ["Tulangan Utama Atas", "8 D22", "5 D22", "8 D22"],
                        ["Tulangan Utama Bawah", "5 D22", "8 D22", "5 D22"],
                        ["Sengkang", "D10 - 100", "D10 - 125", "D10 - 100"],
                        ["Tulangan Pinggang", "2 D13", "2 D13", "2 D13"],
                    ],
                },
            ],
        }),
        encoding="utf-8",
    )
    (cache_dir / "abc_p2.v3.json").write_text(
        json.dumps({
            "version": 3,
            "sheet": "struct_set.pdf#2",
            "sheet_no": "STR-01-36",
            "sheet_title": "DETAIL PENULANGAN KOLOM, BALOK & PELAT",
            "sheet_kind": "detail",
            "scale_views": [
                {"title": "DETAIL S1", "scale": "NTS", "is_plan": False, "bbox": [0.45, 0.45, 0.75, 0.70]},
            ],
            "tables": [
                {
                    "title": "UKURAN BALOK 350 x 700",
                    "kind": "structural",
                    "headers": ["350 x 700", "TUMPUAN KIRI", "LAPANGAN", "TUMPUAN KANAN"],
                    "rows": [
                        ["TYPE BALOK: BU1-1, BU2-1", "", "", ""],
                        ["Tulangan Utama Atas", "8 D22", "5 D22", "8 D22"],
                        ["Tulangan Utama Bawah", "5 D22", "8 D22", "5 D22"],
                        ["Sengkang", "D10 - 100", "D10 - 125", "D10 - 100"],
                        ["Tulangan Pinggang", "2 D13", "2 D13", "2 D13"],
                    ],
                },
            ],
        }),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        plan_index,
        "summary",
        lambda _pid, **_kw: {
            "sheets": [
                {"sheet_id": "struct_set.pdf", "sheet_no": "STR-01-35", "title": "DETAIL PENULANGAN KOLOM, BALOK & PELAT"},
                {"sheet_id": "struct_set.pdf#2", "sheet_no": "STR-01-36", "title": "DETAIL PENULANGAN KOLOM, BALOK & PELAT"},
                {"sheet_id": "struct_set.pdf#3", "sheet_no": "STR-01-12", "title": "DENAH KOLOM LT. 2"},
                {"sheet_id": "struct_set.pdf#4", "sheet_no": "STR-01-20", "title": "DENAH BALOK & PELAT LT. 2"},
            ],
            "schedules": [],
        },
    )

    # Seed BIM model with 4.0m story height for Level 2 + calibrated grids on p4
    # Choose upp so m_per_nx = 20.0m -> dx=0.30 => 6.0m span; m_per_ny = 16.0m -> dy=0.30 => 4.8m => 28.8 m² slab!
    # m_per_nx = upp * 0.3048 * 1000 * 2.0 => upp = 20.0 / (0.3048 * 2000)
    upp_test = 20.0 / (0.3048 * 2000.0)
    (pdir / "bim_model.json").write_text(
        json.dumps({
            "schema": "ibk.bim_model.v1",
            "project_id": pid,
            "rev": 1,
            "levels": [
                {"index": 0, "name": "Semi Basement", "elevation_m": -3.9, "height_m": 3.9, "source": "section_marker"},
                {"index": 1, "name": "Level 2", "elevation_m": 4.0, "height_m": 4.0, "source": "section_marker"},
            ],
            "ground_index": 1,
            "grids": [],
            "sheet_alignments": {
                "struct_set.pdf#3": {"floor_index": 1, "floor_name": "Level 2", "grids": {"v": [], "h": []}},
                "struct_set.pdf#4": {
                    "floor_index": 1,
                    "floor_name": "Level 2",
                    "grids": {
                        "v": [{"label": "A", "pos_norm": 0.20}, {"label": "B", "pos_norm": 0.50}],
                        "h": [{"label": "1", "pos_norm": 0.25}, {"label": "2", "pos_norm": 0.55}],
                    },
                },
            },
            "elements": [],
        }),
        encoding="utf-8",
    )
    ann_dir = pdir / "takeoff_canvas"
    ann_dir.mkdir(parents=True, exist_ok=True)
    # Seed 25.4x buggy auto_cad scale on p4 + true scale in scale_reads.json to verify auto-correction too!
    (ann_dir / "annotations.json").write_text(
        json.dumps({
            "sheets": [
                {"sheet_id": "struct_set.pdf#4", "units_per_px": upp_test * 25.4, "scale_origin": {"via": "auto_cad_vision"}},
            ],
            "shapes": [],
            "conditions": [],
        }),
        encoding="utf-8",
    )
    (pdir / "index" / "scale_reads.json").write_text(
        json.dumps({"struct_set.pdf#4": {"units_per_px": upp_test, "source": "ai_vision"}}),
        encoding="utf-8",
    )

    # Simulate Vision raising an error to prove offline indexed-table + graphical-detail fallback works cleanly!
    vision_calls = []
    def failing_vision(*args, **kwargs):
        vision_calls.append(args)
        raise RuntimeError("AI Vision unavailable in offline test")
    monkeypatch.setattr(ai_features, "vision_json", failing_vision)

    res = rebar_details.extract_rebar_details(pid, sheet_ids=None)
    by_code = {m["code"]: m for m in res["members"]}

    # 1. Extracted only detail/schedule sheets (NOT p3/p4 plans!)
    assert set(res["scan"]["sheets_scanned"]) == {"struct_set.pdf", "struct_set.pdf#2"}
    assert res["scan"]["auto_measured"] is True

    # 2. Multi-floor column variants + split comma-grouped beams + tie beam + graphical slab S1
    assert {"K1-LG", "K1-2", "TB1", "BU1-1", "BU2-1", "S1"}.issubset(set(by_code.keys()))
    assert by_code["TB1"]["type"] == "tie_beam"
    assert by_code["BU1-1"]["type"] == "beam"
    assert by_code["BU2-1"]["type"] == "beam"
    assert by_code["S1"]["type"] == "slab"

    # 3. K1-2 counted 2 columns ONLY on LT. 2 x 4.0m story height = 8.0m (K1-LG stayed 0 on LT. 2!)
    assert by_code["K1-2"]["measured_count"] == 2
    assert by_code["K1-2"]["measured_qty"] == pytest.approx(8.0, abs=0.05)
    assert by_code["K1-LG"]["measured_qty"] == 0.0

    # 4. BU1-1 measured exact 6.0m grid span (after 25.4x scale guard!)
    assert by_code["BU1-1"]["measured_span_count"] == 1
    assert by_code["BU1-1"]["measured_qty"] == pytest.approx(6.0, abs=0.1)

    # 5. S1 measured exact 6.0m x 4.8m = 28.8 m² bay area
    assert by_code["S1"]["measured_count"] == 1
    assert by_code["S1"]["measured_qty"] == pytest.approx(28.8, abs=0.5)

    # 6. Per-sheet breakdown isolates each sheet's members & quantities cleanly
    assert "struct_set.pdf#3" in by_code["K1-2"]["sheet_breakdown"]
    assert by_code["K1-2"]["sheet_breakdown"]["struct_set.pdf#3"]["qty"] == pytest.approx(8.0, abs=0.05)
    assert "struct_set.pdf#3" not in by_code["BU1-1"]["sheet_breakdown"]
    assert "struct_set.pdf#3" not in by_code["S1"]["sheet_breakdown"]
    assert by_code["BU1-1"]["sheet_breakdown"]["struct_set.pdf#4"]["qty"] == pytest.approx(6.0, abs=0.1)
    assert by_code["S1"]["sheet_breakdown"]["struct_set.pdf#4"]["qty"] == pytest.approx(28.8, abs=0.5)
    assert "struct_set.pdf#4" not in by_code["K1-2"]["sheet_breakdown"]

    # 7. Standard detail boilerplate sheets (SD-00-01 STANDART DETAIL 1) are excluded by target selector
    sel = rebar_details._select_detail_schedule_sheets(
        [
            {"sheet_id": "a.pdf#3", "sheet_no": "SD-00-01", "title": "STANDART DETAIL 1", "sheet_kind": "detail"},
            {"sheet_id": "a.pdf#44", "sheet_no": "STR-01-35", "title": "DETAIL PENULANGAN KOLOM, BALOK & PELAT", "sheet_kind": "schedule"},
        ],
        {},
        {},
    )
    assert sel == ["a.pdf#44"]

    # 8. Explicit overlap & hook kg calculated and rolled up in totals
    assert res["totals"]["net_rebar_kg"] > 0
    assert res["totals"]["overlap_kg"] > 0
    assert res["totals"]["waste_kg"] > 0
    assert res["totals"]["rebar_kg"] == pytest.approx(
        res["totals"]["net_rebar_kg"] + res["totals"]["overlap_kg"] + res["totals"]["waste_kg"],
        rel=0.01,
    )

    # 9. sheets_summary aggregates per-sheet concrete, formwork, and rebar totals accurately
    sheets_by_id = {s["sheet_id"]: s for s in (res.get("sheets_summary") or [])}
    assert set(sheets_by_id.keys()) == {"struct_set.pdf#3", "struct_set.pdf#4"}
    assert res["totals"]["sheet_count"] == 2
    assert [it["code"] for it in sheets_by_id["struct_set.pdf#3"]["items"]] == ["K1-2"]
    assert {it["code"] for it in sheets_by_id["struct_set.pdf#4"]["items"]} == {"BU1-1", "S1"}
    assert sum(s["rebar_kg"] for s in sheets_by_id.values()) == pytest.approx(res["totals"]["rebar_kg"], rel=0.01)

    # 10. push_to_estimate writes real EstimateLine + ScopeItem rows idempotently (zero duplicates on repeat)
    from modules.estimator_guide import pipeline as est_pipeline

    push1 = rebar_details.push_to_estimate(pid)
    assert push1["estimate_push"]["scope_items_written"] == 3  # K1-2, BU1-1, S1
    assert push1["estimate_push"]["lines_written"] == 9        # 3 members x (concrete + formwork + rebar)
    wm1 = est_pipeline.load_model(pid)
    assert wm1 is not None
    rb_lines_1 = [ln for ln in wm1.estimate_lines if str(ln.id).startswith("rb_est_")]
    rb_scopes_1 = [si for si in wm1.scope_items if str(si.id).startswith("rb_scope_")]
    assert len(rb_lines_1) == 9
    assert len(rb_scopes_1) == 3

    push2 = rebar_details.push_to_estimate(pid)
    wm2 = est_pipeline.load_model(pid)
    assert wm2 is not None
    rb_lines_2 = [ln for ln in wm2.estimate_lines if str(ln.id).startswith("rb_est_")]
    rb_scopes_2 = [si for si in wm2.scope_items if str(si.id).startswith("rb_scope_")]
    assert len(rb_lines_2) == 9
    assert len(rb_scopes_2) == 3
    assert push2["estimate_push"]["lines_written"] == 9


def test_column_bogus_height_clamp_and_cross_type_no_clobber(tmp_path: Path, monkeypatch):
    # 1. Column with bogus sub-story height (0.5 m) must clamp lap splice height so lap_kg < 50% of net
    col = rebar_details.normalize_member({
        "code": "K1-LG",
        "type": "column",
        "width_mm": 550,
        "depth_mm": 550,
        "height_m": 0.5,
        "main_bars": "24D25",
        "stirrups_end": "D13-100",
        "stirrups_mid": "D13-150",
    })
    assert col["height_m"] >= 1.8
    met = rebar_details.compute_member_metrics(col, rebar_details.DEFAULT_SETTINGS)
    assert met["lap_splice_kg_per_unit"] < met["net_kg_per_unit"] * 0.45
    assert met["rebar_ratio_kg_per_m3"] < 620.0

    # Even if a raw dict with height_m=0.5 reaches compute_member_metrics directly, it clamps cleanly
    met_raw = rebar_details.compute_member_metrics({**col, "height_m": 0.5}, rebar_details.DEFAULT_SETTINGS)
    assert met_raw["lap_splice_kg_per_unit"] < met_raw["net_kg_per_unit"] * 0.45

    # Multi-beam table with multiple TYPE BALOK blocks must flush every block (e.g. BU5-1, TB1, TB2)
    multi_tbl = {
        "tables": [
            {
                "title": "UKURAN BALOK (BU5-1, TB1, TB2)",
                "kind": "structural",
                "headers": ["300 x 600", "TUMPUAN", "LAPANGAN"],
                "rows": [
                    ["TYPE BALOK: BU5-1", "", ""],
                    ["Tulangan Utama Atas", "5 D19", "3 D19"],
                    ["Tulangan Utama Bawah", "3 D19", "5 D19"],
                    ["Sengkang", "D10-100", "D10-150"],
                    ["TYPE BALOK: TB1", "350 x 700", ""],
                    ["Tulangan Utama Atas", "6 D22", "4 D22"],
                    ["Tulangan Utama Bawah", "4 D22", "6 D22"],
                    ["Sengkang", "D10-100", "D10-150"],
                    ["TYPE BALOK: TB2", "250 x 500", ""],
                    ["Tulangan Utama Atas", "4 D16", "3 D16"],
                    ["Tulangan Utama Bawah", "3 D16", "4 D16"],
                    ["Sengkang", "D10-125", "D10-150"],
                ],
            }
        ]
    }
    parsed_multi = rebar_details._parse_indexed_structural_tables("set.pdf#43", multi_tbl)
    multi_codes = {m["code"]: m for m in parsed_multi}
    assert {"BU5-1", "TB1", "TB2"}.issubset(set(multi_codes.keys()))
    assert multi_codes["TB1"]["type"] == "tie_beam"
    assert multi_codes["TB1"]["width_mm"] == 350.0 and multi_codes["TB1"]["depth_mm"] == 700.0
    assert multi_codes["TB2"]["width_mm"] == 250.0 and multi_codes["TB2"]["depth_mm"] == 500.0

    # 2. Cross-type extraction: existing Slab S1 must NOT be clobbered by Tie Beam S1 (disambiguates to S1-TB)
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    pid = "proj_s1_guard"
    pdir = tmp_path / pid
    (pdir / "source").mkdir(parents=True)
    (pdir / "project.json").write_text(json.dumps({"id": pid, "name": "S1 Guard", "source_files": []}), encoding="utf-8")

    slab_s1 = rebar_details.normalize_member({
        "code": "S1",
        "type": "slab",
        "name": "Slab S1 (150 mm)",
        "thickness_mm": 150,
        "bot_x": "M10-150 T&B",
        "source_sheet": "set.pdf#45",
    })
    rebar_details.save_raw(pid, rebar_details.DEFAULT_SETTINGS, [slab_s1])

    monkeypatch.setattr(plan_index, "summary", lambda _pid, **_kw: {"sheets": [{"sheet_id": "set.pdf#58", "sheet_no": "PS3", "title": "DETAIL POS SATPAM"}]})
    vdir = pdir / "index" / "plan_index_vision_cache"
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "abc_p58.v3.json").write_text(json.dumps({"version": 3, "sheet": "set.pdf#58", "tables": []}), encoding="utf-8")
    monkeypatch.setattr(
        rebar_details,
        "_parse_indexed_structural_tables",
        lambda _sid, _vc: [
            rebar_details.normalize_member({
                "code": "S1",
                "type": "tie_beam",
                "name": "Sloof S1 (150x300 mm)",
                "width_mm": 150,
                "depth_mm": 300,
                "main_bars": "6D13",
                "stirrups_end": "D10-150",
                "source_sheet": "set.pdf#58",
            })
        ],
    )
    monkeypatch.setattr(ai_features, "vision_json", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("offline")))

    res = rebar_details.extract_rebar_details(pid, sheet_ids=["set.pdf#58"], auto_measure=False)
    by_code = {m["code"]: m for m in res["members"]}
    assert "S1" in by_code and by_code["S1"]["type"] == "slab"
    assert "S1-TB" in by_code and by_code["S1-TB"]["type"] == "tie_beam"
    assert by_code["S1-TB"]["plan_tag"] == "S1"


def test_slab_shared_bay_and_cantilever_footing_hooks_pedestal_and_scale_guard():
    # 1. Shared-bay slab partitioning (S1 + S2 in one 8m x 6m = 48m² bay) + perimeter cantilever S3 strip
    v_grids = [0.10, 0.30, 0.50]  # dx=0.20 each -> with m_per_nx=40.0 => 8.0m bays
    h_grids = [0.20, 0.50]        # dy=0.30 -> with m_per_ny=20.0 => 6.0m bay
    m_nx, m_ny = 40.0, 20.0
    hits = {
        # Bay (0, 0): S1 only -> full 48 m²
        # Bay (1, 0): 1x S1 + 1x S2 -> 24 m² each (no double-counting!)
        "S1": [(0.20, 0.35), (0.35, 0.35)],
        "S2": [(0.45, 0.35)],
        # Cantilever S3 above top grid (y=0.165 -> 0.70m outside h_grids[0]=0.20): 2 tags in same 8m bay (0) + 1 corner
        "S3": [(0.15, 0.165), (0.25, 0.165), (0.065, 0.165)],
    }
    res = rebar_details._measure_slabs_on_sheet_grids(hits, v_grids, h_grids, m_nx, m_ny, med_area_m2=48.0)
    assert res["S1"][0] == pytest.approx(72.0, abs=0.2)
    assert res["S2"][0] == pytest.approx(24.0, abs=0.2)
    # Cantilever strip over bay 0: 8.0m * (1.4 * 0.70m = 0.98m) = 7.84 m² + corner (1.4*1.4=1.96 * 0.98 = 1.92 m²) << 3 * 48 m²!
    assert 6.0 <= res["S3"][0] <= 15.0
    assert res["S3"][2] is True

    # 2. Double-mat deep pile cap uses ACI/SNI 12d hooks instead of full 2*(h-2*cov) on all 4 layers
    pc3 = rebar_details.normalize_member({
        "code": "PC3",
        "type": "footing",
        "width_mm": 2000,
        "length_mm": 2000,
        "depth_mm": 800,
        "bot_x": "D19-150",
        "bot_y": "D19-150",
        "top_x": "D16-150",
        "top_y": "D16-150",
    })
    m_pc3 = rebar_details.compute_member_metrics(pc3)
    # Hooks should be realistic (~20-35% of net), NOT > 60% of net
    assert 0.15 * m_pc3["net_kg_per_unit"] < m_pc3["hook_anchorage_kg_per_unit"] < 0.35 * m_pc3["net_kg_per_unit"]

    # 3. Pedestal column preserves sub-story height (1.40 m) without clamping to 3.5 m
    ped = rebar_details.normalize_member({
        "code": "K1-PEDESTAL",
        "type": "column",
        "floor_tag": "PEDESTAL",
        "width_mm": 550,
        "depth_mm": 550,
        "height_m": 1.4,
        "main_bars": "24D25",
        "stirrups_end": "D13-100",
        "stirrups_mid": "D13-150",
    })
    assert ped["height_m"] == pytest.approx(1.4, abs=1e-3)

    # 4. 25.4x INSUNITS=in scale guard catches 1:50 -> 1:1270 even when ann_upp < 1.0
    eff = rebar_details._effective_sheet_upp(
        {
            "units_per_px": 0.7349537037,
            "scale_origin": {
                "via": "auto_cad_vision",
                "selected_label": "1:1270",
                "auto_read": {"where": "title block (SKALA 1:50)"},
            },
        },
        None,
    )
    assert eff == pytest.approx(0.7349537037 / 25.4, rel=1e-4)

    # 5. ACI 318 / SNI 2847 hx <= 350mm column stirrup leg estimation
    assert rebar_details._estimate_column_legs("24D25", 550, 550, 40) == (3, 3)
    assert rebar_details._estimate_column_legs("8D25", 350, 350, 40) == (2, 2)
    assert rebar_details._estimate_column_legs("8D16", 150, 400, 40) == (2, 2)
    assert rebar_details._estimate_column_legs("24D25", 800, 800, 40) == (4, 4)

    # 6. Horizontal secondary beam tag near a vertical grid must NOT snap to vertical grid span
    b_res = rebar_details._measure_beam_span_on_grids(
        cx=0.121, cy=0.35, w_norm=0.033, h_norm=0.021,
        v_grids=[0.094, 0.218], h_grids=[0.290, 0.419],
        m_per_nx=64.9, m_per_ny=46.5,
    )
    assert b_res is not None
    assert b_res[0] == pytest.approx(8.05, abs=0.15)  # 8m horizontal span, NOT 6m vertical!

    # 7. Partial void 'X' rectangle inside a grid bay deducts the void fraction from slab area
    void_res = rebar_details._measure_slabs_on_sheet_grids(
        {"S1": [(0.15, 0.35)]},
        v_grids=[0.10, 0.30], h_grids=[0.20, 0.50],
        m_per_nx=40.0, m_per_ny=20.0, med_area_m2=48.0,
        void_boxes=[(0.20, 0.20, 0.30, 0.50)],  # right half (50%) is void
    )
    assert void_res["S1"][0] == pytest.approx(24.0, abs=0.2)


