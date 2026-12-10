"""views_vlm: multimodal vision view detection via ai_features.vision_json("views", ...) with local heuristic fallback."""
from pathlib import Path

import pytest

import ai_features
import views_vlm

FIX = Path(__file__).parent / "fixtures" / "plan_views" / "beeco-taxoffice-floor-plan-lone-title.pdf"
PLAN = {"floor_plan": True, "bbox_norm": [0.037, 0.037, 0.647, 0.96], "title": "FLOOR PLAN",
        "sheet_kind": "floor_plan", "p_true": 0.97, "secs": 2.4}


def _on(monkeypatch, ready=True):
    monkeypatch.setenv("OTP_VIEWS_VLM", "1")
    monkeypatch.setattr(ai_features, "vision_available", lambda: ready)


def test_off_when_env_disabled_or_signed_out(monkeypatch):
    monkeypatch.setenv("OTP_VIEWS_VLM", "0")
    assert views_vlm.fallback_view(FIX, 0) == {"status": "off"}
    assert views_vlm.settings()[2] is False

    _on(monkeypatch, ready=False)
    assert views_vlm.settings()[2] is False
    # Signed out falls back cleanly to local heuristic (never calls vision_json)
    monkeypatch.setattr(ai_features, "vision_json", lambda *a, **k: pytest.fail("called vision_json when signed out"))
    if FIX.exists():
        res = views_vlm.detect_views(FIX, 0)
        assert res["status"] == "fallback" and res["source"] == "local_heuristic"

    _on(monkeypatch, ready=True)
    assert views_vlm.settings()[2] is True


def test_judge_view_question_none():
    assert views_vlm.judge(PLAN, confidence=0.9)["status"] == "view"
    assert views_vlm.judge({**PLAN, "p_true": 0.6}, confidence=0.9)["status"] == "question"
    assert views_vlm.judge({**PLAN, "floor_plan": False}, confidence=0.9)["status"] == "none"
    assert views_vlm.judge({**PLAN, "bbox_norm": [0.01, 0.01, 0.1, 0.1]}, confidence=0.9)["status"] == "none"
    assert views_vlm.judge({**PLAN, "title": "REFLECTED CEILING PLAN"}, confidence=0.9)["status"] == "none"
    v = views_vlm.judge(PLAN, confidence=0.9, page_w=1000.0, page_h=800.0)["view"]
    assert v["kind"] == "plan" and v["bbox_norm"] == [0.037, 0.037, 0.647, 0.96]
    assert v["bbox_pt"] == [37.0, 29.6, 647.0, 768.0]
    assert v["source"] == "views_vlm"


def test_a_real_sheet_is_rendered_and_sent_to_vision_json(monkeypatch):
    if not FIX.exists():
        pytest.skip("private fixture absent")
    _on(monkeypatch, ready=True)
    sent = {}

    def fake_vision(feature, image_bytes, mime_type, prompt, **kw):
        sent.update(feature=feature, mime_type=mime_type, n=len(image_bytes), head=image_bytes[:8])
        return {
            "floor_plan": True,
            "title": "FLOOR PLAN",
            "p_true": 0.97,
            "views": [{"label": "FLOOR PLAN", "kind": "plan", "scale": "1/8\"=1'-0\"", "bbox_norm": [0.037, 0.037, 0.647, 0.96], "confidence": 0.97}],
        }

    monkeypatch.setattr(ai_features, "vision_json", fake_vision)
    monkeypatch.setenv("OTP_VIEWS_VLM_SHADOW", "0")
    out = views_vlm.fallback_view(FIX, 0)
    assert sent["feature"] == "views" and sent["mime_type"] == "image/png"
    assert sent["head"] == b"\x89PNG\r\n\x1a\n" and sent["n"] > 10000
    assert out["status"] == "view" and out["latency_s"] >= 0
    assert out["views"][0]["bbox_pt"][2] > out["views"][0]["bbox_pt"][0]


def test_shadow_mode_is_the_default_and_never_sets_a_view(monkeypatch):
    if not FIX.exists():
        pytest.skip("private fixture absent")
    _on(monkeypatch, ready=True)
    monkeypatch.delenv("OTP_VIEWS_VLM_SHADOW", raising=False)
    monkeypatch.setattr(ai_features, "vision_json", lambda *a, **k: dict(PLAN))
    out = views_vlm.fallback_view(FIX, 0)
    assert out["status"] == "question" and out["shadow"] is True and out["view"]["bbox_norm"]


def test_a_failing_service_is_a_fallback_never_an_error(monkeypatch):
    if not FIX.exists():
        pytest.skip("private fixture absent")
    _on(monkeypatch, ready=True)
    monkeypatch.setattr(ai_features, "vision_json", lambda *a, **k: (_ for _ in ()).throw(OSError("connection refused")))
    assert views_vlm.fallback_view(FIX, 0)["status"] == "unavailable"
