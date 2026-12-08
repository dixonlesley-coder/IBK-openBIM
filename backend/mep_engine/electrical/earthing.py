"""Earthing / protective-conductor + RCD logic.

Ported verbatim from packages/mechx_engine/lib/electrical/earthing.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Callable, Iterator, Sequence

from ..standards.profile import ElectricalStandardsProfile, _DartStrEnum
from ..units import Current, Resistance
from .load_kind import LoadKind


def _num(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == math.trunc(vf):
        return str(int(vf))
    return str(vf)


class EarthingSystem(_DartStrEnum):
    """Installation earthing system (IEC 60364 / PUIL)."""
    tnCs = "tnCs"
    tnS = "tnS"
    tt = "tt"

    @property
    def label(self) -> str:
        if self is EarthingSystem.tnCs:
            return "TN-C-S (PME)"
        if self is EarthingSystem.tnS:
            return "TN-S"
        return "TT"

    @property
    def note(self) -> str:
        if self is EarthingSystem.tnCs:
            return (
                "Combined PEN from the source, split into separate N and PE at the "
                "origin. Common PLN practice."
            )
        if self is EarthingSystem.tnS:
            return "Separate neutral and protective conductors throughout the installation."
        return (
            "Installation earthed via a local electrode; requires RCD protection. "
            "Common for standalone/rural sites."
        )


default_earthing_system: EarthingSystem = EarthingSystem.tnCs
defaultEarthingSystem: EarthingSystem = default_earthing_system


class RcdType(_DartStrEnum):
    """RCD waveform type (IEC 60364-4-41 / IEC 62423 / IEC 61008/61009), AC < A < F < B."""
    ac = "ac"
    a = "a"
    f = "f"
    b = "b"


def rcd_type_rank(t: RcdType) -> int:
    if t is RcdType.ac:
        return 0
    if t is RcdType.a:
        return 1
    if t is RcdType.f:
        return 2
    return 3


rcdTypeRank = rcd_type_rank


def _rcd_type_code(t: RcdType) -> str:
    if t is RcdType.ac:
        return "AC"
    if t is RcdType.a:
        return "A"
    if t is RcdType.f:
        return "F"
    return "B"


@dataclass(frozen=True, slots=True)
class RecommendedRcdType:
    """Named record ({RcdType type, String reason}) returned by recommended_rcd_type."""
    type: RcdType
    reason: str

    def __iter__(self) -> Iterator[RcdType | str]:
        yield self.type
        yield self.reason


def recommended_rcd_type(
    load_kind: LoadKind | None = None,
    *,
    has_vfd: bool = False,
    is_ev_charger: bool = False,
    loadKind: LoadKind | None = None,
    hasVfd: bool | None = None,
    isEvCharger: bool | None = None,
) -> RecommendedRcdType:
    lk = LoadKind(loadKind if loadKind is not None else load_kind)
    vfd = bool(hasVfd if hasVfd is not None else has_vfd)
    ev = bool(isEvCharger if isEvCharger is not None else is_ev_charger)

    if ev or lk is LoadKind.evCharger:
        return RecommendedRcdType(
            type=RcdType.b,
            reason=(
                "EV charging — Type B RCD for smooth DC fault current (IEC 60364-7-722); "
                "Type A + 6 mA DC RDC-DD acceptable."
            ),
        )
    if vfd:
        return RecommendedRcdType(
            type=RcdType.b,
            reason=(
                "Variable-speed drive / 3-phase rectifier — Type B RCD for smooth DC "
                "residual current (IEC 62423)."
            ),
        )
    if lk in (LoadKind.general, LoadKind.socket, LoadKind.ups):
        return RecommendedRcdType(
            type=RcdType.a,
            reason=(
                "Electronic loads present — Type A RCD for pulsating DC residual "
                "current (IEC 60364-4-41 §531.3.3)."
            ),
        )
    if lk in (LoadKind.lighting, LoadKind.heating):
        return RecommendedRcdType(
            type=RcdType.a,
            reason=(
                "Type A RCD — Type AC no longer recommended even for resistive/"
                "lighting circuits (electronic drivers/ballasts)."
            ),
        )
    return RecommendedRcdType(
        type=RcdType.a,
        reason=(
            "Type A RCD — modern minimum (Type AC deprecated for general use; "
            "IEC 60364-4-41 §531.3.3)."
        ),
    )


recommendedRcdType = recommended_rcd_type


@dataclass(frozen=True, init=False, slots=True)
class GroundingResult:
    """PE/neutral cable make-up for a circuit."""
    pe_csa_mm2: float
    neutral_csa_mm2: float
    cores: int
    cable_spec: str
    cable_type: str

    def __init__(
        self,
        pe_csa_mm2: float | None = None,
        neutral_csa_mm2: float | None = None,
        cores: int | None = None,
        cable_spec: str | None = None,
        cable_type: str | None = None,
        *,
        peCsaMm2: float | None = None,
        neutralCsaMm2: float | None = None,
        cableSpec: str | None = None,
        cableType: str | None = None,
    ) -> None:
        pe = peCsaMm2 if peCsaMm2 is not None else pe_csa_mm2
        neu = neutralCsaMm2 if neutralCsaMm2 is not None else neutral_csa_mm2
        cs = cableSpec if cableSpec is not None else cable_spec
        ct = cableType if cableType is not None else cable_type
        if pe is None or neu is None or cores is None or cs is None or ct is None:
            raise TypeError("GroundingResult missing required fields")
        object.__setattr__(self, "pe_csa_mm2", float(pe))
        object.__setattr__(self, "neutral_csa_mm2", float(neu))
        object.__setattr__(self, "cores", int(cores))
        object.__setattr__(self, "cable_spec", str(cs))
        object.__setattr__(self, "cable_type", str(ct))

    @property
    def peCsaMm2(self) -> float:
        return self.pe_csa_mm2

    @property
    def neutralCsaMm2(self) -> float:
        return self.neutral_csa_mm2

    @property
    def cableSpec(self) -> str:
        return self.cable_spec

    @property
    def cableType(self) -> str:
        return self.cable_type


@dataclass(frozen=True, init=False, slots=True)
class RcdSpec:
    """Per-circuit RCD decision."""
    required: bool
    rating_ma: int
    reason: str
    type: RcdType | None
    time_delayed: bool

    def __init__(
        self,
        required: bool,
        rating_ma: int | None = None,
        reason: str = "",
        type: RcdType | None = None,
        time_delayed: bool = False,
        *,
        ratingMa: int | None = None,
        timeDelayed: bool | None = None,
    ) -> None:
        rm = ratingMa if ratingMa is not None else rating_ma
        if rm is None:
            raise TypeError("RcdSpec requires rating_ma / ratingMa")
        td = timeDelayed if timeDelayed is not None else time_delayed
        object.__setattr__(self, "required", bool(required))
        object.__setattr__(self, "rating_ma", int(rm))
        object.__setattr__(self, "reason", str(reason))
        object.__setattr__(self, "type", RcdType(type) if type is not None else None)
        object.__setattr__(self, "time_delayed", bool(td))

    @property
    def ratingMa(self) -> int:
        return self.rating_ma

    @property
    def timeDelayed(self) -> bool:
        return self.time_delayed


@dataclass(frozen=True, init=False, slots=True)
class EarthingResult:
    """Installation-level earthing design."""
    system: EarthingSystem
    label: str
    requires_rcd: bool
    main_earthing_conductor_mm2: float
    main_earthing_per_conductor_mm2: float
    main_earthing_conductor_count: int
    main_bonding_conductor_mm2: float
    electrode_resistance_target: Resistance
    note: str

    def __init__(
        self,
        system: EarthingSystem,
        label: str,
        requires_rcd: bool | None = None,
        main_earthing_conductor_mm2: float | None = None,
        main_earthing_per_conductor_mm2: float | None = None,
        main_earthing_conductor_count: int = 1,
        main_bonding_conductor_mm2: float | None = None,
        electrode_resistance_target: Resistance | None = None,
        note: str = "",
        *,
        requiresRcd: bool | None = None,
        mainEarthingConductorMm2: float | None = None,
        mainEarthingPerConductorMm2: float | None = None,
        mainEarthingConductorCount: int | None = None,
        mainBondingConductorMm2: float | None = None,
        electrodeResistanceTarget: Resistance | None = None,
    ) -> None:
        rr = requiresRcd if requiresRcd is not None else requires_rcd
        mec = mainEarthingConductorMm2 if mainEarthingConductorMm2 is not None else main_earthing_conductor_mm2
        mepc = mainEarthingPerConductorMm2 if mainEarthingPerConductorMm2 is not None else main_earthing_per_conductor_mm2
        mecc = mainEarthingConductorCount if mainEarthingConductorCount is not None else main_earthing_conductor_count
        mbc = mainBondingConductorMm2 if mainBondingConductorMm2 is not None else main_bonding_conductor_mm2
        ert = electrodeResistanceTarget if electrodeResistanceTarget is not None else electrode_resistance_target
        if rr is None or mec is None or mbc is None or ert is None:
            raise TypeError("EarthingResult missing required arguments")
        mec_f = float(mec)
        mepc_f = float(mepc) if mepc is not None else mec_f
        object.__setattr__(self, "system", EarthingSystem(system))
        object.__setattr__(self, "label", str(label))
        object.__setattr__(self, "requires_rcd", bool(rr))
        object.__setattr__(self, "main_earthing_conductor_mm2", mec_f)
        object.__setattr__(self, "main_earthing_per_conductor_mm2", mepc_f)
        object.__setattr__(self, "main_earthing_conductor_count", int(mecc))
        object.__setattr__(self, "main_bonding_conductor_mm2", float(mbc))
        object.__setattr__(self, "electrode_resistance_target", ert)
        object.__setattr__(self, "note", str(note))

    @property
    def requiresRcd(self) -> bool:
        return self.requires_rcd

    @property
    def mainEarthingConductorMm2(self) -> float:
        return self.main_earthing_conductor_mm2

    @property
    def mainEarthingPerConductorMm2(self) -> float:
        return self.main_earthing_per_conductor_mm2

    @property
    def mainEarthingConductorCount(self) -> int:
        return self.main_earthing_conductor_count

    @property
    def mainBondingConductorMm2(self) -> float:
        return self.main_bonding_conductor_mm2

    @property
    def electrodeResistanceTarget(self) -> Resistance:
        return self.electrode_resistance_target

    @property
    def main_earthing_makeup(self) -> str:
        if self.main_earthing_conductor_count > 1:
            return f"{self.main_earthing_conductor_count} x {_num(self.main_earthing_per_conductor_mm2)}"
        return _num(self.main_earthing_conductor_mm2)

    @property
    def mainEarthingMakeup(self) -> str:
        return self.main_earthing_makeup


def grouped_conductor_makeup(
    conductors: Sequence[float],
    fmt: Callable[[float], str] = _num,
    *,
    times: str,
    separator: str,
) -> str:
    """Consecutive equal sections collapse to N<times>size joined by separator."""
    groups: list[tuple[float, int]] = []
    for size in conductors:
        sf = float(size)
        if groups and groups[-1][0] == sf:
            groups[-1] = (sf, groups[-1][1] + 1)
        else:
            groups.append((sf, 1))
    return separator.join(
        f"{n}{times}{fmt(sz)}" if n > 1 else fmt(sz) for sz, n in groups
    )


groupedConductorMakeup = grouped_conductor_makeup


def size_grounding(
    profile: ElectricalStandardsProfile,
    *,
    phase_csa_mm2: float | None = None,
    three_phase: bool | None = None,
    has_neutral: bool = True,
    cable_type: str | None = None,
    reduced_neutral: bool = False,
    runs_per_phase: int = 1,
    phaseCsaMm2: float | None = None,
    threePhase: bool | None = None,
    hasNeutral: bool | None = None,
    cableType: str | None = None,
    reducedNeutral: bool | None = None,
    runsPerPhase: int | None = None,
) -> GroundingResult:
    """Size the PE + neutral conductors and describe the cable make-up."""
    pcsa = phaseCsaMm2 if phaseCsaMm2 is not None else phase_csa_mm2
    tp = threePhase if threePhase is not None else three_phase
    if pcsa is None or tp is None:
        raise TypeError("size_grounding requires phase_csa_mm2 and three_phase")
    hn = bool(hasNeutral if hasNeutral is not None else has_neutral)
    ct = cableType if cableType is not None else cable_type
    rn = bool(reducedNeutral if reducedNeutral is not None else reduced_neutral)
    rpp = int(runsPerPhase if runsPerPhase is not None else runs_per_phase)

    pcsa_f = float(pcsa)
    tp_b = bool(tp)
    pe = profile.pe_conductor_size_mm2(pcsa_f)
    neutral = profile.neutral_conductor_size_mm2(pcsa_f, reduced=rn) if hn else 0.0

    live_cores = 3 if tp_b else 1
    cores = live_cores + (1 if hn else 0) + 1
    eff_type = ct if ct is not None else ("NYY" if tp_b else "NYM")

    conductors: list[float] = [pcsa_f] * live_cores
    if hn:
        conductors.append(neutral)
    conductors.append(pe)

    makeup = grouped_conductor_makeup(conductors, _num, times="×", separator=" + ")
    prefix = f"{rpp}× " if rpp > 1 else ""
    return GroundingResult(
        pe_csa_mm2=pe,
        neutral_csa_mm2=neutral,
        cores=cores,
        cable_spec=f"{prefix}{eff_type} {makeup} mm²",
        cable_type=eff_type,
    )


sizeGrounding = size_grounding


@dataclass(frozen=True, init=False, slots=True)
class TnMainEarthingConductorMakeup:
    """Named record ({double perConductorMm2, int count, double totalMm2})."""
    per_conductor_mm2: float
    count: int
    total_mm2: float

    def __init__(
        self,
        per_conductor_mm2: float | None = None,
        count: int | None = None,
        total_mm2: float | None = None,
        *,
        perConductorMm2: float | None = None,
        totalMm2: float | None = None,
    ) -> None:
        pc = perConductorMm2 if perConductorMm2 is not None else per_conductor_mm2
        tm = totalMm2 if totalMm2 is not None else total_mm2
        if pc is None or count is None or tm is None:
            raise TypeError("TnMainEarthingConductorMakeup missing required fields")
        object.__setattr__(self, "per_conductor_mm2", float(pc))
        object.__setattr__(self, "count", int(count))
        object.__setattr__(self, "total_mm2", float(tm))

    @property
    def perConductorMm2(self) -> float:
        return self.per_conductor_mm2

    @property
    def totalMm2(self) -> float:
        return self.total_mm2

    def __iter__(self) -> Iterator[float | int]:
        yield self.per_conductor_mm2
        yield self.count
        yield self.total_mm2


def tn_main_earthing_conductor(
    profile: ElectricalStandardsProfile,
    supply_pe_mm2: float,
    *,
    runs_per_phase: int = 1,
    runsPerPhase: int | None = None,
) -> TnMainEarthingConductorMakeup:
    rpp = int(runsPerPhase if runsPerPhase is not None else runs_per_phase)
    runs = 1 if rpp < 1 else rpp
    spe = float(supply_pe_mm2)
    total = spe * runs
    target = total if total > 16.0 else 16.0
    ladder = profile.standard_sections_mm2
    for s in ladder:
        if s >= target - 1e-9:
            return TnMainEarthingConductorMakeup(per_conductor_mm2=float(s), count=1, total_mm2=float(s))

    per_target = spe if spe > 16.0 else 16.0
    per = float(ladder[-1])
    for s in ladder:
        if s >= per_target - 1e-9:
            per = float(s)
            break
    count = math.ceil(target / per - 1e-9)
    if count < runs:
        count = runs
    return TnMainEarthingConductorMakeup(per_conductor_mm2=per, count=count, total_mm2=per * count)


tnMainEarthingConductor = tn_main_earthing_conductor


def tn_main_earthing_conductor_mm2(
    profile: ElectricalStandardsProfile,
    supply_pe_mm2: float,
    *,
    runs_per_phase: int = 1,
    runsPerPhase: int | None = None,
) -> float:
    return tn_main_earthing_conductor(
        profile, supply_pe_mm2, runs_per_phase=runs_per_phase, runsPerPhase=runsPerPhase
    ).total_mm2


tnMainEarthingConductorMm2 = tn_main_earthing_conductor_mm2


def compute_earthing(
    profile: ElectricalStandardsProfile,
    *,
    system: EarthingSystem,
    supply_pe_mm2: float | None = None,
    runs_per_phase: int = 1,
    supplyPeMm2: float | None = None,
    runsPerPhase: int | None = None,
) -> EarthingResult:
    spe = supplyPeMm2 if supplyPeMm2 is not None else supply_pe_mm2
    if spe is None:
        raise TypeError("compute_earthing requires supply_pe_mm2 / supplyPeMm2")
    rpp = int(runsPerPhase if runsPerPhase is not None else runs_per_phase)
    sys_e = EarthingSystem(system)
    requires_rcd = sys_e is EarthingSystem.tt
    tn = tn_main_earthing_conductor(profile, float(spe), runs_per_phase=rpp)
    tail = (
        " Earth-fault loop impedance is high, so an RCD provides fault "
        "protection on every final circuit."
        if requires_rcd
        else " Overcurrent devices clear earth faults; RCDs are still required for "
        "socket-outlets and special locations."
    )
    return EarthingResult(
        system=sys_e,
        label=sys_e.label,
        requires_rcd=requires_rcd,
        main_earthing_conductor_mm2=(
            profile.main_earthing_conductor_mm2(float(spe))
            if sys_e is EarthingSystem.tt
            else tn.total_mm2
        ),
        main_earthing_per_conductor_mm2=None if sys_e is EarthingSystem.tt else tn.per_conductor_mm2,
        main_earthing_conductor_count=1 if sys_e is EarthingSystem.tt else tn.count,
        main_bonding_conductor_mm2=profile.main_bonding_conductor_mm2(float(spe)),
        electrode_resistance_target=profile.max_earth_resistance.value,
        note=sys_e.note + tail,
    )


computeEarthing = compute_earthing


def _is_fixed_motor_kind(k: LoadKind) -> bool:
    return k in (LoadKind.motor, LoadKind.pump, LoadKind.hvac)


def tt_final_rcd_ma(
    load_kind: LoadKind,
    *,
    design_current: Current | None = None,
    has_vfd: bool = False,
    designCurrent: Current | None = None,
    hasVfd: bool | None = None,
) -> int:
    dc = designCurrent if designCurrent is not None else design_current
    if dc is None:
        raise TypeError("tt_final_rcd_ma requires design_current / designCurrent")
    vfd = bool(hasVfd if hasVfd is not None else has_vfd)
    lk = LoadKind(load_kind)
    if vfd:
        return 300
    if _is_fixed_motor_kind(lk):
        return 100
    return 30 if dc.amperes <= 63.0 else 100


ttFinalRcdMa = tt_final_rcd_ma

k_tt_touch_voltage_limit_v: float = 50.0
kTtTouchVoltageLimitV: float = k_tt_touch_voltage_limit_v


def tt_rcd_touch_voltage_ok(ra_ohm: float, rating_ma: int) -> bool:
    return float(ra_ohm) * int(rating_ma) / 1000.0 <= k_tt_touch_voltage_limit_v + 1e-9


ttRcdTouchVoltageOk = tt_rcd_touch_voltage_ok


def tt_feeder_rcd_ma(rcd_feeder_levels_below: int) -> int:
    ladder = (300, 1000, 3000, 10000)
    idx = max(0, min(len(ladder) - 1, int(rcd_feeder_levels_below)))
    return ladder[idx]


ttFeederRcdMa = tt_feeder_rcd_ma


def tt_feeder_rcd_selective(rcd_feeder_levels_below: int) -> bool:
    lvl = int(rcd_feeder_levels_below)
    return lvl <= 0 or tt_feeder_rcd_ma(lvl) >= 3 * tt_feeder_rcd_ma(lvl - 1)


ttFeederRcdSelective = tt_feeder_rcd_selective


@dataclass(frozen=True, init=False, slots=True)
class TtFeederRcdBasis:
    """Topology a TT feeder's RCD must respect."""
    downstream_type: RcdType | None
    rcd_feeder_levels_below: int
    life_safety_only: bool
    max_downstream_ma: int

    def __init__(
        self,
        downstream_type: RcdType | None = None,
        rcd_feeder_levels_below: int = 0,
        life_safety_only: bool = False,
        max_downstream_ma: int = 0,
        *,
        downstreamType: RcdType | None = None,
        rcdFeederLevelsBelow: int | None = None,
        lifeSafetyOnly: bool | None = None,
        maxDownstreamMa: int | None = None,
    ) -> None:
        dt = downstreamType if downstreamType is not None else downstream_type
        lvl = rcdFeederLevelsBelow if rcdFeederLevelsBelow is not None else rcd_feeder_levels_below
        lso = lifeSafetyOnly if lifeSafetyOnly is not None else life_safety_only
        mdm = maxDownstreamMa if maxDownstreamMa is not None else max_downstream_ma
        object.__setattr__(self, "downstream_type", RcdType(dt) if dt is not None else None)
        object.__setattr__(self, "rcd_feeder_levels_below", int(lvl))
        object.__setattr__(self, "life_safety_only", bool(lso))
        object.__setattr__(self, "max_downstream_ma", int(mdm))

    @property
    def downstreamType(self) -> RcdType | None:
        return self.downstream_type

    @property
    def rcdFeederLevelsBelow(self) -> int:
        return self.rcd_feeder_levels_below

    @property
    def lifeSafetyOnly(self) -> bool:
        return self.life_safety_only

    @property
    def maxDownstreamMa(self) -> int:
        return self.max_downstream_ma


def tt_feeder_rcd_ma_above(max_downstream_ma: int) -> int:
    ladder = (300, 1000, 3000, 10000)
    md = int(max_downstream_ma)
    for r in ladder:
        if r >= 3 * md:
            return r
    return ladder[-1]


ttFeederRcdMaAbove = tt_feeder_rcd_ma_above


def tt_feeder_rcd_selective_above(rating_ma: int, max_downstream_ma: int) -> bool:
    return int(max_downstream_ma) <= 0 or int(rating_ma) >= 3 * int(max_downstream_ma)


ttFeederRcdSelectiveAbove = tt_feeder_rcd_selective_above


def circuit_rcd(
    *,
    earthing_system: EarthingSystem | None = None,
    load_kind: LoadKind | None = None,
    is_final_circuit: bool | None = None,
    design_current: Current | None = None,
    life_safety: bool = False,
    has_vfd: bool = False,
    tt_feeder: TtFeederRcdBasis | None = None,
    earthingSystem: EarthingSystem | None = None,
    loadKind: LoadKind | None = None,
    isFinalCircuit: bool | None = None,
    designCurrent: Current | None = None,
    lifeSafety: bool | None = None,
    hasVfd: bool | None = None,
    ttFeeder: TtFeederRcdBasis | None = None,
) -> RcdSpec:
    es_raw = earthingSystem if earthingSystem is not None else earthing_system
    lk_raw = loadKind if loadKind is not None else load_kind
    ifc_raw = isFinalCircuit if isFinalCircuit is not None else is_final_circuit
    dc = designCurrent if designCurrent is not None else design_current
    if es_raw is None or lk_raw is None or ifc_raw is None or dc is None:
        raise TypeError("circuit_rcd missing required arguments")
    es = EarthingSystem(es_raw)
    lk = LoadKind(lk_raw)
    ifc = bool(ifc_raw)
    ls = bool(lifeSafety if lifeSafety is not None else life_safety)
    vfd = bool(hasVfd if hasVfd is not None else has_vfd)
    tf = ttFeeder if ttFeeder is not None else tt_feeder

    def _rcd_type() -> RcdType:
        return recommended_rcd_type(lk, has_vfd=vfd, is_ev_charger=(lk is LoadKind.evCharger)).type

    if lk is LoadKind.spare:
        return RcdSpec(required=False, rating_ma=0, reason="")

    if not ls and not ifc and es is EarthingSystem.tt and (tf is not None and tf.life_safety_only):
        return RcdSpec(
            required=False,
            rating_ma=0,
            reason=(
                "Feeder to a life-safety-only board — no tripping RCD (it would "
                "stop the fire pump on an earth fault); fit an RCM (residual-current "
                "monitor, alarm only). // VERIFY"
            ),
        )

    if ls:
        return RcdSpec(
            required=False,
            rating_ma=0,
            reason="Life-safety circuit — RCD deliberately omitted (availability prevails).",
        )

    if es is EarthingSystem.tt and ifc:
        ma = tt_final_rcd_ma(lk, design_current=dc, has_vfd=vfd)
        if vfd:
            reason = (
                "TT system — RCD required for earth-fault protection; 300 mA "
                "Type B for the drive (its EMC-filter and cable leakage trips a "
                "30 mA device; IEC 60364-4-41 411.5 needs only Ra x IΔn <= 50 V). "
                "// VERIFY"
            )
        elif _is_fixed_motor_kind(lk):
            reason = (
                "TT system — RCD required for earth-fault protection; 100 mA "
                "for fixed motor-driven equipment (30 mA is the additional "
                "protection of socket-outlets, IEC 60364-4-41 411.3.3). "
                "// VERIFY"
            )
        else:
            reason = "TT system — RCD required for earth-fault protection."
        return RcdSpec(required=True, rating_ma=ma, reason=reason, type=_rcd_type())

    if es is EarthingSystem.tt:
        own = _rcd_type()
        down = tf.downstream_type if tf is not None else None
        raised = down is not None and rcd_type_rank(down) > rcd_type_rank(own)
        eff_type = down if (raised and down is not None) else own
        levels = tf.rcd_feeder_levels_below if tf is not None else 0
        below = tf.max_downstream_ma if tf is not None else 0
        ma = tt_feeder_rcd_ma_above(below) if below > 0 else tt_feeder_rcd_ma(levels)
        selective = (
            tt_feeder_rcd_selective_above(ma, below)
            if below > 0
            else tt_feeder_rcd_selective(levels)
        )
        below_ma = below if below > 0 else tt_feeder_rcd_ma(levels - 1)
        type_note = (
            f" Type {_rcd_type_code(eff_type)}: a Type {_rcd_type_code(eff_type)} device "
            f"downstream (EV / VFD) — a lower type here would be blinded by its "
            f"smooth DC residual current."
            if raised
            else ""
        )
        if not selective:
            reason = (
                f"TT feeder — time-delayed RCD at {ma} mA: the IΔn ladder is "
                f"exhausted, so ≥ 3 × discrimination above the "
                f"{below_ma} mA RCD below is NOT "
                f"achievable — rely on time-delay grading / an RCM, or flatten "
                f"the distribution tree. // VERIFY"
            )
        elif (below <= 100) if below > 0 else (levels == 0):
            reason = (
                "TT feeder — time-delayed (S-type) RCD for earth-fault "
                "protection, selective above the downstream final RCDs (no "
                "ADS on the TT loop). // VERIFY"
            )
        else:
            reason = (
                f"TT feeder — time-delayed RCD at {ma} mA, ≥ 3 × the "
                f"{below_ma} mA RCD below it "
                f"and set to a LONGER delay than it (IEC 60364-5-53 §535.3 "
                f"discrimination; no ADS on the TT loop). // VERIFY"
            )
        return RcdSpec(
            required=True,
            rating_ma=ma,
            reason=reason + type_note,
            type=eff_type,
            time_delayed=True,
        )

    if lk in (LoadKind.socket, LoadKind.evCharger):
        return RcdSpec(
            required=True,
            rating_ma=30,
            reason="Socket / EV circuit — 30 mA RCD (additional protection).",
            type=_rcd_type(),
        )

    return RcdSpec(required=False, rating_ma=0, reason="")


circuitRcd = circuit_rcd
