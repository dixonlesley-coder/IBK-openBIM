"""Fire-sprinkler system design — density/area method (§P5 fire).

Ported verbatim from packages/mechx_engine/lib/sizing/fire_sprinkler.dart.
"""
from __future__ import annotations

import math

from ..units import Area, FlowRate
from ._types import DartStrEnum, dual_dataclass, dual_kwargs, export_camel_aliases


# ── Hazard classification ─────────────────────────────────────────────────────


class FireHazardClass(DartStrEnum):
    """Fire hazard classification used to select design density and design area.

    Maps to the SNI 03-3989-2000 occupancy hazard groups:
      * lightHazard     -> Bahaya Kebakaran Ringan (BKR)
      * ordinaryHazard1 -> Bahaya Kebakaran Sedang Kelompok I (BKS-I)
      * ordinaryHazard2 -> Bahaya Kebakaran Sedang Kelompok II/III (BKS-II/III)
      * extraHazard     -> Bahaya Kebakaran Berat (BKB)
    """

    lightHazard = "lightHazard"
    ordinaryHazard1 = "ordinaryHazard1"
    ordinaryHazard2 = "ordinaryHazard2"
    extraHazard = "extraHazard"

    # Pythonic snake_case enum aliases (preserve list(FireHazardClass) & .index)
    light_hazard = "lightHazard"
    ordinary_hazard_1 = "ordinaryHazard1"
    ordinary_hazard1 = "ordinaryHazard1"
    ordinary_hazard_2 = "ordinaryHazard2"
    ordinary_hazard2 = "ordinaryHazard2"
    extra_hazard = "extraHazard"


def _coerce_hazard(hazard: FireHazardClass | str) -> FireHazardClass:
    if isinstance(hazard, FireHazardClass):
        return hazard
    return FireHazardClass(hazard)


# ── Design data ───────────────────────────────────────────────────────────────


def design_density_lpm_per_m2(hazard: FireHazardClass) -> float:
    """Design discharge density in L/min/m² for each FireHazardClass (SNI 03-3989-2000 §5)."""
    h = _coerce_hazard(hazard)
    if h == FireHazardClass.lightHazard:
        return 2.25  # SNI 03-3989-2000 — Ringan
    if h == FireHazardClass.ordinaryHazard1:
        return 5.0  # SNI 03-3989-2000 — Sedang
    if h == FireHazardClass.ordinaryHazard2:
        return 5.0  # SNI 03-3989-2000 — Sedang
    if h == FireHazardClass.extraHazard:
        return 10.0  # VERIFY — Berat: representative mid-range (7.5–12.5 mm/min)
    raise ValueError(f"Unsupported FireHazardClass: {hazard!r}")


def design_area(hazard: FireHazardClass) -> Area:
    """Maximum operating ('remote') design area [m²] for each FireHazardClass."""
    h = _coerce_hazard(hazard)
    if h == FireHazardClass.lightHazard:
        return Area(84.0)  # SNI 03-3989-2000 — Ringan (m²)
    if h == FireHazardClass.ordinaryHazard1:
        return Area(72.0)  # SNI 03-3989-2000 — Sedang Kel. I (m²)
    if h == FireHazardClass.ordinaryHazard2:
        return Area(144.0)  # SNI 03-3989-2000 — Sedang Kel. II/III (m²)
    if h == FireHazardClass.extraHazard:
        return Area(260.0)  # VERIFY — Berat: representative (260–300 m²)
    raise ValueError(f"Unsupported FireHazardClass: {hazard!r}")


def max_coverage_per_sprinkler_m2(hazard: FireHazardClass) -> float:
    """Maximum floor area covered by one sprinkler head [m²] for hazard (SNI 03-3989-2000 §6)."""
    h = _coerce_hazard(hazard)
    if h == FireHazardClass.lightHazard:
        return 20.0  # SNI 03-3989-2000 — Ringan
    if h in (FireHazardClass.ordinaryHazard1, FireHazardClass.ordinaryHazard2):
        return 12.0  # SNI 03-3989-2000 — Sedang
    if h == FireHazardClass.extraHazard:
        return 9.0  # SNI 03-3989-2000 — Berat
    raise ValueError(f"Unsupported FireHazardClass: {hazard!r}")


# Minimum nominal diameter (mm) of any drawn sprinkler pipe (branch line,
# cross-main, riser) in the network sizer. // VERIFY — NFPA 13 §8.15.
k_min_sprinkler_pipe_diameter_mm: float = 25.0
kMinSprinklerPipeDiameterMm: float = k_min_sprinkler_pipe_diameter_mm


# ── Result type ───────────────────────────────────────────────────────────────


@dual_dataclass
class SprinklerDesign:
    """Output of design_sprinkler_system: the hydraulic demand for the design area."""

    hazard: FireHazardClass
    design_area_value: Area
    required_flow: FlowRate
    sprinkler_count: int
    flow_per_sprinkler: FlowRate


# ── Sizing function ───────────────────────────────────────────────────────────


@dual_kwargs
def design_sprinkler_system(
    hazard: FireHazardClass,
    coverage_per_sprinkler_m2: float | None = None,
) -> SprinklerDesign:
    """Size a wet-pipe sprinkler system using the density/area method."""
    h = _coerce_hazard(hazard)
    coverage = (
        float(coverage_per_sprinkler_m2)
        if coverage_per_sprinkler_m2 is not None
        else max_coverage_per_sprinkler_m2(h)
    )
    assert coverage > 0, "coveragePerSprinklerM2 must be positive"

    density = design_density_lpm_per_m2(h)
    area = design_area(h)
    area_m2 = area.square_meters

    # Total system flow demand for the remote design area.
    total_flow_lpm = density * area_m2
    required_flow = FlowRate.liters_per_minute(total_flow_lpm)

    # Number of operating sprinkler heads covering the design area.
    count = math.ceil(area_m2 / coverage)

    # Per-head hydraulic demand (equal distribution; conservative for design).
    per_head = FlowRate.liters_per_minute(total_flow_lpm / count)

    return SprinklerDesign(
        hazard=h,
        design_area_value=area,
        required_flow=required_flow,
        sprinkler_count=count,
        flow_per_sprinkler=per_head,
    )


export_camel_aliases(globals())
