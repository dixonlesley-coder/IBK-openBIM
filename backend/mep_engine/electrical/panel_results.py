"""Panel- and system-level result records produced by the A4 orchestrator (compute.py).

Ported verbatim from packages/mechx_engine/lib/electrical/panel_results.dart.
"""
from __future__ import annotations

from dataclasses import field
import math
from typing import Any

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.profile import _DartStrEnum
from ..units import ApparentPower, Current, Voltage
from .earthing import EarthingResult, GroundingResult, RcdSpec
from .load_kind import LoadKind
from .results import (
    BreakerResult,
    BusbarResult,
    CableResult,
    NeutralPeBars,
    VoltageDropResult,
)
from .sizing import _dart_fixed, _dart_round


class PhaseAssignment(_DartStrEnum):
    """A circuit's phase assignment after balancing: a single line, or all three."""
    l1 = "l1"
    l2 = "l2"
    l3 = "l3"
    threePhase = "threePhase"

    @property
    def label(self) -> str:
        if self is PhaseAssignment.l1:
            return "L1"
        if self is PhaseAssignment.l2:
            return "L2"
        if self is PhaseAssignment.l3:
            return "L3"
        return "3ph"

    @property
    def is_three_phase(self) -> bool:
        return self is PhaseAssignment.threePhase

    @property
    def isThreePhase(self) -> bool:
        return self.is_three_phase


class WarningSeverity(_DartStrEnum):
    """A validation message severity attached to a panel / system."""
    info = "info"
    warning = "warning"
    error = "error"


@dual_dataclass
class ElectricalWarning:
    """A validation message attached to a panel / system."""
    code: str
    severity: WarningSeverity
    message: str
    panel_id: str | None = None
    circuit_id: str | None = None


@dual_dataclass
class ElectricalCircuitResult:
    """Per-circuit sizing result."""
    circuit_id: str
    name: str
    load_kind: LoadKind
    design_current: Current
    three_phase: bool
    phase: PhaseAssignment
    breaker: BreakerResult
    cable: CableResult
    voltage_drop: VoltageDropResult
    cumulative_drop_percent: float
    grounding: GroundingResult
    rcd: RcdSpec
    design_current_exact_a: float | None = None
    length_m: float = 0.0
    load_w: float = 0.0
    connected_w: float | None = None
    points: int = 1
    run_current: Current | None = None
    line_currents_a: list[float] | None = None
    motor_leads: CableResult | None = None
    motor_leads_pe_csa_mm2: float | None = None
    cable_raised_for_ads: bool = False
    cable_raised_for_downstream_vd: bool = False
    cable_raised_for_selectivity: bool = False
    cable_raised_for_cumulative_vd: bool = False
    vd_cos_phi: float | None = None

    @property
    def design_current_sum_a(self) -> float:
        return (
            self.design_current_exact_a
            if self.design_current_exact_a is not None
            else self.design_current.amperes
        )

    @property
    def connected_w_or_load(self) -> float:
        return self.connected_w if self.connected_w is not None else self.load_w

    @property
    def run_current_a(self) -> Current:
        return self.run_current if self.run_current is not None else self.design_current

    def copy_with(
        self,
        *,
        phase: PhaseAssignment | None = None,
        cumulative_drop_percent: float | None = None,
    ) -> ElectricalCircuitResult:
        """Copy with a new phase assignment + cumulative drop."""
        return ElectricalCircuitResult(
            circuit_id=self.circuit_id,
            name=self.name,
            load_kind=self.load_kind,
            design_current=self.design_current,
            design_current_exact_a=self.design_current_exact_a,
            three_phase=self.three_phase,
            phase=phase if phase is not None else self.phase,
            breaker=self.breaker,
            cable=self.cable,
            voltage_drop=self.voltage_drop,
            cumulative_drop_percent=(
                cumulative_drop_percent
                if cumulative_drop_percent is not None
                else self.cumulative_drop_percent
            ),
            grounding=self.grounding,
            rcd=self.rcd,
            length_m=self.length_m,
            load_w=self.load_w,
            connected_w=self.connected_w,
            points=self.points,
            run_current=self.run_current,
            line_currents_a=self.line_currents_a,
            motor_leads=self.motor_leads,
            motor_leads_pe_csa_mm2=self.motor_leads_pe_csa_mm2,
            cable_raised_for_ads=self.cable_raised_for_ads,
            cable_raised_for_downstream_vd=self.cable_raised_for_downstream_vd,
            cable_raised_for_selectivity=self.cable_raised_for_selectivity,
            cable_raised_for_cumulative_vd=self.cable_raised_for_cumulative_vd,
            vd_cos_phi=self.vd_cos_phi,
        )


@dual_kwargs
def voltage_drop_over_limit(
    c: ElectricalCircuitResult,
    *,
    is_feeder: bool,
) -> bool:
    """Whether a sized way's voltage drop is OVER its limit."""
    if not c.voltage_drop.within_limit:
        return True
    if is_feeder:
        return False
    return c.cumulative_drop_percent > c.voltage_drop.limit_percent + 1e-9


@dual_dataclass
class IncomerResult:
    """The incoming device for a panel."""
    breaker: BreakerResult
    poles: int
    sizing_current: Current | None = None

    @property
    def over_range(self) -> bool:
        return (
            self.sizing_current is not None
            and self.breaker.rating_a.amperes + 1e-9 < self.sizing_current.amperes
        )


k_incomer_over_range_token: str = "OVER RANGE"


@dual_kwargs
def incomer_over_range_suffix(
    incomer: IncomerResult,
    *,
    with_needs: bool = True,
    language: Any = None,
) -> str:
    """Round 24 — suffix appended to a saturated incomer whose ladder topped out."""
    if not incomer.over_range:
        return ""
    lang = str(getattr(language, "value", language)).lower() if language is not None else ""
    is_id = lang in ("id", "indonesian")
    is_bi = lang in ("bilingual",)
    if is_id:
        mark = "DI ATAS RENTANG"
    elif is_bi:
        mark = "OVER RANGE / DI ATAS RENTANG"
    else:
        mark = k_incomer_over_range_token

    if not with_needs:
        return f" {mark}"
    assert incomer.sizing_current is not None
    a = incomer.sizing_current.amperes
    needs = str(_dart_round(a)) if a == float(_dart_round(a)) else _dart_fixed(a, 1)
    if is_id:
        return f" {mark} (perlu {needs}A)"
    if is_bi:
        return f" {mark} (needs / perlu {needs}A)"
    return f" {k_incomer_over_range_token} (needs {needs}A)"


@dual_dataclass
class BusbarSectionResult:
    """One busbar section a panel's ways are grouped onto (radially fed from incomer)."""
    index: int
    circuit_ids: list[str]
    ways: int
    section_current: Current
    busbar: BusbarResult
    manual_break: bool


@dual_dataclass
class PhaseBalanceResult:
    """Per-phase line currents (A) and the resulting imbalance."""
    l1: float
    l2: float
    l3: float
    imbalance_percent: float
    imbalance_reducible: bool = False


@dual_dataclass
class ElectricalPanelResult:
    """One panel's full sizing result."""
    panel_id: str
    name: str
    system: Any
    circuits: list[ElectricalCircuitResult]
    incomer: IncomerResult
    busbar: BusbarResult
    busbar_sections: list[BusbarSectionResult]
    neutral_pe_bars: NeutralPeBars
    connected_w: float
    demand_w: float
    demand_current: Current
    phase_balance: PhaseBalanceResult
    warnings: list[ElectricalWarning]
    tag: str | None = None
    demand_va: float = 0.0
    future_load_w: float = 0.0
    headroom_applied: bool = False
    spare_ways_reserved: int = 0
    capacitor_current_a: float = 0.0
    largest_downstream_run_a: float = 0.0
    largest_downstream_run_lines_a: list[float] | None = None
    diversity_factor: float = 1.0

    def demand_va_or_estimate(self, *, fallback_pf: float = 0.85) -> float:
        if self.demand_va > 0.0:
            return self.demand_va
        return self.demand_w / fallback_pf if fallback_pf > 0.0 else self.demand_w

    @property
    def metering_current(self) -> Current:
        return (
            self.busbar.total_current_a
            if self.busbar.total_current_a.amperes > self.demand_current.amperes
            else self.demand_current
        )

    @property
    def imbalance_percent(self) -> float:
        return self.phase_balance.imbalance_percent

    @property
    def is_diversified(self) -> bool:
        return self.diversity_factor < 1.0 - 1e-9

    @property
    def diversified_demand_current(self) -> Current:
        return Current(self.demand_current.amperes * self.diversity_factor)


@dual_dataclass
class SupplySummary:
    """A simple supply / connected-power summary for the project."""
    connected_w: float
    demand_w: float
    demand_va: ApparentPower
    system: Any
    voltage: Voltage


k_selectivity_growth_max_rungs: int = 2


class SelectivityRefusal(_DartStrEnum):
    """Bounded B-1 — why an auto-sized feeder's selectivity growth was refused."""
    cableSteps = "cableSteps"
    upstreamIncomer = "upstreamIncomer"
    disconnection = "disconnection"


@dual_dataclass
class ElectricalSystemResult:
    """The whole-project result."""
    project_id: str
    panels: dict[str, ElectricalPanelResult]
    order: list[str]
    total_demand_w: float
    supply: SupplySummary
    earthing: EarthingResult
    warnings: list[ElectricalWarning]
    feeder_floors_applied: set[str] = field(default_factory=set)
    feeder_floors_capped: set[str] = field(default_factory=set)
    genset_ads_floor_kva: float | None = None
    feeder_selectivity_refused: dict[str, SelectivityRefusal] = field(default_factory=dict)


_SQRT3: float = 1.7320508075688772


def _is_three_phase_system(system: Any) -> bool:
    return str(getattr(system, "value", system)) == "threePhase"


def line_current_for_capacity_a(va: float, system: Any, volts: float) -> float:
    """Round 35 — line current (A) a supply of va passes at a board of system / volts."""
    if volts <= 0.0:
        return 0.0
    return va / (_SQRT3 * volts) if _is_three_phase_system(system) else va / volts


def capacity_for_line_current_va(amps: float, system: Any, volts: float) -> float:
    """Exact inverse of line_current_for_capacity_a."""
    return (_SQRT3 * volts * amps) if _is_three_phase_system(system) else (volts * amps)


export_camel_aliases(globals())
