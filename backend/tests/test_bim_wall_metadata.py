"""Unit tests for 3D BIM wall/slab room matching, finish metadata, and sheet title enrichment."""
from __future__ import annotations

import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import bim_builder
import bim_model
import store


class WallRoomMatchingTests(unittest.TestCase):
    def _base_bim(self, elements: list[dict], rooms: list[dict] | None = None) -> dict:
        return {
            "schema": bim_model.SCHEMA_VERSION,
            "project_id": "test-proj",
            "rev": 1,
            "levels": [
                {"index": 0, "name": "Level 1", "elevation_m": 0.0, "height_m": 3.5},
                {"index": 1, "name": "Level 2", "elevation_m": 3.5, "height_m": 3.5},
            ],
            "ground_index": 0,
            "grids": [],
            "sheet_alignments": {},
            "elements": elements,
            "rooms": rooms or [],
        }

    def test_interior_and_exterior_wall_room_matching(self):
        rooms = [
            {
                "id": "r1",
                "name": "RUANG BELAJAR",
                "floor_index": 0,
                "area_m2": 24.0,
                "x_m": 3.0,
                "y_m": 2.0,
                "polygon_m": [[0.0, 0.0], [6.0, 0.0], [6.0, 4.0], [0.0, 4.0]],
                "finishes": [],
            },
            {
                "id": "r2",
                "name": "KORIDOR",
                "floor_index": 0,
                "area_m2": 18.0,
                "x_m": 3.0,
                "y_m": 5.5,
                "polygon_m": [[0.0, 4.0], [6.0, 4.0], [6.0, 7.0], [0.0, 7.0]],
                "finishes": [],
            },
            {
                "id": "r3_fl1",
                "name": "PERPUSTAKAAN",
                "floor_index": 1,
                "area_m2": 30.0,
                "x_m": 3.0,
                "y_m": 2.0,
                "polygon_m": [[0.0, 0.0], [6.0, 0.0], [6.0, 5.0], [0.0, 5.0]],
                "finishes": [],
            },
        ]
        # Interior wall along y=4.0 separating RUANG BELAJAR (y in [0,4]) and KORIDOR (y in [4,7])
        w_interior = bim_model.normalize_element({
            "id": "w_int",
            "kind": "wall",
            "floor_index": 0,
            "x1_m": 0.0,
            "y1_m": 4.0,
            "x2_m": 6.0,
            "y2_m": 4.0,
            "thickness_m": 0.15,
            "height_m": 3.5,
            "reviewed": True,
        })
        # Exterior wall along y=0.0 bordering only RUANG BELAJAR
        w_exterior = bim_model.normalize_element({
            "id": "w_ext",
            "kind": "wall",
            "floor_index": 0,
            "x1_m": 0.0,
            "y1_m": 0.0,
            "x2_m": 6.0,
            "y2_m": 0.0,
            "thickness_m": 0.20,
            "height_m": 3.5,
        })
        # Wall 1.8m away from KORIDOR -> hits nearest-room fallback (<= 2.5m)
        w_near = bim_model.normalize_element({
            "id": "w_near",
            "kind": "wall",
            "floor_index": 0,
            "x1_m": 1.0,
            "y1_m": 8.8,
            "x2_m": 5.0,
            "y2_m": 8.8,
            "thickness_m": 0.15,
            "height_m": 3.5,
        })
        # Far wall (> 2.5m away from any room on floor 0) -> stays unassigned
        w_far = bim_model.normalize_element({
            "id": "w_far",
            "kind": "wall",
            "floor_index": 0,
            "x1_m": 20.0,
            "y1_m": 20.0,
            "x2_m": 24.0,
            "y2_m": 20.0,
            "thickness_m": 0.15,
            "height_m": 3.5,
        })

        bim = self._base_bim([w_interior, w_exterior, w_near, w_far], rooms)
        updated, changed = bim_builder._enrich_walls_and_slabs_with_rooms_and_finishes(bim, rooms, {})
        self.assertTrue(changed)
        by_id = {el["id"]: el for el in updated}

        self.assertEqual(set(by_id["w_int"]["adjacent_rooms"]), {"RUANG BELAJAR", "KORIDOR"})
        self.assertEqual(len(by_id["w_int"]["adjacent_rooms"]), 2)
        self.assertIn(by_id["w_int"]["room"], {"RUANG BELAJAR", "KORIDOR"})
        # Reviewed flag and geometry stay intact
        self.assertTrue(by_id["w_int"]["reviewed"])
        self.assertEqual(by_id["w_int"]["y1_m"], 4.0)

        self.assertEqual(by_id["w_ext"]["adjacent_rooms"], ["RUANG BELAJAR"])
        self.assertEqual(by_id["w_ext"]["room"], "RUANG BELAJAR")

        self.assertEqual(by_id["w_near"]["adjacent_rooms"], ["KORIDOR"])
        self.assertEqual(by_id["w_near"]["room"], "KORIDOR")

        self.assertNotIn("adjacent_rooms", by_id["w_far"])
        self.assertNotIn("room", by_id["w_far"])

    def test_nested_room_and_offset_fallback_and_manual_preservation(self):
        rooms = [
            {
                "id": "outer",
                "name": "TOILET SISWA",
                "floor_index": 0,
                "area_m2": 36.0,
                "x_m": 3.0,
                "y_m": 3.0,
                "polygon_m": [[0.0, 0.0], [6.0, 0.0], [6.0, 6.0], [0.0, 6.0]],
                "finishes": [],
            },
            {
                "id": "inner",
                "name": "JANITOR",
                "floor_index": 0,
                "area_m2": 4.0,
                "x_m": 1.0,
                "y_m": 1.0,
                "polygon_m": [[0.0, 0.0], [2.0, 0.0], [2.0, 2.0], [0.0, 2.0]],
                "finishes": [],
            },
        ]
        # Wall between JANITOR (x in [0,2]) and rest of TOILET SISWA (x in [2,6])
        w_div = bim_model.normalize_element({
            "id": "w_div",
            "kind": "wall",
            "floor_index": 0,
            "x1_m": 2.0,
            "y1_m": 0.0,
            "x2_m": 2.0,
            "y2_m": 2.0,
        })
        # Wall offset 0.75m outside outer room -> misses 0.45m, hits 1.0m fallback
        w_off = bim_model.normalize_element({
            "id": "w_off",
            "kind": "wall",
            "floor_index": 0,
            "x1_m": 0.0,
            "y1_m": -0.75,
            "x2_m": 6.0,
            "y2_m": -0.75,
        })
        # Manual-edited wall with custom room must NOT be overwritten
        w_manual = bim_model.normalize_element({
            "id": "w_manual",
            "kind": "wall",
            "floor_index": 0,
            "x1_m": 2.0,
            "y1_m": 0.0,
            "x2_m": 2.0,
            "y2_m": 2.0,
            "room": "CUSTOM ROOM",
            "adjacent_rooms": ["CUSTOM ROOM"],
            "manual_edit": True,
        })

        bim = self._base_bim([w_div, w_off, w_manual], rooms)
        updated, _ = bim_builder._enrich_walls_and_slabs_with_rooms_and_finishes(bim, rooms, {})
        by_id = {el["id"]: el for el in updated}

        self.assertEqual(set(by_id["w_div"]["adjacent_rooms"]), {"JANITOR", "TOILET SISWA"})
        self.assertEqual(by_id["w_off"]["adjacent_rooms"], ["TOILET SISWA"])
        self.assertEqual(by_id["w_manual"]["room"], "CUSTOM ROOM")
        self.assertEqual(by_id["w_manual"]["adjacent_rooms"], ["CUSTOM ROOM"])


class FinishAndSheetAlignmentEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.projects_dir = Path(self._tmp.name) / "projects"
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.pid = "school-meta-001"
        self.proj_dir = self.projects_dir / self.pid
        (self.proj_dir / "index").mkdir(parents=True, exist_ok=True)
        (self.proj_dir / "source").mkdir(parents=True, exist_ok=True)
        (self.proj_dir / "project.json").write_text(
            json.dumps({"id": self.pid, "name": "Test School", "source_files": []}),
            encoding="utf-8",
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_finish_attachment_sheet_enrichment_and_roundtrip_persistence(self):
        # Write cached plan-indexer graph with sheet_no/title & named rooms
        graph_doc = {
            "version": 1,
            "graph": {
                "sheets": [
                    {"key": "ar.pdf#6", "sheet_no": "A2-001", "title": "LANTAI LOWER GROUND (LG)", "sheet_kind": "plan"},
                    {"key": "ar.pdf#35", "sheet_no": "A5-001", "title": "DENAH FINISHING LANTAI LG", "sheet_kind": "plan"},
                ],
                "rooms": [
                    {
                        "sheet": "ar.pdf#6",
                        "name": "RUANG BELAJAR",
                        "tag": "RUANG BELAJAR",
                        "bbox": [0.0, 0.0, 0.5, 0.5],
                        "source": "ai_vision",
                    },
                    {
                        "sheet": "ar.pdf#6",
                        "name": "KORIDOR",
                        "tag": "KORIDOR",
                        "bbox": [0.0, 0.5, 0.5, 1.0],
                        "source": "ai_vision",
                    },
                ],
            },
        }
        with gzip.open(self.proj_dir / "index" / "graph.v1.plan-indexer.json.gz", "wt", encoding="utf-8") as fh:
            json.dump(graph_doc, fh)

        # Annotations with Indonesian F.07 & F.06 floor finish shapes (type=None, measure_role=floor_area)
        ann = {
            "sheets": [{"sheet_id": "ar.pdf#6", "label": "ar.pdf#6"}],
            "conditions": [
                {
                    "id": "c_f07",
                    "finish_tag": "F.07",
                    "flooring_type": "ceramic",
                    "color": "#6b7f2a",
                    "work_package_id": "flooring",
                    "buildup": [
                        {"role": "labor", "item": "Install labor"},
                        {"role": "finish", "item": "Angelo 60x60cm ex. HABITAT"},
                    ],
                },
                {
                    "id": "c_f06",
                    "finish_tag": "F.06",
                    "flooring_type": "ceramic",
                    "color": "#0284c7",
                    "work_package_id": "flooring",
                    "buildup": [
                        {"role": "finish", "item": "Carolo Gris 60x60cm ex. HABITAT"},
                    ],
                },
            ],
            "shapes": [
                {
                    "id": "sh_f07",
                    "sheet_id": "ar.pdf#35",
                    "condition_id": "c_f07",
                    "measure_role": "floor_area",
                    "label": "F.07",
                    "verts_norm": [[0.0, 0.0], [0.5, 0.0], [0.5, 0.5], [0.0, 0.5]],
                    "origin": {"reviewed": False},
                },
                {
                    "id": "sh_f06",
                    "sheet_id": "ar.pdf#35",
                    "condition_id": "c_f06",
                    "measure_role": "floor_area",
                    "label": "F.06",
                    "verts_norm": [[0.0, 0.5], [0.5, 0.5], [0.5, 1.0], [0.0, 1.0]],
                    "origin": {"reviewed": False},
                },
            ],
        }

        # Sheet size 1000x1000 px, mpp=0.01 -> world [0..10] x [0..10], so y=5.0 divides the two rooms
        initial_bim = {
            "schema": bim_model.SCHEMA_VERSION,
            "project_id": self.pid,
            "rev": 1,
            "levels": [{"index": 0, "name": "Lower Ground", "elevation_m": 0.0, "height_m": 3.5}],
            "ground_index": 0,
            "grids": [],
            "sheet_alignments": {
                "ar.pdf#6": {
                    "sheet_id": "ar.pdf#6",
                    "floor_index": 0,
                    "floor_name": "Lower Ground",
                    "origin_x_px": 0.0,
                    "origin_y_px": 0.0,
                    "meters_per_px": 0.01,
                    "rotation_deg": 0.0,
                    "method": "grid_vision",
                },
                "ar.pdf#35": {
                    "sheet_id": "ar.pdf#35",
                    "floor_index": 0,
                    "floor_name": "Lower Ground",
                    "origin_x_px": 0.0,
                    "origin_y_px": 0.0,
                    "meters_per_px": 0.01,
                    "rotation_deg": 0.0,
                    "method": "grid_vision",
                },
            },
            "elements": [
                {
                    "id": "w_mid",
                    "kind": "wall",
                    "discipline": "architectural",
                    "name": "Wall Mid",
                    "floor_index": 0,
                    "x1_m": 0.0,
                    "y1_m": 5.0,
                    "x2_m": 5.0,
                    "y2_m": 5.0,
                    "thickness_m": 0.15,
                    "height_m": 3.5,
                    "source": "pdf_vector",
                    "source_sheet": "ar.pdf#6",
                    "reviewed": True,
                },
                {
                    "id": "slab_fl0",
                    "kind": "slab",
                    "discipline": "architectural",
                    "name": "Floor Slab L1",
                    "floor_index": 0,
                    "polygon_m": [[0.0, 0.0], [5.0, 0.0], [5.0, 10.0], [0.0, 10.0]],
                    "thickness_m": 0.15,
                    "source": "auto_footprint",
                    "source_sheet": "ar.pdf#6",
                },
            ],
            "rooms": [],
        }

        with (
            patch.object(store, "PROJECTS_DIR", self.projects_dir),
            patch.object(bim_builder, "_sheet_size_px", return_value=(1000.0, 1000.0)),
        ):
            bim_model.save_bim(self.pid, initial_bim)
            loaded = bim_model.load_bim(self.pid)

            target_sheets = [
                {"sheet_id": "ar.pdf#6", "sheet_no": "A2-001", "title": "LANTAI LOWER GROUND (LG)", "layout": ""},
                {"sheet_id": "ar.pdf#35", "sheet_no": "A5-001", "title": "DENAH FINISHING LANTAI LG", "layout": ""},
            ]
            enriched_aligns, aligns_changed = bim_builder._enrich_sheet_alignment_metadata(
                self.pid, loaded, target_sheets
            )
            self.assertTrue(aligns_changed)
            self.assertEqual(enriched_aligns["ar.pdf#6"]["sheet_no"], "A2-001")
            self.assertEqual(enriched_aligns["ar.pdf#6"]["sheet_title"], "LANTAI LOWER GROUND (LG)")
            self.assertEqual(enriched_aligns["ar.pdf#35"]["sheet_no"], "A5-001")
            self.assertEqual(enriched_aligns["ar.pdf#35"]["sheet_title"], "DENAH FINISHING LANTAI LG")

            loaded = bim_model.save_bim(
                self.pid,
                {"sheet_alignments": enriched_aligns},
                preserve_alignment_fields=False,
            )
            enriched = bim_builder._enrich_bim_rooms_and_wall_metadata(
                self.pid, loaded, ann, None, target_sheets, set(), set()
            )

            # Re-load from disk to confirm bim_model.normalize_element preserves adjacent_rooms & room_finishes
            persisted = bim_model.load_bim(self.pid)
            self.assertEqual(persisted["sheet_alignments"]["ar.pdf#6"]["sheet_no"], "A2-001")
            self.assertEqual(persisted["sheet_alignments"]["ar.pdf#6"]["sheet_title"], "LANTAI LOWER GROUND (LG)")

            room_names = {r["name"] for r in persisted.get("rooms") or []}
            self.assertEqual(room_names, {"RUANG BELAJAR", "KORIDOR"})

            by_id = {el["id"]: el for el in persisted["elements"]}
            wall = by_id["w_mid"]
            self.assertEqual(set(wall["adjacent_rooms"]), {"RUANG BELAJAR", "KORIDOR"})
            self.assertIn(wall["room"], {"RUANG BELAJAR", "KORIDOR"})
            fin_codes = {f["material_code"] for f in wall.get("room_finishes") or []}
            fin_names = {f["material_name"] for f in wall.get("room_finishes") or []}
            self.assertEqual(fin_codes, {"F.07", "F.06"})
            self.assertIn("Angelo 60x60cm ex. HABITAT", fin_names)
            self.assertIn("Carolo Gris 60x60cm ex. HABITAT", fin_names)
            self.assertTrue(wall["reviewed"])

            slab = by_id["slab_fl0"]
            slab_codes = {f["material_code"] for f in slab.get("room_finishes") or []}
            self.assertEqual(slab_codes, {"F.07", "F.06"})
            self.assertEqual(enriched["rev"], persisted["rev"])

    def test_generic_filename_title_detection(self):
        self.assertTrue(bim_builder._is_generic_sheet_title("260722_SEB_DED_AR.pdf#6", "A2-001", "260722_SEB_DED_AR.pdf#6"))
        self.assertTrue(bim_builder._is_generic_sheet_title("plan.cad#1", "A1-001"))
        self.assertTrue(bim_builder._is_generic_sheet_title("A2-001", "A2-001"))
        self.assertFalse(bim_builder._is_generic_sheet_title("LANTAI LOWER GROUND (LG)", "A2-001", "260722_SEB_DED_AR.pdf#6"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
