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
