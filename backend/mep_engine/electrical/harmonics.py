"""Harmonics / power-quality estimate for a panel (A8 advanced pass).

Ported from PanelMaker `engine/harmonics.ts` + `standards/harmonics.ts`.
Estimates a panel's harmonic burden from its non-linear (electronically
switched) loads and recommends mitigation:
 - an oversized neutral for single-phase triplen-harmonic content (3rd, 9th…
   add arithmetically in the shared neutral — up to ~√3× phase current at
   100 % single-phase non-linear load); and
 - an input line reactor / harmonic filter for 3-phase 6-pulse drives
   (5th/7th harmonics) when the non-linear share of the panel is large.

This is a DESIGN ESTIMATE, not a measured power-quality survey. The thresholds
are defensible rules of thumb drawn from IEC 60364-5-52 §523.6.3 and
IEC 61000-2-4 / IEEE 519 (THD bands) — none is an SNI/PUIL clause.

Ported verbatim from packages/mechx_engine/lib/electrical/harmonics.dart.
"""
from __future__ import annotations

import math
from typing import Collection

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.profile import _DartStrEnum
from ..standards.puil import ElectricalStandardsProfile
from .load_kind import LoadKind
from .panel_results import ElectricalCircuitResult, ElectricalPanelResult
from .sizing import _dart_round

# ── Thresholds (VERIFY — rules of thumb, NOT an SNI/PUIL clause) ─────────────

# Single-phase non-linear fraction above which triplen harmonics dominate the
# neutral. IEC 60364-5-52 Annex E rule of thumb. VERIFY notAnSniClause.
neutral_oversize_fraction_threshold: float = 0.33
# Three-phase non-linear fraction above which an input line reactor is warranted.
reactor_fraction_threshold: float = 0.35
# Total non-linear fraction above which a harmonic filter is recommended.
filter_fraction_threshold: float = 0.6
# Typical input line-reactor impedance recommended for 6-pulse drives (% Z).
recommended_reactor_pct_z: float = 3.0
# Neutral-current multiplier of phase current at 100 % single-phase non-linear load.
triplen_neutral_peak_factor: float = 1.7320508075688772  # √3


class ThdBand(_DartStrEnum):
    """Qualitative total-harmonic-distortion band derived from the non-linear share."""
    low = "low"
    moderate = "moderate"
    high = "high"

    @property
    def label(self) -> str:
        if self is ThdBand.low:
            return "low"
        if self is ThdBand.moderate:
            return "moderate"
        return "high"


# Non-linear-fraction breakpoints between the qualitative THD bands.
thd_moderate_break: float = 0.2
thd_high_break: float = 0.45


def thd_band_for(non_linear_fraction: float) -> ThdBand:
    """Map a panel's non-linear load fraction (0–1) to a qualitative THD band."""
    if non_linear_fraction >= thd_high_break:
        return ThdBand.high
    if non_linear_fraction >= thd_moderate_break:
        return ThdBand.moderate
    return ThdBand.low


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def neutral_oversize_factor(single_phase_non_linear_fraction: float) -> float:
    """Neutral oversize multiplier (of phase current) for a single-phase non-linear share."""
    f = _clamp01(single_phase_non_linear_fraction)
    if f < neutral_oversize_fraction_threshold:
        return 1
    span = 1 - neutral_oversize_fraction_threshold
    t = (f - neutral_oversize_fraction_threshold) / span if span > 0 else 1.0
    return 1 + t * (triplen_neutral_peak_factor - 1)


@dual_dataclass
class HarmonicsResult:
    """A panel's harmonic burden and the recommended mitigation."""
    non_linear_fraction: float
    single_phase_fraction: float
    three_phase_fraction: float
    neutral_oversize_factor: float
    recommended_neutral_csa_mm2: float
    reactor_recommended: bool
    reactor_pct_z: float
    filter_recommended: bool
    thd_band: ThdBand
    note: str
    verify_items: tuple[str, ...]


def is_non_linear_kind(kind: LoadKind) -> bool:
    """Whether a load draws non-linear (harmonic-rich) current (UPS / welding)."""
    return kind is LoadKind.ups or kind is LoadKind.welding


def _round(v: float, dp: int) -> float:
    f = _pow10(dp)
    return _dart_round(v * f) / f


def _pow10(n: int) -> float:
    f = 1.0
    for _ in range(n):
        f *= 10
    return f


def _upsize_csa(profile: ElectricalStandardsProfile, csa_mm2: float, factor: float) -> float:
    """Smallest standard section ≥ csa·factor (falls back to the original csa)."""
    target = csa_mm2 * factor
    for s in profile.standard_sections_mm2:
        if s >= target:
            return s
    return csa_mm2


def _num(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == math.trunc(vf):
        return str(int(vf))
    return str(vf)


@dual_kwargs
def estimate_harmonics(
    panel: ElectricalPanelResult,
    profile: ElectricalStandardsProfile,
    *,
    non_linear_fraction: float | None = None,
    drive_fed_circuit_ids: Collection[str] = frozenset(),
) -> HarmonicsResult | None:
    """Estimate a panel's harmonic burden from its sized circuits.

    non_linear_fraction pins the share directly (0–1); drive_fed_circuit_ids is
    the ADDITIVE alternative. Returns None when the panel carries no non-linear
    load (nothing to report).
    """
    total_w = 0.0
    non_linear_w = 0.0
    single_phase_non_linear_w = 0.0
    three_phase_non_linear_w = 0.0
    largest_neutral = 0.0

    for c in panel.circuits:
        if c.load_kind is LoadKind.spare:
            continue
        w = c.design_current.amperes  # weight ∝ current
        total_w += w
        if c.grounding.neutral_csa_mm2 > largest_neutral:
            largest_neutral = c.grounding.neutral_csa_mm2
        if is_non_linear_kind(c.load_kind) or c.circuit_id in drive_fed_circuit_ids:
            non_linear_w += w
            if c.three_phase:
                three_phase_non_linear_w += w
            else:
                single_phase_non_linear_w += w

    if non_linear_fraction is not None:
        nl_frac = _clamp01(non_linear_fraction)
        three_phase_panel = panel.incomer.poles >= 3
        tp_frac = nl_frac if three_phase_panel else 0
        sp_frac = 0 if three_phase_panel else nl_frac
    else:
        if non_linear_w <= 0 or total_w <= 0:
            return None
        nl_frac = _round(non_linear_w / total_w, 3)
        sp_frac = _round(single_phase_non_linear_w / total_w, 3)
        tp_frac = _round(three_phase_non_linear_w / total_w, 3)

    n_factor = _round(neutral_oversize_factor(sp_frac), 2)
    neutral_oversize_needed = sp_frac >= neutral_oversize_fraction_threshold
    rec_neutral = (
        _upsize_csa(profile, largest_neutral, n_factor)
        if neutral_oversize_needed and largest_neutral > 0
        else largest_neutral
    )

    reactor_recommended = tp_frac >= reactor_fraction_threshold
    filter_recommended = nl_frac >= filter_fraction_threshold
    band = thd_band_for(nl_frac)

    notes: list[str] = []
    if neutral_oversize_needed:
        neutral_txt = f" — use a {_num(rec_neutral)} mm2 neutral" if rec_neutral > 0 else ""
        notes.append(
            f"Single-phase non-linear load ({_dart_round(sp_frac * 100)}%) raises "
            f"triplen-harmonic neutral current to ~{float(n_factor)}x phase"
            f"{neutral_txt}."
        )
    if reactor_recommended:
        filter_txt = " and a harmonic filter" if filter_recommended else ""
        notes.append(
            f"Three-phase 6-pulse drive share ({_dart_round(tp_frac * 100)}%) injects "
            f"5th/7th harmonics — fit {_num(recommended_reactor_pct_z)}% input line "
            f"reactors{filter_txt}."
        )
    elif filter_recommended:
        notes.append("High non-linear load — a harmonic filter is recommended.")
    if not notes:
        notes.append(
            f"Non-linear load {_dart_round(nl_frac * 100)}% of demand — "
            f"{band.label} distortion expected."
        )

    return HarmonicsResult(
        non_linear_fraction=float(nl_frac),
        single_phase_fraction=float(sp_frac),
        three_phase_fraction=float(tp_frac),
        neutral_oversize_factor=float(n_factor),
        recommended_neutral_csa_mm2=float(rec_neutral),
        reactor_recommended=reactor_recommended,
        reactor_pct_z=recommended_reactor_pct_z,
        filter_recommended=filter_recommended,
        thd_band=band,
        note=" ".join(notes),
        verify_items=(
            "Harmonic thresholds are design rules of thumb (IEC 60364-5-52 Annex E "
            "neutral sizing; IEC 61000-2-4 / IEEE 519 THD bands) — NOT an "
            "SNI/PUIL clause and not a substitute for a measured power-quality "
            "survey.",
        ),
    )


export_camel_aliases(globals())
