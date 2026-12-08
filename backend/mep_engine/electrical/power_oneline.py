"""Hybrid power one-line model — utility, generator via ATS/COS, solar PV, and battery bank.

Ported verbatim from packages/mechx_engine/lib/electrical/power_oneline.dart.
"""
from __future__ import annotations

from collections.abc import Sequence
import math
from typing import Any, Iterator

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.profile import _DartStrEnum
from ..units import ApparentPower, Power, Voltage
from .sizing import _dart_fixed, _dart_round
from .sources import (
    BatteryResult,
    ElectricalSources,
    GeneratorResult,
    GeneratorSource,
    GensetMotor,
    GensetStartResult,
    GensetStepLoadResult,
    SolarResult,
    assess_genset_start,
    genset_start_floor_kva,
    genset_step_load_check,
    inverter_rating_label,
    k_generator_pf,
    size_battery,
    size_generator,
    size_solar,
)
from .supply_design import mv_voltage_v


class PowerNodeKind(_DartStrEnum):
    """What kind of node sits on the power one-line."""
    utility = "utility"
    generator = "generator"
    ats = "ats"
    pv = "pv"
    pvInverter = "pvInverter"
    battery = "battery"
    batteryInverter = "batteryInverter"
    hybridInverter = "hybridInverter"
    bus = "bus"
    mainPanel = "mainPanel"
    transformer = "transformer"
    capacitor = "capacitor"


@dual_dataclass
class PowerNode:
    """A node on the power one-line."""
    id: str
    kind: PowerNodeKind
    label: str
    sub: str | None = None
    sub_data: str | None = None


@dual_dataclass
class PowerEdge:
    """A directed connection between two power-one-line nodes."""
    id: str
    from_: str
    to: str
    label: str | None = None

    def __init__(
        self,
        id: str,
        from_: str | None = None,
        to: str | None = None,
        label: str | None = None,
        **kwargs: Any,
    ) -> None:
        fr = kwargs.pop("from", from_)
        if kwargs:
            raise TypeError(f"Unexpected keyword arguments: {list(kwargs.keys())}")
        if fr is None or to is None:
            raise TypeError("PowerEdge requires id, from/from_, and to")
        object.__setattr__(self, "id", str(id))
        object.__setattr__(self, "from_", str(fr))
        object.__setattr__(self, "to", str(to))
        object.__setattr__(self, "label", label)


# Expose .from attribute in Python via getattr fallback if accessed via getattr(edge, "from")
setattr(PowerEdge, "from", property(lambda self: self.from_))


class PowerInterlockKind(_DartStrEnum):
    """Whether an interlock is enforced mechanically or electrically."""
    mechanical = "mechanical"
    electrical = "electrical"


class PowerInterlockRelation(_DartStrEnum):
    """The relationship an interlock enforces between two nodes."""
    mutualExclusion = "mutualExclusion"
    sequence = "sequence"
    permissive = "permissive"


@dual_dataclass
class PowerInterlock:
    """A source interlock acting between two nodes."""
    id: str
    kind: PowerInterlockKind
    a_id: str
    b_id: str
    relation: PowerInterlockRelation
    note: str


@dual_dataclass
class PowerOneLine:
    """The hybrid power one-line: nodes, edges and source interlocks."""
    nodes: list[PowerNode]
    edges: list[PowerEdge]
    interlocks: list[PowerInterlock]
    genset_start: GensetStartResult | None = None
    genset_sizing: GeneratorResult | None = None
    genset_step_load: GensetStepLoadResult | None = None

    def node_of_kind(self, kind: PowerNodeKind) -> PowerNode | None:
        k = PowerNodeKind(kind)
        for n in self.nodes:
            if n.kind == k:
                return n
        return None

    @property
    def has_essential_bus(self) -> bool:
        return any(n.kind == PowerNodeKind.bus and n.id == "ess-bus" for n in self.nodes)

    @property
    def has_critical_bus(self) -> bool:
        return any(n.kind == PowerNodeKind.bus and n.id == "ups-bus" for n in self.nodes)


k_power_coupler_label: str = "coupler N.O."


def _fmt(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == float(_dart_round(vf)):
        return str(_dart_round(vf))
    return str(vf)


def _fmt1(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == float(_dart_round(vf)):
        return str(_dart_round(vf))
    return _dart_fixed(vf, 1)


def _essential_bus_sub(basis_kva: float, essential: ApparentPower | None) -> str:
    ess = essential.in_kilovolt_amperes if essential is not None else None
    if ess is None or ess <= 0.0:
        return f"{_fmt(basis_kva)} kVA"
    d = _fmt1(ess)
    b = _fmt1(basis_kva)
    return f"demand {d} kVA" if d == b else f"demand {d} kVA · genset basis {b} kVA"


@dual_dataclass
class SizedDistributedSources:
    """Named record ({SolarResult? solar, BatteryResult? battery, bool hybrid})."""
    solar: SolarResult | None
    battery: BatteryResult | None
    hybrid: bool

    def __iter__(self) -> Iterator[Any]:
        yield self.solar
        yield self.battery
        yield self.hybrid


@dual_dataclass
class DistributedSourceInverter:
    """Named record ({String kind, Power unitKw, int units})."""
    kind: str
    unit_kw: Power
    units: int

    def __iter__(self) -> Iterator[Any]:
        yield self.kind
        yield self.unit_kw
        yield self.units


def _demand_to_power(demand: ApparentPower) -> Power:
    return Power(demand.volt_amperes * k_generator_pf)


@dual_kwargs
def size_distributed_sources(
    sources: ElectricalSources,
    *,
    demand: ApparentPower,
    demand_power: Power | None = None,
) -> SizedDistributedSources:
    """Round 44 — distributed sources (PV array, battery bank) sized ONCE."""
    solar = sources.solar
    solar_result = (
        None
        if solar is None
        else size_solar(
            panel_wp=solar.panel_wp,
            panels=solar.panels,
            dc_ac_ratio=solar.dc_ac_ratio,
        )
    )
    batt = sources.battery
    battery_result = (
        None
        if batt is None
        else size_battery(
            demand_power if demand_power is not None else _demand_to_power(demand),
            autonomy_hours=batt.autonomy_hours,
            chemistry=batt.chemistry,
            apparent_load=demand,
        )
    )
    solar_on = solar_result is not None
    batt_on = battery_result is not None
    hyb_pref = (
        sources.hybrid_inverter
        if sources.hybrid_inverter is not None
        else (solar_on and batt_on)
    )
    hybrid = bool(hyb_pref) and (solar_on or batt_on)
    return SizedDistributedSources(
        solar=solar_result,
        battery=battery_result,
        hybrid=hybrid,
    )


def distributed_source_inverters(
    ds: SizedDistributedSources,
) -> list[DistributedSourceInverter]:
    """The inverter(s) the distributed sources need."""
    s = ds.solar
    b = ds.battery
    if ds.hybrid:
        s_kw = 0.0 if s is None else s.inverter_kw.in_kilo_watts * s.inverter_units
        b_kw = 0.0 if b is None else b.inverter_kw.in_kilo_watts * b.inverter_units
        if s_kw <= 0.0 and b_kw <= 0.0:
            return []
        if s_kw >= b_kw and s is not None:
            return [
                DistributedSourceInverter(
                    kind="hybrid",
                    unit_kw=s.inverter_kw,
                    units=s.inverter_units,
                )
            ]
        assert b is not None
        return [
            DistributedSourceInverter(
                kind="hybrid",
                unit_kw=b.inverter_kw,
                units=b.inverter_units,
            )
        ]

    out: list[DistributedSourceInverter] = []
    if s is not None and s.inverter_kw.in_kilo_watts > 0.0:
        out.append(
            DistributedSourceInverter(
                kind="pv",
                unit_kw=s.inverter_kw,
                units=s.inverter_units,
            )
        )
    if b is not None and b.inverter_kw.in_kilo_watts > 0.0:
        out.append(
            DistributedSourceInverter(
                kind="battery",
                unit_kw=b.inverter_kw,
                units=b.inverter_units,
            )
        )
    return out


def _hybrid_inverter_sub(
    solar: SolarResult | None,
    batt: BatteryResult | None,
) -> str | None:
    s = 0.0 if solar is None else solar.inverter_kw.in_kilo_watts * solar.inverter_units
    b = 0.0 if batt is None else batt.inverter_kw.in_kilo_watts * batt.inverter_units
    kw = s if s > b else b
    if kw <= 0.0:
        return None
    pick = solar if (s >= b and solar is not None) else None
    if pick is not None:
        return inverter_rating_label(pick.inverter_kw, pick.inverter_units)
    assert batt is not None
    return inverter_rating_label(batt.inverter_kw, batt.inverter_units)


def _size_gen(
    gen: GeneratorSource,
    demand: ApparentPower,
    backup_demand: ApparentPower | None,
    backup_power: Power | None,
    *,
    min_kva_for_start: ApparentPower | None = None,
    min_kva_for_ads: ApparentPower | None = None,
) -> GeneratorResult:
    backup = (
        backup_demand
        if backup_demand is not None
        else ApparentPower(demand.volt_amperes * gen.backup_fraction)
    )
    return size_generator(
        backup,
        mode=gen.mode,
        transfer=gen.transfer,
        forced_kva=gen.kva,
        forced_units=gen.units,
        backup_power=backup_power,
        min_kva_for_start=min_kva_for_start,
        min_kva_for_ads=min_kva_for_ads,
    )


@dual_kwargs
def build_power_one_line(
    sources: ElectricalSources,
    *,
    demand: ApparentPower,
    voltage: Voltage = Voltage(400.0),
    motors: Sequence[GensetMotor] = (),
    backup_demand: ApparentPower | None = None,
    backup_power: Power | None = None,
    demand_power: Power | None = None,
    utility_sub: str | None = None,
    supply_kind: Any = "pln",
    supply_capacity: ApparentPower | None = None,
    backup_fraction: float | None = None,
    main_panel_sub: str | None = None,
    main_bus_rating_a: float | None = None,
    transfer_sub: str | None = None,
    lv_sections: int = 1,
    transformer_label: str | None = None,
    mv_device: str | None = None,
    step_load: Power | None = None,
    capacitor: Any = None,
    min_kva_for_ads: ApparentPower | None = None,
    essential_demand: ApparentPower | None = None,
    transfer_label: str | None = None,
) -> PowerOneLine:
    """Build the hybrid power one-line from the sources design."""
    nodes: list[PowerNode] = []
    edges: list[PowerEdge] = []
    interlocks: list[PowerInterlock] = []

    e_idx = 0

    def add_edge(fr: str, to: str, label: str | None = None) -> None:
        nonlocal e_idx
        edges.append(PowerEdge(id=f"pe{e_idx}", from_=fr, to=to, label=label))
        e_idx += 1

    bus_sub = (
        f"{_fmt(voltage.volts)} V · TX-1"
        if lv_sections > 1
        else f"{_fmt(voltage.volts)} V"
    ) + ("" if main_bus_rating_a is None else f" · {_fmt(main_bus_rating_a)} A")

    nodes.append(
        PowerNode(
            id="bus",
            kind=PowerNodeKind.bus,
            label="LV section 1" if lv_sections > 1 else "Main LV bus",
            sub=bus_sub,
        )
    )
    nodes.append(
        PowerNode(
            id="main",
            kind=PowerNodeKind.mainPanel,
            label="Main panel",
            sub=main_panel_sub,
            sub_data=main_panel_sub,
        )
    )
    add_edge("bus", "main")

    sk_str = str(getattr(supply_kind, "value", supply_kind))
    gen_primary = sk_str == "generator"
    cap = supply_capacity.in_kilovolt_amperes if supply_capacity is not None else None
    cap_text = f"{_fmt(cap)} kVA" if (cap is not None and cap > 0.0) else None
    head_id = "utility" if sk_str == "pln" else "supply"
    mv_chain = sk_str == "pln" and transformer_label is not None and lv_sections <= 1
    utility_out = "tx" if mv_chain else head_id

    gen = sources.generator
    gen_result = (
        None
        if gen is None
        else _size_gen(
            gen,
            demand,
            backup_demand,
            backup_power,
            min_kva_for_start=genset_start_floor_kva(motors),
            min_kva_for_ads=min_kva_for_ads,
        )
    )
    genset_start = (
        None
        if gen_result is None
        else assess_genset_start(
            ApparentPower.kilovolt_amperes(
                gen_result.rating_kva.in_kilovolt_amperes * gen_result.units
            ),
            motors=motors,
        )
    )

    if gen_primary:
        if cap is not None and cap > 0.0:
            plant_kva: float | None = cap
        elif gen_result is not None:
            plant_kva = gen_result.rating_kva.in_kilovolt_amperes * gen_result.units
        else:
            plant_kva = None
    else:
        plant_kva = None

    plant_start = (
        None
        if (plant_kva is None or plant_kva <= 0.0)
        else assess_genset_start(ApparentPower.kilovolt_amperes(plant_kva), motors=motors)
    )

    if sk_str == "pln":
        mv_dev_txt = "" if mv_device is None else f" ({mv_device})"
        u_sub = (
            f"MV supply {_fmt(mv_voltage_v / 1000.0)} kV + MV main{mv_dev_txt}"
            if mv_chain
            else (utility_sub if utility_sub is not None else f"{_fmt(voltage.volts)} V LV")
        )
        nodes.append(
            PowerNode(
                id="utility",
                kind=PowerNodeKind.utility,
                label="PLN utility",
                sub=u_sub,
            )
        )
        if mv_chain:
            assert transformer_label is not None
            nodes.append(
                PowerNode(
                    id="tx",
                    kind=PowerNodeKind.transformer,
                    label=transformer_label,
                    sub=f"{_fmt(voltage.volts)} V LV",
                )
            )
            add_edge("utility", "tx")
    elif sk_str == "generator":
        dip = (
            f" · start dip {plant_start.estimated_dip_pct}% over"
            if (plant_start is not None and not plant_start.acceptable)
            else ""
        )
        fig = cap_text
        if fig is None and gen_result is not None:
            u_pref = f"{gen_result.units} x " if gen_result.units > 1 else ""
            fig = f"{u_pref}{_fmt(gen_result.rating_kva.in_kilovolt_amperes)} kVA"
        parts: list[str] = []
        if fig is not None:
            parts.append(fig)
        if gen is not None:
            parts.append(gen.mode.label)
        nodes.append(
            PowerNode(
                id="supply",
                kind=PowerNodeKind.generator,
                label="GENSET SUPPLY",
                sub=None if (not parts and not dip) else f"{' '.join(parts)}{dip}",
            )
        )
    else:
        nodes.append(
            PowerNode(
                id="supply",
                kind=PowerNodeKind.pv,
                label="PV SUPPLY",
                sub=cap_text,
            )
        )

    ds = size_distributed_sources(sources, demand=demand, demand_power=demand_power)
    solar_result = ds.solar
    battery_result = ds.battery
    hybrid = ds.hybrid

    eff_bf = backup_fraction if backup_fraction is not None else (gen.backup_fraction if gen is not None else 1.0)
    essential_split = (
        gen is not None
        and not gen_primary
        and not hybrid
        and eff_bf < 1.0
    )
    backed_bus = "bus"

    grid_out = utility_out
    gen_node_id = head_id if gen_primary else "gen"

    if gen_primary:
        if not hybrid:
            add_edge(utility_out, "bus", "genset")
    elif gen_result is not None and gen is not None:
        manual_transfer = gen.transfer.is_manual
        dip_tag = (
            f" · start dip {genset_start.estimated_dip_pct}% over"
            if (genset_start is not None and not genset_start.acceptable)
            else ""
        )
        u_pref = f"{gen_result.units} x " if gen_result.units > 1 else ""
        nodes.append(
            PowerNode(
                id="gen",
                kind=PowerNodeKind.generator,
                label="Generator",
                sub=(
                    f"{u_pref}{_fmt(gen_result.rating_kva.in_kilovolt_amperes)} kVA "
                    f"{gen.mode.label}{dip_tag}"
                ),
            )
        )
        nodes.append(
            PowerNode(
                id="ats",
                kind=PowerNodeKind.ats,
                label=transfer_label if transfer_label is not None else ("COS" if manual_transfer else "ATS"),
                sub=(
                    ("manual changeover" if manual_transfer else "transfer switch")
                    + ("" if transfer_sub is None else f" · {transfer_sub}")
                ),
                sub_data=transfer_sub,
            )
        )
        grid_out = "ats"
        if essential_split:
            nodes.append(
                PowerNode(
                    id="ess-bus",
                    kind=PowerNodeKind.bus,
                    label="Essential bus",
                    sub=_essential_bus_sub(
                        gen_result.backup_kva.in_kilovolt_amperes,
                        essential_demand,
                    ),
                )
            )
            add_edge(utility_out, "bus", "mains")
            add_edge("bus", "ats", "normal")
            add_edge("gen", "ats", "genset")
            add_edge("ats", "ess-bus")
            backed_bus = "ess-bus"
        else:
            add_edge(utility_out, "ats", "mains")
            add_edge("gen", "ats", "genset")
            if not hybrid:
                add_edge("ats", "bus")

        interlocks.append(
            PowerInterlock(
                id="il-ats-mech",
                kind=PowerInterlockKind.mechanical,
                a_id=head_id,
                b_id="gen",
                relation=PowerInterlockRelation.mutualExclusion,
                note=(
                    "Mains and generator must never be paralleled — the changeover (COS) is break-before-make by construction."
                    if manual_transfer
                    else "Mains and generator must never be paralleled — mechanical interlock at the ATS."
                ),
            )
        )
        interlocks.append(
            PowerInterlock(
                id="il-ats-elec",
                kind=PowerInterlockKind.electrical,
                a_id=head_id,
                b_id="gen",
                relation=PowerInterlockRelation.mutualExclusion,
                note=(
                    "Manual transfer: an operator must start the genset and switch — the backed loads see an outage until then."
                    if manual_transfer
                    else "Cross-wired electrical interlock + break-before-make transfer (mains-failure sensing)."
                ),
            )
        )
    elif not hybrid:
        add_edge(utility_out, "bus", "mains")

    if hybrid:
        nodes.append(
            PowerNode(
                id="hinv",
                kind=PowerNodeKind.hybridInverter,
                label="Hybrid inverter",
                sub=_hybrid_inverter_sub(solar_result, battery_result),
            )
        )
        if solar_result is not None:
            nodes.append(
                PowerNode(
                    id="pv",
                    kind=PowerNodeKind.pv,
                    label="Solar array",
                    sub=f"{_fmt(solar_result.array_kwp.in_kilo_watts)} kWp",
                )
            )
            add_edge("pv", "hinv", "DC")
        if battery_result is not None:
            nodes.append(
                PowerNode(
                    id="batt",
                    kind=PowerNodeKind.battery,
                    label="Battery",
                    sub=f"{_fmt(battery_result.installed_kwh.in_kilowatt_hours)} kWh",
                )
            )
            add_edge("batt", "hinv", "DC")
        add_edge(grid_out, "hinv", "AC grid")
        add_edge("hinv", "bus", "AC")
        interlocks.append(
            PowerInterlock(
                id="il-hybrid",
                kind=PowerInterlockKind.electrical,
                a_id="hinv",
                b_id="bus",
                relation=PowerInterlockRelation.permissive,
                note=(
                    "Anti-islanding + transfer: the hybrid inverter disconnects export on grid loss and re-feeds the essential bus from PV/battery (island/UPS mode)."
                ),
            )
        )
        if gen_result is not None or gen_primary:
            interlocks.append(
                PowerInterlock(
                    id="il-hybrid-gen",
                    kind=PowerInterlockKind.electrical,
                    a_id="hinv",
                    b_id=gen_node_id,
                    relation=PowerInterlockRelation.permissive,
                    note=(
                        "On generator supply the hybrid inverter must stop exporting (charge-only / derate) — a standby genset cannot absorb reverse feed."
                    ),
                )
            )
    else:
        if solar_result is not None:
            nodes.append(
                PowerNode(
                    id="pv",
                    kind=PowerNodeKind.pv,
                    label="Solar array",
                    sub=f"{_fmt(solar_result.array_kwp.in_kilo_watts)} kWp",
                )
            )
            nodes.append(
                PowerNode(
                    id="pvinv",
                    kind=PowerNodeKind.pvInverter,
                    label="PV inverter",
                    sub=inverter_rating_label(
                        solar_result.inverter_kw, solar_result.inverter_units
                    ),
                )
            )
            add_edge("pv", "pvinv")
            add_edge("pvinv", "bus", "AC")
            interlocks.append(
                PowerInterlock(
                    id="il-pv",
                    kind=PowerInterlockKind.electrical,
                    a_id="pvinv",
                    b_id="bus",
                    relation=PowerInterlockRelation.permissive,
                    note=(
                        "Hybrid: PV + battery island the essential bus on grid loss."
                        if battery_result is not None
                        else "Anti-islanding: the grid-tied PV inverter disconnects within ~2 s on grid loss."
                    ),
                )
            )
            if gen_result is not None or gen_primary:
                interlocks.append(
                    PowerInterlock(
                        id="il-pv-gen",
                        kind=PowerInterlockKind.electrical,
                        a_id="pvinv",
                        b_id=gen_node_id,
                        relation=PowerInterlockRelation.permissive,
                        note=(
                            "On generator supply the PV inverter must disconnect or derate — a standby genset cannot absorb reverse PV feed."
                        ),
                    )
                )

        if battery_result is not None:
            nodes.append(
                PowerNode(
                    id="batt",
                    kind=PowerNodeKind.battery,
                    label="Battery",
                    sub=f"{_fmt(battery_result.installed_kwh.in_kilowatt_hours)} kWh",
                )
            )
            nodes.append(
                PowerNode(
                    id="battinv",
                    kind=PowerNodeKind.batteryInverter,
                    label="Battery inverter",
                    sub=inverter_rating_label(
                        battery_result.inverter_kw, battery_result.inverter_units
                    ),
                )
            )
            add_edge("batt", "battinv")
            if essential_split:
                nodes.append(
                    PowerNode(
                        id="ups-bus",
                        kind=PowerNodeKind.bus,
                        label="UPS / critical bus",
                        sub=f"{_fmt(battery_result.critical_load.in_kilo_watts)} kW",
                    )
                )
                add_edge(backed_bus, "battinv", "charge")
                add_edge("battinv", "ups-bus", "UPS")
                interlocks.append(
                    PowerInterlock(
                        id="il-batt",
                        kind=PowerInterlockKind.electrical,
                        a_id="battinv",
                        b_id="ups-bus",
                        relation=PowerInterlockRelation.sequence,
                        note=(
                            "Double-conversion UPS: the critical bus rides the battery through any transfer gap (genset start, ATS changeover)."
                        ),
                    )
                )
            else:
                add_edge("battinv", backed_bus, "AC")
                interlocks.append(
                    PowerInterlock(
                        id="il-batt",
                        kind=PowerInterlockKind.electrical,
                        a_id="battinv",
                        b_id=backed_bus,
                        relation=PowerInterlockRelation.sequence,
                        note=(
                            "Battery inverter transfers the essential load on outage (UPS / island mode)."
                        ),
                    )
                )

    if lv_sections > 1 and sk_str == "pln":
        for i in range(lv_sections, 1, -1):
            add_edge(head_id, f"bus-s{i}", f"TX-{i}")
        for i in range(2, lv_sections + 1):
            sec_id = f"bus-s{i}"
            prev = "bus" if i == 2 else f"bus-s{i - 1}"
            nodes.insert(
                0,
                PowerNode(
                    id=sec_id,
                    kind=PowerNodeKind.bus,
                    label=f"LV section {i}",
                    sub=f"{_fmt(voltage.volts)} V · TX-{i}",
                ),
            )
            add_edge(prev, sec_id, k_power_coupler_label)
            interlocks.append(
                PowerInterlock(
                    id=f"il-coupler-{i}",
                    kind=PowerInterlockKind.mechanical,
                    a_id=prev,
                    b_id=sec_id,
                    relation=PowerInterlockRelation.mutualExclusion,
                    note=(
                        f"Bus coupler normally open: LV sections {i - 1} and {i} are "
                        f"never paralleled (each section carries its own transformer "
                        f"fault); close the coupler only with one incomer open."
                    ),
                )
            )

    if capacitor is not None:
        cap_head = (
            capacitor["head"]
            if isinstance(capacitor, dict)
            else getattr(capacitor, "head")
        )
        cap_sub = (
            capacitor["sub"]
            if isinstance(capacitor, dict)
            else getattr(capacitor, "sub")
        )
        nodes.append(
            PowerNode(
                id="cap",
                kind=PowerNodeKind.capacitor,
                label=cap_head,
                sub=cap_sub,
            )
        )
        add_edge("bus", "cap")

    return PowerOneLine(
        nodes=nodes,
        edges=edges,
        interlocks=interlocks,
        genset_start=plant_start if gen_primary else genset_start,
        genset_step_load=(
            None
            if (gen_primary or gen_result is None or step_load is None)
            else genset_step_load_check(
                rated_kva=ApparentPower.kilovolt_amperes(
                    gen_result.rating_kva.in_kilovolt_amperes * gen_result.units
                ),
                step_w=step_load,
            )
        ),
        genset_sizing=None if gen_primary else gen_result,
    )


export_camel_aliases(globals())
