"""Unit tests for BOQ architectural material+labor merge, metric note sanitization, and pile foundations."""
from __future__ import annotations

import io
import os
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest import mock

from openpyxl import load_workbook

import boq_export
import costbook
import plan_index
import rebar_details
import settings
import store
from modules.estimator_guide import pipeline
from modules.estimator_guide.model import EstimateLine, Measure, MeasureBucket, ScopeItem, WorksheetModel


def _missing_cached_formula_cells(xlsx_bytes: bytes) -> list[tuple[str, str, str]]:
    """Return list of (sheet_xml, coord, formula) for any formula cell missing a <v> cached value."""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    missing: list[tuple[str, str, str]] = []
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
        for name in zf.namelist():
            if not (name.startswith("xl/worksheets/sheet") and name.endswith(".xml")):
                continue
            root = ET.fromstring(zf.read(name))
            for c_el in root.iter(f"{{{ns}}}c"):
                f_el = c_el.find(f"{{{ns}}}f")
                if f_el is None:
                    continue
                v_el = c_el.find(f"{{{ns}}}v")
                if v_el is None or v_el.text is None or v_el.text.strip() == "":
                    missing.append((name, c_el.attrib.get("r", ""), f_el.text or ""))
    return missing


class BoqExportLaborAndPilesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        proj_dir = Path(self._tmp.name) / "projects"
        proj_dir.mkdir(parents=True, exist_ok=True)

        patches = [
            mock.patch.object(store, "PROJECTS_DIR", proj_dir),
            mock.patch.dict(os.environ, {"SPLINE_PRICING_FILE": "/nonexistent"}),
            mock.patch.object(costbook, "load_for_pricing", costbook._empty),
            mock.patch.object(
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
            ),
            mock.patch.object(plan_index, "summary", lambda _pid: {"sheets": []}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_unpriced_material_and_install_labor_with_5pct_waste_merge_into_one_row(self):
        """Unpriced architectural material (+5% waste) + Install labor merge into 1 row with net qty & waste note."""
        pid = store.create_project("Erlass School", "", "", "")["id"]

        # 100 m² net = 1076.391 sf; +5% waste = 105 m² = 1130.2106 sf
        net_sf = 1076.391
        gross_sf = round(net_sf * 1.05, 4)

        model = WorksheetModel(
            project_id=pid,
            project_name="Erlass School",
            units_system="metric",
            currency="IDR",
            scope_items=[
                ScopeItem(
                    id="SI-f06",
                    finish_tag="F.06",
                    description="Carolo Gris 60x60cm ex. HABITAT",
                    trade="flooring",
                    measure=Measure(area_sf=net_sf),
                    measure_by=[MeasureBucket(floor="Ground Floor", room="Classroom 1", area_sf=net_sf)],
                ),
                ScopeItem(
                    id="SI-trans",
                    finish_tag="FLOOR TRANSITION",
                    description="FLOOR TRANSITION",
                    trade="flooring",
                    measure=Measure(perimeter_lf=281.97),
                    measure_by=[MeasureBucket(floor="Ground Floor", room="Corridor", perimeter_lf=281.97)],
                ),
            ],
            estimate_lines=[
                EstimateLine(
                    id="EL-0001",
                    scope_item_ref="SI-f06",
                    finish_tag="F.06",
                    item="Install labor",
                    role="labor",
                    qty=net_sf,
                    unit="sf",
                    basis="area_sf",
                ),
                EstimateLine(
                    id="EL-0002",
                    scope_item_ref="SI-f06",
                    finish_tag="F.06",
                    item="Carolo Gris 60x60cm ex. HABITAT",
                    role="finish",
                    qty=gross_sf,
                    unit="sf",
                    basis="area_sf",
                ),
                EstimateLine(
                    id="EL-0035",
                    scope_item_ref="SI-trans",
                    finish_tag="FLOOR TRANSITION",
                    item="Transition install labor",
                    role="labor",
                    qty=281.97,
                    unit="lf",
                    basis="perimeter_lf",
                ),
                EstimateLine(
                    id="EL-0036",
                    scope_item_ref="SI-trans",
                    finish_tag="FLOOR TRANSITION",
                    item="FLOOR TRANSITION",
                    role="transition",
                    qty=288.0,
                    unit="lf",
                    basis="perimeter_lf",
                    qty_note="36 × 8 ft sticks — 281.97 lf of run rounded up to whole sticks",
                ),
            ],
        )
        pipeline.save_model(pid, model)

        data = boq_export.build(pid, units="metric")
        arch = next(d for d in data["disciplines"] if d["key"] == "architectural")
        items = [it for area in arch["areas"] for it in area["items"]]

        # Both pairs merged cleanly: 4 input lines -> 2 BOQ rows, zero "Install labor" rows
        self.assertEqual(len(items), 2)
        self.assertTrue(all("install labor" not in it["description"].lower() for it in items))

        f06 = next(it for it in items if it["tag"] == "F.06")
        self.assertEqual(f06["description"], "Carolo Gris 60x60cm ex. HABITAT")
        self.assertAlmostEqual(f06["qty"], 100.0, delta=0.05)
        self.assertEqual(f06["unit"], "m²")
        self.assertIsNone(f06["base_mat"])
        self.assertIsNone(f06["base_lab"])
        self.assertIn("Gross mat. qty: 105.00 m² (+5.0% waste)", f06["remarks"])

        trans = next(it for it in items if it["tag"] == "FLOOR TRANSITION")
        self.assertEqual(trans["description"], "FLOOR TRANSITION")
        self.assertEqual(trans["unit"], "m")
        self.assertAlmostEqual(trans["qty"], 281.97 * 0.3048, delta=0.05)
        # Imperial stick note sanitized to metric — zero ft/lf leaked into Remarks
        self.assertIsNone(re.search(r"\b(?:ft|lf)\b", trans["remarks"], re.IGNORECASE))
        self.assertIn("36 × 2.44 m lengths — 85.94 m run rounded up to whole lengths", trans["remarks"])
        self.assertIn("Gross mat. qty:", trans["remarks"])

    def test_priced_material_and_install_labor_with_5pct_waste_preserves_total_cost(self):
        """Priced material (+5% waste) + install labor merge with cost-preserving base_mat & side-by-side base_lab."""
        pid = store.create_project("Priced Tile Test", "", "", "")["id"]

        # 100 m² net = 1076.391 sf; 105 m² gross = 1130.2106 sf
        net_sf = 1076.391
        gross_sf = round(net_sf * 1.05, 4)

        model = WorksheetModel(
            project_id=pid,
            project_name="Priced Tile Test",
            units_system="metric",
            currency="IDR",
            scope_items=[
                ScopeItem(
                    id="SI-f07",
                    finish_tag="F.07",
                    description="Angelo 60x60cm ex. HABITAT",
                    trade="flooring",
                    measure=Measure(area_sf=net_sf),
                    measure_by=[MeasureBucket(floor="Level 2", room="Hall", area_sf=net_sf)],
                ),
            ],
            estimate_lines=[
                EstimateLine(
                    id="EL-1",
                    scope_item_ref="SI-f07",
                    finish_tag="F.07",
                    item="Angelo 60x60cm ex. HABITAT",
                    role="finish",
                    qty=gross_sf,
                    unit="sf",
                    basis="area_sf",
                ),
                EstimateLine(
                    id="EL-2",
                    scope_item_ref="SI-f07",
                    finish_tag="F.07",
                    item="Install labor",
                    role="labor",
                    qty=net_sf,
                    unit="sf",
                    basis="area_sf",
                ),
            ],
        )
        pipeline.save_model(pid, model)

        # Mock pricing engine to return real per-SF prices (equivalent to 200,000 IDR/m² mat & 85,000 IDR/m² lab)
        mat_per_m2 = 200_000.0
        lab_per_m2 = 85_000.0
        mat_per_sf = mat_per_m2 / 10.763910416709722
        lab_per_sf = lab_per_m2 / 10.763910416709722

        with mock.patch.object(
            boq_export.pricing_mod,
            "price_model",
            lambda *_a, **_kw: {
                "lines": [
                    {
                        "id": "EL-1",
                        "scope_item_ref": "SI-f07",
                        "finish_tag": "F.07",
                        "item": "Angelo 60x60cm ex. HABITAT",
                        "role": "finish",
                        "qty": gross_sf,
                        "unit": "sf",
                        "basis": "area_sf",
                        "unit_price": mat_per_sf,
                        "matched_by": "costbook",
                    },
                    {
                        "id": "EL-2",
                        "scope_item_ref": "SI-f07",
                        "finish_tag": "F.07",
                        "item": "Install labor",
                        "role": "labor",
                        "qty": net_sf,
                        "unit": "sf",
                        "basis": "area_sf",
                        "unit_price": lab_per_sf,
                        "matched_by": "costbook",
                    },
                ]
            },
        ):
            data = boq_export.build(pid, units="metric")

        arch = next(d for d in data["disciplines"] if d["key"] == "architectural")
        items = [it for area in arch["areas"] for it in area["items"]]

        self.assertEqual(len(items), 1)
        row = items[0]
        self.assertEqual(row["description"], "Angelo 60x60cm ex. HABITAT")
        self.assertEqual(row["tag"], "F.07")
        self.assertAlmostEqual(row["qty"], 100.0, delta=0.02)
        # Material unit cost scaled by 1.05 -> 210,000 IDR/m² so qty * base_mat == 105 * 200,000 == 21,000,000 IDR
        self.assertAlmostEqual(row["base_mat"], mat_per_m2 * 1.05, delta=mat_per_m2 * 1.05 * 1e-3)
        self.assertAlmostEqual(row["base_lab"], lab_per_m2, delta=lab_per_m2 * 1e-3)
        self.assertAlmostEqual(row["qty"] * row["base_mat"], 105.0 * mat_per_m2, delta=105.0 * mat_per_m2 * 1e-3)
        self.assertAlmostEqual(row["qty"] * row["base_lab"], 100.0 * lab_per_m2, delta=100.0 * lab_per_m2 * 1e-3)
        self.assertIn("Gross mat. qty: 105.00 m² (+5.0% waste)", row["remarks"])

    def test_sanitize_metric_note_converts_imperial_sticks_and_preserves_imperial_mode(self):
        raw = "36 × 8 ft sticks — 281.97 lf of run rounded up to whole sticks"
        sanitized = boq_export._sanitize_metric_note(raw, "metric")
        self.assertEqual(sanitized, "36 × 2.44 m lengths — 85.94 m run rounded up to whole lengths")
        self.assertIsNone(re.search(r"\b(?:ft|lf)\b", sanitized, re.IGNORECASE))

        # Generic ft/lf fallback
        generic = "Trim length 12.5 ft plus 40 lf return"
        sanitized_gen = boq_export._sanitize_metric_note(generic, "metric")
        self.assertIn("3.81 m", sanitized_gen)
        self.assertIn("12.19 m", sanitized_gen)
        self.assertIsNone(re.search(r"\b(?:ft|lf)\b", sanitized_gen, re.IGNORECASE))

        # Imperial mode leaves note untouched
        self.assertEqual(boq_export._sanitize_metric_note(raw, "imperial"), raw)

    def test_bored_pile_and_driven_pile_in_structural_boq_rebar_schedule_and_cached_formulas(self):
        """bored_pile emits 1 parent + 3 sub-rows (Rebar, Concrete, Drilling) with <v> cache;
        driven_pile emits 1 parent + 2 sub-rows (Supply & Driving, Pile Head Cutting)."""
        pid = store.create_project("Pile Foundation Tower", "", "", "")["id"]

        mock_rebar = {
            "schema": "ibk.rebar_details.v1",
            "settings": {
                "waste_pct": 5.0,
                "lap_d": 40.0,
                "stock_length_m": 12.0,
                "hook_d": 10.0,
                "lean_concrete_thickness_mm": 50.0,
                "excavation_clearance_m": 0.20,
            },
            "lean_concrete": {"thickness_mm": 50.0, "grade": "K-100 / B0"},
            "covered_condition_ids": [],
            "covered_tags": [],
            "members": [
                {
                    "id": "mem-bp1",
                    "code": "BP-1",
                    "type": "bored_pile",
                    "name": "Bored Pile Ø600 mm (L=12m)",
                    "diameter_mm": 600,
                    "pile_length_m": 12.0,
                    "pile_count": 20,
                    "basis": "m",
                    "concrete_grade": "K-350 / fc' 30 MPa",
                    "spec_summary": "8D16 main + D10-150 spiral",
                    "notes": "20 pts × 12.0 m/pt = 240.0 m",
                    "measured_qty": 240.0,
                    "qty_source": "rebar_schedule",
                    "drilling_m_per_unit": 1.0,
                    "driving_m_per_unit": 0.0,
                    "metrics": {
                        "basis_unit": "m",
                        "net_kg_per_unit": 15.0,
                        "lap_hook_kg_per_unit": 2.0,
                        "rebar_unit_kg": 17.85,
                        "concrete_unit_m3": 0.283,
                        "formwork_unit_m2": 0.0,
                        "rebar_ratio_kg_per_m3": 63.1,
                        "drilling_m_per_unit": 1.0,
                        "driving_m_per_unit": 0.0,
                    },
                    "area_breakdown": [
                        {"area": "Foundation / Substructure", "qty": 240.0, "sheets": ["S-101"], "rooms": []},
                    ],
                },
                {
                    "id": "mem-mp1",
                    "code": "MP-1",
                    "type": "driven_pile",
                    "name": "Mini Pile 250x250 mm (L=9m)",
                    "width_mm": 250,
                    "depth_mm": 250,
                    "diameter_mm": 0,
                    "pile_length_m": 9.0,
                    "pile_count": 32,
                    "basis": "m",
                    "concrete_grade": "K-450 Precast",
                    "spec_summary": "Precast square pile 250×250",
                    "notes": "32 pts × 9.0 m/pt = 288.0 m",
                    "measured_qty": 288.0,
                    "qty_source": "rebar_schedule",
                    "drilling_m_per_unit": 0.0,
                    "driving_m_per_unit": 1.0,
                    "metrics": {
                        "basis_unit": "m",
                        "net_kg_per_unit": 0.0,
                        "lap_hook_kg_per_unit": 0.0,
                        "rebar_unit_kg": 0.0,
                        "concrete_unit_m3": 0.0,
                        "formwork_unit_m2": 0.0,
                        "rebar_ratio_kg_per_m3": 0.0,
                        "drilling_m_per_unit": 0.0,
                        "driving_m_per_unit": 1.0,
                    },
                    "area_breakdown": [
                        {"area": "Foundation / Substructure", "qty": 288.0, "sheets": ["S-101"], "rooms": []},
                    ],
                },
            ],
            "totals": {"by_diameter": []},
        }
        with mock.patch.object(rebar_details, "resolve_project_rebar", lambda *a, **kw: mock_rebar):
            data = boq_export.build(pid, include_audit=True, units="metric")

        struct = next(d for d in data["disciplines"] if d["key"] == "structural")
        items = [it for area in struct["areas"] for it in area["items"]]

        bp_items = [it for it in items if it["tag"] == "BP-1"]
        self.assertEqual(len(bp_items), 3)
        self.assertEqual([it["unit"] for it in bp_items], ["kg", "m³", "m"])
        self.assertIn("Reinforcing Steel", bp_items[0]["description"])
        self.assertIn("Cast-in-place Concrete", bp_items[1]["description"])
        self.assertIn("Borepile Drilling / Pengeboran Ø600 mm", bp_items[2]["description"])
        self.assertAlmostEqual(bp_items[2]["qty"], 240.0, delta=0.01)
        self.assertEqual(bp_items[2]["rebar_link"]["metric"], "drilling")
        self.assertIn("20 pts × 12.0 m/pt = 240.0 m", bp_items[0]["remarks"])

        mp_items = [it for it in items if it["tag"] == "MP-1"]
        self.assertEqual(len(mp_items), 2)
        self.assertEqual([it["unit"] for it in mp_items], ["m", "ea"])
        self.assertIn("Precast Pile Supply & Driving", mp_items[0]["description"])
        self.assertIn("250×250 mm", mp_items[0]["description"])
        self.assertAlmostEqual(mp_items[0]["qty"], 288.0, delta=0.01)
        self.assertIn("Pile Head Cutting & Hacking", mp_items[1]["description"])
        self.assertAlmostEqual(mp_items[1]["qty"], 32.0, delta=0.01)

        # Audit rows include drilling, driving, and pile head cutting
        audit_sources = {r["source"] for r in data["audit_rows"]}
        self.assertTrue({"bored_pile_drilling", "driven_pile_driving", "pile_head_cutting"}.issubset(audit_sources))

        # Render Excel and verify 0 missing <v> cached formula values + exact parent/sub-row layout
        xlsx_bytes = boq_export.xlsx(data, include_audit=True)
        missing = _missing_cached_formula_cells(xlsx_bytes)
        self.assertEqual(missing, [], f"Formula cells missing <v> cache: {missing}")

        wb_f = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        wb_v = load_workbook(io.BytesIO(xlsx_bytes), data_only=True)

        # Verify REBAR_SCHEDULE type labels
        ws_rb = wb_v["REBAR_SCHEDULE"]
        self.assertEqual(ws_rb["A9"].value, "BP-1")
        self.assertEqual(ws_rb["B9"].value, "Bored / Strauss Pile")
        self.assertEqual(ws_rb["A10"].value, "MP-1")
        self.assertEqual(ws_rb["B10"].value, "Precast Mini / Spun Pile")

        # Verify 01_STRUCTURAL parent headers + sub-rows + cached values
        ws_sf = wb_f["01_STRUCTURAL"]
        ws_sv = wb_v["01_STRUCTURAL"]
        bp_rows = [
            r for r in range(6, ws_sv.max_row + 1)
            if ws_sv.cell(r, 3).value == "BP-1"
        ]
        # 1 parent header + 3 sub-rows = 4 rows
        self.assertEqual(len(bp_rows), 4)
        self.assertIsNone(ws_sv.cell(bp_rows[0], 4).value)  # parent header has blank qty
        self.assertAlmostEqual(ws_sv.cell(bp_rows[3], 4).value, 240.0, delta=0.01)
        self.assertTrue(str(ws_sf.cell(bp_rows[3], 4).value).startswith("=ROUND("))

        mp_rows = [
            r for r in range(6, ws_sv.max_row + 1)
            if ws_sv.cell(r, 3).value == "MP-1"
        ]
        # 1 parent header + 2 sub-rows = 3 rows
        self.assertEqual(len(mp_rows), 3)
        self.assertIsNone(ws_sv.cell(mp_rows[0], 4).value)  # parent header has blank qty
        self.assertAlmostEqual(ws_sv.cell(mp_rows[1], 4).value, 288.0, delta=0.01)
        self.assertAlmostEqual(ws_sv.cell(mp_rows[2], 4).value, 32.0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
