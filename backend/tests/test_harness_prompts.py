"""Unit tests verifying engineering and QS lessons encoded in harness prompts."""
from __future__ import annotations

import unittest

import auto_scale
import detail_finishes
import local_plan_indexer
import takeoff_methods
from agent_core import loop
from suites import (
    acoustical_ceilings,
    concrete,
    doors_windows,
    electrical,
    fire_protection,
    hvac,
    plumbing,
    roofing,
)
from suites.flooring import takeoff_guidance as flooring_guidance


class HarnessPromptTests(unittest.TestCase):
    def test_system_prompt_guardrails(self):
        s = loop.SYSTEM
        self.assertIn("Indonesian", s)
        self.assertIn("3'-0\" x 7'-0\"", s)
        self.assertIn("truncations", s)
        self.assertIn("net theoretical quantities", s)
        self.assertIn("allowances", s)

    def test_takeoff_methods_kinds_and_dispatch(self):
        self.assertIn("masonry_walls", takeoff_methods.KINDS)
        self.assertIn("structural_boq", takeoff_methods.KINDS)

        masonry = takeoff_methods.method("masonry_walls")
        self.assertEqual(masonry["kind"], "masonry_walls")
        self.assertIn("story_h - beam_drop", masonry["method"])
        self.assertIn("1D interval overlap", masonry["method"])
        self.assertIn("never generate lintels for columns", masonry["method"])
        self.assertIn("catwalk guardrails", masonry["method"])
        self.assertIn("AAC block", masonry["method"])

        # Alias dispatch
        self.assertEqual(takeoff_methods.method("aac")["kind"], "masonry_walls")

        structural = takeoff_methods.method("structural_boq")
        self.assertEqual(structural["kind"], "structural_boq")
        self.assertIn("beam-column joint", structural["method"])
        self.assertIn("stirrup legs", structural["method"])
        self.assertIn("footprint x depth", structural["method"])
        self.assertIn("CNP 200x3.2", structural["method"])
        self.assertIn("Lean Concrete", structural["method"])
        self.assertIn("Lantai Kerja", structural["method"])
        self.assertIn("Soil Excavation", structural["method"])
        self.assertIn("Galian Tanah", structural["method"])
        self.assertIn("ground-floor", structural["method"].lower())
        self.assertIn("bored_pile", structural["method"])
        self.assertIn("driven_pile", structural["method"])
        self.assertIn("PC2×2", structural["method"])
        self.assertIn("Questions tab", structural["method"])
        self.assertEqual(takeoff_methods.method("rebar")["kind"], "structural_boq")

    def test_takeoff_methods_upgraded_sections(self):
        wt = takeoff_methods.method("wall_tile")["method"]
        self.assertIn("30x30", wt)
        self.assertIn("cubicle partitions", wt)
        self.assertIn("100% of a room perimeter", wt)

        dw = takeoff_methods.method("doors_windows")["method"]
        self.assertIn("exterior glazing bands", dw)
        self.assertIn("existing/demo/NIC", dw)

        fl = takeoff_methods.method("floor")["method"]
        self.assertIn("VOID / OPEN TO BELOW", fl)
        self.assertIn("metric", fl.lower())

        gen = takeoff_methods.method("general")["method"]
        self.assertIn("story_h - beam_drop", gen)
        self.assertIn("VOID / OPEN TO BELOW", gen)
        self.assertIn("net theoretical quantities", gen)
        self.assertIn("measure_role", gen)
        self.assertIn("floor_area", gen)
        self.assertIn("surface_area", gen)
        self.assertIn('never `"area"`', gen)
        self.assertIn("buildup", gen)
        self.assertIn("LIFT", gen)
        self.assertIn("CWS", gen)
        self.assertIn("RWP", gen)
        self.assertIn("FH", gen)
        self.assertIn("TV", gen)
        self.assertIn("Tata Suara", gen)
        self.assertIn("CCTV", gen)
        self.assertIn("SLD", gen)
        self.assertIn("Landscape/Interiors/Structural", gen)
        self.assertIn("Layout1", gen)
        self.assertIn("model_frames", gen)
        self.assertIn("MH 217.743", gen)
        self.assertIn("OKT 2026", gen)
        self.assertIn("NOV 2026", gen)

    def test_takeoff_methods_mep_and_vertical_dz_guardrails(self):
        gen = takeoff_methods.method("general")["method"]
        self.assertEqual(takeoff_methods.method("electrical")["kind"], "general")
        self.assertEqual(takeoff_methods.method("plumbing")["kind"], "general")
        self.assertEqual(takeoff_methods.method("mechanical")["kind"], "general")
        for needle in (
            "Single Line Diagrams (SLDs)",
            "CAD 1:1",
            "144 px/in",
            'basis: "manual"',
            "manual_qty",
            "basis_qty",
            "Needs quantity",
            "titik",
            "TRAY ELEKTRONIK",
            "Sumur Resapan",
            "pool pump room",
            "duty+standby",
            "Δz",
            "vertical shaft risers",
            "vertical cable trays/ladders",
            "qty_note",
        ):
            self.assertIn(needle, gen)

    def test_vision_index_prompt_and_sheet_focus_blocks(self):
        base = local_plan_indexer._VISION_INDEX_PROMPT
        self.assertIn("SHX", base)
        self.assertIn("slope ratios", base)
        self.assertIn("1:50", base)

        roof = local_plan_indexer._vision_index_prompt_for_sheet("S-105 Roof Framing Plan")
        self.assertIn("ROOF / STEEL FRAMING", roof)
        self.assertIn("CNP", roof)
        self.assertIn("Trekstang", roof)

        mep = local_plan_indexer._vision_index_prompt_for_sheet("M-101 MEP Riser Diagram")
        self.assertIn("MEP PLAN / RISER", mep)
        self.assertIn("PW/DCW/DHW/SP/FP/HVAC", mep)
        self.assertIn("SHX", mep)

        detail = local_plan_indexer._vision_index_prompt_for_sheet("A-401 Finish Elevation & Detail")
        self.assertIn("FINISH / ELEVATION / DETAIL", detail)
        self.assertIn("z_from..z_to", detail)
        self.assertIn("0.30 m", detail)

        # Ensure generic structural framing still hits its own focus block
        framing = local_plan_indexer._vision_index_prompt_for_sheet("S-102 Beam Framing Plan")
        self.assertIn("STRUCTURAL FRAMING PLAN", framing)

        # Ensure generic section still hits its own focus block
        section = local_plan_indexer._vision_index_prompt_for_sheet("A-301 Building Section A-A")
        self.assertIn("SECTION / ELEVATION", section)

        # Site plan / civil infrastructure focus block
        site = local_plan_indexer._vision_index_prompt_for_sheet("A1-002 Site Plan 2 & Entrance")
        self.assertIn("SITE PLAN / CIVIL INFRASTRUCTURE", site)
        self.assertIn("rotated 2D similarity transform", site)
        self.assertIn("U-DITCH", site)
        self.assertIn("KANSTIN", site)

        # Architectural plan split-level lobby & amphitheater stair focus block
        arch_plan = local_plan_indexer._vision_index_prompt_for_sheet("A2-002 DENAH LANTAI 1")
        self.assertIn("ARCHITECTURAL PLAN", arch_plan)
        self.assertIn("split-level", arch_plan)
        self.assertIn("LOBBY", arch_plan)
        self.assertIn("TANGGA / AMPHI", arch_plan)
        self.assertIn("RUANG PANEL", arch_plan)
        self.assertIn("lobby slab soffit", arch_plan)
        self.assertIn("open-porch entry", arch_plan)
        self.assertIn("SF.01", arch_plan)
        self.assertIn("TANGGA DARURAT", arch_plan)
        self.assertIn("balconies", arch_plan)
        self.assertIn("planter/sun-hood", arch_plan)
        self.assertIn("rooftop penthouses", arch_plan)

    def test_auto_scale_prompt_separates_scales_and_slopes(self):
        p = auto_scale._VISION_SCALE_PROMPT
        self.assertIn("1:50", p)
        self.assertIn("1:150", p)
        self.assertIn("1:12", p)
        self.assertIn("slope ratios", p)
        self.assertIn("detail mini-scales", p)

    def test_detail_finishes_prompt_guardrails(self):
        p = detail_finishes._DETAIL_FINISHES_PROMPT
        self.assertIn("K-30", p)
        self.assertIn('["ACCENT"]', p)
        self.assertIn("cubicle/partition walls", p)
        self.assertIn("VOID", p)
        self.assertIn("0.30 m", p)
        self.assertIn("0.20 m", p)
        self.assertIn("Spandek", p)
        self.assertIn("Gravel / Drainage Cell", p)
        self.assertIn("Floor Hardener", p)

    def test_roof_waterproofing_and_gravel_separation_guardrails(self):
        roof_prompt = local_plan_indexer._vision_index_prompt_for_sheet("A2-006 DENAH RENCANA ATAP")
        self.assertIn("Spandek", roof_prompt)
        self.assertIn("Gravel / Drainage Cell", roof_prompt)
        self.assertIn("Floor Hardener", roof_prompt)

        roof_guidance = roofing.GUIDANCE
        self.assertIn("Spandek", roof_guidance)
        self.assertIn("Gravel / Drainage Cell", roof_guidance)
        self.assertIn("Floor Hardener", roof_guidance)

        gen = takeoff_methods.method("general")["method"]
        self.assertIn("Spandek", gen)
        self.assertIn("Gravel / Drainage Cell", gen)
        self.assertIn("Floor Hardener", gen)

    def test_practical_columns_and_lintel_prompt_guardrails(self):
        import rebar_details
        from suites import masonry

        mw = takeoff_methods.method("masonry_walls")["method"]
        self.assertIn("Kolom Praktis", mw)
        self.assertIn("Balok Lintel", mw)
        self.assertIn("Area ÷ 12 × H", mw)
        self.assertIn("collinear", mw)
        self.assertIn("unbraced spans", mw)
        self.assertIn("3.0 m", mw)
        self.assertIn("parapet", mw.lower())
        self.assertIn("NOT assumed by default", mw)
        self.assertIn("auto-detect", mw.lower())
        self.assertIn("detail drawings", mw.lower())

        mg = masonry.GUIDANCE
        self.assertIn("Kolom Praktis", mg)
        self.assertIn("Balok Lintel", mg)
        self.assertIn("Area ÷ 12 × H", mg)
        self.assertIn("collinear", mg)
        self.assertIn("unbraced spans", mg)
        self.assertIn("3.0 m", mg)
        self.assertIn("parapet", mg.lower())
        self.assertIn("NOT assumed by default", mg)
        self.assertIn("auto-detected", mg.lower())
        self.assertIn("detail drawings", mg.lower())

        rp = rebar_details._REBAR_EXTRACT_PROMPT
        self.assertIn("Kolom Praktis", rp)
        self.assertIn("Balok Praktis", rp)
        self.assertIn("never double-counted", rp)
        self.assertIn("bored_pile", rp)
        self.assertIn("driven_pile", rp)
        self.assertIn("SPIRAL", rp)
        self.assertIn("PC2×2", rp)
        self.assertIn("Questions tab", rp)

    def test_double_count_auto_trim_guardrails(self):
        self.assertIn("list_overlaps", loop.SYSTEM)
        self.assertIn("review_overlap", loop.SYSTEM)
        gen = takeoff_methods.method("general")["method"]
        self.assertIn("list_overlaps", gen)
        self.assertIn("judge/trim", gen)
        mw = takeoff_methods.method("masonry_walls")["method"]
        self.assertIn("list_overlaps", mw)
        self.assertIn("list_overlaps", flooring_guidance.FLOOR_TAKEOFF_GUIDANCE)

    def test_suite_guidances(self):
        self.assertIn("beam-column joint", concrete.GUIDANCE)
        self.assertIn("LxWxD", concrete.GUIDANCE)
        self.assertIn("CNP 200x3.2", concrete.GUIDANCE)

        self.assertIn("VOID / OPEN TO BELOW", acoustical_ceilings.GUIDANCE)
        self.assertIn("stairwells", acoustical_ceilings.GUIDANCE)

        self.assertIn("purlin/rafter", roofing.GUIDANCE)
        self.assertIn("0.20 m", roofing.GUIDANCE)

        self.assertIn("existing/demo/NIC", doors_windows.DOORS_WINDOWS_GUIDANCE)
        self.assertIn("exterior", doors_windows.DOORS_WINDOWS_GUIDANCE)

        self.assertIn("SHX/OCR", electrical.ELECTRICAL_GUIDANCE)
        self.assertIn("estimates", electrical.ELECTRICAL_GUIDANCE)

        self.assertIn("SMACNA", hvac.GUIDANCE)
        self.assertIn("SHX/OCR", hvac.GUIDANCE)

        self.assertIn("PW/DCW/DHW/SP", plumbing.PLUMBING_GUIDANCE)
        self.assertIn("SHX/OCR", plumbing.PLUMBING_GUIDANCE)

        self.assertIn("SHX/OCR", fire_protection.GUIDANCE)
        self.assertIn("estimates", fire_protection.GUIDANCE)

        self.assertIn("VOID / OPEN TO BELOW", flooring_guidance.FLOOR_TAKEOFF_GUIDANCE)
        self.assertIn("30x30", flooring_guidance.FLOOR_TAKEOFF_GUIDANCE)


if __name__ == "__main__":
    unittest.main()
