"""Claude/Gemini multimodal vision price-list reader: reads scanned price lists, quote photos, and faxes.

For digital PDFs with a text layer, ``costbook_imports`` reads the text layer locally for free via ``price_documents``.
For scanned PDFs or photos of quotes, this module renders pages to PNG (via ``pdfdoc`` / Pillow) and sends them to
``ai_features.vision_json("price_list", ...)`` to extract structured line items:
  ``items: [{sku, description, unit, unit_price, manufacturer, category}]``
and returns the same document shape ``price_documents.read`` produces (``pages``, ``text_pages``, ``ocr_pages``,
``tables``, ``lines``, ``items``).

Raises ``Unreachable`` when AI vision cannot run (signed out, offline, or vision error): ``costbook_imports`` then
falls back to local on-device reading (``price_documents`` / ``os_ocr.py``).
"""
from __future__ import annotations

import io
import os
import tempfile
from pathlib import Path

FEATURE = "price_list"
LONG_SIDE = 1800
MAX_VISION_PAGES = int(os.environ.get("OTP_PRICE_LIST_MAX_PAGES", "15"))

_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
}

_SYSTEM = (
    "You extract vendor price lists, material quotes, and rate tables from construction documents. "
    "Respond with JSON only, no markdown or commentary."
)

_PROMPT = (
    "Extract every priced line item from this document page. Return JSON in this exact shape:\n"
    '{"items": [{"sku": "<item/part/SKU code or empty>", "description": "<item description>", '
    '"unit": "<unit e.g. EA, SF, LF, SY, BAG, GAL, BOX, ROLL, HR or empty>", '
    '"unit_price": "<numeric price e.g. 12.50 or null>", '
    '"manufacturer": "<manufacturer/brand or empty>", '
    '"category": "<category/trade or empty>"}]}\n'
    "Copy item codes, descriptions, units, and prices faithfully. Omit subtotals, headers, and page footers."
)


class Unreachable(RuntimeError):
    """AI vision reader could not run: ``why`` is shown beside the local fallback read."""


def _page_pngs(data: bytes, suffix: str, max_pages: int) -> tuple[int, list[tuple[int, bytes, str]]]:
    """Return (total_pages, [(1_based_page, image_bytes, mime_type), ...])."""
    cap = max(1, min(int(max_pages), MAX_VISION_PAGES))
    if suffix != ".pdf":
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(data)) as img:
            n_frames = min(getattr(img, "n_frames", 1), cap)
            out: list[tuple[int, bytes, str]] = []
            for idx in range(n_frames):
                img.seek(idx)
                frame = ImageOps.exif_transpose(img).convert("RGB")
                frame.thumbnail((LONG_SIDE, LONG_SIDE))
                buf = io.BytesIO()
                frame.save(buf, format="PNG")
                out.append((idx + 1, buf.getvalue(), "image/png"))
            return n_frames, out

    import pdfdoc
    with tempfile.TemporaryDirectory(prefix="otp-pl-") as folder:
        src = Path(folder) / "document.pdf"
        src.write_bytes(data)
        with pdfdoc.open_pdf(src) as doc:
            total_pages = doc.page_count
        pages_to_read = min(total_pages, cap)
        out = []
        for page_no in range(1, pages_to_read + 1):
            w, h = pdfdoc.page_size(src, page_no)
            scale = min(3.0, max(1.0, LONG_SIDE / max(w, h, 1.0)))
            png = pdfdoc.render_png(src, page_no, scale=scale)
            out.append((page_no, png, "image/png"))
        return total_pages, out


def _normalize_price(val) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, (int, float)):
        return f"{float(val):.4f}".rstrip("0").rstrip(".") if "." in f"{float(val):.4f}" else str(val)
    return str(val).strip()


def _items_to_table_and_lines(page_no: int, items: list[dict]) -> tuple[dict | None, list[dict]]:
    """Convert structured vision items into costbook_imports table + printed-line structures."""
    rows: list[list[str]] = [["Code", "Description", "Unit", "Price", "Manufacturer", "Category"]]
    lines: list[dict] = []
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        sku = str(it.get("sku") or it.get("code") or "").strip()
        desc = str(it.get("description") or it.get("name") or "").strip()
        unit = str(it.get("unit") or it.get("uom") or "").strip()
        price = _normalize_price(it.get("unit_price") if it.get("unit_price") is not None else it.get("price"))
        mfr = str(it.get("manufacturer") or it.get("vendor") or "").strip()
        cat = str(it.get("category") or "").strip()
        if not (sku or desc or price):
            continue
        rows.append([sku, desc, unit, price, mfr, cat])
        line_text = " ".join(part for part in (sku, desc, unit, f"${price}" if price and not price.startswith("$") else price) if part)
        y0 = 40.0 + idx * 14.0
        words = []
        x = 20.0
        for tok in line_text.split():
            w = max(8.0, len(tok) * 6.0)
            words.append({"text": tok, "x0": x, "x1": x + w, "y0": y0, "y1": y0 + 10.0, "conf": 0.99})
            x += w + 5.0
        if words:
            lines.append({"page": page_no, "ocr": True, "words": words})
    table = {"page": page_no, "rows": rows} if len(rows) > 1 else None
    return table, lines


def read(data: bytes, suffix: str, max_pages: int) -> dict:
    """Read a scanned price list or quote photo using Claude/Gemini multimodal vision. Raises Unreachable."""
    import ai_features

    if not ai_features.vision_available():
        raise Unreachable("not signed in to Google or Claude in Settings → Account & AI")

    try:
        total_pages, rendered = _page_pngs(data, suffix.lower(), max_pages)
    except Exception as exc:  # noqa: BLE001
        raise Unreachable(f"could not render document pages ({type(exc).__name__})") from exc

    all_items: list[dict] = []
    tables: list[dict] = []
    lines: list[dict] = []

    for page_no, img_bytes, mime_type in rendered:
        try:
            ans = ai_features.vision_json(
                FEATURE,
                img_bytes,
                mime_type,
                _PROMPT,
                system=_SYSTEM,
                max_tokens=4096,
            )
        except ai_features.AiSignInRequired as exc:
            raise Unreachable(str(exc) or "not signed in to Google or Claude") from exc
        except ai_features.AiFeatureError as exc:
            raise Unreachable(str(exc) or "AI vision price-list reader failed") from exc

        raw_items = ans.get("items") if isinstance(ans, dict) else (ans if isinstance(ans, list) else [])
        page_items: list[dict] = []
        for it in raw_items or []:
            if not isinstance(it, dict):
                continue
            item = {
                "sku": str(it.get("sku") or it.get("code") or "").strip(),
                "description": str(it.get("description") or it.get("name") or "").strip(),
                "unit": str(it.get("unit") or it.get("uom") or "").strip(),
                "unit_price": it.get("unit_price") if it.get("unit_price") is not None else it.get("price"),
                "manufacturer": str(it.get("manufacturer") or it.get("vendor") or "").strip(),
                "category": str(it.get("category") or "").strip(),
            }
            page_items.append(item)
            all_items.append({**item, "page": page_no})

        tbl, pg_lines = _items_to_table_and_lines(page_no, page_items)
        if tbl is not None:
            tables.append(tbl)
        lines.extend(pg_lines)

    return {
        "pages": total_pages,
        "text_pages": 0,
        "ocr_pages": len(rendered),
        "tables": tables,
        "lines": lines,
        "items": all_items,
        "reader": "claude_gemini_vision",
    }
