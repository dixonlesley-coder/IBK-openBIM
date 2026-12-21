"""Unit tests for metric & P0 architectural takeoff fixes:
1. main._bim_and_canvas_openings offset centering & scale-aware tolerances
2. main._pick_wall_legend_defaults avoiding accent/stone/feature paint as int_std fallback
3. wall_openings.feet() and size_pair() metric + imperial parsing
4. wall_openings._is_window_table() Indonesian/metric schedules
5. roof_takeoff.read_scale() metric ratio parsing alongside imperial
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main
import roof_takeoff
import wall_openings


def _fake_page(lines: list[tuple[tuple[float, float, float, float], str]]):
    """Build a minimal fake page compatible with roof_takeoff._lines(page)."""
    words = []
    for (x0, y0, x1, y1), text in lines:
        words.append((x0, y0, x1, y1, text, 0, len(words), 0))

    class _FakePage:
        def get_text(self, mode="words"):
            if mode == "words":
                return words
            if mode == "dict":
                return {
                    "blocks": [
                        {
                            "type": 0,
                            "lines": [
                                {
                                    "bbox": bbox,
                                    "spans": [{"bbox": bbox, "text": txt}],
                                }
                                for bbox, txt in lines
                            ],
                        }
                    ]
                }
            return "\n".join(txt for _, txt in lines)

    return _FakePage()


class BimOpeningsAndTolerancesTests(unittest.TestCase):
    def test_opening_norm_tolerances_scale_aware_and_fallback(self):
        # Fallback when scale unavailable
        self.assertEqual(main._opening_norm_tolerances(0, 0), (0.018, 0.015))
        self.assertEqual(main._opening_norm_tolerances(1000, 700), (0.018, 0.015))

        # 1:50 (more meters per unit? No: fewer meters across the sheet => larger norm tol)
        d_50, w_50 = main._opening_norm_tolerances(1000, 700, meters_per_px=0.01)
        d_200, w_200 = main._opening_norm_tolerances(1000, 700, meters_per_px=0.04)
        self.assertGreater(d_50, d_200)
        self.assertGreater(w_50, w_200)

        # units_per_px in meters vs feet
        d_m, w_m = main._opening_norm_tolerances(1000, 700, units_per_px=0.02, unit="m")
        d_ft, w_ft = main._opening_norm_tolerances(1000, 700, units_per_px=0.02 / 0.3048, unit="ft")
        self.assertAlmostEqual(d_m, d_ft, places=4)
        self.assertAlmostEqual(w_m, w_ft, places=4)

    def test_bim_and_canvas_openings_centers_offset_m(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "proj-1"
            (pdir / "source").mkdir(parents=True)
            sheet = "plan.pdf#1"
            # Wall from x=0 to x=10m at y=5m. Door offset_m=2.0, width_m=1.2 => centered at 2.6m.
            bim = {
                "sheet_alignments": {
                    sheet: {
                        "sheet_id": sheet,
                        "floor_index": 0,
                        "method": "grid_vision",
                        "meters_per_px": 0.02,
                    }
                },
                "elements": [
                    {
                        "id": "w1",
                        "kind": "wall",
                        "floor_index": 0,
                        "x1_m": 0.0,
                        "y1_m": 5.0,
                        "x2_m": 10.0,
                        "y2_m": 5.0,
                        "openings": [
                            {
                                "id": "d1",
                                "kind": "door",
                                "tag": "P1",
                                "offset_m": 2.0,
                                "width_m": 1.2,
                                "height_m": 2.1,
                            },
                            {
                                # Near end past len - width + 0.25 => should NOT shift further
                                "id": "d2",
                                "kind": "door",
                                "tag": "P2",
                                "offset_m": 9.3,
                                "width_m": 1.2,
                                "height_m": 2.1,
                            },
                        ],
                    }
                ],
            }
            (pdir / "bim_model.json").write_text(json.dumps(bim), encoding="utf-8")

            # Use identity mapping: 1m -> 10px on a 1000x1000px sheet (W_pt=H_pt=500)
            def _fake_world_to_px(_al, x_m, y_m):
                return x_m * 100.0, y_m * 100.0

            target = [
                {
                    "id": "room-1",
                    "verts_norm": [[0.0, 0.5], [1.0, 0.5], [1.0, 0.7], [0.0, 0.7]],
                }
            ]
            with (
                patch.object(main.store, "PROJECTS_DIR", Path(tmp)),
                patch("sheet_image.sheet_page_pt", return_value=(500.0, 500.0, 0)),
                patch("bim_levels.world_m_to_sheet_px", side_effect=_fake_world_to_px),
            ):
                by_shape, stats = main._bim_and_canvas_openings("proj-1", {}, sheet, sheet, target)

            self.assertEqual(stats["bim_candidates"], 2)
            self.assertEqual(stats["matched"], 2)
            ops = {op["mark"]: op for op in by_shape["room-1"]}
            # d1 centered: (2.0 + 0.5 * 1.2) = 2.6m -> 260px / 1000px = 0.26
            self.assertAlmostEqual(ops["P1"]["at"][0], 0.26, places=4)
            # d2 already near/beyond center clamp (9.3 > 10 - 1.2 + 0.25 = 9.05) -> stays at 9.3m -> 0.93
            self.assertAlmostEqual(ops["P2"]["at"][0], 0.93, places=4)


class WallLegendDefaultsTests(unittest.TestCase):
    def test_avoids_accent_or_stone_paint_when_neutral_exists(self):
        legend = {
            "w01": {"code": "W.01", "role": "paint", "text": "Accent Wall Paint Feature Blue"},
            "w02": {"code": "W.02", "role": "paint", "text": "Stone Texture Exterior"},
            "w14": {"code": "W.14", "role": "paint", "text": "Cat Dinding Dalam White"},
        }
        got = main._pick_wall_legend_defaults(legend)
        self.assertEqual(got["int_std"], "W.14")

    def test_avoids_accent_paint_in_bare_fallback(self):
        legend = {
            "w01": {"code": "W.01", "role": "paint", "text": "Feature Accent Coating"},
            "w02": {"code": "W.02", "role": "paint", "text": "Matte Acrylic Coat"},
        }
        got = main._pick_wall_legend_defaults(legend)
        self.assertEqual(got["int_std"], "W.02")


class WallOpeningsMetricTests(unittest.TestCase):
    def test_feet_imperial_and_metric(self):
        # Imperial unchanged
        self.assertEqual(wall_openings.feet("3'-0\""), 3.0)
        self.assertEqual(wall_openings.feet("3' - 1 1/8\""), 3.094)
        self.assertEqual(wall_openings.feet('36"'), 3.0)

        # Explicit metric units
        self.assertAlmostEqual(wall_openings.feet("900mm"), 2.953, places=3)
        self.assertAlmostEqual(wall_openings.feet("1200 mm"), 3.937, places=3)
        self.assertAlmostEqual(wall_openings.feet("90cm"), 2.953, places=3)
        self.assertAlmostEqual(wall_openings.feet("0.90 m"), 2.953, places=3)
        self.assertAlmostEqual(wall_openings.feet("2.10m"), 6.890, places=3)

        # Bare number requires metric=True
        self.assertIsNone(wall_openings.feet("900"))
        self.assertAlmostEqual(wall_openings.feet("900", metric=True), 2.953, places=3)
        self.assertAlmostEqual(wall_openings.feet("2.1", metric=True), 6.890, places=3)

    def test_size_pair_metric_and_imperial(self):
        self.assertEqual(wall_openings.size_pair('3\'-0" x 7\'-0" x 1-3/4"'), (3.0, 7.0))
        self.assertEqual(wall_openings.size_pair("900x2100"), (2.953, 6.89))
        self.assertEqual(wall_openings.size_pair("1200mm x 1500mm"), (3.937, 4.921))
        self.assertEqual(wall_openings.size_pair("0.90 x 2.10 m"), (2.953, 6.89))
        self.assertEqual(wall_openings.size_pair("90x210 cm"), (2.953, 6.89))

    def test_is_window_table_indonesian_and_english(self):
        for title in (
            "WINDOW SCHEDULE",
            "STOREFRONT TYPES",
            "JENDELA",
            "KUSEN",
            "DAFTAR KUSEN",
            "PINTU & JENDELA",
            "JADWAL PINTU DAN JENDELA",
        ):
            with self.subTest(title=title):
                self.assertTrue(wall_openings._is_window_table({"title": title, "rows": []}))

        # Indonesian headers without title
        self.assertTrue(
            wall_openings._is_window_table(
                {"title": "", "rows": [{"cells": {"KODE": "J1", "KUSEN": "ALUM", "UKURAN": "1200x1500"}}]}
            )
        )
        # Pure door-only table should not match as window table
        self.assertFalse(wall_openings._is_window_table({"title": "DAFTAR PINTU", "rows": []}))


class RoofTakeoffMetricScaleTests(unittest.TestCase):
    def test_read_scale_metric_ratios(self):
        cases = [
            ("1:50", 864.0 / 50.0),
            ("1:100", 864.0 / 100.0),
            ("1:150", 864.0 / 150.0),
            ("1:200", 864.0 / 200.0),
            ("SKALA 1 : 150", 864.0 / 150.0),
            ('1/4" = 1\'-0"', 18.0),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                with patch.object(roof_takeoff, "_lines", return_value=[((10, 10, 100, 20), text)]):
                    res = roof_takeoff.read_scale(object())
                self.assertIsNotNone(res["pt_per_ft"])
                self.assertAlmostEqual(res["pt_per_ft"], expected, places=4)

    def test_read_scale_ignores_bare_slope_ratio(self):
        with patch.object(roof_takeoff, "_lines", return_value=[((10, 10, 80, 20), "SLOPE 1:12")]):
            res = roof_takeoff.read_scale(object())
        self.assertIsNone(res["pt_per_ft"])

    def test_read_scale_picks_nearest_roof_plan_title(self):
        lines = [
            ((10, 10, 120, 20), "ROOF PLAN"),
            ((10, 25, 120, 35), "SCALE 1:100"),
            ((500, 500, 620, 510), "1:50"),
        ]
        with patch.object(roof_takeoff, "_lines", return_value=lines):
            res = roof_takeoff.read_scale(object())
        self.assertAlmostEqual(res["pt_per_ft"], 864.0 / 100.0, places=4)


if __name__ == "__main__":
    unittest.main()
