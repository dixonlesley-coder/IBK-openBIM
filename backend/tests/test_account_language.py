"""The language setting (i18n): stored locally via google_ai_account and returned on /api/account."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import google_ai_account
import main


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_SECRET_KEY", "test-lang-secret-key-123456")
    mem: dict = {}
    google_ai_account.set_memory_only_for_tests(mem)
    google_ai_account.forget(clear_config=True)
    yield TestClient(main.app, base_url="http://127.0.0.1:8765")
    google_ai_account.forget(clear_config=True)
    google_ai_account.set_memory_only_for_tests(None)


@pytest.mark.parametrize("raw, want", [
    ("es", "es"), ("FR", "fr"), (" fr ", "fr"), ("pt_br", "pt-BR"),
    ("zh-Hant", "zh-Hant"), ("zh-hans", "zh-Hans"), ("pt-br", "pt-BR"), ("", ""),
    (None, None), ("spanish!", None), ("e", None), ("es-", None), ("<script>", None),
])
def test_clean_language_accepts_codes_only(raw, want):
    assert google_ai_account.clean_language(raw) == want


def test_language_preference_persists_and_clears(client):
    assert client.get("/api/account").json()["language"] == ""
    r = client.post("/api/account/language", json={"language": "es"})
    assert r.status_code == 200 and r.json() == {"language": "es", "synced": False}
    assert client.get("/api/account").json()["language"] == "es"
    assert google_ai_account.prefs()["language"] == "es"
    assert client.post("/api/account/language", json={"language": ""}).json() == {"language": "", "synced": False}
    assert client.get("/api/account").json()["language"] == ""


def test_a_bad_code_is_refused_and_changes_nothing(client):
    client.post("/api/account/language", json={"language": "fr"})
    r = client.post("/api/account/language", json={"language": "not a language"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_language"
    assert client.get("/api/account").json()["language"] == "fr"
    assert client.post("/api/account/language", json={"language": "es", "extra": 1}).status_code == 422


def test_regional_and_script_codes_round_trip(client):
    for code in ("pt-BR", "zh-Hans", "de"):
        r = client.post("/api/account/language", json={"language": code})
        assert r.status_code == 200 and r.json()["language"] == code
        assert client.get("/api/account").json()["language"] == code
