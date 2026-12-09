"""Google Cloud Vertex AI provider adapter for both Google Gemini and Anthropic Claude models.

Speaks directly to official Vertex AI REST endpoints using Google OAuth 2.0 bearer tokens:
- Gemini: ``/v1/projects/{project}/locations/{location}/publishers/google/models/{model}:generateContent``
  and ``:streamGenerateContent?alt=sse``
- Claude on Vertex AI: ``/v1/projects/{project}/locations/{location}/publishers/anthropic/models/{model}:rawPredict``
  and ``:streamRawPredict``

Exposes the Anthropic-shaped ``client.messages.create(...)`` / ``client.messages.stream(...)`` /
``client.messages.count_tokens(...)`` surface expected by ``agent_core/loop.py``, ``claude.create_message``,
and ``llm.complete``.
"""
from __future__ import annotations

from collections import OrderedDict
import copy
from dataclasses import dataclass, field
import json
import logging
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable
import uuid

import httpx

from agent_runtime.cerebras_provider import (
    ModelProtocolError,
    ProviderFailure,
    UnsupportedCapability,
    _field,
)

log = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_LOCATION = "global"
DEFAULT_MAX_TOKENS = 4096
MAX_RESPONSE_BYTES = 8_000_000
RETRY_STATUSES = (429, 502, 503, 504)
RETRY_WAITS = (0.25, 0.75, 1.5)

_KNOWN_VERTEX_MODELS = {
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.1-pro-preview",
    "claude-sonnet-4-5@20250929",
    "claude-opus-4-5@20251101",
    "claude-haiku-4-5@20251001",
    "claude-3-7-sonnet@20250219",
}

_STATE_LOCK = threading.Lock()
_MAX_LRU = 2048
_THOUGHT_SIGNATURES: OrderedDict[str, str] = OrderedDict()
_TOOL_NAMES: OrderedDict[str, str] = OrderedDict()


def _lru_set(store: OrderedDict[str, str], key: str, value: str) -> None:
    if not key or not value:
        return
    with _STATE_LOCK:
        store[key] = value
        store.move_to_end(key)
        while len(store) > _MAX_LRU:
            store.popitem(last=False)


def _lru_get(store: OrderedDict[str, str], key: str) -> str:
    if not key:
        return ""
    with _STATE_LOCK:
        val = store.get(key, "")
        if val:
            store.move_to_end(key)
        return val


@dataclass
class TextBlock:
    type: str = "text"
    text: str = ""


@dataclass
class ToolUseBlock:
    type: str = "tool_use"
    id: str = ""
    name: str = ""
    input: dict[str, Any] = field(default_factory=dict)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass
class Message:
    content: list[Any] = field(default_factory=list)
    stop_reason: str = "end_turn"
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    id: str = ""
    role: str = "assistant"


def _make_failure(
    message: str,
    *,
    status_code: int | None = None,
    category: str = "provider_failure",
    code: str = "",
) -> ProviderFailure:
    err = ProviderFailure(message, status_code=status_code, category=category)
    err.code = code
    return err


def _is_vertex_model(model_id: str) -> bool:
    m = str(model_id or "").strip()
    if not m:
        return False
    if m in _KNOWN_VERTEX_MODELS:
        return True
    if m.startswith("gemini-"):
        return True
    if m.startswith("claude-") and "@" in m:
        return True
    return False


def _is_claude_model(model_id: str) -> bool:
    return str(model_id or "").strip().startswith("claude-")


def _vertex_host(location: str) -> str:
    loc = (location or DEFAULT_LOCATION).strip() or DEFAULT_LOCATION
    if loc == "global":
        return "https://aiplatform.googleapis.com"
    return f"https://{loc}-aiplatform.googleapis.com"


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


def _block_to_dict(block: Any) -> Any:
    if isinstance(block, dict):
        return copy.deepcopy(block)
    kind = _field(block, "type")
    if kind == "text":
        return {"type": "text", "text": str(_field(block, "text", "") or "")}
    if kind == "tool_use":
        inp = _field(block, "input")
        return {
            "type": "tool_use",
            "id": str(_field(block, "id", "") or ""),
            "name": str(_field(block, "name", "") or ""),
            "input": copy.deepcopy(inp) if isinstance(inp, dict) else {},
        }
    return copy.deepcopy(block)


def _clean_anthropic_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for msg in messages or []:
        role = msg.get("role", "user")
        content = msg.get("content")
        if isinstance(content, list):
            clean_blocks = [_block_to_dict(b) for b in content]
            out.append({"role": role, "content": clean_blocks})
        else:
            out.append({"role": role, "content": content if content is not None else ""})
    return out


def _clean_anthropic_system(system: Any) -> Any:
    if isinstance(system, list):
        return [_block_to_dict(b) for b in system]
    return system


def _sanitize_gemini_schema(schema: Any) -> dict[str, Any]:
    """Convert a JSON Schema (Anthropic tool input_schema) to Vertex AI Gemini FunctionDeclaration schema."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}

    defs: dict[str, Any] = {}
    for defs_key in ("$defs", "definitions"):
        raw_defs = schema.get(defs_key)
        if isinstance(raw_defs, dict):
            defs.update(raw_defs)

    strip_keys = {
        "$schema",
        "additionalProperties",
        "$defs",
        "definitions",
        "$id",
        "$ref",
        "$comment",
        "default",
        "examples",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "title",
    }

    def _resolve_ref(ref: str) -> dict[str, Any] | None:
        for prefix in ("#/$defs/", "#/definitions/"):
            if ref.startswith(prefix):
                target = defs.get(ref[len(prefix):])
                if isinstance(target, dict):
                    return target
        return None

    def _infer_type(val: Any) -> str:
        if isinstance(val, bool):
            return "boolean"
        if isinstance(val, int):
            return "integer"
        if isinstance(val, float):
            return "number"
        if isinstance(val, list):
            return "array"
        if isinstance(val, dict):
            return "object"
        return "string"

    def _walk(node: Any, seen_refs: frozenset[str]) -> dict[str, Any]:
        if not isinstance(node, dict):
            return {"type": "string"}

        ref = node.get("$ref")
        if isinstance(ref, str):
            if ref in seen_refs:
                return {"type": "object"}
            resolved = _resolve_ref(ref)
            if resolved is not None:
                merged = {k: v for k, v in node.items() if k != "$ref"}
                base = copy.deepcopy(resolved)
                base.update(merged)
                return _walk(base, seen_refs | {ref})

        # Handle allOf by merging object branches
        if isinstance(node.get("allOf"), list) and node["allOf"]:
            merged_node: dict[str, Any] = {k: v for k, v in node.items() if k != "allOf"}
            merged_props: dict[str, Any] = dict(merged_node.get("properties") or {})
            merged_req: list[str] = list(merged_node.get("required") or [])
            for sub in node["allOf"]:
                if isinstance(sub, dict):
                    s_clean = _walk(sub, seen_refs)
                    if isinstance(s_clean.get("properties"), dict):
                        merged_props.update(s_clean["properties"])
                    if isinstance(s_clean.get("required"), list):
                        for r in s_clean["required"]:
                            if r not in merged_req:
                                merged_req.append(r)
                    for k, v in s_clean.items():
                        if k not in ("properties", "required") and k not in merged_node:
                            merged_node[k] = v
            if merged_props:
                merged_node["type"] = "object"
                merged_node["properties"] = merged_props
            if merged_req:
                merged_node["required"] = merged_req
            node = merged_node

        out: dict[str, Any] = {}
        has_null = False

        for key, val in node.items():
            if key in strip_keys:
                continue
            if key == "const":
                out["enum"] = [val]
                if "type" not in node:
                    out["type"] = _infer_type(val)
                continue
            if key == "type":
                if isinstance(val, list):
                    non_null = [t for t in val if t != "null"]
                    has_null = has_null or ("null" in val)
                    if len(non_null) == 1:
                        out["type"] = non_null[0]
                    elif len(non_null) > 1:
                        out["anyOf"] = [{"type": t} for t in non_null]
                    else:
                        out["type"] = "string"
                elif isinstance(val, str):
                    if val == "null":
                        has_null = True
                        out["type"] = "string"
                    else:
                        out["type"] = val
                continue
            if key in ("anyOf", "oneOf") and isinstance(val, list):
                branches: list[dict[str, Any]] = []
                for item in val:
                    if isinstance(item, dict) and item.get("type") == "null":
                        has_null = True
                    else:
                        branches.append(_walk(item, seen_refs))
                if len(branches) == 1:
                    single = branches[0]
                    for sk, sv in single.items():
                        out.setdefault(sk, sv)
                elif branches:
                    out["anyOf"] = branches
                continue
            if key == "properties" and isinstance(val, dict):
                out["properties"] = {
                    str(pk): _walk(pv, seen_refs)
                    for pk, pv in val.items()
                }
                continue
            if key == "items" and isinstance(val, dict):
                out["items"] = _walk(val, seen_refs)
                continue
            if key == "required" and isinstance(val, list):
                cleaned_req = [str(r) for r in val if r]
                if cleaned_req:
                    out["required"] = cleaned_req
                continue
            if key == "enum" and isinstance(val, list):
                out["enum"] = [str(e) if not isinstance(e, str) else e for e in val]
                if "type" not in out and "type" not in node:
                    out["type"] = "string"
                continue
            out[key] = copy.deepcopy(val)

        if has_null:
            out["nullable"] = True

        if "properties" in out and "type" not in out:
            out["type"] = "object"

        if "required" in out:
            props = out.get("properties")
            if isinstance(props, dict) and props:
                filtered = [r for r in out["required"] if r in props]
                if filtered:
                    out["required"] = filtered
                else:
                    out.pop("required", None)
            else:
                out.pop("required", None)

        if out.get("type") == "array" and "items" not in out:
            out["items"] = {"type": "string"}

        if not out:
            return {"type": "string"}

        return out

    cleaned = _walk(schema, frozenset())
    if "properties" in cleaned and "type" not in cleaned:
        cleaned["type"] = "object"
    return cleaned


def _extract_tool_result_parts(content: Any) -> tuple[str, list[dict[str, Any]]]:
    if content is None:
        return "", []
    if isinstance(content, str):
        return content, []
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False), []
    texts: list[str] = []
    media: list[dict[str, Any]] = []
    for block in content:
        if isinstance(block, str):
            texts.append(block)
            continue
        kind = _field(block, "type")
        if kind == "text":
            texts.append(str(_field(block, "text", "") or ""))
        elif kind == "image":
            src = _field(block, "source") or {}
            if _field(src, "type") == "base64" and _field(src, "data"):
                media.append(
                    {
                        "inlineData": {
                            "mimeType": str(_field(src, "media_type") or "image/png"),
                            "data": str(_field(src, "data")),
                        }
                    }
                )
        elif kind == "document":
            src = _field(block, "source") or {}
            if (
                _field(src, "type") == "base64"
                and _field(src, "media_type") == "application/pdf"
                and _field(src, "data")
            ):
                media.append(
                    {
                        "inlineData": {
                            "mimeType": "application/pdf",
                            "data": str(_field(src, "data")),
                        }
                    }
                )
        else:
            texts.append(json.dumps(_block_to_dict(block), ensure_ascii=False))
    return "\n".join(texts), media


def _anthropic_to_gemini_contents(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    contents: list[dict[str, Any]] = []
    seen_names: dict[str, str] = {}

    for msg in messages or []:
        role = msg.get("role")
        if role == "user":
            g_role = "user"
        elif role == "assistant":
            g_role = "model"
        else:
            raise ModelProtocolError(f"Unexpected message role {role!r}; no model request sent")

        raw_content = msg.get("content")
        parts: list[dict[str, Any]] = []

        if isinstance(raw_content, str):
            parts.append({"text": raw_content})
        elif isinstance(raw_content, list):
            for block in raw_content:
                if isinstance(block, str):
                    parts.append({"text": block})
                    continue
                kind = _field(block, "type")
                if kind == "text":
                    parts.append({"text": str(_field(block, "text", "") or "")})
                elif kind == "image":
                    src = _field(block, "source") or {}
                    if _field(src, "type") != "base64" or not _field(src, "data"):
                        raise UnsupportedCapability("Only inline base64 images are supported on Vertex AI.")
                    parts.append(
                        {
                            "inlineData": {
                                "mimeType": str(_field(src, "media_type") or "image/png"),
                                "data": str(_field(src, "data")),
                            }
                        }
                    )
                elif kind == "document":
                    src = _field(block, "source") or {}
                    if (
                        _field(src, "type") != "base64"
                        or _field(src, "media_type") != "application/pdf"
                        or not _field(src, "data")
                    ):
                        raise UnsupportedCapability("Only inline base64 PDF documents are supported on Vertex AI.")
                    parts.append(
                        {
                            "inlineData": {
                                "mimeType": "application/pdf",
                                "data": str(_field(src, "data")),
                            }
                        }
                    )
                elif kind == "tool_use":
                    call_id = str(_field(block, "id") or "")
                    name = str(_field(block, "name") or "")
                    inp = _field(block, "input")
                    if isinstance(inp, str):
                        try:
                            inp = json.loads(inp)
                        except ValueError:
                            inp = {}
                    args = dict(inp) if isinstance(inp, dict) else {}
                    if call_id and name:
                        seen_names[call_id] = name
                        _lru_set(_TOOL_NAMES, call_id, name)
                    part: dict[str, Any] = {"functionCall": {"name": name, "args": args}}
                    sig = _lru_get(_THOUGHT_SIGNATURES, call_id) or str(_field(block, "thought_signature") or "")
                    if sig:
                        part["thoughtSignature"] = sig
                    parts.append(part)
                elif kind == "tool_result":
                    tool_use_id = str(_field(block, "tool_use_id") or "")
                    is_error = bool(_field(block, "is_error", False))
                    fn_name = (
                        seen_names.get(tool_use_id)
                        or _lru_get(_TOOL_NAMES, tool_use_id)
                        or str(_field(block, "name") or "")
                        or "tool"
                    )
                    text_str, media_parts = _extract_tool_result_parts(_field(block, "content"))
                    resp_obj: dict[str, Any] = {"result": text_str}
                    if is_error:
                        resp_obj["is_error"] = True
                    parts.append({"functionResponse": {"name": fn_name, "response": resp_obj}})
                    parts.extend(media_parts)
                elif kind == "thinking" or kind == "reasoning":
                    continue
                else:
                    raise UnsupportedCapability(f"Unsupported content block type {kind!r} for Vertex AI Gemini.")
        elif raw_content is not None:
            parts.append({"text": str(raw_content)})

        if not parts:
            continue

        if contents and contents[-1]["role"] == g_role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": g_role, "parts": parts})

    if not contents:
        contents.append({"role": "user", "parts": [{"text": ""}]})
    return contents


def _build_gemini_payload(kwargs: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contents": _anthropic_to_gemini_contents(kwargs.get("messages") or []),
        "generationConfig": {
            "maxOutputTokens": int(kwargs.get("max_tokens") or DEFAULT_MAX_TOKENS),
        },
    }
    if kwargs.get("temperature") is not None:
        payload["generationConfig"]["temperature"] = float(kwargs["temperature"])

    sys_text = _extract_system_text(kwargs.get("system"))
    if sys_text:
        payload["systemInstruction"] = {"parts": [{"text": sys_text}]}

    tools = kwargs.get("tools") or []
    if tools:
        decls = []
        for t in tools:
            if not isinstance(t, dict) or not t.get("name"):
                continue
            decls.append(
                {
                    "name": str(t["name"]),
                    "description": str(t.get("description") or ""),
                    "parameters": _sanitize_gemini_schema(t.get("input_schema")),
                }
            )
        if decls:
            payload["tools"] = [{"functionDeclarations": decls}]

    choice = kwargs.get("tool_choice")
    if isinstance(choice, dict) and payload.get("tools"):
        kind = choice.get("type")
        if kind == "auto":
            payload["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
        elif kind == "any":
            payload["toolConfig"] = {"functionCallingConfig": {"mode": "ANY"}}
        elif kind == "tool" and choice.get("name"):
            payload["toolConfig"] = {
                "functionCallingConfig": {
                    "mode": "ANY",
                    "allowedFunctionNames": [str(choice["name"])],
                }
            }
        elif kind == "none":
            payload["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}

    return payload


def _build_claude_payload(kwargs: dict[str, Any], *, stream: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "anthropic_version": "vertex-2023-10-16",
        "max_tokens": int(kwargs.get("max_tokens") or DEFAULT_MAX_TOKENS),
        "messages": _clean_anthropic_messages(kwargs.get("messages") or []),
    }
    if stream:
        payload["stream"] = True
    if kwargs.get("system"):
        payload["system"] = _clean_anthropic_system(kwargs["system"])
    if kwargs.get("tools"):
        payload["tools"] = copy.deepcopy(kwargs["tools"])
    if kwargs.get("tool_choice"):
        payload["tool_choice"] = copy.deepcopy(kwargs["tool_choice"])
    if kwargs.get("temperature") is not None:
        payload["temperature"] = float(kwargs["temperature"])
    return payload


def _parse_gemini_response(data: dict[str, Any], model: str) -> Message:
    candidates = data.get("candidates") or []
    blocks: list[Any] = []
    finish_reason = ""
    has_tool = False

    if candidates and isinstance(candidates[0], dict):
        cand = candidates[0]
        finish_reason = str(cand.get("finishReason") or "")
        parts = ((cand.get("content") or {}).get("parts") or [])
        text_buf: list[str] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("thought") is True and "functionCall" not in part:
                continue
            if "functionCall" in part and isinstance(part["functionCall"], dict):
                if text_buf:
                    blocks.append(TextBlock(type="text", text="".join(text_buf)))
                    text_buf.clear()
                fc = part["functionCall"]
                name = str(fc.get("name") or "")
                args = dict(fc.get("args") or {}) if isinstance(fc.get("args"), dict) else {}
                call_id = f"toolu_{uuid.uuid4().hex[:20]}"
                _lru_set(_TOOL_NAMES, call_id, name)
                sig = part.get("thoughtSignature")
                if isinstance(sig, str) and sig:
                    _lru_set(_THOUGHT_SIGNATURES, call_id, sig)
                blocks.append(ToolUseBlock(type="tool_use", id=call_id, name=name, input=args))
                has_tool = True
            elif "text" in part and part["text"] is not None:
                text_buf.append(str(part["text"]))
        if text_buf:
            blocks.append(TextBlock(type="text", text="".join(text_buf)))

    meta = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
    usage = Usage(
        input_tokens=int(meta.get("promptTokenCount") or 0),
        output_tokens=int(meta.get("candidatesTokenCount") or 0),
        cache_read_input_tokens=int(meta.get("cachedContentTokenCount") or 0),
    )

    if has_tool:
        stop_reason = "tool_use"
    elif finish_reason == "MAX_TOKENS":
        stop_reason = "max_tokens"
    else:
        stop_reason = "end_turn"

    return Message(content=blocks, stop_reason=stop_reason, usage=usage, model=model)


def _parse_claude_response(data: dict[str, Any], model: str) -> Message:
    blocks: list[Any] = []
    for raw in data.get("content") or []:
        if not isinstance(raw, dict):
            continue
        kind = raw.get("type")
        if kind == "text":
            blocks.append(TextBlock(type="text", text=str(raw.get("text") or "")))
        elif kind == "tool_use":
            inp = raw.get("input")
            blocks.append(
                ToolUseBlock(
                    type="tool_use",
                    id=str(raw.get("id") or f"toolu_{uuid.uuid4().hex[:20]}"),
                    name=str(raw.get("name") or ""),
                    input=dict(inp) if isinstance(inp, dict) else {},
                )
            )

    raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    usage = Usage(
        input_tokens=int(raw_usage.get("input_tokens") or 0),
        output_tokens=int(raw_usage.get("output_tokens") or 0),
        cache_read_input_tokens=int(raw_usage.get("cache_read_input_tokens") or 0),
        cache_creation_input_tokens=int(raw_usage.get("cache_creation_input_tokens") or 0),
    )
    return Message(
        content=blocks,
        stop_reason=str(data.get("stop_reason") or "end_turn"),
        usage=usage,
        model=str(data.get("model") or model),
        id=str(data.get("id") or ""),
    )


def _classify_http_error(
    status: int,
    raw_body: bytes,
    *,
    project_id: str,
    location: str,
    model: str,
) -> ProviderFailure:
    text = raw_body.decode("utf-8", errors="replace")
    parsed: dict[str, Any] = {}
    try:
        j = json.loads(text)
        if isinstance(j, dict):
            parsed = j
    except Exception:  # noqa: BLE001
        parsed = {}

    err = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
    detail_msg = str(err.get("message") or text or f"HTTP {status}").strip()[:400]
    err_status = str(err.get("status") or "")
    low = f"{detail_msg} {err_status}".lower()

    if status == 401:
        return _make_failure(
            f"Google OAuth access token expired or was rejected: {detail_msg}",
            status_code=401,
            category="provider_access_denied",
            code="unauthorized",
        )

    if status == 403:
        if (
            "aiplatform.googleapis.com" in low
            or "service_disabled" in low
            or "has not been used in project" in low
            or "it is disabled" in low
        ):
            return _make_failure(
                f"Vertex AI API is not enabled in Google Cloud project '{project_id}'. "
                f"Enable aiplatform.googleapis.com in Google Cloud Console and retry. ({detail_msg})",
                status_code=403,
                category="provider_access_denied",
                code="vertex_api_disabled",
            )
        if _is_claude_model(model) and (
            "model garden" in low
            or "publisher model" in low
            or "terms" in low
            or "eula" in low
            or "anthropic" in low
            or "entitlement" in low
        ):
            return _make_failure(
                f"Claude model '{model}' requires enabling Anthropic Model Garden access and accepting terms "
                f"in Google Cloud project '{project_id}'. ({detail_msg})",
                status_code=403,
                category="provider_access_denied",
                code="model_garden_terms_required",
            )
        return _make_failure(
            f"Google Cloud Vertex AI denied access (403) for project '{project_id}': {detail_msg}",
            status_code=403,
            category="provider_access_denied",
            code="permission_denied",
        )

    if status == 429:
        return _make_failure(
            f"Google Cloud Vertex AI quota or rate limit exceeded (429): {detail_msg}",
            status_code=429,
            category="provider_rate_limited",
            code="rate_limited",
        )

    if status == 404 and _is_claude_model(model):
        return _make_failure(
            f"Vertex AI model '{model}' was not found in project '{project_id}' ({location}). "
            f"Ensure Claude Model Garden access is enabled and check your Vertex AI region. ({detail_msg})",
            status_code=404,
            category="provider_refused_request",
            code="model_not_found",
        )

    if 400 <= status < 500:
        cat = "provider_refused_request"
        if "context" in low or "token" in low and ("exceed" in low or "limit" in low or "maximum" in low):
            cat = "provider_refused_request:context_length_exceeded"
        elif status == 404:
            cat = "provider_refused_request:model_not_found"
        return _make_failure(
            f"Vertex AI refused the request ({status}): {detail_msg}",
            status_code=status,
            category=cat,
            code=err_status or "bad_request",
        )

    return _make_failure(
        f"Google Cloud Vertex AI returned {status}: {detail_msg}",
        status_code=status,
        category="provider_failure",
        code="upstream_error",
    )


def _iter_sse_events(lines):
    event_name = ""
    data_lines: list[str] = []
    for raw_line in lines:
        line = raw_line.rstrip("\r\n") if isinstance(raw_line, str) else raw_line
        if line == "":
            if data_lines:
                payload = "\n".join(data_lines)
                ev = event_name
                event_name = ""
                data_lines = []
                if payload.strip() != "[DONE]":
                    yield ev, payload
            else:
                event_name = ""
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            part = line[5:]
            if part.startswith(" "):
                part = part[1:]
            data_lines.append(part)
    if data_lines:
        payload = "\n".join(data_lines)
        if payload.strip() != "[DONE]":
            yield event_name, payload


class VertexAIClient:
    """Vertex AI client compatible with OpenTakeoff's Anthropic-shaped model client contract."""

    provider = "google_vertex"
    service = "Google Cloud Vertex AI"
    supports_images = True
    max_output_tokens = DEFAULT_MAX_TOKENS

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        project_id_source: Any = None,
        location_source: Any = None,
        token_source: Any = None,
        on_token_expired: Callable[[], bool] | None = None,
        http_client: httpx.Client | None = None,
    ):
        self.model = model or DEFAULT_MODEL
        self._project_id_source = project_id_source
        self._location_source = location_source
        self._token_source = token_source
        self.on_token_expired = on_token_expired
        self._owns_http = http_client is None
        self.http_client = http_client or httpx.Client(timeout=httpx.Timeout(180.0, connect=10.0))
        self.completed_responses = 0
        self.last_completed_tool_count = 0
        self.messages = VertexMessages(self)

    def accepts_images(self, model: str = "") -> bool:
        return True

    def with_options(self, **kwargs: Any) -> VertexAIClient:
        return self

    def close(self) -> None:
        if self._owns_http and self.http_client is not None:
            self.http_client.close()

    def _project_id(self) -> str:
        if self._project_id_source is not None:
            val = self._project_id_source() if callable(self._project_id_source) else self._project_id_source
            return str(val or "").strip()
        import google_ai_account
        return str(google_ai_account.get_config().get("project_id") or "").strip()

    def _location(self) -> str:
        if self._location_source is not None:
            val = self._location_source() if callable(self._location_source) else self._location_source
            return str(val or DEFAULT_LOCATION).strip() or DEFAULT_LOCATION
        import google_ai_account
        return str(google_ai_account.get_config().get("location") or DEFAULT_LOCATION).strip() or DEFAULT_LOCATION

    def _token(self) -> str:
        if self._token_source is not None:
            val = self._token_source() if callable(self._token_source) else self._token_source
            return str(val or "").strip()
        import google_ai_account
        return str(google_ai_account.access_token() or "").strip()

    def _refresh_token(self) -> bool:
        if self.on_token_expired is not None:
            return bool(self.on_token_expired())
        import google_ai_account
        return bool(google_ai_account.refresh_access_token())

    def target_model(self, wanted: str | None) -> str:
        w = str(wanted or "").strip()
        if _is_vertex_model(w):
            return w
        if _is_vertex_model(self.model):
            return self.model
        return DEFAULT_MODEL

    def _endpoint(self, target_model: str, *, stream: bool) -> tuple[str, str, str]:
        project_id = self._project_id()
        if not project_id:
            raise _make_failure(
                "No Google Cloud Project ID is configured. Choose a project in Settings → Account & AI.",
                status_code=400,
                category="provider_refused_request",
                code="project_missing",
            )
        location = self._location()
        host = _vertex_host(location)
        if _is_claude_model(target_model):
            method = "streamRawPredict" if stream else "rawPredict"
            url = f"{host}/v1/projects/{project_id}/locations/{location}/publishers/anthropic/models/{target_model}:{method}"
        else:
            method = "streamGenerateContent?alt=sse" if stream else "generateContent"
            url = f"{host}/v1/projects/{project_id}/locations/{location}/publishers/google/models/{target_model}:{method}"
        return url, project_id, location

    def _headers(self, project_id: str) -> dict[str, str]:
        token = self._token()
        if not token:
            raise _make_failure(
                "Not signed in with Google. Sign in under Settings → Account & AI.",
                status_code=401,
                category="provider_access_denied",
                code="signed_out",
            )
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if project_id:
            headers["X-Goog-User-Project"] = project_id
        return headers


class VertexMessages:
    def __init__(self, client: VertexAIClient):
        self.client = client

    def count_tokens(self, **kwargs: Any) -> SimpleNamespace:
        payload_size = len(json.dumps(kwargs.get("messages") or [], ensure_ascii=False, default=str).encode("utf-8"))
        if payload_size > 16_000_000:
            raise _make_failure(
                "Evaluation input exceeds its bounded serialization allowance; no request sent",
                category="evaluation_input_too_large",
            )
        approx_tokens = max(1, payload_size // 4)
        return SimpleNamespace(input_tokens=approx_tokens, estimate_method="byte_heuristic")

    def create(self, **kwargs: Any) -> Message:
        target = self.client.target_model(kwargs.get("model"))
        url, project_id, location = self.client._endpoint(target, stream=False)
        is_claude = _is_claude_model(target)
        body = _build_claude_payload(kwargs, stream=False) if is_claude else _build_gemini_payload(kwargs)

        refreshed = False
        waits = list(RETRY_WAITS)
        while True:
            headers = self.client._headers(project_id)
            try:
                resp = self.client.http_client.post(url, headers=headers, json=body)
            except httpx.HTTPError as exc:
                if waits:
                    time.sleep(waits.pop(0))
                    continue
                raise _make_failure(
                    f"Couldn't reach Google Cloud Vertex AI: {exc}",
                    status_code=None,
                    category="provider_failure",
                    code="network_error",
                ) from exc

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise ModelProtocolError("Vertex AI returned invalid JSON.") from exc
                msg = _parse_claude_response(data, target) if is_claude else _parse_gemini_response(data, target)
                self.client.completed_responses += 1
                self.client.last_completed_tool_count = sum(1 for b in msg.content if getattr(b, "type", "") == "tool_use")
                return msg

            if resp.status_code == 401 and not refreshed:
                refreshed = True
                if self.client._refresh_token():
                    continue

            if resp.status_code in RETRY_STATUSES and waits:
                time.sleep(waits.pop(0))
                continue

            raise _classify_http_error(
                resp.status_code,
                resp.content,
                project_id=project_id,
                location=location,
                model=target,
            )

    def stream(self, **kwargs: Any) -> VertexStream:
        target = self.client.target_model(kwargs.get("model"))
        return VertexStream(self.client, target, kwargs)


class VertexStream:
    """Context-managed SSE stream exposing ``.text_stream`` and ``.get_final_message()``."""

    SERVICE = "Google Cloud Vertex AI"

    def __init__(self, client: VertexAIClient, target_model: str, kwargs: dict[str, Any]):
        self.client = client
        self.target_model = target_model
        self.is_claude = _is_claude_model(target_model)
        self.kwargs = kwargs
        self.body = _build_claude_payload(kwargs, stream=True) if self.is_claude else _build_gemini_payload(kwargs)
        self._stream_ctx: Any = None
        self._resp: httpx.Response | None = None
        self._consumed = False
        self._completed = False
        self._prose: list[str] = []
        self._bytes = 0
        self._usage = Usage()
        self._finish_reason = ""
        # Gemini stream state
        self._gemini_tools: list[ToolUseBlock] = []
        # Claude stream state (indexed blocks)
        self._claude_blocks: dict[int, dict[str, Any]] = {}
        self._claude_stop_reason = ""
        self._claude_msg_id = ""

    def __enter__(self) -> VertexStream:
        url, project_id, location = self.client._endpoint(self.target_model, stream=True)
        refreshed = False
        waits = list(RETRY_WAITS)

        while True:
            headers = self.client._headers(project_id)
            headers["Accept"] = "text/event-stream"
            ctx = self.client.http_client.stream("POST", url, headers=headers, json=self.body)
            try:
                resp = ctx.__enter__()
            except httpx.HTTPError as exc:
                if waits:
                    time.sleep(waits.pop(0))
                    continue
                raise _make_failure(
                    f"Couldn't reach Google Cloud Vertex AI: {exc}",
                    status_code=None,
                    category="provider_failure",
                    code="network_error",
                ) from exc

            if resp.status_code == 200:
                self._stream_ctx = ctx
                self._resp = resp
                return self

            try:
                raw_err = resp.read()
            finally:
                ctx.__exit__(None, None, None)

            if resp.status_code == 401 and not refreshed:
                refreshed = True
                if self.client._refresh_token():
                    continue

            if resp.status_code in RETRY_STATUSES and waits:
                time.sleep(waits.pop(0))
                continue

            raise _classify_http_error(
                resp.status_code,
                raw_err,
                project_id=project_id,
                location=location,
                model=self.target_model,
            )

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._stream_ctx is not None:
            try:
                self._stream_ctx.__exit__(exc_type, exc, tb)
            finally:
                self._stream_ctx = None
                self._resp = None

    @property
    def text_stream(self):
        if self._consumed:
            return
        self._consumed = True
        if self._resp is None:
            return

        try:
            for event_name, payload in _iter_sse_events(self._resp.iter_lines()):
                self._bytes += len(payload.encode("utf-8"))
                if self._bytes > MAX_RESPONSE_BYTES:
                    raise ModelProtocolError("Vertex AI stream exceeded bounded adapter size.")
                try:
                    data = json.loads(payload)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue

                if self.is_claude:
                    chunk_text = self._handle_claude_event(event_name, data)
                    if chunk_text:
                        yield chunk_text
                else:
                    chunk_text = self._handle_gemini_event(data)
                    if chunk_text:
                        yield chunk_text
        except (ProviderFailure, ModelProtocolError):
            raise
        except httpx.HTTPError as exc:
            raise _make_failure(
                f"{self.SERVICE} stream interrupted: {exc}",
                status_code=None,
                category="provider_failure",
                code="stream_error",
            ) from exc

    def _handle_gemini_event(self, data: dict[str, Any]) -> str:
        if "error" in data and isinstance(data["error"], dict):
            err = data["error"]
            raise _make_failure(
                str(err.get("message") or "Vertex AI Gemini stream error"),
                status_code=int(err.get("code") or 500) if str(err.get("code") or "").isdigit() else 500,
                category="provider_failure",
            )

        meta = data.get("usageMetadata")
        if isinstance(meta, dict):
            self._usage = Usage(
                input_tokens=int(meta.get("promptTokenCount") or self._usage.input_tokens or 0),
                output_tokens=int(meta.get("candidatesTokenCount") or self._usage.output_tokens or 0),
                cache_read_input_tokens=int(meta.get("cachedContentTokenCount") or self._usage.cache_read_input_tokens or 0),
            )

        candidates = data.get("candidates") or []
        if not candidates or not isinstance(candidates[0], dict):
            return ""
        cand = candidates[0]
        if cand.get("finishReason"):
            self._finish_reason = str(cand["finishReason"])

        out_texts: list[str] = []
        parts = ((cand.get("content") or {}).get("parts") or [])
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("thought") is True and "functionCall" not in part:
                continue
            if "functionCall" in part and isinstance(part["functionCall"], dict):
                fc = part["functionCall"]
                name = str(fc.get("name") or "")
                args = dict(fc.get("args") or {}) if isinstance(fc.get("args"), dict) else {}
                call_id = f"toolu_{uuid.uuid4().hex[:20]}"
                _lru_set(_TOOL_NAMES, call_id, name)
                sig = part.get("thoughtSignature")
                if isinstance(sig, str) and sig:
                    _lru_set(_THOUGHT_SIGNATURES, call_id, sig)
                self._gemini_tools.append(ToolUseBlock(type="tool_use", id=call_id, name=name, input=args))
            elif "text" in part and part["text"]:
                t = str(part["text"])
                self._prose.append(t)
                out_texts.append(t)
        return "".join(out_texts)

    def _handle_claude_event(self, event_name: str, data: dict[str, Any]) -> str:
        ev_type = str(data.get("type") or event_name or "")
        if ev_type == "error":
            err = data.get("error") if isinstance(data.get("error"), dict) else {}
            raise _make_failure(
                str(err.get("message") or "Vertex AI Claude stream error"),
                status_code=500,
                category="provider_failure",
            )
        if ev_type == "message_start":
            msg = data.get("message") if isinstance(data.get("message"), dict) else {}
            self._claude_msg_id = str(msg.get("id") or "")
            u = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
            self._usage.input_tokens = int(u.get("input_tokens") or self._usage.input_tokens or 0)
            self._usage.cache_read_input_tokens = int(
                u.get("cache_read_input_tokens") or self._usage.cache_read_input_tokens or 0
            )
            self._usage.cache_creation_input_tokens = int(
                u.get("cache_creation_input_tokens") or self._usage.cache_creation_input_tokens or 0
            )
            return ""
        if ev_type == "content_block_start":
            idx = int(data.get("index") or 0)
            cb = data.get("content_block") if isinstance(data.get("content_block"), dict) else {}
            kind = cb.get("type")
            if kind == "text":
                initial = str(cb.get("text") or "")
                self._claude_blocks[idx] = {"type": "text", "text_parts": [initial] if initial else []}
                if initial:
                    self._prose.append(initial)
                return initial
            if kind == "tool_use":
                self._claude_blocks[idx] = {
                    "type": "tool_use",
                    "id": str(cb.get("id") or f"toolu_{uuid.uuid4().hex[:20]}"),
                    "name": str(cb.get("name") or ""),
                    "input": cb.get("input") if isinstance(cb.get("input"), dict) else {},
                    "json_parts": [],
                }
            else:
                self._claude_blocks[idx] = {"type": str(kind or "other")}
            return ""
        if ev_type == "content_block_delta":
            idx = int(data.get("index") or 0)
            delta = data.get("delta") if isinstance(data.get("delta"), dict) else {}
            d_type = delta.get("type")
            blk = self._claude_blocks.setdefault(idx, {"type": "text", "text_parts": []})
            if d_type == "text_delta" and blk.get("type") == "text":
                t = str(delta.get("text") or "")
                if t:
                    blk.setdefault("text_parts", []).append(t)
                    self._prose.append(t)
                return t
            if d_type == "input_json_delta" and blk.get("type") == "tool_use":
                pj = str(delta.get("partial_json") or "")
                if pj:
                    blk.setdefault("json_parts", []).append(pj)
            return ""
        if ev_type == "message_delta":
            delta = data.get("delta") if isinstance(data.get("delta"), dict) else {}
            if delta.get("stop_reason"):
                self._claude_stop_reason = str(delta["stop_reason"])
            u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            if "output_tokens" in u:
                self._usage.output_tokens = int(u.get("output_tokens") or 0)
            return ""
        return ""

    @property
    def current_message_snapshot(self) -> Message:
        text = "".join(self._prose)
        return Message(
            content=[TextBlock(type="text", text=text)] if text else [],
            stop_reason="cancelled",
            usage=self._usage,
            model=self.target_model,
        )

    def get_final_message(self) -> Message:
        if not self._consumed:
            for _ in self.text_stream:
                pass

        blocks: list[Any] = []
        if self.is_claude:
            for idx in sorted(self._claude_blocks):
                blk = self._claude_blocks[idx]
                kind = blk.get("type")
                if kind == "text":
                    txt = "".join(blk.get("text_parts") or [])
                    if txt:
                        blocks.append(TextBlock(type="text", text=txt))
                elif kind == "tool_use":
                    raw_json = "".join(blk.get("json_parts") or []).strip()
                    if raw_json:
                        try:
                            args = json.loads(raw_json)
                        except ValueError:
                            from agent_core.repair import lenient_json
                            try:
                                args = lenient_json(raw_json)
                            except ValueError:
                                args = blk.get("input") or {}
                    else:
                        args = blk.get("input") or {}
                    if not isinstance(args, dict):
                        args = {}
                    blocks.append(
                        ToolUseBlock(
                            type="tool_use",
                            id=str(blk.get("id") or ""),
                            name=str(blk.get("name") or ""),
                            input=args,
                        )
                    )
            has_tool = any(getattr(b, "type", "") == "tool_use" for b in blocks)
            stop_reason = self._claude_stop_reason or ("tool_use" if has_tool else "end_turn")
        else:
            full_text = "".join(self._prose)
            if full_text:
                blocks.append(TextBlock(type="text", text=full_text))
            blocks.extend(self._gemini_tools)
            if self._gemini_tools:
                stop_reason = "tool_use"
            elif self._finish_reason == "MAX_TOKENS":
                stop_reason = "max_tokens"
            else:
                stop_reason = "end_turn"

        if not self._completed:
            self._completed = True
            self.client.completed_responses += 1
            self.client.last_completed_tool_count = sum(
                1 for b in blocks if getattr(b, "type", "") == "tool_use"
            )

        return Message(
            content=blocks,
            stop_reason=stop_reason,
            usage=self._usage,
            model=self.target_model,
            id=self._claude_msg_id,
        )
