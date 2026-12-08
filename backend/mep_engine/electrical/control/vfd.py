"""VFD / VSD selection.

Ported verbatim from packages/mechx_engine/lib/electrical/control/vfd.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from ...units import Current


def _dart_round_int(x: float) -> int:
    return math.floor(x + 0.5) if x >= 0.0 else -math.floor(-x + 0.5)


def _round(x: float, dp: int = 2) -> float:
    f = 10.0 ** dp
    return _dart_round_int(x * f) / f


@dataclass(frozen=True, init=False, slots=True)
class VfdRating:
    """One standard 400 V drive rating."""
    kw: float
    output_a: float

    def __init__(
        self,
        kw: float,
        output_a: float | None = None,
        *,
        outputA: float | None = None,
    ) -> None:
        oa = outputA if outputA is not None else output_a
        if oa is None:
            raise TypeError("VfdRating requires kw and output_a")
        object.__setattr__(self, "kw", float(kw))
        object.__setattr__(self, "output_a", float(oa))

    @property
    def outputA(self) -> float:
        return self.output_a


# VERIFY (secondarySource): typical 400 V drive output-current ladder.
vfd_ratings_400v: list[VfdRating] = [
    VfdRating(0.37, 1.5),
    VfdRating(0.75, 2.5),
    VfdRating(1.5, 4.0),
    VfdRating(2.2, 6.0),
    VfdRating(3.7, 9.0),
    VfdRating(5.5, 13.0),
    VfdRating(7.5, 17.0),
    VfdRating(11.0, 25.0),
    VfdRating(15.0, 32.0),
    VfdRating(18.5, 40.0),
    VfdRating(22.0, 48.0),
    VfdRating(30.0, 65.0),
    VfdRating(37.0, 80.0),
    VfdRating(45.0, 96.0),
    VfdRating(55.0, 115.0),
    VfdRating(75.0, 155.0),
    VfdRating(90.0, 180.0),
    VfdRating(110.0, 225.0),
    VfdRating(132.0, 260.0),
    VfdRating(160.0, 302.0),
    VfdRating(200.0, 370.0),
    VfdRating(250.0, 477.0),
]
vfdRatings400v = vfd_ratings_400v

vfd_current_margin: float = 1.1
vfdCurrentMargin: float = vfd_current_margin

vfd_efficiency: float = 0.96
vfdEfficiency: float = vfd_efficiency


def vfd_heat_loss_w(rated_kw: float) -> float:
    return float(rated_kw) * 1000.0 * (1.0 - vfd_efficiency)


vfdHeatLossW = vfd_heat_loss_w


@dataclass(frozen=True, init=False, slots=True)
class VfdSelection:
    """The result of selecting a VFD."""
    rated_kw: float
    output_a: Current
    heat_loss_w: float
    required_a: Current
    ok: bool

    def __init__(
        self,
        rated_kw: float | None = None,
        output_a: Current | None = None,
        heat_loss_w: float | None = None,
        required_a: Current | None = None,
        ok: bool | None = None,
        *,
        ratedKw: float | None = None,
        outputA: Current | None = None,
        heatLossW: float | None = None,
        requiredA: Current | None = None,
    ) -> None:
        rk = ratedKw if ratedKw is not None else rated_kw
        oa = outputA if outputA is not None else output_a
        hl = heatLossW if heatLossW is not None else heat_loss_w
        ra = requiredA if requiredA is not None else required_a
        if rk is None or oa is None or hl is None or ra is None or ok is None:
            raise TypeError("VfdSelection missing required arguments")
        object.__setattr__(self, "rated_kw", float(rk))
        object.__setattr__(self, "output_a", oa)
        object.__setattr__(self, "heat_loss_w", float(hl))
        object.__setattr__(self, "required_a", ra)
        object.__setattr__(self, "ok", bool(ok))

    @property
    def ratedKw(self) -> float:
        return self.rated_kw

    @property
    def outputA(self) -> Current:
        return self.output_a

    @property
    def heatLossW(self) -> float:
        return self.heat_loss_w

    @property
    def requiredA(self) -> Current:
        return self.required_a


def select_vfd(
    flc: Current,
    *,
    constant_torque: bool = False,
    constantTorque: bool | None = None,
) -> VfdSelection:
    """Select a VFD by rated output current (>= motor FLC * margin)."""
    ct = bool(constantTorque if constantTorque is not None else constant_torque)
    required_a = flc.amperes * vfd_current_margin
    idx = -1
    for i, v in enumerate(vfd_ratings_400v):
        if v.output_a >= required_a:
            idx = i
            break
    if idx == -1:
        idx = len(vfd_ratings_400v) - 1
    elif ct and idx < len(vfd_ratings_400v) - 1:
        idx += 1
    chosen = vfd_ratings_400v[idx]
    return VfdSelection(
        rated_kw=chosen.kw,
        output_a=Current(chosen.output_a),
        heat_loss_w=_round(vfd_heat_loss_w(chosen.kw), 0),
        required_a=Current(_round(required_a, 1)),
        ok=chosen.output_a >= required_a,
    )


selectVfd = select_vfd
