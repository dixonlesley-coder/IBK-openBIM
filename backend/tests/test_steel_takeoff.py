import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import steel_takeoff  # noqa: E402
from procedures.trades.structure import STEEL  # noqa: E402


class SteelTakeoffCatalogTests(unittest.TestCase):
    def test_required_catalog_lookups(self):
        wf250 = steel_takeoff.lookup_section("WF 250x125x6x9")
        self.assertIsNotNone(wf250)
        self.assertEqual(wf250["source"], "catalog")
        self.assertAlmostEqual(wf250["kg_per_m"], 29.6, places=2)
        self.assertGreater(wf250["paint_m2_per_m"], 0.9)

        wf300 = steel_takeoff.lookup_section("WF 300x150x6.5x9")
        self.assertIsNotNone(wf300)
        self.assertEqual(wf300["source"], "catalog")
        self.assertAlmostEqual(wf300["kg_per_m"], 36.7, places=2)
        self.assertGreater(wf300["paint_m2_per_m"], 1.1)

        c150 = steel_takeoff.lookup_section("C-150x50x20x2.3")
        self.assertIsNotNone(c150)
        self.assertEqual(c150["source"], "catalog")
        self.assertAlmostEqual(c150["kg_per_m"], 4.51, places=2)

        cnp200 = steel_takeoff.lookup_section("CNP 200x75x20x3.2")
        self.assertIsNotNone(cnp200)
        self.assertEqual(cnp200["source"], "catalog")
        self.assertAlmostEqual(cnp200["kg_per_m"], 9.27, places=2)

        hb = steel_takeoff.lookup_section("H-Beam 200x200x8x12")
        self.assertIsNotNone(hb)
        self.assertEqual(hb["family"], "H_BEAM")
        self.assertAlmostEqual(hb["kg_per_m"], 49.9, places=2)

        hol = steel_takeoff.lookup_section("HOLLOW 100x100x3.2")
        self.assertIsNotNone(hol)
        self.assertEqual(hol["family"], "SHS")
        self.assertAlmostEqual(hol["kg_per_m"], 9.72, places=2)

        ang = steel_takeoff.lookup_section("L50x50x5")
        self.assertIsNotNone(ang)
        self.assertEqual(ang["family"], "ANGLE")
        self.assertAlmostEqual(ang["kg_per_m"], 3.77, places=2)

        rb8 = steel_takeoff.lookup_section("Ø8")
        rb25 = steel_takeoff.lookup_section("Ø25")
        self.assertAlmostEqual(rb8["kg_per_m"], 0.395, places=3)
        self.assertAlmostEqual(rb25["kg_per_m"], 3.85, places=2)

    def test_parametric_fallbacks(self):
        wf = steel_takeoff.lookup_section("WF 220x110x5x8")
        self.assertIsNotNone(wf)
        self.assertEqual(wf["source"], "parametric")
        expected_area = 2 * 110 * 8 + (220 - 16) * 5
        self.assertAlmostEqual(wf["kg_per_m"], expected_area * 0.00785, places=2)

        cnp = steel_takeoff.lookup_section("CNP 180x60x20x2.5")
        self.assertIsNotNone(cnp)
        self.assertEqual(cnp["source"], "parametric")
        self.assertGreater(cnp["kg_per_m"], 4.0)

        hol = steel_takeoff.lookup_section("HOLLOW 90x45x2.5")
        self.assertIsNotNone(hol)
        self.assertEqual(hol["source"], "parametric")
        self.assertEqual(hol["family"], "RHS")
        expected_hol_area = 2 * 2.5 * (90 + 45 - 5)
        self.assertAlmostEqual(hol["kg_per_m"], expected_hol_area * 0.00785, places=2)

        plate = steel_takeoff.lookup_section("PLATE T=12mm")
        self.assertIsNotNone(plate)
        self.assertEqual(plate["family"], "PLATE")
        self.assertAlmostEqual(plate["kg_per_m2"], 7.85 * 12, places=2)

        rb32 = steel_takeoff.lookup_section("Ø32")
        self.assertIsNotNone(rb32)
        self.assertEqual(rb32["source"], "parametric")
        self.assertAlmostEqual(rb32["kg_per_m"], 6.313, places=2)


class SteelScheduleTests(unittest.TestCase):
    def test_schedule_tonnage_and_paint(self):
        members = [
            {"mark": "R1", "section": "WF 250x125x6x9", "length_m": 6.0, "qty": 4},
            {"mark": "G1", "section": "CNP 200x75x20x3.2", "length_m": 5.0, "qty": 10},
            {"mark": "PL1", "section": "PLATE T=10mm", "area_m2": 2.0, "qty": 1},
            {"mark": "BAD", "section": "MYSTERY 999", "length_m": 1.0, "qty": 1},
        ]
        res = steel_takeoff.compute_steel_schedule(members, connection_plate_pct=8.0, waste_pct=5.0)
        self.assertEqual(res["totals"]["member_count"], 3)
        self.assertEqual(res["totals"]["unresolved_count"], 1)
        self.assertTrue(res["totals"]["plate_is_allowance"])
        self.assertEqual(res["totals"]["paint_type"], "zinc_chromate")

        expected_net = (29.6 * 6.0 * 4) + (9.27 * 5.0 * 10) + (78.5 * 2.0 * 1)
        expected_plate = expected_net * 0.08
        expected_waste = (expected_net + expected_plate) * 0.05
        expected_total = expected_net + expected_plate + expected_waste

        self.assertAlmostEqual(res["totals"]["net_kg"], expected_net, places=2)
        self.assertAlmostEqual(res["totals"]["plate_kg"], expected_plate, places=2)
        self.assertAlmostEqual(res["totals"]["waste_kg"], expected_waste, places=2)
        self.assertAlmostEqual(res["totals"]["total_kg"], expected_total, places=2)
        self.assertAlmostEqual(res["totals"]["total_ton"], expected_total / 1000.0, places=3)
        self.assertGreater(res["totals"]["paint_area_m2"], 0.0)


class SteelCalloutAndCompareTests(unittest.TestCase):
    def test_extract_callouts_from_indonesian_notes(self):
        text = (
            "KUDA-KUDA / RAFTER WF 300x150x6.5x9, KOLOM H-Beam 200x200x8x12, "
            "GORDING CNP 200x75x20x3.2 (BOQ: C-150x50x20x2.3), "
            "RANGKA HOLLOW 100x100x3.2, SIKU L50x50x5, PLAT T=12mm, TREKSTANG Ø12, IKATAN ANGIN Ø16."
        )
        callouts = steel_takeoff.extract_steel_callouts_from_text(text)
        sections = [c["section"] for c in callouts]
        self.assertIn("WF 300x150x6.5x9", sections)
        self.assertIn("H 200x200x8x12", sections)
        self.assertIn("CNP 200x75x20x3.2", sections)
        self.assertIn("CNP 150x50x20x2.3", sections)
        self.assertIn("HOLLOW 100x100x3.2", sections)
        self.assertIn("L 50x50x5", sections)
        self.assertIn("PLATE T=12mm", sections)
        self.assertIn("Ø12", sections)
        self.assertIn("Ø16", sections)

    def test_compare_section_specs_mismatch_ratio_and_delta(self):
        cmp_res = steel_takeoff.compare_section_specs(
            {"gording": "CNP 200x75x20x3.2", "rafter": "WF 250x125x6x9", "extra": "Ø12"},
            {"gording": "C-150x50x20x2.3", "rafter": "WF 250x125x6x9", "missing": "HOLLOW 100x100x3.2"},
        )
        self.assertTrue(cmp_res["has_mismatches"])
        self.assertEqual(len(cmp_res["matches"]), 1)
        self.assertEqual(cmp_res["matches"][0]["key"], "rafter")
        self.assertEqual(len(cmp_res["mismatches"]), 1)

        mm = cmp_res["mismatches"][0]
        self.assertEqual(mm["key"], "gording")
        self.assertAlmostEqual(mm["drawing_kg_per_m"], 9.27, places=2)
        self.assertAlmostEqual(mm["boq_kg_per_m"], 4.51, places=2)
        self.assertAlmostEqual(mm["ratio"], 9.27 / 4.51, places=3)
        self.assertAlmostEqual(mm["delta_pct"], ((9.27 - 4.51) / 4.51) * 100.0, places=1)
        self.assertEqual(mm["severity"], "critical")
        self.assertEqual(len(cmp_res["only_in_drawing"]), 1)
        self.assertEqual(len(cmp_res["only_in_boq"]), 1)

    def test_compare_section_specs_list_input(self):
        cmp_res = steel_takeoff.compare_section_specs(
            ["CNP 200x75x20x3.2"],
            ["C-150x50x20x2.3"],
        )
        self.assertTrue(cmp_res["has_mismatches"])
        self.assertEqual(cmp_res["mismatches"][0]["key"], "cnp")


class SteelTradeSpecTests(unittest.TestCase):
    def test_steel_tradespec_indonesian_keywords(self):
        import re
        pat = re.compile(STEEL.code_words, re.I)
        for kw in (
            "WF", "CNP", "GORDING", "RAFTER", "KUDA-KUDA",
            "RANGKA ATAP", "IKATAN ANGIN", "TREKSTANG", "HOLLOW", "BAJA",
        ):
            self.assertIsNotNone(pat.search(kw), f"STEEL.code_words missed {kw!r}")
        self.assertIn("waste", STEEL.quantity)


if __name__ == "__main__":
    unittest.main()
