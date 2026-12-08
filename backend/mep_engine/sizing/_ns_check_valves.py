"""Check-valve loop classification, mover/jockey legs, and forest cycle testing.

Ported verbatim from packages/mechx_engine/lib/sizing/network_sizing.dart
(lines 7279-9346).
Re-exported by network_sizing.py.
"""
from __future__ import annotations

import functools
import heapq
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import field

from ..network.network import NetEdge, Network, NodeRole, ServiceType
from ..units import Diameter
from ._ns_roots import _is_fire_service
from ._ns_sanitary_vent import _StandbyLeg
from ._types import DartStrEnum, dual_dataclass, dual_kwargs, export_camel_aliases


class CheckValveAmbiguity(DartStrEnum):
    """Round 27 r5 — how the sizer read a cycle check valve drawn with no direction."""

    closedReturn = "closedReturn"
    plainPipe = "plainPipe"
    standbySet = "standbySet"
    supplyLeg = "supplyLeg"
    drawnAgainstSupplyLeg = "drawnAgainstSupplyLeg"
    envelope = "envelope"
    balanceAgainstPump = "balanceAgainstPump"


@dual_dataclass
class _Cv:
    """A cycle check valve with its oriented legs."""

    id: str
    in_e: NetEdge
    out_e: NetEdge
    up_node: str
    down_node: str


@dual_dataclass
class _MoverLeg:
    """Round 27 r7 / r8 — a mover leg (valved or valveless) on a cycle."""

    valve_ids: list[str]
    edge_ids: list[str]
    from_node_ids: list[str]
    pump_ids: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return "\u0000".join(sorted(self.edge_ids))

    def __hash__(self) -> int:
        return hash(
            (
                tuple(self.valve_ids),
                tuple(self.edge_ids),
                tuple(self.from_node_ids),
                tuple(self.pump_ids),
            )
        )


@dual_dataclass
class _CheckValvePlan:
    """How a looped pressurized component's check valves are treated (Round 13 / 26 / 27)."""

    deferred_edge_ids: set[str] = field(default_factory=set)
    standby_legs: list[_StandbyLeg] = field(default_factory=list)
    return_valve_flow_from: dict[str, str] = field(default_factory=dict)
    feed_valves: list[_Cv] = field(default_factory=list)
    feeds_ring_valve_ids: set[str] = field(default_factory=set)
    return_valves: list[_Cv] = field(default_factory=list)
    ambiguous_valves: dict[str, CheckValveAmbiguity] = field(default_factory=dict)
    mover_legs: list[_MoverLeg] = field(default_factory=list)

    def with_labels(
        self, labels: dict[str, CheckValveAmbiguity]
    ) -> _CheckValvePlan:
        return _CheckValvePlan(
            self.deferred_edge_ids,
            self.standby_legs,
            self.return_valve_flow_from,
            self.feed_valves,
            self.feeds_ring_valve_ids,
            self.return_valves,
            labels,
            self.mover_legs,
        )


def _jockey_leg_edges(net: Network, mover_id: str) -> list[NetEdge]:
    """Round 37 / 64 — the degree-2 fire-pipe leg of a jockey mover in both directions."""
    leg_edges: list[NetEdge] = []
    for start in net.edges_at(mover_id):
        if (
            start.service != ServiceType.fireHydrant
            and start.service != ServiceType.fireSprinkler
        ):
            continue
        here = mover_id
        edge = start
        seen: set[str] = {mover_id}
        while True:
            leg_edges.append(edge)
            nxt = edge.to_id if edge.from_id == here else edge.from_id
            if nxt in seen:
                break
            seen.add(nxt)
            nn = net.node_by_id(nxt)
            onward = [
                e
                for e in net.edges_at(nxt)
                if e.id != edge.id and _is_fire_service(e.service)
            ]
            if nn is None or nn.role == NodeRole.plant or len(onward) != 1:
                break
            here = nxt
            edge = onward[0]
    return leg_edges


_jockeyLegEdges = _jockey_leg_edges


def jockey_leg_edge_ids(net: Network, mover_id: str) -> set[str]:
    """Round 62 — edge ids of a jockey mover's leg."""
    return {e.id for e in _jockey_leg_edges(net, mover_id)}


def _cmp_str(a: str, b: str) -> int:
    return -1 if a < b else (1 if a > b else 0)


def _cmp_float(a: float, b: float) -> int:
    if a == b:
        return 0
    return -1 if a < b else 1


@dual_kwargs
def _classify_loop_check_valves(
    *,
    component_edges: Sequence[NetEdge],
    root: str,
    is_check_valve: Callable[[str], bool],
    is_mover: Callable[[str], bool] | None = None,
    is_demand: Callable[[str], bool] | None = None,
    closed_mover_legs: set[str] | frozenset[str] = frozenset(),
    return_chain_envelope: bool = False,
    return_chain_keys_out: set[str] | None = None,
    jockey_mover_ids: set[str] | frozenset[str] = frozenset(),
    leg_size_overrides: Mapping[str, Diameter] | None = None,
    node_order: Callable[[str, str], int] | None = None,
    ignore_drawn_mover_direction: bool = False,
    disagreeing_set_movers_out: set[str] | None = None,
    orient_disagreeing_sets: bool = True,
    skip_root_ended_sets: bool = False,
) -> list[_CheckValvePlan]:
    """Classify the cycle check valves and mover legs of a looped pressurized component."""
    overrides_map = leg_size_overrides or {}

    def order(a: str, b: str) -> int:
        o = node_order(a, b) if node_order is not None else 0
        return o if o != 0 else _cmp_str(a, b)

    def leg_bore_mm(edge_ids: Iterable[str]) -> float:
        best = math.inf
        for eid in edge_ids:
            d = overrides_map.get(eid)
            if d is not None and d.in_millimeters < best:
                best = d.in_millimeters
        return best

    adj: dict[str, list[NetEdge]] = {}
    for e in component_edges:
        adj.setdefault(e.from_id, []).append(e)
        adj.setdefault(e.to_id, []).append(e)

    def other(e: NetEdge, n: str) -> str:
        return e.to_id if e.from_id == n else e.from_id

    def connected_without(a: str, b: str, blocked_node: str) -> bool:
        seen: set[str] = {a}
        stack: list[str] = [a]
        while stack:
            n = stack.pop()
            if n == b:
                return True
            for e in adj.get(n, ()):
                m = other(e, n)
                if m == blocked_node or m in seen:
                    continue
                seen.add(m)
                stack.append(m)
        return False

    # Cycle check valves (degree 2, on a cycle).
    cv_ids = sorted(n for n in adj.keys() if is_check_valve(n))
    cycle_valves: list[str] = []
    for vid in cv_ids:
        es = adj[vid]
        if len(es) != 2:
            continue
        a, b = other(es[0], vid), other(es[1], vid)
        if not connected_without(a, b, vid):
            continue
        cycle_valves.append(vid)

    # Hop distance from the root with EVERY cycle check valve's edges cut.
    cut: set[str] = {e.id for vid in cycle_valves for e in adj[vid]}
    dist: dict[str, int] = {root: 0}
    queue: list[str] = [root]
    qi = 0
    while qi < len(queue):
        n = queue[qi]
        qi += 1
        for e in adj.get(n, ()):
            if e.id in cut:
                continue
            m = other(e, n)
            if m in dist:
                continue
            dist[m] = dist[n] + 1
            queue.append(m)

    # Unreached regions with all cycle valves cut.
    region: dict[str, int] = {}
    region_count = 0
    for start in adj.keys():
        if start in dist or start in region:
            continue
        rid = region_count
        region_count += 1
        region[start] = rid
        st: list[str] = [start]
        while st:
            n = st.pop()
            for e in adj.get(n, ()):
                if e.id in cut:
                    continue
                m = other(e, n)
                if m in dist or m in region:
                    continue
                region[m] = rid
                st.append(m)

    def hops_from(
        start: str,
        *,
        cut_e: set[str] | frozenset[str] = frozenset(),
        blocked: set[str] | frozenset[str] = frozenset(),
    ) -> dict[str, int]:
        d: dict[str, int] = {start: 0}
        q: list[str] = [start]
        idx = 0
        while idx < len(q):
            n = q[idx]
            idx += 1
            for e in adj.get(n, ()):
                if e.id in cut_e:
                    continue
                m = other(e, n)
                if m in blocked or m in d:
                    continue
                d[m] = d[n] + 1
                q.append(m)
        return d

    def strictly_off_draw_off_paths(
        a: str,
        b: str,
        d0: Mapping[str, int],
        hops: Callable[[str], Mapping[str, int]],
    ) -> bool:
        if is_demand is None:
            return False
        da, db = hops(a), hops(b)
        any_demand = False
        for x, dx in d0.items():
            if x == root or not is_demand(x):
                continue
            any_demand = True
            via_ab = None if x not in db else d0[a] + 2 + db[x]
            via_ba = None if x not in da else d0[b] + 2 + da[x]
            candidates_via = [v for v in (via_ab, via_ba) if v is not None]
            via = min(candidates_via) if candidates_via else None
            if via is not None and via <= dx:
                return False
        return any_demand

    # Round 27 r5 — BEND-FREE metric.
    def bend(n: str) -> bool:
        return (
            n != root
            and len(adj.get(n, ())) == 2
            and not is_check_valve(n)
            and not (is_demand is not None and is_demand(n))
            and not (is_mover is not None and is_mover(n))
        )

    def bend_weight(e: NetEdge) -> int:
        return (0 if bend(e.from_id) else 1) + (0 if bend(e.to_id) else 1)

    # Round 28 — priority-queue Dijkstra settled in (distance, node_id) order, memoised.
    dist_memo: dict[str, dict[str, float]] = {}

    def dist_from(
        start: str,
        blocked: set[str] | frozenset[str],
        *,
        bend_free: bool = False,
    ) -> dict[str, float]:
        memo_key = f"{start}\u0001{bend_free}\u0001" + "\u0000".join(sorted(blocked))
        hit = dist_memo.get(memo_key)
        if hit is not None:
            return hit
        d: dict[str, float] = {start: 0.0}
        done: set[str] = set()
        pq: list[tuple[float, str]] = [(0.0, start)]
        while pq:
            _top_d, best = heapq.heappop(pq)
            if best in done:
                continue
            done.add(best)
            for e in adj.get(best, ()):
                m = other(e, best)
                if m in blocked or m in done:
                    continue
                nd = d[best] + (float(bend_weight(e)) if bend_free else 1.0)
                old = d.get(m)
                if old is None or nd < old:
                    d[m] = nd
                    heapq.heappush(pq, (nd, m))
        dist_memo[memo_key] = d
        return d

    reach_memo: dict[str, set[str]] = {}

    def reachable_without(blocked: set[str] | frozenset[str]) -> set[str]:
        memo_key = "\u0000".join(sorted(blocked))
        hit = reach_memo.get(memo_key)
        if hit is not None:
            return hit
        seen: set[str] = {root}
        q: list[str] = [root]
        idx = 0
        while idx < len(q):
            cur = q[idx]
            idx += 1
            for e in adj.get(cur, ()):
                m = other(e, cur)
                if m in blocked or m in seen:
                    continue
                seen.add(m)
                q.append(m)
        reach_memo[memo_key] = seen
        return seen

    def dist_without(blocked: set[str] | frozenset[str]) -> dict[str, float]:
        return dist_from(root, blocked)

    def oriented(vid: str, inlet: int) -> _Cv:
        es = adj[vid]
        in_e, out_e = es[inlet], es[1 - inlet]
        return _Cv(
            id=vid,
            in_e=in_e,
            out_e=out_e,
            up_node=other(in_e, vid),
            down_node=other(out_e, vid),
        )

    def topological_inlet(vid: str) -> int | None:
        es = adj[vid]
        a, b = other(es[0], vid), other(es[1], vid)
        ra, rb = (a in dist), (b in dist)
        if ra != rb:
            return 0 if ra else 1
        if (
            ra
            and dist[a] != dist[b]
            and strictly_off_draw_off_paths(
                a, b, dist, lambda n: hops_from(n, cut_e=cut)
            )
        ):
            return 0 if dist[a] > dist[b] else 1
        if is_mover is not None and is_mover(a) != is_mover(b):
            return 0 if is_mover(a) else 1
        return None

    def past_bends(frm: str, via: NetEdge) -> str:
        node = other(via, frm)
        edge = via
        seen: set[str] = {frm}
        while bend(node) and node not in seen:
            seen.add(node)
            edge = next(e for e in adj[node] if e.id != edge.id)
            node = other(edge, node)
        return node

    def is_return_valve(c: _Cv) -> bool:
        d = dist_from(root, {c.id}, bend_free=True)
        du = d.get(past_bends(c.id, c.in_e))
        dd = d.get(past_bends(c.id, c.out_e))
        if du is None or dd is None:
            return False
        return dd < du - 1e-9

    def disconnects_demand(blocked: set[str] | frozenset[str]) -> bool:
        if not blocked:
            return False
        d = reachable_without(blocked)
        for n in adj.keys():
            if n in blocked or n == root:
                continue
            demand = True if is_demand is None else is_demand(n)
            if demand and n not in d:
                return True
        return False

    def leg_end(frm: str, via: NetEdge) -> str:
        node = other(via, frm)
        edge = via
        seen: set[str] = {frm}
        while node not in seen:
            seen.add(node)
            es = adj[node]
            if node == root or len(es) != 2 or is_check_valve(node):
                break
            edge = next(e for e in es if e.id != edge.id)
            node = other(edge, node)
        return node

    def leg_has_mover(c: _Cv) -> bool:
        if is_mover is None:
            return False
        for via in (c.in_e, c.out_e):
            node = other(via, c.id)
            edge = via
            seen: set[str] = {c.id}
            while node not in seen:
                seen.add(node)
                if is_mover(node):
                    return True
                es = adj[node]
                if node == root or len(es) != 2 or is_check_valve(node):
                    break
                edge = next(e for e in es if e.id != edge.id)
                node = other(edge, node)
        return False

    # Rule 1 — drawn inlet vs ambiguously drawn valves.
    drawn_inlet: dict[str, int] = {}
    ambiguous: list[str] = []
    for vid in cycle_valves:
        es = adj[vid]
        ins = [i for i in range(2) if es[i].to_id == vid]
        if len(ins) == 1:
            drawn_inlet[vid] = ins[0]
        else:
            ambiguous.append(vid)

    # ── Round 27 r7 — ORIENTATION PRECEDENCE ──

    def walk(frm: str, via: NetEdge) -> tuple[list[str], list[NetEdge]]:
        nodes_out: list[str] = []
        edges_out: list[NetEdge] = []
        node = other(via, frm)
        edge = via
        seen: set[str] = {frm}
        while True:
            nodes_out.append(node)
            edges_out.append(edge)
            if node in seen:
                break
            seen.add(node)
            es = adj[node]
            if node == root or len(es) != 2:
                break
            edge = next(e for e in es if e.id != edge.id)
            node = other(edge, node)
        return (nodes_out, edges_out)

    def side_toward(v: str, n: str) -> int:
        es = adj[v]
        return 0 if other(es[0], v) == n else 1

    fixed_inlet: dict[str, int] = {}
    fixed_return: dict[str, int] = {}
    label_override: dict[str, CheckValveAmbiguity] = {}
    mover_legs_by_key: dict[str, _MoverLeg] = {}

    # (2) MOVER legs on cycle check valves.
    if is_mover is not None:
        for vid in cycle_valves:
            es = adj[vid]
            sides = [walk(vid, es[0]), walk(vid, es[1])]

            def mover_on(
                s_idx: int,
                _sides: list[tuple[list[str], list[NetEdge]]] = sides,
            ) -> bool:
                return any(
                    n != root and is_mover(n) for n in _sides[s_idx][0][:-1]
                )

            m0, m1 = mover_on(0), mover_on(1)
            if not m0 and not m1:
                continue

            def pump_inlet(
                _sides: list[tuple[list[str], list[NetEdge]]] = sides,
            ) -> int | None:
                inlet_pick: int | None = None
                for s_idx in range(2):
                    ns, eds = _sides[s_idx]
                    for i in range(len(ns) - 1):
                        n = ns[i]
                        if n == root or not is_mover(n):
                            continue
                        ea = eds[i]
                        eb = eds[i + 1]
                        cand: int | None = None
                        if ea.to_id == n and eb.from_id == n:
                            cand = 1 - s_idx
                        if ea.from_id == n and eb.to_id == n:
                            cand = s_idx
                        if cand is None or (
                            inlet_pick is not None and inlet_pick != cand
                        ):
                            return None
                        inlet_pick = cand
                return inlet_pick

            root_side: int | None = None
            r0 = sides[0][0][-1] == root
            r1 = sides[1][0][-1] == root
            if r0 != r1:
                root_side = 0 if r0 else 1

            pump = None if ignore_drawn_mover_direction else pump_inlet()
            drawn = drawn_inlet.get(vid)
            inlet: int | None = None
            ret = False
            if pump is not None:
                inlet = pump
                ret = root_side is not None and inlet != root_side
            elif root_side is not None:
                inlet = root_side
            else:
                interior_set: set[str] = {
                    vid,
                    *(n for s_nodes, _s_edges in sides for n in s_nodes[:-1]),
                }
                h = dist_from(root, interior_set, bend_free=True)
                hx = h.get(sides[0][0][-1])
                hy = h.get(sides[1][0][-1])
                if hx is not None and hy is not None and abs(hx - hy) > 1e-9:
                    inlet = 0 if hx < hy else 1
                elif drawn is not None:
                    inlet = drawn
                elif m0 != m1:
                    inlet = 0 if m0 else 1

            if inlet is None:
                continue
            if ret:
                fixed_return[vid] = inlet
            else:
                fixed_inlet[vid] = inlet
            if drawn is not None and drawn != inlet:
                label_override[vid] = CheckValveAmbiguity.drawnAgainstSupplyLeg
            elif drawn is None:
                label_override[vid] = (
                    CheckValveAmbiguity.closedReturn
                    if ret
                    else CheckValveAmbiguity.supplyLeg
                )
            if ret:
                continue

            up_nodes, up_edges = sides[inlet]
            dn_nodes, dn_edges = sides[1 - inlet]
            leg_edges: list[str] = []
            leg_from: list[str] = []
            for i in range(len(up_edges) - 1, -1, -1):
                leg_edges.append(up_edges[i].id)
                leg_from.append(up_nodes[i])
            for i in range(len(dn_edges)):
                leg_edges.append(dn_edges[i].id)
                leg_from.append(vid if i == 0 else dn_nodes[i - 1])
            key = "\u0000".join(sorted(leg_edges))
            prev = mover_legs_by_key.get(key)
            mover_legs_by_key[key] = _MoverLeg(
                sorted([*(prev.valve_ids if prev is not None else ()), vid]),
                prev.edge_ids if prev is not None else leg_edges,
                prev.from_node_ids if prev is not None else leg_from,
            )

    # Round 27 r8 — closed valved mover legs.
    for key in list(mover_legs_by_key.keys()):
        if key not in closed_mover_legs:
            continue
        for v in mover_legs_by_key[key].valve_ids:
            inlet_removed = fixed_inlet.pop(v, None)
            if inlet_removed is not None:
                fixed_return[v] = inlet_removed
        mover_legs_by_key.pop(key, None)

    mover_legs = sorted(
        mover_legs_by_key.values(), key=lambda l: l.valve_ids[0]
    )

    # ── Round 27 r8 — VALVELESS MOVER LEGS ──
    def connected_avoiding(a: str, b: str, blocked: set[str]) -> bool:
        seen: set[str] = {a}
        stack: list[str] = [a]
        while stack:
            n = stack.pop()
            if n == b:
                return True
            for e in adj.get(n, ()):
                m = other(e, n)
                if m in blocked or m in seen:
                    continue
                seen.add(m)
                stack.append(m)
        return False

    def valveless_chain(
        p: str,
    ) -> tuple[list[str], list[NetEdge], list[str], int | None] | None:
        assert is_mover is not None
        if p == root or not is_mover(p) or len(adj[p]) != 2:
            return None
        es = adj[p]
        s0_nodes, s0_edges = walk(p, es[0])
        s1_nodes, s1_edges = walk(p, es[1])
        ns = [*reversed(s0_nodes), p, *s1_nodes]
        eds = [*reversed(s0_edges), *s1_edges]
        interior = ns[1:-1]
        if any(is_check_valve(x) for x in interior):
            return None
        end0, end1 = ns[0], ns[-1]
        interior_set = set(interior)
        if end0 == end1 or len(interior_set) != len(interior):
            return None
        if not connected_avoiding(end0, end1, interior_set):
            return None
        dir_val: int | None = None
        for i in range(1, len(ns) - 1):
            n = ns[i]
            if not is_mover(n):
                continue
            ea, eb = eds[i - 1], eds[i]
            if ea.to_id == n and eb.from_id == n:
                d_step = 1
            elif ea.from_id == n and eb.to_id == n:
                d_step = -1
            else:
                d_step = 0
            if d_step == 0:
                continue
            if dir_val is not None and dir_val != d_step:
                return (ns, eds, interior, None)
            dir_val = d_step
        return (ns, eds, interior, 0 if dir_val is None else dir_val)

    def ends_key_of(a: str, b: str) -> str:
        return f"{a}\u0000{b}" if a <= b else f"{b}\u0000{a}"

    # Round 69 / 70 — disagreeing parallel sets of valveless mover legs.
    disagreeing_ends: set[str] = set()
    if is_mover is not None and orient_disagreeing_sets:
        dirs_by_ends: dict[str, set[int]] = {}
        for p in sorted(adj.keys()):
            c = valveless_chain(p)
            if c is None:
                continue
            c_ns, _c_eds, c_interior, d_dir = c
            if d_dir is None:
                continue
            a, b = c_ns[0], c_ns[-1]
            if skip_root_ended_sets and (a == root or b == root):
                continue
            if d_dir == 0:
                if a == root:
                    d_dir = 1
                elif b == root:
                    d_dir = -1
                else:
                    h = dist_from(root, set(c_interior), bend_free=True)
                    h0, h1 = h.get(a), h.get(b)
                    if h0 is not None and (h1 is None or h0 < h1 - 1e-9):
                        d_dir = 1
                    elif h1 is not None and (h0 is None or h1 < h0 - 1e-9):
                        d_dir = -1
                    else:
                        continue
            dirs_by_ends.setdefault(ends_key_of(a, b), set()).add(
                d_dir if a <= b else -d_dir
            )
        for e_key, e_dirs in dirs_by_ends.items():
            if len(e_dirs) > 1:
                disagreeing_ends.add(e_key)
        if disagreeing_set_movers_out is not None and disagreeing_ends:
            for p in sorted(adj.keys()):
                c = valveless_chain(p)
                if c is None or c[3] is None:
                    continue
                if ends_key_of(c[0][0], c[0][-1]) not in disagreeing_ends:
                    continue
                disagreeing_set_movers_out.add(p)

    valveless_by_key: dict[str, _MoverLeg] = {}
    if is_mover is not None:
        for p in sorted(adj.keys()):
            chain = valveless_chain(p)
            if chain is None:
                continue
            ns, eds, interior, drawn_dir = chain
            end0, end1 = ns[0], ns[-1]
            if drawn_dir is None:
                continue
            dir_pick: int | None = (
                None
                if (
                    ignore_drawn_mover_direction
                    or drawn_dir == 0
                    or ends_key_of(end0, end1) in disagreeing_ends
                )
                else drawn_dir
            )
            if dir_pick is None:
                if end0 == root:
                    dir_pick = 1
                elif end1 == root:
                    dir_pick = -1
                else:
                    h = dist_from(root, set(interior), bend_free=True)
                    h0, h1 = h.get(end0), h.get(end1)
                    if h0 is not None and (h1 is None or h0 < h1 - 1e-9):
                        dir_pick = 1
                    elif h1 is not None and (h0 is None or h1 < h0 - 1e-9):
                        dir_pick = -1
            if dir_pick is None:
                continue
            leg_edges_v: list[str] = []
            leg_from_v: list[str] = []
            if dir_pick == 1:
                for i in range(len(eds)):
                    leg_edges_v.append(eds[i].id)
                    leg_from_v.append(ns[i])
            else:
                for i in range(len(eds) - 1, -1, -1):
                    leg_edges_v.append(eds[i].id)
                    leg_from_v.append(ns[i + 1])
            leg = _MoverLeg(
                [],
                leg_edges_v,
                leg_from_v,
                sorted(n for n in interior if is_mover(n)),
            )
            valveless_by_key.setdefault(leg.key, leg)

    if not cycle_valves and not valveless_by_key:
        return [_CheckValvePlan(set(), [])]

    def leg_destination(l: _MoverLeg) -> str:
        last_node = l.from_node_ids[-1]
        last_eid = l.edge_ids[-1]
        last_edge = next(e for e in adj[last_node] if e.id == last_eid)
        return other(last_edge, last_node)

    # Round 28 (residuals-3) — pump-free, valveless root chain fed only by circulators.
    valveless_leg_by_edge: dict[str, _MoverLeg] = {
        eid: l for l in valveless_by_key.values() for eid in l.edge_ids
    }
    return_fed_chain_keys: set[str] = set()
    return_fed_pumps: set[str] = set()
    for e in adj.get(root, ()):
        ch_nodes, ch_edges = walk(root, e)
        end = ch_nodes[-1]
        if end == root:
            continue
        interior = ch_nodes[:-1]
        if any(
            is_check_valve(n) or (is_mover is not None and is_mover(n))
            for n in interior
        ):
            continue
        last = ch_edges[-1]
        others = [x for x in adj.get(end, ()) if x.id != last.id]
        if not others:
            continue
        feeders: list[_MoverLeg] = []
        all_movers = True
        for x in others:
            l = valveless_leg_by_edge.get(x.id)
            if l is None or leg_destination(l) != end:
                all_movers = False
                break
            feeders.append(l)
        if not all_movers:
            continue
        return_fed_chain_keys.add("\u0000".join(sorted(x.id for x in ch_edges)))
        for l in feeders:
            return_fed_pumps.update(l.pump_ids)

    valveless_return_pumps: set[str] = {
        *(
            p
            for l in valveless_by_key.values()
            if leg_destination(l) == root
            for p in l.pump_ids
        ),
        *return_fed_pumps,
    }

    # Scenario (a) — closed valveless legs -> pseudo return valve at first pump.
    pseudo_returns: list[_Cv] = []
    closed_valveless_keys: set[str] = set()
    for l in sorted(valveless_by_key.values(), key=lambda x: x.pump_ids[0]):
        if l.key not in closed_mover_legs:
            continue
        closed_valveless_keys.add(l.key)
        p = l.pump_ids[0]
        i = l.from_node_ids.index(p) - 1
        in_e = next(e for e in adj[p] if e.id == l.edge_ids[i])
        out_e = next(e for e in adj[p] if e.id == l.edge_ids[i + 1])
        pseudo_returns.append(
            _Cv(
                id=p,
                in_e=in_e,
                out_e=out_e,
                up_node=l.from_node_ids[i],
                down_node=other(out_e, p),
            )
        )

    # Round 28 (residuals-2) — hot-water recirculation return chain envelope.
    closed_chain_keys: set[str] = set()
    if return_chain_envelope:
        discharges: set[str] = {
            l.edge_ids[0]
            for l in (*mover_legs, *valveless_by_key.values())
            if l.from_node_ids and l.from_node_ids[0] == root
        }
        if discharges:
            for e in adj.get(root, ()):
                if e.id in discharges:
                    continue
                ch_nodes, ch_edges = walk(root, e)
                if ch_nodes[-1] == root or len(ch_edges) < 2:
                    continue
                interior = ch_nodes[:-1]
                if any(
                    is_check_valve(n)
                    or (is_mover is not None and is_mover(n))
                    or (is_demand is not None and is_demand(n))
                    for n in interior
                ):
                    continue
                key = "\u0000".join(sorted(x.id for x in ch_edges))
                if key in return_fed_chain_keys:
                    continue
                if return_chain_keys_out is not None:
                    return_chain_keys_out.add(key)
                if key not in closed_mover_legs:
                    continue
                closed_chain_keys.add(key)
                n1 = ch_nodes[0]
                pseudo_returns.append(
                    _Cv(
                        id=n1,
                        in_e=ch_edges[1],
                        out_e=ch_edges[0],
                        up_node=ch_nodes[1],
                        down_node=root,
                    )
                )

    pseudo_ids: set[str] = {c.id for c in pseudo_returns}
    open_mover_legs: list[_MoverLeg] = [
        *mover_legs,
        *(
            l
            for l in sorted(
                valveless_by_key.values(), key=lambda x: x.pump_ids[0]
            )
            if l.key not in closed_valveless_keys
        ),
    ]
    closing_legs = bool(closed_mover_legs)

    # Round 28 / 36 / 37 — valveless & mixed / multi-valve parallel sets.
    valveless_standby: list[_StandbyLeg] = []
    valveless_standby_deferred: set[str] = set()
    mixed_set_valve_ids: set[str] = set()

    def leg_pumps(l: _MoverLeg) -> list[str]:
        if l.pump_ids:
            return l.pump_ids
        pumps = [
            n
            for n in l.from_node_ids[1:]
            if n != root and (is_mover is not None and is_mover(n))
        ]
        pumps.sort(key=functools.cmp_to_key(order))
        return pumps

    def pump_pipes(l: _MoverLeg) -> tuple[str, str]:
        p = leg_pumps(l)[0]
        i = l.from_node_ids.index(p)
        return (l.edge_ids[i - 1], l.edge_ids[i])

    sets: dict[str, list[_MoverLeg]] = {}
    for l in (
        *(
            x
            for x in valveless_by_key.values()
            if x.key not in closed_valveless_keys
        ),
        *(x for x in mover_legs if leg_pumps(x)),
    ):
        dest = leg_destination(l)
        if dest == root:
            continue
        sets.setdefault(f"{l.from_node_ids[0]}\u0000{dest}", []).append(l)

    def _group_cmp(a: _MoverLeg, b: _MoverLeg) -> int:
        pa, pb = leg_pumps(a), leg_pumps(b)
        ja = 1 if any(p in jockey_mover_ids for p in pa) else 0
        jb = 1 if any(p in jockey_mover_ids for p in pb) else 0
        if ja != jb:
            return ja - jb
        bore = _cmp_float(leg_bore_mm(b.edge_ids), leg_bore_mm(a.edge_ids))
        if bore != 0:
            return bore
        return order(pa[0], pb[0])

    for key in sorted(sets.keys()):
        group = sets[key]
        group.sort(key=functools.cmp_to_key(_group_cmp))
        if len(group) < 2:
            continue
        valved = sum(1 for l in group if l.valve_ids)
        if valved == len(group) and all(len(l.valve_ids) == 1 for l in group):
            continue
        for l in group:
            mixed_set_valve_ids.update(l.valve_ids)
        d_in, d_out = pump_pipes(group[0])
        for l in group[1:]:
            s_in, s_out = pump_pipes(l)
            valveless_standby_deferred.add(s_in)
            valveless_standby_deferred.add(s_out)
            valveless_standby.append(
                _StandbyLeg(l.edge_ids, l.from_node_ids, [d_in, d_out])
            )

    # Rule 3(1) — ambiguous valve in a parallel set onto one header.
    parallel_inlet: dict[str, int] = {}
    for vid in ambiguous:
        es = adj[vid]
        x0, x1 = leg_end(vid, es[0]), leg_end(vid, es[1])
        if x0 == x1:
            continue
        partners: list[str] = []
        for w in cycle_valves:
            if w == vid:
                continue
            ws = adj[w]
            y0, y1 = leg_end(w, ws[0]), leg_end(w, ws[1])
            if (y0 == x0 and y1 == x1) or (y0 == x1 and y1 == x0):
                partners.append(w)
        if not partners:
            continue
        inlet_p: int | None = None
        contradictory = False
        for w in partners:
            wi = drawn_inlet.get(w)
            if wi is None:
                continue
            cand = 0 if leg_end(w, adj[w][wi]) == x0 else 1
            if inlet_p is not None and inlet_p != cand:
                contradictory = True
            inlet_p = cand
        if contradictory:
            continue
        if inlet_p is None:
            inlet_p = fixed_inlet.get(vid)
        if inlet_p is None:
            r0, r1 = (x0 in dist), (x1 in dist)
            if r0 != r1:
                inlet_p = 0 if r0 else 1
        if inlet_p is not None:
            parallel_inlet[vid] = inlet_p

    # (3) ROOT chains: structural cues only.
    cycle_valves_set = set(cycle_valves)
    undecided: list[dict[str, int]] = []
    candidates_count = 0
    drawn_only = 0
    for e in adj.get(root, ()):
        ch_nodes, ch_edges = walk(root, e)
        if ch_nodes[-1] == root:
            continue
        valves: dict[str, int] = {
            ch_nodes[i]: side_toward(
                ch_nodes[i], root if i == 0 else ch_nodes[i - 1]
            )
            for i in range(len(ch_nodes) - 1)
            if ch_nodes[i] in cycle_valves_set
        }
        if any(v in fixed_return for v in valves.keys()):
            continue
        if not valves:
            chain_key = "\u0000".join(sorted(x.id for x in ch_edges))
            if chain_key in return_fed_chain_keys or chain_key in closed_chain_keys:
                continue
            vl = valveless_by_key.get(chain_key)
            if vl is not None and (
                vl.key in closed_valveless_keys or leg_destination(vl) == root
            ):
                continue
        toward = False
        away = False
        mover_flag = False
        for v, rs in valves.items():
            if v in fixed_inlet:
                away = True
                mover_flag = True
                continue
            d_inlet = drawn_inlet.get(v)
            if d_inlet is None:
                continue
            if d_inlet == rs:
                away = True
            else:
                toward = True
        if toward:
            continue
        candidates_count += 1
        if away and not mover_flag:
            drawn_only += 1
        amb: dict[str, int] = {
            v: rs
            for v, rs in valves.items()
            if v not in drawn_inlet
            and v not in fixed_inlet
            and v not in parallel_inlet
        }
        if not amb:
            continue
        if away:
            for v, rs in amb.items():
                fixed_inlet[v] = rs
                label_override[v] = CheckValveAmbiguity.supplyLeg
        else:
            undecided.append(amb)

    # (4) The ENVELOPE.
    scenarios: list[tuple[dict[str, int], dict[str, int]]] = []
    if len(undecided) == 1 and candidates_count == 1:
        for v, rs in undecided[0].items():
            fixed_inlet[v] = rs
            label_override[v] = CheckValveAmbiguity.supplyLeg
    elif undecided and len(undecided) + drawn_only >= 2:
        for u in range(len(undecided)):
            closed_map: dict[str, int] = {}
            for w in range(len(undecided)):
                if w != u:
                    for v, rs in undecided[w].items():
                        closed_map[v] = 1 - rs
            scenarios.append((undecided[u], closed_map))
        if drawn_only > 0:
            all_closed: dict[str, int] = {
                v: 1 - rs for m in undecided for v, rs in m.items()
            }
            scenarios.append(({}, all_closed))
        if len(scenarios) > 4:
            scenarios.clear()

    envelope_valves: set[str] = (
        {v for m in undecided for v in m.keys()} if scenarios else set()
    )

    def closed_return(vid: str) -> _Cv:
        es = adj[vid]
        a, b = other(es[0], vid), other(es[1], vid)
        d = dist_without({vid})
        da, db = d.get(a), d.get(b)
        if da is not None and db is not None and abs(da - db) > 1e-9:
            return oriented(vid, 0 if da > db else 1)
        h = hops_from(root, blocked={vid})
        ha, hb = h.get(a), h.get(b)
        if ha is not None and hb is not None and ha != hb:
            return oriented(vid, 0 if ha > hb else 1)
        return oriented(vid, 0 if a > b else 1)

    def build(
        parallel_amb: set[str],
        s_feeds: Mapping[str, int] | None = None,
        s_closed: Mapping[str, int] | None = None,
    ) -> tuple[_CheckValvePlan | None, set[str]]:
        sf = s_feeds or {}
        sc = s_closed or {}

        def labels(
            *,
            closed_set: set[str] | frozenset[str] = frozenset(),
            standby_set: set[str] | frozenset[str] = frozenset(),
        ) -> dict[str, CheckValveAmbiguity]:
            out_labels: dict[str, CheckValveAmbiguity] = {}
            for vid in ambiguous:
                if vid in standby_set:
                    out_labels[vid] = CheckValveAmbiguity.standbySet
                elif vid in envelope_valves:
                    out_labels[vid] = CheckValveAmbiguity.envelope
                elif vid in closed_set:
                    out_labels[vid] = CheckValveAmbiguity.closedReturn
                else:
                    ov = label_override.get(vid)
                    if ov is not None:
                        out_labels[vid] = ov
                    elif vid in sf:
                        out_labels[vid] = CheckValveAmbiguity.supplyLeg
                    else:
                        out_labels[vid] = CheckValveAmbiguity.plainPipe
            for vid, lbl in label_override.items():
                if lbl == CheckValveAmbiguity.drawnAgainstSupplyLeg:
                    out_labels[vid] = lbl
            return out_labels

        undecidable = _CheckValvePlan(
            set(),
            [],
            {},
            [],
            set(),
            [],
            labels(),
            open_mover_legs,
        )

        cvs: list[_Cv] = []
        for vid in cycle_valves:
            if vid in parallel_amb:
                cvs.append(oriented(vid, parallel_inlet[vid]))
            elif vid in fixed_inlet:
                cvs.append(oriented(vid, fixed_inlet[vid]))
            elif vid in fixed_return:
                cvs.append(oriented(vid, fixed_return[vid]))
            elif vid in sf:
                cvs.append(oriented(vid, sf[vid]))
            elif vid in sc:
                cvs.append(oriented(vid, sc[vid]))
            elif vid in drawn_inlet:
                cvs.append(oriented(vid, drawn_inlet[vid]))

        def fixed_feed(vid: str) -> bool:
            return vid in parallel_amb or vid in fixed_inlet or vid in sf

        def fixed_ret(vid: str) -> bool:
            return vid in fixed_return or vid in sc

        def rule2() -> set[str]:
            return {
                *(
                    c.id
                    for c in cvs
                    if fixed_ret(c.id) or (not fixed_feed(c.id) and is_return_valve(c))
                ),
                *pseudo_ids,
            }

        if closing_legs and disconnects_demand(
            {*fixed_return.keys(), *sc.keys(), *pseudo_ids}
        ):
            return (None, parallel_amb)

        return_ids = rule2()

        if disconnects_demand(return_ids):
            if sc and disconnects_demand({*fixed_return.keys(), *sc.keys()}):
                return (None, parallel_amb)
            for idx_cv, c in enumerate(cvs):
                if c.id not in return_ids or fixed_ret(c.id):
                    continue
                inlet_top = topological_inlet(c.id)
                if inlet_top is None:
                    continue
                cvs[idx_cv] = oriented(c.id, inlet_top)
            return_ids = rule2()
            if disconnects_demand(return_ids):
                if sc:
                    return (None, parallel_amb)
                return (undecidable, parallel_amb)

        # Rule 3(2)/(3) — closed returns unless disconnecting demand.
        closed: set[str] = {
            vid
            for vid in ambiguous
            if not fixed_feed(vid)
            and not fixed_ret(vid)
            and not disconnects_demand({*return_ids, vid})
        }
        while closed and disconnects_demand({*return_ids, *closed}):
            reopen: set[str] = {
                v
                for v in closed
                if not disconnects_demand(({*return_ids, *closed}) - {v})
            }
            closed = set() if not reopen else (closed - reopen)

        for vid in ambiguous:
            if vid in closed:
                cvs.append(closed_return(vid))
        cvs.sort(key=lambda c: c.id)
        return_ids = {*return_ids, *closed}
        closed = {*closed, *sc.keys(), *pseudo_ids}

        rets: list[_Cv] = [
            *(c for c in cvs if c.id in return_ids),
            *pseudo_returns,
        ]
        feeds: list[_Cv] = [c for c in cvs if c.id not in return_ids]

        feed_in_e: dict[str, str] = {c.in_e.id: c.up_node for c in feeds}
        feed_out_e: dict[str, str] = {c.out_e.id: c.id for c in feeds}

        def passable(e: NetEdge, frm: str) -> bool:
            return (
                feed_in_e.get(e.id, frm) == frm
                and feed_out_e.get(e.id, frm) == frm
            )

        def return_plan(
            d_map: Mapping[str, int],
            cut_e: set[str],
            rets_list: list[_Cv],
        ) -> _CheckValvePlan:
            cut_edges: set[str] = set(cut_e)
            supply_edges: set[str] = set()
            if is_demand is not None:
                visited: set[str] = set()
                stack: list[str] = [n for n in d_map.keys() if is_demand(n)]
                while stack:
                    n = stack.pop()
                    if n in visited:
                        continue
                    visited.add(n)
                    dn_val = d_map[n]
                    for e in adj.get(n, ()):
                        if e.id in cut_e:
                            continue
                        m = other(e, n)
                        dm = d_map.get(m)
                        if (
                            dm is not None
                            and dm + bend_weight(e) == dn_val
                            and passable(e, m)
                        ):
                            supply_edges.add(e.id)
                            stack.append(m)

                candidates_ret: set[str] = {
                    e.id
                    for e in component_edges
                    if e.id not in cut_e and e.id not in supply_edges
                }
                supply_nodes: set[str] = set()
                for e in component_edges:
                    if e.id in supply_edges:
                        supply_nodes.add(e.from_id)
                        supply_nodes.add(e.to_id)

                feed_touch: set[str] = set()
                for c in feeds:
                    feed_touch.add(c.id)
                    feed_touch.add(c.up_node)
                    feed_touch.add(c.down_node)

                def return_node(n: str) -> bool:
                    return (
                        n != root
                        and n not in supply_nodes
                        and not is_demand(n)
                        and n not in feed_touch
                    )

                return_side: set[str] = set()
                meets_draw_off = False
                children: dict[str, list[str]] = {}
                for e in component_edges:
                    if e.id not in supply_edges:
                        continue
                    da, db = d_map.get(e.from_id), d_map.get(e.to_id)
                    if da is None or db is None:
                        continue
                    w = bend_weight(e)
                    if db == da + w:
                        children.setdefault(e.from_id, []).append(e.to_id)
                    if da == db + w:
                        children.setdefault(e.to_id, []).append(e.from_id)

                starts_set: set[str] = set()
                for c in rets_list:
                    if return_node(c.up_node):
                        starts_set.add(c.up_node)
                    if c.id in closed and return_node(c.down_node):
                        starts_set.add(c.down_node)
                starts = sorted(starts_set)

                feed_ids = {c.id for c in feeds}
                for s0 in starts:
                    seen_return: set[str] = set()
                    landings: set[str] = set()
                    walk_stack: list[str] = [s0]
                    while walk_stack and not meets_draw_off:
                        n = walk_stack.pop()
                        if n in seen_return:
                            continue
                        seen_return.add(n)
                        for e in adj.get(n, ()):
                            if e.id not in candidates_ret:
                                continue
                            m = other(e, n)
                            if m in feed_ids:
                                continue
                            if m != root and is_demand(m):
                                if len(adj.get(n, ())) != 2:
                                    meets_draw_off = True
                                    break
                                return_side.add(e.id)
                                landings.add(m)
                                continue
                            return_side.add(e.id)
                            if return_node(m):
                                walk_stack.append(m)
                            elif m != root:
                                landings.add(m)
                    if meets_draw_off:
                        break
                    for l_node in landings:
                        below: set[str] = set()
                        st = list(children.get(l_node, ()))
                        while st:
                            x = st.pop()
                            if x in below:
                                continue
                            below.add(x)
                            st.extend(children.get(x, ()))
                        if any(o != l_node and o in below for o in landings):
                            meets_draw_off = True
                            break
                    if meets_draw_off:
                        break

                if meets_draw_off:
                    return_side.clear()

                remaining = [
                    (e.from_id, e.to_id)
                    for e in component_edges
                    if e.id not in cut_e and e.id not in return_side
                ]
                keeps_loop = not _is_forest(
                    [
                        (e.from_id, e.to_id)
                        for e in component_edges
                        if e.id not in cut_e
                    ]
                )

                def feeds_forward() -> bool:
                    seen_ff: set[str] = {root}
                    st_ff: list[str] = [root]
                    while st_ff:
                        n = st_ff.pop()
                        for e in adj.get(n, ()):
                            if e.id in cut_e or e.id in return_side:
                                continue
                            m = other(e, n)
                            if m in seen_ff:
                                continue
                            if not passable(e, n):
                                return False
                            seen_ff.add(m)
                            st_ff.append(m)
                    return True

                if (
                    keeps_loop
                    and return_side
                    and _is_forest(remaining)
                    and feeds_forward()
                ):
                    cut_edges.update(return_side)

            ret_flow_from: dict[str, str] = {}
            for c in rets_list:
                ret_flow_from[c.in_e.id] = c.up_node
                ret_flow_from[c.out_e.id] = c.id
            return _CheckValvePlan(cut_edges, [], ret_flow_from)

        # Round 13 — parallel duty/standby sets.
        def is_parallel_discharge(c: _Cv) -> bool:
            return c.up_node in dist and c.down_node not in dist

        by_region: dict[int, list[_Cv]] = {}
        for c in feeds:
            if not is_parallel_discharge(c) or c.id in mixed_set_valve_ids:
                continue
            by_region.setdefault(region[c.down_node], []).append(c)

        by_leg_ends: dict[str, list[_Cv]] = {}
        for c in feeds:
            if c.id in mixed_set_valve_ids:
                continue
            x, y = leg_end(c.id, c.in_e), leg_end(c.id, c.out_e)
            if x == y:
                continue
            by_leg_ends.setdefault(f"{x}\u0000{y}", []).append(c)

        structural: list[list[_Cv]] = [
            group for group in by_leg_ends.values() if len(group) >= 2
        ]
        in_structural: set[str] = {c.id for g in structural for c in g}

        jockey_valves: set[str] = {
            v
            for l in mover_legs_by_key.values()
            if any(n in jockey_mover_ids for n in l.from_node_ids)
            for v in l.valve_ids
        }

        valve_leg_bore: dict[str, float] = {}
        for c in feeds:
            leg_eids: set[str] = {c.in_e.id, c.out_e.id}
            for l in mover_legs_by_key.values():
                if c.id in l.valve_ids:
                    leg_eids.update(l.edge_ids)
            valve_leg_bore[c.id] = leg_bore_mm(leg_eids)

        valve_leg_pump: dict[str, str] = {}
        if node_order is not None:
            for l in mover_legs_by_key.values():
                pumps = [
                    *l.pump_ids,
                    *(
                        n
                        for n in l.from_node_ids
                        if is_mover is not None and is_mover(n)
                    ),
                ]
                pumps.sort(key=functools.cmp_to_key(order))
                if not pumps:
                    continue
                for v in l.valve_ids:
                    cur = valve_leg_pump.get(v)
                    if cur is None or order(pumps[0], cur) < 0:
                        valve_leg_pump[v] = pumps[0]

        def duty_first(x: _Cv, y: _Cv) -> int:
            jx = 1 if x.id in jockey_valves else 0
            jy = 1 if y.id in jockey_valves else 0
            if jx != jy:
                return jx - jy
            bore = _cmp_float(
                valve_leg_bore.get(y.id, math.inf),
                valve_leg_bore.get(x.id, math.inf),
            )
            if bore != 0:
                return bore
            k = order(
                valve_leg_pump.get(x.id, x.id),
                valve_leg_pump.get(y.id, y.id),
            )
            return k if k != 0 else order(x.id, y.id)

        parallel_groups: list[list[_Cv]] = []
        for g in structural:
            g.sort(key=functools.cmp_to_key(duty_first))
            parallel_groups.append(g)
        for group in by_region.values():
            if (
                all(c.id not in in_structural for c in group)
                and len(group) >= 2
                and (
                    len({leg_end(c.id, c.out_e) for c in group}) == 1
                    or all(leg_has_mover(c) for c in group)
                )
            ):
                group.sort(key=functools.cmp_to_key(duty_first))
                parallel_groups.append(group)
        parallel_groups.sort(key=lambda grp: grp[0].id)

        in_parallel: set[str] = {
            *(c.id for g in parallel_groups for c in g),
            *(c.id for c in feeds if c.id in mixed_set_valve_ids),
        }

        standby_deferred: set[str] = set(valveless_standby_deferred)
        legs: list[_StandbyLeg] = list(valveless_standby)
        for group in parallel_groups:
            duty = group[0]
            for c in group[1:]:
                standby_deferred.add(c.in_e.id)
                standby_deferred.add(c.out_e.id)
                seen_leg: set[str] = {c.id}
                up: list[tuple[NetEdge, str]] = []
                node = c.up_node
                edge = c.in_e
                while True:
                    up.append((edge, node))
                    if node == root or node in seen_leg:
                        break
                    seen_leg.add(node)
                    es = adj[node]
                    if len(es) != 2:
                        break
                    nxt = next(e for e in es if e.id != edge.id)
                    edge = nxt
                    node = other(nxt, node)

                down: list[tuple[NetEdge, str]] = []
                dn = c.id
                de = c.out_e
                while True:
                    down.append((de, dn))
                    far = other(de, dn)
                    if far == root or far in seen_leg:
                        break
                    seen_leg.add(far)
                    es = adj[far]
                    if len(es) != 2:
                        break
                    nxt = next(e for e in es if e.id != de.id)
                    dn = far
                    de = nxt

                ordered = [*reversed(up), *down]
                legs.append(
                    _StandbyLeg(
                        [e_item.id for e_item, _ in ordered],
                        [frm_item for _, frm_item in ordered],
                        [duty.in_e.id, duty.out_e.id],
                    )
                )

        # Judge-only: drawn feed valve whose outlet the source reaches without it.
        feeds_ring: set[str] = set()
        for c in feeds:
            if (
                c.id in in_parallel
                or not (c.id in drawn_inlet or c.id in sf)
                or c.id in fixed_inlet
            ):
                continue
            d_check = dist_without({c.id, *return_ids, *valveless_return_pumps})
            if c.down_node in d_check:
                feeds_ring.add(c.id)

        if len(feeds_ring) >= 2 and is_demand is not None:
            d0 = hops_from(root, blocked={*return_ids, *valveless_return_pumps})
            score: dict[str, float] = {}
            for c in feeds:
                if c.id not in feeds_ring:
                    continue
                dv = d0.get(c.id)
                if dv is None:
                    continue
                dd = hops_from(
                    c.down_node,
                    blocked={c.id, *return_ids, *valveless_return_pumps},
                )
                near: int | None = None
                for x, v_hops in dd.items():
                    if x == root or not is_demand(x):
                        continue
                    if near is None or v_hops < near:
                        near = v_hops
                if near is None:
                    continue
                score[c.id] = float(dv + 1 + near)
            if len(score) == len(feeds_ring):
                best_score = min(score.values())
                on_supply = {
                    vid for vid, v_sc in score.items() if v_sc <= best_score + 1e-9
                }
                if len(on_supply) < len(feeds_ring):
                    feeds_ring.difference_update(on_supply)

        feeds_ring.difference_update(sf.keys())

        deferred: set[str] = set(standby_deferred)
        return_flow_from: dict[str, str] = {}
        if rets:
            cut1: set[str] = set()
            for c in rets:
                cut1.add(c.in_e.id)
                cut1.add(c.out_e.id)
            dist1: dict[str, int] = {root: 0}
            done1: set[str] = set()
            pq1: list[tuple[int, str]] = [(0, root)]
            while pq1:
                _top_d1, best1 = heapq.heappop(pq1)
                if best1 in done1:
                    continue
                done1.add(best1)
                for e in adj.get(best1, ()):
                    if e.id in cut1 or not passable(e, best1):
                        continue
                    m = other(e, best1)
                    if m in done1:
                        continue
                    nd1 = dist1[best1] + bend_weight(e)
                    old1 = dist1.get(m)
                    if old1 is None or nd1 < old1:
                        dist1[m] = nd1
                        heapq.heappush(pq1, (nd1, m))
            rp = return_plan(dist1, cut1, rets)
            deferred = {*deferred, *rp.deferred_edge_ids}
            return_flow_from = rp.return_valve_flow_from

        return (
            _CheckValvePlan(
                deferred,
                legs,
                return_flow_from,
                feeds,
                feeds_ring,
                rets,
                labels(closed_set=closed, standby_set=in_parallel),
                open_mover_legs,
            ),
            in_parallel,
        )

    def solve(
        s_feeds: Mapping[str, int] | None = None,
        s_closed: Mapping[str, int] | None = None,
    ) -> _CheckValvePlan | None:
        parallel_amb: set[str] = set(parallel_inlet.keys())
        while True:
            plan, grouped = build(parallel_amb, s_feeds, s_closed)
            if plan is None:
                return None
            ungrouped = parallel_amb - grouped
            if not ungrouped:
                return plan
            parallel_amb = parallel_amb - ungrouped

    if not scenarios:
        p_single = solve()
        return [] if p_single is None else [p_single]

    surviving: list[tuple[_CheckValvePlan, dict[str, int]]] = []
    for sc_feeds, sc_closed in scenarios:
        plan = solve(sc_feeds, sc_closed)
        if plan is not None:
            surviving.append((plan, sc_feeds))
    if len(surviving) >= 2:
        return [p for p, _ in surviving]

    envelope_valves.clear()
    if not surviving:
        p_fallback = solve()
        return [] if p_fallback is None else [p_fallback]

    plan_only, feeds_only = surviving[0]
    return [
        plan_only.with_labels(
            {
                vid: (
                    lbl
                    if lbl != CheckValveAmbiguity.envelope
                    else (
                        CheckValveAmbiguity.supplyLeg
                        if vid in feeds_only
                        else CheckValveAmbiguity.closedReturn
                    )
                )
                for vid, lbl in plan_only.ambiguous_valves.items()
            }
        )
    ]


_classifyLoopCheckValves = _classify_loop_check_valves


def _is_forest(edges: Sequence[tuple[str, str]]) -> bool:
    """True when the undirected endpoint-pair edges contain no cycle (parallel edge or self-loop is a cycle)."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        r = x
        while r in parent and parent[r] != r:
            r = parent[r]
        parent[x] = r
        return r

    for a, b in edges:
        parent.setdefault(a, a)
        parent.setdefault(b, b)
        ra, rb = find(a), find(b)
        if ra == rb:
            return False
        parent[ra] = rb
    return True


_isForest = _is_forest

export_camel_aliases(globals())
