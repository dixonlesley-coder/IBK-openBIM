import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pdfdoc
import sheet_render

AR_PDF = Path(
    r"C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\workspace\projects\erlass-bhexman-school-cipayung-61fefc\source\260722_SEB_DED_AR.pdf"
)


class TestSheetRender(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.proj = Path(self._td.name)

    def tearDown(self):
        sheet_render._close_cached_docs()
        self._td.cleanup()

    def _make_sample_pdf(self, path: Path) -> None:
        with pdfdoc.new_pdf(engine="pdfium") as doc:
            pg = doc.new_page(width=600, height=400)
            # Draw a colored rectangle in the upper-left quadrant for crop alignment verification
            pg.draw_rect((60, 40, 240, 160), fill=(0.1, 0.2, 0.9), color=(0.0, 0.0, 0.0), width=2)
            pg.draw_rect((320, 200, 520, 340), fill=(0.9, 0.1, 0.1), color=(0.0, 0.0, 0.0), width=2)
            doc.save(str(path))

    def test_synthetic_page_info_render_cache_and_dark_mode(self):
        proj = self.proj
        pdf_path = proj / "sample.pdf"
        self._make_sample_pdf(pdf_path)

        info = sheet_render.page_info(pdf_path)
        self.assertEqual(info["num_pages"], 1)
        self.assertAlmostEqual(info["pages"][0]["w"], 600.0, places=2)
        self.assertAlmostEqual(info["pages"][0]["h"], 400.0, places=2)

        key = "a" * 32
        data, mime = sheet_render.render_sheet(proj, pdf_path, key, 1, w=1200, h=800, dark=False)
        self.assertEqual(mime, "image/jpeg")
        cached = sheet_render.cache_path(proj, key, 1, 1200, 800, False)
        self.assertTrue(cached.is_file())

        # Cache hit returns identical bytes
        data2, _ = sheet_render.render_sheet(proj, pdf_path, key, 1, w=1200, h=800, dark=False)
        self.assertEqual(data, data2)

        # Dark mode inverts background luminance
        dark_data, _ = sheet_render.render_sheet(proj, pdf_path, key, 1, w=1200, h=800, dark=True)
        light_img = Image.open(io.BytesIO(data))
        dark_img = Image.open(io.BytesIO(dark_data))
        self.assertEqual(light_img.size, (1200, 800))
        self.assertEqual(dark_img.size, (1200, 800))
        self.assertGreater(sum(light_img.getpixel((10, 10))), 700)
        self.assertLess(sum(dark_img.getpixel((10, 10))), 60)

    def test_render_crop_alignment_matches_full_sheet(self):
        proj = self.proj
        pdf_path = proj / "sample.pdf"
        self._make_sample_pdf(pdf_path)
        key = "b" * 32

        # Full sheet at scale=2.0 -> 1200x800
        full_bytes, _ = sheet_render.render_sheet(proj, pdf_path, key, 1, w=1200, h=800, dark=False)
        full_img = Image.open(io.BytesIO(full_bytes)).convert("RGB")

        # Crop covering (x=100, y=60, w=400, h=300) at scale=2.0
        crop_bytes, _ = sheet_render.render_crop(pdf_path, key, 1, scale=2.0, x=100, y=60, w=400, h=300, dark=False)
        crop_img = Image.open(io.BytesIO(crop_bytes)).convert("RGB")
        self.assertEqual(crop_img.size, (400, 300))

        expected = full_img.crop((100, 60, 500, 360))
        # Mean per-channel pixel diff across the aligned crop must be < 2.0 (JPEG rounding only)
        diffs = []
        for y in range(0, 300, 10):
            for x in range(0, 400, 10):
                p1 = crop_img.getpixel((x, y))
                p2 = expected.getpixel((x, y))
                diffs.extend([abs(p1[i] - p2[i]) for i in range(3)])
        mean_diff = sum(diffs) / len(diffs)
        self.assertLess(mean_diff, 2.0, f"Crop alignment mismatch: mean_diff={mean_diff:.2f}")

    def test_validation_rejects_bad_inputs(self):
        proj = self.proj
        pdf_path = proj / "sample.pdf"
        self._make_sample_pdf(pdf_path)
        with self.assertRaises(ValueError):
            sheet_render.render_sheet(proj, pdf_path, "bad-key", 1, w=100, h=100)
        with self.assertRaises(ValueError):
            sheet_render.render_sheet(proj, pdf_path, "c" * 32, 1, w=0, h=100)
        with self.assertRaises(IndexError):
            sheet_render.render_sheet(proj, pdf_path, "c" * 32, 99, w=100, h=100)

    @unittest.skipUnless(AR_PDF.is_file(), "live AR PDF not present")
    def test_real_ar_pdf_dimensions_match_pdfdoc(self):
        info = sheet_render.page_info(AR_PDF)
        with pdfdoc.open_pdf(str(AR_PDF)) as doc:
            self.assertEqual(info["num_pages"], len(doc))
            for i in (0, 32, 35, 37, len(doc) - 1):
                r = doc[i].rect
                self.assertAlmostEqual(info["pages"][i]["w"], r.width, places=1)
                self.assertAlmostEqual(info["pages"][i]["h"], r.height, places=1)


if __name__ == "__main__":
    unittest.main()
