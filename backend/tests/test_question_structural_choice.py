"""Unit tests for the automatic structural-discrepancy answer hook in questions_api."""
from __future__ import annotations

import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import questions_api


def _structural_question(carried: str = "A") -> SimpleNamespace:
    return SimpleNamespace(
        id="q-bp1-discrepancy",
        carried=carried,
        relates_to={
            "kind": "structural_discrepancy",
            "element_type": "bored_pile",
            "code": "BP1",
            "option_specs": {
                "A": {"diameter_mm": 600, "depth_m": 12.0},
                "B": {"diameter_mm": 750, "depth_m": 15.0},
            },
        },
    )


def _mock_rebar_module(return_value=None, side_effect=None):
    mock_fn = MagicMock(return_value=return_value, side_effect=side_effect)
    fake_mod = types.ModuleType("rebar_details")
    fake_mod.apply_structural_discrepancy_choice = mock_fn
    return fake_mod, mock_fn


class TestQuestionStructuralChoice(unittest.TestCase):
    def test_answer_choice_a_applies_structural_spec(self):
        expected = {"applied": True, "choice": "A", "code": "BP1", "type": "bored_pile"}
        fake_mod, mock_apply = _mock_rebar_module(return_value=expected)
        q = _structural_question(carried="A")

        with patch.dict(sys.modules, {"rebar_details": fake_mod}):
            result = questions_api._apply_question_side_effects("proj-123", q, "A")

        self.assertEqual(result, expected)
        mock_apply.assert_called_once_with("proj-123", q.relates_to, "A")

    def test_answer_choice_b_applies_structural_spec(self):
        expected = {"applied": True, "choice": "B", "code": "BP1", "type": "bored_pile"}
        fake_mod, mock_apply = _mock_rebar_module(return_value=expected)
        q = _structural_question(carried="A")

        with patch.dict(sys.modules, {"rebar_details": fake_mod}):
            result = questions_api._apply_question_side_effects("proj-123", q, "b")

        self.assertEqual(result, expected)
        mock_apply.assert_called_once_with("proj-123", q.relates_to, "B")

    def test_reopen_empty_choice_falls_back_to_carried(self):
        expected = {"applied": True, "choice": "A", "code": "BP1", "type": "bored_pile"}
        fake_mod, mock_apply = _mock_rebar_module(return_value=expected)
        q = _structural_question(carried="A")

        with patch.dict(sys.modules, {"rebar_details": fake_mod}):
            result = questions_api._apply_question_side_effects("proj-123", q, "")

        self.assertEqual(result, expected)
        mock_apply.assert_called_once_with("proj-123", q.relates_to, "A")

    def test_note_only_save_is_noop(self):
        fake_mod, mock_apply = _mock_rebar_module(return_value={"applied": True})
        q = _structural_question(carried="A")

        with patch.dict(sys.modules, {"rebar_details": fake_mod}):
            result = questions_api._apply_question_side_effects("proj-123", q, None)

        self.assertIsNone(result)
        mock_apply.assert_not_called()

    def test_non_structural_question_is_untouched(self):
        fake_mod, mock_apply = _mock_rebar_module(return_value={"applied": True})
        q = SimpleNamespace(id="q-floor", carried="A", relates_to={})

        with patch.dict(sys.modules, {"rebar_details": fake_mod}):
            result = questions_api._apply_question_side_effects("proj-123", q, "A")

        self.assertIsNone(result)
        mock_apply.assert_not_called()

    def test_exception_in_rebar_details_is_logged_and_swallowed(self):
        fake_mod, mock_apply = _mock_rebar_module(
            side_effect=RuntimeError("structural_rebar.json missing")
        )
        q = _structural_question(carried="A")

        with patch.dict(sys.modules, {"rebar_details": fake_mod}):
            with self.assertLogs("spline.questions_api", level="WARNING") as cm:
                result = questions_api._apply_question_side_effects("proj-123", q, "B")

        self.assertIsNone(result)
        mock_apply.assert_called_once_with("proj-123", q.relates_to, "B")
        self.assertTrue(
            any("Failed to apply structural discrepancy choice" in msg for msg in cm.output)
        )

    def test_answer_question_includes_structural_applied_in_response(self):
        expected = {"applied": True, "choice": "B", "code": "BP1", "type": "bored_pile"}
        fake_mod, mock_apply = _mock_rebar_module(return_value=expected)
        q = _structural_question(carried="A")
        q.options = [SimpleNamespace(key="A"), SimpleNamespace(key="B")]
        fake_model = SimpleNamespace(questions=[q])

        fake_pipeline = MagicMock()
        fake_pipeline.record_and_project.return_value = fake_model

        with (
            patch.dict(sys.modules, {"rebar_details": fake_mod}),
            patch("questions_api.project_write_lock"),
            patch("questions_api.current_user", return_value={"name": "Estimator", "role": "user"}),
            patch("questions_api._model_or_bootstrap", return_value=fake_model),
            patch("questions_api.model_base_rev", return_value=None),
            patch("questions_api._payload", return_value={"rev": 2, "questions": [{"id": q.id}]}),
            patch("modules.estimator_guide.pipeline.record_and_project", fake_pipeline.record_and_project),
        ):
            body = questions_api.AnswerBody(choice="B")
            out = questions_api.answer_question("proj-123", q.id, body, request=MagicMock())

        self.assertEqual(out.get("structural_applied"), expected)
        mock_apply.assert_called_once_with("proj-123", q.relates_to, "B")

    def test_roundtrip_ledger_projection_answer_b_then_a_replaces_bp1_and_mp1(self):
        """End-to-end: build_pile_discrepancy_question -> ledger projection (dict[str, list[str]]) -> answer_question."""
        import tempfile
        from pathlib import Path
        import rebar_details
        import store

        option_a = {
            "code": "BP1",
            "type": "bored_pile",
            "name": "STRAUS PILE Ø400 (L=18m)",
            "diameter_mm": 400.0,
            "pile_length_m": 18.0,
            "pile_count": 82,
            "main_bars": {"count": 10, "dia_mm": 13.0},
            "stirrups": {
                "dia_mm": 10.0,
                "spacing_confine_mm": 150.0,
                "spacing_mid_mm": 200.0,
                "legs": 1,
                "is_spiral": True,
            },
            "source_sheet": "STR-01-03",
        }
        option_b = {
            "code": "MP1",
            "type": "driven_pile",
            "name": "Mini Pile MP 250x250 mm (L=12m)",
            "width_mm": 250.0,
            "depth_mm": 250.0,
            "pile_length_m": 12.0,
            "pile_count": 82,
            "source_sheet": "STR-01-01",
        }
        payload = rebar_details.build_pile_discrepancy_question(
            option_a,
            option_b,
            citations_a=[{"ref": "STR-01-03", "sheet_label": "STR-01-03", "text": "STRAUS PILE Ø400 L=18m"}],
            citations_b=[{"ref": "STR-01-01", "sheet_label": "STR-01-01", "text": "MINI PILE 250x250 L=12m"}],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            proj_dir = Path(tmpdir) / "projects"
            proj_dir.mkdir(parents=True, exist_ok=True)
            with patch.object(store, "PROJECTS_DIR", proj_dir):
                proj_id = store.create_project("Pile Roundtrip Test", "", "", "")["id"]
                rebar_details.save_rebar_details(
                    proj_id,
                    rebar_details.DEFAULT_SETTINGS,
                    [{"code": "K1", "type": "column", "width_mm": 400, "depth_mm": 400, "main_bars": "12D16"}],
                )
                sync_res = rebar_details.sync_pile_discrepancy_question(proj_id, payload)
                qid = sync_res["question_id"]
                self.assertEqual([m["code"] for m in rebar_details.load_raw(proj_id)["members"]], ["K1", "BP1"])

                with (
                    patch("questions_api.current_user", return_value={"name": "Estimator", "role": "estimator"}),
                    patch("questions_api.model_base_rev", return_value=None),
                ):
                    # Answer B -> projected dict[str, list[str]] relates_to must unwrap & switch BP1 -> MP1
                    out_b = questions_api.answer_question(
                        proj_id, qid, questions_api.AnswerBody(choice="B"), request=MagicMock()
                    )
                    self.assertEqual(
                        out_b.get("structural_applied"),
                        {"applied": True, "choice": "B", "code": "MP1", "type": "driven_pile"},
                    )
                    self.assertEqual([m["code"] for m in rebar_details.load_raw(proj_id)["members"]], ["K1", "MP1"])

                    # Answer A -> switches back MP1 -> BP1
                    out_a = questions_api.answer_question(
                        proj_id, qid, questions_api.AnswerBody(choice="A"), request=MagicMock()
                    )
                    self.assertEqual(
                        out_a.get("structural_applied"),
                        {"applied": True, "choice": "A", "code": "BP1", "type": "bored_pile"},
                    )
                    self.assertEqual([m["code"] for m in rebar_details.load_raw(proj_id)["members"]], ["K1", "BP1"])


if __name__ == "__main__":
    unittest.main()
