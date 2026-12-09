"""Which of the company's Kentucky AI models runs the app's AI; no other provider and no key.

Every in-app AI task (the Assistant, extraction, page reads, parsing, everything in llm.py and every
claude.get_client() caller) runs through Kentucky AI and is billed to the company. The credential is the signed-in
account (kentucky_link.credential); the app takes no API key. The only setting is which of the company's Marketplace LLMs to
use. The app accepts no AI provider key; files an older version saved (an Anthropic or Cerebras key, a provider
choice) are removed at start (``clear_legacy_ai_keys``). A person's own AI subscription is not an app setting: they
connect their own agent (Claude Code, Codex, Cursor, ChatGPT) to the OpenTakeoff MCP server.
"""
import json
import durable
import os
from pathlib import Path
import tempfile

import config

PROVIDER = "kentucky"
GOOGLE_PROVIDER = "google_vertex"
KENTUCKY_DEFAULT_MODEL = os.getenv("KENTUCKY_AI_ASSISTANT_MODEL", "claude-sonnet-5-5")
LEGACY_FILES = ("anthropic_key.enc", "cerebras_key.enc", "kentucky_marketplace_key.enc", "kentucky_key.enc")
LABEL = "Kentucky AI"
GOOGLE_LABEL = "Google Cloud Vertex AI"


def _google_on() -> bool:
    try:
        import google_ai_account
        return google_ai_account.enabled()
    except ImportError:
        return False


def _google_default_model() -> str:
    env = os.getenv("VERTEX_AI_DEFAULT_MODEL", "").strip()
    if env:
        return env
    try:
        import google_ai_account
        return google_ai_account.DEFAULT_MODEL
    except ImportError:
        return "gemini-2.5-flash"


def _path():
    return Path(config.WORKSPACE_DIR) / "assistant_provider.json"


def _record():
    try:
        record = json.loads(_path().read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    if _google_on():
        return record if record.get("provider") in (GOOGLE_PROVIDER, PROVIDER) else None
    return record if record.get("provider") == PROVIDER else None


def _kentucky_model(record):
    chosen = (record or {}).get("model")
    if chosen:
        return chosen
    try:
        import kentucky_link
        for row in kentucky_link.rows():
            if row.get("kind") in ("llm", "model", "chat") and row.get("id") and "floor" not in str(row["id"]):
                return str(row["id"])
    except Exception:  # noqa: BLE001
        pass
    return KENTUCKY_DEFAULT_MODEL


def _google_model(record):
    default = _google_default_model()
    if not isinstance(record, dict):
        return default
    chosen = str(record.get("model") or "").strip()
    if not chosen:
        return default
    if record.get("provider") == GOOGLE_PROVIDER:
        return chosen
    # Legacy assistant_provider.json saved under "kentucky" (e.g. "claude-sonnet-5-5"):
    # only keep if it's already a valid Vertex model id; otherwise map to default Vertex model.
    try:
        import google_ai_account
        valid = {m["id"] for m in google_ai_account.VERTEX_MODELS}
        if chosen in valid:
            return chosen
    except ImportError:
        pass
    return default


def kentucky_credential():
    """(token, source) for Kentucky AI: the signed-in account."""
    if _google_on():
        import google_ai_account
        if google_ai_account.ready():
            src = google_ai_account.session_source()
            return (google_ai_account.access_token() or f"cli:{src}", src or "google_oauth")
        return "", ""
    try:
        import kentucky_link
        return kentucky_link.credential()
    except Exception:  # noqa: BLE001
        return "", ""


def selection():
    if _google_on():
        return {"provider": GOOGLE_PROVIDER, "model": _google_model(_record())}
    return {"provider": PROVIDER, "model": _kentucky_model(_record())}


def set_provider(provider, *, model=None):
    if _google_on():
        if provider not in (GOOGLE_PROVIDER, PROVIDER):
            raise ValueError("unsupported provider")
        chosen = str(model).strip()[:200] if model else _google_default_model()
        record = {"version": 4, "provider": GOOGLE_PROVIDER, "model": chosen}
    else:
        if provider != PROVIDER:
            raise ValueError("unsupported provider")
        record = {"version": 3, "provider": PROVIDER}
        if model:
            record["model"] = str(model).strip()[:200]
    path = _path(); path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, tmp = tempfile.mkstemp(prefix="assistant-provider-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(record, stream)
            stream.flush(); os.fsync(stream.fileno())
        durable.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def configured(selected=None):
    if _google_on():
        import google_ai_account
        return google_ai_account.ready()
    token, source = kentucky_credential()
    return bool(token) or source == "account_offline"


def supports_images(selected=None):
    return True


def clear_legacy_ai_keys():
    """AI keys an older version saved (Anthropic, Cerebras) are never used: remove them, and an old provider choice
    with them. Returns what was removed (names only)."""
    removed = []
    secrets = Path(config.WORKSPACE_DIR) / "secrets"
    for name in LEGACY_FILES:
        path = secrets / name
        if path.exists():
            try:
                from collab.workspace import delete_document
                delete_document(path)
            except Exception:  # noqa: BLE001
                path.unlink(missing_ok=True)
            removed.append(name.removesuffix("_key.enc"))
    try:
        raw = json.loads(_path().read_text())
    except (OSError, ValueError):
        raw = {"provider": "unreadable"} if _path().exists() else None
    valid_providers = (GOOGLE_PROVIDER, PROVIDER) if _google_on() else (PROVIDER,)
    if raw is not None and (not isinstance(raw, dict) or raw.get("provider") not in valid_providers):
        _path().unlink(missing_ok=True)
        removed.append("provider_choice")
    return removed


def status():
    selected = selection()
    if _google_on():
        import google_ai_account
        ready = google_ai_account.ready()
        src = google_ai_account.session_source()
        if src == "claude_cli":
            label = "Claude (Browser Sign-In)"
        elif src == "antigravity_cli":
            label = "Google Gemini (Browser Sign-In)"
        else:
            label = GOOGLE_LABEL
        models = google_ai_account.CLI_MODELS if src == "claude_cli" else google_ai_account.VERTEX_MODELS
        return {
            **selected,
            "label": label,
            "configured": ready,
            "signed_in": google_ai_account.signed_in(),
            "supports_images": True,
            "local": True,
            "models": models,
            "google": google_ai_account.get_config(),
            "kentucky": {"source": (src or "google_oauth") if ready else "", "model": selected["model"]},
        }
    _, source = kentucky_credential()
    return {**selected, "label": LABEL, "configured": configured(selected), "supports_images": True, "local": True,
            "kentucky": {"source": "account" if source == "account_offline" else source, "model": selected["model"]}}
