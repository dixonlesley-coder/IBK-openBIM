"""Assistant & per-job model selection for Google Cloud Vertex AI and official CLI sessions.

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

AI_JOBS: tuple[dict[str, str], ...] = (
    {
        "id": "assistant",
        "label": "Assistant Chat & Takeoff Agent",
        "description": "In-app chat assistant, agentic takeoff workflows, and Q&A.",
    },
    {
        "id": "plan_indexer",
        "label": "Plan Indexing & Schedule Extraction",
        "description": "Reading drawing lists, title blocks, rooms, legends, and schedules.",
    },
    {
        "id": "scale_read",
        "label": "Auto-Scale & DWG Sheet Verification",
        "description": "Reading drawing scales, multi-view detail boxes, and Model-Space sheet frames.",
    },
    {
        "id": "rebar_detail",
        "label": "Structural Rebar & Detail Extraction",
        "description": "Parsing columns, beams, tie beams, footings, slabs, bar specs, and stirrups.",
    },
    {
        "id": "vision_takeoff",
        "label": "AI Vision Takeoff",
        "description": "Detecting doors, windows, walls, rooms, and sheet views on plans.",
    },
    {
        "id": "document_extract",
        "label": "Specs, Price Lists & Mail Extraction",
        "description": "Reading specification manuals, supplier quotes, and job-mail bid documents.",
    },
    {
        "id": "reasoning",
        "label": "Estimate & Scope Reasoning",
        "description": "Normalizing scope, estimating reasoning, and bid assembly decisions.",
    },
)

VALID_JOB_IDS: frozenset[str] = frozenset(j["id"] for j in AI_JOBS)

FEATURE_TO_JOB: dict[str, str] = {
    "assistant": "assistant",
    "assistant_question": "assistant",
    "hosted_models": "assistant",
    "plan_indexer": "plan_indexer",
    "scale_read": "scale_read",
    "dwg_frames": "scale_read",
    "rebar_detail": "rebar_detail",
    "structural_rebar": "rebar_detail",
    "doors": "vision_takeoff",
    "windows": "vision_takeoff",
    "walls": "vision_takeoff",
    "rooms": "vision_takeoff",
    "views": "vision_takeoff",
    "vision_takeoff": "vision_takeoff",
    "vision": "vision_takeoff",
    "price_list": "document_extract",
    "mail_ingestion": "document_extract",
    "document_extract": "document_extract",
    "extract": "document_extract",
    "reasoning": "reasoning",
    "reason": "reasoning",
    "normalize": "reasoning",
    "summarize": "reasoning",
    "filter": "reasoning",
}


def job_for_feature(feature: str | None) -> str:
    key = str(feature or "").strip().lower()
    if key in VALID_JOB_IDS:
        return key
    return FEATURE_TO_JOB.get(key, "assistant")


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


def _clean_job_models(raw) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        job = str(k or "").strip()
        if job not in VALID_JOB_IDS:
            continue
        val = str(v or "").strip()[:200]
        if val:
            out[job] = val
    return out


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


def job_models() -> dict[str, str]:
    """Sparse mapping of job_id -> configured override model ID."""
    return _clean_job_models((_record() or {}).get("job_models"))


def _effective_model_for_cli(chosen: str) -> str:
    """Apply the antigravity CLI guard only when the resolved backend for this model is agy."""
    try:
        import google_ai_account
        src = google_ai_account.session_source()
        if src == "antigravity_cli":
            # Keep Claude CLI models intact when Claude CLI is also signed in (cross-CLI routing).
            low = str(chosen or "").lower()
            looks_claude_cli = (
                low in ("sonnet", "opus", "haiku") or (low.startswith("claude-") and "@" not in low)
            )
            claude_ready = False
            if looks_claude_cli:
                try:
                    import cli_auth_bridge
                    claude_ready = bool((cli_auth_bridge.detect_cli_tools().get("claude") or {}).get("signed_in"))
                except Exception:  # noqa: BLE001
                    claude_ready = False
            if not claude_ready:
                from agent_runtime.cli_provider import _is_vertex_api_model_id
                if _is_vertex_api_model_id(chosen):
                    return "agy-default"
    except Exception:  # noqa: BLE001
        pass
    return chosen


def model_for(job_or_feature: str | None = None) -> str:
    """Resolve the active model ID for ``job_or_feature``, falling back to the global default model."""
    job = job_for_feature(job_or_feature)
    override = job_models().get(job)
    if override:
        return override
    return str(selection().get("model") or _google_default_model())


def set_provider(provider, *, model=None, job_models=None):
    if provider != GOOGLE_PROVIDER:
        raise ValueError("unsupported provider")
    prev = _record() or {}
    if model is not None and str(model).strip():
        chosen = str(model).strip()[:200]
    elif str(prev.get("model") or "").strip():
        chosen = str(prev["model"]).strip()[:200]
    else:
        chosen = _google_default_model()
    if job_models is None:
        cleaned_jobs = _clean_job_models(prev.get("job_models"))
    else:
        cleaned_jobs = _clean_job_models(job_models)
    record = {"version": 5, "provider": GOOGLE_PROVIDER, "model": chosen}
    if cleaned_jobs:
        record["job_models"] = cleaned_jobs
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


def _tag_pool(items: list[dict], backend_name: str) -> list[dict]:
    return [{**item, "backend": backend_name} for item in items]


def _agy_pool(fresh: bool = False) -> list[dict]:
    import google_ai_account
    out = _tag_pool(google_ai_account.AGY_CLI_MODELS, "antigravity_cli")
    seen = {str(m.get("id") or "") for m in out}
    try:
        import cli_auth_bridge
        probed = cli_auth_bridge.probe_agy_models(fresh=fresh) or []
    except Exception:  # noqa: BLE001
        probed = []
    for item in probed:
        mid = str(item.get("id") or "")
        if mid and mid not in seen:
            seen.add(mid)
            out.append({**item, "backend": str(item.get("backend") or "antigravity_cli")})
    return out


def _available_models_and_backends(src: str, *, fresh: bool = False) -> tuple[list[dict], list[str]]:
    import google_ai_account
    tools: dict[str, dict] = {}
    try:
        import cli_auth_bridge
        tools = (cli_auth_bridge.detect_cli_tools(fresh=True) if fresh else cli_auth_bridge.detect_cli_tools()) or {}
    except Exception:  # noqa: BLE001
        tools = {}

    backends: list[str] = []
    pools: list[list[dict]] = []

    if src == "claude_cli":
        label_src = "claude_cli"
        backends.append("claude_cli")
        pools.append(_tag_pool(google_ai_account.CLI_MODELS, "claude_cli"))
        if (tools.get("agy") or {}).get("signed_in"):
            backends.append("antigravity_cli")
            pools.append(_agy_pool(fresh=fresh))
    elif src == "antigravity_cli":
        label_src = "antigravity_cli"
        backends.append("antigravity_cli")
        pools.append(_agy_pool(fresh=fresh))
        if (tools.get("claude") or {}).get("signed_in"):
            backends.append("claude_cli")
            pools.append(_tag_pool(google_ai_account.CLI_MODELS, "claude_cli"))
    else:
        label_src = "vertex"
        backends.append("vertex")
        pools.append(_tag_pool(google_ai_account.VERTEX_MODELS, "vertex"))

    # Also expose Vertex models if Google OAuth + GCP project is active alongside a CLI session.
    if label_src in ("claude_cli", "antigravity_cli") and (google_ai_account.get_config().get("project_id") or "").strip():
        try:
            sess = google_ai_account._session_store().load() or {}
            if sess.get("access_token") or sess.get("refresh_token"):
                backends.append("vertex")
                pools.append(_tag_pool(google_ai_account.VERTEX_MODELS, "vertex"))
        except Exception:  # noqa: BLE001
            pass

    merged: list[dict] = []
    seen_ids: set[str] = set()
    for pool in pools:
        for item in pool:
            mid = str(item.get("id") or "")
            if mid and mid not in seen_ids:
                seen_ids.add(mid)
                merged.append(item)
    return merged, backends


def status(*, fresh: bool = False):
    import google_ai_account
    selected = selection()
    ready = google_ai_account.ready()
    src = google_ai_account.session_source()
    models, backends = _available_models_and_backends(src, fresh=fresh)
    if src == "claude_cli":
        label = "Claude (Browser Sign-In)"
    elif src == "antigravity_cli":
        label = "Google Gemini (Browser Sign-In)"
        selected = {**selected, "model": _effective_model_for_cli(selected.get("model") or "")}
    else:
        label = GOOGLE_LABEL

    overrides = job_models()
    jobs_out = [
        {
            **job,
            "model": overrides.get(job["id"], ""),
            "effective_model": (
                overrides[job["id"]]
                if overrides.get(job["id"])
                else selected.get("model") or _google_default_model()
            ),
        }
        for job in AI_JOBS
    ]
    return {
        **selected,
        "label": label,
        "configured": ready,
        "signed_in": google_ai_account.signed_in(),
        "supports_images": True,
        "local": True,
        "models": models,
        "job_models": overrides,
        "jobs": jobs_out,
        "available_backends": backends,
        "google": google_ai_account.get_config(),
    }
