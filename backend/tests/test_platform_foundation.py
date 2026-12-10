"""Integration invariants across the existing reader, agent, and AI provider stacks."""
import json

import claude
import config
import google_ai_account
import llm


def test_every_ai_task_runs_on_google_vertex_and_a_leftover_choice_cannot_change_it(tmp_path, monkeypatch):
    from agent_runtime import provider_settings
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    (tmp_path / "assistant_provider.json").write_text(json.dumps({"provider": "cerebras"}))
    monkeypatch.setattr(google_ai_account, "ready", lambda: True)
    assert llm.route(llm.Task.ASSISTANT)[0] == "google_vertex"
    assert claude.account_choice() == "google_vertex" and claude.is_configured() and llm.assistant_configured()
    assert provider_settings.clear_legacy_ai_keys() == ["provider_choice"]


def test_without_ai_credentials_there_is_no_in_app_ai(tmp_path, monkeypatch):
    """No own-key path: AI requires Google Sign-In + GCP project or official CLI session."""
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(google_ai_account, "ready", lambda: False)
    monkeypatch.setattr(google_ai_account, "signed_in", lambda: False)
    assert llm.assistant_client() is None and not llm.assistant_configured()
    assert claude.get_client() is None and not claude.is_configured()
    assert "Settings" in claude.no_ai_message()
