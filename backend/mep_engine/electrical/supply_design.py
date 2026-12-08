"""A8b — electrical supply / transformer determination + PLN connected-power ("daya tersambung") sizing.

Ported verbatim from packages/mechx_engine/lib/electrical/supply_design.dart.
"""
from __future__ import annotations

from collections.abc import Sequence
import math
from typing import Any, Iterator

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.profile import _DartStrEnum
from ..units import ApparentPower, Current, Voltage
from .sizing import _dart_fixed, _dart_round

# Top of the PLN low-voltage (TR) connected-power ladder (VA) — shared with fault.py.
# // VERIFY — secondarySource (PLN TR tariff ceiling; confirm current schedule).
pln_lv_service_ceiling_va: float = 197000.0

# ── Local reference constants (`// VERIFY`) ─────────────────────────────────

# Maximum demand (kVA) served at low voltage before MV + transformer is needed.
lv_supply_limit_kva: float = pln_lv_service_ceiling_va / 1000.0

# Standard Indonesian MV distribution voltage (V). // VERIFY — PLN TM 20 kV.
mv_voltage_v: float = 20000.0

# Standard distribution-transformer ratings (kVA), ascending. // VERIFY — IEC 60076.
transformer_kva_ladder: tuple[float, ...] = (
    25.0, 50.0, 100.0, 160.0, 200.0, 250.0, 315.0, 400.0, 500.0, 630.0, 800.0,
    1000.0, 1250.0, 1600.0, 2000.0, 2500.0,
)

# Transformers are loaded to ~80 % of nameplate for headroom and losses. // VERIFY.
transformer_loading_factor: float = 0.8

# Typical short-circuit impedance of a distribution transformer (%). // VERIFY.
transformer_impedance_pct: float = 4.0


# ── Backlog E-3 (2026-11-13) — the MV-side transformer protection ────────────


@dual_dataclass
class MvTransformerFuseRow:
    """Named record ({double kva, double fuseA})."""
    kva: float
    fuse_a: float

    def __iter__(self) -> Iterator[float]:
        yield self.kva
        yield self.fuse_a


k_mv_transformer_fuse_table_20kv: tuple[MvTransformerFuseRow, ...] = (
    MvTransformerFuseRow(kva=50.0, fuse_a=6.3),
    MvTransformerFuseRow(kva=100.0, fuse_a=6.3),
    MvTransformerFuseRow(kva=160.0, fuse_a=10.0),
    MvTransformerFuseRow(kva=200.0, fuse_a=16.0),
    MvTransformerFuseRow(kva=250.0, fuse_a=16.0),
    MvTransformerFuseRow(kva=315.0, fuse_a=20.0),
    MvTransformerFuseRow(kva=400.0, fuse_a=25.0),
    MvTransformerFuseRow(kva=500.0, fuse_a=31.5),
    MvTransformerFuseRow(kva=630.0, fuse_a=40.0),
    MvTransformerFuseRow(kva=800.0, fuse_a=50.0),
    MvTransformerFuseRow(kva=1000.0, fuse_a=63.0),
    MvTransformerFuseRow(kva=1250.0, fuse_a=80.0),
)
kMvTransformerFuseTable20kV = k_mv_transformer_fuse_table_20kv

k_ct_primary_ratings_a: tuple[float, ...] = (
    10.0, 12.5, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 60.0, 75.0,
    100.0, 125.0, 150.0, 200.0, 250.0, 300.0, 400.0, 500.0, 600.0, 750.0,
    1000.0, 1250.0, 1500.0, 2000.0, 2500.0, 3000.0,
)

k_mv_ct_primary_factor: float = 1.25


def _fmt_a(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == float(_dart_round(vf)):
        return _dart_fixed(vf, 0)
    return str(vf)


@dual_dataclass
class MvTransformerProtection:
    """The MV-side protection of one service transformer."""
    kva: float
    units: int
    flc_a: float
    fuse_a: float | None = None
    ct_primary_a: float | None = None

    @property
    def fused(self) -> bool:
        return self.fuse_a is not None

    @property
    def device(self) -> str:
        if self.fused:
            assert self.fuse_a is not None
            return f"HV HRC fuse {_fmt_a(self.fuse_a)} A"
        assert self.ct_primary_a is not None
        return f"MV CB + relay, CT {_fmt_a(self.ct_primary_a)}/5 A"

    @property
    def summary(self) -> str:
        each = f"each of {self.units} x " if self.units > 1 else ""
        i_str = _dart_fixed(self.flc_a, 2)
        s_str = _fmt_a(self.kva)
        top_fuse_kva = _fmt_a(k_mv_transformer_fuse_table_20kv[-1].kva)
        if self.fused:
            return (
                f"MV transformer feeder ({each}{s_str} kVA): I = {s_str} kVA / "
                f"(sqrt3 x 20 kV) = {i_str} A -> {self.device} (20 kV "
                f"transformer-fuse table, up to {top_fuse_kva} kVA)."
            )
        return (
            f"MV transformer feeder ({each}{s_str} kVA): I = {s_str} kVA / "
            f"(sqrt3 x 20 kV) = {i_str} A -> above the {top_fuse_kva} kVA fuse "
            f"table: {self.device} (CT >= {_fmt_a(k_mv_ct_primary_factor)} x "
            f"{i_str} = {_dart_fixed(k_mv_ct_primary_factor * self.flc_a, 2)} A)."
        )


def mv_transformer_protection(kva: float, *, units: int = 1) -> MvTransformerProtection | None:
    """Backlog E-3 — the MV protection of a kva service transformer (units of them)."""
    if not (kva > 0.0):
        return None
    flc = kva * 1000.0 / (math.sqrt(3.0) * mv_voltage_v)
    n = 1 if units < 1 else int(units)
    for row in k_mv_transformer_fuse_table_20kv:
        if row.kva >= kva - 1e-9:
            return MvTransformerProtection(kva=kva, units=n, flc_a=flc, fuse_a=row.fuse_a)
    need = k_mv_ct_primary_factor * flc
    ct = need
    for r in k_ct_primary_ratings_a:
        if r >= need - 1e-9:
            ct = r
            break
    return MvTransformerProtection(kva=kva, units=n, flc_a=flc, ct_primary_a=ct)


# Single-phase (1ph, 230 V) PLN connected-power ("daya tersambung") steps, VA.
pln_daya_va_1ph: tuple[float, ...] = (
    450.0, 900.0, 1300.0, 2200.0, 3500.0, 4400.0, 5500.0, 7700.0, 11000.0, 13900.0,
)

# Three-phase (3ph, 400 V) PLN connected-power steps, VA.
pln_daya_va_3ph: tuple[float, ...] = (
    3900.0, 6600.0, 10600.0, 13200.0, 16500.0, 23000.0, 33000.0, 41500.0,
    53000.0, 66000.0, 82500.0, 105000.0, 131000.0, 147000.0, 164000.0,
    197000.0, 233000.0,
)


# ── Result types ────────────────────────────────────────────────────────────


class SupplyLevel(_DartStrEnum):
    """LV (direct PLN low-voltage) vs MV (medium-voltage + step-down transformer)."""
    lv = "lv"
    mv = "mv"

    @property
    def label(self) -> str:
        return "MV" if self is SupplyLevel.mv else "LV"


@dual_dataclass
class SupplyDesign:
    """The project supply arrangement derived from the total diversified demand."""
    lv_or_mv: SupplyLevel
    demand_kva: float
    lv_voltage: Voltage
    units: int
    note: str
    verify_items: list[str]
    mv_voltage: Voltage | None = None
    transformer_kva: float | None = None
    ladder_exceeded: bool = False
    declared_below_demand: bool = False
    declared: bool = False
    impedance_pct: float | None = None
    primary_flc: Current | None = None
    secondary_flc: Current | None = None

    @property
    def is_mv(self) -> bool:
        return self.lv_or_mv == SupplyLevel.mv

    def with_note(self, note: str) -> SupplyDesign:
        return SupplyDesign(
            lv_or_mv=self.lv_or_mv,
            demand_kva=self.demand_kva,
            lv_voltage=self.lv_voltage,
            mv_voltage=self.mv_voltage,
            transformer_kva=self.transformer_kva,
            units=self.units,
            ladder_exceeded=self.ladder_exceeded,
            declared_below_demand=self.declared_below_demand,
            declared=self.declared,
            impedance_pct=self.impedance_pct,
            primary_flc=self.primary_flc,
            secondary_flc=self.secondary_flc,
            note=note,
            verify_items=self.verify_items,
        )


def _fmt_kva(kva: float) -> str:
    vf = float(kva)
    if math.isfinite(vf) and vf == float(_dart_round(vf)):
        return str(_dart_round(vf))
    return _dart_fixed(vf, 1)


def _thousands(va: float) -> str:
    digits = str(_dart_round(va))
    neg = digits.startswith("-")
    if neg:
        digits = digits[1:]
    buf: list[str] = []
    for i, ch in enumerate(digits):
        if i > 0 and (len(digits) - i) % 3 == 0:
            buf.append(",")
        buf.append(ch)
    s = "".join(buf)
    return f"-{s}" if neg else s


def format_daya(va: float) -> str:
    """Format a daya step for display, e.g. 23000 -> '23,000 VA (23 kVA)'."""
    kva = va / 1000.0
    kva_str = (
        str(_dart_round(kva))
        if kva == float(_dart_round(kva))
        else _dart_fixed(kva, 1)
    )
    return f"{_thousands(va)} VA ({kva_str} kVA)"


@dual_kwargs
def single_phase_lv_supply_note(*, demand_kva: float, daya_va: float) -> str:
    """Reference house M2 — LV supply note of an ALL-single-phase PLN service."""
    return (
        f"Within the {_fmt_kva(lv_supply_limit_kva)} kVA low-voltage limit — direct "
        f"PLN LV connection (no transformer needed). Single-phase service: demand "
        f"{_fmt_kva(demand_kva)} kVA, recommended 1-phase daya {format_daya(daya_va)}."
    )


# ── Supply determination ─────────────────────────────────────────────────────


@dual_dataclass
class CoveringTransformerUnits:
    """Named record ({double kva, int units})."""
    kva: float
    units: int

    def __iter__(self) -> Iterator[float | int]:
        yield self.kva
        yield self.units


def covering_transformer_units(
    required_kva: float,
    *,
    tolerance: float = 0.0,
) -> CoveringTransformerUnits:
    """Smallest standard transformer kVA covering required_kva with unit count."""
    for k in transformer_kva_ladder:
        if k >= required_kva - tolerance:
            return CoveringTransformerUnits(kva=k, units=1)
    top = transformer_kva_ladder[-1]
    n = int(math.ceil(required_kva / top - tolerance))
    if n < 1:
        n = 1
    share = required_kva / n
    for k in transformer_kva_ladder:
        if k >= share - tolerance:
            return CoveringTransformerUnits(kva=k, units=n)
    return CoveringTransformerUnits(kva=top, units=n)


def _select_transformer_units(required_kva: float) -> CoveringTransformerUnits:
    return covering_transformer_units(required_kva)


def _transformer_flc(kva: float, v: Voltage) -> Current:
    if v.volts <= 0.0:
        return Current(0.0)
    return Current((kva * 1000.0) / (math.sqrt(3.0) * v.volts))


def _round1(x: float) -> float:
    return _dart_round(x * 10.0) / 10.0


@dual_kwargs
def determine_supply(
    demand: ApparentPower,
    *,
    lv_voltage: Voltage = Voltage(400.0),
    dual_transformer: bool = False,
    declared_kva: ApparentPower | None = None,
    declared_units: int | None = None,
    single_section_carries_all: bool = False,
    per_phase_demand: ApparentPower | None = None,
    largest_section_demand: ApparentPower | None = None,
    sections: int | None = None,
    supply_kind: Any = "pln",
    plant_capacity: ApparentPower | None = None,
    basis_label: str = "worst-phase basis",
) -> SupplyDesign:
    """Decide the project supply arrangement from the total diversified demand."""
    n_sections = (
        int(sections)
        if (sections is not None and sections >= 1)
        else (2 if dual_transformer else 1)
    )
    dual = bool(dual_transformer) and n_sections == 2
    section_kva = (
        largest_section_demand.in_kilovolt_amperes
        if largest_section_demand is not None
        else 0.0
    )
    demand_kva = _round1(demand.in_kilovolt_amperes)
    per_phase_kva = (
        per_phase_demand.in_kilovolt_amperes
        if per_phase_demand is not None
        else 0.0
    )
    per_phase_governs = per_phase_kva > demand.in_kilovolt_amperes + 1e-9
    basis_kva = per_phase_kva if per_phase_governs else demand.in_kilovolt_amperes
    basis_note = (
        f" The {basis_label} ({_fmt_kva(_round1(per_phase_kva))} kVA) "
        f"governs over the {demand_kva} kVA total."
        if per_phase_governs
        else ""
    )
    verify: list[str] = [
        f"LV/MV threshold {_fmt_kva(lv_supply_limit_kva) if lv_supply_limit_kva == float(_dart_round(lv_supply_limit_kva)) else lv_supply_limit_kva}.0 kVA — secondary source (verify vs PLN LV practice)."
        if False
        else f"LV/MV threshold {lv_supply_limit_kva} kVA — secondary source (verify vs PLN LV practice)."
    ]

    declared = declared_kva.in_kilovolt_amperes if declared_kva is not None else None
    if declared is not None and declared > 0.0:
        mv_v = Voltage(mv_voltage_v)
        verify.append(
            f"Transformer loading factor {transformer_loading_factor} and Z% "
            f"{_fmt_kva(transformer_impedance_pct) if False else transformer_impedance_pct} — secondary source (design practice)."
        )
        # Note: in Dart transformerImpedancePct is `const double transformerImpedancePct = 4;`.
        # On Dart VM, `4.0.toString()` is `'4.0'` (VM), let's match `_fmt_num_vm`.
        verify[-1] = (
            f"Transformer loading factor {transformer_loading_factor} and Z% "
            f"{transformer_impedance_pct} — secondary source (design practice)."
        )
        units = (
            int(declared_units)
            if (declared_units is not None and declared_units > 0)
            else n_sections
        )
        sectioned = n_sections > 1
        one_section = sectioned and single_section_carries_all and units > 1
        split = (
            demand.in_kilovolt_amperes / max(1, units // n_sections)
            if one_section
            else demand.in_kilovolt_amperes / units
        )
        units_per_section = (
            units // n_sections if (sectioned and units % n_sections == 0) else 0
        )
        section_per_unit = section_kva / units_per_section if units_per_section > 0 else 0.0
        section_governs = (
            sectioned
            and not one_section
            and units_per_section > 0
            and section_per_unit > split + 1e-9
        )
        carried = section_per_unit if section_governs else split
        below = declared * transformer_loading_factor < carried - 1e-9
        units_text = f"{units} × " if units > 1 else ""
        if one_section:
            carrier_text = (
                "the one section feeding the single service-entrance board "
                "(coupler normally open) carries"
            )
        elif section_governs:
            carrier_text = (
                f"the most loaded section carries (its unit is "
                f"{_dart_round(carried / declared * 100)} % of nameplate)"
            )
        elif units > 1:
            carrier_text = (
                "each section carries"
                if (sectioned and units == n_sections)
                else "each unit carries"
            )
        else:
            carrier_text = "demand"

        one_sec_txt = (
            " One section feeds the single service-entrance board (coupler normally open)."
            if one_section
            else ""
        )
        below_txt = (
            f" At {_dart_round(transformer_loading_factor * 100)} % loading it "
            f"carries {_fmt_kva(_round1(declared * transformer_loading_factor))} kVA "
            f"— below the {_fmt_kva(_round1(carried))} kVA {carrier_text}; "
            f"raise the rating."
            if below
            else ""
        )
        return SupplyDesign(
            lv_or_mv=SupplyLevel.mv,
            demand_kva=demand_kva,
            lv_voltage=lv_voltage,
            mv_voltage=mv_v,
            transformer_kva=declared,
            units=units,
            declared=True,
            declared_below_demand=below,
            impedance_pct=transformer_impedance_pct,
            primary_flc=Current(_round1(_transformer_flc(declared, mv_v).amperes)),
            secondary_flc=Current(float(_dart_round(_transformer_flc(declared, lv_voltage).amperes))),
            note=(
                f"Declared customer transformer: {units_text}{_fmt_kva(declared)} kVA "
                f"MV supply (20 kV) for the {demand_kva} kVA demand."
                f"{one_sec_txt}{below_txt}"
            ),
            verify_items=verify,
        )

    sk_str = str(getattr(supply_kind, "value", supply_kind))
    if sk_str != "pln":
        plant = plant_capacity.in_kilovolt_amperes if plant_capacity is not None else None
        label = "genset" if sk_str == "generator" else "solar PV"
        plant_txt = f" ({_fmt_kva(plant)} kVA)" if (plant is not None and plant > 0.0) else ""
        return SupplyDesign(
            lv_or_mv=SupplyLevel.lv,
            demand_kva=demand_kva,
            lv_voltage=lv_voltage,
            units=0,
            note=(
                f"On-site {label} primary supply{plant_txt} "
                f"for the {demand_kva} kVA demand — no PLN connection."
            ),
            verify_items=verify,
        )

    if not dual and n_sections <= 1 and basis_kva <= lv_supply_limit_kva:
        return SupplyDesign(
            lv_or_mv=SupplyLevel.lv,
            demand_kva=demand_kva,
            lv_voltage=lv_voltage,
            units=0,
            note=(
                f"Within the {_fmt_kva(lv_supply_limit_kva)} kVA low-voltage limit — "
                f"direct PLN LV connection (no transformer needed).{basis_note}"
            ),
            verify_items=verify,
        )

    mv_v = Voltage(mv_voltage_v)
    verify.append(
        f"Transformer loading factor {transformer_loading_factor} and Z% "
        f"{transformer_impedance_pct} — secondary source (design practice)."
    )
    verify.append(
        "Transformer kVA ladder — secondary source (IEC 60076 preferred "
        "ratings; verify the exact ratings against the chosen manufacturer)."
    )

    per_section_kva = (
        basis_kva
        if single_section_carries_all
        else max(basis_kva / n_sections, section_kva)
    )
    if n_sections > 1 and not dual:
        per_unit_required = per_section_kva / transformer_loading_factor
        sel = _select_transformer_units(per_unit_required)
        kva = sel.kva
        exceeded = sel.units > 1
        carries_txt = (
            f"the single service-entrance board (the whole {demand_kva} kVA demand)"
            if single_section_carries_all
            else f"root board (~1/{n_sections} of the {demand_kva} kVA demand)"
        )
        exc_txt = (
            f" Each section needs {sel.units} x {_fmt_kva(kva)} kVA — the "
            f"requirement exceeds the largest standard transformer."
            if exceeded
            else ""
        )
        return SupplyDesign(
            lv_or_mv=SupplyLevel.mv,
            demand_kva=demand_kva,
            lv_voltage=lv_voltage,
            mv_voltage=mv_v,
            transformer_kva=kva,
            units=n_sections * sel.units,
            ladder_exceeded=exceeded,
            impedance_pct=transformer_impedance_pct,
            primary_flc=Current(_round1(_transformer_flc(kva, mv_v).amperes)),
            secondary_flc=Current(float(_dart_round(_transformer_flc(kva, lv_voltage).amperes))),
            note=(
                f"Sectioned MV supply: {n_sections} x {_fmt_kva(kva)} kVA on "
                f"separate sections (couplers normally open). Each unit carries its "
                f"{carries_txt}; fault level is one unit (couplers N.O.)."
                f"{exc_txt}{basis_note}"
            ),
            verify_items=verify,
        )

    if dual:
        per_unit_required = per_section_kva / transformer_loading_factor
        sel = _select_transformer_units(per_unit_required)
        kva = sel.kva
        exceeded = sel.units > 1
        sec_txt = (
            "the one section feeding the single service-entrance board carries the whole"
            if single_section_carries_all
            else "~half the"
        )
        exc_txt = (
            f" Each section needs {sel.units} x {_fmt_kva(kva)} kVA "
            f"— the requirement exceeds the largest standard transformer."
            if exceeded
            else ""
        )
        return SupplyDesign(
            lv_or_mv=SupplyLevel.mv,
            demand_kva=demand_kva,
            lv_voltage=lv_voltage,
            mv_voltage=mv_v,
            transformer_kva=kva,
            units=2 * sel.units,
            ladder_exceeded=exceeded,
            impedance_pct=transformer_impedance_pct,
            primary_flc=Current(_round1(_transformer_flc(kva, mv_v).amperes)),
            secondary_flc=Current(float(_dart_round(_transformer_flc(kva, lv_voltage).amperes))),
            note=(
                f"Dual-transformer MV supply: 2 × {_fmt_kva(kva)} kVA on split bus "
                f"sections with a normally-open bus coupler. Each unit carries its "
                f"section ({sec_txt} {demand_kva} kVA demand); with one unit out, "
                f"close the coupler and shed non-essential load onto the survivor. "
                f"Fault level is one unit (coupler N.O.).{exc_txt}{basis_note}"
            ),
            verify_items=verify,
        )

    required_kva = basis_kva / transformer_loading_factor
    sel = _select_transformer_units(required_kva)
    kva = sel.kva
    exceeded = sel.units > 1
    tx_txt = (
        f"{sel.units} x {_fmt_kva(kva)} kVA transformers (the requirement exceeds the largest standard rating)"
        if exceeded
        else f"a {_fmt_kva(kva)} kVA transformer"
    )
    return SupplyDesign(
        lv_or_mv=SupplyLevel.mv,
        demand_kva=demand_kva,
        lv_voltage=lv_voltage,
        mv_voltage=mv_v,
        transformer_kva=kva,
        units=sel.units,
        ladder_exceeded=exceeded,
        impedance_pct=transformer_impedance_pct,
        primary_flc=Current(_round1(_transformer_flc(kva, mv_v).amperes)),
        secondary_flc=Current(float(_dart_round(_transformer_flc(kva, lv_voltage).amperes))),
        note=(
            f"Demand exceeds {_fmt_kva(lv_supply_limit_kva)} kVA — medium-voltage "
            f"(20 kV) supply via {tx_txt} and MV panel (incomer + metering + "
            f"transformer feeder) is required.{basis_note}"
        ),
        verify_items=verify,
    )


# ── PLN connected power ("daya tersambung") ──────────────────────────────────


def _is_three_phase(system: Any) -> bool:
    return str(getattr(system, "value", system)) == "threePhase"


def _system_enum(three_phase: bool, sample: Any = None) -> Any:
    try:
        from .model import ElectricalSystem
        return ElectricalSystem.threePhase if three_phase else ElectricalSystem.singlePhase
    except ImportError:
        if sample is not None and _is_three_phase(sample) == three_phase:
            return sample
        return "threePhase" if three_phase else "singlePhase"


def daya_tiers(system: Any) -> list[float]:
    """The standard daya steps (VA) for a given supply system."""
    return list(pln_daya_va_3ph if _is_three_phase(system) else pln_daya_va_1ph)


@dual_dataclass
class RecommendedDaya:
    """Named record ({double va, ElectricalSystem system})."""
    va: float
    system: Any

    def __iter__(self) -> Iterator[Any]:
        yield self.va
        yield self.system


def recommended_daya(demand: ApparentPower, system: Any) -> RecommendedDaya | None:
    """Smallest standard PLN connected-power step at or above demand, with system."""
    sys_3ph = _system_enum(True, system)
    sys_1ph = _system_enum(False, system)
    candidates = [sys_3ph] if _is_three_phase(system) else [sys_1ph, sys_3ph]
    for sys_item in candidates:
        for t in daya_tiers(sys_item):
            if t > pln_lv_service_ceiling_va + 1e-9:
                break
            if t >= demand.volt_amperes:
                return RecommendedDaya(va=t, system=sys_item)
    return None


def recommended_daya_va(demand: ApparentPower, system: Any) -> float | None:
    """Smallest standard PLN connected-power step (VA) at or above demand."""
    res = recommended_daya(demand, system)
    return res.va if res is not None else None


@dual_dataclass
class DeclaredServiceTransformer:
    """Named record ({ApparentPower kva, int units})."""
    kva: ApparentPower
    units: int

    def __iter__(self) -> Iterator[ApparentPower | int]:
        yield self.kva
        yield self.units


def service_sections(project: Any) -> int:
    """Round 58 — number of SEPARATE (never paralleled) transformer sections."""
    n = getattr(project, "transformer_units", None)
    if n is not None and n >= 1:
        return int(n)
    return 2 if bool(getattr(project, "dual_transformer", False)) else 1


def declared_service_transformer(project: Any) -> DeclaredServiceTransformer | None:
    """Round 30 — the declared customer transformer as PER-UNIT rating x unit count."""
    tx = getattr(project, "transformer_kva", None)
    sections = service_sections(project)
    if tx is not None and tx.in_kilovolt_amperes > 0.0:
        return DeclaredServiceTransformer(kva=tx, units=sections)
    sk = getattr(project, "supply_kind", "pln")
    if str(getattr(sk, "value", sk)) != "pln":
        return None
    cap_ap = getattr(project, "supply_capacity_va", None)
    cap = cap_ap.volt_amperes if cap_ap is not None else None
    if cap is None or cap <= pln_lv_service_ceiling_va:
        return None
    per_section = (cap / 1000.0) / sections
    u = covering_transformer_units(per_section, tolerance=1e-9)
    return DeclaredServiceTransformer(
        kva=ApparentPower.kilovolt_amperes(u.kva),
        units=sections * u.units,
    )


def declared_service_transformer_kva(project: Any) -> ApparentPower | None:
    """Round 29 — the ONE declared customer transformer rating."""
    res = declared_service_transformer(project)
    return res.kva if res is not None else None


k_section_partition_exact_max: int = 12


def minimal_max_section_load(loads: Sequence[float], sections: int) -> float:
    """Round 61 — least achievable load of the MOST loaded section."""
    xs = sorted((float(v) for v in loads if v > 0.0), reverse=True)
    if not xs:
        return 0.0
    if sections <= 1:
        return sum(xs)
    if len(xs) <= sections:
        return xs[0]

    greedy = [0.0] * sections
    for x in xs:
        k = 0
        for i in range(1, sections):
            if greedy[i] < greedy[k]:
                k = i
        greedy[k] += x
    best = max(greedy)
    if len(xs) > k_section_partition_exact_max:
        return best

    total = sum(xs)
    lower = max(xs[0], total / sections)
    bins = [0.0] * sections

    def place(i: int, current_max: float) -> None:
        nonlocal best
        if best <= lower + 1e-9:
            return
        if i == len(xs):
            if current_max < best:
                best = current_max
            return
        seen: set[float] = set()
        for k in range(sections):
            nxt = bins[k] + xs[i]
            if nxt >= best - 1e-12:
                continue
            if bins[k] in seen:
                continue
            seen.add(bins[k])
            bins[k] = nxt
            place(i + 1, max(current_max, nxt))
            bins[k] -= xs[i]

    place(0, 0.0)
    return best


def section_assignment(loads: Sequence[float], sections: int) -> list[int]:
    """Round 65 r2 — WHICH section each service-entrance board sits on."""
    n_loads = len(loads)
    out = [0] * n_loads
    if sections <= 1 or n_loads == 0:
        return out

    idx = [i for i, v in enumerate(loads) if v > 0.0]
    idx.sort(key=lambda i: (-float(loads[i]), i))
    xs = [float(loads[i]) for i in idx]
    bins = [0.0] * sections
    assign = [0] * len(xs)

    if len(xs) <= sections:
        for k, val in enumerate(xs):
            assign[k] = k
            bins[k] = val
    else:
        for k, val in enumerate(xs):
            b = 0
            for i in range(1, sections):
                if bins[i] < bins[b]:
                    b = i
            bins[b] += val
            assign[k] = b
        best = max(bins)
        if len(xs) <= k_section_partition_exact_max:
            total = sum(xs)
            lower = max(xs[0], total / sections)
            work = [0.0] * sections
            cur = [0] * len(xs)

            def place(i: int, current_max: float) -> None:
                nonlocal best, assign
                if best <= lower + 1e-9:
                    return
                if i == len(xs):
                    if current_max < best:
                        best = current_max
                        assign = list(cur)
                    return
                seen: set[float] = set()
                for k in range(sections):
                    nxt = work[k] + xs[i]
                    if nxt >= best - 1e-12:
                        continue
                    if work[k] in seen:
                        continue
                    seen.add(work[k])
                    work[k] = nxt
                    cur[i] = k
                    place(i + 1, max(current_max, nxt))
                    work[k] -= xs[i]

            place(0, 0.0)
            bins = [0.0] * sections
            for k, val in enumerate(xs):
                bins[assign[k]] += val

    for k, orig_i in enumerate(idx):
        out[orig_i] = assign[k]

    light = 0
    for i in range(1, sections):
        if bins[i] < bins[light]:
            light = i
    for i, v in enumerate(loads):
        if not (v > 0.0):
            out[i] = light
    return out


def is_declared_mv_service(project: Any) -> bool:
    """Round 29 — the ONE 'declared MV service' predicate."""
    return (
        declared_service_transformer_kva(project) is not None
        or service_sections(project) > 1
    )


export_camel_aliases(globals())
