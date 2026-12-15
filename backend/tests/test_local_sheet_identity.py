"""Regression tests for bilingual title-block parsing and AI Vision sheet_no / title precedence."""
import hashlib

import local_plan_indexer


def test_clean_sheet_title_rejects_bilingual_headers_and_keeps_real_titles():
    for bad in (
        "| Drawing Title",
        "JUDUL GAMBAR | Drawing Title",
        "Drawing Title",
        "/ Sheet Title",
        "JUDUL GAMBAR / DRAWING TITLE :",
        "NO. GAMBAR | Drawing No.",
        "STR-01-06",
    ):
        assert local_plan_indexer._clean_sheet_title(bad, "STR-01-06") is None, bad

    assert local_plan_indexer._clean_sheet_title("DENAH KOLOM LT. UG", "STR-01-06") == "DENAH KOLOM LT. UG"
    assert local_plan_indexer._clean_sheet_title("STANDART DETAIL 2", "SD-00-02") == "STANDART DETAIL 2"


def test_extract_sheet_title_reads_below_bilingual_header_and_never_returns_pipe_header():
    line_dicts = [
        {"text": "JUDUL GAMBAR | Drawing Title", "bbox": [0.80, 0.72, 0.96, 0.74]},
        {"text": "DENAH KOLOM LT. UG", "bbox": [0.80, 0.75, 0.96, 0.77]},
    ]
    got = local_plan_indexer._extract_sheet_title("STR-01-06", {}, line_dicts, {}, [])
    assert got == "DENAH KOLOM LT. UG"

    header_only = [{"text": "JUDUL GAMBAR | Drawing Title", "bbox": [0.80, 0.72, 0.96, 0.74]}]
    assert local_plan_indexer._extract_sheet_title("STR-01-06", {}, header_only, {}, []) is None


def test_detect_sheet_number_prefers_labeled_and_structured_over_short_os_mark():
    # Bilingual header with sheet number directly below overrides false-positive os_sheet_no="S3"
    line_dicts = [
        {"text": "NO. GAMBAR | Drawing No.", "bbox": [0.82, 0.80, 0.96, 0.82]},
        {"text": "STR-01-06", "bbox": [0.82, 0.83, 0.94, 0.85]},
    ]
    items = [
        ["S3", 0.70, 0.76, 0.73, 0.78],
        ["STR-01-06", 0.82, 0.83, 0.94, 0.85],
    ]
    sno, bbox = local_plan_indexer._detect_sheet_number("S3", items, line_dicts)
    assert sno == "STR-01-06"
    assert bbox == [0.82, 0.83, 0.94, 0.85]

    # Standalone structured title-block token overrides bare 2-char os_sheet_no="K1"
    sno2, _ = local_plan_indexer._detect_sheet_number("K1", items, [])
    assert sno2 == "STR-01-06"

    # Valid os_sheet_no like "A101" is kept when no labeled/structured alternative exists
    items_a = [["A101", 0.86, 0.88, 0.94, 0.92]]
    sno3, _ = local_plan_indexer._detect_sheet_number("A101", items_a, [])
    assert sno3 == "A101"


def test_valid_vision_sheet_no():
    assert local_plan_indexer._valid_vision_sheet_no("STR-01-06") == "STR-01-06"
    assert local_plan_indexer._valid_vision_sheet_no("SD-00-03a") == "SD-00-03a"
    assert local_plan_indexer._valid_vision_sheet_no("A-101") == "A-101"
    for bad in ("", None, "None", "NTS", "N/A", "UNKNOWN", "Drawing Title"):
        assert local_plan_indexer._valid_vision_sheet_no(bad) is None


def test_vision_sheet_no_and_title_override_false_positive_local_reads(monkeypatch, tmp_path):
    """AI Vision sheet_no and sheet_title override false-positive local marks (S3 / | Drawing Title)."""
    import fitz

    (tmp_path / "source").mkdir()
    (tmp_path / "index").mkdir()
    pdf_path = tmp_path / "source" / "str.pdf"
    doc = fitz.open()
    page = doc.new_page(width=1000, height=700)
    page.insert_text((760, 520), "JUDUL GAMBAR | Drawing Title")
    page.insert_text((820, 620), "S3")
    doc.save(str(pdf_path))
    doc.close()
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

    monkeypatch.setattr(local_plan_indexer, "_vision_indexing_enabled", lambda: True)
    monkeypatch.setattr(
        local_plan_indexer,
        "_vision_index_sheet",
        lambda pdf_p, p, w, h, skey, s_sha, cdir: {
            "version": 3,
            "sheet": skey,
            "sheet_no": "STR-01-06",
            "sheet_title": "DENAH KOLOM LT. UG",
            "scale": "1:150",
        },
    )

    res = local_plan_indexer.index_drawings_locally(
        "p-vis-id",
        tmp_path,
        [{"name": "str.pdf", "sha256": sha}],
    )
    page_row = res["drawings"]["pages"][sha]["pages"][0]
    sidx_row = res["drawings"]["sheet_index"][sha][0]
    assert page_row["sheet_no"] == "STR-01-06"
    assert sidx_row["sheet_no"] == "STR-01-06"
    assert sidx_row["title"] == "DENAH KOLOM LT. UG"
