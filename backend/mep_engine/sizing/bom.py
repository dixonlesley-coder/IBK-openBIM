"""Bill-of-Materials aggregator — pipe/duct lines, topology fittings, and component/equipment takeoff.

Ported verbatim from packages/mechx_engine/lib/sizing/bom.dart.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import math
import re
from typing import Any

from ..geometry.building import BuildingLevels, MountingHeights
from ..geometry.calibration import ScaleCalibration
from ..network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    edge_length,
    effective_duct_product_for,
    run_pixel_length,
    run_vertical_leg,
)
from ..standards.products import DuctProduct, PipeProduct
from ..units import Length
from ._types import (
    DartStrEnum,
    EdgeSizing,
    dual_dataclass,
    dual_kwargs,
    export_camel_aliases,
)


def _dart_round(x: float) -> int:
    """Match Dart double.round() (ties round half away from zero)."""
    n = math.trunc(x)
    rem = x - n
    if x >= 0.0:
        return n + 1 if rem >= 0.5 else n
    return n - 1 if rem <= -0.5 else n


def _dart_fixed(val: float, decimals: int) -> str:
    """Match Dart double.toStringAsFixed(decimals) (half away from zero)."""
    q = Decimal(10) ** -decimals if decimals > 0 else Decimal(1)
    return str(Decimal(str(val)).quantize(q, rounding=ROUND_HALF_UP))


# ── Riser-tag helpers (Wave 2 fallback from report/riser_tags.dart) ─────────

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

_LANTAI_RE = re.compile(r"^lantai\s*(\d+)$", re.IGNORECASE)
_BASEMENT_RE = re.compile(r"^(?:basement|b)\s*(\d+)$", re.IGNORECASE)
_GROUND_NAMES: frozenset[str] = frozenset(
    {"ground", "ground floor", "gf", "dasar", "lantai dasar"}
)
_ROOF_NAMES: frozenset[str] = frozenset({"atap", "roof", "lantai atap"})


def _fallback_riser_service_code(s: ServiceType) -> str:
    return _RISER_SERVICE_CODES[ServiceType(s)]


def _floor_name_level_code(name: str) -> str | None:
    s = re.sub(r"\s+", " ", name.strip())
    m_lantai = _LANTAI_RE.match(s)
    if m_lantai is not None:
        return f"L{int(m_lantai.group(1))}"
    m_basement = _BASEMENT_RE.match(s)
    if m_basement is not None:
        return f"B{int(m_basement.group(1))}"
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
    codes: list[str | None] = [_floor_name_level_code(f.name) for f in floors]
    resolved: list[str] = [
        codes[i] if codes[i] is not None else _index_level_code(i, building)  # type: ignore[misc]
        for i in range(len(codes))
    ]
    unique = len(set(resolved)) == len(resolved)
    hit = unique and any(c is not None for c in codes)
    return codes if hit else None


def _fallback_floor_locator_token(
    floor_index: int,
    building: BuildingLevels | None = None,
) -> str:
    if building is None:
        return f"F{floor_index + 1}"
    named = _named_level_codes(building)
    if named is not None and 0 <= floor_index < len(named):
        c = named[floor_index]
        if c is not None:
            return c
    return _index_level_code(floor_index, building)


@dataclass(frozen=True, slots=True)
class _RiserRef:
    edge_id: str
    x: float
    order: int


def _fallback_riser_tags(
    net: Network,
    focus: ServiceType | None = None,
) -> dict[str, str]:
    x_bucket = 12.0
    out: dict[str, str] = {}
    node_order: dict[str, int] = {
        node.id: idx for idx, node in enumerate(net.nodes)
    }
    services = [ServiceType(focus)] if focus is not None else list(ServiceType)

    def bucket_of(x: float) -> float:
        return _dart_round(x / x_bucket) * x_bucket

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
        index_of_bucket = {b_key: idx + 1 for idx, b_key in enumerate(buckets)}
        code = _fallback_riser_service_code(service)
        for r in risers:
            out[r.edge_id] = f"{code}-R{index_of_bucket[bucket_of(r.x)]}"

    return out


try:
    from ..report.riser_tags import (  # type: ignore[import-not-found]
        floor_locator_token,
        riser_service_code,
        riser_tags,
    )
except ImportError:
    riser_service_code = _fallback_riser_service_code
    floor_locator_token = _fallback_floor_locator_token
    riser_tags = _fallback_riser_tags


# ── BOM Lines ───────────────────────────────────────────────────────────────


@dual_dataclass
class BomLine:
    """One row in the bill of materials."""

    service: ServiceType
    kind: EdgeKind
    diameter_mm: int
    total_length: Length
    segment_count: int
    material: str = ""
    tag: str = ""
    manual: bool = False
    width_mm: int | None = None
    height_mm: int | None = None
    floor_index: int | None = None
    unmeasured_segments: int = 0
    assumed: bool = False
    pressure_class: str = ""

    @property
    def has_unmeasured(self) -> bool:
        """True when at least one edge of this line could not be measured."""
        return self.unmeasured_segments > 0

    @property
    def size_label(self) -> str:
        """Set-wide size notation (N18): WxH rect duct, Ø<mm> round duct, DN<mm> pipe."""
        if self.width_mm is not None and self.height_mm is not None:
            return f"{self.width_mm}x{self.height_mm}"
        return f"Ø{self.diameter_mm}" if self.service.is_air else f"DN{self.diameter_mm}"

    @property
    def csv_size(self) -> str:
        """CSV nominal_size_mm cell: plain mm for round duct / pipe, or WxH for rect duct."""
        if self.width_mm is not None and self.height_mm is not None:
            return f"{self.width_mm}x{self.height_mm}"
        return f"{self.diameter_mm}"


@dual_kwargs
def bom_material_for(edge: NetEdge) -> str:
    """Resolve the material CODE a BOM line prices under."""
    if edge.service.is_air:
        dp = DuctProduct(effective_duct_product_for(edge))
        return "BJLS" if dp == DuctProduct.bjls else "PU"
    p = edge.pipe_product
    if p is not None:
        pp = PipeProduct(p)
        if pp in (PipeProduct.pprPn10, PipeProduct.pprPn16, PipeProduct.pprPn20):
            return "PPR"
        if pp in (
            PipeProduct.pvcAw,
            PipeProduct.pvcD,
            PipeProduct.pvcJis,
            PipeProduct.acousticPvc,
        ):
            return "PVC"
        if pp == PipeProduct.castIron:
            return "CI"
        if pp == PipeProduct.hdpe:
            return "HDPE"
    if edge.service in (ServiceType.coldWater, ServiceType.hotWater):
        return "PPR"
    if edge.service in (
        ServiceType.drainage,
        ServiceType.vent,
        ServiceType.rainwater,
    ):
        return "PVC"
    if edge.service in (ServiceType.fireSprinkler, ServiceType.fireHydrant):
        return "BS"
    return "GI"


@dataclass
class _BomAcc:
    meters: float
    count: int
    riser_tags: set[str]
    manual: bool
    unmeasured: int


@dual_kwargs
def build_bom(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    calibration_by_sheet: Mapping[str, ScaleCalibration],
    building: BuildingLevels,
    group_by_floor: bool = False,
    mounting: MountingHeights | None = None,
    pressure_class_by_edge_id: Mapping[str, str] | None = None,
) -> list[BomLine]:
    """Aggregate net + sizing into a sorted bill of materials."""
    m = mounting if mounting is not None else MountingHeights()
    pclass_map = pressure_class_by_edge_id if pressure_class_by_edge_id is not None else {}
    riser_tag_by_edge = riser_tags(net, None)

    acc: dict[
        tuple[
            ServiceType,
            EdgeKind,
            int,
            str,
            int | None,
            int | None,
            int | None,
            str,
        ],
        _BomAcc,
    ] = {}

    for edge in net.edges:
        es = sizing.get(edge.id)
        if es is None:
            continue

        diameter_mm = _dart_round(es.diameter.in_millimeters)
        material = bom_material_for(edge)
        width_mm = (
            _dart_round(es.width.in_millimeters)
            if (es.is_rectangular and es.width is not None)
            else None
        )
        height_mm = (
            _dart_round(es.height.in_millimeters)
            if (es.is_rectangular and es.height is not None)
            else None
        )
        from_node = net.node_by_id(edge.from_id)
        floor_index = (
            from_node.floor_index
            if (group_by_floor and edge.kind == EdgeKind.run and from_node is not None)
            else None
        )
        pclass = pclass_map.get(edge.id, "")
        key = (
            edge.service,
            edge.kind,
            diameter_mm,
            material,
            width_mm,
            height_mm,
            floor_index,
            pclass,
        )

        length = edge_length(
            edge,
            net,
            calibration_by_sheet=calibration_by_sheet,
            building=building,
            mounting=m,
        )

        rt = riser_tag_by_edge.get(edge.id) if edge.kind == EdgeKind.riser else None
        manual = edge.size_override is not None
        unmeasured = (
            1
            if (
                edge.kind == EdgeKind.run
                and (
                    from_node is None
                    or calibration_by_sheet.get(from_node.sheet_id) is None
                )
            )
            else 0
        )

        prev = acc.get(key)
        if prev is None:
            acc[key] = _BomAcc(
                meters=length.meters,
                count=1,
                riser_tags={rt} if rt is not None else set(),
                manual=manual,
                unmeasured=unmeasured,
            )
        else:
            if rt is not None:
                prev.riser_tags.add(rt)
            prev.meters += length.meters
            prev.count += 1
            prev.manual = prev.manual or manual
            prev.unmeasured += unmeasured

    def tag_for(
        service: ServiceType,
        kind: EdgeKind,
        floor_idx: int | None,
        tags: set[str],
    ) -> str:
        code = riser_service_code(service)
        if kind == EdgeKind.riser:
            if not tags:
                return code
            return "/".join(sorted(tags))
        return (
            code
            if floor_idx is None
            else f"{code}-{floor_locator_token(floor_idx, building)}"
        )

    lines = [
        BomLine(
            service=k[0],
            kind=k[1],
            diameter_mm=k[2],
            material=k[3],
            tag=tag_for(k[0], k[1], k[6], v.riser_tags),
            manual=v.manual,
            width_mm=k[4],
            height_mm=k[5],
            total_length=Length(v.meters),
            segment_count=v.count,
            floor_index=k[6],
            unmeasured_segments=v.unmeasured,
            pressure_class=k[7],
        )
        for k, v in acc.items()
    ]

    lines.sort(
        key=lambda line: (
            line.service.index,
            line.kind.index,
            -1 if line.floor_index is None else line.floor_index,
            line.diameter_mm,
            line.material,
            -1 if line.width_mm is None else line.width_mm,
            -1 if line.height_mm is None else line.height_mm,
            line.pressure_class,
        )
    )
    return lines


compute_bom = build_bom


# ── Fittings ────────────────────────────────────────────────────────────────


class FittingType(DartStrEnum):
    """Kind of pipe/duct fitting inferred from network topology."""

    elbow = "elbow"
    tee = "tee"
    cross = "cross"
    reducer = "reducer"


@dual_dataclass
class FittingLine:
    """One grouped fittings row: count of type at diameter_mm for service in material."""

    service: ServiceType
    type: FittingType
    diameter_mm: int
    count: int
    material: str = ""
    width_mm: int | None = None
    height_mm: int | None = None

    @property
    def size_label(self) -> str:
        """Set-wide size notation (N18): WxH rect duct, Ø<mm> round duct, DN<mm> pipe."""
        if self.width_mm is not None and self.height_mm is not None:
            return f"{self.width_mm}x{self.height_mm}"
        return f"Ø{self.diameter_mm}" if self.service.is_air else f"DN{self.diameter_mm}"

    @property
    def csv_size(self) -> str:
        """CSV size cell: WxH for rectangular duct, else plain mm."""
        if self.width_mm is not None and self.height_mm is not None:
            return f"{self.width_mm}x{self.height_mm}"
        return f"{self.diameter_mm}"


_K_PASS_THROUGH_COS: float = -0.978


@dual_kwargs
def build_fittings(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    building: BuildingLevels | None = None,
    mounting: MountingHeights | None = None,
) -> list[FittingLine]:
    """Estimate fittings from node topology + per-edge sizes (plus vertical run legs)."""
    m = mounting if mounting is not None else MountingHeights()

    by_node: dict[str, dict[ServiceType, list[tuple[int, NetEdge]]]] = {}
    rect_of: dict[str, tuple[int, int]] = {}

    for edge in net.edges:
        es = sizing.get(edge.id)
        if es is None:
            continue
        mm = _dart_round(es.diameter.in_millimeters)
        if es.is_rectangular and es.width is not None and es.height is not None:
            rect_of[edge.id] = (
                _dart_round(es.width.in_millimeters),
                _dart_round(es.height.in_millimeters),
            )
        for node_id in (edge.from_id, edge.to_id):
            by_node.setdefault(node_id, {}).setdefault(edge.service, []).append(
                (mm, edge)
            )

    def size_key(item: tuple[int, NetEdge]) -> str:
        r = rect_of.get(item[1].id)
        return f"{item[0]}" if r is None else f"{r[0]}x{r[1]}"

    def inline_terminal(node_id: str) -> bool:
        n = net.node_by_id(node_id)
        c = n.component if n is not None else None
        return (
            c is not None
            and c.role == NodeRole.fixture
            and c != NodeComponent.cleanout
            and c != NodeComponent.airVent
            and c != NodeComponent.fireExtinguisher
        )

    def dir_from(node_id: str, edge: NetEdge) -> tuple[float, float] | None:
        here = net.node_by_id(node_id)
        far_id = edge.to_id if edge.from_id == node_id else edge.from_id
        far = net.node_by_id(far_id)
        if here is None or far is None:
            return None
        dx = far.x - here.x
        dy = far.y - here.y
        length = math.sqrt(dx * dx + dy * dy)
        if length <= 1e-9:
            return None
        return (dx / length, dy / length)

    def is_pass_through(node_id: str, a: NetEdge, b: NetEdge) -> bool:
        if a.kind == EdgeKind.riser and b.kind == EdgeKind.riser:
            return True
        if a.kind != EdgeKind.run or b.kind != EdgeKind.run:
            return False
        da = dir_from(node_id, a)
        db = dir_from(node_id, b)
        if da is None or db is None:
            return False
        return da[0] * db[0] + da[1] * db[1] <= _K_PASS_THROUGH_COS

    acc: dict[
        tuple[ServiceType, FittingType, int, str, int | None, int | None], int
    ] = {}

    def add(
        s: ServiceType,
        t: FittingType,
        mm: int,
        mat: str,
        n_cnt: int,
        rect: tuple[int, int] | None,
    ) -> None:
        key = (
            s,
            t,
            mm,
            mat,
            rect[0] if rect is not None else None,
            rect[1] if rect is not None else None,
        )
        acc[key] = acc.get(key, 0) + n_cnt

    for node_id, services in by_node.items():
        node_obj = net.node_by_id(node_id)
        plant = node_obj is not None and node_obj.role == NodeRole.plant
        for service, incident in services.items():
            k = len(incident)
            best = incident[0]
            for e_item in incident[1:]:
                if e_item[0] > best[0] or (
                    e_item[0] == best[0]
                    and bom_material_for(e_item[1]) < bom_material_for(best[1])
                ):
                    best = e_item
            mm = best[0]
            mat = bom_material_for(best[1])
            rect = rect_of.get(best[1].id)
            if plant:
                pass
            elif k == 2:
                if inline_terminal(node_id):
                    add(service, FittingType.tee, mm, mat, 1, rect)
                elif not is_pass_through(node_id, incident[0][1], incident[1][1]):
                    add(service, FittingType.elbow, mm, mat, 1, rect)
            elif k == 3:
                add(service, FittingType.tee, mm, mat, 1, rect)
            elif k == 4:
                add(service, FittingType.cross, mm, mat, 1, rect)
            elif k > 4:
                add(service, FittingType.tee, mm, mat, k - 2, rect)

            distinct = len({size_key(x) for x in incident})
            if distinct > 1:
                add(service, FittingType.reducer, mm, mat, distinct - 1, rect)

    if building is not None:
        for edge in net.edges:
            if edge.kind != EdgeKind.run:
                continue
            es = sizing.get(edge.id)
            if es is None:
                continue
            if run_pixel_length(edge, net) <= 1e-9:
                continue
            leg = run_vertical_leg(edge, net, building=building, mounting=m)
            if leg.meters <= 0.0:
                continue
            add(
                edge.service,
                FittingType.elbow,
                _dart_round(es.diameter.in_millimeters),
                bom_material_for(edge),
                1,
                rect_of.get(edge.id),
            )

    lines = [
        FittingLine(
            service=k[0],
            type=k[1],
            diameter_mm=k[2],
            count=cnt,
            material=k[3],
            width_mm=k[4],
            height_mm=k[5],
        )
        for k, cnt in acc.items()
    ]
    lines.sort(
        key=lambda f: (
            f.service.index,
            f.type.index,
            f.diameter_mm,
            f.material,
            -1 if f.width_mm is None else f.width_mm,
            -1 if f.height_mm is None else f.height_mm,
        )
    )
    return lines


compute_fittings = build_fittings


@dual_kwargs
def fittings_to_csv(fittings: Sequence[FittingLine]) -> str:
    """Render fittings as CSV (header + one row per line)."""
    rows = ["service,fitting,nominal_size_mm,material,count\n"]
    for f in fittings:
        rows.append(
            f"{f.service.name},{f.type.name},{f.csv_size},{f.material},{f.count}\n"
        )
    return "".join(rows)


# ── Drawn components & scheduled equipment ──────────────────────────────────

K_TAKEOFF_COMPONENTS: frozenset[NodeComponent] = frozenset(
    {
        NodeComponent.gateValve,
        NodeComponent.checkValve,
        NodeComponent.prv,
        NodeComponent.balancingValve,
        NodeComponent.strainer,
        NodeComponent.waterMeter,
        NodeComponent.airVent,
        NodeComponent.expansionTank,
        NodeComponent.roofDrain,
        NodeComponent.floorDrain,
        NodeComponent.cleanout,
        NodeComponent.waterOutlet,
        NodeComponent.sprinklerHead,
        NodeComponent.fireExtinguisher,
        NodeComponent.hydrantBox,
        NodeComponent.hoseReel,
        NodeComponent.fireDeptConnection,
        NodeComponent.pillarHydrant,
        NodeComponent.supplyDiffuser,
        NodeComponent.returnGrille,
        NodeComponent.exhaustGrille,
        NodeComponent.linearDiffuser,
        NodeComponent.volumeDamper,
        NodeComponent.fireDamper,
        NodeComponent.motorizedDamper,
        NodeComponent.vavBox,
    }
)
k_takeoff_components: frozenset[NodeComponent] = K_TAKEOFF_COMPONENTS


def _component_default_service(c: NodeComponent) -> ServiceType:
    if c in (
        NodeComponent.supplyDiffuser,
        NodeComponent.linearDiffuser,
        NodeComponent.vavBox,
        NodeComponent.volumeDamper,
        NodeComponent.fireDamper,
        NodeComponent.motorizedDamper,
    ):
        return ServiceType.duct
    if c == NodeComponent.returnGrille:
        return ServiceType.returnAir
    if c == NodeComponent.exhaustGrille:
        return ServiceType.exhaust
    if c == NodeComponent.sprinklerHead:
        return ServiceType.fireSprinkler
    if c in (
        NodeComponent.hydrantBox,
        NodeComponent.hoseReel,
        NodeComponent.fireDeptConnection,
        NodeComponent.pillarHydrant,
        NodeComponent.fireExtinguisher,
    ):
        return ServiceType.fireHydrant
    if c == NodeComponent.roofDrain:
        return ServiceType.rainwater
    if c in (NodeComponent.floorDrain, NodeComponent.cleanout):
        return ServiceType.drainage
    return ServiceType.coldWater


@dual_dataclass
class ComponentLine:
    """One grouped drawn-component (or scheduled equipment) row."""

    service: ServiceType
    component: NodeComponent
    size_label: str
    count: int
    assumed: bool = False
    equipment: bool = False
    variant: str = ""


@dual_kwargs
def build_component_takeoff(
    net: Network,
    sizing: Mapping[str, EdgeSizing],
    variant_by_node_id: Mapping[str, str] | None = None,
) -> list[ComponentLine]:
    """Round 21 — per-piece takeoff of every drawn component in k_takeoff_components."""
    variants = variant_by_node_id if variant_by_node_id is not None else {}
    acc: dict[tuple[ServiceType, NodeComponent, str, str], int] = {}

    for n in net.nodes:
        c = n.component
        if c is None or c not in k_takeoff_components:
            continue
        incident = sorted(
            net.edges_at(n.id),
            key=lambda e: e.service.index,
        )
        service = (
            _component_default_service(c) if not incident else incident[0].service
        )
        size = ""
        fw = n.face_width_mm
        fh = n.face_height_mm
        if fw is not None and fh is not None and fw > 0.0 and fh > 0.0:
            size = f"{_dart_round(fw)}x{_dart_round(fh)}"
        else:
            best: EdgeSizing | None = None
            for e in incident:
                es = sizing.get(e.id)
                if es is None:
                    continue
                if best is None or es.diameter.in_millimeters > best.diameter.in_millimeters:
                    best = es
            if best is not None:
                if (
                    best.is_rectangular
                    and best.width is not None
                    and best.height is not None
                ):
                    size = (
                        f"{_dart_round(best.width.in_millimeters)}x"
                        f"{_dart_round(best.height.in_millimeters)}"
                    )
                elif service.is_air:
                    size = f"Ø{_dart_round(best.diameter.in_millimeters)}"
                else:
                    size = f"DN{_dart_round(best.diameter.in_millimeters)}"

        key = (service, c, size, variants.get(n.id, ""))
        acc[key] = acc.get(key, 0) + 1

    lines = [
        ComponentLine(
            service=k[0],
            component=k[1],
            size_label=k[2],
            variant=k[3],
            count=cnt,
        )
        for k, cnt in acc.items()
    ]
    lines.sort(
        key=lambda item: (
            item.service.index,
            item.component.index,
            item.size_label,
            item.variant,
        )
    )
    return lines


compute_component_takeoff = build_component_takeoff

K_EQUIPMENT_COMPONENTS: frozenset[NodeComponent] = frozenset(
    {
        NodeComponent.pump,
        NodeComponent.boosterSet,
        NodeComponent.roofTank,
        NodeComponent.groundTank,
        NodeComponent.ahu,
        NodeComponent.fcu,
        NodeComponent.supplyFan,
        NodeComponent.exhaustFan,
        NodeComponent.acCassette,
        NodeComponent.acSplitWall,
        NodeComponent.acDucted,
        NodeComponent.waterHeater,
    }
)
k_equipment_components: frozenset[NodeComponent] = K_EQUIPMENT_COMPONENTS


def _equipment_default_service(c: NodeComponent) -> ServiceType:
    if c in (
        NodeComponent.ahu,
        NodeComponent.fcu,
        NodeComponent.supplyFan,
        NodeComponent.acCassette,
        NodeComponent.acSplitWall,
        NodeComponent.acDucted,
    ):
        return ServiceType.duct
    if c == NodeComponent.exhaustFan:
        return ServiceType.exhaust
    if c == NodeComponent.waterHeater:
        return ServiceType.hotWater
    return ServiceType.coldWater


@dual_kwargs
def build_equipment_takeoff(
    net: Network,
    duty_by_node_id: Mapping[str, str] | None = None,
) -> list[ComponentLine]:
    """Round 30 — per-piece takeoff of every drawn plant item in k_equipment_components."""
    duties = duty_by_node_id if duty_by_node_id is not None else {}
    acc: dict[tuple[ServiceType, NodeComponent, str], int] = {}

    for n in net.nodes:
        c = n.component
        if c is None or c not in k_equipment_components:
            continue
        incident = sorted(
            net.edges_at(n.id),
            key=lambda e: e.service.index,
        )
        service = (
            _equipment_default_service(c) if not incident else incident[0].service
        )
        key = (service, c, duties.get(n.id, ""))
        acc[key] = acc.get(key, 0) + 1

    lines = [
        ComponentLine(
            service=k[0],
            component=k[1],
            size_label=k[2],
            count=cnt,
            equipment=True,
        )
        for k, cnt in acc.items()
    ]
    lines.sort(
        key=lambda item: (
            item.service.index,
            item.component.index,
            item.size_label,
        )
    )
    return lines


compute_equipment_takeoff = build_equipment_takeoff


@dual_kwargs
def total_length_for_service(
    bom: Sequence[BomLine],
    service: ServiceType,
) -> Length:
    """Sum BomLine.total_length for all lines belonging to service."""
    meters = sum(
        (line.total_length.meters for line in bom if line.service == service),
        0.0,
    )
    return Length(meters)


@dual_kwargs
def bom_to_csv(bom: Sequence[BomLine]) -> str:
    """Render bom as CSV (one header row + one row per line)."""
    include_floor = any(line.floor_index is not None for line in bom)
    include_manual = any(line.manual for line in bom)

    header_parts = ["service,kind,tag,"]
    if include_floor:
        header_parts.append("floor,")
    header_parts.append("nominal_size_mm,material,length_m,segments")
    if include_manual:
        header_parts.append(",manual")
    header_parts.append("\n")

    rows = ["".join(header_parts)]
    for line in bom:
        parts = [f"{line.service.name},{line.kind.name},{line.tag},"]
        if include_floor:
            floor_cell = "" if line.floor_index is None else str(line.floor_index + 1)
            parts.append(f"{floor_cell},")
        parts.append(
            f"{line.csv_size},{line.material},"
            f"{_dart_fixed(line.total_length.meters, 2)},{line.segment_count}"
        )
        if include_manual:
            parts.append(",*" if line.manual else ",")
        parts.append("\n")
        rows.append("".join(parts))

    return "".join(rows)


export_camel_aliases(globals())
