"""Bend-chain primitive and bend-minting rules for multi-segment pipe/duct runs.

Ported verbatim from packages/mechx_engine/lib/network/run_chain.dart.
Provides both Pythonic snake_case and Dart-parity camelCase identifiers.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import cmp_to_key
from typing import TYPE_CHECKING, Callable, Mapping, Sequence

from ..units import Length
from .network import (
    EdgeKind,
    FlowRegime,
    NetEdge,
    NetNode,
    Network,
    NodeRole,
    ServiceType,
    _default_mounting,
    is_inline_device_component,
    node_carries_content,
    run_connection_elevation,
)

if TYPE_CHECKING:
    from ..geometry.building import BuildingLevels, MountingHeights


def is_bend_node(
    net: Network,
    node_id: str,
    *,
    allow_inline_device: bool = False,
    allowInlineDevice: bool | None = None,
) -> bool:
    """True when [node_id] is a BEND of one pipe / duct."""
    allow_inline = (
        allowInlineDevice if allowInlineDevice is not None else allow_inline_device
    )
    n = net.node_by_id(node_id)
    if n is None:
        return False
    if n.role != NodeRole.main:
        return False
    c = n.component
    if c is not None and not (allow_inline and is_inline_device_component(c)):
        return False
    if (
        n.fixture is not None
        or n.custom_fixture_id is not None
        or n.airflow is not None
        or n.tank_capacity_litres is not None
        or n.tank_refill_hours is not None
        or n.roof_area_m2 is not None
        or n.electrical_load_w is not None
        or n.face_width_mm is not None
        or n.face_height_mm is not None
    ):
        return False

    first: NetEdge | None = None
    count = 0
    for e in net.edges_at(node_id):
        count += 1
        if count > 2:
            return False
        if e.kind != EdgeKind.run:
            return False
        if e.from_id == e.to_id:
            return False
        other_id = e.to_id if e.from_id == node_id else e.from_id
        other = net.node_by_id(other_id)
        if (
            other is None
            or other.sheet_id != n.sheet_id
            or other.floor_index != n.floor_index
        ):
            return False
        if first is None:
            first = e
        elif e.service != first.service:
            return False
    return count == 2


isBendNode = is_bend_node


def _leg_ends(net: Network, node_id: str) -> tuple[NetNode, NetNode] | None:
    es = list(net.edges_at(node_id))
    if len(es) != 2:
        return None
    a = net.node_by_id(es[0].to_id if es[0].from_id == node_id else es[0].from_id)
    b = net.node_by_id(es[1].to_id if es[1].from_id == node_id else es[1].from_id)
    if a is None or b is None:
        return None
    return (a, b)


def bend_turns(net: Network, node_id: str) -> bool:
    """True when the two legs at bend [node_id] are NOT collinear (or fold back)."""
    n = net.node_by_id(node_id)
    ends = _leg_ends(net, node_id)
    if n is None or ends is None:
        return False
    end1, end2 = ends
    ax = end1.x - n.x
    ay = end1.y - n.y
    bx = end2.x - n.x
    by = end2.y - n.y
    la = math.sqrt(ax * ax + ay * ay)
    lb = math.sqrt(bx * bx + by * by)
    if la == 0.0 or lb == 0.0:
        return False
    cross = ax * by - ay * bx
    if abs(cross) > 1e-9 * la * lb:
        return True
    return ax * bx + ay * by > 0.0


bendTurns = bend_turns


@dataclass(frozen=True, init=False)
class RunChain:
    """One bent pipe: maximal path of same-service run edges joined at bend nodes."""

    edge_ids: list[str]
    node_ids: list[str]

    def __init__(
        self,
        edge_ids: Sequence[str] | None = None,
        node_ids: Sequence[str] | None = None,
        *,
        edgeIds: Sequence[str] | None = None,
        nodeIds: Sequence[str] | None = None,
    ) -> None:
        re = edge_ids if edge_ids is not None else edgeIds
        rn = node_ids if node_ids is not None else nodeIds
        if re is None or rn is None:
            raise TypeError("RunChain requires 'edge_ids'/'edgeIds' and 'node_ids'/'nodeIds'")
        object.__setattr__(self, "edge_ids", list(re))
        object.__setattr__(self, "node_ids", list(rn))

    @property
    def edgeIds(self) -> list[str]:
        return self.edge_ids

    @property
    def nodeIds(self) -> list[str]:
        return self.node_ids

    @property
    def end_a(self) -> str:
        return self.node_ids[0]

    @property
    def endA(self) -> str:
        return self.end_a

    @property
    def end_b(self) -> str:
        return self.node_ids[-1]

    @property
    def endB(self) -> str:
        return self.end_b

    @property
    def bend_ids(self) -> list[str]:
        return [] if len(self.node_ids) <= 2 else self.node_ids[1:-1]

    @property
    def bendIds(self) -> list[str]:
        return self.bend_ids


def _cmp_num(a: float, b: float) -> int:
    return -1 if a < b else (1 if a > b else 0)


def _edge_key(e: NetEdge, net: Network) -> tuple[float, float, float, float, float, float]:
    a = net.node_by_id(e.from_id)
    b = net.node_by_id(e.to_id)
    if a is None or b is None:
        return (float(e.service.index), math.inf, 0.0, 0.0, 0.0, 0.0)
    swap = _cmp_num(a.x, b.x) > 0 or (a.x == b.x and a.y > b.y)
    p = b if swap else a
    q = a if swap else b
    return (
        float(e.service.index),
        float(a.floor_index),
        p.x,
        p.y,
        q.x,
        q.y,
    )


def _cmp_key(
    a: tuple[float, ...],
    b: tuple[float, ...],
) -> int:
    for xa, xb in zip(a, b):
        c = _cmp_num(xa, xb)
        if c != 0:
            return c
    return 0


def compare_runs_geometrically(a: NetEdge, b: NetEdge, net: Network) -> int:
    """Compare two run edges by their geometric key (service index, floor, sorted endpoints)."""
    return _cmp_key(_edge_key(a, net), _edge_key(b, net))


compareRunsGeometrically = compare_runs_geometrically


def run_bend_chains(
    net: Network,
    *,
    through_inline_devices: bool = False,
    throughInlineDevices: bool | None = None,
) -> list[RunChain]:
    """Every [RunChain] of [net], sorted by head edge's geometric key."""
    through_inline = (
        throughInlineDevices
        if throughInlineDevices is not None
        else through_inline_devices
    )

    def bend(nid: str) -> bool:
        return is_bend_node(net, nid, allow_inline_device=through_inline)

    seen: set[str] = set()
    out: list[RunChain] = []

    def walk(start: str, first: NetEdge) -> tuple[list[str], list[str]]:
        edges = [first.id]
        nodes = [start]
        at = first.to_id if first.from_id == start else first.from_id
        edge = first
        nodes.append(at)
        while at != start and bend(at):
            next_edge = next(e for e in net.edges_at(at) if e.id != edge.id)
            edge = next_edge
            at = next_edge.to_id if next_edge.from_id == at else next_edge.from_id
            edges.append(next_edge.id)
            nodes.append(at)
        return (edges, nodes)

    def oriented(edges: list[str], nodes: list[str]) -> RunChain:
        a = net.node_by_id(nodes[0])
        b = net.node_by_id(nodes[-1])
        flip = False
        if a is not None and b is not None:
            flip = _cmp_num(a.x, b.x) > 0 or (a.x == b.x and a.y > b.y)
        if flip:
            return RunChain(edge_ids=list(reversed(edges)), node_ids=list(reversed(nodes)))
        return RunChain(edge_ids=edges, node_ids=nodes)

    for e in net.edges:
        if e.kind != EdgeKind.run or e.id in seen:
            continue
        if net.node_by_id(e.from_id) is None or net.node_by_id(e.to_id) is None:
            continue
        for start in (e.from_id, e.to_id):
            if e.id in seen or bend(start):
                continue
            edges, nodes = walk(start, e)
            seen.update(edges)
            out.append(oriented(edges, nodes))

    rest = [
        e
        for e in net.edges
        if e.kind == EdgeKind.run
        and e.id not in seen
        and net.node_by_id(e.from_id) is not None
        and net.node_by_id(e.to_id) is not None
    ]
    rest.sort(key=cmp_to_key(lambda x, y: compare_runs_geometrically(x, y, net)))
    for e in rest:
        if e.id in seen:
            continue
        edges, nodes = walk(e.from_id, e)
        seen.update(edges)
        out.append(RunChain(edge_ids=edges, node_ids=nodes))

    out.sort(
        key=cmp_to_key(
            lambda ca, cb: compare_runs_geometrically(
                net.edge_by_id(chain_head_edge_id(ca, net)),  # type: ignore[arg-type]
                net.edge_by_id(chain_head_edge_id(cb, net)),  # type: ignore[arg-type]
                net,
            )
        )
    )
    return out


runBendChains = run_bend_chains


def chain_head_edge_id(c: RunChain, net: Network) -> str:
    """The HEAD edge of [c] — the one edge a bent pipe is tagged / judged on."""
    if len(c.edge_ids) == 1:
        return c.edge_ids[0]
    a = net.node_by_id(c.end_a)
    b = net.node_by_id(c.end_b)
    ca = a is not None and node_carries_content(a)
    cb = b is not None and node_carries_content(b)
    if ca and not cb:
        return c.edge_ids[0]
    if cb and not ca:
        return c.edge_ids[-1]
    best = c.edge_ids[0]
    for eid in c.edge_ids[1:]:
        e = net.edge_by_id(eid)
        be = net.edge_by_id(best)
        if e is None or be is None:
            continue
        if compare_runs_geometrically(e, be, net) < 0:
            best = eid
    return best


chainHeadEdgeId = chain_head_edge_id


def chain_head_by_edge(
    net: Network,
    *,
    through_inline_devices: bool = False,
    throughInlineDevices: bool | None = None,
) -> dict[str, str]:
    """Edge id -> the head edge id of its chain ([chain_head_edge_id]). Risers are absent."""
    through_inline = (
        throughInlineDevices
        if throughInlineDevices is not None
        else through_inline_devices
    )
    out: dict[str, str] = {}
    for c in run_bend_chains(net, through_inline_devices=through_inline):
        head = chain_head_edge_id(c, net)
        for eid in c.edge_ids:
            out[eid] = head
    return out


chainHeadByEdge = chain_head_by_edge


def run_chain_of(net: Network, e: NetEdge) -> RunChain:
    """The [RunChain] run [e] belongs to, found by a LOCAL walk through bends."""
    if (
        e.kind != EdgeKind.run
        or net.node_by_id(e.from_id) is None
        or net.node_by_id(e.to_id) is None
    ):
        return RunChain(edge_ids=[e.id], node_ids=[e.from_id, e.to_id])

    def walk(at: str, edge: NetEdge, stop: str) -> tuple[list[str], list[str]]:
        edges: list[str] = []
        nodes: list[str] = []
        seen: set[str] = {stop, at}
        while is_bend_node(net, at):
            next_edge = next(x for x in net.edges_at(at) if x.id != edge.id)
            far = next_edge.to_id if next_edge.from_id == at else next_edge.from_id
            edges.append(next_edge.id)
            nodes.append(far)
            if far in seen:
                break
            seen.add(far)
            edge = next_edge
            at = far
        return (edges, nodes)

    fwd_e, fwd_n = walk(e.to_id, e, e.from_id)
    closed = bool(fwd_n) and fwd_n[-1] == e.from_id
    back_e, back_n = ([], []) if closed else walk(e.from_id, e, e.to_id)
    edges = [*reversed(back_e), e.id, *fwd_e]
    nodes = [*reversed(back_n), e.from_id, e.to_id, *fwd_n]
    a = net.node_by_id(nodes[0])
    b = net.node_by_id(nodes[-1])
    flip = (
        a is not None
        and b is not None
        and (_cmp_num(a.x, b.x) > 0 or (a.x == b.x and a.y > b.y))
    )
    if flip:
        return RunChain(edge_ids=list(reversed(edges)), node_ids=list(reversed(nodes)))
    return RunChain(edge_ids=edges, node_ids=nodes)


runChainOf = run_chain_of


def pipe_ends_of(net: Network, e: NetEdge) -> tuple[str, str]:
    """The two END node ids of the pipe run [e] belongs to."""
    c = run_chain_of(net, e)
    return (c.end_a, c.end_b)


pipeEndsOf = pipe_ends_of


def pipe_ends_by_edge(net: Network) -> dict[str, tuple[str, str]]:
    """Edge id -> the two END nodes of the pipe it belongs to."""
    out: dict[str, tuple[str, str]] = {}
    for c in run_bend_chains(net):
        for eid in c.edge_ids:
            out[eid] = (c.end_a, c.end_b)
    for e in net.edges:
        if e.id not in out:
            out[e.id] = (e.from_id, e.to_id)
    return out


pipeEndsByEdge = pipe_ends_by_edge


def neighbours_through_bends(net: Network, node_id: str) -> set[str]:
    """The nodes [node_id] is piped to, walking THROUGH bend nodes."""
    out: set[str] = set()
    for first in net.edges_at(node_id):
        edge = first
        at = first.to_id if first.from_id == node_id else first.from_id
        seen: set[str] = {node_id}
        while at != node_id and at not in seen and is_bend_node(net, at):
            seen.add(at)
            next_edge = next(e for e in net.edges_at(at) if e.id != edge.id)
            edge = next_edge
            at = next_edge.to_id if next_edge.from_id == at else next_edge.from_id
        if at != node_id:
            out.add(at)
    return out


neighboursThroughBends = neighbours_through_bends


def _step_toward(v: float, *, up: bool) -> float:
    """Next representable IEEE-754 double after [v], upward or downward."""
    if math.isnan(v) or math.isinf(v):
        return v
    return math.nextafter(v, math.inf if up else -math.inf)


def bend_node_between(
    *,
    id: str,
    a: NetNode,
    b: NetNode,
    x: float,
    y: float,
    service: ServiceType,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
) -> NetNode:
    """The ONE bend-minting rule: the node a new bend at ([x], [y]) on run [a]-[b] is created as."""
    bare = NetNode(
        id=id,
        sheet_id=a.sheet_id,
        x=x,
        y=y,
        floor_index=a.floor_index,
    )
    if service.regime == FlowRegime.gravity:
        return bare
    if building.levelCount == 0:
        return bare
    m = _default_mounting(mounting)
    z_a = run_connection_elevation(a, building, m).meters
    z_b = run_connection_elevation(b, building, m).meters
    z_c = building.ceilingElevationOf(a.floor_index, m).meters
    lo = min(z_a, z_b)
    hi = max(z_a, z_b)
    if abs(z_c - lo) <= 1e-6 or abs(z_c - hi) <= 1e-6:
        return bare
    surface = building.elevationOf(a.floor_index).meters
    mount = hi - surface
    for _ in range(4):
        if surface + mount == hi:
            break
        mount = _step_toward(mount, up=(surface + mount < hi))
    if surface + mount != hi:
        mount = hi - surface
    return bare.copy_with(mount_height=Length(mount))


bendNodeBetween = bend_node_between


@dataclass(frozen=True, init=False)
class ContractedNetwork:
    """Round L-6 — a network with every BENT pipe drawn as ONE edge."""

    network: Network
    legs_by_edge: dict[str, list[str]]
    end_of_bend: dict[str, str]

    def __init__(
        self,
        network: Network,
        legs_by_edge: Mapping[str, Sequence[str]] | None = None,
        end_of_bend: Mapping[str, str] | None = None,
        *,
        legsByEdge: Mapping[str, Sequence[str]] | None = None,
        endOfBend: Mapping[str, str] | None = None,
    ) -> None:
        rl = legs_by_edge if legs_by_edge is not None else legsByEdge
        re = end_of_bend if end_of_bend is not None else endOfBend
        object.__setattr__(self, "network", network)
        object.__setattr__(
            self,
            "legs_by_edge",
            {k: list(v) for k, v in rl.items()} if rl is not None else {},
        )
        object.__setattr__(
            self,
            "end_of_bend",
            dict(re) if re is not None else {},
        )

    @property
    def legsByEdge(self) -> dict[str, list[str]]:
        return self.legs_by_edge

    @property
    def endOfBend(self) -> dict[str, str]:
        return self.end_of_bend


def contract_bend_chains(
    net: Network,
    *,
    same_pipe: Callable[[NetEdge, NetEdge], bool] | None = None,
    samePipe: Callable[[NetEdge, NetEdge], bool] | None = None,
) -> ContractedNetwork:
    """[net] with every bend chain of >=2 legs replaced by ONE edge between its real ends."""
    same = (
        samePipe
        if samePipe is not None
        else (
            same_pipe
            if same_pipe is not None
            else lambda l_edge, h_edge: (
                l_edge.pipe_product == h_edge.pipe_product
                and l_edge.duct_product == h_edge.duct_product
                and l_edge.size_override == h_edge.size_override
            )
        )
    )
    replaced: dict[str, NetEdge] = {}
    drop_edges: set[str] = set()
    drop_nodes: set[str] = set()
    legs_by_edge: dict[str, list[str]] = {}
    end_of_bend: dict[str, str] = {}
    seen: set[str] = set()

    for n in net.nodes:
        if not is_bend_node(net, n.id):
            continue
        first = next(iter(net.edges_at(n.id)))
        if first.id in seen:
            continue
        chain = run_chain_of(net, first)
        seen.update(chain.edge_ids)
        if len(chain.edge_ids) < 2:
            continue
        if chain.end_a == chain.end_b:
            continue  # closed ring: leave as drawn
        head_id = chain_head_edge_id(chain, net)
        head = net.edge_by_id(head_id)
        assert head is not None
        legs = [net.edge_by_id(eid) for eid in chain.edge_ids]
        if not all(leg is not None and same(leg, head) for leg in legs):
            continue
        i = chain.edge_ids.index(head_id)
        forward = head.from_id == chain.node_ids[i]
        replaced[head_id] = head.copy_with(
            from_id=chain.end_a if forward else chain.end_b,
            to_id=chain.end_b if forward else chain.end_a,
        )
        legs_by_edge[head_id] = list(chain.edge_ids)
        for eid in chain.edge_ids:
            if eid != head_id:
                drop_edges.add(eid)
        for k in range(1, len(chain.node_ids) - 1):
            drop_nodes.add(chain.node_ids[k])
            end_of_bend[chain.node_ids[k]] = chain.end_a if k <= i else chain.end_b

    if not replaced:
        return ContractedNetwork(network=net)
    return ContractedNetwork(
        network=Network(
            nodes=[n for n in net.nodes if n.id not in drop_nodes],
            edges=[
                replaced.get(e.id, e)
                for e in net.edges
                if e.id not in drop_edges
            ],
        ),
        legs_by_edge=legs_by_edge,
        end_of_bend=end_of_bend,
    )


contractBendChains = contract_bend_chains
