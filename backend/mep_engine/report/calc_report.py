"""Unified MEP (M + E + P + Fire) calculation report — Markdown.

Ported from packages/mechx_engine/lib/report/calc_report.dart + mep_report.dart
and re-shaped to read the Python solver output (the oracle-shaped dict that
``MepSolveResult.to_dict()`` produces, or a ``MepSolveResult`` object / plain
``dict`` directly) plus the decoded ``ProjectDocument``.

Pure: no I/O, no clock reads other than the optional default ``date``. Supports
``en``, ``id`` (Bahasa Indonesia) and ``bilingual`` ("ID / EN").

Sections (each silently omitted when the solve carries no data for it):
document control + revisions, design basis, compliance summary, building
levels, water supply (pumps / tanks / reserve / mains), hydraulic solve + PRV
zones, drainage / vent / rainwater, HVAC (rooms / cooling / ducts / fans), hot
water + heaters, fire (sprinkler / standpipe / pumps / zones / reserves),
electrical (PUIL, through ``electrical_calc_report``), BOM + run schedule, the
dedicated **Unverified Standards (// VERIFY)** table and the **Design Issues &
Acknowledgements (IssueAck)** register.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import datetime as _dt
import math
import re
from typing import Any

from ..document.schema import IssueAck, ProjectDocument
from ..network.network import Network, ServiceType
from ..sizing._types import export_camel_aliases
from ..standards.profile import Revision, StandardValue, VerificationStatus
from ..standards.puil import PuilProfile
from ..standards.sni import SniProfile
from ..standards.us_ipc_nec import get_standards_bundle
from ..standards.ventilation import SniVentilationProfile
from .electrical_calc_report import build_electrical_body_blocks_from_dicts
from .number_format import dart_fixed, format_pump_head, format_tank_capacity, k_auto_mark
from .report_blocks import (
    RptBlock,
    RptHeading,
    RptKeyValue,
    RptMarkdown,
    RptNote,
    RptParagraph,
    RptTable,
    md_table_cell,
    render_rpt_markdown,
)
from .report_strings import (
    ReportLocale,
    ReportStrings,
    RptStringKey as K,
    fire_hazard_label,
    fitting_type_label,
)
from .sld_layout import extract_solved_electrical_dict

# NFPA 14 / NFPA 13 component ratings the Dart report judges against.
K_STANDPIPE_MAX_SYSTEM_PRESSURE_KPA = 2413.0  # 350 psi
K_HOSE_STATIC_LIMIT_KPA = 1206.0  # 175 psi
K_HOSE_RESIDUAL_LIMIT_KPA = 690.0  # 100 psi
_DASH = "—"

_SERVICE_KEYS: dict[str, K] = {
    "coldWater": K.svcColdWater,
    "hotWater": K.svcHotWater,
    "drainage": K.svcDrainage,
    "vent": K.svcVent,
    "rainwater": K.svcRainwater,
    "duct": K.svcSupplyAir,
    "returnAir": K.svcReturnAir,
    "exhaust": K.svcExhaust,
    "fireSprinkler": K.svcSprinkler,
    "fireHydrant": K.svcHydrant,
}
_SERVICE_ORDER = list(_SERVICE_KEYS)
_AIR_SERVICES = {"duct", "returnAir", "exhaust"}
_KIND_ORDER = ["run", "riser"]


# ── tiny helpers ─────────────────────────────────────────────────────────────


def _x(s: ReportStrings, en: str, id_: str) -> str:
    """Inline localized text for labels that have no RptStringKey."""
    if s.locale == ReportLocale.en:
        return en
    if s.locale == ReportLocale.id:
        return id_
    return id_ if id_ == en else f"{id_} / {en}"


def _f(v: Any, dp: int = 1) -> str:
    try:
        return dart_fixed(float(v), dp)
    except (TypeError, ValueError):
        return _DASH


def _num(v: float) -> str:
    return _f(v, 0) if float(v) == round(float(v)) else _f(v, 1)


def _m(d: Any) -> Mapping[str, Any]:
    return d if isinstance(d, Mapping) else {}


def _l(v: Any) -> list[Any]:
    return list(v) if isinstance(v, (list, tuple)) else []


def _flt(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if math.isfinite(v) else None


def _svc(raw: Any, s: ReportStrings) -> str:
    key = _SERVICE_KEYS.get(str(getattr(raw, "value", raw)))
    return s(key) if key is not None else str(raw)


def _raw(v: Any) -> str:
    return str(getattr(v, "value", v))


# ── normalisation of document + solve result ────────────────────────────────


def _doc_object(doc: Any) -> Any:
    """Return a ProjectDocument-like object (or the Network / None unchanged)."""
    if isinstance(doc, Mapping):
        if "network" in doc or "floors" in doc:
            try:
                return ProjectDocument.from_json(doc)
            except Exception:
                return None
        return None
    return doc


def _solve_dict(doc: Any, solve_result: Any) -> dict[str, Any]:
    """Normalise a solve result (dict | object | None) to the oracle-shaped dict."""
    if solve_result is None:
        try:  # lazily bound: orchestrator may not be on disk in every build
            from ..orchestrator.solver import solve_project  # type: ignore[import-not-found]

            if isinstance(doc, ProjectDocument):
                solve_result = solve_project(doc)
        except Exception:
            return {}
    if solve_result is None:
        return {}
    if isinstance(solve_result, Mapping):
        return dict(solve_result)
    for name in ("to_dict", "to_oracle_dict", "toJson", "to_json"):
        fn = getattr(solve_result, name, None)
        if callable(fn):
            try:
                raw = fn()
            except Exception:
                continue
            if isinstance(raw, Mapping):
                return dict(raw)
    out: dict[str, Any] = {}
    for k in (
        "edge_lengths_m", "edge_fixture_units", "edge_sizing", "node_elevations_m",
        "water_solve", "tanks_and_reserve", "fire", "hvac_and_hw", "bom",
        "electrical", "design_issues", "compliance",
    ):
        val = getattr(solve_result, k, None)
        if val is not None:
            out[k] = val
    return out


def _floor_name(building: Any, index: int) -> str:
    floors = getattr(building, "floors", None) or []
    return floors[index].name if 0 <= index < len(floors) else str(index + 1)


def _floor_range(building: Any, lo: int, hi: int) -> str:
    return f"{_floor_name(building, lo)}–{_floor_name(building, hi)}"


def _status_tag(st: VerificationStatus, s: ReportStrings) -> str:
    if st == VerificationStatus.secondarySource:
        return s(K.statusSecondary).strip().strip("_()").strip()
    if st == VerificationStatus.notAnSniClause:
        return s(K.statusNotSni).strip().strip("_()").strip()
    return _x(s, "SNI verbatim", "SNI verbatim")


# ── // VERIFY honesty collection ─────────────────────────────────────────────


def collect_verify_items(profile_id: str = "sni_puil") -> list[tuple[str, StandardValue[Any]]]:
    """Every UNVERIFIED standard value as (profile label, StandardValue).

    Sourced from the active ``StandardsBundle`` (default ``sni_puil``:
    ``SniProfile``, ``SniVentilationProfile``, ``PuilProfile``; or ``us_ipc_nec``:
    ``IpcWaterDrainageProfile``, ``Ashrae62VentilationProfile``, ``NecElectricalProfile``)
    ``verify_checklist`` plus the pipe / duct product catalogues.
    """
    bundle = get_standards_bundle(profile_id)
    if bundle.profile_id == "us_ipc_nec":
        labeled_profiles = (
            ("IpcWaterDrainageProfile (IPC 2021)", bundle.plumbing),
            ("Ashrae62VentilationProfile (ASHRAE 62.1)", bundle.ventilation),
            ("NecElectricalProfile (NFPA 70 / NEC)", bundle.electrical),
        )
    else:
        labeled_profiles = (
            ("SniProfile (SNI 8153)", bundle.plumbing),
            ("SniVentilationProfile (SNI 03-6572)", bundle.ventilation),
            ("PuilProfile (PUIL 2011)", bundle.electrical),
        )
    items: list[tuple[str, StandardValue[Any]]] = []
    for label, profile in labeled_profiles:
        for v in profile.verify_checklist:
            if v.is_unverified:
                items.append((label, v))
    try:
        from ..standards.products import (
            duct_products_verify_checklist,
            pipe_products_verify_checklist,
        )

        for label, lst in (
            ("PipeProducts", pipe_products_verify_checklist),
            ("DuctProducts", duct_products_verify_checklist),
        ):
            for v in lst:
                if v.is_unverified:
                    items.append((label, v))
    except Exception:  # pragma: no cover — products optional for the report
        pass
    return items


def unverified_standards_blocks(
    s: ReportStrings,
    extra_items: Sequence[tuple[str, StandardValue[Any]]] | None = None,
    *,
    profile_id: str = "sni_puil",
) -> list[RptBlock]:
    """Dedicated 'Unverified Standards (// VERIFY)' honesty section."""
    rows_src = list(collect_verify_items(profile_id=profile_id))
    if extra_items:
        rows_src.extend(extra_items)
    blocks: list[RptBlock] = [RptHeading(2, s(K.headingUnverifiedStandards))]
    if not rows_src:
        blocks.append(RptParagraph(s(K.unverifiedAllVerified)))
        return blocks
    blocks.append(RptParagraph(s(K.unverifiedStandardsIntro)))
    rows: list[list[str]] = []
    for label, v in rows_src:
        note = v.note if v.note else f"{v.value} {v.unit}".strip()
        rows.append(
            [label, v.citation, _status_tag(v.status, s), "// VERIFY — " + str(note)]
        )
    blocks.append(
        RptTable(
            [
                s(K.tblDiscipline),
                s(K.tblCitation),
                s(K.tblStatus),
                s(K.tblVerifyNote),
            ],
            rows,
            md_separator="| --- | --- | --- | --- |",
        )
    )
    return blocks


# ── design issues + acknowledgements ────────────────────────────────────────

_SEV_RANK = {"critical": 0, "error": 0, "warning": 1, "warn": 1, "info": 2}


def _issue_to_dict(i: Any) -> dict[str, Any]:
    if isinstance(i, Mapping):
        return dict(i)
    fn = getattr(i, "to_oracle_dict", None)
    if callable(fn):
        return dict(fn())
    loc = getattr(i, "locate", None)
    return {
        "key": getattr(i, "key", ""),
        "kind": getattr(i, "kind", ""),
        "severity": _raw(getattr(i, "severity", "info")),
        "title": getattr(i, "title", ""),
        "message": getattr(i, "message", ""),
        "is_verify": bool(getattr(i, "is_verify", False)),
        "sheet_id": getattr(loc, "sheet_id", None),
        "node_id": getattr(loc, "node_id", None),
        "edge_id": getattr(loc, "edge_id", None),
        "panel_id": getattr(loc, "panel_id", None),
        "circuit_id": getattr(loc, "circuit_id", None),
    }


def _ack_list(acks: Any) -> list[IssueAck]:
    out: list[IssueAck] = []
    for a in acks or ():
        if isinstance(a, IssueAck):
            out.append(a)
        elif isinstance(a, str):
            out.append(IssueAck(key=a))
        elif isinstance(a, Mapping) and a.get("key"):
            out.append(
                IssueAck(
                    key=str(a["key"]),
                    author=str(a.get("author") or ""),
                    note=str(a.get("note") or ""),
                    date=str(a.get("date") or ""),
                )
            )
    return out


def design_issues_blocks(
    s: ReportStrings,
    issues: Sequence[Any],
    acks: Sequence[IssueAck],
    *,
    building: Any = None,
    sheet_floors: Mapping[str, int] | None = None,
) -> list[RptBlock]:
    """'Design Issues & Acknowledgements (IssueAck)' register."""
    blocks: list[RptBlock] = [RptHeading(2, s(K.headingDesignIssuesAck))]
    ack_by_key = {a.key: a for a in acks}
    rows_src = [_issue_to_dict(i) for i in issues]
    live_keys = {r.get("key") for r in rows_src}
    # An acknowledgement whose issue no longer fires is still part of the audit
    # trail — list it (as acknowledged) so the register never silently shrinks.
    for a in acks:
        if a.key not in live_keys:
            kind = a.key.split(" ", 1)[0]
            rows_src.append({"key": a.key, "kind": kind, "severity": "info", "stale": True})
    if not rows_src:
        blocks.append(RptParagraph(s(K.issuesNone)))
        return blocks

    def sev_rank(r: Mapping[str, Any]) -> int:
        return _SEV_RANK.get(_raw(r.get("severity")).lower(), 2)

    def sev_tag(r: Mapping[str, Any]) -> str:
        rank = sev_rank(r)
        return s(K.sevError if rank == 0 else K.sevWarn if rank == 1 else K.sevInfo)

    def locator(r: Mapping[str, Any]) -> str:
        parts: list[str] = []
        sid = r.get("sheet_id")
        if sid:
            fi = (sheet_floors or {}).get(str(sid))
            parts.append(_floor_name(building, fi) if fi is not None and building is not None else str(sid))
        for label, k in (("node", "node_id"), ("edge", "edge_id"), ("panel", "panel_id"), ("circuit", "circuit_id")):
            if r.get(k):
                parts.append(f"{label} {r[k]}")
        return " · ".join(parts) if parts else _DASH

    rows_src.sort(
        key=lambda r: (r.get("key") in ack_by_key, sev_rank(r), str(r.get("key")))
    )
    n_open = sum(1 for r in rows_src if r.get("key") not in ack_by_key)
    n_ack = len(rows_src) - n_open
    blocks.append(
        RptParagraph(
            f"{_x(s, 'Open', 'Terbuka')}: **{n_open}** · "
            f"{s(K.ackStatusAcknowledged).title() if s.locale == ReportLocale.en else s(K.ackStatusAcknowledged)}: **{n_ack}**"
        )
    )
    rows: list[list[str]] = []
    for r in rows_src:
        ack = ack_by_key.get(str(r.get("key")))
        kind = str(r.get("kind") or r.get("key") or "")
        title = str(r.get("title") or "")
        if title == kind:
            title = ""
        msg = str(r.get("message") or "")
        issue_cell = f"`{kind}`" + (f" {title}" if title else "")
        if r.get("is_verify"):
            issue_cell = f"// VERIFY {issue_cell}"
        rows.append(
            [
                sev_tag(r),
                issue_cell,
                locator(r),
                s(K.ackStatusAcknowledged) if ack is not None else s(K.ackStatusOpen),
                (f"{ack.author} {ack.date}".strip() or _DASH) if ack is not None else _DASH,
                (ack.note if ack is not None and ack.note else msg) or _DASH,
            ]
        )
    blocks.append(
        RptTable(
            [
                s(K.tblSeverity),
                s(K.tblIssueCode),
                s(K.tblElement),
                s(K.tblAckStatus),
                s(K.tblAuthorDate),
                s(K.tblAckNote),
            ],
            rows,
            md_separator="| --- | --- | --- | --- | --- | --- |",
        )
    )
    return blocks


# ── section builders ────────────────────────────────────────────────────────


def _revision_blocks(revisions: Sequence[Any], s: ReportStrings) -> list[RptBlock]:
    if not revisions:
        return []
    rows = []
    for r in revisions:
        date = getattr(r, "date", "") if not isinstance(r, Mapping) else r.get("date", "")
        desc = getattr(r, "description", "") if not isinstance(r, Mapping) else r.get("description", "")
        rev = getattr(r, "rev", "") if not isinstance(r, Mapping) else r.get("rev", "")
        rows.append([str(date), (f"[{rev}] " if rev else "") + str(desc)])
    return [
        RptHeading(2, s(K.headingRevisionHistory)),
        RptTable(
            [s(K.tblDate), s(K.tblDescription)],
            [[md_table_cell(a), md_table_cell(b)] for a, b in rows],
            md_separator="| --- | --- |",
        ),
    ]


def _document_control_block(settings: Any, s: ReportStrings) -> list[RptBlock]:
    dc = getattr(settings, "document_control", None) or settings
    rows: list[tuple[str, str]] = []
    for key, attr in (
        (K.dcDocNumber, "document_number"),
        (K.dcRevisionTag, "revision_tag"),
        (K.dcIssueStatus, "issue_status"),
        (K.dcProjectAddress, "project_address"),
        (K.dcOwner, "owner_name"),
        (K.dcClient, "client_name"),
        (K.dcConsultant, "consultant_name"),
        (K.dcPreparedBy, "prepared_by"),
    ):
        v = getattr(dc, attr, None)
        if v:
            rows.append((s(key), f"**{v}**"))
    for key, attr in ((K.pdfCheckedBy, "checked_by"), (K.pdfApprovedBy, "approved_by")):
        v = getattr(dc, attr, None)
        if v:
            rows.append((s(key), f"**{v}**"))
    if not rows:
        return []
    return [RptHeading(2, s(K.headingDocumentControl)), RptKeyValue(rows)]


def _occupancy_label(occ: Any, s: ReportStrings) -> str:
    raw = _raw(occ)
    return {
        "private": s(K.occPrivate),
        "public": s(K.occPublic),
        "assembly": s(K.occAssembly),
    }.get(raw, raw)


def _fire_system_labels(fire: Mapping[str, Any], s: ReportStrings) -> list[str]:
    out: list[str] = []
    bases = [_m(b) for b in _l(_m(fire.get("standpipe")).get("system_bases"))]
    has_sprinkler = bool(fire.get("sprinkler")) or any(b.get("sprinkler_only") for b in bases)
    has_standpipe = bool(_m(fire.get("standpipe")).get("report")) or any(
        not b.get("sprinkler_only") for b in bases
    )
    if has_sprinkler:
        out.append(s(K.dbFireSprinkler))
    if has_standpipe:
        out.append(s(K.dbFireStandpipe))
    return out


def _design_basis_block(
    s: ReportStrings, doc: Any, settings: Any, building: Any, solve: Mapping[str, Any]
) -> RptKeyValue:
    ws = _m(solve.get("water_solve"))
    fire = _m(solve.get("fire"))
    rows: list[tuple[str, str]] = []
    if building is not None and getattr(building, "floors", None):
        rows.append(
            (
                s(K.dbLevels),
                s.format(
                    K.dbLevelsValue,
                    {
                        "count": building.level_count,
                        "height": _f(building.total_height.meters, 2),
                    },
                ),
            )
        )
    mounting = getattr(doc, "mounting", None)
    if mounting is not None:
        rows.append(
            (
                _x(s, "Ceiling drop:", "Turun plafon:"),
                f"**{_f(mounting.ceiling_drop.meters, 2)} m**",
            )
        )
        rows.append(
            (
                _x(s, "Fixture connection height:", "Tinggi sambungan fikstur:"),
                f"**{_f(mounting.fixture_height.meters, 2)} m**",
            )
        )
    if settings is not None:
        rows.append(
            (
                s(K.dbOccupancy),
                s.format(K.dbOccupancyValue, {"label": _occupancy_label(settings.occupancy, s)}),
            )
        )
    strategy = ws.get("feed_strategy") or (
        ("upfeed" if getattr(settings, "upfeed", False) else "downfeed")
        if settings is not None
        else None
    )
    if strategy:
        rows.append((s(K.dbFeedStrategy), f"**{_feed_label(strategy, s)}**"))
    tr = _flt(ws.get("target_residual_kpa"))
    if tr is not None:
        rows.append((s(K.dbTargetResidual), f"**{_f(tr, 0)} kPa**"))
    if settings is not None:
        rows.append(
            (
                s(K.dbDesignRainfall),
                s.format(
                    K.dbDesignRainfallValue,
                    {
                        "mm": _f(settings.rainfall_mm_per_hr, 0),
                        "c": _f(settings.runoff_coefficient_storm, 2),
                    },
                ),
            )
        )
        slope = _flt(getattr(settings, "drainage_slope", None))
        if slope and slope > 0:
            rows.append(
                (
                    s(K.dbDrainageSlope),
                    s.format(
                        K.dbDrainageSlopeValue,
                        {"n": round(1.0 / slope), "manning": "0.010", "fill": "0.50"},
                    ),
                )
            )
    systems = _fire_system_labels(fire, s)
    rows.append(
        (
            s(K.dbFireProtection),
            f"**{' + '.join(systems) if systems else s(K.dbFireNoneModelled)}**",
        )
    )
    return RptKeyValue(rows)


def _feed_label(strategy: Any, s: ReportStrings) -> str:
    raw = _raw(strategy)
    return {
        "upfeed": s(K.feedUpfeed),
        "downfeed": s(K.feedDownfeed),
        "boosterNoTank": s(K.feedBoosterNoTank),
        "directMains": s(K.feedDirectMains),
    }.get(raw, raw)


def _compliance_blocks(s: ReportStrings, compliance: Any, date: str) -> list[RptBlock]:
    if compliance is None:
        return []
    items_raw = compliance
    if not isinstance(compliance, (list, tuple)):
        items_raw = getattr(compliance, "items", None)
        if items_raw is None and isinstance(compliance, Mapping):
            items_raw = compliance.get("items")
    items: list[tuple[str, bool, str]] = []
    for i in items_raw or ():
        if isinstance(i, Mapping):
            items.append((str(i.get("category", "")), bool(i.get("pass", i.get("passed", True))), str(i.get("detail", ""))))
        else:
            items.append(
                (
                    str(getattr(i, "category", "")),
                    bool(getattr(i, "passed", getattr(i, "pass_", True))),
                    str(getattr(i, "detail", "")),
                )
            )
    if not items:
        return []
    all_pass = all(p for _, p, _ in items)
    return [
        RptHeading(2, s(K.headingComplianceSummary)),
        RptParagraph(
            s.format(
                K.complianceReviewed,
                {
                    "date": date,
                    "verdict": s(K.compliancePass) if all_pass else s(K.complianceReviewRequired),
                },
            )
        ),
        RptTable(
            [s(K.tblCheck), s(K.tblVerdict), s(K.tblDetail)],
            [
                [c, s(K.compliancePass) if p else s(K.complianceItemReview), md_table_cell(d)]
                for c, p, d in items
            ],
            md_separator="| --- | --- | --- |",
        ),
    ]


def _building_blocks(s: ReportStrings, building: Any) -> list[RptBlock]:
    if building is None or not getattr(building, "floors", None):
        return []
    return [
        RptHeading(2, s(K.headingBuilding)),
        RptTable(
            [s(K.tblFloor), s(K.tblHeightM), s(K.tblElevationM)],
            [
                [
                    building.floors[i].name,
                    _f(building.floors[i].height.meters, 2),
                    _f(building.elevation_of(i).meters, 2),
                ]
                for i in range(building.level_count - 1, -1, -1)
            ],
            md_separator="| --- | ---: | ---: |",
        ),
        RptParagraph(
            s.format(
                K.buildingTotalHeight,
                {"height": _f(building.total_height.meters, 2), "levels": building.level_count},
            )
        ),
    ]


def _duty_line_parts(duty: Mapping[str, Any]) -> tuple[float, float, float]:
    return (
        float(_flt(duty.get("flow_lps")) or 0.0),
        float(_flt(duty.get("head_m")) or 0.0),
        float(_flt(duty.get("motor_kw")) or 0.0),
    )


def _water_supply_blocks(
    s: ReportStrings, solve: Mapping[str, Any], building: Any, settings: Any
) -> list[RptBlock]:
    ws = _m(solve.get("water_solve"))
    tr = _m(solve.get("tanks_and_reserve"))
    hvac = _m(solve.get("hvac_and_hw"))
    if not ws and not tr:
        return []
    blocks: list[RptBlock] = [RptHeading(2, s(K.headingWaterSupply))]
    out: list[str] = []
    strategy = ws.get("feed_strategy")
    if strategy:
        out.append(s.format(K.wsFeedStrategy, {"strategy": _feed_label(strategy, s)}))
    tgt = _flt(ws.get("target_residual_kpa"))
    if tgt is not None:
        out.append(s.format(K.wsTargetResidual, {"kpa": _f(tgt, 0)}))

    # Every drawn supply mover under its own tag (Round 17).
    movers = _m(ws.get("supply_mover_duties"))
    if movers:
        for tag in sorted(movers):
            d = _m(movers[tag])
            lps, head, kw = _duty_line_parts(d)
            service = s(K.esSvcTransferPump) if d.get("is_transfer") else s(K.esSvcDomesticWater)
            out.append(
                s.format(
                    K.wsPumpTagged,
                    {
                        "tag": tag,
                        "service": service,
                        "lps": _f(lps, 2 if lps < 1 else 1),
                        "m": format_pump_head(head),
                        "kw": _f(kw, 2),
                    },
                )
            )
    elif isinstance(ws.get("pump_duty"), Mapping):
        _, head, kw = _duty_line_parts(_m(ws["pump_duty"]))
        out.append(s.format(K.wsPumpHead, {"m": format_pump_head(head)}))
        out.append(s.format(K.wsPumpMotor, {"kw": _f(kw, 2)}))

    pop = _m(ws.get("pump_operating_point"))
    if pop:
        out.append(
            s.format(
                K.wsOperatingPoint,
                {
                    "lps": _f(pop.get("operating_flow_lps"), 1),
                    "m": format_pump_head(float(_flt(pop.get("operating_head_m")) or 0)),
                    "pct": _f(float(_flt(pop.get("flow_ratio")) or 0) * 100, 0),
                    "match": s(K.wsMatchStable) if pop.get("stable", True) else s(K.wsMatchUnstable),
                },
            )
        )

    booster = _flt(ws.get("booster_head_required_m"))
    gravity = _m(ws.get("gravity_unboosted"))
    if booster is not None and ws.get("gravity_downfeed_drawn"):
        sufficient = bool(gravity.get("gravity_sufficient", booster <= 0))
        out.append(
            s.format(
                K.wsDownfeed,
                {
                    "status": s(K.wsDownfeedGravity)
                    if sufficient
                    else s.format(K.wsDownfeedBooster, {"m": _f(booster, 1)}),
                },
            )
        )

    # Hot-water recirculation + water heaters (Backlog G-2).
    hwr = _m(hvac.get("hot_water_recirc"))
    designs = [_m(_m(x).get("design")) for x in _l(hwr.get("systems"))] or (
        [_m(hwr.get("primary"))] if hwr.get("primary") else []
    )
    for d in designs:
        if not d:
            continue
        pump = _m(d.get("pump"))
        out.append(
            s.format(
                K.wsHotWaterRecirc,
                {
                    "lps": _f(d.get("recirc_flow_lps"), 2),
                    "len": _f(d.get("loop_length_m"), 1),
                    "head": format_pump_head(float(_flt(d.get("loop_head_m")) or 0)),
                    "kw": _f(pump.get("motor_kw"), 2),
                    "c": _f(d.get("return_temp_c"), 0),
                },
            )
        )
        if d.get("legionella_risk"):
            out.append(s.format(K.wsLegionella, {"c": _f(d.get("return_temp_c"), 0)}))
    for tag in sorted(_m(hvac.get("water_heaters"))):
        w = _m(_m(hvac["water_heaters"])[tag])
        nfix = sum(int(v) for v in _m(w.get("fixtures")).values() if isinstance(v, (int, float)))
        out.append(
            s.format(
                K.wsWaterHeater,
                {
                    "tag": tag,
                    "n": nfix,
                    "col": w.get("column", ""),
                    "hourly": _f(w.get("hourly_demand_lph"), 1),
                    "df": _f(w.get("demand_factor"), 2),
                    "rec": _f(w.get("recovery_lph"), 1),
                    "sf": _f(w.get("storage_factor"), 2),
                    "st": _f(w.get("storage_required_l"), 1),
                    "tank": _f(w.get("tank_l"), 0),
                    "kwreq": _f(w.get("heating_kw_required"), 2),
                    "kw": _f(w.get("element_kw"), 1),
                    "ph": s(K.sysThreePhase) if int(w.get("phases") or 1) == 3 else s(K.sysSinglePhase),
                },
            )
        )

    # Daily demand (needs a known population) + domestic water reserve.
    daily = _flt(tr.get("daily_demand_l"))
    population = getattr(settings, "population", None) if settings is not None else None
    if daily is not None and population:
        lpp = daily / float(population)
        out.append(
            s.format(
                K.wsDailyDemand,
                {
                    "pop": int(population),
                    "lpd": _num(lpp),
                    "m3": _f(daily / 1000.0, 2),
                    "lps": _f(daily / 86400.0, 4),
                },
            )
        )
    elif daily is not None:
        out.append(
            _x(
                s,
                f"- Daily water demand: **{_f(daily / 1000.0, 2)} m3/day** ({_f(daily / 86400.0, 4)} L/s average)",
                f"- Kebutuhan air harian: **{_f(daily / 1000.0, 2)} m3/hari** (rata-rata {_f(daily / 86400.0, 4)} L/dtk)",
            )
        )
    wr = _m(tr.get("water_reserve"))
    stored = _flt(wr.get("stored_litres"))
    if wr and stored is not None:
        for t in _l(wr.get("tanks")):
            t = _m(t)
            cap = _flt(t.get("capacity_litres"))
            if cap is None:
                continue
            fire_l = float(_flt(t.get("fire_reserve_litres")) or 0.0)
            out.append(
                s.format(
                    K.wsReserveTank,
                    {
                        "tag": t.get("tank_id", ""),
                        "kind": s(K.wsTankKindRoof if t.get("roof") else K.wsTankKindGround),
                        "cap": format_tank_capacity(cap),
                        "fire": s.format(K.wsReserveFireShare, {"fire": _f(fire_l, 0)}) if fire_l > 0 else "",
                        "dom": format_tank_capacity(cap - fire_l),
                    },
                )
            )
        days = _flt(wr.get("days"))
        if days is None:
            dtxt = s(K.wsReserveNoDemand)
        elif days < 1:
            dtxt = s.format(K.wsReserveDaysHours, {"d": _f(days, 1), "h": _f(days * 24, 0)})
        else:
            dtxt = s.format(K.wsReserveDays, {"d": _f(days, 1)})
        out.append(s.format(K.wsReserveTotal, {"m3": format_tank_capacity(stored), "days": dtxt}))
    excl = [str(x) for x in _l(wr.get("excluded_tank_ids"))]
    if excl:
        out.append(s.format(K.wsReserveExcluded, {"n": len(excl), "tags": ", ".join(excl)}))
    # Auto-sized tank capacities (W-3): marked "(auto)".
    for tid in sorted(_m(tr.get("auto_tank_capacities_l"))):
        cap = _flt(_m(tr["auto_tank_capacities_l"])[tid])
        if cap is not None:
            out.append(
                _x(
                    s,
                    f"- Tank {tid}: capacity {format_tank_capacity(cap)} {k_auto_mark} (sized from daily demand)",
                    f"- Tangki {tid}: kapasitas {format_tank_capacity(cap)} {k_auto_mark} (dihitung dari kebutuhan harian)",
                )
            )
    for t in _l(tr.get("tank_fills")):
        t = _m(t)
        kind = s(K.wsTankKindRoof if t.get("roof") else K.wsTankKindGround)
        cap = _flt(t.get("capacity_litres"))
        q = _flt(t.get("fill_flow_lps"))
        hrs = float(_flt(t.get("refill_hours")) or 0.0)
        if q is None or cap is None:
            out.append(s.format(K.wsTankFillUnset, {"tag": t.get("tank_id", ""), "kind": kind, "h": _num(hrs)}))
        else:
            out.append(
                s.format(
                    K.wsTankFill,
                    {
                        "tag": t.get("tank_id", ""),
                        "kind": kind,
                        "cap": format_tank_capacity(cap),
                        "h": _num(hrs),
                        "lps": _f(q, 3),
                    },
                )
            )
    for c in _l(tr.get("mains_pressure_checks")):
        c = _m(c)
        out.append(
            s.format(
                K.wsMainsPressure,
                {
                    "meter": c.get("meter_id", ""),
                    "tank": c.get("tank_id", ""),
                    "avail": _f(c.get("available_m"), 1),
                    "req": _f(c.get("required_m"), 2),
                    "lift": _f(c.get("lift_m"), 2),
                    "fric": _f(c.get("friction_m"), 2),
                    "res": _f(c.get("inlet_residual_m"), 1),
                    "inlet": _f(c.get("inlet_head_m"), 2),
                    "lps": _f(c.get("flow_lps"), 3),
                    "verdict": s(K.verdictOk) if c.get("ok") else s(K.wsMainsShort),
                },
            )
        )
    if out:
        blocks.append(RptMarkdown("\n".join(out) + "\n\n"))
    return blocks


def _hydraulic_solve_blocks(
    s: ReportStrings, solve: Mapping[str, Any], building: Any
) -> list[RptBlock]:
    ws = _m(solve.get("water_solve"))
    if not ws:
        return []
    blocks: list[RptBlock] = [RptHeading(2, _x(s, "Hydraulic solve", "Solusi hidrolik"))]
    rows: list[tuple[str, str]] = []
    crit = ws.get("critical_node_id")
    delivered = _m(ws.get("delivered_kpa"))
    static = _m(ws.get("static_kpa"))
    friction = _m(ws.get("friction_kpa"))
    if crit:
        rows.append((_x(s, "Critical (index) terminal:", "Terminal kritis (indeks):"), f"**{crit}**"))
        if crit in delivered:
            rows.append(
                (
                    _x(s, "Delivered residual at critical terminal:", "Tekanan sisa di terminal kritis:"),
                    f"**{_f(delivered[crit], 0)} kPa**",
                )
            )
        if crit in static:
            rows.append((_x(s, "Static pressure at critical terminal:", "Tekanan statik di terminal kritis:"), f"{_f(static[crit], 0)} kPa"))
        if crit in friction:
            rows.append((_x(s, "Friction loss to critical terminal:", "Kehilangan gesek ke terminal kritis:"), f"{_f(friction[crit], 0)} kPa"))
    mn = _flt(ws.get("min_residual_kpa"))
    sni_min = _flt(ws.get("sni_minimum_residual_kpa"))
    if mn is not None:
        rows.append((_x(s, "Minimum residual (unboosted gravity):", "Tekanan sisa minimum (gravitasi tanpa booster):"), f"**{_f(mn, 0)} kPa**"))
    if sni_min is not None:
        rows.append((_x(s, "SNI minimum residual:", "Tekanan sisa minimum SNI:"), f"{_f(sni_min, 0)} kPa"))
    booster = _flt(ws.get("booster_head_required_m"))
    if booster is not None:
        rows.append((_x(s, "Booster head required:", "Head booster dibutuhkan:"), f"**{_f(booster, 1)} m**"))
    tank_z = _flt(ws.get("downfeed_tank_elevation_m"))
    if tank_z is not None and ws.get("gravity_downfeed_drawn"):
        rows.append((_x(s, "Downfeed tank elevation:", "Elevasi tangki downfeed:"), f"{_f(tank_z, 1)} m"))
    nterm = len(_l(ws.get("delivery_node_ids")))
    if nterm:
        rows.append((_x(s, "Delivery terminals solved:", "Terminal pengiriman terhitung:"), f"{nterm}"))
    if rows:
        blocks.append(RptKeyValue(rows))
    prv = _m(ws.get("prv_zones"))
    stat_rows = [_m(z) for z in _l(prv.get("zone_statics"))]
    if stat_rows:
        blocks.append(RptHeading(3, s(K.headingPressureZones)))
        blocks.append(
            RptTable(
                [s(K.tblZoneFloors), s(K.tblTopResidual), s(K.tblBottomStatic), s(K.tblWithinLimit)],
                [
                    [
                        _floor_range(building, int(z.get("bottom_floor_index", 0)), int(z.get("top_floor_index", 0))),
                        _f(z.get("top_residual_kpa"), 0),
                        _f(z.get("bottom_static_kpa"), 0),
                        s(K.verdictOk) if z.get("within_limit") else s(K.verdictOver),
                    ]
                    for z in stat_rows
                ],
                md_separator="| --- | ---: | ---: | --- |",
            )
        )
    return blocks


def _group_floors(floors: list[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for f in sorted(set(floors)):
        if out and f == out[-1][1] + 1:
            out[-1] = (out[-1][0], f)
        else:
            out.append((f, f))
    return out


def _fire_blocks(s: ReportStrings, solve: Mapping[str, Any], building: Any) -> list[RptBlock]:
    fire = _m(solve.get("fire"))
    if not fire:
        return []
    sp = _m(fire.get("sprinkler"))
    ra = _m(sp.get("remote_area"))
    st_all = _m(fire.get("standpipe"))
    st = _m(st_all.get("report")) or _m(st_all.get("advisory"))
    bases = [_m(b) for b in _l(st_all.get("system_bases"))]
    fpr = _m(fire.get("fire_pump_rating"))
    rating = _m(fpr.get("rating"))
    zones = _m(fire.get("fire_zones"))
    zone_lines = [_m(z) for z in _l(zones.get("zone_lines"))]
    break_checks = {int(_m(b).get("zone_number", -1)): _m(b) for b in _l(zones.get("break_tank_checks"))}
    reserves = [_m(r) for r in _l(fire.get("fire_tank_reserves"))]
    classes = _m(fire.get("fire_pressure_classes"))
    hose = _m(fire.get("prv_hose_valves"))
    if not (sp or st or rating or zone_lines or reserves or bases or classes or hose):
        return []

    rows: list[tuple[str, str]] = []
    if sp:
        demand = _flt(ra.get("remote_area_demand_lps")) if ra else None
        if demand is None:
            demand = float(_flt(sp.get("required_flow_lps")) or 0.0)
        rows.append(
            (
                s.format(K.fireSprinklerKey, {"hazard": fire_hazard_label(sp.get("hazard", fire.get("hazard", "")), s)}),
                s.format(K.fireSprinklerValue, {"lps": _f(demand, 1), "count": int(sp.get("sprinkler_count") or 0)}),
            )
        )
    if ra:
        verdict = (
            s(K.fireRemoteAreaVerdictGoverned)
            if ra.get("governed_by_minimum_pressure")
            else s(K.fireRemoteAreaVerdictOk)
        )
        rows.append(
            (
                s.format(K.fireRemoteAreaKey, {"k": _f(sp.get("k_factor"), 0)}),
                s.format(
                    K.fireRemoteAreaValue,
                    {
                        "lpm": _f(float(_flt(ra.get("remote_head_flow_lps")) or 0) * 60.0, 0),
                        "bar": _f(float(_flt(ra.get("remote_head_pressure_kpa")) or 0) / 100.0, 2),
                        "minbar": _f(float(_flt(ra.get("min_operating_pressure_kpa")) or 0) / 100.0, 2),
                        "fric": _f(ra.get("branch_line_friction_m"), 1),
                        "verdict": verdict,
                    },
                ),
            )
        )
    if st:
        rows.append(
            (
                s(K.fireStandpipeKey),
                s.format(
                    K.fireStandpipeValue,
                    {
                        "lps": _f(st.get("required_flow_lps"), 1),
                        "m": format_pump_head(float(_flt(st.get("pump_head_m")) or 0)),
                        "kw": _f(st.get("pump_shaft_kw"), 1),
                        "mm": round(float(_flt(st.get("min_riser_diameter_mm")) or 0)),
                    },
                ),
            )
        )

    def pump_value(r: Mapping[str, Any]) -> str:
        return s.format(
            K.firePumpValue,
            {
                "rated": _f(r.get("rated_flow_lps"), 1),
                "head": format_pump_head(float(_flt(r.get("rated_head_m")) or 0)),
                "churn": _f(_m(r.get("churn")).get("head_m"), 0),
                "overload": _f(_m(r.get("overload")).get("head_m"), 0),
                "motor": _f(r.get("selected_motor_kw"), 1),
                "verdict": s(K.firePumpVerdictOversized) if r.get("oversized") else s(K.firePumpVerdictWithin),
            },
        )

    if rating:
        des = s(K.firePumpStandby) if rating.get("designation") == "standby" else s(K.firePumpDuty)
        rows.append((s.format(K.firePumpKey, {"des": des}), pump_value(rating)))

    # Over-pressure systems (churn above the 350 psi single-zone maximum).
    over = [
        _m(x)
        for x in _l(classes.get("systems"))
        if (_flt(_m(x).get("churn_kpa")) or 0.0) > K_STANDPIPE_MAX_SYSTEM_PRESSURE_KPA
    ]
    for o in over:
        share = _flt(o.get("friction_share"))
        rows.append(
            (
                s.format(K.fireOverPressureSystemKey, {"tag": o.get("pump_id", "")})
                if len(over) >= 2
                else s(K.fireOverPressureKey),
                s.format(
                    K.fireStandpipeOverPressureValue,
                    {
                        "churn": _f(o.get("churn_kpa"), 0),
                        "limit": _f(K_STANDPIPE_MAX_SYSTEM_PRESSURE_KPA, 0),
                        "share": s.format(K.fireOverPressureShare, {"pct": _f(share * 100, 0)})
                        if share is not None
                        else "",
                    },
                ),
            )
        )
    for c in _l(classes.get("systems")):
        c = _m(c)
        cls = str(c.get("pressure_class", ""))
        m = re.fullmatch(r"pn(\d+)", cls.lower())
        label = f"PN{m.group(1)}" if m else cls
        rows.append(
            (
                s.format(K.firePressureClassKey, {"tag": c.get("pump_id", "")}),
                s.format(K.firePressureClassValue, {"cls": label, "churn": _f(c.get("churn_kpa"), 0)}),
            )
        )

    # Hose outlets above NFPA 14 limits, grouped into contiguous floor ranges.
    static_floors: list[int] = []
    resid_floors: list[int] = []
    smax: dict[int, float] = {}
    smin: dict[int, float] = {}
    rmax: dict[int, float] = {}
    rmin: dict[int, float] = {}
    for hv in hose.values():
        hv = _m(hv)
        fi = int(hv.get("floor_index", 0))
        if hv.get("over_static"):
            static_floors.append(fi)
            smax[fi] = float(_flt(hv.get("static_kpa")) or 0)
        if hv.get("over_residual") and hv.get("hose_station"):
            resid_floors.append(fi)
            rmax[fi] = float(_flt(hv.get("residual_kpa")) or 0)
    for (lo, hi) in _group_floors(static_floors):
        vals = [smax[f] for f in range(lo, hi + 1) if f in smax]
        rows.append(
            (
                s.format(K.fireOutletStaticKey, {"tag": "HYD", "floors": _floor_range(building, lo, hi)}),
                s.format(
                    K.fireOutletStaticValue,
                    {
                        "max": _f(max(vals), 0),
                        "min": _f(min(vals), 0),
                        "limit": _f(K_HOSE_STATIC_LIMIT_KPA, 0),
                    },
                ),
            )
        )
    for (lo, hi) in _group_floors(resid_floors):
        vals = [rmax[f] for f in range(lo, hi + 1) if f in rmax]
        rows.append(
            (
                s.format(K.fireHoseStationResidualKey, {"tag": "HYD", "floors": _floor_range(building, lo, hi)}),
                s.format(
                    K.fireHoseStationResidualValue,
                    {
                        "max": _f(max(vals), 0),
                        "min": _f(min(vals), 0),
                        "limit": _f(K_HOSE_RESIDUAL_LIMIT_KPA, 0),
                    },
                ),
            )
        )

    # Fire tank reserves.
    def tank_verdict(cap: float | None, need: float) -> str:
        if cap is None:
            return ""
        return s(K.fireTankReserveShort) if cap + 1e-9 < need else s(K.fireTankReserveOk)

    for t in reserves:
        need = float(_flt(t.get("required_litres")) or 0.0)
        cap = _flt(t.get("capacity_litres"))
        rows.append(
            (
                s.format(K.fireTankReserveKey, {"tank": t.get("tank_id", "")}),
                s.format(
                    K.fireTankReserveValue,
                    {
                        "flow": _f(t.get("rated_flow_lps"), 2),
                        "min": _f(t.get("duration_min"), 0),
                        "need": _f(need, 0),
                        "m3": _f(need / 1000.0, 1),
                        "cap": s(K.fireTankReserveUnset) if cap is None else format_tank_capacity(cap),
                        "verdict": tank_verdict(cap, need),
                    },
                ),
            )
        )

    # Per drawn fire system pumps / gravity / dry.
    pumped = [b for b in bases if b.get("rating") and not b.get("gravity_fed") and not b.get("dry")]
    if len(pumped) >= 2 or (not rating and pumped):
        for b in pumped:
            sysname = s(
                K.fireSystemTransfer
                if b.get("transfer")
                else K.fireSystemSprinkler
                if b.get("sprinkler_only")
                else K.fireSystemStandpipe
            )
            rows.append(
                (
                    s.format(K.fireSystemPumpKey, {"tag": b.get("duty_pump_id", ""), "system": sysname}),
                    pump_value(_m(b.get("rating"))),
                )
            )

    # Designed fire zones.
    for z in zone_lines:
        n = int(z.get("zone_number", 0))
        lo, hi = int(z.get("low_floor", 0)), int(z.get("high_floor", 0))
        churn = float(_flt(z.get("churn_kpa")) or 0.0)
        cls = str(z.get("pressure_class", ""))
        mcls = re.fullmatch(r"pn(\d+)", cls.lower())
        rows.append(
            (
                s.format(K.fireZoneKey, {"n": n, "floors": _floor_range(building, lo, hi)}),
                s.format(
                    K.fireZoneValue,
                    {
                        "tag": z.get("duty_pump_id", ""),
                        "lps": _f(z.get("flow_lps"), 2),
                        "head": format_pump_head(float(_flt(z.get("head_m")) or 0)),
                        "motor": _f(z.get("motor_kw"), 1),
                        "churn": _f(churn, 0),
                        "psi": _f(churn / 6.894757, 0),
                        "cls": f"PN{mcls.group(1)}" if mcls else cls,
                    },
                ),
            )
        )
        bt = break_checks.get(n)
        if bt:
            need = float(_flt(bt.get("required_litres")) or 0.0)
            cap = _flt(bt.get("capacity_litres"))
            fill_mm = _flt(bt.get("fill_pipe_mm"))
            rows.append(
                (
                    s.format(K.fireZoneBreakTankKey, {"n": n, "tank": bt.get("tank_id", "")}),
                    s.format(
                        K.fireZoneBreakTankValue,
                        {
                            "flow": _f(z.get("flow_lps"), 2),
                            "min": _f(bt.get("duration_min"), 0),
                            "need": _f(need, 0),
                            "cap": s(K.fireTankReserveUnset) if cap is None else format_tank_capacity(cap),
                            "verdict": tank_verdict(cap, need),
                            "fill": s.format(
                                K.fireZoneFillPipe,
                                {"lps": _f(bt.get("fill_flow_lps"), 2), "mm": round(fill_mm)},
                            )
                            if fill_mm is not None
                            else "",
                        },
                    ),
                )
            )

    for b in bases:
        if b.get("gravity_fed") and not b.get("dry"):
            avail = _flt(b.get("available_m"))
            need = _flt(b.get("required_m") if b.get("required_m") is not None else b.get("head_m"))
            if avail is None or need is None:
                continue
            rows.append(
                (
                    s.format(
                        K.fireGravityKey,
                        {"system": s(K.fireSystemSprinkler if b.get("sprinkler_only") else K.fireSystemStandpipe)},
                    ),
                    s.format(
                        K.fireGravityValue,
                        {
                            "lps": _f(b.get("flow_lps"), 1),
                            "avail": _f(max(avail, 0.0), 1),
                            "need": _f(need, 1),
                            "verdict": s(K.fireGravityShort if avail < need - 1e-9 else K.fireGravityOk),
                        },
                    ),
                )
            )
        elif b.get("dry"):
            head = float(_flt(b.get("head_m")) or 0.0)
            rows.append(
                (
                    s.format(
                        K.fireDryKey,
                        {"system": s(K.fireSystemSprinkler if b.get("sprinkler_only") else K.fireSystemStandpipe)},
                    ),
                    s.format(
                        K.fireDryValue,
                        {"lps": _f(b.get("flow_lps"), 1), "m": _f(head, 1), "kpa": _f(head * 9.81, 0)},
                    ),
                )
            )

    # Jockey pumps (one per zone when zoned, else the governing rating's).
    if len(zone_lines) > 1 and all(_flt(z.get("jockey_flow_lps")) is not None for z in zone_lines):
        for z in zone_lines:
            rows.append(
                (
                    s.format(K.fireZoneJockeyKey, {"n": int(z.get("zone_number", 0))}),
                    s.format(
                        K.fireJockeyValue,
                        {
                            "lps": _f(z.get("jockey_flow_lps"), 2),
                            "m": format_pump_head(float(_flt(z.get("jockey_head_m")) or 0)),
                            "standby": s(K.fireJockeyStandby) if z.get("jockey_standby") else "",
                        },
                    ),
                )
            )
    elif rating and _flt(rating.get("jockey_flow_lps")) is not None:
        rows.append(
            (
                s(K.fireJockeyKey),
                s.format(
                    K.fireJockeyValue,
                    {
                        "lps": _f(rating.get("jockey_flow_lps"), 2),
                        "m": format_pump_head(float(_flt(rating.get("jockey_head_m")) or 0)),
                        "standby": s(K.fireJockeyStandby) if rating.get("standby_recommended") else "",
                    },
                ),
            )
        )

    blocks: list[RptBlock] = [RptHeading(2, s(K.headingFireProtection))]
    if rows:
        blocks.append(RptKeyValue(rows))
    enlarged = [str(e) for e in _l(fire.get("sprinkler_feed_enlarged_edge_ids"))]
    if enlarged:
        blocks.append(
            RptNote(
                _x(
                    s,
                    f"_Sprinkler feed mains enlarged to hold the head-pressure floor: {', '.join(enlarged)}._",
                    f"_Pipa induk umpan sprinkler diperbesar untuk menjaga tekanan minimum kepala: {', '.join(enlarged)}._",
                )
                + "\n\n"
            )
        )
    return blocks


def _hvac_blocks(s: ReportStrings, solve: Mapping[str, Any]) -> list[RptBlock]:
    hv = _m(solve.get("hvac_and_hw"))
    if not hv:
        return []
    rooms = [_m(r) for r in _l(hv.get("room_air"))]
    cooling = _m(_m(hv.get("cooling_load")).get("rooms"))
    fan = _m(hv.get("fan_duty"))
    ds = _m(hv.get("duct_static"))
    blocks: list[RptBlock] = []

    primary = _m(fan.get("primary_duct_fan"))
    supply_roots = _m(fan.get("supply_by_root"))
    exhaust_roots = _m(fan.get("exhaust_by_root"))
    exhaust = _m(fan.get("primary_exhaust_fan"))

    if rooms or primary or exhaust or supply_roots:
        blocks.append(RptHeading(2, s(K.headingHvac)))

    # ── Room air + cooling ────────────────────────────────────────────
    if rooms:
        blocks.append(RptHeading(3, s(K.headingRoomAirCooling)))
        table: list[list[str]] = []
        for r in rooms:
            sz = _m(r.get("sizing"))
            cl = _m(cooling.get(r.get("room_id")))
            watts = _flt(cl.get("watts"))
            duty = _m(sz.get("equipment_duty")) or _m(_m(r.get("headline")).get("duty"))
            duty_txt = (
                f"{_f(duty.get('airflow_lps'), 0)} L/s · {_f(duty.get('total_static_pa'), 0)} Pa · {_f(duty.get('motor_kw'), 2)} kW"
                if duty
                else _DASH
            )
            pk = _flt(cl.get("recommended_pk"))
            table.append(
                [
                    str(r.get("name") or r.get("room_id") or ""),
                    _f(r.get("net_area_m2") if r.get("net_area_m2") is not None else r.get("area_m2"), 1),
                    _f(r.get("effective_ach"), 1),
                    _f(sz.get("airflow_lps"), 0),
                    _f(watts / 1000.0, 1) if watts is not None else _DASH,
                    _f(pk, 1) if pk is not None else _DASH,
                    duty_txt,
                ]
            )
        blocks.append(
            RptTable(
                [s(K.tblRoom), s(K.tblAreaM2), s(K.tblAch), s(K.tblAirflowLps), s(K.tblCoolingKw), s(K.tblCoolingPk), s(K.tblEquipmentDuty)],
                table,
                md_separator="| --- | ---: | ---: | ---: | ---: | ---: | --- |",
            )
        )

    # ── Fans + ducts ──────────────────────────────────────────────────
    def unit_row(tag: str, d: Mapping[str, Any]) -> tuple[str, str]:
        return (
            f"{tag}:",
            s.format(
                K.hvacFanUnitValue,
                {
                    "lps": _f(d.get("airflow_lps"), 0),
                    "pa": _f(d.get("total_static_pa"), 0),
                    "kw": _f(d.get("motor_kw"), 2),
                },
            ),
        )

    fan_rows: list[tuple[str, str]] = []
    if len(supply_roots) >= 2:
        fan_rows.extend(unit_row(t, _m(supply_roots[t])) for t in sorted(supply_roots))
    elif primary:
        fan_rows.append((s(K.hvacTrunkAirflow), f"**{_f(primary.get('airflow_lps'), 0)} L/s**"))
        fan_rows.append((s(K.hvacFanStatic), f"**{_f(primary.get('total_static_pa'), 0)} Pa**"))
        fan_rows.append((s(K.hvacFanMotor), f"**{_f(primary.get('motor_kw'), 2)} kW**"))
    bal = _m(ds.get("air_balance"))
    ret = float(_flt(bal.get("return_lps")) or 0.0)
    if ret > 0:
        fan_rows.append(
            (
                s(K.hvacAirBalance),
                s.format(
                    K.hvacAirBalanceValue,
                    {"sup": _f(bal.get("supply_lps"), 0), "ret": _f(ret, 0)},
                ),
            )
        )
    if fan_rows:
        blocks.append(RptKeyValue(fan_rows))
    ex_rows: list[tuple[str, str]] = []
    if len(exhaust_roots) >= 2:
        ex_rows.extend(unit_row(t, _m(exhaust_roots[t])) for t in sorted(exhaust_roots))
    elif exhaust:
        ex_rows.append((s(K.hvacExhaustAirflow), f"**{_f(exhaust.get('airflow_lps'), 0)} L/s**"))
        ex_rows.append((s(K.hvacExhaustStatic), f"**{_f(exhaust.get('total_static_pa'), 0)} Pa**"))
        ex_rows.append((s(K.hvacExhaustMotor), f"**{_f(exhaust.get('motor_kw'), 2)} kW**"))
    if ex_rows:
        blocks.append(RptKeyValue(ex_rows))

    sys_rows: list[list[str]] = []
    for svc in ("duct", "returnAir", "exhaust"):
        for sysd in _l(_m(ds.get("systems_by_service")).get(svc)):
            sysd = _m(sysd)
            sys_rows.append(
                [
                    _svc(svc, s),
                    str(sysd.get("fan_node_id", "")),
                    _f(sysd.get("trunk_lps"), 0),
                    _f(sysd.get("stat_pa"), 0),
                    _f(sysd.get("intake_pa"), 0),
                ]
            )
    if sys_rows:
        blocks.append(RptHeading(3, _x(s, "Duct systems", "Sistem saluran udara")))
        blocks.append(
            RptTable(
                [
                    s(K.tblService),
                    _x(s, "Fan / root", "Fan / akar"),
                    _x(s, "Trunk (L/s)", "Trunk (L/dtk)"),
                    _x(s, "Index static (Pa)", "Statik indeks (Pa)"),
                    _x(s, "Intake (Pa)", "Intake (Pa)"),
                ],
                sys_rows,
                md_separator="| --- | --- | ---: | ---: | ---: |",
            )
        )
    over = [str(i) for i in _l(ds.get("air_over_capacity_ids"))]
    if over:
        blocks.append(
            RptNote(
                _x(s, f"_Air segments over velocity capacity: {', '.join(over)}._", f"_Segmen udara melebihi kapasitas kecepatan: {', '.join(over)}._")
                + "\n\n"
            )
        )
    return blocks


def _edge_size_label(e: Mapping[str, Any], service: str) -> str:
    w, h = _flt(e.get("width_mm")), _flt(e.get("height_mm"))
    if w is not None and h is not None:
        return f"{round(w)}x{round(h)}"
    d = round(float(_flt(e.get("diameter_mm")) or 0))
    return f"Ø{d}" if service in _AIR_SERVICES else f"DN{d}"


def _drainage_blocks(
    s: ReportStrings, solve: Mapping[str, Any], settings: Any
) -> list[RptBlock]:
    sizing = _m(solve.get("edge_sizing"))
    lengths = _m(solve.get("edge_lengths_m"))
    fus = _m(solve.get("edge_fixture_units"))
    rows: list[list[str]] = []
    for svc in ("drainage", "vent", "rainwater"):
        ids = sorted(i for i, e in sizing.items() if _raw(_m(e).get("service")) == svc)
        if not ids:
            continue
        diam = [float(_flt(_m(sizing[i]).get("diameter_mm")) or 0.0) for i in ids]
        total_len = sum(float(_flt(lengths.get(i)) or 0.0) for i in ids)
        max_fu = max((float(_flt(fus.get(i)) or 0.0) for i in ids), default=0.0)
        raised = sum(1 for i in ids if _m(sizing[i]).get("stack_raised_for_branch"))
        bad_clean = sum(1 for i in ids if _m(sizing[i]).get("self_cleansing_ok") is False)
        below_min = sum(1 for i in ids if _m(sizing[i]).get("below_code_minimum"))
        over = sum(1 for i in ids if _m(sizing[i]).get("over_capacity"))
        flags = []
        if raised:
            flags.append(_x(s, f"{raised} stack(s) raised to branch", f"{raised} stack dinaikkan mengikuti cabang"))
        if bad_clean:
            flags.append(_x(s, f"{bad_clean} not self-cleansing", f"{bad_clean} tidak self-cleansing"))
        if below_min:
            flags.append(_x(s, f"{below_min} below code minimum", f"{below_min} di bawah minimum kode"))
        if over:
            flags.append(_x(s, f"{over} over capacity", f"{over} melebihi kapasitas"))
        rows.append(
            [
                _svc(svc, s),
                str(len(ids)),
                f"DN{round(min(diam))}–DN{round(max(diam))}" if diam else _DASH,
                _f(total_len, 1),
                _f(max_fu, 1) if svc != "rainwater" else _DASH,
                "; ".join(flags) if flags else s(K.verdictOk),
            ]
        )
    blocks: list[RptBlock] = [RptHeading(2, s(K.headingDrainageVentStorm))]
    if rows:
        blocks.append(
            RptTable(
                [
                    s(K.tblService),
                    s(K.tblSegments),
                    s(K.tblSize),
                    s(K.tblLengthM),
                    _x(s, "Max FU", "FU maks"),
                    _x(s, "Checks", "Pemeriksaan"),
                ],
                rows,
                md_separator="| --- | ---: | --- | ---: | ---: | --- |",
            )
        )
    if settings is not None:
        blocks.append(RptHeading(3, s(K.headingStorm)))
        blocks.append(
            RptKeyValue(
                [
                    (
                        s(K.stormRainfall),
                        s.format(K.stormRainfallValue, {"mm": _f(settings.rainfall_mm_per_hr, 0)}),
                    ),
                    (
                        s(K.stormRunoffC),
                        s.format(K.stormRunoffCValue, {"c": _f(settings.runoff_coefficient_storm, 2)}),
                    ),
                ]
            )
        )
    return blocks if rows or settings is not None else []


def _bom_blocks(s: ReportStrings, solve: Mapping[str, Any]) -> list[RptBlock]:
    bom = _m(solve.get("bom"))
    blocks: list[RptBlock] = []
    lines = [_m(x) for x in _l(bom.get("mechanical_bom"))]
    if lines:
        any_manual = any(x.get("manual") for x in lines)
        blocks.append(RptHeading(2, s(K.headingBom)))
        rows = []
        for ln in lines:
            svc = _raw(ln.get("service"))
            size = _edge_size_label(ln, svc)
            if ln.get("manual"):
                size += " *"
            pc = str(ln.get("pressure_class") or "")
            mat = str(ln.get("material") or "")
            rows.append(
                [
                    _svc(svc, s),
                    s(K.bomRiser) if _raw(ln.get("kind")) == "riser" else s(K.bomRun),
                    str(ln.get("tag") or ""),
                    size,
                    f"{mat} {pc}".strip(),
                    _f(ln.get("length_m"), 1),
                    str(ln.get("segment_count", "")),
                ]
            )
        blocks.append(
            RptTable(
                [s(K.tblService), s(K.tblType), s(K.tblTag), s(K.tblSize), s(K.tblMaterial), s(K.tblLengthM), s(K.tblSegments)],
                rows,
                md_separator="| --- | --- | --- | --- | --- | ---: | ---: |",
            )
        )
        if any_manual:
            blocks.append(RptParagraph(_x(s, "Sizes marked * were manually overridden.", "Ukuran bertanda * diatur secara manual.")))
    fits = [_m(x) for x in _l(bom.get("fittings_bom"))]
    if fits:
        blocks.append(RptHeading(3, s(K.headingFittings)))
        blocks.append(
            RptTable(
                [s(K.tblService), s(K.tblFitting), s(K.tblSize), s(K.tblCount)],
                [
                    [
                        _svc(f.get("service"), s),
                        fitting_type_label(str(f.get("type", "")), s),
                        _edge_size_label(f, _raw(f.get("service"))),
                        str(f.get("count", "")),
                    ]
                    for f in fits
                ],
                md_separator="| --- | --- | --- | ---: |",
            )
        )
    return blocks


def _run_schedule_blocks(
    s: ReportStrings, solve: Mapping[str, Any], net: Network | None, building: Any
) -> list[RptBlock]:
    sizing = _m(solve.get("edge_sizing"))
    if not sizing:
        return []
    lengths = _m(solve.get("edge_lengths_m"))
    fus = _m(solve.get("edge_fixture_units"))
    tags: dict[str, str] = {}
    order: dict[str, tuple[int, int, int]] = {}
    if isinstance(net, Network):
        try:
            from .riser_tags import element_tags

            tags = element_tags(net, building=building)
        except Exception:
            tags = {}
        for idx, e in enumerate(net.edges):
            sv = _raw(e.service)
            order[e.id] = (
                _SERVICE_ORDER.index(sv) if sv in _SERVICE_ORDER else 99,
                _KIND_ORDER.index(_raw(e.kind)) if _raw(e.kind) in _KIND_ORDER else 99,
                idx,
            )
    ids = sorted(
        sizing,
        key=lambda i: order.get(
            i,
            (
                _SERVICE_ORDER.index(_raw(_m(sizing[i]).get("service"))) if _raw(_m(sizing[i]).get("service")) in _SERVICE_ORDER else 99,
                _KIND_ORDER.index(_raw(_m(sizing[i]).get("kind"))) if _raw(_m(sizing[i]).get("kind")) in _KIND_ORDER else 99,
                10**9,
            ),
        )
        + (i,),
    )
    rows: list[list[str]] = []
    raised: list[str] = []
    for i in ids:
        e = _m(sizing[i])
        svc, kind = _raw(e.get("service")), _raw(e.get("kind"))
        fu = _flt(fus.get(i))
        flow = float(_flt(e.get("flow_lps")) or 0.0)
        vel = float(_flt(e.get("velocity_mps")) or 0.0)
        if svc == "drainage" and kind == "riser":
            vel = 0.0
        tag = tags.get(i, "")
        if e.get("stack_raised_for_branch"):
            raised.append(tag or _edge_size_label(e, svc))
        rows.append(
            [
                _svc(svc, s),
                s(K.bomRiser) if kind == "riser" else s(K.bomRun),
                tag,
                _edge_size_label(e, svc),
                _DASH if fu is None else _f(fu, 1),
                _f(flow, 2) if flow >= 0.005 else _DASH,
                _f(vel, 2) if vel > 0 else _DASH,
                _f(lengths.get(i), 1),
            ]
        )
    blocks: list[RptBlock] = [
        RptHeading(2, s(K.headingRunSchedule)),
        RptTable(
            [s(K.tblService), s(K.tblType), s(K.tblTag), s(K.tblSize), s(K.tblFixtureUnits), s(K.tblFlowLps), s(K.tblVelocityMs), s(K.tblLengthM)],
            rows,
            md_separator="| --- | --- | --- | --- | ---: | ---: | ---: | ---: |",
        ),
    ]
    if raised:
        blocks.append(RptNote(s.format(K.runScheduleStackRaised, {"tags": ", ".join(raised)}) + "\n"))
    return blocks


# ── public API ──────────────────────────────────────────────────────────────


def build_calc_report_blocks(
    doc: Any,
    solve_result: Any = None,
    *,
    lang: str | ReportLocale | None = None,
    date: str | None = None,
    design_issues: Sequence[Any] | None = None,
    acknowledged_issues: Sequence[Any] | None = None,
    compliance: Any = None,
    revisions: Sequence[Revision] | None = None,
    include_run_schedule: bool = True,
) -> list[RptBlock]:
    """Build the unified M+E+P+Fire calculation report as neutral report blocks.

    ``doc`` is a ``ProjectDocument`` (or decoded ``.mechx`` dict); ``solve_result``
    a ``MepSolveResult`` / its ``to_dict()`` / the oracle-shaped dict (``None``
    ⇒ try ``orchestrator.solver.solve_project``, else a document-only report).
    """
    doc = _doc_object(doc)
    solve = _solve_dict(doc, solve_result)
    settings = getattr(doc, "settings", None)
    building = getattr(doc, "building", None)
    net = getattr(doc, "network", None)
    if isinstance(doc, Network):
        net, building, settings = doc, None, None

    if lang is None:
        dl = getattr(getattr(settings, "document_control", None), "drawing_language", None)
        lang = dl if dl is not None else ReportLocale.bilingual
    s = ReportStrings(lang)
    when = date or _dt.date.today().isoformat()
    name = getattr(doc, "project_name", None) or s(K.untitledProject)
    raw_pid = (
        solve.get("standards_profile")
        or getattr(solve_result, "standards_profile", None)
        or getattr(settings, "standards_profile", None)
        or (
            doc.get("settings", {}).get("standardsProfile")
            if isinstance(doc, Mapping) and isinstance(doc.get("settings"), Mapping)
            else None
        )
        or "sni_puil"
    )
    bundle = get_standards_bundle(str(raw_pid))
    mech_prof = bundle.plumbing
    elec_prof = bundle.electrical
    mech_label = (
        f"**{mech_prof.name} (SNI 8153 / SNI 03-6572)**"
        if bundle.profile_id == "sni_puil"
        else f"**{mech_prof.name} / {bundle.ventilation.name}**"
    )

    blocks: list[RptBlock] = [
        RptHeading(1, s.format(K.mepTitle, {"name": name})),
        RptParagraph(s.format(K.mepGenerated, {"date": when})),
        RptParagraph(s(K.mepUnifiedIntro)),
        RptKeyValue(
            [
                (s(K.mepMechStandard), mech_label),
                (s(K.mepElecStandard), f"**{elec_prof.name}**"),
            ]
        ),
        RptParagraph(s.format(K.calcStandardsBasis, {"name": mech_prof.name})),
    ]
    if settings is not None:
        blocks.extend(_document_control_block(settings, s))
    revs = list(revisions) if revisions is not None else list(
        getattr(getattr(settings, "document_control", None), "revisions", None) or getattr(settings, "revisions", None) or []
    )
    blocks.extend(_revision_blocks(revs, s))

    blocks.append(RptHeading(2, s(K.headingDesignBasis)))
    blocks.append(_design_basis_block(s, doc, settings, building, solve))

    comp = compliance if compliance is not None else solve.get("compliance")
    blocks.extend(_compliance_blocks(s, comp, when))

    # ── Mechanical / plumbing / fire ──────────────────────────────────
    mech: list[RptBlock] = []
    mech.extend(_building_blocks(s, building))
    mech.extend(_water_supply_blocks(s, solve, building, settings))
    mech.extend(_hydraulic_solve_blocks(s, solve, building))
    if solve.get("edge_sizing") or settings is not None:
        mech.extend(_drainage_blocks(s, solve, settings))
    mech.extend(_fire_blocks(s, solve, building))
    mech.extend(_hvac_blocks(s, solve))
    mech.extend(_bom_blocks(s, solve))
    if include_run_schedule:
        mech.extend(_run_schedule_blocks(s, solve, net if isinstance(net, Network) else None, building))
    if mech:
        blocks.append(RptHeading(1, s(K.mepHeadingMechPlumb1)))
        blocks.extend(mech)
        blocks.append(RptMarkdown("\n"))

    # ── Electrical ────────────────────────────────────────────────────
    try:
        raw_proj, solved_elec = extract_solved_electrical_dict(doc, solve)
    except Exception:
        raw_proj, solved_elec = {}, {}
    elec = build_electrical_body_blocks_from_dicts(
        raw_proj, solved_elec, s, include_design_basis=True, include_unverified=False
    )
    if elec:
        blocks.append(RptHeading(1, s(K.mepHeadingElectrical)))
        blocks.extend(elec)
        blocks.append(RptMarkdown("\n"))

    # ── Honesty sections ──────────────────────────────────────────────
    blocks.append(RptHeading(1, _x(s, "Provenance & review", "Asal-usul & tinjauan")))
    blocks.extend(unverified_standards_blocks(s, profile_id=bundle.profile_id))
    issues = design_issues if design_issues is not None else _l(solve.get("design_issues"))
    acks = _ack_list(
        acknowledged_issues
        if acknowledged_issues is not None
        else getattr(settings, "acknowledged_issues", None)
    )
    blocks.extend(
        design_issues_blocks(
            s,
            issues,
            acks,
            building=building,
            sheet_floors=getattr(doc, "sheet_floors", None),
        )
    )

    blocks.append(RptMarkdown("---\n"))
    blocks.append(RptNote(s(K.calcClosingNote)))
    return blocks


def build_calc_report(
    doc: Any,
    solve_result: Any = None,
    *,
    lang: str | ReportLocale | None = None,
    date: str | None = None,
    **kwargs: Any,
) -> str:
    """Render the unified M+E+P+Fire calculation report to Markdown.

    ``lang`` is ``"en"``, ``"id"`` or ``"bilingual"`` (default: the document's
    drawing language, which defaults to bilingual).
    """
    return render_rpt_markdown(
        build_calc_report_blocks(doc, solve_result, lang=lang, date=date, **kwargs)
    )


generate_calc_report = build_calc_report

export_camel_aliases(globals())
