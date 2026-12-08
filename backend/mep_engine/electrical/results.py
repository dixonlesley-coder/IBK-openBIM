"""Result records produced by the electrical sizing functions.

Ported verbatim from packages/mechx_engine/lib/electrical/results.dart.
"""
from __future__ import annotations

from ..sizing._types import dual_dataclass, export_camel_aliases
from ..standards.profile import _DartStrEnum
from ..standards.puil import BreakerClass, BreakerCurve
from ..units import Current

# Round 42 — the STAR-DELTA physical model: internal cubicle wiring allowance (m).
# // VERIFY (notAnSniClause): typical cubicle wiring allowance, not a code figure.
k_star_delta_internal_wiring_m: float = 2.0
kStarDeltaInternalWiringM: float = k_star_delta_internal_wiring_m


@dual_dataclass
class VoltageDropResult:
    """Voltage-drop over a cable run, with the applicable limit + pass/fail."""
    drop_v: float
    drop_percent: float
    limit_percent: float
    within_limit: bool


@dual_dataclass
class BreakerResult:
    """Selected protective device."""
    rating_a: Current
    device_class: BreakerClass
    curve: BreakerCurve
    overridden: bool = False


@dual_dataclass
class CableResult:
    """Selected cable conductor."""
    csa_mm2: float
    base_kha: Current
    derated_iz: Current
    derating_factor: float
    vd_driven: bool = False
    applied_rule: str = ""
    runs_per_phase: int | None = None
    ampacity_reached: bool = True
    iz_required: Current | None = None
    iz_basis_current: Current | None = None
    continuous_load_factor: float | None = None


class BusbarSizingReason(_DartStrEnum):
    """What governed a busbar's selected cross-section."""
    ampacity = "ampacity"
    withstand = "withstand"


@dual_dataclass
class BusbarWithstand:
    """A busbar short-circuit withstand result (IEC 61439-1 §9.3)."""
    fault_ka: float
    duration_s: float
    icw_ka: float
    ipk_ka: float
    peak_factor: float
    adequate: bool
    margin_ka: float


@dual_dataclass
class BusbarResult:
    """Sized panel busbar — standard flat copper bar or parallel top-rung bars."""
    width_mm: float
    thickness_mm: float
    csa_mm2: float
    ampacity_a: Current
    total_current_a: Current
    sizing_reason: BusbarSizingReason = BusbarSizingReason.ampacity
    withstand: BusbarWithstand | None = None
    parallel_bars: int = 1

    @property
    def bar_csa_mm2(self) -> float:
        """One bar's cross-section (mm²)."""
        return self.csa_mm2 / self.parallel_bars


@dual_dataclass
class NeutralPeBars:
    """Neutral + protective-earth (PE) bar sizing derived from the phase bar."""
    neutral_csa_mm2: float
    neutral_ampacity_a: Current
    pe_csa_mm2: float
    neutral_oversize_factor: float = 1.0
    triplen_fraction: float = 0.0
    oversized: bool = False
    neutral_parallel_bars: int = 1
    pe_parallel_bars: int = 1
    set_bar_width_mm: float = 0.0
    set_bar_thickness_mm: float = 0.0


export_camel_aliases(globals())
