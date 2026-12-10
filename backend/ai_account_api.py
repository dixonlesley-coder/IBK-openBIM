"""Routes for Google / Claude AI sign-in, Vertex AI configuration, and AI feature status.

    GET  /api/account                     current Google / Claude sign-in state
    POST /api/account/start               start Google OAuth 2.0 + PKCE browser flow
    POST /api/account/browser-signin      start 1-click official CLI browser sign-in
    GET  /api/account/cli-auth/status     poll CLI browser sign-in job
    POST /api/account/cli-auth/code       submit pasted auth code to CLI sign-in job
    POST /api/account/cli-auth/cancel     cancel CLI sign-in job
    GET  /auth/start                      browser redirect to Google OAuth
    GET  /auth/callback                   loopback OAuth callback exchanging code for tokens
    POST /api/account/signout             revoke and clear local AI session
    POST /api/account/skip                acknowledge optional account prompt
    GET  /api/account/google/config       read non-secret OAuth / Vertex AI settings
    PUT  /api/account/google/config       save OAuth client / GCP project / Vertex location
    POST /api/account/google/local-signin sign in from local gcloud ADC or Gemini CLI creds
    GET  /api/account/google/projects     discover accessible GCP projects
    POST /api/account/language            save UI language preference locally

    GET  /api/ai/account                  normalized AI & Google Drive readiness summary
    POST /api/ai/sign-out                 sign out and return updated AI summary
    POST /api/ai/first-run-seen           mark first-run prompt seen locally
    GET  /api/ai/extensions               active AI & Drive extensions
    GET  /api/ai/added-models             built-in Claude/Gemini vision models availability
"""
from __future__ import annotations

import html
import os

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict

import ai_features
import cli_auth_bridge
import google_ai_account
from deps import current_user

router = APIRouter()


def _local_port(request: Request) -> int:
    return int(request.url.port or os.getenv("OTP_LOCAL_PORT") or 8765)


def _safe_next(value: object) -> str:
    v = value.strip() if isinstance(value, str) else ""
    return v[:300] if v.startswith("/") and not v.startswith("//") and "://" not in v and "\\" not in v and "\n" not in v else ""


def _google_error(e: Exception) -> JSONResponse:
    code = getattr(e, "code", "auth_error")
    status = getattr(e, "status", None)
    if not isinstance(status, int) or status < 400:
        status = {
            "not_allowed": 403,
            "ask_owner": 403,
            "offline": 503,
            "unavailable": 503,
            "signed_out": 401,
            "session_ended": 401,
        }.get(code, 400)
    return JSONResponse({"detail": {"code": code, "message": str(e)}}, status_code=status)


def _page(title: str, body: str, ok: bool, status: int | None = None) -> HTMLResponse:
    tone = "#1f7a4d" if ok else "#a33a2b"
    doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title, quote=False)} · IBK-openBIM</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;background:#f6f5f2;color:#1d1d1b;margin:0;display:grid;place-items:center;min-height:100vh}}
main{{background:#fff;border:1px solid #e3e0d8;border-radius:14px;padding:32px 36px;max-width:440px;margin:16px}}
h1{{font-size:20px;margin:0 0 8px;color:{tone}}}p{{margin:0 0 12px}}a{{color:#1d4ed8}}</style></head>
<body><main><h1>{html.escape(title, quote=False)}</h1>{body}</main></body></html>"""
    return HTMLResponse(
        doc,
        status_code=status or (200 if ok else 400),
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


class StartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: str = "signin"
    next: str = ""


class LanguageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: str = ""


class GoogleConfigBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str | None = None
    client_secret: str | None = None
    project_id: str | None = None
    location: str | None = None


class BrowserSignInBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = "google"
    next: str = ""
    install_if_missing: bool = True
    force_browser: bool = False


class CliCodeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str
    code: str


class CliCancelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str


@router.get("/api/account")
def account(request: Request, refresh: bool = False):
    current_user(request)
    return google_ai_account.status_view(refresh=refresh)


@router.post("/api/account/start")
def start(body: StartBody, request: Request):
    current_user(request)
    try:
        flow = google_ai_account.start_oauth(port=_local_port(request), next_path=body.next)
        return {"authorize_url": flow["authorize_url"]}
    except google_ai_account.GoogleAuthError as e:
        return _google_error(e)


@router.post("/api/account/browser-signin")
def browser_signin(body: BrowserSignInBody, request: Request):
    current_user(request)
    try:
        return cli_auth_bridge.start_browser_signin(
            body.provider,
            port=_local_port(request),
            next_path=body.next,
            install_if_missing=body.install_if_missing,
            force_browser=body.force_browser,
        )
    except google_ai_account.GoogleAuthError as e:
        return _google_error(e)


@router.get("/api/account/cli-auth/status")
def cli_auth_status(job_id: str, request: Request):
    current_user(request)
    try:
        return cli_auth_bridge.get_job_status(job_id)
    except google_ai_account.GoogleAuthError as e:
        return _google_error(e)


@router.post("/api/account/cli-auth/code")
def cli_auth_code(body: CliCodeBody, request: Request):
    current_user(request)
    try:
        return cli_auth_bridge.submit_job_code(body.job_id, body.code)
    except google_ai_account.GoogleAuthError as e:
        return _google_error(e)


@router.post("/api/account/cli-auth/cancel")
def cli_auth_cancel(body: CliCancelBody, request: Request):
    current_user(request)
    try:
        return cli_auth_bridge.cancel_job(body.job_id)
    except google_ai_account.GoogleAuthError as e:
        return _google_error(e)


@router.get("/auth/start")
def start_redirect(request: Request, intent: str = "signin"):
    current_user(request)
    try:
        flow = google_ai_account.start_oauth(port=_local_port(request), next_path="")
        return RedirectResponse(flow["authorize_url"], status_code=302)
    except google_ai_account.GoogleAuthError as e:
        if getattr(e, "code", "") in ("offline", "unavailable"):
            return _page(
                "Google sign-in isn't available right now",
                f"<p>{html.escape(str(e))}</p><p><a href=\"/auth/start\">Retry</a> · "
                "<a href=\"/\">Back to IBK-openBIM</a></p>",
                False,
                status=503,
            )
        return _google_error(e)


@router.get("/auth/callback")
def callback(state: str = "", code: str = "", error: str = "", error_description: str = ""):
    try:
        view = google_ai_account.finish_oauth(
            code=code, state=state, error=error, error_description=error_description
        )
    except google_ai_account.GoogleAuthError as e:
        status = 503 if getattr(e, "code", "") == "offline" else 400
        return _page("Google Sign-In didn't finish", f"<p>{html.escape(str(e))}</p>", False, status=status)
    who = (view.get("profile") or {}).get("email") or (view.get("profile") or {}).get("name") or "your Google account"
    next_path = _safe_next(view.get("next")) or "/"
    return _page(
        "Signed in with Google",
        f"<p>Signed in as {html.escape(who)}. Signed in with Google. You can return to IBK-openBIM and close this tab.</p>"
        f"<p><a href=\"{html.escape(next_path)}\">Open IBK-openBIM here</a></p>",
        True,
    )


@router.post("/api/account/signout")
def sign_out(request: Request):
    current_user(request)
    return google_ai_account.sign_out()


@router.post("/api/account/skip")
def skip(request: Request):
    current_user(request)
    return google_ai_account.mark_first_run_seen()


@router.get("/api/account/google/config")
def google_config(request: Request):
    current_user(request)
    models = (
        google_ai_account.CLI_MODELS
        if google_ai_account.session_source() == "claude_cli"
        else google_ai_account.VERTEX_MODELS
    )
    return {
        **google_ai_account.get_config(),
        "models": models,
        "locations": list(google_ai_account.VERTEX_LOCATIONS),
        "signed_in": google_ai_account.signed_in(),
        "ready": google_ai_account.ready(),
    }


@router.put("/api/account/google/config")
def save_google_config(body: GoogleConfigBody, request: Request):
    current_user(request)
    google_ai_account.save_config(
        client_id=body.client_id,
        client_secret=body.client_secret,
        project_id=body.project_id,
        location=body.location,
    )
    return google_ai_account.status_view()


@router.post("/api/account/google/local-signin")
def google_local_signin(request: Request):
    current_user(request)
    try:
        return google_ai_account.sign_in_from_local_cli()
    except google_ai_account.GoogleAuthError as e:
        return _google_error(e)


@router.get("/api/account/google/projects")
def google_projects(request: Request):
    current_user(request)
    try:
        return {"projects": google_ai_account.discover_projects()}
    except google_ai_account.GoogleAuthError as e:
        return _google_error(e)


@router.post("/api/account/language")
def language(body: LanguageBody, request: Request):
    """Save the UI language preference locally."""
    current_user(request)
    try:
        return google_ai_account.save_language(body.language)
    except google_ai_account.GoogleAuthError as e:
        return _google_error(e)


@router.get("/api/ai/account")
def ai_account(request: Request):
    current_user(request)
    return google_ai_account.account_summary()


@router.post("/api/ai/sign-out")
def ai_sign_out(request: Request):
    current_user(request)
    view = google_ai_account.sign_out()
    return {**view, **google_ai_account.account_summary()}


@router.post("/api/ai/first-run-seen")
def ai_first_run_seen(request: Request):
    current_user(request)
    return google_ai_account.mark_first_run_seen()


@router.get("/api/ai/extensions")
def ai_extensions(request: Request):
    current_user(request)
    return ai_features.extensions_payload()


@router.get("/api/ai/added-models")
def ai_added_models(request: Request):
    current_user(request)
    return ai_features.added_models_payload()
