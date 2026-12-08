"""Contactor and overload-relay selection, IEC 60947-4-1.

Ported verbatim from packages/mechx_engine/lib/electrical/control/contactor.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from ...standards.profile import _DartStrEnum
from ...units import Current


def _dart_round_int(x: float) -> int:
    return math.floor(x + 0.5) if x >= 0.0 else -math.floor(-x + 0.5)


def _round(x: float, dp: int = 2) -> float:
    f = 10.0 ** dp
    return _dart_round_int(x * f) / f


class StartingDuty(_DartStrEnum):
    """Motor starting duty — drives AC-4 frame derating and overload trip class."""
    normal = "normal"
    heavy = "heavy"
    jogging = "jogging"


class OverloadTripClass(_DartStrEnum):
    """Overload-relay trip class (IEC 60947-4-1)."""
    class10A = "class10A"
    class10 = "class10"
    class20 = "class20"
    class30 = "class30"

    @property
    def label(self) -> str:
        if self is OverloadTripClass.class10A:
            return "10A"
        if self is OverloadTripClass.class10:
            return "10"
        if self is OverloadTripClass.class20:
            return "20"
        return "30"


@dataclass(frozen=True, init=False, slots=True)
class ContactorFrame:
    """A standard contactor frame."""
    ac3_a: float
    kw400: float
    heat_loss_w: float

    def __init__(
        self,
        ac3_a: float | None = None,
        kw400: float | None = None,
        heat_loss_w: float | None = None,
        *,
        ac3A: float | None = None,
        heatLossW: float | None = None,
    ) -> None:
        a = ac3A if ac3A is not None else ac3_a
        hl = heatLossW if heatLossW is not None else heat_loss_w
        if a is None or kw400 is None or hl is None:
            raise TypeError("ContactorFrame requires ac3_a, kw400, heat_loss_w")
        object.__setattr__(self, "ac3_a", float(a))
        object.__setattr__(self, "kw400", float(kw400))
        object.__setattr__(self, "heat_loss_w", float(hl))

    @property
    def ac3A(self) -> float:
        return self.ac3_a

    @property
    def heatLossW(self) -> float:
        return self.heat_loss_w


# VERIFY (secondarySource): IEC 60947-4-1 typical frame ladder.
contactor_ac3_frames: list[ContactorFrame] = [
    ContactorFrame(ac3_a=9, kw400=4, heat_loss_w=2.2),
    ContactorFrame(ac3_a=12, kw400=5.5, heat_loss_w=2.5),
    ContactorFrame(ac3_a=18, kw400=7.5, heat_loss_w=3.0),
    ContactorFrame(ac3_a=25, kw400=11, heat_loss_w=3.5),
    ContactorFrame(ac3_a=32, kw400=15, heat_loss_w=4.0),
    ContactorFrame(ac3_a=40, kw400=18.5, heat_loss_w=4.5),
    ContactorFrame(ac3_a=50, kw400=22, heat_loss_w=6.0),
    ContactorFrame(ac3_a=65, kw400=30, heat_loss_w=7.5),
    ContactorFrame(ac3_a=80, kw400=37, heat_loss_w=8.5),
    ContactorFrame(ac3_a=95, kw400=45, heat_loss_w=9.5),
    ContactorFrame(ac3_a=115, kw400=55, heat_loss_w=11.0),
    ContactorFrame(ac3_a=150, kw400=75, heat_loss_w=14.0),
    ContactorFrame(ac3_a=185, kw400=90, heat_loss_w=16.0),
    ContactorFrame(ac3_a=225, kw400=110, heat_loss_w=18.0),
    ContactorFrame(ac3_a=265, kw400=132, heat_loss_w=22.0),
    ContactorFrame(ac3_a=300, kw400=160, heat_loss_w=26.0),
    ContactorFrame(ac3_a=400, kw400=200, heat_loss_w=32.0),
    ContactorFrame(ac3_a=500, kw400=250, heat_loss_w=40.0),
    ContactorFrame(ac3_a=630, kw400=300, heat_loss_w=48.0),
]
contactorAc3Frames = contactor_ac3_frames

ac4_derate_factor: float = 0.25
ac4DerateFactor: float = ac4_derate_factor

star_delta_winding_factor: float = 0.58
starDeltaWindingFactor: float = star_delta_winding_factor

star_delta_star_factor: float = 1.0 / 3.0
starDeltaStarFactor: float = star_delta_star_factor

overload_setting_factor: float = 1.15
overloadSettingFactor: float = overload_setting_factor


@dataclass(frozen=True, init=False, slots=True)
class ContactorSelection:
    """The result of selecting a contactor frame."""
    frame: ContactorFrame
    ac3_a: float
    kw400: float
    heat_loss_w: float
    target_a: float
    ok: bool

    def __init__(
        self,
        frame: ContactorFrame,
        ac3_a: float | None = None,
        kw400: float | None = None,
        heat_loss_w: float | None = None,
        target_a: float | None = None,
        ok: bool | None = None,
        *,
        ac3A: float | None = None,
        heatLossW: float | None = None,
        targetA: float | None = None,
    ) -> None:
        a = ac3A if ac3A is not None else ac3_a
        hl = heatLossW if heatLossW is not None else heat_loss_w
        ta = targetA if targetA is not None else target_a
        if a is None or kw400 is None or hl is None or ta is None or ok is None:
            raise TypeError("ContactorSelection missing required arguments")
        object.__setattr__(self, "frame", frame)
        object.__setattr__(self, "ac3_a", float(a))
        object.__setattr__(self, "kw400", float(kw400))
        object.__setattr__(self, "heat_loss_w", float(hl))
        object.__setattr__(self, "target_a", float(ta))
        object.__setattr__(self, "ok", bool(ok))

    @property
    def ac3A(self) -> float:
        return self.ac3_a

    @property
    def heatLossW(self) -> float:
        return self.heat_loss_w

    @property
    def targetA(self) -> float:
        return self.target_a


def select_contactor(
    flc: Current,
    *,
    star_delta: bool = False,
    current_factor: float | None = None,
    duty: StartingDuty = StartingDuty.normal,
    starDelta: bool | None = None,
    currentFactor: float | None = None,
) -> ContactorSelection:
    """Select the smallest AC-3 frame covering the (adjusted) motor current."""
    sd = bool(starDelta if starDelta is not None else star_delta)
    cf = currentFactor if currentFactor is not None else current_factor
    winding_factor = float(cf) if cf is not None else (star_delta_winding_factor if sd else 1.0)
    target_a = flc.amperes * winding_factor

    duty_e = StartingDuty(duty)
    required_ac3 = target_a / ac4_derate_factor if duty_e is StartingDuty.jogging else target_a

    for f in contactor_ac3_frames:
        if f.ac3_a >= required_ac3:
            return ContactorSelection(
                frame=f,
                ac3_a=f.ac3_a,
                kw400=f.kw400,
                heat_loss_w=f.heat_loss_w,
                target_a=_round(target_a, 1),
                ok=True,
            )

    largest = contactor_ac3_frames[-1]
    return ContactorSelection(
        frame=largest,
        ac3_a=largest.ac3_a,
        kw400=largest.kw400,
        heat_loss_w=largest.heat_loss_w,
        target_a=_round(target_a, 1),
        ok=False,
    )


selectContactor = select_contactor


def overload_trip_class_for(duty: StartingDuty) -> OverloadTripClass:
    duty_e = StartingDuty(duty)
    if duty_e is StartingDuty.heavy:
        return OverloadTripClass.class20
    if duty_e is StartingDuty.jogging:
        return OverloadTripClass.class30
    return OverloadTripClass.class10


overloadTripClassFor = overload_trip_class_for


@dataclass(frozen=True, init=False, slots=True)
class OverloadSelection:
    """The result of selecting an overload relay."""
    setting_a: Current
    trip_class: OverloadTripClass

    def __init__(
        self,
        setting_a: Current | None = None,
        trip_class: OverloadTripClass | None = None,
        *,
        settingA: Current | None = None,
        tripClass: OverloadTripClass | None = None,
    ) -> None:
        sa = settingA if settingA is not None else setting_a
        tc = tripClass if tripClass is not None else trip_class
        if sa is None or tc is None:
            raise TypeError("OverloadSelection requires setting_a and trip_class")
        object.__setattr__(self, "setting_a", sa)
        object.__setattr__(self, "trip_class", OverloadTripClass(tc))

    @property
    def settingA(self) -> Current:
        return self.setting_a

    @property
    def tripClass(self) -> OverloadTripClass:
        return self.trip_class


def select_overload(
    flc: Current,
    *,
    in_star_leg: bool = False,
    duty: StartingDuty = StartingDuty.normal,
    inStarLeg: bool | None = None,
) -> OverloadSelection:
    isl = bool(inStarLeg if inStarLeg is not None else in_star_leg)
    leg_factor = star_delta_winding_factor if isl else 1.0
    return OverloadSelection(
        setting_a=Current(_round(flc.amperes * leg_factor, 1)),
        trip_class=overload_trip_class_for(duty),
    )


selectOverload = select_overload
