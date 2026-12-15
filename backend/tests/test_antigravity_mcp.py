"""Tests for Windows \\\\?\\ verbatim path normalization, 1-click Google Antigravity MCP connector,
mcp_api Antigravity routes & install formats, and connectors.account_refusal() with Google AI."""
import json
import os
import shutil
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import antigravity_connector as ag
import claude_desktop as cd
import config
import connectors
import google_ai_account
import main
import mcp_api
import otp_users
import platform_compat
import store
from conftest import TEST_ROSTER


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home dir"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("OTP_AGY_BIN", raising=False)
    monkeypatch.setattr(ag, "_platform", lambda: "darwin")
    monkeypatch.setattr(cd, "_platform", lambda: "win32")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    return h


@pytest.fixture
def entry(tmp_path):
    d = tmp_path / "OpenTakeoff" / "mcp-server"
    d.mkdir(parents=True)
    (d / "index.js").write_text("// fictional")
    (d / "package.json").write_text(json.dumps({"name": "opentakeoff-mcp", "version": "1.2.1"}))
    return str(d / "index.js")


@pytest.fixture
def ws(tmp_path, monkeypatch, home, entry):
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(store, "PROJECTS_DIR", projects)
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(otp_users, "ROLES", tuple(set(TEST_ROSTER.values())))
    otp_users.save([{"email": f"{n.split()[0].lower()}@acme.test", "name": n, "role": r, "pw": ""}
                    for n, r in TEST_ROSTER.items()])
    monkeypatch.setattr(mcp_api, "bundle_entry", lambda: entry)
    monkeypatch.setattr(mcp_api, "_desktop_node", lambda: "/opt/node/bin/node")
    return TestClient(main.app)


# ── platform_compat.clean_os_path & node_bin ─────────────────────────────────────────────────────────────────


def test_clean_os_path_strips_windows_verbatim_prefixes():
    assert platform_compat.clean_os_path(None) == ""
    assert platform_compat.clean_os_path("") == ""
    assert platform_compat.clean_os_path(
        r"\\?\C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\node\node.exe"
    ) == r"C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\node\node.exe"
    assert platform_compat.clean_os_path(r"\\?\UNC\srv\share\node.exe") == r"\\srv\share\node.exe"
    assert platform_compat.clean_os_path(r"\\?\unc\srv\share\node.exe") == r"\\srv\share\node.exe"
    assert platform_compat.clean_os_path(Path("/usr/local/bin/node")) == "/usr/local/bin/node"
    assert platform_compat.clean_os_path(Path(r"\\?\C:\tools\node.exe")) == r"C:\tools\node.exe"


def test_node_bin_cleans_verbatim_prefix(monkeypatch):
    monkeypatch.delenv("OTP_NODE", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: r"\\?\C:\Program Files\nodejs\node.exe" if name == "node" else None)
    assert platform_compat.node_bin() == r"C:\Program Files\nodejs\node.exe"


# ── claude_desktop verbatim path normalization & 1-click repair ──────────────────────────────────────────────


def test_claude_desktop_normalizes_verbatim_paths_and_repairs_old_config(tmp_path, monkeypatch):
    appdata = tmp_path / "AppData" / "Roaming"
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))

    raw_node = r"\\?\C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\node\node.exe"
    raw_entry = r"\\?\C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\mcp-server\index.js"
    clean_node = r"C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\node\node.exe"
    clean_entry = r"C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\mcp-server\index.js"

    assert cd.server_entry(raw_node, raw_entry) == {"command": clean_node, "args": [clean_entry]}
    assert cd._same_path(raw_entry, clean_entry) is True
    assert cd.manifest(raw_node, raw_entry)["server"]["mcp_config"] == {
        "command": clean_node,
        "args": ["${__dirname}/server/index.js"],
        "env": {"OPENTAKEOFF_APP_SERVER": clean_entry},
    }
    ext = cd.build_extension(tmp_path / "ext", raw_node, raw_entry)
    with zipfile.ZipFile(ext) as z:
        assert r"\\?\\" not in z.read("manifest.json").decode()
        assert r"\\?\\" not in z.read("server/index.js").decode()

    # An existing 1.2.0 config with \\?\ paths must be classified as outdated so 1-click Update repairs it
    assert cd.classify({"command": raw_node, "args": [raw_entry]}, clean_entry) == "outdated"
    assert cd.classify({"command": clean_node, "args": [raw_entry]}, clean_entry) == "outdated"
    assert cd.classify({"command": raw_node, "args": [clean_entry]}, clean_entry) == "outdated"
    assert cd.classify({"command": clean_node, "args": [clean_entry]}, raw_entry) == "connected"

    cfg = cd.config_path("win32")
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"mcpServers": {"opentakeoff": {"command": raw_node, "args": [raw_entry]}}}))
    assert cd.status(raw_node, raw_entry, "win32")["state"] == "outdated"

    res = cd.merge_config(cfg, raw_node, raw_entry)
    assert res["changed"] is True and res["backup"]
    written = json.loads(cfg.read_text())
    assert written["mcpServers"]["opentakeoff"] == {"command": clean_node, "args": [clean_entry]}
    assert cd.status(raw_node, raw_entry, "win32")["state"] == "connected"


# ── antigravity_connector: paths, detection, status, merge_config ────────────────────────────────────────────


def test_antigravity_config_path_and_installation_detection(home, monkeypatch, tmp_path):
    assert ag.config_path("darwin") == home / ".gemini" / "config" / "mcp_config.json"
    win_home = tmp_path / "win_user"
    win_home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(win_home))
    assert ag.config_path("win32") == win_home / ".gemini" / "config" / "mcp_config.json"

    assert ag.installed("darwin") is False
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    assert ag.installed("darwin") is True

    # Windows app folder detection
    local_app = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    assert ag.installed("win32") is False
    (local_app / "Programs" / "Antigravity").mkdir(parents=True)
    assert ag.installed("win32") is True


def test_antigravity_agy_binary_discovery(home, monkeypatch, tmp_path):
    assert ag.agy_binary("darwin") == ""

    posix_agy = home / ".local" / "bin" / "agy"
    posix_agy.parent.mkdir(parents=True)
    posix_agy.write_text("#!/bin/sh\n")
    assert ag.agy_binary("darwin") == str(posix_agy)
    assert ag.installed("darwin") is True

    win_local = tmp_path / "WinLocal"
    win_agy = win_local / "agy" / "bin" / "agy.exe"
    win_agy.parent.mkdir(parents=True)
    win_agy.write_text("exe")
    monkeypatch.setenv("LOCALAPPDATA", str(win_local))
    assert ag.agy_binary("win32") == str(win_agy)

    custom_agy = tmp_path / "custom" / "agy"
    custom_agy.parent.mkdir(parents=True)
    custom_agy.write_text("#!/bin/sh\n")
    monkeypatch.setenv("OTP_AGY_BIN", rf"\\?\{custom_agy}")
    assert ag.agy_binary("darwin") == str(custom_agy)


def test_antigravity_status_and_merge_config(home, entry):
    node = "/usr/local/bin/node"
    s0 = ag.status(node, entry, "darwin")
    ide_path = home / ".gemini" / "antigravity" / "mcp_config.json"
    cli_path = home / ".gemini" / "config" / "mcp_config.json"
    assert s0 == {
        "platform": "macos",
        "installed": False,
        "agy_cli": False,
        "state": "not_connected",
        "ide_state": "not_connected",
        "cli_state": "not_connected",
        "via": None,
        "config_file": str(cli_path),
        "ide_config_file": str(ide_path),
        "config_files": [str(ide_path), str(cli_path)],
        "config_unreadable": False,
        "available": True,
        "download_url": "https://antigravity.google/download",
    }

    path = ag.config_path("darwin")
    path.parent.mkdir(parents=True, exist_ok=True)
    other = {"command": "uvx", "args": ["mcp-server-fetch"]}
    path.write_text(json.dumps({
        "theme": "dark",
        "mcpServers": {
            "fetch": other,
            "opentakeoff": {"command": r"\\?\C:\node\node.exe", "args": [rf"\\?\{entry}"]},
        },
    }))
    assert ag.status(node, entry, "darwin")["state"] == "outdated"

    res = ag.merge_config(path, rf"\\?\{node}" if False else node, entry)
    assert res["changed"] is True and res["backup"]
    assert Path(res["backup"]).name.startswith("mcp_config.json.opentakeoff-backup-")
    data = json.loads(path.read_text())
    assert data["theme"] == "dark"
    assert data["mcpServers"]["fetch"] == other
    assert data["mcpServers"]["opentakeoff"] == {"command": node, "args": [entry]}
    assert ag.status(node, entry, "darwin")["state"] == "connected"
    assert ag.status(node, entry, "darwin")["cli_state"] == "connected"

    # Merge all syncs both IDE (~/.gemini/antigravity/mcp_config.json) and CLI (~/.gemini/config/mcp_config.json)
    all_res = ag.merge_all_configs(node, entry, "darwin")
    assert all_res["changed"] is True
    assert json.loads(ide_path.read_text())["mcpServers"]["opentakeoff"] == {"command": node, "args": [entry]}
    st_both = ag.status(node, entry, "darwin")
    assert st_both["ide_state"] == "connected" and st_both["cli_state"] == "connected"

    # Idempotent
    again = ag.merge_config(path, node, entry)
    assert again == {"changed": False, "backup": None, "config_file": str(path)}

    # Invalid JSON is never overwritten
    path.write_text("{bad json")
    assert ag.status(node, entry, "darwin")["config_unreadable"] is True
    with pytest.raises(ag.ConfigError):
        ag.merge_config(path, node, entry)
    assert path.read_text() == "{bad json"


# ── mcp_api: Antigravity install info, verbatim cleaning & routes ────────────────────────────────────────────


def test_mcp_api_install_info_includes_antigravity_and_cleans_verbatim_paths(ws, monkeypatch):
    monkeypatch.setenv("OTP_LOCAL", "1")
    win_entry = r"\\?\C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\mcp-server\index.js"
    win_node = r"\\?\C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\node\node.exe"
    clean_entry = r"C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\mcp-server\index.js"
    clean_node = r"C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\node\node.exe"
    monkeypatch.setattr(mcp_api, "bundle_entry", lambda: win_entry)
    monkeypatch.setenv("OTP_NODE", win_node)

    install = ws.get("/api/mcp/connect").json()["install"]
    assert install["clients"] == ["Google Antigravity", "Claude Code", "Claude Desktop", "Codex", "Cursor"]
    assert install["antigravity_cli"] == "agy mcp add opentakeoff -- npx -y opentakeoff-mcp"

    b = install["bundled"]
    assert b["entry"] == clean_entry
    assert b["node"] == clean_node
    assert b["antigravity_cli"] == f'agy mcp add opentakeoff -- "{clean_node}" "{clean_entry}"'
    assert b["claude_code"] == f'claude mcp add --scope user opentakeoff -- "{clean_node}" "{clean_entry}"'
    assert b["json_config"] == {"mcpServers": {"opentakeoff": {"command": clean_node, "args": [clean_entry]}}}
    assert r"\\?\\" not in json.dumps(b)


def test_antigravity_routes_connect_and_guard(ws, monkeypatch, home, entry):
    # Hosted mode refuses
    monkeypatch.delenv("OTP_LOCAL", raising=False)
    for r in (
        ws.get("/api/mcp/connect/antigravity"),
        ws.post("/api/mcp/connect/antigravity", json={}),
        ws.post("/api/mcp/connect/antigravity/verify", json={}),
    ):
        assert r.status_code == 403 and r.json()["detail"]["code"] == "desktop_only"

    monkeypatch.setenv("OTP_LOCAL", "1")
    # Default allow_uninstalled=True writes configs even when installed is False
    s = ws.get("/api/mcp/connect/antigravity").json()
    assert s["installed"] is False and s["state"] == "not_connected"

    # Explicit allow_uninstalled=False returns 409 antigravity_missing
    missing = ws.post("/api/mcp/connect/antigravity", json={"allow_uninstalled": False})
    assert missing.status_code == 409 and missing.json()["detail"]["code"] == "antigravity_missing"
    assert missing.json()["detail"]["download_url"] == "https://antigravity.google/download"

    # 1-click connect succeeds, mints discovery token, and syncs BOTH IDE and CLI configs
    r = ws.post("/api/mcp/connect/antigravity", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["connected"] is True
    assert body["method"] == "config"
    assert body["restart_needed"] is True
    assert body["changed"] is True
    assert body["status"]["state"] == "connected"
    assert body["status"]["ide_state"] == "connected"
    assert body["status"]["cli_state"] == "connected"
    assert body["status"]["via"] == "config"
    for cfg in (ag.ide_config_path("darwin"), ag.config_path("darwin")):
        assert json.loads(cfg.read_text()) == {
            "mcpServers": {"opentakeoff": {"command": "/opt/node/bin/node", "args": [entry]}}
        }
    assert json.loads(mcp_api.discovery_path().read_text())["agent_token"]

    # /verify confirms discovery token + both config files + entry (note: node path check mocked to exist)
    monkeypatch.setattr(mcp_api, "_desktop_node", lambda: entry)  # any existing file works for node_ok check
    vr = ws.post("/api/mcp/connect/antigravity/verify", json={})
    assert vr.status_code == 200, vr.text
    vb = vr.json()
    assert vb["ok"] is True
    assert all(c["ok"] for c in vb["checks"])


def test_antigravity_route_refuses_agent_token(ws, monkeypatch):
    import agent_tokens
    monkeypatch.setenv("OTP_LOCAL", "1")
    token = agent_tokens.mint("Sam Estimator")
    ws.cookies.clear()
    r = ws.post("/api/mcp/connect/antigravity", json={},
                headers={"X-Spline-Agent-Token": token, "X-OTP-Connector": "opentakeoff-mcp/test"})
    assert r.status_code in (401, 403)


def test_antigravity_verify_succeeds_in_local_mode_without_otp_users_file(tmp_path, monkeypatch, home, entry):
    """Local desktop mode has no otp_users.json: verify must validate the local seat's token via roster lookup,
    preserve it across startup/restarts on a new port, and reject bogus tokens."""
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(store, "PROJECTS_DIR", projects)
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_LOCAL_PORT", "8765")
    monkeypatch.delenv("OTP_LOCAL_TOKEN", raising=False)
    monkeypatch.delenv("OTP_LOCAL_USER_NAME", raising=False)
    monkeypatch.setattr(mcp_api, "bundle_entry", lambda: entry)
    monkeypatch.setattr(mcp_api, "_desktop_node", lambda: entry)  # existing file satisfies node_ok check

    assert not otp_users.users_path().exists()
    client = TestClient(main.app)
    client.cookies.clear()  # authenticate as local_mode.implicit_user ("Local estimator")

    r = client.post("/api/mcp/connect/antigravity", json={})
    assert r.status_code == 200, r.text
    tok = mcp_api._discovered_token("http://127.0.0.1:8765")
    assert tok

    vr = client.post("/api/mcp/connect/antigravity/verify", json={})
    assert vr.status_code == 200, vr.text
    vb = vr.json()
    assert vb["ok"] is True
    assert all(c["ok"] for c in vb["checks"])
    assert next(c for c in vb["checks"] if c["id"] == "discovery")["ok"] is True

    who = client.get(
        "/api/mcp/whoami",
        headers={"X-Spline-Agent-Token": tok, "X-OTP-Connector": "opentakeoff-mcp/test"},
    )
    assert who.status_code == 200, who.text
    assert who.json()["acting_for"] == "Local estimator"

    # Startup on the same port keeps the valid local token untouched (no unnecessary rotation)
    mcp_api.publish_on_startup()
    assert mcp_api._discovered_token("http://127.0.0.1:8765") == tok

    # Restart on a new port after the previous PID exited carries the token over (including on Windows)
    disc = json.loads(mcp_api.discovery_path().read_text(encoding="utf-8-sig"))
    disc["apps"]["http://127.0.0.1:8765"]["pid"] = 99999999
    mcp_api.discovery_path().write_text(json.dumps(disc), encoding="utf-8")
    monkeypatch.setenv("OTP_LOCAL_PORT", "9124")
    mcp_api.publish_on_startup()
    assert mcp_api._discovered_token("http://127.0.0.1:9124") == tok
    vr2 = client.post("/api/mcp/connect/antigravity/verify", json={})
    assert vr2.status_code == 200 and vr2.json()["ok"] is True

    # A bogus or revoked token in mcp.json must still fail verification
    mcp_api.publish_discovery("http://127.0.0.1:9124", "spl_revoked_or_bogus")
    vr3 = client.post("/api/mcp/connect/antigravity/verify", json={})
    assert vr3.status_code == 200
    vb3 = vr3.json()
    assert vb3["ok"] is False
    assert next(c for c in vb3["checks"] if c["id"] == "discovery")["ok"] is False


def test_alive_distinguishes_dead_and_live_pids():
    assert mcp_api._alive(99999999) is False
    assert mcp_api._alive(os.getpid()) is False
    assert mcp_api._alive(0) is False
    assert mcp_api._alive(True) is False
    assert mcp_api._alive(4 if os.name == "nt" else 1) is True


# ── connectors.account_refusal with Google AI ────────────────────────────────────────────────────────────────


@pytest.mark.ka_signed_out_mcp
def test_connectors_account_refusal_respects_google_ai_account(monkeypatch):
    monkeypatch.delenv("OTP_REQUIRE_SIGN_IN", raising=False)
    monkeypatch.setattr(google_ai_account, "signed_in", lambda: False)
    assert connectors.account_refusal() is None

    monkeypatch.setenv("OTP_REQUIRE_SIGN_IN", "1")
    refusal = connectors.account_refusal()
    assert refusal is not None and "Google" in refusal

    monkeypatch.setattr(google_ai_account, "signed_in", lambda: True)
    assert connectors.account_refusal() is None
