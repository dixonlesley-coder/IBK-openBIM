"""Stop indexing (POST /api/projects/{id}/plan-index/stop) cancels a running local index job."""
import hashlib

import pytest
from fastapi.testclient import TestClient

import main
import plan_index
import plan_indexer_client as pic
import store

PDF = b"%PDF-1.4 fictional wrong set"
FILES = [{"name": "WRONG-SET.pdf", "sha256": hashlib.sha256(PDF).hexdigest()}]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_SECRET_KEY", "test-plan-index-stop-secret-key")
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path / "projects")
    (tmp_path / "projects").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(pic, "STANDIN", None)
    client = TestClient(main.app)
    pid = client.post("/api/projects", json={"name": "Fictional wrong upload"}).json()["id"]
    d = store.PROJECTS_DIR / pid
    (d / "source").mkdir(parents=True, exist_ok=True)
    (d / "source" / FILES[0]["name"]).write_bytes(PDF)
    monkeypatch.setattr(plan_index, "plan_files", lambda project_dir, record: [dict(f) for f in FILES])
    scheduled = []
    monkeypatch.setattr(plan_index, "schedule", lambda project_id, *a, **k: scheduled.append(project_id) or True)
    return client, pid, d, scheduled


def _pending(d, uid="local-on-device"):
    led = pic.ledger(d)
    led["sets"] = {pic.set_key(FILES): {"state": "pending", "uid": uid, "at": 1.0}}
    pic._save_ledger(d, led)
    return uid


def test_stop_cancels_the_local_job_and_set_reads_stopped(project):
    client, pid, d, scheduled = project
    _pending(d)
    r = client.post(f"/api/projects/{pid}/plan-index/stop")
    assert r.status_code == 200, r.text
    assert r.json()["stop"] == "stopped" and r.json()["state"] == "stopped"
    st = pic.status(d, FILES)
    assert st["state"] == "stopped" and st["message"] == pic.STOPPED_MESSAGE
    assert client.get(f"/api/projects/{pid}/plan-index?sheets=false").json()["state"] == "stopped"
    assert scheduled == []


def test_nothing_to_stop_is_said(project):
    client, pid, _d, _scheduled = project
    r = client.post(f"/api/projects/{pid}/plan-index/stop")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_running"


def test_a_stopped_set_is_not_reindexed_until_rebuild(project):
    client, pid, d, scheduled = project
    _pending(d)
    assert client.post(f"/api/projects/{pid}/plan-index/stop").status_code == 200
    record = store.get_project(pid)
    assert plan_index.is_stale(d, record) is False
    graph = d / "index" / "g.json.gz"
    assert pic.index_plans(pid, d, FILES, index_version=1, graph_path=graph) is None
    r = client.post(f"/api/projects/{pid}/plan-index/rebuild")
    assert r.status_code == 200 and scheduled == [pid]
    assert pic.status(d, FILES)["state"] == "pending"
