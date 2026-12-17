"""The chat route's own helpers, whichever agent answers: the turn registry and Stop, attachment validation and the
error a failed turn shows. (Moved out of the previous agent, assistant.py, when agent_core replaced it.)"""
from __future__ import annotations

import base64
import binascii
import re
import threading

import claude
from agent_runtime import runs as run_evidence

MAX_IMAGES = 4


MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PDFS = 1
MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_THUMB_BYTES = 48 * 1024
_IMAGE_MAGIC = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),     # + "WEBP" at offset 8, checked below
}


class AttachmentError(ValueError):
    """An attachment the route refuses; ``status`` is the HTTP code to answer with."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _sniff_ok(media_type: str, raw: bytes) -> bool:
    if media_type == "application/pdf":
        return raw.startswith(b"%PDF-")
    heads = _IMAGE_MAGIC.get(media_type)
    if not heads or not any(raw.startswith(h) for h in heads):
        return False
    return media_type != "image/webp" or raw[8:12] == b"WEBP"


def _b64(data: str) -> bytes:
    try:
        return base64.b64decode(data or "", validate=True)
    except (binascii.Error, ValueError):
        raise AttachmentError(422, "an attachment is not valid base64")


def validate_attachments(atts: list[dict] | None) -> list[dict]:
    """Check what the person attached before any of it reaches the model: at most
    MAX_IMAGES images (PNG / JPEG / GIF / WebP, MAX_IMAGE_BYTES each) and MAX_PDFS
    PDF, each one's bytes matching its declared type. A ``thumb`` (the browser's
    small JPEG preview, the only part ever persisted) is kept when it is a real
    JPEG/PNG under MAX_THUMB_BYTES and silently dropped otherwise.
    Returns cleaned dicts; raises AttachmentError on anything refused."""
    out: list[dict] = []
    n_img = n_pdf = 0
    n_files = 0
    for a in atts or []:
        if a.get("kind") == "library_file":
            # A company file already uploaded to the library intake: a pointer, never bytes for the model.
            intake = str(a.get("intake_id") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", intake):
                raise AttachmentError(422, "a company file attachment needs its upload ID")
            n_files += 1
            if n_files > 5:
                raise AttachmentError(422, "attach at most 5 company files per message")
            out.append({"kind": "library_file", "intake_id": intake, "name": str(a.get("name") or "")[:120]})
            continue
        mt = str(a.get("media_type") or "").lower().strip()
        if mt == "image/jpg":
            mt = "image/jpeg"
        kind = "pdf" if (a.get("kind") == "pdf" or mt == "application/pdf") else "image"
        if kind == "pdf":
            mt = "application/pdf"
            n_pdf += 1
            if n_pdf > MAX_PDFS:
                raise AttachmentError(422, f"attach at most {MAX_PDFS} PDF per message")
            cap = MAX_PDF_BYTES
        else:
            if mt not in _IMAGE_MAGIC:
                raise AttachmentError(422, "images must be PNG, JPEG, GIF or WebP")
            n_img += 1
            if n_img > MAX_IMAGES:
                raise AttachmentError(422, f"attach at most {MAX_IMAGES} images per message")
            cap = MAX_IMAGE_BYTES
        data = str(a.get("data") or "")
        # cheap length check before decoding: base64 is 4 chars per 3 bytes
        if len(data) * 3 // 4 > cap + 3:
            raise AttachmentError(413, f"each {'PDF' if kind == 'pdf' else 'image'} must be under {cap // (1024 * 1024)} MB")
        raw = _b64(data)
        if not raw:
            raise AttachmentError(422, "an attachment is empty")
        if len(raw) > cap:
            raise AttachmentError(413, f"each {'PDF' if kind == 'pdf' else 'image'} must be under {cap // (1024 * 1024)} MB")
        if not _sniff_ok(mt, raw):
            raise AttachmentError(422, f"an attachment is not a real {mt.split('/')[-1].upper()} file")
        clean = {"kind": kind, "media_type": mt, "data": data, "name": str(a.get("name") or "")[:80]}
        if kind=='pdf' and a.get('document_type') is not None:
            if a['document_type'] not in ('drawing','specification','reference','unknown'):
                raise AttachmentError(422,'Choose a valid document type')
            clean['document_type']=a['document_type']
        thumb = a.get("thumb")
        if kind == "image" and isinstance(thumb, str) and thumb:
            m = re.match(r"^data:(image/(?:jpeg|png));base64,(.+)$", thumb)
            if m:
                try:
                    traw = base64.b64decode(m.group(2), validate=True)
                except (binascii.Error, ValueError):
                    traw = b""
                if traw and len(traw) <= MAX_THUMB_BYTES and _sniff_ok(m.group(1), traw):
                    clean["thumb"] = thumb
        out.append(clean)
    return out


# ── stop: a person can halt a running turn ───────────────────────────────────
_ACTIVE: dict[str, tuple[str, threading.Event]] = {}
_ACTIVE_LOCK = threading.Lock()


def register_turn(turn_id: str, user: str) -> threading.Event:
    from collab import workspace
    if workspace.enabled():
        from collab.team_gate import team
        shared_register = team("runtime").register_turn
        return shared_register(turn_id,user)
    ev = threading.Event()
    with _ACTIVE_LOCK:
        if turn_id in _ACTIVE:
            raise ValueError("turn ID is already active")
        _ACTIVE[turn_id] = (user, ev)
    return ev


def finish_turn(turn_id: str) -> None:
    from collab import workspace
    if workspace.enabled():
        from collab.team_gate import team
        shared_finish = team("runtime").finish_turn
        return shared_finish(turn_id)
    with _ACTIVE_LOCK:
        _ACTIVE.pop(turn_id, None)


def request_stop(turn_id: str, user: str) -> bool:
    """Ask a running turn to stop. Only the person who started it can stop it."""
    from collab import workspace
    if workspace.enabled():
        from collab.team_gate import team
        stop_turn = team("runtime").stop_turn
        return stop_turn(turn_id,user)
    with _ACTIVE_LOCK:
        row = _ACTIVE.get(turn_id)
    if not row or row[0] != user:
        return False
    row[1].set()
    return True


def turn_active(turn_id: str, user: str) -> bool:
    with _ACTIVE_LOCK:
        row = _ACTIVE.get(turn_id)
        return bool(row and row[0] == user)


# ── error classification ─────────────────────────────────────────────────────

SIGNED_OUT = "Your Google or Claude AI sign-in ended. Sign in again in Settings › Account & AI; your work is saved."
SERVICE_ERROR = "The AI service had a problem. Try again in a moment; your work is saved."


CARD_REQUIRED = ("Google Cloud billing is required for Vertex AI. Nothing was charged; everything you "
                 "made is saved.")
MODEL_STARTING = ("Starting your model, about a minute… Send your message again in a minute. Nothing was charged; your work "
                  "is saved.")
_ASLEEP_WORDS = re.compile(r"\b(paused|stopped|starting|asleep|cold)\b", re.I)
_NOT_ASLEEP = re.compile(r"limit|credit|card|company paused", re.I)
_NO_CARD = re.compile(r"\b(add|no|need[s]?|without)\s+(a|your|any)?\s*(payment\s+)?card\b", re.I)


def _no_card_words(said: str) -> bool:
    return bool(_NO_CARD.search(said)) and "limit" not in said.lower()


def classify_error(e: BaseException) -> tuple[str, str]:
    """(code, plain message) for a failure the panel must explain. The codes are
    the panel's contract: no_key, key_rejected, rate_limited, overloaded,
    provider_unreachable, plan_limit, provider_refused, model_cannot_see_images, context_too_long, signed_out (the
    AI sign-in ended: 401), service_error (the AI service answered 5xx), error (a request the service refused is
    "error", in its own words)."""
    status = getattr(e, "status_code", None)
    if status is None and getattr(e, "response", None) is not None:
        status = getattr(e.response, "status_code", None)
    name = type(e).__name__
    import ai_features
    if isinstance(e, ai_features.AiSignInRequired):
        return ("signed_out", SIGNED_OUT)
    if isinstance(e, ai_features.AiFeatureError):
        st = getattr(e, "status", None)
        if st == 401:
            return ("signed_out", SIGNED_OUT)
        if st == 429:
            return ("rate_limited", "The AI service rate limit was reached. Wait a minute and try again.")
        if st is not None and int(st) >= 500:
            return ("service_error", SERVICE_ERROR)
        return ("provider_unreachable", "Couldn't reach the AI service from this computer. Check the connection and try again.")
    from starlette.exceptions import HTTPException
    if isinstance(e, HTTPException) and status in (401, 403):
        return ("workspace_access_denied", "Your workspace session or permissions could not authorize this action. Sign in again or ask an admin to check your access. Manual takeoff remains available with valid access.")
    from agent_runtime.evaluation_budget import EvaluationLimit
    if isinstance(e, EvaluationLimit):
        return ("evaluation_limit", "This evaluation reached a prompt or spending safety limit. Saved work remains available; review it before continuing with a smaller task.")
    if status == 402:
        body = getattr(e,"body",{}) or {}
        response = getattr(e,"response",None)
        if response is not None:
            try:
                body = response.json()
            except Exception:
                pass
        detail = getattr(e,"detail",None) or body.get("detail") or body.get("error") or {}
        code = (detail.get("code") or detail.get("type")) if isinstance(detail,dict) else ""
        messages={"trial_ai_exhausted":"This trial's AI credits are used. Everything you made is saved and manual takeoff keeps working.",
                  "ai_credits_exhausted":"You've used this month's AI quota.",
                  "sheets_exhausted":"Check your AI quota in Google Cloud.",
                  "workspace_read_only":"This workspace is read-only. Everything is saved and downloadable.",
                  "ai_budget_exhausted":"AI is temporarily paused. Please check your Google Cloud quota.",
                  "trial_ai_paused":"AI is temporarily paused. Please try again later.",
                  "sandbox_ai_paused":"The demo's AI has reached today's limit. Everything you did here is saved; try again later.",
                  "workspace_ai_paused":"AI is paused in this workspace.",
                  "user_ai_exhausted":"You've reached your AI allowance."}
        if code in messages:
            return code,messages[code]
        said = str(detail.get("message") or "").strip() if isinstance(detail, dict) else ""
        if code == "card_required" or (code in ("", None, "payment_required") and said and _no_card_words(said)):
            return ("card_required", CARD_REQUIRED)
        if said and _ASLEEP_WORDS.search(said) and not _NOT_ASLEEP.search(said):
            return ("model_starting", MODEL_STARTING)
        if said:
            import re
            said = re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"<[^>]*>", "", said))[:400]
            return ("plan_limit", f"The AI service did not run this: {said} Everything you made still opens.")
        return ("plan_limit", "The AI service could not run this request; everything you made still opens.")
    if claude.hosted_enabled() and (status in (401, 403) or name in ("AuthenticationError", "PermissionDeniedError")):
        return ("provider_refused", "The AI service refused this workspace's connection. Check your Google / Claude sign-in in Settings → Account & AI; "
                                    "manual takeoff keeps working.")
    if isinstance(e, run_evidence.RunStorageFailure):
        return "execution_evidence_unavailable", "Execution evidence could not be saved. Work stopped before further tools. Review saved project state before continuing."
    name = type(e).__name__
    from agent_runtime.cerebras_provider import ProviderFailure, UnsupportedCapability, ModelProtocolError
    if isinstance(e, UnsupportedCapability):
        return "unsupported_capability", str(e)
    if isinstance(e, ModelProtocolError):
        return "incomplete_model_response", str(e)
    if isinstance(e, ProviderFailure):
        err_code = str(getattr(e, "code", "") or "")
        if status == 401:
            return "signed_out", SIGNED_OUT
        if err_code in ("model_not_found", "cli_invalid_request", "cli_error"):
            import re as _re
            raw_msg = _re.sub(r"[\x00-\x1f\x7f]+", " ", str(e)).strip()
            raw_msg = raw_msg.split("Available models:")[0].strip().rstrip("-: ")
            concise = raw_msg[:280] if raw_msg else "The selected CLI model could not run this request."
            if err_code == "model_not_found":
                return "error", f"{concise}. Choose another model in the model picker or Settings → Account & AI."
            return "error", f"{concise}"
        if status is not None and int(status) >= 500:
            return "service_error", SERVICE_ERROR
        if e.category == "provider_edge_access_denied":
            return "provider_unreachable", "Network access to the model provider was blocked before the model answered. No tools from this response ran. Check provider network access; this response does not establish that the credential is invalid."
        if status in (401, 403):
            return "key_rejected", "The AI service refused this request. Sign in again under Settings → Account & AI; your work is saved."
        if status == 429:
            return "rate_limited", "The model provider's rate limit was reached. Wait before continuing; existing project effects remain saved."
        why = str(e.category).partition(":")[2] if str(e.category).startswith("provider_refused_request") else ""
        if why == "vision_not_supported":
            return ("model_cannot_see_images", "The AI model in use can't read images, so a step that needed a picture "
                    "of the plan stopped. No tools from this response ran; your saved work is unchanged. Ask again "
                    "without that step, or use a model that reads images.")
        if why == "context_length_exceeded":
            return ("context_too_long", "This conversation is longer than the AI model can read at once. No tools "
                    "from this response ran. Start a new conversation; your saved work is unchanged.")
        if str(e.category).startswith("provider_refused_request") or (status is not None and 400 <= int(status) < 500):
            said = f" ({status})" if status else ""
            return "error", (f"The AI service refused this model request{said}, so the answer stopped here. No tools from "
                             "that response ran; anything done before it is saved.")
        return "provider_unreachable", "The model provider did not complete this response. No tools from this response ran; verify earlier saved work before continuing."
    if status == 401 or name == "AuthenticationError":
        return ("signed_out", SIGNED_OUT)
    if status == 403 or name == "PermissionDeniedError":
        return ("key_rejected", "The AI service refused this account's model access. Check your Google / Claude "
                                "account in Settings → Account & AI.")
    if status == 429 or name == "RateLimitError":
        return ("rate_limited", "The AI service rate limit was reached. Wait a minute and try again.")
    if status in (529, 503) or name == "OverloadedError":
        return ("overloaded", "The AI service is busy right now. Try again in a moment.")
    if (status is not None and int(status) >= 500) or name == "InternalServerError":
        return ("service_error", SERVICE_ERROR)
    if name in ("APIConnectionError", "APITimeoutError"):
        return ("provider_unreachable", "Couldn't reach the AI service from the server. Try again shortly.")
    return ("error", f"Something went wrong ({name}).")


# ── context ─────────────────────────────────────────────────────────────────
