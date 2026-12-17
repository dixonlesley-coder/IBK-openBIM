"""Connect Google Antigravity (App, IDE, and ``agy`` CLI) to this app's MCP server in one click.

Writes the ``opentakeoff`` entry into Google Antigravity's global MCP configuration
(``~/.gemini/config/mcp_config.json``) pointing at the bundled server inside this app
(``OTP_MCP_BUNDLE_DIR``, run by the app's own Node ``OTP_NODE``). Nothing secret goes into
the config file (the server reads its agent token from ``~/.opentakeoff/mcp.json``).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

import platform_compat

SERVER_NAME = "opentakeoff"
CONFIG_FILE = "mcp_config.json"
DOWNLOAD_URL = "https://antigravity.google/download"


def _platform() -> str:
    return sys.platform


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _home_dir(platform: str | None = None) -> Path:
    platform = platform or _platform()
    if platform == "win32":
        raw = _env("USERPROFILE") or _env("HOME") or str(Path.home())
    else:
        raw = _env("HOME") or _env("USERPROFILE") or str(Path.home())
    return Path(raw)


def ide_config_path(platform: str | None = None) -> Path:
    """Google Antigravity IDE / Desktop App MCP config file: ``~/.gemini/antigravity/mcp_config.json``."""
    return _home_dir(platform) / ".gemini" / "antigravity" / CONFIG_FILE


def config_path(platform: str | None = None) -> Path:
    """Official global Google Antigravity CLI MCP config file: ``~/.gemini/config/mcp_config.json``."""
    return _home_dir(platform) / ".gemini" / "config" / CONFIG_FILE


def all_config_paths(platform: str | None = None) -> list[Path]:
    """Both Antigravity MCP config files (IDE/App + agy CLI), IDE path first."""
    return [ide_config_path(platform), config_path(platform)]


def agy_binary(platform: str | None = None) -> str:
    """Path to the ``agy`` CLI binary when found, else ``""``."""
    platform = platform or _platform()
    configured = platform_compat.clean_os_path(_env("OTP_AGY_BIN"))
    if configured:
        if Path(configured).is_file():
            return configured
        found = shutil.which(configured)
        return platform_compat.clean_os_path(found) if found else ""
    on_path = shutil.which("agy")
    if on_path:
        return platform_compat.clean_os_path(on_path)
    home = _home_dir(platform)
    if platform == "win32":
        local = _env("LOCALAPPDATA")
        local_dir = Path(local) if local else home / "AppData" / "Local"
        candidates = (
            local_dir / "agy" / "bin" / "agy.exe",
            home / ".local" / "bin" / "agy.exe",
            local_dir / "Programs" / "Antigravity" / "agy.exe",
        )
    else:
        candidates = (
            home / ".local" / "bin" / "agy",
            Path("/opt/homebrew/bin/agy"),
            Path("/usr/local/bin/agy"),
        )
    for candidate in candidates:
        if candidate.is_file():
            return platform_compat.clean_os_path(str(candidate))
    return ""


def installed(platform: str | None = None) -> bool:
    """True when Google Antigravity (CLI, config dir, or desktop app) appears installed on this computer."""
    platform = platform or _platform()
    if agy_binary(platform):
        return True
    home = _home_dir(platform)
    if any((home / ".gemini" / sub).is_dir() for sub in ("config", "antigravity", "antigravity-cli")):
        return True
    if platform == "darwin":
        return any(p.is_dir() for p in (Path("/Applications/Antigravity.app"), home / "Applications" / "Antigravity.app"))
    if platform == "win32":
        local = _env("LOCALAPPDATA")
        local_dir = Path(local) if local else home / "AppData" / "Local"
        roaming = _env("APPDATA")
        roaming_dir = Path(roaming) if roaming else home / "AppData" / "Roaming"
        return any(
            p.is_dir()
            for p in (
                local_dir / "Antigravity",
                local_dir / "Programs" / "Antigravity",
                local_dir / "agy",
                roaming_dir / "Antigravity",
                home / ".gemini" / "antigravity",
            )
        )
    return bool(shutil.which("antigravity"))


def server_entry(node: str, entry: str) -> dict:
    """The mcpServers entry that runs this app's server."""
    return {"command": platform_compat.clean_os_path(node), "args": [platform_compat.clean_os_path(entry)]}


def _same_path(a: str, b: str) -> bool:
    a = platform_compat.clean_os_path(a)
    b = platform_compat.clean_os_path(b)
    if not a or not b:
        return False
    norm = lambda p: os.path.normcase(os.path.normpath(p))
    return norm(a) == norm(b)


def classify(entry: dict | None, want_entry: str) -> str:
    """"connected" when an entry runs this app's server at ``want_entry`` without a Windows ``\\\\?\\``
    verbatim prefix, "outdated" when it is an OpenTakeoff entry pointing elsewhere or carrying ``\\\\?\\``,
    "not_connected" when there is none."""
    if not isinstance(entry, dict):
        return "not_connected"
    cmd = entry.get("command")
    args = [a for a in (entry.get("args") or []) if isinstance(a, str)]
    if (isinstance(cmd, str) and cmd.startswith("\\\\?\\")) or any(a.startswith("\\\\?\\") for a in args):
        return "outdated"
    want = platform_compat.clean_os_path(want_entry)
    if any(_same_path(a, want) for a in args):
        return "connected"
    return "outdated"


def _read_config(path: Path) -> dict | None:
    """The config as a dict; {} when missing or empty; None when invalid JSON (never overwritten)."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _config_key(servers: dict, want_entry: str = "") -> str | None:
    if isinstance(servers.get(SERVER_NAME), dict):
        return SERVER_NAME
    for k, v in servers.items():
        if not isinstance(v, dict):
            continue
        args = [str(a) for a in (v.get("args") or [])]
        if any("opentakeoff-mcp" in a for a in args) or any(_same_path(a, want_entry) for a in args):
            return k
    return None


def _config_entry(data: dict, want_entry: str = "") -> dict | None:
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return None
    key = _config_key(servers, want_entry)
    return servers[key] if key else None


def _state_for(data: dict | None, clean_entry: str | None) -> str:
    if clean_entry:
        return classify(_config_entry(data or {}, clean_entry), clean_entry)
    if data and _config_entry(data):
        return "outdated"
    return "not_connected"


def status(node: str, entry: str | None, platform: str | None = None) -> dict:
    """Status payload for the Google Antigravity connector card (IDE + agy CLI configs)."""
    platform = platform or _platform()
    _node = platform_compat.clean_os_path(node)
    clean_entry = platform_compat.clean_os_path(entry) if entry is not None else None
    cli_path = config_path(platform)
    ide_path = ide_config_path(platform)
    cli_data = _read_config(cli_path)
    ide_data = _read_config(ide_path)
    cli_state = _state_for(cli_data, clean_entry)
    ide_state = _state_for(ide_data, clean_entry)

    # Connected when at least one config is connected and neither existing config has an outdated/unreadable entry.
    states = [ide_state, cli_state]
    if "outdated" in states:
        agg_state = "outdated"
    elif "connected" in states:
        agg_state = "connected"
    else:
        agg_state = "not_connected"

    unreadable = (ide_data is None and ide_path.exists()) or (cli_data is None and cli_path.exists())
    return {
        "platform": {"darwin": "macos", "win32": "windows"}.get(platform, "linux"),
        "installed": installed(platform),
        "agy_cli": bool(agy_binary(platform)),
        "state": agg_state,
        "ide_state": ide_state,
        "cli_state": cli_state,
        "via": "config" if agg_state != "not_connected" else None,
        "config_file": str(cli_path),
        "ide_config_file": str(ide_path),
        "config_files": [str(ide_path), str(cli_path)],
        "config_unreadable": bool(unreadable),
        "available": bool(clean_entry),
        "download_url": DOWNLOAD_URL,
    }


class ConfigError(Exception):
    pass


def merge_config(path: Path, node: str, entry: str) -> dict:
    """Merge ``mcpServers.opentakeoff`` into ``mcp_config.json``, preserving everything else.

    Backs up an existing changed file to ``mcp_config.json.opentakeoff-backup-<YYYYmmdd-HHMMSS>``
    before replacing atomically. Raises ``ConfigError`` on invalid JSON or non-dict ``mcpServers``.
    """
    node = platform_compat.clean_os_path(node)
    entry = platform_compat.clean_os_path(entry)
    data = _read_config(path)
    if data is None:
        raise ConfigError(f"Google Antigravity's settings file is not valid JSON, so it was left as it is: {path}")
    servers = data.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        raise ConfigError(
            f"Google Antigravity's settings file has an unexpected mcpServers value, so it was left as it is: {path}"
        )
    servers = dict(servers or {})
    want = server_entry(node, entry)
    key = _config_key(servers, entry) or SERVER_NAME
    old = servers.get(key)
    if isinstance(old, dict) and old.get("command") == want["command"] and old.get("args") == want["args"]:
        return {"changed": False, "backup": None, "config_file": str(path)}
    merged = {**(old if isinstance(old, dict) else {}), **want}
    servers[key] = merged
    data["mcpServers"] = servers
    backup = None
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name(f"{path.name}.opentakeoff-backup-{time.strftime('%Y%m%d-%H%M%S')}")
        n = 1
        while backup.exists():
            backup = backup.with_name(f"{path.name}.opentakeoff-backup-{time.strftime('%Y%m%d-%H%M%S')}-{n}")
            n += 1
        shutil.copy2(path, backup)
    tmp = path.with_name(f".{path.name}.opentakeoff.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return {"changed": True, "backup": str(backup) if backup else None, "config_file": str(path)}


def merge_all_configs(node: str, entry: str, platform: str | None = None) -> dict:
    """Merge ``mcpServers.opentakeoff`` into both Antigravity IDE and agy CLI config files."""
    ide_path = ide_config_path(platform)
    cli_path = config_path(platform)
    res_ide = merge_config(ide_path, node, entry)
    res_cli = merge_config(cli_path, node, entry)
    return {
        "changed": bool(res_ide["changed"] or res_cli["changed"]),
        "backup": res_ide.get("backup") or res_cli.get("backup"),
        "config_file": str(cli_path),
        "ide_config_file": str(ide_path),
        "config_files": [str(ide_path), str(cli_path)],
        "results": [res_ide, res_cli],
    }
