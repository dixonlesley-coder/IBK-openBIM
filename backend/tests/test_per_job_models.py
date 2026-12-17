"""Tests for per-job AI model selection, API persistence, and job client routing."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import ai_features
import claude
import config
import google_ai_account
import llm
import main
from agent_runtime import cli_provider, provider_settings, vertex_provider


@pytest.fixture()
def ai_workspace(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "WORKSPACE_DIR", str(tmp_path))
    mem: dict = {}
    google_ai_account.set_memory_only_for_tests(mem)
    google_ai_account.save_config(project_id="test-proj", location="global")
    google_ai_account._session_store().save({
        "source": "google_oauth",
        "access_token": "tok-test",
        "refresh_token": "rtok-test",
        "expires_at": 4_000_000_000,
        "profile": {"email": "est@example.com", "name": "Estimator"},
    })
    yield tmp_path
    google_ai_account.set_memory_only_for_tests(None)


def test_per_job_model_persistence_and_inheritance(ai_workspace):
    # Default inherits cleanly across every job
    assert provider_settings.selection() == {"provider": "google_vertex", "model": "gemini-2.5-flash"}
    assert provider_settings.job_models() == {}
    assert provider_settings.model_for("assistant") == "gemini-2.5-flash"
    assert provider_settings.model_for("rebar_detail") == "gemini-2.5-flash"

    # Set per-job overrides without clobbering default model
    provider_settings.set_provider(
        "google_vertex",
        model="gemini-2.5-flash",
        job_models={
            "plan_indexer": "gemini-2.5-pro",
            "rebar_detail": "claude-sonnet-4-5@20250929",
            "scale_read": "gemini-2.5-flash-lite",
            "unknown_ignored": "foo",
            "reasoning": "",
        },
    )
    # selection() stays exact 2-key dict for backward compatibility
    assert provider_settings.selection() == {"provider": "google_vertex", "model": "gemini-2.5-flash"}
    assert provider_settings.job_models() == {
        "plan_indexer": "gemini-2.5-pro",
        "rebar_detail": "claude-sonnet-4-5@20250929",
        "scale_read": "gemini-2.5-flash-lite",
    }

    # Feature -> Job mapping
    assert provider_settings.job_for_feature("doors") == "vision_takeoff"
    assert provider_settings.job_for_feature("dwg_frames") == "scale_read"
    assert provider_settings.job_for_feature("rebar_detail") == "rebar_detail"
    assert provider_settings.job_for_feature("mail_ingestion") == "document_extract"
    assert provider_settings.job_for_feature("reason") == "reasoning"

    # Resolved per-job models
    assert provider_settings.model_for("plan_indexer") == "gemini-2.5-pro"
    assert provider_settings.model_for("structural_rebar") == "claude-sonnet-4-5@20250929"
    assert provider_settings.model_for("dwg_frames") == "gemini-2.5-flash-lite"
    assert provider_settings.model_for("doors") == "gemini-2.5-flash"

    # Changing only default model preserves existing job_models
    provider_settings.set_provider("google_vertex", model="gemini-3-flash-preview")
    assert provider_settings.selection() == {"provider": "google_vertex", "model": "gemini-3-flash-preview"}
    assert provider_settings.model_for("rebar_detail") == "claude-sonnet-4-5@20250929"
    assert provider_settings.model_for("vision_takeoff") == "gemini-3-flash-preview"

    # llm.route honors job overrides
    provider_settings.set_provider(
        "google_vertex",
        job_models={
            "plan_indexer": "gemini-2.5-pro",
            "rebar_detail": "claude-sonnet-4-5@20250929",
            "document_extract": "gemini-2.5-flash",
            "reasoning": "claude-opus-4-5@20251101",
        },
    )
    assert llm.route(llm.Task.EXTRACT) == ("google_vertex", "gemini-2.5-flash")
    assert llm.route(llm.Task.REASON) == ("google_vertex", "claude-opus-4-5@20251101")
    assert claude.reason_model() == "claude-opus-4-5@20251101"
    assert claude.extract_model() == "gemini-2.5-flash"
    assert claude.assistant_model() == "gemini-3-flash-preview"


def test_per_job_api_and_cross_cli_routing(ai_workspace, monkeypatch):
    client = TestClient(main.app)
    r_put = client.put(
        "/api/settings/assistant-provider",
        json={
            "provider": "google_vertex",
            "model": "gemini-2.5-flash",
            "job_models": {
                "rebar_detail": "claude-sonnet-4-5@20250929",
                "plan_indexer": "gemini-2.5-pro",
            },
        },
    )
    assert r_put.status_code == 200, r_put.text
    st = r_put.json()
    assert st["model"] == "gemini-2.5-flash"
    assert st["job_models"] == {
        "rebar_detail": "claude-sonnet-4-5@20250929",
        "plan_indexer": "gemini-2.5-pro",
    }
    by_id = {j["id"]: j for j in st["jobs"]}
    assert by_id["rebar_detail"]["effective_model"] == "claude-sonnet-4-5@20250929"
    assert by_id["assistant"]["effective_model"] == "gemini-2.5-flash"

    # ai_features.require_ai_client resolves per-job model onto VertexAIClient
    cli_obj, resolved_model = ai_features.require_ai_client("rebar_detail")
    assert resolved_model == "claude-sonnet-4-5@20250929"
    assert isinstance(cli_obj, vertex_provider.VertexAIClient)
    assert cli_obj.model == "claude-sonnet-4-5@20250929"

    # Cross-CLI routing: signed into antigravity_cli + claude_cli available too
    google_ai_account._session_store().save({
        "source": "antigravity_cli",
        "cli_authenticated": True,
        "profile": {"email": "dev@example.com", "name": "Dev"},
    })
    monkeypatch.setattr(
        "cli_auth_bridge.detect_cli_tools",
        lambda: {
            "agy": {"installed": True, "signed_in": True, "path": "/usr/bin/agy"},
            "claude": {"installed": True, "signed_in": True, "path": "/usr/bin/claude"},
        },
    )
    provider_settings.set_provider(
        "google_vertex",
        model="agy-default",
        job_models={"rebar_detail": "claude-sonnet-4-5", "plan_indexer": "agy-default"},
    )
    status_both = provider_settings.status()
    assert "antigravity_cli" in status_both["available_backends"]
    assert "claude_cli" in status_both["available_backends"]
    assert any(m["id"] == "claude-sonnet-4-5" for m in status_both["models"])

    c_rebar, m_rebar = ai_features.require_ai_client("rebar_detail")
    assert isinstance(c_rebar, cli_provider.CliProviderClient)
    assert c_rebar.backend == "claude"
    assert m_rebar == "claude-sonnet-4-5"

    c_idx, m_idx = ai_features.require_ai_client("plan_indexer")
    assert isinstance(c_idx, cli_provider.CliProviderClient)
    assert c_idx.backend == "antigravity"
    assert m_idx == "agy-default"


def test_agy_live_model_discovery_and_assistant_stream_model_override(ai_workspace, tmp_path, monkeypatch):
    import stat
    import sys
    from fastapi.testclient import TestClient

    import claude
    import cli_auth_bridge
    import google_ai_account
    import main
    from agent_runtime import cli_provider

    fake_agy = tmp_path / "fake_agy.py"
    fake_agy.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "args = sys.argv[1:]\n"
        "if '--model' in args and '__list_models__' in args:\n"
        "    sys.stderr.write(\n"
        "        'error: invalid model selection -- Available models: '\n"
        "        'Gemini 4 Neon (High) Gemini 4 Carbon (Medium) '\n"
        "        'Orchestrator (Neon) Claude Sonnet 5.5 (High)\\n'\n"
        "    )\n"
        "    sys.exit(1)\n"
        "sys.stderr.write('unknown subcommand\\n')\n"
        "sys.exit(2)\n",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR | stat.S_IWUSR)

    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))
    cli_auth_bridge.clear_probe_cache()
    cli_provider.clear_resolved_model_cache()
    monkeypatch.setattr(google_ai_account, "session_source", lambda: "antigravity_cli")
    monkeypatch.setattr(google_ai_account, "ready", lambda: True)
    monkeypatch.setattr(
        cli_auth_bridge,
        "detect_cli_tools",
        lambda fresh=False: {
            "agy": {"installed": True, "signed_in": True, "email": "dev@example.com"},
            "claude": {"installed": True, "signed_in": True, "email": "dev@example.com"},
        },
    )

    tc = TestClient(main.app)
    r = tc.get("/api/settings/assistant-provider", params={"fresh": 1})
    assert r.status_code == 200
    status = r.json()
    by_id = {m["id"]: m for m in status["models"]}
    assert "Gemini 4 Neon (High)" in by_id and by_id["Gemini 4 Neon (High)"]["backend"] == "antigravity_cli"
    assert "Gemini 4 Carbon (Medium)" in by_id and by_id["Gemini 4 Carbon (Medium)"]["backend"] == "antigravity_cli"
    assert "Claude Sonnet 5.5 (High)" in by_id and by_id["Claude Sonnet 5.5 (High)"]["backend"] == "antigravity_cli"
    assert not any("orchestrator" in mid.lower() for mid in by_id)
    assert "claude-sonnet-4-5" in by_id and by_id["claude-sonnet-4-5"]["backend"] == "claude_cli"

    c_agy = claude.get_client(model="Gemini 4 Neon (High)", job="assistant")
    assert isinstance(c_agy, cli_provider.CliProviderClient)
    assert c_agy.backend == "antigravity"
    assert c_agy.model == "Gemini 4 Neon (High)"

    c_claude = claude.get_client(model="claude-sonnet-4-5", job="assistant")
    assert isinstance(c_claude, cli_provider.CliProviderClient)
    assert c_claude.backend == "claude"
    assert c_claude.model == "claude-sonnet-4-5"

    seen: dict = {}

    def fake_chat(project_id, message, history, user="", attachments=None, base_url="", on_event=None, model=None, **kw):
        seen["model"] = model
        return {"reply": "Using selected model.", "actions": []}

    monkeypatch.setattr(claude, "is_configured", lambda: True)
    monkeypatch.setattr(main, "_chat_entry", lambda: fake_chat)

    sr = tc.post("/api/assistant/stream", json={"message": "hi", "model": "Gemini 4 Neon (High)"})
    assert sr.status_code == 200
    assert seen["model"] == "Gemini 4 Neon (High)"


def test_agy_models_subcommand_parses_tsv_display_names(ai_workspace, tmp_path, monkeypatch):
    """Real `agy models` rejects `--output-format` and emits `slug\\tDisplay Name` TSV lines on stdout."""
    import stat
    import sys

    import cli_auth_bridge
    from agent_runtime import cli_provider

    fake_agy = tmp_path / "fake_agy_tsv.py"
    fake_agy.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "args = sys.argv[1:]\n"
        "if '--output-format' in args:\n"
        "    sys.stderr.write('Error: flags provided but not defined: -output-format\\n')\n"
        "    sys.exit(1)\n"
        "if args == ['models']:\n"
        "    sys.stderr.write('Fetching available models...\\n')\n"
        "    sys.stdout.write(\n"
        "        'gemini-4-neon-high\\tGemini 4 Neon (High)\\n'\n"
        "        'gemini-4-carbon-medium\\tGemini 4 Carbon (Medium)\\n'\n"
        "        'gemini-pro-orchestrator-neon\\tOrchestrator (Neon)\\n'\n"
        "        'claude-sonnet-5-5-high\\tClaude Sonnet 5.5 (High)\\n'\n"
        "    )\n"
        "    sys.exit(0)\n"
        "sys.exit(2)\n",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR | stat.S_IWUSR)

    monkeypatch.setenv("OTP_AGY_BIN", str(fake_agy))
    cli_auth_bridge.clear_probe_cache()
    cli_provider.clear_resolved_model_cache()

    entries = cli_auth_bridge.probe_agy_models(fresh=True)
    by_id = {m["id"]: m for m in entries}
    assert set(by_id) == {
        "gemini-4-neon-high",
        "gemini-4-carbon-medium",
        "claude-sonnet-5-5-high",
    }
    assert by_id["gemini-4-neon-high"]["name"] == "Gemini 4 Neon (High)"
    assert by_id["gemini-4-neon-high"]["family"] == "gemini"
    assert by_id["gemini-4-neon-high"]["backend"] == "antigravity_cli"
    assert by_id["gemini-4-carbon-medium"]["name"] == "Gemini 4 Carbon (Medium)"
    assert by_id["claude-sonnet-5-5-high"]["name"] == "Claude Sonnet 5.5 (High)"
    assert by_id["claude-sonnet-5-5-high"]["family"] == "claude"
    assert by_id["claude-sonnet-5-5-high"]["backend"] == "antigravity_cli"
    assert "gemini-pro-orchestrator-neon" not in by_id

