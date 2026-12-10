"""Teams through the app's own routes: off when OTP_TEAMS_RELAY is unset, sharing, edits reaching the relay, and resuming.

The relay is fake_teams_relay.FakeRelay (real WebSocket); its blob store stands in for the HTTP half (teams_api._http)."""
import json
import time

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("websockets")

import config
import google_ai_account
import main
import store
import teams_api
import teams_sync as T
from conftest import put_ann
from fake_teams_relay import FakeRelay


def until(cond, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def world(tmp_path, monkeypatch):
    relay = FakeRelay().start()
    relay.tokens.add("tok")
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(config, "WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("OTP_TEAMS_RELAY_TOKEN", "tok")
    monkeypatch.setattr(T.Link, "REFUSED_WAIT", 0.3)
    monkeypatch.setattr(teams_api, "_links", {})
    monkeypatch.setattr(teams_api, "_projects", {})
    pid = "p1"
    (tmp_path / "projects" / pid).mkdir(parents=True)
    (tmp_path / "projects" / pid / "project.json").write_text(json.dumps({"id": pid, "name": "Maple Court"}))
    state = {"on": False, "signed_in": True}

    monkeypatch.setattr(T, "relay_url", lambda: relay.url if state["on"] else "")
    monkeypatch.setattr(
        google_ai_account,
        "account_summary",
        lambda: {"signed_in": state["signed_in"], "email": "pat@example.test" if state["signed_in"] else "", "name": "Pat"},
    )

    def fake_http(method, path, key, member, body=None, timeout=120):
        from fastapi import HTTPException
        assert key == "tok"
        if method == "POST" and (relay.storage or {}).get("state") == "read_only":
            raise HTTPException(status_code=403, detail="Teams was cancelled: the team's cloud storage is read-only.")
        if method == "POST":
            return json.dumps(relay.add_blob(path.split("/")[3].split("?")[0], body or b"")).encode()
        if path == "/v1/projects":
            return json.dumps({"projects": [{"project": p, "snapshot": s["blob"], "snapshot_seq": s["seq"]} for p, s in relay.snapshots.items()],
                               **({"storage": relay.storage} if relay.storage else {})}).encode()
        if path.startswith("/v1/blobs/"):
            _, _, _, project, bid = path.split("?")[0].split("/")
            if bid not in relay.blobs.get(project, {}):
                from fastapi import HTTPException
                raise HTTPException(status_code=404, detail="no such blob (kept 14 days)")
            return relay.blobs[project][bid]
        raise AssertionError(path)
    monkeypatch.setattr(teams_api, "_http", fake_http)
    client = TestClient(main.app)
    client.put("/api/teams/me", json={"email": "pat@example.test", "name": "Pat"})
    yield client, relay, state, pid
    for link in list(teams_api._links.values()):
        link.stop()
    relay.kill()


def add_plan(client, pid):
    from reportlab.pdfgen import canvas as rl
    import io
    buf = io.BytesIO()
    c = rl.Canvas(buf, pagesize=(612, 792))
    c.drawString(72, 700, "A-101 FIRST FLOOR PLAN")
    c.save()
    r = client.post(f"/api/projects/{pid}/upload", files={"files": ("plans.pdf", buf.getvalue(), "application/pdf")}, data={"document_type": "drawing"})
    assert r.status_code == 200, r.text


def test_sharing_a_project_without_plans_is_refused_up_front(world):
    client, relay, state, pid = world
    state["on"] = True
    r = client.post(f"/api/projects/{pid}/team/share")
    assert r.status_code == 409 and "plans" in r.json()["detail"]
    assert not relay.blobs and not relay.snapshots and client.get("/api/teams").json()["shared"] == []


def test_unconfigured_relay_shows_off_refuses_share_and_never_pretends(world):
    client, relay, state, pid = world
    r = client.get("/api/teams")
    assert r.status_code == 200 and r.json()["on"] is False and r.json()["shared"] == []
    r = client.post(f"/api/projects/{pid}/team/share")
    assert r.status_code == 404 and r.json()["detail"]["error"] == "teams_off"
    r = client.post("/api/teams/join", json={"project": "someone-elses"})
    assert r.status_code == 404
    assert client.get(f"/api/projects/{pid}/team").json() == {"shared": False}
    assert client.post(f"/api/projects/{pid}/team/presence", json={"state": {"sheet": "A-101"}}).json() == {"sent": False}
    assert not relay.connects


def test_shared_project_sends_row_edits_and_survives_relay_refusal_and_recovery(world):
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    r = client.post(f"/api/projects/{pid}/team/share")
    assert r.status_code == 200, r.text
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live")
    body = {"conditions": [{"id": "c1", "name": "Carpet", "uom": "SF"}], "shapes": [{"id": "s1", "condition_id": "c1", "points": [[0, 0], [1, 1]]}]}
    assert put_ann(client, body, pid).status_code == 200
    assert until(lambda: any(o.get("id") == "s1" for i in relay.log.get(pid, []) for o in i["ops"]))
    relay.teams_paid = False
    relay.drop_connections()
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "teams_required", 20)
    body["shapes"].append({"id": "s2", "condition_id": "c1", "points": [[2, 2], [3, 3]]})
    assert put_ann(client, body, pid).status_code == 200
    assert client.get(f"/api/projects/{pid}/team").json()["pending"] >= 1
    relay.teams_paid = True
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live" and client.get(f"/api/projects/{pid}/team").json()["pending"] == 0, 30)
    assert any(o.get("id") == "s2" for i in relay.log[pid] for o in i["ops"])


def test_a_large_plan_file_reaches_the_relay_even_when_it_blips_first(world, monkeypatch, tmp_path):
    """The plan file handoff waits out a relay restart (503) instead of dropping the file, and announces it once uploaded."""
    import hashlib

    from fastapi import HTTPException
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    assert client.post(f"/api/projects/{pid}/team/share").status_code == 200
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live")
    real = teams_api._http
    fails = {"n": 2}

    def flaky(method, path, key, member, body=None, timeout=120):
        if method == "POST" and "name=big.pdf" in path and fails["n"]:
            fails["n"] -= 1
            raise HTTPException(status_code=503, detail="The Teams relay could not be reached. Try again shortly.")
        return real(method, path, key, member, body, timeout)
    monkeypatch.setattr(teams_api, "_http", flaky)
    monkeypatch.setattr(teams_api, "RETRY_WAITS", (0.01, 0.01, 0.01))
    src = tmp_path / "src"
    src.mkdir()
    data = (b"%PDF-1.7\n" + bytes(range(256)) * 130_000)[:33_000_000]
    (src / "big.pdf").write_bytes(data)
    teams_api.note_plans(pid, [{"name": "big.pdf", "document_type": "drawing"}], src)
    assert until(lambda: any(o.get("doc") == "_files" for i in relay.log.get(pid, []) for o in i["ops"]), 30)
    op = next(o for i in relay.log[pid] for o in i["ops"] if o.get("doc") == "_files")
    assert fails["n"] == 0 and op["add"]["name"] == "big.pdf" and op["add"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert relay.blobs[pid][op["add"]["blob"]] == data


def test_the_desktop_placeholder_login_is_never_a_team_identity(world, tmp_path):
    """The email from Settings, else the AI account's, is who the relay sees (never local@localhost)."""
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    assert client.post(f"/api/projects/{pid}/team/share").status_code == 200
    assert until(lambda: relay.connects and relay.connects[-1]["member"] == "pat@example.test")
    assert all(c["member"] != "local@localhost" for c in relay.connects)
    (tmp_path / "ws" / "team_sync" / "me.json").unlink()
    r = client.get("/api/teams")
    assert r.status_code == 200 and "error" not in r.json()


def test_the_app_uploads_snapshots_and_rejoins_from_one_when_the_backlog_is_gone(world, monkeypatch):
    """snapshot_if_due keeps the team's snapshot near the present; after a long absence (relay says resync) the app takes it,
    keeps what it was holding, and is live again without the person doing anything."""
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    monkeypatch.setattr(T.Link, "REJOIN_WAIT", 0.3)
    monkeypatch.setattr(teams_api, "SNAPSHOT_EVERY", 1)
    assert client.post(f"/api/projects/{pid}/team/share").status_code == 200
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live")
    body = {"conditions": [{"id": "c1", "name": "Carpet", "uom": "SF"}], "shapes": [{"id": "s1", "condition_id": "c1", "points": [[0, 0], [1, 1]]}]}
    assert put_ann(client, body, pid).status_code == 200
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["pending"] == 0)
    before = relay.snapshots[pid]["seq"]
    assert teams_api.snapshot_if_due(pid) is True
    assert until(lambda: relay.snapshots[pid]["seq"] > before, 10)       # the relay takes the snapshot message a moment later
    snap = json.loads(relay.blobs[pid][relay.snapshots[pid]["blob"]])
    assert [s["id"] for s in snap["annotations"]["shapes"]] == ["s1"] and snap["plans"]
    # away past the backlog, holding an edit
    relay.backlog_floor = 10 ** 6
    relay.drop_connections()
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] in ("catching_up", "offline"), 20)
    body["shapes"].append({"id": "s2", "condition_id": "c1", "points": [[2, 2], [3, 3]]})
    assert put_ann(client, body, pid).status_code == 200
    rejoined = {"n": 0}
    real = teams_api._rejoin
    monkeypatch.setattr(T.Project, "adopt_snapshot", (lambda orig: lambda self, *a, **k: (rejoined.__setitem__("n", rejoined["n"] + 1), orig(self, *a, **k)))(T.Project.adopt_snapshot))
    assert until(lambda: rejoined["n"] >= 1, 30)
    relay.backlog_floor = 0                         # the snapshot's number is within the relay's memory now
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live" and client.get(f"/api/projects/{pid}/team").json()["pending"] == 0, 40)
    assert any(o.get("id") == "s2" for i in relay.log[pid] for o in i["ops"])                # the held edit reached the team
    assert {s["id"] for s in client.get(f"/api/projects/{pid}/canvas/annotations").json()["shapes"]} == {"s1", "s2"}


def _teammate_pdf():
    from reportlab.pdfgen import canvas as rl
    import io
    buf = io.BytesIO()
    c = rl.Canvas(buf, pagesize=(612, 792))
    c.drawString(72, 700, "A-201 SECOND FLOOR PLAN, added by a teammate")
    c.save()
    return buf.getvalue()


def _away_past_the_backlog_with_a_new_snapshot(client, relay, pid, files, monkeypatch):
    """The team moved on while this app was away: a snapshot (with the plan-file manifest) is the only thing the relay can offer."""
    monkeypatch.setattr(T.Link, "REJOIN_WAIT", 0.3)
    assert client.post(f"/api/projects/{pid}/team/share").status_code == 200
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live")
    # share() sends the first snapshot over the socket before it returns; the relay records it on its own thread (read at
    # once, the full suite once found none yet: KeyError 'p1', integration 2026-11-20)
    assert until(lambda: pid in relay.snapshots)
    old = json.loads(relay.blobs[pid][relay.snapshots[pid]["blob"]])
    relay.backlog_floor = 10 ** 6
    relay.drop_connections()
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] != "live", 20)
    seq = len(relay.log.get(pid, [])) + 5
    blob = relay.add_blob(pid, json.dumps({**old, "files": files}).encode())
    relay.snapshots[pid] = {"blob": blob["id"], "seq": seq, "name": old.get("name")}
    relay.backlog_floor = seq                      # the snapshot is within the relay's memory; everything older is gone
    return seq


def test_a_plan_added_while_away_arrives_with_the_rejoin(world, monkeypatch):
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    data = _teammate_pdf()
    blob = relay.add_blob(pid, data)
    files = [{"name": "A-201.pdf", "sha256": blob["sha256"], "blob": blob["id"], "document_type": "drawing", "by_name": "Sam"}]
    _away_past_the_backlog_with_a_new_snapshot(client, relay, pid, files, monkeypatch)
    import store
    assert until(lambda: any(f.get("sha256") == blob["sha256"] for f in store.get_project(pid).get("source_files") or []), 60)
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live", 30)
    assert not [n for n in client.get(f"/api/projects/{pid}/team").json()["notices"] if n.get("kind") == "plan"]


def test_a_plan_that_expired_on_the_relay_says_who_to_ask_and_asks_for_it_again(world, monkeypatch):
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    files = [{"name": "A-201.pdf", "sha256": "ab" * 32, "blob": "expired-blob", "document_type": "drawing", "by_name": "Sam"}]
    _away_past_the_backlog_with_a_new_snapshot(client, relay, pid, files, monkeypatch)
    assert until(lambda: any(n.get("kind") == "plan" for n in client.get(f"/api/projects/{pid}/team").json()["notices"]), 60)
    note = next(n for n in client.get(f"/api/projects/{pid}/team").json()["notices"] if n.get("kind") == "plan")
    assert note["text"] == "Plan A-201.pdf was added while you were away and is no longer in your team's cloud storage (it is deleted a while after a cancelled subscription); ask Sam to re-share it"
    assert until(lambda: any(o.get("doc") == "_files" and (o.get("request") or {}).get("sha256") == "ab" * 32 for i in relay.log.get(pid, []) for o in i["ops"]), 30)


def test_the_copy_that_has_the_plan_uploads_it_again_when_asked(world):
    import hashlib

    import store
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    assert client.post(f"/api/projects/{pid}/team/share").status_code == 200
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live")
    mine = next(f for f in store.get_project(pid)["source_files"] if f.get("sha256"))
    before = len(relay.blobs[pid])
    teams_api._serve_plan_request(pid, {"doc": "_files", "request": {"sha256": mine["sha256"], "name": mine["name"]}})
    path = store.PROJECTS_DIR / pid / "source" / mine["name"]
    assert len(relay.blobs[pid]) == before + 1
    assert any(hashlib.sha256(b).hexdigest() == mine["sha256"] for b in relay.blobs[pid].values())
    assert until(lambda: any(o.get("doc") == "_files" and (o.get("add") or {}).get("sha256") == mine["sha256"] for i in relay.log[pid] for o in i["ops"]), 20)
    teams_api._serve_plan_request(pid, {"doc": "_files", "request": {"sha256": "00" * 32, "name": "nobody-has-this.pdf"}})   # not ours: silent
    assert len(relay.blobs[pid]) == before + 1


def test_snapshots_carry_the_manifest_of_plan_files(world, monkeypatch, tmp_path):
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    monkeypatch.setattr(teams_api, "SNAPSHOT_EVERY", 1)
    assert client.post(f"/api/projects/{pid}/team/share").status_code == 200
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live")
    src = tmp_path / "src"
    src.mkdir()
    (src / "late.pdf").write_bytes(_teammate_pdf())
    teams_api.note_plans(pid, [{"name": "late.pdf", "document_type": "drawing"}], src)
    assert until(lambda: any(o.get("doc") == "_files" for i in relay.log.get(pid, []) for o in i["ops"]), 20)
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["pending"] == 0)
    first = relay.snapshots[pid]["blob"]
    assert teams_api.snapshot_if_due(pid) is True
    assert until(lambda: relay.snapshots[pid]["blob"] != first, 10)       # the relay takes the snapshot message a moment later
    snap = json.loads(relay.blobs[pid][relay.snapshots[pid]["blob"]])
    assert [(f["name"], f["by_name"]) for f in snap["files"]] == [("late.pdf", "Pat")] and snap["files"][0]["sha256"] and snap["files"][0]["blob"]


def _status(client):
    import teams_api as _t
    _t._storage.update(at=0.0, value=None)
    return client.get("/api/teams").json()


def test_the_team_panel_shows_storage_used_and_over_quota_without_blocking(world):
    client, relay, state, pid = world
    state["on"] = True
    relay.storage = {"state": "active", "used_bytes": 12_500_000_000, "quota_bytes": 75_000_000_000}
    assert _status(client)["storage"]["text"] == "12.5 of 75.0 GB used"
    relay.storage = {"state": "active", "used_bytes": 77_300_000_000, "quota_bytes": 75_000_000_000}
    t = _status(client)
    assert t["storage"]["text"] == "Over by 2.3 GB — billed $1 per extra 25 GB (77.3 of 75.0 GB used)" and t["on"] is True
    add_plan(client, pid)
    assert client.post(f"/api/projects/{pid}/team/share").status_code == 200


def test_read_only_after_cancelling_keeps_local_work_refuses_uploads_and_downloads_still_work(world, monkeypatch, tmp_path):
    import store
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    monkeypatch.setattr(T.Link, "REFUSED_WAIT", 0.3)
    assert client.post(f"/api/projects/{pid}/team/share").status_code == 200
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live")
    data = _teammate_pdf()
    blob = relay.add_blob(pid, data)
    team_blob = json.loads(relay.blobs[pid][relay.snapshots[pid]["blob"]])
    relay.snapshots[pid]["blob"] = relay.add_blob(pid, json.dumps({**team_blob, "files": [
        {"name": "A-201.pdf", "sha256": blob["sha256"], "blob": blob["id"], "document_type": "drawing", "by_name": "Sam"}]}).encode())["id"]
    relay.storage = {"state": "read_only", "used_bytes": 1_000_000, "quota_bytes": 25_000_000_000, "deletes_at": "2026-12-20T00:00:00Z"}
    relay.drop_connections()
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "teams_required", 20)
    off = _status(client)
    assert off["storage"]["text"] == "Teams was cancelled — read-only until 2026-12-20. Download what you need"
    assert client.get(f"/api/projects/{pid}/team").json()["storage"]["state"] == "read_only"
    body = {"conditions": [{"id": "c1", "name": "Carpet", "uom": "SF"}], "shapes": [{"id": "s9", "condition_id": "c1", "points": [[0, 0], [1, 1]]}]}
    assert put_ann(client, body, pid).status_code == 200
    assert client.get(f"/api/projects/{pid}/team").json()["pending"] >= 1
    src = tmp_path / "src"
    src.mkdir()
    (src / "later.pdf").write_bytes(_teammate_pdf() + b"\n%later")
    teams_api.note_plans(pid, [{"name": "later.pdf", "document_type": "drawing"}], src)
    assert until(lambda: [f["name"] for f in teams_api._project(pid).state.get("unshared", [])] == ["later.pdf"], 20)
    r = client.post(f"/api/projects/{pid}/team/plans/download")
    assert r.status_code == 200 and r.json()["downloaded"] == ["A-201.pdf"], r.text
    assert any(f.get("sha256") == blob["sha256"] for f in store.get_project(pid)["source_files"])
    relay.storage = {"state": "active", "used_bytes": 1_000_000, "quota_bytes": 25_000_000_000}
    assert until(lambda: client.get(f"/api/projects/{pid}/team").json()["status"] == "live" and client.get(f"/api/projects/{pid}/team").json()["pending"] == 0, 40)
    assert any(o.get("id") == "s9" for i in relay.log[pid] for o in i["ops"])
    monkeypatch.setattr(teams_api, "RETRY_WAITS", (0.01,))
    (store.PROJECTS_DIR / pid / "source").mkdir(parents=True, exist_ok=True)
    (store.PROJECTS_DIR / pid / "source" / "later.pdf").write_bytes((src / "later.pdf").read_bytes())
    teams_api._retry_unshared(pid)
    assert until(lambda: any(o.get("doc") == "_files" and (o.get("add") or {}).get("name") == "later.pdf" for i in relay.log[pid] for o in i["ops"]), 20)


def test_deleted_storage_is_treated_as_no_teams_and_local_copies_stay(world):
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    assert client.post(f"/api/projects/{pid}/team/share").status_code == 200
    relay.storage = {"state": "deleted", "used_bytes": 0, "quota_bytes": 0}
    t = _status(client)
    assert t["on"] is False and "deleted" in t["storage"]["text"]
    import store
    assert store.get_project(pid)["source_files"]


def test_storage_text_without_a_known_quota_just_says_what_is_used():
    assert teams_api.storage_view({"state": "active", "used_bytes": 3_000_000_000, "quota_bytes": None})["text"] == "3.0 GB used"
    assert teams_api.storage_view({"state": "active", "used_bytes": 0, "quota_bytes": 75_000_000_000})["text"] == "0.0 of 75.0 GB used"


def test_joining_a_shared_project_carries_the_sharers_index_ledger(world, monkeypatch, tmp_path):
    import plan_index
    import plan_indexer_client
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    files = plan_index.plan_files(store.PROJECTS_DIR / pid, store.get_project(pid))
    key = plan_indexer_client.set_key(files)
    led = plan_indexer_client.ledger(store.PROJECTS_DIR / pid)
    led["sets"] = {key: {"state": "ready", "uid": "ix_sharers_job", "at": 1.0}, "old": {"state": "error", "at": 1.0}}
    led["files"]["c" * 64] = {"name": "specs.pdf", "kinds": ["specs"], "specs_uid": "ix_sharers_specs", "specs_published": 1.0}
    plan_indexer_client._save_ledger(store.PROJECTS_DIR / pid, led)
    assert client.post(f"/api/projects/{pid}/team/share").status_code == 200
    for link in list(teams_api._links.values()):
        link.stop()
    monkeypatch.setattr(teams_api, "_links", {})
    monkeypatch.setattr(teams_api, "_projects", {})
    monkeypatch.setattr(config, "WORKSPACE_DIR", str(tmp_path / "ws2"))
    seen = {}
    monkeypatch.setattr(plan_index, "schedule", lambda project_id, *a, **k: seen.setdefault(project_id, plan_indexer_client.ledger(store.PROJECTS_DIR / project_id)))
    r = client.post("/api/teams/join", json={"project": pid})
    assert r.status_code == 200, r.text
    lid = r.json()["project_id"]
    assert lid != pid and lid in seen
    got = seen[lid]
    assert got["sets"] == {key: {"state": "pending", "uid": "ix_sharers_job", "at": got["sets"][key]["at"], "from_team": True}}
    assert got["files"]["c" * 64] == {"specs_uid": "ix_sharers_specs"}


def test_a_member_without_a_seat_is_told_so_and_nothing_is_shared(world, monkeypatch):
    client, relay, state, pid = world
    state["on"] = True
    add_plan(client, pid)
    real = teams_api._http

    def seatless(method, path, key, member, body=None, timeout=120):
        if path == "/v1/projects":
            e = teams_api.RelayRefused(status_code=403, detail="seats_full")
            e.code = "seats_full"
            raise e
        return real(method, path, key, member, body, timeout)
    monkeypatch.setattr(teams_api, "_http", seatless)
    r = client.post(f"/api/projects/{pid}/team/share")
    assert r.status_code == 403, r.text
    assert r.json()["detail"].startswith("Your Teams relay seat isn't active") and "seats_full" not in r.json()["detail"]
    assert not relay.blobs and not relay.snapshots and teams_api._registry() == {}
    monkeypatch.setattr(teams_api, "_http", real)
    relay.seats = set()
    r = client.post(f"/api/projects/{pid}/team/share")
    assert r.status_code == 403 and r.json()["detail"].startswith("Your Teams relay seat isn't active"), r.text
    assert teams_api._registry() == {} and pid not in teams_api._links


def test_signed_in_the_team_identity_is_the_account_email(world):
    client, relay, state, pid = world
    r = client.put("/api/teams/me", json={"email": "someone.else@example.test"})
    assert r.status_code == 403 and "pat@example.test" in r.json()["detail"]
    assert client.put("/api/teams/me", json={"email": "PAT@example.test", "name": "Pat"}).status_code == 200
    state["signed_in"] = False
    assert client.put("/api/teams/me", json={"email": "someone.else@example.test"}).status_code == 200
