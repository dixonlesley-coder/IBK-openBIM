"""Unit tests for WorksheetModel multi-trade coercion (fixing canvas Bring-in 409) and overlap_guard accuracy."""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi import HTTPException

import main as backend_main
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


class CanvasMeasureRoleNormalizationTests(unittest.TestCase):
    def test_normalize_shape_measure_roles_coerces_aliases_and_preserves_canonical(self):
        shapes = [
            {"id": "s1", "measure_role": "area"},
            {"id": "s2", "measure_role": "wall"},
            {"id": "s3", "measure_role": "length"},
            {"id": "s4", "measure_role": "ea"},
            {"id": "s5", "measure_role": "deduction"},
            {"id": "s6", "measure_role": "  Floor_Area "},
            {"id": "s7", "measure_role": "floor_area"},
            {"id": "s8", "measure_role": "surface_area"},
            {"id": "s9", "measure_role": "linear"},
            {"id": "s10", "measure_role": "count"},
            {"id": "s11", "measure_role": "deduct"},
            {"id": "s12", "measure_role": "bogus_role"},
        ]
        fixed = backend_main._normalize_shape_measure_roles(shapes)
        self.assertEqual(fixed, 6)
        self.assertEqual(shapes[0]["measure_role"], "floor_area")
        self.assertEqual(shapes[1]["measure_role"], "surface_area")
        self.assertEqual(shapes[2]["measure_role"], "linear")
        self.assertEqual(shapes[3]["measure_role"], "count")
        self.assertEqual(shapes[4]["measure_role"], "deduct")
        self.assertEqual(shapes[5]["measure_role"], "floor_area")
        # Canonical roles untouched
        self.assertEqual(shapes[6]["measure_role"], "floor_area")
        self.assertEqual(shapes[7]["measure_role"], "surface_area")
        self.assertEqual(shapes[8]["measure_role"], "linear")
        self.assertEqual(shapes[9]["measure_role"], "count")
        self.assertEqual(shapes[10]["measure_role"], "deduct")
        # Unknown roles untouched (so validation can reject with 400)
        self.assertEqual(shapes[11]["measure_role"], "bogus_role")

    def test_put_annotations_normalizes_area_alias_and_rejects_bogus_role(self):
        class _FakeRequest:
            def __init__(self, payload: dict):
                self._raw = json.dumps(payload).encode("utf-8")

            async def body(self) -> bytes:
                return self._raw

        captured_bodies = []

        def _fake_save(project_id, body, base_rev, user):
            captured_bodies.append(body)
            return body, 2, 0, 0

        async def _fake_bank_capture(project_id, body, request):
            return 0

        with (
            mock.patch.object(backend_main.store, "is_safe_id", return_value=True),
            mock.patch.object(backend_main.store, "get_project", return_value={"id": "p1"}),
            mock.patch.object(backend_main, "_save_annotations", side_effect=_fake_save),
            mock.patch.object(backend_main, "_bank_capture", side_effect=_fake_bank_capture),
            mock.patch.object(backend_main, "current_user", return_value={"role": "human", "name": "test"}),
        ):
            # Legacy alias "area" is normalized to "floor_area" and accepted
            req_ok = _FakeRequest({
                "base_rev": 1,
                "shapes": [{"id": "sh-1", "measure_role": "area"}],
            })
            res = asyncio.run(backend_main.put_annotations("p1", req_ok))
            self.assertTrue(res["ok"])
            self.assertEqual(len(captured_bodies), 1)
            self.assertEqual(captured_bodies[0]["shapes"][0]["measure_role"], "floor_area")

            # Genuinely unknown role still fails with HTTP 400
            req_bad = _FakeRequest({
                "base_rev": 1,
                "shapes": [{"id": "sh-2", "measure_role": "bogus_role"}],
            })
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(backend_main.put_annotations("p1", req_bad))
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIn("bogus_role", str(ctx.exception.detail))

    def test_save_annotations_normalizes_alias_before_write(self):
        written = {}

        def _fake_write(project_id, body):
            written["body"] = body
            return 2

        cur_doc = {"schema": "test", "project_id": "p1", "sheets": [], "conditions": [], "shapes": [], "rev": 1}
        body = {"sheets": [], "conditions": [], "shapes": [{"id": "sh-1", "measure_role": "area"}]}

        with (
            mock.patch.object(backend_main, "_read_annotations", return_value=cur_doc),
            mock.patch.object(backend_main, "_write_annotations", side_effect=_fake_write),
            mock.patch.object(backend_main.store, "get_project", return_value={"id": "p1"}),
            mock.patch("assisted_walls.document_edit"),
            mock.patch("project_scope.assign_condition_packages"),
            mock.patch("condition_defaults.reconcile"),
            mock.patch("canvas_metrics.recompute"),
        ):
            saved_body, rev, _, _ = backend_main._save_annotations("p1", body, 1, {"role": "human"})
            self.assertEqual(rev, 2)
            self.assertEqual(saved_body["shapes"][0]["measure_role"], "floor_area")
            self.assertEqual(written["body"]["shapes"][0]["measure_role"], "floor_area")


if __name__ == "__main__":
    unittest.main()
