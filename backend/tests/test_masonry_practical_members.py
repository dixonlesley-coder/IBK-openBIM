"""Unit tests for geometry-accurate Kolom Praktis (KP), Balok Lintel (BL), and Balok Praktis / Ring Balok (BP)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from suites import masonry


class PracticalMembersTests(unittest.TestCase):
    def test_2d_kp_corners_dedup_and_structural_column_skip(self):
        # L-shaped room corner at (4, 0), 8m wall along X (needs intermediate KP), 4m wall along Y
        # Structural column sits at (0, 0) -> must skip KP at (0, 0)
        walls = [
            {
                "floor_index": 1,
                "x1_m": 0.0,
                "y1_m": 0.0,
                "x2_m": 8.0,
                "y2_m": 0.0,
                "length_m": 8.0,
                "height_m": 3.4,
                "is_parapet": False,
                "openings_detail": [
                    {"offset_m": 2.0, "width_m": 1.8, "height_m": 1.2, "sill_m": 0.9, "kind": "window"},
                ],
            },
            {
                "floor_index": 1,
                "x1_m": 4.0,
                "y1_m": 0.0,
                "x2_m": 4.0,
                "y2_m": 4.0,
                "length_m": 4.0,
                "height_m": 3.4,
                "is_parapet": False,
                "openings_detail": [],
            },
        ]
        # Structural column at (0, 0)
        res = masonry.compute_practical_members(walls, structural_columns={1: [(0.0, 0.0)]})
        self.assertEqual(res["mode"], "geometry_2d")
        kp = res["kolom_praktis"]
        # (0, 0) skipped at structural column; shared corner/T-junction at (4, 0) deduplicated to 1
        self.assertGreaterEqual(kp["skipped_at_structural_columns"], 1)
        # Wide window (1.8m) adds jambs at x=2.0 and x=3.8; (3.8,0) clusters with (4,0) within 0.35m
        # Distinct positions: (2.0, 0), (4.0, 0), (8.0, 0), (4.0, 4.0) + intermediate on 8m wall (~2.67, 5.33)
        self.assertGreaterEqual(kp["count"], 4)
        self.assertAlmostEqual(kp["total_m"], kp["count"] * 3.4, places=2)
        self.assertGreater(kp["concrete_m3"], 0.0)
        self.assertTrue(kp["rebar_is_standard_estimate"])

    def test_lintels_skip_full_height_and_columns(self):
        walls = [
            {
                "floor_index": 1,
                "x1_m": 0.0,
                "y1_m": 0.0,
                "x2_m": 6.0,
                "y2_m": 0.0,
                "length_m": 6.0,
                "height_m": 3.4,
                "is_parapet": False,
                "openings_detail": [
                    # Normal window: 1.2 + 2*0.20 = 1.60 m
                    {"offset_m": 0.5, "width_m": 1.2, "height_m": 1.2, "sill_m": 0.9, "kind": "window"},
                    # Normal door: 0.9 + 2*0.20 = 1.30 m
                    {"offset_m": 2.5, "width_m": 0.9, "height_m": 2.1, "sill_m": 0.0, "kind": "door"},
                    # Full-height door: sill 0 + height 3.4 >= 3.35 -> skipped
                    {"offset_m": 4.0, "width_m": 1.0, "height_m": 3.4, "sill_m": 0.0, "kind": "door"},
                    # Structural column deduction -> skipped
                    {"offset_m": 5.5, "width_m": 0.4, "height_m": 3.4, "sill_m": 0.0, "kind": "column"},
                ],
            }
        ]
        res = masonry.compute_practical_members(walls)
        bl = res["balok_lintel"]
        self.assertEqual(bl["count"], 2)
        self.assertAlmostEqual(bl["total_m"], 2.9, places=2)

    def test_balok_praktis_tall_wall_and_parapet_separation(self):
        walls = [
            {
                "floor_index": 1,
                "length_m": 5.0,
                "height_m": 3.4,  # > 3.0m -> tall wall tie beam
                "column_deduct_len_m": 0.4,
                "is_parapet": False,
            },
            {
                "floor_index": 1,
                "length_m": 5.0,
                "height_m": 2.8,  # <= 3.0m -> no tall wall tie beam
                "is_parapet": False,
            },
            {
                "floor_index": 7,
                "length_m": 10.0,
                "height_m": 1.1,
                "is_parapet": True,  # parapet coping ring beam
            },
        ]
        # Default: tall-wall Balok Praktis (> 3.0 m) is ON by default, parapet beams are OFF by default
        res_default = masonry.compute_practical_members(walls)
        bp_def = res_default["balok_praktis"]
        self.assertTrue(bp_def["included"])
        self.assertFalse(bp_def["parapet_included"])
        self.assertAlmostEqual(bp_def["tall_wall_m"], 4.6, places=2)
        self.assertAlmostEqual(bp_def["parapet_m"], 0.0, places=2)
        self.assertAlmostEqual(bp_def["total_m"], 4.6, places=2)

        # Opt-in: include_parapet_beams=True also adds parapet coping beams
        res = masonry.compute_practical_members(walls, include_parapet_beams=True)
        bp = res["balok_praktis"]
        self.assertTrue(bp["included"])
        self.assertTrue(bp["parapet_included"])
        self.assertAlmostEqual(bp["tall_wall_m"], 4.6, places=2)
        self.assertAlmostEqual(bp["parapet_m"], 10.0, places=2)
        self.assertAlmostEqual(bp["total_m"], 14.6, places=2)

    def test_audit_boq_catches_area_div_12_missing_height(self):
        # Erlass LT-UG example: 1203.89 m2 AAC / 12 = 100.32 m' in BOQ (missing * H = 3.4m!)
        audit = masonry.audit_boq_practical_qty(
            net_area_m2=1203.89,
            avg_height_m=3.4,
            boq_kp_m=100.32,
        )
        self.assertTrue(audit["missing_height_multiplier_suspected"])
        self.assertAlmostEqual(audit["sni_panel_count"], 100.32, places=2)
        self.assertAlmostEqual(audit["sni_kp_m_with_height"], 341.1, places=1)
        self.assertGreater(audit["shortfall_m"], 240.0)
        self.assertIn("without multiplying by wall height H", audit["warning"])

        # Dimensionally valid BOQ should NOT trigger warning
        ok_audit = masonry.audit_boq_practical_qty(
            net_area_m2=1203.89,
            avg_height_m=3.4,
            boq_kp_m=340.0,
        )
        self.assertFalse(ok_audit["missing_height_multiplier_suspected"])

    def test_rows_emit_kolom_praktis_lintels_and_balok_praktis_metric(self):
        q = masonry.quantities({
            "gross_sf": 1000.0,
            "openings_sf": 50.0,
            "unit_length_in": 600 / 25.4,
            "unit_height_in": 200 / 25.4,
            "opening_widths_ft": [3.0, 4.0],
            "lintel_bearing_in": 8.0,
        })
        q["practical_columns"] = {"count": 5, "total_m": 17.0, "skipped_at_structural_columns": 2}
        q["practical_beams"] = {"tall_wall_m": 8.0, "parapet_m": 4.0, "total_m": 12.0}
        rs = {r["row"]: r for r in masonry.rows(q, "600x200mm", metric=True)}
        self.assertIn("kolom_praktis", rs)
        self.assertEqual(rs["kolom_praktis"]["unit"], "m")
        self.assertAlmostEqual(rs["kolom_praktis"]["qty"], 17.0, places=2)
        self.assertIn("lintels", rs)
        self.assertEqual(rs["lintels"]["unit"], "m")
        self.assertIn("balok_praktis", rs)
        self.assertEqual(rs["balok_praktis"]["unit"], "m")
        self.assertAlmostEqual(rs["balok_praktis"]["qty"], 12.0, places=2)

    def test_collinear_split_wall_merges_and_avoids_phantom_kps(self):
        # 4 split collinear segments forming one 8.0m wall between structural columns at x=0 and x=8
        walls = [
            {"floor_index": 1, "x1_m": 0.0, "y1_m": 0.0, "x2_m": 2.0, "y2_m": 0.0, "length_m": 2.0, "height_m": 3.4},
            {"floor_index": 1, "x1_m": 2.1, "y1_m": 0.0, "x2_m": 4.2, "y2_m": 0.0, "length_m": 2.1, "height_m": 3.4},
            {"floor_index": 1, "x1_m": 4.3, "y1_m": 0.0, "x2_m": 6.0, "y2_m": 0.0, "length_m": 1.7, "height_m": 3.4},
            {"floor_index": 1, "x1_m": 6.1, "y1_m": 0.0, "x2_m": 8.0, "y2_m": 0.0, "length_m": 1.9, "height_m": 3.4},
        ]
        res = masonry.compute_practical_members(walls, structural_columns={1: [(0.0, 0.0), (8.0, 0.0)]})
        kp = res["kolom_praktis"]
        self.assertEqual(kp["raw_wall_count"], 4)
        self.assertEqual(kp["merged_wall_count"], 1)
        # 8.0m unbraced span / 3.5m = 3 bays -> ONLY 2 intermediate KPs (x=2.67, x=5.33); 0 at x=0 & x=8!
        self.assertEqual(kp["count"], 2)
        self.assertAlmostEqual(kp["total_m"], 6.8, places=2)

    def test_structural_columns_at_3m_intervals_need_zero_kps(self):
        walls = [
            {"floor_index": 1, "x1_m": 0.0, "y1_m": 0.0, "x2_m": 6.0, "y2_m": 0.0, "length_m": 6.0, "height_m": 3.4},
        ]
        res = masonry.compute_practical_members(
            walls,
            structural_columns={1: [(0.0, 0.0), (3.0, 0.0), (6.0, 0.0)]},
        )
        self.assertEqual(res["kolom_praktis"]["count"], 0)
        self.assertAlmostEqual(res["kolom_praktis"]["total_m"], 0.0, places=2)

    def test_t_junction_on_merged_wall_places_single_dedup_kp(self):
        walls = [
            {"floor_index": 1, "x1_m": 0.0, "y1_m": 0.0, "x2_m": 4.0, "y2_m": 0.0, "length_m": 4.0, "height_m": 3.4},
            {"floor_index": 1, "x1_m": 4.1, "y1_m": 0.0, "x2_m": 8.0, "y2_m": 0.0, "length_m": 3.9, "height_m": 3.4},
            {"floor_index": 1, "x1_m": 4.0, "y1_m": 0.0, "x2_m": 4.0, "y2_m": 3.0, "length_m": 3.0, "height_m": 3.4},
        ]
        # Structural columns at outer ends (0,0), (8,0), (4,3) -> T-junction at (4,0) gets 1 KP,
        # and the two 4.0m bays (0..4, 4..8) > 3.5m each get 1 intermediate KP -> 3 total KPs
        res = masonry.compute_practical_members(
            walls,
            structural_columns={1: [(0.0, 0.0), (8.0, 0.0), (4.0, 3.0)]},
        )
        self.assertEqual(res["kolom_praktis"]["count"], 3)
        # If a structural column also sits at T-junction (4, 0), T-junction KP is skipped -> 2 total KPs
        res2 = masonry.compute_practical_members(
            walls,
            structural_columns={1: [(0.0, 0.0), (4.0, 0.0), (8.0, 0.0), (4.0, 3.0)]},
        )
        self.assertEqual(res2["kolom_praktis"]["count"], 2)

    def test_detect_parapet_beam_positive_when_detail_drawing_calls_out_ring_or_practical_beam(self):
        ev = masonry.detect_parapet_beam_from_texts([
            ("AR p.12", "DETAIL PARAPET ATAP - PAS. BATA RINGAN 10 CM + BALOK PRAKTIS 11x15 / RING BALOK ATAS"),
        ])
        self.assertTrue(ev["include_parapet_beams"])
        self.assertEqual(ev["source"], "detail_drawings_detected")
        self.assertEqual(len(ev["evidence"]), 1)
        self.assertEqual(ev["evidence"][0]["kind"], "positive")

    def test_detect_parapet_beam_negative_for_rc_parapet_and_plain_masonry_parapet(self):
        ev = masonry.detect_parapet_beam_from_texts([
            ("STR p.36", "DETAIL PARAPET PARAPET A SKALA 1:50 M8-150 BU4-1 BA4-2 S3 PARAPET B M8-150"),
            ("STR p.5", "STANDARD DETAIL 3B (7). TULANGAN DINDING PARAPET (H < 1200 MM) 2D13 D10@200MM RANGKAP"),
            ("AR p.30", "POTONGAN PRINSIP LISPLANG BETON TANGGUL BATA + WATER PROOF"),
            ("AR p.90", "POTONGAN 3-3 GREEN BELT PARAPET, PAS. BATA"),
        ])
        self.assertFalse(ev["include_parapet_beams"])
        self.assertEqual(ev["source"], "detail_drawings_verified_absent")
        self.assertGreaterEqual(len(ev["evidence"]), 3)

    def test_detect_parapet_beam_ignores_toc_and_unrelated_full_section_beams(self):
        ev = masonry.detect_parapet_beam_from_texts([
            (
                "STR p.1",
                "DAFTAR GAMBAR STR-01-01 STR-01-02 STR-01-03 STR-01-04 STR-01-28 DETAIL PARAPET BALOK PRAKTIS",
            ),
            (
                "STR p.31",
                "POTONGAN 1-1 TIE BEAM PILE CAP PONDASI BALOK PRAKTIS " + ("X " * 120) + "PARAPET A",
            ),
        ])
        self.assertFalse(ev["include_parapet_beams"])

    def test_compute_practical_members_auto_enables_or_disables_parapet_from_evidence_and_honors_override(self):
        walls = [
            {"floor_index": 1, "x1_m": 0.0, "y1_m": 0.0, "x2_m": 5.0, "y2_m": 0.0, "length_m": 5.0, "height_m": 3.4, "is_parapet": False},
            {"floor_index": 2, "x1_m": 0.0, "y1_m": 0.0, "x2_m": 10.0, "y2_m": 0.0, "length_m": 10.0, "height_m": 1.1, "is_parapet": True},
        ]
        ev_yes = {"include_parapet_beams": True, "source": "detail_drawings_detected", "evidence": []}
        ev_no = {"include_parapet_beams": False, "source": "detail_drawings_verified_absent", "evidence": []}

        r_yes = masonry.compute_practical_members(walls, parapet_beam_evidence=ev_yes)
        self.assertTrue(r_yes["balok_praktis"]["parapet_included"])
        self.assertEqual(r_yes["balok_praktis"]["parapet_source"], "detail_drawings_detected")
        self.assertAlmostEqual(r_yes["balok_praktis"]["parapet_m"], 10.0, places=2)
        self.assertAlmostEqual(r_yes["balok_praktis"]["tall_wall_m"], 5.0, places=2)

        r_no = masonry.compute_practical_members(walls, parapet_beam_evidence=ev_no)
        self.assertFalse(r_no["balok_praktis"]["parapet_included"])
        self.assertEqual(r_no["balok_praktis"]["parapet_source"], "detail_drawings_verified_absent")
        self.assertAlmostEqual(r_no["balok_praktis"]["parapet_m"], 0.0, places=2)
        self.assertAlmostEqual(r_no["balok_praktis"]["tall_wall_m"], 5.0, places=2)

        # Explicit override wins over drawing evidence
        r_override = masonry.compute_practical_members(walls, include_parapet_beams=False, parapet_beam_evidence=ev_yes)
        self.assertFalse(r_override["balok_praktis"]["parapet_included"])
        self.assertEqual(r_override["balok_praktis"]["parapet_source"], "explicit_override")
        self.assertAlmostEqual(r_override["balok_praktis"]["parapet_m"], 0.0, places=2)


if __name__ == "__main__":
    unittest.main()
