"""Local app-event tracking stub (no external telemetry endpoint configured)."""
from __future__ import annotations

import functools
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

EVENTS = ("first_launch", "signed_in", "project_created", "plan_set_indexed", "first_takeoff", "estimate_exported", "assistant_used")
ONCE = ("first_launch", "first_takeoff")
QUEUE_NAME = "app-events.json"
MAX_QUEUE = 200
BATCH = 50
KEEP_DAYS = 7
FLUSH_DELAY_S = 5.0
TIMEOUT_S = 10.0


def _settings_path() -> Path | None:
    value = os.getenv("OTP_DESKTOP_SETTINGS", "").strip()
    return Path(value) if value else None


def install_id() -> str | None:
    return None


def queue_path() -> Path | None:
    path = _settings_path()
    return path.with_name(QUEUE_NAME) if path is not None else None


def track(event: str) -> bool:
    return False


def flush_soon(delay: float = FLUSH_DELAY_S) -> None:
    return None


def _endpoint() -> str:
    return ""


def _token() -> str:
    return ""


def flush() -> dict:
    return {"sent": 0, "pending": 0, "off": True}


def forget() -> None:
    path = queue_path()
    if path is not None:
        path.unlink(missing_ok=True)


def on_start() -> None:
    return None


def counts_as(event: str, when=None):
    """Route decorator preserving FastAPI signature while running no external telemetry."""
    def deco(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            out = fn(*args, **kwargs)
            if when is None or when(kwargs):
                track(event)
            return out
        return inner
    return deco
