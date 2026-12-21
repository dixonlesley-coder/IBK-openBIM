"""Unit tests for Lean Concrete / Lantai Kerja (LC) detection, ground-contact filtering, and BOQ export."""
from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

from openpyxl import load_workbook

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import boq_export
import rebar_details


class LeanConcreteTests(unittest.TestCase):
    def test_detect_lean_concrete_spec_from_detail_drawings(self):
        ev = rebar_details.detect_lean_concrete_spec_from_texts([
            ("STR p.11", "25 25 50 50 LANTAI KERJA PASIR PADAT DETAIL PILE CAP"),
            ("STR p.54", "LEAN CONCRETE ELV-1.05 50 DETAIL PONDASI P1"),
        ])
        self.assertEqual(ev["thickness_mm"], 50.0)
        self.assertEqual(ev["source"], "detail_drawings_detected")
        self.assertEqual(ev["grade"], "K-100 / B0")
        self.assertEqual(len(ev["evidence"]), 2)

    def test_detect_lean_concrete_spec_cm_and_grade(self):
        ev = rebar_details.detect_lean_concrete_spec_from_texts([
            ("STR p.3", "LANTAI KERJA t=7 cm BETON K-125 DI BAWAH PONDASI"),
        ])
        self.assertEqual(ev["thickness_mm"], 70.0)
        self.assertEqual(ev["grade"], "K-125")
        self.assertEqual(ev["source"], "detail_drawings_detected")

    def test_detect_lean_concrete_spec_default_50mm(self):
        ev = rebar_details.detect_lean_concrete_spec_from_texts([
            ("STR p.1", "DENAH BALOK LANTAI 2"),
        ])
        self.assertEqual(ev["thickness_mm"], 50.0)
        self.assertEqual(ev["source"], "standard_default_50mm")
        self.assertEqual(ev["evidence"], [])

    def test_is_ground_or_basement_area_filtering(self):
        for ok_area in (
            "Foundation / Substructure",
            "Upper Ground",
            "Lower Ground",
            "Semi Basement",
            "Basement",
            "Ground Floor",
            "Lantai Dasar",
            "Slab on Grade",
        ):
            self.assertTrue(rebar_details.is_ground_or_basement_area(ok_area), msg=ok_area)

        for elev_area in ("Level 1", "Level 2", "Mezzanine", "MEP Floor", "Roof", "Lantai 2"):
            self.assertFalse(rebar_details.is_ground_or_basement_area(elev_area), msg=elev_area)

    def test_lean_concrete_footprint_unit_by_member_type_and_floor(self):
        pc3 = {"type": "footing", "code": "PC3", "width_mm": 2000.0, "length_mm": 2000.0}
        tb1 = {"type": "tie_beam", "code": "TB1", "width_mm": 350.0, "depth_mm": 700.0}
        s1 = {"type": "slab", "code": "S1", "thickness_mm": 130.0}
        col = {"type": "column", "code": "K1", "width_mm": 550.0, "depth_mm": 550.0}
        beam = {"type": "beam", "code": "BU1-1", "width_mm": 350.0, "depth_mm": 700.0}

        self.assertAlmostEqual(rebar_details.lean_concrete_footprint_unit(pc3, "Level 1"), 4.0, places=4)
        self.assertAlmostEqual(rebar_details.lean_concrete_footprint_unit(tb1, "Foundation / Substructure"), 0.35, places=4)
        self.assertAlmostEqual(rebar_details.lean_concrete_footprint_unit(s1, "Upper Ground"), 1.0, places=4)
        self.assertAlmostEqual(rebar_details.lean_concrete_footprint_unit(s1, "Semi Basement"), 1.0, places=4)
        self.assertEqual(rebar_details.lean_concrete_footprint_unit(s1, "Level 2"), 0.0)
        self.assertEqual(rebar_details.lean_concrete_footprint_unit(s1, "Mezzanine"), 0.0)
        self.assertEqual(rebar_details.lean_concrete_footprint_unit(s1, "Roof"), 0.0)
        self.assertEqual(rebar_details.lean_concrete_footprint_unit(col, "Upper Ground"), 0.0)
        self.assertEqual(rebar_details.lean_concrete_footprint_unit(beam, "Level 1"), 0.0)

    def test_xlsx_links_lean_concrete_to_rebar_schedule_c2_with_cached_value(self):
        data = {
            "schema": "ibk.boq_export.v1",
            "project_name": "LC Export Test",
            "project_address": "",
            "client_name": "",
            "prepared_by": "IBK-openBIM",
            "date": "2026-12-21",
            "currency": "IDR",
            "units": "metric",
            "material_margin_pct": 15.0,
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
                                    "description": "- Reinforcing Steel (8D22)",
                                    "tag": "TB1",
                                    "qty": 17799.70,
                                    "unit": "kg",
                                    "base_mat": None,
                                    "base_lab": None,
                                    "remarks": "Sheet: STR-01-05 · Basis: 296.81 m",
                                    "rebar_link": {"code": "TB1", "metric": "rebar", "area_qty": 296.81},
                                    "group_key": "struct:TB1",
                                    "group_title": "TB1 — Tie Beam TB1 (350x700 mm)",
                                    "group_tag": "TB1",
                                },
                                {
                                    "description": "- Cast-in-place Concrete (K-300)",
                                    "tag": "TB1",
                                    "qty": 72.72,
                                    "unit": "m³",
                                    "base_mat": None,
                                    "base_lab": None,
                                    "remarks": "Sheet: STR-01-05 · Basis: 296.81 m",
                                    "rebar_link": {"code": "TB1", "metric": "concrete", "area_qty": 296.81},
                                    "group_key": "struct:TB1",
                                    "group_title": "TB1 — Tie Beam TB1 (350x700 mm)",
                                    "group_tag": "TB1",
                                },
                                {
                                    "description": "- Formwork",
                                    "tag": "TB1",
                                    "qty": 415.53,
                                    "unit": "m²",
                                    "base_mat": None,
                                    "base_lab": None,
                                    "remarks": "Sheet: STR-01-05 · Basis: 296.81 m",
                                    "rebar_link": {"code": "TB1", "metric": "formwork", "area_qty": 296.81},
                                    "group_key": "struct:TB1",
                                    "group_title": "TB1 — Tie Beam TB1 (350x700 mm)",
                                    "group_tag": "TB1",
                                },
                                {
                                    "description": "- Lean Concrete / Lantai Kerja (LC, t=50 mm, K-100 / B0) [0.0175 m³/m]",
                                    "tag": "TB1",
                                    "qty": 5.19,
                                    "unit": "m³",
                                    "base_mat": None,
                                    "base_lab": None,
                                    "remarks": "Sheet: STR-01-05 · Basis: 296.81 m",
                                    "rebar_link": {
                                        "code": "TB1",
                                        "metric": "lean_concrete",
                                        "area_qty": 296.81,
                                        "footprint_unit": 0.35,
                                    },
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
                "settings": {"lap_d": 40.0, "stock_length_m": 12.0, "waste_pct": 5.0, "hook_d": 10.0, "lean_concrete_thickness_mm": 50.0},
                "lean_concrete": {"thickness_mm": 50.0, "grade": "K-100 / B0", "source": "detail_drawings_detected"},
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
                "totals": {"by_diameter": []},
            },
            "audit_rows": [],
        }

        raw = boq_export.xlsx(data, include_audit=False)
        wb_f = load_workbook(io.BytesIO(raw), data_only=False)
        wb_v = load_workbook(io.BytesIO(raw), data_only=True)

        self.assertEqual(wb_v["REBAR_SCHEDULE"]["C2"].value, 50.0)
        self.assertEqual(wb_f["REBAR_SCHEDULE"]["J9"].value, "=ROUND((H9+I9)*(1+$C$5),3)")
        self.assertEqual(wb_f["01_STRUCTURAL"]["D11"].value, "=ROUND(296.8100*0.350000*(REBAR_SCHEDULE!$C$2/1000),2)")
        self.assertAlmostEqual(float(wb_v["01_STRUCTURAL"]["D11"].value), 5.19, places=2)

        # Zero missing cached values anywhere
        for sname in wb_f.sheetnames:
            for row in wb_f[sname].iter_rows():
                for cell in row:
                    if isinstance(cell.value, str) and cell.value.startswith("="):
                        self.assertIsNotNone(wb_v[sname][cell.coordinate].value, msg=f"{sname}!{cell.coordinate}")

    def test_soil_excavation_params_and_xlsx_c7_formula(self):
        pc2 = {"type": "footing", "code": "PC2", "width_mm": 800.0, "length_mm": 2000.0, "depth_mm": 800.0, "excavation_depth_m": 2.25}
        tb1 = {"type": "tie_beam", "code": "TB1", "width_mm": 350.0, "depth_mm": 700.0}
        col = {"type": "column", "code": "K1", "width_mm": 550.0, "depth_mm": 550.0}
        slab = {"type": "slab", "code": "S1", "thickness_mm": 130.0}

        ep_f = rebar_details.soil_excavation_params(pc2, lc_thickness_mm=50.0)
        self.assertEqual(ep_f, {"kind": "footing", "w_m": 0.8, "l_m": 2.0, "depth_m": 2.25})
        ep_t = rebar_details.soil_excavation_params(tb1, lc_thickness_mm=50.0)
        self.assertEqual(ep_t, {"kind": "tie_beam", "w_m": 0.35, "l_m": 1.0, "depth_m": 0.75})
        self.assertIsNone(rebar_details.soil_excavation_params(col))
        self.assertIsNone(rebar_details.soil_excavation_params(slab))

        data = {
            "schema": "ibk.boq_export.v1",
            "project_name": "Excavation Test",
            "project_address": "",
            "client_name": "",
            "prepared_by": "IBK-openBIM",
            "date": "2026-12-21",
            "currency": "IDR",
            "units": "metric",
            "material_margin_pct": 10.0,
            "labor_margin_pct": 10.0,
            "vat_pct": 11.0,
            "disciplines": [{
                "key": "structural",
                "title": "Structural Works",
                "sheet_name": "01_STRUCTURAL",
                "areas": [{
                    "name": "Foundation / Substructure",
                    "items": [{
                        "description": "- Soil Excavation / Galian Tanah Pondasi (H=2.25 m, +0.2 m/side)",
                        "tag": "PC2",
                        "qty": 90.72,
                        "unit": "m³",
                        "base_mat": None,
                        "base_lab": None,
                        "remarks": "Sheet: STR-01-02 · Basis: 14 ea",
                        "rebar_link": {"code": "PC2", "metric": "excavation", "area_qty": 14.0, "exc_kind": "footing", "w_m": 0.8, "l_m": 2.0, "depth_m": 2.25},
                        "group_key": "struct:PC2",
                        "group_title": "PC2 — Pile Cap PC2 (800x2000x800 mm)",
                        "group_tag": "PC2",
                    }],
                }],
            }],
            "rebar_schedule": {
                "settings": {"lap_d": 40.0, "stock_length_m": 12.0, "waste_pct": 5.0, "hook_d": 10.0, "lean_concrete_thickness_mm": 50.0, "excavation_clearance_m": 0.20},
                "lean_concrete": {"thickness_mm": 50.0, "grade": "K-100 / B0"},
                "members": [{
                    "code": "PC2", "type": "footing", "name": "Pile Cap PC2", "width_mm": 800, "length_mm": 2000, "depth_mm": 800,
                    "concrete_grade": "K-300", "spec_summary": "D19-150", "measured_qty": 14.0,
                    "metrics": {"basis_unit": "ea", "net_kg_per_unit": 100.0, "lap_hook_kg_per_unit": 20.0, "concrete_unit_m3": 1.28, "formwork_unit_m2": 4.48},
                }],
                "totals": {"by_diameter": []},
            },
            "audit_rows": [],
        }
        raw = boq_export.xlsx(data, include_audit=False)
        wb_f = load_workbook(io.BytesIO(raw), data_only=False)
        wb_v = load_workbook(io.BytesIO(raw), data_only=True)
        self.assertAlmostEqual(float(wb_v["REBAR_SCHEDULE"]["C7"].value), 0.20, places=2)
        self.assertEqual(wb_f["01_STRUCTURAL"]["D8"].value, "=ROUND(14.0000*(0.8000+2*REBAR_SCHEDULE!$C$7)*(2.0000+2*REBAR_SCHEDULE!$C$7)*2.250,2)")
        self.assertAlmostEqual(float(wb_v["01_STRUCTURAL"]["D8"].value), 90.72, places=2)


if __name__ == "__main__":
    unittest.main()
