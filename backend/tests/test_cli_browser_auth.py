"""Tests for 1-click Google & Claude browser sign-in, CliProviderClient, and x-goog-user-project."""
from __future__ import annotations

import base64
import json
import os
import stat
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import ai_features
import claude
import cli_auth_bridge
import google_ai_account
import llm
import main
from agent_runtime import cli_provider, provider_settings, vertex_provider
from agent_runtime.cerebras_provider import ProviderFailure
from agent_runtime.cli_provider import CliProviderClient


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR | stat.S_IWUSR)
    return path


@pytest.fixture
def cli_env(monkeypatch, tmp_path):
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_SECRET_KEY", "test-cli-browser-auth-secret-key")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("VERTEX_AI_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("GCLOUD_PROJECT", raising=False)
    monkeypatch.delenv("OTP_AGY_BIN", raising=False)
    monkeypatch.delenv("OTP_CLAUDE_BIN", raising=False)
    monkeypatch.delenv("OTP_GCLOUD_BIN", raising=False)
    monkeypatch.delenv("OTP_ENABLE_CLI_PROBE_IN_TESTS", raising=False)

    mem: dict = {}
    google_ai_account.set_memory_only_for_tests(mem)
    google_ai_account.forget(clear_config=True)
    cli_auth_bridge.clear_probe_cache()

    yield tmp_path

    google_ai_account.forget(clear_config=True)
    google_ai_account.set_memory_only_for_tests(None)
    cli_auth_bridge.clear_probe_cache()


@pytest.fixture
def client(cli_env):
    return TestClient(main.app, base_url="http://127.0.0.1:8765")


def _wait_job(client: TestClient, job_id: str, target_states: tuple[str, ...], timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        r = client.get("/api/account/cli-auth/status", params={"job_id": job_id})
        assert r.status_code == 200
        last = r.json()
        if last["state"] in target_states:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for job {job_id} to reach {target_states}; last={last}")


def test_clean_os_path_and_test_isolation(cli_env, monkeypatch):
    assert cli_auth_bridge._clean_os_path(r"\\?\C:\Users\Dixon\agy.exe") == r"C:\Users\Dixon\agy.exe"
    assert cli_auth_bridge._clean_os_path(r"\\?\UNC\srv\share\claude.exe") == r"\\srv\share\claude.exe"
    assert cli_auth_bridge._clean_os_path(None) == ""

    # Test isolation: without OTP_*_BIN or OTP_ENABLE_CLI_PROBE_IN_TESTS=1, detect_cli_tools returns empty
    empty = cli_auth_bridge.detect_cli_tools(fresh=True)
    assert empty == {
        "agy": {"installed": False, "signed_in": False, "email": ""},
        "claude": {"installed": False, "signed_in": False, "email": ""},
        "gcloud": {"installed": False},
    }

    fake_agy = _write_exec(
        cli_env / "bin" / "agy",
        """
import json, sys
if sys.argv[1:] == ["usage", "--output-format", "json"]:
    print(json.dumps({"email": "agy@example.com", "name": "Agy User"}))
    sys.exit(0)
sys.exit(1)
""",
    )
    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))
    detected = cli_auth_bridge.detect_cli_tools(fresh=True)
    assert detected["agy"] == {"installed": True, "signed_in": True, "email": "agy@example.com"}

    # Legacy `agy` unknown command fallback via ~/.gemini/antigravity-acp
    legacy_agy = _write_exec(
        cli_env / "bin" / "agy-legacy",
        """
import sys
print("unknown command: usage", file=sys.stderr)
sys.exit(2)
""",
    )
    monkeypatch.setenv("OTP_AGY_BIN", str(legacy_agy))
    assert cli_auth_bridge.probe_agy_auth(fresh=True)["signed_in"] is False
    acp_dir = cli_env / "home" / ".gemini" / "antigravity-acp"
    acp_dir.mkdir(parents=True)
    (acp_dir / "session.json").write_text('{"ok": true}')
    assert cli_auth_bridge.probe_agy_auth(fresh=True)["signed_in"] is True


def test_google_browser_signin_instant_and_acp_pending(client, cli_env, monkeypatch):
    # 1) Already signed in via agy -> instant signed_in with NO GCP project required
    state_file = cli_env / "agy_signed_in.flag"
    state_file.write_text("1")

    fake_agy = _write_exec(
        cli_env / "bin" / "agy",
        f"""
import json, sys, time
from pathlib import Path
flag = Path({str(state_file)!r})
args = sys.argv[1:]
if args == ["usage", "--output-format", "json"]:
    if flag.exists():
        print(json.dumps({{"email": "gemini.user@example.com", "name": "Gemini User"}}))
        sys.exit(0)
    print("Authentication required", file=sys.stderr)
    sys.exit(1)
if args == ["acp"]:
    init = json.loads(sys.stdin.readline())
    auth = json.loads(sys.stdin.readline())
    assert init["method"] == "initialize"
    assert auth["method"] == "authenticate"
    assert auth["params"]["methodId"] == "oauth-personal"
    print("Open https://accounts.google.com/o/oauth2/v2/auth?client_id=agy-test&state=xyz", file=sys.stderr, flush=True)
    time.sleep(0.1)
    flag.write_text("1")
    print(json.dumps({{"jsonrpc": "2.0", "id": 2, "result": {{"ok": True}}}}), flush=True)
    sys.exit(0)
sys.exit(1)
""",
    )
    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))

    res = client.post("/api/account/browser-signin", json={"provider": "google", "install_if_missing": False})
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "signed_in"
    assert body["provider"] == "google"
    assert body["via"] == "antigravity_cli"
    assert body["account"]["state"] == "signed_in"
    assert body["account"]["profile"]["email"] == "gemini.user@example.com"
    assert body["account"]["profile"]["company"] == "Google (Gemini)"
    assert body["account"]["profile"]["requires_project"] is False
    assert body["account"]["google"]["ready"] is True
    assert body["account"]["google"]["project_id"] == ""
    assert google_ai_account.ready() is True
    assert ai_features.has("hosted_models") is True
    assert provider_settings.status()["label"] == "Google Gemini (Browser Sign-In)"
    assert isinstance(claude.get_client(), CliProviderClient)

    # 2) Sign out and test pending `agy acp` browser flow
    client.post("/api/account/signout")
    state_file.unlink()
    cli_auth_bridge.clear_probe_cache()

    res2 = client.post(
        "/api/account/browser-signin",
        json={"provider": "google", "install_if_missing": False},
    )
    assert res2.status_code == 200
    b2 = res2.json()
    assert b2["mode"] == "pending_browser"
    assert b2["via"] == "antigravity_cli"
    done = _wait_job(client, b2["job_id"], ("signed_in", "error"))
    assert done["state"] == "signed_in"
    assert "https://accounts.google.com/o/oauth2/v2/auth" in done["authorize_url"]
    assert done["account"]["state"] == "signed_in"
    assert done["account"]["google"]["ready"] is True
    assert google_ai_account.ready() is True


def test_google_browser_signin_acp_login_fallback_with_code(client, cli_env, monkeypatch):
    flag_file = cli_env / "agy_login_ok.flag"
    fake_agy = _write_exec(
        cli_env / "bin" / "agy",
        f"""
import json, sys
from pathlib import Path
flag = Path({str(flag_file)!r})
args = sys.argv[1:]
if args == ["usage", "--output-format", "json"]:
    if flag.exists():
        print(json.dumps({{"email": "fallback@example.com", "name": "Fallback User"}}))
        sys.exit(0)
    sys.exit(1)
if args == ["acp"]:
    sys.stdin.readline()
    sys.stdin.readline()
    print(json.dumps({{"jsonrpc": "2.0", "id": 2, "error": {{"code": -32000, "message": "Use --login"}}}}), flush=True)
    sys.exit(1)
if args == ["acp", "--login"]:
    print("Visit https://accounts.google.com/o/oauth2/v2/auth?login_hint=1 and paste the code:", flush=True)
    code = sys.stdin.readline().strip()
    if code == "good-google-code":
        flag.write_text("1")
        sys.exit(0)
    sys.exit(1)
sys.exit(1)
""",
    )
    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))

    r = client.post("/api/account/browser-signin", json={"provider": "google", "install_if_missing": False})
    assert r.status_code == 200
    job_id = r.json()["job_id"]

    # Wait until awaiting_code and authorize_url appear
    deadline = time.monotonic() + 5.0
    st = {}
    while time.monotonic() < deadline:
        st = client.get("/api/account/cli-auth/status", params={"job_id": job_id}).json()
        if st.get("awaiting_code") and st.get("authorize_url"):
            break
        time.sleep(0.05)
    assert st.get("awaiting_code") is True
    assert st["authorize_url"].startswith("https://accounts.google.com/")

    sub = client.post("/api/account/cli-auth/code", json={"job_id": job_id, "code": "good-google-code"})
    assert sub.status_code == 200
    done = _wait_job(client, job_id, ("signed_in", "error"))
    assert done["state"] == "signed_in"
    assert google_ai_account.account_dict()["email"] == "fallback@example.com"


def test_claude_browser_signin_instant_and_pending_with_code(client, cli_env, monkeypatch):
    flag_file = cli_env / "claude_auth.flag"
    flag_file.write_text("1")
    seen_env_file = cli_env / "claude_seen_env.txt"

    # Put an ANTHROPIC_API_KEY in env to prove cli_auth_bridge strips it during auth!
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-be-stripped")

    fake_claude = _write_exec(
        cli_env / "bin" / "claude",
        f"""
import json, os, sys
from pathlib import Path
flag = Path({str(flag_file)!r})
seen = Path({str(seen_env_file)!r})
args = sys.argv[1:]
if args == ["auth", "status"]:
    seen.write_text(os.environ.get("ANTHROPIC_API_KEY", ""))
    if flag.exists():
        print(json.dumps({{"loggedIn": True, "email": "claude.user@example.com", "name": "Claude User", "authMethod": "claude.ai"}}))
        sys.exit(0)
    print(json.dumps({{"loggedIn": False}}))
    sys.exit(1)
if args == ["auth", "login"]:
    seen.write_text(os.environ.get("ANTHROPIC_API_KEY", ""))
    print("Open https://claude.ai/oauth/authorize?client_id=test-claude and paste code:", flush=True)
    code = sys.stdin.readline().strip()
    if code == "claude-code-42":
        flag.write_text("1")
        sys.exit(0)
    sys.exit(1)
sys.exit(1)
""",
    )
    monkeypatch.setenv("OTP_CLAUDE_BIN", str(fake_claude))

    # Start with a Gemini model selected to verify auto-switch to Claude family
    provider_settings.set_provider("google_vertex", model="gemini-2.5-flash")

    res = client.post("/api/account/browser-signin", json={"provider": "claude", "install_if_missing": False})
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "signed_in"
    assert body["provider"] == "claude"
    assert body["via"] == "claude_cli"
    assert body["account"]["profile"]["company"] == "Claude"
    assert body["account"]["profile"]["auth_provider"] == "claude"
    assert body["account"]["profile"]["requires_project"] is False
    assert body["account"]["google"]["ready"] is True
    assert seen_env_file.read_text() == ""
    assert provider_settings.selection()["model"] == "claude-sonnet-4-5"
    assert provider_settings.status()["label"] == "Claude (Browser Sign-In)"
    assert google_ai_account.session_source() == "claude_cli"
    assert isinstance(claude.get_client(), CliProviderClient)

    # Now sign out and test pending `claude auth login` + code submission
    client.post("/api/account/signout")
    flag_file.unlink()
    cli_auth_bridge.clear_probe_cache()

    res2 = client.post("/api/account/browser-signin", json={"provider": "claude", "install_if_missing": False})
    assert res2.status_code == 200
    b2 = res2.json()
    assert b2["mode"] == "pending_browser"
    job_id = b2["job_id"]

    deadline = time.monotonic() + 5.0
    st = {}
    while time.monotonic() < deadline:
        st = client.get("/api/account/cli-auth/status", params={"job_id": job_id}).json()
        if st.get("awaiting_code") and st.get("authorize_url"):
            break
        time.sleep(0.05)
    assert st["authorize_url"].startswith("https://claude.ai/oauth/authorize")
    assert st["awaiting_code"] is True

    client.post("/api/account/cli-auth/code", json={"job_id": job_id, "code": "claude-code-42"})
    done = _wait_job(client, job_id, ("signed_in", "error"))
    assert done["state"] == "signed_in"
    assert done["account"]["google"]["ready"] is True
    assert seen_env_file.read_text() == ""


def test_cancel_browser_signin_job(client, cli_env, monkeypatch):
    fake_claude = _write_exec(
        cli_env / "bin" / "claude",
        """
import sys, time
args = sys.argv[1:]
if args == ["auth", "status"]:
    sys.exit(1)
if args == ["auth", "login"]:
    print("Open https://claude.ai/oauth/authorize?wait=1", flush=True)
    time.sleep(30)
    sys.exit(0)
sys.exit(1)
""",
    )
    monkeypatch.setenv("OTP_CLAUDE_BIN", str(fake_claude))
    res = client.post("/api/account/browser-signin", json={"provider": "claude", "install_if_missing": False})
    job_id = res.json()["job_id"]
    time.sleep(0.15)
    cancelled = client.post("/api/account/cli-auth/cancel", json={"job_id": job_id})
    assert cancelled.status_code == 200
    assert cancelled.json()["state"] == "cancelled"


def test_cli_provider_claude_create_stream_tools_vision_and_errors(cli_env, monkeypatch):
    record_file = cli_env / "claude_calls.jsonl"
    fake_claude = _write_exec(
        cli_env / "bin" / "claude",
        f"""
import json, os, sys
from pathlib import Path

rec_path = Path({str(record_file)!r})
args = sys.argv[1:]

def arg_val(flag):
    if flag in args:
        idx = args.index(flag)
        return args[idx + 1] if idx + 1 < len(args) else ""
    return ""

prompt = arg_val("-p")
out_fmt = arg_val("--output-format")
model = arg_val("--model")
schema_raw = arg_val("--json-schema")
add_dir = arg_val("--add-dir")
allowed_tools = arg_val("--allowedTools")

img_bytes = 0
if add_dir:
    for p in Path(add_dir).glob("image_*"):
        img_bytes += len(p.read_bytes())

with rec_path.open("a") as fh:
    fh.write(json.dumps({{
        "model": model,
        "out_fmt": out_fmt,
        "has_schema": bool(schema_raw),
        "add_dir": add_dir,
        "allowed_tools": allowed_tools,
        "img_bytes": img_bytes,
        "has_api_key": "ANTHROPIC_API_KEY" in os.environ,
        "prompt": prompt,
    }}) + "\\n")

if "TRIGGER_401" in prompt:
    print("Authentication required: please run claude auth login", file=sys.stderr)
    sys.exit(1)

if out_fmt == "stream-json":
    for chunk in ("Hello ", "from ", "Claude!"):
        print(json.dumps({{"type": "stream_event", "event": {{"type": "content_block_delta", "delta": {{"type": "text_delta", "text": chunk}}}}}}), flush=True)
    print(json.dumps({{"type": "result", "result": "Hello from Claude!", "usage": {{"input_tokens": 12, "output_tokens": 5}}}}), flush=True)
    sys.exit(0)

if schema_raw:
    schema = json.loads(schema_raw)
    props = schema.get("properties") or {{}}
    if "tool_input" in props:
        print(json.dumps({{"structured_output": {{"tool_input": {{"sheet": "A-101"}}}}, "usage": {{"input_tokens": 20, "output_tokens": 8}}}}))
    elif "arguments_json" in props:
        print(json.dumps({{"structured_output": {{"arguments_json": json.dumps({{"sheet": "A-202"}})}}, "usage": {{"input_tokens": 22, "output_tokens": 9}}}}))
    else:
        print(json.dumps({{
            "structured_output": {{
                "reply": "Checking sheet now.",
                "tool_calls": [{{"name": "lookup_rooms", "arguments_json": json.dumps({{"sheet": "A-303"}})}}],
            }},
            "usage": {{"input_tokens": 30, "output_tokens": 14}},
        }}))
    sys.exit(0)

print(json.dumps({{"result": f"Plain reply with {{img_bytes}} image bytes", "usage": {{"input_tokens": 10, "output_tokens": 4}}}}))
""",
    )
    monkeypatch.setenv("OTP_CLAUDE_BIN", str(fake_claude))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-ignored")

    c = CliProviderClient(backend="claude", model="claude-sonnet-4-5@20250929")
    assert c.accepts_images() is True
    assert c.with_options(timeout=5) is c
    tok = c.messages.count_tokens(messages=[{"role": "user", "content": "hello world"}])
    assert tok.input_tokens >= 1

    # 1) Plain create + vision base64 image + temp-dir cleanup
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nFAKEPNGDATA").decode("ascii")
    msg = c.messages.create(
        model="gemini-2.5-flash",  # mismatched family maps gracefully to sonnet
        max_tokens=256,
        system="Be helpful",
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Inspect this plan"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png_b64}},
                ],
            }
        ],
    )
    assert msg.stop_reason == "end_turn"
    assert "19 image bytes" in msg.content[0].text
    calls = [json.loads(line) for line in record_file.read_text().splitlines()]
    assert calls[-1]["model"] == "sonnet"
    assert calls[-1]["allowed_tools"] == "Read"
    assert calls[-1]["has_api_key"] is False
    assert not Path(calls[-1]["add_dir"]).exists()  # temp dir cleaned up!

    # 2) Real-time stream
    with c.messages.stream(
        model="claude-opus-4-5@20251101",
        max_tokens=256,
        system="Sys",
        messages=[{"role": "user", "content": "Say hi"}],
    ) as st:
        chunks = list(st.text_stream)
        final = st.get_final_message()
    assert chunks == ["Hello ", "from ", "Claude!"]
    assert final.content[0].text == "Hello from Claude!"
    assert final.usage.input_tokens == 12 and final.usage.output_tokens == 5
    assert json.loads(record_file.read_text().splitlines()[-1])["model"] == "opus"

    # 3) Forced tool_use (simple schema)
    simple_tools = [{"name": "lookup_rooms", "description": "Find rooms", "input_schema": {
        "type": "object", "properties": {"sheet": {"type": "string"}}, "required": ["sheet"],
    }}]
    t_msg = c.messages.create(
        model="claude-haiku-4-5@20251001",
        max_tokens=256,
        messages=[{"role": "user", "content": "Find rooms"}],
        tools=simple_tools,
        tool_choice={"type": "tool", "name": "lookup_rooms"},
    )
    assert t_msg.stop_reason == "tool_use"
    assert t_msg.content[0].type == "tool_use" and t_msg.content[0].input == {"sheet": "A-101"}
    assert json.loads(record_file.read_text().splitlines()[-1])["model"] == "haiku"

    # 4) Forced tool_use with $ref/anyOf -> arguments_json fallback
    complex_tools = [{"name": "lookup_rooms", "description": "Find rooms", "input_schema": {
        "type": "object",
        "$defs": {"S": {"type": "string"}},
        "properties": {"sheet": {"$ref": "#/$defs/S"}},
        "required": ["sheet"],
    }}]
    tc_msg = c.messages.create(
        model="claude-sonnet-4-5",
        max_tokens=256,
        messages=[{"role": "user", "content": "Find rooms"}],
        tools=complex_tools,
        tool_choice={"type": "tool", "name": "lookup_rooms"},
    )
    assert tc_msg.stop_reason == "tool_use"
    assert tc_msg.content[0].input == {"sheet": "A-202"}

    # 5) Auto tool_use returning reply + tool_calls
    auto_msg = c.messages.create(
        model="claude-sonnet-4-5",
        max_tokens=256,
        messages=[{"role": "user", "content": "Auto tools"}],
        tools=simple_tools,
        tool_choice={"type": "auto"},
    )
    assert auto_msg.stop_reason == "tool_use"
    assert auto_msg.content[0].type == "text" and auto_msg.content[0].text == "Checking sheet now."
    assert auto_msg.content[1].type == "tool_use" and auto_msg.content[1].input == {"sheet": "A-303"}

    # 6) 401 failure
    with pytest.raises(ProviderFailure) as exc_info:
        c.messages.create(max_tokens=64, messages=[{"role": "user", "content": "TRIGGER_401"}])
    assert exc_info.value.status_code == 401


def test_cli_provider_antigravity_stream_and_tools(cli_env, monkeypatch):
    record_file = cli_env / "agy_calls.jsonl"
    fake_agy = _write_exec(
        cli_env / "bin" / "agy",
        f"""
import json, sys
from pathlib import Path

rec_path = Path({str(record_file)!r})
args = sys.argv[1:]

def arg_val(flag):
    if flag in args:
        idx = args.index(flag)
        return args[idx + 1] if idx + 1 < len(args) else ""
    return ""

out_fmt = arg_val("--output-format")
model = arg_val("--model")
schema_raw = arg_val("--json-schema")

with rec_path.open("a") as fh:
    fh.write(json.dumps({{"model": model, "out_fmt": out_fmt, "has_schema": bool(schema_raw)}}) + "\\n")

if out_fmt == "stream-json":
    print(json.dumps({{"event": "step_update", "step_update": {{"text_delta": "Streamed "}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"text_delta": "Gemini!"}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"response": "Streamed Gemini!", "usage": {{"input_tokens": 9, "output_tokens": 3}}}}}}), flush=True)
    sys.exit(0)

if schema_raw:
    print(json.dumps({{
        "structured_output": {{
            "reply": "",
            "tool_calls": [{{"name": "measure_area", "arguments_json": json.dumps({{"room": "101"}})}}],
        }},
        "usage": {{"input_tokens": 15, "output_tokens": 6}},
    }}))
    sys.exit(0)

print(json.dumps({{"response": "Gemini CLI OK", "usage": {{"input_tokens": 7, "output_tokens": 2}}}}))
""",
    )
    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))

    cli_provider.clear_resolved_model_cache()
    c = CliProviderClient(backend="antigravity", model="claude-sonnet-4-5@20250929")
    msg = c.messages.create(max_tokens=128, messages=[{"role": "user", "content": "Hi"}])
    assert msg.content[0].text == "Gemini CLI OK"
    # Vertex REST API IDs must omit --model so `agy` uses its own configured default cleanly.
    assert json.loads(record_file.read_text().splitlines()[-1])["model"] == ""

    with c.messages.stream(
        model="gemini-2.5-pro",
        max_tokens=128,
        messages=[{"role": "user", "content": "Stream"}],
    ) as st:
        chunks = list(st.text_stream)
        final = st.get_final_message()
    assert chunks == ["Streamed ", "Gemini!"]
    assert final.content[0].text == "Streamed Gemini!"
    assert json.loads(record_file.read_text().splitlines()[-1])["model"] == ""

    # Genuine Antigravity display model names pass through to --model unchanged.
    msg_named = c.messages.create(
        model="Gemini 4 Carbon (High)",
        max_tokens=128,
        messages=[{"role": "user", "content": "Hi named"}],
    )
    assert msg_named.content[0].text == "Gemini CLI OK"
    assert json.loads(record_file.read_text().splitlines()[-1])["model"] == "Gemini 4 Carbon (High)"

    tools = [{"name": "measure_area", "description": "Measure", "input_schema": {
        "type": "object", "properties": {"room": {"type": "string"}},
    }}]
    t_msg = c.messages.create(
        model="gemini-2.5-pro",
        max_tokens=128,
        messages=[{"role": "user", "content": "Measure 101"}],
        tools=tools,
        tool_choice={"type": "any"},
    )
    assert t_msg.stop_reason == "tool_use"
    assert t_msg.content[0].name == "measure_area" and t_msg.content[0].input == {"room": "101"}


def test_cli_provider_antigravity_invalid_model_auto_recovery(cli_env, monkeypatch, tmp_path):
    """If `agy` rejects a model with `invalid model selection ... Available models: ...`, recover automatically."""
    cli_provider.clear_resolved_model_cache()
    record_file = tmp_path / "agy_recovery.jsonl"
    avail_str = (
        "Available models: Gemini 4 Neon (High) Gemini 4 Neon (XHigh) Gemini 4 Neon (Medium) "
        "Gemini 4 Neon (Low) Gemini 4 Carbon (Medium) Gemini 4 Carbon (High) Gemini 4 Carbon (Low) "
        "Gemini 4 Hydrogen (High) Gemini 4 Hydrogen (XHigh) Gemini 4 Hydrogen (Medium) Gemini 4 Hydrogen (Low) "
        "Orchestrator (Neon) Orchestrator (Carbon) Orchestrator (Argon) "
        "Claude Opus 5.5 (Low) Claude Opus 5.5 (Medium) Claude Opus 5.5 (High) "
        "Claude Sonnet 5.5 (Low) Claude Sonnet 5.5 (Medium) Claude Sonnet 5.5 (High)"
    )
    fake_agy = _write_exec(
        tmp_path / "fake_agy_strict.py",
        f"""
import json, sys
from pathlib import Path

rec_path = Path({str(record_file)!r})
args = sys.argv[1:]
def arg_val(flag):
    if flag in args:
        i = args.index(flag)
        if i + 1 < len(args):
            return args[i + 1]
    return ""

model = arg_val("--model")
out_fmt = arg_val("--output-format")
with rec_path.open("a") as fh:
    fh.write(json.dumps({{"model": model, "out_fmt": out_fmt}}) + "\\n")

valid_models = {{"Gemini 4 Carbon (Medium)", "Gemini 4 Neon (Medium)", "Gemini 4 Carbon (High)", "Claude Sonnet 5.5 (Medium)"}}
if model not in valid_models:
    sys.stderr.write(
        f'error: invalid model selection (--model "{{model}}" --effort ""): '
        f'model {{model or "<empty>"}} is not recognized as a known model or custom model in settings '
        f'{avail_str}\\n'
    )
    sys.exit(1)

if out_fmt == "stream-json":
    print(json.dumps({{"event": "step_update", "step_update": {{"text_delta": "Recovered stream!"}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"response": "Recovered stream!"}}}}), flush=True)
    sys.exit(0)

print(json.dumps({{"response": '{{"walls": []}}', "usage": {{"input_tokens": 11, "output_tokens": 4}}}}))
""",
    )
    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))

    c = CliProviderClient(backend="antigravity", model="gemini-2.5-flash")
    # 1) Create call: first tries empty --model, gets Available models error, parses & retries with valid Gemini model!
    msg = c.messages.create(max_tokens=128, messages=[{"role": "user", "content": "Find walls"}])
    assert msg.content[0].text == '{"walls": []}'
    calls = [json.loads(ln) for ln in record_file.read_text().splitlines()]
    assert len(calls) == 2
    assert calls[0]["model"] == ""
    assert calls[1]["model"] in ("Gemini 4 Carbon (Medium)", "Gemini 4 Neon (Medium)")

    # 2) Second call uses the cached working model directly (only 1 subprocess call)!
    msg2 = c.messages.create(max_tokens=128, messages=[{"role": "user", "content": "Find walls sheet 2"}])
    assert msg2.content[0].text == '{"walls": []}'
    calls2 = [json.loads(ln) for ln in record_file.read_text().splitlines()]
    assert len(calls2) == 3
    assert calls2[2]["model"] == calls[1]["model"]

    # 3) Streaming call also recovers automatically when starting from an unrecognized custom model!
    cli_provider.clear_resolved_model_cache()
    with c.messages.stream(
        model="Custom Unknown Model",
        max_tokens=128,
        messages=[{"role": "user", "content": "Stream walls"}],
    ) as st:
        chunks = list(st.text_stream)
        final = st.get_final_message()
    assert chunks == ["Recovered stream!"]
    assert final.content[0].text == "Recovered stream!"


def test_x_goog_user_project_header_vertex_and_list_projects(cli_env, monkeypatch):
    # 1) VertexAIClient sends lowercase x-goog-user-project header
    seen_headers: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(200, json={
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "OK"}]}}],
            "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 1},
        })

    vc = vertex_provider.VertexAIClient(
        model="gemini-2.5-flash",
        project_id_source="my-quota-project",
        location_source="global",
        token_source="tok-123",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    resp = vc.messages.create(max_tokens=64, messages=[{"role": "user", "content": "hi"}])
    assert resp.content[0].text == "OK"
    assert seen_headers[0]["x-goog-user-project"] == "my-quota-project"

    # 2) list_gcp_projects sends x-goog-user-project when configured, and retries without it on 403
    google_ai_account.save_config(project_id="stale-project-id")
    get_headers: list[dict] = []

    def fake_get(url: str, params=None, headers=None, timeout=None, **_kw):
        get_headers.append(dict(headers or {}))
        if len(get_headers) == 1:
            return httpx.Response(403, json={"error": {"message": "stale project"}})
        return httpx.Response(200, json={"projects": [{"projectId": "good-proj", "name": "Good Proj"}]})

    monkeypatch.setattr(google_ai_account.httpx, "get", fake_get)
    projs = google_ai_account.list_gcp_projects("tok-123")
    assert len(get_headers) == 2
    assert get_headers[0].get("x-goog-user-project") == "stale-project-id"
    assert "x-goog-user-project" not in get_headers[1]
    assert projs == [{"project_id": "good-proj", "name": "Good Proj"}]
