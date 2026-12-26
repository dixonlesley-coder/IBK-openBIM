#!/usr/bin/env python3
"""CI guard: fail if any tracked or non-ignored file contains legacy Kentucky AI references.

Exemptions are strictly limited to verbatim upstream legal/license files and this script itself.
Usage:
    python3 scripts/check_no_kentucky_ai.py [PATH ...]
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

EXEMPT_FILES = frozenset({
    "LICENSE",
    "THIRD-PARTY-NOTICES.md",
    "docs/licenses/opentakeoff-NOTICE.txt",
    "docs/licenses/opentakeoff-APACHE-2.0.txt",
    "backend/reading/LICENSE",
    "backend/reading/NOTICE",
    "frontend/src/suites/flooring/tile/LICENSE-APACHE-2.0",
    "frontend/src/suites/flooring/tile/NOTICE",
    "scripts/check_no_kentucky_ai.py",
})

BINARY_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".icns", ".pdf",
    ".woff", ".woff2", ".ttf", ".eot", ".zip", ".gz", ".tar", ".tgz",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".pyc", ".wasm", ".onnx",
    ".ifc", ".dxf", ".dwg", ".xlsx", ".otk", ".mp3", ".mp4", ".wav",
})

PATTERN = re.compile(
    r"(?:kentucky|ka_account|ka_stacks|kaaccess|usekentuckyextensions"
    r"|/api/ka/|/api/kentucky/|/api/portal/|/api/marketplace/"
    r"|ai\.kentucky\.opentakeoff|quis\s+ut\s+deus)",
    re.IGNORECASE,
)

# Equivalent POSIX ERE for fast git-grep candidate prefiltering.
_GIT_GREP_ERE = (
    r"kentucky|ka_account|ka_stacks|kaaccess|usekentuckyextensions"
    r"|/api/ka/|/api/kentucky/|/api/portal/|/api/marketplace/"
    r"|ai\.kentucky\.opentakeoff|quis[[:space:]]+ut[[:space:]]+deus"
)


def list_files(prefixes: list[str]) -> list[str]:
    cmd_tracked = ["git", "ls-files", "-z"]
    cmd_others = ["git", "ls-files", "-z", "--others", "--exclude-standard"]
    if prefixes:
        cmd_tracked.extend(["--", *prefixes])
        cmd_others.extend(["--", *prefixes])
    seen: set[str] = set()
    out: list[str] = []
    for cmd in (cmd_tracked, cmd_others):
        res = subprocess.run(cmd, cwd=ROOT, capture_output=True, check=True)
        for raw in res.stdout.split(b"\0"):
            if not raw:
                continue
            rel = raw.decode("utf-8", errors="replace")
            if rel not in seen:
                seen.add(rel)
                out.append(rel)
    return sorted(out)


def is_binary(path: Path) -> bool:
    if path.suffix.lower() in BINARY_EXTENSIONS:
        return True
    try:
        chunk = path.open("rb").read(8192)
    except OSError:
        return True
    return b"\0" in chunk


def _candidate_files(prefixes: list[str]) -> list[str]:
    """Use git grep (tracked + non-ignored untracked) to narrow candidates in C; fall back to full list."""
    cmd = ["git", "grep", "-I", "-i", "-E", "-l", "-z", "--untracked", _GIT_GREP_ERE]
    if prefixes:
        cmd.extend(["--", *prefixes])
    res = subprocess.run(cmd, cwd=ROOT, capture_output=True)
    if res.returncode == 1:
        return []
    if res.returncode != 0:
        return list_files(prefixes)
    return sorted({raw.decode("utf-8", errors="replace") for raw in res.stdout.split(b"\0") if raw})


def scan(prefixes: list[str]) -> list[str]:
    violations: list[str] = []
    for rel in _candidate_files(prefixes):
        if rel in EXEMPT_FILES:
            continue
        full = ROOT / rel
        if not full.is_file() or is_binary(full):
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not PATTERN.search(text):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            cleaned = line.replace("check_no_kentucky_ai.py", "")
            m = PATTERN.search(cleaned)
            if m:
                violations.append(f"{rel}:{lineno}: {m.group(0)}")
    return violations


def main(argv: list[str]) -> int:
    violations = scan(argv)
    if violations:
        for v in violations:
            print(v, file=sys.stderr)
        print(f"FAIL: {len(violations)} forbidden reference(s) found", file=sys.stderr)
        return 1
    print("OK: 0 forbidden references")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
