"""Unit tests for upgraded AI Vision prompts and sheet-kind prompt routing."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import auto_scale
import detail_finishes
import local_plan_indexer
import rebar_details


class VisionPromptsTests(unittest.TestCase):
    def test_local_plan_indexer_prompt_schema_and_rules(self) -> None:
        prompt = local_plan_indexer._VISION_INDEX_PROMPT
        self.assertIsInstance(prompt, str)
        self.assertTrue(prompt.strip())

        required_keys = (
            '"sheet_no"',
            '"sheet_title"',
            '"sheet_kind"',
            '"floor_name"',
            '"elevation_m"',
            '"ceiling_height_m"',
            '"level_markers"',
            '"grid_bubbles"',
            '"scale"',
            '"scale_where"',
            '"is_not_to_scale"',
            '"scale_views"',
            '"tables"',
            '"rooms"',
            '"legends"',
        )
        for key in required_keys:
            self.assertIn(key, prompt, f"Missing schema key {key}")

        for phrase in (
            "ONLY primary building storey levels",
            "bordes",
            "drop slabs",
            "beam soffits",
            "pile cutoffs",
            "parapet copings",
            "Ruang Utilitas",
            "Pos Satpam",
            "Pagar",
            "ONLY circled structural column grid axis bubbles",
        ):
            self.assertIn(phrase, prompt, f"Missing guidance phrase: {phrase}")

    def test_vision_index_prompt_for_sheet_focus_blocks(self) -> None:
        base = local_plan_indexer._VISION_INDEX_PROMPT
        self.assertEqual(local_plan_indexer._vision_index_prompt_for_sheet(""), base)
        self.assertEqual(local_plan_indexer._vision_index_prompt_for_sheet("cover_sheet.pdf"), base)

        sec = local_plan_indexer._vision_index_prompt_for_sheet("A-201_POTONGAN_A-A.pdf")
        self.assertTrue(sec.startswith(base))
        self.assertIn("SECTION / ELEVATION", sec)
        self.assertIn("level_markers", sec[len(base):])

        rebar = local_plan_indexer._vision_index_prompt_for_sheet("S-01_Detail_Kolom.pdf#3")
        self.assertTrue(rebar.startswith(base))
        self.assertIn("REBAR / STRUCTURAL SCHEDULE", rebar)

        framing = local_plan_indexer._vision_index_prompt_for_sheet("S-102 DENAH BALOK LANTAI 2")
        self.assertTrue(framing.startswith(base))
        self.assertIn("STRUCTURAL FRAMING PLAN", framing)

        arch = local_plan_indexer._vision_index_prompt_for_sheet("A-101_FLOOR_PLAN_L1.pdf")
        self.assertTrue(arch.startswith(base))
        self.assertIn("ARCHITECTURAL PLAN", arch)

    def test_rebar_extract_prompt_schema_and_rules(self) -> None:
        prompt = rebar_details._REBAR_EXTRACT_PROMPT
        self.assertIsInstance(prompt, str)
        self.assertTrue(prompt.strip())

        required_keys = (
            '"members"',
            '"code"',
            '"type"',
            '"name"',
            '"concrete_grade"',
            '"width_mm"',
            '"depth_mm"',
            '"length_mm"',
            '"thickness_mm"',
            '"height_m"',
            '"legs_x"',
            '"legs_y"',
            '"main_bars"',
            '"stirrups_end"',
            '"stirrups_mid"',
            '"top_support"',
            '"top_mid"',
            '"bot_support"',
            '"bot_mid"',
            '"side_bars"',
            '"bot_x"',
            '"bot_y"',
            '"top_x"',
            '"top_y"',
            '"bbox"',
            '"notes"',
        )
        for key in required_keys:
            self.assertIn(key, prompt, f"Missing schema key {key}")

        for phrase in (
            "BJTD",
            "wiremesh",
            "M8-150",
            "double-layer",
            "TUMPUAN",
            "LAPANGAN",
            "ATAS",
            "BAWAH",
            "SENGKANG",
            "BEGEL",
            "PINGGANG",
            "K1-LG",
            "K1-1",
            "K1-2",
            "K1-M",
            "KP",
            "Tangga",
            "Kanopi",
            "Pagar",
            "GWT/STP",
            "Sirip Fasad",
        ):
            self.assertIn(phrase, prompt, f"Missing guidance phrase: {phrase}")

    def test_auto_scale_prompt_schema_and_rules(self) -> None:
        prompt = auto_scale._VISION_SCALE_PROMPT
        self.assertIsInstance(prompt, str)
        self.assertTrue(prompt.strip())

        for key in ('"scale"', '"scale_where"', '"is_not_to_scale"', '"scale_views"'):
            self.assertIn(key, prompt, f"Missing schema key {key}")

        for phrase in (
            "AS NOTED",
            "SESUAI GAMBAR",
            "TERLAMPIR",
            "detail callout scales",
            "key-plan mini-scales",
            "slope/gradient ratios",
        ):
            self.assertIn(phrase, prompt, f"Missing guidance phrase: {phrase}")

    def test_detail_finishes_prompt_schema_and_rules(self) -> None:
        prompt = detail_finishes._DETAIL_FINISHES_PROMPT
        self.assertIsInstance(prompt, str)
        self.assertTrue(prompt.strip())

        for key in (
            '"materials"',
            '"assignments"',
            '"code"',
            '"category"',
            '"surface"',
            '"unit"',
            '"thickness_mm"',
            '"wall_bands"',
            '"waterproofing_code"',
            '"confidence"',
        ):
            self.assertIn(key, prompt, f"Missing schema key {key}")

        for phrase in (
            "structural rebar tags",
            "structural grid bubbles",
            "elevation markers",
            "preserve exact printed units",
            "revision tables",
        ):
            self.assertIn(phrase, prompt, f"Missing guidance phrase: {phrase}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
