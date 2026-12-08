"""Backlog W-1..W-5 & K-2 — storage tank fill rate, mains pressure check, reserve, and auto capacity.

Ported verbatim from packages/mechx_engine/lib/sizing/tank_fill.dart.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence, Set
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from ..hydraulics import head_loss_hazen_williams
from ..network.network import (
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    is_inline_device_component,
)
from ..standards.products import hazen_williams_c_for
from ..standards.sni import (
    K_DEFAULT_MAINS_HEAD_M,
    K_GROUND_STORAGE_DAYS_DEFAULT,
    K_GROUND_TANK_REFILL_HOURS_DEFAULT,
    K_ROOF_STORAGE_FRACTION_DEFAULT,
    K_ROOF_TANK_REFILL_HOURS_DEFAULT,
    K_TANK_INLET_RESIDUAL_HEAD_M,
    K_TANK_SIZE_LADDER_LITRES,
    PipeMaterial,
    SniProfile,
    k_default_mains_head_m,
    k_ground_storage_days_default,
    k_ground_tank_refill_hours_default,
    k_roof_storage_fraction_default,
    k_roof_tank_refill_hours_default,
    k_tank_inlet_residual_head_m,
    k_tank_size_ladder_litres,
    standard_tank_litres,
)
from ..units import Diameter, FlowRate, Head, Length
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases


def _dart_fixed(val: float, decimals: int) -> str:
    """Match Dart double.toStringAsFixed(decimals) (half away from zero)."""
    q = Decimal(10) ** -decimals if decimals > 0 else Decimal(1)
    return str(Decimal(str(val)).quantize(q, rounding=ROUND_HALF_UP))


@dual_kwargs
def is_storage_tank_node(n: NetNode | None) -> bool:
    """True for a ground or roof storage tank node."""
    return n is not None and (
        n.component == NodeComponent.groundTank
        or n.component == NodeComponent.roofTank
    )


@dual_kwargs
def tank_refill_hours_of(n: NetNode) -> float:
    """The refill time (hours) of tank n: its own tankRefillHours, else the type default."""
    own = n.tank_refill_hours
    if own is not None and own > 0.0:
        return own
    return (
        k_roof_tank_refill_hours_default
        if n.component == NodeComponent.roofTank
        else k_ground_tank_refill_hours_default
    )


@dual_kwargs
def tank_fill_flow(n: NetNode | None) -> FlowRate | None:
    """Backlog W-1 — fill flow of storage tank n: capacity / refill time (m³/s)."""
    if not is_storage_tank_node(n):
        return None
    assert n is not None
    litres = n.tank_capacity_litres
    if litres is None or litres <= 0.0:
        return None
    return FlowRate(litres / 1000.0 / (tank_refill_hours_of(n) * 3600.0))


@dual_dataclass
class MeterFeed:
    """Backlog W-2 — one drawn MAINS FEED from a degree-1 water meter to a ground tank."""

    meter_id: str
    tank_id: str
    edge_ids: list[str]

    def __iter__(self):
        yield self.meter_id
        yield self.tank_id
        yield self.edge_ids


def _coerce_meter_feed(feed: Any) -> MeterFeed:
    if isinstance(feed, MeterFeed):
        return feed
    if hasattr(feed, "meter_id") or hasattr(feed, "meterId"):
        mid = getattr(feed, "meter_id", None) or getattr(feed, "meterId")
        tid = getattr(feed, "tank_id", None) or getattr(feed, "tankId")
        eids = getattr(feed, "edge_ids", None)
        if eids is None:
            eids = getattr(feed, "edgeIds")
        return MeterFeed(meter_id=mid, tank_id=tid, edge_ids=list(eids))
    if isinstance(feed, Mapping):
        mid = feed.get("meter_id") if "meter_id" in feed else feed["meterId"]
        tid = feed.get("tank_id") if "tank_id" in feed else feed["tankId"]
        eids = feed.get("edge_ids") if "edge_ids" in feed else feed["edgeIds"]
        return MeterFeed(meter_id=mid, tank_id=tid, edge_ids=list(eids))
    if isinstance(feed, (tuple, list)) and len(feed) == 3:
        return MeterFeed(meter_id=feed[0], tank_id=feed[1], edge_ids=list(feed[2]))
    raise TypeError(f"Unsupported MeterFeed value: {feed!r}")


@dual_kwargs
def meter_feeds_to_ground_tanks(net: Network) -> list[MeterFeed]:
    """Every MeterFeed of net, sorted by meter id (order-independent)."""
    at: dict[str, list[NetEdge]] = {}
    for e in net.edges:
        if e.service != ServiceType.coldWater:
            continue
        at.setdefault(e.from_id, []).append(e)
        at.setdefault(e.to_id, []).append(e)

    out: list[MeterFeed] = []
    meters = sorted(
        n.id
        for n in net.nodes
        if n.component == NodeComponent.waterMeter and len(at.get(n.id, ())) == 1
    )
    for m in meters:
        edges: list[str] = []
        seen: set[str] = {m}
        cur = m
        edge = at[m][0]
        tank: str | None = None
        while True:
            nxt = edge.to_id if edge.from_id == cur else edge.from_id
            if nxt in seen:
                break
            seen.add(nxt)
            edges.append(edge.id)
            nn = net.node_by_id(nxt)
            if nn is None:
                break
            if nn.component == NodeComponent.groundTank:
                tank = nxt
                break
            links = at.get(nxt, ())
            if (
                len(links) != 2
                or nn.role != NodeRole.main
                or (
                    nn.component is not None
                    and not is_inline_device_component(nn.component)
                )
            ):
                break
            cur = nxt
            edge = next(e for e in links if e.id != edge.id)
        if tank is not None:
            out.append(MeterFeed(meter_id=m, tank_id=tank, edge_ids=edges))
    return out


@dual_kwargs
def cold_water_hazen_williams_c(e: NetEdge) -> float:
    """The Hazen–Williams C a cold-water pipe reads: its pipe product's C, else PVC default."""
    if e.pipe_product is not None:
        return hazen_williams_c_for(e.pipe_product)
    return SniProfile().hazen_williams_c(PipeMaterial.pvc)


@dual_dataclass
class MainsPressureCheck:
    """Backlog W-2 — the mains-pressure verdict of one MeterFeed."""

    meter_id: str
    tank_id: str
    available: Head
    flow: FlowRate
    fill_basis: bool
    lift_m: float
    friction_m: float
    inlet_residual_m: float

    @property
    def required(self) -> Head:
        """lift + friction + inlet residual (m)."""
        return Head(self.lift_m + self.friction_m + self.inlet_residual_m)

    @property
    def inlet_head(self) -> Head:
        """Backlog K-2 — head the mains leaves at the tank inlet: available − lift − friction (m)."""
        return Head(self.available.meters - self.lift_m - self.friction_m)

    @property
    def ok(self) -> bool:
        """True when the mains head reaches the requirement."""
        return self.available.meters >= self.required.meters - 1e-9


def _extract_flow_diameter(sz: Any) -> tuple[FlowRate, Diameter] | None:
    if sz is None:
        return None
    if hasattr(sz, "flow") and hasattr(sz, "diameter"):
        return (sz.flow, sz.diameter)
    if isinstance(sz, Mapping) and "flow" in sz and "diameter" in sz:
        return (sz["flow"], sz["diameter"])
    if isinstance(sz, (tuple, list)) and len(sz) == 2:
        return (sz[0], sz[1])
    return None


def _feed_frictions(
    net: Network,
    feed: MeterFeed,
    sized: Mapping[str, Any],
    length_of: Callable[[NetEdge], float],
) -> list[float] | None:
    """Hazen–Williams friction (m) of each pipe of feed at its SIZED flow & bore, meter → tank."""
    out: list[float] = []
    for eid in feed.edge_ids:
        e = net.edge_by_id(eid)
        fd = _extract_flow_diameter(sized.get(eid))
        if e is None or fd is None:
            return None
        flow, diameter = fd
        if diameter.meters <= 0.0:
            return None
        out.append(
            head_loss_hazen_williams(
                flow=flow,
                length=Length(float(length_of(e))),
                diameter=diameter,
                hazen_williams_c=cold_water_hazen_williams_c(e),
            ).meters
        )
    return out


@dual_kwargs
def mains_pressure_check(
    net: Network,
    feed: MeterFeed | Any,
    sized: Mapping[str, Any],
    available: Head,
    length_of: Callable[[NetEdge], float],
    elevation_of: Callable[[NetNode], float],
) -> MainsPressureCheck | None:
    """Backlog W-2 — judge feed against available mains head. Null when any feed pipe is unsized."""
    mf = _coerce_meter_feed(feed)
    meter = net.node_by_id(mf.meter_id)
    tank = net.node_by_id(mf.tank_id)
    if meter is None or tank is None or not mf.edge_ids:
        return None
    frictions = _feed_frictions(net, mf, sized, length_of)
    if frictions is None:
        return None
    friction = sum(frictions, 0.0)
    first_fd = _extract_flow_diameter(sized.get(mf.edge_ids[0]))
    assert first_fd is not None
    flow = first_fd[0]
    fill = tank_fill_flow(tank)
    return MainsPressureCheck(
        meter_id=mf.meter_id,
        tank_id=mf.tank_id,
        available=available,
        flow=flow,
        fill_basis=(
            fill is not None
            and abs(fill.cubic_meters_per_second - flow.cubic_meters_per_second) <= 1e-12
        ),
        lift_m=float(elevation_of(tank)) - float(elevation_of(meter)),
        friction_m=friction,
        inlet_residual_m=k_tank_inlet_residual_head_m,
    )


@dual_dataclass
class MainsFeedHead:
    """Backlog K-2 — one node of a mains feed on MAINS pressure."""

    node_id: str
    flowing: Head
    no_flow: Head

    def __iter__(self):
        yield self.node_id
        yield self.flowing
        yield self.no_flow


@dual_kwargs
def mains_feed_heads(
    net: Network,
    feed: MeterFeed | Any,
    sized: Mapping[str, Any],
    available: Head,
    length_of: Callable[[NetEdge], float],
    elevation_of: Callable[[NetNode], float],
) -> list[MainsFeedHead] | None:
    """Backlog K-2 — MAINS-side heads of feed (meter up to, never including, ground tank)."""
    mf = _coerce_meter_feed(feed)
    meter = net.node_by_id(mf.meter_id)
    if meter is None or net.node_by_id(mf.tank_id) is None:
        return None
    if not mf.edge_ids:
        return None
    frictions = _feed_frictions(net, mf, sized, length_of)
    if frictions is None:
        return None
    z0 = float(elevation_of(meter))
    out: list[MainsFeedHead] = [
        MainsFeedHead(node_id=meter.id, flowing=available, no_flow=available)
    ]
    cur = meter.id
    f = 0.0
    for i, eid in enumerate(mf.edge_ids):
        e = net.edge_by_id(eid)
        assert e is not None
        nxt = e.to_id if e.from_id == cur else e.from_id
        f += frictions[i]
        if nxt == mf.tank_id:
            break
        n = net.node_by_id(nxt)
        if n is None:
            return None
        lift = float(elevation_of(n)) - z0
        out.append(
            MainsFeedHead(
                node_id=nxt,
                flowing=Head(available.meters - lift - f),
                no_flow=Head(available.meters - lift),
            )
        )
        cur = nxt
    return out


@dual_kwargs
def daily_demand_litres(
    population: int | None,
    litres_per_person_day: float,
) -> float | None:
    """Backlog W-4 — daily water demand (L/day) of population persons at litres_per_person_day."""
    if population is None or population <= 0:
        return None
    return float(population) * float(litres_per_person_day)


@dual_dataclass
class ReserveTank:
    """Backlog W-4 — one domestic storage tank's contribution to the water reserve."""

    tank_id: str
    roof: bool
    capacity_litres: float | None = None
    fire_reserve_litres: float = 0.0

    def __iter__(self):
        yield self.tank_id
        yield self.roof
        yield self.capacity_litres
        yield self.fire_reserve_litres


def _coerce_reserve_tank(t: Any) -> ReserveTank:
    if isinstance(t, ReserveTank):
        return t
    if hasattr(t, "tank_id") or hasattr(t, "tankId"):
        tid = getattr(t, "tank_id", None) or getattr(t, "tankId")
        cap = (
            getattr(t, "capacity_litres", None)
            if hasattr(t, "capacity_litres")
            else getattr(t, "capacityLitres", None)
        )
        fire = (
            getattr(t, "fire_reserve_litres", 0.0)
            if hasattr(t, "fire_reserve_litres")
            else getattr(t, "fireReserveLitres", 0.0)
        )
        return ReserveTank(
            tank_id=tid,
            roof=bool(t.roof),
            capacity_litres=cap,
            fire_reserve_litres=float(fire),
        )
    if isinstance(t, Mapping):
        tid = t.get("tank_id") if "tank_id" in t else t["tankId"]
        cap = t.get("capacity_litres") if "capacity_litres" in t else t.get("capacityLitres")
        fire = (
            t.get("fire_reserve_litres", 0.0)
            if "fire_reserve_litres" in t
            else t.get("fireReserveLitres", 0.0)
        )
        return ReserveTank(
            tank_id=tid,
            roof=bool(t["roof"]),
            capacity_litres=cap,
            fire_reserve_litres=float(fire),
        )
    raise TypeError(f"Unsupported ReserveTank value: {t!r}")


@dual_dataclass
class WaterReserve:
    """Backlog W-4 — domestic WATER RESERVE (total potable storage / daily demand, in days)."""

    tanks: Sequence[ReserveTank | Any]
    daily_litres: float | None

    @property
    def counted(self) -> list[ReserveTank]:
        """The tanks counted (a capacity entered)."""
        out: list[ReserveTank] = []
        for raw in self.tanks:
            t = _coerce_reserve_tank(raw)
            if t.capacity_litres is not None:
                out.append(t)
        return out

    @property
    def excluded_tank_ids(self) -> list[str]:
        """The tanks excluded for having no capacity."""
        out: list[str] = []
        for raw in self.tanks:
            t = _coerce_reserve_tank(raw)
            if t.capacity_litres is None:
                out.append(t.tank_id)
        return out

    @staticmethod
    def domestic_litres(t: ReserveTank | Any) -> float:
        """Potable volume a counted tank holds (capacity − fire reserve, never below 0)."""
        rt = _coerce_reserve_tank(t)
        assert rt.capacity_litres is not None
        return max(0.0, float(rt.capacity_litres - rt.fire_reserve_litres))

    @property
    def stored_litres(self) -> float | None:
        """Σ domestic storage (litres); None when no tank has a capacity."""
        c = self.counted
        if not c:
            return None
        return sum((WaterReserve.domestic_litres(t) for t in c), 0.0)

    @property
    def days(self) -> float | None:
        """Reserve in days = stored / daily demand; None when either is unknown."""
        s = self.stored_litres
        d = self.daily_litres
        if s is None or d is None or d <= 0.0 or s <= 0.0:
            return None
        return s / d


@dual_kwargs
def format_reserve_days(days: float) -> str:
    """"X.X days (Y h)" for a sub-day reserve, "X.X days" otherwise."""
    if days >= 1.0:
        return f"{_dart_fixed(days, 1)} days"
    h = days * 24.0
    h_str = _dart_fixed(h, 1) if h < 10.0 else _dart_fixed(h, 0)
    return f"{_dart_fixed(days, 1)} days ({h_str} h)"


@dual_dataclass
class AutoTankCapacity:
    """Backlog W-5 — one auto-sized tank capacity and its arithmetic."""

    tank_id: str
    roof_target: bool
    share: float
    target: float
    raw_litres: float
    litres: float


@dual_kwargs
def auto_tank_capacities(
    net: Network,
    edge_units: Mapping[str, float],
    flow_from_of: Callable[[str], str | None],
    daily_litres: float | None,
    ground_days: float = K_GROUND_STORAGE_DAYS_DEFAULT,
    roof_fraction: float = K_ROOF_STORAGE_FRACTION_DEFAULT,
    exclude_edge_ids: Set[str] | frozenset[str] = frozenset(),
) -> dict[str, AutoTankCapacity]:
    """Backlog W-5 — auto capacity of every domestic storage tank with no entered capacity."""
    if daily_litres is None or daily_litres <= 0.0:
        return {}

    cold: dict[str, list[NetEdge]] = {}
    fire: set[str] = set()
    for e in net.edges:
        if (
            e.service == ServiceType.fireHydrant
            or e.service == ServiceType.fireSprinkler
        ):
            fire.add(e.from_id)
            fire.add(e.to_id)
        if e.service != ServiceType.coldWater:
            continue
        cold.setdefault(e.from_id, []).append(e)
        cold.setdefault(e.to_id, []).append(e)

    tanks = sorted(
        (
            n
            for n in net.nodes
            if is_storage_tank_node(n) and n.id in cold and n.id not in fire
        ),
        key=lambda x: x.id,
    )
    if not any((t.tank_capacity_litres or 0.0) <= 0.0 for t in tanks):
        return {}

    # Connected component of each tank on the cold-water subgraph.
    comp_of: dict[str, int] = {}
    next_id = 0
    for t in tanks:
        if t.id in comp_of:
            continue
        cid = next_id
        next_id += 1
        stack = [t.id]
        seen: set[str] = {t.id}
        while stack:
            nid = stack.pop()
            nn = net.node_by_id(nid)
            if nn is not None and is_storage_tank_node(nn):
                comp_of[nid] = cid
            for e in cold.get(nid, ()):
                o = e.to_id if e.from_id == nid else e.from_id
                if o not in seen:
                    seen.add(o)
                    stack.append(o)

    has_ground: set[int] = {
        comp_of[t.id]
        for t in tanks
        if t.component == NodeComponent.groundTank
    }

    def roof_role(t: NetNode) -> bool:
        return t.component == NodeComponent.roofTank and comp_of[t.id] in has_ground

    def units_of(t: NetNode) -> float:
        return sum(
            (
                float(edge_units.get(e.id, 0.0))
                for e in cold[t.id]
                if flow_from_of(e.id) == t.id and e.id not in exclude_edge_ids
            ),
            0.0,
        )

    roof_sum = sum((units_of(t) for t in tanks if roof_role(t)), 0.0)
    ground_sum = sum((units_of(t) for t in tanks if not roof_role(t)), 0.0)

    out: dict[str, AutoTankCapacity] = {}
    for t in tanks:
        if (t.tank_capacity_litres or 0.0) > 0.0:
            continue
        roof = roof_role(t)
        total_sum = roof_sum if roof else ground_sum
        if total_sum <= 0.0:
            continue
        share = units_of(t) / total_sum
        if share <= 0.0:
            continue
        target = roof_fraction if roof else ground_days
        raw = share * daily_litres * target
        out[t.id] = AutoTankCapacity(
            tank_id=t.id,
            roof_target=roof,
            share=share,
            target=target,
            raw_litres=raw,
            litres=standard_tank_litres(raw),
        )
    return out


export_camel_aliases(globals())
