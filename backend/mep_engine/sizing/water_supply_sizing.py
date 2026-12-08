"""§7 Pressurized water-supply pipe-sizing module.

Ported verbatim from packages/mechx_engine/lib/sizing/water_supply_sizing.dart.
Selects the smallest standard nominal diameter whose mean velocity stays at or
below the supply-velocity limit, then computes Darcy–Weisbach friction
parameters for the chosen pipe.
"""
from __future__ import annotations

from typing import Any

from ..hydraulics import (
    friction_factor_swamee_jain,
    head_loss_darcy,
    reynolds,
    velocity_from_flow,
)
from ..units import Diameter, FlowRate, Head, Length, Velocity
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases

# ── Standard nominal diameters ─────────────────────────────────────────────

standard_pipe_diameters_mm: tuple[float, ...] = (
    15.0,
    20.0,
    25.0,
    32.0,
    40.0,
    50.0,
    65.0,
    80.0,
    100.0,
    125.0,
    150.0,
    200.0,
)
standardPipeDiametersMm = standard_pipe_diameters_mm


# ── Result ─────────────────────────────────────────────────────────────────


@dual_dataclass
class WaterSupplySizingResult:
    """All quantities produced by size_for_flow for one flow condition."""
    diameter: Diameter
    velocity: Velocity
    reynolds: float
    friction_factor: float
    head_loss_per_metre: Head
    over_velocity: bool = False


# ── Public API ─────────────────────────────────────────────────────────────


@dual_kwargs
def size_for_flow(
    *,
    flow: FlowRate,
    max_velocity: Velocity | None = None,
    material: Any = None,
    min_diameter: Diameter | None = None,
) -> WaterSupplySizingResult:
    """Select the smallest standard pipe diameter for flow and compute Darcy–Weisbach friction."""
    from ..standards.sni import PipeMaterial, SniProfile

    profile = SniProfile()
    if material is None:
        material = PipeMaterial.pvc
    elif isinstance(material, str) and not isinstance(material, PipeMaterial):
        material = PipeMaterial(material)

    max_v = max_velocity if max_velocity is not None else profile.max_supply_velocity.value
    assert flow.cubic_meters_per_second >= 0.0, "flow must be non-negative"
    assert max_v.meters_per_second > 0.0, "maxVelocity must be positive"

    chosen = Diameter.mm(standard_pipe_diameters_mm[-1])
    over_velocity = True
    min_mm = min_diameter.in_millimeters if min_diameter is not None else None
    for nominal_mm in standard_pipe_diameters_mm:
        if min_mm is not None and nominal_mm < min_mm - 1e-9:
            continue
        candidate = Diameter.mm(nominal_mm)
        candidate_velocity = velocity_from_flow(flow, candidate)
        if candidate_velocity.meters_per_second <= max_v.meters_per_second:
            chosen = candidate
            over_velocity = False
            break

    v = velocity_from_flow(flow, chosen)
    re = reynolds(v, chosen)
    rel_roughness = profile.absolute_roughness(material).meters / chosen.meters
    ff = friction_factor_swamee_jain(re, rel_roughness)
    hl_per_metre = head_loss_darcy(
        friction_factor=ff,
        length=Length(1.0),
        diameter=chosen,
        velocity=v,
    )

    return WaterSupplySizingResult(
        diameter=chosen,
        velocity=v,
        reynolds=re,
        friction_factor=ff,
        head_loss_per_metre=hl_per_metre,
        over_velocity=over_velocity,
    )


def design_flow_for_fixture_units(fixture_units: float) -> FlowRate:
    """Convert total fixture-unit (UBAP) load to SNI probable simultaneous design flow."""
    from ..standards.sni import SniProfile

    return SniProfile().probable_flow_for_fixture_units(fixture_units)


export_camel_aliases(globals())
