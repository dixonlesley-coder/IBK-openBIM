"""Neutral report block model and shared Markdown renderer.

Ported verbatim from packages/mechx_engine/lib/report/report_blocks.dart.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import re
from typing import Any

from ..sizing._types import dual_dataclass, export_camel_aliases

_UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")
_NEWLINE_RE = re.compile(r"\r?\n")


def md_table_cell(v: str) -> str:
    """Escape unescaped '|' and strip line breaks for a Markdown table cell."""
    s = _UNESCAPED_PIPE_RE.sub(r"\|", str(v))
    return _NEWLINE_RE.sub(" ", s)


class RptBlock:
    """Base class for neutral report blocks."""


@dual_dataclass
class RptHeading(RptBlock):
    """Section heading, level 1..3 ('#' / '##' / '###')."""

    level: int
    text: str
    tight: bool = False

    def __post_init__(self) -> None:
        if not (1 <= self.level <= 3):
            raise ValueError(f"heading level must be 1..3, got {self.level}")


@dual_dataclass
class RptParagraph(RptBlock):
    """Single paragraph of running text."""

    text: str


@dual_dataclass
class RptKeyValue(RptBlock):
    """Register of (key, value) bullet rows."""

    rows: list[tuple[str, str]]


@dual_dataclass
class RptTable(RptBlock):
    """Ruled data table."""

    headers: list[str]
    rows: list[list[str]]
    md_separator: str | None = None


@dual_dataclass
class RptNote(RptBlock):
    """Muted advisory / transparency note."""

    text: str


@dual_dataclass
class RptFigure(RptBlock):
    """Embedded figure caption placeholder."""

    sheet: Any
    caption: str = ""


@dual_dataclass
class RptMarkdown(RptBlock):
    """Raw Markdown emitted verbatim."""

    raw: str


def render_rpt_markdown(blocks: Sequence[RptBlock]) -> str:
    """Render blocks to Markdown matching Dart's renderRptMarkdown byte rhythm."""
    out: list[str] = []
    for block in blocks:
        if isinstance(block, RptHeading):
            out.append(f"{'#' * block.level} {block.text}\n")
            if not block.tight:
                out.append("\n")
        elif isinstance(block, RptParagraph):
            out.append(f"{block.text}\n\n")
        elif isinstance(block, RptKeyValue):
            for key, value in block.rows:
                if not key:
                    out.append(f"- {value}\n")
                else:
                    out.append(f"- {key} {value}\n")
            out.append("\n")
        elif isinstance(block, RptTable):
            hdr = " | ".join(md_table_cell(h) for h in block.headers)
            out.append(f"| {hdr} |\n")
            if block.md_separator is not None:
                out.append(f"{block.md_separator}\n")
            else:
                sep = " | ".join("---" for _ in block.headers)
                out.append(f"| {sep} |\n")
            for row in block.rows:
                cells = " | ".join(md_table_cell(c) for c in row)
                out.append(f"| {cells} |\n")
            out.append("\n")
        elif isinstance(block, RptNote):
            out.append(f"{block.text}\n")
        elif isinstance(block, RptFigure):
            out.append(f"_{block.caption}_\n\n")
        elif isinstance(block, RptMarkdown):
            out.append(block.raw)
    return "".join(out)


export_camel_aliases(globals())
