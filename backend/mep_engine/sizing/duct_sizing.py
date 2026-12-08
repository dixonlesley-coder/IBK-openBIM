"""HVAC duct-sizing module — §7 "air" code path.

Ported verbatim from packages/mechx_engine/lib/sizing/duct_sizing.dart.
Implements velocity and equal-friction sizing for circular and rectangular ducts,
ASHRAE circular-equivalent diameter conversion, and Darcy–Weisbach air friction.
"""
from __future__ import annotations

import math

from ..hydraulics import friction_factor_swamee_jain, reynolds, velocity_from_flow
from ..units import Diameter, FlowRate, Length, Roughness, Velocity
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases

# ── Standard duct-diameter series ──────────────────────────────────────────

# ISO/EN standard circular duct diameters in millimetres (ascending).
standard_duct_diameters_mm: tuple[float, ...] = (
    100.0,
    125.0,
    150.0,
    160.0,
    200.0,
    250.0,
    315.0,
    355.0,
    400.0,
    450.0,
    500.0,
    560.0,
    630.0,
    710.0,
    800.0,
    900.0,
    1000.0,
)

# Standard rectangular duct side lengths in millimetres (ascending).
standard_duct_sides_mm: tuple[float, ...] = (
    100.0,
    150.0,
    200.0,
    250.0,
    300.0,
    350.0,
    400.0,
    450.0,
    500.0,
    600.0,
    700.0,
    800.0,
    900.0,
    1000.0,
    1200.0,
)


# ── Result types ───────────────────────────────────────────────────────────


@dual_dataclass
class DuctSizingResult:
    """Outcome of a circular duct-sizing calculation."""

    diameter: Diameter
    actual_velocity: Velocity
    friction_per_metre_pa: float
    over_capacity: bool = False


@dual_dataclass
class RectangularDuctResult:
    """Outcome of a rectangular duct-sizing calculation."""

    width: Length
    height: Length
    equivalent_diameter: Diameter
    actual_velocity: Velocity
    friction_per_metre_pa: float
    over_capacity: bool = False


# ── Air constants ──────────────────────────────────────────────────────────

_AIR_DENSITY: float = 1.2
_AIR_KINEMATIC_VISCOSITY: float = 1.5e-5
_GALV_STEEL_ROUGHNESS: float = 9.0e-5
_VELOCITY_COMPARE_TOLERANCE: float = 1e-9


# ── Helpers & friction primitives ──────────────────────────────────────────


def _within_velocity(v: Velocity, cap: Velocity | None) -> bool:
    return cap is None or (
        v.meters_per_second
        <= cap.meters_per_second * (1.0 + _VELOCITY_COMPARE_TOLERANCE)
    )


def _side_covers(size_mm: float, ideal_mm: float) -> bool:
    return size_mm >= ideal_mm * (1.0 - _VELOCITY_COMPARE_TOLERANCE)


def _round_up_side(mm: float) -> float:
    for s in standard_duct_sides_mm:
        if _side_covers(s, mm):
            return s
    return standard_duct_sides_mm[-1]


@dual_kwargs
def duct_friction_pa_per_metre(
    q: FlowRate,
    d: Diameter,
    roughness: Roughness | None = None,
) -> float:
    """Darcy–Weisbach friction pressure drop per unit length (Pa/m) for circular duct."""
    v = velocity_from_flow(q, d)
    re = reynolds(v, d, kinematic_viscosity=_AIR_KINEMATIC_VISCOSITY)
    eps = roughness.meters if roughness is not None else _GALV_STEEL_ROUGHNESS
    rel_roughness = eps / d.meters
    f = friction_factor_swamee_jain(re, rel_roughness)
    return (
        f
        * (1.0 / d.meters)
        * (_AIR_DENSITY * v.meters_per_second * v.meters_per_second / 2.0)
    )


@dual_kwargs
def air_velocity_pressure_pa(velocity: Velocity) -> float:
    """Air velocity pressure (Pa) at mean velocity: rho * v^2 / 2."""
    return _AIR_DENSITY * velocity.meters_per_second * velocity.meters_per_second / 2.0


@dual_kwargs
def duct_fitting_loss_pa(
    c: float,
    flow: FlowRate,
    diameter: Diameter,
) -> float:
    """Static loss (Pa) of an inline duct fitting/restrictor with loss coefficient c."""
    return c * air_velocity_pressure_pa(velocity_from_flow(flow, diameter))


# ── Public sizing functions ────────────────────────────────────────────────


@dual_kwargs
def size_by_velocity(
    airflow: FlowRate,
    max_velocity: Velocity,
) -> DuctSizingResult:
    """Size a circular duct so the mean air velocity stays at or below max_velocity."""
    assert airflow.cubic_meters_per_second > 0.0, "airflow must be positive"
    assert max_velocity.meters_per_second > 0.0, "maxVelocity must be positive"

    area_si = airflow.cubic_meters_per_second / max_velocity.meters_per_second
    ideal_diameter_m = math.sqrt(4.0 * area_si / math.pi)
    ideal_diameter_mm = ideal_diameter_m * 1000.0

    over_capacity = not _side_covers(standard_duct_diameters_mm[-1], ideal_diameter_mm)
    if over_capacity:
        chosen_mm = standard_duct_diameters_mm[-1]
    else:
        chosen_mm = standard_duct_diameters_mm[-1]
        for size_mm in standard_duct_diameters_mm:
            if _side_covers(size_mm, ideal_diameter_mm):
                chosen_mm = size_mm
                break

    chosen = Diameter.mm(chosen_mm)
    actual_velocity = velocity_from_flow(airflow, chosen)
    friction = duct_friction_pa_per_metre(airflow, chosen)

    return DuctSizingResult(
        diameter=chosen,
        actual_velocity=actual_velocity,
        friction_per_metre_pa=friction,
        over_capacity=over_capacity,
    )


@dual_kwargs
def size_by_equal_friction(
    airflow: FlowRate,
    target_pa_per_metre: float = 1.0,
    max_velocity: Velocity | None = None,
) -> DuctSizingResult:
    """Size a circular duct so friction pressure drop <= target_pa_per_metre Pa/m."""
    assert airflow.cubic_meters_per_second > 0.0, "airflow must be positive"
    assert target_pa_per_metre > 0.0, "targetPaPerMetre must be positive"
    assert max_velocity is None or max_velocity.meters_per_second > 0.0, (
        "maxVelocity must be positive when supplied"
    )

    for size_mm in standard_duct_diameters_mm:
        d = Diameter.mm(size_mm)
        friction = duct_friction_pa_per_metre(airflow, d)
        actual_velocity = velocity_from_flow(airflow, d)
        if friction <= target_pa_per_metre and _within_velocity(
            actual_velocity, max_velocity
        ):
            return DuctSizingResult(
                diameter=d,
                actual_velocity=actual_velocity,
                friction_per_metre_pa=friction,
            )

    d = Diameter.mm(standard_duct_diameters_mm[-1])
    return DuctSizingResult(
        diameter=d,
        actual_velocity=velocity_from_flow(airflow, d),
        friction_per_metre_pa=duct_friction_pa_per_metre(airflow, d),
        over_capacity=True,
    )


@dual_kwargs
def rectangular_equivalent_diameter(a: Length, b: Length) -> Diameter:
    """Circular-equivalent diameter for a rectangular duct of sides a x b (ASHRAE)."""
    a_si = a.meters
    b_si = b.meters
    de_metre = 1.30 * math.pow(a_si * b_si, 0.625) / math.pow(a_si + b_si, 0.25)
    return Diameter(float(de_metre))


@dual_kwargs
def size_rectangular_by_velocity(
    airflow: FlowRate,
    max_velocity: Velocity,
    aspect_ratio: float = 1.5,
) -> RectangularDuctResult:
    """Size a rectangular duct so mean velocity <= max_velocity at aspect_ratio (W/H >= 1)."""
    assert airflow.cubic_meters_per_second > 0.0, "airflow must be positive"
    assert max_velocity.meters_per_second > 0.0, "maxVelocity must be positive"
    assert aspect_ratio >= 1.0, "aspectRatio (W/H) must be >= 1"

    req_area = airflow.cubic_meters_per_second / max_velocity.meters_per_second
    h_ideal_mm = math.sqrt(req_area / aspect_ratio) * 1000.0
    w_ideal_mm = aspect_ratio * math.sqrt(req_area / aspect_ratio) * 1000.0

    w = Length(_round_up_side(w_ideal_mm) / 1000.0)
    w_clamped = not _side_covers(standard_duct_sides_mm[-1], w_ideal_mm)
    h = Length(
        _round_up_side(req_area / w.meters * 1000.0 if w_clamped else h_ideal_mm)
        / 1000.0
    )
    actual_area = w.meters * h.meters
    v = Velocity(airflow.cubic_meters_per_second / actual_area)
    over_capacity = not _within_velocity(v, max_velocity)
    de = rectangular_equivalent_diameter(w, h)
    friction = duct_friction_pa_per_metre(airflow, de)

    return RectangularDuctResult(
        width=w,
        height=h,
        equivalent_diameter=de,
        actual_velocity=v,
        friction_per_metre_pa=friction,
        over_capacity=over_capacity,
    )


@dual_kwargs
def size_rectangular_by_equal_friction(
    airflow: FlowRate,
    target_pa_per_metre: float = 1.0,
    aspect_ratio: float = 1.5,
    max_velocity: Velocity | None = None,
) -> RectangularDuctResult:
    """Size a rectangular duct so friction pressure drop <= target_pa_per_metre Pa/m."""
    assert airflow.cubic_meters_per_second > 0.0, "airflow must be positive"
    assert target_pa_per_metre > 0.0, "targetPaPerMetre must be positive"
    assert aspect_ratio >= 1.0, "aspectRatio (W/H) must be >= 1"
    assert max_velocity is None or max_velocity.meters_per_second > 0.0, (
        "maxVelocity must be positive when supplied"
    )

    # Round 80 — velocity-method section is also a candidate when max_velocity is given.
    capped = (
        None
        if max_velocity is None
        else size_rectangular_by_velocity(
            airflow=airflow,
            max_velocity=max_velocity,
            aspect_ratio=aspect_ratio,
        )
    )
    capped_ok = (
        capped is not None
        and not capped.over_capacity
        and capped.friction_per_metre_pa <= target_pa_per_metre
    )

    def _area(r: RectangularDuctResult) -> float:
        return r.width.meters * r.height.meters

    for h_mm in standard_duct_sides_mm:
        h = Length(h_mm / 1000.0)
        w = Length(_round_up_side(aspect_ratio * h_mm) / 1000.0)
        de = rectangular_equivalent_diameter(w, h)
        friction = duct_friction_pa_per_metre(airflow, de)
        actual_area = w.meters * h.meters
        v = Velocity(airflow.cubic_meters_per_second / actual_area)
        if friction <= target_pa_per_metre and _within_velocity(v, max_velocity):
            if capped_ok and capped is not None and _area(capped) < actual_area - 1e-12:
                return capped
            return RectangularDuctResult(
                width=w,
                height=h,
                equivalent_diameter=de,
                actual_velocity=v,
                friction_per_metre_pa=friction,
            )

    if capped_ok and capped is not None:
        return capped

    h = Length(standard_duct_sides_mm[-1] / 1000.0)
    w = Length(standard_duct_sides_mm[-1] / 1000.0)
    de = rectangular_equivalent_diameter(w, h)
    actual_area = w.meters * h.meters
    return RectangularDuctResult(
        width=w,
        height=h,
        equivalent_diameter=de,
        actual_velocity=Velocity(airflow.cubic_meters_per_second / actual_area),
        friction_per_metre_pa=duct_friction_pa_per_metre(airflow, de),
        over_capacity=True,
    )


export_camel_aliases(globals())
