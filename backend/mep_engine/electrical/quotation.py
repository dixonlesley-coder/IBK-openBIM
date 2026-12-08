"""Commercial quotation / proposal engine (pure).

Ported verbatim from packages/mechx_engine/lib/electrical/quotation.dart.
"""
from __future__ import annotations

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from .bom import Bom
from .catalog import PartCategory
from .costing import CostEstimate
from .sizing import _dart_round

# ── labour standard (// VERIFY shop rates) ──────────────────────────────────

# Typical shop assembly/wiring man-hours per unit, keyed by BOM category.
# // VERIFY: defensible order-of-magnitude figures for an Indonesian LV panel builder.
assembly_hours_per_unit: dict[PartCategory, float] = {
    PartCategory.breaker: 0.3,
    PartCategory.cable: 0.2,
    PartCategory.rcd: 0.3,
    PartCategory.busbar: 1.0,
    PartCategory.enclosure: 4.0,
    PartCategory.accessory: 0.1,
}
assemblyHoursPerUnit = assembly_hours_per_unit

# Fallback assembly hours for a category with no explicit entry.
default_assembly_hours: float = 0.25
defaultAssemblyHours: float = default_assembly_hours


def assembly_hours_for_category(category: PartCategory) -> float:
    """Assembly hours for one unit of category (falls back to the default)."""
    return assembly_hours_per_unit.get(PartCategory(category), default_assembly_hours)


def labour_hours_for_bom(bom: Bom) -> float:
    """Total assembly man-hours implied by a bill of materials (Sigma hours x qty)."""
    return sum(
        (
            assembly_hours_for_category(l.category)
            * (l.runs if l.category == PartCategory.cable else l.qty)
            for l in bom.lines
        ),
        0.0,
    )


# ── quotation result ─────────────────────────────────────────────────────────


@dual_dataclass
class QuoteSection:
    """A labelled amount in the quotation breakdown (for a proposal table)."""

    label: str
    amount: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "amount", float(self.amount))


@dual_dataclass
class Quotation:
    """A finished quotation: the cost base, the markups and the sell price."""

    material_subtotal: float
    labour_hours: float
    labour_subtotal: float
    overhead: float
    contingency: float
    margin_base: float
    margin: float
    grand_total: float
    currency: str
    sections: list[QuoteSection]

    def __post_init__(self) -> None:
        object.__setattr__(self, "material_subtotal", float(self.material_subtotal))
        object.__setattr__(self, "labour_hours", float(self.labour_hours))
        object.__setattr__(self, "labour_subtotal", float(self.labour_subtotal))
        object.__setattr__(self, "overhead", float(self.overhead))
        object.__setattr__(self, "contingency", float(self.contingency))
        object.__setattr__(self, "margin_base", float(self.margin_base))
        object.__setattr__(self, "margin", float(self.margin))
        object.__setattr__(self, "grand_total", float(self.grand_total))
        object.__setattr__(self, "sections", list(self.sections))


def _round2(v: float) -> float:
    return _dart_round(v * 100.0) / 100.0


# Default labour rate when the caller does not pass one (IDR per hour).
# // VERIFY: an illustrative default — the estimator sets the real shop rate.
default_labour_rate_per_hour: float = 150000.0
defaultLabourRatePerHour: float = default_labour_rate_per_hour


@dual_kwargs
def build_quotation(
    material: CostEstimate,
    *,
    bom: Bom | None = None,
    labour_hours: float | None = None,
    labour_rate: float = default_labour_rate_per_hour,
    overhead_pct: float = 10.0,
    contingency_pct: float = 5.0,
    margin_pct: float = 15.0,
) -> Quotation:
    """Build a quotation from a priced material estimate and the markup settings."""
    material_subtotal = _round2(material.grand_total)

    hours = _round2(
        float(labour_hours)
        if labour_hours is not None
        else (labour_hours_for_bom(bom) if bom is not None else 0.0)
    )
    labour_subtotal = _round2(hours * float(labour_rate))

    prime = material_subtotal + labour_subtotal
    overhead = _round2(prime * (float(overhead_pct) / 100.0))
    contingency = _round2(prime * (float(contingency_pct) / 100.0))

    margin_base = _round2(prime + overhead + contingency)
    # Clamp below 100 % to keep sell = base / (1 - margin) finite.
    margin_fraction = max(0.0, min(99.9, float(margin_pct))) / 100.0
    grand_total = _round2(margin_base / (1.0 - margin_fraction))
    margin = _round2(grand_total - margin_base)

    return Quotation(
        material_subtotal=material_subtotal,
        labour_hours=hours,
        labour_subtotal=labour_subtotal,
        overhead=overhead,
        contingency=contingency,
        margin_base=margin_base,
        margin=margin,
        grand_total=grand_total,
        currency=material.currency,
        sections=[
            QuoteSection("Material", material_subtotal),
            QuoteSection("Labour", labour_subtotal),
            QuoteSection("Overhead", overhead),
            QuoteSection("Contingency", contingency),
            QuoteSection("Margin", margin),
        ],
    )


export_camel_aliases(globals())
