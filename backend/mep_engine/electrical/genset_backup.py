"""Genset backup demand (Round 13, elec-props-2-genset-ignores-essential-demand).

Pure, compute-free: reads the solved ElectricalSystemResult and the
project's essential designation only, so the drawing / schedule layers can
size the genset on the SAME basis as the power one-line.

Ported verbatim from packages/mechx_engine/lib/electrical/genset_backup.dart.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
import math
import re

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..units import ApparentPower, Power, Voltage
from .load_kind import LoadKind
from .model import ElectricalPanel, ElectricalProject, ElectricalSystem, SupplyKind
from .panel_results import (
    ElectricalCircuitResult,
    ElectricalPanelResult,
    ElectricalSystemResult,
    ElectricalWarning,
    PhaseAssignment,
    WarningSeverity,
    capacity_for_line_current_va,
    line_current_for_capacity_a,
)
from .sizing import _dart_fixed, round_to
from .sources import GeneratorMode, generator_duty_factor, k_generator_pf
from .ups import k_ups_input_factor


def _ups_in(panel: ElectricalPanel | None) -> float:
    """Factor from a board's OWN (output) demand to what the genset supplies for it."""
    return k_ups_input_factor if (panel is not None and panel.ups_backed) else 1.0


@dual_kwargs
def ups_input_current_a(
    panel: ElectricalPanel | None,
    r: ElectricalPanelResult,
    *,
    round: bool = True,
) -> float | None:
    """Balanced UPS INPUT line current of a UPS-backed board (A), or None if not UPS-backed."""
    if panel is None or not panel.ups_backed:
        return None
    v = panel.voltage.volts
    if v <= 0.0:
        return None
    va = r.demand_va_or_estimate() * k_ups_input_factor
    three = panel.system == ElectricalSystem.threePhase
    a = va / (math.sqrt(3.0) * v) if three else va / v
    return round_to(a, 1) if round else a


# The name words that mark a board ESSENTIAL (on the genset-backed bus) in either UI language.
k_essential_name_words: tuple[str, ...] = (
    "EMERGENCY",
    "ESSENTIAL",
    "DARURAT",
    "ESENSIAL",
    "EMERGENSI",
)

# NON / TIDAK / BUKAN (optionally joined by a space, '-' or '_') before an essential word.
_negated_essential_word = re.compile(
    r"(?<![A-Z0-9])(NON|TIDAK|BUKAN)[\s_\-]*("
    + "|".join(k_essential_name_words)
    + r")"
)


def is_essential_by_name(name: str) -> bool:
    """True when name marks a board essential (k_essential_name_words, case-insensitive)."""
    n = _negated_essential_word.sub(" ", name.upper())
    for w in k_essential_name_words:
        if w in n:
            return True
    return False


def genset_backed_panel_ids(project: ElectricalProject) -> set[str]:
    """The ESSENTIAL (genset-backed) panel ids, propagating down the emergency sub-tree."""
    children: dict[str, list[str]] = {}
    for p in project.panels:
        for c in p.circuits:
            fed = c.feeds_panel_id
            if fed is not None and len(fed) > 0:
                children.setdefault(p.id, []).append(fed)

    def own(p: ElectricalPanel) -> bool:
        return p.essential or is_essential_by_name(p.name)

    out: set[str] = set()
    stack: list[str] = [p.id for p in project.panels if own(p)]
    while stack:
        pid = stack.pop()
        if pid in out:
            continue  # also guards a (sanitized-away) cycle
        out.add(pid)
        stack.extend(children.get(pid, ()))
    return out


def effective_generator_backup_fraction(project: ElectricalProject) -> float:
    """The backup fraction the genset is SIZED on."""
    gen = project.sources.generator if project.sources is not None else None
    if gen is None:
        return 1.0
    if project.supply_kind == SupplyKind.generator:
        return 1.0
    typed = gen.backup_fraction_typed
    if typed is not None:
        return typed
    return 0.0 if genset_backed_panel_ids(project) else 1.0


def essential_demand_va(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> float:
    """The diversified apparent-power demand (VA) of the ESSENTIAL sub-tree(s)."""
    backed = genset_backed_panel_ids(project)
    if not backed:
        return 0.0
    parent_of: dict[str, str] = {}
    for p in project.panels:
        for c in p.circuits:
            fed = c.feeds_panel_id
            if fed is not None and len(fed) > 0:
                parent_of[fed] = p.id
    model_by_id = {p.id: p for p in project.panels}
    va = 0.0
    for pid in backed:
        parent = parent_of.get(pid)
        if parent is not None and parent in backed:
            continue
        pr = sys.panels.get(pid)
        if pr is None:
            continue
        va += _board_demand_va(sys, pr) * _ups_in(model_by_id.get(pid))
    return va


def _board_demand_va(sys: ElectricalSystemResult, pr: ElectricalPanelResult) -> float:
    """A board's own diversified demand VA (max(VA, W)), building-average VA/W as fallback."""
    supply_w = sys.supply.demand_w
    va_per_w = sys.supply.demand_va.volt_amperes / supply_w if supply_w > 0.0 else 1.0
    if pr.demand_va > 0.0:
        return pr.demand_va if pr.demand_va > pr.demand_w else pr.demand_w
    return pr.demand_w * va_per_w


def genset_backup_demand_va(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> ApparentPower:
    """The demand the genset must BACK (VA)."""
    gen = project.sources.generator if project.sources is not None else None
    demand = sys.supply.demand_va.volt_amperes
    if gen is None:
        return ApparentPower(demand)
    fraction_va = _fraction_va_floored(
        project, sys, effective_generator_backup_fraction(project)
    )
    essential_va = _essential_va_floored(project, sys)
    balanced = essential_va if essential_va > fraction_va else fraction_va
    phase = genset_phase_demand_va(project, sys)
    return ApparentPower(
        phase if _phase_basis_governs(project, sys, phase, balanced) else balanced
    )


def _essential_va_floored(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> float:
    va = essential_demand_va(project, sys)
    topmost = _topmost_backed_panel_ids(project)
    if not topmost:
        return va
    floored = _machine_floored_va(project, sys, topmost)
    return floored if floored > va else va


def _fraction_va_floored(
    project: ElectricalProject, sys: ElectricalSystemResult, fraction: float
) -> float:
    va = sys.supply.demand_va.volt_amperes * fraction
    if fraction < 1.0 - 1e-9:
        return va
    floored = _machine_floored_va(project, sys, _root_panel_ids(project))
    return floored if floored > va else va


def _machine_floored_va(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    panel_ids: Iterable[str],
) -> float:
    model_by_id = {p.id: p for p in project.panels}
    va = 0.0
    for pid in panel_ids:
        r = sys.panels.get(pid)
        m = model_by_id.get(pid)
        if r is None or m is None:
            continue
        board = _board_demand_va(sys, r) * _ups_in(m)
        machine = 0.0 if m.ups_backed else _largest_machine_va(project, sys, pid)
        va += machine if machine > board else board
    return va


def _largest_machine_va(
    project: ElectricalProject, sys: ElectricalSystemResult, root_id: str
) -> float:
    model_by_id = {p.id: p for p in project.panels}
    best = 0.0
    for pr, w in _final_ways_below(project, sys, {root_id}):
        three_board = pr.system == ElectricalSystem.threePhase
        m = model_by_id.get(pr.panel_id)
        v = m.voltage.volts if m is not None else (400.0 if three_board else 230.0)
        x = (
            capacity_for_line_current_va(
                w.run_current_a.amperes, ElectricalSystem.threePhase, v
            )
            if w.three_phase
            else w.run_current_a.amperes * (v / math.sqrt(3.0) if three_board else v)
        )
        if x > best:
            best = x
    return best


def _final_ways_below(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    panel_ids: set[str],
) -> Iterator[tuple[ElectricalPanelResult, ElectricalCircuitResult]]:
    """Every final (load) way on panel_ids and every board they feed."""
    children: dict[str, list[str]] = {}
    for p in project.panels:
        for c in p.circuits:
            fed = c.feeds_panel_id
            if fed is not None and len(fed) > 0:
                children.setdefault(p.id, []).append(fed)
    seen: set[str] = set()
    stack = list(panel_ids)
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        stack.extend(children.get(pid, ()))
        pr = sys.panels.get(pid)
        if pr is None:
            continue
        for w in pr.circuits:
            if w.load_kind in (LoadKind.feeder, LoadKind.capacitor, LoadKind.spare):
                continue
            yield (pr, w)


def _largest_machine_w(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    panel_ids: set[str],
) -> float:
    """Largest UNDIVERSIFIED input W of any one final way on panel_ids and boards they feed."""
    best = 0.0
    for _, w in _final_ways_below(project, sys, panel_ids):
        x = w.connected_w_or_load
        if x > best:
            best = x
    return best


def _essential_w_floored(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> float:
    w = essential_demand_w(project, sys)
    topmost = _topmost_backed_panel_ids(project)
    if not topmost:
        return w
    machine = _largest_machine_w(project, sys, topmost)
    return machine if machine > w else w


def _fraction_w_floored(
    project: ElectricalProject, sys: ElectricalSystemResult, fraction: float
) -> float:
    w = sys.supply.demand_w * fraction
    if fraction < 1.0 - 1e-9:
        return w
    machine = _largest_machine_w(project, sys, _root_panel_ids(project))
    return machine if machine > w else w


def _phase_basis_governs(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    phase_va: float,
    balanced_va: float,
) -> bool:
    boards = max(
        1,
        max(
            len(_root_panel_ids(project)),
            len(_topmost_backed_panel_ids(project)),
        ),
    )
    alt = _alternator_basis(project, sys)
    quantum_va = capacity_for_line_current_va(
        0.05 * boards,
        ElectricalSystem.threePhase if alt.three_phase else ElectricalSystem.singlePhase,
        alt.volts,
    )
    return phase_va > balanced_va + quantum_va


@dual_kwargs
def worst_phase_demand_va(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    panel_ids: Iterable[str],
    *,
    round_current: bool = False,
    as_system: ElectricalSystem | None = None,
    as_volts: float | None = None,
    with_largest_machine: bool = False,
    ups_input: bool = False,
    ups_input_current: bool = False,
) -> float:
    """The per-phase VA a set of boards needs."""
    model_by_id = {p.id: p for p in project.panels}
    va = 0.0
    for pid in panel_ids:
        r = sys.panels.get(pid)
        m = model_by_id.get(pid)
        if r is None or m is None:
            continue
        if ups_input and m.ups_backed:
            va += _board_demand_va(sys, r) * k_ups_input_factor
            continue
        ups = ups_input_current and m.ups_backed
        if ups:
            u_a = ups_input_current_a(m, r, round=round_current)
            a = u_a if u_a is not None else 0.0
        elif round_current:
            a = round_to(r.diversified_demand_current.amperes, 1)
        else:
            a = r.diversified_demand_current.amperes
        machine_a = r.largest_downstream_run_a * (k_ups_input_factor if ups else 1.0)
        if with_largest_machine and machine_a > a:
            a = machine_a
        va += capacity_for_line_current_va(
            a,
            as_system if as_system is not None else m.system,
            as_volts if as_volts is not None else m.voltage.volts,
        )
    return va


def _root_panel_ids(project: ElectricalProject) -> set[str]:
    """The root (utility-fed) board ids: no feeder way points at them."""
    fed = {
        c.feeds_panel_id
        for p in project.panels
        for c in p.circuits
        if c.feeds_panel_id is not None and len(c.feeds_panel_id) > 0
    }
    return {
        p.id
        for p in project.panels
        if p.id not in fed and p.fed_by_circuit_id is None
    }


def _topmost_backed_panel_ids(project: ElectricalProject) -> set[str]:
    """The topmost genset-backed board ids."""
    backed = genset_backed_panel_ids(project)
    if not backed:
        return set()
    parent_of: dict[str, str] = {}
    for p in project.panels:
        for c in p.circuits:
            fed = c.feeds_panel_id
            if fed is not None and len(fed) > 0:
                parent_of[fed] = p.id
    return {
        pid
        for pid in backed
        if not (parent_of.get(pid) is not None and parent_of[pid] in backed)
    }


def genset_phase_demand_va(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> float:
    """The per-phase VA the genset must be rated for."""
    gen = project.sources.generator if project.sources is not None else None
    if gen is None:
        return 0.0
    alt = _alternator_basis(project, sys)
    eff_frac = effective_generator_backup_fraction(project)
    full = eff_frac >= 1.0 - 1e-9
    if not alt.three_phase:
        fraction = (
            worst_phase_demand_va(
                project,
                sys,
                _root_panel_ids(project),
                ups_input=True,
                with_largest_machine=full,
            )
            * eff_frac
        )
        essential = worst_phase_demand_va(
            project,
            sys,
            _topmost_backed_panel_ids(project),
            ups_input=True,
            with_largest_machine=True,
        )
        return essential if essential > fraction else fraction
    fraction = (
        alternator_line_demand_va(
            project,
            sys,
            _root_panel_ids(project),
            with_largest_machine=full,
            line_volts=alt.volts,
        )
        * eff_frac
    )
    essential = alternator_line_demand_va(
        project,
        sys,
        _topmost_backed_panel_ids(project),
        with_largest_machine=True,
        line_volts=alt.volts,
    )
    return essential if essential > fraction else fraction


# Line-to-line voltage of a 3ph alternator on a service whose GOVERNING root is 1ph.
_k_alternator_line_voltage_v: float = 400.0


@dual_dataclass
class AlternatorBasis:
    """Named record ({bool threePhase, double volts})."""
    three_phase: bool
    volts: float

    def __iter__(self) -> Iterator[bool | float]:
        yield self.three_phase
        yield self.volts


@dual_dataclass
class ServiceSystemSpec:
    """Named record ({ElectricalSystem system, Voltage voltage})."""
    system: ElectricalSystem
    voltage: Voltage

    def __iter__(self) -> Iterator[ElectricalSystem | Voltage]:
        yield self.system
        yield self.voltage


def _alternator_basis(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> AlternatorBasis:
    return alternator_basis(project, sys)


def alternator_basis(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> AlternatorBasis:
    """Alternator sizing and fault basis decided on the boards it feeds."""
    if sys.supply.system == ElectricalSystem.threePhase:
        return AlternatorBasis(three_phase=True, volts=sys.supply.voltage.volts)
    by_id = {p.id: p for p in project.panels}
    ids = _root_panel_ids(project) | _topmost_backed_panel_ids(project)
    any3 = any(
        by_id.get(pid) is not None and by_id[pid].system == ElectricalSystem.threePhase
        for pid in ids
    )
    if any3:
        return AlternatorBasis(three_phase=True, volts=_k_alternator_line_voltage_v)
    return AlternatorBasis(three_phase=False, volts=sys.supply.voltage.volts)


def service_system_of(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> ServiceSystemSpec:
    """The ONE printed SERVICE system / voltage."""
    if sys.supply.system == ElectricalSystem.threePhase:
        return ServiceSystemSpec(
            system=ElectricalSystem.threePhase, voltage=sys.supply.voltage
        )
    by_id = {p.id: p for p in project.panels}
    any3 = any(
        by_id.get(pid) is not None and by_id[pid].system == ElectricalSystem.threePhase
        for pid in _root_panel_ids(project)
    )
    if any3:
        return ServiceSystemSpec(
            system=ElectricalSystem.threePhase,
            voltage=Voltage(_k_alternator_line_voltage_v),
        )
    return ServiceSystemSpec(system=sys.supply.system, voltage=sys.supply.voltage)


@dual_kwargs
def alternator_line_demand_va(
    project: ElectricalProject,
    sys: ElectricalSystemResult,
    panel_ids: Iterable[str],
    *,
    with_largest_machine: bool = False,
    line_volts: float | None = None,
) -> float:
    """Per-phase VA a 3ph alternator needs to carry panel_ids, accumulated per alternator LINE."""
    volts = line_volts if line_volts is not None else sys.supply.voltage.volts
    model_by_id = {p.id: p for p in project.panels}
    feed_of: dict[str, tuple[str, str]] = {}
    for p in project.panels:
        for c in p.circuits:
            fed = c.feeds_panel_id
            if fed is not None and len(fed) > 0:
                feed_of[fed] = (p.id, c.id)

    l1 = 0.0
    l2 = 0.0
    l3 = 0.0
    unresolved: dict[str, float] = {}

    for pid in panel_ids:
        r = sys.panels.get(pid)
        m = model_by_id.get(pid)
        if r is None or m is None:
            continue
        if m.ups_backed and m.system == ElectricalSystem.threePhase:
            a = line_current_for_capacity_a(
                _board_demand_va(sys, r) * k_ups_input_factor,
                ElectricalSystem.threePhase,
                volts,
            )
            l1 += a
            l2 += a
            l3 += a
            continue
        if m.system == ElectricalSystem.threePhase:
            b = r.phase_balance
            d = r.diversity_factor
            largest_a = r.largest_downstream_run_a
            v = (
                (
                    r.largest_downstream_run_lines_a
                    if r.largest_downstream_run_lines_a is not None
                    else [largest_a, largest_a, largest_a]
                )
                if with_largest_machine
                else (0.0, 0.0, 0.0)
            )
            l1 += max(b.l1 * d, v[0])
            l2 += max(b.l2 * d, v[1])
            l3 += max(b.l3 * d, v[2])
            continue

        a = r.diversified_demand_current.amperes * _ups_in(m)
        if with_largest_machine and r.largest_downstream_run_a > a:
            a = r.largest_downstream_run_a

        top = pid
        line: PhaseAssignment | None = None
        seen: set[str] = {pid}
        while True:
            feed = feed_of.get(top)
            parent = sys.panels.get(feed[0]) if feed is not None else None
            if feed is None or parent is None:
                break
            if parent.system == ElectricalSystem.threePhase:
                for cr in parent.circuits:
                    if cr.circuit_id == feed[1]:
                        line = cr.phase
                        break
                break
            if feed[0] in seen:
                break  # cycle guard
            seen.add(feed[0])
            top = feed[0]

        if line == PhaseAssignment.l1:
            l1 += a
        elif line == PhaseAssignment.l2:
            l2 += a
        elif line == PhaseAssignment.l3:
            l3 += a
        else:
            unresolved[top] = unresolved.get(top, 0.0) + a

    unresolved_va = 0.0
    if len(unresolved) >= 2:
        order = sorted(unresolved.items(), key=lambda kv: (-kv[1], kv[0]))
        for _, val in order:
            if l1 <= l2 + 1e-9 and l1 <= l3 + 1e-9:
                l1 += val
            elif l2 <= l3 + 1e-9:
                l2 += val
            else:
                l3 += val
    else:
        for a in unresolved.values():
            unresolved_va += capacity_for_line_current_va(
                a, ElectricalSystem.threePhase, volts
            )

    worst = l1 if l1 > l2 else l2
    if l3 > worst:
        worst = l3
    return (
        capacity_for_line_current_va(worst, ElectricalSystem.threePhase, volts)
        + unresolved_va
    )


def genset_backup_warnings(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> list[ElectricalWarning]:
    """JUDGE-ONLY warnings for primary standby rating and forced genset nameplate limits."""
    gen = project.sources.generator if project.sources is not None else None
    if gen is None:
        return []
    out: list[ElectricalWarning] = []
    note = _primary_standby_mode_note(project, gen.mode)
    if note is not None:
        out.extend(note)
    out.extend(_forced_genset_warnings(project, sys))
    return out


def _primary_standby_mode_note(
    project: ElectricalProject, mode: GeneratorMode
) -> list[ElectricalWarning] | None:
    if project.supply_kind == SupplyKind.generator and generator_duty_factor(mode) <= 1.0:
        return [
            ElectricalWarning(
                code="primary-genset-typed-standby",
                severity=WarningSeverity.info,
                message=(
                    "Genset: the on-site genset is the PRIMARY supply "
                    "(runs continuously) but is rated as a standby set — set "
                    "its mode to Prime so it is sized with the prime-duty "
                    "headroom (1.25 x)."
                ),
            )
        ]
    return None


def _forced_genset_warnings(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> list[ElectricalWarning]:
    gen = project.sources.generator if project.sources is not None else None
    forced = gen.total_kva if gen is not None else None
    if gen is None or forced is None:
        return []
    essential_va = _essential_va_floored(project, sys)
    essential_w = _essential_w_floored(project, sys)
    delivered_w = forced.volt_amperes * k_generator_pf
    phase_va = genset_phase_demand_va(project, sys)
    eff_frac = effective_generator_backup_fraction(project)
    fraction_va = _fraction_va_floored(project, sys, eff_frac)
    fraction_w = _fraction_w_floored(project, sys, eff_frac)
    duty = generator_duty_factor(gen.mode)
    prime = duty > 1.0
    balanced_va = (essential_va if essential_va > fraction_va else fraction_va) * duty
    basis_w = (essential_w if essential_w > fraction_w else fraction_w) * duty
    phase_need_va = phase_va * duty
    prime_note = (
        f" (prime duty needs {_dart_fixed((duty - 1.0) * 100.0, 0)} % headroom)"
        if prime
        else ""
    )
    va_by_essential = essential_va >= fraction_va
    w_by_essential = essential_w >= fraction_w

    def kva(va: float) -> str:
        return _dart_fixed(va / 1000.0, 1)

    def whose(by_essential: bool) -> str:
        if by_essential:
            return "the essential (genset-backed) boards"
        return (
            "the building load it backs (backup fraction "
            f"{_dart_fixed(eff_frac * 100.0, 0)} %)"
        )

    out: list[ElectricalWarning] = []
    if balanced_va > 0.0 and forced.volt_amperes + 1e-6 < balanced_va:
        out.append(
            ElectricalWarning(
                code="genset-below-essential-demand",
                severity=WarningSeverity.warning,
                message=(
                    f"Genset: the forced {kva(forced.volt_amperes)} kVA nameplate is "
                    f"below the {kva(balanced_va)} kVA{prime_note} demand of "
                    f"{whose(va_by_essential)} it must carry — raise the genset rating "
                    f"or shed {'essential ' if va_by_essential else ''}load."
                ),
            )
        )
    if basis_w > 0.0 and delivered_w + 1e-6 < basis_w:
        out.append(
            ElectricalWarning(
                code="genset-below-essential-power",
                severity=WarningSeverity.warning,
                message=(
                    f"Genset: the forced {kva(forced.volt_amperes)} kVA nameplate "
                    f"delivers {kva(delivered_w)} kW (at the rated pf "
                    f"{_dart_fixed(k_generator_pf, 1)}), below the {kva(basis_w)} "
                    f"kW{prime_note} real-power demand of {whose(w_by_essential)} — the engine is "
                    "overloaded; raise the genset rating or shed "
                    f"{'essential ' if w_by_essential else ''}load."
                ),
            )
        )
    if (
        phase_va > 0.0
        and forced.volt_amperes + 1e-6 < phase_need_va
        and _phase_basis_governs(project, sys, phase_need_va, balanced_va)
    ):
        alt = _alternator_basis(project, sys)
        alt_i = line_current_for_capacity_a(
            forced.volt_amperes,
            ElectricalSystem.threePhase if alt.three_phase else ElectricalSystem.singlePhase,
            alt.volts,
        )
        out.append(
            ElectricalWarning(
                code="genset-phase-overload",
                severity=WarningSeverity.warning,
                message=(
                    f"Genset: the forced {kva(forced.volt_amperes)} kVA nameplate "
                    f"is rated {_dart_fixed(alt_i, 1)} A "
                    "per phase, below the heaviest line of the boards it backs "
                    f"(needs {kva(phase_need_va)} kVA{prime_note} of per-phase rating) — the alternator "
                    "overloads on that phase; raise the genset rating or rebalance the "
                    "single-phase load."
                ),
            )
        )
    return out


def genset_backup_demand_w(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> Power:
    """The REAL power (W) the genset must back, on the same basis as genset_backup_demand_va."""
    gen = project.sources.generator if project.sources is not None else None
    demand_w = sys.supply.demand_w
    if gen is None:
        return Power(demand_w)
    eff_frac = effective_generator_backup_fraction(project)
    fraction_w = _fraction_w_floored(project, sys, eff_frac)
    essential_w = _essential_w_floored(project, sys)
    return Power(essential_w if essential_w > fraction_w else fraction_w)


def essential_demand_w(
    project: ElectricalProject, sys: ElectricalSystemResult
) -> float:
    """The diversified REAL-power demand (W) of the ESSENTIAL sub-tree(s)."""
    backed = genset_backed_panel_ids(project)
    if not backed:
        return 0.0
    parent_of: dict[str, str] = {}
    for p in project.panels:
        for c in p.circuits:
            fed = c.feeds_panel_id
            if fed is not None and len(fed) > 0:
                parent_of[fed] = p.id
    model_by_id = {p.id: p for p in project.panels}
    essential_w = 0.0
    for pid in backed:
        parent = parent_of.get(pid)
        if parent is not None and parent in backed:
            continue
        pr = sys.panels.get(pid)
        essential_w += (pr.demand_w if pr is not None else 0.0) * _ups_in(
            model_by_id.get(pid)
        )
    return essential_w


export_camel_aliases(globals())
