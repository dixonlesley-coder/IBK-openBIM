"""Orientation-aware path-cost accumulation shared by pressurized and air solves.

Ported verbatim from packages/mechx_engine/lib/network/oriented_paths.dart.
"""
from __future__ import annotations

from collections import deque
from typing import Any, Callable, Mapping, NamedTuple, Sequence

from .network import NetEdge


class AdjacencyLink(NamedTuple):
    """One incident edge and the neighbouring node id."""

    edge: NetEdge
    other: str


def _unpack_link(link: Any) -> tuple[NetEdge, str]:
    if isinstance(link, AdjacencyLink):
        return (link.edge, link.other)
    if hasattr(link, "edge") and hasattr(link, "other"):
        return (link.edge, link.other)
    return (link[0], link[1])


def oriented_path_cost(
    *,
    source_id: str | None = None,
    sourceId: str | None = None,
    adjacency: Mapping[str, Sequence[Any]],
    flow_from_of: Callable[[NetEdge], str | None] | None = None,
    flowFromOf: Callable[[NetEdge], str | None] | None = None,
    edge_cost: Callable[[NetEdge, str], float] | None = None,
    edgeCost: Callable[[NetEdge, str], float] | None = None,
) -> dict[str, float]:
    """Cost (friction head / static Pa) at every node reachable from [source_id]."""
    src = source_id if source_id is not None else sourceId
    ff = flow_from_of if flow_from_of is not None else flowFromOf
    ec = edge_cost if edge_cost is not None else edgeCost
    if src is None or ff is None or ec is None:
        raise TypeError(
            "oriented_path_cost requires source_id/sourceId, flow_from_of/flowFromOf, and edge_cost/edgeCost"
        )

    # 1. Undirected BFS — reachability, BFS order, and legacy cost fallback.
    order: dict[str, int] = {src: 0}
    bfs_cost: dict[str, float] = {src: 0.0}
    queue: list[str] = [src]
    i = 0
    while i < len(queue):
        n = queue[i]
        i += 1
        for raw_link in adjacency.get(n, ()):
            edge, other = _unpack_link(raw_link)
            if other in order:
                continue
            order[other] = len(queue)
            bfs_cost[other] = bfs_cost[n] + ec(edge, other)
            queue.append(other)

    def oriented(e: NetEdge) -> str | None:
        f = ff(e)
        return f if (f == e.from_id or f == e.to_id) else None

    # 2. Region the flow carries AWAY from the source.
    downstream: set[str] = {src}
    stack: list[str] = [src]
    while stack:
        n = stack.pop()
        for raw_link in adjacency.get(n, ()):
            edge, other = _unpack_link(raw_link)
            if oriented(edge) == n and other not in downstream:
                downstream.add(other)
                stack.append(other)

    # 3. One direction per reachable edge.
    out_edges: dict[str, list[tuple[NetEdge, str]]] = {}
    indegree: dict[str, int] = {n: 0 for n in queue}
    seen_edges: set[str] = set()
    for n in queue:
        for raw_link in adjacency.get(n, ()):
            e, _other = _unpack_link(raw_link)
            if e.id in seen_edges:
                continue
            seen_edges.add(e.id)
            a = e.from_id
            b = e.to_id
            if a not in order or b not in order or a == b:
                continue
            f = oriented(e)
            if f is not None and a in downstream and b in downstream:
                frm = f
            else:
                frm = a if order[a] <= order[b] else b
            to = b if frm == a else a
            if to == src:
                continue  # nothing flows back into the source
            out_edges.setdefault(frm, []).append((e, to))
            indegree[to] += 1

    # 4. Longest (governing) path in topological order (Kahn).
    cost: dict[str, float] = {}
    best: dict[str, float] = {}
    ready: deque[str] = deque()
    for n in queue:
        if indegree[n] == 0:
            cost[n] = 0.0 if n == src else bfs_cost[n]
            ready.append(n)
    while ready:
        u = ready.popleft()
        for e, to in out_edges.get(u, ()):
            cand = cost[u] + ec(e, to)
            prev = best.get(to)
            if prev is None or cand > prev:
                best[to] = cand
            indegree[to] -= 1
            if indegree[to] == 0:
                cost[to] = best[to]
                ready.append(to)

    return {n: cost.get(n, bfs_cost[n]) for n in queue}


orientedPathCost = oriented_path_cost
