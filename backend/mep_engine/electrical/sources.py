"""Distributed energy sources for the electrical domain — generator, solar PV, and battery bank.

Ported verbatim from packages/mechx_engine/lib/electrical/sources.dart.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import math
from typing import Any, Iterator

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.profile import _DartStrEnum
from ..units import ApparentPower, Energy, Power
from .sizing import _dart_round, _fmt, round_to

# ===========================================================================
# Reference data (local // VERIFY constants)
# ===========================================================================

# Standard genset apparent-power ratings (kVA). // VERIFY — typical market ladder.
k_generator_kva: tuple[float, ...] = (
    10.0, 15.0, 20.0, 25.0, 33.0, 40.0, 50.0, 65.0, 82.0, 100.0, 125.0, 150.0,
    200.0, 250.0, 300.0, 350.0, 400.0, 500.0, 650.0, 800.0, 1000.0, 1250.0,
    1500.0, 2000.0, 2500.0,
)

# Typical genset power factor. // VERIFY — datasheet value.
k_generator_pf: float = 0.8

# Diesel specific fuel consumption (litres per kWh) at ~75% loading. // VERIFY.
k_genset_sfc_l_per_kwh: float = 0.25

# Standard day-tank runtime target (hours). // VERIFY.
k_genset_day_tank_hours: float = 8.0


def select_generator_kva(required: ApparentPower) -> ApparentPower:
    """Smallest standard genset (kVA) covering a required apparent power."""
    req_kva = required.in_kilovolt_amperes
    for k in k_generator_kva:
        if k >= req_kva:
            return ApparentPower.kilovolt_amperes(k)
    return ApparentPower.kilovolt_amperes(k_generator_kva[-1])


@dual_dataclass
class SelectedGeneratorUnits:
    """Named record ({ApparentPower unitKva, int units})."""
    unit_kva: ApparentPower
    units: int

    def __iter__(self) -> Iterator[ApparentPower | int]:
        yield self.unit_kva
        yield self.units


def select_generator_units(required: ApparentPower) -> SelectedGeneratorUnits:
    """Genset rating + parallel-set count covering required."""
    req_kva = required.in_kilovolt_amperes
    top = k_generator_kva[-1]
    if req_kva <= top:
        return SelectedGeneratorUnits(unit_kva=select_generator_kva(required), units=1)
    n = math.ceil(req_kva / top)
    return SelectedGeneratorUnits(
        unit_kva=select_generator_kva(ApparentPower.kilovolt_amperes(req_kva / n)),
        units=n,
    )


# ------------------------------ Genset dip ---------------------------------

# Backlog B-5 — alternator sub-transient (X''d) and transient (X'd) reactances (p.u.).
# // VERIFY — secondarySource: IEC 60034-4 / alternator datasheet.
k_alternator_subtransient_xd_pu: float = 0.12
k_alternator_transient_xd_pu: float = 0.15

# Maximum permissible MOMENTARY terminal-voltage dip during motor starting (%).
# // VERIFY — ISO 8528-5 transient-deviation class.
k_max_start_voltage_dip_pct: float = 25.0

# Effective combined motor eta*pf converting shaft kW -> electrical kVA. // VERIFY.
k_motor_kva_from_kw_factor: float = 0.8

# Round 42 — starting-kVA multiples aligned with control/starting.dart startingProfiles.
k_start_kva_multiple: dict[str, float] = {
    "DOL": 6.5,
    "STAR_DELTA": 2.2,
    "SOFT_STARTER": 3.0,
    "VFD": 1.5,
    "REVERSING": 6.5,
    "PUMP": 6.5,
    "ATS": 6.5,
}

k_default_start_kva_multiple: float = 6.5


def start_kva_multiple(starter_type: str | None) -> float:
    """Starting-kVA multiple of running kVA for a starter method (case-insensitive)."""
    if starter_type is None:
        return k_default_start_kva_multiple
    key = starter_type.strip().upper()
    return k_start_kva_multiple.get(key, k_default_start_kva_multiple)


def motor_running_kva(shaft_power: Power) -> ApparentPower:
    """Motor running (full-load) apparent power from rated shaft power (kVA ~= kW / 0.8)."""
    kw = shaft_power.in_kilo_watts
    if not (kw > 0.0):
        return ApparentPower(0.0)
    return ApparentPower.kilovolt_amperes(kw / k_motor_kva_from_kw_factor)


# ---------------------------------- Solar ----------------------------------

k_pv_panel_default_wp: int = 550
k_pv_vmp: float = 41.7
k_pv_voc: float = 49.5
k_mppt_vmin: float = 200.0
k_mppt_vmax: float = 850.0
k_max_system_voltage: float = 1000.0
k_voc_cold_factor: float = 1.15
k_peak_sun_hours: float = 4.8
k_pv_performance_ratio: float = 0.8
k_dc_ac_ratio: float = 1.2

k_inverter_kw: tuple[float, ...] = (
    3.0, 5.0, 8.0, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 60.0, 80.0,
    100.0, 125.0, 150.0, 200.0, 250.0,
)


def select_inverter_kw(required: Power) -> Power:
    """Smallest standard inverter (kW) covering a required power."""
    req_kw = required.in_kilo_watts
    for k in k_inverter_kw:
        if k >= req_kw:
            return Power.kilo_watts(k)
    return Power.kilo_watts(k_inverter_kw[-1])


@dual_dataclass
class SelectedInverterUnits:
    """Named record ({Power unitKw, int units})."""
    unit_kw: Power
    units: int

    def __iter__(self) -> Iterator[Power | int]:
        yield self.unit_kw
        yield self.units


def select_inverter_units(required: Power) -> SelectedInverterUnits:
    """Inverter unit rating + count covering required."""
    req_kw = required.in_kilo_watts
    top = k_inverter_kw[-1]
    if req_kw <= top:
        return SelectedInverterUnits(unit_kw=select_inverter_kw(required), units=1)
    n = math.ceil(req_kw / top)
    return SelectedInverterUnits(
        unit_kw=select_inverter_kw(Power.kilo_watts(req_kw / n)),
        units=n,
    )


def inverter_rating_label(unit_kw: Power, units: int) -> str:
    """'250 kW' for one unit, '5 x 250 kW' for paralleled units (ASCII)."""
    prefix = f"{units} x " if units > 1 else ""
    return f"{prefix}{_fmt(unit_kw.in_kilo_watts)} kW"


# --------------------------------- Battery ---------------------------------


class BatteryChemistry(_DartStrEnum):
    """Battery chemistry, with its usable depth-of-discharge."""
    lifepo4 = "lifepo4"
    leadAcid = "leadAcid"

    @property
    def depth_of_discharge(self) -> float:
        if self is BatteryChemistry.lifepo4:
            return 0.9
        return 0.5

    @property
    def depthOfDischarge(self) -> float:
        return self.depth_of_discharge

    @property
    def label(self) -> str:
        if self is BatteryChemistry.lifepo4:
            return "LiFePO4"
        return "lead-acid"


k_battery_module_lfp: Energy = Energy(5.12 * 3.6e6)
k_battery_discharge_efficiency: float = 0.95


# ===========================================================================
# Input types — ElectricalSources
# ===========================================================================


class GeneratorTransfer(_DartStrEnum):
    """Generator transfer arrangement."""
    ats = "ats"
    manual = "manual"

    @property
    def is_manual(self) -> bool:
        return self is GeneratorTransfer.manual

    @property
    def isManual(self) -> bool:
        return self.is_manual


class GeneratorMode(_DartStrEnum):
    """Generator (genset) duty mode."""
    standby = "standby"
    prime = "prime"

    @property
    def label(self) -> str:
        if self is GeneratorMode.standby:
            return "Standby"
        return "Prime (continuous)"


@dataclass(frozen=True, init=False)
class GeneratorSource:
    """Standby/prime generator request."""
    kva: ApparentPower | None
    units: int
    backup_fraction_typed: float | None
    mode: GeneratorMode
    transfer: GeneratorTransfer

    def __init__(
        self,
        kva: ApparentPower | None = None,
        units: int = 1,
        backup_fraction: float | None = None,
        mode: GeneratorMode = GeneratorMode.standby,
        transfer: GeneratorTransfer = GeneratorTransfer.ats,
        *,
        backupFraction: float | None = None,
        backup_fraction_typed: float | None = None,
        backupFractionTyped: float | None = None,
    ) -> None:
        bf = (
            backupFraction
            if backupFraction is not None
            else (
                backup_fraction
                if backup_fraction is not None
                else (
                    backupFractionTyped
                    if backupFractionTyped is not None
                    else backup_fraction_typed
                )
            )
        )
        object.__setattr__(self, "kva", kva)
        object.__setattr__(self, "units", int(units))
        object.__setattr__(self, "backup_fraction_typed", float(bf) if bf is not None else None)
        object.__setattr__(self, "mode", GeneratorMode(mode))
        object.__setattr__(self, "transfer", GeneratorTransfer(transfer))

    @property
    def total_kva(self) -> ApparentPower | None:
        if self.kva is None:
            return None
        return ApparentPower(self.kva.volt_amperes * self.units)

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

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.kva is not None:
            out["kva"] = self.kva.volt_amperes
        if self.units != 1:
            out["units"] = self.units
        if self.backup_fraction_typed is not None:
            out["backupFraction"] = self.backup_fraction_typed
        out["mode"] = self.mode.name
        out["transfer"] = self.transfer.name
        return out

    toJson = to_json


@dual_dataclass
class SolarSource:
    """Grid-tied / hybrid solar PV request."""
    panels: int
    panel_wp: int = k_pv_panel_default_wp
    dc_ac_ratio: float = k_dc_ac_ratio

    def to_json(self) -> dict[str, Any]:
        return {
            "panelWp": self.panel_wp,
            "panels": self.panels,
            "dcAcRatio": self.dc_ac_ratio,
        }


@dual_dataclass
class BatterySource:
    """Backup battery request."""
    autonomy_hours: float
    chemistry: BatteryChemistry = BatteryChemistry.lifepo4

    def to_json(self) -> dict[str, Any]:
        return {
            "chemistry": self.chemistry.name,
            "autonomyHours": self.autonomy_hours,
        }


@dual_dataclass
class ElectricalSources:
    """The energy-sources design input. Immutable."""
    generator: GeneratorSource | None = None
    solar: SolarSource | None = None
    battery: BatterySource | None = None
    hybrid_inverter: bool | None = None

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.generator is not None:
            out["generator"] = self.generator.to_json()
        if self.solar is not None:
            out["solar"] = self.solar.to_json()
        if self.battery is not None:
            out["battery"] = self.battery.to_json()
        if self.hybrid_inverter is not None:
            out["hybridInverter"] = self.hybrid_inverter
        return out

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> ElectricalSources:
        gen: GeneratorSource | None = None
        g = raw.get("generator")
        if isinstance(g, Mapping):
            raw_kva = g.get("kva")
            kva = (
                ApparentPower(float(raw_kva))
                if isinstance(raw_kva, (int, float)) and not isinstance(raw_kva, bool)
                else None
            )
            raw_u = g.get("units")
            units = (
                int(math.floor(float(raw_u)))
                if isinstance(raw_u, (int, float))
                and not isinstance(raw_u, bool)
                and math.isfinite(float(raw_u))
                and float(raw_u) >= 1.0
                else 1
            )
            raw_bf = g.get("backupFraction")
            bf: float | None = None
            if isinstance(raw_bf, (int, float)) and not isinstance(raw_bf, bool):
                v = float(raw_bf)
                if math.isfinite(v) and 0.0 < v <= 1.0:
                    bf = v
            mode_s = g.get("mode")
            mode = (
                GeneratorMode(mode_s)
                if isinstance(mode_s, str) and mode_s in GeneratorMode._value2member_map_
                else GeneratorMode.standby
            )
            tx_s = g.get("transfer")
            transfer = (
                GeneratorTransfer(tx_s)
                if isinstance(tx_s, str) and tx_s in GeneratorTransfer._value2member_map_
                else GeneratorTransfer.ats
            )
            gen = GeneratorSource(
                kva=kva,
                units=units,
                backup_fraction=bf,
                mode=mode,
                transfer=transfer,
            )

        sol: SolarSource | None = None
        so = raw.get("solar")
        if isinstance(so, Mapping):
            def _num_of(val: Any) -> float | None:
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    return float(val)
                return None

            ratio = _num_of(so.get("dcAcRatio"))
            wp = _num_of(so.get("panelWp"))
            n = _num_of(so.get("panels"))
            sol = SolarSource(
                panel_wp=(
                    k_pv_panel_default_wp
                    if wp is None or not math.isfinite(wp)
                    else max(1, int(math.trunc(wp)))
                ),
                panels=(
                    0
                    if n is None or not math.isfinite(n)
                    else max(0, int(math.trunc(n)))
                ),
                dc_ac_ratio=(
                    ratio
                    if ratio is not None and math.isfinite(ratio) and ratio > 0.0
                    else k_dc_ac_ratio
                ),
            )

        batt: BatterySource | None = None
        b = raw.get("battery")
        if isinstance(b, Mapping):
            ch_s = b.get("chemistry")
            chem = (
                BatteryChemistry(ch_s)
                if isinstance(ch_s, str) and ch_s in BatteryChemistry._value2member_map_
                else BatteryChemistry.lifepo4
            )
            raw_ah = b.get("autonomyHours")
            ah = (
                float(raw_ah)
                if isinstance(raw_ah, (int, float)) and not isinstance(raw_ah, bool)
                else 0.0
            )
            batt = BatterySource(chemistry=chem, autonomy_hours=ah)

        hi = raw.get("hybridInverter")
        return cls(
            generator=gen,
            solar=sol,
            battery=batt,
            hybrid_inverter=hi if isinstance(hi, bool) else None,
        )


# ===========================================================================
# Result types
# ===========================================================================


@dual_dataclass
class GensetMotor:
    """One motor the genset must be able to start (for the dip screen)."""
    shaft_power: Power
    name: str | None = None
    starter_type: str | None = None
    start_kva: ApparentPower | None = None
    circuit_id: str | None = None
    life_safety: bool = False


class GensetSizingReason(_DartStrEnum):
    """Backlog B-3 — what governs an UNFORCED genset rating."""
    running = "running"
    motorStart = "motorStart"
    disconnection = "disconnection"

    @property
    def label(self) -> str:
        if self is GensetSizingReason.running:
            return "running"
        if self is GensetSizingReason.motorStart:
            return "motor start"
        return "disconnection"


# Backlog E-4 — first load-step fraction (ISO 8528-5 class G2 guidance). // VERIFY.
k_genset_first_step_fraction: float = 0.6


@dual_dataclass
class GensetStepLoadResult:
    """Backlog E-4 — block-load (step) check of a standby set."""
    step_kw: float
    rated_kw: float
    allowable_kw: float

    @property
    def exceeded(self) -> bool:
        return self.step_kw > self.allowable_kw + 1e-9


@dual_kwargs
def genset_step_load_check(
    *,
    rated_kva: ApparentPower,
    step_w: Power,
) -> GensetStepLoadResult | None:
    """Backlog E-4 — step-load check for total rating rated_kva picking up step_w."""
    kva = rated_kva.in_kilovolt_amperes
    if not (kva > 0.0):
        return None
    rated_kw = kva * k_generator_pf
    return GensetStepLoadResult(
        step_kw=step_w.watts / 1000.0,
        rated_kw=rated_kw,
        allowable_kw=k_genset_first_step_fraction * rated_kw,
    )


@dual_dataclass
class GensetStartResult:
    """Outcome of a genset motor-starting voltage-dip screen."""
    genset_kva: ApparentPower
    starting_kva: ApparentPower
    estimated_dip_pct: float
    acceptable: bool
    recommended_min_genset_kva: ApparentPower
    note: str
    clause: str
    limiting_motor_name: str | None = None
    limiting_motor: GensetMotor | None = None
    failing_life_safety_motors: list[GensetMotor] = field(default_factory=list)


@dual_dataclass
class GeneratorFloorsKva:
    """Named record ({double running, double start, double ads})."""
    running: float
    start: float
    ads: float

    def __iter__(self) -> Iterator[float]:
        yield self.running
        yield self.start
        yield self.ads


@dual_dataclass
class GeneratorResult:
    """Generator sizing result."""
    rating_kva: ApparentPower
    backup_kva: ApparentPower
    mode: GeneratorMode
    transfer: GeneratorTransfer
    fuel_lph: float
    day_tank_l: float
    runtime_hours: float
    note: str
    verify_items: list[str]
    units: int = 1
    governing: GensetSizingReason | None = None
    floors_kva: GeneratorFloorsKva | None = None

    @property
    def ladder_exceeded(self) -> bool:
        return self.units > 1


@dual_dataclass
class SolarResult:
    """Solar PV array + inverter + string sizing result."""
    panel_wp: int
    panel_count: int
    array_kwp: Power
    inverter_kw: Power
    string_size: int
    strings: int
    string_lengths: list[int]
    daily_kwh: Energy
    note: str
    verify_items: list[str]
    inverter_units: int = 1

    @property
    def strings_long(self) -> int:
        return sum(1 for n in self.string_lengths if n == self.string_size)

    @property
    def strings_short(self) -> int:
        return self.strings - self.strings_long


@dual_dataclass
class BatteryResult:
    """Battery-bank sizing result."""
    chemistry: BatteryChemistry
    required_kwh: Energy
    usable_kwh: Energy
    installed_kwh: Energy
    module_kwh: Energy
    module_count: int
    inverter_kw: Power
    critical_load: Power
    note: str
    verify_items: list[str]
    inverter_units: int = 1


# ===========================================================================
# Sizing functions
# ===========================================================================


def _round(x: float, dp: int = 2) -> float:
    return round_to(x, dp)


def _estimate_dip_pct(start_kva: float, gen_kva: float) -> float:
    if gen_kva <= 0.0:
        return 100.0
    if start_kva <= 0.0:
        return 0.0
    z = start_kva * k_alternator_transient_xd_pu
    return 100.0 * (z / (gen_kva + z))


def _min_genset_kva_for_dip(start_kva: float, limit_pct: float) -> float:
    if start_kva <= 0.0:
        return 0.0
    if limit_pct <= 0.0:
        return math.inf
    z = start_kva * k_alternator_transient_xd_pu
    return z * ((100.0 - limit_pct) / limit_pct)


@dual_kwargs
def assess_genset_start(
    genset_kva: ApparentPower,
    *,
    motors: Sequence[GensetMotor] = (),
) -> GensetStartResult:
    """Assess whether a genset can start its motors within the permissible voltage dip."""
    clause = "ISO 8528-5 / IEC 60034-4"
    gen_kva = _round(genset_kva.in_kilovolt_amperes)

    candidates = [m for m in motors if m.shaft_power.in_kilo_watts > 0.0]

    def start_kva_of(m: GensetMotor) -> float:
        if m.start_kva is not None:
            return m.start_kva.in_kilovolt_amperes
        return (
            motor_running_kva(m.shaft_power).in_kilovolt_amperes
            * start_kva_multiple(m.starter_type)
        )

    if not candidates:
        return GensetStartResult(
            genset_kva=ApparentPower.kilovolt_amperes(gen_kva),
            starting_kva=ApparentPower(0.0),
            estimated_dip_pct=0.0,
            acceptable=True,
            recommended_min_genset_kva=ApparentPower(0.0),
            note="no motors",
            clause=clause,
        )

    limiting = candidates[0]
    limiting_start_kva = start_kva_of(limiting)
    for m in candidates[1:]:
        sk = start_kva_of(m)
        if sk > limiting_start_kva:
            limiting = m
            limiting_start_kva = sk

    estimated_dip_pct = _round(_estimate_dip_pct(limiting_start_kva, gen_kva))
    acceptable = estimated_dip_pct <= k_max_start_voltage_dip_pct
    failing_life_safety = [
        m
        for m in candidates
        if m.life_safety
        and _round(_estimate_dip_pct(start_kva_of(m), gen_kva)) > k_max_start_voltage_dip_pct
    ]
    recommended_min = _round(
        _min_genset_kva_for_dip(limiting_start_kva, k_max_start_voltage_dip_pct)
    )

    who = (
        f'"{limiting.name}"'
        if (limiting.name is not None and len(limiting.name) > 0)
        else "the largest motor"
    )
    if acceptable:
        note = (
            f"Starting {who} ({_round(limiting_start_kva, 1)} kVA) dips "
            f"{estimated_dip_pct}% on a {gen_kva} kVA genset — within the "
            f"{_fmt(k_max_start_voltage_dip_pct)}% limit."
        )
    else:
        note = (
            f"Starting {who} ({_round(limiting_start_kva, 1)} kVA) dips "
            f"{estimated_dip_pct}% on a {gen_kva} kVA genset — exceeds the "
            f"{_fmt(k_max_start_voltage_dip_pct)}% limit; use at least "
            f"{recommended_min} kVA (or a reduced-inrush starter)."
        )

    return GensetStartResult(
        genset_kva=ApparentPower.kilovolt_amperes(gen_kva),
        limiting_motor_name=limiting.name,
        limiting_motor=limiting,
        starting_kva=ApparentPower.kilovolt_amperes(_round(limiting_start_kva)),
        estimated_dip_pct=estimated_dip_pct,
        acceptable=acceptable,
        recommended_min_genset_kva=ApparentPower.kilovolt_amperes(recommended_min),
        failing_life_safety_motors=failing_life_safety,
        note=note,
        clause=clause,
    )


def genset_start_floor_kva(motors: Sequence[GensetMotor]) -> ApparentPower:
    """Round 70 — smallest genset kVA starting the limiting motor within dip limit."""
    return assess_genset_start(ApparentPower(1.0), motors=motors).recommended_min_genset_kva


k_generator_prime_factor: float = 1.25


def generator_duty_factor(mode: GeneratorMode) -> float:
    """The duty multiplier required_generator_kva applies for mode."""
    return k_generator_prime_factor if GeneratorMode(mode) == GeneratorMode.prime else 1.0


@dual_kwargs
def required_generator_kva(
    backup_demand: ApparentPower,
    *,
    backup_power: Power | None = None,
    mode: GeneratorMode = GeneratorMode.standby,
) -> float:
    """Round 48 — the ONE unsnapped kVA a generator must be rated for."""
    backup_kva = backup_demand.in_kilovolt_amperes
    backup_kw = backup_power.in_kilo_watts if backup_power is not None else None
    governing_kva = (
        backup_kw / k_generator_pf
        if (backup_kw is not None and backup_kw / k_generator_pf > backup_kva)
        else backup_kva
    )
    return governing_kva * generator_duty_factor(mode)


@dual_kwargs
def size_generator(
    backup_demand: ApparentPower,
    *,
    mode: GeneratorMode = GeneratorMode.standby,
    transfer: GeneratorTransfer = GeneratorTransfer.ats,
    forced_kva: ApparentPower | None = None,
    forced_units: int = 1,
    backup_power: Power | None = None,
    min_kva_for_start: ApparentPower | None = None,
    min_kva_for_ads: ApparentPower | None = None,
) -> GeneratorResult:
    """Size a standby/prime generator for a backup demand."""
    mode_e = GeneratorMode(mode)
    transfer_e = GeneratorTransfer(transfer)
    backup_kva = backup_demand.in_kilovolt_amperes
    backup_kw = backup_power.in_kilo_watts if backup_power is not None else None

    load_required = required_generator_kva(
        backup_demand, backup_power=backup_power, mode=mode_e
    )
    start_required = min_kva_for_start.in_kilovolt_amperes if min_kva_for_start is not None else 0.0
    ads_required = min_kva_for_ads.in_kilovolt_amperes if min_kva_for_ads is not None else 0.0
    run_start = start_required if start_required > load_required else load_required
    required = ads_required if ads_required > run_start else run_start

    governing: GensetSizingReason | None
    if forced_kva is not None:
        governing = None
    elif ads_required > run_start:
        governing = GensetSizingReason.disconnection
    elif start_required > load_required:
        governing = GensetSizingReason.motorStart
    else:
        governing = GensetSizingReason.running

    if forced_kva is not None:
        rating_kva = forced_kva
        units = 1 if forced_units < 1 else int(forced_units)
    else:
        sel = select_generator_units(ApparentPower.kilovolt_amperes(required))
        rating_kva = sel.unit_kva
        units = sel.units

    transfer_text = (
        "Manual changeover (COS) — an operator must transfer; expect an outage until switched."
        if transfer_e.is_manual
        else "Transfers automatically on mains failure via ATS."
    )

    load_kw = backup_kw if backup_kw is not None else backup_kva * k_generator_pf
    fuel_lph = _round(load_kw * k_genset_sfc_l_per_kwh, 1)
    runtime_hours = k_genset_day_tank_hours
    day_tank_l = float(max(10, math.ceil((fuel_lph * runtime_hours) / 10.0) * 10))
    fuel_text = (
        f" Fuel ≈ {fuel_lph} l/h at the backup load; a {_fmt(day_tank_l)} L "
        f"day-tank gives ~{_fmt(runtime_hours)} h runtime."
        if fuel_lph > 0.0
        else ""
    )

    kw_part = f" / {_round(backup_kw, 1)} kW" if backup_kw is not None else ""
    units_part = f"{units} x " if units > 1 else ""
    exceeded_part = (
        " (exceeds the largest standard genset — paralleled sets with synchronising panel)"
        if units > 1
        else ""
    )

    return GeneratorResult(
        rating_kva=rating_kva,
        backup_kva=ApparentPower.kilovolt_amperes(_round(backup_kva, 1)),
        mode=mode_e,
        transfer=transfer_e,
        fuel_lph=fuel_lph,
        day_tank_l=day_tank_l,
        runtime_hours=runtime_hours,
        units=units,
        note=(
            f"{mode_e.label} genset backing {_round(backup_kva, 1)} kVA"
            f"{kw_part} → {units_part}{_fmt(rating_kva.in_kilovolt_amperes)} kVA"
            f"{exceeded_part}. {transfer_text}{fuel_text}"
        ),
        verify_items=[
            "Genset kVA ladder + power factor (0.8) — confirm against the genset datasheet.",
            "Diesel SFC (0.25 l/kWh) + day-tank runtime target (8 h) — confirm against the engine spec.",
        ],
        governing=governing,
        floors_kva=(
            None
            if forced_kva is not None
            else GeneratorFloorsKva(
                running=_round(load_required, 2),
                start=_round(start_required, 2),
                ads=_round(ads_required, 2),
            )
        ),
    )


@dual_kwargs
def size_solar(
    *,
    panel_wp: int,
    panels: int,
    dc_ac_ratio: float = k_dc_ac_ratio,
    sun_hours: float = k_peak_sun_hours,
) -> SolarResult:
    """Size a grid-tied / hybrid solar PV array, its inverter and string layout."""
    panel_count = max(1, int(panels))
    array_kwp = _round(panel_count * panel_wp / 1000.0, 2)
    ratio = dc_ac_ratio if (math.isfinite(dc_ac_ratio) and dc_ac_ratio > 0.0) else k_dc_ac_ratio
    inv = select_inverter_units(Power.kilo_watts(array_kwp / ratio))
    inverter_kw = inv.unit_kw

    max_by_mppt = math.floor(k_mppt_vmax / k_pv_vmp)
    max_by_voltage = math.floor(k_max_system_voltage / (k_pv_voc * k_voc_cold_factor))
    min_by_mppt = max(1, math.ceil(k_mppt_vmin / k_pv_vmp))

    max_len = max(1, min(max_by_mppt, max_by_voltage))
    strings = math.ceil(panel_count / max_len)
    string_size = math.ceil(panel_count / strings)
    shortest = panel_count // strings
    uneven_split = shortest != string_size
    remainder = panel_count - shortest * strings
    string_lengths = [shortest + 1 if i < remainder else shortest for i in range(strings)]
    below_mppt = shortest < min_by_mppt

    daily_kwh = _round(array_kwp * sun_hours * k_pv_performance_ratio, 1)

    split_txt = f"{shortest}-{string_size}" if uneven_split else f"{string_size}"
    mppt_txt = (
        f" Array too small for the MPPT window: a {shortest}-module "
        f"string gives ~{_fmt(_round(shortest * k_pv_vmp, 0))} V Vmp, below the "
        f"{_fmt(k_mppt_vmin)} V MPPT minimum - add modules or choose a "
        f"lower-voltage inverter."
        if below_mppt
        else ""
    )

    return SolarResult(
        panel_wp=panel_wp,
        panel_count=panel_count,
        array_kwp=Power.kilo_watts(array_kwp),
        inverter_kw=inverter_kw,
        inverter_units=inv.units,
        string_size=string_size,
        strings=strings,
        string_lengths=string_lengths,
        daily_kwh=Energy.kilowatt_hours(daily_kwh),
        note=(
            f"{panel_count} x {panel_wp} Wp ({array_kwp} kWp) as {strings} string(s) of "
            f"{split_txt}; {inverter_rating_label(inverter_kw, inv.units)} inverter (DC/AC "
            f"{dc_ac_ratio}); ~{daily_kwh} kWh/day at {sun_hours} peak-sun-hours.{mppt_txt}"
        ),
        verify_items=[
            "Panel Vmp/Voc + cold-Voc factor (1.15) + MPPT window — confirm against the module/inverter datasheets.",
            "Peak-sun-hours (4.8) + performance ratio (0.8) — confirm against site irradiance data.",
        ],
    )


@dual_kwargs
def size_battery(
    critical_load: Power,
    *,
    autonomy_hours: float,
    chemistry: BatteryChemistry = BatteryChemistry.lifepo4,
    module_kwh: Energy = k_battery_module_lfp,
    apparent_load: ApparentPower | None = None,
) -> BatteryResult:
    """Size a backup battery bank + inverter/charger for a critical load + autonomy."""
    chem = BatteryChemistry(chemistry)
    backup_kw = critical_load.in_kilo_watts
    dod = chem.depth_of_discharge
    required_kwh = backup_kw * autonomy_hours / (dod * k_battery_discharge_efficiency)
    mod_kwh = module_kwh.in_kilowatt_hours
    module_count = max(1, math.ceil(required_kwh / mod_kwh))
    installed_kwh = _round(module_count * mod_kwh, 2)
    usable_kwh = _round(installed_kwh * dod, 2)
    va = apparent_load.volt_amperes if apparent_load is not None else 0.0
    va_governs = va > critical_load.watts + 1e-9
    inv = select_inverter_units(Power(va) if va_governs else critical_load)
    inverter_kw = inv.unit_kw

    va_txt = f" (on the {_round(va / 1000.0, 2)} kVA apparent load)" if va_governs else ""
    par_txt = " (paralleled — exceeds the largest standard unit)" if inv.units > 1 else ""

    return BatteryResult(
        chemistry=chem,
        required_kwh=Energy.kilowatt_hours(_round(required_kwh, 1)),
        usable_kwh=Energy.kilowatt_hours(usable_kwh),
        installed_kwh=Energy.kilowatt_hours(installed_kwh),
        module_kwh=module_kwh,
        module_count=module_count,
        inverter_kw=inverter_kw,
        inverter_units=inv.units,
        critical_load=Power.kilo_watts(_round(backup_kw, 1)),
        note=(
            f"{_round(backup_kw, 1)} kW for {_fmt(autonomy_hours)} h "
            f"({chem.label}, DoD {_dart_round(dod * 100)}%, discharge eff "
            f"{_dart_round(k_battery_discharge_efficiency * 100)}%) → "
            f"{_round(required_kwh, 1)} kWh ⇒ {module_count} x {_fmt(mod_kwh)} kWh = "
            f"{installed_kwh} kWh; {inverter_rating_label(inverter_kw, inv.units)} "
            f"inverter/charger{va_txt}{par_txt}."
        ),
        verify_items=[
            "Battery DoD (LiFePO4 0.9 / lead-acid 0.5) + module kWh — confirm against the cell datasheet.",
            "Discharge-path efficiency (0.95) — confirm against the battery-inverter datasheet.",
            "Inverter kVA = kW nameplate at unity PF, selected on max(kW, kVA) of the load — confirm the output kVA / current rating against the inverter datasheet.",
        ],
    )


export_camel_aliases(globals())
