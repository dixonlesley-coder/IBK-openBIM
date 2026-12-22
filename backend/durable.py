"""``replace(tmp, dst)``: the rename that makes a file written beside its destination the destination, made durable.

The usual ``tmp.write_text(...); os.replace(tmp, dst)`` survives a killed process but not a power cut: the rename can reach
the disk before the new bytes do, leaving an empty or partial file. This flushes the new bytes first and the directory entry
after (Windows has no directory handles: the rename itself is still atomic there). No dependencies, so any module can use it;
``collab.workspace.atomic_write`` is the same thing for callers that have the bytes in hand."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import time

_TRANSIENT_WINERRORS = frozenset({5, 32, 33})  # ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION


def _is_transient_windows_lock(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) in _TRANSIENT_WINERRORS:
            return True
        if os.name == "nt" and getattr(exc, "errno", None) == errno.EACCES:
            return True
    return False


def replace_with_retry(src, dst, *, attempts: int = 12, base_delay: float = 0.015) -> None:
    total = max(1, int(attempts))
    for attempt in range(total):
        try:
            os.replace(src, dst)
            return
        except BaseException as exc:
            if _is_transient_windows_lock(exc) and attempt < total - 1:
                time.sleep(min(0.25, base_delay * (1.6 ** attempt)))
                continue
            raise


def replace(src, dst) -> None:
    src, dst = Path(src), Path(dst)
    open_attempts = 6
    for attempt in range(open_attempts):
        try:
            with open(src, "rb+") as handle:
                handle.flush()
                os.fsync(handle.fileno())
            break
        except FileNotFoundError:
            raise
        except OSError as exc:
            if _is_transient_windows_lock(exc) and attempt < open_attempts - 1:
                time.sleep(min(0.25, 0.015 * (1.6 ** attempt)))
                continue
            raise
    replace_with_retry(src, dst)
    if hasattr(os, "O_DIRECTORY"):
        try:
            fd = os.open(dst.parent, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)
