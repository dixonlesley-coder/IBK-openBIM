"""Tests for Milestone 9 Backend GitHub Releases Auto-Updater (github_updater.py)."""
from __future__ import annotations

import hashlib
import http.server
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import config
import github_updater
import main


@pytest.fixture(autouse=True)
def _reset_updater(monkeypatch, tmp_path):
    github_updater.reset_for_tests()
    monkeypatch.setenv("OTP_CACHE_DIR", str(tmp_path / "cache"))
    yield
    github_updater.reset_for_tests()


class _MockGitHubServer:
    def __init__(self, handler_fn):
        self.requests: list[tuple[str, dict[str, str]]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                status, headers, body = handler_fn(self.path, outer.requests)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def test_version_resolution(monkeypatch, tmp_path):
    monkeypatch.delenv("OTP_APP_VERSION", raising=False)
    conf_ver = json.loads((config.APP_DIR / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))["version"]
    assert github_updater.current_version() == conf_ver

    monkeypatch.setenv("OTP_APP_VERSION", "2.3.4")
    assert github_updater.current_version() == "2.3.4"
    assert config._resolve_version() == "2.3.4"

    monkeypatch.delenv("OTP_APP_VERSION", raising=False)
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "missing-app-dir")
    assert config._resolve_version() == "1.2.0"


def test_parse_semver_and_is_newer():
    assert github_updater.parse_semver("v1.2.0") == (1, 2, 0, 1, "")
    assert github_updater.parse_semver("1.2.0") == (1, 2, 0, 1, "")
    assert github_updater.parse_semver("1.2.0-beta.3") == (1, 2, 0, 0, "beta.3")
    assert github_updater.parse_semver("v2.0.1-rc.1+build.42") == (2, 0, 1, 0, "rc.1")
    assert github_updater.parse_semver("not-a-version") is None
    assert github_updater.parse_semver("1.2.0-") is None

    assert github_updater.parse_semver("1.2.0") > github_updater.parse_semver("1.2.0-beta.3")
    assert github_updater.parse_semver("1.2.1") > github_updater.parse_semver("1.2.0")

    assert github_updater.is_newer("v1.2.1", "1.2.0") is True
    assert github_updater.is_newer("1.2.0", "1.2.0-beta.3") is True
    assert github_updater.is_newer("1.2.0", "1.2.0") is False
    assert github_updater.is_newer("1.1.9", "1.2.0") is False
    # Prerelease ignored when current is stable unless include_prerelease=True
    assert github_updater.is_newer("1.3.0-beta.1", "1.2.0") is False
    assert github_updater.is_newer("1.3.0-beta.1", "1.2.0", include_prerelease=True) is True
    # Prerelease -> newer prerelease allowed when current is prerelease
    assert github_updater.is_newer("1.2.0-beta.10", "1.2.0-beta.3") is True
    assert github_updater.is_newer("1.2.0-beta.2", "1.2.0-beta.3") is False


def test_select_platform_asset_across_platforms(monkeypatch):
    assets = [
        {
            "name": "OpenTakeoff_1.3.0_x64-setup.exe",
            "size": 1001,
            "browser_download_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.3.0/OpenTakeoff_1.3.0_x64-setup.exe",
            "digest": "sha256:AAAA1111",
        },
        {
            "name": "OpenTakeoff_1.3.0_x64_en-US.msi",
            "size": 1002,
            "browser_download_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.3.0/OpenTakeoff_1.3.0_x64_en-US.msi",
            "digest": "sha256:BBBB2222",
        },
        {
            "name": "OpenTakeoff_1.3.0_arm64_en-US.msi",
            "size": 1003,
            "browser_download_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.3.0/OpenTakeoff_1.3.0_arm64_en-US.msi",
        },
        {
            "name": "OpenTakeoff_1.3.0_aarch64.dmg",
            "size": 2001,
            "browser_download_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.3.0/OpenTakeoff_1.3.0_aarch64.dmg",
            "digest": "sha256:CCCC3333",
        },
        {
            "name": "OpenTakeoff_1.3.0_x64.dmg",
            "size": 2002,
            "browser_download_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.3.0/OpenTakeoff_1.3.0_x64.dmg",
            "digest": "sha256:DDDD4444",
        },
        {
            "name": "OpenTakeoff_1.3.0_amd64.deb",
            "size": 3001,
            "browser_download_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.3.0/OpenTakeoff_1.3.0_amd64.deb",
            "digest": "sha256:EEEE5555",
        },
        {
            "name": "OpenTakeoff_1.3.0_amd64.AppImage",
            "size": 3002,
            "browser_download_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.3.0/OpenTakeoff_1.3.0_amd64.AppImage",
            "digest": "sha256:FFFF6666",
        },
        {
            "name": "OpenTakeoff_1.3.0_aarch64.AppImage",
            "size": 3003,
            "browser_download_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.3.0/OpenTakeoff_1.3.0_aarch64.AppImage",
        },
    ]

    # Windows x64 prefers -setup.exe
    win_x64 = github_updater.select_platform_asset(assets, sys_platform="win32", machine="AMD64")
    assert win_x64 is not None
    assert win_x64["name"] == "OpenTakeoff_1.3.0_x64-setup.exe"
    assert win_x64["size"] == 1001
    assert win_x64["sha256"] == "aaaa1111"

    # Windows fallback to .msi when no -setup.exe for arm64
    win_arm = github_updater.select_platform_asset(assets, sys_platform="win32", machine="arm64")
    assert win_arm is not None
    assert win_arm["name"] == "OpenTakeoff_1.3.0_arm64_en-US.msi"
    assert win_arm["sha256"] == ""

    # macOS arm64 & x86_64
    mac_arm = github_updater.select_platform_asset(assets, sys_platform="darwin", machine="arm64")
    assert mac_arm is not None and mac_arm["name"] == "OpenTakeoff_1.3.0_aarch64.dmg"
    mac_x64 = github_updater.select_platform_asset(assets, sys_platform="darwin", machine="x86_64")
    assert mac_x64 is not None and mac_x64["name"] == "OpenTakeoff_1.3.0_x64.dmg"

    # Linux AppImage vs deb
    lin_app = github_updater.select_platform_asset(assets, sys_platform="linux", machine="x86_64", appimage=True)
    assert lin_app is not None and lin_app["name"] == "OpenTakeoff_1.3.0_amd64.AppImage"

    real_exists = github_updater.os.path.exists
    monkeypatch.setattr(github_updater.os.path, "exists", lambda p: True if p == "/usr/bin/dpkg" else real_exists(p))
    lin_deb = github_updater.select_platform_asset(assets, sys_platform="linux", machine="x86_64", appimage=False)
    assert lin_deb is not None and lin_deb["name"] == "OpenTakeoff_1.3.0_amd64.deb"

    monkeypatch.setattr(github_updater.os.path, "exists", lambda p: False if p == "/usr/bin/dpkg" else real_exists(p))
    lin_no_dpkg = github_updater.select_platform_asset(assets, sys_platform="linux", machine="x86_64", appimage=False)
    assert lin_no_dpkg is not None and lin_no_dpkg["name"] == "OpenTakeoff_1.3.0_amd64.AppImage"

    lin_arm = github_updater.select_platform_asset(assets, sys_platform="linux", machine="aarch64", appimage=True)
    assert lin_arm is not None and lin_arm["name"] == "OpenTakeoff_1.3.0_aarch64.AppImage"


@pytest.mark.anonymous
def test_update_routes_require_auth():
    c = TestClient(main.app)
    assert c.get("/api/app/update/status").status_code == 401
    assert c.post("/api/app/update/check").status_code == 401
    assert c.post("/api/app/update/download").status_code == 401


def test_disabled_update_check_makes_zero_network_calls(monkeypatch):
    monkeypatch.setenv("OTP_DISABLE_UPDATE_CHECK", "1")
    monkeypatch.setenv("OTP_APP_VERSION", "1.2.0")
    monkeypatch.setenv("OTP_GITHUB_API_BASE", "http://127.0.0.1:9")  # unreachable port
    c = TestClient(main.app)
    r = c.get("/api/app/update/status")
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is False
    assert body["update_available"] is False
    assert body["current_version"] == "1.2.0"
    assert body["error"] is None


def test_status_and_check_caching_and_404(monkeypatch):
    mode = {"status": 200}
    release_payload = {
        "tag_name": "v1.4.0",
        "name": "OpenTakeoff v1.4.0",
        "html_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.4.0",
        "body": "Notes " + ("x" * 5000),
        "published_at": "2026-12-01T00:00:00Z",
        "assets": [
            {
                "name": "OpenTakeoff_1.4.0_amd64.AppImage",
                "size": 12345,
                "browser_download_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.4.0/OpenTakeoff_1.4.0_amd64.AppImage",
                "digest": "sha256:deadbeef",
            }
        ],
    }

    def handle(path, reqs):
        if mode["status"] == 404:
            return 404, {"Content-Type": "application/json"}, b'{"message":"Not Found"}'
        return 200, {"Content-Type": "application/json"}, json.dumps(release_payload).encode("utf-8")

    srv = _MockGitHubServer(handle)
    try:
        monkeypatch.setenv("OTP_DISABLE_UPDATE_CHECK", "0")
        monkeypatch.setenv("OTP_APP_VERSION", "1.2.0")
        monkeypatch.setenv("OTP_GITHUB_API_BASE", srv.base_url)
        monkeypatch.setenv("APPIMAGE", "1")
        monkeypatch.setattr(github_updater.sys, "platform", "linux")
        monkeypatch.setattr(github_updater.platform, "machine", lambda: "x86_64")

        c = TestClient(main.app)
        r1 = c.get("/api/app/update/status")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["enabled"] is True
        assert d1["update_available"] is True
        assert d1["latest_version"] == "1.4.0"
        assert d1["latest_tag"] == "v1.4.0"
        assert len(d1["release_notes"]) == 4000
        assert d1["asset"]["name"] == "OpenTakeoff_1.4.0_amd64.AppImage"
        assert len(srv.requests) == 1
        assert srv.requests[0][0] == "/repos/dixonlesley-coder/IBK-openBIM/releases/latest"
        assert srv.requests[0][1]["user-agent"] == "IBK-openBIM/1.2.0"

        # Cached within 900s
        r2 = c.get("/api/app/update/status")
        assert r2.status_code == 200
        assert len(srv.requests) == 1

        # POST /api/app/update/check forces refresh (and tests 404 handling)
        mode["status"] = 404
        r3 = c.post("/api/app/update/check")
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["update_available"] is False
        assert d3["error"]
        assert len(srv.requests) == 2
    finally:
        srv.close()


def test_download_requires_local_mode_and_trusted_url(monkeypatch):
    c = TestClient(main.app)
    monkeypatch.delenv("OTP_LOCAL", raising=False)
    r = c.post("/api/app/update/download")
    assert r.status_code == 403
    assert r.json()["detail"] == "local_only"

    # With local mode enabled, untrusted download URL is rejected
    def handle(path, reqs):
        payload = {
            "tag_name": "v1.5.0",
            "assets": [
                {
                    "name": "OpenTakeoff_1.5.0_amd64.AppImage",
                    "size": 10,
                    "browser_download_url": "https://evil.example/OpenTakeoff_1.5.0_amd64.AppImage",
                }
            ],
        }
        return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8")

    srv = _MockGitHubServer(handle)
    try:
        monkeypatch.setenv("OTP_LOCAL", "1")
        monkeypatch.setenv("SPLINE_SESSION_SECRET", "s" * 40)
        monkeypatch.setenv("OTP_SECRET_KEY", "k" * 40)
        monkeypatch.setenv("OTP_DISABLE_UPDATE_CHECK", "0")
        monkeypatch.setenv("OTP_APP_VERSION", "1.2.0")
        monkeypatch.setenv("OTP_GITHUB_API_BASE", srv.base_url)
        monkeypatch.delenv("OTP_UPDATE_ALLOW_TEST_URL", raising=False)
        monkeypatch.setenv("APPIMAGE", "1")
        monkeypatch.setattr(github_updater.sys, "platform", "linux")
        monkeypatch.setattr(github_updater.platform, "machine", lambda: "x86_64")

        r_bad = c.post("/api/app/update/download")
        assert r_bad.status_code == 400
        assert r_bad.json()["detail"] == "untrusted_download_url"
    finally:
        srv.close()


def _wait_download_done(timeout_s: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st = github_updater.current_download_status()
        if st["state"] in ("ready", "error"):
            return st
        time.sleep(0.02)
    raise AssertionError(f"download did not finish in {timeout_s}s: {github_updater.current_download_status()}")


def test_download_streaming_verifies_sha256_and_writes_pending_json(monkeypatch, tmp_path):
    installer_bytes = b"fake-installer-binary-payload-" * 500
    expected_sha = hashlib.sha256(installer_bytes).hexdigest()

    def handle(path, reqs):
        if path == "/repos/dixonlesley-coder/IBK-openBIM/releases/latest":
            payload = {
                "tag_name": "v1.6.0",
                "assets": [
                    {
                        "name": "OpenTakeoff_1.6.0_amd64.AppImage",
                        "size": len(installer_bytes),
                        "browser_download_url": f"{srv.base_url}/download/OpenTakeoff_1.6.0_amd64.AppImage",
                        "digest": f"sha256:{expected_sha}",
                    }
                ],
            }
            return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8")
        if path == "/download/OpenTakeoff_1.6.0_amd64.AppImage":
            return 200, {"Content-Type": "application/octet-stream"}, installer_bytes
        return 404, {}, b""

    srv = _MockGitHubServer(handle)
    try:
        monkeypatch.setenv("OTP_LOCAL", "1")
        monkeypatch.setenv("SPLINE_SESSION_SECRET", "s" * 40)
        monkeypatch.setenv("OTP_SECRET_KEY", "k" * 40)
        monkeypatch.setenv("OTP_DISABLE_UPDATE_CHECK", "0")
        monkeypatch.setenv("OTP_APP_VERSION", "1.2.0")
        monkeypatch.setenv("OTP_GITHUB_API_BASE", srv.base_url)
        monkeypatch.setenv("OTP_UPDATE_ALLOW_TEST_URL", "1")
        monkeypatch.setenv("APPIMAGE", "1")
        monkeypatch.setattr(github_updater.sys, "platform", "linux")
        monkeypatch.setattr(github_updater.platform, "machine", lambda: "x86_64")

        c = TestClient(main.app)
        r = c.post("/api/app/update/download")
        assert r.status_code == 200
        assert r.json()["state"] in ("downloading", "ready")

        final_st = _wait_download_done()
        assert final_st["state"] == "ready"
        assert final_st["percent"] == 100.0
        assert final_st["downloaded_bytes"] == len(installer_bytes)
        assert final_st["sha256"] == expected_sha

        updates_dir = Path(tmp_path / "cache" / "github-updates")
        final_file = updates_dir / "OpenTakeoff_1.6.0_amd64.AppImage"
        assert final_file.read_bytes() == installer_bytes
        assert not (updates_dir / "OpenTakeoff_1.6.0_amd64.AppImage.part").exists()

        pending = json.loads((updates_dir / "pending.json").read_text(encoding="utf-8"))
        assert pending == {
            "version": "1.6.0",
            "filename": "OpenTakeoff_1.6.0_amd64.AppImage",
            "size": len(installer_bytes),
            "sha256": expected_sha,
        }
    finally:
        srv.close()


def test_download_rejects_tampered_sha256_and_size_mismatch(monkeypatch, tmp_path):
    installer_bytes = b"tampered-bytes-12345"
    wrong_sha = "0" * 64

    def handle_bad_sha(path, reqs):
        if path.endswith("/releases/latest"):
            payload = {
                "tag_name": "v1.6.1",
                "assets": [
                    {
                        "name": "OpenTakeoff_1.6.1_amd64.AppImage",
                        "size": len(installer_bytes),
                        "browser_download_url": f"{srv.base_url}/download/bad.AppImage",
                        "digest": f"sha256:{wrong_sha}",
                    }
                ],
            }
            return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8")
        return 200, {"Content-Type": "application/octet-stream"}, installer_bytes

    srv = _MockGitHubServer(handle_bad_sha)
    try:
        monkeypatch.setenv("OTP_LOCAL", "1")
        monkeypatch.setenv("SPLINE_SESSION_SECRET", "s" * 40)
        monkeypatch.setenv("OTP_SECRET_KEY", "k" * 40)
        monkeypatch.setenv("OTP_DISABLE_UPDATE_CHECK", "0")
        monkeypatch.setenv("OTP_APP_VERSION", "1.2.0")
        monkeypatch.setenv("OTP_GITHUB_API_BASE", srv.base_url)
        monkeypatch.setenv("OTP_UPDATE_ALLOW_TEST_URL", "1")
        monkeypatch.setenv("APPIMAGE", "1")
        monkeypatch.setattr(github_updater.sys, "platform", "linux")
        monkeypatch.setattr(github_updater.platform, "machine", lambda: "x86_64")

        c = TestClient(main.app)
        assert c.post("/api/app/update/download").status_code == 200
        st = _wait_download_done()
        assert st["state"] == "error"
        assert "sha256_mismatch" in (st["error"] or "")

        updates_dir = Path(tmp_path / "cache" / "github-updates")
        assert not (updates_dir / "OpenTakeoff_1.6.1_amd64.AppImage").exists()
        assert not (updates_dir / "OpenTakeoff_1.6.1_amd64.AppImage.part").exists()
        assert not (updates_dir / "pending.json").exists()
    finally:
        srv.close()

    # Now test size mismatch
    github_updater.reset_for_tests()

    def handle_bad_size(path, reqs):
        if path.endswith("/releases/latest"):
            payload = {
                "tag_name": "v1.6.2",
                "assets": [
                    {
                        "name": "OpenTakeoff_1.6.2_amd64.AppImage",
                        "size": len(installer_bytes) + 100,
                        "browser_download_url": f"{srv2.base_url}/download/short.AppImage",
                    }
                ],
            }
            return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8")
        return 200, {"Content-Type": "application/octet-stream"}, installer_bytes

    srv2 = _MockGitHubServer(handle_bad_size)
    try:
        monkeypatch.setenv("OTP_GITHUB_API_BASE", srv2.base_url)
        c = TestClient(main.app)
        assert c.post("/api/app/update/download").status_code == 200
        st = _wait_download_done()
        assert st["state"] == "error"
        assert "size_mismatch" in (st["error"] or "")
        updates_dir = Path(tmp_path / "cache" / "github-updates")
        assert not (updates_dir / "OpenTakeoff_1.6.2_amd64.AppImage").exists()
        assert not (updates_dir / "pending.json").exists()
    finally:
        srv2.close()
