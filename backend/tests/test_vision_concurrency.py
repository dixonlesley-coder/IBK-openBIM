"""Unit tests for concurrent per-sheet AI Vision session orchestration."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import ai_features
import detail_finishes
import local_plan_indexer


class VisionConcurrencyHelperTests(unittest.TestCase):
    def test_defaults_and_clamping(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ai_features.vision_concurrency(0), 0)
            self.assertEqual(ai_features.vision_concurrency(-3), 0)
            self.assertEqual(ai_features.vision_concurrency(4), 4)
            self.assertEqual(ai_features.vision_concurrency(20), 20)
            self.assertEqual(ai_features.vision_concurrency(40), 20)

    def test_global_and_per_job_env_overrides(self):
        with mock.patch.dict(os.environ, {"OTP_VISION_CONCURRENCY": "16"}, clear=True):
            self.assertEqual(ai_features.vision_concurrency(40), 16)
            self.assertEqual(ai_features.vision_concurrency(5), 5)

        with mock.patch.dict(
            os.environ,
            {"OTP_VISION_CONCURRENCY": "12", "OTP_VISION_INDEX_CONCURRENCY": "6"},
            clear=True,
        ):
            self.assertEqual(
                ai_features.vision_concurrency(40, env_var="OTP_VISION_INDEX_CONCURRENCY"),
                6,
            )

    def test_invalid_and_out_of_range_env_values(self):
        with mock.patch.dict(os.environ, {"OTP_VISION_CONCURRENCY": "not-a-number"}, clear=True):
            self.assertEqual(ai_features.vision_concurrency(40), 20)
        with mock.patch.dict(os.environ, {"OTP_VISION_CONCURRENCY": "999"}, clear=True):
            self.assertEqual(ai_features.vision_concurrency(40), ai_features.MAX_VISION_CONCURRENCY)
        with mock.patch.dict(os.environ, {"OTP_VISION_CONCURRENCY": "0"}, clear=True):
            self.assertEqual(ai_features.vision_concurrency(40), 1)


class VisionIndexRetryTests(unittest.TestCase):
    def test_retries_once_on_429_and_writes_thread_safe_cache(self):
        calls = {"n": 0}

        def _fake_vision_json(*_a, **_kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ai_features.AiFeatureError("rate limit 429 exceeded", code="rate_limit", status=429)
            return {
                "sheet_no": "A-101",
                "sheet_title": "DENAH LANTAI 1",
                "sheet_kind": "plan",
                "tables": [],
                "rooms": [],
                "legends": [],
            }

        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td)
            pdf_path = cache_dir / "test.pdf"
            pdf_path.write_bytes(b"%PDF-1.4")
            with (
                mock.patch.object(local_plan_indexer.pdfdoc, "render_png", return_value=b"\x89PNG"),
                mock.patch.object(local_plan_indexer, "_load_cad_grounding_hints", return_value=""),
                mock.patch.object(local_plan_indexer.time, "sleep", return_value=None),
                mock.patch.object(ai_features, "vision_json", side_effect=_fake_vision_json),
            ):
                res = local_plan_indexer._vision_index_sheet(
                    pdf_path, 1, 1000.0, 800.0, "test.pdf", "abc123", cache_dir
                )
            self.assertIsNotNone(res)
            self.assertEqual(calls["n"], 2)
            cache_file = cache_dir / f"abc123_p1.v{local_plan_indexer.VISION_CACHE_VERSION}.json"
            self.assertTrue(cache_file.is_file())

    def test_does_not_retry_sign_in_required(self):
        calls = {"n": 0}

        def _fake_vision_json(*_a, **_kw):
            calls["n"] += 1
            raise ai_features.AiSignInRequired("sign in required")

        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td)
            pdf_path = cache_dir / "test.pdf"
            pdf_path.write_bytes(b"%PDF-1.4")
            with (
                mock.patch.object(local_plan_indexer.pdfdoc, "render_png", return_value=b"\x89PNG"),
                mock.patch.object(local_plan_indexer, "_load_cad_grounding_hints", return_value=""),
                mock.patch.object(local_plan_indexer.time, "sleep", return_value=None),
                mock.patch.object(ai_features, "vision_json", side_effect=_fake_vision_json),
            ):
                with self.assertRaises(ai_features.AiSignInRequired):
                    local_plan_indexer._vision_index_sheet(
                        pdf_path, 1, 1000.0, 800.0, "test.pdf", "abc123", cache_dir
                    )
            self.assertEqual(calls["n"], 1)


class DetailFinishesConcurrencyTests(unittest.TestCase):
    def test_scans_multiple_sheets_concurrently_and_preserves_order(self):
        barrier = threading.Barrier(3, timeout=5.0)
        in_flight_lock = threading.Lock()
        in_flight = 0
        max_in_flight = 0

        def _fake_caller(_pid, sid, _png, context=None):
            nonlocal in_flight, max_in_flight
            with in_flight_lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
            try:
                barrier.wait()
                return {
                    "provider": "gemini",
                    "materials": [{"code": f"M-{sid}", "name": f"Mat {sid}", "category": "floor_ceramic"}],
                    "assignments": [],
                }
            finally:
                with in_flight_lock:
                    in_flight -= 1

        targets = [
            {"sheet_id": "A-101.pdf", "file": "A-101.pdf", "page": 1, "sheet_no": "A-101", "title": "Plan 1"},
            {"sheet_id": "A-102.pdf", "file": "A-102.pdf", "page": 1, "sheet_no": "A-102", "title": "Plan 2"},
            {"sheet_id": "A-103.pdf", "file": "A-103.pdf", "page": 1, "sheet_no": "A-103", "title": "Plan 3"},
        ]

        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "demo"
            (proj_dir / "source").mkdir(parents=True)
            with (
                mock.patch.object(detail_finishes.store, "PROJECTS_DIR", Path(td)),
                mock.patch.object(detail_finishes, "VISION_CALLER", _fake_caller),
                mock.patch.object(detail_finishes, "select_detail_sheets", return_value=targets),
                mock.patch.object(detail_finishes, "_sheet_sha256", side_effect=lambda _pid, sh: f"sha-{sh['sheet_id']}"),
                mock.patch.object(detail_finishes, "_load_vision_cache", return_value={}),
                mock.patch.object(detail_finishes, "_save_vision_cache", return_value=None),
                mock.patch.object(detail_finishes, "load_detail_finishes", return_value={"materials": [], "assignments": []}),
                mock.patch("sheet_image.render_sheet_image", return_value=(b"\x89PNG", {})),
                mock.patch("local_plan_indexer._load_cad_grounding_hints", return_value=""),
            ):
                out = detail_finishes.extract_project_detail_finishes("demo", force=True)

        self.assertGreaterEqual(max_in_flight, 3)
        self.assertEqual(out["sheets_scanned"], ["A-101.pdf", "A-102.pdf", "A-103.pdf"])
        self.assertEqual([m["code"] for m in out["materials"]], ["M-A-101.PDF", "M-A-102.PDF", "M-A-103.PDF"])

    def test_sign_in_required_returns_clean_status(self):
        def _fake_caller(_pid, _sid, _png, context=None):
            raise ai_features.AiSignInRequired("sign in required")

        targets = [
            {"sheet_id": "A-101.pdf", "file": "A-101.pdf", "page": 1, "sheet_no": "A-101", "title": "Plan 1"},
            {"sheet_id": "A-102.pdf", "file": "A-102.pdf", "page": 1, "sheet_no": "A-102", "title": "Plan 2"},
        ]

        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "demo"
            (proj_dir / "source").mkdir(parents=True)
            with (
                mock.patch.object(detail_finishes.store, "PROJECTS_DIR", Path(td)),
                mock.patch.object(detail_finishes, "VISION_CALLER", _fake_caller),
                mock.patch.object(detail_finishes, "select_detail_sheets", return_value=targets),
                mock.patch.object(detail_finishes, "_sheet_sha256", side_effect=lambda _pid, sh: f"sha-{sh['sheet_id']}"),
                mock.patch.object(detail_finishes, "_load_vision_cache", return_value={}),
                mock.patch.object(detail_finishes, "_save_vision_cache", return_value=None),
                mock.patch.object(detail_finishes, "load_detail_finishes", return_value={"materials": [], "assignments": []}),
                mock.patch("sheet_image.render_sheet_image", return_value=(b"\x89PNG", {})),
                mock.patch("local_plan_indexer._load_cad_grounding_hints", return_value=""),
            ):
                out = detail_finishes.extract_project_detail_finishes("demo", force=True)

        self.assertEqual(out["status"], "sign_in_required")
        self.assertEqual(out["sign_in_url"], ai_features.SIGN_IN_URL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
