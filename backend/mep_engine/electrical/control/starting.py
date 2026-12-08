"""Motor starting analysis by starting method: starting current (x FLC) and starting torque (% FLT).

Ported verbatim from packages/mechx_engine/lib/electrical/control/starting.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from ...standards.profile import _DartStrEnum
from ...units import Current
from .contactor import StartingDuty


def _dart_round_int(x: float) -> int:
    return math.floor(x + 0.5) if x >= 0.0 else -math.floor(-x + 0.5)


def _round(x: float, dp: int = 2) -> float:
    f = 10.0 ** dp
    return _dart_round_int(x * f) / f


def _num(x: float) -> str:
    xf = float(x)
    if math.isfinite(xf) and xf == math.trunc(xf):
        return str(int(xf))
    return str(xf)


class StarterType(_DartStrEnum):
    """The kinds of motor starter / transfer scheme the engine can assemble."""
    dol = "dol"
    starDelta = "starDelta"
    reversing = "reversing"
    softStarter = "softStarter"
    vfd = "vfd"
    ats = "ats"
    pump = "pump"


@dataclass(frozen=True, init=False, slots=True)
class StartingProfile:
    """Typical starting characteristics for a starting method."""
    start_multiple: float
    start_torque_pct: float
    label: str

    def __init__(
        self,
        start_multiple: float | None = None,
        start_torque_pct: float | None = None,
        label: str | None = None,
        *,
        startMultiple: float | None = None,
        startTorquePct: float | None = None,
    ) -> None:
        sm = startMultiple if startMultiple is not None else start_multiple
        st = startTorquePct if startTorquePct is not None else start_torque_pct
        if sm is None or st is None or label is None:
            raise TypeError("StartingProfile requires start_multiple, start_torque_pct, label")
        object.__setattr__(self, "start_multiple", float(sm))
        object.__setattr__(self, "start_torque_pct", float(st))
        object.__setattr__(self, "label", str(label))

    @property
    def startMultiple(self) -> float:
        return self.start_multiple

    @property
    def startTorquePct(self) -> float:
        return self.start_torque_pct


starting_profiles: dict[StarterType, StartingProfile] = {
    StarterType.dol: StartingProfile(start_multiple=6.5, start_torque_pct=100.0, label="Direct-on-line"),
    StarterType.starDelta: StartingProfile(start_multiple=2.2, start_torque_pct=33.0, label="Star-delta"),
    StarterType.reversing: StartingProfile(start_multiple=6.5, start_torque_pct=100.0, label="Reversing (DOL)"),
    StarterType.softStarter: StartingProfile(start_multiple=3.0, start_torque_pct=40.0, label="Soft starter"),
    StarterType.vfd: StartingProfile(start_multiple=1.5, start_torque_pct=100.0, label="VFD / VSD"),
    StarterType.ats: StartingProfile(start_multiple=1.0, start_torque_pct=0.0, label="ATS (no motor)"),
    StarterType.pump: StartingProfile(start_multiple=6.5, start_torque_pct=100.0, label="Pump (DOL)"),
}
startingProfiles = starting_profiles


@dataclass(frozen=True, init=False, slots=True)
class StartingAnalysisResult:
    """The result of a motor starting analysis for the chosen method."""
    method: str
    start_current_a: Current
    start_current_multiple: float
    start_torque_pct: float
    note: str

    def __init__(
        self,
        method: str,
        start_current_a: Current | None = None,
        start_current_multiple: float | None = None,
        start_torque_pct: float | None = None,
        note: str = "",
        *,
        startCurrentA: Current | None = None,
        startCurrentMultiple: float | None = None,
        startTorquePct: float | None = None,
    ) -> None:
        sca = startCurrentA if startCurrentA is not None else start_current_a
        scm = startCurrentMultiple if startCurrentMultiple is not None else start_current_multiple
        stp = startTorquePct if startTorquePct is not None else start_torque_pct
        if sca is None or scm is None or stp is None:
            raise TypeError("StartingAnalysisResult missing required fields")
        object.__setattr__(self, "method", str(method))
        object.__setattr__(self, "start_current_a", sca)
        object.__setattr__(self, "start_current_multiple", float(scm))
        object.__setattr__(self, "start_torque_pct", float(stp))
        object.__setattr__(self, "note", str(note))

    @property
    def startCurrentA(self) -> Current:
        return self.start_current_a

    @property
    def startCurrentMultiple(self) -> float:
        return self.start_current_multiple

    @property
    def startTorquePct(self) -> float:
        return self.start_torque_pct


def starting_analysis(
    flc: Current,
    starter: StarterType,
    *,
    variable_torque: bool = False,
    duty: StartingDuty = StartingDuty.normal,
    variableTorque: bool | None = None,
) -> StartingAnalysisResult:
    """Starting current/torque for a motor under starter, and a note on the trade-off."""
    vt = bool(variableTorque if variableTorque is not None else variable_torque)
    st = StarterType(starter)
    _ = StartingDuty(duty)
    p = starting_profiles.get(st, starting_profiles[StarterType.dol])
    start_current_a = _round(flc.amperes * p.start_multiple, 0)

    # Note: in Dart VM, double string interpolation prints `3.0` / `32.0` (`double.toString()`).
    # Let's check Dart VM vs JS: in Dart VM `(3.0).toString() == "3.0"`!
    note = (
        f"{p.label}: starting current ~{p.start_multiple}x FLC ({start_current_a} A), "
        f"~{p.start_torque_pct}% starting torque."
    )
    if st is StarterType.vfd:
        note += (
            " Variable-torque load — large energy saving at part speed (cube law)."
            if vt
            else " Full torque from standstill with minimal inrush."
        )
    elif st is StarterType.softStarter:
        note += (
            " Smooth voltage ramp (adjustable ~2-4x FLC) reduces mechanical "
            "and electrical stress."
        )
    elif st is StarterType.starDelta:
        note += (
            " Inrush cut to ~1/3 of DOL, but only ~1/3 starting torque — "
            "not for high-inertia loads."
        )

    return StartingAnalysisResult(
        method=p.label,
        start_current_a=Current(start_current_a),
        start_current_multiple=p.start_multiple,
        start_torque_pct=p.start_torque_pct,
        note=note,
    )


startingAnalysis = starting_analysis
