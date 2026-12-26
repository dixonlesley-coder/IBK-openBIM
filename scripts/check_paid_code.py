#!/usr/bin/env python3
"""CI guard: the Plan Indexer's own code stays out of this repository (owner, 2026-11-24).

The app runs plan indexing locally (`backend/local_plan_indexer.py`) and reaches AI features through
``backend/ai_features.py``. The legacy proprietary readers (the former test stand-in ``backend/indexer_standin``, the
the relay (``teams_sync.py``). The Plan Indexer's readers (the former test stand-in ``backend/indexer_standin``, the
private page readers, the reading engines and their tests and tools) were removed; ``scripts/paid_code_removed.txt``
lists them. This check fails when

* any listed path is tracked again (a file, or anything under a listed folder), or
* a tracked file imports one of them or names its path or module (Python imports at any depth, ``-m`` module names,
  JS/TS import specifiers and other path-like strings), outside a line marked ``public-build: optional`` (a reader the
  app already goes without, named only to report it absent) and outside documentation (``docs/``, ``*.md``) and the
  files that list these paths as data (EXEMPT).

  python scripts/check_paid_code.py          exit 1 and one line per problem when anything is back
"""
from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIST = ROOT / "scripts" / "paid_code_removed.txt"
# this check's own list and the files that name the removed paths as data: the public build's manifests and the free
# readers' own guard (test_os_free_readers bans these names from the free path)
EXEMPT = {"scripts/paid_code_removed.txt", "scripts/check_paid_code.py", "scripts/private_paths.txt",
          "scripts/reader_classification.txt", "scripts/public_build.py", "backend/tests/test_os_free_readers.py"}
CODE = {".py", ".mjs", ".js", ".ts", ".tsx", ".jsx", ".sh", ".yml", ".yaml", ".json", ".cjs"}


def removed() -> list[str]:
    out = []
    for line in LIST.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def tracked() -> list[str]:
    got = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout.decode()
    return [p for p in got.split("\0") if p]


def is_removed(rel: str, paths: list[str]) -> bool:
    return any(rel.startswith(p) if p.endswith("/") else rel == p for p in paths)


def names(paths: list[str]) -> tuple[set[str], set[str], list[str]]:
    """(python module names, JS specifier stems, path fragments) the removed code is imported or run by."""
    py, js, frags = set(), set(), []
    for p in paths:
        frags.append(p.rstrip("/"))
        if p.startswith("backend/"):
            frags.append(p[len("backend/"):].rstrip("/"))
        if p.endswith("/"):
            mod = p.rstrip("/").replace("/", ".")
            py |= {mod, mod.removeprefix("backend.")}
        elif p.endswith(".py"):
            mod = p[:-3].replace("/", ".")
            py |= {mod, mod.removeprefix("backend.")}
        elif p.endswith((".mjs", ".ts", ".js", ".tsx", ".jsx")) and "/test" not in p:
            js.add(Path(p).name.rsplit(".", 1)[0])
    # a bare name is kept only for a removed package folder under backend/ (imported as ``import <name>``)
    bare = {p.rstrip("/").split("/", 1)[1] for p in paths if p.startswith("backend/") and p.endswith("/") and p.count("/") == 2}
    py = {m for m in py if "." in m or m in bare}
    return py, js, [f for f in frags if "/" in f or f in bare]


def _py_imports(text: str):
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield a.name, node.lineno
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module, node.lineno
            for a in node.names:
                yield f"{node.module}.{a.name}", node.lineno


_JS_SPEC = re.compile(r"""(?:\bfrom\s+|\bimport\s*\(\s*|\bimport\s+|\brequire\s*\(\s*)["']([^"'\n]+)["']""")
_JS_REL_SPEC = re.compile(
    r"""(?:\bfrom[^\S\r\n]+|\bimport[^\S\r\n]*\([^\S\r\n]*|\bimport[^\S\r\n]+|\brequire[^\S\r\n]*\([^\S\r\n]*)["'](\.[^"'\r\n]*)["']"""
)
_RUN_M_RX = re.compile(r"-m[^\S\r\n]+([\w.]+)")
_RUN_Q_RX = re.compile(r"""["']([\w]+(?:\.[\w]+)+)["']""")
_PY_IMPORT_HINT = re.compile(
    r"\bfrom[^\S\r\n]+([\w]+(?:[^\S\r\n]*\.[^\S\r\n]*[\w]+)*)[^\S\r\n]+import[^\S\r\n]+(\([^)]*\)|(?:[^\n#;\\]|\\[\r\n]+)+)"
    r"|\bimport[^\S\r\n]+((?:[^\n#;\\]|\\[\r\n]+)+)"
)
_GENERIC_PY_PARTS = frozenset({"backend", "reading", "tests", "scripts"})


def _may_import_py(text: str, py: set[str]) -> bool:
    """Fast regex pre-check before ast.parse; returns True if any import/from statement could match py."""
    for m in _PY_IMPORT_HINT.finditer(text):
        from_mod = m.group(1)
        if from_mod is not None:
            mod = re.sub(r"\s+", "", from_mod)
            imported = m.group(2)
            for p in py:
                if mod == p or mod.startswith(p + "."):
                    return True
                if p.startswith(mod + "."):
                    nxt = p[len(mod) + 1:].split(".", 1)[0]
                    if nxt in imported:
                        return True
        else:
            for item in m.group(3).split(","):
                tok = item.strip().split(None, 1)[0] if item.strip() else ""
                if tok and any(tok == p or tok.startswith(p + ".") for p in py):
                    return True
    return False


def _min_substrings(items: set[str] | list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Keep only minimal strings: drop any string that already contains a shorter one."""
    out: list[str] = []
    for s in sorted(set(items), key=len):
        if s and not any(o in s for o in out):
            out.append(s)
    return tuple(out)


def _git_grep_files(needles: tuple[str, ...], pathspecs: list[str]) -> set[str] | None:
    """Return tracked files matching any literal needle via git grep, or None on git error."""
    if not needles:
        return set()
    res = subprocess.run(
        ["git", "grep", "-F", "-l", "-z", "-f", "-", *pathspecs],
        cwd=ROOT,
        input=("\n".join(needles) + "\n").encode("utf-8"),
        capture_output=True,
    )
    if res.returncode == 1:
        return set()
    if res.returncode != 0:
        return None
    return {p for p in res.stdout.decode("utf-8", "replace").split("\0") if p}


def problems() -> list[str]:
    paths = removed()
    files = tracked()
    out = [f"{rel}: removed paid code is tracked again" for rel in files if is_removed(rel, paths)]
    py, js, frags = names(paths)
    py_parts = tuple(tuple(m.split(".")) for m in py)
    py_dotted = tuple(sorted(x for x in py if "." in x))
    min_frags = _min_substrings(frags)
    min_py_dotted = _min_substrings(py_dotted)
    file_stems = {r.rsplit(".", 1)[0] for r in paths if not r.endswith("/")}
    dir_prefixes = tuple(r for r in paths if r.endswith("/"))
    frag_rx = (
        re.compile(r"(?<![\w.-])(?:" + "|".join(re.escape(f) for f in sorted(frags, key=len, reverse=True)) + r")(?![\w-])")
        if frags
        else None
    )

    # Prefilter tracked CODE files in C via git grep (two parallel passes: non-AST literals + Python import parts).
    # Falls back to scanning all tracked files if git grep fails for any reason.
    code_specs = ["--", *(f"*{ext}" for ext in sorted(CODE)), ":!docs/**", ":!backend/tests/fixtures/**"]
    py_specs = ["--", "*.py", ":!docs/**", ":!backend/tests/fixtures/**"]

    js_needles: set[str] = set()
    for p in paths:
        if p.endswith("/"):
            js_needles.add(f"/{p.rstrip('/').rsplit('/', 1)[-1]}/")
        else:
            js_needles.add(f"/{p.rsplit('/', 1)[-1].rsplit('.', 1)[0]}")
    code_needles = _min_substrings((*min_frags, *min_py_dotted, *js_needles))

    py_needles_set: set[str] = set()
    for parts in py_parts:
        specific = [p for p in parts if p not in _GENERIC_PY_PARTS] or list(parts)
        py_needles_set.add(max(specific, key=len))
    py_needles = _min_substrings(py_needles_set)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_code = pool.submit(_git_grep_files, code_needles, code_specs)
        f_py = pool.submit(_git_grep_files, py_needles, py_specs)
        code_cands = f_code.result()
        py_cands = f_py.result()

    if code_cands is None or py_cands is None:
        candidates = files
        py_only: set[str] = set()
    else:
        candidates = sorted(code_cands | py_cands)
        py_only = py_cands - code_cands

    for rel in candidates:
        if rel in EXEMPT or is_removed(rel, paths) or Path(rel).suffix not in CODE or "node_modules" in rel \
                or rel.startswith("docs/"):          # documentation and its test-run records name history, not code
            continue
        path = ROOT / rel
        if rel.startswith("backend/tests/fixtures/") or (path.exists() and path.stat().st_size > 2 * 1024 * 1024):
            continue    # recorded data, not code
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        lines: list[str] | None = None

        def get_lines() -> list[str]:
            nonlocal lines
            if lines is None:
                lines = text.splitlines()
            return lines

        def optional(n: int) -> bool:
            ls = get_lines()
            return 0 < n <= len(ls) and "public-build: optional" in ls[n - 1]

        if rel.endswith(".py") and _may_import_py(text, py):
            for mod, n in _py_imports(text):
                if any(mod == m or mod.startswith(m + ".") for m in py) and not optional(n):
                    out.append(f"{rel}:{n}: imports {mod}")

        if rel in py_only:
            continue

        if ('".' in text or "'." in text) and ("from" in text or "import" in text or "require" in text):
            rel_dir = os.path.dirname(rel)
            for m in _JS_REL_SPEC.finditer(text):
                spec = m.group(1)
                target = os.path.normpath(os.path.join(rel_dir, spec)).replace(os.sep, "/")
                stem = target.rsplit(".", 1)[0] if Path(target).suffix else target
                if stem in file_stems or any(target.startswith(r) for r in dir_prefixes):
                    n = text.count("\n", 0, m.start()) + 1
                    if not optional(n):
                        out.append(f"{rel}:{n}: imports {spec}")

        if frag_rx is not None and any(f in text for f in min_frags):
            for n, line in enumerate(get_lines(), 1):
                if "public-build: optional" in line:
                    continue
                for m in frag_rx.finditer(line):
                    out.append(f"{rel}:{n}: names {m.group(0)}")

        if min_py_dotted and any(x in text for x in min_py_dotted):
            for n, line in enumerate(get_lines(), 1):
                if "public-build: optional" in line:
                    continue
                for mod in _RUN_M_RX.findall(line) + _RUN_Q_RX.findall(line):
                    if any(mod == x or mod.startswith(x + ".") for x in py_dotted):
                        out.append(f"{rel}:{n}: runs {mod}")
    return sorted(set(out))


def main() -> int:
    found = problems()
    for p in found:
        print("PAID CODE", p)
    print(f"check_paid_code: {len(found)} problem(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
