"""Unit tests for desktop/scripts/make_patch_release.py and slim desktop packaging.

Run via:  pytest desktop/scripts/ -q
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

import check_artifacts  # noqa: E402
import make_patch_release as mpr  # noqa: E402
import make_update_manifest as mum  # noqa: E402


def _write(path: Path, data: str | bytes, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _make_synthetic_resources(root: Path, *, windows: bool = True) -> tuple[Path, Path, Path, Path]:
    """Create a realistic synthetic resources tree, requirements.lock, shell bin, and fallback installer."""
    res = root / "resources"
    lock = _write(root / "requirements.lock", "fastapi==0.143.0\npypdfium2==5.14.0\n")

    # app_code files + backend/static (frontend_static layer) + __pycache__ (must be ignored in hashes/app_code)
    _write(res / "app" / "backend" / "main.py", "print('hello backend')\n")
    _write(res / "app" / "backend" / "__pycache__" / "main.cpython-312.pyc", b"\x00\x01\x02pyc")
    _write(res / "app" / "backend" / "static" / "index.html", "<!doctype html><html></html>\n")
    _write(res / "app" / "backend" / "static" / "assets" / "main-abc123.js", "console.log('ui');\n")
    _write(res / "app" / "rules" / "default.json", '{"ok": true}\n')
    _write(res / "app" / "desktop" / "otp_desktop_entry.py", "import main\n")
    _write(res / "app" / "frontend" / "package.json", '{"type": "module"}\n')
    _write(res / "app" / "frontend" / "src" / "lib" / "sheets.js", "export const X = 1;\n")
    _write(res / "app" / "frontend" / "src" / "suites" / "mep" / "mepApi.js", "export const Y = 2;\n")
    _write(res / "app" / "frontend" / "node_modules" / "flatbush" / "index.js", "export default class {}\n")
    _write(res / "app" / "mcp" / "scripts" / "engine_cli.mjs", "console.log('{}');\n")
    _write(res / "app" / "LICENSE", "AGPL-3.0-only\n")

    # mcp-server
    _write(res / "mcp-server" / "index.js", "console.log('mcp');\n")
    _write(res / "mcp-server" / "package.json", '{"name":"opentakeoff-mcp","version":"1.7.0"}\n')
    _write(res / "mcp-server" / "node_modules" / "pdf-lib" / "index.js", "export {};\n")

    # python site-packages
    if windows:
        site = res / "python" / "Lib" / "site-packages"
        dwg_name = "dwg2dxf.exe"
        shell_name = "opentakeoff.exe"
    else:
        site = res / "python" / "lib" / "python3.12" / "site-packages"
        dwg_name = "dwg2dxf"
        shell_name = "opentakeoff"

    _write(site / "fastapi" / "__init__.py", "__version__ = '0.143.0'\n")
    _write(site / "fastapi" / "__pycache__" / "__init__.cpython-312.pyc", b"cached-pyc")
    _write(site / "pypdfium2" / "raw.dll", b"MZ\x90\x00fake-dll")

    # dwg2dxf
    _write(res / "dwg2dxf" / dwg_name, b"MZ-fake-dwg2dxf-binary")
    _write(res / "dwg2dxf" / "ACadSharp-LICENSE.txt", "MIT License\n")

    # shell binary and fallback installer
    shell_bin = _write(root / "target" / shell_name, b"MZ-fake-opentakeoff-shell-binary")
    installer = _write(root / "dist-in" / "IBK-openBIM_1.7.0_x64-setup.exe", b"NSIS-installer-bytes")
    return res, lock, shell_bin, installer


class PatchReleaseTest(unittest.TestCase):
    def test_end_to_end_windows_manifest_hashes_and_extraction_layout(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            res, lock, shell_bin, installer = _make_synthetic_resources(tmp, windows=True)
            out_dir = tmp / "dist"

            build_info = mpr.write_build_info(
                resources_dir=res,
                lock_path=lock,
                commit="abcdef123456",
                target="x86_64-pc-windows-msvc",
                python_ver="3.12.13+20260402",
                node_ver="22.14.0",
                version="v1.7.0",
            )
            self.assertEqual(build_info["version"], "1.7.0")
            self.assertEqual(build_info["lock_sha256"], mpr.file_sha256(lock))
            self.assertEqual(
                sorted(build_info["layers"]),
                ["app_code", "dwg2dxf", "frontend_static", "mcp_server", "python_deps"],
            )
            self.assertEqual(build_info["layers"]["python_deps"], build_info["lock_sha256"])

            manifest = mpr.build_patch_release(
                resources_dir=res,
                out_dir=out_dir,
                version="v1.7.0",
                platform="windows-x86_64",
                base_url="https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.7.0/",
                lock_path=lock,
                shell_bin=shell_bin,
                notes="IBK-openBIM 1.7.0 (stable)",
                release_url="https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.7.0",
                fallback_installer=installer,
                published_at="2026-12-13T17:00:00Z",
            )

            # Top-level contract fields (ibk.patch_manifest.v1)
            self.assertEqual(manifest["schema"], "ibk.patch_manifest.v1")
            self.assertEqual(manifest["version"], "1.7.0")
            self.assertEqual(manifest["published_at"], "2026-12-13T17:00:00Z")
            self.assertEqual(manifest["platform"], "windows-x86_64")
            self.assertEqual(manifest["notes"], "IBK-openBIM 1.7.0 (stable)")
            self.assertEqual(
                manifest["release_url"],
                "https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.7.0",
            )
            self.assertEqual(
                sorted(manifest["layers"]),
                ["app_code", "dwg2dxf", "frontend_static", "mcp_server", "python_deps", "shell_bin"],
            )

            # BUILD-INFO.json <-> patch-manifest.json content_sha256 parity
            for layer_name in ("app_code", "frontend_static", "mcp_server", "python_deps", "dwg2dxf"):
                self.assertEqual(
                    manifest["layers"][layer_name]["content_sha256"],
                    build_info["layers"][layer_name],
                    f"content_sha256 mismatch for {layer_name}",
                )
            self.assertEqual(
                manifest["layers"]["shell_bin"]["content_sha256"],
                mpr.file_sha256(shell_bin),
            )
            self.assertEqual(
                manifest["layers"]["dwg2dxf"]["content_sha256"],
                mpr.file_sha256(res / "dwg2dxf" / "dwg2dxf.exe"),
            )

            # Independent verification of directory layer content_sha256 format: "{posix_rel}\0{file_sha}\n"
            expected_static = hashlib.sha256(
                (
                    f"assets/main-abc123.js\0{mpr.file_sha256(res / 'app/backend/static/assets/main-abc123.js')}\n"
                    f"index.html\0{mpr.file_sha256(res / 'app/backend/static/index.html')}\n"
                ).encode("utf-8")
            ).hexdigest()
            self.assertEqual(manifest["layers"]["frontend_static"]["content_sha256"], expected_static)

            # Verify fallback_installer fields
            fb = manifest["fallback_installer"]
            self.assertEqual(fb["filename"], "IBK-openBIM_1.7.0_x64-setup.exe")
            self.assertEqual(
                fb["url"],
                "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.7.0/IBK-openBIM_1.7.0_x64-setup.exe",
            )
            self.assertEqual(fb["sha256"], mpr.file_sha256(installer))
            self.assertEqual(fb["size"], installer.stat().st_size)

            # Verify each archive exists, matches sha256/size, and extracts to the expected root layout
            extracted_files: dict[str, set[str]] = {}
            for name, meta in manifest["layers"].items():
                archive = out_dir / meta["filename"]
                self.assertTrue(archive.is_file(), f"missing archive {archive}")
                self.assertEqual(meta["sha256"], mpr.file_sha256(archive))
                self.assertEqual(meta["size"], archive.stat().st_size)
                self.assertTrue(meta["url"].endswith("/" + meta["filename"]))
                with tarfile.open(archive, "r:gz") as tf:
                    all_members = tf.getmembers()
                    for m in all_members:
                        self.assertTrue(
                            m.isfile() or m.isdir(),
                            f"disallowed tar entry type in {name}: {m.name} ({m.type!r})",
                        )
                        self.assertFalse(m.name.startswith("/") or ".." in m.name.split("/"))
                    members = [m.name for m in all_members if m.isfile()]
                extracted_files[name] = set(members)

            self.assertIn("backend/main.py", extracted_files["app_code"])
            self.assertIn("rules/default.json", extracted_files["app_code"])
            self.assertIn("desktop/otp_desktop_entry.py", extracted_files["app_code"])
            self.assertIn("frontend/src/lib/sheets.js", extracted_files["app_code"])
            self.assertIn("frontend/node_modules/flatbush/index.js", extracted_files["app_code"])
            self.assertIn("mcp/scripts/engine_cli.mjs", extracted_files["app_code"])
            self.assertFalse(
                any(p.startswith("backend/static") for p in extracted_files["app_code"]),
                "app_code must not bundle backend/static",
            )
            self.assertFalse(
                any("__pycache__" in p or p.endswith(".pyc") for p in extracted_files["app_code"]),
                "app_code must skip __pycache__ and .pyc",
            )

            self.assertEqual(extracted_files["frontend_static"], {"index.html", "assets/main-abc123.js"})
            self.assertEqual(
                extracted_files["mcp_server"],
                {"index.js", "package.json", "node_modules/pdf-lib/index.js"},
            )
            self.assertEqual(
                extracted_files["python_deps"],
                {"fastapi/__init__.py", "pypdfium2/raw.dll"},
            )
            self.assertEqual(
                extracted_files["dwg2dxf"],
                {"dwg2dxf.exe", "ACadSharp-LICENSE.txt"},
            )
            self.assertEqual(extracted_files["shell_bin"], {"opentakeoff.exe"})

            # Written JSON file matches return value
            disk_manifest = json.loads((out_dir / "patch-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(disk_manifest, manifest)

    def test_two_phase_layers_only_and_finalize_matches_single_pass(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            res, lock, shell_bin, installer = _make_synthetic_resources(tmp, windows=True)
            out_single = tmp / "dist-single"
            out_two = tmp / "dist-two"
            meta_file = tmp / "layers-meta.json"

            single = mpr.build_patch_release(
                resources_dir=res,
                out_dir=out_single,
                version="1.8.0",
                platform="windows-x86_64",
                base_url="https://example.test/dl/v1.8.0",
                lock_path=lock,
                shell_bin=shell_bin,
                notes="two-phase parity",
                release_url="https://example.test/tag/v1.8.0",
                fallback_installer=installer,
                published_at="2026-12-26T00:00:00Z",
            )

            # Phase 1: resource layers only (concurrent with makensis; no shell_bin or installer yet)
            meta = mpr.build_patch_release(
                resources_dir=res,
                out_dir=out_two,
                version="1.8.0",
                platform="windows-x86_64",
                base_url="https://example.test/dl/v1.8.0",
                lock_path=lock,
                layers_only=True,
                layers_meta_path=meta_file,
            )
            self.assertTrue(meta_file.is_file())
            self.assertFalse((out_two / "patch-manifest.json").exists())
            self.assertEqual(
                sorted(meta["layers"]),
                ["app_code", "dwg2dxf", "frontend_static", "mcp_server", "python_deps"],
            )

            # Phase 2: pack final post-bundle shell_bin, hash fallback installer, write patch-manifest.json
            two_phase = mpr.build_patch_release(
                resources_dir=None,
                out_dir=out_two,
                version="1.8.0",
                platform="windows-x86_64",
                base_url="https://example.test/dl/v1.8.0",
                lock_path=None,
                shell_bin=shell_bin,
                notes="two-phase parity",
                release_url="https://example.test/tag/v1.8.0",
                fallback_installer=installer,
                published_at="2026-12-26T00:00:00Z",
                finalize_only=True,
                layers_meta_path=meta_file,
            )
            self.assertEqual(two_phase, single)
            for name in single["layers"]:
                self.assertEqual(
                    (out_single / single["layers"][name]["filename"]).read_bytes(),
                    (out_two / two_phase["layers"][name]["filename"]).read_bytes(),
                )

    def test_determinism_across_mtimes_and_pycache(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            res, lock, shell_bin, _ = _make_synthetic_resources(tmp, windows=False)
            out1, out2 = tmp / "out1", tmp / "out2"

            m1 = mpr.build_patch_release(
                resources_dir=res, out_dir=out1, version="1.7.0", platform="linux-x86_64",
                base_url="https://example.test/dl/v1.7.0", lock_path=lock, shell_bin=shell_bin,
                published_at="2026-12-13T17:00:00Z",
            )
            # Mutate file mtimes and add extra __pycache__ file: hashes and archives must remain identical
            os.utime(res / "app" / "backend" / "main.py", (1234567, 1234567))
            _write(res / "app" / "backend" / "__pycache__" / "extra.cpython-312.pyc", b"noise")

            m2 = mpr.build_patch_release(
                resources_dir=res, out_dir=out2, version="1.7.0", platform="linux-x86_64",
                base_url="https://example.test/dl/v1.7.0", lock_path=lock, shell_bin=shell_bin,
                published_at="2026-12-13T17:00:00Z",
            )
            self.assertEqual(m1, m2)
            for name in m1["layers"]:
                self.assertEqual(
                    (out1 / m1["layers"][name]["filename"]).read_bytes(),
                    (out2 / m2["layers"][name]["filename"]).read_bytes(),
                )

    def test_coexistence_with_update_manifest_and_check_artifacts(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            res, lock, shell_bin, installer = _make_synthetic_resources(tmp, windows=True)
            dist = tmp / "dist"
            dist.mkdir()
            (dist / installer.name).write_bytes(installer.read_bytes())
            (dist / f"{installer.name}.sig").write_text("minisign-setup-sig\n", encoding="utf-8")

            mpr.build_patch_release(
                resources_dir=res, out_dir=dist, version="1.7.0", platform="windows-x86_64",
                base_url="https://example.test/dl/v1.7.0", lock_path=lock, shell_bin=shell_bin,
                fallback_installer=dist / installer.name,
            )
            (dist / "patch-manifest.json.sig").write_text("minisign-patch-sig\n", encoding="utf-8")

            latest = mum.build_manifest("v1.7.0", "https://example.test/dl/v1.7.0", [dist], "notes")
            self.assertEqual(sorted(latest["platforms"]), ["windows-x86_64", "windows-x86_64-nsis"])
            self.assertEqual(check_artifacts.check(dist), [])

    def test_prune_python_tree_removes_bloat_and_keeps_runtime(self):
        with tempfile.TemporaryDirectory() as td:
            py = Path(td) / "python"
            site = py / "Lib" / "site-packages"
            # Bloat to remove
            _write(site / "pip" / "__init__.py", "pip")
            _write(site / "pip-26.0.dist-info" / "METADATA", "Name: pip")
            _write(site / "setuptools" / "__init__.py", "setuptools")
            _write(site / "wheel" / "__init__.py", "wheel")
            _write(site / "numpy" / "_core" / "tests" / "test_math.py", "x")
            _write(site / "numpy" / "testing" / "tests" / "test_utils.py", "x")
            _write(site / "pkg" / "docs" / "guide.md", "doc")
            _write(site / "pkg" / "examples" / "demo.py", "demo")
            _write(site / "pkg" / "native.pdb", b"pdb")
            _write(site / "pkg" / "native.lib", b"lib")
            _write(site / "pkg" / "native.a", b"archive")
            _write(site / "pkg" / "header.h", "int x;")
            _write(site / "pkg" / "stub.pyi", "def f() -> int: ...")
            _write(py / "Lib" / "test" / "test_stdlib.py", "x")
            _write(py / "Lib" / "ensurepip" / "__init__.py", "x")
            _write(site / "pkg" / "__pycache__" / "orphan.cpython-312.pyc", b"stale")

            # Runtime files that MUST survive (including numpy/testing imported by trimesh)
            _write(site / "numpy" / "testing" / "__init__.py", "from ._private import utils\n")
            _write(site / "numpy" / "testing" / "_private" / "utils.py", "def assert_allclose(): pass\n")
            _write(site / "pkg" / "runtime.py", "OK = True\n")
            _write(site / "pkg" / "__pycache__" / "runtime.cpython-312.pyc", b"live-pyc")
            _write(site / "pkg" / "ext.pyd", b"pyd")
            _write(site / "pkg" / "lib.dll", b"dll")
            _write(site / "pkg" / "data.json", '{"k": 1}')
            _write(site / "pkg" / "table.dat", b"dat")
            _write(site / "pkg-1.0.dist-info" / "METADATA", "Name: pkg\n")

            stats = mpr.prune_python_tree(py)
            self.assertGreater(stats["removed_files"], 10)
            self.assertFalse((site / "pip").exists())
            self.assertFalse((site / "pip-26.0.dist-info").exists())
            self.assertFalse((site / "setuptools").exists())
            self.assertFalse((site / "wheel").exists())
            self.assertFalse((site / "numpy" / "_core" / "tests").exists())
            self.assertFalse((site / "numpy" / "testing" / "tests").exists())
            self.assertFalse((site / "pkg" / "docs").exists())
            self.assertFalse((site / "pkg" / "examples").exists())
            self.assertFalse((site / "pkg" / "native.pdb").exists())
            self.assertFalse((site / "pkg" / "native.lib").exists())
            self.assertFalse((site / "pkg" / "native.a").exists())
            self.assertFalse((site / "pkg" / "header.h").exists())
            self.assertFalse((site / "pkg" / "stub.pyi").exists())
            self.assertFalse((py / "Lib" / "test").exists())
            self.assertFalse((py / "Lib" / "ensurepip").exists())
            self.assertFalse((site / "pkg" / "__pycache__" / "orphan.cpython-312.pyc").exists())

            self.assertTrue((site / "numpy" / "testing" / "__init__.py").is_file())
            self.assertTrue((site / "numpy" / "testing" / "_private" / "utils.py").is_file())
            self.assertTrue((site / "pkg" / "runtime.py").is_file())
            self.assertTrue((site / "pkg" / "__pycache__" / "runtime.cpython-312.pyc").is_file())
            self.assertTrue((site / "pkg" / "ext.pyd").is_file())
            self.assertTrue((site / "pkg" / "lib.dll").is_file())
            self.assertTrue((site / "pkg" / "data.json").is_file())
            self.assertTrue((site / "pkg" / "table.dat").is_file())
            self.assertTrue((site / "pkg-1.0.dist-info" / "METADATA").is_file())

    def test_minimal_frontend_pkg_and_prune_node_modules(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            out_pkg = tmp / "package.json"
            minimal = mpr.write_minimal_frontend_pkg(
                ROOT / "frontend" / "package-lock.json",
                ROOT / "frontend" / "package.json",
                out_pkg,
            )
            self.assertEqual(minimal["type"], "module")
            deps = minimal["dependencies"]
            self.assertEqual(sorted(deps), sorted(mpr.MINIMAL_FRONTEND_RUNTIME_DEPS))
            for forbidden in (
                "onnxruntime-node", "onnxruntime-web", "@napi-rs/canvas", "three",
                "react", "react-dom", "react-router", "react-data-grid",
                "@azure/msal-browser", "ppu-paddle-ocr",
            ):
                self.assertNotIn(forbidden, deps)

            nm = tmp / "node_modules"
            _write(nm / "@types" / "geojson" / "index.d.ts", "export {};")
            _write(nm / "pdfjs-dist" / "web" / "viewer.mjs", "viewer")
            _write(nm / "pdfjs-dist" / "types" / "src" / "pdf.d.ts", "types")
            _write(nm / "pdfjs-dist" / "legacy" / "build" / "pdf.mjs", "runtime")
            _write(nm / "pdfjs-dist" / "legacy" / "build" / "pdf.mjs.map", "sourcemap")
            _write(nm / "pdfjs-dist" / "cmaps" / "Adobe-GB1-0.bcmap", b"cmap")
            _write(nm / "jsts" / "dist" / "jsts.min.js", "runtime")
            _write(nm / "jsts" / "types" / "jsts.d.ts", "types")

            mpr.prune_node_modules(nm)
            self.assertFalse((nm / "@types").exists())
            self.assertFalse((nm / "pdfjs-dist" / "web").exists())
            self.assertFalse((nm / "pdfjs-dist" / "types").exists())
            self.assertFalse((nm / "pdfjs-dist" / "legacy" / "build" / "pdf.mjs.map").exists())
            self.assertFalse((nm / "jsts" / "types").exists())
            self.assertTrue((nm / "pdfjs-dist" / "legacy" / "build" / "pdf.mjs").is_file())
            self.assertTrue((nm / "pdfjs-dist" / "cmaps" / "Adobe-GB1-0.bcmap").is_file())
            self.assertTrue((nm / "jsts" / "dist" / "jsts.min.js").is_file())

    def test_lean_lock_and_tauri_nsis_config_invariants(self):
        lock_text = (ROOT / "desktop" / "requirements.lock").read_text(encoding="utf-8")
        pins = {m.group(1).lower() for m in re.finditer(r"^([A-Za-z0-9_.-]+)==", lock_text, re.M)}
        for excluded in (
            "boto3", "botocore", "s3transfer", "jmespath", "pymupdf", "weasyprint",
            "pydyf", "pyphen", "tinycss2", "tinyhtml5", "cssselect2", "openai",
            "onnxruntime", "rapidocr-onnxruntime", "opencv-python", "pyclipper",
            "coloredlogs", "humanfriendly", "flatbuffers", "protobuf", "sympy",
            "mpmath", "tqdm",
        ):
            self.assertNotIn(excluded, pins, f"{excluded} must be excluded from desktop/requirements.lock")
        for kept in (
            "pypdfium2", "pdfplumber", "fonttools", "ifcopenshell", "trimesh",
            "ezdxf", "shapely", "numpy", "pillow", "openpyxl", "python-calamine",
            "reportlab", "python-docx", "anthropic", "google-genai", "google-auth",
            "fastapi", "uvicorn", "httpx", "cryptography", "pydantic", "jsonschema",
            "rank-bm25", "pypdf", "pyyaml", "psutil", "python-multipart", "pint", "tzdata",
        ):
            self.assertIn(kept, pins, f"{kept} must be kept in desktop/requirements.lock")

        conf = json.loads((ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        self.assertIn("nsis", conf["bundle"]["targets"])
        self.assertNotIn("msi", conf["bundle"]["targets"])
        self.assertEqual(conf["bundle"]["windows"]["nsis"]["compression"], "zlib")
        pubkey = conf["plugins"]["updater"]["pubkey"]
        self.assertTrue(pubkey and pubkey != "REPLACE_WITH_UPDATER_PUBLIC_KEY")


if __name__ == "__main__":
    unittest.main()
