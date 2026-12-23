"""Unit tests for AutoCAD Layout1 stub detection, Model-Space ribbon frame splitting,
and 3-decimal survey elevation sheet-number rejection."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

import ezdxf

import cad_sheets
import cad_to_pdf
from project_record import sheets as sheetmeta


class TestIsRealPaperLayout(unittest.TestCase):
    def test_bare_default_layout1_stub_returns_false(self):
        """A bare AutoCAD Layout1 stub (paper canvas VP + 1 bare model VP + 0 non-VP entities) -> False."""
        doc = ezdxf.new("R2010")
        lay = doc.layouts.get("Layout1")
        # Clear any default entities and construct the exact AutoCAD Layout1 stub:
        # VP id=1 (paper canvas framing itself) + VP id=2 (1 bare model viewport), 0 non-VP entities.
        for e in list(lay):
            lay.delete_entity(e)
        vp1 = lay.add_viewport(
            center=(145.5, 102.0),
            size=(517.4, 222.18),
            view_center_point=(145.5, 102.0),
            view_height=222.18,
        )
        vp1.dxf.id = 1
        vp1.dxf.status = 1
        vp2 = lay.add_viewport(
            center=(145.5, 102.0),
            size=(232.8, 163.2),
            view_center_point=(538569.4, 486585.8),
            view_height=1493672.5,
        )
        vp2.dxf.id = 2
        vp2.dxf.status = 1

        self.assertFalse(cad_sheets.is_real_paper_layout(lay))
        sheets, mode = cad_to_pdf.sheets_of(doc)
        self.assertEqual(mode, "model_single")
        self.assertEqual([s.name for s in sheets], ["Model"])

    def test_paper_layout_with_title_block_returns_true(self):
        """A genuine Paper Space layout with a model VP + >=3 non-VP title-block entities -> True."""
        doc = ezdxf.new("R2010")
        lay = doc.layouts.get("Layout1")
        for e in list(lay):
            lay.delete_entity(e)
        vp1 = lay.add_viewport(
            center=(420.0, 297.0),
            size=(841.0, 594.0),
            view_center_point=(420.0, 297.0),
            view_height=594.0,
        )
        vp1.dxf.id = 1
        vp1.dxf.status = 1
        vp2 = lay.add_viewport(
            center=(380.0, 300.0),
            size=(700.0, 520.0),
            view_center_point=(10000.0, 8000.0),
            view_height=50000.0,
        )
        vp2.dxf.id = 2
        vp2.dxf.status = 2
        # Add title block border + texts (>= 3 non-VP entities)
        lay.add_lwpolyline([(0, 0), (841, 0), (841, 594), (0, 594), (0, 0)])
        lay.add_line((700, 0), (700, 594))
        lay.add_text("A-101", dxfattribs={"insert": (720, 40), "height": 10})

        self.assertTrue(cad_sheets.is_real_paper_layout(lay))
        sheets, mode = cad_to_pdf.sheets_of(doc)
        self.assertEqual(mode, "paper_space")
        self.assertEqual([s.name for s in sheets], ["Layout1"])

    def test_paper_layout_with_two_model_viewports_returns_true(self):
        """A genuine Paper Space layout with paper canvas VP + >=2 real model viewports -> True."""
        doc = ezdxf.new("R2010")
        lay = doc.layouts.get("Layout1")
        for e in list(lay):
            lay.delete_entity(e)
        vp1 = lay.add_viewport(
            center=(420.0, 297.0),
            size=(841.0, 594.0),
            view_center_point=(420.0, 297.0),
            view_height=594.0,
        )
        vp1.dxf.id = 1
        vp1.dxf.status = 1
        vp2 = lay.add_viewport(
            center=(220.0, 297.0),
            size=(380.0, 500.0),
            view_center_point=(10000.0, 8000.0),
            view_height=50000.0,
        )
        vp2.dxf.id = 2
        vp2.dxf.status = 2
        vp3 = lay.add_viewport(
            center=(620.0, 297.0),
            size=(380.0, 500.0),
            view_center_point=(40000.0, 8000.0),
            view_height=50000.0,
        )
        vp3.dxf.id = 3
        vp3.dxf.status = 3

        self.assertTrue(cad_sheets.is_real_paper_layout(lay))


class TestModelSpaceRibbonFrames(unittest.TestCase):
    def test_15_sheet_horizontal_ribbon_with_far_stray_speck(self):
        """15-sheet horizontal Model Space ribbon with a far stray speck detects all 15 frames."""
        doc = ezdxf.new("R2010")
        lines = []
        texts = []
        w, h = 84100.0, 59400.0
        pitch = 100000.0
        for i in range(15):
            x0 = i * pitch
            y0 = 0.0
            x1 = x0 + w
            y1 = y0 + h
            # Outer closed border polyline
            lines.append((0.25, [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], "BORDER"))
            # Add >= 6 interior drawing lines so frame passes non-empty check
            for k in range(6):
                ly = y0 + 5000.0 + k * 6000.0
                lines.append((0.25, [(x0 + 5000.0, ly), (x1 - 15000.0, ly)], "WALL"))
            texts.append({
                "text": f"AC-{i + 1:02d}",
                "m": [1.0, 0.0, 0.0, 1.0, x0 + w * 0.85, y0 + h * 0.10],
                "cap": 2000.0,
                "width": 10000.0,
                "layer": "TEXT",
            })

        # Add a far stray speck inflating raw bounds dramatically (both >5x and moderate 3x)
        lines.append((0.25, [(50_000_000.0, 50_000_000.0), (50_000_100.0, 50_000_100.0)], "0"))
        lines.append((0.25, [(-50_000_000.0, -50_000_000.0), (-49_999_900.0, -49_999_900.0)], "0"))
        # Also a moderate stray speck (~3x core span, not trimmed by 5x outlier pass)
        lines.append((0.25, [(4_500_000.0, 2_000_000.0), (4_500_100.0, 2_000_100.0)], "0"))

        rec = SimpleNamespace(lines=lines, fills=[])
        frames = cad_sheets.detect_model_frames(doc, rec, texts)
        self.assertEqual(len(frames), 15)
        self.assertEqual([f["sheet_no"] for f in frames], [f"AC-{i + 1:02d}" for i in range(15)])


class TestThreeDecimalElevationRejection(unittest.TestCase):
    def test_three_decimal_elevations_rejected_in_cad_sheets_and_project_record(self):
        bad_tokens = [
            "MH 217.743",
            "MH-217.743",
            "EL 102.450",
            "INV 98.125",
            "A1.001",
        ]
        for tok in bad_tokens:
            with self.subTest(bad=tok):
                self.assertIsNone(cad_sheets._CAD_SHEET_NO_RE.match(tok))
                self.assertIsNone(cad_sheets._CAD_LABELED_NO_RE.match(f"SHEET NO: {tok}"))
                self.assertEqual(sheetmeta.parse_number(tok), {})

        # Real sheet numbers (1-2 decimal digits or hyphenated 3-digit numbers) still pass
        good_tokens = [
            "A1.01",
            "A-101.1",
            "S-101.02",
            "A2-001",
            "AC-01",
            "MH-101",
            "M-101-001",
        ]
        for tok in good_tokens:
            with self.subTest(good=tok):
                self.assertIsNotNone(cad_sheets._CAD_SHEET_NO_RE.match(tok))
                self.assertIsNotNone(cad_sheets._CAD_LABELED_NO_RE.match(f"SHEET NO: {tok}"))
                self.assertTrue(bool(sheetmeta.parse_number(tok)))

        # extract_title_from_cad_texts must not pick MH 217.743 as sheet_no
        texts = [
            {
                "text": "MH 217.743",
                "m": [1.0, 0.0, 0.0, 1.0, 850.0, 50.0],
                "cap": 20.0,
                "width": 120.0,
                "layer": "TEXT",
            },
        ]
        sno, _title = cad_sheets.extract_title_from_cad_texts(texts, (0.0, 0.0, 1000.0, 700.0))
        self.assertEqual(sno, "")


class TestMonthYearRejectionAndContainerBox(unittest.TestCase):
    def test_month_year_tokens_rejected_and_four_letter_sheet_no_extracted(self):
        bad_dates = ["OKT 2026", "NOV 2026", "OCT 2026", "DES 2025", "JAN-2026", "OKTOBER 2026"]
        for tok in bad_dates:
            with self.subTest(bad=tok):
                self.assertIsNotNone(cad_sheets._MONTH_YEAR_RE.match(tok))
                self.assertEqual(sheetmeta.parse_number(tok), {})

        # Title block containing DATE=OKT 2026 and DWG. NO=CCTV-001 must pick CCTV-001, never OKT 2026.
        texts = [
            {"text": "DATE", "m": [1.0, 0.0, 0.0, 1.0, 867.0, 74.0], "cap": 10.0, "width": 30.0, "layer": "KOP"},
            {"text": "OKT 2026", "m": [1.0, 0.0, 0.0, 1.0, 867.0, 61.0], "cap": 10.0, "width": 60.0, "layer": "KOP"},
            {"text": "DWG. NO", "m": [1.0, 0.0, 0.0, 1.0, 950.0, 43.0], "cap": 10.0, "width": 45.0, "layer": "KOP"},
            {"text": "CCTV-001", "m": [1.0, 0.0, 0.0, 1.0, 945.0, 28.0], "cap": 12.0, "width": 55.0, "layer": "KOP"},
        ]
        sno, _title = cad_sheets.extract_title_from_cad_texts(texts, (0.0, 0.0, 1000.0, 1000.0))
        self.assertEqual(sno, "CCTV-001")

        # When only OKT 2026 is present in title block, sheet_no stays empty.
        sno_only_date, _ = cad_sheets.extract_title_from_cad_texts(texts[:2], (0.0, 0.0, 1000.0, 1000.0))
        self.assertEqual(sno_only_date, "")

    def test_outer_container_box_around_multiple_kop_frames_is_dropped(self):
        """A giant non-TB rectangle enclosing multiple KOP sheet frames must not swallow them."""
        doc = ezdxf.new("R2010")
        lines = []
        texts = []
        w, h = 160000.0, 115000.0
        # Giant non-TB container box enclosing a 2x3 grid of KOP sheets
        lines.append((0.25, [(0.0, 0.0), (650000.0, 0.0), (650000.0, 350000.0), (0.0, 350000.0), (0.0, 0.0)], "0"))
        idx = 107
        for row in range(2):
            for col in range(3):
                x0 = 20000.0 + col * 200000.0
                y0 = 20000.0 + row * 150000.0
                x1, y1 = x0 + w, y0 + h
                lines.append((0.25, [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], "KOP"))
                for k in range(6):
                    ly = y0 + 10000.0 + k * 12000.0
                    lines.append((0.25, [(x0 + 10000.0, ly), (x1 - 20000.0, ly)], "WALL"))
                texts.append({
                    "text": f"EL-{idx}",
                    "m": [1.0, 0.0, 0.0, 1.0, x0 + w * 0.85, y0 + h * 0.08],
                    "cap": 2000.0,
                    "width": 12000.0,
                    "layer": "TEXT",
                })
                idx += 1

        rec = SimpleNamespace(lines=lines, fills=[])
        frames = cad_sheets.detect_model_frames(doc, rec, texts)
        self.assertEqual(len(frames), 6)
        self.assertEqual(sorted(f["sheet_no"] for f in frames), [f"EL-{n}" for n in range(107, 113)])


class TestOutlierClusterAndPaperStubFallback(unittest.TestCase):
    def test_trim_outlier_primitives_drops_26pct_faraway_cluster(self):
        """A ~26% stray-junk cluster at (0,0) separated by >20x core span from a 74% core cluster is dropped."""
        lines = []
        # 26 stray junk lines near (0, 0)
        for i in range(26):
            lines.append((0.25, [(i * 10.0, 0.0), (i * 10.0 + 5.0, 5.0)], "0"))
        # 74 real drawing lines in a 1e6 span centered near 3.5e8
        base_x = 350_000_000.0
        for i in range(74):
            x = base_x + i * 10_000.0
            lines.append((0.25, [(x, 0.0), (x + 5_000.0, 50_000.0)], "POOL"))

        t_lines, _t_fills, _t_texts = cad_sheets._trim_outlier_primitives(lines, [], [])
        self.assertEqual(len(t_lines), 74)
        self.assertTrue(all(pts[0][0] >= base_x for _lw, pts, _l in t_lines))

        # Tight drawing with 65% vs 35% separated by only 3x core span must NOT be trimmed
        tight_lines = []
        for i in range(35):
            tight_lines.append((0.25, [(i * 10.0, 0.0), (i * 10.0 + 5.0, 5.0)], "A"))
        for i in range(65):
            x = 2_000.0 + i * 10.0
            tight_lines.append((0.25, [(x, 0.0), (x + 5.0, 5.0)], "B"))
        kt_lines, _, _ = cad_sheets._trim_outlier_primitives(tight_lines, [], [])
        self.assertEqual(len(kt_lines), 100)

    def test_sheets_of_falls_back_to_model_frames_when_single_paper_layout_is_stub(self):
        """1 small Paper Space layout (<80 primitives) with >=200 Model Space primitives forming >=2 frames falls back."""
        doc = ezdxf.new("R2010")
        lay = doc.layouts.get("Layout1")
        for e in list(lay):
            lay.delete_entity(e)
        vp1 = lay.add_viewport(
            center=(420.0, 297.0),
            size=(841.0, 594.0),
            view_center_point=(420.0, 297.0),
            view_height=594.0,
        )
        vp1.dxf.id = 1
        vp1.dxf.status = 1
        # 4 non-VP entities in Paper Space (passes is_real_paper_layout, but < 80 primitives and 0 model VPs)
        lay.add_lwpolyline([(0, 0), (841, 0), (841, 594), (0, 594), (0, 0)])
        lay.add_line((700, 0), (700, 594))
        lay.add_text("STUB", dxfattribs={"insert": (720, 40), "height": 10})
        lay.add_line((0, 100), (841, 100))

        # Populate Model Space with >= 200 primitives across 2 clear sheet frames
        msp = doc.modelspace()
        w, h = 84100.0, 59400.0
        for idx in range(2):
            x0 = idx * 100000.0
            y0 = 0.0
            x1, y1 = x0 + w, y0 + h
            msp.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], dxfattribs={"layer": "KOP"})
            for k in range(105):
                ly = y0 + 2000.0 + k * 500.0
                msp.add_line((x0 + 5000.0, ly), (x1 - 15000.0, ly), dxfattribs={"layer": "WALL"})
            msp.add_text(
                f"M-{idx + 1:02d}",
                dxfattribs={"insert": (x0 + w * 0.85, y0 + h * 0.10), "height": 2000.0, "layer": "TEXT"},
            )

        self.assertTrue(cad_sheets.is_real_paper_layout(lay))
        sheets, mode = cad_to_pdf.sheets_of(doc)
        self.assertEqual(mode, "model_frames")
        self.assertEqual([s.name for s in sheets], ["Model"])


if __name__ == "__main__":
    unittest.main()
