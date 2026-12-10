"""served_reading: plan text and placed readers run locally and cache per page and query."""
import hashlib
import json

import pdf_fixtures as fitz
import pytest

import ai_features
import local_plan_indexer
import plan_indexer_client as pic
import plan_reading
import served_reading as sr


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(sr, "STANDIN", None)
    monkeypatch.setattr(sr, "JOB_STANDIN", None)
    sr._MEM.clear()
    sr._FREE_FOR.clear()
    d = tmp_path / "p1"
    (d / "source").mkdir(parents=True)
    doc = fitz.open()
    doc.new_page(width=1000, height=500).insert_text((100, 100), "OFFICE 104", fontsize=10)
    doc.new_page(width=1000, height=500).insert_text((50, 50), "ROOF PLAN", fontsize=10)
    pdf_path = d / "source" / "set.pdf"
    doc.save(pdf_path)
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    (d / "project.json").write_text(json.dumps({"source_files": [{"name": "set.pdf", "sha256": sha}]}))
    led = pic.ledger(d)
    led["sets"] = {"k": {"state": "ready", "uid": local_plan_indexer.LOCAL_UID}}
    pic._save_ledger(d, led)
    return d, sha


def test_page_query_runs_locally_once_and_caches_to_disk(project, monkeypatch):
    d, _sha = project
    path = d / "source" / "set.pdf"
    calls = []
    real_query = local_plan_indexer.query_page_locally

    def spy(p, page_no, reader, body):
        calls.append((page_no, reader))
        return real_query(p, page_no, reader, body)

    monkeypatch.setattr(local_plan_indexer, "query_page_locally", spy)
    words = sr.native_words(path, 0)
    assert [w["text"] for w in words] == ["OFFICE", "104"]
    assert len(calls) == 1
    sr._MEM.clear()
    assert [w["text"] for w in sr.native_words(path, 0)] == ["OFFICE", "104"]
    assert len(calls) == 1   # served from disk cache


def test_locked_plan_reading_raises_ai_sign_in_required(project, monkeypatch):
    d, _sha = project
    monkeypatch.setattr(plan_reading, "allowed", lambda: True)
    monkeypatch.setattr(plan_reading, "require", lambda: (_ for _ in ()).throw(ai_features.AiSignInRequired(feature="plan_indexer")))
    with pytest.raises(ai_features.AiSignInRequired):
        sr.native_words(d / "source" / "set.pdf", 0)


def test_page_blocks_come_from_local_index_and_canvas_sheet_words(project, tmp_path, monkeypatch):
    d, _sha = project
    path = d / "source" / "set.pdf"
    assert "ROOF PLAN" in sr.plain_text(path, 1)
    assert sr.page_count(path) == 2

    import store
    from fastapi.testclient import TestClient
    import main
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    pid = store.create_project("Words", "", "", "")["id"]
    pdoc = fitz.open()
    pdoc.new_page(width=1000, height=500).insert_text((100, 100), "OFFICE 104", fontsize=10)
    (tmp_path / pid / "source").mkdir(exist_ok=True)
    pdoc.save(tmp_path / pid / "source" / "set.pdf")
    r = TestClient(main.app).get(f"/api/projects/{pid}/canvas/sheet-words", params={"sheet": "set.pdf"})
    assert r.status_code == 200, r.text
    words = r.json()["words"]
    assert [w["str"] for w in words] == ["OFFICE", "104"] and 0.09 < words[0]["x0"] < 0.11 and words[0]["y1"] < 0.21


def test_placed_walls_come_from_stored_result_by_1_based_page(project):
    d, sha = project
    path = d / "source" / "set.pdf"
    folder = d / "index" / "wall_reader"
    folder.mkdir(parents=True)
    run = {"p_norm": [.1, .2], "q_norm": [.5, .2], "thickness_in": 6, "openings": []}
    (folder / f"{sha}.v3.json").write_text(json.dumps({"version": 3, "pages": {"1": {"runs": []}}}))
    (folder / f"{sha}.v21.json").write_text(json.dumps({"version": 21, "pages": {
        "2": {"runs": [run], "fpp": 0.0556, "page_pt": [1000, 500]}, "3": {"skipped": "400000 drawing items"}}}))
    assert sr.placed(path, 1, "walls")["runs"] == [run]
    assert sr.placed(path, 2, "walls") is None and sr.placed(path, 0, "walls") is None
