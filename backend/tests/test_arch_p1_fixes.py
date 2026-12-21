"""Unit tests for Architectural P1 accuracy fixes:
1. Ceiling void exclusion (VOID, OPEN TO BELOW, STAIRWELL, TANGGA, SHAFT, ATRIUM, LOBBY VOID)
2. Waterproofing takeoff (_extract_waterproofing_runs & agent_waterproofing_takeoff)
3. Accent-wall perimeter guard (_is_accent_wall_finish & accent_wall_ratio_warning)
4. Relaxed _detect_pdf_exterior_windows (angled/non-orthogonal walls & multi-bay curtain-wall merge)
5. Generalized wall/floor legend role inference in floor_auto (without hardcoded Erlass codes)
6. Excluded existing/demo/NIC/by-others/remain openings & generalized sheet series in doors_windows_takeoff
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import doors_windows_takeoff as dwt
import floor_auto
import main


class CeilingVoidExclusionTests(unittest.TestCase):
    def test_void_keywords_matched(self):
        for name in (
            "VOID",
            "OPEN TO BELOW",
            "STAIRWELL",
            "TANGGA UTAMA",
            "MEP SHAFT",
            "ATRIUM",
            "LOBBY VOID",
        ):
            with self.subTest(name=name):
                self.assertTrue(main._match_ceiling_void(name), f"expected void match for {name}")
        for ok_name in ("OFFICE 101", "LOBBY", "CORRIDOR", "TOILET", "CONFERENCE ROOM"):
            with self.subTest(ok_name=ok_name):
                self.assertEqual(main._match_ceiling_void(ok_name), "")


class WaterproofingTakeoffTests(unittest.TestCase):
    def test_extract_waterproofing_runs_wet_room_by_name_and_tag_and_exposed_slab(self):
        cond_tag_map = {"c_wet": "FT-99", "c_dry": "FT-01"}
        legend = {
            floor_auto._norm("FT-99"): {"code": "FT-99", "text": "Ceramic Tile 30x30 Anti-Slip"},
            floor_auto._norm("FT-01"): {"code": "FT-01", "text": "Homogenous Tile 60x60 Polished"},
        }
        verts = [[0.0, 0.0], [0.2, 0.0], [0.2, 0.2], [0.0, 0.2]]
        shapes = [
            {
                "id": "s1",
                "sheet_id": "A2-001",
                "condition_id": "c_dry",
                "measure_role": "floor_area",
                "label": "TOILET PRIA",
                "verts_norm": verts,
                "computed": {"area_sf": 100.0, "perimeter_lf": 40.0},
            },
            {
                "id": "s2",
                "sheet_id": "A2-001",
                "condition_id": "c_wet",
                "measure_role": "floor_area",
                "label": "RUANG BASAH",  # wet by floor finish tag (30x30 anti-slip ceramic), not name
                "verts_norm": verts,
                "computed": {"area_sf": 100.0, "perimeter_lf": 40.0},
            },
            {
                "id": "s3",
                "sheet_id": "A2-006",
                "condition_id": "c_dry",
                "measure_role": "floor_area",
                "label": "DAK BETON BALCONY",
                "verts_norm": verts,
                "computed": {"area_sf": 200.0, "perimeter_lf": 60.0},
            },
            {
                "id": "s4",
                "sheet_id": "A2-001",
                "condition_id": "c_dry",
                "measure_role": "floor_area",
                "label": "OFFICE 101",
                "verts_norm": verts,
                "computed": {"area_sf": 150.0, "perimeter_lf": 50.0},
            },
        ]
        res = main._extract_waterproofing_runs(shapes, cond_tag_map=cond_tag_map, legend=legend)
        self.assertEqual(len(res["runs"]), 3)
        by_id = {r["shape_id"]: r for r in res["runs"]}
        self.assertEqual(by_id["s1"]["category"], "wet_room")
        self.assertAlmostEqual(by_id["s1"]["upturn_height_m"], 0.30)
        self.assertEqual(by_id["s2"]["category"], "wet_room")
        self.assertAlmostEqual(by_id["s2"]["upturn_height_m"], 0.30)
        self.assertEqual(by_id["s3"]["category"], "exposed_slab")
        self.assertAlmostEqual(by_id["s3"]["upturn_height_m"], 0.20)
        self.assertNotIn("s4", by_id)
        # Verify totals equal sum of per-run details
        exp_floor = round(sum(r["floor_area_m2"] for r in res["runs"]), 3)
        exp_upturn = round(sum(r["upturn_area_m2"] for r in res["runs"]), 3)
        self.assertAlmostEqual(res["floor_area_m2"], exp_floor, places=3)
        self.assertAlmostEqual(res["upturn_area_m2"], exp_upturn, places=3)
        self.assertAlmostEqual(res["total_area_m2"], round(exp_floor + exp_upturn, 3), places=3)
        self.assertIn("wet_upturn_m", res["assumptions"])
        self.assertIn("roof_upturn_m", res["assumptions"])

    def test_excludes_metal_spandek_and_roofing_trade_shapes(self):
        verts = [[0.0, 0.0], [0.2, 0.0], [0.2, 0.2], [0.0, 0.2]]
        cond_tag_map = {"c_roof": "ROOF - LOW-SLOPE FIELD", "c_slab": "F.11", "c_wet": "F.09"}
        cond_trade_map = {"c_roof": "roofing", "c_slab": "", "c_wet": ""}
        shapes = [
            {
                "id": "r1",
                "sheet_id": "A2-006",
                "condition_id": "c_roof",
                "measure_role": "floor_area",
                "label": "roof field 6,161 SF",
                "verts_norm": verts,
                "computed": {"area_sf": 6161.23, "perimeter_lf": 330.33},
            },
            {
                "id": "r2",
                "sheet_id": "A2-006",
                "condition_id": "c_slab",
                "measure_role": "floor_area",
                "label": "panel roof area (seams drawn)",
                "verts_norm": verts,
                "computed": {"area_sf": 729.78, "perimeter_lf": 147.96},
            },
            {
                "id": "r3",
                "sheet_id": "A2-006",
                "condition_id": "c_slab",
                "measure_role": "floor_area",
                "label": "ATAP SPANDEK ZYNCALUME",
                "verts_norm": verts,
                "computed": {"area_sf": 500.0, "perimeter_lf": 100.0},
            },
            {
                "id": "s_dak",
                "sheet_id": "A5-006",
                "condition_id": "c_slab",
                "measure_role": "floor_area",
                "label": "DAK BETON (A5-006 Roof Waterproofing)",
                "verts_norm": verts,
                "computed": {"area_sf": 729.78, "perimeter_lf": 147.96},
            },
            {
                "id": "s_f09",
                "sheet_id": "A5-001",
                "condition_id": "c_wet",
                "measure_role": "floor_area",
                "label": "F.09",
                "verts_norm": verts,
                "computed": {"area_sf": 217.0, "perimeter_lf": 62.6},
            },
        ]
        res = main._extract_waterproofing_runs(
            shapes,
            cond_tag_map=cond_tag_map,
            cond_trade_map=cond_trade_map,
        )
        run_ids = [r["shape_id"] for r in res["runs"]]
        excl_ids = [e["shape_id"] for e in res["excluded_metal_roofs"]]
        self.assertEqual(run_ids, ["s_dak", "s_f09"])
        self.assertEqual(excl_ids, ["r1", "r2", "r3"])
        self.assertAlmostEqual(res["runs"][0]["floor_area_m2"], 67.799, places=2)
        self.assertEqual(res["runs"][1]["category"], "wet_room")

    def test_separates_gravel_drainage_cell_from_waterproofing(self):
        verts = [[0.0, 0.0], [0.2, 0.0], [0.2, 0.2], [0.0, 0.2]]
        cond_tag_map = {"c_f12": "F.12", "c_wp": "WP-ROOF"}
        legend = {
            floor_auto._norm("F.12"): {"code": "F.12", "text": "Batu Split + Drainage Cell"},
        }
        shapes = [
            {
                "id": "g1",
                "sheet_id": "A5-005",
                "condition_id": "c_wp",
                "measure_role": "floor_area",
                "label": "Gravel / Drainage Cell (Perimeter Deck)",
                "verts_norm": verts,
                "computed": {"area_sf": 985.544818, "perimeter_lf": 539.337163},
            },
            {
                "id": "g2",
                "sheet_id": "A5-005",
                "condition_id": "c_f12",
                "measure_role": "floor_area",
                "label": "DAK BETON",
                "verts_norm": verts,
                "computed": {"area_sf": 221.533438, "perimeter_lf": 123.133293},
            },
            {
                "id": "w1",
                "sheet_id": "A5-006",
                "condition_id": "c_wp",
                "measure_role": "floor_area",
                "label": "DAK BETON (A5-006 Roof Waterproofing)",
                "verts_norm": verts,
                "computed": {"area_sf": 729.8, "perimeter_lf": 147.96},
            },
        ]
        res = main._extract_waterproofing_runs(shapes, cond_tag_map=cond_tag_map, legend=legend)
        self.assertEqual([r["shape_id"] for r in res["runs"]], ["w1"])
        self.assertEqual([r["shape_id"] for r in res["gravel_drainage_runs"]], ["g1", "g2"])
        self.assertTrue(all(r["category"] == "gravel_drainage_cell" for r in res["gravel_drainage_runs"]))
        self.assertAlmostEqual(res["gravel_drainage_area_m2"], 112.141, places=2)
        self.assertAlmostEqual(res["floor_area_m2"], 67.801, places=2)


class AccentWallGuardTests(unittest.TestCase):
    def test_is_accent_wall_finish_detection(self):
        legend = {
            floor_auto._norm("FN-ST1"): {"code": "FN-ST1", "text": "Natural Stone Cladding Andesit"},
            floor_auto._norm("FN-AC1"): {"code": "FN-AC1", "text": "Decorative Accent Wall Paint"},
            floor_auto._norm("FN-PT1"): {"code": "FN-PT1", "text": "Interior Emulsion Paint White"},
        }
        self.assertTrue(main._is_accent_wall_finish("FN-ST1", legend))
        self.assertTrue(main._is_accent_wall_finish("FN-AC1", legend))
        self.assertTrue(main._is_accent_wall_finish("W.01", {}))
        self.assertFalse(main._is_accent_wall_finish("FN-PT1", legend))


class ExteriorWindowDetectionTests(unittest.TestCase):
    def test_angled_wall_glazing_detected(self):
        # 45-degree chamfered corner wall touching core_bounds edges
        wall = {"x1_m": 0.0, "y1_m": 4.0, "x2_m": 4.0, "y2_m": 0.0, "thickness_m": 0.15}
        core_bounds = (0.0, 12.0, 0.0, 12.0)
        # Pane aligned along the 45-degree wall near its midpoint
        import math
        panes = [(1.0, 3.0, 3.0, 1.0, math.hypot(2.0, -2.0))]
        wins = main._detect_pdf_exterior_windows(wall, core_bounds, panes)
        self.assertEqual(len(wins), 1)
        center_m, win_w, pane_count = wins[0]
        self.assertEqual(pane_count, 1)
        self.assertGreater(win_w, 2.0)
        self.assertAlmostEqual(center_m, math.hypot(2.0, 2.0), places=2)

    def test_multibay_curtain_wall_merges_without_losing_bays(self):
        wall = {"x1_m": 0.0, "y1_m": 0.0, "x2_m": 10.0, "y2_m": 0.0, "thickness_m": 0.20}
        core_bounds = (0.0, 10.0, 0.0, 8.0)
        # 3 adjacent bays separated by 0.25m mullions
        panes = [
            (1.0, 0.0, 2.5, 0.0, 1.5),
            (2.75, 0.0, 4.25, 0.0, 1.5),
            (4.50, 0.0, 6.0, 0.0, 1.5),
        ]
        wins = main._detect_pdf_exterior_windows(wall, core_bounds, panes)
        self.assertEqual(len(wins), 1)
        _, win_w, pane_count = wins[0]
        self.assertEqual(pane_count, 3)
        self.assertGreaterEqual(win_w, 5.0)


class FloorAutoRoleInferenceTests(unittest.TestCase):
    def test_generalized_wall_finish_subtypes_without_erlass_codes(self):
        self.assertEqual(floor_auto.wall_finish_subtype("Interior Emulsion Paint Eggshell White"), "interior_paint")
        self.assertEqual(floor_auto.wall_finish_subtype("Ceramic Wall Tile 30x60 cm Wet Area"), "wet_wall_tile")
        self.assertEqual(floor_auto.wall_finish_subtype("Exterior Weatherproof Acrylic Paint"), "exterior_paint")
        self.assertEqual(floor_auto.wall_finish_subtype("Natural Stone Cladding Feature Wall"), "accent_stone")

        # legend_role should classify from description regardless of arbitrary code
        self.assertEqual(floor_auto.legend_role("MF-10", "", "Interior Emulsion Paint Eggshell White", ""), "paint")
        self.assertEqual(floor_auto.legend_role("MF-20", "", "Exterior Weatherproof Acrylic Paint", ""), "paint")
        self.assertEqual(floor_auto.legend_role("MF-30", "", "Ceramic Wall Tile 30x60 cm Wet Area", ""), "wall_tile")
        self.assertEqual(floor_auto.legend_role("MF-40", "", "Natural Stone Cladding Feature Wall", ""), "wall_tile")


class DoorsWindowsExclusionAndSeriesTests(unittest.TestCase):
    def test_exclude_existing_demo_nic_by_others_remain(self):
        rows = [
            {"mark": "D1", "w_ft": 3.0, "h_ft": 7.0, "ref": "r1", "cells": {"TYPE": "A", "REMARKS": "NEW DOOR"}},
            {"mark": "D2", "w_ft": 3.0, "h_ft": 7.0, "ref": "r2", "cells": {"TYPE": "A", "REMARKS": "EXISTING TO REMAIN"}},
            {"mark": "D3", "w_ft": 3.0, "h_ft": 7.0, "ref": "r3", "cells": {"TYPE": "A", "REMARKS": "EXG FRAME"}},
            {"mark": "D4", "w_ft": 3.0, "h_ft": 7.0, "ref": "r4", "cells": {"TYPE": "A", "REMARKS": "DEMOLITION"}},
            {"mark": "D5", "w_ft": 3.0, "h_ft": 7.0, "ref": "r5", "cells": {"TYPE": "A", "REMARKS": "DEMO"}},
            {"mark": "D6", "w_ft": 3.0, "h_ft": 7.0, "ref": "r6", "cells": {"TYPE": "A", "REMARKS": "NIC"}},
            {"mark": "D7", "w_ft": 3.0, "h_ft": 7.0, "ref": "r7", "cells": {"TYPE": "A", "REMARKS": "BY OTHERS"}},
            {"mark": "D8", "w_ft": 3.0, "h_ft": 7.0, "ref": "r8", "cells": {"TYPE": "A", "REMARKS": "REMAIN"}},
        ]
        grouped = dwt.group_doors(rows)
        self.assertEqual(sum(g["count"] for g in grouped["groups"]), 1)
        self.assertEqual(grouped["groups"][0]["marks"], ["D1"])
        self.assertEqual(set(grouped["existing"]), {"D2", "D3", "D4", "D5", "D6", "D7", "D8"})
        self.assertEqual(len(grouped["excluded"]), 7)

        wrows = [
            {"mark": "W1", "w_ft": 4.0, "h_ft": 5.0, "ref": "w1", "cells": {"QTY": "2", "REMARKS": "NEW"}},
            {"mark": "W2", "w_ft": 4.0, "h_ft": 5.0, "ref": "w2", "cells": {"QTY": "3", "REMARKS": "NIC BY OTHERS"}},
        ]
        wtypes = dwt.group_windows(wrows)
        by_mark = {t["mark"]: t for t in wtypes}
        self.assertFalse(by_mark["W1"]["existing"])
        self.assertTrue(by_mark["W2"]["existing"])
        self.assertIn("excluded_reason", by_mark["W2"])

    def test_generalized_arch_sheet_series(self):
        for sno, title in (
            ("A-101", "FIRST FLOOR PLAN"),
            ("A1-001", "GROUND FLOOR PLAN"),
            ("A2-001", "DENAH LANTAI LG"),
            ("AR-102", "LEVEL 2 PLAN"),
            ("", "DENAH LANTAI 1"),
        ):
            with self.subTest(sno=sno, title=title):
                self.assertTrue(dwt._is_arch_door_plan(sno, title))
        self.assertFalse(dwt._is_arch_door_plan("A2-006", "DENAH ATAP"))
        self.assertFalse(dwt._is_arch_door_plan("S-101", "FOUNDATION PLAN"))
        self.assertEqual(dwt._sheet_floor_key("AR-002", ""), "L1")
        self.assertEqual(dwt._sheet_floor_key("A1-003", ""), "L2")


if __name__ == "__main__":
    unittest.main()
