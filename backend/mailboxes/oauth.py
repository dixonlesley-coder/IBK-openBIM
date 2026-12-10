"""Connecting a mailbox: the OAuth 2.0 authorization-code flow with a single-use state (CSRF) bound to the person who
started it, and PKCE (S256). Tokens go straight to tokens.py; a refresh happens a minute before the access token
expires. Client credentials come from environment variables (or saved Google OAuth config in ``google_ai_account``).

Scopes are the least each provider allows for "read job mail, draft and send replies":
  Gmail      gmail.readonly + gmail.compose.
  Microsoft  Mail.ReadWrite + Mail.Send + offline_access (+ openid email, to learn the address from the ID token).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from urllib.parse import urlencode

import inbox
from mailboxes import http, store, tokens

STATE_TTL_S = 600
REFRESH_EARLY_S = 60

GMAIL_SCOPES = ("https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.compose")
MS_SCOPES = ("offline_access", "openid", "email", "https://graph.microsoft.com/Mail.ReadWrite",
             "https://graph.microsoft.com/Mail.Send")


def _ms_tenant() -> str:
    return (os.getenv("MS_OAUTH_TENANT") or "common").strip() or "common"


def client(provider: str) -> tuple[str, str]:
    if provider == "gmail":
        cid = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
        csec = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
        if cid and csec:
            return (cid, csec)
        try:
            import google_ai_account
            g_cid, g_csec = google_ai_account.get_oauth_client_config()
            if cid or g_cid:
                return (cid or g_cid, csec or g_csec)
        except Exception:  # noqa: BLE001
            pass
        return (cid, csec)
    if provider == "outlook":
        return (os.getenv("MS_OAUTH_CLIENT_ID", "").strip(), os.getenv("MS_OAUTH_CLIENT_SECRET", "").strip())
    raise ValueError("unknown mail provider")


def own_client(provider: str) -> bool:
    cid, csec = client(provider)
    if provider == "gmail":
        return bool(cid)
    return bool(cid and csec)


def configured(provider: str) -> bool:
    return own_client(provider)


def any_configured() -> bool:
    return configured("gmail") or configured("outlook")


def authorize_url(provider: str) -> str:
    return ("https://accounts.google.com/o/oauth2/v2/auth" if provider == "gmail"
            else f"https://login.microsoftonline.com/{_ms_tenant()}/oauth2/v2.0/authorize")


def token_url(provider: str) -> str:
    return ("https://oauth2.googleapis.com/token" if provider == "gmail"
            else f"https://login.microsoftonline.com/{_ms_tenant()}/oauth2/v2.0/token")


def redirect_uri(request_origin: str = "") -> str:
    import config
    explicit = os.getenv("MAILBOX_OAUTH_REDIRECT_URI", "").strip()
    if explicit:
        return explicit
    origin = (os.getenv("OTP_PUBLIC_URL", "").strip() or config.PUBLIC_URL or request_origin).rstrip("/")
    return f"{origin}/api/mailbox/oauth/callback"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def start(provider: str, *, owner: str, owner_name: str, shared: bool, redirect: str) -> str:
    """The provider's consent URL for this person; the state and PKCE verifier wait (10 minutes, single use)."""
    client_id, _secret = client(provider)
    if not configured(provider) or not client_id:
        raise http.ProviderError("This workspace has no OAuth app for that provider yet; an admin adds it in Settings.", 501)
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    with inbox.connection() as conn:
        conn.execute("DELETE FROM mailbox_oauth_states WHERE created < ?", (time.time() - STATE_TTL_S,))
        conn.execute("INSERT INTO mailbox_oauth_states (state, verifier, provider, owner, owner_name, shared, redirect_uri, created)"
                     " VALUES (?,?,?,?,?,?,?,?)", (state, verifier, provider, owner, owner_name[:120], 1 if shared else 0,
                                                   redirect, time.time()))
    query = {"client_id": client_id, "redirect_uri": redirect, "response_type": "code", "state": state,
             "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256"}
    if provider == "gmail":
        query.update(scope=" ".join(GMAIL_SCOPES), access_type="offline", prompt="consent", include_granted_scopes="true")
    else:
        query.update(scope=" ".join(MS_SCOPES), response_mode="query", prompt="select_account")
    return f"{authorize_url(provider)}?{urlencode(query)}"


def _take_state(state: str, owner: str) -> dict:
    with inbox.connection() as conn:
        r = conn.execute("SELECT * FROM mailbox_oauth_states WHERE state=?", (state or "",)).fetchone()
        if r:
            conn.execute("DELETE FROM mailbox_oauth_states WHERE state=?", (state,))
    if not r or r["created"] < time.time() - STATE_TTL_S:
        raise http.ProviderError("That sign-in link expired; start Connect again.", 400)
    if r["owner"] != owner:
        raise http.ProviderError("That sign-in was started by someone else; start Connect again.", 403)
    return {k: r[k] for k in r.keys()}


def _exchange(provider: str, form: dict) -> dict:
    client_id, client_secret = client(provider)
    if not client_id:
        raise http.ProviderError("This workspace has no OAuth app configured for that provider.", 501)
    payload = {"client_id": client_id, **form}
    if client_secret:
        payload["client_secret"] = client_secret
    with http.client() as c:
        r = http.check(c.post(token_url(provider), data=payload), "Token exchange")
    data = r.json()
    if not data.get("access_token"):
        raise http.ProviderError("The provider returned no access token", 502)
    return {"access_token": data["access_token"], "refresh_token": data.get("refresh_token") or "",
            "expires_at": time.time() + float(data.get("expires_in") or 3600), "scope": data.get("scope") or "",
            "id_token": data.get("id_token") or ""}


def _id_token_address(id_token: str) -> str:
    try:
        payload = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return ""
    return str(claims.get("email") or claims.get("preferred_username") or "").strip().lower()


def finish(state: str, code: str, *, owner: str) -> dict:
    """Complete a connection: exchange the code, learn the address, store the tokens and the mailbox record."""
    from mailboxes import gmail, outlook
    pending = _take_state(state, owner)
    provider = pending["provider"]
    grant = _exchange(provider, {"grant_type": "authorization_code", "code": code, "redirect_uri": pending["redirect_uri"],
                                 "code_verifier": pending["verifier"]})
    if not grant["refresh_token"]:
        raise http.ProviderError("The provider did not grant offline access; remove the app's access and connect again.", 400)
    address = (gmail.address(grant["access_token"]) if provider == "gmail"
               else _id_token_address(grant.pop("id_token", "")) or outlook.address(grant["access_token"]))
    grant.pop("id_token", None)
    if not address or "@" not in address:
        raise http.ProviderError("The provider did not say which mailbox this is", 502)
    row = store.upsert(provider, address, owner=pending["owner"], owner_name=pending["owner_name"], shared=bool(pending["shared"]))
    tokens.save(row["id"], grant)
    return row


def access_token(row: dict) -> str:
    """A live access token for this mailbox, refreshed when it is about to expire."""
    held = tokens.load(row["id"])
    if not held.get("refresh_token"):
        store.update(row["id"], status="reconnect", last_error="Connect this mailbox again.")
        raise http.ProviderError("This mailbox needs connecting again (Settings).", 409, reconnect=True)
    if held.get("access_token") and float(held.get("expires_at") or 0) > time.time() + REFRESH_EARLY_S:
        return held["access_token"]
    try:
        fresh = _exchange(row["provider"], {"grant_type": "refresh_token", "refresh_token": held["refresh_token"],
                                            **({"scope": " ".join(MS_SCOPES)} if row["provider"] == "outlook" else {})})
    except http.ProviderError as error:
        if error.reconnect or error.status in (400, 401):
            store.update(row["id"], status="reconnect", last_error="The provider no longer accepts this connection; connect again.")
            raise http.ProviderError("This mailbox needs connecting again (Settings).", 409, reconnect=True) from None
        raise
    fresh.pop("id_token", None)
    if not fresh["refresh_token"]:
        fresh["refresh_token"] = held["refresh_token"]
    tokens.save(row["id"], fresh)
    return fresh["access_token"]


def revoke(row: dict) -> bool:
    """Withdraw the grant at the provider where it allows an app to (Google)."""
    held = tokens.load(row["id"])
    token = held.get("refresh_token") or held.get("access_token")
    if row["provider"] != "gmail" or not token:
        return False
    try:
        with http.client() as c:
            r = c.post("https://oauth2.googleapis.com/revoke", data={"token": token})
        return r.status_code == 200
    except Exception:   # noqa: BLE001
        return False
