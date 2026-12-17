"""Google Sign-In (OAuth 2.0 + PKCE) and local gcloud/Gemini CLI credential bridge for Vertex AI and Google Drive.

Direct Google Cloud / Vertex AI OAuth:
- No API keys are stored or accepted.
- Desktop OAuth PKCE flow against official Google endpoints (accounts.google.com, oauth2.googleapis.com,
  openidconnect.googleapis.com, cloudresourcemanager.googleapis.com).
- Optional 1-click sign-in from existing local gcloud ADC or Gemini CLI credentials on disk.
- OAuth config and tokens are sealed at rest with SealedStore (OTP_SECRET_KEY) under workspace/secrets/.
"""
from __future__ import annotations

import base64
import configparser
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

import config
import durable

DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_LOCATION = "global"

VERTEX_LOCATIONS = (
    "global",
    "us-central1",
    "us-east5",
    "us-east1",
    "us-west1",
    "europe-west1",
    "europe-west4",
    "asia-southeast1",
    "asia-northeast1",
)

VERTEX_MODELS: list[dict[str, Any]] = [
    # Google Gemini
    {
        "id": "gemini-2.5-flash",
        "name": "Gemini 2.5 Flash (Vertex AI)",
        "family": "gemini",
        "publisher": "google",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
    {
        "id": "gemini-2.5-pro",
        "name": "Gemini 2.5 Pro (Vertex AI)",
        "family": "gemini",
        "publisher": "google",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
    {
        "id": "gemini-2.5-flash-lite",
        "name": "Gemini 2.5 Flash-Lite (Vertex AI)",
        "family": "gemini",
        "publisher": "google",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
    {
        "id": "gemini-3-flash-preview",
        "name": "Gemini 3 Flash Preview (Vertex AI)",
        "family": "gemini",
        "publisher": "google",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
    {
        "id": "gemini-3.1-pro-preview",
        "name": "Gemini 3.1 Pro Preview (Vertex AI)",
        "family": "gemini",
        "publisher": "google",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
    # Anthropic Claude on Vertex AI
    {
        "id": "claude-sonnet-4-5@20250929",
        "name": "Claude Sonnet 4.5 (Vertex AI)",
        "family": "claude",
        "publisher": "anthropic",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
    {
        "id": "claude-opus-4-5@20251101",
        "name": "Claude Opus 4.5 (Vertex AI)",
        "family": "claude",
        "publisher": "anthropic",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
    {
        "id": "claude-haiku-4-5@20251001",
        "name": "Claude Haiku 4.5 (Vertex AI)",
        "family": "claude",
        "publisher": "anthropic",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
    {
        "id": "claude-3-7-sonnet@20250219",
        "name": "Claude 3.7 Sonnet (Vertex AI)",
        "family": "claude",
        "publisher": "anthropic",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
]

CLI_MODELS: list[dict[str, Any]] = [
    {
        "id": "claude-sonnet-4-5",
        "name": "Claude Sonnet 4.5",
        "family": "claude",
        "publisher": "anthropic",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
    {
        "id": "claude-opus-4-5",
        "name": "Claude Opus 4.5",
        "family": "claude",
        "publisher": "anthropic",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
    {
        "id": "claude-haiku-4-5",
        "name": "Claude Haiku 4.5",
        "family": "claude",
        "publisher": "anthropic",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
]

AGY_CLI_MODELS: list[dict[str, Any]] = [
    {
        "id": "agy-default",
        "name": "Antigravity (Auto)",
        "family": "gemini",
        "publisher": "google",
        "kind": "llm",
        "capabilities": {"vision": True},
    },
]

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
PROJECTS_URL = "https://cloudresourcemanager.googleapis.com/v1/projects"
DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
DEFAULT_SCOPES = (
    "openid",
    "email",
    "profile",
    "https://www.googleapis.com/auth/cloud-platform",
    DRIVE_FILE_SCOPE,
)
SCOPES = " ".join(DEFAULT_SCOPES)

FLOW_TTL_S = 10 * 60
MAX_PENDING = 16
REFRESH_EARLY_S = 60
HTTP_TIMEOUT_S = 12.0


def enabled() -> bool:
    """Direct Google / Claude AI sign-in is always enabled."""
    return True


class GoogleAuthError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


_lock = threading.RLock()
_pending: dict[str, dict[str, Any]] = {}
_last_error: dict[str, Any] = {}
_mem_store: dict[str, dict[str, Any]] | None = None


def set_memory_only_for_tests(mem_dict_or_none: dict | None) -> None:
    """Isolate config/session state in an in-memory dict during unit tests (None restores disk SealedStore)."""
    global _mem_store
    with _lock:
        _mem_store = mem_dict_or_none
        _pending.clear()
        _last_error.clear()


class SealedStore:
    """Encrypted JSON store under ``workspace/secrets/<filename>`` using ``sealed_store._fernet()``.

    Falls back to plain JSON on disk (0600) when ``OTP_SECRET_KEY`` is unset (dev/tests), or to the
    in-memory dict when ``set_memory_only_for_tests()`` is active.
    """

    def __init__(self, filename: str):
        self.filename = filename

    @property
    def path(self) -> Path:
        return Path(config.WORKSPACE_DIR) / "secrets" / self.filename

    def _fernet(self):
        import sealed_store
        return sealed_store._fernet()

    def load(self) -> dict[str, Any] | None:
        if _mem_store is not None:
            raw = _mem_store.get(self.filename)
            return json.loads(json.dumps(raw)) if isinstance(raw, dict) else None
        p = self.path
        if not p.exists():
            return None
        try:
            data = p.read_bytes()
        except OSError:
            return None
        if not data:
            return None
        try:
            fernet = self._fernet()
        except RuntimeError:
            # OTP_SECRET_KEY unset: plain JSON fallback
            try:
                parsed = json.loads(data.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else None
            except Exception:  # noqa: BLE001
                return None
        try:
            decrypted = fernet.decrypt(data)
            parsed = json.loads(decrypted.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
        except Exception:  # noqa: BLE001
            # In case a file was written before OTP_SECRET_KEY was set in dev
            if data.lstrip().startswith(b"{"):
                try:
                    parsed = json.loads(data.decode("utf-8"))
                    return parsed if isinstance(parsed, dict) else None
                except Exception:  # noqa: BLE001
                    return None
            return None

    def save(self, record: dict[str, Any]) -> None:
        if _mem_store is not None:
            _mem_store[self.filename] = json.loads(json.dumps(record))
            return
        p = self.path
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(p.parent, 0o700)
        except OSError:
            pass
        raw = json.dumps(record, separators=(",", ":")).encode("utf-8")
        try:
            payload = self._fernet().encrypt(raw)
        except RuntimeError:
            payload = raw
        fd, tmp = tempfile.mkstemp(prefix="google-ai-", dir=p.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            durable.replace(tmp, p)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def clear(self) -> None:
        if _mem_store is not None:
            _mem_store.pop(self.filename, None)
            return
        self.path.unlink(missing_ok=True)


def _config_store() -> SealedStore:
    return SealedStore("google_ai_config.enc")


def _session_store() -> SealedStore:
    return SealedStore("google_ai_session.enc")


def _read_gcloud_default_project() -> str:
    candidates: list[Path] = [Path.home() / ".config" / "gcloud" / "configurations" / "config_default"]
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        candidates.append(Path(appdata) / "gcloud" / "configurations" / "config_default")
    for path in candidates:
        if not path.is_file():
            continue
        try:
            cp = configparser.ConfigParser()
            cp.read(path, encoding="utf-8")
            proj = cp.get("core", "project", fallback="").strip()
            if proj:
                return proj
        except Exception:  # noqa: BLE001
            continue
    return ""


def _read_json_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _configured_client_id() -> str:
    stored = _config_store().load() or {}
    return str(stored.get("client_id") or os.environ.get("GOOGLE_OAUTH_CLIENT_ID") or "").strip()


def _load_local_cred_record() -> tuple[dict[str, Any] | None, str, str, str]:
    """Returns (cred_json, source, path_str, detected_project_id)."""
    detected_project = ""

    # 1. GOOGLE_APPLICATION_CREDENTIALS
    env_cred = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if env_cred:
        p = Path(env_cred).expanduser()
        data = _read_json_file(p)
        if data and data.get("type") == "authorized_user" and data.get("refresh_token") and data.get("client_id"):
            proj = str(data.get("quota_project_id") or "").strip()
            detected_project = proj or os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip() or os.environ.get("GCLOUD_PROJECT", "").strip() or _read_gcloud_default_project()
            return data, "env_adc", str(p), detected_project

    # 2. Standard gcloud ADC paths (Linux/macOS + Windows %APPDATA%)
    adc_paths: list[Path] = [Path.home() / ".config" / "gcloud" / "application_default_credentials.json"]
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        adc_paths.append(Path(appdata) / "gcloud" / "application_default_credentials.json")
    for p in adc_paths:
        data = _read_json_file(p)
        if data and data.get("type") == "authorized_user" and data.get("refresh_token") and data.get("client_id"):
            proj = str(data.get("quota_project_id") or "").strip()
            detected_project = proj or os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip() or os.environ.get("GCLOUD_PROJECT", "").strip() or _read_gcloud_default_project()
            return data, "gcloud_adc", str(p), detected_project

    # 3. Gemini CLI OAuth creds (~/.gemini/oauth_creds.json)
    gemini_path = Path.home() / ".gemini" / "oauth_creds.json"
    data = _read_json_file(gemini_path)
    if data and data.get("refresh_token") and (data.get("client_id") or _configured_client_id()):
        proj = str(data.get("quota_project_id") or "").strip()
        detected_project = proj or os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip() or os.environ.get("GCLOUD_PROJECT", "").strip() or _read_gcloud_default_project()
        return data, "gemini_cli", str(gemini_path), detected_project

    detected_project = (
        os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
        or os.environ.get("GCLOUD_PROJECT", "").strip()
        or _read_gcloud_default_project()
    )
    return None, "", "", detected_project


def detect_local_credentials() -> dict[str, Any]:
    """Check local disk for official Google OAuth user credentials (no network calls)."""
    data, source, path_str, detected_project = _load_local_cred_record()
    return {
        "available": data is not None,
        "source": source,
        "path": path_str,
        "detected_project_id": detected_project,
    }


def _raw_config() -> dict[str, str]:
    stored = _config_store().load() or {}
    client_id = str(stored.get("client_id") or os.environ.get("GOOGLE_OAUTH_CLIENT_ID") or "").strip()
    client_secret = str(stored.get("client_secret") or os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET") or "").strip()
    project_id = str(
        stored.get("project_id")
        or os.environ.get("VERTEX_AI_PROJECT")
        or os.environ.get("GOOGLE_CLOUD_PROJECT")
        or ""
    ).strip()
    location = str(
        stored.get("location")
        or os.environ.get("VERTEX_AI_LOCATION")
        or os.environ.get("GOOGLE_CLOUD_LOCATION")
        or DEFAULT_LOCATION
    ).strip() or DEFAULT_LOCATION
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "project_id": project_id,
        "location": location,
    }


def get_config() -> dict[str, Any]:
    """Return non-secret Google OAuth / Vertex AI configuration plus local CLI credential detection."""
    raw = _raw_config()
    import cli_auth_bridge
    return {
        "client_id": raw["client_id"],
        "has_client_secret": bool(raw["client_secret"]),
        "oauth_configured": bool(raw["client_id"]),
        "project_id": raw["project_id"],
        "location": raw["location"],
        "local_cli": detect_local_credentials(),
        "cli_tools": cli_auth_bridge.detect_cli_tools(),
    }


def save_config(
    *,
    client_id: str | None = None,
    client_secret: str | None = None,
    project_id: str | None = None,
    location: str | None = None,
) -> dict[str, Any]:
    """Persist Google OAuth client config and Vertex AI project/location into SealedStore."""
    with _lock:
        stored = _config_store().load() or {}
        if client_id is not None:
            stored["client_id"] = str(client_id).strip()
        if client_secret is not None:
            stored["client_secret"] = str(client_secret).strip()
        if project_id is not None:
            stored["project_id"] = str(project_id).strip()
        if location is not None:
            loc = str(location).strip()
            stored["location"] = loc or DEFAULT_LOCATION
        _config_store().save(stored)
    return get_config()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def _safe_next(value: Any) -> str:
    v = value.strip() if isinstance(value, str) else ""
    return v[:300] if v.startswith("/") and not v.startswith("//") and "://" not in v and "\\" not in v and "\n" not in v else ""


def loopback_redirect(port: int | str) -> str:
    return f"http://127.0.0.1:{int(port)}/auth/callback"


def start_oauth(*, port: int, next_path: str = "") -> dict[str, str]:
    """Start a Google OAuth 2.0 + PKCE browser sign-in flow targeting the local loopback callback."""
    raw = _raw_config()
    client_id = raw["client_id"]
    if not client_id:
        if detect_local_credentials()["available"]:
            raise GoogleAuthError(
                "oauth_client_missing_local_available",
                "No Google OAuth Client ID is set yet — click 'Use local Google / Gemini CLI login' or add your Desktop OAuth Client ID in Settings → Account & AI.",
            )
        raise GoogleAuthError(
            "oauth_client_missing",
            "Add your Google OAuth Desktop Client ID in Settings → Account & AI to sign in with Google in the browser.",
        )

    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(24)
    redirect_uri = loopback_redirect(port)
    now = time.time()

    with _lock:
        for k in [key for key, flow in _pending.items() if now - flow["created"] > FLOW_TTL_S]:
            _pending.pop(k, None)
        while len(_pending) >= MAX_PENDING:
            oldest = min(_pending, key=lambda k: _pending[k]["created"])
            _pending.pop(oldest, None)
        _pending[state] = {
            "verifier": verifier,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "client_secret": raw["client_secret"],
            "created": now,
            "next": _safe_next(next_path),
        }

    query = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent select_account",
    }
    return {
        "authorize_url": f"{AUTH_URL}?{urllib.parse.urlencode(query)}",
        "state": state,
    }


def _response_error_message(resp: httpx.Response, fallback: str) -> str:
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        body = {}
    if isinstance(body, dict):
        for key in ("error_description", "message", "detail"):
            val = body.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:400]
        err = body.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str) and err["message"].strip():
            return err["message"].strip()[:400]
        if isinstance(err, str) and err.strip():
            return err.strip()[:400]
    return fallback


def _fetch_userinfo(token: str, *, fallback: dict[str, str] | None = None) -> dict[str, str]:
    default_profile = dict(fallback or {"email": "", "name": "Google User", "picture": "", "hd": ""})
    try:
        resp = httpx.get(
            USERINFO_URL,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=HTTP_TIMEOUT_S,
        )
    except httpx.HTTPError:
        return default_profile
    if resp.status_code != 200:
        return default_profile
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        return default_profile
    if not isinstance(data, dict):
        return default_profile
    email = str(data.get("email") or default_profile.get("email") or "").strip()
    name = str(data.get("name") or email or default_profile.get("name") or "Google User").strip()
    return {
        "email": email,
        "name": name,
        "picture": str(data.get("picture") or "").strip(),
        "hd": str(data.get("hd") or "").strip(),
    }


def list_gcp_projects(token: str) -> list[dict[str, str]]:
    """Best-effort list of active Google Cloud projects accessible by ``token``."""
    if not token:
        return []
    base_headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    project_id = _raw_config().get("project_id", "").strip()
    headers = {**base_headers, "x-goog-user-project": project_id} if project_id else base_headers
    try:
        resp = httpx.get(
            PROJECTS_URL,
            params={"filter": "lifecycleState:ACTIVE"},
            headers=headers,
            timeout=HTTP_TIMEOUT_S,
        )
        if project_id and resp.status_code in (400, 403):
            resp = httpx.get(
                PROJECTS_URL,
                params={"filter": "lifecycleState:ACTIVE"},
                headers=base_headers,
                timeout=HTTP_TIMEOUT_S,
            )
    except httpx.HTTPError:
        return []
    if resp.status_code != 200:
        return []
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        return []
    rows = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    out: list[dict[str, str]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("projectId") or "").strip()
        if not pid:
            continue
        out.append({"project_id": pid, "name": str(item.get("name") or pid).strip()})
    return out


def _auto_select_project(projects: list[dict[str, str]], detected_project_id: str = "") -> str:
    current = _raw_config()["project_id"]
    if current:
        return current
    chosen = ""
    if detected_project_id:
        chosen = detected_project_id.strip()
    elif projects:
        chosen = str(projects[0].get("project_id") or "").strip()
    if chosen:
        save_config(project_id=chosen)
    return chosen


def finish_oauth(
    *,
    code: str = "",
    state: str = "",
    error: str = "",
    error_description: str = "",
) -> dict[str, Any]:
    """Complete the browser OAuth PKCE callback: exchange code for tokens, fetch userinfo & projects."""
    with _lock:
        flow = _pending.pop(state or "", None)
    if not flow or time.time() - flow["created"] > FLOW_TTL_S:
        raise GoogleAuthError(
            "bad_state",
            "This Google sign-in link has expired or was already used. Start sign-in again from Settings.",
        )
    if error:
        code_err = "not_allowed" if error in ("access_denied", "unauthorized_client") else "bad_state"
        raise GoogleAuthError(code_err, error_description or f"Google sign-in did not finish ({error}).")
    if not code:
        raise GoogleAuthError("bad_state", "Google did not return an authorization code.")

    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": flow["redirect_uri"],
        "client_id": flow["client_id"],
        "code_verifier": flow["verifier"],
    }
    if flow.get("client_secret"):
        form["client_secret"] = flow["client_secret"]

    try:
        resp = httpx.post(TOKEN_URL, data=form, timeout=HTTP_TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise GoogleAuthError("offline", "Could not reach Google OAuth to complete sign-in.") from exc

    if resp.status_code != 200:
        msg = _response_error_message(resp, f"Google OAuth rejected sign-in ({resp.status_code}).")
        raise GoogleAuthError("token_exchange_failed", msg, status=resp.status_code)

    try:
        tok = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise GoogleAuthError("token_exchange_failed", "Google OAuth returned an invalid token response.") from exc

    access_tok = str(tok.get("access_token") or "").strip()
    refresh_tok = str(tok.get("refresh_token") or "").strip()
    if not access_tok:
        raise GoogleAuthError("token_exchange_failed", "Google OAuth did not return an access token.")

    now = time.time()
    expires_at = now + int(tok.get("expires_in") or 3600)
    granted_scope = str(tok.get("scope") or SCOPES).strip()
    profile = _fetch_userinfo(access_tok)
    projects = list_gcp_projects(access_tok)
    detected_proj = detect_local_credentials().get("detected_project_id", "")
    _auto_select_project(projects, detected_proj)

    session = {
        "version": 1,
        "access_token": access_tok,
        "refresh_token": refresh_tok,
        "expires_at": expires_at,
        "scope": granted_scope,
        "client_id": flow["client_id"],
        "client_secret": flow.get("client_secret") or "",
        "profile": profile,
        "projects": projects,
        "source": "google_oauth",
        "signed_in_at": now,
        "refreshed_at": now,
    }
    with _lock:
        _session_store().save(session)
        _last_error.clear()
        set_prefs(explicit_sign_out=False)

    return {**status_view(), "next": flow.get("next", "")}


def sign_in_from_local_cli() -> dict[str, Any]:
    """Sign in using local gcloud ADC or Gemini CLI credentials on disk."""
    cred, source, _path, detected_proj = _load_local_cred_record()
    if cred is None:
        raise GoogleAuthError(
            "local_cli_not_found",
            "No local gcloud ADC or Gemini CLI login found on this machine. Run 'gcloud auth application-default login' or sign in via Google OAuth.",
        )

    raw_cfg = _raw_config()
    client_id = str(cred.get("client_id") or raw_cfg["client_id"] or "").strip()
    client_secret = str(cred.get("client_secret") or raw_cfg["client_secret"] or "").strip()
    refresh_tok = str(cred.get("refresh_token") or "").strip()
    if not refresh_tok or not client_id:
        raise GoogleAuthError(
            "local_cli_incomplete",
            "Local Google credential is missing a refresh token or client ID.",
        )

    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_tok,
        "client_id": client_id,
    }
    if client_secret:
        form["client_secret"] = client_secret

    try:
        resp = httpx.post(TOKEN_URL, data=form, timeout=HTTP_TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise GoogleAuthError("offline", "Could not reach Google OAuth to refresh local credentials.") from exc

    if resp.status_code != 200:
        msg = _response_error_message(resp, f"Google OAuth rejected local credentials ({resp.status_code}).")
        raise GoogleAuthError("local_cli_exchange_failed", msg, status=resp.status_code)

    try:
        tok = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise GoogleAuthError("local_cli_exchange_failed", "Google OAuth returned an invalid token response.") from exc

    access_tok = str(tok.get("access_token") or "").strip()
    if not access_tok:
        raise GoogleAuthError("local_cli_exchange_failed", "Google OAuth did not return an access token.")

    now = time.time()
    expires_at = now + int(tok.get("expires_in") or 3600)
    new_refresh = str(tok.get("refresh_token") or refresh_tok).strip()
    cred_scopes = cred.get("scopes")
    if isinstance(cred_scopes, list):
        fallback_scope = " ".join(str(s).strip() for s in cred_scopes if s)
    else:
        fallback_scope = str(cred.get("scope") or "").strip()
    granted_scope = str(tok.get("scope") or fallback_scope).strip()
    profile = _fetch_userinfo(
        access_tok,
        fallback={"email": "local-google-user", "name": "Google Cloud User", "picture": "", "hd": ""},
    )
    projects = list_gcp_projects(access_tok)
    _auto_select_project(projects, detected_proj)

    session = {
        "version": 1,
        "access_token": access_tok,
        "refresh_token": new_refresh,
        "expires_at": expires_at,
        "scope": granted_scope,
        "client_id": client_id,
        "client_secret": client_secret,
        "profile": profile,
        "projects": projects,
        "source": source,
        "signed_in_at": now,
        "refreshed_at": now,
    }
    with _lock:
        _session_store().save(session)
        _last_error.clear()
        set_prefs(explicit_sign_out=False)

    return status_view()


def access_token(*, force_refresh: bool = False) -> str:
    """Thread-safe Google OAuth access token getter; refreshes automatically within 60s of expiry."""
    with _lock:
        session = _session_store().load()
        if not session:
            return ""
        tok = str(session.get("access_token") or "").strip()
        refresh_tok = str(session.get("refresh_token") or "").strip()
        expires_at = float(session.get("expires_at") or 0)
        if not force_refresh and tok and (expires_at - time.time() > REFRESH_EARLY_S):
            return tok
        if not refresh_tok:
            return "" if force_refresh else tok

        raw_cfg = _raw_config()
        client_id = str(session.get("client_id") or raw_cfg["client_id"] or "").strip()
        client_secret = str(session.get("client_secret") or raw_cfg["client_secret"] or "").strip()
        if not client_id:
            return tok if not force_refresh and expires_at > time.time() else ""

        form = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_tok,
            "client_id": client_id,
        }
        if client_secret:
            form["client_secret"] = client_secret

        try:
            resp = httpx.post(TOKEN_URL, data=form, timeout=HTTP_TIMEOUT_S)
        except httpx.HTTPError:
            return tok if not force_refresh and expires_at > time.time() else ""

        if resp.status_code == 200:
            try:
                body = resp.json()
            except Exception:  # noqa: BLE001
                body = {}
            new_tok = str(body.get("access_token") or "").strip()
            if new_tok:
                now = time.time()
                session["access_token"] = new_tok
                session["expires_at"] = now + int(body.get("expires_in") or 3600)
                if body.get("refresh_token"):
                    session["refresh_token"] = str(body["refresh_token"]).strip()
                if body.get("scope"):
                    session["scope"] = str(body["scope"]).strip()
                session["refreshed_at"] = now
                _session_store().save(session)
                _last_error.clear()
                return new_tok

        if resp.status_code in (400, 401):
            try:
                err_body = resp.json()
            except Exception:  # noqa: BLE001
                err_body = {}
            err_code = str(err_body.get("error") or "") if isinstance(err_body, dict) else ""
            if err_code in ("invalid_grant", "invalid_client", "unauthorized_client", ""):
                _session_store().clear()
                _last_error.clear()
                _last_error.update(
                    code="session_ended",
                    message=_response_error_message(resp, "Your Google sign-in expired. Sign in again."),
                    at=time.time(),
                )
                return ""

        return tok if not force_refresh and expires_at > time.time() else ""


def refresh_access_token() -> bool:
    """Force-refresh the Google access token; returns True if a usable token was obtained."""
    return bool(access_token(force_refresh=True))


def _persist_cli_session(source: str, *, email: str = "", name: str = "") -> None:
    src = str(source or "").strip()
    if src not in ("antigravity_cli", "claude_cli"):
        raise GoogleAuthError("invalid_source", f"Unsupported CLI session source: {src!r}")
    now = time.time()
    default_name = "Claude User" if src == "claude_cli" else "Google User"
    clean_email = str(email or "").strip()
    clean_name = str(name or clean_email or default_name).strip()
    session = {
        "version": 1,
        "source": src,
        "cli_authenticated": True,
        "profile": {
            "email": clean_email,
            "name": clean_name,
            "picture": "",
            "hd": "",
        },
        "projects": [],
        "signed_in_at": now,
        "refreshed_at": now,
    }
    with _lock:
        _session_store().save(session)
        _last_error.clear()
        set_prefs(explicit_sign_out=False)

    try:
        from agent_runtime import cli_provider, provider_settings
        cli_provider.clear_resolved_model_cache()
        cur_model = str(provider_settings.selection().get("model") or "").strip()
        if src == "claude_cli" and (cur_model.startswith("gemini-") or cur_model == "agy-default"):
            provider_settings.set_provider(provider_settings.GOOGLE_PROVIDER, model="claude-sonnet-4-5")
        elif src == "antigravity_cli" and cli_provider._is_vertex_api_model_id(cur_model):
            provider_settings.set_provider(provider_settings.GOOGLE_PROVIDER, model="agy-default")
    except Exception:  # noqa: BLE001
        pass


def sign_in_with_cli_session(source: str, *, email: str = "", name: str = "") -> dict[str, Any]:
    """Persist a CLI-authenticated browser session (``antigravity_cli`` or ``claude_cli``)."""
    _persist_cli_session(source, email=email, name=name)
    return status_view()


def _has_stored_session() -> bool:
    session = _session_store().load()
    return bool(
        session
        and (
            session.get("access_token")
            or session.get("refresh_token")
            or session.get("cli_authenticated")
        )
    )


def auto_adopt_cli_session() -> bool:
    """Adopt an already signed-in official ``agy`` or ``claude`` CLI session unless user explicitly signed out."""
    with _lock:
        if _has_stored_session():
            return True
        if prefs().get("explicit_sign_out"):
            return False
    try:
        import cli_auth_bridge
        tools = cli_auth_bridge.detect_cli_tools() or {}
    except Exception:  # noqa: BLE001
        return False
    agy = tools.get("agy") or {}
    claude_tool = tools.get("claude") or {}
    if agy.get("signed_in"):
        _persist_cli_session("antigravity_cli", email=str(agy.get("email") or ""))
        return True
    if claude_tool.get("signed_in"):
        _persist_cli_session("claude_cli", email=str(claude_tool.get("email") or ""))
        return True
    return False


def session_source() -> str:
    return str((_session_store().load() or {}).get("source") or "")


def signed_in() -> bool:
    if _has_stored_session():
        return True
    return auto_adopt_cli_session()


def ready() -> bool:
    return signed_in() and (
        session_source() in ("antigravity_cli", "claude_cli")
        or bool(get_config()["project_id"])
    )


def sign_out() -> dict[str, Any]:
    """Revoke stored token at Google best-effort and clear local session."""
    with _lock:
        session = _session_store().load()
        _session_store().clear()
        _last_error.clear()
        set_prefs(explicit_sign_out=True)
    if session:
        tok = str(session.get("refresh_token") or session.get("access_token") or "").strip()
        if tok:
            try:
                httpx.post(REVOKE_URL, data={"token": tok}, timeout=5.0)
            except httpx.HTTPError:
                pass
    return status_view()


def discover_projects() -> list[dict[str, str]]:
    """Fetch accessible active GCP projects via Cloud Resource Manager and cache them on the session."""
    tok = access_token()
    if not tok:
        return []
    projects = list_gcp_projects(tok)
    with _lock:
        session = _session_store().load()
        if session:
            session["projects"] = projects
            _session_store().save(session)
    return projects


def account_dict() -> dict[str, Any] | None:
    """Return normalized account metadata when signed in, else None."""
    session = _session_store().load()
    if not session or not (
        session.get("access_token")
        or session.get("refresh_token")
        or session.get("cli_authenticated")
    ):
        return None
    cfg = get_config()
    profile = session.get("profile") if isinstance(session.get("profile"), dict) else {}
    source = str(session.get("source") or "google_oauth")
    project_id = cfg["project_id"]
    location = cfg["location"]
    hd = str(profile.get("hd") or "").strip()
    email = str(profile.get("email") or "").strip()
    default_name = "Claude User" if source == "claude_cli" else "Google User"
    name = str(profile.get("name") or email or default_name).strip()
    if source == "claude_cli":
        company = "Claude"
    elif source == "antigravity_cli":
        company = "Google (Gemini)"
    else:
        company = project_id or hd or "Google Cloud"
    return {
        "email": email,
        "name": name,
        "picture": str(profile.get("picture") or "").strip(),
        "company": company,
        "company_id": project_id,
        "can_add_features": True,
        "owner_name": name,
        "source": source,
        "auth_provider": "claude" if source == "claude_cli" else "google",
        "requires_project": source not in ("antigravity_cli", "claude_cli"),
        "project_id": project_id,
        "location": location,
        "language": str(prefs().get("language") or ""),
    }


def get_oauth_client_config() -> tuple[str, str]:
    """Return configured Google OAuth (client_id, client_secret)."""
    raw = _raw_config()
    return raw["client_id"], raw["client_secret"]


def has_drive_scope() -> bool:
    """Return True when the active Google OAuth/ADC session has the Google Drive drive.file scope."""
    session = _session_store().load()
    if not session:
        return False
    source = str(session.get("source") or "")
    if source in ("claude_cli", "antigravity_cli") and not (
        session.get("access_token") or session.get("refresh_token")
    ):
        return False
    raw_scope = str(session.get("scope") or "").strip()
    if not raw_scope:
        return False
    scopes = set(raw_scope.split())
    return DRIVE_FILE_SCOPE in scopes or "https://www.googleapis.com/auth/drive" in scopes


def get_drive_access_token() -> tuple[str | None, str | None]:
    """Return (access_token, None) for Google Drive API v3, or (None, reason)."""
    if not signed_in():
        return None, "Sign in with Google in Settings → Account & AI to use Google Drive Backup."
    session = _session_store().load() or {}
    source = str(session.get("source") or "")
    if source in ("claude_cli", "antigravity_cli") and not (
        session.get("access_token") or session.get("refresh_token")
    ):
        return None, "Google Drive Backup requires signing in with Google OAuth in Settings → Account & AI."
    if not has_drive_scope():
        return None, "Google Drive access (drive.file scope) is not granted. Reconnect Google in Settings → Account & AI."
    tok = access_token()
    if not tok:
        reason = str(_last_error.get("message") or "Your Google sign-in expired. Sign in again in Settings → Account & AI.")
        return None, reason
    return tok, None


def _prefs_path() -> Path:
    return Path(config.WORKSPACE_DIR) / "ai_account_prefs.json"


def prefs() -> dict[str, Any]:
    if _mem_store is not None:
        raw = _mem_store.get("__prefs__")
        return dict(raw) if isinstance(raw, dict) else {}
    p = _prefs_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def set_prefs(**changes: Any) -> dict[str, Any]:
    with _lock:
        current = {**prefs(), **changes}
        if _mem_store is not None:
            _mem_store["__prefs__"] = dict(current)
            return current
        p = _prefs_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="ai-prefs-", dir=p.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(current, stream)
                stream.flush()
                os.fsync(stream.fileno())
            durable.replace(tmp, p)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return current


_LANGUAGE_RE = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?")


def clean_language(value: Any) -> str | None:
    """Normalize a BCP-47 language code ('es', 'fr', 'pt-BR') or '' to follow the browser; None if invalid."""
    if value is None:
        return None
    text = str(value).strip().replace("_", "-")
    if text == "":
        return ""
    if not _LANGUAGE_RE.fullmatch(text):
        return None
    head, _, tail = text.partition("-")
    fix = tail.upper() if len(tail) == 2 else tail.title() if len(tail) == 4 and tail.isalpha() else tail
    return head.lower() + (f"-{fix}" if tail else "")


def save_language(language: str) -> dict[str, Any]:
    """Persist the user's preferred UI language locally."""
    code = clean_language(language)
    if code is None:
        raise GoogleAuthError("bad_language", "That is not a language code.", status=400)
    set_prefs(language=code)
    return {"language": code, "synced": False}


def mark_first_run_seen() -> dict[str, Any]:
    set_prefs(first_run_done=True, skipped=True)
    return status_view()


def account_summary() -> dict[str, Any]:
    """Normalized AI & Google Drive readiness summary used by /api/ai/account and UI."""
    is_signed_in = signed_in()
    source = session_source() if is_signed_in else ""
    cfg = get_config()
    acct = account_dict() if is_signed_in else None
    drive_scope = has_drive_scope()
    drive_ready = bool(
        is_signed_in
        and drive_scope
        and source not in ("claude_cli", "antigravity_cli")
    )
    try:
        from agent_runtime import provider_settings
        model = str(provider_settings.selection().get("model") or DEFAULT_MODEL)
    except Exception:  # noqa: BLE001
        model = DEFAULT_MODEL
    if not is_signed_in:
        provider = ""
    elif source == "claude_cli":
        provider = "claude"
    else:
        provider = "google"
    return {
        "available": True,
        "required": False,
        "signed_in": is_signed_in,
        "state": "signed_in" if is_signed_in else "signed_out",
        "provider": provider,
        "source": source,
        "email": str((acct or {}).get("email") or ""),
        "name": str((acct or {}).get("name") or ""),
        "cloud_project": cfg["project_id"],
        "location": cfg["location"],
        "model": model,
        "vision_ready": bool(ready()),
        "drive_backup_ready": drive_ready,
        "drive_scope_granted": drive_scope,
        "language": str(prefs().get("language") or ""),
        "first_run": False,
        "skipped": True,
        "profile": acct,
    }


def status_view(*, refresh: bool = False) -> dict[str, Any]:
    """Account status payload for GET /api/account."""
    if refresh and signed_in():
        tok = access_token()
        if tok:
            projects = list_gcp_projects(tok)
            profile = _fetch_userinfo(tok, fallback=(_session_store().load() or {}).get("profile"))
            with _lock:
                session = _session_store().load()
                if session:
                    session["profile"] = profile
                    if projects:
                        session["projects"] = projects
                    _session_store().save(session)
            if not get_config()["project_id"] and projects:
                _auto_select_project(projects)

    session = _session_store().load()
    cfg = get_config()
    is_signed_in = signed_in()
    source = session_source() if is_signed_in else ""
    cached_projects = list((session or {}).get("projects") or [])
    profile = account_dict() if is_signed_in else None
    drive_scope = has_drive_scope()
    drive_ready = bool(
        is_signed_in
        and drive_scope
        and source not in ("claude_cli", "antigravity_cli")
    )
    vision_ok = bool(ready())
    out: dict[str, Any] = {
        "available": True,
        "state": "signed_in" if is_signed_in else "signed_out",
        "required": False,
        "first_run": False,
        "skipped": True,
        "language": str(prefs().get("language") or ""),
        "vision_ready": vision_ok,
        "drive_backup_ready": drive_ready,
        "drive_scope_granted": drive_scope,
        "profile": profile,
        "google": {
            **cfg,
            "ready": vision_ok,
            "projects": cached_projects,
            "source": source,
            "requires_project": source not in ("antigravity_cli", "claude_cli"),
            "drive_scope_granted": drive_scope,
            "drive_backup_ready": drive_ready,
        },
    }
    if not is_signed_in and _last_error.get("message"):
        out["message"] = str(_last_error["message"])
        out["reason"] = str(_last_error.get("code") or "")
    return out


def forget(*, clear_config: bool = False) -> None:
    """Clear stored Google session (and optionally OAuth/project config) for tests or reset."""
    with _lock:
        _pending.clear()
        _last_error.clear()
        _session_store().clear()
        if clear_config:
            _config_store().clear()
            if _mem_store is not None:
                _mem_store.pop("__prefs__", None)
            else:
                _prefs_path().unlink(missing_ok=True)
