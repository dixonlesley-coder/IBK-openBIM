"""Backlog Z-1 — DESIGNED fire vertical zones.

Ported verbatim from packages/mechx_engine/lib/sizing/fire_zones.dart.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from functools import cmp_to_key

from ..network.network import (
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    draw_order_compare,
    natural_id_compare,
)
from ..units import FlowRate
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases
from .fire_index_friction import (
    FireSystem,
    fire_fill_destination_tank,
    fire_rating_systems,
    fire_system_has_terminal,
    fire_transfer_destination_tank,
    is_fire_system_boundary,
)

# Backlog Z-1 — time a fire BREAK tank must run its relay pump at rated flow (min). // VERIFY
k_fire_break_tank_duration_min: float = 30.0
kFireBreakTankDurationMin: float = k_fire_break_tank_duration_min


def _tank_inlet_residual_head_m() -> float:
    try:
        from ..standards.sni import kTankInletResidualHeadM
        return float(kTankInletResidualHeadM)
    except ImportError:
        try:
            from ..standards.sni import k_tank_inlet_residual_head_m
            return float(k_tank_inlet_residual_head_m)
        except ImportError:
            return 5.0


def _is_mover(n: NetNode | None) -> bool:
    return n is not None and n.component in (
        NodeComponent.pump,
        NodeComponent.boosterSet,
    )


@dual_dataclass
class FireZone:
    """One fire zone (fire_zones)."""

    number: int
    system: FireSystem
    pump_ids: list[str]
    suction_tank_id: str | None = None
    fill_tank_id: str | None = None
    upstream: int | None = None


def _room_order(
    net: Network,
    a: FireSystem,
    b: FireSystem,
    pumps_of: dict[FireSystem, list[str]],
    elevation_of: Callable[[NetNode], float],
) -> int:
    def low(s: FireSystem) -> float:
        return min(
            elevation_of(n)
            for pid in pumps_of[s]
            if (n := net.node_by_id(pid)) is not None
        )

    la, lb = low(a), low(b)
    if la < lb:
        return -1
    if la > lb:
        return 1

    def first_node(s: FireSystem) -> NetNode:
        nodes = [
            n
            for pid in pumps_of[s]
            if (n := net.node_by_id(pid)) is not None
        ]
        nodes.sort(key=cmp_to_key(draw_order_compare))
        return nodes[0]

    return draw_order_compare(first_node(a), first_node(b))


@dual_kwargs
def fire_zones(
    net: Network,
    *,
    systems: list[FireSystem] | None = None,
    elevation_of: Callable[[NetNode], float],
) -> list[FireZone]:
    """The fire zones of net: one per pumped, terminal-bearing rating system."""
    all_sys = systems if systems is not None else fire_rating_systems(net)
    rooms: list[FireSystem] = []
    pumps_of: dict[FireSystem, list[str]] = {}
    for s in all_sys:
        if not fire_system_has_terminal(net, s):
            continue
        pumps = sorted(
            n.id for n in net.nodes if n.id in s.node_ids and _is_mover(n)
        )
        if not pumps:
            continue
        rooms.append(s)
        pumps_of[s] = pumps
    if not rooms:
        return []

    room_set = set(rooms)
    fill_of: dict[FireSystem, str | None] = {
        s: (
            t.id
            if (t := fire_fill_destination_tank(net, s, elevation_of)) is not None
            else None
        )
        for s in rooms
    }

    filled_by: dict[str, list[FireSystem]] = {}
    for s in all_sys:
        t_id = (
            fill_of[s]
            if s in room_set
            else (
                td.id
                if (td := fire_transfer_destination_tank(net, s, elevation_of))
                is not None
                else None
            )
        )
        if t_id is not None:
            filled_by.setdefault(t_id, []).append(s)

    def suction_of(s: FireSystem) -> str | None:
        best: str | None = None
        for nid in s.node_ids:
            n = net.node_by_id(nid)
            if not is_fire_system_boundary(n):
                continue
            if nid == fill_of[s]:
                continue
            by = filled_by.get(nid)
            if by is None or all(o is s for o in by):
                continue
            if best is None or natural_id_compare(nid, best) < 0:
                best = nid
        return best

    suction: dict[FireSystem, str | None] = {s: suction_of(s) for s in rooms}

    def upstream_of(s: FireSystem) -> FireSystem | None:
        t_id = suction[s]
        if t_id is None:
            return None
        ups = [o for o in rooms if (o is not s) and fill_of[o] == t_id]
        if not ups:
            return None
        ups.sort(
            key=cmp_to_key(lambda x, y: _room_order(net, x, y, pumps_of, elevation_of))
        )
        return ups[0]

    number_of: dict[FireSystem, int] = {}

    def number_for(s: FireSystem, path: set[FireSystem]) -> int:
        known = number_of.get(s)
        if known is not None:
            return known
        up = upstream_of(s)
        if up is None or up in path:
            n_val = 1
        else:
            path.add(up)
            n_val = 1 + number_for(up, path)
        number_of[s] = n_val
        return n_val

    for s in rooms:
        number_for(s, {s})

    def cmp_rooms(a: FireSystem, b: FireSystem) -> int:
        d = number_of[a] - number_of[b]
        if d != 0:
            return -1 if d < 0 else 1
        return _room_order(net, a, b, pumps_of, elevation_of)

    ordered = sorted(rooms, key=cmp_to_key(cmp_rooms))
    index_map: dict[FireSystem, int] = {s: i for i, s in enumerate(ordered)}
    return [
        FireZone(
            number=number_of[s],
            system=s,
            pump_ids=pumps_of[s],
            suction_tank_id=suction[s],
            fill_tank_id=fill_of[s],
            upstream=index_map[u] if (u := upstream_of(s)) is not None else None,
        )
        for s in ordered
    ]


def fire_zoned(zones: Sequence[FireZone]) -> bool:
    """True when zones hold a designed break (some zone numbered 2 or more)."""
    return any(z.number >= 2 for z in zones)


@dual_kwargs
def fire_fill_path_edge_ids(
    net: Network,
    sys: FireSystem,
    tank_id: str,
) -> set[str]:
    """Backlog Z-1 — FILL PATH of a zone room sys into the break tank tank_id it fills."""

    def is_mover(nid: str) -> bool:
        return _is_mover(net.node_by_id(nid))

    adj: dict[str, list[NetEdge]] = {}
    starts: set[str] = set()
    for e in sys.edges:
        if e.id in sys.source_edge_ids:
            continue
        ma, mb = is_mover(e.from_id), is_mover(e.to_id)
        if ma or mb:
            if ma and not mb:
                starts.add(e.to_id)
            if mb and not ma:
                starts.add(e.from_id)
            continue
        adj.setdefault(e.from_id, []).append(e)
        adj.setdefault(e.to_id, []).append(e)

    starts = {nid for nid in starts if not is_fire_system_boundary(net.node_by_id(nid))}
    if not starts or tank_id not in sys.node_ids:
        return set()

    def passable(nid: str) -> bool:
        if nid == tank_id:
            return True
        n = net.node_by_id(nid)
        if n is None or is_fire_system_boundary(n):
            return False
        return n.role != NodeRole.fixture

    def bfs(seeds: Iterable[str]) -> dict[str, int]:
        seed_set = set(seeds)
        dist: dict[str, int] = {s: 0 for s in seeds}
        queue = list(seeds)
        i = 0
        while i < len(queue):
            cur = queue[i]
            if cur == tank_id and cur not in seed_set:
                i += 1
                continue
            for e in adj.get(cur, ()):
                o = e.to_id if e.from_id == cur else e.from_id
                if o in dist or not passable(o):
                    continue
                dist[o] = dist[cur] + 1
                queue.append(o)
            i += 1
        return dist

    from_starts = bfs(starts)
    total = from_starts.get(tank_id)
    if total is None:
        return set()
    from_tank = bfs([tank_id])
    out: set[str] = set()
    for e in sys.edges:
        a, b = e.from_id, e.to_id
        for u, v in ((a, b), (b, a)):
            du = from_starts.get(u)
            dv = from_tank.get(v)
            if du is not None and dv is not None and du + 1 + dv == total:
                out.add(e.id)
    return out


@dual_kwargs
def fire_relay_fill_head_m(lift_m: float, friction_m: float) -> float:
    """Backlog Z-2 — head (m) a zone room's pump needs to REFILL the break tank it feeds."""
    return (
        (lift_m if lift_m > 0.0 else 0.0)
        + (friction_m if friction_m > 0.0 else 0.0)
        + _tank_inlet_residual_head_m()
    )


@dual_dataclass
class FireBreakTankRequirement:
    """Backlog Z-2 — what a fire BREAK tank must provide for the relay pump drawing from it."""

    rated_flow: FlowRate
    duration_min: float = k_fire_break_tank_duration_min

    @property
    def volume_litres(self) -> float:
        """Required capacity, litres: Q (L/s) * t (s)."""
        return self.rated_flow.in_liters_per_second * self.duration_min * 60.0

    @property
    def fill_flow(self) -> FlowRate:
        """Required automatic fill flow: at least the draw."""
        return self.rated_flow


# Backlog Z-4 — printed names of a fire ZONE BREAK tank.
k_fire_break_tank_label: str = "Fire break tank"
kFireBreakTankLabel: str = k_fire_break_tank_label

k_fire_break_tank_label_id: str = "Tangki antara kebakaran"
kFireBreakTankLabelId: str = k_fire_break_tank_label_id


def fire_zone_break_tank_ids(zones: Sequence[FireZone]) -> set[str]:
    """Backlog Z-4 — the zone BREAK tanks of zones."""
    return {
        z.fill_tank_id
        for z in zones
        if z.fill_tank_id is not None
        and any(o.suction_tank_id == z.fill_tank_id for o in zones)
    }


export_camel_aliases(globals())
