"""Local Plan Indexer progress updates are saved to plan_index state during indexing."""
import hashlib
import json

import local_plan_indexer
import plan_index
import plan_indexer_client as pic


def test_progress_saver_persists_steps_to_index_state(monkeypatch, tmp_path):
    seen = []
    real_save = plan_index._save_state
    monkeypatch.setattr(plan_index, "_save_state", lambda d, st: (seen.append(dict(st["progress"])), real_save(d, st)))
    (tmp_path / "project.json").write_text("{}")
    st = {"progress": {"stage": "indexer", "done": 0, "total": 0}}
    saver = pic._progress_saver(tmp_path, {"st": st})
    assert saver is not None
    saver({"done": 3, "total": 26, "step": "drawings"})
    saver({"done": 3, "total": 26, "step": "drawings"})   # duplicate is skipped
    saver({"done": 21, "total": 26, "step": "drawings"})
    assert seen == [
        {"stage": "indexer", "done": 3, "total": 26, "step": "drawings"},
        {"stage": "indexer", "done": 21, "total": 26, "step": "drawings"},
    ]
    saved = json.loads(plan_index._state_path(tmp_path).read_text())
    assert saved["progress"] == {"stage": "indexer", "done": 21, "total": 26, "step": "drawings"}


def test_local_job_forwards_progress_to_state(monkeypatch, tmp_path):
    monkeypatch.setattr(pic, "STANDIN", None)
    (tmp_path / "source").mkdir()
    (tmp_path / "index").mkdir()
    (tmp_path / "project.json").write_text("{}")
    pdf = b"%PDF-1.4 fictional"
    (tmp_path / "source" / "A101.pdf").write_bytes(pdf)
    sha = hashlib.sha256(pdf).hexdigest()
    files = [{"name": "A101.pdf", "sha256": sha}]

    def fake_index(pid, pdir, live, *, on_progress=None):
        on_progress({"done": 1, "total": 2, "step": "pages"})
        on_progress({"done": 2, "total": 2, "step": "graph"})
        return {
            "schema": pic.RESULT_SCHEMA,
            "drawings": {
                "pages": {sha: {"name": "A101.pdf", "sha256": sha, "pages": [{"page": 1, "w": 100, "h": 100, "items": [], "lines": []}]}},
                "graph": {"version": 7, "graph": {"tables": [], "rooms": [{"number": "101"}]}},
            },
        }

    monkeypatch.setattr(local_plan_indexer, "index_drawings_locally", fake_index)
    st = {}
    graph = pic.index_plans("p1", tmp_path, files, index_version=1, graph_path=tmp_path / "index" / "g.json.gz", context={"st": st})
    assert graph == {"tables": [], "rooms": [{"number": "101"}]}
    assert st["progress"] == {"stage": "indexer", "done": 2, "total": 2, "step": "graph"}
    assert pic._progress_saver("/nowhere", None) is None


def test_local_vision_indexing_reports_per_sheet_progress(monkeypatch, tmp_path):
    """AI Vision indexing emits 0/N .. N/N progress updates as each sheet completes."""
    import fitz

    (tmp_path / "source").mkdir()
    (tmp_path / "index").mkdir()
    pdf_path = tmp_path / "source" / "set.pdf"
    doc = fitz.open()
    for i in range(3):
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 72), f"SHEET S-{i + 1}")
    doc.save(str(pdf_path))
    doc.close()
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

    monkeypatch.setattr(local_plan_indexer, "_vision_indexing_enabled", lambda: True)
    monkeypatch.setattr(
        local_plan_indexer,
        "_vision_index_sheet",
        lambda pdf_p, page, w, h, skey, s_sha, cdir: {"version": 3, "sheet": skey, "sheet_no": f"S-{page}"},
    )

    events = []
    local_plan_indexer.index_drawings_locally(
        "p-vis-prog",
        tmp_path,
        [{"name": "set.pdf", "sha256": sha}],
        on_progress=lambda prog: events.append(dict(prog)),
    )
    vision_events = [e for e in events if e.get("step") == "ai_vision_indexing"]
    assert vision_events == [
        {"done": 0, "total": 3, "step": "ai_vision_indexing"},
        {"done": 1, "total": 3, "step": "ai_vision_indexing"},
        {"done": 2, "total": 3, "step": "ai_vision_indexing"},
        {"done": 3, "total": 3, "step": "ai_vision_indexing"},
    ]
    assert events[-1] == {"done": 1, "total": 1, "step": "done"}


def test_progress_saver_updates_file_pages_read_and_raises_job_stopped(tmp_path):
    import pytest

    (tmp_path / "project.json").write_text("{}")
    sha = "a" * 64
    pic._save_ledger(tmp_path, {"sets": {"set_1": {"state": "running"}}, "files": {}})
    st = {"progress": {"stage": "indexer", "done": 0, "total": 0}, "files": {sha: {"name": "set.pdf", "pages_read": 0}}}
    saver = pic._progress_saver(tmp_path, {"st": st}, stop_key="set_1")
    saver({"done": 3, "total": 10, "step": "reading_pages", "file_sha": sha, "file_pages_read": 3})
    assert st["files"][sha]["pages_read"] == 3
    assert "file_sha" not in st["progress"]
    assert "file_pages_read" not in st["progress"]
    assert st["progress"] == {"stage": "indexer", "done": 3, "total": 10, "step": "reading_pages"}

    pic._save_ledger(tmp_path, {"sets": {"set_1": {"state": "stopped"}}, "files": {}})
    with pytest.raises(pic.JobStopped):
        saver({"done": 4, "total": 10, "step": "reading_pages", "file_sha": sha, "file_pages_read": 4})
