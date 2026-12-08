"""Biconnected-component (BLOCK) decomposition of an undirected multigraph.

Ported verbatim from packages/mechx_engine/lib/network/biconnected.dart.
"""
from __future__ import annotations

from typing import Sequence


def cycle_blocks(edges: Sequence[tuple[str, str, str]]) -> list[list[str]]:
    """The cycle blocks of the graph formed by [edges] (each `(id, a, b)`).

    A block of ONE edge is a bridge (it lies on no cycle) and is dropped;
    self-loops are ignored. Deterministic: roots and neighbours are visited
    in sorted key / input order.
    """
    adj: dict[str, list[tuple[str, str]]] = {}
    for edge_id, a, b in edges:
        if a == b:
            continue
        adj.setdefault(a, []).append((edge_id, b))
        adj.setdefault(b, []).append((edge_id, a))

    disc: dict[str, int] = {}
    low: dict[str, int] = {}
    blocks: list[list[str]] = []
    edge_stack: list[str] = []
    time = 0

    for root in sorted(adj.keys()):
        if root in disc:
            continue
        # Frame: (node, parent edge id, next neighbour index).
        stack: list[tuple[str, str | None, int]] = [(root, None, 0)]
        disc[root] = time
        low[root] = time
        time += 1
        while stack:
            v, pe, i = stack.pop()
            links = adj[v]
            if i < len(links):
                stack.append((v, pe, i + 1))
                e, w = links[i]
                if e == pe:
                    continue
                if w not in disc:
                    edge_stack.append(e)
                    disc[w] = time
                    low[w] = time
                    time += 1
                    stack.append((w, e, 0))
                elif disc[w] < disc[v]:
                    edge_stack.append(e)
                    low[v] = min(low[v], disc[w])
            elif pe is not None and stack:
                u = stack[-1][0]
                low[u] = min(low[u], low[v])
                if low[v] >= disc[u]:
                    block: list[str] = []
                    while edge_stack:
                        x = edge_stack.pop()
                        block.append(x)
                        if x == pe:
                            break
                    if len(block) >= 2:
                        blocks.append(block)

    return blocks


cycleBlocks = cycle_blocks
