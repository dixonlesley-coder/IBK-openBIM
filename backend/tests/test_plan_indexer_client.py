"""Local Plan Indexer client: stores local results, validates hashes/schemas, respects stop/lock states."""
import gzip
import hashlib
import json

import pdf_fixtures as fitz
import pytest

import ai_features
import local_plan_indexer
import local_spec_indexer
import plan_indexer_client as pic
import plan_reading


@pytest.fixture(autouse=True)
def _the_real_client(monkeypatch):
    monkeypatch.setattr(pic, "STANDIN", None)
    monkeypatch.setattr(pic, "REFRESH_STANDIN", None)
    monkeypatch.setattr(pic, "SPEC_STANDIN", None)


@pytest.fixture
def project(tmp_path):
    d = tmp_path / "p1"
    (d / "source").mkdir(parents=True)
    (d / "index").mkdir()
    doc = fitz.open()
    doc.new_page(width=1224, height=792).insert_text((100, 100), "A101 FIRST FLOOR PLAN", fontsize=12)
    pdf_path = d / "source" / "A101.pdf"
    doc.save(pdf_path)
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    return d, [{"name": "A101.pdf", "sha256": sha}], sha


def _sample_result(sha: str) -> dict:
    return {
        "schema": pic.RESULT_SCHEMA,
        "schema_version": "1.1",
        "drawings": {
            "pages": {sha: {"name": "A101.pdf", "sha256": sha, "pages": [
                {"page": 1, "w": 1224, "h": 792, "has_text": True, "sheet_no": "A101", "scale": None,
                 "shx_labels": 0, "items": [["OFFICE", .1, .1, .2, .12]], "lines": []}]}},
            "graph": {"version": 7, "graph": {"tables": [{"kind": "room_finish"}], "rooms": [{"number": "101"}]}},
            "sheet_index": {sha: [{"page": 1, "sheet_no": "A101", "title": "FIRST FLOOR PLAN"}]},
            "scale_reads": {"reads": {f"{sha}:1": {"label": '1/8" = 1\'-0"'}}},
            "legends": {"version": "fictional", "files": {}},
            "doors": {sha: {"reader_version": 4, "read": {"pages": {}}}},
        },
        "record": {"schema": "opentakeoff.project_record.v1", "state": "ready", "entities": {}, "links": {}},
    }


def test_locked_plan_reading_sends_nothing_and_summary_says_locked(project, monkeypatch):
    d, files, _sha = project
    monkeypatch.setattr(plan_reading, "require", lambda: (_ for _ in ()).throw(ai_features.AiSignInRequired(feature="plan_indexer")))
    assert pic.index_plans("p1", d, files, index_version=1, graph_path=d / "index" / "g.json.gz") is None
    st = pic.status(d, files)
    assert st["state"] == "locked"


def test_local_set_is_indexed_once_and_stored_for_readers(project, monkeypatch):
    d, files, sha = project
    calls = []
    real_index = local_plan_indexer.index_drawings_locally

    def spy(*a, **kw):
        calls.append(a[0])
        return real_index(*a, **kw)

    monkeypatch.setattr(local_plan_indexer, "index_drawings_locally", spy)
    g = d / "index" / "g.json.gz"
    graph = pic.index_plans("p1", d, files, index_version=1, graph_path=g)
    assert graph is not None and len(calls) == 1
    assert json.loads(gzip.decompress(g.read_bytes()))["graph"] == graph
    from project_record import storage
    assert storage.load(d)["state"] == "ready"
    assert pic.status(d, files)["state"] == "ready"
    assert pic.index_plans("p1", d, files, index_version=1, graph_path=g) is None
    assert len(calls) == 1


def test_a_changed_file_on_disk_is_refused(project):
    d, files, _sha = project
    (d / "source" / "A101.pdf").write_bytes(b"%PDF-1.4 modified")
    assert pic.index_plans("p1", d, files, index_version=1, graph_path=d / "index" / "g.json.gz") is None
    assert pic.status(d, files)["state"] == "error"


def test_the_v1_result_lands_where_every_reader_looks(project):
    import plan_index
    import sheet_index
    d, files, sha = project
    g = d / "index" / "g.json.gz"
    wrote = pic.store_result("p1", d, _sample_result(sha), graph_path=g)
    assert wrote["pages"] == 1
    assert plan_index._pages_for(d, sha)[0]["sheet_no"] == "A101"
    assert json.loads(gzip.decompress(g.read_bytes()))["graph"]["rooms"] == [{"number": "101"}]
    assert json.loads(sheet_index._cache_path(d, sha).read_text())[0]["title"] == "FIRST FLOOR PLAN"
    assert json.loads((d / "index" / "scale_reads.json").read_text())["reads"][f"{sha}:1"]["label"].startswith("1/8")
    assert (d / "index" / "legends.json.gz").exists() and (d / "index" / "door_reader" / f"{sha}.v4.json").exists()


def test_an_answer_in_another_schema_is_refused_not_half_stored(project):
    d, _files, _sha = project
    with pytest.raises(pic.IndexerError):
        pic.store_result("p1", d, {"schema": "something.else.v9", "drawings": {"graph": {"graph": {}}}})


def test_local_refresh_and_spec_indexing(tmp_path, monkeypatch):
    import store
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    pid = store.create_project("Local Spec Test")["id"]
    d = tmp_path / pid
    doc = fitz.open()
    doc.new_page(width=1224, height=792).insert_text((100, 100), "A101 FIRST FLOOR PLAN", fontsize=12)
    pdf_path = d / "source" / "A101.pdf"
    doc.save(pdf_path)
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    files = [{"name": "A101.pdf", "sha256": sha}]
    g = d / "index" / "g.json.gz"
    pic.index_plans(pid, d, files, index_version=1, graph_path=g)
    rec = pic.refresh_record(d, {"canvas"}, {"canvas": {"shapes": []}})
    assert isinstance(rec, dict) and rec["state"] == "ready"

    spec_doc = fitz.open()
    spec_doc.new_page(width=612, height=792).insert_text((72, 72), "SECTION 09 65 13\nRESILIENT BASE", fontsize=11)
    spec_path = d / "source" / "specs.pdf"
    spec_doc.save(spec_path)
    spec_sha = hashlib.sha256(spec_path.read_bytes()).hexdigest()
    spec_row = {"name": "specs.pdf", "sha256": spec_sha}
    store.update_project(pid, source_files=[*files, spec_row])
    res = pic.index_specs(pid, d, [spec_row])
    assert res["state"] == "ready" and res["published"] == [spec_sha]
