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

    def test_12_exterior_emergency_stair_louver_screen(self):
        bim = _make_split_level_school_bim()
        # Add TANGGA DARURAT on East facade (Grid G=40.0..H=44.0, Grid 4=-15.0..3=-9.0) on fl=1, fl=3, fl=6
        for fl in (1, 3, 6):
            bim["rooms"].append({
                "name": "TANGGA DARURAT",
                "floor_index": fl,
                "polygon_m": [[40.0, -15.0], [44.0, -15.0], [44.0, -9.0], [40.0, -9.0]],
                "source_sheet": f"A2-00{fl}",
            })
        # On fl=3 (upper habitable floor): fragmented + diagonal + oversized false walls on east edge x=44.0
        bad_east_1 = bim_model.normalize_element({
            "id": "w_bad_e1", "kind": "wall", "floor_index": 3,
            "x1_m": 44.0, "y1_m": -14.8, "x2_m": 44.0, "y2_m": -12.5,
            "thickness_m": 0.25, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        bad_east_diag = bim_model.normalize_element({
            "id": "w_bad_diag", "kind": "wall", "floor_index": 3,
            "x1_m": 43.9, "y1_m": -12.0, "x2_m": 44.6, "y2_m": -10.5,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        # Interior stairwell wall at Grid G (x=40.0) & Grid 3 (y=-9.0) must be preserved
        grid_g_wall = bim_model.normalize_element({
            "id": "w_grid_g", "kind": "wall", "floor_index": 3,
            "x1_m": 40.0, "y1_m": -15.0, "x2_m": 40.0, "y2_m": -9.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        grid_3_wall = bim_model.normalize_element({
            "id": "w_grid_3", "kind": "wall", "floor_index": 3,
            "x1_m": 40.0, "y1_m": -9.0, "x2_m": 44.0, "y2_m": -9.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        # Ground/basement fl=1 and top MEP fl=6 solid walls must NOT be converted to louvers
        fl1_wall = bim_model.normalize_element({
            "id": "w_fl1_e", "kind": "wall", "floor_index": 1,
            "x1_m": 44.0, "y1_m": -14.8, "x2_m": 44.0, "y2_m": -9.2,
            "thickness_m": 0.30, "height_m": 2.79, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        fl6_wall = bim_model.normalize_element({
            "id": "w_fl6_e", "kind": "wall", "floor_index": 6,
            "x1_m": 44.0, "y1_m": -14.8, "x2_m": 44.0, "y2_m": -9.2,
            "thickness_m": 0.30, "height_m": 3.15, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        elements = [bad_east_1, bad_east_diag, grid_g_wall, grid_3_wall, fl1_wall, fl6_wall]
        changed = bim_builder._refine_exterior_stairwell_screens(bim, elements)
        self.assertGreater(changed, 0)

        ids = {e["id"] for e in elements}
        self.assertNotIn("w_bad_e1", ids)
        self.assertNotIn("w_bad_diag", ids)
        self.assertIn("w_grid_g", ids)
        self.assertIn("w_grid_3", ids)
        self.assertIn("w_fl1_e", ids)
        self.assertIn("w_fl6_e", ids)

        fins = [e for e in elements if e.get("source") == "auto_stair_screen"]
        self.assertGreaterEqual(len(fins), 18)
        for fin in fins:
            self.assertEqual(fin["floor_index"], 3)
            self.assertEqual(fin["tag"], "SF.01")
            self.assertAlmostEqual(fin["thickness_m"], 0.05, places=3)
            self.assertAlmostEqual(fin["height_m"], 4.0, places=3)
            self.assertAlmostEqual(fin["x1_m"], 43.94, places=3)
            self.assertAlmostEqual(fin["x2_m"], 44.06, places=3)
            # Clear of structural grid corners at y=-15.0 and y=-9.0 by >= 0.30 m
            self.assertGreaterEqual(abs(fin["y1_m"] - (-15.0)), 0.30 - 1e-6)
            self.assertGreaterEqual(abs(fin["y1_m"] - (-9.0)), 0.30 - 1e-6)

        # Idempotent on repeated pass
        snap_ids = [e["id"] for e in elements]
        self.assertEqual(bim_builder._refine_exterior_stairwell_screens(bim, elements), 0)
        self.assertEqual([e["id"] for e in elements], snap_ids)

    def test_13_lower_exterior_balcony_parapet_with_interior_door(self):
        bim = _make_split_level_school_bim()
        # Cantilevered east planter/balcony parapet at x=44.85 (0.85 m outside gx_max=44.0) on fl=4
        balcony_wall = bim_model.normalize_element({
            "id": "w_balcony_e", "kind": "wall", "floor_index": 4,
            "x1_m": 44.85, "y1_m": -6.0, "x2_m": 44.85, "y2_m": -1.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            "openings": [],
        })
        # Parallel interior wall at x=44.00 (0.85 m inward) WITH a door opening
        interior_door_wall = bim_model.normalize_element({
            "id": "w_int_door", "kind": "wall", "floor_index": 4,
            "x1_m": 44.0, "y1_m": -6.0, "x2_m": 44.0, "y2_m": -1.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            "openings": [{"id": "op_d1", "kind": "door", "offset_m": 2.0, "width_m": 0.9, "height_m": 2.1, "sill_m": 0.0}],
        })
        # Cantilevered west wall on fl=4 WITHOUT any interior door behind it -> must stay 4.0 m
        west_no_door = bim_model.normalize_element({
            "id": "w_west_no_door", "kind": "wall", "floor_index": 4,
            "x1_m": -0.85, "y1_m": -6.0, "x2_m": -0.85, "y2_m": -1.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            "openings": [],
        })
        # Same cantilevered east wall on lowest full story fl=1 -> must stay 2.79 m
        fl1_balcony = bim_model.normalize_element({
            "id": "w_fl1_balc", "kind": "wall", "floor_index": 1,
            "x1_m": 44.85, "y1_m": -6.0, "x2_m": 44.85, "y2_m": -1.0,
            "thickness_m": 0.15, "height_m": 2.79, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            "openings": [],
        })
        fl1_door_wall = bim_model.normalize_element({
            "id": "w_fl1_door", "kind": "wall", "floor_index": 1,
            "x1_m": 44.0, "y1_m": -6.0, "x2_m": 44.0, "y2_m": -1.0,
            "thickness_m": 0.15, "height_m": 2.79, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            "openings": [{"id": "op_d2", "kind": "door", "offset_m": 2.0, "width_m": 0.9, "height_m": 2.1, "sill_m": 0.0}],
        })
        elements = [balcony_wall, interior_door_wall, west_no_door, fl1_balcony, fl1_door_wall]
        changed = bim_builder._lower_exterior_balcony_parapets(bim, elements)
        self.assertEqual(changed, 1)
        self.assertAlmostEqual(balcony_wall["height_m"], 1.10, places=3)
        self.assertEqual(balcony_wall["tag"], "WP")
        self.assertEqual(balcony_wall["material"], "Balcony / Planter Parapet")
        self.assertAlmostEqual(west_no_door["height_m"], 4.0, places=3)
        self.assertAlmostEqual(fl1_balcony["height_m"], 2.79, places=3)
        # Idempotent on second call
        self.assertEqual(bim_builder._lower_exterior_balcony_parapets(bim, elements), 0)

    def test_14_remove_landing_edge_false_walls_inside_stair_room(self):
        bim = _make_split_level_school_bim()
        bim["rooms"].append({
            "name": "TANGGA DARURAT",
            "floor_index": 3,
            "polygon_m": [[40.14, -14.99], [43.97, -14.99], [43.97, -8.94], [40.14, -8.94]],
            "source_sheet": "A2-002",
        })
        # Dog-leg stair on fl=3 with Y-running flights
        stair_el = bim_model.normalize_element({
            "id": "st_darurat_fl3", "kind": "stair", "floor_index": 3,
            "x_m": 42.05, "y_m": -11.96, "rise_m": 4.0,
            "flights": [
                {"x1_m": 41.0, "y1_m": -9.3, "z1_m": 0.0, "x2_m": 41.0, "y2_m": -13.1, "z2_m": 2.0, "width_m": 1.3},
                {"x1_m": 43.0, "y1_m": -13.1, "z1_m": 2.0, "x2_m": 43.0, "y2_m": -9.3, "z2_m": 4.0, "width_m": 1.3},
            ],
            "landings": [],
        })
        stair_el["to_floor_index"] = 4
        # Two false horizontal landing-edge walls at y=-13.36 (just north of flight bbox y=-13.1..-9.3)
        false_land_1 = bim_model.normalize_element({
            "id": "w_land_1", "kind": "wall", "floor_index": 3,
            "x1_m": 40.24, "y1_m": -13.36, "x2_m": 41.84, "y2_m": -13.36,
            "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        false_land_2 = bim_model.normalize_element({
            "id": "w_land_2", "kind": "wall", "floor_index": 3,
            "x1_m": 42.14, "y1_m": -13.36, "x2_m": 43.74, "y2_m": -13.36,
            "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        # Central spine wall running parallel to Y-flights -> MUST BE KEPT
        spine_wall = bim_model.normalize_element({
            "id": "w_spine", "kind": "wall", "floor_index": 3,
            "x1_m": 41.99, "y1_m": -13.81, "x2_m": 41.99, "y2_m": -10.81,
            "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        # Perimeter stairwell walls -> MUST BE KEPT
        perim_n = bim_model.normalize_element({
            "id": "w_perim_n", "kind": "wall", "floor_index": 3,
            "x1_m": 40.14, "y1_m": -14.99, "x2_m": 43.97, "y2_m": -14.99,
            "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        perim_s = bim_model.normalize_element({
            "id": "w_perim_s", "kind": "wall", "floor_index": 3,
            "x1_m": 40.14, "y1_m": -8.94, "x2_m": 43.97, "y2_m": -8.94,
            "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        perim_w = bim_model.normalize_element({
            "id": "w_perim_w", "kind": "wall", "floor_index": 3,
            "x1_m": 40.14, "y1_m": -14.99, "x2_m": 40.14, "y2_m": -8.94,
            "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        perim_e = bim_model.normalize_element({
            "id": "w_perim_e", "kind": "wall", "floor_index": 3,
            "x1_m": 43.97, "y1_m": -14.99, "x2_m": 43.97, "y2_m": -8.94,
            "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        elements = [stair_el, false_land_1, false_land_2, spine_wall, perim_n, perim_s, perim_w, perim_e]
        removed = bim_builder._remove_false_walls_inside_stairs(bim, elements)
        self.assertEqual(removed, 2)
        kept_ids = {e["id"] for e in elements}
        self.assertNotIn("w_land_1", kept_ids)
        self.assertNotIn("w_land_2", kept_ids)
        self.assertIn("w_spine", kept_ids)
        self.assertIn("w_perim_n", kept_ids)
        self.assertIn("w_perim_s", kept_ids)
        self.assertIn("w_perim_w", kept_ids)
        self.assertIn("w_perim_e", kept_ids)

    def test_15_lower_cantilevered_planter_ledges_preserve_fins_and_stair_shaft(self):
        bim = _make_split_level_school_bim()
        # Full-height backing wall on North Grid 4 (y=-15.0, x=12..36) on fl=4
        backing_n = bim_model.normalize_element({
            "id": "w_back_n", "kind": "wall", "floor_index": 4,
            "x1_m": 12.0, "y1_m": -15.0, "x2_m": 36.0, "y2_m": -15.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        # Cantilevered North planter/sun-hood ledge at y=-16.0 (1.0 m outside gy0=-15.0) with a mis-snapped opening
        ledge_n = bim_model.normalize_element({
            "id": "w_ledge_n", "kind": "wall", "floor_index": 4,
            "x1_m": 12.0, "y1_m": -16.0, "x2_m": 36.0, "y2_m": -16.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            "openings": [{"id": "op_bad", "kind": "window", "offset_m": 2.0, "width_m": 1.2, "height_m": 1.2, "sill_m": 0.9}],
        })
        # Side-return stub at x=12.10 connecting Grid 4 (y=-15.0) to ledge (y=-16.0)
        return_stub = bim_model.normalize_element({
            "id": "w_ret_n", "kind": "wall", "floor_index": 4,
            "x1_m": 12.10, "y1_m": -15.0, "x2_m": 12.10, "y2_m": -16.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        # 6 rhythmic North Grid B-C architectural fins at x=8.6..11.4, y=-15.18..-16.38 -> MUST stay 4.0 m
        fins = [
            bim_model.normalize_element({
                "id": f"w_fin_{i}", "kind": "wall", "floor_index": 4,
                "x1_m": round(8.6 + i * 0.56, 4), "y1_m": -15.18,
                "x2_m": round(8.6 + i * 0.56, 4), "y2_m": -16.38,
                "thickness_m": 0.12, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            })
            for i in range(6)
        ]
        # Protruding South Main Stair shaft wall at x=8..12, y=1.70 (outside gy1=0.0) backed by interior wall -> MUST stay 4.0 m
        stair_backing = bim_model.normalize_element({
            "id": "w_stair_back", "kind": "wall", "floor_index": 4,
            "x1_m": 8.0, "y1_m": 0.0, "x2_m": 12.0, "y2_m": 0.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        stair_protrude = bim_model.normalize_element({
            "id": "w_stair_south", "kind": "wall", "floor_index": 4,
            "x1_m": 8.0, "y1_m": 1.70, "x2_m": 12.0, "y2_m": 1.70,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        elements = [backing_n, ledge_n, return_stub, *fins, stair_backing, stair_protrude]
        changed, spans = bim_builder._lower_cantilevered_planter_and_sunhood_walls(bim, elements)
        self.assertEqual(changed, 2)
        self.assertAlmostEqual(ledge_n["height_m"], 0.65, places=3)
        self.assertEqual(ledge_n["tag"], "WP")
        self.assertEqual(ledge_n["material"], "Exterior Planter / Sun-Hood Ledge")
        self.assertEqual(ledge_n["openings"], [])
        self.assertAlmostEqual(return_stub["height_m"], 0.65, places=3)
        self.assertEqual(return_stub["material"], "Exterior Planter Return")
        # Fins and stair shaft preserved at 4.0 m
        for fin in fins:
            self.assertAlmostEqual(fin["height_m"], 4.0, places=3)
        self.assertAlmostEqual(stair_protrude["height_m"], 4.0, places=3)
        # Spans recorded for bay-aware window placement
        self.assertIn(4, spans)
        self.assertIn(("north", 12.0, 36.0), spans[4])
        # Idempotent on second call (changed=0, spans still populated)
        changed2, spans2 = bim_builder._lower_cantilevered_planter_and_sunhood_walls(bim, elements)
        self.assertEqual(changed2, 0)
        self.assertIn(("north", 12.0, 36.0), spans2[4])

    def test_16_remove_stray_exterior_diagonal_and_lobby_stubs(self):
        bim = _make_split_level_school_bim()
        # Stray diagonal NW canopy projection on fl=4 strictly outside grid envelope
        diag_wall = bim_model.normalize_element({
            "id": "w_diag_nw", "kind": "wall", "floor_index": 4,
            "x1_m": -1.72, "y1_m": -17.35, "x2_m": -0.90, "y2_m": -16.23,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        # Short floating stub on fl=3 West outside open split-level LOBBY cutout
        lobby_stub = bim_model.normalize_element({
            "id": "w_lobby_stub", "kind": "wall", "floor_index": 3,
            "x1_m": -1.09, "y1_m": -13.32, "x2_m": -1.09, "y2_m": -12.82,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        # Rhythmic architectural fin array (short <= 0.70 m) near north edge -> MUST BE KEPT
        fins = [
            bim_model.normalize_element({
                "id": f"w_short_fin_{i}", "kind": "wall", "floor_index": 3,
                "x1_m": round(2.0 + i * 0.45, 4), "y1_m": -15.40,
                "x2_m": round(2.0 + i * 0.45, 4), "y2_m": -16.00,
                "thickness_m": 0.10, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            })
            for i in range(4)
        ]
        # Manual diagonal wall -> MUST BE KEPT
        manual_diag = bim_model.normalize_element({
            "id": "w_manual_diag", "kind": "wall", "floor_index": 4,
            "x1_m": -2.0, "y1_m": -17.0, "x2_m": -1.0, "y2_m": -16.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": True, "reviewed": True,
        })
        elements = [diag_wall, lobby_stub, *fins, manual_diag]
        removed = bim_builder._remove_stray_exterior_wall_fragments(bim, elements)
        self.assertEqual(removed, 2)
        kept_ids = {e["id"] for e in elements}
        self.assertNotIn("w_diag_nw", kept_ids)
        self.assertNotIn("w_lobby_stub", kept_ids)
        for fin in fins:
            self.assertIn(fin["id"], kept_ids)
        self.assertIn("w_manual_diag", kept_ids)
        # Idempotent
        self.assertEqual(bim_builder._remove_stray_exterior_wall_fragments(bim, elements), 0)

    def test_17_roof_penthouse_only_for_top_reaching_non_emergency_stairs(self):
        bim = _make_split_level_school_bim()
        roof_el = bim_model.normalize_element({
            "id": "arch_roof_main", "kind": "roof", "floor_index": 7,
            "polygon_m": [[0.0, -15.0], [44.0, -15.0], [44.0, 0.0], [0.0, 0.0]],
            "thickness_m": 0.12, "slope_deg": 5.0,
        })
        # 1. Enclosed main stair reaching fl=6 (roof_fl - 1) -> SHOULD get roof penthouse
        main_stair = bim_model.normalize_element({
            "id": "st_main_top", "kind": "stair", "floor_index": 5,
            "tag": "ST-2", "name": "Main Stair (L5→L6)", "rise_m": 4.0,
            "flights": [{"x1_m": 9.0, "y1_m": -4.5, "z1_m": 0.0, "x2_m": 9.0, "y2_m": -0.5, "z2_m": 4.0, "width_m": 1.4}],
            "landings": [],
        })
        main_stair["to_floor_index"] = 6
        # 2. Ground-floor Lobby amphitheater stair (L2->L3) -> must NOT get roof penthouse
        lobby_stair = bim_model.normalize_element({
            "id": "st_lobby", "kind": "stair", "floor_index": 2,
            "tag": "ST-4", "name": "TANGGA / AMPHI (L2→L3)", "rise_m": 1.21,
            "flights": [{"x1_m": 4.0, "y1_m": -11.7, "z1_m": 0.0, "x2_m": 4.0, "y2_m": -9.9, "z2_m": 1.21, "width_m": 7.5}],
            "landings": [],
        })
        lobby_stair["to_floor_index"] = 3
        # 3. Underground Panel stair (L0->L1) -> must NOT get roof penthouse
        panel_stair = bim_model.normalize_element({
            "id": "st_panel", "kind": "stair", "floor_index": 0,
            "tag": "ST-1", "name": "TANGGA (L0→L1)", "rise_m": 0.86,
            "flights": [{"x1_m": 4.5, "y1_m": -8.2, "z1_m": 0.0, "x2_m": 7.8, "y2_m": -8.2, "z2_m": 0.86, "width_m": 1.4}],
            "landings": [],
        })
        panel_stair["to_floor_index"] = 1
        # 4. Open-air emergency stair reaching fl=6 (TANGGA DARURAT) -> must NOT get roof penthouse
        emerg_stair = bim_model.normalize_element({
            "id": "st_emerg_top", "kind": "stair", "floor_index": 5,
            "tag": "ST-3", "name": "TANGGA DARURAT (L5→L6)", "rise_m": 4.0,
            "flights": [{"x1_m": 41.5, "y1_m": -14.0, "z1_m": 0.0, "x2_m": 41.5, "y2_m": -10.0, "z2_m": 4.0, "width_m": 1.3}],
            "landings": [],
        })
        emerg_stair["to_floor_index"] = 6

        out = bim_builder._build_roof_parapet_and_framing(
            bim, [roof_el, main_stair, lobby_stair, panel_stair, emerg_stair]
        )
        penthouses = [e for e in out if e.get("tag") == "W-PH"]
        # Exactly 4 penthouse walls for ST-2 only
        self.assertEqual(len(penthouses), 4)
        self.assertTrue(all("ST-2" in str(e.get("name") or "") for e in penthouses))

    def test_18_deduplicate_overlapping_roofs_and_trim_top_fascia_overhang(self):
        bim = _make_split_level_school_bim()
        sloped_roof = bim_model.normalize_element({
            "id": "roof_sloped", "kind": "roof", "floor_index": 7,
            "polygon_m": [[0.0, -15.0], [44.0, -15.0], [44.0, 0.0], [0.0, 0.0]],
            "thickness_m": 0.12, "slope_deg": 5.0, "manual_edit": False,
        })
        flat_dup = bim_model.normalize_element({
            "id": "roof_flat_dup", "kind": "roof", "floor_index": 7,
            "polygon_m": [[0.2, -14.9], [43.8, -14.9], [43.8, -0.1], [0.2, -0.1]],
            "thickness_m": 0.12, "slope_deg": 0.0, "manual_edit": False,
        })
        # Distinct non-overlapping canopy bay -> MUST BE KEPT
        side_canopy = bim_model.normalize_element({
            "id": "roof_side", "kind": "roof", "floor_index": 7,
            "polygon_m": [[-5.0, -15.0], [-0.5, -15.0], [-0.5, 0.0], [-5.0, 0.0]],
            "thickness_m": 0.12, "slope_deg": 0.0, "manual_edit": False,
        })
        # Top-floor (fl=6 = roof_fl - 1) overhanging roof-fascia wall 1.10 m outside North Grid 4
        fascia_n = bim_model.normalize_element({
            "id": "w_fascia_n", "kind": "wall", "floor_index": 6,
            "x1_m": 0.0, "y1_m": -16.10, "x2_m": 44.0, "y2_m": -16.10,
            "thickness_m": 0.15, "height_m": 3.15, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        # Interior grid-line wall on fl=6 (at y=-15.0, NOT >= 0.80 m outside) -> MUST stay 3.15 m
        inner_fl6 = bim_model.normalize_element({
            "id": "w_inner_fl6", "kind": "wall", "floor_index": 6,
            "x1_m": 0.0, "y1_m": -15.0, "x2_m": 44.0, "y2_m": -15.0,
            "thickness_m": 0.15, "height_m": 3.15, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        # Protruding stair shaft on fl=6 South (x=8..12, y=1.50) -> MUST stay 3.15 m
        stair_fl6 = bim_model.normalize_element({
            "id": "w_stair_fl6", "kind": "wall", "floor_index": 6,
            "x1_m": 8.0, "y1_m": 1.50, "x2_m": 12.0, "y2_m": 1.50,
            "thickness_m": 0.15, "height_m": 3.15, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
        })
        elements = [sloped_roof, flat_dup, side_canopy, fascia_n, inner_fl6, stair_fl6]
        dropped = bim_builder._deduplicate_overlapping_roofs(elements)
        self.assertEqual(dropped, 1)
        kept_ids = {e["id"] for e in elements}
        self.assertIn("roof_sloped", kept_ids)
        self.assertNotIn("roof_flat_dup", kept_ids)
        self.assertIn("roof_side", kept_ids)

        trimmed = bim_builder._trim_top_floor_fascia_overhangs(bim, elements)
        self.assertEqual(trimmed, 1)
        self.assertAlmostEqual(fascia_n["height_m"], 1.55, places=3)
        self.assertEqual(fascia_n["tag"], "WP")
        self.assertEqual(fascia_n["material"], "Roof Fascia / Lisplang")
        self.assertAlmostEqual(inner_fl6["height_m"], 3.15, places=3)
        self.assertAlmostEqual(stair_fl6["height_m"], 3.15, places=3)
        # Idempotent
        self.assertEqual(bim_builder._deduplicate_overlapping_roofs(elements), 0)
        self.assertEqual(bim_builder._trim_top_floor_fascia_overhangs(bim, elements), 0)

    def test_19_bay_aware_classroom_windows_on_glazed_walls_behind_planter(self):
        bim = _make_split_level_school_bim()
        bim["sheet_alignments"] = {
            "A8-003": {"sheet_no": "A8-003", "sheet_title": "RENCANA KUSEN LT 2", "floor_index": 4, "method": "grid"}
        }
        # Full-height North exterior classroom wall spanning Grids C-E (x=12..28, two 8 m bays -> four 4 m sub-bays)
        north_wall = bim_model.normalize_element({
            "id": "w_north_cls", "kind": "wall", "floor_index": 4,
            "x1_m": 12.0, "y1_m": -15.0, "x2_m": 28.0, "y2_m": -15.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            "openings": [],
        })
        # Lowered 0.65 m planter/sun-hood ledge in front of North wall (y=-16.0)
        north_ledge = bim_model.normalize_element({
            "id": "w_north_ledge", "kind": "wall", "floor_index": 4,
            "x1_m": 12.0, "y1_m": -16.0, "x2_m": 28.0, "y2_m": -16.0,
            "thickness_m": 0.15, "height_m": 0.65, "tag": "WP", "source": "pdf_vector", "manual_edit": False,
            "openings": [],
        })
        # Solid East wall (x=44.0, y=-6..0) with NO planter ledge in front -> must stay untouched (0 windows)
        solid_east = bim_model.normalize_element({
            "id": "w_east_solid", "kind": "wall", "floor_index": 4,
            "x1_m": 44.0, "y1_m": -6.0, "x2_m": 44.0, "y2_m": 0.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            "openings": [],
        })
        # Full-height South wall spanning Main Stair B-C (x=8..12) AND classroom C-D (x=12..20)
        south_wall = bim_model.normalize_element({
            "id": "w_south_mix", "kind": "wall", "floor_index": 4,
            "x1_m": 8.0, "y1_m": 0.0, "x2_m": 20.0, "y2_m": 0.0,
            "thickness_m": 0.15, "height_m": 4.0, "source": "pdf_vector", "manual_edit": False, "reviewed": True,
            "openings": [],
        })
        south_ledge = bim_model.normalize_element({
            "id": "w_south_ledge", "kind": "wall", "floor_index": 4,
            "x1_m": 8.0, "y1_m": 1.0, "x2_m": 20.0, "y2_m": 1.0,
            "thickness_m": 0.15, "height_m": 0.65, "tag": "WP", "source": "pdf_vector", "manual_edit": False,
            "openings": [],
        })
        walls = [north_wall, north_ledge, solid_east, south_wall, south_ledge]
        # Auto-detects lowered planter ledges even when glazed_ledge_spans is omitted
        added = bim_builder._snap_annotations_and_a8_openings(
            "test-split-school", bim, {"conditions": [], "shapes": []}, None, [], walls
        )
        self.assertGreaterEqual(added, 6)
        # Planter ledges must NEVER receive openings
        self.assertEqual(north_ledge["openings"], [])
        self.assertEqual(south_ledge["openings"], [])
        # North wall (16 m = four 4 m sub-bays) gets 4 clean classroom windows
        north_wins = [op for op in north_wall["openings"] if op["kind"] == "window"]
        self.assertEqual(len(north_wins), 4)
        for op in north_wins:
            self.assertAlmostEqual(op["height_m"], 1.5, places=2)
            self.assertAlmostEqual(op["sill_m"], 0.9, places=2)
            self.assertTrue(1.4 <= op["width_m"] <= 2.4)
        # Solid East wall without planter ledge gets 0 windows
        self.assertEqual([op for op in solid_east["openings"] if op["kind"] == "window"], [])
        # South wall gets 2 windows in classroom C-D (x=12..20 -> offsets 4..12), 0 in excluded Main Stair B-C (offsets 0..4)
        south_wins = [op for op in south_wall["openings"] if op["kind"] == "window"]
        self.assertEqual(len(south_wins), 2)
        for op in south_wins:
            self.assertGreater(op["offset_m"], 4.0)
        # 100% idempotent on second call
        snap_ops = {w["id"]: list(w["openings"]) for w in walls}
        added2 = bim_builder._snap_annotations_and_a8_openings(
            "test-split-school", bim, {"conditions": [], "shapes": []}, None, [], walls
        )
        self.assertEqual(added2, 0)
        self.assertEqual({w["id"]: list(w["openings"]) for w in walls}, snap_ops)


if __name__ == "__main__":
    unittest.main()
