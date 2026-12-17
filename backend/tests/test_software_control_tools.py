"""End-to-end tests for smart sheet deletion and comprehensive software-control assistant tools."""
from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

import agent_tokens
import agent_tools
import config
import main
import otp_users
import store
from conftest import TEST_ROSTER


def _make_pdf_bytes(num_pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(num_pages):
        writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    import google_ai_account
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(config, "AGENT_TOKEN", "ext-agent-secret-token-0123456789")
    monkeypatch.setattr(config, "AUTH_TOKEN", "srv-secret-token")
    monkeypatch.setattr(otp_users, "roster", lambda: dict(TEST_ROSTER))
    monkeypatch.setattr(config, "ROSTER", dict(TEST_ROSTER))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    mem: dict = {}
    google_ai_account.set_memory_only_for_tests(mem)
    google_ai_account.sign_in_with_cli_session("antigravity_cli", email="manager@example.test")

    (tmp_path / "projects").mkdir(parents=True, exist_ok=True)
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    orig_client = httpx.Client
    asgi_client = TestClient(main.app, raise_server_exceptions=False)
    asgi_client.cookies.clear()

    def _asgi_dispatch(request: httpx.Request) -> httpx.Response:
        r = asgi_client.request(
            request.method,
            str(request.url),
            headers=dict(request.headers),
            content=request.read(),
        )
        return httpx.Response(r.status_code, headers=r.headers, content=r.content)

    monkeypatch.setattr(httpx, "Client", lambda **kw: orig_client(transport=httpx.MockTransport(_asgi_dispatch), **kw))

    rec = store.create_project("Oak Ridge Annex", owner="Pat Manager")
    pid = rec["id"]

    from modules.estimator_guide import pipeline
    from modules.estimator_guide.model import WorksheetModel

    pipeline.save_model(pid, WorksheetModel(project_id=pid, project_name="Oak Ridge Annex"), by="Pat Manager")

    # Seed a 1-page plan PDF and a 3-page plan PDF
    single_pdf = _make_pdf_bytes(1)
    multi_pdf = _make_pdf_bytes(3)
    main.ingest_source_bytes(pid, [("A101.pdf", single_pdf), ("ArchSet.pdf", multi_pdf)])

    # Seed annotations with a custom sheet name on page 2 and an accepted shape on page 3 of ArchSet.pdf
    ann = main._read_annotations(pid)
    ann["sheet_names"] = {"ArchSet.pdf#2": "Level 1 Plan"}
    ann["conditions"] = [{"id": "c1", "finish_tag": "CPT-01", "flooring_type": "carpet"}]
    ann["shapes"] = [
        {
            "id": "shp-1",
            "gid": "g1",
            "sheet_id": "ArchSet.pdf#3",
            "condition_id": "c1",
            "measure_role": "floor_area",
            "verts_norm": [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]],
            "computed": {"area_sf": 120.0},
            "origin": {"reviewed": True},
        }
    ]
    main._write_annotations(pid, ann, server_state=True)

    turn_tok = agent_tokens.mint_turn("Pat Manager")
    ext_hdr = {"X-Spline-Agent-Token": "ext-agent-secret-token-0123456789"}
    client = TestClient(main.app, raise_server_exceptions=False)
    client.cookies.clear()
    try:
        yield {
            "pid": pid,
            "turn_token": turn_tok,
            "ext_hdr": ext_hdr,
            "client": client,
            "tmp_path": tmp_path,
            "revisions": {},
        }
    finally:
        google_ai_account.forget(clear_config=True)
        google_ai_account.set_memory_only_for_tests(None)


def _run_turn_tool(env_data: dict, name: str, args: dict | None = None) -> dict:
    return agent_tools.run_tool_v1(
        env_data["pid"],
        name,
        args or {},
        "http://testserver",
        env_data["turn_token"],
        revisions=env_data.setdefault("revisions", {}),
    )


def test_list_and_delete_sheets_workflow(env):
    pid = env["pid"]

    listed = _run_turn_tool(env, "list_sheets")
    assert not listed.get("is_error"), listed
    names = {s["name"] for s in listed["json"]["sheets"]}
    assert {"A101.pdf", "ArchSet.pdf"} <= names

    # 1. Partial delete on multi-page PDF by custom sheet name remaps remaining pages
    res_partial = _run_turn_tool(env, "delete_sheets", {"sheets": ["Level 1 Plan"]})
    assert not res_partial.get("is_error"), res_partial
    out_p = res_partial["json"]
    assert out_p["ok"] is True
    assert out_p["edited_files"] and out_p["edited_files"][0]["deleted_pages"] == [2]
    new_multi = out_p["edited_files"][0]["new_file"]
    assert new_multi

    # Former page 3 moved to page 2 of new_multi
    ann = main._read_annotations(pid)
    assert ann["shapes"][0]["sheet_id"] == f"{new_multi}#2"

    # 2. Refuses deleting sheet carrying takeoff unless drop_takeoff=True
    with pytest.raises(agent_tools.ToolError, match="carries 1 takeoff item"):
        _run_turn_tool(env, "delete_sheets", {"sheets": [f"{new_multi}#2"]})

    # 3. Single-page PDF removed cleanly by stem ("A101") with restore token, then restored
    res_single = _run_turn_tool(env, "delete_sheets", {"sheets": ["A101"]})
    assert not res_single.get("is_error"), res_single
    assert res_single["json"]["removed_files"] == ["A101.pdf"]
    tok = res_single["json"]["restore_tokens"][0]["token"]

    res_restore = _run_turn_tool(env, "restore_document", {"token": tok})
    assert not res_restore.get("is_error"), res_restore
    assert any(s.get("name") == "A101.pdf" for s in res_restore["json"]["source_files"])

    # 4. Delete all active sheets with drop_takeoff=True clears everything
    res_all = _run_turn_tool(env, "delete_sheets", {"all": True, "drop_takeoff": True})
    assert not res_all.get("is_error"), res_all
    listed_after = _run_turn_tool(env, "list_sheets")
    assert listed_after["json"]["sheets"] == []


def test_software_control_tools_execute_with_turn_token(env):
    pid = env["pid"]

    # Sheet rename & void
    r_name = _run_turn_tool(env, "rename_sheet", {"sheet_id": "A101.pdf", "name": "Floor Plan West"})
    assert not r_name.get("is_error"), r_name
    r_void = _run_turn_tool(env, "void_sheet", {"sheet_id": "A101.pdf", "void": True, "reason": "Superseded"})
    assert not r_void.get("is_error"), r_void
    assert len(r_void["json"]["voided"]) == 1

    # Project metadata controls
    assert not _run_turn_tool(env, "set_project_status", {"status": "submitted", "reason": "Test"}).get("is_error")
    assert not _run_turn_tool(env, "set_bid_date", {"bid_due_date": "2027-01-15"}).get("is_error")
    assert not _run_turn_tool(env, "set_takeoff_mode", {"mode": "quick"}).get("is_error")
    assert not _run_turn_tool(env, "set_project_address", {"address": "100 Main St"}).get("is_error")
    assert not _run_turn_tool(env, "set_gc_contact", {"gc": "Beacon Builders", "gc_email": "bids@beacon.example"}).get("is_error")
    assert not _run_turn_tool(env, "set_project_status", {"status": "in_review"}).get("is_error")

    # Overlaps & bid snapshots
    assert not _run_turn_tool(env, "list_overlaps").get("is_error")
    snap = _run_turn_tool(env, "save_bid_snapshot", {"name": "Baseline v1"})
    assert not snap.get("is_error"), snap
    assert _run_turn_tool(env, "list_bid_snapshots")["json"]["snapshots"]

    # Decisions: raise one then answer and promote to RFI
    dec = _run_turn_tool(
        env,
        "raise_decision",
        {
            "title": "Clarify transition strip type?",
            "options": [
                {"key": "A", "label": "Rubber reducer"},
                {"key": "B", "label": "Aluminum threshold"},
            ],
            "citations": [{"sheet_id": "A101.pdf#1", "text": "Transition detail at corridor"}],
            "carried": "A",
        },
    )
    assert not dec.get("is_error"), dec
    qid = dec["json"]["question"]["id"]
    ans = _run_turn_tool(env, "answer_decision", {"qid": qid, "choice": "B", "note": "Per detail"})
    assert not ans.get("is_error"), ans
    rfi = _run_turn_tool(env, "promote_decision_to_rfi", {"qid": qid, "recipient": "gc"})
    assert not rfi.get("is_error"), rfi
    assert rfi["json"].get("rfi_id")

    # Workspace control tools (scoped=False) via manager turn token
    suites = _run_turn_tool(env, "list_company_suites")
    assert not suites.get("is_error"), suites
    set_s = _run_turn_tool(env, "set_company_suites", {"on": ["flooring"]})
    assert not set_s.get("is_error"), set_s

    cond = _run_turn_tool(
        env,
        "save_condition_library_entry",
        {"entry": {"tag": "LVT-9", "trade": "flooring", "measure_kind": "area", "name": "LVT Flooring"}},
    )
    assert not cond.get("is_error"), cond

    prov = _run_turn_tool(env, "get_ai_provider_status")
    assert not prov.get("is_error"), prov
    cfg = _run_turn_tool(env, "configure_ai_provider", {"model": "gemini-3.1-pro"})
    assert not cfg.get("is_error"), cfg

    comp = _run_turn_tool(env, "update_company_settings", {"settings": {"tax_rate": 0.0}})
    assert not comp.get("is_error"), comp

    cbackup = _run_turn_tool(env, "get_cloud_backup_status")
    assert not cbackup.get("is_error"), cbackup
    _ = pid


def test_external_agent_token_still_blocked_on_restricted_routes(env):
    pid = env["pid"]
    c = env["client"]
    hdr = env["ext_hdr"]

    checks = [
        ("POST", f"/api/projects/{pid}/sheets/void", {"sheet_id": "A101.pdf", "void": True}),
        ("PUT", f"/api/projects/{pid}/overlaps/fake-key/review", {"status": "open", "note": "nope"}),
        ("POST", f"/api/projects/{pid}/bid-snapshots", {"name": "Ext"}),
        ("PATCH", f"/api/projects/{pid}/questions/q1", {"choice": "A"}),
        ("POST", f"/api/projects/{pid}/owner", {"owner": "Sam Estimator"}),
        ("POST", f"/api/projects/{pid}/accept-link", None),
        ("POST", "/api/settings", {"tax_rate": 0.0}),
        ("POST", "/api/library/conditions", {"finish_tag": "X", "trade": "flooring"}),
        ("PUT", "/api/settings/assistant-provider", {"provider": "google_vertex"}),
        ("POST", "/api/workspace/cloud-backup/settings", {"enabled": False}),
        ("GET", "/api/workspace/export", None),
    ]
    for method, url, payload in checks:
        kwargs = {"json": payload} if payload is not None else {}
        resp = c.request(method, url, headers=hdr, **kwargs)
        assert resp.status_code == 403, f"expected 403 on {method} {url}, got {resp.status_code}: {resp.text}"
