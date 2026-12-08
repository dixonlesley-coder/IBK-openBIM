"""Round 76 — pressure at every building HOSE OUTLET of a pumped standpipe,
judged against the NFPA 14 hose-connection limits (JUDGE-ONLY).

Ported verbatim from packages/mechx_engine/lib/sizing/standpipe_outlet_pressure.dart.
"""
from __future__ import annotations

from collections.abc import Mapping
from functools import cmp_to_key

from ..geometry.building import BuildingLevels
from ..hydraulics import DEFAULT_WATER_DENSITY, STANDARD_GRAVITY
from ..network.network import (
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    kHoseOutletHeightM,
    natural_id_compare,
)
from ._types import EdgeSizing, dual_dataclass, dual_kwargs, export_camel_aliases
from .fire_index_friction import FireSystem

# NFPA 14 7.2.3.2 — 175 psi static at a hose connection (1207 kPa). // VERIFY notAnSniClause.
k_standpipe_outlet_max_static_kpa: float = 1207.0
kStandpipeOutletMaxStaticKpa: float = k_standpipe_outlet_max_static_kpa

# NFPA 14 7.2.3.1 — 100 psi residual at a 1.5 in hose station (690 kPa). // VERIFY notAnSniClause.
k_hose_station_max_residual_kpa: float = 690.0
kHoseStationMaxResidualKpa: float = k_hose_station_max_residual_kpa

# Backlog A-3 — residual a pressure-regulating hose valve is SET to (690 kPa). // VERIFY notAnSniClause.
k_standpipe_prv_set_residual_kpa: float = 690.0
kStandpipePrvSetResidualKpa: float = k_standpipe_prv_set_residual_kpa


@dual_dataclass
class StandpipeOutletPressure:
    """The judged pressure at one hose outlet."""

    outlet_id: str
    floor_index: int
    hose_station: bool
    static_kpa: float
    residual_kpa: float | None
    regulated: bool

    @property
    def over_static(self) -> bool:
        return (
            not self.regulated
            and self.static_kpa > k_standpipe_outlet_max_static_kpa + 1e-9
        )

    @property
    def over_residual(self) -> bool:
        return (
            not self.regulated
            and self.hose_station
            and self.residual_kpa is not None
            and self.residual_kpa > k_hose_station_max_residual_kpa + 1e-9
        )

    @property
    def over(self) -> bool:
        return self.over_static or self.over_residual

    @property
    def prv_hose_valve(self) -> bool:
        """Backlog A-3 — outlet designated a pressure-regulating hose valve."""
        return self.over_static


@dual_kwargs
def standpipe_outlet_pressures(
    net: Network,
    system: FireSystem,
    sizing: Mapping[str, EdgeSizing],
    building: BuildingLevels,
    churn_head_by_pump: Mapping[str, float],
    rated_head_by_pump: Mapping[str, float],
    friction_to_outlet_m: Mapping[str, float] | None = None,
) -> list[StandpipeOutletPressure]:
    """The hose outlets of system and the pressure each one sees (sorted by floor, id)."""
    friction_map: Mapping[str, float] = (
        friction_to_outlet_m if friction_to_outlet_m is not None else {}
    )
    n_f = len(building.floors)
    if n_f == 0:
        return []

    def clamp_f(f: int) -> int:
        return 0 if f < 0 else (n_f - 1 if f >= n_f else f)

    z_datum = building.elevation_of(clamp_f(system.datum_floor(net))).meters

    def lift(floor: int) -> float:
        return building.elevation_of(clamp_f(floor)).meters - z_datum

    def is_tank(c: NodeComponent | None) -> bool:
        return c in (NodeComponent.groundTank, NodeComponent.roofTank)

    flowing: list[tuple[str, str]] = []
    still: list[tuple[str, str]] = []
    hydrant_at: set[str] = set()
    for e in system.edges:
        if e.service == ServiceType.fireHydrant:
            hydrant_at.add(e.from_id)
            hydrant_at.add(e.to_id)
        s = sizing.get(e.id)
        f = s.flow_from_id if s is not None else None
        if s is None or f is None or (f != e.from_id and f != e.to_id):
            continue
        to = e.to_id if f == e.from_id else e.from_id
        if s.flow.cubic_meters_per_second > 0.0:
            flowing.append((f, to))
        else:
            still.append((f, to))

    churn: dict[str, float] = {}
    rated: dict[str, float] = {}
    reached: set[str] = set()
    incoming: set[str] = {to for _, to in flowing}
    for frm, _ in [*flowing, *still]:
        if frm not in incoming:
            reached.add(frm)
            n = net.node_by_id(frm)
            h = (
                lift(n.floor_index)
                if (n is not None and is_tank(n.component))
                else 0.0
            )
            churn.setdefault(frm, h)
            rated.setdefault(frm, h)

    def out_head(u: str) -> tuple[float, float] | None:
        n = net.node_by_id(u)
        if n is not None and n.component == NodeComponent.prv:
            return None
        if n is not None and is_tank(n.component):
            h = lift(n.floor_index)
            return (h, h)
        c = churn.get(u)
        r = rated.get(u)
        if c is None or r is None:
            return None
        return (
            c + churn_head_by_pump.get(u, 0.0),
            r + rated_head_by_pump.get(u, 0.0),
        )

    def relax(edge: tuple[str, str]) -> bool:
        u, v = edge
        if u not in reached:
            return False
        changed = v not in reached
        reached.add(v)
        o = out_head(u)
        if o is None:
            return changed
        c, r = o
        if v not in churn or c > churn[v] + 1e-9:
            churn[v] = c
            changed = True
        if v not in rated or r > rated[v] + 1e-9:
            rated[v] = r
            changed = True
        return changed

    for _ in range(len(net.nodes) + 1):
        changed = False
        for e_pair in flowing:
            if relax(e_pair):
                changed = True
        if not changed:
            break

    for _ in range(len(net.nodes) + 1):
        changed = False
        for e_pair in still:
            _, v = e_pair
            if v in reached:
                continue
            if relax(e_pair):
                changed = True
        if not changed:
            break

    rho_g = DEFAULT_WATER_DENSITY * STANDARD_GRAVITY
    outlets: list[StandpipeOutletPressure] = []
    for n in net.nodes:
        if n.id not in system.node_ids or n.role != NodeRole.fixture:
            continue
        if n.component not in (NodeComponent.hydrantBox, NodeComponent.hoseReel):
            continue
        if n.id not in hydrant_at or n.id not in reached:
            continue
        z = lift(n.floor_index) + kHoseOutletHeightM
        c = churn.get(n.id)
        r = rated.get(n.id)
        f = friction_map.get(n.id)
        outlets.append(
            StandpipeOutletPressure(
                outlet_id=n.id,
                floor_index=n.floor_index,
                hose_station=n.component == NodeComponent.hoseReel,
                static_kpa=0.0 if c is None else rho_g * (c - z) / 1000.0,
                residual_kpa=(
                    None
                    if (r is None or f is None)
                    else rho_g * (r - z - f) / 1000.0
                ),
                regulated=(c is None),
            )
        )

    def cmp_outlets(a: StandpipeOutletPressure, b: StandpipeOutletPressure) -> int:
        if a.floor_index != b.floor_index:
            return -1 if a.floor_index < b.floor_index else 1
        return natural_id_compare(a.outlet_id, b.outlet_id)

    outlets.sort(key=cmp_to_key(cmp_outlets))
    return outlets


@dual_kwargs
def fire_pump_downstream_edge_ids(
    net: Network,
    system: FireSystem,
    sizing: Mapping[str, EdgeSizing],
) -> list[str]:
    """Backlog A-3 — fire pipes of system DOWNSTREAM of its pumps (sorted ids)."""

    def is_mover(c: NodeComponent | None) -> bool:
        return c in (NodeComponent.pump, NodeComponent.boosterSet)

    def is_tank(c: NodeComponent | None) -> bool:
        return c in (NodeComponent.groundTank, NodeComponent.roofTank)

    out_of: dict[str, list[tuple[str, str]]] = {}
    for e in system.edges:
        s = sizing.get(e.id)
        f = s.flow_from_id if s is not None else None
        if f is None or (f != e.from_id and f != e.to_id):
            continue
        to = e.to_id if f == e.from_id else e.from_id
        out_of.setdefault(f, []).append((e.id, to))

    out: set[str] = set()
    stack: list[str] = [
        nid
        for nid in system.node_ids
        if (n := net.node_by_id(nid)) is not None and is_mover(n.component)
    ]
    seen: set[str] = set(stack)
    while stack:
        u = stack.pop()
        for eid, v in out_of.get(u, ()):
            out.add(eid)
            nv = net.node_by_id(v)
            if is_tank(nv.component if nv is not None else None):
                continue
            if v not in seen:
                seen.add(v)
                stack.append(v)

    return sorted(out)


export_camel_aliases(globals())
