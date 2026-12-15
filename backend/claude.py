"""Claude and Gemini client wiring via Google Cloud Vertex AI and official CLI sessions.

All in-app AI tasks run through Google Cloud Vertex AI (Gemini & Claude) or the user's
signed-in official ``claude`` / ``agy`` CLI session. The app keeps no AI provider API keys.
"""
from __future__ import annotations

import json
import os
from typing import Any, Optional

MODEL_LIGHT = "claude-haiku-4-5@20251001"
MODEL_STEP_UP = "claude-sonnet-4-5@20250929"
MODEL_REASON = MODEL_LIGHT
MODEL_EXTRACT = os.getenv("SPLINE_MODEL_EXTRACT", MODEL_LIGHT)
MODEL_ASSISTANT = MODEL_LIGHT
GATEWAY_MODEL_REASON = MODEL_LIGHT
GATEWAY_MODEL_EXTRACT = MODEL_LIGHT
GATEWAY_MODEL_ASSISTANT = MODEL_LIGHT
ASSISTANT_QUESTION_TIER = os.getenv("OTP_ASSISTANT_QUESTION_TIER", "0") == "1"
MODEL_QUESTION = "gemini-2.5-flash-lite"

MODEL_EXTRACT_SECONDARY = os.getenv("SPLINE_MODEL_EXTRACT_2", "gemini-2.5-flash")
EXTRACT_UNION = os.getenv("SPLINE_EXTRACT_UNION", "0") == "1"


def hosted_url() -> str:
    """Legacy hosted-endpoint accessor (unused in direct Vertex AI / CLI mode)."""
    return ""


def model_slug(kind: str, default: str) -> str:
    """Return configured slug for ``kind`` or ``default``."""
    env = os.getenv(f"OTP_{kind.upper()}_MODEL_SLUG", "").strip()
    return env or default


def hosted_token() -> str:
    """Legacy hosted-token accessor (unused in direct Vertex AI / CLI mode)."""
    return ""


def hosted_enabled() -> bool:
    """Return True when Google Vertex AI or an official CLI session is ready."""
    try:
        import google_ai_account
        return google_ai_account.ready()
    except Exception:  # noqa: BLE001
        return False


def reason_model() -> str:
    from agent_runtime.provider_settings import model_for
    return model_for("reasoning")


def extract_model() -> str:
    from agent_runtime.provider_settings import model_for
    return model_for("document_extract")


OPENROUTER_MODELS: tuple[str, ...] = ()
ASSISTANT_MODEL_CHOICES = (
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.5-flash-lite",
    "claude-sonnet-4-5@20250929",
    "claude-opus-4-5@20251101",
    "claude-haiku-4-5@20251001",
)


def is_openrouter(model: str) -> bool:
    return model in OPENROUTER_MODELS


def assistant_model() -> str:
    from agent_runtime.provider_settings import model_for
    return model_for("assistant")


def step_up(model: str) -> str | None:
    """The model a failed light-tier call retries on once; None when there is no step up."""
    if model == "gemini-2.5-flash-lite":
        return "gemini-2.5-flash"
    if model == "claude-haiku-4-5@20251001":
        return "claude-sonnet-4-5@20250929"
    if model == "claude-haiku-5-5":
        return "claude-sonnet-5-5"
    return None


def account_choice() -> str:
    """Active AI backend mode."""
    return "google_vertex"


def no_ai_message() -> str:
    """What a person reads when no AI credential is configured."""
    import google_ai_account
    if (
        google_ai_account.signed_in()
        and google_ai_account.session_source() not in ("antigravity_cli", "claude_cli")
        and not (google_ai_account.get_config().get("project_id") or "")
    ):
        return "Select your Google Cloud project in Settings → Account & AI to use Gemini & Claude on Vertex AI."
    return "Sign in with Google or Claude in Settings → Account & AI to use Gemini & Claude."


def is_configured() -> bool:
    return hosted_enabled()


def _looks_claude_cli_model(model: str) -> bool:
    import re
    m = str(model or "").strip()
    low = m.lower()
    if not low or "@" in low or ("(" in m and ")" in m):
        return False
    try:
        from agent_runtime import cli_provider
        discovered = {d.lower() for d in cli_provider.get_discovered_agy_models()}
        if low in discovered:
            return False
    except Exception:  # noqa: BLE001
        pass
    if low in ("sonnet", "opus", "haiku"):
        return True
    try:
        import google_ai_account
        cli_ids = {str(x.get("id") or "").strip().lower() for x in google_ai_account.CLI_MODELS}
        if low in cli_ids:
            return True
    except Exception:  # noqa: BLE001
        pass
    if re.fullmatch(r"claude-(?:sonnet|opus|haiku)-[\d.]+(?:-\d{8})?", low):
        return True
    if re.fullmatch(r"claude-\d+(?:-\d+)?-(?:sonnet|opus|haiku)", low):
        return True
    return False


def _looks_agy_cli_model(model: str) -> bool:
    m = str(model or "").strip()
    low = m.lower()
    try:
        from agent_runtime import cli_provider
        discovered = {d.lower() for d in cli_provider.get_discovered_agy_models()}
        if low in discovered:
            return True
    except Exception:  # noqa: BLE001
        pass
    if (
        low in ("agy-default", "auto", "default")
        or low.startswith(("agy-", "gemini ", "claude "))
        or ("(" in m and ")" in m)
    ):
        return True
    if low.startswith(("gemini-", "claude-")) and "@" not in low and not _looks_claude_cli_model(m):
        try:
            from agent_runtime import cli_provider
            return not cli_provider._is_vertex_api_model_id(m)
        except Exception:  # noqa: BLE001
            return False
    return False


def get_client(model: str | None = None, *, job: str | None = None) -> Optional[Any]:
    """The model client for this process; None when no AI credential is available."""
    if not hosted_enabled():
        return None
    import google_ai_account
    from agent_runtime.provider_settings import model_for, selection

    src = google_ai_account.session_source()
    chosen_model = str(model or (model_for(job) if job else selection()["model"])).strip()

    if src in ("claude_cli", "antigravity_cli"):
        vertex_ids = {m["id"] for m in google_ai_account.VERTEX_MODELS}
        if ("@" in chosen_model or chosen_model in vertex_ids) and (google_ai_account.get_config().get("project_id") or "").strip():
            try:
                sess = google_ai_account._session_store().load() or {}
                if sess.get("access_token") or sess.get("refresh_token"):
                    from agent_runtime.vertex_provider import VertexAIClient
                    return VertexAIClient(
                        model=chosen_model,
                        project_id_source=lambda: google_ai_account.get_config()["project_id"],
                        location_source=lambda: google_ai_account.get_config()["location"],
                        token_source=google_ai_account.access_token,
                        on_token_expired=google_ai_account.refresh_access_token,
                    )
            except Exception:  # noqa: BLE001
                pass
        tools: dict[str, dict] = {}
        try:
            import cli_auth_bridge
            tools = cli_auth_bridge.detect_cli_tools() or {}
        except Exception:  # noqa: BLE001
            tools = {}
        if _looks_agy_cli_model(chosen_model) and (src == "antigravity_cli" or (tools.get("agy") or {}).get("signed_in")):
            from agent_runtime.cli_provider import CliProviderClient
            return CliProviderClient(backend="antigravity", model=chosen_model)
        if _looks_claude_cli_model(chosen_model) and (src == "claude_cli" or (tools.get("claude") or {}).get("signed_in")):
            from agent_runtime.cli_provider import CliProviderClient
            return CliProviderClient(backend="claude", model=chosen_model)
        if src == "claude_cli":
            from agent_runtime.cli_provider import CliProviderClient
            return CliProviderClient(backend="claude", model=chosen_model)
        from agent_runtime.cli_provider import CliProviderClient
        return CliProviderClient(backend="antigravity", model=chosen_model)

    from agent_runtime.vertex_provider import VertexAIClient
    return VertexAIClient(
        model=chosen_model,
        project_id_source=lambda: google_ai_account.get_config()["project_id"],
        location_source=lambda: google_ai_account.get_config()["location"],
        token_source=google_ai_account.access_token,
        on_token_expired=google_ai_account.refresh_access_token,
    )


def client_for(model: str | None = None, *, job: str | None = None) -> Optional[Any]:
    """Call get_client(model=..., job=...) when unpatched, or get_client() when tests monkeypatch a 0-arg lambda."""
    import inspect
    fn = get_client
    try:
        sig = inspect.signature(fn)
        if "model" in sig.parameters:
            return fn(model=model, job=job) if "job" in sig.parameters else fn(model=model)
    except (ValueError, TypeError):
        pass
    return fn()


MODEL_READ_TIMEOUT_S = float(os.environ.get("OTP_MODEL_READ_TIMEOUT_S") or 180)
MODEL_CONNECT_TIMEOUT_S = 10.0


def model_timeout(sdk: Any = None) -> Any:
    """The model call timeout in the HTTP library ``sdk`` is built on."""
    kind = getattr(sdk, "Timeout", None)
    if kind is None:
        import httpx
        kind = httpx.Timeout
    return kind(MODEL_READ_TIMEOUT_S, connect=MODEL_CONNECT_TIMEOUT_S)


def chat_timeout(client: Any) -> dict:
    """Per-call timeout args for Anthropic SDK clients, {} otherwise."""
    import sys
    sdk = sys.modules.get("anthropic")
    kind = getattr(sdk, "Anthropic", None)
    return {"timeout": model_timeout()} if isinstance(kind, type) and isinstance(client, kind) else {}


STREAM_ABOVE_MAX_TOKENS = 21_000
ADMISSION_WAIT_S = 120.0


def _admission_refused(error: Exception) -> float | None:
    """Seconds to wait when ``error`` is a transient busy refusal, else None."""
    if getattr(error, "status_code", None) != 429:
        return None
    body = getattr(error, "body", None)
    text = json.dumps(body) if isinstance(body, (dict, list)) else str(body or error)
    if "too_many_requests" not in text and "Too many AI requests" not in text:
        return None
    try:
        return max(1.0, min(30.0, float((getattr(error, "response", None).headers or {}).get("retry-after") or 5)))
    except (AttributeError, TypeError, ValueError):
        return 5.0


def create_message(client: Any, **kwargs: Any) -> Any:
    """``client.messages.create(**kwargs)``, streaming when max_tokens exceeds STREAM_ABOVE_MAX_TOKENS."""
    import random
    import time
    waited = 0.0
    while True:
        try:
            if int(kwargs.get("max_tokens") or 0) <= STREAM_ABOVE_MAX_TOKENS:
                return client.messages.create(**kwargs)
            with client.messages.stream(**kwargs) as st:
                return st.get_final_message()
        except Exception as error:   # noqa: BLE001
            pause = _admission_refused(error)
            if pause is None or waited + pause > ADMISSION_WAIT_S:
                raise
            pause *= 1 + random.random() * 0.5
            time.sleep(pause)
            waited += pause


NO_FORCED_TOOL_MODELS = (
    "claude-fable-5",
    "claude-fable-5-1",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-haiku-5-5",
)


def forced_tool(model: str, name: str, messages: list[dict]) -> tuple[dict, list[dict]]:
    """(tool_choice, messages) that steer ``model`` to answer through tool ``name``."""
    if model in NO_FORCED_TOOL_MODELS:
        steer = f"You MUST answer by calling the {name} tool. Do not reply in plain text."
        return {"type": "auto"}, messages + [{"role": "user", "content": steer}]
    return {"type": "tool", "name": name}, messages


def thinking_off(model: str) -> dict:
    """Request fields that minimize thinking token budget for verbatim extraction calls."""
    if model == "claude-sonnet-5-5":
        return {"thinking": {"type": "between_tools"}}
    if model == "claude-opus-5-5":
        return {"output_config": {"effort": "low"}}
    return {"thinking": {"type": "disabled"}}
