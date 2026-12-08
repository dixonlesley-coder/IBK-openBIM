"""A8 advanced-study BUNDLING layer — the single pure, derived pass that runs
every landed advanced electrical module over an already-solved system and
collects their results into one AdvancedStudy record.

Ported verbatim from packages/mechx_engine/lib/electrical/advanced_study.dart.
"""
from __future__ import annotations

from dataclasses import field
import math
from typing import Any, Callable, Iterable, Mapping, NamedTuple, Sequence

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.puil import BreakerClass, ElectricalStandardsProfile
from ..units import ApparentPower, Current, Power, Voltage
from .arc_flash import ArcFlashResult, estimate_arc_flash
from .compute import circuit_is_three_phase, k_three_phase_service_line_voltage_v
from .connectivity import study_service_root_ids
from .containment import ConduitSpec, ContainmentResult, containment_for, effective_install_method
from .control import motor_flc, motor_flc_1ph
from .control.starter import ControlAssembly, StarterType, apply_starter_template, effective_starter_type
from .control.starting import starting_analysis
from .diversity_library import diversity_library_verify_items
from .earthing import EarthingSystem, k_tt_touch_voltage_limit_v, tt_rcd_touch_voltage_ok
from .electrode import ElectrodeDesign, design_electrode
from .enclosure import (
    EnclosureResult,
    Ventilation,
    estimate_enclosure,
    max_internal_temp_rise_k,
    switchgear_loss_w,
)
from .fault import (
    CircuitFaultResult,
    FaultStudyResult,
    PanelFaultResult,
    default_lv_utility_fault_ka,
    estimated_service_fault_level_a,
    fault_study,
    max_estimated_service_fault_ka,
    on_site_source_fault_a,
    service_fault_estimate_verify_items,
    solved_run_length_m,
)
from .genset_backup import (
    alternator_basis,
    effective_generator_backup_fraction,
    essential_demand_va,
    genset_backed_panel_ids,
    genset_backup_demand_va,
    genset_backup_demand_w,
    genset_backup_warnings,
    service_system_of,
    worst_phase_demand_va,
)
from .harmonics import HarmonicsResult, ThdBand, estimate_harmonics
from .lightning import LightningRisk, assess_lightning, collection_area
from .load_kind import LoadKind
from .metering import MeteringSpec, meter_for
from .model import (
    ElectricalCircuit,
    ElectricalPanel,
    ElectricalProject,
    ElectricalSystem,
    SupplyKind,
)
from .panel_results import (
    ElectricalCircuitResult,
    ElectricalPanelResult,
    ElectricalSystemResult,
    ElectricalWarning,
    WarningSeverity,
)
from .power_factor import (
    PowerFactorResult,
    capacitor_banks_to_procure,
    installed_capacitor_banks,
    is_drive_fed_circuit,
    power_factor_correction,
)
from .power_oneline import (
    PowerOneLine,
    build_power_one_line,
    distributed_source_inverters,
    size_distributed_sources,
)
from .results import BusbarWithstand
from .sizing import _dart_round
from .sources import (
    GeneratorTransfer,
    GensetMotor,
    genset_start_floor_kva,
    k_alternator_subtransient_xd_pu,
    k_alternator_transient_xd_pu,
    k_generator_pf,
    k_genset_first_step_fraction,
    k_max_start_voltage_dip_pct,
    size_generator,
)
from .spd import SpdRecommendation, recommend_spd
from .supply_design import (
    MvTransformerProtection,
    SupplyDesign,
    SupplyLevel,
    declared_service_transformer,
    determine_supply,
    is_declared_mv_service,
    minimal_max_section_load,
    mv_transformer_protection,
    recommended_daya,
    section_assignment,
    service_sections,
    single_phase_lv_supply_note,
)
from .ups import k_ups_input_factor

_mcb_clearing_time_s: float = 0.05
_mccb_clearing_time_s: float = 0.2
_acb_clearing_time_s: float = 0.5


def arc_flash_clearing_time_s(c: BreakerClass) -> float:
    """The arc-flash clearing time for a breaker class (s)."""
    if c == BreakerClass.mcb:
        return _mcb_clearing_time_s
    if c == BreakerClass.mccb:
        return _mccb_clearing_time_s
    return _acb_clearing_time_s


_base_enclosure_heat_w: float = 25.0


@dual_dataclass
class AdvancedStudy:
    """The bundled advanced-study result."""
    fault: FaultStudyResult
    supply: SupplyDesign
    recommended_daya_va: float | None
    power_factor: PowerFactorResult
    control_assemblies: dict[str, ControlAssembly]
    harmonics: dict[str, HarmonicsResult | None]
    arc_flash: dict[str, ArcFlashResult | None]
    containment: dict[str, ContainmentResult]
    enclosure: dict[str, EnclosureResult]
    metering: dict[str, MeteringSpec]
    spd: dict[str, SpdRecommendation]
    bom: Any
    verify_items: list[str]
    recommended_daya_three_phase: bool = True
    lightning: LightningRisk | None = None
    electrode: ElectrodeDesign | None = None
    power_one_line: PowerOneLine | None = None
    warnings: list[ElectricalWarning] = field(default_factory=list)
    genset_ads_failed_circuit_ids: set[str] = field(default_factory=set)

    @property
    def ads_failed_circuit_ids(self) -> set[str]:
        out = {
            cid
            for cid, cf in self.fault.circuits.items()
            if cf.ads_ok is False
        }
        out.update(self.genset_ads_failed_circuit_ids)
        return out

    @property
    def adsFailedCircuitIds(self) -> set[str]:
        return self.ads_failed_circuit_ids


@dual_kwargs
def compute_advanced_study(
    profile: ElectricalStandardsProfile,
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    *,
    price_list: Mapping[str, float] | None = None,
    origin_fault_level: Current | None = None,
) -> AdvancedStudy:
    """Run the whole advanced study over an already-solved system."""
    from .advanced_bom import advanced_bom_lines
    from .bom import build_bom, fault_specified_ka

    model_by_id = {p.id: p for p in project.panels}
    three_phase_by_circuit: dict[str, bool] = {
        r.circuit_id: r.three_phase
        for pr in sys.panels.values()
        for r in pr.circuits
    }
    result_by_circuit: dict[str, ElectricalCircuitResult] = {
        r.circuit_id: r
        for pr in sys.panels.values()
        for r in pr.circuits
    }
    starter_warnings: list[ElectricalWarning] = []

    control_assemblies: dict[str, ControlAssembly] = {}
    control_heat_by_panel: dict[str, float] = {}
    for panel in project.panels:
        heat = 0.0
        for c in panel.circuits:
            if c.starter_type is None:
                continue
            if not _is_motor_like(c):
                continue
            motor_kw = _motor_kw(c)
            if motor_kw <= 0:
                continue
            three_phase = three_phase_by_circuit.get(c.id)
            if three_phase is None:
                three_phase = circuit_is_three_phase(
                    panel_system=panel.system,
                    kind=c.load_kind,
                    load_w=c.load_w,
                    motor_kw=c.motor_kw,
                    phases=c.phases,
                )
            u0 = (
                float(_dart_round(panel.voltage.volts / math.sqrt(3.0)))
                if panel.system == ElectricalSystem.threePhase
                else panel.voltage.volts
            )
            starter = effective_starter_type(c.starter_type, three_phase)
            if starter != c.starter_type:
                starter_warnings.append(
                    ElectricalWarning(
                        code="star-delta-single-phase",
                        severity=WarningSeverity.warning,
                        message=(
                            f"{c.name}: a star-delta starter needs a three-phase "
                            "motor with six winding terminals — this way is single-phase, "
                            "so its control gear is sized as direct-on-line on the full "
                            "current; choose DOL / soft-starter or supply it three-phase."
                        ),
                        panel_id=panel.id,
                        circuit_id=c.id,
                    )
                )
            solved = result_by_circuit.get(c.id)
            assembly = apply_starter_template(
                circuit_id=c.id,
                starter_type=starter,
                motor_kw=motor_kw,
                voltage=panel.voltage if three_phase else Voltage(u0),
                single_phase=not three_phase,
                flc_a=solved.run_current_a if solved is not None else None,
                variable_torque=(starter == StarterType.vfd and c.load_kind == LoadKind.pump),
                fire_duty=(
                    c.life_safety and c.load_kind in (LoadKind.motor, LoadKind.pump)
                ),
            )
            control_assemblies[c.id] = assembly
            for d in assembly.devices:
                heat += d.heat_loss_w * d.qty
        control_heat_by_panel[panel.id] = heat

    service_estimate = service_fault_estimate_for(project, sys)
    service_estimate_governs = (
        origin_fault_level is None
        and project.origin_fault_level_a is None
        and service_estimate is not None
    )
    fault = fault_study(
        sys,
        project,
        profile,
        origin_fault_level=(
            origin_fault_level
            or project.origin_fault_level_a
            or service_estimate
            or Current(default_lv_utility_fault_ka * 1000.0)
        ),
    )

    origin_panel_ids = origin_panel_ids_of(sys, project)
    feeder_distance_m = _feeder_distances(sys, project)
    parent_of_panel: dict[str, str] = {
        c.feeds_panel_id: p.id
        for p in project.panels
        for c in p.circuits
        if c.feeds_panel_id is not None
    }
    spd_distance_m: dict[str, float] = {}

    arc_flash: dict[str, ArcFlashResult | None] = {}
    harmonics: dict[str, HarmonicsResult | None] = {}
    containment: dict[str, ContainmentResult] = {}
    enclosure: dict[str, EnclosureResult] = {}
    metering: dict[str, MeteringSpec] = {}
    spd: dict[str, SpdRecommendation] = {}
    any_harmonic_rich = False

    for id in sys.order:
        panel_result = sys.panels.get(id)
        panel_model = model_by_id.get(id)
        if panel_result is None:
            continue

        pf_entry = fault.panels.get(id)
        fault_ka_val = pf_entry.prospective_fault_ka if pf_entry is not None else 0.0
        clearing_time_s = arc_flash_clearing_time_s(panel_result.incomer.breaker.device_class)
        arc_flash[id] = estimate_arc_flash(
            fault_ka=Current.kiloamperes(fault_ka_val),
            clearing_time_s=clearing_time_s,
            voltage_v=(
                panel_model.voltage.volts
                if panel_model is not None
                else (400.0 if panel_result.system == ElectricalSystem.threePhase else 230.0)
            ),
        )

        h = estimate_harmonics(
            panel_result,
            profile,
            drive_fed_circuit_ids=_drive_fed_circuit_ids(panel_result, panel_model),
        )
        harmonics[id] = h
        if h is not None and h.thd_band == ThdBand.high:
            any_harmonic_rich = True

        def _method_of(cid: str) -> Any:
            assert panel_model is not None
            for c in panel_model.circuits:
                if c.id == cid:
                    return effective_install_method(c, panel_model)
            return panel_model.install_method

        containment[id] = containment_for(
            panel_result,
            method_of=None if panel_model is None else _method_of,
        )

        explicit_heat = panel_model.heat_w if panel_model is not None else None
        heat_w = (
            explicit_heat.watts
            if explicit_heat is not None
            else control_heat_by_panel.get(id, 0.0)
            + switchgear_loss_w(panel_result)
            + _base_enclosure_heat_w
        )
        enclosure[id] = estimate_enclosure(
            panel_result,
            heat=Power(heat_w),
            has_floor_gear=_has_floor_gear(panel_model, control_assemblies),
        )

        metering[id] = meter_for(panel_result.metering_current)

        at_origin = id in origin_panel_ids
        parent_id = parent_of_panel.get(id)
        if at_origin or parent_id is None:
            dist_from_spd = 0.0
        else:
            own_leg = feeder_distance_m.get(id, 0.0) - feeder_distance_m.get(parent_id, 0.0)
            parent_spd = spd.get(parent_id)
            parent_protected = parent_spd.recommended if parent_spd is not None else False
            dist_from_spd = (0.0 if parent_protected else spd_distance_m.get(parent_id, 0.0)) + (
                own_leg if own_leg > 0 else 0.0
            )
        spd_distance_m[id] = dist_from_spd
        spd[id] = recommend_spd(
            at_origin=at_origin,
            feeder_distance_m=dist_from_spd,
            earthing_system=sys.earthing.system.name,
            has_external_lps=project.external_lps,
            overhead_supply=project.overhead_supply,
        )

    studied = study_supply_inputs(project, sys, origin_panel_ids=origin_panel_ids)
    worst_phase_va = studied.worst_phase_va
    supply = studied.supply
    largest_section_id = studied.largest_section_id

    project_panel_by_id = {p.id: p for p in project.panels}
    any_three_phase_root = (
        sys.supply.system == ElectricalSystem.threePhase
        if not origin_panel_ids
        else any(
            (project_panel_by_id[id].system if id in project_panel_by_id else sys.supply.system)
            == ElectricalSystem.threePhase
            for id in origin_panel_ids
        )
    )
    if supply.declared or project.supply_kind != SupplyKind.pln:
        daya = None
    elif any_three_phase_root:
        daya = recommended_daya(
            ApparentPower(max(sys.supply.demand_va.volt_amperes, studied.per_phase_basis_va)),
            ElectricalSystem.threePhase,
        )
    else:
        daya = recommended_daya(
            ApparentPower(max(sys.supply.demand_va.volt_amperes, worst_phase_va)),
            ElectricalSystem.singlePhase,
        )

    if daya is not None and daya.system == ElectricalSystem.threePhase and not any_three_phase_root:
        va3 = studied.per_phase_basis_va
        daya = recommended_daya(
            ApparentPower(max(sys.supply.demand_va.volt_amperes, va3)),
            ElectricalSystem.threePhase,
        )

    power_factor = power_factor_correction(
        sys,
        project,
        harmonic_rich=any_harmonic_rich,
    )

    lightning: LightningRisk | None = None
    if (
        project.ground_flash_density is not None
        and project.building_length_m is not None
        and project.building_width_m is not None
        and project.building_height_m is not None
    ):
        area = collection_area(
            project.building_length_m,
            project.building_width_m,
            project.building_height_m,
        )
        lightning = assess_lightning(
            ground_flash_density=project.ground_flash_density,
            area_m2=area,
        )

    electrode: ElectrodeDesign | None = None
    if project.soil_resistivity_ohm_m is not None:
        electrode = design_electrode(soil_resistivity_ohm_m=project.soil_resistivity_ohm_m)

    power_one_line: PowerOneLine | None = None
    arrangement = service_arrangement_of(project, sys)

    def head(p: ElectricalPanelResult | None) -> str | None:
        if p is None:
            return None
        return f"{p.name} {_n(p.incomer.breaker.rating_a.amperes)}A {p.incomer.poles}P"

    root_ids = [
        id
        for id in sys.order
        if (project_panel_by_id.get(id) is not None and project_panel_by_id[id].fed_by_circuit_id is None)
    ]
    root = sys.panels.get(root_ids[0]) if len(root_ids) == 1 else None
    xfer_boards = arrangement.transfer.boards if arrangement.transfer is not None else []
    xfer_panel = (
        next((p for p in sys.panels.values() if p.name == xfer_boards[0]), None)
        if len(xfer_boards) == 1
        else None
    )
    if project.sources is not None:
        svc_sys = service_system_of(project, sys)
        mv_prot = service_mv_protection(project, sys)
        power_one_line = build_power_one_line(
            project.sources,
            main_panel_sub=head(root),
            main_bus_rating_a=root.busbar.ampacity_a.amperes if root is not None else None,
            transfer_sub=head(xfer_panel),
            demand=sys.supply.demand_va,
            backup_demand=genset_backup_demand_va(project, sys),
            backup_power=genset_backup_demand_w(project, sys),
            demand_power=Power(sys.supply.demand_w),
            voltage=svc_sys.voltage,
            motors=genset_start_motors(project, sys=sys, assemblies=control_assemblies),
            min_kva_for_ads=genset_ads_floor_for(sys),
            utility_sub=power_one_line_utility_sub(project, sys, voltage=svc_sys.voltage),
            supply_kind=project.supply_kind,
            supply_capacity=project.supply_capacity_va,
            backup_fraction=effective_generator_backup_fraction(project),
            lv_sections=service_sections(project),
            transformer_label=arrangement.transformer,
            mv_device=mv_prot.device if mv_prot is not None else None,
            step_load=genset_backup_demand_w(project, sys),
            essential_demand=ApparentPower(essential_demand_va(project, sys)),
            transfer_label=arrangement.transfer.label if arrangement.transfer is not None else None,
            capacitor=(
                None
                if arrangement.capacitor is None
                else {"head": arrangement.capacitor.head, "sub": arrangement.capacitor.sub}
            ),
        )

    g_basis = genset_fault_basis(project, sys)
    g_study = (
        None
        if g_basis is None
        else fault_study(sys, project, profile, origin_fault_level=Current(g_basis.isc_a))
    )
    issued = (
        fault
        if g_study is None
        else merge_genset_fault_study(
            utility=fault,
            genset=g_study,
            sys=sys,
            backed=g_basis.backed,
            genset_va=g_basis.va,
            genset_isc_a=g_basis.isc_a,
        )
    )
    fault_ka = fault_specified_ka(issued)
    bom = build_bom(
        sys,
        required_icu_ka_by_panel_id=fault_ka.bus,
        incomer_ka_by_panel_id=fault_ka.incomers,
        breaker_ka_by_circuit_id=fault_ka.breakers,
        enclosure_by_panel_id=enclosure,
        extra_lines=advanced_bom_lines(
            project=project,
            sys=sys,
            control_assemblies=control_assemblies,
            spd=spd,
            electrode=electrode,
            power_factor=power_factor,
            containment=containment,
            metering=metering,
            profile=profile,
        ),
    )

    on_genset = genset_ads_check(profile, project, sys, fault, genset_study=g_study)

    verify = _aggregate_verify(
        [
            [genset_sustained_fault_verify_item] if on_genset.judged else None,
            [genset_start_dip_verify_item] if (power_one_line is not None and power_one_line.genset_start is not None) else None,
            [genset_step_load_verify_item] if (power_one_line is not None and power_one_line.genset_step_load is not None) else None,
            issued.verify_items,
            supply.verify_items,
            power_factor.verify_items,
            *[a.verify_items for a in control_assemblies.values()],
            *[h.verify_items if h is not None else None for h in harmonics.values()],
            *[a.verify_items if a is not None else None for a in arc_flash.values()],
            *[c.verify_items for c in containment.values()],
            *[e.verify_items for e in enclosure.values()],
            *[m.verify_items for m in metering.values()],
            *[s.verify_items for s in spd.values()],
            lightning.verify_items if lightning is not None else None,
            electrode.verify_items if electrode is not None else None,
            diversity_library_verify_items
            if any(p.diversity_library_id is not None for p in project.panels)
            else None,
            service_fault_estimate_verify_items if service_estimate_governs else None,
        ]
    )

    root_id_opt = next(iter(origin_panel_ids), None)
    adv_warnings: list[ElectricalWarning] = [
        *genset_backup_warnings(project, sys),
        *on_genset.warnings,
        *genset_start_dip_warnings(project, power_one_line, root_panel_id=root_id_opt),
        *genset_step_load_warnings(power_one_line, root_panel_id=root_id_opt),
        *enclosure_temp_rise_warnings(sys, enclosure),
        *tt_rcd_touch_voltage_warnings(project, sys, electrode),
        *starter_warnings,
    ]
    if supply.declared and supply.declared_below_demand:
        adv_warnings.append(
            ElectricalWarning(
                code=(
                    "section-transformer-overloaded"
                    if largest_section_id is not None
                    else "transformer-below-demand"
                ),
                severity=WarningSeverity.warning,
                message=supply.note,
                panel_id=largest_section_id,
            )
        )
    adv_warnings.extend(_incomer_above_transformer_flc(profile, project, sys, supply, origin_panel_ids))
    if (
        service_estimate_governs
        and service_estimate is not None
        and service_estimate.amperes > max_estimated_service_fault_ka * 1000.0 + 1e-6
    ):
        adv_warnings.append(
            ElectricalWarning(
                code="service-fault-estimate-high",
                severity=WarningSeverity.warning,
                message=(
                    "Service fault estimate "
                    f"{service_estimate.amperes / 1000:.1f} kA "
                    f"exceeds {max_estimated_service_fault_ka:.0f} kA — "
                    "an IEC 60909 short-circuit study and 65/70 kA-class devices are "
                    "required; enter the studied origin fault level in Service & "
                    "Earthing."
                ),
            )
        )

    return AdvancedStudy(
        genset_ads_failed_circuit_ids=on_genset.failed_ids,
        fault=issued,
        supply=supply,
        recommended_daya_va=daya.va if daya is not None else None,
        recommended_daya_three_phase=(
            (daya.system if daya is not None else ElectricalSystem.threePhase)
            == ElectricalSystem.threePhase
        ),
        power_factor=power_factor,
        control_assemblies=control_assemblies,
        harmonics=harmonics,
        arc_flash=arc_flash,
        containment=containment,
        enclosure=enclosure,
        metering=metering,
        spd=spd,
        lightning=lightning,
        electrode=electrode,
        power_one_line=power_one_line,
        bom=bom,
        verify_items=verify,
        warnings=adv_warnings,
    )


def on_site_single_phase_u0(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> float | None:
    return None if alternator_basis(project, sys).three_phase else sys.supply.voltage.volts


def on_site_primary_plant_va(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> float | None:
    if project.supply_kind == SupplyKind.pln:
        return None
    cap = project.supply_capacity_va.volt_amperes if project.supply_capacity_va is not None else None
    if cap is not None and cap > 0:
        return cap
    if project.supply_kind == SupplyKind.generator:
        v = genset_plant_va(project, sys)
        if v is not None and v > 0:
            return v
    elif project.supply_kind == SupplyKind.solar and project.sources is not None:
        inv = distributed_source_inverters(
            size_distributed_sources(
                project.sources,
                demand=sys.supply.demand_va,
                demand_power=Power(sys.supply.demand_w),
            )
        )
        kw = sum(x.unit_kw.in_kilo_watts * x.units for x in inv)
        if kw > 0:
            return kw * 1000.0
    d = sys.supply.demand_va.volt_amperes
    return d if d > 0 else None


def service_fault_estimate_for(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> Current | None:
    return estimated_service_fault_level_a(
        project,
        demand=sys.supply.demand_va,
        supply=study_supply_design(project, sys),
        on_site_plant_va=on_site_primary_plant_va(project, sys),
        single_phase_u0=on_site_single_phase_u0(project, sys),
    )


def genset_plant_va(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> float | None:
    gen = project.sources.generator if project.sources is not None else None
    if gen is None:
        return None
    if gen.kva is not None:
        v = gen.kva.volt_amperes * (1 if gen.units < 1 else gen.units)
        return v if v > 0 else None
    if sys.supply.demand_va.volt_amperes <= 0:
        return None
    r = size_generator(
        genset_backup_demand_va(project, sys),
        mode=gen.mode,
        transfer=gen.transfer,
        backup_power=genset_backup_demand_w(project, sys),
        min_kva_for_start=genset_start_floor_for(project, sys),
        min_kva_for_ads=genset_ads_floor_for(sys),
    )
    v = r.rating_kva.volt_amperes * r.units
    return v if v > 0 else None


def genset_ads_floor_for(sys: ElectricalSystemResult) -> ApparentPower | None:
    if sys.genset_ads_floor_kva is None:
        return None
    return ApparentPower.kilovolt_amperes(sys.genset_ads_floor_kva)


@dual_kwargs
def genset_start_floor_for(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    *,
    assemblies: Mapping[str, ControlAssembly] | None = None,
) -> ApparentPower:
    return genset_start_floor_kva(
        genset_start_motors(project, sys=sys, assemblies=assemblies or {})
    )


genset_start_dip_verify_item: str = (
    "Genset motor-start dip: the 25 % momentary-dip limit and the "
    "voltage-divider model on the TRANSIENT reactance X'd = "
    f"{k_alternator_transient_xd_pu} pu (ISO 8528-5 practice; the genset fault "
    f"level uses the sub-transient X''d = {k_alternator_subtransient_xd_pu} pu) "
    "are representative — confirm both against the alternator datasheet. "
    "// VERIFY notAnSniClause"
)

genset_step_load_verify_item: str = (
    "Genset step load: the allowable first load step of "
    f"{k_genset_first_step_fraction * 100:.0f} % of the rated "
    f"kW (at pf {k_generator_pf}) "
    "is ISO 8528-5 class G2 guidance for a turbocharged set — confirm "
    "against the genset maker's load-acceptance curve. // VERIFY "
    "secondarySource"
)


@dual_kwargs
def genset_step_load_warnings(
    one_line: PowerOneLine | None,
    *,
    root_panel_id: str | None = None,
) -> list[ElectricalWarning]:
    st = one_line.genset_step_load if one_line is not None else None
    if st is None or not st.exceeded:
        return []
    return [
        ElectricalWarning(
            code="genset-step-load-staged",
            severity=WarningSeverity.info,
            message=(
                "Genset step load: on ATS transfer the set picks up "
                f"{st.step_kw:.1f} kW in one step, above the allowable first step "
                f"{st.allowable_kw:.1f} kW "
                f"({k_genset_first_step_fraction * 100:.0f} % of "
                f"{st.rated_kw:.1f} kW rated) — stage the pick-up: load-shed groups "
                "on the ATS, timed / sequenced motor starters. The rating is not "
                "changed."
            ),
            panel_id=root_panel_id,
        )
    ]


@dual_kwargs
def genset_start_dip_warnings(
    project: ElectricalProject,
    one_line: PowerOneLine | None,
    *,
    root_panel_id: str | None = None,
) -> list[ElectricalWarning]:
    st = one_line.genset_start if one_line is not None else None
    if st is None or st.acceptable:
        return []
    ls = st.failing_life_safety_motors
    others = [m for m in ls if m is not st.limiting_motor]
    ls_names = [
        m.name if (m.name is not None and m.name != "") else "unnamed motor"
        for m in others
    ]
    if not ls_names:
        ls_note = ""
    else:
        ls_note = (
            f" Life-safety {'motor' if len(ls_names) == 1 else 'motors'} "
            f"{', '.join(ls_names)} also "
            f"{'fails' if len(ls_names) == 1 else 'fail'} to start within the limit."
        )
    return [
        ElectricalWarning(
            code="genset-start-dip-exceeded",
            severity=WarningSeverity.error if ls else WarningSeverity.warning,
            message=(
                f"Genset {_kva_text(st.genset_kva)} kVA: starting "
                f"{st.limiting_motor_name or 'the largest motor'} "
                f"({_kva_text(st.starting_kva)} kVA) dips the voltage "
                f"{st.estimated_dip_pct}% — above the "
                f"{k_max_start_voltage_dip_pct:.0f}% limit.{ls_note} Use at "
                f"least {_kva_text(st.recommended_min_genset_kva)} kVA or a "
                "reduced-inrush starter."
            ),
            panel_id=root_panel_id,
        )
    ]


def _kva_text(p: ApparentPower) -> str:
    v = p.in_kilovolt_amperes
    return f"{v:.0f}" if v == float(_dart_round(v)) else f"{v:.1f}"


class GensetFaultBasis(NamedTuple):
    backed: set[str]
    undesignated: bool
    va: float
    isc_a: float

    @property
    def iscA(self) -> float:
        return self.isc_a


def genset_fault_basis(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> GensetFaultBasis | None:
    gen = project.sources.generator if project.sources is not None else None
    if gen is None or project.supply_kind == SupplyKind.generator:
        return None
    backed = genset_backed_panel_ids(project)
    undesignated = len(backed) == 0
    full_backup = effective_generator_backup_fraction(project) >= 1.0 - 1e-9
    if undesignated or full_backup:
        backed = {p.id for p in project.panels}
    if not backed:
        return None
    va = genset_plant_va(project, sys)
    if va is None:
        return None
    isc_a = on_site_source_fault_a(
        SupplyKind.generator,
        va,
        single_phase_u0=on_site_single_phase_u0(project, sys),
    )
    return GensetFaultBasis(backed=backed, undesignated=undesignated, va=va, isc_a=isc_a)


_device_ka_codes: set[str] = {
    "breaking-capacity-inadequate",
    "service-capacity-inadequate",
    "cascade-combination-unverified",
}


@dual_kwargs
def merge_genset_fault_study(
    *,
    utility: FaultStudyResult,
    genset: FaultStudyResult,
    sys: ElectricalSystemResult,
    backed: set[str],
    genset_va: float,
    genset_isc_a: float,
) -> FaultStudyResult:
    governs: set[str] = set()
    panels = dict(utility.panels)
    for id in backed:
        u = utility.panels.get(id)
        g = genset.panels.get(id)
        if u is None or g is None:
            continue
        if g.prospective_fault_ka > u.prospective_fault_ka + 1e-9:
            governs.add(id)
            panels[id] = g
    if not governs:
        return utility
    circuits = dict(utility.circuits)
    gov_circuits: set[str] = set()
    for k, u in utility.circuits.items():
        if u.panel_id not in governs:
            continue
        g = genset.circuits.get(k)
        if g is None or g.fault_ka <= u.fault_ka + 1e-9:
            continue
        gov_circuits.add(k)
        circuits[k] = CircuitFaultResult(
            circuit_id=u.circuit_id,
            panel_id=u.panel_id,
            fault_ka=g.fault_ka,
            breaker_adequate=g.breaker_adequate,
            breaker_ka=g.breaker_ka,
            zs_ohm=u.zs_ohm,
            zs_max_ohm=u.zs_max_ohm,
            ads_ok=u.ads_ok,
            ads_by_rcd=u.ads_by_rcd,
            disconnection_time_s=u.disconnection_time_s,
        )

    def gen_governed(w: ElectricalWarning) -> bool:
        return (
            w.code in _device_ka_codes
            and w.panel_id is not None
            and (w.panel_id in governs if w.circuit_id is None else w.circuit_id in gov_circuits)
        )

    kva = f"{genset_va / 1000.0:.0f}"
    on = (
        f"On the {kva} kVA standby genset (alternator fault "
        f"{genset_isc_a / 1000.0:.1f} kA, Xd'' basis): "
    )
    warnings: list[ElectricalWarning] = [
        *[w for w in utility.warnings if not gen_governed(w)],
        *[
            ElectricalWarning(
                code=f"{w.code}-on-genset",
                severity=w.severity,
                message=f"{on}{w.message}",
                panel_id=w.panel_id,
                circuit_id=w.circuit_id,
            )
            for w in genset.warnings
            if gen_governed(w)
        ],
    ]
    for id in sys.order:
        if id not in governs:
            continue
        pr = sys.panels.get(id)
        if pr is None:
            continue
        g_ka = panels[id].prospective_fault_ka
        bars: list[tuple[str, BusbarWithstand | None]] = [(pr.name, pr.busbar.withstand)]
        if len(pr.busbar_sections) > 1:
            for s in pr.busbar_sections:
                bars.append((f"{pr.name} busbar section {s.index}", s.busbar.withstand))
        for where, w in bars:
            if w is None:
                continue
            sized_on_it = abs(w.fault_ka - g_ka) < 1e-6
            if w.adequate if sized_on_it else (w.icw_ka + 1e-6 >= g_ka):
                continue
            warnings.append(
                ElectricalWarning(
                    code="busbar-withstand-inadequate-on-genset",
                    severity=WarningSeverity.error,
                    message=(
                        f"{on}{where}: bar Icw {w.icw_ka:.2f} kA "
                        f"({w.duration_s} s) is below the "
                        f"{g_ka:.2f} kA on-genset prospective fault — "
                        "size the bus for the genset fault, use parallel bars or add "
                        "current limiting."
                    ),
                    panel_id=id,
                )
            )
    return FaultStudyResult(
        origin_fault_ka=utility.origin_fault_ka,
        panels=panels,
        circuits=circuits,
        selectivity=utility.selectivity,
        warnings=warnings,
        verify_items=[*utility.verify_items, genset_max_fault_verify_item],
    )


genset_max_fault_verify_item: str = (
    "standby genset alternator sub-transient fault (X''d "
    f"{k_alternator_subtransient_xd_pu} pu; the motor-start dip uses the transient "
    f"X'd {k_alternator_transient_xd_pu} pu) also "
    "governs device breaking capacity (Icu / Ics) and busbar withstand (Icw) "
    "on genset-backed boards"
)


class GensetAdsCheckResult(NamedTuple):
    judged: bool
    failed_ids: set[str]
    warnings: list[ElectricalWarning]

    @property
    def failedIds(self) -> set[str]:
        return self.failed_ids


@dual_kwargs
def genset_ads_check(
    profile: ElectricalStandardsProfile,
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    utility: FaultStudyResult,
    *,
    genset_study: FaultStudyResult | None = None,
) -> GensetAdsCheckResult:
    none = GensetAdsCheckResult(judged=False, failed_ids=set(), warnings=[])
    tn = sys.earthing.system in (EarthingSystem.tnS, EarthingSystem.tnCs)
    if not tn:
        return none
    basis = genset_fault_basis(project, sys)
    if basis is None:
        return none
    assert project.sources is not None and project.sources.generator is not None
    gen = project.sources.generator
    backed = basis.backed
    undesignated = basis.undesignated
    va = basis.va
    infos: list[ElectricalWarning] = []
    if undesignated and gen.backup_fraction_typed is not None and gen.backup_fraction_typed < 1.0 - 1e-9:
        infos.append(
            ElectricalWarning(
                code="genset-backed-boards-undesignated",
                severity=WarningSeverity.info,
                message=(
                    "The genset backs "
                    f"{gen.backup_fraction_typed * 100:.0f} % of "
                    "demand but no board is marked essential, so every board is "
                    "judged on the genset fault (the set can pick up any of them): "
                    "mark the boards the set backs as essential."
                ),
            )
        )
    isc_a = basis.isc_a
    g = (
        genset_study
        if genset_study is not None
        else fault_study(sys, project, profile, origin_fault_level=Current(isc_a))
    )
    kva = f"{va / 1000.0:.0f}"
    failed: set[str] = set()
    warnings: list[ElectricalWarning] = list(infos)
    for pid in sys.order:
        if pid not in backed:
            continue
        pr = sys.panels.get(pid)
        if pr is None:
            continue
        for w in pr.circuits:
            on_gen = g.circuits.get(w.circuit_id)
            if on_gen is None or on_gen.ads_ok is not False:
                continue
            u_cf = utility.circuits.get(w.circuit_id)
            if u_cf is not None and u_cf.ads_ok is False:
                continue
            failed.add(w.circuit_id)
            zs = on_gen.zs_ohm
            lim = on_gen.zs_max_ohm
            zs_txt = (
                f" Zs {zs:.3f} ohm exceeds the {lim:.3f} ohm limit"
                if (zs is not None and lim is not None)
                else " exceeds its limit"
            )
            warnings.append(
                ElectricalWarning(
                    code="ads-disconnection-on-genset",
                    severity=WarningSeverity.error,
                    message=(
                        f"{w.name}: on the {kva} kVA standby genset (alternator "
                        f"fault {isc_a / 1000.0:.1f} kA) the earth-fault "
                        f"loop{zs_txt}"
                        " — automatic disconnection is not met on genset supply "
                        "(IEC 60364-4-41 411.3.2): enlarge the cable, lower the device "
                        "rating, add an RCD, or size the set for the fault."
                    ),
                    panel_id=pid,
                    circuit_id=w.circuit_id,
                )
            )
    return GensetAdsCheckResult(judged=True, failed_ids=failed, warnings=warnings)


genset_sustained_fault_verify_item: str = (
    "standby genset ADS judged on the alternator sub-transient fault "
    "(Xd''); a set without PMG excitation sustains only ~3 x FLC — the "
    "alternator decrement curve governs"
)


def enclosure_temp_rise_warnings(
    sys: ElectricalSystemResult,
    enclosure: Mapping[str, EnclosureResult],
) -> list[ElectricalWarning]:
    out: list[ElectricalWarning] = []
    for id in sys.order:
        e = enclosure.get(id)
        if e is None:
            continue
        if e.within_temp_limit and math.isfinite(e.temp_rise_k):
            continue
        pr = sys.panels.get(id)
        name = pr.name if pr is not None else id
        rise = f"{e.temp_rise_k:.0f} K" if math.isfinite(e.temp_rise_k) else "n/a"
        if e.ventilation == Ventilation.natural:
            vent = "natural ventilation"
        elif e.ventilation == Ventilation.fanFilter:
            vent = "a filter fan"
        elif e.ventilation == Ventilation.forced:
            vent = "forced ventilation"
        else:
            vent = "a heat exchanger / cooling unit"
        out.append(
            ElectricalWarning(
                code="enclosure-temp-rise-exceeded",
                severity=WarningSeverity.warning,
                message=(
                    f"{name}: estimated enclosure rise {rise} > "
                    f"{max_internal_temp_rise_k:.0f} K in "
                    f"{e.width_mm:.0f}x{e.height_mm:.0f}x"
                    f"{e.depth_mm:.0f} mm (IEC 60890, estimate) — "
                    f"enlarge it / use a floor-standing cubicle / add {vent}."
                ),
                panel_id=id,
            )
        )
    return out


def tt_rcd_touch_voltage_warnings(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    electrode: ElectrodeDesign | None,
) -> list[ElectricalWarning]:
    if project.earthing_system != EarthingSystem.tt:
        return []
    rcd_ways: list[tuple[str, ElectricalCircuitResult]] = []
    for pid in sys.order:
        p = sys.panels.get(pid)
        if p is not None:
            for c in p.circuits:
                if c.rcd.required:
                    rcd_ways.append((pid, c))
    if not rcd_ways:
        return []
    if electrode is None:
        return [
            ElectricalWarning(
                code="tt-earth-fault-unchecked",
                severity=WarningSeverity.info,
                message=(
                    "TT earth-fault protection unverified: enter the site soil "
                    "resistivity (Supply > Earthing) so the earth electrode is "
                    "designed and each RCD is judged against Ra x IΔn <= 50 V "
                    "(IEC 60364-4-41 411.5.3)."
                ),
            )
        ]
    ra = electrode.achieved.ohms
    out: list[ElectricalWarning] = []
    for pid, c in rcd_ways:
        if tt_rcd_touch_voltage_ok(ra, c.rcd.rating_ma):
            continue
        v = ra * c.rcd.rating_ma / 1000.0
        out.append(
            ElectricalWarning(
                code="tt-rcd-touch-voltage",
                severity=WarningSeverity.warning,
                message=(
                    f"{c.name}: RCD {c.rcd.rating_ma} mA x earth electrode "
                    f"{ra:.1f} ohm = {v:.1f} V exceeds "
                    f"the {k_tt_touch_voltage_limit_v:.0f} V touch-voltage "
                    "limit (IEC 60364-4-41 411.5.3): lower the electrode resistance "
                    "or the RCD IΔn."
                ),
                panel_id=pid,
                circuit_id=c.circuit_id,
            )
        )
    return out


def _incomer_above_transformer_flc(
    profile: ElectricalStandardsProfile,
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    supply: SupplyDesign,
    origin_panel_ids: set[str],
) -> list[ElectricalWarning]:
    kva = supply.transformer_kva
    if supply.lv_or_mv != SupplyLevel.mv or kva is None or kva <= 0:
        return []
    units = max(1, supply.units)
    units_per_root = max(1, units // service_sections(project))
    flc_a = units_per_root * kva * 1000.0 / (math.sqrt(3.0) * 400.0)
    rung_a = incomer_rung_for_flc_a(profile, flc_a)
    out: list[ElectricalWarning] = []
    panel_by_id = {p.id: p for p in project.panels}
    for id in sorted(origin_panel_ids):
        r = sys.panels.get(id)
        if r is None:
            continue
        in_a = r.incomer.breaker.rating_a.amperes
        if supply.declared:
            judged_a = in_a
        else:
            pm = panel_by_id.get(id)
            hr_mult = pm.headroom.demand_multiplier if (pm is not None and pm.headroom is not None) else 1.0
            is_1ph = sys.supply.system == ElectricalSystem.singlePhase
            wp = worst_phase_demand_va(
                project,
                sys,
                [id],
                round_current=True,
                with_largest_machine=True,
                ups_input_current=True,
                as_system=ElectricalSystem.threePhase if is_1ph else None,
                as_volts=k_three_phase_service_line_voltage_v if is_1ph else None,
            )
            judged_a = max(root_service_demand_va(project, sys, id), wp) * hr_mult / (math.sqrt(3.0) * 400.0)
        if judged_a > rung_a + 1e-6:
            prefix = f"{units_per_root} x " if units_per_root > 1 else ""
            out.append(
                ElectricalWarning(
                    code="root-incomer-exceeds-transformer-flc",
                    severity=WarningSeverity.warning,
                    message=(
                        f"{r.name}: the {_dart_round(in_a)} A incomer is above the "
                        f"{_dart_round(rung_a)} A breaker rung matching the "
                        f"{_dart_round(flc_a)} A full-load current of the "
                        f"{prefix}{_dart_round(kva)} kVA "
                        "transformer feeding it — the board can never be loaded to its "
                        "incomer rating; raise the transformer rating or move load to "
                        "the other section."
                    ),
                    panel_id=id,
                )
            )
    return out


def incomer_rung_for_flc_a(profile: ElectricalStandardsProfile, flc_a: float) -> float:
    for r in profile.standard_breaker_ratings_a:
        if r >= flc_a - 1e-6:
            return r
    return flc_a


def _is_motor_like(c: ElectricalCircuit) -> bool:
    return c.load_kind in (LoadKind.motor, LoadKind.pump, LoadKind.hvac)


def _motor_kw(c: ElectricalCircuit) -> float:
    load_kw = c.load_w / 1000.0 if c.load_w > 0 else 0.0
    m = c.motor_kw
    if m is None:
        return load_kw
    mep_derived = (
        (c.source_equipment_id is not None and c.source_equipment_id != "")
        or c.fla_override_a is not None
    )
    if c.load_kind == LoadKind.hvac and load_kw > 0 and not mep_derived:
        return load_kw
    return m


@dual_kwargs
def root_service_basis_va(
    project: ElectricalProject, sys: ElectricalSystemResult, id: str
) -> float:
    m = next((p for p in project.panels if p.id == id), None)
    single = m is not None and m.system == ElectricalSystem.singlePhase
    return worst_phase_demand_va(
        project,
        sys,
        [id],
        round_current=True,
        with_largest_machine=True,
        ups_input_current=True,
        as_system=ElectricalSystem.threePhase if single else None,
        as_volts=k_three_phase_service_line_voltage_v if single else None,
    )


def root_service_demand_va(
    project: ElectricalProject, sys: ElectricalSystemResult, id: str
) -> float:
    r = sys.panels.get(id)
    if r is None:
        return 0.0
    m = next((p for p in project.panels if p.id == id), None)
    ups = m.ups_backed if m is not None else False
    return r.demand_va_or_estimate() * (k_ups_input_factor if ups else 1.0)


def allocate_service_lines_va(
    root_va: Mapping[str, float], single_phase_ids: set[str]
) -> float:
    singles = [(k, v) for k, v in root_va.items() if k in single_phase_ids]
    if len(singles) <= 1:
        return sum(root_va.values())
    lines = [0.0, 0.0, 0.0]
    for k, v in root_va.items():
        if k in single_phase_ids:
            continue
        for i in range(3):
            lines[i] += v / 3.0
    singles.sort(key=lambda kv: (-kv[1], kv[0]))
    for _k, v in singles:
        k_idx = 0
        for i in range(1, 3):
            if lines[i] < lines[k_idx] - 1e-9:
                k_idx = i
        lines[k_idx] += v / 3.0
    return 3.0 * max(lines)


@dual_kwargs
def service_per_phase_basis_va(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    ids: Iterable[str],
    *,
    weight: Callable[[str, float], float] | None = None,
) -> float:
    by_id = {p.id: p for p in project.panels}
    root_va: dict[str, float] = {}
    singles: set[str] = set()
    for id in ids:
        b = root_service_basis_va(project, sys, id)
        root_va[id] = b if weight is None else weight(id, b)
        p_obj = by_id.get(id)
        if p_obj is not None and p_obj.system == ElectricalSystem.singlePhase:
            singles.add(id)
    return allocate_service_lines_va(root_va, singles)


class StudySupplyInputsResult(NamedTuple):
    supply: SupplyDesign
    worst_phase_va: float
    per_phase_basis_va: float
    largest_section_id: str | None

    @property
    def worstPhaseVa(self) -> float:
        return self.worst_phase_va

    @property
    def perPhaseBasisVa(self) -> float:
        return self.per_phase_basis_va

    @property
    def largestSectionId(self) -> str | None:
        return self.largest_section_id


@dual_kwargs
def study_supply_inputs(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    *,
    origin_panel_ids: set[str] | None = None,
) -> StudySupplyInputsResult:
    if origin_panel_ids is None:
        origin_panel_ids = origin_panel_ids_of(sys, project)
    worst_phase_va = worst_phase_demand_va(
        project,
        sys,
        origin_panel_ids,
        round_current=True,
        with_largest_machine=True,
        ups_input_current=True,
    )
    per_phase_basis_va = service_per_phase_basis_va(project, sys, origin_panel_ids)

    largest_section_va = 0.0
    largest_section_id: str | None = None
    root_section_va: list[float] = []
    if service_sections(project) > 1 and len(origin_panel_ids) > 1:
        for id in origin_panel_ids:
            r = sys.panels.get(id)
            if r is None:
                continue
            va = max(root_service_demand_va(project, sys, id), root_service_basis_va(project, sys, id))
            root_section_va.append(va)
            if va > largest_section_va + 1e-9 or (
                largest_section_id is not None
                and abs(va - largest_section_va) <= 1e-9
                and id < largest_section_id
            ):
                largest_section_va = va
                largest_section_id = id
        largest_section_va = minimal_max_section_load(root_section_va, service_sections(project))

    one_root = len(origin_panel_ids) == 1
    decl_tx = declared_service_transformer(project)

    def study(
        basis_va: float,
        section_va: float,
        *,
        basis_label: str = "worst-phase basis",
    ) -> SupplyDesign:
        return determine_supply(
            sys.supply.demand_va,
            largest_section_demand=ApparentPower(section_va) if section_va > 0 else None,
            per_phase_demand=ApparentPower(basis_va),
            basis_label=basis_label,
            dual_transformer=project.dual_transformer,
            declared_kva=decl_tx.kva if decl_tx is not None else None,
            declared_units=decl_tx.units if decl_tx is not None else None,
            single_section_carries_all=one_root,
            sections=service_sections(project),
            supply_kind=project.supply_kind,
            plant_capacity=project.supply_capacity_va,
        )

    supply = study(per_phase_basis_va, largest_section_va)
    if supply.lv_or_mv == SupplyLevel.mv and not supply.declared:
        future_root_va: list[float] = []
        uplifted = False
        panel_by_id = {p.id: p for p in project.panels}
        future_ids: list[str] = []
        for id in origin_panel_ids:
            r = sys.panels.get(id)
            if r is None:
                continue
            pm = panel_by_id.get(id)
            mult = pm.headroom.demand_multiplier if (pm is not None and pm.headroom is not None) else 1.0
            if mult > 1.0 + 1e-12:
                uplifted = True
            va = max(root_service_demand_va(project, sys, id), root_service_basis_va(project, sys, id))
            future_root_va.append(va * mult)
            future_ids.append(id)
        future_basis_va = service_per_phase_basis_va(
            project,
            sys,
            future_ids,
            weight=lambda id, b: (
                max(root_service_demand_va(project, sys, id), b)
                * (
                    panel_by_id[id].headroom.demand_multiplier
                    if (id in panel_by_id and panel_by_id[id].headroom is not None)
                    else 1.0
                )
            ),
        )
        if uplifted and future_basis_va > per_phase_basis_va + 1e-9:
            supply = study(
                future_basis_va,
                max(
                    largest_section_va,
                    minimal_max_section_load(future_root_va, service_sections(project)),
                )
                if largest_section_va > 0
                else 0.0,
                basis_label="future-load (headroom) basis",
            )

    root_systems = [
        (next((p.system for p in project.panels if p.id == id), None))
        for id in origin_panel_ids
    ]
    if (
        root_systems
        and all(s == ElectricalSystem.singlePhase for s in root_systems)
        and supply.lv_or_mv == SupplyLevel.lv
        and not supply.declared
        and project.supply_kind == SupplyKind.pln
    ):
        daya = recommended_daya(
            ApparentPower(max(sys.supply.demand_va.volt_amperes, worst_phase_va)),
            ElectricalSystem.singlePhase,
        )
        if daya is not None and daya.system == ElectricalSystem.singlePhase:
            supply = supply.with_note(
                single_phase_lv_supply_note(demand_kva=supply.demand_kva, daya_va=daya.va)
            )

    return StudySupplyInputsResult(
        supply=supply,
        worst_phase_va=worst_phase_va,
        per_phase_basis_va=per_phase_basis_va,
        largest_section_id=largest_section_id,
    )


class ServiceTransformerSpec(NamedTuple):
    kva: float
    units: int


def service_transformer(
    project: ElectricalProject, sys: ElectricalSystemResult | None
) -> ServiceTransformerSpec | None:
    if not is_declared_mv_service(project):
        return None
    if sys is None:
        d = declared_service_transformer(project)
        if d is None or d.kva.in_kilovolt_amperes <= 0:
            return None
        return ServiceTransformerSpec(kva=d.kva.in_kilovolt_amperes, units=d.units)
    s = study_supply_design(project, sys)
    kva = s.transformer_kva
    if s.lv_or_mv != SupplyLevel.mv or kva is None or kva <= 0 or s.units < 1:
        return None
    return ServiceTransformerSpec(kva=kva, units=s.units)


def service_mv_protection(
    project: ElectricalProject, sys: ElectricalSystemResult | None
) -> MvTransformerProtection | None:
    if project.supply_kind != SupplyKind.pln:
        return None
    t = service_transformer(project, sys)
    if t is None:
        return None
    return mv_transformer_protection(t.kva, units=t.units)


def study_supply_design(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> SupplyDesign:
    return study_supply_inputs(project, sys).supply


def service_section_of_root(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> dict[str, int]:
    n = service_sections(project)
    if n <= 1:
        return {}
    origin = origin_panel_ids_of(sys, project)
    ids = [id for id in sys.order if id in origin and id in sys.panels]
    loads = [
        max(root_service_demand_va(project, sys, id), root_service_basis_va(project, sys, id))
        for id in ids
    ]
    bins = section_assignment(loads, n)
    relabel: dict[int, int] = {}
    out: dict[str, int] = {}
    for i, pid in enumerate(ids):
        if bins[i] not in relabel:
            relabel[bins[i]] = len(relabel)
        out[pid] = relabel[bins[i]]
    return out


def origin_panel_ids_of(
    sys: ElectricalSystemResult, project: ElectricalProject
) -> set[str]:
    fed = {
        c.feeds_panel_id
        for p in project.panels
        for c in p.circuits
        if c.feeds_panel_id is not None and c.feeds_panel_id != ""
    }
    model_by_id = {p.id: p for p in project.panels}
    service = study_service_root_ids(project)
    out = {
        id
        for id in sys.order
        if id not in fed
        and (model_by_id.get(id) is None or model_by_id[id].fed_by_circuit_id is None)
        and id in service
    }
    if not out and sys.order:
        out.add(sys.order[0])
    return out


def _feeder_distances(
    sys: ElectricalSystemResult, project: ElectricalProject
) -> dict[str, float]:
    parent_of: dict[str, str] = {}
    feeder_len_m: dict[str, float] = {}
    for p in project.panels:
        panel_result = sys.panels.get(p.id)
        for c in p.circuits:
            if c.feeds_panel_id is not None:
                result: ElectricalCircuitResult | None = None
                if panel_result is not None:
                    for r in panel_result.circuits:
                        if r.circuit_id == c.id:
                            result = r
                            break
                parent_of[c.feeds_panel_id] = p.id
                feeder_len_m[c.feeds_panel_id] = solved_run_length_m(result, c)
    dist: dict[str, float] = {}
    for id in sys.order:
        parent = parent_of.get(id)
        if parent is None:
            dist[id] = 0.0
        else:
            dist[id] = dist.get(parent, 0.0) + feeder_len_m.get(id, 0.0)
    return dist


def _drive_fed_circuit_ids(
    panel: ElectricalPanelResult, panel_model: ElectricalPanel | None
) -> set[str]:
    ids: set[str] = set()
    if panel_model is None:
        return ids
    result_ids = {c.circuit_id for c in panel.circuits}
    for c in panel_model.circuits:
        if c.load_kind == LoadKind.spare:
            continue
        if c.id not in result_ids:
            continue
        if is_drive_fed_circuit(c):
            ids.add(c.id)
    return ids


def _has_floor_gear(
    panel_model: ElectricalPanel | None,
    control_assemblies: Mapping[str, ControlAssembly],
) -> bool:
    if panel_model is None:
        return False
    for c in panel_model.circuits:
        a = control_assemblies.get(c.id)
        if a is not None and a.starter_type in (StarterType.vfd, StarterType.softStarter):
            return True
    return False


@dual_kwargs
def genset_start_motors(
    project: ElectricalProject,
    *,
    sys: ElectricalSystemResult | None = None,
    assemblies: Mapping[str, ControlAssembly] | None = None,
) -> list[GensetMotor]:
    asm_map = assemblies or {}
    motors: list[GensetMotor] = []
    essential = genset_backed_panel_ids(project)
    gen = project.sources.generator if project.sources is not None else None
    restrict = (
        len(essential) > 0
        and gen is not None
        and effective_generator_backup_fraction(project) < 1.0
    )
    result_by_circuit: dict[str, ElectricalCircuitResult] = (
        {
            r.circuit_id: r
            for pr in sys.panels.values()
            for r in pr.circuits
        }
        if sys is not None
        else {}
    )
    for p in project.panels:
        if restrict and p.id not in essential:
            continue
        for c in p.circuits:
            if not _is_motor_like(c):
                continue
            kw = _motor_kw(c)
            if kw <= 0:
                continue
            solved = result_by_circuit.get(c.id)
            three_phase = (
                solved.three_phase
                if solved is not None
                else circuit_is_three_phase(
                    panel_system=p.system,
                    kind=c.load_kind,
                    load_w=c.load_w,
                    motor_kw=c.motor_kw,
                    phases=c.phases,
                )
            )
            u0 = (
                float(_dart_round(p.voltage.volts / math.sqrt(3.0)))
                if p.system == ElectricalSystem.threePhase
                else p.voltage.volts
            )
            starter = (
                None
                if c.starter_type is None
                else effective_starter_type(c.starter_type, three_phase)
            )
            asm = asm_map.get(c.id)
            assembly_start = asm.starting if asm is not None else None
            if assembly_start is not None:
                start_a = assembly_start.start_current_a.amperes
            else:
                table = (
                    motor_flc(kw, p.voltage).amperes
                    if three_phase
                    else motor_flc_1ph(kw, Voltage(u0)).amperes
                )
                ib = solved.run_current_a.amperes if solved is not None else 0.0
                flc = Current(float(_dart_round((ib if ib > table else table) * 10.0)) / 10.0)
                start_a = starting_analysis(
                    flc, starter if starter is not None else StarterType.dol
                ).start_current_a.amperes
            start_va = (
                math.sqrt(3.0) * p.voltage.volts * start_a if three_phase else u0 * start_a
            )
            motors.append(
                GensetMotor(
                    name=c.name,
                    shaft_power=Power.kilo_watts(kw),
                    starter_type=None if starter is None else _starter_string(starter),
                    start_kva=ApparentPower(start_va),
                    circuit_id=c.id,
                    life_safety=c.life_safety,
                )
            )
    return motors


def _starter_string(t: StarterType) -> str:
    if t == StarterType.dol:
        return "DOL"
    if t == StarterType.starDelta:
        return "STAR_DELTA"
    if t == StarterType.reversing:
        return "REVERSING"
    if t == StarterType.softStarter:
        return "SOFT_STARTER"
    if t == StarterType.vfd:
        return "VFD"
    if t == StarterType.ats:
        return "ATS"
    return "PUMP"


def _aggregate_verify(lists: Sequence[Sequence[str] | None]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for lst in lists:
        if lst is None:
            continue
        for item in lst:
            if item not in seen:
                seen.add(item)
                out.append(item)
    return out


def containment_by_circuit_id_of(study: AdvancedStudy) -> dict[str, ConduitSpec]:
    return {
        cc.circuit_id: cc.conduit
        for c in study.containment.values()
        for cc in c.conduits
    }


class CapacitorArrangement(NamedTuple):
    head: str
    sub: str
    compact: str
    installed: str | None
    recommended: str | None


class TransferArrangement(NamedTuple):
    label: str
    boards: list[str]


class ServiceArrangement(NamedTuple):
    transformer: str | None
    transformer_kva: str | None
    capacitor: CapacitorArrangement | None
    transfer: TransferArrangement | None

    @property
    def transformerKva(self) -> str | None:
        return self.transformer_kva


def service_arrangement_of(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> ServiceArrangement:
    def n(v: float) -> str:
        return str(int(_dart_round(v))) if v == float(_dart_round(v)) else f"{v:.1f}"

    tx: str | None = None
    tx_kva: str | None = None
    if is_declared_mv_service(project) and service_sections(project) <= 1:
        t = service_transformer(project, sys)
        if t is not None and t.kva * t.units > 0:
            tx_kva = f"{t.units} x {n(t.kva)}" if t.units > 1 else n(t.kva)
        tx = f"TRANSFORMER {tx_kva} kVA" if tx_kva is not None else "TRANSFORMER"

    banks = installed_capacitor_banks(project)
    installed = len(banks) == 1 and banks[0].panel_id is None
    procured = capacitor_banks_to_procure(
        project,
        power_factor_correction(sys, project) if sys.supply.demand_w > 0 else None,
    )
    rec = next((b for b in procured if b.recommended), None)
    cap: CapacitorArrangement | None = None
    if installed or rec is not None:
        rec_text = (
            None
            if rec is None
            else f"{(str(rec.units) + 'x') if rec.units > 1 else ''}{n(rec.kvar)} kvar"
        )
        if installed:
            assert project.capacitor_bank_kvar is not None
            inst = f"{n(project.capacitor_bank_kvar)} kvar"
            cap = CapacitorArrangement(
                head="CAPACITOR BANK",
                sub=inst if rec_text is None else f"{inst} + {rec_text} APFC rec.",
                compact=f"CAP {inst}" if rec_text is None else f"CAP {inst} + {rec_text} rec.",
                installed=inst,
                recommended=rec_text,
            )
        else:
            assert rec_text is not None
            cap = CapacitorArrangement(
                head="APFC (RECOMMENDED)",
                sub=rec_text,
                compact=f"APFC rec. {rec_text}",
                installed=None,
                recommended=rec_text,
            )

    transfer: TransferArrangement | None = None
    gen = project.sources.generator if project.sources is not None else None
    if gen is not None and project.supply_kind != SupplyKind.generator:
        backed = genset_backed_panel_ids(project)
        parent_of: dict[str, str] = {
            c.feeds_panel_id: p.id
            for p in project.panels
            for c in p.circuits
            if c.feeds_panel_id is not None and c.feeds_panel_id != ""
        }
        transfer = TransferArrangement(
            label="COS" if gen.transfer == GeneratorTransfer.manual else "ATS",
            boards=[
                p.name
                for p in project.panels
                if p.id in backed and parent_of.get(p.id) not in backed
            ],
        )

    return ServiceArrangement(
        transformer=tx,
        transformer_kva=tx_kva,
        capacitor=cap,
        transfer=transfer,
    )


@dual_kwargs
def power_one_line_utility_sub(
    project: ElectricalProject,
    sys: ElectricalSystemResult | None,
    *,
    voltage: Voltage = Voltage(400),
) -> str | None:
    if not is_declared_mv_service(project):
        cap = project.supply_capacity_va
        if cap is None or not (cap.in_kilovolt_amperes > 0):
            return None

        def n(v: float) -> str:
            return str(int(_dart_round(v))) if v == float(_dart_round(v)) else f"{v:.1f}"

        return f"{n(voltage.volts)} V LV · {n(cap.in_kilovolt_amperes)} kVA"

    t = service_transformer(project, sys)
    if t is None or t.kva <= 0:
        return "MV via TX"

    def n2(v: float) -> str:
        return f"{v:.0f}" if v == float(_dart_round(v)) else f"{v:.1f}"

    fig = f"{t.units} x {n2(t.kva)}" if t.units > 1 else n2(t.kva)
    sections = service_sections(project)
    if sections > 1:
        return f"MV via TX {fig} kVA · {sections} sections, coupler N.O."
    return f"MV via TX {fig} kVA"


def _n(v: float) -> str:
    return str(int(_dart_round(v))) if v == float(_dart_round(v)) else f"{v:.1f}"


export_camel_aliases(globals())
