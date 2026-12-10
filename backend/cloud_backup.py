"""Google Drive Backup: backs up the workspace zip to the signed-in user's Google Drive via Drive API v3.

Backups are stored in the ``"IBK-openBIM Backups"`` folder in the user's own Google Drive using the
``drive.file`` OAuth scope (app-created files only). Each backup is exported via ``workspace_export``,
SHA-256 checksummed, uploaded via Google Drive API v3 resumable upload with ``appProperties`` metadata
(``app``, ``sha256``, ``projects``, ``kind``), pruned beyond ``keep_count`` (default 14), and verified
against its SHA-256 digest on download / restore.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

import config
import durable

log = logging.getLogger("spline.cloud_backup")

FOLDER_NAME = "IBK-openBIM Backups"
FOLDER_MIME = "application/vnd.google-apps.folder"
DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"

CHUNK_BYTES = 8 * 1024 * 1024
DEFAULT_NIGHTLY_HOUR = 2
DEFAULT_KEEP_COUNT = 14
TICK_S = 600
RETRY_FIRST_S = 15 * 60
RETRY_MAX_S = 6 * 3600
CHUNK_ATTEMPTS = 3

_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_RUN_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_sleep = time.sleep
_remote_cache: dict = {"at": 0.0, "value": None}
_folder_cache: dict = {"token_hash": "", "folder_id": None}
_transport: httpx.BaseTransport | None = None


def forget_cache() -> None:
    _remote_cache.update(at=0.0, value=None)
    _folder_cache.update(token_hash="", folder_id=None)


class CloudBackupError(Exception):
    """A backup error with structured ``code`` and human-readable ``message``."""

    def __init__(self, code: str, message: str, *, retry: bool = True):
        super().__init__(message)
        self.code, self.message, self.retry = code, message, retry


def root() -> Path:
    return Path(config.WORKSPACE_DIR) / "cloud_backup"


def _state_path() -> Path:
    return root() / "state.json"


def _settings_path() -> Path:
    return root() / "settings.json"


def _spool_path() -> Path:
    return root() / "current.zip"


def hosted() -> bool:
    """A hosted (Postgres) workspace is backed up by its operator, not from here."""
    from collab.config import enabled
    return bool(enabled())


def fmt_bytes(n) -> str:
    n = float(n or 0)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{int(n)} bytes" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1000
    return ""


# ── persistent Drive backup settings ─────────────────────────────────────────

def get_settings() -> dict:
    try:
        raw = json.loads(_settings_path().read_text())
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    enabled = bool(raw.get("enabled", True))
    try:
        nightly_hour = int(raw.get("nightly_hour", DEFAULT_NIGHTLY_HOUR))
    except (TypeError, ValueError):
        nightly_hour = DEFAULT_NIGHTLY_HOUR
    nightly_hour = max(0, min(23, nightly_hour))
    try:
        keep_count = int(raw.get("keep_count", DEFAULT_KEEP_COUNT))
    except (TypeError, ValueError):
        keep_count = DEFAULT_KEEP_COUNT
    keep_count = max(1, min(365, keep_count))
    return {"enabled": enabled, "nightly_hour": nightly_hour, "keep_count": keep_count}


def save_settings(*, enabled: bool | None = None, nightly_hour: int | None = None, keep_count: int | None = None) -> dict:
    cur = get_settings()
    if enabled is not None:
        cur["enabled"] = bool(enabled)
    if nightly_hour is not None:
        cur["nightly_hour"] = max(0, min(23, int(nightly_hour)))
    if keep_count is not None:
        cur["keep_count"] = max(1, min(365, int(keep_count)))
    with _STATE_LOCK:
        root().mkdir(parents=True, exist_ok=True)
        tmp = _settings_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, indent=2))
        durable.replace(tmp, _settings_path())
    return cur


# ── state: atomic persistence ────────────────────────────────────────────────

def _load() -> dict:
    try:
        d = json.loads(_state_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(state: dict) -> None:
    with _STATE_LOCK:
        root().mkdir(parents=True, exist_ok=True)
        tmp = _state_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2))
        durable.replace(tmp, _state_path())


def _update(**fields) -> dict:
    state = _load()
    state.update(fields)
    _save(state)
    return state


def next_due(state: dict, now: datetime | None = None) -> datetime:
    now = now or datetime.now()
    hour = get_settings()["nightly_hour"]
    boundary = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if now < boundary:
        boundary -= timedelta(days=1)
    last = (state.get("last_success") or {}).get("at")
    if last and datetime.fromtimestamp(last) >= boundary:
        return boundary + timedelta(days=1)
    return boundary


def next_run_at(state: dict, now: datetime | None = None) -> tuple[datetime, bool]:
    now = now or datetime.now()
    due = next_due(state, now)
    if state.get("retry_at"):
        due = max(due, datetime.fromtimestamp(state["retry_at"]))
    if due > now:
        return due, due - now <= timedelta(seconds=TICK_S)
    look = (_last_tick or now.timestamp()) + TICK_S
    return max(now, datetime.fromtimestamp(look)), True


def is_due(state: dict, now: datetime | None = None) -> bool:
    if not get_settings()["enabled"]:
        return False
    now = now or datetime.now()
    if state.get("retry_at") and time.time() < state["retry_at"]:
        return False
    return next_due(state, now) <= now


# ── Google Drive auth & HTTP client ──────────────────────────────────────────

def _auth_state() -> dict:
    """Return {connected, token, reason, needs_google_signin, needs_drive_scope, email}."""
    import google_ai_account
    summary = google_ai_account.account_summary()
    signed_in = bool(summary.get("signed_in"))
    email = str(summary.get("email") or "").strip()
    token, reason = google_ai_account.get_drive_access_token()
    if token:
        return {
            "connected": True,
            "token": token,
            "reason": "",
            "needs_google_signin": False,
            "needs_drive_scope": False,
            "email": email,
        }
    has_scope = bool(google_ai_account.has_drive_scope()) if signed_in else False
    needs_signin = not signed_in or (summary.get("source") in ("antigravity_cli", "claude_cli") and not has_scope)
    needs_scope = signed_in and not needs_signin and not has_scope
    return {
        "connected": False,
        "token": None,
        "reason": reason or "Sign in with Google in Settings → Account & AI to use Google Drive Backup.",
        "needs_google_signin": needs_signin,
        "needs_drive_scope": needs_scope,
        "email": email,
    }


def _client(timeout: float = 30.0) -> httpx.Client:
    kwargs: dict = {"timeout": timeout}
    if _transport is not None:
        kwargs["transport"] = _transport
    return httpx.Client(**kwargs)


def _drive_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _find_or_create_folder(token: str, *, create: bool = True) -> str | None:
    tok_hash = hashlib.sha256(token.encode()).hexdigest()[:16]
    if _folder_cache["token_hash"] == tok_hash and _folder_cache["folder_id"]:
        return _folder_cache["folder_id"]

    q = f"name = '{FOLDER_NAME}' and mimeType = '{FOLDER_MIME}' and trashed = false"
    try:
        with _client(30.0) as c:
            r = c.get(
                DRIVE_FILES_URL,
                headers=_drive_headers(token),
                params={"q": q, "fields": "files(id, name)", "spaces": "drive", "pageSize": 10},
            )
    except httpx.HTTPError as exc:
        raise CloudBackupError("unreachable", f"Could not reach Google Drive ({exc}).") from exc

    if r.status_code == 401:
        raise CloudBackupError("needs_google_signin", "Your Google sign-in expired. Reconnect in Settings → Account & AI.", retry=False)
    if r.status_code == 403:
        raise CloudBackupError("needs_drive_scope", "Google Drive permission was refused. Reconnect Google in Settings → Account & AI.", retry=False)
    if r.status_code >= 400:
        raise CloudBackupError("drive_error", f"Google Drive answered {r.status_code} while locating the backup folder.")

    files = (r.json() or {}).get("files") or []
    if files:
        fid = str(files[0]["id"])
        _folder_cache.update(token_hash=tok_hash, folder_id=fid)
        return fid

    if not create:
        return None

    try:
        with _client(30.0) as c:
            cr = c.post(
                DRIVE_FILES_URL,
                headers={**_drive_headers(token), "Content-Type": "application/json"},
                json={"name": FOLDER_NAME, "mimeType": FOLDER_MIME},
            )
    except httpx.HTTPError as exc:
        raise CloudBackupError("unreachable", f"Could not create Google Drive backup folder ({exc}).") from exc

    if cr.status_code >= 400:
        raise CloudBackupError("drive_error", f"Google Drive could not create '{FOLDER_NAME}' (HTTP {cr.status_code}).")
    fid = str((cr.json() or {}).get("id") or "")
    if not fid:
        raise CloudBackupError("drive_error", "Google Drive did not return a folder ID.")
    _folder_cache.update(token_hash=tok_hash, folder_id=fid)
    return fid


# ── snapshot & resumable upload ──────────────────────────────────────────────

def _spool_zip() -> dict:
    import workspace_export
    root().mkdir(parents=True, exist_ok=True)
    spool = _spool_path()
    spool.unlink(missing_ok=True)
    try:
        snapshot = workspace_export.take_snapshot()
    except workspace_export.ExportBusy:
        raise CloudBackupError("busy", "A workspace download is running. The backup will go as soon as it has finished.") from None
    except workspace_export.ExportError as e:
        raise CloudBackupError("export_failed", f"The workspace could not be copied for backup ({e}). Nothing was changed.") from None
    h, size = hashlib.sha256(), 0
    tmp = spool.with_suffix(".part")
    with open(tmp, "wb") as out:
        for chunk in workspace_export.stream(snapshot):
            out.write(chunk)
            h.update(chunk)
            size += len(chunk)
    durable.replace(tmp, spool)
    return {
        "sha256": h.hexdigest(),
        "size": size,
        "chunk_size": CHUNK_BYTES,
        "id": "",
        "upload_url": "",
        "projects": snapshot.project_count,
        "files": snapshot.file_count,
        "filename": f"ibk-openbim-workspace-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip",
    }


def _start_resumable_upload(token: str, folder_id: str, up: dict, trigger: str) -> str:
    metadata = {
        "name": up["filename"],
        "parents": [folder_id],
        "mimeType": "application/zip",
        "appProperties": {
            "app": "ibk-openbim",
            "sha256": up["sha256"],
            "projects": str(up.get("projects") or 0),
            "kind": trigger,
        },
    }
    headers = {
        **_drive_headers(token),
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "application/zip",
        "X-Upload-Content-Length": str(up["size"]),
    }
    try:
        with _client(60.0) as c:
            r = c.post(f"{DRIVE_UPLOAD_URL}?uploadType=resumable", headers=headers, json=metadata)
    except httpx.HTTPError as exc:
        raise CloudBackupError("unreachable", f"Could not reach Google Drive to start upload ({exc}).") from exc

    if r.status_code == 401:
        raise CloudBackupError("needs_google_signin", "Google sign-in expired.", retry=False)
    if r.status_code == 403:
        raise CloudBackupError("needs_drive_scope", "Google Drive upload permission denied.", retry=False)
    if r.status_code >= 400:
        raise CloudBackupError("upload_failed", f"Google Drive refused upload start (HTTP {r.status_code}).")
    loc = r.headers.get("Location") or r.headers.get("location") or ""
    if not loc:
        raise CloudBackupError("upload_failed", "Google Drive did not return a resumable upload URL.")
    return loc


def _parse_range_end(range_header: str) -> int | None:
    m = re.search(r"bytes=\d+-(\d+)", range_header or "")
    return int(m.group(1)) + 1 if m else None


def _put_chunk(token: str, upload_url: str, start: int, data: bytes, total_size: int) -> tuple[int, dict | None]:
    """Upload one chunk. Returns (next_offset, completed_file_json_or_None)."""
    end = start + len(data) - 1
    headers = {
        **_drive_headers(token),
        "Content-Length": str(len(data)),
        "Content-Range": f"bytes {start}-{end}/{total_size}",
        "Content-Type": "application/zip",
    }
    last_err = ""
    for attempt in range(CHUNK_ATTEMPTS):
        try:
            with _client(300.0) as c:
                r = c.put(upload_url, headers=headers, content=data)
        except httpx.HTTPError as exc:
            last_err = str(exc)
        else:
            if r.status_code in (200, 201):
                body = r.json() if r.content else {}
                return total_size, (body if isinstance(body, dict) else {})
            if r.status_code == 308:
                nxt = _parse_range_end(r.headers.get("Range") or r.headers.get("range") or "")
                return (nxt if nxt is not None else end + 1), None
            if r.status_code == 404:
                raise CloudBackupError("upload_expired", "Google Drive upload session expired; a fresh upload will run.", retry=True)
            if r.status_code == 401:
                raise CloudBackupError("needs_google_signin", "Google sign-in expired during upload.", retry=False)
            if r.status_code >= 500 or r.status_code == 429:
                last_err = f"HTTP {r.status_code}"
            else:
                raise CloudBackupError("upload_failed", f"Google Drive answered HTTP {r.status_code} during upload.")
        if attempt + 1 < CHUNK_ATTEMPTS:
            _sleep(1 + attempt * 2)
    raise CloudBackupError("unreachable", f"Google Drive upload interrupted at {fmt_bytes(start)} ({last_err}).")


def _probe_resume_offset(token: str, upload_url: str, total_size: int) -> int | None:
    try:
        with _client(30.0) as c:
            r = c.put(
                upload_url,
                headers={**_drive_headers(token), "Content-Length": "0", "Content-Range": f"bytes */{total_size}"},
            )
    except httpx.HTTPError:
        return None
    if r.status_code == 308:
        nxt = _parse_range_end(r.headers.get("Range") or r.headers.get("range") or "")
        return nxt if nxt is not None else 0
    if r.status_code in (200, 201):
        return total_size
    if r.status_code == 404:
        return None
    return 0


def _upload(token: str, folder_id: str, up: dict, trigger: str) -> dict:
    spool = _spool_path()
    received = 0
    if up.get("upload_url"):
        probed = _probe_resume_offset(token, up["upload_url"], up["size"])
        if probed is None:
            up["upload_url"] = ""
        else:
            received = probed
    if not up.get("upload_url"):
        up["upload_url"] = _start_resumable_upload(token, folder_id, up, trigger)
        _update(upload=up)

    chunk_size = int(up.get("chunk_size") or CHUNK_BYTES)
    done_meta: dict | None = None
    with open(spool, "rb") as f:
        while received < up["size"]:
            f.seek(received)
            data = f.read(min(chunk_size, up["size"] - received))
            if not data:
                break
            received, done_meta = _put_chunk(token, up["upload_url"], received, data, up["size"])
            _update(phase="uploading", progress={"sent": received, "total": up["size"]})
            if done_meta is not None:
                break

    if done_meta is None:
        raise CloudBackupError("upload_failed", "Google Drive did not confirm upload completion.")
    fid = str(done_meta.get("id") or "")
    if not fid:
        raise CloudBackupError("upload_failed", "Google Drive did not return a file ID for the uploaded backup.")
    return {"id": fid}


def _prune_old_backups(token: str, folder_id: str, keep_count: int) -> None:
    try:
        rows = _list_drive_files(token, folder_id)
        for old in rows[max(1, keep_count):]:
            fid = old.get("id")
            if not fid:
                continue
            with _client(20.0) as c:
                c.delete(f"{DRIVE_FILES_URL}/{fid}", headers=_drive_headers(token))
    except Exception:  # noqa: BLE001 - pruning is best-effort
        log.debug("drive backup pruning failed", exc_info=True)


# ── run orchestration ────────────────────────────────────────────────────────

def run_blocking(trigger: str = "manual") -> dict:
    if not _RUN_LOCK.acquire(blocking=False):
        return _load()
    try:
        state = _load()
        started = time.time()
        try:
            auth = _auth_state()
            if not auth["connected"]:
                code = "needs_drive_scope" if auth["needs_drive_scope"] else "needs_google_signin"
                raise CloudBackupError(code, auth["reason"], retry=False)
            token = auth["token"]
            folder_id = _find_or_create_folder(token, create=True)
            up = state.get("upload") if isinstance(state.get("upload"), dict) else None
            spool = _spool_path()
            if not (up and spool.is_file() and spool.stat().st_size == up.get("size")):
                _update(phase="preparing", progress=None, error=None, upload=None, last_attempt={"at": started, "trigger": trigger})
                up = _spool_zip()
                _update(upload=up)
            else:
                _update(phase="uploading", error=None, last_attempt={"at": started, "trigger": trigger, "resumed": True})

            done = _upload(token, folder_id, up, trigger)
            spool.unlink(missing_ok=True)
            _remote_cache["value"] = None
            _prune_old_backups(token, folder_id, get_settings()["keep_count"])

            triggers = dict(list((state.get("triggers") or {}).items())[-199:])
            if done.get("id"):
                triggers[str(done["id"])] = trigger
            return _update(
                phase="idle",
                progress=None,
                upload=None,
                error=None,
                failures=0,
                retry_at=None,
                last_attempt={"at": started, "trigger": trigger, "ok": True},
                triggers=triggers,
                last_success={
                    "at": time.time(),
                    "id": done.get("id"),
                    "name": up["filename"],
                    "size": up["size"],
                    "sha256": up["sha256"],
                    "projects": up.get("projects"),
                    "files": up.get("files"),
                    "trigger": trigger,
                    "folder_id": folder_id,
                },
            )
        except CloudBackupError as e:
            keep = e.code in ("busy", "unreachable", "upload_expired")
            if not keep:
                _spool_path().unlink(missing_ok=True)
            return _fail(started, trigger, e.code, e.message, retry=e.retry, keep_upload=keep)
        except Exception as e:  # noqa: BLE001
            log.exception("google drive backup failed")
            return _fail(started, trigger, "failed", f"The backup failed ({type(e).__name__}). It will try again later.",
                         retry=True, keep_upload=True)
    finally:
        _RUN_LOCK.release()


def _fail(started: float, trigger: str, code: str, message: str, *, retry: bool, keep_upload: bool) -> dict:
    state = _load()
    failures = int(state.get("failures") or 0) + 1
    wait = min(RETRY_MAX_S, RETRY_FIRST_S * 2 ** (failures - 1))
    retry_at = time.time() + wait if retry else time.time() + 20 * 3600
    fields = dict(
        phase="failed",
        failures=failures,
        retry_at=retry_at,
        error={"code": code, "message": message, "at": time.time(), "retry_at": retry_at},
        last_attempt={"at": started, "trigger": trigger, "ok": False},
    )
    if not keep_upload:
        fields["upload"] = None
        fields["progress"] = None
    return _update(**fields)


def start_run(trigger: str = "manual") -> dict:
    if hosted():
        return {"started": False, "reason": "hosted", "message": "This workspace is hosted: its backups are kept by the operator."}
    if _RUN_LOCK.locked():
        return {"started": False, "reason": "already_running", "message": "A backup is already running."}
    auth = _auth_state()
    if not auth["connected"]:
        reason = "needs_drive_scope" if auth["needs_drive_scope"] else "needs_google_signin"
        return {"started": False, "reason": reason, "message": auth["reason"],
                "needs_google_signin": auth["needs_google_signin"], "needs_drive_scope": auth["needs_drive_scope"]}
    if trigger == "manual":
        _update(retry_at=None)
    threading.Thread(target=run_blocking, args=(trigger,), name="google-drive-backup", daemon=True).start()
    return {"started": True}


def running() -> bool:
    return _RUN_LOCK.locked()


# ── scheduler ────────────────────────────────────────────────────────────────

def tick(now: datetime | None = None) -> str:
    if hosted() or running():
        return "skipped"
    if not get_settings()["enabled"]:
        return "disabled"
    auth = _auth_state()
    if not auth["connected"]:
        return "needs_drive_scope" if auth["needs_drive_scope"] else "signed_out"
    state = _load()
    interrupted = state.get("phase") in ("preparing", "uploading", "verifying") and not running()
    if interrupted and _spool_path().is_file():
        start_run("resume")
        return "resumed"
    if is_due(state, now):
        start_run("nightly")
        return "started"
    return "idle"


_scheduler: threading.Thread | None = None
_last_tick: float | None = None


def start_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.is_alive():
        return

    def loop():
        global _last_tick
        while True:
            _last_tick = time.time()
            try:
                tick()
            except Exception:  # noqa: BLE001
                log.exception("google drive backup tick failed")
            _sleep(TICK_S)

    _scheduler = threading.Thread(target=loop, name="google-drive-backup-scheduler", daemon=True)
    _scheduler.start()


# ── listing, status, and verified download ───────────────────────────────────

def _list_drive_files(token: str, folder_id: str) -> list[dict]:
    q = f"'{folder_id}' in parents and trashed = false"
    try:
        with _client(30.0) as c:
            r = c.get(
                DRIVE_FILES_URL,
                headers=_drive_headers(token),
                params={
                    "q": q,
                    "orderBy": "createdTime desc",
                    "fields": "files(id, name, size, createdTime, modifiedTime, appProperties)",
                    "spaces": "drive",
                    "pageSize": 100,
                },
            )
    except httpx.HTTPError as exc:
        raise CloudBackupError("unreachable", f"Could not reach Google Drive ({exc}).") from exc
    if r.status_code == 401:
        raise CloudBackupError("needs_google_signin", "Your Google sign-in expired. Reconnect in Settings → Account & AI.", retry=False)
    if r.status_code == 403:
        raise CloudBackupError("needs_drive_scope", "Google Drive access is not granted.", retry=False)
    if r.status_code >= 400:
        raise CloudBackupError("drive_error", f"Google Drive answered {r.status_code} while listing backups.")

    triggers = _load().get("triggers") or {}
    rows: list[dict] = []
    for f in (r.json() or {}).get("files") or []:
        if not isinstance(f, dict) or not f.get("id"):
            continue
        props = f.get("appProperties") if isinstance(f.get("appProperties"), dict) else {}
        fid = str(f["id"])
        rows.append({
            "id": fid,
            "name": str(f.get("name") or fid),
            "size": int(f.get("size") or 0),
            "sha256": str(props.get("sha256") or ""),
            "created": str(f.get("createdTime") or f.get("modifiedTime") or ""),
            "kind": props.get("kind") or "manual",
            "projects": int(props["projects"]) if str(props.get("projects") or "").isdigit() else None,
            "trigger": triggers.get(fid) or props.get("kind"),
        })
    return rows


def list_backups(*, fresh: bool = False) -> dict:
    now = time.time()
    if not fresh and _remote_cache["value"] is not None and now - _remote_cache["at"] < 30:
        return _remote_cache["value"]
    auth = _auth_state()
    if not auth["connected"]:
        code = "needs_drive_scope" if auth["needs_drive_scope"] else "needs_google_signin"
        raise CloudBackupError(code, auth["reason"], retry=False)
    token = auth["token"]
    folder_id = _find_or_create_folder(token, create=False)
    rows = _list_drive_files(token, folder_id) if folder_id else []
    out = {"backups": rows, "folder_id": folder_id}
    _remote_cache.update(at=now, value=out)
    return out


def status() -> dict:
    if hosted():
        return {
            "available": False,
            "provider": "google_drive",
            "connected": False,
            "active": False,
            "reason": "hosted",
            "message": "This workspace is hosted: its backups are kept by the operator.",
        }
    cfg = get_settings()
    auth = _auth_state()
    state = _load()
    connected = bool(auth["connected"])
    active = connected and cfg["enabled"]

    out: dict = {
        "available": True,
        "provider": "google_drive",
        "connected": connected,
        "active": active,
        "enabled": cfg["enabled"],
        "needs_google_signin": auth["needs_google_signin"],
        "needs_drive_scope": auth["needs_drive_scope"],
        "email": auth["email"],
        "folder_name": FOLDER_NAME,
        "folder_id": None,
        "running": running(),
        "phase": state.get("phase") or "idle",
        "progress": state.get("progress"),
        "last_success": state.get("last_success"),
        "last_attempt": state.get("last_attempt"),
        "error": state.get("error"),
        "next_run": None,
        "next_run_soon": False,
        "nightly_hour": cfg["nightly_hour"],
        "keep_count": cfg["keep_count"],
        "remote": {"backups": []},
    }
    if not connected:
        out["message"] = auth["reason"]
        return out

    if not running() and active:
        nxt, soon = next_run_at(state)
        out["next_run"], out["next_run_soon"] = nxt.isoformat(), soon
    if state.get("retry_at"):
        out["retry_at"] = state["retry_at"]

    try:
        listed = list_backups(fresh=True)
        out["folder_id"] = listed.get("folder_id")
        out["remote"] = {"backups": listed.get("backups") or []}
    except CloudBackupError as e:
        out["remote_error"] = e.message
    return out


def _get_file_metadata(token: str, backup_id: str) -> dict:
    try:
        with _client(30.0) as c:
            r = c.get(
                f"{DRIVE_FILES_URL}/{backup_id}",
                headers=_drive_headers(token),
                params={"fields": "id, name, size, createdTime, appProperties"},
            )
    except httpx.HTTPError as exc:
        raise CloudBackupError("unreachable", f"Could not reach Google Drive ({exc}).") from exc
    if r.status_code == 404:
        raise CloudBackupError("not_found", "That backup is not in your Google Drive folder.", retry=False)
    if r.status_code == 401:
        raise CloudBackupError("needs_google_signin", "Google sign-in expired.", retry=False)
    if r.status_code >= 400:
        raise CloudBackupError("drive_error", f"Google Drive answered {r.status_code}.")
    data = r.json() if r.content else {}
    props = data.get("appProperties") if isinstance(data.get("appProperties"), dict) else {}
    return {
        "id": str(data.get("id") or backup_id),
        "name": str(data.get("name") or f"{backup_id}.zip"),
        "size": int(data.get("size") or 0),
        "sha256": str(props.get("sha256") or ""),
        "created": str(data.get("createdTime") or ""),
    }


def download(backup_id: str, dest: Path) -> dict:
    """Download one backup from Google Drive to ``dest`` and verify SHA-256 against ``appProperties.sha256``."""
    if not _ID.match(backup_id or ""):
        raise CloudBackupError("not_found", "That backup is not in Google Drive.", retry=False)
    auth = _auth_state()
    if not auth["connected"]:
        code = "needs_drive_scope" if auth["needs_drive_scope"] else "needs_google_signin"
        raise CloudBackupError(code, auth["reason"], retry=False)
    token = auth["token"]
    meta = _get_file_metadata(token, backup_id)

    h, size = hashlib.sha256(), 0
    try:
        with _client(300.0) as c, c.stream("GET", f"{DRIVE_FILES_URL}/{backup_id}", headers=_drive_headers(token),
                                            params={"alt": "media"}) as r:
            if r.status_code == 404:
                raise CloudBackupError("not_found", "That backup is not in Google Drive anymore.", retry=False)
            if r.status_code >= 400:
                raise CloudBackupError("unreachable", f"Google Drive answered {r.status_code} while downloading backup.")
            with open(dest, "wb") as out:
                for chunk in r.iter_bytes(1 << 20):
                    out.write(chunk)
                    h.update(chunk)
                    size += len(chunk)
    except CloudBackupError:
        dest.unlink(missing_ok=True)
        raise
    except httpx.HTTPError as exc:
        dest.unlink(missing_ok=True)
        raise CloudBackupError("unreachable", f"The backup could not be downloaded ({exc}). Nothing was changed; try again.") from exc

    expect = (meta.get("sha256") or "").lower()
    if (expect and h.hexdigest() != expect) or (meta.get("size") and size != int(meta["size"])):
        dest.unlink(missing_ok=True)
        raise CloudBackupError("checksum", "The downloaded backup does not match its SHA-256 checksum, so it was not used. Nothing was changed.")
    return {"id": backup_id, "size": size, "sha256": h.hexdigest(), "name": meta["name"], "created": meta["created"]}


def stream_download(backup_id: str):
    """(filename, size, iterator of bytes) for streaming a Drive backup download to the browser."""
    if not _ID.match(backup_id or ""):
        raise CloudBackupError("not_found", "That backup is not in Google Drive.", retry=False)
    auth = _auth_state()
    if not auth["connected"]:
        code = "needs_drive_scope" if auth["needs_drive_scope"] else "needs_google_signin"
        raise CloudBackupError(code, auth["reason"], retry=False)
    token = auth["token"]
    meta = _get_file_metadata(token, backup_id)

    def chunks():
        with _client(300.0) as c, c.stream("GET", f"{DRIVE_FILES_URL}/{backup_id}", headers=_drive_headers(token),
                                            params={"alt": "media"}) as r:
            if r.status_code >= 400:
                return
            for chunk in r.iter_bytes(1 << 20):
                yield chunk

    return meta["name"], meta["size"], chunks()
