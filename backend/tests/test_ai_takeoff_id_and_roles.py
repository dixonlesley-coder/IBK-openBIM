"""Unit tests for AI takeoff role guard, Indonesian sheet classification/scope, and ELV sheet_no filter."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import ai_takeoff_api
import local_plan_indexer
from procedures.engine import sheet_ok
from procedures.trades import REGISTRY
from project_record import sheets as pr_sheets


def _fake_sheet(sheet_no: str, title: str) -> dict:
    parsed = pr_sheets.parse_number(sheet_no)
    num_type = parsed.get("sheet_type", "")
    disc = parsed.get("discipline", "architectural")
    return {
        "key": f"arch.pdf#{sheet_no}",
        "facts": {
            "number": sheet_no,
            "discipline": disc,
            "sheet_type": pr_sheets.sheet_type(num_type, title),
            "title": title,
            "view_titles": [title],
            "levels": pr_sheets.levels(title),
        },
    }


class AiTakeoffRolesTests(unittest.TestCase):
    def test_admin_allowed_and_readonly_owner_blocked_in_roles(self):
        for role in ("admin", "precon_manager", "estimator", "lead"):
            self.assertIn(role, ai_takeoff_api.ROLES)
        for blocked in ("owner", "viewer", "read_only", "guest", ""):
            self.assertNotIn(blocked, ai_takeoff_api.ROLES)

    def test_mcp_personal_agent_token_uses_person_role_and_acting_name(self):
        from unittest.mock import MagicMock, patch
        from fastapi import HTTPException
        req = MagicMock()
        with patch("project_access.can_access", return_value=True), \
             patch("store.is_safe_id", return_value=True), \
             patch("store.get_project", return_value={"id": "p1"}):
            # Allowed: MCP personal agent acting for precon_manager
            mcp_mgr = {"name": "AI Assistant", "role": "agent", "on_behalf_of": "Local estimator", "person_role": "precon_manager"}
            with patch.object(ai_takeoff_api, "current_user", return_value=mcp_mgr):
                u = ai_takeoff_api._project("p1", req, write=True)
                self.assertEqual(ai_takeoff_api.acting_name(u), "Local estimator")
            # Blocked: MCP personal agent acting for read-only owner
            mcp_owner = {"name": "AI Assistant", "role": "agent", "on_behalf_of": "Boss", "person_role": "owner"}
            with patch.object(ai_takeoff_api, "current_user", return_value=mcp_owner):
                with self.assertRaises(HTTPException) as ctx:
                    ai_takeoff_api._project("p1", req, write=True)
                self.assertEqual(ctx.exception.status_code, 403)
                self.assertIn("read-only", ctx.exception.detail["message"].lower())
            # Blocked: MCP personal agent acting for viewer
            mcp_viewer = {"name": "AI Assistant", "role": "agent", "on_behalf_of": "Guest", "person_role": "viewer"}
            with patch.object(ai_takeoff_api, "current_user", return_value=mcp_viewer):
                with self.assertRaises(HTTPException) as ctx:
                    ai_takeoff_api._project("p1", req, write=True)
                self.assertEqual(ctx.exception.status_code, 403)
                self.assertIn("estimator's seat", ctx.exception.detail["message"].lower())


class IndonesianSheetClassificationTests(unittest.TestCase):
    def test_sheet_type_and_levels(self):
        cases = [
            ("A2-001", "LANTAI LOWER GROUND (LG)", "plans", ["B1"]),
            ("A2-002", "DENAH LANTAI 1", "plans", ["L1"]),
            ("A5-002", "DENAH FINISHING LANTAI, LANTAI 1", "plans", ["L1"]),
            ("A6-002", "DENAH FINISHING DINDING, LT-1", "plans", ["L1"]),
            ("A8-002", "DENAH PENEMPATAN KUSEN LT-1", "plans", ["L1"]),
            ("A2-006", "DENAH RENCANA ATAP", "plans", ["ROOF"]),
            ("A9-002", "DENAH PLAFOND TOILET SISWA TIPE-1", "plans", []),
        ]
        for sno, title, exp_type, exp_levels in cases:
            with self.subTest(sno=sno, title=title):
                sh = _fake_sheet(sno, title)
                self.assertEqual(sh["facts"]["sheet_type"], exp_type)
                self.assertEqual(sh["facts"]["levels"], exp_levels)
        self.assertTrue(pr_sheets.is_ceiling_plan("DENAH PLAFOND TOILET SISWA TIPE-1"))

    def test_trade_sheet_ok_matches_indonesian_plans(self):
        lg = _fake_sheet("A2-001", "LANTAI LOWER GROUND (LG)")
        l1 = _fake_sheet("A2-002", "DENAH LANTAI 1")
        fin_fl = _fake_sheet("A5-002", "DENAH FINISHING LANTAI, LANTAI 1")
        fin_wl = _fake_sheet("A6-002", "DENAH FINISHING DINDING, LT-1")
        kusen = _fake_sheet("A8-002", "DENAH PENEMPATAN KUSEN LT-1")
        roof = _fake_sheet("A2-006", "DENAH RENCANA ATAP")
        ceil = _fake_sheet("A9-002", "DENAH PLAFOND TOILET SISWA TIPE-1")
        site = _fake_sheet("A1-001", "SITE PLAN 1")
        furn = _fake_sheet("A2-008", "DENAH FURNITURE LANTAI 1")
        sect = _fake_sheet("A4-002", "POTONGAN 2-2")

        self.assertTrue(sheet_ok(REGISTRY["floors"], l1)[0])
        self.assertTrue(sheet_ok(REGISTRY["floors"], lg)[0])
        self.assertTrue(sheet_ok(REGISTRY["floors"], fin_fl)[0])
        self.assertFalse(sheet_ok(REGISTRY["floors"], site)[0])
        self.assertFalse(sheet_ok(REGISTRY["floors"], furn)[0])
        self.assertFalse(sheet_ok(REGISTRY["floors"], sect)[0])

        self.assertTrue(sheet_ok(REGISTRY["paint"], fin_wl)[0])
        self.assertTrue(sheet_ok(REGISTRY["walls"], fin_wl)[0])
        self.assertTrue(sheet_ok(REGISTRY["framing"], l1)[0])
        self.assertTrue(sheet_ok(REGISTRY["framing"], fin_wl)[0])

        self.assertTrue(sheet_ok(REGISTRY["doors_windows"], l1)[0])
        self.assertTrue(sheet_ok(REGISTRY["doors_windows"], kusen)[0])
        self.assertFalse(sheet_ok(REGISTRY["doors_windows"], site)[0])
        self.assertFalse(sheet_ok(REGISTRY["doors_windows"], furn)[0])

        self.assertTrue(sheet_ok(REGISTRY["glazing"], kusen)[0])
        self.assertTrue(sheet_ok(REGISTRY["roofing"], roof)[0])
        self.assertTrue(sheet_ok(REGISTRY["ceilings"], ceil)[0])
        self.assertTrue(sheet_ok(REGISTRY["masonry"], l1)[0])


class VisionSheetNoFilterTests(unittest.TestCase):
    def test_rejects_elevation_callouts_keeps_real_sheet_numbers(self):
        for bad in ("ELV-0.41", "ELV-2.740", "ELV-4.400", "EL+3.50", "FFL+0.00", "SFL-1.20"):
            with self.subTest(bad=bad):
                self.assertIsNone(local_plan_indexer._valid_vision_sheet_no(bad))
        for good in ("A2-001", "STR-01-09", "EL-101", "ELV-01", "A5-002"):
            with self.subTest(good=good):
                self.assertEqual(local_plan_indexer._valid_vision_sheet_no(good), good)


if __name__ == "__main__":
    unittest.main(verbosity=2)
