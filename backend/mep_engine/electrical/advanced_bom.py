"""Round 21 (bom-quote-5) — the bill-of-materials lines for the gear the
advanced study designs (starter/control-assembly devices, genset + ATS, SPDs,
earth-electrode rods, main earthing conductor, containment, metering, etc.).

Ported verbatim from packages/mechx_engine/lib/electrical/advanced_bom.dart.
"""
from __future__ import annotations

from collections.abc import Mapping
import math
import re

from ..sizing._types import dual_kwargs, export_camel_aliases
from ..standards.puil import ElectricalStandardsProfile, PuilProfile
from ..units import Power
from .bom import BomLine, k_elec_price_key_prefix
from .catalog import PartCategory
from .containment import ContainmentResult, ContainmentRoute
from .control.starter import ControlAssembly, DeviceCategory
from .earthing import EarthingSystem, tn_main_earthing_conductor
from .electrode import ElectrodeDesign
from .load_kind import LoadKind
from .metering import MeteringKind, MeteringSpec
from .model import ElectricalProject, ElectricalSystem
from .panel_results import ElectricalSystemResult
from .power_factor import PowerFactorResult, capacitor_banks_to_procure
from .power_oneline import distributed_source_inverters, size_distributed_sources
from .sizing import _dart_fixed, _dart_round, size_cable
from .sources import GeneratorTransfer, size_generator
from .spd import SpdRecommendation

_KEY_TOKEN_NON_ALNUM = re.compile(r"[^a-z0-9.]+")
_KEY_TOKEN_EDGE_DASH = re.compile(r"^-+|-+$")


def _fmt(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == float(_dart_round(vf)):
        return str(_dart_round(vf))
    return str(vf)


def _key_token(s: str) -> str:
    """A price-key-safe token: lower case, runs of anything but [a-z0-9.] -> '-'."""
    s1 = _KEY_TOKEN_NON_ALNUM.sub("-", s.lower())
    return _KEY_TOKEN_EDGE_DASH.sub("", s1)


@dual_kwargs
def advanced_bom_lines(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    *,
    control_assemblies: Mapping[str, ControlAssembly] | None = None,
    spd: Mapping[str, SpdRecommendation] | None = None,
    electrode: ElectrodeDesign | None = None,
    power_factor: PowerFactorResult | None = None,
    containment: Mapping[str, ContainmentResult] | None = None,
    metering: Mapping[str, MeteringSpec] | None = None,
    profile: ElectricalStandardsProfile | None = None,
) -> list[BomLine]:
    """The advanced-study BOM lines."""
    assemblies_map = control_assemblies if control_assemblies is not None else {}
    spd_map = spd if spd is not None else {}
    containment_map = containment if containment is not None else {}
    metering_map = metering if metering is not None else {}
    prof = profile if profile is not None else PuilProfile()

    lines: list[BomLine] = []
    circuit_name: dict[str, str] = {
        c.id: c.name
        for p in project.panels
        for c in p.circuits
    }
    panel_name: dict[str, str] = {p.id: p.name for p in project.panels}
    panel_system: dict[str, ElectricalSystem] = {p.id: p.system for p in project.panels}

    # ── Starter / control gear (contactors, overloads, timers, VFDs ...) ────
    for cid in sorted(assemblies_map.keys()):
        a = assemblies_map[cid]
        for d in a.devices:
            if d.category == DeviceCategory.breaker or d.qty <= 0:
                continue
            rating = "" if d.rating is None else f" {d.rating}"
            rating_token = "" if d.rating is None else _key_token(d.rating)
            legacy_rating_key = "" if d.rating is None else f":{rating_token}"
            role_token = _key_token(d.role)
            rating_key = "" if not rating_token else f":{rating_token}"
            loc = circuit_name.get(cid, cid)
            lines.append(
                BomLine(
                    description=f"{d.role}{rating} — {loc}",
                    location=loc,
                    qty=float(d.qty),
                    category=PartCategory.accessory,
                    price_key=f"{k_elec_price_key_prefix}control:{d.category.name}:{role_token}{rating_key}",
                    legacy_price_key=f"{k_elec_price_key_prefix}control:{d.category.name}{legacy_rating_key}",
                )
            )

    # ── Genset (per-set kVA x n) + ATS — the SAME sizing as G-01 ───────────
    gen = None if project.sources is None else project.sources.generator
    if gen is not None:
        demand = sys.supply.demand_va.in_kilovolt_amperes
        sel_kva: float | None = None
        sel_units: int = 1
        if gen.kva is not None:
            sel_kva = gen.kva.in_kilovolt_amperes
            sel_units = gen.units
        elif demand > 0:
            from .advanced_study import genset_ads_floor_for, genset_start_floor_for
            from .genset_backup import genset_backup_demand_va, genset_backup_demand_w

            r = size_generator(
                genset_backup_demand_va(project, sys),
                mode=gen.mode,
                transfer=gen.transfer,
                backup_power=genset_backup_demand_w(project, sys),
                min_kva_for_start=genset_start_floor_for(
                    project, sys, assemblies=assemblies_map
                ),
                min_kva_for_ads=genset_ads_floor_for(sys),
            )
            sel_kva = r.rating_kva.in_kilovolt_amperes
            sel_units = r.units

        if sel_kva is not None and sel_kva > 0:
            kva = _fmt(float(_dart_round(sel_kva)))
            lines.append(
                BomLine(
                    description=f"Genset {kva} kVA {gen.mode.name} — G-01",
                    qty=float(sel_units),
                    category=PartCategory.accessory,
                    price_key=f"{k_elec_price_key_prefix}genset:{kva}kva",
                )
            )
            total_kva = _fmt(float(_dart_round(sel_kva * sel_units)))
            plant = f"{sel_units} x {kva} kVA ({total_kva} kVA)" if sel_units > 1 else f"{kva} kVA"
            lines.append(
                BomLine(
                    description=(
                        f"Automatic transfer switch (ATS) for {plant} genset — G-01"
                        if gen.transfer == GeneratorTransfer.ats
                        else f"Manual changeover switch (COS) for {plant} genset — G-01"
                    ),
                    qty=1.0,
                    category=PartCategory.accessory,
                    price_key=f"{k_elec_price_key_prefix}transfer:{gen.transfer.name}:{total_kva}kva",
                )
            )
            if sel_units > 1:
                lines.append(
                    BomLine(
                        description=f"Genset synchronising panel {sel_units} x {kva} kVA — G-01",
                        qty=1.0,
                        category=PartCategory.accessory,
                        price_key=f"{k_elec_price_key_prefix}synchronising-panel:{sel_units}x{kva}kva",
                    )
                )

    # ── Distributed sources (battery bank, PV modules, inverters) ──────────
    lines.extend(distributed_source_bom_lines(project, sys))

    # ── Capacitor banks ────────────────────────────────────────────────────
    for b in capacitor_banks_to_procure(project, power_factor):
        k = _fmt(float(_dart_fixed(b.kvar, 1)))
        if b.recommended:
            det_desc = ", detuned 7 %" if b.detuned else ""
            det_key = ":detuned" if b.detuned else ""
            lines.append(
                BomLine(
                    description=f"Capacitor bank (APFC, recommended) {k} kvar, {b.steps} steps{det_desc}",
                    qty=float(b.units),
                    category=PartCategory.accessory,
                    price_key=f"{k_elec_price_key_prefix}capacitor-bank:{k}kvar{det_key}",
                )
            )
            continue
        where = "LV main bus" if b.panel_id is None else panel_name.get(b.panel_id, b.panel_id)
        lines.append(
            BomLine(
                description=f"Capacitor bank {k} kvar — {where}",
                location=where,
                qty=1.0,
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}capacitor-bank:{k}kvar",
            )
        )

    # ── Customer transformer(s) of a declared / study MV service ───────────
    from .advanced_study import (
        origin_panel_ids_of,
        service_section_of_root,
        service_transformer,
    )

    tx = service_transformer(project, sys)
    if tx is not None:
        tx_kva = float(tx.kva if hasattr(tx, "kva") else tx[0])
        tx_units = int(tx.units if hasattr(tx, "units") else tx[1])
        if tx_kva > 0:
            k = _fmt(float(_dart_round(tx_kva)))
            lines.append(
                BomLine(
                    description=f"Transformer {k} kVA",
                    qty=float(tx_units),
                    category=PartCategory.accessory,
                    price_key=f"{k_elec_price_key_prefix}transformer:{k}kva",
                )
            )

    # ── Surge protective devices, one per recommending board ───────────────
    for pid in sorted(spd_map.keys()):
        r = spd_map[pid]
        if not r.recommended:
            continue
        uc = _fmt(float(_dart_round(r.uc_v)))
        three_phase = panel_system.get(pid) != ElectricalSystem.singlePhase
        conn = f"{3 if three_phase else 1}+{'1' if r.npe_uc_v is not None else 'N'}"
        loc = panel_name.get(pid, pid)
        lines.append(
            BomLine(
                description=f"SPD {r.type.label} {conn} Uc {uc} V — {loc}",
                location=loc,
                qty=1.0,
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}spd:{r.type.name}:{uc}v:{conn.lower()}",
            )
        )

    # ── Earth electrode rods (only when the electrode is designed) ─────────
    if electrode is not None and electrode.rod_count > 0:
        length_str = _fmt(electrode.rod_length_m)
        dia_str = _fmt(electrode.rod_diameter_mm)
        lines.append(
            BomLine(
                description=f"Earth electrode rod Ø{dia_str} mm × {length_str} m",
                qty=float(electrode.rod_count),
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}earth-rod:{dia_str}mm:{length_str}m",
            )
        )

    # ── Main earthing conductor (BC bare copper, MET -> electrode) ─────────
    met = sys.earthing.main_earthing_per_conductor_mm2
    met_count = sys.earthing.main_earthing_conductor_count
    if sys.panels and met > 0:
        csa = _fmt(met)
        tail = (
            f"({met_count} in parallel, lot each, run length per site)"
            if met_count > 1
            else "(lot, run length per site)"
        )
        lines.append(
            BomLine(
                description=f"Main earthing conductor BC 1x{csa} mm² {tail}",
                qty=float(met_count),
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}earthing:bc:{csa}",
            )
        )

    # ── Sectioned service transformer neutral earthing conductors ──────────
    section_of = service_section_of_root(project, sys)
    if section_of:
        origin = origin_panel_ids_of(sys, project)
        by_section: dict[int, str] = {}
        for pid in sys.order:
            sec = section_of.get(pid)
            r = sys.panels.get(pid)
            if sec is None or r is None or pid not in origin:
                continue
            cur = by_section.get(sec)
            a = r.incomer.breaker.rating_a.amperes
            b = -1.0 if cur is None else sys.panels[cur].incomer.breaker.rating_a.amperes
            if cur is None or a > b + 1e-9 or (abs(a - b) <= 1e-9 and pid < cur):
                by_section[sec] = pid
        tn = sys.earthing.system in (EarthingSystem.tnS, EarthingSystem.tnCs)
        for sec in sorted(by_section.keys()):
            pid = by_section[sec]
            in_a = sys.panels[pid].incomer.breaker.rating_a
            if tn:
                cable = size_cable(
                    prof,
                    design_current=in_a,
                    breaker_rating=in_a,
                    derating_factor=1.0,
                    min_section_mm2=4.0,
                )
                m = tn_main_earthing_conductor(
                    prof,
                    prof.pe_conductor_size_mm2(cable.csa_mm2),
                    runs_per_phase=cable.runs_per_phase if cable.runs_per_phase is not None else 1,
                )
                per = m.per_conductor_mm2
                count = m.count
            else:
                per = sys.earthing.main_earthing_per_conductor_mm2
                count = sys.earthing.main_earthing_conductor_count
            if per <= 0:
                continue
            csa = _fmt(per)
            board = panel_name.get(pid, pid)
            tail = (
                f"({count} in parallel, lot each, run length per site)"
                if count > 1
                else "(lot, run length per site)"
            )
            lines.append(
                BomLine(
                    description=(
                        f"Transformer neutral (star-point) earthing conductor "
                        f"BC 1x{csa} mm² — TX-{sec + 1} section ({board}) {tail}"
                    ),
                    location=board,
                    qty=float(count),
                    category=PartCategory.accessory,
                    price_key=f"{k_elec_price_key_prefix}earthing:bc:{csa}",
                )
            )

    # ── Main protective bonding conductor ──────────────────────────────────
    bond = sys.earthing.main_bonding_conductor_mm2
    if sys.panels and bond > 0:
        csa = _fmt(bond)
        lines.append(
            BomLine(
                description=f"Main protective bonding conductor 1x{csa} mm² (lot, run length per site)",
                qty=1.0,
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}earthing:bonding:{csa}",
            )
        )

    lines.extend(containment_bom_lines(sys, containment_map))
    lines.extend(metering_bom_lines(project, metering_map))
    return lines


def distributed_source_bom_lines(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
) -> list[BomLine]:
    """The distributed-source take-off: battery bank, PV modules, inverters."""
    src = project.sources
    if src is None or (src.solar is None and src.battery is None):
        return []
    ds = size_distributed_sources(
        src,
        demand=sys.supply.demand_va,
        demand_power=Power(sys.supply.demand_w),
    )
    out: list[BomLine] = []
    b = ds.battery
    if b is not None and b.installed_kwh.in_kilowatt_hours > 0:
        kwh = _fmt(_dart_round(b.installed_kwh.in_kilowatt_hours * 100.0) / 100.0)
        mod = _fmt(_dart_round(b.module_kwh.in_kilowatt_hours * 100.0) / 100.0)
        out.append(
            BomLine(
                description=(
                    f"Battery bank {kwh} kWh {b.chemistry.label} "
                    f"({b.module_count} x {mod} kWh modules) — BAT-01"
                ),
                qty=1.0,
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}battery:{kwh}kwh:{b.chemistry.name}",
            )
        )
    s = ds.solar
    if s is not None and s.panel_count > 0:
        kwp = _fmt(_dart_round(s.array_kwp.in_kilo_watts * 100.0) / 100.0)
        out.append(
            BomLine(
                description=f"PV module {s.panel_wp} Wp (array {kwp} kWp) — PV-01",
                qty=float(s.panel_count),
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}pv-module:{s.panel_wp}wp",
            )
        )
    for inv in distributed_source_inverters(ds):
        kw = _fmt(inv.unit_kw.in_kilo_watts)
        if inv.kind == "hybrid":
            label = "Hybrid inverter"
        elif inv.kind == "pv":
            label = "PV inverter"
        else:
            label = "Battery inverter"
        out.append(
            BomLine(
                description=f"{label} {kw} kW — INV-01",
                qty=float(inv.units),
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}inverter:{inv.kind}:{kw}kw",
            )
        )
    return out


def containment_bom_lines(
    sys: ElectricalSystemResult,
    containment: Mapping[str, ContainmentResult],
) -> list[BomLine]:
    """The containment take-off: PVC conduit metres and cable tray metres."""
    conduit_m: dict[int, float] = {}
    tray_m: dict[int, float] = {}
    for pid in sorted(sys.panels.keys()):
        study = containment.get(pid)
        if study is None:
            continue
        spec_by_id = {c.circuit_id: c for c in study.conduits}
        for c in sys.panels[pid].circuits:
            if c.load_kind == LoadKind.spare or c.length_m <= 0:
                continue
            cc = spec_by_id.get(c.circuit_id)
            if cc is None:
                continue
            if cc.conduit.route == ContainmentRoute.clipped:
                continue
            if cc.conduit.issues_conduit:
                mm = _dart_round(cc.conduit.conduit_size_mm)
                conduit_m[mm] = conduit_m.get(mm, 0.0) + c.length_m * cc.count
            else:
                w = _dart_round(study.tray.width_mm)
                tray_m[w] = tray_m.get(w, 0.0) + c.length_m

    def m1(v: float) -> float:
        return float(_dart_round(v * 10.0)) / 10.0

    out: list[BomLine] = []
    for mm in sorted(conduit_m.keys()):
        out.append(
            BomLine(
                description=f"PVC conduit {mm}mm",
                qty=m1(conduit_m[mm]),
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}containment:conduit:{mm}",
            )
        )
    for w in sorted(tray_m.keys()):
        out.append(
            BomLine(
                description=f"Cable tray {w}mm (per-run metres, verify shared routes)",
                qty=m1(tray_m[w]),
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}containment:tray:{w}",
            )
        )
    return out


def metering_bom_lines(
    project: ElectricalProject,
    metering: Mapping[str, MeteringSpec],
) -> list[BomLine]:
    """The metering take-off, matching the instruments drawn on the board schedule."""
    out: list[BomLine] = []
    panels = sorted(project.panels, key=lambda p: p.id)
    for p in panels:
        three_phase = p.system == ElectricalSystem.threePhase
        if not three_phase and not p.submeter:
            continue
        m = metering.get(p.id)
        if m is None:
            continue
        where = p.name
        if three_phase:
            for label, key in (
                ("Voltmeter", "voltmeter"),
                ("Ammeter", "ammeter"),
                ("Frequency meter", "frequency"),
            ):
                out.append(
                    BomLine(
                        description=f"{label} (panel) — {where}",
                        location=where,
                        qty=1.0,
                        category=PartCategory.accessory,
                        price_key=f"{k_elec_price_key_prefix}meter:{key}",
                    )
                )
        direct = m.metering == MeteringKind.direct
        out.append(
            BomLine(
                description=(
                    f"kWh meter, direct (whole-current) — {where}"
                    if direct
                    else f"kWh meter, CT-operated — {where}"
                ),
                location=where,
                qty=1.0,
                category=PartCategory.accessory,
                price_key=f"{k_elec_price_key_prefix}meter:kwh:{'direct' if direct else 'ct'}",
            )
        )
        if not direct and m.ct_ratio is not None:
            cls = m.ct_class if m.ct_class is not None else ""
            special = " (special ratio required)" if m.ladder_exceeded else ""
            out.append(
                BomLine(
                    description=f"Current transformer {m.ct_ratio}A cl.{cls}{special} — {where}",
                    location=where,
                    qty=3.0 if three_phase else 1.0,
                    category=PartCategory.accessory,
                    price_key=f"{k_elec_price_key_prefix}ct:{_key_token(m.ct_ratio)}:{_key_token(cls)}",
                )
            )
    return out


export_camel_aliases(globals())
