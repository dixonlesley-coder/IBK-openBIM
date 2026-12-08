"""Commercial export renderers (pure) — turn a priced CostEstimate and a
Quotation into a CSV bill-of-materials and a Markdown proposal.

Ported verbatim from packages/mechx_engine/lib/electrical/commercial_export.dart.
"""
from __future__ import annotations

from collections.abc import Mapping
import math

from ..report.number_format import money, quantity
from ..sizing._types import dual_kwargs, export_camel_aliases
from .costing import CostEstimate
from .quotation import Quotation
from .sizing import _dart_fixed, _dart_round


def _csv(v: str) -> str:
    """Escape a value for a CSV cell."""
    if "," in v or '"' in v or "\n" in v:
        return '"' + v.replace('"', '""') + '"'
    return v


def _num(v: float) -> str:
    """Format a number without a trailing .0."""
    vf = float(v)
    if math.isfinite(vf) and vf == float(_dart_round(vf)):
        return str(_dart_round(vf))
    return str(vf)


def _md(v: str) -> str:
    """Escape a value for a Markdown table cell."""
    return v.replace("|", r"\|").replace("\n", " ")


def cost_estimate_to_csv(estimate: CostEstimate) -> str:
    """Render a priced estimate as CSV with a trailing material subtotal row."""
    parts: list[str] = ["qty,category,description,sku,unit_price,line_total,matched\n"]
    for l in estimate.lines:
        unit_s = "" if l.unit_price is None else _dart_fixed(l.unit_price, 2)
        total_s = "" if l.line_total is None else _dart_fixed(l.line_total, 2)
        matched_s = "yes" if l.matched else "no"
        parts.append(
            f"{_num(l.line.qty)},"
            f"{_csv(l.line.category.name)},"
            f"{_csv(l.line.description)},"
            f"{_csv(l.line.sku if l.line.sku is not None else '')},"
            f"{unit_s},"
            f"{total_s},"
            f"{matched_s}\n"
        )
    parts.append(
        f"{_csv(f'Material subtotal ({estimate.currency})')},,,,,"
        f"{_dart_fixed(estimate.grand_total, 2)},\n"
    )
    return "".join(parts)


@dual_kwargs
def quotation_to_markdown(
    quotation: Quotation,
    estimate: CostEstimate,
    *,
    project_name: str = "Project",
) -> str:
    """Render a quotation (and its priced estimate) as a Markdown proposal."""
    cur = quotation.currency

    def m(v: float) -> str:
        return money(v, dp=2)

    lines: list[str] = [
        f"# Electrical proposal — {project_name}",
        "",
        "## Bill of materials",
        "",
        f"| Qty | Category | Description | SKU | Unit ({cur}) | Total ({cur}) |",
        "| ---: | --- | --- | --- | ---: | ---: |",
    ]
    for l in estimate.lines:
        sku_cell = _md(l.line.sku if l.line.sku is not None else "-")
        unit_cell = "-" if l.unit_price is None else m(l.unit_price)
        total_cell = "(unpriced)" if l.line_total is None else m(l.line_total)
        lines.append(
            f"| {quantity(l.line.qty)} | {l.line.category.name} | "
            f"{_md(l.line.description)} | {sku_cell} | {unit_cell} | {total_cell} |"
        )
    lines.extend(
        [
            "",
            "## Quotation",
            "",
            f"| Item | Amount ({cur}) |",
            "| --- | ---: |",
            f"| Material | {m(quotation.material_subtotal)} |",
            f"| Labour ({quantity(quotation.labour_hours)} h) | {m(quotation.labour_subtotal)} |",
            f"| Overhead | {m(quotation.overhead)} |",
            f"| Contingency | {m(quotation.contingency)} |",
            f"| Margin | {m(quotation.margin)} |",
            f"| **Grand total** | **{m(quotation.grand_total)}** |",
        ]
    )
    if estimate.unmatched_count > 0:
        lines.extend(
            [
                "",
                f"> {estimate.unmatched_count} line(s) are unpriced (no "
                "catalogue match or no price in the pricelist) and are excluded from "
                "the material subtotal.",
            ]
        )
    return "\n".join(lines) + "\n"


def price_list_to_csv(price_list: Mapping[str, float]) -> str:
    """Render the pricelist (sku -> unit price) as CSV, sorted by sku."""
    parts: list[str] = ["sku,unit_price\n"]
    for sku in sorted(price_list.keys()):
        parts.append(f"{_csv(sku)},{_num(price_list[sku])}\n")
    return "".join(parts)


export_camel_aliases(globals())
