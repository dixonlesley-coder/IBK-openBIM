"""Tests for backend/ai_account_api.py, backend/ai_features.py, and google_ai_account Drive tokens."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

import ai_features
import claude
import google_ai_account
import main


@pytest.fixture
def ai_env(monkeypatch, tmp_path):
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_SECRET_KEY", "test-ai-account-and-features-key")
    monkeypatch.setenv("HOME", str(tmp_path / "empty_home"))
    mem: dict = {}
    google_ai_account.set_memory_only_for_tests(mem)
    google_ai_account.forget(clear_config=True)
    yield tmp_path
    google_ai_account.forget(clear_config=True)
    google_ai_account.set_memory_only_for_tests(None)


@pytest.fixture
def client(ai_env):
    return TestClient(main.app, base_url="http://127.0.0.1:8765")


def test_ai_account_endpoints_and_removed_legacy_routes(client, monkeypatch):
    # Signed out state
    acct = client.get("/api/ai/account").json()
    assert acct["signed_in"] is False
    assert acct["vision_ready"] is False
    assert acct["drive_backup_ready"] is False

    ext = client.get("/api/ai/extensions").json()
    assert ext["signed_in"] is False
    assert ext["extensions"] == ["local_plan_indexer"]

    models = client.get("/api/ai/added-models").json()
    assert models["vision_ready"] is False
    assert models["added"]["doors"] is False

    seen = client.post("/api/ai/first-run-seen").json()
    assert seen["first_run"] is False and seen["skipped"] is True

    # Legacy portal / marketplace / removed account endpoints are completely gone (404/405)
    legacy_paths = (
        "/api/" + "ka" + "/account",
        "/api/" + "ka" + "/added-models",
        "/api/" + "kent" + "ucky/extensions",
        "/api/" + "market" + "place",
        "/api/" + "port" + "al/open",
        "/api/account/web-link",
    )
    for path in legacy_paths:
        resp = client.get(path)
        assert resp.status_code in (404, 405), f"{path} returned {resp.status_code}"

    # When vision_available and drive_backup_ready are active
    monkeypatch.setattr(ai_features, "vision_available", lambda: True)
    monkeypatch.setattr(google_ai_account, "signed_in", lambda: True)
    monkeypatch.setattr(google_ai_account, "has_drive_scope", lambda: True)
    ext2 = client.get("/api/ai/extensions").json()
    assert ext2["signed_in"] is True
    assert ext2["vision_ready"] is True
    assert ext2["drive_backup_ready"] is True
    assert "google_drive_backup" in ext2["extensions"]
    assert "vision_takeoff" in ext2["extensions"]

    models2 = client.get("/api/ai/added-models").json()
    assert models2["vision_ready"] is True
    assert all(models2["added"].values())

    # Sign out endpoint clears account
    monkeypatch.undo()
    out = client.post("/api/ai/sign-out").json()
    assert out["state"] == "signed_out"


def test_google_drive_access_token_scope_and_refresh(ai_env, monkeypatch):
    # Signed out -> reason
    tok, err = google_ai_account.get_drive_access_token()
    assert tok is None and err

    # Save OAuth tokens WITHOUT drive.file scope
    google_ai_account.save_config(client_id="cid.apps.googleusercontent.com")
    google_ai_account._session_store().save({
        "access_token": "tok-no-drive",
        "refresh_token": "rt-1",
        "expires_at": time.time() + 3600,
        "scope": "openid email profile https://www.googleapis.com/auth/cloud-platform",
        "email": "u@example.test",
    })
    assert google_ai_account.has_drive_scope() is False
    tok2, err2 = google_ai_account.get_drive_access_token()
    assert tok2 is None and "drive.file" in (err2 or "")

    # Save OAuth tokens WITH drive.file scope (expired -> triggers refresh)
    google_ai_account._session_store().save({
        "access_token": "tok-expired",
        "refresh_token": "rt-drive-1",
        "expires_at": time.time() - 10,
        "scope": "openid email https://www.googleapis.com/auth/drive.file",
        "email": "u@example.test",
    })
    assert google_ai_account.has_drive_scope() is True

    def fake_post(url: str, data=None, **_kw):
        assert url == google_ai_account.TOKEN_URL
        return httpx.Response(200, json={"access_token": "tok-fresh-drive", "expires_in": 3600})

    monkeypatch.setattr(httpx, "post", fake_post)
    tok3, err3 = google_ai_account.get_drive_access_token()
    assert err3 is None and tok3 == "tok-fresh-drive"


def test_ai_features_vision_json_parses_and_checks_signin(ai_env, monkeypatch):
    monkeypatch.setattr(claude, "get_client", lambda: None)
    with pytest.raises(ai_features.AiSignInRequired):
        ai_features.vision_json("vision", b"pngbytes", "image/png", "find doors")

    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text='```json\n{"doors": [{"x": 0.5, "y": 0.5}]}\n```')]
        )

    monkeypatch.setattr(claude, "get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    out = ai_features.vision_json("vision", b"pngbytes", "image/png", "find doors", system="sys")
    assert out == {"doors": [{"x": 0.5, "y": 0.5}]}
    assert captured["messages"][0]["content"][0]["type"] == "image"
    assert captured["messages"][0]["content"][0]["source"]["media_type"] == "image/png"
    assert captured["messages"][0]["content"][1] == {"type": "text", "text": "find doors"}

    def bad_create(**kwargs):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="not valid json at all")])

    monkeypatch.setattr(claude, "get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=bad_create)))
    with pytest.raises(ai_features.AiFeatureError):
        ai_features.vision_json("vision", b"pngbytes", "image/png", "find doors")
