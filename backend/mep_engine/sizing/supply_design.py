"""Supply-side design criteria and pump-head composition (pressurized path).

Ported verbatim from packages/mechx_engine/lib/sizing/supply_design.dart.
These are DESIGN choices the engineer sets — NOT SNI requirements. They sit
between the SNI 8153:2015 bounds: comfortably above the code minimum residual
at a fixture and well below the practical maximum and mandatory pressure-relief
threshold.
"""
from __future__ import annotations

from typing import ClassVar

from ..hydraulics import (
    DEFAULT_WATER_DENSITY,
    STANDARD_GRAVITY,
    head_from_pressure,
)
from ..units import Head, Length, Pressure
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases


@dual_dataclass
class SupplyDesignCriteria:
    """Design criteria for a pressurized (boosted/downfed) water-supply zone."""

    target_fixture_residual_pressure: Pressure

    # Lower bound of the recommended comfort band (2.0 bar).
    min_comfort_target: ClassVar[Pressure] = Pressure(200000.0)
    minComfortTarget: ClassVar[Pressure] = Pressure(200000.0)

    # Upper bound of the recommended comfort band (2.5 bar).
    max_comfort_target: ClassVar[Pressure] = Pressure(250000.0)
    maxComfortTarget: ClassVar[Pressure] = Pressure(250000.0)

    @classmethod
    def recommended(cls) -> SupplyDesignCriteria:
        """Recommended optimal target: 2.25 bar, midpoint of the 2.0–2.5 bar comfort band."""
        return cls(target_fixture_residual_pressure=Pressure(225000.0))

    @property
    def target_residual_head(self) -> Head:
        """The target residual expressed as a head of water (what it adds to pump duty)."""
        return head_from_pressure(self.target_fixture_residual_pressure)

    def required_pump_head(
        self,
        static_lift: Length,
        friction_loss: Head,
        density: float = DEFAULT_WATER_DENSITY,
        gravity: float = STANDARD_GRAVITY,
    ) -> Head:
        """Pump head required to hold target_fixture_residual_pressure at critical fixture."""
        return compute_required_pump_head(
            static_lift=static_lift,
            friction_loss=friction_loss,
            target_residual_pressure=self.target_fixture_residual_pressure,
            density=density,
            gravity=gravity,
        )


@dual_kwargs
def compute_required_pump_head(
    static_lift: Length,
    friction_loss: Head,
    target_residual_pressure: Pressure,
    density: float = DEFAULT_WATER_DENSITY,
    gravity: float = STANDARD_GRAVITY,
) -> Head:
    """Pump head a supply zone must provide so the critical fixture sees target_residual_pressure:

    H_pump = H_static + H_friction + H_residual
    """
    residual = head_from_pressure(
        target_residual_pressure,
        density=density,
        gravity=gravity,
    )
    return Head(static_lift.meters + friction_loss.meters + residual.meters)


export_camel_aliases(globals())
