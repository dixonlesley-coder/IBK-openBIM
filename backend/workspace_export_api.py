"""GET /api/workspace/export — the whole company workspace as one zip (workspace_export.py), plus Google Drive Backup routes.

Company admins (a manager's own session, or the service token) and the owner seat only: the zip
holds every project and company library. Never an agent token.
"""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

import workspace_export
from deps import current_user, is_real_manager

router = APIRouter()
log = logging.getLogger("otp.workspace_export")


def may_export(request: Request) -> bool:
    if is_real_manager(request):
        return True
    user = current_user(request)
    return user.get("role") == "owner"


@router.get("/api/workspace/export")
def export_workspace(request: Request):
    user = current_user(request)
    if not may_export(request):
        raise HTTPException(status_code=403, detail="Only a company admin or the owner can download the whole workspace.")
    try:
        snapshot = workspace_export.take_snapshot()
    except workspace_export.ExportBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except workspace_export.ExportError as error:
        raise HTTPException(status_code=500, detail=str(error)) from None
    except Exception as error:
        log.exception("workspace export snapshot failed")
        raise HTTPException(status_code=500, detail=f"The workspace could not be exported ({type(error).__name__}). Nothing was changed.") from None
    log.info("workspace export started by %s: %d files, %d bytes", user.get("name") or user.get("role"),
             snapshot.file_count, snapshot.byte_count)
    name = workspace_export.filename()
    headers = {
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "no-store",
        "X-OTP-Export-Bytes": str(snapshot.byte_count),
        "X-OTP-Export-Files": str(snapshot.file_count),
        "X-OTP-Export-Projects": str(snapshot.project_count),
        "Access-Control-Expose-Headers": "Content-Disposition, X-OTP-Export-Bytes, X-OTP-Export-Files, X-OTP-Export-Projects",
    }
    return StreamingResponse(workspace_export.stream(snapshot), media_type="application/zip", headers=headers)


# ── Restore from a backup (workspace_restore.py): never overwriting ──────────

def _restorer(request: Request) -> dict:
    user = current_user(request)
    if not is_real_manager(request):
        raise HTTPException(status_code=403, detail="Only a company admin can restore a backup.")
    return user


@router.post("/api/workspace/restore/preview")
def restore_preview(request: Request, file: UploadFile = File(...)) -> dict:
    """Stage a "Download everything" zip (checked against its manifest) and say what restoring it would do. Writes nothing."""
    import workspace_restore
    _restorer(request)
    fd, tmp = tempfile.mkstemp(suffix=".zip")
    try:
        with open(fd, "wb") as out:
            shutil.copyfileobj(file.file, out, 1024 * 1024)
        return workspace_restore.preview(Path(tmp))
    except workspace_restore.RestoreError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    finally:
        Path(tmp).unlink(missing_ok=True)


class RestoreBody(BaseModel):
    token: str = Field(max_length=64)
    projects: dict[str, str] = Field(default_factory=dict, max_length=5000)
    company: list[str] = Field(default_factory=list, max_length=200)


@router.post("/api/workspace/restore/commit")
def restore_commit(body: RestoreBody, request: Request) -> dict:
    import workspace_restore
    _restorer(request)
    try:
        return workspace_restore.commit(body.token, body.projects, body.company)
    except workspace_restore.RestoreError as error:
        raise HTTPException(status_code=404, detail=str(error)) from None


@router.delete("/api/workspace/restore/{token}")
def restore_cancel(token: str, request: Request) -> dict:
    import workspace_restore
    _restorer(request)
    workspace_restore.cancel(token)
    return {"ok": True}


# ── Google Drive Backup (cloud_backup.py) ────────────────────────────────────

def _drive_error_http(code: str, message: str) -> HTTPException:
    status_map = {
        "needs_google_signin": 401,
        "needs_drive_scope": 403,
        "not_found": 404,
        "already_running": 409,
        "unreachable": 502,
        "not_admin": 403,
    }
    status = status_map.get(code, 400)
    if code in ("needs_google_signin", "needs_drive_scope"):
        return HTTPException(
            status_code=status,
            detail={
                "code": code,
                "message": message,
                "needs_google_signin": code == "needs_google_signin",
                "needs_drive_scope": code == "needs_drive_scope",
                "sign_in_url": "/settings#account-ai",
            },
        )
    return HTTPException(status_code=status, detail=message)


@router.get("/api/workspace/cloud-backup")
def cloud_backup_status(request: Request) -> dict:
    import cloud_backup
    from deps import is_assistant_manager, is_assistant_turn
    u = current_user(request)
    allowed = may_export(request) or is_assistant_manager(u) or (is_assistant_turn(u) and u.get("person_role") == "owner")
    if not allowed:
        raise HTTPException(status_code=403, detail="Only a company admin or the owner can see Google Drive Backup.")
    return cloud_backup.status()


class CloudBackupSettingsBody(BaseModel):
    enabled: bool | None = None
    nightly_hour: int | None = Field(default=None, ge=0, le=23)
    keep_count: int | None = Field(default=None, ge=1, le=365)


@router.post("/api/workspace/cloud-backup/settings")
def cloud_backup_settings(body: CloudBackupSettingsBody, request: Request) -> dict:
    import cloud_backup
    from deps import is_assistant_manager
    u = current_user(request)
    if not (is_real_manager(request) or is_assistant_manager(u)):
        raise HTTPException(status_code=403, detail="Only a company admin can change Google Drive Backup settings.")
    cloud_backup.save_settings(
        enabled=body.enabled,
        nightly_hour=body.nightly_hour,
        keep_count=body.keep_count,
    )
    return {"ok": True, **cloud_backup.status()}


@router.post("/api/workspace/cloud-backup/run", status_code=202)
def cloud_backup_run(request: Request) -> dict:
    """Start a Google Drive backup now."""
    import cloud_backup
    from deps import is_assistant_manager
    u = current_user(request)
    if not (is_real_manager(request) or is_assistant_manager(u)):
        raise HTTPException(status_code=403, detail="Only a company admin can run Google Drive Backup.")
    out = cloud_backup.start_run("manual")
    if not out.get("started"):
        reason = str(out.get("reason") or "error")
        msg = str(out.get("message") or (
            "A backup is already running." if reason == "already_running"
            else "This workspace is hosted: its backups are kept by the operator."
        ))
        raise _drive_error_http(reason, msg)
    return out


class CloudRestoreBody(BaseModel):
    backup_id: str = Field(max_length=128)


@router.post("/api/workspace/restore/preview-cloud")
def restore_preview_cloud(body: CloudRestoreBody, request: Request) -> dict:
    """Download one Google Drive backup, verify its SHA-256 checksum, and stage a restore preview."""
    import cloud_backup
    import workspace_restore
    _restorer(request)
    fd, tmp = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    try:
        info = cloud_backup.download(body.backup_id, Path(tmp))
        out = workspace_restore.preview(Path(tmp))
        out["source"] = {"kind": "google_drive", **info}
        return out
    except cloud_backup.CloudBackupError as error:
        raise _drive_error_http(error.code, error.message) from None
    except workspace_restore.RestoreError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    finally:
        Path(tmp).unlink(missing_ok=True)


@router.get("/api/workspace/cloud-backup/{backup_id}/download")
def cloud_backup_download(backup_id: str, request: Request):
    """Stream one Google Drive backup to the browser."""
    import cloud_backup
    _restorer(request)
    try:
        name, size, chunks = cloud_backup.stream_download(backup_id)
    except cloud_backup.CloudBackupError as error:
        raise _drive_error_http(error.code, error.message) from None
    safe = "".join(ch for ch in name if ch.isalnum() or ch in "._- ") or "backup.zip"
    headers = {"Content-Disposition": f'attachment; filename="{safe}"', "Cache-Control": "no-store"}
    if size:
        headers["Content-Length"] = str(size)
    return StreamingResponse(chunks, media_type="application/zip", headers=headers)
