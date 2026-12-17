"""Google Drive Backup (cloud_backup.py & workspace_export_api.py) against a fake Google Drive v3 API."""
import hashlib
import io
import json
import re
import time
import zipfile
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import cloud_backup
import config
import google_ai_account
import main
import store
import users

FIX = Path(__file__).parent / "fixtures" / "oss_import"


class FakeDrive:
    """In-memory Google Drive API v3 transport implementing folder search/create, resumable upload, listing,
    metadata/media download, and delete."""

    def __init__(self):
        self.folders: dict[str, dict] = {}
        self.files: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.puts = 0
        self.fail_after_puts: int | None = None
        self.chunk_limit: int | None = None
        self.corrupt_download = False
        self._seq = 0

    def _next_id(self, prefix="drv"):
        self._seq += 1
        return f"{prefix}_{self._seq}"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        url = str(request.url)
        path = request.url.path
        self.calls.append((method, path))

        if request.headers.get("authorization") != "Bearer drive-token":
            return httpx.Response(401, json={"error": {"code": 401, "message": "Invalid Credentials"}})

        if path == "/upload/drive/v3/files" and method == "POST":
            meta = json.loads(request.content.decode())
            sid = self._next_id("sess")
            self.sessions[sid] = {
                "meta": meta,
                "total": int(request.headers.get("x-upload-content-length") or 0),
                "buf": bytearray(),
            }
            return httpx.Response(200, headers={"Location": f"https://www.googleapis.com/upload/drive/v3/sessions/{sid}"})

        if path.startswith("/upload/drive/v3/sessions/") and method == "PUT":
            sid = path.rsplit("/", 1)[-1]
            sess = self.sessions.get(sid)
            if sess is None:
                return httpx.Response(404, json={"error": {"message": "session gone"}})
            cr = request.headers.get("content-range") or ""
            if cr.startswith("bytes */"):
                received = len(sess["buf"])
                if received == 0:
                    return httpx.Response(308)
                return httpx.Response(308, headers={"Range": f"bytes=0-{received - 1}"})
            m = re.match(r"bytes (\d+)-(\d+)/(\d+)", cr)
            assert m, f"bad Content-Range: {cr}"
            start, end, total = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if self.fail_after_puts is not None and self.puts >= self.fail_after_puts:
                raise httpx.ConnectError("simulated network drop")
            self.puts += 1
            chunk = request.content
            assert len(chunk) == end - start + 1
            if len(sess["buf"]) == start:
                sess["buf"].extend(chunk)
            else:
                sess["buf"][start:end + 1] = chunk
            if len(sess["buf"]) < total:
                return httpx.Response(308, headers={"Range": f"bytes=0-{len(sess['buf']) - 1}"})
            fid = self._next_id("file")
            data = bytes(sess["buf"])
            meta = sess["meta"]
            self.files[fid] = {
                "id": fid,
                "name": meta["name"],
                "parents": meta.get("parents") or [],
                "size": str(len(data)),
                "createdTime": f"2026-12-09T02:00:{self._seq:02d}Z",
                "appProperties": meta.get("appProperties") or {},
                "data": data,
            }
            return httpx.Response(200, json={"id": fid, "name": meta["name"], "size": str(len(data))})

        if path == "/drive/v3/files" and method == "GET":
            q = request.url.params.get("q") or ""
            if cloud_backup.FOLDER_MIME in q:
                hits = [{"id": fid, "name": f["name"]} for fid, f in self.folders.items()]
                return httpx.Response(200, json={"files": hits})
            # listing backups inside folder
            m = re.search(r"'([^']+)' in parents", q)
            parent = m.group(1) if m else ""
            hits = [
                {k: v for k, v in f.items() if k != "data"}
                for f in reversed(list(self.files.values()))
                if not parent or parent in f.get("parents", [])
            ]
            return httpx.Response(200, json={"files": hits})

        if path == "/drive/v3/files" and method == "POST":
            body = json.loads(request.content.decode())
            fid = self._next_id("folder")
            self.folders[fid] = {"id": fid, "name": body["name"], "mimeType": body["mimeType"]}
            return httpx.Response(200, json=self.folders[fid])

        if path.startswith("/drive/v3/files/"):
            fid = path.rsplit("/", 1)[-1]
            f = self.files.get(fid)
            if f is None:
                return httpx.Response(404, json={"error": {"message": "not found"}})
            if method == "DELETE":
                self.files.pop(fid, None)
                return httpx.Response(204)
            if method == "GET":
                if request.url.params.get("alt") == "media":
                    payload = b"corrupted" if self.corrupt_download else f["data"]
                    return httpx.Response(200, content=payload)
                return httpx.Response(200, json={k: v for k, v in f.items() if k != "data"})

        return httpx.Response(404)


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    (root / "projects").mkdir(parents=True)
    (root / "company_settings.json").write_text(json.dumps({"company_name": "Fictional Floors"}))
    monkeypatch.setattr(config, "WORKSPACE_DIR", str(root))
    monkeypatch.setattr(store, "PROJECTS_DIR", root / "projects")
    monkeypatch.setattr(cloud_backup, "_sleep", lambda s: None)
    monkeypatch.setenv("OTP_CLOUD_BACKUP_SCHEDULER", "0")
    cloud_backup.forget_cache()

    drive = FakeDrive()
    monkeypatch.setattr(cloud_backup, "_transport", httpx.MockTransport(drive))

    auth = {"signed_in": False, "has_scope": False, "email": "ada@example.test", "source": "google_oauth"}

    def fake_summary():
        return {
            "signed_in": auth["signed_in"],
            "email": auth["email"] if auth["signed_in"] else "",
            "source": auth["source"],
            "drive_scope_granted": auth["has_scope"],
            "drive_backup_ready": auth["signed_in"] and auth["has_scope"],
        }

    def fake_drive_tok():
        if not auth["signed_in"]:
            return None, "Sign in with Google in Settings → Account & AI to use Google Drive Backup."
        if not auth["has_scope"]:
            return None, "Google Drive access (drive.file scope) is not granted. Reconnect Google in Settings → Account & AI."
        return "drive-token", None

    monkeypatch.setattr(google_ai_account, "account_summary", fake_summary)
    monkeypatch.setattr(google_ai_account, "has_drive_scope", lambda: auth["has_scope"])
    monkeypatch.setattr(google_ai_account, "get_drive_access_token", fake_drive_tok)

    client = TestClient(main.app)
    yield client, drive, auth, root
    cloud_backup.forget_cache()
    monkeypatch.setattr(cloud_backup, "_transport", None)


def _import_job(client, name="northside-office.otk"):
    r = client.post("/api/project-import/preview", files={"files": (name, (FIX / name).read_bytes(), "application/octet-stream")})
    assert r.status_code == 200, r.text
    c = client.post("/api/project-import/commit", json={"token": r.json()["token"]})
    assert c.status_code == 200, c.text
    return c.json()["projects"][0]["project_id"]


def test_signed_out_and_missing_drive_scope_return_structured_auth_errors(env):
    client, drive, auth, root = env
    s = client.get("/api/workspace/cloud-backup").json()
    assert s["available"] is True and s["provider"] == "google_drive"
    assert s["connected"] is False and s["needs_google_signin"] is True and s["needs_drive_scope"] is False
    r = client.post("/api/workspace/cloud-backup/run")
    assert r.status_code == 401 and r.json()["detail"]["code"] == "needs_google_signin"
    assert cloud_backup.tick() == "signed_out"
    assert drive.calls == [] and not (root / "cloud_backup" / "current.zip").exists()

    auth["signed_in"] = True
    auth["has_scope"] = False
    s2 = client.get("/api/workspace/cloud-backup").json()
    assert s2["connected"] is False and s2["needs_drive_scope"] is True and s2["needs_google_signin"] is False
    r2 = client.post("/api/workspace/cloud-backup/run")
    assert r2.status_code == 403 and r2.json()["detail"]["code"] == "needs_drive_scope"
    assert cloud_backup.tick() == "needs_drive_scope"
    assert drive.calls == []


def test_settings_endpoint_persists_enabled_nightly_hour_and_keep_count(env):
    client, drive, auth, root = env
    auth["signed_in"] = True
    auth["has_scope"] = True

    r = client.post("/api/workspace/cloud-backup/settings", json={"enabled": False, "nightly_hour": 4, "keep_count": 7})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] is False and body["nightly_hour"] == 4 and body["keep_count"] == 7
    assert body["active"] is False
    assert cloud_backup.tick() == "disabled"

    r2 = client.post("/api/workspace/cloud-backup/settings", json={"enabled": True, "nightly_hour": 3, "keep_count": 10})
    assert r2.status_code == 200 and r2.json()["active"] is True and r2.json()["keep_count"] == 10


def test_back_up_now_uploads_to_google_drive_and_restores_verified_copy(env, monkeypatch):
    client, drive, auth, root = env
    auth["signed_in"] = True
    auth["has_scope"] = True
    monkeypatch.setattr(cloud_backup, "CHUNK_BYTES", 2048)

    pid = _import_job(client)
    r = client.post("/api/workspace/cloud-backup/run")
    assert r.status_code == 202

    for _ in range(200):
        s = client.get("/api/workspace/cloud-backup").json()
        if not s["running"] and s["last_success"]:
            break
        time.sleep(0.05)

    assert s["last_success"] and s["error"] is None and s["phase"] == "idle"
    assert len(drive.folders) == 1
    assert list(drive.folders.values())[0]["name"] == "IBK-openBIM Backups"
    assert len(drive.files) == 1
    stored = list(drive.files.values())[0]
    assert drive.puts > 1
    assert hashlib.sha256(stored["data"]).hexdigest() == stored["appProperties"]["sha256"] == s["last_success"]["sha256"]
    assert s["remote"]["backups"][0]["id"] == stored["id"]
    assert not (root / "cloud_backup" / "current.zip").exists()

    z = zipfile.ZipFile(io.BytesIO(stored["data"]))
    manifest = json.loads(z.read("manifest.json"))
    assert any(n.startswith(f"workspace/projects/{pid}/") for n in z.namelist())
    for item in manifest["files"]:
        assert hashlib.sha256(z.read("workspace/" + item["path"])).hexdigest() == item["sha256"]

    # Verified restore preview from Google Drive
    rp = client.post("/api/workspace/restore/preview-cloud", json={"backup_id": stored["id"]})
    assert rp.status_code == 200, rp.text
    assert rp.json()["source"]["kind"] == "google_drive" and rp.json()["source"]["sha256"] == stored["appProperties"]["sha256"]

    # Corrupted download is refused before staging
    drive.corrupt_download = True
    bad = client.post("/api/workspace/restore/preview-cloud", json={"backup_id": stored["id"]})
    assert bad.status_code == 400 and "checksum" in bad.json()["detail"].lower()


def test_resumable_upload_recovers_after_network_drop_and_prunes_old_backups(env, monkeypatch):
    client, drive, auth, root = env
    auth["signed_in"] = True
    auth["has_scope"] = True
    monkeypatch.setattr(cloud_backup, "CHUNK_BYTES", 1024)
    _import_job(client)

    drive.fail_after_puts = 2
    state = cloud_backup.run_blocking("manual")
    assert state["phase"] == "failed" and state["error"]["code"] == "unreachable"
    assert state["upload"]["upload_url"] and (root / "cloud_backup" / "current.zip").is_file()
    spooled = (root / "cloud_backup" / "current.zip").read_bytes()

    drive.fail_after_puts = None
    state2 = cloud_backup.run_blocking("resume")
    assert state2["phase"] == "idle" and state2["error"] is None
    assert len(drive.files) == 1
    assert list(drive.files.values())[0]["data"] == spooled

    # Pruning keeps only keep_count newest backups
    cloud_backup.save_settings(keep_count=2)
    cloud_backup.run_blocking("manual")
    cloud_backup.run_blocking("manual")
    assert len(drive.files) == 2


def test_non_admin_cannot_access_cloud_backup_or_settings(env):
    client, drive, auth, root = env
    auth["signed_in"] = True
    auth["has_scope"] = True
    other = TestClient(main.app, base_url="http://127.0.0.1:8765")
    other.cookies.set("spline_session", users.make_token("Sam Estimator"))
    assert other.get("/api/workspace/cloud-backup").status_code in (401, 403)
    assert other.post("/api/workspace/cloud-backup/run").status_code in (401, 403)
    assert other.post("/api/workspace/cloud-backup/settings", json={"enabled": False}).status_code in (401, 403)


def test_is_due_respects_nightly_hour():
    now = datetime(2026, 12, 9, 3, 0, 0)
    assert cloud_backup.is_due({}, now) is True
    assert cloud_backup.is_due({"last_success": {"at": datetime(2026, 12, 9, 2, 30, 0).timestamp()}}, now) is False
