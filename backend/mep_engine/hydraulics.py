"""Pure hydraulic-formula kernel for the MEP engine.

Ported from packages/mechx_engine/lib/hydraulics.dart.
Holds primitive relations (areas, velocities, friction, head loss, pump energy).
Every function maps typed SI quantities to typed SI quantities, providing both
Pythonic snake_case and Dart-parity camelCase identifiers and keyword options.
"""
from __future__ import annotations

import math

from .units import Area, Diameter, FlowRate, Head, Length, Power, Pressure, Velocity

# ── Physical constants & default fluid properties ──────────────────────────

STANDARD_GRAVITY: float = 9.81
standard_gravity: float = STANDARD_GRAVITY
standardGravity: float = STANDARD_GRAVITY

DEFAULT_WATER_DENSITY: float = 1000.0
default_water_density: float = DEFAULT_WATER_DENSITY
defaultWaterDensity: float = DEFAULT_WATER_DENSITY

DEFAULT_KINEMATIC_VISCOSITY: float = 1.004e-6
default_kinematic_viscosity: float = DEFAULT_KINEMATIC_VISCOSITY
defaultKinematicViscosity: float = DEFAULT_KINEMATIC_VISCOSITY

# ── Geometry ───────────────────────────────────────────────────────────────

LAMINAR_REYNOLDS_LIMIT: float = 2300.0
laminar_reynolds_limit: float = LAMINAR_REYNOLDS_LIMIT
laminarReynoldsLimit: float = LAMINAR_REYNOLDS_LIMIT

_LN10: float = math.log(10.0)


def _pow(base: float, exponent: float) -> float:
    return float(math.pow(base, exponent))


def _log10(x: float) -> float:
    return math.log(x) / _LN10


def circular_area(diameter: Diameter) -> Area:
    """Cross-sectional area of a circular pipe of inside diameter."""
    assert diameter.meters > 0, "diameter must be positive"
    return Area(math.pi * diameter.meters * diameter.meters / 4.0)


circularArea = circular_area


def velocity_from_flow(flow: FlowRate, diameter: Diameter) -> Velocity:
    """Mean velocity for a given volumetric flow in a circular pipe (v = Q / A)."""
    assert diameter.meters > 0, "diameter must be positive"
    return Velocity(flow.cubic_meters_per_second / circular_area(diameter).square_meters)


velocityFromFlow = velocity_from_flow


def flow_from_velocity(velocity: Velocity, diameter: Diameter) -> FlowRate:
    """Volumetric flow for a given mean velocity in a circular pipe (Q = v * A)."""
    return FlowRate(velocity.meters_per_second * circular_area(diameter).square_meters)


flowFromVelocity = flow_from_velocity


# ── Pressurized flow: Reynolds / friction / Darcy–Weisbach ─────────────────


def reynolds(
    velocity: Velocity,
    diameter: Diameter,
    kinematic_viscosity: float = DEFAULT_KINEMATIC_VISCOSITY,
    *,
    kinematicViscosity: float | None = None,
) -> float:
    """Reynolds number (dimensionless) for full-bore circular flow."""
    nu = kinematicViscosity if kinematicViscosity is not None else kinematic_viscosity
    assert diameter.meters > 0, "diameter must be positive"
    assert nu > 0, "kinematic viscosity must be positive"
    return velocity.meters_per_second * diameter.meters / nu


def friction_factor_swamee_jain(
    reynolds: float,
    relative_roughness: float | None = None,
    *,
    relativeRoughness: float | None = None,
) -> float:
    """Darcy friction factor via Hagen–Poiseuille (Re <= 2300) or Swamee–Jain."""
    rel = relativeRoughness if relativeRoughness is not None else relative_roughness
    if rel is None:
        raise TypeError("friction_factor_swamee_jain() missing required argument 'relative_roughness'")
    assert reynolds >= 0, "Reynolds number must be non-negative"
    if reynolds <= 0:
        return 0.0
    if reynolds <= LAMINAR_REYNOLDS_LIMIT:
        return 64.0 / reynolds
    denom = _log10(rel / 3.7 + 5.74 / _pow(reynolds, 0.9))
    return 0.25 / (denom * denom)


frictionFactorSwameeJain = friction_factor_swamee_jain


def friction_factor_colebrook(
    reynolds: float,
    relative_roughness: float | None = None,
    iterations: int = 16,
    tolerance: float = 1e-10,
    *,
    relativeRoughness: float | None = None,
) -> float:
    """Darcy friction factor by iterating implicit Colebrook–White seeded with Swamee–Jain."""
    rel = relativeRoughness if relativeRoughness is not None else relative_roughness
    if rel is None:
        raise TypeError("friction_factor_colebrook() missing required argument 'relative_roughness'")
    if reynolds <= LAMINAR_REYNOLDS_LIMIT:
        return friction_factor_swamee_jain(reynolds, rel)
    f = friction_factor_swamee_jain(reynolds, rel)
    for _ in range(iterations):
        rhs = -2.0 * _log10(rel / 3.7 + 2.51 / (reynolds * math.sqrt(f)))
        nxt = 1.0 / (rhs * rhs)
        if abs(nxt - f) <= tolerance:
            return nxt
        f = nxt
    return f


frictionFactorColebrook = friction_factor_colebrook


def head_loss_darcy(
    friction_factor: float | None = None,
    length: Length | None = None,
    diameter: Diameter | None = None,
    velocity: Velocity | None = None,
    gravity: float = STANDARD_GRAVITY,
    *,
    frictionFactor: float | None = None,
) -> Head:
    """Friction head loss along a pipe via Darcy–Weisbach: h_f = f * (L/D) * v^2 / (2g)."""
    f = frictionFactor if frictionFactor is not None else friction_factor
    if f is None or length is None or diameter is None or velocity is None:
        raise TypeError("head_loss_darcy() requires friction_factor, length, diameter, and velocity")
    v = velocity.meters_per_second
    return Head(f * (length.meters / diameter.meters) * (v * v) / (2.0 * gravity))


headLossDarcy = head_loss_darcy
darcy_weisbach_head_loss = head_loss_darcy
darcyWeisbachHeadLoss = head_loss_darcy


def minor_loss_head(
    k: float,
    velocity: Velocity,
    gravity: float = STANDARD_GRAVITY,
) -> Head:
    """Minor (local / fitting) head loss h = K * v^2 / (2g)."""
    v = velocity.meters_per_second
    return Head(k * v * v / (2.0 * gravity))


minorLossHead = minor_loss_head


def head_loss_hazen_williams(
    flow: FlowRate,
    length: Length,
    diameter: Diameter,
    hazen_williams_c: float | None = None,
    *,
    hazenWilliamsC: float | None = None,
) -> Head:
    """Friction head loss via Hazen–Williams (SI form, water only):
    h_f = 10.67 * L * Q^1.852 / (C^1.852 * D^4.8704).
    """
    c = hazenWilliamsC if hazenWilliamsC is not None else hazen_williams_c
    if c is None:
        raise TypeError("head_loss_hazen_williams() missing required argument 'hazen_williams_c'")
    assert diameter.meters > 0, "diameter must be positive"
    assert c > 0, "Hazen–Williams C must be positive"
    q = flow.cubic_meters_per_second
    assert q >= 0, "flow must be non-negative"
    if q == 0.0:
        return Head(0.0)
    d = diameter.meters
    hf = 10.67 * length.meters * _pow(q, 1.852) / (_pow(c, 1.852) * _pow(d, 4.8704))
    return Head(hf)


headLossHazenWilliams = head_loss_hazen_williams
hazen_williams_head_loss = head_loss_hazen_williams
hazenWilliamsHeadLoss = head_loss_hazen_williams


# ── Gravity flow: Manning (drainage) ───────────────────────────────────────


def manning_velocity(
    manning_n: float | None = None,
    hydraulic_radius: Length | None = None,
    slope: float | None = None,
    *,
    manningN: float | None = None,
    hydraulicRadius: Length | None = None,
) -> Velocity:
    """Mean velocity from the Manning equation: v = (1/n) * R^(2/3) * S^(1/2)."""
    n = manningN if manningN is not None else manning_n
    r = hydraulicRadius if hydraulicRadius is not None else hydraulic_radius
    if n is None or r is None or slope is None:
        raise TypeError("manning_velocity() requires manning_n, hydraulic_radius, and slope")
    assert n > 0, "Manning's n must be positive"
    assert slope >= 0, "slope must be non-negative"
    assert r.meters >= 0, "hydraulic radius must be non-negative"
    return Velocity((1.0 / n) * _pow(r.meters, 2.0 / 3.0) * math.sqrt(slope))


manningVelocity = manning_velocity


def manning_flow_full(
    diameter: Diameter,
    manning_n: float | None = None,
    slope: float | None = None,
    *,
    manningN: float | None = None,
) -> FlowRate:
    """Full-bore Manning discharge for a circular pipe (R = D/4, A = pi*D^2/4)."""
    n = manningN if manningN is not None else manning_n
    if n is None or slope is None:
        raise TypeError("manning_flow_full() requires diameter, manning_n, and slope")
    area = circular_area(diameter)
    radius = Length(diameter.meters / 4.0)
    v = manning_velocity(manning_n=n, hydraulic_radius=radius, slope=slope)
    return FlowRate(v.meters_per_second * area.square_meters)


manningFlowFull = manning_flow_full


# ── Pump / energy ──────────────────────────────────────────────────────────


def hydraulic_power(
    flow: FlowRate,
    head: Head,
    density: float = DEFAULT_WATER_DENSITY,
    gravity: float = STANDARD_GRAVITY,
) -> Power:
    """Useful (hydraulic) power delivered to the fluid: P = rho * g * Q * H."""
    return Power(density * gravity * flow.cubic_meters_per_second * head.meters)


hydraulicPower = hydraulic_power


def shaft_power(
    flow: FlowRate,
    head: Head,
    efficiency: float,
    density: float = DEFAULT_WATER_DENSITY,
    gravity: float = STANDARD_GRAVITY,
) -> Power:
    """Shaft (brake) power a pump must supply: hydraulic power / efficiency."""
    assert 0 < efficiency <= 1, "efficiency must be in (0, 1]"
    hyd = hydraulic_power(flow=flow, head=head, density=density, gravity=gravity)
    return Power(hyd.watts / efficiency)


shaftPower = shaft_power


# ── Pressure ↔ head ────────────────────────────────────────────────────────


def pressure_from_head(
    head: Head,
    density: float = DEFAULT_WATER_DENSITY,
    gravity: float = STANDARD_GRAVITY,
) -> Pressure:
    """Convert a head of fluid to pressure: P = rho * g * h."""
    return Pressure(density * gravity * head.meters)


pressureFromHead = pressure_from_head


def head_from_pressure(
    pressure: Pressure,
    density: float = DEFAULT_WATER_DENSITY,
    gravity: float = STANDARD_GRAVITY,
) -> Head:
    """Convert a pressure to head of fluid: h = P / (rho * g)."""
    assert density > 0 and gravity > 0, "density and gravity must be positive"
    return Head(pressure.pascals / (density * gravity))


headFromPressure = head_from_pressure
