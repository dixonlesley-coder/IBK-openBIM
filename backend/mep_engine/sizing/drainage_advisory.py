"""Advisory checks for gravity-drainage branches — judge-only slope and trap-arm checks.

Ported verbatim from packages/mechx_engine/lib/sizing/drainage_advisory.dart.
Evaluates laid self-cleansing slope floors and trap-arm developed lengths without
resizing any edges.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal, ROUND_HALF_UP
import math

from ..network.network import EdgeKind, NetEdge, Network, ServiceType
from ._types import (
    DartStrEnum,
    EdgeSizing,
    dual_dataclass,
    dual_kwargs,
    export_camel_aliases,
)
from .drainage_sizing import DrainageSizingResult


def _dart_round(x: float) -> int:
    if x >= 0.0:
        i = math.floor(x)
        return i + 1 if (x - i) >= 0.5 else i
    i = math.ceil(x)
    return i - 1 if (i - x) >= 0.5 else i


def _to_fixed(val: float, digits: int) -> str:
    if val == 0.0:
        val = 0.0
    q = Decimal(10) ** -digits
    return str(Decimal(str(val)).quantize(q, rounding=ROUND_HALF_UP))


# Minimum self-cleansing slope (m/m) for largest mains (>= DN200). // VERIFY.
k_min_self_cleansing_slope: float = 0.005

# Round 9 — minimum laid slope for a branch <= DN65 (2%). // VERIFY.
k_min_slope_small_branch: float = 0.02

# Minimum laid slope for a DN75–DN150 drain (1%). // VERIFY.
k_min_slope_medium_drain: float = 0.01


@dual_kwargs
def min_self_cleansing_slope_for(diameter_mm: float | None = None) -> float:
    """Minimum laid self-cleansing slope (m/m) for a drain of diameter_mm."""
    if diameter_mm is None:
        return k_min_self_cleansing_slope
    if diameter_mm <= 65.0 + 1e-9:
        return k_min_slope_small_branch
    if diameter_mm < 200.0 - 1e-9:
        return k_min_slope_medium_drain
    return k_min_self_cleansing_slope


@dual_kwargs
def effective_drainage_slope(
    project_slope: float,
    diameter_mm: float | None = None,
) -> float:
    """Round 33 — laid fall of a sanitary drainage run (>= self-cleansing floor)."""
    floor = min_self_cleansing_slope_for(diameter_mm)
    if not math.isfinite(project_slope) or project_slope <= 0.0:
        return project_slope
    return project_slope if project_slope > floor else floor


@dual_kwargs
def laid_gravity_slope(
    edge: NetEdge,
    project_slope: float,
    diameter_mm: float | None = None,
) -> float:
    """Round 33 — laid fall of a gravity edge of diameter_mm."""
    return (
        effective_drainage_slope(project_slope, diameter_mm)
        if edge.service == ServiceType.drainage and edge.kind == EdgeKind.run
        else project_slope
    )


class DrainageAdvisoryKind(DartStrEnum):
    """Which advisory rule a DrainageAdvisory reports."""

    minSlope = "minSlope"
    developedLength = "developedLength"
    laidSteeperThanProject = "laidSteeperThanProject"


@dual_dataclass
class DrainageAdvisory:
    """One advisory raised against a single drainage edge."""

    edge_id: str
    kind: DrainageAdvisoryKind
    message: str


@dual_kwargs
def laid_steeper_advisory(
    edge: NetEdge,
    project_slope: float,
    diameter_mm: float | None = None,
) -> DrainageAdvisory | None:
    """Round 33 r2 — advisory when project_slope is flatter than the run's floor."""
    if edge.service != ServiceType.drainage or edge.kind != EdgeKind.run:
        return None
    if not math.isfinite(project_slope) or project_slope <= 0.0:
        return None
    laid = laid_gravity_slope(edge, project_slope, diameter_mm)
    if laid <= project_slope + 1e-12:
        return None
    dn = "" if diameter_mm is None else f"DN{_dart_round(diameter_mm)} "
    return DrainageAdvisory(
        edge_id=edge.id,
        kind=DrainageAdvisoryKind.laidSteeperThanProject,
        message=(
            f"Project drainage fall 1:{_dart_round(1.0 / project_slope)} is below "
            f"the {dn}self-cleansing minimum, so this run is laid (and printed) "
            f"at 1:{_dart_round(1.0 / laid)} instead. (// VERIFY vs SNI 8153)"
        ),
    )


# Round 9 — IPC Table 909.1 maximum trap-arm developed length (max DN mm, max length m).
k_trap_arm_limits: tuple[tuple[float, float], ...] = (
    (32.0, 1.5),
    (40.0, 1.8),
    (50.0, 2.4),
    (75.0, 3.7),
    (100.0, 4.9),
)


@dual_kwargs
def max_trap_arm_length_m(diameter_mm: float) -> float:
    """Maximum trap-arm developed length (m) for diameter_mm."""
    for dn, length_m in k_trap_arm_limits:
        if diameter_mm <= dn + 1e-9:
            return length_m
    return k_trap_arm_limits[-1][1]


@dual_kwargs
def drainage_advisories(
    edge_id: str,
    slope: float,
    developed_length_m: float | None = None,
    diameter_mm: float | None = None,
    sizing: DrainageSizingResult | None = None,  # noqa: ARG001
) -> list[DrainageAdvisory]:
    """Run the advisory checks for one drainage edge_id."""
    out: list[DrainageAdvisory] = []

    min_slope = min_self_cleansing_slope_for(diameter_mm)
    if slope > 0.0 and slope < min_slope - 1e-12:
        pct_min = _to_fixed(min_slope * 100.0, 1)
        pct_slope = _to_fixed(slope * 100.0, 2)
        dn = "" if diameter_mm is None else f"DN{_dart_round(diameter_mm)} "
        out.append(
            DrainageAdvisory(
                edge_id=edge_id,
                kind=DrainageAdvisoryKind.minSlope,
                message=(
                    f"{dn}drainage branch laid at {pct_slope}% "
                    f"(1:{_dart_round(1.0 / slope)}) is below the ~{pct_min}% "
                    f"(1:{_dart_round(1.0 / min_slope)}) self-cleansing minimum for its size — "
                    "risk of solids settling. Steepen the gradient. (// VERIFY vs SNI 8153)"
                ),
            )
        )

    if developed_length_m is not None and diameter_mm is not None:
        limit = max_trap_arm_length_m(diameter_mm)
        if developed_length_m > limit + 1e-9:
            out.append(
                DrainageAdvisory(
                    edge_id=edge_id,
                    kind=DrainageAdvisoryKind.developedLength,
                    message=(
                        f"DN{_dart_round(diameter_mm)} trap arm developed length "
                        f"{_to_fixed(developed_length_m, 1)} m (fixture to first vent) "
                        f"exceeds the ~{_to_fixed(limit, 1)} m limit for its size — "
                        "risk of trap self-siphonage. Add a vent closer to the fixture. "
                        "(// VERIFY vs SNI 8153)"
                    ),
                )
            )

    return out


@dual_dataclass
class TrapArmRun:
    """One fixture's trap arm: first drainage edge and developed length to first vent."""

    fixture_node_id: str
    first_edge_id: str
    developed_length_m: float


@dual_kwargs
def trap_arm_runs(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    length_of: Callable[[NetEdge], float],
) -> list[TrapArmRun]:
    """Round 9 / 25 — walk every horizontal drainage terminal downstream until first vented point."""
    drain_edges = [e for e in net.edges if e.service == ServiceType.drainage]
    by_node: dict[str, list[NetEdge]] = {}
    for e in drain_edges:
        by_node.setdefault(e.from_id, []).append(e)
        by_node.setdefault(e.to_id, []).append(e)

    vent_nodes: set[str] = set()
    for e in net.edges:
        if e.service == ServiceType.vent:
            vent_nodes.add(e.from_id)
            vent_nodes.add(e.to_id)

    def vented(n: str) -> bool:
        return n in vent_nodes or any(
            e.kind == EdgeKind.riser for e in by_node.get(n, ())
        )

    def out_of(n: str) -> NetEdge | None:
        for e in by_node.get(n, ()):
            s = sizing.get(e.id)
            if s is not None and s.flow_from_id == n:
                return e
        return None

    out: list[TrapArmRun] = []
    for node_id, incident in by_node.items():
        if len(incident) != 1:
            continue
        first = incident[0]
        first_sizing = sizing.get(first.id)
        if first_sizing is None or first_sizing.flow_from_id != node_id:
            continue
        if first.kind == EdgeKind.riser:
            continue
        if node_id in vent_nodes:
            out.append(
                TrapArmRun(
                    fixture_node_id=node_id,
                    first_edge_id=first.id,
                    developed_length_m=0.0,
                )
            )
            continue

        total = 0.0
        edge = first
        at = node_id
        seen: set[str] = set()
        while edge.id not in seen:
            seen.add(edge.id)
            total += length_of(edge)
            at = edge.to_id if edge.from_id == at else edge.from_id
            if vented(at):
                break
            nxt = out_of(at)
            if nxt is None or nxt.kind == EdgeKind.riser:
                break
            edge = nxt
        out.append(
            TrapArmRun(
                fixture_node_id=node_id,
                first_edge_id=first.id,
                developed_length_m=total,
            )
        )
    return out


export_camel_aliases(globals())
