"""Unified Design Issues & Compliance roll-up aggregator.

Ported verbatim from:
- lib/store/design_issues_store.dart
- lib/store/compliance_store.dart
- lib/ui/strings/app_strings.dart (EN/ID issue & compliance templates)
- packages/mechx_engine/lib/geometry/run_straighten.dart (off_square_run_ids)
- packages/mechx_engine/lib/report/plan_symbols.dart (equipment_node_tags)
- packages/mechx_engine/lib/report/riser_tags.dart (drainage_stack_bases_lacking_cleanout)
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal, ROUND_HALF_UP
import math
import re
from typing import TYPE_CHECKING, Any

from ..document.schema import CoolingLoadMethod, IssueAck, RoomArea, Sheet
from ..geometry.calibration import ScaleCalibration
from ..network.connectivity import (
    is_self_contained_ac_unit,
    network_connectivity_defects,
    network_element_defects,
)
from ..network.network import (
    EdgeKind,
    FlowRegime,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    edge_blocks_export_as_zero_length,
    is_delivery_fixture,
    is_supply_air_terminal,
    natural_id_compare,
    node_elevation,
)
from ..network.run_chain import chain_head_by_edge, compare_runs_geometrically
from ..sizing._ns_check_valves import CheckValveAmbiguity
from ..sizing._types import DartStrEnum, dual_dataclass, dual_kwargs, export_camel_aliases
from ..sizing.air_velocity import VelocityBandVerdict
from ..sizing.cooling_load import room_cooling_check, standard_ac_capacities
from ..sizing.drainage_advisory import DrainageAdvisoryKind
from ..sizing.fire_index_friction import fire_pumps_drawn_backwards, movers_drawn_backwards
from ..sizing.fire_pump_rating import k_standpipe_max_system_pressure_kpa
from ..sizing.fire_water_reserve import FireTankVerdict
from ..sizing.standpipe_outlet_pressure import k_standpipe_prv_set_residual_kpa
from ..standards.profile import StandardValue, VerificationStatus
from ..standards.puil import PuilProfile
from ..standards.sni import SniProfile
from ..standards.ventilation import SniVentilationProfile
from ..units import FlowRate

if TYPE_CHECKING:
    from .project_solver import MepSolveResult


def _dart_fixed(val: float, decimals: int) -> str:
    """Match Dart double.toStringAsFixed(decimals) (half away from zero)."""
    if val == 0.0:
        val = 0.0
    q = Decimal(10) ** -decimals if decimals > 0 else Decimal(1)
    return str(Decimal(str(val)).quantize(q, rounding=ROUND_HALF_UP))


def plural(count: int, singular: str, many: str) -> str:
    return singular if count == 1 else many


def plural_count(count: int, singular: str, many: str) -> str:
    return f"{count} {plural(count, singular, many)}"


# ── Pure engine helpers referenced by Design Issues ─────────────────────────

k_straighten_min_leg_m: float = 0.10
k_straighten_min_leg_px: float = 4.0
_K_SQUARE_REL: float = 1e-9


class RunSquareness(DartStrEnum):
    axis = "axis"
    diagonal45 = "diagonal45"
    offSquare = "offSquare"
    degenerate = "degenerate"


@dual_kwargs
def straighten_min_leg_px(calibration: ScaleCalibration | None) -> float:
    """Minimum leg of a sheet in pixels (`geometry/run_straighten.dart`)."""
    if calibration is None or not (calibration.meters_per_pixel > 0.0):
        return k_straighten_min_leg_px
    return k_straighten_min_leg_m / calibration.meters_per_pixel


@dual_kwargs
def run_squareness(e: NetEdge, net: Network) -> RunSquareness:
    if e.kind != EdgeKind.run:
        return RunSquareness.degenerate
    a = net.node_by_id(e.from_id)
    b = net.node_by_id(e.to_id)
    if a is None or b is None:
        return RunSquareness.degenerate
    if a.sheet_id != b.sheet_id or a.floor_index != b.floor_index:
        return RunSquareness.degenerate
    dx = abs(b.x - a.x)
    dy = abs(b.y - a.y)
    length = math.hypot(dx, dy)
    if not (length > 0.0):
        return RunSquareness.degenerate
    tol = _K_SQUARE_REL * length
    if dx <= tol or dy <= tol:
        return RunSquareness.axis
    if abs(dx - dy) <= tol:
        return RunSquareness.diagonal45
    return RunSquareness.offSquare


def _shorter_offset(e: NetEdge, net: Network) -> float:
    a = net.node_by_id(e.from_id)
    b = net.node_by_id(e.to_id)
    if a is None or b is None:
        return 0.0
    return min(abs(b.x - a.x), abs(b.y - a.y))


@dual_kwargs
def off_square_run_ids(
    net: Network,
    *,
    within: set[str] | frozenset[str] | None = None,
    min_leg_px_of: Callable[[str], float] | None = None,
) -> list[str]:
    """Ids of off-square runs in network edge order (`geometry/run_straighten.dart`)."""
    out: list[str] = []
    for e in net.edges:
        if within is not None and e.id not in within:
            continue
        if run_squareness(e, net) != RunSquareness.offSquare:
            continue
        if min_leg_px_of is not None:
            from_node = net.node_by_id(e.from_id)
            assert from_node is not None
            if _shorter_offset(e, net) < min_leg_px_of(from_node.sheet_id):
                continue
        out.append(e.id)
    return out


_TRAILING_DIGITS_RE = re.compile(r"(\d+)$")


@dual_kwargs
def equipment_tag_prefix(c: NodeComponent | None) -> str | None:
    """Equipment-tag prefix (`report/plan_symbols.dart`)."""
    if c in (NodeComponent.pump, NodeComponent.boosterSet):
        return "P"
    if c in (NodeComponent.roofTank, NodeComponent.groundTank):
        return "TK"
    if c == NodeComponent.ahu:
        return "AHU"
    if c == NodeComponent.fcu:
        return "FCU"
    if c in (NodeComponent.supplyFan, NodeComponent.exhaustFan):
        return "F"
    if c in (NodeComponent.acCassette, NodeComponent.acSplitWall, NodeComponent.acDucted):
        return "AC"
    if c == NodeComponent.waterHeater:
        return "WH"
    return None


def _node_id_ordinal(node_id: str) -> int | None:
    m = _TRAILING_DIGITS_RE.search(node_id)
    return int(m.group(1)) if m is not None else None


@dual_kwargs
def equipment_node_tags(net: Network) -> dict[str, str]:
    """Stable equipment tags keyed by node id (`report/plan_symbols.dart`)."""
    out: dict[str, str] = {}
    used: dict[str, set[int]] = {}
    unnumbered: list[tuple[str, str]] = []

    def fmt(prefix: str, num: int) -> str:
        return f"{prefix}-{str(num).zfill(2)}"

    claimed: set[str] = set()
    for n in net.nodes:
        c = n.component
        no = n.tag_no
        if c is None or no is None or no < 1:
            continue
        prefix = equipment_tag_prefix(c)
        if prefix is None:
            continue
        taken = used.setdefault(prefix, set())
        if no in taken:
            continue
        taken.add(no)
        out[n.id] = fmt(prefix, no)
        claimed.add(n.id)

    for n in net.nodes:
        if n.id in claimed:
            continue
        c = n.component
        if c is None:
            continue
        prefix = equipment_tag_prefix(c)
        if prefix is None:
            continue
        ordinal = _node_id_ordinal(n.id)
        if ordinal is None:
            unnumbered.append((n.id, prefix))
            continue
        taken = used.setdefault(prefix, set())
        number = ordinal + 1
        while number in taken:
            number += 1
        taken.add(number)
        out[n.id] = fmt(prefix, number)

    for node_id, prefix in unnumbered:
        taken = used.setdefault(prefix, set())
        number = 1
        while number in taken:
            number += 1
        taken.add(number)
        out[node_id] = fmt(prefix, number)

    return out


@dual_kwargs
def drainage_stack_base_ids(net: Network) -> set[str]:
    """Node ids at the base of a drainage stack (`report/riser_tags.dart`)."""
    lower_ids: set[str] = set()
    upper_ids: set[str] = set()
    for e in net.edges:
        if e.service != ServiceType.drainage or e.kind != EdgeKind.riser:
            continue
        a = net.node_by_id(e.from_id)
        b = net.node_by_id(e.to_id)
        if a is None or b is None:
            continue
        lower = a if a.floor_index <= b.floor_index else b
        upper = b if lower is a else a
        lower_ids.add(lower.id)
        upper_ids.add(upper.id)
    return lower_ids - upper_ids


def _stack_base_has_cleanout(net: Network, node_id: str) -> bool:
    base = net.node_by_id(node_id)
    if base is not None and base.component == NodeComponent.cleanout:
        return True
    for e in net.edges_at(node_id):
        if e.service != ServiceType.drainage:
            continue
        other_id = e.to_id if e.from_id == node_id else e.from_id
        other = net.node_by_id(other_id)
        if other is not None and other.component == NodeComponent.cleanout:
            return True
    return False


@dual_kwargs
def drainage_stack_bases_lacking_cleanout(net: Network) -> list[str]:
    """Drainage stack bases lacking a cleanout at/beside the base (`report/riser_tags.dart`)."""
    return sorted(
        nid for nid in drainage_stack_base_ids(net) if not _stack_base_has_cleanout(net, nid)
    )


# ── Issue & Compliance types ────────────────────────────────────────────────


class IssueSeverity(DartStrEnum):
    critical = "critical"
    warning = "warning"
    info = "info"


@dual_dataclass
class IssueLocation:
    sheet_id: str = ""
    node_id: str | None = None
    edge_id: str | None = None
    panel_id: str | None = None
    circuit_id: str | None = None
    document_control: bool = False


@dual_dataclass
class DesignIssue:
    severity: IssueSeverity
    title: str
    message: str
    locate: IssueLocation | None = None
    is_verify: bool = False
    kind: str = ""
    ack_scope: str | None = None

    @property
    def is_locatable(self) -> bool:
        return self.locate is not None

    @property
    def is_acknowledgeable(self) -> bool:
        return self.severity == IssueSeverity.info

    @property
    def key(self) -> str:
        if self.ack_scope is not None:
            return f"{self.kind} {self.ack_scope}"
        loc = self.locate
        loc_key = (
            ""
            if loc is None
            else (
                f"{loc.sheet_id}|{loc.node_id or ''}|{loc.edge_id or ''}"
                f"|{loc.panel_id or ''}|{loc.circuit_id or ''}"
            )
        )
        return f"{self.kind} {loc_key}"

    def to_oracle_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "severity": self.severity.name,
            "title": self.title,
            "message": self.message,
            "is_verify": self.is_verify,
            "sheet_id": self.locate.sheet_id if self.locate is not None else None,
            "node_id": self.locate.node_id if self.locate is not None else None,
            "edge_id": self.locate.edge_id if self.locate is not None else None,
            "panel_id": self.locate.panel_id if self.locate is not None else None,
            "circuit_id": self.locate.circuit_id if self.locate is not None else None,
            "document_control": (
                self.locate.document_control if self.locate is not None else False
            ),
        }


@dual_dataclass
class ComplianceItem:
    category: str
    passed: bool
    detail: str

    @property
    def pass_(self) -> bool:
        return self.passed

    def to_oracle_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "pass": self.passed,
            "detail": self.detail,
        }


@dual_dataclass
class ComplianceSummary:
    date: str
    items: list[ComplianceItem]

    @property
    def all_pass(self) -> bool:
        return all(item.passed for item in self.items)

    def to_oracle_dict(self) -> dict[str, Any]:
        return {
            "all_pass": self.all_pass,
            "items": [item.to_oracle_dict() for item in self.items],
        }


# ── Localization strings (lib/ui/strings/app_strings.dart) ──────────────────

_EN_STRINGS: dict[str, str] = {
    "complianceCategoryAirVelocity": "Velocity",
    "complianceCategorySheetCalibration": "Sheet calibration",
    "complianceCategoryStandardsVerification": "Standards verification",
    "complianceCategoryElectricalSizing": "Electrical circuit sizing",
    "complianceCategoryAdvisoryNotes": "Advisory notes",
    "complianceCategorySupplyPressure": "Supply pressure",
    "complianceCategoryDesignContent": "Design content",
    "complianceAckEntry": "Acknowledged: {label}",
    "complianceDetailAllWithinBand": "all within band",
    "complianceDetailOutOfBand": "{n} out of band",
    "complianceDetailAllCalibrated": "all sheets calibrated",
    "complianceDetailBlankUncalibrated": "{n} blank uncalibrated (advisory)",
    "complianceDetailUncalibrated": "{n} uncalibrated",
    "complianceDetailAllVerified": "all values verified",
    "complianceDetailAckNoneOpen": "{n} acknowledged, none open",
    "complianceDetailRequireVerification": "{values} to verify or acknowledge",
    "complianceDetailOpenAck": "{open} open, {ack} acknowledged",
    "complianceDetailNoSizingErrors": "no sizing errors",
    "complianceDetailWarningsNoErrors": "{warnings}, no errors",
    "complianceDetailErrorsWarnings": "{errors}, {warnings}",
    "complianceDetailPressureMet": "target residual met",
    "complianceDetailPressureSniMet": "SNI minimum met; below comfort target (advisory)",
    "complianceDetailNothingDesigned": "nothing designed yet: draw a network or add a panel",
    "complianceDetailNaNothingDrawn": "n/a: nothing drawn",
    "complianceDetailNaNoSheets": "n/a: no sheets",
    "complianceDetailNaNoPanels": "n/a: no panels",
    "complianceNounValueOne": "value",
    "complianceNounValueMany": "values",
    "complianceNounWarningOne": "warning",
    "complianceNounWarningMany": "warnings",
    "complianceNounErrorOne": "error",
    "complianceNounErrorMany": "errors",
    "complianceNounFindingOne": "finding",
    "complianceNounFindingMany": "findings",
    "complianceNounAdvisoryNoteOne": "advisory note",
    "complianceNounAdvisoryNoteMany": "advisory notes",
    "issueOrphanTitle": "Element references a missing floor or sheet",
    "issueOrphanFloorMessage": (
        "A drawn element sits on floor {floor}, which no longer "
        "exists (the building has {floors}) — it is being "
        "sized at a clamped elevation. Delete it or move it onto a real "
        "floor."
    ),
    "issueOrphanSheetMessage": (
        "A drawn element belongs to a sheet that is no longer loaded — "
        "re-import that sheet or delete the orphaned element."
    ),
    "issueDuctVelocityTitle": "Duct velocity out of band",
    "issueTerminalVelocityTitle": "Terminal face velocity out of band",
    "issueAirDuctUnsizedTitle": "Air duct has no size",
    "issueAirDuctUnsizedMessage": (
        "This duct carries air but has no size — the sizer could not size it "
        "and none is chosen. Pick a duct size."
    ),
    "issueAirTerminalUnsizedTitle": "Air terminal not manually sized",
    "issueAirTerminalUnsizedMessage": "This terminal carries air but has no chosen face size.",
    "issueDuctOverCapacityTitle": "Duct over capacity",
    "issueDuctOverCapacityMessage": (
        "This duct carries more air than the largest standard duct can "
        "handle within the velocity / friction limit — it was clamped to the "
        "largest standard size. Split the run or add a parallel duct."
    ),
    "issueStormOverCapacityTitle": "Downpipe over capacity",
    "issueStormOverCapacityMessage": (
        "This downpipe drains more roof catchment than the largest tabulated "
        "downpipe can carry — it was clamped to the largest size. Split the roof "
        "outlets across more downpipes."
    ),
    "issueWaterOverCapacityTitle": "Pipe velocity over the SNI cap",
    "issueWaterOverCapacityMessage": (
        "No diameter in the series keeps this run under the SNI max supply "
        "velocity at the accumulated flow — it was sized at the largest table "
        "entry and still ships over the cap. Split the flow across more risers / "
        "branches."
    ),
    "issueStormCollectorOverCapacityTitle": "Rainwater collector over capacity",
    "issueStormCollectorOverCapacityMessage": (
        "This horizontal rainwater collector carries more runoff than the largest "
        "standard drain can carry part-full at the design slope — it was clamped "
        "to the largest size. Split the roof outlets across more collectors or "
        "steepen the slope."
    ),
    "issueDrainageOverCapacityTitle": "Drainage load past the DFU table",
    "issueDrainageOverCapacityMessage": (
        "The fixture-unit load on this run exceeds the top row of its DFU capacity "
        "table — the size shown is the table limit, not a size that carries the "
        "load. Split the load across more stacks / branches."
    ),
    "issueBelowCodeMinimumTitle": "Hand-picked size below the code minimum",
    "issueBelowCodeMinimumMessage": (
        "The size picked by hand on this gravity run is smaller than the smallest "
        "size the code tables allow for its load. Pick a larger size or clear the override."
    ),
    "issueDemandCurveExtrapolatedTitle": "Demand beyond the charted curve",
    "issueDemandCurveExtrapolatedMessage": (
        "This run carries more than 3000 UBAP, past the last charted point of the "
        "demand curve; its design flow is a linear extrapolation of the last "
        "segment. Confirm the main and pump flow."
    ),
    "issueWaterVelocityTitle": "Pipe velocity out of band",
    "issueSelfCleansingTitle": "Drainage branch below self-cleansing",
    "issueSelfCleansingMessage": (
        "This branch runs below 0.6 m/s self-cleansing at the design slope, so "
        "solids settle out and it silts up. It is already larger than the DFU "
        "minimum for its load — steepen the drainage slope (Building page) or "
        "group more discharge onto the branch."
    ),
    "issueRainwaterSelfCleansingTitle": "Rainwater collector below self-cleansing velocity",
    "issueRainwaterSelfCleansingMessage": (
        "This rainwater collector runs below 0.6 m/s self-cleansing at the "
        "design slope, so grit and leaf debris settle out and it silts up. It is "
        "auto-sized on the roof runoff — steepen the laid slope (Building page)."
    ),
    "issueGravityLoopTitle": "Gravity loop — closing pipe provisional",
    "issueGravityLoopMessage": (
        "This drain / storm pipe closes a loop (e.g. a gutter with two "
        "downpipes). Gravity flow is assigned to the nearest outlet, and this "
        "closing pipe is sized on the larger load beside it — conservative, but "
        "the actual split is not computed. Confirm the intended drainage path or "
        "break the loop."
    ),
    "issueLoopUnbalancedTitle": "Ring flow split not settled",
    "issueLoopUnbalancedMessage": (
        "The Hardy-Cross balance for this looped main did not converge within its "
        "iteration budget. The flow still satisfies continuity, but the split — "
        "and every size derived from it — is provisional. Simplify the ring or "
        "check for a near-zero-resistance leg."
    ),
    "issueCheckValveFeedsRingTitle": "Hot-water check valve sized as a feed",
    "issueCheckValveFeedsRingMessage": (
        "This check valve is drawn so it lets water flow away from the heater "
        "into a loop the heater already feeds another way, so it is sized as a "
        "second feed and carries draw-off. If it is a recirculation return, "
        "its arrow is drawn backwards: redraw its pipes from the return toward "
        "the heater and it will be sized as a return (no draw-off)."
    ),
    "issueCheckValveAmbiguousTitle": "Check valve has no drawn flow direction",
    "issueCheckValveAmbiguousClosedMessage": (
        "Both pipes of this check valve are drawn into it (or both out of it), "
        "so its flow direction is ambiguous. It was assumed CLOSED, like a "
        "recirculation return: it carries no draw-off and every main upstream "
        "is sized for the full peak. Redraw its two pipes in the flow direction "
        "(into the valve, then out of it) so it is sized as intended."
    ),
    "issueCheckValveAmbiguousPipeMessage": (
        "Both pipes of this check valve are drawn into it (or both out of it), "
        "so its flow direction is ambiguous. Closing it would cut a fixture off "
        "the source, so it was assumed to be a PLAIN PIPE (the loop is "
        "balanced through it both ways). Redraw its two pipes in the flow "
        "direction (into the valve, then out of it) so it is sized as intended."
    ),
    "issueCheckValveAmbiguousStandbyMessage": (
        "Both pipes of this check valve are drawn into it (or both out of it), "
        "so its flow direction is ambiguous. It sits in a parallel "
        "duty/standby set onto one header, so it was assumed to be a STANDBY "
        "leg sized for the full set flow. Redraw its two pipes in the flow "
        "direction (into the valve, then out of it) so it is sized as intended."
    ),
    "issueCheckValveAmbiguousSupplyMessage": (
        "Both pipes of this check valve are drawn into it (or both out of it), "
        "so its flow direction is ambiguous. It sits on a supply leg that "
        "exists to pass flow (a pump's leg, or the source's own discharge), "
        "so it was assumed to be a FEED in the direction away from the source "
        "and is never closed. Redraw its two pipes in the flow direction (into "
        "the valve, then out of it) so it is sized as intended."
    ),
    "issueCheckValveAgainstSupplyTitle": "Check valve drawn against its supply leg",
    "issueCheckValveAgainstSupplyMessage": (
        "This check valve is drawn so it only lets water flow back toward the "
        "source, but it sits on a supply leg (a pump's leg, or the source's "
        "own discharge): as drawn it would starve its own pump or source. It "
        "was read as a FEED in the direction away from the source. Redraw its "
        "pipes from the pump / source toward the system so the drawing matches."
    ),
    "issueCheckValveEnvelopeTitle": "Check valve direction unclear at the source",
    "issueCheckValveEnvelopeMessage": (
        "Check valve direction unclear at the source — pipework sized for "
        "every plausible flow direction; draw the valve arrow to tighten. "
        "Several pipes leave the source and nothing drawn says which one is "
        "the discharge, so each was solved as the discharge in turn and every "
        "pipe is sized for the largest flow it carries in any of them. Redraw "
        "its two pipes in the flow direction (into the valve, then out of it) "
        "to size the system as intended."
    ),
    "issueCheckValveAgainstPumpTitle": "Balance runs against the drawn pump",
    "issueCheckValveAgainstPumpMessage": (
        "The balanced flow split runs against the drawn pump on this check "
        "valve's leg. A pump leg is never closed: the leg is kept open and "
        "sized on the flow it carries, in the pump's drawn direction. Check "
        "the pump's head and the direction its pipes are drawn in."
    ),
    "issueMoverAgainstBalanceTitle": "Balance runs against the drawn pump",
    "issueMoverAgainstBalanceMessage": (
        "The balanced flow split runs against this pump as drawn (its leg has "
        "no check valve). Its pipework is sized for both readings — the leg "
        "closed and the leg open — on the larger flow, and the leg in the "
        "pump's drawn direction, never backwards through the pump. Check the "
        "pump's head and the direction its pipes are drawn in, or draw a check "
        "valve on the leg."
    ),
    "issueFirePumpDrawnBackwardsTitle": "Fire pump drawn backwards",
    "issueFirePumpDrawnBackwardsMessage": (
        "This fire pump's pipes are drawn toward its supply tank. A fire pump "
        "never runs toward its storage tank, so its pipework is sized with the "
        "water leaving the tank through the pump. Redraw its two pipes in the "
        "flow direction so the drawing's arrows match."
    ),
    "issueFirePumpSuctionLiftTitle": "Fire pump above its suction tank",
    "issueFirePumpSuctionLiftMessage": (
        "This fire pump room sits on a higher floor than the tank it draws "
        "from, so the pump works on a suction lift. The rated head is taken "
        "from the tank's floor. NFPA 20 asks for positive suction on a "
        "horizontal split-case fire pump: check the pump type, or move the pump "
        "room down to the tank level."
    ),
    "issueParallelPumpDrawnBackwardsTitle": "Duty / standby pump drawn backwards",
    "issueParallelPumpDrawnBackwardsMessage": (
        "This pump shares both pipe ends with another pump of its set, but its "
        "pipes are drawn the opposite way. A duty / standby set runs one way, so "
        "the whole set is sized with the water leaving the source through every "
        "pump. Redraw its two pipes in the flow direction so the drawing's "
        "arrows match."
    ),
    "issueFireStageHeadClampedTitle": "Series fire-pump stage raised to the minimum head",
    "issueFireStageHeadClampedMessage": (
        "The series stage at {tag} needs only {from} m for its own zone, so it "
        "is rated at the {min} m minimum stage head. The stage heads then add "
        "up to more than the system head; check the upper zone's pressure, or "
        "move the booster so its zone needs a real stage."
    ),
    "issueFireBrigadeFedTitle": "Dry fire system (brigade-fed)",
    "issueFireBrigadeFedMessage": (
        "No fire pump or tank is drawn: this fire system is fed by the fire "
        "brigade through {tag}. The pumper must deliver {lps} L/s at {kpa} kPa "
        "({m} m) at the connection. Confirm a dry system is intended, or draw "
        "a fire pump and tank."
    ),
    "issueFireJockeyAssumedTitle": "Jockey fire pump assumed",
    "issueFireJockeyAssumedMessage": (
        "Three or more identical fire pumps are drawn in parallel and nothing "
        "tells them apart, so {tag} (the last drawn) was taken as the jockey "
        "pump and fed a small pressure-maintenance duty. Confirm it, or draw "
        "the jockey on its own smaller pipe."
    ),
    "issueMotorOversizedTitle": "Duty past the largest motor frame",
    "issueFirePumpMotorOversizedMessage": (
        "The fire pump's governing NFPA 20 point exceeds the largest standard "
        "motor frame (315 kW), so the printed motor is the top of the ladder, "
        "not a selection; its panel way is sized on the governing duty. Split "
        "the duty across parallel fire pumps, or procure a motor outside the "
        "standard ladder."
    ),
    "issuePumpMotorOversizedMessage": (
        "The pump duty exceeds the largest standard motor frame, so the printed "
        "motor is the top of the ladder, not a selection — the duty and the "
        "clamped motor are on the pump result card (see Results). Split the duty "
        "across more pumps, or procure a motor outside the standard ladder."
    ),
    "issueFanMotorOversizedMessage": (
        "The fan duty exceeds the largest standard motor frame, so the printed "
        "motor is the top of the ladder, not a selection — the duty and the "
        "clamped motor are on the fan result card (see Results). Split the duty "
        "across more fans, or procure a motor outside the standard ladder."
    ),
    "issueDiffuserStrandedTitle": "Diffuser not connected to any duct",
    "issueDiffuserStrandedMessage": (
        "This air terminal carries a design airflow but has no duct "
        "connected — its demand is invisible to duct sizing and the BOM. "
        "Route a duct to it (or wire the supply trunk after auto-placing "
        "diffusers)."
    ),
    "issueSheetNotCalibratedTitle": "Sheet not calibrated",
    "issueSheetNotCalibratedCriticalMessage": (
        '"{name}" carries drawn runs but has no scale set — they '
        "are sizing to ZERO length. Calibrate the sheet before sizing or "
        "export, or the BOM and pressures will be wrong."
    ),
    "issueSheetNotCalibratedInfoMessage": (
        'Calibrate "{name}" before drawing on it — runs drawn on an '
        "uncalibrated sheet cannot be measured."
    ),
    "issueCalibrationStaleTitle": "Plan replaced — re-verify scale",
    "issueCalibrationStaleMessage": (
        '"{name}"\'s plan was replaced but kept its OLD scale — a revised '
        "drawing (different DPI, plot scale, or title block) can silently "
        "carry the wrong calibration. Re-check the scale, or confirm it "
        "still holds."
    ),
    "issueMultiSheetFloorTitle": "Multiple sheets mapped to one floor",
    "issueMultiSheetFloorMessage": (
        '{count} sheets map to floor "{floor}" '
        "({names}) — only one plan per floor feeds sizing at that elevation, "
        "so the extras are stacked there (often an import that ran past the "
        "floor count). Re-map the extra sheets or add floors."
    ),
    "issueNetworkIslandTitle": "Network branch not connected",
    "issueNetworkIslandMessage": (
        "The {service} branch with {nodes} is disconnected from its fed "
        "network — it is rooted heuristically and sized as if supplied. "
        "Connect it to the source, or add a plant."
    ),
    "issueNetworkNoSourceTitle": "Network has no source",
    "issueNetworkNoSourceMessage": (
        "The {service} component with {nodes} has no plant/source — it is "
        "being rooted heuristically and sized as if supplied. Add a pump / "
        "tank / AHU source."
    ),
    "issueDrainageSlopeTitle": "Drainage slope below self-cleansing",
    "issueDrainageLaidSteeperTitle": "Drain laid steeper than the project fall",
    "issueDrainageLengthTitle": "Trap arm too long",
    "issueDrainageCleanoutTitle": "Drainage stack cleanout",
    "issueDrainageCleanoutMessage": (
        "A drainage stack reaches its lowest drawn point here with no "
        "cleanout component at or beside the base — rodding access is "
        "conventional at every stack base. Place a cleanout, or confirm "
        "access exists elsewhere."
    ),
    "issueLegionellaTitle": "Hot-water return temperature low",
    "issueLegionellaMessage": (
        "Modelled recirculation return temperature "
        "{temp} °C is below the "
        "anti-Legionella floor (~55 °C). Reduce the loop temperature drop or "
        "add trace heating. (// VERIFY vs SNI / WHO guidance.)"
    ),
    "issueCoolingInternalOnlyTitle": "AC basis excludes envelope + solar gains",
    "issueCoolingInternalOnlyMessage": (
        "The Internal gains basis counts people, lighting, equipment and "
        "ventilation only - wall, roof and glazing transmission and solar gain "
        "are NOT included, so the AC capacity and its electrical load may be "
        "well below a perimeter room's real load. Use Area density, or verify "
        "the envelope separately."
    ),
    "issueSprinklerFlowTitle": "Sprinkler demand exceeds the fire pump flow",
    "issueSprinklerFlowMessage": (
        "The sprinkler design-area demand ({demand} L/s) is more than the only "
        "scheduled fire pump delivers ({pump} L/s) - rate the fire pump on the "
        "sprinkler demand (plus hose allowance) or add a sprinkler pump."
    ),
    "issueSprinklerHeadTitle": "Sprinkler pressure exceeds the fire pump head",
    "issueSprinklerHeadMessage": (
        "The sprinkler system needs {need} m at the pump (its sprinkler point: "
        "static lift to the top head + remote-head pressure + the sized index "
        "friction, at least the 15 m allowance basis) but the fire pump head is "
        "{pump} m."
    ),
    "issueCombinedFireSprinklerGovernsTitle": (
        "Combined fire pump: sprinkler sets the head, standpipe the flow"
    ),
    "issueCombinedFireSprinklerGovernsMessage": (
        "On this combined sprinkler + hydrant system the sprinkler head "
        "({sprHead} m) exceeds the standpipe head ({hoseHead} m): the pump is "
        "rated at the standpipe flow ({hoseFlow} L/s) and the sprinkler head "
        "({sprHead} m). The sprinkler system ({sprFlow} L/s) sets the pump HEAD, "
        "the standpipe sets the FLOW; both points are covered."
    ),
    "issueFireGravityHeadTitle": "Gravity fire supply head insufficient",
    "issueFireGravityHeadMessage": (
        "This fire system is fed by gravity from a roof tank (no fire pump "
        "drawn). The tank leaves only {avail} m of head at the topmost terminal "
        "after static drop and pipe friction, below the {need} m it needs. Raise "
        "the tank or add a booster fire pump. (// VERIFY vs SNI 03-3989 / "
        "03-1745.)"
    ),
    "issueFireOverPressureTitle": "Fire system above 350 psi: split into pressure zones",
    "issueFireOverPressureMessage": (
        "The fire pump is rated at {head} m{share}; its churn (140 % of rated) "
        "reaches {churn} kPa, above the {limit} kPa (350 psi) maximum of a "
        "single zone (NFPA 14 7.2.1.1): no pipe class (PN25 is the highest) "
        "permits one zone. Split the standpipe into vertical pressure zones - a "
        "separate zone pump or an express riser. (// VERIFY vs SNI 03-3989 / "
        "03-1745.)"
    ),
    "issueFireOverPressureShare": ", {pct} % of it pipe friction",
    "issueStandpipeOverPressureTitle": "Standpipe exceeds the 350 psi system maximum",
    "issueStandpipeOverPressureMessage": (
        "The hydrant pump is rated at {head} m{share}; its churn (140 % of "
        "rated) reaches {churn} kPa, above the {limit} kPa (350 psi) maximum "
        "pressure at any point of a standpipe system (NFPA 14 7.2.1.1). Split "
        "the standpipe into pressure zones. (// VERIFY vs SNI 03-1745.)"
    ),
    "issueStandpipeOutletOverPressureTitle": "Hose valves above 175 psi static need a PRV",
    "issueStandpipeOutletOverPressureMessage": (
        "{floors} hose valves: {max}..{min} kPa static at pump churn, above "
        "the {limit} kPa (175 psi) limit at a hose connection (NFPA 14 "
        "7.2.3.2). Fit a PRV at each outlet or zone the riser. (// VERIFY vs "
        "SNI 03-1745.)"
    ),
    "issueHoseStationOverResidualTitle": "Hose reels above 100 psi residual need a PRV",
    "issueHoseStationOverResidualMessage": (
        "{floors} hose reels: {max}..{min} kPa residual at the rated flow, "
        "above the {limit} kPa (100 psi) limit at a 1.5 in hose station (NFPA "
        "14 7.2.3.1). Fit a PRV at each reel. (// VERIFY vs SNI 03-1745.)"
    ),
    "issueStandpipePrvHoseValvesTitle": "Pressure-regulating hose valves designated",
    "issueStandpipePrvHoseValvesMessage": (
        "{floors} hose valves: {max}..{min} kPa static at pump churn, above the "
        "{limit} kPa (175 psi) hose-connection limit (NFPA 14 7.2.3.2). Each is "
        "designated a pressure-regulating hose valve set to {set} kPa residual "
        "(fire results, BOM, riser tag). (// VERIFY vs SNI 03-1745.)"
    ),
    "issueElectricalTitle": "Electrical: {code}",
    "issueUnverifiedTitle": "Unverified: {name}",
    "issueUnverifiedMessage": (
        "Confirm this value against {citation} before issue; the calc report "
        "lists the full source note."
    ),
    "issueUnconnectedLooseEndTitle": "Unconnected run end",
    "issueUnconnectedLooseEndMessage": (
        "This run ends at a bare junction — it is not joined to a fixture, "
        "terminal, plant, or another run. Connect the loose end or remove it."
    ),
    "issueUnconnectedOrphanTitle": "Unconnected element",
    "issueUnconnectedOrphanMessage": (
        "This element is placed but not connected to anything. Connect it into "
        "the network, or remove it."
    ),
    "issueUnfedPanelTitle": "Panel not connected to a supply",
    "issueUnfedPanelMessage": (
        '"{panel}" is neither a service entrance nor fed by a feeder — it is '
        "wired to nothing, and it is marked NOT a service entrance, so its load "
        "is on no service (not in the supply study). Feed it from an upstream "
        'panel, or mark it "Service entrance (own utility meter)".'
    ),
    "issueUnfedPanelLegacyMessage": (
        '"{panel}" is neither the origin board nor fed by a feeder. The supply '
        "study still counts it as its own service entrance. Feed it from an "
        'upstream panel, or mark it "Service entrance (own utility meter)".'
    ),
    "issueElectricalUnplacedTitle": "Electrical items not placed on a layout",
    "issueElectricalUnplacedPanelMessage": (
        'Panel "{panel}" is not placed on any electrical layout sheet, so the '
        "issued layout does not draw it. Place it on its floor's layout."
    ),
    "issueElectricalUnplacedLoadsMessage": (
        '{loads} of panel "{panel}" not placed on any electrical layout sheet, '
        "so the issued layout does not draw them. Place them on their floor's "
        "layout."
    ),
    "issueElectricalUnplacedBothMessage": (
        'Panel "{panel}" and {loads} of it are not placed on any electrical '
        "layout sheet, so the issued layout does not draw them. Place them on "
        "their floor's layout."
    ),
    "issueNounLoadOne": "load",
    "issueNounLoadMany": "loads",
    "issueFixtureUntypedTitle": "Fixture type not set",
    "issueFixtureUntypedSupplyMessage": (
        "Fixture type not set — sizing on the representative 2.0 UBAP default; "
        "set the type in the inspector."
    ),
    "issueFixtureUntypedDrainageMessage": (
        "Fixture type not set — sizing on the representative 2.0 DFU default; "
        "set the type in the inspector."
    ),
    "issuePressureZoneTitle": "Pressure zone over the fixture limit",
    "issuePressureZoneMessage": (
        'The pressure zone from "{bottom}" to "{top}" reaches {kpa} kPa static at '
        "its lowest fixture, above the SNI max fixture static of {limit} kPa. Add "
        "a PRV / break-tank to split the zone."
    ),
    "issueUpfeedOverPressureTitle": "Upfeed fixture over the pressure limit",
    "issueUpfeedOverReliefTitle": "Upfeed fixture over the pressure-relief limit",
    "issueUpfeedOverPressureMessage": (
        'A fixture on "{floor}" sees {flowing} kPa flowing and {static} kPa at '
        "no flow from the upfeed pump, above the SNI max fixture pressure of "
        "{limit} kPa (pressure relief is mandatory from {relief} kPa). Zone the "
        "riser with PRVs on the lower floors."
    ),
    "issueDownfeedOverPressureTitle": "Downfeed fixture over the pressure limit",
    "issueDownfeedOverReliefTitle": "Downfeed fixture over the pressure-relief limit",
    "issueDownfeedOverPressureMessage": (
        'A fixture on "{floor}" sees {flowing} kPa flowing and {static} kPa at '
        "no flow from the roof tank, above the SNI max fixture pressure of "
        "{limit} kPa (pressure relief is mandatory from {relief} kPa). Draw a "
        "PRV on the riser above this zone."
    ),
    "issueRunsOffSquareTitle": "Runs drawn off square",
    "issueRunsOffSquareMessage": (
        '{runs} on "{name}" lie on neither an axis nor a 45-degree line. '
        "Straighten squares them up: each gets one bend and the length of "
        "its squared route."
    ),
    "issueGridMissingTitle": "Sheet has no grid",
    "issueGridMissingMessage": (
        '"{name}" carries drawn work but no grid lines, while other sheets '
        "have a grid: it would print without grid bubbles and setting-out "
        "dimensions. Copy the grid to it (Grid section: Copy grid to sheets)."
    ),
    "issueNounRunOne": "run",
    "issueNounRunMany": "runs",
    "issueRoofTankBelowTopTitle": "Roof tank drawn below the top floor",
    "issueRoofTankBelowTopMessage": (
        'This roof tank is drawn on "{floor}" ({floors}), so it is read at '
        "that floor's surface ({elevation} m) as a break / transfer tank, not "
        "at the roof. If it sits on the roof, move it to the top floor's "
        "sheet or set its elevation."
    ),
    "issueMainsFedTitle": "Fed from the mains (pressure not modelled)",
    "issueMainsFedMessage": (
        "The {service} network ({nodes}) is fed straight from the mains through a "
        "water meter. The mains pressure is not modelled: confirm the PDAM pressure "
        "meets the target at the highest fixture."
    ),
    "issueFirePumpAssumedTitle": "Fire pump assumed at the meter (not drawn)",
    "issueFirePumpAssumedMessage": (
        "The {service} network ({nodes}) is fed from the mains through a water meter "
        "with no fire pump drawn: a fire pump is ASSUMED at the meter, rated {flow} L/s "
        "at {head} m, and carried on the equipment schedule and the electrical feed. "
        "The mains pressure is not modelled: draw the fire pump, or confirm the PDAM "
        "supply alone delivers that duty at the meter."
    ),
    "issueUpfeedAssumedTitle": "Upfeed pump assumed (not drawn)",
    "issueUpfeedAssumedMessage": (
        "The {service} network ({nodes}) is set to upfeed but no pump is drawn: an "
        "upfeed pump is ASSUMED at the meter, sized on the peak flow and the head to "
        "the critical fixture, and carried on the equipment schedule and the electrical "
        "feed. Draw the pump where it will be installed."
    ),
    "issueDownfeedBelowTargetTitle": "Roof tank cannot reach the target pressure",
    "issueDownfeedBelowTargetMessage": (
        'The worst-served fixture on "{floor}" gets {residual} kPa from the roof tank, '
        "below the SNI 8153 minimum of {sni} kPa (target {target} kPa). Raise the tank "
        "or draw a booster of about +{head} m."
    ),
    "issueUpfeedBelowTargetTitle": "Pump supply falls below the target pressure",
    "issueUpfeedBelowTargetMessage": (
        'A drawn pressure-reducing valve leaves the worst-served fixture on "{floor}" '
        "at {residual} kPa, below the SNI 8153 minimum of {sni} kPa (target {target} kPa). "
        "Raise the PRV setpoint or move the PRV below the floors it cannot serve."
    ),
    "issueDownfeedBelowComfortTitle": (
        "Roof tank meets the SNI minimum, below the comfort target"
    ),
    "issueDownfeedBelowComfortMessage": (
        'The worst-served fixture on "{floor}" gets {residual} kPa from the roof tank: '
        "the SNI 8153 minimum of {sni} kPa is met, but it is below the {target} kPa "
        "comfort target. A booster of about +{head} m is recommended."
    ),
    "issueDownfeedBelowTargetGravityMessage": (
        'The worst-served fixture on "{floor}" gets {residual} kPa from the roof tank, '
        "below the SNI 8153 minimum of {sni} kPa (target {target} kPa). {floors} are "
        "fed by gravity and are NOT served by the drawn booster ({boosters}): raise "
        "the tank or give these floors their own booster of about +{head} m."
    ),
    "issueDownfeedBelowComfortGravityMessage": (
        'The worst-served fixture on "{floor}" gets {residual} kPa from the roof tank: '
        "the SNI 8153 minimum of {sni} kPa is met, but it is below the {target} kPa "
        "comfort target. {floors} are fed by gravity and are NOT served by the drawn "
        "booster ({boosters}): a separate booster of about +{head} m for these floors "
        "is recommended."
    ),
    "issueFloorRange": "{from} to {to}",
    "issueUpfeedBelowComfortTitle": (
        "Pump supply meets the SNI minimum, below the comfort target"
    ),
    "issueUpfeedBelowComfortMessage": (
        'A drawn pressure-reducing valve leaves the worst-served fixture on "{floor}" '
        "at {residual} kPa: the SNI 8153 minimum of {sni} kPa is met, but it is below "
        "the {target} kPa comfort target. Raising the PRV setpoint is recommended."
    ),
    "issueRevisionTagMissingTitle": "Revision not set for logged history",
    "issueRevisionTagMissingMessage": (
        "The revision history has entries but the title-block Revision is blank, "
        "so every issued sheet and report stamps no revision. Set the current "
        "Revision under Document control."
    ),
    "issueRoomCoolingUndersizedTitle": "Room AC capacity below its cooling load",
    "issueRoomCoolingUndersizedMessage": (
        "{room} needs {load} BTU/h but its {count} AC unit(s) give {installed} BTU/h "
        "(largest standard unit {top} BTU/h). Install at least {needed} x {topPk} PK "
        "units or larger units."
    ),
    "issueFireTankUndersizedTitle": "Fire tank below the fire-water reserve",
    "issueFireTankUndersizedMessage": (
        "Fire tank {tank} holds {cap} L, below the {need} L fire-water reserve "
        "({flow} L/s for {min} min). Enlarge the tank or add storage."
    ),
    "issueFireTankUnsetTitle": "Fire tank capacity not set",
    "issueFireTankUnsetMessage": (
        "Fire tank {tank} has no capacity entered. The fire-water reserve is "
        "{need} L ({flow} L/s for {min} min)."
    ),
    "issueFireBreakTankUndersizedTitle": "Fire break tank below its requirement",
    "issueFireBreakTankUndersizedMessage": (
        "Break tank {tank} (fire zone {zone}) holds {cap} L, below the {need} L "
        "the relay pump needs ({flow} L/s for {min} min, refilled automatically at "
        "least at {flow} L/s). Enlarge the tank. (// VERIFY vs SNI 03-1745.)"
    ),
    "issueFireBreakTankUnsetTitle": "Fire break tank capacity not set",
    "issueFireBreakTankUnsetMessage": (
        "Break tank {tank} (fire zone {zone}) has no capacity entered. It must hold "
        "{need} L ({flow} L/s for {min} min), refilled automatically at least at "
        "{flow} L/s. (// VERIFY vs SNI 03-1745.)"
    ),
    "issueFireZonePrefix": "Fire zone {zone} ({floors}): ",
    "issueRoofTankFillUndrawnTitle": "Roof tank fill not drawn",
    "issueRoofTankFillUndrawnMessage": (
        "Roof tank {tank} has no drawn pipe filling it (no transfer / fill line flows "
        "into it), so no fill pipework or transfer duty is sized for it. Draw its fill "
        "from the transfer main or the mains."
    ),
    "issueTankCapacityUnsetTitle": "Tank capacity unknown",
    "issueTankCapacityUnsetMessage": (
        "Tank {tank} has no capacity entered and none can be auto-sized: the population "
        "is not set, so there is no daily demand. Its fill pipe stays on the peak-demand "
        "basis. Enter the population (Building page) or the tank capacity."
    ),
    "issueDailyDemandUnsetTitle": "Population not set: no water-reserve figure",
    "issueDailyDemandUnsetMessage": (
        "No population is entered on the Building page, so there is no daily water "
        "demand and no water-reserve (days) figure. Enter the population (persons)."
    ),
    "issueMainsPressureTitle": "Mains pressure too low to fill the tank",
    "issueMainsPressureMessage": (
        "Water meter {meter} has {avail} m of mains head but filling {tank} at {flow} L/s "
        "needs {req} m (lift {lift} m + feed friction {fric} m + inlet residual {res} m). "
        "Ask the utility for the pressure, enlarge the feed, or add a booster / break tank."
    ),
    "issueRoomTerminalsStaleTitle": "Room terminals out of date",
    "issueRoomTerminalsStaleMessage": (
        "The air terminals placed in {room} carry {placed} m3/s but the room now requires "
        "{required} m3/s ({bank}). Re-run Auto-place diffusers or adjust the terminals."
    ),
    "issueRoomBankSupply": "supply",
    "issueRoomBankExtract": "return / extract",
    "issueRoomTrunkOverCapacityTitle": "Room trunk over capacity",
    "issueRoomTrunkOverCapacityMessage": (
        "{room} needs {flow} m3/s; even the largest standard trunk ({size}) runs at "
        "{velocity} m/s. Split the room across several units / trunks or lower its ACH."
    ),
    "issueNounFloorOne": "floor",
    "issueNounFloorMany": "floors",
    "issueNounNodeOne": "node",
    "issueNounNodeMany": "nodes",
    "issueServiceColdWater": "cold water",
    "issueServiceHotWater": "hot water",
    "issueServiceDrainage": "drainage",
    "issueServiceVent": "vent",
    "issueServiceRainwater": "rainwater",
    "issueServiceSupplyAir": "supply air",
    "issueServiceReturnAir": "return air",
    "issueServiceExhaust": "exhaust air",
    "issueServiceSprinkler": "fire sprinkler",
    "issueServiceHydrant": "fire hydrant",
}

_ELECTRICAL_WARNING_TITLES: dict[str, tuple[str, str]] = {
    "non-selective": ("Breakers not selective", "Pemutus tidak selektif"),
    "selectivity-partial": ("Partial selectivity", "Selektivitas parsial"),
    "life-safety-cable": ("Life-safety cable type", "Jenis kabel keselamatan jiwa"),
    "life-safety-feeder-cable": (
        "Life-safety feeder cable type",
        "Jenis kabel penyulang keselamatan jiwa",
    ),
    "life-safety-not-essential": (
        "Life-safety load on a normal supply",
        "Beban keselamatan jiwa pada suplai normal",
    ),
    "fire-pump-protection": ("Fire pump protection", "Proteksi pompa kebakaran"),
    "breaker-below-design-current": (
        "Breaker below design current",
        "Pemutus di bawah arus rencana",
    ),
    "single-phase-large-motor": ("Large single-phase motor", "Motor satu fasa besar"),
    "voltage-drop-exceeded": (
        "Voltage drop exceeded",
        "Jatuh tegangan melebihi batas",
    ),
    "cumulative-voltage-drop-exceeded": (
        "Cumulative voltage drop exceeded",
        "Jatuh tegangan kumulatif melebihi batas",
    ),
    "cable-ampacity-inadequate": (
        "Cable ampacity inadequate",
        "KHA kabel tidak memadai",
    ),
    "phase-imbalance": ("Phase imbalance", "Ketidakseimbangan fasa"),
    "phase-imbalance-inherent": (
        "Inherent phase imbalance",
        "Ketidakseimbangan fasa bawaan",
    ),
    "incomer-exceeds-range": (
        "Incomer beyond breaker range",
        "Incomer melebihi rentang pemutus",
    ),
    "busbar-withstand-inadequate": (
        "Busbar withstand inadequate",
        "Ketahanan busbar tidak memadai",
    ),
    "harmonics-neutral-oversize": (
        "Neutral oversized for harmonics",
        "Netral diperbesar karena harmonisa",
    ),
    "feeder-phase-mismatch": (
        "Feeder phase mismatch",
        "Fasa feeder tidak sesuai",
    ),
    "feeder-cycle": ("Feeder loop", "Feeder membentuk putaran"),
    "feeder-below-fed-demand": (
        "Feeder below the fed board demand",
        "Feeder di bawah beban panel yang disuplai",
    ),
    "feeder-below-fed-headroom": (
        "Feeder below the fed board reserve",
        "Feeder di bawah cadangan panel yang disuplai",
    ),
    "service-capacity-below-demand": (
        "Connection capacity below demand",
        "Daya tersambung di bawah beban",
    ),
    "service-capacity-inadequate": (
        "Service capacity inadequate",
        "Kapasitas layanan tidak memadai",
    ),
    "service-fault-estimate-high": (
        "High estimated fault level",
        "Estimasi arus hubung singkat tinggi",
    ),
    "genset-below-essential-demand": (
        "Genset below essential demand",
        "Genset di bawah beban esensial",
    ),
    "genset-start-dip-exceeded": (
        "Genset cannot start its largest motor",
        "Genset tidak mampu menyalakan motor terbesar",
    ),
    "section-transformer-overloaded": (
        "Transformer section overloaded",
        "Seksi trafo kelebihan beban",
    ),
    "transformer-below-demand": (
        "Transformer below demand",
        "Trafo di bawah beban",
    ),
    "root-incomer-exceeds-transformer-flc": (
        "Incomer above transformer full-load current",
        "Incomer melebihi arus beban penuh trafo",
    ),
    "genset-below-essential-power": (
        "Genset below essential power",
        "Daya genset di bawah beban esensial",
    ),
    "genset-phase-overload": (
        "Genset overloaded on one phase",
        "Genset kelebihan beban pada satu fasa",
    ),
    "breaking-capacity-inadequate": (
        "Breaking capacity inadequate",
        "Kapasitas pemutusan tidak memadai",
    ),
    "cascade-combination-unverified": (
        "Cascade combination to verify",
        "Kombinasi kaskade perlu diverifikasi",
    ),
    "ups-not-sized": (
        "UPS-backed board: no UPS sized",
        "Panel ber-UPS: UPS belum diukur",
    ),
    "ads-disconnection": (
        "Automatic disconnection not met",
        "Pemutusan otomatis tidak terpenuhi",
    ),
    "ads-disconnection-on-genset": (
        "Automatic disconnection not met on genset supply",
        "Pemutusan otomatis tidak terpenuhi saat suplai genset",
    ),
    "breaking-capacity-inadequate-on-genset": (
        "Breaking capacity inadequate on genset supply",
        "Kapasitas pemutusan tidak memadai saat suplai genset",
    ),
    "service-capacity-inadequate-on-genset": (
        "Service capacity inadequate on genset supply",
        "Kapasitas layanan tidak memadai saat suplai genset",
    ),
    "cascade-combination-unverified-on-genset": (
        "Cascade combination to verify on genset supply",
        "Kombinasi kaskade perlu diverifikasi saat suplai genset",
    ),
    "busbar-withstand-inadequate-on-genset": (
        "Busbar withstand inadequate on genset supply",
        "Ketahanan busbar tidak memadai saat suplai genset",
    ),
    "cable-raised-for-ads": (
        "Cable raised for automatic disconnection",
        "Kabel diperbesar untuk pemutusan otomatis",
    ),
    "enclosure-temp-rise-exceeded": (
        "Enclosure temperature rise exceeded",
        "Kenaikan suhu enklosur melebihi batas",
    ),
    "tt-no-earth-fault-protection": (
        "No earth-fault protection (TT)",
        "Tanpa proteksi gangguan tanah (TT)",
    ),
    "tt-rcd-not-selective": (
        "TT feeder RCD not selective",
        "RCD feeder TT tidak selektif",
    ),
    "tt-rcd-touch-voltage": (
        "TT RCD touch voltage above 50 V",
        "Tegangan sentuh RCD TT di atas 50 V",
    ),
    "tt-earth-fault-unchecked": (
        "TT earth-fault protection unverified",
        "Proteksi gangguan tanah TT belum diverifikasi",
    ),
    "feeder-neutral-overloaded": (
        "Feeder neutral overloaded",
        "Netral feeder kelebihan beban",
    ),
    "service-single-phase-root-on-three-phase-daya": (
        "Single-phase board on a 3-phase daya",
        "Panel satu fasa pada daya tiga fasa",
    ),
    "feeder-without-target": (
        "Feeder feeds no board",
        "Feeder tidak menyuplai panel",
    ),
    "outgoing-exceeds-incomer": (
        "Outgoing way above its incomer",
        "Pemutus keluar melebihi incomer",
    ),
    "service-cable-ampacity-inadequate": (
        "Service cable ampacity inadequate",
        "KHA kabel layanan tidak memadai",
    ),
    "star-delta-single-phase": (
        "Star-delta starter on a single-phase motor",
        "Starter bintang-segitiga pada motor satu fasa",
    ),
    "breaker-override-nonstandard": (
        "Non-standard breaker rating",
        "Rating pemutus tidak standar",
    ),
}


def _s(key: str) -> str:
    return _EN_STRINGS[key]


def _fmt(key: str, params: Mapping[str, Any]) -> str:
    out = _EN_STRINGS[key]
    for k, v in params.items():
        out = out.replace(f"{{{k}}}", str(v))
    return out


def electrical_warning_title(code: str, *, locale: str = "en") -> str:
    pair = _ELECTRICAL_WARNING_TITLES.get(code)
    if pair is None:
        return code.replace("-", " ")
    return pair[1] if locale == "id" else pair[0]


def _verify_label(v: StandardValue[Any]) -> str:
    citation = v.citation.strip()
    dash = citation.rfind("—")
    if dash < 0:
        return citation
    tail = citation[dash + 1 :].strip()
    return tail if tail else citation


def _service_name_key(s: ServiceType) -> str:
    return {
        ServiceType.coldWater: "issueServiceColdWater",
        ServiceType.hotWater: "issueServiceHotWater",
        ServiceType.drainage: "issueServiceDrainage",
        ServiceType.vent: "issueServiceVent",
        ServiceType.rainwater: "issueServiceRainwater",
        ServiceType.duct: "issueServiceSupplyAir",
        ServiceType.returnAir: "issueServiceReturnAir",
        ServiceType.exhaust: "issueServiceExhaust",
        ServiceType.fireSprinkler: "issueServiceSprinkler",
        ServiceType.fireHydrant: "issueServiceHydrant",
    }[ServiceType(s)]


def _sheet_floor_for(
    sheets: Sequence[Sheet],
    sheet_floors: Mapping[str, int],
    sheet_id: str,
    level_count: int,
) -> int:
    pos = -1
    for idx, sh in enumerate(sheets):
        if sh.id == sheet_id:
            pos = idx
            break
    base = sheet_floors.get(sheet_id, 0 if pos < 0 else pos)
    if level_count <= 0:
        return 0
    return max(0, min(base, level_count - 1))


# ── Round L-4: Collapse per-leg issues on one bent pipe ─────────────────────


@dual_kwargs
def collapse_issues_per_pipe(
    net: Network,
    issues: Sequence[DesignIssue],
) -> list[DesignIssue]:
    """Round L-4 — ONE issue per bent pipe (`design_issues_store.dart`)."""
    head = chain_head_by_edge(net)
    legs: dict[str, int] = {}
    for h in head.values():
        legs[h] = legs.get(h, 0) + 1

    def key_of(i: DesignIssue) -> str | None:
        edge_id = i.locate.edge_id if i.locate is not None else None
        if edge_id is None:
            return None
        h = head.get(edge_id)
        if h is None or legs.get(h, 0) < 2:
            return None
        suffix = f":{edge_id}"
        family = i.kind[: -len(suffix)] if i.kind.endswith(suffix) else i.kind
        return f"{i.severity.name}|{family}|{h}|{i.title}|{i.message}"

    survivor: dict[str, DesignIssue] = {}
    for i in issues:
        k = key_of(i)
        if k is None:
            continue
        cur = survivor.get(k)
        assert i.locate is not None and i.locate.edge_id is not None
        if cur is None:
            survivor[k] = i
        else:
            assert cur.locate is not None and cur.locate.edge_id is not None
            if (
                i.locate.edge_id == head.get(i.locate.edge_id)
                and cur.locate.edge_id != head.get(cur.locate.edge_id)
            ):
                survivor[k] = i

    if not survivor:
        return list(issues)

    def kept(i: DesignIssue) -> bool:
        k = key_of(i)
        return k is None or survivor.get(k) is i

    return [i for i in issues if kept(i)]


# ── Unified Design Issues Aggregator (`designIssuesProvider`) ───────────────


@dual_kwargs
def collect_design_issues(
    res: MepSolveResult,
    *,
    locale: str = "en",
) -> list[DesignIssue]:
    """Aggregate all mechanical, hydraulic, fire, HVAC, electrical & standards issues."""
    from ..document.schema import room_terminal_owner_of, room_unit_owner_id
    from .project_solver import (
        FeedStrategy,
        k_min_fire_stage_head_m,
        supply_movers,
        worst_sni_shortfall,
    )

    from ..standards.us_ipc_nec import get_standards_bundle

    doc = res.document
    net = res.sizing_network
    building = doc.building
    calibrations = doc.calibrations
    stale_calibrations = doc.stale_calibrations
    sheets = doc.sheets
    sheet_floors = doc.sheet_floors
    rooms = doc.rooms
    has_rooms = len(rooms) > 0
    doc_control = res.document_control
    bundle = get_standards_bundle(
        getattr(res, "standards_profile", None)
        or getattr(getattr(doc, "settings", None), "standards_profile", "sni_puil")
    )
    plumbing_profile = bundle.plumbing
    vent_profile = bundle.ventilation
    elec_profile = bundle.electrical

    criticals: list[DesignIssue] = []
    warnings: list[DesignIssue] = []
    infos: list[DesignIssue] = []

    node_by_id: dict[str, NetNode] = {n.id: n for n in net.nodes}
    edge_by_id: dict[str, NetEdge] = {e.id: e for e in net.edges}

    def sheet_for_edge(e: NetEdge) -> str | None:
        fn = node_by_id.get(e.from_id)
        return fn.sheet_id if fn is not None else None

    level_count = building.level_count
    live_sheet_ids: set[str] = {s.id for s in sheets}

    # ── 0. Elements referencing a missing floor / sheet (CRITICAL) ──────────
    for n in net.nodes:
        bad_floor = n.floor_index < 0 or n.floor_index >= level_count
        bad_sheet = bool(live_sheet_ids) and n.sheet_id not in live_sheet_ids
        if not bad_floor and not bad_sheet:
            continue
        criticals.append(
            DesignIssue(
                severity=IssueSeverity.critical,
                kind="orphan",
                title=_s("issueOrphanTitle"),
                message=(
                    _fmt(
                        "issueOrphanFloorMessage",
                        {
                            "floor": str(n.floor_index + 1),
                            "floors": plural_count(
                                level_count,
                                _s("issueNounFloorOne"),
                                _s("issueNounFloorMany"),
                            ),
                        },
                    )
                    if bad_floor
                    else _s("issueOrphanSheetMessage")
                ),
                locate=IssueLocation(n.sheet_id, node_id=n.id),
            )
        )

    # ── 0b. Roof tank drawn below the top storey (info) ─────────────────────
    if level_count > 1:
        top = level_count - 1
        break_tanks = res.fire_break_tank_ids
        for n in net.nodes:
            if n.component != NodeComponent.roofTank:
                continue
            if n.id in break_tanks:
                continue
            if n.elevation is not None or n.mount_height is not None:
                continue
            if n.floor_index < 0 or n.floor_index >= top:
                continue
            elev = node_elevation(n, building).meters
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind=f"roof-tank-below-top:{n.id}",
                    title=_s("issueRoofTankBelowTopTitle"),
                    message=_fmt(
                        "issueRoofTankBelowTopMessage",
                        {
                            "floor": building.floors[n.floor_index].name,
                            "floors": plural_count(
                                level_count,
                                _s("issueNounFloorOne"),
                                _s("issueNounFloorMany"),
                            ),
                            "elevation": _dart_fixed(elev, 2),
                        },
                    ),
                    locate=IssueLocation(n.sheet_id, node_id=n.id),
                )
            )

    # ── 1. Out-of-band air velocities (warning) ─────────────────────────────
    for el_id, check in res.air_velocity_checks.items():
        if not check.is_warning:
            continue
        edge = edge_by_id.get(el_id)
        node = node_by_id.get(el_id)
        if edge is not None:
            sid = sheet_for_edge(edge)
            warnings.append(
                DesignIssue(
                    severity=IssueSeverity.warning,
                    kind="duct-velocity",
                    title=_s("issueDuctVelocityTitle"),
                    message=check.message,
                    locate=None if sid is None else IssueLocation(sid, edge_id=el_id),
                )
            )
        elif node is not None:
            warnings.append(
                DesignIssue(
                    severity=IssueSeverity.warning,
                    kind="terminal-velocity",
                    title=_s("issueTerminalVelocityTitle"),
                    message=check.message,
                    locate=IssueLocation(node.sheet_id, node_id=el_id),
                )
            )

    # ── 2. Not-yet-sized air elements (info) ────────────────────────────────
    for el_id in res.air_unsized:
        edge = edge_by_id.get(el_id)
        node = node_by_id.get(el_id)
        if edge is not None:
            sid = sheet_for_edge(edge)
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind="air-duct-unsized",
                    title=_s("issueAirDuctUnsizedTitle"),
                    message=_s("issueAirDuctUnsizedMessage"),
                    locate=None if sid is None else IssueLocation(sid, edge_id=el_id),
                )
            )
        elif node is not None:
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind="air-terminal-unsized",
                    title=_s("issueAirTerminalUnsizedTitle"),
                    message=_s("issueAirTerminalUnsizedMessage"),
                    locate=IssueLocation(node.sheet_id, node_id=el_id),
                )
            )

    # ── 2b. Over capacity: printed size is a TABLE LIMIT (warning) ──────────
    for eid in res.over_capacity_edges:
        edge = edge_by_id.get(eid)
        if edge is None:
            continue
        sid = sheet_for_edge(edge)
        if edge.service.is_air:
            kind_str = "duct-over-capacity"
            title_str = _s("issueDuctOverCapacityTitle")
            msg_str = _s("issueDuctOverCapacityMessage")
        elif edge.service == ServiceType.rainwater and edge.kind != EdgeKind.riser:
            kind_str = "storm-collector-over-capacity"
            title_str = _s("issueStormCollectorOverCapacityTitle")
            msg_str = _s("issueStormCollectorOverCapacityMessage")
        elif edge.service in (ServiceType.drainage, ServiceType.vent):
            kind_str = "drainage-over-capacity"
            title_str = _s("issueDrainageOverCapacityTitle")
            msg_str = _s("issueDrainageOverCapacityMessage")
        elif edge.service == ServiceType.rainwater:
            kind_str = "storm-over-capacity"
            title_str = _s("issueStormOverCapacityTitle")
            msg_str = _s("issueStormOverCapacityMessage")
        else:
            kind_str = "water-over-capacity"
            title_str = _s("issueWaterOverCapacityTitle")
            msg_str = _s("issueWaterOverCapacityMessage")
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=kind_str,
                title=title_str,
                message=msg_str,
                locate=None if sid is None else IssueLocation(sid, edge_id=eid),
            )
        )

    # ── 2b-i. Hand-picked gravity size BELOW code minimum (warning) ─────────
    for eid in res.below_code_minimum_edges:
        edge = edge_by_id.get(eid)
        if edge is None:
            continue
        sid = sheet_for_edge(edge)
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind="gravity-below-code-minimum",
                title=_s("issueBelowCodeMinimumTitle"),
                message=_s("issueBelowCodeMinimumMessage"),
                locate=None if sid is None else IssueLocation(sid, edge_id=eid),
            )
        )

    # ── 2b-ii. Out-of-band WATER / DRAINAGE velocity (warning) ──────────────
    over_cap_set = set(res.over_capacity_edges)
    for eid, check in res.water_velocity_checks.items():
        if not check.is_warning:
            continue
        edge = edge_by_id.get(eid)
        if edge is None:
            continue
        if (
            edge.service.regime == FlowRegime.gravity
            and check.verdict == VelocityBandVerdict.tooLow
        ):
            continue
        if eid in over_cap_set:
            continue
        sid = sheet_for_edge(edge)
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=f"water-velocity:{eid}",
                title=_s("issueWaterVelocityTitle"),
                message=check.message,
                locate=None if sid is None else IssueLocation(sid, edge_id=eid),
            )
        )

    # ── 2b-iii. Drainage / rainwater below self-cleansing velocity (info) ───
    for eid in res.self_cleansing_defects:
        edge = edge_by_id.get(eid)
        if edge is None:
            continue
        sid = sheet_for_edge(edge)
        rainwater = edge.service == ServiceType.rainwater
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind="rainwater-self-cleansing" if rainwater else "drainage-self-cleansing",
                title=_s(
                    "issueRainwaterSelfCleansingTitle"
                    if rainwater
                    else "issueSelfCleansingTitle"
                ),
                message=_s(
                    "issueRainwaterSelfCleansingMessage"
                    if rainwater
                    else "issueSelfCleansingMessage"
                ),
                locate=None if sid is None else IssueLocation(sid, edge_id=eid),
            )
        )

    # ── 2b-iii-b. Plumbing fixture placed with no fixture TYPE (info) ───────
    for n in net.nodes:
        if n.role != NodeRole.fixture:
            continue
        if n.fixture is not None or n.custom_fixture_id is not None:
            continue
        on_supply = False
        on_sanitary = False
        for e in net.edges_at(n.id):
            if e.service in (ServiceType.coldWater, ServiceType.hotWater):
                on_supply = True
            elif e.service in (ServiceType.drainage, ServiceType.vent):
                on_sanitary = True
        if not on_supply and not on_sanitary:
            continue
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"fixture-untyped:{n.id}",
                title=_s("issueFixtureUntypedTitle"),
                message=(
                    _s("issueFixtureUntypedSupplyMessage")
                    if on_supply
                    else _s("issueFixtureUntypedDrainageMessage")
                ),
                locate=IssueLocation(n.sheet_id, node_id=n.id),
            )
        )

    # ── 2b-iii-b. Demand past the charted curve (info, in warnings list) ────
    for eid in res.demand_curve_extrapolated_edges:
        edge = edge_by_id.get(eid)
        if edge is None:
            continue
        sid = sheet_for_edge(edge)
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind="demand-curve-extrapolated",
                title=_s("issueDemandCurveExtrapolatedTitle"),
                message=_s("issueDemandCurveExtrapolatedMessage"),
                locate=None if sid is None else IssueLocation(sid, edge_id=eid),
            )
        )

    # ── 2b-iv. Unsettled ring: Hardy-Cross did not converge (warning) ───────
    for eid in res.loop_unbalanced_edges:
        edge = edge_by_id.get(eid)
        if edge is None:
            continue
        sid = sheet_for_edge(edge)
        gravity = edge.service.regime == FlowRegime.gravity
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind="loop-unbalanced",
                title=_s(
                    "issueGravityLoopTitle" if gravity else "issueLoopUnbalancedTitle"
                ),
                message=_s(
                    "issueGravityLoopMessage"
                    if gravity
                    else "issueLoopUnbalancedMessage"
                ),
                locate=None if sid is None else IssueLocation(sid, edge_id=eid),
            )
        )

    # ── 2b-v. Motor oversized, assumed jockey, brigade-fed, check-valves ────
    if res.pump_duty is not None and res.pump_duty.motor_oversized:
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind="pump-motor-oversized",
                title=_s("issueMotorOversizedTitle"),
                message=_s("issuePumpMotorOversizedMessage"),
            )
        )
    if res.fire_pump_duty is not None and res.fire_pump_duty.motor_oversized:
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind="fire-pump-motor-oversized",
                title=_s("issueMotorOversizedTitle"),
                message=_s("issueFirePumpMotorOversizedMessage"),
            )
        )

    tags = equipment_node_tags(net)
    assumed_jockeys = sorted(res.mep_duty_binding.fire_assumed_jockey_pump_node_ids)
    for jid in assumed_jockeys:
        n_opt = net.node_by_id(jid)
        if n_opt is None:
            continue
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"fire-jockey-assumed:{jid}",
                title=_s("issueFireJockeyAssumedTitle"),
                message=_fmt(
                    "issueFireJockeyAssumedMessage",
                    {"tag": tags.get(jid, jid)},
                ),
                locate=IssueLocation(n_opt.sheet_id, node_id=jid),
            )
        )

    for b in res.fire_system_bases:
        if not b.dry or b.dry_inlet_id is None:
            continue
        n_opt = net.node_by_id(b.dry_inlet_id)
        head_m = b.dry_required_inlet_head_m or 0.0
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"brigade-fed:{b.dry_inlet_id}",
                title=_s("issueFireBrigadeFedTitle"),
                message=_fmt(
                    "issueFireBrigadeFedMessage",
                    {
                        "tag": tags.get(b.dry_inlet_id, "FDC"),
                        "lps": _dart_fixed(b.flow.in_liters_per_second, 1),
                        "kpa": _dart_fixed(head_m * 9.81, 0),
                        "m": _dart_fixed(head_m, 1),
                    },
                ),
                locate=(
                    None
                    if n_opt is None
                    else IssueLocation(n_opt.sheet_id, node_id=n_opt.id)
                ),
            )
        )

    for b in res.fire_system_bases:
        for st in b.stages:
            if st.clamped_from_m is None:
                continue
            n_opt = net.node_by_id(st.duty_pump_id)
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind=f"fire-stage-head-clamped:{st.duty_pump_id}",
                    title=_s("issueFireStageHeadClampedTitle"),
                    message=_fmt(
                        "issueFireStageHeadClampedMessage",
                        {
                            "tag": tags.get(st.duty_pump_id, st.duty_pump_id),
                            "from": _dart_fixed(st.clamped_from_m, 2),
                            "min": _dart_fixed(k_min_fire_stage_head_m, 1),
                        },
                    ),
                    locate=(
                        None
                        if n_opt is None
                        else IssueLocation(n_opt.sheet_id, node_id=n_opt.id)
                    ),
                )
            )

    for vid in sorted(res.check_valve_feeds_ring):
        n_opt = net.node_by_id(vid)
        if n_opt is None:
            continue
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"check-valve-feeds-ring:{vid}",
                title=_s("issueCheckValveFeedsRingTitle"),
                message=_s("issueCheckValveFeedsRingMessage"),
                locate=IssueLocation(n_opt.sheet_id, node_id=vid),
            )
        )

    for vid in sorted(res.check_valve_ambiguous.keys()):
        n_opt = net.node_by_id(vid)
        if n_opt is None:
            continue
        amb = res.check_valve_ambiguous[vid]
        if amb == CheckValveAmbiguity.drawnAgainstSupplyLeg:
            t_key = "issueCheckValveAgainstSupplyTitle"
        elif amb == CheckValveAmbiguity.envelope:
            t_key = "issueCheckValveEnvelopeTitle"
        elif amb == CheckValveAmbiguity.balanceAgainstPump:
            t_key = "issueCheckValveAgainstPumpTitle"
        else:
            t_key = "issueCheckValveAmbiguousTitle"

        m_key = {
            CheckValveAmbiguity.closedReturn: "issueCheckValveAmbiguousClosedMessage",
            CheckValveAmbiguity.plainPipe: "issueCheckValveAmbiguousPipeMessage",
            CheckValveAmbiguity.standbySet: "issueCheckValveAmbiguousStandbyMessage",
            CheckValveAmbiguity.supplyLeg: "issueCheckValveAmbiguousSupplyMessage",
            CheckValveAmbiguity.drawnAgainstSupplyLeg: "issueCheckValveAgainstSupplyMessage",
            CheckValveAmbiguity.envelope: "issueCheckValveEnvelopeMessage",
            CheckValveAmbiguity.balanceAgainstPump: "issueCheckValveAgainstPumpMessage",
        }[amb]
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"check-valve-ambiguous:{vid}",
                title=_s(t_key),
                message=_s(m_key),
                locate=IssueLocation(n_opt.sheet_id, node_id=vid),
            )
        )

    for pid in sorted(res.mover_against_balance):
        n_opt = net.node_by_id(pid)
        if n_opt is None:
            continue
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"mover-against-balance:{pid}",
                title=_s("issueMoverAgainstBalanceTitle"),
                message=_s("issueMoverAgainstBalanceMessage"),
                locate=IssueLocation(n_opt.sheet_id, node_id=pid),
            )
        )

    for pid in fire_pumps_drawn_backwards(net, res.edge_sizing):
        n_opt = net.node_by_id(pid)
        if n_opt is None:
            continue
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"fire-pump-drawn-backwards:{pid}",
                title=_s("issueFirePumpDrawnBackwardsTitle"),
                message=_s("issueFirePumpDrawnBackwardsMessage"),
                locate=IssueLocation(n_opt.sheet_id, node_id=pid),
            )
        )

    named_suction: set[str] = set()
    for b in res.fire_system_bases:
        tank = b.system.suction_tank_below_pumps(net)
        pump = b.duty_pump_id or (b.pump_ids[0] if b.pump_ids else None)
        if tank is None or pump is None or pump in named_suction:
            continue
        named_suction.add(pump)
        n_opt = net.node_by_id(pump)
        if n_opt is None:
            continue
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"fire-pump-suction-lift:{pump}",
                title=_s("issueFirePumpSuctionLiftTitle"),
                message=_s("issueFirePumpSuctionLiftMessage"),
                locate=IssueLocation(n_opt.sheet_id, node_id=pump),
            )
        )

    for pid in movers_drawn_backwards(
        net,
        res.edge_sizing,
        lambda s: s in (ServiceType.coldWater, ServiceType.hotWater),
    ):
        if pid not in res.disagreeing_set_movers:
            continue
        n_opt = net.node_by_id(pid)
        if n_opt is None:
            continue
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"parallel-pump-drawn-backwards:{pid}",
                title=_s("issueParallelPumpDrawnBackwardsTitle"),
                message=_s("issueParallelPumpDrawnBackwardsMessage"),
                locate=IssueLocation(n_opt.sheet_id, node_id=pid),
            )
        )

    if res.duct_fan is not None and res.duct_fan.motor_oversized:
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind="fan-motor-oversized",
                title=_s("issueMotorOversizedTitle"),
                message=_s("issueFanMotorOversizedMessage"),
            )
        )

    # ── 2c. Stranded air terminals: carry airflow but no duct (warning) ─────
    for n in net.nodes:
        if n.airflow is None or len(net.edges_at(n.id)) > 0:
            continue
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind="diffuser-stranded",
                title=_s("issueDiffuserStrandedTitle"),
                message=_s("issueDiffuserStrandedMessage"),
                locate=IssueLocation(n.sheet_id, node_id=n.id),
            )
        )

    # ── 3. Uncalibrated sheets (info, or CRITICAL when run edges are drawn) ─
    node_sheet: dict[str, str] = {n.id: n.sheet_id for n in net.nodes}
    sheets_with_edges: set[str] = set()
    for e in net.edges:
        if e.kind == EdgeKind.run:
            if e.from_id in node_sheet:
                sheets_with_edges.add(node_sheet[e.from_id])
            if e.to_id in node_sheet:
                sheets_with_edges.add(node_sheet[e.to_id])

    for s in sheets:
        if s.id in calibrations:
            continue
        if s.id in sheets_with_edges:
            criticals.append(
                DesignIssue(
                    severity=IssueSeverity.critical,
                    kind=f"sheet-uncalibrated:{s.id}",
                    title=_s("issueSheetNotCalibratedTitle"),
                    message=_fmt(
                        "issueSheetNotCalibratedCriticalMessage",
                        {"name": s.name},
                    ),
                    locate=IssueLocation(s.id),
                )
            )
        else:
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind=f"sheet-uncalibrated:{s.id}",
                    title=_s("issueSheetNotCalibratedTitle"),
                    message=_fmt(
                        "issueSheetNotCalibratedInfoMessage",
                        {"name": s.name},
                    ),
                    locate=IssueLocation(s.id),
                )
            )

    # ── 3b. Stale calibration since the last plan swap (warning) ────────────
    for s in sheets:
        if s.id not in stale_calibrations:
            continue
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=f"sheet-calibration-stale:{s.id}",
                title=_s("issueCalibrationStaleTitle"),
                message=_fmt("issueCalibrationStaleMessage", {"name": s.name}),
                locate=IssueLocation(s.id),
            )
        )

    # ── 3b'. Runs drawn off square (info) ───────────────────────────────────
    off_square_by_sheet: dict[str, list[str]] = {}
    for eid in off_square_run_ids(
        net,
        min_leg_px_of=lambda sid: straighten_min_leg_px(calibrations.get(sid)),
    ):
        edge = net.edge_by_id(eid)
        assert edge is not None
        from_node = net.node_by_id(edge.from_id)
        assert from_node is not None
        off_square_by_sheet.setdefault(from_node.sheet_id, []).append(eid)

    def off_square_sort_key(eid: str) -> tuple[float, float, float, float]:
        e = net.edge_by_id(eid)
        assert e is not None
        a = net.node_by_id(e.from_id)
        b = net.node_by_id(e.to_id)
        assert a is not None and b is not None
        first = a.x < b.x or (a.x == b.x and a.y <= b.y)
        p = a if first else b
        q = b if first else a
        return (p.x, p.y, q.x, q.y)

    from functools import cmp_to_key

    def cmp_off_square(x: str, y: str) -> int:
        kx = off_square_sort_key(x)
        ky = off_square_sort_key(y)
        if kx != ky:
            return -1 if kx < ky else 1
        ex = net.edge_by_id(x)
        ey = net.edge_by_id(y)
        assert ex is not None and ey is not None
        g = compare_runs_geometrically(ex, ey, net)
        if g != 0:
            return g
        return -1 if x < y else (1 if x > y else 0)

    for s in sheets:
        ids = off_square_by_sheet.get(s.id)
        if not ids:
            continue
        ids.sort(key=cmp_to_key(cmp_off_square))
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"runs-off-square:{s.id}",
                title=_s("issueRunsOffSquareTitle"),
                message=_fmt(
                    "issueRunsOffSquareMessage",
                    {
                        "runs": plural_count(
                            len(ids),
                            _s("issueNounRunOne"),
                            _s("issueNounRunMany"),
                        ),
                        "name": s.name,
                    },
                ),
                locate=IssueLocation(s.id, edge_id=ids[0]),
                ack_scope=f"{s.id}|n={len(ids)}",
            )
        )

    # ── 3b''. Sheet with drawn work but no structural grid (info) ───────────
    grid_sheet_ids: set[str] = {l.sheet_id for l in doc.grid_lines}
    if grid_sheet_ids:
        drawn_sheet_ids: set[str] = {n.sheet_id for n in net.nodes}
        for s in sheets:
            if s.id in grid_sheet_ids or s.id not in drawn_sheet_ids:
                continue
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind=f"grid-missing:{s.id}",
                    title=_s("issueGridMissingTitle"),
                    message=_fmt("issueGridMissingMessage", {"name": s.name}),
                    locate=IssueLocation(s.id),
                )
            )

    # ── 3c. Sheet->floor pile-up (warning) ──────────────────────────────────
    _non_plan_re = re.compile(
        r"\b(?:SECTIONS?|POTONGAN|ELEVATIONS?|TAMPAK|DETAILS?|SCHEDULES?|DAFTAR|LEGENDS?|COVERS?|NOTES|INDEX)\b",
        re.I,
    )
    _explicit_plan_re = re.compile(
        r"\b(?:FLOOR\s+PLAN|DENAH\s+(?:LANTAI|LT|PONDASI|BALOK|KOLOM|ATAP|ROOF))\b",
        re.I,
    )
    drawn_mep_sids: set[str] = (
        {n.sheet_id for n in net.nodes}
        | {r.sheet_id for r in doc.rooms}
        | {g.sheet_id for g in doc.grid_lines}
    )
    sheets_by_floor: dict[int, list[Sheet]] = {}
    for s in sheets:
        blob_s = f"{s.name} {s.id}"
        if s.id not in drawn_mep_sids and _non_plan_re.search(blob_s) and not _explicit_plan_re.search(s.name):
            continue
        fl = _sheet_floor_for(sheets, sheet_floors, s.id, level_count)
        sheets_by_floor.setdefault(fl, []).append(s)
    for fl_idx, fl_sheets in sheets_by_floor.items():
        if len(fl_sheets) < 2:
            continue
        floor_name = (
            building.floors[fl_idx].name
            if 0 <= fl_idx < len(building.floors)
            else f"F{fl_idx}"
        )
        names = ", ".join(f'"{sh.name}"' for sh in fl_sheets)
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind="multi-sheet-floor",
                title=_s("issueMultiSheetFloorTitle"),
                message=_fmt(
                    "issueMultiSheetFloorMessage",
                    {
                        "count": str(len(fl_sheets)),
                        "floor": floor_name,
                        "names": names,
                    },
                ),
                locate=IssueLocation(fl_sheets[-1].id),
            )
        )

    # ── 3b. Network connectivity / supply integrity (warning / info) ────────
    component_reported_nodes: set[str] = set()
    dry_fire_nodes: set[str] = {
        nid
        for b in res.fire_system_bases
        if b.dry
        for nid in b.system.node_ids
    }
    for d in network_connectivity_defects(net):
        if (
            not d.is_mains_fed
            and d.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler)
            and bool(d.node_ids)
            and all(nid in dry_fire_nodes for nid in d.node_ids)
        ):
            component_reported_nodes.update(d.node_ids)
            continue
        rep_id = d.representative_node_id
        rep_node = node_by_id.get(rep_id) if rep_id is not None else None
        service = d.service.name
        service_name = _s(_service_name_key(d.service))
        n_count = len(d.node_ids)
        if d.is_mains_fed:
            if (
                res.feed_strategy == FeedStrategy.upfeed
                and d.service == ServiceType.coldWater
            ):
                infos.append(
                    DesignIssue(
                        severity=IssueSeverity.info,
                        kind=f"upfeed-pump-assumed:{service}",
                        title=_s("issueUpfeedAssumedTitle"),
                        message=_fmt(
                            "issueUpfeedAssumedMessage",
                            {
                                "service": service_name,
                                "nodes": plural_count(
                                    n_count,
                                    _s("issueNounNodeOne"),
                                    _s("issueNounNodeMany"),
                                ),
                            },
                        ),
                        locate=(
                            None
                            if rep_node is None
                            else IssueLocation(rep_node.sheet_id, node_id=rep_id)
                        ),
                    )
                )
                continue
            if d.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler):
                basis = next(
                    (
                        b
                        for b in res.fire_system_bases
                        if rep_id is not None and rep_id in b.system.node_ids
                    ),
                    None,
                )
                duty = basis.duty if basis is not None else None
                if duty is not None:
                    infos.append(
                        DesignIssue(
                            severity=IssueSeverity.info,
                            kind=f"fire-pump-assumed:{service}",
                            title=_s("issueFirePumpAssumedTitle"),
                            message=_fmt(
                                "issueFirePumpAssumedMessage",
                                {
                                    "service": service_name,
                                    "nodes": plural_count(
                                        n_count,
                                        _s("issueNounNodeOne"),
                                        _s("issueNounNodeMany"),
                                    ),
                                    "flow": _dart_fixed(
                                        duty.flow.in_liters_per_second, 1
                                    ),
                                    "head": _dart_fixed(duty.head.meters, 1),
                                },
                            ),
                            locate=(
                                None
                                if rep_node is None
                                else IssueLocation(rep_node.sheet_id, node_id=rep_id)
                            ),
                        )
                    )
                    continue
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind=f"mains-fed:{service}",
                    title=_s("issueMainsFedTitle"),
                    message=_fmt(
                        "issueMainsFedMessage",
                        {
                            "service": service_name,
                            "nodes": plural_count(
                                n_count,
                                _s("issueNounNodeOne"),
                                _s("issueNounNodeMany"),
                            ),
                        },
                    ),
                    locate=(
                        None
                        if rep_node is None
                        else IssueLocation(rep_node.sheet_id, node_id=rep_id)
                    ),
                )
            )
            continue

        title_str = (
            _s("issueNetworkIslandTitle")
            if d.is_island
            else _s("issueNetworkNoSourceTitle")
        )
        defect_kind = (
            f"network-island:{service}" if d.is_island else f"no-source:{service}"
        )
        component_reported_nodes.update(d.node_ids)
        node_word = plural_count(
            n_count, _s("issueNounNodeOne"), _s("issueNounNodeMany")
        )
        msg_str = (
            _fmt(
                "issueNetworkIslandMessage",
                {"service": service_name, "nodes": node_word},
            )
            if d.is_island
            else _fmt(
                "issueNetworkNoSourceMessage",
                {"service": service_name, "nodes": node_word},
            )
        )
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=defect_kind,
                title=title_str,
                message=msg_str,
                locate=(
                    None
                    if rep_node is None
                    else IssueLocation(rep_node.sheet_id, node_id=rep_id)
                ),
            )
        )

    # ── 3c. Unconnected elements: loose ends + orphans (warning) ────────────
    self_contained_in_rooms = {
        n.id
        for n in net.nodes
        if is_self_contained_ac_unit(n.component)
        and room_unit_owner_id(n, rooms) is not None
    }
    for ed in network_element_defects(
        net, self_contained_units_in_rooms=self_contained_in_rooms
    ):
        if not ed.is_orphan and ed.node_id in component_reported_nodes:
            continue
        node = node_by_id.get(ed.node_id)
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=(
                    f"unconnected-orphan:{ed.node_id}"
                    if ed.is_orphan
                    else f"unconnected-loose-end:{ed.node_id}"
                ),
                title=(
                    _s("issueUnconnectedOrphanTitle")
                    if ed.is_orphan
                    else _s("issueUnconnectedLooseEndTitle")
                ),
                message=(
                    _s("issueUnconnectedOrphanMessage")
                    if ed.is_orphan
                    else _s("issueUnconnectedLooseEndMessage")
                ),
                locate=(
                    None
                    if node is None
                    else IssueLocation(node.sheet_id, node_id=ed.node_id)
                ),
            )
        )

    # ── 3d. Downfeed pressure zone over max fixture static (warning) ────────
    if any(not z.within_limit for z in res.zone_statics):
        max_fix_kpa = plumbing_profile.max_fixture_static_pressure.value.in_kilo_pascals
        floors = building.floors
        sheet_for_floor: dict[int, str] = {}
        for s in sheets:
            fl = _sheet_floor_for(sheets, sheet_floors, s.id, level_count)
            sheet_for_floor.setdefault(fl, s.id)
        for z in res.zone_statics:
            if z.within_limit:
                continue
            b_idx = max(0, min(z.zone.bottom_floor_index, len(floors) - 1))
            t_idx = max(0, min(z.zone.top_floor_index, len(floors) - 1))
            loc_sid = sheet_for_floor.get(z.zone.bottom_floor_index)
            warnings.append(
                DesignIssue(
                    severity=IssueSeverity.warning,
                    kind=f"pressure-zone:{z.zone.bottom_floor_index}-{z.zone.top_floor_index}",
                    title=_s("issuePressureZoneTitle"),
                    message=_fmt(
                        "issuePressureZoneMessage",
                        {
                            "bottom": floors[b_idx].name if floors else "",
                            "top": floors[t_idx].name if floors else "",
                            "kpa": _dart_fixed(z.bottom_static.in_kilo_pascals, 0),
                            "limit": _dart_fixed(max_fix_kpa, 0),
                        },
                    ),
                    locate=None if loc_sid is None else IssueLocation(loc_sid),
                )
            )

    # ── 3e. UPFEED fixture over-pressure ────────────────────────────────────
    if res.upfeed_over_pressure:
        max_fix_kpa = plumbing_profile.max_fixture_static_pressure.value.in_kilo_pascals
        relief_kpa = plumbing_profile.mandatory_pressure_relief_threshold.value.in_kilo_pascals
        floors = building.floors
        for o in res.upfeed_over_pressure:
            node = node_by_id.get(o.node_id)
            floor_name = (
                ""
                if node is None or not floors
                else floors[max(0, min(node.floor_index, len(floors) - 1))].name
            )
            warnings.append(
                DesignIssue(
                    severity=(
                        IssueSeverity.critical
                        if o.over_relief
                        else IssueSeverity.warning
                    ),
                    kind=f"upfeed-over-pressure:{o.node_id}",
                    title=(
                        _s("issueUpfeedOverReliefTitle")
                        if o.over_relief
                        else _s("issueUpfeedOverPressureTitle")
                    ),
                    message=_fmt(
                        "issueUpfeedOverPressureMessage",
                        {
                            "floor": floor_name,
                            "flowing": _dart_fixed(o.flowing.in_kilo_pascals, 0),
                            "static": _dart_fixed(o.no_flow.in_kilo_pascals, 0),
                            "limit": _dart_fixed(max_fix_kpa, 0),
                            "relief": _dart_fixed(relief_kpa, 0),
                        },
                    ),
                    locate=(
                        None
                        if node is None
                        else IssueLocation(node.sheet_id, node_id=o.node_id)
                    ),
                )
            )

    # ── 3f. DOWNFEED fixture over-pressure ──────────────────────────────────
    if res.downfeed_over_pressure:
        max_fix_kpa = plumbing_profile.max_fixture_static_pressure.value.in_kilo_pascals
        relief_kpa = plumbing_profile.mandatory_pressure_relief_threshold.value.in_kilo_pascals
        floors = building.floors
        for o in res.downfeed_over_pressure:
            node = node_by_id.get(o.node_id)
            floor_name = (
                ""
                if node is None or not floors
                else floors[max(0, min(node.floor_index, len(floors) - 1))].name
            )
            warnings.append(
                DesignIssue(
                    severity=(
                        IssueSeverity.critical
                        if o.over_relief
                        else IssueSeverity.warning
                    ),
                    kind=f"downfeed-over-pressure:{o.node_id}",
                    title=(
                        _s("issueDownfeedOverReliefTitle")
                        if o.over_relief
                        else _s("issueDownfeedOverPressureTitle")
                    ),
                    message=_fmt(
                        "issueDownfeedOverPressureMessage",
                        {
                            "floor": floor_name,
                            "flowing": _dart_fixed(o.flowing.in_kilo_pascals, 0),
                            "static": _dart_fixed(o.no_flow.in_kilo_pascals, 0),
                            "limit": _dart_fixed(max_fix_kpa, 0),
                            "relief": _dart_fixed(relief_kpa, 0),
                        },
                    ),
                    locate=(
                        None
                        if node is None
                        else IssueLocation(node.sheet_id, node_id=o.node_id)
                    ),
                )
            )

    # ── 3g. DOWNFEED below target residual ──────────────────────────────────
    if res.gravity_downfeed_drawn:
        delivered = res.downfeed_delivered
        if delivered is not None and not delivered.gravity_sufficient:
            short = worst_sni_shortfall(
                floors=res.downfeed_sni_floors,
                residual=delivered.residual_pressure,
            )
            below_sni = short is not None
            crit_id = short.node_id if short is not None else delivered.critical_node_id
            node = node_by_id.get(crit_id)
            floors = building.floors
            floor_name = (
                ""
                if node is None or not floors
                else floors[max(0, min(node.floor_index, len(floors) - 1))].name
            )
            sni_min = (
                short.floor
                if short is not None
                else (
                    res.downfeed_sni_minimum_residual
                    or plumbing_profile.min_residual_pressure_faucet.value
                )
            )
            residual_shown = (
                short.residual if short is not None else delivered.min_residual
            )
            target_kpa = res.target_residual.in_kilo_pascals
            boosters = [
                m
                for m in supply_movers(
                    net,
                    res.edge_sizing,
                    exclude_edge_ids=res.parallel_leg_edge_ids,
                    root_flow_of=lambda _: FlowRate(1.0),
                )
                if not m.transfer
            ]
            gravity_floors: set[int] = set()
            if boosters:
                for nid, p_val in delivered.residual_pressure.items():
                    n_opt = node_by_id.get(nid)
                    if not is_delivery_fixture(n_opt):
                        continue
                    if p_val.in_kilo_pascals >= target_kpa - 1e-9:
                        continue
                    if any(nid in b.served for b in boosters):
                        continue
                    assert n_opt is not None
                    gravity_floors.add(n_opt.floor_index)
            gravity_named = bool(gravity_floors) and (
                node is None or node.floor_index in gravity_floors
            )

            def name_of_floor(idx: int) -> str:
                if not floors:
                    return f"L{idx + 1}"
                return floors[max(0, min(idx, len(floors) - 1))].name

            def floors_text() -> str:
                idx_list = sorted(gravity_floors)
                parts: list[str] = []
                i = 0
                while i < len(idx_list):
                    j = i
                    while j + 1 < len(idx_list) and idx_list[j + 1] == idx_list[j] + 1:
                        j += 1
                    parts.append(
                        name_of_floor(idx_list[i])
                        if j == i
                        else _fmt(
                            "issueFloorRange",
                            {
                                "from": name_of_floor(idx_list[i]),
                                "to": name_of_floor(idx_list[j]),
                            },
                        )
                    )
                    i = j + 1
                return ", ".join(parts)

            if gravity_named:
                msg_key = (
                    "issueDownfeedBelowTargetGravityMessage"
                    if below_sni
                    else "issueDownfeedBelowComfortGravityMessage"
                )
            else:
                msg_key = (
                    "issueDownfeedBelowTargetMessage"
                    if below_sni
                    else "issueDownfeedBelowComfortMessage"
                )
            msg_args: dict[str, Any] = {
                "floor": floor_name,
                "sni": _dart_fixed(sni_min.in_kilo_pascals, 0),
                "residual": _dart_fixed(residual_shown.in_kilo_pascals, 0),
                "target": _dart_fixed(target_kpa, 0),
                "head": _dart_fixed(delivered.booster_head_required.meters, 1),
            }
            if gravity_named:
                msg_args["floors"] = floors_text()
                msg_args["boosters"] = ", ".join(b.node_id for b in boosters)
            warnings.append(
                DesignIssue(
                    severity=IssueSeverity.warning if below_sni else IssueSeverity.info,
                    kind="downfeed-below-target",
                    title=_s(
                        "issueDownfeedBelowTargetTitle"
                        if below_sni
                        else "issueDownfeedBelowComfortTitle"
                    ),
                    message=_fmt(msg_key, msg_args),
                    locate=(
                        None
                        if node is None
                        else IssueLocation(node.sheet_id, node_id=node.id)
                    ),
                )
            )

    # ── 3h. UPFEED below target residual ────────────────────────────────────
    upfeed = res.upfeed_delivered
    if upfeed is not None and not upfeed.target_held_by_design:
        target = res.target_residual
        critical = upfeed.residual_pressure.get(upfeed.critical_node_id)
        if (
            critical is not None
            and critical.in_kilo_pascals < target.in_kilo_pascals - 0.5
        ):
            short = worst_sni_shortfall(
                floors=res.upfeed_sni_floors,
                residual=upfeed.residual_pressure,
            )
            below_sni = short is not None
            worst = short.residual if short is not None else critical
            crit_id = short.node_id if short is not None else upfeed.critical_node_id
            node = node_by_id.get(crit_id)
            floors = building.floors
            floor_name = (
                ""
                if node is None or not floors
                else floors[max(0, min(node.floor_index, len(floors) - 1))].name
            )
            sni_min = (
                short.floor
                if short is not None
                else (
                    res.upfeed_sni_minimum_residual
                    or plumbing_profile.min_residual_pressure_faucet.value
                )
            )
            warnings.append(
                DesignIssue(
                    severity=IssueSeverity.warning if below_sni else IssueSeverity.info,
                    kind="upfeed-below-target",
                    title=_s(
                        "issueUpfeedBelowTargetTitle"
                        if below_sni
                        else "issueUpfeedBelowComfortTitle"
                    ),
                    message=_fmt(
                        "issueUpfeedBelowTargetMessage"
                        if below_sni
                        else "issueUpfeedBelowComfortMessage",
                        {
                            "floor": floor_name,
                            "sni": _dart_fixed(sni_min.in_kilo_pascals, 0),
                            "residual": _dart_fixed(worst.in_kilo_pascals, 0),
                            "target": _dart_fixed(target.in_kilo_pascals, 0),
                        },
                    ),
                    locate=(
                        None
                        if node is None
                        else IssueLocation(node.sheet_id, node_id=node.id)
                    ),
                )
            )

    # ── 4. Drainage advisories: slope / trap-arm / laid-steeper (info) ──────
    for a in res.drainage_advisories:
        edge = edge_by_id.get(a.edge_id)
        sid = sheet_for_edge(edge) if edge is not None else None
        if a.kind == DrainageAdvisoryKind.minSlope:
            title_str = _s("issueDrainageSlopeTitle")
            adv_kind = "drainage-slope"
        elif a.kind == DrainageAdvisoryKind.developedLength:
            title_str = _s("issueDrainageLengthTitle")
            adv_kind = "drainage-length"
        else:
            title_str = _s("issueDrainageLaidSteeperTitle")
            adv_kind = "drainage-laid-steeper"
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=adv_kind,
                title=title_str,
                message=a.message,
                locate=None if sid is None else IssueLocation(sid, edge_id=a.edge_id),
            )
        )

    # ── 4b. Drainage stack base without a cleanout (info) ───────────────────
    for nid in drainage_stack_bases_lacking_cleanout(net):
        node = node_by_id.get(nid)
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind="drainage-cleanout",
                title=_s("issueDrainageCleanoutTitle"),
                message=_s("issueDrainageCleanoutMessage"),
                locate=None if node is None else IssueLocation(node.sheet_id, node_id=nid),
            )
        )

    # ── 5. Hot-water anti-Legionella return temperature (info) ──────────────
    if res.hot_water_legionella_temp_c is not None:
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind="legionella",
                title=_s("issueLegionellaTitle"),
                message=_fmt(
                    "issueLegionellaMessage",
                    {"temp": _dart_fixed(res.hot_water_legionella_temp_c, 0)},
                ),
            )
        )

    # ── 5a-bis. Sprinkler demand vs scheduled fire pump (warning) ───────────
    sp_pump = res.sprinkler_pump_check
    if sp_pump is not None and sp_pump.flow_short:
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind="sprinkler-flow-exceeds-fire-pump",
                title=_s("issueSprinklerFlowTitle"),
                message=_fmt(
                    "issueSprinklerFlowMessage",
                    {
                        "demand": _dart_fixed(sp_pump.demand_lps, 1),
                        "pump": _dart_fixed(sp_pump.pump_lps, 1),
                    },
                ),
            )
        )
    if sp_pump is not None and sp_pump.head_short:
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind="sprinkler-head-exceeds-fire-pump",
                title=_s("issueSprinklerHeadTitle"),
                message=_fmt(
                    "issueSprinklerHeadMessage",
                    {
                        "need": _dart_fixed(sp_pump.required_head_m, 1),
                        "pump": _dart_fixed(sp_pump.pump_head_m, 1),
                    },
                ),
            )
        )

    # ── 5a-bis-2. Fire-water reserve of every fire tank ─────────────────────
    for t in res.fire_tank_reserves:
        args = {
            "tank": tags.get(t.tank_id, t.tank_id),
            "need": _dart_fixed(t.required_litres, 0),
            "flow": _dart_fixed(t.reserve.rated_flow.in_liters_per_second, 2),
            "min": _dart_fixed(t.reserve.duration_min, 0),
            "cap": _dart_fixed(t.capacity_litres or 0.0, 0),
        }
        if t.verdict == FireTankVerdict.undersized:
            warnings.append(
                DesignIssue(
                    severity=IssueSeverity.warning,
                    kind=f"fire-tank-undersized:{t.tank_id}",
                    title=_s("issueFireTankUndersizedTitle"),
                    message=_fmt("issueFireTankUndersizedMessage", args),
                    locate=IssueLocation(t.sheet_id, node_id=t.tank_id),
                )
            )
        elif t.verdict == FireTankVerdict.unset:
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind=f"fire-tank-capacity-unset:{t.tank_id}",
                    title=_s("issueFireTankUnsetTitle"),
                    message=_fmt("issueFireTankUnsetMessage", args),
                    locate=IssueLocation(t.sheet_id, node_id=t.tank_id),
                )
            )

    # ── 5a-bis-2b. Fire zone break tanks ────────────────────────────────────
    for bt in res.fire_break_tank_checks:
        args = {
            "tank": tags.get(bt.tank_id, bt.tank_id),
            "zone": str(bt.zone_number),
            "need": _dart_fixed(bt.required_litres, 0),
            "flow": _dart_fixed(bt.requirement.rated_flow.in_liters_per_second, 2),
            "min": _dart_fixed(bt.requirement.duration_min, 0),
            "cap": _dart_fixed(bt.capacity_litres or 0.0, 0),
        }
        if bt.verdict == FireTankVerdict.undersized:
            warnings.append(
                DesignIssue(
                    severity=IssueSeverity.warning,
                    kind=f"fire-break-tank-undersized:{bt.tank_id}",
                    title=_s("issueFireBreakTankUndersizedTitle"),
                    message=_fmt("issueFireBreakTankUndersizedMessage", args),
                    locate=IssueLocation(bt.sheet_id, node_id=bt.tank_id),
                )
            )
        elif bt.verdict == FireTankVerdict.unset:
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind=f"fire-break-tank-capacity-unset:{bt.tank_id}",
                    title=_s("issueFireBreakTankUnsetTitle"),
                    message=_fmt("issueFireBreakTankUnsetMessage", args),
                    locate=IssueLocation(bt.sheet_id, node_id=bt.tank_id),
                )
            )

    # ── 5a-bis-3. Cold-water tank capacity / fill ───────────────────────────
    daily_for_auto = res.daily_demand_litres
    for tf in res.tank_fills:
        if tf.roof and not tf.fill_drawn:
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind=f"roof-tank-fill-undrawn:{tf.tank_id}",
                    title=_s("issueRoofTankFillUndrawnTitle"),
                    message=_fmt(
                        "issueRoofTankFillUndrawnMessage",
                        {"tank": tags.get(tf.tank_id, tf.tank_id)},
                    ),
                    locate=IssueLocation(tf.sheet_id, node_id=tf.tank_id),
                )
            )
            continue
        if tf.capacity_litres is not None or daily_for_auto is not None:
            continue
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=f"tank-capacity-unset:{tf.tank_id}",
                title=_s("issueTankCapacityUnsetTitle"),
                message=_fmt(
                    "issueTankCapacityUnsetMessage",
                    {"tank": tags.get(tf.tank_id, tf.tank_id)},
                ),
                locate=IssueLocation(tf.sheet_id, node_id=tf.tank_id),
            )
        )

    # ── 5a-bis-5. Daily demand unknown ──────────────────────────────────────
    reserve_now = res.water_reserve
    if reserve_now.daily_litres is None and reserve_now.stored_litres is not None:
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind="daily-demand-unset",
                title=_s("issueDailyDemandUnsetTitle"),
                message=_s("issueDailyDemandUnsetMessage"),
            )
        )

    # ── 5a-bis-4. Mains pressure at each meter feeding a ground tank ────────
    for mc in res.mains_pressure_checks:
        if mc.ok:
            continue
        meter = net.node_by_id(mc.meter_id)
        if meter is None:
            continue
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=f"mains-pressure-insufficient:{mc.meter_id}",
                title=_s("issueMainsPressureTitle"),
                message=_fmt(
                    "issueMainsPressureMessage",
                    {
                        "meter": tags.get(mc.meter_id, mc.meter_id),
                        "tank": tags.get(mc.tank_id, mc.tank_id),
                        "avail": _dart_fixed(mc.available.meters, 1),
                        "flow": _dart_fixed(mc.flow.in_liters_per_second, 2),
                        "req": _dart_fixed(mc.required.meters, 2),
                        "lift": _dart_fixed(mc.lift_m, 2),
                        "fric": _dart_fixed(mc.friction_m, 2),
                        "res": _dart_fixed(mc.inlet_residual_m, 1),
                    },
                ),
                locate=IssueLocation(meter.sheet_id, node_id=mc.meter_id),
            )
        )

    # ── 5a-ter. Combined fire system whose sprinkler sets the head (info) ───
    for b in res.fire_system_bases:
        st = b.standpipe
        if not b.sprinkler_governs_combined or st is None:
            continue
        pump = b.duty_pump_id or (b.pump_ids[0] if b.pump_ids else None)
        pump_node = net.node_by_id(pump) if pump is not None else None
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"combined-fire-sprinkler-governs{'' if pump is None else f':{pump}'}",
                title=_s("issueCombinedFireSprinklerGovernsTitle"),
                message=_fmt(
                    "issueCombinedFireSprinklerGovernsMessage",
                    {
                        "sprHead": _dart_fixed(b.head.meters, 1),
                        "sprFlow": _dart_fixed(
                            res.sprinkler_remote_area.remote_area_demand.in_liters_per_second,
                            1,
                        ),
                        "hoseFlow": _dart_fixed(b.flow.in_liters_per_second, 1),
                        "hoseHead": _dart_fixed(st.pump_head.meters, 1),
                    },
                ),
                locate=(
                    None
                    if pump_node is None
                    else IssueLocation(pump_node.sheet_id, node_id=pump_node.id)
                ),
            )
        )

    # ── Round 50: Gravity fire system head insufficient ─────────────────────
    for b in res.fire_system_bases:
        if not b.gravity_head_short:
            continue
        src = (
            net.node_by_id(b.gravity_source_id)
            if b.gravity_source_id is not None
            else None
        )
        assert b.gravity_available_head_m is not None
        assert b.gravity_required_head_m is not None
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=(
                    "fire-gravity-head-insufficient"
                    f"{'' if b.gravity_source_id is None else f':{b.gravity_source_id}'}"
                ),
                title=_s("issueFireGravityHeadTitle"),
                message=_fmt(
                    "issueFireGravityHeadMessage",
                    {
                        "avail": _dart_fixed(
                            max(0.0, b.gravity_available_head_m), 1
                        ),
                        "need": _dart_fixed(b.gravity_required_head_m, 1),
                    },
                ),
                locate=(
                    None if src is None else IssueLocation(src.sheet_id, node_id=src.id)
                ),
            )
        )

    # ── Round 48: Fire pump churn over-pressure (> 350 psi) ─────────────────
    def fire_floor_name(f: int) -> str:
        floors = building.floors
        return floors[f].name if 0 <= f < len(floors) else f"F{f}"

    for fo in res.fire_over_pressure:
        b = fo.basis
        pump = fo.pump_id or b.duty_pump_id or (b.pump_ids[0] if b.pump_ids else None)
        pump_node = net.node_by_id(pump) if pump is not None else None
        share = fo.check.friction_share
        sp = fo.standpipe
        zone_line = next(
            (zl for zl in res.fire_zone_lines if zl.basis is b),
            None,
        )
        zone_prefix = (
            ""
            if zone_line is None
            else _fmt(
                "issueFireZonePrefix",
                {
                    "zone": str(zone_line.zone.number),
                    "floors": (
                        fire_floor_name(zone_line.low_floor)
                        if zone_line.low_floor == zone_line.high_floor
                        else f"{fire_floor_name(zone_line.low_floor)}-{fire_floor_name(zone_line.high_floor)}"
                    ),
                },
            )
        )
        base_kind = (
            "standpipe-system-over-pressure" if sp else "fire-system-over-pressure"
        )
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=f"{base_kind}{'' if pump is None else f':{pump}'}",
                title=_s(
                    "issueStandpipeOverPressureTitle"
                    if sp
                    else "issueFireOverPressureTitle"
                ),
                message=zone_prefix
                + _fmt(
                    "issueStandpipeOverPressureMessage"
                    if sp
                    else "issueFireOverPressureMessage",
                    {
                        "churn": _dart_fixed(fo.check.churn_kpa, 0),
                        "limit": _dart_fixed(k_standpipe_max_system_pressure_kpa, 0),
                        "head": _dart_fixed(b.head.meters, 1),
                        "share": (
                            ""
                            if share is None
                            else _fmt(
                                "issueFireOverPressureShare",
                                {"pct": _dart_fixed(share * 100.0, 0)},
                            )
                        ),
                    },
                ),
                locate=(
                    None
                    if pump_node is None
                    else IssueLocation(pump_node.sheet_id, node_id=pump_node.id)
                ),
            )
        )

    # ── Round 76 / Backlog A-3: Standpipe hose outlet static / residual ─────
    for oo in res.standpipe_outlet_over_pressure:
        pump = oo.pump_id or (oo.basis.pump_ids[0] if oo.basis.pump_ids else None)
        at = net.node_by_id(oo.lowest_outlet_id)
        range_txt = (
            fire_floor_name(oo.low_floor)
            if oo.low_floor == oo.high_floor
            else f"{fire_floor_name(oo.low_floor)}-{fire_floor_name(oo.high_floor)}"
        )
        if not oo.residual:
            infos.append(
                DesignIssue(
                    severity=IssueSeverity.info,
                    kind=f"standpipe-prv-hose-valves:{pump or ''}:{oo.low_floor}-{oo.high_floor}",
                    title=_s("issueStandpipePrvHoseValvesTitle"),
                    message=_fmt(
                        "issueStandpipePrvHoseValvesMessage",
                        {
                            "floors": range_txt,
                            "max": _dart_fixed(oo.max_kpa, 0),
                            "min": _dart_fixed(oo.min_kpa, 0),
                            "limit": _dart_fixed(oo.limit_kpa, 0),
                            "set": _dart_fixed(k_standpipe_prv_set_residual_kpa, 0),
                        },
                    ),
                    locate=None if at is None else IssueLocation(at.sheet_id, node_id=at.id),
                )
            )
            continue
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=(
                    f"{'hose-station-over-residual' if oo.residual else 'standpipe-outlet-over-pressure'}"
                    f":{pump or ''}:{oo.low_floor}-{oo.high_floor}"
                ),
                title=_s(
                    "issueHoseStationOverResidualTitle"
                    if oo.residual
                    else "issueStandpipeOutletOverPressureTitle"
                ),
                message=_fmt(
                    "issueHoseStationOverResidualMessage"
                    if oo.residual
                    else "issueStandpipeOutletOverPressureMessage",
                    {
                        "floors": range_txt,
                        "max": _dart_fixed(oo.max_kpa, 0),
                        "min": _dart_fixed(oo.min_kpa, 0),
                        "limit": _dart_fixed(oo.limit_kpa, 0),
                    },
                ),
                locate=None if at is None else IssueLocation(at.sheet_id, node_id=at.id),
            )
        )

    # ── 5a-quater. Room terminals stale vs room requirement (warning) ───────
    terminal_owner: dict[str, str | None] = {}
    for n in net.nodes:
        if (
            is_supply_air_terminal(n.component)
            or n.component in (NodeComponent.returnGrille, NodeComponent.exhaustGrille)
        ) and n.airflow is not None:
            terminal_owner[n.id] = room_terminal_owner_of(n, rooms)

    terminals_by_room: dict[str, list[NetNode]] = {}
    for n in net.nodes:
        owner = terminal_owner.get(n.id)
        if owner is not None:
            terminals_by_room.setdefault(owner, []).append(n)

    for r in rooms:
        r_sizing = res.room_sizing.get(r.id)
        if r_sizing is None:
            continue
        placed_supply = 0.0
        placed_extract = 0.0
        supply_count = 0
        extract_count = 0
        first_terminal: str | None = None
        for n in terminals_by_room.get(r.id, ()):
            c = n.component
            is_sup = is_supply_air_terminal(c)
            is_ext = c in (NodeComponent.returnGrille, NodeComponent.exhaustGrille)
            if not is_sup and not is_ext:
                continue
            q = n.airflow
            if q is None:
                continue
            if terminal_owner.get(n.id) != r.id:
                continue
            if first_terminal is None:
                first_terminal = n.id
            if is_sup:
                placed_supply += q.cubic_meters_per_second
                supply_count += 1
            else:
                placed_extract += q.cubic_meters_per_second
                extract_count += 1
        if first_terminal is None:
            continue
        req_supply = (
            r_sizing.supply.count * r_sizing.supply.airflow_each.cubic_meters_per_second
        )
        req_extract = (
            r_sizing.return_.count * r_sizing.return_.airflow_each.cubic_meters_per_second
        )

        def is_stale(placed: float, req: float, count: int) -> bool:
            if count == 0:
                return False
            if req <= 0.0:
                return placed > 0.0
            return abs(placed - req) / req > 0.01

        bank: str | None = None
        placed_val = 0.0
        req_val = 0.0
        if is_stale(placed_supply, req_supply, supply_count):
            bank = _s("issueRoomBankSupply")
            placed_val = placed_supply
            req_val = req_supply
        elif is_stale(placed_extract, req_extract, extract_count):
            bank = _s("issueRoomBankExtract")
            placed_val = placed_extract
            req_val = req_extract
        if bank is None:
            continue
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=f"room-terminals-stale:{r.id}",
                title=_s("issueRoomTerminalsStaleTitle"),
                message=_fmt(
                    "issueRoomTerminalsStaleMessage",
                    {
                        "room": r.name if r.name else r.id,
                        "placed": _dart_fixed(placed_val, 3),
                        "required": _dart_fixed(req_val, 3),
                        "bank": bank,
                    },
                ),
                locate=IssueLocation(r.sheet_id, node_id=first_terminal),
            )
        )

    # ── 5a-quinquies. Room trunk over capacity (warning) ────────────────────
    for r in rooms:
        r_sizing = res.room_sizing.get(r.id)
        if r_sizing is None or not r_sizing.trunk_over_capacity:
            continue
        rnd = r_sizing.supply_duct_round
        rct = r_sizing.supply_duct_rect
        if rnd is not None:
            size_str = f"D{int(Decimal(str(rnd.diameter.in_millimeters)).quantize(Decimal(1), rounding=ROUND_HALF_UP))} mm"
        else:
            assert rct is not None
            w_mm = int(Decimal(str(rct.width.in_millimeters)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            h_mm = int(Decimal(str(rct.height.in_millimeters)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            size_str = f"{w_mm}x{h_mm} mm"
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=f"room-trunk-over-capacity:{r.id}",
                title=_s("issueRoomTrunkOverCapacityTitle"),
                message=_fmt(
                    "issueRoomTrunkOverCapacityMessage",
                    {
                        "room": r.name if r.name else r.id,
                        "flow": _dart_fixed(r_sizing.airflow.cubic_meters_per_second, 2),
                        "size": size_str,
                        "velocity": _dart_fixed(
                            r_sizing.supply_duct_velocity.meters_per_second, 1
                        ),
                    },
                ),
                locate=IssueLocation(r.sheet_id),
            )
        )

    # ── 5a-sexies. Too few / too small AC units (warning) ───────────────────
    for r in rooms:
        acs = [
            n
            for n in net.nodes
            if RoomArea.is_ac_component(n.component)
            and room_unit_owner_id(n, rooms) == r.id
        ]
        acs.sort(key=cmp_to_key(lambda a, b: natural_id_compare(a.id, b.id)))
        if not acs:
            continue
        c_load = res.room_cooling_loads.get(r.id)
        if c_load is None:
            continue
        chk = room_cooling_check(load_btu_per_hr=c_load.btu_per_hr, unit_count=len(acs))
        if chk is None or not chk.undersized:
            continue
        top_pk, top_btu = standard_ac_capacities[-1]
        top_pk_str = (
            _dart_fixed(top_pk, 0)
            if top_pk == round(top_pk)
            else _dart_fixed(top_pk, 1)
        )
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=f"room-cooling-undersized:{r.id}",
                title=_s("issueRoomCoolingUndersizedTitle"),
                message=_fmt(
                    "issueRoomCoolingUndersizedMessage",
                    {
                        "room": r.name if r.name else r.id,
                        "load": _dart_fixed(chk.load_btu_per_hr, 0),
                        "count": str(chk.unit_count),
                        "installed": _dart_fixed(chk.installed_btu_per_hr, 0),
                        "top": _dart_fixed(top_btu, 0),
                        "needed": str(chk.units_needed),
                        "topPk": top_pk_str,
                    },
                ),
                locate=IssueLocation(r.sheet_id, node_id=acs[0].id),
            )
        )

    # ── 5a-ter. AC basis honesty (info) ─────────────────────────────────────
    if res.cooling_load_method == CoolingLoadMethod.detailed and has_rooms:
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind="cooling-internal-gains-only",
                title=_s("issueCoolingInternalOnlyTitle"),
                message=_s("issueCoolingInternalOnlyMessage"),
            )
        )

    # ── 5b. Electrical sizing warnings ──────────────────────────────────────
    for w in res.electrical_warnings:
        w_sev_name = getattr(w.severity, "name", str(w.severity))
        if w_sev_name == "error":
            sev = IssueSeverity.critical
        elif w_sev_name == "warning":
            sev = IssueSeverity.warning
        else:
            sev = IssueSeverity.info
        panel_id = getattr(w, "panel_id", None)
        if panel_id is None:
            panel_id = getattr(w, "panelId", None)
        circuit_id = getattr(w, "circuit_id", None)
        if circuit_id is None:
            circuit_id = getattr(w, "circuitId", None)
        issue = DesignIssue(
            severity=sev,
            kind=f"electrical:{w.code}",
            title=_fmt(
                "issueElectricalTitle",
                {"code": electrical_warning_title(w.code, locale=locale)},
            ),
            message=w.message,
            locate=(
                None
                if panel_id is None
                else IssueLocation("", panel_id=panel_id, circuit_id=circuit_id)
            ),
        )
        if sev == IssueSeverity.critical:
            criticals.append(issue)
        elif sev == IssueSeverity.warning:
            warnings.append(issue)
        else:
            infos.append(issue)

    # ── 5c. Unconnected (unfed) electrical panels (warning) ─────────────────
    for ud in res.electrical_unfed_panels:
        p_id = getattr(ud, "panel_id", None) or getattr(ud, "panelId", None)
        panel_obj = next(
            (p for p in res.electrical_panels if getattr(p, "id", None) == p_id),
            None,
        )
        p_name = getattr(panel_obj, "name", None) if panel_obj is not None else None
        se_val = (
            getattr(panel_obj, "service_entrance", None)
            if panel_obj is not None
            else None
        )
        if se_val is None and panel_obj is not None:
            se_val = getattr(panel_obj, "serviceEntrance", None)
        warnings.append(
            DesignIssue(
                severity=IssueSeverity.warning,
                kind=f"unfed-panel:{p_id}",
                title=_s("issueUnfedPanelTitle"),
                message=_fmt(
                    "issueUnfedPanelMessage"
                    if se_val is False
                    else "issueUnfedPanelLegacyMessage",
                    {"panel": p_name or p_id},
                ),
                locate=IssueLocation("", panel_id=p_id),
            )
        )

    # ── 5c'. Electrical items not placed on a layout (info) ─────────────────
    for pd in res.electrical_placement_defects:
        p_id = getattr(pd, "panel_id", None) or getattr(pd, "panelId", None)
        unplaced_count = getattr(pd, "unplaced_load_count", None)
        if unplaced_count is None:
            unplaced_count = getattr(pd, "unplacedLoadCount", 0)
        panel_unplaced = getattr(pd, "panel_unplaced", None)
        if panel_unplaced is None:
            panel_unplaced = getattr(pd, "panelUnplaced", False)
        panel_obj = next(
            (p for p in res.electrical_panels if getattr(p, "id", None) == p_id),
            None,
        )
        p_name = getattr(panel_obj, "name", None) if panel_obj is not None else None
        loads_txt = plural_count(
            unplaced_count, _s("issueNounLoadOne"), _s("issueNounLoadMany")
        )
        if unplaced_count == 0:
            m_key = "issueElectricalUnplacedPanelMessage"
        elif panel_unplaced:
            m_key = "issueElectricalUnplacedBothMessage"
        else:
            m_key = "issueElectricalUnplacedLoadsMessage"
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"electrical-unplaced:{p_id}",
                title=_s("issueElectricalUnplacedTitle"),
                message=_fmt(m_key, {"panel": p_name or p_id, "loads": loads_txt}),
                locate=IssueLocation("", panel_id=p_id),
            )
        )

    # ── 5d. Document-control revision inconsistency (info) ──────────────────
    rev_tag = (doc_control.revision_tag or "").strip()
    if doc_control.revisions and not rev_tag:
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind="revision-tag-missing",
                title=_s("issueRevisionTagMissingTitle"),
                message=_s("issueRevisionTagMissingMessage"),
                locate=IssueLocation("", document_control=True),
            )
        )

    # ── 6. Unverified // VERIFY standards (info) ────────────────────────────
    def add_verify(v: StandardValue[Any]) -> None:
        if not v.is_unverified:
            return
        if v.status != VerificationStatus.secondarySource:
            return
        infos.append(
            DesignIssue(
                severity=IssueSeverity.info,
                kind=f"verify:{v.citation}",
                title=_fmt("issueUnverifiedTitle", {"name": _verify_label(v)}),
                message=_fmt("issueUnverifiedMessage", {"citation": v.citation}),
                is_verify=True,
            )
        )

    for v in plumbing_profile.verify_checklist:
        add_verify(v)
    for v in vent_profile.verify_checklist:
        add_verify(v)
    if res.has_electrical_panels:
        for v in elec_profile.verify_checklist:
            add_verify(v)

    return collapse_issues_per_pipe(net, [*criticals, *warnings, *infos])


# ── Compliance roll-up (`lib/store/compliance_store.dart`) ──────────────────


@dual_kwargs
def build_compliance_summary_from(
    *,
    issues: Sequence[DesignIssue],
    electrical_warnings: Sequence[Any],
    date: str,
    acknowledged: set[str] | frozenset[str] = frozenset(),
    acks: Mapping[str, IssueAck] | None = None,
    nothing_designed: bool = False,
    no_sheets: bool = False,
    no_panels: bool = False,
    pressure_judged: bool = False,
) -> ComplianceSummary:
    """Build the compliance pass/fail roll-up (`compliance_store.dart`)."""
    acks_map = dict(acks) if acks is not None else {}

    def is_fail(i: DesignIssue) -> bool:
        return i.severity in (IssueSeverity.warning, IssueSeverity.critical)

    def is_ack(i: DesignIssue) -> bool:
        return i.is_acknowledgeable and i.key in acknowledged

    accounted_ids: set[int] = set()

    def claim(test: Callable[[DesignIssue], bool]) -> list[DesignIssue]:
        matched = [i for i in issues if test(i)]
        for m in matched:
            accounted_ids.add(id(m))
        return matched

    velocity_warnings = sum(
        1 for i in claim(lambda i: "velocity" in i.kind) if is_fail(i)
    )
    uncalibrated_issues = claim(lambda i: i.kind.startswith("sheet-uncalibrated"))
    calibration_warnings = sum(1 for i in uncalibrated_issues if is_fail(i))
    blank_uncalibrated = len(uncalibrated_issues) - calibration_warnings

    unverified_items = claim(lambda i: i.is_verify)
    open_unverified = sum(1 for i in unverified_items if not is_ack(i))
    ack_unverified = len(unverified_items) - open_unverified

    claim(lambda i: i.kind.startswith("electrical:"))

    pressure_issues = claim(
        lambda i: i.kind in ("downfeed-below-target", "upfeed-below-target")
    )
    pressure_fails = sum(1 for i in pressure_issues if is_fail(i))

    remainder: dict[str, list[DesignIssue]] = {}
    for i in issues:
        if id(i) in accounted_ids:
            continue
        remainder.setdefault(i.title, []).append(i)

    advisory_only = sum(
        len(group) for group in remainder.values() if not any(is_fail(x) for x in group)
    )

    def _warn_sev_name(w: Any) -> str:
        return getattr(w.severity, "name", str(w.severity))

    e_errors = sum(1 for w in electrical_warnings if _warn_sev_name(w) == "error")
    e_warns = sum(1 for w in electrical_warnings if _warn_sev_name(w) == "warning")

    ack_log: list[ComplianceItem] = []
    for i in issues:
        if not is_ack(i):
            continue
        a = acks_map.get(i.key)
        if a is None:
            continue
        meta = ", ".join(part for part in (a.author, a.date) if part)
        detail = a.note if not meta else (meta if not a.note else f"{meta}: {a.note}")
        ack_log.append(
            ComplianceItem(
                category=_fmt("complianceAckEntry", {"label": i.title}),
                passed=True,
                detail=detail,
            )
        )

    items: list[ComplianceItem] = []
    if nothing_designed:
        items.append(
            ComplianceItem(
                category=_s("complianceCategoryDesignContent"),
                passed=False,
                detail=_s("complianceDetailNothingDesigned"),
            )
        )

    items.append(
        ComplianceItem(
            category=_s("complianceCategoryAirVelocity"),
            passed=(velocity_warnings == 0),
            detail=(
                _s(
                    "complianceDetailNaNothingDrawn"
                    if nothing_designed
                    else "complianceDetailAllWithinBand"
                )
                if velocity_warnings == 0
                else _fmt("complianceDetailOutOfBand", {"n": str(velocity_warnings)})
            ),
        )
    )

    if calibration_warnings != 0:
        cal_detail = _fmt(
            "complianceDetailUncalibrated", {"n": str(calibration_warnings)}
        )
    elif blank_uncalibrated != 0:
        cal_detail = _fmt(
            "complianceDetailBlankUncalibrated", {"n": str(blank_uncalibrated)}
        )
    else:
        cal_detail = _s(
            "complianceDetailNaNoSheets"
            if no_sheets
            else "complianceDetailAllCalibrated"
        )
    items.append(
        ComplianceItem(
            category=_s("complianceCategorySheetCalibration"),
            passed=(calibration_warnings == 0),
            detail=cal_detail,
        )
    )

    if pressure_judged or bool(pressure_issues):
        items.append(
            ComplianceItem(
                category=_s("complianceCategorySupplyPressure"),
                passed=(pressure_fails == 0),
                detail=(
                    _s(
                        "complianceDetailPressureMet"
                        if not pressure_issues
                        else "complianceDetailPressureSniMet"
                    )
                    if pressure_fails == 0
                    else plural_count(
                        pressure_fails,
                        _s("complianceNounFindingOne"),
                        _s("complianceNounFindingMany"),
                    )
                ),
            )
        )

    if open_unverified == 0:
        ver_detail = (
            _s("complianceDetailAllVerified")
            if ack_unverified == 0
            else _fmt("complianceDetailAckNoneOpen", {"n": str(ack_unverified)})
        )
    elif ack_unverified == 0:
        ver_detail = _fmt(
            "complianceDetailRequireVerification",
            {
                "values": plural_count(
                    open_unverified,
                    _s("complianceNounValueOne"),
                    _s("complianceNounValueMany"),
                )
            },
        )
    else:
        ver_detail = _fmt(
            "complianceDetailOpenAck",
            {"open": str(open_unverified), "ack": str(ack_unverified)},
        )
    items.append(
        ComplianceItem(
            category=_s("complianceCategoryStandardsVerification"),
            passed=(open_unverified == 0),
            detail=ver_detail,
        )
    )

    for title_key, group in remainder.items():
        fails = sum(1 for x in group if is_fail(x))
        if fails > 0:
            items.append(
                ComplianceItem(
                    category=title_key,
                    passed=False,
                    detail=plural_count(
                        fails,
                        _s("complianceNounFindingOne"),
                        _s("complianceNounFindingMany"),
                    ),
                )
            )

    if advisory_only > 0:
        items.append(
            ComplianceItem(
                category=_s("complianceCategoryAdvisoryNotes"),
                passed=True,
                detail=plural_count(
                    advisory_only,
                    _s("complianceNounAdvisoryNoteOne"),
                    _s("complianceNounAdvisoryNoteMany"),
                ),
            )
        )

    if e_errors == 0:
        if e_warns == 0:
            elec_detail = _s(
                "complianceDetailNaNoPanels"
                if no_panels
                else "complianceDetailNoSizingErrors"
            )
        else:
            elec_detail = _fmt(
                "complianceDetailWarningsNoErrors",
                {
                    "warnings": plural_count(
                        e_warns,
                        _s("complianceNounWarningOne"),
                        _s("complianceNounWarningMany"),
                    )
                },
            )
    else:
        elec_detail = _fmt(
            "complianceDetailErrorsWarnings",
            {
                "errors": plural_count(
                    e_errors,
                    _s("complianceNounErrorOne"),
                    _s("complianceNounErrorMany"),
                ),
                "warnings": plural_count(
                    e_warns,
                    _s("complianceNounWarningOne"),
                    _s("complianceNounWarningMany"),
                ),
            },
        )
    items.append(
        ComplianceItem(
            category=_s("complianceCategoryElectricalSizing"),
            passed=(e_errors == 0 and e_warns == 0),
            detail=elec_detail,
        )
    )

    items.extend(ack_log)
    return ComplianceSummary(date=date, items=items)


@dual_kwargs
def zero_length_sized_edge_count(
    net: Network,
    sizing: Mapping[str, Any],
    calibrations: Mapping[str, ScaleCalibration],
    building: Any,
    mounting: Any,
) -> int:
    count = 0
    for e in net.edges:
        if e.id not in sizing:
            continue
        if edge_blocks_export_as_zero_length(
            e,
            net,
            calibration_by_sheet=calibrations,
            building=building,
            mounting=mounting,
        ):
            count += 1
    return count


export_camel_aliases(globals())
