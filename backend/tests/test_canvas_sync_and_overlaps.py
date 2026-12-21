"""Unit tests for WorksheetModel multi-trade coercion (fixing canvas Bring-in 409) and overlap_guard accuracy."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import overlap_guard
from modules.estimator_guide.model import FlooringType, ScopeItem, WorksheetModel


class WorksheetModelCoercionTests(unittest.TestCase):
    def test_scope_item_coerces_non_flooring_trade_strings_to_other(self):
        for raw in ("arch_l1", "concrete_l1", "earthwork", "roof_steel", "guardhouse"):
            item = ScopeItem(id=f"si-{raw}", finish_tag="X", flooring_type=raw)
            self.assertEqual(item.flooring_type, FlooringType.other)
        known = ScopeItem(id="si-cer", finish_tag="F.09", flooring_type="ceramic")
        self.assertEqual(known.flooring_type, FlooringType.ceramic)
        empty = ScopeItem(id="si-none", finish_tag="F.00", flooring_type=None)
        self.assertEqual(empty.flooring_type, FlooringType.unknown)

    def test_worksheet_model_coerces_dict_exclusions(self):
        m = WorksheetModel(
            project_id="test-proj",
            scope_items=[{"id": "si-1", "finish_tag": "W.01", "flooring_type": "arch_lg"}],
            exclusions=[
                {"code": "1.1", "name": "Prelims", "reason": "by owner"},
                "Standard exclusion string",
            ],
        )
        self.assertEqual(m.scope_items[0].flooring_type, FlooringType.other)
        self.assertEqual(len(m.exclusions), 2)
        self.assertIn("1.1", m.exclusions[0])
        self.assertEqual(m.exclusions[1], "Standard exclusion string")


class OverlapGuardAccuracyTests(unittest.TestCase):
    def test_adjacent_room_wall_finish_faces_not_flagged_as_double_count(self):
        conds = [{"id": "c_paint", "finish_tag": "W.14", "trade": "paint"}]
        sheets = {"S1": {"group": "S1", "label": "A6-002", "aspect": 1.4, "ft_per_unit": 100.0}}
        # Two adjacent rooms sharing the wall at x=0.30 (disjoint interiors)
        shapes = [
            {
                "id": "rm_a",
                "sheet_id": "S1",
                "condition_id": "c_paint",
                "measure_role": "surface_area",
                "verts_norm": [[0.10, 0.10], [0.30, 0.10], [0.30, 0.30], [0.10, 0.30]],
                "computed": {"area_sf": 800.0, "perimeter_lf": 80.0},
            },
            {
                "id": "rm_b",
                "sheet_id": "S1",
                "condition_id": "c_paint",
                "measure_role": "surface_area",
                "verts_norm": [[0.30, 0.10], [0.50, 0.10], [0.50, 0.30], [0.30, 0.30]],
                "computed": {"area_sf": 800.0, "perimeter_lf": 80.0},
            },
        ]
        pairs = overlap_guard.find_overlaps(shapes, conds, sheets, metric=True)
        self.assertEqual(pairs, [])

    def test_masonry_90_deg_corner_ignored_but_collinear_overlap_caught_in_m2(self):
        conds = [{"id": "c_aac", "finish_tag": "M-AAC100", "trade": "masonry"}]
        sheets = {"S1": {"group": "S1", "label": "A2-001", "aspect": 1.0, "ft_per_unit": 100.0}}
        # Horizontal wall strip: x in [0.10, 0.50], y in [0.200, 0.205] (40 ft long, 0.5 ft thick)
        w_horiz = {
            "id": "w_h",
            "sheet_id": "S1",
            "condition_id": "c_aac",
            "measure_role": "surface_area",
            "verts_norm": [[0.10, 0.200], [0.50, 0.200], [0.50, 0.205], [0.10, 0.205]],
            "computed": {"area_sf": 400.0, "perimeter_lf": 40.0},
        }
        # Perpendicular wall strip meeting at corner (0.10, 0.20): x in [0.100, 0.105], y in [0.20, 0.50]
        w_perp = {
            "id": "w_p",
            "sheet_id": "S1",
            "condition_id": "c_aac",
            "measure_role": "surface_area",
            "verts_norm": [[0.100, 0.20], [0.105, 0.20], [0.105, 0.50], [0.100, 0.50]],
            "computed": {"area_sf": 300.0, "perimeter_lf": 30.0},
        }
        # 90-degree corner alone must NOT be flagged
        self.assertEqual(overlap_guard.find_overlaps([w_horiz, w_perp], conds, sheets, metric=True), [])

        # Collinear overlapping wall along half of w_horiz: x in [0.20, 0.40], y in [0.200, 0.205] (200 SF = 18.58 m2)
        w_dup = {
            "id": "w_dup",
            "sheet_id": "S1",
            "condition_id": "c_aac",
            "measure_role": "surface_area",
            "verts_norm": [[0.20, 0.200], [0.40, 0.200], [0.40, 0.205], [0.20, 0.205]],
            "computed": {"area_sf": 200.0, "perimeter_lf": 20.0},
        }
        pairs = overlap_guard.find_overlaps([w_horiz, w_dup], conds, sheets, metric=True)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["unit"], "m²")
        # 200 SF * 0.09290304 = 18.58 m² (NOT 200 m²!)
        self.assertAlmostEqual(pairs[0]["quantity"], 18.58, delta=0.5)


if __name__ == "__main__":
    unittest.main()
