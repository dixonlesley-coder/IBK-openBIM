"""§8 Pump-duty sizing module.

Ported verbatim from packages/mechx_engine/lib/sizing/pump.dart.
Selects the smallest standard motor frame size whose rated power covers the
pump shaft demand, then bundles hydraulic, shaft, motor-input, and selected
motor power values into a PumpDuty record.
"""
from __future__ import annotations

from ..hydraulics import hydraulic_power, shaft_power
from ..units import FlowRate, Head, Power
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases
from .operating_point import PumpOperatingPoint, compute_pump_operating_point

# ── Standard motor frame sizes ─────────────────────────────────────────────

# IEC / NEMA standard motor rated outputs in kilowatts, ascending.
# Round 21 — runs up to IEC 60072 frames 90 / 110 / 132 / 160 / 200 / 250 / 315 kW.
standard_motor_kw: tuple[float, ...] = (
    0.37,
    0.55,
    0.75,
    1.1,
    1.5,
    2.2,
    3.0,
    4.0,
    5.5,
    7.5,
    11.0,
    15.0,
    18.5,
    22.0,
    30.0,
    37.0,
    45.0,
    55.0,
    75.0,
    90.0,
    110.0,
    132.0,
    160.0,
    200.0,
    250.0,
    315.0,
)


# ── Result ─────────────────────────────────────────────────────────────────


@dual_dataclass
class PumpDuty:
    """All power quantities produced by size_pump for one duty point."""

    flow: FlowRate
    head: Head
    hydraulic_power: Power
    shaft_power: Power
    motor_input_power: Power
    selected_motor: Power
    operating_point: PumpOperatingPoint | None = None
    motor_oversized: bool = False


# ── Motor selection ────────────────────────────────────────────────────────


@dual_kwargs
def select_motor(shaft: Power) -> Power:
    """Return the smallest entry in standard_motor_kw >= shaft.in_kilo_watts."""
    required = shaft.in_kilo_watts
    for kw in standard_motor_kw:
        if kw >= required:
            return Power.kilo_watts(kw)
    return Power.kilo_watts(standard_motor_kw[-1])


@dual_kwargs
def motor_oversized_for(shaft: Power) -> bool:
    """M11 — true when shaft exceeds the largest entry in standard_motor_kw."""
    return shaft.in_kilo_watts > standard_motor_kw[-1]


# ── Public API ─────────────────────────────────────────────────────────────


@dual_kwargs
def size_pump(
    flow: FlowRate,
    head: Head,
    pump_efficiency: float = 0.70,
    motor_efficiency: float = 0.90,
    with_operating_point: bool = False,
    system_static_head: Head | None = None,
    system_resistance_k: float | None = None,
    suction_static_head: Head | None = None,
) -> PumpDuty:
    """Size a pump duty point and select the smallest adequate standard motor."""
    assert 0.0 < pump_efficiency <= 1.0, "pumpEfficiency must be in (0, 1]"
    assert 0.0 < motor_efficiency <= 1.0, "motorEfficiency must be in (0, 1]"

    hydraulic = hydraulic_power(flow=flow, head=head)
    shaft = shaft_power(flow=flow, head=head, efficiency=pump_efficiency)
    motor_input = Power(shaft.watts / motor_efficiency)
    selected = select_motor(shaft)

    wants_op = (
        with_operating_point
        or system_static_head is not None
        or system_resistance_k is not None
        or suction_static_head is not None
    )
    operating_point = (
        compute_pump_operating_point(
            design_flow=flow,
            design_head=head,
            system_static_head=system_static_head,
            system_resistance_k=system_resistance_k,
            suction_static_head=(
                suction_static_head if suction_static_head is not None else Head(0.0)
            ),
        )
        if wants_op
        else None
    )

    return PumpDuty(
        flow=flow,
        head=head,
        hydraulic_power=hydraulic,
        shaft_power=shaft,
        motor_input_power=motor_input,
        selected_motor=selected,
        operating_point=operating_point,
        motor_oversized=motor_oversized_for(shaft),
    )


export_camel_aliases(globals())
