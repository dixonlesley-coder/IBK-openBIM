"""Unit tests for Bored/Driven Pile modeling and Foundation Pile Discrepancy Engine."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import rebar_details
import store
from modules.estimator_guide import pipeline, questions as Q
from modules.estimator_guide.model import question_id


class BoredPileNormalizationAndFactorsTests(unittest.TestCase):
    def test_valid_member_types_and_settings(self):
        self.assertEqual(
            rebar_details.VALID_MEMBER_TYPES,
            ("column", "beam", "tie_beam", "footing", "slab", "bored_pile", "driven_pile"),
        )
        self.assertEqual(rebar_details.DEFAULT_SETTINGS["cover_bored_pile_mm"], 75.0)

    def test_normalize_member_type_aliases_and_hints(self):
        for alias in (
            "pile",
            "bored_pile",
            "borepile",
            "bore_pile",
            "strauss",
            "strauss_pile",
            "straus_pile",
            "tiang_bor",
        ):
            self.assertEqual(rebar_details.normalize_member_type(alias), "bored_pile", alias)

        for alias in (
            "driven_pile",
            "mini_pile",
            "minipile",
            "spun_pile",
            "pc_pile",
            "tiang_pancang",
            "pancang",
        ):
            self.assertEqual(rebar_details.normalize_member_type(alias), "driven_pile", alias)

        # Code / title hints
        self.assertEqual(rebar_details.normalize_member_type("", "BP1", ""), "bored_pile")
        self.assertEqual(rebar_details.normalize_member_type("", "BP-400", ""), "bored_pile")
        self.assertEqual(rebar_details.normalize_member_type("", "P1", "STRAUS PILE Ø400"), "bored_pile")
        self.assertEqual(rebar_details.normalize_member_type("", "P2", "BORED PILE Ø600"), "bored_pile")
        self.assertEqual(rebar_details.normalize_member_type("", "MP1", ""), "driven_pile")
        self.assertEqual(rebar_details.normalize_member_type("", "MP-250", ""), "driven_pile")
        self.assertEqual(rebar_details.normalize_member_type("", "P3", "MINI PILE 250x250"), "driven_pile")
        self.assertEqual(rebar_details.normalize_member_type("", "P4", "SPUN PILE Ø400"), "driven_pile")
        self.assertEqual(rebar_details.normalize_member_type("", "P5", "TIANG PANCANG"), "driven_pile")

        # Pile caps must stay footing
        self.assertEqual(rebar_details.normalize_member_type("", "PC2", "PILE CAP PC2"), "footing")

    def test_normalize_bored_and_driven_pile_members(self):
        bp = rebar_details.normalize_member({
            "code": "BP1",
            "type": "straus_pile",
            "diameter_mm": 400,
            "pile_length_m": 18.0,
            "pile_count": 56,
            "main_bars": {"count": 10, "dia_mm": 13},
            "stirrups": {
                "dia_mm": 10,
                "spacing_confine_mm": 150,
                "spacing_mid_mm": 200,
                "legs": 1,
                "is_spiral": True,
            },
            "notes": "From STR-01-03 detail",
        })
        self.assertEqual(bp["type"], "bored_pile")
        self.assertEqual(bp["basis"], "m")
        self.assertEqual(bp["diameter_mm"], 400.0)
        self.assertEqual(bp["width_mm"], 400.0)
        self.assertEqual(bp["depth_mm"], 400.0)
        self.assertEqual(bp["pile_length_m"], 18.0)
        self.assertEqual(bp["pile_count"], 56)
        self.assertEqual(bp["cover_mm"], 75.0)
        self.assertEqual(bp["main_bars"], {"count": 10, "dia_mm": 13.0})
        self.assertEqual(bp["stirrups"]["dia_mm"], 10.0)
        self.assertEqual(bp["stirrups"]["spacing_confine_mm"], 150.0)
        self.assertEqual(bp["stirrups"]["spacing_mid_mm"], 200.0)
        self.assertTrue(bp["stirrups"]["is_spiral"])
        self.assertEqual(bp["notes"], "From STR-01-03 detail")

        # String bar specs also normalize cleanly
        bp_str = rebar_details.normalize_member({
            "code": "BP2",
            "type": "bored_pile",
            "main_bars": "10D13",
            "stirrups": "SPIRAL D10-150/200",
        })
        self.assertEqual(bp_str["main_bars"], {"count": 10, "dia_mm": 13.0})
        self.assertEqual(bp_str["stirrups"]["dia_mm"], 10.0)
        self.assertEqual(bp_str["stirrups"]["spacing_confine_mm"], 150.0)
        self.assertEqual(bp_str["stirrups"]["spacing_mid_mm"], 200.0)
        self.assertTrue(bp_str["stirrups"]["is_spiral"])

        mp = rebar_details.normalize_member({
            "code": "MP1",
            "type": "mini_pile",
            "pile_length_m": 12.0,
            "pile_count": 56,
            "notes": "From STR-01-01 foundation plan",
        })
        self.assertEqual(mp["type"], "driven_pile")
        self.assertEqual(mp["basis"], "m")
        self.assertEqual(mp["width_mm"], 250.0)
        self.assertEqual(mp["depth_mm"], 250.0)
        self.assertEqual(mp["pile_length_m"], 12.0)
        self.assertEqual(mp["pile_count"], 56)
        self.assertEqual(mp["notes"], "From STR-01-01 foundation plan")

    def test_compute_member_factors_bored_pile_driven_pile_and_existing(self):
        # Bored pile Ø400, L=18m, 10D13 + Spiral D10-150/200
        bp = rebar_details.normalize_member({
            "code": "BP1",
            "type": "bored_pile",
            "diameter_mm": 400,
            "pile_length_m": 18.0,
            "pile_count": 56,
            "main_bars": {"count": 10, "dia_mm": 13},
            "stirrups": {
                "dia_mm": 10,
                "spacing_confine_mm": 150,
                "spacing_mid_mm": 200,
                "legs": 1,
                "is_spiral": True,
            },
        })
        f_bp = rebar_details.compute_member_factors(bp)
        self.assertEqual(f_bp["basis_unit"], "m")
        self.assertAlmostEqual(f_bp["concrete_m3_per_unit"], 0.125664, places=6)
        self.assertAlmostEqual(f_bp["concrete_unit_m3"], 0.125664, places=6)
        self.assertEqual(f_bp["formwork_m2_per_unit"], 0.0)
        self.assertEqual(f_bp["drilling_m_per_unit"], 1.0)
        self.assertEqual(f_bp["driving_m_per_unit"], 0.0)
        self.assertGreater(f_bp["rebar_kg_per_unit"], 12.0)

        # Verify exact analytical rebar math
        w13 = rebar_details.bar_unit_weight_kg_per_m(13.0)
        w10 = rebar_details.bar_unit_weight_kg_per_m(10.0)
        main_net = 10 * w13
        main_lap = main_net * ((40.0 * 13.0 / 1000.0) / 12.0)
        core_d = (400.0 - 2.0 * 75.0) / 1000.0
        avg_sp = 0.5 * (150.0 + 200.0) / 1000.0
        spiral_net = (math.hypot(math.pi * core_d, avg_sp) / avg_sp) * w10
        expected_total = (main_net + main_lap + spiral_net) * 1.05
        self.assertAlmostEqual(f_bp["rebar_kg_per_unit"], expected_total, places=2)
        self.assertIn("10D13", f_bp["bar_summary"])
        self.assertIn("Spiral D10-150/200", f_bp["bar_summary"])

        # Driven pile 250x250, L=12m
        mp = rebar_details.normalize_member({
            "code": "MP1",
            "type": "driven_pile",
            "width_mm": 250,
            "depth_mm": 250,
            "pile_length_m": 12.0,
            "pile_count": 56,
        })
        f_mp = rebar_details.compute_member_factors(mp)
        self.assertEqual(f_mp["rebar_kg_per_unit"], 0.0)
        self.assertEqual(f_mp["concrete_m3_per_unit"], 0.0)
        self.assertEqual(f_mp["formwork_m2_per_unit"], 0.0)
        self.assertEqual(f_mp["drilling_m_per_unit"], 0.0)
        self.assertEqual(f_mp["driving_m_per_unit"], 1.0)

        # Existing member types carry consistent 0.0 drilling/driving keys
        col = rebar_details.normalize_member({
            "code": "K1",
            "type": "column",
            "width_mm": 400,
            "depth_mm": 400,
            "main_bars": "12D16",
            "stirrups_end": "D10-100",
        })
        f_col = rebar_details.compute_member_factors(col)
        self.assertEqual(f_col["drilling_m_per_unit"], 0.0)
        self.assertEqual(f_col["driving_m_per_unit"], 0.0)

    def test_lean_concrete_and_excavation_excluded_for_piles(self):
        bp = rebar_details.normalize_member({"code": "BP1", "type": "bored_pile", "diameter_mm": 400})
        mp = rebar_details.normalize_member({"code": "MP1", "type": "driven_pile", "width_mm": 250, "depth_mm": 250})
        self.assertEqual(rebar_details.lean_concrete_footprint_unit(bp, "Foundation / Substructure"), 0.0)
        self.assertEqual(rebar_details.lean_concrete_footprint_unit(mp, "Foundation / Substructure"), 0.0)
        self.assertIsNone(rebar_details.soil_excavation_params(bp))
        self.assertIsNone(rebar_details.soil_excavation_params(mp))


class PileDiscrepancyEngineTests(unittest.TestCase):
    def test_count_piles_from_pile_caps(self):
        members = [
            {"code": "PC2", "type": "footing", "measured_count": 10},
            {"code": "PC3", "type": "footing", "measured_count": 8},
            {"code": "PC4", "type": "footing", "quantity_override": 3},
            {"code": "K1", "type": "column", "measured_count": 20},
        ]
        self.assertEqual(rebar_details.count_piles_from_pile_caps(members), 10 * 2 + 8 * 3 + 3 * 4)

    def test_detect_pile_specs_from_texts_conflict_and_single(self):
        pages = [
            ("STR-01-01", "DENAH PONDASI: PILE CAP PC2, PC3, MINI PILE MP 250x250mm L=12m K-450"),
            ("STR-01-03", "DETAIL PONDASI: STRAUS PILE Ø400 L:18m 10 D13 SPIRAL D10-150/200 K-300"),
        ]
        res = rebar_details.detect_pile_specs_from_texts(pages)
        self.assertTrue(res["has_discrepancy"])
        self.assertEqual(len(res["bored_piles"]), 1)
        self.assertEqual(len(res["driven_piles"]), 1)

        bp = res["bored_piles"][0]
        self.assertEqual(bp["type"], "bored_pile")
        self.assertEqual(bp["diameter_mm"], 400.0)
        self.assertEqual(bp["pile_length_m"], 18.0)
        self.assertEqual(bp["main_bars"], {"count": 10, "dia_mm": 13.0})
        self.assertEqual(bp["stirrups"]["dia_mm"], 10.0)
        self.assertEqual(bp["stirrups"]["spacing_confine_mm"], 150.0)
        self.assertEqual(bp["stirrups"]["spacing_mid_mm"], 200.0)
        self.assertEqual(bp["sheets"], ["STR-01-03"])

        mp = res["driven_piles"][0]
        self.assertEqual(mp["type"], "driven_pile")
        self.assertEqual(mp["width_mm"], 250.0)
        self.assertEqual(mp["depth_mm"], 250.0)
        self.assertEqual(mp["pile_length_m"], 12.0)
        self.assertEqual(mp["sheets"], ["STR-01-01"])

        # Single-spec pages should NOT flag discrepancy
        single_res = rebar_details.detect_pile_specs_from_texts([pages[1]])
        self.assertFalse(single_res["has_discrepancy"])
        self.assertEqual(len(single_res["specs"]), 1)

    def test_build_question_apply_choice_and_sync_idempotency(self):
        option_a = {
            "code": "BP1",
            "type": "bored_pile",
            "name": "Strauss / Bored Pile Ø400 mm (L=18m)",
            "diameter_mm": 400,
            "pile_length_m": 18.0,
            "pile_count": 56,
            "main_bars": {"count": 10, "dia_mm": 13},
            "stirrups": {
                "dia_mm": 10,
                "spacing_confine_mm": 150,
                "spacing_mid_mm": 200,
                "legs": 1,
                "is_spiral": True,
            },
            "source_sheet": "STR-01-03",
        }
        option_b = {
            "code": "MP1",
            "type": "driven_pile",
            "name": "Precast Mini Pile 250x250 mm (L=12m)",
            "width_mm": 250,
            "depth_mm": 250,
            "pile_length_m": 12.0,
            "pile_count": 56,
            "source_sheet": "STR-01-01",
        }

        payload = rebar_details.build_pile_discrepancy_question(
            option_a,
            option_b,
            citations_a=[{"ref": "STR-01-03", "sheet_label": "STR-01-03", "text": "STRAUS PILE Ø400 L:18m"}],
            citations_b=[{"ref": "STR-01-01", "sheet_label": "STR-01-01", "text": "MINI PILE 250x250mm L=12m"}],
        )
        # Validate payload against questions.validate_raise
        clean, _warnings = Q.validate_raise(payload)
        self.assertEqual(clean["recommended"], "A")
        self.assertEqual(clean["carried"], "A")
        rel = payload["relates_to"]
        self.assertEqual(rel["kind"], "structural_discrepancy")
        self.assertEqual(rel["discrepancy_key"], "foundation_pile_type")
        self.assertEqual(rel["member_code"], "BP1")
        self.assertEqual(rel["replace_codes"], ["BP1", "MP1"])
        self.assertIn("A", rel["option_specs"])
        self.assertIn("B", rel["option_specs"])

        with tempfile.TemporaryDirectory() as tmpdir:
            proj_dir = Path(tmpdir) / "projects"
            proj_id = "a1b2c3d4e5f6"
            (proj_dir / proj_id).mkdir(parents=True, exist_ok=True)
            with mock.patch.object(store, "PROJECTS_DIR", proj_dir):
                # Seed an unrelated structural member K1 to confirm it is never touched
                rebar_details.save_rebar_details(
                    proj_id,
                    rebar_details.DEFAULT_SETTINGS,
                    [{"code": "K1", "type": "column", "width_mm": 400, "depth_mm": 400, "main_bars": "12D16"}],
                )

                # Apply Option A -> BP1 added, K1 kept
                r_a = rebar_details.apply_structural_discrepancy_choice(proj_id, rel, "A")
                self.assertEqual(r_a, {"applied": True, "choice": "A", "code": "BP1", "type": "bored_pile"})
                codes_a = [m["code"] for m in rebar_details.load_raw(proj_id)["members"]]
                self.assertEqual(codes_a, ["K1", "BP1"])

                # Resolve rebar -> area normalized to Foundation / Substructure
                resolved_a = rebar_details.resolve_project_rebar(proj_id, ann={"conditions": [], "shapes": [], "sheets": []}, sheet_info={})
                bp_resolved = next(m for m in resolved_a["members"] if m["code"] == "BP1")
                self.assertEqual(bp_resolved["measured_qty"], 56 * 18.0)
                self.assertEqual(bp_resolved["area_breakdown"][0]["area"], "Foundation / Substructure")

                # Switch to Option B -> BP1 replaced by MP1, K1 kept
                r_b = rebar_details.apply_structural_discrepancy_choice(proj_id, rel, "B")
                self.assertEqual(r_b, {"applied": True, "choice": "B", "code": "MP1", "type": "driven_pile"})
                codes_b = [m["code"] for m in rebar_details.load_raw(proj_id)["members"]]
                self.assertEqual(codes_b, ["K1", "MP1"])

                # Switch back to Option A -> MP1 replaced by BP1
                r_a2 = rebar_details.apply_structural_discrepancy_choice(proj_id, rel, "A")
                self.assertEqual(r_a2["code"], "BP1")
                codes_a2 = [m["code"] for m in rebar_details.load_raw(proj_id)["members"]]
                self.assertEqual(codes_a2, ["K1", "BP1"])

                # Sync question idempotently: first raise carries A
                sync1 = rebar_details.sync_pile_discrepancy_question(proj_id, payload)
                self.assertEqual(sync1["question_id"], question_id(payload["title"]))
                self.assertEqual(sync1["choice"], "A")
                self.assertEqual(sync1["applied"]["code"], "BP1")

                # Simulate user answering B in decision log
                pipeline.record_and_project(
                    proj_id,
                    {"target": "question_answer", "id": sync1["question_id"], "fields": {"choice": "B", "by": "Estimator", "at": "2026-12-21T00:00:00Z"}},
                    actor={"by": "Estimator", "actor_kind": "user", "on_behalf_of": ""},
                )

                # Re-running sync must NOT duplicate question or overwrite answer B
                sync2 = rebar_details.sync_pile_discrepancy_question(proj_id, payload)
                self.assertEqual(sync2["status"], "decided")
                self.assertEqual(sync2["choice"], "B")
                self.assertEqual(sync2["applied"]["code"], "MP1")
                model_after = pipeline.load_model(proj_id)
                self.assertEqual(len(model_after.questions), 1)
                self.assertEqual(model_after.questions[0].choice, "B")
                self.assertEqual([m["code"] for m in rebar_details.load_raw(proj_id)["members"]], ["K1", "MP1"])


if __name__ == "__main__":
    unittest.main()
