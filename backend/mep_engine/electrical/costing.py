"""Cost a bill of materials against a pricelist (pure).

Ported verbatim from packages/mechx_engine/lib/electrical/costing.dart.
"""
from __future__ import annotations

from collections.abc import Mapping

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from .bom import Bom, BomLine, k_elec_price_key_prefix
from .sizing import _dart_round


@dual_dataclass
class CostLine:
    """One priced BOM line: the source line plus the resolved unit/line totals."""

    line: BomLine
    matched: bool
    unit_price: float | None = None
    line_total: float | None = None

    def __post_init__(self) -> None:
        if self.unit_price is not None:
            object.__setattr__(self, "unit_price", float(self.unit_price))
        if self.line_total is not None:
            object.__setattr__(self, "line_total", float(self.line_total))


@dual_dataclass
class CostEstimate:
    """A priced bill of materials."""

    lines: list[CostLine]
    grand_total: float
    currency: str
    unmatched_count: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "lines", list(self.lines))
        object.__setattr__(self, "grand_total", float(self.grand_total))
        object.__setattr__(self, "unmatched_count", int(self.unmatched_count))


def _round2(v: float) -> float:
    return _dart_round(v * 100.0) / 100.0


@dual_kwargs
def estimate_cost(
    bom: Bom,
    price_list: Mapping[str, float],
    *,
    currency: str = "IDR",
) -> CostEstimate:
    """Price bom against price_list (sku -> unit price)."""
    grand_total = 0.0
    unmatched = 0
    out: list[CostLine] = []

    enclosure_prefix = f"{k_elec_price_key_prefix}enclosure:"
    enclosure_legacy_key = f"{k_elec_price_key_prefix}enclosure"

    for line in bom.lines:
        by_key = None if line.price_key is None else price_list.get(line.price_key)
        legacy_enclosure = (
            price_list.get(enclosure_legacy_key)
            if (
                by_key is None
                and line.price_key is not None
                and line.price_key.startswith(enclosure_prefix)
            )
            else None
        )
        legacy_keyed = (
            price_list.get(line.legacy_price_key)
            if (by_key is None and line.legacy_price_key is not None)
            else None
        )
        sku_price = None if line.sku is None else price_list.get(line.sku)
        unit = (
            by_key
            if by_key is not None
            else (
                legacy_keyed
                if legacy_keyed is not None
                else (legacy_enclosure if legacy_enclosure is not None else sku_price)
            )
        )
        if unit is None:
            unmatched += 1
            out.append(CostLine(line=line, matched=False))
            continue
        unit_f = float(unit)
        total = _round2(unit_f * line.qty)
        grand_total += total
        out.append(
            CostLine(
                line=line,
                matched=True,
                unit_price=unit_f,
                line_total=total,
            )
        )

    return CostEstimate(
        lines=out,
        grand_total=_round2(grand_total),
        currency=currency,
        unmatched_count=unmatched,
    )


export_camel_aliases(globals())
