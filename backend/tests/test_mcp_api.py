"""mcp_api.py: the app's side of the opentakeoff MCP server.

Pinned here: discovery answers without auth and names nothing private; only a person connects an agent (never an agent
token); the per-install token acts as the add-only agent principal FOR that person and dies on disconnect; the local
app's discovery file is 0600 and keeps the token across a restart on a new port; every agent tool is listed with a
stage; a tool run goes through agent_tools.run_tool_v1 with a turn token minted for the person and revoked after; the
confirm-first flag, the wrong-sheet guard and exact-action approvals answer as the Assistant's do.
"""
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

import agent_tokens
import agent_tools
import config
import main
import mcp_api
import otp_users
import store
from conftest import TEST_ROSTER


@pytest.fixture
def ws(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(store, "PROJECTS_DIR", projects)
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(otp_users, "ROLES", tuple(set(TEST_ROSTER.values())))
    otp_users.save([{"email": f"{n.split()[0].lower()}@acme.test", "name": n, "role": r, "pw": ""}
                    for n, r in TEST_ROSTER.items()])
    (projects / "p1").mkdir()
    (projects / "p1" / "project.json").write_text(json.dumps({"id": "p1", "name": "Fictional Clinic", "owner": "Pat Manager"}))
    return TestClient(main.app)


def _agent(client, token):
    client.cookies.clear()
    return {"X-Spline-Agent-Token": token, "X-OTP-Connector": "opentakeoff-mcp/test"}   # the official connector (connectors.py)


def test_hello_needs_no_sign_in_and_names_nothing(ws):
    ws.cookies.clear()
    r = ws.get("/api/mcp/hello")
    assert r.status_code == 200
    assert r.json() == {"app": "opentakeoff", "mcp_api": 1, "local": False}


def test_connect_mints_a_personal_token_and_disconnect_revokes_it(ws):
    assert ws.get("/api/mcp/connect").json()["connected"] is False
    r = ws.post("/api/mcp/connect")
    assert r.status_code == 200
    body = r.json()
    token = body["token"]
    assert token.startswith(agent_tokens.TOKEN_PREFIX)
    assert body["install"]["claude_code"].endswith("npx -y opentakeoff-mcp")
    assert "--scope user" in body["install"]["claude_code"]
    assert "OPENTAKEOFF_URL" in body["install"]["claude_code"]          # hosted: the URL rides the install
    assert token not in json.dumps(body["install"])                      # never inside a command
    session = dict(ws.cookies)
    who = ws.get("/api/mcp/whoami", headers=_agent(ws, token)).json()
    assert who["acting_for"] == "Pat Manager" and who["personal"] is True
    # an agent token cannot mint or revoke tokens
    assert ws.post("/api/mcp/connect", headers=_agent(ws, token)).status_code == 403
    assert ws.delete("/api/mcp/connect", headers=_agent(ws, token)).status_code == 403
    for k, v in session.items():
        ws.cookies.set(k, v)
    assert ws.get("/api/mcp/connect").json()["connected"] is True
    assert ws.delete("/api/mcp/connect").json() == {"connected": False, "revoked": True}
    assert ws.get("/api/mcp/whoami", headers=_agent(ws, token)).status_code == 401


def test_person_routes_refuse_the_agent_and_agent_routes_refuse_the_person(ws):
    token = agent_tokens.mint("Sam Estimator")
    assert ws.get("/api/mcp/tools").status_code == 403          # a person's session is not the MCP
    assert ws.get("/api/mcp/connect", headers=_agent(ws, token)).status_code == 403


def test_local_app_writes_a_private_discovery_file_that_survives_a_new_port(ws, monkeypatch):
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_LOCAL_PORT", "8765")
    r = ws.post("/api/mcp/connect")
    assert r.status_code == 200
    body = r.json()
    assert "OPENTAKEOFF_URL" not in body["install"]["claude_code"]   # local: no URL, no secret in the command
    path = mcp_api.discovery_path()
    assert body["discovery_file"] == str(path)
    data = json.loads(path.read_text())
    assert data["agent_token"] == body["token"] and data["app"] == "opentakeoff" and data["mcp_api"] == 1
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    monkeypatch.setenv("OTP_LOCAL_PORT", "9123")
    mcp_api.publish_on_startup()
    again = json.loads(path.read_text())
    assert again["url"] == "http://127.0.0.1:9123" and again["agent_token"] == body["token"]
    ws.delete("/api/mcp/connect")
    assert "agent_token" not in json.loads(path.read_text())


def test_a_restart_replaces_a_token_the_app_no_longer_accepts_for_the_local_seat(ws, monkeypatch):
    """Review 2026-12-03: after a restart the discovery file held an agent token the app rejected, so every MCP call got
    401 until a signed-in person clicked Connect. The local app's start now puts a good token in its place."""
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_LOCAL_PORT", "8765")
    monkeypatch.setenv("OTP_LOCAL_USER_NAME", "Pat Manager")
    url = "http://127.0.0.1:8765"
    mcp_api.publish_discovery(url, "spl_stale-token-the-app-never-minted")
    mcp_api.publish_on_startup()
    fresh = mcp_api._discovered_token(url)
    assert fresh and fresh != "spl_stale-token-the-app-never-minted"
    assert json.loads(mcp_api.discovery_path().read_text())["agent_token"] == fresh
    assert ws.get("/api/mcp/whoami", headers=_agent(ws, fresh)).json()["acting_for"] == "Pat Manager"
    # a good token is left alone across another restart
    mcp_api.publish_on_startup()
    assert mcp_api._discovered_token(url) == fresh
    # disconnected: the token is gone from the file and a restart mints none
    mcp_api.publish_discovery(url, keep_token=False)
    mcp_api.publish_on_startup()
    assert mcp_api._discovered_token(url) == ""
    # never in the hosted app
    monkeypatch.delenv("OTP_LOCAL")
    mcp_api.publish_discovery(url, "spl_stale-again")
    assert mcp_api._refresh_stale_token(url) is False and mcp_api._discovered_token(url) == "spl_stale-again"


def test_the_local_seat_token_alone_re_mints_for_the_mcp_server_and_nothing_else_does(ws, monkeypatch):
    """The MCP server's re-mint path (mcp/app/client.js remintLocal): POST /api/mcp/connect from loopback with this
    computer's local seat token, no signed-in browser. A wrong or missing seat token, or an agent token, is refused."""
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_LOCAL_PORT", "8765")
    monkeypatch.setenv("OTP_LOCAL_USER_NAME", "Pat Manager")
    monkeypatch.setenv("OTP_LOCAL_TOKEN", "seat-secret-for-tests")
    ws.cookies.clear()
    assert ws.post("/api/mcp/connect", headers={"X-OTP-Local-Token": "wrong"}).status_code == 401
    assert ws.post("/api/mcp/connect").status_code == 401
    r = ws.post("/api/mcp/connect", headers={"X-OTP-Local-Token": "seat-secret-for-tests"})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    assert mcp_api._discovered_token("http://127.0.0.1:8765") == token
    assert ws.post("/api/mcp/connect", headers=_agent(ws, token)).status_code in (401, 403)


def _bundle(tmp_path, name="mcp"):
    d = tmp_path / name
    d.mkdir()
    (d / "index.js").write_text("// fictional")
    return d


def _toml(text):
    import tomllib
    return tomllib.loads(text)["mcp_servers"]["opentakeoff"]


def test_the_desktop_bundle_is_offered_when_the_shell_ships_one(ws, monkeypatch, tmp_path):
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.delenv("OTP_NODE", raising=False)
    # run from source, the checkout's own connector is the copy offered (ISSUE-02: the npm package cannot reach the app)
    src = ws.get("/api/mcp/connect").json()["install"].get("bundled")
    assert src is None or src["entry"].replace("\\", "/").endswith("mcp/index.js")
    d = _bundle(tmp_path)
    monkeypatch.setenv("OTP_MCP_BUNDLE_DIR", str(d))
    install = ws.get("/api/mcp/connect").json()["install"]
    entry = str(d / "index.js")
    # no OTP_NODE: node from PATH. Every format runs the bundled copy (the npm package has no premium tools), and
    # Claude Code adds it for the user, not only the folder the command ran in.
    b = install["bundled"]
    assert b["claude_code"] == f"claude mcp add --scope user opentakeoff -- node {entry}"
    assert b["json_config"] == {"mcpServers": {"opentakeoff": {"command": "node", "args": [entry]}}}
    assert _toml(b["codex"]) == {"command": "node", "args": [entry]}
    assert "npx" not in b["codex"] and "npx" not in json.dumps(b["json_config"])
    # the npm package stays as the open-source alternative
    assert install["claude_code"] == "claude mcp add --scope user opentakeoff -- npx -y opentakeoff-mcp"
    assert _toml(install["codex"]) == {"command": "npx", "args": ["-y", "opentakeoff-mcp"]}


def test_without_a_bundle_every_snippet_is_the_npm_package(ws, monkeypatch):
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setattr(mcp_api, "bundle_entry", lambda: None)
    install = ws.get("/api/mcp/connect").json()["install"]
    assert "bundled" not in install
    assert install["claude_code"] == "claude mcp add --scope user opentakeoff -- npx -y opentakeoff-mcp"
    assert _toml(install["codex"]) == {"command": "npx", "args": ["-y", "opentakeoff-mcp"]}
    assert install["json_config"] == {"mcpServers": {"opentakeoff": {"command": "npx", "args": ["-y", "opentakeoff-mcp"]}}}


def test_a_hosted_install_carries_its_env_in_every_format(ws):
    install = ws.post("/api/mcp/connect").json()["install"]
    assert install["claude_code"].startswith("claude mcp add --scope user opentakeoff -e OPENTAKEOFF_URL=")
    t = _toml(install["codex"])
    assert t["command"] == "npx" and set(t["env"]) == {"OPENTAKEOFF_URL", "OPENTAKEOFF_AGENT_TOKEN"}
    assert install["json_config"]["mcpServers"]["opentakeoff"]["env"] == t["env"]


def test_the_bundle_runs_on_the_node_the_shell_ships(ws, monkeypatch, tmp_path):
    monkeypatch.setenv("OTP_LOCAL", "1")
    d = _bundle(tmp_path, "app resources")                      # a space in the bundle path too
    node = tmp_path / "runtime dir" / "bin" / "node"
    monkeypatch.setenv("OTP_MCP_BUNDLE_DIR", str(d))
    monkeypatch.setenv("OTP_NODE", str(node))
    b = ws.get("/api/mcp/connect").json()["install"]["bundled"]
    assert b["node"] == str(node)
    assert b["claude_code"] == f"claude mcp add --scope user opentakeoff -- '{node}' '{d / "index.js"}'"
    assert b["json_config"]["mcpServers"]["opentakeoff"] == {"command": str(node), "args": [str(d / "index.js")]}
    assert _toml(b["codex"]) == {"command": str(node), "args": [str(d / "index.js")]}


def test_a_mac_app_path_with_spaces_survives_a_shell_toml_and_json(ws, monkeypatch):
    import shlex
    monkeypatch.setenv("OTP_LOCAL", "1")
    res = "/Applications/Open Takeoff's $HOME.app/Contents/Resources/resources"
    entry, node = f"{res}/mcp-server/index.js", f"{res}/node/bin/node"
    monkeypatch.setattr(mcp_api, "bundle_entry", lambda: entry)
    monkeypatch.setenv("OTP_NODE", node)
    b = ws.get("/api/mcp/connect").json()["install"]["bundled"]
    # a POSIX shell splits the command back to the exact paths: nothing expands, the apostrophe survives
    assert shlex.split(b["claude_code"]) == ["claude", "mcp", "add", "--scope", "user", "opentakeoff", "--", node, entry]
    assert _toml(b["codex"]) == {"command": node, "args": [entry]}
    assert json.loads(json.dumps(b["json_config"]))["mcpServers"]["opentakeoff"] == {"command": node, "args": [entry]}


def test_a_windows_bundle_path_with_spaces_is_quoted_and_kept_exact(ws, monkeypatch):
    monkeypatch.setenv("OTP_LOCAL", "1")
    entry = r"C:\Program Files\OpenTakeoff\resources\mcp\index.js"
    node = r"C:\Program Files\OpenTakeoff\resources\node\node.exe"
    monkeypatch.setattr(mcp_api, "bundle_entry", lambda: entry)
    monkeypatch.setenv("OTP_NODE", node)
    r = ws.get("/api/mcp/connect")
    b = r.json()["install"]["bundled"]
    assert b["claude_code"] == f'claude mcp add --scope user opentakeoff -- "{node}" "{entry}"'
    assert b["json_config"]["mcpServers"]["opentakeoff"] == {"command": node, "args": [entry]}
    # the TOML and the JSON a person pastes escape each backslash, and read back to the exact path
    assert _toml(b["codex"]) == {"command": node, "args": [entry]}
    assert '"C:\\\\Program Files\\\\OpenTakeoff' in r.text
    assert json.loads(json.dumps(b["json_config"]))["mcpServers"]["opentakeoff"]["command"] == node


def test_every_agent_tool_is_listed_with_a_stage(ws):
    token = agent_tokens.mint("Pat Manager")
    body = ws.get("/api/mcp/tools", headers=_agent(ws, token)).json()
    names = [t["name"] for t in body["tools"]]
    # every tool but One-Click's flood fill, which the agent surface does not list (open-source gates it too)
    listed = {t["name"] for t in agent_tools.TOOLS} - set(agent_tools.GATED_TOOLS)
    assert body["total"] == len(listed) == len(names) == len(set(names))
    assert set(names) == listed
    assert {t["stage"] for t in body["tools"]} <= {"setup", "measure", "revise", "handoff"}
    by = {t["name"]: t for t in body["tools"]}
    assert by["apply_estimate_template"]["require"]
    assert by["list_projects"]["scoped"] is False
    assert by["get_sheet_image"]["stage"] == "setup"
    assert by["floor_takeoff"]["stage"] == "measure"
    assert by["revise_proposal"]["stage"] == "measure"    # a takeoff corrects its own proposals as it measures
    assert by["set_scale"]["stage"] == "setup"            # the scale comes before any measuring (live 2026-11-27)
    assert by["correct_record"]["stage"] == "revise"
    assert by["export_takeoff"]["stage"] == "handoff"
    for t in body["tools"]:
        assert t["input_schema"]["type"] == "object", t["name"]


def test_run_goes_through_run_tool_v1_with_a_turn_token_revoked_after(ws, monkeypatch):
    token = agent_tokens.mint("Sam Estimator")
    seen = {}

    def fake(project_id, name, args, base_url, tok, attachments=None, revisions=None):
        seen.update(project_id=project_id, name=name, args=args, token=tok, revisions=revisions)
        assert agent_tokens.lookup(tok) == "Sam Estimator"        # live during the call
        return {"json": {"ok": True}}

    monkeypatch.setattr(agent_tools, "run_tool_v1", fake)
    r = ws.post("/api/mcp/tools/read_sheet_text", json={"project_id": "p1", "arguments": {"sheet_id": "a.pdf#1"}},
                headers={**_agent(ws, token), "X-OTP-MCP-Session": "s1"})
    assert r.json() == {"is_error": False, "json": {"ok": True}}
    assert seen["token"].startswith(agent_tokens.TURN_PREFIX) and seen["token"] != token
    assert agent_tokens.lookup(seen["token"]) is None              # revoked when the call ended
    assert seen["args"] == {"sheet_id": "a.pdf#1"}
    first = seen["revisions"]
    ws.post("/api/mcp/tools/read_sheet_text", json={"project_id": "p1", "arguments": {}},
            headers={**_agent(ws, token), "X-OTP-MCP-Session": "s1"})
    assert seen["revisions"] is first                              # one session keeps what it read


def test_run_refusals_read_like_the_assistants(ws, monkeypatch):
    token = agent_tokens.mint("Pat Manager")
    h = _agent(ws, token)
    assert ws.post("/api/mcp/tools/no_such_tool", json={}, headers=h).status_code == 404
    r = ws.post("/api/mcp/tools/read_sheet_text", json={"arguments": {}}, headers=h).json()
    assert r["is_error"] and "project_id" in r["error"]
    # the confirm-first flag: run_tool_v1's own refusal, unchanged
    r = ws.post("/api/mcp/tools/apply_estimate_template", json={"project_id": "p1", "arguments": {"template_id": "t"}},
                headers=h).json()
    assert r["is_error"] and "ask the person first" in r["error"]
    from agent_core import guards
    monkeypatch.setattr(guards, "wrong_floor_sheet", lambda pid, name, args: "floor_takeoff: that is a ceiling plan")
    r = ws.post("/api/mcp/tools/floor_takeoff", json={"project_id": "p1", "arguments": {"sheet_id": "x"}}, headers=h).json()
    assert r == {"is_error": True, "error": "floor_takeoff: that is a ceiling plan", "guard": "wrong_sheet"}


def test_schema_invalid_arguments_are_refused_before_anything_runs(ws):
    """Ported from the legacy MCP server's conformance (its -32602 surface): the new server validates nothing itself,
    so the app's run route refuses arguments outside a tool's schema, naming the field, before any route is called."""
    h = _agent(ws, agent_tokens.mint("Pat Manager"))
    cases = [("get_sheet_image", {"sheet_id": "s", "px": 50}, "px"), ("find_text", {"sheet_id": "s", "q": ""}, "q"),
             ("trace_room", {"sheet_id": "s", "seed_norm": [0.5]}, "seed_norm"),
             ("propose_takeoff", {"shapes": []}, "shapes"), ("withdraw_proposal", {"shape_ids": []}, "shape_ids"),
             ("add_condition", {}, "tag"), ("log_correction", {"corrections": []}, "corrections"),
             ("record_addendum", {"files": ["a.pdf"], "kind": "memo"}, "kind"), ("create_rfi", {}, "title"),
             ("scope_merge", {"keep_id": "x", "drop_ids": []}, "drop_ids"),
             ("export_takeoff", {"format": "exe"}, "format"), ("export_dxf", {"units": "yd"}, "units"),
             ("annotate", {}, "sheet_id")]
    for name, args, field in cases:
        r = ws.post(f"/api/mcp/tools/{name}", json={"project_id": "p1", "arguments": args}, headers=h).json()
        assert r["is_error"] is True, name
        assert r["error"].startswith(f"{name}: arguments") and field in r["error"], (name, r["error"])


def test_an_exact_action_approval_answers_with_the_review_link(ws, monkeypatch):
    token = agent_tokens.mint("Pat Manager")

    def pending(*a, **kw):
        raise agent_tools.ApprovalRequired({"message": "No action ran.", "approval": {"approval_id": "apr_1", "state": "pending"}})

    monkeypatch.setattr(agent_tools, "run_tool_v1", pending)
    r = ws.post("/api/mcp/tools/scope_merge", json={"project_id": "p1", "arguments": {"keep_id": "a", "drop_ids": ["b"]}},
                headers=_agent(ws, token)).json()
    assert r["state"] == "awaiting_approval" and r["is_error"] is False
    assert r["review_url"].endswith("/approvals/p1/apr_1")
    assert "apr_1" in r["message"] and "nothing ran" in r["message"]


def test_a_real_read_tool_runs_end_to_end_over_loopback(ws, monkeypatch):
    """list_projects through the real run_tool_v1 and the real route, the loopback bound to this app in-process."""
    token = agent_tokens.mint("Pat Manager")
    import agent_runtime.transport as transport

    def factory(**_):
        c = TestClient(main.app)
        c.cookies.clear()
        return c

    monkeypatch.setattr(transport, "client_factory", lambda: factory)
    r = ws.post("/api/mcp/tools/list_projects", json={"arguments": {}}, headers=_agent(ws, token)).json()
    assert r["is_error"] is False, r
    assert "Fictional Clinic" in json.dumps(r["json"])


def test_stage_table_covers_known_names():
    assert mcp_api.stage_of("propose_candidates") == "measure"
    assert mcp_api.stage_of("withdraw_proposal") == "measure"
    assert mcp_api.stage_of("set_scale") == "setup" and mcp_api.stage_of("draft_company_setup") == "setup"
    assert mcp_api.stage_of("set_bid_terms") == "revise" and mcp_api.stage_of("draft_proposal_email") == "handoff"
    assert mcp_api.stage_of("export_bidsheet") == "handoff"
    assert mcp_api.stage_of("find_schedule") == "setup"
    assert mcp_api.stage_of("scope_duplicates") == "setup" and mcp_api.stage_of("scope_merge") == "revise"


def test_only_official_connector_drives_the_app(ws):
    import connectors
    token = ws.post("/api/mcp/connect").json()["token"]
    ws.cookies.clear()

    def call(name):
        h = {"X-Spline-Agent-Token": token, **({"X-OTP-Connector": name} if name else {})}
        return ws.get("/api/mcp/whoami", headers=h)

    assert call("opentakeoff-mcp/0.10.0").status_code == 200
    r = call("other-mcp/1.2")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "connector_not_approved"
    assert "Marketplace" not in r.json()["detail"]["message"]
    assert call("").status_code == 403
    assert connectors.name_of("OpenTakeoff-MCP/0.10.0") == "opentakeoff-mcp"


@pytest.mark.ka_signed_out_mcp
def test_mcp_needs_an_ai_sign_in_when_required(ws, monkeypatch):
    import google_ai_account
    token = ws.post("/api/mcp/connect").json()["token"]
    ws.cookies.clear()
    h = {"X-Spline-Agent-Token": token, "X-OTP-Connector": "opentakeoff-mcp/1.0.0"}
    monkeypatch.setenv("OTP_REQUIRE_SIGN_IN", "1")
    monkeypatch.setattr(google_ai_account, "signed_in", lambda: False)
    r = ws.get("/api/mcp/whoami", headers=h)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "ai_sign_in_required"
    assert "Sign in to Google" in r.json()["detail"]["message"]
    asked = []
    monkeypatch.setattr(google_ai_account, "access_token", lambda *a, **k: asked.append(1) or "")
    monkeypatch.setattr(google_ai_account, "signed_in", lambda: True)
    for _ in range(3):
        assert ws.get("/api/mcp/whoami", headers=h).status_code == 200
    assert asked == [], "the per-call check reads the stored sign-in only: no token refresh"


def test_two_apps_keep_their_own_tokens_in_the_discovery_file(tmp_path, monkeypatch):
    # 2026-11-21: a test server restarting on 8772 replaced the token an agent on 8773 used
    import mcp_api
    monkeypatch.setenv("OPENTAKEOFF_HOME", str(tmp_path))
    a, b = "http://127.0.0.1:8773", "http://127.0.0.1:8772"
    mcp_api.publish_discovery(a, "t-8773")
    d = json.loads((tmp_path / "mcp.json").read_text())
    d["apps"][a]["pid"] = 4 if os.name == "nt" else 1          # the 8773 app is another running process (System / launchd)
    (tmp_path / "mcp.json").write_text(json.dumps(d))
    mcp_api.publish_discovery(b)                               # the second app starts: no token of its own yet
    d = json.loads((tmp_path / "mcp.json").read_text())
    assert d["apps"][a]["agent_token"] == "t-8773" and "agent_token" not in d["apps"][b]
    assert mcp_api._discovered_token(b) == "" and mcp_api._discovered_token(a) == "t-8773"
    mcp_api.publish_discovery(b, "t-8772")
    assert mcp_api._discovered_token(a) == "t-8773" and mcp_api._discovered_token(b) == "t-8772"
    mcp_api.publish_discovery("http://127.0.0.1:8774")         # 8772's process restarted on a new port: its token follows
    assert mcp_api._discovered_token("http://127.0.0.1:8774") == "t-8772" and mcp_api._discovered_token(a) == "t-8773"


def test_a_long_agent_note_keeps_a_short_label_and_the_whole_text_in_detail():
    import main
    long = ("100B / 111A open into (E) TRAINING at new/existing line: confirm new HM frame in existing wall, not "
            "existing door to remain. A611 frame TYPE column blank for all 100-series doors; carry HM frame F1.")
    label = main._note_label(long)
    assert len(label) <= main.NOTE_LABEL_MAX + 2 and label.endswith("…") and label.startswith("100B / 111A")
    assert main._note_label("short") == "short"


def test_a_condition_moves_to_another_trade_with_its_shapes_and_flooring_types_are_born_right(ws, monkeypatch):
    """FLOOR demo 2026-11-21: WB-1 base and TR-1 transition were created as AREA conditions in General, and there was no
    way over MCP to move a condition to its trade."""
    import config
    import main
    from conftest import put_ann
    token = ws.post("/api/mcp/connect").json()["token"]
    pid = ws.pid if hasattr(ws, "pid") else None
    if pid is None:
        import store
        pid = store.create_project("Trades", "", "", "")["id"]
    assert put_ann(ws, {"sheets": [], "conditions": [{"id": "c1", "finish_tag": "WB-1", "trade": "general", "work_package_id": "general",
                                                      "measure_kind": "area"}],
                        "shapes": [{"id": "s1", "sheet_id": "a.pdf", "condition_id": "c1", "measure_role": "linear",
                                    "verts_norm": [[0.1, 0.1], [0.2, 0.1]]}]}, pid).status_code == 200
    ws.cookies.clear()
    h = {"X-Spline-Agent-Token": token, "X-OTP-Connector": "opentakeoff-mcp/1.0.0"}
    r = ws.post(f"/api/projects/{pid}/canvas/agent-condition-trade", headers=h, json={"condition_id": "WB-1", "trade": "flooring"})
    assert r.status_code == 200, r.text
    assert r.json()["trade"] == "flooring" and r.json()["shapes_kept"] == 1
    doc = main._read_annotations(pid)
    c = next(c for c in doc["conditions"] if c["id"] == "c1")
    assert c["trade"] == "flooring" and c["work_package_id"] != "general"
    assert [s["condition_id"] for s in doc["shapes"]] == ["c1"]
    body = main.AddConditionBody(tag="TR-1", flooring_type="transition")
    main._condition_kind_from_type(body)
    assert body.measure_kind == "linear" and body.trade == "flooring"
    body = main.AddConditionBody(tag="LVT-1", flooring_type="lvt")
    main._condition_kind_from_type(body)
    assert body.measure_kind == "area" and body.trade == "flooring"


def test_a_writing_agent_call_shows_as_activity_on_the_project(ws, monkeypatch):
    """Demo 2026-11-21: the canvas shows "Your AI agent is working: placing shapes on A101" while agent writes land."""
    import mcp_api
    import store
    mcp_api._ACTIVITY.clear()
    pid = store.create_project("Activity", "", "", "")["id"]
    token = ws.post("/api/mcp/connect").json()["token"]
    assert ws.get(f"/api/projects/{pid}/agent-activity").json() == {"active": False}
    h = {"X-Spline-Agent-Token": token, "X-OTP-Connector": "opentakeoff-mcp/1.0.0"}
    c = ws
    cookies = dict(c.cookies)
    c.cookies.clear()
    c.post("/api/mcp/tools/propose_takeoff", headers=h, json={"project_id": pid, "arguments": {"shapes": [
        {"sheet_id": "A101.pdf", "condition_id": "x", "verts_norm": [[0.1, 0.1], [0.2, 0.1], [0.2, 0.2]]}]}})
    for k, v in cookies.items():
        c.cookies.set(k, v)
    a = c.get(f"/api/projects/{pid}/agent-activity").json()
    assert a["active"] and a["doing"] == "placing shapes" and a["sheet_id"] == "A101.pdf" and a["connector"] == "Your AI agent"
    mcp_api._ACTIVITY[pid]["at"] -= 60                       # 60 s later: no longer working
    assert c.get(f"/api/projects/{pid}/agent-activity").json() == {"active": False}


def test_rename_project_renames_through_the_apps_own_rename_route(ws, monkeypatch):
    """Founder test 2026-11-25: "there is no rename tool available through the OpenTakeoff API". rename_project is the
    board's Rename (PATCH /api/projects/{id}): only the name changes, the person's edit permission applies."""
    import agent_runtime.transport as transport

    def factory(**_):
        c = TestClient(main.app)
        c.cookies.clear()
        return c

    monkeypatch.setattr(transport, "client_factory", lambda: factory)
    spec = agent_tools.BY_NAME["rename_project"]
    assert (spec["method"], spec["path"], spec["body"], spec["kind"]) == ("PATCH", "/api/projects/{project_id}", ("name",), "write")
    assert spec["input_schema"]["required"] == ["name"]
    from agent_runtime import agent_routes
    # the rename's method only: DELETE /api/projects/{id} (delete the project) stays closed to the agent
    assert agent_routes.allowed("/api/projects/p1", "PATCH") and not agent_routes.allowed("/api/projects/p1", "DELETE")
    row = next(t for t in mcp_api.catalog() if t["name"] == "rename_project")
    assert row["stage"] == "setup" and row["scoped"] and not row["require"]
    token = agent_tokens.mint("Pat Manager")
    r = ws.post("/api/mcp/tools/rename_project", json={"project_id": "p1", "arguments": {"name": "  Fictional Clinic - Phase 2 "}},
                headers=_agent(ws, token)).json()
    assert r["is_error"] is False, r
    assert r["json"] == {"id": "p1", "name": "Fictional Clinic - Phase 2"}
    rec = store.get_project("p1")
    assert rec["name"] == "Fictional Clinic - Phase 2" and rec["owner"] == "Pat Manager"
    bad = ws.post("/api/mcp/tools/rename_project", json={"project_id": "p1", "arguments": {"name": ""}}, headers=_agent(ws, token)).json()
    assert bad["is_error"] is True and store.get_project("p1")["name"] == "Fictional Clinic - Phase 2"
