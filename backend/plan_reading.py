"""The gate in front of automatic plan reading (always local on-device via ``local_plan_indexer``).

By default local plan indexing is enabled (``OTP_LOCAL_PLAN_INDEXER=1``). When a test or deployment
explicitly disables it, ``require()`` raises ``ai_features.AiSignInRequired("plan_indexer")``.
"""
from __future__ import annotations

import contextlib
import contextvars
import os
import threading

FEATURE = "plan_indexer"
GRANT_ENV = "OTP_PLAN_READING_GRANTED"
_LOCK = threading.Lock()
_MANUAL = contextvars.ContextVar("plan_reading_manual_tool", default="")


@contextlib.contextmanager
def manual_tool(name: str):
    token = _MANUAL.set(name)
    try:
        yield
    finally:
        _MANUAL.reset(token)


_SAMPLE = contextvars.ContextVar("plan_reading_sample_project", default=False)
SAMPLE_PROJECT_ID = "demo-tour"


@contextlib.contextmanager
def sample_project():
    token = _SAMPLE.set(True)
    try:
        yield
    finally:
        _SAMPLE.reset(token)


def is_sample_request(path: str, project_id: str = "") -> bool:
    return f"/projects/{SAMPLE_PROJECT_ID}/" in f"{path}/" or project_id == SAMPLE_PROJECT_ID


def _local_indexer_allowed() -> bool:
    try:
        import local_plan_indexer
        return local_plan_indexer.enabled()
    except Exception:  # noqa: BLE001
        return os.environ.get("OTP_LOCAL_PLAN_INDEXER", "1").strip().lower() not in ("0", "false", "no", "off")


def allowed() -> bool:
    if os.environ.get(GRANT_ENV) == "1" or _MANUAL.get() or _SAMPLE.get():
        return True
    return _local_indexer_allowed()


def require() -> None:
    if not allowed():
        import ai_features
        raise ai_features.AiSignInRequired(feature=FEATURE)


def forget() -> None:
    with _LOCK:
        pass


def child_env(env: dict | None = None) -> dict:
    out = dict(os.environ if env is None else env)
    if allowed():
        out[GRANT_ENV] = "1"
    else:
        out.pop(GRANT_ENV, None)
    return out
