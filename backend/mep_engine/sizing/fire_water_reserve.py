"""Backlog A-2 — fire-water RESERVE a fire tank must hold (V = Q_rated * t).

Ported verbatim from packages/mechx_engine/lib/sizing/fire_water_reserve.dart.
"""
from __future__ import annotations

from ..units import FlowRate
from ._types import DartStrEnum, dual_dataclass, dual_kwargs, export_camel_aliases
from .fire_sprinkler import FireHazardClass, _coerce_hazard

# Standpipe (hose) supply duration, minutes. NFPA 14 9.2 (30 min); // VERIFY notAnSniClause.
k_fire_reserve_standpipe_min: float = 30.0
kFireReserveStandpipeMin: float = k_fire_reserve_standpipe_min

# Sprinkler supply duration for LIGHT hazard, minutes. NFPA 13 Table 19.3.3.1.2 (30 min).
k_fire_reserve_light_hazard_min: float = 30.0
kFireReserveLightHazardMin: float = k_fire_reserve_light_hazard_min

# Sprinkler supply duration for ORDINARY hazard (groups 1-2), minutes. NFPA 13 (60 min).
k_fire_reserve_ordinary_hazard_min: float = 60.0
kFireReserveOrdinaryHazardMin: float = k_fire_reserve_ordinary_hazard_min

# Sprinkler supply duration for EXTRA hazard, minutes. NFPA 13 (90 min).
k_fire_reserve_extra_hazard_min: float = 90.0
kFireReserveExtraHazardMin: float = k_fire_reserve_extra_hazard_min


def fire_reserve_sprinkler_duration_min(hazard: FireHazardClass) -> float:
    """The sprinkler supply duration (minutes) of hazard."""
    h = _coerce_hazard(hazard)
    if h == FireHazardClass.lightHazard:
        return k_fire_reserve_light_hazard_min
    if h in (FireHazardClass.ordinaryHazard1, FireHazardClass.ordinaryHazard2):
        return k_fire_reserve_ordinary_hazard_min
    return k_fire_reserve_extra_hazard_min


@dual_dataclass
class FireWaterReserve:
    """The required fire-water reserve of one fire system."""

    rated_flow: FlowRate
    duration_min: float

    @property
    def volume_litres(self) -> float:
        """Required volume, litres: Q (L/s) * t (s)."""
        return self.rated_flow.in_liters_per_second * self.duration_min * 60.0


@dual_kwargs
def fire_water_reserve(
    rated_flow: FlowRate,
    standpipe: bool,
    sprinkler: bool,
    hazard: FireHazardClass,
) -> FireWaterReserve | None:
    """The reserve of a fire system rated at rated_flow for its drawn terminals."""
    if rated_flow.cubic_meters_per_second <= 0.0 or (not standpipe and not sprinkler):
        return None
    t = 0.0
    if standpipe and k_fire_reserve_standpipe_min > t:
        t = k_fire_reserve_standpipe_min
    if sprinkler:
        s = fire_reserve_sprinkler_duration_min(hazard)
        if s > t:
            t = s
    return FireWaterReserve(rated_flow=rated_flow, duration_min=t)


class FireTankVerdict(DartStrEnum):
    """The judge's verdict on one fire tank."""

    ok = "ok"
    undersized = "undersized"
    unset = "unset"


@dual_kwargs
def judge_fire_tank(
    capacity_litres: float | None = None,
    required_litres: float | None = None,
) -> FireTankVerdict:
    """JUDGE-ONLY: capacity_litres (None when unset) against required_litres."""
    if required_litres is None:
        raise TypeError("judge_fire_tank() missing required argument 'required_litres'")
    if capacity_litres is None:
        return FireTankVerdict.unset
    return (
        FireTankVerdict.undersized
        if capacity_litres + 1e-9 < required_litres
        else FireTankVerdict.ok
    )


export_camel_aliases(globals())
