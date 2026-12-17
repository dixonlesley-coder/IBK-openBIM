"""The Team server code (collab.team): optional multi-user workspace store, absent from the single-user build.

collab.team holds the Postgres multi-user workspace store and multi-user server features (live updates, presence,
members, comments, notifications, sheet claims and locks, history, proposals, QA review, durable jobs). The single-user
app runs in files mode (OTP_COLLAB_STORE=files, collab.config) and reaches an optional Teams relay via teams_api/teams_sync.

Code reaches a Team module only through ``team(name)``, on a code path that runs when the store is dual or postgres or a
Team-only route is hit. In the single-user build that raises ``TeamUnavailable`` (404), never an ImportError.
"""
from __future__ import annotations

import functools
import importlib

from fastapi import HTTPException

PACKAGE = "collab.team"
MESSAGE = "Shared multi-user Postgres workspaces are not enabled in this single-user build."


class TeamUnavailable(HTTPException):
    def __init__(self, what: str = ""):
        super().__init__(status_code=404, detail={"error": "team_plan", "message": MESSAGE, **({"feature": what} if what else {})})


@functools.lru_cache(maxsize=1)
def available() -> bool:
    """True in a build that carries the multi-user Team server code. Asked on every request
    (collab.config.mode), so the answer is kept: the build does not change while the app runs."""
    try:
        importlib.import_module(PACKAGE)
    except ModuleNotFoundError as error:
        if error.name == PACKAGE:
            return False
        raise
    return True


def team(name: str):
    """The Team module ``collab.team.<name>``; TeamUnavailable (404) in a build without the Team server code."""
    if not available():
        raise TeamUnavailable(name)
    return importlib.import_module(f"{PACKAGE}.{name}")
