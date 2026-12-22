"""Unit tests for MEP/Indonesian sheet discipline parsing and stale failed CAD-job cleanup."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import cad_jobs
import local_plan_indexer
import store
from project_record import sheets


class SheetDisciplineClassificationTests(unittest.TestCase):
    def test_mep_and_indonesian_mechanical_prefixes(self):
        cases = [
            ("LIFT-000", "LIFT", "mechanical"),
            ("LIFT-01-A", "LIFT", "mechanical"),
            ("LIFT-01-B", "LIFT", "mechanical"),
            ("HVAC-01", "HVAC", "mechanical"),
            ("MVAC-101", "MVAC", "mechanical"),
            ("VAC-02", "VAC", "mechanical"),
            ("AC-01", "AC", "mechanical"),
            ("TU-01", "TU", "mechanical"),
            ("VT-01", "VT", "mechanical"),
            ("MEP-101", "MEP", "mechanical"),
        ]
        for sheet_no, expected_des, expected_disc in cases:
            with self.subTest(sheet_no=sheet_no):
                parsed = sheets.parse_number(sheet_no)
                self.assertEqual(parsed.get("designator"), expected_des)
                self.assertEqual(parsed.get("discipline"), expected_disc)

    def test_mep_and_indonesian_plumbing_prefixes(self):
        cases = [
            ("CWS-01", "CWS"),
            ("HWS-01", "HWS"),
            ("SWP-01", "SWP"),
            ("RWP-101", "RWP"),
            ("WWP-01", "WWP"),
            ("STP-01", "STP"),
            ("SWD-01", "SWD"),
            ("LPG-01", "LPG"),
            ("GAS-01", "GAS"),
            ("PLB-01", "PLB"),
            ("PL-01", "PL"),
            ("IRG-01", "IRG"),
            ("IR-01", "IR"),
            ("POOL-01", "POOL"),
        ]
        for sheet_no, expected_des in cases:
            with self.subTest(sheet_no=sheet_no):
                parsed = sheets.parse_number(sheet_no)
                self.assertEqual(parsed.get("designator"), expected_des)
                self.assertEqual(parsed.get("discipline"), "plumbing")

    def test_fire_protection_prefixes(self):
        for prefix in ("FF", "FH", "FP", "FS", "FA", "FAS", "HYD", "SPR"):
            with self.subTest(prefix=prefix):
                parsed = sheets.parse_number(f"{prefix}-01")
                self.assertEqual(parsed.get("designator"), prefix)
                self.assertEqual(parsed.get("discipline"), "fire_protection")

    def test_telecommunications_elv_prefixes(self):
        prefixes = (
            "CCTV", "IPTV", "MATV", "WIFI", "LAN", "IP", "IT", "PA",
            "TS", "TV", "TEL", "TELP", "BAS", "BMS", "ACS", "SEC", "DATA", "COM", "ELV",
        )
        for prefix in prefixes:
            with self.subTest(prefix=prefix):
                parsed = sheets.parse_number(f"{prefix}-01")
                self.assertEqual(parsed.get("designator"), prefix)
                self.assertEqual(parsed.get("discipline"), "telecommunications")

    def test_electrical_prefixes(self):
        prefixes = (
            "SLD", "FDR", "FD", "TRAY", "GRD", "GND", "PW",
            "EL", "LT", "EP", "ES", "ET", "EF", "ED", "EG",
        )
        for prefix in prefixes:
            with self.subTest(prefix=prefix):
                parsed = sheets.parse_number(f"{prefix}-01")
                self.assertEqual(parsed.get("designator"), prefix)
                self.assertEqual(parsed.get("discipline"), "electrical")

    def test_us_ncs_regressions_preserved(self):
        cases = [
            ("L-101", "L", "landscape"),
            ("I-101", "I", "interiors"),
            ("ID-101", "ID", "interiors"),
            ("IN-101", "IN", "interiors"),
            ("A-101", "A", "architectural"),
            ("AD-101", "AD", "architectural"),
            ("AE-101", "AE", "architectural"),
            ("AS-101", "AS", "architectural"),
            ("S-101", "S", "structural"),
            ("C-101", "C", "civil"),
            ("ESC-1", "ESC", "civil"),
            ("EC-1", "EC", "civil"),
            ("E-101", "E", "electrical"),
            ("M-101", "M", "mechanical"),
            ("P-101", "P", "plumbing"),
            ("G-001", "G", "general"),
        ]
        for sheet_no, expected_des, expected_disc in cases:
            with self.subTest(sheet_no=sheet_no):
                parsed = sheets.parse_number(sheet_no)
                self.assertEqual(parsed.get("designator"), expected_des)
                self.assertEqual(parsed.get("discipline"), expected_disc)

    def test_elev_callout_guard_still_rejects_elevation_marks(self):
        self.assertEqual(sheets.parse_number("ELV+1.00"), {})
        self.assertEqual(sheets.parse_number("ELV-0.50"), {})
        self.assertEqual(sheets.parse_number("FFL+3.20"), {})

    def test_title_disambiguation_for_lp_and_r(self):
        self.assertEqual(sheets.parse_number("LP-01", "LIGHTNING PROTECTION PLAN").get("discipline"), "electrical")
        self.assertEqual(sheets.parse_number("LP-02", "DENAH PENANGKAL PETIR").get("discipline"), "electrical")
        self.assertEqual(sheets.parse_number("LP-03", "GROUNDING SYSTEM").get("discipline"), "electrical")
        self.assertEqual(sheets.parse_number("LP-01").get("discipline"), "landscape")

        self.assertEqual(sheets.parse_number("R-101", "ROOF PLAN").get("discipline"), "architectural")
        self.assertEqual(sheets.parse_number("R-101").get("discipline"), "resource")

    def test_month_year_rejection_and_elv_title_disambiguation(self):
        for bad in ("OKT 2026", "NOV 2026", "OCT 2026", "DES 2025", "JANUARI 2026"):
            with self.subTest(bad=bad):
                self.assertEqual(sheets.parse_number(bad), {})

        self.assertEqual(sheets.parse_number("SS-101", "INSTALASI TATA SUARA").get("discipline"), "telecommunications")
        self.assertEqual(sheets.parse_number("SS-101", "PUBLIC ADDRESS SPEAKER PLAN").get("discipline"), "telecommunications")
        self.assertEqual(sheets.parse_number("SS-101").get("discipline"), "structural")

        self.assertEqual(sheets.parse_number("D-001", "WIFI & LAN FLOOR PLAN").get("discipline"), "telecommunications")
        self.assertEqual(sheets.parse_number("D-001", "DATA NETWORK DIAGRAM").get("discipline"), "telecommunications")
        self.assertEqual(sheets.parse_number("D-001").get("discipline"), "process")

        self.assertEqual(sheets.parse_number("CC-101", "DENAH INSTALASI CCTV").get("discipline"), "telecommunications")
        self.assertEqual(sheets.parse_number("CC-102", "SECURITY CAMERA LAYOUT").get("discipline"), "telecommunications")

    def test_local_plan_indexer_sheet_no_validation_and_title_cleaning(self):
        for good in ("CCTV-000", "CCTV-101", "WIFI-101", "LIFT-000", "HVAC-01", "RWP-101", "EL-107", "A-101"):
            with self.subTest(good=good):
                self.assertTrue(local_plan_indexer._is_valid_sheet_no_token(good))

        for bad in ("OKT 2026", "NOV 2026", "MH 217.743", "ROOM-101", "AREA-101"):
            with self.subTest(bad=bad):
                self.assertFalse(local_plan_indexer._is_valid_sheet_no_token(bad))

        self.assertIsNone(local_plan_indexer._valid_vision_sheet_no("OKT 2026"))
        self.assertIsNone(local_plan_indexer._valid_vision_sheet_no("MH 217.743"))
        self.assertEqual(local_plan_indexer._valid_vision_sheet_no("CCTV-101"), "CCTV-101")

        self.assertIsNone(local_plan_indexer._clean_sheet_title("Gazebo 224.929 213.048 217.853 221.508"))
        self.assertEqual(
            local_plan_indexer._clean_sheet_title("Instalasi IP CCTV Utility Floor"),
            "Instalasi IP CCTV Utility Floor",
        )


class CadJobsCleanupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.projects_dir = Path(self._tmp.name) / "projects"
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.project_id = "test-proj-001"
        self.proj_dir = self.projects_dir / self.project_id
        self.proj_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_root = self.proj_dir / "source" / ".cad-jobs"
        self.jobs_root.mkdir(parents=True, exist_ok=True)

        self._orig_projects_dir = store.PROJECTS_DIR
        store.PROJECTS_DIR = self.projects_dir
        with cad_jobs._LOCK:
            cad_jobs._JOBS.pop(self.project_id, None)

    def tearDown(self):
        with cad_jobs._LOCK:
            cad_jobs._JOBS.pop(self.project_id, None)
        store.PROJECTS_DIR = self._orig_projects_dir
        self._tmp.cleanup()

    def _write_project(self, source_files: list[dict]) -> None:
        (self.proj_dir / "project.json").write_text(
            json.dumps({"id": self.project_id, "name": "Test", "source_files": source_files}),
            encoding="utf-8",
        )

    def _write_job(self, job_id: str, filename: str, state: str = "failed", started_at: float | None = None) -> Path:
        jdir = self.jobs_root / job_id
        jdir.mkdir(parents=True, exist_ok=True)
        now = started_at if started_at is not None else time.time()
        status = {
            "job_id": job_id,
            "project_id": self.project_id,
            "filename": filename,
            "state": state,
            "stage": state,
            "started_at": now,
            "updated_at": now,
            "error": "Conversion failed" if state == "failed" else None,
        }
        (jdir / "status.json").write_text(json.dumps(status), encoding="utf-8")
        return jdir

    def test_list_jobs_hides_and_cleans_failed_jobs_already_in_project(self):
        self._write_project([
            {
                "name": "MEP-LIFT.cad",
                "original": {"name": "MEP-LIFT.dwg"},
            },
            {
                "name": "STRUCTURAL-PLAN.pdf",
            },
        ])
        now = time.time()
        # 1. Failed job matching original name + stem -> should be omitted & deleted
        d1 = self._write_job("job_registered_orig", "MEP-LIFT.dwg", state="failed", started_at=now - 10)
        # 2. Failed job in memory + on disk matching stem of registered entry -> should be omitted, popped, deleted
        d2 = self._write_job("job_registered_mem", "STRUCTURAL-PLAN.dwg", state="failed", started_at=now - 5)
        with cad_jobs._LOCK:
            cad_jobs._JOBS.setdefault(self.project_id, {})["job_registered_mem"] = cad_jobs._JobHandle(
                d2,
                {
                    "job_id": "job_registered_mem",
                    "project_id": self.project_id,
                    "filename": "STRUCTURAL-PLAN.dwg",
                    "state": "failed",
                    "stage": "failed",
                    "started_at": now - 5,
                    "updated_at": now - 5,
                    "sheets": [],
                },
                None,
            )
        # 3. Failed job for a file NOT in project.json -> must be preserved
        d3 = self._write_job("job_missing_file", "UNUPLOADED-HVAC.dwg", state="failed", started_at=now - 2)
        # 4. Completed job for a registered file -> must be preserved
        d4 = self._write_job("job_completed_ok", "MEP-LIFT.dwg", state="completed", started_at=now - 1)

        jobs = cad_jobs.list_jobs(self.project_id)
        returned_ids = [j["job_id"] for j in jobs]

        self.assertNotIn("job_registered_orig", returned_ids)
        self.assertNotIn("job_registered_mem", returned_ids)
        self.assertIn("job_missing_file", returned_ids)
        self.assertIn("job_completed_ok", returned_ids)

        self.assertFalse(d1.exists())
        self.assertFalse(d2.exists())
        self.assertTrue(d3.exists())
        self.assertTrue(d4.exists())

        with cad_jobs._LOCK:
            self.assertNotIn("job_registered_mem", cad_jobs._JOBS.get(self.project_id, {}))

    def test_list_jobs_sweeps_expired_disk_jobs(self):
        self._write_project([])
        d_old = self._write_job("job_expired", "OLD.dwg", state="failed", started_at=time.time() - 7200)
        old_ts = time.time() - (cad_jobs._FINISHED_TTL_S + 120.0)
        os.utime(d_old / "status.json", (old_ts, old_ts))
        os.utime(d_old, (old_ts, old_ts))

        d_fresh = self._write_job("job_fresh", "FRESH.dwg", state="failed", started_at=time.time())

        jobs = cad_jobs.list_jobs(self.project_id)
        returned_ids = [j["job_id"] for j in jobs]
        self.assertEqual(returned_ids, ["job_fresh"])
        self.assertFalse(d_old.exists())
        self.assertTrue(d_fresh.exists())


if __name__ == "__main__":
    unittest.main()
