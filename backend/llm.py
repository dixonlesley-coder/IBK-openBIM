"""Model-routing seam — one place that decides which model runs a task.

Every task runs through Google Cloud Vertex AI (Gemini & Claude) or the user's
signed-in official CLI session (backend/claude.py). The app keeps no AI provider keys.
``complete()`` is the single call surface and always wraps the call in ``ai_log.timed_call``.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Optional

import ai_log
import claude


class Task(str, Enum):
    REASON = "reason"
    EXTRACT = "extract"
    ASSISTANT = "assistant"
    QUESTION = "assistant_question"
    NORMALIZE = "normalize"
    SUMMARIZE = "summarize"
    FILTER = "filter"


_NO_FORCED_TOOL_MODELS = claude.NO_FORCED_TOOL_MODELS
NO_AI_MESSAGE = claude.no_ai_message()


def route(task: Task) -> tuple[str, str]:
    """Return (provider, model_id) for a task kind."""
    from agent_runtime.provider_settings import model_for
    return "google_vertex", model_for(task.value)


def assistant_client(model: str | None = None):
    """The Assistant's model client (claude.get_client), or None when signed out."""
    return claude.get_client(model=model, job="assistant") if (model is not None) else claude.get_client()


def model_vision_map() -> dict[str, bool]:
    """Return {model_id: supports_vision} for known Vertex AI and CLI models."""
    import google_ai_account
    out = {m["id"]: bool((m.get("capabilities") or {}).get("vision", True)) for m in google_ai_account.VERTEX_MODELS}
    for m in google_ai_account.CLI_MODELS:
        out[m["id"]] = bool((m.get("capabilities") or {}).get("vision", True))
    return out


def assistant_configured() -> bool:
    return claude.is_configured()


def _client_for(task: Task, model: str | None):
    import inspect
    if task == Task.ASSISTANT and model is None:
        return assistant_client()
    fn = claude.get_client
    try:
        sig = inspect.signature(fn)
        if "model" in sig.parameters:
            return fn(model=model)
    except (ValueError, TypeError):
        pass
    return fn()


def complete(
    task: Task,
    *,
    system: Any,
    messages: list[dict],
    max_tokens: int = 1024,
    tools: Optional[list[dict]] = None,
    tool_choice: Optional[dict] = None,
    project_id: str = "",
    user: str = "",
    log_kind: Optional[str] = None,
    thinking_off: bool = False,
    _model: Optional[str] = None,
) -> Any:
    """Run a completion for ``task`` and return the provider response object."""
    provider, model = route(task)
    chosen_model = _model or model
    kind = log_kind or task.value

    if provider in ("anthropic", "google_vertex"):
        client = _client_for(task, chosen_model if _model is not None else model)
        model = chosen_model
        if client is None:
            raise RuntimeError(claude.no_ai_message())
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
        }
        if thinking_off and provider != "google_vertex" and (claude.hosted_enabled() or model in claude.NO_FORCED_TOOL_MODELS):
            kwargs["extra_body"] = claude.thinking_off(model)
        if tools:
            kwargs["tools"] = tools
        if tool_choice:
            kwargs["tool_choice"] = tool_choice
            if model in _NO_FORCED_TOOL_MODELS and tool_choice.get("type") in ("tool", "any"):
                name = tool_choice.get("name", "")
                kwargs["tool_choice"] = {"type": "auto"}
                steer = (
                    f"You MUST answer by calling the {name} tool. Do not reply in plain text."
                    if name
                    else "You MUST answer by calling one of the provided tools. Do not reply in plain text."
                )
                kwargs["messages"] = messages + [{"role": "user", "content": steer}]
        with ai_log.timed_call(model=model, kind=kind, project_id=project_id, user=user) as box:
            box["resp"] = claude.create_message(client, **kwargs)
        resp = box["resp"]
        answered = getattr(resp, "stop_reason", None) != "max_tokens" and any(
            getattr(b, "type", None) == "tool_use" for b in getattr(resp, "content", None) or []
        )
        if tool_choice and tool_choice.get("type") in ("tool", "any") and not answered and claude.step_up(model):
            return complete(
                task,
                system=system,
                messages=messages,
                max_tokens=max_tokens,
                tools=tools,
                tool_choice=tool_choice,
                project_id=project_id,
                user=user,
                log_kind=f"{kind}_step_up",
                thinking_off=thinking_off,
                _model=claude.step_up(model),
            )
        return resp

    raise RuntimeError(f"unknown provider: {provider}")
