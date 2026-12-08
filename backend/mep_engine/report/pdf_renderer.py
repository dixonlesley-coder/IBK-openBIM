"""Offline PDF typesetter for the Markdown calculation report (reportlab only).

``render_calc_report_pdf(markdown_text, title=...) -> bytes`` turns the
Markdown produced by ``calc_report.build_calc_report`` into a clean multi-page
A4 PDF with no WeasyPrint / GTK dependency, so it runs offline on Windows.

Supported Markdown subset (everything the report emits): ``#``/``##``/``###``
headings, pipe tables (with ``:---:`` alignment), ``- `` bullets (and indented
sub-bullets), ``_italic notes_``, ``**bold**`` / `` `code` `` inline, ``---``
rules and plain paragraphs. A Unicode TrueType font (DejaVu Sans / Arial /
Liberation) is used when one is installed so Ø, ², ≈, ≤ … render; otherwise the
built-in Helvetica is used with a safe transliteration of glyphs it lacks.
"""
from __future__ import annotations

from io import BytesIO
import os
import re
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    ListFlowable,
    ListItem,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

_FONT_CANDIDATES: tuple[tuple[str, str, str], ...] = (
    # (regular, bold, oblique)
    (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
    ),
    (
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Oblique.ttf",
    ),
    (
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Italic.ttf",
    ),
    (
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/ariali.ttf",
    ),
    (
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/segoeuii.ttf",
    ),
    (
        "/Library/Fonts/Arial.ttf",
        "/Library/Fonts/Arial Bold.ttf",
        "/Library/Fonts/Arial Italic.ttf",
    ),
)

_FAMILY = "MepReport"
_fonts_ready: tuple[str, str, str, bool] | None = None

# Glyphs Helvetica (WinAnsi) lacks → ASCII-safe stand-ins.
_TRANSLIT = {
    "≈": "~", "≤": "<=", "≥": ">=", "→": "->", "←": "<-", "Σ": "sum", "Ω": "ohm",
    "Δ": "d", "·": "·", "−": "-", "′": "'", "″": '"', "“": '"', "”": '"',
    "‘": "'", "’": "'", "✓": "ok", "✗": "x", "⇒": "=>", "≠": "!=", "∞": "inf",
    "Ø": "Ø", "×": "x", "²": "2", "³": "3", "°": "°", "µ": "u", "μ": "u",
    "ρ": "rho", "φ": "phi", "π": "pi", "√": "sqrt", "‰": "o/oo", "…": "...",
}


def _register_fonts() -> tuple[str, str, str, bool]:
    """Register a Unicode family once; return (regular, bold, italic, unicode_ok)."""
    global _fonts_ready
    if _fonts_ready is not None:
        return _fonts_ready
    for reg, bold, ital in _FONT_CANDIDATES:
        if os.path.isfile(reg):
            try:
                pdfmetrics.registerFont(TTFont(f"{_FAMILY}", reg))
                names = [_FAMILY, _FAMILY, _FAMILY]
                if os.path.isfile(bold):
                    pdfmetrics.registerFont(TTFont(f"{_FAMILY}-Bold", bold))
                    names[1] = f"{_FAMILY}-Bold"
                if os.path.isfile(ital):
                    pdfmetrics.registerFont(TTFont(f"{_FAMILY}-Italic", ital))
                    names[2] = f"{_FAMILY}-Italic"
                pdfmetrics.registerFontFamily(
                    _FAMILY,
                    normal=names[0],
                    bold=names[1],
                    italic=names[2],
                    boldItalic=names[1],
                )
                _fonts_ready = (names[0], names[1], names[2], True)
                return _fonts_ready
            except Exception:  # pragma: no cover — fall through to next candidate
                continue
    _fonts_ready = ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique", False)
    return _fonts_ready


def _safe_text(text: str, unicode_ok: bool) -> str:
    if unicode_ok:
        return text
    out: list[str] = []
    for ch in text:
        ch = _TRANSLIT.get(ch, ch)
        try:
            ch.encode("cp1252")
            out.append(ch)
        except UnicodeEncodeError:
            out.append("?")
    return "".join(out)


_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_CODE_RE = re.compile(r"`([^`]+)`")
_ITALIC_RE = re.compile(r"(?<![\w*])_(?!_)(.+?)(?<!_)_(?![\w])")


def _escape(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _inline(text: str, unicode_ok: bool, mono: str | None = None) -> str:
    t = _escape(_safe_text(text.replace("\\|", "|"), unicode_ok))
    t = _CODE_RE.sub(lambda m: f"<font backColor='#EEF1F5'>{m.group(1)}</font>", t)
    t = _BOLD_RE.sub(r"<b>\1</b>", t)
    t = _ITALIC_RE.sub(r"<i>\1</i>", t)
    return t


def _split_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    cells = re.split(r"(?<!\\)\|", body)
    return [c.strip() for c in cells]


_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")


def _is_separator(line: str) -> bool:
    cells = _split_row(line)
    return bool(cells) and all(_SEP_CELL_RE.match(c) for c in cells)


def _styles(base: str, bold: str, italic: str) -> dict[str, ParagraphStyle]:
    navy = colors.HexColor("#12355B")
    return {
        "h1": ParagraphStyle("h1", fontName=bold, fontSize=17, leading=21, spaceBefore=14, spaceAfter=8, textColor=navy, keepWithNext=1),
        "h2": ParagraphStyle("h2", fontName=bold, fontSize=13, leading=16, spaceBefore=12, spaceAfter=5, textColor=navy, keepWithNext=1),
        "h3": ParagraphStyle("h3", fontName=bold, fontSize=10.5, leading=13, spaceBefore=8, spaceAfter=3, textColor=colors.HexColor("#1F4E79"), keepWithNext=1),
        "p": ParagraphStyle("p", fontName=base, fontSize=8.8, leading=11.6, spaceAfter=4),
        "li": ParagraphStyle("li", fontName=base, fontSize=8.6, leading=11.2),
        "note": ParagraphStyle("note", fontName=italic, fontSize=8, leading=10.4, textColor=colors.HexColor("#555555"), spaceAfter=4),
        "th": ParagraphStyle("th", fontName=bold, fontSize=7.2, leading=8.8, textColor=colors.white),
        "td": ParagraphStyle("td", fontName=base, fontSize=7.2, leading=8.8),
        "tdr": ParagraphStyle("tdr", fontName=base, fontSize=7.2, leading=8.8, alignment=TA_RIGHT),
        "thr": ParagraphStyle("thr", fontName=bold, fontSize=7.2, leading=8.8, textColor=colors.white, alignment=TA_RIGHT),
    }


def _build_table(
    rows: list[list[str]],
    aligns: list[str],
    st: dict[str, ParagraphStyle],
    avail_w: float,
    unicode_ok: bool,
) -> Table:
    ncols = max(len(r) for r in rows)
    rows = [r + [""] * (ncols - len(r)) for r in rows]
    aligns = (aligns + ["l"] * ncols)[:ncols]
    data: list[list[Any]] = []
    for ri, r in enumerate(rows):
        data.append(
            [
                Paragraph(
                    _inline(c, unicode_ok),
                    st[("th" if ri == 0 else "td") + ("r" if aligns[ci] == "r" else "")]
                    if aligns[ci] == "r"
                    else st["th" if ri == 0 else "td"],
                )
                for ci, c in enumerate(r)
            ]
        )
    # Column widths ∝ sqrt-damped longest cell (clipped) so prose columns get room.
    weights: list[float] = []
    for ci in range(ncols):
        longest = max(len(re.sub(r"[*`_]", "", r[ci])) for r in rows)
        longest = min(max(longest, 4), 60)
        weights.append(longest**0.8)
    total = sum(weights)
    widths = [avail_w * w / total for w in weights]
    t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
    t.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#12355B")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F6FA")]),
                ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#C5CDD8")),
                ("BOX", (0, 0), (-1, -1), 0.4, colors.HexColor("#8A97A8")),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ]
        )
    )
    return t


def _parse_to_flowables(
    md: str, st: dict[str, ParagraphStyle], avail_w: float, unicode_ok: bool
) -> list[Any]:
    flow: list[Any] = []
    lines = md.replace("\r\n", "\n").split("\n")
    i = 0
    para: list[str] = []
    bullets: list[tuple[int, str]] = []

    def flush_para() -> None:
        if para:
            text = " ".join(x.strip() for x in para)
            style = st["p"]
            if text.startswith("_") and text.endswith("_") and len(text) > 2:
                text, style = text[1:-1], st["note"]
            flow.append(Paragraph(_inline(text, unicode_ok), style))
            para.clear()

    def flush_bullets() -> None:
        if bullets:
            items = [
                ListItem(
                    Paragraph(_inline(t, unicode_ok), st["li"]),
                    leftIndent=11 + 11 * lvl,
                    bulletColor=colors.HexColor("#12355B"),
                )
                for lvl, t in bullets
            ]
            flow.append(
                ListFlowable(items, bulletType="bullet", start="•", leftIndent=11, bulletFontSize=7)
            )
            flow.append(Spacer(1, 3))
            bullets.clear()

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            flush_para()
            flush_bullets()
            i += 1
            continue
        m = re.match(r"^(#{1,3})\s+(.*)$", stripped)
        if m:
            flush_para()
            flush_bullets()
            level = len(m.group(1))
            if level == 1 and flow:
                flow.append(PageBreak())
            flow.append(Paragraph(_inline(m.group(2), unicode_ok), st[f"h{level}"]))
            i += 1
            continue
        if re.fullmatch(r"-{3,}", stripped):
            flush_para()
            flush_bullets()
            flow.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#8A97A8"), spaceBefore=6, spaceAfter=6))
            i += 1
            continue
        if stripped.startswith("|"):
            flush_para()
            flush_bullets()
            block: list[str] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i])
                i += 1
            rows: list[list[str]] = []
            aligns: list[str] = []
            for bi, bl in enumerate(block):
                if bi == 1 and _is_separator(bl):
                    aligns = ["r" if c.endswith(":") and not c.startswith(":") else "l" for c in _split_row(bl)]
                    continue
                rows.append(_split_row(bl))
            if rows:
                flow.append(_build_table(rows, aligns, st, avail_w, unicode_ok))
                flow.append(Spacer(1, 6))
            continue
        bm = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        if bm:
            flush_para()
            bullets.append((1 if len(bm.group(1)) >= 2 else 0, bm.group(2)))
            i += 1
            continue
        flush_bullets()
        para.append(stripped)
        i += 1
    flush_para()
    flush_bullets()
    return flow


def render_calc_report_pdf(
    markdown_text: str,
    title: str = "MEP Calculation Report",
    *,
    author: str = "OpenTakeoff · iSystem MEP engine",
    subject: str = "M+E+P+Fire calculation report",
) -> bytes:
    """Typeset ``markdown_text`` (from ``build_calc_report``) to PDF bytes."""
    base, bold, italic, unicode_ok = _register_fonts()
    st = _styles(base, bold, italic)
    buf = BytesIO()
    left = right = 15 * mm
    top, bottom = 17 * mm, 16 * mm
    page_w, _ = A4
    avail_w = page_w - left - right
    safe_title = _safe_text(title, unicode_ok)

    def decorate(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont(base, 7)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawString(left, 9 * mm, safe_title[:110])
        canvas.drawRightString(page_w - right, 9 * mm, f"Page {doc.page}")
        canvas.setStrokeColor(colors.HexColor("#C5CDD8"))
        canvas.setLineWidth(0.4)
        canvas.line(left, 12 * mm, page_w - right, 12 * mm)
        canvas.restoreState()

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=left,
        rightMargin=right,
        topMargin=top,
        bottomMargin=bottom,
        title=safe_title,
        author=author,
        subject=subject,
    )
    flow = _parse_to_flowables(markdown_text or "", st, avail_w, unicode_ok)
    if not flow:
        flow = [Paragraph(_inline(safe_title, unicode_ok), st["h1"])]
    doc.build(flow, onFirstPage=decorate, onLaterPages=decorate)
    return buf.getvalue()
