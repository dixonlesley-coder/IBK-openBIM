"""Pure helpers for mechanical riser tags, floor locator tokens, layout columns/lanes, and stack bookkeeping.

Ported verbatim from packages/mechx_engine/lib/report/riser_tags.dart (plus
equipmentNodeTags / equipmentTagPrefix / riserColumnRespace from plan_symbols.dart &
mechanical_sld_drawing.dart so sizing/bom.py, calc_report.py, and riser_layout.py
share one deterministic source of truth).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Set as AbstractSet
from dataclasses import dataclass
import math
import re
from typing import Any

from ..document.schema import DrawingLanguage, kDefaultDrawingLanguage
from ..geometry.building import BuildingLevels
from ..network.connectivity import is_self_contained_ac_unit
from ..network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
)
from ..sizing._types import (
    DartStrEnum,
    dual_dataclass,
    dual_kwargs,
    export_camel_aliases,
)
from ..units import FlowRate, Head, Power
from .number_format import (
    dart_fixed,
    dart_round,
    format_pump_head,
    format_tank_capacity,
    k_auto_mark,
    signed_elevation_text,
)


class RiserFunction(DartStrEnum):
    """Indonesian drawing-convention function of a domestic water riser/run."""

    gravitasi = "gravitasi"
    booster = "booster"
    transfer = "transfer"

    @property
    def code(self) -> str:
        if self == RiserFunction.gravitasi:
            return "GRAVITASI"
        if self == RiserFunction.booster:
            return "BOOSTER"
        return "TRANSFER"


_RISER_SERVICE_CODES: dict[ServiceType, str] = {
    ServiceType.coldWater: "CW",
    ServiceType.hotWater: "HW",
    ServiceType.drainage: "D",
    ServiceType.vent: "V",
    ServiceType.rainwater: "RW",
    ServiceType.duct: "SA",
    ServiceType.returnAir: "RA",
    ServiceType.exhaust: "EA",
    ServiceType.fireSprinkler: "SP",
    ServiceType.fireHydrant: "FH",
}


def riser_service_code(s: ServiceType) -> str:
    """Two-letter service code used on single-line diagrams and BOM tags."""
    return _RISER_SERVICE_CODES[ServiceType(s)]


def ffl_label(meters: float) -> str:
    """Finished-floor-level elevation label (e.g. 'FFL +4.00')."""
    return f"FFL {signed_elevation_text(meters)}"


def _is_supply_tank(c: NodeComponent | None) -> bool:
    return c in (
        NodeComponent.groundTank,
        NodeComponent.pump,
        NodeComponent.boosterSet,
    )


def _is_pumpish(c: NodeComponent | None) -> bool:
    return c in (NodeComponent.pump, NodeComponent.boosterSet)


def _service_has_pump(net: Network, service: ServiceType) -> bool:
    for n in net.nodes:
        if not _is_pumpish(n.component):
            continue
        if any(e.service == service for e in net.edges_at(n.id)):
            return True
    return False


def _component_has_roof_tank(net: Network, edge: NetEdge) -> bool:
    adj: dict[str, list[str]] = {}
    for e in net.edges:
        if e.service != edge.service:
            continue
        adj.setdefault(e.from_id, []).append(e.to_id)
        adj.setdefault(e.to_id, []).append(e.from_id)
    seen: set[str] = {edge.from_id}
    stack: list[str] = [edge.from_id]
    while stack:
        nid = stack.pop()
        node = net.node_by_id(nid)
        if node is not None and node.component == NodeComponent.roofTank:
            return True
        for m in adj.get(nid, ()):
            if m not in seen:
                seen.add(m)
                stack.append(m)
    return False


def _flow_function(
    net: Network,
    edge: NetEdge,
    up: str,
    flow_from: Mapping[str, str],
) -> RiserFunction | None:
    service = edge.service
    down = edge.to_id if up == edge.from_id else edge.from_id

    def other(e: NetEdge, n: str) -> str:
        return e.to_id if e.from_id == n else e.from_id

    def flows_into(e: NetEdge, node_id: str) -> bool:
        f = flow_from.get(e.id)
        return (
            f is not None
            and f != node_id
            and (e.from_id == node_id or e.to_id == node_id)
        )

    first: NodeComponent | None = None
    node_id = up
    via = edge.id
    seen: set[str] = set()
    while node_id not in seen:
        seen.add(node_id)
        node_obj = net.node_by_id(node_id)
        c = node_obj.component if node_obj is not None else None
        if _is_pumpish(c) or c in (NodeComponent.roofTank, NodeComponent.groundTank):
            first = c
            break
        in_e: NetEdge | None = None
        for e in net.edges_at(node_id):
            if e.service != service or e.id == via:
                continue
            if flows_into(e, node_id):
                in_e = e
                break
        if in_e is None:
            break
        via = in_e.id
        node_id = other(in_e, node_id)

    if first is None or first == NodeComponent.groundTank:
        return None
    if first == NodeComponent.roofTank:
        return RiserFunction.gravitasi

    def is_storage(nid: str) -> bool:
        n_obj = net.node_by_id(nid)
        c = n_obj.component if n_obj is not None else None
        return c in (NodeComponent.roofTank, NodeComponent.groundTank)

    stack = [down]
    reached = {down}
    while stack:
        n_curr = stack.pop()
        if is_storage(n_curr):
            return RiserFunction.transfer
        for e in net.edges_at(n_curr):
            if e.service != service or flow_from.get(e.id) != n_curr:
                continue
            m = other(e, n_curr)
            if m not in reached:
                reached.add(m)
                stack.append(m)
    return RiserFunction.booster


@dual_kwargs
def riser_function_for(
    net: Network,
    edge: NetEdge,
    *,
    downfeed: bool,
    flow_from: Mapping[str, str] | None = None,
) -> RiserFunction | None:
    """Best-effort FUNCTION classification for domestic water edges (// VERIFY heuristic)."""
    if edge.service not in (ServiceType.coldWater, ServiceType.hotWater):
        return None
    up = flow_from.get(edge.id) if flow_from is not None else None
    if up is not None and (up == edge.from_id or up == edge.to_id) and flow_from is not None:
        return _flow_function(net, edge, up, flow_from)

    from_n = net.node_by_id(edge.from_id)
    to_n = net.node_by_id(edge.to_id)
    if from_n is None or to_n is None:
        return None

    from_c = from_n.component
    to_c = to_n.component
    ascending = to_n.floor_index > from_n.floor_index
    lower = from_n if ascending else to_n
    upper = to_n if ascending else from_n
    lower_c = lower.component
    upper_c = upper.component

    if (
        edge.kind == EdgeKind.riser
        and _is_supply_tank(lower_c)
        and upper_c == NodeComponent.roofTank
    ):
        return RiserFunction.transfer

    touches_roof_tank = (
        from_c == NodeComponent.roofTank or to_c == NodeComponent.roofTank
    )
    if touches_roof_tank:
        if edge.kind == EdgeKind.riser:
            if upper_c == NodeComponent.roofTank and not _is_supply_tank(lower_c):
                return RiserFunction.gravitasi
        else:
            return RiserFunction.gravitasi

    touches_pump = _is_pumpish(from_c) or _is_pumpish(to_c)
    suction = (_is_pumpish(from_c) and to_c == NodeComponent.groundTank) or (
        _is_pumpish(to_c) and from_c == NodeComponent.groundTank
    )
    if suction:
        return None
    if touches_pump:
        return RiserFunction.booster

    is_water = edge.service in (ServiceType.coldWater, ServiceType.hotWater)
    if (
        not downfeed
        and edge.kind == EdgeKind.riser
        and ascending
        and is_water
        and _service_has_pump(net, edge.service)
    ):
        return RiserFunction.booster

    if (
        downfeed
        and is_water
        and not _service_has_pump(net, edge.service)
        and _component_has_roof_tank(net, edge)
    ):
        return RiserFunction.gravitasi

    return None


@dataclass(frozen=True, slots=True)
class _RiserRef:
    edge_id: str
    x: float
    order: int


def riser_tags(
    net: Network,
    focus: ServiceType | None = None,
) -> dict[str, str]:
    """Deterministic per-service riser TAG for every riser edge (e.g. CW-R1)."""
    x_bucket = 12.0
    out: dict[str, str] = {}
    node_order: dict[str, int] = {node.id: i for i, node in enumerate(net.nodes)}
    services = [ServiceType(focus)] if focus is not None else list(ServiceType)

    def bucket_of(x: float) -> float:
        return dart_round(x / x_bucket) * x_bucket

    for service in services:
        risers: list[_RiserRef] = []
        for e in net.edges:
            if e.service != service or e.kind != EdgeKind.riser:
                continue
            a = net.node_by_id(e.from_id)
            b = net.node_by_id(e.to_id)
            if a is None or b is None:
                continue
            lower = a if a.floor_index <= b.floor_index else b
            oa = node_order.get(a.id, len(node_order))
            ob = node_order.get(b.id, len(node_order))
            risers.append(_RiserRef(e.id, lower.x, oa if oa < ob else ob))
        if not risers:
            continue

        earliest_by_bucket: dict[float, int] = {}
        for r in risers:
            b_val = bucket_of(r.x)
            seen = earliest_by_bucket.get(b_val)
            if seen is None or r.order < seen:
                earliest_by_bucket[b_val] = r.order

        buckets = sorted(
            earliest_by_bucket.keys(),
            key=lambda b_key: (earliest_by_bucket[b_key], b_key),
        )
        index_of_bucket = {b_key: i + 1 for i, b_key in enumerate(buckets)}
        code = riser_service_code(service)
        for r in risers:
            out[r.edge_id] = f"{code}-R{index_of_bucket[bucket_of(r.x)]}"

    return out


_LANTAI_RE = re.compile(r"^lantai\s*(\d+)$", re.IGNORECASE)
_BASEMENT_RE = re.compile(r"^(?:basement|b)\s*(\d+)$", re.IGNORECASE)
_GROUND_NAMES: frozenset[str] = frozenset(
    {"ground", "ground floor", "gf", "dasar", "lantai dasar"}
)
_ROOF_NAMES: frozenset[str] = frozenset({"atap", "roof", "lantai atap"})


def floor_name_level_code(name: str) -> str | None:
    """Level code stated by a floor's displayed name, or None if unrecognized."""
    s = re.sub(r"\s+", " ", name.strip())
    m_lantai = _LANTAI_RE.match(s)
    if m_lantai is not None:
        return f"L{int(m_lantai.group(1))}"
    m_base = _BASEMENT_RE.match(s)
    if m_base is not None:
        return f"B{int(m_base.group(1))}"
    lower = s.lower()
    if lower in _GROUND_NAMES:
        return "GF"
    if lower in _ROOF_NAMES:
        return "RF"
    return None


def _index_level_code(floor_index: int, building: BuildingLevels) -> str:
    n = building.level_count
    g = 0 if n == 0 else max(0, min(building.ground_index, n - 1))
    rel = floor_index - g
    if rel < 0:
        return f"B{-rel}"
    if rel == 0:
        return "GF"
    return f"L{rel}"


def _named_level_codes(building: BuildingLevels) -> list[str | None] | None:
    floors = building.floors
    codes: list[str | None] = [floor_name_level_code(f.name) for f in floors]
    resolved: list[str] = [
        codes[i] if codes[i] is not None else _index_level_code(i, building)  # type: ignore[misc]
        for i in range(len(codes))
    ]
    unique = len(set(resolved)) == len(resolved)
    hit = unique and any(c is not None for c in codes)
    return codes if hit else None


def floor_locator_token(
    floor_index: int,
    building: BuildingLevels | None = None,
) -> str:
    """Ground-relative or name-derived floor locator token (B1, GF, L1, RF, or F<n>)."""
    if building is None:
        return f"F{floor_index + 1}"
    named = _named_level_codes(building)
    if named is not None and 0 <= floor_index < len(named):
        c = named[floor_index]
        if c is not None:
            return c
    return _index_level_code(floor_index, building)


@dual_kwargs
def element_tag_for_edge(
    net: Network,
    edge: NetEdge,
    riser_tag_by_edge: Mapping[str, str],
    *,
    building: BuildingLevels | None = None,
) -> str:
    """Stable cross-artifact element tag for edge (CW-R1 for risers, CW-L1 for runs)."""
    code = riser_service_code(edge.service)
    if edge.kind == EdgeKind.riser:
        return riser_tag_by_edge.get(edge.id, code)
    from_node = net.node_by_id(edge.from_id)
    if from_node is None:
        return code
    return f"{code}-{floor_locator_token(from_node.floor_index, building)}"


@dual_kwargs
def element_tags(
    net: Network,
    *,
    building: BuildingLevels | None = None,
) -> dict[str, str]:
    """Per-edge stable element tags for the whole network, keyed by edge id."""
    risers = riser_tags(net, None)
    return {
        e.id: element_tag_for_edge(net, e, risers, building=building)
        for e in net.edges
    }


k_riser_column_bucket: float = 12.0
kRiserColumnBucket: float = k_riser_column_bucket


def _layout_focused_node_ids(
    net: Network,
    focus: ServiceType | None,
) -> set[str] | None:
    if focus is None:
        return None
    target = ServiceType(focus)
    ids: set[str] = set()
    for e in net.edges:
        if e.service == target:
            ids.add(e.from_id)
            ids.add(e.to_id)
    return ids


@dual_kwargs
def riser_layout_positions(
    net: Network,
    *,
    focus: ServiceType | None = None,
) -> dict[str, float]:
    """Normalized horizontal x position in [0, 1] per visible node id."""
    visible = _layout_focused_node_ids(net, focus)
    nodes = [
        n for n in net.nodes if visible is None or n.id in visible
    ]
    if not nodes:
        return {}

    def bucket_of(x: float) -> float:
        return dart_round(x / k_riser_column_bucket) * k_riser_column_bucket

    shown = {n.id for n in nodes}
    riser_services: dict[str, set[ServiceType]] = {}
    focus_svc = ServiceType(focus) if focus is not None else None
    for e in net.edges:
        if e.kind != EdgeKind.riser:
            continue
        if focus_svc is not None and e.service != focus_svc:
            continue
        if e.from_id not in shown or e.to_id not in shown:
            continue
        riser_services.setdefault(e.from_id, set()).add(e.service)
        riser_services.setdefault(e.to_id, set()).add(e.service)

    bucket_services: dict[float, set[ServiceType]] = {}
    for n in nodes:
        rs = riser_services.get(n.id)
        if rs is not None and len(rs) == 1:
            svc_single = next(iter(rs))
            bucket_services.setdefault(bucket_of(n.x), set()).add(svc_single)

    def key_of(n: NetNode) -> tuple[float, int]:
        b = bucket_of(n.x)
        rs = riser_services.get(n.id)
        if (
            rs is None
            or len(rs) != 1
            or len(bucket_services.get(b, ())) < 2
        ):
            return (b, -1)
        return (b, next(iter(rs)).index)

    keys = sorted({key_of(n) for n in nodes})
    rank_of = {k: i for i, k in enumerate(keys)}
    columns = len(keys)
    return {
        n.id: 0.5 if columns <= 1 else rank_of[key_of(n)] / (columns - 1)
        for n in nodes
    }


@dual_kwargs
def coincident_spread_dx(
    *,
    x: Mapping[str, float],
    floor_of: Mapping[str, int],
    step: float,
    run_neighbours: Mapping[str, AbstractSet[str]] | None = None,
    riser_end_ids: AbstractSet[str] | None = None,
) -> dict[str, float]:
    """Deterministic x-shift per node for nodes sharing the same floor and rounded x."""
    rn_map = run_neighbours if run_neighbours is not None else {}
    re_ids = riser_end_ids if riser_end_ids is not None else frozenset()

    groups: dict[str, list[str]] = {}
    for nid, x_val in x.items():
        f = floor_of.get(nid)
        if f is None:
            continue
        groups.setdefault(f"{f}:{dart_round(x_val)}", []).append(nid)

    out: dict[str, float] = {}
    for g0 in groups.values():
        if len(g0) < 2:
            continue
        g0.sort()
        in_group = set(g0)

        def nb(nid: str) -> list[str]:
            return sorted(
                m for m in rn_map.get(nid, ()) if m != nid and m in in_group
            )

        g: list[str] = []
        seen: set[str] = set()
        for seed in g0:
            if seed in seen:
                continue
            comp: set[str] = set()
            q = [seed]
            while q:
                cid = q.pop()
                if cid not in comp:
                    comp.add(cid)
                    q.extend(nb(cid))
            ends_comp = [cid for cid in g0 if cid in comp and len(nb(cid)) <= 1]
            stack = [ends_comp[0] if ends_comp else seed]
            while stack:
                cid = stack.pop()
                if cid in seen:
                    continue
                seen.add(cid)
                g.append(cid)
                for m in reversed([m for m in nb(cid) if m not in seen]):
                    stack.append(m)

        base_x = x[g[0]]
        ends = [i for i, nid in enumerate(g) if nid in re_ids]
        if len(ends) == 1 and (ends[0] == 0 or ends[0] == len(g) - 1):
            f = floor_of.get(g[0])
            span = (len(g) - 1) * step + step / 2.0

            def foreign(lo: float, hi: float) -> int:
                return sum(
                    1
                    for k, xv in x.items()
                    if k not in in_group
                    and floor_of.get(k) == f
                    and lo < xv < hi
                )

            right = foreign(base_x, base_x + span)
            left = foreign(base_x - span, base_x)
            go_left = left < right
            if go_left != (ends[0] == len(g) - 1):
                old_end = ends[0]
                g.reverse()
                ends[0] = len(g) - 1 - old_end

        origin = float(ends[0]) if len(ends) == 1 else (len(g) - 1) / 2.0
        for i, nid in enumerate(g):
            target = base_x + (i - origin) * step
            out[nid] = target - x[nid]

    return out


@dual_kwargs
def riser_end_node_ids(
    net: Network,
    *,
    focus: ServiceType | None = None,
) -> set[str]:
    """Node IDs at endpoints of riser edges."""
    focus_svc = ServiceType(focus) if focus is not None else None
    out: set[str] = set()
    for e in net.edges:
        if e.kind == EdgeKind.riser and (focus_svc is None or e.service == focus_svc):
            out.add(e.from_id)
            out.add(e.to_id)
    return out


@dual_kwargs
def riser_run_neighbours(
    net: Network,
    *,
    focus: ServiceType | None = None,
) -> dict[str, set[str]]:
    """Same-floor horizontal run neighbours per node."""
    focus_svc = ServiceType(focus) if focus is not None else None
    out: dict[str, set[str]] = {}
    for e in net.edges:
        if e.kind != EdgeKind.run:
            continue
        if focus_svc is not None and e.service != focus_svc:
            continue
        out.setdefault(e.from_id, set()).add(e.to_id)
        out.setdefault(e.to_id, set()).add(e.from_id)
    return out


_RISER_SERVICE_LANES: dict[ServiceType, float] = {
    ServiceType.coldWater: 0.0,
    ServiceType.hotWater: -1.0,
    ServiceType.fireSprinkler: -1.6,
    ServiceType.fireHydrant: -2.2,
    ServiceType.duct: -2.8,
    ServiceType.drainage: 1.0,
    ServiceType.vent: 1.6,
    ServiceType.rainwater: 2.2,
    ServiceType.returnAir: 2.8,
    ServiceType.exhaust: 3.4,
}


def riser_service_lane(s: ServiceType) -> float:
    """Per-service horizontal lane multiplier on combined riser diagrams."""
    return _RISER_SERVICE_LANES[ServiceType(s)]


k_riser_service_lane_max: float = max(abs(riser_service_lane(s)) for s in ServiceType)
kRiserServiceLaneMax: float = k_riser_service_lane_max

k_riser_lane_pitch: float = 14.0
kRiserLanePitch: float = k_riser_lane_pitch

k_riser_lane_band_fraction: float = k_riser_lane_pitch / 150.0
kRiserLaneBandFraction: float = k_riser_lane_band_fraction

k_riser_self_contained_ac_lane: float = riser_service_lane(ServiceType.duct)
kRiserSelfContainedAcLane: float = k_riser_self_contained_ac_lane


@dual_kwargs
def riser_service_lanes(
    net: Network,
    *,
    focus: ServiceType | None = None,
    lane_of: Callable[[ServiceType], float] | None = None,
    ac_lane: float | None = None,
) -> dict[str, float]:
    """Per-node lane multiplier for combined or per-system riser schematics."""
    if focus is not None:
        return {}
    lane = lane_of if lane_of is not None else riser_service_lane
    services: dict[str, set[ServiceType]] = {}
    all_svcs: set[ServiceType] = set()
    for e in net.edges:
        all_svcs.add(e.service)
        services.setdefault(e.from_id, set()).add(e.service)
        services.setdefault(e.to_id, set()).add(e.service)
    if len(all_svcs) < 2 and lane_of is None:
        return {}

    out: dict[str, float] = {}
    if len(all_svcs) >= 2:
        for nid, svc_set in services.items():
            if len(svc_set) == 1:
                lv = lane(next(iter(svc_set)))
                if lv != 0:
                    out[nid] = lv
    for n in net.nodes:
        if is_self_contained_ac_unit(n.component) and n.id not in services:
            out[n.id] = ac_lane if ac_lane is not None else k_riser_self_contained_ac_lane
    return out


@dual_kwargs
def riser_edge_lane_offsets(
    net: Network,
    *,
    focus: ServiceType | None = None,
    lane_of: Callable[[ServiceType], float] | None = None,
    ac_lane: float | None = None,
) -> dict[str, float]:
    """Per-edge lane delta relative to its from-node lane."""
    if focus is not None:
        return {}
    lane = lane_of if lane_of is not None else riser_service_lane
    all_svcs = {e.service for e in net.edges}
    if len(all_svcs) < 2:
        return {}
    node_lanes = riser_service_lanes(
        net, focus=focus, lane_of=lane_of, ac_lane=ac_lane
    )
    out: dict[str, float] = {}
    for e in net.edges:
        delta = lane(e.service) - node_lanes.get(e.from_id, 0.0)
        if abs(delta) > 1e-9:
            out[e.id] = delta
    return out


class RiserSystem(DartStrEnum):
    """The five consultant-draft riser schematic systems (M-201 .. M-205)."""

    cleanWater = "cleanWater"
    wasteVent = "wasteVent"
    rainwater = "rainwater"
    fire = "fire"
    hvac = "hvac"

    @property
    def slot(self) -> int:
        return _RISER_SYSTEM_META[self][0]

    @property
    def file_code(self) -> str:
        return _RISER_SYSTEM_META[self][1]

    fileCode = file_code

    @property
    def services(self) -> frozenset[ServiceType]:
        return _RISER_SYSTEM_META[self][2]


_RISER_SYSTEM_META: dict[RiserSystem, tuple[int, str, frozenset[ServiceType]]] = {
    RiserSystem.cleanWater: (
        1,
        "CW",
        frozenset({ServiceType.coldWater, ServiceType.hotWater}),
    ),
    RiserSystem.wasteVent: (
        2,
        "DWV",
        frozenset({ServiceType.drainage, ServiceType.vent}),
    ),
    RiserSystem.rainwater: (
        3,
        "RW",
        frozenset({ServiceType.rainwater}),
    ),
    RiserSystem.fire: (
        4,
        "FP",
        frozenset({ServiceType.fireSprinkler, ServiceType.fireHydrant}),
    ),
    RiserSystem.hvac: (
        5,
        "HVAC",
        frozenset({ServiceType.duct, ServiceType.returnAir, ServiceType.exhaust}),
    ),
}


def riser_system_of(s: ServiceType) -> RiserSystem:
    """Return the RiserSystem owning service s."""
    target = ServiceType(s)
    for r in RiserSystem:
        if target in r.services:
            return r
    raise ValueError(f"Unknown ServiceType: {s}")


def riser_system_of_services(
    services: AbstractSet[ServiceType],
) -> RiserSystem | None:
    """Return the RiserSystem whose service set is exactly services, else None."""
    svc_set = {ServiceType(s) for s in services}
    for r in RiserSystem:
        if len(r.services) == len(svc_set) and r.services == svc_set:
            return r
    return None


def riser_systems_present(net: Network) -> list[RiserSystem]:
    """Return the RiserSystems present in net, in slot order."""
    drawn = {e.service for e in net.edges}
    touched: set[str] = set()
    for e in net.edges:
        touched.add(e.from_id)
        touched.add(e.to_id)
    loose_ac = any(
        is_self_contained_ac_unit(n.component) and n.id not in touched
        for n in net.nodes
    )
    return [
        r
        for r in RiserSystem
        if any(s in drawn for s in r.services)
        or (r == RiserSystem.hvac and loose_ac)
    ]


def riser_system_network(
    net: Network,
    services: AbstractSet[ServiceType],
) -> Network:
    """Filter net down to the sub-network drawn on a RiserSystem sheet."""
    svc_set = {ServiceType(s) for s in services}
    edges = [e for e in net.edges if e.service in svc_set]
    keep: set[str] = set()
    for e in edges:
        keep.add(e.from_id)
        keep.add(e.to_id)
    if ServiceType.duct in svc_set:
        touched: set[str] = set()
        for e in net.edges:
            touched.add(e.from_id)
            touched.add(e.to_id)
        for n in net.nodes:
            if is_self_contained_ac_unit(n.component) and n.id not in touched:
                keep.add(n.id)
    nodes = [n for n in net.nodes if n.id in keep]
    if len(edges) == len(net.edges) and len(nodes) == len(net.nodes):
        return net
    return Network(nodes=nodes, edges=edges)


def riser_system_lane(system: RiserSystem, s: ServiceType) -> float:
    """Per-service lane multiplier on a dedicated RiserSystem sheet."""
    sys_enum = RiserSystem(system)
    svc = ServiceType(s)
    table: dict[tuple[RiserSystem, ServiceType], float] = {
        (RiserSystem.cleanWater, ServiceType.coldWater): 0.0,
        (RiserSystem.cleanWater, ServiceType.hotWater): -1.0,
        (RiserSystem.wasteVent, ServiceType.drainage): 0.0,
        (RiserSystem.wasteVent, ServiceType.vent): -1.0,
        (RiserSystem.rainwater, ServiceType.rainwater): 0.0,
        (RiserSystem.fire, ServiceType.fireSprinkler): -0.7,
        (RiserSystem.fire, ServiceType.fireHydrant): 0.7,
        (RiserSystem.hvac, ServiceType.duct): -1.0,
        (RiserSystem.hvac, ServiceType.returnAir): 1.0,
        (RiserSystem.hvac, ServiceType.exhaust): 2.0,
    }
    return table.get((sys_enum, svc), riser_service_lane(svc))


k_riser_system_ac_lane: float = -2.0
kRiserSystemAcLane: float = k_riser_system_ac_lane


@dual_dataclass
class WaterFeedEquipment:
    """Water-supply feed equipment actually present on cold/hot water edges."""

    any_water_node: bool
    has_roof_tank: bool
    has_ground_tank: bool
    has_pump: bool
    has_water_meter: bool


def drawn_water_feed_equipment(net: Network) -> WaterFeedEquipment:
    """Inspect net for equipment touching cold/hot water edges."""
    ids: set[str] = set()
    for e in net.edges:
        if e.service in (ServiceType.coldWater, ServiceType.hotWater):
            ids.add(e.from_id)
            ids.add(e.to_id)
    roof = ground = pump = meter = False
    for n in net.nodes:
        if n.id not in ids:
            continue
        if n.component == NodeComponent.roofTank:
            roof = True
        elif n.component == NodeComponent.groundTank:
            ground = True
        elif n.component in (NodeComponent.pump, NodeComponent.boosterSet):
            pump = True
        elif n.component == NodeComponent.waterMeter:
            meter = True
    return WaterFeedEquipment(
        any_water_node=bool(ids),
        has_roof_tank=roof,
        has_ground_tank=ground,
        has_pump=pump,
        has_water_meter=meter,
    )


_FEED_NOTES: dict[str, tuple[str, str]] = {
    "upfeed": ("Suplai: pompa ke atas (booster)", "Feed: upfeed / booster"),
    "upfeed_detailed": ("Suplai: pompa booster ke atas", "Feed: upfeed / booster pump"),
    "downfeed": ("Suplai: gravitasi ke bawah", "Feed: gravity downfeed"),
    "downfeed_detailed": (
        "Suplai: gravitasi dari tangki atap",
        "Feed: gravity downfeed (roof tank)",
    ),
    "booster": ("Suplai: pompa booster", "Feed: booster pump"),
    "booster_detailed": (
        "Suplai: pompa booster (tanpa tangki atap)",
        "Feed: booster pump (no roof tank)",
    ),
    "mains": ("Suplai: langsung dari PDAM", "Feed: direct mains"),
    "mains_detailed": (
        "Suplai: langsung dari PDAM (meter air)",
        "Feed: direct mains (water meter)",
    ),
}


def _is_english_drawing_language(lang: DrawingLanguage | str | None) -> bool:
    if lang is None:
        return False
    if isinstance(lang, DrawingLanguage):
        return lang == DrawingLanguage.english
    s = str(lang).strip().lower()
    return s in ("en", "english")


@dual_kwargs
def riser_feed_note(
    *,
    downfeed: bool,
    has_roof_tank: bool,
    has_pump: bool,
    has_water_meter: bool = False,
    detailed: bool = False,
    language: DrawingLanguage | str = kDefaultDrawingLanguage,
) -> str:
    """Riser sheet feed note gated on actual drawn water-supply equipment."""
    if not downfeed:
        key = "upfeed_detailed" if detailed else "upfeed"
    elif has_roof_tank:
        key = "downfeed_detailed" if detailed else "downfeed"
    elif has_pump:
        key = "booster_detailed" if detailed else "booster"
    else:
        key = "mains_detailed" if (detailed and has_water_meter) else "mains"
    id_text, en_text = _FEED_NOTES[key]
    # DrawingStrings.note prints English only when DrawingLanguage.english;
    # Indonesian when indonesian or bilingual.
    return en_text if _is_english_drawing_language(language) else id_text


@dual_dataclass
class FanGroup:
    """One grouped fixture type count in a floor's fan-out."""

    label: str
    count: int


@dual_dataclass
class FloorFanOut:
    """Per-floor branch fixture fan-out summary."""

    floor_index: int
    labels: list[str]
    overflow: int
    groups: list[FanGroup] = None  # type: ignore[assignment]
    group_overflow: int = 0

    def __post_init__(self) -> None:
        if self.groups is None:
            object.__setattr__(self, "groups", [])


def motor_kw_text(motor: Power) -> str:
    """Motor kW figure: 2 dp below 1 kW, 1 dp from 1 kW up."""
    kw = motor.in_kilo_watts
    return f"{dart_fixed(kw, 2 if kw < 1.0 else 1)} kW"


@dual_kwargs
def equipment_detail(
    node: NetNode,
    *,
    motor: Power | None = None,
    flow: FlowRate | None = None,
    head: Head | None = None,
) -> str | None:
    """Equipment detail suffix drawn beside an equipment symbol on the single-line."""
    c = node.component
    if c is None:
        return None
    if c in (
        NodeComponent.roofTank,
        NodeComponent.groundTank,
        NodeComponent.expansionTank,
    ):
        litres = node.tank_capacity_litres
        if litres is None or litres <= 0:
            return None
        cap = format_tank_capacity(litres)
        return f"{cap} {k_auto_mark}" if node.tank_capacity_auto else cap
    if c in (
        NodeComponent.pump,
        NodeComponent.boosterSet,
        NodeComponent.ahu,
        NodeComponent.fcu,
        NodeComponent.supplyFan,
        NodeComponent.exhaustFan,
    ):
        if motor is None or motor.watts <= 0:
            return None
        if flow is not None and head is not None and flow.cubic_meters_per_second > 0:
            q_lps = flow.in_liters_per_second
            q_txt = dart_fixed(q_lps, 2 if abs(q_lps) < 1.0 else 1)
            return (
                f"Q {q_txt} L/s \u00b7 "
                f"H {format_pump_head(head.meters)} m \u00b7 {motor_kw_text(motor)}"
            )
        return motor_kw_text(motor)
    return None


def drainage_stack_base_ids(net: Network) -> set[str]:
    """Node IDs at the base of a drainage stack."""
    lower_ids: set[str] = set()
    upper_ids: set[str] = set()
    for e in net.edges:
        if e.service != ServiceType.drainage or e.kind != EdgeKind.riser:
            continue
        a = net.node_by_id(e.from_id)
        b = net.node_by_id(e.to_id)
        if a is None or b is None:
            continue
        if a.floor_index <= b.floor_index:
            lower, upper = a, b
        else:
            lower, upper = b, a
        lower_ids.add(lower.id)
        upper_ids.add(upper.id)
    return lower_ids - upper_ids


def _stack_base_has_cleanout(net: Network, node_id: str) -> bool:
    base = net.node_by_id(node_id)
    if base is not None and base.component == NodeComponent.cleanout:
        return True
    for e in net.edges_at(node_id):
        if e.service != ServiceType.drainage:
            continue
        other_id = e.to_id if e.from_id == node_id else e.from_id
        other = net.node_by_id(other_id)
        if other is not None and other.component == NodeComponent.cleanout:
            return True
    return False


def drainage_stack_bases_lacking_cleanout(net: Network) -> list[str]:
    """Drainage stack base node IDs lacking a cleanout at/beside the base (sorted)."""
    return sorted(
        nid for nid in drainage_stack_base_ids(net) if not _stack_base_has_cleanout(net, nid)
    )


def cleanout_at_stack_base_ids(net: Network) -> set[str]:
    """Cleanout node IDs serving a drainage stack base."""
    out: set[str] = set()
    for base_id in drainage_stack_base_ids(net):
        base = net.node_by_id(base_id)
        if base is not None and base.component == NodeComponent.cleanout:
            out.add(base_id)
        for e in net.edges_at(base_id):
            if e.service != ServiceType.drainage:
                continue
            other_id = e.to_id if e.from_id == base_id else e.from_id
            other = net.node_by_id(other_id)
            if other is not None and other.component == NodeComponent.cleanout:
                out.add(other_id)
    return out


def vent_soil_tee_node_ids(net: Network) -> set[str]:
    """Node IDs where a vent riser tees into a drainage edge."""
    out: set[str] = set()
    for e in net.edges:
        if e.service != ServiceType.vent or e.kind != EdgeKind.riser:
            continue
        for nid in (e.from_id, e.to_id):
            if any(d.service == ServiceType.drainage for d in net.edges_at(nid)):
                out.add(nid)
    return out


@dual_kwargs
def vent_top_terminal_ids(net: Network, *, top_floor: int) -> set[str]:
    """Upper endpoints of vent risers reaching top_floor (VTR terminations)."""
    out: set[str] = set()
    for e in net.edges:
        if e.service != ServiceType.vent or e.kind != EdgeKind.riser:
            continue
        a = net.node_by_id(e.from_id)
        b = net.node_by_id(e.to_id)
        if a is None or b is None:
            continue
        upper = a if a.floor_index >= b.floor_index else b
        if upper.floor_index == top_floor:
            out.add(upper.id)
    return out


@dual_kwargs
def floor_fan_outs(
    net: Network,
    *,
    visible_node_ids: AbstractSet[str] | None = None,
    label_of: Callable[[NetNode], str] | None = None,
    max: int = 4,
    group_max: int = 8,
) -> list[FloorFanOut]:
    """Group demand-bearing fixture/terminal nodes per floor into a capped fan-out."""
    def default_label(n: NetNode) -> str:
        if n.fixture is not None:
            return str(getattr(n.fixture, "value", n.fixture))
        if n.component is not None:
            return str(getattr(n.component, "label", getattr(n.component, "value", n.component)))
        return getattr(n, "label", None) or "Fixture"

    resolver = label_of if label_of is not None else default_label

    by_floor: dict[int, list[NetNode]] = {}
    for node in net.nodes:
        if node.role != NodeRole.fixture:
            continue
        if visible_node_ids is not None and node.id not in visible_node_ids:
            continue
        by_floor.setdefault(node.floor_index, []).append(node)

    out: list[FloorFanOut] = []
    for floor in sorted(by_floor.keys()):
        nodes = sorted(by_floor[floor], key=lambda n: (n.x, n.id))
        shown = [resolver(n) for n in nodes[:max]]
        overflow = len(nodes) - len(shown)
        counts: dict[str, int] = {}
        for n in nodes:
            lbl = resolver(n)
            counts[lbl] = counts.get(lbl, 0) + 1
        groups: list[FanGroup] = []
        group_overflow = 0
        for lbl, cnt in counts.items():
            if len(groups) >= group_max:
                group_overflow += 1
                continue
            groups.append(FanGroup(lbl, cnt))
        out.append(
            FloorFanOut(
                floor_index=floor,
                labels=shown,
                overflow=overflow,
                groups=groups,
                group_overflow=group_overflow,
            )
        )
    return out


# ── Equipment node tags & column re-spacing (shared with schedules & layouts) ─

_NODE_ORDINAL_RE = re.compile(r"(\d+)$")


def equipment_tag_prefix(c: NodeComponent | None) -> str | None:
    """Equipment schedule/plan tag prefix for NodeComponent (P, TK, AHU, FCU, F, AC, WH)."""
    if c is None:
        return None
    if c in (NodeComponent.pump, NodeComponent.boosterSet):
        return "P"
    if c in (NodeComponent.roofTank, NodeComponent.groundTank):
        return "TK"
    if c == NodeComponent.ahu:
        return "AHU"
    if c == NodeComponent.fcu:
        return "FCU"
    if c in (NodeComponent.supplyFan, NodeComponent.exhaustFan):
        return "F"
    if c in (
        NodeComponent.acCassette,
        NodeComponent.acSplitWall,
        NodeComponent.acDucted,
    ):
        return "AC"
    if c == NodeComponent.waterHeater:
        return "WH"
    return None


def _node_id_ordinal(node_id: str) -> int | None:
    m = _NODE_ORDINAL_RE.search(node_id)
    if m is None:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def equipment_node_tags(net: Network) -> dict[str, str]:
    """Stable equipment tags keyed by node id (e.g. P-01, TK-01, AHU-01, WH-01)."""
    out: dict[str, str] = {}
    used: dict[str, set[int]] = {}
    unnumbered: list[tuple[str, str]] = []

    def fmt(prefix: str, num: int) -> str:
        return f"{prefix}-{num:02d}"

    claimed: set[str] = set()
    for n in net.nodes:
        c = n.component
        no = getattr(n, "tag_no", None)
        if c is None or no is None or no < 1:
            continue
        prefix = equipment_tag_prefix(c)
        if prefix is None:
            continue
        taken = used.setdefault(prefix, set())
        if no in taken:
            continue
        taken.add(no)
        out[n.id] = fmt(prefix, no)
        claimed.add(n.id)

    for n in net.nodes:
        if n.id in claimed:
            continue
        c = n.component
        if c is None:
            continue
        prefix = equipment_tag_prefix(c)
        if prefix is None:
            continue
        ordinal = _node_id_ordinal(n.id)
        if ordinal is None:
            unnumbered.append((n.id, prefix))
            continue
        taken = used.setdefault(prefix, set())
        number = ordinal + 1
        while number in taken:
            number += 1
        taken.add(number)
        out[n.id] = fmt(prefix, number)

    for node_id, prefix in unnumbered:
        taken = used.setdefault(prefix, set())
        number = 1
        while number in taken:
            number += 1
        taken.add(number)
        out[node_id] = fmt(prefix, number)

    return out


@dual_kwargs
def riser_column_respace(
    xs: Iterable[float],
    *,
    lo: float,
    hi: float,
    min_pitch: float,
    tagged_xs: Iterable[float] | None = None,
    riser_xs: Iterable[tuple[float, ServiceType]] | None = None,
    separate_risers: bool = False,
    tol: float = 0.5,
) -> list[tuple[float, float]]:
    """Monotone re-spacing of a riser band's node columns."""
    sorted_xs = sorted(xs)
    v: list[float] = []
    for x_val in sorted_xs:
        if not v or x_val - v[-1] > tol:
            v.append(x_val)
    if not v:
        return []
    t = hi - lo
    if len(v) == 1 or not (t > 0):
        return [(x_val, x_val) for x_val in v]

    g: list[float] = [
        max(0.0, v[0] - lo),
        *[v[i + 1] - v[i] for i in range(len(v) - 1)],
        max(0.0, hi - v[-1]),
    ]
    tagged = list(tagged_xs) if tagged_xs is not None else None

    def share(x_val: float) -> float:
        if tagged is None or any(abs(tx - x_val) <= tol for tx in tagged):
            return 1.0
        return 0.0

    risers = list(riser_xs) if riser_xs is not None else []

    def riser_svc(x_val: float) -> set[ServiceType]:
        return {r[1] for r in risers if abs(r[0] - x_val) <= tol}

    svcs = [riser_svc(x_val) for x_val in v]

    def apart(i: int) -> bool:
        return (
            bool(svcs[i])
            and bool(svcs[i + 1])
            and (
                separate_risers
                or (
                    not svcs[i].issuperset(svcs[i + 1])
                    and not svcs[i + 1].issuperset(svcs[i])
                )
            )
        )

    p: list[float] = [
        0.0,
        *[
            max(
                min_pitch * (share(v[i]) + share(v[i + 1])) / 2.0,
                min_pitch / 2.0 if apart(i) else 0.0,
            )
            for i in range(len(v) - 1)
        ],
        0.0,
    ]
    sum_p = sum(p)
    if sum_p >= t:
        ng = [q * t / sum_p for q in p]
    else:
        def f(lam: float) -> float:
            return sum(max(p[i], lam * g[i]) for i in range(len(g)))

        sum_g = sum(g)
        a = 0.0
        b = (t / sum_g * 2.0 + 1.0) if sum_g > 0 else 1.0
        for _ in range(80):
            m = (a + b) / 2.0
            if f(m) < t:
                a = m
            else:
                b = m
        ng = [max(p[i], b * g[i]) for i in range(len(g))]

    out: list[tuple[float, float]] = []
    curr_x = lo + ng[0]
    for i, x_val in enumerate(v):
        out.append((x_val, curr_x))
        curr_x += ng[i + 1]
    return out


def riser_respace_at(bp: list[tuple[float, float]], x: float) -> float:
    """Piecewise-linear re-spaced position of x under breakpoints bp."""
    if not bp:
        return x
    if x <= bp[0][0]:
        return x + (bp[0][1] - bp[0][0])
    if x >= bp[-1][0]:
        return x + (bp[-1][1] - bp[-1][0])
    for i in range(len(bp) - 1):
        a0, a1 = bp[i]
        b0, b1 = bp[i + 1]
        if x <= b0:
            frac = (x - a0) / (b0 - a0) if (b0 - a0) > 0 else 0.0
            return a1 + frac * (b1 - a1)
    return x


export_camel_aliases(globals())
