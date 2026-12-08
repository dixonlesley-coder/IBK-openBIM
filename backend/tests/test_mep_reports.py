"""Comprehensive tests for mep_engine.report:

- Package exports in mep_engine.report.__init__ and mep_api._call_flex compatibility
- Unified Markdown calculation reports (en, id, bilingual, // VERIFY honesty section, Design Issues register + IssueAck)
- Standalone electrical calculation reports (en, id, bilingual)
- Offline PDF rendering via render_calc_report_pdf (%PDF- header, multi-page output on reference buildings)
- Mechanical riser schematic layout across cleanWater / wasteVent / rainwater / fire / hvac / all
- Electrical panel tree & SLD layout on house, office, tower (plus empty model)
- Core riser_tags and number_format helpers
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import mep_api
import mep_engine.report as report_pkg
from mep_engine.document import IssueAck, ProjectDocument
from mep_engine.network import EdgeKind, Network, NodeComponent, ServiceType
from mep_engine.report import (
    ElectricalCalcReportData,
    ReportLocale,
    ReportStrings,
    RiserSystem,
    RptStringKey,
    build_calc_report,
    build_calc_report_blocks,
    build_electrical_calc_report,
    build_electrical_sld_layout,
    build_riser_layout,
    collect_verify_items,
    design_issues_blocks,
    element_tags,
    equipment_node_tags,
    ffl_label,
    floor_fan_outs,
    floor_locator_token,
    floor_name_level_code,
    format_pump_head,
    format_tank_capacity,
    generate_calc_report,
    normalize_riser_system,
    render_calc_report_pdf,
    render_rpt_markdown,
    riser_column_respace,
    riser_respace_at,
    riser_service_code,
    riser_system_network,
    riser_systems_present,
    riser_tags,
    signed_elevation_text,
    unverified_standards_blocks,
)
from mep_engine.standards import Revision

FIXTURES = Path(__file__).parent / "fixtures" / "isystem_oracles"
REF_BUILDINGS = ("house", "office", "tower")


def _load_fixture(name: str) -> tuple[dict, dict]:
    mechx = json.loads((FIXTURES / f"{name}.mechx.json").read_text())
    oracle = json.loads((FIXTURES / f"{name}.oracle.json").read_text())
    return mechx, oracle


# ── Package exports & mep_api wiring ─────────────────────────────────────────


def test_package_exports_and_mep_api_call_flex():
    required = [
        "build_calc_report",
        "generate_calc_report",
        "build_calc_report_blocks",
        "build_electrical_calc_report",
        "render_calc_report_pdf",
        "build_riser_layout",
        "build_electrical_sld_layout",
        "riser_tags",
        "element_tags",
        "equipment_node_tags",
        "riser_service_code",
        "ffl_label",
        "floor_locator_token",
    ]
    for name in required:
        assert hasattr(report_pkg, name), f"mep_engine.report missing export {name}"

    doc, oracle = _load_fixture("house")
    for lang in ("en", "id", "bilingual"):
        md = mep_api._call_flex(
            report_pkg.generate_calc_report,
            doc,
            oracle,
            lang=lang,
            language=lang,
            locale=lang,
        )
        assert isinstance(md, str) and len(md) > 1000
    pdf = mep_api._call_flex(
        report_pkg.render_calc_report_pdf,
        md,
        title="House — MEP calculation report",
    )
    assert isinstance(pdf, (bytes, bytearray)) and bytes(pdf).startswith(b"%PDF-")

    rl = mep_api._call_flex(report_pkg.build_riser_layout, doc, oracle, system="cleanWater")
    assert rl["active_system"] == "cleanWater"
    sld = mep_api._call_flex(report_pkg.build_electrical_sld_layout, doc, oracle)
    assert len(sld["panels"]) == len(doc["electrical"]["panels"])


# ── Unified Markdown Calculation Reports ─────────────────────────────────────


@pytest.mark.parametrize("building", REF_BUILDINGS)
@pytest.mark.parametrize("lang", ["en", "id", "bilingual"])
def test_calc_report_markdown_languages_and_sections(building: str, lang: str):
    doc_dict, oracle = _load_fixture(building)
    md = build_calc_report(doc_dict, oracle, lang=lang, date="2026-12-08")
    assert md.startswith("# ")
    assert "2026-12-08" in md

    if lang == "en":
        assert "# MEP Building-Services Report" in md
        assert "# Mechanical & plumbing" in md
        assert "# Electrical" in md
        assert "# Provenance & review" in md
        assert "## Design basis" in md
        assert "## Unverified Standards (// VERIFY)" in md
        assert "## Design Issues & Acknowledgements (IssueAck)" in md
    elif lang == "id":
        assert "# Laporan Layanan Bangunan MEP" in md
        assert "# Mekanikal & plambing" in md
        assert "# Elektrikal" in md
        assert "# Asal-usul & tinjauan" in md
        assert "## Dasar Perancangan" in md
        assert "## Standar Belum Terverifikasi (// VERIFY)" in md
        assert "## Masalah Desain & Persetujuan (IssueAck)" in md
    else:
        assert "Laporan Layanan Bangunan MEP" in md
        assert "MEP Building-Services Report" in md
        assert "## Dasar Perancangan / Design basis" in md
        assert "// VERIFY" in md
        assert "IssueAck" in md

    # Fire & HVAC sections appear for office & tower, not house
    if building in ("office", "tower"):
        assert ("Fire protection" in md) or ("Proteksi kebakaran" in md)
        assert "HVAC" in md or "Tata udara" in md
    if building == "tower":
        # Tower has genset + MV transformer
        assert "20 kV" in md or "Genset" in md or "Generator" in md


def test_unverified_standards_verify_honesty_section():
    items = collect_verify_items()
    assert len(items) > 0, "Expected non-empty // VERIFY items across SNI/PUIL profiles"
    for label, sv in items:
        assert label
        assert sv.is_unverified
        assert sv.citation

    for locale in (ReportLocale.en, ReportLocale.id, ReportLocale.bilingual):
        s = ReportStrings(locale)
        md = render_rpt_markdown(unverified_standards_blocks(s))
        assert "// VERIFY —" in md
        assert "SniProfile" in md or "PuilProfile" in md


def test_design_issues_register_with_open_verify_and_acknowledged_issues():
    doc_dict, oracle = _load_fixture("house")
    doc = ProjectDocument.from_json(doc_dict)
    issues = list(oracle["design_issues"])
    assert len(issues) >= 2

    first_key = issues[0]["key"]
    acks = [
        IssueAck(
            key=first_key,
            author="Ir. Budi",
            date="2026-12-08",
            note="PRV installed on ground manifold",
        ),
        IssueAck(
            key="stale-issue s_L1|N99|||",
            author="Ir. Sari",
            date="2026-12-07",
            note="Resolved in rev B",
        ),
    ]
    synthetic_verify = {
        "key": "verify-check s_L1||||",
        "kind": "verify-check",
        "severity": "error",
        "title": "Confirm booster suction NPSH",
        "message": "Check suction head against pump curve.",
        "is_verify": True,
        "sheet_id": "s_L1",
    }
    combined_issues = [synthetic_verify, *issues]

    md = build_calc_report(
        doc,
        oracle,
        lang="en",
        date="2026-12-08",
        design_issues=combined_issues,
        acknowledged_issues=acks,
        revisions=[Revision(date="2026-12-08", description="Issued for review")],
    )
    assert "## Revision history" in md
    assert "Issued for review" in md
    assert "// VERIFY `verify-check`" in md
    assert "Ir. Budi 2026-12-08" in md
    assert "PRV installed on ground manifold" in md
    # Stale ack stays in the audit trail as Acknowledged
    assert "stale-issue" in md
    assert "Ir. Sari 2026-12-07" in md

    # Empty issues & empty acks renders clean empty message
    empty_md = render_rpt_markdown(design_issues_blocks(ReportStrings.en(), [], []))
    assert ReportStrings.en()(RptStringKey.issuesNone) in empty_md


# ── Standalone Electrical Calculation Report ─────────────────────────────────


@pytest.mark.parametrize("building", REF_BUILDINGS)
@pytest.mark.parametrize("lang", ["en", "id", "bilingual"])
def test_electrical_calc_report_modes(building: str, lang: str):
    doc_dict, oracle = _load_fixture(building)
    md = build_electrical_calc_report(doc_dict, oracle, lang=lang, date="2026-12-08")
    assert md.startswith("# ")
    assert "PUIL" in md
    for panel in doc_dict["electrical"]["panels"]:
        assert panel["name"] in md

    if lang == "en":
        data = ElectricalCalcReportData(
            project_name=f"{building.title()} Electrical",
            date="2026-12-08",
            standards_name="PUIL 2011",
            standards_revision="SNI 0225:2011",
            project=doc_dict["electrical"],
            solved_dict=oracle["electrical"],
            revisions=[Revision(date="2026-12-08", description="Initial issue")],
        )
        md_typed = build_electrical_calc_report(data, ReportStrings.en())
        assert f"# Electrical calculation report — {building.title()} Electrical" in md_typed
        assert "Initial issue" in md_typed


# ── PDF Renderer ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("building", REF_BUILDINGS)
def test_render_calc_report_pdf_bytes_valid(building: str):
    doc_dict, oracle = _load_fixture(building)
    md = build_calc_report(doc_dict, oracle, lang="bilingual", date="2026-12-08")
    pdf = render_calc_report_pdf(md, title=f"{building.title()} — MEP Report")
    assert isinstance(pdf, bytes)
    assert pdf.startswith(b"%PDF-")
    assert b"%%EOF" in pdf[-128:]
    # Reference reports are multi-page substantial PDFs
    assert len(pdf) > 20_000


def test_render_calc_report_pdf_empty_markdown_fallback():
    pdf = render_calc_report_pdf("", title="Empty Fallback Report")
    assert pdf.startswith(b"%PDF-")
    assert len(pdf) > 500


# ── Riser Layout across Systems & Reference Buildings ────────────────────────


ALL_RISER_SYSTEMS = ("cleanWater", "wasteVent", "rainwater", "fire", "hvac", "all")


@pytest.mark.parametrize("building", REF_BUILDINGS)
@pytest.mark.parametrize("system", ALL_RISER_SYSTEMS)
def test_build_riser_layout_all_systems_and_buildings(building: str, system: str):
    doc_dict, oracle = _load_fixture(building)
    layout = build_riser_layout(doc_dict, oracle, system=system)

    assert layout["active_system"] == system
    assert isinstance(layout["systems_available"], list)
    assert {"cleanWater", "wasteVent", "rainwater"}.issubset(set(layout["systems_available"]))
    if building in ("office", "tower"):
        assert {"fire", "hvac"}.issubset(set(layout["systems_available"]))

    floors = layout["floors"]
    assert len(floors) == len(doc_dict["project"]["floors"])
    # Higher floor index sits higher visually (smaller y_norm)
    for i in range(len(floors) - 1):
        assert floors[i]["index"] < floors[i + 1]["index"]
        assert floors[i]["y_norm"] > floors[i + 1]["y_norm"]
        assert floors[i]["ffl_label"].startswith("FFL ")

    for node in layout["nodes"]:
        assert 0.0 <= node["x_norm"] <= 1.0
        assert 0.0 <= node["y_norm"] <= 1.0

    for col in layout["columns"]:
        assert 0.0 <= col["x_norm"] <= 1.0
        assert col["bottom_floor_index"] <= col["top_floor_index"]
        assert len(col["edges"]) >= 1
        for edge in col["edges"]:
            assert edge["kind"] == "riser"
            assert edge["tag"] == col["riser_id"]
            assert edge["length_m"] >= 0.0

    for branch in layout["branches"]:
        assert branch["kind"] == "run"
        assert 0.0 <= branch["lane_y_norm"] <= 1.0
        assert branch["length_m"] >= 0.0

    # Filtering invariants per system
    if system in layout["systems_available"]:
        expected_services = {s.value for s in RiserSystem(system).services}
        actual_services = {b["service"] for b in layout["branches"]} | {
            e["service"] for c in layout["columns"] for e in c["edges"]
        }
        assert actual_services
        assert actual_services.issubset(expected_services)
    elif system != "all":
        assert layout["columns"] == []
        assert layout["branches"] == []
        assert layout["nodes"] == []

    # Stack advisories structure
    adv = layout["stack_advisories"]
    assert set(adv.keys()) == {"cleanout_ids", "lacking_cleanout_ids", "vent_soil_tee_ids", "vtr_ids"}


def test_normalize_riser_system_aliases_and_error():
    assert normalize_riser_system(None) == "all"
    assert normalize_riser_system("cw") == "cleanWater"
    assert normalize_riser_system("dwv") == "wasteVent"
    assert normalize_riser_system("rw") == "rainwater"
    assert normalize_riser_system("fp") == "fire"
    assert normalize_riser_system("air") == "hvac"
    assert normalize_riser_system(RiserSystem.cleanWater) == "cleanWater"
    with pytest.raises(ValueError):
        normalize_riser_system("steam")


# ── Electrical SLD Layout ────────────────────────────────────────────────────


@pytest.mark.parametrize("building", REF_BUILDINGS)
def test_build_electrical_sld_layout_reference_buildings(building: str):
    doc_dict, oracle = _load_fixture(building)
    sld = build_electrical_sld_layout(doc_dict, oracle)

    assert set(sld.keys()) == {"sources", "panels", "edges", "summary"}
    sources = sld["sources"]
    assert sources["utility"] is not None
    assert sources["utility"]["origin_fault_ka"] is not None

    if building == "tower":
        assert sources["utility"]["level"] == "mv"
        assert sources["transformer"] is not None
        assert sources["genset"] is not None
        assert sources["transfer_switch"] is not None
    else:
        assert sources["utility"]["level"] == "lv"
        assert sources["transformer"] is None

    panels = sld["panels"]
    assert len(panels) == len(doc_dict["electrical"]["panels"])
    assert any(p["service_entrance"] for p in panels)
    for p in panels:
        assert 0.0 <= p["x_norm"] <= 1.0
        assert 0.0 <= p["y_norm"] <= 1.0
        assert p["incomer_a"] > 0
        assert len(p["circuits"]) >= 1
        for c in p["circuits"]:
            assert c["breaker_a"] >= 0
            assert c["cable_mm2"] >= 0

    summary = sld["summary"]
    assert summary["panel_count"] == len(panels)
    assert summary["circuit_count"] == sum(len(p["circuits"]) for p in panels)
    assert summary["demand_kva"] > 0
    feeder_edges = [e for e in sld["edges"] if e["kind"] == "feeder"]
    assert len(feeder_edges) == summary["feeder_count"]


def test_build_electrical_sld_layout_empty_project():
    sld = build_electrical_sld_layout({"electrical": {"panels": []}}, {})
    assert sld["panels"] == []
    assert sld["edges"] == []
    assert sld["summary"]["panel_count"] == 0
    assert sld["sources"]["utility"] is None


# ── riser_tags & number_format Helpers ───────────────────────────────────────


def test_riser_tags_and_formatting_helpers():
    doc_dict, _ = _load_fixture("office")
    doc = ProjectDocument.from_json(doc_dict)
    net: Network = doc.network

    rtags = riser_tags(net)
    riser_edges = [e for e in net.edges if e.kind == EdgeKind.riser]
    assert len(rtags) == len(riser_edges)
    assert any(tag.startswith("CW-R") for tag in rtags.values())
    assert any(tag.startswith("D-R") for tag in rtags.values())

    etags = element_tags(net, building=doc.building)
    assert len(etags) == len(net.edges)

    eq_tags = equipment_node_tags(net)
    assert eq_tags, "Expected equipment tags on office network"
    assert all("-" in t for t in eq_tags.values())

    present = riser_systems_present(net)
    assert {r.value for r in present} == {"cleanWater", "wasteVent", "rainwater", "fire", "hvac"}

    cw_net = riser_system_network(net, RiserSystem.cleanWater.services)
    assert all(e.service in (ServiceType.coldWater, ServiceType.hotWater) for e in cw_net.edges)

    fan_outs = floor_fan_outs(net)
    assert len(fan_outs) >= 1

    bp = riser_column_respace([10.0, 12.0, 14.0], lo=0.0, hi=200.0, min_pitch=30.0)
    assert len(bp) == 3
    assert bp[1][1] - bp[0][1] >= 29.9
    assert riser_respace_at(bp, 12.0) == pytest.approx(bp[1][1])

    assert riser_service_code(ServiceType.coldWater) == "CW"
    assert riser_service_code(ServiceType.fireSprinkler) == "SP"
    assert ffl_label(3.5) == "FFL +3.50"
    assert signed_elevation_text(-3.2) == "-3.20"
    assert floor_name_level_code("Lantai 2") == "L2"
    assert floor_name_level_code("Ground") == "GF"
    assert floor_locator_token(0, doc.building) in ("GF", "L1")
    assert format_tank_capacity(500) == "500 L"
    assert format_tank_capacity(2500) == "2.5 m3"
    assert format_pump_head(0.75) == "0.75"
    assert format_pump_head(18.5) == "18.5"
