"""Reliability tests for CLI auth auto-adoption, model probing/routing, stdin prompts, error surfacing, and index-first loop handling."""
from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import ai_features
import chat_runtime
import claude
import cli_auth_bridge
import google_ai_account
from agent_core import loop
from agent_core.registry import Context
from agent_runtime import cli_provider, provider_settings
from agent_runtime.cerebras_provider import ProviderFailure
from agent_runtime.cli_provider import CliProviderClient


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR | stat.S_IWUSR)
    return path


@pytest.fixture
def isolated_cli(monkeypatch, tmp_path):
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_SECRET_KEY", "test-reliability-secret-key")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OTP_AGY_BIN", raising=False)
    monkeypatch.delenv("OTP_CLAUDE_BIN", raising=False)
    monkeypatch.delenv("OTP_ENABLE_CLI_PROBE_IN_TESTS", raising=False)

    mem: dict = {}
    google_ai_account.set_memory_only_for_tests(mem)
    google_ai_account.forget(clear_config=True)
    cli_auth_bridge.clear_probe_cache()
    cli_provider.clear_resolved_model_cache()
    yield tmp_path
    google_ai_account.forget(clear_config=True)
    google_ai_account.set_memory_only_for_tests(None)
    cli_auth_bridge.clear_probe_cache()
    cli_provider.clear_resolved_model_cache()


def test_probe_agy_models_parses_two_column_table(isolated_cli, monkeypatch):
    fake_agy = _write_exec(
        isolated_cli / "bin" / "agy",
        """
import sys
args = sys.argv[1:]
if args[:1] == ["models"] and "--output-format" in args:
    sys.exit(2)
if args == ["models"]:
    print("claude-opus-4-6-thinking    Claude Opus 4.6 (Thinking)")
    print("gemini-3.1-pro              Gemini 3.1 Pro")
    print("orchestrator-neon           Orchestrator (Neon)")
    sys.exit(0)
sys.exit(1)
""",
    )
    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))

    models = cli_auth_bridge.probe_agy_models(fresh=True)
    by_id = {m["id"]: m for m in models}
    assert "claude-opus-4-6-thinking" in by_id
    assert by_id["claude-opus-4-6-thinking"]["name"] == "Claude Opus 4.6 (Thinking)"
    assert by_id["claude-opus-4-6-thinking"]["backend"] == "antigravity_cli"
    assert by_id["gemini-3.1-pro"]["name"] == "Gemini 3.1 Pro"
    assert "orchestrator-neon" not in by_id


def test_discovered_agy_slug_routes_to_antigravity_and_keeps_provider_effective_model(isolated_cli, monkeypatch):
    fake_agy = _write_exec(
        isolated_cli / "bin" / "agy",
        """
import json, sys
if sys.argv[1:] == ["usage", "--output-format", "json"]:
    print(json.dumps({"email": "estimator@example.test"}))
    sys.exit(0)
print(json.dumps({"response": "ok"}))
""",
    )
    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))
    google_ai_account.sign_in_with_cli_session("antigravity_cli", email="estimator@example.test")
    cli_provider.record_discovered_agy_models(["claude-opus-4-6-thinking", "gemini-3.1-pro"])

    assert claude._looks_claude_cli_model("claude-opus-4-6-thinking") is False
    assert claude._looks_agy_cli_model("claude-opus-4-6-thinking") is True
    assert claude._looks_agy_cli_model("gemini-3.1-pro") is True

    client = claude.get_client(model="claude-opus-4-6-thinking")
    assert isinstance(client, CliProviderClient)
    assert client.backend == "antigravity"
    assert provider_settings._effective_model_for_cli("claude-opus-4-6-thinking") == "claude-opus-4-6-thinking"


def test_auto_adopt_cli_session_respects_explicit_sign_out(isolated_cli, monkeypatch):
    fake_agy = _write_exec(
        isolated_cli / "bin" / "agy",
        """
import json, sys
if sys.argv[1:] == ["usage", "--output-format", "json"]:
    print(json.dumps({"email": "builder@example.test"}))
    sys.exit(0)
""",
    )
    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))

    assert google_ai_account.signed_in() is True
    assert google_ai_account.session_source() == "antigravity_cli"
    assert ai_features.vision_available() is True

    google_ai_account.sign_out()
    assert google_ai_account.prefs().get("explicit_sign_out") is True
    assert google_ai_account.signed_in() is False
    assert ai_features.vision_available() is False


def test_cli_provider_stdin_delivery_flags_and_unknown_flag_fallback(isolated_cli, monkeypatch):
    claude_rec = isolated_cli / "claude_calls.jsonl"
    fake_claude = _write_exec(
        isolated_cli / "bin" / "claude",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
stdin_text = sys.stdin.read()
Path({str(claude_rec)!r}).open("a").write(json.dumps({{"argv": argv, "stdin_len": len(stdin_text)}}) + "\\n")
print(json.dumps({{"type": "result", "result": "Claude stdin OK", "usage": {{"input_tokens": 10, "output_tokens": 2}}}}))
""",
    )
    monkeypatch.setenv("OTP_CLAUDE_BIN", str(fake_claude))

    cc = CliProviderClient(backend="claude", model="sonnet")
    huge = "X" * (cli_provider.CLI_STDIN_THRESHOLD + 500)
    msg = cc.messages.create(max_tokens=64, messages=[{"role": "user", "content": huge}])
    assert msg.content[0].text == "Claude stdin OK"
    c_call = json.loads(claude_rec.read_text().splitlines()[-1])
    argv = c_call["argv"]
    assert "--bare" not in argv
    assert "--no-session-persistence" in argv
    assert "--disable-slash-commands" in argv
    assert "--disallowedTools" in argv
    dis_val = argv[argv.index("--disallowedTools") + 1]
    assert dis_val != "*" and "Bash" in dis_val
    # Prompt passed via stdin, not stuffed after -p
    p_idx = argv.index("-p")
    assert argv[p_idx + 1].startswith("--")
    assert len(huge) <= c_call["stdin_len"]

    # Antigravity CLI: stdin stream-json, large schema file, unknown-flag fallback, and stream ERROR check
    agy_rec = isolated_cli / "agy_calls.jsonl"
    fake_agy = _write_exec(
        isolated_cli / "bin" / "agy",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
stdin_raw = sys.stdin.read()
Path({str(agy_rec)!r}).open("a").write(json.dumps({{"argv": argv, "stdin": stdin_raw[:120]}}) + "\\n")
if "--disable-slash-commands" in argv:
    sys.stderr.write("error: unknown option '--disable-slash-commands'\\n")
    sys.exit(2)
if any("TRIGGER_ERR" in x for x in argv) or "TRIGGER_ERR" in stdin_raw:
    print(json.dumps({{"event": "result", "status": "ERROR", "error": "model boom"}}))
    sys.exit(0)
if "--input-format" in argv:
    line = json.loads(stdin_raw.strip().splitlines()[0])
    assert line["event"] == "user"
    schema_arg = argv[argv.index("--json-schema") + 1] if "--json-schema" in argv else ""
    if schema_arg:
        assert schema_arg.startswith("{{") or Path(schema_arg).exists()
        print(json.dumps({{"event": "result", "result": {{"structured_output": {{"reply": "", "tool_calls": [{{"name": "list_sheets", "arguments": {{}}}}]}}}}}}))
    else:
        print(json.dumps({{"event": "step_update", "step_update": {{"text_delta": "Agy OK"}}}}))
        print(json.dumps({{"event": "result", "result": {{"response": "Agy OK"}}}}))
    sys.exit(0)
print(json.dumps({{"response": "Short OK"}}))
""",
    )
    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))
    ac = CliProviderClient(backend="antigravity", model="Gemini 4 Carbon (High)")
    huge_agy = "Y" * 25000
    tools = [{"name": "list_sheets", "description": "List sheets", "input_schema": {"type": "object", "properties": {}}}]
    tmsg = ac.messages.create(max_tokens=64, messages=[{"role": "user", "content": huge_agy}], tools=tools)
    assert tmsg.stop_reason == "tool_use" and tmsg.content[0].name == "list_sheets"
    # Retried once cleanly when --disable-slash-commands was unknown while keeping stream-json stdin (>24k)
    agy_calls = [json.loads(ln) for ln in agy_rec.read_text().splitlines()]
    assert len(agy_calls) == 2
    assert "--input-format" in agy_calls[1]["argv"]

    # Large schemas (>1500 chars) are written to tmp_dir/schema.json for antigravity
    big_schema = {"type": "object", "properties": {"x": {"type": "string", "description": "D" * 1700}}}
    built = ac._build_args(
        cli_bin="agy",
        prompt=huge_agy,
        target_model="Gemini 4 Carbon (High)",
        output_format="stream-json",
        stream_partial=False,
        tmp_dir=isolated_cli,
        has_images=False,
        schema_obj=big_schema,
        use_stdin=True,
    )
    assert str(isolated_cli / "schema.json") in built
    assert (isolated_cli / "schema.json").exists()

    with pytest.raises(ProviderFailure) as err_info:
        with ac.messages.stream(max_tokens=64, messages=[{"role": "user", "content": "TRIGGER_ERR"}]) as st:
            list(st.text_stream)
    assert "model boom" in str(err_info.value)


def test_deterministic_cli_errors_surface_user_friendly_message():
    err = cli_provider._make_cli_failure("antigravity", "invalid model selection: bad-slug. Available models: foo, bar")
    assert err.status_code == 400
    assert err.code == "model_not_found"
    code, msg = chat_runtime.classify_error(err)
    assert code == "error"
    assert "bad-slug" in msg
    assert "Settings → Account & AI" in msg


def test_loop_index_first_uses_system_context_and_populates_route_and_done_tool(monkeypatch):
    from agent_core import loop as loop_mod

    monkeypatch.setattr(
        loop_mod,
        "_index_first",
        lambda pid, msg: ("index_note_facts", {"json": {"from": "the plan index", "notes": [{"number": "5", "text": "FICTIONAL TEST NOTE"}]}}),
    )

    seen_reqs: list[dict] = []

    class DummyMessages:
        def create(self, **kwargs):
            seen_reqs.append(kwargs)
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="Note 5 states FICTIONAL TEST NOTE.")],
                usage=SimpleNamespace(input_tokens=10, output_tokens=5),
                model="gemini-3.1-pro",
            )

    dummy_client = SimpleNamespace(backend="antigravity", model="gemini-3.1-pro", messages=DummyMessages())
    events: list[tuple[str, dict]] = []
    ctx = Context(project_id="p1", local_schemas=[])
    res = loop.run(
        "What does note 5 say?",
        [],
        ctx,
        client=dummy_client,
        model="gemini-3.1-pro",
        on_event=lambda k, d: events.append((k, d)),
    )

    assert len(seen_reqs) == 1
    assert "FICTIONAL TEST NOTE" in seen_reqs[0]["system"]
    for m in seen_reqs[0]["messages"]:
        content = m.get("content")
        if isinstance(content, list):
            assert not any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content)

    done_events = [d for k, d in events if k == "done_tool"]
    assert done_events and done_events[0].get("tool") == "index_note_facts" and "name" not in done_events[0]
    assert res["route"]["model"] == "gemini-3.1-pro"
    assert res["route"]["provider"] == "antigravity"
