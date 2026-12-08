"""Sprinkler remote-area hydraulic calc — K-factor + branch-friction layer (§P5 fire).

Ported verbatim from packages/mechx_engine/lib/sizing/fire_sprinkler_hydraulic.dart.
"""
from __future__ import annotations

import math
from typing import Iterator

from ..hydraulics import head_loss_hazen_williams, pressure_from_head
from ..units import Diameter, FlowRate, Head, Length, Pressure
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases
from .fire_sprinkler import SprinklerDesign

# ── Defaults (general fire-engineering practice — // VERIFY) ──────────────────

# Default nominal K-factor of a standard 15 mm pendent/upright spray head,
# in L/min/bar^0.5 (metric convention). // VERIFY
k_default_pendent_k_factor: float = 80.0
kDefaultPendentKFactor: float = k_default_pendent_k_factor

# Default minimum operating pressure required at the most-remote head, in bar. // VERIFY
k_default_min_head_pressure_bar: float = 0.5
kDefaultMinHeadPressureBar: float = k_default_min_head_pressure_bar

# Default Hazen–Williams roughness coefficient C for sprinkler branch piping
# (black steel, the usual wet-pipe branch material). // VERIFY
k_sprinkler_branch_hazen_c: float = 120.0
kSprinklerBranchHazenC: float = k_sprinkler_branch_hazen_c


# ── The discharge law ─────────────────────────────────────────────────────────


def _sqrt(x: float) -> float:
    return 0.0 if x <= 0.0 else math.sqrt(x)


@dual_kwargs
def head_pressure_for_flow(flow: FlowRate, k_factor: float) -> Pressure:
    """Inlet pressure a head must see to discharge flow through K: P = (Q / K)² [bar]."""
    assert k_factor > 0, "K-factor must be positive"
    q_lpm = flow.in_liters_per_minute
    p_bar = (q_lpm / k_factor) * (q_lpm / k_factor)
    return Pressure.bar(p_bar)


@dual_kwargs
def head_flow_for_pressure(pressure: Pressure, k_factor: float) -> FlowRate:
    """Discharge of a head of K-factor at inlet pressure: Q = K * sqrt(P)."""
    assert k_factor > 0, "K-factor must be positive"
    p_bar = pressure.in_bar
    q_lpm = k_factor * _sqrt(0.0 if p_bar < 0.0 else p_bar)
    return FlowRate.liters_per_minute(q_lpm)


# ── Result ────────────────────────────────────────────────────────────────────


@dual_dataclass
class SprinklerRemoteAreaResult:
    """Output of remote_area_hydraulics: worst-head pressure/flow picture + verdict."""

    design: SprinklerDesign
    k_factor: float
    remote_head_flow: FlowRate
    density_share_flow: FlowRate
    remote_head_pressure: Pressure
    min_operating_pressure: Pressure
    branch_line_friction_head: Head
    branch_base_pressure: Pressure
    remote_area_demand: FlowRate
    meets_minimum_pressure: bool
    governed_by_minimum_pressure: bool = False

    @property
    def verdict(self) -> str:
        if self.governed_by_minimum_pressure:
            return "Remote head OK - demand governed by head minimum pressure, not density"
        if self.meets_minimum_pressure:
            return "Remote head OK"
        return "Remote head under-pressure"


@dual_dataclass
class SprinklerPumpRatedPoint:
    """Named record ({FlowRate flow, Head head}) returned by sprinkler_pump_rated_point."""

    flow: FlowRate
    head: Head

    def __iter__(self) -> Iterator[FlowRate | Head]:
        yield self.flow
        yield self.head


# ── Public API ────────────────────────────────────────────────────────────────


@dual_kwargs
def remote_area_hydraulics(
    design: SprinklerDesign,
    k_factor: float = k_default_pendent_k_factor,
    min_operating_pressure: Pressure = Pressure(k_default_min_head_pressure_bar * 1e5),
    branch_length: Length = Length(20.0),
    branch_diameter: Diameter = Diameter(0.025),
    hazen_williams_c: float = k_sprinkler_branch_hazen_c,
) -> SprinklerRemoteAreaResult:
    """Run the remote-area hydraulic check for a sprinkler design."""
    assert k_factor > 0, "K-factor must be positive"

    density_share = design.flow_per_sprinkler

    # Pressure the remote head would need to discharge its density/area share alone: P = (Q/K)².
    density_share_pressure = head_pressure_for_flow(density_share, k_factor)

    # Minimum-pressure floor: re-derive AT the floor (Q = K * sqrt(P_min)) when below floor.
    governed_by_minimum = (
        density_share_pressure.pascals < min_operating_pressure.pascals
    )

    if governed_by_minimum:
        remote_flow = head_flow_for_pressure(min_operating_pressure, k_factor)
        head_pressure = min_operating_pressure
    else:
        remote_flow = density_share
        head_pressure = density_share_pressure

    # Branch-line friction at the head's own flow (Hazen–Williams primitive).
    branch_friction = head_loss_hazen_williams(
        flow=remote_flow,
        length=branch_length,
        diameter=branch_diameter,
        hazen_williams_c=hazen_williams_c,
    )

    # Pressure that must be present at the branch base (head P + friction head).
    branch_base = Pressure(
        head_pressure.pascals + pressure_from_head(branch_friction).pascals
    )

    # Design-area demand at the flow each head actually delivers.
    area_demand = FlowRate(
        remote_flow.cubic_meters_per_second * design.sprinkler_count
    )

    meets = head_pressure.pascals >= min_operating_pressure.pascals

    return SprinklerRemoteAreaResult(
        design=design,
        k_factor=k_factor,
        remote_head_flow=remote_flow,
        density_share_flow=density_share,
        remote_head_pressure=head_pressure,
        min_operating_pressure=min_operating_pressure,
        branch_line_friction_head=branch_friction,
        branch_base_pressure=branch_base,
        remote_area_demand=area_demand,
        meets_minimum_pressure=meets,
        governed_by_minimum_pressure=governed_by_minimum,
    )


@dual_kwargs
def sprinkler_pump_rated_point(
    remote: SprinklerRemoteAreaResult,
    static_lift_m: float,
    friction_allowance: Head = Head(15.0),
    index_path_friction: Head | None = None,
) -> SprinklerPumpRatedPoint:
    """Round 17 / Round 28 — the fire-pump RATED POINT of a sprinkler system."""
    rho_g = 1000.0 * 9.81
    lift = max(0.0, float(static_lift_m))
    head = (
        lift
        + remote.branch_base_pressure.pascals / rho_g
        + friction_allowance.meters
    )
    if index_path_friction is not None:
        head = max(
            head,
            lift
            + remote.remote_head_pressure.pascals / rho_g
            + index_path_friction.meters,
        )
    return SprinklerPumpRatedPoint(flow=remote.remote_area_demand, head=Head(head))


export_camel_aliases(globals())
