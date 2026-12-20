"""Fast native PDFium sheet renderer and page-dimension service.

Rendering dense AutoCAD bid-set sheets in JavaScript via pdf.js replays tens of
thousands of vector paths on an OffscreenCanvas twice per sheet open (plus again
on every zoom crop). PDFium renders the exact same page natively in C++ in
~115-140 ms cold and serves repeat opens from disk in < 2 ms.

Follows the same thread-safety, source-key, and atomic-write conventions as
``sheet_thumbs.py`` and ``pdfdoc.py``.
"""
from __future__ import annotations

import collections
import ctypes
import io
import os
import re
import threading
from pathlib import Path

try:
    import pdfium_guard  # noqa: F401 - PDFium is not thread-safe: guard first
except ImportError:
    from backend import pdfium_guard  # noqa: F401

import pypdfium2 as pdfium
import pypdfium2.raw as R
from PIL import Image, ImageOps

_KEY_RE = re.compile(r"^[0-9a-f]{16,64}$")
_MAX_SHEET_DIM = 8192
_MAX_SHEET_AREA = 32_000_000
_MAX_CROP_DIM = 6144
_MAX_CROP_AREA = 16_000_000
_MAX_OPEN_DOCS = 4
_MAX_CROP_CACHE_ENTRIES = 24
_MAX_CROP_CACHE_BYTES = 16 * 1024 * 1024
_JPEG_QUALITY = 92
_WAIT_TIMEOUT_S = 60.0

_DOC_LOCK = threading.Lock()
_DOC_CACHE: "collections.OrderedDict[tuple[str, int, int], pdfium.PdfDocument]" = collections.OrderedDict()
_INFO_CACHE: "collections.OrderedDict[tuple[str, int, int], dict]" = collections.OrderedDict()

_DRAWING_LOCK = threading.Lock()
_DRAWING: "dict[Path, threading.Event]" = {}

_CROP_LOCK = threading.Lock()
_CROP_CACHE: "collections.OrderedDict[tuple, bytes]" = collections.OrderedDict()
_CROP_CACHE_BYTES = 0


def _stat_sig(source: Path) -> tuple[str, int, int]:
    st = source.stat()
    return (str(source.resolve()), st.st_mtime_ns, st.st_size)


def _get_doc(source: Path) -> pdfium.PdfDocument:
    sig = _stat_sig(source)
    with _DOC_LOCK:
        doc = _DOC_CACHE.pop(sig, None)
        if doc is None:
            doc = pdfium.PdfDocument(str(source))
        _DOC_CACHE[sig] = doc
        while len(_DOC_CACHE) > _MAX_OPEN_DOCS:
            _, evicted = _DOC_CACHE.popitem(last=False)
            try:
                evicted.close()
            except Exception:  # noqa: BLE001
                pass
        return doc


def _close_cached_docs() -> None:
    """Release cached PDFium documents (useful for tests/cleanup)."""
    with _DOC_LOCK:
        while _DOC_CACHE:
            _, doc = _DOC_CACHE.popitem(last=False)
            try:
                doc.close()
            except Exception:  # noqa: BLE001
                pass
        _INFO_CACHE.clear()


def _user_unit(doc: pdfium.PdfDocument, page_index: int) -> float:
    """Read /UserUnit if present (defaults to 1.0)."""
    try:
        pg = doc[page_index]
        try:
            # pypdfium2 get_size() already returns PDF user-space points; check UserUnit if nonzero.
            unit = float(getattr(pg, "get_user_unit", lambda: 1.0)() or 1.0)
            return unit if unit > 0 else 1.0
        finally:
            pg.close()
    except Exception:  # noqa: BLE001
        return 1.0


def page_info(source: Path) -> dict:
    """Return ``{"num_pages": int, "pages": [{"w": float, "h": float}, ...]}`` in PDF points."""
    if not source.is_file():
        raise FileNotFoundError(str(source))
    sig = _stat_sig(source)
    with _DOC_LOCK:
        cached = _INFO_CACHE.get(sig)
        if cached is not None:
            _INFO_CACHE.move_to_end(sig)
            return cached
    with pdfium_guard.lock():
        doc = _get_doc(source)
        n = len(doc)
        pages = []
        sz = R.FS_SIZEF()
        for i in range(n):
            if R.FPDF_GetPageSizeByIndexF(doc.raw, i, ctypes.byref(sz)) and sz.width > 0 and sz.height > 0:
                pages.append({"w": round(float(sz.width), 4), "h": round(float(sz.height), 4)})
            else:
                pg = doc[i]
                try:
                    w, h = pg.get_size()
                    pages.append({"w": round(float(w), 4), "h": round(float(h), 4)})
                finally:
                    pg.close()
    info = {"num_pages": n, "pages": pages}
    with _DOC_LOCK:
        _INFO_CACHE[sig] = info
        _INFO_CACHE.move_to_end(sig)
        while len(_INFO_CACHE) > 32:
            _INFO_CACHE.popitem(last=False)
    return info


def cache_path(project_dir: Path, key: str, page: int, w: int, h: int, dark: bool) -> Path:
    return project_dir / "index" / "sheet_renders" / f"{key}.p{page}.w{w}h{h}.d{1 if dark else 0}.jpg"


def _encode_jpeg(pil_img: Image.Image, dark: bool) -> bytes:
    if dark:
        pil_img = ImageOps.invert(pil_img)
    buf = io.BytesIO()
    pil_img.save(buf, format="JPEG", quality=_JPEG_QUALITY, subsampling=0)
    return buf.getvalue()


def _render_bitmap_bytes(source: Path, page: int, *, w: int, h: int, sx: float, sy: float, tx: float, ty: float, dark: bool) -> bytes:
    with pdfium_guard.lock():
        doc = _get_doc(source)
        if not 1 <= page <= len(doc):
            raise IndexError(f"page {page} out of range (1..{len(doc)})")
        pg = doc[page - 1]
        bitmap = None
        try:
            bitmap = pdfium.PdfBitmap.new_native(w, h, format=R.FPDFBitmap_BGR)
            bitmap.fill_rect((255, 255, 255, 255), 0, 0, w, h)
            matrix = R.FS_MATRIX(sx, 0, 0, sy, tx, ty)
            rect = R.FS_RECTF(0, 0, w, h)
            R.FPDF_RenderPageBitmapWithMatrix(bitmap.raw, pg.raw, matrix, rect, R.FPDF_ANNOT)
            pil_img = bitmap.to_pil().convert("RGB").copy()
        finally:
            if bitmap is not None:
                bitmap.close()
            pg.close()
    return _encode_jpeg(pil_img, dark)


def _validate_dims(w: int, h: int, max_dim: int, max_area: int) -> tuple[int, int]:
    w = int(w)
    h = int(h)
    if w < 1 or h < 1 or w > max_dim or h > max_dim or w * h > max_area:
        raise ValueError(f"invalid render size: {w}x{h}")
    return w, h


def render_sheet(
    project_dir: Path,
    source: Path,
    key: str,
    page: int,
    *,
    w: int,
    h: int,
    dark: bool = False,
) -> tuple[bytes, str]:
    """Render a full sheet at exact pixel dimensions ``(w, h)``, disk-cached by content hash."""
    if not _KEY_RE.fullmatch(key):
        raise ValueError("bad source key")
    page = int(page)
    if page < 1:
        raise IndexError("page must be >= 1")
    w, h = _validate_dims(w, h, _MAX_SHEET_DIM, _MAX_SHEET_AREA)
    cached = cache_path(project_dir, key, page, w, h, bool(dark))
    try:
        return cached.read_bytes(), "image/jpeg"
    except OSError:
        pass
    if not source.is_file():
        raise FileNotFoundError(str(source))

    with _DRAWING_LOCK:
        mine = cached not in _DRAWING
        done = _DRAWING.setdefault(cached, threading.Event())
    if not mine:
        done.wait(_WAIT_TIMEOUT_S)
        try:
            return cached.read_bytes(), "image/jpeg"
        except OSError:
            raise RuntimeError("sheet render did not complete") from None

    try:
        info = page_info(source)
        if not 1 <= page <= info["num_pages"]:
            raise IndexError(f"page {page} out of range")
        pw = max(1e-6, info["pages"][page - 1]["w"])
        ph = max(1e-6, info["pages"][page - 1]["h"])
        data = _render_bitmap_bytes(
            source, page,
            w=w, h=h,
            sx=w / pw, sy=h / ph,
            tx=0.0, ty=0.0,
            dark=bool(dark),
        )
        cached.parent.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_name(f"{cached.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, cached)
        finally:
            tmp.unlink(missing_ok=True)
        return data, "image/jpeg"
    finally:
        with _DRAWING_LOCK:
            _DRAWING.pop(cached, None)
        done.set()


def render_crop(
    source: Path,
    key: str,
    page: int,
    *,
    scale: float,
    x: int,
    y: int,
    w: int,
    h: int,
    dark: bool = False,
) -> tuple[bytes, str]:
    """Render a clipped region ``(x, y, w, h)`` in scaled-page pixels using native PDFium."""
    if not _KEY_RE.fullmatch(key):
        raise ValueError("bad source key")
    page = int(page)
    if page < 1:
        raise IndexError("page must be >= 1")
    scale = float(scale)
    if not (scale > 0 and scale <= 64.0):
        raise ValueError("invalid render scale")
    w, h = _validate_dims(w, h, _MAX_CROP_DIM, _MAX_CROP_AREA)
    x = int(x)
    y = int(y)

    ckey = (key, page, round(scale, 4), x, y, w, h, bool(dark))
    with _CROP_LOCK:
        hit = _CROP_CACHE.get(ckey)
        if hit is not None:
            _CROP_CACHE.move_to_end(ckey)
            return hit, "image/jpeg"

    if not source.is_file():
        raise FileNotFoundError(str(source))

    data = _render_bitmap_bytes(
        source, page,
        w=w, h=h,
        sx=scale, sy=scale,
        tx=-float(x), ty=-float(y),
        dark=bool(dark),
    )

    global _CROP_CACHE_BYTES
    with _CROP_LOCK:
        old = _CROP_CACHE.pop(ckey, None)
        if old is not None:
            _CROP_CACHE_BYTES -= len(old)
        _CROP_CACHE[ckey] = data
        _CROP_CACHE_BYTES += len(data)
        while len(_CROP_CACHE) > _MAX_CROP_CACHE_ENTRIES or _CROP_CACHE_BYTES > _MAX_CROP_CACHE_BYTES:
            if len(_CROP_CACHE) <= 1:
                break
            _, evicted = _CROP_CACHE.popitem(last=False)
            _CROP_CACHE_BYTES -= len(evicted)

    return data, "image/jpeg"
