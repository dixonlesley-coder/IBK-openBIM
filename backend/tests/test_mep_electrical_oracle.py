"""Golden oracle parity tests for the Python PUIL electrical engine.

Compares `solve_electrical_live` + `compute_advanced_study` + `electrical_all_warnings`
+ `build_bom` + `advanced_bom_lines` + `sync_mep_duties` against Dart golden oracles
(`<name>.oracle.json["electrical"]`) for all five reference buildings:
`house`, `shophouse`, `office`, `apartment`, `tower`.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from mep_engine.document.mechx_import import decode_mechx
from mep_engine.electrical import ElectricalProject, LoadKind
from mep_engine.electrical.advanced_study import (
    compute_advanced_study,
    genset_plant_va,
    genset_start_floor_for,
    genset_start_motors,
    origin_panel_ids_of,
    root_service_basis_va,
    service_per_phase_basis_va,
)
from mep_engine.electrical.commercial_export import cost_estimate_to_csv, quotation_to_markdown
from mep_engine.electrical.costing import estimate_cost
from mep_engine.electrical.genset_backup import (
    effective_generator_backup_fraction,
    essential_demand_va,
    essential_demand_w,
    genset_backed_panel_ids,
    genset_backup_demand_va,
    genset_backup_demand_w,
    genset_phase_demand_va,
)
from mep_engine.electrical.mep_sync import (
    effective_busbar_clearing_time_s,
    effective_origin_fault_level,
    electrical_all_warnings,
    solve_electrical_live,
    sync_mep_duties,
)
from mep_engine.electrical.model import ElectricalSystem
from mep_engine.electrical.quotation import build_quotation
from mep_engine.electrical.sources import size_generator
from mep_engine.electrical.supply_design import SupplyLevel, mv_transformer_protection
from mep_engine.standards.puil import PuilProfile
from mep_engine.units import Current

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "isystem_oracles"
BUILDINGS = ("house", "shophouse", "office", "apartment", "tower")


def _load_fixture(name: str) -> tuple[Any, dict[str, Any]]:
    mechx_text = (FIXTURE_DIR / f"{name}.mechx.json").read_text(encoding="utf-8")
    doc = decode_mechx(mechx_text)
    oracle = json.loads((FIXTURE_DIR / f"{name}.oracle.json").read_text(encoding="utf-8"))
    return doc, oracle["electrical"]


def _assert_close(actual: float | None, expected: float | None, ctx: str, *, tol: float = 1e-6) -> None:
    if expected is None:
        assert actual is None, f"{ctx}: expected None, got {actual}"
        return
    assert actual is not None, f"{ctx}: expected {expected}, got None"
    assert math.isclose(actual, expected, rel_tol=tol, abs_tol=tol), (
        f"{ctx}: actual={actual} != expected={expected}"
    )


def _solve_bundle(name: str):
    doc, expected = _load_fixture(name)
    profile = PuilProfile()
    project: ElectricalProject = doc.electrical
    sys = solve_electrical_live(
        project,
        calibrations=doc.calibrations,
        building=doc.building,
        diversity_library=None,
        profile=profile,
    )
    adv = compute_advanced_study(profile, project, sys)
    origin = effective_origin_fault_level(project, result=sys)
    return doc, project, sys, adv, origin, expected


@pytest.mark.parametrize("name", BUILDINGS)
def test_electrical_panels_and_circuits_parity(name: str) -> None:
    _doc, project, sys, adv, _origin, expected = _solve_bundle(name)

    assert sys.order == expected["panel_order"], f"{name}: panel_order mismatch"
    assert set(sys.panels.keys()) == set(expected["panels"].keys())

    panel_models = {p.id: p for p in project.panels}
    circuit_models = {
        c.id: (p, c) for p in project.panels for c in p.circuits
    }

    for pid, ep in expected["panels"].items():
        p = sys.panels[pid]
        pm = panel_models[pid]
        pf = adv.fault.panels.get(pid)

        assert p.name == ep["name"], f"{name}.{pid}.name"
        assert p.tag == ep["tag"], f"{name}.{pid}.tag"
        assert p.system.name == ep["system"], f"{name}.{pid}.system"
        _assert_close(pm.voltage.volts, ep["voltage_v"], f"{name}.{pid}.voltage_v")
        assert pm.install_method.name == ep["install_method"], f"{name}.{pid}.install_method"
        _assert_close(pm.diversity_factor, ep["diversity_factor"], f"{name}.{pid}.diversity_factor")
        assert pm.essential == ep["essential"], f"{name}.{pid}.essential"
        assert pm.fed_by_circuit_id == ep["fed_by_circuit_id"], f"{name}.{pid}.fed_by_circuit_id"
        assert pm.floor_index == ep["riser_floor"], f"{name}.{pid}.riser_floor"

        _assert_close(p.connected_w, ep["connected_w"], f"{name}.{pid}.connected_w")
        _assert_close(p.demand_w, ep["demand_w"], f"{name}.{pid}.demand_w")
        _assert_close(p.demand_va, ep["demand_va"], f"{name}.{pid}.demand_va")
        _assert_close(p.demand_current.amperes, ep["demand_current_a"], f"{name}.{pid}.demand_current_a")

        inc = ep["incomer"]
        assert p.incomer.breaker.device_class.code == inc["device_class"], f"{name}.{pid}.incomer.device_class"
        _assert_close(p.incomer.breaker.rating_a.amperes, inc["rating_a"], f"{name}.{pid}.incomer.rating_a")
        assert p.incomer.breaker.curve.name == inc["curve"], f"{name}.{pid}.incomer.curve"
        assert p.incomer.poles == inc["poles"], f"{name}.{pid}.incomer.poles"
        _assert_close(
            p.incomer.sizing_current.amperes if p.incomer.sizing_current else None,
            inc["sizing_current_a"],
            f"{name}.{pid}.incomer.sizing_current_a",
        )
        assert p.incomer.over_range == inc["over_range"], f"{name}.{pid}.incomer.over_range"
        _assert_close(pf.incomer_ka if pf else None, inc["breaking_ka"], f"{name}.{pid}.incomer.breaking_ka")
        assert (pf.incomer_adequate if pf else None) == inc["adequate"], f"{name}.{pid}.incomer.adequate"

        bb = ep["busbar"]
        _assert_close(p.busbar.width_mm, bb["width_mm"], f"{name}.{pid}.busbar.width_mm")
        _assert_close(p.busbar.thickness_mm, bb["thickness_mm"], f"{name}.{pid}.busbar.thickness_mm")
        _assert_close(p.busbar.csa_mm2, bb["csa_mm2"], f"{name}.{pid}.busbar.csa_mm2")
        assert p.busbar.parallel_bars == bb["parallel_bars"], f"{name}.{pid}.busbar.parallel_bars"
        _assert_close(p.busbar.ampacity_a.amperes, bb["ampacity_a"], f"{name}.{pid}.busbar.ampacity_a")
        _assert_close(p.busbar.total_current_a.amperes, bb["total_current_a"], f"{name}.{pid}.busbar.total_current_a")
        assert p.busbar.sizing_reason.name == bb["sizing_reason"], f"{name}.{pid}.busbar.sizing_reason"

        npb = ep["neutral_pe_bars"]
        _assert_close(p.neutral_pe_bars.neutral_csa_mm2, npb["neutral_csa_mm2"], f"{name}.{pid}.neutral_csa_mm2")
        _assert_close(p.neutral_pe_bars.neutral_ampacity_a.amperes, npb["neutral_ampacity_a"], f"{name}.{pid}.neutral_ampacity_a")
        _assert_close(p.neutral_pe_bars.pe_csa_mm2, npb["pe_csa_mm2"], f"{name}.{pid}.pe_csa_mm2")
        _assert_close(p.neutral_pe_bars.neutral_oversize_factor, npb["neutral_oversize_factor"], f"{name}.{pid}.neutral_oversize_factor")

        _assert_close(pf.prospective_fault_ka if pf else None, ep["prospective_fault_ka"], f"{name}.{pid}.prospective_fault_ka")

        pb = ep["phase_balance"]
        _assert_close(p.phase_balance.l1, pb["l1_a"], f"{name}.{pid}.pb.l1")
        _assert_close(p.phase_balance.l2, pb["l2_a"], f"{name}.{pid}.pb.l2")
        _assert_close(p.phase_balance.l3, pb["l3_a"], f"{name}.{pid}.pb.l3")
        _assert_close(p.phase_balance.imbalance_percent, pb["imbalance_percent"], f"{name}.{pid}.pb.imbalance")

        assert [c.circuit_id for c in p.circuits] == ep["circuit_ids"], f"{name}.{pid}.circuit_ids"

        for r in p.circuits:
            ec = expected["circuits"][r.circuit_id]
            pm_c, cm = circuit_models[r.circuit_id]
            cf = adv.fault.circuits.get(r.circuit_id)
            is_feeder = r.load_kind == LoadKind.feeder or cm.feeds_panel_id is not None

            assert r.name == ec["name"], f"{name}.{r.circuit_id}.name"
            assert r.load_kind.name == ec["load_kind"], f"{name}.{r.circuit_id}.load_kind"
            assert cm.feeds_panel_id == ec["feeds_panel_id"]
            assert cm.source_equipment_id == ec["source_equipment_id"]
            assert cm.life_safety == ec["life_safety"]
            assert (cm.starter_type.name if cm.starter_type else None) == ec["starter_type"]
            assert r.three_phase == ec["three_phase"]
            assert r.phase.name == ec["phase"], f"{name}.{r.circuit_id}.phase"
            _assert_close(cm.cos_phi, ec["cos_phi"], f"{name}.{r.circuit_id}.cos_phi")
            _assert_close(cm.demand_factor, ec["demand_factor"], f"{name}.{r.circuit_id}.demand_factor")
            _assert_close(r.load_w, ec["load_w"], f"{name}.{r.circuit_id}.load_w")
            _assert_close(r.connected_w_or_load, ec["connected_w"], f"{name}.{r.circuit_id}.connected_w")
            _assert_close(r.design_current.amperes, ec["design_current_a"], f"{name}.{r.circuit_id}.design_current_a")
            _assert_close(r.design_current_exact_a, ec["design_current_exact_a"], f"{name}.{r.circuit_id}.design_current_exact_a")
            _assert_close(r.run_current_a.amperes, ec["run_current_a"], f"{name}.{r.circuit_id}.run_current_a")
            _assert_close(r.length_m, ec["length_m"], f"{name}.{r.circuit_id}.length_m")

            br = ec["breaker"]
            assert r.breaker.device_class.code == br["device_class"]
            _assert_close(r.breaker.rating_a.amperes, br["rating_a"], f"{name}.{r.circuit_id}.breaker.rating_a")
            assert r.breaker.curve.name == br["curve"]
            poles = 3 if r.phase.is_three_phase else (2 if (is_feeder and pm_c.system == ElectricalSystem.threePhase) else 1)
            assert poles == br["poles"]
            _assert_close(cf.breaker_ka if cf else None, br["breaking_ka"], f"{name}.{r.circuit_id}.breaker.breaking_ka")

            cb = ec["cable"]
            assert r.grounding.cable_type == cb["cable_type"]
            assert r.grounding.cable_spec == cb["cable_spec"]
            _assert_close(r.cable.csa_mm2, cb["csa_mm2"], f"{name}.{r.circuit_id}.cable.csa_mm2")
            assert (r.cable.runs_per_phase or 1) == cb["parallel_runs"]
            _assert_close(r.grounding.pe_csa_mm2, cb["pe_csa_mm2"], f"{name}.{r.circuit_id}.cable.pe_csa_mm2")
            _assert_close(r.grounding.neutral_csa_mm2, cb["neutral_csa_mm2"], f"{name}.{r.circuit_id}.cable.neutral_csa_mm2")
            assert r.grounding.cores == cb["cores"]
            _assert_close(r.cable.derated_iz.amperes, cb["derated_iz_a"], f"{name}.{r.circuit_id}.cable.derated_iz_a")
            _assert_close(r.cable.base_kha.amperes, cb["base_kha_a"], f"{name}.{r.circuit_id}.cable.base_kha_a")
            _assert_close(r.cable.derating_factor, cb["derating_factor"], f"{name}.{r.circuit_id}.cable.derating_factor")
            _assert_close(
                r.cable.iz_required.amperes if r.cable.iz_required else None,
                cb["iz_required_a"],
                f"{name}.{r.circuit_id}.cable.iz_required_a",
            )
            assert r.cable.vd_driven == cb["vd_driven"]
            assert r.cable_raised_for_ads == cb["raised_for_ads"]
            assert r.cable_raised_for_downstream_vd == cb["raised_for_downstream_vd"]
            assert r.cable_raised_for_selectivity == cb["raised_for_selectivity"]
            assert r.cable_raised_for_cumulative_vd == cb["raised_for_cumulative_vd"]

            vd = ec["voltage_drop"]
            _assert_close(r.voltage_drop.drop_v, vd["drop_v"], f"{name}.{r.circuit_id}.vd.drop_v")
            _assert_close(r.voltage_drop.drop_percent, vd["drop_percent"], f"{name}.{r.circuit_id}.vd.drop_percent")
            _assert_close(r.voltage_drop.limit_percent, vd["limit_percent"], f"{name}.{r.circuit_id}.vd.limit_percent")
            assert r.voltage_drop.within_limit == vd["within_limit"]
            _assert_close(r.cumulative_drop_percent, vd["cumulative_drop_percent"], f"{name}.{r.circuit_id}.vd.cum")

            flt = ec["fault"]
            if flt is None:
                assert cf is None
            else:
                assert cf is not None
                _assert_close(cf.fault_ka, flt["fault_ka"], f"{name}.{r.circuit_id}.fault.fault_ka")
                _assert_close(cf.zs_ohm, flt["zs_ohm"], f"{name}.{r.circuit_id}.fault.zs_ohm")
                _assert_close(cf.zs_max_ohm, flt["zs_max_ohm"], f"{name}.{r.circuit_id}.fault.zs_max_ohm")
                assert cf.ads_ok == flt["ads_ok"], f"{name}.{r.circuit_id}.fault.ads_ok"
                assert cf.ads_by_rcd == flt["ads_by_rcd"], f"{name}.{r.circuit_id}.fault.ads_by_rcd"

            rcd = ec["rcd"]
            assert r.rcd.required == rcd["required"]
            assert r.rcd.rating_ma == rcd["rating_ma"]
            assert (r.rcd.type.name if r.rcd.type else None) == rcd["type"]
            assert r.rcd.time_delayed == rcd["time_delayed"]


@pytest.mark.parametrize("name", BUILDINGS)
def test_electrical_supply_genset_bom_warnings_parity(name: str) -> None:
    _doc, project, sys, adv, origin, expected = _solve_bundle(name)

    ss = expected["supply_study"]
    _assert_close(origin.amperes, ss["origin_fault_a"], f"{name}.origin_fault_a")
    assert origin.basis.name == ss["origin_fault_basis"], f"{name}.origin_fault_basis"
    _assert_close(adv.fault.origin_fault_ka, ss["origin_fault_ka"], f"{name}.origin_fault_ka")
    _assert_close(effective_busbar_clearing_time_s(project), ss["busbar_clearing_time_s"], f"{name}.clearing_s")

    service_roots = sorted(origin_panel_ids_of(sys, project))
    assert [
        {"panel_id": rid, "basis_va": pytest.approx(root_service_basis_va(project, sys, rid), rel=1e-6, abs=1e-6)}
        for rid in service_roots
    ] == ss["service_roots"]
    _assert_close(
        service_per_phase_basis_va(project, sys, service_roots),
        ss["service_per_phase_basis_va"],
        f"{name}.service_per_phase_basis_va",
    )

    ea = ss["earthing"]
    assert sys.earthing.system.name == ea["system"]
    assert sys.earthing.requires_rcd == ea["requires_rcd"]
    _assert_close(sys.earthing.main_earthing_conductor_mm2, ea["main_earthing_conductor_mm2"], f"{name}.earthing.pe")
    _assert_close(sys.earthing.main_bonding_conductor_mm2, ea["main_bonding_conductor_mm2"], f"{name}.earthing.bond")
    _assert_close(sys.earthing.electrode_resistance_target.ohms, ea["electrode_resistance_target_ohm"], f"{name}.earthing.ra")

    sy = ss["system_supply"]
    _assert_close(sys.supply.connected_w, sy["connected_w"], f"{name}.supply.connected_w")
    _assert_close(sys.supply.demand_w, sy["demand_w"], f"{name}.supply.demand_w")
    _assert_close(sys.supply.demand_va.volt_amperes, sy["demand_va"], f"{name}.supply.demand_va")
    assert sys.supply.system.name == sy["system"]
    _assert_close(sys.supply.voltage.volts, sy["voltage_v"], f"{name}.supply.voltage_v")

    sd = ss["supply_design"]
    assert adv.supply.lv_or_mv.name == sd["level"]
    _assert_close(adv.supply.demand_kva, sd["demand_kva"], f"{name}.sd.demand_kva")
    _assert_close(adv.supply.lv_voltage.volts, sd["lv_voltage_v"], f"{name}.sd.lv_voltage_v")
    _assert_close(adv.supply.mv_voltage.volts if adv.supply.mv_voltage else None, sd["mv_voltage_v"], f"{name}.sd.mv_voltage_v")
    _assert_close(adv.supply.transformer_kva, sd["transformer_kva"], f"{name}.sd.transformer_kva")
    assert adv.supply.units == sd["units"]
    assert adv.supply.declared == sd["declared"]
    assert adv.supply.declared_below_demand == sd["declared_below_demand"]
    assert adv.supply.ladder_exceeded == sd["ladder_exceeded"]
    _assert_close(adv.supply.impedance_pct, sd["impedance_pct"], f"{name}.sd.impedance_pct")
    _assert_close(adv.supply.primary_flc.amperes if adv.supply.primary_flc else None, sd["primary_flc_a"], f"{name}.sd.primary_flc_a")
    _assert_close(adv.supply.secondary_flc.amperes if adv.supply.secondary_flc else None, sd["secondary_flc_a"], f"{name}.sd.secondary_flc_a")

    _assert_close(adv.recommended_daya_va, ss["recommended_daya_va"], f"{name}.recommended_daya_va")
    assert adv.recommended_daya_three_phase == ss["recommended_daya_three_phase"]

    pf = ss["power_factor"]
    _assert_close(adv.power_factor.total_kw, pf["total_kw"], f"{name}.pf.total_kw")
    _assert_close(adv.power_factor.total_kvar, pf["total_kvar"], f"{name}.pf.total_kvar")
    _assert_close(adv.power_factor.existing_pf, pf["existing_pf"], f"{name}.pf.existing_pf")
    _assert_close(adv.power_factor.uncorrected_pf, pf["uncorrected_pf"], f"{name}.pf.uncorrected_pf")
    _assert_close(adv.power_factor.installed_kvar, pf["installed_kvar"], f"{name}.pf.installed_kvar")
    assert adv.power_factor.leading == pf["leading"]
    _assert_close(adv.power_factor.target_pf, pf["target_pf"], f"{name}.pf.target_pf")
    assert adv.power_factor.needed == pf["needed"]
    _assert_close(adv.power_factor.required_kvar, pf["required_kvar"], f"{name}.pf.required_kvar")
    _assert_close(adv.power_factor.bank_kvar, pf["bank_kvar"], f"{name}.pf.bank_kvar")
    assert adv.power_factor.banks == pf["banks"]

    eg = expected["genset"]
    gen_model = project.sources.generator if project.sources else None
    if eg is None:
        assert gen_model is None
    else:
        assert gen_model is not None
        start_floor = genset_start_floor_for(project, sys)
        unforced = size_generator(
            genset_backup_demand_va(project, sys),
            mode=gen_model.mode,
            transfer=gen_model.transfer,
            backup_power=genset_backup_demand_w(project, sys),
            min_kva_for_start=start_floor,
        )
        _assert_close(gen_model.kva.in_kilovolt_amperes if gen_model.kva else None, eg["declared_kva"], f"{name}.genset.declared_kva")
        assert gen_model.units == eg["units"]
        assert gen_model.mode.name == eg["mode"]
        assert gen_model.transfer.name == eg["transfer"]
        assert sorted(genset_backed_panel_ids(project)) == eg["backed_panel_ids"]
        _assert_close(effective_generator_backup_fraction(project), eg["effective_backup_fraction"], f"{name}.genset.fraction")
        _assert_close(essential_demand_va(project, sys), eg["essential_demand_va"], f"{name}.genset.ess_va")
        _assert_close(essential_demand_w(project, sys), eg["essential_demand_w"], f"{name}.genset.ess_w")
        _assert_close(genset_backup_demand_va(project, sys).volt_amperes, eg["backup_demand_va"], f"{name}.genset.bak_va")
        _assert_close(genset_backup_demand_w(project, sys).watts, eg["backup_demand_w"], f"{name}.genset.bak_w")
        _assert_close(genset_phase_demand_va(project, sys), eg["phase_demand_va"], f"{name}.genset.phase_va")
        _assert_close(start_floor.in_kilovolt_amperes, eg["start_floor_kva"], f"{name}.genset.start_floor")
        _assert_close(genset_plant_va(project, sys), eg["genset_plant_va"], f"{name}.genset.plant_va")

        actual_motors = [
            {
                "circuit_id": m.circuit_id,
                "name": m.name,
                "shaft_kw": pytest.approx(m.shaft_power.in_kilo_watts, rel=1e-6, abs=1e-6),
                "starter_type": m.starter_type,
                "start_kva": pytest.approx(m.start_kva.in_kilovolt_amperes, rel=1e-6, abs=1e-6) if m.start_kva else None,
                "life_safety": m.life_safety,
            }
            for m in genset_start_motors(project, sys=sys)
        ]
        assert actual_motors == eg["start_motors"], f"{name}.genset.start_motors"

        _assert_close(unforced.rating_kva.in_kilovolt_amperes, eg["unforced_sizing"]["rating_kva"], f"{name}.genset.unforced.kva")
        assert unforced.units == eg["unforced_sizing"]["units"]
        _assert_close(unforced.backup_kva.in_kilovolt_amperes, eg["unforced_sizing"]["backup_kva"], f"{name}.genset.unforced.bak")
        _assert_close(unforced.fuel_lph, eg["unforced_sizing"]["fuel_lph"], f"{name}.genset.unforced.fuel")
        _assert_close(unforced.day_tank_l, eg["unforced_sizing"]["day_tank_l"], f"{name}.genset.unforced.tank")
        _assert_close(unforced.runtime_hours, eg["unforced_sizing"]["runtime_hours"], f"{name}.genset.unforced.rt")

        ol = adv.power_one_line
        assert ol is not None
        g_sizing = ol.genset_sizing
        if eg["one_line_sizing"] is None:
            assert g_sizing is None
        else:
            assert g_sizing is not None
            _assert_close(g_sizing.rating_kva.in_kilovolt_amperes, eg["one_line_sizing"]["rating_kva"], f"{name}.genset.ol.kva")
            assert g_sizing.units == eg["one_line_sizing"]["units"]
            assert (g_sizing.governing.name if g_sizing.governing else None) == eg["one_line_sizing"]["governing"]
            if eg["one_line_sizing"]["floors_kva"] is not None:
                assert g_sizing.floors_kva is not None
                _assert_close(g_sizing.floors_kva.running, eg["one_line_sizing"]["floors_kva"]["running"], f"{name}.genset.fl.run")
                _assert_close(g_sizing.floors_kva.start, eg["one_line_sizing"]["floors_kva"]["start"], f"{name}.genset.fl.start")
                _assert_close(g_sizing.floors_kva.ads, eg["one_line_sizing"]["floors_kva"]["ads"], f"{name}.genset.fl.ads")

        gs = ol.genset_start
        if eg["genset_start"] is None:
            assert gs is None
        else:
            assert gs is not None
            _assert_close(gs.genset_kva.in_kilovolt_amperes, eg["genset_start"]["genset_kva"], f"{name}.gs.kva")
            assert gs.limiting_motor_name == eg["genset_start"]["limiting_motor_name"]
            _assert_close(gs.starting_kva.in_kilovolt_amperes, eg["genset_start"]["starting_kva"], f"{name}.gs.start_kva")
            _assert_close(gs.estimated_dip_pct, eg["genset_start"]["estimated_dip_pct"], f"{name}.gs.dip")
            assert gs.acceptable == eg["genset_start"]["acceptable"]
            _assert_close(gs.recommended_min_genset_kva.in_kilovolt_amperes, eg["genset_start"]["recommended_min_genset_kva"], f"{name}.gs.rec")

        sl = ol.genset_step_load
        if eg["step_load"] is None:
            assert sl is None
        else:
            assert sl is not None
            _assert_close(sl.step_kw, eg["step_load"]["step_kw"], f"{name}.sl.step_kw")
            _assert_close(sl.rated_kw, eg["step_load"]["rated_kw"], f"{name}.sl.rated_kw")
            _assert_close(sl.allowable_kw, eg["step_load"]["allowable_kw"], f"{name}.sl.allowable_kw")
            assert sl.exceeded == eg["step_load"]["exceeded"]

        assert sorted(adv.genset_ads_failed_circuit_ids) == eg["genset_ads_failed_circuit_ids"]

    emv = expected["mv_protection"]
    mv_prot = (
        mv_transformer_protection(adv.supply.transformer_kva, units=adv.supply.units)
        if (adv.supply.lv_or_mv == SupplyLevel.mv and adv.supply.transformer_kva is not None)
        else None
    )
    if emv is None:
        assert mv_prot is None
    else:
        assert mv_prot is not None
        _assert_close(mv_prot.kva, emv["kva"], f"{name}.mv.kva")
        assert mv_prot.units == emv["units"]
        _assert_close(mv_prot.flc_a, emv["flc_a"], f"{name}.mv.flc_a")
        assert mv_prot.fused == emv["fused"]
        _assert_close(mv_prot.fuse_a, emv["fuse_a"], f"{name}.mv.fuse_a")
        _assert_close(mv_prot.ct_primary_a, emv["ct_primary_a"], f"{name}.mv.ct")
        assert mv_prot.device == emv["device"]

    # Electrical BOM parity
    actual_bom = adv.bom.lines
    expected_bom = expected["electrical_bom"]
    assert len(actual_bom) == len(expected_bom), f"{name}.bom len: {len(actual_bom)} vs {len(expected_bom)}"
    for i, (al, el) in enumerate(zip(actual_bom, expected_bom)):
        assert al.description == el["description"], f"{name}.bom[{i}].description"
        assert al.category.name == el["category"], f"{name}.bom[{i}].category"
        assert al.sku == el["sku"], f"{name}.bom[{i}].sku"
        assert al.price_key == el["price_key"], f"{name}.bom[{i}].price_key"
        _assert_close(al.qty, el["qty"], f"{name}.bom[{i}].qty")
        assert al.runs == el["runs"], f"{name}.bom[{i}].runs"
        assert al.breaking_capacity_short == el["breaking_capacity_short"], f"{name}.bom[{i}].bk_short"
        assert al.device_substituted == el["device_substituted"], f"{name}.bom[{i}].substituted"

    # Warnings parity
    actual_warnings = electrical_all_warnings(sys, adv)
    expected_warnings = expected["warnings"]
    assert len(actual_warnings) == len(expected_warnings), (
        f"{name}.warnings len: {len(actual_warnings)} vs {len(expected_warnings)}\n"
        f"actual={[w.code for w in actual_warnings]}\nexpected={[w['code'] for w in expected_warnings]}"
    )
    for i, (aw, ew) in enumerate(zip(actual_warnings, expected_warnings)):
        assert aw.code == ew["code"], f"{name}.warnings[{i}].code"
        assert aw.severity.name == ew["severity"], f"{name}.warnings[{i}].severity"
        assert aw.panel_id == ew["panel_id"], f"{name}.warnings[{i}].panel_id"
        assert aw.circuit_id == ew["circuit_id"], f"{name}.warnings[{i}].circuit_id"
        assert aw.message == ew["message"], f"{name}.warnings[{i}].message"


@pytest.mark.parametrize("name", BUILDINGS)
def test_electrical_commercial_and_sync_smoke(name: str) -> None:
    doc, _project, _sys, adv, _origin, _expected = _solve_bundle(name)

    # Costing + quotation + export
    prices = {l.price_key: 100.0 for l in adv.bom.lines if l.price_key}
    est = estimate_cost(adv.bom, prices, currency="USD")
    assert est.grand_total > 0
    quote = build_quotation(est)
    assert quote.grand_total >= est.grand_total
    csv_txt = cost_estimate_to_csv(est)
    assert "qty,category,description,sku,unit_price,line_total,matched" in csv_txt
    md_txt = quotation_to_markdown(quote, est, project_name=name)
    assert "Quotation" in md_txt and "Bill of materials" in md_txt

    # MEP sync returns valid ElectricalProject and preserves panels
    synced = sync_mep_duties(doc)
    assert isinstance(synced, ElectricalProject)
    assert len(synced.panels) >= len(doc.electrical.panels)
