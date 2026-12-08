"""Pump/fan operating-point + NPSH analysis.

Ported verbatim from packages/mechx_engine/lib/sizing/operating_point.dart.
Composes the system-resistance curve and the modelled equipment curve, finds
their closed-form intersection, evaluates crossing stability (M12 relative
flow sensitivity), and (for pumps) performs an available-vs-required NPSH
cavitation check.
"""
from __future__ import annotations

import math

from ..hydraulics import DEFAULT_WATER_DENSITY, STANDARD_GRAVITY
from ..units import FlowRate, Head, Pressure
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases

# ── Representative-curve constants (// VERIFY — simplified model) ──────────

# Shutoff (zero-flow) head as a fraction of the design head for the modelled
# equipment curve. // VERIFY — representative, not a certified curve.
k_equipment_shutoff_head_ratio: float = 1.25

# Standard atmospheric pressure at sea level (Pa). // VERIFY.
k_standard_atmospheric_pa: float = 101325.0

# Vapour pressure of water at ~20 °C (Pa). // VERIFY.
k_water_vapour_pressure_20_c_pa: float = 2339.0
k_water_vapour_pressure_20c_pa: float = k_water_vapour_pressure_20_c_pa
kWaterVapourPressure20CPa: float = k_water_vapour_pressure_20_c_pa

# Suction-side friction head as a fraction of the (modelled) static suction head.
# // VERIFY — general allowance, not an SNI clause.
k_suction_friction_fraction: float = 0.10

# Suction specific speed used to estimate NPSH_required (M12), metric units.
# // VERIFY `notAnSniClause`.
k_suction_specific_speed: float = 160.0

# Assumed rotational speed for the NPSH_required correlation, rpm.
# // VERIFY `notAnSniClause`.
k_assumed_pump_speed_rpm: float = 2900.0

# Conservative floor on the estimated NPSH_required, metres.
# // VERIFY `notAnSniClause`.
k_min_npsh_required_m: float = 0.5

# Relative-flow-sensitivity limit above which the curve crossing is reported
# as ill-conditioned (shallow). // VERIFY `notAnSniClause`.
k_operating_point_flow_sensitivity_limit: float = 5.0

# Cavitation safety margin: NPSH_available must exceed this multiple of
# NPSH_required or cavitation risk is flagged. // VERIFY.
k_npsh_safety_margin: float = 1.5


# ── Shared crossing conditioning (internal) ───────────────────────────────


def _crossing_flow_sensitivity(
    *,
    operating_value: float,
    shutoff_value: float,
    static_value: float,
) -> float:
    """Relative flow sensitivity S = H_op / (2 * (H_shutoff - H_static))."""
    margin = shutoff_value - static_value
    if margin <= 0.0:
        return math.inf
    return operating_value / (2.0 * margin)


# ── Pump operating point ──────────────────────────────────────────────────


@dual_dataclass
class PumpOperatingPoint:
    """The pump system x equipment curve intersection + NPSH cavitation check."""

    system_static_head: Head
    system_resistance_k: float
    equipment_shutoff_head: Head
    equipment_droop_a: float
    operating_flow: FlowRate
    operating_head: Head
    design_flow: FlowRate
    design_head: Head
    stable: bool
    npsh_available: Head
    npsh_required: Head
    cavitation_risk: bool

    @property
    def flow_ratio(self) -> float:
        """Operating flow as a fraction of the design flow."""
        return (
            self.operating_flow.cubic_meters_per_second
            / self.design_flow.cubic_meters_per_second
            if self.design_flow.cubic_meters_per_second > 0.0
            else 0.0
        )


@dual_kwargs
def compute_pump_operating_point(
    design_flow: FlowRate,
    design_head: Head,
    system_static_head: Head | None = None,
    system_resistance_k: float | None = None,
    suction_static_head: Head = Head(0.0),
    atmospheric_pressure: float = k_standard_atmospheric_pa,
    vapour_pressure: float = k_water_vapour_pressure_20_c_pa,
    density: float = DEFAULT_WATER_DENSITY,
    gravity: float = STANDARD_GRAVITY,
) -> PumpOperatingPoint:
    """Compose a PumpOperatingPoint over a sized duty point."""
    qd = design_flow.cubic_meters_per_second
    hd = design_head.meters

    # System curve: H_sys(Q) = H_static + k * Q^2
    if system_resistance_k is not None and system_static_head is not None:
        k = float(system_resistance_k)
        h_static = system_static_head.meters
    elif system_resistance_k is not None:
        k = float(system_resistance_k)
        h_static = hd - k * qd * qd
    elif system_static_head is not None:
        h_static = system_static_head.meters
        k = (hd - h_static) / (qd * qd) if qd > 0.0 else 0.0
    else:
        h_static = 0.5 * hd
        k = (0.5 * hd) / (qd * qd) if qd > 0.0 else 0.0

    # Equipment curve: H_eq(Q) = H_shutoff - a * Q^2
    h_shutoff = hd * k_equipment_shutoff_head_ratio
    a = (h_shutoff - hd) / (qd * qd) if qd > 0.0 else 0.0

    # Intersection (closed form)
    head_margin = h_shutoff - h_static
    den = k + a
    stable = True
    if head_margin <= 0.0 or den <= 0.0:
        q_op = 0.0
        stable = False
    else:
        q_op = math.sqrt(head_margin / den)
    h_op = h_static + k * q_op * q_op

    # Shallow-crossing test (M12)
    if stable:
        sensitivity = _crossing_flow_sensitivity(
            operating_value=h_op,
            shutoff_value=h_shutoff,
            static_value=h_static,
        )
        if sensitivity > k_operating_point_flow_sensitivity_limit:
            stable = False

    # NPSH (// VERIFY estimates)
    atm_head = atmospheric_pressure / (density * gravity)
    vap_head = vapour_pressure / (density * gravity)
    h_suction_static = suction_static_head.meters
    h_suction_fric = k_suction_friction_fraction * abs(h_suction_static)
    npsh_a = atm_head - vap_head + h_suction_static - h_suction_fric

    npsh_r = 0.0
    if q_op > 0.0:
        correlated = float(
            math.pow(
                k_assumed_pump_speed_rpm * math.sqrt(q_op) / k_suction_specific_speed,
                4.0 / 3.0,
            )
        )
        npsh_r = correlated if correlated > k_min_npsh_required_m else k_min_npsh_required_m

    cavitation = npsh_r > 0.0 and npsh_a < k_npsh_safety_margin * npsh_r

    return PumpOperatingPoint(
        system_static_head=Head(h_static),
        system_resistance_k=k,
        equipment_shutoff_head=Head(h_shutoff),
        equipment_droop_a=a,
        operating_flow=FlowRate(q_op),
        operating_head=Head(h_op),
        design_flow=design_flow,
        design_head=design_head,
        stable=stable,
        npsh_available=Head(npsh_a),
        npsh_required=Head(npsh_r),
        cavitation_risk=cavitation,
    )


# ── Fan operating point ───────────────────────────────────────────────────


@dual_dataclass
class FanOperatingPoint:
    """The fan system x equipment curve intersection. Pressures in pascals."""

    system_resistance_k: float
    equipment_shutoff_pressure: Pressure
    equipment_droop_a: float
    operating_flow: FlowRate
    operating_pressure: Pressure
    design_airflow: FlowRate
    design_pressure: Pressure
    stable: bool
    system_static_pressure: Pressure = Pressure(0.0)

    @property
    def flow_ratio(self) -> float:
        """Operating flow as a fraction of the design airflow."""
        return (
            self.operating_flow.cubic_meters_per_second
            / self.design_airflow.cubic_meters_per_second
            if self.design_airflow.cubic_meters_per_second > 0.0
            else 0.0
        )


@dual_kwargs
def compute_fan_operating_point(
    design_airflow: FlowRate,
    design_pressure: Pressure,
    system_static_pressure: Pressure = Pressure(0.0),
    system_resistance_k: float | None = None,
) -> FanOperatingPoint:
    """Compose a FanOperatingPoint over a sized fan duty point."""
    qd = design_airflow.cubic_meters_per_second
    pd = design_pressure.pascals
    p_static = system_static_pressure.pascals

    # System curve: dp_sys(Q) = dp_static + k * Q^2
    if system_resistance_k is not None:
        k = float(system_resistance_k)
    else:
        back_solved = (pd - p_static) / (qd * qd) if qd > 0.0 else 0.0
        k = back_solved if back_solved > 0.0 else 0.0

    # Equipment curve pinned to the design point with a representative shutoff.
    p_shutoff = pd * k_equipment_shutoff_head_ratio
    a = (p_shutoff - pd) / (qd * qd) if qd > 0.0 else 0.0

    # Intersection
    pressure_margin = p_shutoff - p_static
    den = k + a
    stable = True
    if pressure_margin <= 0.0 or den <= 0.0:
        q_op = 0.0
        stable = False
    else:
        q_op = math.sqrt(pressure_margin / den)
    p_op = p_static + k * q_op * q_op

    # Shallow-crossing test (M12)
    if stable:
        sensitivity = _crossing_flow_sensitivity(
            operating_value=p_op,
            shutoff_value=p_shutoff,
            static_value=p_static,
        )
        if sensitivity > k_operating_point_flow_sensitivity_limit:
            stable = False

    return FanOperatingPoint(
        system_static_pressure=Pressure(p_static),
        system_resistance_k=k,
        equipment_shutoff_pressure=Pressure(p_shutoff),
        equipment_droop_a=a,
        operating_flow=FlowRate(q_op),
        operating_pressure=Pressure(p_op),
        design_airflow=design_airflow,
        design_pressure=design_pressure,
        stable=stable,
    )


export_camel_aliases(globals())
