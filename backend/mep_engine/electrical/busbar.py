"""Busbar sizing — pure functions ported from PanelMaker `engine/busbar.ts`.

(`sizeBusbar`, `sizeNeutralPeBars`). Panel-level section splitting
(`splitBusbarSections`) belongs with the A4 panel orchestrator.

Ported verbatim from packages/mechx_engine/lib/electrical/busbar.dart.
"""
from __future__ import annotations

import math
from typing import NamedTuple

from ..sizing._types import dual_kwargs, export_camel_aliases
from ..standards.puil import ElectricalStandardsProfile
from ..units import Current
from .results import (
    BusbarResult,
    BusbarSizingReason,
    BusbarWithstand,
    NeutralPeBars,
)
from .sizing import _dart_fixed, round_to

# Default short-circuit clearing time (s) for the busbar thermal-withstand
# (Icw) check, when no device clearing time is supplied. 1 s is the basis on
# which assembly Icw ratings are conventionally declared (IEC 61439-1 §9.3.2).
#
# IMPORTANT — basis consistency: the adequacy verdict here scales the bar's
# thermal capability by 1/√t, so it is valid ONLY if the upstream protective
# device actually clears the fault within [durationS]. The result echoes
# [durationS] so the basis is explicit, not hidden.
# VERIFY — notAnSniClause (IEC 61439-1 conventional 1-second Icw basis).
busbar_default_clearing_time_s: float = 1.0

# Numerical tolerance (kA) comparing Icw against the prospective fault.
_withstand_tolerance_ka: float = 1e-6


class BarSet(NamedTuple):
    """Dart record ({int n, double csaMm2, double ampacityA})."""
    n: int
    csa_mm2: float
    ampacity_a: float

    @property
    def csaMm2(self) -> float:
        return self.csa_mm2

    @property
    def ampacityA(self) -> float:
        return self.ampacity_a


@dual_kwargs
def min_csa_for_withstand(
    profile: ElectricalStandardsProfile,
    fault_ka: float,
    *,
    duration_s: float = busbar_default_clearing_time_s,
) -> float:
    """Minimum copper bar cross-section (mm²) whose adiabatic Icw covers fault_ka."""
    if fault_ka <= 0:
        return 0
    t = duration_s if duration_s > 0 else busbar_default_clearing_time_s
    return (fault_ka * 1000 * math.sqrt(t)) / profile.busbar_short_time_density_a_per_mm2


@dual_kwargs
def check_busbar_withstand(
    profile: ElectricalStandardsProfile,
    csa_mm2: float,
    fault_ka: float,
    *,
    duration_s: float = busbar_default_clearing_time_s,
) -> BusbarWithstand:
    """Short-circuit withstand of a copper busbar (IEC 61439-1 §9.3)."""
    t = duration_s if duration_s > 0 else busbar_default_clearing_time_s
    one_second_ka = (profile.busbar_short_time_density_a_per_mm2 * csa_mm2) / 1000
    icw_ka = one_second_ka / math.sqrt(t)
    n = profile.busbar_peak_factor(fault_ka)
    ipk_ka = n * fault_ka
    adequate = icw_ka + _withstand_tolerance_ka >= fault_ka
    return BusbarWithstand(
        fault_ka=round_to(fault_ka, 2),
        duration_s=round_to(t, 3),
        icw_ka=round_to(icw_ka, 2),
        ipk_ka=round_to(ipk_ka, 2),
        peak_factor=n,
        adequate=adequate,
        margin_ka=round_to(icw_ka - fault_ka, 2),
    )


@dual_kwargs
def size_busbar(
    profile: ElectricalStandardsProfile,
    total_current: Current,
    *,
    min_ampacity_a: Current = Current(0),
    min_csa_mm2: float = 0,
    fault_ka: float = 0,
    clearing_time_s: float = busbar_default_clearing_time_s,
) -> BusbarResult:
    """Smallest standard copper bar whose continuous rating covers the total current.

    Falls back to n parallel top-rung bars when the load exceeds the table.
    FOLD 1: when fault_ka > 0 the bar is also floored at min_csa_for_withstand.
    """
    withstand_csa = (
        min_csa_for_withstand(profile, fault_ka, duration_s=clearing_time_s)
        if fault_ka > 0
        else 0.0
    )
    csa_floor = max(min_csa_mm2, withstand_csa)

    required_a = max(total_current.amperes, min_ampacity_a.amperes)
    ampacity_only_csa = _ampacity_only_csa(profile, required_a, min_csa_mm2)

    def withstand_for(csa: float) -> BusbarWithstand | None:
        return (
            check_busbar_withstand(profile, csa, fault_ka, duration_s=clearing_time_s)
            if fault_ka > 0
            else None
        )

    def reason_for(csa: float) -> BusbarSizingReason:
        return (
            BusbarSizingReason.withstand
            if fault_ka > 0 and csa > ampacity_only_csa + 1e-9
            else BusbarSizingReason.ampacity
        )

    for b in profile.copper_busbar_table:
        if b.ampacity_a.amperes >= required_a and b.csa_mm2 >= csa_floor:
            return BusbarResult(
                width_mm=b.width_mm,
                thickness_mm=b.thickness_mm,
                csa_mm2=b.csa_mm2,
                ampacity_a=b.ampacity_a,
                total_current_a=Current(round_to(total_current.amperes, 1)),
                sizing_reason=reason_for(b.csa_mm2),
                withstand=withstand_for(b.csa_mm2),
            )
    # Beyond the table — Round 74/75: n PARALLEL top-rung bars, derated.
    bar_set = parallel_top_bars_for(profile, required_a, csa_floor)
    top = profile.copper_busbar_table[-1]
    return BusbarResult(
        width_mm=top.width_mm,
        thickness_mm=top.thickness_mm,
        csa_mm2=bar_set.csa_mm2,
        ampacity_a=Current(round_to(bar_set.ampacity_a, 0)),
        total_current_a=Current(round_to(total_current.amperes, 1)),
        sizing_reason=reason_for(bar_set.csa_mm2),
        withstand=withstand_for(bar_set.csa_mm2),
        parallel_bars=bar_set.n,
    )


def parallel_bar_factor(n: int) -> float:
    """Round 75 — current-sharing factor of n PARALLEL identical flat copper bars.

      1 → 1.0 · 2 → 1.7 · 3 → 2.35 · 4 → 2.8 · n ≥ 5 → 0.7·n
    """
    # VERIFY — notAnSniClause: DIN 43671-style ratios; assembly manufacturer confirms.
    if n <= 1:
        return 1.0
    if n == 2:
        return 1.7
    if n == 3:
        return 2.35
    if n == 4:
        return 2.8
    return 0.7 * n


def parallel_top_bars_for(
    profile: ElectricalStandardsProfile, required_a: float, csa_floor: float
) -> BarSet:
    """Round 75 — the ONE past-the-table rule (smallest n ≥ 2 of parallel top-rung bars)."""
    top = profile.copper_busbar_table[-1]
    top_a = top.ampacity_a.amperes
    n = max(2, math.ceil(csa_floor / top.csa_mm2 - 1e-9))
    while top_a * parallel_bar_factor(n) + 1e-9 < required_a:
        n += 1
    return BarSet(n=n, csa_mm2=n * top.csa_mm2, ampacity_a=top_a * parallel_bar_factor(n))


def _bar_for(
    profile: ElectricalStandardsProfile, required_a: float, csa_floor: float
) -> BarSet:
    """The smallest flat bar — a table rung, else an `n × top` parallel set."""
    for b in profile.copper_busbar_table:
        if b.ampacity_a.amperes + 1e-9 >= required_a and b.csa_mm2 + 1e-9 >= csa_floor:
            return BarSet(n=1, csa_mm2=b.csa_mm2, ampacity_a=b.ampacity_a.amperes)
    return parallel_top_bars_for(profile, required_a, csa_floor)


def _ampacity_only_csa(
    profile: ElectricalStandardsProfile, required_a: float, min_csa_mm2: float
) -> float:
    """The cross-section the continuous-current duty ALONE would select."""
    for b in profile.copper_busbar_table:
        if b.ampacity_a.amperes >= required_a and b.csa_mm2 >= min_csa_mm2:
            return b.csa_mm2
    return parallel_top_bars_for(profile, required_a, min_csa_mm2).csa_mm2


@dual_kwargs
def size_neutral_pe_bars(
    phase_csa_mm2: float,
    phase_ampacity: Current,
    *,
    profile: ElectricalStandardsProfile | None = None,
    neutral_oversize_factor: float = 1,
    triplen_fraction: float = 0,
    phase_sizing_current_a: float | None = None,
    phase_parallel_bars: int = 1,
) -> NeutralPeBars:
    """Size the neutral and PE bars from the phase bar.

      - Neutral: full-size (= phase bar), grown for triplen-harmonic current
        (FOLD 2 / Round 44 / Round 75).
      - PE: IEC 60364-5-54 §543 adiabatic rule on the phase section S
        (S | 16 | S/2), floored at 6 mm².
    """
    if phase_csa_mm2 <= 16:
        pe_target = phase_csa_mm2
    elif phase_csa_mm2 <= 35:
        pe_target = 16.0
    else:
        pe_target = phase_csa_mm2 / 2
    pe_top = profile.copper_busbar_table[-1].csa_mm2 if profile is not None else None
    pe_past = profile is not None and (
        phase_parallel_bars > 1 or (pe_top is not None and pe_target > pe_top + 1e-9)
    )
    pe_bar = _bar_for(profile, 0, pe_target) if pe_past else None
    pe = pe_bar.csa_mm2 if pe_bar is not None else pe_target
    pe_n = pe_bar.n if pe_bar is not None else 1

    neutral = phase_csa_mm2
    neutral_n = phase_parallel_bars
    neutral_a = phase_ampacity.amperes
    if (
        profile is not None
        and neutral_oversize_factor > 1
        and phase_csa_mm2 > 0
        and phase_sizing_current_a is not None
        and phase_sizing_current_a > 0
    ):
        need_a = neutral_oversize_factor * phase_sizing_current_a
        if phase_ampacity.amperes + 1e-9 < need_a:
            bar = _bar_for(profile, need_a, phase_csa_mm2)
            neutral = bar.csa_mm2
            neutral_n = bar.n
            neutral_a = bar.ampacity_a
        top = profile.copper_busbar_table[-1]
        return NeutralPeBars(
            neutral_csa_mm2=round_to(neutral, 1),
            neutral_ampacity_a=Current(round_to(neutral_a, 0)),
            pe_csa_mm2=round_to(max(pe, 6), 1),
            neutral_oversize_factor=neutral_oversize_factor,
            triplen_fraction=triplen_fraction,
            oversized=neutral > phase_csa_mm2 + 1e-9,
            neutral_parallel_bars=neutral_n,
            pe_parallel_bars=pe_n,
            set_bar_width_mm=top.width_mm if (neutral_n > 1 or pe_n > 1) else 0,
            set_bar_thickness_mm=top.thickness_mm if (neutral_n > 1 or pe_n > 1) else 0,
        )
    elif profile is not None and neutral_oversize_factor > 1 and phase_csa_mm2 > 0:
        target = phase_csa_mm2 * neutral_oversize_factor
        bar = _bar_for(profile, 0, target)
        neutral = bar.csa_mm2
        neutral_n = bar.n
        neutral_a = bar.ampacity_a
    set_set = profile is not None and (neutral_n > 1 or pe_n > 1)
    return NeutralPeBars(
        neutral_csa_mm2=round_to(neutral, 1),
        neutral_ampacity_a=Current(round_to(neutral_a, 0)),
        pe_csa_mm2=round_to(max(pe, 6), 1),
        neutral_oversize_factor=neutral_oversize_factor if neutral > phase_csa_mm2 else 1,
        triplen_fraction=triplen_fraction if neutral > phase_csa_mm2 else 0,
        oversized=neutral > phase_csa_mm2 + 1e-9,
        neutral_parallel_bars=neutral_n,
        pe_parallel_bars=pe_n,
        set_bar_width_mm=profile.copper_busbar_table[-1].width_mm if set_set else 0,
        set_bar_thickness_mm=profile.copper_busbar_table[-1].thickness_mm if set_set else 0,
    )


def _fmt_mm(v: float) -> str:
    return _dart_fixed(v, 0) if v == float(round(v)) else _dart_fixed(v, 1)


def bar_set_spec(csa_mm2: float, n: int, width_mm: float, thickness_mm: float) -> str:
    """Round 75 — the printed make-up of a bar: `<csa> mm²` or `<n> × (<w>×<t> mm) (<csa> mm²)`."""
    if n > 1 and width_mm > 0 and thickness_mm > 0:
        return (
            f"{n} × ({_fmt_mm(width_mm)}×{_fmt_mm(thickness_mm)} mm) "
            f"({_fmt_mm(csa_mm2)} mm²)"
        )
    return f"{_fmt_mm(csa_mm2)} mm²"


def neutral_bar_spec(b: NeutralPeBars) -> str:
    """The neutral bar's printed make-up (see bar_set_spec)."""
    return bar_set_spec(
        b.neutral_csa_mm2, b.neutral_parallel_bars, b.set_bar_width_mm, b.set_bar_thickness_mm
    )


def pe_bar_spec(b: NeutralPeBars) -> str:
    """The PE bar's printed make-up (see bar_set_spec)."""
    return bar_set_spec(
        b.pe_csa_mm2, b.pe_parallel_bars, b.set_bar_width_mm, b.set_bar_thickness_mm
    )


export_camel_aliases(globals())
