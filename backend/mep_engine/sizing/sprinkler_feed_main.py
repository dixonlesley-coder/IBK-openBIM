"""Reference tower T2 — enlarge the SPRINKLER FEED MAIN of a combined fire system
until the sprinkler stops driving the pump.

Ported verbatim from packages/mechx_engine/lib/sizing/sprinkler_feed_main.dart.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from functools import cmp_to_key
from typing import Any

from ..geometry.building import BuildingLevels
from ..hydraulics import velocity_from_flow
from ..network.network import (
    EdgeKind,
    NetEdge,
    Network,
    NodeComponent,
    ServiceType,
    draw_order_compare,
    natural_id_compare,
)
from ..network.run_chain import pipe_ends_by_edge
from ..units import Diameter, Head, Length
from ._types import EdgeSizing, dual_dataclass, dual_kwargs, export_camel_aliases
from . import water_supply_sizing as water
from .fire_index_friction import (
    FireTerminalKind,
    fire_index_path_friction_m,
    fire_rating_systems,
)
from .fire_sprinkler_hydraulic import (
    SprinklerRemoteAreaResult,
    sprinkler_pump_rated_point,
)
from .fire_standpipe import design_standpipe, k_min_riser_diameter_mm


@dual_dataclass
class SprinklerFeedEnlargement:
    """Result of enlarge_combined_sprinkler_feed_mains: ({sizing, enlarged})."""

    sizing: dict[str, EdgeSizing]
    enlarged: set[str]

    def __iter__(self) -> Iterator[Any]:
        yield self.sizing
        yield self.enlarged


@dual_kwargs
def enlarge_combined_sprinkler_feed_mains(
    net: Network,
    sizing: dict[str, EdgeSizing],
    remote: SprinklerRemoteAreaResult,
    building: BuildingLevels,
    length_of: Callable[[NetEdge], float],
    parallel_leg_edge_ids: set[str] | frozenset[str] = frozenset(),
    overridden: set[str] | frozenset[str] = frozenset(),
) -> SprinklerFeedEnlargement:
    """Enlarge combined-system sprinkler feed mains while sprinkler head governs over standpipe."""
    systems = fire_rating_systems(net)
    if not systems:
        return SprinklerFeedEnlargement(sizing=sizing, enlarged=set())
    pipe_ends = pipe_ends_by_edge(net)
    out: dict[str, EdgeSizing] | None = None
    enlarged: set[str] = set()
    demand = remote.remote_area_demand.cubic_meters_per_second
    ladder = water.standard_pipe_diameters_mm

    for sys in systems:
        cur = out if out is not None else sizing
        pumps = sorted(
            n.id
            for n in net.nodes
            if n.id in sys.node_ids
            and n.component in (NodeComponent.pump, NodeComponent.boosterSet)
        )
        if not pumps:
            continue
        if not sys.standpipe_term_applies(net):
            continue
        if sys.top_terminal_floor(net, FireTerminalKind.hydrant) is None:
            continue
        if not sys.has_sprinkler_head(net):
            continue

        def bore_of(p: str) -> float:
            bore = 0.0
            for e in sys.edges:
                if e.from_id != p and e.to_id != p:
                    continue
                s_e = cur.get(e.id)
                d = s_e.diameter.in_millimeters if s_e is not None else 0.0
                if d > bore:
                    bore = d
            return bore

        def on_leg(p: str) -> bool:
            return any(
                (e.from_id == p or e.to_id == p) and e.id in parallel_leg_edge_ids
                for e in sys.edges
            )

        def cmp_pumps(a: str, b: str) -> int:
            ba, bb = bore_of(a), bore_of(b)
            if ba != bb:
                return -1 if bb < ba else 1
            la = 1 if on_leg(a) else 0
            lb = 1 if on_leg(b) else 0
            if la != lb:
                return la - lb
            na, nb = net.node_by_id(a), net.node_by_id(b)
            if na is None or nb is None:
                return natural_id_compare(a, b)
            return draw_order_compare(na, nb)

        ranked = sorted(pumps, key=cmp_to_key(cmp_pumps))
        duty = ranked[0]

        def friction_to(
            s_map: dict[str, EdgeSizing],
            kind: FireTerminalKind,
        ) -> float | None:
            return fire_index_path_friction_m(
                net=net,
                system=sys,
                pump_id=duty,
                sizing=s_map,
                length_of=length_of,
                terminals=kind,
            )

        hf = friction_to(cur, FireTerminalKind.hydrant)
        standpipe_head = design_standpipe(
            risers=sys.standpipe_risers(net),
            building_height=Length(
                sys.static_lift_m(net, building, FireTerminalKind.hydrant)
            ),
            standpipe_class=sys.standpipe_class(net),
            index_path_friction=None if hf is None else Head(hf),
        ).pump_head.meters

        sprinkler_lift = sys.static_lift_m(
            net, building, FireTerminalKind.sprinkler
        )

        def sprinkler_head(s_map: dict[str, EdgeSizing]) -> float:
            f = friction_to(s_map, FireTerminalKind.sprinkler)
            return sprinkler_pump_rated_point(
                remote=remote,
                static_lift_m=sprinkler_lift,
                index_path_friction=None if f is None else Head(f),
            ).head.meters

        if sprinkler_head(cur) <= standpipe_head + 1e-9:
            continue

        cap_mm = 0.0
        for e in sys.edges:
            if e.service != ServiceType.fireHydrant or e.kind != EdgeKind.riser:
                continue
            s_e = cur.get(e.id)
            d = s_e.diameter.in_millimeters if s_e is not None else 0.0
            if d > cap_mm:
                cap_mm = d
        if cap_mm <= 0.0:
            cap_mm = k_min_riser_diameter_mm

        def is_head(nid: str) -> bool:
            n = net.node_by_id(nid)
            return n is not None and n.component == NodeComponent.sprinklerHead

        feed = sorted(
            e.id
            for e in sys.edges
            if e.service == ServiceType.fireSprinkler
            and e.id not in overridden
            and e.id not in parallel_leg_edge_ids
            and not is_head(pipe_ends.get(e.id, (e.from_id, e.to_id))[0])
            and not is_head(pipe_ends.get(e.id, (e.from_id, e.to_id))[1])
            and (
                (s_e := cur.get(e.id)) is not None
                and s_e.flow.cubic_meters_per_second >= demand * (1.0 - 1e-9)
            )
            and demand > 0.0
        )
        if not feed:
            continue

        work = dict(cur)
        changed = False
        while sprinkler_head(work) > standpipe_head + 1e-9:
            stepped = False
            for eid in feed:
                s = work[eid]
                d_mm = s.diameter.in_millimeters
                if d_mm >= cap_mm - 1e-9:
                    continue
                nxt_mm: float | None = None
                for d in ladder:
                    if d > d_mm + 1e-9:
                        nxt_mm = d
                        break
                if nxt_mm is None:
                    continue
                nd = Diameter.mm(cap_mm if nxt_mm > cap_mm else nxt_mm)
                work[eid] = s.with_bore(nd, velocity_from_flow(s.flow, nd))
                enlarged.add(eid)
                stepped = True
            if not stepped:
                break
            changed = True
        if changed:
            out = work

    return SprinklerFeedEnlargement(
        sizing=out if out is not None else sizing,
        enlarged=enlarged,
    )


export_camel_aliases(globals())
