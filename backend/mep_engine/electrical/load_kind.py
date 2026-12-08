"""Load-type catalog for the electrical domain — typical electrical characteristics
and design defaults per kind of load.

Ported verbatim from packages/mechx_engine/lib/electrical/load_kind.dart.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..standards.profile import _DartStrEnum
from ..standards.puil import BreakerCurve

# Assumed full-load efficiency of an induction motor when only the shaft
# (mechanical) kW is given.
# VERIFY — secondarySource (assumed IE3 induction-motor efficiency; no PUIL clause).
k_assumed_motor_efficiency: float = 0.88
kAssumedMotorEfficiency: float = k_assumed_motor_efficiency

# Switching / protection current multiple for a capacitor-bank way over its rated current
# (1.3 x 1.1 ≈ 1.43 x Ib, IEC 60831-1 / IEC 60364-5-55).
# VERIFY — secondarySource.
k_capacitor_switching_factor: float = 1.43
kCapacitorSwitchingFactor: float = k_capacitor_switching_factor


class LoadKind(_DartStrEnum):
    """The kinds of electrical load the engine knows defaults for."""
    general = "general"
    lighting = "lighting"
    socket = "socket"
    heating = "heating"
    hvac = "hvac"
    motor = "motor"
    pump = "pump"
    evCharger = "evCharger"
    welding = "welding"
    capacitor = "capacitor"
    ups = "ups"
    spare = "spare"
    feeder = "feeder"


@dataclass(frozen=True, init=False, slots=True)
class LoadDefaults:
    """Typical electrical defaults for a LoadKind."""
    label: str
    cos_phi: float
    demand_factor: float
    curve: BreakerCurve
    three_phase_preferred: bool
    motor_like: bool
    needs_neutral: bool

    def __init__(
        self,
        label: str,
        cos_phi: float | None = None,
        demand_factor: float | None = None,
        curve: BreakerCurve | None = None,
        three_phase_preferred: bool | None = None,
        motor_like: bool | None = None,
        needs_neutral: bool | None = None,
        *,
        cosPhi: float | None = None,
        demandFactor: float | None = None,
        threePhasePreferred: bool | None = None,
        motorLike: bool | None = None,
        needsNeutral: bool | None = None,
    ) -> None:
        cp = cosPhi if cosPhi is not None else cos_phi
        df = demandFactor if demandFactor is not None else demand_factor
        tpp = threePhasePreferred if threePhasePreferred is not None else three_phase_preferred
        ml = motorLike if motorLike is not None else motor_like
        nn = needsNeutral if needsNeutral is not None else needs_neutral
        if cp is None or df is None or curve is None or tpp is None or ml is None or nn is None:
            raise TypeError("LoadDefaults missing required arguments")
        object.__setattr__(self, "label", str(label))
        object.__setattr__(self, "cos_phi", float(cp))
        object.__setattr__(self, "demand_factor", float(df))
        object.__setattr__(self, "curve", BreakerCurve(curve))
        object.__setattr__(self, "three_phase_preferred", bool(tpp))
        object.__setattr__(self, "motor_like", bool(ml))
        object.__setattr__(self, "needs_neutral", bool(nn))

    @property
    def cosPhi(self) -> float:
        return self.cos_phi

    @property
    def demandFactor(self) -> float:
        return self.demand_factor

    @property
    def threePhasePreferred(self) -> bool:
        return self.three_phase_preferred

    @property
    def motorLike(self) -> bool:
        return self.motor_like

    @property
    def needsNeutral(self) -> bool:
        return self.needs_neutral


load_defaults: dict[LoadKind, LoadDefaults] = {
    LoadKind.general: LoadDefaults(
        label="General", cos_phi=0.85, demand_factor=1.0, curve=BreakerCurve.c,
        three_phase_preferred=False, motor_like=False, needs_neutral=True,
    ),
    LoadKind.lighting: LoadDefaults(
        label="Lighting", cos_phi=0.9, demand_factor=1.0, curve=BreakerCurve.b,
        three_phase_preferred=False, motor_like=False, needs_neutral=True,
    ),
    LoadKind.socket: LoadDefaults(
        label="Socket outlets", cos_phi=0.9, demand_factor=0.7, curve=BreakerCurve.c,
        three_phase_preferred=False, motor_like=False, needs_neutral=True,
    ),
    LoadKind.heating: LoadDefaults(
        label="Heating / resistive", cos_phi=1.0, demand_factor=1.0, curve=BreakerCurve.c,
        three_phase_preferred=True, motor_like=False, needs_neutral=False,
    ),
    LoadKind.hvac: LoadDefaults(
        label="HVAC / air-con", cos_phi=0.85, demand_factor=0.9, curve=BreakerCurve.c,
        three_phase_preferred=True, motor_like=True, needs_neutral=True,
    ),
    LoadKind.motor: LoadDefaults(
        label="Motor", cos_phi=0.85, demand_factor=1.0, curve=BreakerCurve.d,
        three_phase_preferred=True, motor_like=True, needs_neutral=False,
    ),
    LoadKind.pump: LoadDefaults(
        label="Pump", cos_phi=0.85, demand_factor=1.0, curve=BreakerCurve.d,
        three_phase_preferred=True, motor_like=True, needs_neutral=False,
    ),
    LoadKind.evCharger: LoadDefaults(
        label="EV charger", cos_phi=0.98, demand_factor=1.0, curve=BreakerCurve.c,
        three_phase_preferred=True, motor_like=False, needs_neutral=True,
    ),
    LoadKind.welding: LoadDefaults(
        label="Welding", cos_phi=0.7, demand_factor=0.5, curve=BreakerCurve.d,
        three_phase_preferred=True, motor_like=False, needs_neutral=True,
    ),
    LoadKind.capacitor: LoadDefaults(
        label="Capacitor bank", cos_phi=1.0, demand_factor=1.0, curve=BreakerCurve.c,
        three_phase_preferred=True, motor_like=False, needs_neutral=False,
    ),
    LoadKind.ups: LoadDefaults(
        label="UPS", cos_phi=0.9, demand_factor=1.0, curve=BreakerCurve.c,
        three_phase_preferred=False, motor_like=False, needs_neutral=True,
    ),
    LoadKind.spare: LoadDefaults(
        label="Spare way", cos_phi=1.0, demand_factor=0.0, curve=BreakerCurve.c,
        three_phase_preferred=False, motor_like=False, needs_neutral=True,
    ),
    LoadKind.feeder: LoadDefaults(
        label="Feeder (sub-panel)", cos_phi=0.85, demand_factor=1.0, curve=BreakerCurve.c,
        three_phase_preferred=True, motor_like=False, needs_neutral=True,
    ),
}
loadDefaults = load_defaults

single_phase_max_w: float = 5500.0
singlePhaseMaxW: float = single_phase_max_w

motor_three_phase_kw: float = 3.0
motorThreePhaseKw: float = motor_three_phase_kw
