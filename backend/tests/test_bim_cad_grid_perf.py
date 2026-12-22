"""Unit and performance tests for native CAD scene grid detection in ``bim_levels``."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import bim_levels


def _build_nested_grid_scene(*, noise_inserts: int = 1000, entities_per_noise: int = 50) -> dict:
    """Build a synthetic ibk-cad-scene/1 scene with nested rotated/scaled grid blocks and heavy noise."""
    # World frame: [0, 10000] x [0, 8000] mm -> mapped to 2000 x 1600 px (0.2 px per mm)
    frame = {"minX": 0.0, "minY": 0.0, "maxX": 10000.0, "maxY": 8000.0}

    # Nested bubble symbol: inner circle at local (10, 10) with base (10, 10) -> centered at origin
    inner_circle_blk = {
        "base": [10.0, 10.0],
        "entities": [
            {"type": "CIRCLE", "layer": "0", "cx": 10.0, "cy": 10.0, "r": 100.0},
            # Short noise crosshairs inside bubble (should be fast-skipped as LINE)
            {"type": "LINE", "layer": "0", "x1": 0.0, "y1": 10.0, "x2": 20.0, "y2": 10.0},
        ],
    }

    # Outer bubble block: inserts inner circle at (0, 0) scaled 1.5x (r_world = 150 -> r_px = 30)
    outer_bubble_blk = {
        "base": [0.0, 0.0],
        "entities": [
            {"type": "INSERT", "layer": "0", "block": "INNER_CIRCLE", "x": 0.0, "y": 0.0, "sx": 1.5, "sy": 1.5, "rotation": 45.0},
        ],
    }

    # Rotated grid line block: horizontal local line of length 6000 rotated 90 deg -> vertical line!
    grid_line_blk = {
        "base": [0.0, 0.0],
        "entities": [
            {"type": "LINE", "layer": "0", "x1": 0.0, "y1": 0.0, "x2": 3000.0, "y2": 0.0},
        ],
    }

    # Nested bubble with TEXT inside block (no attribs, positioned via block rotation + scale)
    text_bubble_blk = {
        "base": [5.0, 5.0],
        "entities": [
            {"type": "CIRCLE", "layer": "0", "cx": 5.0, "cy": 5.0, "r": 150.0},
            {"type": "MTEXT", "layer": "0", "x": 5.0, "y": 5.0, "text": "B"},
        ],
    }

    # Heavy fixture block: 50 short lines, hatches, lwpolylines, arcs, and non-grid texts
    fixture_ents = []
    for i in range(entities_per_noise):
        kind = i % 5
        if kind == 0:
            fixture_ents.append({"type": "LINE", "layer": "E-LIGHT", "x1": float(i), "y1": 0.0, "x2": float(i + 40), "y2": 30.0})
        elif kind == 1:
            fixture_ents.append({"type": "HATCH", "layer": "E-LIGHT", "loops": [[[0, 0], [50, 0], [50, 50], [0, 50]]]})
        elif kind == 2:
            fixture_ents.append({"type": "LWPOLYLINE", "layer": "E-LIGHT", "pts": [[0, 0], [30, 0], [30, 30]], "closed": True})
        elif kind == 3:
            fixture_ents.append({"type": "ARC", "layer": "E-LIGHT", "cx": 15.0, "cy": 15.0, "r": 10.0, "startAngle": 0.0, "endAngle": 3.14})
        else:
            fixture_ents.append({"type": "TEXT", "layer": "E-LIGHT", "x": 5.0, "y": 5.0, "text": "LED DOWNLIGHT 12W"})

    noise_blk = {"base": [0.0, 0.0], "entities": fixture_ents}

    # Nested noise wrapper block
    noise_group_blk = {
        "base": [0.0, 0.0],
        "entities": [
            {"type": "INSERT", "layer": "E-LIGHT", "block": "FIXTURE_NOISE", "x": 0.0, "y": 0.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0},
        ],
    }

    entities: list[dict] = [
        # Vertical grid line "1" at x=2000 (drawn via rotated+scaled block: length 3000 * sx=2 -> 6000, y=1000..7000)
        {"type": "INSERT", "layer": "A-GRID", "block": "GRID_LINE_BLK", "x": 2000.0, "y": 1000.0, "sx": 2.0, "sy": 1.0, "rotation": 90.0},
        # Vertical grid line "2" at x=7000 (direct root LINE)
        {"type": "LINE", "layer": "0", "x1": 7000.0, "y1": 1000.0, "x2": 7000.0, "y2": 7000.0},
        # Horizontal grid line "A" at y=2000 (direct root LINE)
        {"type": "LINE", "layer": "0", "x1": 1500.0, "y1": 2000.0, "x2": 8500.0, "y2": 2000.0},
        # Horizontal grid line "B" at y=6000 (direct root LINE)
        {"type": "LINE", "layer": "0", "x1": 1500.0, "y1": 6000.0, "x2": 8500.0, "y2": 6000.0},
        # Bubble "1" at (2000, 7200) via dict attrib on non-grid layer (must match via nested circle!)
        {"type": "INSERT", "layer": "ANNO", "block": "OUTER_BUBBLE", "x": 2000.0, "y": 7200.0, "sx": 1.0, "sy": 1.0, "rotation": 30.0, "attribs": {"NUM": "1"}},
        # Bubble "2" at (7000, 7200) via list attrib with explicit coordinates
        {"type": "INSERT", "layer": "ANNO", "block": "OUTER_BUBBLE", "x": 7000.0, "y": 7200.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0, "attribs": [{"text": "2", "x": 7000.0, "y": 7200.0}]},
        # Bubble "A" at (1300, 2000) via nested circle + root TEXT
        {"type": "INSERT", "layer": "ANNO", "block": "OUTER_BUBBLE", "x": 1300.0, "y": 2000.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0},
        {"type": "TEXT", "layer": "ANNO", "x": 1300.0, "y": 2000.0, "text": "A"},
        # Bubble "B" at (1300, 6000) via MTEXT+CIRCLE inside block with non-zero base
        {"type": "INSERT", "layer": "ANNO", "block": "TEXT_BUBBLE_BLK", "x": 1300.0, "y": 6000.0, "sx": 1.0, "sy": 1.0, "rotation": 90.0},
        # Hidden layer grid line + bubble (should be ignored)
        {"type": "LINE", "layer": "HIDDEN-GRID", "x1": 4500.0, "y1": 1000.0, "x2": 4500.0, "y2": 7000.0},
        {"type": "TEXT", "layer": "HIDDEN-GRID", "x": 4500.0, "y": 7200.0, "text": "9"},
    ]

    # Add 1,000 noise fixture INSERTs
    for idx in range(noise_inserts):
        nx = 500.0 + (idx % 50) * 180.0
        ny = 500.0 + (idx // 50) * 320.0
        entities.append({
            "type": "INSERT",
            "layer": "E-LIGHT",
            "block": "NOISE_GROUP",
            "x": nx,
            "y": ny,
            "sx": 1.0,
            "sy": 1.0,
            "rotation": float((idx * 15) % 360),
        })

    return {
        "schema": "ibk-cad-scene/1",
        "frame": frame,
        "layers": [
            {"name": "0", "on": True, "frozen": False},
            {"name": "A-GRID", "on": True, "frozen": False},
            {"name": "ANNO", "on": True, "frozen": False},
            {"name": "E-LIGHT", "on": True, "frozen": False},
            {"name": "HIDDEN-GRID", "on": False, "frozen": False},
        ],
        "blocks": {
            "INNER_CIRCLE": inner_circle_blk,
            "OUTER_BUBBLE": outer_bubble_blk,
            "GRID_LINE_BLK": grid_line_blk,
            "TEXT_BUBBLE_BLK": text_bubble_blk,
            "FIXTURE_NOISE": noise_blk,
            "NOISE_GROUP": noise_group_blk,
        },
        "entities": entities,
    }


class TestCadGridDetectionPerf(unittest.TestCase):
    def test_nested_blocks_and_heavy_noise_perf(self) -> None:
        scene = _build_nested_grid_scene(noise_inserts=1000, entities_per_noise=50)
        import cad_scene

        with mock.patch.object(cad_scene, "_transform_entity", side_effect=AssertionError("_transform_entity must not be called")):
            t0 = time.perf_counter()
            grids = bim_levels._detect_grids_from_cad_scene(scene, 2000.0, 1600.0)
            elapsed = time.perf_counter() - t0

        self.assertLess(elapsed, 0.25, f"Expected < 0.25s, got {elapsed:.3f}s")
        by_key = {(g["axis"], g["label"]): g for g in grids}
        self.assertEqual(set(by_key.keys()), {("x", "1"), ("x", "2"), ("y", "A"), ("y", "B")})
        self.assertAlmostEqual(by_key[("x", "1")]["pos_px"], 400.0, delta=1.0)
        self.assertAlmostEqual(by_key[("x", "2")]["pos_px"], 1400.0, delta=1.0)
        # y_px = (1 - y / 8000) * 1600 -> y=2000 => 1200, y=6000 => 400
        self.assertAlmostEqual(by_key[("y", "A")]["pos_px"], 1200.0, delta=1.0)
        self.assertAlmostEqual(by_key[("y", "B")]["pos_px"], 400.0, delta=1.0)

    def test_spatial_circle_bucket_path_over_200_circles(self) -> None:
        frame = {"minX": 0.0, "minY": 0.0, "maxX": 10000.0, "maxY": 8000.0}
        entities: list[dict] = [
            {"type": "LINE", "layer": "0", "x1": 2500.0, "y1": 1000.0, "x2": 2500.0, "y2": 7000.0},
            {"type": "LINE", "layer": "0", "x1": 7500.0, "y1": 1000.0, "x2": 7500.0, "y2": 7000.0},
            {"type": "LINE", "layer": "0", "x1": 1000.0, "y1": 3000.0, "x2": 9000.0, "y2": 3000.0},
            # Real bubble circles
            {"type": "CIRCLE", "layer": "ANNO", "cx": 2500.0, "cy": 7200.0, "r": 120.0},
            {"type": "TEXT", "layer": "ANNO", "x": 2500.0, "y": 7200.0, "text": "1"},
            {"type": "CIRCLE", "layer": "ANNO", "cx": 1000.0, "cy": 3000.0, "r": 120.0},
            {"type": "TEXT", "layer": "ANNO", "x": 1000.0, "y": 3000.0, "text": "A"},
            # Stray text near line x=7500 WITHOUT any circle and NOT on grid layer -> must NOT match
            {"type": "TEXT", "layer": "ANNO", "x": 7500.0, "y": 7200.0, "text": "2"},
        ]
        # Add 350 decoy circles elsewhere so len(circles) > 200 triggers spatial hash grid
        for i in range(350):
            cx = 500.0 + (i % 25) * 350.0
            cy = 500.0 + (i // 25) * 400.0
            if abs(cx - 7500.0) < 400.0 and abs(cy - 7200.0) < 400.0:
                continue
            entities.append({"type": "CIRCLE", "layer": "ANNO", "cx": cx, "cy": cy, "r": 60.0})

        scene = {
            "schema": "ibk-cad-scene/1",
            "frame": frame,
            "layers": [{"name": "0", "on": True, "frozen": False}, {"name": "ANNO", "on": True, "frozen": False}],
            "blocks": {},
            "entities": entities,
        }
        grids = bim_levels._detect_grids_from_cad_scene(scene, 2000.0, 1600.0)
        by_key = {(g["axis"], g["label"]): g for g in grids}
        self.assertEqual(set(by_key.keys()), {("x", "1"), ("y", "A")})

    def test_cyclic_blocks_are_safe(self) -> None:
        scene = {
            "schema": "ibk-cad-scene/1",
            "frame": {"minX": 0.0, "minY": 0.0, "maxX": 1000.0, "maxY": 1000.0},
            "layers": [{"name": "A-GRID", "on": True, "frozen": False}],
            "blocks": {
                "BLK_A": {"base": [0.0, 0.0], "entities": [{"type": "INSERT", "layer": "0", "block": "BLK_B", "x": 0.0, "y": 0.0}]},
                "BLK_B": {"base": [0.0, 0.0], "entities": [{"type": "INSERT", "layer": "0", "block": "BLK_A", "x": 0.0, "y": 0.0}]},
            },
            "entities": [
                {"type": "INSERT", "layer": "A-GRID", "block": "BLK_A", "x": 100.0, "y": 100.0},
                {"type": "LINE", "layer": "A-GRID", "x1": 200.0, "y1": 100.0, "x2": 200.0, "y2": 900.0},
                {"type": "TEXT", "layer": "A-GRID", "x": 200.0, "y": 920.0, "text": "1"},
            ],
        }
        grids = bim_levels._detect_grids_from_cad_scene(scene, 1000.0, 1000.0)
        self.assertEqual([(g["axis"], g["label"]) for g in grids], [("x", "1")])


if __name__ == "__main__":
    unittest.main()
