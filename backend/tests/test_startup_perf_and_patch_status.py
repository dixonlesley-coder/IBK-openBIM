"""Tests for backend cold startup lazy imports, OTP_STATIC_DIR, optional deps, and Rust delta patch-status bridge."""
from __future__ import annotations

import asyncio
import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import config
import github_updater
import main

BACKEND_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = BACKEND_DIR.parent


@pytest.fixture(autouse=True)
def _reset_updater_state(monkeypatch, tmp_path):
    github_updater.reset_for_tests()
    monkeypatch.setenv("OTP_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("OTP_DESKTOP", raising=False)
    yield
    github_updater.reset_for_tests()


class _MockServer:
    def __init__(self, handler_fn):
        self.requests: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append(self.path)
                status, headers, body = handler_fn(self.path)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _write_patch_status(cache_dir: Path, payload: dict | str) -> Path:
    path = cache_dir / "github-updates" / "patch-status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return path


# ── 1. Cold startup lazy-import guarantees ──────────────────────────────────


def test_import_main_does_not_eagerly_load_heavy_libraries():
    """Subprocess check: `import main` must NOT pull heavy optional/export/BIM libs into sys.modules."""
    forbidden = (
        "ifcopenshell",
        "trimesh",
        "scipy",
        "openpyxl",
        "reportlab",
        "cv2",
        "onnxruntime",
        "weasyprint",
        "boto3",
    )
    code = (
        "import json, sys, main\n"
        f"forbidden = {list(forbidden)!r}\n"
        "loaded = [m for m in forbidden if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules)]\n"
        "print(json.dumps({'loaded': loaded, 'routes': len(main.app.routes)}))\n"
    )
    env = dict(os.environ, OTP_CHAT_WARM="0")
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["loaded"] == [], f"Heavy modules eagerly loaded on import main: {out['loaded']}"
    assert out["routes"] > 50


def test_mep_ifc_pep562_lazy_exports():
    """Importing mep_ifc lazily exposes __all__ without loading ifcopenshell/trimesh/scipy/reportlab."""
    code = (
        "import json, sys, mep_ifc\n"
        "heavy = ['ifcopenshell', 'trimesh', 'scipy', 'reportlab', 'numpy']\n"
        "before = [m for m in heavy if m in sys.modules]\n"
        "has_all = 'export_mep_ifc' in mep_ifc.__all__ and 'load_obstacles' in mep_ifc.__all__\n"
        "from mep_ifc import load_obstacles, STRUCTURAL_IFC_CLASSES\n"
        "after_meta = [m for m in heavy if m in sys.modules]\n"
        "print(json.dumps({'before': before, 'has_all': has_all, 'after_meta': after_meta, "
        "'ok_cls': 'IfcBeam' in STRUCTURAL_IFC_CLASSES, 'callable': callable(load_obstacles)}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["before"] == []
    assert out["after_meta"] == []
    assert out["has_all"] is True
    assert out["ok_cls"] is True
    assert out["callable"] is True


def test_chat_warm_startup_is_deferred_in_daemon_timer(monkeypatch):
    captured = []

    class _FakeTimer:
        def __init__(self, interval, fn):
            self.interval = interval
            self.fn = fn
            self.name = ""
            self.daemon = False
            self.started = False
            captured.append(self)

        def start(self):
            self.started = True

    monkeypatch.setenv("OTP_CHAT_WARM", "1")
    monkeypatch.setattr(main.threading, "Timer", _FakeTimer)
    asyncio.run(main._start_chat_warm())
    assert len(captured) == 1
    assert captured[0].interval == pytest.approx(4.0)
    assert captured[0].daemon is True
    assert captured[0].started is True


# ── 2. OTP_STATIC_DIR override, _ui_bundle regex, and immutable /assets/* ───


def test_otp_static_dir_override_and_immutable_assets(tmp_path):
    """OTP_STATIC_DIR resolves STATIC_DIR, matches both main-*.js & index-*.js, and caches /assets/* immutably."""
    static_dir = tmp_path / "patched_frontend_static"
    assets_dir = static_dir / "assets"
    assets_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text(
        '<!doctype html><html><script type="module" src="/assets/main-deadbeef.js"></script></html>',
        encoding="utf-8",
    )
    (assets_dir / "main-deadbeef.js").write_text("console.log('patched-v17');", encoding="utf-8")

    code = (
        "import json\n"
        "from fastapi.testclient import TestClient\n"
        "import config, main\n"
        "c = TestClient(main.app)\n"
        "r_asset = c.get('/assets/main-deadbeef.js')\n"
        "r_index = c.get('/')\n"
        "print(json.dumps({\n"
        "    'config_static': str(config.STATIC_DIR),\n"
        "    'main_static': str(main.STATIC_DIR),\n"
        "    'ui_bundle': main._ui_bundle(),\n"
        "    'asset_status': r_asset.status_code,\n"
        "    'asset_cc': r_asset.headers.get('cache-control'),\n"
        "    'asset_body': r_asset.text,\n"
        "    'index_status': r_index.status_code,\n"
        "    'index_cc': r_index.headers.get('cache-control'),\n"
        "}))\n"
    )
    env = dict(os.environ, OTP_STATIC_DIR=str(static_dir), OTP_CHAT_WARM="0")
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert Path(out["config_static"]) == static_dir.resolve()
    assert Path(out["main_static"]) == static_dir.resolve()
    assert out["ui_bundle"] == "main-deadbeef.js"
    assert out["asset_status"] == 200
    assert out["asset_cc"] == "public, max-age=31536000, immutable"
    assert "patched-v17" in out["asset_body"]
    assert out["index_status"] == 200
    assert out["index_cc"] == "no-cache"


def test_otp_static_dir_falls_back_when_missing_and_ui_bundle_matches_both(tmp_path, monkeypatch):
    monkeypatch.setenv("OTP_STATIC_DIR", str(tmp_path / "does-not-exist"))
    assert config._resolve_static_dir() == config.BACKEND_DIR / "static"

    monkeypatch.setenv("OTP_STATIC_DIR", str(tmp_path))
    assert config._resolve_static_dir() == tmp_path.resolve()

    monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
    (tmp_path / "index.html").write_text('<script src="/assets/index-112233.js"></script>', encoding="utf-8")
    assert main._ui_bundle() == "index-112233.js"
    (tmp_path / "index.html").write_text('<script src="/assets/main-445566.js"></script>', encoding="utf-8")
    assert main._ui_bundle() == "main-445566.js"


# ── 3. Lean desktop optional dependency safety ──────────────────────────────


def test_regions_gracefully_handles_missing_cv2(monkeypatch):
    from project_record import regions

    monkeypatch.setitem(sys.modules, "cv2", None)
    fake_ink = SimpleNamespace(W=100.0, H=100.0, segs=[[0, 0, 10, 10]], lum=[0])
    assert regions.build(fake_ink, []) is None

    import numpy as np

    lv = regions._Level(np.zeros((10, 10), dtype=np.int32), np.array([[0, 0, 10, 10, 100]]), 0.0, 1.0)
    sr = regions.SheetRegions([lv], 10.0, 10.0, 1.0)
    assert sr.rings(0, 0) == []


def test_health_probe_marks_rapidocr_optional_when_absent():
    code = (
        "import sys\n"
        "sys.modules['rapidocr_onnxruntime'] = None\n"
        "from backend.reading.sidecar.health_probe import main\n"
        "main()\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    report = json.loads(proc.stdout)
    rapid = report["libraries"]["rapidocr_onnxruntime"]
    assert rapid["imports_ok"] is False
    assert rapid["optional"] is True
    assert rapid["status"] == "optional_not_installed"
    required_ok = all(
        info.get("imports_ok", False)
        for name, info in report["libraries"].items()
        if name != "rapidocr_onnxruntime"
    )
    assert report["ok"] is required_ok


# ── 4. Unified Rust delta patch-status.json bridge in github_updater.py ─────


def test_desktop_patch_status_ready_and_no_duplicate_download(monkeypatch, tmp_path):
    cache_dir = tmp_path / "cache"
    _write_patch_status(
        cache_dir,
        {
            "schema": "ibk.patch_status.v1",
            "state": "ready",
            "current_version": "1.6.0",
            "latest_version": "1.7.0",
            "patch_mode": "delta",
            "changed_layers": ["app_code", "frontend_static"],
            "download_bytes": 3_400_000,
            "total_bytes": 3_400_000,
            "percent": 100.0,
            "ready_version": "1.7.0",
            "notes": "Fast delta update!",
            "release_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.7.0",
            "checked_at": 1765644600,
            "error": None,
        },
    )

    monkeypatch.setenv("OTP_DESKTOP", "1")
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("SPLINE_SESSION_SECRET", "s" * 40)
    monkeypatch.setenv("OTP_SECRET_KEY", "k" * 40)
    monkeypatch.setenv("OTP_DISABLE_UPDATE_CHECK", "0")
    monkeypatch.setenv("OTP_APP_VERSION", "1.6.0")
    # Unreachable GitHub API proves ZERO duplicate network calls happen when patch-status.json is valid.
    monkeypatch.setenv("OTP_GITHUB_API_BASE", "http://127.0.0.1:9")

    c = TestClient(main.app)
    r = c.get("/api/app/update/status")
    assert r.status_code == 200
    body = r.json()
    assert body["desktop"] is True
    assert body["update_available"] is True
    assert body["state"] == "ready"
    assert body["patch_mode"] == "delta"
    assert body["changed_layers"] == ["app_code", "frontend_static"]
    assert body["latest_version"] == "1.7.0"
    assert body["ready_version"] == "1.7.0"
    assert body["download_bytes"] == 3_400_000
    assert body["total_bytes"] == 3_400_000
    assert body["percent"] == 100.0
    assert body["notes"] == "Fast delta update!"
    assert body["release_notes"] == "Fast delta update!"
    assert body["release_url"] == "https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.7.0"
    assert body["error"] is None
    assert body["download"]["state"] == "ready"
    assert body["download"]["downloaded_bytes"] == 3_400_000
    assert body["download"]["total_bytes"] == 3_400_000
    assert body["download"]["percent"] == 100.0
    assert body["download"]["version"] == "1.7.0"
    assert body["patch_status"]["schema"] == "ibk.patch_status.v1"

    # POST /api/app/update/download must NOT kick off a duplicate Python full-installer download!
    r_dl = c.post("/api/app/update/download")
    assert r_dl.status_code == 200
    dl = r_dl.json()
    assert dl["state"] == "ready"
    assert dl["version"] == "1.7.0"
    assert dl["total_bytes"] == 3_400_000


def test_desktop_patch_status_downloading_and_error_states(monkeypatch, tmp_path):
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("OTP_DESKTOP", "1")
    monkeypatch.setenv("OTP_DISABLE_UPDATE_CHECK", "0")
    monkeypatch.setenv("OTP_APP_VERSION", "1.6.0")
    monkeypatch.setenv("OTP_GITHUB_API_BASE", "http://127.0.0.1:9")

    _write_patch_status(
        cache_dir,
        {
            "schema": "ibk.patch_status.v1",
            "state": "downloading",
            "current_version": "1.6.0",
            "latest_version": "1.7.0",
            "patch_mode": "delta",
            "changed_layers": ["app_code"],
            "download_bytes": 1_200_000,
            "total_bytes": 2_400_000,
            "percent": 50.0,
            "ready_version": None,
            "notes": "",
            "release_url": None,
            "checked_at": 1765644600,
            "error": None,
        },
    )
    c = TestClient(main.app)
    d1 = c.get("/api/app/update/status").json()
    assert d1["state"] == "downloading"
    assert d1["update_available"] is True
    assert d1["download"]["state"] == "downloading"
    assert d1["download"]["percent"] == 50.0
    assert d1["download"]["downloaded_bytes"] == 1_200_000

    _write_patch_status(
        cache_dir,
        {
            "schema": "ibk.patch_status.v1",
            "state": "error",
            "current_version": "1.6.0",
            "latest_version": "1.7.0",
            "patch_mode": "delta",
            "changed_layers": [],
            "download_bytes": 0,
            "total_bytes": 0,
            "percent": 0.0,
            "ready_version": None,
            "notes": "",
            "release_url": None,
            "checked_at": 1765644601,
            "error": "signature verification failed",
        },
    )
    d2 = c.get("/api/app/update/status").json()
    assert d2["state"] == "error"
    assert d2["error"] == "signature verification failed"
    assert d2["download"]["state"] == "error"
    assert d2["download"]["error"] == "signature verification failed"


def test_desktop_malformed_and_stale_patch_status_falls_back_cleanly(monkeypatch, tmp_path):
    cache_dir = tmp_path / "cache"
    release_payload = {
        "tag_name": "v1.8.0",
        "name": "v1.8.0",
        "html_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.8.0",
        "body": "Fallback GitHub check",
        "assets": [],
    }
    srv = _MockServer(lambda _p: (200, {"Content-Type": "application/json"}, json.dumps(release_payload).encode()))
    try:
        monkeypatch.setenv("OTP_DESKTOP", "1")
        monkeypatch.setenv("OTP_DISABLE_UPDATE_CHECK", "0")
        monkeypatch.setenv("OTP_APP_VERSION", "1.7.0")
        monkeypatch.setenv("OTP_GITHUB_API_BASE", srv.base_url)

        # 1. Corrupt JSON -> ignored, falls back to GitHub API check
        _write_patch_status(cache_dir, "{not valid json")
        c = TestClient(main.app)
        r1 = c.get("/api/app/update/status")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["latest_version"] == "1.8.0"
        assert d1["update_available"] is True
        assert "patch_status" not in d1
        assert len(srv.requests) == 1

        # 2. Wrong schema -> ignored
        github_updater.reset_for_tests()
        _write_patch_status(cache_dir, {"schema": "wrong.v0", "state": "ready", "ready_version": "9.9.9"})
        assert github_updater.read_patch_status("1.7.0") is None

        # 3. Stale patch-status.json from older version already applied -> ignored
        _write_patch_status(
            cache_dir,
            {
                "schema": "ibk.patch_status.v1",
                "state": "ready",
                "current_version": "1.6.0",
                "latest_version": "1.7.0",
                "ready_version": "1.7.0",
                "patch_mode": "delta",
                "changed_layers": ["app_code"],
            },
        )
        assert github_updater.read_patch_status("1.7.0") is None
    finally:
        srv.close()


def test_non_desktop_mode_ignores_patch_status_json(monkeypatch, tmp_path):
    cache_dir = tmp_path / "cache"
    _write_patch_status(
        cache_dir,
        {
            "schema": "ibk.patch_status.v1",
            "state": "ready",
            "current_version": "1.6.0",
            "latest_version": "1.7.0",
            "patch_mode": "delta",
            "changed_layers": ["app_code"],
            "download_bytes": 100,
            "total_bytes": 100,
            "percent": 100.0,
            "ready_version": "1.7.0",
            "notes": "Should be ignored outside desktop mode",
            "release_url": None,
            "checked_at": 1765644600,
            "error": None,
        },
    )
    release_payload = {
        "tag_name": "v1.6.0",
        "name": "v1.6.0",
        "html_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.6.0",
        "body": "Server release",
        "assets": [],
    }
    srv = _MockServer(lambda _p: (200, {"Content-Type": "application/json"}, json.dumps(release_payload).encode()))
    try:
        monkeypatch.setenv("OTP_DESKTOP", "0")
        monkeypatch.setenv("OTP_DISABLE_UPDATE_CHECK", "0")
        monkeypatch.setenv("OTP_APP_VERSION", "1.6.0")
        monkeypatch.setenv("OTP_GITHUB_API_BASE", srv.base_url)

        c = TestClient(main.app)
        r = c.get("/api/app/update/status")
        assert r.status_code == 200
        body = r.json()
        assert body["desktop"] is False
        assert body["update_available"] is False
        assert body["latest_version"] == "1.6.0"
        assert "patch_status" not in body
        assert "patch_mode" not in body
        assert len(srv.requests) == 1
    finally:
        srv.close()
