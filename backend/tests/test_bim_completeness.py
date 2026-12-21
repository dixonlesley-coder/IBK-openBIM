"""Unit tests for 3D BIM completeness: slab voids (holes_m), stairs, roof parapet/framing, site structures, and IFC4 export."""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import bim_builder
import bim_model
from mep_ifc import ifc_export


def _make_school_bim() -> dict:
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
        {"index": 0, "name": "UG", "elevation_m": -3.65, "height_m": 0.86},
        {"index": 1, "name": "LG", "elevation_m": -2.79, "height_m": 2.79},
        {"index": 2, "name": "Lobby", "elevation_m": 0.0, "height_m": 1.21},
        {"index": 3, "name": "Level 1", "elevation_m": 1.21, "height_m": 4.0},
        {"index": 4, "name": "Level 2", "elevation_m": 5.21, "height_m": 4.0},
        {"index": 5, "name": "Mezzanine", "elevation_m": 9.21, "height_m": 4.0},
        {"index": 6, "name": "MEP Floor", "elevation_m": 13.21, "height_m": 3.15},
        {"index": 7, "name": "Roof", "elevation_m": 16.36, "height_m": 3.15},
    ]
    rooms = [
        # Mezzanine (fl 5): court void + 2 stairwells
        {"name": "Void Court", "tag": "VOID", "floor_index": 5, "polygon_m": [[12.5, -13.0], [35.5, -13.0], [35.5, -2.0], [12.5, -2.0]]},
        # MEP (fl 6): court void + west atrium + 2 stairwells
        {"name": "Void Court", "tag": "VOID", "floor_index": 6, "polygon_m": [[12.5, -13.0], [35.5, -13.0], [35.5, -2.0], [12.5, -2.0]]},
        {"name": "West Atrium", "tag": "ATRIUM", "floor_index": 6, "polygon_m": [[1.0, -13.0], [7.5, -13.0], [7.5, -2.0], [1.0, -2.0]]},
    ]
    for fl in (1, 3, 4, 5, 6):
        rooms.append({"name": "West Stair", "tag": "ST-1", "floor_index": fl, "polygon_m": [[8.2, -14.2], [11.8, -14.2], [11.8, -10.2], [8.2, -10.2]]})
        rooms.append({"name": "East Stair", "tag": "ST-2", "floor_index": fl, "polygon_m": [[36.2, -14.2], [39.8, -14.2], [39.8, -10.2], [36.2, -10.2]]})
    return {
        "schema": bim_model.SCHEMA_VERSION,
        "project_id": "test-school",
        "rev": 1,
        "levels": levels,
        "ground_index": 2,
        "grids": grids,
        "sheet_alignments": {
            "A2-001": {"sheet_no": "A2-001", "sheet_title": "DENAH LANTAI", "floor_index": 6, "scale_m_per_px": 0.05},
            "A8-006": {"sheet_no": "A8-006", "sheet_title": "DENAH PINTU & JENDELA MEP", "floor_index": 6, "scale_m_per_px": 0.05},
            "A12-001": {"sheet_no": "A12-001", "sheet_title": "DENAH KANTIN", "floor_index": 2},
            "A13-001": {"sheet_no": "A13-001", "sheet_title": "DENAH POS JAGA", "floor_index": 2},
            "A13-002": {"sheet_no": "A13-002", "sheet_title": "RUANG UTILITAS", "floor_index": 2},
            "A14-001": {"sheet_no": "A14-001", "sheet_title": "DETAIL PAGAR", "floor_index": 2},
        },
        "elements": [],
        "rooms": rooms,
    }


class BimModelSchemaTests(unittest.TestCase):
    def test_slab_holes_m_roundtrip(self):
        el = bim_model.normalize_element({
            "id": "slab_mezz",
            "kind": "slab",
            "floor_index": 5,
            "polygon_m": [[0, -15], [44, -15], [44, 0], [0, 0]],
            "holes_m": [
                [[12, -13], [40, -13], [40, -2], [12, -2]],
                [[1, -14], [2, -14]],  # invalid < 3 pts dropped
            ],
            "thickness_m": 0.15,
            "gross_area_m2": 660.0,
            "void_area_m2": 308.0,
            "net_area_m2": 352.0,
        })
        self.assertEqual(len(el["holes_m"]), 1)
        self.assertEqual(len(el["holes_m"][0]), 4)
        self.assertEqual(el["net_area_m2"], 352.0)

    def test_stair_element_roundtrip(self):
        el = bim_model.normalize_element({
            "id": "st_1",
            "kind": "stair",
            "discipline": "architectural",
            "name": "Main Stair B-C",
            "tag": "ST-1",
            "floor_index": 1,
            "x_m": 10.0,
            "y_m": -12.0,
            "width_m": 1.4,
            "run_m": 3.0,
            "rise_m": 4.0,
            "risers": 22,
            "flights": [
                {"x1_m": 9.0, "y1_m": -10.0, "z1_m": 0.0, "x2_m": 9.0, "y2_m": -13.0, "z2_m": 2.0, "width_m": 1.4, "risers": 11, "tread_m": 0.30, "riser_m": 0.1818},
                {"x1_m": 11.0, "y1_m": -13.0, "z1_m": 2.0, "x2_m": 11.0, "y2_m": -10.0, "z2_m": 4.0, "width_m": 1.4, "risers": 11, "tread_m": 0.30, "riser_m": 0.1818},
            ],
            "landings": [
                {"polygon_m": [[8.2, -14.5], [11.8, -14.5], [11.8, -13.0], [8.2, -13.0]], "z_m": 2.0, "thickness_m": 0.15},
            ],
        })
        self.assertEqual(el["kind"], "stair")
        self.assertEqual(len(el["flights"]), 2)
        self.assertEqual(len(el["landings"]), 1)

    def test_site_structure_metadata_preserved_on_all_kinds(self):
        for kind, extra in (
            ("wall", {"x1_m": 0, "y1_m": 0, "x2_m": 4, "y2_m": 0}),
            ("slab", {"polygon_m": [[0, 0], [4, 0], [4, 4], [0, 4]]}),
            ("roof", {"polygon_m": [[0, 0], [4, 0], [4, 4], [0, 4]]}),
            ("column", {"x_m": 0, "y_m": 0}),
            ("beam", {"x1_m": 0, "y1_m": 0, "x2_m": 4, "y2_m": 0}),
        ):
            el = bim_model.normalize_element({
                "id": f"site_{kind}",
                "kind": kind,
                "site_structure": True,
                "building": "canteen",
                **extra,
            })
            self.assertTrue(el["site_structure"])
            self.assertEqual(el["building"], "canteen")


class BimBuilderCompletenessTests(unittest.TestCase):
    def test_slab_void_cutouts_on_mezz_and_mep(self):
        bim = _make_school_bim()
        els = [
            bim_model.normalize_element({
                "id": "slab_fl5",
                "kind": "slab",
                "discipline": "structural",
                "floor_index": 5,
                "polygon_m": [[0, -15], [44, -15], [44, 0], [0, 0]],
                "thickness_m": 0.13,
            }),
            bim_model.normalize_element({
                "id": "slab_fl6",
                "kind": "slab",
                "discipline": "structural",
                "floor_index": 6,
                "polygon_m": [[0, -15], [44, -15], [44, 0], [0, 0]],
                "thickness_m": 0.13,
            }),
            bim_model.normalize_element({
                "id": "slab_manual",
                "kind": "slab",
                "discipline": "architectural",
                "floor_index": 5,
                "polygon_m": [[0, -15], [44, -15], [44, 0], [0, 0]],
                "manual_edit": True,
            }),
        ]
        added = bim_builder._apply_slab_void_cutouts(bim, els)
        self.assertGreaterEqual(added, 7)
        by_id = {e["id"]: e for e in els}
        # Mezzanine: court void + 2 stairwells = 3 holes
        self.assertEqual(len(by_id["slab_fl5"]["holes_m"]), 3)
        self.assertLess(by_id["slab_fl5"]["net_area_m2"], by_id["slab_fl5"]["gross_area_m2"])
        # MEP: court void + west atrium + 2 stairwells = 4 holes
        self.assertEqual(len(by_id["slab_fl6"]["holes_m"]), 4)
        # Manual edit slab untouched
        self.assertNotIn("holes_m", by_id["slab_manual"])

    def test_stairs_roof_framing_and_site_structures(self):
        bim = _make_school_bim()
        stairs = bim_builder._build_stair_elements("test-school", bim, [])
        self.assertEqual(len(stairs), 8)  # 2 cores * 4 spans
        self.assertTrue(all(s["kind"] == "stair" and len(s["flights"]) == 2 and len(s["landings"]) == 1 for s in stairs))

        els_with_roof = [
            bim_model.normalize_element({
                "id": "rf_main",
                "kind": "roof",
                "discipline": "architectural",
                "floor_index": 7,
                "polygon_m": [[0, -15], [44, -15], [44, 0], [0, 0]],
                "thickness_m": 0.15,
            }),
            *stairs,
        ]
        roof_extra = bim_builder._build_roof_parapet_and_framing(bim, els_with_roof)
        parapets = [e for e in roof_extra if e["kind"] == "wall" and e["tag"] == "WP"]
        penthouses = [e for e in roof_extra if e["kind"] == "wall" and e["tag"] == "W-PH"]
        purlins = [e for e in roof_extra if e["kind"] == "beam" and e["code"] == "CNP-150"]
        self.assertEqual(len(parapets), 4)
        self.assertEqual(len(penthouses), 8)
        self.assertGreaterEqual(len(purlins), 5)

        site_els = bim_builder._build_site_structure_elements("test-school", bim, [])
        buildings = {e.get("building") for e in site_els}
        self.assertEqual(buildings, {"canteen", "guardhouse", "utility", "fence"})
        self.assertTrue(all(e.get("site_structure") is True for e in site_els))

    def test_ifc4_export_supports_slab_voids_and_stairs(self):
        bim = _make_school_bim()
        slab = bim_model.normalize_element({
            "id": "slab_void",
            "kind": "slab",
            "discipline": "structural",
            "floor_index": 5,
            "polygon_m": [[0, -15], [44, -15], [44, 0], [0, 0]],
            "thickness_m": 0.15,
        })
        bim_builder._apply_slab_void_cutouts(bim, [slab])
        stairs = bim_builder._build_stair_elements("test-school", bim, [])
        bim["elements"] = [slab, stairs[0]]

        try:
            ifc_bytes = ifc_export.export_unified_ifc(
                None,
                bim_model=bim,
                disciplines=("architectural", "structural"),
            )
        except ImportError:
            self.skipTest("ifcopenshell not installed")
        text = ifc_bytes.decode("utf-8", errors="ignore")
        self.assertIn("IFCARBITRARYPROFILEDEFWITHVOIDS", text)
        self.assertIn("IFCSTAIRFLIGHT", text)

    def test_enrich_preserves_reviewed_and_skips_manual_edit(self):
        bim = _make_school_bim()
        reviewed_slab = bim_model.normalize_element({
            "id": "str_slab_S1_f5_grid",
            "kind": "slab",
            "discipline": "structural",
            "floor_index": 5,
            "polygon_m": [[0, -15], [44, -15], [44, 0], [0, 0]],
            "thickness_m": 0.13,
            "reviewed": True,
            "manual_edit": False,
        })
        manual_slab = bim_model.normalize_element({
            "id": "arch_slab_manual",
            "kind": "slab",
            "discipline": "architectural",
            "floor_index": 5,
            "polygon_m": [[0, -15], [44, -15], [44, 0], [0, 0]],
            "thickness_m": 0.15,
            "reviewed": True,
            "manual_edit": True,
        })
        reviewed_wall = bim_model.normalize_element({
            "id": "w_mep_rev",
            "kind": "wall",
            "floor_index": 6,
            "x1_m": 0.0,
            "y1_m": 0.0,
            "x2_m": 8.0,
            "y2_m": 0.0,
            "thickness_m": 0.15,
            "height_m": 3.15,
            "reviewed": True,
            "manual_edit": False,
        })
        manual_wall = bim_model.normalize_element({
            "id": "w_mep_man",
            "kind": "wall",
            "floor_index": 6,
            "x1_m": 8.0,
            "y1_m": 0.0,
            "x2_m": 16.0,
            "y2_m": 0.0,
            "thickness_m": 0.15,
            "height_m": 3.15,
            "reviewed": True,
            "manual_edit": True,
        })
        els = [reviewed_slab, manual_slab, reviewed_wall, manual_wall]
        added_holes = bim_builder._apply_slab_void_cutouts(bim, els)
        added_ops = bim_builder._snap_annotations_and_a8_openings(
            "test-school", bim, {"conditions": [], "shapes": []}, None, [], [reviewed_wall, manual_wall]
        )
        self.assertEqual(added_holes, 3)
        self.assertEqual(len(reviewed_slab["holes_m"]), 3)
        self.assertTrue(reviewed_slab["reviewed"])
        self.assertNotIn("holes_m", manual_slab)

        self.assertGreaterEqual(added_ops, 1)
        self.assertGreaterEqual(len(reviewed_wall["openings"]), 1)
        self.assertTrue(reviewed_wall["reviewed"])
        self.assertEqual(manual_wall["openings"], [])

        # Second pass must be idempotent (0 new holes, 0 new ops)
        self.assertEqual(bim_builder._apply_slab_void_cutouts(bim, els), 0)
        self.assertEqual(
            bim_builder._snap_annotations_and_a8_openings(
                "test-school", bim, {"conditions": [], "shapes": []}, None, [], [reviewed_wall, manual_wall]
            ),
            0,
        )


if __name__ == "__main__":
    unittest.main()
