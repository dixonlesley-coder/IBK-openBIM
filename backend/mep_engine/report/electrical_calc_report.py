"""Electrical calculation-report generator (PUIL 2011 / SNI 0225).

Ported from packages/mechx_engine/lib/report/electrical_calc_report.dart,
supporting both typed ElectricalCalcReportData structs and direct generation
from (ProjectDocument, MepSolveResult | dict) in English ('en'), Bahasa
Indonesia ('id'), and Bilingual ('bilingual') modes.
"""
from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any

from ..sizing._types import (
    DartStrEnum,
    dual_dataclass,
    dual_kwargs,
    export_camel_aliases,
)
from ..standards.puil import PuilProfile
from ..standards.sni import Revision, StandardValue, VerificationStatus
from .number_format import dart_fixed, dart_round
from .report_blocks import (
    RptBlock,
    RptHeading,
    RptKeyValue,
    RptMarkdown,
    RptParagraph,
    RptTable,
    md_table_cell,
    render_rpt_markdown,
)
from .report_strings import (
    ReportLocale,
    ReportStrings,
    RptStringKey,
    interlock_kind_label,
    load_kind_label,
    power_node_kind_label,
    power_one_line_label_text,
    power_one_line_sub_text,
)
from .sld_layout import extract_solved_electrical_dict


class FaultLevelBasis(DartStrEnum):
    """Provenance of the origin prospective fault level."""

    explicit = "explicit"
    serviceEstimate = "serviceEstimate"
    defaultValue = "defaultValue"
    supplyStudyEstimate = "supplyStudyEstimate"
    generatorEstimate = "generatorEstimate"
    inverterEstimate = "inverterEstimate"


@dual_dataclass
class ElectricalCalcReportData:
    """Typed data container for standalone electrical calculation reports."""

    project_name: str
    date: str
    standards_name: str
    standards_revision: str
    project: Any = None
    result: Any = None
    solved_dict: dict[str, Any] | None = None
    power_one_line: Any = None
    verify_items: list[str] = None  # type: ignore[assignment]
    verify_checklist: list[StandardValue[Any]] = None  # type: ignore[assignment]
    origin_fault_level_a: float | None = None
    busbar_clearing_time_s: float | None = None
    fault_level_basis: FaultLevelBasis | str | None = None
    revisions: list[Revision] = None  # type: ignore[assignment]
    all_warnings: list[Any] | None = None
    standards_provenance: str | None = None
    incomer_ka_by_panel_id: dict[str, float] | None = None
    breaker_ka_by_circuit_id: dict[str, float] | None = None

    def __post_init__(self) -> None:
        if self.verify_items is None:
            object.__setattr__(self, "verify_items", [])
        if self.verify_checklist is None:
            object.__setattr__(self, "verify_checklist", [])
        if self.revisions is None:
            object.__setattr__(self, "revisions", [])


def _n(v: float) -> str:
    if not math.isfinite(v):
        return "-"
    iv = dart_round(v)
    return str(iv) if abs(v - float(iv)) < 1e-9 else dart_fixed(v, 1)


def _a(amperes: float) -> str:
    return f"{dart_fixed(amperes, 1)} A"


def _rating(amperes: float) -> str:
    return f"{_n(amperes)} A"


def _pct(v: float) -> str:
    return dart_fixed(v, 1)


def _plan_length_label(meters: float) -> str:
    r = dart_round(meters * 10.0) / 10.0
    return f"{dart_fixed(r, 1)} m"


@dual_kwargs
def vdrop_pct_for_verdict(v: float, *, limit: float, over: bool) -> str:
    """Format voltage-drop percentage rounded upward when over limit."""
    if not over:
        return _pct(v)
    up1 = math.ceil(v * 10.0 - 1e-9) / 10.0
    if up1 > limit + 1e-9:
        return dart_fixed(up1, 1)
    up2 = math.ceil(v * 100.0 - 1e-9) / 100.0
    return dart_fixed(up2, 2)


def _ka_token(ka: float | None, bus_fault_ka: float | None) -> str:
    if ka is None or not math.isfinite(ka) or ka <= 0:
        return ""
    short = bus_fault_ka is not None and ka + 1e-9 < bus_fault_ka
    tail = f" (< {_n(bus_fault_ka)} kA)" if (short and bus_fault_ka is not None) else ""
    return f" {_n(ka)} kA{tail}"


def _status_tag(st: VerificationStatus, s: ReportStrings) -> str:
    if st == VerificationStatus.sniVerbatim:
        return ""
    if st == VerificationStatus.secondarySource:
        return s(RptStringKey.statusSecondary)
    return s(RptStringKey.statusNotSni)


def _system_label(sys_raw: Any, strings: ReportStrings) -> str:
    val = str(getattr(sys_raw, "value", sys_raw))
    return (
        strings(RptStringKey.sysThreePhase)
        if val in ("threePhase", "three_phase", "3ph", "3")
        else strings(RptStringKey.sysSinglePhase)
    )


def _phase_cell(phase_raw: Any, strings: ReportStrings) -> str:
    val = str(getattr(phase_raw, "value", phase_raw))
    if val in ("threePhase", "three_phase", "3ph"):
        return strings(RptStringKey.phaseCell3ph)
    if val in ("l1", "L1"):
        return "L1"
    if val in ("l2", "L2"):
        return "L2"
    if val in ("l3", "L3"):
        return "L3"
    return val.upper()


def _earthing_label(sys_code: str) -> str:
    mapping = {
        "tnCs": "TN-C-S",
        "tn_cs": "TN-C-S",
        "tnS": "TN-S",
        "tn_s": "TN-S",
        "tt": "TT",
        "it": "IT",
    }
    return mapping.get(sys_code, sys_code.upper())


def _severity_tag(sev_raw: Any, strings: ReportStrings) -> str:
    s = str(getattr(sev_raw, "value", sev_raw)).lower()
    if s == "error":
        return strings(RptStringKey.sevError)
    if s in ("warn", "warning"):
        return strings(RptStringKey.sevWarn)
    return strings(RptStringKey.sevInfo)


def _fault_basis_tail(basis_raw: Any, strings: ReportStrings) -> str:
    if basis_raw is None:
        return ""
    b = str(getattr(basis_raw, "value", basis_raw))
    if b == "explicit":
        return strings(RptStringKey.edbFaultBasisExplicit)
    if b == "serviceEstimate":
        return strings(RptStringKey.edbFaultBasisEstimate)
    if b == "defaultValue":
        return strings(RptStringKey.edbFaultBasisDefault)
    if b == "supplyStudyEstimate":
        return strings(RptStringKey.edbFaultBasisSupplyStudy)
    if b == "generatorEstimate":
        return strings.format(RptStringKey.edbFaultBasisGenerator, {"xd": "0.12"})
    if b == "inverterEstimate":
        return strings.format(RptStringKey.edbFaultBasisInverter, {"m": "1.2"})
    return ""


def _tbl_fault_ads_header(strings: ReportStrings) -> str:
    if strings.locale == ReportLocale.en:
        return "Fault / ADS"
    if strings.locale == ReportLocale.id:
        return "Gangguan / ADS"
    return "Gangguan / ADS / Fault / ADS"


def electrical_revision_history_blocks(
    revisions: list[Revision],
    strings: ReportStrings | None = None,
) -> list[RptBlock]:
    """Build Revision-history blocks for an electrical report."""
    if not revisions:
        return []
    s = strings if strings is not None else ReportStrings.en()
    return [
        RptHeading(2, s(RptStringKey.headingRevisionHistory)),
        RptTable(
            [s(RptStringKey.tblDate), s(RptStringKey.tblDescription)],
            [[md_table_cell(r.date), md_table_cell(r.description)] for r in revisions],
            md_separator="| --- | --- |",
        ),
    ]


def build_electrical_design_basis_from_dicts(
    raw_proj: Mapping[str, Any],
    solved: Mapping[str, Any],
    strings: ReportStrings,
) -> RptKeyValue:
    """Build the electrical Design Basis RptKeyValue register from normalized dicts."""
    supply_study = solved.get("supply_study") if isinstance(solved.get("supply_study"), Mapping) else {}
    sys_supply = supply_study.get("system_supply") if isinstance(supply_study.get("system_supply"), Mapping) else {}
    earthing = supply_study.get("earthing") if isinstance(supply_study.get("earthing"), Mapping) else {}

    sys_name = sys_supply.get("system", "threePhase")
    volts = float(sys_supply.get("voltage_v") or 400.0)
    conn_w = float(sys_supply.get("connected_w") or 0.0)
    dem_w = float(sys_supply.get("demand_w") or 0.0)
    dem_va = float(sys_supply.get("demand_va") or 0.0)
    ups_any = any(
        isinstance(p, Mapping) and bool(p.get("upsBacked"))
        for p in (raw_proj.get("panels") or ())
    )
    ups_note = strings(RptStringKey.edbConnectedInclUps) if ups_any else ""
    earth_code = str(earthing.get("system") or raw_proj.get("earthingSystem") or "tnCs")

    rows: list[tuple[str, str]] = [
        (
            strings(RptStringKey.edbSupply),
            f"**{_system_label(sys_name, strings)}, {_n(volts)} V**",
        ),
        (
            strings(RptStringKey.edbConnectedLoad),
            strings.format(
                RptStringKey.edbConnectedLoadValue,
                {
                    "w": _n(conn_w),
                    "dw": _n(dem_w),
                    "kva": _n(dem_va / 1000.0),
                },
            )
            + ups_note,
        ),
        (
            strings(RptStringKey.edbEarthingSystem),
            f"**{_earthing_label(earth_code)}**",
        ),
    ]

    origin_fault_a = supply_study.get("origin_fault_a")
    origin_fault_ka = supply_study.get("origin_fault_ka")
    if origin_fault_ka is None and isinstance(origin_fault_a, (int, float)):
        origin_fault_ka = float(origin_fault_a) / 1000.0
    ct_s = supply_study.get("busbar_clearing_time_s")
    basis = supply_study.get("origin_fault_basis")

    if isinstance(origin_fault_ka, (int, float)) and origin_fault_ka > 0:
        ct_str = (
            strings.format(RptStringKey.edbClearingTime, {"s": dart_fixed(float(ct_s), 2)})
            if isinstance(ct_s, (int, float))
            else ""
        )
        rows.append(
            (
                strings(RptStringKey.edbOriginFault),
                strings.format(
                    RptStringKey.edbOriginFaultValue,
                    {"ka": _n(float(origin_fault_ka)), "ct": ct_str},
                )
                + _fault_basis_tail(basis, strings),
            )
        )
    elif isinstance(ct_s, (int, float)):
        rows.append(
            (
                strings(RptStringKey.edbClearingTimeKey),
                strings.format(RptStringKey.edbClearingTimeValue, {"s": dart_fixed(float(ct_s), 2)}),
            )
        )

    return RptKeyValue(rows)


def build_electrical_body_blocks_from_dicts(
    raw_proj: Mapping[str, Any],
    solved: Mapping[str, Any],
    strings: ReportStrings,
    *,
    include_design_basis: bool = True,
    include_unverified: bool = False,
    profile_id: str = "sni_puil",
) -> list[RptBlock]:
    """Build PUIL electrical supply study, panel schedules, fault/ADS/VD/selectivity, genset & MV blocks."""
    raw_panels = raw_proj.get("panels") if isinstance(raw_proj.get("panels"), list) else []
    solved_panels = solved.get("panels") if isinstance(solved.get("panels"), Mapping) else {}
    if not raw_panels and not solved_panels:
        return []

    blocks: list[RptBlock] = []
    if include_design_basis:
        blocks.append(RptHeading(2, strings(RptStringKey.headingDesignBasis)))
        blocks.append(build_electrical_design_basis_from_dicts(raw_proj, solved, strings))

    supply_study = solved.get("supply_study") if isinstance(solved.get("supply_study"), Mapping) else {}
    sys_supply = supply_study.get("system_supply") if isinstance(supply_study.get("system_supply"), Mapping) else {}
    supply_design = supply_study.get("supply_design") if isinstance(supply_study.get("supply_design"), Mapping) else {}
    earthing = supply_study.get("earthing") if isinstance(supply_study.get("earthing"), Mapping) else {}
    pf_info = supply_study.get("power_factor") if isinstance(supply_study.get("power_factor"), Mapping) else {}
    mv_prot = solved.get("mv_protection") if isinstance(solved.get("mv_protection"), Mapping) else None
    genset = solved.get("genset") if isinstance(solved.get("genset"), Mapping) else None

    # ── Supply summary & MV protection & Power factor ────────────────────────
    sys_name = sys_supply.get("system", "threePhase")
    volts = float(sys_supply.get("voltage_v") or 400.0)
    conn_w = float(sys_supply.get("connected_w") or 0.0)
    dem_w = float(sys_supply.get("demand_w") or 0.0)
    dem_va = float(sys_supply.get("demand_va") or 0.0)
    earth_code = str(earthing.get("system") or raw_proj.get("earthingSystem") or "tnCs")

    ss_rows: list[tuple[str, str]] = [
        (
            strings(RptStringKey.ssSystem),
            f"{_system_label(sys_name, strings)}, {_n(volts)} V",
        ),
        (
            strings(RptStringKey.edbConnectedLoad),
            f"{_n(conn_w)} W ({dart_fixed(conn_w / 1000.0, 2)} kW)",
        ),
        (
            strings(RptStringKey.ssDiversifiedDemand),
            f"{_n(dem_w)} W ({_n(dem_va / 1000.0)} kVA)",
        ),
    ]

    lvl = str(supply_design.get("level") or "lv").upper()
    tx_kva = supply_design.get("transformer_kva")
    rec_daya = supply_study.get("recommended_daya_va")
    if lvl == "MV" and isinstance(tx_kva, (int, float)):
        units = int(supply_design.get("units") or 1)
        uk = supply_design.get("impedance_pct")
        tx_str = f"{units}x {_n(float(tx_kva))} kVA" if units > 1 else f"{_n(float(tx_kva))} kVA"
        uk_str = f" (Uk {_n(float(uk))}%)" if isinstance(uk, (int, float)) else ""
        lbl = (
            "MV 20 kV Transformer:"
            if strings.locale == ReportLocale.en
            else ("Transformator TM 20 kV:" if strings.locale == ReportLocale.id else "Transformator TM 20 kV / MV 20 kV Transformer:")
        )
        ss_rows.append((lbl, f"**{tx_str}**{uk_str}"))
    elif isinstance(rec_daya, (int, float)) and rec_daya > 0:
        lbl = (
            "Recommended PLN tariff capacity:"
            if strings.locale == ReportLocale.en
            else ("Daya sambungan PLN rekomendasi:" if strings.locale == ReportLocale.id else "Daya PLN / Recommended PLN capacity:")
        )
        ss_rows.append((lbl, f"**{_n(float(rec_daya))} VA** ({dart_fixed(float(rec_daya) / 1000.0, 1)} kVA)"))

    if isinstance(mv_prot, Mapping) and mv_prot.get("device"):
        flc_a = mv_prot.get("flc_a")
        flc_str = f" (primary FLC {dart_fixed(float(flc_a), 1)} A)" if isinstance(flc_a, (int, float)) else ""
        ss_rows.append((strings(RptStringKey.ssMvProtection), f"**{mv_prot['device']}**{flc_str}"))

    if pf_info:
        ex_pf = pf_info.get("existing_pf")
        tgt_pf = pf_info.get("target_pf")
        bank_kvar = pf_info.get("bank_kvar")
        inst_kvar = pf_info.get("installed_kvar")
        if isinstance(ex_pf, (int, float)):
            pf_lbl = (
                "Power factor (cos phi):"
                if strings.locale == ReportLocale.en
                else ("Faktor daya (cos phi):" if strings.locale == ReportLocale.id else "Faktor daya / Power factor:")
            )
            cap_tail = ""
            if isinstance(inst_kvar, (int, float)) and inst_kvar > 0:
                cap_tail += f" · installed {_n(float(inst_kvar))} kVAR"
            if isinstance(bank_kvar, (int, float)) and bank_kvar > 0:
                cap_tail += f" · recommended APFC **{_n(float(bank_kvar))} kVAR**"
            tgt_str = f" (target {dart_fixed(float(tgt_pf), 2)})" if isinstance(tgt_pf, (int, float)) else ""
            ss_rows.append((pf_lbl, f"**{dart_fixed(float(ex_pf), 3)}**{tgt_str}{cap_tail}"))

    ss_rows.append((strings(RptStringKey.edbEarthingSystem), _earthing_label(earth_code)))
    blocks.append(RptHeading(2, strings(RptStringKey.headingSupplySummary)))
    blocks.append(RptKeyValue(ss_rows))

    # ── Earthing ─────────────────────────────────────────────────────────────
    if earthing:
        mec = earthing.get("main_earthing_conductor_mm2")
        mbc = earthing.get("main_bonding_conductor_mm2")
        ert = earthing.get("electrode_resistance_target_ohm")
        e_rows: list[tuple[str, str]] = [
            (strings(RptStringKey.ssSystem), _earthing_label(earth_code)),
        ]
        if isinstance(mec, (int, float)):
            e_rows.append((strings(RptStringKey.eMainEarthing), f"{_n(float(mec))} mm\u00b2"))
        if isinstance(mbc, (int, float)):
            e_rows.append((strings(RptStringKey.eMainBonding), f"{_n(float(mbc))} mm\u00b2"))
        if isinstance(ert, (int, float)):
            e_rows.append((strings(RptStringKey.eElectrodeTarget), f"{_n(float(ert))} \u03a9"))
        blocks.append(RptHeading(2, strings(RptStringKey.headingEarthing)))
        blocks.append(RptKeyValue(e_rows))

    # ── Power One-Line & Standby Genset ──────────────────────────────────────
    if isinstance(genset, Mapping):
        ol_rows: list[tuple[str, str]] = []
        ol_sizing = genset.get("one_line_sizing") if isinstance(genset.get("one_line_sizing"), Mapping) else {}
        unf_sizing = genset.get("unforced_sizing") if isinstance(genset.get("unforced_sizing"), Mapping) else {}
        g_start = genset.get("genset_start") if isinstance(genset.get("genset_start"), Mapping) else {}
        step_ld = genset.get("step_load") if isinstance(genset.get("step_load"), Mapping) else {}

        rating_kva = ol_sizing.get("rating_kva") or genset.get("declared_kva") or unf_sizing.get("rating_kva")
        units = int(genset.get("units") or ol_sizing.get("units") or 1)
        mode_raw = str(genset.get("mode") or "standby")
        mode_lbl = strings(RptStringKey.olGenPrime if mode_raw == "prime" else RptStringKey.olGenStandby)
        transfer_raw = str(genset.get("transfer") or "ats").upper()
        backed = genset.get("backed_panel_ids") or []

        if isinstance(rating_kva, (int, float)):
            kva_txt = f"{units} x {_n(float(rating_kva))}" if units > 1 else _n(float(rating_kva))
            ol_rows.append(
                (
                    "",
                    f"**{strings(RptStringKey.olGenerator)}**: **{kva_txt} kVA** ({mode_lbl}) "
                    f"via **{transfer_raw}** -> {', '.join(str(x) for x in backed) if backed else 'all'}",
                )
            )

        gov = ol_sizing.get("governing")
        floors = ol_sizing.get("floors_kva") if isinstance(ol_sizing.get("floors_kva"), Mapping) else None
        if gov and floors and isinstance(rating_kva, (int, float)):
            reason_key = {
                "running": RptStringKey.olGenSizingRunning,
                "motorStart": RptStringKey.olGenSizingMotorStart,
                "disconnection": RptStringKey.olGenSizingDisconnection,
            }.get(str(gov), RptStringKey.olGenSizingRunning)
            ads_val = float(floors.get("ads") or 0.0)
            ol_rows.append(
                (
                    "",
                    strings.format(
                        RptStringKey.olGenSizing,
                        {
                            "kva": f"{units} x {_n(float(rating_kva))}" if units > 1 else _n(float(rating_kva)),
                            "reason": strings(reason_key),
                            "run": _n(float(floors.get("running") or 0.0)),
                            "start": _n(float(floors.get("start") or 0.0)),
                            "ads": f", ADS {_n(ads_val)} kVA" if ads_val > 0 else "",
                        },
                    ),
                )
            )

        if g_start and g_start.get("estimated_dip_pct") is not None:
            dip = dart_fixed(float(g_start["estimated_dip_pct"]), 1)
            mot = g_start.get("limiting_motor_name") or "motor"
            skva = dart_fixed(float(g_start.get("starting_kva") or 0.0), 1)
            ok = bool(g_start.get("acceptable", True))
            verdict = strings(RptStringKey.verdictOk if ok else RptStringKey.verdictOver)
            ol_rows.append(
                (
                    "",
                    f"Transient motor-start voltage dip (X'd = 0.15): **{dip}%** on _{mot}_ ({skva} kVA start) — **{verdict}**",
                )
            )

        if step_ld and step_ld.get("step_kw") is not None:
            rated_kw = float(step_ld.get("rated_kw") or 0.0)
            allow_kw = float(step_ld.get("allowable_kw") or 0.0)
            pct = dart_round((allow_kw / rated_kw) * 100.0) if rated_kw > 0 else 50
            ol_rows.append(
                (
                    "",
                    strings.format(
                        RptStringKey.olGenStepLoad,
                        {
                            "step": dart_fixed(float(step_ld["step_kw"]), 1),
                            "allow": dart_fixed(allow_kw, 1),
                            "pct": str(pct),
                            "rated": dart_fixed(rated_kw, 1),
                            "verdict": strings(
                                RptStringKey.olGenStepLoadStaged
                                if step_ld.get("exceeded")
                                else RptStringKey.olGenStepLoadOk
                            ),
                        },
                    ),
                )
            )

        if ol_rows:
            blocks.append(RptHeading(2, strings(RptStringKey.headingPowerOneLine)))
            blocks.append(RptKeyValue(ol_rows))

    # ── Panels & Circuit Schedules ───────────────────────────────────────────
    raw_panel_by_id = {
        p["id"]: p
        for p in raw_panels
        if isinstance(p, Mapping) and isinstance(p.get("id"), str)
    }
    solved_circuits = solved.get("circuits") if isinstance(solved.get("circuits"), Mapping) else {}
    all_warnings = solved.get("warnings") if isinstance(solved.get("warnings"), list) else []

    panel_order = (
        [str(x) for x in solved["panel_order"]]
        if isinstance(solved.get("panel_order"), list) and solved["panel_order"]
        else list(raw_panel_by_id.keys())
    )

    if panel_order:
        blocks.append(RptHeading(2, strings(RptStringKey.headingPanels)))

    for pid in panel_order:
        sp = solved_panels.get(pid) if isinstance(solved_panels.get(pid), Mapping) else {}
        rp = raw_panel_by_id.get(pid, {})
        if not sp and not rp:
            continue

        p_name = str(sp.get("name") or rp.get("name") or pid)
        p_tag_raw = sp.get("tag") or rp.get("tag")
        tag_suffix = f" [{p_tag_raw}]" if p_tag_raw and str(p_tag_raw) != p_name else ""
        p_sys = sp.get("system") or rp.get("system") or "threePhase"
        p_volts = float(sp.get("voltage_v") or rp.get("voltage") or 400.0)
        ess_badge = " · ESSENTIAL" if bool(sp.get("essential", rp.get("essential", False))) else ""
        blocks.append(
            RptHeading(
                3,
                f"{p_name}{tag_suffix} — {_system_label(p_sys, strings)}, {_n(p_volts)} V{ess_badge}",
            )
        )

        inc = sp.get("incomer") if isinstance(sp.get("incomer"), Mapping) else {}
        bus = sp.get("busbar") if isinstance(sp.get("busbar"), Mapping) else {}
        npe = sp.get("neutral_pe_bars") if isinstance(sp.get("neutral_pe_bars"), Mapping) else {}
        pb = sp.get("phase_balance") if isinstance(sp.get("phase_balance"), Mapping) else {}
        bus_fault_ka = sp.get("prospective_fault_ka")
        bus_fault_f = float(bus_fault_ka) if isinstance(bus_fault_ka, (int, float)) else None

        pb_lines: list[str] = []
        if inc:
            inc_line = strings.format(
                RptStringKey.panelIncomer,
                {
                    "rating": _rating(float(inc.get("rating_a") or 0.0)),
                    "class": str(inc.get("device_class") or "MCCB").upper(),
                    "poles": int(inc.get("poles") or 3),
                },
            )
            inc_ka = inc.get("breaking_ka")
            inc_line += _ka_token(float(inc_ka) if isinstance(inc_ka, (int, float)) else None, bus_fault_f)
            if inc.get("over_range"):
                inc_line += " (OVER RANGE)"
            pb_lines.append(inc_line)

        if bus:
            w_mm = float(bus.get("width_mm") or 0.0)
            t_mm = float(bus.get("thickness_mm") or 0.0)
            csa_mm2 = float(bus.get("csa_mm2") or 0.0)
            p_bars = int(bus.get("parallel_bars") or 1)
            bar_geom = f"{_n(w_mm)}\u00d7{_n(t_mm)} mm"
            if w_mm > 0 and t_mm > 0:
                bus_geom = f"{f'{p_bars} \u00d7 ({bar_geom})' if p_bars > 1 else bar_geom} ({_n(csa_mm2)} mm\u00b2)"
            else:
                bus_geom = f"{_n(csa_mm2)} mm\u00b2"
            reason = (
                strings(RptStringKey.busbarReasonWithstand)
                if str(bus.get("sizing_reason")) == "withstand"
                else strings(RptStringKey.busbarReasonContinuous)
            )
            pb_lines.append(
                strings.format(
                    RptStringKey.panelMainBusbar,
                    {
                        "geom": bus_geom,
                        "amp": _rating(float(bus.get("ampacity_a") or 0.0)),
                        "reason": reason,
                    },
                )
            )
            if bus_fault_f is not None:
                pb_lines.append(f"  - Prospective bus fault: **{_n(bus_fault_f)} kA**")

        if npe:
            n_csa = float(npe.get("neutral_csa_mm2") or 0.0)
            pe_csa = float(npe.get("pe_csa_mm2") or 0.0)
            ov_f = float(npe.get("neutral_oversize_factor") or 1.0)
            ov_txt = (
                strings.format(RptStringKey.panelNeutralOversize, {"f": _n(ov_f)})
                if ov_f > 1.0 + 1e-9
                else ""
            )
            pb_lines.append(
                strings.format(
                    RptStringKey.panelNeutralBar,
                    {"n": _n(n_csa), "oversize": ov_txt, "pe": _n(pe_csa)},
                )
            )

        conn_pw = float(sp.get("connected_w") or 0.0)
        dem_pw = float(sp.get("demand_w") or 0.0)
        dem_pa = float(sp.get("demand_current_a") or 0.0)
        if sp:
            pb_lines.append(
                strings.format(
                    RptStringKey.panelDemand,
                    {"c": _n(conn_pw), "d": _n(dem_pw), "a": _a(dem_pa)},
                )
            )

        if str(p_sys) == "threePhase" and pb and pb.get("l1_a") is not None:
            pb_lines.append(
                strings.format(
                    RptStringKey.panelPhaseBalance,
                    {
                        "l1": dart_fixed(float(pb.get("l1_a") or 0.0), 1),
                        "l2": dart_fixed(float(pb.get("l2_a") or 0.0), 1),
                        "l3": dart_fixed(float(pb.get("l3_a") or 0.0), 1),
                        "imb": _pct(float(pb.get("imbalance_percent") or 0.0)),
                    },
                )
            )

        if pb_lines:
            blocks.append(RptMarkdown("\n".join(pb_lines) + "\n\n"))

        # Circuits table
        cids: list[str] = (
            [str(c) for c in sp["circuit_ids"]]
            if isinstance(sp.get("circuit_ids"), list)
            else [
                str(c["id"])
                for c in (rp.get("circuits") or ())
                if isinstance(c, Mapping) and "id" in c
            ]
        )
        raw_circ_by_id = {
            str(c["id"]): c
            for c in (rp.get("circuits") or ())
            if isinstance(c, Mapping) and "id" in c
        }

        if cids:
            c_rows: list[list[str]] = []
            for cid in cids:
                sc = solved_circuits.get(cid) if isinstance(solved_circuits.get(cid), Mapping) else {}
                rc = raw_circ_by_id.get(cid, {})
                c_name = str(sc.get("name") or rc.get("name") or cid)
                if sc.get("life_safety") or rc.get("lifeSafety"):
                    c_name += " [LS]"
                elif sc.get("source_equipment_id") or rc.get("sourceEquipmentId"):
                    c_name += " [MEP]"

                lk = sc.get("load_kind") or rc.get("loadKind") or "general"
                is_feeder = str(lk) == "feeder" or bool(sc.get("feeds_panel_id") or rc.get("feedsPanelId"))
                ib_val = float(sc.get("run_current_a") if sc.get("run_current_a") is not None else (sc.get("design_current_a") or 0.0))
                phase_val = sc.get("phase") or ("threePhase" if sc.get("three_phase") else "L1")

                brk = sc.get("breaker") if isinstance(sc.get("breaker"), Mapping) else {}
                b_cls = str(brk.get("device_class") or "MCB").upper()
                b_curve = str(brk.get("curve") or "C").upper()
                curve_tok = f"/{b_curve}" if b_cls == "MCB" else ""
                b_ka = brk.get("breaking_ka")
                brk_cell = (
                    f"{_rating(float(brk.get('rating_a') or 0.0))} {b_cls}{curve_tok}"
                    f"{_ka_token(float(b_ka) if isinstance(b_ka, (int, float)) else None, bus_fault_f)}"
                )

                cbl = sc.get("cable") if isinstance(sc.get("cable"), Mapping) else {}
                if str(lk) == "spare":
                    cable_cell = "\u2014"
                else:
                    spec = str(cbl.get("cable_spec") or "")
                    if not spec:
                        csa = float(cbl.get("csa_mm2") or 0.0)
                        ctype = str(cbl.get("cable_type") or rc.get("cableType") or "NYY")
                        cores = int(cbl.get("cores") or 3)
                        pruns = int(cbl.get("parallel_runs") or 1)
                        single = f"{ctype} {cores}x{_n(csa)} mm\u00b2"
                        spec = f"{pruns}x({single})" if pruns > 1 else single
                    growth_flags: list[str] = []
                    if cbl.get("raised_for_selectivity"):
                        growth_flags.append("+Sel")
                    if cbl.get("raised_for_ads"):
                        growth_flags.append("+ADS")
                    if cbl.get("raised_for_cumulative_vd"):
                        growth_flags.append("+CumVD")
                    elif cbl.get("raised_for_downstream_vd"):
                        growth_flags.append("+DownVD")
                    elif cbl.get("vd_driven"):
                        growth_flags.append("+VD")
                    cable_cell = f"{spec} ({','.join(growth_flags)})" if growth_flags else spec

                len_m = float(sc.get("length_m") or rc.get("lengthM") or 0.0)
                len_cell = _plan_length_label(len_m) if len_m > 0 else "\u2014"

                vd = sc.get("voltage_drop") if isinstance(sc.get("voltage_drop"), Mapping) else {}
                own_dp = float(vd.get("drop_percent") or 0.0)
                cum_dp = float(vd.get("cumulative_drop_percent") if vd.get("cumulative_drop_percent") is not None else own_dp)
                lim_dp = float(vd.get("limit_percent") or 5.0)
                own_over = not bool(vd.get("within_limit", True))
                cum_over = (not is_feeder) and (cum_dp > lim_dp + 1e-9)
                over_any = own_over or cum_over
                own_txt = vdrop_pct_for_verdict(own_dp, limit=lim_dp, over=own_over)
                cum_txt = vdrop_pct_for_verdict(cum_dp, limit=lim_dp, over=cum_over)
                vd_cell = f"{own_txt}% ({cum_txt}%){' ' + strings(RptStringKey.verdictOver) if over_any else ''}"

                flt = sc.get("fault") if isinstance(sc.get("fault"), Mapping) else None
                if flt is None or str(lk) == "spare":
                    flt_cell = "\u2014"
                else:
                    fka = float(flt.get("fault_ka") or 0.0)
                    ads_ok = bool(flt.get("ads_ok", True))
                    ads_rcd = bool(flt.get("ads_by_rcd", False))
                    ads_tok = ("ADS RCD" if ads_rcd else "ADS OK") if ads_ok else "ADS FAIL"
                    flt_cell = f"{dart_fixed(fka, 2)} kA · {ads_tok}"

                rcd = sc.get("rcd") if isinstance(sc.get("rcd"), Mapping) else {}
                if rcd.get("required"):
                    r_type = f" {str(rcd['type']).upper()}" if rcd.get("type") else ""
                    r_s = " S" if rcd.get("time_delayed") else ""
                    rcd_cell = f"{int(rcd.get('rating_ma') or 30)} mA{r_type}{r_s}"
                else:
                    rcd_cell = "\u2014"

                c_rows.append(
                    [
                        md_table_cell(c_name),
                        load_kind_label(lk, strings),
                        _a(ib_val),
                        _phase_cell(phase_val, strings),
                        brk_cell,
                        md_table_cell(cable_cell),
                        len_cell,
                        vd_cell,
                        flt_cell,
                        rcd_cell,
                    ]
                )

            blocks.append(
                RptTable(
                    [
                        strings(RptStringKey.tblWay),
                        strings(RptStringKey.tblType),
                        strings(RptStringKey.tblIb),
                        strings(RptStringKey.tblPhase),
                        strings(RptStringKey.tblBreaker),
                        strings(RptStringKey.tblCable),
                        strings(RptStringKey.tblLength),
                        strings(RptStringKey.tblVdropCum),
                        _tbl_fault_ads_header(strings),
                        strings(RptStringKey.tblRcd),
                    ],
                    c_rows,
                    md_separator="| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
                )
            )

        panel_warns = [
            w for w in all_warnings if isinstance(w, Mapping) and w.get("panel_id") == pid
        ]
        if panel_warns:
            blocks.append(
                RptKeyValue(
                    [
                        (
                            "",
                            f"_{_severity_tag(w.get('severity'), strings)}_: "
                            f"{strings.format(RptStringKey.warnLeadIn, {'code': w.get('code', '')})}"
                            f"{w.get('message', '')}",
                        )
                        for w in panel_warns
                    ]
                )
            )

    # ── System warnings ──────────────────────────────────────────────────────
    if all_warnings:
        blocks.append(RptHeading(2, strings(RptStringKey.headingWarnings)))
        blocks.append(
            RptKeyValue(
                [
                    (
                        "",
                        f"_{_severity_tag(w.get('severity'), strings)}_: "
                        f"{strings.format(RptStringKey.warnLeadIn, {'code': w.get('code', '')})}"
                        f"{w.get('message', '')}",
                    )
                    for w in all_warnings
                    if isinstance(w, Mapping)
                ]
            )
        )

    if include_unverified:
        from ..standards.us_ipc_nec import get_standards_bundle

        elec_prof = get_standards_bundle(profile_id).electrical
        unv = [v for v in elec_prof.verify_checklist if v.is_unverified]
        if unv:
            lead = strings(RptStringKey.olNoteLead) if strings.locale == ReportLocale.id else ""
            blocks.append(RptHeading(2, strings(RptStringKey.headingUnverifiedElec)))
            blocks.append(RptParagraph(strings(RptStringKey.unverifiedElecIntro)))
            blocks.append(
                RptKeyValue(
                    [
                        (
                            "",
                            f"{lead}**{v.citation}**{_status_tag(v.status, strings)}"
                            + (f" \u2014 {v.note}" if v.note else ""),
                        )
                        for v in unv
                    ]
                )
            )

    return blocks


def electrical_design_basis_block(
    data: ElectricalCalcReportData,
    strings: ReportStrings | None = None,
) -> RptKeyValue:
    """Build electrical Design Basis block from ElectricalCalcReportData."""
    s = strings if strings is not None else ReportStrings.en()
    raw_proj, solved = extract_solved_electrical_dict(
        {"electrical": data.project} if isinstance(data.project, Mapping) else data.project,
        data.solved_dict if data.solved_dict is not None else data.result,
    )
    return build_electrical_design_basis_from_dicts(raw_proj, solved, s)


def build_electrical_calc_report_blocks(
    data: ElectricalCalcReportData,
    strings: ReportStrings | None = None,
) -> list[RptBlock]:
    """Build standalone electrical calculation report blocks."""
    s = strings if strings is not None else ReportStrings.en()
    raw_proj, solved = extract_solved_electrical_dict(
        {"electrical": data.project} if isinstance(data.project, Mapping) else data.project,
        data.solved_dict if data.solved_dict is not None else data.result,
    )
    profile_id = "us_ipc_nec" if "NEC" in (data.standards_name or "") else "sni_puil"
    blocks: list[RptBlock] = [
        RptHeading(1, s.format(RptStringKey.elecTitle, {"name": data.project_name})),
        RptKeyValue(
            [
                (s(RptStringKey.elecDate), data.date),
                (
                    s(RptStringKey.elecStandard),
                    f"{data.standards_name} {data.standards_revision}".rstrip(),
                ),
            ]
        ),
    ]
    blocks.extend(electrical_revision_history_blocks(data.revisions, s))
    blocks.extend(
        build_electrical_body_blocks_from_dicts(
            raw_proj,
            solved,
            s,
            include_design_basis=True,
            include_unverified=True,
            profile_id=profile_id,
        )
    )
    return blocks


def build_electrical_calc_report(
    data_or_doc: Any,
    strings_or_solve: Any = None,
    *,
    lang: str | ReportLocale = "en",
    date: str = "2026-12-08",
) -> str:
    """Render standalone electrical calculation report to Markdown."""
    if isinstance(data_or_doc, ElectricalCalcReportData):
        s = (
            strings_or_solve
            if isinstance(strings_or_solve, ReportStrings)
            else ReportStrings(lang)
        )
        return render_rpt_markdown(build_electrical_calc_report_blocks(data_or_doc, s))

    from ..standards.us_ipc_nec import get_standards_bundle

    s = ReportStrings(lang)
    raw_proj, solved = extract_solved_electrical_dict(data_or_doc, strings_or_solve)
    proj_name = getattr(data_or_doc, "project_name", None) or (
        data_or_doc.get("projectName") if isinstance(data_or_doc, Mapping) else None
    ) or s(RptStringKey.untitledProject)
    settings_obj = getattr(data_or_doc, "settings", None)
    raw_pid = (
        (strings_or_solve.get("standards_profile") if isinstance(strings_or_solve, Mapping) else None)
        or getattr(strings_or_solve, "standards_profile", None)
        or getattr(settings_obj, "standards_profile", None)
        or (
            data_or_doc.get("settings", {}).get("standardsProfile")
            if isinstance(data_or_doc, Mapping) and isinstance(data_or_doc.get("settings"), Mapping)
            else None
        )
        or "sni_puil"
    )
    elec_prof = get_standards_bundle(str(raw_pid)).electrical
    data = ElectricalCalcReportData(
        project_name=str(proj_name),
        date=date,
        standards_name=elec_prof.name,
        standards_revision=elec_prof.revision,
        project=raw_proj,
        solved_dict=solved,
    )
    return render_rpt_markdown(build_electrical_calc_report_blocks(data, s))


# Export power one-line helpers for backward compatibility
one_line_label = power_one_line_label_text
one_line_sub = power_one_line_sub_text

export_camel_aliases(globals())
