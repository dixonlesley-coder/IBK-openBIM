"""Unit tests for P0 BIM fixes: multi-level column synthesis and generalizing single-building hardcodes."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import bim_builder
import bim_model


def _make_three_story_bim(*, large_grid: bool = False) -> dict:
    """Synthetic non-Erlass 3-story office building."""
    if large_grid:
        # Intentionally >= 6 X grids, >= 3 Y grids, > 25m x 10m to prove hardcodes no longer trigger
        x_coords = [("G1", 0.0), ("G2", 6.0), ("G3", 12.0), ("G4", 18.0), ("G5", 24.0), ("G6", 30.0)]
        y_coords = [("YA", 0.0), ("YB", 6.0), ("YC", 12.0)]
    else:
        x_coords = [("G1", 0.0), ("G2", 6.0), ("G3", 12.0)]
        y_coords = [("YA", 0.0), ("YB", 6.0), ("YC", 12.0)]
    grids = [
        {"id": f"gx_{lbl}", "label": lbl, "axis": "x", "coord_m": x, "min_m": 0.0, "max_m": 12.0}
        for lbl, x in x_coords
    ] + [
        {"id": f"gy_{lbl}", "label": lbl, "axis": "y", "coord_m": y, "min_m": 0.0, "max_m": x_coords[-1][1]}
        for lbl, y in y_coords
    ]
    levels = [
        {"index": 0, "name": "Ground", "elevation_m": 0.0, "height_m": 3.5},
        {"index": 1, "name": "Level 2", "elevation_m": 3.5, "height_m": 3.2},
        {"index": 2, "name": "Level 3", "elevation_m": 6.7, "height_m": 3.0},
    ]
    return {
        "schema": bim_model.SCHEMA_VERSION,
        "project_id": "synth-office-3f",
        "rev": 1,
        "levels": levels,
        "ground_index": 0,
        "grids": grids,
        "sheet_alignments": {},
        "elements": [],
        "rooms": [],
    }


class BimP0ColumnSynthesisTests(unittest.TestCase):
    def test_synthesized_columns_placed_on_all_levels_above_ground(self):
        bim = _make_three_story_bim()
        rebar_data = {
            "members": [
                {
                    "code": "K1",
                    "type": "column",
                    "name": "Primary Column K1",
                    "width_mm": 400,
                    "depth_mm": 400,
                    "height_m": 4.0,  # taller than upper floor heights (3.2m, 3.0m) -> must clamp per level
                    "concrete_grade": "K-300",
                }
            ]
        }
        els, _cids, _codes = bim_builder._build_structural_elements(
            "synth-office-3f",
            bim,
            {"conditions": [], "shapes": []},
            None,
            [],
            rebar_data,
        )
        cols = [e for e in els if e.get("kind") == "column"]
        cols_by_fl: dict[int, list[dict]] = {}
        for c in cols:
            cols_by_fl.setdefault(int(c["floor_index"]), []).append(c)

        # 3x3 grid = 9 columns on EVERY level (0, 1, 2)
        self.assertEqual(set(cols_by_fl.keys()), {0, 1, 2})
        self.assertEqual(len(cols_by_fl[0]), 9)
        self.assertEqual(len(cols_by_fl[1]), 9)
        self.assertEqual(len(cols_by_fl[2]), 9)

        # Upper levels above ground_idx=0 must clamp height_m to their floor height
        self.assertTrue(all(abs(float(c["height_m"]) - 4.0) < 1e-6 for c in cols_by_fl[0]))
        self.assertTrue(all(abs(float(c["height_m"]) - 3.2) < 1e-6 for c in cols_by_fl[1]))
        self.assertTrue(all(abs(float(c["height_m"]) - 3.0) < 1e-6 for c in cols_by_fl[2]))

    def test_synthesized_columns_placed_when_height_not_taller_than_floor(self):
        bim = _make_three_story_bim()
        rebar_data = {
            "members": [
                {
                    "code": "K2",
                    "type": "column",
                    "name": "Primary Column K2",
                    "width_mm": 350,
                    "depth_mm": 350,
                    "height_m": 2.8,  # shorter than all floor heights
                    "concrete_grade": "K-250",
                }
            ]
        }
        els, _cids, _codes = bim_builder._build_structural_elements(
            "synth-office-3f",
            bim,
            {"conditions": [], "shapes": []},
            None,
            [],
            rebar_data,
        )
        cols_by_fl: dict[int, int] = {}
        for c in els:
            if c.get("kind") == "column":
                fl = int(c["floor_index"])
                cols_by_fl[fl] = cols_by_fl.get(fl, 0) + 1
        # Previously 0 columns were placed when col_h_m <= fl_h
        self.assertEqual(cols_by_fl, {0: 9, 1: 9, 2: 9})


class BimP0GeneralizationTests(unittest.TestCase):
    def test_non_erlass_building_gets_zero_phantom_voids_stairs_site_or_openings(self):
        bim = _make_three_story_bim(large_grid=True)
        slabs = [
            bim_model.normalize_element({
                "id": f"slab_f{fl}",
                "kind": "slab",
                "discipline": "structural",
                "floor_index": fl,
                "polygon_m": [[0.0, 0.0], [30.0, 0.0], [30.0, 12.0], [0.0, 12.0]],
                "thickness_m": 0.15,
            })
            for fl in (0, 1, 2)
        ]
        walls = [
            bim_model.normalize_element({
                "id": f"wall_f{fl}",
                "kind": "wall",
                "floor_index": fl,
                "x1_m": 0.0, "y1_m": 0.0, "x2_m": 12.0, "y2_m": 0.0,
                "thickness_m": 0.15, "height_m": 3.0,
            })
            for fl in (0, 1, 2)
        ]
        bim["elements"] = slabs + walls

        self.assertEqual(bim_builder._apply_slab_void_cutouts(bim, slabs), 0)
        for s in slabs:
            self.assertFalse(s.get("holes_m"))

        stairs = bim_builder._build_stair_elements("synth-office-3f", bim, [])
        self.assertEqual(stairs, [])

        site_els = bim_builder._build_site_structure_elements("synth-office-3f", bim, [])
        self.assertEqual(site_els, [])

        added_ops = bim_builder._snap_annotations_and_a8_openings(
            "synth-office-3f", bim, {"conditions": [], "shapes": []}, None, [], walls
        )
        self.assertEqual(added_ops, 0)
        for w in walls:
            self.assertEqual(w.get("openings") or [], [])

        roof_el = bim_model.normalize_element({
            "id": "roof_main",
            "kind": "roof",
            "discipline": "architectural",
            "floor_index": 2,
            "polygon_m": [[0.0, 0.0], [30.0, 0.0], [30.0, 12.0], [0.0, 12.0]],
            "thickness_m": 0.15,
            "source_sheet": "A2-003",
        })
        roof_extra = bim_builder._build_roof_parapet_and_framing(bim, [roof_el])
        penthouses = [e for e in roof_extra if e.get("tag") == "W-PH"]
        self.assertEqual(penthouses, [])
        parapets = [e for e in roof_extra if e.get("tag") == "WP"]
        self.assertTrue(all(p.get("source_sheet") == "A2-003" for p in parapets))

    def test_real_void_and_stair_room_tags_trigger_cutouts_and_stairs(self):
        bim = _make_three_story_bim()
        bim["rooms"] = [
            {
                "id": "rm_atrium",
                "name": "ATRIUM VOID",
                "floor_index": 1,
                "polygon_m": [[3.0, 3.0], [9.0, 3.0], [9.0, 9.0], [3.0, 9.0]],
            },
            {
                "id": "rm_stair_f0",
                "name": "Main Stairwell",
                "tag": "ST-1",
                "floor_index": 0,
                "polygon_m": [[1.0, 1.0], [4.0, 1.0], [4.0, 5.5], [1.0, 5.5]],
                "source_sheet": "A2-001",
            },
            {
                "id": "rm_stair_f1",
                "name": "Main Stairwell",
                "tag": "ST-1",
                "floor_index": 1,
                "polygon_m": [[1.0, 1.0], [4.0, 1.0], [4.0, 5.5], [1.0, 5.5]],
                "source_sheet": "A2-002",
            },
        ]
        slab_f1 = bim_model.normalize_element({
            "id": "slab_f1",
            "kind": "slab",
            "discipline": "structural",
            "floor_index": 1,
            "polygon_m": [[0.0, 0.0], [12.0, 0.0], [12.0, 12.0], [0.0, 12.0]],
            "thickness_m": 0.15,
        })
        slab_f2 = bim_model.normalize_element({
            "id": "slab_f2",
            "kind": "slab",
            "discipline": "structural",
            "floor_index": 2,
            "polygon_m": [[0.0, 0.0], [12.0, 0.0], [12.0, 12.0], [0.0, 12.0]],
            "thickness_m": 0.15,
        })

        added = bim_builder._apply_slab_void_cutouts(bim, [slab_f1, slab_f2])
        self.assertEqual(added, 2)  # atrium void + stairwell hole on floor 1
        self.assertEqual(len(slab_f1["holes_m"]), 2)
        self.assertLess(slab_f1["net_area_m2"], slab_f1["gross_area_m2"])
        self.assertFalse(slab_f2.get("holes_m"))  # no void/stair rooms on floor 2

        stairs = bim_builder._build_stair_elements("synth-office-3f", bim, [])
        self.assertEqual(len(stairs), 1)
        self.assertEqual(stairs[0]["tag"], "ST-1")
        self.assertEqual(stairs[0]["floor_index"], 0)
        self.assertEqual(stairs[0]["source_sheet"], "A2-001")

    def test_site_structures_require_matching_sheets(self):
        bim = _make_three_story_bim()
        self.assertEqual(bim_builder._build_site_structure_elements("synth-office-3f", bim, []), [])

        only_canteen = bim_builder._build_site_structure_elements(
            "synth-office-3f",
            bim,
            [{"sheet_no": "A12-001", "sheet_title": "DENAH KANTIN"}],
        )
        buildings = {e.get("building") for e in only_canteen}
        self.assertEqual(buildings, {"canteen"})
        self.assertTrue(all(e.get("source_sheet") == "A12-001" for e in only_canteen))


if __name__ == "__main__":
    unittest.main()
