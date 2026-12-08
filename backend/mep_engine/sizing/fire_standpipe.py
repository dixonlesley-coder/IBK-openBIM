"""§P5 Fire standpipe / hydrant system + fire-pump sizing module.

Ported verbatim from packages/mechx_engine/lib/sizing/fire_standpipe.dart
(plus fire_minimum_diameter from network_sizing.dart for SizingContext.fire_minimum_for).
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..geometry.building import BuildingLevels
from ..hydraulics import head_from_pressure, hydraulic_power, shaft_power
from ..network.network import (
    EdgeKind,
    NetEdge,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    is_supply_inlet_component,
    kHoseOutletHeightM,
)
from ..units import Diameter, FlowRate, Head, Length, Power, Pressure
from ._types import DartStrEnum, dual_dataclass, dual_kwargs, export_camel_aliases
from .fire_sprinkler import k_min_sprinkler_pipe_diameter_mm

try:
    from ..standards.sni import StandardValue, VerificationStatus
except ImportError:
    from ..standards.profile import StandardValue, VerificationStatus

# Re-export kHoseOutletHeightM / k_hose_outlet_height_m (declared in network/network.py).
k_hose_outlet_height_m: float = kHoseOutletHeightM

# ── Unit conversion ──────────────────────────────────────────────────────────

_US_GALLON_TO_LITRE: float = 3.785411784


# ── Standpipe class ──────────────────────────────────────────────────────────


class StandpipeClass(DartStrEnum):
    """Standpipe system class per SNI 03-1745-2000 §4."""

    classI = "classI"
    classII = "classII"
    classIII = "classIII"

    # Pythonic snake_case enum aliases
    class_i = "classI"
    class_ii = "classII"
    class_iii = "classIII"


def _coerce_standpipe_class(cls: StandpipeClass | str) -> StandpipeClass:
    if isinstance(cls, StandpipeClass):
        return cls
    return StandpipeClass(cls)


# ── Design constants (SNI 03-1745-2000) ──────────────────────────────────────

k_first_riser_flow_lpm: float = 500.0 * _US_GALLON_TO_LITRE  # ≈ 1893 L/min
kFirstRiserFlowLpm: float = k_first_riser_flow_lpm

k_additional_riser_flow_lpm: float = 250.0 * _US_GALLON_TO_LITRE  # ≈ 946 L/min
kAdditionalRiserFlowLpm: float = k_additional_riser_flow_lpm

k_max_standpipe_flow_lpm: float = 1250.0 * _US_GALLON_TO_LITRE  # ≈ 4732 L/min
kMaxStandpipeFlowLpm: float = k_max_standpipe_flow_lpm

# Round 49 — Class II (occupant hose-station / hose-reel) standpipe flow: 100 gpm.
k_class_ii_standpipe_flow_lpm: float = 100.0 * _US_GALLON_TO_LITRE  # ≈ 379 L/min
kClassIIStandpipeFlowLpm: float = k_class_ii_standpipe_flow_lpm

# Round 49 — minimum riser (mm) of a Class II hose-station system.
k_min_class_ii_riser_diameter_mm: float = 50.0
kMinClassIIRiserDiameterMm: float = k_min_class_ii_riser_diameter_mm

# Round 49 — minimum horizontal run (mm) feeding a Class II 40 mm hose station / hose reel.
k_min_hose_station_branch_diameter_mm: float = 40.0
kMinHoseStationBranchDiameterMm: float = k_min_hose_station_branch_diameter_mm

# Minimum residual pressure at the most remote 65 mm (Class I/III) outlet, kPa.
k_residual_pressure_class_i_kpa: float = 690.0
kResidualPressureClassIKpa: float = k_residual_pressure_class_i_kpa

# Minimum residual pressure at the most remote 40 mm (Class II) outlet, kPa.
k_residual_pressure_class_ii_kpa: float = 450.0
kResidualPressureClassIIKpa: float = k_residual_pressure_class_ii_kpa

# Minimum standpipe (riser) diameter for Class I and Class III systems (mm).
k_min_riser_diameter_mm: float = 100.0
kMinRiserDiameterMm: float = k_min_riser_diameter_mm

# Minimum nominal diameter (mm) of a drawn HORIZONTAL hydrant run.
k_min_hydrant_branch_diameter_mm: float = 65.0
kMinHydrantBranchDiameterMm: float = k_min_hydrant_branch_diameter_mm

# Round 61 — YARD (pillar / hidran halaman) hydrant design flow (L/s).
k_yard_hydrant_flow_lps: float = 38.0
kYardHydrantFlowLps: float = k_yard_hydrant_flow_lps

# Round 61 — residual at the yard hydrant outlet (kPa).
k_yard_hydrant_residual_kpa: float = 350.0
kYardHydrantResidualKpa: float = k_yard_hydrant_residual_kpa

# Round 61 — minimum bore of a private fire service main and yard hydrant lateral (mm).
k_min_yard_main_diameter_mm: float = 150.0
kMinYardMainDiameterMm: float = k_min_yard_main_diameter_mm

# Round 61 — unverified items behind the yard hydrant basis.
yard_hydrant_verify_checklist: list[StandardValue[Any]] = [
    StandardValue(
        k_yard_hydrant_flow_lps,
        unit="L/s",
        citation="SNI 03-1735-2000 — yard (pillar) hydrant flow",
        note=(
            "The yard hydrant supply delivers 38 L/s; secondary source "
            "pending the official clause."
        ),
    ),
    StandardValue(
        k_yard_hydrant_residual_kpa,
        unit="kPa",
        citation="SNI 03-1735-2000 — yard hydrant residual pressure",
        note=(
            "3.5 bar (350 kPa) at the yard hydrant outlet; secondary source "
            "pending the official clause."
        ),
    ),
    StandardValue(
        k_min_yard_main_diameter_mm,
        unit="mm",
        citation="NFPA 24 10.1.1 — private fire service main minimum",
        status=VerificationStatus.notAnSniClause,
        note=(
            "Yard fire mains and hydrant laterals are at least 6 in (DN150) "
            "(NFPA 24); confirm against the SNI 03-1735 practice adopted."
        ),
    ),
]
yardHydrantVerifyChecklist = yard_hydrant_verify_checklist

# Round 37 — minimum nominal diameter (mm) of the FDC inlet pipe.
k_fdc_min_bore_mm: float = 100.0
kFdcMinBoreMm: float = k_fdc_min_bore_mm

# Round 21 — fire velocity cap (m/s).
k_max_fire_velocity_mps: float = 6.0
kMaxFireVelocityMps: float = k_max_fire_velocity_mps


@dual_kwargs
def fire_minimum_diameter(
    edge: NetEdge,
    *,
    hose_station: bool = False,
    standpipe: bool = False,
) -> Diameter | None:
    """Code-minimum pipe diameter for a FIRE edge, or None for any other service."""
    if edge.service == ServiceType.fireSprinkler and not standpipe:
        return Diameter.mm(k_min_sprinkler_pipe_diameter_mm)
    if edge.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler):
        if edge.kind == EdgeKind.riser:
            return Diameter.mm(
                k_min_class_ii_riser_diameter_mm
                if hose_station
                else k_min_riser_diameter_mm
            )
        return Diameter.mm(
            k_min_hose_station_branch_diameter_mm
            if hose_station
            else k_min_hydrant_branch_diameter_mm
        )
    return None


def residual_pressure_kpa(cls: StandpipeClass) -> float:
    """Minimum residual pressure required at the topmost outlet for cls, in kPa."""
    c = _coerce_standpipe_class(cls)
    if c in (StandpipeClass.classI, StandpipeClass.classIII):
        return k_residual_pressure_class_i_kpa
    if c == StandpipeClass.classII:
        return k_residual_pressure_class_ii_kpa
    raise ValueError(f"Unsupported StandpipeClass: {cls!r}")


# ── Flow-demand helper ────────────────────────────────────────────────────────


@dual_kwargs
def standpipe_flow(
    risers: int,
    standpipe_class: StandpipeClass = StandpipeClass.classI,
) -> FlowRate:
    """Total standpipe system flow demand for risers active risers (SNI 03-1745-2000)."""
    assert risers >= 1, "risers must be >= 1"
    cls = _coerce_standpipe_class(standpipe_class)
    if cls == StandpipeClass.classII:
        return FlowRate.liters_per_minute(k_class_ii_standpipe_flow_lpm)
    raw_lpm = k_first_riser_flow_lpm + k_additional_riser_flow_lpm * (risers - 1)
    lpm = min(max(raw_lpm, k_first_riser_flow_lpm), k_max_standpipe_flow_lpm)
    return FlowRate.liters_per_minute(lpm)


def drawn_standpipe_riser_count(net: Network) -> int:
    """Round 21 / 22 / 28 / 53 — number of parallel standpipe risers across rating systems."""
    from .fire_index_friction import fire_rating_systems

    best = 1
    for s in fire_rating_systems(net):
        best = max(best, parallel_standpipe_count(net, s.edges))
    return best


def parallel_standpipe_count(net: Network, edges: Iterable[NetEdge]) -> int:
    """Round 22..61 — number of standpipe stacks among edges that run in PARALLEL."""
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

    edge_list = list(edges)
    risers: list[NetEdge] = [
        e
        for e in edge_list
        if e.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler)
        and e.kind == EdgeKind.riser
    ]
    hydrant_riser_nodes: set[str] = set()
    for e in risers:
        if e.service == ServiceType.fireHydrant:
            hydrant_riser_nodes.add(e.from_id)
            hydrant_riser_nodes.add(e.to_id)

    for e in risers:
        parent.setdefault(e.from_id, e.from_id)
        parent.setdefault(e.to_id, e.to_id)
        a = find(e.from_id)
        b = find(e.to_id)
        if a != b:
            parent[a] = b

    if not parent:
        return 0

    floor_of: dict[str, int] = {n.id: n.floor_index for n in net.nodes}
    lo: dict[str, int] = {}
    hi: dict[str, int] = {}
    for nid in parent:
        root = find(nid)
        f = floor_of.get(nid, 0)
        lo[root] = min(lo[root], f) if root in lo else f
        hi[root] = max(hi[root], f) if root in hi else f

    node_by_id = {n.id: n for n in net.nodes}

    def is_hose_outlet(nid: str) -> bool:
        n = node_by_id.get(nid)
        return (
            n is not None
            and n.role == NodeRole.fixture
            and n.component in (NodeComponent.hydrantBox, NodeComponent.hoseReel)
        )

    fire_adj: dict[str, list[str]] = {}
    full_parent: dict[str, str] = {}

    def find_full(x: str) -> str:
        r = x
        while full_parent[r] != r:
            r = full_parent[r]
        return r

    for e in net.edges:
        if e.service not in (ServiceType.fireHydrant, ServiceType.fireSprinkler):
            continue
        fire_adj.setdefault(e.from_id, []).append(e.to_id)
        fire_adj.setdefault(e.to_id, []).append(e.from_id)
        if e.kind != EdgeKind.riser:
            continue
        full_parent.setdefault(e.from_id, e.from_id)
        full_parent.setdefault(e.to_id, e.to_id)
        a = find_full(e.from_id)
        b = find_full(e.to_id)
        if a != b:
            full_parent[a] = b

    full_lo: dict[str, int] = {}
    full_hi: dict[str, int] = {}
    for nid in full_parent:
        r = find_full(nid)
        f = floor_of.get(nid, 0)
        full_lo[r] = min(full_lo[r], f) if r in full_lo else f
        full_hi[r] = max(full_hi[r], f) if r in full_hi else f

    sources: list[str] = [
        nid
        for nid in fire_adj
        if (n := node_by_id.get(nid)) is not None
        and n.role == NodeRole.plant
        and not is_supply_inlet_component(n.component)
    ]

    def is_inlet_riser(root: str) -> bool:
        members = [nid for nid in parent if find(nid) == root]
        inlet = False
        seen: set[str] = set(members)
        queue: list[str] = []
        for nid in members:
            n = node_by_id.get(nid)
            if is_supply_inlet_component(n.component if n is not None else None):
                inlet = True
            if is_hose_outlet(nid):
                return False
            if floor_of.get(nid, 0) > lo[root]:
                queue.append(nid)
        i = 0
        while i < len(queue):
            for o in fire_adj.get(queue[i], ()):
                if o in seen:
                    continue
                seen.add(o)
                if o in full_parent:
                    continue  # another riser: a wall
                if is_hose_outlet(o):
                    return False
                n = node_by_id.get(o)
                if is_supply_inlet_component(n.component if n is not None else None):
                    inlet = True
                if n is not None and n.role == NodeRole.plant:
                    continue
                queue.append(o)
            i += 1
        return inlet

    full_hydrant_adj: dict[str, list[str]] = {}
    for e in net.edges:
        if e.service != ServiceType.fireHydrant:
            continue
        full_hydrant_adj.setdefault(e.from_id, []).append(e.to_id)
        full_hydrant_adj.setdefault(e.to_id, []).append(e.from_id)

    members_of: dict[str, set[str]] = {}
    for nid in parent:
        members_of.setdefault(find(nid), set()).add(nid)

    cycle_nodes = _fire_ring_nodes(net)
    full_hydrant_riser_nodes: set[str] = set()
    for e in net.edges:
        if e.service == ServiceType.fireHydrant and e.kind == EdgeKind.riser:
            full_hydrant_riser_nodes.add(e.from_id)
            full_hydrant_riser_nodes.add(e.to_id)

    def outlet_floors_of(
        members: set[str],
        *,
        hydrant: bool,
        base: int,
    ) -> set[int]:
        own_full: set[str] = {find_full(nid) for nid in members}
        floors: set[int] = set()

        def walk(seeds: Iterable[str], *, from_base: bool) -> None:
            seen: set[str] = set(members)
            queue: list[str] = list(seeds)
            i = 0
            while i < len(queue):
                for o in full_hydrant_adj.get(queue[i], ()):
                    if from_base and o in cycle_nodes and o not in members:
                        continue  # another ring node: the ring's own outlets
                    if o in seen:
                        continue
                    seen.add(o)
                    if o in full_parent and find_full(o) not in own_full:
                        continue  # another riser: a wall
                    if is_hose_outlet(o):
                        floors.add(floor_of.get(o, 0))
                        continue  # an outlet ends the walk
                    n = node_by_id.get(o)
                    if n is not None and n.role == NodeRole.plant:
                        continue
                    queue.append(o)
                i += 1

        upper: list[str] = []
        lower: list[str] = []
        for nid in members:
            f = floor_of.get(nid, 0)
            if not hydrant and f <= base:
                continue
            if is_hose_outlet(nid):
                floors.add(f)
            (lower if f <= base else upper).append(nid)
        walk(upper, from_base=False)
        walk(lower, from_base=True)
        return floors

    def own_outlet_floors(root: str) -> set[int]:
        members = members_of[root]
        return outlet_floors_of(
            members,
            hydrant=any(nid in hydrant_riser_nodes for nid in members),
            base=lo[root],
        )

    system_of = _fire_system_labels(net)

    def system_labels_of(members: Iterable[str]) -> set[int]:
        return {system_of[nid] for nid in members if nid in system_of}

    full_members: dict[str, set[str]] = {}
    for nid in full_parent:
        full_members.setdefault(find_full(nid), set()).add(nid)

    tall: list[tuple[str, int, int, set[int]]] = []
    for r, members in full_members.items():
        floors = outlet_floors_of(
            members,
            hydrant=any(nid in full_hydrant_riser_nodes for nid in members),
            base=full_lo[r],
        )
        if not floors:
            continue
        if full_hi[r] - full_lo[r] < 2 and len(floors) < 2:
            continue
        from_floor = max(full_lo[r], min(floors) - 1)
        tall.append((r, from_floor, full_hi[r], system_labels_of(members)))

    def drop_of_tall_stack(root: str) -> bool:
        members = members_of[root]
        own = {find_full(nid) for nid in members}
        a = lo[root]
        sys_labels = system_labels_of(members)
        for r, from_f, to_f, s in tall:
            if r in own or not any(lbl in sys_labels for lbl in s):
                continue
            if from_f <= a and to_f >= a + 1:
                return True
        return False

    riser_edge_ids: set[str] = {
        e.id
        for e in net.edges
        if e.kind == EdgeKind.riser
        and e.service in (ServiceType.fireHydrant, ServiceType.fireSprinkler)
    }
    fire_edge_adj: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if e.service not in (ServiceType.fireHydrant, ServiceType.fireSprinkler):
            continue
        fire_edge_adj.setdefault(e.from_id, []).append(e)
        fire_edge_adj.setdefault(e.to_id, []).append(e)

    def on_ring(root: str) -> bool:
        members = members_of[root]
        bottom = {nid for nid in members if floor_of.get(nid, 0) == lo[root]}
        top = {nid for nid in members if floor_of.get(nid, 0) == hi[root]}

        def own_riser(x: NetEdge) -> bool:
            return (
                x.id in riser_edge_ids
                and x.from_id in members
                and x.to_id in members
            )

        seen: set[str] = set(bottom)
        queue: list[str] = list(bottom)
        i = 0
        while i < len(queue):
            cur = queue[i]
            for x in fire_edge_adj.get(cur, ()):
                if own_riser(x):
                    continue
                o = x.to_id if x.from_id == cur else x.from_id
                if o in top:
                    return True
                if o not in seen:
                    seen.add(o)
                    queue.append(o)
            i += 1
        return False

    def is_branch_drop(root: str) -> bool:
        a = lo[root]
        if hi[root] != a + 1 or not sources:
            return False
        members = members_of[root]
        own = {find_full(nid) for nid in members}

        def blocks(nid: str) -> bool:
            if nid not in full_parent:
                return False
            r = find_full(nid)
            return (
                r not in own
                and full_lo[r] <= a
                and full_hi[r] >= a + 1
                and floor_of.get(nid, 0) > full_lo[r]
            )

        def reaches(*, blocked: bool) -> bool:
            seen: set[str] = set(sources)
            queue: list[str] = list(sources)
            i = 0
            while i < len(queue):
                cur = queue[i]
                if cur in members:
                    return True
                if blocked and blocks(cur):
                    i += 1
                    continue
                for o in fire_adj.get(cur, ()):
                    if o not in seen:
                        seen.add(o)
                        queue.append(o)
                i += 1
            return False

        return on_ring(root) and reaches(blocked=False) and not reaches(blocked=True)

    is_stack: set[str] = set()
    serve_from: dict[str, int] = {}
    for root in members_of:
        floors = own_outlet_floors(root)
        if not floors:
            continue
        if hi[root] == lo[root] + 1 and len(floors) < 2 and drop_of_tall_stack(root):
            continue
        is_stack.add(root)
        min_out = min(floors)
        serve_from[root] = max(lo[root], min_out - 1)

    is_stack = {
        r for r in is_stack if not (is_inlet_riser(r) or is_branch_drop(r))
    }
    lo = {r: v for r, v in lo.items() if r in is_stack}
    if not lo:
        return 0

    cover: dict[int, int] = {}
    best = 0
    for root in lo:
        a = serve_from.get(root, lo[root])
        b = hi[root]
        if b <= a:
            best = max(best, 1)
            continue
        for f in range(a, b):
            c = cover.get(f, 0) + 1
            cover[f] = c
            if c > best:
                best = c
    return best


def _fire_ring_nodes(net: Network) -> set[str]:
    """Round 60 — nodes on a cycle of the fire network with every RISER edge removed."""
    adj: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if e.service not in (ServiceType.fireHydrant, ServiceType.fireSprinkler):
            continue
        if e.kind == EdgeKind.riser or e.from_id == e.to_id:
            continue
        adj.setdefault(e.from_id, []).append(e)
        adj.setdefault(e.to_id, []).append(e)

    disc: dict[str, int] = {}
    low: dict[str, int] = {}
    bridges: set[str] = set()
    t = 0
    for s in sorted(adj.keys()):
        if s in disc:
            continue
        stack: list[tuple[str, str | None, int]] = [(s, None, 0)]
        disc[s] = low[s] = t
        t += 1
        while stack:
            u, pe, i = stack[-1]
            lst = adj[u]
            if i < len(lst):
                stack[-1] = (u, pe, i + 1)
                e = lst[i]
                if e.id == pe:
                    continue
                v = e.to_id if e.from_id == u else e.from_id
                if v not in disc:
                    disc[v] = low[v] = t
                    t += 1
                    stack.append((v, e.id, 0))
                else:
                    low[u] = min(low[u], disc[v])
            else:
                stack.pop()
                if stack:
                    p = stack[-1][0]
                    low[p] = min(low[p], low[u])
                    if low[u] > disc[p] and pe is not None:
                        bridges.add(pe)

    out: set[str] = set()
    for lst in adj.values():
        for e in lst:
            if e.id not in bridges:
                out.add(e.from_id)
                out.add(e.to_id)
    return out


def _fire_system_labels(net: Network) -> dict[str, int]:
    """Round 60 / 61 — fire-system label per fire node (never passing through a storage tank)."""
    from .fire_index_friction import is_fire_system_boundary

    by_id = {n.id: n for n in net.nodes}
    adj: dict[str, list[str]] = {}
    for e in net.edges:
        if e.service not in (ServiceType.fireHydrant, ServiceType.fireSprinkler):
            continue
        adj.setdefault(e.from_id, []).append(e.to_id)
        adj.setdefault(e.to_id, []).append(e.from_id)

    label: dict[str, int] = {}
    nxt = 0
    for s in sorted(adj.keys()):
        if s in label or is_fire_system_boundary(by_id.get(s)):
            continue
        lbl = nxt
        nxt += 1
        label[s] = lbl
        queue = [s]
        i = 0
        while i < len(queue):
            cur = queue[i]
            for o in adj.get(cur, ()):
                if o in label or is_fire_system_boundary(by_id.get(o)):
                    continue
                label[o] = lbl
                queue.append(o)
            i += 1
    return label


# ── Static lift from the building geometry ───────────────────────────────────


@dual_kwargs
def standpipe_static_lift(
    building: BuildingLevels,
    hose_outlet_height: Length = Length(kHoseOutletHeightM),
) -> Length:
    """Elevation from the pump datum (floor 0) to the topmost hose outlet (§10)."""
    if not building.floors:
        return Length(0.0)
    top = len(building.floors) - 1
    return Length(
        building.elevation_of(top).meters
        - building.elevation_of(0).meters
        + hose_outlet_height.meters
    )


# ── Design result ─────────────────────────────────────────────────────────────


@dual_dataclass
class FireStandpipeDesign:
    """All quantities produced by design_standpipe for one fire standpipe system."""

    standpipe_class: StandpipeClass
    required_flow: FlowRate
    top_residual_pressure: Pressure
    min_riser_diameter: Diameter
    pump_head: Head
    pump_hydraulic_power: Power
    pump_shaft_power: Power


# ── Public sizing API ─────────────────────────────────────────────────────────


@dual_kwargs
def design_standpipe(
    risers: int,
    building_height: Length,
    standpipe_class: StandpipeClass = StandpipeClass.classI,
    friction_allowance: Head = Head(15.0),
    pump_efficiency: float = 0.70,
    index_path_friction: Head | None = None,
) -> FireStandpipeDesign:
    """Size a fire standpipe + pump system for risers and topmost-outlet building_height."""
    assert risers >= 1, "risers must be >= 1"
    cls = _coerce_standpipe_class(standpipe_class)
    if (
        index_path_friction is not None
        and index_path_friction.meters > friction_allowance.meters
    ):
        friction_allowance = index_path_friction
    assert 0.0 < pump_efficiency <= 1.0, "pumpEfficiency must be in (0, 1]"

    required_flow = standpipe_flow(risers, standpipe_class=cls)
    top_residual = Pressure.kilo_pascals(residual_pressure_kpa(cls))
    residual_head = head_from_pressure(top_residual)

    total_head_meters = (
        building_height.meters + friction_allowance.meters + residual_head.meters
    )
    pump_head = Head(total_head_meters)

    pump_hydraulic_pwr = hydraulic_power(flow=required_flow, head=pump_head)
    pump_shaft_pwr = shaft_power(
        flow=required_flow,
        head=pump_head,
        efficiency=pump_efficiency,
    )

    min_riser_dn = (
        k_min_class_ii_riser_diameter_mm
        if cls == StandpipeClass.classII
        else k_min_riser_diameter_mm
    )

    return FireStandpipeDesign(
        standpipe_class=cls,
        required_flow=required_flow,
        top_residual_pressure=top_residual,
        min_riser_diameter=Diameter.mm(min_riser_dn),
        pump_head=pump_head,
        pump_hydraulic_power=pump_hydraulic_pwr,
        pump_shaft_power=pump_shaft_pwr,
    )


fire_pump_basis_verify_checklist: list[StandardValue[Any]] = [
    StandardValue(
        k_max_fire_velocity_mps,
        unit="m/s",
        citation="Fire-pipe velocity cap (EN 12845 valves 6 m/s; NFPA 13 none)",
        status=VerificationStatus.notAnSniClause,
        note=(
            "Sprinkler + hydrant pipes are sized to 6 m/s, not the 2.0 m/s "
            "domestic SNI 03-7065 limit (a fire system runs only in a fire); "
            "the code-minimum diameters still apply. General fire-engineering "
            "practice — confirm vs SNI 03-3989 / 03-1745."
        ),
    ),
    StandardValue(
        15.0,
        unit="m",
        citation="Standpipe friction allowance (designStandpipe default)",
        status=VerificationStatus.notAnSniClause,
        note=(
            "Fixed 15 m head allowance for standpipe-main friction — general "
            "practice pending a full Hazen–Williams route calculation "
            "(SNI 03-1745-2000)."
        ),
    ),
    StandardValue(
        0.70,
        unit="-",
        citation="Fire-pump overall efficiency η (designStandpipe default)",
        status=VerificationStatus.notAnSniClause,
        note=(
            "Representative pump + motor efficiency 0.70 — verify against the "
            "selected pump's certified curve (SNI 03-6570-2001)."
        ),
    ),
]
firePumpBasisVerifyChecklist = fire_pump_basis_verify_checklist

standpipe_verify_checklist: list[StandardValue[Any]] = [
    *fire_pump_basis_verify_checklist,
    StandardValue(
        k_residual_pressure_class_i_kpa,
        unit="kPa",
        citation="SNI 03-1745-2000 — Class I topmost-outlet residual",
        note=(
            "690 kPa (100 psi) residual at the topmost Class I hose outlet; "
            "secondary source pending the official clause."
        ),
    ),
    StandardValue(
        1207.0,
        unit="kPa",
        citation=(
            "NFPA 14 7.2.3.2 — static pressure at a hose connection "
            "above 175 psi needs a pressure-regulating device (SNI 03-1745 "
            "follows NFPA 14; not confirmed verbatim)"
        ),
        status=VerificationStatus.notAnSniClause,
        note=(
            "Every hose outlet whose static pressure at pump churn (the "
            "churn head less the lift from the pump datum to the outlet) "
            "exceeds 1207 kPa (175 psi) is flagged until a PRV is drawn on "
            "its branch or the riser zone feeding it. Judge-only. Confirm vs "
            "SNI 03-1745."
        ),
    ),
    StandardValue(
        690.0,
        unit="kPa",
        citation=(
            "NFPA 14 7.2.3.1 — residual pressure at a 1.5 in hose "
            "station above 100 psi needs a pressure-regulating device (SNI "
            "03-1745 follows NFPA 14; not confirmed verbatim)"
        ),
        status=VerificationStatus.notAnSniClause,
        note=(
            "Every hose reel whose residual at the rated flow (rated head "
            "less the lift and the sized friction to it) exceeds 690 kPa "
            "(100 psi) is flagged until a PRV is drawn on its branch. "
            "Judged only when the drawing is calibrated. Confirm vs SNI "
            "03-1745."
        ),
    ),
]
standpipeVerifyChecklist = standpipe_verify_checklist

export_camel_aliases(globals())

# Ensure explicit Roman-numeral & acronym aliases remain exact.
kClassIIStandpipeFlowLpm = k_class_ii_standpipe_flow_lpm
kMinClassIIRiserDiameterMm = k_min_class_ii_riser_diameter_mm
kResidualPressureClassIKpa = k_residual_pressure_class_i_kpa
kResidualPressureClassIIKpa = k_residual_pressure_class_ii_kpa
kFdcMinBoreMm = k_fdc_min_bore_mm
kHoseOutletHeightM = k_hose_outlet_height_m
