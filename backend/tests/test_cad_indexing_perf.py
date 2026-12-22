from __future__ import annotations

import copy
import math
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import auto_scale
import cad_scene
import electrical_cache
import pdfdoc
import sheet_image


class TestCadIndexingPerf(unittest.TestCase):
    def test_transform_entity_immutability_and_coords(self) -> None:
        # 90 deg CCW + uniform scale 2 + translate (10, 20)
        mat_rot = (0.0, 2.0, -2.0, 0.0, 10.0, 20.0)
        # Mirror across Y axis (sx = -2, sy = 2) + translate (5, -3)
        mat_mirror = (-2.0, 0.0, 0.0, 2.0, 5.0, -3.0)

        line = {"id": "l1", "type": "LINE", "x1": 1.0, "y1": 2.0, "x2": 3.0, "y2": 4.0, "layer": "0"}
        line_orig = copy.deepcopy(line)
        line_out = cad_scene._transform_entity(line, mat_rot)
        self.assertEqual(line, line_orig)
        self.assertAlmostEqual(line_out["x1"], 6.0)
        self.assertAlmostEqual(line_out["y1"], 22.0)
        self.assertAlmostEqual(line_out["x2"], 2.0)
        self.assertAlmostEqual(line_out["y2"], 26.0)

        poly = {
            "id": "p1",
            "type": "LWPOLYLINE",
            "pts": [[1.0, 0.0, 0.5], [2.0, 3.0]],
            "closed": False,
        }
        poly_orig = copy.deepcopy(poly)
        poly_out = cad_scene._transform_entity(poly, mat_mirror)
        self.assertEqual(poly, poly_orig)
        self.assertEqual(len(poly_out["pts"]), 2)
        self.assertAlmostEqual(poly_out["pts"][0][0], 3.0)
        self.assertAlmostEqual(poly_out["pts"][0][1], -3.0)
        self.assertAlmostEqual(poly_out["pts"][0][2], -0.5)  # mirrored flips bulge
        self.assertAlmostEqual(poly_out["pts"][1][0], 1.0)
        self.assertAlmostEqual(poly_out["pts"][1][1], 3.0)

        hatch = {
            "id": "h1",
            "type": "HATCH",
            "loops": [[[0.0, 0.0], [1.0, 0.0, 0.25], [1.0, 1.0]]],
            "scale": 1.5,
            "angle": 30.0,
        }
        hatch_orig = copy.deepcopy(hatch)
        hatch_out = cad_scene._transform_entity(hatch, mat_rot)
        self.assertEqual(hatch, hatch_orig)
        self.assertAlmostEqual(hatch_out["loops"][0][1][0], 10.0)
        self.assertAlmostEqual(hatch_out["loops"][0][1][1], 22.0)
        self.assertAlmostEqual(hatch_out["loops"][0][1][2], 0.25)
        self.assertAlmostEqual(hatch_out["scale"], 3.0)
        self.assertAlmostEqual(hatch_out["angle"], 120.0)

        dim = {
            "id": "d1",
            "type": "DIMENSION",
            "p1": [0.0, 0.0],
            "p2": [5.0, 0.0],
            "defPt": [5.0, 2.0],
            "textPos": [2.5, 1.0],
            "measured": 5.0,
            "dimType": "linear",
        }
        dim_orig = copy.deepcopy(dim)
        dim_out = cad_scene._transform_entity(dim, mat_rot)
        self.assertEqual(dim, dim_orig)
        self.assertAlmostEqual(dim_out["textPos"][0], 8.0)
        self.assertAlmostEqual(dim_out["textPos"][1], 25.0)
        self.assertAlmostEqual(dim_out["measured"], 10.0)

        wall = {
            "id": "w1",
            "type": "WALL",
            "pts": [[0.0, 0.0], [10.0, 0.0]],
            "thickness": 0.2,
            "height": 3.0,
            "openings": [{"id": "op1", "offset": 2.0, "width": 1.0, "height": 2.1, "sill": 0.9}],
        }
        wall_orig = copy.deepcopy(wall)
        wall_out = cad_scene._transform_entity(wall, mat_rot)
        self.assertEqual(wall, wall_orig)
        self.assertIsNot(wall_out["openings"], wall["openings"])
        self.assertIsNot(wall_out["openings"][0], wall["openings"][0])
        self.assertAlmostEqual(wall_out["pts"][1][0], 10.0)
        self.assertAlmostEqual(wall_out["pts"][1][1], 40.0)
        self.assertAlmostEqual(wall_out["thickness"], 0.4)
        self.assertAlmostEqual(wall_out["height"], 6.0)
        self.assertAlmostEqual(wall_out["openings"][0]["offset"], 4.0)
        self.assertAlmostEqual(wall_out["openings"][0]["width"], 2.0)
        self.assertAlmostEqual(wall_out["openings"][0]["height"], 4.2)
        self.assertAlmostEqual(wall_out["openings"][0]["sill"], 1.8)

    def test_compose_affine_matches_sequential_points(self) -> None:
        parent = (0.0, 2.0, -2.0, 0.0, 100.0, 50.0)
        local = (-1.5, 0.5, 0.5, 1.5, 7.0, -3.0)
        comp = cad_scene.compose_affine(parent, local)
        for pt in ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (12.5, -4.25)):
            lx, ly = cad_scene._transform_point(pt[0], pt[1], local)
            ex, ey = cad_scene._transform_point(lx, ly, parent)
            cx, cy = cad_scene._transform_point(pt[0], pt[1], comp)
            self.assertAlmostEqual(cx, ex, places=9)
            self.assertAlmostEqual(cy, ey, places=9)

    def test_cad_scene_words_and_lines_nested_inserts_and_layers(self) -> None:
        scene = {
            "frame": {"minX": 0.0, "minY": 0.0, "maxX": 100.0, "maxY": 100.0},
            "viewport": {"logical_w": 2000.0, "logical_h": 2000.0},
            "layers": [
                {"name": "0", "on": True, "frozen": False},
                {"name": "A-TEXT", "on": True, "frozen": False},
                {"name": "A-ATTR", "on": True, "frozen": False},
                {"name": "A-OFF", "on": False, "frozen": False},
                {"name": "A-FROZEN", "on": True, "frozen": True},
            ],
            "blocks": {
                "INNER_TXT": {
                    "base": [0.0, 0.0],
                    "entities": [
                        {"type": "LINE", "x1": 0, "y1": 0, "x2": 10, "y2": 10, "layer": "0"},
                        {"type": "TEXT", "text": "INNER-LBL", "x": 5.0, "y": 0.0, "height": 2.0, "layer": "0"},
                        {"type": "MTEXT", "text": "LINE1\\P%%c100", "x": 0.0, "y": 5.0, "height": 2.0, "layer": "A-TEXT"},
                        {"type": "DIMENSION", "p1": [0.0, 0.0], "p2": [4.0, 0.0], "measured": 4.0, "dimType": "linear", "layer": "0"},
                        {"type": "TEXT", "text": "HIDDEN-OFF", "x": 1.0, "y": 1.0, "height": 2.0, "layer": "A-OFF"},
                        {"type": "TEXT", "text": "HIDDEN-FROZEN", "x": 1.0, "y": 1.0, "height": 2.0, "layer": "A-FROZEN"},
                    ],
                },
                "OUTER_BLK": {
                    "base": [0.0, 0.0],
                    "entities": [
                        {"type": "ATTDEF", "tag": "PANEL", "x": 2.0, "y": 0.0, "height": 2.0, "layer": "A-ATTR"},
                        {"type": "INSERT", "block": "INNER_TXT", "x": 10.0, "y": 0.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0, "layer": "0"},
                    ],
                },
                "MIRROR_BLK": {
                    "base": [0.0, 0.0],
                    "entities": [
                        {"type": "TEXT", "text": "MIRROR-TXT", "x": 10.0, "y": 5.0, "height": 2.0, "layer": "0"},
                    ],
                },
                "CYCLE_A": {
                    "base": [0.0, 0.0],
                    "entities": [
                        {"type": "INSERT", "block": "CYCLE_B", "x": 0.0, "y": 0.0, "layer": "0"},
                    ],
                },
                "CYCLE_B": {
                    "base": [0.0, 0.0],
                    "entities": [
                        {"type": "INSERT", "block": "CYCLE_A", "x": 0.0, "y": 0.0, "layer": "0"},
                    ],
                },
            },
            "entities": [
                # Rotated 90 deg CCW and scaled 2x at (50, 20):
                # ATTDEF (2,0) -> local (2,0) -> world (50, 24) -> nx=0.50, ny=0.76
                # INNER_TXT at (10,0) -> INNER-LBL at (15,0) -> world (50, 50) -> nx=0.50, ny=0.50
                # DIMENSION measured=4.0 * scale 2 = 8
                {
                    "type": "INSERT",
                    "block": "OUTER_BLK",
                    "x": 50.0,
                    "y": 20.0,
                    "sx": 2.0,
                    "sy": 2.0,
                    "rotation": 90.0,
                    "layer": "A-TEXT",
                    "attribs": {"panel": "LP-1A"},
                },
                # Mirrored sx=-1, sy=1 at (60, 10): MIRROR-TXT (10,5) -> world (50, 15) -> nx=0.50, ny=0.85
                {
                    "type": "INSERT",
                    "block": "MIRROR_BLK",
                    "x": 60.0,
                    "y": 10.0,
                    "sx": -1.0,
                    "sy": 1.0,
                    "rotation": 0.0,
                    "layer": "A-TEXT",
                },
                # Cycle block should not hang
                {"type": "INSERT", "block": "CYCLE_A", "x": 0.0, "y": 0.0, "layer": "A-TEXT"},
                # Frozen root insert should be skipped entirely
                {
                    "type": "INSERT",
                    "block": "MIRROR_BLK",
                    "x": 0.0,
                    "y": 0.0,
                    "layer": "A-FROZEN",
                    "attribs": {"tag": "MUST-SKIP"},
                },
            ],
        }

        with mock.patch.object(cad_scene, "_transform_entity", side_effect=AssertionError("must not call _transform_entity")):
            words, lines_out, blocks_out, W, H = sheet_image.cad_scene_words_and_lines(scene)

        self.assertAlmostEqual(W, 1000.0)
        self.assertAlmostEqual(H, 1000.0)
        by_text = {ln["text"]: ln for ln in lines_out}
        self.assertIn("LP-1A", by_text)
        self.assertEqual(by_text["LP-1A"]["layer"], "A-ATTR")
        self.assertAlmostEqual(by_text["LP-1A"]["bbox"][0], 0.50, places=3)
        self.assertAlmostEqual(by_text["LP-1A"]["bbox"][3], 0.76, places=3)

        self.assertIn("INNER-LBL", by_text)
        self.assertEqual(by_text["INNER-LBL"]["layer"], "A-TEXT")
        self.assertAlmostEqual(by_text["INNER-LBL"]["bbox"][0], 0.50, places=3)
        self.assertAlmostEqual(by_text["INNER-LBL"]["bbox"][3], 0.50, places=3)

        self.assertIn("LINE1", by_text)
        self.assertIn("Ø100", by_text)
        self.assertIn("8", by_text)  # measured 4.0 * scale 2.0

        self.assertIn("MIRROR-TXT", by_text)
        self.assertAlmostEqual(by_text["MIRROR-TXT"]["bbox"][0], 0.50, places=3)
        self.assertAlmostEqual(by_text["MIRROR-TXT"]["bbox"][3], 0.85, places=3)

        self.assertNotIn("HIDDEN-OFF", by_text)
        self.assertNotIn("HIDDEN-FROZEN", by_text)
        self.assertNotIn("MUST-SKIP", by_text)
        self.assertGreater(len(words), 0)
        self.assertGreater(len(blocks_out), 0)

    def test_cad_scene_words_and_lines_stress_1000_inserts(self) -> None:
        fixture_entities = [
            {"type": "LINE", "x1": float(i), "y1": 0.0, "x2": float(i), "y2": 5.0, "layer": "0"}
            for i in range(40)
        ] + [
            {"type": "CIRCLE", "cx": float(i), "cy": 2.5, "r": 1.0, "layer": "0"}
            for i in range(5)
        ] + [
            {"type": "LWPOLYLINE", "pts": [[0.0, 0.0], [2.0, 0.0], [2.0, 2.0]], "closed": True, "layer": "0"}
            for _ in range(5)
        ]
        self.assertEqual(len(fixture_entities), 50)

        entities = [
            {"type": "INSERT", "block": "FIXTURE_50", "x": float(i % 50) * 2.0, "y": float(i // 50) * 2.0, "layer": "E-LITE"}
            for i in range(1000)
        ]
        for j in range(10):
            entities.append({
                "type": "INSERT",
                "block": "TAG_WRAPPER",
                "x": float(j * 10),
                "y": 50.0,
                "layer": "E-TEXT",
                "attribs": {"CIRCUIT": f"C-{j + 1}"},
            })

        scene = {
            "frame": {"minX": 0.0, "minY": 0.0, "maxX": 200.0, "maxY": 200.0},
            "viewport": {"logical_w": 2400.0, "logical_h": 1695.0},
            "layers": [
                {"name": "0", "on": True, "frozen": False},
                {"name": "E-LITE", "on": True, "frozen": False},
                {"name": "E-TEXT", "on": True, "frozen": False},
            ],
            "blocks": {
                "FIXTURE_50": {"base": [0.0, 0.0], "entities": fixture_entities},
                "LEAF_TXT": {
                    "base": [0.0, 0.0],
                    "entities": [
                        {"type": "LINE", "x1": 0.0, "y1": 0.0, "x2": 1.0, "y2": 1.0, "layer": "0"},
                        {"type": "TEXT", "text": "LED-DOWNLIGHT", "x": 1.0, "y": 1.0, "height": 2.0, "layer": "0"},
                    ],
                },
                "TAG_WRAPPER": {
                    "base": [0.0, 0.0],
                    "entities": [
                        {"type": "ATTDEF", "tag": "CIRCUIT", "x": 0.5, "y": 0.5, "height": 2.0, "layer": "0"},
                        {"type": "INSERT", "block": "LEAF_TXT", "x": 2.0, "y": 0.0, "layer": "0"},
                    ],
                },
            },
            "entities": entities,
        }

        t0 = time.perf_counter()
        _words, lines_out, _blocks, _W, _H = sheet_image.cad_scene_words_and_lines(scene)
        elapsed = time.perf_counter() - t0

        self.assertLess(elapsed, 0.25, f"stress indexing took {elapsed:.3f}s (expected < 0.25s)")
        texts = [ln["text"] for ln in lines_out]
        self.assertEqual(texts.count("LED-DOWNLIGHT"), 10)
        for j in range(10):
            self.assertIn(f"C-{j + 1}", texts)

    def test_electrical_cache_read_ink_routes_cad_directly_to_walk_ink(self) -> None:
        sentinel = {"segs": [], "lum": None, "page_pt": (100.0, 100.0), "flags": [], "fills": [], "width": None, "rgb": None}
        with mock.patch.object(electrical_cache, "_fast_ink", side_effect=AssertionError("_fast_ink must not be called for .cad")) as fast_mock, \
             mock.patch.object(electrical_cache, "_walk_ink", return_value=sentinel) as walk_mock:
            res1 = electrical_cache._read_ink(Path("."), "R1-FTD-PENERANGAN.cad")
            res2 = electrical_cache._read_ink(Path("."), "R1-FTD-PENERANGAN.CAD#2")
        self.assertIs(res1, sentinel)
        self.assertIs(res2, sentinel)
        fast_mock.assert_not_called()
        self.assertEqual(walk_mock.call_count, 2)

    def test_vision_parse_scale_skips_cad_sheets(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cad_path = Path(tmpdir) / "R1-FTD-PENERANGAN.cad"
            cad_path.write_text('{"format":"ibk-cad"}', encoding="utf-8")
            with mock.patch.object(auto_scale, "_source", return_value=(cad_path, 0)), \
                 mock.patch.object(auto_scale, "vision_scale_enabled", return_value=True), \
                 mock.patch.object(pdfdoc, "page_size", side_effect=AssertionError("page_size must not be called for .cad")) as page_size_mock, \
                 mock.patch.object(pdfdoc, "render_png", side_effect=AssertionError("render_png must not be called for .cad")) as render_png_mock:
                result = auto_scale.vision_parse_scale("proj-cad", "R1-FTD-PENERANGAN.cad")
        self.assertIsNone(result)
        page_size_mock.assert_not_called()
        render_png_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
