"""Pure pump-role / standby classification ported from `lib/store/electrical_feed.dart`.

`parallel_fire_pump_roles`, `parallel_standby_pumps`, `pump_leg_ends`,
`duplex_ejector_standbys` and `MepDutyBinding` — the orchestrator needs them to
re-size the fire jockey legs and to expose the duty binding the electrical
sync consumes.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cmp_to_key

from ..network.network import (
    NetEdge,
    NetNode,
    Network,
    NodeRole,
    ServiceType,
    draw_order_compare,
    is_inline_device_component,
    natural_id_compare,
)
from ..sizing.ejector import duplex_ejector_sets
from ..sizing.fire_index_friction import (
    fire_drawn_pump_leg_ends,
    fire_parallel_pump_sets,
    fire_rating_systems,
    fire_transfer_destination_tank,
)


def _is_fire(e: NetEdge) -> bool:
    return e.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler)


@dataclass
class FirePumpRoles:
    standby: set[str] = field(default_factory=set)
    jockey: set[str] = field(default_factory=set)
    assumed_jockey: set[str] = field(default_factory=set)

    @property
    def assumedJockey(self) -> set[str]:
        return self.assumed_jockey


def duplex_ejector_standbys(net: Network, ejectors: Iterable[str]) -> dict[str, str]:
    allowed = set(ejectors)
    out: dict[str, str] = {}
    for st in duplex_ejector_sets(net):
        ranked = sorted(
            leg.pump_id for leg in [st.duty, *st.standby] if leg.pump_id in allowed
        )
        if len(ranked) < 2:
            continue
        for i in ranked[1:]:
            out[i] = ranked[0]
    return out


def pump_leg_ends(
    net: Network, pump_id: str, on_service: Callable[[NetEdge], bool]
) -> tuple[str, str] | None:
    def at(i: str) -> list[NetEdge]:
        return [e for e in net.edges_at(i) if on_service(e)]

    start = at(pump_id)
    if len(start) != 2:
        return None
    ends: list[str] = []
    for first in start:
        prev = pump_id
        edge = first
        seen = {edge.id}
        while True:
            cur = edge.to_id if edge.from_id == prev else edge.from_id
            node = net.node_by_id(cur)
            nxt = at(cur)
            passable = (
                node is not None
                and len(nxt) == 2
                and (node.component is None or is_inline_device_component(node.component))
                and node.role != NodeRole.plant
                and node.role != NodeRole.fixture
            )
            if not passable:
                ends.append(cur)
                break
            onward = next(e for e in nxt if e.id != edge.id)
            if onward.id in seen:
                ends.append(cur)
                break
            seen.add(onward.id)
            prev = cur
            edge = onward
    ends.sort()
    return (ends[0], ends[1])


def parallel_standby_pumps(
    net: Network,
    pumps: Iterable[str],
    *,
    on_service: Callable[[NetEdge], bool],
    bore: Callable[[str], float | None],
    parallel_leg_edge_ids: set[str] | frozenset[str] = frozenset(),
    leg_only: bool = False,
) -> dict[str, str]:
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        r = x
        while r in parent and parent[r] != r:
            r = parent[r]
        return r

    for e in net.edges:
        if not on_service(e):
            continue
        parent.setdefault(e.from_id, e.from_id)
        parent.setdefault(e.to_id, e.to_id)
        a = find(e.from_id)
        b = find(e.to_id)
        if a != b:
            parent[a] = b
    groups: dict[str, list[str]] = {}
    for pid in pumps:
        if pid not in parent:
            continue
        ends = pump_leg_ends(net, pid, on_service)
        key = f"{find(pid)}|{pid}" if ends is None else f"{find(pid)}|{ends[0]}|{ends[1]}"
        groups.setdefault(key, []).append(pid)

    def bore_of(i: str) -> float:
        best = 0.0
        for e in net.edges:
            if not on_service(e) or (e.from_id != i and e.to_id != i):
                continue
            d = bore(e.id) or 0.0
            if d > best:
                best = d
        return best

    def on_leg(i: str) -> bool:
        return any(
            on_service(e)
            and (e.from_id == i or e.to_id == i)
            and e.id in parallel_leg_edge_ids
            for e in net.edges
        )

    def cmp(a: str, b: str) -> int:
        la = 1 if on_leg(a) else 0
        lb = 1 if on_leg(b) else 0
        if la != lb:
            return la - lb
        ba, bb = bore_of(a), bore_of(b)
        if bb != ba:
            return -1 if bb < ba else 1
        return -1 if a < b else (1 if a > b else 0)

    out: dict[str, str] = {}
    for g in groups.values():
        if len(g) < 2:
            continue
        ranked = sorted(g, key=cmp_to_key(cmp))
        duty = ranked[0]
        if leg_only and on_leg(duty):
            continue
        for i in ranked[1:]:
            if leg_only and not on_leg(i):
                continue
            out[i] = duty
    return out


def parallel_fire_pump_roles(
    net: Network,
    fire_pumps: Iterable[str],
    *,
    bore: Callable[[str], float | None],
    parallel_leg_edge_ids: set[str] | frozenset[str] = frozenset(),
    elevation_of: Callable[[NetNode], float] | None = None,
) -> FirePumpRoles:
    fire_pumps = list(fire_pumps)
    elev = elevation_of or (lambda n: float(n.floor_index))
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        r = x
        while r in parent and parent[r] != r:
            r = parent[r]
        return r

    for e in net.edges:
        if not _is_fire(e):
            continue
        parent.setdefault(e.from_id, e.from_id)
        parent.setdefault(e.to_id, e.to_id)
        a = find(e.from_id)
        b = find(e.to_id)
        if a != b:
            parent[a] = b
    groups: dict[str, list[str]] = {}
    for pid in fire_pumps:
        if pid not in parent:
            continue
        groups.setdefault(find(pid), []).append(pid)

    def bore_of(i: str) -> float:
        best = 0.0
        for e in net.edges:
            if not _is_fire(e) or (e.from_id != i and e.to_id != i):
                continue
            d = bore(e.id) or 0.0
            if d > best:
                best = d
        return best

    def on_leg(i: str) -> bool:
        return any(
            _is_fire(e)
            and (e.from_id == i or e.to_id == i)
            and e.id in parallel_leg_edge_ids
            for e in net.edges
        )

    standby: set[str] = set()
    jockey: set[str] = set()
    assumed: set[str] = set()

    def by_draw(a: str, b: str) -> int:
        na = net.node_by_id(a)
        nb = net.node_by_id(b)
        if na is None or nb is None:
            return natural_id_compare(a, b)
        return draw_order_compare(na, nb)

    def rank(a: str, b: str) -> int:
        ba, bb = bore_of(a), bore_of(b)
        if bb != ba:
            return -1 if bb < ba else 1
        la = 1 if on_leg(a) else 0
        lb = 1 if on_leg(b) else 0
        if la != lb:
            return la - lb
        return by_draw(a, b)

    rank_key = cmp_to_key(rank)
    systems = fire_rating_systems(net)
    sets: list[list[str]] = []
    no_jockey: set[int] = set()
    peer_duty_as_standby: dict[int, str] = {}
    system_of_set: dict[int, object] = {}

    for g in groups.values():
        if len(g) < 2:
            continue
        by_system: dict[int, list[str]] = {}
        orphan: list[str] = []
        for pid in g:
            idx = next((k for k, s in enumerate(systems) if pid in s.node_ids), -1)
            if idx < 0:
                orphan.append(pid)
            else:
                by_system.setdefault(idx, []).append(pid)
        if len(orphan) >= 2:
            sets.append(orphan)
        for i, sg in by_system.items():
            if len(sg) < 2:
                continue
            parts = fire_parallel_pump_sets(net, systems[i], sg)
            if not parts:
                continue
            overall_duty = sorted(sg, key=rank_key)[0]
            duty_set = next((p for p in parts if overall_duty in p), parts[0])
            transfer = fire_transfer_destination_tank(net, systems[i], elev) is not None
            for p in parts:
                if p is duty_set or not all(on_leg(x) for x in p):
                    continue
                ranked = sorted(p, key=rank_key)
                standby.add(ranked[0])
                if len(ranked) >= 2:
                    peer = list(ranked)
                    sets.append(peer)
                    system_of_set[id(peer)] = systems[i]
                    peer_duty_as_standby[id(peer)] = ranked[0]
                    if transfer:
                        no_jockey.add(id(peer))
                p.clear()
            kept = [p for p in parts if p]
            sets.extend(kept)
            for p in kept:
                system_of_set[id(p)] = systems[i]
            if transfer:
                for p in kept:
                    no_jockey.add(id(p))

    for g in sets:
        if len(g) < 2:
            continue
        ranked = sorted(g, key=rank_key)
        duty = peer_duty_as_standby.get(id(g), ranked[0])
        if id(g) in peer_duty_as_standby:
            ranked.remove(duty)
            ranked.insert(0, duty)
        rest = ranked[1:]
        duty_bore = bore_of(duty)
        jockey_allowed = id(g) not in no_jockey
        small: set[str] = set()
        if jockey_allowed:
            for i in rest:
                if bore_of(i) < duty_bore - 1e-6:
                    small.add(i)
        candidates = rest
        sys_of = system_of_set.get(id(g))
        if sys_of is not None:
            by_ends: dict[tuple[str, str], list[str]] = {}
            for i in ranked:
                by_ends.setdefault(fire_drawn_pump_leg_ends(net, sys_of, i), []).append(i)
            big = [v for v in by_ends.values() if len(v) >= 3]
            pick = next((v for v in big if duty in v), big[0] if big else [])
            candidates = [i for i in rest if i in pick]
            if pick and duty not in pick:
                lead = sorted(pick, key=rank_key)[0]
                if lead in candidates:
                    candidates.remove(lead)
        if (
            jockey_allowed
            and not small
            and len(g) >= 3
            and candidates
            and id(g) not in peer_duty_as_standby
        ):
            def by_bore(a: str, b: str) -> int:
                ba, bb = bore_of(a), bore_of(b)
                if ba != bb:
                    return -1 if ba < bb else 1
                return by_draw(b, a)

            pick_one = sorted(candidates, key=cmp_to_key(by_bore))[0]
            small.add(pick_one)
            assumed.add(pick_one)
        jockey |= small
        standby |= {i for i in rest if i not in small}
    return FirePumpRoles(standby=standby, jockey=jockey, assumed_jockey=assumed)


@dataclass
class MepDutyBinding:
    fire_pump_node_ids: set[str] = field(default_factory=set)
    supply_pump_node_id: str | None = None
    supply_fan_node_id: str | None = None
    exhaust_fan_node_id: str | None = None
    hw_recirc_pump_node_ids: set[str] = field(default_factory=set)
    fire_standby_pump_node_ids: set[str] = field(default_factory=set)
    fire_jockey_pump_node_ids: set[str] = field(default_factory=set)
    fire_assumed_jockey_pump_node_ids: set[str] = field(default_factory=set)
    supply_standby_pump_node_ids: dict[str, str] = field(default_factory=dict)
    hw_standby_pump_node_ids: set[str] = field(default_factory=set)
    hw_standby_duty_of: dict[str, str] = field(default_factory=dict)
    ejector_standby_pump_node_ids: dict[str, str] = field(default_factory=dict)

    @property
    def standby_pump_node_ids(self) -> set[str]:
        return {
            *self.fire_standby_pump_node_ids,
            *self.supply_standby_pump_node_ids.keys(),
            *self.hw_standby_pump_node_ids,
            *self.ejector_standby_pump_node_ids.keys(),
        }

    def __getattr__(self, name: str):  # camelCase aliases (Dart parity)
        import re

        snake = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
        if snake != name and snake in self.__dataclass_fields__:
            return getattr(self, snake)
        raise AttributeError(name)
