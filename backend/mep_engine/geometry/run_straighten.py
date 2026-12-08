"""Pure-Python 2D run straightening planner, applier, and flip-elbow command.

Ported verbatim from packages/mechx_engine/lib/geometry/run_straighten.dart and
the straightenRuns / flipElbow store commands in lib/store/network_store.dart.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cmp_to_key
import math

from ..network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    Network,
    ServiceType,
    node_carries_content,
)
from ..network.run_chain import (
    bend_node_between,
    bend_turns,
    compare_runs_geometrically,
    is_bend_node,
)
from ..sizing._types import DartStrEnum, dual_kwargs
from .building import BuildingLevels, MountingHeights
from .calibration import ScaleCalibration

# ── Constants & tolerances ──────────────────────────────────────────────────

k_straighten_min_leg_m: float = 0.10
K_STRAIGHTEN_MIN_LEG_M: float = k_straighten_min_leg_m
kStraightenMinLegM: float = k_straighten_min_leg_m

k_straighten_min_leg_px: float = 4.0
K_STRAIGHTEN_MIN_LEG_PX: float = k_straighten_min_leg_px
kStraightenMinLegPx: float = k_straighten_min_leg_px

_K_SQUARE_REL: float = 1e-9
_K_EPS: float = 1e-6
_K_COS45: float = 0.7071067811865476


def _sign(x: float) -> float:
    if x > 0.0:
        return 1.0
    if x < 0.0:
        return -1.0
    return 0.0


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


# ── Enums & data models ─────────────────────────────────────────────────────


class RunSquareness(DartStrEnum):
    """How a run lies on plan."""

    axis = "axis"
    diagonal45 = "diagonal45"
    offSquare = "offSquare"
    degenerate = "degenerate"


class StraightenRoute(DartStrEnum):
    """One-bend route of a straightened run, from its geometrically first end."""

    horizontalFirst = "horizontalFirst"
    verticalFirst = "verticalFirst"
    diagonalFirst = "diagonalFirst"
    axisFirst = "axisFirst"


class StraightenSkip(DartStrEnum):
    """Why an off-square run in the scope is left as drawn."""

    locked = "locked"
    tooShallow = "tooShallow"
    noClearRoute = "noClearRoute"
    duplicate = "duplicate"


@dataclass(frozen=True)
class StraightenedRun:
    """One planned bend: run [edge_id] turns at ([bend_x], [bend_y])."""

    edge_id: str
    bend_x: float
    bend_y: float
    kind: StraightenRoute
    is_45: bool
    added_pixels: float

    @property
    def edgeId(self) -> str:
        return self.edge_id

    @property
    def bendX(self) -> float:
        return self.bend_x

    @property
    def bendY(self) -> float:
        return self.bend_y

    @property
    def is45(self) -> bool:
        return self.is_45

    @property
    def addedPixels(self) -> float:
        return self.added_pixels


@dataclass(frozen=True)
class StraightenPlan:
    """The result of [plan_straighten_runs]."""

    runs: list[StraightenedRun] = field(default_factory=list)
    skipped: dict[str, StraightenSkip] = field(default_factory=dict)
    added_pixels_by_sheet: dict[str, float] = field(default_factory=dict)
    knee_45_count: int = 0

    @property
    def is_empty(self) -> bool:
        return len(self.runs) == 0

    @property
    def isEmpty(self) -> bool:
        return self.is_empty

    @property
    def addedPixelsBySheet(self) -> dict[str, float]:
        return self.added_pixels_by_sheet

    @property
    def knee45Count(self) -> int:
        return self.knee_45_count


# ── Squareness & minimum leg ────────────────────────────────────────────────


@dual_kwargs
def straighten_min_leg_px(calibration: ScaleCalibration | None) -> float:
    """Minimum leg of a sheet in pixels: 0.10 m through calibration, else 4 px."""
    if calibration is None or not (calibration.meters_per_pixel > 0.0):
        return k_straighten_min_leg_px
    return k_straighten_min_leg_m / calibration.meters_per_pixel


straightenMinLegPx = straighten_min_leg_px


@dual_kwargs
def run_squareness(e: NetEdge, net: Network) -> RunSquareness:
    """Classify [e] in [net] as axis, diagonal45, offSquare, or degenerate."""
    if e.kind != EdgeKind.run:
        return RunSquareness.degenerate
    a = net.node_by_id(e.from_id)
    b = net.node_by_id(e.to_id)
    if a is None or b is None:
        return RunSquareness.degenerate
    if a.sheet_id != b.sheet_id or a.floor_index != b.floor_index:
        return RunSquareness.degenerate
    dx = abs(b.x - a.x)
    dy = abs(b.y - a.y)
    length = math.hypot(dx, dy)
    if not (length > 0.0):
        return RunSquareness.degenerate
    tol = _K_SQUARE_REL * length
    if dx <= tol or dy <= tol:
        return RunSquareness.axis
    if abs(dx - dy) <= tol:
        return RunSquareness.diagonal45
    return RunSquareness.offSquare


runSquareness = run_squareness


def _shorter_offset(e: NetEdge, net: Network) -> float:
    a = net.node_by_id(e.from_id)
    b = net.node_by_id(e.to_id)
    if a is None or b is None:
        return 0.0
    return min(abs(b.x - a.x), abs(b.y - a.y))


@dual_kwargs
def off_square_run_ids(
    net: Network,
    *,
    within: Iterable[str] | None = None,
    min_leg_px_of: Callable[[str], float] | None = None,
    minLegPxOf: Callable[[str], float] | None = None,
) -> list[str]:
    """Ids of off-square runs of [net] in network edge order."""
    within_set = set(within) if within is not None else None
    min_fn = minLegPxOf if minLegPxOf is not None else min_leg_px_of
    out: list[str] = []
    for e in net.edges:
        if within_set is not None and e.id not in within_set:
            continue
        if run_squareness(e, net) != RunSquareness.offSquare:
            continue
        if min_fn is not None:
            from_node = net.node_by_id(e.from_id)
            assert from_node is not None
            if _shorter_offset(e, net) < min_fn(from_node.sheet_id):
                continue
        out.append(e.id)
    return out


offSquareRunIds = off_square_run_ids


# ── Geometric primitives for the planner ────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Seg:
    ax: float
    ay: float
    bx: float
    by: float
    service: ServiceType
    a_id: str | None = None
    b_id: str | None = None

    @property
    def dx(self) -> float:
        return self.bx - self.ax

    @property
    def dy(self) -> float:
        return self.by - self.ay

    @property
    def length(self) -> float:
        return math.hypot(self.dx, self.dy)


@dataclass(frozen=True, slots=True)
class _Candidate:
    kind: StraightenRoute
    kx: float
    ky: float
    is_45: bool
    leg_p: _Seg
    leg_q: _Seg


@dataclass(frozen=True, slots=True)
class _Point:
    x: float
    y: float
    id: str | None


def _coincident(a: _Point, b: _Point) -> bool:
    return abs(a.x - b.x) <= _K_EPS and abs(a.y - b.y) <= _K_EPS


def _dist_point_seg(px: float, py: float, s: _Seg) -> float:
    dx, dy = s.dx, s.dy
    l2 = dx * dx + dy * dy
    if l2 == 0.0:
        return math.hypot(px - s.ax, py - s.ay)
    t = _clamp(((px - s.ax) * dx + (py - s.ay) * dy) / l2, 0.0, 1.0)
    cx = s.ax + t * dx
    cy = s.ay + t * dy
    return math.hypot(px - cx, py - cy)


def _collinear_overlap(s: _Seg, t: _Seg) -> bool:
    ls, lt = s.length, t.length
    if ls <= _K_EPS or lt <= _K_EPS:
        return False
    cross = s.dx * t.dy - s.dy * t.dx
    if abs(cross) > 1e-9 * ls * lt:
        return False
    d0 = abs((t.ax - s.ax) * s.dy - (t.ay - s.ay) * s.dx) / ls
    d1 = abs((t.bx - s.ax) * s.dy - (t.by - s.ay) * s.dx) / ls
    if d0 > _K_EPS or d1 > _K_EPS:
        return False
    p0 = ((t.ax - s.ax) * s.dx + (t.ay - s.ay) * s.dy) / ls
    p1 = ((t.bx - s.ax) * s.dx + (t.by - s.ay) * s.dy) / ls
    lo = max(0.0, min(p0, p1))
    hi = min(ls, max(p0, p1))
    return hi - lo > _K_EPS


def _crosses_interior(s: _Seg, t: _Seg, *, knee_at_a: bool) -> bool:
    ls, lt = s.length, t.length
    if ls <= _K_EPS or lt <= _K_EPS:
        return False
    denom = s.dx * t.dy - s.dy * t.dx
    if abs(denom) <= 1e-9 * ls * lt:
        return False
    wx = t.ax - s.ax
    wy = t.ay - s.ay
    ps = (wx * t.dy - wy * t.dx) / denom
    pt = (wx * s.dy - wy * s.dx) / denom
    et = _K_EPS / lt
    es = _K_EPS / ls
    if pt <= et or pt >= 1.0 - et:
        return False
    lo = -es if knee_at_a else es
    hi = 1.0 - es if knee_at_a else 1.0 + es
    return lo <= ps <= hi


def _cos_angle(ux: float, uy: float, vx: float, vy: float) -> float:
    lu = math.hypot(ux, uy)
    lv = math.hypot(vx, vy)
    if lu == 0.0 or lv == 0.0:
        return 0.0
    return (ux * vx + uy * vy) / (lu * lv)


class _SheetState:
    def __init__(self, net: Network) -> None:
        self.net = net
        self.fixed: list[_Seg] = []
        self.points: list[_Point] = []
        self.at_node: dict[str, list[_Seg]] = {}

    def add_seg(self, s: _Seg) -> None:
        self.fixed.append(s)
        if s.a_id is not None:
            self.at_node.setdefault(s.a_id, []).append(s)
        if s.b_id is not None:
            self.at_node.setdefault(s.b_id, []).append(s)

    @staticmethod
    def _dir_from(s: _Seg, node_id: str) -> tuple[float, float]:
        return (s.dx, s.dy) if s.a_id == node_id else (-s.dx, -s.dy)

    def end_clear(self, node_id: str, svc: ServiceType, ux: float, uy: float) -> bool:
        for s in self.at_node.get(node_id, ()):
            if s.service != svc:
                continue
            vx, vy = self._dir_from(s, node_id)
            if _cos_angle(ux, uy, vx, vy) > _K_COS45 + 1e-9:
                return False
        return True

    def tee_look(self, node_id: str, svc: ServiceType, ux: float, uy: float) -> bool:
        for s in self.at_node.get(node_id, ()):
            if s.service != svc:
                continue
            vx, vy = self._dir_from(s, node_id)
            c = abs(_cos_angle(ux, uy, vx, vy))
            if c > 1e-9 and (1.0 - c) > 1e-9:
                return False
        return True


def _candidates(
    p: _Point,
    q: _Point,
    svc: ServiceType,
    *,
    allow_45: bool,
    min_leg_px: float,
) -> list[_Candidate]:
    dx = q.x - p.x
    dy = q.y - p.y
    ax = abs(dx)
    ay = abs(dy)
    sx = _sign(dx)
    sy = _sign(dy)

    def mk(kind: StraightenRoute, kx: float, ky: float, is_45: bool) -> _Candidate:
        return _Candidate(
            kind=kind,
            kx=kx,
            ky=ky,
            is_45=is_45,
            leg_p=_Seg(p.x, p.y, kx, ky, svc, a_id=p.id),
            leg_q=_Seg(kx, ky, q.x, q.y, svc, b_id=q.id),
        )

    out = [
        mk(StraightenRoute.horizontalFirst, q.x, p.y, False),
        mk(StraightenRoute.verticalFirst, p.x, q.y, False),
    ]
    if allow_45 and abs(ax - ay) >= min_leg_px:
        m = min(ax, ay)
        if ax > ay:
            out.append(mk(StraightenRoute.diagonalFirst, p.x + sx * m, q.y, True))
            out.append(mk(StraightenRoute.axisFirst, q.x - sx * m, p.y, True))
        else:
            out.append(mk(StraightenRoute.diagonalFirst, q.x, p.y + sy * m, True))
            out.append(mk(StraightenRoute.axisFirst, p.x, q.y - sy * m, True))
    return out


# ── Planner ─────────────────────────────────────────────────────────────────


@dual_kwargs
def plan_straighten_runs(
    net: Network,
    *,
    edge_ids: Iterable[str] | None = None,
    edgeIds: Iterable[str] | None = None,
    allow_45: bool = True,
    allow45: bool | None = None,
    locked_services: Iterable[ServiceType | str] = (),
    lockedServices: Iterable[ServiceType | str] | None = None,
    min_leg_px_of: Callable[[str], float] | None = None,
    minLegPxOf: Callable[[str], float] | None = None,
) -> StraightenPlan:
    """Plan the one-bend re-route of every off-square run in [edge_ids]."""
    raw_ids = edgeIds if edgeIds is not None else edge_ids
    target_ids: set[str] = (
        {e.id for e in net.edges} if raw_ids is None else set(raw_ids)
    )
    use_45 = allow45 if allow45 is not None else allow_45
    raw_locked = lockedServices if lockedServices is not None else locked_services
    locked: set[ServiceType] = {
        s if isinstance(s, ServiceType) else ServiceType(s) for s in raw_locked
    }
    min_fn = minLegPxOf if minLegPxOf is not None else min_leg_px_of

    skipped: dict[str, StraightenSkip] = {}
    to_plan: dict[tuple[str, int], list[NetEdge]] = {}
    planning: set[str] = set()

    for e in net.edges:
        if e.id not in target_ids:
            continue
        if run_squareness(e, net) != RunSquareness.offSquare:
            continue
        if e.service in locked:
            skipped[e.id] = StraightenSkip.locked
            continue
        from_node = net.node_by_id(e.from_id)
        assert from_node is not None
        sheet = from_node.sheet_id
        min_leg = min_fn(sheet) if min_fn is not None else k_straighten_min_leg_px
        if _shorter_offset(e, net) < min_leg:
            skipped[e.id] = StraightenSkip.tooShallow
            continue
        to_plan.setdefault((sheet, from_node.floor_index), []).append(e)

    # Duplicates: equal geometric key among a (sheet, floor) group's candidates.
    for key in list(to_plan.keys()):
        lst = to_plan[key]
        lst.sort(key=cmp_to_key(lambda a, b: compare_runs_geometrically(a, b, net)))
        dup: set[str] = set()
        for i in range(1, len(lst)):
            if compare_runs_geometrically(lst[i - 1], lst[i], net) == 0:
                dup.add(lst[i - 1].id)
                dup.add(lst[i].id)
        for eid in dup:
            skipped[eid] = StraightenSkip.duplicate
        lst = [e for e in lst if e.id not in dup]
        if lst:
            to_plan[key] = lst
            planning.update(e.id for e in lst)
        else:
            del to_plan[key]

    if not to_plan:
        return StraightenPlan(skipped=skipped)

    # Same-service degree of every node (risers included).
    degree: dict[str, dict[ServiceType, int]] = {}
    for e in net.edges:
        for nid in (e.from_id, e.to_id):
            m = degree.setdefault(nid, {})
            m[e.service] = m.get(e.service, 0) + 1

    runs: list[StraightenedRun] = []
    added: dict[str, float] = {}
    knees = 0

    for sheet_id, floor in sorted(to_plan.keys()):
        state = _SheetState(net)
        for n in net.nodes:
            if n.sheet_id == sheet_id and n.floor_index == floor:
                state.points.append(_Point(n.x, n.y, n.id))
        for e in net.edges:
            if e.kind != EdgeKind.run or e.id in planning:
                continue
            a = net.node_by_id(e.from_id)
            b = net.node_by_id(e.to_id)
            if a is None or b is None:
                continue
            if a.sheet_id != sheet_id or b.sheet_id != sheet_id:
                continue
            if a.floor_index != floor or b.floor_index != floor:
                continue
            state.add_seg(
                _Seg(a.x, a.y, b.x, b.y, e.service, a_id=a.id, b_id=b.id)
            )
        min_leg = min_fn(sheet_id) if min_fn is not None else k_straighten_min_leg_px

        def ends_of(edge: NetEdge) -> tuple[_Point, _Point]:
            na = net.node_by_id(edge.from_id)
            nb = net.node_by_id(edge.to_id)
            assert na is not None and nb is not None
            swap = na.x > nb.x or (na.x == nb.x and na.y > nb.y)
            p_node = nb if swap else na
            q_node = na if swap else nb
            return (
                _Point(p_node.x, p_node.y, p_node.id),
                _Point(q_node.x, q_node.y, q_node.id),
            )

        def feasible(
            c: _Candidate, p: _Point, q: _Point, svc: ServiceType
        ) -> bool:
            assert p.id is not None and q.id is not None
            if not state.end_clear(p.id, svc, c.leg_p.dx, c.leg_p.dy):
                return False
            if not state.end_clear(q.id, svc, -c.leg_q.dx, -c.leg_q.dy):
                return False
            for pt in state.points:
                if pt.id is not None and (pt.id == p.id or pt.id == q.id):
                    continue
                if _coincident(pt, p) or _coincident(pt, q):
                    continue
                if _dist_point_seg(pt.x, pt.y, c.leg_p) <= _K_EPS:
                    return False
                if _dist_point_seg(pt.x, pt.y, c.leg_q) <= _K_EPS:
                    return False
            for s in state.fixed:
                if s.service != svc:
                    continue
                if _collinear_overlap(c.leg_p, s) or _collinear_overlap(c.leg_q, s):
                    return False
                if _crosses_interior(
                    c.leg_p, s, knee_at_a=False
                ) or _crosses_interior(c.leg_q, s, knee_at_a=True):
                    return False
            return True

        def score(
            c: _Candidate, p: _Point, q: _Point, svc: ServiceType
        ) -> tuple[float, float, float, float, float, float]:
            assert p.id is not None and q.id is not None
            overlaps = 0
            crossings = 0
            for s in state.fixed:
                if s.service == svc:
                    continue
                if _collinear_overlap(c.leg_p, s):
                    overlaps += 1
                if _collinear_overlap(c.leg_q, s):
                    overlaps += 1
                if _crosses_interior(c.leg_p, s, knee_at_a=False):
                    crossings += 1
                if _crosses_interior(c.leg_q, s, knee_at_a=True):
                    crossings += 1
            dp = degree.get(p.id, {}).get(svc, 0)
            dq = degree.get(q.id, {}).get(svc, 0)
            at_p = dp >= dq
            tee = (
                state.tee_look(p.id, svc, c.leg_p.dx, c.leg_p.dy)
                if at_p
                else state.tee_look(q.id, svc, -c.leg_q.dx, -c.leg_q.dy)
            )
            leg_len = c.leg_p.length if at_p else c.leg_q.length
            return (
                1.0 if c.is_45 else 0.0,
                float(overlaps),
                float(crossings),
                0.0 if tee else 1.0,
                -leg_len,
                float(c.kind.index),
            )

        remaining = list(to_plan[(sheet_id, floor)])
        while remaining:
            pick: NetEdge | None = None
            pick_ok: list[_Candidate] = []
            for e in remaining:
                p, q = ends_of(e)
                ok = [
                    c
                    for c in _candidates(
                        p,
                        q,
                        e.service,
                        allow_45=use_45,
                        min_leg_px=min_leg,
                    )
                    if feasible(c, p, q, e.service)
                ]
                if pick is None or len(ok) < len(pick_ok):
                    pick = e
                    pick_ok = ok
                    if not ok:
                        break
            assert pick is not None
            remaining.remove(pick)
            p, q = ends_of(pick)
            if not pick_ok:
                skipped[pick.id] = StraightenSkip.noClearRoute
                state.add_seg(
                    _Seg(p.x, p.y, q.x, q.y, pick.service, a_id=p.id, b_id=q.id)
                )
                continue
            best = min(pick_ok, key=lambda cand: score(cand, p, q, pick.service))
            state.add_seg(best.leg_p)
            state.add_seg(best.leg_q)
            state.points.append(_Point(best.kx, best.ky, None))
            straight = math.hypot(q.x - p.x, q.y - p.y)
            extra = best.leg_p.length + best.leg_q.length - straight
            runs.append(
                StraightenedRun(
                    edge_id=pick.id,
                    bend_x=best.kx,
                    bend_y=best.ky,
                    kind=best.kind,
                    is_45=best.is_45,
                    added_pixels=extra,
                )
            )
            added[sheet_id] = added.get(sheet_id, 0.0) + extra
            if best.is_45:
                knees += 1

    return StraightenPlan(
        runs=runs,
        skipped=skipped,
        added_pixels_by_sheet=added,
        knee_45_count=knees,
    )


planStraightenRuns = plan_straighten_runs


# ── Clearance check (used by flip_elbow) ────────────────────────────────────


@dual_kwargs
def straighten_route_is_clear(
    net: Network,
    *,
    from_id: str | None = None,
    fromId: str | None = None,
    to_id: str | None = None,
    toId: str | None = None,
    service: ServiceType,
    bend_x: float | None = None,
    bendX: float | None = None,
    bend_y: float | None = None,
    bendY: float | None = None,
    ignore_node_ids: Iterable[str] = (),
    ignoreNodeIds: Iterable[str] | None = None,
    ignore_edge_ids: Iterable[str] = (),
    ignoreEdgeIds: Iterable[str] | None = None,
) -> bool:
    """True when a one-bend route turning at ([bend_x], [bend_y]) satisfies hard constraints."""
    fid = fromId if fromId is not None else from_id
    tid = toId if toId is not None else to_id
    bx = bendX if bendX is not None else bend_x
    by = bendY if bendY is not None else bend_y
    if fid is None or tid is None or bx is None or by is None:
        raise TypeError("straighten_route_is_clear requires from_id, to_id, bend_x, bend_y")
    ign_nodes = set(ignoreNodeIds if ignoreNodeIds is not None else ignore_node_ids)
    ign_edges = set(ignoreEdgeIds if ignoreEdgeIds is not None else ignore_edge_ids)

    a = net.node_by_id(fid)
    b = net.node_by_id(tid)
    if a is None or b is None:
        return False

    state = _SheetState(net)
    for n in net.nodes:
        if n.sheet_id != a.sheet_id or n.id in ign_nodes:
            continue
        if n.floor_index != a.floor_index:
            continue
        if n.id == fid or n.id == tid:
            continue
        state.points.append(_Point(n.x, n.y, n.id))

    for e in net.edges:
        if e.kind != EdgeKind.run or e.id in ign_edges:
            continue
        p = net.node_by_id(e.from_id)
        q = net.node_by_id(e.to_id)
        if p is None or q is None:
            continue
        if p.sheet_id != a.sheet_id or q.sheet_id != a.sheet_id:
            continue
        if p.floor_index != a.floor_index or q.floor_index != a.floor_index:
            continue
        state.add_seg(_Seg(p.x, p.y, q.x, q.y, e.service, a_id=p.id, b_id=q.id))

    leg_p = _Seg(a.x, a.y, bx, by, service, a_id=a.id)
    leg_q = _Seg(bx, by, b.x, b.y, service, b_id=b.id)
    if leg_p.length <= _K_EPS or leg_q.length <= _K_EPS:
        return False
    if not state.end_clear(a.id, service, leg_p.dx, leg_p.dy):
        return False
    if not state.end_clear(b.id, service, -leg_q.dx, -leg_q.dy):
        return False

    pa = _Point(a.x, a.y, a.id)
    pb = _Point(b.x, b.y, b.id)
    for pt in state.points:
        if _coincident(pt, pa) or _coincident(pt, pb):
            continue
        if _dist_point_seg(pt.x, pt.y, leg_p) <= _K_EPS:
            return False
        if _dist_point_seg(pt.x, pt.y, leg_q) <= _K_EPS:
            return False

    for s in state.fixed:
        if s.service != service:
            continue
        if _collinear_overlap(leg_p, s) or _collinear_overlap(leg_q, s):
            return False
        if _crosses_interior(leg_p, s, knee_at_a=False) or _crosses_interior(
            leg_q, s, knee_at_a=True
        ):
            return False

    return True


straightenRouteIsClear = straighten_route_is_clear


# ── Apply & Flip Elbow ──────────────────────────────────────────────────────


class _IdMinter:
    def __init__(self, used_nodes: set[str], used_edges: set[str]) -> None:
        self._nodes = set(used_nodes)
        self._edges = set(used_edges)
        self._n_seq = len(used_nodes) + 1
        self._e_seq = len(used_edges) + 1

    def next_node(self) -> str:
        while f"n_{self._n_seq}" in self._nodes:
            self._n_seq += 1
        nid = f"n_{self._n_seq}"
        self._nodes.add(nid)
        return nid

    def next_edge(self) -> str:
        while f"e_{self._e_seq}" in self._edges:
            self._e_seq += 1
        eid = f"e_{self._e_seq}"
        self._edges.add(eid)
        return eid


def _clone_edge(e: NetEdge, new_id: str, from_id: str, to_id: str) -> NetEdge:
    return NetEdge(
        id=new_id,
        from_id=from_id,
        to_id=to_id,
        service=e.service,
        kind=e.kind,
        pipe_product=e.pipe_product,
        duct_product=e.duct_product,
        size_override=e.size_override,
    )


@dual_kwargs
def apply_straighten_plan(
    net: Network,
    plan: StraightenPlan,
    *,
    building: BuildingLevels | None = None,
    mounting: MountingHeights | None = None,
    id_gen: Callable[[str], str] | None = None,
) -> Network:
    """Apply [plan] to [net], minting one bend node per planned run."""
    if plan.is_empty:
        return net

    bld = building if building is not None else BuildingLevels([])
    by_edge = {r.edge_id: r for r in plan.runs}
    minter = _IdMinter(
        {n.id for n in net.nodes},
        {e.id for e in net.edges},
    )

    def mint_id(prefix: str) -> str:
        if id_gen is not None:
            return id_gen(prefix)
        return minter.next_node() if prefix == "n" else minter.next_edge()

    nodes = list(net.nodes)
    edges: list[NetEdge] = []
    for e in net.edges:
        r = by_edge.get(e.id)
        a = net.node_by_id(e.from_id)
        b = net.node_by_id(e.to_id)
        if r is None or a is None or b is None:
            edges.append(e)
            continue
        k = bend_node_between(
            id=mint_id("n"),
            a=a,
            b=b,
            x=r.bend_x,
            y=r.bend_y,
            service=e.service,
            building=bld,
            mounting=mounting,
        )
        nodes.append(k)
        if node_carries_content(b) and not node_carries_content(a):
            edges.append(_clone_edge(e, mint_id("e"), a.id, k.id))
            edges.append(e.copy_with(from_id=k.id))
        else:
            edges.append(e.copy_with(to_id=k.id))
            edges.append(_clone_edge(e, mint_id("e"), k.id, b.id))

    return Network(nodes=nodes, edges=edges)


applyStraightenPlan = apply_straighten_plan


@dual_kwargs
def flip_elbow(
    net: Network,
    bend_node_id: str,
    *,
    building: BuildingLevels | None = None,
    mounting: MountingHeights | None = None,
) -> Network | None:
    """Move turning bend [bend_node_id] to A + B - K if clear, else None."""
    k = net.node_by_id(bend_node_id)
    if (
        k is None
        or not is_bend_node(net, bend_node_id)
        or not bend_turns(net, bend_node_id)
    ):
        return None
    legs = list(net.edges_at(bend_node_id))
    if len(legs) != 2:
        return None
    a = net.node_by_id(
        legs[0].to_id if legs[0].from_id == bend_node_id else legs[0].from_id
    )
    b = net.node_by_id(
        legs[1].to_id if legs[1].from_id == bend_node_id else legs[1].from_id
    )
    if a is None or b is None:
        return None
    nx = a.x + b.x - k.x
    ny = a.y + b.y - k.y
    service = legs[0].service
    if not straighten_route_is_clear(
        net,
        from_id=a.id,
        to_id=b.id,
        service=service,
        bend_x=nx,
        bend_y=ny,
        ignore_node_ids={bend_node_id},
        ignore_edge_ids={legs[0].id, legs[1].id},
    ):
        return None
    bld = building if building is not None else BuildingLevels([])
    moved = bend_node_between(
        id=bend_node_id,
        a=a,
        b=b,
        x=nx,
        y=ny,
        service=service,
        building=bld,
        mounting=mounting,
    )
    return Network(
        nodes=[moved if n.id == bend_node_id else n for n in net.nodes],
        edges=list(net.edges),
    )


flipElbow = flip_elbow
