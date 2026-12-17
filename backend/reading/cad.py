"""Premium DWG conversion through the pinned, bounded ACadSharp executable."""
import logging
from pathlib import Path
import tempfile

from .launch import ReadingSidecarError, run_json
from . import settings as _reading_settings
from .settings import SETTINGS

_INIT_SETTINGS = SETTINGS

log = logging.getLogger("spline.reading")
ENGINE_VERSION = "otp-dwg2dxf/1 ACadSharp/3.8.0"


def _active_settings(settings):
    if settings is None or settings is _INIT_SETTINGS:
        if SETTINGS is not _INIT_SETTINGS:
            return SETTINGS
        return _reading_settings.SETTINGS
    return settings


def converter_probe(settings=SETTINGS) -> dict:
    active = _active_settings(settings)
    result = run_json("dwg", "", ("--version",), executable=active.dwg2dxf,
                      timeout_kind="cad", settings=active)
    if not isinstance(result, dict) or result.get("engine") != ENGINE_VERSION:
        raise ValueError("DWG converter is not the supported ACadSharp build")
    return result


def _run_oda(data: bytes) -> tuple[bytes, dict] | None:
    """Try user-installed or bundled ODA File Converter first when available; return None if not installed or failed."""
    try:
        import dwg_converter
    except ImportError:
        return None
    if not dwg_converter.OdaDwgConverter.resolve_binary():
        return None
    with tempfile.TemporaryDirectory(prefix="otp-oda-dwg-") as work:
        src = Path(work) / "in.dwg"
        out_dir = Path(work) / "out"
        out_dir.mkdir(exist_ok=True)
        src.write_bytes(data)
        res = dwg_converter.OdaDwgConverter().to_dxf(src, out_dir)
        if res.is_ok and res.dxf_path and Path(res.dxf_path).is_file():
            return Path(res.dxf_path).read_bytes(), {
                "ok": True,
                "engine": "oda-file-converter",
                "status": "ok",
            }
    return None


def _run_acadsharp(data: bytes, settings=SETTINGS) -> tuple[bytes, dict]:
    active = _active_settings(settings)
    converter_probe(active)
    with tempfile.TemporaryDirectory(prefix="otp-dwg-") as work:
        src, dst = Path(work) / "in.dwg", Path(work) / "out.dxf"
        src.write_bytes(data)
        result = run_json("dwg", "", (str(src), str(dst)), executable=active.dwg2dxf,
                          timeout_kind="cad", settings=active)
        if not isinstance(result, dict) or not result.get("ok") or not dst.is_file():
            raise ValueError("DWG reader did not produce a drawing")
        return dst.read_bytes(), {**result, "engine": ENGINE_VERSION}


def dwg_to_dxf(data: bytes, settings=SETTINGS, *, prefer_oda: bool = True) -> tuple[bytes, dict]:
    """Convert raw .dwg bytes -> (dxf_bytes, report), preferring ODA when installed and falling back to ACadSharp."""
    active = _active_settings(settings)
    if prefer_oda:
        oda_res = _run_oda(data)
        if oda_res is not None:
            return oda_res
    try:
        dxf_bytes, report = _run_acadsharp(data, settings=active)
        if not prefer_oda and int(report.get("unknown_entities") or 0) > 0:
            oda_res = _run_oda(data)
            if oda_res is not None:
                return oda_res
        return dxf_bytes, report
    except (ReadingSidecarError, OSError, ValueError) as error:
        if not prefer_oda:
            oda_res = _run_oda(data)
            if oda_res is not None:
                return oda_res
        kind = getattr(error, "kind", "unavailable")
        detail = str(getattr(error, "detail", "") or "").strip()
        log.warning(
            "dwg_to_dxf failed: kind=%s rc=%s detail=%s",
            kind,
            getattr(error, "returncode", None),
            detail,
        )
        if detail.startswith("DWG reader failed"):
            clean_detail = detail.split(";", 1)[0].strip()
            raise ValueError(
                f"DWG conversion failed ({kind}: {clean_detail}); export it from AutoCAD as DXF or PDF, "
                "or install ODA File Converter"
            ) from None
        raise ValueError(
            f"DWG conversion failed ({kind}); export it from AutoCAD as DXF or PDF, "
            "or install ODA File Converter"
        ) from None


def _run_oda_to_dwg(dxf_bytes: bytes, *, version: str = "ACAD2018") -> tuple[bytes, dict] | None:
    """Try user-installed or bundled ODA File Converter for DXF -> DWG; return None if unavailable or failed."""
    try:
        import dwg_converter
    except ImportError:
        return None
    if not dwg_converter.OdaDwgConverter.resolve_binary():
        return None
    with tempfile.TemporaryDirectory(prefix="otp-oda-dxf2dwg-") as work:
        src = Path(work) / "in.dxf"
        out_dir = Path(work) / "out"
        out_dir.mkdir(exist_ok=True)
        src.write_bytes(dxf_bytes)
        res = dwg_converter.OdaDwgConverter().to_dwg(src, out_dir, version=version)
        out_p = res.out_path or res.dwg_path
        if res.is_ok and out_p and Path(out_p).is_file():
            return Path(out_p).read_bytes(), {
                "ok": True,
                "engine": "oda-file-converter",
                "status": "ok",
                "version": version,
            }
    return None


def _run_acadsharp_to_dwg(dxf_bytes: bytes, settings=SETTINGS, *, version: str = "ACAD2018") -> tuple[bytes, dict]:
    active = _active_settings(settings)
    converter_probe(active)
    with tempfile.TemporaryDirectory(prefix="otp-dxf2dwg-") as work:
        src, dst = Path(work) / "in.dxf", Path(work) / "out.dwg"
        src.write_bytes(dxf_bytes)
        result = run_json(
            "dwg",
            "",
            ("--to-dwg", str(src), str(dst), str(version or "ACAD2018")),
            executable=active.dwg2dxf,
            timeout_kind="cad",
            settings=active,
        )
        if not isinstance(result, dict) or not result.get("ok") or not dst.is_file():
            raise ValueError("DWG writer did not produce a drawing")
        return dst.read_bytes(), {**result, "engine": ENGINE_VERSION}


def dxf_to_dwg(
    dxf_bytes: bytes,
    settings=SETTINGS,
    *,
    version: str = "ACAD2018",
    prefer_oda: bool = True,
) -> tuple[bytes, dict]:
    """Convert raw .dxf bytes -> (dwg_bytes, report), preferring ODA when installed and falling back to ACadSharp."""
    active = _active_settings(settings)
    if prefer_oda:
        oda_res = _run_oda_to_dwg(dxf_bytes, version=version)
        if oda_res is not None:
            return oda_res
    try:
        return _run_acadsharp_to_dwg(dxf_bytes, settings=active, version=version)
    except (ReadingSidecarError, OSError, ValueError) as error:
        if not prefer_oda:
            oda_res = _run_oda_to_dwg(dxf_bytes, version=version)
            if oda_res is not None:
                return oda_res
        kind = getattr(error, "kind", "unavailable")
        detail = str(getattr(error, "detail", "") or "").strip()
        log.warning(
            "dxf_to_dwg failed: kind=%s rc=%s detail=%s",
            kind,
            getattr(error, "returncode", None),
            detail,
        )
        if detail:
            clean_detail = detail.split(";", 1)[0].strip()
            raise ValueError(
                f"DWG export failed ({kind}: {clean_detail}); install ODA File Converter or configure dwg2dxf, "
                "or export as DXF"
            ) from None
        raise ValueError(
            f"DWG export failed ({kind}); install ODA File Converter or configure dwg2dxf, "
            "or export as DXF"
        ) from None
