"""Unit tests for P0 pipeline fixes across measure, assign, engine, and ai_takeoff_api."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

import ai_takeoff_api  # noqa: E402
from procedures import assign, engine, measure  # noqa: E402


class _FakePlatform:
    def __init__(self, tool_fn=None):
        self._tool_fn = tool_fn
        self.calls: list[tuple[str, dict]] = []

    def tool(self, name, args):
        self.calls.append((name, args))
        if self._tool_fn is not None:
            return self._tool_fn(name, args)
        return {}

    def canvas(self):
        return {"conditions": [], "shapes": []}

    def refresh(self):
        pass


class _FakeSpec:
    def __init__(self, name="plumbing", label="plumbing", params=None):
        self.name = name
        self.label = label
        self.condition_trade = name
        self.measure_kind = "linear"
        self.job_wide = False
        self.needs_scale = False
        self.params = params or {}


def _make_run(spec=None, platform=None, sheets=None, scope=None, options=None):
    spec = spec or _FakeSpec()
    platform = platform or _FakePlatform()
    run = engine.Run("proj-1", spec, platform, options if options is not None else {"propose": True}, sheets or ["S1"])
    run.sheets = list(sheets or ["S1"])
    run.scope = scope if scope is not None else {}
    run.record = SimpleNamespace(
        sheet_label=lambda s: s,
        code_for_key=lambda k: None,
        get=lambda lid: None,
    )
    return run


class TestMeasureFixes(unittest.TestCase):
    def test_pipe_size_imperial_and_lost_fraction(self):
        self.assertEqual(measure.pipe_size("pipe:2"), '2"')
        self.assertEqual(measure.pipe_size("pipe:0.75"), '3/4"')
        self.assertEqual(measure.pipe_size("pipe:12"), '1/2"')
        self.assertEqual(measure.pipe_size("114"), '1-1/4"')
        self.assertEqual(measure.pipe_size("unsized"), "")
        self.assertEqual(measure.pipe_size(""), "")

    def test_pipe_size_metric_never_corrupted_by_lost_fraction(self):
        self.assertEqual(measure.pipe_size("12mm"), "12mm")
        self.assertEqual(measure.pipe_size("112mm"), "112mm")
        self.assertEqual(measure.pipe_size("112 mm"), "112mm")
        self.assertEqual(measure.pipe_size("38mm"), "38mm")
        self.assertEqual(measure.pipe_size("12", metric=True), "12mm")
        self.assertEqual(measure.pipe_size("112", metric=True), "112mm")
        self.assertEqual(measure.pipe_size("12.5", metric=True), "12.5mm")
        self.assertEqual(measure.pipe_size("38", metric=True), "38mm")

    def test_m_systems_chunks_beyond_180_and_warns_at_limit_and_unknowns(self):
        networks = [
            {"id": i, "system": "CW", "length_ft": 10.0}
            for i in range(1, 211)
        ] + [
            {"id": 300 + j, "system": "", "length_ft": 25.0}
            for j in range(12)
        ]

        measure_calls = []

        def fake_tool(name, args):
            if name == "list_systems":
                return {"networks": networks}
            if name == "measure_systems":
                measure_calls.append(len(args["picks"]))
                return {
                    "candidates": [{"network": p["id"], "candidate_id": f"c{p['id']}"} for p in args["picks"]],
                    "runs": [{"network": p["id"], "length_ft": 10.0, "system": "CW"} for p in args["picks"]],
                }
            return {}

        scope = {"cw": {"id": "cw", "label": "CW", "rows": [], "legends": []}}
        run = _make_run(platform=_FakePlatform(fake_tool), sheets=["P1"], scope=scope)
        items = measure.m_systems(run, {})

        # All 210 picks must be measured in batches of 60 (60, 60, 60, 30) - no 180 cap
        self.assertEqual(measure_calls, [60, 60, 60, 30])
        self.assertEqual(len(items), 210)
        # Unknown capped at 10 in unassigned_networks
        self.assertEqual(len(run.unassigned_networks), 10)
        # Both list_systems limit (>=200) and unknown overflow (>10) emit warnings
        notes = "\n".join(run.measure_notes)
        self.assertIn("200", notes)
        self.assertIn("12 unassigned networks", notes)

    def test_marks_warns_when_hitting_max_marks(self):
        exact_scope = {
            f"m{i}": {"id": f"m{i}", "label": f"M-{i}", "description": "", "rows": [{"id": i}], "legends": []}
            for i in range(measure.MAX_MARKS)
        }
        run_exact = _make_run(scope=exact_scope)
        got_exact = measure.marks(run_exact)
        self.assertEqual(len(got_exact), measure.MAX_MARKS)
        self.assertTrue(any(str(measure.MAX_MARKS) in n for n in run_exact.measure_notes))

        over_scope = {
            f"m{i}": {"id": f"m{i}", "label": f"M-{i}", "description": "", "rows": [{"id": i}], "legends": []}
            for i in range(measure.MAX_MARKS + 5)
        }
        run_over = _make_run(scope=over_scope)
        got_over = measure.marks(run_over)
        self.assertEqual(len(got_over), measure.MAX_MARKS)
        self.assertTrue(any("5 dropped" in n for n in run_over.measure_notes))


class TestAssignFixes(unittest.TestCase):
    def _run_with_legend(self):
        code = {"id": "code-1", "label": "FX-1"}
        legend = {"id": "lg-1", "facts": {"description": "EXIT SIGN"}}
        run = SimpleNamespace(
            record=SimpleNamespace(get=lambda lid: legend if lid == "lg-1" else None),
            code_of_legend=lambda lg: code if lg is legend else None,
            scope_legends=lambda kinds: [legend],
        )
        return run

    def test_r_symbol_propagates_and_clamps_score_legend_id_path(self):
        run = self._run_with_legend()
        res = assign.r_symbol(run, {"legend_id": "lg-1", "score": 0.73})
        self.assertEqual(res["confidence"], 0.73)

        self.assertEqual(assign.r_symbol(run, {"legend_id": "lg-1", "score": 1.4})["confidence"], 1.0)
        self.assertEqual(assign.r_symbol(run, {"legend_id": "lg-1", "score": -0.2})["confidence"], 0.0)
        self.assertEqual(assign.r_symbol(run, {"legend_id": "lg-1", "score": 0.0})["confidence"], 0.0)
        self.assertEqual(assign.r_symbol(run, {"legend_id": "lg-1"})["confidence"], 0.95)
        self.assertEqual(assign.r_symbol(run, {"legend_id": "lg-1", "score": True})["confidence"], 0.95)

    def test_r_symbol_propagates_and_clamps_score_description_path(self):
        run = self._run_with_legend()
        res = assign.r_symbol(run, {"condition_tag": "EXIT SIGN", "score": 0.61})
        self.assertEqual(res["confidence"], 0.61)
        self.assertEqual(assign.r_symbol(run, {"condition_tag": "EXIT SIGN"})["confidence"], 0.9)
        self.assertEqual(assign.r_symbol(run, {"condition_tag": "EXIT SIGN", "score": 2.5})["confidence"], 1.0)


class TestEngineStep8Fixes(unittest.TestCase):
    def _decision(self, i: int) -> dict:
        return {
            "item": f"it-{i}",
            "sheet_id": "S1",
            "title": f"Decision {i}",
            "why": "ambiguous",
            "options": [{"label": "A"}, {"label": "B"}],
        }

    def test_max_decisions_cap_warns_in_measure_notes(self):
        run = _make_run(options={"propose": True, "max_decisions": 2})
        run.decisions = [self._decision(i) for i in range(5)]
        engine.do_propose(run, {"lines": []})

        self.assertEqual(run.proposed["decisions"], 2)
        self.assertTrue(any("3 decision(s) not raised" in n for n in run.measure_notes))
        self.assertEqual(run.steps[-1]["status"], "done")

    def test_step8_write_failures_record_errors_and_mark_partial(self):
        for failing_tool in ("propose_takeoff", "propose_candidates", "revise_proposal", "raise_decision"):
            with self.subTest(failing_tool=failing_tool):
                def fake_tool(name, args, _ft=failing_tool):
                    if name == _ft:
                        raise RuntimeError(f"{name} boom")
                    return {"input_shape_ids": ["s-new"], "proposed": 1, "question": {"id": "q-1"}}

                run = _make_run(platform=_FakePlatform(fake_tool))
                run.items = [
                    {
                        "id": "i1",
                        "sheet_id": "S1",
                        "kind": "linear",
                        "verts": [[0, 0], [1, 0]],
                        "assignment": {"status": "booked", "condition_id": "c1", "code": "W1"},
                    },
                    {
                        "id": "i2",
                        "sheet_id": "S1",
                        "kind": "linear",
                        "candidate_id": "cand-1",
                        "verts": [],
                        "assignment": {"status": "booked", "condition_id": "c1", "code": "W1"},
                    },
                    {
                        "id": "i3",
                        "sheet_id": "S1",
                        "kind": "linear",
                        "shape_id": "sh-rev",
                        "condition_id": "c-old",
                        "reviewed": False,
                        "verts": [[0, 0], [1, 1]],
                        "assignment": {"status": "booked", "condition_id": "c1", "code": "W1"},
                    },
                ]
                run.decisions = [self._decision(1)]
                engine.do_propose(run, {"lines": []})

                self.assertEqual(run.steps[-1]["status"], "partial")
                self.assertTrue(any(e.get("step") == failing_tool for e in run.errors))

    def test_step8_benign_duplicate_candidates_stays_done(self):
        def fake_tool(name, args):
            if name == "propose_candidates":
                raise RuntimeError("proposed: does not satisfy minimum of 1")
            return {}

        run = _make_run(platform=_FakePlatform(fake_tool))
        run.items = [
            {
                "id": "i2",
                "sheet_id": "S1",
                "kind": "linear",
                "candidate_id": "cand-1",
                "verts": [],
                "assignment": {"status": "booked", "condition_id": "c1", "code": "W1"},
            }
        ]
        engine.do_propose(run, {"lines": []})
        self.assertEqual(run.steps[-1]["status"], "done")
        self.assertEqual(run.errors, [])


class TestAiTakeoffApiFixes(unittest.TestCase):
    def test_shape_qty_preserves_zero_values(self):
        self.assertEqual(
            ai_takeoff_api._shape_qty({"measure_role": "linear", "computed": {"length_lf": 0.0, "perimeter_lf": 195.0}}),
            ("LF", 0.0),
        )
        self.assertEqual(
            ai_takeoff_api._shape_qty({"measure_role": "linear", "computed": {"perimeter_lf": 195.0}}),
            ("LF", 195.0),
        )
        self.assertEqual(
            ai_takeoff_api._shape_qty({"measure_role": "area", "computed": {"area_sf": 0.0, "sf": 42.0}}),
            ("SF", 0.0),
        )
        self.assertEqual(
            ai_takeoff_api._shape_qty({"measure_role": "deduct", "computed": {"area_sf": 0.0, "sf": 10.0}}),
            ("SF", 0.0),
        )
        self.assertEqual(
            ai_takeoff_api._shape_qty({"measure_role": "count", "computed": {"count": 0}}),
            ("EA", 0.0),
        )

    def test_preview_returns_error_field_when_build_scope_raises(self):
        fake_spec = _FakeSpec(name="flooring", label="flooring")
        fake_rec = SimpleNamespace(
            ready=True,
            sheet=lambda k: {"key": k},
            sheet_label=lambda k: k,
        )
        with (
            patch.object(ai_takeoff_api, "_project", return_value=None),
            patch.object(ai_takeoff_api, "_record", return_value=fake_rec),
            patch("procedures.trades.resolve", return_value=fake_spec),
            patch("procedures.engine.build_scope", side_effect=RuntimeError("corrupt schedule")),
        ):
            out = ai_takeoff_api.preview("proj-1", None, trade="flooring", sheets="A1", _=None)
        self.assertEqual(out["code_count"], 0)
        self.assertEqual(out["error"], "corrupt schedule")

    def test_preview_omits_error_field_on_success(self):
        fake_spec = _FakeSpec(name="flooring", label="flooring")
        fake_rec = SimpleNamespace(
            ready=True,
            sheet=lambda k: {"key": k},
            sheet_label=lambda k: k,
        )
        with (
            patch.object(ai_takeoff_api, "_project", return_value=None),
            patch.object(ai_takeoff_api, "_record", return_value=fake_rec),
            patch("procedures.trades.resolve", return_value=fake_spec),
            patch("procedures.engine.build_scope", return_value=None),
        ):
            out = ai_takeoff_api.preview("proj-1", None, trade="flooring", sheets="A1", _=None)
        self.assertNotIn("error", out)


if __name__ == "__main__":
    unittest.main()
