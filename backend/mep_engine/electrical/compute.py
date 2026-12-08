"""A4 panel / system orchestrator — the pure heart of the electrical domain.

Ported verbatim from packages/mechx_engine/lib/electrical/compute.dart (PanelMaker
`engine/{computePanel,computeSystem,phase,busbar}.ts`). Walks the panel feeder tree
bottom-up, sizes every circuit with the A3 primitives, balances phases, sizes the
incomer + busbar (with section splitting), aggregates diversified demand upstream,
accumulates cumulative voltage drop down the tree, and designs the installation
earthing system.

``compute_panel`` / ``compute_system`` are the ONLY constructors of the result types
in ``panel_results``. Both snake_case and Dart camelCase identifiers are exported.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, NamedTuple, Sequence

from ..geometry.building import BuildingLevels
from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.puil import (
    BreakerClass,
    BreakerCurve,
    CableInstallMethod,
    ConductorInsulation,
    ConductorMaterial,
    ElectricalStandardsProfile,
    PuilProfile,
)
from ..units import ApparentPower, Current, Length, Power, Voltage
from .busbar import (
    busbar_default_clearing_time_s,
    check_busbar_withstand,
    neutral_bar_spec,
    parallel_bar_factor,
    size_busbar,
    size_neutral_pe_bars,
)
from .cable_family import default_cable_family, insulation_for_cable_type
from .connectivity import study_service_root_ids
from .control.starter import StarterType, effective_starter_type
from .earthing import (
    EarthingSystem,
    GroundingResult,
    RcdSpec,
    RcdType,
    TtFeederRcdBasis,
    circuit_rcd,
    compute_earthing,
    rcd_type_rank,
    recommended_rcd_type,
    size_grounding,
    tt_feeder_rcd_ma,
    tt_feeder_rcd_ma_above,
    tt_feeder_rcd_selective,
    tt_feeder_rcd_selective_above,
    tt_final_rcd_ma,
)
from .fault import (
    FaultStudyResult,
    Impedance,
    breaking_capacity_ka,
    cold_max_fault_impedance,
    conductor_impedance,
    default_lv_utility_fault_ka,
    fault_basis_line_voltage_v,
    fault_study,
    feeder_neutral_impedance,
    k_mccb_magnetic_trip_multiple,
    selectivity_ratio,
    solved_run_length_m,
    source_impedance_from_isc,
    sub_panel_bus_fault_a,
)
from .geo_length import resolve_circuit_length, resolve_circuit_length_detailed
from .harmonics import neutral_oversize_factor
from .headroom import HeadroomSpec
from .load_kind import (
    LoadKind,
    k_assumed_motor_efficiency,
    k_capacitor_switching_factor,
    load_defaults,
    motor_three_phase_kw,
    single_phase_max_w,
)
from .model import (
    CircuitRole,
    ElectricalCircuit,
    ElectricalPanel,
    ElectricalProject,
    ElectricalSystem,
    PanelSource,
    PhaseLine,
    SupplyKind,
)
from .panel_results import (
    BusbarSectionResult,
    ElectricalCircuitResult,
    ElectricalPanelResult,
    ElectricalSystemResult,
    ElectricalWarning,
    IncomerResult,
    PhaseAssignment,
    PhaseBalanceResult,
    SelectivityRefusal,
    SupplySummary,
    WarningSeverity,
    k_selectivity_growth_max_rungs,
    line_current_for_capacity_a,
)
from .results import (
    BreakerResult,
    BusbarResult,
    BusbarWithstand,
    CableResult,
    VoltageDropResult,
    k_star_delta_internal_wiring_m,
)
from .sizing import (
    CableVoltageDropConstraint,
    _dart_fixed,
    _dart_round,
    _fmt,
    breaker_curve_for,
    derating_factor,
    grouping_factor,
    load_current,
    round_to,
    select_breaker,
    size_cable,
    voltage_drop,
)
from .sources import k_generator_kva
from .supply_design import declared_service_transformer, pln_daya_va_1ph, service_sections
from .ups import k_ups_efficiency, k_ups_input_factor, k_ups_recharge_allowance

# The LV line voltage (V) of a PLN 3-phase service (230/400 V system) — the
# basis a declared 3φ-only daya is converted on when the service-entrance board
# is single-phase (Round 38). // VERIFY — secondarySource.
k_three_phase_service_line_voltage_v: float = 400.0

# Round 39 — the smallest MCCB frame rating (A). // VERIFY — notAnSniClause.
k_mccb_min_frame_a: float = 16.0

# Practical building power factor used to convert demand kW -> kVA for the
# supply summary (PanelMaker ASSUMED_BUILDING_PF). Not a PUIL clause.
assumed_building_pf: float = 0.85

# Round 37 — the current-carrying-capacity reduction for a cable whose NEUTRAL
# carries triplen-harmonic current (IEC 60364-5-52 Table E.52.1: 0.86).
k_four_loaded_conductor_factor: float = 0.86


class FedNeutralLoad(NamedTuple):
    """Round 37 — a fed 3φ board's triplen-neutral condition carried up to its feeder."""
    factor: float
    worst_phase_a: float
    triplen_fraction: float

    @property
    def worstPhaseA(self) -> float:
        return self.worst_phase_a

    @property
    def triplenFraction(self) -> float:
        return self.triplen_fraction


def _mcb_below_bus_fault(b: BreakerResult, bus_fault: Current | None) -> bool:
    if b.device_class != BreakerClass.mcb or bus_fault is None:
        return False
    mcb_top_ka = breaking_capacity_ka[BreakerClass.mcb][-1]
    return bus_fault.amperes / 1000.0 > mcb_top_ka + 1e-9


@dual_kwargs
def fault_aware_breaker_class(
    b: BreakerResult,
    bus_fault: Current | None,
    *,
    max_rating_a: Current | None = None,
    allow_class_change: bool = True,
) -> BreakerResult:
    """Rating <= 63 A is an MCB only while the MCB breaking ladder covers the bus fault."""
    if not _mcb_below_bus_fault(b, bus_fault):
        return b
    if not allow_class_change:
        return b
    rating = b.rating_a.amperes
    if rating < k_mccb_min_frame_a - 1e-9:
        if b.overridden:
            return b
        if max_rating_a is not None and k_mccb_min_frame_a > max_rating_a.amperes + 1e-9:
            return b
        rating = k_mccb_min_frame_a
    return BreakerResult(
        rating_a=Current(rating),
        device_class=BreakerClass.mccb,
        curve=b.curve,
        overridden=b.overridden,
    )


def mcb_needs_backup_protection(chosen: BreakerResult, bus_fault: Current | None) -> bool:
    """True when fault_aware_breaker_class had to KEEP an MCB on a too-high-fault bus."""
    return _mcb_below_bus_fault(chosen, bus_fault)


def service_entrance_capacity_va(project: ElectricalProject) -> float | None:
    """Declared connection capacity (VA) the SERVICE-ENTRANCE board is rated for."""
    cap_q = project.supply_capacity_va
    cap = cap_q.volt_amperes if cap_q is not None else None
    if cap is None or cap <= 0:
        return None
    if declared_service_transformer(project) is None:
        return cap
    return cap / service_sections(project)


# ── phase determination ─────────────────────────────────────────────────────


@dual_kwargs
def circuit_is_three_phase(
    *,
    panel_system: ElectricalSystem,
    kind: LoadKind,
    load_w: float,
    motor_kw: float | None = None,
    phases: int | None = None,
    is_feeder: bool = False,
) -> bool:
    """Whether a circuit is supplied three-phase (phase.ts circuitIsThreePhase)."""
    if panel_system == ElectricalSystem.singlePhase:
        return False
    if is_feeder or kind == LoadKind.feeder:
        return True
    if phases is not None:
        return phases == 3
    d = load_defaults[kind]
    if d.motor_like:
        kw = motor_kw if motor_kw is not None else load_w / 1000
        return kw >= motor_three_phase_kw
    return load_w > single_phase_max_w


# ── phase balancing ─────────────────────────────────────────────────────────


class _PhaseCircuit:
    """One circuit's loading for the balancer."""

    __slots__ = ("id", "three_phase", "current_a", "pinned", "lines")

    def __init__(
        self,
        id: str,
        three_phase: bool,
        current_a: float,
        pinned: PhaseLine | None,
        *,
        lines: list[float] | None = None,
    ) -> None:
        self.id = id
        self.three_phase = three_phase
        self.current_a = current_a
        self.pinned = pinned
        self.lines = lines


@dataclass(frozen=True)
class PhaseBalance:
    """The balance assignment + per-line currents + imbalance."""
    l1: float
    l2: float
    l3: float
    imbalance_percent: float
    assignment: dict[str, PhaseAssignment]

    @property
    def imbalancePercent(self) -> float:
        return self.imbalance_percent


_LINE_ASSIGN: dict[PhaseLine, PhaseAssignment] = {
    PhaseLine.l1: PhaseAssignment.l1,
    PhaseLine.l2: PhaseAssignment.l2,
    PhaseLine.l3: PhaseAssignment.l3,
}


def _line_assign(line: PhaseLine) -> PhaseAssignment:
    return _LINE_ASSIGN[line]


def _prior_line(prior: Mapping[str, PhaseAssignment], id: str) -> PhaseLine | None:
    a = prior.get(id)
    if a == PhaseAssignment.l1:
        return PhaseLine.l1
    if a == PhaseAssignment.l2:
        return PhaseLine.l2
    if a == PhaseAssignment.l3:
        return PhaseLine.l3
    return None


_KEYS3 = [PhaseLine.l1, PhaseLine.l2, PhaseLine.l3]


def _line_index(p: PhaseLine) -> int:
    return 0 if p == PhaseLine.l1 else (1 if p == PhaseLine.l2 else 2)


def _list_eq(a: Sequence[int], b: Sequence[int]) -> bool:
    return len(a) == len(b) and all(x == y for x, y in zip(a, b))


@dual_kwargs
def balance_phases(
    circuits: list[_PhaseCircuit],
    system: ElectricalSystem,
    *,
    prior: Mapping[str, PhaseAssignment] | None = None,
    reassign_threshold_a: float = 0.0,
) -> PhaseBalance:
    """Distribute single-phase circuits across L1/L2/L3 (greedy LPT + local search)."""
    prior = prior or {}
    seeded_result = _balance_phases_once(
        circuits, system, prior=prior, reassign_threshold_a=reassign_threshold_a
    )
    if not prior or system != ElectricalSystem.threePhase:
        return seeded_result
    fresh = _balance_phases_once(circuits, system)

    def worst(b: PhaseBalance) -> float:
        return max(b.l1, max(b.l2, b.l3))

    chosen = fresh if abs(worst(seeded_result) - worst(fresh)) > 1e-9 else seeded_result
    return _minimise_prior_moves(circuits, chosen, prior)


def _minimise_prior_moves(
    circuits: list[_PhaseCircuit],
    chosen: PhaseBalance,
    prior: Mapping[str, PhaseAssignment],
) -> PhaseBalance:
    def idx_of(a: PhaseAssignment | None) -> int:
        if a == PhaseAssignment.l2:
            return 1
        if a == PhaseAssignment.l3:
            return 2
        return 0

    singles = sorted(
        (c for c in circuits if not c.three_phase and c.pinned is None),
        key=lambda c: c.id,
    )
    chosen_pick = [idx_of(chosen.assignment.get(c.id)) for c in singles]
    prior_pick: list[int] = []
    for c in singles:
        pl = _prior_line(prior, c.id)
        prior_pick.append(-1 if pl is None else _line_index(pl))
    any_off = False
    for i in range(len(singles)):
        if prior_pick[i] >= 0 and chosen_pick[i] != prior_pick[i]:
            any_off = True
    if not any_off:
        return chosen

    base = [0.0, 0.0, 0.0]
    for c in circuits:
        if c.three_phase:
            ls = c.lines
            base[0] += ls[0] if ls else c.current_a
            base[1] += ls[1] if ls else c.current_a
            base[2] += ls[2] if ls else c.current_a
        elif c.pinned is not None:
            base[_line_index(c.pinned)] += c.current_a

    def lines_of(pick: Sequence[int]) -> list[float]:
        l = list(base)
        for i in range(len(singles)):
            l[pick[i]] += singles[i].current_a
        return l

    def worst_of(l: Sequence[float]) -> float:
        return max(l[0], max(l[1], l[2]))

    chosen_lines = lines_of(chosen_pick)
    worst_bound = worst_of(chosen_lines) + 1e-9
    spread_bound = _spread3(chosen_lines[0], chosen_lines[1], chosen_lines[2]) + 1e-9

    def admissible(l: Sequence[float]) -> bool:
        return worst_of(l) <= worst_bound and _spread3(l[0], l[1], l[2]) <= spread_bound

    def moves_of(pick: Sequence[int]) -> int:
        m = 0
        for i in range(len(pick)):
            if prior_pick[i] >= 0 and pick[i] != prior_pick[i]:
                m += 1
        return m

    def score(pick: Sequence[int]) -> tuple[int, float, float, int]:
        l = lines_of(pick)
        other = 0
        for i in range(len(pick)):
            if prior_pick[i] < 0 and pick[i] != chosen_pick[i]:
                other += 1
        return (moves_of(pick), worst_of(l), _spread3(l[0], l[1], l[2]), other)

    def better(a: tuple[int, float, float, int], b: tuple[int, float, float, int]) -> bool:
        if a[0] != b[0]:
            return a[0] < b[0]
        if abs(a[1] - b[1]) > 1e-9:
            return a[1] < b[1]
        if abs(a[2] - b[2]) > 1e-9:
            return a[2] < b[2]
        return a[3] < b[3]

    best = list(chosen_pick)
    best_score = score(best)
    n = len(singles)
    if n <= k_phase_exact_search_max_ways:
        pick = [0] * n
        lines = list(base)
        state = {"best": best, "score": best_score}

        def walk(i: int, moves: int) -> None:
            if moves > state["score"][0]:
                return
            if i == n:
                if not admissible(lines):
                    return
                sc = score(pick)
                if better(sc, state["score"]):
                    state["score"] = sc
                    state["best"] = list(pick)
                return
            if prior_pick[i] >= 0:
                order = [prior_pick[i]] + [p for p in range(3) if p != prior_pick[i]]
            else:
                order = [0, 1, 2]
            for p in order:
                pick[i] = p
                lines[p] += singles[i].current_a
                walk(i + 1, moves + (1 if (prior_pick[i] >= 0 and p != prior_pick[i]) else 0))
                lines[p] -= singles[i].current_a

        walk(0, 0)
        best = state["best"]
        best_score = state["score"]
    else:
        for _ in range(40):
            improved = False
            for i in range(n):
                if prior_pick[i] < 0 or best[i] == prior_pick[i]:
                    continue
                trial = list(best)
                trial[i] = prior_pick[i]
                if admissible(lines_of(trial)) and better(score(trial), best_score):
                    best = trial
                    best_score = score(trial)
                    improved = True
                    continue
                for j in range(n):
                    if j == i or best[j] != prior_pick[i]:
                        continue
                    swap = list(best)
                    swap[i] = best[j]
                    swap[j] = best[i]
                    if admissible(lines_of(swap)) and better(score(swap), best_score):
                        best = swap
                        best_score = score(swap)
                        improved = True
                        break
            if not improved:
                break
    if _list_eq(best, chosen_pick):
        return chosen

    assignment = dict(chosen.assignment)
    for i in range(n):
        assignment[singles[i].id] = _line_assign(_KEYS3[best[i]])
    vals = lines_of(best)
    max_v = max(vals)
    min_v = min(vals)
    avg = (vals[0] + vals[1] + vals[2]) / 3
    imbalance = ((max_v - min_v) / avg) * 100 if avg > 0 else 0.0
    return PhaseBalance(
        l1=round_to(vals[0], 1),
        l2=round_to(vals[1], 1),
        l3=round_to(vals[2], 1),
        imbalance_percent=round_to(imbalance, 1),
        assignment=assignment,
    )


def _balance_phases_once(
    circuits: list[_PhaseCircuit],
    system: ElectricalSystem,
    *,
    prior: Mapping[str, PhaseAssignment] | None = None,
    reassign_threshold_a: float = 0.0,
) -> PhaseBalance:
    prior = prior or {}
    phases: dict[PhaseLine, float] = {PhaseLine.l1: 0.0, PhaseLine.l2: 0.0, PhaseLine.l3: 0.0}
    assignment: dict[str, PhaseAssignment] = {}

    if system == ElectricalSystem.singlePhase:
        l1 = 0.0
        for c in circuits:
            l1 += c.current_a
            assignment[c.id] = PhaseAssignment.l1
        return PhaseBalance(
            l1=round_to(l1, 1), l2=0.0, l3=0.0, imbalance_percent=0.0, assignment=assignment
        )

    for c in circuits:
        if c.three_phase:
            ls = c.lines
            phases[PhaseLine.l1] = phases[PhaseLine.l1] + (ls[0] if ls else c.current_a)
            phases[PhaseLine.l2] = phases[PhaseLine.l2] + (ls[1] if ls else c.current_a)
            phases[PhaseLine.l3] = phases[PhaseLine.l3] + (ls[2] if ls else c.current_a)
            assignment[c.id] = PhaseAssignment.threePhase

    for c in circuits:
        if c.three_phase or c.pinned is None:
            continue
        phases[c.pinned] = phases[c.pinned] + c.current_a
        assignment[c.id] = _line_assign(c.pinned)

    keys = _KEYS3
    singles = sorted(
        (c for c in circuits if not c.three_phase and c.pinned is None),
        key=lambda c: -c.current_a,
    )

    seeded: dict[str, PhaseLine] = {}
    for c in singles:
        line = _prior_line(prior, c.id)
        if line is None:
            continue
        seeded[c.id] = line
        phases[line] = phases[line] + c.current_a
        assignment[c.id] = _line_assign(line)

    for c in singles:
        if c.id in seeded:
            continue
        min_line = PhaseLine.l1
        for p in keys:
            if phases[p] < phases[min_line]:
                min_line = p
        phases[min_line] = phases[min_line] + c.current_a
        assignment[c.id] = _line_assign(min_line)

    def from_assign(a: PhaseAssignment) -> PhaseLine:
        if a == PhaseAssignment.l2:
            return PhaseLine.l2
        if a == PhaseAssignment.l3:
            return PhaseLine.l3
        return PhaseLine.l1

    def spread() -> float:
        vals = [phases[PhaseLine.l1], phases[PhaseLine.l2], phases[PhaseLine.l3]]
        return max(vals) - min(vals)

    def reassign_cost(id: str, frm: PhaseLine, to: PhaseLine) -> float:
        p = seeded.get(id)
        if p is None or frm != p or to == p:
            return 0.0
        return reassign_threshold_a

    for _ in range(40):
        improved = False
        for c in singles:
            frm = from_assign(assignment[c.id])
            for to in keys:
                if to == frm:
                    continue
                before = spread()
                cost = reassign_cost(c.id, frm, to)
                phases[frm] = phases[frm] - c.current_a
                phases[to] = phases[to] + c.current_a
                if spread() < before - cost - 1e-9:
                    assignment[c.id] = _line_assign(to)
                    frm = to
                    improved = True
                else:
                    phases[frm] = phases[frm] + c.current_a
                    phases[to] = phases[to] - c.current_a
        for a in singles:
            for b in singles:
                pa = from_assign(assignment[a.id])
                pb = from_assign(assignment[b.id])
                if a.id == b.id or pa == pb:
                    continue
                before = spread()
                cost = max(reassign_cost(a.id, pa, pb), reassign_cost(b.id, pb, pa))
                phases[pa] = phases[pa] + b.current_a - a.current_a
                phases[pb] = phases[pb] + a.current_a - b.current_a
                if spread() < before - cost - 1e-9:
                    assignment[a.id] = _line_assign(pb)
                    assignment[b.id] = _line_assign(pa)
                    improved = True
                else:
                    phases[pa] = phases[pa] - (b.current_a - a.current_a)
                    phases[pb] = phases[pb] - (a.current_a - b.current_a)
        if not improved:
            break

    # elec-props-3 — EXACT refinement for boards with <= k_phase_exact_search_max_ways singles.
    if len(singles) >= 2 and len(singles) <= k_phase_exact_search_max_ways:
        base = dict(phases)
        for c in singles:
            line = from_assign(assignment[c.id])
            base[line] = base[line] - c.current_a
        lines = [base[PhaseLine.l1], base[PhaseLine.l2], base[PhaseLine.l3]]
        n = len(singles)
        pick = [0] * n
        st: dict[str, Any] = {"best_pick": None, "worst": math.inf, "spread": math.inf}

        def walk(i: int) -> None:
            if i == n:
                worst = max(lines[0], max(lines[1], lines[2]))
                sp = _spread3(lines[0], lines[1], lines[2])
                if worst < st["worst"] - 1e-9 or (
                    worst <= st["worst"] + 1e-9 and sp < st["spread"] - 1e-9
                ):
                    st["worst"] = worst
                    st["spread"] = sp
                    st["best_pick"] = list(pick)
                return
            for p in range(3):
                lines[p] += singles[i].current_a
                pick[i] = p
                walk(i + 1)
                lines[p] -= singles[i].current_a

        walk(0)
        cur_worst = max(phases[PhaseLine.l1], max(phases[PhaseLine.l2], phases[PhaseLine.l3]))
        cur_spread = spread()
        best_worst = st["worst"]
        best_spread = st["spread"]
        better = best_worst < cur_worst - 1e-9 or (
            best_worst <= cur_worst + 1e-9 and best_spread < cur_spread - 1e-9
        )
        clears_stickiness = (
            not seeded
            or cur_worst - best_worst > 1e-9
            or (
                best_worst <= cur_worst + 1e-9
                and cur_spread - best_spread > reassign_threshold_a
            )
        )
        if st["best_pick"] is not None and better and clears_stickiness:
            phases[PhaseLine.l1] = base[PhaseLine.l1]
            phases[PhaseLine.l2] = base[PhaseLine.l2]
            phases[PhaseLine.l3] = base[PhaseLine.l3]
            for i in range(n):
                line = keys[st["best_pick"][i]]
                phases[line] = phases[line] + singles[i].current_a
                assignment[singles[i].id] = _line_assign(line)

    vals = [phases[PhaseLine.l1], phases[PhaseLine.l2], phases[PhaseLine.l3]]
    max_v = max(vals)
    min_v = min(vals)
    avg = (vals[0] + vals[1] + vals[2]) / 3
    imbalance = ((max_v - min_v) / avg) * 100 if avg > 0 else 0.0
    return PhaseBalance(
        l1=round_to(phases[PhaseLine.l1], 1),
        l2=round_to(phases[PhaseLine.l2], 1),
        l3=round_to(phases[PhaseLine.l3], 1),
        imbalance_percent=round_to(imbalance, 1),
        assignment=assignment,
    )


# ── phase-imbalance ACTIONABILITY ───────────────────────────────────────────

# Imbalance (%) above which a 3φ board's phase loading is reported.
k_phase_imbalance_warn_percent: float = 15.0

# Percentage points an assignment must save before the imbalance counts as REDUCIBLE.
k_phase_imbalance_reducible_margin_percent: float = 1.0

# Boards with at most this many single-phase ways get an EXACT minimum-spread search.
k_phase_exact_search_max_ways: int = 10

# Round 48 — up to this many rotatable fed sub-boards the R/S/T relabelling is EXHAUSTIVE.
k_rotation_exhaustive_max_boards: int = 6


def _spread3(a: float, b: float, c: float) -> float:
    return max(a, max(b, c)) - min(a, min(b, c))


def _exact_lines(
    circuits: list[_PhaseCircuit], assignment: Mapping[str, PhaseAssignment]
) -> list[float]:
    """Round 49 — the EXACT (unrounded) L1/L2/L3 sums of circuits under assignment."""
    l = [0.0, 0.0, 0.0]
    for c in circuits:
        if c.three_phase:
            ls = c.lines
            for k in range(3):
                l[k] += ls[k] if ls else c.current_a
            continue
        a = assignment.get(c.id)
        idx = 1 if a == PhaseAssignment.l2 else (2 if a == PhaseAssignment.l3 else 0)
        l[idx] += c.current_a
    return l


def _rotation_holders(id: str, opts: Any, seen: set[str]) -> list[str]:
    """Round 49 — the boards a 'Rotate R/S/T at …' instruction must name for fed board id."""
    p = opts.panel_by_id.get(id)
    if p is None or id in seen:
        return [id]
    seen.add(id)
    own = False
    below: list[str] = []
    for c in p.circuits:
        if c.role != _circuit_role_branch():
            continue
        fed = c.feeds_panel_id
        if fed is not None:
            fed_panel = opts.panel_by_id.get(fed)
            fed_system = opts.panel_systems.get(fed) or (
                fed_panel.system if fed_panel is not None else None
            )
            if fed_system == ElectricalSystem.singlePhase:
                own = True
            elif fed in opts.feeder_line_currents_a:
                below.extend(_rotation_holders(fed, opts, seen))
            continue
        if c.load_kind == LoadKind.spare or c.load_kind == LoadKind.capacitor:
            continue
        if not circuit_is_three_phase(
            panel_system=p.system,
            kind=c.load_kind,
            load_w=c.load_w,
            motor_kw=c.motor_kw,
            phases=c.phases,
        ):
            own = True
    out = ([id] if own else []) + below
    return [id] if not out else out


def _circuit_role_branch() -> Any:
    from .model import CircuitRole

    return CircuitRole.branch


@dual_kwargs
def minimum_phase_spread_a(
    currents: Sequence[float],
    *,
    exact_search_max: int = k_phase_exact_search_max_ways,
    base: Sequence[float] = (0.0, 0.0, 0.0),
) -> float:
    """The smallest line-current spread (A) ANY assignment of currents could reach (exact)."""
    ways = sorted((c for c in currents if c > 0), reverse=True)
    base_equal = abs(base[0] - base[1]) < 1e-12 and abs(base[1] - base[2]) < 1e-12
    if not ways:
        return 0.0 if base_equal else _spread3(base[0], base[1], base[2])

    if len(ways) <= exact_search_max:
        lines = [0.0, 0.0, 0.0] if base_equal else list(base)
        st = {"best": math.inf}
        n = len(ways)

        def walk(i: int) -> None:
            if i == n:
                s = _spread3(lines[0], lines[1], lines[2])
                if s < st["best"]:
                    st["best"] = s
                return
            lanes = 1 if (i == 0 and base_equal) else 3
            for p in range(lanes):
                lines[p] += ways[i]
                walk(i + 1)
                lines[p] -= ways[i]

        walk(0)
        return st["best"]

    free_circuits: list[_PhaseCircuit] = []
    if not base_equal:
        free_circuits.append(_PhaseCircuit("#base", True, 0.0, None, lines=list(base)))
    for i, w in enumerate(ways):
        free_circuits.append(_PhaseCircuit(f"#{i}", False, w, None))
    free = balance_phases(free_circuits, ElectricalSystem.threePhase)
    l = _exact_lines(free_circuits, free.assignment)
    return _spread3(l[0], l[1], l[2])


# ── busbar section splitting ────────────────────────────────────────────────


class _BusbarWayLoad:
    """One outgoing way's loading, for grouping ways onto busbar sections."""

    __slots__ = ("id", "design_current_a", "three_phase", "phase", "break_before", "device_rating_a")

    def __init__(
        self,
        id: str,
        design_current_a: float,
        three_phase: bool,
        phase: PhaseAssignment,
        break_before: bool,
        device_rating_a: float = 0.0,
    ) -> None:
        self.id = id
        self.design_current_a = design_current_a
        self.three_phase = three_phase
        self.phase = phase
        self.break_before = break_before
        self.device_rating_a = device_rating_a


def _section_worst_phase_a(ways: Sequence[_BusbarWayLoad], system: ElectricalSystem) -> float:
    if system != ElectricalSystem.threePhase:
        s = 0.0
        for w in ways:
            s = s + w.design_current_a
        return s
    l1 = l2 = l3 = 0.0
    for w in ways:
        if w.three_phase:
            l1 += w.design_current_a
            l2 += w.design_current_a
            l3 += w.design_current_a
        elif w.phase == PhaseAssignment.l2:
            l2 += w.design_current_a
        elif w.phase == PhaseAssignment.l3:
            l3 += w.design_current_a
        else:
            l1 += w.design_current_a
    return max(l1, max(l2, l3))


@dual_kwargs
def split_busbar_sections(
    profile: ElectricalStandardsProfile,
    ways: Sequence[_BusbarWayLoad],
    *,
    max_ways: int,
    max_section_current_a: Current,
    system: ElectricalSystem,
    min_csa_mm2: float = 0.0,
    fault_ka: float = 0.0,
    clearing_time_s: float | None = None,
) -> list[BusbarSectionResult]:
    """Divide a panel's outgoing ways into capacity-bounded busbar sections (busbar.ts)."""
    if clearing_time_s is None:
        clearing_time_s = busbar_default_clearing_time_s
    cap = max(1, max_ways)
    sections: list[BusbarSectionResult] = []
    st: dict[str, Any] = {"group": [], "manual": False}

    def flush() -> None:
        group: list[_BusbarWayLoad] = st["group"]
        if not group:
            return
        current_a = round_to(_section_worst_phase_a(group, system), 1)
        device_floor_a = 0.0
        for w in group:
            device_floor_a = max(device_floor_a, w.device_rating_a)
        sections.append(
            BusbarSectionResult(
                index=len(sections) + 1,
                circuit_ids=[w.id for w in group],
                ways=len(group),
                section_current=Current(current_a),
                busbar=size_busbar(
                    profile,
                    Current(current_a),
                    min_ampacity_a=Current(device_floor_a),
                    min_csa_mm2=min_csa_mm2,
                    fault_ka=fault_ka,
                    clearing_time_s=clearing_time_s,
                ),
                manual_break=st["manual"],
            )
        )
        st["group"] = []
        st["manual"] = False

    for w in ways:
        manual = w.break_before
        if st["group"]:
            over_ways = len(st["group"]) + 1 > cap
            over_current = (
                _section_worst_phase_a([*st["group"], w], system) > max_section_current_a.amperes
            )
            if manual or over_ways or over_current:
                flush()
                if manual:
                    st["manual"] = True
        st["group"].append(w)
    flush()

    if not sections:
        sections.append(
            BusbarSectionResult(
                index=1,
                circuit_ids=[],
                ways=0,
                section_current=Current(0),
                busbar=size_busbar(profile, Current(0)),
                manual_break=False,
            )
        )
    return sections


# ── per-circuit computation ─────────────────────────────────────────────────

# Round 56 — the ADS conductor-growth bounds for a FINAL way: at most this many
# section rungs above the load-sized cable …
k_ads_csa_growth_max_rungs: int = 6

# … and never above this section (mm²). // VERIFY notAnSniClause.
k_ads_csa_growth_max_mm2: float = 35.0


@dual_dataclass
class ComputePanelOptions:
    """Options threaded into compute_panel by compute_system."""
    # Aggregated downstream diversified demand (W) keyed by the child panel id a feeder serves.
    feeder_load_w: dict = field(default_factory=dict)
    # Each panel's system, so a feeder follows the panel it FEEDS.
    panel_systems: dict = field(default_factory=dict)
    earthing_system: EarthingSystem = EarthingSystem.tnCs
    # Prospective 3-phase symmetrical fault current at this panel's bus (A).
    fault_level_a: Current | None = None
    # Round 73 — prospective fault at this bus with the standby GENSET as origin.
    genset_withstand_fault_level_a: Current | None = None
    busbar_clearing_time_s: float = busbar_default_clearing_time_s
    soil_thermal_resistivity_km_w: float | None = None
    calibration_by_sheet: dict = field(default_factory=dict)
    building: BuildingLevels | None = None
    panel_by_id: dict = field(default_factory=dict)
    diversity_library: Any | None = None
    prior_assignment: dict = field(default_factory=dict)
    phase_reassign_threshold_a: float = 0.0
    feeder_breaker_floor_a: dict = field(default_factory=dict)
    feeder_breaker_cap_a: dict = field(default_factory=dict)
    mccb_frame_raise_refused_ids: set = field(default_factory=set)
    ads_csa_floor_mm2: dict = field(default_factory=dict)
    feeder_vd_csa_floor_mm2: dict = field(default_factory=dict)
    selectivity_csa_min_mm2: dict = field(default_factory=dict)
    selectivity_raise_refused_ids: set = field(default_factory=set)
    service_min_current_a: float | None = None
    feeder_power_factor: dict = field(default_factory=dict)
    feeder_capacitor_floor_a: dict = field(default_factory=dict)
    tt_feeder_rcd: dict = field(default_factory=dict)
    feeder_line_currents_a: dict = field(default_factory=dict)
    feeder_neutral_load: dict = field(default_factory=dict)
    feeder_largest_run_a: dict = field(default_factory=dict)
    feeder_largest_run_lines_a: dict = field(default_factory=dict)


def _effective_install_method(c: ElectricalCircuit, panel: ElectricalPanel) -> CableInstallMethod:
    from .containment import effective_install_method

    return effective_install_method(c, panel)


@dual_kwargs
def effective_demand_factor(
    c: ElectricalCircuit,
    *,
    library: Any | None = None,
    diversity_library_id: str | None = None,
) -> float:
    """The occupancy-keyed library factor when supplied AND set, else the circuit's own."""
    if (
        library is None
        or diversity_library_id is None
        or c.is_feeder
        or c.demand_factor_user_set
        or c.demand_factor == 0
        or not library.has_occupancy(diversity_library_id)
    ):
        return c.demand_factor
    return library.demand_factor_for(diversity_library_id, c.load_kind, fallback=c.demand_factor)


@dual_kwargs
def circuit_connected_w(
    c: ElectricalCircuit,
    *,
    library: Any | None = None,
    diversity_library_id: str | None = None,
) -> float:
    """A leaf circuit's connected demand (W) — the ELECTRICAL INPUT power × demand factor."""
    if c.load_kind == LoadKind.capacitor or c.load_kind == LoadKind.spare:
        return 0.0
    is_motor = c.load_kind in (LoadKind.motor, LoadKind.pump) and c.motor_kw is not None
    if c.fla_override_a is not None:
        base_w = c.load_w
    elif is_motor:
        base_w = c.motor_kw * 1000 / k_assumed_motor_efficiency
    else:
        base_w = c.load_w
    return base_w * effective_demand_factor(
        c, library=library, diversity_library_id=diversity_library_id
    )


def circuit_undiversified_w(c: ElectricalCircuit) -> float:
    """Round 25 — the UNDIVERSIFIED connected input (W) of a way."""
    if c.load_kind == LoadKind.capacitor or c.load_kind == LoadKind.spare:
        return 0.0
    is_motor = c.load_kind in (LoadKind.motor, LoadKind.pump) and c.motor_kw is not None
    if c.fla_override_a is None and is_motor:
        return c.motor_kw * 1000 / k_assumed_motor_efficiency
    return c.load_w


def _effective_load_w(c: ElectricalCircuit, panel: ElectricalPanel, opts: ComputePanelOptions) -> float:
    if c.feeds_panel_id is not None and c.feeds_panel_id in opts.feeder_load_w:
        return opts.feeder_load_w[c.feeds_panel_id]
    return circuit_connected_w(
        c, library=opts.diversity_library, diversity_library_id=panel.diversity_library_id
    )


def _single_phase_non_linear_fraction(
    comps: Sequence[Any], *, feeder_triplen_share: Mapping[str, float] | None = None
) -> float:
    """The panel's SINGLE-PHASE non-linear demand share (0–1) for the triplen-neutral oversize."""
    feeder_triplen_share = feeder_triplen_share or {}
    total = 0.0
    single_phase_non_linear = 0.0
    for cm in comps:
        if cm.result.load_kind == LoadKind.spare:
            continue
        w = max(0.0, _balance_current_a(cm.result))
        total += w
        if cm.non_linear and not cm.three_phase:
            single_phase_non_linear += w
        else:
            share = feeder_triplen_share.get(cm.result.circuit_id)
            if share is not None:
                single_phase_non_linear += w * share
    if total <= 0:
        return 0.0
    return round_to(single_phase_non_linear / total, 3)


def _balance_current_a(r: ElectricalCircuitResult) -> float:
    """The line current a way adds to the PHASE balance (capacitor contributes 0)."""
    return 0.0 if r.load_kind == LoadKind.capacitor else r.design_current_sum_a


def _busbar_way_current_a(
    r: ElectricalCircuitResult,
    c: ElectricalCircuit,
    feeder_capacitor_floor_a: Mapping[str, float],
) -> float:
    """Round 15 — the current a busbar SECTION must carry for one way."""
    a = r.design_current_sum_a
    if c.load_kind == LoadKind.capacitor:
        a *= k_capacitor_switching_factor
    fed = c.feeds_panel_id
    floor = feeder_capacitor_floor_a.get(fed) if fed is not None else None
    if floor is not None and floor > a:
        a = floor
    return a


def _spread_single_phase_banks(
    balance: PhaseBalance,
    *,
    panel: ElectricalPanel,
    branches: Sequence[ElectricalCircuit],
    three_phase_of: Mapping[str, bool],
    feeder_capacitor_floor_a: Mapping[str, float] | None = None,
    panel_systems: Mapping[str, ElectricalSystem] | None = None,
) -> PhaseBalance:
    """Round 15 — spread a 3φ board's UNPINNED single-phase capacitor banks across L1/L2/L3."""
    feeder_capacitor_floor_a = feeder_capacitor_floor_a or {}
    if panel.system != ElectricalSystem.threePhase:
        return balance
    phase_v = round_to(panel.voltage.volts / math.sqrt(3), 0)

    def line_of(a: PhaseAssignment | None) -> int | None:
        if a == PhaseAssignment.l1:
            return 0
        if a == PhaseAssignment.l2:
            return 1
        if a == PhaseAssignment.l3:
            return 2
        return None

    tally = [0.0, 0.0, 0.0]
    free: list[tuple[str, float]] = []
    for c in branches:
        if three_phase_of.get(c.id, True):
            continue
        if c.feeds_panel_id is not None:
            f = feeder_capacitor_floor_a.get(c.feeds_panel_id)
            idx = line_of(balance.assignment.get(c.id))
            if f is not None and idx is not None:
                tally[idx] += f
            continue
        if c.load_kind != LoadKind.capacitor or c.load_w <= 0:
            continue
        a = c.load_w / phase_v * k_capacitor_switching_factor
        if c.phase_override is not None:
            tally[_line_index(c.phase_override)] += a
        else:
            free.append((c.id, a))
    if not free:
        return balance
    free.sort(key=lambda t: (-t[1], t[0]))
    assignment = dict(balance.assignment)
    lines = [PhaseAssignment.l1, PhaseAssignment.l2, PhaseAssignment.l3]
    for id, a in free:
        idx = 0
        for i in range(1, 3):
            if tally[i] < tally[idx] - 1e-9:
                idx = i
        tally[idx] += a
        assignment[id] = lines[idx]
    return PhaseBalance(
        l1=balance.l1,
        l2=balance.l2,
        l3=balance.l3,
        imbalance_percent=balance.imbalance_percent,
        assignment=assignment,
    )


def _micro(v: float) -> int:
    return _dart_round(v * 1e6)


def _from_micro(v: int) -> float:
    return v / 1e6


@dual_kwargs
def panel_capacitor_floor_a(
    panel: ElectricalPanel,
    *,
    child_floor_a: Mapping[str, float] | None = None,
    panel_systems: Mapping[str, ElectricalSystem] | None = None,
    assignment: Mapping[str, PhaseAssignment] | None = None,
) -> float:
    """Round 13 — the worst LINE current a board must carry for its CAPACITOR ways alone."""
    child_floor_a = child_floor_a or {}
    panel_systems = panel_systems or {}
    assignment = assignment or {}
    from .model import CircuitRole

    lines = [0, 0, 0]
    three_phase_panel = panel.system == ElectricalSystem.threePhase

    def add(id: str, three_phase: bool, pin: PhaseLine | None, amps: float) -> None:
        if amps <= 0:
            return
        a = _micro(amps)
        if not three_phase_panel:
            lines[0] += a
            return
        if three_phase:
            for i in range(3):
                lines[i] += a
            return
        assigned = assignment.get(id)
        if assigned == PhaseAssignment.l1:
            idx = 0
        elif assigned == PhaseAssignment.l2:
            idx = 1
        elif assigned == PhaseAssignment.l3:
            idx = 2
        elif pin is not None:
            idx = _line_index(pin)
        else:
            idx = 0
            for i in range(1, 3):
                if lines[i] < lines[idx]:
                    idx = i
        lines[idx] += a

    for c in panel.circuits:
        if c.role != CircuitRole.branch:
            continue
        if c.feeds_panel_id is not None:
            f = child_floor_a.get(c.feeds_panel_id)
            if f is None:
                continue
            three_phase = (
                panel_systems.get(c.feeds_panel_id) != ElectricalSystem.singlePhase
                and three_phase_panel
            )
            add(c.id, three_phase, c.phase_override, f)
            continue
        if c.load_kind != LoadKind.capacitor:
            continue
        three_phase = circuit_is_three_phase(
            panel_system=panel.system, kind=c.load_kind, load_w=c.load_w, phases=c.phases
        )
        phase_v = (
            round_to(panel.voltage.volts / math.sqrt(3), 0)
            if three_phase_panel
            else panel.voltage.volts
        )
        rated = load_current(
            power=Power(c.load_w),
            voltage=Voltage(panel.voltage.volts if three_phase else phase_v),
            cos_phi=1.0,
            three_phase=three_phase,
        ).amperes
        add(c.id, three_phase, c.phase_override, rated * k_capacitor_switching_factor)
    worst = max(lines[0], max(lines[1], lines[2]))
    return round_to(_from_micro(worst), 1)


def governing_root_panel(
    roots: Sequence[ElectricalPanel], results: Mapping[str, ElectricalPanelResult]
) -> ElectricalPanel | None:
    """Round 13 — the root (utility-fed) panel that GOVERNS the service."""
    best: ElectricalPanel | None = None
    for r in roots:
        if best is None:
            best = r
            continue
        a = results.get(r.id)
        b = results.get(best.id)
        ra = a.incomer.breaker.rating_a.amperes if a is not None else 0
        rb = b.incomer.breaker.rating_a.amperes if b is not None else 0
        if ra != rb:
            if ra > rb:
                best = r
            continue
        da = a.demand_current.amperes if a is not None else 0
        db = b.demand_current.amperes if b is not None else 0
        if da != db:
            if da > db:
                best = r
            continue
        if r.id < best.id:
            best = r
    return best


def _num(v: float) -> str:
    """Format a double without a trailing .0 for whole numbers (warning text only)."""
    v = float(v)
    if math.isfinite(v) and v == float(_dart_round(v)):
        return str(int(_dart_round(v)))
    return _dart_str(v)


def _dart_str(v: float) -> str:
    """Dart double.toString() — shortest round-trip repr (Python repr matches for normal ranges)."""
    v = float(v)
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "Infinity" if v > 0 else "-Infinity"
    r = repr(v)
    if "e" in r or "E" in r:
        mant, exp = r.lower().split("e")
        ex = int(exp)
        if -7 < ex < 21:
            from decimal import Decimal

            s = format(Decimal(r), "f")
            return s if "." in s else s + ".0"
        if "." not in mant:
            mant += ".0"
        return f"{mant}e{'+' if ex > 0 else ''}{ex}"
    return r


class _CircuitComputation:
    """Internal per-circuit computation bundle."""

    __slots__ = ("result", "warnings", "effective_load_w", "three_phase", "non_linear")

    def __init__(
        self,
        result: ElectricalCircuitResult,
        warnings: list[ElectricalWarning],
        effective_load_w: float,
        three_phase: bool,
        non_linear: bool,
    ) -> None:
        self.result = result
        self.warnings = warnings
        self.effective_load_w = effective_load_w
        self.three_phase = three_phase
        self.non_linear = non_linear


def _circuit_is_non_linear(c: ElectricalCircuit) -> bool:
    """Whether a circuit draws non-linear current (VFD / soft-starter / UPS / welding)."""
    from .control.starting import StarterType

    return (
        c.starter_type == StarterType.vfd
        or c.starter_type == StarterType.softStarter
        or c.load_kind == LoadKind.ups
        or c.load_kind == LoadKind.welding
    )


def _compute_circuit(
    profile: ElectricalStandardsProfile,
    way: ElectricalCircuit,
    panel: ElectricalPanel,
    df: float,
    opts: ComputePanelOptions,
) -> _CircuitComputation:
    # Round 41 — a SPARE way is zero-demand by definition.
    if way.load_kind == LoadKind.spare and (
        way.load_w != 0 or way.motor_kw is not None or way.fla_override_a is not None
    ):
        c = way.copy_with(load_w=0, clear_motor_kw=True, clear_fla_override_a=True)
    else:
        c = way
    load_w = _effective_load_w(c, panel, opts)
    d = load_defaults[c.load_kind]
    is_feeder = c.is_feeder
    warnings: list[ElectricalWarning] = []
    if c.load_kind == LoadKind.capacitor:
        cos_phi = 1.0
    elif is_feeder and c.feeds_panel_id is not None:
        pf = opts.feeder_power_factor.get(c.feeds_panel_id)
        cos_phi = pf if pf is not None else c.cos_phi
    else:
        cos_phi = c.cos_phi

    if opts.building is None:
        effective_length = c.length
    else:
        effective_length = resolve_circuit_length(
            c,
            panel,
            calibration_by_sheet=opts.calibration_by_sheet,
            building=opts.building,
            panel_by_id=opts.panel_by_id,
        )

    fed_system = opts.panel_systems.get(c.feeds_panel_id) if c.feeds_panel_id is not None else None
    if fed_system == ElectricalSystem.singlePhase:
        three_phase = False
    else:
        three_phase = circuit_is_three_phase(
            panel_system=panel.system,
            kind=c.load_kind,
            load_w=load_w if is_feeder else c.load_w,
            motor_kw=c.motor_kw,
            phases=c.phases,
            is_feeder=is_feeder,
        )

    fed_panel = opts.panel_by_id.get(c.feeds_panel_id) if c.feeds_panel_id is not None else None
    ref_panel = fed_panel if fed_panel is not None else panel
    phase_voltage_v = (
        round_to(ref_panel.voltage.volts / math.sqrt(3), 0)
        if ref_panel.system == ElectricalSystem.threePhase
        else ref_panel.voltage.volts
    )
    use_voltage_v = ref_panel.voltage.volts if three_phase else phase_voltage_v

    motor_like = c.load_kind in (LoadKind.motor, LoadKind.pump) and c.motor_kw is not None
    undiversified_flc: Current | None = None
    if c.fla_override_a is not None:
        mint_stale = (
            c.phases_user_set
            or c.cos_phi_user_set
            or c.source_equipment_id is None
            or three_phase != (c.phases == 3)
            or ref_panel.system == ElectricalSystem.singlePhase
        )
        if mint_stale:
            undiversified_flc = load_current(
                power=Power(c.load_w),
                voltage=Voltage(use_voltage_v),
                cos_phi=cos_phi,
                three_phase=three_phase,
            )
        else:
            undiversified_flc = c.fla_override_a
    elif motor_like:
        undiversified_flc = load_current(
            power=Power.kilo_watts(c.motor_kw / k_assumed_motor_efficiency),
            voltage=Voltage(use_voltage_v),
            cos_phi=cos_phi,
            three_phase=three_phase,
        )
    if undiversified_flc is not None:
        df_eff = (
            1.0
            if is_feeder
            else effective_demand_factor(
                c, library=opts.diversity_library, diversity_library_id=panel.diversity_library_id
            )
        )
        ib = Current(undiversified_flc.amperes * df_eff)
    else:
        ib = load_current(
            power=Power(c.load_w if c.load_kind == LoadKind.capacitor else load_w),
            voltage=Voltage(use_voltage_v),
            cos_phi=cos_phi,
            three_phase=three_phase,
        )
    fed_lines = (
        opts.feeder_line_currents_a.get(c.feeds_panel_id)
        if (is_feeder and three_phase and c.feeds_panel_id is not None)
        else None
    )
    if fed_lines is not None:
        worst = max(fed_lines)
        if worst > ib.amperes:
            ib = Current(worst)
    design_current = Current(round_to(ib.amperes, 1))

    size_on_undiversified_load = not is_feeder
    if undiversified_flc is not None:
        sizing_current = Current(max(ib.amperes, undiversified_flc.amperes))
    elif size_on_undiversified_load:
        undiversified = load_current(
            power=Power(c.load_w),
            voltage=Voltage(use_voltage_v),
            cos_phi=cos_phi,
            three_phase=three_phase,
        )
        sizing_current = Current(max(ib.amperes, undiversified.amperes))
    else:
        sizing_current = ib
    run_current = ib if is_feeder else sizing_current
    if c.load_kind == LoadKind.capacitor:
        sizing_current = Current(sizing_current.amperes * k_capacitor_switching_factor)
    feeder_run_current = run_current
    cap_floor_a = opts.feeder_capacitor_floor_a.get(c.feeds_panel_id) if is_feeder else None
    if cap_floor_a is not None and cap_floor_a > sizing_current.amperes:
        sizing_current = Current(cap_floor_a)
        rated = cap_floor_a / k_capacitor_switching_factor
        if rated > feeder_run_current.amperes:
            feeder_run_current = Current(rated)
    machine_floor_a = opts.feeder_largest_run_a.get(c.feeds_panel_id) if is_feeder else None
    if machine_floor_a is not None and machine_floor_a > sizing_current.amperes:
        sizing_current = Current(machine_floor_a)
        if machine_floor_a > feeder_run_current.amperes:
            feeder_run_current = Current(machine_floor_a)

    way_starter = (
        None if c.starter_type is None else effective_starter_type(c.starter_type, three_phase)
    )
    load_breaker = select_breaker(
        profile,
        design_current=sizing_current,
        load_kind=c.load_kind,
        override_a=c.breaker_override_a,
        starter_type=way_starter,
    )

    if c.load_kind == LoadKind.feeder and (c.feeds_panel_id is None or c.feeds_panel_id == ""):
        warnings.append(
            ElectricalWarning(
                code="feeder-without-target",
                severity=WarningSeverity.warning,
                message=(
                    f"{c.name}: a feeder way that feeds no board — connect it to "
                    "the board it supplies, or change it to a spare / load way."
                ),
                panel_id=panel.id,
                circuit_id=c.id,
            )
        )

    # elec-props-5 — a MANUAL breaker below the current it must carry (Ib > In).
    if load_breaker.overridden and load_breaker.rating_a.amperes < sizing_current.amperes - 1e-9:
        warnings.append(
            ElectricalWarning(
                code="breaker-below-design-current",
                severity=WarningSeverity.warning,
                message=(
                    f"{c.name}: the {_num(load_breaker.rating_a.amperes)} A breaker "
                    "override is below the design current "
                    f"{_num(round_to(sizing_current.amperes, 1))} A (Ib > In) — it will "
                    "trip on normal load; pick a rating at or above Ib (IEC 60364-4-43)."
                ),
                panel_id=panel.id,
                circuit_id=c.id,
            )
        )

    # Round 42 — a typed breaker override that is NOT a standard rating is kept but named.
    if load_breaker.overridden:
        ov = load_breaker.rating_a.amperes
        ladder = profile.standard_breaker_ratings_a
        on_ladder = any(abs(r - ov) < 1e-6 for r in ladder)
        if not on_ladder:
            below: float | None = None
            above: float | None = None
            for r in ladder:
                if r < ov:
                    below = r
                if r > ov and above is None:
                    above = r
            near_parts = []
            if below is not None:
                near_parts.append(f"{_num(below)} A")
            if above is not None:
                near_parts.append(f"{_num(above)} A")
            near = " / ".join(near_parts)
            near_txt = "" if not near else f" ({near})"
            warnings.append(
                ElectricalWarning(
                    code="breaker-override-nonstandard",
                    severity=WarningSeverity.warning,
                    message=(
                        f"{c.name}: the {_num(ov)} A breaker override is not a "
                        "standard rating — no such device is made; pick a standard rung"
                        f"{near_txt}."
                    ),
                    panel_id=panel.id,
                    circuit_id=c.id,
                )
            )

    from .model import CircuitRole

    is_trunk = c.role == CircuitRole.incomer or is_feeder
    base_min = profile.min_section_mm2(lighting=c.is_lighting, trunk=is_trunk, three_phase=three_phase)
    user_min_section = max(base_min, c.cable_override_mm2 if c.cable_override_mm2 is not None else 0)
    ads_floor = opts.ads_csa_floor_mm2.get(c.id, 0)
    vd_floor = opts.feeder_vd_csa_floor_mm2.get(c.id, 0)
    min_section = max(max(user_min_section, ads_floor), vd_floor)

    install_method = _effective_install_method(c, panel)
    cable_insulation = insulation_for_cable_type(c.cable_type, fallback=panel.insulation)

    from .control.starting import StarterType

    star_delta_motor = (
        (not is_feeder)
        and three_phase
        and c.starter_type == StarterType.starDelta
        and c.load_kind in (LoadKind.motor, LoadKind.pump, LoadKind.hvac)
    )
    supply_length = Length(k_star_delta_internal_wiring_m) if star_delta_motor else effective_length

    def _vd_constraint(length: Length) -> CableVoltageDropConstraint:
        return CableVoltageDropConstraint(
            length=length,
            cos_phi=cos_phi,
            three_phase=three_phase,
            voltage=Voltage(use_voltage_v),
            is_lighting=c.is_lighting,
            is_branch=(not is_feeder),
        )

    cable = size_cable(
        profile,
        design_current=sizing_current,
        breaker_rating=load_breaker.rating_a,
        derating_factor=df,
        min_section_mm2=base_min if star_delta_motor else min_section,
        insulation=cable_insulation,
        material=panel.material,
        method=install_method,
        three_phase=three_phase,
        grouping_count=c.grouping_count_override
        if c.grouping_count_override is not None
        else panel.grouping_count,
        vd=_vd_constraint(supply_length),
    )

    # Backlog B-1 — FEEDER DISCRIMINATION ON AN AUTO-SIZED CABLE.
    raised_for_selectivity = False
    sel_floor_a = None if c.breaker_override_a is not None else opts.feeder_breaker_floor_a.get(c.id)
    if (
        sel_floor_a is not None
        and is_feeder
        and c.cable_override_mm2 is None
        and c.id not in opts.selectivity_raise_refused_ids
        and (cable.runs_per_phase or 1) <= 1
    ):
        rung = select_breaker(
            profile,
            design_current=sizing_current,
            load_kind=c.load_kind,
            min_rating_a=sel_floor_a,
            starter_type=way_starter,
        ).rating_a
        start_min = max(min_section, opts.selectivity_csa_min_mm2.get(c.id, 0))
        if rung.amperes > cable.derated_iz.amperes + 1e-9 or start_min > cable.csa_mm2 + 1e-9:
            candidate = size_cable(
                profile,
                design_current=sizing_current,
                breaker_rating=rung,
                derating_factor=df,
                min_section_mm2=start_min,
                insulation=cable_insulation,
                material=panel.material,
                method=install_method,
                three_phase=three_phase,
                grouping_count=c.grouping_count_override
                if c.grouping_count_override is not None
                else panel.grouping_count,
                vd=_vd_constraint(supply_length),
            )
            sections = profile.standard_sections_mm2

            def _idx(v: float) -> int:
                for i, x in enumerate(sections):
                    if abs(x - v) < 1e-9:
                        return i
                return -1

            rungs_up = _idx(candidate.csa_mm2) - _idx(cable.csa_mm2)
            if (
                (candidate.runs_per_phase or 1) <= 1
                and candidate.ampacity_reached
                and candidate.derated_iz.amperes + 1e-9 >= rung.amperes
                and candidate.csa_mm2 > cable.csa_mm2 + 1e-9
                and rungs_up <= k_selectivity_growth_max_rungs
            ):
                cable = candidate
                raised_for_selectivity = True

    # Round 37 — feeder neutral carries the fed board's triplen-harmonic current.
    fed_neutral = (
        opts.feeder_neutral_load.get(c.feeds_panel_id)
        if (is_feeder and three_phase and c.feeds_panel_id is not None)
        else None
    )
    if fed_neutral is not None and fed_neutral.factor > 1 and d.needs_neutral:
        neutral_a = fed_neutral.factor * fed_neutral.worst_phase_a

        def carries(r: CableResult) -> bool:
            return r.derated_iz.amperes * k_four_loaded_conductor_factor >= neutral_a - 1e-9

        upsized = False
        if not carries(cable) and c.cable_override_mm2 is None:
            candidate = size_cable(
                profile,
                design_current=sizing_current,
                breaker_rating=load_breaker.rating_a,
                derating_factor=df,
                min_section_mm2=min_section,
                insulation=cable_insulation,
                material=panel.material,
                method=install_method,
                three_phase=three_phase,
                grouping_count=c.grouping_count_override
                if c.grouping_count_override is not None
                else panel.grouping_count,
                vd=_vd_constraint(effective_length),
                iz_required_min_a=neutral_a / k_four_loaded_conductor_factor,
            )
            if carries(candidate) and candidate.ampacity_reached:
                cable = candidate
                upsized = True
        runs = cable.runs_per_phase or 1
        make = f"{runs}x{_num(cable.csa_mm2)} mm²" if runs > 1 else f"{_num(cable.csa_mm2)} mm²"
        if not carries(cable):
            tail = (
                "raise or clear the cable override"
                if c.cable_override_mm2 is not None
                else "split the board or reduce its non-linear load"
            )
            warnings.append(
                ElectricalWarning(
                    code="feeder-neutral-overloaded",
                    severity=WarningSeverity.error,
                    message=(
                        f"{c.name}: the fed board's single-phase non-linear load "
                        f"raises the feeder NEUTRAL current to ~{_dart_str(fed_neutral.factor)}x its "
                        f"{_num(round_to(fed_neutral.worst_phase_a, 1))} A worst phase "
                        f"({_num(round_to(neutral_a, 1))} A), above the feeder cable's "
                        f"Iz x {_dart_str(k_four_loaded_conductor_factor)} = "
                        f"{_num(round_to(cable.derated_iz.amperes * k_four_loaded_conductor_factor, 1))} A "
                        f"({make}, four loaded conductors, IEC 60364-5-52 Annex E) — the "
                        f"neutral is overloaded; {tail}."
                    ),
                    panel_id=panel.id,
                    circuit_id=c.id,
                )
            )
        elif upsized:
            warnings.append(
                ElectricalWarning(
                    code="harmonics-neutral-oversize",
                    severity=WarningSeverity.info,
                    message=(
                        f"{c.name}: the fed board's single-phase non-linear load "
                        f"raises the feeder NEUTRAL current to ~{_dart_str(fed_neutral.factor)}x its "
                        f"{_num(round_to(fed_neutral.worst_phase_a, 1))} A worst phase "
                        f"({_num(round_to(neutral_a, 1))} A) — feeder cable upsized to "
                        f"{make} so Iz x {_dart_str(k_four_loaded_conductor_factor)} "
                        "(four loaded conductors, IEC 60364-5-52 Annex E) carries it with "
                        "a full-size neutral."
                    ),
                    panel_id=panel.id,
                    circuit_id=c.id,
                )
            )

    # E3/E4 — FEEDER SELECTIVITY FLOOR: DEVICE-ONLY, AMPACITY-CAPPED.
    floor_a = None if c.breaker_override_a is not None else opts.feeder_breaker_floor_a.get(c.id)
    breaker = load_breaker
    if floor_a is not None:
        ads_cap_a = opts.feeder_breaker_cap_a.get(c.id)
        cap_iz = (
            Current(ads_cap_a)
            if (ads_cap_a is not None and ads_cap_a < cable.derated_iz.amperes)
            else cable.derated_iz
        )
        floored = select_breaker(
            profile,
            design_current=sizing_current,
            load_kind=c.load_kind,
            min_rating_a=floor_a,
            max_rating_a=cap_iz,
            starter_type=way_starter,
        )
        if floored.rating_a.amperes > breaker.rating_a.amperes:
            breaker = floored
    frame_raise_refused = c.id in opts.mccb_frame_raise_refused_ids
    breaker = fault_aware_breaker_class(
        breaker,
        opts.fault_level_a,
        max_rating_a=cable.derated_iz,
        allow_class_change=not frame_raise_refused,
    )
    if mcb_needs_backup_protection(breaker, opts.fault_level_a):
        if frame_raise_refused:
            why = (
                f"an MCCB (magnetic trip at {_num(k_mccb_magnetic_trip_multiple)} x In) "
                "would fail the earth-fault loop (ADS) on this run"
            )
        else:
            why = (
                f"its cable (Iz {_num(round_to(cable.derated_iz.amperes, 1))} A) "
                f"cannot carry a {_num(k_mccb_min_frame_a)} A MCCB frame"
            )
        warnings.append(
            ElectricalWarning(
                code="mcb-backup-protection-required",
                severity=WarningSeverity.info,
                message=(
                    f"{c.name}: the {_num(breaker.rating_a.amperes)} A way sits on "
                    f"a {_num(round_to(opts.fault_level_a.amperes / 1000.0, 1))} kA bus, "
                    "above the MCB breaking-capacity range, and is kept as an MCB "
                    f"because {why} — "
                    "it relies on back-up (cascade) protection by the upstream device "
                    "(IEC 60898-1 Annex D); verify the cascade combination."
                ),
                panel_id=panel.id,
                circuit_id=c.id,
            )
        )

    runs_per_phase = cable.runs_per_phase or 1

    supply_vd = voltage_drop(
        profile,
        current=Current(feeder_run_current.amperes / runs_per_phase),
        length=supply_length,
        csa_mm2=cable.csa_mm2,
        cos_phi=cos_phi,
        three_phase=three_phase,
        voltage=Voltage(use_voltage_v),
        is_lighting=c.is_lighting,
        is_branch=(not is_feeder),
        material=panel.material,
    )

    # Round 41/42/43 — STAR-DELTA motor leads (two 3-core cables each carrying Ib/√3).
    motor_leads: CableResult | None = None
    if star_delta_motor:
        lead_ib = Current(sizing_current.amperes / math.sqrt(3))
        g = max(1, c.grouping_count_override if c.grouping_count_override is not None else panel.grouping_count)
        lead_df = df * grouping_factor(profile, 2 * g) / grouping_factor(profile, g)
        motor_leads = size_cable(
            profile,
            design_current=lead_ib,
            breaker_rating=lead_ib,
            derating_factor=lead_df,
            min_section_mm2=min_section,
            insulation=cable_insulation,
            material=panel.material,
            method=install_method,
            three_phase=True,
            grouping_count=2 * g,
            vd=CableVoltageDropConstraint(
                length=effective_length,
                cos_phi=cos_phi,
                three_phase=False,
                voltage=Voltage(use_voltage_v),
                is_lighting=False,
                limit_percent=max(0.0, supply_vd.limit_percent - supply_vd.drop_percent),
            ),
        )

    if motor_leads is None:
        vd = supply_vd
    else:
        lead_runs = motor_leads.runs_per_phase or 1
        lead_vd = voltage_drop(
            profile,
            current=Current(feeder_run_current.amperes / math.sqrt(3) / lead_runs),
            length=effective_length,
            csa_mm2=motor_leads.csa_mm2,
            cos_phi=cos_phi,
            three_phase=False,
            voltage=Voltage(use_voltage_v),
            is_lighting=False,
            material=panel.material,
        )
        pct = round_to(supply_vd.drop_percent + lead_vd.drop_percent, 2)
        vd = VoltageDropResult(
            drop_v=round_to(supply_vd.drop_v + lead_vd.drop_v, 2),
            drop_percent=pct,
            limit_percent=supply_vd.limit_percent,
            within_limit=pct <= supply_vd.limit_percent + 1e-9,
        )

    has_neutral = (d.needs_neutral and not d.motor_like) if three_phase else True
    grounding = size_grounding(
        profile,
        phase_csa_mm2=cable.csa_mm2,
        three_phase=three_phase,
        has_neutral=has_neutral,
        runs_per_phase=runs_per_phase,
        cable_type=c.cable_type if (c.cable_type is not None and c.cable_type != "") else default_cable_family(c.load_kind),
    )

    rcd = circuit_rcd(
        earthing_system=opts.earthing_system,
        load_kind=c.load_kind,
        is_final_circuit=not is_feeder,
        design_current=design_current,
        life_safety=c.life_safety,
        has_vfd=c.starter_type == StarterType.vfd,
        tt_feeder=None if c.feeds_panel_id is None else opts.tt_feeder_rcd.get(c.feeds_panel_id),
    )

    # Round 36 — JUDGE-ONLY: a TT feeder RCD whose IΔn ladder is exhausted.
    if is_feeder and rcd.required and rcd.time_delayed and opts.earthing_system == EarthingSystem.tt:
        basis = opts.tt_feeder_rcd.get(c.feeds_panel_id)
        levels = basis.rcd_feeder_levels_below if basis is not None else 0
        below_ma = basis.max_downstream_ma if basis is not None else 0
        selective = (
            tt_feeder_rcd_selective_above(rcd.rating_ma, below_ma)
            if below_ma > 0
            else tt_feeder_rcd_selective(levels)
        )
        if not selective:
            below_txt = below_ma if below_ma > 0 else tt_feeder_rcd_ma(levels - 1)
            warnings.append(
                ElectricalWarning(
                    code="tt-rcd-not-selective",
                    severity=WarningSeverity.warning,
                    message=(
                        f"{c.name}: TT feeder RCD at {rcd.rating_ma} mA is not "
                        f"≥ 3 × the {below_txt} mA RCD below it "
                        f"(the IΔn ladder is exhausted after {levels} RCD feeder levels) — "
                        "an earth fault downstream can trip it; flatten the distribution "
                        "tree or rely on time-delay grading / an RCM."
                    ),
                    panel_id=panel.id,
                    circuit_id=c.id,
                )
            )

    if c.life_safety and (c.cable_type is None or c.cable_type == ""):
        warnings.append(
            ElectricalWarning(
                code="life-safety-cable",
                severity=WarningSeverity.warning,
                message=(
                    f"{c.name}: life-safety circuit has no cable type — it is sized and "
                    f"printed as {default_cable_family(c.load_kind)}; specify fire-resistant "
                    "cable (FRC/MICA) so the run survives a fire."
                ),
                panel_id=panel.id,
                circuit_id=c.id,
            )
        )
    if c.life_safety and c.cable_type is not None and c.cable_type != "FRC":
        warnings.append(
            ElectricalWarning(
                code="life-safety-cable",
                severity=WarningSeverity.warning,
                message=(
                    f"{c.name}: life-safety circuit specified with {c.cable_type} — use "
                    "fire-resistant cable (FRC/MICA) so the run survives a fire."
                ),
                panel_id=panel.id,
                circuit_id=c.id,
            )
        )
    if c.life_safety and c.load_kind in (LoadKind.motor, LoadKind.pump):
        what = "fire pump way" if c.load_kind == LoadKind.pump else "life-safety motor way"
        if breaker.device_class.has_trip_curve:
            dev = (
                f"{_num(breaker.rating_a.amperes)} A curve {breaker.curve.name.upper()} MCB"
            )
        else:
            dev = f"{_num(breaker.rating_a.amperes)} A {breaker.device_class.code}"
        warnings.append(
            ElectricalWarning(
                code="fire-pump-protection",
                severity=WarningSeverity.info,
                message=(
                    f"{c.name}: {what}"
                    " - specify overload-trip-disabled protection "
                    "on the schedule (fire duty runs to destruction - NFPA 20 practice). "
                    f"Sized here as an ordinary {dev}"
                    " device; the schedule row carries "
                    '"no-OL trip (fire)".'
                ),
                panel_id=panel.id,
                circuit_id=c.id,
            )
        )
    if motor_like and not three_phase and (c.motor_kw if c.motor_kw is not None else 0) > 4:
        warnings.append(
            ElectricalWarning(
                code="single-phase-large-motor",
                severity=WarningSeverity.warning,
                message=(
                    f"{c.name}: {_dart_str(c.motor_kw)} kW on single phase is impractical — supply "
                    "it three-phase or confirm the machine rating."
                ),
                panel_id=panel.id,
                circuit_id=c.id,
            )
        )
    if not vd.within_limit:
        warnings.append(
            ElectricalWarning(
                code="voltage-drop-exceeded",
                severity=WarningSeverity.warning,
                message=(
                    f"{c.name}: voltage drop {_dart_str(vd.drop_percent)}% exceeds the "
                    f"{_dart_str(vd.limit_percent)}% limit even at the largest standard section — "
                    "shorten the run or split the load."
                ),
                panel_id=panel.id,
                circuit_id=c.id,
            )
        )
    if not cable.ampacity_reached:
        iz = round_to(cable.derated_iz.amperes, 1)
        in_a = breaker.rating_a.amperes
        f = (
            cable.continuous_load_factor
            if cable.continuous_load_factor is not None
            else profile.continuous_load_factor.value
        )
        ib_a = (cable.iz_basis_current if cable.iz_basis_current is not None else design_current).amperes
        cont_a = round_to(f * ib_a, 1)
        req_a = round_to(
            cable.iz_required.amperes if cable.iz_required is not None else max(in_a, f * ib_a), 1
        )
        runs = cable.runs_per_phase or 1
        section = f"{(str(runs) + 'x') if runs > 1 else ''}{_num(cable.csa_mm2)} mm2"
        in_below_cont = in_a + 1e-9 < f * ib_a
        in_short = in_a > iz + 1e-9
        if in_short:
            mid = " — the breaker no longer protects the conductor (In > Iz)"
        else:
            mid = (
                " — the conductor cannot carry the continuous load (the "
                f"{_num(f * 100)} % continuous-load rule, VERIFY: general practice, not a PUIL clause)"
            )
        tail2 = f"; the {_num(in_a)} A breaker is itself below {_num(f)} x Ib" if in_below_cont else ""
        warnings.append(
            ElectricalWarning(
                code="cable-ampacity-inadequate",
                severity=WarningSeverity.error,
                message=(
                    f"{c.name}: cable ampacity Iz {_num(iz)} A at {section} is below the "
                    f"required max(In {_num(in_a)} A, {_num(f)} x Ib "
                    f"{_num(round_to(ib_a, 1))} A = {_num(cont_a)} A) = {_num(req_a)} A "
                    "even at the largest section"
                    f"{mid}"
                    f"{tail2}. "
                    "Reduce the grouping/ambient derating, split the load, or feed it "
                    "separately."
                ),
                panel_id=panel.id,
                circuit_id=c.id,
            )
        )

    motor_leads_pe: float | None = None
    if motor_leads is not None:
        way_pe = grounding.pe_csa_mm2 if grounding.pe_csa_mm2 > 0 else cable.csa_mm2
        motor_leads_pe = max(
            min(way_pe, motor_leads.csa_mm2), profile.pe_conductor_size_mm2(motor_leads.csa_mm2)
        )

    result = ElectricalCircuitResult(
        circuit_id=c.id,
        name=c.name,
        load_kind=c.load_kind,
        design_current=design_current,
        design_current_exact_a=ib.amperes,
        three_phase=three_phase,
        phase=PhaseAssignment.threePhase if three_phase else PhaseAssignment.l1,
        breaker=breaker,
        cable=cable,
        voltage_drop=vd,
        cumulative_drop_percent=vd.drop_percent,
        grounding=grounding,
        rcd=rcd,
        length_m=effective_length.meters,
        load_w=load_w,
        connected_w=load_w if is_feeder else circuit_undiversified_w(c),
        points=c.points,
        run_current=Current(round_to(feeder_run_current.amperes, 1)),
        line_currents_a=None if fed_lines is None else [round_to(l, 1) for l in fed_lines],
        motor_leads=motor_leads,
        motor_leads_pe_csa_mm2=motor_leads_pe,
        cable_raised_for_ads=ads_floor > user_min_section + 1e-9,
        cable_raised_for_downstream_vd=is_feeder and vd_floor > max(user_min_section, ads_floor) + 1e-9,
        cable_raised_for_selectivity=raised_for_selectivity,
        cable_raised_for_cumulative_vd=(not is_feeder) and vd_floor > max(user_min_section, ads_floor) + 1e-9,
        vd_cos_phi=cos_phi,
    )
    if result.cable_raised_for_ads:
        warnings.append(
            ElectricalWarning(
                code="cable-raised-for-ads",
                severity=WarningSeverity.info,
                message=(
                    f"{c.name}: "
                    f"{'cable' if motor_leads is None else 'motor leads'} raised to "
                    f"{_num((motor_leads if motor_leads is not None else cable).csa_mm2)} mm2 so the "
                    "earth-fault loop disconnects in time (IEC 60364-4-41 Zs limit); "
                    "the load alone needs a smaller section."
                ),
                panel_id=panel.id,
                circuit_id=c.id,
            )
        )

    return _CircuitComputation(result, warnings, load_w, three_phase, _circuit_is_non_linear(c))


def _ups_input_current_a(panel: ElectricalPanel | None, r: ElectricalPanelResult) -> float | None:
    from .genset_backup import ups_input_current_a

    return ups_input_current_a(panel, r)


# ── panel computation ───────────────────────────────────────────────────────


class _PanelComps(NamedTuple):
    branches: list
    comps: list
    phase_circuits: list


def _panel_comps(
    profile: ElectricalStandardsProfile,
    panel: ElectricalPanel,
    opts: ComputePanelOptions,
) -> _PanelComps:
    """Round 48 — a board's sized ways and the _PhaseCircuit list its phase balance runs on."""
    from .model import CircuitRole

    branches = [c for c in panel.circuits if c.role == CircuitRole.branch]

    def df_for(c: ElectricalCircuit) -> float:
        return derating_factor(
            profile,
            ambient_c=panel.ambient_temp_c,
            grouping_count=c.grouping_count_override
            if c.grouping_count_override is not None
            else panel.grouping_count,
            method=_effective_install_method(c, panel),
            insulation=insulation_for_cable_type(c.cable_type, fallback=panel.insulation),
            soil_thermal_resistivity_km_w=opts.soil_thermal_resistivity_km_w,
            ground_temp_c=panel.ground_temp_c,
            depth_m=panel.depth_m,
        )

    comps = [_compute_circuit(profile, c, panel, df_for(c), opts) for c in branches]
    phase_circuits = [
        _PhaseCircuit(
            comps[i].result.circuit_id,
            comps[i].three_phase,
            _balance_current_a(comps[i].result),
            branches[i].phase_override,
            lines=(
                opts.feeder_line_currents_a.get(branches[i].feeds_panel_id)
                if (comps[i].three_phase and branches[i].feeds_panel_id is not None)
                else None
            ),
        )
        for i in range(len(comps))
    ]
    return _PanelComps(branches, comps, phase_circuits)


def compute_panel(
    profile: ElectricalStandardsProfile,
    panel: ElectricalPanel,
    opts: ComputePanelOptions | None = None,
) -> ElectricalPanelResult:
    """Compute all CORE sizing for one panel. The ONLY constructor of ElectricalPanelResult."""
    if opts is None:
        opts = ComputePanelOptions()
    pcs = _panel_comps(profile, panel, opts)
    branches = pcs.branches
    comps = pcs.comps
    phase_circuits = pcs.phase_circuits
    load_balance = balance_phases(
        phase_circuits,
        panel.system,
        prior=opts.prior_assignment,
        reassign_threshold_a=opts.phase_reassign_threshold_a,
    )
    sticky_balance = _spread_single_phase_banks(
        load_balance,
        panel=panel,
        branches=branches,
        three_phase_of={cm.result.circuit_id: cm.three_phase for cm in comps},
        feeder_capacitor_floor_a=opts.feeder_capacitor_floor_a,
        panel_systems=opts.panel_systems,
    )

    balance = sticky_balance
    warnings: list[ElectricalWarning] = []
    connected_micro_w = 0
    circuits: list[ElectricalCircuitResult] = []
    for cm in comps:
        connected_micro_w += _micro(cm.effective_load_w)
        warnings.extend(cm.warnings)
        circuits.append(
            cm.result.copy_with(phase=balance.assignment.get(cm.result.circuit_id) or cm.result.phase)
        )

    connected_w = _from_micro(connected_micro_w)

    over_imbalance_limit = (
        panel.system == ElectricalSystem.threePhase
        and balance.imbalance_percent > k_phase_imbalance_warn_percent
    )
    imbalance_reducible = False
    best_imbalance_percent = balance.imbalance_percent
    rotate_board_ids: list[str] = []
    engine_owned = not any(
        (not comps[i].three_phase) and branches[i].phase_override is not None
        for i in range(len(branches))
    )
    floor_gain_a = 0.0
    margin_a = 0.0
    if over_imbalance_limit:
        exact = _exact_lines(phase_circuits, balance.assignment)
        avg_a = (exact[0] + exact[1] + exact[2]) / 3
        actual_spread_a = _spread3(exact[0], exact[1], exact[2])
        actual_worst_a = max(exact[0], max(exact[1], exact[2]))
        margin_a = k_phase_imbalance_reducible_margin_percent * avg_a / 100

        def pct(spread_a: float) -> float:
            return round_to((spread_a / avg_a) * 100, 1) if avg_a > 0 else 0.0

        base = [0.0, 0.0, 0.0]
        for pc in phase_circuits:
            ls = pc.lines
            if not pc.three_phase or ls is None:
                continue
            m = min(ls)
            for k in range(3):
                base[k] += ls[k] - m
        best_spread_a = minimum_phase_spread_a(
            [_balance_current_a(cm.result) for cm in comps if not cm.three_phase], base=base
        )
        if best_spread_a > actual_spread_a:
            best_spread_a = actual_spread_a
        floor_gain_a = actual_spread_a - best_spread_a
        best_imbalance_percent = min(pct(best_spread_a), balance.imbalance_percent)
        imbalance_reducible = (not engine_owned) and floor_gain_a > margin_a + 1e-9
        excesses: list[tuple[str, int]] = []
        for i in range(len(phase_circuits)):
            pc = phase_circuits[i]
            ls = pc.lines
            if not pc.three_phase or ls is None:
                continue
            if max(ls) - min(ls) <= 1e-9:
                continue
            excesses.append((branches[i].feeds_panel_id, i))
        if (not imbalance_reducible) and excesses:
            perms = [[0, 1, 2], [1, 2, 0], [2, 0, 1]]
            score_cache: dict[str, tuple[float, float]] = {}

            def score_for(pick: list[int]) -> tuple[float, float]:
                key = ",".join(str(p) for p in pick)
                if key in score_cache:
                    return score_cache[key]
                pcs2 = list(phase_circuits)
                for e in range(len(excesses)):
                    i = excesses[e][1]
                    pc = phase_circuits[i]
                    ls = pc.lines
                    perm = perms[pick[e]]
                    out = [0.0, 0.0, 0.0]
                    for j in range(3):
                        out[perm[j]] = ls[j]
                    pcs2[i] = _PhaseCircuit(pc.id, pc.three_phase, pc.current_a, pc.pinned, lines=out)
                b = balance_phases(
                    pcs2,
                    panel.system,
                    prior=opts.prior_assignment,
                    reassign_threshold_a=opts.phase_reassign_threshold_a,
                )
                l = _exact_lines(pcs2, b.assignment)
                val = (max(l[0], max(l[1], l[2])), _spread3(l[0], l[1], l[2]))
                score_cache[key] = val
                return val

            def better(a: tuple[float, float], b: tuple[float, float]) -> bool:
                return a[0] < b[0] - 1e-9 or (abs(a[0] - b[0]) <= 1e-9 and a[1] < b[1] - 1e-9)

            def accepted(s: tuple[float, float]) -> bool:
                return s[0] <= actual_worst_a + 1e-9 and actual_spread_a - s[1] > margin_a + 1e-9

            n_ex = len(excesses)
            sel: dict[str, Any] = {"pick": None, "score": None}

            def consider(pick: list[int]) -> None:
                if all(r == 0 for r in pick):
                    return
                s = score_for(pick)
                if not accepted(s):
                    return
                if sel["score"] is None or better(s, sel["score"]):
                    sel["score"] = s
                    sel["pick"] = list(pick)

            if n_ex <= k_rotation_exhaustive_max_boards:
                pk = [0] * n_ex
                while True:
                    i = n_ex - 1
                    while i >= 0 and pk[i] == 2:
                        pk[i] = 0
                        i -= 1
                    if i < 0:
                        break
                    pk[i] += 1
                    consider(pk)
            else:
                def _span(l: Sequence[float]) -> float:
                    return max(l) - min(l)

                order = sorted(
                    range(n_ex),
                    key=lambda e: (-_span(phase_circuits[excesses[e][1]].lines), excesses[e][0]),
                )
                seed = [0] * n_ex
                acc = [0.0, 0.0, 0.0]

                def rank(l: Sequence[float]) -> float:
                    return max(l) * 1e6 + (max(l) - min(l))

                for e in order:
                    ls = phase_circuits[excesses[e][1]].lines
                    m = min(ls)
                    best_l: list[float] | None = None
                    best_idx = 0
                    for k in range(len(perms)):
                        on_parent = list(acc)
                        for j in range(3):
                            on_parent[perms[k][j]] += ls[j] - m
                        if best_l is None or rank(on_parent) < rank(best_l) - 1e-6:
                            best_l = on_parent
                            best_idx = k
                    for j in range(3):
                        acc[j] = best_l[j]
                    seed[e] = best_idx
                cur = [0] * n_ex
                if better(score_for(seed), score_for(cur)):
                    cur = seed
                improved = True
                passes = 0
                while improved and passes < 3 * n_ex + 3:
                    passes += 1
                    improved = False
                    for e in range(n_ex):
                        for r in range(3):
                            if r == cur[e]:
                                continue
                            cand = list(cur)
                            cand[e] = r
                            if better(score_for(cand), score_for(cur)):
                                cur = cand
                                improved = True
                consider(seed)
                consider(cur)
            pick = sel["pick"]
            if pick is not None:
                imbalance_reducible = True
                seen: set[str] = set()
                for e in range(n_ex):
                    if pick[e] == 0:
                        continue
                    for h in _rotation_holders(excesses[e][0], opts, seen):
                        if h not in rotate_board_ids:
                            rotate_board_ids.append(h)
                best_imbalance_percent = pct(sel["score"][1])
    if over_imbalance_limit and imbalance_reducible:
        pinned_ways = len(
            [
                1
                for i in range(len(comps))
                if (not comps[i].three_phase) and branches[i].phase_override is not None
            ]
        )

        def board_name(id: str) -> str:
            p = opts.panel_by_id.get(id)
            return p.name if p is not None else id

        if rotate_board_ids:
            action = (
                f"Rotate R/S/T at {', '.join(board_name(i) for i in rotate_board_ids)} "
                "(relabel their single-phase ways so their light lines fall on "
                "different phases here)"
            )
        elif pinned_ways > 0:
            action = (
                f"Unpin the {'way pinned' if pinned_ways == 1 else str(pinned_ways) + ' ways pinned'} "
                "to a phase so the balancer can even the load"
            )
        else:
            action = "Redistribute single-phase circuits"
        warnings.append(
            ElectricalWarning(
                code="phase-imbalance",
                severity=WarningSeverity.warning,
                message=(
                    f"Phase loading is unbalanced by {_dart_str(balance.imbalance_percent)}% "
                    f"(L1 {_dart_str(balance.l1)} A, L2 {_dart_str(balance.l2)} A, L3 {_dart_str(balance.l3)} A). "
                    f"{action} — {_dart_str(best_imbalance_percent)}% is achievable."
                ),
                panel_id=panel.id,
            )
        )

    if over_imbalance_limit and not imbalance_reducible:
        labels_kept_for_stability = floor_gain_a > margin_a + 1e-9
        kept = (
            "the labelled phases are kept (re-labelling would move installed ways for a spread "
            f"gain within the {_dart_str(opts.phase_reassign_threshold_a)} A stability threshold); "
            if labels_kept_for_stability
            else ""
        )
        warnings.append(
            ElectricalWarning(
                code="phase-imbalance-inherent",
                severity=WarningSeverity.info,
                message=(
                    f"Phase loading is unbalanced by {_dart_str(balance.imbalance_percent)}% "
                    f"(L1 {_dart_str(balance.l1)} A, L2 {_dart_str(balance.l2)} A, L3 {_dart_str(balance.l3)} A) - "
                    f"{kept}"
                    f"inherent to the single-phase load set ({_dart_str(best_imbalance_percent)}% is the "
                    "best any assignment reaches), so no redistribution helps; consider a "
                    "third leg or a 3-phase appliance."
                ),
                panel_id=panel.id,
            )
        )

    demand_current_a = round_to(
        max(balance.l1, max(balance.l2, balance.l3))
        if panel.system == ElectricalSystem.threePhase
        else balance.l1,
        1,
    )

    headroom = panel.headroom if panel.headroom is not None else HeadroomSpec.none
    headroom_applied = headroom.is_active
    headroom_multiplier = headroom.demand_multiplier
    spare_ways_reserved = headroom.effective_spare_ways
    future_demand_current_a = round_to(demand_current_a * headroom_multiplier, 1)
    service_floor_a = opts.service_min_current_a if opts.service_min_current_a is not None else 0
    capacitor_floor_a = panel_capacitor_floor_a(
        panel,
        child_floor_a=opts.feeder_capacitor_floor_a,
        panel_systems=opts.panel_systems,
        assignment=balance.assignment,
    )
    three_phase_board = panel.system == ElectricalSystem.threePhase

    def on_lines(a: float, line: PhaseAssignment | None, three_phase_way: bool) -> list[float]:
        if (not three_phase_board) or three_phase_way:
            return [a, a, a]
        if line == PhaseAssignment.l1:
            return [a, 0, 0]
        if line == PhaseAssignment.l2:
            return [0, a, 0]
        if line == PhaseAssignment.l3:
            return [0, 0, a]
        return [a, a, a]

    own_way_run_a = 0.0
    downstream_run_a = 0.0
    own_lines: list[float] = [0, 0, 0]
    downstream_lines: list[float] = [0, 0, 0]
    for i in range(len(comps)):
        b = branches[i]
        id = comps[i].result.circuit_id
        if b.feeds_panel_id is not None:
            dd = opts.feeder_largest_run_a.get(b.feeds_panel_id, 0)
            if dd > downstream_run_a:
                downstream_run_a = dd
                fed_vec = opts.feeder_largest_run_lines_a.get(b.feeds_panel_id)
                three_phase_feeder = comps[i].result.three_phase
                if three_phase_feeder and fed_vec is not None and three_phase_board:
                    downstream_lines = [round_to(x, 1) for x in fed_vec]
                else:
                    downstream_lines = on_lines(dd, balance.assignment.get(id), three_phase_feeder)
            continue
        k = comps[i].result.load_kind
        if k == LoadKind.capacitor or k == LoadKind.spare:
            continue
        run = comps[i].result.run_current_a.amperes
        if run > own_way_run_a:
            own_way_run_a = run
            own_lines = on_lines(run, balance.assignment.get(id), comps[i].result.three_phase)
    own_way_run_a = round_to(own_way_run_a, 1)
    downstream_run_a = round_to(downstream_run_a, 1)
    largest_way_run_a = max(own_way_run_a, downstream_run_a)
    largest_way_run_lines_a = [
        round_to(x, 1) for x in (downstream_lines if downstream_run_a > own_way_run_a else own_lines)
    ]
    largest_is_downstream = downstream_run_a > own_way_run_a
    service_governs = (
        service_floor_a > future_demand_current_a
        and service_floor_a >= capacitor_floor_a
        and service_floor_a >= largest_way_run_a
    )
    capacitor_governs = (
        (not service_governs)
        and capacitor_floor_a > future_demand_current_a
        and capacitor_floor_a >= largest_way_run_a
    )
    largest_way_governs = (
        (not service_governs)
        and (not capacitor_governs)
        and largest_way_run_a > future_demand_current_a
    )
    if service_governs:
        incomer_sizing_current_a = round_to(service_floor_a, 1)
    elif capacitor_governs:
        incomer_sizing_current_a = capacitor_floor_a
    elif largest_way_governs:
        incomer_sizing_current_a = largest_way_run_a
    else:
        incomer_sizing_current_a = future_demand_current_a

    incomer_breaker = fault_aware_breaker_class(
        select_breaker(
            profile,
            design_current=Current(incomer_sizing_current_a),
            load_kind=LoadKind.feeder,
        ),
        opts.fault_level_a,
    )
    incomer = IncomerResult(
        breaker=incomer_breaker,
        poles=4 if panel.system == ElectricalSystem.threePhase else 2,
        sizing_current=Current(incomer_sizing_current_a),
    )
    if incomer_breaker.rating_a.amperes + 1e-9 < incomer_sizing_current_a:
        if service_governs:
            basis_txt = "declared service capacity"
        elif capacitor_governs:
            basis_txt = "capacitor-bank switching current"
        elif largest_way_governs:
            basis_txt = (
                "largest downstream machine running current"
                if largest_is_downstream
                else "largest way running current"
            )
        else:
            basis_txt = f"{'future ' if headroom_applied else ''}demand"
        warnings.append(
            ElectricalWarning(
                code="incomer-exceeds-range",
                severity=WarningSeverity.error,
                message=(
                    f"{panel.name}: {basis_txt} "
                    f"{_dart_str(incomer_sizing_current_a)} A exceeds the largest standard breaker frame "
                    f"({_dart_str(incomer_breaker.rating_a.amperes)} A) — split the board or feed it "
                    "at MV."
                ),
                panel_id=panel.id,
            )
        )

    override_by_id = {b.id: b.breaker_override_a for b in branches}
    for cr in circuits:
        if cr.breaker.rating_a.amperes > incomer_breaker.rating_a.amperes + 1e-9:
            selectivity_floor = cr.circuit_id in opts.feeder_breaker_floor_a
            engine_floor = override_by_id.get(cr.circuit_id) is None
            if engine_floor:
                who = (
                    "the selectivity floor raised this feeder"
                    if selectivity_floor
                    else "the engine sized this way"
                )
                msg = (
                    f"{panel.name} / {cr.name}: "
                    f"{who} "
                    f"to {_num(cr.breaker.rating_a.amperes)} A, above the "
                    f"board's own {_num(incomer_breaker.rating_a.amperes)} A "
                    "incomer — raise the incomer to at least "
                    f"{_num(cr.breaker.rating_a.amperes)} A (this board's "
                    "spare-capacity headroom) so the rating chain stays "
                    "consistent."
                )
            else:
                msg = (
                    f"{panel.name} / {cr.name}: the outgoing "
                    f"{_num(cr.breaker.rating_a.amperes)} A device is rated above "
                    f"the board's own {_num(incomer_breaker.rating_a.amperes)} A "
                    "incomer — the incomer always trips first, so the pair cannot "
                    "discriminate; lower the way (breaker override) or raise the "
                    "incomer."
                )
            warnings.append(
                ElectricalWarning(
                    code="outgoing-exceeds-incomer",
                    severity=WarningSeverity.info if engine_floor else WarningSeverity.warning,
                    message=msg,
                    panel_id=panel.id,
                    circuit_id=cr.circuit_id,
                )
            )

    # FOLD 1 — busbar short-circuit withstand.
    utility_fault_ka = (
        opts.fault_level_a.amperes / 1000.0
        if (opts.fault_level_a is not None and opts.fault_level_a.amperes > 0)
        else 0.0
    )
    genset_fault_ka = (
        opts.genset_withstand_fault_level_a.amperes / 1000.0
        if (
            utility_fault_ka > 0
            and opts.genset_withstand_fault_level_a is not None
            and opts.genset_withstand_fault_level_a.amperes / 1000.0 > utility_fault_ka + 1e-9
        )
        else 0.0
    )
    genset_governs_bus = genset_fault_ka > 0
    fault_ka = genset_fault_ka if genset_governs_bus else utility_fault_ka
    clearing_time_s = opts.busbar_clearing_time_s

    busbar = size_busbar(
        profile,
        Current(incomer_sizing_current_a),
        min_ampacity_a=incomer_breaker.rating_a,
        fault_ka=fault_ka,
        clearing_time_s=clearing_time_s,
    )

    # FOLD 2 — harmonics triplen-neutral oversize.
    triplen_fraction = _single_phase_non_linear_fraction(
        comps,
        feeder_triplen_share={
            b.id: opts.feeder_neutral_load[b.feeds_panel_id].triplen_fraction
            for b in branches
            if b.feeds_panel_id is not None and b.feeds_panel_id in opts.feeder_neutral_load
        },
    )
    n_factor = round_to(neutral_oversize_factor(triplen_fraction), 2)
    neutral_pe = size_neutral_pe_bars(
        busbar.csa_mm2,
        busbar.ampacity_a,
        profile=profile,
        neutral_oversize_factor=n_factor,
        triplen_fraction=triplen_fraction,
        phase_sizing_current_a=incomer_sizing_current_a,
        phase_parallel_bars=busbar.parallel_bars,
    )

    def _way_phase(i: int) -> PhaseAssignment:
        a = balance.assignment.get(comps[i].result.circuit_id)
        return a if a in (PhaseAssignment.l2, PhaseAssignment.l3) else PhaseAssignment.l1

    way_loads = [
        _BusbarWayLoad(
            comps[i].result.circuit_id,
            _busbar_way_current_a(comps[i].result, branches[i], opts.feeder_capacitor_floor_a),
            comps[i].three_phase,
            _way_phase(i),
            branches[i].busbar_break_before,
            comps[i].result.breaker.rating_a.amperes,
        )
        for i in range(len(comps))
    ] + [_BusbarWayLoad(f"__spare_{s}", 0, False, PhaseAssignment.l1, False) for s in range(spare_ways_reserved)]
    busbar_sections = split_busbar_sections(
        profile,
        way_loads,
        max_ways=profile.max_ways_per_busbar,
        max_section_current_a=profile.max_busbar_section_current_a,
        system=panel.system,
        fault_ka=fault_ka,
        clearing_time_s=clearing_time_s,
    )

    def utility_withstand(b: BusbarResult) -> BusbarWithstand | None:
        w = b.withstand
        if w is None or not genset_governs_bus:
            return w
        return check_busbar_withstand(profile, b.csa_mm2, utility_fault_ka, duration_s=clearing_time_s)

    main_utility_w = utility_withstand(busbar)
    if main_utility_w is not None and not main_utility_w.adequate:
        warnings.append(
            ElectricalWarning(
                code="busbar-withstand-inadequate",
                severity=WarningSeverity.error,
                message=(
                    f"{panel.name}: even the largest standard bar ({_dart_str(busbar.csa_mm2)} mm², "
                    f"Icw {_dart_str(main_utility_w.icw_ka)} kA) is below the "
                    f"{_dart_str(main_utility_w.fault_ka)} kA prospective fault — use parallel "
                    "bars, brace the run, or add upstream current limiting."
                ),
                panel_id=panel.id,
            )
        )
    for section in busbar_sections:
        w = utility_withstand(section.busbar)
        if w is not None and not w.adequate:
            where = (
                f"{panel.name} busbar section {section.index}"
                if len(busbar_sections) > 1
                else panel.name
            )
            warnings.append(
                ElectricalWarning(
                    code="busbar-withstand-inadequate",
                    severity=WarningSeverity.error,
                    message=(
                        f"{where}: bar {_dart_str(section.busbar.csa_mm2)} mm² (Icw {_dart_str(w.icw_ka)} kA) is "
                        f"below the {_dart_str(w.fault_ka)} kA prospective fault — use parallel bars, "
                        "brace the run, or add upstream current limiting."
                    ),
                    panel_id=panel.id,
                )
            )

    def beyond_table(b: BusbarResult, where: str) -> None:
        if b.parallel_bars <= 1:
            return
        bar = f"{_num(b.width_mm)}x{_num(b.thickness_mm)}"
        warnings.append(
            ElectricalWarning(
                code="busbar-beyond-standard-table",
                severity=WarningSeverity.info,
                message=(
                    f"{where}: {_num(b.total_current_a.amperes)} A exceeds the largest "
                    f"standard bar — specified as {b.parallel_bars} x ({bar}) parallel "
                    f"bars ({_num(b.csa_mm2)} mm2), rated {_num(b.ampacity_a.amperes)} A "
                    f"after the parallel-bar derating (x{_dart_str(parallel_bar_factor(b.parallel_bars))}); "
                    "confirm with the assembly manufacturer, or use a busway."
                ),
                panel_id=panel.id,
            )
        )

    beyond_table(busbar, panel.name)
    for section in busbar_sections:
        beyond_table(
            section.busbar,
            f"{panel.name} busbar section {section.index}" if len(busbar_sections) > 1 else panel.name,
        )
    if neutral_pe.neutral_oversize_factor > 1:
        if neutral_pe.oversized:
            tail = f"neutral bar oversized to {neutral_bar_spec(neutral_pe)} (phase bar {_num(busbar.csa_mm2)} mm²)"
        else:
            tail = (
                f"the full-size {_num(neutral_pe.neutral_csa_mm2)} mm² neutral bar (the phase bar, "
                "sized for the fault withstand / incomer) already carries it"
            )
        warnings.append(
            ElectricalWarning(
                code="harmonics-neutral-oversize",
                severity=WarningSeverity.info,
                message=(
                    f"{panel.name}: single-phase non-linear load "
                    f"({_dart_round(triplen_fraction * 100)}%) raises triplen-harmonic "
                    f"neutral current to ~{_dart_str(neutral_pe.neutral_oversize_factor)}x phase — "
                    f"{tail}."
                ),
                panel_id=panel.id,
            )
        )

    demand_w = connected_w * panel.diversity_factor
    future_load_w = demand_w * headroom_multiplier

    return ElectricalPanelResult(
        panel_id=panel.id,
        name=panel.name,
        tag=panel.tag,
        system=panel.system,
        circuits=circuits,
        incomer=incomer,
        busbar=busbar,
        busbar_sections=busbar_sections,
        neutral_pe_bars=neutral_pe,
        connected_w=round_to(connected_w, 0),
        demand_w=round_to(demand_w, 0),
        demand_current=Current(demand_current_a),
        future_load_w=round_to(future_load_w, 0),
        headroom_applied=headroom_applied,
        spare_ways_reserved=spare_ways_reserved,
        capacitor_current_a=capacitor_floor_a,
        largest_downstream_run_a=largest_way_run_a,
        largest_downstream_run_lines_a=largest_way_run_lines_a,
        phase_balance=PhaseBalanceResult(
            l1=balance.l1,
            l2=balance.l2,
            l3=balance.l3,
            imbalance_percent=balance.imbalance_percent,
            imbalance_reducible=imbalance_reducible,
        ),
        warnings=warnings,
        diversity_factor=panel.diversity_factor,
    )



_PHASE_RING: tuple[PhaseAssignment, PhaseAssignment, PhaseAssignment] = (
    PhaseAssignment.l1,
    PhaseAssignment.l2,
    PhaseAssignment.l3,
)


@dual_kwargs
def compute_system(
    profile: ElectricalStandardsProfile,
    project: ElectricalProject,
    *,
    calibration_by_sheet: Mapping[str, Any] | None = None,
    building: BuildingLevels | None = None,
    origin_fault_level: Current | None = None,
    busbar_clearing_time_s: float = busbar_default_clearing_time_s,
    diversity_library: Any | None = None,
    prior_assignments: Mapping[str, Mapping[str, PhaseAssignment]] | None = None,
    phase_reassign_threshold_a: float = 0.0,
    genset_ads_floor_kva: float | None = None,
) -> ElectricalSystemResult:
    """Compute a whole project (building): walk the panel feeder tree bottom-up."""
    from .genset_backup import is_essential_by_name

    cal_map: dict[str, Any] = dict(calibration_by_sheet) if calibration_by_sheet is not None else {}
    prior_map: Mapping[str, Mapping[str, PhaseAssignment]] = (
        prior_assignments if prior_assignments is not None else {}
    )

    panels = project.panels
    by_id: dict[str, ElectricalPanel] = {p.id: p for p in panels}
    prior: dict[str, dict[str, PhaseAssignment]] = {}
    for p in panels:
        m: dict[str, PhaseAssignment] = {}
        for c in p.circuits:
            if c.assigned_phase is not None:
                m[c.id] = _line_assign(c.assigned_phase)
        if p.id in prior_map:
            m.update(prior_map[p.id])
        if m:
            prior[p.id] = m

    doc_labelled: set[str] = {k for k, v in prior.items() if len(v) > 0}
    base_warnings: list[ElectricalWarning] = []

    parent_of: dict[str, str] = {}
    for p in panels:
        for c in p.circuits:
            if c.feeds_panel_id is not None:
                parent_of[c.feeds_panel_id] = p.id

    panel_systems: dict[str, ElectricalSystem] = {p.id: p.system for p in panels}
    for child_id, parent_id in parent_of.items():
        child = by_id.get(child_id)
        parent = by_id.get(parent_id)
        if (
            child is not None
            and child.system == ElectricalSystem.threePhase
            and parent is not None
            and parent.system == ElectricalSystem.singlePhase
        ):
            base_warnings.append(
                ElectricalWarning(
                    code="feeder-phase-mismatch",
                    severity=WarningSeverity.error,
                    message=(
                        f"{child.name}: a three-phase panel cannot be fed from the "
                        f"single-phase {parent.name} — change a panel system or re-parent "
                        "the feeder."
                    ),
                    panel_id=child.id,
                )
            )

    visited: set[str] = set()
    in_stack: set[str] = set()
    post_order: list[str] = []
    pre_order: list[str] = []
    cycle = False

    def children_of(id: str) -> list[ElectricalPanel]:
        return [p for p in panels if parent_of.get(p.id) == id]

    def dfs(id: str) -> None:
        nonlocal cycle
        if id in in_stack:
            cycle = True
            return
        if id in visited:
            return
        in_stack.add(id)
        pre_order.append(id)
        for child in children_of(id):
            dfs(child.id)
        in_stack.remove(id)
        visited.add(id)
        post_order.append(id)

    roots = [p for p in panels if p.id not in parent_of]
    service_ids = study_service_root_ids(project)
    service_roots = [r for r in roots if r.id in service_ids]
    for r in roots:
        dfs(r.id)
    for p in panels:
        if p.id not in visited:
            cycle = True
            post_order.append(p.id)
            if p.id not in pre_order:
                pre_order.append(p.id)
            visited.add(p.id)
    if cycle:
        base_warnings.append(
            ElectricalWarning(
                code="feeder-cycle",
                severity=WarningSeverity.error,
                message="Feeder topology contains a cycle; system aggregation may be incomplete.",
            )
        )

    service_capacity_va = service_entrance_capacity_va(project)
    service_min_current_a: float | None = None
    single_phase_root_on_three_phase_daya = False
    if service_capacity_va is not None and service_capacity_va > 0 and len(service_roots) == 1:
        root = service_roots[0]
        v = root.voltage.volts
        if v > 0:
            single_phase_root_on_three_phase_daya = (
                root.system == ElectricalSystem.singlePhase
                and service_capacity_va > pln_daya_va_1ph[-1] + 1e-9
            )
            if single_phase_root_on_three_phase_daya:
                service_min_current_a = line_current_for_capacity_a(
                    service_capacity_va,
                    ElectricalSystem.threePhase,
                    k_three_phase_service_line_voltage_v,
                )
            else:
                service_min_current_a = line_current_for_capacity_a(
                    service_capacity_va, root.system, v
                )

    feeder_load_w_by_panel: dict[str, dict[str, float]] = {}
    panel_demand_w: dict[str, float] = {}
    panel_demand_va: dict[str, float] = {}
    panel_power_factor: dict[str, float] = {}

    def ups_in(id: str | None) -> float:
        return k_ups_input_factor if (id is not None and (by_id.get(id) is not None and by_id[id].ups_backed)) else 1.0

    for id in post_order:
        panel = by_id.get(id)
        if panel is None:
            continue
        feeder_load_w: dict[str, float] = {}
        connected_micro_w = 0
        connected_micro_va = 0
        for c in panel.circuits:
            if c.role != CircuitRole.branch:
                continue
            load = (
                panel_demand_w.get(c.feeds_panel_id, 0.0) * ups_in(c.feeds_panel_id)
                if c.feeds_panel_id is not None
                else circuit_connected_w(
                    c,
                    library=diversity_library,
                    diversity_library_id=panel.diversity_library_id,
                )
            )
            if c.feeds_panel_id is not None:
                feeder_load_w[c.feeds_panel_id] = load
            connected_micro_w += _micro(load)
            pf = (
                panel_power_factor.get(c.feeds_panel_id, c.cos_phi)
                if c.feeds_panel_id is not None
                else c.cos_phi
            )
            connected_micro_va += _micro(load / pf if pf > 0 else load)
        connected_w = _from_micro(connected_micro_w)
        connected_va = _from_micro(connected_micro_va)
        feeder_load_w_by_panel[id] = feeder_load_w
        panel_demand_w[id] = connected_w * panel.diversity_factor
        panel_demand_va[id] = connected_va * panel.diversity_factor
        if connected_va > 0 and connected_w > 0:
            panel_power_factor[id] = min(1.0, connected_w / connected_va)

    tt_feeder_rcd: dict[str, TtFeederRcdBasis] = {}
    if project.earthing_system == EarthingSystem.tt:
        sub_type: dict[str, RcdType | None] = {}
        sub_life_only: dict[str, bool | None] = {}
        sub_levels: dict[str, int] = {}
        sub_below_ma: dict[str, int] = {}
        feeder_ma: dict[str, int] = {}

        def max_type(a: RcdType | None, b: RcdType | None) -> RcdType | None:
            if a is None:
                return b
            if b is None:
                return a
            return b if rcd_type_rank(b) > rcd_type_rank(a) else a

        for id in post_order:
            panel = by_id.get(id)
            if panel is None:
                continue
            best: RcdType | None = None
            any_load = False
            all_life = True
            levels = 0
            below_ma = 0
            for c in panel.circuits:
                child = c.feeds_panel_id
                if child is not None:
                    lo = sub_life_only.get(child)
                    if lo is not None:
                        any_load = True
                        if not lo:
                            all_life = False
                    child_levels = sub_levels.get(child, 0)
                    best = max_type(best, sub_type.get(child))
                    if (not c.life_safety) and lo is not True:
                        levels = max(levels, child_levels + 1)
                        below_ma = max(below_ma, feeder_ma.get(child, 0))
                    else:
                        levels = max(levels, child_levels)
                        below_ma = max(below_ma, sub_below_ma.get(child, 0))
                    continue
                if c.load_kind == LoadKind.spare:
                    continue
                any_load = True
                if c.life_safety:
                    continue
                all_life = False
                below_ma = max(
                    below_ma,
                    tt_final_rcd_ma(
                        c.load_kind,
                        design_current=Current(64),
                        has_vfd=c.starter_type == StarterType.vfd,
                    ),
                )
                best = max_type(
                    best,
                    recommended_rcd_type(
                        c.load_kind,
                        has_vfd=c.starter_type == StarterType.vfd,
                    ).type,
                )
            sub_type[id] = best
            sub_life_only[id] = all_life if any_load else None
            sub_levels[id] = levels
            sub_below_ma[id] = below_ma
            feeder_ma[id] = (
                tt_feeder_rcd_ma_above(below_ma) if below_ma > 0 else tt_feeder_rcd_ma(levels)
            )
        for child in parent_of.keys():
            tt_feeder_rcd[child] = TtFeederRcdBasis(
                downstream_type=sub_type.get(child),
                rcd_feeder_levels_below=sub_levels.get(child, 0),
                life_safety_only=sub_life_only.get(child) is True,
                max_downstream_ma=sub_below_ma.get(child, 0),
            )

    capacitor_floor_by_panel: dict[str, float] = {}
    for id in post_order:
        panel = by_id.get(id)
        if panel is None:
            continue
        f = panel_capacitor_floor_a(
            panel, child_floor_a=capacitor_floor_by_panel, panel_systems=panel_systems
        )
        if f > 0:
            capacitor_floor_by_panel[id] = f
    if capacitor_floor_by_panel:
        for id in post_order:
            panel = by_id.get(id)
            if panel is None or id not in capacitor_floor_by_panel:
                continue
            solved = compute_panel(
                profile,
                panel,
                opts=ComputePanelOptions(
                    feeder_load_w=feeder_load_w_by_panel.get(id, {}),
                    feeder_power_factor=panel_power_factor,
                    feeder_capacitor_floor_a=capacitor_floor_by_panel,
                    panel_systems=panel_systems,
                    earthing_system=project.earthing_system,
                    tt_feeder_rcd=tt_feeder_rcd,
                    calibration_by_sheet=cal_map,
                    building=building,
                    panel_by_id=by_id,
                    diversity_library=diversity_library,
                    prior_assignment=prior.get(id, {}),
                    phase_reassign_threshold_a=phase_reassign_threshold_a,
                ),
            ).capacitor_current_a
            if solved > 0:
                capacitor_floor_by_panel[id] = solved

    feeder_lines_by_panel: dict[str, list[float]] = {}
    feeder_neutral_by_panel: dict[str, FedNeutralLoad] = {}

    def fed_opts(panel: ElectricalPanel) -> ComputePanelOptions:
        return ComputePanelOptions(
            feeder_load_w=feeder_load_w_by_panel.get(panel.id, {}),
            feeder_power_factor=panel_power_factor,
            feeder_capacitor_floor_a=capacitor_floor_by_panel,
            feeder_line_currents_a=feeder_lines_by_panel,
            feeder_neutral_load=feeder_neutral_by_panel,
            panel_systems=panel_systems,
            earthing_system=project.earthing_system,
            tt_feeder_rcd=tt_feeder_rcd,
            calibration_by_sheet=cal_map,
            building=building,
            panel_by_id=by_id,
            diversity_library=diversity_library,
            prior_assignment=prior.get(panel.id, {}),
            phase_reassign_threshold_a=phase_reassign_threshold_a,
        )

    def solve_fed_lines(panel: ElectricalPanel) -> ElectricalPanelResult:
        return compute_panel(profile, panel, opts=fed_opts(panel))

    fed_balance: dict[str, dict[str, PhaseAssignment]] = {}

    def assignment_of(r: ElectricalPanelResult) -> dict[str, PhaseAssignment]:
        return {c.circuit_id: c.phase for c in r.circuits}

    def rotatable(id: str, seen: set[str] | None = None) -> bool:
        visiting = seen if seen is not None else set()
        if id in visiting:
            return False
        visiting.add(id)
        panel = by_id.get(id)
        if panel is None or panel.ups_backed:
            return False
        if panel.system != ElectricalSystem.threePhase:
            return False
        if id not in fed_balance:
            return False
        for c in panel.circuits:
            if c.role != CircuitRole.branch:
                continue
            if c.load_kind == LoadKind.capacitor:
                return False
            if c.phase_override is not None:
                return False
            fed = c.feeds_panel_id
            if fed is not None and fed in feeder_lines_by_panel and not rotatable(fed, visiting):
                return False
        return True

    def rotation_subtree(id: str) -> list[str]:
        out: list[str] = []

        def walk(b: str) -> None:
            panel = by_id.get(b)
            if panel is None:
                return
            for c in panel.circuits:
                fed = c.feeds_panel_id
                if (
                    c.role == CircuitRole.branch
                    and fed is not None
                    and fed in feeder_lines_by_panel
                    and fed not in out
                ):
                    walk(fed)
            if b not in out:
                out.append(b)

        walk(id)
        return out

    def rotated(a: PhaseAssignment, r: int) -> PhaseAssignment:
        if a == PhaseAssignment.threePhase:
            return a
        idx = _PHASE_RING.index(a) if a in _PHASE_RING else 0
        return _PHASE_RING[(idx + r) % 3]

    def shifted(ls: Sequence[float], r: int) -> list[float]:
        out = [0.0, 0.0, 0.0]
        for i in range(3):
            out[(i + r) % 3] = ls[i]
        return out

    def rotate_fed_children(parent_id: str) -> None:
        parent = by_id.get(parent_id)
        if parent is None or parent.system != ElectricalSystem.threePhase:
            return
        kids: list[str] = []
        fixed = [0.0, 0.0, 0.0]
        for c in parent.circuits:
            k = c.feeds_panel_id
            if c.role != CircuitRole.branch or k is None:
                continue
            ls = feeder_lines_by_panel.get(k)
            if ls is None:
                continue
            if rotatable(k):
                kids.append(k)
            else:
                m = min(ls)
                for i in range(3):
                    fixed[i] += ls[i] - m
        if not kids:
            return

        def score(l: Sequence[float]) -> tuple[float, float]:
            mx = max(l)
            return (mx, mx - min(l))

        def better(a: tuple[float, float], b: tuple[float, float]) -> bool:
            return a[0] < b[0] - 1e-9 or (abs(a[0] - b[0]) <= 1e-9 and a[1] < b[1] - 1e-9)

        def greedy(free: Callable[[str], bool]) -> tuple[list[int], list[float]]:
            acc = list(fixed)
            picks: list[int] = []
            for k in kids:
                ls = feeder_lines_by_panel[k]
                m = min(ls)
                ex = [v - m for v in ls]
                best = 0
                best_score = score([acc[i] + ex[i] for i in range(3)])
                if free(k):
                    for r in range(1, 3):
                        sh = shifted(ex, r)
                        sc_val = score([acc[i] + sh[i] for i in range(3)])
                        if better(sc_val, best_score):
                            best = r
                            best_score = sc_val
                sh = shifted(ex, best)
                for i in range(3):
                    acc[i] += sh[i]
                picks.append(best)
            return (picks, acc)

        def labelled(k: str) -> bool:
            return any(b in doc_labelled for b in rotation_subtree(k))

        original = {k: feeder_lines_by_panel[k] for k in kids}
        parent_pcs = _panel_comps(profile, parent, fed_opts(parent)).phase_circuits
        kid_index = {kids[i]: i for i in range(len(kids))}
        feeder_kid: dict[str, int] = {
            c.id: kid_index[c.feeds_panel_id]
            for c in parent.circuits
            if c.role == CircuitRole.branch
            and c.feeds_panel_id is not None
            and c.feeds_panel_id in kid_index
        }

        def parent_score(picks: list[int]) -> tuple[float, float]:
            pcs = [
                pc
                if pc.id not in feeder_kid
                else _PhaseCircuit(
                    pc.id,
                    pc.three_phase,
                    pc.current_a,
                    pc.pinned,
                    lines=shifted(original[kids[feeder_kid[pc.id]]], picks[feeder_kid[pc.id]]),
                )
                for pc in parent_pcs
            ]
            b = balance_phases(
                pcs,
                parent.system,
                prior=prior.get(parent_id, {}),
                reassign_threshold_a=phase_reassign_threshold_a,
            )
            return score([b.l1, b.l2, b.l3])

        cache: dict[str, tuple[float, float]] = {}

        def sc(p: list[int]) -> tuple[float, float]:
            key = ",".join(str(x) for x in p)
            if key not in cache:
                cache[key] = parent_score(p)
            return cache[key]

        identity = [0] * len(kids)

        def moves_labelled(p: list[int]) -> bool:
            return any(p[i] != 0 and labelled(kids[i]) for i in range(len(kids)))

        best_unl = identity
        s_unl = sc(identity)
        best_all = identity
        s_all = s_unl
        if len(kids) <= k_rotation_exhaustive_max_boards:
            p = [0] * len(kids)
            while True:
                i = len(kids) - 1
                while i >= 0 and p[i] == 2:
                    p[i] = 0
                    i -= 1
                if i < 0:
                    break
                p[i] += 1
                s = sc(p)
                if better(s, s_all):
                    s_all = s
                    best_all = list(p)
                if (not moves_labelled(p)) and better(s, s_unl):
                    s_unl = s
                    best_unl = list(p)
        else:
            def descent(start: list[int], free: Callable[[int], bool]) -> list[int]:
                cur = list(start)
                s_cur = sc(cur)
                improved = True
                passes = 0
                while improved and passes < 3 * len(kids) + 3:
                    passes += 1
                    improved = False
                    for i in range(len(kids)):
                        if not free(i):
                            continue
                        for r in range(3):
                            if r == cur[i]:
                                continue
                            cand = list(cur)
                            cand[i] = r
                            s = sc(cand)
                            if better(s, s_cur):
                                cur = cand
                                s_cur = s
                                improved = True
                return cur

            kept = greedy(lambda k: not labelled(k))[0]
            if better(sc(kept), s_unl):
                best_unl = kept
            best_unl = descent(best_unl, lambda i: not labelled(kids[i]))
            s_unl = sc(best_unl)
            all_pick = greedy(lambda _: True)[0]
            best_all = all_pick if better(sc(all_pick), s_unl) else best_unl
            best_all = descent(best_all, lambda _: True)
            s_all = sc(best_all)
            if better(s_unl, s_all):
                best_all = best_unl
                s_all = s_unl

        picks = best_unl
        if not _list_eq(best_all, best_unl):
            gain = s_unl[0] - s_all[0]
            if better(s_all, s_unl) if not moves_labelled(best_all) else gain > max(phase_reassign_threshold_a, 1e-9):
                picks = best_all

        for i in range(len(kids)):
            r = picks[i]
            if r == 0:
                continue
            for b in rotation_subtree(kids[i]):
                fb = fed_balance.get(b)
                if fb is None:
                    continue
                prior[b] = {
                    k_id: rotated(v, r)
                    for k_id, v in fb.items()
                    if v != PhaseAssignment.threePhase
                }
                solved = solve_fed_lines(by_id[b])
                bal = solved.phase_balance
                fed_balance[b] = assignment_of(solved)
                d = by_id[b].diversity_factor
                feeder_lines_by_panel[b] = [bal.l1 * d, bal.l2 * d, bal.l3 * d]

    for id in post_order:
        rotate_fed_children(id)
        panel = by_id.get(id)
        if panel is None or id not in parent_of:
            continue
        if panel.system != ElectricalSystem.threePhase:
            continue

        def _is_maybe_imbalanced(c: ElectricalCircuit) -> bool:
            if c.role != CircuitRole.branch:
                return False
            fed = c.feeds_panel_id
            if fed is not None:
                return (
                    panel_systems.get(fed) == ElectricalSystem.singlePhase
                    or fed in feeder_lines_by_panel
                    or fed in feeder_neutral_by_panel
                )
            if c.load_kind == LoadKind.capacitor or c.load_kind == LoadKind.spare:
                return False
            return c.phase_override is not None or not circuit_is_three_phase(
                panel_system=panel.system,
                kind=c.load_kind,
                load_w=c.load_w,
                motor_kw=c.motor_kw,
                phases=c.phases,
            )

        if not any(_is_maybe_imbalanced(c) for c in panel.circuits):
            continue
        solved = solve_fed_lines(panel)
        fed_balance[id] = assignment_of(solved)
        b = solved.phase_balance
        d = panel.diversity_factor
        if (not panel.ups_backed) and (max(b.l1, b.l2, b.l3) - min(b.l1, b.l2, b.l3)) > 1e-9:
            feeder_lines_by_panel[id] = [b.l1 * d, b.l2 * d, b.l3 * d]
        nb = solved.neutral_pe_bars
        if nb.neutral_oversize_factor > 1:
            feeder_neutral_by_panel[id] = FedNeutralLoad(
                factor=nb.neutral_oversize_factor,
                worst_phase_a=solved.diversified_demand_current.amperes,
                triplen_fraction=nb.triplen_fraction,
            )
        if solved.capacitor_current_a > 0 and id in capacitor_floor_by_panel:
            capacitor_floor_by_panel[id] = solved.capacitor_current_a

    largest_run_by_panel: dict[str, float] = {}
    largest_run_lines_by_panel: dict[str, list[float]] = {}
    for id in post_order:
        panel = by_id.get(id)
        if panel is None or id not in parent_of:
            continue
        solved = compute_panel(
            profile,
            panel,
            opts=ComputePanelOptions(
                feeder_load_w=feeder_load_w_by_panel.get(id, {}),
                feeder_power_factor=panel_power_factor,
                feeder_capacitor_floor_a=capacitor_floor_by_panel,
                feeder_line_currents_a=feeder_lines_by_panel,
                feeder_neutral_load=feeder_neutral_by_panel,
                feeder_largest_run_a=largest_run_by_panel,
                feeder_largest_run_lines_a=largest_run_lines_by_panel,
                panel_systems=panel_systems,
                earthing_system=project.earthing_system,
                tt_feeder_rcd=tt_feeder_rcd,
                calibration_by_sheet=cal_map,
                building=building,
                panel_by_id=by_id,
                diversity_library=diversity_library,
                prior_assignment=prior.get(id, {}),
                phase_reassign_threshold_a=phase_reassign_threshold_a,
            ),
        )
        if solved.largest_downstream_run_a > 0:
            largest_run_by_panel[id] = solved.largest_downstream_run_a
            lines = solved.largest_downstream_run_lines_a
            if lines is not None:
                largest_run_lines_by_panel[id] = lines

    ups_chain_factor: dict[str, float] = {}

    def ups_chain(id: str, seen: set[str] | None = None) -> float:
        cached = ups_chain_factor.get(id)
        if cached is not None:
            return cached
        vis = seen if seen is not None else set()
        if id in vis:
            return 1.0
        vis.add(id)
        parent = parent_of.get(id)
        f = ups_in(id) * (1.0 if parent is None else ups_chain(parent, vis))
        ups_chain_factor[id] = f
        return f

    def top_of(id: str) -> str | None:
        seen: set[str] = set()
        cur = id
        while True:
            parent = parent_of.get(cur)
            if parent is None:
                return cur
            if cur in seen:
                return None
            seen.add(cur)
            cur = parent

    connected_load_micro_w = 0
    for p in panels:
        top = top_of(p.id)
        if top is not None and top in by_id and top not in service_ids:
            continue
        mult = ups_chain(p.id)
        for c in p.circuits:
            if c.role == CircuitRole.branch and c.feeds_panel_id is None:
                w = circuit_undiversified_w(c)
                connected_load_micro_w += _micro(w if mult == 1.0 else w * mult)
    connected_load_w = _from_micro(connected_load_micro_w)

    apply_withstand = origin_fault_level is not None and origin_fault_level.amperes > 0
    origin_isc_a = origin_fault_level.amperes if apply_withstand and origin_fault_level is not None else 0.0

    feeder_circuit_of: dict[str, str] = {}
    feeder_parent_of: dict[str, str] = {}
    for p in panels:
        for c in p.circuits:
            if c.feeds_panel_id is not None:
                feeder_circuit_of[c.feeds_panel_id] = c.id
                feeder_parent_of[c.id] = p.id

    ads_csa_floors: dict[str, float] = {}
    feeder_vd_floors: dict[str, float] = {}
    genset_withstand_a: dict[str, float] = {}
    selectivity_csa_min: dict[str, float] = {}
    selectivity_refused: set[str] = set()
    selectivity_refused_incomer: set[str] = set()
    selectivity_refused_ads: set[str] = set()

    def size_all(
        feeder_breaker_floor_a: Mapping[str, float],
        feeder_breaker_cap_a: Mapping[str, float] | None = None,
        mccb_frame_raise_refused_ids: set[str] | None = None,
    ) -> ElectricalSystemResult:
        cap_map = feeder_breaker_cap_a if feeder_breaker_cap_a is not None else {}
        refused_mccb = mccb_frame_raise_refused_ids if mccb_frame_raise_refused_ids is not None else set()
        warnings: list[ElectricalWarning] = list(base_warnings)
        panel_fault_a: dict[str, float] = {}
        panel_source_z: dict[str, Impedance] = {}
        panel_neutral_z: dict[str, Impedance] = {}

        results: dict[str, ElectricalPanelResult] = {}
        for id in reversed(post_order):
            panel = by_id.get(id)
            if panel is None:
                continue

            fault_level_a: Current | None = None
            if apply_withstand:
                line_voltage_v = fault_basis_line_voltage_v(panel)
                parent_id = parent_of.get(id)
                feeder_id = feeder_circuit_of.get(id)
                if parent_id is None or feeder_id is None:
                    fault_a = origin_isc_a
                    source_z = source_impedance_from_isc(origin_isc_a, line_voltage_v)
                    neutral_z = Impedance(0, 0)
                else:
                    upstream_isc_a = panel_fault_a.get(parent_id, origin_isc_a)
                    upstream_source_z = panel_source_z.get(
                        parent_id, source_impedance_from_isc(origin_isc_a, line_voltage_v)
                    )
                    pr_up = results.get(parent_id)
                    feeder_result = (
                        next((c for c in pr_up.circuits if c.circuit_id == feeder_id), None)
                        if pr_up is not None
                        else None
                    )
                    pm_up = by_id.get(parent_id)
                    feeder_model = (
                        next((c for c in pm_up.circuits if c.id == feeder_id), None)
                        if pm_up is not None
                        else None
                    )
                    csa = feeder_result.cable.csa_mm2 if feeder_result is not None else 0.0
                    runs = (
                        feeder_result.cable.runs_per_phase
                        if (feeder_result is not None and (feeder_result.cable.runs_per_phase or 1) > 1)
                        else 1
                    )
                    assert runs is not None
                    length_m = solved_run_length_m(feeder_result, feeder_model)
                    feeder_material = pm_up.material if pm_up is not None else panel.material
                    single = conductor_impedance(profile, csa, length_m, feeder_material)
                    feeder_z = Impedance(single.r_ohm / runs, single.x_ohm / runs)
                    source_z = upstream_source_z + cold_max_fault_impedance(feeder_z, feeder_material)
                    neutral_z = panel_neutral_z.get(parent_id, Impedance(0, 0)) + cold_max_fault_impedance(
                        feeder_neutral_impedance(
                            profile,
                            csa,
                            feeder_result.grounding.neutral_csa_mm2 if feeder_result is not None else 0.0,
                            length_m,
                            feeder_material,
                            runs,
                        ),
                        feeder_material,
                    )
                    fault_a = sub_panel_bus_fault_a(panel, source_z, neutral_z, upstream_isc_a)
                panel_fault_a[id] = fault_a
                panel_source_z[id] = source_z
                panel_neutral_z[id] = neutral_z
                fault_level_a = Current(fault_a)

            results[id] = compute_panel(
                profile,
                panel,
                opts=ComputePanelOptions(
                    feeder_load_w=feeder_load_w_by_panel.get(id, {}),
                    feeder_power_factor=panel_power_factor,
                    feeder_capacitor_floor_a=capacitor_floor_by_panel,
                    panel_systems=panel_systems,
                    earthing_system=project.earthing_system,
                    tt_feeder_rcd=tt_feeder_rcd,
                    fault_level_a=fault_level_a,
                    genset_withstand_fault_level_a=(
                        Current(genset_withstand_a[id]) if id in genset_withstand_a else None
                    ),
                    busbar_clearing_time_s=busbar_clearing_time_s,
                    calibration_by_sheet=cal_map,
                    building=building,
                    panel_by_id=by_id,
                    diversity_library=diversity_library,
                    prior_assignment=prior.get(id, {}),
                    phase_reassign_threshold_a=phase_reassign_threshold_a,
                    feeder_breaker_floor_a=dict(feeder_breaker_floor_a),
                    feeder_breaker_cap_a=dict(cap_map),
                    mccb_frame_raise_refused_ids=set(refused_mccb),
                    ads_csa_floor_mm2=dict(ads_csa_floors),
                    feeder_vd_csa_floor_mm2=dict(feeder_vd_floors),
                    selectivity_csa_min_mm2=dict(selectivity_csa_min),
                    selectivity_raise_refused_ids=set(selectivity_refused),
                    feeder_line_currents_a=feeder_lines_by_panel,
                    feeder_neutral_load=feeder_neutral_by_panel,
                    feeder_largest_run_a=largest_run_by_panel,
                    feeder_largest_run_lines_a=largest_run_lines_by_panel,
                    service_min_current_a=(
                        service_min_current_a
                        if (len(service_roots) == 1 and id == service_roots[0].id)
                        else None
                    ),
                ),
            )

        panel_upstream_drop_pct: dict[str, float] = {}
        for id in reversed(post_order):
            parent_id = parent_of.get(id)
            upstream = 0.0
            if parent_id is not None:
                parent = by_id.get(parent_id)
                feeder = (
                    next((c for c in parent.circuits if c.feeds_panel_id == id), None)
                    if parent is not None
                    else None
                )
                pr_up = results.get(parent_id)
                feeder_result = (
                    next((c for c in pr_up.circuits if feeder is not None and c.circuit_id == feeder.id), None)
                    if pr_up is not None
                    else None
                )
                upstream = panel_upstream_drop_pct.get(parent_id, 0.0) + (
                    feeder_result.voltage_drop.drop_percent if feeder_result is not None else 0.0
                )
            upstream = round_to(upstream, 2)
            panel_upstream_drop_pct[id] = upstream

            pr = results.get(id)
            if pr is None:
                continue
            pm = by_id.get(id)
            feeder_ids = {c.id for c in (pm.circuits if pm is not None else ()) if c.feeds_panel_id is not None}
            new_circuits: list[ElectricalCircuitResult] = []
            has_branch_vd = getattr(profile, "max_voltage_drop_branch", None) is not None
            total_vd_limit_pct = round_to(float(profile.max_voltage_drop_general.value) * 100.0, 2)
            for c in pr.circuits:
                cum = round_to(upstream + c.voltage_drop.drop_percent, 2)
                new_circuits.append(c.copy_with(cumulative_drop_percent=cum))
                cum_lim = total_vd_limit_pct if has_branch_vd else c.voltage_drop.limit_percent
                if c.circuit_id not in feeder_ids and cum > cum_lim + 1e-9:
                    w = ElectricalWarning(
                        code="cumulative-voltage-drop-exceeded",
                        severity=WarningSeverity.warning,
                        message=(
                            f"{c.name}: cumulative voltage drop {_dart_str(cum)}% from the origin exceeds "
                            f"the {_dart_str(cum_lim)}% limit (this run "
                            f"{_dart_str(c.voltage_drop.drop_percent)}% + {_dart_str(upstream)}% upstream) — shorten "
                            "the run, upsize the feeder, or relocate the load."
                        ),
                        panel_id=id,
                        circuit_id=c.circuit_id,
                    )
                    pr.warnings.append(w)
                    warnings.append(w)
            results[id] = ElectricalPanelResult(
                panel_id=pr.panel_id,
                name=pr.name,
                tag=pr.tag,
                system=pr.system,
                circuits=new_circuits,
                incomer=pr.incomer,
                busbar=pr.busbar,
                busbar_sections=pr.busbar_sections,
                neutral_pe_bars=pr.neutral_pe_bars,
                connected_w=pr.connected_w,
                demand_w=pr.demand_w,
                demand_current=pr.demand_current,
                demand_va=round_to(max(panel_demand_va.get(id, 0.0), pr.demand_w), 0),
                future_load_w=pr.future_load_w,
                headroom_applied=pr.headroom_applied,
                spare_ways_reserved=pr.spare_ways_reserved,
                capacitor_current_a=pr.capacitor_current_a,
                largest_downstream_run_a=pr.largest_downstream_run_a,
                largest_downstream_run_lines_a=pr.largest_downstream_run_lines_a,
                phase_balance=pr.phase_balance,
                warnings=pr.warnings,
                diversity_factor=pr.diversity_factor,
            )

        for id in reversed(post_order):
            parent = by_id.get(id)
            pr = results.get(id)
            if parent is None or pr is None:
                continue
            for c in parent.circuits:
                child_id = c.feeds_panel_id
                if child_id is None:
                    continue
                child_result = results.get(child_id)
                feeder_result = next((r for r in pr.circuits if r.circuit_id == c.id), None)
                if child_result is None or feeder_result is None:
                    continue
                child_model = by_id.get(child_id)
                child_diversity = child_model.diversity_factor if child_model is not None else 1.0
                ups_input_a = _ups_input_current_a(child_model, child_result)
                child_demand_a = (
                    ups_input_a
                    if ups_input_a is not None
                    else round_to(child_result.demand_current.amperes * child_diversity, 1)
                )
                feeder_rating_a = feeder_result.breaker.rating_a.amperes
                if child_demand_a <= 0 or feeder_rating_a + 1e-9 >= child_demand_a:
                    continue
                imbalance = 0.0 if ups_input_a is not None else child_result.phase_balance.imbalance_percent
                if imbalance <= 0:
                    cause = " — raise the feeder rating"
                elif child_result.phase_balance.imbalance_reducible:
                    cause = (
                        f" (phase imbalance {_dart_str(imbalance)}% — rebalance that board's "
                        "single-phase ways or raise the feeder rating)"
                    )
                else:
                    cause = (
                        f" (phase imbalance {_dart_str(imbalance)}%, inherent to that board's "
                        "single-phase loads — raise the feeder rating)"
                    )
                where_txt = "at its UPS input" if ups_input_a is not None else "on its worst-loaded phase"
                pr.warnings.append(
                    ElectricalWarning(
                        code="feeder-below-fed-demand",
                        severity=WarningSeverity.warning,
                        message=(
                            f"{c.name}: the feeder breaker is {_num(feeder_rating_a)} A but "
                            f"{child_result.name} draws {_num(child_demand_a)} A "
                            f"{where_txt}{cause}."
                        ),
                        panel_id=id,
                        circuit_id=c.id,
                    )
                )

        for id in reversed(post_order):
            parent = by_id.get(id)
            pr = results.get(id)
            if parent is None or pr is None:
                continue
            for c in parent.circuits:
                child_id = c.feeds_panel_id
                if child_id is None:
                    continue
                child = by_id.get(child_id)
                child_result = results.get(child_id)
                feeder_result = next((r for r in pr.circuits if r.circuit_id == c.id), None)
                if child is None or child_result is None or feeder_result is None:
                    continue
                multiplier = (child.headroom if child.headroom is not None else HeadroomSpec.none).demand_multiplier
                if multiplier <= 1.0 + 1e-9:
                    continue
                ups_input_a = _ups_input_current_a(child, child_result)
                future_a = round_to(
                    (
                        ups_input_a
                        if ups_input_a is not None
                        else child_result.demand_current.amperes * child.diversity_factor
                    )
                    * multiplier,
                    1,
                )
                feeder_rating_a = feeder_result.breaker.rating_a.amperes
                if future_a <= 0 or feeder_rating_a + 1e-9 >= future_a:
                    continue
                pr.warnings.append(
                    ElectricalWarning(
                        code="feeder-below-fed-headroom",
                        severity=WarningSeverity.warning,
                        message=(
                            f"{c.name}: {child_result.name} reserves future load to "
                            f"{_num(future_a)} A on its worst-loaded phase, but its feeder "
                            f"breaker is {_num(feeder_rating_a)} A — the reserved capacity "
                            "cannot be drawn; raise the feeder rating (and the boards "
                            "upstream) or reduce the headroom."
                        ),
                        panel_id=id,
                        circuit_id=c.id,
                    )
                )

        if service_min_current_a is not None and single_phase_root_on_three_phase_daya:
            root_result = results.get(service_roots[0].id)
            if root_result is not None:
                assert service_capacity_va is not None
                root_result.warnings.append(
                    ElectricalWarning(
                        code="service-single-phase-root-on-three-phase-daya",
                        severity=WarningSeverity.warning,
                        message=(
                            f"{root_result.name}: the declared "
                            f"{_num(service_capacity_va / 1000)} kVA connection is above the "
                            f"single-phase PLN ladder ({_num(pln_daya_va_1ph[-1] / 1000)} kVA), "
                            "so it is a 3-phase service rated "
                            f"~{_num(round_to(service_min_current_a, 1))} A per phase — a "
                            "single-phase root board loads only one of those phases. Make the "
                            "root board 3-phase, or declare a single-phase daya step."
                        ),
                        panel_id=service_roots[0].id,
                    )
                )

        if service_min_current_a is not None:
            from .genset_backup import ups_input_current_a as _gb_ups_input_current_a

            root_id = service_roots[0].id
            root_result = results.get(root_id)
            root_ups = service_roots[0].ups_backed
            if root_result is None:
                raw_div_a = 0.0
            elif root_ups:
                raw_div_a = _gb_ups_input_current_a(service_roots[0], root_result) or 0.0
            else:
                raw_div_a = round_to(root_result.diversified_demand_current.amperes, 1)
            machine_a = (root_result.largest_downstream_run_a if root_result is not None else 0.0) * (
                k_ups_input_factor if root_ups else 1.0
            )
            machine_governs = machine_a > raw_div_a
            div_a = machine_a if machine_governs else raw_div_a
            if root_result is not None and div_a > service_min_current_a + 1e-9:
                assert service_capacity_va is not None
                what = "the largest single machine running current" if machine_governs else "diversified demand"
                ups_tag = " (UPS input)" if root_ups else ""
                if service_sections(project) > 1:
                    assert project.supply_capacity_va is not None
                    tail = (
                        f"one {_num(service_capacity_va / 1000)} kVA section of the declared "
                        f"{_num(project.supply_capacity_va.volt_amperes / 1000)} kVA "
                        "connection (bus coupler normally open, "
                        f"~{_num(round_to(service_min_current_a, 1))} A) — the section "
                        "would trip under the diversified demand; raise the "
                        "subscribed daya, split the load across both sections or "
                        "shed load."
                    )
                else:
                    tail = (
                        "the declared connection capacity "
                        f"{_num(service_capacity_va / 1000)} kVA "
                        f"(~{_num(round_to(service_min_current_a, 1))} A) — the utility "
                        "limiter would trip under the diversified demand; raise the "
                        "subscribed daya or shed load."
                    )
                root_result.warnings.append(
                    ElectricalWarning(
                        code="service-capacity-below-demand",
                        severity=WarningSeverity.warning,
                        message=(
                            f"{root_result.name}: {what}{ups_tag} "
                            f"{_num(div_a)} A on the worst-loaded phase exceeds {tail}"
                        ),
                        panel_id=root_id,
                    )
                )

        def on_essential_path(id: str) -> bool:
            seen: set[str] = set()
            cur: str | None = id
            while cur is not None and cur not in seen:
                seen.add(cur)
                b = by_id.get(cur)
                if b is not None and (b.essential or is_essential_by_name(b.name)):
                    return True
                cur = parent_of.get(cur)
            return False

        for p in panels:
            if on_essential_path(p.id):
                continue
            pr = results.get(p.id)
            if pr is None:
                continue
            for c in p.circuits:
                if (not c.life_safety) or c.is_feeder:
                    continue
                pr.warnings.append(
                    ElectricalWarning(
                        code="life-safety-not-essential",
                        severity=WarningSeverity.warning,
                        message=(
                            f"{c.name}: life-safety load on {p.name}, which is not on "
                            "the essential (genset-backed) supply — feed it from an essential "
                            f"board or mark {p.name} essential."
                        ),
                        panel_id=p.id,
                        circuit_id=c.id,
                    )
                )

        life_below: dict[str, bool] = {}
        for id in post_order:
            panel = by_id.get(id)
            if panel is None:
                continue
            any_life = False
            for c in panel.circuits:
                child = c.feeds_panel_id
                if child is not None:
                    if life_below.get(child) is True:
                        any_life = True
                    continue
                if c.life_safety and c.load_kind != LoadKind.spare:
                    any_life = True
            life_below[id] = any_life
        for p in panels:
            pr = results.get(p.id)
            if pr is None:
                continue
            for c in p.circuits:
                child = c.feeds_panel_id
                if child is None or c.life_safety:
                    continue
                if life_below.get(child) is not True:
                    continue
                if c.cable_type == "FRC":
                    continue
                child_obj = by_id.get(child)
                child_name = child_obj.name if child_obj is not None else child
                family = (
                    default_cable_family(c.load_kind)
                    if (c.cable_type is None or c.cable_type == "")
                    else c.cable_type
                )
                pr.warnings.append(
                    ElectricalWarning(
                        code="life-safety-feeder-cable",
                        severity=WarningSeverity.warning,
                        message=(
                            f"{c.name}: feeder to {child_name} carries the fire-pump / "
                            f"life-safety supply but is specified as {family} — specify "
                            "fire-resistant cable (FRC/MICA) or a fire-rated route so the "
                            "supply survives a fire."
                        ),
                        panel_id=p.id,
                        circuit_id=c.id,
                    )
                )

        for id in reversed(post_order):
            pr = results.get(id)
            if pr is None:
                continue
            for w in pr.warnings:
                if w.code == "cumulative-voltage-drop-exceeded":
                    continue
                warnings.append(w)

        for p in panels:
            if not p.ups_backed:
                continue
            warnings.append(
                ElectricalWarning(
                    code="ups-not-sized",
                    severity=WarningSeverity.info,
                    message=(
                        f"{p.name}: UPS-backed board — its supply is sized on the "
                        f"UPS input (output ÷ {_num(k_ups_efficiency)} efficiency + "
                        f"{_num(round_to((k_ups_recharge_allowance - 1) * 100, 0))} % battery "
                        "recharge), but no UPS unit or battery is sized or taken off: "
                        "specify the UPS (kVA, autonomy) and enter its battery as a "
                        "source."
                    ),
                    panel_id=p.id,
                )
            )

        root_demand_w = sum(panel_demand_w.get(p.id, 0.0) * ups_in(p.id) for p in service_roots)
        governing_root = governing_root_panel(service_roots, results)
        supply_system = governing_root.system if governing_root is not None else ElectricalSystem.threePhase
        supply_voltage = governing_root.voltage if governing_root is not None else Voltage(400)
        root_demand_va = 0.0
        for r in service_roots:
            w = panel_demand_w.get(r.id, 0.0) * ups_in(r.id)
            va0 = panel_demand_va.get(r.id)
            va = None if va0 is None else va0 * ups_in(r.id)
            root_demand_va += max(va, w) if (va is not None and va > 0) else (w / assumed_building_pf)
        supply = SupplySummary(
            connected_w=round_to(connected_load_w, 0),
            demand_w=round_to(root_demand_w, 0),
            demand_va=ApparentPower(round_to(root_demand_va, 0)),
            system=supply_system,
            voltage=supply_voltage,
        )

        main_result = results.get(governing_root.id) if governing_root is not None else None
        main_demand_ib = main_result.demand_current if main_result is not None else Current(0)
        root_headroom_active = (
            governing_root.headroom if (governing_root is not None and governing_root.headroom is not None) else HeadroomSpec.none
        ).is_active
        incomer_rating = main_result.incomer.breaker.rating_a if main_result is not None else None
        demand_ib = (
            Current(round_to(service_min_current_a, 1))
            if (service_min_current_a is not None and service_min_current_a > main_demand_ib.amperes)
            else main_demand_ib
        )
        demand_breaker = select_breaker(profile, design_current=demand_ib, load_kind=LoadKind.feeder)
        incomer_floored = incomer_rating is not None and (
            root_headroom_active or incomer_rating.amperes > demand_breaker.rating_a.amperes + 1e-9
        )
        if incomer_floored:
            assert incomer_rating is not None
            main_ib = incomer_rating
            main_breaker = None
        else:
            main_ib = demand_ib
            main_breaker = demand_breaker
        assert (main_breaker.rating_a if main_breaker is not None else incomer_rating) is not None
        main_breaker_rating = main_breaker.rating_a if main_breaker is not None else incomer_rating
        assert main_breaker_rating is not None
        main_cable = size_cable(
            profile,
            design_current=main_ib,
            breaker_rating=main_breaker_rating,
            derating_factor=1,
            min_section_mm2=4,
        )
        if not main_cable.ampacity_reached:
            runs = main_cable.runs_per_phase or 1
            in_a = main_breaker_rating.amperes
            req_a = main_cable.iz_required.amperes if main_cable.iz_required is not None else in_a
            warnings.append(
                ElectricalWarning(
                    code="service-cable-ampacity-inadequate",
                    severity=WarningSeverity.warning,
                    message=(
                        f"Service cable: the {_num(in_a)} A service needs more than "
                        f"{runs} parallel runs of {_num(main_cable.csa_mm2)} mm2 (Iz "
                        f"{_num(round_to(main_cable.derated_iz.amperes, 1))} A < required "
                        f"{_num(round_to(req_a, 1))} A) — "
                        "specify a busduct or more parallel runs; the main earthing "
                        "conductor derived from this cable must be re-checked against "
                        "the real service."
                    ),
                    panel_id=governing_root.id if governing_root is not None else None,
                )
            )
        earthing = compute_earthing(
            profile,
            system=project.earthing_system,
            supply_pe_mm2=profile.pe_conductor_size_mm2(main_cable.csa_mm2),
            runs_per_phase=main_cable.runs_per_phase or 1,
        )

        floors_applied: set[str] = set()
        floors_capped: set[str] = set()
        refused_why: dict[str, SelectivityRefusal] = {}
        ladder = profile.standard_breaker_ratings_a
        for cid, floor_v in feeder_breaker_floor_a.items():
            parent_id = feeder_parent_of.get(cid)
            pr_p = results.get(parent_id) if parent_id is not None else None
            r = next((x for x in pr_p.circuits if x.circuit_id == cid), None) if pr_p is not None else None
            if r is None or r.breaker.overridden:
                continue
            if r.breaker.rating_a.amperes + 1e-9 >= floor_v:
                floors_applied.add(cid)
                continue
            floor_rung = next((x for x in ladder if x + 1e-9 >= floor_v), ladder[-1])
            if floor_rung > r.cable.derated_iz.amperes:
                floors_capped.add(cid)
            pm_p = by_id.get(parent_id) if parent_id is not None else None
            model = next((x for x in pm_p.circuits if x.id == cid), None) if pm_p is not None else None
            if model is not None and model.cable_override_mm2 is None:
                if cid in selectivity_refused_incomer:
                    refused_why[cid] = SelectivityRefusal.upstreamIncomer
                elif cid in selectivity_refused_ads:
                    refused_why[cid] = SelectivityRefusal.disconnection
                else:
                    refused_why[cid] = SelectivityRefusal.cableSteps

        return ElectricalSystemResult(
            project_id=project.id,
            panels=results,
            order=list(pre_order),
            total_demand_w=round_to(root_demand_w, 0),
            supply=supply,
            earthing=earthing,
            warnings=warnings,
            feeder_floors_applied=floors_applied,
            feeder_floors_capped=floors_capped,
            feeder_selectivity_refused=refused_why,
            genset_ads_floor_kva=genset_ads_floor_kva,
        )

    from .advanced_study import (
        genset_ads_check,
        genset_fault_basis,
        genset_plant_va,
        service_fault_estimate_for,
    )

    def solve_all() -> ElectricalSystemResult:
        selectivity_csa_min.clear()
        selectivity_refused.clear()
        selectivity_refused_incomer.clear()
        selectivity_refused_ads.clear()
        pass1 = size_all({})

        feeder_floors: dict[str, float] = {}
        for p in panels:
            for c in p.circuits:
                child_id = c.feeds_panel_id
                if child_id is None or c.breaker_override_a is not None:
                    continue
                child_model = by_id.get(child_id)
                if child_model is not None and child_model.ups_backed:
                    continue
                child_result = pass1.panels.get(child_id)
                pr_p = pass1.panels.get(p.id)
                feeder_result = (
                    next((r for r in pr_p.circuits if r.circuit_id == c.id), None)
                    if pr_p is not None
                    else None
                )
                if child_result is None or feeder_result is None:
                    continue
                child_incomer_a = child_result.incomer.breaker.rating_a.amperes
                if child_incomer_a <= 0:
                    continue
                floor_a = selectivity_ratio * child_incomer_a
                if feeder_result.breaker.rating_a.amperes + 1e-9 < floor_a:
                    feeder_floors[c.id] = floor_a
                    upstream_a = pr_p.incomer.breaker.rating_a.amperes if pr_p is not None else None
                    ladder = profile.standard_breaker_ratings_a
                    floor_rung = next((x for x in ladder if x + 1e-9 >= floor_a), ladder[-1])
                    if (
                        c.cable_override_mm2 is None
                        and upstream_a is not None
                        and floor_rung > upstream_a + 1e-9
                    ):
                        selectivity_refused.add(c.id)
                        selectivity_refused_incomer.add(c.id)

        def frame_ads(
            r: ElectricalSystemResult,
            floors: Mapping[str, float],
            caps: Mapping[str, float],
        ) -> ElectricalSystemResult:
            tn = r.earthing.system in (EarthingSystem.tnS, EarthingSystem.tnCs)
            if not tn:
                return r
            mcb_top_a = max(
                (a for a in profile.standard_breaker_ratings_a if profile.breaker_class_for(a) == BreakerClass.mcb),
                default=0.0,
            )
            candidates = [
                w.circuit_id
                for pr in r.panels.values()
                for w in pr.circuits
                if w.load_kind != LoadKind.feeder
                and w.breaker.device_class == BreakerClass.mccb
                and (not w.breaker.overridden)
                and w.breaker.rating_a.amperes <= mcb_top_a + 1e-9
            ]
            if not candidates:
                return r
            origin = (
                origin_fault_level
                or project.origin_fault_level_a
                or service_fault_estimate_for(project, r)
                or Current(default_lv_utility_fault_ka * 1000)
            )
            f = fault_study(r, project, profile, origin_fault_level=origin)
            refused = {
                cid
                for cid in candidates
                if (f.circuits.get(cid) is not None and f.circuits[cid].ads_ok is False)
            }
            if not refused:
                return r
            kept = size_all(floors, caps, refused)
            f2 = fault_study(kept, project, profile, origin_fault_level=origin)
            helps = {
                cid
                for cid in refused
                if (f2.circuits.get(cid) is None or f2.circuits[cid].ads_ok is not False)
            }
            if len(helps) == len(refused):
                return kept
            if not helps:
                return r
            return size_all(floors, caps, helps)

        if not feeder_floors:
            return frame_ads(pass1, {}, {})

        pass2 = size_all(feeder_floors)
        is_tn = pass2.earthing.system in (EarthingSystem.tnS, EarthingSystem.tnCs)
        if not is_tn:
            return pass2
        fault_origin = (
            origin_fault_level
            or project.origin_fault_level_a
            or service_fault_estimate_for(project, pass2)
            or Current(default_lv_utility_fault_ka * 1000)
        )
        ladder = profile.standard_breaker_ratings_a
        sel_sections = profile.standard_sections_mm2
        caps: dict[str, float] = {}
        current = pass2
        for _iter in range(len(ladder) + len(sel_sections) + 1):
            f = fault_study(current, project, profile, origin_fault_level=fault_origin)
            g_basis = genset_fault_basis(project, current)
            fg = (
                None
                if g_basis is None
                else fault_study(current, project, profile, origin_fault_level=Current(g_basis.isc_a))
            )
            changed = False
            for id in sorted(feeder_floors.keys()):
                now = f.circuits.get(id)
                if now is None:
                    continue
                parent_id = feeder_parent_of.get(id)
                pr_now = current.panels.get(parent_id) if parent_id is not None else None
                r_now = (
                    next((x for x in pr_now.circuits if x.circuit_id == id), None)
                    if pr_now is not None
                    else None
                )
                pm_p = by_id.get(parent_id) if parent_id is not None else None
                model = (
                    next((x for x in pm_p.circuits if x.id == id), None) if pm_p is not None else None
                )
                sel_grown = (
                    model is not None
                    and model.cable_override_mm2 is None
                    and id not in selectivity_refused
                    and ((r_now.cable.runs_per_phase or 1) if r_now is not None else 1) <= 1
                )
                fails_genset = (
                    sel_grown
                    and fg is not None
                    and g_basis is not None
                    and parent_id in g_basis.backed
                    and fg.circuits.get(id) is not None
                    and fg.circuits[id].ads_ok is False
                )
                if now.ads_ok is not False and not fails_genset:
                    continue
                pr_load = pass1.panels.get(parent_id) if parent_id is not None else None
                r_load = (
                    next((x for x in pr_load.circuits if x.circuit_id == id), None)
                    if pr_load is not None
                    else None
                )
                if r_now is None or r_load is None:
                    continue
                if sel_grown and r_now.breaker.rating_a.amperes > r_load.breaker.rating_a.amperes + 1e-9:
                    nxt = next((x for x in sel_sections if x > r_now.cable.csa_mm2 + 1e-9), None)
                    base = next(
                        (idx for idx, x in enumerate(sel_sections) if abs(x - r_load.cable.csa_mm2) < 1e-9),
                        -1,
                    )
                    if nxt is not None and sel_sections.index(nxt) - base <= k_selectivity_growth_max_rungs:
                        selectivity_csa_min[id] = nxt
                    else:
                        selectivity_csa_min.pop(id, None)
                        selectivity_refused.add(id)
                        selectivity_refused_ads.add(id)
                    changed = True
                    continue
                rating_now = r_now.breaker.rating_a.amperes
                load_rating = r_load.breaker.rating_a.amperes
                if rating_now <= load_rating + 1e-9:
                    continue
                lower = next((x for x in reversed(ladder) if x < rating_now - 1e-9), load_rating)
                caps[id] = load_rating if lower < load_rating else lower
                changed = True
            if not changed:
                break
            current = size_all(feeder_floors, dict(caps))
        return frame_ads(current, feeder_floors, caps)

    def grow_origin_for(r: ElectricalSystemResult) -> Current:
        return (
            origin_fault_level
            or project.origin_fault_level_a
            or service_fault_estimate_for(project, r)
            or Current(default_lv_utility_fault_ka * 1000)
        )

    def grown_solve() -> ElectricalSystemResult:
        result = solve_all()
        tn_grow = result.earthing.system in (EarthingSystem.tnS, EarthingSystem.tnCs)
        sections = profile.standard_sections_mm2
        load_sized: dict[str, float] = {}
        circuit_model_by_id: dict[str, ElectricalCircuit] = {
            c.id: c for p in panels for c in p.circuits
        }
        feeder_parent_panel: dict[str, str] = {}
        feeder_of_panel: dict[str, str] = {}
        for p in panels:
            for c in p.circuits:
                if c.feeds_panel_id is not None:
                    feeder_parent_panel[c.id] = p.id
                    feeder_of_panel[c.feeds_panel_id] = c.id

        def result_of(r: ElectricalSystemResult, feeder_id: str) -> ElectricalCircuitResult | None:
            pr = r.panels.get(feeder_parent_panel.get(feeder_id, ""))
            if pr is None:
                return None
            return next((x for x in pr.circuits if x.circuit_id == feeder_id), None)

        def growable(r: ElectricalSystemResult, feeder_id: str) -> bool:
            m = circuit_model_by_id.get(feeder_id)
            w = result_of(r, feeder_id)
            if m is None or w is None:
                return False
            if m.cable_override_mm2 is not None:
                return False
            if (w.cable.runs_per_phase or 1) > 1:
                return False
            return any(x > w.cable.csa_mm2 + 1e-9 for x in sections)

        def studies(
            r: ElectricalSystemResult, *, with_genset: bool
        ) -> tuple[FaultStudyResult, FaultStudyResult | None, set[str]]:
            utility = fault_study(r, project, profile, origin_fault_level=grow_origin_for(r))
            if (not tn_grow) or (not with_genset):
                return (utility, None, set())
            g = genset_fault_basis(project, r)
            if g is None:
                return (utility, None, set())
            return (
                utility,
                fault_study(r, project, profile, origin_fault_level=Current(g.isc_a)),
                set(g.backed),
            )

        circuit_panel: dict[str, str] = {c.id: p.id for p in panels for c in p.circuits}

        def ads_fails(st: tuple[FaultStudyResult, FaultStudyResult | None, set[str]], id: str) -> bool:
            u_res = st[0].circuits.get(id)
            if u_res is not None and u_res.ads_ok is False:
                return True
            g = st[1]
            if g is None or circuit_panel.get(id) not in st[2]:
                return False
            g_res = g.circuits.get(id)
            return g_res is not None and g_res.ads_ok is False

        def any_result_of(r: ElectricalSystemResult, id: str) -> ElectricalCircuitResult | None:
            pr = r.panels.get(circuit_panel.get(id, ""))
            if pr is None:
                return None
            return next((x for x in pr.circuits if x.circuit_id == id), None)

        def vd_step(r: ElectricalSystemResult, id: str) -> tuple[float, float] | None:
            m = circuit_model_by_id.get(id)
            w = any_result_of(r, id)
            if m is None or w is None:
                return None
            if m.cable_override_mm2 is not None:
                return None
            if (w.cable.runs_per_phase or 1) > 1 or w.motor_leads is not None:
                return None
            now = w.cable.csa_mm2
            nxt = next((x for x in sections if x > now + 1e-9), None)
            if nxt is None:
                return None
            cos_raw = w.vd_cos_phi if w.vd_cos_phi is not None else m.cos_phi
            cos = max(0.0, min(1.0, cos_raw))
            sin = math.sqrt(max(0.0, 1.0 - cos * cos))
            p_obj = by_id.get(circuit_panel.get(id, ""))
            material = p_obj.material if p_obj is not None else ConductorMaterial.copper
            x = profile.conductor_reactance_ohm_per_km

            def z(csa: float) -> float:
                return profile.conductor_resistance_ohm_per_km(csa, material=material) * cos + x * sin

            z_now = z(now)
            if z_now <= 0:
                return None
            saved = w.voltage_drop.drop_percent * (1.0 - z(nxt) / z_now)
            loaded = max(1, w.grounding.cores - 1)
            copper = (nxt - now) * w.length_m * loaded
            if saved <= 0 or copper <= 0:
                return None
            return (nxt, saved / copper)

        def grow_pass(start: ElectricalSystemResult, *, with_genset: bool) -> ElectricalSystemResult:
            res = start
            start_ads = dict(ads_csa_floors)
            start_vd = dict(feeder_vd_floors)

            def restore_ads(id: str) -> None:
                v = start_ads.get(id)
                if v is None:
                    ads_csa_floors.pop(id, None)
                else:
                    ads_csa_floors[id] = v

            def restore_vd(id: str) -> None:
                v = start_vd.get(id)
                if v is None:
                    feeder_vd_floors.pop(id, None)
                else:
                    feeder_vd_floors[id] = v

            ads_feeders: set[str] = set()
            vd_feeders: set[str] = set()
            grown_finals: set[str] = set()
            vd_grown_for: dict[str, set[str]] = {}
            for _iter in range(4 * len(sections)):
                st = studies(res, with_genset=with_genset)
                want_ads: set[str] = set()
                want_vd: set[str] = set()
                for id in sorted(feeder_parent_panel.keys()):
                    if tn_grow and ads_fails(st, id) and growable(res, id):
                        want_ads.add(id)

                failing: list[str] = []
                for pid in sorted(res.panels.keys()):
                    pr = res.panels[pid]
                    for w in pr.circuits:
                        m = circuit_model_by_id.get(w.circuit_id)
                        if (
                            m is None
                            or m.feeds_panel_id is not None
                            or m.load_kind == LoadKind.feeder
                            or m.load_kind == LoadKind.spare
                            or m.cable_override_mm2 is not None
                        ):
                            continue
                        lim = w.voltage_drop.limit_percent
                        cum_lim = (
                            round_to(float(profile.max_voltage_drop_general.value) * 100.0, 2)
                            if getattr(profile, "max_voltage_drop_branch", None) is not None
                            else lim
                        )
                        if w.cumulative_drop_percent <= cum_lim + 1e-9:
                            continue
                        if w.voltage_drop.drop_percent > lim + 1e-9:
                            continue
                        failing.append(w.circuit_id)

                chain_of: dict[str, list[str]] = {}
                failing_below: dict[str, int] = {}
                for id in failing:
                    chain: list[str] = []
                    at = circuit_panel[id]
                    seen: set[str] = set()
                    while at not in seen:
                        seen.add(at)
                        fid = feeder_of_panel.get(at)
                        if fid is None:
                            break
                        chain.append(fid)
                        failing_below[fid] = failing_below.get(fid, 0) + 1
                        up = feeder_parent_panel.get(fid)
                        if up is None:
                            break
                        at = up
                    chain_of[id] = chain

                for id in failing:
                    own = vd_step(res, id)
                    best: tuple[str, float] | None = None if own is None else (id, own[1])
                    for fid in chain_of[id]:
                        step = vd_step(res, fid)
                        if step is None:
                            continue
                        sc_val = step[1] * failing_below.get(fid, 1)
                        if best is None or sc_val > best[1] * (1.0 + 1e-9) + 1e-15:
                            best = (fid, sc_val)
                    if best is None:
                        continue
                    want_vd.add(best[0])
                    vd_grown_for.setdefault(best[0], set()).add(id)

                if (not want_ads) and (not want_vd):
                    break
                for id in want_ads | want_vd:
                    w_now = any_result_of(res, id)
                    assert w_now is not None
                    now = w_now.cable.csa_mm2
                    nxt = next(x for x in sections if x > now + 1e-9)
                    if id in want_ads:
                        ads_csa_floors[id] = nxt
                        ads_feeders.add(id)
                    else:
                        feeder_vd_floors[id] = nxt
                        vd_feeders.add(id)
                res = solve_all()

            if ads_feeders or vd_feeders:
                st_end = studies(res, with_genset=with_genset)
                reverted = False
                for id in ads_feeders:
                    if ads_fails(st_end, id):
                        restore_ads(id)
                        reverted = True
                still_failing: set[str] = set()
                for pr in res.panels.values():
                    for w in pr.circuits:
                        m = circuit_model_by_id.get(w.circuit_id)
                        if (
                            m is None
                            or m.feeds_panel_id is not None
                            or m.load_kind == LoadKind.feeder
                            or m.load_kind == LoadKind.spare
                            or m.cable_override_mm2 is not None
                        ):
                            continue
                        lim = w.voltage_drop.limit_percent
                        cum_lim = (
                            round_to(float(profile.max_voltage_drop_general.value) * 100.0, 2)
                            if getattr(profile, "max_voltage_drop_branch", None) is not None
                            else lim
                        )
                        if w.voltage_drop.drop_percent <= lim + 1e-9 and w.cumulative_drop_percent > cum_lim + 1e-9:
                            still_failing.add(w.circuit_id)
                for id in sorted(vd_feeders):
                    for_ways = vd_grown_for.get(id, set())
                    if for_ways and for_ways.issubset(still_failing):
                        restore_vd(id)
                        reverted = True
                if reverted:
                    res = solve_all()

            if not tn_grow:
                return res
            for _iter in range(k_ads_csa_growth_max_rungs):
                st = studies(res, with_genset=with_genset)
                grew = False
                for pr in res.panels.values():
                    for w in pr.circuits:
                        if not ads_fails(st, w.circuit_id):
                            continue
                        m = circuit_model_by_id.get(w.circuit_id)
                        if (
                            m is None
                            or m.load_kind == LoadKind.feeder
                            or m.load_kind == LoadKind.spare
                            or m.feeds_panel_id is not None
                            or m.cable_override_mm2 is not None
                            or m.breaker_override_a is not None
                            or (w.cable.runs_per_phase or 1) > 1
                            or (w.motor_leads is not None and (w.motor_leads.runs_per_phase or 1) > 1)
                        ):
                            continue
                        now = w.motor_leads.csa_mm2 if w.motor_leads is not None else w.cable.csa_mm2
                        base = load_sized.setdefault(w.circuit_id, now)
                        base_idx = next((idx for idx, x in enumerate(sections) if x + 1e-9 >= base), -1)
                        nxt = next((x for x in sections if x > now + 1e-9), None)
                        if (
                            nxt is None
                            or nxt > k_ads_csa_growth_max_mm2 + 1e-9
                            or sections.index(nxt) - base_idx > k_ads_csa_growth_max_rungs
                        ):
                            continue
                        ads_csa_floors[w.circuit_id] = nxt
                        grown_finals.add(w.circuit_id)
                        grew = True
                if not grew:
                    break
                res = solve_all()

            if not grown_finals:
                return res
            st_final = studies(res, with_genset=with_genset)
            hopeless = [id for id in grown_finals if ads_fails(st_final, id)]
            if not hopeless:
                return res
            for id in hopeless:
                restore_ads(id)
            return solve_all()

        utility_pass = grow_pass(result, with_genset=False)
        if (not tn_grow) or genset_fault_basis(project, utility_pass) is None:
            return utility_pass
        return grow_pass(utility_pass, with_genset=True)

    def withstand_solve() -> ElectricalSystemResult:
        out = grown_solve()
        if not apply_withstand:
            return out
        g_basis = genset_fault_basis(project, out)
        if g_basis is None:
            return out
        g_study = fault_study(out, project, profile, origin_fault_level=Current(g_basis.isc_a))
        for id in g_basis.backed:
            pr = out.panels.get(id)
            pf = g_study.panels.get(id)
            g_ka = pf.prospective_fault_ka if pf is not None else None
            u_ka = (
                pr.busbar.withstand.fault_ka
                if (pr is not None and pr.busbar.withstand is not None)
                else None
            )
            if g_ka is None or u_ka is None or g_ka <= u_ka + 1e-9:
                continue
            genset_withstand_a[id] = g_ka * 1000.0
        if not genset_withstand_a:
            return out
        return solve_all()

    fin = withstand_solve()
    if len(service_roots) > 1:
        _judge_multi_root_service_capacity(project, fin)
    if genset_ads_floor_kva is not None:
        return fin

    gen = project.sources.generator if project.sources is not None else None
    tn_fin = fin.earthing.system in (EarthingSystem.tnS, EarthingSystem.tnCs)
    if gen is None or gen.kva is not None or project.supply_kind == SupplyKind.generator or not tn_fin:
        return fin

    model_by_id: dict[str, ElectricalCircuit] = {c.id: c for p in panels for c in p.circuits}

    def auto_failing(r: ElectricalSystemResult) -> set[str]:
        utility = fault_study(r, project, profile, origin_fault_level=grow_origin_for(r))
        check = genset_ads_check(profile, project, r, utility)
        out_ids: set[str] = set()
        for cid in check.failed_ids:
            m = model_by_id.get(cid)
            if (
                m is not None
                and m.cable_override_mm2 is None
                and m.breaker_override_a is None
                and m.load_kind != LoadKind.spare
            ):
                out_ids.add(cid)
        return out_ids

    if not auto_failing(fin):
        return fin
    plant_va = genset_plant_va(project, fin)
    if plant_va is None:
        return fin
    if plant_va / 1000.0 > k_generator_kva[-1] + 1e-6:
        return fin
    for kva in k_generator_kva:
        if kva * 1000.0 <= plant_va + 1e-6:
            continue
        r = compute_system(
            profile,
            project,
            calibration_by_sheet=cal_map,
            building=building,
            origin_fault_level=origin_fault_level,
            busbar_clearing_time_s=busbar_clearing_time_s,
            diversity_library=diversity_library,
            prior_assignments=prior_map,
            phase_reassign_threshold_a=phase_reassign_threshold_a,
            genset_ads_floor_kva=kva,
        )
        if not auto_failing(r):
            return r
    return fin


def _judge_multi_root_service_capacity(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
) -> None:
    """Round 79 — JUDGE-ONLY multi-root service-capacity check."""
    from .advanced_study import origin_panel_ids_of, root_service_basis_va

    cap = project.supply_capacity_va.volt_amperes if project.supply_capacity_va is not None else None
    if cap is None or cap <= 0:
        return
    if project.supply_kind != SupplyKind.pln:
        return
    if declared_service_transformer(project) is not None:
        return
    if service_sections(project) > 1:
        return
    roots = sorted(origin_panel_ids_of(sys, project))
    if len(roots) < 2:
        return
    by_id = {p.id: p for p in project.panels}
    singles = {id for id in roots if by_id.get(id) is not None and by_id[id].system == ElectricalSystem.singlePhase}
    all_single = len(singles) == len(roots)
    single_phase_service = all_single and cap <= pln_daya_va_1ph[-1] + 1e-9
    if single_phase_service:
        voltage = sys.supply.voltage.volts
        if voltage <= 0:
            return
        total = 0.0
        for id in roots:
            total += root_service_basis_va(project, sys, id) / (
                math.sqrt(3.0) * k_three_phase_service_line_voltage_v
            )
        line_a = [total]
        members = [roots]
        limit_a = line_current_for_capacity_a(cap, ElectricalSystem.singlePhase, voltage)
    else:
        voltage = k_three_phase_service_line_voltage_v
        per_line_factor = math.sqrt(3.0) * voltage
        line_a = [0.0, 0.0, 0.0]
        members = [[], [], []]
        basis = {id: root_service_basis_va(project, sys, id) for id in roots}
        for id in roots:
            if id in singles:
                continue
            for i in range(3):
                line_a[i] += basis[id] / 3.0 / (per_line_factor / 3.0)
                members[i].append(id)
        ordered = sorted(singles, key=lambda id: (-basis[id], id))
        for id in ordered:
            k = 0
            for i in range(1, 3):
                if line_a[i] < line_a[k] - 1e-9:
                    k = i
            line_a[k] += basis[id] / per_line_factor
            members[k].append(id)
        limit_a = line_current_for_capacity_a(
            cap, ElectricalSystem.threePhase, k_three_phase_service_line_voltage_v
        )

    heavy = 0
    for i in range(1, len(line_a)):
        if line_a[i] > line_a[heavy] + 1e-9:
            heavy = i
    worst_a = line_a[heavy]
    if worst_a <= limit_a + 1e-6:
        return
    on_line = members[heavy]
    target: str | None = None
    best = -1.0
    for id in on_line:
        v = root_service_basis_va(project, sys, id)
        if v > best + 1e-9:
            best = v
            target = id
    if target is None:
        return
    names = [sys.panels[id].name if id in sys.panels else id for id in on_line]
    w = ElectricalWarning(
        code="service-capacity-below-demand",
        severity=WarningSeverity.warning,
        message=(
            f"{' + '.join(names)}: the service-entrance boards put "
            f"{_num(round_to(worst_a, 1))} A on the most loaded "
            f"{'single-phase line' if single_phase_service else 'phase'} of the "
            "service, above the declared connection capacity "
            f"{_num(cap / 1000)} kVA (~{_num(round_to(limit_a, 1))} A per "
            f"{'line' if single_phase_service else 'phase'}) — the utility limiter "
            "would trip under the diversified demand; raise the subscribed daya, "
            "move a single-phase board to a lighter phase or shed load."
        ),
        panel_id=target,
    )
    if target in sys.panels:
        sys.panels[target].warnings.append(w)
    sys.warnings.append(w)


export_camel_aliases(globals())
