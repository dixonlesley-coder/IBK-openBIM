"""Unified tests for all 5 multimodal vision adapters backed by ai_features.vision_json (Claude / Gemini):
1. views_vlm ("views")
2. price_list_reader ("price_list")
3. door_detect ("doors")
4. plan_models ("windows" & "walls")
5. floor_model ("rooms")
"""
from __future__ import annotations

import io
import json
import time
from pathlib import Path

import pytest
from PIL import Image

import ai_features
import door_detect
import floor_model
import pdf_fixtures as fitz
import plan_models
import price_list_reader
import views_vlm


def _png_bytes(w=800, h=600) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, format="PNG")
    return buf.getvalue()


def _pdf_path(tmp_path: Path, name: str = "plan.pdf", text: str = "FLOOR PLAN 101") -> Path:
    doc = fitz.Document()
    p = doc.new_page(width=1224, height=792)
    p.draw_rect((100, 100, 1000, 650), width=2)
    p.insert_text((140, 140), text, fontsize=14)
    out = tmp_path / name
    doc.save(out)
    return out


def test_all_five_vision_adapters_dispatch_to_ai_features_vision_json(tmp_path, monkeypatch):
    seen: list[tuple[str, str, int]] = []
    monkeypatch.delenv("OTP_DOOR_DETECT", raising=False)
    monkeypatch.delenv("OTP_FLOOR_MODEL", raising=False)
    monkeypatch.setenv("OTP_VIEWS_VLM", "1")
    monkeypatch.setenv("OTP_VIEWS_VLM_SHADOW", "0")
    monkeypatch.setattr(ai_features, "vision_available", lambda: True)
    monkeypatch.setitem(floor_model._AVAILABLE, "ok", None)
    monkeypatch.setitem(floor_model._AVAILABLE, "until", 0.0)
    monkeypatch.setitem(floor_model._ABSENT, "until", 0.0)

    def fake_vision(feature: str, image_bytes: bytes, mime_type: str, prompt: str, **kw):
        seen.append((feature, mime_type, len(image_bytes)))
        if feature == "views":
            return {
                "floor_plan": True,
                "title": "FLOOR PLAN",
                "p_true": 0.96,
                "views": [{"label": "FLOOR PLAN", "kind": "plan", "scale": "1/8\"=1'-0\"", "bbox_norm": [0.05, 0.05, 0.85, 0.9], "confidence": 0.96}],
            }
        if feature == "price_list":
            return {"items": [{"sku": "SKU-1", "description": "Vinyl Plank", "unit": "SF", "unit_price": 3.25}]}
        if feature == "doors":
            return {"doors": [{"x_norm": 0.2, "y_norm": 0.3, "w_norm": 0.06, "h_norm": 0.08, "swing": "single_swing", "tag": "101", "confidence": 0.91}]}
        if feature == "windows":
            return {"windows": [{"bbox_norm": [0.1, 0.2, 0.2, 0.23], "kind": "window", "confidence": 0.9}]}
        if feature == "walls":
            return {"walls": [{"points_norm": [[0.1, 0.2], [0.5, 0.2]], "kind": "interior", "confidence": 0.88}]}
        if feature == "rooms":
            return {"rooms": [{"name": "Office", "label": "101", "polygon_norm": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]], "confidence": 0.95}]}
        raise AssertionError(f"unexpected feature {feature}")

    monkeypatch.setattr(ai_features, "vision_json", fake_vision)
    pdf = _pdf_path(tmp_path)
    png = _png_bytes()

    # 1. views_vlm
    v_out = views_vlm.fallback_view(pdf, 0)
    assert v_out["status"] == "view" and len(v_out["views"]) == 1

    # 2. price_list_reader (rendered PNG/PDF)
    scan_pdf = Path(__file__).parent / "fixtures" / "cost_imports" / "tile_quote_scanned.pdf"
    p_out = price_list_reader.read(scan_pdf.read_bytes(), ".pdf", 60)
    assert p_out["reader"] == "claude_gemini_vision" and p_out["items"][0]["sku"] == "SKU-1"

    # 3. door_detect
    d_out = door_detect.predict(png, 20.0)
    assert len(d_out["boxes"]) == 1 and d_out["boxes"][0][4] == pytest.approx(0.91)

    # 4. plan_models (windows + walls)
    plan_models.forget_status()
    w_out = plan_models.predict("windows", png, 20.0)
    assert len(w_out["windows"]) == 1
    wl_out = plan_models.predict("walls", png, 24.0)
    assert len(wl_out["walls"]) == 1

    # 5. floor_model
    job = floor_model.start(pdf, 0, 9.0)
    deadline = time.time() + 5
    while time.time() < deadline:
        st = floor_model.status(job["id"])
        if st["status"] in ("done", "failed"):
            break
        time.sleep(0.02)
    assert st["status"] == "done" and len(st["rooms"]["features"]) == 1
    assert floor_model.click(job["id"], 0.3, 0.3)["source"] == "room"

    assert [f for f, _, _ in seen] == ["views", "price_list", "doors", "windows", "walls", "rooms"]
    assert all(mime == "image/png" and n > 0 for _, mime, n in seen)


def test_all_five_vision_adapters_respect_signed_out_state(tmp_path, monkeypatch):
    monkeypatch.delenv("OTP_DOOR_DETECT", raising=False)
    monkeypatch.delenv("OTP_FLOOR_MODEL", raising=False)
    monkeypatch.setenv("OTP_VIEWS_VLM", "1")
    monkeypatch.setattr(ai_features, "vision_available", lambda: False)
    monkeypatch.setattr(ai_features, "vision_json", lambda *a, **k: pytest.fail("vision_json called while signed out"))
    plan_models.forget_status()

    pdf = _pdf_path(tmp_path)
    # 1. views_vlm falls back cleanly to local heuristic
    assert views_vlm.detect_views(pdf, 0)["source"] == "local_heuristic"
    # 2. price_list_reader raises Unreachable (costbook_imports falls back to local OCR)
    with pytest.raises(price_list_reader.Unreachable):
        price_list_reader.read(b"%PDF-1.4\n", ".pdf", 60)
    # 3. door_detect reports off
    assert door_detect.mode() == "off"
    # 4. plan_models reports signed_out
    st = plan_models.status("windows")
    assert st["available"] is False and st["reason"] == "signed_out"
    # 5. floor_model reports off
    assert floor_model.mode() == "off"
