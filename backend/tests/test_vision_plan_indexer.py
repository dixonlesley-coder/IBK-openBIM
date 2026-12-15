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


