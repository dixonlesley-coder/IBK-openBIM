"""Cross-platform official CLI discovery, auto-bootstrap installer, and 1-click browser sign-in manager.

Supports official first-party CLIs only (never spoofing third-party OAuth client IDs in raw HTTP):
- Google Antigravity CLI (``agy``)
- Google Cloud CLI (``gcloud``)
- Anthropic Claude CLI (``claude``)
"""
from __future__ import annotations

import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import google_ai_account

PROBE_TTL_S = 5.0
AGY_MODELS_TTL_S = 60.0
JOB_TIMEOUT_S = 300.0
INSTALL_TIMEOUT_S = 180.0

_GOOGLE_URL_RE = re.compile(r"""https://accounts\.google\.com/[^\s"'<>]+""")
_CLAUDE_URL_RE = re.compile(r"""https://(?:claude\.ai|console\.anthropic\.com)/[^\s"'<>]+""")

_probe_lock = threading.Lock()
_probe_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_agy_models_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}

_jobs_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}


def _clean_os_path(value: str | os.PathLike[str] | None) -> str:
    if not value:
        return ""
    s = os.fspath(value).strip()
    if not s:
        return ""
    if s[:8].lower() == "\\\\?\\unc\\":
        return "\\\\" + s[8:]
    if s.startswith("\\\\?\\"):
        return s[4:]
    return s


def _subprocess_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _home_dir() -> Path:
    if os.name == "nt":
        raw = os.environ.get("USERPROFILE") or os.environ.get("HOME") or str(Path.home())
    else:
        raw = os.environ.get("HOME") or str(Path.home())
    return Path(_clean_os_path(raw))


def _is_executable_file(path: Path) -> bool:
    if not path.is_file():
        return False
    if os.name == "nt":
        return True
    return os.access(path, os.X_OK)


def _find_binary(env_var: str, exe_name: str, windows_candidates: list[Path], posix_candidates: list[Path]) -> str:
    override = _clean_os_path(os.environ.get(env_var, ""))
    if override:
        p = Path(override)
        if _is_executable_file(p):
            return _clean_os_path(p)
        resolved = shutil.which(override)
        if resolved:
            return _clean_os_path(resolved)

    which_hit = shutil.which(exe_name)
    if which_hit:
        return _clean_os_path(which_hit)

    candidates = windows_candidates if os.name == "nt" else posix_candidates
    for cand in candidates:
        cleaned = Path(_clean_os_path(cand))
        if _is_executable_file(cleaned):
            return _clean_os_path(cleaned)
    return ""


def find_agy_binary() -> str:
    home = _home_dir()
    local_app = Path(_clean_os_path(os.environ.get("LOCALAPPDATA", "")) or str(home / "AppData" / "Local"))
    user_prof = Path(_clean_os_path(os.environ.get("USERPROFILE", "")) or str(home))
    return _find_binary(
        "OTP_AGY_BIN",
        "agy",
        [
            local_app / "agy" / "bin" / "agy.exe",
            user_prof / ".local" / "bin" / "agy.exe",
            local_app / "Programs" / "Antigravity" / "agy.exe",
        ],
        [
            home / ".local" / "bin" / "agy",
            Path("/opt/homebrew/bin/agy"),
            Path("/usr/local/bin/agy"),
        ],
    )


def find_claude_binary() -> str:
    home = _home_dir()
    local_app = Path(_clean_os_path(os.environ.get("LOCALAPPDATA", "")) or str(home / "AppData" / "Local"))
    app_data = Path(_clean_os_path(os.environ.get("APPDATA", "")) or str(home / "AppData" / "Roaming"))
    user_prof = Path(_clean_os_path(os.environ.get("USERPROFILE", "")) or str(home))
    return _find_binary(
        "OTP_CLAUDE_BIN",
        "claude",
        [
            user_prof / ".local" / "bin" / "claude.exe",
            local_app / "Programs" / "claude" / "claude.exe",
            app_data / "npm" / "claude.cmd",
        ],
        [
            home / ".local" / "bin" / "claude",
            home / ".npm-global" / "bin" / "claude",
            Path("/opt/homebrew/bin/claude"),
            Path("/usr/local/bin/claude"),
        ],
    )


def find_gcloud_binary() -> str:
    home = _home_dir()
    local_app = Path(_clean_os_path(os.environ.get("LOCALAPPDATA", "")) or str(home / "AppData" / "Local"))
    pf86 = Path(_clean_os_path(os.environ.get("ProgramFiles(x86)", "")) or "C:\\Program Files (x86)")
    pf = Path(_clean_os_path(os.environ.get("ProgramFiles", "")) or "C:\\Program Files")
    return _find_binary(
        "OTP_GCLOUD_BIN",
        "gcloud",
        [
            local_app / "Google" / "Cloud SDK" / "google-cloud-sdk" / "bin" / "gcloud.cmd",
            pf86 / "Google" / "Cloud SDK" / "google-cloud-sdk" / "bin" / "gcloud.cmd",
            pf / "Google" / "Cloud SDK" / "google-cloud-sdk" / "bin" / "gcloud.cmd",
        ],
        [
            home / "google-cloud-sdk" / "bin" / "gcloud",
            Path("/opt/homebrew/bin/gcloud"),
            Path("/usr/local/bin/gcloud"),
            Path("/snap/bin/gcloud"),
        ],
    )


def _clean_cli_env(*, strip_anthropic_key: bool = False) -> dict[str, str]:
    env = dict(os.environ)
    if strip_anthropic_key:
        env.pop("ANTHROPIC_API_KEY", None)
    return env


def clear_probe_cache() -> None:
    with _probe_lock:
        _probe_cache.clear()
        _agy_models_cache.clear()


def _parse_json_maybe(raw: str) -> dict[str, Any] | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        data = json.loads(s)
        return data if isinstance(data, dict) else None
    except ValueError:
        pass
    for line in reversed(s.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
            if isinstance(data, dict):
                return data
        except ValueError:
            continue
    return None


def probe_claude_auth(fresh: bool = False) -> dict[str, Any]:
    claude_bin = find_claude_binary()
    if not claude_bin:
        return {"installed": False, "signed_in": False, "binary": ""}

    cache_key = ("claude", claude_bin, str(_home_dir()))
    now = time.monotonic()
    if not fresh:
        with _probe_lock:
            cached = _probe_cache.get(cache_key)
            if cached and now - cached[0] < PROBE_TTL_S:
                return dict(cached[1])

    result: dict[str, Any] = {
        "installed": True,
        "signed_in": False,
        "binary": claude_bin,
        "email": "",
        "name": "",
        "auth_method": "",
    }
    try:
        proc = subprocess.run(
            [claude_bin, "auth", "status"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5.0,
            env=_clean_cli_env(strip_anthropic_key=True),
            **_subprocess_kwargs(),
        )
        if proc.returncode == 0:
            data = _parse_json_maybe(proc.stdout)
            if isinstance(data, dict) and data.get("loggedIn") is False:
                result["signed_in"] = False
            else:
                email = str((data or {}).get("email") or "").strip()
                name = str((data or {}).get("name") or email or "Claude User").strip()
                auth_method = str(
                    (data or {}).get("authMethod") or (data or {}).get("auth_method") or ""
                ).strip()
                result.update(
                    {
                        "signed_in": True,
                        "email": email,
                        "name": name,
                        "auth_method": auth_method,
                    }
                )
    except (OSError, subprocess.TimeoutExpired):
        pass

    with _probe_lock:
        _probe_cache[cache_key] = (time.monotonic(), dict(result))
    return result


def _has_agy_local_fallback_creds() -> bool:
    home = _home_dir()
    acp_dir = home / ".gemini" / "antigravity-acp"
    if acp_dir.is_dir():
        try:
            for item in acp_dir.rglob("*"):
                if item.is_file() and item.stat().st_size > 0:
                    return True
        except OSError:
            pass
    oauth_creds = home / ".gemini" / "oauth_creds.json"
    try:
        if oauth_creds.is_file() and oauth_creds.stat().st_size > 2:
            return True
    except OSError:
        pass
    return False


def probe_agy_auth(fresh: bool = False) -> dict[str, Any]:
    agy_bin = find_agy_binary()
    if not agy_bin:
        return {"installed": False, "signed_in": False, "binary": ""}

    cache_key = ("agy", agy_bin, str(_home_dir()))
    now = time.monotonic()
    if not fresh:
        with _probe_lock:
            cached = _probe_cache.get(cache_key)
            if cached and now - cached[0] < PROBE_TTL_S:
                return dict(cached[1])

    result: dict[str, Any] = {
        "installed": True,
        "signed_in": False,
        "binary": agy_bin,
        "email": "",
        "name": "",
    }
    try:
        proc = subprocess.run(
            [agy_bin, "usage", "--output-format", "json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=6.0,
            env=_clean_cli_env(),
            **_subprocess_kwargs(),
        )
        combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
        low = combined.lower()
        auth_blocked = any(
            marker in low
            for marker in (
                "authentication required",
                "not logged in",
                "not authenticated",
                "auth login",
                "sign in",
                "unauthenticated",
            )
        )
        data = _parse_json_maybe(proc.stdout)
        if isinstance(data, dict) and (
            data.get("authenticated") is False
            or data.get("signed_in") is False
            or data.get("signedIn") is False
        ):
            auth_blocked = True

        if proc.returncode == 0 and not auth_blocked:
            email = ""
            name = ""
            if isinstance(data, dict):
                acct = data.get("account") if isinstance(data.get("account"), dict) else {}
                user = data.get("user") if isinstance(data.get("user"), dict) else {}
                email = str(data.get("email") or acct.get("email") or user.get("email") or "").strip()
                name = str(data.get("name") or acct.get("name") or user.get("name") or "").strip()
            result.update(
                {
                    "signed_in": True,
                    "email": email,
                    "name": name or email or "Google User",
                }
            )
        elif proc.returncode != 0 and any(
            hint in low for hint in ("unknown command", "unrecognized", "invalid choice")
        ):
            if _has_agy_local_fallback_creds():
                result.update({"signed_in": True, "email": "", "name": "Google User"})
    except (OSError, subprocess.TimeoutExpired):
        pass

    with _probe_lock:
        _probe_cache[cache_key] = (time.monotonic(), dict(result))
    return result


def _agy_model_entry(model_id: str, label: str | None = None) -> dict[str, Any]:
    mid = str(model_id or "").strip()
    disp = str(label or mid).strip() or mid
    low = f"{mid} {disp}".lower()
    is_claude = any(k in low for k in ("claude", "sonnet", "opus", "haiku"))
    family = "claude" if is_claude else "gemini"
    return {
        "id": mid,
        "name": disp,
        "family": family,
        "backend": "antigravity_cli",
        "publisher": "anthropic" if is_claude else "google",
        "kind": "llm",
        "capabilities": {"vision": True},
    }


def _parse_agy_model_table_line(line: str) -> tuple[str, str] | None:
    """Parse ``agy models`` lines like ``gemini-4-neon-high   Gemini 4 Neon (High)``."""
    s = str(line or "").strip().lstrip("-*•").strip()
    if not s:
        return None
    low = s.lower()
    if low.startswith(("usage:", "try ", "hint:", "available models:")):
        return None
    if re.fullmatch(r"[-_=─│+| ]+", s):
        return None
    parts = [p.strip() for p in re.split(r"\t+|\s{2,}", s) if p.strip()]
    if len(parts) >= 2:
        first_low = parts[0].lower()
        second_low = parts[1].lower()
        if first_low in ("id", "slug", "model", "name") and second_low in ("name", "label", "description", "display", "display name"):
            return None
        return parts[0], parts[1]
    if low in ("id", "slug", "model", "name", "models"):
        return None
    return s, s


def probe_agy_models(fresh: bool = False) -> list[dict[str, Any]]:
    """Discover real model IDs and display names advertised by the local ``agy`` CLI."""
    from agent_runtime import cli_provider

    discovered = cli_provider.get_discovered_agy_models()
    isolated = (
        google_ai_account._mem_store is not None
        and os.environ.get("OTP_ENABLE_CLI_PROBE_IN_TESTS", "").strip() != "1"
        and not os.environ.get("OTP_AGY_BIN", "").strip()
    )
    if isolated:
        return [_agy_model_entry(n) for n in discovered]

    agy_bin = find_agy_binary()
    if not agy_bin:
        return [_agy_model_entry(n) for n in discovered]

    cache_key = (agy_bin, str(_home_dir()))
    now = time.monotonic()
    if not fresh:
        with _probe_lock:
            cached = _agy_models_cache.get(cache_key)
        if cached and now - cached[0] < AGY_MODELS_TTL_S:
            merged_pairs: list[tuple[str, str]] = []
            seen: set[str] = set()
            for item in cached[1]:
                mid = str(item.get("id") or "").strip()
                lbl = str(item.get("name") or mid).strip() or mid
                if mid and mid not in seen:
                    seen.add(mid)
                    merged_pairs.append((mid, lbl))
            for name in discovered:
                if name and name not in seen:
                    seen.add(name)
                    merged_pairs.append((name, name))
            return [_agy_model_entry(mid, lbl) for mid, lbl in merged_pairs]

    probed_pairs: list[tuple[str, str]] = []
    # 1. Try explicit JSON model catalog subcommand if supported
    try:
        proc = subprocess.run(
            [agy_bin, "models", "--output-format", "json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=8.0,
            env=_clean_cli_env(),
            **_subprocess_kwargs(),
        )
        if proc.returncode == 0:
            raw_out = (proc.stdout or "").strip()
            parsed_json: Any = None
            try:
                parsed_json = json.loads(raw_out) if raw_out else None
            except ValueError:
                parsed_json = None
            items: list[Any] = []
            if isinstance(parsed_json, list):
                items = parsed_json
            elif isinstance(parsed_json, dict) and isinstance(parsed_json.get("models"), list):
                items = parsed_json["models"]
            if items:
                for it in items:
                    if isinstance(it, str) and it.strip():
                        probed_pairs.append((it.strip(), it.strip()))
                    elif isinstance(it, dict):
                        mid = str(it.get("id") or it.get("slug") or it.get("model") or it.get("name") or "").strip()
                        lbl = str(it.get("displayName") or it.get("display_name") or it.get("label") or it.get("name") or mid).strip()
                        if mid:
                            probed_pairs.append((mid, lbl or mid))
            elif raw_out and not raw_out.startswith("{"):
                for ln in raw_out.splitlines():
                    parsed_line = _parse_agy_model_table_line(ln)
                    if parsed_line:
                        probed_pairs.append(parsed_line)
    except (OSError, subprocess.TimeoutExpired):
        pass

    # 2. Fallback: plain `agy models` table output
    if not probed_pairs:
        try:
            proc_tbl = subprocess.run(
                [agy_bin, "models"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=8.0,
                env=_clean_cli_env(),
                **_subprocess_kwargs(),
            )
            if proc_tbl.returncode == 0 and (proc_tbl.stdout or "").strip():
                for ln in proc_tbl.stdout.splitlines():
                    parsed_line = _parse_agy_model_table_line(ln)
                    if parsed_line:
                        probed_pairs.append(parsed_line)
        except (OSError, subprocess.TimeoutExpired):
            pass

    # 3. Fallback: parse advertised list from agy invalid-model error message
    if not probed_pairs:
        try:
            proc2 = subprocess.run(
                [agy_bin, "-p", "", "--model", "__list_models__"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=8.0,
                env=_clean_cli_env(),
                **_subprocess_kwargs(),
            )
            combined = f"{proc2.stdout or ''}\n{proc2.stderr or ''}".strip()
            for nm in cli_provider._parse_available_models(combined):
                if nm and nm.strip():
                    probed_pairs.append((nm.strip(), nm.strip()))
        except (OSError, subprocess.TimeoutExpired):
            pass

    all_pairs = [(mid, lbl) for mid, lbl in probed_pairs if mid] + [(str(m or "").strip(), str(m or "").strip()) for m in discovered if str(m or "").strip()]
    non_orch = [(mid, lbl) for mid, lbl in all_pairs if "orchestrator" not in mid.lower() and "orchestrator" not in lbl.lower()]
    pool = non_orch or all_pairs
    deduped: list[tuple[str, str]] = []
    seen_out: set[str] = set()
    for mid, lbl in pool:
        if mid not in seen_out:
            seen_out.add(mid)
            deduped.append((mid, lbl or mid))

    if deduped:
        cli_provider.record_discovered_agy_models([mid for mid, _ in deduped])

    entries = [_agy_model_entry(mid, lbl) for mid, lbl in deduped]
    with _probe_lock:
        _agy_models_cache[cache_key] = (time.monotonic(), [dict(e) for e in entries])
    return entries


def detect_cli_tools(fresh: bool = False) -> dict[str, Any]:
    """Detect installed/signed-in official CLIs.

    In unit tests using ``google_ai_account._mem_store``, skips probing host binaries unless
    ``OTP_ENABLE_CLI_PROBE_IN_TESTS=1`` or the corresponding ``OTP_*_BIN`` override is set.
    """
    isolated = (
        google_ai_account._mem_store is not None
        and os.environ.get("OTP_ENABLE_CLI_PROBE_IN_TESTS", "").strip() != "1"
    )
    if isolated:
        agy_info = (
            probe_agy_auth(fresh=fresh)
            if os.environ.get("OTP_AGY_BIN", "").strip()
            else {"installed": False, "signed_in": False, "email": ""}
        )
        claude_info = (
            probe_claude_auth(fresh=fresh)
            if os.environ.get("OTP_CLAUDE_BIN", "").strip()
            else {"installed": False, "signed_in": False, "email": ""}
        )
        gcloud_installed = bool(
            os.environ.get("OTP_GCLOUD_BIN", "").strip() and find_gcloud_binary()
        )
    else:
        agy_info = probe_agy_auth(fresh=fresh)
        claude_info = probe_claude_auth(fresh=fresh)
        gcloud_installed = bool(find_gcloud_binary())

    return {
        "agy": {
            "installed": bool(agy_info.get("installed")),
            "signed_in": bool(agy_info.get("signed_in")),
            "email": str(agy_info.get("email") or ""),
        },
        "claude": {
            "installed": bool(claude_info.get("installed")),
            "signed_in": bool(claude_info.get("signed_in")),
            "email": str(claude_info.get("email") or ""),
        },
        "gcloud": {"installed": gcloud_installed},
    }


def _update_job(job_id: str, **fields: Any) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None:
            job.update(fields)


def _is_cancelled(job_id: str) -> bool:
    with _jobs_lock:
        job = _jobs.get(job_id)
        return bool(job and job.get("cancelled"))


def _terminate_proc(proc: subprocess.Popen[str] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
    except OSError:
        pass


def _start_line_readers(proc: subprocess.Popen[str]) -> queue.Queue[tuple[str, str | None]]:
    q: queue.Queue[tuple[str, str | None]] = queue.Queue()

    def _pump(stream_name: str, pipe: Any) -> None:
        try:
            if pipe is not None:
                for line in pipe:
                    q.put((stream_name, line))
        except Exception:  # noqa: BLE001
            pass
        finally:
            q.put((stream_name, None))

    threading.Thread(target=_pump, args=("stdout", proc.stdout), daemon=True).start()
    threading.Thread(target=_pump, args=("stderr", proc.stderr), daemon=True).start()
    return q


def _run_installer(kind: str) -> tuple[bool, str]:
    if kind == "agy":
        cmd = (
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "irm https://antigravity.google/cli/install.ps1 | iex",
            ]
            if os.name == "nt"
            else ["bash", "-c", "curl -fsSL https://antigravity.google/cli/install.sh | bash"]
        )
    else:
        cmd = (
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "irm https://claude.ai/install.ps1 | iex",
            ]
            if os.name == "nt"
            else ["bash", "-c", "curl -fsSL https://claude.ai/install.sh | bash"]
        )
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=INSTALL_TIMEOUT_S,
            env=_clean_cli_env(strip_anthropic_key=(kind == "claude")),
            **_subprocess_kwargs(),
        )
        if proc.returncode == 0:
            return True, ""
        msg = (proc.stderr or proc.stdout or f"Installer exited {proc.returncode}").strip()
        return False, msg[:300]
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)[:300]


def _finish_agy_signin(job_id: str) -> None:
    info = probe_agy_auth(fresh=True)
    google_ai_account.sign_in_with_cli_session(
        "antigravity_cli",
        email=str(info.get("email") or ""),
        name=str(info.get("name") or "Google User"),
    )
    _update_job(
        job_id,
        state="signed_in",
        awaiting_code=False,
        message="Signed in with Google.",
        error="",
        proc=None,
    )


def _run_agy_acp_jsonrpc(job_id: str, agy_bin: str) -> tuple[bool, bool, str]:
    """Try ``agy acp`` JSON-RPC flow. Returns (signed_in, try_login_fallback, err_msg)."""
    try:
        proc = subprocess.Popen(
            [agy_bin, "acp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=_clean_cli_env(),
            **_subprocess_kwargs(),
        )
    except OSError as exc:
        return False, True, str(exc)

    _update_job(job_id, proc=proc)
    q = _start_line_readers(proc)
    try:
        if proc.stdin is not None:
            init_msg = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "IBK-openBIM", "version": "1.3.0"},
                },
            }
            auth_msg = {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "authenticate",
                "params": {"methodId": "oauth-personal"},
            }
            proc.stdin.write(json.dumps(init_msg) + "\n")
            proc.stdin.write(json.dumps(auth_msg) + "\n")
            proc.stdin.flush()
    except OSError:
        pass

    deadline = time.monotonic() + JOB_TIMEOUT_S
    eof_count = 0
    last_probe = 0.0
    last_err = ""
    while time.monotonic() < deadline:
        if _is_cancelled(job_id):
            _terminate_proc(proc)
            return False, False, "cancelled"

        try:
            stream_name, line = q.get(timeout=0.25)
            if line is None:
                eof_count += 1
            else:
                stripped = line.strip()
                m = _GOOGLE_URL_RE.search(stripped)
                if m:
                    _update_job(job_id, authorize_url=m.group(0))
                if any(word in stripped.lower() for word in ("code", "paste")):
                    _update_job(job_id, awaiting_code=True)
                if stream_name == "stdout" and stripped.startswith("{"):
                    try:
                        rpc = json.loads(stripped)
                    except ValueError:
                        rpc = None
                    if isinstance(rpc, dict) and rpc.get("id") == 2:
                        if "error" not in rpc or rpc.get("error") is None:
                            _terminate_proc(proc)
                            _finish_agy_signin(job_id)
                            return True, False, ""
                        err_obj = rpc.get("error")
                        last_err = (
                            str(err_obj.get("message") or err_obj)
                            if isinstance(err_obj, dict)
                            else str(err_obj)
                        )
                        _terminate_proc(proc)
                        return False, True, last_err
                if stripped and stream_name == "stderr":
                    last_err = stripped[:300]
        except queue.Empty:
            pass

        if time.monotonic() - last_probe >= 0.8:
            last_probe = time.monotonic()
            if probe_agy_auth(fresh=True).get("signed_in"):
                _terminate_proc(proc)
                _finish_agy_signin(job_id)
                return True, False, ""

        if eof_count >= 2 and proc.poll() is not None:
            if probe_agy_auth(fresh=True).get("signed_in"):
                _finish_agy_signin(job_id)
                return True, False, ""
            return False, True, last_err or f"agy acp exited with code {proc.returncode}"

    _terminate_proc(proc)
    return False, False, "Timed out waiting for Google Sign-In."


def _run_agy_acp_login(job_id: str, agy_bin: str) -> None:
    try:
        proc = subprocess.Popen(
            [agy_bin, "acp", "--login"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=_clean_cli_env(),
            **_subprocess_kwargs(),
        )
    except OSError as exc:
        _update_job(job_id, state="error", error=str(exc), message="Failed to launch Google Sign-In.", proc=None)
        return

    _update_job(job_id, proc=proc)
    q = _start_line_readers(proc)
    deadline = time.monotonic() + JOB_TIMEOUT_S
    eof_count = 0
    last_probe = 0.0
    last_line = ""

    while time.monotonic() < deadline:
        if _is_cancelled(job_id):
            _terminate_proc(proc)
            return

        try:
            _stream_name, line = q.get(timeout=0.25)
            if line is None:
                eof_count += 1
            else:
                stripped = line.strip()
                if stripped:
                    last_line = stripped[:300]
                m = _GOOGLE_URL_RE.search(stripped)
                if m:
                    _update_job(job_id, authorize_url=m.group(0), awaiting_code=True)
                if any(word in stripped.lower() for word in ("code", "paste")):
                    _update_job(job_id, awaiting_code=True)
        except queue.Empty:
            pass

        if time.monotonic() - last_probe >= 0.8:
            last_probe = time.monotonic()
            if probe_agy_auth(fresh=True).get("signed_in"):
                _terminate_proc(proc)
                _finish_agy_signin(job_id)
                return

        if eof_count >= 2 and proc.poll() is not None:
            if proc.returncode == 0 or probe_agy_auth(fresh=True).get("signed_in"):
                _finish_agy_signin(job_id)
                return
            _update_job(
                job_id,
                state="error",
                awaiting_code=False,
                error=last_line or f"Google sign-in exited with code {proc.returncode}.",
                message="Google Sign-In did not complete.",
                proc=None,
            )
            return

    _terminate_proc(proc)
    _update_job(
        job_id,
        state="error",
        awaiting_code=False,
        error="Timed out waiting for Google Sign-In.",
        message="Timed out waiting for Google Sign-In.",
        proc=None,
    )


def _run_gcloud_adc_login(job_id: str, gcloud_bin: str) -> None:
    try:
        proc = subprocess.Popen(
            [gcloud_bin, "auth", "application-default", "login"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=_clean_cli_env(),
            **_subprocess_kwargs(),
        )
    except OSError as exc:
        _update_job(job_id, state="error", error=str(exc), message="Failed to launch gcloud sign-in.", proc=None)
        return

    _update_job(job_id, proc=proc)
    q = _start_line_readers(proc)
    deadline = time.monotonic() + JOB_TIMEOUT_S
    eof_count = 0
    last_probe = 0.0
    last_line = ""

    while time.monotonic() < deadline:
        if _is_cancelled(job_id):
            _terminate_proc(proc)
            return

        try:
            _stream_name, line = q.get(timeout=0.25)
            if line is None:
                eof_count += 1
            else:
                stripped = line.strip()
                if stripped:
                    last_line = stripped[:300]
                m = _GOOGLE_URL_RE.search(stripped)
                if m:
                    _update_job(job_id, authorize_url=m.group(0))
                if any(word in stripped.lower() for word in ("code", "paste", "verification")):
                    _update_job(job_id, awaiting_code=True)
        except queue.Empty:
            pass

        if time.monotonic() - last_probe >= 0.8:
            last_probe = time.monotonic()
            if google_ai_account.detect_local_credentials().get("available"):
                try:
                    google_ai_account.sign_in_from_local_cli()
                    _terminate_proc(proc)
                    _update_job(
                        job_id,
                        state="signed_in",
                        awaiting_code=False,
                        message="Signed in with Google.",
                        error="",
                        proc=None,
                    )
                    return
                except google_ai_account.GoogleAuthError:
                    pass

        if eof_count >= 2 and proc.poll() is not None:
            if proc.returncode == 0 or google_ai_account.detect_local_credentials().get("available"):
                try:
                    google_ai_account.sign_in_from_local_cli()
                    _update_job(
                        job_id,
                        state="signed_in",
                        awaiting_code=False,
                        message="Signed in with Google.",
                        error="",
                        proc=None,
                    )
                    return
                except google_ai_account.GoogleAuthError as exc:
                    _update_job(job_id, state="error", error=str(exc), message=str(exc), proc=None)
                    return
            _update_job(
                job_id,
                state="error",
                awaiting_code=False,
                error=last_line or f"gcloud exited with code {proc.returncode}.",
                message="Google Sign-In did not complete.",
                proc=None,
            )
            return

    _terminate_proc(proc)
    _update_job(job_id, state="error", awaiting_code=False, error="Timed out waiting for Google Sign-In.", message="Timed out waiting for Google Sign-In.", proc=None)


def _run_google_signin_job(job_id: str, *, install_if_missing: bool) -> None:
    try:
        agy_bin = find_agy_binary()
        gcloud_bin = "" if agy_bin else find_gcloud_binary()

        if not agy_bin and not gcloud_bin and install_if_missing:
            _update_job(
                job_id,
                state="installing",
                message="Installing official Google Antigravity sign-in helper…",
            )
            ok, err = _run_installer("agy")
            if _is_cancelled(job_id):
                return
            agy_bin = find_agy_binary()
            if not agy_bin:
                gcloud_bin = find_gcloud_binary()
            if not ok and not agy_bin and not gcloud_bin:
                _update_job(
                    job_id,
                    state="error",
                    error=err or "Could not install Google Antigravity CLI.",
                    message="Could not install Google Sign-In helper.",
                )
                return

        if _is_cancelled(job_id):
            return

        if agy_bin:
            _update_job(
                job_id,
                via="antigravity_cli",
                state="waiting_browser",
                message="Complete Google Sign-In in your browser…",
            )
            done, fallback, err_msg = _run_agy_acp_jsonrpc(job_id, agy_bin)
            if done or _is_cancelled(job_id):
                return
            if fallback:
                _run_agy_acp_login(job_id, agy_bin)
                return
            _update_job(
                job_id,
                state="error",
                error=err_msg or "Google Sign-In did not complete.",
                message=err_msg or "Google Sign-In did not complete.",
                proc=None,
            )
            return

        if gcloud_bin:
            _update_job(
                job_id,
                via="gcloud_adc",
                state="waiting_browser",
                message="Complete Google Sign-In in your browser…",
            )
            _run_gcloud_adc_login(job_id, gcloud_bin)
            return

        _update_job(
            job_id,
            state="error",
            error="No Google Antigravity CLI (agy) or gcloud CLI found.",
            message="Install Google Antigravity CLI or enter a Google OAuth Client ID.",
        )
    except Exception as exc:  # noqa: BLE001
        if not _is_cancelled(job_id):
            _update_job(
                job_id,
                state="error",
                error=str(exc),
                message=str(exc) or "Google Sign-In failed.",
                proc=None,
            )


def _finish_claude_signin(job_id: str, info: dict[str, Any]) -> None:
    google_ai_account.sign_in_with_cli_session(
        "claude_cli",
        email=str(info.get("email") or ""),
        name=str(info.get("name") or "Claude User"),
    )
    _update_job(
        job_id,
        state="signed_in",
        awaiting_code=False,
        message="Signed in with Claude.",
        error="",
        proc=None,
    )


def _run_claude_signin_job(job_id: str, *, install_if_missing: bool) -> None:
    try:
        claude_bin = find_claude_binary()
        if not claude_bin and install_if_missing:
            _update_job(
                job_id,
                state="installing",
                message="Installing official Claude sign-in helper…",
            )
            ok, err = _run_installer("claude")
            if _is_cancelled(job_id):
                return
            claude_bin = find_claude_binary()
            if not ok and not claude_bin:
                _update_job(
                    job_id,
                    state="error",
                    error=err or "Could not install Claude CLI.",
                    message="Could not install Claude Sign-In helper.",
                )
                return

        if _is_cancelled(job_id):
            return

        if not claude_bin:
            _update_job(
                job_id,
                state="error",
                error="Official Claude CLI (claude) is not installed.",
                message="Official Claude CLI (claude) is not installed.",
            )
            return

        _update_job(
            job_id,
            via="claude_cli",
            state="waiting_browser",
            message="Complete Claude Sign-In in your browser…",
        )
        proc = subprocess.Popen(
            [claude_bin, "auth", "login"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=_clean_cli_env(strip_anthropic_key=True),
            **_subprocess_kwargs(),
        )
        _update_job(job_id, proc=proc)
        q = _start_line_readers(proc)
        deadline = time.monotonic() + JOB_TIMEOUT_S
        eof_count = 0
        last_probe = 0.0
        last_line = ""

        while time.monotonic() < deadline:
            if _is_cancelled(job_id):
                _terminate_proc(proc)
                return

            try:
                _stream_name, line = q.get(timeout=0.25)
                if line is None:
                    eof_count += 1
                else:
                    stripped = line.strip()
                    if stripped:
                        last_line = stripped[:300]
                    m = _CLAUDE_URL_RE.search(stripped)
                    if m:
                        _update_job(job_id, authorize_url=m.group(0), awaiting_code=True)
                    elif any(word in stripped.lower() for word in ("code", "paste")):
                        _update_job(job_id, awaiting_code=True)
            except queue.Empty:
                pass

            if time.monotonic() - last_probe >= 0.8:
                last_probe = time.monotonic()
                c_info = probe_claude_auth(fresh=True)
                if c_info.get("signed_in"):
                    _terminate_proc(proc)
                    _finish_claude_signin(job_id, c_info)
                    return

            if eof_count >= 2 and proc.poll() is not None:
                c_info = probe_claude_auth(fresh=True)
                if c_info.get("signed_in"):
                    _finish_claude_signin(job_id, c_info)
                    return
                if proc.returncode == 0:
                    _finish_claude_signin(job_id, c_info)
                    return
                _update_job(
                    job_id,
                    state="error",
                    awaiting_code=False,
                    error=last_line or f"Claude auth login exited with code {proc.returncode}.",
                    message="Claude Sign-In did not complete.",
                    proc=None,
                )
                return

        _terminate_proc(proc)
        _update_job(
            job_id,
            state="error",
            awaiting_code=False,
            error="Timed out waiting for Claude Sign-In.",
            message="Timed out waiting for Claude Sign-In.",
            proc=None,
        )
    except Exception as exc:  # noqa: BLE001
        if not _is_cancelled(job_id):
            _update_job(
                job_id,
                state="error",
                error=str(exc),
                message=str(exc) or "Claude Sign-In failed.",
                proc=None,
            )


def start_browser_signin(
    provider: str,
    *,
    port: int,
    next_path: str = "",
    install_if_missing: bool = True,
    force_browser: bool = False,
) -> dict[str, Any]:
    prov = str(provider or "").strip().lower()
    if prov not in ("google", "claude"):
        raise google_ai_account.GoogleAuthError("invalid_provider", "Choose 'google' or 'claude'.")

    if prov == "google":
        if google_ai_account.get_config().get("oauth_configured"):
            flow = google_ai_account.start_oauth(port=port, next_path=next_path)
            return {
                "mode": "oauth_url",
                "provider": "google",
                "via": "google_oauth",
                "authorize_url": flow["authorize_url"],
                "state": flow["state"],
            }
        if not force_browser and google_ai_account.detect_local_credentials().get("available"):
            acct = google_ai_account.sign_in_from_local_cli()
            return {
                "mode": "signed_in",
                "provider": "google",
                "via": (acct.get("profile") or {}).get("source", "gcloud_adc"),
                "account": acct,
            }
        if not force_browser:
            agy_info = probe_agy_auth(fresh=True)
            if agy_info.get("installed") and agy_info.get("signed_in"):
                acct = google_ai_account.sign_in_with_cli_session(
                    "antigravity_cli",
                    email=str(agy_info.get("email") or ""),
                    name=str(agy_info.get("name") or "Google User"),
                )
                return {
                    "mode": "signed_in",
                    "provider": "google",
                    "via": "antigravity_cli",
                    "account": acct,
                }

        via = "antigravity_cli" if (find_agy_binary() or not find_gcloud_binary()) else "gcloud_adc"
        job_id = secrets.token_urlsafe(16)
        with _jobs_lock:
            _jobs[job_id] = {
                "job_id": job_id,
                "provider": "google",
                "via": via,
                "state": "starting",
                "message": "Opening Google Sign-In in your browser…",
                "authorize_url": "",
                "awaiting_code": False,
                "error": "",
                "proc": None,
                "cancelled": False,
                "created_at": time.time(),
            }
        threading.Thread(
            target=_run_google_signin_job,
            args=(job_id,),
            kwargs={"install_if_missing": install_if_missing},
            name=f"otp-google-auth-{job_id[:8]}",
            daemon=True,
        ).start()
        return {
            "mode": "pending_browser",
            "provider": "google",
            "via": via,
            "job_id": job_id,
            "state": "starting",
            "message": "Opening Google Sign-In in your browser…",
            "authorize_url": "",
            "awaiting_code": False,
        }

    # provider == "claude"
    if not force_browser:
        c_info = probe_claude_auth(fresh=True)
        if c_info.get("installed") and c_info.get("signed_in"):
            acct = google_ai_account.sign_in_with_cli_session(
                "claude_cli",
                email=str(c_info.get("email") or ""),
                name=str(c_info.get("name") or "Claude User"),
            )
            return {
                "mode": "signed_in",
                "provider": "claude",
                "via": "claude_cli",
                "account": acct,
            }

    job_id = secrets.token_urlsafe(16)
    with _jobs_lock:
        _jobs[job_id] = {
            "job_id": job_id,
            "provider": "claude",
            "via": "claude_cli",
            "state": "starting",
            "message": "Opening Claude Sign-In in your browser…",
            "authorize_url": "",
            "awaiting_code": False,
            "error": "",
            "proc": None,
            "cancelled": False,
            "created_at": time.time(),
        }
    threading.Thread(
        target=_run_claude_signin_job,
        args=(job_id,),
        kwargs={"install_if_missing": install_if_missing},
        name=f"otp-claude-auth-{job_id[:8]}",
        daemon=True,
    ).start()
    return {
        "mode": "pending_browser",
        "provider": "claude",
        "via": "claude_cli",
        "job_id": job_id,
        "state": "starting",
        "message": "Opening Claude Sign-In in your browser…",
        "authorize_url": "",
        "awaiting_code": False,
    }


def get_job_status(job_id: str) -> dict[str, Any]:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            raise google_ai_account.GoogleAuthError("job_not_found", "Sign-in session not found.")
        snap = {
            "job_id": job["job_id"],
            "provider": job["provider"],
            "via": job["via"],
            "state": job["state"],
            "message": job["message"],
            "authorize_url": job["authorize_url"],
            "awaiting_code": bool(job["awaiting_code"]),
            "error": job["error"],
        }
    snap["account"] = google_ai_account.status_view() if snap["state"] == "signed_in" else None
    return snap


def submit_job_code(job_id: str, code: str) -> dict[str, Any]:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            raise google_ai_account.GoogleAuthError("job_not_found", "Sign-in session not found.")
        proc = job.get("proc")
    if proc is not None and proc.poll() is None and proc.stdin is not None:
        try:
            proc.stdin.write(code.strip() + "\n")
            proc.stdin.flush()
        except OSError:
            pass
    return get_job_status(job_id)


def cancel_job(job_id: str) -> dict[str, Any]:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            raise google_ai_account.GoogleAuthError("job_not_found", "Sign-in session not found.")
        job["cancelled"] = True
        job["state"] = "cancelled"
        job["awaiting_code"] = False
        job["message"] = "Sign-in cancelled."
        proc = job.get("proc")
        job["proc"] = None
    _terminate_proc(proc)
    return get_job_status(job_id)
