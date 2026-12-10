"""Tests for default AI Vision plan indexing and multilingual (Indonesian/SHX) schedule extraction."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pdf_fixtures as fitz
import pytest

import ai_features
import local_plan_indexer as lpi
from project_record import classify
from reading import sheet_set, text_tables


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build_vector_only_sheet_pdf(path: Path) -> Path:
    """Create a 1-page PDF with ONLY drawn vector lines (zero PDF text objects), simulating AutoCAD SHX stroked fonts."""
    doc = fitz.open()
    page = doc.new_page(width=1190, height=842)  # A3 landscape
    # Draw table grid lines with zero text layer
    page.draw_rect((40, 40, 1020, 780), width=1.0)
    for y in range(80, 760, 24):
        page.draw_line((40, y), (1020, y), width=0.5)
    for x in (90, 220, 760, 880):
        page.draw_line((x, 40), (x, 780), width=0.5)
    doc.save(path)
    return path


def _build_indonesian_shx_text_pdf(path: Path) -> Path:
    """Create a 1-page PDF with spaced AutoCAD SHX lettering and an Indonesian DAFTAR GAMBAR STRUKTUR table."""
    doc = fitz.open()
    page = doc.new_page(width=1190, height=842)
    page.insert_text((360, 72), "D A F T A R   G A M B A R   S T R U K T U R", fontsize=14)
    rows = [
        ("NO.", "NO.GAMBAR", "JUDUL GAMBAR", "SKALA", "KETERANGAN"),
        ("1.", "S-00", "DAFTAR GAMBAR STRUKTUR", "NTS", ""),
        ("2.", "S-TY-01", "TYPICAL STRUKTUR DETAIL - 1", "NTS", ""),
        ("3.", "S-01", "DENAH PONDASI & TIE BEAM", "1:100", ""),
        ("4.", "S-02", "DENAH KOLOM & BALOK LT. 1", "1:100", ""),
    ]
    xs = [60, 140, 280, 760, 860]
    y0 = 110
    for r_idx, row in enumerate(rows):
        y = y0 + r_idx * 24
        for c_idx, val in enumerate(row):
            if val:
                page.insert_text((xs[c_idx], y), val, fontsize=10)
    page.insert_text((1040, 780), "S-00", fontsize=16)
    doc.save(path)
    return path


def test_ai_vision_is_default_when_vision_available_and_indexes_vector_shx_schedule(tmp_path, monkeypatch):
    """When signed in (vision_available=True), index_drawings_locally defaults to AI Vision and extracts schedules from vector-only SHX sheets."""
    project_dir = tmp_path / "proj_vision"
    (project_dir / "source").mkdir(parents=True)
    pdf_path = _build_vector_only_sheet_pdf(project_dir / "source" / "struktur.pdf")
    sha = _sha256(pdf_path)

    calls: list[dict] = []

    def fake_vision_json(feature, image_bytes, mime_type, prompt, **kwargs):
        calls.append({"feature": feature, "bytes": len(image_bytes), "mime_type": mime_type})
        return {
            "sheet_no": "S-00",
            "sheet_title": "DAFTAR GAMBAR STRUKTUR",
            "scale": "NTS",
            "tables": [
                {
                    "title": "DAFTAR GAMBAR STRUKTUR",
                    "kind": "drawing-index",
                    "bbox": [0.03, 0.05, 0.86, 0.92],
                    "headers": ["NO.", "NO.GAMBAR", "JUDUL GAMBAR", "SKALA", "KETERANGAN"],
                    "rows": [
                        ["1.", "S-00", "DAFTAR GAMBAR STRUKTUR", "NTS", ""],
                        ["2.", "S-TY-01", "TYPICAL STRUKTUR DETAIL - 1", "NTS", ""],
                        ["3.", "S-01", "DENAH PONDASI & TIE BEAM", "1:100", ""],
                        ["4.", "S-02", "DENAH KOLOM & BALOK LT. 1", "1:100", ""],
                    ],
                }
            ],
            "rooms": [],
            "legends": [{"code": "K1", "description": "KOLOM 400x400 MM"}],
        }

    monkeypatch.delenv(lpi.VISION_INDEX_ENV, raising=False)
    monkeypatch.setattr(ai_features, "vision_available", lambda: True)
    monkeypatch.setattr(ai_features, "vision_json", fake_vision_json)

    files = [{"name": "struktur.pdf", "sha256": sha}]
    result = lpi.index_drawings_locally("proj_vision", project_dir, files)

    assert len(calls) == 1
    assert calls[0]["feature"] == "plan_indexer"
    assert calls[0]["bytes"] > 100

    graph = result["drawings"]["graph"]["graph"]
    assert graph["vision_used"] is True
    assert graph["vision_indexed_sheets"] == 1
    tables = graph["tables"]
    assert len(tables) == 1

    tbl = tables[0]
    assert tbl["title"]["text"] == "DAFTAR GAMBAR STRUKTUR"
    assert tbl["schedule_type"] == "drawing-index"
    assert tbl["source"] == "ai_vision"
    assert tbl["headers"] == ["NO.", "NO.GAMBAR", "JUDUL GAMBAR", "SKALA", "KETERANGAN"]
    # Smart key selection skips leading ordinal "NO." column ("1.", "2.") and keys rows by "NO.GAMBAR".
    assert [r["key"] for r in tbl["rows"]] == ["S-00", "S-TY-01", "S-01", "S-02"]
    assert tbl["rows"][1]["cells"]["JUDUL GAMBAR"]["text"] == "TYPICAL STRUKTUR DETAIL - 1"
    assert len(tbl["rows"][1]["cells"]["JUDUL GAMBAR"]["bbox"]) == 4

    # Sheet metadata & legends populated from AI Vision even on a zero-text SHX PDF.
    srow = result["drawings"]["sheet_index"][sha][0]
    assert srow["sheet_no"] == "S-00"
    assert srow["title"] == "DAFTAR GAMBAR STRUKTUR"
    assert srow["read_by"] == "ai_vision"
    assert srow["has_text"] is True
    assert result["search_index"]["not_searched"] == []
    assert any(e["code"] == "K1" for e in result["drawings"]["legends"]["files"][sha]["entries"])

    # Second run reuses the on-disk vision cache without calling vision_json again.
    result_cached = lpi.index_drawings_locally("proj_vision", project_dir, files)
    assert len(calls) == 1
    assert len(result_cached["drawings"]["graph"]["graph"]["tables"]) == 1

    # Clearing vision cache forces a fresh AI Vision read.
    lpi.clear_vision_cache(project_dir)
    lpi.index_drawings_locally("proj_vision", project_dir, files)
    assert len(calls) == 2


def test_ai_vision_opt_out_and_multilingual_local_fallback(tmp_path, monkeypatch):
    """When signed out or OTP_VISION_INDEX=0, local fallback extracts spaced SHX Indonesian DAFTAR GAMBAR tables."""
    project_dir = tmp_path / "proj_local_id"
    (project_dir / "source").mkdir(parents=True)
    pdf_path = _build_indonesian_shx_text_pdf(project_dir / "source" / "struktur_text.pdf")
    sha = _sha256(pdf_path)

    called = False

    def fail_if_called(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("vision_json must not be called when OTP_VISION_INDEX=0")

    monkeypatch.setenv(lpi.VISION_INDEX_ENV, "0")
    monkeypatch.setattr(ai_features, "vision_available", lambda: True)
    monkeypatch.setattr(ai_features, "vision_json", fail_if_called)

    files = [{"name": "struktur_text.pdf", "sha256": sha}]
    result = lpi.index_drawings_locally("proj_local_id", project_dir, files)

    assert not called
    graph = result["drawings"]["graph"]["graph"]
    assert graph["vision_used"] is False
    assert len(graph["tables"]) >= 1
    tbl = graph["tables"][0]
    assert "DAFTAR GAMBAR STRUKTUR" in tbl["title"]["text"].upper()
    row_keys = [r["key"] for r in tbl["rows"]]
    assert "S-00" in row_keys
    assert "S-TY-01" in row_keys
    assert "S-01" in row_keys


def test_multilingual_helpers_collapse_spaced_shx_and_classify_indonesian_schedules():
    assert text_tables._collapse_spaced_letters("D A F T A R   G A M B A R   S T R U K T U R") == "DAFTAR GAMBAR STRUKTUR"
    assert sheet_set.is_drawing_index_title("DAFTAR GAMBAR STRUKTUR")
    assert sheet_set.is_drawing_index_title("D A F T A R   G A M B A R   S T R U K T U R")
    assert classify.classify_schedule("DAFTAR GAMBAR STRUKTUR", ["NO.", "NO.GAMBAR", "JUDUL GAMBAR"], ["S-00"]) == "sheet_index"
    assert classify.classify_schedule("DAFTAR KOLOM", ["TIPE", "DIMENSI", "TULANGAN"], ["K1", "K2"]) == "structural"
    assert classify.classify_schedule("DAFTAR PINTU", ["KODE", "LEBAR", "TINGGI", "BAHAN"], ["P1", "P2"]) == "door"
