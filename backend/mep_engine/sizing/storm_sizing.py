"""Storm / rainwater sizing — the §7 gravity path for roof drainage.

Ported verbatim from packages/mechx_engine/lib/sizing/storm_sizing.dart.
Computes roof runoff design flow via the rational method and selects the
smallest standard vertical rainwater downpipe capacity.
"""
from __future__ import annotations

from ..units import Diameter, FlowRate
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases

# Default design rainfall intensity (mm/hr). // VERIFY against local design storm.
k_default_rainfall_mm_per_hr: float = 200.0

# Default runoff coefficient C (dimensionless, 0–1). // VERIFY.
k_default_runoff_coefficient: float = 0.9


@dual_kwargs
def rainwater_design_flow(
    intensity_mm_per_hr: float,
    roof_area_m2: float,
    runoff_coefficient: float = 1.0,
) -> FlowRate:
    """Roof runoff design flow (rational method) for catchment roof_area_m2."""
    assert intensity_mm_per_hr >= 0.0 and roof_area_m2 >= 0.0
    assert runoff_coefficient >= 0.0, "runoffCoefficient must be non-negative"
    return FlowRate(
        runoff_coefficient * intensity_mm_per_hr * roof_area_m2 / (1000.0 * 3600.0)
    )


# Standard vertical rainwater downpipe capacities (capacity L/s, diameter mm), ascending.
standard_downpipe_capacities: tuple[tuple[float, float], ...] = (
    (1.8, 50.0),
    (3.4, 65.0),
    (5.0, 75.0),
    (10.5, 100.0),
    (19.0, 125.0),
    (30.0, 150.0),
    (65.0, 200.0),
)


@dual_dataclass
class RainwaterSizingResult:
    """Outcome of a rainwater downpipe sizing."""

    diameter: Diameter
    flow: FlowRate
    capacity_lps: float
    over_capacity: bool


@dual_kwargs
def size_rainwater_downpipe(flow: FlowRate) -> RainwaterSizingResult:
    """Pick the smallest standard rainwater downpipe whose capacity covers flow."""
    lps = flow.in_liters_per_second
    for capacity, mm in standard_downpipe_capacities:
        if capacity >= lps:
            return RainwaterSizingResult(
                diameter=Diameter.mm(mm),
                flow=flow,
                capacity_lps=capacity,
                over_capacity=False,
            )
    last_cap, last_mm = standard_downpipe_capacities[-1]
    return RainwaterSizingResult(
        diameter=Diameter.mm(last_mm),
        flow=flow,
        capacity_lps=last_cap,
        over_capacity=True,
    )


export_camel_aliases(globals())
