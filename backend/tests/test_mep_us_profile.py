"""Tests for Milestone 6B — Pluggable US / International (IPC / ASHRAE 62.1 / NEC) Standards Profile.

Covers:
  - Standards exports & `get_standards_bundle("sni_puil")` vs `get_standards_bundle("us_ipc_nec")`
  - StandardValue provenance, physical limits, and honest `verify_checklist` across IPC/ASHRAE/NEC
  - `DesignSettings` / `ProjectDocument` JSON round-trip (omits `standardsProfile` when `"sni_puil"`,
    persists `"us_ipc_nec"` when selected)
  - Full `solve_project` on reference buildings (`office`, `tower`, `house`) under `"us_ipc_nec"`
    applying IPC 551.6 kPa static / 103.4-137.9 kPa residual / 2.44 m/s velocity limits,
    ASHRAE 62.1 room ACH & cooling density, NEC 3% branch / 5% total voltage drop,
    and surfacing US citations in `verify_checklist`, `design_issues`, and `calc_report`.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mep_engine.document.mechx_import import decode_mechx, encode_mechx
from mep_engine.document.schema import DesignSettings, ProjectDocument
from mep_engine.electrical.sizing import voltage_drop
from mep_engine.geometry.building import Floor
from mep_engine.network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
)
from mep_engine.orchestrator import solve_project
from mep_engine.report import (
    build_electrical_calc_report,
    collect_verify_items,
    generate_calc_report,
    render_calc_report_pdf,
)
from mep_engine.standards import (
    STANDARDS_PROFILES,
    Ashrae62VentilationProfile,
    CableInstallMethod,
    ConductorInsulation,
    ConductorMaterial,
    ElectricalStandardsProfile,
    FlushSystem,
    IpcWaterDrainageProfile,
    NecElectricalProfile,
    Occupancy,
    PipeMaterial,
    PlumbingFixture,
    PuilProfile,
    RoomType,
    SniProfile,
    SniVentilationProfile,
    StandardsBundle,
    StandardsProfile,
    StandardValue,
    VentilationStandardsProfile,
    VerificationStatus,
    get_standards_bundle,
)
from mep_engine.units import Current, Length, Voltage

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "isystem_oracles"


def _load_ref_doc(name: str, *, standards_profile: str = "sni_puil") -> ProjectDocument:
    raw = json.loads((FIXTURES_DIR / f"{name}.mechx.json").read_text(encoding="utf-8"))
    if standards_profile != "sni_puil":
        raw.setdefault("settings", {})["standardsProfile"] = standards_profile
    return ProjectDocument.from_json(raw)


# ── 1. Bundle Registry & Exports ─────────────────────────────────────────────


def test_standards_bundle_registry_and_exports() -> None:
    assert "sni_puil" in STANDARDS_PROFILES
    assert "us_ipc_nec" in STANDARDS_PROFILES

    default_bundle = get_standards_bundle()
    sni_bundle = get_standards_bundle("sni_puil")
    assert isinstance(sni_bundle, StandardsBundle)
    assert default_bundle == sni_bundle
    assert get_standards_bundle(None) == sni_bundle
    assert isinstance(sni_bundle.plumbing, SniProfile)
    assert isinstance(sni_bundle.ventilation, SniVentilationProfile)
    assert isinstance(sni_bundle.electrical, PuilProfile)

    us_bundle = get_standards_bundle("us_ipc_nec")
    assert us_bundle.profile_id == "us_ipc_nec"
    assert us_bundle.profileId == "us_ipc_nec"
    assert isinstance(us_bundle.plumbing, IpcWaterDrainageProfile)
    assert isinstance(us_bundle.plumbing, StandardsProfile)
    assert isinstance(us_bundle.ventilation, Ashrae62VentilationProfile)
    assert isinstance(us_bundle.ventilation, VentilationStandardsProfile)
    assert isinstance(us_bundle.electrical, NecElectricalProfile)
    assert isinstance(us_bundle.electrical, ElectricalStandardsProfile)
    assert len(us_bundle.verify_checklist) > 0
    assert all(isinstance(v, StandardValue) and v.is_unverified for v in us_bundle.verify_checklist)

    with pytest.raises(ValueError, match="Unknown standards_profile"):
        get_standards_bundle("nonexistent_profile")


# ── 2. IPC / ASHRAE 62.1 / NEC StandardValues & Lookups ──────────────────────


def test_ipc_water_drainage_profile_values_and_provenance() -> None:
    ipc = IpcWaterDrainageProfile()
    sni = SniProfile()

    # Max static pressure: IPC 80 psi = 551.6 kPa vs SNI 392.3 kPa
    assert ipc.max_fixture_static_pressure.value.in_kilo_pascals == pytest.approx(551.6, abs=0.1)
    assert ipc.max_fixture_static_pressure.value.in_kilo_pascals > sni.max_fixture_static_pressure.value.in_kilo_pascals
    assert "IPC 2021" in ipc.max_fixture_static_pressure.citation
    assert ipc.mandatory_pressure_relief_threshold.value.in_kilo_pascals == pytest.approx(551.6, abs=0.1)

    # Min residual pressure: 15–20 psi = 103.4–137.9 kPa
    assert ipc.min_residual_pressure_faucet.value.in_kilo_pascals == pytest.approx(103.4, abs=0.5)
    assert ipc.min_residual_pressure_flush_valve.value.in_kilo_pascals == pytest.approx(137.9, abs=0.5)
    assert "IPC 2021" in ipc.min_residual_pressure_faucet.citation

    # Max supply velocity: 8 ft/s = 2.44 m/s (vs SNI 2.0 m/s); max drain 10 ft/s = 3.05 m/s
    assert ipc.max_supply_velocity.value.meters_per_second == pytest.approx(2.44, abs=1e-3)
    assert ipc.max_drain_velocity.value.meters_per_second == pytest.approx(3.05, abs=1e-3)

    # WSFU / DFU & Hunter demand curve
    assert ipc.fixture_unit_load(PlumbingFixture.waterClosetFlushTank, occupancy=Occupancy.private) == 2.2
    assert ipc.fixture_unit_load(PlumbingFixture.lavatory, occupancy=Occupancy.private) == 0.7
    assert ipc.drainage_fixture_unit(PlumbingFixture.waterClosetFlushTank, occupancy=Occupancy.private) == 3.0
    assert ipc.probable_flow_for_fixture_units(0.0).cubic_meters_per_second == 0.0
    q_tank_50 = ipc.probable_flow_for_fixture_units(50.0, system=FlushSystem.flushTank).cubic_meters_per_second
    q_valve_50 = ipc.probable_flow_for_fixture_units(50.0, system=FlushSystem.flushValve).cubic_meters_per_second
    assert q_valve_50 > q_tank_50 > 0.0
    assert ipc.probable_flow_for_fixture_units(3500.0).cubic_meters_per_second > ipc.probable_flow_for_fixture_units(3000.0).cubic_meters_per_second
    assert ipc.demand_curve_exceeded(3001.0) is True

    for m in PipeMaterial:
        assert ipc.hazen_williams_c(m) > 0.0
        assert ipc.absolute_roughness(m).meters > 0.0

    checklist = ipc.verify_checklist
    assert len(checklist) >= 5
    assert all(v.is_unverified and v.status == VerificationStatus.secondarySource for v in checklist)
    assert any("IPC 2021" in v.citation for v in checklist)


def test_ashrae62_ventilation_profile_values_and_provenance() -> None:
    ashrae = Ashrae62VentilationProfile()
    sni = SniVentilationProfile()

    # ASHRAE 62.1 office (4.0 ACH) differs from SNI 03-6572 (6.0 ACH)
    office_ach = ashrae.recommended_ach(RoomType.office)
    assert isinstance(office_ach, StandardValue)
    assert office_ach.value == pytest.approx(4.0, abs=1e-9)
    assert office_ach.value != sni.recommended_ach(RoomType.office).value
    assert "ASHRAE 62.1" in office_ach.citation

    for rt in RoomType:
        ach = ashrae.recommended_ach(rt)
        cool = ashrae.cooling_load_density_btu_per_hr_m2(rt)
        assert ach.value > 0.0
        assert cool.value > 0.0
        assert "ASHRAE" in cool.citation
        assert ashrae.grille_application_for(rt) is not None

    checklist = ashrae.verify_checklist
    assert len(checklist) >= 2
    assert all(v.is_unverified and v.status == VerificationStatus.secondarySource for v in checklist)
    assert any("ASHRAE 62.1" in v.citation for v in checklist)


def test_nec_electrical_profile_values_vd_and_provenance() -> None:
    nec = NecElectricalProfile()
    puil = PuilProfile()

    assert nec.nominal_frequency_hz.value == 60.0
    assert nec.nominal_line_voltage.value.volts == 480.0
    assert nec.nominal_single_phase_voltage.value.volts == 120.0
    assert nec.nominal_phase_voltage.value.volts == 277.0

    # NEC 3% branch / 5% combined total feeder+branch
    assert nec.max_voltage_drop_lighting.value == 0.03
    assert nec.max_voltage_drop_branch.value == 0.03
    assert nec.max_voltage_drop_general.value == 0.05
    assert "NFPA 70" in nec.max_voltage_drop_general.citation

    # NEC branch VD limit applies 3.0% to non-lighting branch circuits, vs PUIL 5.0%
    nec_branch_vd = voltage_drop(
        nec,
        current=Current(16.0),
        length=Length(30.0),
        csa_mm2=2.5,
        cos_phi=0.85,
        three_phase=False,
        voltage=Voltage(230.0),
        is_lighting=False,
        is_branch=True,
    )
    puil_branch_vd = voltage_drop(
        puil,
        current=Current(16.0),
        length=Length(30.0),
        csa_mm2=2.5,
        cos_phi=0.85,
        three_phase=False,
        voltage=Voltage(230.0),
        is_lighting=False,
        is_branch=True,
    )
    assert nec_branch_vd.limit_percent == 3.0
    assert puil_branch_vd.limit_percent == 5.0

    # NEC Table 310.16 ampacity & NEC Art. 250 grounding
    for csa in nec.standard_sections_mm2:
        cu_60 = nec.ampacity(csa, insulation=ConductorInsulation.pvc, material=ConductorMaterial.copper).amperes
        cu_75 = nec.ampacity(csa, insulation=ConductorInsulation.xlpe, material=ConductorMaterial.copper).amperes
        al_75 = nec.ampacity(csa, insulation=ConductorInsulation.xlpe, material=ConductorMaterial.aluminum).amperes
        assert 0.0 < al_75 < cu_75
        assert cu_60 <= cu_75

    assert nec.pe_conductor_size_mm2(10.0) == 10.0
    assert nec.pe_conductor_size_mm2(50.0) == 25.0
    assert nec.main_earthing_conductor_mm2(70.0) == 70.0
    assert nec.max_earth_resistance.value.ohms == 25.0
    assert 15.0 in nec.mcb_ratings_a and 6.0 not in nec.mcb_ratings_a

    checklist = nec.verify_checklist
    assert len(checklist) >= 5
    assert all(v.is_unverified and v.status == VerificationStatus.secondarySource for v in checklist)
    assert any("NFPA 70" in v.citation for v in checklist)


# ── 3. DesignSettings / ProjectDocument JSON Round-Trip ──────────────────────


def test_design_settings_and_document_json_round_trip() -> None:
    # Default sni_puil must omit standardsProfile completely for byte-identical .mechx
    default_settings = DesignSettings()
    assert default_settings.standards_profile == "sni_puil"
    assert default_settings.standardsProfile == "sni_puil"
    assert "standardsProfile" not in default_settings.to_json()
    assert "standards_profile" not in default_settings.to_json()

    # Reference .mechx.json round-trip keeps standardsProfile omitted
    raw_house = json.loads((FIXTURES_DIR / "house.mechx.json").read_text(encoding="utf-8"))
    doc_sni = ProjectDocument.from_json(raw_house)
    assert doc_sni.settings.standards_profile == "sni_puil"
    assert "standardsProfile" not in doc_sni.to_json()["settings"]

    # us_ipc_nec persists through JSON & encode_mechx/decode_mechx
    us_settings = DesignSettings(standards_profile="us_ipc_nec")
    us_json = us_settings.to_json()
    assert us_json["standardsProfile"] == "us_ipc_nec"
    assert DesignSettings.from_json(us_json).standards_profile == "us_ipc_nec"

    doc_us = _load_ref_doc("house", standards_profile="us_ipc_nec")
    assert doc_us.settings.standards_profile == "us_ipc_nec"
    encoded = encode_mechx(doc_us)
    decoded = decode_mechx(encoded)
    assert decoded.settings.standards_profile == "us_ipc_nec"
    assert decoded.to_json()["settings"]["standardsProfile"] == "us_ipc_nec"


# ── 4. Full Project Solve, Design Issues, and Calc Reports under us_ipc_nec ─


def test_solve_office_under_us_ipc_nec_applies_limits_and_surfaces_citations() -> None:
    doc_sni = _load_ref_doc("office", standards_profile="sni_puil")
    doc_us = _load_ref_doc("office", standards_profile="us_ipc_nec")

    res_sni = solve_project(doc_sni)
    res_us = solve_project(doc_us)

    assert res_sni.standards_profile == "sni_puil"
    assert res_us.standards_profile == "us_ipc_nec"
    assert res_us.to_dict()["standards_profile"] == "us_ipc_nec"

    # 1. IPC residual & velocity limits applied
    d_sni = res_sni.to_dict()
    d_us = res_us.to_dict()
    assert d_us["water_solve"]["sni_minimum_residual_kpa"] > d_sni["water_solve"]["sni_minimum_residual_kpa"]
    assert d_us["water_solve"]["sni_minimum_residual_kpa"] == pytest.approx(103.4, abs=0.5)

    # 2. ASHRAE 62.1 ventilation rates applied to rooms (office ACH 4.0 vs SNI 6.0)
    office_rooms = [r for r in doc_us.rooms if r.room_type == RoomType.office and r.ach_override is None]
    if office_rooms:
        rid = office_rooms[0].id
        sni_room = res_sni.room_sizing[rid]
        us_room = res_us.room_sizing[rid]
        assert sni_room is not None and us_room is not None
        assert us_room.air_changes_per_hour == pytest.approx(4.0, abs=1e-9)
        assert sni_room.air_changes_per_hour == pytest.approx(6.0, abs=1e-9)
        assert us_room.airflow.cubic_meters_per_second < sni_room.airflow.cubic_meters_per_second

    # 3. NEC 3% branch VD limit applied to non-lighting branch circuits (vs PUIL 5%)
    us_circuits = d_us["electrical"]["circuits"]
    sni_circuits = d_sni["electrical"]["circuits"]
    feeder_ids = set(d_us["electrical"]["feeders"].keys())
    branch_limits_us = {
        cid: c["voltage_drop"]["limit_percent"]
        for cid, c in us_circuits.items()
        if cid not in feeder_ids
    }
    assert branch_limits_us
    assert all(lim == 3.0 for lim in branch_limits_us.values())
    assert any(
        sni_circuits[cid]["voltage_drop"]["limit_percent"] == 5.0
        for cid in branch_limits_us
    )

    # 4. US citations surfaced in design_issues (verify: items), collect_verify_items, and calc_report
    verify_issues = [i for i in res_us.design_issues if i.is_verify]
    citations_text = "\n".join(i.kind for i in verify_issues)
    assert "IPC 2021" in citations_text
    assert "ASHRAE 62.1" in citations_text
    assert "NFPA 70" in citations_text

    us_verify_items = collect_verify_items("us_ipc_nec")
    assert any("IpcWaterDrainageProfile" in lbl for lbl, _ in us_verify_items)
    assert any("Ashrae62VentilationProfile" in lbl for lbl, _ in us_verify_items)
    assert any("NecElectricalProfile" in lbl for lbl, _ in us_verify_items)

    md = generate_calc_report(doc_us, res_us, lang="en")
    assert "IPC 2021" in md
    assert "ASHRAE 62.1" in md
    assert "NEC / NFPA 70" in md
    assert "// VERIFY" in md

    pdf = render_calc_report_pdf(md, title="Office US IPC/NEC")
    assert pdf.startswith(b"%PDF-")

    elec_md = build_electrical_calc_report(doc_us, res_us, lang="en")
    assert "NEC / NFPA 70" in elec_md
    assert "NFPA 70 (NEC 2023)" in elec_md


def test_ipc_551_6_kpa_static_limit_allows_higher_downfeed_zone_than_sni() -> None:
    """A 15-storey (~45 m, ~441 kPa static) riser exceeds SNI 392.3 kPa but passes IPC 551.6 kPa."""
    floors = [Floor(name=f"L{i + 1}", height=Length(3.2)) for i in range(15)]
    nodes = [
        NetNode(
            id="tank",
            sheet_id="s1",
            x=100.0,
            y=100.0,
            floor_index=14,
            role=NodeRole.plant,
            component=NodeComponent.roofTank,
        ),
        NetNode(
            id="riser_bot",
            sheet_id="s1",
            x=100.0,
            y=100.0,
            floor_index=0,
            role=NodeRole.main,
        ),
        NetNode(
            id="fix_g",
            sheet_id="s1",
            x=200.0,
            y=100.0,
            floor_index=0,
            role=NodeRole.fixture,
            fixture=PlumbingFixture.lavatory,
        ),
    ]
    edges = [
        NetEdge(
            id="e_riser",
            from_id="tank",
            to_id="riser_bot",
            service=ServiceType.coldWater,
            kind=EdgeKind.riser,
        ),
        NetEdge(
            id="e_branch",
            from_id="riser_bot",
            to_id="fix_g",
            service=ServiceType.coldWater,
            kind=EdgeKind.run,
        ),
    ]
    from mep_engine.document.schema import Sheet
    from mep_engine.geometry.calibration import ScaleCalibration

    doc_sni = ProjectDocument(
        project_name="Tall Static Test",
        floors=floors,
        calibrations={"s1": ScaleCalibration(0.01)},
        sheets=[Sheet(id="s1", name="L1", page_index=0)],
        network=Network(nodes=nodes, edges=edges),
        settings=DesignSettings(standards_profile="sni_puil"),
    )
    doc_ipc = ProjectDocument(
        project_name="Tall Static Test",
        floors=floors,
        calibrations={"s1": ScaleCalibration(0.01)},
        sheets=[Sheet(id="s1", name="L1", page_index=0)],
        network=Network(nodes=nodes, edges=edges),
        settings=DesignSettings(standards_profile="us_ipc_nec"),
    )

    res_sni = solve_project(doc_sni)
    res_ipc = solve_project(doc_ipc)

    # Static at ground fixture is ~440 kPa: over SNI 392.3 kPa, within IPC 551.6 kPa!
    assert len(res_sni.downfeed_over_pressure) > 0
    assert len(res_ipc.downfeed_over_pressure) == 0
    assert any(i.kind.startswith("downfeed-over-pressure:") for i in res_sni.design_issues)
    assert not any(i.kind.startswith("downfeed-over-pressure:") for i in res_ipc.design_issues)
