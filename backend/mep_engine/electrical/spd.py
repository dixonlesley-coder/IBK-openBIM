"""Surge Protective Device (SPD) selection (A8 advanced pass).

Ported from PanelMaker `engine/spd.ts` + `standards/spd.ts`. Given whether the
device sits at the service origin, the feeder distance from the origin SPD, the
earthing system and the lightning / overhead-line exposure, returns the
recommended SPD class (Type 1 / 1+2 / 2), the Uc / Up / Uw values and the
connection arrangement.

References: IEC 61643-11, IEC 60364-5-534 / -4-44 §443, PUIL 2011 §3.20.

Ported verbatim from packages/mechx_engine/lib/electrical/spd.dart.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import NamedTuple

from ..sizing._types import dual_kwargs, export_camel_aliases
from ..standards.profile import _DartStrEnum

# Beyond this feeder distance from the origin SPD the origin protection no longer
# covers the sub-board (oscillation doubling, IEC 61643-12). VERIFY secondarySource.
secondary_spd_distance_m: float = 10.0
# Maximum continuous operating voltage Uc (L-N), V, 230/400 V TN. VERIFY secondarySource.
uc_tn_v: float = 275.0
# Uc for the N-PE path in a TT "3+1" arrangement. VERIFY secondarySource.
uc_tt_npe_v: float = 335.0
# Comfortable protection-level target Up at the equipment (V). VERIFY secondarySource.
up_target_good_v: float = 1500.0
# Upper acceptable bound on Up at the equipment (V) = cat II Uw. VERIFY secondarySource.
up_target_acceptable_v: float = 2500.0


def _num(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == math.trunc(vf):
        return str(int(vf))
    return str(vf)


class SpdType(_DartStrEnum):
    """SPD test class / type per IEC 61643-11."""
    type1 = "type1"
    type2 = "type2"
    type3 = "type3"
    type1plus2 = "type1plus2"

    @property
    def label(self) -> str:
        if self is SpdType.type1:
            return "Type 1"
        if self is SpdType.type2:
            return "Type 2"
        if self is SpdType.type3:
            return "Type 3"
        return "Type 1+2"


class SpdConnection(_DartStrEnum):
    """SPD connection arrangement (IEC 60364-5-534 §534.2)."""
    commonMode = "commonMode"
    threePlusOne = "threePlusOne"

    @property
    def common_mode(self) -> SpdConnection:  # pragma: no cover - alias helper
        return SpdConnection.commonMode

    @property
    def note(self) -> str:
        if self is SpdConnection.commonMode:
            return (
                "Connect each line (and N where present) to PE via an SPD "
                '(common-mode / "4+0" arrangement).'
            )
        return (
            '"3+1" connection: each line to N via a class-II varistor, and N to PE '
            "via a class-I spark-gap. Holds the higher N-PE temporary "
            "overvoltage off the line modules and stays RCD-compatible."
        )


class SpdProtectionRating(_DartStrEnum):
    """How a device Up rates against the cat II coordination target."""
    good = "good"
    acceptable = "acceptable"
    inadequate = "inadequate"


def rate_pup(up_kv: float) -> SpdProtectionRating:
    """Classify a Up value (kV) against the cat II coordination targets."""
    up_v = up_kv * 1000
    if up_v <= up_target_good_v:
        return SpdProtectionRating.good
    if up_v <= up_target_acceptable_v:
        return SpdProtectionRating.acceptable
    return SpdProtectionRating.inadequate


@dataclass(frozen=True, slots=True)
class _SpdRating:
    """Representative ratings for an SPD type (currents kA, voltages kV / V)."""
    up_kv: float
    iimp_ka: float | None = None
    in_ka: float | None = None
    imax_ka: float | None = None
    uoc_kv: float | None = None


_ratings: dict[SpdType, _SpdRating] = {
    SpdType.type1: _SpdRating(iimp_ka=12.5, up_kv=1.5),
    SpdType.type2: _SpdRating(in_ka=20, imax_ka=40, up_kv=1.2),
    SpdType.type3: _SpdRating(uoc_kv=6, up_kv=1.0),
    SpdType.type1plus2: _SpdRating(iimp_ka=12.5, in_ka=20, imax_ka=40, up_kv=1.5),
}


@dataclass(frozen=True, slots=True)
class SpdRecommendation:
    """SPD recommendation for a location."""
    recommended: bool
    type: SpdType
    location: str
    uc_v: float
    up_kv: float
    up_kv_max: float
    connection: SpdConnection
    protection_rating: SpdProtectionRating
    note: str
    verify_items: tuple[str, ...] = field(default_factory=tuple)
    npe_uc_v: float | None = None
    iimp_ka: float | None = None
    in_ka: float | None = None
    imax_ka: float | None = None
    uoc_kv: float | None = None

    @property
    def ucV(self) -> float:
        return self.uc_v

    @property
    def npeUcV(self) -> float | None:
        return self.npe_uc_v

    @property
    def iimpKa(self) -> float | None:
        return self.iimp_ka

    @property
    def inKa(self) -> float | None:
        return self.in_ka

    @property
    def imaxKa(self) -> float | None:
        return self.imax_ka

    @property
    def uocKv(self) -> float | None:
        return self.uoc_kv

    @property
    def upKv(self) -> float:
        return self.up_kv

    @property
    def upKvMax(self) -> float:
        return self.up_kv_max

    @property
    def protectionRating(self) -> SpdProtectionRating:
        return self.protection_rating

    @property
    def verifyItems(self) -> tuple[str, ...]:
        return self.verify_items


class _UcForEarthing(NamedTuple):
    uc_v: float
    npe_uc_v: float | None
    connection: SpdConnection


def _uc_for_earthing(earthing_system: str) -> _UcForEarthing:
    """Normalise an earthing-system string to the Uc + connection."""
    s = re.sub(r"[^A-Z]", "", str(earthing_system).upper())
    if s == "TT":
        return _UcForEarthing(uc_tn_v, uc_tt_npe_v, SpdConnection.threePlusOne)
    return _UcForEarthing(uc_tn_v, None, SpdConnection.commonMode)


def _connection_text(connection: SpdConnection, npe_uc_v: float | None) -> str:
    base = connection.note
    if connection is SpdConnection.threePlusOne and npe_uc_v is not None:
        return f"{base} N-PE module Uc >= {_num(npe_uc_v)} V."
    return base


@dual_kwargs
def recommend_spd(
    *,
    at_origin: bool,
    feeder_distance_m: float,
    earthing_system: str,
    has_external_lps: bool = False,
    overhead_supply: bool = False,
) -> SpdRecommendation:
    """Recommend an SPD class, rating and connection for a location.

    Deterministic and pure. feeder_distance_m is the feeder length from the
    NEAREST UPSTREAM SPD (Round 24), only consulted for sub-distribution boards.
    """
    direct_strike_risk = has_external_lps or overhead_supply
    uc = _uc_for_earthing(earthing_system)

    if at_origin:
        type_ = SpdType.type1plus2 if direct_strike_risk else SpdType.type2
        location = "Origin (main distribution board / service entrance)"
        recommended = True
    else:
        type_ = SpdType.type2
        location = "Sub-distribution board (coordinated downstream of the origin SPD)"
        recommended = feeder_distance_m > secondary_spd_distance_m

    rating = _ratings[type_]
    protection_rating = rate_pup(rating.up_kv)
    up_kv_max = (
        up_target_good_v if protection_rating is SpdProtectionRating.good else up_target_acceptable_v
    ) / 1000

    conn_text = _connection_text(uc.connection, uc.npe_uc_v)
    if at_origin:
        if direct_strike_risk:
            cause = (
                "the building has an external Lightning Protection System"
                if has_external_lps
                else "the supply is via an overhead line (direct-strike exposure)"
            )
            note = (
                f"Type 1 (combined Type 1+2) at the origin because {cause}; it "
                "conducts the partial-lightning impulse current (Iimp, 10/350 us) and "
                "also provides the main-board Type 2 protection. "
                f"{conn_text}"
            )
        else:
            note = (
                "Type 2 at the main distribution board (no external LPS or "
                "overhead-line exposure). Standard origin overvoltage protection "
                "against switching and indirect lightning surges. "
                f"{conn_text}"
            )
    elif recommended:
        note = (
            f"Sub-board is {_num(feeder_distance_m)} m (> {secondary_spd_distance_m} m) "
            "from the nearest upstream SPD - fit a coordinated Type 2 here; add a Type 3 "
            "stage before sensitive equipment on long final circuits. "
            f"{conn_text}"
        )
    else:
        note = (
            f"Sub-board within {secondary_spd_distance_m} m of the nearest upstream "
            "SPD - that device still covers it; a local Type 2 is optional. "
            f"{conn_text}"
        )

    return SpdRecommendation(
        recommended=recommended,
        type=type_,
        location=location,
        uc_v=uc.uc_v,
        npe_uc_v=uc.npe_uc_v,
        iimp_ka=rating.iimp_ka,
        in_ka=rating.in_ka,
        imax_ka=rating.imax_ka,
        uoc_kv=rating.uoc_kv,
        up_kv=rating.up_kv,
        up_kv_max=up_kv_max,
        connection=uc.connection,
        protection_rating=protection_rating,
        note=note,
        verify_items=(
            "SPD selection follows the IEC family (IEC 61643-11, IEC 60364-5-534 / "
            "-4-44 §443) referenced by PUIL 2011 §3.20 - secondarySource, pending "
            "the official clause. Ratings (Iimp/In/Imax/Uc/Up) are representative "
            "catalogue defaults; confirm against the chosen device datasheet.",
        ),
    )


export_camel_aliases(globals())
