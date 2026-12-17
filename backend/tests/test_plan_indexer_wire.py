"""Plan and specification indexing execute 100% locally with zero outbound HTTP calls."""
import hashlib
import json

import httpx
import pdf_fixtures as fitz
import pytest

import plan_indexer_client as pic


@pytest.fixture(autouse=True)
def _no_network_and_real_client(monkeypatch):
    monkeypatch.setattr(pic, "STANDIN", None)
    monkeypatch.setattr(pic, "REFRESH_STANDIN", None)
    monkeypatch.setattr(pic, "SPEC_STANDIN", None)

    def _forbid(*args, **kwargs):
        raise AssertionError(f"Unexpected network call during local indexing: {args!r}")

    monkeypatch.setattr(httpx, "request", _forbid)


@pytest.fixture
def project(tmp_path):
    d = tmp_path / "p1"
    (d / "source").mkdir(parents=True)
    (d / "index").mkdir()
    doc = fitz.open()
    doc.new_page(width=1000, height=700).insert_text((100, 100), "R101 ROOF PLAN", fontsize=12)
    pdf_path = d / "source" / "R101.pdf"
    doc.save(pdf_path)
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    return d, [{"name": "R101.pdf", "sha256": sha}]


def test_local_index_plans_produces_valid_result_without_network(project):
    d, files = project
    g = d / "index" / "g.json.gz"
    graph = pic.index_plans("p1", d, files, index_version=1, graph_path=g)
    assert isinstance(graph, dict)
    assert pic.status(d, files)["state"] == "ready"
    assert g.exists()


def test_local_index_specs_publishes_without_network(tmp_path, monkeypatch):
    import store
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    pid = store.create_project("Spec Wire")["id"]
    d = tmp_path / pid
    doc = fitz.open()
    doc.new_page(width=612, height=792).insert_text((72, 72), "SECTION 09 68 13\nTILE CARPETING", fontsize=11)
    pdf_path = d / "source" / "spec.pdf"
    doc.save(pdf_path)
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    row = {"name": "spec.pdf", "sha256": sha}
    store.update_project(pid, source_files=[row])
    res = pic.index_specs(pid, d, [row])
    assert res["state"] == "ready" and res["published"] == [sha]
