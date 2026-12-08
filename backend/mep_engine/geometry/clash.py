"""3D Spatial Clash & Clearance Engine (MEP-vs-MEP & MEP-vs-Structure).

Performs exact 3D segment-to-segment capsule, segment-to-OBB, and 15-axis SAT
OBB-to-OBB intersection & clearance checks across solved MEP runs and cached
architectural/structural IFC obstacles (``IfcBeam``, ``IfcColumn``, ``IfcSlab``,
``IfcWall``, ``IfcFooting``).
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..document.schema import ProjectDocument
from ..network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    ServiceType,
    node_elevation,
    riser_end_elevation,
    run_connection_elevation,
)

# Standard pipe outer diameters (mm) matching mep_ifc.arch_import.outer_diameter_mm
_PIPE_OD_MM: dict[int, float] = {
    15: 21.3,
    20: 26.7,
    25: 33.4,
    32: 42.2,
    40: 48.3,
    50: 60.3,
    65: 73.0,
    80: 88.9,
    100: 114.3,
    125: 141.3,
    150: 168.3,
    200: 219.1,
    250: 273.0,
    300: 323.9,
    350: 355.6,
    400: 406.4,
}


def _outer_diameter_mm(nominal_mm: float, service: ServiceType | str | None = None) -> float:
    dn = float(nominal_mm)
    if dn <= 0.0:
        return 25.0
    svc = service.value if isinstance(service, ServiceType) else str(service or "")
    if svc in ("duct", "returnAir", "exhaust"):
        return dn
    dn_int = int(round(dn))
    if dn_int in _PIPE_OD_MM:
        return _PIPE_OD_MM[dn_int]
    return round(dn * 1.12 + 4.0, 2)


@dataclass(frozen=True)
class ClashItem:
    """Single 3D spatial clash or clearance violation."""

    id: str
    kind: str  # "clash-mep-mep" | "clash-mep-structure"
    severity: str  # "critical" | "warning"
    x_m: float
    y_m: float
    z_m: float
    overlap_mm: float
    clearance_mm: float
    element_ids: tuple[str, ...]
    node_ids: tuple[str, ...]
    edge_ids: tuple[str, ...]
    floor_index: int
    sheet_id: str
    title: str
    message: str
    obstacle_id: str | None = None
    obstacle_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "type": self.kind,
            "severity": self.severity,
            "x_m": round(self.x_m, 4),
            "y_m": round(self.y_m, 4),
            "z_m": round(self.z_m, 4),
            "point_m": [round(self.x_m, 4), round(self.y_m, 4), round(self.z_m, 4)],
            "three_point_m": [round(self.x_m, 4), round(self.z_m, 4), round(self.y_m, 4)],
            "overlap_mm": round(self.overlap_mm, 2),
            "clearance_mm": round(self.clearance_mm, 2),
            "element_ids": list(self.element_ids),
            "node_ids": list(self.node_ids),
            "edge_ids": list(self.edge_ids),
            "obstacle_id": self.obstacle_id,
            "obstacle_type": self.obstacle_type,
            "floor_index": self.floor_index,
            "sheet_id": self.sheet_id,
            "title": self.title,
            "message": self.message,
        }

    def to_design_issue(self) -> dict[str, Any]:
        """Return a DesignIssue-compatible dict for the Design Issues panel & 3D HUD."""
        edge_id = self.edge_ids[0] if self.edge_ids else None
        node_id = self.node_ids[0] if self.node_ids else None
        return {
            "key": f"{self.kind} {self.sheet_id}|{node_id or ''}|{edge_id or ''}|{self.obstacle_id or ''}",
            "kind": self.kind,
            "severity": self.severity,
            "title": self.title,
            "message": self.message,
            "is_verify": False,
            "sheet_id": self.sheet_id,
            "node_id": node_id,
            "edge_id": edge_id,
            "panel_id": None,
            "circuit_id": None,
            "document_control": False,
            "x_m": round(self.x_m, 4),
            "y_m": round(self.y_m, 4),
            "z_m": round(self.z_m, 4),
            "three_point_m": [round(self.x_m, 4), round(self.z_m, 4), round(self.y_m, 4)],
            "overlap_mm": round(self.overlap_mm, 2),
            "floor_index": self.floor_index,
        }


@dataclass
class ClashReport:
    clashes: list[ClashItem] = field(default_factory=list)

    @property
    def design_issues(self) -> list[dict[str, Any]]:
        return [c.to_design_issue() for c in self.clashes]

    def summary(self) -> dict[str, int]:
        mep_mep = sum(1 for c in self.clashes if c.kind == "clash-mep-mep")
        mep_str = sum(1 for c in self.clashes if c.kind == "clash-mep-structure")
        crit = sum(1 for c in self.clashes if c.severity == "critical")
        warn = sum(1 for c in self.clashes if c.severity == "warning")
        return {
            "total": len(self.clashes),
            "mep_mep": mep_mep,
            "mep_structure": mep_str,
            "critical": crit,
            "warning": warn,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "clashes": [c.to_dict() for c in self.clashes],
            "design_issues": self.design_issues,
            "summary": self.summary(),
        }


# ── Exact 3D Geometric Primitives ────────────────────────────────────────────


def closest_points_segments(
    p1: np.ndarray, q1: np.ndarray, p2: np.ndarray, q2: np.ndarray
) -> tuple[float, np.ndarray, np.ndarray]:
    """Exact 3D closest distance and witness points between segments [p1,q1] and [p2,q2]."""
    d1 = q1 - p1
    d2 = q2 - p2
    r = p1 - p2
    a = float(np.dot(d1, d1))
    e = float(np.dot(d2, d2))
    f = float(np.dot(d2, r))
    eps = 1e-10

    if a <= eps and e <= eps:
        return float(np.linalg.norm(p1 - p2)), p1.copy(), p2.copy()
    if a <= eps:
        s = 0.0
        t = max(0.0, min(1.0, f / e))
    else:
        c = float(np.dot(d1, r))
        if e <= eps:
            t = 0.0
            s = max(0.0, min(1.0, -c / a))
        else:
            b = float(np.dot(d1, d2))
            denom = a * e - b * b
            if denom != 0.0:
                s = max(0.0, min(1.0, (b * f - c * e) / denom))
            else:
                s = 0.0
            t = (b * s + f) / e
            if t < 0.0:
                t = 0.0
                s = max(0.0, min(1.0, -c / a))
            elif t > 1.0:
                t = 1.0
                s = max(0.0, min(1.0, (b - c) / a))

    c1 = p1 + d1 * s
    c2 = p2 + d2 * t
    return float(np.linalg.norm(c1 - c2)), c1, c2


def _segment_to_obb(
    p0: np.ndarray,
    p1: np.ndarray,
    obb_center: np.ndarray,
    obb_axes: np.ndarray,
    obb_half_extents: np.ndarray,
) -> tuple[float, np.ndarray, np.ndarray, float]:
    """Compute exact min distance from segment [p0, p1] to OBB.

    Returns ``(dist_m, seg_witness_m, obb_witness_m, interior_penetration_m)``.
    When the segment intersects the OBB (``dist_m == 0``), ``interior_penetration_m``
    is the maximum depth inside the OBB faces along the segment.
    """
    q0 = obb_axes @ (p0 - obb_center)
    q1 = obb_axes @ (p1 - obb_center)
    dq = q1 - q0
    h = obb_half_extents

    def eval_t(t: float) -> float:
        q = q0 + dq * t
        excess = np.maximum(np.abs(q) - h, 0.0)
        return float(np.dot(excess, excess))

    # Golden-section search on convex unimodal d^2(t) over [0, 1]
    # Plus sample plane crossings to guarantee exact global optimum on flat minima
    candidates = [0.0, 0.5, 1.0]
    for axis in range(3):
        if abs(dq[axis]) > 1e-10:
            for bound in (-h[axis], h[axis], 0.0):
                t_c = (bound - q0[axis]) / dq[axis]
                if 0.0 < t_c < 1.0:
                    candidates.append(float(t_c))
    candidates.sort()

    best_t = 0.0
    best_d2 = eval_t(0.0)
    for t in candidates:
        d2 = eval_t(t)
        if d2 < best_d2:
            best_d2 = d2
            best_t = t

    # Refine around minimum bracket via golden-section search
    lo = 0.0
    hi = 1.0
    phi = (math.sqrt(5.0) - 1.0) * 0.5
    c_t = hi - phi * (hi - lo)
    d_t = lo + phi * (hi - lo)
    fc, fd = eval_t(c_t), eval_t(d_t)
    for _ in range(28):
        if fc < fd:
            hi = d_t
            d_t = c_t
            fd = fc
            c_t = hi - phi * (hi - lo)
            fc = eval_t(c_t)
        else:
            lo = c_t
            c_t = d_t
            fc = fd
            d_t = lo + phi * (hi - lo)
            fd = eval_t(d_t)
    t_star = 0.5 * (lo + hi)
    if eval_t(t_star) < best_d2:
        best_t = t_star
        best_d2 = eval_t(t_star)

    # If segment passes inside OBB (best_d2 == 0), find midpoint of interior sub-interval
    interior_pen = 0.0
    if best_d2 <= 1e-12:
        t_enter, t_exit = 0.0, 1.0
        for axis in range(3):
            if abs(dq[axis]) <= 1e-10:
                continue
            t_a = (-h[axis] - q0[axis]) / dq[axis]
            t_b = (h[axis] - q0[axis]) / dq[axis]
            t_lo, t_hi = min(t_a, t_b), max(t_a, t_b)
            t_enter = max(t_enter, t_lo)
            t_exit = min(t_exit, t_hi)
        if t_enter <= t_exit:
            best_t = 0.5 * (t_enter + t_exit)
        q_mid = q0 + dq * best_t
        margins = h - np.abs(q_mid)
        interior_pen = max(0.0, float(np.min(margins)))

    q_best = q0 + dq * best_t
    q_clamped = np.clip(q_best, -h, h)
    seg_w = p0 + (p1 - p0) * best_t
    obb_w = obb_center + (obb_axes.T @ q_clamped)
    return math.sqrt(max(0.0, best_d2)), seg_w, obb_w, interior_pen


def _obb_obb_sat(
    c_a: np.ndarray,
    axes_a: np.ndarray,
    he_a: np.ndarray,
    c_b: np.ndarray,
    axes_b: np.ndarray,
    he_b: np.ndarray,
    margin_m: float = 0.0,
) -> tuple[bool, float, np.ndarray]:
    """15-axis SAT between two OBBs (inflated by margin_m).

    Returns ``(intersects, penetration_or_gap_m, midpoint_m)``.
    Positive penetration_or_gap_m means overlap including margin_m.
    """
    t_vec = c_b - c_a
    min_overlap = float("inf")
    eps = 1e-9

    cand_axes: list[np.ndarray] = [axes_a[0], axes_a[1], axes_a[2], axes_b[0], axes_b[1], axes_b[2]]
    for i in range(3):
        for j in range(3):
            cross = np.cross(axes_a[i], axes_b[j])
            nrm = float(np.linalg.norm(cross))
            if nrm > eps:
                cand_axes.append(cross / nrm)

    for axis in cand_axes:
        proj_t = abs(float(np.dot(t_vec, axis)))
        r_a = float(np.sum(he_a * np.abs(axes_a @ axis)))
        r_b = float(np.sum(he_b * np.abs(axes_b @ axis)))
        overlap = (r_a + r_b + margin_m) - proj_t
        if overlap < 0.0:
            return False, overlap, 0.5 * (c_a + c_b)
        if overlap < min_overlap:
            min_overlap = overlap

    # Witness point in intersection box approximation
    mid = 0.5 * (c_a + c_b)
    return True, min_overlap, mid


# ── MEP Segment Construction ─────────────────────────────────────────────────


@dataclass
class _MepSegment:
    edge: NetEdge
    node_a: NetNode
    node_b: NetNode
    p0: np.ndarray
    p1: np.ndarray
    radius_m: float
    is_rect: bool
    width_m: float
    height_m: float
    obb_center: np.ndarray
    obb_axes: np.ndarray
    obb_he: np.ndarray
    aabb_min: np.ndarray
    aabb_max: np.ndarray
    floor_index: int
    sheet_id: str


def _build_edge_obb(p0: np.ndarray, p1: np.ndarray, half_w: float, half_h: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    vec = p1 - p0
    length = float(np.linalg.norm(vec))
    center = 0.5 * (p0 + p1)
    if length < 1e-6:
        return center, np.eye(3, dtype=float), np.array([half_w, half_h, 0.01], dtype=float)
    z_ax = vec / length
    up = np.array([0.0, 0.0, 1.0], dtype=float)
    if abs(float(np.dot(z_ax, up))) > 0.98:
        up = np.array([0.0, 1.0, 0.0], dtype=float)
    x_ax = np.cross(up, z_ax)
    x_ax /= max(float(np.linalg.norm(x_ax)), 1e-9)
    y_ax = np.cross(z_ax, x_ax)
    axes = np.vstack([x_ax, y_ax, z_ax])
    he = np.array([half_w, half_h, length * 0.5], dtype=float)
    return center, axes, he


def _extract_mep_segments(
    doc: ProjectDocument,
    sizing_map: Mapping[str, Mapping[str, Any]],
) -> list[_MepSegment]:
    default_mpp = next(
        (float(c.meters_per_pixel) for c in doc.calibrations.values() if c.meters_per_pixel > 0),
        0.02,
    )
    segs: list[_MepSegment] = []
    for edge in doc.network.edges:
        na = doc.network.node_by_id(edge.from_id)
        nb = doc.network.node_by_id(edge.to_id)
        if na is None or nb is None:
            continue
        is_run = edge.kind == EdgeKind.run
        cal_a = doc.calibrations.get(na.sheet_id)
        cal_b = doc.calibrations.get(nb.sheet_id)
        mpp_a = float(cal_a.meters_per_pixel) if (cal_a and cal_a.meters_per_pixel > 0) else default_mpp
        mpp_b = float(cal_b.meters_per_pixel) if (cal_b and cal_b.meters_per_pixel > 0) else default_mpp

        if is_run:
            ea = run_connection_elevation(na, doc.building, doc.mounting).meters
            eb = run_connection_elevation(nb, doc.building, doc.mounting).meters
        else:
            ea = riser_end_elevation(edge, na, doc.building, doc.mounting, doc.network).meters
            eb = riser_end_elevation(edge, nb, doc.building, doc.mounting, doc.network).meters
        p0 = np.array([float(na.x) * mpp_a, float(na.y) * mpp_a, float(ea)], dtype=float)
        p1 = np.array([float(nb.x) * mpp_b, float(nb.y) * mpp_b, float(eb)], dtype=float)
        if float(np.linalg.norm(p1 - p0)) < 1e-5:
            continue

        es = sizing_map.get(edge.id) or {}
        dn_mm = float(
            es.get("diameter_mm")
            or (edge.size_override.in_millimeters if edge.size_override else 0.0)
            or (200.0 if edge.service.is_air else 25.0)
        )
        w_mm = es.get("width_mm")
        h_mm = es.get("height_mm")
        is_rect = bool(edge.service.is_air and w_mm is not None and h_mm is not None and float(w_mm) > 0 and float(h_mm) > 0)
        if is_rect:
            w_m = float(w_mm) / 1000.0
            h_m = float(h_mm) / 1000.0
            radius_m = 0.5 * math.hypot(w_m, h_m)
            obb_c, obb_ax, obb_he = _build_edge_obb(p0, p1, w_m * 0.5, h_m * 0.5)
        else:
            od_m = _outer_diameter_mm(dn_mm, edge.service) / 1000.0
            w_m = h_m = od_m
            radius_m = od_m * 0.5
            obb_c, obb_ax, obb_he = _build_edge_obb(p0, p1, radius_m, radius_m)

        pad = np.array([radius_m, radius_m, radius_m], dtype=float)
        aabb_min = np.minimum(p0, p1) - pad
        aabb_max = np.maximum(p0, p1) + pad
        segs.append(
            _MepSegment(
                edge=edge,
                node_a=na,
                node_b=nb,
                p0=p0,
                p1=p1,
                radius_m=radius_m,
                is_rect=is_rect,
                width_m=w_m,
                height_m=h_m,
                obb_center=obb_c,
                obb_axes=obb_ax,
                obb_he=obb_he,
                aabb_min=aabb_min,
                aabb_max=aabb_max,
                floor_index=min(na.floor_index, nb.floor_index),
                sheet_id=na.sheet_id,
            )
        )
    return segs


def _resolve_sizing_for_clash(
    doc: ProjectDocument,
    solve_result: Any | None,
    edge_sizes: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    if edge_sizes is not None:
        return {str(k): dict(v) for k, v in edge_sizes.items()}
    raw: Any = None
    if solve_result is not None:
        raw = (
            solve_result.get("edge_sizing") or solve_result.get("sizing")
            if isinstance(solve_result, Mapping)
            else getattr(solve_result, "edge_sizing", None)
        )
    if isinstance(raw, Mapping) and len(raw) > 0:
        out: dict[str, dict[str, Any]] = {}
        for eid, val in raw.items():
            if isinstance(val, Mapping):
                out[str(eid)] = dict(val)
            else:
                w = getattr(val, "width", None)
                h = getattr(val, "height", None)
                d = getattr(val, "diameter", None)
                out[str(eid)] = {
                    "diameter_mm": float(d.in_millimeters) if d is not None else 25.0,
                    "width_mm": float(w.in_millimeters) if w is not None else None,
                    "height_mm": float(h.in_millimeters) if h is not None else None,
                }
        return out

    # Auto-size fallback
    try:
        from ..sizing.network_sizing import SizingContext, auto_size_network
        from ..units import FlowRate

        leaf_demand = {
            ServiceType.coldWater: FlowRate.liters_per_second(0.15),
            ServiceType.hotWater: FlowRate.liters_per_second(0.10),
            ServiceType.drainage: FlowRate.liters_per_second(0.50),
            ServiceType.vent: FlowRate.liters_per_second(0.10),
            ServiceType.rainwater: FlowRate.liters_per_second(1.00),
            ServiceType.duct: FlowRate.liters_per_second(50.0),
            ServiceType.returnAir: FlowRate.liters_per_second(50.0),
            ServiceType.exhaust: FlowRate.liters_per_second(30.0),
            ServiceType.fireSprinkler: FlowRate.liters_per_second(1.26),
            ServiceType.fireHydrant: FlowRate.liters_per_second(5.00),
        }
        ctx = SizingContext(
            duct_shape=doc.settings.duct_shape,
            duct_method=doc.settings.duct_method,
            drainage_slope=doc.settings.drainage_slope,
        )
        sized = auto_size_network(
            doc.network,
            ctx,
            leaf_demand=leaf_demand,
            building=doc.building,
            calibration_by_sheet=doc.calibrations,
            mounting=doc.mounting,
        )
        return {
            str(eid): {
                "diameter_mm": float(es.diameter.in_millimeters),
                "width_mm": float(es.width.in_millimeters) if es.width is not None else None,
                "height_mm": float(es.height.in_millimeters) if es.height is not None else None,
            }
            for eid, es in sized.items()
        }
    except Exception:
        return {}


def _parse_obstacle(obs: Any) -> tuple[str, str, str, int, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    if isinstance(obs, Mapping):
        oid = str(obs["id"])
        ifc_cls = str(obs.get("ifc_class") or "IfcBeam")
        name = str(obs.get("name") or oid)
        fl = int(obs.get("floor_index") or 0)
        aabb_min = np.asarray(obs["aabb_min"], dtype=float)
        aabb_max = np.asarray(obs["aabb_max"], dtype=float)
        obb = obs["obb"]
    else:
        oid = str(obs.id)
        ifc_cls = str(obs.ifc_class)
        name = str(obs.name)
        fl = int(obs.floor_index)
        aabb_min = np.asarray(obs.aabb_min, dtype=float)
        aabb_max = np.asarray(obs.aabb_max, dtype=float)
        obb = obs.obb
    obb_c = np.asarray(obb["center"], dtype=float)
    obb_ax = np.asarray(obb["axes"], dtype=float)
    obb_he = np.asarray(obb["half_extents"], dtype=float)
    return oid, ifc_cls, name, fl, aabb_min, aabb_max, obb_c, obb_ax, obb_he


def detect_clashes(
    doc: ProjectDocument,
    solve_result: Any | None = None,
    obstacles: Sequence[Any] = (),
    *,
    clearance_mm: float = 0.0,
    include_structure: bool = True,
    floor_index: int | None = None,
    edge_sizes: Mapping[str, Mapping[str, Any]] | None = None,
) -> ClashReport:
    """Detect 3D MEP-vs-MEP and MEP-vs-Structure clashes & clearance violations."""
    margin_m = max(0.0, float(clearance_mm) / 1000.0)
    sizing_map = _resolve_sizing_for_clash(doc, solve_result, edge_sizes)
    segs = _extract_mep_segments(doc, sizing_map)
    if floor_index is not None:
        segs = [s for s in segs if s.floor_index == floor_index]

    clashes: list[ClashItem] = []
    clash_seq = 0

    # 1. MEP-vs-MEP checks (skip incident edges sharing any node)
    n_segs = len(segs)
    for i in range(n_segs):
        sa = segs[i]
        nodes_a = {sa.edge.from_id, sa.edge.to_id}
        for j in range(i + 1, n_segs):
            sb = segs[j]
            if nodes_a & {sb.edge.from_id, sb.edge.to_id}:
                continue
            # AABB broadphase
            if np.any(sa.aabb_max + margin_m < sb.aabb_min) or np.any(sb.aabb_max + margin_m < sa.aabb_min):
                continue

            if sa.is_rect and sb.is_rect:
                hit, pen_m, mid = _obb_obb_sat(
                    sa.obb_center, sa.obb_axes, sa.obb_he, sb.obb_center, sb.obb_axes, sb.obb_he, margin_m=margin_m
                )
                if not hit:
                    continue
                phys_overlap_m = pen_m - margin_m
                pt = mid
            elif sa.is_rect or sb.is_rect:
                rect_s = sa if sa.is_rect else sb
                cyl_s = sb if sa.is_rect else sa
                dist_m, c_cyl, c_rect, int_pen = _segment_to_obb(
                    cyl_s.p0, cyl_s.p1, rect_s.obb_center, rect_s.obb_axes, rect_s.obb_he
                )
                if dist_m > cyl_s.radius_m + margin_m:
                    continue
                phys_overlap_m = (cyl_s.radius_m + int_pen) if dist_m <= 1e-9 else (cyl_s.radius_m - dist_m)
                pt = 0.5 * (c_cyl + c_rect)
            else:
                dist_m, c1, c2 = closest_points_segments(sa.p0, sa.p1, sb.p0, sb.p1)
                sum_r = sa.radius_m + sb.radius_m
                if dist_m > sum_r + margin_m:
                    continue
                phys_overlap_m = sum_r - dist_m
                pt = 0.5 * (c1 + c2)

            clash_seq += 1
            overlap_mm = max(0.0, phys_overlap_m * 1000.0)
            actual_gap_mm = -phys_overlap_m * 1000.0
            severity = "critical" if phys_overlap_m > 1e-4 else "warning"
            svc_a = sa.edge.service.value
            svc_b = sb.edge.service.value
            clashes.append(
                ClashItem(
                    id=f"clash_{clash_seq}",
                    kind="clash-mep-mep",
                    severity=severity,
                    x_m=float(pt[0]),
                    y_m=float(pt[1]),
                    z_m=float(pt[2]),
                    overlap_mm=overlap_mm,
                    clearance_mm=actual_gap_mm,
                    element_ids=(sa.edge.id, sb.edge.id),
                    node_ids=(sa.edge.from_id, sa.edge.to_id, sb.edge.from_id, sb.edge.to_id),
                    edge_ids=(sa.edge.id, sb.edge.id),
                    floor_index=sa.floor_index,
                    sheet_id=sa.sheet_id,
                    title=f"MEP Clash: {svc_a} ({sa.edge.id}) vs {svc_b} ({sb.edge.id})",
                    message=(
                        f"{svc_a} segment {sa.edge.id} clashes with {svc_b} segment {sb.edge.id} "
                        f"at Z={pt[2]:.2f}m (overlap {overlap_mm:.1f} mm)."
                        if severity == "critical"
                        else f"{svc_a} ({sa.edge.id}) violates {clearance_mm:.0f} mm clearance from {svc_b} ({sb.edge.id}) "
                             f"(gap {actual_gap_mm:.1f} mm)."
                    ),
                )
            )

    # 2. MEP-vs-Structure checks
    if include_structure and obstacles:
        parsed_obs = [p for raw in obstacles if (p := _parse_obstacle(raw)) is not None]
        for seg in segs:
            for oid, ifc_cls, oname, o_fl, o_min, o_max, obb_c, obb_ax, obb_he in parsed_obs:
                # AABB broadphase
                if np.any(seg.aabb_max + margin_m < o_min) or np.any(o_max + margin_m < seg.aabb_min):
                    continue
                if seg.is_rect:
                    hit, pen_m, pt = _obb_obb_sat(
                        seg.obb_center, seg.obb_axes, seg.obb_he, obb_c, obb_ax, obb_he, margin_m=margin_m
                    )
                    if not hit:
                        continue
                    phys_overlap_m = pen_m - margin_m
                else:
                    dist_m, c_seg, c_obb, int_pen = _segment_to_obb(seg.p0, seg.p1, obb_c, obb_ax, obb_he)
                    if dist_m > seg.radius_m + margin_m:
                        continue
                    phys_overlap_m = (seg.radius_m + int_pen) if dist_m <= 1e-9 else (seg.radius_m - dist_m)
                    pt = 0.5 * (c_seg + c_obb)

                clash_seq += 1
                overlap_mm = max(0.0, phys_overlap_m * 1000.0)
                actual_gap_mm = -phys_overlap_m * 1000.0
                severity = "critical" if phys_overlap_m > 1e-4 else "warning"
                svc = seg.edge.service.value
                clashes.append(
                    ClashItem(
                        id=f"clash_{clash_seq}",
                        kind="clash-mep-structure",
                        severity=severity,
                        x_m=float(pt[0]),
                        y_m=float(pt[1]),
                        z_m=float(pt[2]),
                        overlap_mm=overlap_mm,
                        clearance_mm=actual_gap_mm,
                        element_ids=(seg.edge.id, oid),
                        node_ids=(seg.edge.from_id, seg.edge.to_id),
                        edge_ids=(seg.edge.id,),
                        obstacle_id=oid,
                        obstacle_type=ifc_cls,
                        floor_index=seg.floor_index,
                        sheet_id=seg.sheet_id,
                        title=f"Structural Clash: {svc} ({seg.edge.id}) vs {ifc_cls} ({oname})",
                        message=(
                            f"{svc} segment {seg.edge.id} intersects {ifc_cls} {oname} at Z={pt[2]:.2f}m "
                            f"(overlap {overlap_mm:.1f} mm). Adjust node z_offset_m to clear."
                            if severity == "critical"
                            else f"{svc} ({seg.edge.id}) violates {clearance_mm:.0f} mm clearance from {ifc_cls} {oname} "
                                 f"(gap {actual_gap_mm:.1f} mm)."
                        ),
                    )
                )

    return ClashReport(clashes=clashes)
