"""Tests for default AI Vision plan indexing and multilingual (Indonesian/SHX) schedule extraction."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pdf_fixtures as fitz
import pytest

import ai_features
import finish_plan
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
    leg_entries = result["drawings"]["legends"]["files"][sha]["entries"]
    k1 = next((e for e in leg_entries if e["code"] == "K1"), None)
    assert k1 is not None
    assert k1["kind"] == "symbol"
    assert k1["sheet_id"] == "struktur.pdf"
    assert k1["legend_title"] == "AI Vision Legend"

    import legend_index
    legend_index._save(project_dir, result["drawings"]["legends"])
    leg_status = legend_index.status(project_dir)
    assert leg_status["entries"] >= 1
    assert leg_status["kinds"].get("symbol", 0) >= 1
    assert any(e["code"] == "K1" for e in legend_index.for_sheet(project_dir, "struktur.pdf"))
    assert any(e["code"] == "K1" for e in legend_index.for_sheet(project_dir, "struktur.pdf#1"))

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


def _build_three_page_vector_shx_pdf(path: Path) -> Path:
    """Create a 3-page vector-only PDF simulating S-00 (cover/NTS), S-01 (1:100 plan), S-02 (1:50 plan)."""
    doc = fitz.open()
    for _ in range(3):
        p = doc.new_page(width=1190, height=842)
        p.draw_rect((40, 40, 1140, 800), width=1.0)
        p.draw_line((960, 40), (960, 800), width=0.8)
    doc.save(path)
    return path


def test_ai_vision_indexing_auto_sets_metric_scales_and_skips_nts_cover(tmp_path, monkeypatch):
    """Full plan_index.build() uses AI Vision by default, extracts metric scales (1:100, 1:50),
    skips NTS cover sheets (S-00), auto-sets annotations.json (via=auto_vision), and preserves human scales."""
    from fastapi.testclient import TestClient
    import auto_scale
    import floor_auto
    import main
    import plan_index
    import plan_indexer_client as pic
    import scale_labels
    import scale_reads
    import served_reading as sr
    import store
    import takeoff_warm

    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(pic, "STANDIN", None)
    monkeypatch.setattr(pic, "REFRESH_STANDIN", None)
    monkeypatch.setattr(sr, "STANDIN", None)
    monkeypatch.setattr(sr, "JOB_STANDIN", None)
    sr._MEM.clear()
    monkeypatch.setenv("OTP_INDEX_PREWARM", "0")
    monkeypatch.setattr(floor_auto, "on_index_ready", lambda pid, key: False)
    monkeypatch.setattr(takeoff_warm, "on_index_ready", lambda pid: False)
    monkeypatch.delenv(lpi.VISION_INDEX_ENV, raising=False)
    monkeypatch.delenv(auto_scale.VISION_SCALE_ENV, raising=False)

    pid = store.create_project("AI Vision Auto Scale", "", "", "")["id"]
    pdir = store.PROJECTS_DIR / pid
    pdf_path = _build_three_page_vector_shx_pdf(pdir / "source" / "struktur_set.pdf")
    sha = _sha256(pdf_path)

    # Record file metadata in project.json via upload-style registration
    store.update_project(pid, source_files=[{"name": "struktur_set.pdf", "sha256": sha}])

    # Pre-confirm S-02? No: pre-confirm an extra page? Let's test human scale preservation using a 4th test below;
    # here test S-00 (NTS cover), S-01 (1:100), S-02 (1:50) + extra S-02 pre-confirm test!
    vision_replies = [
        {
            "sheet_no": "S-00",
            "sheet_title": "DAFTAR GAMBAR STRUKTUR",
            "scale": "NTS",
            "scale_where": "title block (TANPA SKALA)",
            "is_not_to_scale": True,
            "scale_views": [],
            "tables": [],
            "rooms": [],
            "legends": [],
        },
        {
            "sheet_no": "S-01",
            "sheet_title": "DENAH PONDASI & TIE BEAM",
            "scale": "SKALA 1:100",
            "scale_where": "title block (SKALA 1:100)",
            "is_not_to_scale": False,
            "scale_views": [{"title": "DENAH PONDASI", "scale": "1:100", "is_plan": True}],
            "tables": [],
            "rooms": [],
            "legends": [],
        },
        {
            "sheet_no": "S-02",
            "sheet_title": "DENAH KOLOM & BALOK",
            "scale": "1:50",
            "scale_where": "view title (DENAH KOLOM 1:50)",
            "is_not_to_scale": False,
            "scale_views": [],
            "tables": [],
            "rooms": [],
            "legends": [],
        },
    ]
    monkeypatch.setattr(ai_features, "vision_available", lambda: True)

    # Because executor uses threads and as_completed, key by page bytes or return deterministic sheet by order:
    # Let's key by image size / render deterministic reply using sequential page mock:
    page_counter = {"lock": __import__("threading").Lock(), "calls": []}
    orig_render = lpi.pdfdoc.render_png

    def tracked_render(path, page=1, *, scale=1):
        # Encode the 1-based page number into trailing comment bytes won't work cleanly, so tag via thread-local!
        png = orig_render(path, page=page, scale=scale)
        return png + f":PAGE={page}".encode()

    def keyed_vision_json(feature, image_bytes, mime_type, prompt, **kwargs):
        marker = image_bytes.rsplit(b":PAGE=", 1)[-1]
        pno = int(marker.decode())
        with page_counter["lock"]:
            page_counter["calls"].append((feature, pno))
        return vision_replies[pno - 1]

    monkeypatch.setattr(lpi.pdfdoc, "render_png", tracked_render)
    monkeypatch.setattr(ai_features, "vision_json", keyed_vision_json)

    st = plan_index.build(pid, pdir)
    assert st["state"] == "ready"
    assert len(page_counter["calls"]) == 3
    assert all(feat == "plan_indexer" for feat, _ in page_counter["calls"])

    # Verify scale_reads populated
    f0, r0 = scale_reads.lookup(pid, "struktur_set.pdf")
    f1, r1 = scale_reads.lookup(pid, "struktur_set.pdf#2")
    f2, r2 = scale_reads.lookup(pid, "struktur_set.pdf#3")
    assert r0 is None
    assert f1 and r1["label"] == "1:100" and r1["source"] == "ai_vision"
    assert f2 and r2["label"] == "1:50" and r2["source"] == "ai_vision"

    # Verify annotations.json had S-01 (struktur_set.pdf#2) and S-02 (struktur_set.pdf#3) auto-set, and NOT S-00
    ann = main._read_annotations(pid)
    by_sheet = {s["sheet_id"]: s for s in ann.get("sheets") or []}
    assert "struktur_set.pdf" not in by_sheet and "struktur_set.pdf#1" not in by_sheet
    s1 = by_sheet["struktur_set.pdf#2"]
    assert s1["units_per_px"] == pytest.approx(scale_labels.label_upp("1:100"))
    assert s1["scale_origin"]["via"] == "auto_vision"
    assert s1["scale_origin"]["selected_label"] == "1:100"
    assert s1["scale_origin"]["confirmed"] is True
    assert s1["scale_origin"]["ai_vision"] is True

    s2 = by_sheet["struktur_set.pdf#3"]
    assert s2["units_per_px"] == pytest.approx(scale_labels.label_upp("1:50"))
    assert s2["scale_origin"]["via"] == "auto_vision"

    # Verify stale canvas autosave omitting units_per_px preserves auto_vision scale, while 0 clears it
    client = TestClient(main.app)
    stale_ann = {
        "sheets": [{"sheet_id": "struktur_set.pdf#2"}],
        "base_rev": ann.get("rev", 0),
    }
    put_res = client.put(f"/api/projects/{pid}/canvas/annotations", json=stale_ann)
    assert put_res.status_code == 200, put_res.text
    after_stale = next(s for s in main._read_annotations(pid)["sheets"] if s["sheet_id"] == "struktur_set.pdf#2")
    assert after_stale["units_per_px"] == pytest.approx(scale_labels.label_upp("1:100"))

    clear_ann = {
        "sheets": [{"sheet_id": "struktur_set.pdf#2", "units_per_px": 0}],
        "base_rev": main._read_annotations(pid).get("rev", 0),
    }
    assert client.put(f"/api/projects/{pid}/canvas/annotations", json=clear_ann).status_code == 200
    after_clear = next(s for s in main._read_annotations(pid)["sheets"] if s["sheet_id"] == "struktur_set.pdf#2")
    assert after_clear["units_per_px"] == 0


def test_on_demand_auto_scales_uses_ai_vision_cache_and_boxes_multi_views(tmp_path, monkeypatch):
    """POST /canvas/auto-scales on an unindexed vector-only SHX sheet calls AI Vision, caches it,
    auto-sets single scales, boxes multi-view sheets on person click, and never overwrites human scales."""
    from fastapi.testclient import TestClient
    import auto_scale
    import floor_auto
    import main
    import scale_labels
    import store

    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(floor_auto, "on_scale_confirmed", lambda pid, sheets: None)
    monkeypatch.delenv(auto_scale.VISION_SCALE_ENV, raising=False)

    pid = store.create_project("OnDemand AutoScale", "", "", "")["id"]
    pdir = store.PROJECTS_DIR / pid
    pdf_path = _build_three_page_vector_shx_pdf(pdir / "source" / "plans.pdf")
    sha = _sha256(pdf_path)
    store.update_project(pid, source_files=[{"name": "plans.pdf", "sha256": sha}])

    # Human already confirmed page 3 -> must never be overwritten!
    main._set_sheet_scale(
        pid,
        "plans.pdf#3",
        scale_labels.label_upp("1:200"),
        {"selected_label": "1:200", "actor": "estimator", "via": "standard_select", "confirmed": True},
    )

    vision_calls = []

    def fake_vision_scale(feature, image_bytes, mime_type, prompt, **kwargs):
        vision_calls.append(feature)
        return {
            "scale": "1:100",
            "scale_where": "title block (SKALA 1:100)",
            "is_not_to_scale": False,
            "scale_views": [],
        }

    monkeypatch.setattr(ai_features, "vision_available", lambda: True)
    monkeypatch.setattr(ai_features, "vision_json", fake_vision_scale)

    client = TestClient(main.app)
    r1 = client.post(f"/api/projects/{pid}/canvas/auto-scales", json={"apply": True, "sheet_ids": ["plans.pdf"], "confirm_views": True})
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert len(d1["applied"]) == 1
    assert d1["applied"][0]["label"] == "1:100"
    assert d1["applied"][0]["ai_vision"] is True
    assert d1["applied"][0]["source"] == "auto_vision"
    assert "AI Vision" in d1["applied"][0]["said"]
    assert len(vision_calls) == 1

    # Second call reuses vision_scale_cache -> kept, 0 extra vision calls
    r1_again = client.post(f"/api/projects/{pid}/canvas/auto-scales", json={"apply": True, "sheet_ids": ["plans.pdf"]})
    assert r1_again.status_code == 200
    assert len(r1_again.json()["kept"]) == 1 and not r1_again.json()["applied"]
    assert len(vision_calls) == 1

    # Page 3 stays 1:200 (human confirmed never overwritten)
    s3 = next(s for s in main._read_annotations(pid)["sheets"] if s["sheet_id"] == "plans.pdf#3")
    assert s3["units_per_px"] == pytest.approx(scale_labels.label_upp("1:200"))

    # Page 2 returns multiple views -> ask when person=False, boxed calibration_regions when confirm_views=True
    def fake_multi_vision(feature, image_bytes, mime_type, prompt, **kwargs):
        return {
            "scale": None,
            "is_not_to_scale": False,
            "scale_views": [
                {"title": "DENAH LT. 1", "scale": "1:100", "is_plan": True, "bbox": [0.05, 0.08, 0.48, 0.85]},
                {"title": "DETAIL PONDASI", "scale": "1:20", "is_plan": False, "bbox": [0.52, 0.08, 0.90, 0.85]},
            ],
        }

    monkeypatch.setattr(ai_features, "vision_json", fake_multi_vision)
    r_agent = client.post(f"/api/projects/{pid}/canvas/auto-scales", json={"apply": True, "sheet_ids": ["plans.pdf#2"], "confirm_views": False})
    assert r_agent.status_code == 200
    assert r_agent.json()["ask"][0]["reason"] == "views"
    assert len(r_agent.json()["ask"][0]["views"]) == 2

    r_person = client.post(f"/api/projects/{pid}/canvas/auto-scales", json={"apply": True, "sheet_ids": ["plans.pdf#2"], "confirm_views": True})
    assert r_person.status_code == 200
    assert len(r_person.json()["applied"]) == 1
    assert r_person.json()["applied"][0]["source"] == "auto_vision"
    s2 = next(s for s in main._read_annotations(pid)["sheets"] if s["sheet_id"] == "plans.pdf#2")
    assert len(s2["calibration_regions"]) == 2
    assert s2["calibration_regions"][0]["units_per_px"] == pytest.approx(scale_labels.label_upp("1:100"))
    assert s2["calibration_regions"][1]["units_per_px"] == pytest.approx(scale_labels.label_upp("1:20"))


def test_local_metric_fallback_drawing_index_skala_and_ai_scale_offer_metric(tmp_path, monkeypatch):
    """Offline/local fallback parses Indonesian 'DENAH PONDASI' + 'SKALA 1:100', drawing-index SKALA column populates
    page scales, and main._ai_scale_offer accepts metric ratios like '1:100'."""
    import auto_scale
    import claude
    import main
    import scale_labels
    import sheet_image

    # 1. Local Indonesian metric plan sheet decision (0 vision calls)
    W, H = 1190.0, 842.0
    lines = [
        {"text": "DENAH PONDASI & SLOOF", "bbox": [0.15, 0.80, 0.40, 0.82]},
        {"text": "SKALA 1:100", "bbox": [0.15, 0.825, 0.30, 0.84]},
    ]
    d = auto_scale.decide_from(lines, [], W, H)
    assert d["decision"] == "apply"
    assert d["label"] == "1:100"
    assert d["units_per_px"] == pytest.approx(scale_labels.label_upp("1:100"))

    # 2. Drawing-index SKALA column populates fallback scale on unscaled sheet S-03
    doc = fitz.open()
    p1 = doc.new_page(width=1190, height=842)
    p1.insert_text((360, 72), "DAFTAR GAMBAR STRUKTUR", fontsize=14)
    xs = [60, 140, 280, 720]
    for ri, row in enumerate([
        ("NO.", "NO.GAMBAR", "JUDUL GAMBAR", "SKALA"),
        ("1.", "S-00", "DAFTAR GAMBAR STRUKTUR", "NTS"),
        ("2.", "S-03", "DETAIL TANGGA", "1:200"),
    ]):
        for ci, val in enumerate(row):
            p1.insert_text((xs[ci], 110 + ri * 24), val, fontsize=10)
    p1.insert_text((1040, 780), "S-00", fontsize=16)

    p2 = doc.new_page(width=1190, height=842)
    p2.insert_text((1040, 780), "S-03", fontsize=16)
    pdir = tmp_path / "idx_skala"
    (pdir / "source").mkdir(parents=True)
    pdf_path = pdir / "source" / "idx.pdf"
    doc.save(pdf_path)
    sha = _sha256(pdf_path)

    monkeypatch.setenv(lpi.VISION_INDEX_ENV, "0")
    res = lpi.index_drawings_locally("idx_skala", pdir, [{"name": "idx.pdf", "sha256": sha}])
    assert res["drawings"]["scale_reads"]["reads"][f"{sha}:1"]["label"] == "1:200"
    assert res["drawings"]["scale_reads"]["reads"][f"{sha}:1"]["source"] == "drawing_index"

    # 3. _ai_scale_offer accepts metric scale responses
    import types

    class Msgs:
        def create(self, **kw):
            return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text="1:100")], usage=None)

    monkeypatch.setattr(claude, "is_configured", lambda: True)
    monkeypatch.setattr(claude, "get_client", lambda: types.SimpleNamespace(messages=Msgs()))
    monkeypatch.setattr(main, "_ai_settings", lambda rec: {"scale_read": True})
    monkeypatch.setattr(main.store, "get_project", lambda pid: {"id": pid})
    monkeypatch.setattr(sheet_image, "render_sheet_image", lambda *a, **k: (b"\x89PNG fake", {}))
    offer = main._ai_scale_offer("idx_skala", "idx.pdf#2")
    assert offer is not None and offer["label"] == "1:100" and offer["ai"] is True


def test_legend_index_handles_legacy_entries_missing_kind_and_sheet_id(tmp_path):
    """Legacy AI Vision legend entries missing 'kind' or using 'sheet' must not crash legend_index."""
    import legend_index

    pdir = tmp_path / "proj_legacy_legends"
    pdir.mkdir(parents=True)
    legend_index._save(
        pdir,
        {
            "version": legend_index.LEGEND_VERSION,
            "files": {
                "deadbeef" * 8: {
                    "name": "plan.pdf",
                    "version": legend_index.LEGEND_VERSION,
                    "legends": [],
                    "entries": [
                        {
                            "code": "K1",
                            "description": "KOLOM 400x400",
                            "sheet": "plan.pdf#1",
                            "legend": "AI Vision Legend",
                            "source": "ai_vision",
                        }
                    ],
                    "failures": [],
                }
            },
        },
    )
    st = legend_index.status(pdir)
    assert st["entries"] == 1
    assert st["kinds"] == {"symbol": 1}
    matched = legend_index.for_sheet(pdir, "plan.pdf#1")
    assert len(matched) == 1
    assert matched[0]["code"] == "K1"


def _build_bilingual_indonesian_structural_pdf(path: Path) -> Path:
    """Create a 3-page fictional Indonesian structural PDF with bilingual title block and corner properties table."""
    doc = fitz.open()
    pages_spec = [
        ("STR-01-14", "DENAH BALOK LT. MEZZANINE"),
        ("STR-01-15", "DENAH KOLOM LT. 1"),
        ("STR-01-16", "POTONGAN A-A"),
    ]
    for sno, title in pages_spec:
        p = doc.new_page(width=1190, height=842)
        p.draw_rect((20, 20, 1170, 822), width=1.0)
        # Right-hand title block + top-right properties box
        p.draw_rect((980, 20, 1170, 822), width=0.8)
        p.insert_text((1020, 48), "LIST OF PROPERTIES", fontsize=8)
        p.insert_text((1000, 66), "NO.  TYPE  SIZE  STRUKTUR", fontsize=7)
        p.insert_text((1000, 84), "1    BU3-1 300x700mm BEAM", fontsize=7)
        p.insert_text((1020, 340), "SEKOLAH CONTOH", fontsize=9)
        p.insert_text((1020, 400), "STUDIO DESAIN CONTOH", fontsize=9)
        p.insert_text((1015, 658), "JUDUL GAMBAR : Drawing Title", fontsize=7)
        p.insert_text((1025, 686), title, fontsize=9)
        p.insert_text((1015, 718), "SKALA : Scale", fontsize=7)
        p.insert_text((1030, 732), "1:150", fontsize=9)
        p.insert_text((1015, 782), "NO.PROYEK   NO. GAMBAR   REVISI", fontsize=6.5)
        p.insert_text((1015, 792), "Project     Drawing Code Revision", fontsize=6.5)
        p.insert_text((1075, 808), sno, fontsize=10)

        # Main centered view title under the drawing
        p.insert_text((440, 704), title, fontsize=12)
        p.insert_text((440, 718), "SKALA 1 : 150", fontsize=8)
    doc.save(path)
    return path


def test_ai_vision_title_preferred_over_local_heuristics(tmp_path, monkeypatch):
    """AI Vision sheet_title wins over local title-block or schedule-title heuristics."""
    project_dir = tmp_path / "proj_vision_pref"
    (project_dir / "source").mkdir(parents=True)
    doc = fitz.open()

    # Page 1: bilingual title block (local extraction would never override Vision)
    p1 = doc.new_page(width=1190, height=842)
    p1.insert_text((1015, 658), "JUDUL GAMBAR : Drawing Title", fontsize=7)
    p1.insert_text((1025, 686), "DENAH BALOK LT. MEZZANINE", fontsize=9)
    p1.insert_text((1015, 782), "NO. GAMBAR", fontsize=7)
    p1.insert_text((1015, 792), "Drawing Code", fontsize=7)
    p1.insert_text((1075, 808), "STR-01-14", fontsize=10)

    # Page 2: local heuristic finds a generic/different heading, while AI Vision returns the true sheet title
    p2 = doc.new_page(width=1190, height=842)
    p2.insert_text((1015, 658), "SHEET TITLE: DETAIL SAMBUNGAN", fontsize=9)
    p2.insert_text((1075, 808), "STR-01-15", fontsize=10)

    pdf_path = project_dir / "source" / "struktur_vis.pdf"
    doc.save(pdf_path)
    sha = _sha256(pdf_path)

    replies = {
        1: {"sheet_no": "STR-01-14", "sheet_title": "DENAH BALOK LT. MEZZANINE", "scale": "1:150", "tables": [], "rooms": [], "legends": []},
        2: {"sheet_no": "STR-01-15", "sheet_title": "DENAH KOLOM LT. 1", "scale": "1:100", "tables": [], "rooms": [], "legends": []},
    }
    orig_render = lpi.pdfdoc.render_png

    def tagged_render(path, page=1, *, scale=1):
        return orig_render(path, page=page, scale=scale) + f":PAGE={page}".encode()

    def fake_vision_json(feature, image_bytes, mime_type, prompt, **kwargs):
        pno = int(image_bytes.rsplit(b":PAGE=", 1)[-1].decode())
        return replies[pno]

    monkeypatch.delenv(lpi.VISION_INDEX_ENV, raising=False)
    monkeypatch.setattr(lpi.pdfdoc, "render_png", tagged_render)
    monkeypatch.setattr(ai_features, "vision_available", lambda: True)
    monkeypatch.setattr(ai_features, "vision_json", fake_vision_json)

    res = lpi.index_drawings_locally("proj_vision_pref", project_dir, [{"name": "struktur_vis.pdf", "sha256": sha}])
    sidx = res["drawings"]["sheet_index"][sha]
    assert sidx[0]["sheet_no"] == "STR-01-14"
    assert sidx[0]["title"] == "DENAH BALOK LT. MEZZANINE"
    assert sidx[0]["read_by"] == "ai_vision"
    assert sidx[1]["sheet_no"] == "STR-01-15"
    assert sidx[1]["title"] == "DENAH KOLOM LT. 1"
    assert res["record"]["entities"]["sheet:struktur_vis.pdf#2"]["facts"]["resolved"]["title"] == "DENAH KOLOM LT. 1"


def test_offline_fallback_reads_bilingual_judul_gambar_and_str_sheet_number(tmp_path, monkeypatch):
    """Offline fallback (OTP_VISION_INDEX=0) extracts STR-xx-xx numbers and Indonesian DENAH/POTONGAN titles."""
    project_dir = tmp_path / "proj_offline_id"
    (project_dir / "source").mkdir(parents=True)
    pdf_path = _build_bilingual_indonesian_structural_pdf(project_dir / "source" / "struktur_offline.pdf")
    sha = _sha256(pdf_path)

    monkeypatch.setenv(lpi.VISION_INDEX_ENV, "0")
    res = lpi.index_drawings_locally("proj_offline_id", project_dir, [{"name": "struktur_offline.pdf", "sha256": sha}])

    sidx = res["drawings"]["sheet_index"][sha]
    assert [(r["sheet_no"], r["title"]) for r in sidx] == [
        ("STR-01-14", "DENAH BALOK LT. MEZZANINE"),
        ("STR-01-15", "DENAH KOLOM LT. 1"),
        ("STR-01-16", "POTONGAN A-A"),
    ]
    assert all(r["title"] not in ("Drawing Title", "LIST OF PROPERTIES") for r in sidx)

    rec = res["record"]
    sh1_resolved = rec["entities"]["sheet:struktur_offline.pdf"]["facts"]["resolved"]
    assert sh1_resolved["number"] == "STR-01-14"
    assert sh1_resolved["title"] == "DENAH BALOK LT. MEZZANINE"
    assert sh1_resolved["discipline"] == "structural"
    assert sh1_resolved["sheet_type"] == "plans"
    assert sh1_resolved["levels"] == ["MEZZ"]

    assert finish_plan.view_titles(
        [["DENAH BALOK LT. MEZZANINE", [], -1], ["DENAH", [], -1], ["DENAH CATATAN UMUM", [], -1]]
    ) == ["DENAH BALOK LT. MEZZANINE"]

    # Unit checks on bilingual label variants, missing title-block labels, and split tokens / placeholders
    assert lpi._extract_sheet_title(
        "STR-01-14",
        {"lines": []},
        [
            {"text": "JUDUL GAMBAR / Drawing Title", "bbox": [0.85, 0.78, 0.94, 0.79]},
            {"text": "DENAH BALOK LT. MEZZANINE", "bbox": [0.86, 0.81, 0.96, 0.82]},
        ],
        {},
        [],
    ) == "DENAH BALOK LT. MEZZANINE"

    assert lpi._extract_sheet_title(
        "STR-01-14",
        {"lines": []},
        [
            {"text": "JUDUL GAMBAR", "bbox": [0.85, 0.77, 0.91, 0.78]},
            {"text": "Drawing Title", "bbox": [0.85, 0.782, 0.91, 0.79]},
            {"text": "DENAH BALOK LT. MEZZANINE", "bbox": [0.86, 0.81, 0.96, 0.82]},
        ],
        {},
        [],
    ) == "DENAH BALOK LT. MEZZANINE"

    assert lpi._extract_sheet_title(
        "STR-01-14",
        {"lines": [[ "DENAH BALOK LT. MEZZANINE", [], 0 ]]},
        [{"text": "DENAH BALOK LT. MEZZANINE", "bbox": [0.36, 0.83, 0.54, 0.842]}],
        {},
        [],
    ) == "DENAH BALOK LT. MEZZANINE"

    split_items = [
        ["STR", 0.90, 0.95, 0.91, 0.96],
        ["-", 0.91, 0.95, 0.915, 0.96],
        ["01", 0.915, 0.95, 0.925, 0.96],
        ["-", 0.925, 0.95, 0.93, 0.96],
        ["14", 0.93, 0.95, 0.945, 0.96],
    ]
    split_lines = [{"text": "STR - 01 - 14", "bbox": [0.90, 0.95, 0.945, 0.96]}]
    assert lpi._detect_sheet_number(None, split_items, split_lines)[0] == "STR-01-14"
    assert lpi._detect_sheet_number("p23", split_items, split_lines)[0] == "STR-01-14"
    assert lpi._detect_sheet_number("p.23", split_items, split_lines)[0] == "STR-01-14"
    assert lpi._detect_sheet_number("P23", [], [])[0] == "P23"


def _build_two_column_daftar_gambar_pdf(path: Path) -> Path:
    """Create a 4-page fictional PDF with a two-column DAFTAR GAMBAR STRUKTUR sheet and SD-00-03a/b + STR-01-31 detail sheets."""
    doc = fitz.open()

    # Page 1: Two-column DAFTAR GAMBAR STRUKTUR + right-hand title block (whose own label must not create a phantom table).
    p1 = doc.new_page(width=1190, height=842)
    p1.insert_text((280, 72), "DAFTAR GAMBAR STRUKTUR", fontsize=12)
    p1.insert_text((50, 110), "NOMOR LEMBAR", fontsize=9)
    p1.insert_text((140, 110), "KODE GAMBAR", fontsize=9)
    p1.insert_text((235, 110), "JUDUL GAMBAR", fontsize=9)
    p1.insert_text((420, 110), "SKALA", fontsize=9)
    p1.insert_text((500, 110), "NOMOR LEMBAR", fontsize=9)
    p1.insert_text((590, 110), "KODE GAMBAR", fontsize=9)
    p1.insert_text((685, 110), "JUDUL GAMBAR", fontsize=9)
    p1.insert_text((860, 110), "SKALA", fontsize=9)

    left_rows = [
        ("01", "SD-00-00", "DAFTAR GAMBAR STRUKTUR", "N.T.S"),
        ("02", "SD-00-03a", "STANDARD DETAIL 3A", "1:10, 1:20"),
        ("03", "SD-00-03b", "STANDARD DETAIL 3B", "N.T.S"),
        ("04", "SD-00-04", "DETAIL DINDING TANPA SKALA", ""),
    ]
    right_rows = [
        ("31", "STR-01-31", "DENAH BALOK LANTAI 1", "1 : 100"),
        ("32", "STR-01-32", "DENAH PELAT LANTAI 2", "1:150"),
        ("33", "STR-01-33", "POTONGAN PORTAL A", "N.T.S"),
    ]
    for idx_r, (ord_no, code, title, scale_s) in enumerate(left_rows):
        y = 140 + idx_r * 24
        p1.insert_text((55, y), ord_no, fontsize=9)
        p1.insert_text((140, y), code, fontsize=9)
        p1.insert_text((235, y), title, fontsize=9)
        if scale_s:
            p1.insert_text((420, y), scale_s, fontsize=9)
    for idx_r, (ord_no, code, title, scale_s) in enumerate(right_rows):
        y = 140 + idx_r * 24
        p1.insert_text((505, y), ord_no, fontsize=9)
        p1.insert_text((590, y), code, fontsize=9)
        p1.insert_text((685, y), title, fontsize=9)
        p1.insert_text((860, y), scale_s, fontsize=9)

    # Title block on far right (x >= 0.78*w)
    p1.insert_text((965, 680), "JUDUL GAMBAR", fontsize=8)
    p1.insert_text((965, 700), "DAFTAR GAMBAR STRUKTUR", fontsize=9)
    p1.insert_text((965, 745), "NO. GAMBAR", fontsize=8)
    p1.insert_text((965, 770), "SD-00-00", fontsize=11)

    # Page 2: Lowercase suffix SD-00-03b + bogus viewport callout "S1" + typo heuristic candidate
    p2 = doc.new_page(width=1190, height=842)
    p2.insert_text((220, 260), "S1", fontsize=10)
    p2.insert_text((240, 320), "A-32", fontsize=10)
    p2.insert_text((965, 690), "STANDART DETAIL 3B", fontsize=10)
    p2.insert_text((965, 745), "NO. GAMBAR", fontsize=8)
    p2.insert_text((965, 770), "SD-00-03b", fontsize=11)

    # Page 3: Right-panel sheet STR-01-31 with no printed scale (takes 1:100 fallback from index)
    p3 = doc.new_page(width=1190, height=842)
    p3.insert_text((965, 745), "NO. GAMBAR", fontsize=8)
    p3.insert_text((965, 770), "STR-01-31", fontsize=11)

    # Page 4: Lowercase suffix SD-00-03a
    p4 = doc.new_page(width=1190, height=842)
    p4.insert_text((965, 745), "KODE GAMBAR", fontsize=8)
    p4.insert_text((965, 770), "SD-00-03a", fontsize=11)

    doc.save(path)
    return path


def test_two_column_daftar_gambar_and_lowercase_sheet_nos(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(lpi.VISION_INDEX_ENV, "0")
    import os_reading
    from project_record import inventory

    project_dir = tmp_path / "p_idx"
    (project_dir / "source").mkdir(parents=True)
    pdf_path = _build_two_column_daftar_gambar_pdf(project_dir / "source" / "struct_set.pdf")
    sha = _sha256(pdf_path)

    # Simulate os_reading picking viewport rebar/detail callouts "S1" and "A-32" instead of title-block SD-00-03b/STR-01-31.
    monkeypatch.setattr(
        os_reading,
        "run",
        lambda *_a, **_kw: {
            "pages": [
                {"file": "struct_set.pdf", "page": 2, "sheet_number": "S1", "spans": [], "width_px": 1190, "height_px": 842},
                {"file": "struct_set.pdf", "page": 3, "sheet_number": "A-32", "spans": [], "width_px": 1190, "height_px": 842},
            ],
            "graph": {"tables": [], "rooms": [], "sheets": []},
        },
    )

    res = lpi.index_drawings_locally("p_idx", project_dir, [{"name": "struct_set.pdf", "sha256": sha}])
    sidx = res["drawings"]["sheet_index"][sha]
    by_page = {r["page"]: r for r in sidx}

    assert by_page[1]["sheet_no"] == "SD-00-00"
    assert by_page[1]["title"] == "DAFTAR GAMBAR STRUKTUR"
    assert by_page[2]["sheet_no"] == "SD-00-03B"
    assert by_page[2]["title"] == "STANDARD DETAIL 3B"
    assert by_page[3]["sheet_no"] == "STR-01-31"
    assert by_page[3]["title"] == "DENAH BALOK LANTAI 1"
    assert by_page[4]["sheet_no"] == "SD-00-03A"
    assert by_page[4]["title"] == "STANDARD DETAIL 3A"

    # Right-panel index scale fallback applied cleanly to page 3
    p3_row = res["drawings"]["pages"][sha]["pages"][2]
    assert (p3_row.get("scale") or {}).get("label") == "1:100"

    # drawing_index in project record preserves both panels without trailing SKALA glued onto titles
    idx_entries = {e["number"]: e for e in res["record"]["parts"]["plans"]["inventory"]["index"]["entries"]}
    assert idx_entries["SD-00-03B"]["title"] == "STANDARD DETAIL 3B"
    assert idx_entries["SD-00-04"]["title"] == "DETAIL DINDING"
    assert idx_entries["STR-01-31"]["title"] == "DENAH BALOK LANTAI 1"
    assert idx_entries["STR-01-33"]["title"] == "POTONGAN PORTAL A"
    assert len(res["drawings"]["graph"]["graph"]["tables"]) == 1

    # inventory.read_index also sees merged drawing_index_entries directly
    pages_map = {f"struct_set.pdf#{p['page']}": p for p in res["drawings"]["pages"][sha]["pages"]}
    inv_entries = inventory.read_index(
        pages_map,
        {"drawing_index_entries": res["record"]["parts"]["plans"]["inventory"]["index"]["entries"]},
    )
    inv_nums = {e["number"]: e for e in inv_entries}
    assert inv_nums["STR-01-32"]["title"] == "DENAH PELAT LANTAI 2"


def test_off_title_block_os_sheet_number_and_vision_multipanel_table():
    items = [
        ["S1", 0.22, 0.28, 0.25, 0.31],
        ["SD-00-03b", 0.84, 0.88, 0.94, 0.91],
    ]
    line_dicts = [
        {"text": "S1", "bbox": [0.22, 0.28, 0.25, 0.31]},
        {"text": "SD-00-03b", "bbox": [0.84, 0.88, 0.94, 0.91]},
    ]
    sno, sbox = lpi._detect_sheet_number("S1", items, line_dicts)
    assert sno == "SD-00-03B"
    assert lpi._in_title_block_box(sbox)

    assert lpi._is_valid_sheet_no_token("SD-00-03b") is True
    assert lpi._is_valid_sheet_no_token("S10m") is False

    vt = {
        "title": "DAFTAR GAMBAR STRUKTUR",
        "kind": "drawing_index",
        "headers": ["NOMOR LEMBAR", "KODE GAMBAR", "NAMA GAMBAR", "NOMOR LEMBAR", "KODE GAMBAR", "NAMA GAMBAR"],
        "rows": [
            ["01", "SD-00-03b", "STANDARD DETAIL 3B", "31", "STR-01-31", "DENAH BALOK LANTAI 1"],
        ],
    }
    gt = lpi._vision_table_to_graph_table(vt, "struct_set.pdf#1", [], 1190.0, 842.0, {})
    assert gt is not None
    assert gt["schedule_type"] == "drawing-index"
    keys = {r["key"]: r["cells"]["NAMA GAMBAR"]["text"] for r in gt["rows"]}
    assert keys == {
        "SD-00-03B": "STANDARD DETAIL 3B",
        "STR-01-31": "DENAH BALOK LANTAI 1",
    }


def test_local_indexer_progress_events_and_stop_abort(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(lpi.VISION_INDEX_ENV, "0")
    import plan_indexer_client as pic

    project_dir = tmp_path / "p_prog"
    (project_dir / "source").mkdir(parents=True)
    doc = fitz.open()
    for n in (1, 2):
        pg = doc.new_page(width=800, height=600)
        pg.insert_text((700, 560), f"A-10{n}", fontsize=10)
    pdf_path = project_dir / "source" / "fictional_set.pdf"
    doc.save(pdf_path)
    sha = _sha256(pdf_path)

    events: list[dict] = []
    lpi.index_drawings_locally(
        "p_prog",
        project_dir,
        [{"name": "fictional_set.pdf", "sha256": sha}],
        on_progress=events.append,
    )
    steps = [e["step"] for e in events]
    assert "reading_pages" in steps
    assert "extracting_schedules" in steps
    assert "reading_doors" in steps
    assert "building_record" in steps
    assert steps[-1] == "done"

    page_ev = [e for e in events if e["step"] == "reading_pages" and e.get("done") == 2]
    assert page_ev
    assert page_ev[-1]["pages_total"] == 2
    assert page_ev[-1]["pages_read"] == 2
    assert page_ev[-1]["file_sha"] == sha
    assert page_ev[-1]["file_pages_read"] == 2

    def stop_on_first_page(ev: dict) -> None:
        if ev.get("step") == "reading_pages" and ev.get("done", 0) >= 1:
            raise pic.JobStopped("Indexing stopped")

    with pytest.raises(pic.JobStopped):
        lpi.index_drawings_locally(
            "p_stop",
            project_dir,
            [{"name": "fictional_set.pdf", "sha256": sha}],
            on_progress=stop_on_first_page,
        )


