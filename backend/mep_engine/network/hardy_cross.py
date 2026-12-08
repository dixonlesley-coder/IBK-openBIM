"""Hardy–Cross and simultaneous Newton loop-flow balancing for looped networks.

Ported verbatim from packages/mechx_engine/lib/network/hardy_cross.dart.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Mapping, NamedTuple, Sequence


class HcPipe:
    """One pipe in a balance: signed flow [q] from [from_node] to [to_node].

    Identity equality / hashing is intentionally preserved (matching Dart)
    because [q] is mutated in place while HcPipe instances key loop membership.
    """

    def __init__(
        self,
        id: str,
        from_node: str | None = None,
        to_node: str | None = None,
        k: float | None = None,
        exponent: float = 1.852,
        q: float = 0.0,
        *,
        fromNode: str | None = None,
        toNode: str | None = None,
    ) -> None:
        fn = from_node if from_node is not None else fromNode
        tn = to_node if to_node is not None else toNode
        if fn is None or tn is None or k is None:
            raise TypeError(
                "HcPipe requires 'id', 'from_node'/'fromNode', 'to_node'/'toNode', and 'k'"
            )
        self.id: str = id
        self.from_node: str = fn
        self.to_node: str = tn
        self.k: float = float(k)
        self.exponent: float = float(exponent)
        self.q: float = float(q)

    @property
    def fromNode(self) -> str:
        return self.from_node

    @property
    def toNode(self) -> str:
        return self.to_node

    @property
    def head_loss(self) -> float:
        """Signed head loss h_f = sign(q) * k * |q|^n."""
        m = abs(self.q)
        h = self.k * float(math.pow(m, self.exponent))
        return -h if self.q < 0.0 else h

    @property
    def headLoss(self) -> float:
        return self.head_loss

    @property
    def gradient(self) -> float:
        """dh_f/dQ magnitude = n * k * |q|^(n - 1)."""
        return self.exponent * self.k * float(math.pow(abs(self.q), self.exponent - 1.0))

    def __repr__(self) -> str:
        return (
            f"HcPipe(id={self.id!r}, from={self.from_node!r}, "
            f"to={self.to_node!r}, k={self.k}, q={self.q})"
        )


class HcStep(NamedTuple):
    """One traversal step of a loop: [pipe] taken in [dir] (+1 or -1)."""

    pipe: HcPipe
    dir: int


HcLoop = list[HcStep]


class HcOutcome(NamedTuple):
    """Outcome of a loop balance: iterations used and convergence verdict."""

    iterations: int
    converged: bool


def _unpack_step(step: Any) -> tuple[HcPipe, int]:
    if isinstance(step, HcStep):
        return (step.pipe, step.dir)
    if hasattr(step, "pipe") and hasattr(step, "dir"):
        return (step.pipe, int(step.dir))
    if isinstance(step, dict):
        return (step["pipe"], int(step["dir"]))
    return (step[0], int(step[1]))


kHardyCrossRelativeTolerance: float = 1e-9
K_HARDY_CROSS_RELATIVE_TOLERANCE: float = kHardyCrossRelativeTolerance

kHardyCrossAbsoluteFloor: float = 1e-15
K_HARDY_CROSS_ABSOLUTE_FLOOR: float = kHardyCrossAbsoluteFloor

kNewtonMaxLoops: int = 400
K_NEWTON_MAX_LOOPS: int = kNewtonMaxLoops


def hardy_cross(
    loops: Sequence[Sequence[Any]],
    *,
    tolerance: float = kHardyCrossRelativeTolerance,
    max_iterations: int = 500,
    maxIterations: int | None = None,
) -> int:
    """Balance [loops] in place; return iterations used."""
    cap = maxIterations if maxIterations is not None else max_iterations
    return hardy_cross_detailed(
        loops,
        tolerance=tolerance,
        max_iterations=cap,
    ).iterations


hardyCross = hardy_cross


def hardy_cross_detailed(
    loops: Sequence[Sequence[Any]],
    *,
    tolerance: float = kHardyCrossRelativeTolerance,
    max_iterations: int = 500,
    maxIterations: int | None = None,
) -> HcOutcome:
    """[hardy_cross] with an explicit convergence verdict."""
    cap = maxIterations if maxIterations is not None else max_iterations
    if not loops:
        return HcOutcome(iterations=0, converged=True)

    normalized_loops = [[_unpack_step(s) for s in loop] for loop in loops]

    for iteration in range(1, cap + 1):
        max_correction = 0.0
        for loop in normalized_loops:
            numerator = 0.0
            denominator = 0.0
            for pipe, d in loop:
                numerator += d * pipe.head_loss
                denominator += pipe.gradient
            if denominator <= 0.0:
                continue  # dead loop (all flows ≈ 0)
            dq = -numerator / denominator
            for pipe, d in loop:
                pipe.q += d * dq
            max_correction = max(max_correction, abs(dq))

        max_abs_q = 0.0
        for loop in normalized_loops:
            for pipe, _d in loop:
                max_abs_q = max(max_abs_q, abs(pipe.q))
        threshold = max(tolerance * max_abs_q, kHardyCrossAbsoluteFloor)
        if max_correction <= threshold:
            return HcOutcome(iterations=iteration, converged=True)

    return HcOutcome(iterations=cap, converged=False)


hardyCrossDetailed = hardy_cross_detailed


def _solve_dense(a: list[list[float]], b: list[float]) -> list[float] | None:
    """Gaussian elimination with partial pivoting; None when singular."""
    n = len(b)
    for c in range(n):
        piv = c
        for r in range(c + 1, n):
            if abs(a[r][c]) > abs(a[piv][c]):
                piv = r
        if abs(a[piv][c]) < 1e-300:
            return None
        if piv != c:
            a[c], a[piv] = a[piv], a[c]
            b[c], b[piv] = b[piv], b[c]
        acc = a[c][c]
        ac_row = a[c]
        bc = b[c]
        for r in range(c + 1, n):
            ar_row = a[r]
            f = ar_row[c] / acc
            if f == 0.0:
                continue
            for k in range(c, n):
                ar_row[k] -= f * ac_row[k]
            b[r] -= f * bc
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = b[r]
        ar_row = a[r]
        for k in range(r + 1, n):
            s -= ar_row[k] * x[k]
        x[r] = s / ar_row[r]
    return x


def newton_loop_balance(
    loops: Sequence[Sequence[Any]],
    *,
    tolerance: float = kHardyCrossRelativeTolerance,
    max_iterations: int = 500,
    maxIterations: int | None = None,
) -> HcOutcome:
    """Balance [loops] in place with simultaneous Newton loop corrections."""
    cap = maxIterations if maxIterations is not None else max_iterations
    if not loops:
        return HcOutcome(iterations=0, converged=True)

    normalized_loops = [[_unpack_step(s) for s in loop] for loop in loops]
    n_l = len(normalized_loops)
    membership: dict[HcPipe, list[tuple[int, int]]] = {}
    for l_idx in range(n_l):
        for pipe, d in normalized_loops[l_idx]:
            membership.setdefault(pipe, []).append((l_idx, d))
    pipes = list(membership.keys())

    def residual() -> list[float]:
        f = [0.0] * n_l
        for l_idx in range(n_l):
            s = 0.0
            for pipe, d in normalized_loops[l_idx]:
                s += d * pipe.head_loss
            f[l_idx] = s
        return f

    def norm2(v: list[float]) -> float:
        s = 0.0
        for x in v:
            s += x * x
        return s

    for iteration in range(1, cap + 1):
        max_abs_q = 0.0
        for p in pipes:
            max_abs_q = max(max_abs_q, abs(p.q))
        q_floor = max(1e-6 * max_abs_q, 1e-12)
        f = residual()
        j = [[0.0] * n_l for _ in range(n_l)]
        for p in pipes:
            m = max(abs(p.q), q_floor)
            g = p.exponent * p.k * float(math.pow(m, p.exponent - 1.0))
            mem = membership[p]
            for a_loop, a_dir in mem:
                row = j[a_loop]
                for b_loop, b_dir in mem:
                    row[b_loop] += a_dir * b_dir * g
        delta = _solve_dense(j, [-x for x in f])
        max_correction = 0.0
        if delta is not None:
            before = norm2(f)
            q0 = [p.q for p in pipes]
            scale = 1.0
            for _halving in range(21):
                for idx, p in enumerate(pipes):
                    dq = 0.0
                    for a_loop, a_dir in membership[p]:
                        dq += a_dir * delta[a_loop]
                    p.q = q0[idx] + scale * dq
                if before == 0.0 or norm2(residual()) <= before:
                    break
                scale /= 2.0
            for d_val in delta:
                max_correction = max(max_correction, abs(scale * d_val))
        max_abs_q = 0.0
        for p in pipes:
            max_abs_q = max(max_abs_q, abs(p.q))
        threshold = max(tolerance * max_abs_q, kHardyCrossAbsoluteFloor)
        if max_correction <= threshold:
            return HcOutcome(iterations=iteration, converged=True)

    return HcOutcome(iterations=cap, converged=False)


newtonLoopBalance = newton_loop_balance


@dataclass(frozen=True, init=False)
class LoopBalanceResult:
    """Result of [balance_flows]: signed flow per edge id and loop diagnostics."""

    edge_flow: dict[str, float]
    loop_count: int
    iterations: int
    converged: bool = True

    def __init__(
        self,
        edge_flow: Mapping[str, float] | None = None,
        loop_count: int | None = None,
        iterations: int | None = None,
        converged: bool = True,
        *,
        edgeFlow: Mapping[str, float] | None = None,
        loopCount: int | None = None,
    ) -> None:
        ef = edge_flow if edge_flow is not None else edgeFlow
        lc = loop_count if loop_count is not None else loopCount
        if ef is None or lc is None or iterations is None:
            raise TypeError(
                "LoopBalanceResult requires edge_flow/edgeFlow, loop_count/loopCount, and iterations"
            )
        object.__setattr__(self, "edge_flow", dict(ef))
        object.__setattr__(self, "loop_count", int(lc))
        object.__setattr__(self, "iterations", int(iterations))
        object.__setattr__(self, "converged", bool(converged))

    @property
    def edgeFlow(self) -> dict[str, float]:
        return self.edge_flow

    @property
    def loopCount(self) -> int:
        return self.loop_count


class BalanceEdge(NamedTuple):
    """Topology edge `(id, from_node, to_node)` passed to [balance_flows]."""

    id: str
    from_node: str
    to_node: str

    @property
    def fromId(self) -> str:
        return self.from_node

    @property
    def toId(self) -> str:
        return self.to_node


def _unpack_balance_edge(e: Any) -> tuple[str, str, str]:
    if isinstance(e, tuple) and len(e) == 3:
        return (str(e[0]), str(e[1]), str(e[2]))
    if isinstance(e, dict):
        eid = e["id"]
        frm = e.get("from", e.get("from_id", e.get("fromId", e.get("from_node"))))
        to = e.get("to", e.get("to_id", e.get("toId", e.get("to_node"))))
        return (str(eid), str(frm), str(to))
    eid = e.id
    frm = getattr(
        e,
        "from_node",
        getattr(
            e,
            "from_id",
            getattr(e, "fromId", getattr(e, "from_", getattr(e, "from", None))),
        ),
    )
    to = getattr(
        e,
        "to_node",
        getattr(e, "to_id", getattr(e, "toId", getattr(e, "to", None))),
    )
    if frm is None or to is None:
        raise TypeError(f"Cannot unpack balance edge from {e!r}")
    return (str(eid), str(frm), str(to))


def _tree_path(
    a: str,
    b: str,
    parent_node: Mapping[str, str],
    depth: Mapping[str, int],
) -> list[str]:
    up: list[str] = []
    down: list[str] = []
    x = a
    y = b
    while depth[x] > depth[y]:
        up.append(x)
        x = parent_node[x]
    while depth[y] > depth[x]:
        down.append(y)
        y = parent_node[y]
    while x != y:
        up.append(x)
        down.append(y)
        x = parent_node[x]
        y = parent_node[y]
    return [*up, x, *reversed(down)]


def balance_flows(
    *,
    edges: Sequence[Any],
    root: str,
    demand: Mapping[str, float],
    resistance: Callable[[str], float],
    exponent: float = 1.852,
    tolerance: float = kHardyCrossRelativeTolerance,
    max_iterations: int | None = None,
    maxIterations: int | None = None,
) -> LoopBalanceResult:
    """Compute per-edge flows for one connected component, balancing any loops."""
    raw_edges = [_unpack_balance_edge(e) for e in edges]
    edge_by_id: dict[str, tuple[str, str, str]] = {eid: (eid, frm, to) for eid, frm, to in raw_edges}

    # Spanning tree: MINIMUM-RESISTANCE (Kruskal on (k, id)) — order-independent.
    sorted_edges = sorted(raw_edges, key=lambda item: (resistance(item[0]), item[0]))
    uf: dict[str, str] = {}

    def find(x: str) -> str:
        r = uf.get(x, x)
        while r != uf.get(r, r):
            r = uf.get(r, r)
        uf[x] = r
        return r

    tree_adjacency: dict[str, list[tuple[str, str]]] = {}
    tree_edge_ids: set[str] = set()
    for eid, frm, to in sorted_edges:
        a = find(frm)
        b = find(to)
        if a == b:
            continue
        uf[a] = b
        tree_edge_ids.add(eid)
        tree_adjacency.setdefault(frm, []).append((eid, to))
        tree_adjacency.setdefault(to, []).append((eid, frm))

    parent_node: dict[str, str] = {}
    parent_edge: dict[str, str] = {}
    depth: dict[str, int] = {root: 0}
    visited: set[str] = {root}
    order: list[str] = [root]
    i = 0
    while i < len(order):
        n = order[i]
        i += 1
        for edge_id, other in tree_adjacency.get(n, ()):
            if other not in visited:
                visited.add(other)
                parent_node[other] = n
                parent_edge[other] = edge_id
                depth[other] = depth[n] + 1
                order.append(other)

    tree_edge_ids.intersection_update(parent_edge.values())

    chords: list[tuple[str, str, str]] = []
    for eid, frm, to in raw_edges:
        if eid in tree_edge_ids:
            continue
        if frm not in visited or to not in visited:
            continue
        chords.append((eid, frm, to))

    subtree: dict[str, float] = {n: float(demand.get(n, 0.0)) for n in visited}
    for idx in range(len(order) - 1, 0, -1):
        n = order[idx]
        p = parent_node[n]
        subtree[p] = subtree[p] + subtree[n]

    pipes: dict[str, HcPipe] = {
        eid: HcPipe(
            id=eid,
            from_node=frm,
            to_node=to,
            k=resistance(eid),
            exponent=exponent,
        )
        for eid, frm, to in raw_edges
    }
    for child, edge_id in parent_edge.items():
        _eid, frm, to = edge_by_id[edge_id]
        p = parent_node[child]
        mag = subtree[child]
        pipes[edge_id].q = mag if (frm == p and to == child) else -mag

    loops: list[HcLoop] = []
    for chord_id, chord_from, chord_to in chords:
        path = _tree_path(chord_from, chord_to, parent_node, depth)
        loop: HcLoop = [HcStep(pipe=pipes[chord_id], dir=1)]
        for k_idx in range(len(path) - 1, 0, -1):
            x = path[k_idx]
            y = path[k_idx - 1]
            te_id = parent_edge[x] if parent_node.get(x) == y else parent_edge[y]
            _teid, te_from, te_to = edge_by_id[te_id]
            step_dir = 1 if (te_from == x and te_to == y) else -1
            loop.append(HcStep(pipe=pipes[te_id], dir=step_dir))
        loops.append(loop)

    explicit_cap = maxIterations if maxIterations is not None else max_iterations
    cap = explicit_cap if explicit_cap is not None else max(500, 50 * len(loops))
    outcome = (
        newton_loop_balance(loops, tolerance=tolerance, max_iterations=cap)
        if len(loops) <= kNewtonMaxLoops
        else hardy_cross_detailed(loops, tolerance=tolerance, max_iterations=cap)
    )
    return LoopBalanceResult(
        edge_flow={eid: pipes[eid].q for eid, _frm, _to in raw_edges},
        loop_count=len(loops),
        iterations=outcome.iterations,
        converged=outcome.converged,
    )


balanceFlows = balance_flows
