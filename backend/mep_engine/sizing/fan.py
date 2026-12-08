"""§8 Fan-duty sizing module — the HVAC analogue of pump.py.

Ported verbatim from packages/mechx_engine/lib/sizing/fan.dart.
Given the design airflow and total static pressure, computes air power (Q * dp),
shaft and motor-input power, and selects the smallest standard motor.
"""
from __future__ import annotations

from ..units import FlowRate, Power, Pressure
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases
from .operating_point import FanOperatingPoint, compute_fan_operating_point
from .pump import motor_oversized_for, select_motor, standard_motor_kw  # noqa: F401


@dual_dataclass
class FanDuty:
    """All power quantities for one fan duty point."""

    airflow: FlowRate
    total_static_pressure: Pressure
    air_power: Power
    shaft_power: Power
    motor_input_power: Power
    selected_motor: Power
    operating_point: FanOperatingPoint | None = None
    motor_oversized: bool = False


@dual_kwargs
def size_fan(
    airflow: FlowRate,
    total_static_pressure: Pressure,
    fan_efficiency: float = 0.65,
    motor_efficiency: float = 0.90,
    with_operating_point: bool = False,
    system_resistance_k: float | None = None,
) -> FanDuty:
    """Size a fan duty point and select the smallest adequate standard motor."""
    assert 0.0 < fan_efficiency <= 1.0, "fanEfficiency in (0,1]"
    assert 0.0 < motor_efficiency <= 1.0, "motorEfficiency in (0,1]"

    air = Power(airflow.cubic_meters_per_second * total_static_pressure.pascals)
    shaft = Power(air.watts / fan_efficiency)
    motor_input = Power(shaft.watts / motor_efficiency)

    wants_op = with_operating_point or system_resistance_k is not None
    operating_point = (
        compute_fan_operating_point(
            design_airflow=airflow,
            design_pressure=total_static_pressure,
            system_resistance_k=system_resistance_k,
        )
        if wants_op
        else None
    )

    return FanDuty(
        airflow=airflow,
        total_static_pressure=total_static_pressure,
        air_power=air,
        shaft_power=shaft,
        motor_input_power=motor_input,
        selected_motor=select_motor(shaft),
        operating_point=operating_point,
        motor_oversized=motor_oversized_for(shaft),
    )


export_camel_aliases(globals())
