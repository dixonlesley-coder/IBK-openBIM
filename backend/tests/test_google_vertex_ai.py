"""End-to-end tests for Google Sign-In + Google Cloud Vertex AI (Gemini & Claude).

Verifies:
- Google OAuth PKCE start + ``/auth/callback`` exchange + userinfo + GCP project auto-discovery + Drive scope
- 1-click local ``gcloud`` ADC & Gemini CLI sign-in
- ``/api/ai/account``, ``/api/ai/extensions``, ``/api/ai/added-models`` readiness
- Switching between Gemini (``gemini-2.5-pro``) and Claude (``claude-sonnet-4-5@20250929``) via ``PUT /api/settings/assistant-provider``
- Full ``llm.complete``, streaming ``.messages.stream``, and multi-turn ``tool_use``/``tool_result`` with
  Gemini ``thoughtSignature`` preservation and Vertex Claude ``rawPredict`` / ``streamRawPredict`` SSE
"""
from __future__ import annotations

import json
import time
import urllib.parse
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import ai_features
import claude
import google_ai_account
import llm
import main
from agent_core import loop as agent_loop
from agent_runtime import provider_settings, vertex_provider


@pytest.fixture
def google_env(monkeypatch, tmp_path):
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_SECRET_KEY", "test-google-vertex-secret-key-1234")
    monkeypatch.setenv("HOME", str(tmp_path / "empty_home"))
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("VERTEX_AI_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("GCLOUD_PROJECT", raising=False)
    monkeypatch.delenv("VERTEX_AI_LOCATION", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION", raising=False)

    mem: dict = {}
    google_ai_account.set_memory_only_for_tests(mem)
    google_ai_account.forget(clear_config=True)

    yield tmp_path

    google_ai_account.forget(clear_config=True)
    google_ai_account.set_memory_only_for_tests(None)


@pytest.fixture
def client(google_env):
    return TestClient(main.app, base_url="http://127.0.0.1:8765")


def _mock_google_oauth(monkeypatch, *, userinfo_status: int = 200, projects: list[dict] | None = None):
    calls: list[tuple[str, str, dict]] = []
    project_rows = projects if projects is not None else [
        {"projectId": "acme-vertex-prod", "name": "Acme Vertex Prod"},
        {"projectId": "acme-vertex-dev", "name": "Acme Vertex Dev"},
    ]

    def fake_post(url: str, data=None, timeout=None, **_kw):
        calls.append(("POST", url, dict(data or {})))
        if url == google_ai_account.TOKEN_URL:
            grant = (data or {}).get("grant_type")
            if grant == "authorization_code":
                return httpx.Response(200, json={
                    "access_token": "goog-at-initial",
                    "refresh_token": "goog-rt-initial",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                })
            if grant == "refresh_token":
                return httpx.Response(200, json={
                    "access_token": "goog-at-refreshed",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                })
        if url == google_ai_account.REVOKE_URL:
            return httpx.Response(200, json={})
        raise AssertionError(f"Unexpected POST to {url}")

    def fake_get(url: str, params=None, headers=None, timeout=None, **_kw):
        calls.append(("GET", url, dict(params or {})))
        if url == google_ai_account.USERINFO_URL:
            if userinfo_status != 200:
                return httpx.Response(userinfo_status, json={"error": "forbidden"})
            return httpx.Response(200, json={
                "email": "estimator@acme-floors.example",
                "name": "Pat Estimator",
                "picture": "https://lh3.googleusercontent.com/avatar.png",
                "hd": "acme-floors.example",
            })
        if url == google_ai_account.PROJECTS_URL:
            return httpx.Response(200, json={"projects": project_rows})
        raise AssertionError(f"Unexpected GET to {url}")

    monkeypatch.setattr(google_ai_account.httpx, "post", fake_post)
    monkeypatch.setattr(google_ai_account.httpx, "get", fake_get)
    return calls


def test_google_oauth_pkce_flow_and_project_discovery(client, monkeypatch):
    # Signed out before configuring OAuth client
    r_start_missing = client.post("/api/account/start", json={"intent": "signin"})
    assert r_start_missing.status_code == 400
    assert r_start_missing.json()["detail"]["code"] == "oauth_client_missing"

    # Configure OAuth client (client_secret must never be returned in GET)
    r_save = client.put("/api/account/google/config", json={
        "client_id": "12345.apps.googleusercontent.com",
        "client_secret": "super-secret-value",
        "location": "us-central1",
    })
    assert r_save.status_code == 200
    cfg = client.get("/api/account/google/config").json()
    assert cfg["client_id"] == "12345.apps.googleusercontent.com"
    assert cfg["has_client_secret"] is True
    assert cfg["oauth_configured"] is True
    assert cfg["location"] == "us-central1"
    assert "super-secret-value" not in json.dumps(cfg)
    assert any(m["id"] == "gemini-2.5-flash" for m in cfg["models"])
    assert "global" in cfg["locations"]

    # Start OAuth PKCE
    r_start = client.post("/api/account/start", json={"intent": "signin", "next": "/settings#account-ai"})
    assert r_start.status_code == 200
    auth_url = r_start.json()["authorize_url"]
    parsed = urllib.parse.urlsplit(auth_url)
    qs = dict(urllib.parse.parse_qsl(parsed.query))
    assert parsed.scheme == "https" and parsed.netloc == "accounts.google.com"
    assert qs["client_id"] == "12345.apps.googleusercontent.com"
    assert qs["redirect_uri"] == "http://127.0.0.1:8765/auth/callback"
    assert qs["code_challenge_method"] == "S256" and len(qs["code_challenge"]) == 43
    assert "https://www.googleapis.com/auth/cloud-platform" in qs["scope"]

    # GET /auth/start redirects to Google
    r_redir = client.get("/auth/start", follow_redirects=False)
    assert r_redir.status_code == 302
    assert r_redir.headers["location"].startswith("https://accounts.google.com/o/oauth2/v2/auth")

    # Complete callback
    calls = _mock_google_oauth(monkeypatch)
    cb = client.get(f"/auth/callback?code=auth-code-1&state={qs['state']}")
    assert cb.status_code == 200
    assert "Signed in with Google. You can return to IBK-openBIM and close this tab." in cb.text
    assert 'href="/settings#account-ai"' in cb.text

    # State is single-use
    replay = client.get(f"/auth/callback?code=auth-code-1&state={qs['state']}")
    assert replay.status_code == 400

    # Account view + auto-selected project
    acct = client.get("/api/account").json()
    assert acct["state"] == "signed_in"
    assert acct["profile"]["email"] == "estimator@acme-floors.example"
    assert acct["google"]["ready"] is True
    assert acct["google"]["project_id"] == "acme-vertex-prod"
    assert "goog-at-initial" not in json.dumps(acct)
    assert "goog-rt-initial" not in json.dumps(acct)

    # Project discovery & refresh & AI extensions
    projs = client.get("/api/account/google/projects").json()["projects"]
    assert [p["project_id"] for p in projs] == ["acme-vertex-prod", "acme-vertex-dev"]
    refreshed = client.get("/api/account?refresh=true").json()
    assert refreshed["state"] == "signed_in"
    assert google_ai_account.has_drive_scope() is True
    assert google_ai_account.get_drive_access_token()[0] == "goog-at-initial"
    ext = client.get("/api/ai/extensions").json()
    assert ext["signed_in"] is True and ext["vision_ready"] is True and ext["drive_backup_ready"] is True
    models_res = client.get("/api/ai/added-models").json()
    assert models_res["vision_ready"] is True and models_res["added"]["doors"] is True

    # Sign out revokes and clears
    out = client.post("/api/account/signout").json()
    assert out["state"] == "signed_out"
    assert any(c[1] == google_ai_account.REVOKE_URL for c in calls)


def test_local_cli_signin_gcloud_adc_and_gemini_cli(client, google_env, monkeypatch):
    # No local CLI credentials -> 400 with clear message
    r_none = client.post("/api/account/google/local-signin")
    assert r_none.status_code == 400
    assert r_none.json()["detail"]["code"] == "local_cli_not_found"

    # 1) gcloud ADC credentials
    gcloud_dir = google_env / "empty_home" / ".config" / "gcloud"
    gcloud_dir.mkdir(parents=True)
    adc_path = gcloud_dir / "application_default_credentials.json"
    adc_path.write_text(json.dumps({
        "type": "authorized_user",
        "client_id": "gcloud-adc-client.apps.googleusercontent.com",
        "client_secret": "gcloud-adc-secret",
        "refresh_token": "rt-gcloud-1",
        "quota_project_id": "proj-from-adc",
    }))

    cfg = client.get("/api/account/google/config").json()
    assert cfg["local_cli"]["available"] is True
    assert cfg["local_cli"]["source"] == "gcloud_adc"
    assert cfg["local_cli"]["detected_project_id"] == "proj-from-adc"

    _mock_google_oauth(monkeypatch, projects=[])
    res = client.post("/api/account/google/local-signin")
    assert res.status_code == 200
    body = res.json()
    assert body["state"] == "signed_in"
    assert body["google"]["project_id"] == "proj-from-adc"
    assert body["google"]["ready"] is True

    # Reset and test Gemini CLI credentials fallback (even if userinfo returns 403)
    client.post("/api/account/signout")
    google_ai_account.forget(clear_config=True)
    adc_path.unlink()
    gemini_dir = google_env / "empty_home" / ".gemini"
    gemini_dir.mkdir(parents=True)
    (gemini_dir / "oauth_creds.json").write_text(json.dumps({
        "client_id": "gemini-cli-client.apps.googleusercontent.com",
        "refresh_token": "rt-gemini-cli-1",
    }))
    _mock_google_oauth(monkeypatch, userinfo_status=403, projects=[{"projectId": "proj-gemini", "name": "Gemini"}])
    res2 = client.post("/api/account/google/local-signin")
    assert res2.status_code == 200
    b2 = res2.json()
    assert b2["state"] == "signed_in"
    assert b2["profile"]["email"] == "local-google-user"
    assert b2["google"]["project_id"] == "proj-gemini"


def test_ai_account_feature_flags_and_provider_switching(client, google_env, monkeypatch):
    # Signed out: plan_indexer is local, hosted_models & mail_ingestion require Google Sign-In + project
    acct = client.get("/api/ai/account").json()
    assert acct["signed_in"] is False
    assert acct["vision_ready"] is False
    assert acct["drive_backup_ready"] is False
    assert ai_features.has("plan_indexer") is True

    with pytest.raises(ai_features.AiSignInRequired) as exc_info:
        ai_features.require("hosted_models")
    detail = exc_info.value.detail()
    assert "Sign in with Google" in detail["message"]
    assert detail["sign_in_url"] == "/settings#account-ai"

    # Sign in with Google, without a project_id yet -> signed_in=True, ready=False
    google_ai_account.save_config(client_id="cid.apps.googleusercontent.com")
    _mock_google_oauth(monkeypatch, projects=[])
    auth_url = client.post("/api/account/start", json={}).json()["authorize_url"]
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(auth_url).query))["state"]
    assert client.get(f"/auth/callback?code=c1&state={state}").status_code == 200

    assert google_ai_account.signed_in() is True
    assert google_ai_account.ready() is False
    assert "Select your Google Cloud project" in claude.no_ai_message()
    acct2 = client.get("/api/ai/account").json()
    assert acct2["signed_in"] is True
    assert acct2["vision_ready"] is False

    # Configure project_id -> hosted_models & mail_ingestion unlock
    client.put("/api/account/google/config", json={"project_id": "my-vertex-project", "location": "global"})
    acct3 = client.get("/api/ai/account").json()
    assert acct3["vision_ready"] is True
    assert acct3["drive_backup_ready"] is True
    assert ai_features.has("hosted_models") is True
    assert ai_features.has("mail_ingestion") is True
    assert claude.account_choice() == "google_vertex"
    assert claude.is_configured() is True

    # Legacy assistant_provider.json maps cleanly to gemini-2.5-flash
    provider_settings._path().write_text(json.dumps({"version": 3, "provider": "legacy_gateway", "model": "claude-sonnet-5-5"}))
    assert provider_settings.selection() == {"provider": "google_vertex", "model": "gemini-2.5-flash"}
    assert provider_settings.clear_legacy_ai_keys() == ["provider_choice"]

    # Reject API keys with 409
    bad = client.put("/api/settings/assistant-provider", json={"provider": "google_vertex", "key": "AIzaFakeKey"})
    assert bad.status_code == 409
    assert "No API keys are used" in bad.json()["detail"]

    # Switch to gemini-2.5-pro
    r_gem = client.put("/api/settings/assistant-provider", json={"provider": "google_vertex", "model": "gemini-2.5-pro"})
    assert r_gem.status_code == 200
    assert r_gem.json()["provider"] == "google_vertex"
    assert r_gem.json()["model"] == "gemini-2.5-pro"
    assert r_gem.json()["label"] == "Google Cloud Vertex AI"
    assert r_gem.json()["configured"] is True
    for t in llm.Task:
        assert llm.route(t) == ("google_vertex", "gemini-2.5-pro")

    # Switch to claude-sonnet-4-5@20250929
    r_cla = client.put("/api/settings/assistant-provider", json={"provider": "google_vertex", "model": "claude-sonnet-4-5@20250929"})
    assert r_cla.status_code == 200
    assert r_cla.json()["model"] == "claude-sonnet-4-5@20250929"
    assert claude.assistant_model() == "claude-sonnet-4-5@20250929"
    assert claude.extract_model() == "claude-sonnet-4-5@20250929"

    # Step-up mapping
    assert claude.step_up("gemini-2.5-flash-lite") == "gemini-2.5-flash"
    assert claude.step_up("claude-haiku-4-5@20251001") == "claude-sonnet-4-5@20250929"
    assert claude.step_up("gemini-2.5-pro") is None


def test_gemini_multiturn_thought_signature_and_streaming(client, google_env, monkeypatch):
    google_ai_account.save_config(client_id="cid.apps.googleusercontent.com", project_id="proj-vertex-1", location="global")
    _mock_google_oauth(monkeypatch, projects=[{"projectId": "proj-vertex-1", "name": "Proj 1"}])
    auth_url = client.post("/api/account/start", json={}).json()["authorize_url"]
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(auth_url).query))["state"]
    client.get(f"/auth/callback?code=c1&state={state}")
    client.put("/api/settings/assistant-provider", json={"provider": "google_vertex", "model": "gemini-2.5-pro"})

    captured_requests: list[tuple[str, dict, dict]] = []
    turn_counter = {"n": 0}

    def transport_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        headers = dict(request.headers)
        url = str(request.url)
        captured_requests.append((url, headers, body))

        if url.endswith(":generateContent"):
            # Simulate 401 once to verify token refresh & retry
            if headers.get("authorization") == "Bearer goog-at-initial" and len(captured_requests) == 1:
                return httpx.Response(401, json={"error": {"message": "token expired"}})
            turn_counter["n"] += 1
            if turn_counter["n"] == 1:
                return httpx.Response(200, json={
                    "candidates": [{
                        "finishReason": "STOP",
                        "content": {
                            "role": "model",
                            "parts": [
                                {"text": "internal thought", "thought": True},
                                {"functionCall": {"name": "lookup_rooms", "args": {"sheet": "A-101"}},
                                 "thoughtSignature": "sig-gemini-abc123"},
                            ],
                        },
                    }],
                    "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30},
                })
            return httpx.Response(200, json={
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {"role": "model", "parts": [{"text": "Found 3 rooms on A-101."}]},
                }],
                "usageMetadata": {"promptTokenCount": 160, "candidatesTokenCount": 12},
            })

        if "streamGenerateContent" in url:
            sse = (
                'data: {"candidates":[{"content":{"parts":[{"text":"hidden thinking","thought":true}]}}]}\n\n'
                'data: {"candidates":[{"content":{"parts":[{"text":"Hello "}]}}]}\n\n'
                'data: {"candidates":[{"content":{"parts":[{"text":"world!"}]},"finishReason":"STOP"}],'
                '"usageMetadata":{"promptTokenCount":20,"candidatesTokenCount":5}}\n\n'
            )
            return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})

        raise AssertionError(f"Unexpected Vertex URL: {url}")

    mock_http = httpx.Client(transport=httpx.MockTransport(transport_handler))
    real_get_client = claude.get_client
    monkeypatch.setattr(
        claude,
        "get_client",
        lambda: vertex_provider.VertexAIClient(
            model=provider_settings.selection()["model"],
            project_id_source=lambda: google_ai_account.get_config()["project_id"],
            location_source=lambda: google_ai_account.get_config()["location"],
            token_source=google_ai_account.access_token,
            on_token_expired=google_ai_account.refresh_access_token,
            http_client=mock_http,
        ),
    )

    # Turn 1: tool call + 401 refresh retry + thought filtering
    tools = [{"name": "lookup_rooms", "description": "Find rooms", "input_schema": {
        "type": "object", "$schema": "http://json-schema.org/draft-07/schema#",
        "additionalProperties": False, "properties": {"sheet": {"type": ["string", "null"]}}, "required": ["sheet"],
    }}]
    resp1 = llm.complete(
        llm.Task.ASSISTANT,
        system="Be concise.",
        messages=[{"role": "user", "content": "List rooms on A-101"}],
        tools=tools,
        tool_choice={"type": "tool", "name": "lookup_rooms"},
    )
    assert resp1.stop_reason == "tool_use"
    assert len(resp1.content) == 1 and resp1.content[0].type == "tool_use"
    tool_call = resp1.content[0]
    assert tool_call.name == "lookup_rooms" and tool_call.input == {"sheet": "A-101"}
    # First request failed 401, second succeeded with refreshed token
    assert captured_requests[0][1]["authorization"] == "Bearer goog-at-initial"
    assert captured_requests[1][1]["authorization"] == "Bearer goog-at-refreshed"
    assert captured_requests[1][1]["x-goog-user-project"] == "proj-vertex-1"
    assert "publishers/google/models/gemini-2.5-pro:generateContent" in captured_requests[1][0]

    # Turn 2: send tool_result back; verify thoughtSignature is preserved on functionCall!
    resp2 = llm.complete(
        llm.Task.EXTRACT,
        system="Be concise.",
        messages=[
            {"role": "user", "content": "List rooms on A-101"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": tool_call.id, "name": tool_call.name, "input": tool_call.input}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_call.id, "content": json.dumps({"rooms": ["101", "102", "103"]})}]},
        ],
        tools=tools,
    )
    assert resp2.content[0].text == "Found 3 rooms on A-101."
    turn2_contents = captured_requests[2][2]["contents"]
    assert turn2_contents[1]["role"] == "model"
    assert turn2_contents[1]["parts"][0]["thoughtSignature"] == "sig-gemini-abc123"
    assert turn2_contents[2]["role"] == "user"
    assert turn2_contents[2]["parts"][0]["functionResponse"]["name"] == "lookup_rooms"

    # Streaming Gemini SSE
    vclient = claude.get_client()
    with vclient.messages.stream(
        model="gemini-2.5-pro",
        max_tokens=256,
        system="hi",
        messages=[{"role": "user", "content": "greet"}],
    ) as st:
        chunks = list(st.text_stream)
        final = st.get_final_message()
    assert chunks == ["Hello ", "world!"]
    assert final.content[0].text == "Hello world!"
    assert final.usage.input_tokens == 20 and final.usage.output_tokens == 5
    monkeypatch.setattr(claude, "get_client", real_get_client)


def test_vertex_claude_raw_predict_and_streaming_sse(client, google_env, monkeypatch):
    google_ai_account.save_config(client_id="cid.apps.googleusercontent.com", project_id="proj-claude-1", location="us-east5")
    _mock_google_oauth(monkeypatch, projects=[{"projectId": "proj-claude-1", "name": "Claude Proj"}])
    auth_url = client.post("/api/account/start", json={}).json()["authorize_url"]
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(auth_url).query))["state"]
    client.get(f"/auth/callback?code=c1&state={state}")
    client.put("/api/settings/assistant-provider", json={"provider": "google_vertex", "model": "claude-sonnet-4-5@20250929"})

    seen: list[tuple[str, dict]] = []

    def transport_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        url = str(request.url)
        seen.append((url, body))
        if url.endswith(":rawPredict"):
            return httpx.Response(200, json={
                "id": "msg_vertex_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-5@20250929",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Claude Vertex OK"}],
                "usage": {"input_tokens": 11, "output_tokens": 4},
            })
        if url.endswith(":streamRawPredict"):
            sse = (
                'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_s1","usage":{"input_tokens":15}}}\n\n'
                'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
                'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Checking "}}\n\n'
                'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"plan."}}\n\n'
                'event: content_block_start\ndata: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"toolu_1","name":"get_rooms","input":{}}}\n\n'
                'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"{\\"sheet\\":"}}\n\n'
                'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"\\"A1\\"}"}}\n\n'
                'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":9}}\n\n'
            )
            return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
        raise AssertionError(f"Unexpected URL: {url}")

    mock_http = httpx.Client(transport=httpx.MockTransport(transport_handler))
    monkeypatch.setattr(
        claude,
        "get_client",
        lambda: vertex_provider.VertexAIClient(
            model=provider_settings.selection()["model"],
            project_id_source=lambda: google_ai_account.get_config()["project_id"],
            location_source=lambda: google_ai_account.get_config()["location"],
            token_source=google_ai_account.access_token,
            on_token_expired=google_ai_account.refresh_access_token,
            http_client=mock_http,
        ),
    )

    resp = llm.complete(
        llm.Task.REASON,
        system="Sys",
        messages=[{"role": "user", "content": "Hello"}],
        thinking_off=True,
    )
    assert resp.content[0].text == "Claude Vertex OK"
    assert seen[0][0] == "https://us-east5-aiplatform.googleapis.com/v1/projects/proj-claude-1/locations/us-east5/publishers/anthropic/models/claude-sonnet-4-5@20250929:rawPredict"
    assert seen[0][1]["anthropic_version"] == "vertex-2023-10-16"
    assert "model" not in seen[0][1] and "extra_body" not in seen[0][1]

    vclient = claude.get_client()
    with vclient.messages.stream(
        model="claude-sonnet-4-5@20250929",
        max_tokens=512,
        system="Sys",
        messages=[{"role": "user", "content": "Rooms?"}],
    ) as st:
        chunks = list(st.text_stream)
        final = st.get_final_message()
    assert seen[1][0].endswith(":streamRawPredict")
    assert seen[1][1]["stream"] is True
    assert chunks == ["Checking ", "plan."]
    assert final.stop_reason == "tool_use"
    assert final.content[0].text == "Checking plan."
    assert final.content[1].name == "get_rooms" and final.content[1].input == {"sheet": "A1"}
    assert final.usage.input_tokens == 15 and final.usage.output_tokens == 9


def test_system_prompt_has_no_legacy_platform_copy(google_env):
    prompt = agent_loop.system_prompt()
    assert "Google Cloud Vertex AI" in prompt
    assert "Marketplace" not in prompt
    assert "Plan Indexer" in prompt
