"""Pump / water-level control schemes and pump-group (alternation / lead-lag / parallel / cascade) gear.

Ported verbatim from packages/mechx_engine/lib/electrical/control/pump_control.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from ...standards.profile import _DartStrEnum
from .starter import (
    ControlAssembly,
    ControlDevice,
    DeviceCategory,
    Interlock,
    InterlockKind,
    InterlockRelation,
)


class PumpControlMode(_DartStrEnum):
    """Single-pump level-control scheme."""
    fill = "fill"
    drain = "drain"
    duplex = "duplex"
    booster = "booster"


class LevelSensing(_DartStrEnum):
    """Level-sensing technology."""
    float = "float"
    electrode = "electrode"
    pressure = "pressure"
    ultrasonic = "ultrasonic"


@dataclass(frozen=True, init=False, slots=True)
class PumpTemplate:
    """Declarative description of a single-pump control template."""
    mode: PumpControlMode
    label: str
    start_condition: str
    stop_condition: str
    required_sensors: list[str]
    protections: list[str]

    def __init__(
        self,
        mode: PumpControlMode,
        label: str,
        start_condition: str | None = None,
        stop_condition: str | None = None,
        required_sensors: Sequence[str] | None = None,
        protections: Sequence[str] = (),
        *,
        startCondition: str | None = None,
        stopCondition: str | None = None,
        requiredSensors: Sequence[str] | None = None,
    ) -> None:
        sc = startCondition if startCondition is not None else start_condition
        stc = stopCondition if stopCondition is not None else stop_condition
        rs = requiredSensors if requiredSensors is not None else required_sensors
        if sc is None or stc is None or rs is None:
            raise TypeError("PumpTemplate missing required arguments")
        object.__setattr__(self, "mode", PumpControlMode(mode))
        object.__setattr__(self, "label", str(label))
        object.__setattr__(self, "start_condition", str(sc))
        object.__setattr__(self, "stop_condition", str(stc))
        object.__setattr__(self, "required_sensors", [str(s) for s in rs])
        object.__setattr__(self, "protections", [str(p) for p in protections])

    @property
    def startCondition(self) -> str:
        return self.start_condition

    @property
    def stopCondition(self) -> str:
        return self.stop_condition

    @property
    def requiredSensors(self) -> list[str]:
        return self.required_sensors


pump_templates: dict[PumpControlMode, PumpTemplate] = {
    PumpControlMode.fill: PumpTemplate(
        mode=PumpControlMode.fill,
        label="Fill (tank from reservoir)",
        start_condition="tank level below LOW (E2)",
        stop_condition="tank level reaches HIGH (E3)",
        required_sensors=["level-relay", "electrode-assembly", "source-low-electrode"],
        protections=[
            "dry-run (source-low NC in series with start)",
            "high-high overflow alarm",
        ],
    ),
    PumpControlMode.drain: PumpTemplate(
        mode=PumpControlMode.drain,
        label="Drain / sump / sewage",
        start_condition="sump level reaches HIGH (E3)",
        stop_condition="sump level falls below LOW (E2)",
        required_sensors=["level-relay", "electrode-assembly"],
        protections=["high-high fail alarm", "discharge check-valve (mechanical)"],
    ),
    PumpControlMode.duplex: PumpTemplate(
        mode=PumpControlMode.duplex,
        label="Duplex duty / standby (lead-lag)",
        start_condition="lead at MED level; lag at HIGH level",
        stop_condition="both off below STOP level",
        required_sensors=[
            "alternator-relay",
            "float-switch-stop",
            "float-switch-lead",
            "float-switch-lag",
        ],
        protections=["automatic lead/lag alternation", "duty-assist on high demand"],
    ),
    PumpControlMode.booster: PumpTemplate(
        mode=PumpControlMode.booster,
        label="Constant-pressure booster (VFD + PID)",
        start_condition="demand / pressure below setpoint",
        stop_condition="no-flow / sleep at setpoint",
        required_sensors=["pressure-transmitter"],
        protections=[
            "dry-run / low-suction protection",
            "cascade staging for multi-pump",
        ],
    ),
}
pumpTemplates = pump_templates

default_sensing: dict[PumpControlMode, LevelSensing] = {
    PumpControlMode.fill: LevelSensing.electrode,
    PumpControlMode.drain: LevelSensing.electrode,
    PumpControlMode.duplex: LevelSensing.float,
    PumpControlMode.booster: LevelSensing.pressure,
}
defaultSensing = default_sensing


@dataclass(frozen=True, init=False, slots=True)
class PumpConfig:
    """The pump configuration recorded on an assembly."""
    mode: PumpControlMode
    sensing: LevelSensing
    required_sensors: list[str]

    def __init__(
        self,
        mode: PumpControlMode,
        sensing: LevelSensing,
        required_sensors: Sequence[str] | None = None,
        *,
        requiredSensors: Sequence[str] | None = None,
    ) -> None:
        rs = requiredSensors if requiredSensors is not None else required_sensors
        if rs is None:
            raise TypeError("PumpConfig requires required_sensors")
        object.__setattr__(self, "mode", PumpControlMode(mode))
        object.__setattr__(self, "sensing", LevelSensing(sensing))
        object.__setattr__(self, "required_sensors", [str(s) for s in rs])

    @property
    def requiredSensors(self) -> list[str]:
        return self.required_sensors


@dataclass(frozen=True, slots=True)
class PumpControlAssembly:
    """A control assembly augmented with pump-level control."""
    assembly: ControlAssembly
    pump: PumpConfig


def _sensor_category(role: str) -> DeviceCategory:
    if "level-relay" in role:
        return DeviceCategory.levelRelay
    if "electrode" in role:
        return DeviceCategory.electrodeAssembly
    if "float" in role:
        return DeviceCategory.floatSwitch
    if "pressure" in role:
        return DeviceCategory.pressureTransmitter
    if "alternator" in role:
        return DeviceCategory.alternatorRelay
    return DeviceCategory.levelSensor


def apply_pump_control(
    assembly: ControlAssembly,
    mode: PumpControlMode,
    *,
    sensing: LevelSensing | None = None,
) -> PumpControlAssembly:
    """Layer a pump/level control scheme onto an existing motor-starter assembly."""
    mode_e = PumpControlMode(mode)
    tmpl = pump_templates[mode_e]
    resolved_sensing = LevelSensing(sensing) if sensing is not None else default_sensing[mode_e]

    sensor_devices = [
        ControlDevice(
            id=f"{assembly.circuit_id}:{role}",
            role=role,
            category=_sensor_category(role),
            qty=1,
            rating="-",
            heat_loss_w=0.0,
            width_mm=36.0,
        )
        for role in tmpl.required_sensors
    ]

    warnings = list(assembly.warnings)
    has_dry_run = any("dry-run" in p.lower() for p in tmpl.protections)
    if mode_e is PumpControlMode.fill and not has_dry_run:
        warnings.append("Fill pump should include dry-run / source-low protection.")

    augmented = ControlAssembly(
        circuit_id=assembly.circuit_id,
        starter_type=assembly.starter_type,
        motor=assembly.motor,
        devices=[*assembly.devices, *sensor_devices],
        interlocks=assembly.interlocks,
        starting=assembly.starting,
        coordination=assembly.coordination,
        warnings=warnings,
        verify_items=[
            *assembly.verify_items,
            "Pump-level control scheme: general control-engineering practice (notAnSniClause).",
        ],
    )

    return PumpControlAssembly(
        assembly=augmented,
        pump=PumpConfig(
            mode=mode_e,
            sensing=resolved_sensing,
            required_sensors=tmpl.required_sensors,
        ),
    )


applyPumpControl = apply_pump_control


# ---------------------------------------------------------------------------
# Pump groups
# ---------------------------------------------------------------------------


class PumpGroupMode(_DartStrEnum):
    """How a set of pumps in a group share the duty."""
    singleAlternate = "singleAlternate"
    parallelAlternate = "parallelAlternate"
    leadLag = "leadLag"
    parallel = "parallel"
    cascade = "cascade"


class PumpGroupTrigger(_DartStrEnum):
    """What initiates and modulates a pump group's run demand."""
    level = "level"
    timer = "timer"
    pressure = "pressure"
    manual = "manual"


class GroupInterlockPattern(_DartStrEnum):
    """Cross-pump interlock pattern enforced between member contactors."""
    mutualExclusion = "mutualExclusion"
    sequence = "sequence"
    none = "none"


@dataclass(frozen=True, init=False, slots=True)
class PumpGroupModeDef:
    """Definition of a pump-group duty scheme."""
    mode: PumpGroupMode
    label: str
    allows_parallel: bool
    alternates: bool
    interlock: GroupInterlockPattern
    min_pumps: int
    description: str

    def __init__(
        self,
        mode: PumpGroupMode,
        label: str,
        allows_parallel: bool | None = None,
        alternates: bool | None = None,
        interlock: GroupInterlockPattern | None = None,
        min_pumps: int | None = None,
        description: str = "",
        *,
        allowsParallel: bool | None = None,
        minPumps: int | None = None,
    ) -> None:
        ap = allowsParallel if allowsParallel is not None else allows_parallel
        mp = minPumps if minPumps is not None else min_pumps
        if ap is None or alternates is None or interlock is None or mp is None:
            raise TypeError("PumpGroupModeDef missing required arguments")
        object.__setattr__(self, "mode", PumpGroupMode(mode))
        object.__setattr__(self, "label", str(label))
        object.__setattr__(self, "allows_parallel", bool(ap))
        object.__setattr__(self, "alternates", bool(alternates))
        object.__setattr__(self, "interlock", GroupInterlockPattern(interlock))
        object.__setattr__(self, "min_pumps", int(mp))
        object.__setattr__(self, "description", str(description))

    @property
    def allowsParallel(self) -> bool:
        return self.allows_parallel

    @property
    def minPumps(self) -> int:
        return self.min_pumps


pump_group_modes: dict[PumpGroupMode, PumpGroupModeDef] = {
    PumpGroupMode.singleAlternate: PumpGroupModeDef(
        mode=PumpGroupMode.singleAlternate,
        label="Single duty / standby (alternating)",
        allows_parallel=False,
        alternates=True,
        interlock=GroupInterlockPattern.mutualExclusion,
        min_pumps=2,
        description=(
            "One pump runs at a time; the duty role alternates each cycle to even "
            "out run hours. The standby starts only if the duty fails."
        ),
    ),
    PumpGroupMode.parallelAlternate: PumpGroupModeDef(
        mode=PumpGroupMode.parallelAlternate,
        label="Duty / assist (alternating)",
        allows_parallel=True,
        alternates=True,
        interlock=GroupInterlockPattern.sequence,
        min_pumps=2,
        description=(
            "The lead pump runs; further pumps stage in on rising demand and drop "
            "out as it falls. The lead role alternates each cycle."
        ),
    ),
    PumpGroupMode.leadLag: PumpGroupModeDef(
        mode=PumpGroupMode.leadLag,
        label="Fixed lead / lag (assist)",
        allows_parallel=True,
        alternates=False,
        interlock=GroupInterlockPattern.sequence,
        min_pumps=2,
        description=(
            "A fixed lead pump starts first; the lag pump(s) assist on rising "
            "demand. No automatic alternation."
        ),
    ),
    PumpGroupMode.parallel: PumpGroupModeDef(
        mode=PumpGroupMode.parallel,
        label="Parallel (all together)",
        allows_parallel=True,
        alternates=False,
        interlock=GroupInterlockPattern.none,
        min_pumps=2,
        description="All pumps start and stop together on demand — no staging or alternation.",
    ),
    PumpGroupMode.cascade: PumpGroupModeDef(
        mode=PumpGroupMode.cascade,
        label="Cascade staging (booster set)",
        allows_parallel=True,
        alternates=True,
        interlock=GroupInterlockPattern.sequence,
        min_pumps=2,
        description=(
            "Pumps stage on/off sequentially to hold the setpoint (typically a VFD "
            "lead with fixed-speed assists); lead rotates for even wear."
        ),
    ),
}
pumpGroupModes = pump_group_modes


@dataclass(frozen=True, init=False, slots=True)
class PumpGroupTriggerDef:
    """Definition of a pump-group trigger (the run-demand source)."""
    trigger: PumpGroupTrigger
    label: str
    controller_category: DeviceCategory | None
    controller_role: str
    description: str

    def __init__(
        self,
        trigger: PumpGroupTrigger,
        label: str,
        controller_category: DeviceCategory | None = None,
        controller_role: str | None = None,
        description: str = "",
        *,
        controllerCategory: DeviceCategory | None = None,
        controllerRole: str | None = None,
    ) -> None:
        cc = controllerCategory if controllerCategory is not None else controller_category
        cr = controllerRole if controllerRole is not None else controller_role
        if cr is None:
            raise TypeError("PumpGroupTriggerDef requires controller_role")
        object.__setattr__(self, "trigger", PumpGroupTrigger(trigger))
        object.__setattr__(self, "label", str(label))
        object.__setattr__(self, "controller_category", DeviceCategory(cc) if cc is not None else None)
        object.__setattr__(self, "controller_role", str(cr))
        object.__setattr__(self, "description", str(description))

    @property
    def controllerCategory(self) -> DeviceCategory | None:
        return self.controller_category

    @property
    def controllerRole(self) -> str:
        return self.controller_role


pump_group_triggers: dict[PumpGroupTrigger, PumpGroupTriggerDef] = {
    PumpGroupTrigger.level: PumpGroupTriggerDef(
        trigger=PumpGroupTrigger.level,
        label="Water-level controller",
        controller_category=DeviceCategory.levelRelay,
        controller_role="group-level-controller",
        description="Tank/sump level (float, electrode, pressure or ultrasonic) starts and stops the set.",
    ),
    PumpGroupTrigger.timer: PumpGroupTriggerDef(
        trigger=PumpGroupTrigger.timer,
        label="Cyclic timer",
        controller_category=DeviceCategory.timerRelay,
        controller_role="group-timer",
        description="A repeat-cycle timer runs the set on an ON/OFF schedule (e.g. circulation duty).",
    ),
    PumpGroupTrigger.pressure: PumpGroupTriggerDef(
        trigger=PumpGroupTrigger.pressure,
        label="Pressure transmitter",
        controller_category=DeviceCategory.pressureTransmitter,
        controller_role="group-pressure-controller",
        description="A pressure transmitter / switch holds system pressure by staging the pumps.",
    ),
    PumpGroupTrigger.manual: PumpGroupTriggerDef(
        trigger=PumpGroupTrigger.manual,
        label="Manual / BMS",
        controller_category=None,
        controller_role="group-run-command",
        description="Run command comes from a selector or the BMS; the group only handles staging/alternation.",
    ),
}
pumpGroupTriggers = pump_group_triggers


@dataclass(frozen=True, init=False, slots=True)
class PumpGroupMember:
    """A resolved member of a pump group: an existing pump/motor circuit."""
    circuit_id: str
    name: str
    control: ControlAssembly | None

    def __init__(
        self,
        circuit_id: str | None = None,
        name: str | None = None,
        control: ControlAssembly | None = None,
        *,
        circuitId: str | None = None,
    ) -> None:
        cid = circuitId if circuitId is not None else circuit_id
        if cid is None or name is None:
            raise TypeError("PumpGroupMember requires circuit_id and name")
        object.__setattr__(self, "circuit_id", str(cid))
        object.__setattr__(self, "name", str(name))
        object.__setattr__(self, "control", control)

    @property
    def circuitId(self) -> str:
        return self.circuit_id


@dataclass(frozen=True, init=False, slots=True)
class PumpGroupConfig:
    """Configuration for one pump group."""
    id: str
    name: str
    mode: PumpGroupMode
    trigger: PumpGroupTrigger
    sensing: LevelSensing | None
    timer_on_min: int | None
    timer_off_min: int | None

    def __init__(
        self,
        id: str,
        name: str,
        mode: PumpGroupMode,
        trigger: PumpGroupTrigger,
        sensing: LevelSensing | None = None,
        timer_on_min: int | None = None,
        timer_off_min: int | None = None,
        *,
        timerOnMin: int | None = None,
        timerOffMin: int | None = None,
    ) -> None:
        ton = timerOnMin if timerOnMin is not None else timer_on_min
        toff = timerOffMin if timerOffMin is not None else timer_off_min
        object.__setattr__(self, "id", str(id))
        object.__setattr__(self, "name", str(name))
        object.__setattr__(self, "mode", PumpGroupMode(mode))
        object.__setattr__(self, "trigger", PumpGroupTrigger(trigger))
        object.__setattr__(self, "sensing", LevelSensing(sensing) if sensing is not None else None)
        object.__setattr__(self, "timer_on_min", int(ton) if ton is not None else None)
        object.__setattr__(self, "timer_off_min", int(toff) if toff is not None else None)

    @property
    def timerOnMin(self) -> int | None:
        return self.timer_on_min

    @property
    def timerOffMin(self) -> int | None:
        return self.timer_off_min


@dataclass(frozen=True, init=False, slots=True)
class PumpGroupResult:
    """The derived control package for one pump group."""
    id: str
    name: str
    mode: PumpGroupMode
    trigger: PumpGroupTrigger
    member_circuit_ids: list[str]
    member_names: list[str]
    devices: list[ControlDevice]
    interlocks: list[Interlock]
    warnings: list[str]
    note: str
    verify_items: list[str]

    def __init__(
        self,
        id: str,
        name: str,
        mode: PumpGroupMode,
        trigger: PumpGroupTrigger,
        member_circuit_ids: Sequence[str] | None = None,
        member_names: Sequence[str] | None = None,
        devices: Sequence[ControlDevice] = (),
        interlocks: Sequence[Interlock] = (),
        warnings: Sequence[str] = (),
        note: str = "",
        verify_items: Sequence[str] | None = None,
        *,
        memberCircuitIds: Sequence[str] | None = None,
        memberNames: Sequence[str] | None = None,
        verifyItems: Sequence[str] | None = None,
    ) -> None:
        mcids = memberCircuitIds if memberCircuitIds is not None else member_circuit_ids
        mns = memberNames if memberNames is not None else member_names
        vi = verifyItems if verifyItems is not None else (verify_items if verify_items is not None else ())
        if mcids is None or mns is None:
            raise TypeError("PumpGroupResult requires member_circuit_ids and member_names")
        object.__setattr__(self, "id", str(id))
        object.__setattr__(self, "name", str(name))
        object.__setattr__(self, "mode", PumpGroupMode(mode))
        object.__setattr__(self, "trigger", PumpGroupTrigger(trigger))
        object.__setattr__(self, "member_circuit_ids", [str(x) for x in mcids])
        object.__setattr__(self, "member_names", [str(x) for x in mns])
        object.__setattr__(self, "devices", list(devices))
        object.__setattr__(self, "interlocks", list(interlocks))
        object.__setattr__(self, "warnings", [str(w) for w in warnings])
        object.__setattr__(self, "note", str(note))
        object.__setattr__(self, "verify_items", [str(v) for v in vi])

    @property
    def memberCircuitIds(self) -> list[str]:
        return self.member_circuit_ids

    @property
    def memberNames(self) -> list[str]:
        return self.member_names

    @property
    def verifyItems(self) -> list[str]:
        return self.verify_items


def _run_coil_id(member: PumpGroupMember) -> str:
    devs = member.control.devices if member.control is not None else ()
    for target_role in ("main-contactor", "bypass-contactor", "drive"):
        for d in devs:
            if d.role == target_role:
                return d.id
    return f"{member.circuit_id}:run"


def compute_pump_group(
    config: PumpGroupConfig,
    members: Sequence[PumpGroupMember],
) -> PumpGroupResult:
    """Derive the full control package for one pump group from its config and resolved members."""
    mode_def = pump_group_modes[config.mode]
    trigger_def = pump_group_triggers[config.trigger]
    warnings: list[str] = []
    devices: list[ControlDevice] = []

    if trigger_def.controller_category is not None:
        controller_id = f"group:{config.id}:controller"
        if config.trigger is PumpGroupTrigger.level:
            sens = config.sensing if config.sensing is not None else default_sensing[PumpControlMode.duplex]
            rating = f"{sens.name} sensing"
        elif config.trigger is PumpGroupTrigger.timer:
            ton = config.timer_on_min if config.timer_on_min is not None else 5
            toff = config.timer_off_min if config.timer_off_min is not None else 10
            rating = f"{ton} min ON / {toff} min OFF"
        elif config.trigger is PumpGroupTrigger.pressure:
            rating = "PID setpoint"
        else:
            rating = "manual"

        devices.append(
            ControlDevice(
                id=controller_id,
                role=trigger_def.controller_role,
                category=trigger_def.controller_category,
                qty=1,
                rating=rating,
                heat_loss_w=1.0,
                width_mm=36.0,
            )
        )

    if mode_def.alternates:
        devices.append(
            ControlDevice(
                id=f"group:{config.id}:alternator",
                role="group-alternator",
                category=DeviceCategory.alternatorRelay,
                qty=1,
                rating=f"{len(members)}-way duty rotation",
                heat_loss_w=1.0,
                width_mm=36.0,
            )
        )

    interlocks: list[Interlock] = []
    if mode_def.interlock is GroupInterlockPattern.mutualExclusion:
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                interlocks.append(
                    Interlock(
                        id=f"group:{config.id}:il-{i}-{j}",
                        kind=InterlockKind.electrical,
                        device_a_id=_run_coil_id(members[i]),
                        device_b_id=_run_coil_id(members[j]),
                        relation=InterlockRelation.mutualExclusion,
                        note=(
                            f'Only one pump of "{config.name}" runs at a time '
                            "(duty/standby) — cross-wired NC interlock; the alternator "
                            "rotates which is duty."
                        ),
                    )
                )
    elif mode_def.interlock is GroupInterlockPattern.sequence:
        for i in range(1, len(members)):
            interlocks.append(
                Interlock(
                    id=f"group:{config.id}:il-seq-{i}",
                    kind=InterlockKind.electrical,
                    device_a_id=_run_coil_id(members[i - 1]),
                    device_b_id=_run_coil_id(members[i]),
                    relation=InterlockRelation.sequence,
                    note=(
                        f'"{members[i].name}" stages in only after '
                        f'"{members[i - 1].name}" is running (assist on rising demand).'
                    ),
                )
            )

    if len(members) < mode_def.min_pumps:
        warnings.append(
            f'"{config.name}" ({mode_def.label}) needs at least '
            f"{mode_def.min_pumps} pumps — assign more member pumps."
        )
    for m in members:
        if m.control is None:
            warnings.append(
                f'Pump "{m.name}" has no motor starter, so it cannot be '
                f'controlled in group "{config.name}" — set a starter on it.'
            )

    note = (
        f"{len(members)} pump(s) as {mode_def.label}, started by a "
        f"{trigger_def.label.lower()}. {mode_def.description}"
    )

    return PumpGroupResult(
        id=config.id,
        name=config.name,
        mode=config.mode,
        trigger=config.trigger,
        member_circuit_ids=[m.circuit_id for m in members],
        member_names=[m.name for m in members],
        devices=devices,
        interlocks=interlocks,
        warnings=warnings,
        note=note,
        verify_items=[
            "Pump-group duty schemes (alternation / lead-lag / cascade): general "
            "pump-control practice (notAnSniClause)."
        ],
    )


computePumpGroup = compute_pump_group
