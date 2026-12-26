#!/usr/bin/env python3
"""Package layered delta patch releases and resource metadata for IBK-openBIM desktop.

Implements the ``ibk.patch_manifest.v1`` contract shared with ``desktop/src-tauri/src/patch_updater.rs``:

* ``make_patch_release.py build`` (or default without subcommand):
  Packages 6 deterministic ``.tar.gz`` delta layers (``app_code``, ``frontend_static``, ``mcp_server``,
  ``python_deps``, ``dwg2dxf``, ``shell_bin``) from ``desktop/build/resources`` + the compiled shell
  executable, and writes ``patch-manifest.json`` (ready for ``tauri signer sign``).

* ``make_patch_release.py write-build-info``:
  Computes exact per-layer ``content_sha256`` hashes using the same function as ``build`` and writes
  ``resources/BUILD-INFO.json`` so installed apps skip unchanged layers on update.

* ``make_patch_release.py prune-python``:
  Removes non-runtime bloat (``tests/``, ``test/``, ``docs/``, ``examples/``, ``pip/``, ``setuptools/``,
  ``wheel/``, ``*.pdb``, ``*.lib``, ``*.a``, ``*.h``, ``*.pyi``) from the bundled Python tree while
  keeping all runtime code (including ``numpy/testing`` used by ``trimesh``), binaries, data files,
  and distribution metadata intact.

* ``make_patch_release.py write-minimal-frontend-pkg``:
  Generates a minimal ``app/frontend/package.json`` pinned from ``frontend/package-lock.json`` containing
  only the pure-JS packages actually imported by the bundled Node reader scripts (no React, Three, ONNX,
  or native canvas bindings).

Standard library only (runs on host Python 3.9+ and bundled Windows Python 3.12).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as _dt
import gzip
import hashlib
import json
import os
import shutil
import stat
import sys
import tarfile
from pathlib import Path
from urllib.parse import quote

SCHEMA_VERSION = "ibk.patch_manifest.v1"
CHUNK_SIZE = 1 << 20

# Minimal Node runtime packages imported by mcp/scripts/{engine_cli,os_read_cli,reading_cli}.mjs
# and frontend/src/{lib,suites} when invoked under OTP_NODE.
MINIMAL_FRONTEND_RUNTIME_DEPS: tuple[str, ...] = (
    "@turf/boolean-contains",
    "@turf/boolean-overlap",
    "@turf/difference",
    "@turf/helpers",
    "flatbush",
    "jsts",
    "kdbush",
    "pdfjs-dist",
    "robust-predicates",
)

DWG2DXF_CANDIDATES: tuple[str, ...] = ("dwg2dxf.exe", "Dwg2Dxf.exe", "dwg2dxf")

PRUNE_DIR_NAMES: frozenset[str] = frozenset({"tests", "test", "docs", "examples"})
PRUNE_SITE_TOP_DIRS: frozenset[str] = frozenset({"pip", "setuptools", "wheel", "pkg_resources", "_distutils_hack"})
PRUNE_SITE_DISTINFO_PREFIXES: tuple[str, ...] = ("pip-", "setuptools-", "wheel-")
PRUNE_STDLIB_DIRS: frozenset[str] = frozenset({"test", "ensurepip", "idlelib", "turtledemo"})
PRUNE_FILE_SUFFIXES: frozenset[str] = frozenset({".pdb", ".lib", ".a", ".h", ".pyi"})
EXEC_SUFFIXES: frozenset[str] = frozenset({".exe", ".dll", ".pyd", ".so", ".dylib", ".sh"})


def file_sha256(path: Path) -> str:
    """Return lowercase hex SHA-256 of a file."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK_SIZE), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_excluded(rel_posix: str, exclude_prefixes: tuple[str, ...]) -> bool:
    for prefix in exclude_prefixes:
        clean = prefix.strip("/")
        if not clean:
            continue
        if rel_posix == clean or rel_posix.startswith(clean + "/"):
            return True
    return False


def _is_pycache_entry(rel_parts: tuple[str, ...], name: str) -> bool:
    if "__pycache__" in rel_parts:
        return True
    return name.endswith((".pyc", ".pyo"))


def _iter_layer_files(
    root: Path,
    *,
    exclude_prefixes: tuple[str, ...] = (),
    skip_pycache: bool = True,
    skip_redundant_pyc: bool = False,
) -> list[tuple[str, Path]]:
    """Return sorted ``(posix_rel_path, full_path)`` entries under ``root``."""
    entries: list[tuple[str, Path]] = []
    if not root.is_dir():
        return entries
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        rel_dir = base.relative_to(root)
        rel_dir_posix = "" if rel_dir == Path(".") else rel_dir.as_posix()

        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if skip_pycache and d == "__pycache__":
                continue
            cand_rel = f"{rel_dir_posix}/{d}" if rel_dir_posix else d
            if _is_excluded(cand_rel, exclude_prefixes):
                continue
            if (base / d).is_symlink():
                # Skip directory symlinks to avoid cycles; regular files/file symlinks handled below.
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            full = base / fname
            rel_path = full.relative_to(root)
            rel_posix = rel_path.as_posix()
            if _is_excluded(rel_posix, exclude_prefixes):
                continue
            if skip_pycache and _is_pycache_entry(rel_path.parts, fname):
                continue
            if skip_redundant_pyc and "__pycache__" in rel_path.parts and fname.endswith(".pyc"):
                stem = fname.split(".", 1)[0]
                if (base.parent / f"{stem}.py").is_file():
                    continue
            entries.append((rel_posix, full))

    entries.sort(key=lambda item: item[0])
    return entries


def dir_content_sha256(root: Path, *, exclude_prefixes: tuple[str, ...] = ()) -> str:
    """Deterministic content hash for a directory layer.

    Matches ``patch_updater.rs``: lowercase SHA-256 over sorted
    ``"{posix_rel_path}\\0{file_sha256}\\n"`` lines, skipping ``__pycache__/`` and ``*.pyc``.
    """
    h = hashlib.sha256()
    for rel_posix, full in _iter_layer_files(root, exclude_prefixes=exclude_prefixes, skip_pycache=True):
        if not full.is_file():
            continue
        digest = file_sha256(full)
        h.update(f"{rel_posix}\0{digest}\n".encode("utf-8", "surrogateescape"))
    return h.hexdigest()


def find_site_packages(resources_dir: Path) -> Path | None:
    """Locate ``site-packages`` inside ``<resources>/python`` (Windows or Unix layout)."""
    py_dir = resources_dir / "python"
    win_site = py_dir / "Lib" / "site-packages"
    if win_site.is_dir():
        return win_site
    lib_dir = py_dir / "lib"
    if lib_dir.is_dir():
        for cand in sorted(lib_dir.glob("python*/site-packages")):
            if cand.is_dir():
                return cand
    direct = py_dir / "site-packages"
    if direct.is_dir():
        return direct
    return None


def find_dwg2dxf_exe(resources_dir: Path) -> Path | None:
    """Locate the bundled ``dwg2dxf`` executable under ``<resources>/dwg2dxf``."""
    dwg_dir = resources_dir / "dwg2dxf"
    if not dwg_dir.is_dir():
        return None
    for name in DWG2DXF_CANDIDATES:
        cand = dwg_dir / name
        if cand.is_file():
            return cand
    return None


def compute_resource_layer_hashes(resources_dir: Path, lock_path: Path) -> dict[str, str]:
    """Compute per-layer ``content_sha256`` hashes for ``BUILD-INFO.json`` and ``patch-manifest.json``."""
    tasks: list[tuple[str, object]] = []
    app_dir = resources_dir / "app"
    if app_dir.is_dir():
        tasks.append(("app_code", lambda: dir_content_sha256(app_dir, exclude_prefixes=("backend/static",))))
    static_dir = app_dir / "backend" / "static"
    if static_dir.is_dir():
        tasks.append(("frontend_static", lambda: dir_content_sha256(static_dir)))
    mcp_dir = resources_dir / "mcp-server"
    if mcp_dir.is_dir() and (mcp_dir / "index.js").is_file():
        tasks.append(("mcp_server", lambda: dir_content_sha256(mcp_dir)))
    if lock_path.is_file():
        tasks.append(("python_deps", lambda: file_sha256(lock_path)))
    dwg_exe = find_dwg2dxf_exe(resources_dir)
    if dwg_exe is not None:
        tasks.append(("dwg2dxf", lambda p=dwg_exe: file_sha256(p)))

    if len(tasks) <= 1:
        return {name: fn() for name, fn in tasks}

    workers = min(len(tasks), os.cpu_count() or 4)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [(name, pool.submit(fn)) for name, fn in tasks]
        return {name: fut.result() for name, fut in futs}


def _file_mode(path: Path) -> int:
    try:
        st = path.stat()
        if st.st_mode & stat.S_IXUSR:
            return 0o755
    except OSError:
        pass
    if path.suffix.lower() in EXEC_SUFFIXES or path.name == "dwg2dxf" or path.name == "opentakeoff":
        return 0o755
    return 0o644


def write_deterministic_targz(entries: list[tuple[str, Path]], out_path: Path, *, compresslevel: int = 6) -> tuple[str, int]:
    """Write a deterministic ``.tar.gz`` archive from ``(arcname, src_path)`` pairs.

    Returns ``(sha256_hex, size_bytes)``.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    try:
        with tmp_path.open("wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=compresslevel) as gz:
                with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
                    emitted_dirs: set[str] = set()
                    for arcname, src in sorted(entries, key=lambda item: item[0]):
                        # patch_updater.rs rejects symlinks/hardlinks/devices for tar-slip safety:
                        # dereference regular file symlinks as REGTYPE and skip broken/non-file entries.
                        if not src.is_file():
                            continue
                        parts = arcname.split("/")
                        for idx in range(1, len(parts)):
                            dname = "/".join(parts[:idx])
                            if dname not in emitted_dirs:
                                emitted_dirs.add(dname)
                                dinfo = tarfile.TarInfo(name=dname)
                                dinfo.type = tarfile.DIRTYPE
                                dinfo.mode = 0o755
                                dinfo.mtime = 0
                                dinfo.uid = 0
                                dinfo.gid = 0
                                dinfo.uname = ""
                                dinfo.gname = ""
                                tf.addfile(dinfo)
                        info = tarfile.TarInfo(name=arcname)
                        info.type = tarfile.REGTYPE
                        info.mtime = 0
                        info.uid = 0
                        info.gid = 0
                        info.uname = ""
                        info.gname = ""
                        info.mode = _file_mode(src)
                        info.size = src.stat().st_size
                        with src.open("rb") as f:
                            tf.addfile(info, f)
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return file_sha256(out_path), out_path.stat().st_size


def build_patch_release(
    *,
    resources_dir: Path | None,
    out_dir: Path,
    version: str,
    platform: str,
    base_url: str,
    lock_path: Path | None,
    shell_bin: Path | None = None,
    notes: str = "",
    release_url: str | None = None,
    fallback_installer: Path | None = None,
    published_at: str | None = None,
    layers_only: bool = False,
    finalize_only: bool = False,
    layers_meta_path: Path | None = None,
) -> dict:
    """Package all available delta layers into ``out_dir`` and write ``patch-manifest.json``.

    Supports 2-phase execution so resource layers can be compressed concurrently while ``makensis`` builds:
      * ``layers_only=True`` compresses layers in parallel and writes intermediate metadata JSON.
      * ``finalize_only=True`` loads that metadata, optionally packages ``shell_bin``, hashes
        ``fallback_installer``, and writes ``patch-manifest.json``.
    """
    if layers_only and finalize_only:
        raise ValueError("layers_only and finalize_only are mutually exclusive")

    clean_version = version.lstrip("v").strip()
    if not clean_version:
        raise ValueError("version must not be empty")

    out_dir.mkdir(parents=True, exist_ok=True)
    base = base_url.rstrip("/")
    default_meta_path = out_dir / ".patch-layers-meta.json"
    meta_path = layers_meta_path or default_meta_path

    def _pack_layer(layer_name: str, entries: list[tuple[str, Path]], content_sha: str) -> tuple[str, dict]:
        filename = f"ibk-patch-{clean_version}-{platform}-{layer_name}.tar.gz"
        archive_path = out_dir / filename
        archive_sha, archive_size = write_deterministic_targz(entries, archive_path)
        return layer_name, {
            "filename": filename,
            "url": f"{base}/{quote(filename)}",
            "sha256": archive_sha,
            "size": archive_size,
            "content_sha256": content_sha,
        }

    layers_manifest: dict[str, dict] = {}

    if finalize_only:
        if not meta_path.is_file():
            raise FileNotFoundError(f"prebuilt layers metadata not found: {meta_path}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("version") != clean_version or meta.get("platform") != platform:
            raise ValueError(
                f"layers metadata mismatch: got ({meta.get('version')}, {meta.get('platform')}), "
                f"expected ({clean_version}, {platform})"
            )
        for layer_name, info in meta.get("layers", {}).items():
            archive_path = out_dir / info["filename"]
            if not archive_path.is_file():
                raise FileNotFoundError(f"prebuilt layer archive missing: {archive_path}")
            if archive_path.stat().st_size != info["size"]:
                raise ValueError(
                    f"prebuilt layer size mismatch for {layer_name}: "
                    f"{archive_path.stat().st_size} != {info['size']}"
                )
            layers_manifest[layer_name] = {
                **info,
                "url": f"{base}/{quote(info['filename'])}",
            }
        if shell_bin is not None:
            if not shell_bin.is_file():
                raise FileNotFoundError(f"shell binary does not exist: {shell_bin}")
            shell_hash = file_sha256(shell_bin)
            _, shell_meta = _pack_layer("shell_bin", [(shell_bin.name, shell_bin)], shell_hash)
            layers_manifest["shell_bin"] = shell_meta
        if not layers_manifest:
            raise RuntimeError(f"no layers present in {meta_path}")
    else:
        if resources_dir is None or not resources_dir.is_dir():
            raise FileNotFoundError(f"resources directory does not exist: {resources_dir}")
        if lock_path is None:
            raise ValueError("lock_path is required unless finalize_only=True")

        content_hashes = compute_resource_layer_hashes(resources_dir, lock_path)

        layer_specs: list[tuple[str, list[tuple[str, Path]], str]] = []

        app_dir = resources_dir / "app"
        if app_dir.is_dir():
            app_entries = _iter_layer_files(app_dir, exclude_prefixes=("backend/static",), skip_pycache=True)
            layer_specs.append(("app_code", app_entries, content_hashes["app_code"]))

        static_dir = app_dir / "backend" / "static"
        if static_dir.is_dir():
            static_entries = _iter_layer_files(static_dir, skip_pycache=True)
            layer_specs.append(("frontend_static", static_entries, content_hashes["frontend_static"]))

        mcp_dir = resources_dir / "mcp-server"
        if mcp_dir.is_dir() and (mcp_dir / "index.js").is_file():
            mcp_entries = _iter_layer_files(mcp_dir, skip_pycache=True)
            layer_specs.append(("mcp_server", mcp_entries, content_hashes["mcp_server"]))

        site_dir = find_site_packages(resources_dir)
        if site_dir is not None and lock_path.is_file():
            py_entries = _iter_layer_files(site_dir, skip_pycache=False, skip_redundant_pyc=True)
            layer_specs.append(("python_deps", py_entries, content_hashes["python_deps"]))

        dwg_exe = find_dwg2dxf_exe(resources_dir)
        if dwg_exe is not None:
            dwg_entries = _iter_layer_files(resources_dir / "dwg2dxf", skip_pycache=True)
            layer_specs.append(("dwg2dxf", dwg_entries, content_hashes["dwg2dxf"]))

        if shell_bin is not None:
            if not shell_bin.is_file():
                raise FileNotFoundError(f"shell binary does not exist: {shell_bin}")
            shell_hash = file_sha256(shell_bin)
            layer_specs.append(("shell_bin", [(shell_bin.name, shell_bin)], shell_hash))

        if not layer_specs:
            raise RuntimeError(f"no delta layers found under {resources_dir}")

        # zlib/gzip releases the GIL in C, so ThreadPoolExecutor saturates CPU cores without spawn overhead.
        workers = max(1, min(len(layer_specs), os.cpu_count() or 4))
        if workers == 1:
            packed = [_pack_layer(name, entries, csha) for name, entries, csha in layer_specs]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(_pack_layer, name, entries, csha) for name, entries, csha in layer_specs]
                packed = [fut.result() for fut in futs]
        for layer_name, info in packed:
            layers_manifest[layer_name] = info

        if layers_only:
            meta_payload = {
                "schema": "ibk.patch_layers_meta.v1",
                "version": clean_version,
                "platform": platform,
                "layers": layers_manifest,
            }
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_meta = meta_path.with_suffix(meta_path.suffix + ".tmp")
            tmp_meta.write_text(json.dumps(meta_payload, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp_meta, meta_path)
            return meta_payload

    manifest: dict = {
        "schema": SCHEMA_VERSION,
        "version": clean_version,
        "published_at": published_at or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "notes": notes,
        "platform": platform,
        "layers": layers_manifest,
    }
    if release_url:
        manifest["release_url"] = release_url

    if fallback_installer is not None and fallback_installer.is_file():
        fb_name = fallback_installer.name
        manifest["fallback_installer"] = {
            "url": f"{base}/{quote(fb_name)}",
            "filename": fb_name,
            "sha256": file_sha256(fallback_installer),
            "size": fallback_installer.stat().st_size,
        }

    manifest_path = out_dir / "patch-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if finalize_only and layers_meta_path is None and default_meta_path.exists():
        default_meta_path.unlink(missing_ok=True)
    return manifest


def write_build_info(
    *,
    resources_dir: Path,
    lock_path: Path,
    commit: str,
    target: str,
    python_ver: str,
    node_ver: str,
    version: str | None = None,
    tauri_conf: Path | None = None,
    mcp_server_version: str | None = None,
    out_path: Path | None = None,
) -> dict:
    """Compute layer ``content_sha256`` hashes and write ``BUILD-INFO.json``."""
    resolved_version = (version or "").lstrip("v").strip()
    if not resolved_version and tauri_conf is not None and tauri_conf.is_file():
        resolved_version = str(json.loads(tauri_conf.read_text(encoding="utf-8")).get("version", "")).lstrip("v").strip()

    if mcp_server_version is None:
        mcp_pkg = resources_dir / "mcp-server" / "package.json"
        if mcp_pkg.is_file():
            mcp_server_version = str(json.loads(mcp_pkg.read_text(encoding="utf-8")).get("version", "none"))
        else:
            mcp_server_version = "none"

    lock_sha = file_sha256(lock_path) if lock_path.is_file() else ""
    layers = compute_resource_layer_hashes(resources_dir, lock_path)

    info: dict = {
        "version": resolved_version,
        "commit": commit.strip(),
        "target": target.strip(),
        "python": python_ver.strip(),
        "node": node_ver.strip(),
        "mcp_server": mcp_server_version,
        "lock_sha256": lock_sha,
        "layers": layers,
    }
    dest = out_path or (resources_dir / "BUILD-INFO.json")
    payload = json.dumps(info, indent=2) + "\n"
    # Replace only when contents differ so incremental builds preserve mtime.
    if not dest.is_file() or dest.read_text(encoding="utf-8") != payload:
        dest.write_text(payload, encoding="utf-8")
    return info


def prune_python_tree(python_dir: Path) -> dict[str, int]:
    """Prune non-runtime bloat from bundled ``python/`` and ``site-packages``."""
    removed_dirs = 0
    removed_files = 0
    freed_bytes = 0

    def _rm_dir(path: Path) -> None:
        nonlocal removed_dirs, removed_files, freed_bytes
        if not path.is_dir() or path.is_symlink():
            return
        for root_s, _, files in os.walk(path):
            for fn in files:
                fp = Path(root_s) / fn
                try:
                    if not fp.is_symlink():
                        freed_bytes += fp.stat().st_size
                except OSError:
                    pass
                removed_files += 1
        shutil.rmtree(path, ignore_errors=True)
        removed_dirs += 1

    def _rm_file(path: Path) -> None:
        nonlocal removed_files, freed_bytes
        try:
            if not path.is_symlink():
                freed_bytes += path.stat().st_size
            path.unlink()
            removed_files += 1
        except OSError:
            pass

    if not python_dir.is_dir():
        return {"removed_dirs": 0, "removed_files": 0, "freed_bytes": 0}

    # 1. Remove build-time installers/packaging tools from site-packages.
    site_candidates: list[Path] = []
    win_site = python_dir / "Lib" / "site-packages"
    if win_site.is_dir():
        site_candidates.append(win_site)
    if (python_dir / "lib").is_dir():
        site_candidates.extend(p for p in (python_dir / "lib").glob("python*/site-packages") if p.is_dir())
    if (python_dir / "site-packages").is_dir():
        site_candidates.append(python_dir / "site-packages")

    for site in site_candidates:
        for child in list(site.iterdir()):
            if not child.is_dir():
                continue
            name = child.name
            if name in PRUNE_SITE_TOP_DIRS:
                _rm_dir(child)
            elif name.endswith(".dist-info") and name.lower().startswith(PRUNE_SITE_DISTINFO_PREFIXES):
                _rm_dir(child)

    # 2. Remove large non-runtime stdlib directories (test suite, ensurepip, IDLE, turtledemo).
    stdlib_candidates: list[Path] = []
    if (python_dir / "Lib").is_dir():
        stdlib_candidates.append(python_dir / "Lib")
    if (python_dir / "lib").is_dir():
        stdlib_candidates.extend(p for p in (python_dir / "lib").glob("python3.*") if p.is_dir())
    for stdlib in stdlib_candidates:
        for name in PRUNE_STDLIB_DIRS:
            cand = stdlib / name
            if cand.is_dir():
                _rm_dir(cand)

    # 3. Walk the tree and remove tests/, test/, docs/, examples/ (preserving runtime testing/ like numpy/testing) and *.pdb/*.lib/*.a/*.h/*.pyi.
    for dirpath, dirnames, filenames in os.walk(python_dir):
        base = Path(dirpath)
        # Never prune inside *.dist-info metadata directories.
        if any(part.endswith(".dist-info") for part in base.relative_to(python_dir).parts):
            dirnames[:] = []
            continue

        kept_dirs: list[str] = []
        for d in dirnames:
            full = base / d
            if d in PRUNE_DIR_NAMES and not full.is_symlink():
                _rm_dir(full)
            else:
                kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fn in filenames:
            full = base / fn
            if full.suffix.lower() in PRUNE_FILE_SUFFIXES:
                _rm_file(full)

    # 4. Drop orphaned __pycache__/*.pyc whose source .py was pruned.
    for cache in list(python_dir.rglob("__pycache__")):
        if not cache.is_dir() or cache.is_symlink():
            continue
        for pyc in list(cache.glob("*.pyc")):
            stem = pyc.name.split(".", 1)[0]
            if not (cache.parent / f"{stem}.py").is_file():
                _rm_file(pyc)
        try:
            if not any(cache.iterdir()):
                cache.rmdir()
                removed_dirs += 1
        except OSError:
            pass

    return {"removed_dirs": removed_dirs, "removed_files": removed_files, "freed_bytes": freed_bytes}


def write_minimal_frontend_pkg(lock_path: Path, pkg_path: Path, out_path: Path) -> dict:
    """Write a minimal ``package.json`` with only the Node reader runtime dependencies."""
    lock_packages = {}
    if lock_path.is_file():
        lock_packages = json.loads(lock_path.read_text(encoding="utf-8")).get("packages", {})
    pkg_deps = {}
    if pkg_path.is_file():
        pkg_deps = json.loads(pkg_path.read_text(encoding="utf-8")).get("dependencies", {})

    deps: dict[str, str] = {}
    for name in MINIMAL_FRONTEND_RUNTIME_DEPS:
        locked = lock_packages.get(f"node_modules/{name}", {}).get("version")
        spec = locked or pkg_deps.get(name)
        if not spec:
            raise ValueError(f"minimal frontend runtime dependency {name!r} missing from lock and package.json")
        deps[name] = str(spec)

    minimal = {
        "name": "spline-app-frontend-runtime",
        "private": True,
        "version": "0.1.0",
        "type": "module",
        "dependencies": deps,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(minimal, indent=2) + "\n"
    if not out_path.is_file() or out_path.read_text(encoding="utf-8") != payload:
        out_path.write_text(payload, encoding="utf-8")
    return minimal


def prune_node_modules(node_modules_dir: Path) -> dict[str, int]:
    """Remove source maps, TypeScript declaration files, and unused browser UI from minimal node_modules."""
    removed_dirs = 0
    removed_files = 0
    freed_bytes = 0
    if not node_modules_dir.is_dir():
        return {"removed_dirs": 0, "removed_files": 0, "freed_bytes": 0}

    def _rm_dir(path: Path) -> None:
        nonlocal removed_dirs, removed_files, freed_bytes
        if not path.is_dir() or path.is_symlink():
            return
        for root_s, _, files in os.walk(path):
            for fn in files:
                fp = Path(root_s) / fn
                try:
                    if not fp.is_symlink():
                        freed_bytes += fp.stat().st_size
                except OSError:
                    pass
                removed_files += 1
        shutil.rmtree(path, ignore_errors=True)
        removed_dirs += 1

    # Top-level @types and browser-only / type-only folders inside pdfjs-dist and jsts.
    for rel in ("@types", "pdfjs-dist/web", "pdfjs-dist/types", "jsts/types"):
        cand = node_modules_dir / rel
        if cand.is_dir():
            _rm_dir(cand)

    for dirpath, dirnames, filenames in os.walk(node_modules_dir):
        base = Path(dirpath)
        for fn in filenames:
            low = fn.lower()
            if low.endswith((".map", ".d.ts", ".d.mts", ".d.cts")):
                fp = base / fn
                try:
                    if not fp.is_symlink():
                        freed_bytes += fp.stat().st_size
                    fp.unlink()
                    removed_files += 1
                except OSError:
                    pass

    return {"removed_dirs": removed_dirs, "removed_files": removed_files, "freed_bytes": freed_bytes}


def _add_build_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--resources", type=Path, help="path to desktop/build/resources (required unless --finalize-only)")
    p.add_argument("--out-dir", required=True, type=Path, help="output folder for patch archives + patch-manifest.json")
    p.add_argument("--version", required=True, help="release version (e.g. 1.7.0)")
    p.add_argument("--platform", default="windows-x86_64", help="target platform key (e.g. windows-x86_64)")
    p.add_argument("--base-url", required=True, help="release download base URL")
    p.add_argument("--lock", type=Path, help="path to desktop/requirements.lock (required unless --finalize-only)")
    p.add_argument("--shell-bin", type=Path, help="path to compiled opentakeoff(.exe) shell binary")
    p.add_argument("--notes", default="", help="release notes summary")
    p.add_argument("--release-url", default="", help="GitHub release HTML URL")
    p.add_argument("--fallback-installer", type=Path, help="optional full installer (*-setup.exe) for fallback")
    p.add_argument("--published-at", help="optional ISO-8601 UTC timestamp")
    p.add_argument("--layers-only", action="store_true", help="compress layer .tar.gz archives and write intermediate metadata without patch-manifest.json")
    p.add_argument("--finalize-only", action="store_true", help="read prebuilt layer metadata, optionally pack --shell-bin, hash --fallback-installer, and write patch-manifest.json")
    p.add_argument("--layers-meta", type=Path, help="path for intermediate layer metadata JSON (defaults to <out-dir>/.patch-layers-meta.json)")


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    subcommands = {"build", "write-build-info", "prune-python", "write-minimal-frontend-pkg", "prune-node-modules"}
    if not raw_argv or raw_argv[0] not in subcommands and not raw_argv[0] in ("-h", "--help"):
        raw_argv = ["build", *raw_argv]

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="package delta layer archives and patch-manifest.json")
    _add_build_args(p_build)

    p_bi = sub.add_parser("write-build-info", help="write resources/BUILD-INFO.json with per-layer content_sha256")
    p_bi.add_argument("--resources", required=True, type=Path)
    p_bi.add_argument("--lock", required=True, type=Path)
    p_bi.add_argument("--commit", required=True)
    p_bi.add_argument("--target", required=True)
    p_bi.add_argument("--python", required=True, dest="python_ver")
    p_bi.add_argument("--node", required=True, dest="node_ver")
    p_bi.add_argument("--version", default="")
    p_bi.add_argument("--tauri-conf", type=Path)
    p_bi.add_argument("--mcp-server-version")
    p_bi.add_argument("--out", type=Path)

    p_prune = sub.add_parser("prune-python", help="prune test/doc/debug bloat from bundled Python directory")
    p_prune.add_argument("--python-dir", required=True, type=Path)

    p_fe = sub.add_parser("write-minimal-frontend-pkg", help="write minimal app/frontend/package.json")
    p_fe.add_argument("--lock", required=True, type=Path)
    p_fe.add_argument("--pkg", required=True, type=Path)
    p_fe.add_argument("--out", required=True, type=Path)

    p_nm = sub.add_parser("prune-node-modules", help="prune maps/types/browser UI from minimal frontend node_modules")
    p_nm.add_argument("--dir", required=True, type=Path)

    args = parser.parse_args(raw_argv)

    if args.cmd == "build":
        if args.layers_only and args.finalize_only:
            parser.error("--layers-only and --finalize-only cannot be used together")
        if not args.finalize_only and (args.resources is None or args.lock is None):
            parser.error("--resources and --lock are required unless --finalize-only is set")
        fb = args.fallback_installer if (args.fallback_installer and str(args.fallback_installer).strip()) else None
        sb = args.shell_bin if (args.shell_bin and str(args.shell_bin).strip()) else None
        manifest = build_patch_release(
            resources_dir=args.resources,
            out_dir=args.out_dir,
            version=args.version,
            platform=args.platform,
            base_url=args.base_url,
            lock_path=args.lock,
            shell_bin=sb,
            notes=args.notes,
            release_url=args.release_url or None,
            fallback_installer=fb,
            published_at=args.published_at,
            layers_only=args.layers_only,
            finalize_only=args.finalize_only,
            layers_meta_path=args.layers_meta,
        )
        summary = ", ".join(f"{k}={v['size'] / (1024 * 1024):.2f}MB" for k, v in manifest["layers"].items())
        if args.layers_only:
            meta_dest = args.layers_meta or (args.out_dir / ".patch-layers-meta.json")
            print(f"wrote prebuilt layers metadata {meta_dest} ({manifest['version']} {manifest['platform']}): {summary}")
        else:
            print(f"wrote {args.out_dir / 'patch-manifest.json'} ({manifest['version']} {manifest['platform']}): {summary}")
        return 0

    if args.cmd == "write-build-info":
        info = write_build_info(
            resources_dir=args.resources,
            lock_path=args.lock,
            commit=args.commit,
            target=args.target,
            python_ver=args.python_ver,
            node_ver=args.node_ver,
            version=args.version or None,
            tauri_conf=args.tauri_conf,
            mcp_server_version=args.mcp_server_version,
            out_path=args.out,
        )
        print(f"wrote {args.out or (args.resources / 'BUILD-INFO.json')}: version={info['version']} layers={sorted(info['layers'])}")
        return 0

    if args.cmd == "prune-python":
        stats = prune_python_tree(args.python_dir)
        print(
            f"pruned {args.python_dir}: {stats['removed_dirs']} dirs, "
            f"{stats['removed_files']} files, {stats['freed_bytes'] / (1024 * 1024):.1f} MB freed"
        )
        return 0

    if args.cmd == "write-minimal-frontend-pkg":
        minimal = write_minimal_frontend_pkg(args.lock, args.pkg, args.out)
        print(f"wrote {args.out}: {len(minimal['dependencies'])} runtime deps")
        return 0

    if args.cmd == "prune-node-modules":
        stats = prune_node_modules(args.dir)
        print(
            f"pruned {args.dir}: {stats['removed_dirs']} dirs, "
            f"{stats['removed_files']} files, {stats['freed_bytes'] / (1024 * 1024):.1f} MB freed"
        )
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
