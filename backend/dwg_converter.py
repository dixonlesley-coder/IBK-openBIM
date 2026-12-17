"""Offline Windows/cross-platform DWG -> DXF converter via ODA File Converter.

Ported from iSystem's ``lib/data/dwg_converter.dart``:
  - Binary auto-detection order:
      1. ``ODA_CONVERTER`` environment variable (full path to executable)
      2. ``{app_dir}/oda/ODAFileConverter[.exe]`` (bundled beside app)
      3. Normally-installed ODA File Converter under Windows Program Files
         (``ProgramFiles``, ``ProgramFiles(x86)``, ``ProgramW6432``,
         ``C:\\Program Files``, ``C:\\Program Files (x86)`` -> ``ODA/ODAFileConverter*``,
         newest version-suffixed folder first)
      4. ``ODAFileConverter[.exe]`` on ``PATH``
  - Stages the input ``.dwg`` in a clean temp folder, runs ODA batch conversion
    (``ACAD2018``, ``DXF``, ``0``, ``1``, ``*.DWG``), verifies exit code 0 and
    output existence, and stores the resulting ``.dxf`` in a content-addressed
    folder ``dxf_<sha256>_<len>/<stem>.dxf``.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Mapping, Sequence


class DwgConvertStatus(str, Enum):
    """Outcome of a DWG -> DXF conversion."""

    ok = "ok"
    converter_not_found = "converter_not_found"
    failed = "failed"


@dataclass(frozen=True, slots=True)
class DwgConvertResult:
    """Result of a DWG <-> DXF conversion."""

    status: DwgConvertStatus
    dxf_path: str | None = None
    message: str | None = None
    dwg_path: str | None = None
    out_path: str | None = None

    @property
    def is_ok(self) -> bool:
        return self.status == DwgConvertStatus.ok and bool(self.out_path or self.dxf_path or self.dwg_path)

    @classmethod
    def ok(cls, dxf_path: str | Path) -> DwgConvertResult:
        p = str(dxf_path)
        return cls(status=DwgConvertStatus.ok, dxf_path=p, message=None, dwg_path=None, out_path=p)

    @classmethod
    def ok_dwg(cls, dwg_path: str | Path) -> DwgConvertResult:
        p = str(dwg_path)
        return cls(status=DwgConvertStatus.ok, dxf_path=None, message=None, dwg_path=p, out_path=p)

    @classmethod
    def not_found(cls, message: str) -> DwgConvertResult:
        return cls(status=DwgConvertStatus.converter_not_found, dxf_path=None, message=message)

    @classmethod
    def failed(cls, message: str) -> DwgConvertResult:
        return cls(status=DwgConvertStatus.failed, dxf_path=None, message=message)


def _join_path(a: str, b: str, *, is_windows: bool | None = None) -> str:
    if a.startswith("/"):
        sep = "/"
    elif "\\" in a or (len(a) >= 2 and a[1] == ":"):
        sep = "\\"
    else:
        win = (os.name == "nt" or sys.platform == "win32") if is_windows is None else bool(is_windows)
        sep = "\\" if win else "/"
    if a.endswith(("/", "\\")):
        return f"{a}{b}"
    return f"{a}{sep}{b}"


def _dwg_stem(filename: str) -> str:
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    if base.lower().endswith(".dwg") and len(base) > 4:
        return base[:-4]
    return base


def _dxf_stem(filename: str) -> str:
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    if base.lower().endswith(".dxf") and len(base) > 4:
        return base[:-4]
    return base


class OdaDwgConverter:
    """DWG -> DXF converter backed by Open Design Alliance's ODA File Converter."""

    OUTPUT_VERSION = "ACAD2018"

    def __init__(
        self,
        binary_override: str | None = None,
        *,
        timeout_s: float = 120.0,
        runner: Callable[..., subprocess.CompletedProcess] | None = None,
    ) -> None:
        self.binary_override = binary_override
        self.timeout_s = float(timeout_s)
        self._runner = runner

    @staticmethod
    def exe_name(*, is_windows: bool | None = None) -> str:
        win = (os.name == "nt" or sys.platform == "win32") if is_windows is None else bool(is_windows)
        return "ODAFileConverter.exe" if win else "ODAFileConverter"

    @staticmethod
    def system_oda_candidates(
        *,
        is_windows: bool | None = None,
        environ: Mapping[str, str] | None = None,
        list_subdirs: Callable[[str], Sequence[str]] | None = None,
    ) -> list[str]:
        """Candidate ``ODAFileConverter.exe`` paths from a normal Windows ODA MSI install.

        Scans Program Files roots for ``ODA/ODAFileConverter*`` folders, newest-name
        first, so a version-suffixed install is found with zero user configuration.
        """
        win = (os.name == "nt" or sys.platform == "win32") if is_windows is None else bool(is_windows)
        if not win:
            return []
        env = os.environ if environ is None else environ
        roots: list[str] = []
        for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            v = (env.get(k) or "").strip()
            if v and v not in roots:
                roots.append(v)
        for fallback in (r"C:\Program Files", r"C:\Program Files (x86)"):
            if fallback not in roots:
                roots.append(fallback)

        exe = OdaDwgConverter.exe_name(is_windows=True)
        out: list[str] = []
        for root in roots:
            oda_dir = _join_path(root, "ODA", is_windows=True)
            try:
                if list_subdirs is not None:
                    subdirs = list(list_subdirs(oda_dir))
                else:
                    p = Path(oda_dir)
                    if not p.is_dir():
                        continue
                    subdirs = [str(d) for d in p.iterdir() if d.is_dir()]
            except OSError:
                continue
            installs = [
                sd
                for sd in subdirs
                if sd.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower().startswith("odafileconverter")
            ]
            installs.sort(reverse=True)
            for d in installs:
                out.append(_join_path(d, exe, is_windows=True))
        return out

    @staticmethod
    def resolve_binary(
        *,
        environ: Mapping[str, str] | None = None,
        app_dir: str | Path | None = None,
        exists: Callable[[str], bool] | None = None,
        extra_candidates: Sequence[str] | None = None,
        is_windows: bool | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> str | None:
        """Resolve the ODA File Converter binary path, or ``None`` if not found.

        Order:
          1. ``ODA_CONVERTER`` env var
          2. ``{app_dir}/oda/ODAFileConverter[.exe]``
          3. ``extra_candidates`` (Windows Program Files ODA installs)
          4. ``PATH`` lookup via ``shutil.which``
        """
        env = os.environ if environ is None else environ
        check_exists = (lambda p: Path(p).is_file()) if exists is None else exists
        exe = OdaDwgConverter.exe_name(is_windows=is_windows)

        from_env = (env.get("ODA_CONVERTER") or "").strip()
        if from_env and check_exists(from_env):
            return from_env

        if app_dir is None:
            app_dir = str(Path(sys.executable).resolve().parent)
        else:
            app_dir = str(app_dir)
        bundled = _join_path(_join_path(app_dir, "oda", is_windows=is_windows), exe, is_windows=is_windows)
        if check_exists(bundled):
            return bundled

        candidates = (
            OdaDwgConverter.system_oda_candidates(is_windows=is_windows, environ=env)
            if extra_candidates is None
            else extra_candidates
        )
        for c in candidates:
            if check_exists(c):
                return c

        find_on_path = shutil.which if which is None else which
        on_path = find_on_path(exe)
        if on_path:
            return on_path
        return None

    @classmethod
    def oda_args(cls, in_dir: str | Path, out_dir: str | Path) -> list[str]:
        """Positional argument list expected by ODA File Converter."""
        return [
            str(in_dir),
            str(out_dir),
            cls.OUTPUT_VERSION,
            "DXF",
            "0",  # recurse off
            "1",  # audit on
            "*.DWG",
        ]

    @classmethod
    def oda_dxf_to_dwg_args(
        cls,
        in_dir: str | Path,
        out_dir: str | Path,
        version: str | None = None,
    ) -> list[str]:
        """Positional argument list expected by ODA File Converter for DXF -> DWG."""
        ver = (version or cls.OUTPUT_VERSION).strip() or cls.OUTPUT_VERSION
        return [
            str(in_dir),
            str(out_dir),
            ver,
            "DWG",
            "0",  # recurse off
            "1",  # audit on
            "*.DXF",
        ]

    def to_dxf(self, dwg_path: str | Path, out_dir: str | Path) -> DwgConvertResult:
        """Convert ``dwg_path`` into a DXF written under ``out_dir``."""
        src = Path(dwg_path)
        if not src.is_file():
            return DwgConvertResult.failed(f"DWG file not found: {src}")

        app_dir = os.environ.get("OTP_APP_DIR") or str(Path(__file__).resolve().parent.parent)
        binary = self.binary_override or self.resolve_binary(app_dir=app_dir)
        if not binary:
            return DwgConvertResult.not_found(
                f"DWG converter not found ({self.exe_name()}). Install the ODA File Converter, "
                "set ODA_CONVERTER, or export your drawing to DXF."
            )

        out_root = Path(out_dir)
        out_root.mkdir(parents=True, exist_ok=True)
        stamp = hashlib.sha256(str(src).encode("utf-8")).hexdigest()[:8]
        in_dir = out_root / f"in_{stamp}"
        real_out = out_root / f"out_{stamp}"

        try:
            for d in (in_dir, real_out):
                if d.exists():
                    shutil.rmtree(d)
                d.mkdir(parents=True, exist_ok=True)

            stem = _dwg_stem(src.name)
            shutil.copy2(src, in_dir / f"{stem}.dwg")

            cmd = [binary, *self.oda_args(in_dir, real_out)]
            runner = self._runner or subprocess.run
            try:
                proc = runner(cmd, capture_output=True, text=True, timeout=self.timeout_s)
            except FileNotFoundError as exc:
                return DwgConvertResult.not_found(
                    f"DWG converter not found ({binary}). Install the ODA File Converter "
                    f"or export your drawing to DXF. ({exc})"
                )
            except subprocess.TimeoutExpired:
                return DwgConvertResult.failed(
                    f"DWG conversion timed out after {self.timeout_s:.0f}s."
                )

            produced = real_out / f"{stem}.dxf"
            if not produced.is_file() and real_out.is_dir():
                produced = next(
                    (p for p in real_out.iterdir() if p.is_file() and p.suffix.lower() == ".dxf"),
                    produced,
                )
            if proc.returncode == 0 and produced.is_file():
                raw = produced.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                keep_dir = out_root / f"dxf_{digest}_{len(raw)}"
                keep_dir.mkdir(parents=True, exist_ok=True)
                kept = keep_dir / f"{stem}.dxf"
                if not kept.is_file() or kept.stat().st_size != len(raw):
                    tmp = kept.with_name(f"{kept.name}.tmp")
                    tmp.write_bytes(raw)
                    tmp.replace(kept)
                return DwgConvertResult.ok(kept)

            stderr_txt = (getattr(proc, "stderr", None) or "").strip()
            return DwgConvertResult.failed(
                f"DWG conversion produced no DXF (exit {proc.returncode}). {stderr_txt}".strip()
            )
        except Exception as exc:  # noqa: BLE001
            return DwgConvertResult.failed(f"DWG conversion failed: {exc}")

    def to_dwg(
        self,
        dxf_path: str | Path,
        out_dir: str | Path,
        *,
        version: str = "ACAD2018",
    ) -> DwgConvertResult:
        """Convert ``dxf_path`` into a DWG written under ``out_dir``."""
        src = Path(dxf_path)
        if not src.is_file():
            return DwgConvertResult.failed(f"DXF file not found: {src}")

        app_dir = os.environ.get("OTP_APP_DIR") or str(Path(__file__).resolve().parent.parent)
        binary = self.binary_override or self.resolve_binary(app_dir=app_dir)
        if not binary:
            return DwgConvertResult.not_found(
                f"DWG converter not found ({self.exe_name()}). Install the ODA File Converter, "
                "set ODA_CONVERTER, or export your drawing as DXF."
            )

        out_root = Path(out_dir)
        out_root.mkdir(parents=True, exist_ok=True)
        stamp = hashlib.sha256(str(src).encode("utf-8")).hexdigest()[:8]
        in_dir = out_root / f"in_dxf_{stamp}"
        real_out = out_root / f"out_dwg_{stamp}"

        try:
            for d in (in_dir, real_out):
                if d.exists():
                    shutil.rmtree(d)
                d.mkdir(parents=True, exist_ok=True)

            stem = _dxf_stem(src.name)
            shutil.copy2(src, in_dir / f"{stem}.dxf")

            cmd = [binary, *self.oda_dxf_to_dwg_args(in_dir, real_out, version=version)]
            runner = self._runner or subprocess.run
            try:
                proc = runner(cmd, capture_output=True, text=True, timeout=self.timeout_s)
            except FileNotFoundError as exc:
                return DwgConvertResult.not_found(
                    f"DWG converter not found ({binary}). Install the ODA File Converter "
                    f"or export your drawing as DXF. ({exc})"
                )
            except subprocess.TimeoutExpired:
                return DwgConvertResult.failed(
                    f"DXF to DWG conversion timed out after {self.timeout_s:.0f}s."
                )

            produced = real_out / f"{stem}.dwg"
            if not produced.is_file() and real_out.is_dir():
                produced = next(
                    (p for p in real_out.iterdir() if p.is_file() and p.suffix.lower() == ".dwg"),
                    produced,
                )
            if proc.returncode == 0 and produced.is_file():
                raw = produced.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                keep_dir = out_root / f"dwg_{digest}_{len(raw)}"
                keep_dir.mkdir(parents=True, exist_ok=True)
                kept = keep_dir / f"{stem}.dwg"
                if not kept.is_file() or kept.stat().st_size != len(raw):
                    tmp = kept.with_name(f"{kept.name}.tmp")
                    tmp.write_bytes(raw)
                    tmp.replace(kept)
                return DwgConvertResult.ok_dwg(kept)

            stderr_txt = (getattr(proc, "stderr", None) or "").strip()
            return DwgConvertResult.failed(
                f"DXF to DWG conversion produced no DWG (exit {proc.returncode}). {stderr_txt}".strip()
            )
        except Exception as exc:  # noqa: BLE001
            return DwgConvertResult.failed(f"DXF to DWG conversion failed: {exc}")


def convert_dwg_to_dxf(
    dwg_path: str | Path,
    out_dir: str | Path | None = None,
    *,
    converter: OdaDwgConverter | None = None,
) -> DwgConvertResult:
    """Convert a ``.dwg`` file on disk to a ``.dxf`` file using ``OdaDwgConverter``."""
    conv = converter or OdaDwgConverter()
    if out_dir is None:
        with tempfile.TemporaryDirectory(prefix="otp-oda-") as td:
            res = conv.to_dxf(dwg_path, td)
            if not res.is_ok or not res.dxf_path:
                return res
            # Materialize into a persistent sibling dir only when out_dir is provided;
            # callers omitting out_dir should use convert_dwg_bytes or supply out_dir.
            return res
    return conv.to_dxf(dwg_path, out_dir)


def convert_dwg_bytes(
    data: bytes,
    *,
    filename: str = "drawing.dwg",
    converter: OdaDwgConverter | None = None,
) -> tuple[bytes, dict]:
    """Convert raw ``.dwg`` bytes -> ``(dxf_bytes, report)``, raising ``ValueError`` on failure."""
    conv = converter or OdaDwgConverter()
    stem = _dwg_stem(filename or "drawing.dwg")
    with tempfile.TemporaryDirectory(prefix="otp-oda-bytes-") as td:
        td_path = Path(td)
        src = td_path / f"{stem}.dwg"
        src.write_bytes(data)
        res = conv.to_dxf(src, td_path / "work")
        if not res.is_ok or not res.dxf_path:
            raise ValueError(res.message or "DWG conversion failed")
        dxf_bytes = Path(res.dxf_path).read_bytes()
        return dxf_bytes, {
            "ok": True,
            "engine": "oda-file-converter",
            "output_version": conv.OUTPUT_VERSION,
            "dxf_bytes": len(dxf_bytes),
        }


def convert_dxf_to_dwg(
    dxf_path: str | Path,
    out_dir: str | Path | None = None,
    *,
    version: str = "ACAD2018",
    converter: OdaDwgConverter | None = None,
) -> DwgConvertResult:
    """Convert a ``.dxf`` file on disk to a ``.dwg`` file using ``OdaDwgConverter``."""
    conv = converter or OdaDwgConverter()
    if out_dir is None:
        with tempfile.TemporaryDirectory(prefix="otp-oda-dwg-") as td:
            return conv.to_dwg(dxf_path, td, version=version)
    return conv.to_dwg(dxf_path, out_dir, version=version)


def convert_dxf_to_dwg_bytes(
    data: bytes,
    *,
    filename: str = "drawing.dxf",
    version: str = "ACAD2018",
    converter: OdaDwgConverter | None = None,
) -> tuple[bytes, dict]:
    """Convert raw ``.dxf`` bytes -> ``(dwg_bytes, report)``, raising ``ValueError`` on failure."""
    conv = converter or OdaDwgConverter()
    stem = _dxf_stem(filename or "drawing.dxf")
    with tempfile.TemporaryDirectory(prefix="otp-oda-dwg-bytes-") as td:
        td_path = Path(td)
        src = td_path / f"{stem}.dxf"
        src.write_bytes(data)
        res = conv.to_dwg(src, td_path / "work", version=version)
        out_p = res.out_path or res.dwg_path
        if not res.is_ok or not out_p:
            raise ValueError(res.message or "DXF to DWG conversion failed")
        dwg_bytes = Path(out_p).read_bytes()
        return dwg_bytes, {
            "ok": True,
            "engine": "oda-file-converter",
            "output_version": version,
            "dwg_bytes": len(dwg_bytes),
        }
