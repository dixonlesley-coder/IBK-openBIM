"""Price-list reader tests: scanned PDFs/photos use ai_features.vision_json("price_list", ...);
signed out falls back to local on-device reading (costbook_imports); digital PDFs never call AI vision."""
import hashlib
import json
from pathlib import Path

import pytest

import ai_features
import costbook
import costbook_imports
import price_list_reader

FIX = Path(__file__).parent / "fixtures" / "cost_imports"
ANSWERS = Path(__file__).parent / "fixtures" / "price_list_answers"
SCAN = (FIX / "tile_quote_scanned.pdf").read_bytes()


def _answer():
    return json.loads((ANSWERS / f"{hashlib.sha256(SCAN).hexdigest()}.json").read_text())


def _vision_items():
    return {
        "items": [
            {"sku": "RT-P-0636", "description": "Porcelain wall tile 6x36", "unit": "SF", "unit_price": 4.85, "manufacturer": "Royal Tile", "category": "Tile"},
            {"sku": "RT-MEM-200", "description": "Uncoupling membrane 200 SF roll", "unit": "ROLL", "unit_price": 1460.0, "manufacturer": "Royal Tile", "category": "Prep"},
        ]
    }


def test_a_scan_is_read_by_ai_vision_and_cached(monkeypatch):
    calls = []
    monkeypatch.setattr(ai_features, "vision_available", lambda: True)

    def fake_vision(feature, img_bytes, mime_type, prompt, **kw):
        calls.append((feature, mime_type, len(img_bytes)))
        return _vision_items()

    monkeypatch.setattr(ai_features, "vision_json", fake_vision)
    preview = costbook.preview("items", SCAN, "quote.pdf")
    preview = costbook.preview("items", SCAN, "quote.pdf", mapping=preview["suggested_mapping"])
    assert len(calls) == 1 and calls[0][0] == "price_list" and calls[0][1] == "image/png"
    got = {c["after"]["code"]: c["after"] for c in preview["diff"]}
    assert got["RT-P-0636"]["name"] == "Porcelain wall tile 6x36"
    assert got["RT-MEM-200"]["unit_cost"] == 1460.0
    assert not any("offline" in w.lower() for w in preview["warnings"])


def test_price_list_reader_returns_tables_lines_and_items(monkeypatch):
    monkeypatch.setattr(ai_features, "vision_available", lambda: True)
    monkeypatch.setattr(ai_features, "vision_json", lambda *a, **k: _vision_items())
    read = price_list_reader.read(SCAN, ".pdf", 60)
    assert read["reader"] == "claude_gemini_vision"
    assert read["ocr_pages"] == 1
    assert len(read["items"]) == 2
    assert read["tables"] and len(read["tables"][0]["rows"]) == 3
    assert read["lines"]


def test_when_vision_unavailable_falls_back_to_local_ocr_and_warns(monkeypatch):
    monkeypatch.setattr(ai_features, "vision_available", lambda: False)
    offline = []
    real = costbook_imports._price_document
    monkeypatch.setattr(
        costbook_imports,
        "_price_document",
        lambda data, suffix, mode: offline.append(mode) or (
            {"pages": 1, "text_pages": 0, "ocr_pages": 1, "tables": [], "lines": _answer()["lines"]}
            if mode == "os-ocr"
            else real(data, suffix, mode)
        ),
    )
    read = costbook_imports.document_read(SCAN, ".pdf")
    assert offline == ["text", "os-ocr"] and read["offline"] is True
    table = costbook_imports._document(SCAN, ".pdf", None, 1000)
    assert table.warnings[0] == costbook_imports.OFFLINE_NOTE


def test_signed_out_never_calls_vision_json(monkeypatch):
    monkeypatch.setattr(ai_features, "vision_available", lambda: False)
    monkeypatch.setattr(ai_features, "vision_json", lambda *a, **k: pytest.fail("called vision_json signed out"))
    with pytest.raises(price_list_reader.Unreachable, match="not signed in"):
        price_list_reader.read(SCAN, ".pdf", 60)


def test_a_digital_pdf_never_calls_vision_reader(monkeypatch):
    monkeypatch.setattr(price_list_reader, "read", lambda *a, **k: pytest.fail("sent a digital PDF to vision reader"))
    read = costbook_imports.document_read((FIX / "pricelist_typed.pdf").read_bytes(), ".pdf")
    assert read["text_pages"] == 1 and not read.get("needs_ocr") and read["lines"]


def test_the_free_reading_path_holds_none_of_the_indexers_reading_code():
    root = Path(__file__).resolve().parents[1]
    for name in ("price_documents.py", "os_ocr.py", "price_list_reader.py"):
        text = (root / name).read_text()
        for banned in ("vectorgrid", "ocr_text", "document_tables", "rastergrid", "rapidocr", "ocr_runtime", "celltext"):
            assert f"import {banned}" not in text and f".{banned} import" not in text and f"sidecar.{banned}" not in text, (name, banned)
