"""Electrical input model — immutable data consumed by the panel/system orchestrator.

Ported verbatim from packages/mechx_engine/lib/electrical/model.dart
with lossless .mechx JSON serialization/deserialization matching lib/data/project_document.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, ClassVar, Mapping, Sequence

from ..standards.profile import _DartStrEnum
from ..standards.puil import CableInstallMethod, ConductorInsulation, ConductorMaterial
from ..units import ApparentPower, Current, Length, Power, Voltage
from .control.starter import StarterType
from .earthing import EarthingSystem
from .geo_length import LayoutPos
from .headroom import HeadroomSpec
from .load_kind import LoadKind


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _enum_or(enum_cls: type[Any], name: Any, fallback: Any) -> Any:
    if not isinstance(name, str):
        return fallback
    for member in enum_cls:
        if member.name == name or member.value == name:
            return member
    return fallback


def _enum_or_null(enum_cls: type[Any], name: Any) -> Any | None:
    if not isinstance(name, str):
        return None
    for member in enum_cls:
        if member.name == name or member.value == name:
            return member
    return None


def _sections_or_null(v: Any) -> int | None:
    if not _is_num(v):
        return None
    vf = float(v)
    if not math.isfinite(vf) or vf < 1.0:
        return None
    n = math.floor(vf)
    return 32 if n > 32 else n


class CircuitRole(_DartStrEnum):
    """A circuit's role on its panel: the incoming device, or an outgoing way."""
    incomer = "incomer"
    branch = "branch"


# Alias for callers referencing CircuitKind.
CircuitKind = CircuitRole


class ElectricalSystem(_DartStrEnum):
    """A single-phase or three-phase electrical system."""
    singlePhase = "singlePhase"
    threePhase = "threePhase"

    @property
    def is_three_phase(self) -> bool:
        return self is ElectricalSystem.threePhase

    @property
    def isThreePhase(self) -> bool:
        return self.is_three_phase

    @property
    def label(self) -> str:
        return "3-phase" if self is ElectricalSystem.threePhase else "1-phase"


# Alias for callers referencing PhaseSystem.
PhaseSystem = ElectricalSystem


class PhaseLine(_DartStrEnum):
    """A user-pinned line for a single-phase circuit (excluded from auto-balancing)."""
    l1 = "l1"
    l2 = "l2"
    l3 = "l3"


# Alias for callers referencing PhaseCode.
PhaseCode = PhaseLine


class PanelSource(_DartStrEnum):
    """Where a panel takes its supply from."""
    utility = "utility"
    feeder = "feeder"


class SupplyKind(_DartStrEnum):
    """The building's PRIMARY supply kind — PLN grid, generator plant, or solar PV."""
    pln = "pln"
    generator = "generator"
    solar = "solar"

    @property
    def label(self) -> str:
        if self is SupplyKind.pln:
            return "PLN"
        if self is SupplyKind.generator:
            return "Genset"
        return "Solar PV"


# ---------------------------------------------------------------------------
# Fallback source input types (used transparently until/unless sources.py exists)
# ---------------------------------------------------------------------------


class _FallbackBatteryChemistry(_DartStrEnum):
    lifepo4 = "lifepo4"
    leadAcid = "leadAcid"

    @property
    def depth_of_discharge(self) -> float:
        return 0.9 if self is _FallbackBatteryChemistry.lifepo4 else 0.5

    @property
    def depthOfDischarge(self) -> float:
        return self.depth_of_discharge

    @property
    def label(self) -> str:
        return "LiFePO4" if self is _FallbackBatteryChemistry.lifepo4 else "lead-acid"


class _FallbackGeneratorTransfer(_DartStrEnum):
    ats = "ats"
    manual = "manual"

    @property
    def is_manual(self) -> bool:
        return self is _FallbackGeneratorTransfer.manual

    @property
    def isManual(self) -> bool:
        return self.is_manual


class _FallbackGeneratorMode(_DartStrEnum):
    standby = "standby"
    prime = "prime"

    @property
    def label(self) -> str:
        return "Standby" if self is _FallbackGeneratorMode.standby else "Prime (continuous)"


@dataclass(frozen=True, init=False, slots=True)
class _FallbackGeneratorSource:
    kva: ApparentPower | None
    units: int
    backup_fraction_typed: float | None
    mode: Any
    transfer: Any

    def __init__(
        self,
        kva: ApparentPower | None = None,
        units: int = 1,
        backup_fraction: float | None = None,
        mode: Any = _FallbackGeneratorMode.standby,
        transfer: Any = _FallbackGeneratorTransfer.ats,
        *,
        backupFraction: float | None = None,
    ) -> None:
        bf = backupFraction if backupFraction is not None else backup_fraction
        object.__setattr__(self, "kva", kva)
        object.__setattr__(self, "units", int(units))
        object.__setattr__(self, "backup_fraction_typed", float(bf) if bf is not None else None)
        object.__setattr__(self, "mode", mode)
        object.__setattr__(self, "transfer", transfer)

    @property
    def total_kva(self) -> ApparentPower | None:
        return None if self.kva is None else ApparentPower(self.kva.volt_amperes * self.units)

    @property
    def totalKva(self) -> ApparentPower | None:
        return self.total_kva

    @property
    def backup_fraction(self) -> float:
        return self.backup_fraction_typed if self.backup_fraction_typed is not None else 1.0

    @property
    def backupFraction(self) -> float:
        return self.backup_fraction

    @property
    def backupFractionTyped(self) -> float | None:
        return self.backup_fraction_typed


@dataclass(frozen=True, init=False, slots=True)
class _FallbackSolarSource:
    panel_wp: int
    panels: int
    dc_ac_ratio: float

    def __init__(
        self,
        panel_wp: int = 550,
        panels: int = 0,
        dc_ac_ratio: float = 1.2,
        *,
        panelWp: int | None = None,
        dcAcRatio: float | None = None,
    ) -> None:
        pwp = panelWp if panelWp is not None else panel_wp
        dar = dcAcRatio if dcAcRatio is not None else dc_ac_ratio
        object.__setattr__(self, "panel_wp", int(pwp))
        object.__setattr__(self, "panels", int(panels))
        object.__setattr__(self, "dc_ac_ratio", float(dar))

    @property
    def panelWp(self) -> int:
        return self.panel_wp

    @property
    def dcAcRatio(self) -> float:
        return self.dc_ac_ratio


@dataclass(frozen=True, init=False, slots=True)
class _FallbackBatterySource:
    chemistry: Any
    autonomy_hours: float

    def __init__(
        self,
        chemistry: Any = _FallbackBatteryChemistry.lifepo4,
        autonomy_hours: float = 0.0,
        *,
        autonomyHours: float | None = None,
    ) -> None:
        ah = autonomyHours if autonomyHours is not None else autonomy_hours
        object.__setattr__(self, "chemistry", chemistry)
        object.__setattr__(self, "autonomy_hours", float(ah))

    @property
    def autonomyHours(self) -> float:
        return self.autonomy_hours


@dataclass(frozen=True, init=False, slots=True)
class _FallbackElectricalSources:
    generator: Any | None
    solar: Any | None
    battery: Any | None
    hybrid_inverter: bool | None

    def __init__(
        self,
        generator: Any | None = None,
        solar: Any | None = None,
        battery: Any | None = None,
        hybrid_inverter: bool | None = None,
        *,
        hybridInverter: bool | None = None,
    ) -> None:
        hi = hybridInverter if hybridInverter is not None else hybrid_inverter
        object.__setattr__(self, "generator", generator)
        object.__setattr__(self, "solar", solar)
        object.__setattr__(self, "battery", battery)
        object.__setattr__(self, "hybrid_inverter", bool(hi) if hi is not None else None)

    @property
    def hybridInverter(self) -> bool | None:
        return self.hybrid_inverter


def _resolve_source_classes() -> tuple[Any, Any, Any, Any, Any, Any, Any]:
    try:
        from . import sources as _src  # type: ignore[attr-defined]
        return (
            getattr(_src, "ElectricalSources", _FallbackElectricalSources),
            getattr(_src, "GeneratorSource", _FallbackGeneratorSource),
            getattr(_src, "SolarSource", _FallbackSolarSource),
            getattr(_src, "BatterySource", _FallbackBatterySource),
            getattr(_src, "GeneratorMode", _FallbackGeneratorMode),
            getattr(_src, "GeneratorTransfer", _FallbackGeneratorTransfer),
            getattr(_src, "BatteryChemistry", _FallbackBatteryChemistry),
        )
    except Exception:
        return (
            _FallbackElectricalSources,
            _FallbackGeneratorSource,
            _FallbackSolarSource,
            _FallbackBatterySource,
            _FallbackGeneratorMode,
            _FallbackGeneratorTransfer,
            _FallbackBatteryChemistry,
        )


def _sources_to_json(s: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    g = getattr(s, "generator", None)
    if g is not None:
        g_map: dict[str, Any] = {}
        if g.kva is not None:
            g_map["kva"] = g.kva.volt_amperes
        if g.units != 1:
            g_map["units"] = g.units
        bft = getattr(g, "backup_fraction_typed", getattr(g, "backupFractionTyped", None))
        if bft is not None:
            g_map["backupFraction"] = bft
        g_map["mode"] = g.mode.name if hasattr(g.mode, "name") else str(g.mode)
        g_map["transfer"] = g.transfer.name if hasattr(g.transfer, "name") else str(g.transfer)
        out["generator"] = g_map

    so = getattr(s, "solar", None)
    if so is not None:
        pwp = getattr(so, "panel_wp", getattr(so, "panelWp", 550))
        dar = getattr(so, "dc_ac_ratio", getattr(so, "dcAcRatio", 1.2))
        out["solar"] = {
            "panelWp": pwp,
            "panels": so.panels,
            "dcAcRatio": dar,
        }

    b = getattr(s, "battery", None)
    if b is not None:
        ah = getattr(b, "autonomy_hours", getattr(b, "autonomyHours", 0.0))
        out["battery"] = {
            "chemistry": b.chemistry.name if hasattr(b.chemistry, "name") else str(b.chemistry),
            "autonomyHours": ah,
        }

    hi = getattr(s, "hybrid_inverter", getattr(s, "hybridInverter", None))
    if hi is not None:
        out["hybridInverter"] = hi
    return out


def _sources_from_json(json_map: Mapping[str, Any]) -> Any:
    (
        elec_sources_cls,
        gen_cls,
        solar_cls,
        bat_cls,
        gen_mode_cls,
        gen_transfer_cls,
        bat_chem_cls,
    ) = _resolve_source_classes()

    generator = None
    g = json_map.get("generator")
    if isinstance(g, Mapping):
        raw_kva = g.get("kva")
        kva = ApparentPower(float(raw_kva)) if _is_num(raw_kva) else None
        raw_units = g.get("units")
        units = math.floor(float(raw_units)) if (_is_num(raw_units) and math.isfinite(float(raw_units)) and float(raw_units) >= 1.0) else 1
        raw_bf = g.get("backupFraction")
        bf: float | None = None
        if _is_num(raw_bf):
            bff = float(raw_bf)
            if math.isfinite(bff) and 0.0 < bff <= 1.0:
                bf = bff
        mode = _enum_or(gen_mode_cls, g.get("mode"), gen_mode_cls.standby)
        transfer = _enum_or(gen_transfer_cls, g.get("transfer"), gen_transfer_cls.ats)
        try:
            generator = gen_cls(kva=kva, units=units, backupFraction=bf, mode=mode, transfer=transfer)
        except TypeError:
            generator = gen_cls(kva=kva, units=units, backup_fraction=bf, mode=mode, transfer=transfer)

    solar = None
    so = json_map.get("solar")
    if isinstance(so, Mapping):
        raw_ratio = so.get("dcAcRatio")
        raw_wp = so.get("panelWp")
        raw_n = so.get("panels")
        ratio = float(raw_ratio) if _is_num(raw_ratio) else None
        wp = float(raw_wp) if _is_num(raw_wp) else None
        n = float(raw_n) if _is_num(raw_n) else None
        panel_wp = 550 if (wp is None or not math.isfinite(wp)) else max(1, int(wp))
        panels = 0 if (n is None or not math.isfinite(n)) else max(0, int(n))
        dc_ac_ratio = ratio if (ratio is not None and math.isfinite(ratio) and ratio > 0.0) else 1.2
        try:
            solar = solar_cls(panelWp=panel_wp, panels=panels, dcAcRatio=dc_ac_ratio)
        except TypeError:
            solar = solar_cls(panel_wp=panel_wp, panels=panels, dc_ac_ratio=dc_ac_ratio)

    battery = None
    b = json_map.get("battery")
    if isinstance(b, Mapping):
        chem = _enum_or(bat_chem_cls, b.get("chemistry"), bat_chem_cls.lifepo4)
        raw_ah = b.get("autonomyHours")
        ah = float(raw_ah) if _is_num(raw_ah) else 0.0
        try:
            battery = bat_cls(chemistry=chem, autonomyHours=ah)
        except TypeError:
            battery = bat_cls(chemistry=chem, autonomy_hours=ah)

    raw_hi = json_map.get("hybridInverter")
    hi = raw_hi if isinstance(raw_hi, bool) else None
    try:
        return elec_sources_cls(generator=generator, solar=solar, battery=battery, hybridInverter=hi)
    except TypeError:
        return elec_sources_cls(generator=generator, solar=solar, battery=battery, hybrid_inverter=hi)


# ---------------------------------------------------------------------------
# ElectricalCircuit
# ---------------------------------------------------------------------------


@dataclass(frozen=True, init=False, slots=True)
class ElectricalCircuit:
    """One outgoing way (or the incomer) of a panel."""
    k_mep_provenance_key: ClassVar[str] = "mepProvenance"
    kMepProvenanceKey: ClassVar[str] = "mepProvenance"
    k_mep_parked_name_suffix: ClassVar[str] = " (source removed)"
    kMepParkedNameSuffix: ClassVar[str] = " (source removed)"

    id: str
    name: str
    role: CircuitRole
    load_w: float
    points: int
    cos_phi: float
    length: Length
    load_kind: LoadKind
    is_lighting: bool
    demand_factor: float
    motor_kw: float | None
    phases: int | None
    life_safety: bool
    cable_type: str | None
    cable_type_auto: bool
    laying: str | None
    cable_override_mm2: float | None
    breaker_override_a: Current | None
    grouping_count_override: int | None
    phase_override: PhaseLine | None
    assigned_phase: PhaseLine | None
    busbar_break_before: bool
    feeds_panel_id: str | None
    source_equipment_id: str | None
    fla_override_a: Current | None
    starter_type: StarterType | None
    load_pos: LayoutPos | None
    demand_factor_user_set: bool
    cos_phi_user_set: bool
    phases_user_set: bool
    load_kind_user_set: bool
    length_user_set: bool
    legacy_provenance: bool

    def __init__(
        self,
        id: str,
        name: str,
        role: CircuitRole = CircuitRole.branch,
        load_w: float | None = None,
        points: int = 1,
        cos_phi: float | None = None,
        length: Length = Length(0.0),
        load_kind: LoadKind | None = None,
        is_lighting: bool | None = None,
        demand_factor: float | None = None,
        motor_kw: float | None = None,
        phases: int | None = None,
        life_safety: bool | None = None,
        cable_type: str | None = None,
        cable_type_auto: bool | None = None,
        laying: str | None = None,
        cable_override_mm2: float | None = None,
        breaker_override_a: Current | None = None,
        grouping_count_override: int | None = None,
        phase_override: PhaseLine | None = None,
        assigned_phase: PhaseLine | None = None,
        busbar_break_before: bool | None = None,
        feeds_panel_id: str | None = None,
        source_equipment_id: str | None = None,
        fla_override_a: Current | None = None,
        starter_type: StarterType | None = None,
        load_pos: LayoutPos | None = None,
        demand_factor_user_set: bool | None = None,
        cos_phi_user_set: bool | None = None,
        phases_user_set: bool | None = None,
        load_kind_user_set: bool | None = None,
        length_user_set: bool | None = None,
        legacy_provenance: bool | None = None,
        *,
        loadW: float | None = None,
        cosPhi: float | None = None,
        loadKind: LoadKind | None = None,
        isLighting: bool | None = None,
        demandFactor: float | None = None,
        motorKw: float | None = None,
        lifeSafety: bool | None = None,
        cableType: str | None = None,
        cableTypeAuto: bool | None = None,
        cableOverrideMm2: float | None = None,
        breakerOverrideA: Current | None = None,
        groupingCountOverride: int | None = None,
        phaseOverride: PhaseLine | None = None,
        assignedPhase: PhaseLine | None = None,
        busbarBreakBefore: bool | None = None,
        feedsPanelId: str | None = None,
        sourceEquipmentId: str | None = None,
        flaOverrideA: Current | None = None,
        starterType: StarterType | None = None,
        loadPos: LayoutPos | None = None,
        demandFactorUserSet: bool | None = None,
        cosPhiUserSet: bool | None = None,
        phasesUserSet: bool | None = None,
        loadKindUserSet: bool | None = None,
        lengthUserSet: bool | None = None,
        legacyProvenance: bool | None = None,
    ) -> None:
        lw = loadW if loadW is not None else (load_w if load_w is not None else 0.0)
        cp = cosPhi if cosPhi is not None else (cos_phi if cos_phi is not None else 0.85)
        lk = loadKind if loadKind is not None else (load_kind if load_kind is not None else LoadKind.general)
        il = isLighting if isLighting is not None else (is_lighting if is_lighting is not None else False)
        df = demandFactor if demandFactor is not None else (demand_factor if demand_factor is not None else 1.0)
        mkw = motorKw if motorKw is not None else motor_kw
        ls = lifeSafety if lifeSafety is not None else (life_safety if life_safety is not None else False)
        ct = cableType if cableType is not None else cable_type
        cta = cableTypeAuto if cableTypeAuto is not None else (cable_type_auto if cable_type_auto is not None else False)
        comm = cableOverrideMm2 if cableOverrideMm2 is not None else cable_override_mm2
        boa = breakerOverrideA if breakerOverrideA is not None else breaker_override_a
        gco = groupingCountOverride if groupingCountOverride is not None else grouping_count_override
        po = phaseOverride if phaseOverride is not None else phase_override
        ap = assignedPhase if assignedPhase is not None else assigned_phase
        bbb = busbarBreakBefore if busbarBreakBefore is not None else (busbar_break_before if busbar_break_before is not None else False)
        fpid = feedsPanelId if feedsPanelId is not None else feeds_panel_id
        seid = sourceEquipmentId if sourceEquipmentId is not None else source_equipment_id
        flao = flaOverrideA if flaOverrideA is not None else fla_override_a
        st = starterType if starterType is not None else starter_type
        lp = loadPos if loadPos is not None else load_pos
        dfus = demandFactorUserSet if demandFactorUserSet is not None else (demand_factor_user_set if demand_factor_user_set is not None else False)
        cpus = cosPhiUserSet if cosPhiUserSet is not None else (cos_phi_user_set if cos_phi_user_set is not None else False)
        phus = phasesUserSet if phasesUserSet is not None else (phases_user_set if phases_user_set is not None else False)
        lkus = loadKindUserSet if loadKindUserSet is not None else (load_kind_user_set if load_kind_user_set is not None else False)
        lenus = lengthUserSet if lengthUserSet is not None else (length_user_set if length_user_set is not None else False)
        legp = legacyProvenance if legacyProvenance is not None else (legacy_provenance if legacy_provenance is not None else False)

        len_obj = length if isinstance(length, Length) else Length(float(length))
        boa_obj = (boa if isinstance(boa, Current) else Current(float(boa))) if boa is not None else None
        flao_obj = (flao if isinstance(flao, Current) else Current(float(flao))) if flao is not None else None

        object.__setattr__(self, "id", str(id))
        object.__setattr__(self, "name", str(name))
        object.__setattr__(self, "role", CircuitRole(role))
        object.__setattr__(self, "load_w", float(lw))
        object.__setattr__(self, "points", int(points))
        object.__setattr__(self, "cos_phi", float(cp))
        object.__setattr__(self, "length", len_obj)
        object.__setattr__(self, "load_kind", LoadKind(lk))
        object.__setattr__(self, "is_lighting", bool(il))
        object.__setattr__(self, "demand_factor", float(df))
        object.__setattr__(self, "motor_kw", float(mkw) if mkw is not None else None)
        object.__setattr__(self, "phases", int(phases) if phases is not None else None)
        object.__setattr__(self, "life_safety", bool(ls))
        object.__setattr__(self, "cable_type", str(ct.value if hasattr(ct, "value") else ct) if ct is not None else None)
        object.__setattr__(self, "cable_type_auto", bool(cta))
        object.__setattr__(self, "laying", str(laying) if laying is not None else None)
        object.__setattr__(self, "cable_override_mm2", float(comm) if comm is not None else None)
        object.__setattr__(self, "breaker_override_a", boa_obj)
        object.__setattr__(self, "grouping_count_override", int(gco) if gco is not None else None)
        object.__setattr__(self, "phase_override", PhaseLine(po) if po is not None else None)
        object.__setattr__(self, "assigned_phase", PhaseLine(ap) if ap is not None else None)
        object.__setattr__(self, "busbar_break_before", bool(bbb))
        object.__setattr__(self, "feeds_panel_id", str(fpid) if fpid is not None else None)
        object.__setattr__(self, "source_equipment_id", str(seid) if seid is not None else None)
        object.__setattr__(self, "fla_override_a", flao_obj)
        object.__setattr__(self, "starter_type", StarterType(st) if st is not None else None)
        object.__setattr__(self, "load_pos", lp)
        object.__setattr__(self, "demand_factor_user_set", bool(dfus))
        object.__setattr__(self, "cos_phi_user_set", bool(cpus))
        object.__setattr__(self, "phases_user_set", bool(phus))
        object.__setattr__(self, "load_kind_user_set", bool(lkus))
        object.__setattr__(self, "length_user_set", bool(lenus))
        object.__setattr__(self, "legacy_provenance", bool(legp))

    @property
    def loadW(self) -> float:
        return self.load_w

    @property
    def cosPhi(self) -> float:
        return self.cos_phi

    @property
    def loadKind(self) -> LoadKind:
        return self.load_kind

    @property
    def isLighting(self) -> bool:
        return self.is_lighting

    @property
    def demandFactor(self) -> float:
        return self.demand_factor

    @property
    def motorKw(self) -> float | None:
        return self.motor_kw

    @property
    def lifeSafety(self) -> bool:
        return self.life_safety

    @property
    def cableType(self) -> str | None:
        return self.cable_type

    @property
    def cableTypeAuto(self) -> bool:
        return self.cable_type_auto

    @property
    def cableOverrideMm2(self) -> float | None:
        return self.cable_override_mm2

    @property
    def breakerOverrideA(self) -> Current | None:
        return self.breaker_override_a

    @property
    def groupingCountOverride(self) -> int | None:
        return self.grouping_count_override

    @property
    def phaseOverride(self) -> PhaseLine | None:
        return self.phase_override

    @property
    def assignedPhase(self) -> PhaseLine | None:
        return self.assigned_phase

    @property
    def busbarBreakBefore(self) -> bool:
        return self.busbar_break_before

    @property
    def feedsPanelId(self) -> str | None:
        return self.feeds_panel_id

    @property
    def sourceEquipmentId(self) -> str | None:
        return self.source_equipment_id

    @property
    def flaOverrideA(self) -> Current | None:
        return self.fla_override_a

    @property
    def starterType(self) -> StarterType | None:
        return self.starter_type

    @property
    def loadPos(self) -> LayoutPos | None:
        return self.load_pos

    @property
    def demandFactorUserSet(self) -> bool:
        return self.demand_factor_user_set

    @property
    def cosPhiUserSet(self) -> bool:
        return self.cos_phi_user_set

    @property
    def phasesUserSet(self) -> bool:
        return self.phases_user_set

    @property
    def loadKindUserSet(self) -> bool:
        return self.load_kind_user_set

    @property
    def lengthUserSet(self) -> bool:
        return self.length_user_set

    @property
    def legacyProvenance(self) -> bool:
        return self.legacy_provenance

    @property
    def is_mep_provenanced(self) -> bool:
        return self.source_equipment_id is not None or self.name.endswith(self.k_mep_parked_name_suffix)

    @property
    def isMepProvenanced(self) -> bool:
        return self.is_mep_provenanced

    @property
    def is_feeder(self) -> bool:
        return self.load_kind is LoadKind.feeder or self.feeds_panel_id is not None

    @property
    def isFeeder(self) -> bool:
        return self.is_feeder

    def copy_with(
        self,
        *,
        id: str | None = None,
        name: str | None = None,
        role: CircuitRole | None = None,
        load_w: float | None = None,
        loadW: float | None = None,
        points: int | None = None,
        cos_phi: float | None = None,
        cosPhi: float | None = None,
        length: Length | None = None,
        load_kind: LoadKind | None = None,
        loadKind: LoadKind | None = None,
        is_lighting: bool | None = None,
        isLighting: bool | None = None,
        demand_factor: float | None = None,
        demandFactor: float | None = None,
        motor_kw: float | None = None,
        motorKw: float | None = None,
        clear_motor_kw: bool = False,
        clearMotorKw: bool = False,
        phases: int | None = None,
        clear_phases: bool = False,
        clearPhases: bool = False,
        life_safety: bool | None = None,
        lifeSafety: bool | None = None,
        cable_type: str | None = None,
        cableType: str | None = None,
        clear_cable_type: bool = False,
        clearCableType: bool = False,
        cable_type_auto: bool | None = None,
        cableTypeAuto: bool | None = None,
        laying: str | None = None,
        clear_laying: bool = False,
        clearLaying: bool = False,
        cable_override_mm2: float | None = None,
        cableOverrideMm2: float | None = None,
        clear_cable_override_mm2: bool = False,
        clearCableOverrideMm2: bool = False,
        breaker_override_a: Current | None = None,
        breakerOverrideA: Current | None = None,
        clear_breaker_override_a: bool = False,
        clearBreakerOverrideA: bool = False,
        grouping_count_override: int | None = None,
        groupingCountOverride: int | None = None,
        clear_grouping_count_override: bool = False,
        clearGroupingCountOverride: bool = False,
        phase_override: PhaseLine | None = None,
        phaseOverride: PhaseLine | None = None,
        clear_phase_override: bool = False,
        clearPhaseOverride: bool = False,
        assigned_phase: PhaseLine | None = None,
        assignedPhase: PhaseLine | None = None,
        clear_assigned_phase: bool = False,
        clearAssignedPhase: bool = False,
        busbar_break_before: bool | None = None,
        busbarBreakBefore: bool | None = None,
        feeds_panel_id: str | None = None,
        feedsPanelId: str | None = None,
        clear_feeds_panel_id: bool = False,
        clearFeedsPanelId: bool = False,
        source_equipment_id: str | None = None,
        sourceEquipmentId: str | None = None,
        clear_source_equipment_id: bool = False,
        clearSourceEquipmentId: bool = False,
        fla_override_a: Current | None = None,
        flaOverrideA: Current | None = None,
        clear_fla_override_a: bool = False,
        clearFlaOverrideA: bool = False,
        starter_type: StarterType | None = None,
        starterType: StarterType | None = None,
        clear_starter_type: bool = False,
        clearStarterType: bool = False,
        load_pos: LayoutPos | None = None,
        loadPos: LayoutPos | None = None,
        clear_load_pos: bool = False,
        clearLoadPos: bool = False,
        demand_factor_user_set: bool | None = None,
        demandFactorUserSet: bool | None = None,
        cos_phi_user_set: bool | None = None,
        cosPhiUserSet: bool | None = None,
        phases_user_set: bool | None = None,
        phasesUserSet: bool | None = None,
        load_kind_user_set: bool | None = None,
        loadKindUserSet: bool | None = None,
        length_user_set: bool | None = None,
        lengthUserSet: bool | None = None,
        legacy_provenance: bool | None = None,
        legacyProvenance: bool | None = None,
    ) -> ElectricalCircuit:
        lw = loadW if loadW is not None else load_w
        cp = cosPhi if cosPhi is not None else cos_phi
        lk = loadKind if loadKind is not None else load_kind
        il = isLighting if isLighting is not None else is_lighting
        df = demandFactor if demandFactor is not None else demand_factor
        mkw = motorKw if motorKw is not None else motor_kw
        ls = lifeSafety if lifeSafety is not None else life_safety
        ct = cableType if cableType is not None else cable_type
        cta = cableTypeAuto if cableTypeAuto is not None else cable_type_auto
        comm = cableOverrideMm2 if cableOverrideMm2 is not None else cable_override_mm2
        boa = breakerOverrideA if breakerOverrideA is not None else breaker_override_a
        gco = groupingCountOverride if groupingCountOverride is not None else grouping_count_override
        po = phaseOverride if phaseOverride is not None else phase_override
        ap = assignedPhase if assignedPhase is not None else assigned_phase
        bbb = busbarBreakBefore if busbarBreakBefore is not None else busbar_break_before
        fpid = feedsPanelId if feedsPanelId is not None else feeds_panel_id
        seid = sourceEquipmentId if sourceEquipmentId is not None else source_equipment_id
        flao = flaOverrideA if flaOverrideA is not None else fla_override_a
        st = starterType if starterType is not None else starter_type
        lp = loadPos if loadPos is not None else load_pos
        dfus = demandFactorUserSet if demandFactorUserSet is not None else demand_factor_user_set
        cpus = cosPhiUserSet if cosPhiUserSet is not None else cos_phi_user_set
        phus = phasesUserSet if phasesUserSet is not None else phases_user_set
        lkus = loadKindUserSet if loadKindUserSet is not None else load_kind_user_set
        lenus = lengthUserSet if lengthUserSet is not None else length_user_set
        legp = legacyProvenance if legacyProvenance is not None else legacy_provenance

        return ElectricalCircuit(
            id=self.id if id is None else id,
            name=self.name if name is None else name,
            role=self.role if role is None else role,
            load_w=self.load_w if lw is None else lw,
            points=self.points if points is None else points,
            cos_phi=self.cos_phi if cp is None else cp,
            length=self.length if length is None else length,
            load_kind=self.load_kind if lk is None else lk,
            is_lighting=self.is_lighting if il is None else il,
            demand_factor=self.demand_factor if df is None else df,
            motor_kw=None if (clear_motor_kw or clearMotorKw) else (self.motor_kw if mkw is None else mkw),
            phases=None if (clear_phases or clearPhases) else (self.phases if phases is None else phases),
            life_safety=self.life_safety if ls is None else ls,
            cable_type=None if (clear_cable_type or clearCableType) else (self.cable_type if ct is None else ct),
            cable_type_auto=self.cable_type_auto if cta is None else cta,
            laying=None if (clear_laying or clearLaying) else (self.laying if laying is None else laying),
            cable_override_mm2=None if (clear_cable_override_mm2 or clearCableOverrideMm2) else (self.cable_override_mm2 if comm is None else comm),
            breaker_override_a=None if (clear_breaker_override_a or clearBreakerOverrideA) else (self.breaker_override_a if boa is None else boa),
            grouping_count_override=None if (clear_grouping_count_override or clearGroupingCountOverride) else (self.grouping_count_override if gco is None else gco),
            phase_override=None if (clear_phase_override or clearPhaseOverride) else (self.phase_override if po is None else po),
            assigned_phase=None if (clear_assigned_phase or clearAssignedPhase) else (self.assigned_phase if ap is None else ap),
            busbar_break_before=self.busbar_break_before if bbb is None else bbb,
            feeds_panel_id=None if (clear_feeds_panel_id or clearFeedsPanelId) else (self.feeds_panel_id if fpid is None else fpid),
            source_equipment_id=None if (clear_source_equipment_id or clearSourceEquipmentId) else (self.source_equipment_id if seid is None else seid),
            fla_override_a=None if (clear_fla_override_a or clearFlaOverrideA) else (self.fla_override_a if flao is None else flao),
            starter_type=None if (clear_starter_type or clearStarterType) else (self.starter_type if st is None else st),
            load_pos=None if (clear_load_pos or clearLoadPos) else (self.load_pos if lp is None else lp),
            demand_factor_user_set=self.demand_factor_user_set if dfus is None else dfus,
            cos_phi_user_set=self.cos_phi_user_set if cpus is None else cpus,
            phases_user_set=self.phases_user_set if phus is None else phus,
            load_kind_user_set=self.load_kind_user_set if lkus is None else lkus,
            length_user_set=self.length_user_set if lenus is None else lenus,
            legacy_provenance=self.legacy_provenance if legp is None else legp,
        )

    copyWith = copy_with

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "role": self.role.name,
            "loadW": self.load_w,
        }
        if self.points != 1:
            out["points"] = self.points
        out["cosPhi"] = self.cos_phi
        out["length"] = self.length.meters
        out["loadKind"] = self.load_kind.name
        out["isLighting"] = self.is_lighting
        out["demandFactor"] = self.demand_factor
        if self.motor_kw is not None:
            out["motorKw"] = self.motor_kw
        if self.phases is not None:
            out["phases"] = self.phases
        out["lifeSafety"] = self.life_safety
        if self.cable_type is not None:
            out["cableType"] = self.cable_type
        if self.cable_type_auto:
            out["cableTypeAuto"] = True
        if self.laying is not None:
            out["laying"] = self.laying
        if self.cable_override_mm2 is not None:
            out["cableOverrideMm2"] = self.cable_override_mm2
        if self.breaker_override_a is not None:
            out["breakerOverrideA"] = self.breaker_override_a.amperes
        if self.grouping_count_override is not None:
            out["groupingCountOverride"] = self.grouping_count_override
        if self.phase_override is not None:
            out["phaseOverride"] = self.phase_override.name
        if self.assigned_phase is not None:
            out["assignedPhase"] = self.assigned_phase.name
        out["busbarBreakBefore"] = self.busbar_break_before
        if self.feeds_panel_id is not None:
            out["feedsPanelId"] = self.feeds_panel_id
        if self.source_equipment_id is not None:
            out["sourceEquipmentId"] = self.source_equipment_id
        if self.fla_override_a is not None:
            out["flaOverrideA"] = self.fla_override_a.amperes
        if self.starter_type is not None:
            out["starterType"] = self.starter_type.name
        if self.load_pos is not None:
            out["loadPos"] = self.load_pos.to_json()
        if self.demand_factor_user_set:
            out["demandFactorUserSet"] = True
        if self.cos_phi_user_set:
            out["cosPhiUserSet"] = True
        if self.phases_user_set:
            out["phasesUserSet"] = True
        if self.load_kind_user_set:
            out["loadKindUserSet"] = True
        if self.length_user_set:
            out["lengthUserSet"] = True
        if self.is_mep_provenanced and not self.legacy_provenance:
            out[self.k_mep_provenance_key] = 1
        return out

    toJson = to_json

    @staticmethod
    def from_json(json_map: Mapping[str, Any]) -> ElectricalCircuit:
        raw_id = json_map.get("id")
        raw_name = json_map.get("name")
        raw_lw = json_map.get("loadW")
        raw_pts = json_map.get("points")
        raw_cp = json_map.get("cosPhi")
        raw_len = json_map.get("length")
        raw_df = json_map.get("demandFactor")
        raw_mkw = json_map.get("motorKw")
        raw_ph = json_map.get("phases")
        raw_ct = json_map.get("cableType")
        raw_laying = json_map.get("laying")
        raw_comm = json_map.get("cableOverrideMm2")
        raw_boa = json_map.get("breakerOverrideA")
        raw_gco = json_map.get("groupingCountOverride")
        raw_fpid = json_map.get("feedsPanelId")
        raw_seid = json_map.get("sourceEquipmentId")
        raw_flao = json_map.get("flaOverrideA")
        raw_lp = json_map.get("loadPos")

        fpid: str | None = None
        if isinstance(raw_fpid, str) and raw_fpid != "":
            fpid = raw_fpid

        seid = raw_seid if isinstance(raw_seid, str) else None
        name_str = raw_name if isinstance(raw_name, str) else ""
        legacy_prov = (
            (isinstance(raw_seid, str) or (isinstance(raw_name, str) and raw_name.endswith(ElectricalCircuit.k_mep_parked_name_suffix)))
            and (ElectricalCircuit.k_mep_provenance_key not in json_map)
        )

        return ElectricalCircuit(
            id=raw_id if isinstance(raw_id, str) else "",
            name=name_str,
            role=_enum_or(CircuitRole, json_map.get("role"), CircuitRole.branch),
            load_w=float(raw_lw) if _is_num(raw_lw) else 0.0,
            points=int(raw_pts) if _is_num(raw_pts) else 1,
            cos_phi=float(raw_cp) if _is_num(raw_cp) else 0.85,
            length=Length(float(raw_len) if _is_num(raw_len) else 0.0),
            load_kind=_enum_or(LoadKind, json_map.get("loadKind"), LoadKind.general),
            is_lighting=json_map.get("isLighting") is True,
            demand_factor=float(raw_df) if _is_num(raw_df) else 1.0,
            motor_kw=float(raw_mkw) if _is_num(raw_mkw) else None,
            phases=int(raw_ph) if _is_num(raw_ph) else None,
            life_safety=json_map.get("lifeSafety") is True,
            cable_type=raw_ct if isinstance(raw_ct, str) else None,
            cable_type_auto=json_map.get("cableTypeAuto") is True,
            laying=raw_laying if isinstance(raw_laying, str) else None,
            cable_override_mm2=float(raw_comm) if _is_num(raw_comm) else None,
            breaker_override_a=Current(float(raw_boa)) if _is_num(raw_boa) else None,
            grouping_count_override=int(raw_gco) if _is_num(raw_gco) else None,
            phase_override=_enum_or_null(PhaseLine, json_map.get("phaseOverride")),
            assigned_phase=_enum_or_null(PhaseLine, json_map.get("assignedPhase")),
            busbar_break_before=json_map.get("busbarBreakBefore") is True,
            feeds_panel_id=fpid,
            source_equipment_id=seid,
            fla_override_a=Current(float(raw_flao)) if _is_num(raw_flao) else None,
            starter_type=_enum_or_null(StarterType, json_map.get("starterType")),
            load_pos=LayoutPos.from_json(raw_lp) if isinstance(raw_lp, Mapping) else None,
            demand_factor_user_set=json_map.get("demandFactorUserSet") is True,
            cos_phi_user_set=json_map.get("cosPhiUserSet") is True,
            phases_user_set=json_map.get("phasesUserSet") is True,
            load_kind_user_set=json_map.get("loadKindUserSet") is True,
            length_user_set=json_map.get("lengthUserSet") is True,
            legacy_provenance=legacy_prov,
        )

    fromJson = from_json


# ---------------------------------------------------------------------------
# ElectricalPanel
# ---------------------------------------------------------------------------


@dataclass(frozen=True, init=False, slots=True)
class ElectricalPanel:
    """A distribution panel / board."""
    id: str
    name: str
    tag: str | None
    system: ElectricalSystem
    voltage: Voltage
    ambient_temp_c: float
    ground_temp_c: float
    depth_m: float
    install_method: CableInstallMethod
    insulation: ConductorInsulation
    material: ConductorMaterial
    grouping_count: int
    diversity_factor: float
    occupancy: str | None
    source_type: PanelSource
    fed_by_circuit_id: str | None
    essential: bool
    service_entrance: bool | None
    ups_backed: bool
    submeter: bool
    heat_w: Power | None
    x: float | None
    y: float | None
    layout_pos: LayoutPos | None
    floor_index: int | None
    headroom: HeadroomSpec | None
    diversity_library_id: str | None
    circuits: list[ElectricalCircuit]

    def __init__(
        self,
        id: str,
        name: str,
        tag: str | None = None,
        system: ElectricalSystem = ElectricalSystem.threePhase,
        voltage: Voltage = Voltage(400.0),
        ambient_temp_c: float | None = None,
        ground_temp_c: float | None = None,
        depth_m: float | None = None,
        install_method: CableInstallMethod | None = None,
        insulation: ConductorInsulation = ConductorInsulation.pvc,
        material: ConductorMaterial = ConductorMaterial.copper,
        grouping_count: int | None = None,
        diversity_factor: float | None = None,
        occupancy: str | None = None,
        source_type: PanelSource | None = None,
        fed_by_circuit_id: str | None = None,
        essential: bool = False,
        service_entrance: bool | None = None,
        ups_backed: bool | None = None,
        submeter: bool = False,
        heat_w: Power | None = None,
        x: float | None = None,
        y: float | None = None,
        layout_pos: LayoutPos | None = None,
        floor_index: int | None = None,
        headroom: HeadroomSpec | None = None,
        diversity_library_id: str | None = None,
        circuits: Sequence[ElectricalCircuit] = (),
        *,
        ambientTempC: float | None = None,
        groundTempC: float | None = None,
        depthM: float | None = None,
        installMethod: CableInstallMethod | None = None,
        groupingCount: int | None = None,
        diversityFactor: float | None = None,
        sourceType: PanelSource | None = None,
        fedByCircuitId: str | None = None,
        serviceEntrance: bool | None = None,
        upsBacked: bool | None = None,
        heatW: Power | None = None,
        layoutPos: LayoutPos | None = None,
        floorIndex: int | None = None,
        diversityLibraryId: str | None = None,
    ) -> None:
        atc = ambientTempC if ambientTempC is not None else (ambient_temp_c if ambient_temp_c is not None else 30.0)
        gtc = groundTempC if groundTempC is not None else (ground_temp_c if ground_temp_c is not None else 20.0)
        dm = depthM if depthM is not None else (depth_m if depth_m is not None else 0.5)
        im = installMethod if installMethod is not None else (install_method if install_method is not None else CableInstallMethod.conduit)
        gc = groupingCount if groupingCount is not None else (grouping_count if grouping_count is not None else 1)
        df = diversityFactor if diversityFactor is not None else (diversity_factor if diversity_factor is not None else 1.0)
        st = sourceType if sourceType is not None else (source_type if source_type is not None else PanelSource.utility)
        fb = fedByCircuitId if fedByCircuitId is not None else fed_by_circuit_id
        se = serviceEntrance if serviceEntrance is not None else service_entrance
        ub = upsBacked if upsBacked is not None else (ups_backed if ups_backed is not None else False)
        hw = heatW if heatW is not None else heat_w
        lp = layoutPos if layoutPos is not None else layout_pos
        fi = floorIndex if floorIndex is not None else floor_index
        dlid = diversityLibraryId if diversityLibraryId is not None else diversity_library_id

        v_obj = voltage if isinstance(voltage, Voltage) else Voltage(float(voltage))
        hw_obj = (hw if isinstance(hw, Power) else Power(float(hw))) if hw is not None else None

        object.__setattr__(self, "id", str(id))
        object.__setattr__(self, "name", str(name))
        object.__setattr__(self, "tag", str(tag) if tag is not None else None)
        object.__setattr__(self, "system", ElectricalSystem(system))
        object.__setattr__(self, "voltage", v_obj)
        object.__setattr__(self, "ambient_temp_c", float(atc))
        object.__setattr__(self, "ground_temp_c", float(gtc))
        object.__setattr__(self, "depth_m", float(dm))
        object.__setattr__(self, "install_method", CableInstallMethod(im))
        object.__setattr__(self, "insulation", ConductorInsulation(insulation))
        object.__setattr__(self, "material", ConductorMaterial(material))
        object.__setattr__(self, "grouping_count", int(gc))
        object.__setattr__(self, "diversity_factor", float(df))
        object.__setattr__(self, "occupancy", str(occupancy) if occupancy is not None else None)
        object.__setattr__(self, "source_type", PanelSource(st))
        object.__setattr__(self, "fed_by_circuit_id", str(fb) if fb is not None else None)
        object.__setattr__(self, "essential", bool(essential))
        object.__setattr__(self, "service_entrance", bool(se) if se is not None else None)
        object.__setattr__(self, "ups_backed", bool(ub))
        object.__setattr__(self, "submeter", bool(submeter))
        object.__setattr__(self, "heat_w", hw_obj)
        object.__setattr__(self, "x", float(x) if x is not None else None)
        object.__setattr__(self, "y", float(y) if y is not None else None)
        object.__setattr__(self, "layout_pos", lp)
        object.__setattr__(self, "floor_index", int(fi) if fi is not None else None)
        object.__setattr__(self, "headroom", headroom)
        object.__setattr__(self, "diversity_library_id", str(dlid) if dlid is not None else None)
        object.__setattr__(self, "circuits", list(circuits))

    @property
    def ambientTempC(self) -> float:
        return self.ambient_temp_c

    @property
    def groundTempC(self) -> float:
        return self.ground_temp_c

    @property
    def depthM(self) -> float:
        return self.depth_m

    @property
    def installMethod(self) -> CableInstallMethod:
        return self.install_method

    @property
    def groupingCount(self) -> int:
        return self.grouping_count

    @property
    def diversityFactor(self) -> float:
        return self.diversity_factor

    @property
    def sourceType(self) -> PanelSource:
        return self.source_type

    @property
    def fedByCircuitId(self) -> str | None:
        return self.fed_by_circuit_id

    @property
    def serviceEntrance(self) -> bool | None:
        return self.service_entrance

    @property
    def upsBacked(self) -> bool:
        return self.ups_backed

    @property
    def heatW(self) -> Power | None:
        return self.heat_w

    @property
    def layoutPos(self) -> LayoutPos | None:
        return self.layout_pos

    @property
    def floorIndex(self) -> int | None:
        return self.floor_index

    @property
    def diversityLibraryId(self) -> str | None:
        return self.diversity_library_id

    def copy_with(
        self,
        *,
        id: str | None = None,
        name: str | None = None,
        tag: str | None = None,
        clear_tag: bool = False,
        clearTag: bool = False,
        system: ElectricalSystem | None = None,
        voltage: Voltage | None = None,
        ambient_temp_c: float | None = None,
        ambientTempC: float | None = None,
        ground_temp_c: float | None = None,
        groundTempC: float | None = None,
        depth_m: float | None = None,
        depthM: float | None = None,
        install_method: CableInstallMethod | None = None,
        installMethod: CableInstallMethod | None = None,
        insulation: ConductorInsulation | None = None,
        material: ConductorMaterial | None = None,
        grouping_count: int | None = None,
        groupingCount: int | None = None,
        diversity_factor: float | None = None,
        diversityFactor: float | None = None,
        occupancy: str | None = None,
        source_type: PanelSource | None = None,
        sourceType: PanelSource | None = None,
        fed_by_circuit_id: str | None = None,
        fedByCircuitId: str | None = None,
        clear_fed_by_circuit_id: bool = False,
        clearFedByCircuitId: bool = False,
        essential: bool | None = None,
        service_entrance: bool | None = None,
        serviceEntrance: bool | None = None,
        clear_service_entrance: bool = False,
        clearServiceEntrance: bool = False,
        ups_backed: bool | None = None,
        upsBacked: bool | None = None,
        submeter: bool | None = None,
        heat_w: Power | None = None,
        heatW: Power | None = None,
        x: float | None = None,
        y: float | None = None,
        clear_position: bool = False,
        clearPosition: bool = False,
        layout_pos: LayoutPos | None = None,
        layoutPos: LayoutPos | None = None,
        clear_layout_pos: bool = False,
        clearLayoutPos: bool = False,
        floor_index: int | None = None,
        floorIndex: int | None = None,
        clear_floor_index: bool = False,
        clearFloorIndex: bool = False,
        headroom: HeadroomSpec | None = None,
        clear_headroom: bool = False,
        clearHeadroom: bool = False,
        diversity_library_id: str | None = None,
        diversityLibraryId: str | None = None,
        clear_diversity_library_id: bool = False,
        clearDiversityLibraryId: bool = False,
        circuits: Sequence[ElectricalCircuit] | None = None,
    ) -> ElectricalPanel:
        atc = ambientTempC if ambientTempC is not None else ambient_temp_c
        gtc = groundTempC if groundTempC is not None else ground_temp_c
        dm = depthM if depthM is not None else depth_m
        im = installMethod if installMethod is not None else install_method
        gc = groupingCount if groupingCount is not None else grouping_count
        df = diversityFactor if diversityFactor is not None else diversity_factor
        st = sourceType if sourceType is not None else source_type
        fb = fedByCircuitId if fedByCircuitId is not None else fed_by_circuit_id
        se = serviceEntrance if serviceEntrance is not None else service_entrance
        ub = upsBacked if upsBacked is not None else ups_backed
        hw = heatW if heatW is not None else heat_w
        lp = layoutPos if layoutPos is not None else layout_pos
        fi = floorIndex if floorIndex is not None else floor_index
        dlid = diversityLibraryId if diversityLibraryId is not None else diversity_library_id

        return ElectricalPanel(
            id=self.id if id is None else id,
            name=self.name if name is None else name,
            tag=None if (clear_tag or clearTag) else (self.tag if tag is None else tag),
            system=self.system if system is None else system,
            voltage=self.voltage if voltage is None else voltage,
            ambient_temp_c=self.ambient_temp_c if atc is None else atc,
            ground_temp_c=self.ground_temp_c if gtc is None else gtc,
            depth_m=self.depth_m if dm is None else dm,
            install_method=self.install_method if im is None else im,
            insulation=self.insulation if insulation is None else insulation,
            material=self.material if material is None else material,
            grouping_count=self.grouping_count if gc is None else gc,
            diversity_factor=self.diversity_factor if df is None else df,
            occupancy=self.occupancy if occupancy is None else occupancy,
            source_type=self.source_type if st is None else st,
            fed_by_circuit_id=None if (clear_fed_by_circuit_id or clearFedByCircuitId) else (self.fed_by_circuit_id if fb is None else fb),
            essential=self.essential if essential is None else essential,
            service_entrance=None if (clear_service_entrance or clearServiceEntrance) else (self.service_entrance if se is None else se),
            ups_backed=self.ups_backed if ub is None else ub,
            submeter=self.submeter if submeter is None else submeter,
            heat_w=self.heat_w if hw is None else hw,
            x=None if (clear_position or clearPosition) else (self.x if x is None else x),
            y=None if (clear_position or clearPosition) else (self.y if y is None else y),
            layout_pos=None if (clear_layout_pos or clearLayoutPos) else (self.layout_pos if lp is None else lp),
            floor_index=None if (clear_floor_index or clearFloorIndex) else (self.floor_index if fi is None else fi),
            headroom=None if (clear_headroom or clearHeadroom) else (self.headroom if headroom is None else headroom),
            diversity_library_id=None if (clear_diversity_library_id or clearDiversityLibraryId) else (self.diversity_library_id if dlid is None else dlid),
            circuits=self.circuits if circuits is None else list(circuits),
        )

    copyWith = copy_with

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
        }
        if self.tag is not None:
            out["tag"] = self.tag
        out["system"] = self.system.name
        out["voltage"] = self.voltage.volts
        out["ambientTempC"] = self.ambient_temp_c
        out["groundTempC"] = self.ground_temp_c
        out["depthM"] = self.depth_m
        out["installMethod"] = self.install_method.name
        out["insulation"] = self.insulation.name
        out["material"] = self.material.name
        out["groupingCount"] = self.grouping_count
        out["diversityFactor"] = self.diversity_factor
        if self.occupancy is not None:
            out["occupancy"] = self.occupancy
        out["sourceType"] = self.source_type.name
        if self.fed_by_circuit_id is not None:
            out["fedByCircuitId"] = self.fed_by_circuit_id
        out["essential"] = self.essential
        if self.service_entrance is not None:
            out["serviceEntrance"] = self.service_entrance
        out["upsBacked"] = self.ups_backed
        out["submeter"] = self.submeter
        if self.heat_w is not None:
            out["heatW"] = self.heat_w.watts
        if self.x is not None:
            out["x"] = self.x
        if self.y is not None:
            out["y"] = self.y
        if self.layout_pos is not None:
            out["layoutPos"] = self.layout_pos.to_json()
        if self.floor_index is not None:
            out["floorIndex"] = self.floor_index
        if self.headroom is not None:
            out["headroom"] = self.headroom.to_json()
        if self.diversity_library_id is not None:
            out["diversityLibraryId"] = self.diversity_library_id
        out["circuits"] = [c.to_json() for c in self.circuits]
        return out

    toJson = to_json

    @staticmethod
    def from_json(json_map: Mapping[str, Any]) -> ElectricalPanel:
        raw_id = json_map.get("id")
        raw_name = json_map.get("name")
        raw_tag = json_map.get("tag")
        raw_v = json_map.get("voltage")
        raw_atc = json_map.get("ambientTempC")
        raw_gtc = json_map.get("groundTempC")
        raw_dm = json_map.get("depthM")
        raw_gc = json_map.get("groupingCount")
        raw_df = json_map.get("diversityFactor")
        raw_occ = json_map.get("occupancy")
        raw_fb = json_map.get("fedByCircuitId")
        raw_se = json_map.get("serviceEntrance")
        raw_hw = json_map.get("heatW")
        raw_x = json_map.get("x")
        raw_y = json_map.get("y")
        raw_lp = json_map.get("layoutPos")
        raw_fi = json_map.get("floorIndex")
        raw_hr = json_map.get("headroom")
        raw_dlid = json_map.get("diversityLibraryId")
        raw_circuits = json_map.get("circuits")

        circuits_list = (
            [ElectricalCircuit.from_json(c) for c in raw_circuits if isinstance(c, Mapping)]
            if isinstance(raw_circuits, list)
            else []
        )

        return ElectricalPanel(
            id=raw_id if isinstance(raw_id, str) else "",
            name=raw_name if isinstance(raw_name, str) else "",
            tag=raw_tag if isinstance(raw_tag, str) else None,
            system=_enum_or(ElectricalSystem, json_map.get("system"), ElectricalSystem.threePhase),
            voltage=Voltage(float(raw_v) if _is_num(raw_v) else 400.0),
            ambient_temp_c=float(raw_atc) if _is_num(raw_atc) else 30.0,
            ground_temp_c=float(raw_gtc) if _is_num(raw_gtc) else 20.0,
            depth_m=float(raw_dm) if _is_num(raw_dm) else 0.5,
            install_method=_enum_or(CableInstallMethod, json_map.get("installMethod"), CableInstallMethod.conduit),
            insulation=_enum_or(ConductorInsulation, json_map.get("insulation"), ConductorInsulation.pvc),
            material=_enum_or(ConductorMaterial, json_map.get("material"), ConductorMaterial.copper),
            grouping_count=int(raw_gc) if _is_num(raw_gc) else 1,
            diversity_factor=float(raw_df) if _is_num(raw_df) else 1.0,
            occupancy=raw_occ if isinstance(raw_occ, str) else None,
            source_type=_enum_or(PanelSource, json_map.get("sourceType"), PanelSource.utility),
            fed_by_circuit_id=raw_fb if isinstance(raw_fb, str) else None,
            essential=json_map.get("essential") is True,
            service_entrance=raw_se if isinstance(raw_se, bool) else None,
            ups_backed=json_map.get("upsBacked") is True,
            submeter=json_map.get("submeter") is True,
            heat_w=Power(float(raw_hw)) if _is_num(raw_hw) else None,
            x=float(raw_x) if _is_num(raw_x) else None,
            y=float(raw_y) if _is_num(raw_y) else None,
            layout_pos=LayoutPos.from_json(raw_lp) if isinstance(raw_lp, Mapping) else None,
            floor_index=int(raw_fi) if (_is_num(raw_fi) and float(raw_fi) >= 0.0) else None,
            headroom=HeadroomSpec.from_json(raw_hr) if isinstance(raw_hr, Mapping) else None,
            diversity_library_id=raw_dlid if isinstance(raw_dlid, str) else None,
            circuits=circuits_list,
        )

    fromJson = from_json


# ---------------------------------------------------------------------------
# ElectricalProject
# ---------------------------------------------------------------------------


@dataclass(frozen=True, init=False, slots=True)
class ElectricalProject:
    """A whole project (building) — panels, earthing system, supply & distributed sources."""
    id: str
    name: str
    panels: list[ElectricalPanel]
    earthing_system: EarthingSystem
    sources: Any | None
    dual_transformer: bool
    occupancy: str | None
    soil_resistivity_ohm_m: float | None
    ground_flash_density: float | None
    external_lps: bool
    overhead_supply: bool
    building_length_m: float | None
    building_width_m: float | None
    building_height_m: float | None
    origin_fault_level_a: Current | None
    busbar_clearing_time_s: float | None
    capacitor_bank_kvar: float | None
    transformer_kva: ApparentPower | None
    supply_kind: SupplyKind
    supply_capacity_va: ApparentPower | None
    transformer_units: int | None

    def __init__(
        self,
        id: str = "",
        name: str = "",
        panels: Sequence[ElectricalPanel] = (),
        earthing_system: EarthingSystem | None = None,
        sources: Any | None = None,
        dual_transformer: bool | None = None,
        occupancy: str | None = None,
        soil_resistivity_ohm_m: float | None = None,
        ground_flash_density: float | None = None,
        external_lps: bool | None = None,
        overhead_supply: bool | None = None,
        building_length_m: float | None = None,
        building_width_m: float | None = None,
        building_height_m: float | None = None,
        origin_fault_level_a: Current | None = None,
        busbar_clearing_time_s: float | None = None,
        capacitor_bank_kvar: float | None = None,
        transformer_kva: ApparentPower | None = None,
        supply_kind: SupplyKind | None = None,
        supply_capacity_va: ApparentPower | None = None,
        transformer_units: int | None = None,
        *,
        earthingSystem: EarthingSystem | None = None,
        dualTransformer: bool | None = None,
        soilResistivityOhmM: float | None = None,
        groundFlashDensity: float | None = None,
        externalLps: bool | None = None,
        overheadSupply: bool | None = None,
        buildingLengthM: float | None = None,
        buildingWidthM: float | None = None,
        buildingHeightM: float | None = None,
        originFaultLevelA: Current | None = None,
        busbarClearingTimeS: float | None = None,
        capacitorBankKvar: float | None = None,
        transformerKva: ApparentPower | None = None,
        supplyKind: SupplyKind | None = None,
        supplyCapacityVa: ApparentPower | None = None,
        transformerUnits: int | None = None,
    ) -> None:
        es = earthingSystem if earthingSystem is not None else (earthing_system if earthing_system is not None else EarthingSystem.tnCs)
        dt = dualTransformer if dualTransformer is not None else (dual_transformer if dual_transformer is not None else False)
        sr = soilResistivityOhmM if soilResistivityOhmM is not None else soil_resistivity_ohm_m
        gfd = groundFlashDensity if groundFlashDensity is not None else ground_flash_density
        elps = externalLps if externalLps is not None else (external_lps if external_lps is not None else False)
        ohs = overheadSupply if overheadSupply is not None else (overhead_supply if overhead_supply is not None else False)
        bl = buildingLengthM if buildingLengthM is not None else building_length_m
        bw = buildingWidthM if buildingWidthM is not None else building_width_m
        bh = buildingHeightM if buildingHeightM is not None else building_height_m
        ofl = originFaultLevelA if originFaultLevelA is not None else origin_fault_level_a
        bct = busbarClearingTimeS if busbarClearingTimeS is not None else busbar_clearing_time_s
        cbk = capacitorBankKvar if capacitorBankKvar is not None else capacitor_bank_kvar
        tkva = transformerKva if transformerKva is not None else transformer_kva
        sk = supplyKind if supplyKind is not None else (supply_kind if supply_kind is not None else SupplyKind.pln)
        scva = supplyCapacityVa if supplyCapacityVa is not None else supply_capacity_va
        tu = transformerUnits if transformerUnits is not None else transformer_units

        ofl_obj = (ofl if isinstance(ofl, Current) else Current(float(ofl))) if ofl is not None else None
        tkva_obj = (tkva if isinstance(tkva, ApparentPower) else ApparentPower(float(tkva))) if tkva is not None else None
        scva_obj = (scva if isinstance(scva, ApparentPower) else ApparentPower(float(scva))) if scva is not None else None

        object.__setattr__(self, "id", str(id))
        object.__setattr__(self, "name", str(name))
        object.__setattr__(self, "panels", list(panels))
        object.__setattr__(self, "earthing_system", EarthingSystem(es))
        object.__setattr__(self, "sources", sources)
        object.__setattr__(self, "dual_transformer", bool(dt))
        object.__setattr__(self, "occupancy", str(occupancy) if occupancy is not None else None)
        object.__setattr__(self, "soil_resistivity_ohm_m", float(sr) if sr is not None else None)
        object.__setattr__(self, "ground_flash_density", float(gfd) if gfd is not None else None)
        object.__setattr__(self, "external_lps", bool(elps))
        object.__setattr__(self, "overhead_supply", bool(ohs))
        object.__setattr__(self, "building_length_m", float(bl) if bl is not None else None)
        object.__setattr__(self, "building_width_m", float(bw) if bw is not None else None)
        object.__setattr__(self, "building_height_m", float(bh) if bh is not None else None)
        object.__setattr__(self, "origin_fault_level_a", ofl_obj)
        object.__setattr__(self, "busbar_clearing_time_s", float(bct) if bct is not None else None)
        object.__setattr__(self, "capacitor_bank_kvar", float(cbk) if cbk is not None else None)
        object.__setattr__(self, "transformer_kva", tkva_obj)
        object.__setattr__(self, "supply_kind", SupplyKind(sk))
        object.__setattr__(self, "supply_capacity_va", scva_obj)
        object.__setattr__(self, "transformer_units", int(tu) if tu is not None else None)

    @property
    def earthingSystem(self) -> EarthingSystem:
        return self.earthing_system

    @property
    def dualTransformer(self) -> bool:
        return self.dual_transformer

    @property
    def soilResistivityOhmM(self) -> float | None:
        return self.soil_resistivity_ohm_m

    @property
    def groundFlashDensity(self) -> float | None:
        return self.ground_flash_density

    @property
    def externalLps(self) -> bool:
        return self.external_lps

    @property
    def overheadSupply(self) -> bool:
        return self.overhead_supply

    @property
    def buildingLengthM(self) -> float | None:
        return self.building_length_m

    @property
    def buildingWidthM(self) -> float | None:
        return self.building_width_m

    @property
    def buildingHeightM(self) -> float | None:
        return self.building_height_m

    @property
    def originFaultLevelA(self) -> Current | None:
        return self.origin_fault_level_a

    @property
    def busbarClearingTimeS(self) -> float | None:
        return self.busbar_clearing_time_s

    @property
    def capacitorBankKvar(self) -> float | None:
        return self.capacitor_bank_kvar

    @property
    def transformerKva(self) -> ApparentPower | None:
        return self.transformer_kva

    @property
    def supplyKind(self) -> SupplyKind:
        return self.supply_kind

    @property
    def supplyCapacityVa(self) -> ApparentPower | None:
        return self.supply_capacity_va

    @property
    def transformerUnits(self) -> int | None:
        return self.transformer_units

    def with_panels(self, panels: Sequence[ElectricalPanel]) -> ElectricalProject:
        return ElectricalProject(
            id=self.id,
            name=self.name,
            panels=list(panels),
            earthing_system=self.earthing_system,
            sources=self.sources,
            dual_transformer=self.dual_transformer,
            occupancy=self.occupancy,
            soil_resistivity_ohm_m=self.soil_resistivity_ohm_m,
            ground_flash_density=self.ground_flash_density,
            external_lps=self.external_lps,
            overhead_supply=self.overhead_supply,
            building_length_m=self.building_length_m,
            building_width_m=self.building_width_m,
            building_height_m=self.building_height_m,
            origin_fault_level_a=self.origin_fault_level_a,
            busbar_clearing_time_s=self.busbar_clearing_time_s,
            capacitor_bank_kvar=self.capacitor_bank_kvar,
            transformer_kva=self.transformer_kva,
            supply_kind=self.supply_kind,
            supply_capacity_va=self.supply_capacity_va,
            transformer_units=self.transformer_units,
        )

    withPanels = with_panels

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "earthingSystem": self.earthing_system.name,
        }
        if self.sources is not None:
            out["sources"] = _sources_to_json(self.sources)
        out["dualTransformer"] = self.dual_transformer
        if self.occupancy is not None:
            out["occupancy"] = self.occupancy
        if self.soil_resistivity_ohm_m is not None:
            out["soilResistivityOhmM"] = self.soil_resistivity_ohm_m
        if self.ground_flash_density is not None:
            out["groundFlashDensity"] = self.ground_flash_density
        out["externalLps"] = self.external_lps
        out["overheadSupply"] = self.overhead_supply
        if self.building_length_m is not None:
            out["buildingLengthM"] = self.building_length_m
        if self.building_width_m is not None:
            out["buildingWidthM"] = self.building_width_m
        if self.building_height_m is not None:
            out["buildingHeightM"] = self.building_height_m
        if self.origin_fault_level_a is not None:
            out["originFaultLevelA"] = self.origin_fault_level_a.amperes
        if self.busbar_clearing_time_s is not None:
            out["busbarClearingTimeS"] = self.busbar_clearing_time_s
        if self.capacitor_bank_kvar is not None:
            out["capacitorBankKvar"] = self.capacitor_bank_kvar
        if self.transformer_kva is not None:
            out["transformerKva"] = self.transformer_kva.volt_amperes
        if self.supply_kind is not SupplyKind.pln:
            out["supplyKind"] = self.supply_kind.name
        if self.supply_capacity_va is not None:
            out["supplyCapacityVa"] = self.supply_capacity_va.volt_amperes
        if self.transformer_units is not None:
            out["transformerUnits"] = self.transformer_units
        out["panels"] = [p.to_json() for p in self.panels]
        return out

    toJson = to_json

    @staticmethod
    def from_json(json_map: Mapping[str, Any]) -> ElectricalProject:
        raw_id = json_map.get("id")
        raw_name = json_map.get("name")
        raw_sources = json_map.get("sources")
        raw_occ = json_map.get("occupancy")
        raw_sr = json_map.get("soilResistivityOhmM")
        raw_gfd = json_map.get("groundFlashDensity")
        raw_bl = json_map.get("buildingLengthM")
        raw_bw = json_map.get("buildingWidthM")
        raw_bh = json_map.get("buildingHeightM")
        raw_ofl = json_map.get("originFaultLevelA")
        raw_bct = json_map.get("busbarClearingTimeS")
        raw_cbk = json_map.get("capacitorBankKvar")
        raw_tkva = json_map.get("transformerKva")
        raw_scva = json_map.get("supplyCapacityVa")
        raw_panels = json_map.get("panels")

        panels_list = (
            [ElectricalPanel.from_json(p) for p in raw_panels if isinstance(p, Mapping)]
            if isinstance(raw_panels, list)
            else []
        )

        return ElectricalProject(
            id=raw_id if isinstance(raw_id, str) else "",
            name=raw_name if isinstance(raw_name, str) else "",
            earthing_system=_enum_or(EarthingSystem, json_map.get("earthingSystem"), EarthingSystem.tnCs),
            sources=_sources_from_json(raw_sources) if isinstance(raw_sources, Mapping) else None,
            dual_transformer=json_map.get("dualTransformer") is True,
            occupancy=raw_occ if isinstance(raw_occ, str) else None,
            soil_resistivity_ohm_m=float(raw_sr) if _is_num(raw_sr) else None,
            ground_flash_density=float(raw_gfd) if _is_num(raw_gfd) else None,
            external_lps=json_map.get("externalLps") is True,
            overhead_supply=json_map.get("overheadSupply") is True,
            building_length_m=float(raw_bl) if _is_num(raw_bl) else None,
            building_width_m=float(raw_bw) if _is_num(raw_bw) else None,
            building_height_m=float(raw_bh) if _is_num(raw_bh) else None,
            origin_fault_level_a=Current(float(raw_ofl)) if _is_num(raw_ofl) else None,
            busbar_clearing_time_s=float(raw_bct) if _is_num(raw_bct) else None,
            capacitor_bank_kvar=float(raw_cbk) if _is_num(raw_cbk) else None,
            transformer_kva=ApparentPower(float(raw_tkva)) if _is_num(raw_tkva) else None,
            supply_kind=_enum_or(SupplyKind, json_map.get("supplyKind"), SupplyKind.pln),
            supply_capacity_va=ApparentPower(float(raw_scva)) if _is_num(raw_scva) else None,
            transformer_units=_sections_or_null(json_map.get("transformerUnits")),
            panels=panels_list,
        )

    fromJson = from_json
