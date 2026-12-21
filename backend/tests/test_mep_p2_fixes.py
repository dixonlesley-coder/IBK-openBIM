"""Unit tests for MEP P2 takeoff math, circuits OCR/spatial dedup, and trade specs."""
from __future__ import annotations

import math
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import mep_takeoff_math as mmath
from procedures import circuits
from procedures.trades import electrical, fire, mechanical, plumbing


class TestDuctMath(unittest.TestCase):
    def test_parse_duct_size_metric_and_imperial(self):
        r1 = mmath.parse_duct_size("600x300")
        self.assertIsNotNone(r1)
        self.assertEqual(r1["shape"], "rectangular")
        self.assertAlmostEqual(r1["width_m"], 0.6, places=4)
        self.assertAlmostEqual(r1["height_m"], 0.3, places=4)
        self.assertEqual(r1["unit"], "mm")

        r2 = mmath.parse_duct_size("600x300mm")
        self.assertEqual(r2["width_mm"], 600.0)
        self.assertEqual(r2["height_mm"], 300.0)

        r3 = mmath.parse_duct_size('24"x12"')
        self.assertIsNotNone(r3)
        self.assertEqual(r3["shape"], "rectangular")
        self.assertEqual(r3["unit"], "in")
        self.assertAlmostEqual(r3["width_m"], 24 * 0.0254, places=4)
        self.assertAlmostEqual(r3["height_m"], 12 * 0.0254, places=4)

        r4 = mmath.parse_duct_size("Ø300")
        self.assertIsNotNone(r4)
        self.assertEqual(r4["shape"], "round")
        self.assertAlmostEqual(r4["diameter_m"], 0.3, places=4)
        self.assertEqual(r4["unit"], "mm")

        r5 = mmath.parse_duct_size('12"Ø')
        self.assertIsNotNone(r5)
        self.assertEqual(r5["shape"], "round")
        self.assertEqual(r5["unit"], "in")
        self.assertAlmostEqual(r5["diameter_m"], 12 * 0.0254, places=4)

        r6 = mmath.parse_duct_size("200x100", metric=True)
        self.assertEqual(r6["unit"], "mm")
        self.assertAlmostEqual(r6["width_m"], 0.2, places=4)

        self.assertIsNone(mmath.parse_duct_size(""))
        self.assertIsNone(mmath.parse_duct_size("not a duct"))
        self.assertIsNone(mmath.parse_duct_size("0x300"))

    def test_duct_sheet_metal_rectangular_and_round(self):
        # 600x300mm duct, 10m long -> perimeter 1.8m, area 18 m2
        rect = mmath.duct_sheet_metal("600x300mm", 10.0)
        self.assertAlmostEqual(rect["perimeter_m"], 1.8, places=4)
        self.assertAlmostEqual(rect["surface_area_m2"], 18.0, places=4)
        self.assertAlmostEqual(rect["surface_area_sf"], 18.0 * mmath.M2_TO_SF, places=2)
        # 600mm = 23.62 in -> SMACNA 24 ga (1.156 lb/sf)
        self.assertEqual(rect["smacna_gauge"], 24)
        self.assertGreater(rect["weight_lbs"], 0.0)
        self.assertAlmostEqual(rect["weight_kg"], rect["weight_lbs"] / mmath.KG_TO_LBS, places=3)

        # Ø300mm duct, 5m long -> perimeter pi * 0.3, area 1.5*pi m2
        rnd = mmath.duct_sheet_metal("Ø300", 5.0)
        self.assertAlmostEqual(rnd["perimeter_m"], math.pi * 0.3, places=4)
        self.assertAlmostEqual(rnd["surface_area_m2"], math.pi * 0.3 * 5.0, places=4)
        # 300mm = 11.81 in -> SMACNA round 24 ga (<=14")
        self.assertEqual(rnd["smacna_gauge"], 24)
        self.assertGreater(rnd["weight_kg"], 0.0)

        # Passing parsed dict matches string call
        parsed = mmath.parse_duct_size('24"x12"')
        from_dict = mmath.duct_sheet_metal(parsed, 4.0)
        from_str = mmath.duct_sheet_metal('24"x12"', 4.0)
        self.assertEqual(from_dict, from_str)

        with self.assertRaises(ValueError):
            mmath.duct_sheet_metal("invalid", 5.0)


class TestRiserAndHomerunMath(unittest.TestCase):
    def test_estimate_riser_lengths(self):
        levels = {"LG": 0.0, "L1": 4.0, "L2": 7.5, "L3": 11.0}
        res = mmath.estimate_riser_lengths(["L3", "LG", "L1", "MISSING"], levels)
        self.assertTrue(res["routed_estimate"])
        self.assertAlmostEqual(res["total_m"], 11.0, places=4)
        self.assertAlmostEqual(res["total_lf"], 11.0 * mmath.M_TO_FT, places=2)
        self.assertEqual(res["missing_levels"], ["MISSING"])
        self.assertEqual(len(res["segments"]), 2)
        self.assertAlmostEqual(res["segments"][0]["length_m"], 4.0, places=4)
        self.assertAlmostEqual(res["segments"][1]["length_m"], 7.0, places=4)

        # Dict stops with stubs and list-format levels
        lvl_list = [{"name": "L1", "elevation_m": 0.0}, {"name": "L2", "elevation_m": 3.6}]
        res2 = mmath.estimate_riser_lengths(
            [{"level": "L1", "stub_m": 1.0}, {"level": "L2", "stub_m": 0.5}],
            lvl_list,
        )
        self.assertAlmostEqual(res2["vertical_span_m"], 3.6, places=4)
        self.assertAlmostEqual(res2["extra_stub_m"], 1.5, places=4)
        self.assertAlmostEqual(res2["total_m"], 5.1, places=4)

    def test_estimate_homerun_lengths(self):
        res = mmath.estimate_homerun_lengths(
            (0.1, 0.2),
            [{"circuit": "A-1", "at": [0.4, 0.6]}, (0.2, 0.2)],
            scale_m_per_norm=10.0,
            vertical_drop_m=2.5,
        )
        self.assertTrue(res["routed_estimate"])
        self.assertEqual(len(res["runs"]), 2)
        # Run 1: (|0.3| + |0.4|) * 10 = 7.0m horiz + 2.5m drop = 9.5m
        self.assertAlmostEqual(res["runs"][0]["horizontal_m"], 7.0, places=4)
        self.assertAlmostEqual(res["runs"][0]["total_m"], 9.5, places=4)
        self.assertTrue(res["runs"][0]["routed_estimate"])
        # Run 2: (|0.1| + 0) * 10 = 1.0m horiz + 2.5m drop = 3.5m
        self.assertAlmostEqual(res["runs"][1]["horizontal_m"], 1.0, places=4)
        self.assertAlmostEqual(res["runs"][1]["total_m"], 3.5, places=4)
        self.assertAlmostEqual(res["total_m"], 13.0, places=4)
        self.assertAlmostEqual(res["total_lf"], 13.0 * mmath.M_TO_FT, places=2)

        # Anisotropic sheet scale (sx, sy)
        res_xy = mmath.estimate_homerun_lengths((0.0, 0.0), [(0.5, 0.5)], (20.0, 10.0), vertical_drop_m=2.0)
        self.assertAlmostEqual(res_xy["runs"][0]["horizontal_m"], 15.0, places=4)
        self.assertAlmostEqual(res_xy["runs"][0]["total_m"], 17.0, places=4)


class TestCircuitsFixes(unittest.TestCase):
    def test_homeruns_spatial_dedup(self):
        lines = [
            # Two A-12 tags within 0.02 norm -> collapse to 1
            ("A-12", [0.100, 0.100, 0.110, 0.110]),
            ("A-12", [0.105, 0.105, 0.115, 0.115]),
            # Identical A-12 tag far away (> 0.02 norm) -> keep as separate run
            ("A-12", [0.700, 0.700, 0.710, 0.710]),
            # Distinct circuit B-4
            ("B-4", [0.300, 0.400, 0.310, 0.410]),
        ]
        runs = circuits.homeruns(lines)
        by_circuit = [r["circuit"] for r in runs]
        self.assertEqual(by_circuit, ["A-12", "A-12", "B-4"])
        self.assertAlmostEqual(runs[0]["at"][0], 0.105, places=3)
        self.assertAlmostEqual(runs[1]["at"][0], 0.705, places=3)

    def test_sheet_lines_ocr_fallback_when_empty(self):
        class FakeRect:
            width = 100.0
            height = 100.0

            def __init__(self, bbox=None):
                self.x0, self.y0, self.x1, self.y1 = bbox or (0, 0, 100, 100)

            def __mul__(self, other):
                return self

        class FakePage:
            rotation_matrix = None

        class FakeDoc:
            def __getitem__(self, idx):
                return FakePage()

            def close(self):
                pass

        fake_pdfdoc = types.SimpleNamespace(
            open_pdf=lambda path: FakeDoc(),
            page_rect=lambda pg: FakeRect(),
            line_texts=lambda pg: [],  # simulate SHX empty text layer
            Rect=FakeRect,
        )
        fake_sys = types.SimpleNamespace(_source=lambda pid, sid: ("dummy.pdf", 0, None))

        fallback_calls = []

        def fake_ocr(pid, sid):
            fallback_calls.append((pid, sid))
            return [{"text": "A-12", "bbox_norm": [0.2, 0.3, 0.25, 0.32]}]

        with mock.patch.dict(sys.modules, {"pdfdoc": fake_pdfdoc, "systems_api": fake_sys}):
            got = circuits.sheet_lines("proj-1", "E-101", ocr_fallback=fake_ocr)

        self.assertEqual(fallback_calls, [("proj-1", "E-101")])
        self.assertEqual(got, [("A-12", [0.2, 0.3, 0.25, 0.32])])

    def test_sheet_lines_skips_ocr_when_vector_text_exists(self):
        class FakeRect:
            width = 100.0
            height = 100.0

            def __init__(self, bbox=None):
                self.x0, self.y0, self.x1, self.y1 = bbox or (0, 0, 100, 100)

            def __mul__(self, other):
                return self

        class FakePage:
            rotation_matrix = None

        class FakeDoc:
            def __getitem__(self, idx):
                return FakePage()

            def close(self):
                pass

        fake_pdfdoc = types.SimpleNamespace(
            open_pdf=lambda path: FakeDoc(),
            page_rect=lambda pg: FakeRect(),
            line_texts=lambda pg: [({"bbox": (10, 20, 30, 40)}, "B-7")],
            Rect=FakeRect,
        )
        fake_sys = types.SimpleNamespace(_source=lambda pid, sid: ("dummy.pdf", 0, None))

        called = False

        def fake_ocr(pid, sid):
            nonlocal called
            called = True
            return []

        with mock.patch.dict(sys.modules, {"pdfdoc": fake_pdfdoc, "systems_api": fake_sys}):
            got = circuits.sheet_lines("proj-1", "E-101", ocr_fallback=fake_ocr)

        self.assertFalse(called)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "B-7")


class TestTradeSpecs(unittest.TestCase):
    def test_all_specs_valid(self):
        for mod in (electrical, plumbing, mechanical, fire):
            for spec in mod.SPECS:
                spec.check()

    def test_plumbing_spec_fixes(self):
        spec = plumbing.PLUMBING_PIPING
        self.assertEqual(spec.params.get("min_unknown_ft"), 20.0)
        self.assertTrue(spec.params.get("pipe_systems"))
        aliases = set(spec.params.get("pipe_system_aliases") or ())
        for sys_name in ("PW", "DCW", "DHW", "RW", "VENT", "AIR BERSIH", "AIR KOTOR", "AIR BEKAS"):
            self.assertIn(sys_name, aliases)
            self.assertIsNotNone(re.search(spec.code_words, sys_name, re.I), f"code_words missed {sys_name}")

    def test_fire_spec_pipe_systems(self):
        spec = fire.FIRE_SPRINKLER
        self.assertTrue(spec.params.get("pipe_systems"))
        aliases = set(spec.params.get("pipe_system_aliases") or ())
        for sys_name in ("FP", "SP", "SPK", "SPRINKLER", "HYDRANT"):
            self.assertIn(sys_name, aliases)
            self.assertIsNotNone(re.search(spec.code_words, sys_name, re.I), f"code_words missed {sys_name}")

    def test_mechanical_spec_sheet_metal_flags(self):
        spec = mechanical.HVAC_DUCT_PIPE
        self.assertTrue(spec.params.get("duct_sheet_metal"))
        self.assertTrue(spec.params.get("sheet_metal_area"))
        self.assertTrue(spec.params.get("sheet_metal_weight"))
        self.assertTrue(spec.params.get("smacna_gauge"))

    def test_electrical_spec_circuits(self):
        self.assertTrue(electrical.ELECTRICAL.params.get("circuits"))


if __name__ == "__main__":
    unittest.main()
