"""Round 28 — fire SYSTEMS (connected fire networks) and SIZED index-path friction.

Ported verbatim from packages/mechx_engine/lib/sizing/fire_index_friction.dart.
"""
from __future__ import annotations

import heapq
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import field

from ..geometry.building import BuildingLevels
from ..hydraulics import head_loss_hazen_williams
from ..network.network import (
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    draw_order_compare,
    is_inline_device_component,
    is_supply_inlet_component,
)
from ..units import FlowRate, Length
from ._types import (
    DartStrEnum,
    EdgeSizing,
    dual_dataclass,
    dual_kwargs,
    export_camel_aliases,
)
from .fire_sprinkler_hydraulic import k_sprinkler_branch_hazen_c
from .fire_standpipe import (
    StandpipeClass,
    k_hose_outlet_height_m,
    parallel_standpipe_count,
    standpipe_flow,
)


def is_fire_service(s: ServiceType) -> bool:
    """True for the fire-protection services (sprinkler + hydrant)."""
    return s == ServiceType.fireSprinkler or s == ServiceType.fireHydrant


class FireTerminalKind(DartStrEnum):
    """Round 37 — which fire terminals an index path may end at."""

    any = "any"
    hydrant = "hydrant"
    sprinkler = "sprinkler"


def _coerce_terminal_kind(kind: FireTerminalKind | str) -> FireTerminalKind:
    if isinstance(kind, FireTerminalKind):
        return kind
    return FireTerminalKind(kind)


@dual_dataclass
class FireSystem:
    """One connected fire-protection network."""

    node_ids: set[str]
    edges: list[NetEdge]
    source_edge_ids: set[str] = field(default_factory=set)

    @property
    def has_hydrant(self) -> bool:
        """True when a hydrant / standpipe edge is part of this system."""
        return any(
            e.service == ServiceType.fireHydrant and e.id not in self.source_edge_ids
            for e in self.edges
        )

    @property
    def has_sprinkler(self) -> bool:
        """True when a sprinkler edge is part of this system."""
        return any(
            e.service == ServiceType.fireSprinkler and e.id not in self.source_edge_ids
            for e in self.edges
        )

    def has_sprinkler_head(self, net: Network) -> bool:
        """Round 64 — true when this system draws at least one sprinkler terminal."""
        return (
            self.has_sprinkler
            and self.top_terminal_floor(net, FireTerminalKind.sprinkler) is not None
        )

    def has_hose_outlet(self, net: Network) -> bool:
        """Round 66 — true when this system draws a building hose outlet."""
        return (
            self.has_hydrant
            and self.top_terminal_floor(net, FireTerminalKind.hydrant) is not None
        )

    def standpipe_term_applies(self, net: Network) -> bool:
        """Round 66 — whether the standpipe term applies to this system."""
        return self.has_hose_outlet(net) or (
            self.has_hydrant and not self.has_sprinkler_head(net)
        )

    def standpipe_risers(self, net: Network) -> int:
        """The standpipe stacks of THIS system that run in parallel (at least 1)."""
        n = parallel_standpipe_count(net, self.edges)
        return 1 if n < 1 else n

    def standpipe_class(self, net: Network) -> StandpipeClass:
        """Round 49 — the standpipe CLASS this system's drawn outlets make it."""
        reel = False
        box = False
        for n in net.nodes:
            if n.id not in self.node_ids:
                continue
            if n.component == NodeComponent.hoseReel:
                reel = True
            if n.component == NodeComponent.hydrantBox:
                box = True
        if reel and not box:
            return StandpipeClass.classII
        if reel and box:
            return StandpipeClass.classIII
        return StandpipeClass.classI

    def yard_hydrant_ids(self, net: Network) -> list[str]:
        """Round 61 — this system's drawn yard (pillar) hydrants, sorted."""
        return sorted(
            n.id
            for n in net.nodes
            if n.id in self.node_ids and n.component == NodeComponent.pillarHydrant
        )

    def datum_floor(self, net: Network) -> int:
        """Round 49 / Round 69 — the floor the system's pump datum sits on."""
        pump_floor: int | None = None
        any_floor: int | None = None
        for n in net.nodes:
            if n.id not in self.node_ids:
                continue
            f = n.floor_index
            any_floor = f if (any_floor is None or f < any_floor) else any_floor
            if n.component in (NodeComponent.pump, NodeComponent.boosterSet):
                pump_floor = (
                    f if (pump_floor is None or f < pump_floor) else pump_floor
                )
        if pump_floor is not None:
            tank = self.suction_tank_below_pumps(net)
            if tank is not None:
                tank_node = net.node_by_id(tank)
                if tank_node is not None and tank_node.floor_index < pump_floor:
                    return tank_node.floor_index
        if pump_floor is not None:
            return pump_floor
        if any_floor is not None:
            return any_floor
        return 0

    def suction_tank_below_pumps(self, net: Network) -> str | None:
        """Round 69 — lowest storage tank feeding one of this system's fire pumps below pump floor."""

        def is_mover(c: NodeComponent | None) -> bool:
            return c == NodeComponent.pump or c == NodeComponent.boosterSet

        def is_tank(c: NodeComponent | None) -> bool:
            return c == NodeComponent.groundTank or c == NodeComponent.roofTank

        adj: dict[str, list[str]] = {}
        for e in self.edges:
            adj.setdefault(e.from_id, []).append(e.to_id)
            adj.setdefault(e.to_id, []).append(e.from_id)

        lowest_pump: int | None = None
        for nid in self.node_ids:
            n = net.node_by_id(nid)
            if n is None or not is_mover(n.component):
                continue
            if lowest_pump is None or n.floor_index < lowest_pump:
                lowest_pump = n.floor_index
        if lowest_pump is None:
            return None

        best: NetNode | None = None
        for nid in self.node_ids:
            pump = net.node_by_id(nid)
            if pump is None or not is_mover(pump.component):
                continue
            seen: set[str] = {nid}
            queue: list[str] = [nid]
            i = 0
            while i < len(queue):
                cur = queue[i]
                for o in adj.get(cur, ()):
                    if o in seen:
                        continue
                    seen.add(o)
                    n = net.node_by_id(o)
                    if n is None:
                        continue
                    if is_tank(n.component):
                        if n.floor_index < lowest_pump and (
                            best is None
                            or n.floor_index < best.floor_index
                            or (
                                n.floor_index == best.floor_index
                                and draw_order_compare(n, best) < 0
                            )
                        ):
                            best = n
                        continue  # never through a tank
                    if is_mover(n.component):
                        continue  # never through another pump
                    queue.append(o)
                i += 1
        return best.id if best is not None else None

    def top_terminal_floor(
        self,
        net: Network,
        kind: FireTerminalKind,
        below_floor: int | None = None,
    ) -> int | None:
        """Round 49 — highest floor holding one of this system's terminals of kind."""
        k = _coerce_terminal_kind(kind)
        services_at: dict[str, set[ServiceType]] = {}
        for e in self.edges:
            services_at.setdefault(e.from_id, set()).add(e.service)
            services_at.setdefault(e.to_id, set()).add(e.service)
        top: int | None = None
        for n in net.nodes:
            if n.id not in self.node_ids:
                continue
            if n.role != NodeRole.fixture or is_supply_inlet_component(n.component):
                continue
            if k == FireTerminalKind.any:
                ok = True
            elif k == FireTerminalKind.hydrant:
                ok = (
                    n.component != NodeComponent.pillarHydrant
                    and ServiceType.fireHydrant in services_at.get(n.id, set())
                )
            else:
                ok = ServiceType.fireSprinkler in services_at.get(n.id, set())
            if not ok:
                continue
            if below_floor is not None and n.floor_index >= below_floor:
                continue
            if top is None or n.floor_index > top:
                top = n.floor_index
        return top

    def highest_node_floor(
        self,
        net: Network,
        below_floor: int | None = None,
    ) -> int | None:
        """Round 52 — highest floor any of this system's nodes sits on."""
        top: int | None = None
        for n in net.nodes:
            if n.id not in self.node_ids:
                continue
            if below_floor is not None and n.floor_index >= below_floor:
                continue
            if top is None or n.floor_index > top:
                top = n.floor_index
        return top

    def static_lift_m(
        self,
        net: Network,
        building: BuildingLevels,
        kind: FireTerminalKind,
        datum_floor_override: int | None = None,
        below_floor: int | None = None,
    ) -> float:
        """Round 49 / Round 52 — this system's STATIC LIFT (m) for the kind basis."""
        k = _coerce_terminal_kind(kind)
        n_floors = len(building.floors)
        if n_floors == 0:
            return 0.0

        def clamp_f(f: int) -> int:
            return 0 if f < 0 else (n_floors - 1 if f >= n_floors else f)

        datum_raw = (
            datum_floor_override
            if datum_floor_override is not None
            else self.datum_floor(net)
        )
        datum = clamp_f(datum_raw)
        top_raw = self.top_terminal_floor(net, k, below_floor=below_floor)
        if top_raw is None:
            top_raw = self.highest_node_floor(net, below_floor=below_floor)
        if top_raw is None:
            return 0.0
        top = clamp_f(top_raw)
        base = building.elevation_of(datum).meters
        target = (
            building.ceiling_elevation_of(top).meters
            if k == FireTerminalKind.sprinkler
            else building.elevation_of(top).meters + k_hose_outlet_height_m
        )
        lift = target - base
        return lift if lift > 0.0 else 0.0


# Dart's FireSystem uses Object identity equality/hashing (used as Map/Set key in fire_zones).
FireSystem.__eq__ = object.__eq__  # type: ignore[method-assign]
FireSystem.__hash__ = object.__hash__  # type: ignore[method-assign]


@dual_kwargs
def fire_drawn_pump_leg_ends(
    net: Network,
    system: FireSystem,
    pump_id: str,
) -> tuple[str, str]:
    """Round 49 — the two LEG ENDS of fire pump pump_id in system (sorted pair)."""
    adj: dict[str, list[NetEdge]] = {}
    for e in system.edges:
        adj.setdefault(e.from_id, []).append(e)
        adj.setdefault(e.to_id, []).append(e)

    def pass_through(nid: str) -> bool:
        if len(adj.get(nid, ())) != 2:
            return False
        n = net.node_by_id(nid)
        c = n.component if n is not None else None
        return c is None or is_inline_device_component(c)

    def walk(first: NetEdge) -> str:
        prev = pump_id
        cur = first.to_id if first.from_id == pump_id else first.from_id
        via = first
        seen: set[str] = {pump_id}
        while pass_through(cur) and cur not in seen:
            seen.add(cur)
            nxt = next(x for x in adj[cur] if x.id != via.id)
            prev = cur
            via = nxt
            cur = nxt.to_id if nxt.from_id == prev else nxt.from_id
        return cur

    legs = [walk(e) for e in adj.get(pump_id, ())]
    if not legs:
        return (pump_id, pump_id)
    if len(legs) == 1:
        return (legs[0], legs[0])
    legs.sort()
    return (legs[0], legs[-1])


def is_fire_system_boundary(n: NetNode | None) -> bool:
    """Round 51 — a STORAGE TANK (ground / roof tank) is a hydraulic break."""
    return n is not None and n.component in (
        NodeComponent.groundTank,
        NodeComponent.roofTank,
    )


def fire_systems(net: Network) -> list[FireSystem]:
    """The connected fire networks of net (union over sprinkler + hydrant edges)."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        r = x
        while parent[r] != r:
            r = parent[r]
        c = x
        while parent[c] != r:
            nxt = parent[c]
            parent[c] = r
            c = nxt
        return r

    fire = [e for e in net.edges if is_fire_service(e.service)]

    def tank(nid: str) -> bool:
        return is_fire_system_boundary(net.node_by_id(nid))

    def anchor(e: NetEdge) -> str:
        if not tank(e.from_id):
            return e.from_id
        if not tank(e.to_id):
            return e.to_id
        return e.from_id

    for e in fire:
        ta, tb = tank(e.from_id), tank(e.to_id)
        if ta != tb:
            x = e.to_id if ta else e.from_id
            parent.setdefault(x, x)
            continue
        parent.setdefault(e.from_id, e.from_id)
        parent.setdefault(e.to_id, e.to_id)
        a, b = find(e.from_id), find(e.to_id)
        if a != b:
            parent[a] = b

    nodes: dict[str, set[str]] = {}
    edges: dict[str, list[NetEdge]] = {}
    for e in fire:
        r = find(anchor(e))
        ns = nodes.setdefault(r, set())
        ns.add(e.from_id)
        ns.add(e.to_id)
        edges.setdefault(r, []).append(e)

    out = [FireSystem(nodes[r], edges[r]) for r in nodes]
    out.sort(key=lambda s: min(s.node_ids))
    return out


def split_fire_system_at_shared_source(
    net: Network,
    system: FireSystem,
) -> list[FireSystem]:
    """Round 52 — system split per INDEPENDENT pump room sharing a bare suction header."""
    pumps = sorted(
        n.id
        for n in net.nodes
        if n.id in system.node_ids
        and n.component in (NodeComponent.pump, NodeComponent.boosterSet)
    )
    if len(pumps) < 2:
        return [system]
    sets = fire_parallel_pump_sets(net, system, pumps)
    topo = fire_series_pump_stages(net, system, sets)
    if topo is None:
        return [system]
    roots = [k for k, st in enumerate(topo) if st.upstream is None]
    if len(roots) < 2:
        return [system]

    pump_set = set(pumps)
    discharge_edge_ids: set[str] = {
        e.id for st in topo for e in st.discharge.edges
    }
    source_edge_ids: set[str] = {
        e.id
        for e in system.edges
        if e.from_id not in pump_set
        and e.to_id not in pump_set
        and e.id not in discharge_edge_ids
    }
    source_nodes: set[str] = set()
    for e in system.edges:
        if e.id in source_edge_ids:
            source_nodes.add(e.from_id)
            source_nodes.add(e.to_id)
    suction_leg_ids: set[str] = {
        e.id
        for e in system.edges
        if ((e.from_id in pump_set) != (e.to_id in pump_set))
        and (e.to_id if e.from_id in pump_set else e.from_id) in source_nodes
    }

    out: list[FireSystem] = []
    for r in roots:
        stages: set[int] = {r}
        grew = True
        while grew:
            grew = False
            for k, st in enumerate(topo):
                up = st.upstream
                if up is not None and up in stages and k not in stages:
                    stages.add(k)
                    grew = True
        own_pumps: set[str] = {pid for k in stages for pid in topo[k].pump_ids}
        own_discharge: set[str] = {
            e.id for k in stages for e in topo[k].discharge.edges
        }
        sub_edges = [
            e
            for e in system.edges
            if e.id in source_edge_ids
            or e.id in own_discharge
            or e.from_id in own_pumps
            or e.to_id in own_pumps
        ]
        sub_nodes: set[str] = set()
        for e in sub_edges:
            sub_nodes.add(e.from_id)
            sub_nodes.add(e.to_id)
        out.append(
            FireSystem(
                sub_nodes,
                sub_edges,
                source_edge_ids={
                    e.id
                    for e in sub_edges
                    if e.id in source_edge_ids or e.id in suction_leg_ids
                },
            )
        )
    return out


def fire_rating_systems(net: Network) -> list[FireSystem]:
    """Round 52 — the fire systems each RATED on its own pump."""
    return [
        sub
        for s in fire_systems(net)
        for sub in split_fire_system_at_shared_source(net, s)
    ]


def fire_system_has_terminal(net: Network, sys: FireSystem) -> bool:
    """Round 53 — true when sys draws at least one fire TERMINAL."""
    return sys.top_terminal_floor(net, FireTerminalKind.any) is not None


@dual_kwargs
def fire_system_design_flow(
    net: Network,
    sys: FireSystem,
    sprinkler_demand: FlowRate | None = None,
    standpipe_cap: FlowRate | None = None,
) -> FlowRate | None:
    """Round 53 / Round 63 — DESIGN FLOW of a terminal-bearing fire sys."""
    if not fire_system_has_terminal(net, sys):
        return None
    q: FlowRate | None = None
    if sys.standpipe_term_applies(net):
        q = standpipe_flow(
            sys.standpipe_risers(net),
            standpipe_class=sys.standpipe_class(net),
        )
        if (
            standpipe_cap is not None
            and q.cubic_meters_per_second > standpipe_cap.cubic_meters_per_second
        ):
            q = standpipe_cap
    if (
        sys.has_sprinkler_head(net)
        and sprinkler_demand is not None
        and sprinkler_demand.cubic_meters_per_second > 0.0
        and (
            q is None
            or sprinkler_demand.cubic_meters_per_second > q.cubic_meters_per_second
        )
    ):
        q = sprinkler_demand
    return q


def _memoized_fire_systems(net: Network) -> list[FireSystem]:
    memo = getattr(net, "_fire_systems_memo", None)
    key = (len(net.nodes), len(net.edges))
    if memo is not None and memo[0] == key:
        return memo[1]
    res = fire_systems(net)
    try:
        setattr(net, "_fire_systems_memo", (key, res))
    except AttributeError:
        pass
    return res


@dual_kwargs
def fire_transfer_destination_tank(
    net: Network,
    sys: FireSystem,
    elevation_of: Callable[[NetNode], float],
) -> NetNode | None:
    """Round 53 / Round 70 — the storage tank a TRANSFER system sys (pumps, no terminal) fills."""
    if fire_system_has_terminal(net, sys):
        return None
    pump_z: float | None = None
    for n in net.nodes:
        if n.id not in sys.node_ids:
            continue
        if n.component not in (NodeComponent.pump, NodeComponent.boosterSet):
            continue
        z = elevation_of(n)
        if pump_z is None or z < pump_z:
            pump_z = z
    if pump_z is None:
        return None
    best: NetNode | None = None
    best_z = -math.inf
    for n in net.nodes:
        if n.id not in sys.node_ids or not is_fire_system_boundary(n):
            continue
        z = elevation_of(n)
        if z <= pump_z + 1e-9:
            continue
        if z > best_z + 1e-9 or (
            abs(z - best_z) <= 1e-9 and best is not None and n.id < best.id
        ):
            best = n
            best_z = z
    return best if best is not None else _same_level_break_tank(net, sys, elevation_of, pump_z)


@dual_kwargs
def fire_fill_destination_tank(
    net: Network,
    sys: FireSystem,
    elevation_of: Callable[[NetNode], float],
) -> NetNode | None:
    """Round 70 — the BREAK tank a TERMINAL-BEARING pumped system sys also fills."""
    if not fire_system_has_terminal(net, sys):
        return None

    def is_mover(n: NetNode | None) -> bool:
        return n is not None and n.component in (
            NodeComponent.pump,
            NodeComponent.boosterSet,
        )

    pump_z: float | None = None
    for n in net.nodes:
        if n.id not in sys.node_ids or not is_mover(n):
            continue
        z = elevation_of(n)
        if pump_z is None or z < pump_z:
            pump_z = z
    if pump_z is None:
        return None
    all_sys = _memoized_fire_systems(net)
    best: NetNode | None = None
    best_z = -math.inf
    for n in net.nodes:
        if n.id not in sys.node_ids or not is_fire_system_boundary(n):
            continue
        z = elevation_of(n)
        if z <= pump_z + 1e-9:
            continue
        drawn_on = any(
            n.id in o.node_ids
            and any(
                nid not in sys.node_ids and is_mover(net.node_by_id(nid))
                for nid in o.node_ids
            )
            for o in all_sys
        )
        if not drawn_on:
            continue
        if z > best_z + 1e-9 or (
            abs(z - best_z) <= 1e-9 and best is not None and n.id < best.id
        ):
            best = n
            best_z = z
    return best


def _same_level_break_tank(
    net: Network,
    sys: FireSystem,
    elevation_of: Callable[[NetNode], float],
    pump_z: float,
) -> NetNode | None:
    """Round 70 — a BREAK tank on the transfer pump's OWN level."""
    all_sys = _memoized_fire_systems(net)
    found: NetNode | None = None
    for n in net.nodes:
        if n.id not in sys.node_ids or not is_fire_system_boundary(n):
            continue
        if abs(elevation_of(n) - pump_z) > 1e-9:
            continue
        drawn_on = any(
            n.id in o.node_ids
            and not sys.node_ids.issubset(o.node_ids)
            and (
                fire_system_has_terminal(net, o)
                or any(
                    nid != n.id
                    and nid not in sys.node_ids
                    and (node_o := net.node_by_id(nid)) is not None
                    and node_o.component in (NodeComponent.pump, NodeComponent.boosterSet)
                    for nid in o.node_ids
                )
            )
            for o in all_sys
        )
        if not drawn_on:
            continue
        if found is not None:
            return None  # ambiguous
        found = n
    return found


@dual_kwargs
def fire_transfer_fed_systems(
    net: Network,
    transfer: FireSystem,
    tank_id: str,
    systems: list[FireSystem],
    destination_tank_of: Callable[[FireSystem], str | None] | None = None,
    visited: set[FireSystem] | None = None,
) -> list[FireSystem]:
    """Round 53 / Round 70 — terminal-bearing fire systems a TRANSFER system fills."""
    seen: set[FireSystem] = visited if visited is not None else set()
    seen.add(transfer)
    out: list[FireSystem] = []
    for s in systems:
        if s in seen or tank_id not in s.node_ids:
            continue
        seen.add(s)
        if fire_system_has_terminal(net, s):
            out.append(s)
            fill = destination_tank_of(s) if destination_tank_of is not None else None
            if fill is not None and fill != tank_id:
                out.extend(
                    fire_transfer_fed_systems(
                        net,
                        s,
                        fill,
                        systems,
                        destination_tank_of=destination_tank_of,
                        visited=seen,
                    )
                )
            continue
        nxt = destination_tank_of(s) if destination_tank_of is not None else None
        if nxt is not None and nxt != tank_id:
            out.extend(
                fire_transfer_fed_systems(
                    net,
                    s,
                    nxt,
                    systems,
                    destination_tank_of=destination_tank_of,
                    visited=seen,
                )
            )
    return out


@dual_kwargs
def fire_transfer_fed_flow(
    net: Network,
    transfer: FireSystem,
    tank_id: str,
    systems: list[FireSystem],
    sprinkler_demand: FlowRate | None = None,
    destination_tank_of: Callable[[FireSystem], str | None] | None = None,
    standpipe_cap: FlowRate | None = None,
) -> FlowRate | None:
    """Round 53 — flow a TRANSFER system delivers into its destination tank."""
    best: FlowRate | None = None
    for s in fire_transfer_fed_systems(
        net,
        transfer,
        tank_id,
        systems,
        destination_tank_of=destination_tank_of,
    ):
        q = fire_system_design_flow(
            net,
            s,
            sprinkler_demand=sprinkler_demand,
            standpipe_cap=standpipe_cap,
        )
        if q is not None and (
            best is None or q.cubic_meters_per_second > best.cubic_meters_per_second
        ):
            best = q
    return best


@dual_kwargs
def fire_index_path_friction_m(
    net: Network,
    system: FireSystem,
    pump_id: str,
    sizing: Mapping[str, EdgeSizing],
    length_of: Callable[[NetEdge], float],
    hazen_williams_c: float = k_sprinkler_branch_hazen_c,
    terminals: FireTerminalKind = FireTerminalKind.any,
    target_ids: set[str] | frozenset[str] | None = None,
    friction_by_terminal_out: dict[str, float] | None = None,
) -> float | None:
    """Hazen–Williams friction of the SIZED index path from pump_id over system, in metres."""
    if pump_id not in system.node_ids:
        return None
    term_kind = _coerce_terminal_kind(terminals)

    # Round 75 — walk runs only over pipes that CARRY water.
    adj: dict[str, list[NetEdge]] = {}
    for e in system.edges:
        s = sizing.get(e.id)
        if s is None or not (s.flow.cubic_meters_per_second > 0.0):
            continue
        adj.setdefault(e.from_id, []).append(e)
        adj.setdefault(e.to_id, []).append(e)

    weight: dict[str, float] = {}
    unmeasured = False
    for e in system.edges:
        s = sizing.get(e.id)
        q = s.flow.cubic_meters_per_second if s is not None else 0.0
        if s is None or q <= 0.0 or s.diameter.meters <= 0.0:
            weight[e.id] = 0.0
            continue
        l_val = length_of(e)
        if not (l_val > 0.0) or not math.isfinite(l_val):
            weight[e.id] = 0.0
            unmeasured = True
            continue
        weight[e.id] = head_loss_hazen_williams(
            flow=s.flow,
            length=Length(l_val),
            diameter=s.diameter,
            hazen_williams_c=hazen_williams_c,
        ).meters

    d: dict[str, float] = {pump_id: 0.0}
    done: set[str] = set()
    heap: list[tuple[float, str]] = [(0.0, pump_id)]
    while heap:
        _, n_id = heapq.heappop(heap)
        if n_id in done:
            continue
        done.add(n_id)
        for e in adj.get(n_id, ()):
            m_id = e.to_id if e.from_id == n_id else e.from_id
            if m_id in done:
                continue
            nd = d[n_id] + weight[e.id]
            old = d.get(m_id)
            if old is None or nd < old:
                d[m_id] = nd
                heapq.heappush(heap, (nd, m_id))

    if unmeasured and any(
        e.from_id in d
        and (
            (s_e := sizing.get(e.id)) is not None
            and s_e.flow.cubic_meters_per_second > 0.0
        )
        and not (length_of(e) > 0.0)
        for e in system.edges
    ):
        return None

    services_at: dict[str, set[ServiceType]] = {}
    for e in system.edges:
        services_at.setdefault(e.from_id, set()).add(e.service)
        services_at.setdefault(e.to_id, set()).add(e.service)

    def keep(n: NetNode) -> bool:
        if term_kind == FireTerminalKind.any:
            return True
        if term_kind == FireTerminalKind.hydrant:
            return (
                n.component != NodeComponent.pillarHydrant
                and ServiceType.fireHydrant in services_at.get(n.id, set())
            )
        return ServiceType.fireSprinkler in services_at.get(n.id, set())

    fixtures: set[str] = {
        n.id
        for n in net.nodes
        if n.id in system.node_ids
        and n.role == NodeRole.fixture
        and not is_supply_inlet_component(n.component)
        and keep(n)
    }

    if target_ids is not None:
        terminals_set: set[str] | frozenset[str] = target_ids
    elif fixtures:
        terminals_set = fixtures
    else:
        deg: dict[str, int] = {}
        for e in system.edges:
            deg[e.from_id] = deg.get(e.from_id, 0) + 1
            deg[e.to_id] = deg.get(e.to_id, 0) + 1
        terminals_set = {nid for nid, cnt in deg.items() if cnt == 1 and nid != pump_id}

    worst: float | None = None
    for t_id in terminals_set:
        v = d.get(t_id)
        if v is None:
            continue
        if friction_by_terminal_out is not None:
            friction_by_terminal_out[t_id] = v
        if worst is None or v > worst:
            worst = v
    return worst


@dual_kwargs
def fire_parallel_pump_sets(
    net: Network,
    system: FireSystem,
    pump_ids: Iterable[str],
) -> list[list[str]]:
    """Round 49 / 50 — pump_ids partitioned into PARALLEL SETS."""
    pumps = {pid for pid in pump_ids if pid in system.node_ids}
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        r = x
        while parent[r] != r:
            r = parent[r]
        c = x
        while parent[c] != r:
            nxt = parent[c]
            parent[c] = r
            c = nxt
        return r

    for e in system.edges:
        if e.from_id in pumps or e.to_id in pumps:
            continue
        a, b = find(e.from_id), find(e.to_id)
        if a != b:
            parent[a] = b

    by_ends: dict[tuple[str, str], list[str]] = {}
    for pid in sorted(pumps):
        by_ends.setdefault(fire_drawn_pump_leg_ends(net, system, pid), []).append(pid)

    def floor_of(nid: str) -> int:
        n = net.node_by_id(nid)
        return n.floor_index if n is not None else 0

    def min_floor(g: list[str]) -> int:
        return min(floor_of(nid) for nid in g)

    def label(end: str) -> str:
        return end if end in pumps else find(end)

    by_key: dict[tuple[int, str, str], list[str]] = {}
    for ends, g in by_ends.items():
        a, b = label(ends[0]), label(ends[1])
        pair = (a, b) if a <= b else (b, a)
        by_key.setdefault((min_floor(g), pair[0], pair[1]), []).extend(g)

    sets = [sorted(g) for g in by_key.values()]
    sets.sort(key=lambda g: (min_floor(g), g[0]))
    return sets


@dual_dataclass
class FirePumpStage:
    """Round 51 / Round 79 — one STAGE of a fire system's pump chain."""

    pump_ids: list[str]
    discharge: FireSystem
    upstream: int | None
    suction_source_ids: dict[str, list[str]] = field(default_factory=dict)


@dual_kwargs
def fire_series_pump_stages(
    net: Network,
    system: FireSystem,
    sets: list[list[str]],
    discharge_only_source_ids: set[str] | frozenset[str] = frozenset(),
) -> list[FirePumpStage] | None:
    """Round 51 / 78 / 79 / 80 — pump sets of system ordered TOPOLOGICALLY along the flow."""
    pumps = {pid for g in sets for pid in g}
    if not pumps:
        return None
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        r = x
        while parent[r] != r:
            r = parent[r]
        c = x
        while parent[c] != r:
            nxt = parent[c]
            parent[c] = r
            c = nxt
        return r

    for e in system.edges:
        if e.from_id in pumps or e.to_id in pumps:
            continue
        a, b = find(e.from_id), find(e.to_id)
        if a != b:
            parent[a] = b

    def label(end: str) -> str:
        return end if end in pumps else find(end)

    pairs: list[tuple[str, str]] = []
    for g in sets:
        if not g:
            return None
        ends = fire_drawn_pump_leg_ends(net, system, g[0])
        a, b = label(ends[0]), label(ends[1])
        if a == b or a in pumps or b in pumps:
            return None
        for pid in g[1:]:
            o = fire_drawn_pump_leg_ends(net, system, pid)
            oa, ob = label(o[0]), label(o[1])
            if not ((oa == a and ob == b) or (oa == b and ob == a)):
                return None
        pairs.append((a, b))

    source_ids_by_label: dict[str, list[str]] = {}
    for n in net.nodes:
        if (
            n.id in system.node_ids
            and n.id not in pumps
            and n.role == NodeRole.plant
            and not is_supply_inlet_component(n.component)
        ):
            source_ids_by_label.setdefault(label(n.id), []).append(n.id)

    if discharge_only_source_ids:
        kept: dict[str, list[str]] = {}
        for k_lbl, ids in source_ids_by_label.items():
            filtered = [nid for nid in ids if nid not in discharge_only_source_ids]
            if filtered:
                kept[k_lbl] = filtered
        if kept:
            source_ids_by_label.clear()
            source_ids_by_label.update(kept)

    sources = set(source_ids_by_label.keys())
    if not sources:
        return None

    reached: set[str] = set(sources)
    suction: dict[int, str] = {}
    discharge_label: dict[int, str] = {}
    order: list[int] = []
    progress = True
    while progress and len(order) < len(sets):
        progress = False
        for i in range(len(sets)):
            if i in suction:
                continue
            a, b = pairs[i]
            ra, rb = a in reached, b in reached
            if ra and rb:
                return None
            if not ra and not rb:
                continue
            suction[i] = a if ra else b
            discharge_label[i] = b if ra else a
            order.append(i)
            progress = True
        for i in order:
            reached.add(discharge_label[i])

    if len(order) < len(sets):
        return None

    stage_of_pair: dict[tuple[str, str], int] = {}
    stage_pumps: list[list[str]] = []
    stage_suction: list[str] = []
    stage_discharge: list[str] = []
    for i in order:
        key = (suction[i], discharge_label[i])
        k = stage_of_pair.get(key)
        if k is not None:
            stage_pumps[k].extend(sets[i])
            continue
        stage_of_pair[key] = len(stage_pumps)
        stage_pumps.append(list(sets[i]))
        stage_suction.append(key[0])
        stage_discharge.append(key[1])

    def is_root(idx: int) -> bool:
        return stage_suction[idx] not in stage_discharge

    k = 0
    while k < len(stage_pumps):
        if not is_root(k):
            k += 1
            continue
        j = len(stage_pumps) - 1
        while j > k:
            if stage_discharge[j] != stage_discharge[k] or not is_root(j):
                j -= 1
                continue
            if stage_suction[j] == stage_suction[k]:
                j -= 1
                continue
            stage_pumps[k].extend(stage_pumps[j])
            stage_pumps.pop(j)
            stage_suction.pop(j)
            stage_discharge.pop(j)
            j -= 1
        k += 1

    if len(set(stage_discharge)) != len(stage_discharge):
        return None

    suction_of_pump: dict[str, str] = {
        pid: suction[i] for i in order for pid in sets[i]
    }
    out: list[FirePumpStage] = []
    for idx in range(len(stage_pumps)):
        lab = stage_discharge[idx]
        st_nodes: set[str] = set()
        st_edges: list[NetEdge] = []
        for e in system.edges:
            if e.from_id in pumps or e.to_id in pumps:
                continue
            if find(e.from_id) != lab:
                continue
            st_nodes.add(e.from_id)
            st_nodes.add(e.to_id)
            st_edges.append(e)
        if lab not in pumps:
            st_nodes.add(lab)
        up = (
            stage_discharge.index(stage_suction[idx])
            if stage_suction[idx] in stage_discharge
            else None
        )
        out.append(
            FirePumpStage(
                pump_ids=sorted(stage_pumps[idx]),
                discharge=FireSystem(st_nodes, st_edges),
                upstream=up,
                suction_source_ids={
                    pid: sorted(source_ids_by_label.get(suction_of_pump[pid], ()))
                    for pid in stage_pumps[idx]
                },
            )
        )
    return out


def fire_pumps_drawn_backwards(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
) -> list[str]:
    """Round 64 — fire pumps / booster sets drawn coherently backwards against solved flow."""
    return movers_drawn_backwards(net, sizing, is_fire_service)


def movers_drawn_backwards(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    service: Callable[[ServiceType], bool],
) -> list[str]:
    """Round 69 — pumps / booster sets on a service pipe drawn coherently backwards."""
    out: list[str] = []
    for n in net.nodes:
        if n.component not in (NodeComponent.pump, NodeComponent.boosterSet):
            continue
        es = [e for e in net.edges_at(n.id) if service(e.service)]
        if len(es) != 2:
            continue
        drawn_in = [e for e in es if e.to_id == n.id]
        drawn_out = [e for e in es if e.from_id == n.id]
        if len(drawn_in) != 1 or len(drawn_out) != 1:
            continue
        s_in = sizing.get(drawn_in[0].id)
        s_out = sizing.get(drawn_out[0].id)
        if s_in is None or s_out is None:
            continue
        if (
            s_in.flow_from_id == n.id
            and s_out.flow_from_id is not None
            and s_out.flow_from_id != n.id
        ):
            out.append(n.id)
    out.sort()
    return out


export_camel_aliases(globals())
