"""Unit tests for P1 rebar_details.py and masonry/__init__.py fixes."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from reportlab.pdfgen import canvas as rl_canvas

import rebar_details
import store
from suites import masonry


class TestRebarJointDeductions(unittest.TestCase):
    def test_deduct_joints_setting_exposed_and_normalized(self):
        self.assertIn("deduct_joints", rebar_details.DEFAULT_SETTINGS)
        self.assertIs(rebar_details.DEFAULT_SETTINGS["deduct_joints"], False)
        self.assertIs(rebar_details.normalize_settings({"deduct_joints": True})["deduct_joints"], True)
        self.assertIs(rebar_details.normalize_settings({"deduct_joints": "false"})["deduct_joints"], False)
        self.assertIs(rebar_details.normalize_settings({"deduct_joints": "true"})["deduct_joints"], True)

    def test_column_net_concrete_and_formwork_minus_beam_depth(self):
        col = rebar_details.normalize_member({
            "code": "K1",
            "type": "column",
            "width_mm": 400,
            "depth_mm": 400,
            "height_m": 3.5,
            "beam_depth_mm": 600,
            "main_bars": "8D16",
            "stirrups_end": "Ø10-100",
        })
        col["beam_depth_mm"] = 600
        m = rebar_details.compute_member_metrics(col)
        # Gross per m: 0.4*0.4 = 0.16 m3/m, 2*(0.4+0.4) = 1.6 m2/m
        self.assertAlmostEqual(m["concrete_unit_m3"], 0.16, places=4)
        self.assertAlmostEqual(m["formwork_unit_m2"], 1.6, places=4)
        # Clear height ratio: (3.5 - 0.6) / 3.5 = 2.9 / 3.5
        ratio = 2.9 / 3.5
        self.assertAlmostEqual(m["net_concrete_unit_m3"], round(0.16 * ratio, 4), places=4)
        self.assertAlmostEqual(m["net_formwork_unit_m2"], round(1.6 * ratio, 4), places=4)
        self.assertAlmostEqual(m["net_concrete_m3"], m["net_concrete_unit_m3"], places=4)
        self.assertAlmostEqual(m["net_formwork_m2"], m["net_formwork_unit_m2"], places=4)
        self.assertLess(m["net_concrete_m3"], m["concrete_unit_m3"])
        self.assertLess(m["net_formwork_m2"], m["formwork_unit_m2"])

    def test_beam_net_concrete_minus_column_width_and_formwork_minus_slab(self):
        beam = rebar_details.normalize_member({
            "code": "B1",
            "type": "beam",
            "width_mm": 300,
            "depth_mm": 600,
            "measured_avg_span_m": 5.0,
            "top_support": "4D16",
            "bot_mid": "4D16",
            "stirrups_end": "Ø10-150",
        })
        beam["column_width_mm"] = 400
        beam["slab_thickness_mm"] = 120
        m = rebar_details.compute_member_metrics(beam)
        # Gross: conc = 0.18 m3/m, fw = 0.3 + 2*0.6 = 1.5 m2/m
        self.assertAlmostEqual(m["concrete_unit_m3"], 0.18, places=4)
        self.assertAlmostEqual(m["formwork_unit_m2"], 1.5, places=4)
        # Clear span ratio: (5.0 - 0.4) / 5.0 = 0.92
        self.assertAlmostEqual(m["net_concrete_unit_m3"], round(0.18 * 0.92, 4), places=4)
        # Net formwork per clear m: soffit 0.3 + 2*(0.6 - 0.12) = 1.26 -> * 0.92 = 1.1592
        self.assertAlmostEqual(m["net_formwork_unit_m2"], round(1.26 * 0.92, 4), places=4)

    def test_slab_net_concrete_and_formwork_minus_overlaps(self):
        slab = rebar_details.normalize_member({
            "code": "S1",
            "type": "slab",
            "thickness_mm": 120,
            "bot_x": "D10-150",
            "measured_area_m2": 100.0,
        })
        slab["overlap_area_m2"] = 15.0
        m = rebar_details.compute_member_metrics(slab)
        self.assertAlmostEqual(m["concrete_unit_m3"], 0.12, places=4)
        self.assertAlmostEqual(m["formwork_unit_m2"], 1.0, places=4)
        self.assertAlmostEqual(m["net_concrete_unit_m3"], round(0.12 * 0.85, 4), places=4)
        self.assertAlmostEqual(m["net_formwork_unit_m2"], 0.85, places=4)

    def test_resolve_project_rebar_surfaces_gross_and_net_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = Path(tmp) / "projects"
            proj_dir.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(store, "PROJECTS_DIR", proj_dir):
                pid = "proj_joint_test"
                members = [
                    {
                        "code": "K1",
                        "type": "column",
                        "width_mm": 400,
                        "depth_mm": 400,
                        "height_m": 3.5,
                        "main_bars": "8D16",
                        "stirrups_end": "Ø10-100",
                        "quantity_override": 14.0,  # 4 columns x 3.5 m
                    },
                    {
                        "code": "B1",
                        "type": "beam",
                        "width_mm": 300,
                        "depth_mm": 600,
                        "measured_avg_span_m": 5.0,
                        "top_support": "4D16",
                        "bot_mid": "4D16",
                        "stirrups_end": "Ø10-150",
                        "quantity_override": 20.0,
                    },
                    {
                        "code": "S1",
                        "type": "slab",
                        "thickness_mm": 120,
                        "bot_x": "D10-150",
                        "quantity_override": 100.0,
                    },
                ]
                rebar_details.save_raw(pid, {"deduct_joints": False}, members)
                res_gross = rebar_details.resolve_project_rebar(pid, ann={"conditions": [], "shapes": [], "sheets": []}, sheet_info={})
                t_g = res_gross["totals"]
                self.assertAlmostEqual(t_g["concrete_m3"], t_g["gross_concrete_m3"], places=2)
                self.assertAlmostEqual(t_g["formwork_m2"], t_g["gross_formwork_m2"], places=2)
                self.assertLess(t_g["net_concrete_m3"], t_g["gross_concrete_m3"])
                self.assertLess(t_g["net_formwork_m2"], t_g["gross_formwork_m2"])
                self.assertGreater(t_g["joint_deduction_concrete_m3"], 0.0)
                self.assertGreater(t_g["joint_deduction_formwork_m2"], 0.0)

                # With deduct_joints=True, primary totals switch to net
                rebar_details.save_raw(pid, {"deduct_joints": True}, members)
                res_net = rebar_details.resolve_project_rebar(pid, ann={"conditions": [], "shapes": [], "sheets": []}, sheet_info={})
                t_n = res_net["totals"]
                self.assertAlmostEqual(t_n["concrete_m3"], t_n["net_concrete_m3"], places=2)
                self.assertAlmostEqual(t_n["formwork_m2"], t_n["net_formwork_m2"], places=2)
                self.assertEqual(t_n["gross_concrete_m3"], t_g["gross_concrete_m3"])
                self.assertEqual(t_n["gross_formwork_m2"], t_g["gross_formwork_m2"])


class TestParseBarSpecAndCompoundStirrups(unittest.TestCase):
    def test_parse_bar_spec_returns_unparsed_tokens_and_stays_list_compatible(self):
        res = rebar_details.parse_bar_spec("12D16 + UNKNOWN_BAR + ???")
        self.assertIsInstance(res, list)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["kind"], "count")
        self.assertEqual(res[0]["count"], 12)
        self.assertEqual(res[0]["dia_mm"], 16.0)
        self.assertEqual(res["unparsed"], ["UNKNOWN_BAR", "???"])
        self.assertEqual(res.unparsed, ["UNKNOWN_BAR", "???"])
        self.assertEqual(len(res["specs"]), 1)

        clean = rebar_details.parse_bar_spec("4D19+2D16")
        self.assertEqual(len(clean), 2)
        self.assertEqual(clean["unparsed"], [])

        empty = rebar_details.parse_bar_spec("-")
        self.assertEqual(len(empty), 0)
        self.assertEqual(empty["unparsed"], [])

    def test_column_compound_stirrup_spec_sums_all_tie_sets(self):
        base = {
            "code": "K1",
            "type": "column",
            "width_mm": 500,
            "depth_mm": 500,
            "height_m": 3.5,
            "main_bars": "8D16",
        }
        m_a = rebar_details.compute_member_metrics({**base, "stirrups_end": "Ø10-100"})
        m_b = rebar_details.compute_member_metrics({**base, "stirrups_end": "Ø8-150"})
        m_both = rebar_details.compute_member_metrics({**base, "stirrups_end": "Ø10-100 + Ø8-150"})

        by_dia_a = {int(b["dia_mm"]): b["net_kg_per_unit"] for b in m_a["bars_by_diameter"]}
        by_dia_b = {int(b["dia_mm"]): b["net_kg_per_unit"] for b in m_b["bars_by_diameter"]}
        by_dia_both = {int(b["dia_mm"]): b["net_kg_per_unit"] for b in m_both["bars_by_diameter"]}

        self.assertIn(10, by_dia_both)
        self.assertIn(8, by_dia_both)
        self.assertAlmostEqual(by_dia_both[10], by_dia_a[10], places=3)
        self.assertAlmostEqual(by_dia_both[8], by_dia_b[8], places=3)

    def test_beam_compound_stirrup_spec_sums_all_tie_sets(self):
        base = {
            "code": "B1",
            "type": "beam",
            "width_mm": 300,
            "depth_mm": 600,
            "top_support": "4D19",
            "bot_mid": "4D19",
        }
        m_a = rebar_details.compute_member_metrics({**base, "stirrups_end": "Ø10-100", "stirrups_mid": "Ø10-150"})
        m_b = rebar_details.compute_member_metrics({**base, "stirrups_end": "Ø8-150", "stirrups_mid": "Ø8-200"})
        m_both = rebar_details.compute_member_metrics({
            **base,
            "stirrups_end": "Ø10-100 + Ø8-150",
            "stirrups_mid": "Ø10-150 + Ø8-200",
        })

        by_dia_a = {int(b["dia_mm"]): b["net_kg_per_unit"] for b in m_a["bars_by_diameter"]}
        by_dia_b = {int(b["dia_mm"]): b["net_kg_per_unit"] for b in m_b["bars_by_diameter"]}
        by_dia_both = {int(b["dia_mm"]): b["net_kg_per_unit"] for b in m_both["bars_by_diameter"]}

        self.assertIn(10, by_dia_both)
        self.assertIn(8, by_dia_both)
        self.assertAlmostEqual(by_dia_both[10], by_dia_a[10], places=3)
        self.assertAlmostEqual(by_dia_both[8], by_dia_b[8], places=3)


class TestGraphicalDetailFallbackDefaults(unittest.TestCase):
    def test_assumed_defaults_and_low_confidence_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = Path(tmp) / "projects"
            pid = "proj_gfx_test"
            src_dir = proj_dir / pid / "source"
            src_dir.mkdir(parents=True, exist_ok=True)
            pdf_path = src_dir / "details.pdf"
            cv = rl_canvas.Canvas(str(pdf_path), pagesize=(1000, 800))
            # Top-left: DETAIL S1 with NO thickness and NO bars -> assumed 120 mm + D10-150
            cv.drawString(100, 650, "DETAIL S1 PELAT")
            # Top-right: DETAIL S2 with explicit thickness t=150mm and D10-150 -> NOT low confidence
            cv.drawString(600, 650, "DETAIL S2 t=150mm D10-150")
            # Bottom-left: DETAIL PC1 with NO dimensions -> assumed 1500x1500x700 + D16-150
            cv.drawString(100, 200, "DETAIL PC1 PONDASI")
            # Bottom-right: DETAIL F2 with 2D dims only -> assumed depth_mm=700
            cv.drawString(600, 200, "DETAIL F2 2000x2000 D16-150")
            cv.showPage()
            cv.save()

            cache_entry = {
                "scale_views": [
                    {"title": "DETAIL S1", "bbox": [0.05, 0.05, 0.45, 0.45]},
                    {"title": "DETAIL S2", "bbox": [0.55, 0.05, 0.95, 0.45]},
                    {"title": "DETAIL PC1", "bbox": [0.05, 0.55, 0.45, 0.95]},
                    {"title": "DETAIL F2", "bbox": [0.55, 0.55, 0.95, 0.95]},
                ]
            }

            with mock.patch.object(store, "PROJECTS_DIR", proj_dir):
                members = rebar_details._parse_graphical_detail_sheet_text(pid, "details.pdf", cache_entry, set())

            by_code = {m["code"]: m for m in members}
            self.assertEqual(set(by_code.keys()), {"S1", "S2", "PC1", "F2"})

            s1 = by_code["S1"]
            self.assertEqual(s1["thickness_mm"], 120.0)
            self.assertTrue(s1["low_confidence"])
            self.assertIn("thickness_mm=120", s1["assumed_defaults"])

            s2 = by_code["S2"]
            self.assertEqual(s2["thickness_mm"], 150.0)
            self.assertFalse(s2["low_confidence"])
            self.assertEqual(s2["assumed_defaults"], [])

            pc1 = by_code["PC1"]
            self.assertEqual((pc1["width_mm"], pc1["length_mm"], pc1["depth_mm"]), (1500.0, 1500.0, 700.0))
            self.assertTrue(pc1["low_confidence"])
            self.assertIn("width_mm=1500", pc1["assumed_defaults"])
            self.assertIn("length_mm=1500", pc1["assumed_defaults"])
            self.assertIn("depth_mm=700", pc1["assumed_defaults"])

            f2 = by_code["F2"]
            self.assertEqual((f2["width_mm"], f2["length_mm"], f2["depth_mm"]), (2000.0, 2000.0, 700.0))
            self.assertTrue(f2["low_confidence"])
            self.assertEqual(f2["assumed_defaults"], ["depth_mm=700"])


class TestMasonryRowsFixes(unittest.TestCase):
    def _sample_q(self, with_lintels: bool = True) -> dict:
        return masonry.quantities({
            "gross_sf": 400.0,
            "openings_sf": 40.0,
            "unit_length_in": 16.0,
            "unit_height_in": 8.0,
            "mortar_cf_per_100_units": 7.0,
            "runs": [{"length_lf": 40.0, "height_ft": 10.0}],
            "joint_reinf_spacing_in": 16.0,
            "vertical_bar_spacing_in": 48.0,
            "grout_spacing_in": 48.0,
            "grout_cell_area_in2": 18.0,
            "opening_widths_ft": [3.0, 4.0] if with_lintels else [],
            "lintel_bearing_in": 8.0 if with_lintels else None,
        })

    def test_lintel_rows_emitted_only_when_count_positive(self):
        q_with = self._sample_q(with_lintels=True)
        rs_with = masonry.rows(q_with, "16x8")
        lintel_row = next((r for r in rs_with if r["row"] == "lintels"), None)
        self.assertIsNotNone(lintel_row)
        self.assertEqual(lintel_row["unit"], "lf")
        self.assertAlmostEqual(lintel_row["qty"], q_with["lintels"]["total_lf"], places=2)
        self.assertIn("2 lintels", lintel_row["how"])

        q_without = self._sample_q(with_lintels=False)
        rs_without = masonry.rows(q_without, "16x8")
        self.assertFalse(any(r["row"] == "lintels" for r in rs_without))

    def test_metric_flag_emits_metric_units(self):
        q = self._sample_q(with_lintels=True)
        rs_imp = {r["row"]: r for r in masonry.rows(q, "16x8", metric=False)}
        rs_met = {r["row"]: r for r in masonry.rows(q, "400x200", metric=True)}

        self.assertEqual(rs_imp["mortar"]["unit"], "cf")
        self.assertEqual(rs_imp["grout"]["unit"], "cf")
        self.assertEqual(rs_imp["joint_reinforcement"]["unit"], "lf")
        self.assertEqual(rs_imp["vertical_bars"]["unit"], "lf")
        self.assertEqual(rs_imp["lintels"]["unit"], "lf")

        self.assertEqual(rs_met["mortar"]["unit"], "m3")
        self.assertEqual(rs_met["grout"]["unit"], "m3")
        self.assertEqual(rs_met["joint_reinforcement"]["unit"], "m")
        self.assertEqual(rs_met["vertical_bars"]["unit"], "m")
        self.assertEqual(rs_met["lintels"]["unit"], "m")
        self.assertIn("m2 net", rs_met["units"]["how"])

        self.assertAlmostEqual(rs_met["mortar"]["qty"], round(q["mortar_cf"] * masonry.M3_PER_CF, 2), places=2)
        self.assertAlmostEqual(rs_met["grout"]["qty"], round(q["grout_cf"] * masonry.M3_PER_CF, 2), places=2)
        self.assertAlmostEqual(rs_met["joint_reinforcement"]["qty"], round(q["joint_reinforcement_lf"] * masonry.M_PER_FT, 2), places=2)
        self.assertAlmostEqual(rs_met["vertical_bars"]["qty"], round(q["vertical_bar_lf"] * masonry.M_PER_FT, 2), places=2)
        self.assertAlmostEqual(rs_met["lintels"]["qty"], round(q["lintels"]["total_lf"] * masonry.M_PER_FT, 2), places=2)


if __name__ == "__main__":
    unittest.main()
