"""Anthropic-compatible model client backed by official local CLIs (``claude`` & ``agy``).

Provides the exact same ``.messages.create(...)``, ``.messages.stream(...)``, and
``.messages.count_tokens(...)`` contract as ``VertexAIClient`` without storing or
sending any API keys — delegating execution to the user's signed-in first-party CLI.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import cli_auth_bridge
from agent_core.repair import lenient_json
from agent_runtime.cerebras_provider import ProviderFailure, _field
from agent_runtime.vertex_provider import Message, TextBlock, ToolUseBlock, Usage

DEFAULT_CLAUDE_MODEL = "sonnet"
DEFAULT_AGY_MODEL = ""
CLI_TIMEOUT_S = 300.0
CLI_STDIN_THRESHOLD = 4000

_RESOLVED_MODELS_LOCK = threading.Lock()
_RESOLVED_CLI_MODELS: dict[tuple[str, str], str] = {}
_DISCOVERED_AGY_MODELS: list[str] = []

_EXT_MAP = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}


def record_discovered_agy_models(models: list[str]) -> None:
    """Remember real Antigravity model display names discovered from CLI probes or retries."""
    cleaned = [str(m or "").strip() for m in (models or []) if str(m or "").strip()]
    if not cleaned:
        return
    non_orch = [m for m in cleaned if "orchestrator" not in m.lower()]
    pool = non_orch or cleaned
    with _RESOLVED_MODELS_LOCK:
        seen = set(_DISCOVERED_AGY_MODELS)
        for name in pool:
            if name not in seen:
                seen.add(name)
                _DISCOVERED_AGY_MODELS.append(name)


def get_discovered_agy_models() -> list[str]:
    with _RESOLVED_MODELS_LOCK:
        return list(_DISCOVERED_AGY_MODELS)


def clear_resolved_model_cache() -> None:
    """Clear cached CLI model resolutions (used in tests and on sign-out)."""
    with _RESOLVED_MODELS_LOCK:
        _RESOLVED_CLI_MODELS.clear()
        _DISCOVERED_AGY_MODELS.clear()


def _subprocess_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _cli_env(backend: str) -> dict[str, str]:
    env = dict(os.environ)
    if backend == "claude":
        env.pop("ANTHROPIC_API_KEY", None)
    return env


def _is_auth_error(text: str) -> bool:
    low = (text or "").lower()
    return any(
        marker in low
        for marker in (
            "authentication required",
            "not logged in",
            "not authenticated",
            "auth login",
            "unauthenticated",
            "please log in",
            "sign in",
        )
    )


def _is_invalid_model_error(text: str) -> bool:
    low = (text or "").lower()
    return any(
        marker in low
        for marker in (
            "invalid model selection",
            "is not recognized as a known model",
            "unknown model",
            "model not found",
            "invalid model",
            "available models:",
        )
    )


def _is_unknown_flag_error(text: str) -> bool:
    low = (text or "").lower()
    return any(
        marker in low
        for marker in (
            "unknown option",
            "unrecognized option",
            "unexpected argument",
            "unknown flag",
            "unknown command-line option",
            "unrecognized arguments",
            "unknown argument",
        )
    )


def _is_deterministic_cli_error(text: str) -> bool:
    low = (text or "").lower()
    return (
        _is_invalid_model_error(low)
        or _is_unknown_flag_error(low)
        or any(
            marker in low
            for marker in (
                "winerror 206",
                "filename or extension is too long",
                "argument list too long",
                "prompt is too long",
                "invalid json schema",
                "schema error",
            )
        )
    )


def _is_vertex_api_model_id(model: str) -> bool:
    """Return True for Vertex AI / Anthropic REST API model IDs that ``agy`` CLI does not recognize."""
    m = str(model or "").strip().lower()
    if not m or m in ("default", "agy-default", "auto"):
        return True
    if "@" in m:
        return True
    with _RESOLVED_MODELS_LOCK:
        discovered_low = {d.lower() for d in _DISCOVERED_AGY_MODELS}
    if m in discovered_low:
        return False
    if m.startswith(("gemini-1.", "gemini-2.")):
        return True
    if m in ("gemini-3-flash-preview", "gemini-3.1-pro-preview", "gemini-3-pro-preview"):
        return True
    try:
        import google_ai_account
        vertex_ids = {str(x.get("id") or "").strip().lower() for x in google_ai_account.VERTEX_MODELS}
        cli_ids = {str(x.get("id") or "").strip().lower() for x in google_ai_account.CLI_MODELS}
    except Exception:  # noqa: BLE001
        vertex_ids, cli_ids = set(), set()
    if m in vertex_ids or m in cli_ids:
        return True
    if re.fullmatch(r"claude-(?:sonnet|opus|haiku)-[\d.]+(?:-\d{8})?", m):
        return True
    if re.fullmatch(r"claude-\d+(?:-\d+)?-(?:sonnet|opus|haiku)", m):
        return True
    return False


def _parse_available_models(text: str) -> list[str]:
    """Extract model display names from a CLI ``Available models: ...`` error message."""
    if not text:
        return []
    m = re.search(r"available models\s*:\s*(.+)", text, flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return []
    tail = m.group(1).strip()
    if not tail:
        return []

    # Multi-line output (bulleted or plain lines)
    raw_lines = [ln.strip().lstrip("-*•").strip() for ln in tail.splitlines() if ln.strip()]
    if len(raw_lines) > 1:
        cleaned = [ln for ln in raw_lines if not ln.lower().startswith(("usage:", "try ", "hint:"))]
        if cleaned:
            return cleaned

    # Single-line space-separated Antigravity names like:
    # "Gemini 4 Neon (High) Gemini 4 Carbon (Medium) Claude Sonnet 5.5 (High)"
    paren_matches = [
        re.sub(r"\s+", " ", hit).strip()
        for hit in re.findall(r"([A-Za-z][A-Za-z0-9._\- ]*?\([^)]+\))", tail)
        if hit.strip()
    ]
    if paren_matches:
        return paren_matches

    # Comma-separated fallback
    if "," in tail:
        return [part.strip() for part in tail.split(",") if part.strip()]

    return [tail]


def _pick_available_model(models: list[str], requested: str = "") -> str:
    """Pick the best vision-capable model from a CLI's advertised model list."""
    if not models:
        return ""
    req = str(requested or "").lower()
    req_tokens = {t for t in re.findall(r"[a-z0-9.]+", req) if t}
    non_orch = [m for m in models if "orchestrator" not in m.lower()]
    pool = non_orch or models

    def _score(name: str) -> tuple[int, int, int, int]:
        low = name.lower()
        cand_tokens = {t for t in re.findall(r"[a-z0-9.]+", low) if t}
        overlap = len(req_tokens & cand_tokens) if req_tokens else 0
        want_claude = "claude" in req or "sonnet" in req or "opus" in req or "haiku" in req
        if want_claude:
            if "opus" in req and "opus" in low:
                fam = 4
            elif "sonnet" in low:
                fam = 4
            elif "claude" in low:
                fam = 3
            elif "gemini" in low:
                fam = 2
            else:
                fam = 1
        else:
            if "gemini" in low:
                fam = 4
            elif "sonnet" in low:
                fam = 3
            elif "claude" in low:
                fam = 2
            else:
                fam = 1

        # Prefer fast/balanced Gemini tiers (Carbon/Neon) over experimental/unknown
        tier = 2 if ("carbon" in low or "neon" in low or "sonnet" in low) else 1
        # Prefer High / Medium effort for accurate multimodal plan reading
        if "(medium)" in low:
            effort = 4
        elif "(high)" in low:
            effort = 3
        elif "(low)" in low:
            effort = 2
        else:
            effort = 1
        return (overlap, fam, tier, effort)

    return max(pool, key=_score)


def _retry_model_candidates(current_model: str, detail: str, requested: str, tried: set[str]) -> list[str]:
    """Build ordered fallback model names after a CLI invalid-model error."""
    out: list[str] = []
    parsed = _parse_available_models(detail)
    if parsed:
        record_discovered_agy_models(parsed)
        picked = _pick_available_model(parsed, requested)
        if picked and picked not in tried and picked not in out:
            out.append(picked)
        for alt in parsed:
            if "orchestrator" not in alt.lower() and alt not in tried and alt not in out:
                out.append(alt)
                break
    allow_empty = not str(requested or "").strip() or _is_vertex_api_model_id(requested)
    if allow_empty and current_model and "" not in tried and "" not in out:
        out.append("")
    return out


def _make_cli_failure(
    backend: str,
    message: str,
    *,
    status_code: int | None = None,
    err_code: str | None = None,
) -> ProviderFailure:
    clean = message.strip() or f"{backend} CLI failed."
    is_auth = status_code == 401 or _is_auth_error(clean)
    is_invalid_model = _is_invalid_model_error(clean)
    is_deterministic = is_invalid_model or _is_deterministic_cli_error(clean)
    if is_auth:
        code = 401
        category = "provider_access_denied"
        resolved_code = err_code or "unauthorized"
    elif status_code is not None:
        code = status_code
        category = "cli_invalid_request" if 400 <= code < 500 else "provider_failure"
        resolved_code = err_code or ("model_not_found" if is_invalid_model else "cli_invalid_request" if code < 500 else "cli_error")
    elif is_deterministic:
        code = 400
        category = "cli_invalid_request"
        resolved_code = err_code or ("model_not_found" if is_invalid_model else "cli_invalid_request")
    else:
        code = 502
        category = "provider_failure"
        resolved_code = err_code or "cli_error"
    err = ProviderFailure(clean, status_code=code, category=category)
    err.code = resolved_code
    return err


def _map_model(backend: str, model: str | None) -> str:
    m = str(model or "").strip()
    if backend == "claude":
        if not m or m.startswith("gemini-") or m in ("default", "agy-default", "auto"):
            return "sonnet"
        if m.startswith("claude-sonnet-4-5"):
            return "sonnet"
        if m.startswith("claude-opus-4-5"):
            return "opus"
        if m.startswith("claude-haiku-4-5") or m.startswith("claude-haiku"):
            return "haiku"
        if m.startswith("claude-"):
            return m
        if m in ("sonnet", "opus", "haiku"):
            return m
        return "sonnet"

    # backend == "antigravity":
    # The official `agy` CLI uses its own model display catalog (e.g. "Gemini 4 Carbon (High)")
    # and rejects Vertex AI REST API IDs like "gemini-2.5-flash". Omit --model for Vertex IDs
    # so `agy` uses the user's configured default model cleanly.
    if _is_vertex_api_model_id(m):
        return ""
    return m


def _extract_system_text(system: Any) -> str:
    if not system:
        return ""
    if isinstance(system, str):
        return system
    parts: list[str] = []
    for block in system:
        if isinstance(block, str):
            parts.append(block)
        elif _field(block, "type") == "text":
            t = _field(block, "text", "")
            if t:
                parts.append(str(t))
    return "\n".join(parts)


def _decode_image_to_dir(source: Any, tmp_dir: Path, idx: int) -> Path | None:
    if _field(source, "type") != "base64":
        return None
    raw_b64 = str(_field(source, "data") or "").strip()
    if not raw_b64:
        return None
    media_type = str(_field(source, "media_type") or "image/png").lower()
    ext = _EXT_MAP.get(media_type, "png")
    img_path = tmp_dir / f"image_{idx}.{ext}"
    img_path.write_bytes(base64.b64decode(raw_b64))
    return img_path


def _serialize_tool_result_content(content: Any, tmp_dir: Path, img_counter: list[int]) -> tuple[str, bool]:
    if content is None:
        return "", False
    if isinstance(content, str):
        return content, False
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False), False
    parts: list[str] = []
    has_images = False
    for block in content:
        if isinstance(block, str):
            parts.append(block)
            continue
        kind = _field(block, "type")
        if kind == "text":
            parts.append(str(_field(block, "text", "") or ""))
        elif kind == "image":
            img_counter[0] += 1
            saved = _decode_image_to_dir(_field(block, "source") or {}, tmp_dir, img_counter[0])
            if saved is not None:
                has_images = True
                parts.append(f"[Attached image file: {saved} — inspect it to answer]")
        else:
            parts.append(json.dumps(block if isinstance(block, dict) else str(block), ensure_ascii=False, default=str))
    return "\n".join(p for p in parts if p), has_images


def _build_prompt_and_media(
    *,
    system: Any,
    messages: list[dict[str, Any]],
    tmp_dir: Path,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: dict[str, Any] | None = None,
) -> tuple[str, bool, dict[str, Any] | None, str | None]:
    """Return ``(prompt, has_images, json_schema_dict_or_none, forced_tool_name_or_none)``."""
    sections: list[str] = []
    has_images = False
    img_counter = [0]

    sys_text = _extract_system_text(system)
    if sys_text:
        sections.append(f"[SYSTEM]\n{sys_text}")

    for msg in messages or []:
        role = str(msg.get("role") or "user").upper()
        raw_content = msg.get("content")
        lines: list[str] = []

        if isinstance(raw_content, str):
            lines.append(raw_content)
        elif isinstance(raw_content, list):
            for block in raw_content:
                if isinstance(block, str):
                    lines.append(block)
                    continue
                kind = _field(block, "type")
                if kind == "text":
                    txt = str(_field(block, "text", "") or "")
                    if txt:
                        lines.append(txt)
                elif kind == "image":
                    img_counter[0] += 1
                    saved = _decode_image_to_dir(_field(block, "source") or {}, tmp_dir, img_counter[0])
                    if saved is not None:
                        has_images = True
                        lines.append(f"[Attached image file: {saved} — inspect it to answer]")
                elif kind == "tool_use":
                    name = str(_field(block, "name") or "")
                    call_id = str(_field(block, "id") or "")
                    inp = _field(block, "input")
                    inp_json = json.dumps(inp if isinstance(inp, dict) else {}, ensure_ascii=False)
                    lines.append(f"[TOOL_USE name={name} id={call_id}]\n{inp_json}")
                elif kind == "tool_result":
                    t_id = str(_field(block, "tool_use_id") or "")
                    is_err = bool(_field(block, "is_error", False))
                    res_text, res_img = _serialize_tool_result_content(_field(block, "content"), tmp_dir, img_counter)
                    if res_img:
                        has_images = True
                    err_tag = " is_error=true" if is_err else ""
                    lines.append(f"[TOOL_RESULT tool_use_id={t_id}{err_tag}]\n{res_text}")
                elif kind in ("thinking", "reasoning"):
                    continue
                else:
                    lines.append(json.dumps(block if isinstance(block, dict) else str(block), ensure_ascii=False, default=str))
        elif raw_content is not None:
            lines.append(str(raw_content))

        sections.append(f"[{role}]\n" + "\n".join(lines))

    schema_obj: dict[str, Any] | None = None
    forced_name: str | None = None

    if tools:
        choice_type = str((tool_choice or {}).get("type") or "auto").lower() if isinstance(tool_choice, dict) else "auto"
        choice_name = str((tool_choice or {}).get("name") or "") if isinstance(tool_choice, dict) else ""

        if choice_type == "tool" and choice_name:
            forced_name = choice_name
            matched = next((t for t in tools if isinstance(t, dict) and t.get("name") == choice_name), None)
            raw_schema = (matched or {}).get("input_schema") if isinstance(matched, dict) else None
            desc = str((matched or {}).get("description") or "") if isinstance(matched, dict) else ""
            if isinstance(raw_schema, dict) and not _has_complex_schema_features(raw_schema):
                sanitized = _strip_unsupported_schema_meta(raw_schema)
                schema_obj = {
                    "type": "object",
                    "properties": {"tool_input": sanitized},
                    "required": ["tool_input"],
                }
                sections.append(
                    f"[TOOL_INSTRUCTIONS]\n"
                    f"You MUST respond strictly as JSON matching the required schema by calling tool `{choice_name}`.\n"
                    f"Tool description: {desc}\n"
                    f"Put the tool's arguments object in `tool_input`."
                )
            else:
                schema_obj = {
                    "type": "object",
                    "properties": {"arguments_json": {"type": "string"}},
                    "required": ["arguments_json"],
                }
                sections.append(
                    f"[TOOL_INSTRUCTIONS]\n"
                    f"You MUST call tool `{choice_name}`.\n"
                    f"Tool description: {desc}\n"
                    f"Tool input_schema: {json.dumps(raw_schema or {}, ensure_ascii=False)}\n"
                    f"Respond strictly as JSON with `arguments_json` containing a JSON-encoded object matching the input_schema."
                )
        else:
            tool_specs = [
                {
                    "name": str(t.get("name") or ""),
                    "description": str(t.get("description") or ""),
                    "input_schema": t.get("input_schema") or {},
                }
                for t in tools
                if isinstance(t, dict) and t.get("name")
            ]
            schema_obj = {
                "type": "object",
                "properties": {
                    "reply": {"type": "string"},
                    "tool_calls": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "arguments_json": {"type": "string"},
                            },
                            "required": ["name", "arguments_json"],
                        },
                    },
                },
                "required": ["reply", "tool_calls"],
            }
            extra_rule = (
                "You MUST emit at least one tool call in `tool_calls`."
                if choice_type == "any"
                else "Do NOT emit any tool calls; set `tool_calls` to []."
                if choice_type == "none"
                else "If tools are needed, emit them in `tool_calls` with `arguments_json` as a JSON string and leave `reply` empty or concise; otherwise answer in `reply` with `tool_calls: []`."
            )
            sections.append(
                "[AVAILABLE_TOOLS]\n"
                + json.dumps(tool_specs, ensure_ascii=False)
                + f"\n[TOOL_INSTRUCTIONS]\n{extra_rule}"
            )

    return "\n\n".join(sections), has_images, schema_obj, forced_name


def _has_complex_schema_features(node: Any) -> bool:
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("$ref", "$defs", "definitions", "anyOf", "oneOf", "allOf", "not"):
                return True
            if k == "type" and isinstance(v, list):
                return True
            if _has_complex_schema_features(v):
                return True
    elif isinstance(node, list):
        return any(_has_complex_schema_features(item) for item in node)
    return False


def _strip_unsupported_schema_meta(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            k: _strip_unsupported_schema_meta(v)
            for k, v in node.items()
            if k not in ("$schema", "title", "default", "examples")
        }
    if isinstance(node, list):
        return [_strip_unsupported_schema_meta(item) for item in node]
    return copy.deepcopy(node)


def _parse_json_object(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return {}
        try:
            parsed = json.loads(s)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            try:
                parsed = lenient_json(s)
                return parsed if isinstance(parsed, dict) else {}
            except ValueError:
                return {}
    return {}


def _extract_usage(data: dict[str, Any] | None) -> Usage:
    if not isinstance(data, dict):
        return Usage()
    u = data.get("usage")
    if not isinstance(u, dict):
        return Usage()
    return Usage(
        input_tokens=int(u.get("input_tokens") or u.get("inputTokens") or 0),
        output_tokens=int(u.get("output_tokens") or u.get("outputTokens") or 0),
        cache_read_input_tokens=int(u.get("cache_read_input_tokens") or 0),
        cache_creation_input_tokens=int(u.get("cache_creation_input_tokens") or 0),
    )


_AGY_FAIL_STATUSES = frozenset({"ERROR", "INVALID", "CANCELED", "INTERRUPTED"})


def _check_envelope_error(envelope: dict[str, Any], backend: str) -> None:
    if not isinstance(envelope, dict) or not envelope:
        return
    status = str(envelope.get("status") or "").strip().upper()
    if (
        envelope.get("is_error") is True
        or status in _AGY_FAIL_STATUSES
        or (envelope.get("error") and not envelope.get("result") and not envelope.get("response") and not envelope.get("structured_output"))
    ):
        err_obj = envelope.get("error")
        if isinstance(err_obj, dict):
            err_msg = str(err_obj.get("message") or err_obj.get("error") or err_obj)
        else:
            err_msg = str(err_obj or "")
        err_text = str(err_msg or envelope.get("result") or envelope.get("message") or f"{backend} CLI returned an error.")
        raise _make_cli_failure(backend, err_text)


def _combine_cli_error(stdout: str, stderr: str, rc: int) -> str:
    """Prefer structured CLI errors in stdout over non-fatal stderr warnings/notices."""
    raw_out = (stdout or "").strip()
    raw_err = (stderr or "").strip()
    if raw_out:
        objs: list[dict[str, Any]] = []
        single = _parse_json_object(raw_out)
        if single:
            objs.append(single)
        else:
            for ln in raw_out.splitlines():
                cand = _parse_json_object(ln)
                if cand:
                    objs.append(cand)
        for obj in reversed(objs):
            ev_kind = str(obj.get("event") or obj.get("type") or "").lower()
            st = str(obj.get("status") or "").strip().upper()
            if obj.get("is_error") is True or st in _AGY_FAIL_STATUSES or ev_kind == "error" or obj.get("error"):
                err_obj = obj.get("error")
                if isinstance(err_obj, dict):
                    msg = str(err_obj.get("message") or err_obj.get("error") or err_obj)
                else:
                    msg = str(err_obj or "")
                res_obj = obj.get("result")
                if isinstance(res_obj, dict):
                    res_msg = str(res_obj.get("error") or res_obj.get("message") or res_obj.get("response") or "")
                else:
                    res_msg = str(res_obj or "")
                chosen = (msg or res_msg or str(obj.get("message") or "")).strip()
                if chosen:
                    return chosen
    return (raw_err or raw_out or f"Exited with status {rc}").strip()


def _use_stdin_prompt(prompt: str) -> bool:
    return len(prompt or "") >= CLI_STDIN_THRESHOLD or sys.platform == "win32"


def _parse_agy_stream_output(stdout: str) -> str:
    """Collapse ``agy --output-format stream-json`` NDJSON into one envelope JSON string and raise on stream errors."""
    raw = (stdout or "").strip()
    if not raw:
        return stdout
    events: list[dict[str, Any]] = []
    for line in raw.splitlines():
        cand = _parse_json_object(line)
        if cand:
            events.append(cand)
    if not events:
        return stdout

    last_result: dict[str, Any] | None = None
    delta_parts: list[str] = []
    for ev in events:
        ev_kind = str(ev.get("event") or ev.get("type") or "").lower()
        status = str(ev.get("status") or "").strip().upper()
        if ev_kind == "error" or ev.get("is_error") is True or status in _AGY_FAIL_STATUSES:
            _check_envelope_error({**ev, "is_error": True}, "antigravity")
        if ev_kind == "step_update":
            su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else ev
            chunk = str(su.get("text_delta") or ev.get("text_delta") or "")
            if chunk:
                delta_parts.append(chunk)
        elif ev_kind == "result":
            res = ev.get("result")
            if isinstance(res, dict):
                merged = {**ev, **res}
                if "usage" not in merged and isinstance(ev.get("usage"), dict):
                    merged["usage"] = ev["usage"]
                _check_envelope_error(merged, "antigravity")
                last_result = merged
            else:
                _check_envelope_error(ev, "antigravity")
                last_result = ev
        else:
            _check_envelope_error(ev, "antigravity")
            last_result = ev

    if last_result is None:
        last_result = events[-1]
    if delta_parts and not any(last_result.get(k) for k in ("structured_output", "response", "result", "text")):
        last_result = {**last_result, "response": "".join(delta_parts)}
    return json.dumps(last_result, ensure_ascii=False)


def _parse_structured_envelope(stdout: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(envelope_dict, structured_payload_dict)`` from CLI ``--output-format json``."""
    envelope = _parse_json_object(stdout)
    if not envelope and stdout.strip():
        for line in reversed(stdout.strip().splitlines()):
            cand = _parse_json_object(line)
            if cand:
                envelope = cand
                break

    if isinstance(envelope.get("structured_output"), dict):
        return envelope, envelope["structured_output"]

    for key in ("result", "response", "text"):
        val = envelope.get(key)
        if isinstance(val, dict):
            return envelope, val
        if isinstance(val, str) and val.strip():
            parsed = _parse_json_object(val)
            if parsed:
                return envelope, parsed

    return envelope, envelope


def _build_tool_message(
    *,
    stdout: str,
    model: str,
    forced_name: str | None,
    backend: str = "cli",
) -> Message:
    envelope, structured = _parse_structured_envelope(stdout)
    _check_envelope_error(envelope, backend)

    usage = _extract_usage(envelope)
    blocks: list[Any] = []

    if forced_name:
        if "tool_input" in structured:
            raw_inp = structured["tool_input"]
            parsed_inp = _parse_json_object(raw_inp) if not isinstance(raw_inp, dict) else raw_inp
        elif "arguments_json" in structured:
            parsed_inp = _parse_json_object(structured["arguments_json"])
        else:
            parsed_inp = structured if isinstance(structured, dict) else {}
        blocks.append(
            ToolUseBlock(
                type="tool_use",
                id=f"toolu_{uuid.uuid4().hex[:20]}",
                name=forced_name,
                input=parsed_inp,
            )
        )
        return Message(content=blocks, stop_reason="tool_use", usage=usage, model=model)

    reply = str(structured.get("reply") or "")
    if reply:
        blocks.append(TextBlock(type="text", text=reply))

    raw_calls = structured.get("tool_calls")
    if isinstance(raw_calls, list):
        for item in raw_calls:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            if "arguments_json" in item:
                args = _parse_json_object(item.get("arguments_json"))
            elif "arguments" in item:
                args = _parse_json_object(item.get("arguments"))
            elif "input" in item:
                args = _parse_json_object(item.get("input"))
            else:
                args = {}
            blocks.append(
                ToolUseBlock(
                    type="tool_use",
                    id=f"toolu_{uuid.uuid4().hex[:20]}",
                    name=name,
                    input=args,
                )
            )

    if not blocks:
        fallback = str(envelope.get("result") or envelope.get("response") or "").strip()
        if fallback:
            blocks.append(TextBlock(type="text", text=fallback))

    has_tool = any(getattr(b, "type", "") == "tool_use" for b in blocks)
    return Message(
        content=blocks,
        stop_reason="tool_use" if has_tool else "end_turn",
        usage=usage,
        model=model,
    )


def _build_text_message(stdout: str, model: str, *, backend: str = "cli") -> Message:
    envelope = _parse_json_object(stdout)
    if not envelope and stdout.strip():
        for line in reversed(stdout.strip().splitlines()):
            cand = _parse_json_object(line)
            if cand:
                envelope = cand
                break
    _check_envelope_error(envelope, backend)

    text = ""
    for key in ("result", "response", "text"):
        val = envelope.get(key)
        if isinstance(val, str):
            text = val
            break
    if not text and not envelope and stdout.strip():
        text = stdout.strip()

    blocks = [TextBlock(type="text", text=text)] if text else []
    return Message(content=blocks, stop_reason="end_turn", usage=_extract_usage(envelope), model=model)


class CliProviderClient:
    """Anthropic-shaped client executing requests via official ``claude`` or ``agy`` CLI."""

    service = "Official CLI Provider"
    supports_images = True
    max_output_tokens = 4096

    def __init__(
        self,
        backend: str,
        model: str = "",
        binary_source: Callable[[], str] | None = None,
    ):
        if backend not in ("claude", "antigravity"):
            raise ValueError(f"Unsupported CLI backend: {backend!r}")
        self.backend = backend
        self.provider = "claude_cli" if backend == "claude" else "antigravity_cli"
        self.service = "Claude (Browser Sign-In)" if backend == "claude" else "Google Gemini (Browser Sign-In)"
        self.model = model or (DEFAULT_CLAUDE_MODEL if backend == "claude" else DEFAULT_AGY_MODEL)
        self._binary_source = binary_source
        self.completed_responses = 0
        self.last_completed_tool_count = 0
        self.messages = CliMessages(self)

    def accepts_images(self, model: str = "") -> bool:
        return True

    def with_options(self, **kwargs: Any) -> CliProviderClient:
        return self

    def _binary(self) -> str:
        if self._binary_source is not None:
            b = str(self._binary_source() or "").strip()
        elif self.backend == "claude":
            b = cli_auth_bridge.find_claude_binary()
        else:
            b = cli_auth_bridge.find_agy_binary()
        if not b:
            cli_name = "claude" if self.backend == "claude" else "agy"
            raise _make_cli_failure(
                self.backend,
                f"Official {cli_name} CLI is not installed. Sign in again under Settings → Account & AI.",
                status_code=401,
            )
        return b

    def _target_model(self, wanted: str | None) -> str:
        raw = str(wanted or self.model or "").strip()
        return _map_model(self.backend, raw)

    def _build_args(
        self,
        *,
        cli_bin: str,
        prompt: str,
        target_model: str,
        output_format: str,
        stream_partial: bool,
        tmp_dir: Path,
        has_images: bool,
        schema_obj: dict[str, Any] | None,
        use_stdin: bool = False,
        minimal_flags: bool = False,
    ) -> list[str]:
        if self.backend == "antigravity":
            if use_stdin:
                args = [cli_bin, "--input-format", "stream-json", "--output-format", "stream-json"]
            else:
                args = [cli_bin, "-p", prompt, "--output-format", output_format]
            if not minimal_flags:
                args.append("--disable-slash-commands")
        else:
            if use_stdin:
                args = [cli_bin, "-p", "--output-format", output_format]
            else:
                args = [cli_bin, "-p", prompt, "--output-format", output_format]
            if stream_partial:
                args.extend(["--verbose", "--include-partial-messages"])
            if not minimal_flags:
                disallowed = "Bash,Edit,Write,MultiEdit,Glob,Grep,WebFetch,WebSearch,NotebookEdit,Agent,mcp__*"
                if not has_images:
                    disallowed += ",Read"
                args.extend([
                    "--no-session-persistence",
                    "--disable-slash-commands",
                    "--disallowedTools",
                    disallowed,
                ])
        if target_model:
            args.extend(["--model", target_model])
        if schema_obj is not None:
            schema_json = json.dumps(schema_obj, separators=(",", ":"))
            if self.backend == "antigravity" and (len(schema_json) > 1500 or sys.platform == "win32"):
                schema_path = tmp_dir / "schema.json"
                schema_path.write_text(schema_json, encoding="utf-8")
                args.extend(["--json-schema", str(schema_path)])
            else:
                args.extend(["--json-schema", schema_json])
        if has_images:
            args.extend(["--add-dir", str(tmp_dir)])
            if self.backend == "claude":
                args.extend(["--allowedTools", "Read"])
        return args

    def _stdin_payload(self, prompt: str, *, use_stdin: bool) -> str | None:
        if not use_stdin:
            return None
        if self.backend == "antigravity":
            return json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
        return prompt


class CliMessages:
    def __init__(self, client: CliProviderClient):
        self.client = client

    def count_tokens(self, **kwargs: Any) -> SimpleNamespace:
        payload_size = len(json.dumps(kwargs.get("messages") or [], ensure_ascii=False, default=str).encode("utf-8"))
        approx_tokens = max(1, payload_size // 4)
        return SimpleNamespace(input_tokens=approx_tokens, estimate_method="byte_heuristic")

    def create(self, **kwargs: Any) -> Message:
        cli_bin = self.client._binary()
        raw_requested = str(kwargs.get("model") or self.client.model or "").strip()
        initial_model = self.client._target_model(kwargs.get("model"))
        with _RESOLVED_MODELS_LOCK:
            cached = _RESOLVED_CLI_MODELS.get((cli_bin, raw_requested))
        if cached is not None:
            initial_model = cached
        tmp_dir = Path(tempfile.mkdtemp(prefix="otp-cli-llm-"))
        try:
            try:
                os.chmod(tmp_dir, 0o700)
            except OSError:
                pass
            prompt, has_images, schema_obj, forced_name = _build_prompt_and_media(
                system=kwargs.get("system"),
                messages=kwargs.get("messages") or [],
                tmp_dir=tmp_dir,
                tools=kwargs.get("tools") or None,
                tool_choice=kwargs.get("tool_choice"),
            )
            tried: set[str] = set()
            queue: list[str] = [initial_model]
            used_model = initial_model
            proc: subprocess.CompletedProcess[str] | None = None
            last_detail = ""
            use_stdin = _use_stdin_prompt(prompt)
            minimal_flags = False
            used_stdin = use_stdin

            while queue:
                candidate = queue.pop(0)
                if candidate in tried:
                    continue
                tried.add(candidate)
                used_model = candidate

                cur_stdin = use_stdin
                cur_minimal = minimal_flags
                retried_flags = False
                while True:
                    cmd = self.client._build_args(
                        cli_bin=cli_bin,
                        prompt=prompt,
                        target_model=candidate,
                        output_format="json",
                        stream_partial=False,
                        tmp_dir=tmp_dir,
                        has_images=has_images,
                        schema_obj=schema_obj,
                        use_stdin=cur_stdin,
                        minimal_flags=cur_minimal,
                    )
                    stdin_data = self.client._stdin_payload(prompt, use_stdin=cur_stdin)
                    try:
                        run_kwargs: dict[str, Any] = {
                            "capture_output": True,
                            "text": True,
                            "timeout": CLI_TIMEOUT_S,
                            "cwd": str(tmp_dir),
                            "env": _cli_env(self.client.backend),
                            **_subprocess_kwargs(),
                        }
                        if stdin_data is not None:
                            run_kwargs["input"] = stdin_data
                        else:
                            run_kwargs["stdin"] = subprocess.DEVNULL
                        proc = subprocess.run(cmd, **run_kwargs)
                    except (OSError, subprocess.TimeoutExpired) as exc:
                        raise _make_cli_failure(self.client.backend, f"{self.client.backend} CLI execution failed: {exc}") from exc

                    if proc.returncode == 0:
                        used_stdin = cur_stdin
                        minimal_flags = cur_minimal
                        use_stdin = cur_stdin
                        break

                    last_detail = _combine_cli_error(proc.stdout or "", proc.stderr or "", proc.returncode)
                    if not retried_flags and _is_unknown_flag_error(last_detail):
                        retried_flags = True
                        cur_minimal = True
                        if self.client.backend == "antigravity" and cur_stdin and len(prompt) <= 24000:
                            cur_stdin = False
                        continue
                    break

                if proc is not None and proc.returncode == 0:
                    if candidate != initial_model or cached is not None:
                        with _RESOLVED_MODELS_LOCK:
                            _RESOLVED_CLI_MODELS[(cli_bin, raw_requested)] = candidate
                    break

                if _is_invalid_model_error(last_detail) and len(tried) < 3:
                    for fb in _retry_model_candidates(candidate, last_detail, raw_requested, tried):
                        if fb not in queue and fb not in tried:
                            queue.append(fb)
                    if queue:
                        continue
                raise _make_cli_failure(self.client.backend, last_detail)

            if proc is None or proc.returncode != 0:
                raise _make_cli_failure(self.client.backend, last_detail or "CLI execution failed.")

            stdout_text = proc.stdout or ""
            if self.client.backend == "antigravity" and used_stdin:
                stdout_text = _parse_agy_stream_output(stdout_text)

            if schema_obj is not None:
                msg = _build_tool_message(
                    stdout=stdout_text,
                    model=used_model or self.client.model,
                    forced_name=forced_name,
                    backend=self.client.backend,
                )
            else:
                msg = _build_text_message(
                    stdout=stdout_text,
                    model=used_model or self.client.model,
                    backend=self.client.backend,
                )

            self.client.completed_responses += 1
            self.client.last_completed_tool_count = sum(
                1 for b in msg.content if getattr(b, "type", "") == "tool_use"
            )
            return msg
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def stream(self, **kwargs: Any) -> _CliStream:
        return _CliStream(self.client, kwargs)


class _CliStream:
    """Context-managed stream exposing ``.text_stream``, ``.get_final_message()``, and ``.current_message_snapshot``."""

    def __init__(self, client: CliProviderClient, kwargs: dict[str, Any]):
        self.client = client
        self.SERVICE = client.service
        self.kwargs = kwargs
        self._raw_requested = str(kwargs.get("model") or client.model or "").strip()
        self.target_model = client._target_model(kwargs.get("model"))
        self._cli_bin: str = ""
        self._prompt: str = ""
        self._has_images: bool = False
        self._use_stdin: bool = False
        self._minimal_flags: bool = False
        self._tmp_dir: Path | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._stderr_lines: list[str] = []
        self._stderr_thread: threading.Thread | None = None
        self._stdin_thread: threading.Thread | None = None
        self._consumed = False
        self._completed = False
        self._prose: list[str] = []
        self._usage = Usage()
        self._final_msg: Message | None = None
        self._schema_obj: dict[str, Any] | None = None
        self._forced_name: str | None = None

    def _close_proc(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
                    try:
                        self._proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        self._proc.kill()
                        self._proc.wait(timeout=2.0)
            except OSError:
                pass
            self._proc = None
        if self._stdin_thread is not None:
            try:
                self._stdin_thread.join(timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
            self._stdin_thread = None
        if self._stderr_thread is not None:
            try:
                self._stderr_thread.join(timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
            self._stderr_thread = None

    @staticmethod
    def _write_stdin(pipe: Any, payload: str) -> None:
        try:
            pipe.write(payload)
            pipe.flush()
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                pipe.close()
            except Exception:  # noqa: BLE001
                pass

    def _spawn_proc(
        self,
        model_name: str,
        *,
        use_stdin: bool | None = None,
        minimal_flags: bool | None = None,
    ) -> None:
        assert self._tmp_dir is not None
        self._close_proc()
        self._stderr_lines = []
        self.target_model = model_name
        if use_stdin is not None:
            self._use_stdin = use_stdin
        if minimal_flags is not None:
            self._minimal_flags = minimal_flags
        if self._schema_obj is not None:
            cmd = self.client._build_args(
                cli_bin=self._cli_bin,
                prompt=self._prompt,
                target_model=model_name,
                output_format="json",
                stream_partial=False,
                tmp_dir=self._tmp_dir,
                has_images=self._has_images,
                schema_obj=self._schema_obj,
                use_stdin=self._use_stdin,
                minimal_flags=self._minimal_flags,
            )
        else:
            cmd = self.client._build_args(
                cli_bin=self._cli_bin,
                prompt=self._prompt,
                target_model=model_name,
                output_format="stream-json",
                stream_partial=True,
                tmp_dir=self._tmp_dir,
                has_images=self._has_images,
                schema_obj=None,
                use_stdin=self._use_stdin,
                minimal_flags=self._minimal_flags,
            )

        stdin_data = self.client._stdin_payload(self._prompt, use_stdin=self._use_stdin)
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=str(self._tmp_dir),
            env=_cli_env(self.client.backend),
            **_subprocess_kwargs(),
        )
        if stdin_data is not None and self._proc.stdin is not None:
            self._stdin_thread = threading.Thread(
                target=self._write_stdin,
                args=(self._proc.stdin, stdin_data),
                daemon=True,
            )
            self._stdin_thread.start()
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            daemon=True,
        )
        self._stderr_thread.start()

    def __enter__(self) -> _CliStream:
        cli_bin = self.client._binary()
        self._cli_bin = cli_bin
        with _RESOLVED_MODELS_LOCK:
            cached = _RESOLVED_CLI_MODELS.get((cli_bin, self._raw_requested))
        if cached is not None:
            self.target_model = cached
        tmp_dir = Path(tempfile.mkdtemp(prefix="otp-cli-llm-"))
        self._tmp_dir = tmp_dir
        try:
            try:
                os.chmod(tmp_dir, 0o700)
            except OSError:
                pass
            tools = self.kwargs.get("tools") or None
            prompt, has_images, schema_obj, forced_name = _build_prompt_and_media(
                system=self.kwargs.get("system"),
                messages=self.kwargs.get("messages") or [],
                tmp_dir=tmp_dir,
                tools=tools,
                tool_choice=self.kwargs.get("tool_choice"),
            )
            self._prompt = prompt
            self._has_images = has_images
            self._schema_obj = schema_obj
            self._forced_name = forced_name
            self._use_stdin = _use_stdin_prompt(prompt)
            self._minimal_flags = False
            self._spawn_proc(self.target_model)
            return self
        except Exception:
            self._cleanup()
            raise

    def _drain_stderr(self) -> None:
        if self._proc is None or self._proc.stderr is None:
            return
        try:
            for line in self._proc.stderr:
                self._stderr_lines.append(line)
        except Exception:  # noqa: BLE001
            pass

    def _cleanup(self) -> None:
        self._close_proc()
        if self._tmp_dir is not None:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self._tmp_dir = None

    def __exit__(self, exc_type, exc, tb) -> None:
        self._cleanup()

    @property
    def text_stream(self):
        if self._consumed:
            return
        self._consumed = True
        if self._proc is None or self._proc.stdout is None:
            return

        initial_model = self.target_model
        tried: set[str] = {initial_model}
        queue: list[str] = []
        retried_flags = False

        if self._schema_obj is not None:
            while True:
                assert self._proc is not None and self._proc.stdout is not None
                raw_stdout = self._proc.stdout.read()
                rc = self._proc.wait(timeout=CLI_TIMEOUT_S)
                if self._stdin_thread is not None:
                    self._stdin_thread.join(timeout=2.0)
                if self._stderr_thread is not None:
                    self._stderr_thread.join(timeout=2.0)
                if rc == 0:
                    if self.target_model != initial_model:
                        with _RESOLVED_MODELS_LOCK:
                            _RESOLVED_CLI_MODELS[(self._cli_bin, self._raw_requested)] = self.target_model
                    break
                detail = _combine_cli_error(raw_stdout, "".join(self._stderr_lines), rc)
                if not retried_flags and _is_unknown_flag_error(detail):
                    retried_flags = True
                    nxt_stdin = False if (self.client.backend == "antigravity" and self._use_stdin and len(self._prompt) <= 24000) else self._use_stdin
                    self._spawn_proc(self.target_model, use_stdin=nxt_stdin, minimal_flags=True)
                    continue
                if _is_invalid_model_error(detail) and len(tried) < 3:
                    for fb in _retry_model_candidates(self.target_model, detail, self._raw_requested, tried):
                        if fb not in queue and fb not in tried:
                            queue.append(fb)
                    if queue:
                        nxt = queue.pop(0)
                        tried.add(nxt)
                        self._spawn_proc(nxt)
                        continue
                raise _make_cli_failure(self.client.backend, detail)

            stdout_text = raw_stdout
            if self.client.backend == "antigravity" and self._use_stdin:
                stdout_text = _parse_agy_stream_output(stdout_text)

            msg = _build_tool_message(
                stdout=stdout_text,
                model=self.target_model or self.client.model,
                forced_name=self._forced_name,
                backend=self.client.backend,
            )
            self._final_msg = msg
            for blk in msg.content:
                if getattr(blk, "type", "") == "text" and getattr(blk, "text", ""):
                    self._prose.append(blk.text)
                    yield blk.text
            return

        while True:
            assert self._proc is not None and self._proc.stdout is not None
            emitted_any = False
            fallback_text = ""
            raw_non_json: list[str] = []
            stream_err_detail: str | None = None

            for raw_line in self._proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    raw_non_json.append(line)
                    continue
                if not isinstance(ev, dict):
                    continue

                if self.client.backend == "claude":
                    ev_type = ev.get("type")
                    if ev_type == "stream_event":
                        inner = ev.get("event") if isinstance(ev.get("event"), dict) else ev
                        delta = inner.get("delta") if isinstance(inner.get("delta"), dict) else {}
                        if delta.get("type") == "text_delta":
                            chunk = str(delta.get("text") or "")
                            if chunk:
                                emitted_any = True
                                self._prose.append(chunk)
                                yield chunk
                    elif ev_type == "assistant":
                        msg_obj = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                        content = msg_obj.get("content") if isinstance(msg_obj.get("content"), list) else []
                        parts = [str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
                        if parts:
                            fallback_text = "".join(parts)
                    elif ev_type == "result":
                        if ev.get("is_error") is True:
                            stream_err_detail = str(ev.get("result") or ev.get("error") or "Claude CLI error.")
                            break
                        self._usage = _extract_usage(ev)
                        res_text = ev.get("result")
                        if isinstance(res_text, str) and res_text and not emitted_any:
                            fallback_text = res_text
                    elif ev_type == "error":
                        stream_err_detail = str(ev.get("error") or ev.get("message") or "Claude CLI error.")
                        break
                else:
                    ev_kind = ev.get("event") or ev.get("type")
                    if ev_kind == "step_update":
                        su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else ev
                        chunk = str(su.get("text_delta") or ev.get("text_delta") or "")
                        if chunk:
                            emitted_any = True
                            self._prose.append(chunk)
                            yield chunk
                    elif ev_kind == "result":
                        res = ev.get("result") if isinstance(ev.get("result"), dict) else ev
                        res_status = str(ev.get("status") or (res.get("status") if isinstance(res, dict) else "") or "").strip().upper()
                        res_err = (res.get("error") if isinstance(res, dict) else None) or ev.get("error")
                        if res_status in _AGY_FAIL_STATUSES or res_err or ev.get("is_error") is True:
                            err_msg = res_err.get("message") if isinstance(res_err, dict) else res_err
                            stream_err_detail = str(err_msg or ev.get("message") or f"Antigravity CLI returned status {res_status or 'ERROR'}.")
                            break
                        self._usage = _extract_usage(res if isinstance(res, dict) else ev)
                        resp_text = (res.get("response") if isinstance(res, dict) else "") or ev.get("response") or ""
                        if isinstance(resp_text, str) and resp_text and not emitted_any:
                            fallback_text = resp_text
                    elif ev_kind == "error":
                        stream_err_detail = str(ev.get("message") or ev.get("error") or "Antigravity CLI error.")
                        break

            rc = self._proc.wait(timeout=CLI_TIMEOUT_S)
            if self._stdin_thread is not None:
                self._stdin_thread.join(timeout=2.0)
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=2.0)

            if stream_err_detail is not None or rc != 0:
                detail = (
                    stream_err_detail
                    or _combine_cli_error("\n".join(raw_non_json), "".join(self._stderr_lines), rc)
                ).strip()
                if not emitted_any and not retried_flags and _is_unknown_flag_error(detail):
                    retried_flags = True
                    nxt_stdin = False if (self.client.backend == "antigravity" and self._use_stdin and len(self._prompt) <= 24000) else self._use_stdin
                    self._spawn_proc(self.target_model, use_stdin=nxt_stdin, minimal_flags=True)
                    continue
                if not emitted_any and _is_invalid_model_error(detail) and len(tried) < 3:
                    for fb in _retry_model_candidates(self.target_model, detail, self._raw_requested, tried):
                        if fb not in queue and fb not in tried:
                            queue.append(fb)
                    if queue:
                        nxt = queue.pop(0)
                        tried.add(nxt)
                        self._spawn_proc(nxt)
                        continue
                raise _make_cli_failure(self.client.backend, detail)

            if self.target_model != initial_model:
                with _RESOLVED_MODELS_LOCK:
                    _RESOLVED_CLI_MODELS[(self._cli_bin, self._raw_requested)] = self.target_model

            if not emitted_any and fallback_text:
                self._prose.append(fallback_text)
                yield fallback_text
            break

    @property
    def current_message_snapshot(self) -> Message:
        text = "".join(self._prose)
        return Message(
            content=[TextBlock(type="text", text=text)] if text else [],
            stop_reason="cancelled",
            usage=self._usage,
            model=self.target_model or self.client.model,
        )

    def get_final_message(self) -> Message:
        if not self._consumed:
            for _ in self.text_stream:
                pass

        if self._final_msg is not None:
            msg = self._final_msg
        else:
            full_text = "".join(self._prose)
            blocks = [TextBlock(type="text", text=full_text)] if full_text else []
            msg = Message(
                content=blocks,
                stop_reason="end_turn",
                usage=self._usage,
                model=self.target_model or self.client.model,
            )

        if not self._completed:
            self._completed = True
            self.client.completed_responses += 1
            self.client.last_completed_tool_count = sum(
                1 for b in msg.content if getattr(b, "type", "") == "tool_use"
            )
        return msg
