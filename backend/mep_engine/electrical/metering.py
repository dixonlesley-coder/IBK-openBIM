"""Revenue / sub-metering selection (A8 advanced pass).

Ported verbatim from packages/mechx_engine/lib/electrical/metering.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

from ..standards.profile import _DartStrEnum
from ..units import Current


def _dart_round_int(x: float) -> int:
    return math.floor(x + 0.5) if x >= 0.0 else -math.floor(-x + 0.5)


def _round(v: float, dp: int) -> float:
    f = 10.0 ** dp
    return _dart_round_int(v * f) / f


def _num(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == math.trunc(vf):
        return str(int(vf))
    return str(vf)


# VERIFY notAnSniClause (PLN practice).
direct_meter_max_a: float = 100.0
directMeterMaxA: float = direct_meter_max_a

# VERIFY notAnSniClause (standard CT ladder, secondary 5 A).
ct_primary_a: list[float] = [
    50.0, 75.0, 100.0, 150.0, 200.0, 250.0, 300.0, 400.0,
    500.0, 600.0, 800.0, 1000.0, 1250.0, 1600.0, 2000.0, 2500.0,
]
ctPrimaryA = ct_primary_a

# VERIFY notAnSniClause.
metering_ct_class: str = "0.5S"
meteringCtClass: str = metering_ct_class


class MeteringKind(_DartStrEnum):
    """Metering type."""
    direct = "direct"
    ct = "ct"

    @property
    def label(self) -> str:
        return "direct" if self is MeteringKind.direct else "ct"


@dataclass(frozen=True, init=False, slots=True)
class MeteringSpec:
    """A board's metering specification."""
    metering: MeteringKind
    demand_current: Current
    ct_primary_a: float | None
    ct_ratio: str | None
    ct_class: str | None
    ladder_exceeded: bool
    note: str
    verify_items: list[str]

    def __init__(
        self,
        metering: MeteringKind,
        demand_current: Current | None = None,
        ct_primary_a: float | None = None,
        ct_ratio: str | None = None,
        ct_class: str | None = None,
        ladder_exceeded: bool = False,
        note: str = "",
        verify_items: Sequence[str] | None = None,
        *,
        demandCurrent: Current | None = None,
        ctPrimaryA: float | None = None,
        ctRatio: str | None = None,
        ctClass: str | None = None,
        ladderExceeded: bool | None = None,
        verifyItems: Sequence[str] | None = None,
    ) -> None:
        dc = demandCurrent if demandCurrent is not None else demand_current
        if dc is None:
            raise TypeError("MeteringSpec requires demand_current")
        cpa = ctPrimaryA if ctPrimaryA is not None else ct_primary_a
        cr = ctRatio if ctRatio is not None else ct_ratio
        cc = ctClass if ctClass is not None else ct_class
        le = ladderExceeded if ladderExceeded is not None else ladder_exceeded
        vi = verifyItems if verifyItems is not None else (verify_items if verify_items is not None else ())
        object.__setattr__(self, "metering", MeteringKind(metering))
        object.__setattr__(self, "demand_current", dc)
        object.__setattr__(self, "ct_primary_a", float(cpa) if cpa is not None else None)
        object.__setattr__(self, "ct_ratio", str(cr) if cr is not None else None)
        object.__setattr__(self, "ct_class", str(cc) if cc is not None else None)
        object.__setattr__(self, "ladder_exceeded", bool(le))
        object.__setattr__(self, "note", str(note))
        object.__setattr__(self, "verify_items", [str(v) for v in vi])

    @property
    def demandCurrent(self) -> Current:
        return self.demand_current

    @property
    def ctPrimaryA(self) -> float | None:
        return self.ct_primary_a

    @property
    def ctRatio(self) -> str | None:
        return self.ct_ratio

    @property
    def ctClass(self) -> str | None:
        return self.ct_class

    @property
    def ladderExceeded(self) -> bool:
        return self.ladder_exceeded

    @property
    def verifyItems(self) -> list[str]:
        return self.verify_items


_VERIFY_ITEMS: tuple[str, ...] = (
    "Metering selection (100 A direct limit, CT primary ladder, 0.5S revenue "
    "class) is Indonesian utility (PLN) practice - NOT a verbatim SNI/PUIL "
    "clause. Confirm the metering scheme with the supply authority.",
)


def meter_for(demand: Current) -> MeteringSpec:
    """Select metering for a board from its demand current."""
    a = demand.amperes
    if a <= direct_meter_max_a:
        return MeteringSpec(
            metering=MeteringKind.direct,
            demand_current=demand,
            note=(
                f"Direct (whole-current) kWh metering at "
                f"{_num(_round(a, 1))} A (<= {_num(direct_meter_max_a)} A)."
            ),
            verify_items=_VERIFY_ITEMS,
        )

    primary = ct_primary_a[-1]
    for p in ct_primary_a:
        if p >= a:
            primary = p
            break
    ratio = f"{_num(primary)}/5"
    exceeded = a > ct_primary_a[-1]
    extra = (
        f" CT ladder exceeded: the demand is above the largest "
        f"standard {_num(ct_primary_a[-1])} A primary — specify a "
        "special-ratio CT."
        if exceeded
        else ""
    )
    return MeteringSpec(
        metering=MeteringKind.ct,
        demand_current=demand,
        ct_primary_a=primary,
        ct_ratio=ratio,
        ct_class=metering_ct_class,
        ladder_exceeded=exceeded,
        note=(
            f"CT-operated kWh metering, {ratio} class {metering_ct_class} "
            f"(demand current {_num(_round(a, 1))} A).{extra}"
        ),
        verify_items=_VERIFY_ITEMS,
    )


meterFor = meter_for
