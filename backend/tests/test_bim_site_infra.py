"""Unit tests for generalized Site Plan Registration & Full Site Infrastructure 3D BIM."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import bim_builder
import bim_model
import bim_site_infra


def _make_grid_bim() -> dict:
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
        {"index": 2, "name": "Lobby", "elevation_m": 0.0, "height_m": 1.21},
    ]
    return {
        "schema": bim_model.SCHEMA_VERSION,
        "project_id": "test-site-infra",
        "rev": 1,
        "levels": levels,
        "ground_index": 2,
        "grids": grids,
        "sheet_alignments": {
            "A12-001": {"sheet_no": "A12-001", "sheet_title": "DENAH KANTIN", "floor_index": 1},
            "A13-001": {"sheet_no": "A13-001", "sheet_title": "DENAH POS SATPAM", "floor_index": 1},
            "A13-004": {"sheet_no": "A13-004", "sheet_title": "RUANG UTILITAS", "floor_index": 1},
            "A14-001": {"sheet_no": "A14-001", "sheet_title": "DETAIL AREA ENTRANCE PAGAR & PORTAL", "floor_index": 1},
        },
        "elements": [
            bim_model.normalize_element({
                "id": "w_main",
                "kind": "wall",
                "floor_index": 1,
                "x1_m": 0.0,
                "y1_m": 0.0,
                "x2_m": 44.0,
                "y2_m": 0.0,
                "thickness_m": 0.15,
                "height_m": 2.79,
            })
        ],
        "rooms": [],
    }


def _make_registered_layout() -> dict:
    return {
        "registered": True,
        "primary_sheet": "A1-002",
        "source_sheets": ["A1-001", "A1-002"],
        "rotation_deg": -15.06,
        "scale_pt_per_m": 14.17,
        "bounds": (0.0, 44.0, -15.0, 0.0),
        "anchors": {},
        "elevations_m": {
            "road": -1.49,
            "entrance_mid": -0.99,
            "upper_deck": -0.49,
            "dropoff": -0.17,
            "parking": -0.48,
            "lower_yard": -2.94,
            "canteen": -2.80,
            "corridor": -2.74,
        },
        "frontage": {
            "start": [-11.5, -18.5],
            "end": [-1.2, -41.5],
            "u": [0.4092, -0.9124],
            "n_out": [-0.9124, -0.4092],
        },
        "retaining_line": [[3.17, -19.26], [4.81, -34.85]],
        "east_canteen_line": [[33.26, -17.32], [35.46, -38.32]],
        "court_east_line": [[27.37, -20.53], [29.31, -38.97]],
        "west_park_line": [[-8.70, 1.20], [-9.33, -15.25]],
        "corridor_y": -17.32,
        "site_boundary": [
            [-8.70, 1.40],
            [-9.33, -15.50],
            [-11.50, -18.50],
            [-1.20, -41.50],
            [35.46, -38.32],
            [33.26, -17.32],
            [47.00, -17.32],
            [47.00, 1.40],
        ],
    }


class SiteInfraSchemaTests(unittest.TestCase):
    def test_landscape_3d_polygon_polyline_and_hoop_roundtrip(self):
        ramp = bim_model.normalize_element({
            "id": "ramp_ent",
            "kind": "landscape",
            "subtype": "driveway",
            "floor_index": 1,
            "polygon_3d_m": [[0, -10, 1.3], [4, -10, 1.3], [4, -16, 2.3], [0, -16, 2.3]],
            "thickness_m": 0.16,
            "building": "road",
        })
        self.assertEqual(len(ramp["polygon_3d_m"]), 4)
        self.assertEqual(len(ramp["polygon_m"]), 4)
        self.assertEqual(ramp["building"], "road")

        ditch = bim_model.normalize_element({
            "id": "ud_1",
            "kind": "landscape",
            "subtype": "drainage",
            "floor_index": 1,
            "polyline_m": [[-10, -20, 1.0], [-4, -34, 1.0]],
            "width_m": 0.36,
            "height_m": 0.26,
            "grated": True,
        })
        self.assertEqual(len(ditch["polyline_m"]), 2)
        self.assertTrue(ditch["grated"])
        self.assertAlmostEqual(ditch["width_m"], 0.36, places=3)

        hoop = bim_model.normalize_element({
            "id": "hoop_1",
            "kind": "landscape",
            "subtype": "hoop",
            "floor_index": 1,
            "x_m": 20.0,
            "y_m": -22.0,
            "height_m": 3.05,
            "rotation_deg": 90.0,
        })
        self.assertEqual(hoop["subtype"], "hoop")
        self.assertAlmostEqual(hoop["rotation_deg"], 90.0, places=3)

        canted_roof = bim_model.normalize_element({
            "id": "rf_canteen",
            "kind": "roof",
            "floor_index": 1,
            "polygon_3d_m": [[27, -20, 3.4], [33, -20, 4.0], [35, -38, 4.0], [29, -38, 3.4]],
            "thickness_m": 0.12,
            "slope_deg": 6.0,
            "roof_style": "shed",
        })
        self.assertEqual(len(canted_roof["polygon_3d_m"]), 4)
        self.assertEqual(len(canted_roof["polygon_m"]), 4)


class RotatedGridRegistrationTests(unittest.TestCase):
    def test_fit_rotated_grid_transform_recovers_15deg_site_plan(self):
        bim = _make_grid_bim()
        angle = math.radians(15.06)  # +15 deg in PDF top-down Y (matches A1-002!)
        sc = 14.1732
        ox, oy = 253.2, 603.8
        ux = (math.cos(angle), math.sin(angle))
        uy = (-math.sin(angle), math.cos(angle))

        words = []
        for g in bim["grids"]:
            if g["axis"] == "x":
                wx, wy = g["coord_m"], 3.8
            else:
                wx, wy = 49.0, g["coord_m"]
            px = ox + sc * (wx * ux[0] + wy * uy[0])
            py = oy + sc * (wx * ux[1] + wy * uy[1])
            words.append((px - 3.0, py - 3.0, px + 3.0, py + 3.0, g["label"]))
        # Add noise words that look like grid labels
        words.append((930.0, 40.0, 938.0, 48.0, "B"))
        words.append((929.0, 680.0, 933.0, 684.0, "1"))

        tf = bim_site_infra.fit_rotated_grid_transform(words, bim)
        self.assertIsNotNone(tf)
        self.assertEqual(tf["nx"], 8)
        self.assertEqual(tf["ny"], 4)
        self.assertAlmostEqual(tf["scale"], sc, places=2)
        wx_test, wy_test = tf["pdf_to_world"](
            ox + sc * (22.0 * ux[0] + (-29.5) * uy[0]),
            oy + sc * (22.0 * ux[1] + (-29.5) * uy[1]),
        )
        self.assertAlmostEqual(wx_test, 22.0, places=2)
        self.assertAlmostEqual(wy_test, -29.5, places=2)


class FullSiteSynthesisTests(unittest.TestCase):
    def test_registered_full_site_package_elements(self):
        bim = _make_grid_bim()
        layout = _make_registered_layout()

        ls_els = bim_site_infra.build_landscape_and_infra_elements("test-site-infra", bim, [], layout=layout)
        subtypes = {e["subtype"] for e in ls_els}
        for req in ("road", "sidewalk", "driveway", "parking", "curb", "drainage", "terrace", "retaining_wall", "court", "road_marking", "hoop", "tree"):
            self.assertIn(req, subtypes, f"missing site subtype {req}")

        # Sloped entrance & exit ramps must carry polygon_3d_m with varying Z
        ramps = [e for e in ls_els if e["id"] in ("site_ramp_entrance", "site_ramp_exit")]
        self.assertEqual(len(ramps), 2)
        for r in ramps:
            zs = {p[2] for p in r["polygon_3d_m"]}
            self.assertGreaterEqual(len(zs), 2, f"{r['id']} must slope between road and upper deck")

        # Both open and grated U-ditch drainage segments must be emitted
        drains = [e for e in ls_els if e["subtype"] == "drainage"]
        self.assertTrue(any(d.get("grated") is True for d in drains), "expected grated U-ditch crossings")
        self.assertTrue(any(d.get("grated") is False for d in drains), "expected open U-ditch channels")

        # No tree inside main building footprint [0..44] x [-15..0]
        for tr in (e for e in ls_els if e["subtype"] == "tree"):
            self.assertFalse(0.0 <= tr["x_m"] <= 44.0 and -15.0 <= tr["y_m"] <= 0.0, f"tree inside building: {tr}")

        site_els = bim_site_infra.build_site_structure_elements("test-site-infra", bim, [], layout=layout)
        buildings = {e.get("building") for e in site_els}
        self.assertEqual(buildings, {"canteen", "canopy", "guardhouse", "utility", "fence"})
        self.assertTrue(all(e.get("site_structure") is True for e in site_els))

        # Canteen roof must use true 3D sloped polygon_3d_m
        canteen_roof = next(e for e in site_els if e["id"] == "site_canteen_roof")
        self.assertEqual(len(canteen_roof.get("polygon_3d_m") or []), 4)

        # Both entrance & exit portals must exist
        portal_beams = [e for e in site_els if e["kind"] == "beam" and e.get("code") == "PORTAL"]
        self.assertEqual(len(portal_beams), 2)

    def test_generic_fallback_preserves_bim_builder_contract(self):
        bim = _make_grid_bim()
        ls_els = bim_builder._build_landscape_elements("test-site-infra", bim, [], site_layout={"registered": False})
        self.assertTrue(any(e["id"] == "ls_apron_main" for e in ls_els))
        site_els = bim_builder._build_site_structure_elements("test-site-infra", bim, [], site_layout={"registered": False})
        self.assertEqual({e.get("building") for e in site_els}, {"canteen", "guardhouse", "utility", "fence"})


if __name__ == "__main__":
    unittest.main()
