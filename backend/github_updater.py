"""GitHub Releases auto-updater for OpenTakeoff / IBK-openBIM.

Checks ``https://api.github.com/repos/<owner>/<repo>/releases/latest`` (cached for
900 s), picks the platform installer asset (Windows .exe/.msi, macOS .dmg,
Linux .AppImage/.deb), and — in local desktop mode — streams and verifies the
installer into ``<cache>/github-updates/`` with a ``pending.json`` manifest for
the desktop shell's ``/__otp_desktop/install-downloaded-update`` handler.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException

import config
import durable
import local_mode
from deps import require_auth

log = logging.getLogger("spline.github_updater")

DEFAULT_REPO = "dixonlesley-coder/IBK-openBIM"
CACHE_TTL_S = 900.0
_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

router = APIRouter()

_CACHE_LOCK = threading.Lock()
_FETCH_LOCK = threading.Lock()
_DOWNLOAD_LOCK = threading.Lock()

_cache_ts: float = 0.0
_cache_key: tuple[str, str, str] | None = None
_cache_result: dict | None = None

_download_gen: int = 0
_download_state: dict = {
    "state": "idle",
    "version": None,
    "filename": None,
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "percent": 0.0,
    "path": None,
    "sha256": None,
    "error": None,
}


def _idle_download() -> dict:
    return {
        "state": "idle",
        "version": None,
        "filename": None,
        "downloaded_bytes": 0,
        "total_bytes": 0,
        "percent": 0.0,
        "path": None,
        "sha256": None,
        "error": None,
    }


def reset_for_tests() -> None:
    global _cache_ts, _cache_key, _cache_result, _download_gen, _download_state
    with _CACHE_LOCK:
        _cache_ts = 0.0
        _cache_key = None
        _cache_result = None
    with _DOWNLOAD_LOCK:
        _download_gen += 1
        _download_state = _idle_download()


def _repo() -> str:
    return os.getenv("OTP_UPDATE_REPO", "").strip() or DEFAULT_REPO


def _api_base() -> str:
    return os.getenv("OTP_GITHUB_API_BASE", "https://api.github.com").strip().rstrip("/") or "https://api.github.com"


def _updates_dir() -> Path:
    cache_dir = os.getenv("OTP_CACHE_DIR", "").strip()
    if cache_dir:
        return Path(cache_dir) / "github-updates"
    ws = os.getenv("SPLINE_WORKSPACE", "").strip()
    if ws:
        return Path(ws) / ".cache" / "github-updates"
    return config.WORKSPACE_DIR / ".cache" / "github-updates"


def current_version() -> str:
    env_ver = os.getenv("OTP_APP_VERSION", "").strip()
    if env_ver:
        return env_ver
    try:
        conf = config.APP_DIR / "desktop" / "src-tauri" / "tauri.conf.json"
        data = json.loads(conf.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            ver = str(data.get("version") or "").strip()
            if ver:
                return ver
    except (OSError, ValueError, TypeError):
        pass
    return config.VERSION


def parse_semver(tag_or_ver: str) -> tuple[int, int, int, int, str] | None:
    s = (tag_or_ver or "").strip()
    if not s:
        return None
    if s[0] in ("v", "V"):
        s = s[1:]
    s = s.split("+", 1)[0]
    core, sep, pre = s.partition("-")
    m = _SEMVER_RE.fullmatch(core)
    if not m:
        return None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if sep:
        pre = pre.strip()
        if not pre:
            return None
        return (major, minor, patch, 0, pre)
    return (major, minor, patch, 1, "")


def _compare_prerelease(a: str, b: str) -> int:
    pa = a.split(".")
    pb = b.split(".")
    for x, y in zip(pa, pb):
        x_num = x.isdigit()
        y_num = y.isdigit()
        if x_num and y_num:
            xi, yi = int(x), int(y)
            if xi != yi:
                return 1 if xi > yi else -1
        elif x_num != y_num:
            return -1 if x_num else 1
        elif x != y:
            return 1 if x > y else -1
    if len(pa) != len(pb):
        return 1 if len(pa) > len(pb) else -1
    return 0


def is_newer(latest: str, current: str, include_prerelease: bool = False) -> bool:
    p_latest = parse_semver(latest)
    p_current = parse_semver(current)
    if p_latest is None or p_current is None:
        return False
    if p_latest[3] == 0 and not (p_current[3] == 0 or include_prerelease):
        return False
    if p_latest[:4] != p_current[:4]:
        return p_latest[:4] > p_current[:4]
    if p_latest[3] == 0 and p_current[3] == 0:
        return _compare_prerelease(p_latest[4], p_current[4]) > 0
    return False


def _asset_arch_rank(name_l: str, is_arm64: bool, is_x64: bool) -> int | None:
    has_arm64 = "arm64" in name_l or "aarch64" in name_l
    has_x64 = "x64" in name_l or "x86_64" in name_l or "amd64" in name_l
    if is_arm64:
        if has_arm64:
            return 0
        if has_x64:
            return None
        return 1
    if is_x64:
        if has_x64:
            return 0
        if has_arm64:
            return None
        return 1
    return 1 if not (has_arm64 or has_x64) else 2


def _extract_asset(asset: dict) -> dict:
    digest = str(asset.get("digest") or "").strip()
    sha256 = digest[len("sha256:"):].strip().lower() if digest.lower().startswith("sha256:") else ""
    try:
        size = int(asset.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return {
        "name": str(asset.get("name") or ""),
        "size": size,
        "download_url": str(asset.get("browser_download_url") or ""),
        "sha256": sha256,
    }


def select_platform_asset(
    assets: list[dict],
    sys_platform: str | None = None,
    machine: str | None = None,
    appimage: bool | None = None,
) -> dict | None:
    if not assets:
        return None
    plat = (sys_platform or sys.platform).lower()
    arch = (machine or platform.machine()).lower()
    use_appimage = bool(os.getenv("APPIMAGE")) if appimage is None else bool(appimage)

    is_arm64 = arch in ("arm64", "aarch64")
    is_x64 = arch in ("x86_64", "amd64", "x64")

    candidates: list[tuple[tuple[int, int, str], dict]] = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        if not name or not url:
            continue
        name_l = name.lower()
        arch_rank = _asset_arch_rank(name_l, is_arm64, is_x64)
        if arch_rank is None:
            continue

        fmt_rank: int | None = None
        if plat.startswith("win"):
            if name_l.endswith("-setup.exe"):
                fmt_rank = 0
            elif name_l.endswith(".msi"):
                fmt_rank = 1
        elif plat == "darwin":
            if name_l.endswith(".dmg"):
                fmt_rank = 0
        elif plat.startswith("linux"):
            has_dpkg = os.path.exists("/usr/bin/dpkg")
            if use_appimage:
                if name_l.endswith(".appimage"):
                    fmt_rank = 0
                elif name_l.endswith(".deb") and has_dpkg:
                    fmt_rank = 1
            elif has_dpkg:
                if name_l.endswith(".deb"):
                    fmt_rank = 0
                elif name_l.endswith(".appimage"):
                    fmt_rank = 1
            else:
                if name_l.endswith(".appimage"):
                    fmt_rank = 0
                elif name_l.endswith(".deb"):
                    fmt_rank = 1

        if fmt_rank is not None:
            candidates.append(((fmt_rank, arch_rank, name_l), asset))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return _extract_asset(candidates[0][1])


def current_download_status() -> dict:
    with _DOWNLOAD_LOCK:
        return dict(_download_state)


def _format_semver_str(parsed: tuple[int, int, int, int, str]) -> str:
    major, minor, patch, is_stable, pre = parsed
    base = f"{major}.{minor}.{patch}"
    return base if is_stable else f"{base}-{pre}"


def _base_status(*, enabled: bool, repo: str, cur: str, err: str | None = None, ts: float | None = None) -> dict:
    return {
        "enabled": enabled,
        "desktop": os.getenv("OTP_DESKTOP") == "1",
        "local": local_mode.enabled(),
        "repo": repo,
        "current_version": cur,
        "latest_version": None,
        "latest_tag": None,
        "update_available": False,
        "release_url": None,
        "release_name": None,
        "release_notes": "",
        "published_at": None,
        "asset": None,
        "download": current_download_status(),
        "checked_at": ts,
        "error": err,
    }


def check_for_updates(force: bool = False) -> dict:
    global _cache_ts, _cache_key, _cache_result
    repo = _repo()
    cur = current_version()
    api_base = _api_base()

    if os.getenv("OTP_DISABLE_UPDATE_CHECK") == "1" and not force:
        return _base_status(enabled=False, repo=repo, cur=cur)

    key = (repo, cur, api_base)
    now = time.time()
    if not force:
        with _CACHE_LOCK:
            if _cache_result is not None and _cache_key == key and (now - _cache_ts) < CACHE_TTL_S:
                res = dict(_cache_result)
                res["desktop"] = os.getenv("OTP_DESKTOP") == "1"
                res["local"] = local_mode.enabled()
                res["download"] = current_download_status()
                return res

    with _FETCH_LOCK:
        if not force:
            now = time.time()
            with _CACHE_LOCK:
                if _cache_result is not None and _cache_key == key and (now - _cache_ts) < CACHE_TTL_S:
                    res = dict(_cache_result)
                    res["desktop"] = os.getenv("OTP_DESKTOP") == "1"
                    res["local"] = local_mode.enabled()
                    res["download"] = current_download_status()
                    return res

        url = f"{api_base}/repos/{repo}/releases/latest"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"IBK-openBIM/{cur}",
        }
        ts = time.time()
        try:
            with httpx.Client(timeout=8.0, follow_redirects=True) as client:
                resp = client.get(url, headers=headers)
            if resp.status_code == 404:
                result = _base_status(enabled=True, repo=repo, cur=cur, err="no_releases", ts=ts)
            elif resp.status_code >= 400:
                result = _base_status(enabled=True, repo=repo, cur=cur, err=f"GitHub API HTTP {resp.status_code}", ts=ts)
            else:
                data = resp.json()
                if not isinstance(data, dict):
                    result = _base_status(enabled=True, repo=repo, cur=cur, err="invalid_release_payload", ts=ts)
                else:
                    tag = str(data.get("tag_name") or "").strip()
                    parsed = parse_semver(tag)
                    latest_ver = _format_semver_str(parsed) if parsed else (tag.lstrip("vV") or None)
                    update_avail = bool(latest_ver and is_newer(latest_ver, cur))
                    assets = data.get("assets")
                    selected = select_platform_asset(assets) if isinstance(assets, list) else None
                    body = str(data.get("body") or "")
                    result = {
                        "enabled": True,
                        "desktop": os.getenv("OTP_DESKTOP") == "1",
                        "local": local_mode.enabled(),
                        "repo": repo,
                        "current_version": cur,
                        "latest_version": latest_ver,
                        "latest_tag": tag or None,
                        "update_available": update_avail,
                        "release_url": str(data.get("html_url") or "") or None,
                        "release_name": str(data.get("name") or tag or "") or None,
                        "release_notes": body[:4000],
                        "published_at": str(data.get("published_at") or "") or None,
                        "asset": selected,
                        "download": current_download_status(),
                        "checked_at": ts,
                        "error": None,
                    }
        except Exception as exc:
            log.warning("github update check failed: %s", exc)
            result = _base_status(enabled=True, repo=repo, cur=cur, err=str(exc), ts=ts)

        with _CACHE_LOCK:
            _cache_ts = ts
            _cache_key = key
            _cache_result = dict(result)
        return dict(result)


def start_startup_check() -> None:
    if os.getenv("OTP_DISABLE_UPDATE_CHECK") == "1" or not local_mode.enabled():
        return
    threading.Thread(
        target=check_for_updates,
        kwargs={"force": False},
        name="github-update-check",
        daemon=True,
    ).start()


def _allowed_download_url(url: str, repo: str) -> bool:
    parsed = urlparse(url)
    if parsed.username is not None or parsed.password is not None:
        return False
    if os.getenv("OTP_UPDATE_ALLOW_TEST_URL") == "1":
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host == "github.com" and parsed.path.startswith(f"/{repo}/releases/download/"):
        return True
    if host == "objects.githubusercontent.com":
        return True
    return False


def _valid_filename(name: str) -> bool:
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name or ".." in name:
        return False
    return True


def _write_pending_manifest(updates_dir: Path, payload: dict) -> None:
    updates_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".pending-", suffix=".json", dir=updates_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        durable.replace(tmp, updates_dir / "pending.json")
    finally:
        Path(tmp).unlink(missing_ok=True)


def _download_worker(
    *,
    gen: int,
    download_url: str,
    filename: str,
    expected_size: int,
    expected_sha256: str,
    latest_version: str,
    updates_dir: Path,
    user_agent: str,
) -> None:
    part_path = updates_dir / f"{filename}.part"
    final_path = updates_dir / filename
    try:
        updates_dir.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        downloaded = 0
        total = expected_size
        with httpx.Client(timeout=httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=10.0), follow_redirects=True) as client:
            with client.stream("GET", download_url, headers={"User-Agent": user_agent}) as resp:
                resp.raise_for_status()
                if total <= 0:
                    try:
                        total = int(resp.headers.get("content-length") or 0)
                    except ValueError:
                        total = 0
                with open(part_path, "wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        pct = round(min(100.0, downloaded * 100.0 / total), 1) if total > 0 else 0.0
                        with _DOWNLOAD_LOCK:
                            if _download_gen != gen:
                                part_path.unlink(missing_ok=True)
                                return
                            _download_state["downloaded_bytes"] = downloaded
                            _download_state["total_bytes"] = total
                            _download_state["percent"] = pct
                    fh.flush()
                    os.fsync(fh.fileno())

        if expected_size > 0 and downloaded != expected_size:
            part_path.unlink(missing_ok=True)
            with _DOWNLOAD_LOCK:
                if _download_gen == gen:
                    _download_state.update({
                        "state": "error",
                        "downloaded_bytes": downloaded,
                        "total_bytes": expected_size,
                        "error": f"size_mismatch: expected {expected_size}, got {downloaded}",
                    })
            return

        actual_sha256 = hasher.hexdigest()
        if expected_sha256 and actual_sha256 != expected_sha256.lower():
            part_path.unlink(missing_ok=True)
            with _DOWNLOAD_LOCK:
                if _download_gen == gen:
                    _download_state.update({
                        "state": "error",
                        "downloaded_bytes": downloaded,
                        "total_bytes": total or downloaded,
                        "error": f"sha256_mismatch: expected {expected_sha256.lower()}, got {actual_sha256}",
                    })
            return

        durable.replace(part_path, final_path)
        _write_pending_manifest(
            updates_dir,
            {
                "version": latest_version,
                "filename": filename,
                "size": downloaded,
                "sha256": actual_sha256,
            },
        )
        with _DOWNLOAD_LOCK:
            if _download_gen == gen:
                _download_state.update({
                    "state": "ready",
                    "version": latest_version,
                    "filename": filename,
                    "downloaded_bytes": downloaded,
                    "total_bytes": downloaded,
                    "percent": 100.0,
                    "path": str(final_path),
                    "sha256": actual_sha256,
                    "error": None,
                })
    except Exception as exc:
        log.warning("github update download failed: %s", exc)
        part_path.unlink(missing_ok=True)
        with _DOWNLOAD_LOCK:
            if _download_gen == gen:
                _download_state.update({
                    "state": "error",
                    "error": str(exc),
                })


def start_download() -> dict:
    if not local_mode.enabled():
        raise HTTPException(status_code=403, detail="local_only")

    with _CACHE_LOCK:
        cached = dict(_cache_result) if _cache_result is not None else None

    status = cached if cached is not None else check_for_updates(force=False)
    asset = status.get("asset") if isinstance(status, dict) else None
    if not status.get("update_available") or not isinstance(asset, dict):
        raise HTTPException(status_code=404, detail="no_update_available")

    download_url = str(asset.get("download_url") or "").strip()
    filename = str(asset.get("name") or "").strip()
    if not download_url or not _valid_filename(filename):
        raise HTTPException(status_code=400, detail="invalid_asset")

    repo = str(status.get("repo") or _repo())
    if not _allowed_download_url(download_url, repo):
        raise HTTPException(status_code=400, detail="untrusted_download_url")

    try:
        expected_size = int(asset.get("size") or 0)
    except (TypeError, ValueError):
        expected_size = 0
    expected_sha256 = str(asset.get("sha256") or "").strip().lower()
    latest_version = str(status.get("latest_version") or "").strip()
    updates_dir = _updates_dir()
    user_agent = f"IBK-openBIM/{current_version()}"

    with _DOWNLOAD_LOCK:
        if _download_state.get("state") == "downloading":
            return dict(_download_state)
        gen = _download_gen
        _download_state.update({
            "state": "downloading",
            "version": latest_version,
            "filename": filename,
            "downloaded_bytes": 0,
            "total_bytes": expected_size,
            "percent": 0.0,
            "path": None,
            "sha256": None,
            "error": None,
        })
        snapshot = dict(_download_state)

    threading.Thread(
        target=_download_worker,
        kwargs={
            "gen": gen,
            "download_url": download_url,
            "filename": filename,
            "expected_size": expected_size,
            "expected_sha256": expected_sha256,
            "latest_version": latest_version,
            "updates_dir": updates_dir,
            "user_agent": user_agent,
        },
        name="github-update-download",
        daemon=True,
    ).start()
    return snapshot


@router.get("/api/app/update/status")
def get_update_status(force: bool = False, _: None = Depends(require_auth)) -> dict:
    return check_for_updates(force=force)


@router.post("/api/app/update/check")
def post_update_check(_: None = Depends(require_auth)) -> dict:
    return check_for_updates(force=True)


@router.post("/api/app/update/download")
def post_update_download(_: None = Depends(require_auth)) -> dict:
    return start_download()
