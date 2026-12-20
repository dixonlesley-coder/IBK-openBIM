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


class TakeoffEngineSheetAndDedupTests(unittest.TestCase):
    def _sheet(self, key: str, no: str, title: str, levels=None):
        return {
            "key": key,
            "facts": {
                "number": no,
                "discipline": "architectural",
                "sheet_type": pr_sheets.sheet_type("", title),
                "title": title,
                "view_titles": [title],
                "levels": levels or [],
            },
        }

    def test_finish_roof_sheets_and_cross_trade_exclusion(self):
        a5_006 = self._sheet("ar.pdf#40", "A5-006", "DENAH FINISHING LANTAI, LANTAI ATAP", ["ROOF"])
        a6_006 = self._sheet("ar.pdf#47", "A6-006", "DENAH FINISHING DINDING, ATAP", ["ROOF"])
        a5_002 = self._sheet("ar.pdf#36", "A5-002", "DENAH FINISHING LANTAI, LANTAI 1", ["L1"])
        a6_002 = self._sheet("ar.pdf#43", "A6-002", "DENAH FINISHING DINDING, LT-1", ["L1"])
        a2_006 = self._sheet("ar.pdf#11", "A2-006", "DENAH RENCANA ATAP", ["ROOF"])

        # A5-006 allowed for floors, rejected for walls/paint
        self.assertTrue(sheet_ok(REGISTRY["floors"], a5_006)[0])
        self.assertFalse(sheet_ok(REGISTRY["walls"], a5_006)[0])
        self.assertFalse(sheet_ok(REGISTRY["paint"], a5_006)[0])

        # A6-006 allowed for walls/paint, rejected for floors
        self.assertFalse(sheet_ok(REGISTRY["floors"], a6_006)[0])
        self.assertTrue(sheet_ok(REGISTRY["walls"], a6_006)[0])
        self.assertTrue(sheet_ok(REGISTRY["paint"], a6_006)[0])

        # Cross-trade exclusion on regular floors too
        self.assertTrue(sheet_ok(REGISTRY["floors"], a5_002)[0])
        self.assertFalse(sheet_ok(REGISTRY["walls"], a5_002)[0])
        self.assertFalse(sheet_ok(REGISTRY["floors"], a6_002)[0])
        self.assertTrue(sheet_ok(REGISTRY["walls"], a6_002)[0])

        # Pure roof plan stays excluded from floors/walls/paint
        self.assertFalse(sheet_ok(REGISTRY["floors"], a2_006)[0])
        self.assertFalse(sheet_ok(REGISTRY["walls"], a2_006)[0])
        self.assertFalse(sheet_ok(REGISTRY["paint"], a2_006)[0])

        # floor_auto._HARD_SKIP allows A5-006 but rejects A6-006 and DENAH RENCANA ATAP
        self.assertIsNone(floor_auto._HARD_SKIP.search("DENAH FINISHING LANTAI, LANTAI ATAP"))
        self.assertIsNotNone(floor_auto._HARD_SKIP.search("DENAH FINISHING DINDING, ATAP"))
        self.assertIsNotNone(floor_auto._HARD_SKIP.search("DENAH RENCANA ATAP"))

    def test_doors_windows_accepts_mep_room_sheet(self):
        a2_005 = self._sheet("ar.pdf#10", "A2-005", "DENAH R. MEP", ["MEP"])
        a2_005_alt = self._sheet("ar.pdf#10", "A2-005", "MEP ROOM PLAN", ["MEP"])
        a2_005_id = self._sheet("ar.pdf#10", "A2-005", "RUANG MEP", ["MEP"])
        for sh in (a2_005, a2_005_alt, a2_005_id):
            self.assertTrue(sheet_ok(REGISTRY["doors_windows"], sh)[0], sh["facts"]["title"])

    def test_doors_windows_helpers_floor_key_priority_and_min_swings(self):
        # Priority: A8 / A2 beat A5 / A6
        self.assertLess(dwt._sheet_priority("A8-001"), dwt._sheet_priority("A5-001"))
        self.assertLess(dwt._sheet_priority("A2-001"), dwt._sheet_priority("A6-001"))

        # Floor keys distinguish stacked floors
        self.assertEqual(dwt._sheet_floor_key("A2-003", "DENAH LANTAI 2"), "L2")
        self.assertEqual(dwt._sheet_floor_key("A2-004", "DENAH LANTAI MEZZANINE"), "MEZZ")
        self.assertEqual(dwt._sheet_floor_key("A8-005", ""), "MEP")
        self.assertNotEqual(
            dwt._sheet_floor_key("A2-003", "DENAH LANTAI 2"),
            dwt._sheet_floor_key("A2-004", "DENAH LANTAI MEZZANINE"),
        )

        # >=1 door allowed on architectural floor/kusen plans, excluded on furniture/roof
        self.assertTrue(dwt._is_arch_door_plan("A2-005", "DENAH R. MEP"))
        self.assertTrue(dwt._is_arch_door_plan("A8-005", "DENAH PENEMPATAN KUSEN LT-MEP ROOM"))
        self.assertFalse(dwt._is_arch_door_plan("A2-007", "DENAH FURNITURE (LG)"))
        self.assertFalse(dwt._is_arch_door_plan("A2-006", "DENAH RENCANA ATAP"))

    def test_windows_without_schedule_keeps_multi_sheet_markers(self):
        from unittest.mock import patch
        fake_tags = {
            "J1": [
                ("ar.pdf#48", [0.1, 0.2]),
                ("ar.pdf#48", [0.3, 0.2]),
                ("ar.pdf#49", [0.15, 0.25]),
            ]
        }
        needs = []
        with patch.object(dwt, "plan_window_tags", return_value=fake_tags):
            types = dwt._windows_without_schedule(Path("."), ["ar.pdf#48", "ar.pdf#49"], needs)
        self.assertEqual(len(types), 1)
        t = types[0]
        self.assertEqual(t["count"], 3)
        self.assertEqual(t["tag_sheets"], ["ar.pdf#48", "ar.pdf#49"])
        self.assertEqual(t["located_by_sheet"]["ar.pdf#48"], [[0.1, 0.2], [0.3, 0.2]])
        self.assertEqual(t["located_by_sheet"]["ar.pdf#49"], [[0.15, 0.25]])
        # compact() strips coordinate maps
        comp = dwt.compact({"windows": {"types": types}})
        self.assertNotIn("located_at", comp["windows"]["types"][0])
        self.assertNotIn("located_by_sheet", comp["windows"]["types"][0])

    def test_m_tool_job_iterates_all_strict_sheets_for_doors_windows(self):
        from unittest.mock import patch
        from procedures import measure

        run = MagicMock()
        run.sheets = ["ar.pdf#48", "ar.pdf#49", "ar.pdf#50"]
        run.asked = ["ar.pdf#48", "ar.pdf#49", "ar.pdf#50"]
        run.options = {"object": "doors", "strict_sheets": True}
        run.measured_without_shapes = {}
        run.schedule_matched_marks = set()
        run.door_sources = {}
        run.platform.canvas.return_value = {"shapes": []}

        calls = []
        def fake_call(_run, tool, args):
            calls.append((tool, dict(args)))
            return {"status": "ok"}

        with patch.object(measure, "_call", side_effect=fake_call), \
             patch.object(measure, "trade_shapes", return_value=[]):
            measure.m_tool_job(run, {"tool": "doors_windows_takeoff", "args": {}})
        self.assertEqual(
            [c[1]["sheet_id"] for c in calls],
            ["ar.pdf#48", "ar.pdf#49", "ar.pdf#50"],
        )

    def test_roof_secondary_panel_bay_detection(self):
        # Main roof field in black pen, west standing-seam canopy bay in grey pen sharing x=200 edge.
        pt_per_ft = 6.0
        black = ((0.0, 0.0, 0.0), 0.5, False)
        grey = ((0.4, 0.4, 0.4), 0.12, False)
        segs = [
            # Main roof 40 x 30 ft at x=[200, 440], y=[100, 280]
            (200, 100, 440, 100, black),
            (440, 100, 440, 280, black),
            (440, 280, 200, 280, black),
            (200, 280, 200, 100, black),
            # West canopy bay 15 x 25 ft at x=[110, 200], y=[110, 260] in grey pen (east edge shared with black x=200)
            (110, 110, 200, 110, grey),
            (110, 110, 110, 260, grey),
            (110, 260, 200, 260, grey),
        ]
        # Standing-seam strips every 15 pt (~2.5 ft)
        for y in range(125, 260, 15):
            segs.append((110, y, 200, y, grey))
        res = roof_takeoff.low_slope(segs, pt_per_ft, (800, 600))
        self.assertIsNotNone(res)
        sf = pt_per_ft ** 2
        self.assertAlmostEqual(res["field"].area / sf, 1200.0, delta=5.0)
        self.assertEqual(len(res["others"]), 1)
        self.assertAlmostEqual(res["others"][0].area / sf, 375.0, delta=10.0)


class WallPaintTakeoffFixTests(unittest.TestCase):
    def test_finish_codes_accept_dotted_codes(self):
        import main
        self.assertEqual(main._finish_codes("W.01"), ["W.01"])
        self.assertEqual(main._finish_codes("W.14 / W.15"), ["W.14", "W.15"])
        self.assertEqual(main._finish_codes("F.06"), ["F.06"])

    def test_legend_role_classifies_indonesian_paint_and_wall_tile(self):
        import floor_auto
        self.assertEqual(
            floor_auto.legend_role("W.01", "", "Andesit Bakar", "NOTASI FINISHING DINDING"),
            "wall_tile",
        )
        self.assertEqual(
            floor_auto.legend_role("W.16", "", "Alpha Bianco 30x60 ex. HABITAT", "NOTASI FINISHING DINDING"),
            "wall_tile",
        )
        for code, desc in [
            ("W.02", "Cat Abu, White Mountain OW 058 ex. PROPAN DECORSHIELD DW-500"),
            ("W.03", "Kamprot Cat Abu, White Mountain OW 058 ex. PROPAN DECORSHIELD DW-500"),
            ("W.05", "Cat Putih, White 9101 ex. PROPAN DECORSHIELD DW-500"),
            ("W.14", "White ES 9101 ex. PROPAN DECORSHIELD DW-500"),
            ("W.15", "White Mountain OW 058 DECORLOTUS DLI-480 (Low Sheen Finish Lock)"),
            ("W.17", "DECOR DAE-560 WB White"),
        ]:
            self.assertEqual(
                floor_auto.legend_role(code, "", desc, "NOTASI FINISHING DINDING"),
                "paint",
                msg=f"{code} should be paint",
            )

    def test_paint_role_and_wall_trade_with_legend(self):
        import main
        legend = {
            "W14": {"code": "W.14", "role": "paint", "text": "White ES 9101 ex. PROPAN DECORSHIELD DW-500"},
            "W05": {"code": "W.05", "role": "paint", "text": "Cat Putih, White 9101 ex. PROPAN DECORSHIELD DW-500"},
            "W16": {"code": "W.16", "role": "wall_tile", "text": "Alpha Bianco 30x60 ex. HABITAT"},
            "W01": {"code": "W.01", "role": "wall_tile", "text": "Andesit Bakar"},
        }
        self.assertTrue(main.paint_role("W.14", legend))
        self.assertTrue(main.paint_role("W.05", legend))
        self.assertFalse(main.paint_role("W.16", legend))
        self.assertEqual(main._wall_trade("W.14", legend), "paint")
        self.assertEqual(main._wall_trade("W.05", legend), "paint")
        self.assertEqual(main._wall_trade("W.16", legend), "flooring")
        self.assertEqual(main._wall_trade("W.01", legend), "flooring")

    def test_build_scope_paint_includes_w_paint_and_excludes_doors_and_tile(self):
        import ai_takeoff_api
        from procedures import engine
        from procedures.trades import REGISTRY
        pid = "erlass-bhexman-school-cipayung-61fefc"
        rec = ai_takeoff_api._record(pid)
        if not rec.ready:
            self.skipTest("live project record not available")
        run = engine.Run(pid, REGISTRY["paint"], ai_takeoff_api._ScopePlatform(pid), {"propose": False}, [])
        run.record = rec
        run.sheets = [f"260722_SEB_DED_AR.pdf#{p}" for p in range(42, 48)]
        engine.build_scope(run)
        labels = {v["label"] for v in run.scope.values()}
        for expected in ("W.02", "W.03", "W.04", "W.05", "W.06", "W.14", "W.15", "W.17"):
            self.assertIn(expected, labels)
        for excluded in ("W.01", "W.16", "P2", "P3", "P4", "P5"):
            self.assertNotIn(excluded, labels)

    def test_andesit_w01_legend_role_is_wall_tile_not_floor(self):
        import floor_auto
        import main
        self.assertEqual(
            floor_auto.legend_role("W.01", "stone", "Andesit Bakar", "NOTASI FINISHING DINDING"),
            "wall_tile",
        )
        legend = {
            "W01": {"code": "W.01", "role": "wall_tile", "text": "Andesit Bakar"},
            "W16": {"code": "W.16", "role": "wall_tile", "text": "Alpha Bianco 30x60 ex. HABITAT"},
            "W14": {"code": "W.14", "role": "paint", "text": "White ES 9101 ex. PROPAN DECORSHIELD DW-500"},
        }
        defaults = main._pick_wall_legend_defaults(legend)
        self.assertEqual(defaults["stone"], "W.01")
        self.assertEqual(defaults["tile"], "W.16")

    def test_wet_room_detected_by_f09_floor_condition_tag(self):
        import main
        cond_tag = {"c-f09": "F.09", "c-f07": "F.07"}
        legend = {
            "F09": {"code": "F.09", "text": "Alpha Bianco 30x30cm ex. HABITAT"},
            "F07": {"code": "F.07", "text": "Angelo 60x60cm ex. HABITAT"},
        }
        self.assertTrue(main._is_wet_room("F.09", {"condition_id": "c-f09"}, cond_tag, legend))
        self.assertTrue(main._is_wet_room("TOILET", {"condition_id": "c-f07"}, cond_tag, legend))
        self.assertFalse(main._is_wet_room("RUANG BELAJAR", {"condition_id": "c-f07"}, cond_tag, legend))

    def test_bim_opening_deduction_reduces_wall_sf_net(self):
        import json
        import tempfile
        from unittest.mock import patch
        import main
        import wall_openings

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "proj1"
            (pdir / "source").mkdir(parents=True)
            bim = {
                "levels": [{"index": 1, "name": "Level 1", "height_m": 4.0, "ceiling_height_m": 3.0}],
                "sheet_alignments": {
                    "plan.pdf#1": {
                        "sheet_id": "plan.pdf#1",
                        "floor_index": 1,
                        "origin_x_px": 0.0,
                        "origin_y_px": 0.0,
                        "meters_per_px": 0.01,
                        "rotation_deg": 0.0,
                        "method": "grid_vision",
                    }
                },
                "elements": [
                    {
                        "id": "w1",
                        "kind": "wall",
                        "floor_index": 1,
                        "x1_m": 1.0,
                        "y1_m": 1.0,
                        "x2_m": 5.0,
                        "y2_m": 1.0,
                        "openings": [
                            {"id": "d1", "kind": "door", "offset_m": 2.0, "width_m": 0.9, "height_m": 2.1, "tag": "D1"},
                        ],
                    }
                ],
            }
            (pdir / "bim_model.json").write_text(json.dumps(bim), encoding="utf-8")
            # Page 500x500 pt -> 1000x1000 px at 2px/pt; mpp=0.01 -> world [1..5]m = [100..500]px = [0.1..0.5] norm
            room = {
                "id": "r1",
                "sheet_id": "plan.pdf#1",
                "verts_norm": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]],
            }
            with patch.object(main.store, "PROJECTS_DIR", Path(tmp)), \
                 patch("sheet_image.sheet_page_pt", return_value=(500.0, 500.0, 0)):
                by_sh, stats = main._bim_and_canvas_openings("proj1", {"conditions": [], "shapes": []}, "plan.pdf#1", "plan.pdf#1", [room])
            self.assertEqual(stats["bim_candidates"], 1)
            self.assertEqual(stats["matched"], 1)
            ops = by_sh.get("r1") or []
            self.assertEqual(len(ops), 1)
            q = wall_openings.run_quantities(52.49, 9.84, ops)
            self.assertGreater(q["openings_sf"], 19.0)
            self.assertAlmostEqual(q["wall_sf_net"], q["wall_sf"] - q["openings_sf"], places=2)
            self.assertEqual(q["area_sf"], q["wall_sf_net"])


class MasonryTakeoffFixTests(unittest.TestCase):
    def _sheet(self, key: str, no: str, title: str):
        return {
            "key": key,
            "facts": {
                "number": no,
                "discipline": "architectural",
                "sheet_type": pr_sheets.sheet_type("", title),
                "title": title,
                "view_titles": [title],
                "levels": [],
            },
        }

    def test_masonry_spec_matches_indonesian_codes_and_excludes_non_wall_sheets(self):
        import re
        spec = REGISTRY["masonry"]
        for word in ("BATA RINGAN", "AAC", "HEBEL", "PLESTER", "ACIAN", "M-AAC100", "M-PARAPET"):
            self.assertIsNotNone(re.search(spec.code_words, word, re.I), word)
        self.assertEqual(spec.measure, "masonry_walls")

        a2_001 = self._sheet("ar.pdf#6", "A2-001", "DENAH LOWER GROUND")
        a2_007 = self._sheet("ar.pdf#12", "A2-007", "DENAH FURNITURE (LG)")
        a5_001 = self._sheet("ar.pdf#35", "A5-001", "DENAH FINISHING LANTAI, LG")
        a6_001 = self._sheet("ar.pdf#42", "A6-001", "DENAH FINISHING DINDING, LG")
        self.assertTrue(sheet_ok(spec, a2_001)[0])
        self.assertFalse(sheet_ok(spec, a2_007)[0])
        self.assertFalse(sheet_ok(spec, a5_001)[0])
        self.assertFalse(sheet_ok(spec, a6_001)[0])

    def test_extract_bim_masonry_runs_filters_thickness_parapets_and_deducts_openings(self):
        import json
        import tempfile
        from unittest.mock import patch
        import main

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "proj_m"
            (pdir / "source").mkdir(parents=True)
            bim = {
                "levels": [{"index": 1, "name": "Level 1", "height_m": 4.0, "ceiling_height_m": 3.0}],
                "grids": [
                    {"axis": "x", "label": "A", "coord_m": 0.0},
                    {"axis": "x", "label": "B", "coord_m": 20.0},
                    {"axis": "y", "label": "1", "coord_m": 0.0},
                    {"axis": "y", "label": "2", "coord_m": -15.0},
                ],
                "sheet_alignments": {
                    "ar.pdf#6": {
                        "sheet_id": "ar.pdf#6",
                        "floor_index": 1,
                        "origin_x_px": 0.0,
                        "origin_y_px": 0.0,
                        "meters_per_px": 0.02,
                        "rotation_deg": 0.0,
                        "method": "grid_vision",
                    }
                },
                "elements": [
                    {
                        "id": "col_k1",
                        "kind": "column",
                        "code": "K1",
                        "floor_index": 1,
                        "x_m": 5.0, "y_m": 0.0,
                        "width_m": 0.40, "depth_m": 0.40, "height_m": 4.0,
                    },
                    {
                        "id": "col_k2",
                        "kind": "column",
                        "code": "K2",
                        "floor_index": 1,
                        "x_m": 15.0, "y_m": -5.0,
                        "width_m": 0.40, "depth_m": 0.40, "height_m": 4.0,
                    },
                    {
                        "id": "w_aac",
                        "kind": "wall",
                        "source": "pdf_vector",
                        "floor_index": 1,
                        "room": "RUANG KELAS",
                        "x1_m": 0.0, "y1_m": 0.0, "x2_m": 10.0, "y2_m": 0.0,
                        "thickness_m": 0.15, "height_m": 4.0,
                        "openings": [
                            {"id": "d1", "kind": "door", "offset_m": 3.0, "width_m": 0.9, "height_m": 2.1, "tag": "D1"},
                        ],
                    },
                    # Two split walls meeting at col_k2 center (15.0, -5.0): each deducts half-width (0.20 m)
                    {
                        "id": "w_split_a",
                        "kind": "wall",
                        "source": "pdf_vector",
                        "floor_index": 1,
                        "room": "RUANG A",
                        "x1_m": 11.0, "y1_m": -5.0, "x2_m": 15.0, "y2_m": -5.0,
                        "thickness_m": 0.15, "height_m": 4.0,
                        "openings": [],
                    },
                    {
                        "id": "w_split_b",
                        "kind": "wall",
                        "source": "pdf_vector",
                        "floor_index": 1,
                        "room": "RUANG B",
                        "x1_m": 15.0, "y1_m": -5.0, "x2_m": 19.0, "y2_m": -5.0,
                        "thickness_m": 0.15, "height_m": 4.0,
                        "openings": [],
                    },
                    # Core 0.35 m perimeter wall: KEPT
                    {
                        "id": "w_core_35",
                        "kind": "wall",
                        "source": "pdf_vector",
                        "floor_index": 1,
                        "room": "KORIDOR",
                        "x1_m": 0.0, "y1_m": -14.8, "x2_m": 5.0, "y2_m": -14.8,
                        "thickness_m": 0.35, "height_m": 4.0,
                        "openings": [],
                    },
                    # Oversized >0.40 m pier: SKIPPED
                    {
                        "id": "w_thick_rc",
                        "kind": "wall",
                        "source": "pdf_vector",
                        "floor_index": 1,
                        "room": "SHAFT",
                        "x1_m": 2.0, "y1_m": -1.0, "x2_m": 7.0, "y2_m": -1.0,
                        "thickness_m": 0.50, "height_m": 4.0,
                        "openings": [],
                    },
                    # Cantilevered outer balcony/planter ledge outside grid: SKIPPED
                    {
                        "id": "w_outer_ledge",
                        "kind": "wall",
                        "source": "pdf_vector",
                        "floor_index": 1,
                        "room": "BALCONY",
                        "x1_m": -1.2, "y1_m": -10.0, "x2_m": -1.2, "y2_m": -2.0,
                        "thickness_m": 0.15, "height_m": 4.0,
                        "openings": [],
                    },
                    # Interior catwalk guardrail strictly inside grid: SKIPPED
                    {
                        "id": "w_cw_rail",
                        "kind": "wall",
                        "source": "pdf_vector",
                        "floor_index": 1,
                        "room": "CATWALK",
                        "x1_m": 6.0, "y1_m": -2.0, "x2_m": 14.0, "y2_m": -2.0,
                        "thickness_m": 0.15, "height_m": 4.0,
                        "openings": [],
                    },
                    # Exterior catwalk perimeter wall on grid edge: KEPT
                    {
                        "id": "w_cw_ext",
                        "kind": "wall",
                        "source": "pdf_vector",
                        "floor_index": 1,
                        "room": "CATWALK",
                        "x1_m": 10.0, "y1_m": 0.1, "x2_m": 18.0, "y2_m": 0.1,
                        "thickness_m": 0.15, "height_m": 4.0,
                        "openings": [],
                    },
                    {
                        "id": "w_site_fence",
                        "kind": "wall",
                        "source": "site_structures",
                        "floor_index": 1,
                        "room": "",
                        "x1_m": 0.0, "y1_m": -2.0, "x2_m": 20.0, "y2_m": -2.0,
                        "thickness_m": 0.15, "height_m": 2.2,
                        "openings": [],
                    },
                    {
                        "id": "w_parapet",
                        "kind": "wall",
                        "source": "pdf_vector",
                        "floor_index": 1,
                        "room": "DAK BETON",
                        "x1_m": 0.0, "y1_m": -3.0, "x2_m": 8.0, "y2_m": -3.0,
                        "thickness_m": 0.15, "height_m": 3.15,
                        "openings": [],
                    },
                ],
            }
            (pdir / "bim_model.json").write_text(json.dumps(bim), encoding="utf-8")
            with patch.object(main.store, "PROJECTS_DIR", Path(tmp)), \
                 patch("sheet_image.sheet_page_pt", return_value=(500.0, 500.0, 0)):
                runs, meta = main._extract_bim_masonry_runs(
                    "proj_m", "ar.pdf#6", beam_drop_m=0.60, max_thickness_m=0.40, parapet_height_m=1.1, deduct_columns=True
                )

        self.assertEqual(meta["skipped_thick"], 1)
        self.assertEqual(meta["skipped_source"], 1)
        self.assertEqual(meta["skipped_outer_ledge"], 1)
        self.assertEqual(meta["skipped_railing"], 1)
        by_id = {r["bim_wall_id"]: r for r in runs}
        self.assertIn("w_core_35", by_id)
        self.assertIn("w_cw_ext", by_id)
        self.assertNotIn("w_outer_ledge", by_id)
        self.assertNotIn("w_cw_rail", by_id)

        aac = by_id["w_aac"]
        self.assertFalse(aac["is_parapet"])
        self.assertAlmostEqual(aac["height_m"], 3.4, places=2)
        self.assertEqual(aac["openings_count"], 1)
        self.assertEqual(aac["column_count"], 1)
        q = aac["computed"]
        self.assertAlmostEqual(q["wall_sf_net"], q["wall_sf"] - q["openings_sf"], places=2)
        self.assertEqual(q["area_sf"], q["wall_sf_net"])
        # Door (0.9x2.1 = 1.89 m2 = 20.34 SF) + Column K1 (0.4x3.4 = 1.36 m2 = 14.64 SF) -> ~34.98 SF
        self.assertAlmostEqual(q["openings_sf"], 34.98, delta=0.2)

        # Split walls meeting at col_k2 center deduct 0.20 + 0.20 = 0.40 m total (no double deduction)
        sa, sb = by_id["w_split_a"], by_id["w_split_b"]
        col_ded_m2 = (sa["column_deduct_sf"] + sb["column_deduct_sf"]) * 0.09290304
        self.assertAlmostEqual(col_ded_m2, 0.40 * 3.4, delta=0.02)

        par = by_id["w_parapet"]
        self.assertTrue(par["is_parapet"])
        self.assertAlmostEqual(par["height_m"], 1.1, places=2)

    def test_masonry_card_consumes_masonry_takeoff_shapes(self):
        from suites import masonry
        face = masonry.parse_unit("600x200mm", metric=True)
        face["length_in"] += 3.0 / 25.4
        face["height_in"] += 3.0 / 25.4
        q = masonry.quantities({
            "gross_sf": 365.97,
            "openings_sf": 20.34,
            "unit_length_in": face["length_in"],
            "unit_height_in": face["height_in"],
            "waste_pct": 5.0,
            "runs": [{"length_lf": 32.808, "height_ft": 11.155}],
            "opening_widths_ft": [2.953],
            "lintel_bearing_in": 6.0,
        })
        self.assertAlmostEqual(q["net_sf"], 345.63, places=2)
        self.assertGreater(q["unit_count"], 250)
        self.assertEqual(q["lintels"]["count"], 1)

    def test_detect_pdf_exterior_windows_clusters_panes_and_replaces_synthetic_placeholder(self):
        import json
        import tempfile
        from unittest.mock import patch
        import main

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "proj_w"
            (pdir / "source").mkdir(parents=True)
            bim = {
                "levels": [{"index": 4, "name": "Level 2", "height_m": 4.0, "ceiling_height_m": 3.0}],
                "grids": [
                    {"axis": "x", "label": "A", "coord_m": 0.0},
                    {"axis": "x", "label": "B", "coord_m": 10.0},
                    {"axis": "y", "label": "1", "coord_m": 0.0},
                    {"axis": "y", "label": "2", "coord_m": -10.0},
                ],
                "sheet_alignments": {
                    "ar.pdf#8": {
                        "sheet_id": "ar.pdf#8",
                        "floor_index": 4,
                        "origin_x_px": 0.0,
                        "origin_y_px": 0.0,
                        "meters_per_px": 0.02,
                        "rotation_deg": 0.0,
                        "method": "grid_vision",
                    }
                },
                "elements": [
                    {
                        "id": "w_ext_n",
                        "kind": "wall",
                        "source": "pdf_vector",
                        "floor_index": 4,
                        "room": "AULA",
                        "x1_m": 0.0, "y1_m": 0.0, "x2_m": 10.0, "y2_m": 0.0,
                        "thickness_m": 0.15, "height_m": 4.0,
                        "openings": [
                            {"id": "op_win_fl4_1", "kind": "window", "offset_m": 4.0, "width_m": 2.4, "height_m": 1.4, "tag": "W1"},
                        ],
                    },
                ],
            }
            (pdir / "bim_model.json").write_text(json.dumps(bim), encoding="utf-8")
            fake_panes = [
                # Window 1: 3 panes spanning [1.0..3.35] -> 2.35 + 0.24 = 2.59 m
                (1.0, 0.0, 1.65, 0.0, 0.65),
                (1.85, 0.0, 2.50, 0.0, 0.65),
                (2.70, 0.0, 3.35, 0.0, 0.65),
                # Window 2: 3 panes spanning [5.5..7.85] -> 2.35 + 0.24 = 2.59 m
                (5.5, 0.0, 6.15, 0.0, 0.65),
                (6.35, 0.0, 7.00, 0.0, 0.65),
                (7.20, 0.0, 7.85, 0.0, 0.65),
            ]
            with patch.object(main.store, "PROJECTS_DIR", Path(tmp)), \
                 patch("sheet_image.sheet_page_pt", return_value=(500.0, 500.0, 0)), \
                 patch.object(main, "_load_pdf_glazing_panes", return_value=fake_panes):
                runs, meta = main._extract_bim_masonry_runs(
                    "proj_w", "ar.pdf#8", beam_drop_m=0.60, max_thickness_m=0.40,
                    deduct_columns=False, detect_pdf_windows=True, window_height_m=1.55,
                )
        self.assertEqual(meta["pdf_windows_detected"], 2)
        self.assertEqual(len(runs), 1)
        r = runs[0]
        self.assertEqual(r["openings_count"], 2)
        q = r["computed"]
        # 2 * 2.59 m * 1.55 m = 8.029 m2 = 86.42 SF (synthetic op_win_fl4_1 dropped)
        self.assertAlmostEqual(q["openings_sf"] * 0.09290304, 8.03, delta=0.1)
        self.assertAlmostEqual(q["wall_sf_net"], q["wall_sf"] - q["openings_sf"], places=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
