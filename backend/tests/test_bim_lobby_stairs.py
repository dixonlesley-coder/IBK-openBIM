"""Unit tests for Lobby Stairs, Split-Level Slabs, Corner/Edge Cutout Subtraction, and False Stair-Wall Filtering."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import bim_builder
import bim_model


def _make_split_level_school_bim() -> dict:
    """Synthetic split-level school BIM matching Erlass geometry & levels."""
    x_coords = [("A", 0.0), ("B", 8.0), ("C", 12.0), ("D", 20.0), ("E", 28.0), ("F", 36.0), ("G", 40.0), ("H", 44.0)]
    y_coords = [("4", -15.0), ("3", -9.0), ("2", -6.0), ("1", 0.0)]
    grids = [
        {"id": f"gx_{lbl}", "label": lbl, "axis": "x", "coord_m": x, "min_m": -15.0, "max_m": 0.0}
        for lbl, x in x_coords
    ] + [
        {"id": f"gy_{lbl}", "label": lbl, "axis": "y", "coord_m": y, "min_m": 0.0, "max_m": 44.0}
        for lbl, y in y_coords
    ]
    levels = [
        {"index": 0, "name": "Upper Ground", "elevation_m": -3.65, "height_m": 0.86},
        {"index": 1, "name": "Semi Basement", "elevation_m": -2.79, "height_m": 2.79},
        {"index": 2, "name": "LOBBY", "elevation_m": 0.0, "height_m": 1.21},
        {"index": 3, "name": "Level 1", "elevation_m": 1.21, "height_m": 4.0},
        {"index": 4, "name": "Level 2", "elevation_m": 5.21, "height_m": 4.0},
        {"index": 5, "name": "Mezzanine", "elevation_m": 9.21, "height_m": 4.0},
        {"index": 6, "name": "MEP Floor", "elevation_m": 13.21, "height_m": 3.15},
        {"index": 7, "name": "Roof", "elevation_m": 16.36, "height_m": 3.15},
    ]
    rooms = [
        # Narrow sunken single-flight stair: fl=0 (-3.65) -> fl=1 (-2.79)
        {
            "name": "TANGGA",
            "floor_index": 1,
            "polygon_m": [[4.43, -8.99], [7.92, -8.99], [7.92, -7.56], [4.43, -7.56]],
            "source_sheet": "A2-001",
        },
        # Split-level LOBBY room (tagged on fl=3 plan but belongs to LOBBY ±0.00 partial level fl=2)
        {
            "name": "LOBBY",
            "floor_index": 3,
            "polygon_m": [[0.04, -14.99], [8.04, -14.99], [8.04, -11.69], [0.04, -11.69]],
            "source_sheet": "A2-002",
        },
        # Wide single-flight amphitheater stair: LOBBY fl=2 (0.00) -> Level 1 fl=3 (+1.21)
        {
            "name": "TANGGA / AMPHI",
            "floor_index": 3,
            "polygon_m": [[0.04, -11.69], [8.04, -11.69], [8.04, -9.91], [0.04, -9.91]],
            "source_sheet": "A2-002",
        },
        # Main vertical stair core tagged only on fl=3 and fl=5 (untagged on fl=4, fl=1, fl=6)
        {
            "name": "STAIR",
            "floor_index": 3,
            "polygon_m": [[7.82, -5.18], [11.85, -5.18], [11.85, 0.03], [7.82, 0.03]],
            "source_sheet": "A2-002",
        },
        {
            "name": "TANGGA",
            "floor_index": 5,
            "polygon_m": [[8.08, -4.92], [11.92, -4.92], [11.92, -0.06], [8.08, -0.06]],
            "source_sheet": "A2-004",
        },
    ]
    return {
        "schema": bim_model.SCHEMA_VERSION,
        "project_id": "test-split-school",
        "rev": 1,
        "levels": levels,
        "ground_index": 2,
        "grids": grids,
        "sheet_alignments": {},
        "elements": [],
        "rooms": rooms,
    }


def _signed_area(poly: list[list[float]]) -> float:
    n = len(poly)
    s = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


class BimLobbyStairsAndSplitLevelTests(unittest.TestCase):
    def test_1_wide_amphitheater_split_level_stair(self):
        bim = _make_split_level_school_bim()
        stairs = bim_builder._build_stair_elements("test-split-school", bim, [])
        amphi = [s for s in stairs if "amphi" in str(s.get("name") or "").lower()]
        self.assertEqual(len(amphi), 1)
        st = amphi[0]
        self.assertEqual(st["floor_index"], 2)
        self.assertEqual(st["to_floor_index"], 3)
        self.assertAlmostEqual(st["rise_m"], 1.21, places=2)
        self.assertEqual(st["risers"], 7)
        self.assertEqual(len(st["flights"]), 1)
        self.assertEqual(st.get("landings") or [], [])
        fl = st["flights"][0]
        # Ascends along +Y (south, away from LOBBY at y=-14.99..-11.69) from y=-11.69 to y=-9.91
        self.assertAlmostEqual(fl["x1_m"], fl["x2_m"], places=3)
        self.assertLess(fl["y1_m"], fl["y2_m"])
        self.assertAlmostEqual(fl["z1_m"], 0.0, places=3)
        self.assertAlmostEqual(fl["z2_m"], 1.21, places=2)
        self.assertGreater(fl["width_m"], 7.0)

    def test_2_narrow_sunken_single_flight_stair(self):
        bim = _make_split_level_school_bim()
        stairs = bim_builder._build_stair_elements("test-split-school", bim, [])
        sunken = [s for s in stairs if s["floor_index"] == 0]
        self.assertEqual(len(sunken), 1)
        st = sunken[0]
        self.assertEqual(st["to_floor_index"], 1)
        self.assertAlmostEqual(st["rise_m"], 0.86, places=2)
        self.assertEqual(st["risers"], 5)
        self.assertEqual(len(st["flights"]), 1)
        self.assertEqual(st.get("landings") or [], [])
        fl = st["flights"][0]
        # Runs along X toward building interior (+X, since cx=6.18 < mid_x=22.0)
        self.assertAlmostEqual(fl["y1_m"], fl["y2_m"], places=3)
        self.assertLess(fl["x1_m"], fl["x2_m"])
        self.assertAlmostEqual(fl["z2_m"], 0.86, places=2)

    def test_3_vertical_stair_core_steps_consecutive_full_stories(self):
        bim = _make_split_level_school_bim()
        stairs = bim_builder._build_stair_elements("test-split-school", bim, [])
        main_core = [s for s in stairs if abs(float(s["x_m"]) - 9.9) < 1.0]
        spans = [(s["floor_index"], s["to_floor_index"]) for s in main_core]
        # Must step L1->L3->L4->L5->L6, skipping partial fl=2 and never jumping 8m across untagged fl=4
        self.assertEqual(spans, [(1, 3), (3, 4), (4, 5), (5, 6)])
        for s in main_core:
            self.assertAlmostEqual(s["rise_m"], 4.0, places=2)
            self.assertEqual(len(s["flights"]), 2)
            self.assertEqual(len(s["landings"]), 1)

    def test_4_partial_split_level_slab_scoping(self):
        bim = _make_split_level_school_bim()
        rebar_data = {
            "members": [
                {
                    "code": "S1",
                    "type": "slab",
                    "name": "Slab S1",
                    "thickness_mm": 130,
                    "concrete_grade": "K-300",
                }
            ]
        }
        els, _cids, _codes = bim_builder._build_structural_elements(
            "test-split-school",
            bim,
            {"conditions": [], "shapes": []},
            None,
            [],
            rebar_data,
        )
        slabs_by_fl = {int(e["floor_index"]): e for e in els if e.get("kind") == "slab"}
        # fl=0 Upper Ground has no matching rooms -> must NOT get a phantom 44x15m slab
        self.assertNotIn(0, slabs_by_fl)
        # fl=2 LOBBY must be scoped strictly to LOBBY room (x=0.04..8.04, y=-14.99..-11.69)
        self.assertIn(2, slabs_by_fl)
        lx0, ly0, lx1, ly1 = bim_builder._poly_bbox(slabs_by_fl[2]["polygon_m"])
        self.assertAlmostEqual(lx0, 0.04, places=2)
        self.assertAlmostEqual(lx1, 8.04, places=2)
        self.assertAlmostEqual(ly0, -14.99, places=2)
        self.assertAlmostEqual(ly1, -11.69, places=2)
        # Full-story fl=3 still gets full grid slab
        self.assertIn(3, slabs_by_fl)
        sx0, sy0, sx1, sy1 = bim_builder._poly_bbox(slabs_by_fl[3]["polygon_m"])
        self.assertAlmostEqual(sx1 - sx0, 44.0, places=1)
        self.assertAlmostEqual(sy1 - sy0, 15.0, places=1)

    def test_5_corner_cutout_subtraction_and_idempotency(self):
        bim = _make_split_level_school_bim()
        slab_f3 = bim_model.normalize_element({
            "id": "str_slab_S1_f3_grid",
            "kind": "slab",
            "discipline": "structural",
            "floor_index": 3,
            "polygon_m": [[0.0, -14.99], [43.97, -14.99], [43.97, 0.0], [0.0, 0.0]],
            "thickness_m": 0.13,
        })
        added_first = bim_builder._apply_slab_void_cutouts(bim, [slab_f3])
        self.assertGreaterEqual(added_first, 1)
        poly = slab_f3["polygon_m"]
        # Exact 6-vertex CCW L-shaped polygon excluding [0..8.04] x [-14.99..-9.91]
        self.assertEqual(len(poly), 6)
        self.assertGreater(_signed_area(poly), 0.0)
        # Center of LOBBY (4.0, -13.0) and TANGGA/AMPHI (4.0, -10.8) must be outside the slab
        self.assertFalse(bim_builder._point_in_polygon(4.0, -13.0, poly))
        self.assertFalse(bim_builder._point_in_polygon(4.0, -10.8, poly))
        # Building interior (20.0, -5.0) and south of stair (4.0, -5.0) must be inside
        self.assertTrue(bim_builder._point_in_polygon(20.0, -5.0, poly))
        self.assertTrue(bim_builder._point_in_polygon(4.0, -5.0, poly))
        expected_gross = 43.97 * 14.99 - (8.04 * (14.99 - 9.91))
        self.assertAlmostEqual(slab_f3["gross_area_m2"], expected_gross, delta=0.5)

        # Idempotent on repeated call
        poly_snapshot = [list(p) for p in poly]
        added_second = bim_builder._apply_slab_void_cutouts(bim, [slab_f3])
        self.assertEqual(added_second, 0)
        self.assertEqual(slab_f3["polygon_m"], poly_snapshot)

        # Also verify single-edge U-shaped cutout returns clean 8-vertex CCW polygon
        u_poly = bim_builder._subtract_rect_from_rect_polygon(
            [[0.0, 0.0], [20.0, 0.0], [20.0, 10.0], [0.0, 10.0]],
            (6.0, 0.0, 12.0, 4.0),
        )
        self.assertIsNotNone(u_poly)
        self.assertEqual(len(u_poly), 8)
        self.assertGreater(_signed_area(u_poly), 0.0)
        self.assertAlmostEqual(_signed_area(u_poly), 20.0 * 10.0 - 6.0 * 4.0, places=2)

    def test_6_remove_false_pdf_vector_walls_inside_stairs(self):
        bim = _make_split_level_school_bim()
        stairs = bim_builder._build_stair_elements("test-split-school", bim, [])
        amphi = [s for s in stairs if "amphi" in str(s.get("name") or "").lower()][0]

        false_wall_1 = bim_model.normalize_element({
            "id": "w_step_1",
            "kind": "wall",
            "floor_index": 3,
            "x1_m": 1.45, "y1_m": -10.03, "x2_m": 7.77, "y2_m": -10.03,
            "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        false_wall_2 = bim_model.normalize_element({
            "id": "w_step_2",
            "kind": "wall",
            "floor_index": 3,
            "x1_m": 0.25, "y1_m": -11.53, "x2_m": 6.55, "y2_m": -11.53,
            "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        perimeter_wall = bim_model.normalize_element({
            "id": "w_perim",
            "kind": "wall",
            "floor_index": 3,
            "x1_m": 0.23, "y1_m": -9.81, "x2_m": 0.95, "y2_m": -9.81,
            "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        manual_wall = bim_model.normalize_element({
            "id": "w_manual",
            "kind": "wall",
            "floor_index": 3,
            "x1_m": 1.0, "y1_m": -10.8, "x2_m": 7.0, "y2_m": -10.8,
            "source": "pdf_vector", "manual_edit": True, "reviewed": True,
        })

        elements = [amphi, false_wall_1, false_wall_2, perimeter_wall, manual_wall]
        removed = bim_builder._remove_false_walls_inside_stairs(bim, elements)
        self.assertEqual(removed, 2)
        kept_ids = {e["id"] for e in elements}
        self.assertNotIn("w_step_1", kept_ids)
        self.assertNotIn("w_step_2", kept_ids)
        self.assertIn("w_perim", kept_ids)
        self.assertIn("w_manual", kept_ids)

    def test_7_cap_full_overlap_basement_retaining_wall_under_lobby(self):
        bim = _make_split_level_school_bim()
        lobby_slab = bim_model.normalize_element({
            "id": "arch_slab_auto_fl_2",
            "kind": "slab",
            "discipline": "architectural",
            "floor_index": 2,
            "polygon_m": [[0.04, -14.99], [8.04, -14.99], [8.04, -11.69], [0.04, -11.69]],
            "thickness_m": 0.15,
            "z_offset_m": -0.15,
            "source": "auto_footprint",
        })
        wall_89 = bim_model.normalize_element({
            "id": "wall_89",
            "kind": "wall",
            "discipline": "architectural",
            "name": "Wall 89",
            "floor_index": 1,
            "x1_m": 0.10, "y1_m": -14.99, "x2_m": 7.74, "y2_m": -14.99,
            "thickness_m": 0.15,
            "height_m": 4.0,
            "z_offset_m": 0.0,
            "source": "pdf_vector",
            "manual_edit": False,
            "reviewed": True,
        })
        elements = [lobby_slab, wall_89]
        changed = bim_builder._cap_walls_under_partial_split_slabs(bim, elements)
        self.assertEqual(changed, 1)
        self.assertEqual(len(elements), 2)
        self.assertAlmostEqual(wall_89["height_m"], 2.64, places=3)
        # Top world Z = -2.79 + 2.64 = -0.15 m, flush under LOBBY ±0.00 (thickness 0.15 m)
        self.assertAlmostEqual(-2.79 + wall_89["height_m"], -0.15, places=3)
        # Idempotent on second pass
        self.assertEqual(bim_builder._cap_walls_under_partial_split_slabs(bim, elements), 0)

    def test_8_split_partial_overlap_basement_wall_and_idempotency(self):
        bim = _make_split_level_school_bim()
        lobby_slab = bim_model.normalize_element({
            "id": "arch_slab_auto_fl_2",
            "kind": "slab",
            "discipline": "architectural",
            "floor_index": 2,
            "polygon_m": [[0.04, -14.99], [8.04, -14.99], [8.04, -11.69], [0.04, -11.69]],
            "thickness_m": 0.15,
            "z_offset_m": -0.15,
            "source": "auto_footprint",
        })
        wall_88 = bim_model.normalize_element({
            "id": "wall_88",
            "kind": "wall",
            "discipline": "architectural",
            "name": "Wall 88",
            "floor_index": 1,
            "x1_m": -0.08, "y1_m": -14.81, "x2_m": -0.08, "y2_m": -0.17,
            "thickness_m": 0.15,
            "height_m": 4.0,
            "z_offset_m": 0.0,
            "source": "pdf_vector",
            "manual_edit": False,
            "reviewed": True,
        })
        # Grid B interior partition wall (Wall 20) with Wall 30 directly above on fl=3 must NOT be capped
        wall_20 = bim_model.normalize_element({
            "id": "wall_20",
            "kind": "wall",
            "discipline": "architectural",
            "name": "Wall 20",
            "floor_index": 1,
            "x1_m": 8.00, "y1_m": -14.95, "x2_m": 8.00, "y2_m": -11.75,
            "thickness_m": 0.15,
            "height_m": 4.0,
            "z_offset_m": 0.0,
            "source": "pdf_vector",
            "manual_edit": False,
            "reviewed": True,
        })
        wall_30 = bim_model.normalize_element({
            "id": "wall_30",
            "kind": "wall",
            "discipline": "architectural",
            "name": "Wall 30",
            "floor_index": 3,
            "x1_m": 8.00, "y1_m": -14.95, "x2_m": 8.00, "y2_m": -11.75,
            "thickness_m": 0.15,
            "height_m": 4.0,
            "z_offset_m": 0.0,
            "source": "pdf_vector",
            "manual_edit": False,
            "reviewed": True,
        })
        elements = [lobby_slab, wall_88, wall_20, wall_30]
        changed = bim_builder._cap_walls_under_partial_split_slabs(bim, elements)
        self.assertEqual(changed, 1)

        by_id = {e["id"]: e for e in elements}
        self.assertNotIn("wall_88", by_id)
        self.assertIn("wall_88_below_split", by_id)
        self.assertIn("wall_88_full", by_id)

        seg_low = by_id["wall_88_below_split"]
        self.assertAlmostEqual(seg_low["y1_m"], -14.81, places=2)
        self.assertAlmostEqual(seg_low["y2_m"], -11.69, places=2)
        self.assertAlmostEqual(seg_low["height_m"], 2.64, places=3)
        self.assertTrue(seg_low["reviewed"])
        self.assertFalse(seg_low["manual_edit"])

        seg_full = by_id["wall_88_full"]
        self.assertAlmostEqual(seg_full["y1_m"], -11.69, places=2)
        self.assertAlmostEqual(seg_full["y2_m"], -0.17, places=2)
        self.assertAlmostEqual(seg_full["height_m"], 4.0, places=3)

        # Interior Grid B Wall 20 under Wall 30 must remain full height 4.0 m
        self.assertAlmostEqual(by_id["wall_20"]["height_m"], 4.0, places=3)

        # Idempotent on second pass
        snapshot_ids = [e["id"] for e in elements]
        self.assertEqual(bim_builder._cap_walls_under_partial_split_slabs(bim, elements), 0)
        self.assertEqual([e["id"] for e in elements], snapshot_ids)

    def test_9_remove_floating_fl3_exterior_wall_on_open_lobby_edge(self):
        bim = _make_split_level_school_bim()
        wall_128 = bim_model.normalize_element({
            "id": "wall_128",
            "kind": "wall",
            "discipline": "architectural",
            "name": "Wall 128",
            "floor_index": 3,
            "x1_m": 0.0, "y1_m": -14.69, "x2_m": 0.0, "y2_m": -11.68,
            "thickness_m": 0.15,
            "height_m": 4.0,
            "source": "pdf_vector",
            "manual_edit": False,
            "reviewed": True,
        })
        wall_30 = bim_model.normalize_element({
            "id": "wall_30",
            "kind": "wall",
            "discipline": "architectural",
            "name": "Wall 30",
            "floor_index": 3,
            "x1_m": 8.0, "y1_m": -14.95, "x2_m": 8.0, "y2_m": -11.75,
            "thickness_m": 0.15,
            "height_m": 4.0,
            "source": "pdf_vector",
            "manual_edit": False,
            "reviewed": True,
        })
        wall_22 = bim_model.normalize_element({
            "id": "wall_22",
            "kind": "wall",
            "discipline": "architectural",
            "name": "Wall 22",
            "floor_index": 3,
            "x1_m": 0.0, "y1_m": -11.54, "x2_m": 0.0, "y2_m": -0.16,
            "thickness_m": 0.15,
            "height_m": 4.0,
            "source": "pdf_vector",
            "manual_edit": False,
            "reviewed": True,
        })
        wall_163 = bim_model.normalize_element({
            "id": "wall_163",
            "kind": "wall",
            "discipline": "architectural",
            "name": "Wall 163",
            "floor_index": 3,
            "x1_m": -1.09, "y1_m": -14.50, "x2_m": -1.09, "y2_m": -12.00,
            "thickness_m": 0.15,
            "height_m": 4.0,
            "source": "pdf_vector",
            "manual_edit": False,
            "reviewed": True,
        })
        elements = [wall_128, wall_30, wall_22, wall_163]
        removed = bim_builder._remove_floating_walls_on_split_level_cutout(bim, elements)
        self.assertEqual(removed, 1)
        kept_ids = {e["id"] for e in elements}
        self.assertNotIn("wall_128", kept_ids)
        self.assertIn("wall_30", kept_ids)
        self.assertIn("wall_22", kept_ids)
        self.assertIn("wall_163", kept_ids)

    def test_10_wall_strip_pseudo_room_filter(self):
        # Wall-numbered label must be rejected even if polygon is wide
        self.assertTrue(
            bim_builder._is_wall_strip_pseudo_room(
                "TANGGA / AMPHI - Wall 106",
                [[0.0, -11.7], [8.0, -11.7], [8.0, -10.0], [0.0, -10.0]],
            )
        )
        # Thin 0.21 m wall strip must be rejected even with a normal room name
        self.assertTrue(
            bim_builder._is_wall_strip_pseudo_room(
                "LOBBY",
                [[0.0, -14.99], [8.0, -14.99], [8.0, -14.78], [0.0, -14.78]],
            )
        )
        # Real rooms with normal dimensions must be accepted
        self.assertFalse(
            bim_builder._is_wall_strip_pseudo_room(
                "TANGGA / AMPHI",
                [[0.04, -11.69], [8.04, -11.69], [8.04, -9.91], [0.04, -9.91]],
            )
        )
        self.assertFalse(
            bim_builder._is_wall_strip_pseudo_room(
                "LOBBY",
                [[0.04, -14.99], [8.04, -14.99], [8.04, -11.69], [0.04, -11.69]],
            )
        )

    def test_11_attach_room_finishes_does_not_wipe_rooms_when_empty(self):
        from unittest import mock

        bim = _make_split_level_school_bim()
        wall_el = bim_model.normalize_element({
            "id": "w_lobby_1",
            "kind": "wall",
            "discipline": "architectural",
            "floor_index": 3,
            "x1_m": 0.0, "y1_m": -14.99, "x2_m": 8.0, "y2_m": -14.99,
            "thickness_m": 0.15,
            "height_m": 4.0,
        })
        bim["elements"] = [wall_el]
        computed = {
            "bim_coverings": [
                {
                    "id": "cov_1",
                    "kind": "covering",
                    "subtype": "wall_band",
                    "discipline": "architectural",
                    "floor_index": 3,
                    "start_m": [0.0, -14.99],
                    "end_m": [8.0, -14.99],
                    "room": "LOBBY",
                    "material_code": "W.01",
                    "material_name": "Wall Paint",
                    "category": "wall_paint",
                }
            ],
            "rooms": [],
            "matched_rooms": [],
        }

        saved_payloads: list[dict] = []

        def _fake_merge(_pid, _els, **_kw):
            return dict(bim)

        def _fake_save(_pid, payload, **_kw):
            saved_payloads.append(dict(payload))
            return {**bim, **payload}

        with mock.patch.object(bim_model, "merge_elements", side_effect=_fake_merge), \
             mock.patch.object(bim_model, "save_bim", side_effect=_fake_save):
            res = bim_builder._attach_room_finishes_and_coverings("test-split-school", bim, computed)

        self.assertEqual(len(saved_payloads), 1)
        self.assertNotIn("rooms", saved_payloads[0])
        self.assertEqual(len(res["rooms"]), len(bim["rooms"]))


if __name__ == "__main__":
    unittest.main()
