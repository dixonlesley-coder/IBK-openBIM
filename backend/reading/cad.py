"""Premium DWG conversion through the pinned, bounded ACadSharp executable."""
import logging
from pathlib import Path
import tempfile

from .launch import ReadingSidecarError, run_json
from .settings import SETTINGS

log = logging.getLogger("spline.reading")
ENGINE_VERSION = "otp-dwg2dxf/1 ACadSharp/3.8.0"


def converter_probe(settings=SETTINGS) -> dict:
    result = run_json("dwg", "", ("--version",), executable=settings.dwg2dxf,
                      timeout_kind="cad", settings=settings)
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
    converter_probe(settings)
    with tempfile.TemporaryDirectory(prefix="otp-dwg-") as work:
        src, dst = Path(work) / "in.dwg", Path(work) / "out.dxf"
        src.write_bytes(data)
        result = run_json("dwg", "", (str(src), str(dst)), executable=settings.dwg2dxf,
                          timeout_kind="cad", settings=settings)
        if not isinstance(result, dict) or not result.get("ok") or not dst.is_file():
            raise ValueError("DWG reader did not produce a drawing")
        return dst.read_bytes(), {**result, "engine": ENGINE_VERSION}


def dwg_to_dxf(data: bytes, settings=SETTINGS, *, prefer_oda: bool = True) -> tuple[bytes, dict]:
    """Convert raw .dwg bytes -> (dxf_bytes, report), preferring ODA when installed and falling back to ACadSharp."""
    if prefer_oda:
        oda_res = _run_oda(data)
        if oda_res is not None:
            return oda_res
    try:
        dxf_bytes, report = _run_acadsharp(data, settings=settings)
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
