"""The Inbox: job mail from connected mailboxes, stored with its attachments, tied to the RFI it answers, read by
job-mail parsing, and served to the page and the agent."""
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

import config
import inbox
import main
import store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path / "projects")
    return TestClient(main.app)


WAITING = [{"id": 7, "provider_id": "4ef9a417-0000", "from": "PM <pm@gc.example.test>", "to": ["r-abc@inbox.example.test"],
            "cc": [], "subject": "RE: RFI-003 SC-1 sealer", "received_at": "2026-10-20T01:00:00Z",
            "text": "Use Ashford Formula, no moisture mitigation.\n\nOn Mon, Oct 19, 2026 Dana wrote:\n> SC-1 is scheduled with no product",
            "authentication": {"dkim": "pass"}, "thread": {"kind": "rfi", "project_id": "pf-col", "ref_id": "rfi_3"},
            "attachments": [{"id": "att1", "filename": "SC-1 data.pdf", "content_type": "application/pdf", "size": 15, "inline": False},
                            {"id": "logo", "filename": "logo.png", "content_type": "image/png", "size": 900, "inline": True}]}]


def _store(msg: dict, files: dict | None = None) -> str:
    """A message stored as a connected mailbox stores it (mailboxes/sync.store_message's row)."""
    import time
    import uuid
    mid = "msg_" + uuid.uuid4().hex[:16]
    stored = []
    for name, data in (files or {}).items():
        folder = inbox.root() / "files" / mid
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
        stored.append({"name": name, "content_type": "application/pdf", "size": len(data), "stored": name})
    thread = msg.get("thread") or {}
    with inbox.connection() as conn:
        conn.execute("INSERT INTO messages (id, provider_id, received_at, stored_at, from_addr, to_json, cc_json, subject,"
                     " body, thread_kind, project_id, ref_id, files_json, authenticated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (mid, msg["provider_id"], msg["received_at"], time.time(), msg["from"], json.dumps(msg["to"]),
                      json.dumps(msg["cc"]), msg["subject"], msg["text"], thread.get("kind"), thread.get("project_id"),
                      thread.get("ref_id"), json.dumps(stored), 1))
    return mid


def test_stored_mail_is_listed_with_its_files_and_served(client):
    _store(dict(WAITING[0]), {"SC-1 data.pdf": b"%PDF-1.7 data"})
    listing = client.get("/api/inbox").json()
    assert listing["unread"] == 1 and "address" not in listing          # no company inbox address (hidden)
    m = listing["messages"][0]
    assert m["thread"] == {"kind": "rfi", "project_id": "pf-col", "ref_id": "rfi_3"} and m["authenticated"] is True
    assert m["files"] == [{"name": "SC-1 data.pdf", "content_type": "application/pdf", "size": 13}]
    full = client.get(f"/api/inbox/{m['id']}").json()
    assert "Ashford Formula" in full["body"]
    f = client.get(f"/api/inbox/{m['id']}/files/SC-1 data.pdf")
    assert f.status_code == 200 and f.content.startswith(b"%PDF")
    assert client.get(f"/api/inbox/{m['id']}/files/../../inbox.sqlite3").status_code == 404


def test_read_archive_and_the_rfi_replies_view(client, monkeypatch):
    mid = _store(dict(WAITING[0]))
    assert client.patch(f"/api/inbox/{mid}", json={"read": True}).json()["read"] is True
    assert client.get("/api/inbox/unread").json() == {"unread": 0}
    replies = client.get("/api/projects/pf-col/inbox-replies").json()["replies"]
    assert list(replies) == ["rfi_3"] and replies["rfi_3"][0]["id"] == mid
    client.patch(f"/api/inbox/{mid}", json={"archived": True})
    assert client.get("/api/inbox").json()["messages"] == []
    assert len(client.get("/api/inbox?archived=true").json()["messages"]) == 1


def test_the_assistant_reads_new_mail_and_suggests_the_rfi_resolution(client, monkeypatch):
    mid = _store(dict(WAITING[0]))
    seen = {}

    def ask(content, kind="triage", instructions=""):
        seen["content"] = content
        return {"category": "rfi_answer", "summary": "The GC says SC-1 is Ashford Formula with no moisture mitigation.",
                "action": "Apply the answer to RFI-003 and price Ashford Formula.", "resolution": "SC-1: Ashford Formula; no moisture mitigation.",
                "answers_rfi": True}
    monkeypatch.setattr(inbox, "_ask", ask)
    t = inbox.triage(mid)
    assert t["category"] == "rfi_answer" and "Ashford" in t["resolution"]
    assert "SC-1 is scheduled with no product" not in seen["content"]   # the quoted original is cut
    assert inbox.get_message(mid)["triage"]["answers_rfi"] is True


def test_there_is_no_company_inbox_collector():
    """Owner decision: the company inbox is hidden until the platform offers it; no client code calls for it."""
    assert not hasattr(inbox, "sync_once") and not hasattr(inbox, "address")


def test_each_message_triage_runs_once_when_cached(client, monkeypatch):
    mid = _store(dict(WAITING[0]))
    calls = []

    def fake_ask(content, kind="triage", instructions="", project_id=""):
        calls.append(mid)
        return {"category": "rfi_answer", "summary": "s", "action": "a", "resolution": "", "answers_rfi": False}

    monkeypatch.setattr(inbox, "_ask", fake_ask)
    assert inbox.triage(mid)["category"] == "rfi_answer"
    assert inbox.triage(mid)["category"] == "rfi_answer"
    assert calls == [mid]


def test_the_list_says_how_many_there_are_when_it_shows_only_the_newest(client):
    """A page that loads the newest N must be able to say it is N of M, and ask for more (the Inbox's Show older mail)."""
    for i in range(7):
        _store({**WAITING[0], "provider_id": f"bulk-{i}", "received_at": f"2026-10-0{i + 1}T12:00:00Z"})
    shown = client.get("/api/inbox?limit=3").json()
    assert len(shown["messages"]) == 3 and shown["total"] == 7 and shown["unread"] == 7
    assert [m["received_at"][:10] for m in shown["messages"]] == ["2026-10-07", "2026-10-06", "2026-10-05"]   # newest first
    assert client.get("/api/inbox?limit=500").json()["total"] == 7
    inbox.mark(shown["messages"][0]["id"], archived=True)
    assert client.get("/api/inbox?limit=3").json()["total"] == 6                 # archived mail is not in the all-mail count
    assert client.get("/api/inbox?archived=true").json()["total"] == 7           # archived=true ADDS the archived
    only = client.get("/api/inbox?archived_only=true").json()                    # the Archived view: only the archived
    assert only["total"] == 1 and [m["archived"] for m in only["messages"]] == [True]
