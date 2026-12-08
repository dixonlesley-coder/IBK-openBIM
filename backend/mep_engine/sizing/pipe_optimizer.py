"""Pipe cut-plan optimiser, collinear chain merger, and duct sheet/accessories takeoff.

Ported verbatim from packages/mechx_engine/lib/sizing/pipe_optimizer.dart.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import math

from ..geometry.building import BuildingLevels, MountingHeights
from ..geometry.calibration import ScaleCalibration
from ..network.network import (
    EdgeKind,
    FlowRegime,
    NetEdge,
    Network,
    ServiceType,
    edge_length,
    effective_duct_product_for,
)
from ..standards.products import (
    DuctProduct,
    bjls_thickness_mm,
    duct_sheet_area_m2,
    pu_panel_thickness_mm,
)
from ._types import EdgeSizing, dual_dataclass, dual_kwargs, export_camel_aliases
from .bom import _dart_round, bom_material_for


@dual_kwargs
def stock_length_m_for_service(s: ServiceType) -> float:
    """Stock (per-pipe) length in metres for a service's pipe material (6 m fire steel, 4 m PVC/PPR)."""
    svc = ServiceType(s)
    return (
        6.0
        if svc in (ServiceType.fireSprinkler, ServiceType.fireHydrant)
        else 4.0
    )


@dual_kwargs
def duct_section_length_m(product: DuctProduct | str | None) -> float:
    """Standard fabrication SECTION length (m) for a duct product (4.0 m PU, 1.2 m BJLS/None)."""
    if product is not None and DuctProduct(product) == DuctProduct.pu:
        return 4.0
    return 1.2


@dual_kwargs
def stock_length_for_edge(e: NetEdge) -> float:
    """Stock / fabrication section length (m) for an edge's material."""
    if e.service.regime == FlowRegime.air:
        return duct_section_length_m(effective_duct_product_for(e))
    return stock_length_m_for_service(e.service)


@dual_dataclass
class CutBar:
    """One stock bar in the cut plan and the cut pieces taken from it."""

    pieces: list[float]

    @property
    def used(self) -> float:
        return sum(self.pieces, 0.0)


@dual_dataclass
class StockCutPlan:
    """The result of packing a group's required pieces into stock bars."""

    stock_length_m: float
    full_bars: int
    packed_bars: list[CutBar]
    required_m: float

    @property
    def total_bars(self) -> int:
        return self.full_bars + len(self.packed_bars)

    @property
    def purchased_m(self) -> float:
        return self.total_bars * self.stock_length_m

    @property
    def waste_m(self) -> float:
        return max(0.0, self.purchased_m - self.required_m)

    @property
    def waste_percent(self) -> float:
        return (
            0.0
            if self.purchased_m <= 0.0
            else 100.0 * self.waste_m / self.purchased_m
        )


@dual_kwargs
def plan_stock_cuts(
    piece_lengths_m: Iterable[float],
    stock_length_m: float,
) -> StockCutPlan:
    """Pack piece_lengths_m into stock bars of stock_length_m using first-fit-decreasing."""
    assert stock_length_m > 0.0, "stock length must be positive"
    full_bars = 0
    required = 0.0
    remainders: list[float] = []
    for raw in piece_lengths_m:
        val = float(raw)
        if val <= 1e-9:
            continue
        required += val
        whole = math.floor(val / stock_length_m)
        full_bars += whole
        rem = val - whole * stock_length_m
        if rem > 1e-6:
            remainders.append(rem)

    remainders.sort(reverse=True)
    bars: list[list[float]] = []
    used: list[float] = []
    for piece in remainders:
        placed = False
        for i in range(len(bars)):
            if used[i] + piece <= stock_length_m + 1e-9:
                bars[i].append(piece)
                used[i] += piece
                placed = True
                break
        if not placed:
            bars.append([piece])
            used.append(piece)

    return StockCutPlan(
        stock_length_m=float(stock_length_m),
        full_bars=full_bars,
        packed_bars=[CutBar(b) for b in bars],
        required_m=required,
    )


@dual_dataclass
class DuctSheetTakeoff:
    """Sheet-material takeoff for a single duct segment."""

    product: DuctProduct
    developed_area_m2: float
    sheet_area_m2: float
    sheets: int
    thickness_mm: float


@dual_kwargs
def duct_sheet_takeoff(
    edge: NetEdge,
    sizing: EdgeSizing,
    length_m: float,
) -> DuctSheetTakeoff | None:
    """Per-segment sheet-material takeoff for a duct edge of physical length_m. None for non-air."""
    if edge.service.regime != FlowRegime.air:
        return None
    product = DuctProduct(effective_duct_product_for(edge))
    perim_m = (
        2.0 * (sizing.width.meters + sizing.height.meters)
        if (sizing.is_rectangular and sizing.width is not None and sizing.height is not None)
        else math.pi * sizing.diameter.meters
    )
    area = perim_m * float(length_m)
    sheet_area = duct_sheet_area_m2(product)
    largest_mm = (
        max(sizing.width.in_millimeters, sizing.height.in_millimeters)
        if (sizing.is_rectangular and sizing.width is not None and sizing.height is not None)
        else sizing.diameter.in_millimeters
    )
    return DuctSheetTakeoff(
        product=product,
        developed_area_m2=area,
        sheet_area_m2=sheet_area,
        sheets=0 if sheet_area <= 0.0 else math.ceil(area / sheet_area),
        thickness_mm=(
            pu_panel_thickness_mm()
            if product == DuctProduct.pu
            else bjls_thickness_mm(largest_mm)
        ),
    )


@dual_dataclass
class DuctAccessories:
    """Ducting accessories needed to fabricate + install one duct segment."""

    product: DuctProduct
    sections: int
    perimeter_m: float
    flange_angle_m: float
    gasket_m: float
    hangers: int
    bolts: int


@dual_kwargs
def compute_duct_accessories(
    edge: NetEdge,
    sizing: EdgeSizing,
    length_m: float,
    hanger_spacing_m: float = 2.4,
    bolt_pitch_m: float = 0.15,
) -> DuctAccessories | None:
    """Per-segment ducting-accessories takeoff for a duct edge of physical length_m."""
    if edge.service.regime != FlowRegime.air:
        return None
    product = DuctProduct(effective_duct_product_for(edge))
    section = stock_length_for_edge(edge)
    sections = 0 if length_m <= 0.0 else max(1, math.ceil(length_m / section))
    perim = (
        2.0 * (sizing.width.meters + sizing.height.meters)
        if (sizing.is_rectangular and sizing.width is not None and sizing.height is not None)
        else math.pi * sizing.diameter.meters
    )
    frames = 2 * sections
    bolts_per_frame = 0 if perim <= 0.0 else max(4, math.ceil(perim / bolt_pitch_m))
    return DuctAccessories(
        product=product,
        sections=sections,
        perimeter_m=perim,
        flange_angle_m=frames * perim,
        gasket_m=sections * perim,
        hangers=0 if length_m <= 0.0 else max(1, math.ceil(length_m / hanger_spacing_m)),
        bolts=frames * bolts_per_frame,
    )


@dual_dataclass
class PipeChainEdge:
    """One run segment's place within its continuous pipe chain."""

    edge_id: str
    offset_at_from_m: float
    offset_at_to_m: float


@dual_dataclass
class PipeChain:
    """A maximal continuous straight pipe/duct of collinear same-(service,diameter,material) runs."""

    service: ServiceType
    diameter_mm: int
    stock_length_m: float
    length_m: float
    edges: list[PipeChainEdge]
    material: str = ""


_K_COLLINEAR_COS: float = 0.978


@dual_dataclass
class Offset2:
    """2-D point helper (pure Python, matching Dart Offset2)."""

    dx: float
    dy: float


def _dir_at_node(
    edge_id: str,
    node: str,
    runs: Mapping[str, NetEdge],
    p_from: Mapping[str, Offset2],
    p_to: Mapping[str, Offset2],
    *,
    incoming: bool,
) -> Offset2 | None:
    e = runs[edge_id]
    node_pt = p_from[edge_id] if e.from_id == node else p_to[edge_id]
    other_pt = p_to[edge_id] if e.from_id == node else p_from[edge_id]
    vx = other_pt.dx - node_pt.dx
    vy = other_pt.dy - node_pt.dy
    length = math.sqrt(vx * vx + vy * vy)
    if length < 1e-9:
        return None
    ux = vx / length
    uy = vy / length
    return Offset2(-ux, -uy) if incoming else Offset2(ux, uy)


@dual_kwargs
def build_pipe_chains(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    calibration_by_sheet: Mapping[str, ScaleCalibration],
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
) -> list[PipeChain]:
    """Merge the sized RUN network into continuous collinear pipe chains (risers excluded)."""
    m = mounting if mounting is not None else MountingHeights()

    def group_of(
        e: NetEdge,
    ) -> tuple[ServiceType, int, float, str] | None:
        if e.kind != EdgeKind.run:
            return None
        es = sizing.get(e.id)
        if es is None:
            return None
        return (
            e.service,
            _dart_round(es.diameter.in_millimeters),
            stock_length_for_edge(e),
            bom_material_for(e),
        )

    runs: dict[str, NetEdge] = {}
    p_from: dict[str, Offset2] = {}
    p_to: dict[str, Offset2] = {}
    len_m: dict[str, float] = {}

    for e in net.edges:
        if group_of(e) is None:
            continue
        a = net.node_by_id(e.from_id)
        b = net.node_by_id(e.to_id)
        if a is None or b is None:
            continue
        if a.sheet_id != b.sheet_id or a.floor_index != b.floor_index:
            continue
        runs[e.id] = e
        p_from[e.id] = Offset2(a.x, a.y)
        p_to[e.id] = Offset2(b.x, b.y)
        len_m[e.id] = edge_length(
            e,
            net,
            calibration_by_sheet=calibration_by_sheet,
            building=building,
            mounting=m,
        ).meters

    incident: dict[str, list[str]] = {}
    for e in runs.values():
        incident.setdefault(e.from_id, []).append(e.id)
        incident.setdefault(e.to_id, []).append(e.id)

    def next_edge_through(node: str, via_id: str) -> str | None:
        here = incident.get(node, ())
        if len(here) != 2:
            return None
        other_id = here[1] if here[0] == via_id else here[0]
        if other_id == via_id:
            return None
        g1 = group_of(runs[via_id])
        g2 = group_of(runs[other_id])
        if g1 != g2:
            return None
        in_dir = _dir_at_node(via_id, node, runs, p_from, p_to, incoming=True)
        out_dir = _dir_at_node(other_id, node, runs, p_from, p_to, incoming=False)
        if in_dir is None or out_dir is None:
            return None
        dot = in_dir.dx * out_dir.dx + in_dir.dy * out_dir.dy
        return other_id if dot >= _K_COLLINEAR_COS else None

    visited: set[str] = set()
    chains: list[PipeChain] = []

    for start_id in runs:
        if start_id in visited:
            continue
        end_edge = start_id
        end_node = runs[start_id].from_id
        guard: set[str] = set()
        while True:
            prev = next_edge_through(end_node, end_edge)
            if prev is None or prev in guard:
                break
            guard.add(prev)
            e = runs[prev]
            end_node = e.to_id if e.from_id == end_node else e.from_id
            end_edge = prev

        ordered: list[PipeChainEdge] = []
        cur = end_edge
        at_node = end_node
        cum = 0.0
        g = group_of(runs[start_id])
        assert g is not None
        while True:
            if cur in visited:
                break
            visited.add(cur)
            e = runs[cur]
            far_node = e.to_id if e.from_id == at_node else e.from_id
            seg_l = len_m.get(cur, 0.0)
            off_at_start = cum
            off_at_far = cum + seg_l
            off_from = off_at_start if e.from_id == at_node else off_at_far
            off_to = off_at_far if e.from_id == at_node else off_at_start
            ordered.append(PipeChainEdge(cur, off_from, off_to))
            cum += seg_l
            nxt = next_edge_through(far_node, cur)
            if nxt is None or nxt in visited:
                break
            cur = nxt
            at_node = far_node

        chains.append(
            PipeChain(
                service=g[0],
                diameter_mm=g[1],
                material=g[3],
                stock_length_m=g[2],
                length_m=cum,
                edges=ordered,
            )
        )
    return chains


@dual_dataclass
class PipeCutGroup:
    """A cut-plan summary for one (service, diameter, material) of pipe."""

    service: ServiceType
    diameter_mm: int
    stock_length_m: float
    plan: StockCutPlan
    material: str = ""


@dual_kwargs
def build_pipe_cut_plan(chains: Sequence[PipeChain]) -> list[PipeCutGroup]:
    """Build per-(service, diameter, material) cut plan from merged chains."""
    by_group: dict[tuple[ServiceType, int, float, str], list[float]] = {}
    for c in chains:
        if c.length_m <= 1e-9:
            continue
        key = (c.service, c.diameter_mm, c.stock_length_m, c.material)
        by_group.setdefault(key, []).append(c.length_m)

    groups = [
        PipeCutGroup(
            service=k[0],
            diameter_mm=k[1],
            material=k[3],
            stock_length_m=k[2],
            plan=plan_stock_cuts(vals, k[2]),
        )
        for k, vals in by_group.items()
    ]
    groups.sort(
        key=lambda grp: (grp.service.index, grp.diameter_mm, grp.material)
    )
    return groups


export_camel_aliases(globals())
