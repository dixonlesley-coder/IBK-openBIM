"""Basic spanning-tree accumulation and single-edge/network sizing primitives.

Ported verbatim from packages/mechx_engine/lib/sizing/network_sizing.dart (lines 189-958).
Re-exported by network_sizing.py.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ..hydraulics import manning_velocity, velocity_from_flow
from ..network.network import EdgeKind, FlowRegime, NetEdge, Network, ServiceType
from ..units import Diameter, FlowRate, Length, Velocity
from . import water_supply_sizing as water
from ._types import (
    DuctShape,
    DuctSizingMethod,
    EdgeSizing,
    SizingContext,
    dual_dataclass,
    dual_kwargs,
    export_camel_aliases,
    fire_minimum_diameter,
)

_K_DIAMETER_EPS_M: float = 1e-9


@dual_dataclass
class ParentLink:
    edge_id: str
    parent: str

    def __iter__(self):
        yield self.edge_id
        yield self.parent


@dual_dataclass
class SpanningTree:
    order: list[str]
    parent_of: dict[str, ParentLink]

    def __iter__(self):
        yield self.order
        yield self.parent_of


@dual_kwargs
def _floor_zero_balanced_loop_edges(
    *,
    net: Network,
    result: dict[str, EdgeSizing],
    all_flows: Mapping[str, FlowRate],
    edge_flow_from: Mapping[str, str],
    zero_balanced: set[str] | frozenset[str],
    size_overrides: Mapping[str, Diameter],
) -> None:
    """Round 79 — floor zero-flow balanced symmetric loop edges at adjacent flowing bore."""
    for eid in sorted(zero_balanced):
        if eid in size_overrides:
            continue
        f_val = all_flows[eid].cubic_meters_per_second if eid in all_flows else 0.0
        if f_val > 1e-15:
            continue
        e = net.edge_by_id(eid)
        if e is None:
            continue
        floor: EdgeSizing | None = None
        for end in (e.from_id, e.to_id):
            for x in net.edges_at(end):
                if x.id == eid or x.service != e.service:
                    continue
                if x.id in zero_balanced:
                    continue
                xs = result.get(x.id)
                if xs is None or xs.flow.cubic_meters_per_second <= 1e-15:
                    continue
                if floor is None or xs.diameter.meters < floor.diameter.meters:
                    floor = xs
        if floor is None:
            continue
        own = result.get(eid)
        if own is not None and own.diameter.meters + 1e-9 >= floor.diameter.meters:
            continue
        result[eid] = EdgeSizing(
            edge_id=eid,
            service=e.service,
            flow=FlowRate(0.0),
            diameter=floor.diameter,
            velocity=Velocity(0.0),
            width=floor.width,
            height=floor.height,
            flow_from_id=edge_flow_from.get(eid),
        )


_floorZeroBalancedLoopEdges = _floor_zero_balanced_loop_edges


@dual_kwargs
def service_spanning_tree(
    *,
    net: Network,
    service: ServiceType,
    root_id: str,
    deferred_edge_ids: set[str] | frozenset[str] = frozenset(),
    extra_root_ids: list[str] | tuple[str, ...] = (),
) -> SpanningTree:
    """Deterministic BFS spanning tree of service's subgraph reachable from root_id."""
    adjacency: dict[str, list[tuple[str, str]]] = {}
    for e in net.edges:
        if e.service != service:
            continue
        adjacency.setdefault(e.from_id, []).append((e.id, e.to_id))
        adjacency.setdefault(e.to_id, []).append((e.id, e.from_id))
    for links in adjacency.values():
        links.sort(key=lambda item: (item[0], item[1]))

    order: list[str] = [root_id]
    visited: set[str] = {root_id}
    for r in extra_root_ids:
        if r not in visited:
            visited.add(r)
            order.append(r)

    parent_of: dict[str, ParentLink] = {}
    # Round 60 — on a MULTI-outfall gravity tree each outfall's short RUN chain
    # to its stack foot (degree-2 nodes up to the first riser) is seeded with its outfall.
    if extra_root_ids:
        for r in list(order):
            cur = r
            came_by: str | None = None
            while True:
                links = [l for l in adjacency.get(cur, ()) if l[0] != came_by]
                if len(links) != 1:
                    break
                l_edge_id, l_other = links[0]
                if l_edge_id in deferred_edge_ids:
                    break
                edge = net.edge_by_id(l_edge_id)
                if edge is None or edge.kind != EdgeKind.run:
                    break
                if l_other in visited:
                    break
                visited.add(l_other)
                parent_of[l_other] = ParentLink(edge_id=l_edge_id, parent=cur)
                order.append(l_other)
                came_by = l_edge_id
                cur = l_other

    head = 0
    while True:
        while head < len(order):
            n = order[head]
            head += 1
            for l_edge_id, l_other in adjacency.get(n, ()):
                if l_edge_id in deferred_edge_ids:
                    continue
                if l_other not in visited:
                    visited.add(l_other)
                    parent_of[l_other] = ParentLink(edge_id=l_edge_id, parent=n)
                    order.append(l_other)
        grew = False
        for n in list(order):
            for l_edge_id, l_other in adjacency.get(n, ()):
                if l_edge_id not in deferred_edge_ids:
                    continue
                if l_other not in visited:
                    visited.add(l_other)
                    parent_of[l_other] = ParentLink(edge_id=l_edge_id, parent=n)
                    order.append(l_other)
                    grew = True
        if not grew:
            break

    return SpanningTree(order=order, parent_of=parent_of)


@dual_kwargs
def _accumulate_on_tree(
    *,
    net: Network,
    service: ServiceType,
    root_id: str,
    terminal: Callable[[str], float],
    edge_parent: dict[str, str] | None = None,
    deferred_edge_ids: set[str] | frozenset[str] = frozenset(),
    extra_root_ids: list[str] | tuple[str, ...] = (),
) -> dict[str, float]:
    tree = service_spanning_tree(
        net=net,
        service=service,
        root_id=root_id,
        deferred_edge_ids=deferred_edge_ids,
        extra_root_ids=extra_root_ids,
    )
    sums: dict[str, float] = {n: float(terminal(n)) for n in tree.order}
    out: dict[str, float] = {}
    for n in reversed(tree.order):
        p = tree.parent_of.get(n)
        if p is None:
            continue
        out[p.edge_id] = sums[n]
        if edge_parent is not None:
            edge_parent[p.edge_id] = p.parent
        sums[p.parent] = sums[p.parent] + sums[n]
    return out


_accumulateOnTree = _accumulate_on_tree


@dual_kwargs
def accumulate_flows(
    *,
    net: Network,
    service: ServiceType,
    root_id: str,
    terminal_demand: Mapping[str, FlowRate],
    edge_parent: dict[str, str] | None = None,
    deferred_edge_ids: set[str] | frozenset[str] = frozenset(),
    extra_root_ids: list[str] | tuple[str, ...] = (),
) -> dict[str, FlowRate]:
    """Accumulate downstream demand onto every edge of service rooted at root_id."""
    raw = _accumulate_on_tree(
        net=net,
        service=service,
        root_id=root_id,
        terminal=lambda n: (
            terminal_demand[n].cubic_meters_per_second if n in terminal_demand else 0.0
        ),
        edge_parent=edge_parent,
        deferred_edge_ids=deferred_edge_ids,
        extra_root_ids=extra_root_ids,
    )
    return {k: FlowRate(v) for k, v in raw.items()}


@dual_kwargs
def accumulate_fixture_units(
    *,
    net: Network,
    service: ServiceType,
    root_id: str,
    terminal_units: Mapping[str, float],
    edge_parent: dict[str, str] | None = None,
    deferred_edge_ids: set[str] | frozenset[str] = frozenset(),
    extra_root_ids: list[str] | tuple[str, ...] = (),
) -> dict[str, float]:
    """Accumulate downstream fixture-unit (UBAP/DFU) load onto every edge rooted at root_id."""
    return _accumulate_on_tree(
        net=net,
        service=service,
        root_id=root_id,
        terminal=lambda n: float(terminal_units.get(n, 0.0)),
        edge_parent=edge_parent,
        deferred_edge_ids=deferred_edge_ids,
        extra_root_ids=extra_root_ids,
    )


def size_edge(edge: NetEdge, flow: FlowRate, ctx: SizingContext) -> EdgeSizing:
    """Size one edge carrying flow via the correct §7 path (pressurized / air / gravity)."""
    regime = edge.service.regime
    if regime == FlowRegime.pressurized:
        r = water.size_for_flow(
            flow=flow,
            max_velocity=(
                ctx.max_fire_velocity
                if fire_minimum_diameter(edge) is not None
                else ctx.max_supply_velocity
            ),
            material=ctx.pipe_material,
            min_diameter=ctx.fire_minimum_for(edge),
        )
        return EdgeSizing(
            edge_id=edge.id,
            service=edge.service,
            flow=flow,
            diameter=r.diameter,
            velocity=r.velocity,
            over_capacity=r.over_velocity,
        )
    if regime == FlowRegime.air:
        from . import duct_sizing as duct

        if ctx.duct_shape == DuctShape.rectangular:
            if ctx.duct_method == DuctSizingMethod.equalFriction:
                rr = duct.size_rectangular_by_equal_friction(
                    airflow=flow,
                    target_pa_per_metre=ctx.duct_equal_friction_pa,
                    aspect_ratio=ctx.duct_aspect_ratio,
                    max_velocity=ctx.max_duct_velocity,
                )
            else:
                rr = duct.size_rectangular_by_velocity(
                    airflow=flow,
                    max_velocity=ctx.max_duct_velocity,
                    aspect_ratio=ctx.duct_aspect_ratio,
                )
            return EdgeSizing(
                edge_id=edge.id,
                service=edge.service,
                flow=flow,
                diameter=rr.equivalent_diameter,
                velocity=rr.actual_velocity,
                width=rr.width,
                height=rr.height,
                over_capacity=rr.over_capacity,
            )
        if ctx.duct_method == DuctSizingMethod.equalFriction:
            rd = duct.size_by_equal_friction(
                airflow=flow,
                target_pa_per_metre=ctx.duct_equal_friction_pa,
                max_velocity=ctx.max_duct_velocity,
            )
        else:
            rd = duct.size_by_velocity(
                airflow=flow,
                max_velocity=ctx.max_duct_velocity,
            )
        return EdgeSizing(
            edge_id=edge.id,
            service=edge.service,
            flow=flow,
            diameter=rd.diameter,
            velocity=rd.actual_velocity,
            over_capacity=rd.over_capacity,
        )

    # FlowRegime.gravity
    from . import drainage_sizing as drain

    rg = drain.size_for_flow(
        flow=flow,
        slope=ctx.drainage_slope,
        fill_ratio=ctx.drainage_fill_ratio,
        manning_n=ctx.drainage_manning_n,
    )
    return EdgeSizing(
        edge_id=edge.id,
        service=edge.service,
        flow=flow,
        diameter=rg.diameter,
        velocity=rg.full_bore_velocity,
        self_cleansing_ok=(True if edge.service == ServiceType.vent else rg.self_cleansing),
    )


@dual_kwargs
def apply_size_override(
    sizing: EdgeSizing,
    override: Diameter,
    *,
    ctx: SizingContext | None = None,
    edge: NetEdge | None = None,
    code_minimum: Diameter | None = None,
    minimum_compliant: Diameter | None = None,
    manning_run: bool = False,
) -> EdgeSizing:
    """Apply a manual nominal-size override to an auto-computed sizing."""
    is_drainage = sizing.service == ServiceType.drainage
    manning_basis = (is_drainage or manning_run) and ctx is not None and override.meters > 0.0

    if override.meters <= 0.0:
        velocity = Velocity(0.0)
    elif sizing.service == ServiceType.vent:
        velocity = Velocity(0.0)
    elif manning_basis:
        assert ctx is not None
        from .drainage_advisory import effective_drainage_slope, laid_gravity_slope

        slope = (
            ctx.drainage_slope
            if not is_drainage
            else (
                laid_gravity_slope(edge, ctx.drainage_slope, override.in_millimeters)
                if edge is not None
                else effective_drainage_slope(ctx.drainage_slope, override.in_millimeters)
            )
        )
        velocity = manning_velocity(
            manning_n=ctx.drainage_manning_n,
            hydraulic_radius=Length(override.meters / 4.0),
            slope=slope,
        )
    else:
        velocity = velocity_from_flow(sizing.flow, override)

    if manning_basis:
        from . import drainage_sizing as drain

        self_cleansing_ok = (
            velocity.meters_per_second >= drain.k_self_cleansing_velocity_mps
            or (
                code_minimum is not None
                and override.meters <= code_minimum.meters + _K_DIAMETER_EPS_M
            )
        )
    else:
        self_cleansing_ok = sizing.self_cleansing_ok

    below_code_min = sizing.below_code_minimum or (
        minimum_compliant is not None
        and override.meters > 0.0
        and override.meters < minimum_compliant.meters - _K_DIAMETER_EPS_M
    )

    return EdgeSizing(
        edge_id=sizing.edge_id,
        service=sizing.service,
        flow=sizing.flow,
        diameter=override,
        velocity=velocity,
        over_capacity=sizing.over_capacity,
        stack_raised_for_branch=sizing.stack_raised_for_branch,
        flow_from_id=sizing.flow_from_id,
        self_cleansing_ok=self_cleansing_ok,
        loop_unbalanced=sizing.loop_unbalanced,
        demand_curve_extrapolated=sizing.demand_curve_extrapolated,
        below_code_minimum=below_code_min,
    )


@dual_kwargs
def size_network(
    net: Network,
    edge_flows: Mapping[str, FlowRate],
    ctx: SizingContext,
    *,
    size_overrides: Mapping[str, Diameter] | None = None,
) -> dict[str, EdgeSizing]:
    """Size every edge that has an accumulated edge_flows entry."""
    overrides = size_overrides or {}
    result: dict[str, EdgeSizing] = {}
    for edge in net.edges:
        flow = edge_flows.get(edge.id)
        if flow is None:
            continue
        if edge.service.regime == FlowRegime.air and flow.cubic_meters_per_second <= 0.0:
            continue
        sized = size_edge(edge, flow, ctx)
        override = overrides.get(edge.id)
        result[edge.id] = (
            sized
            if override is None
            else apply_size_override(sized, override, ctx=ctx, edge=edge)
        )
    return result


export_camel_aliases(globals())
