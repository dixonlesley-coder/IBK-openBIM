"""Unit tests covering architectural AI Takeoff fixes:
1. Dotted Indonesian floor codes (F.03..F.12) & SHX finish legend fallback
2. Indonesian floor/wall material classification
3. Metric door width labels & Indonesian door/window tags/headers
4. Roofing outbuilding filter & Indonesian slope/spandek cues
5. MCP run_takeoff models_ok & strict_sheets multi-sheet preservation
6. MCP tool timeout bumps
7. ai_takeoff_api._trade_sheets resolved sheet labels
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import agent_tools
import ai_takeoff_api
import door_swings
import doors_windows_takeoff as dwt
import floor_auto
import floor_model_check as fmc
import roof_takeoff
from procedures.engine import sheet_ok
from procedures.measure import model_sheets
from procedures.trades import REGISTRY
from project_record import sheets as pr_sheets


class FloorCodeAndLegendTests(unittest.TestCase):
    def test_dotted_indonesian_floor_codes(self):
        for good in ("F.03", "F.05", "F.06", "F.07", "F.08", "F.09", "F.10", "F.11", "F-F1", "CPT-01", "LVT1"):
            with self.subTest(good=good):
                self.assertRegex(good, fmc.FLOOR_CODE)
        for bad in ("FTS-4", "TS-1", "TR-2", "FRP-1", "F.1234", "LOBBY", "GUDANG"):
            with self.subTest(bad=bad):
                self.assertNotRegex(bad, fmc.FLOOR_CODE)

    def test_wall_code_regex(self):
        for good in ("W.01", "W.14", "W15", "W-17", "WT-1", "PT-2"):
            with self.subTest(good=good):
                self.assertRegex(good, fmc.WALL_CODE)

    def test_inline_floor_codes_on_finish_plan_without_searchable_legend(self):
        from shapely.geometry import box
        words = [{"text": "F.07", "bbox": [0.2, 0.2, 0.22, 0.22]}]
        tags = [{"tag": "101", "x": 0.25, "y": 0.25}]
        rooms = {"r1": box(0.1, 0.1, 0.4, 0.4)}
        # Default (not finish plan): rejected because F.07 is not outside any room
        self.assertEqual(fmc.inline_floor_codes(words, tags, rooms, {}), {})
        # Explicit finish plan with SHX legend (no outside codes): accepted
        got = fmc.inline_floor_codes(words, tags, rooms, {}, on_finish_plan=True)
        self.assertEqual(got["101"]["floor"], "F.07")

    def test_parse_indonesian_floor_legend_shx_sequential(self):
        words = [
            {"text": "NOTASI", "bbox": [0.86, 0.02, 0.88, 0.03]},
            {"text": "FINISHING", "bbox": [0.881, 0.02, 0.90, 0.03]},
            {"text": "LANTAI", "bbox": [0.901, 0.02, 0.915, 0.03]},
            {"text": "KODE", "bbox": [0.865, 0.035, 0.875, 0.042]},
            {"text": "MATERIAL", "bbox": [0.91, 0.035, 0.93, 0.042]},
            {"text": "Paving Block", "bbox": [0.88, 0.045, 0.90, 0.052]},
            {"text": "Batu Koral Sikat Putih", "bbox": [0.88, 0.060, 0.92, 0.067]},
            {"text": "START POINT", "bbox": [0.88, 0.080, 0.90, 0.087]},
        ]
        leg = fmc.parse_indonesian_floor_legend(words)
        self.assertEqual(leg.get("F.01"), "Paving Block")
        self.assertEqual(leg.get("F.02"), "Batu Koral Sikat Putih")
        self.assertNotIn("F.03", leg)


class IndonesianMaterialsTests(unittest.TestCase):
    def test_flooring_type_indonesian(self):
        self.assertEqual(floor_auto.flooring_type("F.06", "Ceramics Tile 60x60 cm"), "ceramic")
        self.assertEqual(floor_auto.flooring_type("F.07", "Homogenous Tile 60x60 cm"), "porcelain")
        self.assertEqual(floor_auto.flooring_type("F.08", "Parket Kayu Jati"), "hardwood")
        self.assertEqual(floor_auto.flooring_type("F.11", "Floor Hardener, Density = 3kg/m2"), "sealed_concrete")
        self.assertEqual(floor_auto.flooring_type("F.01", "Paving Block"), "stone")

    def test_legend_role_indonesian_walls(self):
        self.assertEqual(floor_auto.legend_role("W14", "", "Cat Dinding Dalam White", ""), "paint")
        self.assertEqual(floor_auto.legend_role("W16", "", "Dinding Ceramics Tile 30x60", ""), "wall_tile")
        self.assertEqual(floor_auto.legend_role("W01", "", "Andesit Bakar", ""), "wall_tile")


class DoorsWindowsIndonesianTests(unittest.TestCase):
    def test_door_tag_and_metric_width(self):
        for tag in ("P1", "P-2", "PA-1", "PB-1", "PS-1", "PJ-1", "D3", "101B"):
            self.assertRegex(tag, door_swings.DOOR_TAG)
        self.assertEqual(door_swings.width_label(36, 1, units="imperial"), "3'-0\"")
        self.assertEqual(door_swings.width_label(36, 1, units="metric"), "900mm")
        self.assertEqual(door_swings.width_label(36, 2, units="metric"), "PR 900mm")

    def test_window_tag_indonesian(self):
        for tag in ("J1", "J-2", "JA-1", "BV1", "TR1", "TR2", "PJ1", "W3", "SF 7"):
            self.assertRegex(tag, dwt.WINDOW_TAG)

    def test_group_plan_doors_metric(self):
        res = dwt.group_plan_doors([{"width_in": 36, "leaves": 1, "tag": "P1", "kind": "swing"}], units="metric")
        self.assertEqual(res["groups"][0]["size"], "900mm")


class RoofingAndScopeTests(unittest.TestCase):
    def test_outbuildings_excluded_from_roofing(self):
        def sh(no, title):
            return {
                "key": f"ar.pdf#{no}",
                "facts": {
                    "number": no, "discipline": "architectural",
                    "sheet_type": pr_sheets.sheet_type("", title),
                    "title": title, "view_titles": [title], "levels": [],
                },
            }
        self.assertTrue(sheet_ok(REGISTRY["roofing"], sh("A2-006", "DENAH RENCANA ATAP"))[0])
        self.assertFalse(sheet_ok(REGISTRY["roofing"], sh("A9-101", "DENAH ATAP POS JAGA"))[0])
        self.assertFalse(sheet_ok(REGISTRY["roofing"], sh("A9-102", "DENAH ATAP KANTIN"))[0])
        self.assertFalse(sheet_ok(REGISTRY["roofing"], sh("A9-103", "DENAH ATAP RUANG UTILITAS"))[0])

    def test_read_slopes_indonesian_spandek_and_degrees(self):
        fake_page = MagicMock()
        orig = roof_takeoff._lines
        try:
            roof_takeoff._lines = lambda _p: [
                ((0, 0, 10, 10), "ATAP SPANDEK GALVALUME KEMIRINGAN 15°"),
                ((0, 20, 10, 30), "NOK ATAP"),
            ]
            sl = roof_takeoff.read_slopes(fake_page)
            self.assertTrue(sl["pitched"])
            deg_entry = next(x for x in sl["pitched"] if x.get("degrees") == 15.0)
            self.assertAlmostEqual(deg_entry["rise_in_12"], 3.22, places=1)
        finally:
            roof_takeoff._lines = orig

    def test_trade_sheets_uses_resolved_label(self):
        rec = MagicMock()
        rec.sheets.return_value = [{
            "key": "ar.pdf#48",
            "facts": {"number": "", "discipline": "architectural", "sheet_type": "plans",
                      "title": "DENAH PENEMPATAN KUSEN LANTAI LG", "view_titles": ["DENAH PENEMPATAN KUSEN LANTAI LG"],
                      "levels": ["B1"]},
        }]
        rec.sheet_label.return_value = "A8-001 — DENAH PENEMPATAN KUSEN LANTAI LG (number from the drawing index)"
        out = ai_takeoff_api._trade_sheets(REGISTRY["doors_windows"], rec)
        self.assertEqual(out[0]["label"], "A8-001")


class McpSchemaAndMeasureTests(unittest.TestCase):
    def test_run_takeoff_has_models_ok_and_timeouts_raised(self):
        rt = agent_tools.BY_NAME["run_takeoff"]
        self.assertIn("models_ok", rt["input_schema"]["properties"])
        self.assertGreaterEqual(agent_tools.BY_NAME["floor_takeoff"]["timeout"], 300.0)
        self.assertGreaterEqual(agent_tools.BY_NAME["doors_windows_takeoff"]["timeout"], 240.0)
        self.assertGreaterEqual(agent_tools.BY_NAME["confirm_printed_scales"]["timeout"], 120.0)

    def test_model_sheets_preserves_multi_sheet_when_strict(self):
        run = MagicMock()
        run.sheets = ["a.pdf#1", "a.pdf#2", "a.pdf#3"]
        run.asked = ["a.pdf#1", "a.pdf#2", "a.pdf#3"]
        run.options = {"strict_sheets": True}
        self.assertEqual(model_sheets(run), ["a.pdf#1", "a.pdf#2", "a.pdf#3"])
        run.options = {"strict_sheets": False}
        self.assertEqual(model_sheets(run), ["a.pdf#1"])

    def test_stacked_two_line_sheet_number(self):
        import local_plan_indexer as lpi

        # Real-world pattern from 260722_SEB_DED_AR.pdf#48
        items = [
            ("DENAH", 0.127, 0.836, 0.160, 0.848),
            ("A8", 0.293, 0.841, 0.297, 0.848),
            ("001", 0.291, 0.858, 0.298, 0.865),
        ]
        sno, box = lpi._detect_sheet_number(None, items, [])
        self.assertEqual(sno, "A8-001")
        self.assertIsNotNone(box)

        # Guard: far-apart or LT-prefixed stacked tokens are not joined
        bad_items = [
            ("LT1", 0.293, 0.841, 0.297, 0.848),
            ("001", 0.291, 0.858, 0.298, 0.865),
            ("A8", 0.100, 0.200, 0.110, 0.210),
            ("002", 0.100, 0.220, 0.110, 0.230),
        ]
        sno2, _ = lpi._detect_sheet_number(None, bad_items, [])
        self.assertIsNone(sno2)

    def test_bim_arch_filters(self):
        import bim_levels
        import bim_builder

        # Indonesian outbuildings are excluded from main building BIM levels & walls
        for title in ("POS JAGA", "KANTIN SEKOLAH", "GAPURA UTAMA", "LAPANGAN UPACARA"):
            self.assertTrue(bim_levels._is_auxiliary_sheet({"title": title, "file": "ar.pdf"}), title)
            self.assertTrue(bim_builder._is_auxiliary_sheet({"title": title, "file": "ar.pdf"}), title)

        # Ceiling/tile/roof/door-placement sheets excluded from vector wall extraction
        for title in (
            "DENAH PLAFOND LANTAI 1",
            "DENAH FINISHING LANTAI LG",
            "DENAH ATAP",
            "DENAH PENEMPATAN KUSEN LANTAI 1",
        ):
            self.assertIsNotNone(bim_builder._NON_WALL_ARCH_PLAN_RE.search(title), title)

        # Primary floor plans are NOT excluded
        self.assertIsNone(bim_builder._NON_WALL_ARCH_PLAN_RE.search("DENAH LANTAI 1"))
        self.assertIsNotNone(bim_builder._PRIMARY_ARCH_FLOOR_PLAN_RE.search("A2-001 DENAH LANTAI 1"))

    def test_elevation_callout_not_sheet_number(self):
        import local_plan_indexer as lpi
        from project_record import sheets as sheetmeta

        for bad in ("ELV-2.740", "ELV-4.400", "ELV-0.41", "ELV-2.810", "ELV+3.50", "FFL-0.05"):
            self.assertEqual(sheetmeta.parse_number(bad), {}, bad)
            self.assertFalse(lpi._is_valid_sheet_no_token(bad), bad)

        for good in ("ELV-01", "ELV-101", "A8-001", "STR-01-04"):
            self.assertTrue(bool(sheetmeta.parse_number(good)), good)
            self.assertTrue(lpi._is_valid_sheet_no_token(good), good)

    def test_bim_stray_wall_filters(self):
        import bim_levels
        import bim_builder

        for sno in ("STR-01-04", "STR-01-06"):
            self.assertIsNotNone(bim_builder._STRUCT_SHEET_RE.search(sno), sno)

        for title in ("BLOK PLAN", "BLOCK PLAN"):
            self.assertTrue(bim_levels._is_auxiliary_sheet({"title": title, "file": "ar.pdf"}), title)
            self.assertTrue(bim_builder._is_auxiliary_sheet({"title": title, "file": "ar.pdf"}), title)

        for title in ("DENAH FURNITURE (LG)", "DENAH FURNITURE LANTAI 1", "A5-004 DENAH LANTAI MEZZANIN", "A9-005"):
            self.assertIsNotNone(bim_builder._NON_WALL_ARCH_PLAN_RE.search(title), title)

        # Explicit architectural sheet number (e.g. A2-005 DENAH R. MEP) is kept despite "MEP" in title
        import re
        self.assertTrue(bool(re.match(r"^(?:A|AR)[-._\s]?\d", "A2-005", re.I)))
        self.assertFalse(bool(re.match(r"^(?:A|AR)[-._\s]?\d", "M-101", re.I)))

    def test_format_floor_decision_room_units(self):
        import main

        self.assertEqual(main._format_floor_decision_room("F.05", 255.0, metric=False), "F.05 (255 SF)")
        self.assertEqual(main._format_floor_decision_room("F.05", 255.0, metric=True), "F.05 (23.7 m²)")
        self.assertEqual(main._format_floor_decision_room("F.06", 1154.0, metric=True), "F.06 (107 m²)")

    def test_clear_stale_floor_questions_selective(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        import questions_api

        q_stale_match = SimpleNamespace(
            id="q1", status="open", reviewed=False, choice="",
            title="Floor finish for F.05 (255 SF): not given on the plans",
            relates_to={"sheet_id": "ar.pdf#35"}, citations=[], options=[],
        )
        q_stale_via_opt = SimpleNamespace(
            id="q2", status="open", reviewed=False, choice="",
            title="Floor finish for untagged (49 SF): not given on the plans",
            relates_to={}, citations=[],
            options=[SimpleNamespace(citations=[SimpleNamespace(sheet_id="ar.pdf#35")])],
        )
        q_other_sheet = SimpleNamespace(
            id="q3", status="open", reviewed=False, choice="",
            title="Floor finish for F.06 (500 SF): not given on the plans",
            relates_to={"sheet_id": "ar.pdf#36"}, citations=[], options=[],
        )
        q_reviewed = SimpleNamespace(
            id="q4", status="open", reviewed=True, choice="",
            title="Floor finish for F.07 (200 SF): not given on the plans",
            relates_to={"sheet_id": "ar.pdf#35"}, citations=[], options=[],
        )
        q_decided = SimpleNamespace(
            id="q5", status="decided", reviewed=False, choice="A",
            title="Floor finish for F.08 (300 SF): not given on the plans",
            relates_to={"sheet_id": "ar.pdf#35"}, citations=[], options=[],
        )
        q_non_floor = SimpleNamespace(
            id="q6", status="open", reviewed=False, choice="",
            title="Grout for the tile — product selection unresolved",
            relates_to={"sheet_id": "ar.pdf#35"}, citations=[], options=[],
        )
        fake_model = SimpleNamespace(
            questions=[q_stale_match, q_stale_via_opt, q_other_sheet, q_reviewed, q_decided, q_non_floor]
        )
        rec_mock = MagicMock()
        with patch("modules.estimator_guide.pipeline.load_model", return_value=fake_model), \
             patch("modules.estimator_guide.pipeline.record_and_project", rec_mock), \
             patch("questions_api.current_user", return_value={"name": "tester", "role": "estimator"}), \
             patch("questions_api.actor_fields", return_value={"by": "tester", "role": "estimator"}):
            removed = questions_api.clear_stale_floor_questions("demo-proj", "ar.pdf#35", MagicMock())
        self.assertEqual(removed, 2)
        sent_records = rec_mock.call_args.args[1]
        self.assertEqual(sent_records, [
            {"target": "question_delete", "id": "q1"},
            {"target": "question_delete", "id": "q2"},
        ])


if __name__ == "__main__":
    unittest.main(verbosity=2)
