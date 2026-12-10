"""Recorded price-list reader answers (fixtures/price_list_answers/<sha256>.json) stand in for the vision
reader during offline tests. A document with no recording raises Unreachable, so the import falls back to on-device
OCR (os_ocr.py)."""
import hashlib
import json
from pathlib import Path

ANSWERS = Path(__file__).parent / "fixtures" / "price_list_answers"


def replay(monkeypatch, asked=None):
    import price_list_reader

    def read(data, suffix, max_pages):
        sha = hashlib.sha256(data).hexdigest()
        if asked is not None:
            asked.append(sha)
        path = ANSWERS / f"{sha}.json"
        if not path.is_file():
            raise price_list_reader.Unreachable("no recorded answer")
        return {**json.loads(path.read_text()), "reader": "claude_gemini_vision"}

    monkeypatch.setattr(price_list_reader, "read", read)
