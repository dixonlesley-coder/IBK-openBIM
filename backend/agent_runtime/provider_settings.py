"""Assistant model selection for Google Cloud Vertex AI and official CLI sessions.

The app accepts no AI provider API keys; credentials come from Google OAuth / Vertex AI
or the user's signed-in official ``claude`` / ``agy`` CLI session.
"""
import json
import os
import tempfile
from pathlib import Path

import config
import durable

GOOGLE_PROVIDER = "google_vertex"
PROVIDER = GOOGLE_PROVIDER
LEGACY_FILES = ("anthropic_key.enc", "cerebras_key.enc")
GOOGLE_LABEL = "Google Cloud Vertex AI"
LABEL = GOOGLE_LABEL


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
    return record if record.get("provider") == GOOGLE_PROVIDER else None


def _google_model(record):
    default = _google_default_model()
    if not isinstance(record, dict):
        return default
    chosen = str(record.get("model") or "").strip()
    if not chosen:
        return default
    if record.get("provider") == GOOGLE_PROVIDER:
        return chosen
    try:
        import google_ai_account
        valid = {m["id"] for m in google_ai_account.VERTEX_MODELS + google_ai_account.CLI_MODELS}
        if chosen in valid:
            return chosen
    except ImportError:
        pass
    return default


def selection():
    return {"provider": GOOGLE_PROVIDER, "model": _google_model(_record())}


def set_provider(provider, *, model=None):
    if provider != GOOGLE_PROVIDER:
        raise ValueError("unsupported provider")
    chosen = str(model).strip()[:200] if model else _google_default_model()
    record = {"version": 4, "provider": GOOGLE_PROVIDER, "model": chosen}
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, tmp = tempfile.mkstemp(prefix="assistant-provider-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
        durable.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def configured(selected=None):
    import google_ai_account
    return google_ai_account.ready()


def supports_images(selected=None):
    return True


def clear_legacy_ai_keys():
    """Remove any legacy API key files from older installations."""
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
    if raw is not None and (not isinstance(raw, dict) or raw.get("provider") != GOOGLE_PROVIDER):
        _path().unlink(missing_ok=True)
        removed.append("provider_choice")
    return removed


def status():
    import google_ai_account
    selected = selection()
    ready = google_ai_account.ready()
    src = google_ai_account.session_source()
    if src == "claude_cli":
        label = "Claude (Browser Sign-In)"
        models = google_ai_account.CLI_MODELS
    elif src == "antigravity_cli":
        label = "Google Gemini (Browser Sign-In)"
        models = google_ai_account.AGY_CLI_MODELS
        # Legacy Vertex REST API IDs (e.g. "gemini-2.5-flash") map to agy's own default model.
        try:
            from agent_runtime.cli_provider import _is_vertex_api_model_id
            if _is_vertex_api_model_id(selected.get("model") or ""):
                selected = {**selected, "model": "agy-default"}
        except ImportError:
            pass
    else:
        label = GOOGLE_LABEL
        models = google_ai_account.VERTEX_MODELS
    return {
        **selected,
        "label": label,
        "configured": ready,
        "signed_in": google_ai_account.signed_in(),
        "supports_images": True,
        "local": True,
        "models": models,
        "google": google_ai_account.get_config(),
    }
