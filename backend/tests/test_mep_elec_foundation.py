"""Wave 2 electrical foundation + subsystem modules (PUIL).

Covers the `.mechx.json` electrical decode/encode round-trip on all five
reference buildings plus unit tests for busbar, SPD, harmonics, PFC,
containment, enclosure, UPS, load_list, control and earthing.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from mep_engine.document.mechx_import import decode_mechx, encode_mechx
from mep_engine.electrical import (
    busbar,
    containment,
    earthing,
    enclosure,
    harmonics,
    load_list,
    power_factor,
    spd,
    ups,
)
from mep_engine.electrical.control import motor_flc, motor_flc_1ph, select_contactor, select_vfd
from mep_engine.electrical.control.starter import StarterType
from mep_engine.electrical.earthing import (
    EarthingSystem,
    GroundingResult,
    RcdSpec,
    RcdType,
    compute_earthing,
    rcd_type_rank,
    recommended_rcd_type,
    size_grounding,
)
from mep_engine.electrical.load_kind import LoadKind
from mep_engine.electrical.model import (
    CircuitRole,
    ElectricalCircuit,
    ElectricalPanel,
    ElectricalProject,
    ElectricalSystem,
)
from mep_engine.electrical.panel_results import (
    ElectricalCircuitResult,
    ElectricalPanelResult,
    IncomerResult,
    PhaseAssignment,
    PhaseBalanceResult,
)
from mep_engine.electrical.results import (
    BreakerResult,
    BusbarResult,
    BusbarSizingReason,
    CableResult,
    NeutralPeBars,
    VoltageDropResult,
)
from mep_engine.standards.puil import BreakerClass, BreakerCurve, CableInstallMethod, PuilProfile
from mep_engine.units import Current, Power, Voltage

FIXTURES = Path(__file__).parent / "fixtures" / "isystem_oracles"
BUILDINGS = ["apartment", "house", "office", "shophouse", "tower"]

PROFILE = PuilProfile()


# ── .mechx.json electrical decode / encode round-trip ────────────────────────


@pytest.mark.parametrize("name", BUILDINGS)
def test_mechx_electrical_round_trip(name: str) -> None:
    raw = (FIXTURES / f"{name}.mechx.json").read_text(encoding="utf-8")
    elec = json.loads(raw)["electrical"]
    assert isinstance(elec, dict)

    # Typed model decode → encode is lossless.
    project = ElectricalProject.from_json(elec)
    assert len(project.panels) > 0
    assert project.to_json() == elec
    # …and idempotent through a second pass.
    assert ElectricalProject.from_json(project.to_json()).to_json() == elec

    # Whole-document decode → encode keeps the electrical block verbatim.
    doc = decode_mechx(raw)
    assert json.loads(encode_mechx(doc))["electrical"] == elec


# ── busbar ───────────────────────────────────────────────────────────────────


def test_busbar_picks_smallest_rung_covering_current() -> None:
    r = busbar.size_busbar(PROFILE, Current(100))
    assert r.ampacity_a.amperes >= 100
    assert r.parallel_bars == 1
    assert r.sizing_reason is BusbarSizingReason.ampacity
    assert r.withstand is None
    # a smaller rung must not cover it
    smaller = [b for b in PROFILE.copper_busbar_table if b.csa_mm2 < r.csa_mm2]
    assert all(b.ampacity_a.amperes < 100 for b in smaller)


def test_busbar_fault_floor_reports_withstand_governed() -> None:
    r = busbar.sizeBusbar(PROFILE, Current(40), faultKa=50.0)
    assert r.withstand is not None and r.withstand.adequate
    assert r.sizing_reason is BusbarSizingReason.withstand
    assert r.csa_mm2 >= busbar.min_csa_for_withstand(PROFILE, 50.0) - 1e-9
    assert r.withstand.fault_ka == 50.0
    assert r.withstand.duration_s == 1.0


def test_busbar_withstand_math() -> None:
    assert busbar.min_csa_for_withstand(PROFILE, 0) == 0
    w = busbar.check_busbar_withstand(PROFILE, 100.0, 5.0, duration_s=1.0)
    expected = round(PROFILE.busbar_short_time_density_a_per_mm2 * 100 / 1000, 2)
    assert w.icw_ka == expected
    assert w.adequate is (expected + 1e-6 >= 5.0)
    # shorter clearing time raises Icw by 1/√t
    w2 = busbar.check_busbar_withstand(PROFILE, 100.0, 5.0, duration_s=0.25)
    assert w2.icw_ka == pytest.approx(expected / math.sqrt(0.25), abs=0.01)


def test_busbar_parallel_factor_ladder() -> None:
    assert [busbar.parallel_bar_factor(n) for n in (0, 1, 2, 3, 4)] == [1.0, 1.0, 1.7, 2.35, 2.8]
    assert busbar.parallel_bar_factor(6) == pytest.approx(4.2)


def test_busbar_beyond_table_is_parallel_top_bars() -> None:
    top = PROFILE.copper_busbar_table[-1]
    need = top.ampacity_a.amperes * 1.7 + 50  # beyond 2 bars
    r = busbar.size_busbar(PROFILE, Current(need))
    assert r.parallel_bars >= 3
    assert r.width_mm == top.width_mm and r.thickness_mm == top.thickness_mm
    assert r.csa_mm2 == pytest.approx(r.parallel_bars * top.csa_mm2)
    assert r.ampacity_a.amperes >= need - 1
    assert r.bar_csa_mm2 == pytest.approx(top.csa_mm2)


def test_busbar_neutral_pe_default_and_oversize() -> None:
    base = busbar.size_busbar(PROFILE, Current(100))
    n = busbar.size_neutral_pe_bars(base.csa_mm2, base.ampacity_a)
    assert n.neutral_csa_mm2 == pytest.approx(base.csa_mm2)
    assert n.oversized is False
    assert n.neutral_oversize_factor == 1
    assert n.pe_csa_mm2 >= 6
    big = busbar.size_neutral_pe_bars(
        base.csa_mm2,
        base.ampacity_a,
        profile=PROFILE,
        neutral_oversize_factor=1.73,
        triplen_fraction=0.5,
        phase_sizing_current_a=base.ampacity_a.amperes,
    )
    assert big.oversized is True
    assert big.neutral_ampacity_a.amperes >= 1.73 * base.ampacity_a.amperes - 1
    assert big.neutral_oversize_factor == 1.73


def test_busbar_pe_rule_and_specs() -> None:
    def pe(csa: float) -> float:
        return busbar.size_neutral_pe_bars(csa, Current(500)).pe_csa_mm2

    assert pe(10) == 10
    assert pe(25) == 16
    assert pe(100) == 50
    spec = busbar.bar_set_spec(200.0, 2, 100.0, 10.0)
    assert spec == "2 × (100×10 mm) (200 mm²)"
    assert busbar.bar_set_spec(60.5, 1, 0, 0) == "60.5 mm²"
    nb = NeutralPeBars(
        neutral_csa_mm2=300, neutral_ampacity_a=Current(1000), pe_csa_mm2=150,
        neutral_parallel_bars=2, pe_parallel_bars=1,
        set_bar_width_mm=100, set_bar_thickness_mm=10,
    )
    assert busbar.neutral_bar_spec(nb) == "2 × (100×10 mm) (300 mm²)"
    assert busbar.pe_bar_spec(nb) == "150 mm²"
    assert busbar.sizeNeutralPeBars is busbar.size_neutral_pe_bars


# ── SPD ──────────────────────────────────────────────────────────────────────


def test_spd_origin_type2_and_type1plus2() -> None:
    plain = spd.recommend_spd(at_origin=True, feeder_distance_m=0, earthing_system="TN-S")
    assert plain.recommended and plain.type is spd.SpdType.type2
    assert plain.connection is spd.SpdConnection.commonMode and plain.npe_uc_v is None
    assert plain.uc_v == 275 and plain.up_kv == 1.2 and plain.in_ka == 20 and plain.imax_ka == 40
    assert plain.protection_rating is spd.SpdProtectionRating.good
    assert plain.up_kv_max == 1.5

    lps = spd.recommendSpd(atOrigin=True, feederDistanceM=0.0, earthingSystem="TN-C-S", hasExternalLps=True)
    assert lps.type is spd.SpdType.type1plus2 and lps.type.label == "Type 1+2"
    assert lps.iimp_ka == 12.5
    assert "external Lightning Protection System" in lps.note
    oh = spd.recommend_spd(at_origin=True, feeder_distance_m=0, earthing_system="TN-S", overhead_supply=True)
    assert "overhead line" in oh.note


def test_spd_sub_board_distance_and_tt() -> None:
    near = spd.recommend_spd(at_origin=False, feeder_distance_m=10, earthing_system="tt")
    assert near.recommended is False and near.type is spd.SpdType.type2
    assert "optional" in near.note
    far = spd.recommend_spd(at_origin=False, feeder_distance_m=10.5, earthing_system="TT")
    assert far.recommended is True
    assert far.connection is spd.SpdConnection.threePlusOne
    assert far.npe_uc_v == 335
    assert "N-PE module Uc >= 335 V." in far.note
    assert "(> 10.0 m)" in far.note
    assert spd.SpdType.type3.index == 2
    assert spd.rate_pup(2.0) is spd.SpdProtectionRating.acceptable
    assert spd.rate_pup(3.0) is spd.SpdProtectionRating.inadequate


# ── UPS ──────────────────────────────────────────────────────────────────────


def test_ups_constants() -> None:
    assert ups.k_ups_efficiency == 0.94 and ups.kUpsEfficiency == 0.94
    assert ups.k_ups_recharge_allowance == 1.10
    assert ups.k_ups_input_factor == pytest.approx(1.10 / 0.94)
    assert ups.kUpsInputFactor == ups.k_ups_input_factor
    assert 1.17 < ups.k_ups_input_factor < 1.171


# ── helpers building a sized panel result (no compute dependency) ────────────


def _circuit(
    cid: str,
    kind: LoadKind = LoadKind.general,
    *,
    ib: float = 10.0,
    in_a: float = 16.0,
    three_phase: bool = False,
    csa: float = 2.5,
    neutral: float = 2.5,
    cores: int = 3,
    cls: BreakerClass = BreakerClass.mcb,
    rcd: bool = False,
    runs: int | None = None,
) -> ElectricalCircuitResult:
    return ElectricalCircuitResult(
        circuit_id=cid,
        name=cid.upper(),
        load_kind=kind,
        design_current=Current(ib),
        three_phase=three_phase,
        phase=PhaseAssignment.l1,
        breaker=BreakerResult(rating_a=Current(in_a), device_class=cls, curve=BreakerCurve.c),
        cable=CableResult(
            csa_mm2=csa, base_kha=Current(30), derated_iz=Current(25), derating_factor=1.0,
            runs_per_phase=runs,
        ),
        voltage_drop=VoltageDropResult(drop_v=1.0, drop_percent=0.4, limit_percent=4.0, within_limit=True),
        cumulative_drop_percent=0.4,
        grounding=GroundingResult(
            pe_csa_mm2=csa, neutral_csa_mm2=neutral, cores=cores, cable_spec="x", cable_type="NYM"
        ),
        rcd=RcdSpec(required=rcd, rating_ma=30),
    )


def _panel(circuits: list[ElectricalCircuitResult], *, poles: int = 3, spare: int = 0,
           inc_a: float = 63.0, demand_a: float = 40.0, bus_csa: float = 60.0) -> ElectricalPanelResult:
    return ElectricalPanelResult(
        panel_id="P1",
        name="Panel 1",
        system=ElectricalSystem.threePhase,
        circuits=circuits,
        incomer=IncomerResult(
            breaker=BreakerResult(rating_a=Current(inc_a), device_class=BreakerClass.mccb, curve=BreakerCurve.c),
            poles=poles,
        ),
        busbar=BusbarResult(
            width_mm=30, thickness_mm=2, csa_mm2=bus_csa, ampacity_a=Current(200),
            total_current_a=Current(demand_a),
        ),
        busbar_sections=[],
        neutral_pe_bars=NeutralPeBars(neutral_csa_mm2=bus_csa, neutral_ampacity_a=Current(200), pe_csa_mm2=30),
        connected_w=20000,
        demand_w=15000,
        demand_current=Current(demand_a),
        phase_balance=PhaseBalanceResult(l1=10, l2=10, l3=10, imbalance_percent=0),
        warnings=[],
        spare_ways_reserved=spare,
    )


# ── harmonics ────────────────────────────────────────────────────────────────


def test_harmonics_threshold_helpers() -> None:
    assert harmonics.thd_band_for(0.1) is harmonics.ThdBand.low
    assert harmonics.thd_band_for(0.2) is harmonics.ThdBand.moderate
    assert harmonics.thd_band_for(0.45) is harmonics.ThdBand.high
    assert harmonics.ThdBand.high.index == 2 and harmonics.ThdBand.moderate.label == "moderate"
    assert harmonics.neutral_oversize_factor(0.1) == 1
    assert harmonics.neutralOversizeFactor(1.0) == pytest.approx(math.sqrt(3))
    mid = harmonics.neutral_oversize_factor(0.665)
    assert 1.3 < mid < 1.45
    assert harmonics.is_non_linear_kind(LoadKind.ups) and harmonics.is_non_linear_kind(LoadKind.welding)
    assert not harmonics.is_non_linear_kind(LoadKind.general)


def test_harmonics_none_when_linear() -> None:
    panel = _panel([_circuit("c1"), _circuit("c2")])
    assert harmonics.estimate_harmonics(panel, PROFILE) is None


def test_harmonics_single_phase_ups_oversizes_neutral() -> None:
    panel = _panel(
        [_circuit("c1", ib=5), _circuit("c2", LoadKind.ups, ib=15, neutral=16, csa=16),
         _circuit("sp", LoadKind.spare, ib=99)],
        poles=1,
    )
    r = harmonics.estimate_harmonics(panel, PROFILE)
    assert r is not None
    assert r.non_linear_fraction == 0.75 and r.single_phase_fraction == 0.75
    assert r.three_phase_fraction == 0.0
    assert r.neutral_oversize_factor == pytest.approx(round(harmonics.neutral_oversize_factor(0.75), 2))
    assert r.recommended_neutral_csa_mm2 >= 16 * r.neutral_oversize_factor - 1e-9
    assert r.recommended_neutral_csa_mm2 in PROFILE.standard_sections_mm2
    assert r.thd_band is harmonics.ThdBand.high
    assert r.filter_recommended and not r.reactor_recommended
    assert "triplen-harmonic neutral current" in r.note
    assert "harmonic filter is recommended" in r.note


def test_harmonics_drive_fed_three_phase_reactor() -> None:
    panel = _panel([_circuit("m1", LoadKind.motor, ib=30, three_phase=True), _circuit("c1", ib=10)])
    r = harmonics.estimateHarmonics(panel, PROFILE, driveFedCircuitIds={"m1"})
    assert r is not None
    assert r.three_phase_fraction == 0.75
    assert r.reactor_recommended and r.filter_recommended
    assert "fit 3% input line reactors and a harmonic filter" in r.note
    # explicit fraction override
    r2 = harmonics.estimate_harmonics(panel, PROFILE, non_linear_fraction=0.1)
    assert r2 is not None and r2.three_phase_fraction == 0.1 and r2.thd_band is harmonics.ThdBand.low
    assert "low distortion expected" in r2.note
    assert r2.verify_items and "NOT an" in r2.verify_items[0]


# ── power factor correction ──────────────────────────────────────────────────


def _pf_project(circuits: list[ElectricalCircuit], *, bank: float | None = None) -> ElectricalProject:
    return ElectricalProject(
        panels=[ElectricalPanel(id="MDP", name="MDP", circuits=circuits)],
        capacitor_bank_kvar=bank,
    )


def test_pf_helpers() -> None:
    assert power_factor.capacitor_step_kvar(50) == 5 and power_factor.capacitor_step_kvar(100) == 25
    assert power_factor.capacitor_step_kvar(300) == 50
    assert power_factor._select_capacitor_banks(60).kvar == 75
    sel = power_factor._select_capacitor_banks(2500)
    assert sel.kvar == 1000 and sel.banks == 3
    assert power_factor.pf_penalty_threshold == 0.85 and power_factor.pf_target_default == 0.95
    vfd = ElectricalCircuit(id="v", name="v", load_kind=LoadKind.pump, starter_type=StarterType.vfd)
    dol = ElectricalCircuit(id="d", name="d", load_kind=LoadKind.pump, starter_type=StarterType.dol)
    gen = ElectricalCircuit(id="g", name="g", load_kind=LoadKind.general, starter_type=StarterType.vfd)
    assert power_factor.is_drive_fed_circuit(vfd)
    assert not power_factor.is_drive_fed_circuit(dol)
    assert not power_factor.is_drive_fed_circuit(gen)


def test_installed_and_procured_banks() -> None:
    cap = ElectricalCircuit(id="cap", name="PFC", load_kind=LoadKind.capacitor, load_w=50000)
    proj = _pf_project([cap, ElectricalCircuit(id="l", name="L", load_w=1000)])
    banks = power_factor.installed_capacitor_banks(proj)
    assert banks == [power_factor.InstalledCapacitorBank(panel_id="MDP", kvar=50.0)]
    declared = _pf_project([ElectricalCircuit(id="l", name="L", load_w=1000)], bank=75.0)
    assert power_factor.installedCapacitorBanks(declared)[0].kvar == 75.0
    assert power_factor.installed_capacitor_banks(_pf_project([])) == []

    needed = power_factor.PowerFactorResult(
        total_kw=100, total_kvar=100, existing_pf=0.7, target_pf=0.95, needed=True,
        required_kvar=50, bank_kvar=150, step_kvar=25, steps=6, detuned=True, note="",
        verify_items=(), banks=2,
    )
    out = power_factor.capacitor_banks_to_procure(proj, needed)
    assert len(out) == 2 and out[0].recommended is False
    assert out[1].recommended and out[1].units == 2 and out[1].kvar == 75.0
    assert out[1].steps == 6 and out[1].detuned
    assert len(power_factor.capacitor_banks_to_procure(proj, None)) == 1


def test_pf_unit_dataclass_defaults() -> None:
    r = power_factor.PowerFactorResult(
        total_kw=1, total_kvar=0, existing_pf=1, target_pf=0.95, needed=False,
        required_kvar=0, bank_kvar=0, step_kvar=0, steps=0, detuned=False, note="n",
        verify_items=(),
    )
    assert r.uncorrected_pf == 1.0 and r.installed_kvar == 0 and r.banks == 1 and not r.leading
    assert r.bankKvar == 0 and r.verifyItems == ()


# ── containment ──────────────────────────────────────────────────────────────


def test_containment_cable_od_and_conduit() -> None:
    assert containment.cable_outer_diameter_mm(0, 3) == 0
    od = containment.cable_outer_diameter_mm(2.5, 3)
    assert od == 9.6
    spec = containment.size_conduit(2.5, 3)
    assert spec.conduit_size_mm == 20 and spec.fill_pct == 32.3 and spec.issues_conduit
    huge = containment.size_conduit(630, 5)
    assert huge.conduit_size_mm == 63 and huge.fill_pct > 53 and not huge.issues_conduit
    # cores are clamped to 1..5
    assert containment.cable_outer_diameter_mm(16, 9) == containment.cable_outer_diameter_mm(16, 5)
    assert containment.conduit_sizes[0].nominal_mm == 16
    assert containment.layup_factor[4] == 2.42


def test_containment_routes() -> None:
    R = containment.ContainmentRoute
    assert containment.route_for_install_method(CableInstallMethod.tray) is R.tray
    assert containment.route_for_install_method(CableInstallMethod.air) is R.tray
    assert containment.route_for_install_method(CableInstallMethod.wall) is R.clipped
    for m in (CableInstallMethod.conduit, CableInstallMethod.trunking, CableInstallMethod.buried):
        assert containment.route_for_install_method(m) is R.conduit
    panel = ElectricalPanel(id="P", name="P", install_method=CableInstallMethod.buried)
    gnd = ElectricalCircuit(id="a", name="a", laying="ground")
    air = ElectricalCircuit(id="b", name="b", laying="air")
    plain = ElectricalCircuit(id="c", name="c")
    assert containment.effective_install_method(gnd, panel) is CableInstallMethod.buried
    assert containment.effective_install_method(air, panel) is CableInstallMethod.conduit
    assert containment.effective_install_method(plain, panel) is CableInstallMethod.buried


def test_containment_tray_and_parallel_runs() -> None:
    panel = _panel([
        _circuit("c1"),
        _circuit("f1", csa=95, cores=4, runs=2, three_phase=True),
        _circuit("sp", LoadKind.spare),
    ])
    res = containment.containment_for(panel)
    assert res.panel_id == "P1"
    assert [c.circuit_id for c in res.conduits] == ["c1", "f1"]  # spare excluded
    assert [c.count for c in res.conduits] == [1, 2]
    assert res.total_conduit_count == 3
    assert res.tray.cable_count == 3
    od1 = containment.cable_outer_diameter_mm(2.5, 3)
    od2 = containment.cable_outer_diameter_mm(95, 4)
    need = (od1 + 2 * od2) * 1.1
    assert res.tray.width_mm == next(w for w in containment.cable_tray_widths_mm if need <= w)
    assert res.tray.fill_pct == round(need / res.tray.width_mm * 100, 1)
    assert len(res.verify_items) == 3
    # routing via methodOf
    routed = containment.containment_for(
        panel, method_of=lambda cid: CableInstallMethod.tray if cid == "f1" else None
    )
    assert routed.conduits[0].conduit.route is containment.ContainmentRoute.conduit
    assert routed.conduits[1].conduit.route is containment.ContainmentRoute.tray
    assert routed.conduits[1].conduit.issues_conduit is False


def test_containment_star_delta_motor_leads() -> None:
    base = _circuit("m1", LoadKind.motor, three_phase=True, csa=35, cores=4)
    leads = CableResult(
        csa_mm2=16, base_kha=Current(80), derated_iz=Current(70), derating_factor=1.0, runs_per_phase=2
    )
    c = ElectricalCircuitResult(
        circuit_id=base.circuit_id, name=base.name, load_kind=base.load_kind,
        design_current=base.design_current, three_phase=True, phase=base.phase,
        breaker=base.breaker, cable=base.cable, voltage_drop=base.voltage_drop,
        cumulative_drop_percent=0.0, grounding=base.grounding, rcd=base.rcd, motor_leads=leads,
    )
    f = containment.field_cables_of(c)
    assert (f.csa_mm2, f.cores, f.count) == (16, 4, 4)


# ── enclosure ────────────────────────────────────────────────────────────────


def test_enclosure_device_modules() -> None:
    dm = enclosure.device_modules
    assert dm(device_class="MCB", poles=3) == 3
    assert dm(device_class="mcb", poles=1, rcd_required=True) == 3
    assert dm(device_class="MCCB", poles=3, rating_a=100) == 5   # 90/18
    assert dm(device_class="MCCB", poles=3, rating_a=200) == 6   # 105/18 → 6
    assert dm(device_class="MCCB", poles=3, rating_a=630) == 8   # 140/18 → 8
    assert dm(device_class="mccb", poles=3) == 5                 # null rating → smallest band
    assert dm(device_class="ACB", poles=3, rating_a=2000) == 19  # 330/18 → 19
    assert dm(deviceClass="", poles=2) == 2
    assert enclosure.recommended_ip().code == "IP41"


def test_enclosure_ventilation_and_sheet() -> None:
    V = enclosure.Ventilation
    assert enclosure.ventilation_for(49.9) is V.natural
    assert enclosure.ventilation_for(50) is V.fanFilter
    assert enclosure.ventilation_for(200) is V.forced
    assert enclosure.ventilation_for(500) is V.heatExchanger
    assert V.fanFilter.label == "fan-filter" and V.heatExchanger.label == "heat-exchanger"
    assert [enclosure.sheet_thickness_mm(x) for x in (600, 1000, 1600, 2000)] == [1.2, 1.5, 2.0, 2.5]
    assert enclosure.copper_resistivity_ohm_m == pytest.approx(2.058e-8, rel=1e-3)


def test_enclosure_estimate_geometry() -> None:
    circuits = [_circuit(f"c{i}", rcd=True) for i in range(10)] + [_circuit("t", three_phase=True)]
    panel = _panel(circuits, spare=4)
    # incomer MCCB 63 A → 5; 10 × (1 + 2 RCD) = 30; 1 × 3; +4 spare
    assert enclosure.estimate_panel_modules(panel) == 5 + 30 + 3 + 4
    res = enclosure.estimate_enclosure(panel, heat=Power(120))
    assert res.modules == 42 and res.rows == 2
    assert res.width_mm == 750  # (24*18 + 300) = 732 → 750
    assert res.height_mm == 500  # 2*150 + 200
    assert res.depth_mm == 200 and res.sheet_mm == 1.5 and res.ip == "IP41"
    assert res.ventilation is enclosure.Ventilation.fanFilter
    area = 2 * 0.75 * 0.2 + 0.75 * 0.5 + 2 * 0.5 * 0.2
    assert res.temp_rise_k == round(120 / (5.5 * area), 1)
    assert res.within_temp_limit is True
    assert enclosure.estimate_enclosure(panel, hasFloorGear=True).depth_mm == 400
    hot = enclosure.estimate_enclosure(panel, heat=Power(5000))
    assert hot.within_temp_limit is False
    assert len(res.verify_items) == 4


def test_enclosure_switchgear_loss_scales_with_load() -> None:
    light = _panel([_circuit("c1", ib=2, in_a=16)], demand_a=5)
    heavy = _panel([_circuit("c1", ib=16, in_a=16)], demand_a=63)
    assert enclosure.switchgear_loss_w(heavy) > enclosure.switchgear_loss_w(light) > 0
    # outgoing-only term: (16/16)^2 * 3 W/pole * 1 pole, plus incomer + busbar
    w = enclosure.switchgear_loss_w(_panel([_circuit("c1", ib=16, in_a=16)], demand_a=0, bus_csa=0))
    assert w == pytest.approx(3.0)


# ── load_list (MEP → electrical) ─────────────────────────────────────────────


def test_load_list_source_taxonomy() -> None:
    S = load_list.MepLoadSource
    assert S.waterHeater.index == 11  # appended last so stored indices never shift
    assert S.supplyPump.circuit_load_kind is LoadKind.pump
    assert S.exhaustFan.circuit_load_kind is LoadKind.motor
    assert S.hvacUnit.circuit_load_kind is LoadKind.hvac
    assert S.waterHeater.circuit_load_kind is LoadKind.heating
    assert S.firePump.is_life_safety and not S.boosterPump.is_life_safety
    assert S.supplyFan.is_pump is False and S.sumpPump.is_pump is True
    assert S.transferPump.label == "Transfer pump" and S.transferPump.label_id == "Pompa transfer"
    assert S.hotWaterRecircPump.label_for(indonesian=True) == "Pompa sirkulasi air panas"
    assert S.generic.labelFor(indonesian=False) == "Equipment"


def test_load_list_fla_and_terminal_voltage() -> None:
    e = load_list.MepEquipmentLoad(
        id="p1", name="Pump 1", source=load_list.MepLoadSource.boosterPump,
        mechanical_power=Power(7500),
    )
    assert e.three_phase and e.phases == 3
    assert e.input_power.watts == pytest.approx(7500 / 0.9)
    fla = load_list.equipment_full_load_current(e, voltage=Voltage(400))
    assert fla.amperes == pytest.approx(7500 / 0.9 / (math.sqrt(3) * 400 * 0.85))
    assert load_list.equipment_circuit_id(e) == "mep-p1"

    one = load_list.MepEquipmentLoad(
        id="f1", name="Fan", source=load_list.MepLoadSource.exhaustFan,
        mechanical_power=Power(750), phases=1,
    )
    assert load_list.equipment_terminal_voltage(one, panel_voltage=Voltage(400)).volts == 231
    assert load_list.equipmentTerminalVoltage(
        one, panelVoltage=Voltage(400), panelSystem=ElectricalSystem.singlePhase
    ).volts == 400
    assert load_list.equipment_terminal_voltage(one, panel_voltage=Voltage(230)).volts == 230
    assert load_list.equipment_terminal_voltage(e, panel_voltage=Voltage(400)).volts == 400


def test_load_list_nameplate_input_and_circuits() -> None:
    assert load_list.MepEquipmentLoad.nameplate_input(Power(100), Power(900), 0.9).watts == 1000
    assert load_list.MepEquipmentLoad.nameplate_input(Power(5000), Power(900), 0.9).watts == 5000
    assert load_list.MepEquipmentLoad.nameplate_input(Power(100), Power(900), 0).watts == 100

    fire = load_list.MepEquipmentLoad(
        id="fp", name="Fire pump", source=load_list.MepLoadSource.firePump,
        mechanical_power=Power(15000), demand_factor=0.0,
    )
    heater = load_list.MepEquipmentLoad(
        id="wh", name="WH", source=load_list.MepLoadSource.waterHeater,
        mechanical_power=Power(2000), phases=1, cos_phi=1.0,
    )
    circuits = load_list.build_equipment_circuits(
        [fire, heater], panel_voltage=Voltage(400), length_m=25, demand_factor=0.8
    )
    assert [c.id for c in circuits] == ["mep-fp", "mep-wh"]
    c0, c1 = circuits
    assert c0.load_kind is LoadKind.pump and c0.role is CircuitRole.branch
    assert c0.life_safety is True and c0.cable_type == "FRC"
    assert c0.motor_kw == pytest.approx(15.0)
    assert c0.demand_factor == 0.0  # equipment's own factor wins
    assert c0.source_equipment_id == "fp" and c0.length.meters == 25
    assert c0.fla_override_a is not None and c0.fla_override_a.amperes > 0
    assert c1.load_kind is LoadKind.heating and c1.motor_kw is None
    assert c1.demand_factor == 0.8 and c1.life_safety is False and c1.cable_type is None
    assert c1.fla_override_a.amperes == pytest.approx(2000 / 0.9 / (231 * 1.0))


# ── control (motor FLC / contactor / VFD) ────────────────────────────────────


def test_control_motor_flc_and_selection() -> None:
    flc = motor_flc(7.5)
    assert 13 < flc.amperes < 17
    assert motor_flc(15).amperes > flc.amperes
    assert motor_flc_1ph(1.5).amperes > 0
    ct = select_contactor(flc)
    ct_sd = select_contactor(flc, star_delta=True)
    assert type(ct) is type(ct_sd)
    v = select_vfd(flc)
    assert v.output_a.amperes >= flc.amperes
    assert v.rated_kw >= 7.5
    assert select_vfd(flc, constant_torque=True).rated_kw >= v.rated_kw
    assert StarterType.vfd.index == 4 and StarterType.pump.index == 6


# ── earthing ─────────────────────────────────────────────────────────────────


def test_earthing_systems_and_rcd_types() -> None:
    assert EarthingSystem.tnCs.label == "TN-C-S (PME)" and EarthingSystem.tt.label == "TT"
    assert earthing.default_earthing_system is EarthingSystem.tnCs
    assert EarthingSystem.tt.index == 2
    assert [rcd_type_rank(t) for t in (RcdType.ac, RcdType.a, RcdType.f, RcdType.b)] == [0, 1, 2, 3]
    ev = recommended_rcd_type(LoadKind.evCharger)
    assert ev.type is RcdType.b
    t, why = ev  # record is iterable like a Dart record
    assert t is RcdType.b and "Type B" in why
    assert recommended_rcd_type(LoadKind.general).type is RcdType.a
    assert recommended_rcd_type(LoadKind.motor, has_vfd=True).type is RcdType.b
    assert recommended_rcd_type(loadKind=LoadKind.lighting).type is RcdType.a


def test_earthing_grounding_and_system() -> None:
    g = size_grounding(PROFILE, phase_csa_mm2=2.5, three_phase=False, cable_type="NYM")
    assert g.pe_csa_mm2 == 2.5 and g.cores == 3
    g3 = size_grounding(PROFILE, phase_csa_mm2=50, three_phase=True)
    assert g3.cores == 5 and g3.pe_csa_mm2 == 25 and g3.neutral_csa_mm2 == 50
    tn = compute_earthing(PROFILE, system=EarthingSystem.tnCs, supply_pe_mm2=35)
    tt = compute_earthing(PROFILE, system=EarthingSystem.tt, supply_pe_mm2=35)
    assert tn.requires_rcd is False and tt.requires_rcd is True
    assert earthing.tt_final_rcd_ma(LoadKind.general, design_current=Current(10)) in (30, 100, 300)
