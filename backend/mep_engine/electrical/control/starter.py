"""Motor-starter templates and the control-assembly assembler (IEC 60947-4-1).

Ported verbatim from packages/mechx_engine/lib/electrical/control/starter.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

from ...standards.profile import _DartStrEnum
from ...units import Current, Voltage
from .contactor import (
    StartingDuty,
    select_contactor,
    select_overload,
    star_delta_star_factor,
)
from .control_gear import coil_burden_for_frame, size_control_transformer
from .motor_flc import (
    k_motor_flc_table_top_kw,
    motor_flc,
    motor_flc_1ph,
    motor_flc_above_table,
)
from .starting import (
    StarterType,
    StartingAnalysisResult,
    starting_analysis,
)
from .vfd import select_vfd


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


class DeviceCategory(_DartStrEnum):
    """Functional category of a control device (drives default widths / icons)."""
    contactor = "contactor"
    overloadRelay = "overloadRelay"
    vfd = "vfd"
    softStarter = "softStarter"
    breaker = "breaker"
    controlTransformer = "controlTransformer"
    timerRelay = "timerRelay"
    controlRelay = "controlRelay"
    pilotDevice = "pilotDevice"
    indicatorLamp = "indicatorLamp"
    phaseProtectionRelay = "phaseProtectionRelay"
    levelRelay = "levelRelay"
    electrodeAssembly = "electrodeAssembly"
    floatSwitch = "floatSwitch"
    pressureTransmitter = "pressureTransmitter"
    alternatorRelay = "alternatorRelay"
    levelSensor = "levelSensor"


class InterlockKind(_DartStrEnum):
    """Interlock physical realisation."""
    mechanical = "mechanical"
    electrical = "electrical"
    keyCastell = "keyCastell"


class InterlockRelation(_DartStrEnum):
    """Interlock logical relation between two devices."""
    mutualExclusion = "mutualExclusion"
    sequence = "sequence"
    permissive = "permissive"


class SizingRule(_DartStrEnum):
    """How a device slot in a starter template is sized."""
    ac3FullFlc = "ac3FullFlc"
    ac3StarWinding = "ac3StarWinding"
    ac3DeltaWinding = "ac3DeltaWinding"
    overloadFlc = "overloadFlc"
    overloadStarFlc = "overloadStarFlc"
    vfdOutput = "vfdOutput"
    pilot = "pilot"


@dataclass(frozen=True, slots=True)
class DeviceSlot:
    """Declarative description of one piece of gear a template instantiates."""
    role: str
    category: DeviceCategory
    sizing: SizingRule
    qty: int = 1


@dataclass(frozen=True, init=False, slots=True)
class InterlockSpec:
    """Declarative interlock requirement between two device roles in a template."""
    kind: InterlockKind
    role_a: str
    role_b: str
    relation: InterlockRelation
    note: str | None

    def __init__(
        self,
        kind: InterlockKind,
        role_a: str | None = None,
        role_b: str | None = None,
        relation: InterlockRelation | None = None,
        note: str | None = None,
        *,
        roleA: str | None = None,
        roleB: str | None = None,
    ) -> None:
        ra = roleA if roleA is not None else role_a
        rb = roleB if roleB is not None else role_b
        if ra is None or rb is None or relation is None:
            raise TypeError("InterlockSpec requires kind, role_a, role_b, relation")
        object.__setattr__(self, "kind", InterlockKind(kind))
        object.__setattr__(self, "role_a", str(ra))
        object.__setattr__(self, "role_b", str(rb))
        object.__setattr__(self, "relation", InterlockRelation(relation))
        object.__setattr__(self, "note", note)

    @property
    def roleA(self) -> str:
        return self.role_a

    @property
    def roleB(self) -> str:
        return self.role_b


@dataclass(frozen=True, init=False, slots=True)
class StarterTemplate:
    """A data-driven starter template definition."""
    type: StarterType
    label: str
    device_slots: list[DeviceSlot]
    interlocks: list[InterlockSpec]
    control_transformer_required: bool
    suited_kw_range: list[float] | None

    def __init__(
        self,
        type: StarterType,
        label: str,
        device_slots: Sequence[DeviceSlot] | None = None,
        interlocks: Sequence[InterlockSpec] = (),
        control_transformer_required: bool | None = None,
        suited_kw_range: Sequence[float] | None = None,
        *,
        deviceSlots: Sequence[DeviceSlot] | None = None,
        controlTransformerRequired: bool | None = None,
        suitedKwRange: Sequence[float] | None = None,
    ) -> None:
        ds = deviceSlots if deviceSlots is not None else device_slots
        ctr = (
            controlTransformerRequired
            if controlTransformerRequired is not None
            else control_transformer_required
        )
        skr = suitedKwRange if suitedKwRange is not None else suited_kw_range
        if ds is None or ctr is None:
            raise TypeError("StarterTemplate missing required arguments")
        object.__setattr__(self, "type", StarterType(type))
        object.__setattr__(self, "label", str(label))
        object.__setattr__(self, "device_slots", list(ds))
        object.__setattr__(self, "interlocks", list(interlocks))
        object.__setattr__(self, "control_transformer_required", bool(ctr))
        object.__setattr__(
            self,
            "suited_kw_range",
            [float(x) for x in skr] if skr is not None else None,
        )

    @property
    def deviceSlots(self) -> list[DeviceSlot]:
        return self.device_slots

    @property
    def controlTransformerRequired(self) -> bool:
        return self.control_transformer_required

    @property
    def suitedKwRange(self) -> list[float] | None:
        return self.suited_kw_range


starter_templates: dict[StarterType, StarterTemplate] = {
    StarterType.dol: StarterTemplate(
        type=StarterType.dol,
        label="Direct-On-Line",
        suited_kw_range=[0.37, 5.5],
        control_transformer_required=False,
        device_slots=[
            DeviceSlot(role="main-contactor", category=DeviceCategory.contactor, sizing=SizingRule.ac3FullFlc),
            DeviceSlot(role="overload", category=DeviceCategory.overloadRelay, sizing=SizingRule.overloadFlc),
            DeviceSlot(role="start-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="stop-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="run-lamp", category=DeviceCategory.indicatorLamp, sizing=SizingRule.pilot),
        ],
        interlocks=[],
    ),
    StarterType.starDelta: StarterTemplate(
        type=StarterType.starDelta,
        label="Star-Delta (Y-D)",
        suited_kw_range=[7.5, 55.0],
        control_transformer_required=True,
        device_slots=[
            DeviceSlot(role="main-contactor", category=DeviceCategory.contactor, sizing=SizingRule.ac3DeltaWinding),
            DeviceSlot(role="delta-contactor", category=DeviceCategory.contactor, sizing=SizingRule.ac3DeltaWinding),
            DeviceSlot(role="star-contactor", category=DeviceCategory.contactor, sizing=SizingRule.ac3StarWinding),
            DeviceSlot(role="overload", category=DeviceCategory.overloadRelay, sizing=SizingRule.overloadStarFlc),
            DeviceSlot(role="star-delta-timer", category=DeviceCategory.timerRelay, sizing=SizingRule.pilot),
            DeviceSlot(role="start-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="stop-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="run-lamp", category=DeviceCategory.indicatorLamp, sizing=SizingRule.pilot),
        ],
        interlocks=[
            InterlockSpec(
                kind=InterlockKind.mechanical,
                role_a="star-contactor",
                role_b="delta-contactor",
                relation=InterlockRelation.mutualExclusion,
                note="Star and delta must never close together (phase-to-phase short).",
            ),
            InterlockSpec(
                kind=InterlockKind.electrical,
                role_a="star-contactor",
                role_b="delta-contactor",
                relation=InterlockRelation.mutualExclusion,
                note="Cross-wired NC auxiliaries as redundant interlock.",
            ),
        ],
    ),
    StarterType.reversing: StarterTemplate(
        type=StarterType.reversing,
        label="Reversing (Fwd/Rev)",
        suited_kw_range=[0.37, 30.0],
        control_transformer_required=False,
        device_slots=[
            DeviceSlot(role="forward-contactor", category=DeviceCategory.contactor, sizing=SizingRule.ac3FullFlc),
            DeviceSlot(role="reverse-contactor", category=DeviceCategory.contactor, sizing=SizingRule.ac3FullFlc),
            DeviceSlot(role="overload", category=DeviceCategory.overloadRelay, sizing=SizingRule.overloadFlc),
            DeviceSlot(role="fwd-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="rev-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="stop-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
        ],
        interlocks=[
            InterlockSpec(
                kind=InterlockKind.mechanical,
                role_a="forward-contactor",
                role_b="reverse-contactor",
                relation=InterlockRelation.mutualExclusion,
                note="Forward and reverse must never close together.",
            ),
            InterlockSpec(
                kind=InterlockKind.electrical,
                role_a="forward-contactor",
                role_b="reverse-contactor",
                relation=InterlockRelation.mutualExclusion,
            ),
        ],
    ),
    StarterType.softStarter: StarterTemplate(
        type=StarterType.softStarter,
        label="Soft Starter",
        suited_kw_range=[5.5, 250.0],
        control_transformer_required=False,
        device_slots=[
            DeviceSlot(role="soft-starter", category=DeviceCategory.softStarter, sizing=SizingRule.vfdOutput),
            DeviceSlot(role="bypass-contactor", category=DeviceCategory.contactor, sizing=SizingRule.ac3FullFlc),
            DeviceSlot(role="overload", category=DeviceCategory.overloadRelay, sizing=SizingRule.overloadFlc),
            DeviceSlot(role="start-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="stop-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
        ],
        interlocks=[],
    ),
    StarterType.vfd: StarterTemplate(
        type=StarterType.vfd,
        label="Variable Frequency Drive",
        suited_kw_range=[0.37, 250.0],
        control_transformer_required=False,
        device_slots=[
            DeviceSlot(role="drive", category=DeviceCategory.vfd, sizing=SizingRule.vfdOutput),
            DeviceSlot(role="input-mccb", category=DeviceCategory.breaker, sizing=SizingRule.ac3FullFlc),
            DeviceSlot(role="speed-pot", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="start-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="stop-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
        ],
        interlocks=[],
    ),
    StarterType.ats: StarterTemplate(
        type=StarterType.ats,
        label="Automatic Transfer Switch",
        control_transformer_required=True,
        device_slots=[
            DeviceSlot(role="mains-contactor", category=DeviceCategory.contactor, sizing=SizingRule.ac3FullFlc),
            DeviceSlot(role="genset-contactor", category=DeviceCategory.contactor, sizing=SizingRule.ac3FullFlc),
            DeviceSlot(role="mains-failure-relay", category=DeviceCategory.phaseProtectionRelay, sizing=SizingRule.pilot),
        ],
        interlocks=[
            InterlockSpec(
                kind=InterlockKind.mechanical,
                role_a="mains-contactor",
                role_b="genset-contactor",
                relation=InterlockRelation.mutualExclusion,
                note="Mains and genset sources must never be paralleled.",
            ),
            InterlockSpec(
                kind=InterlockKind.electrical,
                role_a="mains-contactor",
                role_b="genset-contactor",
                relation=InterlockRelation.mutualExclusion,
            ),
        ],
    ),
    StarterType.pump: StarterTemplate(
        type=StarterType.pump,
        label="Pump (DOL basis)",
        suited_kw_range=[0.37, 30.0],
        control_transformer_required=False,
        device_slots=[
            DeviceSlot(role="main-contactor", category=DeviceCategory.contactor, sizing=SizingRule.ac3FullFlc),
            DeviceSlot(role="overload", category=DeviceCategory.overloadRelay, sizing=SizingRule.overloadFlc),
            DeviceSlot(role="start-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="stop-pb", category=DeviceCategory.pilotDevice, sizing=SizingRule.pilot),
            DeviceSlot(role="run-lamp", category=DeviceCategory.indicatorLamp, sizing=SizingRule.pilot),
        ],
        interlocks=[],
    ),
}
starterTemplates = starter_templates


@dataclass(frozen=True, init=False, slots=True)
class Type2Set:
    """A verified Type-2 coordinated DOL combination (breaker + contactor + OL) at 400 V."""
    kw: float
    breaker_a: float
    contactor_ac3_a: float
    ol_range_a: list[float]

    def __init__(
        self,
        kw: float,
        breaker_a: float | None = None,
        contactor_ac3_a: float | None = None,
        ol_range_a: Sequence[float] | None = None,
        *,
        breakerA: float | None = None,
        contactorAc3A: float | None = None,
        olRangeA: Sequence[float] | None = None,
    ) -> None:
        ba = breakerA if breakerA is not None else breaker_a
        ca = contactorAc3A if contactorAc3A is not None else contactor_ac3_a
        ol = olRangeA if olRangeA is not None else ol_range_a
        if ba is None or ca is None or ol is None:
            raise TypeError("Type2Set missing required arguments")
        object.__setattr__(self, "kw", float(kw))
        object.__setattr__(self, "breaker_a", float(ba))
        object.__setattr__(self, "contactor_ac3_a", float(ca))
        object.__setattr__(self, "ol_range_a", [float(x) for x in ol])

    @property
    def breakerA(self) -> float:
        return self.breaker_a

    @property
    def contactorAc3A(self) -> float:
        return self.contactor_ac3_a

    @property
    def olRangeA(self) -> list[float]:
        return self.ol_range_a


type2_dol_sets_400v: list[Type2Set] = [
    Type2Set(kw=0.37, breaker_a=1.6, contactor_ac3_a=9, ol_range_a=[0.63, 1]),
    Type2Set(kw=0.55, breaker_a=2.5, contactor_ac3_a=9, ol_range_a=[1, 1.6]),
    Type2Set(kw=0.75, breaker_a=2.5, contactor_ac3_a=9, ol_range_a=[1.6, 2.5]),
    Type2Set(kw=1.1, breaker_a=4, contactor_ac3_a=9, ol_range_a=[2.5, 4]),
    Type2Set(kw=1.5, breaker_a=4, contactor_ac3_a=9, ol_range_a=[2.5, 4]),
    Type2Set(kw=2.2, breaker_a=6.3, contactor_ac3_a=9, ol_range_a=[4, 6.3]),
    Type2Set(kw=3, breaker_a=10, contactor_ac3_a=9, ol_range_a=[6, 10]),
    Type2Set(kw=4, breaker_a=10, contactor_ac3_a=9, ol_range_a=[6, 10]),
    Type2Set(kw=5.5, breaker_a=14, contactor_ac3_a=12, ol_range_a=[9, 14]),
    Type2Set(kw=7.5, breaker_a=18, contactor_ac3_a=18, ol_range_a=[13, 18]),
    Type2Set(kw=11, breaker_a=25, contactor_ac3_a=25, ol_range_a=[17, 25]),
    Type2Set(kw=15, breaker_a=32, contactor_ac3_a=32, ol_range_a=[23, 32]),
    Type2Set(kw=18.5, breaker_a=40, contactor_ac3_a=40, ol_range_a=[30, 40]),
    Type2Set(kw=22, breaker_a=50, contactor_ac3_a=50, ol_range_a=[37, 50]),
    Type2Set(kw=30, breaker_a=63, contactor_ac3_a=65, ol_range_a=[48, 65]),
    Type2Set(kw=37, breaker_a=80, contactor_ac3_a=80, ol_range_a=[60, 80]),
    Type2Set(kw=45, breaker_a=100, contactor_ac3_a=95, ol_range_a=[70, 95]),
    Type2Set(kw=55, breaker_a=125, contactor_ac3_a=115, ol_range_a=[90, 120]),
    Type2Set(kw=75, breaker_a=160, contactor_ac3_a=150, ol_range_a=[110, 160]),
    Type2Set(kw=90, breaker_a=200, contactor_ac3_a=185, ol_range_a=[140, 200]),
]
type2DolSets400v = type2_dol_sets_400v


def type2_set_for(motor_kw: float) -> Type2Set | None:
    kw_f = float(motor_kw)
    for s in type2_dol_sets_400v:
        if s.kw >= kw_f:
            return s
    return None


type2SetFor = type2_set_for


@dataclass(frozen=True, init=False, slots=True)
class ControlDevice:
    """A sized piece of gear instantiated from a DeviceSlot."""
    id: str
    role: str
    category: DeviceCategory
    target_rating_a: Current | None
    rating: str | None
    heat_loss_w: float
    width_mm: float
    qty: int
    trip_disabled: bool

    def __init__(
        self,
        id: str,
        role: str,
        category: DeviceCategory,
        target_rating_a: Current | None = None,
        rating: str | None = None,
        heat_loss_w: float = 0.0,
        width_mm: float = 0.0,
        qty: int = 1,
        trip_disabled: bool = False,
        *,
        targetRatingA: Current | None = None,
        heatLossW: float | None = None,
        widthMm: float | None = None,
        tripDisabled: bool | None = None,
    ) -> None:
        tra = targetRatingA if targetRatingA is not None else target_rating_a
        hl = heatLossW if heatLossW is not None else heat_loss_w
        wm = widthMm if widthMm is not None else width_mm
        td = tripDisabled if tripDisabled is not None else trip_disabled
        object.__setattr__(self, "id", str(id))
        object.__setattr__(self, "role", str(role))
        object.__setattr__(self, "category", DeviceCategory(category))
        object.__setattr__(self, "target_rating_a", tra)
        object.__setattr__(self, "rating", rating)
        object.__setattr__(self, "heat_loss_w", float(hl))
        object.__setattr__(self, "width_mm", float(wm))
        object.__setattr__(self, "qty", int(qty))
        object.__setattr__(self, "trip_disabled", bool(td))

    @property
    def targetRatingA(self) -> Current | None:
        return self.target_rating_a

    @property
    def heatLossW(self) -> float:
        return self.heat_loss_w

    @property
    def widthMm(self) -> float:
        return self.width_mm

    @property
    def tripDisabled(self) -> bool:
        return self.trip_disabled


@dataclass(frozen=True, init=False, slots=True)
class Interlock:
    """A concrete interlock between two instantiated devices."""
    id: str
    kind: InterlockKind
    device_a_id: str
    device_b_id: str
    relation: InterlockRelation
    note: str | None

    def __init__(
        self,
        id: str,
        kind: InterlockKind,
        device_a_id: str | None = None,
        device_b_id: str | None = None,
        relation: InterlockRelation | None = None,
        note: str | None = None,
        *,
        deviceAId: str | None = None,
        deviceBId: str | None = None,
    ) -> None:
        da = deviceAId if deviceAId is not None else device_a_id
        db = deviceBId if deviceBId is not None else device_b_id
        if da is None or db is None or relation is None:
            raise TypeError("Interlock missing required arguments")
        object.__setattr__(self, "id", str(id))
        object.__setattr__(self, "kind", InterlockKind(kind))
        object.__setattr__(self, "device_a_id", str(da))
        object.__setattr__(self, "device_b_id", str(db))
        object.__setattr__(self, "relation", InterlockRelation(relation))
        object.__setattr__(self, "note", note)

    @property
    def deviceAId(self) -> str:
        return self.device_a_id

    @property
    def deviceBId(self) -> str:
        return self.device_b_id


@dataclass(frozen=True, init=False, slots=True)
class CoordinationSet:
    """The Type-2 verified combination attached to a contactor-based assembly."""
    breaker_a: Current
    contactor_ac3_a: Current
    ol_range_a: list[float]
    contactor_matches: bool
    note: str

    def __init__(
        self,
        breaker_a: Current | None = None,
        contactor_ac3_a: Current | None = None,
        ol_range_a: Sequence[float] | None = None,
        contactor_matches: bool | None = None,
        note: str = "",
        *,
        breakerA: Current | None = None,
        contactorAc3A: Current | None = None,
        olRangeA: Sequence[float] | None = None,
        contactorMatches: bool | None = None,
    ) -> None:
        ba = breakerA if breakerA is not None else breaker_a
        ca = contactorAc3A if contactorAc3A is not None else contactor_ac3_a
        ol = olRangeA if olRangeA is not None else ol_range_a
        cm = contactorMatches if contactorMatches is not None else contactor_matches
        if ba is None or ca is None or ol is None or cm is None:
            raise TypeError("CoordinationSet missing required arguments")
        object.__setattr__(self, "breaker_a", ba)
        object.__setattr__(self, "contactor_ac3_a", ca)
        object.__setattr__(self, "ol_range_a", [float(x) for x in ol])
        object.__setattr__(self, "contactor_matches", bool(cm))
        object.__setattr__(self, "note", str(note))

    @property
    def breakerA(self) -> Current:
        return self.breaker_a

    @property
    def contactorAc3A(self) -> Current:
        return self.contactor_ac3_a

    @property
    def olRangeA(self) -> list[float]:
        return self.ol_range_a

    @property
    def contactorMatches(self) -> bool:
        return self.contactor_matches


@dataclass(frozen=True, init=False, slots=True)
class AssemblyMotor:
    """Motor summary attached to a control assembly."""
    kw: float
    flc_a: Current
    poles: int

    def __init__(
        self,
        kw: float,
        flc_a: Current | None = None,
        poles: int = 4,
        *,
        flcA: Current | None = None,
    ) -> None:
        fa = flcA if flcA is not None else flc_a
        if fa is None:
            raise TypeError("AssemblyMotor requires kw and flc_a")
        object.__setattr__(self, "kw", float(kw))
        object.__setattr__(self, "flc_a", fa)
        object.__setattr__(self, "poles", int(poles))

    @property
    def flcA(self) -> Current:
        return self.flc_a


@dataclass(frozen=True, init=False, slots=True)
class ControlAssembly:
    """The complete control-gear bill produced for one motor / control circuit."""
    circuit_id: str
    starter_type: StarterType
    motor: AssemblyMotor | None
    devices: list[ControlDevice]
    interlocks: list[Interlock]
    starting: StartingAnalysisResult | None
    coordination: CoordinationSet | None
    warnings: list[str]
    verify_items: list[str]

    def __init__(
        self,
        circuit_id: str | None = None,
        starter_type: StarterType | None = None,
        motor: AssemblyMotor | None = None,
        devices: Sequence[ControlDevice] = (),
        interlocks: Sequence[Interlock] = (),
        starting: StartingAnalysisResult | None = None,
        coordination: CoordinationSet | None = None,
        warnings: Sequence[str] = (),
        verify_items: Sequence[str] | None = None,
        *,
        circuitId: str | None = None,
        starterType: StarterType | None = None,
        verifyItems: Sequence[str] | None = None,
    ) -> None:
        cid = circuitId if circuitId is not None else circuit_id
        st = starterType if starterType is not None else starter_type
        vi = verifyItems if verifyItems is not None else (verify_items if verify_items is not None else ())
        if cid is None or st is None:
            raise TypeError("ControlAssembly requires circuit_id and starter_type")
        object.__setattr__(self, "circuit_id", str(cid))
        object.__setattr__(self, "starter_type", StarterType(st))
        object.__setattr__(self, "motor", motor)
        object.__setattr__(self, "devices", list(devices))
        object.__setattr__(self, "interlocks", list(interlocks))
        object.__setattr__(self, "starting", starting)
        object.__setattr__(self, "coordination", coordination)
        object.__setattr__(self, "warnings", [str(w) for w in warnings])
        object.__setattr__(self, "verify_items", [str(v) for v in vi])

    @property
    def circuitId(self) -> str:
        return self.circuit_id

    @property
    def starterType(self) -> StarterType:
        return self.starter_type

    @property
    def verifyItems(self) -> list[str]:
        return self.verify_items


def _contactor_width(ac3_a: float) -> float:
    if ac3_a <= 40.0:
        return 45.0
    if ac3_a <= 115.0:
        return 55.0
    if ac3_a <= 300.0:
        return 105.0
    return 160.0


def _pilot_width(category: DeviceCategory) -> float:
    if category in (DeviceCategory.timerRelay, DeviceCategory.controlRelay):
        return 36.0
    if category in (DeviceCategory.vfd, DeviceCategory.softStarter):
        return 90.0
    if category is DeviceCategory.breaker:
        return 54.0
    return 22.0


_BASE_VERIFY_ITEMS: tuple[str, ...] = (
    "Motor FLC: IEC 60034-1 typical 400 V table — verify against the motor "
    "nameplate (secondarySource).",
    "Contactor / overload / VFD ladders: IEC 60947-4-1 typical frames — verify "
    "against the chosen manufacturer catalogue (secondarySource).",
    "Breaker trip curve: a VFD / soft-starter / star-delta motor way takes a "
    "C-curve MCB (drive input ~1-1.5 x In, soft start ~3-4 x In, Y-D "
    "transition ~2-3 x In), a DOL motor the D curve — manufacturer practice, "
    "verify against the starter data sheet (notAnSniClause).",
)


def effective_starter_type(t: StarterType, three_phase: bool) -> StarterType:
    st = StarterType(t)
    return StarterType.dol if (st is StarterType.starDelta and not three_phase) else st


effectiveStarterType = effective_starter_type


def apply_starter_template(
    *,
    circuit_id: str | None = None,
    starter_type: StarterType | None = None,
    motor_kw: float | None = None,
    motor_poles: int = 4,
    voltage: Voltage = Voltage(400.0),
    duty: StartingDuty = StartingDuty.normal,
    variable_torque: bool = False,
    single_phase: bool = False,
    fire_duty: bool = False,
    flc_a: Current | None = None,
    circuitId: str | None = None,
    starterType: StarterType | None = None,
    motorKw: float | None = None,
    motorPoles: int | None = None,
    variableTorque: bool | None = None,
    singlePhase: bool | None = None,
    fireDuty: bool | None = None,
    flcA: Current | None = None,
) -> ControlAssembly:
    """Interpret a starter template for a motor circuit and produce its full control assembly."""
    cid = circuitId if circuitId is not None else circuit_id
    st_raw = starterType if starterType is not None else starter_type
    mkw_raw = motorKw if motorKw is not None else motor_kw
    if cid is None or st_raw is None or mkw_raw is None:
        raise TypeError("apply_starter_template requires circuit_id, starter_type, and motor_kw")

    st = StarterType(st_raw)
    mkw = float(mkw_raw)
    mpoles = int(motorPoles if motorPoles is not None else motor_poles)
    vt = bool(variableTorque if variableTorque is not None else variable_torque)
    sp = bool(singlePhase if singlePhase is not None else single_phase)
    fd = bool(fireDuty if fireDuty is not None else fire_duty)
    flca = flcA if flcA is not None else flc_a
    duty_e = StartingDuty(duty)

    table_flc = (motor_flc_1ph(mkw, voltage) if sp else motor_flc(mkw, voltage)).amperes
    explicit_flc = flca is not None and flca.amperes > table_flc
    flc = Current(_round(flca.amperes if (explicit_flc and flca is not None) else table_flc, 1))
    template = starter_templates.get(st)
    warnings: list[str] = []
    verify_items: list[str] = list(_BASE_VERIFY_ITEMS)

    if not explicit_flc and not sp and motor_flc_above_table(mkw):
        warnings.append(
            f"Motor FLC for {_num(mkw)} kW is extrapolated above "
            f"the {_num(k_motor_flc_table_top_kw)} kW IEC table ({_num(flc.amperes)} "
            f"A) — confirm the gear against the motor nameplate."
        )

    starting = starting_analysis(flc, st, variable_torque=vt, duty=duty_e)

    if template is None:
        return ControlAssembly(
            circuit_id=cid,
            starter_type=st,
            motor=AssemblyMotor(kw=mkw, flc_a=flc, poles=mpoles),
            devices=[],
            interlocks=[],
            starting=starting,
            warnings=[f"Unknown starter type: {st}"],
            verify_items=verify_items,
        )

    role_to_id: dict[str, str] = {}
    devices: list[ControlDevice] = []

    for slot in template.device_slots:
        dev_id = f"{cid}:{slot.role}"
        role_to_id[slot.role] = dev_id

        if slot.sizing is SizingRule.ac3FullFlc:
            sel = select_contactor(flc, duty=duty_e)
            if not sel.ok:
                warnings.append(f"No contactor frame covers {sel.target_a} A for {slot.role}")
            devices.append(
                ControlDevice(
                    id=dev_id,
                    role=slot.role,
                    category=slot.category,
                    qty=slot.qty,
                    target_rating_a=Current(sel.target_a),
                    rating=f"{_num(sel.ac3_a)} A AC-3 ({_num(sel.kw400)} kW)",
                    heat_loss_w=sel.heat_loss_w,
                    width_mm=_contactor_width(sel.ac3_a),
                )
            )
        elif slot.sizing is SizingRule.ac3StarWinding:
            sel = select_contactor(flc, current_factor=star_delta_star_factor, duty=duty_e)
            devices.append(
                ControlDevice(
                    id=dev_id,
                    role=slot.role,
                    category=slot.category,
                    qty=slot.qty,
                    target_rating_a=Current(sel.target_a),
                    rating=f"{_num(sel.ac3_a)} A AC-3 (star, 33% FLC)",
                    heat_loss_w=sel.heat_loss_w,
                    width_mm=_contactor_width(sel.ac3_a),
                )
            )
        elif slot.sizing is SizingRule.ac3DeltaWinding:
            sel = select_contactor(flc, star_delta=True, duty=duty_e)
            if not sel.ok:
                warnings.append(f"No contactor frame covers {sel.target_a} A for {slot.role}")
            devices.append(
                ControlDevice(
                    id=dev_id,
                    role=slot.role,
                    category=slot.category,
                    qty=slot.qty,
                    target_rating_a=Current(sel.target_a),
                    rating=f"{_num(sel.ac3_a)} A AC-3 (winding, 58% FLC)",
                    heat_loss_w=sel.heat_loss_w,
                    width_mm=_contactor_width(sel.ac3_a),
                )
            )
        elif slot.sizing in (SizingRule.overloadFlc, SizingRule.overloadStarFlc):
            in_delta_leg = slot.sizing is SizingRule.overloadStarFlc
            ol = select_overload(flc, in_star_leg=in_delta_leg, duty=duty_e)
            set_a = _num(ol.setting_a.amperes)
            leg = " (delta leg)" if in_delta_leg else ""
            devices.append(
                ControlDevice(
                    id=f"{cid}:overload-alarm" if fd else dev_id,
                    role="overload-alarm" if fd else slot.role,
                    category=slot.category,
                    qty=slot.qty,
                    target_rating_a=ol.setting_a,
                    rating=(
                        f"alarm only, no trip (fire) - set {set_a} A{leg}"
                        if fd
                        else f"set {set_a} A{leg}, class {ol.trip_class.label}"
                    ),
                    heat_loss_w=0.5,
                    width_mm=45.0,
                    trip_disabled=fd,
                )
            )
            if fd:
                role_to_id["overload"] = f"{cid}:overload-alarm"
        elif slot.sizing is SizingRule.vfdOutput:
            v = select_vfd(flc)
            if not v.ok:
                warnings.append(f"No drive covers {v.required_a.amperes} A for {slot.role}")
            devices.append(
                ControlDevice(
                    id=dev_id,
                    role=slot.role,
                    category=slot.category,
                    qty=slot.qty,
                    target_rating_a=v.required_a,
                    rating=f"{_num(v.rated_kw)} kW / {_num(v.output_a.amperes)} A",
                    heat_loss_w=v.heat_loss_w,
                    width_mm=90.0,
                )
            )
        elif slot.sizing is SizingRule.pilot:
            devices.append(
                ControlDevice(
                    id=dev_id,
                    role=slot.role,
                    category=slot.category,
                    qty=slot.qty,
                    rating="-",
                    heat_loss_w=0.0,
                    width_mm=_pilot_width(slot.category),
                )
            )

    if template.control_transformer_required:
        burdens = [
            coil_burden_for_frame(d.target_rating_a.amperes)
            for d in devices
            if d.category is DeviceCategory.contactor and d.target_rating_a is not None
        ]
        tx = size_control_transformer(burdens, pilot_sealed_va=10.0)
        tx_id = f"{cid}:control-transformer"
        role_to_id["control-transformer"] = tx_id
        devices.append(
            ControlDevice(
                id=tx_id,
                role="control-transformer",
                category=DeviceCategory.controlTransformer,
                qty=1,
                rating=f"{_num(tx.chosen_va.volt_amperes)} VA",
                heat_loss_w=_round(tx.chosen_va.volt_amperes * 0.03, 1),
                width_mm=70.0,
            )
        )
        if not tx.ok:
            warnings.append("Control transformer VA exceeds largest standard size")

    interlocks: list[Interlock] = []
    for i, spec in enumerate(template.interlocks):
        interlocks.append(
            Interlock(
                id=f"{cid}:il{i}",
                kind=spec.kind,
                device_a_id=role_to_id.get(spec.role_a, spec.role_a),
                device_b_id=role_to_id.get(spec.role_b, spec.role_b),
                relation=spec.relation,
                note=spec.note,
            )
        )

    coordination: CoordinationSet | None = None
    contactor_based = st in (
        StarterType.dol,
        StarterType.starDelta,
        StarterType.reversing,
        StarterType.pump,
    )
    if contactor_based:
        t2_set = type2_set_for(mkw)
        if t2_set is not None:
            main_contactor: ControlDevice | None = None
            for d in devices:
                if d.category is DeviceCategory.contactor and d.target_rating_a is not None:
                    main_contactor = d
                    break
            pick = main_contactor.target_rating_a.amperes if (main_contactor is not None and main_contactor.target_rating_a is not None) else None
            floor_ref = t2_set.contactor_ac3_a if t2_set.contactor_ac3_a < flc.amperes else flc.amperes
            contactor_matches = pick is None or (pick + 1e-9 >= floor_ref)
            coordination = CoordinationSet(
                breaker_a=Current(t2_set.breaker_a),
                contactor_ac3_a=Current(t2_set.contactor_ac3_a),
                ol_range_a=t2_set.ol_range_a,
                contactor_matches=contactor_matches,
                note=(
                    f"Type-2 verified set ({_num(t2_set.kw)} kW DOL basis): breaker "
                    f"{_num(t2_set.breaker_a)} A + contactor {_num(t2_set.contactor_ac3_a)} A "
                    f"AC-3 + OL {_num(t2_set.ol_range_a[0])}-{_num(t2_set.ol_range_a[1])} A — "
                    "confirm against the chosen manufacturer's coordination table."
                ),
            )
            verify_items.append(
                "Type-2 coordination set: composite of typical manufacturer tables — "
                "confirm against the chosen catalogue (secondarySource)."
            )
            if not contactor_matches:
                warnings.append(
                    f"Contactor below the type-2 verified set ({_num(t2_set.contactor_ac3_a)} A "
                    f"AC-3) for {_num(mkw)} kW — the combination may weld under "
                    "short-circuit (IEC 60947-4-1 type 2)."
                )

    return ControlAssembly(
        circuit_id=cid,
        starter_type=st,
        motor=AssemblyMotor(kw=mkw, flc_a=flc, poles=mpoles),
        devices=devices,
        interlocks=interlocks,
        starting=starting,
        coordination=coordination,
        warnings=warnings,
        verify_items=verify_items,
    )


applyStarterTemplate = apply_starter_template
