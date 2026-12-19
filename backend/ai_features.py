"""Unified AI feature readiness, structured errors, and Claude/Gemini multimodal vision calls.

Replaces legacy platform feature gating with direct Google Vertex AI / Claude & Gemini CLI checks:
- Local Plan Indexer and Spec Indexer always run locally on-device.
- Vision & AI features (doors, windows, walls, rooms, views, price_list, mail_ingestion,
  hosted_models) use the signed-in user's Google Vertex AI or official Claude/Gemini CLI session.
- Google Drive Backup uses the user's Google OAuth session with ``drive.file`` scope.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
from typing import Any
from urllib.parse import urlencode

log = logging.getLogger("otp.ai_features")

FEATURES: tuple[str, ...] = (
    "plan_indexer",
    "hosted_models",
    "mail_ingestion",
    "teams",
    "cloud_backup",
    "vision",
)

VISION_MODELS: tuple[str, ...] = (
    "doors",
    "windows",
    "walls",
    "rooms",
    "views",
    "price_list",
    "detail_finishes",
)

SIGN_IN_URL = "/settings#account-ai"


class AiFeatureError(Exception):
    """Structured error raised when an AI or vision feature cannot complete."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ai_feature_error",
        status: int | None = 502,
        feature: str | None = None,
        detail: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.message = str(message)
        self.code = str(code or "ai_feature_error")
        self.status = None if status is None else int(status)
        self.feature = feature
        self._detail = dict(detail or {})

    def to_http_detail(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        if self.feature is not None:
            out["feature"] = self.feature
        if self._detail:
            out.update(self._detail)
        return out

    def detail(self, return_to: str = "") -> dict[str, Any]:
        out = self.to_http_detail()
        if return_to and isinstance(out.get("sign_in_url"), str) and out["sign_in_url"].startswith("/settings"):
            out["sign_in_url"] = f"/settings?{urlencode({'return_to': return_to})}#account-ai"
        return out


class AiSignInRequired(AiFeatureError):
    """Raised when an AI/vision feature requires signing in with Google or Claude."""

    def __init__(
        self,
        message: str = "",
        *,
        code: str = "ai_sign_in_required",
        status: int = 402,
        feature: str | None = None,
        detail: dict[str, Any] | None = None,
    ):
        if message and feature is None and (message in FEATURES or message in VISION_MODELS):
            feature = message
            message = ""
        if not message:
            try:
                import claude
                message = claude.no_ai_message()
            except Exception:  # noqa: BLE001
                message = "Sign in with Google or Claude in Settings → Account & AI to use AI features."
        merged: dict[str, Any] = {
            "sign_in_url": SIGN_IN_URL,
            "feature": feature,
            **(detail or {}),
        }
        super().__init__(message, code=code, status=status, feature=feature, detail=merged)


class PlanModelError(AiFeatureError):
    """Backward-compatible alias for plan model / vision errors."""


def signed_in_now() -> bool:
    """Return True when the user has an active Google / Claude AI sign-in."""
    try:
        import google_ai_account
        if google_ai_account.signed_in():
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def vision_available() -> bool:
    """Return True when Google Vertex AI, Claude/Gemini CLI bridge, or a configured AI client is ready."""
    try:
        import google_ai_account
        if google_ai_account.ready():
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        import claude
        if claude.is_configured():
            return True
        if claude.get_client() is not None:
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def has(feature: str) -> bool:
    """Return True when ``feature`` is ready to run."""
    if feature == "plan_indexer":
        try:
            import local_plan_indexer
            return local_plan_indexer.enabled()
        except Exception:  # noqa: BLE001
            return True
    if feature == "cloud_backup":
        try:
            import google_ai_account
            return bool(google_ai_account.signed_in() and google_ai_account.has_drive_scope())
        except Exception:  # noqa: BLE001
            return False
    if feature == "teams":
        return bool(os.getenv("OTP_TEAMS_RELAY", "").strip())
    return vision_available()


def require(feature: str) -> None:
    """Raise AiSignInRequired unless ``feature`` is ready."""
    if not has(feature):
        raise AiSignInRequired(feature=feature)


def require_ai_client(feature: str) -> tuple[Any, str]:
    """Return ``(client, model)`` for ``feature``, or raise AiSignInRequired if signed out."""
    import inspect
    import claude
    from agent_runtime import provider_settings

    job = provider_settings.job_for_feature(feature)
    try:
        model = str(provider_settings.model_for(job) or "")
    except Exception:  # noqa: BLE001
        model = ""
    fn = claude.get_client
    client = None
    try:
        sig = inspect.signature(fn)
        if "model" in sig.parameters:
            client = fn(model=model or None, job=job)
        else:
            client = fn()
    except (ValueError, TypeError):
        client = fn()
    if client is None:
        raise AiSignInRequired(claude.no_ai_message(), feature=feature)
    if not model:
        model = str(getattr(client, "model", "") or claude.extract_model())
    return client, model


def _extract_response_text(resp: Any) -> str:
    content = getattr(resp, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") == "text" and block.get("text"):
                    parts.append(str(block["text"]))
            else:
                if getattr(block, "type", None) == "text" and getattr(block, "text", None):
                    parts.append(str(block.text))
        return "\n".join(parts)
    text = getattr(resp, "text", None)
    return str(text) if isinstance(text, str) else ""


def _strip_json_fences(raw: str) -> str:
    s = (raw or "").strip()
    m = re.match(r"^```(?:json)?\s*\n?(.*?)\n?\s*```$", s, re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*```$", "", s)
    return s.strip()


def _parse_json_payload(raw_text: str, feature: str) -> dict[str, Any] | list[Any]:
    cleaned = _strip_json_fences(raw_text)
    if not cleaned:
        raise AiFeatureError(
            f"AI vision returned an empty response for {feature}.",
            code="empty_response",
            status=502,
            feature=feature,
        )
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, (dict, list)):
            return parsed
    except ValueError:
        pass

    try:
        from agent_core.repair import lenient_json
        parsed = lenient_json(cleaned)
        if isinstance(parsed, (dict, list)):
            return parsed
    except Exception:  # noqa: BLE001
        pass

    for pattern in (r"\{.*\}", r"\[.*\]"):
        m = re.search(pattern, cleaned, re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(0))
                if isinstance(parsed, (dict, list)):
                    return parsed
            except ValueError:
                continue

    raise AiFeatureError(
        f"AI vision response for {feature} was not valid JSON.",
        code="invalid_json",
        status=502,
        feature=feature,
    )


DEFAULT_VISION_CONCURRENCY = 20
MAX_VISION_CONCURRENCY = 32


def vision_concurrency(
    total: int,
    *,
    env_var: str = "",
    default: int = DEFAULT_VISION_CONCURRENCY,
    cap: int = MAX_VISION_CONCURRENCY,
) -> int:
    """Return bounded concurrent per-sheet AI Vision worker count."""
    n = int(total or 0)
    if n <= 0:
        return 0
    raw = ""
    if env_var:
        raw = os.getenv(env_var, "").strip()
    if not raw:
        raw = os.getenv("OTP_VISION_CONCURRENCY", "").strip()
    workers = int(default)
    if raw:
        try:
            workers = int(raw)
        except ValueError:
            workers = int(default)
    workers = max(1, min(int(cap), workers))
    return min(n, workers)


def vision_json(
    feature: str,
    image_bytes: bytes,
    mime_type: str,
    prompt: str,
    *,
    system: str = "",
    max_tokens: int = 4096,
    model: str | None = None,
) -> dict[str, Any] | list[Any]:
    """Send an image + prompt to the active Claude/Gemini client and parse a JSON object or array."""
    client, default_model = require_ai_client(feature)
    chosen_model = str(model or default_model or "").strip()
    media_type = str(mime_type or "image/png").strip() or "image/png"
    b64 = base64.b64encode(image_bytes).decode("ascii")
    messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": media_type,
                        "data": b64,
                    },
                },
                {"type": "text", "text": prompt},
            ],
        }
    ]
    kwargs: dict[str, Any] = {
        "model": chosen_model,
        "max_tokens": int(max_tokens),
        "messages": messages,
    }
    if system:
        kwargs["system"] = system

    try:
        resp = client.messages.create(**kwargs)
    except AiFeatureError:
        raise
    except Exception as exc:  # noqa: BLE001
        status_code = getattr(exc, "status_code", None)
        err_code = str(getattr(exc, "code", "") or "")
        if status_code == 401 or err_code in ("unauthorized", "auth_error"):
            raise AiSignInRequired(str(exc), feature=feature) from exc
        raise AiFeatureError(
            f"AI vision call for {feature} failed: {exc}",
            code=err_code or "ai_vision_failed",
            status=int(status_code) if isinstance(status_code, int) and 400 <= status_code < 600 else 502,
            feature=feature,
        ) from exc

    raw_text = _extract_response_text(resp)
    return _parse_json_payload(raw_text, feature)


def added_models_payload() -> dict[str, Any]:
    """Return built-in Claude/Gemini AI vision model availability for /api/ai/added-models."""
    ready_now = vision_available()
    models = [
        {"id": "doors", "name": "Door Detector", "kind": "vision", "feature": "doors", "available": ready_now},
        {"id": "windows", "name": "Window & Storefront Detector", "kind": "vision", "feature": "windows", "available": ready_now},
        {"id": "walls", "name": "Wall Detector", "kind": "vision", "feature": "walls", "available": ready_now},
        {"id": "rooms", "name": "Room / Floor Model", "kind": "vision", "feature": "rooms", "available": ready_now},
        {"id": "views", "name": "Sheet View Detector", "kind": "vision", "feature": "views", "available": ready_now},
        {"id": "price_list", "name": "Price List Reader", "kind": "vision", "feature": "price_list", "available": ready_now},
    ]
    return {
        "added": {m["id"]: ready_now for m in models},
        "models": models,
        "vision_ready": ready_now,
        "settings_url": SIGN_IN_URL,
    }


def extensions_payload() -> dict[str, Any]:
    """Return active Google/Claude AI & local extensions for /api/ai/extensions."""
    import google_ai_account
    summary = google_ai_account.account_summary()
    ready_now = vision_available()
    drive_ready = bool(summary.get("drive_backup_ready"))
    items = [
        {
            "id": "google_drive_backup",
            "name": "Google Drive Backup",
            "enabled": drive_ready,
            "on": drive_ready,
            "ready": drive_ready,
        },
        {
            "id": "gmail_ingest",
            "name": "Gmail Job-Mail Ingestion",
            "enabled": ready_now,
            "on": ready_now,
            "ready": ready_now,
        },
        {
            "id": "vision_takeoff",
            "name": "Claude / Gemini Vision Takeoff",
            "enabled": ready_now,
            "on": ready_now,
            "ready": ready_now,
        },
        {
            "id": "local_plan_indexer",
            "name": "Local Plan Indexer",
            "enabled": True,
            "on": True,
            "ready": True,
        },
    ]
    return {
        "extensions": [item["id"] for item in items if item["enabled"]],
        "items": items,
        "vision_ready": ready_now,
        "drive_backup_ready": drive_ready,
        "signed_in": bool(summary.get("signed_in")),
        "provider": summary.get("provider") or "",
    }
