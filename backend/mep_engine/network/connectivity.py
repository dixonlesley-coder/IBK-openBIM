"""Pure-Python network connectivity and supply-integrity detector.

Ported verbatim from packages/mechx_engine/lib/network/connectivity.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from .network import (
    FlowRegime,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    _DartEnum,
    is_supply_inlet_component,
)


def _is_fire_service(s: ServiceType) -> bool:
    return s == ServiceType.fireSprinkler or s == ServiceType.fireHydrant


class NetworkDefectKind(_DartEnum):
    """What kind of supply-integrity problem a component has."""

    noSource = "noSource"
    disconnectedIsland = "disconnectedIsland"
    mainsFed = "mainsFed"


@dataclass(frozen=True, init=False, slots=True)
class NetworkComponentDefect:
    """One detected supply-integrity defect on a connected component."""

    service: ServiceType
    node_ids: list[str]
    kind: NetworkDefectKind

    def __init__(
        self,
        *,
        service: ServiceType,
        node_ids: Sequence[str] | None = None,
        nodeIds: Sequence[str] | None = None,
        kind: NetworkDefectKind,
    ) -> None:
        nids = node_ids if node_ids is not None else nodeIds
        if nids is None:
            raise TypeError("NetworkComponentDefect requires node_ids/nodeIds")
        object.__setattr__(self, "service", service)
        object.__setattr__(self, "node_ids", list(nids))
        object.__setattr__(self, "kind", kind)

    @property
    def nodeIds(self) -> list[str]:
        return self.node_ids

    @property
    def is_no_source(self) -> bool:
        return self.kind == NetworkDefectKind.noSource

    @property
    def isNoSource(self) -> bool:
        return self.is_no_source

    @property
    def is_island(self) -> bool:
        return self.kind == NetworkDefectKind.disconnectedIsland

    @property
    def isIsland(self) -> bool:
        return self.is_island

    @property
    def is_mains_fed(self) -> bool:
        return self.kind == NetworkDefectKind.mainsFed

    @property
    def isMainsFed(self) -> bool:
        return self.is_mains_fed

    @property
    def representative_node_id(self) -> str | None:
        return self.node_ids[0] if self.node_ids else None

    @property
    def representativeNodeId(self) -> str | None:
        return self.representative_node_id


def network_connectivity_defects(net: Network) -> list[NetworkComponentDefect]:
    """Detect every supply-integrity defect in [net] across all PRESSURIZED/AIR services."""
    defects: list[NetworkComponentDefect] = []

    def class_of(s: ServiceType) -> object:
        return "fire" if _is_fire_service(s) else s

    classes: dict[object, list[ServiceType]] = {}
    for e in net.edges:
        if e.service.regime == FlowRegime.gravity:
            continue
        cls_key = class_of(e.service)
        bucket = classes.setdefault(cls_key, [])
        if e.service not in bucket:
            bucket.append(e.service)

    for members_list in classes.values():
        members = set(members_list)
        adjacency: dict[str, list[str]] = {}
        nodes: list[str] = []
        nodes_seen_set: set[str] = set()
        nodes_by_service: dict[ServiceType, set[str]] = {}
        for e in net.edges:
            if e.service not in members:
                continue
            for nid in (e.from_id, e.to_id):
                if nid not in nodes_seen_set:
                    nodes_seen_set.add(nid)
                    nodes.append(nid)
            adjacency.setdefault(e.from_id, []).append(e.to_id)
            adjacency.setdefault(e.to_id, []).append(e.from_id)
            svc_set = nodes_by_service.setdefault(e.service, set())
            svc_set.add(e.from_id)
            svc_set.add(e.to_id)

        def is_plant(nid: str) -> bool:
            n = net.node_by_id(nid)
            return n is not None and n.role == NodeRole.plant

        seen: set[str] = set()
        components: list[list[str]] = []
        for start in nodes:
            if start in seen:
                continue
            component: list[str] = []
            stack: list[str] = [start]
            seen.add(start)
            while stack:
                n = stack.pop()
                component.append(n)
                for other in adjacency.get(n, ()):
                    if other not in seen:
                        seen.add(other)
                        stack.append(other)
            component.sort()
            components.append(component)

        is_fire = any(_is_fire_service(s) for s in members)
        is_water = (
            ServiceType.coldWater in members
            or ServiceType.hotWater in members
            or is_fire
        )

        def is_mains_entry(nid: str) -> bool:
            if not is_water:
                return False
            node = net.node_by_id(nid)
            return (
                node is not None
                and node.component == NodeComponent.waterMeter
                and len(adjacency.get(nid, ())) == 1
            )

        def mains_fed(c: list[str]) -> bool:
            return any(is_mains_entry(nid) for nid in c)

        service_has_plant = any(
            any(is_plant(nid) for nid in c) or mains_fed(c) for c in components
        )

        ordered = sorted(members, key=lambda s: s.index)
        for component in components:
            if not component:
                continue
            if is_fire:
                if any(
                    is_plant(nid)
                    and not is_supply_inlet_component(
                        net.node_by_id(nid).component  # type: ignore[union-attr]
                        if net.node_by_id(nid) is not None
                        else None
                    )
                    for nid in component
                ):
                    continue
                if not mains_fed(component) and any(is_plant(nid) for nid in component):
                    continue
            elif any(is_plant(nid) for nid in component):
                continue

            kind = (
                NetworkDefectKind.mainsFed
                if mains_fed(component)
                else (
                    NetworkDefectKind.disconnectedIsland
                    if service_has_plant
                    else NetworkDefectKind.noSource
                )
            )
            for service in ordered:
                own = nodes_by_service[service]
                ids = (
                    component
                    if len(members) == 1
                    else [nid for nid in component if nid in own]
                )
                if not ids:
                    continue
                defects.append(
                    NetworkComponentDefect(
                        service=service,
                        node_ids=ids,
                        kind=kind,
                    )
                )

    return defects


networkConnectivityDefects = network_connectivity_defects


class NetworkElementDefectKind(_DartEnum):
    """Per-element (node-level) connectivity problem."""

    looseEnd = "looseEnd"
    orphan = "orphan"


@dataclass(frozen=True, init=False, slots=True)
class NetworkElementDefect:
    """One per-node connectivity defect."""

    node_id: str
    service: ServiceType | None
    kind: NetworkElementDefectKind

    def __init__(
        self,
        *,
        node_id: str | None = None,
        nodeId: str | None = None,
        service: ServiceType | None = None,
        kind: NetworkElementDefectKind,
    ) -> None:
        nid = node_id if node_id is not None else nodeId
        if nid is None:
            raise TypeError("NetworkElementDefect requires node_id/nodeId")
        object.__setattr__(self, "node_id", nid)
        object.__setattr__(self, "service", service)
        object.__setattr__(self, "kind", kind)

    @property
    def nodeId(self) -> str:
        return self.node_id

    @property
    def is_orphan(self) -> bool:
        return self.kind == NetworkElementDefectKind.orphan

    @property
    def isOrphan(self) -> bool:
        return self.is_orphan

    @property
    def is_loose_end(self) -> bool:
        return self.kind == NetworkElementDefectKind.looseEnd

    @property
    def isLooseEnd(self) -> bool:
        return self.is_loose_end


def _is_valid_termination(node: NetNode) -> bool:
    return (
        node.role != NodeRole.main
        or node.fixture is not None
        or node.custom_fixture_id is not None
        or node.airflow is not None
        or node.roof_area_m2 is not None
        or node.component is not None
    )


def _is_air_unit_component(c: NodeComponent | None) -> bool:
    return c in (
        NodeComponent.ahu,
        NodeComponent.fcu,
        NodeComponent.supplyFan,
        NodeComponent.exhaustFan,
        NodeComponent.acCassette,
        NodeComponent.acSplitWall,
        NodeComponent.acDucted,
    )


def _air_open_boundary_leaves(net: Network) -> set[str]:
    """Resolve sizer's airOpenBoundaryLeaves(net); fallback if network_sizing isn't loaded yet."""
    try:
        from ..sizing import network_sizing as _ns

        fn = getattr(_ns, "air_open_boundary_leaves", None) or getattr(
            _ns, "airOpenBoundaryLeaves", None
        )
        if fn is not None:
            return set(fn(net))
    except ImportError:
        pass
    return _fallback_air_open_boundary_leaves(net)


def _fallback_air_open_boundary_leaves(net: Network) -> set[str]:
    """Minimal pure-graph fallback mirroring network_sizing.airOpenBoundaryLeaves when sizing is absent."""
    from .network import is_air_source_unit_component

    out: set[str] = set()
    for service in (ServiceType.duct, ServiceType.returnAir, ServiceType.exhaust):
        adj: dict[str, list[NetEdge]] = {}
        for e in net.edges:
            if e.service != service:
                continue
            adj.setdefault(e.from_id, []).append(e)
            if e.to_id != e.from_id:
                adj.setdefault(e.to_id, []).append(e)
        seen: set[str] = set()
        for start in sorted(adj.keys()):
            if start in seen:
                continue
            comp: list[str] = []
            stack = [start]
            seen.add(start)
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for edge in adj.get(cur, ()):
                    other = edge.to_id if edge.from_id == cur else edge.from_id
                    if other not in seen:
                        seen.add(other)
                        stack.append(other)
            plants = [
                nid
                for nid in sorted(comp)
                if net.node_by_id(nid) is not None
                and net.node_by_id(nid).role == NodeRole.plant  # type: ignore[union-attr]
            ]
            if not plants:
                continue
            sources = [
                nid
                for nid in plants
                if is_air_source_unit_component(net.node_by_id(nid).component)  # type: ignore[union-attr]
            ]
            root_id = sources[0] if sources else plants[0]
            root_node = net.node_by_id(root_id)
            if root_node is None or not _is_air_unit_component(root_node.component):
                continue
            for first_edge in adj.get(root_id, ()):
                here = root_id
                edge = first_edge
                walk_seen = {root_id}
                while True:
                    nxt = edge.to_id if edge.from_id == here else edge.from_id
                    if nxt in walk_seen:
                        break
                    walk_seen.add(nxt)
                    n = net.node_by_id(nxt)
                    if n is None:
                        break
                    onward = [e for e in adj.get(nxt, ()) if e.id != edge.id]
                    if not onward:
                        if (
                            n.role == NodeRole.main
                            and n.component is None
                            and n.airflow is None
                        ):
                            out.add(nxt)
                        break
                    c = n.component
                    damper = c in (
                        NodeComponent.motorizedDamper,
                        NodeComponent.volumeDamper,
                        NodeComponent.fireDamper,
                    )
                    if not damper or n.airflow is not None or len(onward) != 1:
                        break
                    here = nxt
                    edge = onward[0]
    return out


def is_air_open_boundary_leaf(net: Network, leaf_id: str) -> bool:
    """Round 31 / 32 — whether bare degree-1 node [leaf_id] is an air unit's open boundary."""
    leaf = net.node_by_id(leaf_id)
    if (
        leaf is None
        or leaf.role != NodeRole.main
        or leaf.component is not None
        or leaf.airflow is not None
    ):
        return False
    first = list(net.edges_at(leaf_id))
    if len(first) != 1 or first[0].service.regime != FlowRegime.air:
        return False
    edge = first[0]
    here = leaf_id
    seen: set[str] = {leaf_id}
    while True:
        nxt = edge.to_id if edge.from_id == here else edge.from_id
        if nxt in seen:
            return False
        seen.add(nxt)
        n = net.node_by_id(nxt)
        if n is None:
            return False
        if n.role == NodeRole.plant:
            return _is_air_unit_component(n.component) and (
                leaf_id in _air_open_boundary_leaves(net)
            )
        c = n.component
        damper = c in (
            NodeComponent.motorizedDamper,
            NodeComponent.volumeDamper,
            NodeComponent.fireDamper,
        )
        onward = [e for e in net.edges_at(nxt) if e.id != edge.id]
        if not damper or n.airflow is not None or len(onward) != 1:
            return False
        here = nxt
        edge = onward[0]


isAirOpenBoundaryLeaf = is_air_open_boundary_leaf


def is_self_contained_ac_unit(c: NodeComponent | None) -> bool:
    """Reference shophouse F4 — cassette or split-wall AC unit."""
    return c == NodeComponent.acCassette or c == NodeComponent.acSplitWall


isSelfContainedAcUnit = is_self_contained_ac_unit


def network_element_defects(
    net: Network,
    *,
    self_contained_units_in_rooms: Iterable[str] | None = None,
    selfContainedUnitsInRooms: Iterable[str] | None = None,
) -> list[NetworkElementDefect]:
    """Detect every per-element connectivity defect (orphan / looseEnd) in [net]."""
    sc_raw = (
        self_contained_units_in_rooms
        if self_contained_units_in_rooms is not None
        else selfContainedUnitsInRooms
    )
    sc_in_rooms: set[str] = set(sc_raw) if sc_raw is not None else set()

    incident: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        incident.setdefault(e.from_id, []).append(e)
        if e.to_id != e.from_id:
            incident.setdefault(e.to_id, []).append(e)

    defects: list[NetworkElementDefect] = []
    for node in net.nodes:
        edges = incident.get(node.id)
        degree = len(edges) if edges is not None else 0
        if degree == 0:
            if is_self_contained_ac_unit(node.component) and node.id in sc_in_rooms:
                continue
            defects.append(
                NetworkElementDefect(
                    node_id=node.id,
                    kind=NetworkElementDefectKind.orphan,
                )
            )
        elif (
            degree == 1
            and edges is not None
            and node.role == NodeRole.main
            and edges[0].service.regime != FlowRegime.gravity
            and not _is_valid_termination(node)
            and not is_air_open_boundary_leaf(net, node.id)
        ):
            defects.append(
                NetworkElementDefect(
                    node_id=node.id,
                    service=edges[0].service,
                    kind=NetworkElementDefectKind.looseEnd,
                )
            )

    defects.sort(key=lambda d: d.node_id)
    return defects


networkElementDefects = network_element_defects
